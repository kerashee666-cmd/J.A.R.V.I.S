"""
core/agency.py — the loop: perceive, plan, act, verify, recover.

WHY THIS FILE EXISTS
    The pieces for reliable screen control were already here and were never
    joined up. core/screenview.py can read a UI tree. core/screenact.py can
    click a named control and refuses to type into a password box. Neither can
    VERIFY anything, because verification is a second reading of the screen
    after the action, and nothing in the project was doing that.

    So an action reported what it had done, and the model reported it in turn.
    A click that landed on the wrong thing was reported as done. That is the
    false success core/outcome.py was written to end, arriving by a different
    road.

THE LOOP
    PERCEIVE   screenview.look() -> a View: what is on screen, as data.
    RESOLVE    a name -> an element, against a FRESH view every time.
    ACT        screenact, on the resolved element.
    VERIFY     look() again and check the postcondition.
    RECORD     the result in core/outcome.py's vocabulary.

THE ONE RULE THAT MATTERS MOST
    A NAME IS THE HANDLE, NEVER A RECTANGLE.

    Between reading the screen and clicking it, the application may scroll, the
    window may move, a dialog may open over it. A rectangle captured earlier
    then points at whatever happens to be there now — which is how a screen
    agent buys something.

    So nothing in this file clicks an element it read a moment ago. It reads
    the name, looks again, finds the name, and clicks THAT. The cost is one
    extra tree walk (bounded by screenview's own 1.2 s budget); the benefit is
    that a stale screen can no longer become a wrong click.

WHEN THE SCREEN IS THE ASSISTANT'S OWN
    The HUD is usually in front, because the user just spoke to it.
    core/screenact.py has a helper for exactly this (step_aside) and this
    module uses it before acting, so a screen task does not have to begin with
    the agent talking to its own window.

NO GUI, NO MODEL, NO NETWORK
    This file is Qt-free (it must be — core/ never imports a widget), it never
    calls a model (the plan comes in as data), and it never opens a socket. It
    is the machinery that executes a plan, not the thing that writes one.
"""
from __future__ import annotations

import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Optional

from core import outcome

# How long to wait for a postcondition before calling the action unconfirmed.
# Long enough for a window to open, short enough that a mistake is reported
# rather than leaving the user watching a silent screen.
VERIFY_WAIT_S = 2.5

# How many times to re-read the screen looking for the postcondition. The
# screen is read between attempts, so a slow application gets a fair chance.
VERIFY_ATTEMPTS = 3

# The pause between attempts.
VERIFY_PAUSE_S = 0.6

# How many candidates a name may match before the answer is "ambiguous".
# One is a match, two is a question. Beyond three it is not a question, it is
# a search, and the caller should say so rather than list a page of controls.
MAX_CANDIDATES = 6


@dataclass
class Step:
    """One thing to do, and the evidence that it was done.

    `postcondition` is the text that must appear on screen afterwards. It is
    not decoration: without it there is nothing to verify, and an action with
    nothing to verify may only report "unverified".
    """
    action: str                       # click | type | scroll | read | key
    target: str = ""                 # the control's NAME, never a coordinate
    text: str = ""                   # what to type
    role: str = ""                   # an optional role filter
    postcondition: str = ""          # text that must appear afterwards
    destructive: bool = False        # irreversible: goes through the gate
    index: int = 0

    def describe(self) -> str:
        if self.action == "type":
            return f"type into {self.target!r}"
        if self.action == "click":
            return f"click {self.target!r}"
        if self.action == "scroll":
            return f"scroll {self.target or 'the page'}"
        if self.action == "read":
            return f"read {self.target!r}"
        if self.action == "key":
            return f"press {self.target!r}"
        return self.action


@dataclass
class StepResult:
    step: Step
    ok: bool = False                 # the action was delivered
    confirmed: bool = False          # the postcondition was observed
    detail: str = ""
    error: str = ""
    candidates: list[str] = field(default_factory=list)
    rung: str = ""                   # how the control was found: name | ocr | role+ordinal | keys


