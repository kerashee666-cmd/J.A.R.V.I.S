"""Build and run an interactive visualization on JARVIS's display.

Most requests are written for that request and run in an isolated browser.
The inline-four car engine is a prepared exception: it opens deterministically
so its detailed assembly and cylinder-cycle demonstration do not depend on a
model-generated build.

The same tool changes a visualization that is already running. That is the
part that matters. "Rotate the engine", "isolate the compressor", "make the
turbine transparent", "add labels", "pull it apart", "cut it open" and
"compare both configurations" are sent to the running scene as commands, so
the scene keeps its state and the user's own adjustments survive. Only a
request that asks for something the scene genuinely cannot do - a new part, a
new physical model - makes the code be written again, and even then the
sliders, the camera and the isolation are put back afterwards.

The work is slow - a model writes the code - so it happens on a worker
thread and this function returns at once.
"""
from __future__ import annotations

import math
import re
import threading
import time


# Words that mean the same thing to a person and to the command table.
def _intent(request: str, scene: list) -> tuple:
    """The command a change request is asking for, or (None, None).

    Getting this right is what keeps a running visualization alive. A
    request that a command can carry never causes the code to be written
    again, so the scene, the camera and the user's adjustments all stay
    exactly where they were.
    """
    text = " " + str(request or "").lower() + " "

    def has(*words: str) -> bool:
        return any(word in text for word in words)

    if has("rotate", "turn it", "spin it", "twirl", "turn the"):
        return ("rotate", {"axis": "y", "delta": 90})
    if has("orbit", "move the camera around", "look around it"):
        return ("orbit", {"yaw": 35, "pitch": 0})
    if has("zoom in"):
        return ("zoom", {"delta": 40})
    if has("zoom out"):
        return ("zoom", {"delta": -40})
    if has("reset the camera", "reset the view", "recentre", "recenter",
           "back to the start", "default view"):
        return ("resetCamera", {})
    if has("show all", "show everything", "bring them back", "unhide",
           "show the whole"):
        return ("showAll", {})
    if has("transparent", "see through", "see-through", "ghost it",
           "x-ray", "xray", "faded", "make it see"):
        ident = _match_id(request, scene)
        if ident:
            return ("setOpacity", {"id": ident, "value": 0.25})
    if has("opaque", "solid again", "not transparent"):
        ident = _match_id(request, scene)
        if ident:
            return ("setOpacity", {"id": ident, "value": 1.0})
    if has("hide the label", "no labels", "remove the labels",
           "labels off"):
        return ("setLabels", {"visible": False})
    if has("label", "annotate", "name the parts", "caption"):
        return ("setLabels", {"visible": True})
    if has("airflow", "the flow", "vector field", "the wind",
           "the stream", "show the field"):
        return ("toggleField", {"name": "airflow", "on": True})
    if has("hide the field", "no field", "field off"):
        return ("toggleField", {"name": "airflow", "on": False})
    if has("pause", "freeze the sim", "stop the sim", "hold it"):
        return ("pause", {})
    if has("resume", "keep running", "start the sim", "run it again"):
        return ("play", {})
    if has("step", "advance one", "single step"):
        return ("step", {"dt": 0.05})
    if has("isolate", "only show", "show only", "just the", "hide the rest",
           "look at just"):
        ident = _match_id(request, scene)
        if ident:
            return ("isolate", {"id": ident})
    if has("highlight", "point out"):
        ident = _match_id(request, scene)
        if ident:
            return ("highlight", {"id": ident, "on": True})
    if has("explode", "pull it apart", "pull apart", "take it apart",
           "disassemble", "spread it apart", "exploded view", "expand it",
           "expand the engine", "expand the model"):
        return ("explode", {"factor": 0.85})
    if has("put it back together", "assemble it", "close it up",
           "unexplode", "assembled view"):
        return ("explode", {"factor": 0.0})
    if has("cut it open", "cutaway", "cut away", "cross section",
           "cross-section", "section view", "slice it", "cut through",
           "see inside"):
        return ("section", {"on": True, "axis": "z", "position": 0.0})
    if has("close the cut", "remove the cut", "no cut", "uncut",
           "no section"):
        return ("section", {"on": False})
    if has("lowest quality", "make it lighter", "make it faster",
           "run it smoother", "drop the quality", "less detail"):
        return ("quality", {"preset": "low"})
    if has("best quality", "highest quality", "maximum quality",
           "as sharp as possible", "raise the quality"):
        return ("quality", {"preset": "high"})
    if has("select the", "select ", "pick out the"):
        ident = _match_id(request, scene)
        if ident:
            return ("select", {"id": ident})
    if has("focus on", "zoom to the", "centre on the", "center on the"):
        ident = _match_id(request, scene)
        if ident:
            return ("focus", {"id": ident})
    if has("hide the", "conceal the"):
        ident = _match_id(request, scene)
        if ident:
            return ("setVisible", {"id": ident, "visible": False})
    if has("show the", "reveal the", "unhide the"):
        ident = _match_id(request, scene)
        if ident:
            return ("setVisible", {"id": ident, "visible": True})
    if has("compare", "side by side", "next to the other"):
        ident = _match_id(request, scene)
        if ident:
            return ("compare", {"id": ident})
    if has("reset", "start over", "put everything back"):
        return ("reset", {})
    return (None, None)


