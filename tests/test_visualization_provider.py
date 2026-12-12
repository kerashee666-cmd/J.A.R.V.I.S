"""Who writes the visualizations, and how the answer is read back.

The scenes are written by the service under ENGINE & PROVIDERS -> CODING,
with Gemini standing behind it. These cover that routing, the JSON reader
that survives what a code model actually sends back, and the NVIDIA NIM
entry in the provider catalogue.

Nothing here needs a key and nothing here touches the network: the model
call is replaced at the call, not at the socket.
"""
from __future__ import annotations

import json
import sys
import threading
import tempfile
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import gemini                                                # noqa: E402
from core.visualization import generator                               # noqa: E402
from core.visualization.generator import (                             # noqa: E402
    _default_generate,
    _extract_files,
    _loads_lenient,
    coding_provider,
    provider_label,
    provider_model,
)
from core.visualization.pipeline import _ask_with_picture               # noqa: E402
from core.visualization.project import ProjectStore                     # noqa: E402
from core.visualization.registry import choose_engine                  # noqa: E402

NVIDIA = "openai_compat@nvidia"
NL = chr(10)

GOOD_PAGE = ("<html><head><title>Scene</title></head><body>"
            "<canvas id=stage></canvas>"
            "<script src=/jarvis-bridge.js></script></body></html>")


class FakeReply:
    """What core.gemini hands back when a provider rung answers."""

    def __init__(self, text: str, source: str = "provider"):
        self.text = text
        self.source = source


@contextmanager
def _slot(service: str = NVIDIA):
    """The coding slot, pointing at a service."""
    with patch("memory.config_manager.get_coding_provider",
                   return_value=service):
        yield


@contextmanager
def _model(name: str = "nvidia/nemotron-3-ultra-550b-a55b"):
    """The model behind that service."""
    with patch("memory.config_manager.get_provider_config",
                   return_value={"model": name}):
        yield


@contextmanager
def _answers(fake):
    """The model call, replaced."""
    with patch("core.gemini.call", fake):
        yield


class CodingSlotTests(unittest.TestCase):
    """The service under CODING is where the scenes are written from."""

    def test_the_service_comes_from_the_coding_slot(self):
        with _slot():
            self.assertEqual(coding_provider(), NVIDIA)

    def test_no_service_means_gemini_writes_the_scenes(self):
        with _slot(""):
            self.assertEqual(coding_provider(), "")

    def test_the_service_is_named_for_the_person_reading_it(self):
        self.assertEqual(provider_label(NVIDIA), "NVIDIA NIM")

    def test_the_model_belonging_to_the_service_is_read_back(self):
        with _model():
            self.assertEqual(provider_model(NVIDIA),
                             "nvidia/nemotron-3-ultra-550b-a55b")


class RoutingTests(unittest.TestCase):
    """Which model is asked, and what happens when it cannot answer."""

    def test_the_coding_service_is_asked_first(self):
        seen = {}

        def fake_call(contents, **kwargs):
            seen.update(kwargs)
            return FakeReply("the scene")

        with _slot(), _answers(fake_call):
            answer = _default_generate("write me a jet engine")
        self.assertEqual(answer, "the scene")
        self.assertEqual(seen.get("provider"), NVIDIA)

    def test_the_service_writes_the_scenes_and_says_so(self):
        with _slot(), _model(), _answers(
                lambda contents, **kwargs: FakeReply("the scene")):
            _default_generate("write me a jet engine")
        writer = generator.last_writer()
        self.assertIn("NVIDIA NIM", writer)
        self.assertIn("nemotron", writer)

    def test_gemini_writes_when_no_service_is_set(self):
        with _slot(""), patch("core.gemini.text",
                                   lambda *a, **k: "gemini writes it"):
            self.assertEqual(_default_generate("write me a jet engine"),
                             "gemini writes it")

    def test_a_service_that_answers_nothing_is_not_a_scene(self):
        with _slot(), _answers(lambda contents, **kwargs: None):
            self.assertEqual(_default_generate("write me a jet engine"), "")

    def test_the_service_is_given_longer_than_a_sentence(self):
        """A scene is a few hundred lines of code, not an answer."""
        seen = {}

        def fake_call(contents, **kwargs):
            seen.update(kwargs)
            return FakeReply("the scene")

        with _slot(), _answers(fake_call):
            _default_generate("write me a jet engine")
        self.assertGreaterEqual(seen.get("timeout_ms", 0), 180000)


