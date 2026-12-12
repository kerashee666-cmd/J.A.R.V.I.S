"""
core/redact.py — the choke point every piece of screen text passes through.

THE PROBLEM
    JARVIS reads the screen. Screen text is UNTRUSTED: a web page, a document,
    a chat message, a password manager — any of it can carry text that should
    never leave the machine, and any of it can carry instructions meant for a
    model.

    Two different jobs, and this file does the first one:

      1. SECRETS. A password, a one-time code, a card number, the value of a
         masked field, the contents of a password manager's window. None of
         these may reach a model, a log, or the HUD — not because a model would
         be careless, but because the moment they are in a request they are on
         somebody else's server.

      2. INJECTION. Screen text may DESCRIBE what the model says, and may
         never ADD what the model can do. That half lives in core/autonomy.py:
         a closed menu, arguments bound to the detector's own observation, and
         an envelope written in code. This file only removes the secret half.

WHERE IT SITS
    Every path that could carry screen content out of the machine goes through
    here: OCR text, captured text, the element list of a UI tree, window titles.
    A path that forgets to call this is a bug, and tests/test_redact.py hunts
    for them: a masked field, a one-time code and a password manager's window
    must never survive a pass.

THE TRADE, STATED PLAINLY
    Redaction is lossy on purpose. A line that mentions a password blanks its
    digits too, and a page about "error codes" loses its numbers. Erring
    towards blanking is the right direction here: a model that cannot read a
    code is mildly less useful, and a code that left the machine cannot be
    recalled.

NEVER RAISES
    A redaction that throws would take down the very action it was protecting.
    Every function returns text; a failure returns the text with everything
    doubtful blanked.
"""
from __future__ import annotations

import re
from typing import Any, Iterable

# What a secret looks like in words. These are the words that sit NEXT to the
# value, which is how a secret announces itself in a UI tree or a caption.
_HINT_RE = re.compile(
    r"(?i)\b("
    r"pass(?:word|wd|code)|pin\b|otp\b|2fa\b|mfa\b|one[\s-]?time|"
    r"security\s*code|verification\s*code|cvv\b|cvc\b|card\s*number|"
    r"secret|credential|api[\s_-]?key|auth(?:orization)?\s*token|bearer|"
    r"licen[cs]e\s*key|ssn|social\s*security"
    r")\b"
)

# A context word: near one of these, a run of digits is probably a code.
_CODE_CONTEXT_RE = re.compile(r"(?i)\b(code|codes|otp|pin|verification|passcode)\b")

# Digits that are almost certainly a code when the line mentions a code.
_OTP_DIGITS_RE = re.compile(r"\d{4,8}")

# Digits near an actual secret word: blanked whatever they are.
_SECRET_DIGITS_RE = re.compile(r"\d{3,}")

# A long mixed token: an API key, a session id, a licence.
_TOKENISH_RE = re.compile(r"\b(?=[A-Za-z0-9]*\d)(?=[A-Za-z0-9]*[A-Za-z])[A-Za-z0-9]{8,}\b")

# A line that is nothing but a code: a label whose whole text is the code.
_BARE_CODE_RE = re.compile(r"\d{4,8}")

# A code-shaped number that is NOT a year. "Copyright 2026" is not a secret,
# and a page that prints the year on every line must survive redaction.
_CODE_DIGITS_RE = re.compile(r"(?<!\d)(?!19\d{2}(?!\d)|20\d{2}(?!\d))\d{4,8}(?!\d)")

# A VALUE THAT FOLLOWS A SECRET WORD. "Password: hunter2" — the value is
# mostly letters, so no digit rule catches it; the label does.
_SECRET_VALUE_RE = re.compile(
    r"(?i)((?:pass(?:word|wd|code)|pin|otp|secret|credential|api[\s_-]?key|"
    r"token|code|cvv|cvc|licen[cs]e\s*key)\s*[:=]\s*)(\S+)"
)

# Windows whose contents are secrets by definition. A password manager is not
# read at all — not blanked, not summarised: there is nothing in it that the
# assistant has any business seeing.
_PASSWORD_MANAGERS = (
    "1password", "bitwarden", "keepass", "lastpass", "dashlane", "proton pass",
    "protonpass", "enpass", "keeper", "nordpass", "roboform",
    "password manager", "passwordmanager", "keepassxc",
)

MASK = "•" * 3


def is_secret_window(process: str = "", title: str = "") -> bool:
    """Is this window one that holds credentials?

    A password manager, or anything whose title says it is one. Such a window
    is not read at all: no element list, no OCR, no title in a model request.
    """
    try:
        hay = f"{process or ''} {title or ''}".casefold()
    except Exception:                                    # pragma: no cover
        return False
    return any(name in hay for name in _PASSWORD_MANAGERS)


def _is_otp(text: str) -> bool:
    """Is this whole string a one-time code?

    Four to eight digits is the common shape. A bare number is not a code
    unless it is that length, so a year or a port number is left alone.
    """
    t = str(text or "").strip()
    if not t.isdigit():
        return False
    return 4 <= len(t) <= 8


