import unittest

from gui.spatial.scene_models import (
    AnimationSpec,
    ElementPosition,
    ElementSize,
    ElementState,
    ElementType,
    Scene,
    VisualElement,
)


def element(element_id="panel-1", **changes):
    values = {
        "id": element_id,
        "type": ElementType.PANEL,
        "title": "Status",
        "position": ElementPosition(10, 20),
    }
    values.update(changes)
    return VisualElement(**values)


class SceneModelTests(unittest.TestCase):
    def test_element_has_validated_layout_and_state(self):
        item = element(minimized=True, pinned=True, z_order=3)

        self.assertEqual(item.state, ElementState.MINIMIZED)
        self.assertEqual(item.dimensions, ElementSize())
        self.assertTrue(item.pinned)
        self.assertEqual(item.z_order, 3)

    def test_rejects_missing_ids_and_invalid_dimensions(self):
        with self.assertRaises(ValueError):
            element("")
        with self.assertRaises(ValueError):
            ElementSize(0, 20)
        with self.assertRaises(ValueError):
            ElementPosition(float("nan"), 0)

    def test_rejects_malformed_payload_and_animation(self):
        with self.assertRaises(ValueError):
            element(content=object())
        with self.assertRaises(ValueError):
            element(content={1: "not a JSON object key"})
        with self.assertRaises(ValueError):
            AnimationSpec(duration_ms=-1)

    def test_scene_checks_element_keys_and_copies_mapping(self):
        item = element()
        values = {item.id: item}
        scene = Scene("main", "Main", values)
        values.clear()

        self.assertIn(item.id, scene.elements)
        with self.assertRaises(ValueError):
            Scene("main", "Main", {"different-id": item})


if __name__ == "__main__":
    unittest.main()
