"""
tests/test_safety.py — the floor, and it is a floor.

Every rule here is one the plan calls unconditional: no typing into a secret
field, no acting on the assistant's own window, no destruction without a
confirmation the user gave. These tests exist because a rule that is only
written down is a rule that gets edited by accident, and because the whole
autonomy policy rests on these three being the things that never bend.

unittest, like the rest of this project's tests (see tests/test_obsidian.py).
"""
from __future__ import annotations

import unittest
from unittest.mock import patch

from core import safety
from core.screenview import Element


def _element(eid=1, role="button", name="Send", **kw) -> Element:
    return Element(eid, role, name, kw.pop("value", ""),
                   kw.pop("left", 10), kw.pop("top", 10),
                   kw.pop("width", 60), kw.pop("height", 20), **kw)


class SecretFieldTests(unittest.TestCase):
    """Rule 1 — a secret is typed only from the vault, into its own target."""

    def test_a_protected_field_is_refused(self):
        el = _element(role="edit", name="Password", protected=True)
        allowed, reason = safety.check_typing(el, "type")
        self.assertFalse(allowed)
        self.assertIn("vault", reason)

    def test_the_vault_may_fill_its_own_target(self):
        el = _element(role="edit", name="Password", protected=True)
        allowed, _ = safety.check_secret_fill(el, from_vault=True,
                                              binding_matched=True)
        self.assertTrue(allowed)

    def test_a_look_alike_target_is_refused(self):
        # The binding did not match: nothing is typed, and the reason says so.
        el = _element(role="edit", name="Password", protected=True)
        allowed, reason = safety.check_secret_fill(el, from_vault=True,
                                                   binding_matched=False)
        self.assertFalse(allowed)
        self.assertIn("belongs to", reason)

    def test_a_value_from_nowhere_is_refused(self):
        # Not from the vault: a password that reached a model's context is
        # refused, whatever the target looks like.
        el = _element(role="edit", name="Password", protected=True)
        allowed, reason = safety.check_secret_fill(el, from_vault=False,
                                                   binding_matched=True)
        self.assertFalse(allowed)
        self.assertIn("vault", reason)

    def test_an_ordinary_field_needs_no_vault(self):
        el = _element(role="edit", name="Search")
        allowed, _ = safety.check_secret_fill(el, from_vault=False,
                                              binding_matched=False)
        self.assertTrue(allowed)

    def test_an_ordinary_field_is_allowed(self):
        el = _element(role="edit", name="Search")
        allowed, _ = safety.check_typing(el, "type")
        self.assertTrue(allowed)

    def test_no_target_is_allowed(self):
        # Nothing to type into is not the same as a secret field.
        allowed, _ = safety.check_typing(None, "type")
        self.assertTrue(allowed)

    def test_an_object_with_no_protected_attribute_is_not_a_secret(self):
        # A check that cannot read the field must not assume the worst: that
        # would refuse every control it did not recognise.
        class Bare:
            pass
        self.assertFalse(safety.is_protected(Bare()))
        self.assertTrue(safety.check_typing(Bare(), "type")[0])

    def test_the_refusal_is_recorded(self):
        safety.clear_refusals()
        safety.check_typing(_element(role="edit", protected=True), "type")
        self.assertTrue(any(r["rule"] == "secret-field" for r in safety.refusals()))


class OwnWindowTests(unittest.TestCase):
    """Rule 2 — never act on the assistant's own window."""

    def test_a_target_on_our_own_window_is_refused(self):
        el = _element()
        with patch("core.screenview.window_pid_at", return_value=4242), \
             patch("core.screenview.is_own_pid", return_value=True):
            allowed, reason = safety.check_target(el, "click")
        self.assertFalse(allowed)
        self.assertIn("own window", reason)

    def test_a_target_on_another_window_is_allowed(self):
        el = _element()
        with patch("core.screenview.window_pid_at", return_value=99), \
             patch("core.screenview.is_own_pid", return_value=False), \
             patch("core.screenview.foreground_pid", return_value=99):
            allowed, _ = safety.check_target(el, "click")
        self.assertTrue(allowed)

    def test_our_own_foreground_is_enough_to_refuse(self):
        el = _element()
        # Only the foreground pid is ours; the point under the target is not.
        with patch("core.screenview.window_pid_at", return_value=99), \
             patch("core.screenview.is_own_pid", side_effect=lambda p: p == 4242), \
             patch("core.screenview.foreground_pid", return_value=4242):
            allowed, reason = safety.check_target(el, "click")
        self.assertFalse(allowed)
        self.assertIn("own window", reason)


