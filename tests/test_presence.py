import base64
import json
import math
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from core.presence import (
    PresenceError,
    PresenceService,
    PresenceTracker,
    ProtectedTemplateStore,
    _validate_templates,
    classify_cameras,
    greeting_is_novel,
)
from memory import config_manager
from presence.session_store import PresenceStore, SqliteTemplateStore


_OWNER_FEATURE = [1.0] + [0.0] * 127


class _FakeProtector:
    @staticmethod
    def protect(data):
        return b"protected:" + base64.b64encode(data)

    @staticmethod
    def unprotect(data):
        if not data.startswith(b"protected:"):
            raise ValueError("invalid test blob")
        return base64.b64decode(data[len(b"protected:"):])


class _Frame:
    shape = (480, 640, 3)
    size = 480 * 640 * 3


class _FakeCamera:
    def __init__(self):
        self.released = False

    def isOpened(self):
        return True

    def set(self, _key, _value):
        return True

    def read(self):
        return True, _Frame()

    def get(self, key):
        return {3: 640, 4: 480, 5: 15}.get(key, 0)

    def release(self):
        self.released = True


class _FakeStore:
    def __init__(self):
        self.templates = {}

    def enrolled(self):
        return bool(self.templates)

    def load(self):
        return {key: list(value) for key, value in self.templates.items()}

    def save(self, templates):
        self.templates = {key: list(value) for key, value in templates.items()}

    def delete(self):
        self.templates.clear()


class _FakeModels:
    def embedding(self, _frame):
        return list(_OWNER_FEATURE)


