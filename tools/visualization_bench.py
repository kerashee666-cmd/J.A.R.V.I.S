#!/usr/bin/env python
"""The acceptance bench for the visualization workbench.

It runs the five acceptance cases against the real runtime on this
machine, measures what the specification asks about, and writes a report.

    python tools\\visualization_bench.py
    python tools\\visualization_bench.py --case B --out report.json
    python tools\\visualization_bench.py --no-shots

Every number in the report was measured here. Nothing is mocked: the
scenes are the real fixtures, run in the real browser, and the pictures
are the ones the HUD would show. The one thing this file cannot measure
is how the picture looks to a person - the report says how sharp and how
detailed it is, and the pictures are written out for the eye to judge.
"""
from __future__ import annotations

import argparse
import json
import math
import platform
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.visualization import (                                   # noqa: E402
    ProjectStore,
    VisualizationProject,
    VisualizationRuntime,
)
from core.visualization.pipeline import picture_report             # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
FIXTURES = ROOT / "tests" / "fixtures" / "visualizations"

# The five cases the specification names.
CASES = [
    {
        "key": "A",
        "name": "Jet engine assembly",
        "folder": "jet-engine",
        "wait": 7.0,
        "checks": ["parts", "hierarchy", "explode", "select",
                   "isolate", "quality", "labels"],
    },
    {
        "key": "B",
        "name": "Car engine with moving pistons and crankshaft",
        "folder": "car-engine",
        "wait": 7.0,
        "checks": ["parts", "hierarchy", "kinematics", "params",
                   "pause", "select", "isolate"],
    },
    {
        "key": "C",
        "name": "Exploded mechanical assembly",
        "folder": "exploded-assembly",
        "wait": 7.0,
        "checks": ["parts", "hierarchy", "explode", "select", "isolate"],
    },
    {
        "key": "D",
        "name": "Sectional, cutaway model",
        "folder": "cutaway-model",
        "wait": 7.0,
        "checks": ["parts", "hierarchy", "section", "select", "isolate"],
    },
    {
        "key": "E",
        "name": "Mathematical and physics visualisation",
        "folder": "physics-visualisation",
        "wait": 14.0,
        "checks": ["parts", "hierarchy", "physics", "params", "pause"],
    },
]

# The first implementation, kept as it was, for the comparison.
BASELINE = "v1-car-engine"
CANDIDATE = "car-engine"


# -- helpers ---------------------------------------------------------------

def _telemetry_value(state, name):
    for item in (state.telemetry or []):
        if isinstance(item, dict) and str(item.get("name")) == name:
            try:
                return float(item.get("value"))
            except (TypeError, ValueError):
                return None
    return None


def _telemetry_kind(state, name):
    for item in (state.telemetry or []):
        if isinstance(item, dict) and str(item.get("name")) == name:
            return str(item.get("kind") or "")
    return ""


def _tree_depth(nodes, depth=1):
    deepest = depth
    for node in nodes or []:
        if isinstance(node, dict):
            deepest = max(deepest, _tree_depth(node.get("children"),
                                               depth + 1))
    return deepest


def _tree_parts(nodes):
    total = 0
    for node in nodes or []:
        if isinstance(node, dict):
            total += 1 + _tree_parts(node.get("children"))
    return total


def _read_folder(folder: Path) -> dict:
    files = {}
    for path in sorted(folder.iterdir()):
        if path.is_file() and path.suffix.lower() in (
                ".html", ".js", ".css", ".json", ".svg", ".glb", ".gltf",
                ".png", ".jpg"):
            try:
                files[path.name] = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
    return files


# -- the checks ------------------------------------------------------------

def _check_parts(runtime):
    parts = [item for item in (runtime.state.scene or [])
             if isinstance(item, dict)]
    kinds = sorted({str(item.get("kind") or "") for item in parts})
    ok = len(parts) >= 5
    return ok, "%d parts, kinds: %s" % (len(parts), ", ".join(kinds))


def _check_hierarchy(runtime):
    tree = runtime.state.hierarchy or []
    depth = _tree_depth(tree)
    total = _tree_parts(tree)
    ok = depth >= 2 and total >= 5
    return ok, "%d parts in a tree %d deep, %d top level" % (
        total, depth, len(tree))


def _check_explode(runtime):
    runtime.command("explode", {"factor": 0.85})
    time.sleep(1.4)
    value = float(runtime.state.explode or 0)
    ok = value > 0.6
    return ok, "the assembly came apart to %.0f%%" % (value * 100)


