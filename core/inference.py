"""
core/inference.py — from what changed to what should happen.

THE SHAPE OF IT
    Perception produces EVENTS ("the window in front changed", "a field took
    the focus"). Inference turns some of those into INTENTS ("dismiss that
    dialog", "ask which of these two projects", "say one thing").

THE ONE RULE THAT MATTERS MOST
    THE MODEL MAY NOT ACT.

    A detector, which is code, decides what happened and which act fits it,
    and it binds the act to the facts it observed: the window handle, the
    process, the title, the control's name. The model is asked one question
    only - is there anything worth SAYING about this - and its answer is
    limited to nothing, one clause, or one question.

    This is deliberate. Screen text is untrusted, and a model that has read
    a web page can be told by that page to do anything. A model that can
    only speak cannot be used to delete a file, and the words it speaks are
    still bounded by the envelope in core/autonomy.py.

WHAT THE DETECTORS ARE
    A short, fixed catalogue, each one a rule in code:
      * a benign dialog is open and can be closed;
      * a dialog is asking something that changes data;
      * the same control has held the focus for eight minutes (stuck);
      * a download has finished;
      * a meeting has started (which mutes the assistant);
      * two things in the recency store answer the same description;
      * a one-time code is on screen somewhere.

THE MODEL PASS
    Once per meaningful change, not once per tick, and never more than the
    budget allows. It is given the DIFF - what changed, in redacted words -
    and it answers with nothing, a clause, or a question. The request goes
    through core.gemini, so the provider ladder and the deadlines apply.

NEVER RAISES
    A detector that throws must not take the sampler with it. Every one is
    guarded, and a failure is silence.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Optional

from core import autonomy

# core.gemini is imported HERE, at module load, and not lazily inside the
# model pass. The reason is not tidiness:
#
#   core.gemini pulls in asyncio, which pulls in ssl, which imports modules
#   for the first time in the process. On Windows that import can trigger a
#   garbage collection, and a collection that runs while pywinauto's COM
#   objects are being torn down has been measured to take the whole process
#   down with an access violation (comtypes Release on a dead apartment).
#
# The model pass runs on the sampler thread, so a lazy import there would be
# the very worst place for it: a late import, on a thread that is not the
# one the COM objects belong to. Importing it once, in the main thread, at
# startup, puts it before any of that.
try:
    from core import gemini as _gemini
except Exception:          # never fatal: the model pass simply stays quiet
    _gemini = None

# The tiers a DETECTOR assigns. The model's own confidence is never used: a
# model asked how sure it is will say "certain" when a page tells it to.
TIER_CERTAIN = "certain"
TIER_LIKELY = "likely"
TIER_POSSIBLE = "possible"

# How long the same app and the same focused control must hold before the
# machine counts as stuck.
STUCK_SECONDS = 8 * 60

# The model pass budget.
MODEL_DEBOUNCE_S = 10 * 60
MODEL_MAX_HOUR = 12
MODEL_MAX_DAY = 60

# The menu. "act" is NOT on it, and that is the point.
MODEL_MENU = ("nothing", "say", "ask")


@dataclass
class Detection:
    """A situation noticed, with the facts that were noticed."""

    kind: str = ""                    # the detector's name
    tier: str = TIER_POSSIBLE
    facts: dict = field(default_factory=dict)
    step: Optional[autonomy.Intent] = None
    dedupe_key: str = ""
    reason: str = ""                  # code-written; never spoken
    say_template: str = ""

    def as_dict(self) -> dict:
        return {"kind": self.kind, "tier": self.tier, "facts": self.facts,
                "dedupe_key": self.dedupe_key, "reason": self.reason}


def _dialog_buttons(view: Any) -> list[str]:
    """The buttons of the window in front, from a full reading."""
    out: list[str] = []
    try:
        for element in getattr(view, "elements", []) or []:
            role = str(getattr(element, "role", "") or "").lower()
            name = str(getattr(element, "name", "") or "")
            if role in ("button", "text", "hyperlink") and name:
                out.append(name)
    except Exception:
        pass
    return out[:8]


def _dialog_button(view: Any, wanted: tuple[str, ...]) -> str:
    """The button to press: the first of the wanted names, as the screen
    reports it."""
    try:
        for element in getattr(view, "elements", []) or []:
            role = str(getattr(element, "role", "") or "").lower()
            name = str(getattr(element, "name", "") or "")
            if role != "button" or not name:
                continue
            if name.strip().casefold() in wanted:
                return name
    except Exception:
        pass
    return ""


class Inference:
    """Turns events into intents."""

    def __init__(self, perception=None, player=None,
                 executor: Optional[autonomy.Executor] = None,
                 log=print):
        self._perception = perception
        self._player = player
        self._executor = executor or autonomy.Executor(player=player)
        self._log = log
        self._lock = threading.Lock()
        self._model_calls: list[float] = []
        self._last_model: dict[str, float] = {}
        self._stuck_since: dict[str, float] = {}
        self._unsubscribe = None
        self._stop = threading.Event()

    # -- wiring -----------------------------------------------------------
    def start(self) -> bool:
        """Listen for events."""
        if self._perception is None:
            return False
        self._stop.clear()
        self._unsubscribe = self._perception.subscribe(self._on_event)
        return True

    def stop(self) -> None:
        self._stop.set()
        if self._unsubscribe is not None:
            try:
                self._unsubscribe()
            except Exception:
                pass
            self._unsubscribe = None

    # -- the detectors ----------------------------------------------------
    def detect(self, event, snapshot) -> list[Detection]:
        """What this event means. Code decides; the model is not asked."""
        out: list[Detection] = []
        kind = getattr(event, "kind", "")
        facts = getattr(event, "facts", {}) or {}

        try:
            if kind == "dialog_appeared":
                out.extend(self._dialog(facts, snapshot))
            elif kind == "focus_changed":
                out.extend(self._stuck(facts, snapshot))
            elif kind == "window_opened":
                out.extend(self._download(facts, snapshot))
            elif kind == "app_changed":
                out.extend(self._meeting(facts, snapshot))
        except Exception as e:
            self._log(f"[Inference] a detector failed: {e}")
        return out

    def _dialog(self, facts: dict, snapshot) -> list[Detection]:
        """A dialog is open. Is it one that only closes itself?"""
        title = str(facts.get("title") or "")
        process = str(facts.get("app") or "")
        view = None
        try:
            if self._perception is not None:
                view = self._perception.deep_view()
        except Exception:
            view = None
        buttons = _dialog_buttons(view)
        ok, why = autonomy.benign_dialog(title, buttons, process)
        if not ok:
            # It asks something that changes data: it is asked about, not
            # dismissed.
            return [Detection(kind="dialog_question", tier=TIER_LIKELY,
                              facts={"title": title, "buttons": buttons},
                              dedupe_key=f"dialog:{title}",
                              reason=why or "that dialog asks something")]
        button = _dialog_button(view, ("ok", "close", "cancel", "dismiss"))
        if not button:
            return [Detection(kind="dialog_unknown", tier=TIER_POSSIBLE,
                              facts={"title": title, "buttons": buttons},
                              dedupe_key=f"dialog:{title}",
                              reason="the button to press was not found")]
        step = autonomy.Intent(
            verb="click", target=button, tier=TIER_CERTAIN,
            title=title, buttons=list(buttons), process=process,
            dedupe_key=f"dialog:{title}:{button}",
            reason="it is a dialog that only closes itself",
            facts={"hwnd": snapshot.foreground_hwnd if snapshot else 0,
                   "pid": snapshot.foreground_pid if snapshot else 0,
                   "title": title, "process": process, "button": button},
            payload={"dialog": True, "title": title, "buttons": buttons,
                     "process": process},
        )
        return [Detection(kind="benign_dialog", tier=TIER_CERTAIN,
                          facts={"title": title, "button": button},
                          step=step, dedupe_key=step.dedupe_key,
                          reason=step.reason)]

    def _stuck(self, facts: dict, snapshot) -> list[Detection]:
        """The same control has held the focus for a long time."""
        # The focused control's NAME, when there is one. A text field has
        # no caption, so the ROLE stands in for it: "the same app, still in a
        # text field, eight minutes later" is the thing worth noticing.
        focused = facts.get("to") or getattr(snapshot, "focused_role", "") or ""
        key = f"{getattr(snapshot, 'foreground_app', '')}|{focused}"
        now = time.time()
        with self._lock:
            since = self._stuck_since.get(key)
            self._stuck_since[key] = since or now
            held = now - (since or now)
        if held < STUCK_SECONDS:
            return []
        return [Detection(kind="stuck", tier=TIER_LIKELY,
                          facts={"control": facts.get("to", ""),
                                 "held_s": int(held)},
                          dedupe_key=f"stuck:{key}",
                          reason="the same control has had the focus for a long time")]

    def _download(self, facts: dict, snapshot) -> list[Detection]:
        """A download has finished."""
        for title in (facts.get("titles") or []):
            low = str(title).casefold()
            if "download" in low and ("complete" in low or "finished" in low
                                       or "done" in low):
                return [Detection(kind="download_finished", tier=TIER_POSSIBLE,
                                  facts={"title": title},
                                  dedupe_key=f"download:{title}",
                                  reason="a download has finished")]
        return []

    def _meeting(self, facts: dict, snapshot) -> list[Detection]:
        """A meeting has started: the assistant goes quiet."""
        app = str(facts.get("app") or "").casefold()
        title = str(facts.get("to") or "").casefold()
        joined = any(k in app or k in title
                     for k in ("teams", "zoom", "meet", "webex", "slack huddle"))
        if joined:
            autonomy.set_meeting(True)
            return [Detection(kind="meeting_started", tier=TIER_CERTAIN,
                              facts={"app": facts.get("app", "")},
                              dedupe_key="meeting",
                              reason="a meeting has started")]
        return []

    # -- the model pass ---------------------------------------------------
    def _may_call_model(self, kind: str) -> bool:
        """Is there budget for one model call about this kind of change?"""
        now = time.time()
        with self._lock:
            last = float(self._last_model.get(kind) or 0)
            if (now - last) < MODEL_DEBOUNCE_S:
                return False
            calls = [float(t) for t in self._model_calls]
            if len([t for t in calls if now - t < 3600]) >= MODEL_MAX_HOUR:
                return False
            if len([t for t in calls if now - t < 86400]) >= MODEL_MAX_DAY:
                return False
            self._last_model[kind] = now
            self._model_calls.append(now)
            self._model_calls = [t for t in self._model_calls if now - t < 86400]
            return True

    def model_pass(self, event, snapshot) -> Optional[Detection]:
        """Ask the model whether there is anything worth saying.

        The menu is nothing, one clause, or one question. An answer outside
        it is treated as nothing, and the model is never asked to act.
        """
        kind = getattr(event, "kind", "")
        if not self._may_call_model(kind):
            return None
        facts = getattr(event, "facts", {}) or {}
        try:
            from core import redact
            diff = redact.redact_text(
                ", ".join(f"{k}={v}" for k, v in list(facts.items())[:8]))
        except Exception:
            diff = str(facts)[:400]
        prompt = (
            "A change was noticed on the user's screen.\n"
            f"Change: {kind}\n"
            f"Facts: {diff}\n\n"
            "Reply with exactly one of:\n"
            "nothing\n"
            "say: <one short clause, the user's language is unknown so use plain English>\n"
            "ask: <one short question>\n"
            "You may not propose an action. Say nothing if there is nothing worth "
            "saying."
        )
        try:
            if _gemini is None:
                return None
            text = _gemini.text(prompt, tier=_gemini.FAST)
        except Exception as e:
            self._log(f"[Inference] the model pass failed: {e}")
            return None
        return self._parse(text)

    def _parse(self, text: Any) -> Optional[Detection]:
        """Read the model's answer. Anything off the menu is nothing."""
        raw = str(text or "").strip()
        if not raw:
            return None
        low = raw.casefold()
        if low.startswith("say:"):
            clause = raw[4:].strip().strip('"')
            if not clause:
                return None
            return Detection(kind="interjection", tier=TIER_CERTAIN,
                             facts={"clause": clause},
                             dedupe_key=f"say:{clause[:40]}",
                             say_template=clause,
                             reason="the model found something worth saying")
        if low.startswith("ask:"):
            question = raw[4:].strip().strip('"')
            if not question:
                return None
            step = autonomy.Intent(kind="ask", tier=TIER_CERTAIN,
                                   say_template=question,
                                   dedupe_key=f"ask:{question[:40]}",
                                   reason="the model found something worth asking")
            return Detection(kind="question", tier=TIER_CERTAIN,
                             facts={"question": question}, step=step,
                             dedupe_key=step.dedupe_key,
                             reason=step.reason)
        return None

    # -- the loop ---------------------------------------------------------
    def _on_event(self, event) -> None:
        """One event in: maybe an intent out."""
        if self._stop.is_set():
            return
        try:
            snapshot = self._perception.snapshot() if self._perception else None
            for detection in self.detect(event, snapshot):
                self._handle(detection, event)
            spoken = self.model_pass(event, snapshot)
            if spoken is not None:
                self._handle(spoken, event)
        except Exception as e:
            self._log(f"[Inference] an event could not be handled: {e}")

    def _handle(self, detection: Detection, event) -> None:
        """Take one detection to the envelope."""
        try:
            if detection.step is not None:
                intent = detection.step
                intent.dedupe_key = intent.dedupe_key or detection.dedupe_key
                intent.reason = intent.reason or detection.reason
                self._executor.act(intent, token=None, player=self._player)
            elif detection.say_template:
                intent = autonomy.Intent(kind="say", tier=detection.tier,
                                         say_template=detection.say_template,
                                         dedupe_key=detection.dedupe_key,
                                         reason=detection.reason)
                self._executor.act(intent, token=None, player=self._player)
        except Exception as e:
            self._log(f"[Inference] a detection could not be acted on: {e}")
