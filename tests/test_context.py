"""
tests/test_context.py — the world model, and the referents it resolves.

"Open my physics project and continue where we left off" is unanswerable
without a state that is not in the transcript. This module is that state, and
these tests are about the two things it has to get right:

  * It never invents. A referent that resolves to two things is NOT resolved,
    because guessing between them is how the assistant opens the wrong
    folder and says it opened the right one.
  * It stays small and bounded. The recency file is a note of WHERE things
    are, not a copy of what is in them.

unittest, like the rest of this project's tests.
"""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import context


class RecencyTests(unittest.TestCase):
    """What was touched, and what is forgotten."""

    def setUp(self):
        # A private store for this test, so the run leaves nothing behind
        # and reads nothing the user has.
        self._tmp = tempfile.TemporaryDirectory()
        self._path = Path(self._tmp.name) / "context.json"
        patcher = patch.object(context, "CONTEXT_PATH", self._path)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)
        context._state = None

    def test_a_touched_path_is_remembered(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "physics")
            context.note_touched(path)
            rows = context.recent_files()
            self.assertTrue(any(r["path"] == path for r in rows))

    def test_the_newest_is_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = str(Path(tmp) / "a")
            b = str(Path(tmp) / "b")
            context.note_touched(a)
            context.note_touched(b)
            rows = context.recent_files()
            self.assertEqual(b, rows[0]["path"])

    def test_touching_the_same_path_again_moves_it_up(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = str(Path(tmp) / "a")
            b = str(Path(tmp) / "b")
            context.note_touched(a)
            context.note_touched(b)
            context.note_touched(a)
            rows = context.recent_files()
            self.assertEqual(a, rows[0]["path"])
            self.assertEqual(1, len([r for r in rows if r["path"] == a]))

    def test_a_relative_path_is_not_remembered(self):
        # A relative path means nothing without a working directory, and
        # guessing one would put the wrong folder in the model.
        context.note_touched("relative/path.txt")
        self.assertEqual([], context.recent_files())

    def test_an_empty_path_is_not_remembered(self):
        context.note_touched("")
        self.assertEqual([], context.recent_files())

    def test_the_list_is_bounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            for i in range(40):
                context.note_touched(str(Path(tmp) / f"f{i}"))
            self.assertLessEqual(len(context.recent_files()), context.MAX_RECENT)

    def test_a_path_can_be_forgotten(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "gone")
            context.note_touched(path)
            context.forget(path)
            self.assertFalse(any(r["path"] == path for r in context.recent_files()))

    def test_the_store_keeps_no_content(self):
        # The file records WHERE, never WHAT. A note of the user's documents
        # would be a copy of them.
        with tempfile.TemporaryDirectory() as tmp:
            context.note_touched(str(Path(tmp) / "x"))
            state = context._load()
            blob = json.dumps(state)
            self.assertNotIn("value", blob)
            self.assertNotIn("content", blob)


class ResolveTests(unittest.TestCase):
    """What a described thing probably is."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._path = Path(self._tmp.name) / "context.json"
        patcher = patch.object(context, "CONTEXT_PATH", self._path)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)
        context._state = None

    def test_nothing_resolves_when_nothing_is_known(self):
        result = context.resolve("the physics project")
        self.assertFalse(result["found"])
        self.assertEqual("", result["best"])

    def test_one_candidate_resolves(self):
        with tempfile.TemporaryDirectory() as tmp:
            context.note_touched(str(Path(tmp) / "physics"))
            result = context.resolve("physics")
            self.assertTrue(result["found"])
            self.assertTrue(result["best"].endswith("physics"))

    def test_two_candidates_do_not_resolve(self):
        with tempfile.TemporaryDirectory() as tmp:
            context.note_touched(str(Path(tmp) / "physics-notes"))
            context.note_touched(str(Path(tmp) / "chemistry-notes"))
            result = context.resolve("notes")
            self.assertFalse(result["found"])
            self.assertEqual(2, len(result["candidates"]))

    def test_a_clear_winner_resolves(self):
        with tempfile.TemporaryDirectory() as tmp:
            context.note_touched(str(Path(tmp) / "physics"))
            context.note_touched(str(Path(tmp) / "physics-report"))
            result = context.resolve("physics")
            self.assertTrue(result["found"])


class SituationTests(unittest.TestCase):
    """The lines the model sees."""

    def test_the_facts_are_non_empty_strings(self):
        with patch("core.context.foreground", return_value={"app": "", "title": "", "pid": 0}), \
             patch("core.context.open_windows", return_value=[]):
            facts = context.facts()
        for fact in facts:
            self.assertIsInstance(fact, str)
            self.assertTrue(fact.strip())

    def test_the_foreground_is_described(self):
        with patch("core.context.foreground",
                   return_value={"app": "chrome", "title": "Docs", "pid": 1}), \
             patch("core.context.open_windows", return_value=[]):
            facts = context.facts()
        self.assertTrue(any("chrome" in f for f in facts))

    def test_registering_joins_the_facts_into_one_line(self):
        # core/situation.py's contract is one string per source.
        with patch("core.context.facts", return_value=["one", "two"]):
            context.register("context_test")
            from core import situation
            lines = situation.lines()
        situation.unregister("context_test")
        self.assertTrue(any("one" in line and "two" in line for line in lines))

    def test_a_failing_source_does_not_break_the_others(self):
        from core import situation

        def broken():
            raise RuntimeError("boom")

        situation.register("broken_test", broken)
        situation.register("good_test", lambda: "still here")
        try:
            lines = situation.lines()
        finally:
            situation.unregister("broken_test")
            situation.unregister("good_test")
        self.assertTrue(any("still here" in line for line in lines))


class FileWiringTests(unittest.TestCase):
    """The file actions feed the recency store.

    Without this the store stays empty in real use, the resolver never finds
    a candidate, and "the physics project" has no referent at all - which is
    the whole reason the store exists.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._path = Path(self._tmp.name) / "context.json"
        patcher = patch.object(context, "CONTEXT_PATH", self._path)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)
        context._state = None

    def test_writing_a_file_notes_it_and_its_folder(self):
        from actions import file_controller as fc
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(fc, "_SAFE_ROOTS", [root]):
                fc.write_file(str(root), name="physics.md", content="hello")
            paths = [r["path"] for r in context.recent_files()]
            folder = str(root.resolve())
        self.assertTrue(any(p.endswith("physics.md") for p in paths))
        self.assertIn(folder, paths)

    def test_reading_a_file_notes_it(self):
        from actions import file_controller as fc
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "notes.md").write_text("hello", encoding="utf-8")
            with patch.object(fc, "_SAFE_ROOTS", [root]):
                fc.read_file(str(root), name="notes.md")
            paths = [r["path"] for r in context.recent_files()]
        self.assertTrue(any(p.endswith("notes.md") for p in paths))

    def test_a_description_resolves_to_the_path(self):
        from actions import file_controller as fc
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "physics").mkdir()
            fc._note_touched(root / "physics", kind="folder")
            answer = fc.resolve_reference("physics")
        self.assertIn("physics", answer)
        self.assertNotIn("more than one thing", answer)

    def test_two_plausible_answers_are_a_question(self):
        from actions import file_controller as fc
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fc._note_touched(root / "physics-notes")
            fc._note_touched(root / "chemistry-notes")
            answer = fc.resolve_reference("notes")
        self.assertIn("more than one thing", answer)

    def test_nothing_known_is_said_plainly(self):
        from actions import file_controller as fc
        answer = fc.resolve_reference("the physics project")
        self.assertIn("Nothing I have touched recently", answer)

    def test_the_tool_dispatches_resolve(self):
        from actions import file_controller as fc
        answer = fc.file_controller({"action": "resolve", "name": "nothing-here-xyz"})
        self.assertIn("Nothing I have touched recently", answer)

    def test_the_tool_declares_resolve(self):
        from actions import file_controller as fc
        actions = fc.TOOL["parameters"]["properties"]["action"]["description"]
        self.assertIn("resolve", actions)


if __name__ == "__main__":
    unittest.main()
