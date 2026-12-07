"""Foundational scene state for spatial HUD features."""

from gui.spatial.scene_manager import SceneManager
from gui.spatial.geometry import rail_widths, stage_change_allowed
from gui.spatial.scene_models import (
    AnimationSpec,
    ElementPosition,
    ElementSize,
    ElementState,
    ElementType,
    Scene,
    VisualElement,
)

__all__ = [
    "AnimationSpec",
    "ElementPosition",
    "ElementSize",
    "ElementState",
    "ElementType",
    "Scene",
    "SceneManager",
    "VisualElement",
    "rail_widths",
    "stage_change_allowed",
]
