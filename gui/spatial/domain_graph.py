"""Thread-safe, renderer-independent graph of spatial domain objects.

``DomainGraph`` owns domain nodes and explicit directed relationships. It is
separate from ``SceneManager``, which owns presentation-oriented scene state.
Only ``CONTAINS`` relationships form a single-parent acyclic hierarchy; all
other relationship types may contain cycles.

Public methods hold an ``RLock`` while reading or mutating state. Records and
snapshots cross the graph boundary as defensive copies. Every successful
state-changing mutation increments ``revision`` exactly once; failed operations
and serialization do not change it. ``remove_node(cascade=False)`` refuses
nodes with containment children; cascade removal deletes descendants and all
incident relationships as one revision.

Serialization is deterministic, versioned JSON-compatible data. Conversion is
in-memory only; this class does not persist data to disk.
"""
from __future__ import annotations

import json
import re
import threading
import uuid
from collections.abc import Iterable
from typing import Any

from gui.spatial.graph_models import (
    CONTAINS,
    ContainmentCycleError,
    ContainmentError,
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
    RelationshipNotFoundError,
    UnsupportedSchemaVersionError,
)


SCHEMA_VERSION = 1
DEFAULT_MAX_NODES = 100_000
DEFAULT_MAX_RELATIONSHIPS = 500_000
DEFAULT_MAX_PAYLOAD_BYTES = 1_000_000
DEFAULT_MAX_PAYLOAD_DEPTH = 64
_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")


