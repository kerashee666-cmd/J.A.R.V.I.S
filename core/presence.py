"""Local, opt-in owner-presence detection.

Frames are processed in memory only. This module never records or transmits
camera images and is not an authentication mechanism.
"""
from __future__ import annotations

import ctypes
import difflib
import json
import math
import os
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from core.cameras import list_cameras, open_index
from presence.state_machine import PresenceObservation, PresenceStateMachine
from vision.identity import (
    AdaptiveInferencePolicy,
    MotionGate,
    MultiObservationMatcher,
)

_MODEL_DIR = Path(__file__).resolve().parent.parent / "models" / "face"
_DETECTOR_MODEL = _MODEL_DIR / "face_detection_yunet_2023mar.onnx"
_RECOGNIZER_MODEL = _MODEL_DIR / "face_recognition_sface_2021dec_int8.onnx"
_MATCH_THRESHOLD = 0.48
_TEMPLATE_LIMIT = 12
_FEATURE_SIZE = 128


class PresenceError(RuntimeError):
    """A local presence operation could not safely complete."""


@dataclass(frozen=True)
class CameraDevice:
    index: int
    name: str
    modality: str


def classify_cameras(cameras: list[dict]) -> tuple[CameraDevice | None, CameraDevice | None]:
    """Choose named RGB/IR cameras without mistaking an IR-only camera for RGB."""
    devices = []
    for item in cameras:
        name = str(item.get("name") or f"Camera {item['index']}")
        normalized = name.casefold().replace("_", " ").replace("-", " ")
        words = normalized.split()
        modality = "ir" if "infrared" in words or "ir" in words else "rgb"
        devices.append(CameraDevice(
            index=int(item["index"]), name=name, modality=modality,
        ))
    infrared = next((device for device in devices if device.modality == "ir"), None)
    rgb = next((device for device in devices if device.modality == "rgb"), None)
    if infrared is not None and rgb is not None and infrared.index == rgb.index:
        rgb = None
    if rgb is None and infrared is None and len(devices) == 1:
        rgb = devices[0]
    return rgb, infrared


def _validate_templates(value: object) -> dict[str, list[list[float]]]:
    if not isinstance(value, dict) or set(value) - {"rgb", "ir"}:
        raise PresenceError("the enrollment data has an invalid shape")
    result: dict[str, list[list[float]]] = {}
    for channel, features in value.items():
        if channel not in ("rgb", "ir") or not isinstance(features, list):
            raise PresenceError("the enrollment data has an invalid camera channel")
        if len(features) > _TEMPLATE_LIMIT:
            raise PresenceError("the enrollment data contains too many samples")
        clean = []
        for feature in features:
            if not isinstance(feature, list) or len(feature) != _FEATURE_SIZE:
                raise PresenceError("an enrollment sample has an invalid size")
            if any(type(number) not in (int, float) or not math.isfinite(number)
                   for number in feature):
                raise PresenceError("an enrollment sample contains invalid values")
            clean.append([float(number) for number in feature])
        result[channel] = clean
    if not any(result.values()):
        raise PresenceError("there are no usable enrollment samples")
    return result


class _CurrentUserProtector:
    """Windows DPAPI wrapper; data can only be unprotected by this user."""

    @staticmethod
    def protect(data: bytes) -> bytes:
        if sys.platform != "win32":
            raise PresenceError("protected biometric storage is supported on Windows only")
        return _dpapi(data, protect=True)

    @staticmethod
    def unprotect(data: bytes) -> bytes:
        if sys.platform != "win32":
            raise PresenceError("protected biometric storage is supported on Windows only")
        return _dpapi(data, protect=False)


