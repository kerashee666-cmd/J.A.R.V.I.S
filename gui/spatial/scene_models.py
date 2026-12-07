"""Validated, renderer-independent models for spatial HUD scenes."""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")


def _validate_id(value: str, label: str) -> str:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise ValueError(f"{label} must be a non-empty ID of at most 128 valid characters")
    return value


def _finite_number(value: float, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a finite number")
    try:
        number = float(value)
    except OverflowError as exc:
        raise ValueError(f"{label} must be a finite number") from exc
    if not math.isfinite(number):
        raise ValueError(f"{label} must be a finite number")
    return number


class ElementType(str, Enum):
    PANEL = "panel"
    TEXT = "text"
    IMAGE = "image"
    VIDEO = "video"
    CHART = "chart"
    CUSTOM = "custom"


class ElementState(str, Enum):
    VISIBLE = "visible"
    HIDDEN = "hidden"
    MINIMIZED = "minimized"


@dataclass(frozen=True)
class ElementPosition:
    x: float
    y: float

    def __post_init__(self) -> None:
        object.__setattr__(self, "x", _finite_number(self.x, "position.x"))
        object.__setattr__(self, "y", _finite_number(self.y, "position.y"))


@dataclass(frozen=True)
class ElementSize:
    width: float = 320.0
    height: float = 180.0

    def __post_init__(self) -> None:
        width = _finite_number(self.width, "dimensions.width")
        height = _finite_number(self.height, "dimensions.height")
        if width <= 0 or height <= 0:
            raise ValueError("element dimensions must be greater than zero")
        object.__setattr__(self, "width", width)
        object.__setattr__(self, "height", height)


@dataclass(frozen=True)
class AnimationSpec:
    name: str = "none"
    duration_ms: int = 0
    delay_ms: int = 0
    easing: str = "linear"
    loop: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("animation name must be a non-empty string")
        if not isinstance(self.easing, str) or not self.easing.strip():
            raise ValueError("animation easing must be a non-empty string")
        for key in ("duration_ms", "delay_ms"):
            value = getattr(self, key)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"animation {key} must be a non-negative integer")
        if not isinstance(self.loop, bool):
            raise ValueError("animation loop must be a boolean")


def _json_copy(payload: Any) -> Any:
    """Validate and detach the JSON-compatible content sent to renderers."""
    def valid(value: Any) -> bool:
        if value is None or isinstance(value, (str, bool, int)):
            return True
        if isinstance(value, float):
            return math.isfinite(value)
        if isinstance(value, list):
            return all(valid(item) for item in value)
        if isinstance(value, dict):
            return all(isinstance(key, str) and valid(item)
                       for key, item in value.items())
        return False

    try:
        if not valid(payload):
            raise ValueError("unsupported payload value")
        return json.loads(json.dumps(payload, allow_nan=False))
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError("element content must be valid JSON-compatible data") from exc


@dataclass
class VisualElement:
    id: str
    type: ElementType
    title: str
    position: ElementPosition
    dimensions: ElementSize = field(default_factory=ElementSize)
    visible: bool = True
    z_order: int = 0
    pinned: bool = False
    minimized: bool = False
    animation: AnimationSpec = field(default_factory=AnimationSpec)
    content: Any = None

    def __post_init__(self) -> None:
        self.id = _validate_id(self.id, "element ID")
        try:
            self.type = self.type if isinstance(self.type, ElementType) else ElementType(self.type)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"unsupported element type: {self.type!r}") from exc
        if not isinstance(self.title, str):
            raise ValueError("element title must be a string")
        if not isinstance(self.position, ElementPosition):
            if isinstance(self.position, dict):
                self.position = ElementPosition(**self.position)
            else:
                raise ValueError("element position must be an ElementPosition")
        if not isinstance(self.dimensions, ElementSize):
            if isinstance(self.dimensions, dict):
                self.dimensions = ElementSize(**self.dimensions)
            else:
                raise ValueError("element dimensions must be an ElementSize")
        if not isinstance(self.animation, AnimationSpec):
            if isinstance(self.animation, dict):
                self.animation = AnimationSpec(**self.animation)
            else:
                raise ValueError("element animation must be an AnimationSpec")
        for key in ("visible", "pinned", "minimized"):
            if not isinstance(getattr(self, key), bool):
                raise ValueError(f"element {key} must be a boolean")
        if isinstance(self.z_order, bool) or not isinstance(self.z_order, int):
            raise ValueError("element z_order must be an integer")
        self.content = _json_copy(self.content)

    @property
    def state(self) -> ElementState:
        if self.minimized:
            return ElementState.MINIMIZED
        return ElementState.VISIBLE if self.visible else ElementState.HIDDEN

    @property
    def size(self) -> ElementSize:
        """Alias for dimensions for callers that prefer the shorter name."""
        return self.dimensions


@dataclass
class Scene:
    id: str
    name: str
    elements: dict[str, VisualElement] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.id = _validate_id(self.id, "scene ID")
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("scene name must be a non-empty string")
        if not isinstance(self.elements, dict):
            raise ValueError("scene elements must be a dictionary")
        copied: dict[str, VisualElement] = {}
        for element_id, element in self.elements.items():
            if not isinstance(element, VisualElement):
                raise ValueError("scene elements must contain VisualElement instances")
            if element_id != element.id:
                raise ValueError("scene element keys must match their element IDs")
            if element_id in copied:
                raise ValueError(f"duplicate element ID: {element_id}")
            copied[element_id] = element
        self.elements = copied