class PresenceTests(unittest.TestCase):
    def test_preferences_and_greeting_cooldown_use_config_manager(self):
        with tempfile.TemporaryDirectory() as directory:
            config_dir = Path(directory)
            config_file = config_dir / "api_keys.json"
            with patch.object(config_manager, "CONFIG_DIR", config_dir), \
                    patch.object(config_manager, "CONFIG_FILE", config_file):
                self.assertEqual(config_manager.get_presence_settings(), {
                    "monitor_enabled": False,
                    "greetings_enabled": True,
                    "greeting_cooldown_seconds": 1200,
                    "min_absence_for_greeting_seconds": 300,
                    "absence_grace_seconds": 60,
                    "quiet_hours": {
                        "enabled": False, "start": "22:00", "end": "08:00",
                    },
                })
                config_manager.save_presence_settings(
                    monitor_enabled=True, greetings_enabled=False
                )
                self.assertEqual(config_manager.get_presence_settings(), {
                    "monitor_enabled": True,
                    "greetings_enabled": False,
                    "greeting_cooldown_seconds": 1200,
                    "min_absence_for_greeting_seconds": 300,
                    "absence_grace_seconds": 60,
                    "quiet_hours": {
                        "enabled": False, "start": "22:00", "end": "08:00",
                    },
                })
                config_manager.save_presence_greeting_state(1234.5, "A fresh greeting.")
                self.assertEqual(
                    config_manager.get_presence_greeting_state(),
                    {"timestamp": 1234.5, "text": "A fresh greeting."},
                )
                self.assertEqual(
                    json.loads(config_file.read_text(encoding="utf-8"))["presence_settings"],
                    {"monitor_enabled": True, "greetings_enabled": False},
                )

    def test_presence_settings_validate_cooldown_and_quiet_hours(self):
        with tempfile.TemporaryDirectory() as directory:
            config_dir = Path(directory)
            with patch.object(config_manager, "CONFIG_DIR", config_dir), \
                    patch.object(config_manager, "CONFIG_FILE", config_dir / "api_keys.json"):
                config_manager.save_presence_settings(
                    greeting_cooldown_seconds=900,
                    min_absence_for_greeting_seconds=600,
                    quiet_hours_enabled=True,
                    quiet_hours_start="23:15",
                    quiet_hours_end="07:45",
                )
                settings = config_manager.get_presence_settings()
                self.assertEqual(settings["greeting_cooldown_seconds"], 900)
                self.assertEqual(settings["min_absence_for_greeting_seconds"], 600)
                self.assertEqual(settings["quiet_hours"], {
                    "enabled": True, "start": "23:15", "end": "07:45",
                })
                with self.assertRaises(ValueError):
                    config_manager.save_presence_settings(quiet_hours_start="25:00")
                with self.assertRaises(ValueError):
                    config_manager.save_presence_settings(greeting_cooldown_seconds=True)

    def test_camera_names_distinguish_rgb_and_ir_without_using_ir_as_rgb(self):
        rgb, infrared = classify_cameras([
            {"index": 0, "name": "Integrated Webcam"},
            {"index": 1, "name": "Integrated IR Webcam"},
        ])
        self.assertEqual((rgb.index, rgb.modality), (0, "rgb"))
        self.assertEqual((infrared.index, infrared.modality), (1, "ir"))
        self.assertEqual(classify_cameras([{"index": 0, "name": "IR Camera"}])[0], None)

    def test_template_validation_rejects_bad_shapes_and_non_finite_values(self):
        with self.assertRaises(PresenceError):
            _validate_templates({"rgb": [[0.0] * 127]})
        invalid = [0.0] * 128
        invalid[4] = math.nan
        with self.assertRaises(PresenceError):
            _validate_templates({"rgb": [invalid]})

    def test_protected_store_round_trips_ciphertext_and_deletes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "owner.dpapi"
            store = ProtectedTemplateStore(path, _FakeProtector)
            store.save({"rgb": [_OWNER_FEATURE]})
            saved = path.read_bytes()
            self.assertTrue(saved.startswith(b"protected:"))
            self.assertNotIn(b'"rgb"', saved)
            self.assertEqual(store.load(), {"rgb": [_OWNER_FEATURE]})
            store.delete()
            self.assertFalse(path.exists())

    def test_tracker_requires_repeated_matches_and_applies_absence_hysteresis(self):
        tracker = PresenceTracker(required_hits=3, window=5, absent_seconds=5)
        self.assertFalse(tracker.observe(0.9, now=0))
        self.assertFalse(tracker.observe(0.2, now=1))
        self.assertFalse(tracker.observe(0.9, now=2))
        self.assertTrue(tracker.observe(0.9, now=3))
        self.assertTrue(tracker.observe(0.1, now=4))
        self.assertFalse(tracker.observe(0.1, now=9))

    def test_greeting_novelty_rejects_repeated_text_across_scripts(self):
        self.assertFalse(greeting_is_novel("Good morning, Keshav.", "Good morning Keshav"))
        self.assertTrue(greeting_is_novel("You are back at the console.", "Good morning Keshav"))
        self.assertFalse(greeting_is_novel("欢迎回来", "欢迎回来"))

    def test_explicit_enrollment_captures_only_templates_and_releases_cameras(self):
        cameras = [
            {"index": 0, "name": "Integrated Webcam"},
            {"index": 1, "name": "Integrated IR Webcam"},
        ]
        opened = []

        def open_camera(_index):
            camera = _FakeCamera()
            opened.append(camera)
            return camera

        store = _FakeStore()
        service = PresenceService(
            store=store, camera_lister=lambda: cameras,
            camera_opener=open_camera, model_factory=_FakeModels,
        )
        service.enroll_owner(sample_count=3, timeout=5)
        self.assertEqual(len(store.templates["rgb"]), 3)
        self.assertEqual(len(store.templates["ir"]), 3)
        self.assertTrue(all(camera.released for camera in opened))

    def test_diagnostic_reports_dual_capture_and_releases_devices(self):
        cameras = [
            {"index": 0, "name": "Integrated Webcam"},
            {"index": 1, "name": "Integrated IR Webcam"},
        ]
        opened = []

        def open_camera(_index):
            camera = _FakeCamera()
            opened.append(camera)
            return camera

        service = PresenceService(
            store=_FakeStore(), camera_lister=lambda: cameras,
            camera_opener=open_camera, model_factory=_FakeModels,
        )
        result = service.diagnose()
        self.assertIn("both cameras returned frames", result["simultaneous_capture"])
        self.assertEqual(result["rgb"]["frame_shape"], (480, 640, 3))
        self.assertTrue(all(camera.released for camera in opened))
        self.assertEqual(result["locked_session"], "not tested by this desktop diagnostic")

    def test_monitor_requires_multiple_matches_and_releases_camera_on_stop(self):
        events = []
        event_ready = threading.Event()
        store = _FakeStore()
        store.templates = {"rgb": [_OWNER_FEATURE]}
        cameras = [{"index": 0, "name": "Integrated Webcam"}]
        opened = []

        def on_event(event):
            events.append(event)
            if event.get("present") is True:
                event_ready.set()

        def open_camera(_index):
            camera = _FakeCamera()
            opened.append(camera)
            return camera

        service = PresenceService(
            on_event=on_event, store=store, camera_lister=lambda: cameras,
            camera_opener=open_camera, model_factory=_FakeModels,
        )
        service.set_enabled(True)
        self.assertTrue(event_ready.wait(3))
        self.assertTrue(service.owner_present)
        service.close()
        self.assertTrue(any(event.get("state") == "owner_present" for event in events))
        self.assertTrue(all(camera.released for camera in opened))

    def test_monitor_persists_and_closes_owner_presence_session(self):
        with tempfile.TemporaryDirectory() as directory:
            database = PresenceStore(
                Path(directory) / "presence.sqlite3",
                protector=_FakeProtector(),
            )
            store = SqliteTemplateStore(database)
            store.save({"rgb": [_OWNER_FEATURE]})
            session_started = threading.Event()

            def on_event(event):
                if event.get("session_id"):
                    session_started.set()

            service = PresenceService(
                on_event=on_event,
                store=store,
                camera_lister=lambda: [
                    {"index": 0, "name": "Integrated Webcam"},
                ],
                camera_opener=lambda _index: _FakeCamera(),
                model_factory=_FakeModels,
            )
            try:
                service.set_enabled(True)
                self.assertTrue(session_started.wait(3))
                active_session = database.latest_session()
                self.assertIsNotNone(active_session)
                self.assertIsNone(active_session["ended_at"])

                service.set_enabled(False)
                closed_session = database.latest_session()
                self.assertIsNotNone(closed_session["ended_at"])
            finally:
                service.close()

    def test_suspend_releases_camera_until_desktop_resumes(self):
        events = []
        store = _FakeStore()
        store.templates = {"rgb": [_OWNER_FEATURE]}
        cameras = [{"index": 0, "name": "Integrated Webcam"}]
        opened = []

        def open_camera(_index):
            camera = _FakeCamera()
            opened.append(camera)
            return camera

        service = PresenceService(
            on_event=events.append, store=store, camera_lister=lambda: cameras,
            camera_opener=open_camera, model_factory=_FakeModels,
        )
        service.set_enabled(True)
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and not service.status_snapshot().get("camera_active"):
            time.sleep(0.02)
        service.pause("system_sleep")
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and not any(
            item.get("state") == "suspended" and item.get("camera_active") is False
            for item in events
        ):
            time.sleep(0.02)
        self.assertFalse(service.owner_present)
        self.assertTrue(any(camera.released for camera in opened))
        service.resume("system_sleep")
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and len(opened) < 2:
            time.sleep(0.02)
        service.close()
        self.assertGreaterEqual(len(opened), 2)
        self.assertTrue(all(camera.released for camera in opened))

    def test_core_presence_import_does_not_load_qt(self):
        import subprocess
        import sys

        check = (
            "import sys; import core.presence; "
            "assert not any(name.startswith('PyQt6') for name in sys.modules)"
        )
        completed = subprocess.run(
            [sys.executable, "-c", check],
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_ir_mode_preference_persists_and_validates(self):
        with tempfile.TemporaryDirectory() as directory:
            config_dir = Path(directory)
            config_file = config_dir / "api_keys.json"
            with patch.object(config_manager, "CONFIG_DIR", config_dir), \
                    patch.object(config_manager, "CONFIG_FILE", config_file):
                self.assertEqual(config_manager.get_presence_ir_mode(), "on_demand")
                config_manager.save_presence_settings(ir_mode="low_light_only")
                self.assertEqual(config_manager.get_presence_ir_mode(), "low_light_only")
                with self.assertRaises(ValueError):
                    config_manager.save_presence_settings(ir_mode="always_on")

    def test_idle_monitoring_keeps_ir_closed_and_bursts_release_immediately(self):
        cameras = [
            {"index": 0, "name": "Integrated Webcam"},
            {"index": 1, "name": "Integrated IR Webcam"},
        ]
        opened_by_index = {0: [], 1: []}

        class _NoFaceModels:
            def analyze(self, _frame, modality="rgb"):
                return (), 90.0 if modality == "rgb" else 40.0, 20.0, 0

        def open_camera(index):
            cam = _FakeCamera()
            opened_by_index[index].append(cam)
            return cam

        store = _FakeStore()
        store.templates = {"rgb": [_OWNER_FEATURE], "ir": [_OWNER_FEATURE]}
        service = PresenceService(
            store=store,
            camera_lister=lambda: cameras,
            camera_opener=open_camera,
            model_factory=_NoFaceModels,
            ir_mode_getter=lambda: "on_demand",
        )
        service.set_enabled(True)
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not opened_by_index[0]:
            time.sleep(0.02)
        time.sleep(0.2)
        self.assertEqual(len(opened_by_index[1]), 0)
        service.close()
        self.assertTrue(all(cam.released for cam in opened_by_index[0]))

    def test_ir_burst_runs_in_low_light_and_releases_ir_immediately(self):
        cameras = [
            {"index": 0, "name": "Integrated Webcam"},
            {"index": 1, "name": "Integrated IR Webcam"},
        ]
        opened_by_index = {0: [], 1: []}
        ir_confirmed = threading.Event()

        class _DarkRgbIrFaceModels:
            def analyze(self, _frame, modality="rgb"):
                if modality == "rgb":
                    return (), 10.0, 5.0, 0
                from vision.identity import FaceObservation
                obs = (FaceObservation(
                    embedding=tuple(_OWNER_FEATURE),
                    confidence=0.95,
                    box=(10, 10, 80, 80),
                    blur_variance=50.0,
                    luma=45.0,
                    modality="ir",
                ),)
                return obs, 45.0, 15.0, 1

        def open_camera(index):
            cam = _FakeCamera()
            opened_by_index[index].append(cam)
            return cam

        def on_event(event):
            if event.get("similarity") is not None:
                ir_confirmed.set()

        store = _FakeStore()
        store.templates = {"rgb": [_OWNER_FEATURE], "ir": [_OWNER_FEATURE]}
        service = PresenceService(
            on_event=on_event,
            store=store,
            camera_lister=lambda: cameras,
            camera_opener=open_camera,
            model_factory=_DarkRgbIrFaceModels,
            ir_mode_getter=lambda: "low_light_only",
        )
        service.set_enabled(True)
        self.assertTrue(ir_confirmed.wait(3.0))
        time.sleep(0.1)
        service.close()
        self.assertGreaterEqual(len(opened_by_index[1]), 1)
        self.assertTrue(all(cam.released for cam in opened_by_index[1]))

    def test_resume_applies_driver_settle_delay_before_reopening_camera(self):
        opened_at = []
        store = _FakeStore()
        store.templates = {"rgb": [_OWNER_FEATURE]}

        def open_camera(_index):
            opened_at.append(time.monotonic())
            return _FakeCamera()

        service = PresenceService(
            store=store,
            camera_lister=lambda: [{"index": 0, "name": "Integrated Webcam"}],
            camera_opener=open_camera,
            model_factory=_FakeModels,
            resume_settle_seconds=0.35,
        )
        service.set_enabled(True)
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not opened_at:
            time.sleep(0.02)
        service.pause("windows_locked")
        time.sleep(0.1)
        resumed_at = time.monotonic()
        service.resume("windows_locked")
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and len(opened_at) < 2:
            time.sleep(0.02)
        service.close()
        self.assertGreaterEqual(len(opened_at), 2)
        self.assertGreaterEqual(opened_at[1] - resumed_at, 0.30)

    def test_presence_panel_updates_capabilities_templates_ir_mode_and_greeting(self):
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication
        from gui.presence_panel import PresencePanel

        app = QApplication.instance() or QApplication([])
        panel = PresencePanel(settings={"monitor_enabled": False, "ir_mode": "low_light_only"})
        self.assertEqual(panel._ir_mode.currentData(), "low_light_only")
        panel.set_status({
            "camera_active": True,
            "state": "owner_present",
            "enrolled": True,
            "similarity": 0.812,
            "template_counts": {"rgb": 6, "ir": 6},
            "capabilities": {
                "rgb_available": True,
                "ir_available": True,
                "rgb_name": "Integrated Webcam",
                "ir_name": "Integrated IR Webcam",
                "rgb_backend": "opencv",
                "ir_backend": "winrt",
                "winrt_status": "available",
            },
            "greeting_status": "Delivered via Gemini",
            "last_greeting_text": "Good evening, Keshav.",
            "last_greeting_at": 1700000000.0,
            "last_greeting_reason": "arrival_after_absence",
        })
        self.assertIn("Integrated IR Webcam", panel._cap_label.text())
        self.assertIn("0.812", panel._recog_label.text())
        self.assertIn("Good evening, Keshav.", panel._greeting_label.text())
        self.assertEqual(panel._enroll.text(), "RE-ENROLL OWNER")
        self.assertTrue(panel._remove.isEnabled())
        panel.close()
        app.processEvents()

    def test_presence_fields_count_the_absence_and_the_greeting_countdown(self):
        from core.presence import presence_fields
        from presence.state_machine import PresenceObservation, PresenceStateMachine

        machine = PresenceStateMachine(
            absence_grace_seconds=60.0,
            min_absence_for_greeting_seconds=1800.0,
        )
        machine.enable(True, 1000.0)
        machine.observe(PresenceObservation(
            now=1000.0, owner_match=True, face_detected=True,
        ))
        fields = presence_fields(machine, 1005.0)
        self.assertEqual(fields["absence_seconds"], 5.0)
        self.assertIsNone(fields["greeting_eta_seconds"])

        # The owner walks away and the grace window expires.
        machine.observe(PresenceObservation(now=1001.0))
        machine.tick(1062.0)
        fields = presence_fields(machine, 1062.0)
        self.assertEqual(fields["absence_seconds"], 62.0)
        self.assertAlmostEqual(fields["greeting_eta_seconds"], 1800.0, places=1)

        # Ten minutes later the countdown has fallen by exactly ten minutes.
        later = presence_fields(machine, 1662.0)
        self.assertAlmostEqual(
            later["greeting_eta_seconds"], 1200.0, places=1,
        )

    def test_presence_hud_readout_shows_state_absence_and_countdown(self):
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from gui.hud import _human_duration, presence_readout

        self.assertIsNone(presence_readout({}))
        self.assertIsNone(presence_readout({"state": "off"}))
        self.assertEqual(_human_duration(0.0), "NOW")
        self.assertEqual(_human_duration(42.0), "42s")
        self.assertEqual(_human_duration(900.0), "15m")
        self.assertEqual(_human_duration(3725.0), "1h 02m")

        present = presence_readout({
            "state": "owner_present", "present": True,
            "absence_seconds": 0.0, "greeting_eta_seconds": None,
        })
        self.assertEqual(present[0], "PRESENT")
        self.assertIn(("LAST SEEN", "NOW"), present[1])

        away = presence_readout({
            "state": "owner_absent", "present": False,
            "absence_seconds": 3725.0, "greeting_eta_seconds": 900.0,
        })
        self.assertEqual(away[0], "AWAY")
        self.assertIn(("AWAY FOR", "1h 02m"), away[1])
        self.assertIn(("GREETS IN", "15m"), away[1])

        paused = presence_readout({
            "state": "paused_os_locked", "present": False,
        })
        self.assertEqual(paused[0], "PAUSED")

    def test_presence_status_reaches_the_hud_readout(self):
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from gui.window import MainWindow

        class _HudStub:
            def __init__(self):
                self.presence = None

            def set_presence(self, payload):
                self.presence = dict(payload)

        class _WindowStub:
            def __init__(self):
                self._presence_status = {}
                self._presence_panel = None
                self.hud = _HudStub()

        stub = _WindowStub()
        MainWindow._apply_presence_status(stub, {
            "state": "owner_absent",
            "present": False,
            "absence_seconds": 3725.0,
            "greeting_eta_seconds": 900.0,
        })
        self.assertIsNotNone(stub.hud.presence)
        self.assertEqual(stub.hud.presence["state"], "owner_absent")
        self.assertEqual(stub.hud.presence["absence_seconds"], 3725.0)
        self.assertEqual(stub.hud.presence["greeting_eta_seconds"], 900.0)

    def test_face_lock_locks_after_the_away_window_and_unlocks_on_sight(self):
        from plugins.face_lock import _Watcher

        watcher = _Watcher(away_seconds=45.0)
        away = {"camera_active": True, "present": False}
        here = {"camera_active": True, "present": True}

        self.assertIsNone(watcher.update(here, 1000.0))
        self.assertIsNone(watcher.update(away, 1001.0))
        self.assertIsNone(watcher.update(away, 1040.0))
        self.assertIsNone(watcher.update(away, 1045.0))
        self.assertEqual(watcher.update(away, 1046.0), "lock")
        self.assertTrue(watcher.locked)
        self.assertIsNone(watcher.update(away, 1100.0))
        self.assertEqual(watcher.update(here, 1101.0), "unlock")
        self.assertFalse(watcher.locked)

    def test_face_lock_decides_nothing_while_the_camera_is_not_running(self):
        from plugins.face_lock import _Watcher

        watcher = _Watcher(away_seconds=10.0)
        # Windows locked, so the camera was released and nothing is known.
        self.assertIsNone(watcher.update(
            {"camera_active": False, "present": False}, 1000.0,
        ))
        self.assertIsNone(watcher.update({}, 1005.0))
        self.assertIsNone(watcher.update(None, 1006.0))
        self.assertFalse(watcher.locked)
        self.assertIsNone(watcher.absent_since)

    def test_a_perfect_match_cannot_leave_the_similarity_range(self):
        from core.presence import _similarity
        from vision.identity import cosine_similarity

        cases = [
            [1.0] + [0.0] * 127,
            [0.1] * 128,
            [0.3] * 64 + [0.7] * 64,
        ]
        for feature in cases:
            for value in (_similarity(feature, feature),
                          cosine_similarity(feature, feature)):
                self.assertLessEqual(value, 1.0)
                self.assertGreaterEqual(value, -1.0)

    def test_a_camera_needing_holder_does_not_pause_the_presence_camera(self):
        import threading

        from core import inputlock
        from core.presence import PresenceService

        class _Service:
            _lock = threading.RLock()
            _pause_reasons = set()

            def _desktop_paused(self) -> bool:
                return PresenceService._desktop_paused(self)

        service = _Service()
        inputlock.hold("plain_holder")
        try:
            # A lock normally means the computer is unattended, so the camera
            # is let go.
            self.assertTrue(service._desktop_paused())
            inputlock.hold("face_lock_holder", keeps_camera=True)
            # Face Lock holds the assistant so it can watch for the owner to
            # come back. Switching the camera off here would be a deadlock:
            # it would never see them return, and never let go.
            self.assertFalse(service._desktop_paused())
        finally:
            inputlock.release("plain_holder")
            inputlock.release("face_lock_holder")
        self.assertFalse(service._desktop_paused())

    def test_face_lock_plugin_answers_without_a_running_service(self):
        from plugins import face_lock

        reply = face_lock.run({"action": "status"})
        self.assertIsInstance(reply, str)
        self.assertTrue(reply)
        self.assertIn("not running", reply.lower())

    def test_presence_service_is_reachable_by_plugins(self):
        from core.presence import active_service, set_active_service

        self.assertIsNone(active_service())
        marker = object()
        set_active_service(marker)
        try:
            self.assertIs(active_service(), marker)
        finally:
            set_active_service(None)
        self.assertIsNone(active_service())


if __name__ == "__main__":
    unittest.main()