def _match_id(request: str, scene: list) -> str:
    """Which object in the scene is the request talking about."""
    text = str(request or "").lower()
    best, best_score = "", 0
    for item in scene or []:
        if not isinstance(item, dict):
            continue
        ident = str(item.get("id") or "")
        name = str(item.get("name") or "")
        words = set(re.findall(r"[a-z0-9]+", (name + " " + ident).lower()))
        score = sum(1 for word in words if len(word) > 2 and word in text)
        if score > best_score:
            best, best_score = ident, score
    return best


def _words(text: str) -> set:
    """The words in a phrase that are long enough to mean something."""
    return {word for word in re.findall(r"[a-z0-9]+", str(text or "").lower())
            if len(word) > 2}


def _match_project(request: str, projects: list):
    """The saved visualization the request is talking about, or None.

    An exact id wins. After that the title is looked for in the request,
    and then the words are compared with what each project was asked to
    be. With no request at all, the newest project is the one meant.
    """
    projects = [project for project in projects or [] if project is not None]
    if not projects:
        return None
    asked = str(request or "").strip().lower()
    if not asked:
        return projects[0]
    for project in projects:
        if project.id == asked:
            return project
    wanted = _words(request)
    best, best_score = None, 0
    for project in projects:
        title = str(project.title or "").lower()
        score = len(wanted & _words(project.title + " " + project.request))
        if title and title in asked:
            score += 5
        if score > best_score:
            best, best_score = project, score
    return best


def _runtime():
    """The runtime, made on first use if the app has not made one."""
    from core.visualization import (
        VisualizationRuntime, active_runtime, set_active_runtime,
    )

    runtime = active_runtime()
    if runtime is None:
        runtime = VisualizationRuntime()
        set_active_runtime(runtime)
    return runtime


