"""
surface_control — the small surfaces of the machine.

The clipboard, and the notification the system shows the user.

THE CLIPBOARD'S RULE
    A secret never enters the history. The vault types secrets as characters
    and never touches the clipboard; this tool keeps the same discipline, and
    a line that looks like a credential is not kept at all.

THE NOTIFICATION
    A toast, where the platform has one. It is the polite way to say
    something the user asked to be told about, without taking the screen.
    Where toasts are not available, the message goes to the log and the
    assistant says it out loud instead — never a message box, which would
    steal the focus from whatever the user is doing.
"""
from __future__ import annotations

from core import clipboard, outcome


def surface_control(parameters: dict = None, player=None,
                     session_memory=None) -> str:
    a = dict(parameters or {})
    action = str(a.get("action") or "").strip().lower()

    if action == "clipboard_read":
        text = clipboard.read()
        if not text:
            return outcome.done("surface_control", clipboard="", note="the clipboard is empty")
        return outcome.done("surface_control", clipboard=text[:4000])

    if action == "clipboard_write":
        text = str(a.get("text") or "")
        if not text:
            return outcome.failed("surface_control", "there is nothing to copy")
        secret = bool(a.get("secret"))
        if not clipboard.write(text, secret=secret):
            return outcome.failed("surface_control", "the clipboard could not be written to")
        return outcome.done("surface_control", copied=len(text),
                            note="not kept in the history" if secret else "")

    if action == "clipboard_history":
        rows = clipboard.history(int(a.get("limit") or 20))
        if not rows:
            return outcome.done("surface_control", items=0, note="nothing has been copied")
        body = "\n".join(f"{r.get('text')!r}" for r in rows)
        return outcome.done("surface_control", items=len(rows), report=body[:4000])

    if action == "clipboard_clear":
        clipboard.clear()
        clipboard.clear_history()
        return outcome.done("surface_control", note="the clipboard and its history are empty")

    if action == "notify":
        title = str(a.get("title") or "JARVIS")
        message = str(a.get("message") or "")
        if not message:
            return outcome.failed("surface_control", "there is nothing to say")
        shown = _toast(title, message)
        if not shown:
            try:
                if player is not None and hasattr(player, "write_log"):
                    player.write_log(f"NOTIFY: {title} — {message}")
            except Exception:
                pass
            return outcome.done("surface_control", toast=False,
                                note="this system showed no toast, so it was written to the log")
        return outcome.done("surface_control", toast=True)

    return outcome.failed("surface_control",
                          f"{action!r} is not something this tool does")


def _toast(title: str, message: str) -> bool:
    """A toast, where the platform has one."""
    try:
        from win10toast import ToastNotifier
        ToastNotifier("JARVIS").show_toast(title, message, duration=5)
        return True
    except Exception:
        return False


TOOL = {
    "name": "surface_control",
    "description": (
        "The clipboard and the system's notifications.\n\n"
        "clipboard_read = what is on the clipboard now.\n"
        "clipboard_write (text) = put something on the clipboard; secret=true "
        "means it is a credential and is not kept in the history.\n"
        "clipboard_history = what was copied recently.\n"
        "clipboard_clear = empty the clipboard and its history.\n"
        "notify (title, message) = show a notification on the machine.\n\n"
        "A secret is never kept in the clipboard history: the vault types "
        "secrets as characters and never copies them."),
    "brief": "Clipboard (read, write, history, clear) and system notifications.",
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING",
                       "enum": ["clipboard_read", "clipboard_write", "clipboard_history",
                                "clipboard_clear", "notify"]},
            "text": {"type": "STRING", "description": "for clipboard_write: what to copy"},
            "secret": {"type": "BOOLEAN",
                       "description": "for clipboard_write: true when it is a credential"},
            "title": {"type": "STRING", "description": "for notify: the title"},
            "message": {"type": "STRING", "description": "for notify: what to say"},
            "limit": {"type": "INTEGER", "description": "for clipboard_history: how many"},
        },
        "required": ["action"],
    },
    "handler": surface_control,
}
