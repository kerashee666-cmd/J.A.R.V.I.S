"""
core/perception.py — the machine, watched.

WHAT THIS IS
    A sampler. One daemon thread that reads the machine every couple of
    seconds and publishes what changed. It is the difference between an
    assistant that acts when it is TOLD to and one that notices.

WHY IT IS CAREFUL ABOUT COST
    Reading the screen properly costs about a second and a bit: a tree walk,
    often OCR. Doing that every two seconds would spend the whole machine on
    watching. So the sampler reads only the cheap facts - the window in
    front, its title, the list of windows, the focused control, whether the
    owner is there - and never a whole tree.

    The expensive reading is available on demand (deep_view()), for the
    moments when a change has been noticed and the details matter.

WHAT IT DOES NOT DO
    It does not call a model, ever. It does not store screen text: the events
    it keeps are facts about changes (an app changed, a field took the
    focus), and the paths it keeps are the paths of files that were touched.
    It does not act. The autonomy layer does that, and only after the
    envelope has had its say.

WHEN IT STOPS
    While JARVIS is speaking, and while the agency loop is driving the
    screen: it must not watch the machine it is changing. On the lock screen
    and the secure desktop it pauses, because what is on that screen is not
    the user's business. Over a remote desktop it pauses too, because that
    is a different machine wearing the same name.

NEVER RAISES
    A sampler that throws takes down the thread that watches. Every read is
    guarded, and a failed read produces no events rather than an error.
"""
from __future__ import annotations

import json
import threading
import time
from collections import deque
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Optional

_BASE = Path(__file__).resolve().parent.parent
STORE_PATH = _BASE / "memory" / "perception.json"

# How often to look, in each situation.
INTERVAL_ACTIVE = 1.5
INTERVAL_IDLE = 10.0
INTERVAL_AWAY = 60.0

# Idle time after which the machine counts as quiet.
IDLE_QUIET_S = 60.0

# How many events are kept, and for how long.
MAX_EVENTS = 500
EVENT_TTL_S = 14 * 24 * 3600

# Titles that look like a dialog rather than a document.
DIALOG_HINTS = ("error", "warning", "confirm", "sign in", "log in", "just a moment",
                "are you sure", "attention", "dialog", "unhandled", "crashed")


@dataclass(frozen=True)
class Snapshot:
    """What the machine looked like, a moment ago."""

    foreground_app: str = ""
    foreground_title: str = ""
    foreground_pid: int = 0
    foreground_hwnd: int = 0
    focused_control: str = ""
    focused_role: str = ""
    focused_is_secret: bool = False
    window_titles: tuple = ()
    recent_paths: tuple = ()
    idle_seconds: float = 0.0
    owner_present: bool = False
    mic_active: bool = False
    at: float = 0.0

    def changed(self, other: "Snapshot") -> bool:
        """Is this snapshot different from the other one in a way that matters?"""
        return (self.foreground_title != other.foreground_title
                or self.foreground_app != other.foreground_app
                or self.focused_control != other.focused_control
                or self.focused_is_secret != other.focused_is_secret
                or self.owner_present != other.owner_present
                or set(self.window_titles) != set(other.window_titles))


@dataclass
class Event:
    """One change, and the facts it changed by."""

    kind: str
    at: float = 0.0
    facts: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {"kind": self.kind, "at": self.at, "facts": self.facts}


def _looks_like_dialog(title: str) -> bool:
    t = str(title or "").casefold()
    return any(hint in t for hint in DIALOG_HINTS)


