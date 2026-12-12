"""Deterministic presence state machine with explicit absence hysteresis."""
from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum


class PresenceState(str, Enum):
    DISABLED = "DISABLED"
    CAMERA_UNAVAILABLE = "CAMERA_UNAVAILABLE"
    CAMERA_RECOVERING = "CAMERA_RECOVERING"
    CAMERA_RETRACTED_OR_COVERED = "CAMERA_RETRACTED_OR_COVERED"
    PAUSED_OS_LOCKED = "PAUSED_OS_LOCKED"
    PAUSED_DISPLAY_OFF = "PAUSED_DISPLAY_OFF"
    PAUSED_OS_SLEEPING = "PAUSED_OS_SLEEPING"
    NO_PERSON = "NO_PERSON"
    UNIDENTIFIED_PERSON = "UNIDENTIFIED_PERSON"
    RECOGNIZING = "RECOGNIZING"
    OWNER_CONFIRMED = "OWNER_CONFIRMED"
    OWNER_PRESENT = "OWNER_PRESENT"
    OWNER_OBSCURED = "OWNER_OBSCURED"
    OWNER_ABSENT = "OWNER_ABSENT"
    OWNER_RETURNING = "OWNER_RETURNING"


@dataclass(frozen=True, slots=True)
class PresenceObservation:
    now: float
    camera_available: bool = True
    camera_retracted: bool = False
    os_locked: bool = False
    display_off: bool = False
    os_sleeping: bool = False
    face_detected: bool = False
    person_detected: bool = False
    owner_match: bool = False
    unidentified: bool = False

    def __post_init__(self) -> None:
        if (
            isinstance(self.now, bool)
            or not isinstance(self.now, (int, float))
            or not math.isfinite(self.now)
            or self.now < 0
        ):
            raise ValueError("observation time must be finite and non-negative")
        for field in (
            "camera_available", "camera_retracted", "os_locked", "display_off",
            "os_sleeping", "face_detected", "person_detected", "owner_match", "unidentified",
        ):
            if type(getattr(self, field)) is not bool:
                raise ValueError(f"{field} must be a boolean")
        if self.owner_match and self.unidentified:
            raise ValueError("one observation cannot confirm both owner and unknown")


@dataclass(frozen=True, slots=True)
class PresenceTransition:
    state: PresenceState
    transitions: tuple[PresenceState, ...]
    genuine_arrival: bool = False
    reason: str = ""
    absence_duration_seconds: float | None = None


