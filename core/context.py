"""
core/context.py — what is going on right now, and what "the project" means.

THE PROBLEM
    "Open my physics project and continue where we left off." Two words of
    that sentence are unanswerable from the conversation alone: WHICH project,
    and WHERE we left off. A model with a transcript but no state guesses, and
    the guess is invisible — it opens the wrong folder and says it opened the
    right one.

    So the answer has to come from somewhere that is not the transcript. It
    comes from what the machine can actually observe: which window is in
    front, which windows are open, which files were touched recently, and what
    the memory store says the user is working on.

WHAT THIS IS NOT
    It is not a world model in the grand sense — no scene graph, no object
    permanence, no inference about the world. It is the small, factual,
    checkable state that lets a referent be resolved: the foreground app, the
    open windows, the recent files, the working folder, and the known
    projects.

HOW IT IS USED
    Two ways, and they are different:

      * As SITUATION LINES, through core/situation.py, so the model sees
        "the window in front is Explorer showing C:\\Users\\...\\physics"
        at the end of every request. That is how "continue where we left off"
        becomes answerable.

      * As a RESOLVER, when a request names a thing by description rather
        than by path: "the physics project", "that folder". The resolver
        returns the candidates it found and, when exactly one is plausible,
    the answer.

WHY A RECENCY FILE
    The memory store (memory/long_term.json) holds what the user TOLD the
    assistant: preferences, relationships, projects. It is written on purpose,
    by the assistant, when the user says something worth remembering. It is
    not a log of what the user opened.

    The recency file is the other thing: a small, bounded, machine-written
    record of files and folders the assistant has actually seen the user
    touch. It is written automatically and never claims to know anything the
    user did not do in front of it. It holds paths and timestamps, nothing
    else — no file contents, no window text.

WHERE IT LIVES
    memory/context.json, beside the rest of the machine's own state, and
    git-ignored like it.

NEVER RAISES
    A context lookup that throws would take down the request that asked it.
    Every function returns a plain answer, and an empty one when the answer
    is not known.
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Optional

_BASE = Path(__file__).resolve().parent.parent
CONTEXT_PATH = _BASE / "memory" / "context.json"

# How many recent files are kept. Twelve is roughly a working session: enough
# to know which project was open, short enough that the file stays small.
MAX_RECENT = 12

# How long a recent entry stays interesting. Two weeks. Past that it is
# noise, and a stale "recent" is worse than none — it would win a resolution
# that a live observation should have won.
RECENT_TTL_S = 14 * 24 * 3600

_lock = threading.Lock()
_state: dict[str, Any] = {}


# ---------------------------------------------------------------------------
# The store
# ---------------------------------------------------------------------------
def _empty() -> dict:
    return {"recent": []}


def _load() -> dict:
    global _state
    with _lock:
        if _state:
            return _state
        data = _empty()
        try:
            if CONTEXT_PATH.exists():
                raw = json.loads(CONTEXT_PATH.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    recent = raw.get("recent")
                    if isinstance(recent, list):
                        data["recent"] = [r for r in recent if isinstance(r, dict)]
        except Exception as e:
            print(f"[Context] could not be read: {e}")
        _state = data
        return _state


def _save(state: dict) -> None:
    with _lock:
        _state = state
        try:
            CONTEXT_PATH.parent.mkdir(parents=True, exist_ok=True)
            CONTEXT_PATH.write_text(json.dumps(state, indent=2, ensure_ascii=False),
                                    encoding="utf-8")
        except Exception as e:
            print(f"[Context] could not be written: {e}")


def recent_files(limit: int = MAX_RECENT) -> list[dict]:
    """The files and folders touched recently, newest first."""
    state = _load()
    now = time.time()
    rows = [r for r in state.get("recent", [])
            if isinstance(r, dict) and (now - float(r.get("at") or 0)) < RECENT_TTL_S]
    rows.sort(key=lambda r: float(r.get("at") or 0), reverse=True)
    return rows[:max(1, int(limit or MAX_RECENT))]


def note_touched(path: str, kind: str = "file") -> None:
    """Record that the user (or an action on their behalf) touched this path.

    Called with the path only. Nothing about the CONTENT of the file is kept —
    that would make this file a copy of the user's documents, and the whole
    point of it is to remember WHERE things are.
    """
    try:
        text = str(path or "").strip()
        if not text:
            return
        p = Path(text)
        if not p.is_absolute():
            return
    except Exception:
        return

    now = time.time()
    state = _load()
    rows = [r for r in state.get("recent", [])
            if isinstance(r, dict) and str(r.get("path") or "") != text]
    rows.insert(0, {"path": text, "kind": kind, "at": now})
    state["recent"] = rows[:MAX_RECENT]
    _save(state)


def forget(path: str) -> None:
    """Drop one path from the recency list."""
    text = str(path or "").strip()
    state = _load()
    state["recent"] = [r for r in state.get("recent", [])
                       if isinstance(r, dict) and str(r.get("path") or "") != text]
    _save(state)


# ---------------------------------------------------------------------------
# What is on screen right now
# ---------------------------------------------------------------------------
def foreground() -> dict:
    """The foreground app and window title, as the machine reports them."""
    out: dict[str, Any] = {"app": "", "title": "", "pid": 0}
    try:
        from core import screenview
        from core import redact
        pid = screenview.foreground_pid()
        out["pid"] = int(pid or 0)
        view = screenview.look(budget_s=0.6, allow_ocr=False)
        out["app"] = view.app or ""
        # A window title is screen text, and it travels to the model in every
        # situation line: a one-time code shown in a title is blanked here.
        out["title"] = redact.redact_title(view.title or "")
    except Exception:
        pass
    return out


def open_windows() -> list[tuple[str, str]]:
    """Every visible top-level window, as (process, title)."""
    try:
        from core import screenview
        return list(screenview.all_windows())
    except Exception:
        return []


# ---------------------------------------------------------------------------
# The resolver
# ---------------------------------------------------------------------------
# A score at or above this is an EXACT answer: the thing the user
# named, spelled the same way. It beats every partial match outright.
_EXACT_SCORE = 90

# How far apart two PARTIAL answers must be before the better one is taken
# as the answer. Below this they are a question for the user.
_CLEAR_MARGIN = 25


def _fold(text: str) -> str:
    try:
        from core.appidentity import fold
        return fold(str(text or ""))
    except Exception:
        return str(text or "").casefold()


def _score(query: str, haystack: str) -> int:
    """How well a candidate name answers a described thing.

    Deliberately crude and explainable, in the same spirit as
    screenview.View.find: an exact match beats a prefix, a prefix beats a
    substring, and a substring beats nothing.
    """
    q = _fold(query)
    h = _fold(haystack)
    if not q or not h:
        return 0
    if h == q:
        return 100
    if h.startswith(q):
        return 80
    # A path whose LAST part matches is a strong answer: "physics" against
    # "C:\\Users\\keshav\\physics" is the user naming a project by its
    # folder name, which is how people refer to projects.
    tail = h.replace("/", "\\").split("\\")[-1]
    if tail and tail == q:
        return 90
    if tail and tail.startswith(q):
        return 70
    if q in h:
        return 50
    return 0


def resolve(text: str, kind: str = "") -> dict:
    """Find what a described thing probably is.

    Returns a dict:
        {"found": bool, "candidates": [{"path", "kind", "score"}], "best": str}

    "found" is True only when ONE candidate scores clearly above the rest. Two
    plausible answers are not an answer — the caller asks the user instead,
    which is the whole point of having a resolver that is allowed to say no.
    """
    rows = recent_files()
    if kind:
        rows = [r for r in rows if not r.get("kind") or r.get("kind") == kind]
    scored = []
    for row in rows:
        path = str(row.get("path") or "")
        score = _score(text, Path(path).name)
        if not score:
            score = _score(text, path) // 2      # a match deeper in the path is weaker
        if score:
            scored.append({"path": path, "kind": row.get("kind") or "file", "score": score})
    scored.sort(key=lambda r: r["score"], reverse=True)
    best = scored[0] if scored else None
    if not best:
        return {"found": False, "candidates": scored[:5], "best": ""}

    # WHAT COUNTS AS CLEAR
    #
    # An EXACT answer — the thing the user named, spelled the same way — is
    # clear against anything else, however close the other one scores. A
    # folder called "physics" is the answer to "physics", even when a
    # folder called "physics-report" is also in the recent list.
    #
    # Two PARTIAL answers are not clear against each other, whatever their
    # scores: "notes" matching "physics-notes" and "chemistry-notes" is a
    # question, not a decision.
    if len(scored) == 1:
        clear = True
    elif best["score"] >= _EXACT_SCORE and scored[1]["score"] < _EXACT_SCORE:
        clear = True
    else:
        clear = best["score"] > scored[1]["score"] + _CLEAR_MARGIN
    return {"found": clear, "candidates": scored[:5], "best": best["path"] if best else ""}


# ---------------------------------------------------------------------------
# The situation lines
# ---------------------------------------------------------------------------
def facts() -> list[str]:
    """What the model should know about the machine right now.

    Each line is a FACT about something observable, and none of them is
    written in a way that could be mistaken for an instruction.
    """
    out: list[str] = []

    fg = foreground()
    if fg.get("app") or fg.get("title"):
        who = fg.get("app") or "an application"
        if fg.get("title"):
            try:
                from core import redact
                title = redact.redact_title(str(fg.get("title") or ""))
            except Exception:
                title = str(fg.get("title") or "")
            out.append(f"The window in front is {who}, titled {title!r}.")
        else:
            out.append(f"The window in front is {who}.")

    windows = open_windows()
    if windows:
        names = []
        for process, title in windows[:6]:
            try:
                from core import redact
                label = redact.redact_title(title or process or "").strip()
            except Exception:
                label = (title or process or "").strip()
            if label and label not in names:
                names.append(label)
        if names:
            out.append("Open windows: " + "; ".join(names[:6]) + ".")

    recent = recent_files(4)
    if recent:
        items = [str(r.get("path") or "") for r in recent if r.get("path")]
        if items:
            out.append("Recently in use: " + "; ".join(items[:4]) + ".")

    work = working_set()
    if work.get("last"):
        out.append(f"You were last working on: {work['last']}.")
    if work.get("goals"):
        out.append("On your list: " + "; ".join(work["goals"][:3]) + ".")

    return out


def register(name: str = "context") -> None:
    """Register these lines with core/situation.py.

    Called once at startup. Idempotent: registering the same name twice
    replaces the old source rather than adding a second copy.

    core/situation.py's contract is a callable returning ONE string, so the
    facts are joined here rather than in there. Several sentences in one
    string is what that module was built to carry.
    """
    try:
        from core import situation
        situation.register(name, lambda: " ".join(facts()))
    except Exception as e:
        print(f"[Context] could not register the situation source: {e}")


def unregister(name: str = "context") -> None:
    try:
        from core import situation
        situation.unregister(name)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# The working set — what we were doing together
# ---------------------------------------------------------------------------
# The recency store answers "which file did we touch". This answers the
# question that comes next: "where were we?".
#
# It is deliberately small: a handful of goals, a handful of open threads,
# and the last thing that was worked on. A working set that grows without
# bound stops being a memory and becomes a log.

_MAX_GOALS = 6
_MAX_THREADS = 8


def _working() -> dict:
    state = _load()
    rows = state.get("working")
    return dict(rows) if isinstance(rows, dict) else {}


def _save_working(rows: dict) -> None:
    state = _load()
    state["working"] = rows
    _save(state)


def working_set() -> dict:
    """The goals, the open threads, and the last thing worked on."""
    rows = _working()
    return {
        "goals": list(rows.get("goals") or [])[:_MAX_GOALS],
        "threads": list(rows.get("threads") or [])[:_MAX_THREADS],
        "last": str(rows.get("last") or ""),
        "at": float(rows.get("at") or 0),
    }


def note_goal(text: str) -> None:
    """Remember what we are trying to do."""
    text = str(text or "").strip()
    if not text:
        return
    rows = _working()
    goals = [g for g in (rows.get("goals") or []) if g != text]
    goals.insert(0, text)
    rows["goals"] = goals[:_MAX_GOALS]
    _save_working(rows)


def note_thread(text: str) -> None:
    """Remember an open thread — something started and not finished."""
    text = str(text or "").strip()
    if not text:
        return
    rows = _working()
    threads = [t for t in (rows.get("threads") or []) if t != text]
    threads.insert(0, text)
    rows["threads"] = threads[:_MAX_THREADS]
    _save_working(rows)


def remember_work(text: str) -> None:
    """Remember what was just worked on."""
    text = str(text or "").strip()
    if not text:
        return
    rows = _working()
    rows["last"] = text
    rows["at"] = time.time()
    _save_working(rows)


# ---------------------------------------------------------------------------
# The working folder
# ---------------------------------------------------------------------------
def working_folder(current_file: str = "") -> str:
    """The folder the user is working in, if there is one.

    The upload box on the HUD is the closest thing to a stated working
    directory this project has: a folder put there means "the work goes
    here", and main.py already honours it for the coding agent.
    """
    try:
        p = Path(str(current_file or ""))
        if p.is_dir():
            return str(p)
        if p.is_file() and p.parent:
            return str(p.parent)
    except Exception:
        pass
    return ""