class DestructionTests(unittest.TestCase):
    """Rule 3 — never destroy without a confirmation."""

    def test_deletion_needs_confirmation(self):
        self.assertTrue(safety.needs_confirmation("delete"))
        self.assertTrue(safety.needs_confirmation("delete_file"))

    def test_an_ordinary_action_does_not(self):
        self.assertFalse(safety.needs_confirmation("click"))
        self.assertFalse(safety.needs_confirmation("type"))

    def test_a_deletion_with_no_gate_is_refused(self):
        allowed, reason = safety.permit("delete")
        self.assertFalse(allowed)
        self.assertIn("nothing was done", reason)

    def test_a_deletion_with_a_gate_is_allowed_and_the_gate_runs(self):
        called = []
        allowed, _ = safety.permit("delete", confirm=lambda: called.append(True))
        self.assertTrue(allowed)
        self.assertEqual(1, len(called))

    def test_a_gate_that_raises_refuses_rather_than_acting(self):
        def broken():
            raise RuntimeError("the HUD is gone")
        allowed, reason = safety.permit("delete", confirm=broken)
        self.assertFalse(allowed)
        self.assertIn("nothing was done", reason)

    def test_destructive_overrides_the_name(self):
        # An action whose name does not say "delete" can still be
        # irreversible, and the caller says so.
        self.assertTrue(safety.needs_confirmation("replace", destructive=True))

    def test_an_ordinary_action_runs_without_a_gate(self):
        allowed, _ = safety.permit("click", _element())
        self.assertTrue(allowed)


class PermitTests(unittest.TestCase):
    def test_the_floor_is_checked_before_the_gate(self):
        # A secret field is refused even when a confirmation is offered:
        # confirming a password is not how a password gets typed.
        el = _element(role="edit", protected=True)
        allowed, reason = safety.permit("type", el, confirm=lambda: None)
        self.assertFalse(allowed)
        self.assertIn("secret field", reason)

    def test_there_is_no_switch(self):
        # The point of the module: no argument turns a rule off.
        import inspect
        params = inspect.signature(safety.permit).parameters
        self.assertNotIn("override", params)
        self.assertNotIn("force", params)
        self.assertNotIn("trusted", params)

    def test_the_summary_names_the_rules(self):
        summary = safety.floor_summary()
        self.assertEqual(4, len(summary))
        self.assertTrue(any("vault" in s for s in summary))
        self.assertTrue(any("own window" in s for s in summary))
        self.assertTrue(any("consent screen" in s for s in summary))
        self.assertTrue(any("destroy" in s for s in summary))


class SecureDesktopTests(unittest.TestCase):
    """The consent screen is never touched."""

    class _Win:
        """A stand-in for a window's facts."""

        def __init__(self, window_class="", process=""):
            self.window_class = window_class
            self.process = process
            self.label = "Yes"
            self.rect = (10, 10, 60, 20)

    def test_a_consent_window_is_refused(self):
        allowed, reason = safety.check_target(
            self._Win(window_class="CredentialUIXWrd"), "click")
        self.assertFalse(allowed)
        self.assertIn("consent screen", reason)

    def test_the_consent_process_is_refused(self):
        allowed, _ = safety.check_target(self._Win(process="consent.exe"), "click")
        self.assertFalse(allowed)

    def test_an_ordinary_window_is_not(self):
        allowed, _ = safety.check_target(
            self._Win(window_class="Button", process="notepad.exe"), "click")
        self.assertTrue(allowed)


class ProtectedPathTests(unittest.TestCase):
    """The files that govern the assistant are not writable by it."""

    def test_the_safety_code_is_protected(self):
        self.assertTrue(safety.is_protected_path("core/safety.py"))
        self.assertTrue(safety.is_protected_path("core/autonomy.py"))

    def test_the_memory_directory_is_protected(self):
        self.assertTrue(safety.is_protected_path("memory/audit.jsonl"))
        self.assertTrue(safety.is_protected_path("memory/secrets.json"))

    def test_the_user_keys_are_protected(self):
        self.assertTrue(safety.is_protected_path("config/api_keys.json"))

    def test_an_ordinary_file_is_not(self):
        self.assertFalse(safety.is_protected_path("readme.md"))
        self.assertFalse(safety.is_protected_path("notes/todo.txt"))


if __name__ == "__main__":
    unittest.main()