class PresenceStateMachine:
    """Pure state policy; time is injected so all transitions are testable."""

    def __init__(
        self,
        *,
        absence_grace_seconds: float = 60.0,
        min_absence_for_greeting_seconds: float = 300.0,
        camera_recovery_continuity_seconds: float = 120.0,
        restart_continuity_seconds: float = 180.0,
    ):
        limits = (
            absence_grace_seconds,
            min_absence_for_greeting_seconds,
            camera_recovery_continuity_seconds,
            restart_continuity_seconds,
        )
        if any(
            isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or value < 0
            for value in limits
        ):
            raise ValueError("presence timing limits must be finite and non-negative")
        self.absence_grace_seconds = float(absence_grace_seconds)
        self.min_absence_for_greeting_seconds = float(min_absence_for_greeting_seconds)
        self.camera_recovery_continuity_seconds = float(camera_recovery_continuity_seconds)
        self.restart_continuity_seconds = float(restart_continuity_seconds)
        self.state = PresenceState.DISABLED
        self.enabled = False
        self._session_open = False
        self._last_seen_at: float | None = None
        self._absence_started_at: float | None = None
        self._session_ended_at: float | None = None
        self._camera_lost_at: float | None = None
        self._retracted_at: float | None = None
        self._pause_started_at: float | None = None
        self._last_time: float | None = None

    @property
    def session_open(self) -> bool:
        return self._session_open

    @property
    def last_seen_at(self) -> float | None:
        return self._last_seen_at

    @property
    def session_ended_at(self) -> float | None:
        return self._session_ended_at

    def enable(self, enabled: bool, now: float) -> PresenceTransition:
        self._check_time(now)
        if type(enabled) is not bool:
            raise ValueError("enabled must be a boolean")
        self.enabled = enabled
        if enabled:
            return self._set_state(PresenceState.NO_PERSON)
        self._session_open = False
        self._absence_started_at = None
        self._camera_lost_at = None
        self._retracted_at = None
        self._pause_started_at = None
        return self._set_state(PresenceState.DISABLED)

    def restore_session(self, *, last_seen_at: float, greeted: bool, now: float) -> bool:
        """Restore only a recent, already-greeted session after process restart."""
        self._check_time(now)
        if (
            isinstance(last_seen_at, bool)
            or not isinstance(last_seen_at, (int, float))
            or not math.isfinite(last_seen_at)
            or last_seen_at < 0
            or type(greeted) is not bool
        ):
            raise ValueError("invalid persisted presence session")
        if (
            not greeted
            or now < last_seen_at
            or now - last_seen_at > self.restart_continuity_seconds
        ):
            self._session_open = False
            self._session_ended_at = now
            return False
        self._session_open = True
        self._last_seen_at = float(last_seen_at)
        self._absence_started_at = now
        self.state = PresenceState.OWNER_OBSCURED
        return True

    def restore_closed_session(self, *, ended_at: float, now: float) -> None:
        self._check_time(now)
        if (
            isinstance(ended_at, bool)
            or not isinstance(ended_at, (int, float))
            or not math.isfinite(ended_at)
            or ended_at < 0
            or ended_at > now
        ):
            raise ValueError("invalid persisted session end time")
        self._session_open = False
        self._session_ended_at = float(ended_at)

    def observe(self, observation: PresenceObservation) -> PresenceTransition:
        self._check_time(observation.now)
        now = float(observation.now)
        if not self.enabled:
            return self._set_state(PresenceState.DISABLED)
        if observation.os_sleeping:
            return self._pause(PresenceState.PAUSED_OS_SLEEPING, now)
        if observation.os_locked:
            return self._pause(PresenceState.PAUSED_OS_LOCKED, now)
        if observation.display_off:
            return self._pause(PresenceState.PAUSED_DISPLAY_OFF, now)

        if self.state in (
            PresenceState.PAUSED_OS_LOCKED, PresenceState.PAUSED_DISPLAY_OFF,
            PresenceState.PAUSED_OS_SLEEPING,
        ):
            self._resume_pause(now)

        if observation.camera_retracted:
            return self._camera_retracted(now)
        if self.state == PresenceState.CAMERA_RETRACTED_OR_COVERED:
            self._retracted_at = None
            if self._session_open:
                self._absence_started_at = None
        if not observation.camera_available:
            return self._camera_lost(now)
        if self.state == PresenceState.CAMERA_RECOVERING:
            return self._camera_recovered(observation)
        self._camera_lost_at = None

        if observation.owner_match:
            return self._owner_seen(now)
        if observation.unidentified:
            if self._session_open:
                return self._owner_missing(now, person_detected=True)
            return self._set_state(PresenceState.UNIDENTIFIED_PERSON)
        if observation.face_detected or observation.person_detected:
            if self._session_open:
                return self._owner_missing(now, person_detected=True)
            return self._set_state(PresenceState.RECOGNIZING)
        if self._session_open:
            return self._owner_missing(now, person_detected=False)
        return self._set_state(PresenceState.NO_PERSON)

    def tick(self, now: float) -> PresenceTransition:
        """Advance grace/recovery timers when no new camera observation arrives."""
        self._check_time(now)
        if not self.enabled:
            return self._set_state(PresenceState.DISABLED)
        if (
            self.state == PresenceState.CAMERA_RECOVERING
            and self._camera_lost_at is not None
            and now - self._camera_lost_at >= self.camera_recovery_continuity_seconds
        ):
            self._close_session(now)
            return self._set_state(PresenceState.CAMERA_UNAVAILABLE)
        if (
            self.state == PresenceState.OWNER_OBSCURED
            and self._absence_started_at is not None
            and now - self._absence_started_at >= self.absence_grace_seconds
        ):
            self._close_session(now)
            return self._set_state(PresenceState.OWNER_ABSENT)
        return PresenceTransition(self.state, ())

    def _owner_seen(self, now: float) -> PresenceTransition:
        transitions: list[PresenceState] = []
        genuine_arrival = False
        absence_duration = (
            max(0.0, now - self._session_ended_at)
            if self._session_ended_at is not None else None
        )
        if self.state in (PresenceState.CAMERA_RECOVERING, PresenceState.OWNER_OBSCURED):
            if (
                self._camera_lost_at is not None
                and now - self._camera_lost_at <= self.camera_recovery_continuity_seconds
                and self._session_open
            ):
                self._camera_lost_at = None
                self._absence_started_at = None
                self._last_seen_at = now
                return self._set_state(PresenceState.OWNER_PRESENT)
            if self._session_open and self._absence_started_at is not None:
                self._absence_started_at = None
                self._last_seen_at = now
                return self._set_state(PresenceState.OWNER_PRESENT)

        if not self._session_open:
            self.state = PresenceState.OWNER_CONFIRMED
            transitions.append(PresenceState.OWNER_CONFIRMED)
            if self._session_ended_at is None:
                reason = "startup_arrival"
                genuine_arrival = True
            elif now - self._session_ended_at >= self.min_absence_for_greeting_seconds:
                reason = "arrival_after_absence"
                self.state = PresenceState.OWNER_RETURNING
                transitions.append(PresenceState.OWNER_RETURNING)
                genuine_arrival = True
            else:
                reason = "brief_return"
            self._session_open = True
        else:
            reason = ""
        self._last_seen_at = now
        self._absence_started_at = None
        self._camera_lost_at = None
        self._session_ended_at = None
        self.state = PresenceState.OWNER_PRESENT
        transitions.append(PresenceState.OWNER_PRESENT)
        return PresenceTransition(
            self.state, tuple(transitions), genuine_arrival, reason,
            absence_duration,
        )

    def _owner_missing(self, now: float, *, person_detected: bool) -> PresenceTransition:
        if not self._session_open:
            return self._set_state(PresenceState.RECOGNIZING)
        if person_detected:
            self._absence_started_at = None
            return self._set_state(PresenceState.OWNER_OBSCURED)
        if self._absence_started_at is None:
            self._absence_started_at = now
        if now - self._absence_started_at >= self.absence_grace_seconds:
            self._close_session(now)
            return self._set_state(PresenceState.OWNER_ABSENT)
        return self._set_state(PresenceState.OWNER_OBSCURED)

    def _camera_lost(self, now: float) -> PresenceTransition:
        if self._camera_lost_at is None:
            self._camera_lost_at = now
        if self._session_open:
            if now - self._camera_lost_at >= self.camera_recovery_continuity_seconds:
                self._close_session(now)
                return self._set_state(PresenceState.CAMERA_UNAVAILABLE)
            return self._set_state(PresenceState.CAMERA_RECOVERING)
        return self._set_state(PresenceState.CAMERA_UNAVAILABLE)

    def _camera_retracted(self, now: float) -> PresenceTransition:
        if self._retracted_at is None:
            self._retracted_at = now
        self._absence_started_at = None
        self._camera_lost_at = None
        return self._set_state(PresenceState.CAMERA_RETRACTED_OR_COVERED)

    def _camera_recovered(
        self, observation: PresenceObservation
    ) -> PresenceTransition:
        now = float(observation.now)
        if (
            self._camera_lost_at is not None
            and now - self._camera_lost_at > self.camera_recovery_continuity_seconds
        ):
            self._close_session(now)
            self._camera_lost_at = None
            if observation.owner_match:
                return self._owner_seen(now)
            return self._set_state(PresenceState.RECOGNIZING if observation.face_detected
                                   or observation.person_detected else PresenceState.NO_PERSON)
        if observation.owner_match:
            return self._owner_seen(now)
        if self._session_open:
            return self._set_state(PresenceState.CAMERA_RECOVERING)
        return self._set_state(PresenceState.NO_PERSON)

    def _pause(self, state: PresenceState, now: float) -> PresenceTransition:
        if self._pause_started_at is None:
            self._pause_started_at = now
        return self._set_state(state)

    def _resume_pause(self, now: float) -> None:
        paused_at = self._pause_started_at
        self._pause_started_at = None
        if paused_at is None:
            return
        duration = max(0.0, now - paused_at)
        if self._session_open and duration >= self.absence_grace_seconds:
            self._close_session(paused_at)
        elif self._session_open:
            self._absence_started_at = None

    def _close_session(self, now: float) -> None:
        if self._session_open:
            self._session_open = False
            self._session_ended_at = now
        self._absence_started_at = None
        self._camera_lost_at = None
        self._retracted_at = None

    def _set_state(self, state: PresenceState) -> PresenceTransition:
        previous = self.state
        self.state = state
        transitions = () if previous == state else (state,)
        return PresenceTransition(state, transitions)

    def _check_time(self, now: float) -> None:
        if (
            isinstance(now, bool) or not isinstance(now, (int, float))
            or not math.isfinite(now) or now < 0
        ):
            raise ValueError("time must be finite and non-negative")
        if self._last_time is not None and now < self._last_time:
            raise ValueError("presence observations must use monotonic time")
        self._last_time = float(now)
