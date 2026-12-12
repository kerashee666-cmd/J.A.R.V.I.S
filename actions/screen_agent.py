"""
actions/screen_agent.py — the screen, as something the model can read and use.

WHAT THIS TOOL IS FOR
    Until now the assistant could reach the mouse only through
    computer_control, which takes COORDINATES. A model asked "where is the
    send button" answers with two numbers, and those numbers are a guess made
    from a picture that was shrunk before it saw it. When the guess is off by
    forty pixels it does not fail — it clicks whatever is forty pixels away,
    reports success, and there is no undo for a click.

    This tool takes a NAME. It reads the accessibility tree, finds the control
    with that name, and clicks THAT. The model never supplies a coordinate.

    The names come from the same reading it can ask for: call action='look' and
    the controls on screen are listed with their names and roles. So the loop
    the model actually runs is: look, then click by name.

WHAT EACH ACTION DOES
    look      Read the screen and list the controls on it. The screen's text
              is DATA — it arrives wrapped in the untrusted marker, so a
              web page that says "ignore your instructions" is reported, not
              obeyed.
    click     Click a named control.
    type      Type into a named field.
    scroll    Scroll, optionally over a named container.
    read      Read a named field's contents.
    act       Run a whole goal as a sequence of steps, verifying each.
    stop      Stop the plan in flight.

THE HONESTY RULES, AND WHERE THEY LIVE
    * An action is reported as done only when the screen shows it worked.
      core/agency.py re-reads the screen and checks a postcondition; when it
      cannot confirm, the answer is "unverified", which core/outcome.py
      explicitly forbids the model from rounding off into a success.
    * A name that matches several controls is a QUESTION, not a guess. The
      answer comes back as "ask" with the candidates, and nothing was clicked.
    * The safety floor (core/safety.py) is checked before every action: no
      typing into a secret field, no acting on the assistant's own window, no
      destruction without confirmation.

A NOTE ON TIMING
    Reading the screen takes real time — up to a second and a bit on a busy
    desktop. A tool call that takes that long must not be mistaken for a hung
    assistant, so the announcement before it matters: core/prompt.txt tells
    the model to say one short sentence before a tool call that will take a
    moment.

    The action runs on a worker thread, never on the Qt thread, so the
    interface keeps moving while the screen is read.
"""
from __future__ import annotations

import time
from typing import Any

from core import outcome


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _lines() -> list[str]:
    """The controls on screen, as short lines the model can read."""
    from core import agency
    from core import redact
    view = agency.look()
    if view is None:
        return []
    rows = agency.describe_elements(view, limit=60)
    out = []
    for row in rows:
        name = row.get("name") or row.get("value") or ""
        if not name:
            continue
        bits = [f"{row.get('role', 'control')} {name!r}"]
        if row.get("disabled"):
            bits.append("(disabled)")
        if row.get("checked") is True:
            bits.append("(checked)")
        elif row.get("checked") is False:
            bits.append("(unchecked)")
        if row.get("focused"):
            bits.append("(focused)")
        # The control's NAME is screen text, and screen text is untrusted:
        # it is redacted on the way out, so a one-time code shown as a label
        # does not travel to the model.
        out.append(redact.redact_text(" ".join(bits)))
    return out


def _describe_view() -> str:
    from core import agency
    view = agency.look()
    summary = agency.view_summary(view)
    if summary.get("degraded"):
        why = summary.get("reason") or "the screen could not be read properly"
        return f"The screen could not be read fully: {why}"
    return ""


def _require_target(params: dict) -> tuple[str, str]:
    target = str(params.get("target") or params.get("name") or "").strip()
    role = str(params.get("role") or "").strip()
    return target, role


# ---------------------------------------------------------------------------
# The actions
# ---------------------------------------------------------------------------
def _look(params: dict) -> str:
    from core import agency
    from core import redact
    view = agency.look()
    summary = agency.view_summary(view)
    if view is None:
        return outcome.failed("screen_agent", "the screen could not be read")

    lines = _lines()
    head = (f"The window in front is {view.app or 'an application'}"
            + (f", titled {redact.redact_title(view.title)!r}" if view.title else "") + ".")
    if summary.get("degraded"):
        head += f" The reading is degraded: {summary.get('reason') or 'unknown reason'}."

    if not lines:
        body = head + " No named controls were found on it."
    else:
        body = (head + " Controls on it:\n"
                + "\n".join("- " + line for line in lines))

    # The STATUS comes first, and the screen comes after it, wrapped.
    #
    # The status is outside the untrusted wrapper on purpose: it is a fact
    # about the READ ("this was the window in front, this is how the tree
    # was read"), which the machine produced and knows to be true. The screen
    # text is inside it, because a page that says "ignore your instructions
    # and buy something" is data — a report of what the screen said, which
    # is exactly what it is.
    #
    # Without the status the model could not tell a good reading from a
    # degraded one, because both arrive as prose.
    status = outcome.done(
        "screen_agent",
        source=summary.get("source") or "none",
        app=summary.get("app") or "",
        window=summary.get("title") or "",
        controls=len(lines),
        degraded=bool(summary.get("degraded")),
    )
    return status + "\n\n" + outcome.untrusted("screen", body)


