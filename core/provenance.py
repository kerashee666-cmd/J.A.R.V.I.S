"""
core/provenance.py — proof that an act came from the user, and from THIS turn.

THE PROBLEM
    "User-initiated" decides a great deal: only a request the user actually
    made may escalate to the elevated helper, may spend a confirmation, or may
    act outward. If that word means "a model asked", then an injected web page
    can spend every privilege the user has, and the phrase "the user asked for
    this" stops meaning anything at all.

    So provenance is not a claim, it is a TOKEN, and only the app can mint one.

HOW IT WORKS
    The voice pipeline opens a turn when the user finishes speaking and closes
    it when the answer has been delivered. A token exists for that window and
    for nothing else. Anything the assistant does inside that window may
    present the token; anything the assistant decides on its own later cannot,
    because there is no token to present.

    A token is also TIME-BOUND. A turn that is never closed must not leave a
    permission lying around for the rest of the session, so a token older than
    TOKEN_TTL_S is refused even though it was real once.

WHAT THIS IS NOT
    It is not an authentication system and it does not defend against a
    compromised machine. It is a piece of local bookkeeping that makes one
    distinction honest: a request the user made, in this turn, as opposed to
    an idea the assistant had on its own ten minutes later.

NEVER RAISES
    A provenance check that throws would take down the action it was checking.
    Every function returns a verdict.
"""
from __future__ import annotations

import threading
import time
import uuid
from typing import Optional

# How long a turn's token stays valid. Long enough for a slow answer with
# tools in it; short enough that a forgotten turn cannot keep a permission
# alive for the rest of the day.
TOKEN_TTL_S = 300.0

_lock = threading.Lock()
_current: Optional[str] = None
_started: float = 0.0
_source: str = ""


def begin_turn(source: str = "voice") -> str:
    """Open a turn and mint its token. Returns the token."""
    global _current, _started, _source
    token = uuid.uuid4().hex
    with _lock:
        _current = token
        _started = time.monotonic()
        _source = str(source or "")
    return token


def end_turn() -> None:
    """Close the turn. Any token it minted stops being valid at once."""
    global _current, _started, _source
    with _lock:
        _current = None
        _started = 0.0
        _source = ""


def current() -> Optional[str]:
    """The token of the turn in progress, if there is one and it is fresh."""
    with _lock:
        if not _current:
            return None
        if (time.monotonic() - _started) > TOKEN_TTL_S:
            return None
        return _current


def source() -> str:
    """Where the open turn came from: "voice", "text", ..."""
    with _lock:
        return _source


def valid(token: Optional[str]) -> bool:
    """Is this token the live one?

    The check is deliberately strict: a token that is not the CURRENT token is
    not valid, even if it was minted earlier in the session. A stale token must
    not keep working.
    """
    if not token:
        return False
    live = current()
    return bool(live) and live == str(token)


def is_user_initiated(token: Optional[str]) -> bool:
    """True when this act carries a live turn token."""
    return valid(token)


def age_s() -> float:
    """How long the open turn has been running, in seconds."""
    with _lock:
        if not _current:
            return 0.0
        return time.monotonic() - _started
