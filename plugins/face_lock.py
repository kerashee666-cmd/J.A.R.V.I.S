"""Face Lock - JARVIS's own input, held until the owner is recognised.

What this locks
---------------
JARVIS. The input lock (core/inputlock) covers the assistant's window, keeps
the microphone shut and refuses commands until the last holder lets go. That
is the same lock the setup drawer's UNLOCK PIN releases, so a PIN always
remains available as the way back in.

What this cannot lock
----------------------
The Windows session. Nothing a plugin does can authenticate on the Windows
secure desktop - the credential chain belongs to Windows Hello, which has its
own camera, its own matching and its own protection. For the machine itself,
use Settings - Accounts - Sign-in options - Windows Hello Face. This plugin
is for the assistant.

How it decides
--------------
It watches the local presence service, which already answers the only question
that matters: is the owner in front of the camera, and is it their face? The
frames never leave the machine and are never stored - only encrypted
templates are, under the Windows user's own DPAPI key.

How to use it
-------------
Say "lock the computer with face lock" to start it, "stop face lock" to let
it go, and "is face lock on" to ask. It also starts on its own when the
presence monitoring is already running and the owner asks JARVIS to watch.
"""
from __future__ import annotations

import threading
import time


PLUGIN = {
    "name": "face_lock",
    "description": (
        "Locks JARVIS's own input until the owner is recognised by the local "
        "camera, and releases it the moment they are seen again. Use this when "
        "the user asks to lock the computer with their face, to unlock it, or "
        "asks whether face lock is running. Do NOT use this for the Windows "
        "session itself - Windows Hello is a separate system setting and this "
        "plugin cannot touch it."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "start | stop | status",
            },
            "away_seconds": {
                "type": "INTEGER",
                "description": (
                    "How many seconds the owner must be gone before JARVIS "
                    "locks itself. Default 45."
                ),
            },
        },
        "required": ["action"],
    },
}


_OWNER = "face_lock"
_DEFAULT_AWAY_SECONDS = 45.0
_POLL_SECONDS = 2.0

_registry_lock = threading.Lock()
_watcher: "_Watcher | None" = None
_watcher_thread: threading.Thread | None = None
_watcher_stop: threading.Event | None = None


class _Watcher:
    """The decision, kept apart from the thread so it can be tested.

    Three answers come out of it: "lock", "unlock", or nothing at all. The
    third is the important one. While the camera is not running - Windows
    locked, the display off, monitoring switched off - nothing is known about
    the owner, so nothing is decided and the lock is left exactly as it was.
    """

    def __init__(self, *, away_seconds: float = _DEFAULT_AWAY_SECONDS):
        self.away_seconds = max(5.0, float(away_seconds))
        self.absent_since: float | None = None
        self.locked = False

    def update(self, snapshot: dict, now: float) -> str | None:
        """"lock", "unlock" or None, given the presence service's last event."""
        if not isinstance(snapshot, dict):
            return None
        if snapshot.get("camera_active") is not True:
            self.absent_since = None
            return None
        if snapshot.get("present") is True:
            self.absent_since = None
            if self.locked:
                self.locked = False
                return "unlock"
            return None
        if self.absent_since is None:
            self.absent_since = float(now)
            return None
        if not self.locked and (float(now) - self.absent_since) >= self.away_seconds:
            self.locked = True
            return "lock"
        return None


def _watch_loop(watcher: _Watcher, stop: threading.Event) -> None:
    from core import inputlock
    from core.presence import active_service

    while not stop.is_set():
        try:
            service = active_service()
            snapshot = service.status_snapshot() if service is not None else {}
            action = watcher.update(snapshot, time.monotonic())
            if action == "lock":
                inputlock.hold(
                    _OWNER,
                    title="FACE LOCK",
                    line="Only {who} may use JARVIS right now.",
                    fallback=True,
                    keeps_camera=True,
                )
                inputlock.show(
                    _OWNER,
                    title="FACE LOCK",
                    line="Only {who} may use JARVIS right now.",
                    tone="busy",
                    values={"who": "you"},
                )
            elif action == "unlock":
                inputlock.release(_OWNER)
        except Exception as exc:
            print(f"[FaceLock] watcher: {type(exc).__name__}: {exc}")
        stop.wait(_POLL_SECONDS)


def _start(away_seconds: float) -> str:
    global _watcher, _watcher_thread, _watcher_stop
    with _registry_lock:
        if _watcher is not None:
            return "Face Lock is already watching."
        watcher = _Watcher(away_seconds=away_seconds)
        stop = threading.Event()
        thread = threading.Thread(
            target=_watch_loop,
            args=(watcher, stop),
            name="jarvis-face-lock",
            daemon=True,
        )
        thread.start()
        _watcher = watcher
        _watcher_thread = thread
        _watcher_stop = stop
    return (
        "Face Lock is watching. I will lock myself after "
        + str(int(away_seconds)) + " seconds without you, and open again the "
        "moment I see you."
    )


def _stop() -> str:
    global _watcher, _watcher_thread, _watcher_stop
    with _registry_lock:
        watcher = _watcher
        stop_event = _watcher_stop
        _watcher = None
        _watcher_thread = None
        _watcher_stop = None
    if watcher is None:
        return "Face Lock was not running."
    try:
        from core import inputlock
        inputlock.release(_OWNER)
    except Exception:
        pass
    try:
        if stop_event is not None:
            stop_event.set()
    except Exception:
        pass
    return "Face Lock is off. I am yours whenever you want me."


def _status() -> str:
    from core.presence import active_service
    watcher = _watcher
    if watcher is None:
        return "Face Lock is not running."
    service = active_service()
    if service is None:
        return (
            "Face Lock is running, but local presence monitoring is not, so I "
            "have no camera to watch. Turn monitoring on first."
        )
    return (
        "Face Lock is running. I lock myself after "
        + str(int(watcher.away_seconds)) + " seconds without you."
    )


def run(parameters: dict, player=None, session_memory=None) -> str:
    """Start, stop or report on Face Lock. Never raises, never blocks long."""
    try:
        parameters = parameters if isinstance(parameters, dict) else {}
        action = str(parameters.get("action") or "status").strip().lower()
        raw_away = parameters.get("away_seconds")
        away = _DEFAULT_AWAY_SECONDS
        if raw_away is not None:
            try:
                away = max(5.0, min(3600.0, float(raw_away)))
            except (TypeError, ValueError):
                away = _DEFAULT_AWAY_SECONDS
        if action in ("start", "on", "enable", "lock"):
            reply = _start(away)
        elif action in ("stop", "off", "disable", "unlock"):
            reply = _stop()
        else:
            reply = _status()
    except Exception as exc:
        reply = f"Sir, Face Lock could not do that: {type(exc).__name__}: {exc}"
    if player:
        try:
            player.write_log("JARVIS: " + reply)
        except Exception:
            pass
    return reply