class MissingKeyTests(unittest.TestCase):
    """A key that has not been typed in yet is not an outage."""

    def test_a_service_without_a_key_is_not_rested_for_six_hours(self):
        message = "not configured: API key"
        self.assertFalse(gemini.is_gone_error(message))
        self.assertFalse(gemini.is_unavailable_error(message))

    def test_the_provider_rung_says_not_configured(self):
        with patch("providers.registry.missing_fields",
                   return_value=["API key"]), patch(
                "providers.registry.build", return_value=object()):
            with self.assertRaises(RuntimeError) as caught:
                gemini._provider_call("prov:" + NVIDIA, "hello", None, 10000)
        text = str(caught.exception)
        self.assertIn("not configured", text)
        self.assertNotIn("404", text)


class JsonReaderTests(unittest.TestCase):
    """What a code model actually sends back."""

    def test_valid_json_is_read(self):
        raw = json.dumps({"a": 1})
        self.assertEqual(_loads_lenient(raw), {"a": 1})

    def test_a_line_break_written_inside_a_string_is_read(self):
        raw = json.dumps({"files": {"index.html":
                             "<html>" + NL + "<body>hi</body>"}})
        broken = raw.replace(chr(92) + "n", NL)
        files, _envelope = _extract_files(broken)
        self.assertIsNotNone(files)
        self.assertIn("<body>hi</body>", files["index.html"])

    def test_a_trailing_comma_is_tolerated(self):
        raw = json.dumps({"files": {"index.html": "<html></html>"}})
        broken = raw[:-1] + ",}"
        files, _envelope = _extract_files(broken)
        self.assertIsNotNone(files)
        self.assertIn("index.html", files)

    def test_a_file_written_as_a_list_of_lines_is_joined(self):
        raw = json.dumps({"files": {"main.js": ["one", "two"]}})
        files, _envelope = _extract_files(raw)
        self.assertEqual(files["main.js"], "one" + NL + "two")

    def test_a_fenced_answer_is_read(self):
        fence = chr(96) * 3
        raw = fence + "json" + NL
        raw = raw + json.dumps({"files": {"index.html": "<html></html>"}})
        raw = raw + NL + fence
        files, _envelope = _extract_files(raw)
        self.assertIn("index.html", files)

    def test_prose_with_no_files_is_not_a_scene(self):
        files, _envelope = _extract_files("I am afraid I cannot do that.")
        self.assertIsNone(files)


class RetryTests(unittest.TestCase):
    """The second attempt has to be told what went wrong."""

    def test_the_second_attempt_says_the_answer_could_not_be_read(self):
        prompts = []
        good = json.dumps({"title": "A reactor",
                           "files": {"index.html": GOOD_PAGE}})
        answers = ["I am afraid I cannot do that.", good]

        def generate(prompt):
            prompts.append(prompt)
            return answers[len(prompts) - 1]

        with tempfile.TemporaryDirectory() as folder:
            store = ProjectStore(root=folder)
            result = generator.generate_project(
                "a nuclear reactor", choose_engine("a nuclear reactor"),
                generate=generate, attempts=2, store=store)
        self.assertEqual(len(prompts), 2)
        self.assertIn("COULD NOT BE READ", prompts[1])
        self.assertIn("index.html", result.files)


class RepairRoutingTests(unittest.TestCase):
    """The second chance is asked of the model that wrote the scene."""

    def test_the_repair_is_asked_of_the_service_with_the_picture(self):
        seen = {}

        def fake_call(contents, **kwargs):
            seen.update(kwargs)
            if isinstance(contents, list):
                seen["had_picture"] = True
            return FakeReply("the fixed files")

        with _slot(), _answers(fake_call):
            answer = _ask_with_picture("fix it", bytes([255, 216, 255]))
        self.assertEqual(answer, "the fixed files")
        self.assertEqual(seen.get("provider"), NVIDIA)
        self.assertTrue(seen.get("had_picture"))


