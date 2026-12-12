"""The microphone gate that follows the owner's face.

The face matching itself is tested with the presence package (YuNet/SFace,
thresholds and voting in tests/presence/ and tests/test_presence.py). What is
tested here is only the question the microphone asks: may it be heard right
now? The presence service is replaced by a stand-in that answers what the real
one answers, and the clock is driven by the test instead of by time.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.facegate import FaceGate                              # noqa: E402


class Clock:
    def __init__(self, now: float = 0.0):
        self.now = float(now)

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += float(seconds)


class Service:
    """What PresenceService offers the gate."""

    def __init__(self, *, present=False, camera=True, enrolled=True,
                 state="NO_PERSON"):
        self.present = present
        self.camera = camera
        self.enrolled_flag = enrolled
        self.state = state

    @property
    def owner_present(self) -> bool:
        return self.present

    def status_snapshot(self) -> dict:
        return {
            "present": self.present,
            "camera_active": self.camera,
            "enrolled": self.enrolled_flag,
            "state": self.state,
        }


def _gate(service, clock, *, enabled=True, **kwargs):
    events: list[str] = []
    gate = FaceGate(
        enabled=enabled,
        clock=clock,
        service_getter=lambda: service,
        watcher=False,
        warmup=0.0,
        on_event=events.append,
        **kwargs,
    )
    gate.events = events
    return gate


class DisabledTest(unittest.TestCase):
    def test_off_means_listen_to_whoever_speaks(self):
        clock = Clock(10.0)
        gate = _gate(Service(present=False, camera=False), clock, enabled=False)
        self.assertTrue(gate.allows())
        gate._sample()
        self.assertTrue(gate.allows())
        self.assertEqual(gate.events, [])

    def test_turning_it_off_opens_the_microphone_again(self):
        clock = Clock(10.0)
        gate = _gate(Service(present=False), clock)
        gate._sample()
        self.assertFalse(gate.allows())
        self.assertFalse(gate.set_enabled(False))
        self.assertTrue(gate.allows())


class OwnerTest(unittest.TestCase):
    def test_nothing_is_heard_before_the_camera_has_answered(self):
        clock = Clock(10.0)
        gate = _gate(Service(present=True), clock)
        self.assertFalse(gate.allows())

    def test_a_recognised_owner_is_heard(self):
        clock = Clock(10.0)
        gate = _gate(Service(present=True, state="OWNER_PRESENT"), clock)
        gate._sample()
        self.assertTrue(gate.allows())
        self.assertTrue(gate.status()["allowed"])
        self.assertEqual(gate.events, [])

    def test_a_head_turn_inside_the_grace_does_not_cut_the_speaker_off(self):
        clock = Clock(10.0)
        service = Service(present=True)
        gate = _gate(service, clock)
        gate._sample()
        service.present = False
        clock.advance(1.4)
        self.assertTrue(gate.allows())

    def test_the_microphone_closes_once_the_owner_is_gone(self):
        clock = Clock(10.0)
        service = Service(present=True)
        gate = _gate(service, clock)
        gate._sample()
        service.present = False
        service.state = "NO_PERSON"
        clock.advance(1.6)
        self.assertFalse(gate.allows())

    def test_silence_is_explained_once_after_a_couple_of_seconds(self):
        clock = Clock(10.0)
        service = Service(present=True)
        gate = _gate(service, clock)
        gate._sample()
        service.present = False
        clock.advance(1.0)
        gate._sample()
        clock.advance(1.5)
        gate._sample()
        clock.advance(1.5)
        gate._sample()
        clock.advance(30.0)
        gate._sample()
        notes = [text for text in gate.events if "not listening" in text.lower()]
        self.assertEqual(len(notes), 1, gate.events)

    def test_a_camera_that_is_not_watching_says_so(self):
        clock = Clock(10.0)
        service = Service(present=False, camera=False)
        gate = _gate(service, clock)
        gate._sample()
        clock.advance(3.0)
        gate._sample()
        self.assertTrue(any("camera is not watching" in text
                            for text in gate.events), gate.events)

    def test_no_enrolment_is_named_as_the_reason(self):
        clock = Clock(10.0)
        service = Service(present=False, camera=True, enrolled=False)
        gate = _gate(service, clock)
        gate._sample()
        clock.advance(3.0)
        gate._sample()
        self.assertTrue(any("no face of yours is enrolled" in text
                            for text in gate.events), gate.events)
        self.assertIn("no face enrolled", gate.status_text().lower())


class ReadingTest(unittest.TestCase):
    def test_no_service_at_all_blocks_and_explains(self):
        clock = Clock(10.0)
        gate = FaceGate(enabled=True, clock=clock, service_getter=lambda: None,
                        watcher=False, warmup=0.0)
        gate._sample()
        self.assertFalse(gate.allows())
        self.assertEqual(gate.status()["presence"], "off")

    def test_status_reads_the_presence_service(self):
        clock = Clock(10.0)
        service = Service(present=True, state="OWNER_PRESENT")
        gate = _gate(service, clock)
        gate._sample()
        state = gate.status()
        self.assertTrue(state["enabled"])
        self.assertTrue(state["camera_active"])
        self.assertEqual(state["presence"], "OWNER_PRESENT")
        self.assertTrue(state["enrolled"])

    def test_a_broken_service_does_not_raise(self):
        clock = Clock(10.0)

        class Broken:
            @property
            def owner_present(self):
                raise RuntimeError("camera thread died")

            def status_snapshot(self):
                raise RuntimeError("camera thread died")

        gate = FaceGate(enabled=True, clock=clock,
                        service_getter=lambda: Broken(), watcher=False,
                        warmup=0.0)
        gate._sample()
        self.assertFalse(gate.allows())


if __name__ == "__main__":
    unittest.main(verbosity=2)
