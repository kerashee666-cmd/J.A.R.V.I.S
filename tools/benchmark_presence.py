"""Ryzen 3 5425U performance & memory benchmark for JARVIS Local Presence.

Measures:
  - Per-frame latencies (mean & p95 ms) for MotionGate, YuNet/SFace (RGB & IR),
    and PersonDetector
  - Real-cadence CPU % and RSS MB across:
      1) Idle NO_PERSON (motion-gated ~1.5 FPS + 5s heartbeat)
      2) Burst RECOGNIZING (~6 FPS)
      3) Steady OWNER_PRESENT heartbeat (~0.75-1 FPS)
  - 300-tick memory leak check (RSS delta after gc.collect())

Usage:
    python tools/benchmark_presence.py
    python tools/benchmark_presence.py --ticks 300 --duration 6
"""
from __future__ import annotations

import argparse
import gc
import json
import os
import statistics
import sys
import time
from pathlib import Path

import numpy as np
import psutil

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

from presence.state_machine import PresenceState
from vision.camera_discovery import discover_cameras
from vision.camera_provider import CaptureProfile, open_camera_source
from vision.identity import (
    AdaptiveInferencePolicy,
    LocalFaceEncoder,
    MotionGate,
    PersonDetector,
)

_MODEL_DIR = ROOT / "models" / "face"
_DETECTOR_MODEL = _MODEL_DIR / "face_detection_yunet_2023mar.onnx"
_RECOGNIZER_MODEL = _MODEL_DIR / "face_recognition_sface_2021dec_int8.onnx"


def _p95(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round(0.95 * (len(ordered) - 1)))))
    return ordered[idx]


def _stats(values: list[float]) -> dict:
    if not values:
        return {"mean_ms": 0.0, "p95_ms": 0.0, "samples": 0}
    return {
        "mean_ms": round(statistics.mean(values), 3),
        "p95_ms": round(_p95(values), 3),
        "samples": len(values),
    }


def _grab_live_sample_frames() -> tuple[np.ndarray, np.ndarray]:
    report = discover_cameras()
    rgb_src = next((s for s in report.rgb_sources if s.backend == "opencv"), None) or (
        report.rgb_sources[0] if report.rgb_sources else None
    )
    ir_src = next((s for s in report.ir_sources if s.backend == "winrt"), None)

    rgb_frame = None
    ir_frame = None
    if rgb_src is not None:
        s = open_camera_source(rgb_src, profile=CaptureProfile())
        try:
            for _ in range(4):
                ok, frame = s.read()
                if ok and frame is not None:
                    rgb_frame = frame
        finally:
            s.release()
    if ir_src is not None:
        s = open_camera_source(ir_src, profile=CaptureProfile())
        try:
            for _ in range(4):
                ok, frame = s.read()
                if ok and frame is not None:
                    ir_frame = frame
        finally:
            s.release()

    if rgb_frame is None:
        rgb_frame = np.random.default_rng(1).integers(20, 180, size=(360, 640, 3), dtype=np.uint8)
    if ir_frame is None:
        ir_frame = np.random.default_rng(2).integers(15, 140, size=(480, 640), dtype=np.uint8)
    return rgb_frame, ir_frame


def benchmark_components(
    encoder: LocalFaceEncoder,
    person_detector: PersonDetector,
    rgb_frame: np.ndarray,
    ir_frame: np.ndarray,
    iterations: int = 30,
) -> dict:
    motion_gate = MotionGate()
    motion_times = []
    rgb_times = []
    ir_times = []
    person_times = []

    # Warmup
    motion_gate.observe(rgb_frame)
    encoder.analyze(rgb_frame, modality="rgb")
    encoder.analyze(ir_frame, modality="ir")
    person_detector.detect(rgb_frame)

    for _ in range(iterations):
        t0 = time.perf_counter()
        motion_gate.observe(rgb_frame)
        motion_times.append((time.perf_counter() - t0) * 1000.0)

        t0 = time.perf_counter()
        encoder.analyze(rgb_frame, modality="rgb")
        rgb_times.append((time.perf_counter() - t0) * 1000.0)

        t0 = time.perf_counter()
        encoder.analyze(ir_frame, modality="ir")
        ir_times.append((time.perf_counter() - t0) * 1000.0)

        t0 = time.perf_counter()
        person_detector.detect(rgb_frame)
        person_times.append((time.perf_counter() - t0) * 1000.0)

    return {
        "motion_gate": _stats(motion_times),
        "yunet_sface_rgb": _stats(rgb_times),
        "yunet_sface_ir": _stats(ir_times),
        "person_detector": _stats(person_times),
    }


