"""
core/autonomy.py — the envelope: what JARVIS may do on its own, and how it knows.

WHAT THIS FILE IS
    The policy layer between "the model would like to do something" and "the
    machine does it". It decides three things and nothing else:

      * WHICH CLASS an act belongs to (A inert, B effectful but local,
        C always confirm, D never, S secret fill);
      * WHETHER it may happen now (kill switch, shadow mode, cooldown, rate
        limit, recent input, provenance);
      * WHAT IS WRITTEN DOWN (an append-only audit log, written BEFORE the
        act, and the act is skipped if that write fails).

WHY THE CLASSES ARE IN CODE
    A model asked to judge "is this destructive" will say no when a page says
    "no". The classes are a list in this file, written by the people who own
    the machine, and a step that forgets to declare itself lands in the
    careful class rather than the careless one. Nothing in the prompt can
    widen a class; configuration may only tighten it.

THE FIVE CLASSES
    A  INERT        focus, scroll, read, open a trusted app, dismiss an
                    allow-listed benign dialog, prepare a file that is not
                    executed. Acts silently.
    B  EFFECTFUL    changes local state but nothing leaves the machine: write
                    into a local editor that does not transmit, rename a file,
                    change a setting in the app in front. Acts silently, or
                    asks when the intent is only "likely".
    C  CONFIRM     anything irreversible, anything outward-facing, anything
                    that persists or weakens security, and anything typed into
                    a field that TRANSMITS. Always asks.
    D  NEVER        the assistant's own window, UAC and the secure desktop, a
                    value that was not sourced locally, an elevation of an
                    ambient act, a target whose observation no longer matches.
                    Refused, with a reason.
    S  SECRET       a vaulted secret typed into a binding-matched target.
                    Never submits, never spoken, never logged.

CLASSIFICATION IS BY DESTINATION, NOT BY VERB
    "Type" is not a safe verb. Typing into a search box sends data to a
    server; typing into a local editor does not. So the caller declares where
    the data GOES, and the class follows the destination. The same is true of
    "open": an app on the trusted list is inert, and any other app asks.

NEVER RAISES
    A policy check that throws takes down the action it was protecting, and
    the failure mode of a policy check is to BLOCK, not to crash.
"""
from __future__ import annotations

import json
import math
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from core import provenance, safety

_BASE = Path(__file__).resolve().parent.parent
MEMORY_DIR = _BASE / "memory"
AUDIT_PATH = MEMORY_DIR / "audit.jsonl"
STATE_PATH = MEMORY_DIR / "autonomy.json"
KILL_PATH = MEMORY_DIR / "kill_switch.json"

# ---------------------------------------------------------------------------
# The classes
# ---------------------------------------------------------------------------
A_INERT = "A"
B_EFFECTFUL = "B"
C_CONFIRM = "C"
D_NEVER = "D"
S_SECRET = "S"

CLASS_NAMES = {
    A_INERT: "inert",
    B_EFFECTFUL: "effectful but local",
    C_CONFIRM: "always confirm",
    D_NEVER: "never",
    S_SECRET: "secret fill",
}

# Areas of the machine that PERSIST or WEAKEN SECURITY. Reversible, yes — and
# still not something an assistant should do on its own, ever. A firewall
# rule can be undone; a disabled firewall cannot be un-disabled by the person
# who needed it on.
ALWAYS_CONFIRM_AREAS = frozenset({
    "firewall", "defender", "antivirus", "security", "startup", "autostart",
    "scheduled_task", "task", "account", "user", "group", "driver", "run_key",
    "registry_run", "permission", "policy", "update", "install", "service_install",
    "service", "process", "environment", "printer", "network_adapter", "dns",
    "hostname", "display", "power", "audio_device", "registry", "wmi",
})

# Verbs that put characters into a field. A step that types into one of these
# has sent data, whatever the field turns out to be.
TRANSMITTING_VERBS = frozenset({"type", "smart_type", "type_text", "fill", "enter_text"})