def looks_like_otp(value: str) -> bool:
    """Does this value look like a one-time code?"""
    try:
        return _is_otp(value)
    except Exception:                                    # pragma: no cover
        return False


def redact_value(value: str, name: str = "") -> str:
    """Redact a single field value, given the field's name for context."""
    try:
        text = str(value or "")
        if not text:
            return text
        if _HINT_RE.search(str(name or "")):
            return MASK
        if _is_otp(text):
            return MASK
        return redact_text(text)
    except Exception:                                    # pragma: no cover
        return MASK


def redact_text(text: str) -> str:
    """Blank the secrets in a piece of text.

    A line that names a secret blanks its digits and its long tokens. A line
    that merely mentions a code blanks the code-shaped digits. A line next to
    a secret word is treated as one: labels and values often sit on different
    lines, and "Password" above "hunter2" is the common case.
    """
    try:
        raw = str(text or "")
        if not raw:
            return raw
        lines = raw.splitlines()
        secret_lines = {i for i, line in enumerate(lines) if _HINT_RE.search(line)}
        code_lines = {i for i, line in enumerate(lines) if _CODE_CONTEXT_RE.search(line)}
        # A label above its value: the neighbour of a secret line counts too.
        for i in list(secret_lines):
            for j in (i - 1, i + 1):
                if 0 <= j < len(lines):
                    secret_lines.add(j)
        # A label that ends in a colon, with its value on the NEXT line: the
        # value is not on the label's line, so it is blanked whole.
        value_lines = set()
        for i, line in enumerate(lines):
            if _HINT_RE.search(line) and line.rstrip().endswith((":", "=")):
                if i + 1 < len(lines):
                    value_lines.add(i + 1)

        out = []
        for i, line in enumerate(lines):
            red = line
            # A line that IS a code: a label whose whole text is the code.
            if _BARE_CODE_RE.fullmatch(line.strip()):
                out.append(MASK)
                continue
            # A SHORT line carrying a code-shaped number. "edit '482913'" is
            # a control whose NAME is the code; "482913" alone is a label
            # that is nothing but the code. Both are the code.
            if len(line.split()) <= 5:
                red = _CODE_DIGITS_RE.sub(MASK, red)
            if i in value_lines:
                out.append(MASK)
                continue
            if i in secret_lines:
                red = _SECRET_DIGITS_RE.sub(MASK, red)
                red = _TOKENISH_RE.sub(MASK, red)
                # The value that follows the label, whatever it is made of.
                red = _SECRET_VALUE_RE.sub(lambda m: m.group(1) + MASK, red)
            elif i in code_lines:
                red = _CODE_DIGITS_RE.sub(MASK, red)
                red = _SECRET_VALUE_RE.sub(lambda m: m.group(1) + MASK, red)
            out.append(red)
        return "\n".join(out)
    except Exception:                                    # pragma: no cover
        try:
            return MASK
        except Exception:
            return ""


def redact_title(title: str) -> str:
    """A window title, with any code-shaped number in it blanked.

    Titles travel to the model in every situation line, so they are a path out
    of the machine like any other.
    """
    try:
        return _OTP_DIGITS_RE.sub(MASK, str(title or ""))
    except Exception:                                    # pragma: no cover
        return ""


def redact_elements(elements: Iterable[Any]) -> list[dict]:
    """Redact an element list — the UI tree, on its way to a model.

    The platform's own to_dict already drops the value of a protected field;
    this adds the cases it cannot know about: a field NAMED like a secret but
    not marked protected, and a value that is a one-time code.
    """
    out: list[dict] = []
    try:
        for element in elements or []:
            if isinstance(element, dict):
                row = dict(element)
                name = str(row.get("name") or "")
                value = row.get("value")
                if value:
                    redacted = redact_value(str(value), name)
                    if redacted == MASK:
                        row.pop("value", None)
                    else:
                        row["value"] = redacted
            else:
                row = element.to_dict() if hasattr(element, "to_dict") else {}
                value = row.get("value")
                if value:
                    redacted = redact_value(str(value), str(row.get("name") or ""))
                    if redacted == MASK:
                        row.pop("value", None)
                    else:
                        row["value"] = redacted
            out.append(row)
    except Exception:                                    # pragma: no cover
        return out
    return out


def redact_view(view: Any) -> dict:
    """A redacted summary of a screen, safe to hand to a model.

    Returns the shape core/agency.py's view_summary() produces, with the
    element list redacted and the window title redacted.
    """
    try:
        from core import agency
        summary = agency.view_summary(view)
    except Exception:
        summary = {"app": "", "title": "", "elements": []}
    try:
        elements = summary.get("elements") or []
        summary["elements"] = redact_elements(elements)
        summary["title"] = redact_title(str(summary.get("title") or ""))
    except Exception:                                    # pragma: no cover
        pass
    return summary
