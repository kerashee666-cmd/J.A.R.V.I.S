"""Hardware and Windows-session diagnostics for JARVIS Local Presence.

Never saves raw camera frames or footage; all frame statistics are computed
in memory and discarded immediately.

Usage:
    python tools/diagnose_presence.py
    python tools/diagnose_presence.py --test-idle-rgb
    python tools/diagnose_presence.py --test-lock-behavior
    python tools/diagnose_presence.py --test-retraction
    python tools/diagnose_presence.py --json
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

from vision.camera_discovery import CameraSource, discover_cameras
from vision.camera_provider import CaptureProfile, open_camera_source
from vision.identity import (
    LocalFaceEncoder,
    RetractionDetector,
    frame_luma_and_std,
)

_MODEL_DIR = ROOT / "models" / "face"
_DETECTOR_MODEL = _MODEL_DIR / "face_detection_yunet_2023mar.onnx"
_RECOGNIZER_MODEL = _MODEL_DIR / "face_recognition_sface_2021dec_int8.onnx"


def _measure_stream(stream, source: CameraSource, encoder: LocalFaceEncoder | None) -> dict:
    import cv2

    started = time.perf_counter()
    frames = []
    for _ in range(5):
        ok, frame = stream.read()
        if ok and frame is not None:
            frames.append(frame)
        time.sleep(0.05)
    elapsed = max(1e-6, time.perf_counter() - started)
    if not frames:
        return {
            "source_id": source.source_id,
            "name": source.name,
            "backend": source.backend,
            "modality": source.modality,
            "ok": False,
            "error": "no frames returned",
        }
    sample = frames[-1]
    luma, std = frame_luma_and_std(sample, cv2_module=cv2)
    width = getattr(stream, "width", None) or int(
        stream.get(cv2.CAP_PROP_FRAME_WIDTH) if hasattr(stream, "get") else sample.shape[1]
    )
    height = getattr(stream, "height", None) or int(
        stream.get(cv2.CAP_PROP_FRAME_HEIGHT) if hasattr(stream, "get") else sample.shape[0]
    )
    reported_fps = float(stream.get(cv2.CAP_PROP_FPS) or 0.0) if hasattr(stream, "get") else 0.0
    measured_fps = len(frames) / elapsed

    yunet_ready = False
    faces_found = 0
    yunet_latency_ms = None
    if encoder is not None:
        t0 = time.perf_counter()
        obs, _luma, _std, raw_count = encoder.analyze(sample, modality=source.modality)
        yunet_latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        yunet_ready = True
        faces_found = max(raw_count, len(obs))

    return {
        "source_id": source.source_id,
        "name": source.name,
        "backend": source.backend,
        "modality": source.modality,
        "ok": True,
        "width": int(width),
        "height": int(height),
        "reported_fps": round(reported_fps, 2),
        "measured_burst_fps": round(measured_fps, 2),
        "pixel_format": getattr(stream, "pixel_format", ""),
        "frame_shape": list(sample.shape),
        "dtype": str(sample.dtype),
        "mean_luma": round(luma, 2),
        "pixel_std": round(std, 2),
        "pixel_variance": round(std * std, 2),
        "yunet_ready": yunet_ready,
        "faces_detected": faces_found,
        "yunet_latency_ms": yunet_latency_ms,
    }


def _probe_single(source: CameraSource, encoder: LocalFaceEncoder | None) -> dict:
    stream = None
    try:
        stream = open_camera_source(source, profile=CaptureProfile())
        return _measure_stream(stream, source, encoder)
    except Exception as exc:
        return {
            "source_id": source.source_id,
            "name": source.name,
            "backend": source.backend,
            "modality": source.modality,
            "ok": False,
            "error": f"{type(exc).__name__}: {exc}",
        }
    finally:
        if stream is not None:
            try:
                stream.release()
            except Exception:
                pass


def _probe_concurrent(
    rgb_source: CameraSource | None,
    ir_source: CameraSource | None,
) -> dict:
    if rgb_source is None or ir_source is None:
        return {"supported": False, "reason": "both RGB and IR sources are required"}
    rgb_stream = None
    ir_stream = None
    try:
        rgb_stream = open_camera_source(rgb_source, profile=CaptureProfile())
        ir_stream = open_camera_source(ir_source, profile=CaptureProfile())
        rgb_ok, rgb_frame = rgb_stream.read()
        ir_ok, ir_frame = ir_stream.read()
        both_ok = bool(rgb_ok and rgb_frame is not None and ir_ok and ir_frame is not None)
        return {
            "supported": both_ok,
            "rgb_shape": list(rgb_frame.shape) if rgb_frame is not None else None,
            "ir_shape": list(ir_frame.shape) if ir_frame is not None else None,
        }
    except Exception as exc:
        return {"supported": False, "reason": f"{type(exc).__name__}: {exc}"}
    finally:
        for stream in (ir_stream, rgb_stream):
            if stream is not None:
                try:
                    stream.release()
                except Exception:
                    pass


def _is_desktop_locked() -> bool:
    if sys.platform != "win32":
        return False
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    hdesk = user32.OpenInputDesktop(0, False, 0x0001)
    if not hdesk:
        return True
    user32.CloseDesktop(hdesk)
    return False


def run_idle_rgb_check(rgb_source: CameraSource | None, seconds: float = 5.0) -> dict:
    if rgb_source is None:
        return {"ok": False, "reason": "no RGB source available"}
    print(
        f"\n[Idle RGB Check] Opening ONLY RGB ({rgb_source.name}, {rgb_source.backend}) "
        f"for {seconds:.0f}s — verify the 2 red IR emitters stay OFF..."
    )
    stream = None
    frames = 0
    try:
        stream = open_camera_source(rgb_source, profile=CaptureProfile())
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            ok, frame = stream.read()
            if ok and frame is not None:
                frames += 1
            time.sleep(0.5)
        return {"ok": frames > 0, "frames_read": frames}
    finally:
        if stream is not None:
            stream.release()


def run_lock_behavior_test(rgb_source: CameraSource | None) -> dict:
    if rgb_source is None:
        return {"ok": False, "reason": "no RGB source available"}
    print("\n[Lock Behavior Test]")
    print("1. Press Win+L within the next 15 seconds to lock Windows.")
    print("2. Stay locked for ~5 seconds, then unlock to return here.")
    stream = open_camera_source(rgb_source, profile=CaptureProfile())
    saw_lock = False
    frames_while_locked = 0
    errors_while_locked = []
    started = time.monotonic()
    try:
        while time.monotonic() - started < 25.0:
            locked = _is_desktop_locked()
            if locked:
                saw_lock = True
                try:
                    ok, frame = stream.read()
                    if ok and frame is not None:
                        frames_while_locked += 1
                    else:
                        errors_while_locked.append("empty_frame")
                except Exception as exc:
                    errors_while_locked.append(f"{type(exc).__name__}: {exc}")
            elif saw_lock:
                break
            time.sleep(0.5)
    finally:
        stream.release()

    result = {
        "lock_observed": saw_lock,
        "frames_accessible_while_locked": frames_while_locked,
        "errors_while_locked": errors_while_locked[:5],
        "camera_blocked_on_lock": saw_lock and frames_while_locked == 0,
    }
    print(f"[Lock Behavior Result] {json.dumps(result)}")
    return result


def run_retraction_test(rgb_source: CameraSource | None) -> dict:
    if rgb_source is None:
        return {"ok": False, "reason": "no RGB source available"}
    print("\n[Pop-Up Camera Retraction Test]")
    print("Push the pop-up camera DOWN now, wait 3 seconds, then pop it UP again (20s window)...")
    stream = open_camera_source(rgb_source, profile=CaptureProfile())
    detector = RetractionDetector()
    saw_retracted = False
    saw_disconnect = False
    saw_recovered = False
    min_luma = 255.0
    min_std = 255.0
    started = time.monotonic()
    try:
        while time.monotonic() - started < 20.0:
            try:
                ok, frame = stream.read()
            except Exception:
                ok, frame = False, None
            if not ok or frame is None:
                saw_disconnect = True
                print("  -> camera stream stopped returning frames (disconnect/retract)")
                break
            luma, std = frame_luma_and_std(frame)
            min_luma = min(min_luma, luma)
            min_std = min(min_std, std)
            retracted = detector.observe(frame)
            if retracted and not saw_retracted:
                saw_retracted = True
                print(f"  -> CAMERA_RETRACTED_OR_COVERED detected (luma={luma:.2f}, std={std:.2f})")
            elif saw_retracted and not retracted:
                saw_recovered = True
                print(f"  -> Camera recovered (luma={luma:.2f}, std={std:.2f})")
                break
            time.sleep(0.4)
    finally:
        stream.release()

    result = {
        "retracted_detected": saw_retracted,
        "disconnect_detected": saw_disconnect,
        "recovered_detected": saw_recovered,
        "min_luma": round(min_luma, 2),
        "min_std": round(min_std, 2),
    }
    print(f"[Retraction Result] {json.dumps(result)}")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="JARVIS presence hardware diagnostics")
    parser.add_argument("--test-idle-rgb", action="store_true", help="Hold RGB open 5s to confirm IR emitters stay off")
    parser.add_argument("--test-lock-behavior", action="store_true", help="Prompt Win+L for 5s and log lock behavior")
    parser.add_argument("--test-retraction", action="store_true", help="Prompt pop-up camera push down/up test")
    parser.add_argument("--json", action="store_true", help="Print full JSON report")
    args = parser.parse_args()

    print("CAMERA ACTIVE — diagnostic frames stay in memory and are discarded (no footage saved)")
    report = discover_cameras()
    encoder = None
    if _DETECTOR_MODEL.is_file() and _RECOGNIZER_MODEL.is_file():
        encoder = LocalFaceEncoder(_DETECTOR_MODEL, _RECOGNIZER_MODEL)

    probes = [_probe_single(source, encoder) for source in report.sources]
    opencv_rgb = next((s for s in report.rgb_sources if s.backend == "opencv"), None)
    winrt_rgb = next((s for s in report.rgb_sources if s.backend == "winrt"), None)
    winrt_ir = next((s for s in report.ir_sources if s.backend == "winrt"), None)

    sequential = {
        "rgb_then_ir": [
            next((p for p in probes if p["source_id"] == (opencv_rgb or winrt_rgb).source_id), None)
            if (opencv_rgb or winrt_rgb) else None,
            next((p for p in probes if p["source_id"] == winrt_ir.source_id), None)
            if winrt_ir else None,
        ]
    }
    concurrent = _probe_concurrent(opencv_rgb or winrt_rgb, winrt_ir)

    summary = {
        "winrt_status": report.winrt_status,
        "notes": list(report.notes),
        "yunet_model_ready": encoder is not None,
        "probes": probes,
        "sequential": sequential,
        "concurrent_rgb_ir": concurrent,
    }

    preferred_rgb = opencv_rgb or winrt_rgb
    if args.test_idle_rgb:
        summary["idle_rgb_check"] = run_idle_rgb_check(preferred_rgb)
    if args.test_lock_behavior:
        summary["lock_behavior"] = run_lock_behavior_test(preferred_rgb)
    if args.test_retraction:
        summary["retraction"] = run_retraction_test(preferred_rgb)

    print("CAMERA INACTIVE — diagnostic capture ended; zero raw frames saved")
    if args.json:
        print(json.dumps(summary, indent=2))
    else:
        print(f"\nWinRT Status: {summary['winrt_status']} | YuNet Ready: {summary['yunet_model_ready']}")
        for item in probes:
            if item.get("ok"):
                print(
                    f"  - [{item['backend']}:{item['modality']}] {item['name']}: "
                    f"{item['width']}x{item['height']} {item['pixel_format']} "
                    f"burst={item['measured_burst_fps']}fps luma={item['mean_luma']} "
                    f"std={item['pixel_std']} var={item['pixel_variance']} "
                    f"yunet={item['yunet_latency_ms']}ms faces={item['faces_detected']}"
                )
            else:
                print(f"  - [{item['backend']}:{item['modality']}] {item['name']}: FAILED ({item.get('error')})")
        print(f"Concurrent RGB+IR: {concurrent}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
