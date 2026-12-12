"""Renderer-independent presentation graph models."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any

from gui.spatial.graph_models import JSONObject, copy_json_object


_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")


class PresentationValidationError(Exception):
    """A presentation model or graph validation operation failed."""


class PresentationReferenceError(PresentationValidationError):
    """A presentation refers to a stale or missing domain object."""


def _validate_id(value: object, label: str) -> str:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise PresentationValidationError(
            f"{label} must start with a letter or digit and contain at most "
            "128 letters, digits, '.', '_' ':' or '-' characters"
        )
    return value


def _validate_name(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise PresentationValidationError(f"{label} must be a non-empty string")
    return value


def _validate_finite_number(value: object, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise PresentationValidationError(f"{label} must be a finite number")
    number = float(value)
    if not math.isfinite(number):
        raise PresentationValidationError(f"{label} must be a finite number")
    return number


@dataclass(frozen=True, slots=True)
class PresentationTarget:
    target_id: str
    target_type: str
    name: str
    metadata: JSONObject = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "target_id", _validate_id(self.target_id, "target ID"))
        object.__setattr__(self, "target_type", _validate_name(self.target_type, "target type"))
        object.__setattr__(self, "name", _validate_name(self.name, "target name"))
        object.__setattr__(
            self,
            "metadata",
            copy_json_object(
                self.metadata, "presentation target metadata",
                PresentationValidationError,
            ),
        )

    def to_dict(self) -> dict:
        return {
            "target_id": self.target_id,
            "target_type": self.target_type,
            "name": self.name,
            "metadata": copy_json_object(
                self.metadata, "presentation target metadata",
                PresentationValidationError,
            ),
        }

    @classmethod
    def from_dict(cls, data: object) -> PresentationTarget:
        record = _require_record(
            data,
            required={"target_id", "target_type", "name"},
            allowed={"target_id", "target_type", "name", "metadata"},
            label="presentation target",
        )
        return cls(
            target_id=record["target_id"],
            target_type=record["target_type"],
            name=record["name"],
            metadata=record.get("metadata", {}),
        )


@dataclass(frozen=True, slots=True)
class Viewport:
    viewport_id: str
    target_id: str
    name: str
    width: float | None = None
    height: float | None = None
    metadata: JSONObject = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "viewport_id", _validate_id(self.viewport_id, "viewport ID"))
        object.__setattr__(self, "target_id", _validate_id(self.target_id, "viewport target ID"))
        object.__setattr__(self, "name", _validate_name(self.name, "viewport name"))
        for field_name in ("width", "height"):
            value = getattr(self, field_name)
            if value is not None:
                number = _validate_finite_number(value, f"viewport {field_name}")
                if number <= 0:
                    raise PresentationValidationError(
                        f"viewport {field_name} must be greater than zero"
                    )
                object.__setattr__(self, field_name, number)
        object.__setattr__(
            self,
            "metadata",
            copy_json_object(
                self.metadata, "viewport metadata", PresentationValidationError
            ),
        )

    def to_dict(self) -> dict:
        return {
            "viewport_id": self.viewport_id,
            "target_id": self.target_id,
            "name": self.name,
            "width": self.width,
            "height": self.height,
            "metadata": copy_json_object(
                self.metadata, "viewport metadata", PresentationValidationError
            ),
        }

    @classmethod
    def from_dict(cls, data: object) -> Viewport:
        record = _require_record(
            data,
            required={"viewport_id", "target_id", "name"},
            allowed={"viewport_id", "target_id", "name", "width", "height", "metadata"},
            label="viewport",
        )
        return cls(
            viewport_id=record["viewport_id"],
            target_id=record["target_id"],
            name=record["name"],
            width=record.get("width"),
            height=record.get("height"),
            metadata=record.get("metadata", {}),
        )


@dataclass(frozen=True, slots=True)
class PresentationGeometry:
    """Normalized or viewport-relative logical coordinates, never GPU pixels."""

    x: float
    y: float
    width: float
    height: float
    coordinate_space: str

    def __post_init__(self) -> None:
        x = _validate_finite_number(self.x, "geometry x")
        y = _validate_finite_number(self.y, "geometry y")
        width = _validate_finite_number(self.width, "geometry width")
        height = _validate_finite_number(self.height, "geometry height")
        if width <= 0 or height <= 0:
            raise PresentationValidationError(
                "geometry width and height must be greater than zero"
            )
        if not isinstance(self.coordinate_space, str):
            raise PresentationValidationError("geometry coordinate_space must be a string")
        coordinate_space = self.coordinate_space.upper()
        if coordinate_space not in ("NORMALIZED", "LOGICAL"):
            raise PresentationValidationError(
                "geometry coordinate_space must be NORMALIZED or LOGICAL"
            )
        if coordinate_space == "NORMALIZED":
            if x < 0 or y < 0 or x + width > 1 or y + height > 1:
                raise PresentationValidationError(
                    "normalized geometry must remain within the normalized viewport"
                )
        else:
            if x < 0 or y < 0:
                raise PresentationValidationError(
                    "logical geometry origin must be within the viewport"
                )
        object.__setattr__(self, "x", x)
        object.__setattr__(self, "y", y)
        object.__setattr__(self, "width", width)
        object.__setattr__(self, "height", height)
        object.__setattr__(self, "coordinate_space", coordinate_space)

    def to_dict(self) -> dict:
        return {
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
            "coordinate_space": self.coordinate_space,
        }

    @classmethod
    def from_dict(cls, data: object) -> PresentationGeometry:
        record = _require_record(
            data,
            required={"x", "y", "width", "height", "coordinate_space"},
            allowed={"x", "y", "width", "height", "coordinate_space"},
            label="presentation geometry",
        )
        return cls(**record)


@dataclass(frozen=True, slots=True)
class PresentationTransform:
    rotation: float = 0.0
    scale_x: float = 1.0
    scale_y: float = 1.0

    def __post_init__(self) -> None:
        for field_name in ("rotation", "scale_x", "scale_y"):
            value = _validate_finite_number(
                getattr(self, field_name), f"transform {field_name}"
            )
            if field_name != "rotation" and value <= 0:
                raise PresentationValidationError(
                    f"transform {field_name} must be greater than zero"
                )
            object.__setattr__(self, field_name, value)

    def to_dict(self) -> dict:
        return {
            "rotation": self.rotation,
            "scale_x": self.scale_x,
            "scale_y": self.scale_y,
        }

    @classmethod
    def from_dict(cls, data: object) -> PresentationTransform:
        record = _require_record(
            data,
            required=set(),
            allowed={"rotation", "scale_x", "scale_y"},
            label="presentation transform",
        )
        return cls(
            rotation=record.get("rotation", 0.0),
            scale_x=record.get("scale_x", 1.0),
            scale_y=record.get("scale_y", 1.0),
        )


@dataclass(frozen=True, slots=True)
class PresentationInstance:
    presentation_id: str
    domain_object_id: str
    target_id: str
    viewport_id: str
    geometry: PresentationGeometry
    transform: PresentationTransform = field(default_factory=PresentationTransform)
    z_order: int = 0
    layer: str = "default"
    visible: bool = True
    opacity: float = 1.0
    pinned: bool = False
    manual_override: bool = False
    metadata: JSONObject = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "presentation_id",
            _validate_id(self.presentation_id, "presentation ID"),
        )
        object.__setattr__(
            self, "domain_object_id",
            _validate_id(self.domain_object_id, "domain object ID"),
        )
        object.__setattr__(self, "target_id", _validate_id(self.target_id, "presentation target ID"))
        object.__setattr__(self, "viewport_id", _validate_id(self.viewport_id, "presentation viewport ID"))
        if isinstance(self.geometry, dict):
            object.__setattr__(
                self, "geometry", PresentationGeometry.from_dict(self.geometry)
            )
        elif not isinstance(self.geometry, PresentationGeometry):
            raise PresentationValidationError(
                "presentation geometry must be a PresentationGeometry"
            )
        if isinstance(self.transform, dict):
            object.__setattr__(
                self, "transform", PresentationTransform.from_dict(self.transform)
            )
        elif not isinstance(self.transform, PresentationTransform):
            raise PresentationValidationError(
                "presentation transform must be a PresentationTransform"
            )
        if isinstance(self.z_order, bool) or not isinstance(self.z_order, int):
            raise PresentationValidationError("presentation z_order must be an integer")
        if not isinstance(self.layer, str) or not self.layer.strip():
            raise PresentationValidationError("presentation layer must be a non-empty string")
        for field_name in ("visible", "pinned", "manual_override"):
            if not isinstance(getattr(self, field_name), bool):
                raise PresentationValidationError(
                    f"presentation {field_name} must be a boolean"
                )
        opacity = _validate_finite_number(self.opacity, "presentation opacity")
        if opacity < 0 or opacity > 1:
            raise PresentationValidationError("presentation opacity must be between 0 and 1")
        object.__setattr__(self, "opacity", opacity)
        object.__setattr__(
            self,
            "metadata",
            copy_json_object(self.metadata, "presentation metadata", PresentationValidationError),
        )

    def to_dict(self) -> dict:
        return {
            "presentation_id": self.presentation_id,
            "domain_object_id": self.domain_object_id,
            "target_id": self.target_id,
            "viewport_id": self.viewport_id,
            "geometry": self.geometry.to_dict(),
            "transform": self.transform.to_dict(),
            "z_order": self.z_order,
            "layer": self.layer,
            "visible": self.visible,
            "opacity": self.opacity,
            "pinned": self.pinned,
            "manual_override": self.manual_override,
            "metadata": copy_json_object(
                self.metadata, "presentation metadata", PresentationValidationError
            ),
        }

    @classmethod
    def from_dict(cls, data: object) -> PresentationInstance:
        record = _require_record(
            data,
            required={
                "presentation_id", "domain_object_id", "target_id", "viewport_id",
                "geometry",
            },
            allowed={
                "presentation_id", "domain_object_id", "target_id", "viewport_id",
                "geometry", "transform", "z_order", "layer", "visible", "opacity",
                "pinned", "manual_override", "metadata",
            },
            label="presentation instance",
        )
        transform = record.get("transform", {})
        if not isinstance(transform, dict):
            raise PresentationValidationError("presentation transform must be an object")
        return cls(
            presentation_id=record["presentation_id"],
            domain_object_id=record["domain_object_id"],
            target_id=record["target_id"],
            viewport_id=record["viewport_id"],
            geometry=PresentationGeometry.from_dict(record["geometry"]),
            transform=PresentationTransform.from_dict(transform),
            z_order=record.get("z_order", 0),
            layer=record.get("layer", "default"),
            visible=record.get("visible", True),
            opacity=record.get("opacity", 1.0),
            pinned=record.get("pinned", False),
            manual_override=record.get("manual_override", False),
            metadata=record.get("metadata", {}),
        )


@dataclass(frozen=True, slots=True)
class PresentationGraphSnapshot:
    schema_version: int
    revision: int
    targets: tuple[PresentationTarget, ...]
    viewports: tuple[Viewport, ...]
    presentations: tuple[PresentationInstance, ...]

    def __post_init__(self) -> None:
        if isinstance(self.schema_version, bool) or not isinstance(self.schema_version, int):
            raise PresentationValidationError("snapshot schema_version must be an integer")
        if isinstance(self.revision, bool) or not isinstance(self.revision, int) or self.revision < 0:
            raise PresentationValidationError("snapshot revision must be a non-negative integer")
        object.__setattr__(self, "targets", tuple(
            item if isinstance(item, PresentationTarget)
            else PresentationTarget.from_dict(item)
            for item in self.targets
        ))
        object.__setattr__(self, "viewports", tuple(
            item if isinstance(item, Viewport) else Viewport.from_dict(item)
            for item in self.viewports
        ))
        object.__setattr__(self, "presentations", tuple(
            item if isinstance(item, PresentationInstance)
            else PresentationInstance.from_dict(item)
            for item in self.presentations
        ))
        target_ids = {item.target_id for item in self.targets}
        if len(target_ids) != len(self.targets):
            raise PresentationValidationError("snapshot contains duplicate target IDs")
        viewport_ids = {item.viewport_id for item in self.viewports}
        if len(viewport_ids) != len(self.viewports):
            raise PresentationValidationError("snapshot contains duplicate viewport IDs")
        presentation_ids = {item.presentation_id for item in self.presentations}
        if len(presentation_ids) != len(self.presentations):
            raise PresentationValidationError("snapshot contains duplicate presentation IDs")
        for viewport in self.viewports:
            if viewport.target_id not in target_ids:
                raise PresentationValidationError(
                    f"snapshot viewport {viewport.viewport_id!r} has a missing target"
                )
        for presentation in self.presentations:
            if presentation.target_id not in target_ids:
                raise PresentationValidationError(
                    f"snapshot presentation {presentation.presentation_id!r} "
                    "has a missing target"
                )
            if presentation.viewport_id not in viewport_ids:
                raise PresentationValidationError(
                    f"snapshot presentation {presentation.presentation_id!r} "
                    "has a missing viewport"
                )
            viewport = next(
                (item for item in self.viewports
                 if item.viewport_id == presentation.viewport_id),
                None,
            )
            if viewport is not None and viewport.target_id != presentation.target_id:
                raise PresentationValidationError(
                    f"snapshot presentation {presentation.presentation_id!r} "
                    "has mismatched target IDs"
                )


def _require_record(
    value: object,
    *,
    required: set[str],
    allowed: set[str],
    label: str,
) -> dict[str, Any]:
    if type(value) is not dict:
        raise PresentationValidationError(f"{label} must be an object")
    if any(type(key) is not str for key in value):
        raise PresentationValidationError(f"{label} must use string field names")
    missing = required - value.keys()
    extra = value.keys() - allowed
    if missing:
        raise PresentationValidationError(
            f"{label} is missing fields: {', '.join(sorted(missing))}"
        )
    if extra:
        raise PresentationValidationError(
            f"{label} has unsupported fields: {', '.join(sorted(extra))}"
        )
    return value


__all__ = [
    "PresentationValidationError",
    "PresentationReferenceError",
    "PresentationTarget",
    "Viewport",
    "PresentationGeometry",
    "PresentationTransform",
    "PresentationInstance",
    "PresentationGraphSnapshot",
]
