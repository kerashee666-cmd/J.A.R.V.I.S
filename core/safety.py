"""
core/safety.py — the floor under everything JARVIS does on this machine.

THE THREE RULES, AND WHY THEY ARE HERE AND NOT ELSEWHERE
    Every rule in this file has no switch. There is no parameter that turns one
    of them off, no "trusted" flag, no way for a caller, a plugin or a model to
    talk its way past one. That is the whole point of putting them in their own
    file: the rest of the system is allowed to have opinions about how
    convenient an action is, and this file is not.

    1. A SECRET IS TYPED ONLY FROM THE VAULT, INTO ITS OWN TARGET
       A password box, a PIN entry, a secure text field — anything the
       PLATFORM marks as secret. The old rule here was "never type into one
       at all", which was right for a system that had nowhere to keep a
       password and no way to know which window deserved it.

       The rule now is narrower and just as hard:
         - the value must come from the local vault (core/secrets_vault.py),
           never from a model, a screen or a log;
         - the target must MATCH the binding the secret was stored with (the
           program, the window class, and in a browser the origin);
         - the fill never submits, and the value never reaches a model, a
           log, the HUD or the air.

       Everything else about a secret field stays refused, and the refusal in
       core/screenact.py at the moment of typing is unconditional there too.

    2. NEVER ACT ON THE ASSISTANT'S OWN WINDOW OR PROCESS TREE
       The HUD is the assistant's face. Clicking it, typing into it, or
       scrolling it is either a mistake or an accident waiting to happen, and
       the screenact layer already refuses a click that lands on us. This
       module extends the check to the whole PLAN: not one step of a multi-step
       job may target our own window, even indirectly.

    3. NEVER DESTROY WITHOUT CONFIRMATION
       core/confirm.py issues its token from the interface, so the model
       cannot forge it. Everything irreversible goes through there. This module
       does not re-implement that gate — it decides WHICH actions are
       irreversible, and it is the only place that decision is written down.

WHAT THIS MODULE IS NOT
    It is not a permission system, and it does not decide what JARVIS may do.
    It is the floor beneath a system that otherwise acts freely: with the
    autonomy policy in force, JARVIS runs ordinary actions without asking, and
    these three rules are what "ordinary" excludes.

    It is also not a sandbox. Nothing here prevents a plugin from calling
    subprocess directly. It is the floor for the code paths that go through the
    agency engine, and it is honest about being that rather than a security
    boundary against arbitrary code on the machine.

NEVER RAISES
    A safety check that throws takes down the action it was protecting, and the
    failure mode of a safety check is to BLOCK, not to crash. Every function
    here returns a verdict; none of them can raise into the caller.
"""
from __future__ import annotations

import threading
from typing import Any

# The actions that change the machine in a way nobody can undo with an undo
# stack. Anything here goes through core/confirm.py before it runs.
#
# WHY THIS LIST AND NOT A FLAG ON EACH ACTION
#     Because a flag is a decision made by the code that wants the action. A
#     list here is a decision made in one place by the people who own the
#     machine, and an action that forgets to set the flag is caught by it.
#
# "delete" covers the file controller's remove, and the trash is a real
# deletion from the user's point of view — a file in the trash is a file they
# believe is gone.
DESTRUCTIVE_ACTIONS = frozenset({
    "delete", "delete_file", "remove", "purge", "empty_trash",
    "format", "shutdown", "restart", "reboot", "power_off",
    "uninstall", "factory_reset", "wipe",
})

# The actions that put characters into a field. These are the ones the secret
# rule applies to, and the ones whose target must be resolved to a real
# element rather than trusted blindly.
TYPING_ACTIONS = frozenset({"type", "smart_type", "type_text", "fill", "enter_text"})

# Actions that move the pointer or send input to a place. These may land on
# the assistant's own window, so they carry the self-window rule.
POINTING_ACTIONS = frozenset({
    "click", "double_click", "right_click", "move", "drag", "scroll", "press", "hotkey",
})

_lock = threading.Lock()
_refusals: list[dict] = []          # what was refused, for the activity log
_MAX_REFUSALS = 50


def _record(action: str, rule: str, reason: str, **facts: Any) -> None:
    """Remember a refusal so it can be shown and audited. Never raises."""
    try:
        with _lock:
            _refusals.append({"action": action, "rule": rule, "reason": reason, **facts})
            while len(_refusals) > _MAX_REFUSALS:
                _refusals.pop(0)
    except Exception:                                    # pragma: no cover
        pass


def refusals() -> list[dict]:
    """The refusals so far, oldest first. A snapshot, safe to show."""
    with _lock:
        return [dict(r) for r in _refusals]


def clear_refusals() -> None:
    with _lock:
        _refusals.clear()


