"""Renderer-independent transient runtime state for spatial domain objects."""
from __future__ import annotations

import threading
from dataclasses import dataclass
from enum import Enum

from gui.spatial.graph_models import (
    DomainGraphSnapshot,
    JSONObject,
    validate_json_payload,
)


SCHEMA_VERSION = 1
DEFAULT_MAX_PAYLOAD_BYTES = 1_000_000
DEFAULT_MAX_PAYLOAD_DEPTH = 64


class RuntimeStateError(Exception):
    """A runtime state model or operation is invalid."""


class RuntimeReferenceError(RuntimeStateError):
    """Runtime state refers to a stale or missing domain object."""


class RuntimeStatus(str, Enum):
    IDLE = "idle"
    ACTIVE = "active"
    PAUSED = "paused"
    COMPLETED = "completed"
    ERROR = "error"


def _validate_id(value: object, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise RuntimeStateError(f"{label} must be a non-empty string")
    if len(value) > 128:
        raise RuntimeStateError(f"{label} must contain at most 128 characters")
    if not value[0].isascii() or not value[0].isalnum():
        raise RuntimeStateError(f"{label} must start with an ASCII letter or digit")
    if any(
        not (char.isascii() and (char.isalnum() or char in "_.:-"))
        for char in value
    ):
        raise RuntimeStateError(
            f"{label} may contain only ASCII letters, digits, '.', '_', ':' or '-'"
        )
    return value


@dataclass(frozen=True, slots=True)
class RuntimeObjectState:
    scope_id: str
    domain_object_id: str
    status: RuntimeStatus
    values: JSONObject
    revision: int = 0

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "scope_id", _validate_id(self.scope_id, "runtime scope ID")
        )
        object.__setattr__(
            self,
            "domain_object_id",
            _validate_id(self.domain_object_id, "runtime domain object ID"),
        )
        if isinstance(self.status, RuntimeStatus):
            status = self.status
        elif isinstance(self.status, str):
            try:
                status = RuntimeStatus(self.status)
            except ValueError as exc:
                raise RuntimeStateError(f"invalid runtime status: {self.status}") from exc
        else:
            raise RuntimeStateError("runtime status must be a RuntimeStatus or string")
        object.__setattr__(self, "status", status)
        if isinstance(self.revision, bool) or not isinstance(self.revision, int) or self.revision < 0:
            raise RuntimeStateError("runtime state revision must be a non-negative integer")
        try:
            copied = validate_json_payload(
                self.values,
                label="runtime values",
                max_bytes=DEFAULT_MAX_PAYLOAD_BYTES,
                max_depth=DEFAULT_MAX_PAYLOAD_DEPTH,
                error_type=RuntimeStateError,
            )
        except TypeError as exc:
            raise RuntimeStateError("runtime values must be a JSON object") from exc
        object.__setattr__(self, "values", copied)

    def to_dict(self) -> dict:
        return {
            "scope_id": self.scope_id,
            "domain_object_id": self.domain_object_id,
            "status": self.status.value,
            "values": validate_json_payload(
                self.values,
                label="runtime values",
                max_bytes=DEFAULT_MAX_PAYLOAD_BYTES,
                max_depth=DEFAULT_MAX_PAYLOAD_DEPTH,
                error_type=RuntimeStateError,
            ),
            "revision": self.revision,
        }

    @classmethod
    def from_dict(cls, data: object) -> RuntimeObjectState:
        record = _require_record(
            data,
            required={"scope_id", "domain_object_id", "status"},
            allowed={"scope_id", "domain_object_id", "status", "values", "revision"},
            label="runtime object state",
        )
        return cls(
            scope_id=record["scope_id"],
            domain_object_id=record["domain_object_id"],
            status=record["status"],
            values=record.get("values", {}),
            revision=record.get("revision", 0),
        )