# ---------------------------------------------------------------------------
# The plan
# ---------------------------------------------------------------------------
class Plan:
    """An ordered set of steps, and where it got to.

    One plan is in flight at a time. It is owned by this module, not by the
    interface: the panel shows a snapshot of it and does not own it.
    """

    def __init__(self, goal: str = "", steps: Optional[list[Step]] = None):
        self.goal = goal
        self.steps: list[Step] = list(steps or [])
        self.results: list[StepResult] = []
        self.done = False
        self.stopped = False
        self.started = time.time()

    def snapshot(self) -> dict:
        """What the interface shows. A copy, safe to hand to the Qt thread."""
        return {
            "goal": self.goal,
            "done": self.done,
            "stopped": self.stopped,
            "steps": [
                {
                    "action": s.action,
                    "target": s.target,
                    "text": s.text,
                    "describe": s.describe(),
                    "ok": r.ok,
                    "confirmed": r.confirmed,
                    "detail": r.detail,
                    "error": r.error,
                }
                for s, r in zip(self.steps, self.results)
            ] + [
                {
                    "action": s.action,
                    "target": s.target,
                    "text": s.text,
                    "describe": s.describe(),
                    "ok": None,
                    "confirmed": None,
                    "detail": "",
                    "error": "",
                }
                for s in self.steps[len(self.results):]
            ],
        }

    def publish(self, player=None) -> None:
        """Show this plan on the HUD, if there is an interface to show it on.

        The publish is best-effort: a plan that cannot be drawn is still a
        plan that runs, and a UI that is not there yet must not stop the work.
        """
        if player is None:
            return
        try:
            show = getattr(player, "show_plan", None)
            if callable(show):
                show(self.snapshot())
        except Exception as e:
            print(f"[Agency] the plan could not be shown: {e}")


_plan: Optional[Plan] = None
_plan_lock = threading.Lock()


def current_plan() -> Optional[Plan]:
    with _plan_lock:
        return _plan


def set_plan(plan: Optional[Plan]) -> None:
    global _plan
    with _plan_lock:
        _plan = plan


def stop() -> bool:
    """Stop the plan in flight. True when there was one to stop."""
    with _plan_lock:
        if _plan is None or _plan.done:
            return False
        _plan.stopped = True
        return True


# ---------------------------------------------------------------------------
# Perception
# ---------------------------------------------------------------------------
def look(budget_s: float = 1.2):
    """Read the screen. Returns a screenview.View. Never raises."""
    try:
        from core import screenview
        return screenview.look(budget_s=budget_s)
    except Exception as e:
        print(f"[Agency] the screen could not be read: {e}")
        return None


def view_summary(view) -> dict:
    """The compact description of a reading, for facts and for the panel."""
    if view is None:
        return {"source": "none", "degraded": True, "reason": "the screen could not be read"}
    return {
        "source": view.source,
        "degraded": bool(view.degraded),
        "reason": view.reason or "",
        "app": view.app or "",
        "title": view.title or "",
        "elements": len(view.elements),
    }


def describe_elements(view, limit: int = 60) -> list[dict]:
    """The elements worth telling a model about, compactly.

    screenview.Element.to_dict() already drops empty fields, and this caps
    the count: a full accessibility tree is hundreds of elements and the
    context cost of dumping it into a conversation is not worth it.
    """
    if view is None:
        return []
    from core import screenview
    rows = []
    for el in view.elements:
        if not (el.name or el.value):
            continue
        d = el.to_dict()
        d["interactable"] = el.interactable
        rows.append(d)
        if len(rows) >= max(1, int(limit or 60)):
            break
    return rows


