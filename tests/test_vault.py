"""
tests/test_vault.py — the secrets vault.

The rules that matter, and that are tested here:

  * a secret is stored encrypted, and the plain value is nowhere in the file;
  * a secret fills only where its binding matches exactly;
  * a secret with no binding is never typed on its own;
  * a look-alike window gets nothing.

unittest, like the rest of this project's tests.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import secrets_vault


class VaultTests(unittest.TestCase):
    """A private store, so a test run leaves nothing behind."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Path(self.tmp.name) / "secrets.json"
        patcher = patch.object(secrets_vault, "STORE_PATH", self.store)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)

    def test_a_secret_comes_back(self):
        self.assertTrue(secrets_vault.remember("bank", "hunter2",
                                               process="chrome.exe"))
        self.assertEqual("hunter2", secrets_vault.recall("bank"))

    def test_the_stored_value_is_not_in_the_file(self):
        secrets_vault.remember("bank", "hunter2", process="chrome.exe")
        blob = self.store.read_text(encoding="utf-8")
        self.assertNotIn("hunter2", blob)

    def test_an_unknown_label_is_nothing(self):
        self.assertIsNone(secrets_vault.recall("nothing here"))
        self.assertFalse(secrets_vault.remember("", "x"))

    def test_a_secret_can_be_forgotten(self):
        secrets_vault.remember("bank", "hunter2", process="chrome.exe")
        self.assertTrue(secrets_vault.forget("bank"))
        self.assertIsNone(secrets_vault.recall("bank"))


class BindingTests(unittest.TestCase):
    """A secret belongs to a place, not to a shape of field."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Path(self.tmp.name) / "secrets.json"
        patcher = patch.object(secrets_vault, "STORE_PATH", self.store)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)

    def test_the_same_program_matches(self):
        secrets_vault.remember("bank", "hunter2", process="chrome.exe")
        self.assertEqual("bank", secrets_vault.match(process="chrome.exe"))

    def test_another_program_does_not(self):
        secrets_vault.remember("bank", "hunter2", process="chrome.exe")
        self.assertIsNone(secrets_vault.match(process="firefox.exe"))

    def test_the_executable_suffix_does_not_matter(self):
        secrets_vault.remember("bank", "hunter2", process="chrome.exe")
        self.assertEqual("bank", secrets_vault.match(process="chrome"))

    def test_an_unbound_secret_never_matches(self):
        secrets_vault.remember("bank", "hunter2")
        self.assertIsNone(secrets_vault.match(process="chrome.exe"))

    def test_an_origin_must_match_exactly(self):
        secrets_vault.remember("bank", "hunter2", process="chrome.exe",
                               origin="https://bank.example.com")
        self.assertEqual("bank", secrets_vault.match(
            process="chrome.exe", origin="https://bank.example.com"))
        self.assertIsNone(secrets_vault.match(
            process="chrome.exe", origin="https://bank.example.co"))

    def test_an_unknown_origin_is_not_a_match(self):
        secrets_vault.remember("bank", "hunter2", process="chrome.exe",
                               origin="https://bank.example.com")
        self.assertIsNone(secrets_vault.match(process="chrome.exe", origin=""))

    def test_a_window_class_is_part_of_the_binding(self):
        secrets_vault.remember("bank", "hunter2", process="chrome.exe",
                               window_class="Chrome_WidgetWin_1")
        self.assertEqual("bank", secrets_vault.match(
            process="chrome.exe", window_class="Chrome_WidgetWin_1"))
        self.assertIsNone(secrets_vault.match(
            process="chrome.exe", window_class="SomeOtherWindow"))


class FillTests(unittest.TestCase):
    """The fill itself."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Path(self.tmp.name) / "secrets.json"
        patcher = patch.object(secrets_vault, "STORE_PATH", self.store)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)

    def test_a_look_alike_target_types_nothing(self):
        secrets_vault.remember("bank", "hunter2", process="chrome.exe")
        typed = []
        with patch("core.screenact.type_unicode",
                   side_effect=lambda text, **kw: typed.append(text) or
                   type("A", (), {"ok": True, "error": ""})()):
            filled, why = secrets_vault.fill("bank", object(),
                                             process="firefox.exe")
        self.assertFalse(filled)
        self.assertEqual([], typed)
        self.assertIn("not the program or site", why)

    def test_an_unbound_secret_is_never_typed(self):
        secrets_vault.remember("bank", "hunter2")
        typed = []
        with patch("core.screenact.type_unicode",
                   side_effect=lambda text, **kw: typed.append(text) or
                   type("A", (), {"ok": True, "error": ""})()):
            filled, _why = secrets_vault.fill("bank", object(),
                                              process="chrome.exe")
        self.assertFalse(filled)
        self.assertEqual([], typed)

    def test_the_matching_target_is_filled(self):
        secrets_vault.remember("bank", "hunter2", process="chrome.exe")
        typed = []
        with patch("core.screenact.type_unicode",
                   side_effect=lambda text, **kw: typed.append(text) or
                   type("A", (), {"ok": True, "error": ""})()):
            filled, _why = secrets_vault.fill("bank", object(),
                                              process="chrome.exe")
        self.assertTrue(filled)
        self.assertEqual(["hunter2"], typed)


class OriginTests(unittest.TestCase):
    """The origin of the page in front."""

    class _El:
        def __init__(self, role, name, value):
            self.role = role
            self.name = name
            self.value = value

    def test_the_address_bar_is_read(self):
        view = type("V", (), {"elements": [
            self._El("edit", "Address and search bar", "https://bank.example.com/login"),
        ]})()
        self.assertEqual("bank.example.com", secrets_vault.origin_hint(view))

    def test_no_address_bar_means_no_origin(self):
        view = type("V", (), {"elements": [self._El("edit", "Search", "cats")]})()
        self.assertEqual("", secrets_vault.origin_hint(view))

    def test_a_broken_view_means_no_origin(self):
        self.assertEqual("", secrets_vault.origin_hint(None))


if __name__ == "__main__":
    unittest.main()