@dataclass(frozen=True, slots=True)
class RuntimeStateSnapshot:
    revision: int
    states: tuple[RuntimeObjectState, ...]

    def __post_init__(self) -> None:
        if isinstance(self.revision, bool) or not isinstance(self.revision, int) or self.revision < 0:
            raise RuntimeStateError("runtime snapshot revision must be a non-negative integer")
        copied = tuple(
            item if isinstance(item, RuntimeObjectState)
            else RuntimeObjectState.from_dict(item)
            for item in self.states
        )
        object.__setattr__(self, "states", copied)

    def to_dict(self) -> dict:
        return {
            "schema_version": SCHEMA_VERSION,
            "revision": self.revision,
            "states": [
                state.to_dict()
                for state in sorted(
                    self.states,
                    key=lambda item: (item.scope_id, item.domain_object_id),
                )
            ],
        }

    @classmethod
    def from_dict(cls, data: object) -> RuntimeStateSnapshot:
        if type(data) is not dict:
            raise RuntimeStateError("runtime snapshot must be an object")
        required = {"schema_version", "revision", "states"}
        if data.keys() - required or required - data.keys():
            raise RuntimeStateError(
                "runtime snapshot fields must be schema_version, revision and states"
            )
        schema_version = data["schema_version"]
        if isinstance(schema_version, bool) or not isinstance(schema_version, int):
            raise RuntimeStateError("schema_version must be an integer")
        if schema_version != SCHEMA_VERSION:
            raise RuntimeStateError(
                f"unsupported runtime schema version: {schema_version}"
            )
        if type(data["states"]) is not list:
            raise RuntimeStateError("runtime snapshot states must be a list")
        states = tuple(
            RuntimeObjectState.from_dict(record)
            for record in data["states"]
        )
        keys = {(state.scope_id, state.domain_object_id) for state in states}
        if len(keys) != len(states):
            raise RuntimeStateError("runtime snapshot contains duplicate states")
        return cls(revision=data["revision"], states=states)


