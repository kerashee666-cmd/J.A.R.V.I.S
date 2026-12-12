"""Injectable OpenCV and WinRT stream providers for local presence workloads."""
from __future__ import annotations

import queue
import sys
import threading
import time
from dataclasses import dataclass
from typing import Callable, Protocol

from vision.camera_discovery import CameraSource


class CameraStream(Protocol):
    def read(self) -> tuple[bool, object | None]: ...
    def release(self) -> None: ...


class CameraFrameError(RuntimeError):
    """A stream raised while acquiring a frame."""


@dataclass(frozen=True, slots=True)
class CaptureProfile:
    width: int = 640
    height: int = 480
    fps: int = 15
    stall_timeout_seconds: float = 3.0

    def __post_init__(self) -> None:
        if any(type(value) is not int or value < 1 for value in (self.width, self.height, self.fps)):
            raise ValueError("capture dimensions and FPS must be positive integers")
        if (
            isinstance(self.stall_timeout_seconds, bool)
            or not isinstance(self.stall_timeout_seconds, (int, float))
            or self.stall_timeout_seconds <= 0
        ):
            raise ValueError("stall timeout must be positive")


class ReconnectBackoff:
    """Bounded exponential retry delays, starting at one second."""

    def __init__(self, initial_seconds: float = 1.0, maximum_seconds: float = 30.0):
        if initial_seconds <= 0 or maximum_seconds < initial_seconds:
            raise ValueError("invalid reconnect delay bounds")
        self.initial_seconds = float(initial_seconds)
        self.maximum_seconds = float(maximum_seconds)

    def delay(self, attempt: int) -> float:
        if type(attempt) is not int or attempt < 0:
            raise ValueError("attempt must be a non-negative integer")
        return min(self.maximum_seconds, self.initial_seconds * (2 ** attempt))


class OpenCVCameraStream:
    def __init__(self, capture, profile: CaptureProfile):
        self._capture = capture
        self._profile = profile
        self._released = False
        self._last_frame_at: float | None = None
        self._frames_read = 0
        self.last_latency_ms: float | None = None

    @property
    def frames_read(self) -> int:
        return self._frames_read

    @property
    def last_frame_at(self) -> float | None:
        return self._last_frame_at

    def read(self) -> tuple[bool, object | None]:
        if self._released:
            raise CameraFrameError("camera stream has already been released")
        started = time.monotonic()
        try:
            ok, frame = self._capture.read()
        except Exception as exc:
            raise CameraFrameError(
                f"camera frame read failed: {type(exc).__name__}: {exc}"
            ) from exc
        elapsed = time.monotonic() - started
        self.last_latency_ms = elapsed * 1000.0
        if elapsed > self._profile.stall_timeout_seconds:
            raise CameraFrameError(
                f"camera frame read stalled for {elapsed:.2f} seconds"
            )
        if not ok or frame is None:
            return False, None
        self._last_frame_at = time.monotonic()
        self._frames_read += 1
        return True, frame

    def get(self, property_id: int) -> float:
        if self._released:
            return 0.0
        try:
            return float(self._capture.get(property_id) or 0.0)
        except Exception as exc:
            raise CameraFrameError(
                f"camera metadata read failed: {type(exc).__name__}: {exc}"
            ) from exc

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        self._capture.release()


class OpenCVCameraProvider:
    """Opens the exact discovered OpenCV index; never falls back to another."""

    def __init__(
        self,
        profile: CaptureProfile | None = None,
        opener: Callable[[int], object] | None = None,
    ):
        self.profile = profile or CaptureProfile()
        if opener is None:
            from core.cameras import open_index
            opener = open_index
        self._opener = opener

    def open(self, source: CameraSource) -> OpenCVCameraStream:
        if source.backend != "opencv" or source.index is None:
            raise ValueError("OpenCV provider requires a discovered OpenCV index")
        import cv2

        capture = self._opener(source.index)
        if capture is None:
            raise CameraFrameError(f"could not open camera {source.name}")
        try:
            if not capture.isOpened():
                raise CameraFrameError(f"camera {source.name} did not open")
            capture.set(cv2.CAP_PROP_FRAME_WIDTH, self.profile.width)
            capture.set(cv2.CAP_PROP_FRAME_HEIGHT, self.profile.height)
            capture.set(cv2.CAP_PROP_FPS, self.profile.fps)
            return OpenCVCameraStream(capture, self.profile)
        except Exception:
            capture.release()
            raise


