"""JARVIS as the visualization programmer.

There is no catalogue of prepared demonstrations in this project. When the
owner asks for a visualization, a model writes one: the HTML, the CSS and the
JavaScript, made for that request, at that moment.

Three things make that safe and useful rather than a toy:

    The contract   Every generated page obeys the same small interface, so
                   JARVIS can drive a scene it has never seen before - turn
                   it, isolate a part, move a slider, add labels.

    The validator  The code is read before it runs. A page that reaches for
                   the filesystem, the shell, a socket or the network is
                   refused, with the reason, and the model is asked again.

    The generator  The prompt says exactly what to build and in what shape,
                   so the first answer is usually runnable and the retry is
                   rarely needed.

The model is reached through core.gemini, which means every call has a
deadline and falls back to another provider when one is unwell. The model
call itself is injectable, so the whole path can be tested without a key.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field

from .bridge import COMMAND_VOCABULARY
from .project import ProjectStore, VisualizationProject
from .registry import EngineSpec, choose_engine, vendor_available
from .validator import errors, validate_project


class GenerationError(RuntimeError):
    """The model did not produce a runnable visualization."""


@dataclass
class GeneratedProject:
    """What came back from the model, and what was done with it."""

    project: VisualizationProject
    notes: str = ""
    problems: list = field(default_factory=list)
    attempts: int = 1

    @property
    def files(self) -> dict:
        return dict(self.project.files)

    @property
    def id(self) -> str:
        return self.project.id

    @property
    def title(self) -> str:
        return self.project.title


# The page contract. This text is the whole of the interface a generated
# visualization has to satisfy.
_CONTRACT = """THE CONTRACT - the page must satisfy this exactly

The workbench serves this page and drives it through window.jarvis. Include
<script src="/jarvis-bridge.js"></script> before any script that uses
window.jarvis, and publish these four things:

  jarvis.ready()          call once, after the scene is on screen
  jarvis.on(name, fn)     register a handler for one command (list below)
  jarvis.set({ ... })     publish the scene state
  jarvis.log(text)        a line for the activity log
  jarvis.error(text)      report something that went wrong in the page

The state has exactly four parts:

  scene      a list of {id, name, kind, visible, opacity} - one entry for
             every meaningful object in the scene. The id is how the
             commands address an object, so it must be stable and unique.
  telemetry  a list of {name, value, unit, kind} - the live numbers. Refresh
             them when they change, not on every frame. The kind must be
             honest: 'measured' for a number the renderer actually measured
             (fps, draw calls), 'derived' for one computed from the state of
             your own simulation, 'illustrative' for a plausible number that
             is not a measurement. Never report an invented number as
             measured.
  params     an object of {name: value} - the sliders the visualization
             offers. These are the values the commands move.
  status     one line of free text saying what is happening.
  hierarchy  the parts as a tree, if your scene has one.
  metrics    what the renderer is doing: fps, draw calls, triangles.
  camera     optional {position: [x,y,z], target: [x,y,z]} - where the view
             is. Publish it when the camera moves, so it can be put back if
             the scene is rebuilt.

