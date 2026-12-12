"""Temporary: prove Face Lock really holds and releases the input lock.

Drives the real PresenceService with the real face models through a virtual
camera that shows a face, then an empty room, then the face again.
"""
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

import numpy as np
import cv2

from core import inputlock
from core.presence import PresenceService, set_active_service
from presence.session_store import PresenceStore, SqliteTemplateStore
from tools.presence_live_check import (
    _empty_room_frame,
    _ReplayingCamera,
    enroll_from_image,
)

FIXTURE = os.path.join(ROOT, "tools", "fixtures", "presence_test_face.jpg")

embeddings, quality, face_frame = enroll_from_image(FIXTURE, 5)
print("enrolled", len(embeddings), "samples")

import tempfile
from pathlib import Path

directory = tempfile.mkdtemp(prefix="face-lock-")
database = PresenceStore(Path(directory) / "presence.sqlite3")
database.replace_embeddings({"rgb": embeddings}, quality_scores={"rgb": quality},
                             created_at=time.time())
store = SqliteTemplateStore(database)

empty = _empty_room_frame()
FACE_UNTIL = 6.0
AWAY_UNTIL = 18.0
RUN_FOR = 34.0


def schedule(elapsed):
    return elapsed < FACE_UNTIL or elapsed > AWAY_UNTIL


service = PresenceService(
    on_event=lambda e: None,
    store=store,
    camera_lister=lambda: [{"index": 0, "name": "Virtual Face Camera"}],
    camera_opener=lambda _i: _ReplayingCamera(face_frame, empty, schedule),
)
set_active_service(service)
try:
    service.set_enabled(True)
    print("set_enabled ok; enabled=", service._enabled,
          "thread=", service._thread,
          "alive=", service._thread.is_alive() if service._thread else None)
except Exception as exc:
    import traceback
    traceback.print_exc()
    print("set_enabled FAILED:", type(exc).__name__, exc)
time.sleep(2.0)
print("after 2s, event:", service.status_snapshot())
print("after 2s, templates:", len(service.store.load().get("rgb", [])))

from plugins import face_lock

print("start ->", face_lock.run({"action": "start", "away_seconds": 4}))

timeline = []
started = time.monotonic()
deadline = started + RUN_FOR
last = None
while time.monotonic() < deadline:
    held = inputlock.holds("face_lock")
    timeline.append((round(time.monotonic() - started, 1), held))
    snap = service.status_snapshot()
    row = (snap.get("camera_active"), snap.get("present"), snap.get("state"),
           snap.get("similarity"))
    if row != last:
        print("   t=%5.1f camera=%s present=%s state=%s sim=%s"
              % (round(time.monotonic() - started, 1), *row))
        last = row
    time.sleep(0.4)

# summarise the lock's shape rather than every sample
state = None
transitions = []
for t, held in timeline:
    if held != state:
        transitions.append((t, "LOCKED" if held else "free"))
        state = held
print()
print("lock transitions:", transitions)
print("face visible until %.0fs, away until %.0fs" % (FACE_UNTIL, AWAY_UNTIL))

print("stop ->", face_lock.run({"action": "stop"}))
print("status ->", face_lock.run({"action": "status"}))

set_active_service(None)
service.set_enabled(False)
service.close()
database.close()