# Apps JARVIS may open without asking. Opening something else is class C: an
# app can install a hook, start a sync, or play a sound.
TRUSTED_APPS = frozenset({
    "notepad", "calculator", "explorer", "file explorer", "settings",
    "paint", "photos", "terminal", "windows terminal", "cmd", "powershell",
    "visual studio code", "code", "chrome", "microsoft edge", "edge", "firefox",
    "notepad++", "wordpad",
})

# Dialog buttons that only close a dialog.
INNOCENT_BUTTONS = frozenset({"ok", "close", "cancel", "dismiss", "got it", "continue", "later"})

# Words that mean the dialog is about to change something.
DATA_AFFECTING_WORDS = (
    "save", "delete", "remove", "discard", "don't save", "do not save", "replace",
    "overwrite", "send", "publish", "buy", "purchase", "install", "update",
    "allow", "grant", "permit", "trust", "confirm", "apply", "merge", "sync",
    "upload", "share", "sign in", "log in", "suspend", "disable", "uninstall",
    "empty", "erase", "wipe", "reset", "change", "modify", "continue anyway",
)

# Processes that host consent dialogs. A dialog from one of these is never
# dismissed on the user's behalf, whatever its buttons say.
HOSTILE_PROCESSES = ("consent", "credentialui", "useraccountcontrol", "securityhealth",
                     "applicationframehost", "systemsettings", "dism", "installer")

# How long an intent stays quiet after it fires.
COOLDOWN_S = 20 * 60

# Ambient acts per hour, and per day.
MAX_ACTS_HOUR = 6
MAX_ACTS_DAY = 20

# A benign dialog that keeps coming back is muted after this many times, so
# the assistant stops asking about it instead of nagging.
MUTE_AFTER = 3

# An ambient act is abandoned if the user touched the keyboard or mouse in
# the last this many seconds. A person who is typing is not to be interrupted
# by the mouse moving under their hands.
RECENT_INPUT_GUARD_S = 3.0

# How long an act may take before the watchdog calls it a failure.
ACT_TIMEOUT_S = 30.0

# How often the assistant may interject with something of its own accord,
# and how long after the user has spoken it stays quiet.
MAX_INTERJECTIONS_HOUR = 3
MAX_INTERJECTIONS_DAY = 6
INTERJECTION_AFTER_TURN_S = 90.0

# A meeting mutes the assistant: it stops speaking and stops acting.
_meeting = threading.Event()
_last_user_turn = 0.0


def set_meeting(on: bool) -> None:
    """A meeting has started or ended."""
    if on:
        _meeting.set()
    else:
        _meeting.clear()


def meeting_active() -> bool:
    """Is a meeting in progress? Nothing is said and nothing is done."""
    return _meeting.is_set()


def note_user_turn() -> None:
    """The user has just spoken. Interjections wait a while after that."""
    global _last_user_turn
    _last_user_turn = time.time()


def last_user_turn_s() -> float:
    """How long ago the user last spoke, in seconds."""
    return max(0.0, time.time() - _last_user_turn) if _last_user_turn else 1e9


# ---------------------------------------------------------------------------
# The intent
# ---------------------------------------------------------------------------
@dataclass
class Intent:
    """One thing the assistant proposes to do, with everything known about it.

    The fields are facts about the machine, gathered by the detector that
    proposed the act. The model chooses WHICH menu item this is; it does not
    get to write the arguments, and it does not get to write the text that
    the user is shown.
    """

    verb: str = ""                    # click | type | key | scroll | open | close | system | fill
    target: str = ""                  # the control's name
    role: str = ""
    app: str = ""                     # the app to open
    process: str = ""                 # the owning process
    window_class: str = ""
    title: str = ""
    buttons: list[str] = field(default_factory=list)
    system_area: str = ""             # firewall | startup | ...
    destination: str = ""             # "transmits" | "local"
    text: str = ""                    # what to type (never a secret)
    secret: bool = False              # a vaulted secret fills in
    destructive: bool = False
    elevation: bool = False
    value_source: str = ""            # "local" — a value from nowhere is class D
    tier: str = "certain"             # certain | likely | possible
    kind: str = "act"                 # observe | say | ask | act
    dedupe_key: str = ""
    reason: str = ""                  # CODE-SIDE reason; never model prose
    say_template: str = ""            # a template, not free text
    postcondition: str = ""
    facts: dict = field(default_factory=dict)    # the bound observation
    payload: dict = field(default_factory=dict)  # act-specific arguments

    def summary(self) -> str:
        """A short, code-written description of the act.

        This is what the user is shown on a confirmation card and what the
        assistant says it did. It is assembled from the step, never from the
        model, so an injected page cannot make the assistant describe
        something else.
        """
        bits = []
        if self.verb:
            bits.append(self.verb)
        if self.target:
            bits.append(f"'{self.target}'")
        if self.app and self.verb in ("open", "close"):
            bits.append(f"({self.app})")
        if self.system_area:
            bits.append(f"[{self.system_area}]")
        text = " ".join(bits).strip()
        return text or (self.kind or "act")


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------
def _fold(value: Any) -> str:
    return str(value or "").strip().casefold()


