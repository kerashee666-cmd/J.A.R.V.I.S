import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from vision.camera_discovery import (
    CameraSource,
    classify_camera_name,
    discover_cameras,
    enumerate_winrt_cameras,
    _sources_from_winrt_groups,
)
from vision.camera_provider import (
    CameraFrameError,
    CaptureProfile,
    OpenCVCameraProvider,
    ReconnectBackoff,
    WinRTCameraProvider,
)


class _Capture:
    def __init__(self, opened=True, result=(True, object())):
        self.opened = opened
        self.result = result
        self.settings = []
        self.released = False

    def isOpened(self):
        return self.opened

    def set(self, key, value):
        self.settings.append((key, value))
        return True

    def read(self):
        return self.result

    def release(self):
        self.released = True


class CameraDiscoveryTests(unittest.TestCase):
    def test_name_classification_does_not_infer_ir_from_device_order(self):
        self.assertEqual(classify_camera_name("Integrated IR Webcam"), "ir")
        self.assertEqual(classify_camera_name("Integrated Webcam"), "rgb")
        self.assertEqual(classify_camera_name("Depth Sensor"), "depth")
        self.assertEqual(classify_camera_name("Unknown Device"), "unknown")

    def test_opencv_inventory_keeps_exact_indices_and_reports_winrt_not_attempted(self):
        with patch("vision.camera_discovery.sys.platform", "linux"):
            report = discover_cameras(opencv_lister=lambda: [
                {"index": 2, "name": "Integrated Webcam"},
                {"index": 3, "name": "Integrated IR Webcam"},
                {"index": 3, "name": "Duplicate"},
            ])
        self.assertEqual([source.index for source in report.sources], [2, 3])
        self.assertEqual(report.sources[1].modality, "ir")
        self.assertEqual(report.winrt_status, "not_attempted")
        self.assertEqual(len(report.notes), 1)

    def test_winrt_sources_are_deduplicated_and_keep_capture_metadata(self):
        device_rgb = SimpleNamespace(
            id="device-rgb", name="Integrated Webcam",
        )
        device_ir = SimpleNamespace(
            id="device-ir", name="Integrated IR Webcam",
        )

        def source(kind, device, source_id, width, height, subtype):
            return SimpleNamespace(
                source_kind=kind,
                device_information=device,
                id=source_id,
                video_profile_media_description=[
                    SimpleNamespace(width=width, height=height, subtype=subtype),
                ],
            )

        combined = SimpleNamespace(
            id="combined", display_name="YourCameraGroup",
            source_infos=[
                source(1, device_rgb, "rgb-combined", 1920, 1080, "NV12"),
                source(2, device_ir, "ir-combined", 640, 480, "L8"),
            ],
        )
        standalone_rgb = SimpleNamespace(
            id="rgb-only", display_name="Integrated Webcam",
            source_infos=[
                source(1, device_rgb, "rgb-standalone", 1920, 1080, "NV12"),
            ],
        )
        standalone_ir = SimpleNamespace(
            id="ir-only", display_name="Integrated IR Webcam",
            source_infos=[
                source(2, device_ir, "ir-standalone", 640, 480, "L8"),
            ],
        )

        sources = _sources_from_winrt_groups(
            (combined, standalone_rgb, standalone_ir)
        )
        by_modality = {item.modality: item for item in sources}
        self.assertEqual(set(by_modality), {"rgb", "ir"})
        self.assertEqual(by_modality["rgb"].group_id, "rgb-only")
        self.assertEqual(by_modality["ir"].group_id, "ir-only")
        self.assertEqual(by_modality["rgb"].resolutions, ((1920, 1080),))
        self.assertEqual(by_modality["ir"].resolutions, ((640, 480),))
        self.assertEqual(by_modality["ir"].pixel_formats, ("L8",))
        self.assertEqual(by_modality["ir"].frame_source_id, "ir-standalone")

    def test_optional_winrt_failures_are_reported_without_losing_opencv_inventory(self):
        report = discover_cameras(
            opencv_lister=lambda: [{"index": 0, "name": "Camera"}],
            winrt_enumerator=lambda: (_ for _ in ()).throw(RuntimeError("unavailable")),
        )
        self.assertEqual(len(report.sources), 1)
        self.assertEqual(report.winrt_status, "failed")
        self.assertIn("unavailable", report.notes[0])


