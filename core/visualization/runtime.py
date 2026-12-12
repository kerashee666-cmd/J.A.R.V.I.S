"""The host side of the visualization runtime.

This is the half that lives inside JARVIS. It owns the Chromium worker
process, talks to it over two loopback sockets, keeps the newest picture
in a queue, and holds the state the last page reported.

It is deliberately free of any GUI dependency. The Qt surface reads frames
and state from here on a timer, on the Qt thread, so nothing in this file
ever touches a widget.

    start(project)   bring up a worker for a project
    stop()           shut the worker down
    command(name, a) drive the running scene
    reload()         re-read the project's files and run them again, keeping
                     the user's adjustments
    take_frame()     the newest picture, or None
    state            what the page last reported
"""
from __future__ import annotations

import os
import queue
import secrets
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from .bridge import decode_message, read_frame
from .project import ProjectStore, VisualizationProject

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent

_HANDSHAKE_TIMEOUT = 45.0
_CONNECT_TIMEOUT = 15.0
_LOG_LIMIT = 200


@dataclass
class RuntimeState:
    """What the workbench knows about the visualization right now."""

    project_id: str = ""
    title: str = ""
    engine: str = ""
    # Which model wrote the scene. "NVIDIA NIM · nvidia/nemotron-3-ultra".
    writer: str = ""
    status: str = "stopped"       # stopped | starting | running | error
    scene: list = field(default_factory=list)
    telemetry: list = field(default_factory=list)
    params: dict = field(default_factory=dict)
    status_text: str = ""
    camera: dict = field(default_factory=dict)
    hierarchy: list = field(default_factory=list)
    metrics: dict = field(default_factory=dict)
    quality: str = ""
    explode: float = 0.0
    section: dict = field(default_factory=dict)
    selection: str = ""
    playing: bool = True
    message: str = ""
    last_error: str = ""
    renderer: str = ""
    frames: int = 0
    fps: float = 0.0
    revision: int = 0

    def touch(self) -> None:
        self.revision += 1


