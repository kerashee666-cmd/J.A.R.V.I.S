"""The renderer and engine registry.

Every visualization runs in the same sandboxed browser, but not every one
needs the same library. This is the list of engines the workbench knows how
to serve, what each one is for, and which vendored files it needs.

The stack is deliberately small. Each entry earns its place by covering a
capability the others do not:

    canvas2d   plain 2D drawing. No library, so it always works, offline,
               and is the fallback when nothing else is available.
    three      real 3D. The only way to show a jet engine, a molecule or a
               robot as an object rather than a diagram.
    matter     rigid-body physics and collisions.
    p5         quick 2D generative work - vector fields, particles, noise.
    plotly     charts and live telemetry.
    cytoscape  node and relationship graphs.

The libraries are served from the workbench's own folder, never from a CDN,
so a visualization runs with the network unplugged and cannot phone anywhere.
Only the one engine a project needs is ever fetched by the browser.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class EngineSpec:
    """One engine the workbench can serve."""

    key: str
    title: str
    description: str
    weight: str                       # 3d | 2d | physics | chart | diagram
    vendor: tuple[str, ...] = ()      # files under static/vendor
    imports: tuple[tuple[str, str], ...] = ()   # import map: name -> file
    globals: tuple[str, ...] = ()     # globals the library puts on window
    tags: tuple[str, ...] = ()        # words that suggest this engine

    def to_dict(self) -> dict:
        return {
            "key": self.key,
            "title": self.title,
            "description": self.description,
            "weight": self.weight,
            "vendor": list(self.vendor),
            "imports": {name: path for name, path in self.imports},
            "globals": list(self.globals),
            "tags": list(self.tags),
        }


ENGINE_REGISTRY: dict[str, EngineSpec] = {}


def _register(spec: EngineSpec) -> EngineSpec:
    ENGINE_REGISTRY[spec.key] = spec
    return spec


_register(EngineSpec(
    key="canvas2d",
    title="Canvas 2D",
    description=(
        "Plain HTML canvas drawing. No library to load, so it always works "
        "and works offline. The fallback for everything else."
    ),
    weight="2d",
    tags=("2d", "canvas", "diagram", "draw", "simple", "graph"),
))

_register(EngineSpec(
    key="three",
    title="Three.js",
    description=(
        "Interactive 3D. The right choice for a machine, a molecule, a robot "
        "or anything else that should be an object you can turn over."
    ),
    weight="3d",
    vendor=("three.module.js", "OrbitControls.js"),
    imports=(("three", "three.module.js"),),
    globals=("THREE",),
    tags=("3d", "three", "model", "engine", "rotor", "machine", "molecule",
          "robot", "vehicle", "spacecraft", "component", "assembly", "turbine"),
))

_register(EngineSpec(
    key="matter",
    title="Matter.js",
    description=(
        "Rigid-body physics: collisions, stacking, gravity and constraints."
    ),
    weight="physics",
    vendor=("matter.min.js",),
    globals=("Matter",),
    tags=("physics", "collision", "gravity", "rigid", "simulation", "bounce"),
))

_register(EngineSpec(
    key="p5",
    title="p5.js",
    description=(
        "Quick 2D generative work: vector fields, particles, noise, flowing "
        "lines and other things that are easier to write than to describe."
    ),
    weight="2d",
    vendor=("p5.min.js",),
    globals=("p5",),
    tags=("particle", "field", "flow", "airflow", "noise", "generative",
          "swarm", "vector"),
))

_register(EngineSpec(
    key="plotly",
    title="Plotly.js",
    description=(
        "Charts and live telemetry: lines, bars, scatter, heatmaps and "
        "anything that wants axes."
    ),
    weight="chart",
    vendor=("plotly-basic.min.js",),
    globals=("Plotly",),
    tags=("chart", "graph", "plot", "telemetry", "axis", "histogram",
          "heatmap", "curve", "data"),
))

_register(EngineSpec(
    key="cytoscape",
    title="Cytoscape.js",
    description=(
        "Node and relationship graphs - circuits, dependencies, networks, "
        "systems diagrams."
    ),
    weight="diagram",
    vendor=("cytoscape.min.js",),
    globals=("cytoscape",),
    tags=("graph", "network", "node", "circuit", "dependency", "diagram",
          "topology", "logic"),
))



def static_dir() -> Path:
    """Where the workbench's own files live: the bridge script and the
    vendored libraries. Nothing here is ever fetched from the internet.
    """
    return Path(__file__).resolve().parent / "static"


def vendor_available(spec: EngineSpec) -> bool:
    """True when every file this engine needs is actually on disk.

    A missing library is not a crash: the generator falls back to plain
    canvas, which is why this is a question and not an assumption.
    """
    root = static_dir() / "vendor"
    return all((root / name).is_file() for name in spec.vendor)

def choose_engine(request: str, preferred: str = "") -> EngineSpec:
    """Pick the engine for a request.

    An explicit preference wins if it names a real engine. Otherwise the
    words in the request are matched against each engine's tags and the best
    score wins. With nothing to go on, Canvas 2D is chosen, because it always
    works and never fails to load.
    """
    if preferred and preferred in ENGINE_REGISTRY:
        return ENGINE_REGISTRY[preferred]
    text = str(request or "").lower()
    best = ENGINE_REGISTRY["canvas2d"]
    best_score = 0
    for spec in ENGINE_REGISTRY.values():
        if spec.key == "canvas2d":
            continue
        score = 0
        for tag in spec.tags:
            if tag in text:
                score += len(tag)
        if score > best_score:
            best, best_score = spec, score
    return best


def engine_report() -> list[dict]:
    """Every engine, for the model to choose from."""
    return [spec.to_dict() for spec in ENGINE_REGISTRY.values()]
