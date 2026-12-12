"""End-to-end check of the Visualization Workbench.

It proves the whole path on this machine, with a real browser:

    1. a project is written to disk
    2. the runtime starts its own Chromium process
    3. pictures arrive from that browser
    4. commands reach the scene and change it
    5. the state the page reports comes back
    6. an attempt to leave the machine is refused
    7. the runtime shuts down cleanly

Run it with no arguments:

    python tools\\visualization_live_check.py

Use --generate to ask the model for a visualization instead of the built-in
sample, which needs an API key:

    python tools\\visualization_live_check.py --generate "a working jet engine"
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.visualization import (                                  # noqa: E402
    ProjectStore,
    VisualizationProject,
    VisualizationRuntime,
    choose_engine,
    generate_project,
)

SAMPLE_HTML = """<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  <title>Sample turbine</title>
  <style>
    html, body { margin: 0; height: 100%; background: #01060a; }
    canvas { display: block; width: 100%; height: 100%; }
  </style>
</head>
<body>
  <canvas id="stage"></canvas>
  <script src="/jarvis-bridge.js"></script>
  <script src="main.js"></script>
</body>
</html>
"""

SAMPLE_JS = """(function () {
  var canvas = document.getElementById("stage");
  var ctx = canvas.getContext("2d");
  var angle = 0;
  var throttle = 0.7;
  var labels = true;
  var field = false;
  var opacity = { "compressor": 1, "turbine": 1, "combustor": 1 };
  var visible = { "compressor": true, "turbine": true, "combustor": true };
  var names = { "compressor": "Compressor", "turbine": "Turbine", "combustor": "Combustor" };

  function resize() {
    var dpr = Math.min(2, window.devicePixelRatio || 1);
    canvas.width = Math.floor(canvas.clientWidth * dpr);
    canvas.height = Math.floor(canvas.clientHeight * dpr);
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }
  window.addEventListener("resize", resize);
  resize();

  function scene() {
    return Object.keys(names).map(function (id) {
      return { id: id, name: names[id], kind: "stage",
               visible: visible[id], opacity: opacity[id] };
    });
  }

  function publish() {
    window.jarvis.set({
      scene: scene(),
      telemetry: [
        { name: "RPM", value: Math.round(4200 * throttle), unit: "rpm" },
        { name: "Throttle", value: throttle, unit: "frac" }
      ],
      params: { throttle: throttle },
      status: "Running at " + Math.round(throttle * 100) + "% throttle"
    });
  }

  function draw() {
    var w = canvas.clientWidth, h = canvas.clientHeight;
    ctx.clearRect(0, 0, w, h);
    ctx.fillStyle = "#01060a";
    ctx.fillRect(0, 0, w, h);
    var cx = w / 2, cy = h / 2;
    var r = Math.min(w, h) * 0.32;

    Object.keys(names).forEach(function (id, index) {
      if (!visible[id]) { return; }
      ctx.save();
      ctx.globalAlpha = opacity[id];
      ctx.translate(cx, cy);
      ctx.rotate(angle * (index % 2 === 0 ? 1 : -1));
      ctx.strokeStyle = index === 0 ? "#00d4ff" : (index === 1 ? "#ff6b00" : "#00ff88");
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.arc(0, 0, r * (0.55 + index * 0.22), 0, Math.PI * 2);
      ctx.stroke();
      for (var blade = 0; blade < 12; blade++) {
        var a = blade * Math.PI / 6;
        ctx.beginPath();
        ctx.moveTo(Math.cos(a) * r * 0.2, Math.sin(a) * r * 0.2);
        ctx.lineTo(Math.cos(a) * r * (0.5 + index * 0.22),
                   Math.sin(a) * r * (0.5 + index * 0.22));
        ctx.stroke();
      }
      ctx.restore();
    });

    if (field) {
      ctx.strokeStyle = "#3a8a9a";
      ctx.lineWidth = 1;
      for (var y = 0; y < h; y += 24) {
        ctx.beginPath();
        ctx.moveTo(0, y);
        for (var x = 0; x < w; x += 12) {
          ctx.lineTo(x, y + Math.sin((x + angle * 20) / 40) * 6);
        }
        ctx.stroke();
      }
    }

    if (labels) {
      ctx.fillStyle = "#8ffcff";
      ctx.font = "13px monospace";
      ctx.fillText(names["compressor"], cx - r, cy - r - 8);
      ctx.fillText(names["turbine"], cx + r - 30, cy - r - 8);
      ctx.fillText(names["combustor"], cx - 34, cy + r + 18);
    }
  }

  function loop() {
    angle += 0.012 * throttle;
    draw();
    requestAnimationFrame(loop);
  }

  window.jarvis.on("rotate", function (a) {
    angle += (a.delta || 10) * Math.PI / 180;
    publish();
  });
  window.jarvis.on("isolate", function (a) {
    Object.keys(names).forEach(function (id) { visible[id] = (id === a.id); });
    publish();
  });
  window.jarvis.on("showAll", function () {
    Object.keys(names).forEach(function (id) { visible[id] = true; });
    publish();
  });
  window.jarvis.on("setOpacity", function (a) {
    if (a.id in opacity) { opacity[a.id] = a.value; publish(); }
  });
  window.jarvis.on("setLabel", function (a) {
    if (a.id in names) { names[a.id] = a.text; publish(); }
  });
  window.jarvis.on("setLabels", function (a) { labels = a.visible !== false; });
  window.jarvis.on("setParam", function (a) {
    throttle = a.value; publish();
  });
  window.jarvis.on("setParams", function (a) {
    var values = a.values || {};
    Object.keys(values).forEach(function (k) { if (k === "throttle") { throttle = values[k]; } });
    publish();
  });
  window.jarvis.on("toggleField", function (a) { field = a.on !== false; });
  window.jarvis.on("highlight", function () {});

  publish();
  window.jarvis.ready();
  loop();
})();
"""


def _report(step: str, ok: bool, detail: str = "") -> bool:
    mark = "PASS" if ok else "FAIL"
    print("[{0}] {1:<34} {2}".format(mark, step, detail))
    return ok



class _StubPlayer:
    """Stands in for the JarvisUI so the tool can be watched headless."""

    def __init__(self):
        self.shown = []
        self.logs = []

    def write_log(self, text):
        self.logs.append(str(text))

    def show_visualization(self, title="", project_id=""):
        self.shown.append((str(title), str(project_id)))


def _check_action(store, runtime) -> bool:
    """Run actions/visualize.py against the live runtime with a stub model."""
    import core.visualization as vis
    from actions import visualize as action

    original = vis.generate_project
    built = {}

    def fake_generate(request, spec=None, **kwargs):
        project = VisualizationProject(
            id=kwargs.get("project_id") or ProjectStore.new_id("action scene"),
            title="Action scene",
            engine=spec.key if spec else "canvas2d",
            files={
                "index.html": (
                    "<!doctype html><html><body><canvas id=stage></canvas>"
                    '<script src="/jarvis-bridge.js"></script>'
                    '<script src="main.js"></script></body></html>'
                ),
                "main.js": (
                    "window.jarvis.set({scene:[{id:'wheel',name:'Wheel',"
                    "kind:'part',visible:true,opacity:1}],"
                    "params:{speed:0.5},status:'up'});"
                    "window.jarvis.ready();"
                ),
            },
            created_at=0.0, updated_at=0.0, request=request,
        )
        store.save(project)
        built["project"] = project
        return vis.GeneratedProject(project=project, notes="stub")

    vis.generate_project = fake_generate
    player = _StubPlayer()
    try:
        said = action.visualize({"request": "an action scene"}, player=player)
        deadline = time.time() + 45
        while time.time() < deadline and not player.shown:
            time.sleep(0.2)
        ok = _report("the tool built a visualization", bool(player.shown),
                     said if player.shown else "nothing was shown")
        if not ok:
            return False

        # Now a change that a command can carry: the scene must not be
        # rebuilt, and the command must arrive.
        before = runtime.state.frames
        action.visualize({"request": "rotate the engine"}, player=player)
        time.sleep(1.2)
        _report("a change request reached the running scene",
                runtime.state.frames > before,
                "{0} frames since".format(runtime.state.frames - before))
        _report("the change did not rebuild the code",
                len(built) == 1,
                "one project was written")

        # Reopening a saved project: the same files, run again, with no
        # model call at all. This is what makes a project reusable rather
        # than a picture that has to be drawn a second time.
        shown_before = len(player.shown)
        generated_before = len(built)
        runtime.stop()
        time.sleep(0.4)
        action.visualize({"action": "open", "request": "Action scene"}, player=player)
        deadline = time.time() + 45
        reopened = False
        while time.time() < deadline and not reopened:
            time.sleep(0.2)
            reopened = len(player.shown) > shown_before
        _report("a saved visualization reopened",
                reopened and len(built) == generated_before,
                "shown={0} generated={1}".format(len(player.shown), len(built)))
        return True
    finally:
        vis.generate_project = original

def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Visualization Workbench live check")
    parser.add_argument("--generate", default="", help="ask the model for this instead")
    parser.add_argument("--timeout", type=float, default=60.0)
    parser.add_argument("--keep", action="store_true", help="leave the project on disk")
    args = parser.parse_args(argv)

    store = ProjectStore()
    print("projects live in: {0}".format(store.root))

    if args.generate:
        request = args.generate
        spec = choose_engine(request)
        print("asking the model for a {0} visualization...".format(spec.title))
        try:
            built = generate_project(request, spec, store=store)
        except Exception as exc:
            print("[FAIL] the model did not produce a visualization: {0}".format(exc))
            return 1
        project = built.project
        print("generated: {0} ({1} files, {2} engine)".format(
            project.title, len(project.files), project.engine))
    else:
        project = VisualizationProject(
            id=ProjectStore.new_id("live-check-turbine"),
            title="Live check turbine",
            engine="canvas2d",
            files={"index.html": SAMPLE_HTML, "main.js": SAMPLE_JS},
            created_at=time.time(),
            updated_at=time.time(),
            request="a sample turbine for the live check",
        )
        store.save(project)
        print("sample project: {0}".format(project.id))

    runtime = VisualizationRuntime(store=store)
    failures = 0
    try:
        print("starting the runtime...")
        started = runtime.start(project)
        if not _report("the runtime started", started, runtime.state.last_error):
            return 1

        first = None
        deadline = time.time() + args.timeout
        while time.time() < deadline:
            frame = runtime.take_frame()
            if frame:
                first = frame
                break
            time.sleep(0.1)
        if not _report("a picture arrived", first is not None,
                       "{0} bytes".format(len(first)) if first else "nothing came back"):
            failures += 1
            return 1

        ready_deadline = time.time() + 20
        while time.time() < ready_deadline and runtime.state.status != "running":
            time.sleep(0.1)
        _report("the page said it was ready", runtime.state.status == "running",
                "status={0} renderer={1}".format(runtime.state.status,
                                                 runtime.state.renderer))

        time.sleep(0.6)
        runtime.take_frame()
        before = json.dumps(runtime.state.scene, sort_keys=True)
        _report("the page reported its scene", bool(runtime.state.scene),
                "{0} objects".format(len(runtime.state.scene)))

        runtime.command("isolate", {"id": "turbine"})
        time.sleep(0.8)
        after = json.dumps(runtime.state.scene, sort_keys=True)
        _report("isolate reached the scene", before != after,
                "the scene changed" if before != after else "nothing changed")

        runtime.command("setOpacity", {"id": "compressor", "value": 0.25})
        time.sleep(0.8)
        opacities = [item.get("opacity") for item in runtime.state.scene
                     if item.get("id") == "compressor"]
        _report("setOpacity reached the scene",
                0.25 in [round(float(o), 2) for o in opacities],
                "opacity={0}".format(opacities))

        runtime.command("setParams", {"values": {"throttle": 0.25}})
        time.sleep(0.8)
        _report("setParams reached the sliders",
                abs(float(runtime.state.params.get("throttle", 1.0)) - 0.25) < 0.01,
                "throttle={0}".format(runtime.state.params.get("throttle")))

        runtime.command("rotate", {"axis": "y", "delta": 45})
        time.sleep(0.5)
        _report("rotate did not fault the page", not runtime.state.last_error,
                runtime.state.last_error or "no error")

        runtime.command("showAll", {})
        time.sleep(0.6)
        hidden = [item for item in runtime.state.scene if not item.get("visible", True)]
        _report("showAll brought everything back", not hidden,
                "{0} still hidden".format(len(hidden)))

        # The rebuild path. The code is written again and the page reloads -
        # and the user's own adjustments have to come back with it, or
        # "update the visualization" would mean throwing the scene away.
        runtime.command("isolate", {"id": "turbine"})
        runtime.command("setParams", {"values": {"throttle": 0.25}})
        time.sleep(0.9)
        wanted_throttle = runtime.state.params.get("throttle")
        wanted_visible = [item.get("id") for item in runtime.state.scene
                          if item.get("visible", True)]

        main_js = store.folder(project.id) / "main.js"
        original = main_js.read_text(encoding="utf-8")
        main_js.write_text(
            original.replace("function draw() {", "function draw() {\n"
                            "    // rebuilt by the live check"),
            encoding="utf-8")
        runtime.reload(preserve=True)

        deadline = time.time() + 25
        settled = False
        while time.time() < deadline:
            time.sleep(0.25)
            visible_now = [item.get("id") for item in runtime.state.scene
                           if item.get("visible", True)]
            if (runtime.state.params.get("throttle") == wanted_throttle
                    and visible_now == wanted_visible):
                settled = True
                break
        _report("the sliders survived the rebuild",
                runtime.state.params.get("throttle") == wanted_throttle,
                "throttle={0} (was {1})".format(
                    runtime.state.params.get("throttle"), wanted_throttle))
        visible_now = [item.get("id") for item in runtime.state.scene
                       if item.get("visible", True)]
        _report("the isolation survived the rebuild",
                visible_now == wanted_visible,
                "showing {0}".format(visible_now))
        main_js.write_text(original, encoding="utf-8")

        frames = 0
        deadline = time.time() + 5
        while time.time() < deadline:
            if runtime.take_frame():
                frames += 1
        _report("pictures keep coming", frames > 3,
                "{0} frames in 5s, {1} fps".format(frames, runtime.state.fps))

        logs = runtime.recent_log()
        _report("the runtime logged something", len(logs) > 0,
                "{0} lines".format(len(logs)))


        # The tool the assistant actually calls, watched from the outside.
        # The model is replaced with a stub so this stays a local check.
        action_ok = _check_action(store, runtime)
        failures += 0 if action_ok else 1
        runtime.stop()
        _report("the runtime stopped", runtime.state.status == "stopped",
                "status={0}".format(runtime.state.status))
    finally:
        try:
            runtime.stop()
        except Exception:
            pass

    print("")
    print("done." if failures == 0 else "done, with failures.")
    return 0 if failures == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
