"""Answer only while the owner's face is in front of the camera.

What this is
------------
A gate on the microphone. When it is on, JARVIS is heard only while the local
face check says the owner is there: the camera, the YuNet/SFace models and
the templates that already exist for presence run exactly as they always do,
and this module only reads their answer. Nothing new is recorded, no frame is
saved, and no second camera is opened.

Why the face and not the voice
------------------------------
A voice print separates two people only when the recording is good enough.
Measured on a laptop microphone, it was not: the same person was rejected on
ordinary speech, and a lower bar would have let anyone in. A face, matched
against several enrolled samples, is a decision this project already trusts
for presence and for Face Lock. So the microphone now asks the face check,
which is the question it can actually answer.

How it decides
--------------
`allows()` is called on the microphone thread and is a single comparison
against a timestamp — no lock held for long, no work per block. A watcher
thread reads the presence service twice a second and records the moment the
owner was last seen. A short grace (1.5 s) covers a blink or a head turn; the
presence state machine already supplies its own slower hysteresis, so this
does not double it.

What happens when nobody is recognised
--------------------------------------
The audio is dropped inside this process. It is not transcribed, not sent and
not answered. If that lasts more than a couple of seconds the activity log
says so once, so a quiet assistant is explained instead of mysterious -
including the case where monitoring is off and the camera is not looking at
all.

The way back in
---------------
Push-to-talk bypasses the gate in main.py: a hand on the key is a deliberate
physical action. The setting is also a plain switch, and the plugin action
`owner_face` turns it on and off in words.
"""
from __future__ import annotations

import threading
import time
from typing import Callable