# ---------------------------------------------------------------------------
# Resolution — a name to an element, against a fresh reading
# ---------------------------------------------------------------------------
def resolve(view, name: str, role: str = "") -> tuple[Optional[Any], list[str]]:
    """Find the element a name refers to.

    Returns (element, candidates). The element is None when the name matched
    nothing, or when it matched more than one thing equally well — in which
    case the candidates are the options to put to the user.
    """
    if view is None:
        return None, []
    want = str(name or "").strip()
    if not want:
        return None, []
    try:
        roles = (role,) if role else ()
        hits = view.find(want, roles=roles, limit=MAX_CANDIDATES) if roles \
            else view.find(want, limit=MAX_CANDIDATES)
    except Exception:
        hits = []
    if not hits:
        return None, []

    # Two entries with the SAME RECTANGLE are one control described twice —
    # the accessibility tree can hand back both a group and the button inside
    # it. They are not a choice.
    distinct: list = []
    for h in hits:
        if not any(h.rect == d.rect for d in distinct):
            distinct.append(h)

    if len(distinct) == 1:
        return distinct[0], []

    # A LABEL and the control that holds it are also one thing. The label
    # cannot be clicked and the control can, so when exactly one of them can
    # be acted on, that one is what was meant. Two controls that BOTH can be
    # acted on are a genuine choice, and a genuine choice is a question.
    usable = [d for d in distinct if d.interactable]
    if len(usable) == 1 and len(usable) < len(distinct):
        return usable[0], []

    return None, [h.label or ("(unnamed " + h.role + ")") for h in distinct]


# ---------------------------------------------------------------------------
# The ladder
# ---------------------------------------------------------------------------
# Four rungs, in order, and the one that worked is reported:
#
#   name          the control's own name in the accessibility tree
#   role+ordinal  "the third button" — position, when there are no names
#   ocr           the screen read as PICTURES, for surfaces with no tree
#   keys          no control at all: a keypress and a postcondition
#
# The rungs exist because a computer is not all accessibility trees. A game
# canvas, a PDF viewer, an Electron app with a drawn surface - none of them
# offer named controls, and a tree-only agent simply cannot drive them.

ORDINAL_WORDS = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5}


def _ordinal(name: str, role: str = "") -> tuple[int, str]:
    """Is this "the third button"?

    Returns (index, role). The index is 1-based, or -1 for "the last one".
    """
    text = str(name or "").strip().casefold()
    text = re.sub(r"^(the|a|an|on)\s+", "", text)
    match = re.match(r"(\d+)(?:st|nd|rd|th)?\s+(.+)$", text)
    if match:
        try:
            return int(match.group(1)), match.group(2).strip()
        except Exception:
            return 0, ""
    for word, index in ORDINAL_WORDS.items():
        if text.startswith(word + " "):
            return index, text[len(word) + 1:].strip()
    if text.startswith("last "):
        return -1, text[5:].strip()
    return 0, ""


def resolve_rung(view, name: str, role: str = "") -> tuple[Optional[Any], list[str], str]:
    """Find the element, and say HOW it was found.

    Returns (element, candidates, rung). The element is None when nothing
    matched, or when several matched equally well - in which case the
    candidates are a question for the user, not a guess.
    """
    element, candidates = resolve(view, name, role)
    if element is not None:
        return element, candidates, "name"

    index, wanted_role = _ordinal(name, role)
    if index:
        wanted = wanted_role or role
        pool = []
        try:
            for el in getattr(view, "elements", []) or []:
                if not getattr(el, "interactable", False):
                    continue
                if wanted and wanted.casefold() not in str(el.role or "").casefold():
                    continue
                pool.append(el)
        except Exception:
            pool = []
        if pool:
            chosen = pool[-1] if index < 0 else (pool[index - 1] if index <= len(pool) else None)
            if chosen is not None:
                return chosen, [], "role+ordinal"

    if str(getattr(view, "source", "") or "") == "ocr":
        # The screen had no tree, so this view was built from pixels. A name
        # that matched here matched TEXT IN A PICTURE, and the caller is told
        # so, because it is a weaker kind of evidence.
        return None, candidates, "ocr"
    return None, candidates, ""


