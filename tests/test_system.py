"""
tests/test_system.py — the machine itself, and the small surfaces.

The system layer reads the machine and, with one narrow exception, changes
it. These tests check that the reads work on this machine, that the writes
are named and bounded, and that the clipboard keeps its distance from
credentials.

unittest, like the rest of this project's tests.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import clipboard, elevated, sysctl


class ReadTests(unittest.TestCase):
    """The read tier."""

    def test_the_summary_comes_back(self):
        facts = sysctl.system_summary()
        self.assertIn("os", facts)
        self.assertIn("cpu_count", facts)

    def test_the_processes_are_bounded(self):
        rows = sysctl.processes(5)
        self.assertLessEqual(len(rows), 5)

    def test_the_disks_are_read(self):
        self.assertIsInstance(sysctl.disks(), list)

    def test_the_environment_is_read(self):
        facts = sysctl.environment()
        self.assertIn("OS", facts)

    def test_every_read_op_answers(self):
        for name, fn in sysctl.READ_OPS.items():
            try:
                fn()
            except Exception as e:
                self.fail(f"{name} raised {e}")


class WriteTests(unittest.TestCase):
    """The write tier."""

    def test_the_writes_are_named(self):
        self.assertIn("service.restart", sysctl.WRITE_OPS)
        self.assertIn("task.enable", sysctl.WRITE_OPS)

    def test_an_unknown_operation_is_refused(self):
        ok, why = sysctl.run_write("rm -rf", {})
        self.assertFalse(ok)
        self.assertIn("not an operation", why)

    def test_a_write_that_cannot_happen_says_so(self):
        ok, why = sysctl.run_write("service.restart", {"name": ""})
        self.assertFalse(ok)


class ElevatedTests(unittest.TestCase):
    """The helper is reachable, or it is not."""

    def test_the_helper_does_what_it_says_and_nothing_else(self):
        from tools import elevated_helper
        ok, why = elevated_helper.perform("run a shell command", {})
        self.assertFalse(ok)
        self.assertIn("not an operation", why)

    def test_the_client_refuses_an_unknown_operation(self):
        ok, why = elevated.request("type into an admin shell", {})
        self.assertFalse(ok)
        self.assertIn("not an operation", why)

    def test_the_pipe_name_carries_the_session(self):
        self.assertIn(elevated.token(), elevated.pipe_name())

    def test_availability_is_a_fact_not_a_crash(self):
        ok, why = elevated.available()
        self.assertIsInstance(ok, bool)
        self.assertIsInstance(why, str)


class ClipboardTests(unittest.TestCase):
    """The clipboard keeps its distance from credentials."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Path(self.tmp.name) / "clipboard.json"
        patcher = patch.object(clipboard, "STORE_PATH", self.store)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)

    def test_a_credential_is_recognised(self):
        self.assertTrue(clipboard.looks_secret("my password is hunter2"))
        self.assertTrue(clipboard.looks_secret("otp 482913"))

    def test_ordinary_text_is_not(self):
        self.assertFalse(clipboard.looks_secret("the shopping list"))

    def test_a_credential_is_not_kept(self):
        clipboard.remember("password: hunter2")
        self.assertEqual([], clipboard.history())

    def test_ordinary_text_is_kept(self):
        clipboard.remember("the shopping list")
        rows = clipboard.history()
        self.assertEqual(1, len(rows))
        self.assertEqual("the shopping list", rows[0]["text"])

    def test_the_history_is_bounded(self):
        for i in range(clipboard.MAX_HISTORY + 20):
            clipboard.remember(f"item {i}")
        self.assertLessEqual(len(clipboard.history(100)), clipboard.MAX_HISTORY)

    def test_a_secret_write_is_not_remembered(self):
        with patch.object(clipboard, "_pyperclip", return_value=type(
                "C", (), {"copy": staticmethod(lambda text: None),
                          "paste": staticmethod(lambda: "")})()):
            self.assertTrue(clipboard.write("hunter2", secret=True))
        self.assertEqual([], clipboard.history())


if __name__ == "__main__":
    unittest.main()
