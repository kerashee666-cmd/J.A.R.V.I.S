import copy
import math
import unittest
from concurrent.futures import ThreadPoolExecutor

from gui.spatial.domain_graph import DomainGraph
from gui.spatial.graph_models import DomainNode
from gui.spatial.presentation_manager import PresentationManager
from gui.spatial.presentation_models import (
    PresentationGeometry,
    PresentationInstance,
    PresentationReferenceError,
    PresentationTarget,
    PresentationTransform,
    PresentationValidationError,
    Viewport,
)


def target(target_id="central_stage", target_type="central_stage"):
    return PresentationTarget(
        target_id=target_id,
        target_type=target_type,
        name=target_id.replace("_", " ").title(),
    )


def viewport(viewport_id="main_viewport", target_id="central_stage",
             width=1920, height=1080):
    return Viewport(
        viewport_id=viewport_id,
        target_id=target_id,
        name=viewport_id,
        width=width,
        height=height,
    )


def presentation(presentation_id="presentation_a", domain_object_id="nand_gate",
                 target_id="central_stage", viewport_id="main_viewport",
                 **changes):
    values = {
        "presentation_id": presentation_id,
        "domain_object_id": domain_object_id,
        "target_id": target_id,
        "viewport_id": viewport_id,
        "geometry": PresentationGeometry(
            x=0.1, y=0.1, width=0.8, height=0.8,
            coordinate_space="NORMALIZED",
        ),
    }
    values.update(changes)
    return PresentationInstance(**values)


class PresentationModelTests(unittest.TestCase):
    def test_valid_models_and_defensive_metadata_copy(self):
        supplied = {"nested": {"items": [1, 2]}}
        record = presentation(metadata=supplied)
        supplied["nested"]["items"].append(3)
        self.assertEqual(record.metadata["nested"]["items"], [1, 2])
        record.metadata["nested"]["items"].append(4)
        self.assertEqual(record.metadata["nested"]["items"], [1, 2, 4])

        self.assertEqual(target().target_type, "central_stage")
        self.assertEqual(viewport().width, 1920)
        self.assertEqual(PresentationTransform().scale_x, 1)

    def test_duplicate_and_invalid_ids(self):
        for invalid in ("", " bad", "café", "-bad"):
            with self.subTest(invalid=invalid):
                with self.assertRaises(PresentationValidationError):
                    target(invalid)

    def test_invalid_coordinate_units_and_geometry(self):
        with self.assertRaises(PresentationValidationError):
            PresentationGeometry(0, 0, 1, 1, "PIXELS")
        with self.assertRaises(PresentationValidationError):
            PresentationGeometry(-0.1, 0, 0.5, 0.5, "NORMALIZED")
        with self.assertRaises(PresentationValidationError):
            PresentationGeometry(0.5, 0.5, 0.6, 0.5, "NORMALIZED")
        with self.assertRaises(PresentationValidationError):
            PresentationGeometry(0, 0, 0, 1, "LOGICAL")
        with self.assertRaises(PresentationValidationError):
            PresentationGeometry(0, 0, float("inf"), 1, "LOGICAL")

    def test_invalid_opacity_z_order_transform_and_booleans(self):
        with self.assertRaises(PresentationValidationError):
            presentation(opacity=-0.1)
        with self.assertRaises(PresentationValidationError):
            presentation(opacity=1.1)
        with self.assertRaises(PresentationValidationError):
            presentation(z_order=True)
        with self.assertRaises(PresentationValidationError):
            presentation(visible=1)
        with self.assertRaises(PresentationValidationError):
            PresentationTransform(scale_x=0)
        with self.assertRaises(PresentationValidationError):
            PresentationTransform(rotation=math.nan)

    def test_invalid_and_shared_metadata_rejected(self):
        invalid_payloads = (
            {"bad": math.nan},
            {"bad": math.inf},
            {"bad": {1: "key"}},
            {"bad": object()},
        )
        for payload in invalid_payloads:
            with self.subTest(payload=payload):
                with self.assertRaises(PresentationValidationError):
                    presentation(metadata=payload)
        shared = []
        with self.assertRaises(PresentationValidationError):
            presentation(metadata={"a": shared, "b": shared})


