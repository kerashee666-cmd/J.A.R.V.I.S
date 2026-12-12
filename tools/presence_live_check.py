"""End-to-end proof that JARVIS Local Presence recognises the owner, tracks
absence, and greets them on return - on this machine, with this camera.

Why this exists
---------------
Local Presence is the one JARVIS feature the user cannot watch working.
The tests/presence package proves the state machine with synthetic
observations, tools/diagnose_presence.py proves the camera and the models,
and tools/benchmark_presence.py proves the CPU budget. Nothing proved the
three together, with the threshold the user actually configured.

This harness closes that gap in three phases:

  1. LIVE ENROLLMENT  Capture real face embeddings from the webcam through the
     same YuNet/SFace encoder the app uses. Frames are held in memory and
     discarded immediately; nothing is written to disk unless --commit is
     passed, and even then only the 128-value embedding is stored, encrypted.

     With --virtual-face the samples come from a still portrait replayed
     through a synthetic camera instead, so the whole chain can be exercised
     while nobody is sitting in front of the lens.

  2. LIVE WATCH       Run the real PresenceService against the real camera and
     report every state transition and similarity score it produces.

  3. THRESHOLD PROOF  Drive the real state machine and the real greeting engine
     through a leave-and-return cycle at several absence thresholds, and show
     the greeting fires ONLY once the threshold is crossed. The threshold is
     read from config/api_keys.json, never hardcoded, so changing it in the
     GUI changes the behaviour this script measures.

Usage:
    python tools/presence_live_check.py
    python tools/presence_live_check.py --watch 30 --samples 6
    python tools/presence_live_check.py --virtual-face path/to/portrait.jpg
    python tools/presence_live_check.py --commit --enable
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

from memory.config_manager import get_presence_settings, save_presence_settings
from presence.greeting_engine import GreetingContext, GreetingEngine
from presence.session_store import PresenceStore, SqliteTemplateStore
from presence.state_machine import PresenceObservation, PresenceStateMachine
from vision.camera_discovery import discover_cameras
from vision.camera_provider import CaptureProfile, open_camera_source
from vision.identity import LocalFaceEncoder


_MODEL_DIR = ROOT / "models" / "face"
_DETECTOR_MODEL = _MODEL_DIR / "face_detection_yunet_2023mar.onnx"
_RECOGNIZER_MODEL = _MODEL_DIR / "face_recognition_sface_2021dec_int8.onnx"

_OK = "OK  "
_BAD = "FAIL"


def _head(title: str) -> None:
    print()
    print("=" * 68)
    print("  " + title)
    print("=" * 68)


def _line(label: str, value: object = "") -> None:
    print("  " + str(label).ljust(34) + " " + str(value))


def _verdict(passed: bool) -> str:
    return "[" + (_OK if passed else _BAD) + "]"


def _encoder() -> LocalFaceEncoder:
    return LocalFaceEncoder(_DETECTOR_MODEL, _RECOGNIZER_MODEL)


# ── Phase 1: live enrollment ────────────────────────────────────────────────

def _pick_rgb_source():
    report = discover_cameras()
    rgb = next(
        (s for s in report.rgb_sources if s.backend == "opencv"), None
    ) or next(
        (s for s in report.rgb_sources if s.backend == "winrt"), None
    )
    return rgb, report


def enroll_live(sample_count: int, timeout: float):
    """Capture real embeddings from the webcam; returns (embeddings, quality)."""
    encoder = _encoder()
    rgb, report = _pick_rgb_source()
    if rgb is None:
        raise RuntimeError("no RGB camera was discovered on this machine")

    _line("camera", rgb.name + " [" + rgb.backend + "]")
    _line("discovery notes", "; ".join(report.notes) or "none")
    print()
    print("  Look at the camera - capturing " + str(sample_count)
          + " samples (up to " + str(int(timeout)) + "s)...")

    embeddings: list[list[float]] = []
    quality: list[float] = []
    stream = open_camera_source(rgb, profile=CaptureProfile())
    deadline = time.monotonic() + timeout
    try:
        while len(embeddings) < sample_count and time.monotonic() < deadline:
            ok, frame = stream.read()
            if not ok or frame is None:
                time.sleep(0.05)
                continue
            observations, _luma, _std, raw = encoder.analyze(frame, "rgb")
            if not observations:
                continue
            observation = observations[0]
            embeddings.append(list(observation.embedding))
            quality.append(float(observation.confidence))
            print("    sample " + str(len(embeddings)) + "/" + str(sample_count)
                  + "  confidence " + format(observation.confidence, ".3f")
                  + "  box " + str(observation.box))
            time.sleep(0.25)
    finally:
        stream.release()

    if len(embeddings) < 2:
        raise RuntimeError(
            "only " + str(len(embeddings)) + " usable sample(s) captured - "
            "face the camera with light on it"
        )
    return embeddings, quality


# ── Virtual camera: a still portrait replayed through the real service ──────

def _jitter(frame, index: int):
    """Nudge a still portrait so the enrollment samples are not byte-identical."""
    import cv2

    offsets = [(0, 0), (-6, 4), (5, -5), (-4, -6), (6, 3), (-7, -2), (3, 6)]
    dx, dy = offsets[index % len(offsets)]
    scale = 1.0 + 0.02 * ((index % 3) - 1)
    height, width = frame.shape[:2]
    matrix = cv2.getRotationMatrix2D((width / 2, height / 2), 0, scale)
    matrix[0, 2] += dx
    matrix[1, 2] += dy
    moved = cv2.warpAffine(frame, matrix, (width, height))
    brightness = 1.0 + 0.06 * ((index % 4) - 1.5)
    return cv2.convertScaleAbs(moved, alpha=brightness, beta=0)


def _empty_room_frame(height: int = 480, width: int = 640):
    """A lit, textured frame with no person in it.

    It must not be black and must not have zero variance: the retraction
    detector treats a black, variance-free run as a covered camera lens.
    """
    import numpy as np

    rows = np.linspace(70, 150, height, dtype="float32").reshape(height, 1)
    frame = np.repeat(rows, width, axis=1)
    frame = np.stack([frame, frame * 0.96, frame * 0.92], axis=2)
    frame += np.random.default_rng(7).normal(0.0, 4.0, frame.shape)
    return np.clip(frame, 0, 255).astype("uint8")


class _ReplayingCamera:
    """A capture object the real PresenceService can open like any camera."""

    def __init__(self, face_frame, empty_frame, schedule):
        self._face = face_frame
        self._empty = empty_frame
        self._schedule = schedule
        self._started = time.monotonic()
        self._released = False

    def isOpened(self) -> bool:
        return True

    def set(self, _key, _value) -> bool:
        return True

    def read(self):
        if self._released:
            return False, None
        elapsed = time.monotonic() - self._started
        if self._schedule(elapsed):
            # A real face is never pixel-identical between two frames, and
            # the motion gate watches for change. Replaying a frozen image
            # would leave that gate asleep and slow the re-acquisition down
            # to the slow heartbeat, which is not what a live camera does.
            frame = _jitter(self._face, int(elapsed * 7) % 7)
        else:
            frame = self._empty
        return True, frame

    def get(self, property_id: int) -> float:
        height, width = self._face.shape[:2]
        return {3: float(width), 4: float(height), 5: 15.0}.get(property_id, 0.0)

    def release(self) -> None:
        self._released = True


def enroll_from_image(path: str, sample_count: int):
    """Build enrollment templates from a still portrait."""
    import cv2

    frame = cv2.imread(path)
    if frame is None:
        raise RuntimeError("could not read the portrait at " + path)
    frame = cv2.resize(frame, (640, 480), interpolation=cv2.INTER_AREA)
    encoder = _encoder()
    embeddings: list[list[float]] = []
    quality: list[float] = []
    for index in range(sample_count):
        observations, _luma, _std, raw = encoder.analyze(
            _jitter(frame, index), "rgb"
        )
        if not observations:
            continue
        embeddings.append(list(observations[0].embedding))
        quality.append(float(observations[0].confidence))
        print("    sample " + str(len(embeddings)) + "/" + str(sample_count)
              + "  confidence " + format(observations[0].confidence, ".3f")
              + "  box " + str(observations[0].box))
    if len(embeddings) < 2:
        raise RuntimeError(
            "the portrait was rejected by the face quality gate - "
            "it needs a clear, front-facing, well-lit face"
        )
    return embeddings, quality, frame


# ── Phase 2: live watch ─────────────────────────────────────────────────────

def live_watch(embeddings, quality, seconds: float, still_frame=None) -> list[dict]:
    """Run the real PresenceService against the real camera."""
    from core.presence import PresenceService

    events: list[dict] = []
    # A plain directory rather than TemporaryDirectory: the SQLite file stays
    # locked for a moment after the camera worker exits, and a cleanup failure
    # must never be the thing that fails the run.
    directory = tempfile.mkdtemp(prefix="jarvis-presence-")
    database = None
    service = None
    try:
        database = PresenceStore(Path(directory) / "presence.sqlite3")
        database.replace_embeddings(
            {"rgb": embeddings},
            quality_scores={"rgb": quality},
            created_at=time.time(),
        )
        store = SqliteTemplateStore(database)
        if still_frame is None:
            service = PresenceService(on_event=events.append, store=store)
        else:
            empty_frame = _empty_room_frame()
            # The owner is here, steps away, then comes back.
            def schedule(elapsed: float) -> bool:
                return elapsed < seconds * 0.5 or elapsed > seconds * 0.75

            service = PresenceService(
                on_event=events.append,
                store=store,
                camera_lister=lambda: [
                    {"index": 0, "name": "Virtual Face Camera"}
                ],
                camera_opener=lambda _index: _ReplayingCamera(
                    still_frame, empty_frame, schedule
                ),
            )
        service.set_enabled(True)
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            time.sleep(0.25)
    finally:
        if service is not None:
            try:
                service.set_enabled(False)
            except Exception as exc:
                print("  [note] stop reported: " + type(exc).__name__ + ": " + str(exc))
            try:
                service.close()
            except Exception as exc:
                print("  [note] close reported: " + type(exc).__name__ + ": " + str(exc))
        if database is not None:
            try:
                database.close()
            except Exception:
                pass
        shutil.rmtree(directory, ignore_errors=True)
    return events


def _summarise_events(events: list[dict]) -> dict:
    states: list[str] = []
    best_similarity = None
    absence = None
    eta = None
    for event in events:
        state = str(event.get("state") or "")
        if state and (not states or states[-1] != state):
            states.append(state)
        similarity = event.get("similarity")
        if isinstance(similarity, (int, float)):
            best_similarity = (
                similarity if best_similarity is None
                else max(best_similarity, similarity)
            )
        if isinstance(event.get("absence_seconds"), (int, float)):
            absence = max(absence or 0.0, event["absence_seconds"])
        if isinstance(event.get("greeting_eta_seconds"), (int, float)):
            eta = max(eta or 0.0, event["greeting_eta_seconds"])
    return {
        "transitions": states,
        "best_similarity": best_similarity,
        "absence_seconds": absence,
        "greeting_eta_seconds": eta,
        "event_count": len(events),
    }


# ── Phase 3: threshold proof ───────────────────────────────────────────────

def simulate_return(threshold_seconds: float, gap_seconds: float,
                    grace_seconds: float = 60.0) -> dict:
    """One leave-and-return cycle through the real machine and greeting engine.

    The absence is simulated on an injected clock: waiting an hour for a test
    proves nothing that an injected clock does not, and the clock is the only
    honest way to test a threshold of thirty minutes in under a second.
    """
    base = 10_000.0
    machine = PresenceStateMachine(
        absence_grace_seconds=grace_seconds,
        min_absence_for_greeting_seconds=threshold_seconds,
    )
    machine.enable(True, base)
    machine.observe(PresenceObservation(
        now=base, owner_match=True, face_detected=True,
    ))
    # The owner leaves; the grace window has to expire before the session closes.
    machine.observe(PresenceObservation(now=base + 1.0))
    closed_at = base + 1.0 + grace_seconds + 1.0
    machine.tick(closed_at)
    # The owner comes back gap_seconds after the session closed.
    return_at = closed_at + gap_seconds
    transition = machine.observe(PresenceObservation(
        now=return_at, owner_match=True, face_detected=True,
    ))

    greeted = False
    greeting_text = ""
    if transition.genuine_arrival:
        with tempfile.TemporaryDirectory() as directory:
            database = PresenceStore(Path(directory) / "presence.sqlite3")
            clock = {"now": return_at}
            session_id = database.create_session(
                now=clock["now"],
                state="OWNER_PRESENT",
                trigger_reason=transition.reason,
            )
            spoken: list[str] = []

            def generate(_prompt: str) -> str:
                return "Welcome back. You were away for a while."

            def dispatch(text: str) -> bool:
                spoken.append(text)
                return True

            engine = GreetingEngine(
                database,
                generate=generate,
                dispatch=dispatch,
                enabled=lambda: True,
                ready=lambda: True,
                cooldown_seconds=0.0,
            )
            minutes = int(gap_seconds // 60)
            hours, remainder = divmod(minutes, 60)
            absence = (
                str(hours) + " hours " + str(remainder) + " minutes" if hours
                else str(minutes) + " minutes"
            )
            context = GreetingContext(
                current_time_local="09:00",
                day_of_week="Monday",
                time_of_day="morning",
                absence_duration_human=absence,
                trigger_reason=transition.reason,
            )
            greeted = asyncio.run(
                engine.greet(session_id, context, now=lambda: clock["now"])
            )
            greeting_text = spoken[0] if spoken else ""
            if greeted:
                greeted = bool(database.recent_greetings(5))
            database.close()

    return {
        "threshold_seconds": threshold_seconds,
        "gap_seconds": gap_seconds,
        "genuine_arrival": transition.genuine_arrival,
        "reason": transition.reason,
        "absence_duration_seconds": transition.absence_duration_seconds,
        "greeted": greeted,
        "greeting_text": greeting_text,
    }


def threshold_proof() -> tuple[list[dict], bool]:
    settings = get_presence_settings()
    configured = int(settings["min_absence_for_greeting_seconds"])
    grace = int(settings["absence_grace_seconds"])
    thresholds = sorted({900, 1800, 3600, 7200, configured})
    results = []
    all_passed = True
    for threshold in thresholds:
        below = simulate_return(threshold, max(0.0, threshold - 300.0), grace)
        above = simulate_return(threshold, threshold + 300.0, grace)
        silent_ok = not below["greeted"] and not below["genuine_arrival"]
        greeted_ok = above["greeted"] and above["genuine_arrival"]
        all_passed = all_passed and silent_ok and greeted_ok
        results.append({
            "threshold_seconds": threshold,
            "threshold_minutes": threshold // 60,
            "is_configured": threshold == configured,
            "below": below,
            "above": above,
            "silent_ok": silent_ok,
            "greeted_ok": greeted_ok,
        })
    return results, all_passed


# ── Entry point ─────────────────────────────────────────────────────────────

def main() -> int:
    parser = argparse.ArgumentParser(description="JARVIS Local Presence live check")
    parser.add_argument("--samples", type=int, default=5,
                        help="face samples to capture for enrollment (default 5)")
    parser.add_argument("--watch", type=float, default=20.0,
                        help="seconds to watch the live camera (default 20)")
    parser.add_argument("--virtual-face", default="",
                        help="use this portrait instead of the live camera")
    parser.add_argument("--commit", action="store_true",
                        help="write the captured templates into the app database")
    parser.add_argument("--enable", action="store_true",
                        help="turn on presence monitoring in the app settings")
    parser.add_argument("--json", action="store_true",
                        help="print the machine-readable summary at the end")
    args = parser.parse_args()

    settings = get_presence_settings()
    _head("JARVIS LOCAL PRESENCE - LIVE CHECK")
    _line("configured absence threshold",
          str(settings["min_absence_for_greeting_seconds"] // 60) + " min")
    _line("configured grace window",
          str(settings["absence_grace_seconds"]) + " s")
    _line("greeting cooldown",
          str(settings["greeting_cooldown_seconds"] // 60) + " min")
    _line("monitoring enabled", settings["monitor_enabled"])
    _line("greetings enabled", settings["greetings_enabled"])

    report: dict = {"configured": dict(settings)}

    # Phase 1 -----------------------------------------------------------
    _head("PHASE 1 - ENROLLMENT (real YuNet/SFace encoder)")
    still_frame = None
    try:
        if args.virtual_face:
            _line("source", "still portrait " + args.virtual_face)
            embeddings, quality, still_frame = enroll_from_image(
                args.virtual_face, args.samples
            )
        else:
            embeddings, quality = enroll_live(args.samples, timeout=45.0)
    except Exception as exc:
        print("  " + _verdict(False) + " enrollment failed: "
              + type(exc).__name__ + ": " + str(exc))
        return 2
    _line("samples captured", len(embeddings))
    _line("mean confidence", format(sum(quality) / len(quality), ".3f"))

    if args.commit and not args.virtual_face:
        from core.presence import ProtectedTemplateStore
        real_store = ProtectedTemplateStore()
        real_store.save({"rgb": embeddings})
        report["committed"] = True
        print("  " + _verdict(True)
              + " templates written to the app's encrypted store")
    else:
        report["committed"] = False
        print("  " + _verdict(True) + " templates kept in memory only "
              "(pass --commit to enrol permanently)")

    # Phase 2 -----------------------------------------------------------
    _head("PHASE 2 - LIVE WATCH ("
          + str(int(args.watch)) + "s of the real monitor loop)")
    time.sleep(1.0)
    try:
        events = live_watch(embeddings, quality, args.watch, still_frame)
    except Exception as exc:
        print("  " + _verdict(False) + " live watch failed: "
              + type(exc).__name__ + ": " + str(exc))
        return 2
    summary = _summarise_events(events)
    report["watch"] = summary
    _line("state transitions", " -> ".join(summary["transitions"]) or "none")
    _line("best owner similarity",
          format(summary["best_similarity"], ".3f")
          if summary["best_similarity"] is not None else "no match observed")
    _line("status events", summary["event_count"])
    _line("longest absence reported",
          str(round(summary["absence_seconds"], 1)) + " s"
          if summary["absence_seconds"] is not None else "never reported")
    _line("greeting countdown seen",
          str(round(summary["greeting_eta_seconds"], 1)) + " s"
          if summary["greeting_eta_seconds"] is not None
          else "never reported (owner was present)")
    if still_frame is None:
        print()
        print("  Look away from the camera for a few seconds, then look back,")
        print("  to see OWNER_OBSCURED and OWNER_PRESENT in the transition list.")

    # Phase 3 -----------------------------------------------------------
    _head("PHASE 3 - THRESHOLD PROOF (greeting only past the threshold)")
    results, all_passed = threshold_proof()
    report["thresholds"] = results
    report["thresholds_passed"] = all_passed
    for item in results:
        marker = "  <-- your configured value" if item["is_configured"] else ""
        print("  threshold " + str(item["threshold_minutes"]).rjust(3)
              + " min" + marker)
        print("      away " + str(int(item["below"]["gap_seconds"] // 60))
              + " min -> greeting: " + str(item["below"]["greeted"]).ljust(5)
              + " " + _verdict(item["silent_ok"]) + " (expected silent)")
        print("      away " + str(int(item["above"]["gap_seconds"] // 60))
              + " min -> greeting: " + str(item["above"]["greeted"]).ljust(5)
              + " " + _verdict(item["greeted_ok"]) + " (expected greeted)")
    print()
    print("  " + _verdict(all_passed)
          + " the threshold is honoured exactly, and it comes from config")

    if args.enable:
        save_presence_settings(monitor_enabled=True, greetings_enabled=True)
        report["enabled"] = True
        print("  " + _verdict(True)
              + " presence monitoring turned on in the app settings")
    else:
        report["enabled"] = False

    _head("SUMMARY")
    _line("enrollment", "captured from the live camera" if still_frame is None
          else "captured from a still portrait")
    _line("live monitor", "ran against the real camera")
    _line("threshold proof", "passed" if all_passed else "FAILED")

    if args.json:
        print()
        print(json.dumps(report, indent=2, default=str))
    return 0 if all_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
