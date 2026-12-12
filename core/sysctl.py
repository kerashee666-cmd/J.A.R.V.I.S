"""
core/sysctl.py — the machine itself, not the windows on it.

WHY THIS FILE EXISTS
    Screen control can only reach what is drawn on a screen. Half of a
    computer is not drawn: the services, the scheduled tasks, the startup
    entries, the network adapters, the firewall rules, the printers, the
    accounts. To control "literally everything" there has to be a second
    path, and this is it.

TWO TIERS, AND THE DISTINCTION MATTERS
    READ  facts about the machine. Cheap, safe, no confirmation.
    WRITE changes to the machine. Every one of them is class C - always
          confirmed - because each of them either persists or weakens
          security. There is no write tier that acts quietly.

WHAT IS NOT HERE
    No arbitrary command execution. There is no "run this shell command"
    operation, because that is not a system operation, it is a way of
    bypassing every other rule in this project. The operations here are
    named, bounded, and each one knows what it does.

NEVER RAISES
    Every function returns facts, or an empty result, and never an
    exception. A system query that fails says so.
"""
from __future__ import annotations

import os
import platform
import subprocess
import sys
from typing import Any, Optional

_WINDOWS = platform.system() == "Windows"


def _run(command: list[str], timeout: float = 8.0) -> str:
    """Run a read-only command and return its output. Never raises."""
    try:
        result = subprocess.run(command, capture_output=True, text=True,
                                timeout=timeout, creationflags=0x08000000 if _WINDOWS else 0)
        return (result.stdout or "") + (result.stderr or "")
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# READ
# ---------------------------------------------------------------------------
def processes(limit: int = 20, sort_by: str = "cpu") -> list[dict]:
    """The running processes, heaviest first."""
    rows: list[dict] = []
    try:
        import psutil
        for proc in psutil.process_iter(["pid", "name", "cpu_percent", "memory_info"]):
            try:
                info = proc.info
                rows.append({
                    "pid": int(info.get("pid") or 0),
                    "name": str(info.get("name") or ""),
                    "cpu": float(info.get("cpu_percent") or 0.0),
                    "memory_mb": round(float(getattr(info.get("memory_info"), "rss", 0) or 0) / 1048576, 1),
                })
            except Exception:
                continue
    except Exception:
        return []
    key = "memory_mb" if str(sort_by).startswith("mem") else "cpu"
    rows.sort(key=lambda r: r.get(key, 0), reverse=True)
    return rows[:max(1, int(limit or 20))]


def disks() -> list[dict]:
    """Every mounted disk, with how full it is."""
    rows: list[dict] = []
    try:
        import psutil
        for part in psutil.disk_partitions(all=False):
            try:
                usage = psutil.disk_usage(part.mountpoint)
            except Exception:
                continue
            rows.append({"drive": part.mountpoint, "device": part.device,
                         "total_gb": round(usage.total / 1073741824, 1),
                         "used_gb": round(usage.used / 1073741824, 1),
                         "percent": int(usage.percent)})
    except Exception:
        pass
    return rows


def memory() -> dict:
    """How much memory is in use."""
    try:
        import psutil
        vm = psutil.virtual_memory()
        return {"total_gb": round(vm.total / 1073741824, 1),
                "used_gb": round(vm.used / 1073741824, 1),
                "percent": int(vm.percent)}
    except Exception:
        return {}


def network() -> list[dict]:
    """The network adapters, and whether they are up."""
    rows: list[dict] = []
    try:
        import psutil
        stats = psutil.net_if_stats()
        addrs = psutil.net_if_addrs()
        for name, stat in stats.items():
            row = {"name": name, "up": bool(stat.isup),
                   "speed_mb": int(getattr(stat, "speed", 0) or 0)}
            for addr in (addrs.get(name) or []):
                if getattr(addr, "family", None) and hasattr(addr, "address"):
                    row["address"] = str(addr.address)
                    break
            rows.append(row)
    except Exception:
        pass
    return rows


def services() -> list[dict]:
    """The Windows services, with their state."""
    rows: list[dict] = []
    if not _WINDOWS:
        return rows
    try:
        import win32service
        import win32api
        manager = win32service.OpenSCManager(None, None,
                                             win32service.SC_MANAGER_ENUMERATE_SERVICE)
        for name in win32service.EnumServicesStatus(manager, win32service.SERVICE_WIN32, 0):
            try:
                status = win32service.QueryServiceStatus(manager, name)[1]
                rows.append({"name": name,
                             "state": {1: "stopped", 2: "starting", 3: "stopping",
                                       4: "running"}.get(status, str(status))})
            except Exception:
                continue
    except Exception:
        return rows
    return rows[:80]


def scheduled_tasks() -> list[dict]:
    """The scheduled tasks, as Windows reports them."""
    rows: list[dict] = []
    if not _WINDOWS:
        return rows
    out = _run(["schtasks", "/query", "/fo", "csv", "/v"])
    for line in out.splitlines():
        parts = [p.strip('"') for p in line.split('","')]
        if len(parts) >= 2 and parts[0] and parts[0] != "TaskName":
            rows.append({"name": parts[0], "status": parts[1] if len(parts) > 1 else ""})
    return rows[:80]