class PresentationManagerTests(unittest.TestCase):
    def setUp(self):
        self.manager = PresentationManager()
        self.manager.register_target(target())
        self.manager.register_viewport(viewport())

    def test_target_viewport_and_presentation_lifecycle(self):
        retrieved_target = self.manager.get_target("central_stage")
        self.assertEqual(retrieved_target.name, "Central Stage")
        retrieved_viewport = self.manager.get_viewport("main_viewport")
        self.assertEqual(retrieved_viewport.target_id, "central_stage")

        added = self.manager.add_presentation(presentation())
        self.assertEqual(added.presentation_id, "presentation_a")
        self.assertEqual(
            self.manager.get_presentation("presentation_a").domain_object_id,
            "nand_gate",
        )

    def test_multiple_presentations_for_one_domain_object(self):
        self.manager.register_target(target("floating_window", "floating_window"))
        self.manager.register_viewport(
            viewport("floating_viewport", "floating_window", 720, 480)
        )
        central = self.manager.add_presentation(presentation())
        floating = self.manager.add_presentation(
            presentation(
                "presentation_b", "nand_gate", "floating_window",
                "floating_viewport",
                geometry=PresentationGeometry(
                    x=0.2, y=0.1, width=0.6, height=0.7,
                    coordinate_space="NORMALIZED",
                ),
            )
        )
        rows = self.manager.get_presentations_for_domain("nand_gate")
        self.assertEqual({central.presentation_id, floating.presentation_id},
                         {row.presentation_id for row in rows})
        self.assertEqual({row.domain_object_id for row in rows}, {"nand_gate"})

    def test_retrieve_remove_and_noop_revision(self):
        self.manager.add_presentation(presentation())
        revision = self.manager.revision
        unchanged = self.manager.update_presentation(
            "presentation_a", {"visible": True}
        )
        self.assertEqual(unchanged.visible, True)
        self.assertEqual(self.manager.revision, revision)

        removed = self.manager.remove_presentation("presentation_a")
        self.assertEqual(removed.presentation_id, "presentation_a")
        self.assertEqual(self.manager.revision, revision + 1)
        self.assertIsNone(self.manager.validate())

    def test_remove_viewport_and_target_safeguards(self):
        self.manager.add_presentation(presentation())
        before = self.manager.revision
        with self.assertRaises(PresentationValidationError):
            self.manager.remove_viewport("main_viewport")
        with self.assertRaises(PresentationValidationError):
            self.manager.remove_target("central_stage")
        self.assertEqual(self.manager.revision, before)
        self.assertIsNone(self.manager.validate())

        removed_viewport = self.manager.remove_viewport(
            "main_viewport", cascade=True
        )
        self.assertEqual(removed_viewport.viewport_id, "main_viewport")
        self.assertEqual(self.manager.get_presentations(), ())

    def test_indexes_for_domain_target_and_viewport(self):
        self.manager.add_presentation(presentation())
        self.manager.add_presentation(
            presentation("presentation_b", "nand_gate")
        )
        self.assertEqual(
            len(self.manager.get_presentations_for_domain("nand_gate")), 2
        )
        self.assertEqual(
            len(self.manager.get_presentations_for_target("central_stage")), 2
        )
        self.assertEqual(
            len(self.manager.get_presentations_for_viewport("main_viewport")), 2
        )
        self.manager.remove_presentation("presentation_a")
        self.assertIsNone(self.manager.validate())

    def test_snapshot_and_serialization_round_trip(self):
        self.manager.add_presentation(presentation())
        snapshot = self.manager.snapshot()
        first = self.manager.to_dict()
        second = self.manager.to_dict()
        self.assertEqual(first, second)
        self.assertEqual(snapshot.revision, self.manager.revision)
        restored = PresentationManager.from_dict(first)
        self.assertEqual(restored.to_dict(), first)
        first["presentations"][0]["metadata"]["external"] = True
        self.assertEqual(restored.get_presentations()[0].metadata, {})
        self.assertIsNone(restored.validate())

    def test_serialization_rejects_invalid_duplicates_and_dangling_refs(self):
        data = self.manager.snapshot()
        invalid_schema = self.manager.to_dict()
        invalid_schema["schema_version"] = True
        with self.assertRaises(PresentationValidationError):
            PresentationManager.from_dict(invalid_schema)

        invalid_schema = self.manager.to_dict()
        invalid_schema["revision"] = True
        with self.assertRaises(PresentationValidationError):
            PresentationManager.from_dict(invalid_schema)

        self.manager.add_presentation(presentation())
        duplicate = self.manager.to_dict()
        duplicate["targets"].append(copy.deepcopy(duplicate["targets"][0]))
        with self.assertRaises(PresentationValidationError):
            PresentationManager.from_dict(duplicate)

        dangling = self.manager.to_dict()
        dangling["viewports"][0]["target_id"] = "missing"
        with self.assertRaises(KeyError):
            PresentationManager.from_dict(dangling)

    def test_failed_mutations_are_atomic(self):
        before = self.manager.snapshot()
        revision = self.manager.revision
        with self.assertRaises(KeyError):
            self.manager.add_presentation(
                presentation("bad", target_id="missing", viewport_id="missing")
            )
        with self.assertRaises(KeyError):
            self.manager.remove_presentation("missing")
        with self.assertRaises(KeyError):
            self.manager.update_presentation(
                "missing", {"viewport_id": "missing"}
            )
        self.assertEqual(self.manager.snapshot().revision, before.revision)
        self.assertEqual(self.manager.revision, revision)
        self.assertIsNone(self.manager.validate())

    def test_logical_geometry_stays_inside_viewport(self):
        logical = PresentationInstance(
            presentation_id="logical",
            domain_object_id="nand_gate",
            target_id="central_stage",
            viewport_id="main_viewport",
            geometry=PresentationGeometry(
                x=100, y=100, width=1820, height=980,
                coordinate_space="LOGICAL",
            ),
        )
        self.manager.add_presentation(logical)
        with self.assertRaises(PresentationValidationError):
            self.manager.add_presentation(
                presentation(
                    "too-large",
                    geometry=PresentationGeometry(
                        x=100, y=100, width=1900, height=1000,
                        coordinate_space="LOGICAL",
                    ),
                )
            )

    def test_validate_against_domain_and_stale_reference(self):
        graph = DomainGraph(graph_id="nand")
        graph.add_node(DomainNode(
            id="nand_gate", node_type="nand_gate", name="NAND Gate"
        ))
        self.manager.add_presentation(presentation())
        self.assertIsNone(
            self.manager.validate_against(graph.snapshot())
        )
        graph.remove_node("nand_gate")
        with self.assertRaises(PresentationReferenceError):
            self.manager.validate_against(graph.snapshot())
        self.assertEqual(len(self.manager.get_presentations()), 1)
        self.assertIsNone(self.manager.validate())

    def test_concurrent_duplicate_presentations_and_consistent_indexes(self):
        barrier = __import__("threading").Barrier(8)

        def add(index):
            barrier.wait(timeout=2)
            try:
                return self.manager.add_presentation(
                    presentation(f"presentation-{index}")
                )
            except PresentationValidationError:
                return None

        with ThreadPoolExecutor(max_workers=8) as pool:
            self.manager.register_target(target("second"))
            self.manager.register_viewport(viewport("second_viewport", "second"))
            rows = list(pool.map(add, range(8)))
        successes = [row for row in rows if row is not None]
        self.assertEqual(len(successes), 8)
        self.assertIsNone(self.manager.validate())


if __name__ == "__main__":
    unittest.main()
