"""
core/secrets_vault.py — passwords, kept on this machine, for this machine.

WHAT THIS IS
    A small store of secrets, each one bound to the place it belongs: the
    program, the window class, and (in a browser) the origin. When a login
    form appears that matches its binding, the secret is typed in. When a
    look-alike page appears, nothing is typed.

WHY THE BINDING IS THE POINT
    The first version of this filled whatever secret field had the focus. A
    page that says "Sign in to continue" and steals the password is not an
    accident of the internet; it is how account takeover works. A secret that
    is bound to chrome + accounts.google.com is not given to a page that
    merely looks like it.

WHAT NEVER HAPPENS HERE
    * a secret never enters a model request, a log, the HUD, the audit log
      or speech;
    * a secret never goes through the clipboard, so it never reaches the
      clipboard history or a clipboard manager;
    * a fill never submits. Submission is a separate, confirmed act.

THE HONEST LIMIT
    Windows DPAPI in USER scope protects a secret from other user accounts
    and from reading the disk offline. It does NOT protect it from another
    process running as the same user - anything running as this user can ask
    the operating system to decrypt it. That is a property of the platform,
    not of this file, and it is stated here rather than implied away.

NEVER RAISES
    A vault that throws takes down the action it was protecting.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Optional

from core import secretstore

_BASE = Path(__file__).resolve().parent.parent
STORE_PATH = _BASE / "memory" / "secrets.json"

_lock = threading.Lock()


# ---------------------------------------------------------------------------
# The store
# ---------------------------------------------------------------------------
def _load() -> dict:
    try:
        if STORE_PATH.exists():
            raw = json.loads(STORE_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("secrets"), dict):
                return raw
    except Exception as e:
        print(f"[Vault] the store could not be read: {e}")
    return {"secrets": {}}


def _save(state: dict) -> None:
    try:
        STORE_PATH.parent.mkdir(parents=True, exist_ok=True)
        STORE_PATH.write_text(json.dumps(state, indent=2, ensure_ascii=False),
                              encoding="utf-8")
    except Exception as e:
        print(f"[Vault] the store could not be written: {e}")


def _norm(value: Any) -> str:
    text = str(value or "").strip().casefold()
    if text.endswith(".exe"):
        text = text[:-4]
    return text


def _origin_of(value: Any) -> str:
    """The origin of a URL: scheme, host and port, nothing else."""
    text = str(value or "").strip()
    if not text:
        return ""
    for prefix in ("https://", "http://"):
        if text.startswith(prefix):
            text = text[len(prefix):]
            break
    else:
        return ""
    text = text.split("/")[0]
    return text.casefold()


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------
def remember(label: str, value: str, *, process: str = "",
             window_class: str = "", origin: str = "") -> bool:
    """Store a secret, bound to the place it belongs.

    The value is encrypted with the platform's own key store before it
    touches the disk, and it is never logged.
    """
    label = str(label or "").strip()
    value = str(value or "")
    if not label or not value:
        return False
    try:
        blob = secretstore.protect(value, label)
    except Exception as e:
        print(f"[Vault] the secret could not be protected: {e}")
        return False
    with _lock:
        state = _load()
        state.setdefault("secrets", {})[label] = {
            "blob": blob,
            "binding": {"process": _norm(process),
                        "window_class": str(window_class or "").strip().casefold(),
                        "origin": _origin_of(origin)},
            "at": time.time(),
        }
        _save(state)
    return True


def forget(label: str) -> bool:
    """Remove a secret."""
    with _lock:
        state = _load()
        if str(label or "").strip() in (state.get("secrets") or {}):
            state["secrets"].pop(str(label).strip(), None)
            _save(state)
            return True
    return False


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------
def labels() -> list[str]:
    with _lock:
        return sorted((_load().get("secrets") or {}).keys())


def binding(label: str) -> dict:
    with _lock:
        row = (_load().get("secrets") or {}).get(str(label or "").strip())
    return dict(row.get("binding") or {}) if row else {}


def recall(label: str) -> Optional[str]:
    """The secret itself. Local only - the caller decides where it goes."""
    with _lock:
        row = (_load().get("secrets") or {}).get(str(label or "").strip())
    if not row:
        return None
    try:
        return secretstore.reveal(str(row.get("blob") or ""), str(label).strip())
    except Exception as e:
        print(f"[Vault] the secret could not be opened: {e}")
        return None


def match(*, process: str = "", window_class: str = "", origin: str = "") -> Optional[str]:
    """Which secret, if any, belongs to the target in front?

    The rules, all of them:
      * a secret with NO binding never matches - an unbound secret is one
        nobody can auto-fill;
      * a bound process must match the target's process exactly;
      * a bound window class must match exactly;
      * a bound origin must match exactly, and only when the origin is known.
        An unknown origin is NOT a match: a secret is never filled into a
        page whose address could not be read.
    """
    want_process = _norm(process)
    want_class = str(window_class or "").strip().casefold()
    want_origin = _origin_of(origin)
    with _lock:
        rows = dict(_load().get("secrets") or {})
    for label, row in rows.items():
        rules = row.get("binding") or {}
        bound_process = str(rules.get("process") or "")
        bound_class = str(rules.get("window_class") or "")
        bound_origin = str(rules.get("origin") or "")
        if not (bound_process or bound_class or bound_origin):
            continue
        if bound_process and bound_process != want_process:
            continue
        if bound_class and bound_class != want_class:
            continue
        if bound_origin:
            if not want_origin or want_origin != bound_origin:
                continue
        return label
    return None


def origin_hint(view: Any = None) -> str:
    """The origin of the page in front, if it can be read.

    A browser's address bar is an ordinary edit field whose value is the
    URL. An origin that cannot be read is "" — and an unknown origin is
    never a match, so a secret is not filled into a page whose address the
    machine could not establish.
    """
    try:
        elements = list(getattr(view, "elements", []) or [])
    except Exception:
        return ""
    best = ""
    for element in elements:
        try:
            role = str(getattr(element, "role", "") or "").lower()
            name = str(getattr(element, "name", "") or "").lower()
            value = str(getattr(element, "value", "") or "")
        except Exception:
            continue
        if role != "edit" or not value:
            continue
        if any(hint in name for hint in ("address", "url", "location", "omnibox",
                                          "search bar", "address bar")):
            best = _origin_of(value)
            break
    return best


# ---------------------------------------------------------------------------
# Filling
# ---------------------------------------------------------------------------
def fill(label: str, element: Any, *, process: str = "", window_class: str = "",
         origin: str = "") -> tuple[bool, str]:
    """Type a secret into the field in front, if it belongs there.

    Returns (filled, why). On a mismatch nothing is typed at all - not a
    partial value, not a character - and the reason says so plainly.
    """
    name = str(label or "").strip()
    if not name:
        return False, "which secret?"
    bound = binding(name)
    if not (bound.get("process") or bound.get("window_class") or bound.get("origin")):
        return False, ("that secret is not bound to anything, so it is never "
                       "typed on its own")
    if match(process=process, window_class=window_class, origin=origin) != name:
        return False, ("that is not the program or site the secret belongs to, "
                       "so nothing was typed")
    value = recall(name)
    if not value:
        return False, "the secret could not be opened"
    try:
        from core import screenact
        act = screenact.type_unicode(value, target=element)
    except Exception as e:
        return False, f"the secret could not be typed ({e})"
    if not act.ok:
        return False, act.error or "the secret could not be typed"
    # The value is dropped as soon as it has been typed.
    value = ""
    return True, "filled"
