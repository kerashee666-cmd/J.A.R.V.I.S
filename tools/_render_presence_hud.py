"""Temporary: render the HUD presence panel offscreen so it can be looked at."""
import glob
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication
from PyQt6.QtGui import QFontDatabase

app = QApplication.instance() or QApplication([])

# This headless container exposes no font families at all, so every glyph
# renders as a box. Load the Windows font files by hand so the render can be
# read; the real app gets them from the system normally.
loaded = []
for path in glob.glob(r"C:\Windows\Fonts\*.ttf") + glob.glob(r"C:\Windows\Fonts\*.ttc"):
    ident = QFontDatabase.addApplicationFont(path)
    if ident >= 0:
        loaded.append(path)
print("loaded font files:", len(loaded))
print("families now:", len(QFontDatabase.families()))
print(QFontDatabase.families()[:25])

from gui.hud import HudCanvas

OUT = os.path.join(ROOT, ".presence_render")
os.makedirs(OUT, exist_ok=True)

STATES = [
    ("present", {
        "state": "owner_present", "present": True,
        "absence_seconds": 0.0, "greeting_eta_seconds": None,
        "similarity": 0.94,
    }),
    ("away", {
        "state": "owner_absent", "present": False,
        "absence_seconds": 3725.0, "greeting_eta_seconds": 900.0,
    }),
    ("paused", {
        "state": "paused_os_locked", "present": False,
        "absence_seconds": 120.0, "greeting_eta_seconds": None,
    }),
]

hud = HudCanvas("", "J.A.R.V.I.S")
hud.resize(900, 700)
hud.show()
app.processEvents()

for name, payload in STATES:
    hud.set_presence(payload)
    app.processEvents()
    hud.repaint()
    path = os.path.join(OUT, "hud_%s.png" % name)
    hud.grab().save(path)
    print("wrote", path, os.path.getsize(path), "bytes")

hud.close()
