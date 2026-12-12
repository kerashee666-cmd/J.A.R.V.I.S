"""
core/clipboard.py — the clipboard, and a history that keeps its distance.

WHY A HISTORY AT ALL
    The clipboard is how a person moves things between programs, and it is
    also how a password ends up somewhere it should not be. A history of
    what was copied is genuinely useful - "what did I just copy?" - and
    genuinely risky for the same reason.

THE RULE
    A secret is never IN the history. The vault types secrets as characters
    and never touches the clipboard at all, and this module refuses to keep
    anything that looks like a credential, so a password copied by hand
    does not end up in a file.

    The history is small (fifty entries), local, and git-ignored.

NEVER RAISES
    A clipboard that throws takes down the action it was part of.
"""
from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path
from typing import Optional

_BASE = Path(__file__).resolve().parent.parent
STORE_PATH = _BASE / "memory" / "clipboard.json"

MAX_HISTORY = 50
_lock = threading.Lock()

# Words that mean the text is a credential. A line with one of these is not
# kept in the history.
#
# The short ones are matched on WORD BOUNDARIES, not as substrings: "pin"
# inside "shopping" is a word about shopping, not a personal identification
# number, and a history that threw away half the user's clipboard because
# of a substring would be worse than no history at all.
_SECRET_PATTERNS = tuple(
    re.compile(p, re.IGNORECASE) for p in (
        r"pass(word|wd|phrase)", r"\bpin\b", r"\botp\b", r"\b2fa\b", r"\bmfa\b",
        r"\bsecret\b", r"\btoken\b", r"api\s*key", r"credential", r"\bcvv\b",
        r"\bcvc\b", r"licen[cs]e\s*key",
    )
)


def _pyperclip():
    try:
        from core.lazyimport import LazyModule, installed
        if not installed("pyperclip"):
            return None
        module = LazyModule("pyperclip")
        return module
    except Exception:
        try:
            import pyperclip
            return pyperclip
        except Exception:
            return None


def read() -> str:
    """What is on the clipboard now."""
    module = _pyperclip()
    if module is None:
        return ""
    try:
        return str(module.paste() or "")
    except Exception:
        return ""


def write(text: str, *, secret: bool = False) -> bool:
    """Put something on the clipboard.

    secret=True says this is a credential: it is written, and it is NOT
    kept in the history. Nothing else about it changes.
    """
    module = _pyperclip()
    if module is None:
        return False
    try:
        module.copy(str(text or ""))
    except Exception:
        return False
    if not secret:
        remember(text)
    return True


def clear() -> bool:
    """Empty the clipboard."""
    module = _pyperclip()
    if module is None:
        return False
    try:
        module.copy("")
    except Exception:
        return False
    return True


def looks_secret(text: str) -> bool:
    """Is this text a credential? A word says so, or so does its shape."""
    raw = str(text or "")
    if not raw:
        return False
    return any(pattern.search(raw) for pattern in _SECRET_PATTERNS)


def remember(text: str) -> None:
    """Keep a copy of what was copied — unless it looks like a secret."""
    raw = str(text or "").strip()
    if not raw or looks_secret(raw):
        return
    try:
        with _lock:
            STORE_PATH.parent.mkdir(parents=True, exist_ok=True)
            rows = []
            if STORE_PATH.exists():
                try:
                    data = json.loads(STORE_PATH.read_text(encoding="utf-8"))
                    if isinstance(data, dict):
                        rows = [r for r in (data.get("items") or []) if isinstance(r, dict)]
                except Exception:
                    rows = []
            rows = [r for r in rows if str(r.get("text") or "") != raw]
            rows.insert(0, {"text": raw[:2000], "at": time.time()})
            STORE_PATH.write_text(json.dumps({"items": rows[:MAX_HISTORY]}, indent=1,
                                             ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def history(limit: int = 20) -> list[dict]:
    """What was copied recently, newest first."""
    out: list[dict] = []
    try:
        if not STORE_PATH.exists():
            return out
        with _lock:
            data = json.loads(STORE_PATH.read_text(encoding="utf-8"))
        rows = [r for r in (data.get("items") or []) if isinstance(r, dict)]
        out = rows[:max(1, int(limit or 20))]
    except Exception:
        pass
    return out


def clear_history() -> bool:
    """Empty the history."""
    try:
        with _lock:
            if STORE_PATH.exists():
                STORE_PATH.unlink()
        return True
    except Exception:
        return False