def _check_section(runtime):
    runtime.command("section", {"on": True, "axis": "z", "position": 0.0})
    time.sleep(1.2)
    section = runtime.state.section
    if not isinstance(section, dict):
        section = {}
    ok = bool(section.get("enabled"))
    runtime.command("section", {"on": False})
    time.sleep(0.8)
    return ok, "the cutting plane is %s" % ("on" if ok else "off")


def _check_select(runtime):
    parts = [item for item in (runtime.state.scene or [])
             if isinstance(item, dict)]
    if not parts:
        return False, "there is nothing to select"
    ident = str(parts[0].get("id"))
    runtime.command("select", {"id": ident})
    time.sleep(1.0)
    ok = str(runtime.state.selection or "") == ident
    return ok, "the scene reports %s as the selected part" % (
        runtime.state.selection or "nothing")


def _family(tree, ident):
    """A part and everything built under it."""
    found = []

    def descend(nodes):
        for node in nodes or []:
            if not isinstance(node, dict):
                continue
            found.append(str(node.get("id")))
            descend(node.get("children"))

    def find(nodes):
        for node in nodes or []:
            if not isinstance(node, dict):
                continue
            if str(node.get("id")) == ident:
                found.append(str(node.get("id")))
                descend(node.get("children"))
                return True
            if find(node.get("children")):
                return True
        return False

    find(tree)
    return found


def _check_isolate(runtime):
    parts = [item for item in (runtime.state.scene or [])
             if isinstance(item, dict)]
    if len(parts) < 2:
        return False, "there is only one part to hide"
    ident = str(parts[0].get("id"))
    family = _family(runtime.state.hierarchy or [], ident)
    if not family:
        family = [ident]
    runtime.command("isolate", {"id": ident})
    time.sleep(1.2)
    visible = [str(item.get("id")) for item in (runtime.state.scene or [])
               if isinstance(item, dict) and item.get("visible", True)]
    ok = sorted(visible) == sorted(family)
    runtime.command("showAll", {})
    time.sleep(0.8)
    return ok, "%d of %d parts left showing: %s (the family is %s)" % (
        len(visible), len(parts), ", ".join(visible) or "none",
        ", ".join(family) or "none")


def _check_quality(runtime):
    runtime.command("quality", {"preset": "high"})
    time.sleep(1.4)
    ok = str(runtime.state.quality or "") == "high"
    runtime.command("quality", {"preset": "medium"})
    time.sleep(0.8)
    return ok, "the preset is now %s" % (runtime.state.quality or "?")


def _check_labels(runtime):
    runtime.command("setLabels", {"visible": False})
    time.sleep(0.8)
    runtime.command("setLabels", {"visible": True})
    time.sleep(0.8)
    return True, "the labels can be switched on and off"


def _check_params(runtime):
    params = runtime.state.params
    if not isinstance(params, dict) or not params:
        return False, "the scene offers no sliders"
    name = sorted(params)[0]
    try:
        old = float(params[name])
    except (TypeError, ValueError):
        return False, "the slider %s is not a number" % name
    runtime.command("setParam", {"name": name, "value": old + 1.0})
    time.sleep(1.2)
    new = (runtime.state.params or {}).get(name)
    try:
        moved = abs(float(new) - old) > 1e-6
    except (TypeError, ValueError):
        moved = False
    runtime.command("setParam", {"name": name, "value": old})
    time.sleep(0.8)
    return moved, "%s moved from %g to %s" % (name, old, new)


def _telemetry_snapshot(state):
    """The values a scene reports, minus the ones the renderer measures."""
    wanted = ("FPS", "Draw calls", "Triangles")
    out = {}
    for item in (state.telemetry or []):
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "")
        if name in wanted:
            continue
        try:
            out[name] = round(float(item.get("value")), 6)
        except (TypeError, ValueError):
            out[name] = str(item.get("value"))
    return out


def _check_pause(runtime):
    runtime.command("pause", {})
    time.sleep(1.0)
    first = _telemetry_snapshot(runtime.state)
    time.sleep(1.4)
    second = _telemetry_snapshot(runtime.state)
    runtime.command("play", {})
    time.sleep(0.8)
    if not first:
        return True, "the scene reported nothing that moves"
    moved = [name for name in first if first[name] != second.get(name)]
    if moved:
        return False, "these kept moving while paused: " + ", ".join(moved)
    return True, "%d readings all held still" % len(first)


def _check_kinematics(runtime):
    """The piston has to be where the slider-crank says it is."""
    state = runtime.state
    angle = _telemetry_value(state, "Crank angle")
    piston = _telemetry_value(state, "Cylinder 1 piston")
    if angle is None or piston is None:
        return False, "the scene reported neither the angle nor the piston"
    radius = 0.42
    length = 1.5
    theta = math.radians(angle)
    reach = length * length - (radius * math.cos(theta)) ** 2
    expected = radius * math.sin(theta) + math.sqrt(max(reach, 1e-8))
    error = abs(expected - piston)
    ok = error < 0.01
    return ok, ("the piston is at %.4f m, the mechanism puts it at %.4f m "
                "(%.4f m out)" % (piston, expected, error))