def _dpapi(data: bytes, *, protect: bool) -> bytes:
    class DataBlob(ctypes.Structure):
        _fields_ = [("cbData", ctypes.c_ulong), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

    source_buffer = ctypes.create_string_buffer(data)
    source = DataBlob(len(data), ctypes.cast(source_buffer, ctypes.POINTER(ctypes.c_ubyte)))
    output = DataBlob()
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    local_free = ctypes.WinDLL("kernel32", use_last_error=True).LocalFree
    description = ctypes.c_wchar_p("JARVIS local presence templates")
    flags = 0x1  # CRYPTPROTECT_UI_FORBIDDEN
    if protect:
        ok = crypt32.CryptProtectData(
            ctypes.byref(source), description, None, None, None, flags, ctypes.byref(output)
        )
        description_ptr = None
    else:
        description_ptr = ctypes.c_wchar_p()
        ok = crypt32.CryptUnprotectData(
            ctypes.byref(source), ctypes.byref(description_ptr), None, None, None,
            flags, ctypes.byref(output)
        )
    try:
        if not ok:
            raise ctypes.WinError(ctypes.get_last_error())
        return ctypes.string_at(output.pbData, output.cbData)
    finally:
        if output.pbData:
            local_free(ctypes.cast(output.pbData, ctypes.c_void_p))
        if not protect and description_ptr:
            local_free(ctypes.cast(description_ptr, ctypes.c_void_p))


class ProtectedTemplateStore:
    """DPAPI-protected owner embeddings stored outside the repository."""

    def __init__(self, path: Path | None = None, protector=None):
        if path is None:
            local_app_data = os.environ.get("LOCALAPPDATA")
            if not local_app_data:
                raise PresenceError("Windows local application data is unavailable")
            path = Path(local_app_data) / "Mark-LVIII" / "presence" / "owner.dpapi"
        self.path = Path(path)
        self._protector = protector or _CurrentUserProtector
        self._lock = threading.RLock()

    def enrolled(self) -> bool:
        return self.path.is_file()

    def load(self) -> dict[str, list[list[float]]]:
        with self._lock:
            try:
                raw = self.path.read_bytes()
            except FileNotFoundError:
                return {}
            except OSError as exc:
                raise PresenceError(f"could not read local enrollment data: {exc}") from exc
            try:
                decoded = self._protector.unprotect(raw)
                parsed = json.loads(decoded.decode("utf-8"))
                return _validate_templates(parsed)
            except PresenceError:
                raise
            except Exception as exc:
                raise PresenceError(f"could not unlock local enrollment data: {exc}") from exc

    def save(self, templates: dict[str, list[list[float]]]) -> None:
        checked = _validate_templates(templates)
        payload = json.dumps(checked, allow_nan=False, separators=(",", ":")).encode("utf-8")
        protected = self._protector.protect(payload)
        with self._lock:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                temporary = self.path.with_suffix(self.path.suffix + ".tmp")
                temporary.write_bytes(protected)
                os.replace(temporary, self.path)
            except OSError as exc:
                raise PresenceError(f"could not save protected enrollment data: {exc}") from exc

    def delete(self) -> None:
        with self._lock:
            try:
                self.path.unlink(missing_ok=True)
            except OSError as exc:
                raise PresenceError(f"could not remove local enrollment data: {exc}") from exc


class PresenceTracker:
    """Debounce owner matches and tolerate brief missed frames."""

    def __init__(self, threshold: float = _MATCH_THRESHOLD,
                 required_hits: int = 3, window: int = 5,
                 absent_seconds: float = 60.0):
        if not 0 < threshold <= 1 or required_hits < 1 or window < required_hits:
            raise ValueError("invalid presence thresholds")
        self.threshold = threshold
        self.required_hits = required_hits
        self._hits: deque[bool] = deque(maxlen=window)
        self._absent_seconds = absent_seconds
        self._last_match: float | None = None
        self.present = False

    def observe(self, similarity: float | None, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        matched = (
            similarity is not None and math.isfinite(similarity)
            and similarity >= self.threshold
        )
        self._hits.append(bool(matched))
        if matched:
            self._last_match = now
            if sum(self._hits) >= self.required_hits:
                self.present = True
        elif self.present and self._last_match is not None:
            if now - self._last_match >= self._absent_seconds:
                self.present = False
                self._hits.clear()
        return self.present


class _FaceModels:
    def __init__(self):
        if not _DETECTOR_MODEL.is_file() or not _RECOGNIZER_MODEL.is_file():
            raise PresenceError("the local YuNet/SFace model files are missing")
        from vision.identity import LocalFaceEncoder
        try:
            self._encoder = LocalFaceEncoder(
                _DETECTOR_MODEL, _RECOGNIZER_MODEL,
            )
        except Exception as exc:
            raise PresenceError(
                f"the local YuNet/SFace pipeline could not start: {exc}"
            ) from exc

    def embedding(self, frame, modality: str = "rgb"):
        return self._encoder.embedding(frame, modality=modality)

    def analyze(self, frame, modality: str = "rgb"):
        return self._encoder.analyze(frame, modality=modality)


def _similarity(left: list[float], right: list[float]) -> float:
    dot = sum(a * b for a, b in zip(left, right))
    norm_left = math.sqrt(sum(value * value for value in left))
    norm_right = math.sqrt(sum(value * value for value in right))
    if not norm_left or not norm_right:
        return -1.0
    # A cosine lies between -1 and 1, but floating point can put it a hair
    # outside that. The matcher reads a score out of range as a corrupt
    # reading and stops the whole monitor - so a very good match must never
    # be the thing that switches the camera off.
    return max(-1.0, min(1.0, dot / (norm_left * norm_right)))


def presence_fields(machine, now: float) -> dict:
    """The owner's absence and the greeting countdown, for the HUD readout.

    The countdown is measured from the moment the session closed, which is
    exactly what the state machine compares against the configured threshold.
    The number on screen and the number the decision uses therefore cannot
    drift apart.
    """
    last_seen = machine.last_seen_at
    absence = max(0.0, now - last_seen) if last_seen is not None else 0.0
    eta = None
    if last_seen is not None and not machine.session_open:
        ended = machine.session_ended_at
        if ended is not None:
            remaining = (
                machine.min_absence_for_greeting_seconds - (now - ended)
            )
            eta = max(0.0, remaining)
    return {
        "absence_seconds": absence,
        "greeting_eta_seconds": eta,
    }


def greeting_is_novel(candidate: str, previous: str) -> bool:
    """Reject exact or near-duplicate generated greetings without canned text."""
    def normalize(text: str) -> str:
        return "".join(char for char in str(text).casefold() if char.isalnum())

    current, old = normalize(candidate), normalize(previous)
    if not current:
        return False
    if not old:
        return True
    return difflib.SequenceMatcher(None, current, old, autojunk=False).ratio() < 0.72


def _print_diagnostic(event: dict) -> None:
    if event.get("state") == "diagnostic":
        print("CAMERA ACTIVE — diagnostic frames are read locally and discarded")
    elif event.get("state") == "diagnostic_complete":
        print("CAMERA INACTIVE — diagnostic capture has ended")


_ACTIVE_SERVICE: "PresenceService | None" = None


def set_active_service(service) -> None:
    """Remember the running presence service so a plugin can reach it.

    The service lives on the main app's object, and a plugin has no other way
    to ask whether the owner is standing in front of the camera. The app
    creates exactly one service, so there is exactly one to remember.
    """
    global _ACTIVE_SERVICE
    _ACTIVE_SERVICE = service


def active_service():
    """The running presence service, or None when monitoring is not up."""
    return _ACTIVE_SERVICE


class PresenceService:
    """Owns the camera worker and local-only owner matching."""

    def __init__(self, on_event: Callable[[dict], None] | None = None,
                 store: ProtectedTemplateStore | None = None,
                 camera_lister: Callable[[], list[dict]] = list_cameras,
                 camera_opener: Callable[[int], object] = open_index,
                 model_factory: Callable[[], _FaceModels] = _FaceModels,
                 *,
                 winrt_enumerator: Callable | None = None,
                 winrt_provider=None,
                 ir_mode_getter: Callable[[], str] | None = None,
                 resume_settle_seconds: float = 1.65,
                 presence_heartbeat_seconds: float = 5.0):
        self._on_event = on_event or (lambda _event: None)
        self._owned_presence_database = None
        if store is None:
            from presence.session_store import PresenceStore, SqliteTemplateStore
            self._owned_presence_database = PresenceStore()
            self.store = SqliteTemplateStore(
                self._owned_presence_database, ProtectedTemplateStore(),
            )
        else:
            self.store = store
            self._owned_presence_database = getattr(store, "database", None)
        self._session_store = self._owned_presence_database
        self._camera_lister = camera_lister
        self._camera_opener = camera_opener
        self._custom_camera_hooks = (
            camera_lister is not list_cameras or camera_opener is not open_index
        )
        self._winrt_enumerator = winrt_enumerator
        self._winrt_provider = winrt_provider
        self._ir_mode_getter = ir_mode_getter
        self._resume_settle_seconds = max(0.0, float(resume_settle_seconds))
        self._model_factory = model_factory
        self._lock = threading.RLock()
        self._camera_lock = threading.Lock()
        self._state_lock = threading.RLock()
        self._operation_lock = threading.Lock()
        self._enabled = False
        self._closed = False
        self._stop = threading.Event()
        self._wake_event = threading.Event()
        self._operation_stop = threading.Event()
        self._pause_reasons: set[str] = set()
        self._resume_settle_until = 0.0
        self._thread: threading.Thread | None = None
        self._operation_thread: threading.Thread | None = None
        self._last_event: dict = {}
        self._camera_active = False
        self._state_machine = None
        self._active_session_id: str | None = None
        self._last_heartbeat_wall = 0.0
        self._last_machine_state = "DISABLED"
        self._capabilities: dict = {}
        self._template_counts: dict[str, int] = {}
        # How often the presence readout is refreshed even when nothing about
        # the owner's state has changed, so the HUD's countdown keeps ticking
        # instead of freezing the moment the owner walks away.
        self._presence_heartbeat_seconds = max(1.0, float(presence_heartbeat_seconds))
        self._last_presence_emit = 0.0

    def _get_ir_mode(self) -> str:
        if self._ir_mode_getter is not None:
            mode = self._ir_mode_getter()
            if mode in ("on_demand", "low_light_only", "disabled"):
                return mode
        try:
            from memory.config_manager import get_presence_ir_mode
            return get_presence_ir_mode()
        except Exception:
            return "on_demand"

    def _refresh_template_counts(self, templates: dict | None = None) -> dict[str, int]:
        if templates is None:
            try:
                templates = self.store.load() if self.store.enrolled() else {}
            except Exception:
                templates = {}
        counts = {
            "rgb": len(templates.get("rgb", [])) if isinstance(templates, dict) else 0,
            "ir": len(templates.get("ir", [])) if isinstance(templates, dict) else 0,
        }
        with self._lock:
            self._template_counts = counts
        return dict(counts)

    def _emit(self, **event) -> None:
        with self._lock:
            if "camera_active" in event:
                self._camera_active = event["camera_active"] is True
            payload = {"type": "status", **event}
            if self._capabilities and "capabilities" not in payload:
                payload["capabilities"] = dict(self._capabilities)
            if self._template_counts and "template_counts" not in payload:
                payload["template_counts"] = dict(self._template_counts)
            if "similarity" not in payload and "similarity" in self._last_event:
                payload["last_similarity"] = self._last_event["similarity"]
            elif "similarity" in payload:
                payload["last_similarity"] = payload["similarity"]
            payload.setdefault("ir_mode", self._get_ir_mode())
            payload["monitoring_enabled"] = self._enabled
            self._last_event = payload
        try:
            self._on_event(dict(payload))
        except Exception as exc:
            print(f"[Presence] status callback failed: {type(exc).__name__}: {exc}")

    def set_enabled(self, enabled: bool) -> None:
        if type(enabled) is not bool:
            raise ValueError("enabled must be a boolean")
        if enabled and not self.store.enrolled():
            raise PresenceError("enroll the owner before enabling presence monitoring")
        with self._lock:
            if self._closed and enabled:
                raise PresenceError("presence service is shutting down")
            already_enabled = self._enabled
        if enabled:
            if already_enabled:
                self.start()
                return
            self._prepare_state_machine()
        else:
            with self._state_lock:
                if self._state_machine is not None:
                    self._state_machine.enable(False, time.monotonic())
                session_id = self._active_session_id
                self._active_session_id = None
            if session_id and self._session_store is not None:
                self._session_store.close_session(session_id, ended_at=time.time())
        with self._lock:
            self._enabled = bool(enabled)
        if enabled:
            self.start()
        else:
            self.stop(wait=False)
            self._emit(
                camera_active=self._camera_active,
                state="stopping" if self._camera_active else "off",
                message=(
                    "Releasing the camera" if self._camera_active
                    else "Presence monitoring is off"
                ),
            )

    def start(self) -> None:
        with self._lock:
            if self._closed:
                raise PresenceError("presence service is shutting down")
            if not self._enabled or self._pause_reasons:
                return
            if self._thread is not None and self._thread.is_alive():
                return
            if not self.store.enrolled():
                raise PresenceError("enroll the owner before enabling presence monitoring")
            self._stop.clear()
            self._wake_event.clear()
            self._thread = threading.Thread(
                target=self._monitor, daemon=True, name="jarvis-presence"
            )
            self._thread.start()

    def _wait_interruptible(self, seconds: float) -> bool:
        """Wait up to seconds; wake immediately on stop or pause/resume events."""
        if self._stop.is_set():
            return True
        self._wake_event.wait(max(0.0, float(seconds)))
        self._wake_event.clear()
        return self._stop.is_set()

    def stop(self, wait: bool = True) -> None:
        with self._lock:
            thread = self._thread
            self._stop.set()
            self._wake_event.set()
        if wait and thread is not None and thread is not threading.current_thread():
            thread.join(timeout=3.0)
            if thread.is_alive():
                self._emit(
                    camera_active=self._camera_active, state="stopping",
                    message="Waiting for the camera driver to release the device",
                )

    def pause(self, reason: str) -> None:
        if reason not in ("windows_locked", "display_off", "system_sleep"):
            raise ValueError("unsupported presence pause reason")
        with self._lock:
            self._pause_reasons.add(reason)
            self._resume_settle_until = 0.0
            self._wake_event.set()
        with self._state_lock:
            machine = self._state_machine
            if machine is not None:
                with self._lock:
                    reasons = set(self._pause_reasons)
                transition = machine.observe(PresenceObservation(
                    now=time.monotonic(),
                    os_locked="windows_locked" in reasons,
                    display_off="display_off" in reasons,
                    os_sleeping="system_sleep" in reasons,
                ))
                self._persist_state_transition(transition)
                self._last_machine_state = transition.state.value
        self._emit(
            camera_active=False,
            state=(transition.state.value.lower() if machine is not None else "suspending"),
            message=(
                "Camera monitoring paused while Windows is locked, the display is off, "
                "or the system is sleeping"
            ),
            present=False,
        )

    def resume(self, reason: str) -> None:
        with self._lock:
            was_paused = bool(self._pause_reasons)
            self._pause_reasons.discard(reason)
            resumed_all = was_paused and not self._pause_reasons
            if resumed_all:
                self._resume_settle_until = time.monotonic() + self._resume_settle_seconds
                self._wake_event.set()
            should_start = self._enabled and not self._pause_reasons and not self._closed
        if should_start:
            self.start()

    @property
    def presence_database(self):
        return self._session_store

    def _prepare_state_machine(self) -> None:
        from memory.config_manager import get_presence_settings
        settings = get_presence_settings()
        machine = PresenceStateMachine(
            min_absence_for_greeting_seconds=settings[
                "min_absence_for_greeting_seconds"
            ],
            absence_grace_seconds=settings["absence_grace_seconds"],
        )
        monotonic_now = time.monotonic()
        wall_now = time.time()
        machine.enable(True, monotonic_now)
        active_id = None
        last_heartbeat = 0.0
        database = self._session_store
        if database is not None:
            latest = database.latest_session()
            if latest is not None:
                if latest["ended_at"] is None:
                    age = wall_now - float(latest["last_seen_at"])
                    if (
                        latest["greeted"]
                        and 0 <= age <= machine.restart_continuity_seconds
                    ):
                        machine.restore_session(
                            last_seen_at=max(0.0, monotonic_now - age),
                            greeted=True,
                            now=monotonic_now,
                        )
                        active_id = latest["id"]
                        last_heartbeat = float(latest["last_seen_at"])
                    else:
                        ended = wall_now
                        if age >= machine.absence_grace_seconds:
                            ended = min(
                                wall_now,
                                float(latest["last_seen_at"]) + machine.absence_grace_seconds,
                            )
                        database.close_session(latest["id"], ended_at=ended)
                        elapsed_from_end = max(0.0, wall_now - ended)
                        machine.restore_closed_session(
                            ended_at=max(0.0, monotonic_now - elapsed_from_end),
                            now=monotonic_now,
                        )
                else:
                    ended_at = float(latest["ended_at"])
                    if ended_at <= wall_now:
                        machine.restore_closed_session(
                            ended_at=max(0.0, monotonic_now - (wall_now - ended_at)),
                            now=monotonic_now,
                        )
        with self._state_lock:
            self._state_machine = machine
            self._active_session_id = active_id
            self._last_heartbeat_wall = last_heartbeat
            self._last_machine_state = machine.state.value

    def _persist_state_transition(self, transition) -> None:
        database = self._session_store
        if database is None:
            return
        state = transition.state.value
        wall_now = time.time()
        if state == "OWNER_PRESENT" and self._state_machine is not None:
            if self._active_session_id is None and self._state_machine.session_open:
                self._active_session_id = database.create_session(
                    now=wall_now,
                    state=state,
                    trigger_reason=transition.reason,
                )
                self._last_heartbeat_wall = wall_now
            elif (
                self._active_session_id is not None
                and wall_now - self._last_heartbeat_wall >= 10.0
            ):
                database.heartbeat(
                    self._active_session_id, now=wall_now, state=state,
                )
                self._last_heartbeat_wall = wall_now
        session_id = self._active_session_id
        if session_id is not None:
            if state == "OWNER_ABSENT" or (
                self._state_machine is not None
                and not self._state_machine.session_open
            ):
                database.close_session(session_id, ended_at=wall_now)
                self._active_session_id = None
            elif transition.transitions:
                database.set_session_state(session_id, state=state)

    def enrolled(self) -> bool:
        return self.store.enrolled()

    def status_snapshot(self) -> dict:
        with self._lock:
            return dict(self._last_event)

    @property
    def owner_present(self) -> bool:
        with self._lock:
            active = (
                self._enabled and not self._closed and self._camera_active
                and not self._pause_reasons
                and self._last_event.get("present") is True
            )
        if not active:
            return False
        from core import inputlock
        return not inputlock.held()

    def _check_desktop_state(self) -> None:
        with self._lock:
            if self._closed or self._operation_stop.is_set():
                raise PresenceError("camera operation stopped during shutdown")
            paused = bool(self._pause_reasons)
        from core import inputlock
        if paused or (inputlock.held() and not inputlock.camera_needed()):
            raise PresenceError("camera operation stopped because the desktop is inactive")

    def _desktop_paused(self) -> bool:
        with self._lock:
            paused = bool(self._pause_reasons)
        from core import inputlock
        # A holder that still needs the camera keeps it. Face Lock holds the
        # assistant precisely so it can watch for the owner to come back, and
        # a camera switched off here would never see them return.
        return paused or (inputlock.held() and not inputlock.camera_needed())

    def enroll_owner(self, sample_count: int = 6, timeout: float = 30.0) -> None:
        if not self._operation_lock.acquire(blocking=False):
            raise PresenceError("another camera operation is already in progress")
        with self._lock:
            if self._closed:
                self._operation_lock.release()
                raise PresenceError("presence service is shutting down")
            self._operation_stop.clear()
            self._operation_thread = threading.current_thread()
        try:
            self._enroll_owner_operation(sample_count, timeout)
        finally:
            with self._lock:
                self._operation_thread = None
            self._operation_lock.release()

    def _enroll_owner_operation(self, sample_count: int, timeout: float) -> None:
        if not 3 <= sample_count <= _TEMPLATE_LIMIT:
            raise ValueError("sample_count must be between 3 and 12")
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be a positive finite number")
        with self._lock:
            was_enabled = self._enabled
            self._enabled = False
        self.stop(wait=True)
        try:
            self._capture_owner_samples(sample_count, timeout)
        finally:
            with self._lock:
                self._enabled = was_enabled and not self._closed
                should_restart = self._enabled and not self._pause_reasons
            if should_restart:
                self.start()

    def _discover_sources(self):
        from vision.camera_discovery import CameraSource, discover_cameras

        if self._custom_camera_hooks and self._winrt_enumerator is None:
            cameras = self._camera_lister()
            rgb_dev, ir_dev = classify_cameras(cameras)
            rgb_src = (
                CameraSource(
                    source_id=f"opencv:{rgb_dev.index}",
                    name=rgb_dev.name,
                    modality="rgb",
                    backend="opencv",
                    index=rgb_dev.index,
                )
                if rgb_dev is not None else None
            )
            ir_src = (
                CameraSource(
                    source_id=f"opencv:{ir_dev.index}",
                    name=ir_dev.name,
                    modality="ir",
                    backend="opencv",
                    index=ir_dev.index,
                )
                if ir_dev is not None else None
            )
            caps_info = {
                "rgb_available": rgb_src is not None,
                "ir_available": ir_src is not None,
                "rgb_name": rgb_src.name if rgb_src else "",
                "ir_name": ir_src.name if ir_src else "",
                "rgb_backend": rgb_src.backend if rgb_src else "",
                "ir_backend": ir_src.backend if ir_src else "",
                "winrt_status": "custom_hooks",
            }
            with self._lock:
                self._capabilities = caps_info
            return rgb_src, ir_src, cameras, caps_info

        report = discover_cameras(
            opencv_lister=self._camera_lister,
            winrt_enumerator=self._winrt_enumerator,
        )
        opencv_rgb = next((s for s in report.rgb_sources if s.backend == "opencv"), None)
        winrt_rgb = next((s for s in report.rgb_sources if s.backend == "winrt"), None)
        rgb_src = opencv_rgb or winrt_rgb
        winrt_ir = next((s for s in report.ir_sources if s.backend == "winrt"), None)
        opencv_ir = next((s for s in report.ir_sources if s.backend == "opencv"), None)
        ir_src = winrt_ir or opencv_ir
        devices = [
            {
                "index": s.index,
                "name": s.name,
                "modality": s.modality,
                "backend": s.backend,
                "source_id": s.source_id,
            }
            for s in report.sources
        ]
        caps_info = {
            "rgb_available": rgb_src is not None,
            "ir_available": ir_src is not None,
            "rgb_name": rgb_src.name if rgb_src else "",
            "ir_name": ir_src.name if ir_src else "",
            "rgb_backend": rgb_src.backend if rgb_src else "",
            "ir_backend": ir_src.backend if ir_src else "",
            "winrt_status": report.winrt_status,
        }
        with self._lock:
            self._capabilities = caps_info
        return rgb_src, ir_src, devices, caps_info

    def _open_source(self, source):
        try:
            from vision.camera_provider import open_camera_source
            return open_camera_source(
                source,
                opencv_opener=self._camera_opener,
                winrt_provider=self._winrt_provider,
            )
        except Exception as exc:
            raise PresenceError(f"{source.name} could not be opened: {exc}") from exc

    @staticmethod
    def _extract_embedding(models, frame, modality: str):
        if hasattr(models, "analyze"):
            obs, luma, std, raw_count = models.analyze(frame, modality=modality)
            feature = list(obs[0].embedding) if len(obs) == 1 else None
            return feature, (raw_count > 0), luma, std
        feature = models.embedding(frame)
        return feature, feature is not None, None, None

    def _capture_owner_samples(self, sample_count: int, timeout: float) -> None:
        with self._camera_lock:
            rgb_source, ir_source, _devices, _caps_info = self._discover_sources()
            if rgb_source is None:
                raise PresenceError("no RGB camera could be identified for enrollment")
            models = self._model_factory()
            caps = {}
            samples: dict[str, list[list[float]]] = {"rgb": [], "ir": []}
            deadline = time.monotonic() + timeout
            try:
                self._check_desktop_state()
                caps["rgb"] = self._open_source(rgb_source)
                if caps["rgb"] is None:
                    raise PresenceError(f"could not open {rgb_source.name}")
                self._check_desktop_state()
                self._emit(
                    camera_active=True, state="enrolling",
                    message=(
                        "Enrollment camera active; frames stay in memory and are not saved"
                    ),
                )
                if (
                    ir_source is not None
                    and ir_source.source_id != rgb_source.source_id
                    and self._get_ir_mode() != "disabled"
                ):
                    self._check_desktop_state()
                    try:
                        caps["ir"] = self._open_source(ir_source)
                    except PresenceError as exc:
                        print(f"[Presence] optional IR enrollment unavailable: {exc}")
                last_sample = 0.0
                while len(samples["rgb"]) < sample_count and time.monotonic() < deadline:
                    self._check_desktop_state()
                    ok, rgb_frame = caps["rgb"].read()
                    self._check_desktop_state()
                    if not ok or rgb_frame is None:
                        raise PresenceError("the RGB camera stopped returning frames")
                    now = time.monotonic()
                    if now - last_sample >= 0.6:
                        rgb_feature, _fd, _luma, _std = self._extract_embedding(
                            models, rgb_frame, "rgb",
                        )
                        if rgb_feature is not None:
                            samples["rgb"].append(rgb_feature)
                            last_sample = now
                        ir_cap = caps.get("ir")
                        if ir_cap is not None:
                            ir_ok, ir_frame = ir_cap.read()
                            if ir_ok and ir_frame is not None:
                                ir_feature, _ifd, _iluma, _istd = self._extract_embedding(
                                    models, ir_frame, "ir",
                                )
                                if ir_feature is not None:
                                    samples["ir"].append(ir_feature)
                        self._emit(
                            camera_active=True, state="enrolling",
                            message=f"Owner samples captured: {len(samples['rgb'])}/{sample_count}",
                        )
                    time.sleep(0.03)
                if len(samples["rgb"]) < sample_count:
                    raise PresenceError(
                        f"could not capture {sample_count} clear single-face samples before timeout"
                    )
                checked = {channel: items for channel, items in samples.items() if items}
                self.store.save(checked)
                counts = self._refresh_template_counts(checked)
                self._emit(
                    camera_active=True, state="enrollment_saved",
                    message=(
                        "Encrypted owner templates saved; releasing the camera. "
                        + ("IR samples included." if samples["ir"] else "RGB samples only.")
                    ),
                    enrolled=True,
                    template_counts=counts,
                )
            finally:
                self._release_cameras(caps)
                self._emit(
                    camera_active=False, state="enrollment_capture_ended",
                    message="Enrollment camera released",
                )
        counts = self._refresh_template_counts()
        self._emit(
            camera_active=False, state="enrolled",
            message=(
                "Owner enrolled locally; encrypted templates stored. "
                + ("IR samples included." if samples["ir"] else "RGB samples only.")
            ),
            enrolled=True,
            template_counts=counts,
        )

    def diagnose(self) -> dict:
        """Perform an explicitly requested desktop-session camera check."""
        if not self._operation_lock.acquire(blocking=False):
            raise PresenceError("another camera operation is already in progress")
        with self._lock:
            if self._closed:
                self._operation_lock.release()
                raise PresenceError("presence service is shutting down")
            self._operation_stop.clear()
            self._operation_thread = threading.current_thread()
        try:
            return self._diagnose_operation()
        finally:
            with self._lock:
                self._operation_thread = None
            self._operation_lock.release()

    def _diagnose_operation(self) -> dict:
        with self._lock:
            was_enabled = self._enabled
            self._enabled = False
        self.stop(wait=True)
        try:
            return self._run_diagnostic()
        finally:
            with self._lock:
                self._enabled = was_enabled and not self._closed
                should_restart = self._enabled and not self._pause_reasons
            if should_restart:
                self.start()

    def _run_diagnostic(self) -> dict:
        import cv2
        from vision.identity import frame_luma_and_std

        with self._camera_lock:
            rgb_source, ir_source, devices, caps_info = self._discover_sources()
            result = {
                "devices": devices,
                "capabilities": caps_info,
                "rgb": None,
                "ir": None,
                "simultaneous_capture": "not tested",
                "locked_session": "not tested by this desktop diagnostic",
                "display_off": "not tested by this desktop diagnostic",
                "sleep": "not tested; webcam monitoring is stopped on suspend",
            }
            opened = {}
            try:
                for label, source in (("rgb", rgb_source), ("ir", ir_source)):
                    self._check_desktop_state()
                    if source is None:
                        result[label] = "not identified by device name"
                        continue
                    try:
                        cap = self._open_source(source)
                    except PresenceError as exc:
                        result[label] = str(exc)
                        continue
                    if cap is None:
                        result[label] = f"could not open {source.name}"
                        continue
                    opened[label] = cap
                    self._emit(
                        camera_active=True, state="diagnostic",
                        message="Camera diagnostic active — frames are read locally and discarded",
                    )
                    ok, frame = cap.read()
                    self._check_desktop_state()
                    if not ok or frame is None:
                        result[label] = f"opened {source.name}, but no frame was returned"
                        continue
                    width = getattr(cap, "width", None) or int(
                        cap.get(cv2.CAP_PROP_FRAME_WIDTH) or frame.shape[1]
                    )
                    height = getattr(cap, "height", None) or int(
                        cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or frame.shape[0]
                    )
                    fps = (
                        float(cap.get(cv2.CAP_PROP_FPS) or 0)
                        if hasattr(cap, "get") else 0.0
                    )
                    luma, std = (
                        frame_luma_and_std(frame, cv2_module=cv2)
                        if hasattr(frame, "__array_interface__")
                        else (0.0, 0.0)
                    )
                    result[label] = {
                        "name": source.name,
                        "backend": source.backend,
                        "index": source.index,
                        "width": int(width),
                        "height": int(height),
                        "fps": float(fps),
                        "pixel_format": getattr(cap, "pixel_format", ""),
                        "frame_shape": tuple(int(v) for v in frame.shape),
                        "luma": round(luma, 2),
                        "std": round(std, 2),
                    }
                if rgb_source is not None and ir_source is not None:
                    rgb_ok = "rgb" in opened and isinstance(result["rgb"], dict)
                    ir_ok = "ir" in opened and isinstance(result["ir"], dict)
                    result["simultaneous_capture"] = (
                        "both cameras returned frames while open together"
                        if rgb_ok and ir_ok else "not available in this desktop-session test"
                    )
                else:
                    result["simultaneous_capture"] = "distinct RGB and IR devices not identified"
            finally:
                self._release_cameras(opened)
                self._emit(
                    camera_active=False, state="diagnostic_complete",
                    message="Camera diagnostic complete; no frames or recordings were saved",
                    diagnostic=result,
                )
        return result

    def delete_enrollment(self) -> None:
        if not self._operation_lock.acquire(blocking=False):
            raise PresenceError("another camera operation is already in progress")
        with self._lock:
            if self._closed:
                self._operation_lock.release()
                raise PresenceError("presence service is shutting down")
            self._operation_stop.clear()
            self._operation_thread = threading.current_thread()
        try:
            self._delete_enrollment_operation()
        finally:
            with self._lock:
                self._operation_thread = None
            self._operation_lock.release()

    def _delete_enrollment_operation(self) -> None:
        with self._lock:
            self._enabled = False
        self.stop(wait=True)
        with self._camera_lock:
            self.store.delete()
        counts = self._refresh_template_counts({})
        self._emit(
            camera_active=False, state="not_enrolled",
            message="Local owner enrollment removed", enrolled=False,
            template_counts=counts,
        )

    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._enabled = False
            self._operation_stop.set()
            operation = self._operation_thread
        self.stop(wait=True)
        if operation is not None and operation is not threading.current_thread():
            operation.join(timeout=3.0)
            if operation.is_alive():
                self._emit(
                    camera_active=self._camera_active, state="stopping",
                    message="Waiting for the local camera operation to stop",
                )
        if self._owned_presence_database is not None:
            with self._lock:
                camera_thread = self._thread
            active = (
                camera_thread is not None and camera_thread.is_alive()
            ) or (
                operation is not None and operation.is_alive()
            )
            if active:
                print("[Presence] keeping SQLite open until camera workers exit")
            else:
                self._owned_presence_database.close()
                self._owned_presence_database = None

    def _open_camera(self, index: int):
        try:
            from vision.camera_discovery import CameraSource
            from vision.camera_provider import OpenCVCameraProvider
            return OpenCVCameraProvider(
                opener=self._camera_opener,
            ).open(CameraSource(
                source_id=f"opencv:{index}",
                name=f"Camera {index + 1}",
                modality="rgb",
                backend="opencv",
                index=index,
            ))
        except Exception as exc:
            raise PresenceError(f"camera {index} could not be opened: {exc}") from exc

    @staticmethod
    def _release_cameras(caps: dict) -> None:
        for cap in caps.values():
            if cap is not None:
                try:
                    cap.release()
                except Exception as exc:
                    print(f"[Presence] camera release failed: {type(exc).__name__}: {exc}")
        caps.clear()

    def _monitor(self) -> None:
        with self._camera_lock:
            self._monitor_session()

    def _publish_transition(
        self, transition, *, camera_active: bool, message: str,
        force: bool = False, match=None,
    ) -> None:
        now = time.monotonic()
        with self._state_lock:
            self._persist_state_transition(transition)
            state_name = transition.state.value
            changed = state_name != self._last_machine_state
            self._last_machine_state = state_name
            session_id = self._active_session_id
            machine = self._state_machine
        heartbeat = (
            now - self._last_presence_emit
        ) >= self._presence_heartbeat_seconds
        if not (changed or force or transition.genuine_arrival or heartbeat):
            return
        self._last_presence_emit = now
        event = {
            "camera_active": camera_active,
            "state": state_name.lower(),
            "message": message,
            "enrolled": True,
            "present": transition.state.value == "OWNER_PRESENT",
            "genuine_arrival": transition.genuine_arrival,
            "arrival_reason": transition.reason,
            "absence_duration_seconds": transition.absence_duration_seconds,
            "session_id": session_id,
        }
        if machine is not None:
            event.update(presence_fields(machine, now))
        if match is not None:
            event.update({
                "similarity": match.best_score,
                "owner_hits": match.owner_hits,
                "observations": match.observations,
                "liveness": match.liveness,
            })
        self._emit(**event)

    def _run_ir_burst(
        self,
        ir_source,
        models,
        *,
        state_label: str,
        present: bool,
        max_frames: int = 3,
        max_seconds: float = 1.5,
    ) -> tuple[list[float] | None, bool, float | None, float | None, bool]:
        """Briefly open the IR camera for an on-demand burst and release it immediately."""
        ir_cap = None
        best_feature = None
        face_detected = False
        last_luma = None
        last_std = None
        got_frame = False
        try:
            ir_cap = self._open_source(ir_source)
            if ir_cap is None:
                return None, False, None, None, False
            self._emit(
                camera_active=True,
                state=state_label,
                message="Brief IR burst active — local matching only",
                ir_active=True,
                present=present,
            )
            deadline = time.monotonic() + max_seconds
            for _ in range(max_frames):
                if self._stop.is_set() or self._desktop_paused() or time.monotonic() >= deadline:
                    break
                ok, ir_frame = ir_cap.read()
                if not ok or ir_frame is None:
                    continue
                got_frame = True
                feature, fd, luma, std = self._extract_embedding(models, ir_frame, "ir")
                last_luma, last_std = luma, std
                if fd:
                    face_detected = True
                if feature is not None:
                    best_feature = feature
                    break
        except Exception as exc:
            print(f"[Presence] IR burst unavailable: {exc}")
        finally:
            if ir_cap is not None:
                try:
                    ir_cap.release()
                except Exception as exc:
                    print(f"[Presence] IR burst release failed: {type(exc).__name__}: {exc}")
            self._emit(
                camera_active=True,
                state=state_label,
                ir_active=False,
                present=present,
            )
        return best_feature, face_detected, last_luma, last_std, got_frame

    def _monitor_session(self) -> None:
        caps = {}
        camera_active = False
        from presence.state_machine import PresenceState
        from vision.camera_provider import ReconnectBackoff
        from vision.identity import FaceQualityPolicy, PersonDetector, RetractionDetector

        with self._state_lock:
            machine = self._state_machine
        if machine is None:
            self._prepare_state_machine()
            with self._state_lock:
                machine = self._state_machine
        matcher = MultiObservationMatcher()
        motion_gate = MotionGate()
        retraction_detector = RetractionDetector()
        inference_policy = AdaptiveInferencePolicy()
        reconnect_backoff = ReconnectBackoff()
        reconnect_attempt = 0
        quality_policy = FaceQualityPolicy()
        person_detector = None
        ir_source = None
        next_ir_burst_at = 0.0
        error_reported = False
        try:
            if self._stop.is_set():
                return
            templates = self.store.load()
            self._refresh_template_counts(templates)
            models = self._model_factory()
            pause_reported = False
            while not self._stop.is_set():
                paused = self._desktop_paused()
                if paused:
                    if camera_active:
                        self._release_cameras(caps)
                        camera_active = False
                    if not pause_reported:
                        with self._state_lock:
                            transition = machine.observe(PresenceObservation(
                                now=time.monotonic(),
                                camera_available=True,
                                os_locked="windows_locked" in self._pause_reasons,
                                display_off="display_off" in self._pause_reasons,
                                os_sleeping="system_sleep" in self._pause_reasons,
                            ))
                        self._publish_transition(
                            transition, camera_active=False,
                            message="Camera monitoring paused by Windows",
                        )
                    pause_reported = True
                    self._wait_interruptible(0.25)
                    continue
                pause_reported = False

                with self._lock:
                    settle_until = self._resume_settle_until
                remaining_settle = settle_until - time.monotonic()
                if remaining_settle > 0:
                    self._wait_interruptible(min(0.25, remaining_settle))
                    continue

                if not camera_active:
                    try:
                        rgb_source, ir_source, _devices, caps_info = self._discover_sources()
                        if rgb_source is None:
                            raise PresenceError("no RGB camera is available")
                        caps["rgb"] = self._open_source(rgb_source)
                        if caps["rgb"] is None:
                            raise PresenceError(f"could not open {rgb_source.name}")
                    except Exception as exc:
                        self._release_cameras(caps)
                        with self._state_lock:
                            transition = machine.observe(PresenceObservation(
                                now=time.monotonic(), camera_available=False,
                            ))
                        self._publish_transition(
                            transition, camera_active=False,
                            message=f"Camera unavailable; retrying: {exc}",
                            force=not error_reported,
                        )
                        error_reported = True
                        if self._wait_interruptible(reconnect_backoff.delay(reconnect_attempt)):
                            break
                        reconnect_attempt += 1
                        continue
                    camera_active = True
                    reconnect_attempt = 0
                    error_reported = False
                    matcher.reset()
                    retraction_detector.reset()
                    self._emit(
                        camera_active=True,
                        state=machine.state.value.lower(),
                        message=(
                            "RGB camera active (IR on-demand) — local presence matching only"
                            if caps_info.get("ir_available")
                            else "Camera active — local presence matching only"
                        ),
                        enrolled=True,
                        present=machine.state == PresenceState.OWNER_PRESENT,
                        ir_active=False,
                        capabilities=caps_info,
                    )
                if self._desktop_paused():
                    continue
                try:
                    rgb_ok, rgb_frame = caps["rgb"].read()
                except Exception as exc:
                    rgb_ok, rgb_frame = False, None
                    read_error = f"{type(exc).__name__}: {exc}"
                else:
                    read_error = "the RGB camera stopped returning frames"
                if not rgb_ok or rgb_frame is None:
                    self._release_cameras(caps)
                    camera_active = False
                    matcher.reset()
                    with self._state_lock:
                        transition = machine.observe(PresenceObservation(
                            now=time.monotonic(), camera_available=False,
                        ))
                    self._publish_transition(
                        transition, camera_active=False,
                        message=f"Camera recovering: {read_error}",
                        force=not error_reported,
                    )
                    error_reported = True
                    if self._wait_interruptible(reconnect_backoff.delay(reconnect_attempt)):
                        break
                    reconnect_attempt += 1
                    continue

                is_array = hasattr(rgb_frame, "__array_interface__")
                now = time.monotonic()
                if is_array and retraction_detector.observe(rgb_frame):
                    with self._state_lock:
                        was_retracted = machine.state == PresenceState.CAMERA_RETRACTED_OR_COVERED
                    confirmed_retracted = True
                    if not was_retracted and ir_source is not None and self._get_ir_mode() != "disabled":
                        _feat, ir_fd, _iluma, istd, ir_ok = self._run_ir_burst(
                            ir_source,
                            models,
                            state_label=machine.state.value.lower(),
                            present=machine.state == PresenceState.OWNER_PRESENT,
                            max_frames=2,
                            max_seconds=1.0,
                        )
                        if ir_ok and (ir_fd or (istd is not None and istd > 2.5)):
                            confirmed_retracted = False
                    if confirmed_retracted:
                        with self._state_lock:
                            transition = machine.observe(PresenceObservation(
                                now=now, camera_available=True, camera_retracted=True,
                            ))
                        self._publish_transition(
                            transition,
                            camera_active=True,
                            message="Camera retracted or covered — monitoring paused without departure",
                        )
                        if self._wait_interruptible(1.5):
                            break
                        continue

                try:
                    motion = motion_gate.observe(rgb_frame) if is_array else True
                except Exception as exc:
                    raise PresenceError(f"motion analysis failed: {exc}") from exc
                with self._state_lock:
                    current_state = machine.state
                if current_state in (
                    PresenceState.PAUSED_OS_LOCKED,
                    PresenceState.PAUSED_DISPLAY_OFF,
                    PresenceState.PAUSED_OS_SLEEPING,
                    PresenceState.CAMERA_RETRACTED_OR_COVERED,
                ):
                    with self._state_lock:
                        transition = machine.observe(PresenceObservation(now=now))
                        inference_policy = AdaptiveInferencePolicy()
                        motion_gate.reset()
                        matcher.reset()
                    self._publish_transition(
                        transition, camera_active=True,
                        message="Presence monitoring resumed",
                        force=True,
                    )
                    current_state = transition.state
                if not inference_policy.inference_due(
                    current_state, now, motion=motion,
                ):
                    with self._state_lock:
                        transition = machine.tick(now)
                    self._publish_transition(
                        transition, camera_active=True,
                        message="Presence state updated",
                    )
                    delay = (
                        1.0 / 6.0 if current_state == PresenceState.RECOGNIZING
                        else 1.0 if current_state in (
                            PresenceState.OWNER_PRESENT, PresenceState.OWNER_OBSCURED,
                        )
                        else 0.65
                    )
                    self._wait_interruptible(delay)
                    continue

                best = None
                face_detected = False
                rgb_luma = None
                if "rgb" in templates:
                    rgb_feature, rgb_face, rgb_luma, _rgb_std = self._extract_embedding(
                        models, rgb_frame, "rgb",
                    )
                    if rgb_face:
                        face_detected = True
                    if rgb_feature is not None:
                        face_detected = True
                        best = max(_similarity(rgb_feature, known) for known in templates["rgb"])

                ir_mode = self._get_ir_mode()
                low_light = rgb_luma is not None and rgb_luma < quality_policy.low_light_luma
                want_ir = (
                    ir_source is not None
                    and "ir" in templates
                    and ir_mode != "disabled"
                    and now >= next_ir_burst_at
                    and (
                        (ir_mode == "low_light_only" and low_light)
                        or (
                            ir_mode == "on_demand"
                            and (
                                low_light
                                or current_state == PresenceState.RECOGNIZING
                                or (face_detected and best is None)
                            )
                        )
                    )
                )
                if want_ir and not self._desktop_paused():
                    ir_feature, ir_face, _iluma, _istd, _ir_ok = self._run_ir_burst(
                        ir_source,
                        models,
                        state_label=machine.state.value.lower(),
                        present=machine.state == PresenceState.OWNER_PRESENT,
                    )
                    next_ir_burst_at = time.monotonic() + (
                        2.5 if current_state == PresenceState.RECOGNIZING else 5.0
                    )
                    if ir_face:
                        face_detected = True
                    if ir_feature is not None:
                        face_detected = True
                        ir_score = max(
                            _similarity(ir_feature, known) for known in templates["ir"]
                        )
                        best = ir_score if best is None else max(best, ir_score)

                if self._desktop_paused():
                    continue
                person_detected = False
                if (
                    is_array
                    and AdaptiveInferencePolicy.person_detector_due(
                        face_detected=face_detected,
                        motion=motion,
                        state=current_state,
                    )
                ):
                    if person_detector is None:
                        try:
                            person_detector = PersonDetector()
                        except Exception:
                            person_detector = False
                    if person_detector:
                        try:
                            person_detected = person_detector.detect(rgb_frame)
                        except Exception:
                            person_detected = False

                match = matcher.observe(best, now=now)
                observation = PresenceObservation(
                    now=now,
                    camera_available=True,
                    face_detected=face_detected or match.state == "UNIDENTIFIED_PERSON",
                    person_detected=person_detected,
                    owner_match=match.state == "OWNER_CONFIRMED",
                    unidentified=match.state == "UNIDENTIFIED_PERSON",
                )
                with self._state_lock:
                    transition = machine.observe(observation)
                message = {
                    PresenceState.OWNER_PRESENT: "Owner recognized locally",
                    PresenceState.OWNER_OBSCURED: "Owner is temporarily obscured or out of frame",
                    PresenceState.OWNER_ABSENT: "Owner absence confirmed",
                    PresenceState.UNIDENTIFIED_PERSON: "An unidentified person is visible",
                    PresenceState.RECOGNIZING: "Checking a detected face locally",
                    PresenceState.NO_PERSON: "No person detected",
                }.get(transition.state, "Local presence state updated")
                self._publish_transition(
                    transition, camera_active=True, message=message, match=match,
                )
                delay = (
                    1.0 / 6.0 if transition.state == PresenceState.RECOGNIZING
                    else 1.0 if transition.state in (
                        PresenceState.OWNER_PRESENT, PresenceState.OWNER_OBSCURED,
                    )
                    else 0.65
                )
                self._wait_interruptible(delay)
        except Exception as exc:
            self._emit(
                camera_active=self._camera_active, state="error",
                message=f"Presence monitoring stopped: {type(exc).__name__}: {exc}",
            )
        finally:
            self._release_cameras(caps)
            if camera_active:
                self._emit(camera_active=False, state="off", message="Camera released")
            with self._lock:
                restart = (
                    self._stop.is_set()
                    and self._enabled
                    and not self._pause_reasons
                    and not self._closed
                )
                if threading.current_thread() is self._thread:
                    self._thread = None
                if restart:
                    self._stop.clear()
            if restart:
                self.start()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="JARVIS local camera diagnostic")
    parser.add_argument(
        "--diagnose",
        action="store_true",
        help="open named camera devices briefly, read local frames, and report capabilities",
    )
    arguments = parser.parse_args()
    if not arguments.diagnose:
        parser.error("use --diagnose to perform a one-time camera check")
    diagnostic_service = PresenceService(on_event=_print_diagnostic)
    print(json.dumps(diagnostic_service.diagnose(), indent=2, default=list))