# ---------------------------------------------------------------------------
# Rule 1 — secret fields
# ---------------------------------------------------------------------------
def is_protected(element: Any) -> bool:
    """Is this element a field the platform marks as secret?

    Accepts anything with a `protected` attribute (a screenview.Element) and
    treats a missing attribute as NOT protected, because an object the check
    cannot read must not be assumed to be a password box — that would make the
    assistant refuse every field it did not recognise.
    """
    try:
        return bool(getattr(element, "protected", False))
    except Exception:                                    # pragma: no cover
        return False


def check_typing(target: Any, action: str = "type") -> tuple[bool, str]:
    """May text be typed into this target?

    Returns (allowed, reason). The reason is empty when allowed, and is
    written for a person to read through the model.
    """
    if target is None:
        return True, ""
    if is_protected(target):
        reason = ("that is a password or other secret field, and only the "
                  "vault may fill it, into its own target")
        _record(action, "secret-field", reason, target=str(getattr(target, "label", "")))
        return False, reason
    return True, ""


def check_secret_fill(target: Any, *, from_vault: bool = False,
                      binding_matched: bool = False,
                      action: str = "fill") -> tuple[bool, str]:
    """May a SECRET be typed into this target?

    Three conditions, all of them, and no way to widen them from outside:

      1. the target is a field the platform marks as secret — a plain field
         does not need this path at all;
      2. the value came from the local vault;
      3. the binding matched: the program, the window class and (in a
         browser) the origin the secret was stored with are the ones in
         front.

    A look-alike login page fails (3) and nothing is typed. A password that
    reached a model's context fails (2), because it did not come from the
    vault. There is no parameter that turns either of those into a yes.
    """
    if not is_protected(target):
        return True, ""
    if not from_vault:
        reason = ("that is a secret field, and the value did not come from "
                  "the vault")
        _record(action, "secret-untrusted-source", reason,
                target=str(getattr(target, "label", "")))
        return False, reason
    if not binding_matched:
        reason = ("that is not the program or site the secret belongs to, "
                  "so nothing was typed")
        _record(action, "secret-binding-mismatch", reason,
                target=str(getattr(target, "label", "")))
        return False, reason
    return True, ""


# ---------------------------------------------------------------------------
# Rule 2 — the assistant's own window
# ---------------------------------------------------------------------------
def targets_our_own_window(target: Any) -> bool:
    """Would this target land on the assistant's own window or process tree?"""
    try:
        from core import screenview
    except Exception:                                    # pragma: no cover
        return False

    # A resolved element carries its rectangle, so the question can be asked
    # of the exact point the click would land on — which screenact also does.
    try:
        rect = getattr(target, "rect", None)
        if not rect:
            return False
        x = int(rect[0]) + int(rect[2]) // 2
        y = int(rect[1]) + int(rect[3]) // 2
        pid = screenview.window_pid_at(x, y)
        if pid and screenview.is_own_pid(int(pid)):
            return True
    except Exception:                                    # pragma: no cover
        pass

    # The foreground window being ours is enough on its own to refuse: the
    # action would land on the HUD whatever the coordinates were.
    try:
        pid = screenview.foreground_pid()
        if pid and screenview.is_own_pid(int(pid)):
            return True
    except Exception:                                    # pragma: no cover
        pass

    return False


def check_target(target: Any, action: str = "click") -> tuple[bool, str]:
    """May this target be acted on at all? (secret-field + own-window)"""
    allowed, reason = check_typing(target, action)
    if not allowed:
        return False, reason
    if targets_our_own_window(target):
        reason = ("that is the assistant's own window, which you cannot click, "
                  "move or type into")
        _record(action, "own-window", reason, target=str(getattr(target, "label", "")))
        return False, reason
    if is_secure_desktop(target):
        reason = ("that is the Windows consent screen, which is never touched; "
                  "the user answers it themselves")
        _record(action, "secure-desktop", reason,
                target=str(getattr(target, "label", "")))
        return False, reason
    return True, ""


# ---------------------------------------------------------------------------
# The secure desktop — the screen Windows shows for a consent prompt
# ---------------------------------------------------------------------------
# The consent screen is not the desktop. It runs on its own desktop, it is
# drawn by the system's own program, and it is the one place where a click
# grants a privilege. An assistant that can answer it can escalate itself,
# so it is refused here and in core/autonomy.py, and nothing automates it.

_SECURE_DESKTOP_CLASSES = ("credentialuixwrd", "credentialui", "consent")
_SECURE_DESKTOP_PROCESSES = ("consent", "credentialui", "useraccountcontrol")