class VisualizationRuntime:
    """One Chromium worker, one project, one picture stream."""

    def __init__(self, store: ProjectStore | None = None,
                 scale_provider=None):
        self.store = store or ProjectStore()
        # The HUD tells the runtime how many device pixels one CSS pixel
        # is on the display it is on. It is asked at start-up rather than
        # every frame, because it only changes when the window moves to
        # another screen.
        self.scale_provider = scale_provider
        self._scale = 1.0
        self._proc: subprocess.Popen | None = None
        self._token = ""
        self._control: socket.socket | None = None
        self._frames_sock: socket.socket | None = None
        self._write_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._frames: queue.Queue = queue.Queue(maxsize=4)
        self._log: list = []
        self._listeners: list = []
        self._closing = False
        self._handshake: dict = {}
        self._handshaken = threading.Event()
        self._pending_restore: dict | None = None
        self._frame_times: list = []
        self._width = 1280
        self._height = 720
        self.state = RuntimeState()

    # -- events -----------------------------------------------------------

    def on_event(self, callback) -> None:
        """Register a listener. It is called on the control thread."""
        if callable(callback):
            self._listeners.append(callback)

    def _fire(self, event: dict) -> None:
        for callback in list(self._listeners):
            try:
                callback(event)
            except Exception:
                continue

    def recent_log(self) -> list:
        with self._state_lock:
            return list(self._log)

    def _log_line(self, text: str, level: str = "info") -> None:
        with self._state_lock:
            self._log.append({"text": str(text), "level": level,
                              "at": time.time()})
            if len(self._log) > _LOG_LIMIT:
                del self._log[: len(self._log) - _LOG_LIMIT]

    # -- starting and stopping --------------------------------------------

    def start(self, project: VisualizationProject) -> bool:
        """Bring up a worker for this project."""
        self.stop()
        self._closing = False
        self._token = secrets.token_hex(16)
        self._handshaken.clear()
        self._handshake = {}

        folder = self.store.folder(project.id)
        if not folder.is_dir():
            self._log_line("the project folder is missing: " + str(folder), "error")
            with self._state_lock:
                self.state.status = "error"
                self.state.last_error = "the project folder is missing"
                self.state.touch()
            return False

        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONPATH"] = str(_REPO_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
        flags = {}
        if os.name == "nt":
            flags["creationflags"] = subprocess.CREATE_NO_WINDOW

        if self.scale_provider is not None:
            try:
                self._scale = float(self.scale_provider() or 1.0)
            except Exception:
                self._scale = 1.0
        self._scale = max(1.0, min(3.0, self._scale))
        command = [
            sys.executable, "-m", "core.visualization.worker",
            "--project", str(folder),
            "--token", self._token,
            "--width", str(self._width),
            "--height", str(self._height),
            "--scale", str(self._scale),
        ]
        try:
            self._proc = subprocess.Popen(
                command,
                cwd=str(_REPO_ROOT),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                **flags,
            )
        except OSError as exc:
            self._log_line("the runtime could not be started: " + str(exc), "error")
            with self._state_lock:
                self.state.status = "error"
                self.state.last_error = str(exc)
                self.state.touch()
            return False

        threading.Thread(target=self._read_stdout, daemon=True,
                         name="vis-stdout").start()

        if not self._handshaken.wait(_HANDSHAKE_TIMEOUT):
            self._log_line("the runtime did not answer in time", "error")
            self.stop()
            with self._state_lock:
                self.state.status = "error"
                self.state.last_error = "the runtime did not start in time"
                self.state.touch()
            return False

        if self._handshake.get("token") != self._token:
            self._log_line("the runtime answered with the wrong token", "error")
            self.stop()
            return False

        try:
            self._control = socket.create_connection(
                ("127.0.0.1", int(self._handshake["control_port"])),
                timeout=_CONNECT_TIMEOUT)
            self._control.settimeout(None)
            self._frames_sock = socket.create_connection(
                ("127.0.0.1", int(self._handshake["frame_port"])),
                timeout=_CONNECT_TIMEOUT)
            self._frames_sock.settimeout(None)
        except OSError as exc:
            self._log_line("could not reach the runtime: " + str(exc), "error")
            self.stop()
            return False

        self._send({"type": "hello", "token": self._token})
        threading.Thread(target=self._read_control, daemon=True,
                         name="vis-control").start()
        threading.Thread(target=self._read_frames, daemon=True,
                         name="vis-frames").start()

        with self._state_lock:
            self.state.project_id = project.id
            self.state.title = project.title
            self.state.engine = project.engine
            self.state.writer = str((project.meta or {}).get("writer") or "")
            self.state.status = "starting"
            self.state.message = "starting the runtime"
            self.state.touch()
        return True

    def stop(self) -> None:
        """Shut the worker down and let go of everything it held."""
        self._closing = True
        if self._control is not None:
            try:
                self._send({"type": "stop"})
            except Exception:
                pass
        if self._proc is not None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=5)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None
        for sock in (self._control, self._frames_sock):
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass
        self._control = None
        self._frames_sock = None
        with self._state_lock:
            self.state.status = "stopped"
            self.state.message = ""
            self.state.touch()

    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    # -- talking to the worker -------------------------------------------

    def _send(self, message: dict) -> None:
        sock = self._control
        if sock is None:
            return
        import json as _json
        line = (_json.dumps(message, default=str) + "\n").encode("utf-8")
        with self._write_lock:
            try:
                sock.sendall(line)
            except OSError:
                pass

    def command(self, name: str, args: dict | None = None) -> bool:
        """Ask the running scene to do something."""
        if not self.is_running():
            return False
        payload = args if isinstance(args, dict) else {}
        self._send({"type": "command", "name": str(name), "args": payload})
        return True

    @property
    def viewport(self) -> tuple:
        """The size of the page inside the browser, in CSS pixels."""
        return self._width, self._height

    def input_event(self, event: str, x: float = 0.0, y: float = 0.0,
                    button: str = "left", delta: int = 0,
                    key: str = "") -> bool:
        """Pass a mouse or key event on to the page.

        The page is not on this machine's screen, so its own pointer has to
        be moved by hand. The coordinates are the page's, not the widget's:
        the surface works out the difference before it calls this.
        """
        if not self.is_running():
            return False
        self._send({
            "type": "input",
            "event": str(event),
            "x": float(x),
            "y": float(y),
            "button": str(button),
            "delta": int(delta),
            "key": str(key),
        })
        return True

    def resize(self, width: int, height: int) -> None:
        """Tell the page how big the surface it lives on is."""
        self._width = max(320, int(width))
        self._height = max(240, int(height))
        if self.is_running():
            self._send({"type": "resize", "width": self._width,
                        "height": self._height})

    def reload(self, preserve: bool = True) -> bool:
        """Run the project's files again, keeping what the user set.

        The state is taken before the page goes away and put back once the
        new page says it is up: the sliders go back to where they were, the
        camera returns to where it was, and whatever was isolated stays
        isolated.
        """
        if not self.is_running():
            return False
        if preserve:
            self._pending_restore = self._snapshot()
        self._send({"type": "reload"})
        return True

    def remember(self) -> None:
        """Put the current scene state back after the next load.

        The sliders, the camera, the opacity and whatever was
        isolated are taken now and restored once the new page
        says it is up. This is what keeps a reworked scene from
        throwing away the user's adjustments.
        """
        if not self.is_running():
            return
        self._pending_restore = self._snapshot()

    def _snapshot(self) -> dict:
        with self._state_lock:
            state = self.state
            scene = list(state.scene)
            params = dict(state.params)
            camera = dict(state.camera)
        restore = {"params": params, "camera": camera, "opacity": {}, "isolate": ""}
        visible = [item for item in scene
                   if isinstance(item, dict) and item.get("visible", True)]
        if len(scene) > 1 and len(visible) == 1 and visible[0].get("id"):
            restore["isolate"] = str(visible[0]["id"])
        for item in scene:
            if not isinstance(item, dict):
                continue
            try:
                opacity = float(item.get("opacity", 1.0))
            except (TypeError, ValueError):
                continue
            if opacity < 0.999 and item.get("id"):
                restore["opacity"][str(item["id"])] = opacity
        return restore

    def _restore(self, saved: dict) -> None:
        if not saved:
            return
        params = saved.get("params") or {}
        if params:
            self.command("setParams", {"values": params})
        camera = saved.get("camera") or {}
        if camera.get("position") and camera.get("target"):
            self.command("setCamera", {"position": camera["position"],
                                        "target": camera["target"]})
        for ident, opacity in (saved.get("opacity") or {}).items():
            self.command("setOpacity", {"id": ident, "value": opacity})
        isolate = saved.get("isolate")
        if isolate:
            self.command("isolate", {"id": isolate})

    # -- reading from the worker -----------------------------------------

    def _read_stdout(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        for line in proc.stdout:
            text = line.strip()
            if not text:
                continue
            if not self._handshaken.is_set():
                try:
                    message = decode_message(text.encode("utf-8"))
                except ValueError:
                    self._log_line(text, "error")
                    self._handshaken.set()
                    continue
                if message.get("type") == "handshake":
                    self._handshake = message
                    self._handshaken.set()
                    continue
                self._log_line(text, "error")
                self._handshaken.set()
                continue
            self._log_line(text)
            self._fire({"type": "log", "text": text, "level": "info"})

    def _read_control(self) -> None:
        sock = self._control
        if sock is None:
            return
        buffer = b""
        while not self._closing:
            try:
                chunk = sock.recv(65536)
            except OSError:
                break
            if not chunk:
                break
            buffer += chunk
            while b"\n" in buffer:
                line, buffer = buffer.split(b"\n", 1)
                if not line.strip():
                    continue
                try:
                    message = decode_message(line)
                except ValueError:
                    continue
                self._handle_event(message)
        if not self._closing:
            with self._state_lock:
                self.state.status = "error"
                self.state.last_error = "the runtime stopped answering"
                self.state.touch()
            self._fire({"type": "error", "text": "the runtime stopped answering"})

    def _handle_event(self, message: dict) -> None:
        kind = str(message.get("type") or "")
        if kind == "state":
            payload = message.get("state") or {}
            with self._state_lock:
                if isinstance(payload.get("scene"), list):
                    self.state.scene = payload["scene"]
                if isinstance(payload.get("telemetry"), list):
                    self.state.telemetry = payload["telemetry"]
                if isinstance(payload.get("params"), dict):
                    self.state.params = payload["params"]
                if payload.get("status"):
                    self.state.status_text = str(payload["status"])
                if isinstance(payload.get("camera"), dict):
                    self.state.camera = payload["camera"]
                if isinstance(payload.get("hierarchy"), list):
                    self.state.hierarchy = payload["hierarchy"]
                if isinstance(payload.get("metrics"), dict):
                    self.state.metrics = payload["metrics"]
                if payload.get("quality"):
                    self.state.quality = str(payload["quality"])
                if payload.get("explode") is not None:
                    try:
                        self.state.explode = float(payload["explode"])
                    except (TypeError, ValueError):
                        pass
                if isinstance(payload.get("section"), dict):
                    self.state.section = payload["section"]
                if payload.get("selection") is not None:
                    self.state.selection = str(payload["selection"] or "")
                if payload.get("playing") is not None:
                    self.state.playing = bool(payload["playing"])
                self.state.touch()
        elif kind == "ready":
            with self._state_lock:
                self.state.status = "running"
                self.state.message = ""
                self.state.touch()
            pending = self._pending_restore
            self._pending_restore = None
            if pending:
                self._restore(pending)
        elif kind == "status":
            with self._state_lock:
                self.state.status = str(message.get("state") or "running")
                if message.get("renderer"):
                    self.state.renderer = str(message["renderer"])
                self.state.touch()
        elif kind == "error":
            text = str(message.get("text") or "the visualization failed")
            self._log_line(text, "error")
            with self._state_lock:
                self.state.last_error = text
                self.state.message = text
                self.state.touch()
        elif kind == "log":
            text = str(message.get("text") or "")
            if text:
                self._log_line(text, str(message.get("level") or "info"))
        self._fire(message)

    def _read_frames(self) -> None:
        sock = self._frames_sock
        if sock is None:
            return
        buffer = bytearray()
        while not self._closing:
            try:
                chunk = sock.recv(65536)
            except OSError:
                break
            if not chunk:
                break
            buffer.extend(chunk)
            while True:
                try:
                    payload = read_frame(buffer)
                except ValueError:
                    payload = None
                    break
                if payload is None:
                    break
                self._put_frame(payload)

    def _put_frame(self, payload: bytes) -> None:
        try:
            self._frames.put_nowait(payload)
        except queue.Full:
            try:
                self._frames.get_nowait()
                self._frames.put_nowait(payload)
            except Exception:
                pass
        now = time.time()
        self._frame_times.append(now)
        if len(self._frame_times) > 30:
            del self._frame_times[:-30]
        with self._state_lock:
            self.state.frames += 1
            if len(self._frame_times) > 1:
                span = self._frame_times[-1] - self._frame_times[0]
                if span > 0:
                    self.state.fps = round((len(self._frame_times) - 1) / span, 1)
            self.state.touch()

    def take_frame(self) -> bytes | None:
        """The newest picture, or None if nothing new has arrived."""
        try:
            return self._frames.get_nowait()
        except queue.Empty:
            return None


_runtime: VisualizationRuntime | None = None
_runtime_lock = threading.Lock()


def set_active_runtime(runtime: VisualizationRuntime | None) -> None:
    """Register the runtime the tools should drive."""
    global _runtime
    with _runtime_lock:
        _runtime = runtime


def active_runtime() -> VisualizationRuntime | None:
    with _runtime_lock:
        return _runtime