Worked example:

  jarvis.on("isolate", ({id}) => {
    for (const part of Object.keys(parts)) { parts[part].visible = (part === id); }
    jarvis.set({ scene: describeScene() });
  });
  jarvis.on("setParam", ({name, value}) => {
    sliders[name].value = value;
    apply();
  });
  jarvis.set({
    scene: [{id: "compressor", name: "Compressor", kind: "rotor", visible: true, opacity: 1}],
    telemetry: [{name: "RPM", value: 4200, unit: "rpm"}],
    params: { throttle: 0.7 },
    status: "Running at 70% throttle"
  });
  jarvis.ready();"""

_RULES = """RULES

  - Everything runs offline. Nothing may be loaded from the internet: no
    external script or stylesheet, no absolute URL of any kind, not even a
    protocol-relative one, and no browser request API. Every library comes
    from a relative path the workbench serves.
  - No dynamic code execution. Write the code out in full.
  - Write only relative paths for files. No absolute paths and no local
    file paths.
  - Write comments about the visualization itself. Do not write comments
    about what the code is not allowed to do - the workbench scans the text
    and would read those words as a violation.
  - Fit the window you are given. Read the canvas size on load and again on
    resize. Do not assume a fixed pixel size.
  - Keep it light. This machine has an integrated GPU and 8 GB of RAM. Prefer
    simple geometry over heavy assets, reuse objects rather than rebuilding
    them, and cap the pixel ratio at 2.
  - A command that arrives for something the page does not have must not
    throw. Ignore commands that do not apply, and keep the scene running.
  - Put the files apart by concern: index.html, then main.js, and the
    assembly, the materials and the simulation in their own files, imported
    from main.js. One enormous file is the wrong answer."""


_DECOMPOSE = """HOW TO BUILD THE THING

Before writing any code, work out four things. A machine is not a shape; it
is a set of named parts that fit together, and the difference between a
diagram and an engineering model is in this list.

  1. THE PARTS. Name every part the subject is really made of. A jet
     engine has an inlet, a fan, compressor stages, a combustion chamber,
     turbine stages, a shaft and an exhaust - not "a cylinder". A car engine
     has cylinders, pistons, connecting rods, a crankshaft, valves and a
     head. Give each part a stable, lowercase id.

  2. THE RELATIONSHIPS. The real sizes and the real positions. How much
     bigger is the turbine than the compressor? Which way does the shaft
     run? What is inside what? A part in the wrong place is worse than a
     part that is not there.

  3. THE GEOMETRY. Pick the right shape for each part from the vocabulary
     below. Use chamfers, blades, fins, teeth, ribs, bolts and pipes. Three
     cylinders in a row is a diagram; three cylinders with chamfered edges,
     bolted flanges and a ribbed casing is a machine.

  4. WHAT MOVES, AND WHY. If the subject moves, name the thing that drives
     it, and derive everything else from it. A crankshaft turns; every
     connecting rod and every piston follows from that one angle. Do not
     animate a part independently of the thing that drives it.

Then build it. Aim for at least eight named parts, each with real geometry
and a material of its own."""

_VOCABULARY = """THE GEOMETRY VOCABULARY (from the workbench kit)

  material(kind, overrides)      steel, aluminium, titanium, copper, brass,
                                  composite, ceramic, rubber, hot, glass
  bevelBox(w, h, d, radius)       a box with rounded edges
  latheProfile(points, segments)  a turned part from a 2D profile
  chamferedCylinder(opts)         a cylinder with machined edges
  ring(rInner, rOuter, height)    a hollow disc
  disc(radius, thickness)         a solid disc
  shaft(radius, length)           a journal or a stub
  pipe(points, radius)            a pipe following a path
  gear(teeth, radius, height)     a real tooth profile
  boltCircle(opts)                a ring of bolt heads, one draw call
  rivetField(opts)                a grid of rivets, one draw call
  finnedCylinder(opts)            a barrel with cooling fins
  bladeGeometry(span, chord, t)   one aerofoil
  bladeRing(opts)                 a ring of blades around a hub
  bladeStage(opts)                a disc, its blades and its shroud
  combustorCan(opts)              an annular can with fuel nozzles
  piston(opts)                    crown, ring grooves, skirt, wrist pin
  connectingRod(opts)             big end, small end, beam
  crankshaft(opts)                journals, webs, counterweights, throws
  cylinderHead(opts)              a block with ports and a cam cover
  valve(opts)                     stem and head
  flange(opts)                    a ring with a bolt circle
  crankSlider(angle, r, L, off)   the exact slider-crank solution
  rpmToRadians(rpm)

