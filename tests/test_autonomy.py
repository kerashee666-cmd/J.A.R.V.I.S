"""
tests/test_autonomy.py — the envelope, and everything that stops an act.

The rules this file checks are the ones that decide what JARVIS may do on
its own:

  * WHICH CLASS an act belongs to (A inert, B effectful but local, C always
    confirm, D never, S secret fill);
  * WHAT STOPS it now — the kill switch, shadow mode, the cooldown, the rate
    limit, the tier gate, the recent-input guard;
  * WHAT IS WRITTEN DOWN — an audit line before the act, and no act at all
    when that write fails.

unittest, like the rest of this project's tests.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import autonomy, provenance


class _Store:
    """A private store, so a test run leaves nothing in memory/."""

    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.state = root / "autonomy.json"
        self.audit = root / "audit.jsonl"
        self.kill = root / "kill_switch.json"
        self.patches = [
            patch.object(autonomy, "STATE_PATH", self.state),
            patch.object(autonomy, "AUDIT_PATH", self.audit),
            patch.object(autonomy, "KILL_PATH", self.kill),
        ]
        for p in self.patches:
            p.start()

    def close(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()


class ClassifyTests(unittest.TestCase):
    """Which class an act belongs to."""

    def setUp(self):
        self.store = _Store()
        self.addCleanup(self.store.close)

    def test_reading_is_inert(self):
        klass, _ = autonomy.classify(autonomy.Intent(verb="focus", target="Search"))
        self.assertEqual(autonomy.A_INERT, klass)

    def test_a_trusted_app_opens_silently(self):
        klass, _ = autonomy.classify(autonomy.Intent(verb="open", app="notepad.exe"))
        self.assertEqual(autonomy.A_INERT, klass)

    def test_an_untrusted_app_asks(self):
        klass, _ = autonomy.classify(autonomy.Intent(verb="open", app="somegame.exe"))
        self.assertEqual(autonomy.C_CONFIRM, klass)

    def test_typing_into_a_transmitting_field_asks(self):
        klass, _ = autonomy.classify(autonomy.Intent(
            verb="type", target="Search", destination="transmits",
            value_source="local"))
        self.assertEqual(autonomy.C_CONFIRM, klass)

    def test_typing_into_a_local_field_does_not_ask(self):
        klass, _ = autonomy.classify(autonomy.Intent(
            verb="type", target="Editor", destination="local",
            value_source="local"))
        self.assertNotEqual(autonomy.C_CONFIRM, klass)

    def test_a_value_from_nowhere_is_refused(self):
        klass, _ = autonomy.classify(autonomy.Intent(
            verb="type", target="Editor", destination="local", value_source=""))
        self.assertEqual(autonomy.D_NEVER, klass)

    def test_persistence_and_security_weakening_always_ask(self):
        for area in ("firewall", "defender", "startup", "scheduled_task", "account"):
            klass, _ = autonomy.classify(autonomy.Intent(verb="system",
                                                          system_area=area))
            self.assertEqual(autonomy.C_CONFIRM, klass, area)

    def test_deletion_always_asks(self):
        klass, _ = autonomy.classify(autonomy.Intent(verb="delete"))
        self.assertEqual(autonomy.C_CONFIRM, klass)

    def test_the_secure_desktop_is_never_touched(self):
        klass, _ = autonomy.classify(autonomy.Intent(
            verb="click", payload={"secure_desktop": True}))
        self.assertEqual(autonomy.D_NEVER, klass)

    def test_an_ambient_elevation_is_refused(self):
        klass, _ = autonomy.classify(autonomy.Intent(
            verb="system", elevation=True, payload={"token": None}))
        self.assertEqual(autonomy.D_NEVER, klass)

    def test_a_user_asked_elevation_still_asks(self):
        token = provenance.begin_turn("voice")
        try:
            klass, _ = autonomy.classify(autonomy.Intent(
                verb="system", elevation=True, payload={"token": token}))
            self.assertEqual(autonomy.C_CONFIRM, klass)
        finally:
            provenance.end_turn()

    def test_a_secret_into_the_wrong_target_is_refused(self):
        klass, _ = autonomy.classify(autonomy.Intent(
            verb="fill", secret=True, payload={"binding_matched": False}))
        self.assertEqual(autonomy.D_NEVER, klass)

    def test_a_secret_into_its_own_target_is_its_own_class(self):
        klass, _ = autonomy.classify(autonomy.Intent(
            verb="fill", secret=True, payload={"binding_matched": True}))
        self.assertEqual(autonomy.S_SECRET, klass)


class BenignDialogTests(unittest.TestCase):
    """A dialog may only be closed when closing it changes nothing."""

    def test_an_information_dialog_is_benign(self):
        ok, _ = autonomy.benign_dialog("Information", ["OK", "Close"], "notepad.exe")
        self.assertTrue(ok)

    def test_a_save_dialog_is_not(self):
        ok, why = autonomy.benign_dialog("Save changes?", ["Save", "Don't save"],
                                         "notepad.exe")
        self.assertFalse(ok)
        self.assertTrue(why)

    def test_a_consent_dialog_is_never_closed(self):
        ok, _ = autonomy.benign_dialog("User Account Control", ["Yes", "No"],
                                       "consent.exe")
        self.assertFalse(ok)

    def test_unknown_buttons_are_not_a_dismissal(self):
        ok, _ = autonomy.benign_dialog("Update", ["Install now"], "setup.exe")
        self.assertFalse(ok)


class ExecutorTests(unittest.TestCase):
    """What actually happens to an intent."""

    def setUp(self):
        self.store = _Store()
        self.addCleanup(self.store.close)
        self.calls = []

        def _runner(intent):
            self.calls.append(intent)
            return True, "done"

        self.runner = _runner
        self.exec = autonomy.Executor(runner=_runner)
        autonomy.set_shadow_mode(False)
        self.addCleanup(autonomy.set_shadow_mode, True)

    def _intent(self, **kw):
        base = dict(verb="focus", target="Search", dedupe_key="k")
        base.update(kw)
        return autonomy.Intent(**base)

    def test_shadow_mode_does_nothing(self):
        autonomy.set_shadow_mode(True)
        out = self.exec.act(self._intent())
        self.assertEqual("would have done", out.action)
        self.assertEqual([], self.calls)

    def test_the_kill_switch_stops_everything(self):
        autonomy.engage_kill_switch("test")
        self.addCleanup(autonomy.release_kill_switch)
        out = self.exec.act(self._intent())
        self.assertEqual("refused", out.action)
        self.assertEqual([], self.calls)

    def test_the_kill_switch_survives_a_restart(self):
        autonomy.engage_kill_switch("test")
        self.addCleanup(autonomy.release_kill_switch)
        # A fresh read, the way a new process would see it.
        self.assertTrue(autonomy.kill_switch_engaged())

    def test_an_inert_act_runs(self):
        out = self.exec.act(self._intent())
        self.assertEqual("executed", out.action)
        self.assertEqual(1, len(self.calls))

    def test_an_uncertain_act_does_nothing(self):
        out = self.exec.act(self._intent(tier="possible"))
        self.assertEqual("skipped", out.action)
        self.assertEqual([], self.calls)

    def test_a_mere_likely_act_asks(self):
        out = self.exec.act(self._intent(tier="likely"))
        self.assertEqual("asked", out.action)
        self.assertEqual([], self.calls)

    def test_an_ambient_irreversible_act_only_asks(self):
        out = self.exec.act(self._intent(verb="delete"))
        self.assertEqual("asked", out.action)
        self.assertEqual([], self.calls)

    def test_the_same_act_does_not_repeat(self):
        self.exec.act(self._intent())
        out = self.exec.act(self._intent())
        self.assertEqual("skipped", out.action)
        self.assertEqual(1, len(self.calls))

    def test_the_rate_limit_stops_a_narration(self):
        state = autonomy._state()
        now = __import__("time").time()
        state["acts"] = [now] * (autonomy.MAX_ACTS_HOUR + 1)
        autonomy._save(state)
        out = self.exec.act(self._intent(dedupe_key="other"))
        self.assertEqual("refused", out.action)

    def test_no_audit_line_no_act(self):
        with patch.object(autonomy, "audit", return_value=False):
            out = self.exec.act(self._intent())
        self.assertEqual("refused", out.action)
        self.assertEqual([], self.calls)

    def test_the_audit_line_is_written_before_the_act(self):
        self.exec.act(self._intent())
        rows = autonomy.audit_tail(10)
        self.assertTrue(any(r.get("outcome") == "about to do" for r in rows))
        self.assertTrue(any(r.get("outcome") == "done" for r in rows))
        self.assertEqual("about to do", rows[0].get("outcome"))

    def test_the_act_text_is_written_by_code(self):
        out = self.exec.act(self._intent(verb="click", target="OK"))
        self.assertIn("'OK'", out.spoken)
        self.assertNotIn("model", out.spoken)


class GraduationTests(unittest.TestCase):
    """When may a class leave shadow mode?"""

    def setUp(self):
        self.store = _Store()
        self.addCleanup(self.store.close)

    def test_a_clean_run_graduates(self):
        for _ in range(200):
            autonomy.record_outcome("A", "correct")
        result = autonomy.graduation("A")
        self.assertTrue(result["ready"])
        self.assertLess(result["upper_bound"], 0.02)

    def test_a_messy_run_does_not(self):
        for i in range(200):
            autonomy.record_outcome("A", "correct" if i < 190 else "wrong")
        result = autonomy.graduation("A")
        self.assertFalse(result["ready"])
        self.assertGreater(result["upper_bound"], 0.02)

    def test_an_unlabelled_intent_counts_as_a_mistake(self):
        for _ in range(200):
            autonomy.record_outcome("A", "unlabelled")
        result = autonomy.graduation("A")
        self.assertEqual(200, result["errors"])
        self.assertFalse(result["ready"])

    def test_fifty_intents_are_not_enough(self):
        for _ in range(50):
            autonomy.record_outcome("A", "correct")
        self.assertFalse(autonomy.graduation("A")["ready"])


class DialogClassification(unittest.TestCase):
    """A dialog is classified by what it BOUND, not by what it was called.

    The detector binds the dialog's own words - its title, its buttons, the
    program it came from - into the intent. The classifier has to read them
    from there. A classifier that read the fields and a detector that bound
    the payload would quietly turn every dismissal into a question, which
    looks like caution and is really a bug.
    """

    def test_a_dismissable_dialog_is_inert(self):
        intent = autonomy.Intent(
            verb="click", target="OK",
            payload={"dialog": True, "title": "Error",
                     "buttons": ["OK", "Cancel"], "process": "notepad.exe"})
        klass, _why = autonomy.classify(intent)
        self.assertEqual(autonomy.A_INERT, klass)

    def test_a_dialog_that_asks_something_needs_the_user(self):
        intent = autonomy.Intent(
            verb="click", target="Yes",
            payload={"dialog": True, "title": "Save changes?",
                     "buttons": ["Yes", "No"], "process": "notepad.exe"})
        klass, _why = autonomy.classify(intent)
        self.assertEqual(autonomy.C_CONFIRM, klass)

    def test_the_fields_work_as_well_as_the_payload(self):
        intent = autonomy.Intent(
            verb="click", target="OK", title="Error",
            buttons=["OK"], process="notepad.exe",
            payload={"dialog": True})
        klass, _why = autonomy.classify(intent)
        self.assertEqual(autonomy.A_INERT, klass)

    def test_a_dialog_from_a_consent_program_is_never_closed(self):
        intent = autonomy.Intent(
            verb="click", target="OK",
            payload={"dialog": True, "title": "Error", "buttons": ["OK"],
                     "process": "consent.exe"})
        klass, _why = autonomy.classify(intent)
        self.assertEqual(autonomy.C_CONFIRM, klass)


class TheVoicePhrases(unittest.TestCase):
    """The two words that stop and start the assistant's own acting."""

    def test_stand_down_is_heard(self):
        self.assertEqual("down", autonomy.kill_switch_phrase("stand down"))
        self.assertEqual("down", autonomy.kill_switch_phrase("Stand down!"))
        self.assertEqual("down", autonomy.kill_switch_phrase("  STAND DOWN.  "))

    def test_resume_is_heard(self):
        self.assertEqual("up", autonomy.kill_switch_phrase("resume"))
        self.assertEqual("up", autonomy.kill_switch_phrase("stand by"))

    def test_the_phrase_has_to_be_the_whole_message(self):
        # "Stand down the music" is a sentence, not a command - and a kill
        # switch that trips on a sentence is a switch that trips by accident.
        for text in ("stand down the music",
                     "what does stand down mean?",
                     "please stand down now"):
            self.assertEqual("", autonomy.kill_switch_phrase(text), text)

    def test_ordinary_words_are_not_phrases(self):
        for text in ("", "   ", "hello", "stand by me", "resume the download"):
            self.assertEqual("", autonomy.kill_switch_phrase(text), text)


if __name__ == "__main__":
    unittest.main()