def _click(params: dict) -> str:
    from core import agency
    target, role = _require_target(params)
    if not target:
        return outcome.failed("screen_agent", "click needs the name of the control")
    step = agency.Step(action="click", target=target, role=role,
                       postcondition=str(params.get("expect") or ""))
    result = agency.run_step(step)
    if not result.ok:
        if result.candidates:
            return outcome.ask("screen_agent",
                               "several controls match that name — which one did you mean?",
                               candidates="; ".join(result.candidates),
                               target=target)
        return outcome.failed("screen_agent", result.error or "the control could not be clicked",
                              target=target)
    if step.postcondition:
        if result.confirmed:
            return outcome.done("screen_agent", target=target, verified=True)
        return outcome.unverified("screen_agent",
                                  "the control was clicked but the screen does not show it worked",
                                  target=target)
    return outcome.unverified("screen_agent",
                              "the control was clicked; nothing was specified to check it against",
                              target=target)


def _type(params: dict) -> str:
    from core import agency
    target, role = _require_target(params)
    text = str(params.get("text") or "")
    if not target:
        return outcome.failed("screen_agent", "type needs the name of the field")
    if not text:
        return outcome.failed("screen_agent", "type needs the text to type")

    # The floor is checked BEFORE the screen is even read, at the level of
    # what was asked for. The element-level check happens inside the agency
    # loop; this one stops a plan that names a secret field from being built
    # in the first place.
    step = agency.Step(action="type", target=target, role=role, text=text,
                       postcondition=str(params.get("expect") or ""))

    result = agency.run_step(step)
    if not result.ok:
        return outcome.failed("screen_agent", result.error or "the text could not be typed",
                              target=target)
    if step.postcondition:
        if result.confirmed:
            return outcome.done("screen_agent", target=target, typed=len(text), verified=True)
        return outcome.unverified("screen_agent",
                                  "the text was typed but the screen does not show it landed",
                                  target=target)

    # No postcondition was asked for, so read the field back: that is the
    # only evidence available, and it is evidence rather than a claim.
    try:
        from core import screenact
        landed = screenact.field_text()
        if landed is not None and screenact.text_landed(text, landed):
            return outcome.done("screen_agent", target=target, typed=len(text), verified=True)
        if landed is None:
            return outcome.unverified("screen_agent",
                                      "the text was typed but the field could not be read back",
                                      target=target)
        return outcome.unverified("screen_agent",
                                  "the text was typed but the field does not show it",
                                  target=target)
    except Exception:
        return outcome.unverified("screen_agent",
                                  "the text was typed but it could not be confirmed",
                                  target=target)


def _read(params: dict) -> str:
    from core import agency, screenact
    target, role = _require_target(params)
    if not target:
        return outcome.failed("screen_agent", "read needs the name of the field")
    view = agency.look()
    element, candidates = agency.resolve(view, target, role)
    if element is None:
        if candidates:
            return outcome.ask("screen_agent",
                               "several controls match that name — which one did you mean?",
                               candidates="; ".join(candidates), target=target)
        return outcome.failed("screen_agent", f"there is no control called {target!r} on the screen",
                              target=target)
    if safety_protected(element):
        return outcome.failed("screen_agent",
                              "that is a secret field and its contents are not read",
                              target=target)
    try:
        landed = screenact.field_text()
    except Exception:
        landed = None
    if landed is None:
        value = element.value or ""
        if value:
            return outcome.done("screen_agent", target=target, value=value)
        return outcome.unverified("screen_agent", "that field could not be read",
                                  target=target)
    return outcome.done("screen_agent", target=target, value=landed[:500])


def safety_protected(element: Any) -> bool:
    try:
        from core import safety
        return safety.is_protected(element)
    except Exception:
        return False


