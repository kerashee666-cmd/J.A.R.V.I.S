import unittest

import numpy as np

from presence.state_machine import PresenceState
from vision.identity import (
    AdaptiveInferencePolicy,
    FaceQualityPolicy,
    MotionGate,
    MultiObservationMatcher,
    RetractionDetector,
    cosine_similarity,
    frame_luma_and_std,
    normalize_embedding,
    normalize_ir_frame,
)


_OWNER = [1.0] + [0.0] * 127


class IdentityPrimitiveTests(unittest.TestCase):
    def test_embedding_normalization_and_cosine_validation(self):
        self.assertEqual(normalize_embedding(_OWNER), tuple(_OWNER))
        self.assertAlmostEqual(cosine_similarity(_OWNER, _OWNER), 1.0)
        with self.assertRaises(ValueError):
            normalize_embedding([1.0])
        with self.assertRaises(ValueError):
            normalize_embedding([float("nan")] + [0.0] * 127)
        with self.assertRaises(ValueError):
            cosine_similarity([0.0] * 128, _OWNER)

    def test_quality_gate_rejects_small_blurry_or_extreme_pose_faces(self):
        policy = FaceQualityPolicy()
        good = dict(
            width=100, height=100, blur_variance=30, confidence=0.9,
            yaw_ratio=0.1, roll_degrees=5,
        )
        self.assertTrue(policy.accepted(**good))
        self.assertFalse(policy.accepted(**{**good, "width": 40}))
        self.assertFalse(policy.accepted(**{**good, "blur_variance": 10}))
        self.assertFalse(policy.accepted(**{**good, "yaw_ratio": 0.9}))
        self.assertFalse(policy.accepted(**{**good, "confidence": float("nan")}))

    def test_multiframe_vote_requires_three_of_five_within_time_window(self):
        matcher = MultiObservationMatcher()
        self.assertEqual(matcher.observe(0.9, now=0).state, "RECOGNIZING")
        matcher.observe(0.1, now=0.5)
        matcher.observe(0.9, now=1)
        decision = matcher.observe(0.9, now=2)
        self.assertEqual(decision.state, "OWNER_CONFIRMED")
        self.assertEqual(decision.owner_hits, 3)
        matcher.reset()
        matcher.observe(0.9, now=3)
        self.assertEqual(matcher.observe(0.9, now=7).state, "RECOGNIZING")

    def test_low_scores_are_unidentified_only_after_multiple_observations(self):
        matcher = MultiObservationMatcher()
        self.assertEqual(matcher.observe(0.1, now=1).state, "RECOGNIZING")
        self.assertEqual(matcher.observe(0.2, now=2).state, "RECOGNIZING")
        self.assertEqual(matcher.observe(0.1, now=3).state, "UNIDENTIFIED_PERSON")

    def test_motion_gate_skips_unchanged_scene_and_detects_change(self):
        gate = MotionGate(threshold=5)
        still = np.zeros((480, 640), dtype=np.uint8)
        bright = np.full((480, 640), 255, dtype=np.uint8)
        self.assertTrue(gate.observe(still))
        self.assertFalse(gate.observe(still))
        self.assertTrue(gate.observe(bright))

    def test_adaptive_cadence_and_person_detector_are_state_conditioned(self):
        policy = AdaptiveInferencePolicy(heartbeat_seconds=5)
        self.assertTrue(policy.inference_due(PresenceState.NO_PERSON, 0, motion=False))
        self.assertFalse(policy.inference_due(PresenceState.NO_PERSON, 0.1, motion=False))
        self.assertTrue(policy.inference_due(PresenceState.NO_PERSON, 0.5, motion=True))
        self.assertFalse(policy.inference_due(PresenceState.NO_PERSON, 1, motion=False))
        self.assertTrue(policy.inference_due(PresenceState.NO_PERSON, 5.5, motion=False))
        self.assertFalse(policy.inference_due(PresenceState.PAUSED_OS_LOCKED, 6, motion=True))
        self.assertFalse(policy.person_detector_due(
            face_detected=True, motion=True, state=PresenceState.OWNER_PRESENT,
        ))
        self.assertTrue(policy.person_detector_due(
            face_detected=False, motion=True, state=PresenceState.NO_PERSON,
        ))
        self.assertTrue(policy.person_detector_due(
            face_detected=False, motion=False, state=PresenceState.OWNER_OBSCURED,
        ))
        self.assertFalse(policy.inference_due(
            PresenceState.CAMERA_RETRACTED_OR_COVERED, 7, motion=True,
        ))

    def test_ir_frame_normalization_handles_l8_and_l16(self):
        l8 = np.full((480, 640), 40, dtype=np.uint8)
        l8[100:200, 100:200] = 180
        bgr_from_l8 = normalize_ir_frame(l8)
        self.assertEqual(bgr_from_l8.shape, (480, 640, 3))
        self.assertEqual(bgr_from_l8.dtype, np.uint8)

        l16 = np.full((480, 640), 1024, dtype=np.uint16)
        l16[120:220, 120:220] = 48000
        bgr_from_l16 = normalize_ir_frame(l16)
        self.assertEqual(bgr_from_l16.shape, (480, 640, 3))
        self.assertEqual(bgr_from_l16.dtype, np.uint8)
        self.assertGreater(int(bgr_from_l16.max()), 200)

    def test_retraction_detector_requires_sustained_black_zero_variance_frames(self):
        detector = RetractionDetector(max_luma=4.0, max_std=2.0, required_frames=3)
        black = np.zeros((360, 640, 3), dtype=np.uint8)
        noisy = np.random.default_rng(7).integers(0, 40, size=(360, 640, 3), dtype=np.uint8)
        self.assertFalse(detector.observe(black))
        self.assertFalse(detector.observe(black))
        self.assertTrue(detector.observe(black))
        self.assertFalse(detector.observe(noisy))
        luma, std = frame_luma_and_std(black)
        self.assertEqual((luma, std), (0.0, 0.0))


if __name__ == "__main__":
    unittest.main()
