import copy
import math
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor

from gui.spatial.domain_graph import DomainGraph
from gui.spatial.graph_models import DomainNode
from gui.spatial.runtime_state import (
    RuntimeObjectState,
    RuntimeReferenceError,
    RuntimeStateError,
    RuntimeStateManager,
    RuntimeStatus,
)


class RuntimeStateTests(unittest.TestCase):
    def setUp(self):
        self.manager = RuntimeStateManager()

    def test_valid_initial_state_and_scopes(self):
        state = self.manager.set_state(
            "scope_01", "nand_gate", RuntimeStatus.ACTIVE,
            {"input_a": 1, "nested": {"value": 1}},
        )
        self.assertEqual(state.status, RuntimeStatus.ACTIVE)
        self.manager.set_state(
            "scope_02", "nand_gate", RuntimeStatus.PAUSED,
            {"input_a": 0},
        )
        states = self.manager.get_states_for_domain("nand_gate")
        self.assertEqual({item.scope_id for item in states}, {"scope_01", "scope_02"})
        self.assertEqual(states[0].values != states[1].values, True)

    def test_state_replacement_and_top_level_update(self):
        self.manager.set_state(
            "scope", "nand_gate", "idle", {"a": 1, "nested": {"x": 1}}
        )
        state = self.manager.update_values(
            "scope", "nand_gate", {"b": 2, "nested": {"x": 9}}
        )
        self.assertEqual(
            state.values,
            {"a": 1, "b": 2, "nested": {"x": 9}},
        )
        state = self.manager.set_state(
            "scope", "nand_gate", "completed", {"result": 1}
        )
        self.assertEqual(state.values, {"result": 1})
        self.assertIsNone(state.values.get("a"))

    def test_status_change_and_noop_revisions(self):
        state = self.manager.set_state(
            "scope", "nand_gate", RuntimeStatus.IDLE, {"value": 1}
        )
        revision = self.manager.revision
        state_revision = state.revision
        unchanged = self.manager.set_status(
            "scope", "nand_gate", RuntimeStatus.IDLE
        )
        self.assertEqual(self.manager.revision, revision)
        self.assertEqual(unchanged.revision, state_revision)
        changed = self.manager.set_status(
            "scope", "nand_gate", RuntimeStatus.ACTIVE
        )
        self.assertEqual(self.manager.revision, revision + 1)
        self.assertEqual(changed.revision, state_revision + 1)

    def test_remove_missing_state_is_noop_and_remove_existing_increments_once(self):
        before = self.manager.revision
        self.assertIsNone(
            self.manager.remove_state("scope", "missing")
        )
        self.assertEqual(self.manager.revision, before)
        self.manager.set_state("scope", "nand_gate", "active", {})
        before = self.manager.revision
        removed = self.manager.remove_state("scope", "nand_gate")
        self.assertEqual(removed.domain_object_id, "nand_gate")
        self.assertEqual(self.manager.revision, before + 1)

    def test_defensive_copy_snapshot_and_values(self):
        supplied = {"nested": {"values": [1, 2]}}
        state = self.manager.set_state(
            "scope", "nand_gate", "active", supplied
        )
        supplied["nested"]["values"].append(3)
        self.assertEqual(state.values["nested"]["values"], [1, 2])
        returned = self.manager.get_state("scope", "nand_gate")
        returned.values["nested"]["values"].append(4)
        self.assertEqual(
            self.manager.get_state("scope", "nand_gate").values["nested"]["values"],
            [1, 2],
        )
        snapshot = self.manager.snapshot()
        snapshot.states[0].values["nested"]["values"].append(5)
        self.assertEqual(
            self.manager.get_state("scope", "nand_gate").values["nested"]["values"],
            [1, 2],
        )

    def test_invalid_status_scope_values_and_failed_mutation_atomicity(self):
        before = self.manager.revision
        with self.assertRaises(RuntimeStateError):
            self.manager.set_state(" scope", "nand_gate", "active", {})
        with self.assertRaises(RuntimeStateError):
            self.manager.set_state("scope", "nand_gate", "unknown", {})
        with self.assertRaises(RuntimeStateError):
            self.manager.set_state(
                "scope", "nand_gate", "active", {"bad": math.nan}
            )
        with self.assertRaises(RuntimeStateError):
            self.manager.set_state(
                "scope", "nand_gate", "active", {1: "bad"}
            )
        with self.assertRaises(RuntimeStateError):
            self.manager.set_state(
                "scope", "nand_gate", "active", {"bad": object()}
            )
        with self.assertRaises(KeyError):
            self.manager.update_values("scope", "missing", {"a": 1})
        self.assertEqual(self.manager.revision, before)
        self.assertIsNone(self.manager.validate())

    def test_snapshot_serialization_and_no_automatic_persistence(self):
        self.manager.set_state("scope", "nand_gate", "active", {"value": 1})
        snapshot = self.manager.snapshot()
        data = self.manager.to_dict()
        restored = RuntimeStateManager.from_dict(data)
        self.assertEqual(restored.to_dict(), data)
        self.assertEqual(restored.revision, snapshot.revision)
        data["states"][0]["values"]["value"] = 99
        self.assertEqual(
            restored.get_state("scope", "nand_gate").values["value"], 1
        )

    def test_snapshot_rejects_duplicate_states_and_invalid_schema(self):
        self.manager.set_state("scope", "nand_gate", "active", {})
        data = self.manager.to_dict()
        data["states"].append(copy.deepcopy(data["states"][0]))
        with self.assertRaises(RuntimeStateError):
            RuntimeStateManager.from_dict(data)
        invalid = self.manager.to_dict()
        invalid["schema_version"] = True
        with self.assertRaises(RuntimeStateError):
            RuntimeStateManager.from_dict(invalid)

    def test_validate_against_domain_and_stale_detection(self):
        graph = DomainGraph(graph_id="nand")
        graph.add_node(DomainNode(
            id="nand_gate", node_type="nand_gate", name="NAND Gate"
        ))
        self.manager.set_state("scope", "nand_gate", "active", {})
        self.assertIsNone(self.manager.validate_against(graph.snapshot()))
        graph.remove_node("nand_gate")
        with self.assertRaises(RuntimeReferenceError):
            self.manager.validate_against(graph.snapshot())
        self.assertIsNotNone(
            self.manager.get_state("scope", "nand_gate")
        )

    def test_concurrent_updates_are_consistent(self):
        self.manager.set_state("scope", "nand_gate", "idle", {"value": 0})
        barrier = threading.Barrier(8)

        def update(index):
            barrier.wait(timeout=2)
            return self.manager.update_values(
                "scope", "nand_gate", {f"key_{index}": index}
            )

        with ThreadPoolExecutor(max_workers=8) as pool:
            states = list(pool.map(update, range(8)))
        self.assertEqual(len(states), 8)
        self.assertEqual(self.manager.revision, 9)
        self.assertIsNone(self.manager.validate())
        state = self.manager.get_state("scope", "nand_gate")
        self.assertEqual(len(state.values), 9)