def _wait_for_scene(runtime, timeout: float = 25.0) -> bool:
    """Wait for the page to publish scene state before sending commands."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if (runtime.state.scene and runtime.state.status == "running"
                and runtime.state.renderer):
            return True
        if not runtime.is_running() or runtime.state.status == "error":
            return False
        time.sleep(0.1)
    return bool(runtime.state.scene and runtime.state.status == "running"
                and runtime.state.renderer)


def _report(player, speak, text: str) -> None:
    """Say it if there is a speech channel, log it either way."""
    if speak:
        try:
            speak(text)
            return
        except Exception:
            pass
    if player:
        try:
            player.write_log("JARVIS: " + text)
        except Exception:
            pass


def _build(request: str, player, speak) -> None:
    from core.visualization import choose_engine
    from core.visualization.pipeline import build

    runtime = _runtime()
    spec = choose_engine(request)
    _report(player, speak, "Building that now, sir.")
    try:
        # The pipeline writes the code, runs it, looks at the result and
        # asks for one repair if what came back is not good enough.
        result = build(request, spec, store=runtime.store, runtime=runtime)
    except Exception as exc:
        _report(player, speak, "I could not put that together: " + str(exc))
        return
    if runtime.state.status == "error" and not runtime.is_running():
        detail = runtime.state.last_error or "the browser would not start"
        _report(player, speak, "It is written, sir, but it would not run: " + str(detail))
        return
    if player:
        try:
            player.show_visualization(result.project.title, result.project.id)
        except Exception:
            pass
    problems = result.diagnosis.problems if result.diagnosis else []
    if problems:
        _report(player, speak, "It is up: " + result.project.title
                + ", though it still has " + problems[0] + ".")
    else:
        _report(player, speak, "It is up: " + result.project.title + ".")


def _open(request: str, player, speak) -> None:
    """Run a visualization that is already saved, without writing it again.

    This is what makes a project reusable: the files on disk are the
    visualization, so reopening one costs a browser start, not a model
    call.
    """
    runtime = _runtime()
    try:
        projects = runtime.store.list()
    except Exception as exc:
        _report(player, speak, "I could not read the saved ones: " + str(exc))
        return
    if not projects:
        _report(player, speak, "I have not saved a visualization yet, sir.")
        return
    project = _match_project(request, projects)
    if project is None:
        _report(player, speak, "Nothing saved matches that, sir.")
        return
    if not runtime.start(project):
        detail = runtime.state.last_error or "the browser would not start"
        _report(player, speak, "I have it, sir, but it would not run: " + str(detail))
        return
    if not _wait_for_scene(runtime):
        detail = runtime.state.last_error or "the page did not become ready"
        _report(player, speak, "I have it, but it did not finish loading: " + detail)
        return
    if player:
        try:
            player.show_visualization(project.title, project.id)
        except Exception:
            pass
    _report(player, speak, "It is up again: " + project.title + ".")


def _projects(player, speak) -> None:
    """Read out what can be reopened."""
    runtime = _runtime()
    try:
        projects = runtime.store.list()
    except Exception as exc:
        _report(player, speak, "I could not read the saved ones: " + str(exc))
        return
    if not projects:
        _report(player, speak, "I have not saved a visualization yet, sir.")
        return
    titles = [str(project.title or project.id) for project in projects[:8]]
    more = "" if len(projects) <= 8 else " and {0} more".format(len(projects) - 8)
    _report(player, speak, "Saved: " + "; ".join(titles) + more + ".")


def _delete(request: str, player, speak) -> None:
    """Remove a saved visualization, and stop it first if it is running."""
    runtime = _runtime()
    try:
        projects = runtime.store.list()
    except Exception as exc:
        _report(player, speak, "I could not read the saved ones: " + str(exc))
        return
    project = _match_project(request, projects)
    if project is None:
        _report(player, speak, "Nothing saved matches that, sir.")
        return
    if runtime.state.project_id == project.id:
        runtime.stop()
    try:
        runtime.store.delete(project.id)
    except Exception as exc:
        _report(player, speak, "I could not remove it: " + str(exc))
        return
    _report(player, speak, "Removed " + project.title + ".")


def _change(request: str, player, speak) -> None:
    """Change what is running, without throwing the scene away."""
    from core.visualization import choose_engine
    from core.visualization.pipeline import build

    runtime = _runtime()
    if not runtime.is_running():
        _build(request, player, speak)
        return

    if not _wait_for_scene(runtime):
        _report(player, speak, "The visualization is still starting, sir.")
        return

    state = runtime.state
    cylinder = _requested_cylinder(request)
    if cylinder:
        ident = "cylinder-" + str(cylinder)
        cycle_offsets = (math.pi * 2, math.pi * 3, math.pi, 0)
        runtime.command("setParams", {"values": {"idle": 30, "throttle": 0}})
        runtime.command(
            "setParam",
            {"name": "demoCycleAngle",
             "value": 2 * math.pi - cycle_offsets[cylinder - 1] - 0.2},
        )
        runtime.command("showAll", {})
        runtime.command("explode", {"factor": 0})
        runtime.command("isolate", {"id": ident})
        runtime.command("focus", {"id": ident})
        runtime.command("zoom", {"delta": 80})
        _report(player, speak,
                "Here is cylinder " + str(cylinder) + " in slow motion. "
                "Watch the piston compress the fuel-air charge, the spark "
                "ignite combustion, and exhaust gases leave the cylinder.")
        return

    name, args = _intent(request, list(state.scene or []))
    if name:
        runtime.command(name, args)
        if name == "explode":
            _report(player, speak, "Here is the engine in exploded view, sir.")
            return
        _report(player, speak, "Done, sir.")
        return

    # The request needs something the scene does not have. The code is
    # written again, and the sliders, the camera and the isolation are put
    # back when the new page is up.
    try:
        current = runtime.store.load(state.project_id)
    except Exception:
        current = None
    if current is None:
        _build(request, player, speak)
        return
    _report(player, speak, "Reworking it, sir.")
    try:
        result = build(
            request,
            choose_engine(request),
            store=runtime.store,
            runtime=runtime,
            project_id=current.id,
            previous=current.files,
            preserve=True,
        )
    except Exception as exc:
        _report(player, speak, "I could not rework it: " + str(exc))
        return
    _report(player, speak, "Reworked: " + result.project.title + ".")


def _requested_cylinder(request: str) -> int | None:
    """Recognize a spoken request for a numbered cylinder in the engine demo."""
    text = str(request or "").lower()
    numbers = {
        "1": 1, "1st": 1, "first": 1,
        "2": 2, "2nd": 2, "second": 2,
        "3": 3, "3rd": 3, "third": 3,
        "4": 4, "4th": 4, "fourth": 4,
    }
    match = re.search(
        r"\b(?:cylinder\s+(?:number\s+)?)"
        r"(1st|first|1|2nd|second|2|3rd|third|3|4th|fourth|4)\b"
        r"|\b(1st|first|1|2nd|second|2|3rd|third|3|4th|fourth|4)"
        r"\s+cylinder\b",
        text,
    )
    if not match:
        return None
    word = match.group(1) or match.group(2)
    return numbers.get(word)


def _is_inline_four_request(request: str) -> bool:
    """Whether an engine visualization request should use the prepared demo."""
    words = set(re.findall(r"[a-z0-9]+", str(request or "").lower()))
    if not ({"engine", "engines"} & words or "inline-four" in str(request).lower()):
        return False
    return not words.intersection({"jet", "rocket", "turbine", "steam"})


def _open_inline_four(player, speak) -> None:
    """Open the deterministic, bundled car-engine scene without generation."""
    from core.visualization.builtin import inline_four_project

    runtime = _runtime()
    project = inline_four_project(runtime.store)
    if not runtime.is_running() or runtime.state.project_id != project.id:
        if not runtime.start(project):
            detail = runtime.state.last_error or "the browser would not start"
            _report(player, speak,
                    "The engine is ready, but it would not run: " + detail)
            return
    if not _wait_for_scene(runtime):
        detail = runtime.state.last_error or "the engine scene did not become ready"
        _report(player, speak, "The engine could not finish loading: " + detail)
        return
    if player:
        player.show_visualization(project.title, project.id)
    _report(player, speak, "The inline-four engine is running, sir.")


def visualize(parameters: dict, player=None, speak=None,
              session_memory=None) -> str:
    """The entry point the assistant calls."""
    parameters = parameters if isinstance(parameters, dict) else {}
    request = str(parameters.get("request") or "").strip()
    action = str(parameters.get("action") or "auto").strip().lower()
    command = str(parameters.get("command") or "").strip()
    arguments = parameters.get("arguments")
    arguments = arguments if isinstance(arguments, dict) else {}

    if action == "stop":
        try:
            _runtime().stop()
            _report(player, speak, "Closed it, sir.")
        except Exception as exc:
            return "I could not close it: " + str(exc)
        return "Closed."

    if action == "command":
        if not command:
            return "Name the command, sir."
        runtime = _runtime()
        if not runtime.is_running():
            return "There is no visualization running yet, sir."
        runtime.command(command, arguments)
        _report(player, speak, "Done, sir.")
        return "Done."

    if action == "projects":
        def list_work():
            try:
                _projects(player, speak)
            except Exception as exc:
                _report(player, speak, "The workbench stumbled: " + str(exc))

        threading.Thread(target=list_work, daemon=True, name="visualize").start()
        return "Checking, sir."

    if action in ("open", "delete") and request:
        def saved_work():
            try:
                if action == "open":
                    _open(request, player, speak)
                else:
                    _delete(request, player, speak)
            except Exception as exc:
                _report(player, speak, "The workbench stumbled: " + str(exc))

        threading.Thread(target=saved_work, daemon=True, name="visualize").start()
        return "On it, sir."

    if not request:
        return "Tell me what to visualize, sir."

    def work():
        try:
            if action in ("auto", "build") and _is_inline_four_request(request):
                _open_inline_four(player, speak)
            elif action == "change":
                _change(request, player, speak)
            elif action == "build":
                _build(request, player, speak)
            else:
                runtime = _runtime()
                if runtime.is_running():
                    _change(request, player, speak)
                else:
                    _build(request, player, speak)
        except Exception as exc:                # never raise out of a tool
            _report(player, speak, "The workbench stumbled: " + str(exc))

    threading.Thread(target=work, daemon=True, name="visualize").start()
    return "On it, sir."


TOOL = {
    "name": "visualize",
    "description": (
        "Show something on JARVIS's display as a live, interactive "
        "visualization that JARVIS can then drive. Use it when the owner "
        "asks to see, show, build or simulate something visual - a working "
        "engine, a circuit, a chart, a physics simulation, a molecule. "
        "For a car/internal-combustion engine, use the prepared inline-four "
        "demo; it opens without a model-generated build. "
        "The code is written for the request and run in an isolated browser, "
        "so it works offline and cannot touch anything else on the machine. "
        "Use this same tool to change a visualization that is ALREADY "
        "running - 'rotate it', 'isolate the compressor', 'show the "
        "airflow', 'make the turbine transparent', 'add labels', 'pull it "
        "apart' or 'expand it', 'show me the third cylinder', 'cut it open', "
        "'compare both configurations' - which "
        "keeps the scene and the user's adjustments as they are. A saved "
        "visualization can be reopened "
        "with action=open ('show the jet engine again') and it runs without "
        "being written again; action=projects lists what is saved and "
        "action=delete removes one. Do NOT use it to open a web page or to "
        "look something up; that is browser_control and web_search."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "request": {
                "type": "STRING",
                "description": (
                    "What to visualize, or what to change about the "
                    "visualization that is already running."
                ),
            },
            "action": {
                "type": "STRING",
                "description": (
                    "build (write it and run it) | change (alter what is "
                    "running) | command (send one command to the running "
                    "scene) | open (run a visualization that is already "
                    "saved) | projects (list what is saved) | delete "
                    "(remove a saved one) | stop (close it). Leave it out "
                    "and JARVIS decides: a change to something already "
                    "running is a change, anything else is a new "
                    "visualization."
                ),
            },
            "command": {
                "type": "STRING",
                "description": (
                    "For action=command only: rotate, orbit, zoom, "
                    "resetCamera, focus, isolate, showAll, setOpacity, "
                    "highlight, setLabel, setLabels, setParam, setParams, "
                    "step, play, pause, toggleField, setCamera, compare, "
                    "explode, section, select, setVisible, quality, "
                    "measure, reset."
                ),
            },
            "arguments": {
                "type": "OBJECT",
                "description": (
                    "For action=command only: the arguments, for example "
                    "{'id': 'compressor'} or {'axis': 'y', 'delta': 90}."
                ),
            },
        },
        "required": ["request"],
    },
    "handler": visualize,
}