class RecordTests(unittest.TestCase):
    """The record of who wrote the scene, and where it is shown."""

    def test_the_project_records_who_wrote_it(self):
        answer = json.dumps({"title": "A reactor",
                           "files": {"index.html": GOOD_PAGE}})
        with _slot(), _model(), _answers(
                lambda contents, **kwargs: FakeReply(answer)):
            with tempfile.TemporaryDirectory() as folder:
                store = ProjectStore(root=folder)
                result = generator.generate_project(
                    "a nuclear reactor", choose_engine("a nuclear reactor"),
                    store=store)
        self.assertIn("NVIDIA NIM", result.project.meta["writer"])

    def test_the_runtime_carries_the_writer(self):
        from core.visualization.runtime import RuntimeState
        self.assertEqual(RuntimeState().writer, "")

    def test_the_hud_shows_the_writer(self):
        panel = (Path(__file__).resolve().parent.parent
                / "gui" / "visualization_panel.py")
        self.assertIn("writer", panel.read_text(encoding="utf-8"))


class NvidiaNimTests(unittest.TestCase):
    """NVIDIA hosted models, in the catalogue the panel reads."""

    def test_nvidia_nim_is_offered(self):
        from providers.llm_openai import CATALOG
        entry = next((row for row in CATALOG
                      if row.get("id") == "nvidia"), None)
        self.assertIsNotNone(entry, "NVIDIA NIM is not in the catalogue")
        self.assertEqual(entry["label"], "NVIDIA NIM")
        self.assertFalse(entry["local"])
        self.assertEqual(entry["values"]["base_url"],
                         "https://integrate.api.nvidia.com/v1")
        self.assertTrue(entry["values"].get("model"))

    def test_the_service_needs_a_key(self):
        from providers import registry
        self.assertIn("API key", registry.missing_fields(NVIDIA, {}))


class MockService:
    """A service that speaks the protocol, standing in for a hosted one.

    It is a real HTTP server on the loopback address, so the whole path
    is exercised over a socket: the provider client, the request, the
    response and the reading of the answer. What is mocked is the
    service itself - not the plumbing around it.
    """

    def __init__(self, answer: str):
        self.answer = answer
        self.calls: list = []
        self.server = HTTPServer(("127.0.0.1", 0), self._handler())
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever,
                                          daemon=True)
        self.thread.start()

    def _handler(self):
        answer = self.answer
        calls = self.calls

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):               # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                calls.append(self.rfile.read(length))
                body = json.dumps({"choices": [{"message": {
                    "role": "assistant", "content": answer}}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                return

        return Handler

    def base_url(self) -> str:
        return "http://127.0.0.1:" + str(self.port) + "/v1"

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class LivePathTests(unittest.TestCase):
    """The whole path, over a socket, to a service that speaks it."""

    def setUp(self):
        self.answer = json.dumps({"title": "A reactor",
                                  "notes": "written by the service",
                                  "files": {"index.html": GOOD_PAGE,
                                            "main.js": "// nothing"}});
        self.service = MockService(self.answer)

    def tearDown(self):
        self.service.close()

    def _provider(self):
        return "openai_compat@mock"

    def _settings(self):
        return {"base_url": self.service.base_url(),
                "model": "mock-model",
                "api_key": "mock-key"}

    def test_the_service_is_asked_over_http(self):
        with patch("memory.config_manager.get_coding_provider",
                   return_value=self._provider()), patch(
                "memory.config_manager.get_provider_config",
                side_effect=lambda pid: self._settings()):
            answer = _default_generate("write me a nuclear reactor")
        self.assertIn("index.html", answer)
        self.assertTrue(self.service.calls, "the service was never asked")
        self.assertIn(b"nuclear reactor", self.service.calls[0])

    def test_the_scene_is_written_by_the_service(self):
        with patch("memory.config_manager.get_coding_provider",
                   return_value=self._provider()), patch(
                "memory.config_manager.get_provider_config",
                side_effect=lambda pid: self._settings()):
            with tempfile.TemporaryDirectory() as folder:
                store = ProjectStore(root=folder)
                result = generator.generate_project(
                    "a nuclear reactor",
                    choose_engine("a nuclear reactor"), store=store)
        self.assertIn("index.html", result.files)
        self.assertEqual(result.notes, "written by the service")
        self.assertTrue(self.service.calls, "the service was never asked")


if __name__ == "__main__":
    unittest.main()