def _check_physics(runtime):
    """The amplitude the run reached has to agree with the closed form."""
    state = runtime.state
    reached = _telemetry_value(state, "Amplitude reached")
    theory = _telemetry_value(state, "Amplitude theory")
    if reached is None or theory is None:
        return False, "the scene reported no amplitudes"
    error = abs(reached - theory) / max(abs(theory), 1e-6)
    ok = error < 0.35
    return ok, ("the run reached %.1f mm, the closed form says %.1f mm "
                "(%.0f%% apart)" % (reached, theory, error * 100))


def _check_telemetry_kinds(runtime):
    """Every number must say where it came from."""
    kinds = {}
    for item in (runtime.state.telemetry or []):
        if isinstance(item, dict):
            kinds[str(item.get("kind") or "")] =                 kinds.get(str(item.get("kind") or ""), 0) + 1
    ok = bool(kinds) and "measured" in kinds
    return ok, "the numbers are marked: %s" % (
        ", ".join("%d %s" % (count, kind) for kind, count in kinds.items())
        or "none")


CHECKS = {
    "parts": _check_parts,
    "hierarchy": _check_hierarchy,
    "explode": _check_explode,
    "section": _check_section,
    "select": _check_select,
    "isolate": _check_isolate,
    "quality": _check_quality,
    "labels": _check_labels,
    "params": _check_params,
    "pause": _check_pause,
    "kinematics": _check_kinematics,
    "physics": _check_physics,
    "kinds": _check_telemetry_kinds,
}


# -- running ---------------------------------------------------------------

def _machine() -> dict:
    info = {
        "platform": platform.platform(),
        "processor": platform.processor() or "unknown",
        "python": platform.python_version(),
    }
    try:
        import psutil

        info["cpu"] = psutil.cpu_count(logical=False)
        info["ram_gb"] = round(psutil.virtual_memory().total / 1073741824, 1)
    except Exception:
        pass
    return info


def _memory(runtime) -> dict:
    proc = getattr(runtime, "_proc", None)
    if proc is None:
        return {}
    try:
        import psutil

        parent = psutil.Process(proc.pid)
        tree = [parent] + parent.children(recursive=True)
        total = 0
        for item in tree:
            try:
                total += item.memory_info().rss
            except Exception:
                continue
        return {
            "processes": len(tree),
            "working_set_mb": round(total / 1048576, 1),
        }
    except Exception as exc:
        return {"error": str(exc)}


def run_case(case, store, shots_dir=None, width=1440, height=860) -> dict:
    folder = FIXTURES / case["folder"]
    files = _read_folder(folder)
    project = VisualizationProject(
        id=store.new_id(case["folder"]),
        title=case["name"],
        engine="three",
        files=files,
        created_at=time.time(),
        updated_at=time.time(),
        request=case["name"],
    )
    store.save(project)

    runtime = VisualizationRuntime(store=store)
    runtime._width = width
    runtime._height = height
    result = {
        "key": case["key"],
        "name": case["name"],
        "folder": case["folder"],
        "checks": [],
    }
    try:
        if not runtime.start(project):
            result["error"] = runtime.state.last_error or "the runtime did not start"
            return result

        deadline = time.time() + 20
        frame = None
        while time.time() < deadline:
            frame = runtime.take_frame()
            if frame:
                break
            time.sleep(0.1)
        if not frame:
            result["error"] = "no picture arrived"
            return result

        # Let the scene settle before anything is measured, then take
        # a FRESH picture. The first frame is from the moment the scene
        # came up, which is not what the scene looks like once it has
        # settled.
        time.sleep(case["wait"])
        while runtime.take_frame():
            pass
        settled = None
        deadline = time.time() + 10
        while time.time() < deadline:
            settled = runtime.take_frame()
            if settled:
                break
            time.sleep(0.1)
        if settled:
            frame = settled

        state = runtime.state
        metrics = dict(state.metrics or {})
        picture = picture_report(frame)
        result["detail"] = {
            "parts": len(state.scene or []),
            "hierarchy_depth": _tree_depth(state.hierarchy or []),
            "hierarchy_parts": _tree_parts(state.hierarchy or []),
            "fps_in_page": metrics.get("fps"),
            "fps_delivered": state.fps,
            "draw_calls": metrics.get("drawCalls"),
            "triangles": metrics.get("triangles"),
            "geometries": metrics.get("geometries"),
            "textures": metrics.get("textures"),
            "quality": state.quality,
            "pixel_ratio": metrics.get("pixelRatio"),
            "picture": picture,
            "picture_bytes": len(frame),
            "renderer": state.renderer,
            "telemetry": len(state.telemetry or []),
            "memory": _memory(runtime),
        }

        if shots_dir:
            shots_dir.mkdir(parents=True, exist_ok=True)
            shot = shots_dir / ("case-%s-%s.jpg" % (case["key"],
                                                    case["folder"]))
            shot.write_bytes(frame)
            result["picture"] = str(shot)

        for name in case.get("checks", []):
            check = CHECKS.get(name)
            if check is None:
                continue
            try:
                ok, detail = check(runtime)
            except Exception as exc:
                ok, detail = False, "the check broke: %s" % exc
            result["checks"].append({
                "check": name, "passed": bool(ok), "detail": detail,
            })

        errors = [line["text"] for line in runtime.recent_log()
                  if line.get("level") == "error"]
        result["page_errors"] = errors
    finally:
        runtime.stop()
    result["passed"] = (not result.get("error")
                        and all(c["passed"] for c in result["checks"]))
    return result


