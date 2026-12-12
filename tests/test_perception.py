"""
tests/test_perception.py — the sampler.

What this checks:

  * the cheap reading really is cheap: no tree walk, no OCR;
  * the diff between two readings produces the right events;
  * the sampler stops while the machine is being driven, because a presence
    that watches its own click is worse than no presence at all;
  * the event store is bounded.

unittest, like the rest of this project's tests.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import perception


class _Sampler(perception.Perception):
    """A sampler with the screen replaced by a fixed answer."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.reads = 0

    def _sample(self):
        self.reads += 1
        return perception.Snapshot(
            foreground_app="chrome.exe", foreground_title="Notepad",
            foreground_pid=42, foreground_hwnd=99,
            focused_control="Search", focused_role="edit",
            window_titles=("Notepad", "Chrome"),
            idle_seconds=1.0, owner_present=True, at=1000.0)


class DiffTests(unittest.TestCase):
    """What changed between two readings."""

    def _before(self, **kw):
        base = dict(foreground_app="chrome.exe", foreground_title="Notepad",
                    foreground_pid=42, foreground_hwnd=99,
                    focused_control="Search", window_titles=("Notepad",),
                    idle_seconds=1.0, owner_present=True, at=1000.0)
        base.update(kw)
        return perception.Snapshot(**base)

    def test_a_new_window_in_front_is_an_app_change(self):
        after = self._before(foreground_title="Chrome", foreground_pid=43)
        kinds = [e.kind for e in perception.Perception()._diff(self._before(), after)]
        self.assertIn("app_changed", kinds)

    def test_a_dialog_is_recognised_as_one(self):
        after = self._before(foreground_title="Error: something failed")
        kinds = [e.kind for e in perception.Perception()._diff(self._before(), after)]
        self.assertIn("dialog_appeared", kinds)

    def test_an_ordinary_window_is_not_a_dialog(self):
        after = self._before(foreground_title="Chapter 3 — Notes")
        kinds = [e.kind for e in perception.Perception()._diff(self._before(), after)]
        self.assertNotIn("dialog_appeared", kinds)

    def test_a_window_opening_is_an_event(self):
        after = self._before(window_titles=("Notepad", "Chrome", "Mail"))
        kinds = [e.kind for e in perception.Perception()._diff(self._before(), after)]
        self.assertIn("window_opened", kinds)

    def test_the_focus_moving_is_an_event(self):
        after = self._before(focused_control="Send")
        kinds = [e.kind for e in perception.Perception()._diff(self._before(), after)]
        self.assertIn("focus_changed", kinds)

    def test_a_secret_field_taking_focus_is_an_event(self):
        after = self._before(focused_control="Password", focused_is_secret=True)
        kinds = [e.kind for e in perception.Perception()._diff(self._before(), after)]
        self.assertIn("secret_field_focused", kinds)

    def test_idle_starting_is_an_event(self):
        after = self._before(idle_seconds=120.0)
        kinds = [e.kind for e in perception.Perception()._diff(self._before(), after)]
        self.assertIn("idle_started", kinds)

    def test_the_owner_leaving_is_an_event(self):
        after = self._before(owner_present=False)
        kinds = [e.kind for e in perception.Perception()._diff(self._before(), after)]
        self.assertIn("owner_left", kinds)

    def test_nothing_changed_means_no_events(self):
        kinds = perception.Perception()._diff(self._before(), self._before())
        self.assertEqual([], kinds)


class CheapReadTests(unittest.TestCase):
    """The fast path reads the cheap facts and nothing else."""

    def test_the_fast_path_does_not_read_the_tree(self):
        sampler = perception.Perception()
        with patch("core.screenview.foreground_window",
                   return_value=("chrome.exe", "Notepad", 42, 99)), \
             patch("core.screenview.all_windows",
                   return_value=[("chrome.exe", "Notepad")]), \
             patch("core.screenview.focused_control_info",
                   return_value=("Search", "edit", False, 42)), \
             patch("core.agency.look", side_effect=AssertionError(
                 "the fast path must not read the tree")):
            snap = sampler._sample()
        self.assertEqual("chrome.exe", snap.foreground_app)
        self.assertEqual("Notepad", snap.foreground_title)
        self.assertFalse(snap.focused_is_secret)

    def test_a_secret_field_is_noted_as_secret(self):
        sampler = perception.Perception()
        with patch("core.screenview.foreground_window",
                   return_value=("chrome.exe", "Login", 42, 99)), \
             patch("core.screenview.all_windows", return_value=[]), \
             patch("core.screenview.focused_control_info",
                   return_value=("Password", "edit", True, 42)):
            snap = sampler._sample()
        self.assertTrue(snap.focused_is_secret)

    def test_a_failed_read_produces_an_empty_snapshot(self):
        sampler = perception.Perception()
        with patch("core.screenview.foreground_window",
                   side_effect=RuntimeError("no screen")):
            snap = sampler._sample()
        self.assertEqual("", snap.foreground_app)


class PauseTests(unittest.TestCase):
    """The sampler must not watch the machine it is changing."""

    def test_it_pauses_while_the_screen_is_being_driven(self):
        sampler = perception.Perception()
        with patch("core.screenview.foreground_window",
                   return_value=("chrome.exe", "Notepad", 1, 1)):
            self.assertFalse(sampler._paused_now())
            sampler.set_driving(True)
            self.assertTrue(sampler._paused_now())
            sampler.set_driving(False)
            self.assertFalse(sampler._paused_now())

    def test_it_pauses_while_the_assistant_is_speaking(self):
        sampler = perception.Perception()
        with patch("core.screenview.foreground_window",
                   return_value=("chrome.exe", "Notepad", 1, 1)):
            sampler.set_speaking(True)
            self.assertTrue(sampler._paused_now())

    def test_it_pauses_on_the_lock_screen(self):
        sampler = perception.Perception()
        with patch("core.screenview.foreground_window",
                   return_value=("lockapp.exe", "Lock", 1, 1)):
            self.assertTrue(sampler._paused_now())


class StoreTests(unittest.TestCase):
    """The event store is bounded and survives a restart."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Path(self.tmp.name) / "perception.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_events_are_written_and_read_back(self):
        import time
        now = time.time()
        sampler = perception.Perception(store_path=self.store)
        sampler._publish(perception.Event("app_changed", now, {"to": "Chrome"}))
        again = perception.Perception(store_path=self.store)
        rows = again.load()
        self.assertEqual(1, len(rows))
        self.assertEqual("app_changed", rows[0].kind)

    def test_the_store_is_bounded(self):
        import time
        now = time.time()
        sampler = perception.Perception(store_path=self.store)
        for i in range(perception.MAX_EVENTS + 50):
            sampler._publish(perception.Event("focus_changed", now + i, {}))
        self.assertLessEqual(len(sampler.events(1000)), perception.MAX_EVENTS)

    def test_a_listener_is_told_about_an_event(self):
        sampler = perception.Perception(store_path=self.store)
        seen = []
        off = sampler.subscribe(lambda e: seen.append(e.kind))
        sampler._publish(perception.Event("app_changed", 1000.0, {}))
        off()
        sampler._publish(perception.Event("app_changed", 1001.0, {}))
        self.assertEqual(["app_changed"], seen)


if __name__ == "__main__":
    unittest.main()