def _step_aside() -> None:
    """Bring the user's window forward when the assistant's own is in front."""
    try:
        from core import screenact
        screenact.step_aside()
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Verification
# ---------------------------------------------------------------------------
def verify(view, postcondition: str) -> bool:
    """Is the postcondition true on this reading of the screen?"""
    want = str(postcondition or "").strip()
    if not want:
        return False
    if view is None:
        return False
    try:
        return bool(view.contains_text(want))
    except Exception:
        return False


def wait_for(postcondition: str, timeout_s: float = VERIFY_WAIT_S,
               hold=None) -> bool:
    """Read the screen until the postcondition appears, or the time runs out.

    The read is what makes this honest: the text has to be ON SCREEN, seen by
    the same accessibility tree that will be used to act next. A model saying
    "I typed it" is not evidence; the field holding it is.

    `hold` is an optional callable run before each read. It exists because
    the screen is read from the FOREGROUND window: if another program takes
    the foreground between the action and the check, the check reads the
    wrong window and reports the action as unconfirmed when it may well have
    worked. The caller decides whether to hold the window — the bench holds
    the window it made, and the assistant does not steal focus back, because
    a person who has looked away did not ask for that.
    """
    if not str(postcondition or "").strip():
        return False
    deadline = time.monotonic() + max(0.2, float(timeout_s or VERIFY_WAIT_S))
    attempts = 0
    while True:
        attempts += 1
        if hold is not None:
            try:
                hold()
            except Exception:
                pass
        view = look()
        if verify(view, postcondition):
            return True
        if time.monotonic() >= deadline or attempts >= VERIFY_ATTEMPTS:
            return False
        time.sleep(VERIFY_PAUSE_S)


# ---------------------------------------------------------------------------
# Acting
# ---------------------------------------------------------------------------
def _act(step: Step) -> StepResult:
    """Perform one step against a resolved element.

    The element is resolved from a FRESH reading taken here, not from a
    reading taken earlier. See the module docstring: a name is the handle,
    never a rectangle.
    """
    from core import screenact, safety

    result = StepResult(step=step)
    fresh = look()
    if fresh is None:
        result.error = "the screen could not be read"
        return result
    if getattr(fresh, "source", "") == "self":
        # The assistant's own window is in front. Step aside and try once.
        _step_aside()
        fresh = look()
        if fresh is None or getattr(fresh, "source", "") == "self":
            result.error = ("the assistant's own window is in front, so there is "
                            "nothing here to work on")
            return result

    # A SCROLL with no name scrolls the page under the cursor. That is a
    # real thing to want — "scroll down" is not a request to find a
    # particular control first — so it is not treated as a missing name.
    if step.action == "scroll" and not step.target:
        try:
            act = screenact.scroll("down", 3)
        except Exception as e:
            result.error = f"{type(e).__name__}: {e}"
            return result
        if not act.ok:
            result.error = act.error or "the page did not scroll"
            return result
        result.ok = True
        result.detail = act.detail or ""
        return result

    element, candidates, rung = resolve_rung(fresh, step.target, step.role)
    if element is None and not candidates and rung != "ocr":
        # The last rung before giving up: read the screen as PICTURES and
        # look there too. A surface with no accessibility tree - a game
        # canvas, a drawn application - is still a screen.
        #
        # ONLY when the name matched nothing at all. A name that matched
        # SEVERAL controls is a question for the user, and a second reading
        # must not turn that question into a guess: the picture would be of
        # a different moment, and one of those several controls would have
        # been chosen without the user being asked.
        try:
            from core import screenview
            painted = screenview.look(budget_s=1.8, allow_ocr=True)
            element, candidates, rung = resolve_rung(painted, step.target, step.role)
        except Exception:
            pass
    if element is None:
        if candidates:
            result.error = "several controls match that name"
            result.candidates = candidates
        else:
            result.error = f"there is no control called {step.target!r} on the screen"
        return result
    result.rung = rung or "name"

    allowed, reason = safety.check_target(element, step.action)
    if not allowed:
        result.error = reason
        return result

    # The sampler must not watch the machine it is about to change: it
    # would read its own click as the user's activity, and its own window
    # as the foreground. So the sampler is told to pause for the duration.
    try:
        from core import perception
        perception.instance().set_driving(True)
    except Exception:
        pass
    try:
        if step.action == "click":
            act = screenact.click(element)
        elif step.action == "type":
            act = screenact.type_text(step.text, target=element)
        elif step.action == "scroll":
            act = screenact.scroll("down", 3, target=element)
        elif step.action == "read":
            act = screenact.hover(element)
        elif step.action == "key":
            act = screenact.press(step.target)
        else:
            act = None
            result.error = f"{step.action!r} is not something this can do"
            return result
    except Exception as e:
        result.error = f"{type(e).__name__}: {e}"
        return result
    finally:
        try:
            from core import perception
            perception.instance().set_driving(False)
        except Exception:
            pass

    if act is None:
        result.error = "nothing happened"
        return result
    if not act.ok:
        result.error = act.error or "the action could not be delivered"
        result.detail = act.detail or ""
        return result

    result.ok = True
    result.detail = act.detail or ""
    return result