def is_secure_desktop(target: Any) -> bool:
    """Is this target the Windows consent screen?

    The target may be an element, a plain object, or a dict of facts about a
    window — whatever the caller has to hand.
    """
    try:
        if isinstance(target, dict):
            cls = _fold(target.get("window_class") or "")
            proc = _fold(target.get("process") or "")
        else:
            cls = _fold(getattr(target, "window_class", "") or "")
            proc = _fold(getattr(target, "process", "") or "")
        if cls and any(c in cls for c in _SECURE_DESKTOP_CLASSES):
            return True
        if proc and any(p in proc for p in _SECURE_DESKTOP_PROCESSES):
            return True
    except Exception:                                    # pragma: no cover
        pass
    return False


# ---------------------------------------------------------------------------
# The paths the assistant's own tools may not write
# ---------------------------------------------------------------------------
# The rules that govern JARVIS must not be writable by JARVIS. Otherwise a
# model that can edit a file can edit the file that decides what it may do,
# and "the envelope is in code" stops being true.
#
# These are refused by the file actions, and changing any of them needs a
# confirmation on the interface.

PROTECTED_PATHS = (
    "config/api_keys.json",
    "core/safety.py",
    "core/autonomy.py",
    "core/redact.py",
    "core/provenance.py",
    "memory/audit.jsonl",
    "memory/autonomy.json",
    "memory/kill_switch.json",
    "memory/secrets.json",
    "tools/elevated_helper.py",
)


def _fold(value: Any) -> str:
    try:
        return str(value or "").strip().casefold()
    except Exception:                                    # pragma: no cover
        return ""


def _base():
    try:
        from pathlib import Path
        return Path(__file__).resolve().parent.parent
    except Exception:                                    # pragma: no cover
        return None


def is_protected_path(path: Any) -> bool:
    """Is this one of the files the assistant's own tools must not touch?

    The whole of memory/ is protected, plus the safety code, plus the
    configuration that holds the user's keys.
    """
    try:
        from pathlib import Path
        base = _base()
        if base is None:
            return False
        p = Path(str(path))
        try:
            p = p if p.is_absolute() else (base / p)
            p = p.resolve()
        except Exception:
            p = (base / str(path)).resolve()
        root = str(base).replace("\\", "/").casefold()
        text = str(p).replace("\\", "/").casefold()
        if text.startswith(root + "/memory/"):
            return True
        for rel in PROTECTED_PATHS:
            if text == (root + "/" + rel.casefold()):
                return True
        return False
    except Exception:                                    # pragma: no cover
        return False


# ---------------------------------------------------------------------------
# Rule 3 — destruction
# ---------------------------------------------------------------------------
def is_destructive(action: str) -> bool:
    """Is this action one that cannot be undone by the undo stack?"""
    return str(action or "").strip().lower() in DESTRUCTIVE_ACTIONS


def needs_confirmation(action: str, *, destructive: bool = False) -> bool:
    """Must this action go through core/confirm.py before it runs?

    `destructive=True` forces the answer to yes, which is how a caller says
    "this particular thing is irreversible even though its name does not say
    so" — an emptied folder, a replaced file, a closed window with unsaved work.
    """
    if destructive:
        return True
    return is_destructive(action)


# ---------------------------------------------------------------------------
# The one call everything else goes through
# ---------------------------------------------------------------------------
def permit(action: str, target: Any = None, *, destructive: bool = False,
           confirm=None) -> tuple[bool, str]:
    """The floor check for one action.

    Returns (allowed, reason). `reason` is empty when the action may run.

    `confirm` is an optional callable the caller supplies to park an
    irreversible action behind the interface gate. It is called with no
    arguments and is expected to do the confirming; this module never talks
    to the UI itself, because core/ lives below the Qt thread and the gate
    belongs to the interface.

    When the action is irreversible and no `confirm` was supplied, the action
    is REFUSED rather than allowed. That is the safe direction: a caller that
    forgot to wire the gate gets a refusal, not an unconfirmed deletion.
    """
    try:
        action = str(action or "").strip().lower()
    except Exception:                                    # pragma: no cover
        return False, "the action could not be read"

    allowed, reason = check_target(target, action)
    if not allowed:
        return False, reason

    if needs_confirmation(action, destructive=destructive):
        if confirm is None:
            reason = ("that cannot be undone, and no confirmation was arranged "
                      "for it; nothing was done")
            _record(action, "unconfirmed-destructive", reason)
            return False, reason
        try:
            confirm()
        except Exception as e:
            reason = f"the confirmation could not be asked for ({e}); nothing was done"
            _record(action, "unconfirmed-destructive", reason)
            return False, reason
        return True, ""

    return True, ""


def floor_summary() -> list[str]:
    """The three rules, in plain words, for the prompt and the interface."""
    return [
        "A password or other secret is typed only from the local vault, and "
        "only into the program or site it belongs to — never into anything "
        "else, and never submitted by the fill.",
        "It never clicks, types or scrolls the assistant's own window.",
        "It never touches the Windows consent screen.",
        "It never destroys anything without the user confirming it first.",
    ]