class CameraProviderTests(unittest.TestCase):
    def test_opens_only_requested_source_and_sets_low_resolution_profile(self):
        cap = _Capture()
        opened_indices = []
        source = CameraSource("opencv:4", "Webcam", "rgb", "opencv", 4)
        with patch("cv2.CAP_PROP_FRAME_WIDTH", 3), \
                patch("cv2.CAP_PROP_FRAME_HEIGHT", 4), \
                patch("cv2.CAP_PROP_FPS", 5):
            stream = OpenCVCameraProvider(opener=lambda index: (
                opened_indices.append(index) or cap
            )).open(source)
        self.assertEqual(opened_indices, [4])
        self.assertEqual(cap.settings, [(3, 640), (4, 480), (5, 15)])
        ok, frame = stream.read()
        self.assertTrue(ok)
        self.assertIsNotNone(frame)
        self.assertEqual(stream.frames_read, 1)
        stream.release()
        stream.release()
        self.assertTrue(cap.released)

    def test_failed_open_releases_device_and_does_not_switch_indices(self):
        cap = _Capture(opened=False)
        source = CameraSource("opencv:1", "RGB", "rgb", "opencv", 1)
        with patch("cv2.CAP_PROP_FRAME_WIDTH", 3), \
                patch("cv2.CAP_PROP_FRAME_HEIGHT", 4), \
                patch("cv2.CAP_PROP_FPS", 5):
            with self.assertRaises(CameraFrameError):
                OpenCVCameraProvider(opener=lambda index: cap).open(source)
        self.assertTrue(cap.released)

    def test_failed_read_is_reported_for_caller_recovery(self):
        cap = _Capture(result=(False, None))
        source = CameraSource("opencv:0", "RGB", "rgb", "opencv", 0)
        with patch("cv2.CAP_PROP_FRAME_WIDTH", 3), \
                patch("cv2.CAP_PROP_FRAME_HEIGHT", 4), \
                patch("cv2.CAP_PROP_FPS", 5):
            stream = OpenCVCameraProvider(opener=lambda _index: cap).open(source)
        self.assertEqual(stream.read(), (False, None))
        stream.release()

    def test_reconnect_backoff_is_exponential_and_bounded(self):
        backoff = ReconnectBackoff()
        self.assertEqual([backoff.delay(n) for n in range(7)], [1, 2, 4, 8, 16, 30, 30])
        with self.assertRaises(ValueError):
            backoff.delay(True)

    def test_capture_profile_rejects_invalid_values(self):
        with self.assertRaises(ValueError):
            CaptureProfile(width=0)
        with self.assertRaises(ValueError):
            CaptureProfile(stall_timeout_seconds=0)

    @unittest.skipUnless(sys.platform == "win32", "Windows hardware only")
    def test_winrt_enumerator_runs_and_returns_supported_sensor_profiles(self):
        sources = enumerate_winrt_cameras()
        self.assertTrue(all(source.backend == "winrt" for source in sources))

    def test_winrt_provider_reads_and_releases_on_mta_thread(self):
        import numpy as np

        class _FakeRuntime:
            def __init__(self):
                self.closed = False
                self.mta = False

            def init_mta(self):
                self.mta = True

            def uninit_mta(self):
                self.mta = False

            def open_reader(self, _source, _profile):
                return {"width": 640, "height": 480, "subtype": "L8"}

            def read_frame(self, _handle, _wait):
                return np.full((480, 640), 42, dtype=np.uint8)

            def close_reader(self, _handle):
                self.closed = True

        runtime = _FakeRuntime()
        source = CameraSource(
            "winrt:dev:ir", "Integrated IR Webcam", "ir", "winrt",
            group_id="grp", frame_source_id="src",
        )
        stream = WinRTCameraProvider(runtime_factory=lambda: runtime).open(source)
        ok, frame = stream.read()
        self.assertTrue(ok)
        self.assertEqual(frame.shape, (480, 640))
        self.assertEqual(stream.pixel_format, "L8")
        stream.release()
        self.assertTrue(runtime.closed)

    def test_winrt_watchdog_raises_on_stalled_read(self):
        import threading

        gate = threading.Event()

        class _StalledRuntime:
            def init_mta(self):
                pass

            def uninit_mta(self):
                pass

            def open_reader(self, _source, _profile):
                return {"width": 640, "height": 480, "subtype": "L8"}

            def read_frame(self, _handle, _wait):
                gate.wait(2.0)
                return None

            def close_reader(self, _handle):
                gate.set()

        source = CameraSource(
            "winrt:dev:ir", "Integrated IR Webcam", "ir", "winrt",
            group_id="grp", frame_source_id="src",
        )
        stream = WinRTCameraProvider(
            profile=CaptureProfile(stall_timeout_seconds=0.15),
            runtime_factory=lambda: _StalledRuntime(),
            close_timeout_seconds=0.1,
        ).open(source)
        try:
            with self.assertRaises(CameraFrameError):
                stream.read()
        finally:
            gate.set()
            stream.release()


if __name__ == "__main__":
    unittest.main()
