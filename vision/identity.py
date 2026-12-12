"""CPU-bounded local face features and presence-oriented matching primitives."""
from __future__ import annotations

import math
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from presence.state_machine import PresenceState


EMBEDDING_SIZE = 128


def normalize_embedding(values: Iterable[float]) -> tuple[float, ...]:
    vector = tuple(float(value) for value in values)
    if len(vector) != EMBEDDING_SIZE or any(not math.isfinite(value) for value in vector):
        raise ValueError("embedding must contain 128 finite values")
    norm = math.sqrt(sum(value * value for value in vector))
    if norm <= 1e-12:
        raise ValueError("embedding norm must be non-zero")
    return tuple(value / norm for value in vector)


def cosine_similarity(left: Iterable[float], right: Iterable[float]) -> float:
    first = normalize_embedding(left)
    second = normalize_embedding(right)
    # Rounded arithmetic can put a cosine a hair outside -1..1. Callers
    # compare it against thresholds and the matcher rejects anything out of
    # range, so it is clamped here rather than at every call site.
    return max(-1.0, min(1.0, sum(a * b for a, b in zip(first, second))))


@dataclass(frozen=True, slots=True)
class FaceQualityPolicy:
    minimum_face_pixels: int = 56
    minimum_blur_variance: float = 20.0
    minimum_confidence: float = 0.8
    maximum_yaw_ratio: float = 0.65
    maximum_roll_degrees: float = 25.0
    low_light_luma: float = 50.0
    severe_low_light_luma: float = 25.0

    def __post_init__(self) -> None:
        if type(self.minimum_face_pixels) is not int or self.minimum_face_pixels < 1:
            raise ValueError("minimum face size must be a positive integer")
        for value in (
            self.minimum_blur_variance, self.minimum_confidence,
            self.maximum_yaw_ratio, self.maximum_roll_degrees,
            self.low_light_luma, self.severe_low_light_luma,
        ):
            if (
                isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(value) or value < 0
            ):
                raise ValueError("face quality thresholds must be finite and non-negative")
        if self.minimum_confidence > 1 or self.severe_low_light_luma > self.low_light_luma:
            raise ValueError("face quality thresholds are inconsistent")

    def accepted(
        self, *, width: float, height: float, blur_variance: float,
        confidence: float, yaw_ratio: float, roll_degrees: float,
    ) -> bool:
        numbers = (width, height, blur_variance, confidence, yaw_ratio, roll_degrees)
        if any(not math.isfinite(float(value)) for value in numbers):
            return False
        return (
            width >= self.minimum_face_pixels
            and height >= self.minimum_face_pixels
            and blur_variance >= self.minimum_blur_variance
            and confidence >= self.minimum_confidence
            and abs(yaw_ratio) <= self.maximum_yaw_ratio
            and abs(roll_degrees) <= self.maximum_roll_degrees
        )


@dataclass(frozen=True, slots=True)
class FaceObservation:
    embedding: tuple[float, ...]
    confidence: float
    box: tuple[int, int, int, int]
    blur_variance: float
    luma: float
    modality: str


@dataclass(frozen=True, slots=True)
class MatchDecision:
    state: str
    owner_hits: int
    observations: int
    best_score: float | None
    liveness: str = "not_verified"


def frame_luma_and_std(frame, *, cv2_module=None) -> tuple[float, float]:
    """Return (mean_luma, std_dev) scaled to 0..255 for RGB or L8/L16 IR frames."""
    if frame is None or getattr(frame, "size", 0) == 0:
        return 0.0, 0.0
    import numpy as np
    if cv2_module is None:
        import cv2 as cv2_module

    image = frame
    if image.ndim == 3 and image.shape[2] == 3:
        gray = cv2_module.cvtColor(image, cv2_module.COLOR_BGR2GRAY)
    elif image.ndim == 3 and image.shape[2] == 1:
        gray = image[:, :, 0]
    elif image.ndim == 2:
        gray = image
    else:
        return 0.0, 0.0

    if gray.dtype == np.uint16:
        arr = gray.astype(np.float32) * (255.0 / 65535.0)
    else:
        arr = gray.astype(np.float32)
    mean_val, std_val = cv2_module.meanStdDev(arr)
    return float(mean_val[0][0]), float(std_val[0][0])