class RuntimeStateManager:
    """Thread-safe scoped runtime values, independent of presentation geometry."""

    def __init__(
        self,
        *,
        max_payload_bytes: int = DEFAULT_MAX_PAYLOAD_BYTES,
        max_payload_depth: int = DEFAULT_MAX_PAYLOAD_DEPTH,
    ) -> None:
        if isinstance(max_payload_bytes, bool) or not isinstance(max_payload_bytes, int) or max_payload_bytes <= 0:
            raise RuntimeStateError("max_payload_bytes must be a positive integer")
        if isinstance(max_payload_depth, bool) or not isinstance(max_payload_depth, int) or max_payload_depth <= 0:
            raise RuntimeStateError("max_payload_depth must be a positive integer")
        self._lock = threading.RLock()
        self._revision = 0
        self._max_payload_bytes = max_payload_bytes
        self._max_payload_depth = max_payload_depth
        self._states: dict[tuple[str, str], RuntimeObjectState] = {}

    @property
    def revision(self) -> int:
        with self._lock:
            return self._revision

    def _check_payload(self, values: dict, label: str) -> dict:
        return validate_json_payload(
            values,
            label=label,
            max_bytes=self._max_payload_bytes,
            max_depth=self._max_payload_depth,
            error_type=RuntimeStateError,
        )

    @staticmethod
    def _copy_state(state: RuntimeObjectState) -> RuntimeObjectState:
        return RuntimeObjectState.from_dict(state.to_dict())

    def set_state(
        self,
        scope_id: str,
        domain_object_id: str,
        status: RuntimeStatus | str,
        values: dict | None = None,
    ) -> RuntimeObjectState:
        scope_id = _validate_id(scope_id, "runtime scope ID")
        domain_object_id = _validate_id(
            domain_object_id, "runtime domain object ID"
        )
        try:
            candidate_status = (
                status
                if isinstance(status, RuntimeStatus)
                else RuntimeStatus(status)
            )
        except (TypeError, ValueError) as exc:
            raise RuntimeStateError(f"invalid runtime status: {status}") from exc
        checked_values = self._check_payload(
            {} if values is None else values,
            "runtime values",
        )
        key = (scope_id, domain_object_id)
        with self._lock:
            old = self._states.get(key)
            if (
                old is not None
                and old.status == candidate_status
                and old.values == checked_values
            ):
                return self._copy_state(old)
            state_revision = 1 if old is None else old.revision + 1
            state = RuntimeObjectState(
                scope_id=scope_id,
                domain_object_id=domain_object_id,
                status=candidate_status,
                values=checked_values,
                revision=state_revision,
            )
            self._states[key] = state
            self._revision += 1
            return self._copy_state(state)

    def get_state(
        self,
        scope_id: str,
        domain_object_id: str,
    ) -> RuntimeObjectState | None:
        scope_id = _validate_id(scope_id, "runtime scope ID")
        domain_object_id = _validate_id(
            domain_object_id, "runtime domain object ID"
        )
        with self._lock:
            state = self._states.get((scope_id, domain_object_id))
            return self._copy_state(state) if state else None

    def get_states_for_scope(
        self,
        scope_id: str,
    ) -> tuple[RuntimeObjectState, ...]:
        scope_id = _validate_id(scope_id, "runtime scope ID")
        with self._lock:
            states = [
                state
                for (state_scope, _), state in self._states.items()
                if state_scope == scope_id
            ]
            return tuple(
                self._copy_state(state)
                for state in sorted(states, key=lambda item: item.domain_object_id)
            )

    def get_states_for_domain(
        self,
        domain_object_id: str,
    ) -> tuple[RuntimeObjectState, ...]:
        domain_object_id = _validate_id(
            domain_object_id, "runtime domain object ID"
        )
        with self._lock:
            states = [
                state
                for (_, state_domain), state in self._states.items()
                if state_domain == domain_object_id
            ]
            return tuple(
                self._copy_state(state)
                for state in sorted(states, key=lambda item: item.scope_id)
            )

    def update_values(
        self,
        scope_id: str,
        domain_object_id: str,
        changes: dict,
    ) -> RuntimeObjectState:
        scope_id = _validate_id(scope_id, "runtime scope ID")
        domain_object_id = _validate_id(
            domain_object_id, "runtime domain object ID"
        )
        if type(changes) is not dict:
            raise RuntimeStateError("runtime value changes must be a dictionary")
        checked_changes = self._check_payload(changes, "runtime value changes")
        key = (scope_id, domain_object_id)
        with self._lock:
            old = self._states.get(key)
            if old is None:
                raise KeyError(
                    f"runtime state not found: {scope_id}/{domain_object_id}"
                )
            updated_values = dict(old.values)
            updated_values.update(checked_changes)
            if updated_values == old.values:
                return self._copy_state(old)
            checked_values = self._check_payload(updated_values, "runtime values")
            state = RuntimeObjectState(
                scope_id=old.scope_id,
                domain_object_id=old.domain_object_id,
                status=old.status,
                values=checked_values,
                revision=old.revision + 1,
            )
            self._states[key] = state
            self._revision += 1
            return self._copy_state(state)

    def set_status(
        self,
        scope_id: str,
        domain_object_id: str,
        status: RuntimeStatus | str,
    ) -> RuntimeObjectState:
        scope_id = _validate_id(scope_id, "runtime scope ID")
        domain_object_id = _validate_id(
            domain_object_id, "runtime domain object ID"
        )
        try:
            checked_status = (
                status if isinstance(status, RuntimeStatus)
                else RuntimeStatus(status)
            )
        except (TypeError, ValueError) as exc:
            raise RuntimeStateError(f"invalid runtime status: {status}") from exc
        key = (scope_id, domain_object_id)
        with self._lock:
            old = self._states.get(key)
            if old is None:
                raise KeyError(
                    f"runtime state not found: {scope_id}/{domain_object_id}"
                )
            if old.status == checked_status:
                return self._copy_state(old)
            state = RuntimeObjectState(
                scope_id=old.scope_id,
                domain_object_id=old.domain_object_id,
                status=checked_status,
                values=old.values,
                revision=old.revision + 1,
            )
            self._states[key] = state
            self._revision += 1
            return self._copy_state(state)

    def remove_state(
        self,
        scope_id: str,
        domain_object_id: str,
    ) -> RuntimeObjectState | None:
        scope_id = _validate_id(scope_id, "runtime scope ID")
        domain_object_id = _validate_id(
            domain_object_id, "runtime domain object ID"
        )
        with self._lock:
            state = self._states.pop((scope_id, domain_object_id), None)
            if state is None:
                return None
            self._revision += 1
            return self._copy_state(state)

    def snapshot(self) -> RuntimeStateSnapshot:
        with self._lock:
            states = tuple(
                self._copy_state(self._states[key])
                for key in sorted(self._states)
            )
            return RuntimeStateSnapshot(
                revision=self._revision,
                states=states,
            )

    def validate_against(
        self,
        domain_graph_snapshot: DomainGraphSnapshot,
    ) -> None:
        if not isinstance(domain_graph_snapshot, DomainGraphSnapshot):
            raise RuntimeStateError(
                "domain_graph_snapshot must be a DomainGraphSnapshot"
            )
        domain_ids = {node.id for node in domain_graph_snapshot.nodes}
        with self._lock:
            stale = sorted({
                f"{scope_id}/{domain_object_id}"
                for (scope_id, domain_object_id) in self._states
                if domain_object_id not in domain_ids
            })
        if stale:
            raise RuntimeReferenceError(
                "stale runtime domain references: " + ", ".join(stale)
            )

    def validate(self) -> None:
        with self._lock:
            if isinstance(self._revision, bool) or not isinstance(self._revision, int) or self._revision < 0:
                raise RuntimeStateError("runtime revision is invalid")
            for key, state in self._states.items():
                if not isinstance(state, RuntimeObjectState):
                    raise RuntimeStateError("invalid runtime state record")
                if key != (state.scope_id, state.domain_object_id):
                    raise RuntimeStateError("runtime composite key is inconsistent")
                self._check_payload(state.values, "runtime values")

    def to_dict(self) -> dict:
        snapshot = self.snapshot()
        return snapshot.to_dict()

    @classmethod
    def from_dict(
        cls,
        data: object,
        *,
        max_payload_bytes: int = DEFAULT_MAX_PAYLOAD_BYTES,
        max_payload_depth: int = DEFAULT_MAX_PAYLOAD_DEPTH,
    ) -> RuntimeStateManager:
        if type(data) is not dict:
            raise RuntimeStateError("serialized runtime state must be an object")
        if any(type(key) is not str for key in data):
            raise RuntimeStateError("serialized runtime state must use string field names")
        required = {"schema_version", "revision", "states"}
        missing = required - data.keys()
        extra = data.keys() - required
        if missing:
            raise RuntimeStateError(
                f"serialized runtime state is missing fields: "
                f"{', '.join(sorted(missing))}"
            )
        if extra:
            raise RuntimeStateError(
                f"serialized runtime state has unsupported fields: "
                f"{', '.join(sorted(extra))}"
            )
        schema_version = data["schema_version"]
        if isinstance(schema_version, bool) or not isinstance(schema_version, int):
            raise RuntimeStateError("schema_version must be an integer")
        if schema_version != SCHEMA_VERSION:
            raise RuntimeStateError(
                f"unsupported runtime schema version: {data['schema_version']}"
            )
        if (
            isinstance(data["revision"], bool)
            or not isinstance(data["revision"], int)
            or data["revision"] < 0
        ):
            raise RuntimeStateError("serialized runtime revision must be non-negative")
        if type(data["states"]) is not list:
            raise RuntimeStateError("serialized runtime states must be a list")

        manager = cls(
            max_payload_bytes=max_payload_bytes,
            max_payload_depth=max_payload_depth,
        )
        seen = set()
        for record in data["states"]:
            state = RuntimeObjectState.from_dict(record)
            key = (state.scope_id, state.domain_object_id)
            if key in seen:
                raise RuntimeStateError(
                    f"duplicate runtime state ID: {state.scope_id}/{state.domain_object_id}"
                )
            seen.add(key)
            manager._states[key] = state
        with manager._lock:
            manager._revision = data["revision"]
        manager.validate()
        return manager


def _require_record(
    value: object,
    *,
    required: set[str],
    allowed: set[str],
    label: str,
) -> dict:
    if type(value) is not dict:
        raise RuntimeStateError(f"{label} must be an object")
    if any(type(key) is not str for key in value):
        raise RuntimeStateError(f"{label} must use string field names")
    missing = required - value.keys()
    extra = value.keys() - allowed
    if missing:
        raise RuntimeStateError(
            f"{label} is missing fields: {', '.join(sorted(missing))}"
        )
    if extra:
        raise RuntimeStateError(
            f"{label} has unsupported fields: {', '.join(sorted(extra))}"
        )
    return value


__all__ = [
    "SCHEMA_VERSION",
    "DEFAULT_MAX_PAYLOAD_BYTES",
    "DEFAULT_MAX_PAYLOAD_DEPTH",
    "RuntimeStatus",
    "RuntimeObjectState",
    "RuntimeStateSnapshot",
    "RuntimeStateManager",
    "RuntimeStateError",
    "RuntimeReferenceError",
]