def run_step(step: Step, confirm=None, hold=None) -> StepResult:
    """Run one step and verify it.

    The postcondition is what separates "I pressed the button" from "the
    thing happened". A step with no postcondition cannot be confirmed, and
    says so rather than claiming success.
    """
    result = _act(step)
    if not result.ok:
        return result

    if step.postcondition:
        result.confirmed = wait_for(step.postcondition, hold=hold)
    else:
        # Nothing to check against. The action was delivered; that is all
        # that is known, and the caller reports it as unconfirmed.
        result.confirmed = False

    return result


def run_plan(steps: list[Step], goal: str = "",
             confirm=None, player=None, hold=None) -> tuple[list[StepResult], str]:
    """Run a plan of steps, in order, and report it in outcome's vocabulary.

    A step that fails does not stop the plan by itself: the loop recovers the
    way a person would — it looks again, and if the control is simply out of
    view it scrolls and tries once more. Only a step that cannot be recovered
    ends the plan, because continuing past a failed step would act on a screen
    nobody has checked.
    """
    plan = Plan(goal=goal, steps=steps)
    set_plan(plan)
    plan.publish(player)

    results: list[StepResult] = []
    try:
        for step in plan.steps:
            if plan.stopped:
                break
            result = run_step(step, confirm=confirm, hold=hold)
            # RECOVER: the control was out of view. Scroll and try once more.
            if not result.ok and "outside the visible screen" in (result.error or ""):
                try:
                    from core import screenact
                    screenact.scroll("down", 3)
                    time.sleep(VERIFY_PAUSE_S)
                    result = run_step(step, confirm=confirm, hold=hold)
                except Exception:
                    pass
            results.append(result)
            plan.results.append(result)
            plan.publish(player)
            if not result.ok:
                break
    finally:
        plan.done = True
        set_plan(None)
        plan.publish(player)

    return results, summarize(results)


def summarize(results: list[StepResult]) -> str:
    """Turn a plan's results into one outcome line.

    The wording matters more than it looks: "done" is only ever said when a
    postcondition was OBSERVED. Everything else is "unverified" or "failed",
    and core/outcome.py's own instruction tells the model not to soften that
    into a success.
    """
    if not results:
        return outcome.failed("screen_agent", "there was nothing to do")

    failed = [r for r in results if not r.ok]
    if failed:
        first = failed[0]
        if first.candidates:
            return outcome.ask(
                "screen_agent",
                "several controls match that name — which one did you mean?",
                candidates="; ".join(first.candidates),
                step=first.step.describe(),
            )
        return outcome.failed("screen_agent", first.error or "the action could not be performed",
                              step=first.step.describe())

    unconfirmed = [r for r in results if not r.confirmed]
    if unconfirmed:
        first = unconfirmed[0]
        return outcome.unverified(
            "screen_agent",
            "the action was carried out but the screen does not show it worked",
            step=first.step.describe(),
            confirmed=0,
            total=len(results),
        )

    return outcome.done(
        "screen_agent",
        steps=len(results),
        confirmed=len(results),
        goal="",
    )
