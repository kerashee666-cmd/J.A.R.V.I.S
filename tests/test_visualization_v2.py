"""The second milestone of the Visualization Workbench.

These cover the things the high-fidelity work added: the larger command
vocabulary, the shared Three.js kit, the generation pipeline that looks at
what it wrote and fixes it, and the fixtures that the acceptance bench
runs against.

The browser itself is exercised by tools/visualization_bench.py, which
runs a real Chromium against the real fixtures and measures the result.
"""
from __future__ import annotations

import io
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.visualization import (                                   # noqa: E402
    COMMAND_VOCABULARY,
    STATE_SCHEMA,
    RuntimeState,
    errors,
    validate_project,
)
from core.visualization.pipeline import (                          # noqa: E402
    Diagnosis,
    diagnose,
    picture_report,
)

ROOT = Path(__file__).resolve().parent.parent
VENDOR = ROOT / "core" / "visualization" / "static" / "vendor"
FIXTURES = ROOT / "tests" / "fixtures" / "visualizations"

sys.path.insert(0, str(ROOT / "actions"))
import visualize as visualize_action                                 # noqa: E402

NEW_COMMANDS = ("explode", "section", "select", "setVisible", "quality",
                "measure", "reset")


class CommandVocabularyTests(unittest.TestCase):
    """The commands the workbench can drive a scene with."""

    def test_the_new_commands_are_in_the_vocabulary(self):
        for name in NEW_COMMANDS:
            self.assertIn(name, COMMAND_VOCABULARY,
                          "%s is not in the command vocabulary" % name)

    def test_the_state_carries_the_new_information(self):
        for field in ("hierarchy", "metrics", "quality", "explode",
                      "section", "selection"):
            self.assertIn(field, STATE_SCHEMA,
                          "%s is not in the state schema" % field)

    def test_the_kit_answers_every_command_in_the_vocabulary(self):
        """The kit has to handle the commands the generator is told about."""
        source = (VENDOR / "jarvis-workbench.js").read_text(encoding="utf-8")
        listed = source.split("const STANDARD_COMMANDS = [", 1)[1]
        listed = listed.split("]", 1)[0]
        known = {name.strip().strip("'\"")
                 for name in listed.replace("\n", " ").split(",")}
        for name in COMMAND_VOCABULARY:
            self.assertIn(name, known,
                          "the kit does not handle the %s command" % name)


class KitTests(unittest.TestCase):
    """The shared kit, which is what makes the scenes look like machines."""

    def test_the_kit_files_are_on_disk(self):
        for name in ("jarvis-three-kit.js", "jarvis-workbench.js",
                     "three.module.js", "OrbitControls.js",
                     "RoomEnvironment.js", "RoundedBoxGeometry.js",
                     "GLTFLoader.js"):
            path = VENDOR / name
            self.assertTrue(path.is_file(), "%s is missing" % name)
            self.assertGreater(path.stat().st_size, 1000,
                               "%s is too small to be the real thing" % name)

    def test_the_kit_offers_the_geometry_vocabulary(self):
        source = (VENDOR / "jarvis-three-kit.js").read_text(encoding="utf-8")
        for name in ("bevelBox", "latheProfile", "chamferedCylinder",
                     "ring", "disc", "shaft", "pipe", "gear", "boltCircle",
                     "rivetField", "finnedCylinder", "bladeStage",
                     "combustorCan", "piston", "connectingRod", "crankshaft",
                     "cylinderHead", "valve", "flange", "crankSlider"):
            self.assertIn("export function " + name, source,
                          "the kit has no %s" % name)

    def test_the_kit_keeps_its_materials_shared(self):
        source = (VENDOR / "jarvis-three-kit.js").read_text(encoding="utf-8")
        self.assertIn("_materialCache", source,
                      "the kit is not sharing its materials")

    def test_the_kit_owns_the_renderer(self):
        """The kit makes the renderer, so a page never has to."""
        source = (VENDOR / "jarvis-three-kit.js").read_text(encoding="utf-8")
        self.assertIn("WebGLRenderer", source,
                      "the kit does not make a renderer")
        self.assertIn("QUALITY_PRESETS", source,
                      "the kit has no quality presets")
        self.assertIn("PCFSoftShadowMap", source,
                      "the kit casts no soft shadows")
        self.assertIn("RoomEnvironment", source,
                      "the kit has no environment light")
        self.assertIn("ACESFilmicToneMapping", source,
                      "the kit does not tone map")


