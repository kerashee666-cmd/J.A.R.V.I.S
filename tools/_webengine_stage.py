"""Temporary: where exactly does QtWebEngine die on this machine?"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

def say(text):
    print(text, flush=True)

say("1 importing")
from PyQt6.QtWebEngineCore import QWebEngineProfile
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtWidgets import QApplication
from PyQt6.QtCore import QUrl, QTimer
say("2 imported")

app = QApplication([])
say("3 app created")

profile = QWebEngineProfile.defaultProfile()
say("4 profile ok: " + profile.storageName())

view = QWebEngineView()
say("5 view created")

page = view.page()
say("6 page created")

view.setHtml("<html><body><script>window.__x=1;</script></body></html>", QUrl("about:blank"))
say("7 html set")

def probe():
    page.runJavaScript("String(window.__x)", lambda v: (say("8 js returned: " + str(v)), app.quit()))

QTimer.singleShot(2500, probe)
QTimer.singleShot(15000, app.quit)
app.exec()
say("9 done")