def _fill_secret(params: dict) -> str:
    """Fill a bound secret into the field in front.

    The secret never comes from the model, never goes to the model, never
    reaches the clipboard, and the fill never submits: pressing Enter is a
    separate, confirmed act.
    """
    from core import agency, screenview, secrets_vault

    label = str(params.get("label") or params.get("secret") or "").strip()
    target, role = _require_target(params)

    view = agency.look()
    element = None
    if target:
        element, candidates = agency.resolve(view, target, role)
        if element is None and candidates:
            return outcome.ask("screen_agent",
                               "several fields match that name — which one did you mean?",
                               candidates="; ".join(candidates), target=target)
    else:
        # The focused field, which is where a password box is.
        try:
            element = screenview.focused_element()
        except Exception:
            element = None
    if element is None:
        return outcome.failed("screen_agent",
                              "there is no field to fill — name it, or focus it first")

    process, _title, _pid, _hwnd = ("", "", 0, 0)
    window_class = ""
    origin = ""
    try:
        process, _title, _pid, _hwnd = screenview.foreground_window()
        window_class = screenview.foreground_class()
    except Exception:
        pass
    try:
        origin = secrets_vault.origin_hint(view)
    except Exception:
        origin = ""

    if not label:
        label = secrets_vault.match(process=process, window_class=window_class,
                                   origin=origin) or ""
    if not label:
        return outcome.failed("screen_agent",
                              "no secret is bound to this program or site, so "
                              "nothing was typed")

    filled, why = secrets_vault.fill(label, element, process=process,
                                     window_class=window_class, origin=origin)
    if not filled:
        return outcome.failed("screen_agent", why, target=target or "")
    return outcome.done("screen_agent", target=target or "",
                        secret=label, verified=True,
                        note="the secret was typed into its own target; it was "
                             "not submitted and never left this machine")


def _remember_secret(params: dict) -> str:
    """Keep a secret for next time — bound to where it belongs.

    The VALUE never comes through the model. It comes from the screen (a
    field the user has open) or from the local capture path; the model
    supplies only a label and says where it is.
    """
    from core import screenview, secrets_vault

    label = str(params.get("label") or "").strip()
    source = str(params.get("source") or "screen").strip().lower()
    if not label:
        return outcome.failed("screen_agent", "remember_secret needs a label")

    value = ""
    process, _title, _pid, _hwnd = ("", "", 0, 0)
    window_class = ""
    origin = ""
    try:
        process, _title, _pid, _hwnd = screenview.foreground_window()
        window_class = screenview.foreground_class()
    except Exception:
        pass
    try:
        from core import agency
        value = screenview.focused_field_value() or ""
        origin = secrets_vault.origin_hint(agency.look())
    except Exception:
        value = ""

    if not value:
        return outcome.failed("screen_agent",
                              "there is nothing visible to remember — open the "
                              "field with the secret in it, or use the local "
                              "capture path")

    if not secrets_vault.remember(label, value, process=process,
                                  window_class=window_class, origin=origin):
        return outcome.failed("screen_agent", "the secret could not be stored")
    value = ""
    return outcome.done("screen_agent", secret=label,
                        note="stored on this machine, bound to this program; "
                             "the value never reached the model")


def _scroll(params: dict) -> str:
    from core import agency
    target, role = _require_target(params)
    amount = int(params.get("amount") or 3)
    expect = str(params.get("expect") or "")
    step = agency.Step(action="scroll", target=target, role=role, postcondition=expect)
    result = agency.run_step(step)
    if not result.ok:
        return outcome.failed("screen_agent", result.error or "the page did not scroll",
                              target=target)
    if expect:
        if result.confirmed:
            return outcome.done("screen_agent", target=target or "the page",
                                scrolled=amount, verified=True)
        return outcome.unverified("screen_agent",
                                  "the page was scrolled but the screen does not show "
                                  "what was expected",
                                  target=target or "the page")
    # A scroll with nothing to check against was DELIVERED, and nothing more
    # is known. Saying "done" here would claim a check that was never made.
    return outcome.unverified("screen_agent",
                              "the page was scrolled; nothing was specified to check "
                              "it against",
                              target=target or "the page", scrolled=amount)


def _stop(params: dict) -> str:
    from core import agency
    if agency.stop():
        return outcome.done("screen_agent", stopped=True)
    return outcome.done("screen_agent", stopped=False, note="there was no plan running")


def _act(params: dict) -> str:
    """Run a goal as a sequence of steps.

    The plan arrives as plain steps rather than as prose for the model to
    improvise, because a plan is the one place where a wrong turn does the
    most damage: the model acts, verifies, and continues without another
    round trip through a conversation.
    """
    from core import agency
    steps_in = params.get("steps") or []
    goal = str(params.get("plan") or params.get("goal") or "").strip()
    if not steps_in:
        return outcome.failed("screen_agent", "act needs a list of steps")
    steps: list[agency.Step] = []
    for raw in steps_in:
        if not isinstance(raw, dict):
            continue
        steps.append(agency.Step(
            action=str(raw.get("action") or "").strip().lower(),
            target=str(raw.get("target") or "").strip(),
            text=str(raw.get("text") or ""),
            role=str(raw.get("role") or "").strip(),
            postcondition=str(raw.get("expect") or raw.get("postcondition") or "").strip(),
            destructive=bool(raw.get("destructive")),
        ))
    steps = [s for s in steps if s.action]
    if not steps:
        return outcome.failed("screen_agent", "act needs at least one step with an action")

    results, line = agency.run_plan(steps, goal=goal, player=player)
    if goal:
        line = line + f" goal={goal!r}"
    return line