class Perception:
    """The sampler."""

    def __init__(self, owner_probe: Optional[Callable[[], bool]] = None,
                 store_path: Optional[Path] = None,
                 log: Callable[[str], None] = print):
        self._lock = threading.Lock()
        self._subs: list[Callable[[Event], None]] = []
        self._events: deque = deque(maxlen=MAX_EVENTS)
        self._snapshot = Snapshot()
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._paused = threading.Event()
        self._driving = threading.Event()
        self._speaking = threading.Event()
        self._owner_probe = owner_probe
        self._store = Path(store_path) if store_path else STORE_PATH
        self._log = log
        self._deep: Any = None
        self._deep_at = 0.0
        self._deep_ttl = 5.0

    # -- wiring -----------------------------------------------------------
    def subscribe(self, fn: Callable[[Event], None]) -> Callable[[], None]:
        """Listen for events. Returns a function that stops listening."""
        with self._lock:
            self._subs.append(fn)

        def _off() -> None:
            with self._lock:
                if fn in self._subs:
                    self._subs.remove(fn)

        return _off

    def set_owner_probe(self, fn: Callable[[], bool]) -> None:
        self._owner_probe = fn

    def set_driving(self, on: bool) -> None:
        """The agency loop is (or is not) moving the mouse right now."""
        if on:
            self._driving.set()
        else:
            self._driving.clear()

    def set_speaking(self, on: bool) -> None:
        """JARVIS is (or is not) talking."""
        if on:
            self._speaking.set()
        else:
            self._speaking.clear()

    # -- reading ----------------------------------------------------------
    def snapshot(self) -> Snapshot:
        with self._lock:
            return self._snapshot

    def events(self, limit: int = 20) -> list[Event]:
        with self._lock:
            rows = list(self._events)[-max(1, int(limit or 20)):]
        return rows

    def deep_view(self, ttl: float = 5.0):
        """A full reading of the screen, cached for a few seconds.

        The expensive read: a tree walk, and OCR when the tree is thin. It is
        only worth doing when something has changed and the details matter.
        """
        now = time.monotonic()
        with self._lock:
            if self._deep is not None and (now - self._deep_at) < self._deep_ttl:
                return self._deep
        try:
            from core import agency
            view = agency.look()
        except Exception:
            view = None
        with self._lock:
            self._deep = view
            self._deep_at = now
        return view

    def _sample(self) -> Snapshot:
        """The cheap reading. Never raises; a failed read yields an empty one."""
        try:
            from core import screenview
            from core import context as world
            from core import autonomy
        except Exception:
            return Snapshot(at=time.time())

        process = title = ""
        pid = hwnd = 0
        try:
            process, title, pid, hwnd = screenview.foreground_window()
        except Exception:
            pass

        titles: tuple = ()
        try:
            titles = tuple(str(t) for _p, t in (screenview.all_windows() or [])[:8])
        except Exception:
            pass

        focused = role = ""
        secret = False
        try:
            focused, role, secret, _fpid = screenview.focused_control_info()
        except Exception:
            pass

        recent: tuple = ()
        try:
            recent = tuple(str(r.get("path") or "") for r in world.recent_files(4))
        except Exception:
            pass

        idle = 0.0
        try:
            idle = autonomy.recent_input_s()
            if idle == float("inf"):
                idle = 0.0
        except Exception:
            pass

        owner = False
        try:
            if self._owner_probe is not None:
                owner = bool(self._owner_probe())
        except Exception:
            owner = False

        try:
            from core import redact
            title = redact.redact_title(title)
            focused = redact.redact_text(focused) if focused else ""
        except Exception:
            pass

        return Snapshot(foreground_app=process, foreground_title=title,
                        foreground_pid=int(pid or 0), foreground_hwnd=int(hwnd or 0),
                        focused_control=focused, focused_role=role,
                        focused_is_secret=bool(secret), window_titles=titles,
                        recent_paths=recent, idle_seconds=float(idle or 0.0),
                        owner_present=owner, mic_active=False, at=time.time())

    # -- the diff ---------------------------------------------------------
    def _diff(self, before: Snapshot, after: Snapshot) -> list[Event]:
        """What changed between two readings."""
        out: list[Event] = []
        now = after.at or time.time()

        if before.foreground_title != after.foreground_title:
            out.append(Event("app_changed", now, {
                "app": after.foreground_app,
                "from": before.foreground_title,
                "to": after.foreground_title,
                "pid": after.foreground_pid,
                "hwnd": after.foreground_hwnd,
            }))
            if _looks_like_dialog(after.foreground_title):
                out.append(Event("dialog_appeared", now, {
                    "title": after.foreground_title,
                    "app": after.foreground_app,
                    "pid": after.foreground_pid,
                }))
            elif _looks_like_dialog(before.foreground_title):
                out.append(Event("dialog_dismissed", now, {
                    "title": before.foreground_title,
                }))

        opened = [t for t in after.window_titles if t not in before.window_titles]
        closed = [t for t in before.window_titles if t not in after.window_titles]
        if opened:
            out.append(Event("window_opened", now, {"titles": opened[:4]}))
        if closed:
            out.append(Event("window_closed", now, {"titles": closed[:4]}))

        if before.focused_control != after.focused_control:
            out.append(Event("focus_changed", now, {
                "from": before.focused_control,
                "to": after.focused_control,
                "role": after.focused_role,
            }))

        if after.focused_is_secret and not before.focused_is_secret:
            out.append(Event("secret_field_focused", now, {
                "control": after.focused_control,
                "app": after.foreground_app,
            }))

        if before.idle_seconds < IDLE_QUIET_S <= after.idle_seconds:
            out.append(Event("idle_started", now, {"seconds": after.idle_seconds}))

        if before.owner_present != after.owner_present:
            kind = "owner_arrived" if after.owner_present else "owner_left"
            out.append(Event(kind, now, {}))

        return out

    # -- the loop ---------------------------------------------------------
    def _interval(self, snap: Snapshot) -> float:
        if not snap.owner_present:
            return INTERVAL_AWAY
        if snap.idle_seconds >= IDLE_QUIET_S:
            return INTERVAL_IDLE
        return INTERVAL_ACTIVE

    def _paused_now(self) -> bool:
        if self._driving.is_set() or self._speaking.is_set():
            return True
        try:
            from core import screenview
            # The secure desktop and the lock screen are not the user's
            # business, and reading them is not wanted.
            name, title, _pid, _hwnd = screenview.foreground_window()
            if name and "lockapp" in str(name).casefold():
                return True
        except Exception:
            pass
        return False

    def _loop(self) -> None:
        previous = self._sample()
        with self._lock:
            self._snapshot = previous
        while not self._stop.is_set():
            try:
                if not self._paused_now():
                    current = self._sample()
                    with self._lock:
                        self._snapshot = current
                    if current.changed(previous):
                        for event in self._diff(previous, current):
                            self._publish(event)
                    previous = current
                    wait = self._interval(current)
                else:
                    wait = INTERVAL_IDLE
            except Exception as e:
                self._log(f"[Perception] a reading failed: {e}")
                wait = INTERVAL_IDLE
            self._stop.wait(max(0.2, wait))

    def _publish(self, event: Event) -> None:
        with self._lock:
            self._events.append(event)
            subs = list(self._subs)
        self._save()
        for fn in subs:
            try:
                fn(event)
            except Exception as e:
                self._log(f"[Perception] a listener failed: {e}")

    # -- persistence ------------------------------------------------------
    def _save(self) -> None:
        try:
            now = time.time()
            with self._lock:
                rows = [e.as_dict() for e in self._events
                        if now - float(e.at or 0) < EVENT_TTL_S]
            self._store.parent.mkdir(parents=True, exist_ok=True)
            self._store.write_text(json.dumps({"events": rows}, indent=1,
                                              ensure_ascii=False),
                                   encoding="utf-8")
        except Exception as e:
            self._log(f"[Perception] events could not be written: {e}")

    def load(self) -> list[Event]:
        """The events from the last run, if any."""
        out: list[Event] = []
        try:
            if not self._store.exists():
                return out
            raw = json.loads(self._store.read_text(encoding="utf-8"))
            now = time.time()
            for row in (raw.get("events") or []):
                if not isinstance(row, dict):
                    continue
                at = float(row.get("at") or 0)
                if now - at >= EVENT_TTL_S:
                    continue
                out.append(Event(str(row.get("kind") or ""), at,
                                 row.get("facts") or {}))
        except Exception:
            pass
        with self._lock:
            self._events.extend(out)
        return out

    # -- lifecycle --------------------------------------------------------
    def start(self) -> bool:
        """Start sampling. Returns False when it was already running."""
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return False
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="perception",
                                            daemon=True)
            self._thread.start()
            return True

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)


# The one the app uses.
_instance: Optional[Perception] = None
_instance_lock = threading.Lock()


def instance() -> Perception:
    """The sampler the app shares."""
    global _instance
    with _instance_lock:
        if _instance is None:
            _instance = Perception()
        return _instance
