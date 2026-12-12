"""
system_control — the machine itself, and not the windows on it.

Screen control reaches what is drawn. This reaches what is not: services,
scheduled tasks, startup entries, network adapters, printers, accounts, the
firewall, the processes, the environment.

TWO TIERS
    READ  facts, free, no confirmation.
    WRITE changes, and EVERY write asks first. There is no quiet write.

WHY EVERY WRITE ASKS
    These are the operations that persist, or that weaken security, or that
    end something the user was relying on. Reversible is not the same as
    safe: a firewall rule that can be undone is still a firewall that was
    off for a while. So the classification is not about undo - it is in
    core/autonomy.py, where it belongs, and it is code rather than judgment.

THE TOKEN
    A write only happens inside a turn the user actually started. The token
    that says so comes from core/provenance.py and is minted by the app, not
    by the model: an action the assistant thought of on its own has no token,
    and an action with no token cannot spend a confirmation.
"""
from __future__ import annotations

from typing import Any

from core import outcome


def _facts(value: Any) -> str:
    """Facts as text the model can read."""
    if isinstance(value, dict):
        return "\n".join(f"{k}: {v}" for k, v in list(value.items())[:30])
    if isinstance(value, list):
        return "\n".join(str(v) for v in value[:30])
    return str(value)


def system_control(parameters: dict = None, player=None,
                   session_memory=None) -> str:
    from core import autonomy, provenance, sysctl

    a = dict(parameters or {})
    action = str(a.get("action") or "read").strip().lower()

    if action == "read":
        op = str(a.get("op") or a.get("what") or "summary").strip().lower()
        fn = sysctl.READ_OPS.get(op)
        if fn is None:
            return outcome.failed("system_control",
                                  f"{op!r} is not something this reads. It reads: "
                                  + ", ".join(sorted(sysctl.READ_OPS)))
        try:
            value = fn()
        except Exception as e:
            return outcome.failed("system_control", f"{type(e).__name__}: {e}")
        if not value:
            return outcome.done("system_control", op=op, note="nothing to report")
        return outcome.done("system_control", op=op, report=_facts(value)[:6000])

    if action == "write":
        op = str(a.get("op") or "").strip().lower()
        spec = sysctl.WRITE_OPS.get(op)
        if spec is None:
            return outcome.failed("system_control",
                                  f"{op!r} is not an operation this machine does. It does: "
                                  + ", ".join(sorted(sysctl.WRITE_OPS)))
        args = {k: a.get(k) for k in spec["args"]}

        # The token: proof that the user asked, in this turn. Without it the
        # write cannot even be asked for.
        token = provenance.current()

        def _run(intent):
            return sysctl.run_write(op, intent.payload.get("args") or {})

        intent = autonomy.Intent(
            verb="system",
            system_area=spec["area"],
            tier="certain",
            dedupe_key=f"sysctl:{op}",
            reason=f"a change to the machine's {spec['area']}",
            payload={"op": op, "args": args, "token": token},
        )
        executor = autonomy.Executor(player=player, runner=_run)
        result = executor.act(intent, token=token, player=player)
        if result.action == "executed":
            return outcome.done("system_control", op=op, detail=result.detail or "")
        if result.action == "asked":
            return outcome.started("system_control", op=op,
                                   note=result.reason or "it asked")
        return outcome.failed("system_control", result.reason or "it did not happen")

    return outcome.failed("system_control",
                          f"{action!r} is not something this tool does — use read "
                          "or write")


TOOL = {
    "name": "system_control",
    "description": (
        "The MACHINE itself, beyond what is on the screen: services, scheduled "
        "tasks, startup entries, network adapters, printers, local accounts, "
        "the firewall, running processes, disks, memory, environment "
        "variables.\n\n"
        "read = facts, free: op = summary | processes | disks | memory | network | "
        "services | tasks | startup | printers | users | firewall | environment.\n"
        "write = a change to the machine, and EVERY write asks for confirmation "
        "first: op = service.restart (name) | task.enable (name) | task.disable "
        "(name) | process.kill (pid) | env.set (name, value).\n\n"
        "A write only happens inside a turn the user started. If the assistant "
        "thought of it on its own, there is nothing to confirm with, and it "
        "will not happen."),
    "brief": "Reads and changes the machine itself: services, tasks, startup, "
             "network, printers, accounts, firewall, processes, disks.",
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "enum": ["read", "write"]},
            "op": {"type": "STRING",
                   "description": "for read: summary | processes | disks | memory | "
                                  "network | services | tasks | startup | printers | "
                                  "users | firewall | environment. for write: "
                                  "service.restart | task.enable | task.disable | "
                                  "process.kill | env.set"},
            "name": {"type": "STRING",
                     "description": "the service, task, variable or account name"},
            "value": {"type": "STRING", "description": "for env.set: the value"},
            "pid": {"type": "INTEGER", "description": "for process.kill: the process id"},
            "enable": {"type": "BOOLEAN", "description": "for task.enable / task.disable"},
        },
        "required": ["action"],
    },
    "handler": system_control,
}
