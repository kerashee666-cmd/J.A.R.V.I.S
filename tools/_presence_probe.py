"""Temporary probe: what does the webcam actually see right now?"""
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

import cv2

from vision.camera_discovery import discover_cameras
from vision.camera_provider import CaptureProfile, open_camera_source
from vision.identity import FaceQualityPolicy, LocalFaceEncoder, frame_luma_and_std

OUT = os.path.join(ROOT, ".presence_probe")
os.makedirs(OUT, exist_ok=True)

report = discover_cameras()
rgb = next((s for s in report.rgb_sources if s.backend == "opencv"), None)
print("source:", rgb.name, rgb.backend, "index", rgb.index)

enc = LocalFaceEncoder(
    os.path.join(ROOT, "models/face/face_detection_yunet_2023mar.onnx"),
    os.path.join(ROOT, "models/face/face_recognition_sface_2021dec_int8.onnx"),
)
q = FaceQualityPolicy()
print("policy: min_px", q.minimum_face_pixels, "min_blur", q.minimum_blur_variance,
      "min_conf", q.minimum_confidence, "max_yaw", q.maximum_yaw_ratio,
      "max_roll", q.maximum_roll_degrees, "low_light", q.low_light_luma)

stream = open_camera_source(rgb, profile=CaptureProfile())
saved = 0
try:
    for i in range(30):
        ok, frame = stream.read()
        if not ok or frame is None:
            print(i, "no frame")
            continue
        h, w = frame.shape[:2]
        luma, std = frame_luma_and_std(frame, cv2_module=cv2)
        small = cv2.resize(frame, (640, 480)) if (w, h) != (640, 480) else frame
        enc.detector.setInputSize((small.shape[1], small.shape[0]))
        _status, faces = enc.detector.detect(small)
        raw = 0 if faces is None else len(faces)
        detail = ""
        if raw:
            f = faces[0]
            x, y, bw, bh = [float(v) for v in f[:4]]
            conf = float(f[-1])
            blur = enc._blur_variance(small, x, y, bw, bh)
            yaw, roll = enc._pose(f)
            detail = (" conf=%.3f px=%.0fx%.0f blur=%.1f yaw=%.2f roll=%.1f"
                      % (conf, bw, bh, blur, yaw, roll))
        print("%02d luma=%6.1f std=%6.1f raw_faces=%d%s" % (i, luma, std, raw, detail))
        if saved < 3 and i in (0, 10, 20):
            cv2.imwrite(os.path.join(OUT, "frame_%02d.png" % i), frame)
            saved += 1
        time.sleep(0.2)
finally:
    stream.release()
print("saved", saved, "frames to", OUT)
