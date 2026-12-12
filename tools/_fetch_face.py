"""Fetch a public-domain portrait and check the local YuNet/SFace gate accepts it."""
import os
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

from vision.identity import FaceQualityPolicy, LocalFaceEncoder

CANDIDATES = [
    "Grace_Hopper_1952.jpg",
    "Eileen_Collins.jpg",
    "Sally_Ride,_ America's first woman astronaut in space.jpg",
    "John_H_Glenn,_1964.jpg",
    "Neil_Armstrong_pose.jpg",
]
BASE = "https://commons.wikimedia.org/wiki/Special:FilePath/"
OUT = os.path.join(ROOT, ".presence_probe")
os.makedirs(OUT, exist_ok=True)

encoder = LocalFaceEncoder(
    os.path.join(ROOT, "models/face/face_detection_yunet_2023mar.onnx"),
    os.path.join(ROOT, "models/face/face_recognition_sface_2021dec_int8.onnx"),
)
policy = FaceQualityPolicy()

for name in CANDIDATES:
    url = BASE + urllib.parse.quote(name.replace(" ", "_"))
    target = os.path.join(OUT, "face_" + name.replace(" ", "_").split(".")[0] + ".jpg")
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "jarvis-presence-check/1.0"})
        with urllib.request.urlopen(request, timeout=30) as response:
            data = response.read()
        if len(data) < 5000:
            print("SKIP", name, "too small", len(data))
            continue
        with open(target, "wb") as handle:
            handle.write(data)
    except Exception as exc:
        print("FAIL", name, type(exc).__name__, exc)
        continue
    import cv2
    frame = cv2.imread(target)
    if frame is None:
        print("SKIP", name, "unreadable")
        continue
    observations, luma, std, raw = encoder.analyze(frame, "rgb")
    print("%-52s bytes=%7d luma=%6.1f raw=%d accepted=%d conf=%s"
          % (name[:52], len(data), luma, raw, len(observations),
             ("%.3f" % observations[0].confidence) if observations else "-"))
    if observations:
        print("   USABLE ->", target)
        break