class FixtureTests(unittest.TestCase):
    """The scenes the acceptance bench runs against."""

    def _folders(self):
        if not FIXTURES.is_dir():
            return []
        return [folder for folder in sorted(FIXTURES.iterdir())
                if folder.is_dir()]

    def test_there_are_fixtures(self):
        self.assertTrue(self._folders(), "there are no fixtures at all")

    def test_every_fixture_is_a_valid_project(self):
        for folder in self._folders():
            files = {}
            for path in sorted(folder.iterdir()):
                if path.is_file():
                    files[path.name] = path.read_text(encoding="utf-8",
                                                      errors="replace")
            self.assertIn("index.html", files,
                          "%s has no index.html" % folder.name)
            problems = errors(validate_project(files))
            self.assertEqual(problems, [],
                             "%s does not pass the validator: %s"
                             % (folder.name, problems))

    def test_every_fixture_starts_the_scene(self):
        """A page that never calls start() draws nothing at all."""
        for folder in self._folders():
            main = folder / "main.js"
            if not main.is_file() or folder.name.startswith("v1-"):
                continue
            source = main.read_text(encoding="utf-8")
            self.assertIn(".start()", source,
                          "%s never starts the scene" % folder.name)

    def test_every_fixture_uses_the_workbench(self):
        for folder in self._folders():
            main = folder / "main.js"
            if not main.is_file() or folder.name.startswith("v1-"):
                continue
            source = main.read_text(encoding="utf-8")
            self.assertIn("jarvis-workbench.js", source,
                          "%s does not use the workbench" % folder.name)

    def test_the_first_implementation_is_kept_for_comparison(self):
        old = FIXTURES / "v1-car-engine"
        self.assertTrue(old.is_dir(),
                        "the V1 scene is missing, so there is nothing "
                        "to compare against")

    def test_car_engine_includes_numbered_working_cylinder_details(self):
        source = (FIXTURES / "car-engine" / "main.js").read_text(
            encoding="utf-8"
        )
        self.assertIn("Cylinder ' + number + ' combustion chamber", source)
        self.assertIn("Spark plug ' + number", source)
        self.assertIn("Combustion flame ' + number", source)
        self.assertIn("Exhaust gas ' + number", source)


class PictureReportTests(unittest.TestCase):
    """The measure of a picture, used to catch a scene that came out soft."""

    def _jpeg(self, draw):
        from PIL import Image

        image = Image.new("L", (120, 80), 8)
        draw(image)
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=90)
        return buffer.getvalue()

    def test_a_blank_picture_has_no_detail(self):
        data = self._jpeg(lambda image: None)
        report = picture_report(data)
        self.assertIn("sharpness", report)
        self.assertLess(report["sharpness"], 12.0)

    def test_a_picture_with_edges_has_detail(self):
        def draw(image):
            for x in range(0, 120, 6):
                for y in range(0, 80):
                    image.putpixel((x, y), 240)

        data = self._jpeg(draw)
        report = picture_report(data)
        self.assertGreater(report["sharpness"], 12.0)

    def test_nothing_in_gives_nothing_out(self):
        self.assertEqual(picture_report(b""), {})


class FakeRuntime:
    """Just enough of a runtime for the diagnosis to work on."""

    def __init__(self, state=None, log=None):
        self.state = state if state is not None else RuntimeState()
        self._log = log or []

    def recent_log(self):
        return list(self._log)


class DiagnoseTests(unittest.TestCase):
    """The inspection the pipeline does before it accepts a scene."""

    def _good_state(self):
        state = RuntimeState()
        state.scene = [{"id": "a", "name": "A", "kind": "part",
                        "visible": True, "opacity": 1.0}]
        state.hierarchy = [{"id": "a", "name": "A", "kind": "part",
                            "visible": True, "children": []}]
        state.telemetry = [{"name": "fps", "value": 60, "unit": "fps"}]
        state.metrics = {"fps": 60, "drawCalls": 12, "triangles": 500}
        return state

    def test_a_good_scene_has_nothing_to_report(self):
        found = diagnose(FakeRuntime(self._good_state()))
        self.assertTrue(found.ok, found.report())

    def test_an_empty_scene_is_reported(self):
        found = diagnose(FakeRuntime(RuntimeState()))
        self.assertFalse(found.ok)
        self.assertIn("no parts", found.report())

    def test_a_scene_with_no_hierarchy_is_reported(self):
        state = self._good_state()
        state.hierarchy = []
        found = diagnose(FakeRuntime(state))
        self.assertIn("hierarchy", found.report())

    def test_a_scene_with_no_numbers_is_reported(self):
        state = self._good_state()
        state.telemetry = []
        found = diagnose(FakeRuntime(state))
        self.assertIn("numbers", found.report())

    def test_a_hidden_part_is_reported(self):
        state = self._good_state()
        state.scene = [{"id": "a", "name": "A", "kind": "part",
                        "visible": False, "opacity": 1.0}]
        found = diagnose(FakeRuntime(state))
        self.assertIn("cannot be seen", found.report())

    def test_a_slow_scene_is_reported(self):
        state = self._good_state()
        state.metrics = {"fps": 8, "drawCalls": 12, "triangles": 500}
        found = diagnose(FakeRuntime(state))
        self.assertIn("frames a second", found.report())

    def test_too_many_draw_calls_are_reported(self):
        state = self._good_state()
        state.metrics = {"fps": 60, "drawCalls": 900, "triangles": 500}
        found = diagnose(FakeRuntime(state))
        self.assertIn("draw calls", found.report())

    def test_a_page_error_is_reported(self):
        log = [{"level": "error", "text": "the page blew up"}]
        found = diagnose(FakeRuntime(self._good_state(), log))
        self.assertIn("page reported errors", found.report())

    def test_a_diagnosis_with_no_problems_says_so(self):
        self.assertEqual(Diagnosis().report(), "nothing to report")