def _software_bitmap_to_array(sb, imaging_mod):
    """Convert a WinRT SoftwareBitmap into a contiguous BGR or gray numpy array."""
    import numpy as np

    BitmapAlphaMode = imaging_mod.BitmapAlphaMode
    BitmapBufferAccessMode = imaging_mod.BitmapBufferAccessMode
    BitmapPixelFormat = imaging_mod.BitmapPixelFormat
    SoftwareBitmap = imaging_mod.SoftwareBitmap

    converted = None
    active = sb
    try:
        fmt = sb.bitmap_pixel_format
        if fmt not in (
            BitmapPixelFormat.GRAY8,
            BitmapPixelFormat.GRAY16,
            BitmapPixelFormat.BGRA8,
        ):
            converted = SoftwareBitmap.convert(
                sb, BitmapPixelFormat.BGRA8, BitmapAlphaMode.IGNORE,
            )
            active = converted
            fmt = BitmapPixelFormat.BGRA8

        with active.lock_buffer(BitmapBufferAccessMode.READ) as buf:
            plane = buf.get_plane_description(0)
            mem_ref = buf.create_reference()
            mv = memoryview(mem_ref)
            try:
                height = int(plane.height)
                width = int(plane.width)
                stride = int(plane.stride)
                start = int(plane.start_index)
                raw = np.frombuffer(mv, dtype=np.uint8, offset=start)
                rows = raw[: height * stride].reshape(height, stride)
                if fmt == BitmapPixelFormat.GRAY8:
                    return rows[:, :width].copy()
                if fmt == BitmapPixelFormat.GRAY16:
                    u16 = rows[:, : width * 2].view(np.uint16).reshape(height, width)
                    result = u16.copy()
                    del u16
                    return result
                bgra = rows[:, : width * 4].reshape(height, width, 4)
                result = bgra[:, :, :3].copy()
                del bgra
                return result
            finally:
                try:
                    del raw, rows
                except UnboundLocalError:
                    pass
                mv.release()
                close_ref = getattr(mem_ref, "close", None)
                if callable(close_ref):
                    close_ref()
    finally:
        if converted is not None:
            converted.close()


def _select_winrt_format(frame_source, source: CameraSource, profile: CaptureProfile):
    """Pick a low-overhead matching format without altering native RGB/IR aspect ratios."""
    supported = list(getattr(frame_source, "supported_formats", ()) or ())
    if not supported:
        return None
    if source.modality == "ir":
        preferred_sizes = ((profile.width, profile.height), (640, 480))
        preferred_subtypes = ("L8", "GRAY8", "L16", "GRAY16", "NV12", "YUY2")
    else:
        preferred_sizes = ((640, 360), (profile.width, profile.height), (640, 480))
        preferred_subtypes = ("NV12", "YUY2", "BGRA8", "RGB24", "MJPG")

    def rank(fmt):
        vf = fmt.video_format
        w, h = int(vf.width), int(vf.height)
        subtype = str(getattr(fmt, "subtype", "") or "").upper()
        try:
            size_rank = preferred_sizes.index((w, h))
        except ValueError:
            size_rank = len(preferred_sizes) + abs(w - 640) + abs(h - 360)
        try:
            sub_rank = preferred_subtypes.index(subtype)
        except ValueError:
            sub_rank = len(preferred_subtypes)
        return (size_rank, sub_rank)

    return min(supported, key=rank)


