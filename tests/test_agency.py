"""
tests/test_agency.py — the loop: resolve, act, verify, and report honestly.

The claims under test are the ones the whole design rests on:

  * A NAME is the handle. A rectangle captured earlier is never clicked.
  * A name that matches several controls is a QUESTION, not a guess, and
    nothing is clicked while the question is outstanding.
  * An action is CONFIRMED only when the screen shows it. Anything else is
    "unverified" — and core/outcome.py forbids the model from rounding that
    into a success.
  * A step that fails ends the plan. Continuing would mean acting on a
    screen nobody has checked.

unittest, like the rest of this project's tests.
"""
from __future__ import annotations

import unittest
from unittest.mock import patch

from core import agency, outcome
from core.screenview import Element, View


def _view(*elements) -> View:
    view = View()
    view.elements = list(elements)
    view.app = "testapp"
    view.title = "Test Window"
    view.source = "uia"
    view.degraded = False
    return view


def _el(eid=1, role="button", name="Send", enabled=True, protected=False,
        rect=(10, 10, 60, 20)) -> Element:
    return Element(eid, role, name, "", rect[0], rect[1], rect[2], rect[3],
                   enabled=enabled, protected=protected)


class ResolveTests(unittest.TestCase):
    """A name to an element, or a question."""

    def test_a_unique_name_resolves(self):
        view = _view(_el(1, "button", "Send"), _el(2, "button", "Save"))
        el, candidates = agency.resolve(view, "Send")
        self.assertIsNotNone(el)
        self.assertEqual("Send", el.name)
        self.assertEqual([], candidates)

    def test_an_unknown_name_resolves_to_nothing(self):
        view = _view(_el(1, "button", "Send"))
        el, candidates = agency.resolve(view, "Nothing Like This")
        self.assertIsNone(el)
        self.assertEqual([], candidates)

    def test_an_empty_name_resolves_to_nothing(self):
        view = _view(_el(1, "button", "Send"))
        self.assertIsNone(agency.resolve(view, "")[0])

    def test_two_controls_with_one_name_are_a_question(self):
        # Two controls, the same name, in DIFFERENT places on the screen.
        view = _view(_el(1, "button", "Open", rect=(10, 10, 60, 20)),
                     _el(2, "link", "Open", rect=(10, 200, 60, 20)))
        el, candidates = agency.resolve(view, "Open")
        self.assertIsNone(el)
        self.assertEqual(2, len(candidates))

    def test_a_label_and_its_control_are_one_thing(self):
        # The label cannot be clicked and the control can, so there is one
        # thing to click, not a choice between two.
        view = _view(_el(1, "text", "Save", enabled=False, rect=(10, 10, 60, 20)),
                     _el(2, "button", "Save", rect=(10, 10, 60, 20)))
        el, candidates = agency.resolve(view, "Save")
        self.assertIsNotNone(el)
        self.assertEqual([], candidates)

    def test_the_same_rectangle_twice_is_one_control(self):
        view = _view(_el(1, "group", "Send"), _el(2, "button", "Send"))
        el, _candidates = agency.resolve(view, "Send")
        self.assertIsNotNone(el)

    def test_a_role_narrows_the_match(self):
        view = _view(_el(1, "text", "Open"), _el(2, "button", "Open"))
        el, _candidates = agency.resolve(view, "Open", role="button")
        self.assertIsNotNone(el)
        self.assertEqual("button", el.role)


class VerifyTests(unittest.TestCase):
    """The postcondition is checked on the screen, not assumed."""

    def test_a_matching_name_satisfies_it(self):
        view = _view(_el(1, "text", "Status: sent"))
        self.assertTrue(agency.verify(view, "Status: sent"))

    def test_a_matching_value_satisfies_it(self):
        el = Element(1, "edit", "Search", "hello world", 0, 0, 10, 10)
        view = _view(el)
        self.assertTrue(agency.verify(view, "hello world"))

    def test_a_window_title_satisfies_it(self):
        view = _view()
        view.title = "Report — sent"
        self.assertTrue(agency.verify(view, "sent"))

    def test_nothing_matching_fails(self):
        view = _view(_el(1, "text", "Status: waiting"))
        self.assertFalse(agency.verify(view, "Status: sent"))

    def test_no_reading_means_not_verified(self):
        self.assertFalse(agency.verify(None, "anything"))

    def test_an_empty_postcondition_is_never_satisfied(self):
        view = _view(_el(1, "text", "anything"))
        self.assertFalse(agency.verify(view, ""))