def normalize_ir_frame(frame, *, cv2_module=None):
    """Normalize L8 or L16 infrared frames into a 3-channel uint8 BGR image for YuNet."""
    if frame is None or getattr(frame, "size", 0) == 0:
        return None
    import numpy as np
    if cv2_module is None:
        import cv2 as cv2_module

    image = frame
    if image.ndim == 3 and image.shape[2] == 3:
        if image.dtype == np.uint8:
            gray = cv2_module.cvtColor(image, cv2_module.COLOR_BGR2GRAY)
        else:
            gray = image[:, :, 0]
    elif image.ndim == 3 and image.shape[2] == 1:
        gray = image[:, :, 0]
    elif image.ndim == 2:
        gray = image
    else:
        return None

    if gray.dtype == np.uint16:
        low, high = np.percentile(gray, (1.0, 99.5))
        if high > low + 1e-3:
            scaled = np.clip((gray.astype(np.float32) - low) * (255.0 / (high - low)), 0, 255)
            gray_u8 = scaled.astype(np.uint8)
        else:
            gray_u8 = (gray >> 8).astype(np.uint8)
    elif gray.dtype != np.uint8:
        gray_u8 = np.clip(gray, 0, 255).astype(np.uint8)
    else:
        gray_u8 = gray

    mean_luma = float(cv2_module.mean(gray_u8)[0])
    if mean_luma < 65.0:
        clahe = cv2_module.createCLAHE(clipLimit=2.2, tileGridSize=(8, 8))
        gray_u8 = clahe.apply(gray_u8)
    return cv2_module.cvtColor(gray_u8, cv2_module.COLOR_GRAY2BGR)


class RetractionDetector:
    """Detects sustained pitch-black near-zero-variance frames when pop-up camera retracts."""

    def __init__(
        self,
        *,
        max_luma: float = 4.0,
        max_std: float = 2.0,
        required_frames: int = 4,
    ):
        if required_frames < 1:
            raise ValueError("required_frames must be positive")
        self.max_luma = float(max_luma)
        self.max_std = float(max_std)
        self.required_frames = int(required_frames)
        self._dark_streak = 0
        self.retracted = False

    def reset(self) -> None:
        self._dark_streak = 0
        self.retracted = False

    def observe(self, frame, *, cv2_module=None) -> bool:
        luma, std = frame_luma_and_std(frame, cv2_module=cv2_module)
        if luma <= self.max_luma and std <= self.max_std:
            self._dark_streak += 1
            if self._dark_streak >= self.required_frames:
                self.retracted = True
        else:
            self._dark_streak = 0
            self.retracted = False
        return self.retracted