class DomainGraph:
    """Authoritative in-memory graph with validated indexes and revisions.

    ``max_nodes`` and ``max_relationships`` cap graph size. ``max_payload_bytes``
    applies to the combined properties and metadata of each record, measured as
    compact UTF-8 JSON. ``max_payload_depth`` counts nested containers beneath
    those two payload objects. Limits reject input; payloads are never truncated.
    """

    def __init__(
        self,
        graph_id: str | None = None,
        *,
        max_nodes: int = DEFAULT_MAX_NODES,
        max_relationships: int = DEFAULT_MAX_RELATIONSHIPS,
        max_payload_bytes: int = DEFAULT_MAX_PAYLOAD_BYTES,
        max_payload_depth: int = DEFAULT_MAX_PAYLOAD_DEPTH,
    ) -> None:
        if graph_id is None:
            graph_id = uuid.uuid4().hex
        if not isinstance(graph_id, str) or not graph_id or not self._valid_id(graph_id):
            raise GraphValidationError("graph ID is invalid")
        for label, value in (
            ("max_nodes", max_nodes),
            ("max_relationships", max_relationships),
            ("max_payload_bytes", max_payload_bytes),
            ("max_payload_depth", max_payload_depth),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise GraphValidationError(f"{label} must be a non-negative integer")
        if max_payload_bytes == 0 or max_payload_depth == 0:
            raise GraphValidationError("payload limits must be greater than zero")

        self._graph_id = graph_id
        self._max_nodes = max_nodes
        self._max_relationships = max_relationships
        self._max_payload_bytes = max_payload_bytes
        self._max_payload_depth = max_payload_depth
        self._lock = threading.RLock()
        self._revision = 0

        self._nodes: dict[str, DomainNode] = {}
        self._relationships: dict[str, DomainRelationship] = {}
        self._outgoing: dict[str, set[str]] = {}
        self._incoming: dict[str, set[str]] = {}
        self._containment_parent: dict[str, str] = {}
        self._containment_children: dict[str, set[str]] = {}
        self._relationship_signatures: dict[tuple, str] = {}

    @staticmethod
    def _valid_id(value: str) -> bool:
        return isinstance(value, str) and bool(_IDENTIFIER_RE.fullmatch(value))

    @staticmethod
    def _copy_node(node: DomainNode) -> DomainNode:
        return DomainNode(
            id=node.id,
            node_type=node.node_type,
            name=node.name,
            description=node.description,
            properties=node.properties,
            metadata=node.metadata,
        )

    @staticmethod
    def _copy_relationship(relationship: DomainRelationship) -> DomainRelationship:
        return DomainRelationship(
            id=relationship.id,
            source_id=relationship.source_id,
            target_id=relationship.target_id,
            relationship_type=relationship.relationship_type,
            properties=relationship.properties,
            metadata=relationship.metadata,
        )

    @staticmethod
    def _relationship_signature(relationship: DomainRelationship) -> tuple:
        canonical_payload = json.dumps(
            [relationship.properties, relationship.metadata],
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
        return (
            relationship.source_id,
            relationship.target_id,
            relationship.relationship_type,
            canonical_payload,
        )

    def _check_payload_limits(self, properties: dict, metadata: dict, label: str) -> None:
        try:
            payload = json.dumps(
                {"properties": properties, "metadata": metadata},
                separators=(",", ":"),
                ensure_ascii=False,
                allow_nan=False,
            )
            size = len(payload.encode("utf-8"))
        except (TypeError, ValueError, RecursionError, OverflowError) as exc:
            raise GraphValidationError(f"{label} payload is not valid JSON") from exc
        if size > self._max_payload_bytes:
            raise GraphLimitError(
                f"{label} payload is {size} bytes; limit is {self._max_payload_bytes}"
            )

        maximum_depth = 0
        stack: list[tuple[Any, int]] = [
            (value, 1)
            for root in (properties, metadata)
            for value in root.values()
        ]
        while stack:
            value, depth = stack.pop()
            if type(value) not in (dict, list):
                continue
            maximum_depth = max(maximum_depth, depth)
            if type(value) is dict:
                stack.extend((child, depth + 1) for child in value.values())
            else:
                stack.extend((child, depth + 1) for child in value)
        if maximum_depth > self._max_payload_depth:
            raise GraphLimitError(
                f"{label} payload depth is {maximum_depth}; "
                f"limit is {self._max_payload_depth}"
            )

    @property
    def graph_id(self) -> str:
        """Stable identity for this graph instance."""
        return self._graph_id

    @property
    def revision(self) -> int:
        """The revision number, protected by the graph lock."""
        with self._lock:
            return self._revision

    def add_node(self, node: DomainNode) -> DomainNode:
        """Add one node, returning a defensive copy."""
        if not isinstance(node, DomainNode):
            raise InvalidNodeError("node must be a DomainNode")
        stored = self._copy_node(node)
        self._check_payload_limits(stored.properties, stored.metadata, f"node {stored.id!r}")

        with self._lock:
            if stored.id in self._nodes:
                raise DuplicateNodeError(f"node ID already exists: {stored.id}")
            if len(self._nodes) >= self._max_nodes:
                raise GraphLimitError(f"graph node limit reached ({self._max_nodes})")
            self._nodes[stored.id] = stored
            self._outgoing[stored.id] = set()
            self._incoming[stored.id] = set()
            self._containment_children[stored.id] = set()
            self._revision += 1
            return self._copy_node(stored)

    def add_relationship(
        self, relationship: DomainRelationship
    ) -> DomainRelationship:
        """Add a directed edge after validating endpoints and containment rules."""
        if not isinstance(relationship, DomainRelationship):
            raise InvalidRelationshipError("relationship must be a DomainRelationship")
        stored = self._copy_relationship(relationship)
        self._check_payload_limits(
            stored.properties, stored.metadata, f"relationship {stored.id!r}"
        )
        signature = self._relationship_signature(stored)

        with self._lock:
            if stored.id in self._relationships:
                raise DuplicateRelationshipError(
                    f"relationship ID already exists: {stored.id}"
                )
            if stored.source_id not in self._nodes:
                raise NodeNotFoundError(
                    f"relationship source node not found: {stored.source_id}"
                )
            if stored.target_id not in self._nodes:
                raise NodeNotFoundError(
                    f"relationship target node not found: {stored.target_id}"
                )
            if signature in self._relationship_signatures:
                raise DuplicateRelationshipError(
                    "an identical directed relationship already exists"
                )
            if len(self._relationships) >= self._max_relationships:
                raise GraphLimitError(
                    f"graph relationship limit reached ({self._max_relationships})"
                )

            if stored.relationship_type == CONTAINS:
                self._validate_new_containment(stored)

            self._relationships[stored.id] = stored
            self._relationship_signatures[signature] = stored.id
            self._outgoing[stored.source_id].add(stored.id)
            self._incoming[stored.target_id].add(stored.id)
            if stored.relationship_type == CONTAINS:
                self._containment_parent[stored.target_id] = stored.source_id
                self._containment_children[stored.source_id].add(stored.target_id)
            self._revision += 1
            return self._copy_relationship(stored)

    def _validate_new_containment(self, relationship: DomainRelationship) -> None:
        parent_id = relationship.source_id
        child_id = relationship.target_id
        if parent_id == child_id:
            raise ContainmentCycleError("a node cannot contain itself")
        if child_id in self._containment_parent:
            existing_parent = self._containment_parent[child_id]
            raise ContainmentError(
                f"node {child_id!r} already has containment parent {existing_parent!r}"
            )

        ancestor_id: str | None = parent_id
        while ancestor_id is not None:
            if ancestor_id == child_id:
                raise ContainmentCycleError(
                    f"containment would make {child_id!r} its own ancestor"
                )
            ancestor_id = self._containment_parent.get(ancestor_id)

    def get_node(self, node_id: str) -> DomainNode:
        if not self._valid_id(node_id):
            raise InvalidNodeError("node ID is invalid")
        with self._lock:
            node = self._nodes.get(node_id)
            if node is None:
                raise NodeNotFoundError(f"node not found: {node_id}")
            return self._copy_node(node)

    def get_relationship(self, relationship_id: str) -> DomainRelationship:
        if not self._valid_id(relationship_id):
            raise InvalidRelationshipError("relationship ID is invalid")
        with self._lock:
            relationship = self._relationships.get(relationship_id)
            if relationship is None:
                raise RelationshipNotFoundError(
                    f"relationship not found: {relationship_id}"
                )
            return self._copy_relationship(relationship)

    def get_nodes(self) -> tuple[DomainNode, ...]:
        with self._lock:
            return tuple(self._copy_node(self._nodes[key]) for key in sorted(self._nodes))

    def get_relationships(self) -> tuple[DomainRelationship, ...]:
        with self._lock:
            return tuple(
                self._copy_relationship(self._relationships[key])
                for key in sorted(self._relationships)
            )

    def get_parent(self, node_id: str) -> DomainNode | None:
        if not self._valid_id(node_id):
            raise InvalidNodeError("node ID is invalid")
        with self._lock:
            if node_id not in self._nodes:
                raise NodeNotFoundError(f"node not found: {node_id}")
            parent_id = self._containment_parent.get(node_id)
            return self._copy_node(self._nodes[parent_id]) if parent_id else None

    def get_children(self, node_id: str) -> tuple[DomainNode, ...]:
        if not self._valid_id(node_id):
            raise InvalidNodeError("node ID is invalid")
        with self._lock:
            if node_id not in self._nodes:
                raise NodeNotFoundError(f"node not found: {node_id}")
            children = self._containment_children[node_id]
            return tuple(self._copy_node(self._nodes[key]) for key in sorted(children))

    def get_incoming_relationships(
        self, node_id: str
    ) -> tuple[DomainRelationship, ...]:
        if not self._valid_id(node_id):
            raise InvalidNodeError("node ID is invalid")
        with self._lock:
            if node_id not in self._nodes:
                raise NodeNotFoundError(f"node not found: {node_id}")
            relationship_ids = self._incoming[node_id]
            return tuple(
                self._copy_relationship(self._relationships[key])
                for key in sorted(relationship_ids)
            )

    def get_outgoing_relationships(
        self, node_id: str
    ) -> tuple[DomainRelationship, ...]:
        if not self._valid_id(node_id):
            raise InvalidNodeError("node ID is invalid")
        with self._lock:
            if node_id not in self._nodes:
                raise NodeNotFoundError(f"node not found: {node_id}")
            relationship_ids = self._outgoing[node_id]
            return tuple(
                self._copy_relationship(self._relationships[key])
                for key in sorted(relationship_ids)
            )

    def remove_relationship(self, relationship_id: str) -> DomainRelationship:
        """Remove one edge and all corresponding indexes as one revision."""
        if not self._valid_id(relationship_id):
            raise InvalidRelationshipError("relationship ID is invalid")
        with self._lock:
            relationship = self._relationships.get(relationship_id)
            if relationship is None:
                raise RelationshipNotFoundError(
                    f"relationship not found: {relationship_id}"
                )
            removed = self._copy_relationship(relationship)
            self._remove_relationship_locked(relationship_id)
            self._revision += 1
            return removed

    def _remove_relationship_locked(self, relationship_id: str) -> None:
        relationship = self._relationships.pop(relationship_id)
        self._outgoing[relationship.source_id].remove(relationship_id)
        self._incoming[relationship.target_id].remove(relationship_id)
        self._relationship_signatures.pop(self._relationship_signature(relationship))
        if relationship.relationship_type == CONTAINS:
            self._containment_parent.pop(relationship.target_id)
            self._containment_children[relationship.source_id].remove(
                relationship.target_id
            )

    def remove_node(self, node_id: str, cascade: bool = False) -> tuple[DomainNode, ...]:
        """Remove a node; optionally remove its containment descendants.

        The result contains defensive copies in deterministic ID order. Any
        relationships incident to a removed node are removed as part of this
        one logical mutation.
        """
        if not isinstance(cascade, bool):
            raise GraphValidationError("cascade must be a boolean")
        if not self._valid_id(node_id):
            raise InvalidNodeError("node ID is invalid")
        with self._lock:
            if node_id not in self._nodes:
                raise NodeNotFoundError(f"node not found: {node_id}")
            if not cascade and self._containment_children[node_id]:
                raise NodeHasChildrenError(
                    f"node {node_id!r} still contains child nodes"
                )

            removed_ids = {node_id}
            if cascade:
                stack = list(self._containment_children[node_id])
                while stack:
                    child_id = stack.pop()
                    if child_id not in removed_ids:
                        removed_ids.add(child_id)
                        stack.extend(self._containment_children[child_id])

            removed_nodes = tuple(
                self._copy_node(self._nodes[key]) for key in sorted(removed_ids)
            )
            incident_relationship_ids: set[str] = set()
            for removed_id in removed_ids:
                incident_relationship_ids.update(self._outgoing[removed_id])
                incident_relationship_ids.update(self._incoming[removed_id])

            for relationship_id in sorted(incident_relationship_ids):
                self._remove_relationship_locked(relationship_id)

            for removed_id in removed_ids:
                parent_id = self._containment_parent.pop(removed_id, None)
                if parent_id is not None and parent_id not in removed_ids:
                    self._containment_children[parent_id].remove(removed_id)
                self._containment_children.pop(removed_id)
                self._outgoing.pop(removed_id)
                self._incoming.pop(removed_id)
                self._nodes.pop(removed_id)

            self._revision += 1
            return removed_nodes

    def validate(self) -> None:
        """Validate records, references, containment and every derived index.

        Raises :class:`GraphValidationError` or a more specific graph exception
        on the first invalid invariant. A valid graph returns ``None``.
        """
        with self._lock:
            if not self._valid_id(self._graph_id):
                raise GraphValidationError("graph ID is invalid")
            if isinstance(self._revision, bool) or not isinstance(self._revision, int) or self._revision < 0:
                raise GraphValidationError("graph revision is invalid")
            if len(self._nodes) > self._max_nodes:
                raise GraphLimitError("graph exceeds its configured node limit")
            if len(self._relationships) > self._max_relationships:
                raise GraphLimitError("graph exceeds its configured relationship limit")

            expected_outgoing = {node_id: set() for node_id in self._nodes}
            expected_incoming = {node_id: set() for node_id in self._nodes}
            expected_parent: dict[str, str] = {}
            expected_children = {node_id: set() for node_id in self._nodes}
            expected_signatures: dict[tuple, str] = {}

            for node_id, node in self._nodes.items():
                if not isinstance(node, DomainNode) or node.id != node_id:
                    raise GraphValidationError(f"invalid node record at key {node_id!r}")
                try:
                    copied = self._copy_node(node)
                    self._check_payload_limits(
                        copied.properties, copied.metadata, f"node {node_id!r}"
                    )
                except DomainGraphError as exc:
                    raise GraphValidationError(
                        f"invalid node {node_id!r}: {exc}"
                    ) from exc

            for relationship_id, relationship in self._relationships.items():
                if (
                    not isinstance(relationship, DomainRelationship)
                    or relationship.id != relationship_id
                ):
                    raise GraphValidationError(
                        f"invalid relationship record at key {relationship_id!r}"
                    )
                if relationship.source_id not in self._nodes:
                    raise GraphValidationError(
                        f"relationship {relationship_id!r} has a missing source"
                    )
                if relationship.target_id not in self._nodes:
                    raise GraphValidationError(
                        f"relationship {relationship_id!r} has a missing target"
                    )
                try:
                    copied = self._copy_relationship(relationship)
                    self._check_payload_limits(
                        copied.properties,
                        copied.metadata,
                        f"relationship {relationship_id!r}",
                    )
                    signature = self._relationship_signature(copied)
                except DomainGraphError as exc:
                    raise GraphValidationError(
                        f"invalid relationship {relationship_id!r}: {exc}"
                    ) from exc
                if signature in expected_signatures:
                    raise GraphValidationError(
                        f"duplicate identical relationships: "
                        f"{expected_signatures[signature]!r} and {relationship_id!r}"
                    )
                expected_signatures[signature] = relationship_id
                expected_outgoing[relationship.source_id].add(relationship_id)
                expected_incoming[relationship.target_id].add(relationship_id)

                if relationship.relationship_type == CONTAINS:
                    if relationship.source_id == relationship.target_id:
                        raise ContainmentCycleError("a node cannot contain itself")
                    if relationship.target_id in expected_parent:
                        raise ContainmentError(
                            f"node {relationship.target_id!r} has multiple parents"
                        )
                    expected_parent[relationship.target_id] = relationship.source_id
                    expected_children[relationship.source_id].add(
                        relationship.target_id
                    )

            for node_id in self._nodes:
                ancestor_id = expected_parent.get(node_id)
                visited = {node_id}
                while ancestor_id is not None:
                    if ancestor_id in visited:
                        raise ContainmentCycleError(
                            f"containment cycle includes node {ancestor_id!r}"
                        )
                    visited.add(ancestor_id)
                    ancestor_id = expected_parent.get(ancestor_id)

            if self._outgoing != expected_outgoing:
                raise GraphValidationError("outgoing relationship index is inconsistent")
            if self._incoming != expected_incoming:
                raise GraphValidationError("incoming relationship index is inconsistent")
            if self._containment_parent != expected_parent:
                raise GraphValidationError("containment parent index is inconsistent")
            if self._containment_children != expected_children:
                raise GraphValidationError("containment children index is inconsistent")
            if self._relationship_signatures != expected_signatures:
                raise GraphValidationError("relationship signature index is inconsistent")

    def snapshot(self) -> DomainGraphSnapshot:
        """Capture a detached, internally consistent view at one revision."""
        with self._lock:
            nodes = tuple(
                self._copy_node(self._nodes[key]) for key in sorted(self._nodes)
            )
            relationships = tuple(
                self._copy_relationship(self._relationships[key])
                for key in sorted(self._relationships)
            )
            return DomainGraphSnapshot(
                graph_id=self._graph_id,
                revision=self._revision,
                nodes=nodes,
                relationships=relationships,
            )

    def to_dict(self) -> dict:
        """Return a deterministic, versioned and detached JSON-compatible graph."""
        with self._lock:
            return {
                "schema_version": SCHEMA_VERSION,
                "graph_id": self._graph_id,
                "revision": self._revision,
                "nodes": [
                    self._nodes[node_id].to_dict() for node_id in sorted(self._nodes)
                ],
                "relationships": [
                    self._relationships[relationship_id].to_dict()
                    for relationship_id in sorted(self._relationships)
                ],
            }

    @classmethod
    def from_dict(
        cls,
        data: object,
        *,
        max_nodes: int = DEFAULT_MAX_NODES,
        max_relationships: int = DEFAULT_MAX_RELATIONSHIPS,
        max_payload_bytes: int = DEFAULT_MAX_PAYLOAD_BYTES,
        max_payload_depth: int = DEFAULT_MAX_PAYLOAD_DEPTH,
    ) -> DomainGraph:
        """Build and validate a new graph from schema version 1 data.

        The new graph remains local until every record and relationship has
        passed validation; malformed input never partially publishes a graph.
        """
        if type(data) is not dict:
            raise GraphValidationError("serialized graph must be an object")
        if any(type(key) is not str for key in data):
            raise GraphValidationError("serialized graph must use string field names")
        required = {"schema_version", "graph_id", "revision", "nodes", "relationships"}
        missing = required - data.keys()
        extra = data.keys() - required
        if missing:
            raise GraphValidationError(
                f"serialized graph is missing fields: {', '.join(sorted(missing))}"
            )
        if extra:
            raise GraphValidationError(
                f"serialized graph has unsupported fields: {', '.join(sorted(extra))}"
            )
        schema_version = data["schema_version"]
        if isinstance(schema_version, bool) or not isinstance(schema_version, int):
            raise GraphValidationError("schema_version must be an integer")
        if schema_version != SCHEMA_VERSION:
            raise UnsupportedSchemaVersionError(
                f"unsupported graph schema version: {schema_version}"
            )
        revision = data["revision"]
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 0:
            raise GraphValidationError("serialized graph revision must be non-negative")
        if type(data["nodes"]) is not list:
            raise GraphValidationError("serialized graph nodes must be a list")
        if type(data["relationships"]) is not list:
            raise GraphValidationError("serialized graph relationships must be a list")

        graph = cls(
            graph_id=data["graph_id"],
            max_nodes=max_nodes,
            max_relationships=max_relationships,
            max_payload_bytes=max_payload_bytes,
            max_payload_depth=max_payload_depth,
        )
        for node_record in data["nodes"]:
            graph.add_node(DomainNode.from_dict(node_record))
        for relationship_record in data["relationships"]:
            graph.add_relationship(DomainRelationship.from_dict(relationship_record))
        with graph._lock:
            graph._revision = revision
        graph.validate()
        return graph


__all__ = [
    "DEFAULT_MAX_NODES",
    "DEFAULT_MAX_PAYLOAD_BYTES",
    "DEFAULT_MAX_PAYLOAD_DEPTH",
    "DEFAULT_MAX_RELATIONSHIPS",
    "DomainGraph",
    "SCHEMA_VERSION",
]