def benchmark_workload(
    name: str,
    *,
    state: PresenceState,
    sleep_seconds: float,
    duration_seconds: float,
    encoder: LocalFaceEncoder,
    person_detector: PersonDetector,
    rgb_frame: np.ndarray,
    run_person_detector: bool,
) -> dict:
    proc = psutil.Process()
    logical_cores = psutil.cpu_count(logical=True) or 1
    policy = AdaptiveInferencePolicy()
    gate = MotionGate()

    proc.cpu_percent(interval=None)
    t_start = time.monotonic()
    inferences = 0
    ticks = 0
    while time.monotonic() - t_start < duration_seconds:
        now = time.monotonic()
        motion = gate.observe(rgb_frame)
        if policy.inference_due(state, now, motion=motion):
            obs, _luma, _std, raw_faces = encoder.analyze(rgb_frame, modality="rgb")
            if run_person_detector and raw_faces == 0:
                person_detector.detect(rgb_frame)
            inferences += 1
        ticks += 1
        time.sleep(sleep_seconds)

    cpu_raw = proc.cpu_percent(interval=None)
    rss_mb = proc.memory_info().rss / (1024 * 1024)
    return {
        "workload": name,
        "duration_s": round(time.monotonic() - t_start, 2),
        "ticks": ticks,
        "inferences": inferences,
        "cpu_percent_total_system": round(cpu_raw / logical_cores, 2),
        "cpu_percent_single_core_equiv": round(cpu_raw, 2),
        "rss_mb": round(rss_mb, 2),
    }


def benchmark_memory_leak(
    encoder: LocalFaceEncoder,
    person_detector: PersonDetector,
    rgb_frame: np.ndarray,
    ir_frame: np.ndarray,
    ticks: int = 300,
) -> dict:
    proc = psutil.Process()
    gate = MotionGate()
    gc.collect()
    rss_before_mb = proc.memory_info().rss / (1024 * 1024)

    for idx in range(ticks):
        gate.observe(rgb_frame)
        encoder.analyze(rgb_frame, modality="rgb")
        if idx % 10 == 0:
            encoder.analyze(ir_frame, modality="ir")
        if idx % 5 == 0:
            person_detector.detect(rgb_frame)

    gc.collect()
    rss_after_mb = proc.memory_info().rss / (1024 * 1024)
    return {
        "ticks": ticks,
        "rss_before_mb": round(rss_before_mb, 2),
        "rss_after_mb": round(rss_after_mb, 2),
        "rss_delta_mb": round(rss_after_mb - rss_before_mb, 2),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="JARVIS presence performance benchmark")
    parser.add_argument("--duration", type=float, default=5.0, help="Seconds per workload mode")
    parser.add_argument("--ticks", type=int, default=300, help="Ticks for memory leak check")
    parser.add_argument("--json", action="store_true", help="Output JSON only")
    args = parser.parse_args()

    encoder = LocalFaceEncoder(_DETECTOR_MODEL, _RECOGNIZER_MODEL)
    person_detector = PersonDetector()
    rgb_frame, ir_frame = _grab_live_sample_frames()

    components = benchmark_components(encoder, person_detector, rgb_frame, ir_frame)
    workloads = [
        benchmark_workload(
            "idle_NO_PERSON_1.5fps",
            state=PresenceState.NO_PERSON,
            sleep_seconds=1.0 / 1.5,
            duration_seconds=args.duration,
            encoder=encoder,
            person_detector=person_detector,
            rgb_frame=rgb_frame,
            run_person_detector=False,
        ),
        benchmark_workload(
            "burst_RECOGNIZING_6fps",
            state=PresenceState.RECOGNIZING,
            sleep_seconds=1.0 / 6.0,
            duration_seconds=args.duration,
            encoder=encoder,
            person_detector=person_detector,
            rgb_frame=rgb_frame,
            run_person_detector=False,
        ),
        benchmark_workload(
            "steady_OWNER_PRESENT_0.85fps",
            state=PresenceState.OWNER_PRESENT,
            sleep_seconds=1.0 / 0.85,
            duration_seconds=args.duration,
            encoder=encoder,
            person_detector=person_detector,
            rgb_frame=rgb_frame,
            run_person_detector=True,
        ),
    ]
    leak_check = benchmark_memory_leak(
        encoder, person_detector, rgb_frame, ir_frame, ticks=args.ticks,
    )

    report = {
        "cpu_cores_logical": psutil.cpu_count(logical=True),
        "rgb_shape": list(rgb_frame.shape),
        "ir_shape": list(ir_frame.shape),
        "component_latencies_ms": components,
        "workloads": workloads,
        "memory_leak_check": leak_check,
    }
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"Hardware cores (logical): {report['cpu_cores_logical']}")
        print(f"Sample frames: RGB={report['rgb_shape']}, IR={report['ir_shape']}\n")
        print("Per-Frame Latencies (ms):")
        for k, v in components.items():
            print(f"  - {k:18s}: mean={v['mean_ms']:6.2f} ms  p95={v['p95_ms']:6.2f} ms (n={v['samples']})")
        print("\nCadence Workloads:")
        for w in workloads:
            print(
                f"  - {w['workload']:28s}: system_cpu={w['cpu_percent_total_system']:5.2f}% "
                f"(1-core={w['cpu_percent_single_core_equiv']:5.2f}%)  "
                f"RSS={w['rss_mb']:6.2f} MB  inferences={w['inferences']}/{w['ticks']}"
            )
        print(
            f"\nMemory Leak Check ({leak_check['ticks']} ticks): "
            f"before={leak_check['rss_before_mb']:.2f} MB -> "
            f"after={leak_check['rss_after_mb']:.2f} MB "
            f"(delta={leak_check['rss_delta_mb']:+.2f} MB)"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