class LocalFaceEncoder:
    """YuNet/SFace encoder; no frame or feature leaves the caller's process."""

    def __init__(
        self,
        detector_path,
        recognizer_path,
        *,
        cv2_module=None,
        quality: FaceQualityPolicy | None = None,
    ):
        if cv2_module is None:
            import cv2 as cv2_module
        self.cv2 = cv2_module
        self.quality = quality or FaceQualityPolicy()
        if not detector_path or not recognizer_path:
            raise ValueError("local YuNet and SFace model paths are required")
        if not Path(detector_path).is_file() or not Path(recognizer_path).is_file():
            raise FileNotFoundError("local YuNet/SFace model files are missing")
        self.cv2.setNumThreads(2)
        self.detector = self.cv2.FaceDetectorYN_create(
            str(detector_path), "", (320, 320),
            self.quality.minimum_confidence, 0.3, 5000,
        )
        self.recognizer = self.cv2.FaceRecognizerSF_create(str(recognizer_path), "")

    def analyze(self, frame, modality: str = "rgb") -> tuple[tuple[FaceObservation, ...], float, float, int]:
        """Run modality-independent detection and return (observations, luma, std, raw_faces)."""
        if modality not in ("rgb", "ir"):
            raise ValueError("modality must be RGB or IR")
        if frame is None or getattr(frame, "size", 0) == 0:
            return (), 0.0, 0.0, 0
        cv2 = self.cv2
        luma, std = frame_luma_and_std(frame, cv2_module=cv2)
        if modality == "ir":
            image = normalize_ir_frame(frame, cv2_module=cv2)
            if image is None:
                return (), luma, std, 0
        else:
            image = frame
            if len(image.shape) == 2:
                image = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
            elif len(image.shape) != 3 or image.shape[2] != 3:
                return (), luma, std, 0
            image = self._resize_for_inference(image)
            if luma < self.quality.low_light_luma:
                image = self._enhance_luma(image)
        height, width = image.shape[:2]
        self.detector.setInputSize((width, height))
        _status, faces = self.detector.detect(image)
        if faces is None:
            return (), luma, std, 0
        raw_count = len(faces)
        if raw_count != 1:
            return (), luma, std, raw_count
        results = []
        for face in faces:
            x, y, box_width, box_height = (float(item) for item in face[:4])
            confidence = float(face[-1])
            blur = self._blur_variance(image, x, y, box_width, box_height)
            yaw, roll = self._pose(face)
            if not self.quality.accepted(
                width=box_width,
                height=box_height,
                blur_variance=blur,
                confidence=confidence,
                yaw_ratio=yaw,
                roll_degrees=roll,
            ):
                continue
            aligned = self.recognizer.alignCrop(image, face)
            feature = self.recognizer.feature(aligned).reshape(-1).tolist()
            try:
                embedding = normalize_embedding(feature)
            except ValueError:
                continue
            results.append(FaceObservation(
                embedding=embedding,
                confidence=confidence,
                box=(int(x), int(y), int(box_width), int(box_height)),
                blur_variance=blur,
                luma=luma,
                modality=modality,
            ))
        return tuple(results), luma, std, raw_count

    def observations(self, frame, modality: str = "rgb") -> tuple[FaceObservation, ...]:
        obs, _luma, _std, _raw = self.analyze(frame, modality=modality)
        return obs

    def embedding(self, frame, modality: str = "rgb"):
        observations = self.observations(frame, modality=modality)
        return list(observations[0].embedding) if len(observations) == 1 else None

    def _resize_for_inference(self, image):
        height, width = image.shape[:2]
        if width <= 640 and height <= 480:
            return image
        scale = min(640 / width, 480 / height)
        return self.cv2.resize(
            image, (max(1, round(width * scale)), max(1, round(height * scale))),
            interpolation=self.cv2.INTER_AREA,
        )

    def _luma(self, image) -> float:
        y_channel = self.cv2.cvtColor(image, self.cv2.COLOR_BGR2YCrCb)[:, :, 0]
        return float(self.cv2.mean(y_channel)[0])

    def _enhance_luma(self, image):
        cv2 = self.cv2
        ycrcb = cv2.cvtColor(image, cv2.COLOR_BGR2YCrCb)
        y, cr, cb = cv2.split(ycrcb)
        clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
        return cv2.cvtColor(cv2.merge((clahe.apply(y), cr, cb)), cv2.COLOR_YCrCb2BGR)

    def _blur_variance(self, image, x: float, y: float, width: float, height: float) -> float:
        cv2 = self.cv2
        image_height, image_width = image.shape[:2]
        left = max(0, int(x))
        top = max(0, int(y))
        right = min(image_width, int(x + width))
        bottom = min(image_height, int(y + height))
        crop = image[top:bottom, left:right]
        if crop.size == 0:
            return 0.0
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        return float(cv2.Laplacian(gray, cv2.CV_64F).var())

    @staticmethod
    def _pose(face) -> tuple[float, float]:
        try:
            left_eye = (float(face[4]), float(face[5]))
            right_eye = (float(face[6]), float(face[7]))
            nose_x = float(face[8])
            eye_distance = math.hypot(
                right_eye[0] - left_eye[0], right_eye[1] - left_eye[1]
            )
            if eye_distance <= 1e-6:
                return math.inf, math.inf
            midpoint = (left_eye[0] + right_eye[0]) / 2.0
            yaw_ratio = (nose_x - midpoint) / eye_distance
            roll = math.degrees(math.atan2(
                right_eye[1] - left_eye[1],
                right_eye[0] - left_eye[0],
            ))
            return yaw_ratio, roll
        except (IndexError, TypeError, ValueError):
            return math.inf, math.inf


