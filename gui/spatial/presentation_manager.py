"""Thread-safe, in-process presentation graph independent of Qt."""
from __future__ import annotations

import threading
from dataclasses import replace

from gui.spatial.graph_models import (
    DomainGraphSnapshot,
    validate_json_payload,
)
from gui.spatial.presentation_models import (
    PresentationGraphSnapshot,
    PresentationInstance,
    PresentationReferenceError,
    PresentationTarget,
    PresentationValidationError,
    PresentationGeometry,
    PresentationTransform,
    Viewport,
)


SCHEMA_VERSION = 1
DEFAULT_MAX_PAYLOAD_BYTES = 1_000_000
DEFAULT_MAX_PAYLOAD_DEPTH = 64


class PresentationManager:
    """Own presentation targets, viewports and domain-linked presentation instances.

    This manager intentionally does not own domain identity or runtime values.
    Geometry and visibility live here; runtime values live in RuntimeStateManager.
    """

    def __init__(
        self,
        *,
        max_payload_bytes: int = DEFAULT_MAX_PAYLOAD_BYTES,
        max_payload_depth: int = DEFAULT_MAX_PAYLOAD_DEPTH,
    ) -> None:
        if isinstance(max_payload_bytes, bool) or not isinstance(max_payload_bytes, int) or max_payload_bytes <= 0:
            raise PresentationValidationError("max_payload_bytes must be a positive integer")
        if isinstance(max_payload_depth, bool) or not isinstance(max_payload_depth, int) or max_payload_depth <= 0:
            raise PresentationValidationError("max_payload_depth must be a positive integer")
        self._lock = threading.RLock()
        self._revision = 0
        self._max_payload_bytes = max_payload_bytes
        self._max_payload_depth = max_payload_depth
        self._targets: dict[str, PresentationTarget] = {}
        self._viewports: dict[str, Viewport] = {}
        self._presentations: dict[str, PresentationInstance] = {}
        self._by_domain: dict[str, set[str]] = {}
        self._by_target: dict[str, set[str]] = {}
        self._by_viewport: dict[str, set[str]] = {}

    @property
    def revision(self) -> int:
        with self._lock:
            return self._revision

    def _check_payload(self, payload: dict, label: str) -> dict:
        return validate_json_payload(
            payload,
            label=label,
            max_bytes=self._max_payload_bytes,
            max_depth=self._max_payload_depth,
            error_type=PresentationValidationError,
        )

    @staticmethod
    def _copy_target(target: PresentationTarget) -> PresentationTarget:
        return PresentationTarget.from_dict(target.to_dict())

    @staticmethod
    def _copy_viewport(viewport: Viewport) -> Viewport:
        return Viewport.from_dict(viewport.to_dict())

    @staticmethod
    def _copy_presentation(instance: PresentationInstance) -> PresentationInstance:
        return PresentationInstance.from_dict(instance.to_dict())

    def register_target(self, target: PresentationTarget) -> PresentationTarget:
        if not isinstance(target, PresentationTarget):
            raise PresentationValidationError("target must be a PresentationTarget")
        stored = self._copy_target(target)
        self._check_payload(stored.metadata, f"target {stored.target_id} metadata")
        with self._lock:
            if stored.target_id in self._targets:
                raise PresentationValidationError(
                    f"target ID already exists: {stored.target_id}"
                )
            self._targets[stored.target_id] = stored
            self._revision += 1
            return self._copy_target(stored)

    def get_target(self, target_id: str) -> PresentationTarget:
        with self._lock:
            target = self._targets.get(target_id)
            if target is None:
                raise KeyError(f"target not found: {target_id}")
            return self._copy_target(target)

    def get_targets(self) -> tuple[PresentationTarget, ...]:
        with self._lock:
            return tuple(
                self._copy_target(self._targets[target_id])
                for target_id in sorted(self._targets)
            )

    def remove_target(
        self,
        target_id: str,
        *,
        cascade: bool = False,
    ) -> PresentationTarget:
        if not isinstance(cascade, bool):
            raise PresentationValidationError("cascade must be a boolean")
        with self._lock:
            target = self._targets.get(target_id)
            if target is None:
                raise KeyError(f"target not found: {target_id}")
            viewport_ids = {
                viewport_id
                for viewport_id, viewport in self._viewports.items()
                if viewport.target_id == target_id
            }
            presentation_ids = {
                presentation_id
                for presentation_id, presentation in self._presentations.items()
                if presentation.target_id == target_id
            }
            if viewport_ids and not cascade:
                raise PresentationValidationError(
                    f"target {target_id!r} is still used by viewports"
                )
            removed = self._copy_target(target)
            for presentation_id in presentation_ids:
                self._remove_presentation_locked(presentation_id)
            for viewport_id in viewport_ids:
                del self._viewports[viewport_id]
            del self._targets[target_id]
            self._revision += 1
            return removed

    def register_viewport(self, viewport: Viewport) -> Viewport:
        if not isinstance(viewport, Viewport):
            raise PresentationValidationError("viewport must be a Viewport")
        stored = self._copy_viewport(viewport)
        self._check_payload(stored.metadata, f"viewport {stored.viewport_id} metadata")
        with self._lock:
            if stored.viewport_id in self._viewports:
                raise PresentationValidationError(
                    f"viewport ID already exists: {stored.viewport_id}"
                )
            if stored.target_id not in self._targets:
                raise KeyError(f"target not found: {stored.target_id}")
            self._viewports[stored.viewport_id] = stored
            self._revision += 1
            return self._copy_viewport(stored)

    def get_viewport(self, viewport_id: str) -> Viewport:
        with self._lock:
            viewport = self._viewports.get(viewport_id)
            if viewport is None:
                raise KeyError(f"viewport not found: {viewport_id}")
            return self._copy_viewport(viewport)

    def get_viewports(self) -> tuple[Viewport, ...]:
        with self._lock:
            return tuple(
                self._copy_viewport(self._viewports[viewport_id])
                for viewport_id in sorted(self._viewports)
            )

    def remove_viewport(
        self,
        viewport_id: str,
        *,
        cascade: bool = False,
    ) -> Viewport:
        if not isinstance(cascade, bool):
            raise PresentationValidationError("cascade must be a boolean")
        with self._lock:
            viewport = self._viewports.get(viewport_id)
            if viewport is None:
                raise KeyError(f"viewport not found: {viewport_id}")
            presentation_ids = {
                presentation_id
                for presentation_id, presentation in self._presentations.items()
                if presentation.viewport_id == viewport_id
            }
            if presentation_ids and not cascade:
                raise PresentationValidationError(
                    f"viewport {viewport_id!r} is still used by presentations"
                )
            removed = self._copy_viewport(viewport)
            for presentation_id in presentation_ids:
                self._remove_presentation_locked(presentation_id)
            del self._viewports[viewport_id]
            self._revision += 1
            return removed

    def add_presentation(
        self,
        instance: PresentationInstance,
    ) -> PresentationInstance:
        if not isinstance(instance, PresentationInstance):
            raise PresentationValidationError(
                "presentation must be a PresentationInstance"
            )
        stored = self._copy_presentation(instance)
        self._check_payload(
            stored.metadata, f"presentation {stored.presentation_id} metadata"
        )
        with self._lock:
            if stored.presentation_id in self._presentations:
                raise PresentationValidationError(
                    f"presentation ID already exists: {stored.presentation_id}"
                )
            target = self._targets.get(stored.target_id)
            if target is None:
                raise KeyError(f"target not found: {stored.target_id}")
            viewport = self._viewports.get(stored.viewport_id)
            if viewport is None:
                raise KeyError(f"viewport not found: {stored.viewport_id}")
            if viewport.target_id != stored.target_id:
                raise PresentationValidationError(
                    "viewport target and presentation target must agree"
                )
            self._validate_geometry(stored.geometry, viewport)
            self._presentations[stored.presentation_id] = stored
            self._by_domain.setdefault(stored.domain_object_id, set()).add(
                stored.presentation_id
            )
            self._by_target.setdefault(stored.target_id, set()).add(
                stored.presentation_id
            )
            self._by_viewport.setdefault(stored.viewport_id, set()).add(
                stored.presentation_id
            )
            self._revision += 1
            return self._copy_presentation(stored)

    def get_presentation(
        self,
        presentation_id: str,
    ) -> PresentationInstance:
        with self._lock:
            instance = self._presentations.get(presentation_id)
            if instance is None:
                raise KeyError(f"presentation not found: {presentation_id}")
            return self._copy_presentation(instance)

    def get_presentations(self) -> tuple[PresentationInstance, ...]:
        with self._lock:
            return tuple(
                self._copy_presentation(self._presentations[presentation_id])
                for presentation_id in sorted(self._presentations)
            )

    def get_presentations_for_domain(
        self,
        domain_object_id: str,
    ) -> tuple[PresentationInstance, ...]:
        with self._lock:
            ids = self._by_domain.get(domain_object_id, set())
            return tuple(
                self._copy_presentation(self._presentations[presentation_id])
                for presentation_id in sorted(ids)
            )

    def get_presentations_for_target(
        self,
        target_id: str,
    ) -> tuple[PresentationInstance, ...]:
        with self._lock:
            ids = self._by_target.get(target_id, set())
            return tuple(
                self._copy_presentation(self._presentations[presentation_id])
                for presentation_id in sorted(ids)
            )

    def get_presentations_for_viewport(
        self,
        viewport_id: str,
    ) -> tuple[PresentationInstance, ...]:
        with self._lock:
            ids = self._by_viewport.get(viewport_id, set())
            return tuple(
                self._copy_presentation(self._presentations[presentation_id])
                for presentation_id in sorted(ids)
            )

    def update_presentation(
        self,
        presentation_id: str,
        changes: dict | None = None,
        **kwargs,
    ) -> PresentationInstance:
        if changes is None:
            changes = {}
        if not isinstance(changes, dict):
            raise PresentationValidationError("presentation changes must be a dictionary")
        if kwargs:
            if changes:
                raise PresentationValidationError(
                    "specify presentation changes with a dictionary or keyword arguments, not both"
                )
            changes = kwargs
        allowed = {
            "domain_object_id", "target_id", "viewport_id", "geometry",
            "transform", "z_order", "layer", "visible", "opacity",
            "pinned", "manual_override", "metadata",
        }
        unknown = set(changes) - allowed
        if unknown:
            raise PresentationValidationError(
                f"unsupported presentation fields: {', '.join(sorted(unknown))}"
            )
        with self._lock:
            old = self._presentations.get(presentation_id)
            if old is None:
                raise KeyError(f"presentation not found: {presentation_id}")
            values = dict(changes)
            if "geometry" in values and isinstance(values["geometry"], dict):
                values["geometry"] = PresentationGeometry.from_dict(values["geometry"])
            if "transform" in values and isinstance(values["transform"], dict):
                values["transform"] = PresentationTransform.from_dict(values["transform"])
            updated = replace(old, **values)
            if updated == old:
                return self._copy_presentation(old)
            target = self._targets.get(updated.target_id)
            if target is None:
                raise KeyError(f"target not found: {updated.target_id}")
            viewport = self._viewports.get(updated.viewport_id)
            if viewport is None:
                raise KeyError(f"viewport not found: {updated.viewport_id}")
            if viewport.target_id != updated.target_id:
                raise PresentationValidationError(
                    "viewport target and presentation target must agree"
                )
            self._validate_geometry(updated.geometry, viewport)
            self._check_payload(
                updated.metadata,
                f"presentation {updated.presentation_id} metadata",
            )
            self._remove_presentation_indexes_locked(old)
            self._presentations[presentation_id] = updated
            self._add_presentation_indexes_locked(updated)
            self._revision += 1
            return self._copy_presentation(updated)

    def remove_presentation(
        self,
        presentation_id: str,
    ) -> PresentationInstance:
        with self._lock:
            instance = self._presentations.get(presentation_id)
            if instance is None:
                raise KeyError(f"presentation not found: {presentation_id}")
            removed = self._copy_presentation(instance)
            self._remove_presentation_locked(presentation_id)
            self._revision += 1
            return removed

    def snapshot(self) -> PresentationGraphSnapshot:
        with self._lock:
            return PresentationGraphSnapshot(
                schema_version=SCHEMA_VERSION,
                revision=self._revision,
                targets=tuple(
                    self._copy_target(self._targets[target_id])
                    for target_id in sorted(self._targets)
                ),
                viewports=tuple(
                    self._copy_viewport(self._viewports[viewport_id])
                    for viewport_id in sorted(self._viewports)
                ),
                presentations=tuple(
                    self._copy_presentation(self._presentations[presentation_id])
                    for presentation_id in sorted(self._presentations)
                ),
            )

    def validate_against(
        self,
        domain_graph_snapshot: DomainGraphSnapshot,
    ) -> None:
        if not isinstance(domain_graph_snapshot, DomainGraphSnapshot):
            raise PresentationValidationError(
                "domain_graph_snapshot must be a DomainGraphSnapshot"
            )
        domain_ids = {node.id for node in domain_graph_snapshot.nodes}
        with self._lock:
            stale = sorted({
                presentation.presentation_id
                for presentation in self._presentations.values()
                if presentation.domain_object_id not in domain_ids
            })
        if stale:
            raise PresentationReferenceError(
                "stale presentation domain references: " + ", ".join(stale)
            )

    def validate(self) -> None:
        with self._lock:
            if isinstance(self._revision, bool) or not isinstance(self._revision, int) or self._revision < 0:
                raise PresentationValidationError("presentation revision is invalid")
            for target_id, target in self._targets.items():
                if not isinstance(target, PresentationTarget) or target.target_id != target_id:
                    raise PresentationValidationError(
                        f"invalid presentation target at key {target_id!r}"
                    )
                self._check_payload(
                    target.metadata,
                    f"presentation target {target_id} metadata",
                )
            for viewport_id, viewport in self._viewports.items():
                if not isinstance(viewport, Viewport) or viewport.viewport_id != viewport_id:
                    raise PresentationValidationError(
                        f"invalid viewport at key {viewport_id!r}"
                    )
                if viewport.target_id not in self._targets:
                    raise PresentationValidationError(
                        f"viewport {viewport_id!r} has a missing target"
                    )
                self._check_payload(
                    viewport.metadata,
                    f"viewport {viewport_id} metadata",
                )
            expected_domain: dict[str, set[str]] = {}
            expected_target: dict[str, set[str]] = {}
            expected_viewport: dict[str, set[str]] = {}
            for presentation_id, instance in self._presentations.items():
                if not isinstance(instance, PresentationInstance) or instance.presentation_id != presentation_id:
                    raise PresentationValidationError(
                        f"invalid presentation record at key {presentation_id!r}"
                    )
                if instance.target_id not in self._targets:
                    raise PresentationValidationError(
                        f"presentation {presentation_id!r} has a missing target"
                    )
                viewport = self._viewports.get(instance.viewport_id)
                if viewport is None:
                    raise PresentationValidationError(
                        f"presentation {presentation_id!r} has a missing viewport"
                    )
                if viewport.target_id != instance.target_id:
                    raise PresentationValidationError(
                        f"presentation {presentation_id!r} has mismatched target IDs"
                    )
                self._validate_geometry(instance.geometry, viewport)
                self._check_payload(
                    instance.metadata,
                    f"presentation {presentation_id} metadata",
                )
                expected_domain.setdefault(instance.domain_object_id, set()).add(presentation_id)
                expected_target.setdefault(instance.target_id, set()).add(presentation_id)
                expected_viewport.setdefault(instance.viewport_id, set()).add(presentation_id)
            if self._by_domain != expected_domain:
                raise PresentationValidationError("domain presentation index is inconsistent")
            if self._by_target != expected_target:
                raise PresentationValidationError("target presentation index is inconsistent")
            if self._by_viewport != expected_viewport:
                raise PresentationValidationError("viewport presentation index is inconsistent")

    def to_dict(self) -> dict:
        snapshot = self.snapshot()
        return {
            "schema_version": SCHEMA_VERSION,
            "revision": snapshot.revision,
            "targets": [target.to_dict() for target in snapshot.targets],
            "viewports": [viewport.to_dict() for viewport in snapshot.viewports],
            "presentations": [
                presentation.to_dict()
                for presentation in snapshot.presentations
            ],
        }

    @classmethod
    def from_dict(
        cls,
        data: object,
        *,
        max_payload_bytes: int = DEFAULT_MAX_PAYLOAD_BYTES,
        max_payload_depth: int = DEFAULT_MAX_PAYLOAD_DEPTH,
    ) -> PresentationManager:
        if type(data) is not dict:
            raise PresentationValidationError(
                "serialized presentation graph must be an object"
            )
        if any(type(key) is not str for key in data):
            raise PresentationValidationError(
                "serialized presentation graph must use string field names"
            )
        required = {"schema_version", "revision", "targets", "viewports", "presentations"}
        missing = required - data.keys()
        extra = data.keys() - required
        if missing:
            raise PresentationValidationError(
                f"serialized presentation graph is missing fields: "
                f"{', '.join(sorted(missing))}"
            )
        if extra:
            raise PresentationValidationError(
                f"serialized presentation graph has unsupported fields: "
                f"{', '.join(sorted(extra))}"
            )
        schema_version = data["schema_version"]
        if isinstance(schema_version, bool) or not isinstance(schema_version, int):
            raise PresentationValidationError("schema_version must be an integer")
        if schema_version != SCHEMA_VERSION:
            raise PresentationValidationError(
                f"unsupported presentation schema version: {schema_version}"
            )
        revision = data["revision"]
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
            raise PresentationValidationError(
                "serialized presentation revision must be non-negative"
            )
        for field_name in ("targets", "viewports", "presentations"):
            if type(data[field_name]) is not list:
                raise PresentationValidationError(
                    f"serialized {field_name} must be a list"
                )

        manager = cls(
            max_payload_bytes=max_payload_bytes,
            max_payload_depth=max_payload_depth,
        )
        for record in data["targets"]:
            manager.register_target(PresentationTarget.from_dict(record))
        for record in data["viewports"]:
            manager.register_viewport(Viewport.from_dict(record))
        for record in data["presentations"]:
            manager.add_presentation(PresentationInstance.from_dict(record))
        with manager._lock:
            manager._revision = revision
        manager.validate()
        return manager

    @staticmethod
    def _validate_geometry(
        geometry: PresentationGeometry,
        viewport: Viewport,
    ) -> None:
        if geometry.coordinate_space == "LOGICAL":
            if viewport.width is not None and geometry.x + geometry.width > viewport.width:
                raise PresentationValidationError(
                    "logical geometry exceeds the viewport width"
                )
            if viewport.height is not None and geometry.y + geometry.height > viewport.height:
                raise PresentationValidationError(
                    "logical geometry exceeds the viewport height"
                )

    def _add_presentation_indexes_locked(
        self,
        instance: PresentationInstance,
    ) -> None:
        self._by_domain.setdefault(instance.domain_object_id, set()).add(
            instance.presentation_id
        )
        self._by_target.setdefault(instance.target_id, set()).add(
            instance.presentation_id
        )
        self._by_viewport.setdefault(instance.viewport_id, set()).add(
            instance.presentation_id
        )

    def _remove_presentation_indexes_locked(
        self,
        instance: PresentationInstance,
    ) -> None:
        for index, key in (
            (self._by_domain, instance.domain_object_id),
            (self._by_target, instance.target_id),
            (self._by_viewport, instance.viewport_id),
        ):
            ids = index.get(key)
            if ids is not None:
                ids.discard(instance.presentation_id)
                if not ids:
                    del index[key]

    def _remove_presentation_locked(
        self,
        presentation_id: str,
    ) -> PresentationInstance:
        instance = self._presentations.pop(presentation_id)
        self._remove_presentation_indexes_locked(instance)
        return instance


__all__ = [
    "SCHEMA_VERSION",
    "DEFAULT_MAX_PAYLOAD_BYTES",
    "DEFAULT_MAX_PAYLOAD_DEPTH",
    "PresentationManager",
]