The kit also has THREE re-exported, for anything it does not cover."""

_QUALITY = """THE QUALITY BAR

  - Use the kit's materials, and use a DIFFERENT one for each kind of part.
    A machine made of one grey metal looks like a diagram.
  - The kit lights the scene, casts shadows, gives it an environment and
    frames the camera. Do not add a renderer, a camera or a light of your
    own - you would only fight with it.
  - The parts must be at the right sizes relative to each other.
  - Give every part an explode offset along the axis of the assembly, so
    the assembly can be pulled apart.
  - Label the important parts with bench.labels.add(id).
  - Keep the whole thing light: this machine has an integrated GPU. Prefer
    simple geometry and shared materials over detailed textures."""


def _engine_instructions(spec: EngineSpec) -> str:
    """How this engine is loaded, in the terms the generated page must use."""
    if spec.key == "canvas2d":
        return (
            'Use a plain <canvas id="stage"> and its 2D context. There is no '
            "library to load, so nothing may appear before the script runs. "
            "Draw the parts as layered shapes with real proportion, and give "
            "each of them an id."
        )
    if spec.key == "three":
        return (
            "Load it this way, in this order:\n"
            "  in the head: <script type=\"importmap\">"
            "{\"imports\":{\"three\":\"/vendor/three.module.js\"}}"
            "</script>\n"
            "  in a module script:\n"
            "    import { Workbench, THREE } from "
            "'/vendor/jarvis-workbench.js';\n"
            "    import { material, bevelBox, chamferedCylinder, bladeStage, "
            "gear, ... } from '/vendor/jarvis-three-kit.js';\n"
            "Create the workbench on the canvas, add your parts to its "
            "assembly, call bench.frame() and bench.start(), and let it "
            "render. Do not make a renderer of your own.\n"
            "The workbench already answers every command in the list below, "
            "so you only write the commands particular to your scene."
        )
    if spec.key == "matter":
        return (
            'Load it with <script src="/vendor/matter.min.js"></script> before '
            "your own script. The library is window.Matter. Build the parts "
            "as real bodies with real mass and restitution, so the physics "
            "is the thing that moves them."
        )
    if spec.key == "p5":
        return (
            'Load it with <script src="/vendor/p5.min.js"></script> before your '
            "own script. The library is window.p5. Where the subject has "
            "parts, keep them in named groups so a command can address them."
        )
    if spec.key == "plotly":
        return (
            'Load it with <script src="/vendor/plotly-basic.min.js"></script> '
            "before your own script. The library is window.Plotly. Use real "
            "axes and real units, and label every trace."
        )
    if spec.key == "cytoscape":
        return (
            'Load it with <script src="/vendor/cytoscape.min.js"></script> '
            "before your own script. The library is window.cytoscape. Give "
            "every node and edge a stable id."
        )
    return spec.description


def _command_table() -> str:
    lines = []
    for name, description in COMMAND_VOCABULARY.items():
        lines.append("  " + name.ljust(12) + " " + description)
    return "\n".join(lines)


def _build_prompt(request: str, spec: EngineSpec, previous: dict | None = None) -> str:
    parts = [
        "You are the visualization programmer inside JARVIS, a voice assistant "
        "with a heads-up display in the style of an aircraft instrument panel. "
        "Your job is to write one complete, runnable visualization that JARVIS "
        "will display on its main surface and then be able to drive.",
        "",
        "THE REQUEST",
        str(request or "").strip(),
        "",
        f"THE ENGINE: {spec.title} - {spec.description}",
        "",
        "HOW TO LOAD IT",
        _engine_instructions(spec),
        "",
        _DECOMPOSE,
        "",
        _VOCABULARY,
        "",
        _QUALITY,
        "",
        _CONTRACT,
        "",
        "THE COMMANDS JARVIS WILL SEND",
        "Every command is optional. Handle the ones that make sense for this "
        "visualization and ignore the rest.",
        _command_table(),
        "",
        _RULES,
        "",
        "ANSWER FORMAT",
        "Return only this JSON object, with no commentary before or after it:",
        "{",
        '  "title": "a short human title for the display",',
        '  "notes": "one sentence on what you built",',
        '  "files": {',
        '    "index.html": "the full page",',
        '    "main.js": "the entry script",',
        '    "assembly.js": "the parts and how they fit together",',
        '    "simulation.js": "what moves and why"',
        "  }",
        "}",
        "",
        "index.html is required. Include only the other files you actually "
        "need, and keep each one to a few hundred lines.",
    ]
    if previous:
        parts += [
            "",
            "THIS IS A REVISION",
            "A version of this visualization already exists and is running. "
            "Change what was asked for and keep everything else as it is - "
            "the same scene, the same ids, the same look. The existing files "
            "are below. Return the complete new set of files, not a patch.",
            "",
            "CURRENT index.html",
            "-----",
            str(previous.get("index.html", "")),
            "-----",
            "CURRENT main.js",
            "-----",
            str(previous.get("main.js", "")),
            "-----",
        ]
    return "\n".join(parts)


_FENCE = re.compile(r"`(?:json|javascript|js)?\s*(.*?)`", re.S)
_META_KEYS = {"title", "notes", "description", "summary", "engine", "id", "name"}
_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


def _clean_files(files: dict) -> dict:
    """Keep only the entries that are really files."""
    cleaned: dict[str, str] = {}
    if not isinstance(files, dict):
        return cleaned
    for name, content in files.items():
        key = str(name or "").strip()
        if key.lower() in _META_KEYS:
            continue
        if not _SAFE_NAME.match(key):
            continue
        if isinstance(content, list):
            # A code model that writes a file as a list of lines is
            # describing the same thing. Joined, it is a file.
            content = "\n".join(str(line) for line in content)
        if not isinstance(content, str):
            continue
        cleaned[key] = content
    return cleaned


def _json_candidates(raw: str) -> list:
    text = str(raw or "").strip()
    if not text:
        return []
    out = []
    for match in _FENCE.finditer(text):
        piece = match.group(1).strip()
        if piece:
            out.append(piece)
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        out.append(text[start:end + 1])
    out.append(text)
    return out


_BACKSLASH = chr(92)


def _escape_raw_controls(text: str) -> str:
    """Put back the line breaks a code model left inside a JSON string.

    A code model asked for one JSON object holding source code very often
    writes that code with real line breaks inside the string values. That
    is not JSON, json.loads refuses it, and the whole scene is thrown away
    over an escaping detail nobody can see.

    So the line breaks are put back where they were meant to be. The
    intent is not in doubt: a control character inside a string literal is
    a line break the model meant to write.
    """
    out: list[str] = []
    in_string = False
    escaped = False
    for ch in text:
        if not in_string:
            if ch == '"':
                in_string = True
            out.append(ch)
            continue
        if escaped:
            escaped = False
            out.append(ch)
            continue
        if ch == _BACKSLASH:
            escaped = True
            out.append(ch)
            continue
        if ch == '"':
            in_string = False
            out.append(ch)
            continue
        if ord(ch) < 0x20:
            # json.dumps writes the escape for us: a newline comes out as
            # a backslash and an n, which is exactly what JSON wants.
            out.append(json.dumps(ch)[1:-1])
            continue
        out.append(ch)
    return "".join(out)


def _drop_trailing_commas(text: str) -> str:
    """Remove the commas that sit just before a closing bracket.

    Another thing a code model writes that JSON does not allow.
    """
    out: list[str] = []
    for index, ch in enumerate(text):
        if ch != ",":
            out.append(ch)
            continue
        rest = text[index + 1:index + 40].lstrip()
        if rest[:1] in ("}", "]"):
            continue          # the last comma in a list goes
        out.append(ch)
    return "".join(out)


def _loads_lenient(text: str):
    """The JSON in a code model's answer, read as forgivingly as it can be.

    Four tries: as it stands, with the raw line breaks put back, with the
    trailing commas removed, and with both.
    """
    for candidate in (text,
                      _escape_raw_controls(text),
                      _drop_trailing_commas(text),
                      _drop_trailing_commas(_escape_raw_controls(text))):
        try:
            return json.loads(candidate)
        except ValueError:
            continue
    return None


def _extract_files(raw: str) -> tuple:
    """Pull the files out of whatever the model actually returned.

    Returns (files, envelope) or (None, None). The envelope is the parsed
    JSON object, which may hold the title and the notes.
    """
    for candidate in _json_candidates(raw):
        data = _loads_lenient(candidate)
        if not isinstance(data, dict):
            continue
        inner = data.get("files")
        if isinstance(inner, dict):
            cleaned = _clean_files(inner)
            if cleaned:
                return cleaned, data
            continue
        cleaned = _clean_files(data)
        if cleaned:
            return cleaned, data
    return None, None


def _extract_title(envelope: dict, files: dict, fallback: str) -> str:
    if isinstance(envelope, dict):
        title = envelope.get("title")
        if isinstance(title, str) and title.strip():
            return title.strip()[:80]
    html = files.get("index.html", "")
    match = re.search(r"<title[^>]*>(.*?)</title>", html, re.S | re.I)
    if match:
        text = re.sub(r"\s+", " ", match.group(1)).strip()
        if text:
            return text[:80]
    return fallback


# The model that writes the scene.
#
# WHY THE CODING PROVIDER COMES FIRST
#     A visualization is not a sentence. It is a few hundred lines of
#     Three.js that has to run the first time, in a browser, on an
#     integrated GPU - and the owner can say which model writes it: the
#     service under ENGINE & PROVIDERS -> CODING. The coding agent already
#     uses that slot; the same slot now writes the scenes.
#
#     Gemini stays behind it. The provider is a choice somebody made on
#     purpose, not a replacement for everything else - and if it is down,
#     or has no key, the ladder still ends in an answer.
_CODING_TIMEOUT_MS = 240_000
_GEN_TIMEOUT_MS = 180_000

# Who wrote the last scene. Set by _default_generate; empty when the
# caller supplied its own model, because then nobody knows.
_last_writer = ""


def coding_provider() -> str:
    """The service the owner picked for writing code, or ''.

    The same slot the coding agent uses. Read through
    memory.config_manager, never from the config file directly.
    """
    try:
        from memory.config_manager import get_coding_provider
        return str(get_coding_provider() or "").strip()
    except Exception:
        return ""


def provider_label(provider_id: str) -> str:
    """'openai_compat@nvidia' -> 'NVIDIA NIM'."""
    if not provider_id:
        return ""
    try:
        from providers import registry
        entry = registry.catalog_entry(provider_id)
        if entry.get("label"):
            return str(entry["label"])
        decl = registry.get_declaration(provider_id) or {}
        return str(decl.get("label") or provider_id)
    except Exception:
        return provider_id


def provider_model(provider_id: str) -> str:
    """The model name behind a provider, as it is stored."""
    if not provider_id:
        return ""
    try:
        from memory.config_manager import get_provider_config
        return str(get_provider_config(provider_id).get("model") or "").strip()
    except Exception:
        return ""


def last_writer() -> str:
    """Who wrote the last scene - a service and a model, or 'Gemini'."""
    return _last_writer


def set_writer(name: str) -> None:
    """Record who wrote something, for the record and the HUD."""
    global _last_writer
    _last_writer = str(name or "")


def writer_for_provider(provider_id: str) -> str:
    """'NVIDIA NIM · nvidia/nemotron-3-ultra-550b-a55b'."""
    label = provider_label(provider_id)
    model = provider_model(provider_id)
    return (label + " · " + model) if model else label


def _default_generate(prompt: str) -> str:
    """Ask the model. The coding provider first, Gemini behind it.

    One ladder traversal either way: core.gemini puts the chosen provider
    in front and keeps the Gemini rungs behind it, so a provider that is
    down, or has no key, or answers with nothing usable still ends in an
    answer rather than in silence.
    """
    global _last_writer
    from core import gemini

    provider = coding_provider()
    if provider:
        try:
            response = gemini.call(prompt, tier=gemini.SMART,
                                   timeout_ms=_CODING_TIMEOUT_MS,
                                   provider=provider)
        except Exception as exc:
            print("[Visualization] the coding provider failed: " + str(exc))
            response = None
        text = str(getattr(response, "text", "") or "").strip()
        if text:
            if str(getattr(response, "source", "") or "") == "provider":
                _last_writer = writer_for_provider(provider)
            else:
                _last_writer = "Gemini"
            return text
        print("[Visualization] no model answered the request")
        return ""

    _last_writer = "Gemini"
    return gemini.text(prompt, tier=gemini.SMART,
                       timeout_ms=_GEN_TIMEOUT_MS) or ""


def generate_project(
    request: str,
    spec: EngineSpec | None = None,
    *,
    generate=None,
    attempts: int = 2,
    store: ProjectStore | None = None,
    project_id: str | None = None,
    previous: dict | None = None,
) -> GeneratedProject:
    """Write a visualization for this request, and keep it on disk.

    The generate argument is the model call - a function taking a prompt and
    returning text. It is a parameter so the whole path can be tested
    without a key and without a network.

    The generated files are validated before they are saved. If the code
    breaks a rule, the reason goes back to the model and it is asked again,
    up to attempts times.
    """
    global _last_writer
    _last_writer = ""

    request = str(request or "").strip()
    if not request:
        raise GenerationError("there was nothing to visualize")

    spec = spec or choose_engine(request)
    if spec.key != "canvas2d" and not vendor_available(spec):
        # The library is not on disk. A canvas visualization still answers the
        # request; a missing file would answer nothing at all.
        spec = choose_engine(request, preferred="canvas2d")

    model = generate or _default_generate
    prompt = _build_prompt(request, spec, previous=previous)

    problems: list = []
    files: dict | None = None
    envelope: dict | None = None
    used = 0

    for attempt in range(1, max(1, int(attempts)) + 1):
        used = attempt
        raw = model(prompt)
        files, envelope = _extract_files(raw)
        if files is None:
            problems = []
            # The answer could not be read. Saying so is what stops the
            # second attempt from repeating the same unreadable shape.
            prompt = (
                _build_prompt(request, spec, previous=previous)
                + "\n\nYOUR LAST ANSWER COULD NOT BE READ. Answer with the "
                  "JSON object and nothing else - no prose before it, no "
                  "prose after it - and put the code of each file inside "
                  "its JSON string, with every line break written as a "
                  "backslash followed by n."
            )
            continue
        found = validate_project(files)
        problems = found
        if not errors(found):
            break
        complaint = "\n".join(str(problem) for problem in errors(found))
        prompt = (
            _build_prompt(request, spec, previous=previous)
            + "\n\nYOUR LAST ANSWER WAS REFUSED. Fix these and answer "
              "again with the complete files:\n"
            + complaint
        )

    if not files:
        raise GenerationError(
            "the model did not return a usable set of files for that request"
        )
    if errors(problems):
        raise GenerationError(
            "the generated code broke the rules: "
            + "; ".join(str(problem) for problem in errors(problems))
        )

    title = _extract_title(envelope or {}, files, request[:60] or "Visualization")
    store = store or ProjectStore()
    pid = project_id or ProjectStore.new_id(title)
    now = time.time()
    project = VisualizationProject(
        id=pid,
        title=title,
        engine=spec.key,
        files=files,
        created_at=now,
        updated_at=now,
        request=request,
        meta={
            "engine_title": spec.title,
            "attempts": used,
            "notes": str((envelope or {}).get("notes", "") or ""),
            # Who wrote it. Shown in the HUD, because a scene made by one
            # model and a scene made by another are not the same thing.
            "writer": _last_writer or "unknown model",
        },
    )
    store.save(project)
    return GeneratedProject(
        project=project,
        notes=str((envelope or {}).get("notes", "") or ""),
        problems=problems,
        attempts=used,
    )
