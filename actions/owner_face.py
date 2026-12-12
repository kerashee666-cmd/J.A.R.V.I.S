"""Answer only while JARVIS can see the owner.

JARVIS already knows the owner's face: the local presence service matches it
against several enrolled samples, and the result is what greets them when
they come back and what the Face Lock plugin waits for. This tool uses that
same answer for the microphone.

When it is on, the camera must recognise the owner before any microphone
audio is passed to the assistant. Someone else speaking is not transcribed
and gets no answer. When the camera cannot see the owner, JARVIS stays
silent and says why in the activity log, once.

Enrolment is not done here: the face samples live in the SENSE panel, which
already owns the camera, the light and the matching. This file only turns the
microphone's use of that answer on and off, in words.
"""
from __future__ import annotations


def _gate():
    from core.facegate import active_gate
    return active_gate()


def _service():
    try:
        from core.presence import active_service
        return active_service()
    except Exception:
        return None


def _say(player, text: str) -> None:
    if player:
        try:
            player.write_log("JARVIS: " + text)
        except Exception:
            pass


def _set_enabled(enabled: bool, player) -> str:
    from memory.config_manager import save_face_owner_only

    gate = _gate()
    if gate is None:
        return "The face check is not running, sir."
    service = _service()
    if enabled:
        if service is not None and not service.enrolled():
            return ("You have no face enrolled, sir. Open SENSE, choose "
                    "ENROLL OWNER, and look at the camera. Then ask me again.")
        if service is not None:
            try:
                # Monitoring is what opens the camera. Asking for the face
                # check is a fair reason to switch it on if it is off.
                service.set_enabled(True)
            except Exception as exc:
                print(f"[FaceGate] could not start monitoring: {exc}")
    gate.set_enabled(enabled)
    try:
        save_face_owner_only(enabled)
    except Exception as exc:
        print(f"[FaceGate] could not save the setting: {exc}")
    if not enabled:
        return "The face check is off. I listen to whoever speaks."
    return ("The face check is on. I answer only while I can see you. If the "
            "camera is off or cannot see you, I stay silent.")


def _status() -> str:
    gate = _gate()
    if gate is None:
        return "The face check is not running, sir."
    return gate.status_text()


def owner_face(parameters: dict, player=None, speak=None,
               session_memory=None) -> str:
    """The entry point the assistant calls. Never raises."""
    parameters = parameters if isinstance(parameters, dict) else {}
    action = str(parameters.get("action") or "status").strip().lower()
    try:
        if action in ("on", "enable", "start"):
            reply = _set_enabled(True, player)
        elif action in ("off", "disable", "stop"):
            reply = _set_enabled(False, player)
        else:
            reply = _status()
    except Exception as exc:                    # never raise out of a tool
        reply = f"The face check could not do that: {type(exc).__name__}: {exc}"
    _say(player, reply)
    return reply


TOOL = {
    "name": "owner_face",
    "description": (
        "Make JARVIS answer only while the camera recognises the owner's "
        "face. Use it when the owner asks JARVIS to listen only to them, to "
        "check their face before answering, to answer only when it can see "
        "them, to stop checking, or asks whether it knows it is them. The "
        "face itself is enrolled in the SENSE panel; this only switches the "
        "microphone's use of that check on or off. It is not the Windows "
        "sign-in and it does not authenticate anything on the computer."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "on | off | status",
            },
        },
        "required": ["action"],
    },
    "handler": owner_face,
}