class StepTests(unittest.TestCase):
    """One step, with the screen mocked so nothing moves."""

    def test_a_click_that_is_confirmed_says_done(self):
        before = _view(_el(1, "button", "Send"))
        after = _view(_el(1, "button", "Send"), _el(2, "text", "Status: sent"))
        with patch("core.agency.look", side_effect=[before, after, after]):
            step = agency.Step(action="click", target="Send",
                               postcondition="Status: sent")
            result = agency.run_step(step)
        self.assertTrue(result.ok)
        self.assertTrue(result.confirmed)

    def test_a_click_that_cannot_be_confirmed_is_not_done(self):
        before = _view(_el(1, "button", "Send"))
        after = _view(_el(1, "button", "Send"))
        with patch("core.agency.look", side_effect=[before, after, after, after]):
            step = agency.Step(action="click", target="Send",
                               postcondition="Status: sent")
            result = agency.run_step(step)
        self.assertTrue(result.ok)          # the action went through
        self.assertFalse(result.confirmed)  # but the screen did not show it

    def test_an_unknown_target_does_not_act(self):
        view = _view(_el(1, "button", "Send"))
        with patch("core.agency.look", return_value=view), \
             patch("core.screenact.click") as click:
            result = agency.run_step(agency.Step(action="click", target="Nope"))
        self.assertFalse(result.ok)
        click.assert_not_called()

    def test_an_ambiguous_target_does_not_act(self):
        view = _view(_el(1, "button", "Open", rect=(10, 10, 60, 20)),
                     _el(2, "link", "Open", rect=(10, 200, 60, 20)))
        # BOTH readers are mocked, not one. The screen here is the mock -
        # and the OCR rung reads the screen too, so a test that mocked only
        # the tree would be reading the REAL screen, which is how a test
        # ends up passing or failing depending on what is in front.
        with patch("core.agency.look", return_value=view), \
             patch("core.screenview.look", return_value=view), \
             patch("core.screenact.click") as click:
            result = agency.run_step(agency.Step(action="click", target="Open"))
        self.assertFalse(result.ok)
        self.assertTrue(result.candidates)
        click.assert_not_called()

    def test_a_secret_field_is_not_typed_into(self):
        view = _view(_el(1, "edit", "Password", protected=True))
        with patch("core.agency.look", return_value=view), \
             patch("core.screenact.type_text") as typ:
            result = agency.run_step(agency.Step(action="type", target="Password",
                                                 text="hunter2"))
        self.assertFalse(result.ok)
        typ.assert_not_called()


class PlanTests(unittest.TestCase):
    """The plan, its lifecycle, and how it reports itself."""

    def test_a_plan_publishes_its_progress(self):
        shown = []
        plan = agency.Plan(goal="do a thing", steps=[
            agency.Step(action="click", target="Send"),
        ])
        plan.publish(type("P", (), {"show_plan": staticmethod(shown.append)})())
        self.assertEqual(1, len(shown))
        self.assertEqual("do a thing", shown[0]["goal"])
        self.assertEqual(1, len(shown[0]["steps"]))

    def test_a_publish_without_an_interface_is_not_an_error(self):
        plan = agency.Plan(goal="x")
        plan.publish(None)          # must not raise

    def test_a_plan_can_be_stopped(self):
        agency.set_plan(agency.Plan(goal="running", steps=[]))
        self.assertTrue(agency.stop())
        self.assertTrue(agency.current_plan().stopped)
        agency.set_plan(None)

    def test_stopping_with_no_plan_says_so(self):
        agency.set_plan(None)
        self.assertFalse(agency.stop())

    def test_a_failed_step_ends_the_plan(self):
        view = _view(_el(1, "button", "Send"))
        # Both readers mocked: the OCR rung reads the real screen otherwise,
        # and a real screen that happens to contain the word "Gone" turns
        # this test into a question about what was on the desktop.
        with patch("core.agency.look", return_value=view), \
             patch("core.screenview.look", return_value=view):
            results, line = agency.run_plan([
                agency.Step(action="click", target="Gone"),
                agency.Step(action="click", target="Send"),
            ])
        self.assertEqual(1, len(results))
        self.assertIn("status=failed", line)

    def test_a_plan_that_ran_says_so(self):
        view = _view(_el(1, "button", "Send"))
        with patch("core.agency.look", return_value=view), \
             patch("core.screenact.click") as click:
            click.return_value = type("A", (), {"ok": True, "detail": "",
                                                "error": ""})()
            results, line = agency.run_plan([
                agency.Step(action="click", target="Send"),
            ])
        self.assertEqual(1, len(results))
        # No postcondition, so it cannot be confirmed — and must not be
        # reported as done.
        self.assertIn("status=unverified", line)

    def test_a_confirmed_plan_says_done(self):
        before = _view(_el(1, "button", "Send"))
        after = _view(_el(1, "button", "Send"), _el(2, "text", "Status: sent"))
        with patch("core.agency.look", side_effect=[before, after, after]), \
             patch("core.screenact.click") as click:
            click.return_value = type("A", (), {"ok": True, "detail": "",
                                                "error": ""})()
            _results, line = agency.run_plan([
                agency.Step(action="click", target="Send",
                            postcondition="Status: sent"),
            ])
        self.assertIn("status=done", line)


class SummaryTests(unittest.TestCase):
    """The words, and what each of them promises."""

    def test_nothing_done_is_a_failure(self):
        line = agency.summarize([])
        self.assertIn("status=failed", line)

    def test_a_clarifying_question_carries_the_candidates(self):
        result = agency.StepResult(step=agency.Step(action="click", target="Open"))
        result.candidates = ["Open (button)", "Open (link)"]
        line = agency.summarize([result])
        self.assertIn("status=ask", line)
        self.assertIn("Open (button)", line)

    def test_an_unconfirmed_action_is_unverified_not_done(self):
        result = agency.StepResult(step=agency.Step(action="click", target="Send"))
        result.ok = True
        result.confirmed = False
        line = agency.summarize([result])
        self.assertIn("status=unverified", line)
        self.assertNotIn("status=done", line)


if __name__ == "__main__":
    unittest.main()