class MultiObservationMatcher:
    """K-of-N owner voting; matching remains presence-only, never authentication."""

    def __init__(
        self,
        *,
        high_confidence: float = 0.42,
        uncertain_low: float = 0.32,
        required_hits: int = 3,
        window_size: int = 5,
        window_seconds: float = 3.5,
    ):
        if (
            any(isinstance(value, bool) for value in (high_confidence, uncertain_low))
            or not 0 <= uncertain_low < high_confidence <= 1
        ):
            raise ValueError("identity thresholds are inconsistent")
        if type(required_hits) is not int or type(window_size) is not int:
            raise ValueError("identity vote counts must be integers")
        if (
            required_hits < 1 or window_size < required_hits
            or isinstance(window_seconds, bool)
            or not isinstance(window_seconds, (int, float))
            or not math.isfinite(window_seconds) or window_seconds <= 0
        ):
            raise ValueError("identity vote window is invalid")
        self.high_confidence = high_confidence
        self.uncertain_low = uncertain_low
        self.required_hits = required_hits
        self.window_size = window_size
        self.window_seconds = float(window_seconds)
        self._scores: deque[tuple[float, float | None]] = deque(maxlen=window_size)

    def observe(self, score: float | None, now: float | None = None) -> MatchDecision:
        now = time.monotonic() if now is None else now
        if (
            isinstance(now, bool) or not isinstance(now, (int, float))
            or not math.isfinite(now) or now < 0
        ):
            raise ValueError("match time must be finite and non-negative")
        if score is not None and (
            isinstance(score, bool) or not isinstance(score, (int, float))
            or not math.isfinite(score) or not -1 <= score <= 1
        ):
            raise ValueError("similarity must be finite and between -1 and 1")
        if self._scores and now < self._scores[-1][0]:
            raise ValueError("match observations must be monotonic")
        self._scores.append((float(now), None if score is None else float(score)))
        while self._scores and now - self._scores[0][0] > self.window_seconds:
            self._scores.popleft()
        hits = sum(
            value is not None and value >= self.high_confidence
            for _, value in self._scores
        )
        valid = [value for _, value in self._scores if value is not None]
        best = max(valid) if valid else None
        if hits >= self.required_hits:
            state = "OWNER_CONFIRMED"
        elif (
            len(valid) >= self.required_hits
            and all(value < self.uncertain_low for value in valid)
        ):
            state = "UNIDENTIFIED_PERSON"
        elif valid:
            state = "RECOGNIZING"
        else:
            state = "NO_FACE"
        return MatchDecision(state, hits, len(self._scores), best)

    def reset(self) -> None:
        self._scores.clear()


class MotionGate:
    """Low-cost 160x90 motion gate; callers still run periodic face heartbeats."""

    def __init__(self, *, threshold: float = 5.0, background_alpha: float = 0.03):
        if isinstance(threshold, bool) or not math.isfinite(threshold) or threshold < 0:
            raise ValueError("motion threshold must be finite and non-negative")
        if (
            isinstance(background_alpha, bool)
            or not math.isfinite(background_alpha)
            or not 0 < background_alpha <= 1
        ):
            raise ValueError("background alpha must be between zero and one")
        self.threshold = float(threshold)
        self.background_alpha = float(background_alpha)
        self._background = None

    def reset(self) -> None:
        self._background = None

    def observe(self, frame) -> bool:
        if frame is None or getattr(frame, "size", 0) == 0:
            return False
        import cv2
        image = frame
        if len(image.shape) == 3:
            image = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        small = cv2.resize(image, (160, 90), interpolation=cv2.INTER_AREA)
        current = small.astype("float32")
        if self._background is None:
            self._background = current
            return True
        difference = cv2.absdiff(current, self._background)
        motion = float(cv2.mean(difference)[0]) >= self.threshold
        cv2.accumulateWeighted(current, self._background, self.background_alpha)
        return motion