class FaceGate:
    """May the microphone be heard right now? Only while the owner is seen."""

    def __init__(
        self,
        *,
        enabled: bool = False,
        on_event: Callable[[str], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        service_getter: Callable[[], object] | None = None,
        grace: float = 1.5,
        poll: float = 0.5,
        quiet_after: float = 2.0,
        repeat_after: float = 180.0,
        warmup: float = 8.0,
        watcher: bool = True,
    ):
        self._enabled = bool(enabled)
        self._on_event = on_event or (lambda _text: None)
        self._clock = clock
        self._service = service_getter or _presence_service
        self._grace = max(0.0, float(grace))
        self._poll = max(0.1, float(poll))
        self._quiet_after = max(0.0, float(quiet_after))
        self._repeat_after = max(1.0, float(repeat_after))
        # The presence service is built a moment after this gate, and its
        # camera takes a few seconds to open and match. Complaining in that
        # window would describe a fault that is only startup.
        self._warmup = max(0.0, float(warmup))
        self._born = self._clock()
        # False in tests, which drive `_sample()` themselves. A thread reading
        # a test's own clock would race the test.
        self._watcher = bool(watcher)

        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

        self._visible_until = 0.0       # monotonic time the owner was last seen
        self._ever_seen = False
        self._state = "off"             # the presence service's own label
        self._camera = False
        self._enrolled = False
        self._blocked_since: float | None = None
        self._last_note = 0.0
        self._noted_blind = False        # have they been told they are not seen?
        self.blocked_blocks = 0
        if self._enabled:
            self.start()

    # ── switching it ────────────────────────────────────────────────────────

    @property
    def enabled(self) -> bool:
        return self._enabled

    def set_enabled(self, enabled: bool) -> bool:
        """Turn the gate on or off. Returns the state it settled into."""
        with self._lock:
            self._enabled = bool(enabled)
            self._visible_until = 0.0
            self._blocked_since = None
            self._last_note = 0.0
            self._noted_blind = False
        if self._enabled:
            self.start()
        return self._enabled

    def start(self) -> None:
        """Begin watching the presence service. Safe to call twice."""
        if not self._watcher:
            return
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop = threading.Event()
            thread = threading.Thread(
                target=self._watch, name="jarvis-face-gate", daemon=True,
            )
            self._thread = thread
        thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        self._thread = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)

    # ── the question the microphone asks ────────────────────────────────────

    def allows(self) -> bool:
        """True when the microphone may be heard right now.

        Cheap on purpose: this is called for every block of audio. With the
        gate off it answers True without touching anything.
        """
        if not self._enabled:
            return True
        with self._lock:
            allowed = self._clock() <= self._visible_until
        if not allowed:
            self.blocked_blocks += 1
        return allowed

    def status(self) -> dict:
        with self._lock:
            allowed = (not self._enabled) or (self._clock() <= self._visible_until)
            return {
                "enabled": self._enabled,
                "allowed": allowed,
                "camera_active": self._camera,
                "presence": self._state,
                "enrolled": self._enrolled,
            }

    def status_text(self) -> str:
        state = self.status()
        if not state["enabled"]:
            return "I listen to whoever speaks."
        if not state["enrolled"]:
            return ("You have no face enrolled yet, so I cannot answer only you. "
                    "Open SENSE and enroll your face first.")
        if state["allowed"]:
            return "I answer only you, and I can see you."
        if not state["camera_active"]:
            return ("I answer only you, but the camera is not watching, so I am "
                    "not listening. Turn presence monitoring on in SENSE.")
        return "I answer only you, and I cannot see you right now, so I am silent."

    # ── reading the presence service ────────────────────────────────────────

    def _watch(self) -> None:
        while not self._stop.is_set():
            try:
                self._sample()
            except Exception as exc:
                print(f"[FaceGate] watcher: {type(exc).__name__}: {exc}")
            self._stop.wait(self._poll)

    def _sample(self) -> None:
        service = None
        try:
            service = self._service()
        except Exception:
            service = None
        snapshot: dict = {}
        present = False
        if service is not None:
            try:
                snapshot = service.status_snapshot()
            except Exception:
                snapshot = {}
            try:
                present = bool(service.owner_present)
            except Exception:
                present = False
        now = self._clock()
        with self._lock:
            if snapshot:
                self._state = str(snapshot.get("state") or self._state or "unknown")
                if "camera_active" in snapshot:
                    self._camera = snapshot.get("camera_active") is True
                if "enrolled" in snapshot:
                    self._enrolled = bool(snapshot.get("enrolled"))
            if present:
                self._visible_until = now + self._grace
                self._ever_seen = True
                self._blocked_since = None
                if self._noted_blind:
                    self._noted_blind = False
                    self._last_note = now
                    announce = "I can see you again. Listening."
                else:
                    announce = ""
            else:
                announce = self._note_blind(now)
        if announce:
            self._announce(announce)

    def _note_blind(self, now: float) -> str:
        """What to say when the owner is not recognised, or "" for nothing."""
        if not self._enabled:
            return ""
        if now - self._born < self._warmup:
            return ""
        if now > self._visible_until:
            if self._blocked_since is None:
                self._blocked_since = now
            blocked_for = now - self._blocked_since
            repeat_due = (self._noted_blind
                          and now - self._last_note >= self._repeat_after)
            if blocked_for >= self._quiet_after and (
                not self._noted_blind or repeat_due
            ):
                self._noted_blind = True
                self._last_note = now
                if not self._camera:
                    return ("I am not listening: the camera is not watching. "
                            "Turn presence monitoring on in SENSE.")
                if not self._enrolled:
                    return ("I am not listening: no face of yours is enrolled. "
                            "Enroll it in SENSE first.")
                return "I am not listening: I cannot see you."
        return ""

    def _announce(self, message: str) -> None:
        try:
            self._on_event(message)
        except Exception:
            pass


def _presence_service():
    """The running presence service, or None. Imported late on purpose."""
    try:
        from core.presence import active_service
        return active_service()
    except Exception:
        return None


# ── The running gate, for the tool that switches it ──────────────────────────

_gate: FaceGate | None = None
_gate_lock = threading.Lock()


def active_gate() -> FaceGate | None:
    return _gate


def set_active_gate(gate: FaceGate | None) -> None:
    global _gate
    with _gate_lock:
        _gate = gate
