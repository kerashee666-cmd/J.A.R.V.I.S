import copy
import math
import subprocess
import sys
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor

from gui.spatial.domain_graph import DomainGraph
from gui.spatial.graph_models import (
    CONTAINS,
    SIGNALS_TO,
    ContainmentCycleError,
    ContainmentError,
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


def node(node_id, node_type="component", **changes):
    values = {
        "id": node_id,
        "node_type": node_type,
        "name": node_id.replace("_", " ").title(),
        "description": "",
    }
    values.update(changes)
    return DomainNode(**values)


def edge(edge_id, source, target, relationship_type=SIGNALS_TO, **changes):
    values = {
        "id": edge_id,
        "source_id": source,
        "target_id": target,
        "relationship_type": relationship_type,
    }
    values.update(changes)
    return DomainRelationship(**values)


def make_nand_graph():
    graph = DomainGraph(graph_id="nand-example")
    records = (
        node("nand_gate", "nand_gate", properties={"inputs": 2}),
        node("input_a", "logic_input", metadata={"label": "A"}),
        node("input_b", "logic_input", metadata={"label": "B"}),
        node("and_operation", "logic_operation"),
        node("inversion_bubble", "logic_component"),
        node("output_y", "logic_output"),
    )
    for record in records:
        graph.add_node(record)

    relations = (
        edge("contains-input-a", "nand_gate", "input_a", CONTAINS),
        edge("contains-input-b", "nand_gate", "input_b", CONTAINS),
        edge("contains-and", "nand_gate", "and_operation", CONTAINS),
        edge("contains-inverter", "nand_gate", "inversion_bubble", CONTAINS),
        edge("contains-output", "nand_gate", "output_y", CONTAINS),
        edge("signal-a", "input_a", "and_operation"),
        edge("signal-b", "input_b", "and_operation"),
        edge("signal-and", "and_operation", "inversion_bubble"),
        edge("signal-output", "inversion_bubble", "output_y"),
    )
    for relation in relations:
        graph.add_relationship(relation)
    return graph


class DomainGraphModelTests(unittest.TestCase):
    def test_domain_graph_import_does_not_load_qt(self):
        code = (
            "import sys; from gui.spatial.domain_graph import DomainGraph; "
            "assert not any(name.startswith('PyQt6') for name in sys.modules)"
        )
        result = subprocess.run(
            [sys.executable, "-c", code],
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_node_validation_and_defensive_model_copy(self):
        supplied = {"nested": {"values": [1, True, None]}}
        record = node("sensor", "sensor", properties=supplied)
        supplied["nested"]["values"].append(2)
        self.assertEqual(record.properties["nested"]["values"], [1, True, None])

        with self.assertRaises(InvalidNodeError):
            node("")
        with self.assertRaises(InvalidNodeError):
            node("caf\u00e9")
        with self.assertRaises(InvalidNodeError):
            node("bad-type", "contains spaces")
        with self.assertRaises(InvalidNodeError):
            node("bad-name", name=4)
        with self.assertRaises(GraphValidationError):
            DomainGraph(graph_id="caf\u00e9")

    def test_relationship_validation_and_extensible_types(self):
        relation = edge("custom-edge", "a", "b", "CUSTOM_RELATION.v2")
        self.assertEqual(relation.relationship_type, "CUSTOM_RELATION.v2")
        with self.assertRaises(InvalidRelationshipError):
            edge("", "a", "b")
        with self.assertRaises(InvalidRelationshipError):
            edge("bad-edge", "a", "b", "bad type")

    def test_model_rejects_non_json_and_circular_payloads(self):
        cyclic = []
        cyclic.append(cyclic)
        shared = []
        invalid_values = (
            {"bad": float("nan")},
            {"bad": math.inf},
            {"bad": -math.inf},
            {"bad": {1: "not a string key"}},
            {"bad": {1, 2}},
            {"bad": object()},
            {"bad": cyclic},
            {"bad": {"first": shared, "second": shared}},
        )
        for payload in invalid_values:
            with self.subTest(payload_type=type(payload["bad"]).__name__):
                with self.assertRaises(InvalidNodeError):
                    node("invalid", properties=payload)

        with self.assertRaises(InvalidRelationshipError):
            edge("invalid", "a", "b", properties={"bad": float("nan")})


class DomainGraphNodeTests(unittest.TestCase):
    def setUp(self):
        self.graph = DomainGraph(graph_id="test-graph")

    def test_add_get_and_duplicate_node(self):
        added = self.graph.add_node(node("a", "sensor", name="Sensor A"))
        self.assertEqual(added.id, "a")
        self.assertEqual(self.graph.get_node("a").name, "Sensor A")
        with self.assertRaises(DuplicateNodeError):
            self.graph.add_node(node("a"))
        with self.assertRaises(NodeNotFoundError):
            self.graph.get_node("missing")
        with self.assertRaises(InvalidNodeError):
            self.graph.get_node(None)

    def test_graph_copies_input_and_returned_node_payloads(self):
        supplied = {"channels": [{"name": "left"}]}
        self.graph.add_node(node("sensor", properties=supplied))
        supplied["channels"][0]["name"] = "changed outside"
        self.assertEqual(
            self.graph.get_node("sensor").properties["channels"][0]["name"], "left"
        )

        returned = self.graph.get_node("sensor")
        returned.properties["channels"][0]["name"] = "changed by reader"
        returned.metadata["new"] = True
        self.assertEqual(
            self.graph.get_node("sensor").properties["channels"][0]["name"], "left"
        )
        self.assertEqual(self.graph.get_node("sensor").metadata, {})

        listed = self.graph.get_nodes()
        listed[0].properties["channels"].clear()
        self.assertEqual(
            self.graph.get_node("sensor").properties["channels"], [{"name": "left"}]
        )


class DomainGraphRelationshipTests(unittest.TestCase):
    def setUp(self):
        self.graph = DomainGraph(graph_id="edge-graph")
        self.graph.add_node(node("a"))
        self.graph.add_node(node("b"))
        self.graph.add_node(node("c"))

    def test_directed_edge_lookup_and_duplicate_detection(self):
        relation = self.graph.add_relationship(edge("a-b", "a", "b"))
        self.graph.add_relationship(edge("c-b", "c", "b"))
        self.assertEqual(relation.source_id, "a")
        self.assertEqual(
            [item.id for item in self.graph.get_outgoing_relationships("a")],
            ["a-b"],
        )
        self.assertEqual(
            [item.id for item in self.graph.get_incoming_relationships("b")],
            ["a-b", "c-b"],
        )

        with self.assertRaises(DuplicateRelationshipError):
            self.graph.add_relationship(edge("different-id", "a", "b"))
        with self.assertRaises(DuplicateRelationshipError):
            self.graph.add_relationship(edge("a-b", "a", "c"))
        with self.assertRaises(NodeNotFoundError):
            self.graph.add_relationship(edge("missing-source", "missing", "a"))
        with self.assertRaises(NodeNotFoundError):
            self.graph.add_relationship(edge("missing-target", "a", "missing"))
        with self.assertRaises(NodeNotFoundError):
            self.graph.get_outgoing_relationships("missing")

    def test_relationship_deletion_updates_all_indexes(self):
        self.graph.add_relationship(edge("a-b", "a", "b"))
        self.graph.add_relationship(edge("a-c", "a", "c"))
        removed = self.graph.remove_relationship("a-b")
        self.assertEqual(removed.id, "a-b")
        self.assertEqual(
            [item.id for item in self.graph.get_outgoing_relationships("a")],
            ["a-c"],
        )
        self.assertEqual(self.graph.get_incoming_relationships("b"), ())
        with self.assertRaises(RelationshipNotFoundError):
            self.graph.get_relationship("a-b")
        with self.assertRaises(RelationshipNotFoundError):
            self.graph.remove_relationship("a-b")
        self.assertIsNone(self.graph.validate())

    def test_parallel_relationships_with_distinct_payload_are_distinct(self):
        self.graph.add_relationship(edge("a-b-one", "a", "b", properties={"port": 1}))
        self.graph.add_relationship(edge("a-b-two", "a", "b", properties={"port": 2}))
        self.assertEqual(len(self.graph.get_outgoing_relationships("a")), 2)

    def test_semantic_relationship_cycles_are_valid(self):
        self.graph.add_relationship(edge("a-b", "a", "b"))
        self.graph.add_relationship(edge("b-a", "b", "a"))
        self.assertEqual(len(self.graph.get_outgoing_relationships("a")), 1)
        self.assertEqual(len(self.graph.get_outgoing_relationships("b")), 1)
        self.assertIsNone(self.graph.validate())

    def test_node_removal_cleans_incident_edges_and_indexes(self):
        self.graph.add_relationship(edge("a-b", "a", "b"))
        self.graph.add_relationship(edge("b-c", "b", "c"))
        removed = self.graph.remove_node("b")
        self.assertEqual([item.id for item in removed], ["b"])
        self.assertEqual({item.id for item in self.graph.get_nodes()}, {"a", "c"})
        self.assertEqual(self.graph.get_relationships(), ())
        self.assertEqual(self.graph.get_outgoing_relationships("a"), ())
        self.assertEqual(self.graph.get_incoming_relationships("c"), ())
        self.assertIsNone(self.graph.validate())


class DomainGraphContainmentTests(unittest.TestCase):
    def setUp(self):
        self.graph = DomainGraph(graph_id="containment-graph")
        for node_id in ("root", "child", "grandchild", "other"):
            self.graph.add_node(node(node_id))

    def test_parent_children_and_single_parent(self):
        self.graph.add_relationship(edge("root-child", "root", "child", CONTAINS))
        self.graph.add_relationship(edge("root-other", "root", "other", CONTAINS))
        self.assertEqual(self.graph.get_parent("child").id, "root")
        self.assertIsNone(self.graph.get_parent("root"))
        self.assertEqual(
            [child.id for child in self.graph.get_children("root")],
            ["child", "other"],
        )
        with self.assertRaises(ContainmentError):
            self.graph.add_relationship(edge("other-child", "other", "child", CONTAINS))

    def test_self_direct_and_indirect_containment_cycles_rejected_atomically(self):
        before = self.graph.revision
        with self.assertRaises(ContainmentCycleError):
            self.graph.add_relationship(edge("self", "root", "root", CONTAINS))
        self.assertEqual(self.graph.revision, before)

        self.graph.add_relationship(edge("root-child", "root", "child", CONTAINS))
        before = self.graph.revision
        with self.assertRaises(ContainmentCycleError):
            self.graph.add_relationship(edge("child-root", "child", "root", CONTAINS))
        self.assertEqual(self.graph.revision, before)
        self.graph.add_relationship(
            edge("child-grandchild", "child", "grandchild", CONTAINS)
        )
        before = self.graph.revision
        with self.assertRaises(ContainmentCycleError):
            self.graph.add_relationship(
                edge("grandchild-root", "grandchild", "root", CONTAINS)
            )
        self.assertEqual(self.graph.revision, before)
        self.assertEqual(self.graph.get_parent("root"), None)
        self.assertEqual(self.graph.get_parent("child").id, "root")
        self.assertIsNone(self.graph.validate())

    def test_remove_parent_without_cascade_is_rejected_without_changes(self):
        self.graph.add_relationship(edge("root-child", "root", "child", CONTAINS))
        revision = self.graph.revision
        with self.assertRaises(NodeHasChildrenError):
            self.graph.remove_node("root")
        self.assertEqual(self.graph.revision, revision)
        self.assertEqual(self.graph.get_children("root")[0].id, "child")
        self.assertIsNone(self.graph.validate())

    def test_cascade_removal_cleans_descendants_and_incident_semantic_edges(self):
        self.graph.add_relationship(edge("root-child", "root", "child", CONTAINS))
        self.graph.add_relationship(
            edge("child-grandchild", "child", "grandchild", CONTAINS)
        )
        self.graph.add_relationship(edge("child-other", "child", "other"))
        self.graph.add_relationship(edge("other-grandchild", "other", "grandchild"))
        revision = self.graph.revision

        removed = self.graph.remove_node("child", cascade=True)
        self.assertEqual({item.id for item in removed}, {"child", "grandchild"})
        self.assertEqual(self.graph.revision, revision + 1)
        self.assertEqual({item.id for item in self.graph.get_nodes()}, {"root", "other"})
        self.assertEqual(self.graph.get_children("root"), ())
        self.assertEqual(self.graph.get_parent("root"), None)
        self.assertEqual(self.graph.get_incoming_relationships("other"), ())
        self.assertEqual(self.graph.get_outgoing_relationships("other"), ())
        self.assertEqual(self.graph.get_relationships(), ())
        self.assertIsNone(self.graph.validate())


class DomainGraphRevisionTests(unittest.TestCase):
    def test_revision_and_snapshot_capture(self):
        graph = DomainGraph(graph_id="revision-graph")
        self.assertEqual(graph.revision, 0)
        graph.add_node(node("a"))
        self.assertEqual(graph.revision, 1)
        snapshot = graph.snapshot()
        self.assertEqual(snapshot.revision, 1)

        graph.add_node(node("b"))
        graph.add_relationship(edge("a-b", "a", "b"))
        self.assertEqual(graph.revision, 3)
        self.assertEqual(snapshot.revision, 1)
        snapshot.nodes[0].properties["snapshot-only"] = True
        self.assertEqual(graph.get_node("a").properties, {})

        before = graph.revision
        with self.assertRaises(DuplicateNodeError):
            graph.add_node(node("a"))
        with self.assertRaises(NodeNotFoundError):
            graph.add_relationship(edge("bad", "a", "missing"))
        self.assertEqual(graph.revision, before)

    def test_cascade_counts_as_one_revision(self):
        graph = make_nand_graph()
        revision = graph.revision
        removed = graph.remove_node("nand_gate", cascade=True)
        self.assertEqual(len(removed), 6)
        self.assertEqual(graph.revision, revision + 1)


class DomainGraphSerializationTests(unittest.TestCase):
    def test_empty_graph_round_trip(self):
        graph = DomainGraph(graph_id="empty-graph")
        restored = DomainGraph.from_dict(graph.to_dict())
        self.assertEqual(restored.to_dict(), graph.to_dict())
        self.assertEqual(restored.revision, 0)

    def test_full_graph_and_nand_structure_round_trip(self):
        graph = make_nand_graph()
        before = graph.to_dict()
        restored = DomainGraph.from_dict(before)
        self.assertEqual(restored.graph_id, graph.graph_id)
        self.assertEqual(restored.revision, graph.revision)
        self.assertEqual(restored.to_dict(), before)
        self.assertEqual(
            {item.id for item in restored.get_children("nand_gate")},
            {"input_a", "input_b", "and_operation", "inversion_bubble", "output_y"},
        )
        self.assertEqual(
            {item.id for item in restored.get_outgoing_relationships("and_operation")},
            {"signal-and"},
        )
        self.assertEqual(restored.get_node("nand_gate").properties, {"inputs": 2})
        self.assertEqual(restored.get_node("input_a").metadata, {"label": "A"})

    def test_serialization_is_stably_sorted_and_returns_detached_data(self):
        graph = DomainGraph(graph_id="stable-graph")
        graph.add_node(
            node("z", properties={"z-key": 1, "a-key": 2})
        )
        graph.add_node(node("a"))
        graph.add_relationship(edge("z-a", "z", "a"))
        first = graph.to_dict()
        second = graph.to_dict()
        self.assertEqual(first, second)
        self.assertEqual([item["id"] for item in first["nodes"]], ["a", "z"])
        self.assertEqual(
            list(first["nodes"][1]["properties"]), ["a-key", "z-key"]
        )
        first["nodes"][0]["properties"]["external"] = True
        self.assertEqual(graph.get_node("a").properties, {})

    def test_rejects_malformed_schema_duplicates_and_dangling_edges(self):
        base = make_nand_graph().to_dict()
        invalid_field_name = copy.deepcopy(base)
        invalid_field_name[1] = "not-json-object-field"
        with self.assertRaises(GraphValidationError):
            DomainGraph.from_dict(invalid_field_name)

        with self.assertRaises(InvalidNodeError):
            DomainNode.from_dict({1: "not-json-object-field"})

        unsupported = copy.deepcopy(base)
        unsupported["schema_version"] = 2
        with self.assertRaises(UnsupportedSchemaVersionError):
            DomainGraph.from_dict(unsupported)

        duplicate_nodes = copy.deepcopy(base)
        duplicate_nodes["nodes"].append(copy.deepcopy(duplicate_nodes["nodes"][0]))
        with self.assertRaises(DuplicateNodeError):
            DomainGraph.from_dict(duplicate_nodes)

        duplicate_edges = copy.deepcopy(base)
        duplicate_edges["relationships"].append(
            copy.deepcopy(duplicate_edges["relationships"][0])
        )
        with self.assertRaises(DuplicateRelationshipError):
            DomainGraph.from_dict(duplicate_edges)

        dangling = copy.deepcopy(base)
        dangling["relationships"][0]["source_id"] = "absent"
        with self.assertRaises(NodeNotFoundError):
            DomainGraph.from_dict(dangling)

        malformed = copy.deepcopy(base)
        malformed["nodes"] = {}
        with self.assertRaises(GraphValidationError):
            DomainGraph.from_dict(malformed)

    def test_rejects_invalid_containment_in_serialized_graph(self):
        graph = DomainGraph(graph_id="invalid-containment")
        graph.add_node(node("a"))
        graph.add_node(node("b"))
        graph.add_node(node("c"))
        data = graph.to_dict()
        data["relationships"] = [
            edge("a-b", "a", "b", CONTAINS).to_dict(),
            edge("b-a", "b", "a", CONTAINS).to_dict(),
        ]
        with self.assertRaises(ContainmentCycleError):
            DomainGraph.from_dict(data)

    def test_invalid_or_over_limit_payload_does_not_mutate_graph(self):
        graph = DomainGraph(graph_id="limited", max_payload_bytes=40, max_payload_depth=2)
        revision = graph.revision
        with self.assertRaises(GraphLimitError):
            graph.add_node(node("too-large", properties={"text": "x" * 100}))
        with self.assertRaises(GraphLimitError):
            graph.add_node(node("too-deep", properties={"a": {"b": {"c": 1}}}))
        self.assertEqual(graph.revision, revision)
        self.assertEqual(graph.get_nodes(), ())

        for payload in ({"n": math.nan}, {"n": math.inf}, {"value": object()}):
            data = {
                "schema_version": 1,
                "graph_id": "invalid-payload",
                "revision": 0,
                "nodes": [{
                    "id": "invalid",
                    "node_type": "component",
                    "name": "Invalid",
                    "description": "",
                    "properties": payload,
                    "metadata": {},
                }],
                "relationships": [],
            }
            with self.assertRaises(InvalidNodeError):
                DomainGraph.from_dict(data)


class DomainGraphThreadSafetyTests(unittest.TestCase):
    def test_concurrent_node_and_relationship_mutations_are_consistent(self):
        graph = DomainGraph(graph_id="concurrent", max_nodes=1_000, max_relationships=1_000)
        worker_count = 8
        nodes_per_worker = 25

        def add_nodes(worker):
            for index in range(nodes_per_worker):
                node_id = f"n-{worker}-{index}"
                graph.add_node(node(node_id))

        with ThreadPoolExecutor(max_workers=worker_count) as pool:
            list(pool.map(add_nodes, range(worker_count)))

        def add_edges(worker):
            for index in range(nodes_per_worker):
                source = f"n-{worker}-{index}"
                target = f"n-{worker}-{(index + 1) % nodes_per_worker}"
                graph.add_relationship(edge(f"e-{worker}-{index}", source, target))

        with ThreadPoolExecutor(max_workers=worker_count) as pool:
            list(pool.map(add_edges, range(worker_count)))

        expected_count = worker_count * nodes_per_worker
        self.assertEqual(len(graph.get_nodes()), expected_count)
        self.assertEqual(len(graph.get_relationships()), expected_count)
        self.assertEqual(graph.revision, expected_count * 2)
        self.assertIsNone(graph.validate())
        for index in range(nodes_per_worker):
            node_id = f"n-3-{index}"
            self.assertEqual(len(graph.get_outgoing_relationships(node_id)), 1)
            self.assertEqual(len(graph.get_incoming_relationships(node_id)), 1)

    def test_concurrent_duplicate_relationship_does_not_partially_update(self):
        graph = DomainGraph(graph_id="racing-duplicate")
        graph.add_node(node("a"))
        graph.add_node(node("b"))
        barrier = threading.Barrier(8)
        successes = []
        failures = []
        result_lock = threading.Lock()

        def add_same_edge(index):
            barrier.wait(timeout=2)
            try:
                graph.add_relationship(edge(f"edge-{index}", "a", "b"))
                with result_lock:
                    successes.append(index)
            except DuplicateRelationshipError:
                with result_lock:
                    failures.append(index)

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(add_same_edge, range(8)))

        self.assertEqual(len(successes), 1)
        self.assertEqual(len(failures), 7)
        self.assertEqual(len(graph.get_relationships()), 1)
        self.assertEqual(graph.revision, 3)
        self.assertEqual(len(graph.get_outgoing_relationships("a")), 1)
        self.assertEqual(len(graph.get_incoming_relationships("b")), 1)
        self.assertIsNone(graph.validate())


if __name__ == "__main__":
    unittest.main()
