"""Look at a visualization from the command line.

It runs a project's files in the workbench's own browser, waits for the
scene to come up, sends whatever commands were asked for, and writes the
picture to a file. It also prints what the scene says about itself: the
parts, the hierarchy, the live numbers and what the renderer is doing.

    python tools\\visualization_shot.py tests\\fixtures\\visualizations\\jet-engine
    python tools\\visualization_shot.py <folder> --out engine.jpg --width 1600
    python tools\\visualization_shot.py <folder> --command explode --arg 0.8

The folder must hold the project's files - an index.html and whatever it
loads beside it.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.visualization import (                                   # noqa: E402
    ProjectStore,
    VisualizationProject,
    VisualizationRuntime,
)


def _read_folder(folder: Path) -> dict:
    files = {}
    for path in sorted(folder.iterdir()):
        if path.is_file() and path.suffix.lower() in (".html", ".js",
                                                      ".css", ".json", ".svg",
                                                      ".glb", ".gltf", ".png",
                                                      ".jpg"):
            try:
                files[path.name] = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
    return files


def _run_command(runtime, spec: str) -> None:
    """'name' or 'name:json' - e.g. 'explode:0.8' or 'select:{"id":"fan"}'."""
    name, _, raw = spec.partition(":")
    args = {}
    if raw.strip():
        try:
            args = json.loads(raw)
        except ValueError:
            try:
                args = {"value": float(raw)}
            except ValueError:
                args = {"value": raw}
    runtime.command(name.strip(), args)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Render a visualization and save it")
    parser.add_argument("folder", help="the project's files")
    parser.add_argument("--out", default="visualization.jpg")
    parser.add_argument("--width", type=int, default=1440)
    parser.add_argument("--height", type=int, default=860)
    parser.add_argument("--scale", type=float, default=1.0)
    parser.add_argument("--command", action="append", default=[],
                        help="a command to send, 'name' or 'name:json'")
    parser.add_argument("--wait", type=float, default=8.0)
    parser.add_argument("--json", action="store_true",
                        help="print the whole state as JSON")
    args = parser.parse_args(argv)

    folder = Path(args.folder).resolve()
    if not folder.is_dir():
        print("that folder does not exist: " + str(folder))
        return 1
    files = _read_folder(folder)
    if "index.html" not in files:
        print("that folder has no index.html")
        return 1

    store = ProjectStore()
    project = VisualizationProject(
        id=store.new_id(folder.name),
        title=folder.name,
        engine="three",
        files=files,
        created_at=time.time(),
        updated_at=time.time(),
        request="a shot of " + folder.name,
    )
    store.save(project)

    runtime = VisualizationRuntime(store=store)
    runtime._width = args.width
    runtime._height = args.height
    runtime._scale = max(1.0, min(3.0, args.scale))

    out_path = Path(args.out).resolve()
    try:
        if not runtime.start(project):
            print("the runtime did not start: "
                  + (runtime.state.last_error or "unknown"))
            return 1

        deadline = time.time() + args.wait
        frame = None
        while time.time() < deadline:
            frame = runtime.take_frame()
            if frame:
                break
            time.sleep(0.1)
        if not frame:
            print("no picture arrived")
            for line in runtime.recent_log():
                print("  " + line["text"])
            return 1

        time.sleep(1.2)
        for spec in args.command:
            _run_command(runtime, spec)
            time.sleep(1.0)

        frame = None
        deadline = time.time() + 4
        while time.time() < deadline:
            frame = runtime.take_frame()
            if frame:
                break
            time.sleep(0.1)
        if not frame:
            print("no picture arrived after the commands")
            return 1

        out_path.write_bytes(frame)
        state = runtime.state
        print("picture: {0} ({1:,} bytes)".format(out_path, len(frame)))
        print("renderer: " + str(state.renderer))
        print("status: " + str(state.status) + "  fps: " + str(state.fps))
        print("parts: " + str(len(state.scene)))
        if args.json:
            print(json.dumps({
                "scene": state.scene,
                "hierarchy": getattr(state, "hierarchy", None),
                "telemetry": state.telemetry,
                "params": state.params,
                "metrics": getattr(state, "metrics", None),
                "status_text": state.status_text,
            }, indent=2, default=str))
        else:
            for item in state.scene[:40]:
                print("  {0:<18} {1:<26} {2}".format(
                    item.get("id"), item.get("name"), item.get("kind")))
        for line in runtime.recent_log()[-12:]:
            print("  log: " + line["text"][:160])
        return 0
    finally:
        runtime.stop()


if __name__ == "__main__":
    sys.exit(main())
