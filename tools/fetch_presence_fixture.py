"""Fetch the still portrait used by tools/presence_live_check.py --virtual-face.

Why a fixture at all
--------------------
The live check is most convincing when a real face is in front of the lens,
but that needs a person in the chair and the room lit. The --virtual-face
mode replays a portrait through a synthetic camera so the whole chain
(detector -> embedder -> matcher -> state machine -> store -> greeting) can be
exercised on a machine with nobody in the room.

The portrait is a public-domain NASA photograph from Wikimedia Commons. It is
a test fixture for a face detector, not a picture of the user.

Usage:
    python tools/fetch_presence_fixture.py
"""
from __future__ import annotations

import os
import sys
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

SOURCE_NAME = "Neil_Armstrong_pose.jpg"
SOURCE_PAGE = (
    "https://commons.wikimedia.org/wiki/File:Neil_Armstrong_pose.jpg"
)
OUTPUT = os.path.join(ROOT, "tools", "fixtures", "presence_test_face.jpg")


def main() -> int:
    import cv2

    url = "https://commons.wikimedia.org/wiki/Special:FilePath/" + urllib.parse.quote(
        SOURCE_NAME
    )
    request = urllib.request.Request(
        url, headers={"User-Agent": "jarvis-presence-check/1.0"}
    )
    print("Fetching", SOURCE_PAGE)
    with urllib.request.urlopen(request, timeout=60) as response:
        data = response.read()
    if len(data) < 5000:
        print("Downloaded file is too small to be a photograph")
        return 1

    os.makedirs(os.path.dirname(OUTPUT), exist_ok=True)
    frame = cv2.imdecode(
        __import__("numpy").frombuffer(data, dtype="uint8"), cv2.IMREAD_COLOR
    )
    if frame is None:
        print("The downloaded file could not be decoded as an image")
        return 1
    frame = cv2.resize(frame, (640, 480), interpolation=cv2.INTER_AREA)
    if not cv2.imwrite(OUTPUT, frame, [int(cv2.IMWRITE_JPEG_QUALITY), 90]):
        print("Could not write the fixture")
        return 1

    print("Wrote", OUTPUT, os.path.getsize(OUTPUT), "bytes")
    print("Source:", SOURCE_PAGE)
    print("Public domain NASA photograph; used only as a detector test fixture.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
