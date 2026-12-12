"""Typed, validated records for the renderer-independent spatial domain graph.

Nodes describe domain objects and relationships describe directed edges.
``CONTAINS`` edges alone have tree semantics; other relationship types remain
general directed edges and may form cycles. Model payloads are detached JSON
objects, and graph owners must copy them again when accepting or returning
records because frozen dataclasses do not freeze nested containers.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from typing import TypeAlias


JSONValue: TypeAlias = (
    None | bool | int | float | str | list["JSONValue"] | dict[str, "JSONValue"]
)
JSONObject: TypeAlias = dict[str, JSONValue]

_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_TYPE_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.:-]{0,127}$")


class DomainGraphError(Exception):
    """Base exception for domain graph validation and operation failures."""


class InvalidNodeError(DomainGraphError):
    """A node record or one of its fields is invalid."""


class InvalidRelationshipError(DomainGraphError):
    """A relationship record or one of its fields is invalid."""


class DuplicateNodeError(DomainGraphError):
    """A node ID is already present in the graph."""


class DuplicateRelationshipError(DomainGraphError):
    """A relationship ID or identical directed relationship is already present."""


class NodeNotFoundError(DomainGraphError):
    """A requested node ID is not present in the graph."""


class RelationshipNotFoundError(DomainGraphError):
    """A requested relationship ID is not present in the graph."""


class ContainmentError(DomainGraphError):
    """A containment edge violates the single-parent tree rules."""


class ContainmentCycleError(ContainmentError):
    """A containment edge would create a cycle or contain a node in itself."""


class NodeHasChildrenError(ContainmentError):
    """A node with containment descendants cannot be removed without cascade."""


class GraphLimitError(DomainGraphError):
    """A configured graph capacity or payload limit would be exceeded."""


class GraphValidationError(DomainGraphError):
    """The graph or serialized graph representation is internally invalid."""


class UnsupportedSchemaVersionError(GraphValidationError):
    """A serialized graph uses a schema version this implementation cannot read."""


CONTAINS = "CONTAINS"
CONNECTS_TO = "CONNECTS_TO"
SIGNALS_TO = "SIGNALS_TO"
POWERED_BY = "POWERED_BY"
DEPENDS_ON = "DEPENDS_ON"
PART_OF = "PART_OF"
REFERENCES = "REFERENCES"
CONTROLS = "CONTROLS"
ASSOCIATED_WITH = "ASSOCIATED_WITH"


def _validate_identifier(value: object, label: str, error_type: type[DomainGraphError]) -> str:
    if not isinstance(value, str) or not _IDENTIFIER_RE.fullmatch(value):
        raise error_type(
            f"{label} must start with a letter or digit and contain at most "
            "128 letters, digits, '.', '_', ':' or '-' characters"
        )
    return value


def _validate_type_name(
    value: object, label: str, error_type: type[DomainGraphError]
) -> str:
    if not isinstance(value, str) or not _TYPE_NAME_RE.fullmatch(value):
        raise error_type(
            f"{label} must be a non-empty type name containing only "
            "letters, digits, '.', '_', ':' or '-'"
        )
    return value


def _copy_json_object(
    value: object,
    label: str,
    error_type: type[DomainGraphError],
) -> JSONObject:
    """Validate a strict JSON object and return a detached copy."""
    if type(value) is not dict:
        raise error_type(f"{label} must be a JSON object")

    active_containers: set[int] = set()
    seen_containers: set[int] = set()
    stack: list[tuple[object, str, bool]] = [(value, label, False)]
    while stack:
        item, path, exiting = stack.pop()
        item_type = type(item)
        if exiting:
            active_containers.remove(id(item))
            continue
        if item is None or item_type in (bool, int, str):
            continue
        if item_type is float:
            if not math.isfinite(item):
                raise error_type(f"{path} contains a non-finite number")
            continue
        if item_type not in (dict, list):
            raise error_type(f"{path} contains an unsupported JSON value")

        identity = id(item)
        if identity in active_containers:
            raise error_type(f"{path} contains a circular reference")
        if identity in seen_containers:
            raise error_type(f"{path} contains a shared container reference")
        seen_containers.add(identity)
        active_containers.add(identity)
        stack.append((item, path, True))
        if item_type is list:
            stack.extend(
                (child, f"{path}[{index}]", False)
                for index, child in enumerate(item)
            )
        else:
            for key, child in item.items():
                if type(key) is not str:
                    raise error_type(f"{path} contains a non-string object key")
                stack.append((child, f"{path}.{key}", False))

    try:
        encoded = json.dumps(
            value, allow_nan=False, ensure_ascii=False, sort_keys=True
        )
        copied = json.loads(encoded)
    except (TypeError, ValueError, RecursionError, OverflowError) as exc:
        raise error_type(f"{label} must contain valid JSON-compatible data") from exc
    return copied


def copy_json_object(
    value: object,
    label: str = "payload",
    error_type: type[DomainGraphError] = DomainGraphError,
) -> JSONObject:
    """Public strict JSON copy helper for renderer-independent spatial data."""
    return _copy_json_object(value, label, error_type)


def validate_json_payload(
    value: object,
    *,
    label: str,
    max_bytes: int,
    max_depth: int,
    error_type: type[DomainGraphError] = DomainGraphError,
) -> JSONObject:
    """Copy a strict JSON object and enforce size and nesting limits."""
    copied = copy_json_object(value, label, error_type)
    try:
        encoded = json.dumps(
            copied, allow_nan=False, ensure_ascii=False, sort_keys=True,
            separators=(",", ":"),
        )
        size = len(encoded.encode("utf-8"))
    except (TypeError, ValueError, RecursionError, OverflowError) as exc:
        raise error_type(f"{label} must contain valid JSON-compatible data") from exc
    if size > max_bytes:
        raise error_type(f"{label} exceeds the {max_bytes}-byte payload limit")

    max_seen_depth = 0
    stack: list[tuple[object, int]] = [(copied, 1)]
    while stack:
        item, depth = stack.pop()
        if type(item) not in (dict, list):
            continue
        max_seen_depth = max(max_seen_depth, depth)
        if max_seen_depth > max_depth:
            raise error_type(f"{label} exceeds the {max_depth}-level nesting limit")
        if type(item) is dict:
            stack.extend((child, depth + 1) for child in item.values())
        else:
            stack.extend((child, depth + 1) for child in item)
    return copied


def _require_record(
    value: object,
    *,
    required: set[str],
    allowed: set[str],
    label: str,
    error_type: type[DomainGraphError],
) -> dict:
    if type(value) is not dict:
        raise error_type(f"{label} must be an object")
    if any(type(key) is not str for key in value):
        raise error_type(f"{label} must use string field names")
    missing = required - value.keys()
    extra = value.keys() - allowed
    if missing:
        raise error_type(f"{label} is missing fields: {', '.join(sorted(missing))}")
    if extra:
        raise error_type(f"{label} has unsupported fields: {', '.join(sorted(extra))}")
    return value


@dataclass(frozen=True, slots=True)
class DomainNode:
    """A typed domain object, independent of how or where it is presented.

    ``properties`` stores domain-specific values; ``metadata`` stores
    descriptive or provenance data. Both must be strict JSON objects. The
    dictionaries are copied at construction, but are still mutable to their
    holder; ``DomainGraph`` therefore makes defensive copies at its boundaries.
    """

    id: str
    node_type: str
    name: str
    description: str = ""
    properties: JSONObject = field(default_factory=dict)
    metadata: JSONObject = field(default_factory=dict)

    def __post_init__(self) -> None:
        _validate_identifier(self.id, "node ID", InvalidNodeError)
        _validate_type_name(self.node_type, "node type", InvalidNodeError)
        if not isinstance(self.name, str):
            raise InvalidNodeError("node name must be a string")
        if not isinstance(self.description, str):
            raise InvalidNodeError("node description must be a string")
        object.__setattr__(
            self, "properties",
            _copy_json_object(self.properties, "node properties", InvalidNodeError),
        )
        object.__setattr__(
            self, "metadata",
            _copy_json_object(self.metadata, "node metadata", InvalidNodeError),
        )

    def to_dict(self) -> dict:
        """Return a JSON-compatible record detached from this model."""
        return {
            "id": self.id,
            "node_type": self.node_type,
            "name": self.name,
            "description": self.description,
            "properties": _copy_json_object(
                self.properties, "node properties", InvalidNodeError
            ),
            "metadata": _copy_json_object(
                self.metadata, "node metadata", InvalidNodeError
            ),
        }

    @classmethod
    def from_dict(cls, data: object) -> DomainNode:
        record = _require_record(
            data,
            required={"id", "node_type", "name", "description"},
            allowed={"id", "node_type", "name", "description", "properties", "metadata"},
            label="node",
            error_type=InvalidNodeError,
        )
        return cls(
            id=record["id"],
            node_type=record["node_type"],
            name=record["name"],
            description=record["description"],
            properties=record.get("properties", {}),
            metadata=record.get("metadata", {}),
        )


@dataclass(frozen=True, slots=True)
class DomainRelationship:
    """An explicitly identified, directed relationship between domain nodes.

    Relationship names are extensible strings. ``CONTAINS`` is the one
    built-in type with hierarchical ownership semantics; other types may form
    cycles. Payload dictionaries are detached on construction and copied again
    when stored or returned by a graph.
    """

    id: str
    source_id: str
    target_id: str
    relationship_type: str
    properties: JSONObject = field(default_factory=dict)
    metadata: JSONObject = field(default_factory=dict)

    def __post_init__(self) -> None:
        _validate_identifier(self.id, "relationship ID", InvalidRelationshipError)
        _validate_identifier(self.source_id, "relationship source ID", InvalidRelationshipError)
        _validate_identifier(self.target_id, "relationship target ID", InvalidRelationshipError)
        _validate_type_name(
            self.relationship_type, "relationship type", InvalidRelationshipError
        )
        object.__setattr__(
            self, "properties",
            _copy_json_object(
                self.properties, "relationship properties", InvalidRelationshipError
            ),
        )
        object.__setattr__(
            self, "metadata",
            _copy_json_object(
                self.metadata, "relationship metadata", InvalidRelationshipError
            ),
        )

    def to_dict(self) -> dict:
        """Return a JSON-compatible record detached from this model."""
        return {
            "id": self.id,
            "source_id": self.source_id,
            "target_id": self.target_id,
            "relationship_type": self.relationship_type,
            "properties": _copy_json_object(
                self.properties, "relationship properties", InvalidRelationshipError
            ),
            "metadata": _copy_json_object(
                self.metadata, "relationship metadata", InvalidRelationshipError
            ),
        }

    @classmethod
    def from_dict(cls, data: object) -> DomainRelationship:
        record = _require_record(
            data,
            required={"id", "source_id", "target_id", "relationship_type"},
            allowed={
                "id", "source_id", "target_id", "relationship_type",
                "properties", "metadata",
            },
            label="relationship",
            error_type=InvalidRelationshipError,
        )
        return cls(
            id=record["id"],
            source_id=record["source_id"],
            target_id=record["target_id"],
            relationship_type=record["relationship_type"],
            properties=record.get("properties", {}),
            metadata=record.get("metadata", {}),
        )


@dataclass(frozen=True, slots=True)
class DomainGraphSnapshot:
    """Detached records and the exact graph revision they represent."""

    graph_id: str
    revision: int
    nodes: tuple[DomainNode, ...]
    relationships: tuple[DomainRelationship, ...]

    def __post_init__(self) -> None:
        _validate_identifier(self.graph_id, "graph ID", GraphValidationError)
        if isinstance(self.revision, bool) or not isinstance(self.revision, int) or self.revision < 0:
            raise GraphValidationError("graph revision must be a non-negative integer")
        if type(self.nodes) not in (tuple, list):
            raise GraphValidationError("snapshot nodes must be a sequence")
        if type(self.relationships) not in (tuple, list):
            raise GraphValidationError("snapshot relationships must be a sequence")
        try:
            nodes = tuple(
                DomainNode.from_dict(node.to_dict()) if isinstance(node, DomainNode)
                else DomainNode.from_dict(node)
                for node in self.nodes
            )
            relationships = tuple(
                DomainRelationship.from_dict(edge.to_dict())
                if isinstance(edge, DomainRelationship)
                else DomainRelationship.from_dict(edge)
                for edge in self.relationships
            )
        except AttributeError as exc:
            raise GraphValidationError("snapshot entries must be domain records") from exc
        object.__setattr__(self, "nodes", nodes)
        object.__setattr__(self, "relationships", relationships)
        node_ids = {node.id for node in nodes}
        if len(node_ids) != len(nodes):
            raise GraphValidationError("snapshot contains duplicate node IDs")
        relationship_ids = {relation.id for relation in relationships}
        if len(relationship_ids) != len(relationships):
            raise GraphValidationError("snapshot contains duplicate relationship IDs")
        for relation in relationships:
            if relation.source_id not in node_ids or relation.target_id not in node_ids:
                raise GraphValidationError(
                    f"snapshot relationship {relation.id!r} has a missing endpoint"
                )


__all__ = [
    "ASSOCIATED_WITH",
    "CONTAINS",
    "CONNECTS_TO",
    "CONTROLS",
    "copy_json_object",
    "DEPENDS_ON",
    "DomainGraphError",
    "DomainGraphSnapshot",
    "DomainNode",
    "DomainRelationship",
    "GraphLimitError",
    "GraphValidationError",
    "InvalidNodeError",
    "InvalidRelationshipError",
    "JSONObject",
    "JSONValue",
    "NodeHasChildrenError",
    "NodeNotFoundError",
    "PART_OF",
    "POWERED_BY",
    "REFERENCES",
    "RelationshipNotFoundError",
    "SIGNALS_TO",
    "UnsupportedSchemaVersionError",
    "DuplicateNodeError",
    "DuplicateRelationshipError",
    "ContainmentCycleError",
    "ContainmentError",
    "validate_json_payload",
]