class _DefaultWinRTRuntime:
    """Real WinRT MediaCapture / MediaFrameReader backend executed on an MTA thread."""

    def init_mta(self) -> None:
        from winrt.runtime import ApartmentType, init_apartment
        init_apartment(ApartmentType.MULTI_THREADED)

    def uninit_mta(self) -> None:
        from winrt.runtime import uninit_apartment
        uninit_apartment()

    def open_reader(self, source: CameraSource, profile: CaptureProfile) -> dict:
        from winrt.windows.graphics import imaging as imaging_mod
        from winrt.windows.media.capture import (
            MediaCapture,
            MediaCaptureInitializationSettings,
            MediaCaptureMemoryPreference,
            MediaCaptureSharingMode,
            StreamingCaptureMode,
        )
        from winrt.windows.media.capture.frames import MediaFrameSourceGroup

        group = MediaFrameSourceGroup.from_id_async(source.group_id).get()
        if group is None:
            raise CameraFrameError(f"WinRT camera group unavailable for {source.name}")
        capture = MediaCapture()
        settings = MediaCaptureInitializationSettings()
        settings.source_group = group
        settings.sharing_mode = MediaCaptureSharingMode.EXCLUSIVE_CONTROL
        settings.memory_preference = MediaCaptureMemoryPreference.CPU
        settings.streaming_capture_mode = StreamingCaptureMode.VIDEO
        try:
            capture.initialize_async(settings).get()
        except Exception:
            settings.sharing_mode = MediaCaptureSharingMode.SHARED_READ_ONLY
            capture.initialize_async(settings).get()

        frame_sources = capture.frame_sources
        if source.frame_source_id not in frame_sources:
            capture.close()
            raise CameraFrameError(f"WinRT frame source missing for {source.name}")
        frame_source = frame_sources[source.frame_source_id]
        chosen = _select_winrt_format(frame_source, source, profile)
        if chosen is not None and settings.sharing_mode == MediaCaptureSharingMode.EXCLUSIVE_CONTROL:
            try:
                frame_source.set_format_async(chosen).get()
            except Exception:
                pass
        fmt = frame_source.current_format
        width = int(fmt.video_format.width) if fmt else profile.width
        height = int(fmt.video_format.height) if fmt else profile.height
        subtype = str(getattr(fmt, "subtype", "") or "") if fmt else ""
        reader = capture.create_frame_reader_async(frame_source).get()
        status = reader.start_async().get()
        if int(status) != 0:
            reader.close()
            capture.close()
            raise CameraFrameError(f"WinRT frame reader failed to start ({status})")
        return {
            "capture": capture,
            "reader": reader,
            "imaging": imaging_mod,
            "width": width,
            "height": height,
            "subtype": subtype,
        }

    def read_frame(self, handle: dict, wait_seconds: float):
        reader = handle["reader"]
        imaging = handle["imaging"]
        deadline = time.monotonic() + max(0.05, wait_seconds)
        while True:
            ref = reader.try_acquire_latest_frame()
            if ref is not None:
                try:
                    vmf = ref.video_media_frame
                    if vmf is not None and vmf.software_bitmap is not None:
                        sb = vmf.software_bitmap
                        try:
                            return _software_bitmap_to_array(sb, imaging)
                        finally:
                            sb.close()
                finally:
                    ref.close()
            if time.monotonic() >= deadline:
                return None
            time.sleep(0.015)

    def close_reader(self, handle: dict) -> None:
        reader = handle.get("reader")
        capture = handle.get("capture")
        if reader is not None:
            try:
                reader.stop_async().get()
            except Exception:
                pass
            try:
                reader.close()
            except Exception:
                pass
        if capture is not None:
            try:
                capture.close()
            except Exception:
                pass