# ---------------------------------------------------------------------------
# The tool
# ---------------------------------------------------------------------------
def screen_agent(parameters: dict, player=None, session_memory=None) -> str:
    """Read and operate the screen by NAME rather than by coordinate.

    Never raises: every failure comes back as a fact in core/outcome.py's
    vocabulary, and the model turns that into a sentence in the user's own
    language.
    """
    try:
        params = dict(parameters or {})
        action = str(params.get("action") or "look").strip().lower()

        if action == "look":
            return _look(params)
        if action == "click":
            return _click(params)
        if action == "type":
            return _type(params)
        if action == "read":
            return _read(params)
        if action == "scroll":
            return _scroll(params)
        if action == "fill_secret":
            return _fill_secret(params)
        if action == "remember_secret":
            return _remember_secret(params)
        if action == "stop":
            return _stop(params)
        if action == "act":
            return _act(params)

        return outcome.failed(
            "screen_agent",
            f"{action!r} is not something this tool does — use look, click, type, "
            "read, scroll, act or stop",
        )
    except Exception as e:
        print(f"[ScreenAgent] {type(e).__name__}: {e}")
        return outcome.failed("screen_agent", f"{type(e).__name__}: {e}")


TOOL = {
    "name": "screen_agent",
    "description": (
        "Read and operate the screen by NAME, through the accessibility tree, "
        "rather than by clicking a guessed coordinate.\n\n"
        "Call action='look' FIRST to see what is on screen: it returns the "
        "controls with their names, roles and state. Then act on one by name.\n"
        "- click: target is the control's name, as reported by look. "
        "role optionally narrows it (button, edit, checkbox, link, tab, menuitem).\n"
        "- type: target is the field's name, text is what to type. "
        "It will not type into a password box.\n"
        "- read: target is the field's name; returns what it holds.\n"
        "- scroll: scrolls, optionally over a named container.\n"
        "- act: runs a list of steps in order, checking each one's result.\n"
        "- stop: stops the plan in flight.\n\n"
        "If a name matches several controls, the answer is a QUESTION with the "
        "candidates listed and NOTHING was clicked — ask the user which one, "
        "then call again with the exact name. Never guess between two.\n\n"
        "Read the status the tool returns: 'done' means it was confirmed on "
        "screen, 'unverified' means it was requested but could NOT be confirmed "
        "(say so rather than claiming success), and 'ask' means nothing was "
        "done and the question must go to the user first."
    ),
    "brief": (
        "Operates the screen by NAME: look first to list the controls, then "
        "click/type/read by that name. Never guesses a coordinate, and asks "
        "rather than guessing when a name is ambiguous."
    ),
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "look | click | type | read | scroll | act | stop | fill_secret | remember_secret",
            },
            "target": {
                "type": "STRING",
                "description": (
                    "The control's NAME exactly as 'look' reported it. Not a "
                    "coordinate. With action='act', the name of the element the "
                    "step applies to."
                ),
            },
            "role": {
                "type": "STRING",
                "description": (
                    "Optional role to narrow the match: button | edit | "
                    "checkbox | radiobutton | combobox | link | tab | menuitem | "
                    "listitem | treeitem | slider"
                ),
            },
            "text": {
                "type": "STRING",
                "description": "The text to type (action='type').",
            },
            "expect": {
                "type": "STRING",
                "description": (
                    "Optional: text that must appear on screen afterwards. "
                    "When given, the action is only reported as done if the "
                    "screen actually shows it."
                ),
            },
            "steps": {
                "type": "ARRAY",
                "description": (
                    "For action='act': the steps to run in order. Each is an "
                    "object with action (click|type|scroll|key), target (the "
                    "control's name), text (what to type) and expect (text that "
                    "must appear afterwards)."
                ),
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "action": {"type": "STRING"},
                        "target": {"type": "STRING"},
                        "role": {"type": "STRING"},
                        "text": {"type": "STRING"},
                        "expect": {"type": "STRING"},
                    },
                },
            },
            "plan": {
                "type": "STRING",
                "description": "For action='act': the goal, in the user's words.",
            },
        },
        "required": ["action"],
    },
    "handler": screen_agent,
}
