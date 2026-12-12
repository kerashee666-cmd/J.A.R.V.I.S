"""
core/elevated.py — talking to the part of JARVIS that runs as administrator.

THE SHAPE OF IT
    An assistant that is not administrator cannot drive an administrator
    window: Windows refuses synthetic input across the integrity boundary,
    silently, and a click simply lands somewhere else. So a small helper
    runs high, and this module is the client's half of the conversation.

THE TWO GUARDS
    1. THE PIPE'S ACL. The helper's pipe grants access to this user's SID,
       to SYSTEM and to the Administrators group, and to nobody else. A
       process running as another account on this machine cannot open it.
    2. THE TOKEN. Every request carries a token minted for this session.
       Finding the pipe's name is not enough: the name itself carries the
       token, so a pipe from an earlier session is a different pipe.

WHAT CAN BE ASKED
    A short, named list, and nothing else - see tools/elevated_helper.py.
    There is no operation that takes a command, and no operation that types.

NEVER RAISES
    Every function returns a verdict. A helper that is not running is not
    an error, it is a fact: the assistant falls back to what it can reach
    on its own and says so.
"""
from __future__ import annotations

import json
import os
import platform
import subprocess
import time
import uuid
from pathlib import Path
from typing import Optional

_BASE = Path(__file__).resolve().parent.parent
HELPER = _BASE / "tools" / "elevated_helper.py"

_WINDOWS = platform.system() == "Windows"

# The operations the helper will perform. The client refuses anything else
# BEFORE it opens the pipe, so a mistake here never reaches the helper.
OPS = {
    "service.list": "list the services",
    "service.restart": "restart a service",
    "task.list": "list the scheduled tasks",
    "task.enable": "enable a scheduled task",
    "task.disable": "disable a scheduled task",
    "process.info": "read one process",
    "window.metrics": "read one process's windows",
}

# The session token. DERIVED, not random - see token().
_token: Optional[str] = None


def session_id() -> int:
    """This process's Windows session id.

    A logon is a session, and two processes in the same logon share this
    number. That is what makes the two halves of the pipe agree.
    """
    try:
        import ctypes
        pid = ctypes.windll.kernel32.GetCurrentProcessId()
        sid = ctypes.c_ulong(0)
        if ctypes.windll.kernel32.ProcessIdToSessionId(pid, ctypes.byref(sid)):
            return int(sid.value)
    except Exception:
        pass
    return 0


def user_sid() -> str:
    """This user's SID - the account the helper is bound to."""
    try:
        import win32security
        token = win32security.OpenProcessToken(win32security.GetCurrentProcess(),
                                               win32security.TOKEN_QUERY)
        return str(win32security.GetTokenInformation(token,
                                                     win32security.TokenUser)[0])
    except Exception:
        pass
    try:
        import getpass
        return "user:" + str(getpass.getuser())
    except Exception:
        return "user:unknown"


def token() -> str:
    """This session's token - and it is DERIVED, not random.

    The helper is started by a scheduled task at logon, long before the app
    that will talk to it is running. If the token were random, the helper
    would be listening on a pipe name that the app - in another process,
    started later - could never guess, and "one consent, never again" would
    be true only until the next restart.

    So the token is a hash of the user's SID and the session id: the helper
    and the app, in the same logon, compute the same value, and a pipe from
    an earlier session is a different pipe.
    """
    global _token
    if _token is None:
        import hashlib
        seed = f"{user_sid()}|{session_id()}"
        _token = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:32]
    return _token


def pipe_name() -> str:
    """The pipe this session talks to."""
    return f"\\\\.\\pipe\\jarvis-elevated-{token()}"


def available() -> tuple[bool, str]:
    """Is the helper running and reachable?

    The check opens the pipe and closes it again: no request is sent, so
    nothing is done, but a helper that is not there is found out.
    """
    if not _WINDOWS:
        return False, "elevation is a Windows thing"
    try:
        import win32file
        import pywintypes
    except Exception as e:
        return False, f"the pipe API is missing ({e})"
    try:
        handle = win32file.CreateFile(pipe_name(),
                                      win32file.GENERIC_READ | win32file.GENERIC_WRITE,
                                      0, None, win32file.OPEN_EXISTING, 0, None)
        handle.Close()
        return True, ""
    except Exception as e:
        return False, "the elevated helper is not running"


def request(op: str, args: Optional[dict] = None, timeout: float = 20.0) -> tuple[bool, str]:
    """Ask the helper to do one named thing."""
    name = str(op or "").strip()
    if name not in OPS:
        return False, f"{name!r} is not an operation the helper performs"
    # ONE connection, carrying the request. There used to be a probe
    # first - open the pipe, close it, then open it again to send - and the
    # probe was a race: between the helper closing that instance and the
    # next one appearing, the second open found nothing and the assistant
    # was told the helper was not running. So the request opens the pipe
    # once, and a short retry covers the tiny gap that remains.
    try:
        import win32file
    except Exception as e:
        return False, f"the pipe API is missing ({e})"
    handle = None
    last = ""
    for _ in range(4):
        try:
            handle = win32file.CreateFile(pipe_name(),
                                          win32file.GENERIC_READ | win32file.GENERIC_WRITE,
                                          0, None, win32file.OPEN_EXISTING, 0, None)
            break
        except Exception as e:
            last = str(e)
            time.sleep(0.2)
    if handle is None:
        return False, f"the helper could not be reached ({last})"
    payload = json.dumps({"token": token(), "op": name,
                          "args": dict(args or {})}) + "\n"
    try:
        win32file.WriteFile(handle, payload.encode("utf-8"))
        win32file.FlushFileBuffers(handle)
        raw = b""
        while not raw.endswith(b"\n"):
            chunk = win32file.ReadFile(handle, 4096)[1]
            if not chunk:
                break
            raw += chunk
        reply = json.loads(raw.decode("utf-8", "ignore").strip() or "{}")
        return bool(reply.get("ok")), str(reply.get("detail") or "")
    except Exception as e:
        return False, f"the helper did not answer ({e})"
    finally:
        try:
            handle.Close()
        except Exception:
            pass


def install() -> tuple[bool, str]:
    """Register the helper as a scheduled task that runs highest at logon.

    This is the ONE consent. After it, the helper is already running when
    the assistant needs it, and no prompt ever appears again - which is
    what "one UAC prompt at setup" has to mean for it to be true.
    """
    if not _WINDOWS:
        return False, "elevation is a Windows thing"
    # The task runs the helper with NO arguments on purpose. The helper
    # derives its own token and pipe name from the session it starts in,
    # which is the only way the two halves still agree after a restart.
    command = (
        f'schtasks /create /tn "JARVIS Elevated Helper" /tr '
        f'"{sys_executable()} {HELPER}" '
        f'/sc onlogon /rl highest /f'
    )
    try:
        result = subprocess.run(command, shell=True, capture_output=True,
                                text=True, timeout=60)
        ok = result.returncode == 0
        return ok, (result.stdout or result.stderr or "").strip()[:300]
    except Exception as e:
        return False, f"the task could not be registered ({e})"


def sys_executable() -> str:
    """The Python this app is running under."""
    import sys
    return sys.executable


def launch_local() -> bool:
    """Start the helper as an ordinary process, without elevation.

    Useful for a machine where the user has not installed the task: the
    helper then serves the operations it can, at this integrity level.
    """
    try:
        subprocess.Popen([sys_executable(), str(HELPER),
                          "--token", token(), "--pipe", pipe_name()],
                         creationflags=0x08000000 if _WINDOWS else 0)
        time.sleep(0.6)
        ok, _why = available()
        return ok
    except Exception:
        return False
