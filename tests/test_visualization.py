"""The Visualization Workbench: the parts that can be tested without a browser.

These cover the things that decide whether generated code is allowed to
run at all - the validator, the engine registry, the generator's parsing
and retry, the project store, the wire protocol and the logic that keeps
a running scene's state across a rebuild.

The browser itself is exercised by tools/visualization_live_check.py,
which runs a real Chromium against a real page.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.visualization import (                                   # noqa: E402
    ENGINE_REGISTRY,
    CommandError,
    GenerationError,
    ProjectStore,
    VisualizationProject,
    VisualizationRuntime,
    choose_engine,
    decode_message,
    encode_frame,
    encode_message,
    errors,
    generate_project,
    read_frame,
    validate_project,
)
from core.visualization.generator import (                          # noqa: E402
    _build_prompt,
    _extract_files,
    _extract_title,
)
from core.visualization.registry import vendor_available             # noqa: E402

GOOD_FILES = {
    "index.html": (
        "<!doctype html><html><head><title>Test</title></head><body>"
        '<canvas id="stage"></canvas>'
        '<script src="/jarvis-bridge.js"></script>'
        '<script src="main.js"></script>'
        "</body></html>"
    ),
    "main.js": (
        "window.jarvis.on('rotate', function (a) { window.jarvis.set({}); });\n"
        "window.jarvis.ready();\n"
    ),
}


def _envelope(files=None, title="Test scene"):
    return json.dumps({
        "title": title,
        "notes": "a scene for the tests",
        "files": dict(files if files is not None else GOOD_FILES),
    })


class ValidatorTests(unittest.TestCase):
    def test_a_clean_project_passes(self):
        found = validate_project(GOOD_FILES)
        self.assertEqual(errors(found), [])

    def test_eval_is_refused(self):
        files = dict(GOOD_FILES)
        files["main.js"] = "var x = eval('1+1');"
        found = validate_project(files)
        self.assertTrue(errors(found))
        self.assertIn("eval", str(found[0]))

    def test_new_function_is_refused(self):
        files = dict(GOOD_FILES)
        files["main.js"] = "var f = new Function('return 1');"
        self.assertTrue(errors(validate_project(files)))

    def test_an_absolute_url_is_refused(self):
        files = dict(GOOD_FILES)
        files["main.js"] = "var u = 'https://example.com/x.js';"
        self.assertTrue(errors(validate_project(files)))

    def test_a_cdn_script_tag_is_refused(self):
        files = dict(GOOD_FILES)
        files["index.html"] = (
            "<html><body><canvas id=stage></canvas>"
            '<script src="https://cdn.jsdelivr.net/npm/three/build/three.js"></script>'
            '<script src="/jarvis-bridge.js"></script></body></html>'
        )
        self.assertTrue(errors(validate_project(files)))

    def test_an_iframe_is_refused(self):
        files = dict(GOOD_FILES)
        files["index.html"] = (
            "<html><body><canvas id=stage></canvas>"
            "<iframe src='/x'></iframe>"
            '<script src="/jarvis-bridge.js"></script></body></html>'
        )
        self.assertTrue(errors(validate_project(files)))

    def test_a_websocket_is_refused(self):
        files = dict(GOOD_FILES)
        files["main.js"] = "var s = new WebSocket('ws://x');"
        self.assertTrue(errors(validate_project(files)))

    def test_a_page_without_the_bridge_is_refused(self):
        files = dict(GOOD_FILES)
        files["index.html"] = "<html><body><canvas id=stage></canvas></body></html>"
        self.assertTrue(errors(validate_project(files)))

    def test_index_html_is_required(self):
        files = {"main.js": "// nothing"}
        self.assertTrue(errors(validate_project(files)))

    def test_a_file_name_that_is_not_safe_is_refused(self):
        files = dict(GOOD_FILES)
        files["../escape.js"] = "// nope"
        self.assertTrue(errors(validate_project(files)))

    def test_a_page_with_nothing_to_draw_into_is_only_a_warning(self):
        files = dict(GOOD_FILES)
        files["index.html"] = (
            "<html><body><div></div>"
            '<script src="/jarvis-bridge.js"></script></body></html>'
        )
        found = validate_project(files)
        self.assertEqual(errors(found), [])
        self.assertTrue(any(p.severity == "warning" for p in found))

    def test_an_element_with_an_id_is_a_legitimate_drawing_target(self):
        files = dict(GOOD_FILES)
        files["index.html"] = (
            "<html><body><div id=plot></div>"
            '<script src="/jarvis-bridge.js"></script></body></html>'
        )
        found = validate_project(files)
        self.assertEqual(errors(found), [])
        self.assertFalse(any(p.severity == "warning" for p in found))


class RegistryTests(unittest.TestCase):
    def test_a_three_dimensional_request_picks_three(self):
        self.assertEqual(choose_engine("show me a 3d jet engine").key, "three")

    def test_a_chart_request_picks_plotly(self):
        self.assertEqual(choose_engine("plot a chart of the telemetry").key, "plotly")

    def test_an_explicit_preference_wins(self):
        self.assertEqual(choose_engine("a jet engine", preferred="canvas2d").key,
                         "canvas2d")

    def test_nothing_to_go_on_falls_back_to_canvas(self):
        self.assertEqual(choose_engine("").key, "canvas2d")

    def test_every_engine_is_registered(self):
        for key in ("canvas2d", "three", "matter", "p5", "plotly", "cytoscape"):
            self.assertIn(key, ENGINE_REGISTRY)

    def test_the_vendored_libraries_are_on_disk(self):
        for key in ("three", "matter", "p5", "plotly", "cytoscape"):
            self.assertTrue(vendor_available(ENGINE_REGISTRY[key]),
                            key + " is not vendored")


class GeneratorParsingTests(unittest.TestCase):
    def test_a_json_envelope_is_parsed(self):
        files, envelope = _extract_files(_envelope())
        self.assertIn("index.html", files)
        self.assertEqual(envelope["title"], "Test scene")

    def test_a_fenced_block_is_parsed(self):
        raw = "Here you go:\n\n`json\n" + _envelope() + "\n`\n"
        files, envelope = _extract_files(raw)
        self.assertIn("index.html", files)

    def test_meta_keys_are_not_treated_as_files(self):
        files, _envelope_out = _extract_files(_envelope())
        self.assertNotIn("title", files)
        self.assertNotIn("notes", files)

    def test_nonsense_gives_nothing(self):
        files, envelope = _extract_files("I am terribly sorry but I cannot help.")
        self.assertIsNone(files)
        self.assertIsNone(envelope)

    def test_the_title_comes_from_the_page_when_there_is_no_envelope(self):
        title = _extract_title({}, GOOD_FILES, "fallback")
        self.assertEqual(title, "Test")

    def test_the_prompt_names_the_engine_and_the_commands(self):
        prompt = _build_prompt("a working jet engine",
                               ENGINE_REGISTRY["three"])
        self.assertIn("three", prompt.lower())
        self.assertIn("isolate", prompt)
        self.assertIn("jarvis.ready()", prompt)
        self.assertIn("index.html", prompt)

    def test_the_prompt_never_names_a_forbidden_api(self):
        prompt = _build_prompt("a working jet engine",
                               ENGINE_REGISTRY["three"])
        for word in ("XMLHttpRequest", "WebSocket", "postMessage",
                     "indexedDB", "document.cookie"):
            self.assertNotIn(word, prompt)


class GeneratorRunTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = ProjectStore(Path(self._tmp.name))

    def tearDown(self):
        self._tmp.cleanup()

    def test_a_good_answer_becomes_a_saved_project(self):
        calls = []

        def model(prompt):
            calls.append(prompt)
            return _envelope()

        built = generate_project("a test scene", ENGINE_REGISTRY["canvas2d"],
                                 generate=model, store=self.store)
        self.assertEqual(built.title, "Test scene")
        self.assertEqual(len(calls), 1)
        self.assertTrue((self.store.folder(built.id) / "index.html").is_file())

    def test_bad_code_is_refused_and_the_model_is_asked_again(self):
        bad = {"index.html": "<html><body><canvas id=stage></canvas>"
                             "<script>eval('x')</script>"
                             '<script src="/jarvis-bridge.js"></script></body></html>'}
        answers = [_envelope(bad), _envelope()]
        calls = []

        def model(prompt):
            calls.append(prompt)
            return answers[min(len(calls) - 1, len(answers) - 1)]

        built = generate_project("a test scene", ENGINE_REGISTRY["canvas2d"],
                                 generate=model, store=self.store,
                                 attempts=2)
        self.assertEqual(len(calls), 2)
        self.assertIn("REFUSED", calls[1])
        self.assertEqual(built.title, "Test scene")

    def test_code_that_never_becomes_clean_is_refused(self):
        bad = {"index.html": "<html><body><canvas id=stage></canvas>"
                             "<script>eval('x')</script>"
                             '<script src="/jarvis-bridge.js"></script></body></html>'}

        def model(_prompt):
            return _envelope(bad)

        with self.assertRaises(GenerationError):
            generate_project("a test scene", ENGINE_REGISTRY["canvas2d"],
                             generate=model, store=self.store, attempts=1)

    def test_an_empty_request_is_refused(self):
        with self.assertRaises(GenerationError):
            generate_project("", generate=lambda p: _envelope(), store=self.store)


class ProjectStoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.store = ProjectStore(Path(self._tmp.name))

    def tearDown(self):
        self._tmp.cleanup()

    def _project(self, ident="test-one"):
        return VisualizationProject(
            id=ident, title="Test one", engine="canvas2d",
            files=dict(GOOD_FILES), created_at=1.0, updated_at=2.0,
            request="a test scene",
        )

    def test_save_and_load_round_trip(self):
        project = self._project()
        self.store.save(project)
        loaded = self.store.load("test-one")
        self.assertEqual(loaded.title, "Test one")
        self.assertEqual(loaded.files["index.html"], GOOD_FILES["index.html"])
        self.assertEqual(loaded.request, "a test scene")

    def test_list_finds_the_project(self):
        self.store.save(self._project())
        found = self.store.list()
        self.assertEqual([p.id for p in found], ["test-one"])

    def test_delete_removes_it(self):
        self.store.save(self._project())
        self.assertTrue(self.store.delete("test-one"))
        self.assertEqual(self.store.list(), [])

    def test_an_unsafe_id_is_refused(self):
        with self.assertRaises(Exception):
            self.store.load("../escape")

    def test_a_project_with_a_bad_id_is_refused(self):
        with self.assertRaises(ValueError):
            VisualizationProject(id="Bad Id!", title="x", engine="canvas2d")

    def test_new_ids_are_safe_and_unique(self):
        first = ProjectStore.new_id("A working jet engine!")
        second = ProjectStore.new_id("A working jet engine!")
        self.assertNotEqual(first, second)
        self.assertTrue(first.startswith("a-working-jet-engine"))
        self.store.folder(first)      # must not raise


class BridgeTests(unittest.TestCase):
    def test_a_frame_round_trips(self):
        payload = b"\xff\xd8\xff\xe0 jpeg bytes"
        buffer = bytearray(encode_frame(payload))
        self.assertEqual(read_frame(buffer), payload)
        self.assertEqual(len(buffer), 0)

    def test_a_partial_frame_is_not_handed_over(self):
        data = encode_frame(b"abc")
        self.assertIsNone(read_frame(bytearray(data[:-1])))

    def test_the_wrong_magic_is_caught(self):
        with self.assertRaises(ValueError):
            read_frame(bytearray(b"XXXX\x00\x00\x00\x03abc"))

    def test_a_message_round_trips(self):
        message = {"type": "command", "name": "rotate", "args": {"delta": 90}}
        self.assertEqual(decode_message(encode_message(message)), message)

    def test_an_empty_message_is_refused(self):
        with self.assertRaises(ValueError):
            decode_message(b"   ")

    def test_a_command_error_is_a_runtime_error(self):
        self.assertTrue(issubclass(CommandError, RuntimeError))


class RuntimeStateTests(unittest.TestCase):
    """What has to survive a rebuild of the code."""

    def _runtime(self):
        return VisualizationRuntime(store=ProjectStore(Path(tempfile.mkdtemp())))

    def _state(self, runtime, **kwargs):
        runtime.state.scene = kwargs.get("scene", [])
        runtime.state.params = kwargs.get("params", {})
        runtime.state.camera = kwargs.get("camera", {})

    def test_the_sliders_are_kept(self):
        runtime = self._runtime()
        self._state(runtime, params={"throttle": 0.4})
        self.assertEqual(runtime._snapshot()["params"], {"throttle": 0.4})

    def test_an_isolated_part_stays_isolated(self):
        runtime = self._runtime()
        self._state(runtime, scene=[
            {"id": "compressor", "name": "Compressor", "visible": False,
             "opacity": 1.0},
            {"id": "turbine", "name": "Turbine", "visible": True,
             "opacity": 1.0},
        ])
        self.assertEqual(runtime._snapshot()["isolate"], "turbine")

    def test_nothing_is_isolated_when_everything_is_visible(self):
        runtime = self._runtime()
        self._state(runtime, scene=[
            {"id": "a", "name": "A", "visible": True, "opacity": 1.0},
            {"id": "b", "name": "B", "visible": True, "opacity": 1.0},
        ])
        self.assertEqual(runtime._snapshot()["isolate"], "")

    def test_a_faded_part_stays_faded(self):
        runtime = self._runtime()
        self._state(runtime, scene=[
            {"id": "turbine", "name": "Turbine", "visible": True,
             "opacity": 0.25},
        ])
        self.assertEqual(runtime._snapshot()["opacity"], {"turbine": 0.25})

    def test_the_camera_is_kept(self):
        runtime = self._runtime()
        self._state(runtime, camera={"position": [1, 2, 3], "target": [0, 0, 0]})
        self.assertEqual(runtime._snapshot()["camera"]["position"], [1, 2, 3])


class IntentTests(unittest.TestCase):
    """The change requests that must not rebuild the scene."""

    def _intent(self, request, scene=None):
        from actions.visualize import _intent
        return _intent(request, scene or [])

    def test_rotate(self):
        name, args = self._intent("rotate the engine a bit")
        self.assertEqual(name, "rotate")
        self.assertEqual(args["axis"], "y")

    def test_isolate_finds_the_part_by_name(self):
        scene = [{"id": "compressor", "name": "Compressor"},
                 {"id": "turbine", "name": "Turbine"}]
        name, args = self._intent("isolate the compressor", scene)
        self.assertEqual(name, "isolate")
        self.assertEqual(args["id"], "compressor")

    def test_transparent_finds_the_part_by_name(self):
        scene = [{"id": "compressor", "name": "Compressor"},
                 {"id": "turbine", "name": "Turbine"}]
        name, args = self._intent("make the turbine transparent", scene)
        self.assertEqual(name, "setOpacity")
        self.assertEqual(args["id"], "turbine")
        self.assertLess(args["value"], 0.5)

    def test_airflow(self):
        name, args = self._intent("show the airflow")
        self.assertEqual(name, "toggleField")
        self.assertTrue(args["on"])

    def test_labels(self):
        name, args = self._intent("add labels")
        self.assertEqual(name, "setLabels")
        self.assertTrue(args["visible"])

    def test_play_and_pause(self):
        self.assertEqual(self._intent("pause it")[0], "pause")
        self.assertEqual(self._intent("resume the simulation")[0], "play")

    def test_an_unknown_request_is_not_forced_into_a_command(self):
        name, args = self._intent("add a second combustion chamber")
        self.assertIsNone(name)
        self.assertIsNone(args)

    def test_expand_it_requests_an_exploded_view(self):
        name, args = self._intent("expand it")
        self.assertEqual(name, "explode")
        self.assertEqual(args["factor"], 0.85)

    def test_numbered_cylinder_requests_are_recognized(self):
        from actions.visualize import _requested_cylinder

        for request in ("show me the 3rd cylinder", "show cylinder number 3",
                        "focus on the third cylinder"):
            self.assertEqual(_requested_cylinder(request), 3)

    def test_jet_engines_do_not_use_the_car_engine_demo(self):
        from actions.visualize import _is_inline_four_request

        self.assertTrue(_is_inline_four_request("visualize an engine"))
        self.assertFalse(_is_inline_four_request("visualize a jet engine"))


class BuiltinDemoTests(unittest.TestCase):
    def test_inline_four_demo_is_installed_and_validated(self):
        from core.visualization.builtin import inline_four_project

        with tempfile.TemporaryDirectory() as root:
            store = ProjectStore(Path(root))
            project = inline_four_project(store)
            self.assertEqual(project.id, "inline-four-engine")
            self.assertEqual(project.engine, "three")
            self.assertEqual(errors(validate_project(project.files)), [])
            self.assertEqual(store.load(project.id).title, project.title)


class SpokenDemoTests(unittest.TestCase):
    def setUp(self):
        self.runtime = SimpleNamespace(
            state=SimpleNamespace(
                scene=[{"id": "cylinder-3"}],
                status="running",
                renderer="test-renderer",
            ),
            is_running=lambda: True,
            command=Mock(),
        )

    def test_expand_it_announces_the_exploded_view(self):
        from actions.visualize import _change

        spoken = []
        with patch("actions.visualize._runtime", return_value=self.runtime):
            _change("expand it", None, spoken.append)

        self.assertEqual(spoken, ["Here is the engine in exploded view, sir."])

    def test_cylinder_request_explains_the_four_stroke_visual(self):
        from actions.visualize import _change

        spoken = []
        with patch("actions.visualize._runtime", return_value=self.runtime):
            _change("show me the 3rd cylinder", None, spoken.append)

        self.assertEqual(
            spoken,
            ["Here is cylinder 3 in slow motion. Watch the piston compress "
             "the fuel-air charge, the spark ignite combustion, and exhaust "
             "gases leave the cylinder."],
        )


class NoQtTests(unittest.TestCase):
    """The workbench must be usable without a window."""

    def test_importing_the_package_does_not_load_qt(self):
        import subprocess

        code = (
            "import sys, core.visualization;"
            "print(any(m.startswith('PyQt6') for m in sys.modules))"
        )
        root = Path(__file__).resolve().parent.parent
        result = subprocess.run([sys.executable, "-c", code], cwd=str(root),
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("False", result.stdout)

    def test_the_worker_does_not_import_qt(self):
        import subprocess

        code = (
            "import sys, core.visualization.worker;"
            "print(any(m.startswith('PyQt6') for m in sys.modules))"
        )
        root = Path(__file__).resolve().parent.parent
        result = subprocess.run([sys.executable, "-c", code], cwd=str(root),
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("False", result.stdout)


if __name__ == "__main__":
    unittest.main()