def startup_items() -> list[dict]:
    """What starts when the machine does."""
    rows: list[dict] = []
    if _WINDOWS:
        try:
            import winreg
            for hive, label in ((winreg.HKEY_CURRENT_USER, "user"),
                                 (winreg.HKEY_LOCAL_MACHINE, "machine")):
                for key in ("Software\\Microsoft\\Windows\\CurrentVersion\\Run",
                            "Software\\Microsoft\\Windows\\CurrentVersion\\RunOnce"):
                    try:
                        with winreg.OpenKey(hive, key) as handle:
                            index = 0
                            while True:
                                try:
                                    name, value, _t = winreg.EnumValue(handle, index)
                                except OSError:
                                    break
                                rows.append({"name": name, "command": str(value)[:120],
                                             "scope": label})
                                index += 1
                    except Exception:
                        continue
        except Exception:
            pass
    try:
        from core.user_dirs import startup_dir
        folder = startup_dir()
        if folder and folder.exists():
            for item in folder.iterdir():
                rows.append({"name": item.name, "command": "(startup folder)",
                             "scope": "folder"})
    except Exception:
        pass
    return rows


def printers() -> list[dict]:
    """The installed printers."""
    rows: list[dict] = []
    if not _WINDOWS:
        return rows
    try:
        import win32print
        for printer in win32print.EnumPrinters(win32print.PRINTER_ENUM_LOCAL):
            rows.append({"name": str(printer[2]), "driver": str(printer[3]),
                         "port": str(printer[4]), "default": bool(printer[5])})
    except Exception:
        pass
    return rows


def users() -> list[dict]:
    """The local accounts."""
    rows: list[dict] = []
    if not _WINDOWS:
        return rows
    out = _run(["net", "user"])
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[0] not in ("User", "-----"):
            rows.append({"name": parts[0], "comment": parts[1], "active": "Active" in line})
    return rows


def firewall() -> dict:
    """The firewall's state, per profile."""
    out = {}
    if not _WINDOWS:
        return out
    text = _run(["netsh", "advfirewall", "show", "allprofiles", "state"])
    for line in text.splitlines():
        if "State" in line and "Settings" in line:
            profile = line.split()[0].strip()
            state = line.split("State")[-1].strip().strip(".")
            out[profile] = state
    return out


def environment() -> dict:
    """The environment variables that matter to a person."""
    keys = ("USERNAME", "COMPUTERNAME", "OS", "PROCESSOR_ARCHITECTURE",
            "TEMP", "USERPROFILE", "PATH")
    return {k: str(os.environ.get(k, "")) for k in keys}


def system_summary() -> dict:
    """One block of facts about the machine."""
    return {
        "os": f"{platform.system()} {platform.release()}",
        "host": platform.node(),
        "python": sys.version.split()[0],
        "cpu_count": os.cpu_count(),
        "memory": memory(),
        "uptime_hours": _uptime_hours(),
    }


def _uptime_hours() -> float:
    try:
        import psutil
        import time
        return round((time.time() - psutil.boot_time()) / 3600.0, 1)
    except Exception:
        return 0.0


READ_OPS = {
    "processes": processes,
    "disks": disks,
    "memory": memory,
    "network": network,
    "services": services,
    "tasks": scheduled_tasks,
    "startup": startup_items,
    "printers": printers,
    "users": users,
    "firewall": firewall,
    "environment": environment,
    "summary": system_summary,
}


# ---------------------------------------------------------------------------
# WRITE
# ---------------------------------------------------------------------------
# Every write carries the area it belongs to. The area decides the envelope:
# firewall, startup, tasks and accounts are class C whatever else they are.

def service_restart(name: str) -> tuple[bool, str]:
    """Restart a Windows service."""
    if not _WINDOWS:
        return False, "services are a Windows thing"
    out = _run(["sc", "stop", str(name)]) + _run(["sc", "start", str(name)])
    ok = "SUCCESS" in out.upper()
    return ok, ("the service was restarted" if ok else out.strip()[:200] or "it did not work")


def task_toggle(name: str, enable: bool) -> tuple[bool, str]:
    """Enable or disable a scheduled task."""
    if not _WINDOWS:
        return False, "scheduled tasks are a Windows thing"
    verb = "/enable" if enable else "/disable"
    out = _run(["schtasks", "/change", "/tn", str(name), verb])
    ok = "SUCCESS" in out.upper()
    return ok, ("the task was changed" if ok else out.strip()[:200] or "it did not work")


def process_kill(pid: int) -> tuple[bool, str]:
    """End a process."""
    try:
        import psutil
        proc = psutil.Process(int(pid))
        name = proc.name()
        proc.kill()
        return True, f"{name} was ended"
    except Exception as e:
        return False, f"it could not be ended ({e})"


def environment_set(name: str, value: str) -> tuple[bool, str]:
    """Set an environment variable for this user."""
    if not _WINDOWS:
        return False, "that is a Windows thing"
    out = _run(["setx", str(name), str(value)])
    ok = "SUCCESS" in out.upper()
    return ok, ("the variable was set for this user" if ok
                else out.strip()[:200] or "it did not work")


WRITE_OPS = {
    "service.restart": {"fn": service_restart, "area": "service",
                        "args": ["name"], "label": "restart the service"},
    "task.enable": {"fn": task_toggle, "area": "scheduled_task",
                    "args": ["name", "enable"], "label": "enable the scheduled task"},
    "task.disable": {"fn": task_toggle, "area": "scheduled_task",
                     "args": ["name", "enable"], "label": "disable the scheduled task"},
    "process.kill": {"fn": process_kill, "area": "process",
                     "args": ["pid"], "label": "end the process"},
    "env.set": {"fn": environment_set, "area": "environment",
                "args": ["name", "value"], "label": "set the variable"},
}


def run_write(op: str, args: dict) -> tuple[bool, str]:
    """Perform a named write. The caller has already asked the user."""
    spec = WRITE_OPS.get(str(op or ""))
    if not spec:
        return False, f"{op!r} is not an operation this machine does"
    call_args = []
    for key in spec["args"]:
        value = args.get(key)
        if key == "enable":
            value = bool(value)
        call_args.append(value)
    try:
        return spec["fn"](*call_args)
    except Exception as e:
        return False, f"it could not be done ({e})"
