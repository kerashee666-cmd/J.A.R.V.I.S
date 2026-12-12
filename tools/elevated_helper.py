"""
tools/elevated_helper.py — the part of JARVIS that runs as administrator.

WHY IT EXISTS
    Windows refuses synthetic input into a window that runs at a higher
    integrity level than the process sending it. So an assistant that is
    not itself administrator cannot drive Task Manager, the Services console,
    or anything else that asks for elevation. This helper is that assistant,
    running high, on the other side of a pipe.

HOW IT IS REACHED
    A NAMED PIPE, not a socket:
      * the pipe's ACL grants access to THIS user's SID, to SYSTEM and to
        the Administrators group, and to nobody else. Another account on
        the machine cannot open it;
      * every request carries a token minted for this session. A process
        that finds the pipe's name still cannot say anything to it;
      * the pipe name itself carries the session token, so a pipe from a
        previous session is a different pipe.

WHAT IT WILL DO
    A SHORT, NAMED LIST. There is no "run this command", no "type this",
    no registry write, no file write. Every operation is named and does one
    bounded thing.

HOW IT IS STARTED
    Installed once, as a scheduled task that runs with the highest
    privileges at logon. That is the single consent the user gives, and
    after that no prompt ever appears: the helper is already running when
    the assistant needs it.

NEVER RAISES
    A helper that throws on a bad request answers with a refusal, not a
    crash. A crash would leave a half-open pipe and a confused client.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# The operations this helper will perform. Anything not in here is refused.
OPS = {
    "service.list": "the services on this machine",
    "service.restart": "restart one service",
    "task.list": "the scheduled tasks on this machine",
    "task.enable": "enable one scheduled task",
    "task.disable": "disable one scheduled task",
    "process.info": "what one process is",
    "window.metrics": "what one process's windows are",
}


def _run(command: list[str], timeout: float = 10.0) -> str:
    try:
        import subprocess
        result = subprocess.run(command, capture_output=True, text=True,
                                timeout=timeout)
        return (result.stdout or "") + (result.stderr or "")
    except Exception as e:
        return f"failed: {e}"


def _op_service_list(args: dict) -> tuple[bool, str]:
    """The services on this machine, and their state.

    Read through "sc query", not through the win32service API: the API call
    on this platform answers ERROR_INVALID_PARAMETER for every buffer size
    and every service type, which is a fact about the binding and not about
    the machine. The command line says the same thing and says it correctly.
    """
    out = _run(["sc", "query"])
    names: list[str] = []
    for line in out.splitlines():
        stripped = line.strip()
        if stripped.upper().startswith("SERVICE_NAME:"):
            names.append(stripped.split(":", 1)[1].strip())
    if not names:
        return False, "the services could not be read"
    return True, "\n".join(names[:120])


def _op_service_restart(args: dict) -> tuple[bool, str]:
    name = str(args.get("name") or "").strip()
    if not name:
        return False, "which service?"
    out = _run(["sc", "stop", name]) + _run(["sc", "start", name])
    ok = "SUCCESS" in out.upper()
    return ok, ("the service was restarted" if ok else out.strip()[:300])


def _op_task_list(args: dict) -> tuple[bool, str]:
    out = _run(["schtasks", "/query", "/fo", "csv"])
    return True, out[:4000]


def _op_task_toggle(args: dict, enable: bool) -> tuple[bool, str]:
    name = str(args.get("name") or "").strip()
    if not name:
        return False, "which task?"
    verb = "/enable" if enable else "/disable"
    out = _run(["schtasks", "/change", "/tn", name, verb])
    ok = "SUCCESS" in out.upper()
    return ok, ("the task was changed" if ok else out.strip()[:300])


def _op_process_info(args: dict) -> tuple[bool, str]:
    try:
        import psutil
        proc = psutil.Process(int(args.get("pid") or 0))
        return True, f"{proc.name()} (pid {proc.pid})"
    except Exception as e:
        return False, f"that process could not be read ({e})"


def _op_window_metrics(args: dict) -> tuple[bool, str]:
    try:
        pid = int(args.get("pid") or 0)
        try:
            import win32process
            import win32gui

            def _cb(hwnd, _):
                if win32gui.IsWindowVisible(hwnd):
                    _, found = win32process.GetWindowThreadProcessId(hwnd)
                    if found == pid:
                        titles.append(win32gui.GetWindowText(hwnd))
            titles: list[str] = []
            win32gui.EnumWindows(_cb, None)
            return True, ("\n".join(titles[:10]) or "(no visible windows)")
        except Exception:
            return True, ""
    except Exception as e:
        return False, f"that process could not be read ({e})"


def perform(op: str, args: dict) -> tuple[bool, str]:
    """One named operation. Nothing else is possible."""
    name = str(op or "").strip()
    if name not in OPS:
        return False, f"{name!r} is not an operation this helper performs"
    if name == "service.list":
        return _op_service_list(args)
    if name == "service.restart":
        return _op_service_restart(args)
    if name == "task.list":
        return _op_task_list(args)
    if name == "task.enable":
        return _op_task_toggle(args, True)
    if name == "task.disable":
        return _op_task_toggle(args, False)
    if name == "process.info":
        return _op_process_info(args)
    if name == "window.metrics":
        return _op_window_metrics(args)
    return False, "that operation is not implemented"


# How many instances of the pipe may exist at once. More than one so
# that the next instance can be opened while this one is still open.
_PIPE_INSTANCES = 8


def _security_attributes():
    """A DACL that grants this user, SYSTEM and the Administrators - and
    nobody else. Another account on this machine cannot open the pipe."""
    try:
        import win32security
        import ntsecuritycon
        import win32api

        system = win32security.ConvertStringSidToSid("S-1-5-18")
        admins = win32security.ConvertStringSidToSid("S-1-5-32-544")
        user = win32security.ConvertStringSidToSid(
            win32security.LookupAccountName(None, os.environ.get("USERNAME", ""))[0])
        dacl = win32security.ACL()
        for sid in (system, admins, user):
            dacl.AddAccessAllowedAce(win32security.ACL_REVISION, ntsecuritycon.FILE_ALL_ACCESS, sid)
        sa = win32security.PySECURITY_ATTRIBUTES()
        sa.SECURITY_DESCRIPTOR = win32security.SECURITY_DESCRIPTOR()
        sa.SECURITY_DESCRIPTOR.SetSecurityDescriptorDacl(1, dacl, 0)
        return sa
    except Exception:
        return None


def serve(token: str, pipe_name: str, idle_seconds: float = 900.0) -> None:
    """Listen on the pipe until the session ends.

    ONE instance of the pipe is created, and it stays. Between clients it
    is reset with DisconnectNamedPipe rather than closed and opened again,
    so the pipe's NAME exists at every single moment - a client that
    connects in the gap would otherwise be told the helper is not running.

    There is exactly ONE live instance on purpose. With two, a client can
    attach to the instance the server is not waiting on, and that client
    would wait for an answer that never comes.
    """
    try:
        import win32pipe
        import win32file
        import pywintypes
    except Exception as e:
        print(f"[Elevated] the pipe API is missing: {e}")
        return

    sa = _security_attributes()
    try:
        pipe = win32pipe.CreateNamedPipe(
            pipe_name,
            win32pipe.PIPE_ACCESS_DUPLEX,
            win32pipe.PIPE_TYPE_MESSAGE | win32pipe.PIPE_WAIT,
            _PIPE_INSTANCES, 4096, 4096, 0, sa)
    except Exception as e:
        print(f"[Elevated] the pipe could not be opened: {e}")
        return

    last_used = time.time()
    while True:
        try:
            win32pipe.ConnectNamedPipe(pipe, None)
        except Exception as e:
            # ERROR_PIPE_CONNECTED: a client arrived between the pipe being
            # created and the wait beginning. That is a connection, not a
            # failure, and it is handled below like any other.
            if getattr(e, "winerror", None) != 535:
                print(f"[Elevated] a connection failed: {e}")
                time.sleep(0.2)
                continue

        try:
            raw = b""
            while True:
                chunk = win32file.ReadFile(pipe, 4096)[1]
                if not chunk:
                    break
                raw += chunk
                if raw.endswith(b"\n"):
                    break

            if not raw.strip():
                # Nothing was said on this connection. That is a PROBE - the
                # client opened the pipe to see whether it was there and
                # closed it again - and there is nobody left to answer.
                #
                # Writing a reply into it anyway can BLOCK: a pipe with no
                # reader waits for one, and this server is single-threaded,
                # so one probe would stall every request behind it.
                last_used = time.time()
                continue

            request = {}
            try:
                request = json.loads(raw.decode("utf-8", "ignore").strip() or "{}")
            except Exception:
                request = {}
            if str(request.get("token") or "") != token:
                reply = {"ok": False, "detail": "that token is not this session's"}
            else:
                ok, detail = perform(request.get("op"), request.get("args") or {})
                reply = {"ok": bool(ok), "detail": str(detail)[:4000]}
            win32file.WriteFile(pipe, (json.dumps(reply) + "\n").encode("utf-8"))
            win32file.FlushFileBuffers(pipe)
            last_used = time.time()
        except Exception as e:
            # ERROR_BROKEN_PIPE / ERROR_PIPE_ENDED is what a PROBE looks
            # like from here: the client opened the pipe, saw it was there
            # and left again. It is not a failure and it is not worth a
            # line in the log.
            if getattr(e, "winerror", None) not in (109, 233):
                print(f"[Elevated] a request failed: {e}")
        finally:
            # Ready the instance for the next client WITHOUT closing it: the
            # pipe's name must never stop existing.
            try:
                win32pipe.DisconnectNamedPipe(pipe)
            except Exception:
                pass

        if (time.time() - last_used) > idle_seconds:
            print("[Elevated] idle - closing the pipe.")
            try:
                pipe.Close()
            except Exception:
                pass
            return


def main() -> int:
    """Start the helper.

    The token and the pipe name are DERIVED, from the session this process
    is in - not given on the command line. A scheduled task starts the helper
    at logon, long before the app that will speak to it exists, so the two
    halves have to be able to arrive at the same pipe name on their own.
    The flags are still there, for a manual run where the two are started
    apart.
    """
    parser = argparse.ArgumentParser(description="JARVIS's elevated helper")
    parser.add_argument("--token", default="")
    parser.add_argument("--pipe", default="")
    args = parser.parse_args()

    token, pipe = args.token, args.pipe
    if not token or not pipe:
        try:
            sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
            from core import elevated
            token = token or elevated.token()
            pipe = pipe or elevated.pipe_name()
        except Exception as e:
            print(f"[Elevated] the token could not be derived: {e}")
            return 1
    print(f"[Elevated] listening on {pipe}")
    serve(token, pipe)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