class CrossSystemPresentationRuntimeTests(unittest.TestCase):
    def test_one_domain_object_multiple_presentations_and_runtime_scope(self):
        from gui.spatial.presentation_manager import PresentationManager
        from gui.spatial.presentation_models import (
            PresentationGeometry,
            PresentationInstance,
            PresentationTarget,
            Viewport,
        )

        graph = DomainGraph(graph_id="nand")
        graph.add_node(DomainNode(
            id="nand_gate", node_type="nand_gate", name="NAND Gate"
        ))
        presentation_manager = PresentationManager()
        presentation_manager.register_target(PresentationTarget(
            target_id="central_stage", target_type="central_stage",
            name="Central Stage",
        ))
        presentation_manager.register_target(PresentationTarget(
            target_id="floating_window", target_type="floating_window",
            name="Floating Window",
        ))
        presentation_manager.register_viewport(Viewport(
            viewport_id="central_view", target_id="central_stage",
            name="Central", width=1920, height=1080,
        ))
        presentation_manager.register_viewport(Viewport(
            viewport_id="floating_view", target_id="floating_window",
            name="Floating", width=720, height=480,
        ))
        presentation_a = PresentationInstance(
            presentation_id="presentation_a",
            domain_object_id="nand_gate",
            target_id="central_stage",
            viewport_id="central_view",
            geometry=PresentationGeometry(
                x=0.1, y=0.1, width=0.8, height=0.8,
                coordinate_space="NORMALIZED",
            ),
        )
        presentation_b = PresentationInstance(
            presentation_id="presentation_b",
            domain_object_id="nand_gate",
            target_id="floating_window",
            viewport_id="floating_view",
            geometry=PresentationGeometry(
                x=100, y=50, width=620, height=380,
                coordinate_space="LOGICAL",
            ),
        )
        presentation_manager.add_presentation(presentation_a)
        presentation_manager.add_presentation(presentation_b)

        runtime = RuntimeStateManager()
        runtime_state = runtime.set_state(
            "experiment_01", "nand_gate", "active",
            {"input_a": 1, "output": 0},
        )
        rows = presentation_manager.get_presentations_for_domain("nand_gate")
        self.assertEqual(len(rows), 2)
        self.assertEqual(
            {row.presentation_id for row in rows},
            {"presentation_a", "presentation_b"},
        )
        self.assertEqual(
            {row.domain_object_id for row in rows},
            {"nand_gate"},
        )

        presentation_manager.update_presentation(
            "presentation_a", {"visible": False}
        )
        self.assertEqual(runtime_state.values["output"], 0)
        self.assertEqual(
            runtime.get_state("experiment_01", "nand_gate").values["output"],
            0,
        )
        runtime.set_status("experiment_01", "nand_gate", "paused")
        central_after = presentation_manager.get_presentation("presentation_a")
        floating_after = presentation_manager.get_presentation("presentation_b")
        self.assertFalse(central_after.visible)
        self.assertEqual(floating_after.geometry.width, 620)

        self.assertIsNone(
            presentation_manager.validate_against(graph.snapshot())
        )
        self.assertIsNone(runtime.validate_against(graph.snapshot()))
        graph.remove_node("nand_gate")
        domain_snapshot = graph.snapshot()
        with self.assertRaises(RuntimeReferenceError):
            runtime.validate_against(domain_snapshot)
        from gui.spatial.presentation_models import PresentationReferenceError
        with self.assertRaises(PresentationReferenceError):
            presentation_manager.validate_against(domain_snapshot)

        self.assertEqual(
            len(presentation_manager.get_presentations_for_domain("nand_gate")), 2
        )
        self.assertIsNotNone(
            runtime.get_state("experiment_01", "nand_gate")
        )


if __name__ == "__main__":
    unittest.main()
