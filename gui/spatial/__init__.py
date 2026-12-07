"""Spatial presentation state and renderer-independent domain graph."""

from gui.spatial.domain_graph import DomainGraph
from gui.spatial.geometry import rail_widths, stage_change_allowed
from gui.spatial.graph_models import (
    ASSOCIATED_WITH,
    CONTAINS,
    CONNECTS_TO,
    CONTROLS,
    DEPENDS_ON,
    DomainGraphError,
    DomainGraphSnapshot,
    DomainNode,
    DomainRelationship,
    DuplicateNodeError,
    DuplicateRelationshipError,
    GraphLimitError,
    GraphValidationError,
    InvalidNodeError,
    InvalidRelationshipError,
    NodeHasChildrenError,
    NodeNotFoundError,
    PART_OF,
    POWERED_BY,
    REFERENCES,
    RelationshipNotFoundError,
    SIGNALS_TO,
    UnsupportedSchemaVersionError,
    ContainmentCycleError,
    ContainmentError,
)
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
    "ASSOCIATED_WITH",
    "AnimationSpec",
    "CONTAINS",
    "CONNECTS_TO",
    "CONTROLS",
    "ContainmentCycleError",
    "ContainmentError",
    "DEPENDS_ON",
    "DomainGraph",
    "DomainGraphError",
    "DomainGraphSnapshot",
    "DomainNode",
    "DomainRelationship",
    "DuplicateNodeError",
    "DuplicateRelationshipError",
    "ElementPosition",
    "ElementSize",
    "ElementState",
    "ElementType",
    "GraphLimitError",
    "GraphValidationError",
    "InvalidNodeError",
    "InvalidRelationshipError",
    "NodeHasChildrenError",
    "NodeNotFoundError",
    "PART_OF",
    "POWERED_BY",
    "REFERENCES",
    "RelationshipNotFoundError",
    "SIGNALS_TO",
    "Scene",
    "SceneManager",
    "UnsupportedSchemaVersionError",
    "VisualElement",
    "rail_widths",
    "stage_change_allowed",
]


def __getattr__(name: str):
    """Load the Qt-backed presentation manager only when it is requested."""
    if name == "SceneManager":
        from gui.spatial.scene_manager import SceneManager

        globals()[name] = SceneManager
        return SceneManager
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
