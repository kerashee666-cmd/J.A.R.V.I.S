"""Temporary: can QtWebEngine actually run a page here?"""
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)
# QtWebEngineWidgets must be imported before a QApplication exists.
from PyQt6.QtWebEngineCore import QWebEnginePage
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import Qt, QUrl, QTimer

QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)

app = QApplication([])

PAGE = """<!doctype html>
<html><body style="margin:0;background:#012">
<canvas id="c" width="320" height="200"></canvas>
<script>
const c = document.getElementById('c');
const g = c.getContext('2d');
g.fillStyle = '#0ff'; g.fillRect(10,10,120,80);
g.fillStyle = '#f80'; g.beginPath(); g.arc(220,100,50,0,7); g.fill();
window.__ok = true;
window.__gl = (() => { try { const t=document.createElement('canvas');
  return !!(t.getContext('webgl2') || t.getContext('webgl')); } catch(e){ return false; } })();
</script></body></html>"""

view = QWebEngineView()
view.setHtml(PAGE, QUrl("about:blank"))
result = {}

def probe():
    view.page().runJavaScript(
        "JSON.stringify({ok: window.__ok, gl: window.__gl, "
        "w: document.documentElement.scrollWidth})",
        lambda value: (result.update(json.loads(value)) if value else None) or app.quit(),
    )

QTimer.singleShot(1500, probe)
QTimer.singleShot(12000, app.quit)
app.exec()

print("RESULT:", result)
if result.get("ok"):
    print("JS EXECUTION: OK")
if result.get("gl"):
    print("WEBGL: OK")
else:
    print("WEBGL: unavailable")
