import threading
import time
import unittest
from unittest.mock import patch

from PyQt6.QtCore import QCoreApplication, QObject, Qt, pyqtSlot

from gui.spatial.scene_manager import SceneManager
from gui.spatial.scene_models import ElementPosition, ElementSize, ElementType, VisualElement


class _Receiver(QObject):
    def __init__(self):
        super().__init__()
        self.calls = []
        self.thread_ids = []

    @pyqtSlot(object)
    def receive(self, value):
        self.calls.append(value)
        self.thread_ids.append(threading.get_ident())


class SceneManagerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QCoreApplication.instance() or QCoreApplication([])

    def setUp(self):
        self.manager = SceneManager(persist_layout=False, load_layout=False)
        self.first = self.manager.create_scene("Main", "main")

    def tearDown(self):
        self.manager.deleteLater()
        self.app.processEvents()

    @staticmethod
    def make_element(element_id="widget-1"):
        return VisualElement(
            id=element_id,
            type=ElementType.TEXT,
            title="Readout",
            position=ElementPosition(1, 2),
        )

    def test_create_activate_update_and_destroy_scenes(self):
        other = self.manager.create_scene("Diagnostics", "diagnostics")
        activated = []
        self.manager.scene_activated.connect(activated.append)

        self.manager.activate_scene(other.id)
        renamed = self.manager.update_scene(other.id, name="Systems")

        self.assertEqual(self.manager.active_scene_id, "diagnostics")
        self.assertEqual(renamed.name, "Systems")
        self.assertEqual(activated[-1].id, other.id)
        self.manager.destroy_scene(other.id)
        self.assertEqual(self.manager.active_scene_id, "main")

    def test_element_lifecycle_and_dedicated_change_signals(self):
        created, updated, moved, resized, minimized, dismissed = ([] for _ in range(6))
        self.manager.element_created.connect(created.append)
        self.manager.element_updated.connect(updated.append)
        self.manager.element_moved.connect(moved.append)
        self.manager.element_resized.connect(resized.append)
        self.manager.element_minimized.connect(minimized.append)
        self.manager.element_dismissed.connect(dismissed.append)

        self.manager.spawn_element(self.make_element())
        changed = self.manager.update_element(
            "widget-1",
            position=ElementPosition(20, 30),
            dimensions=ElementSize(400, 200),
            minimized=True,
        )

        self.assertEqual(created[0].id, "widget-1")
        self.assertEqual(updated[0].id, "widget-1")
        self.assertEqual(moved[0].position, changed.position)
        self.assertEqual(resized[0].dimensions, changed.dimensions)
        self.assertTrue(minimized[0].minimized)
        self.assertEqual(self.manager.find_element("widget-1"), changed)
        self.assertEqual(self.manager.list_elements()[0], changed)
        self.assertEqual(self.manager.remove_element("widget-1"), changed)
        self.assertEqual(dismissed[0].id, "widget-1")
        self.assertIsNone(self.manager.find_element("widget-1"))

    def test_duplicate_ids_are_rejected_across_scenes(self):
        self.manager.spawn_element(self.make_element())
        self.manager.create_scene("Other", "other")

        with self.assertRaises(ValueError):
            self.manager.spawn_element(self.make_element(), scene_id="other")
        with self.assertRaises(ValueError):
            self.manager.create_scene("Duplicate", "main")

    def test_concurrent_duplicate_spawns_are_atomic(self):
        start = threading.Barrier(2)
        succeeded = []
        failures = []

        def spawn():
            start.wait()
            try:
                succeeded.append(self.manager.spawn_element(self.make_element("racing-id")))
            except ValueError as exc:
                failures.append(exc)

        workers = [threading.Thread(target=spawn) for _ in range(2)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=2)

        self.assertTrue(all(not worker.is_alive() for worker in workers))
        self.assertEqual(len(succeeded), 1)
        self.assertEqual(len(failures), 1)
        self.assertEqual([item.id for item in self.manager.list_elements()], ["racing-id"])

    def test_invalid_updates_do_not_mutate_stored_element(self):
        self.manager.spawn_element(self.make_element())

        with self.assertRaises(ValueError):
            self.manager.update_element("widget-1", dimensions=ElementSize(-1, 2))
        with self.assertRaises(ValueError):
            self.manager.update_element("widget-1", unknown=True)

        self.assertEqual(self.manager.find_element("widget-1").position, ElementPosition(1, 2))

    def test_worker_mutation_delivers_signal_to_qt_thread(self):
        receiver = _Receiver()
        self.manager.element_created.connect(
            receiver.receive, Qt.ConnectionType.QueuedConnection
        )
        main_thread = threading.get_ident()
        worker = threading.Thread(
            target=lambda: self.manager.spawn_element(self.make_element("from-worker"))
        )
        worker.start()
        worker.join(timeout=2)
        self.assertFalse(worker.is_alive())
        self.assertEqual(receiver.calls, [])

        deadline = time.monotonic() + 1
        while not receiver.calls and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.005)

        self.assertEqual(receiver.calls[0].id, "from-worker")
        self.assertEqual(receiver.thread_ids, [main_thread])

    def test_layout_persistence_is_debounced_and_excludes_content(self):
        saved = []
        with patch("memory.config_manager.get_spatial_layout", return_value={}), \
                patch("memory.config_manager.save_spatial_layout", side_effect=saved.append):
            manager = SceneManager(
                persist_layout=True, persist_positions=False, debounce_ms=60, load_layout=False
            )
            manager.create_scene("Persistent", "persistent")
            manager.spawn_element(self.make_element())
            manager.update_element(
                "widget-1", content={"private": "not persisted"}, position=ElementPosition(9, 8)
            )
            deadline = time.monotonic() + 2
            while not saved and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(0.01)
            manager.deleteLater()
            self.app.processEvents()

        self.assertEqual(len(saved), 1)
        persisted = saved[0]
        self.assertNotIn("position", persisted["scenes"][0]["elements"][0])
        self.assertNotIn("content", persisted["scenes"][0]["elements"][0])

    def test_saved_layout_restores_active_scene_and_elements(self):
        layout = {
            "version": 1,
            "active_scene_id": "restored",
            "scenes": [{
                "id": "restored",
                "name": "Restored",
                "elements": [{
                    "id": "saved-element",
                    "type": "panel",
                    "title": "Saved",
                    "position": {"x": 11, "y": 12},
                    "dimensions": {"width": 500, "height": 250},
                    "visible": False,
                    "z_order": 4,
                    "pinned": True,
                    "minimized": False,
                    "animation": {"name": "fade", "duration_ms": 200},
                }],
            }],
        }
        with patch("memory.config_manager.get_spatial_layout", return_value=layout):
            restored = SceneManager(persist_layout=True, load_layout=True)

        element = restored.find_element("saved-element")
        self.assertEqual(restored.active_scene_id, "restored")
        self.assertEqual(element.position, ElementPosition(11, 12))
        self.assertEqual(element.dimensions, ElementSize(500, 250))
        self.assertFalse(element.visible)
        self.assertTrue(element.pinned)
        self.assertIsNone(element.content)
        restored.deleteLater()

    def test_malformed_saved_layout_recovers_to_empty_state(self):
        with patch("memory.config_manager.get_spatial_layout",
                   return_value={"version": 1, "scenes": [{"id": "", "name": "Broken"}]}):
            restored = SceneManager(persist_layout=True, load_layout=True)

        self.assertIsNone(restored.active_scene_id)
        self.assertEqual(restored.list_scenes(), [])
        restored.deleteLater()


if __name__ == "__main__":
    unittest.main()