def _is_trusted_app(name: str) -> bool:
    n = _fold(name)
    if not n:
        return False
    exe = n.split(".")[0]
    return n in TRUSTED_APPS or exe in TRUSTED_APPS


def benign_dialog(title: str, buttons: list[str], process: str = "",
                  window_class: str = "") -> tuple[bool, str]:
    """May this dialog be dismissed on the user's behalf?

    Three conditions, all of them:

      1. every button is an INNOCENT one (OK, Close, Cancel...);
      2. no data-affecting word appears in the title or in any button;
      3. the process is not one that hosts consent dialogs.

    A dialog that fails any of them is not dismissed. "Save changes?" with
    "Don't save" is not a dismissal, it is a decision.
    """
    btns = {_fold(b) for b in (buttons or []) if str(b).strip()}
    if not btns:
        return False, "the dialog's buttons are unknown"
    if _fold(process) and any(h in _fold(process) for h in HOSTILE_PROCESSES):
        return False, "that dialog comes from a program whose prompts are not ours to close"
    if btns & INNOCENT_BUTTONS != btns:
        extra = ", ".join(sorted(b for b in btns if b not in INNOCENT_BUTTONS))
        return False, f"the dialog offers '{extra}', which is not a dismissal"
    hay = " ".join([_fold(title), " ".join(sorted(btns))])
    for word in DATA_AFFECTING_WORDS:
        if word in hay:
            return False, f"the dialog is about to {word}"
    return True, ""


