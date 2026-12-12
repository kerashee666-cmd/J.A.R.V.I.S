"""Camera inventory with an explicit OpenCV fallback.

WinRT enumeration is an optional adapter: callers may inject it when the
matching PyWinRT components are installed and verified on the host.
"""
from __future__ import annotations

import re
import sys
import threading
from dataclasses import dataclass
from typing import Callable, Iterable


@dataclass(frozen=True, slots=True)
class CameraSource:
    source_id: str
    name: str
    modality: str
    backend: str
    index: int | None = None
    resolutions: tuple[tuple[int, int], ...] = ()
    pixel_formats: tuple[str, ...] = ()
    device_id: str | None = None
    group_id: str | None = None
    frame_source_id: str | None = None

    def __post_init__(self) -> None:
        if not self.source_id.strip() or not self.name.strip():
            raise ValueError("camera source ID and name must not be empty")
        if self.modality not in {"rgb", "ir", "depth", "unknown"}:
            raise ValueError("unsupported camera modality")
        if self.backend not in {"opencv", "winrt"}:
            raise ValueError("unsupported camera backend")
        if self.index is not None and (
            type(self.index) is not int or self.index < 0
        ):
            raise ValueError("camera index must be a non-negative integer")
        if any(
            type(width) is not int or type(height) is not int
            or width < 1 or height < 1
            for width, height in self.resolutions
        ):
            raise ValueError("camera resolutions must be positive integer pairs")


@dataclass(frozen=True, slots=True)
class CameraDiscoveryReport:
    sources: tuple[CameraSource, ...]
    winrt_status: str
    notes: tuple[str, ...] = ()

    @property
    def rgb_sources(self) -> tuple[CameraSource, ...]:
        return tuple(source for source in self.sources if source.modality == "rgb")

    @property
    def ir_sources(self) -> tuple[CameraSource, ...]:
        return tuple(source for source in self.sources if source.modality == "ir")


def classify_camera_name(name: str) -> str:
    """Classify only explicit IR/depth names; do not infer IR from device order."""
    words = re.findall(r"[a-z0-9]+", str(name or "").casefold())
    if "depth" in words:
        return "depth"
    if "infrared" in words or "ir" in words:
        return "ir"
    if any(word in words for word in ("rgb", "color", "colour", "webcam", "camera")):
        return "rgb"
    return "unknown"


def _sources_from_winrt_groups(groups) -> tuple[CameraSource, ...]:
    candidates: dict[tuple[str, str], list[dict]] = {}
    for group in groups:
        infos = tuple(group.source_infos)
        for info in infos:
            if info.source_kind not in (1, 2):
                continue
            modality = "rgb" if info.source_kind == 1 else "ir"
            device_info = info.device_information
            device_id = str(device_info.id)
            group_name = str(group.display_name or "").strip()
            device_name = str(device_info.name or "").strip()
            name = (
                group_name
                if classify_camera_name(group_name) == modality
                else (f"Integrated IR Webcam" if modality == "ir" else "RGB camera")
            )
            descriptions = tuple(info.video_profile_media_description or ())
            resolutions = tuple(sorted({
                (int(item.width), int(item.height))
                for item in descriptions
                if int(item.width) > 0 and int(item.height) > 0
            }))
            pixel_formats = tuple(sorted({
                str(item.subtype) for item in descriptions if item.subtype
            }))
            candidates.setdefault((device_id.casefold(), modality), []).append({
                "device_id": device_id,
                "frame_source_id": str(info.id),
                "group_id": str(group.id),
                "group_size": len(infos),
                "name": name,
                "device_name": device_name,
                "resolutions": resolutions,
                "pixel_formats": pixel_formats,
            })

    sources = []
    for (device_key, modality), options in sorted(candidates.items()):
        selected = min(options, key=lambda item: (
            item["group_size"],
            item["name"] in ("RGB camera", "Integrated IR Webcam"),
            item["group_id"],
        ))
        source_id = f"winrt:{device_key}:{modality}"
        sources.append(CameraSource(
            source_id=source_id,
            name=selected["name"],
            modality=modality,
            backend="winrt",
            resolutions=selected["resolutions"],
            pixel_formats=selected["pixel_formats"],
            device_id=selected["device_id"],
            group_id=selected["group_id"],
            frame_source_id=selected["frame_source_id"],
        ))
    return tuple(sources)