class NewIntentTests(unittest.TestCase):
    """The new commands, as the owner would ask for them."""

    SCENE = [{"id": "compressor", "name": "Compressor", "kind": "rotor",
              "visible": True, "opacity": 1.0}]

    def _intent(self, request):
        return visualize_action._intent(request, self.SCENE)

    def test_pull_it_apart(self):
        name, args = self._intent("pull it apart")
        self.assertEqual(name, "explode")
        self.assertGreater(args["factor"], 0.5)

    def test_put_it_back_together(self):
        name, args = self._intent("put it back together")
        self.assertEqual(name, "explode")
        self.assertEqual(args["factor"], 0.0)

    def test_cut_it_open(self):
        name, args = self._intent("cut it open")
        self.assertEqual(name, "section")
        self.assertTrue(args["on"])

    def test_close_the_cut(self):
        name, args = self._intent("close the cut")
        self.assertEqual(name, "section")
        self.assertFalse(args["on"])

    def test_select_a_part(self):
        name, args = self._intent("select the compressor")
        self.assertEqual(name, "select")
        self.assertEqual(args["id"], "compressor")

    def test_hide_a_part(self):
        name, args = self._intent("hide the compressor")
        self.assertEqual(name, "setVisible")
        self.assertFalse(args["visible"])

    def test_show_a_part(self):
        name, args = self._intent("show the compressor")
        self.assertEqual(name, "setVisible")
        self.assertTrue(args["visible"])

    def test_the_quality_can_be_asked_for(self):
        name, args = self._intent("best quality")
        self.assertEqual(name, "quality")
        self.assertEqual(args["preset"], "high")

    def test_a_lighter_scene_can_be_asked_for(self):
        name, args = self._intent("make it lighter")
        self.assertEqual(name, "quality")
        self.assertEqual(args["preset"], "low")

    def test_reset(self):
        name, _args = self._intent("reset the scene")
        self.assertEqual(name, "reset")

    def test_a_change_that_is_not_a_command_is_not_forced(self):
        name, _args = self._intent("add a steam turbine")
        self.assertIsNone(name)


class ActionTests(unittest.TestCase):
    """The tool the assistant calls."""

    def test_the_tool_lists_the_new_commands(self):
        text = visualize_action.TOOL["parameters"]["properties"]["command"][
            "description"]
        for name in NEW_COMMANDS:
            self.assertIn(name, text,
                          "the tool does not mention the %s command" % name)

    def test_the_tool_never_raises(self):
        self.assertEqual(
            visualize_action.visualize({"request": "", "action": "projects"}),
            "Checking, sir.")

    def test_an_unknown_action_is_handed_to_the_build(self):
        result = visualize_action.visualize({"request": "", "action": "nonsense"})
        self.assertIsInstance(result, str)


class GeneratorContractTests(unittest.TestCase):
    """The contract the model is held to."""

    def setUp(self):
        from core.visualization.generator import _build_prompt
        from core.visualization.registry import ENGINE_REGISTRY

        self.prompt = _build_prompt("a detailed jet engine",
                                     ENGINE_REGISTRY["three"])

    def test_the_prompt_asks_for_parts(self):
        lowered = self.prompt.lower()
        self.assertIn("named parts", lowered)
        self.assertIn("hierarchy", lowered)
        self.assertIn("at least eight named parts", lowered)

    def test_the_prompt_forbids_a_monolith(self):
        lowered = self.prompt.lower()
        self.assertIn("files apart by concern", lowered)
        self.assertIn("enormous file", lowered)

    def test_the_prompt_demands_honest_numbers(self):
        lowered = self.prompt.lower()
        self.assertIn("measured", lowered)
        self.assertIn("illustrative", lowered)

    def test_the_prompt_points_at_the_kit(self):
        self.assertIn("jarvis-three-kit.js", self.prompt)
        self.assertIn("jarvis-workbench.js", self.prompt)


if __name__ == "__main__":
    unittest.main()