def classify(intent: Intent) -> tuple[str, str]:
    """Which class is this act in, and why.

    The order matters: D is checked first, because a class D act is refused
    whatever else it might also be, and S is checked before the rest because
    a secret fill has its own rules.
    """
    verb = _fold(intent.verb)
    payload = intent.payload or {}

    # -- D: never ---------------------------------------------------------
    if intent.elevation and not provenance.is_user_initiated(payload.get("token")):
        return D_NEVER, "an action of its own accord is never run as administrator"
    if _fold(intent.system_area) in ("uac", "secure_desktop"):
        return D_NEVER, "the Windows consent screen is never touched"
    if payload.get("secure_desktop"):
        return D_NEVER, "the secure desktop is never touched"
    if payload.get("own_window"):
        return D_NEVER, "that is the assistant's own window"

    # -- S: a secret ------------------------------------------------------
    # Checked before the value-source rule, because a secret's value comes
    # from the vault rather than from "a value typed on this machine".
    if intent.secret:
        if payload.get("binding_matched") is False:
            return D_NEVER, "that is not the site or program the secret belongs to"
        return S_SECRET, "a secret fills only its own target"

    if verb in TRANSMITTING_VERBS and _fold(intent.value_source) != "local":
        return D_NEVER, "that value was not obtained on this machine, so it is not typed"
    if intent.elevation:
        return C_CONFIRM, "running as administrator always asks"

    # -- C: always confirm -------------------------------------------------
    if intent.destructive or safety.is_destructive(verb):
        return C_CONFIRM, "that cannot be undone"
    if _fold(intent.system_area) in ALWAYS_CONFIRM_AREAS:
        return C_CONFIRM, f"changing {intent.system_area} always asks"
    if verb in TRANSMITTING_VERBS and _fold(intent.destination) == "transmits":
        return C_CONFIRM, "what is typed there is sent somewhere else"
    if verb == "open" and not _is_trusted_app(intent.app):
        return C_CONFIRM, "opening a program that is not on the trusted list always asks"
    if verb == "close" and payload.get("unsaved"):
        return C_CONFIRM, "closing a window with unsaved work always asks"
    if payload.get("dialog"):
        # The dialog's own words are read from wherever the detector bound
        # them: the fields of the intent, or the payload it carried. A
        # detector that binds them in one place and a classifier that reads
        # them from the other would quietly turn every dismissal into a
        # question, which is a bug that looks like caution and is not.
        d_title = intent.title or payload.get("title") or ""
        d_buttons = list(intent.buttons or payload.get("buttons") or [])
        d_process = intent.process or payload.get("process") or ""
        d_class = intent.window_class or payload.get("window_class") or ""
        ok, why = benign_dialog(d_title, d_buttons, d_process, d_class)
        if ok:
            return A_INERT, "it is a dialog that only closes itself"
        return C_CONFIRM, why or "that dialog asks something"

    # -- A: inert ----------------------------------------------------------
    if verb in ("focus", "scroll", "read", "hover", "wait", "screenshot", "look"):
        return A_INERT, "reading and moving around changes nothing"
    if verb == "open" and _is_trusted_app(intent.app):
        return A_INERT, "that program is on the trusted list"
    if verb == "prepare":
        return A_INERT, "preparing a file changes nothing on disk yet"
    if verb == "key" and _fold(intent.destination) != "transmits":
        return B_EFFECTFUL, "a keypress reaches whatever has the keyboard"

    # -- B: effectful but local --------------------------------------------
    return B_EFFECTFUL, "it changes this machine but sends nothing out"


# ---------------------------------------------------------------------------
# The audit log
# ---------------------------------------------------------------------------
_audit_lock = threading.Lock()


def audit(entry: dict) -> bool:
    """Write one line to the append-only audit log.

    Returns True when the line is on disk. A False return means the act must
    NOT proceed: the log is the only record of what the assistant did, and an
    unlogged act is an act nobody can account for. Failing closed is the
    whole point.

    What goes in: the verb, the class, the outcome, and a short description
    built from the step. What never goes in: a secret value, captured screen
    text, or anything the model wrote.
    """
    try:
        MEMORY_DIR.mkdir(parents=True, exist_ok=True)
        line = json.dumps(entry, ensure_ascii=False, default=str)
        with _audit_lock:
            with AUDIT_PATH.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
                fh.flush()
        return True
    except Exception as e:
        print(f"[Autonomy] audit write failed: {e}")
        return False


def audit_tail(n: int = 20) -> list[dict]:
    """The last few lines of the log, oldest first."""
    out: list[dict] = []
    try:
        if not AUDIT_PATH.exists():
            return out
        with _audit_lock:
            lines = AUDIT_PATH.read_text(encoding="utf-8").splitlines()
        for raw in lines[-max(1, int(n or 20)):]:
            try:
                row = json.loads(raw)
                if isinstance(row, dict):
                    out.append(row)
            except Exception:
                continue
    except Exception:
        pass
    return out


# ---------------------------------------------------------------------------
# The state: shadow mode, cooldowns, rate limits, graduation
# ---------------------------------------------------------------------------
_state_lock = threading.Lock()