def enumerate_winrt_cameras(timeout_seconds: float = 20.0) -> tuple[CameraSource, ...]:
    """Enumerate color and infrared frame sources on a dedicated WinRT MTA thread."""
    if sys.platform != "win32":
        raise RuntimeError("WinRT camera discovery is only supported on Windows")
    if (
        isinstance(timeout_seconds, bool)
        or not isinstance(timeout_seconds, (int, float))
        or timeout_seconds <= 0
    ):
        raise ValueError("WinRT discovery timeout must be positive")

    result: list[CameraSource] = []
    errors: list[BaseException] = []

    def enumerate_on_mta() -> None:
        from winrt.runtime import ApartmentType, init_apartment, uninit_apartment
        initialized = False
        try:
            init_apartment(ApartmentType.MULTI_THREADED)
            initialized = True
            from winrt.windows.media.capture.frames import MediaFrameSourceGroup
            groups = MediaFrameSourceGroup.find_all_async().get()
            result.extend(_sources_from_winrt_groups(groups))
        except BaseException as exc:
            errors.append(exc)
        finally:
            if initialized:
                uninit_apartment()

    worker = threading.Thread(
        target=enumerate_on_mta, name="jarvis-winrt-camera-discovery", daemon=True,
    )
    worker.start()
    worker.join(float(timeout_seconds))
    if worker.is_alive():
        raise TimeoutError("WinRT camera discovery timed out")
    if errors:
        raise RuntimeError(
            f"WinRT camera discovery failed: {type(errors[0]).__name__}: {errors[0]}"
        ) from errors[0]
    return tuple(result)


def discover_cameras(
    *,
    opencv_lister: Callable[[], list[dict]] | None = None,
    winrt_enumerator: Callable[[], Iterable[CameraSource]] | None = None,
) -> CameraDiscoveryReport:
    """Discover named devices without silently switching camera indices.

    A WinRT enumerator is injected rather than imported unconditionally: the
    PyWinRT package set and its Python 3.13 support must be verified before it is
    made an application dependency.
    """
    notes: list[str] = []
    sources: list[CameraSource] = []
    lister = opencv_lister
    if lister is None:
        from core.cameras import list_cameras
        lister = list_cameras

    try:
        devices = lister()
        seen_indices: set[int] = set()
        for item in devices:
            index = item.get("index")
            name = str(item.get("name") or "").strip()
            if type(index) is not int or index < 0 or not name:
                notes.append("Ignored a malformed OpenCV camera entry")
                continue
            if index in seen_indices:
                notes.append(f"Ignored duplicate OpenCV camera index {index}")
                continue
            seen_indices.add(index)
            sources.append(CameraSource(
                source_id=f"opencv:{index}",
                name=name,
                modality=classify_camera_name(name),
                backend="opencv",
                index=index,
            ))
    except Exception as exc:
        notes.append(f"OpenCV camera enumeration failed: {type(exc).__name__}: {exc}")

    winrt_status = "not_attempted"
    if winrt_enumerator is None and sys.platform == "win32":
        winrt_enumerator = enumerate_winrt_cameras
    if winrt_enumerator is not None:
        try:
            winrt_sources = tuple(winrt_enumerator())
            if any(source.backend != "winrt" for source in winrt_sources):
                raise ValueError("WinRT enumerator returned a non-WinRT source")
            sources.extend(winrt_sources)
            winrt_status = "available"
        except Exception as exc:
            winrt_status = "failed"
            notes.append(f"WinRT camera enumeration failed: {type(exc).__name__}: {exc}")

    return CameraDiscoveryReport(
        sources=tuple(sources),
        winrt_status=winrt_status,
        notes=tuple(notes),
    )