class WinRTCameraStream:
    """Watchdog-guarded WinRT frame stream isolated on a dedicated MTA thread."""

    def __init__(
        self,
        source: CameraSource,
        profile: CaptureProfile,
        *,
        runtime=None,
        open_timeout_seconds: float = 8.0,
        close_timeout_seconds: float = 2.0,
    ):
        self._source = source
        self._profile = profile
        self._runtime = runtime or _DefaultWinRTRuntime()
        self._close_timeout_seconds = float(close_timeout_seconds)
        self._commands: queue.Queue = queue.Queue()
        self._released = False
        self._stalled = False
        self._last_frame_at: float | None = None
        self._frames_read = 0
        self.last_latency_ms: float | None = None
        self.width = profile.width
        self.height = profile.height
        self.pixel_format = ""

        ready_event = threading.Event()
        ready_box: dict = {}
        self._worker = threading.Thread(
            target=self._run_worker,
            args=(ready_event, ready_box),
            name=f"jarvis-winrt-{source.modality}",
            daemon=True,
        )
        self._worker.start()
        if not ready_event.wait(float(open_timeout_seconds)):
            self._released = True
            self._stalled = True
            raise CameraFrameError(
                f"WinRT camera {source.name} open timed out after {open_timeout_seconds:.1f}s"
            )
        if "error" in ready_box:
            self._released = True
            exc = ready_box["error"]
            if isinstance(exc, CameraFrameError):
                raise exc
            raise CameraFrameError(
                f"WinRT camera {source.name} failed to open: {type(exc).__name__}: {exc}"
            ) from exc
        self.width = int(ready_box.get("width") or profile.width)
        self.height = int(ready_box.get("height") or profile.height)
        self.pixel_format = str(ready_box.get("subtype") or "")

    @property
    def frames_read(self) -> int:
        return self._frames_read

    @property
    def last_frame_at(self) -> float | None:
        return self._last_frame_at

    def _run_worker(self, ready_event: threading.Event, ready_box: dict) -> None:
        initialized = False
        handle = None
        try:
            self._runtime.init_mta()
            initialized = True
            handle = self._runtime.open_reader(self._source, self._profile)
            ready_box.update({
                "width": handle.get("width"),
                "height": handle.get("height"),
                "subtype": handle.get("subtype"),
            })
            ready_event.set()
            while True:
                item = self._commands.get()
                if item is None:
                    break
                op, arg, done_event, reply_box = item
                if op == "close":
                    done_event.set()
                    break
                if op == "read":
                    try:
                        reply_box["frame"] = self._runtime.read_frame(handle, float(arg))
                    except BaseException as exc:
                        reply_box["error"] = exc
                    finally:
                        done_event.set()
        except BaseException as exc:
            if not ready_event.is_set():
                ready_box["error"] = exc
                ready_event.set()
        finally:
            if handle is not None:
                try:
                    self._runtime.close_reader(handle)
                except Exception:
                    pass
            if initialized:
                try:
                    self._runtime.uninit_mta()
                except Exception:
                    pass

    def read(self) -> tuple[bool, object | None]:
        if self._released:
            raise CameraFrameError("camera stream has already been released")
        if self._stalled:
            raise CameraFrameError("WinRT camera stream previously stalled")
        started = time.monotonic()
        wait_window = min(
            self._profile.stall_timeout_seconds * 0.5,
            1.2 if self._frames_read == 0 else 0.35,
        )
        done = threading.Event()
        reply: dict = {}
        self._commands.put(("read", wait_window, done, reply))
        if not done.wait(self._profile.stall_timeout_seconds):
            self._stalled = True
            self.last_latency_ms = (time.monotonic() - started) * 1000.0
            raise CameraFrameError(
                f"WinRT camera frame read stalled past {self._profile.stall_timeout_seconds:.2f}s"
            )
        self.last_latency_ms = (time.monotonic() - started) * 1000.0
        if "error" in reply:
            exc = reply["error"]
            raise CameraFrameError(
                f"WinRT camera frame read failed: {type(exc).__name__}: {exc}"
            ) from exc
        frame = reply.get("frame")
        if frame is None:
            return False, None
        self._last_frame_at = time.monotonic()
        self._frames_read += 1
        return True, frame

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        if not self._stalled and self._worker.is_alive():
            done = threading.Event()
            try:
                self._commands.put_nowait(("close", None, done, {}))
                done.wait(timeout=min(0.5, self._close_timeout_seconds))
            except Exception:
                pass
        if self._worker.is_alive():
            self._worker.join(timeout=self._close_timeout_seconds)


class WinRTCameraProvider:
    """Opens a discovered WinRT RGB/IR camera source behind a non-blocking watchdog."""

    def __init__(
        self,
        profile: CaptureProfile | None = None,
        *,
        runtime_factory: Callable[[], object] | None = None,
        open_timeout_seconds: float = 8.0,
        close_timeout_seconds: float = 2.0,
    ):
        self.profile = profile or CaptureProfile()
        self._runtime_factory = runtime_factory or _DefaultWinRTRuntime
        self._open_timeout_seconds = float(open_timeout_seconds)
        self._close_timeout_seconds = float(close_timeout_seconds)

    def open(self, source: CameraSource) -> WinRTCameraStream:
        if source.backend != "winrt" or not source.group_id or not source.frame_source_id:
            raise ValueError("WinRT provider requires a discovered WinRT camera source")
        if sys.platform != "win32" and self._runtime_factory is _DefaultWinRTRuntime:
            raise CameraFrameError("WinRT camera capture is only supported on Windows")
        return WinRTCameraStream(
            source,
            self.profile,
            runtime=self._runtime_factory(),
            open_timeout_seconds=self._open_timeout_seconds,
            close_timeout_seconds=self._close_timeout_seconds,
        )


def open_camera_source(
    source: CameraSource,
    *,
    profile: CaptureProfile | None = None,
    opencv_opener: Callable[[int], object] | None = None,
    winrt_provider: WinRTCameraProvider | None = None,
) -> CameraStream:
    """Open either an OpenCV or WinRT discovered camera source cleanly."""
    if source.backend == "winrt":
        provider = winrt_provider or WinRTCameraProvider(profile=profile)
        return provider.open(source)
    return OpenCVCameraProvider(profile=profile, opener=opencv_opener).open(source)