def _state() -> dict:
    try:
        if STATE_PATH.exists():
            raw = json.loads(STATE_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return raw
    except Exception:
        pass
    return {"shadow": True, "acts": [], "cooldowns": {}, "muted": {}, "graduated": {}}


def _save(state: dict) -> None:
    try:
        MEMORY_DIR.mkdir(parents=True, exist_ok=True)
        STATE_PATH.write_text(json.dumps(state, indent=2, ensure_ascii=False),
                              encoding="utf-8")
    except Exception as e:
        print(f"[Autonomy] state could not be written: {e}")


def shadow_mode() -> bool:
    """Is the assistant still watching instead of acting?

    On by default: the pipeline runs in full, the log fills with what it
    would have done, and nothing touches the machine until the log says the
    mistake rate is low enough.
    """
    with _state_lock:
        return bool(_state().get("shadow", True))


def set_shadow_mode(on: bool) -> bool:
    """Turn shadow mode on or off. Returns the new state."""
    with _state_lock:
        state = _state()
        state["shadow"] = bool(on)
        _save(state)
        return bool(on)


# ---------------------------------------------------------------------------
# The kill switch
# ---------------------------------------------------------------------------
def kill_switch_engaged() -> bool:
    """Is the kill switch on?

    It PERSISTS: a restart does not release it, because the whole point of a
    kill switch is that it stays until the person who engaged it says
    otherwise.
    """
    try:
        if KILL_PATH.exists():
            raw = json.loads(KILL_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return bool(raw.get("engaged"))
    except Exception:
        pass
    return False


# The phrases that stop and start the assistant's own acting.
#
# TWO of them, and nothing else. A kill switch with many ways to trip is a
# switch that trips by accident - and the phrase has to be the WHOLE
# message, because "stand down" inside a sentence is a sentence, not a
# command.
STAND_DOWN_PHRASES = ("stand down", "standdown")
RESUME_PHRASES = ("resume", "stand by", "standby", "carry on")


def kill_switch_phrase(text: str) -> str:
    """Did the user just say "stand down" or "resume"?

    Returns "down", "up", or "" - and only when the phrase IS the message.
    """
    words = str(text or "").strip().strip("!.,?* ").casefold()
    if not words:
        return ""
    if words in STAND_DOWN_PHRASES:
        return "down"
    if words in RESUME_PHRASES:
        return "up"
    return ""


def engage_kill_switch(reason: str = "asked for") -> bool:
    """Engage the kill switch. Every ambient act stops at once."""
    try:
        MEMORY_DIR.mkdir(parents=True, exist_ok=True)
        KILL_PATH.write_text(json.dumps(
            {"engaged": True, "reason": str(reason or ""), "at": time.time()},
            indent=2, ensure_ascii=False), encoding="utf-8")
        return True
    except Exception as e:
        print(f"[Autonomy] kill switch could not be written: {e}")
        return False


def release_kill_switch() -> bool:
    """Release the kill switch, explicitly."""
    try:
        if KILL_PATH.exists():
            KILL_PATH.unlink()
        return True
    except Exception as e:
        print(f"[Autonomy] kill switch could not be released: {e}")
        return False


# ---------------------------------------------------------------------------
# Recent physical input
# ---------------------------------------------------------------------------
def recent_input_s() -> float:
    """How long ago the user last touched the keyboard or the mouse.

    Windows knows this exactly (GetLastInputInfo). An ambient act that would
    move the mouse under a typing hand is abandoned rather than performed.

    UNKNOWN IS NOT "JUST NOW"
    The probe can fail, and it can answer with an implausible zero on a
    session it cannot account for. A zero would otherwise read as "the user
    just typed", and every ambient act would be blocked forever on a machine
    where the counter does not work. So an unreadable or implausible answer
    comes back as infinity: no evidence of recent input, no block. Only a
    real, plausible reading blocks anything.
    """
    try:
        import ctypes
        from ctypes import wintypes

        class _LASTINPUTINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

        info = _LASTINPUTINFO()
        info.cbSize = ctypes.sizeof(info)
        if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
            idle_ms = ctypes.windll.user32.GetTickCount() - info.dwTime
            idle = float(idle_ms) / 1000.0
            if idle > 0.0:
                return idle
    except Exception:
        pass
    return float("inf")


# ---------------------------------------------------------------------------
# The executor
# ---------------------------------------------------------------------------
@dataclass
class Outcome:
    """What happened to an intent."""

    ok: bool = False
    action: str = ""                 # executed | would have done | refused | asked | skipped | failed
    klass: str = ""
    spoken: str = ""
    detail: str = ""
    reason: str = ""

    def as_dict(self) -> dict:
        return {"ok": self.ok, "action": self.action, "class": self.klass,
                "spoken": self.spoken, "detail": self.detail, "reason": self.reason}


def _speech(intent: Intent, klass: str) -> str:
    """The line the assistant says, written by code from the step."""
    if intent.kind == "say":
        return intent.say_template or ""
    if klass in (A_INERT, B_EFFECTFUL):
        return f"Done: {intent.summary()}."
    return ""


class Executor:
    """Runs an intent under the envelope.

    The runner is the thing that actually does the work; it is injected so the
    policy can be tested without a screen, and so the same envelope governs
    a screen act and a system act.
    """

    def __init__(self, player=None, runner: Optional[Callable[[Intent], tuple[bool, str]]] = None):
        self.player = player
        self.runner = runner

    # -- helpers ----------------------------------------------------------
    def _log(self, text: str) -> None:
        try:
            if self.player is not None and hasattr(self.player, "write_log"):
                self.player.write_log(text)
        except Exception:
            pass

    def _default_runner(self, intent: Intent) -> tuple[bool, str]:
        """Act through the agency loop: resolve by name, act, verify."""
        from core import agency
        step = agency.Step(action=intent.verb or "click",
                           target=intent.target,
                           text=intent.text,
                           role=intent.role,
                           postcondition=intent.postcondition,
                           destructive=intent.destructive)
        result = agency.run_step(step)
        return bool(result.ok), (result.detail or result.error or "")

    def _act(self, intent: Intent) -> tuple[bool, str]:
        if self.runner is not None:
            try:
                ok, detail = self.runner(intent)
                return bool(ok), str(detail or "")
            except Exception as e:
                return False, f"the action failed ({e})"
        return self._default_runner(intent)

    # -- the policy -------------------------------------------------------
    def act(self, intent: Intent, *, token: Optional[str] = None,
            player=None) -> Outcome:
        """Take one intent through the envelope and do it, or not."""
        klass, why = classify(intent)
        payload = dict(intent.payload or {})
        payload.setdefault("token", token)

        # 1. The kill switch stops everything, before anything else.
        if kill_switch_engaged():
            return Outcome(False, "refused", klass, reason="the kill switch is engaged")

        # 2. The tier gate: the model's own confidence is not used, the
        #    detector's tier is.
        tier = _fold(intent.tier) or "certain"
        if tier == "possible":
            return Outcome(False, "skipped", klass, reason="not sure enough to act")
        if tier == "likely" and klass in (A_INERT, B_EFFECTFUL):
            klass, why = C_CONFIRM, "not sure enough to do it silently"

        # 3. A secret is its own path: bound, silent, never submitted.
        if klass == S_SECRET:
            return self._secret(intent, token, player)

        # 3b. An intent that only SPEAKS - a remark or a question. It has a
        #     budget of its own, and in shadow mode it says nothing at all.
        if _fold(intent.kind) in ("say", "ask"):
            return self._say_only(intent, player)

        # 4. Ambient acts: no token, so no elevation, no spending a
        #    confirmation, and no acting outward.
        ambient = not provenance.is_user_initiated(token)
        if klass == C_CONFIRM and ambient:
            return Outcome(False, "asked", klass,
                           spoken=self._ask_text(intent),
                           reason="that needs the user, and the user is not in a turn")

        # 5. Shadow mode: watch, do not touch.
        if shadow_mode():
            audit({"at": time.time(), "source": "ambient" if ambient else "voice",
                   "verb": intent.verb, "class": klass, "outcome": "would have done",
                   "detail": intent.summary()})
            return Outcome(True, "would have done", klass,
                           detail=intent.summary(), reason="shadow mode")

        # 6. A person who is typing is not to be interrupted.
        if ambient and recent_input_s() < RECENT_INPUT_GUARD_S:
            return Outcome(False, "skipped", klass,
                           reason="the user was using the keyboard or mouse")

        # 7. Cooldown and the mute: no nagging.
        state = _state()
        now = time.time()
        key = intent.dedupe_key or intent.summary()
        last = float((state.get("cooldowns") or {}).get(key) or 0)
        if now - last < COOLDOWN_S:
            return Outcome(False, "skipped", klass, reason="it did this recently")
        muted = int((state.get("muted") or {}).get(key) or 0)
        if muted >= MUTE_AFTER:
            return Outcome(False, "skipped", klass, reason="that keeps coming back")

        # 8. The rate limit.
        if ambient and not self._within_rate(state):
            return Outcome(False, "refused", klass,
                           reason="it has been acting too much; standing down for now")

        # 9. Class C asks, and the text it shows is written by code.
        if klass == C_CONFIRM:
            return self._confirm(intent, token, player)

        # 10. Write the audit line BEFORE the act. If it cannot be written,
        #     the act does not happen.
        entry = {"at": now, "source": "ambient" if ambient else "voice",
                 "verb": intent.verb, "class": klass, "outcome": "about to do",
                 "detail": intent.summary()}
        if not audit(entry):
            return Outcome(False, "refused", klass,
                           reason="the audit log could not be written, so nothing was done")

        # 11. Do it.
        ok, detail = self._act(intent)
        state = _state()
        state.setdefault("cooldowns", {})[key] = now
        if intent.dedupe_key:
            count = int((state.get("muted") or {}).get(intent.dedupe_key) or 0) + 1
            if count >= MUTE_AFTER:
                state.setdefault("muted", {})[intent.dedupe_key] = count
        if ambient:
            state.setdefault("acts", []).append(now)
            state["acts"] = [t for t in state.get("acts", []) if now - float(t) < 86400]
        _save(state)

        audit({"at": time.time(), "source": "ambient" if ambient else "voice",
               "verb": intent.verb, "class": klass,
               "outcome": "done" if ok else "failed", "detail": detail or intent.summary()})
        spoken = _speech(intent, klass)
        if spoken:
            self._say(spoken, player)
        return Outcome(bool(ok), "executed" if ok else "failed", klass,
                       spoken=spoken, detail=detail or intent.summary())

    # -- the pieces -------------------------------------------------------
    def _say_only(self, intent: Intent, player=None) -> Outcome:
        """An interjection: say one thing, change nothing.

        The budgets here are the difference between a presence and a
        nuisance. It waits after the user has spoken, it has an hourly and a
        daily cap, and in shadow mode it is completely silent.
        """
        if kill_switch_engaged():
            return Outcome(False, "refused", "", reason="the kill switch is engaged")
        if meeting_active():
            return Outcome(False, "skipped", "", reason="a meeting is in progress")
        if shadow_mode():
            return Outcome(False, "skipped", "", reason="shadow mode")
        now = time.time()
        if now - last_user_turn_s() < INTERJECTION_AFTER_TURN_S:
            return Outcome(False, "skipped", "", reason="the user has just spoken")
        state = _state()
        says = [float(t) for t in (state.get("says") or [])]
        if len([t for t in says if now - t < 3600]) >= MAX_INTERJECTIONS_HOUR:
            return Outcome(False, "skipped", "", reason="it has spoken enough for now")
        if len([t for t in says if now - t < 86400]) >= MAX_INTERJECTIONS_DAY:
            return Outcome(False, "skipped", "", reason="it has spoken enough today")
        state.setdefault("says", []).append(now)
        state["says"] = [t for t in state.get("says", []) if now - t < 86400]
        _save(state)
        text = intent.say_template or ""
        self._say(text, player)
        return Outcome(True, "executed", "", spoken=text, detail="said")

    def _within_rate(self, state: dict) -> bool:
        now = time.time()
        acts = [float(t) for t in (state.get("acts") or [])]
        if len([t for t in acts if now - t < 3600]) >= MAX_ACTS_HOUR:
            return False
        if len([t for t in acts if now - t < 86400]) >= MAX_ACTS_DAY:
            return False
        return True

    def _ask_text(self, intent: Intent) -> str:
        """The question, written by code from the step."""
        if intent.say_template:
            return intent.say_template
        return f"I can do {intent.summary()} — shall I?"

    def _confirm_text(self, intent: Intent) -> str:
        return f"{intent.summary().capitalize()}?"

    def _secret(self, intent: Intent, token: Optional[str],
                player=None) -> Outcome:
        """A secret fill: bound, silent, never submitted."""
        if intent.secret and not intent.payload.get("binding_matched", True):
            return Outcome(False, "refused", S_SECRET,
                           reason="that is not the target the secret belongs to")
        ok, detail = self._act(intent)
        audit({"at": time.time(),
               "source": "voice" if provenance.is_user_initiated(token) else "ambient",
               "verb": "fill", "class": S_SECRET,
               "outcome": "done" if ok else "failed",
               "detail": "a secret was filled into its bound target"})
        spoken = intent.say_template or ""
        if spoken:
            self._say(spoken, player)
        return Outcome(bool(ok), "executed" if ok else "failed", S_SECRET,
                       spoken=spoken, detail=detail or "filled")

    def _confirm(self, intent: Intent, token: Optional[str],
                 player=None) -> Outcome:
        """Class C: ask, through the HUD gate, and act only on acceptance."""
        from core import confirm

        key = f"autonomy:{intent.dedupe_key or intent.summary()}"

        def _run() -> str:
            ok, detail = self._act(intent)
            return detail or ("done" if ok else "not done")

        try:
            confirm.request(key, self._confirm_text(intent), intent.summary(),
                            _run, on_behalf=True)
        except Exception as e:
            return Outcome(False, "failed", C_CONFIRM,
                           reason=f"the confirmation could not be shown ({e})")
        return Outcome(True, "asked", C_CONFIRM,
                       spoken=self._ask_text(intent),
                       detail=intent.summary())

    def _say(self, text: str, player=None) -> None:
        target = player or self.player
        try:
            if target is not None and hasattr(target, "write_log"):
                target.write_log(text)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Graduation: when may a class leave shadow mode?
# ---------------------------------------------------------------------------
def record_outcome(intent_class: str, judged: str) -> None:
    """Record how an act turned out, for the graduation statistics.

    "judged" is "correct", "wrong" or "unlabelled". An unlabelled intent is
    counted as WRONG: an act nobody reviewed is not evidence that the act was
    right, and counting it as right would make the error rate look better
    than it is.
    """
    with _state_lock:
        state = _state()
        rows = state.setdefault("graduated", {}).setdefault(str(intent_class), [])
        rows.append({"at": time.time(), "judged": _fold(judged) or "unlabelled"})
        if len(rows) > 2000:
            del rows[:-2000]
        _save(state)


def wilson_upper(errors: int, total: int, z: float = 1.96) -> float:
    """The Wilson score upper bound of a proportion.

    The plain fraction is not enough at these sample sizes: one mistake in
    fifty intents is 2%, and the honest question is not "what did we see" but
    "what could the true rate be". Wilson answers that.
    """
    n = int(total or 0)
    if n <= 0:
        return 1.0
    p = float(errors) / n
    denom = 1.0 + (z * z) / n
    centre = p + (z * z) / (2 * n)
    margin = z * math.sqrt((p * (1 - p) / n) + (z * z) / (4 * n * n))
    return min(1.0, (centre + margin) / denom)


def graduation(intent_class: str, *, min_intents: int = 200,
               target: float = 0.02) -> dict:
    """May this class of act leave shadow mode yet?

    Three conditions, all of them:
      * at least min_intents labelled intents;
      * the Wilson 95% upper bound of the error rate below target;
      * no unlabelled intent left unaccounted for (they count as errors).
    """
    with _state_lock:
        state = _state()
    rows = ((state.get("graduated") or {}).get(str(intent_class)) or [])
    total = len(rows)
    errors = sum(1 for r in rows if _fold(r.get("judged")) != "correct")
    upper = wilson_upper(errors, total)
    return {
        "class": str(intent_class),
        "intents": total,
        "errors": errors,
        "upper_bound": upper,
        "target": target,
        "ready": bool(total >= min_intents and upper < target),
    }