class AdaptiveInferencePolicy:
    """State-aware inference cadence and conditional person-detector gate."""

    _PAUSED = {
        PresenceState.DISABLED,
        PresenceState.CAMERA_RETRACTED_OR_COVERED,
        PresenceState.PAUSED_OS_LOCKED,
        PresenceState.PAUSED_DISPLAY_OFF,
        PresenceState.PAUSED_OS_SLEEPING,
    }

    def __init__(self, heartbeat_seconds: float = 5.0):
        if not math.isfinite(heartbeat_seconds) or heartbeat_seconds <= 0:
            raise ValueError("heartbeat interval must be positive")
        self.heartbeat_seconds = float(heartbeat_seconds)
        self._last_inference: float | None = None

    def inference_due(
        self, state: PresenceState, now: float, *, motion: bool
    ) -> bool:
        if state in self._PAUSED:
            return False
        if (
            type(motion) is not bool
            or isinstance(now, bool)
            or not isinstance(now, (int, float))
            or not math.isfinite(now)
        ):
            raise ValueError("motion must be boolean and time finite")
        if self._last_inference is not None and now < self._last_inference:
            raise ValueError("inference times must be monotonic")
        if state in (PresenceState.NO_PERSON, PresenceState.OWNER_ABSENT):
            if self._last_inference is None:
                self._last_inference = float(now)
                return True
            elapsed = now - self._last_inference
            if motion and elapsed >= 0.5:
                self._last_inference = float(now)
                return True
            if elapsed >= self.heartbeat_seconds:
                self._last_inference = float(now)
                return True
            return False
        intervals = {
            PresenceState.RECOGNIZING: 1.0 / 6.0,
            PresenceState.OWNER_CONFIRMED: 1.0 / 6.0,
            PresenceState.OWNER_PRESENT: 1.0,
            PresenceState.OWNER_OBSCURED: 1.0,
        }
        interval = intervals.get(state, 1.0 / 1.5)
        if self._last_inference is None or now - self._last_inference >= interval:
            self._last_inference = now
            return True
        return False

    @staticmethod
    def person_detector_due(
        *, face_detected: bool, motion: bool, state: PresenceState
    ) -> bool:
        return (
            not face_detected
            and (
                motion
                or state in (PresenceState.OWNER_PRESENT, PresenceState.OWNER_OBSCURED)
            )
        )


class PersonDetector:
    """CPU-bounded upper-body/profile detector gated by AdaptiveInferencePolicy."""

    def __init__(self, *, cv2_module=None):
        if cv2_module is None:
            import cv2 as cv2_module
        self.cv2 = cv2_module
        self._upper = self.cv2.CascadeClassifier(
            self.cv2.data.haarcascades + "haarcascade_upperbody.xml"
        )
        self._profile = self.cv2.CascadeClassifier(
            self.cv2.data.haarcascades + "haarcascade_profileface.xml"
        )

    def detect(self, frame) -> bool:
        if frame is None or getattr(frame, "size", 0) == 0:
            return False
        cv2 = self.cv2
        image = frame
        if len(image.shape) == 3:
            image = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        elif len(image.shape) != 2:
            return False
        height, width = image.shape[:2]
        target_w = 320
        target_h = max(1, round(height * (target_w / max(1, width))))
        small = cv2.resize(image, (target_w, target_h), interpolation=cv2.INTER_AREA)
        if not self._profile.empty():
            profiles = self._profile.detectMultiScale(
                small, scaleFactor=1.15, minNeighbors=4, minSize=(36, 36),
            )
            if len(profiles) > 0:
                return True
        if not self._upper.empty():
            bodies = self._upper.detectMultiScale(
                small, scaleFactor=1.15, minNeighbors=3, minSize=(48, 48),
            )
            if len(bodies) > 0:
                return True
        return False
