from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from core.action_loader import discover_actions
from core.obsidian import (
    ObsidianClient,
    ObsidianError,
    ObsidianKnowledgeService,
)
from core.obsidian.bridge import KIDE_PROVENANCE, ObsidianMemoryBridge
from core.obsidian.client import ObsidianClient as Client


class _MockTransport(httpx.BaseTransport):
    def __init__(self, handler):
        super().__init__()
        self.handler = handler
        self.requests = []

    def handle_request(self, request):
        self.requests.append(request)
        return self.handler(request)


class ObsidianClientTests(unittest.TestCase):
    def test_rejects_non_loopback_hosts(self):
        with self.assertRaises(ObsidianError):
            ObsidianClient("https://example.com:27124", "secret")

    def test_requires_api_key(self):
        client = ObsidianClient(
            "https://127.0.0.1:27124",
            "",
            transport=_MockTransport(lambda request: httpx.Response(200, text="ok")),
        )
        with self.assertRaisesRegex(ObsidianError, "API key"):
            client.status()
        client.close()

    def test_authenticated_read_and_search(self):
        def handler(request):
            if request.url.path.startswith("/vault/"):
                return httpx.Response(200, text="# Test\n[[Related]]")
            if request.url.path.startswith("/search/simple"):
                return httpx.Response(200, json=[{"filename": "Test.md", "matches": ["Test"]}])
            return httpx.Response(200, json={"status": "ok"})

        transport = _MockTransport(handler)
        client = ObsidianClient(
            "https://127.0.0.1:27124",
            "test-key",
            transport=transport,
        )
        self.assertIn("Test", client.read_note("Test"))
        with self.assertRaises(ObsidianError):
            client.read_note("../../outside.md")
        rows = client.search("test")
        self.assertEqual(rows[0]["filename"], "Test.md")
        auth = transport.requests[-1].headers.get("authorization")
        self.assertEqual(auth, "Bearer test-key")
        client.close()

    def test_authentication_failure_is_structured(self):
        transport = _MockTransport(
            lambda request: httpx.Response(401, json={"error": "Unauthorized"})
        )
        client = ObsidianClient(
            "https://127.0.0.1:27124", "bad-key", transport=transport
        )
        with self.assertRaisesRegex(ObsidianError, "authentication"):
            client.status()
        client.close()

    def test_unavailable_obsidian_is_not_silent(self):
        def unavailable(request):
            raise httpx.ConnectError("closed", request=request)

        transport = _MockTransport(unavailable)
        client = ObsidianClient(
            "https://127.0.0.1:27124", "test-key", transport=transport
        )
        with self.assertRaisesRegex(ObsidianError, "unavailable"):
            client.status()
        client.close()


class ObsidianKnowledgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.vault = root / "Vault"
        self.vault.mkdir()
        transport = _MockTransport(
            lambda request: httpx.Response(
                200,
                text=request.content.decode("utf-8") if request.content else "",
                json=[] if request.url.path.startswith("/search") else None,
            )
        )
        self.client = ObsidianClient(
            "https://127.0.0.1:27124", "test-key", transport=transport
        )
        self.service = ObsidianKnowledgeService(
            self.client,
            vault_path=self.vault,
            index_path=root / "obsidian.sqlite3",
        )

    def tearDown(self):
        self.service.close()
        self.client.close()
        self.temp.cleanup()

    def test_create_index_search_and_tags(self):
        result = self.service.create_note(
            "JARVIS-KNOWLEDGE/02-KNOWLEDGE/Technology/Engine",
            "---\ntags:\n  - engine\n  - architecture\n---\n\n# Engine\n\n[[Mark-LVIII]]",
        )
        path = result["path"]
        self.assertEqual(path, "JARVIS-KNOWLEDGE/02-KNOWLEDGE/Technology/Engine.md")
        self.service.incremental_index()
        rows = self.service.search("engine", limit=10)
        self.assertTrue(any(row["path"] == path for row in rows))
        note = self.service.read_note(path)
        self.assertIn("architecture", self.service.tags(note))
        self.assertIn("Mark-LVIII", self.service.outgoing_links(note))

    def test_duplicate_prevention_and_backlinks(self):
        self.service.create_note("JARVIS-KNOWLEDGE/Projects/Mark-LVIII", "# Mark-LVIII")
        candidates = self.service.duplicate_candidates("Mark-LVIII")
        self.assertEqual(candidates[0]["reason"], "same title")
        self.service.create_note("JARVIS-KNOWLEDGE/Notes/Decision", "Uses [[Mark-LVIII]]")
        related = self.service.find_related("JARVIS-KNOWLEDGE/Projects/Mark-LVIII")
        self.assertIn("JARVIS-KNOWLEDGE/Notes/Decision.md", [
            row["path"] for row in related
        ])

    def test_path_traversal_is_refused(self):
        with self.assertRaises(ObsidianError):
            self.service.create_note("../../outside", "unsafe")


class ObsidianMemoryBridgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.vault = root / "Vault"
        self.vault.mkdir()
        import memory.memory_manager as memory_manager
        self.memory_patch = patch.object(
            memory_manager, "MEMORY_PATH", root / "long_term.json"
        )
        self.memory_patch.start()
        transport = _MockTransport(lambda request: httpx.Response(200, text=""))
        self.client = ObsidianClient(
            "https://127.0.0.1:27124", "test-key", transport=transport
        )
        self.service = ObsidianKnowledgeService(
            self.client, vault_path=self.vault, index_path=root / "index.sqlite3"
        )
        self.bridge = ObsidianMemoryBridge(self.service)

    def tearDown(self):
        self.service.close()
        self.client.close()
        self.memory_patch.stop()
        self.temp.cleanup()

    def test_kide_provenance_is_preserved(self):
        result = self.bridge.remember(
            title="Architecture Decision",
            content="Use the prepared engine scene.",
            category="projects",
            provenance="Derived",
            confidence=0.65,
            source="conversation",
        )
        self.assertEqual(result["provenance"], "Derived")
        note = self.service.read_note(result["path"])
        self.assertIn("provenance: Derived", note)
        self.assertIn("confidence: 0.65", note)

    def test_predictions_are_not_promoted_to_observed(self):
        self.assertEqual(
            self.bridge.normalize_provenance("Predicted"),
            "Predicted",
        )
        self.assertIn("Unknown", KIDE_PROVENANCE)


class ObsidianActionTests(unittest.TestCase):
    def test_obsidian_actions_are_discovered(self):
        root = Path(__file__).resolve().parent.parent
        registry = discover_actions(root / "actions", logger=lambda _message: None)
        names = registry.names()
        expected = {
            "search_knowledge",
            "read_knowledge",
            "create_knowledge_note",
            "update_knowledge_note",
            "find_related_knowledge",
            "retrieve_project_history",
            "retrieve_memory_context",
            "inspect_knowledge_relationships",
        }
        self.assertTrue(expected.issubset(names))
