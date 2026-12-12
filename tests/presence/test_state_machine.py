import unittest

from presence.state_machine import (
    PresenceObservation,
    PresenceState,
    PresenceStateMachine,
)


class PresenceStateMachineTests(unittest.TestCase):
    def setUp(self):
        self.machine = PresenceStateMachine(
            absence_grace_seconds=60,
            min_absence_for_greeting_seconds=300,
            camera_recovery_continuity_seconds=120,
            restart_continuity_seconds=180,
        )
        self.machine.enable(True, 0)

    def observe(self, now, **kwargs):
        return self.machine.observe(PresenceObservation(now=now, **kwargs))

    def test_owner_requires_explicit_match_and_initial_arrival_is_greetable(self):
        self.assertEqual(self.observe(1).state, PresenceState.NO_PERSON)
        event = self.observe(2, face_detected=True)
        self.assertEqual(event.state, PresenceState.RECOGNIZING)
        arrival = self.observe(3, owner_match=True)
        self.assertEqual(arrival.state, PresenceState.OWNER_PRESENT)
        self.assertTrue(arrival.genuine_arrival)
        self.assertEqual(arrival.reason, "startup_arrival")
        self.assertIn(PresenceState.OWNER_CONFIRMED, arrival.transitions)

    def test_short_missed_face_and_person_presence_do_not_close_session(self):
        self.observe(1, owner_match=True)
        first_miss = self.observe(2)
        self.assertEqual(first_miss.state, PresenceState.OWNER_OBSCURED)
        person_present = self.observe(80, person_detected=True)
        self.assertEqual(person_present.state, PresenceState.OWNER_OBSCURED)
        self.assertTrue(self.machine.session_open)
        returned = self.observe(81, owner_match=True)
        self.assertEqual(returned.state, PresenceState.OWNER_PRESENT)
        self.assertFalse(returned.genuine_arrival)

    def test_sustained_absence_closes_session_and_brief_return_is_silent(self):
        self.observe(1, owner_match=True)
        self.observe(2)
        absent = self.machine.tick(62)
        self.assertEqual(absent.state, PresenceState.OWNER_ABSENT)
        self.assertFalse(self.machine.session_open)
        returned = self.observe(200, owner_match=True)
        self.assertEqual(returned.state, PresenceState.OWNER_PRESENT)
        self.assertFalse(returned.genuine_arrival)
        self.assertEqual(returned.reason, "brief_return")

    def test_long_absence_return_emits_owner_returning_milestone(self):
        self.observe(1, owner_match=True)
        self.observe(2)
        self.machine.tick(62)
        returned = self.observe(362, owner_match=True)
        self.assertTrue(returned.genuine_arrival)
        self.assertEqual(returned.reason, "arrival_after_absence")
        self.assertIn(PresenceState.OWNER_RETURNING, returned.transitions)
        self.assertEqual(returned.state, PresenceState.OWNER_PRESENT)

    def test_unknown_person_is_not_an_owner_match_or_a_departure(self):
        self.observe(1, owner_match=True)
        unknown = self.observe(2, face_detected=True, unidentified=True)
        self.assertEqual(unknown.state, PresenceState.OWNER_OBSCURED)
        self.assertTrue(self.machine.session_open)
        self.machine.enable(False, 3)
        unknown = self.observe(4, face_detected=True, unidentified=True)
        self.assertEqual(unknown.state, PresenceState.DISABLED)

    def test_camera_recovery_within_continuity_does_not_create_arrival(self):
        self.observe(1, owner_match=True)
        lost = self.observe(2, camera_available=False)
        self.assertEqual(lost.state, PresenceState.CAMERA_RECOVERING)
        returned = self.observe(100, owner_match=True)
        self.assertEqual(returned.state, PresenceState.OWNER_PRESENT)
        self.assertFalse(returned.genuine_arrival)

    def test_camera_recovery_expiry_closes_session_without_false_greeting(self):
        self.observe(1, owner_match=True)
        self.observe(2, camera_available=False)
        self.assertEqual(self.machine.tick(123).state, PresenceState.CAMERA_UNAVAILABLE)
        arrival = self.observe(124, owner_match=True)
        self.assertFalse(arrival.genuine_arrival)
        self.assertEqual(arrival.reason, "brief_return")

    def test_lock_pause_uses_elapsed_time_for_return_eligibility(self):
        self.observe(1, owner_match=True)
        self.observe(2, os_locked=True)
        brief = self.observe(101, owner_match=True)
        self.assertFalse(brief.genuine_arrival)
        self.observe(102, os_locked=True)
        long_return = self.observe(402, owner_match=True)
        self.assertTrue(long_return.genuine_arrival)
        self.assertEqual(long_return.reason, "arrival_after_absence")

    def test_only_recent_previously_greeted_sessions_restore(self):
        self.assertTrue(self.machine.restore_session(
            last_seen_at=10, greeted=True, now=100,
        ))
        self.assertEqual(self.machine.state, PresenceState.OWNER_OBSCURED)
        return_event = self.observe(101, owner_match=True)
        self.assertFalse(return_event.genuine_arrival)

        other = PresenceStateMachine(restart_continuity_seconds=30)
        self.assertFalse(other.restore_session(
            last_seen_at=10, greeted=False, now=20,
        ))
        self.assertFalse(other.restore_session(
            last_seen_at=10, greeted=True, now=50,
        ))

    def test_invalid_or_non_monotonic_observations_are_rejected(self):
        with self.assertRaises(ValueError):
            PresenceObservation(now=True)
        self.observe(10)
        with self.assertRaises(ValueError):
            self.observe(9)
        with self.assertRaises(ValueError):
            PresenceObservation(now=11, owner_match=True, unidentified=True)

    def test_camera_retraction_pauses_without_false_departure_and_resumes_cleanly(self):
        self.observe(1, owner_match=True)
        retracted = self.observe(2, camera_retracted=True)
        self.assertEqual(retracted.state, PresenceState.CAMERA_RETRACTED_OR_COVERED)
        self.assertTrue(self.machine.session_open)
        ticked = self.machine.tick(500)
        self.assertEqual(ticked.state, PresenceState.CAMERA_RETRACTED_OR_COVERED)
        self.assertTrue(self.machine.session_open)
        resumed = self.observe(505, owner_match=True)
        self.assertEqual(resumed.state, PresenceState.OWNER_PRESENT)
        self.assertFalse(resumed.genuine_arrival)


if __name__ == "__main__":
    unittest.main()
