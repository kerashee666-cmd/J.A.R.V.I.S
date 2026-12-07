"""Thread-safe scene state and queued Qt notifications for spatial HUD work.

The manager owns data only. It never creates or manipulates widgets; consumers
render its immutable-by-convention snapshots on their Qt thread.
"""
from __future__ import annotations

import copy
import threading
import uuid
from dataclasses import replace
from typing import Any

from PyQt6.QtCore import QObject, QTimer, Qt, pyqtSignal, pyqtSlot

from gui.spatial.scene_models import (
    Scene,
    VisualElement,
)


class SceneManager(QObject):
    """Owns multiple named scenes and one active scene.

    Public mutations are lock-protected and may be called from worker threads.
    Signals carry detached model snapshots; Qt automatically queues delivery to
    receivers living on another thread. Layout persistence is debounced on the
    manager's Qt thread and written by a serialized background worker.
    """

    element_created = pyqtSignal(object)
    element_updated = pyqtSignal(object)
    element_moved = pyqtSignal(object)
    element_resized = pyqtSignal(object)
    element_minimized = pyqtSignal(object)
    element_dismissed = pyqtSignal(object)
    scene_activated = pyqtSignal(object)
    _persist_requested = pyqtSignal()

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        persist_layout: bool = True,
        persist_positions: bool = True,
        debounce_ms: int = 300,
        load_layout: bool = True,
    ) -> None:
        super().__init__(parent)
        if isinstance(debounce_ms, bool) or not isinstance(debounce_ms, int) or debounce_ms < 0:
            raise ValueError("debounce_ms must be a non-negative integer")
        for key, value in (("persist_layout", persist_layout),
                           ("persist_positions", persist_positions),
                           ("load_layout", load_layout)):
            if not isinstance(value, bool):
                raise ValueError(f"{key} must be a boolean")
        self._lock = threading.RLock()
        self._scenes: dict[str, Scene] = {}
        self._active_scene_id: str | None = None
        self._persist_layout = bool(persist_layout)
        self._persist_positions = bool(persist_positions)
        self._persist_thread_lock = threading.Lock()
        self._persist_pending: dict | None = None
        self._persist_worker_running = False
        self._persist_request_lock = threading.Lock()
        self._persist_request_pending = False

        self._persist_timer = QTimer(self)
        self._persist_timer.setSingleShot(True)
        self._persist_timer.setInterval(debounce_ms)
        self._persist_timer.timeout.connect(self._persist_latest)
        self._persist_requested.connect(
            self._schedule_persist, Qt.ConnectionType.QueuedConnection
        )
        if load_layout and self._persist_layout:
            self._load_persisted_layout()

    @property
    def active_scene_id(self) -> str | None:
        with self._lock:
            return self._active_scene_id

    @property
    def active_scene(self) -> Scene | None:
        with self._lock:
            scene = self._scenes.get(self._active_scene_id or "")
            return self._clone_scene(scene) if scene else None

    def create_scene(
        self,
        name: str = "Scene",
        scene_id: str | None = None,
        *,
        activate: bool = False,
    ) -> Scene:
        if not isinstance(activate, bool):
            raise ValueError("activate must be a boolean")
        scene = Scene(id=uuid.uuid4().hex if scene_id is None else scene_id, name=name)
        with self._lock:
            if scene.id in self._scenes:
                raise ValueError(f"scene ID already exists: {scene.id}")
            self._scenes[scene.id] = scene
            should_activate = activate or self._active_scene_id is None
            if should_activate:
                self._active_scene_id = scene.id
        if should_activate:
            self.scene_activated.emit(self._clone_scene(scene))
        self._request_persist()
        return self._clone_scene(scene)

    def activate_scene(self, scene_id: str) -> Scene:
        with self._lock:
            scene = self._scenes.get(scene_id)
            if scene is None:
                raise KeyError(f"scene not found: {scene_id}")
            self._active_scene_id = scene_id
            snapshot = self._clone_scene(scene)
        self.scene_activated.emit(snapshot)
        self._request_persist()
        return self._clone_scene(snapshot)

    def update_scene(self, scene_id: str, **changes: Any) -> Scene:
        unknown = set(changes) - {"name"}
        if unknown:
            raise ValueError(f"unsupported scene fields: {', '.join(sorted(unknown))}")
        with self._lock:
            scene = self._scenes.get(scene_id)
            if scene is None:
                raise KeyError(f"scene not found: {scene_id}")
            name = changes.get("name", scene.name)
            updated = Scene(id=scene.id, name=name, elements=scene.elements)
            self._scenes[scene_id] = updated
            snapshot = self._clone_scene(updated)
        self._request_persist()
        return snapshot

    def destroy_scene(self, scene_id: str) -> None:
        with self._lock:
            if scene_id not in self._scenes:
                raise KeyError(f"scene not found: {scene_id}")
            del self._scenes[scene_id]
            activated = None
            if self._active_scene_id == scene_id:
                self._active_scene_id = next(iter(self._scenes), None)
                if self._active_scene_id is not None:
                    activated = self._clone_scene(self._scenes[self._active_scene_id])
        if activated is not None:
            self.scene_activated.emit(activated)
        self._request_persist()

    def spawn_element(self, element: VisualElement, scene_id: str | None = None) -> VisualElement:
        if not isinstance(element, VisualElement):
            raise ValueError("element must be a VisualElement")
        snapshot = self._clone_element(element)
        with self._lock:
            target_id = scene_id if scene_id is not None else self._active_scene_id
            scene = self._scenes.get(target_id or "")
            if scene is None:
                raise RuntimeError("no active scene; create or activate a scene first")
            if self._find_scene_for_element(snapshot.id) is not None:
                raise ValueError(f"element ID already exists: {snapshot.id}")
            scene.elements[snapshot.id] = snapshot
            emitted = self._clone_element(snapshot)
        self.element_created.emit(emitted)
        self._request_persist()
        return self._clone_element(emitted)

    def update_element(
        self,
        element_id: str,
        scene_id: str | None = None,
        **changes: Any,
    ) -> VisualElement:
        allowed = {
            "type", "title", "position", "dimensions", "size", "visible",
            "z_order", "pinned", "minimized", "animation", "content",
        }
        unknown = set(changes) - allowed
        if unknown:
            raise ValueError(f"unsupported element fields: {', '.join(sorted(unknown))}")
        if "dimensions" in changes and "size" in changes:
            raise ValueError("specify dimensions or size, not both")
        if "size" in changes:
            changes["dimensions"] = changes.pop("size")
        with self._lock:
            target_id = scene_id if scene_id is not None else self._active_scene_id
            scene = self._scenes.get(target_id or "")
            if scene is None:
                raise RuntimeError("no active scene; create or activate a scene first")
            old = scene.elements.get(element_id)
            if old is None:
                raise KeyError(f"element not found: {element_id}")
            updated = replace(old, **changes)
            scene.elements[element_id] = updated
            snapshot = self._clone_element(updated)
            moved = old.position != updated.position
            resized = old.dimensions != updated.dimensions
            minimized = old.minimized != updated.minimized and updated.minimized
        self.element_updated.emit(snapshot)
        if moved:
            self.element_moved.emit(self._clone_element(snapshot))
        if resized:
            self.element_resized.emit(self._clone_element(snapshot))
        if minimized:
            self.element_minimized.emit(self._clone_element(snapshot))
        self._request_persist()
        return self._clone_element(snapshot)

    def remove_element(self, element_id: str, scene_id: str | None = None) -> VisualElement:
        with self._lock:
            scene = self._resolve_scene(scene_id)
            element = scene.elements.pop(element_id, None)
            if element is None:
                raise KeyError(f"element not found: {element_id}")
            dismissed = self._clone_element(element)
        self.element_dismissed.emit(dismissed)
        self._request_persist()
        return dismissed

    def find_element(self, element_id: str, scene_id: str | None = None) -> VisualElement | None:
        with self._lock:
            if scene_id is not None:
                scene = self._scenes.get(scene_id)
                element = scene.elements.get(element_id) if scene else None
                return self._clone_element(element) if element else None
            active = self._scenes.get(self._active_scene_id or "")
            if active and element_id in active.elements:
                return self._clone_element(active.elements[element_id])
            for scene in self._scenes.values():
                if element_id in scene.elements:
                    return self._clone_element(scene.elements[element_id])
            return None

    def list_elements(self, scene_id: str | None = None) -> list[VisualElement]:
        with self._lock:
            scene = self._resolve_scene(scene_id)
            elements = sorted(scene.elements.values(), key=lambda item: (item.z_order, item.id))
            return [self._clone_element(element) for element in elements]

    def list_scenes(self) -> list[Scene]:
        with self._lock:
            return [self._clone_scene(scene) for scene in self._scenes.values()]

    def _resolve_scene(self, scene_id: str | None) -> Scene:
        target_id = scene_id if scene_id is not None else self._active_scene_id
        scene = self._scenes.get(target_id or "")
        if scene is None:
            raise RuntimeError("no active scene; create or activate a scene first")
        return scene

    def _find_scene_for_element(self, element_id: str) -> Scene | None:
        return next((scene for scene in self._scenes.values()
                     if element_id in scene.elements), None)

    @staticmethod
    def _clone_element(element: VisualElement) -> VisualElement:
        return copy.deepcopy(element)

    @classmethod
    def _clone_scene(cls, scene: Scene | None) -> Scene:
        if scene is None:
            raise ValueError("cannot clone a missing scene")
        return Scene(
            id=scene.id,
            name=scene.name,
            elements={key: cls._clone_element(value)
                      for key, value in scene.elements.items()},
        )

    def _request_persist(self) -> None:
        if not self._persist_layout:
            return
        with self._persist_request_lock:
            if self._persist_request_pending:
                return
            self._persist_request_pending = True
        self._persist_requested.emit()

    @pyqtSlot()
    def _schedule_persist(self) -> None:
        if self._persist_layout:
            self._persist_timer.start()

    @pyqtSlot()
    def _persist_latest(self) -> None:
        if not self._persist_layout:
            return
        with self._persist_request_lock:
            self._persist_request_pending = False
        with self._lock:
            snapshot = self._serialize_layout()
        with self._persist_thread_lock:
            self._persist_pending = snapshot
            if self._persist_worker_running:
                return
            self._persist_worker_running = True
        threading.Thread(
            target=self._persist_worker,
            daemon=True,
            name="spatial-layout-save",
        ).start()

    def _persist_worker(self) -> None:
        try:
            from memory.config_manager import save_spatial_layout
        except Exception as exc:
            print(f"[Spatial] Layout preferences could not be saved: {exc}")
            with self._persist_thread_lock:
                self._persist_pending = None
                self._persist_worker_running = False
            return

        while True:
            with self._persist_thread_lock:
                snapshot = self._persist_pending
                self._persist_pending = None
                if snapshot is None:
                    self._persist_worker_running = False
                    return
            try:
                save_spatial_layout(snapshot)
            except Exception as exc:
                print(f"[Spatial] Layout preferences could not be saved: {exc}")

    def _serialize_layout(self) -> dict:
        scenes = []
        for scene in self._scenes.values():
            elements = []
            for element in scene.elements.values():
                row = {
                    "id": element.id,
                    "type": element.type.value,
                    "title": element.title,
                    "dimensions": {
                        "width": element.dimensions.width,
                        "height": element.dimensions.height,
                    },
                    "visible": element.visible,
                    "z_order": element.z_order,
                    "pinned": element.pinned,
                    "minimized": element.minimized,
                    "animation": {
                        "name": element.animation.name,
                        "duration_ms": element.animation.duration_ms,
                        "delay_ms": element.animation.delay_ms,
                        "easing": element.animation.easing,
                        "loop": element.animation.loop,
                    },
                }
                if self._persist_positions:
                    row["position"] = {
                        "x": element.position.x,
                        "y": element.position.y,
                    }
                elements.append(row)
            scenes.append({"id": scene.id, "name": scene.name, "elements": elements})
        return {
            "version": 1,
            "active_scene_id": self._active_scene_id,
            "scenes": scenes,
        }

    def _load_persisted_layout(self) -> None:
        try:
            from memory.config_manager import get_spatial_layout

            layout = get_spatial_layout()
            if not layout:
                return
            if not isinstance(layout, dict) or layout.get("version") != 1:
                raise ValueError("unsupported spatial layout format")
            rows = layout.get("scenes", [])
            if not isinstance(rows, list):
                raise ValueError("spatial layout scenes must be a list")
            loaded: dict[str, Scene] = {}
            seen_element_ids: set[str] = set()
            for row in rows:
                if not isinstance(row, dict):
                    raise ValueError("spatial scene entry must be an object")
                elements = {}
                for item in row.get("elements", []):
                    if not isinstance(item, dict):
                        raise ValueError("spatial element entry must be an object")
                    element = VisualElement(
                        id=item.get("id"),
                        type=item.get("type"),
                        title=item.get("title", ""),
                        position=item.get("position", {"x": 0.0, "y": 0.0}),
                        dimensions=item.get("dimensions", {}),
                        visible=item.get("visible", True),
                        z_order=item.get("z_order", 0),
                        pinned=item.get("pinned", False),
                        minimized=item.get("minimized", False),
                        animation=item.get("animation", {}),
                        content=None,
                    )
                    if element.id in seen_element_ids:
                        raise ValueError(f"duplicate persisted element ID: {element.id}")
                    seen_element_ids.add(element.id)
                    elements[element.id] = element
                scene = Scene(id=row.get("id"), name=row.get("name", "Scene"),
                              elements=elements)
                if scene.id in loaded:
                    raise ValueError(f"duplicate persisted scene ID: {scene.id}")
                loaded[scene.id] = scene
            active_id = layout.get("active_scene_id")
            with self._lock:
                self._scenes = loaded
                self._active_scene_id = (
                    active_id if active_id in loaded else next(iter(loaded), None)
                )
        except Exception as exc:
            print(f"[Spatial] Saved layout ignored: {exc}")
            with self._lock:
                self._scenes.clear()
                self._active_scene_id = None


__all__ = ["SceneManager"]