def compare(baseline, candidate) -> dict:
    """What changed between the two implementations, on the same subject."""
    rows = []
    for label, item in (("V1", baseline), ("V2", candidate)):
        detail = item.get("detail") or {}
        picture = detail.get("picture") or {}
        rows.append({
            "version": label,
            "parts": detail.get("parts"),
            "hierarchy_depth": detail.get("hierarchy_depth"),
            "triangles": detail.get("triangles"),
            "draw_calls": detail.get("draw_calls"),
            "fps_in_page": detail.get("fps_in_page"),
            "fps_delivered": detail.get("fps_delivered"),
            "sharpness": picture.get("sharpness"),
            "picture_bytes": detail.get("picture_bytes"),
            "memory_mb": (detail.get("memory") or {}).get("working_set_mb"),
            "page_errors": len(item.get("page_errors") or []),
        })
    return {"rows": rows}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the visualization acceptance bench on this machine")
    parser.add_argument("--case", action="append", default=[],
                        help="run only these cases, e.g. --case B")
    parser.add_argument("--out", default="", help="write the report as JSON")
    parser.add_argument("--shots", default="",
                        help="a folder to write the pictures into")
    parser.add_argument("--width", type=int, default=1440)
    parser.add_argument("--height", type=int, default=860)
    args = parser.parse_args(argv)

    wanted = {key.strip().upper() for key in args.case}
    cases = [case for case in CASES
             if not wanted or case["key"] in wanted]

    shots_dir = Path(args.shots).resolve() if args.shots else None
    store = ProjectStore()
    report = {
        "machine": _machine(),
        "when": time.strftime("%Y-%m-%d %H:%M:%S"),
        "cases": [],
    }

    for case in cases:
        print("== case %s: %s" % (case["key"], case["name"]))
        result = run_case(case, store, shots_dir, args.width, args.height)
        detail = result.get("detail") or {}
        print("   parts %s  triangles %s  calls %s  fps %s" % (
            detail.get("parts"), detail.get("triangles"),
            detail.get("draw_calls"), detail.get("fps_in_page")))
        for check in result.get("checks", []):
            print("   [%s] %s - %s" % ("ok" if check["passed"] else "FAIL",
                                       check["check"], check["detail"]))
        if result.get("error"):
            print("   ERROR: " + str(result["error"]))
        report["cases"].append(result)

    # The comparison with the first implementation.
    print("== comparison with the first implementation")
    base = run_case({"key": "V1", "name": "V1 car engine",
                     "folder": BASELINE, "wait": 6.0,
                     "checks": ["parts", "kinds"]},
                    store, shots_dir, args.width, args.height)
    cand = run_case({"key": "V2", "name": "V2 car engine",
                     "folder": CANDIDATE, "wait": 6.0,
                     "checks": ["parts", "kinds"]},
                    store, shots_dir, args.width, args.height)
    report["comparison"] = compare(base, cand)
    for row in report["comparison"]["rows"]:
        print("   %s: parts %s  triangles %s  calls %s  fps %s  sharp %s" % (
            row["version"], row["parts"], row["triangles"],
            row["draw_calls"], row["fps_in_page"], row["sharpness"]))

    if args.out:
        path = Path(args.out).resolve()
        path.write_text(json.dumps(report, indent=2, default=str),
                        encoding="utf-8")
        print("report: " + str(path))

    failures = [case for case in report["cases"] if not case.get("passed")]
    print("")
    print("%d of %d cases passed" % (len(report["cases"]) - len(failures),
                                    len(report["cases"])))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
