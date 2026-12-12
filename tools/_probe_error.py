import os, sys, time, tempfile
from pathlib import Path
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

from core.presence import PresenceService
from presence.session_store import PresenceStore, SqliteTemplateStore
from tools.presence_live_check import (
    _empty_room_frame, _ReplayingCamera, enroll_from_image,
)

emb, qual, face = enroll_from_image(
    os.path.join(ROOT, "tools", "fixtures", "presence_test_face.jpg"), 5)
directory = tempfile.mkdtemp(prefix="probe-")
db = PresenceStore(Path(directory) / "p.sqlite3")
db.replace_embeddings({"rgb": emb}, quality_scores={"rgb": qual}, created_at=time.time())
store = SqliteTemplateStore(db)

events = []
service = PresenceService(
    on_event=events.append,
    store=store,
    camera_lister=lambda: [{"index": 0, "name": "Virtual Face Camera"}],
    camera_opener=lambda _i: _ReplayingCamera(face, _empty_room_frame(), lambda e: True),
)
service.set_enabled(True)
time.sleep(6)
for e in events:
    print(repr(e.get("state")), "|", e.get("message"))
service.set_enabled(False)
service.close()
db.close()
