"""The Chromium process that runs a visualization.

This file is never imported by the app. It is started as its own process:

    python -m core.visualization.worker --project <folder> --token <hex>

Everything a visualization can do happens inside that process, and nothing
it does reaches back into JARVIS except through two loopback sockets the
worker opens itself:

    control   newline-delimited JSON, both ways. Commands go down, events
              come up: ready, state, log, error, pong.
    frames    length-prefixed JPEG. The picture data stays off the JSON
              path.

The worker also serves the project's own files over loopback HTTP, because
a page that uses modules needs a real origin. That server binds to
127.0.0.1 on an ephemeral port and serves exactly three things: the
project's files, the vendored libraries and the bridge script. Nothing
else is reachable, and every request the page makes to anywhere else is
refused by the browser itself, not merely by a rule in the code.

The first line the worker prints is a handshake: the two port numbers and
the token. The host reads it, connects, and takes over.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

from .bridge import encode_frame
from .registry import static_dir

_SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

_CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".ico": "image/x-icon",
    ".wasm": "application/wasm",
}

# Chromium flags chosen for a small machine: one renderer, a hard ceiling
# on the JavaScript heap, no background work of any kind, and no network
# features that would sit idle in memory.
_CHROME_ARGS = [
    "--disable-dev-shm-usage",
    "--disable-background-networking",
    "--disable-background-timer-throttling",
    "--disable-backgrounding-occluded-windows",
    "--disable-renderer-backgrounding",
    "--disable-sync",
    "--disable-extensions",
    "--disable-component-update",
    "--disable-client-side-phishing-detection",
    "--disable-default-apps",
    "--no-first-run",
    "--no-default-browser-check",
    "--mute-audio",
    "--js-flags=--max-old-space-size=256",
    "--renderer-process-limit=1",
    "--disable-features=Translate,BackForwardCache,AcceptCHFrame,MediaRouter,OptimizationHints,InterestFeedContentSuggestions",
    "--force-device-scale-factor=1",
    # The machine has an integrated Radeon, and Chromium will not touch it
    # unless it is asked. ANGLE over Direct3D11 gives a real GPU-backed
    # WebGL context, which is the difference between a smooth jet engine
    # and a slideshow. If a driver refuses, the software list is used.
    "--enable-gpu",
    "--use-angle=d3d11",
    "--ignore-gpu-blocklist",
]

_SOFTWARE_ARGS = [
    "--disable-gpu",
    "--use-angle=swiftshader",
]

# The frame is JPEG because it has to travel. The quality is high enough
# that the edges of a machined part survive it.
_QUALITY = 82
_EVERY_NTH_FRAME = 2


def _log(message: str) -> None:
    sys.stdout.write(str(message).rstrip() + "\n")
    sys.stdout.flush()


def _make_handler(project_dir: Path, static: Path):
    roots = [project_dir.resolve(), static.resolve()]

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):      # the server's own noise
            return

        def _resolve(self, raw: str):
            path = unquote(raw.split("?")[0].split("#")[0])
            if path in ("/", "/index.html"):
                return project_dir / "index.html"
            if path == "/jarvis-bridge.js":
                return static / "jarvis-bridge.js"
            if path.startswith("/vendor/"):
                name = path[len("/vendor/"):]
                target = static / "vendor" / name
            else:
                name = path.lstrip("/")
                target = project_dir / name
            if not _SAFE_NAME.match(name):
                return None
            try:
                resolved = target.resolve()
            except OSError:
                return None
            for root in roots:
                if str(resolved).startswith(str(root)):
                    return resolved
            return None

        def do_GET(self):
            target = self._resolve(self.path)
            if target is None or not target.is_file():
                self.send_error(404, "not found")
                return
            try:
                body = target.read_bytes()
            except OSError:
                self.send_error(500, "unreadable")
                return
            kind = _CONTENT_TYPES.get(target.suffix.lower(), "application/octet-stream")
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_HEAD(self):
            target = self._resolve(self.path)
            if target is None or not target.is_file():
                self.send_error(404, "not found")
                return
            self.send_response(200)
            self.send_header("Content-Type",
                             _CONTENT_TYPES.get(target.suffix.lower(),
                                                "application/octet-stream"))
            self.send_header("Content-Length", str(target.stat().st_size))
            self.end_headers()

    return Handler


class Worker:
    """The whole runtime, inside one process."""

    def __init__(self, project_dir: Path, token: str,
                 width: int = 1280, height: int = 720,
                 scale: float = 1.0):
        self.project_dir = Path(project_dir)
        self.token = token
        self.width = max(320, int(width))
        self.height = max(240, int(height))
        # The display ratio of the screen the HUD is on. The page is
        # rendered at this many device pixels per CSS pixel, so the
        # picture that arrives is the picture the display shows.
        self.scale = max(1.0, min(3.0, float(scale) or 1.0))

        self._static = static_dir()
        self._events: asyncio.Queue = asyncio.Queue()
        self._frames: asyncio.Queue = asyncio.Queue(maxsize=3)
        self._control_writer = None
        self._page = None
        self._context = None
        self._browser = None
        self._pw = None
        self._cdp = None
        self._http_port = 0
        self._base_url = ""
        self._stop = False
        self._ready = False

    # -- plumbing ---------------------------------------------------------

    async def _emit(self, message: dict) -> None:
        await self._events.put(message)

    async def _pump_events(self) -> None:
        """Everything the page says goes out on the control channel."""
        while not self._stop:
            message = await self._events.get()
            writer = self._control_writer
            if writer is None:
                continue
            try:
                writer.write((json.dumps(message, default=str) + "\n").encode("utf-8"))
                await writer.drain()
            except (ConnectionError, RuntimeError):
                self._control_writer = None

    def _emit_nowait(self, message: dict) -> None:
        """Put an event on the queue without yielding.

        The handlers registered with page.on() are not awaited by
        Playwright, so an async one would never have run at all - and a
        page that failed to load would have failed silently.
        """
        try:
            self._events.put_nowait(message)
        except Exception:
            pass

    def _on_binding(self, source, message) -> None:
        """The page called window.__jarvisBridge."""
        if isinstance(message, dict):
            self._emit_nowait(message)

    def _on_console(self, message) -> None:
        try:
            text = str(message.text)
        except Exception:
            return
        if not text:
            return
        self._emit_nowait({"type": "log", "text": text,
                            "level": "console"})

    def _on_page_error(self, error) -> None:
        self._emit_nowait({"type": "error", "text": str(error)})

    def _on_request_failed(self, request) -> None:
        url = getattr(request, "url", "")
        if url and url.startswith(self._base_url):
            return
        self._emit_nowait({
            "type": "log",
            "text": "blocked an outside request: " + str(url),
            "level": "warn",
        })

    async def _route(self, route, request) -> None:
        """Nothing leaves the machine. The browser enforces it, not the page."""
        url = getattr(request, "url", "")
        if url.startswith(self._base_url):
            try:
                await route.continue_()
            except Exception:
                pass
            return
        try:
            await route.abort()
        except Exception:
            pass

    def _on_screencast_frame(self, params: dict) -> None:
        data = params.get("data")
        session = params.get("sessionId")
        if session is not None and self._cdp is not None:
            asyncio.ensure_future(self._ack_frame(session))
        if not data:
            return
        try:
            payload = base64.b64decode(data)
        except Exception:
            return
        try:
            self._frames.put_nowait(payload)
        except asyncio.QueueFull:
            # The host is behind. The newest picture is the one that matters,
            # so the oldest one goes.
            try:
                self._frames.get_nowait()
                self._frames.put_nowait(payload)
            except Exception:
                pass

    async def _ack_frame(self, session_id) -> None:
        try:
            await self._cdp.send("Page.screencastFrameAck", {"sessionId": session_id})
        except Exception:
            pass

    # -- the browser ------------------------------------------------------

    async def _launch(self) -> None:
        from playwright.async_api import async_playwright

        self._pw = await async_playwright().start()
        self._browser = await self._launch_browser()
        self._context = await self._browser.new_context(
            viewport={"width": self.width, "height": self.height},
            device_scale_factor=self.scale,
        )
        await self._context.route("**/*", self._route)
        self._page = await self._context.new_page()
        await self._page.expose_binding("__jarvisBridge", self._on_binding)
        self._page.on("console", self._on_console)
        self._page.on("pageerror", self._on_page_error)
        self._page.on("requestfailed", self._on_request_failed)

        try:
            await self._page.goto(self._base_url + "index.html",
                                  wait_until="load", timeout=25_000)
        except Exception as exc:
            await self._emit({"type": "error",
                              "text": "the page did not load: " + str(exc)})

        renderer = await self._probe_webgl()
        await self._emit({"type": "log",
                          "text": "renderer: " + renderer, "level": "info"})

        try:
            self._cdp = await self._context.new_cdp_session(self._page)
            self._cdp.on("Page.screencastFrame", self._on_screencast_frame)
            await self._start_screencast()
        except Exception as exc:
            await self._emit({"type": "error",
                              "text": "could not start the picture stream: " + str(exc)})

        self._ready = True
        await self._emit({"type": "status", "state": "running",
                          "renderer": renderer})

    async def _launch_browser(self):
        """Start Chromium on the real GPU, or on software if it refuses."""
        try:
            return await self._pw.chromium.launch(
                headless=True,
                args=_CHROME_ARGS,
                chromium_sandbox=False,
            )
        except Exception as exc:
            await self._emit({
                "type": "log",
                "text": "the graphics driver refused the GPU (" + str(exc)
                        + "); falling back to software rendering",
                "level": "warn",
            })
            return await self._pw.chromium.launch(
                headless=True,
                args=_CHROME_ARGS + _SOFTWARE_ARGS,
                chromium_sandbox=False,
            )

    async def _forward_input(self, message: dict) -> None:
        """Move the page's own pointer, so a 3D scene can be turned."""
        if self._page is None:
            return
        event = str(message.get("event") or "")
        x = float(message.get("x") or 0)
        y = float(message.get("y") or 0)
        button = str(message.get("button") or "left")
        delta = int(message.get("delta") or 0)
        key = str(message.get("key") or "")
        try:
            if event == "move":
                await self._page.mouse.move(x, y)
            elif event == "down":
                await self._page.mouse.move(x, y)
                await self._page.mouse.down(button=button)
            elif event == "up":
                await self._page.mouse.move(x, y)
                await self._page.mouse.up(button=button)
            elif event == "wheel":
                await self._page.mouse.move(x, y)
                await self._page.mouse.wheel(0, delta)
            elif event == "key" and key:
                await self._page.keyboard.press(key)
        except Exception as exc:
            await self._emit({"type": "error",
                              "text": "input failed: " + str(exc)})

    async def _probe_webgl(self) -> str:
        try:
            result = await self._page.evaluate(
                """() => {
                    const c = document.createElement('canvas');
                    const gl = c.getContext('webgl2') || c.getContext('webgl');
                    if (!gl) { return 'no WebGL'; }
                    const ext = gl.getExtension('WEBGL_debug_renderer_info');
                    const name = ext ? gl.getParameter(ext.UNMASKED_RENDERER_WEBGL)
                                     : gl.getParameter(gl.RENDERER);
                    return String(name || 'WebGL');
                }"""
            )
            return str(result)
        except Exception:
            return "unknown"

    async def _start_screencast(self) -> None:
        await self._cdp.send("Page.startScreencast", {
            "format": "jpeg",
            "quality": _QUALITY,
            # Device pixels, not CSS pixels: a capture smaller than the
            # display is the blur this milestone is about.
            "maxWidth": int(self.width * self.scale),
            "maxHeight": int(self.height * self.scale),
            "everyNthFrame": _EVERY_NTH_FRAME,
        })

    async def _apply_size(self, width: int, height: int) -> None:
        self.width = max(320, int(width))
        self.height = max(240, int(height))
        if self._page is None:
            return
        try:
            await self._page.set_viewport_size(
                {"width": self.width, "height": self.height})
        except Exception:
            pass
        if self._cdp is not None:
            try:
                await self._start_screencast()
            except Exception:
                pass

    async def _dispatch(self, name: str, args: dict) -> None:
        if self._page is None:
            await self._emit({"type": "error",
                              "text": "the page is not up yet"})
            return
        try:
            await self._page.evaluate(
                "(pair) => window.jarvis._dispatch(pair[0], pair[1])",
                [str(name), dict(args or {})],
            )
        except Exception as exc:
            await self._emit({"type": "error",
                              "text": "command " + str(name) + " failed: " + str(exc)})

    async def _reload(self) -> None:
        if self._page is None:
            return
        try:
            await self._page.reload(wait_until="load", timeout=25_000)
            await self._emit({"type": "status", "state": "running"})
        except Exception as exc:
            await self._emit({"type": "error",
                              "text": "the page did not reload: " + str(exc)})

    # -- sockets ----------------------------------------------------------

    async def _handle(self, message: dict) -> None:
        kind = str(message.get("type") or "")
        if kind == "command":
            await self._dispatch(str(message.get("name") or ""),
                                 message.get("args") or {})
        elif kind == "input":
            await self._forward_input(message)
        elif kind == "resize":
            await self._apply_size(int(message.get("width") or 1280),
                                    int(message.get("height") or 720))
        elif kind == "reload":
            await self._reload()
        elif kind == "ping":
            await self._emit({"type": "pong"})
        elif kind == "stop":
            self._stop = True

    async def _serve_control(self, reader, writer) -> None:
        self._control_writer = writer
        await self._emit({"type": "status", "state": "connected"})
        greeted = False
        try:
            while not self._stop:
                line = await reader.readline()
                if not line:
                    break
                try:
                    message = json.loads(line.decode("utf-8", "replace"))
                except ValueError:
                    continue
                if not isinstance(message, dict):
                    continue
                if not greeted:
                    greeted = True
                    if (message.get("type") != "hello"
                            or message.get("token") != self.token):
                        await self._emit({
                            "type": "error",
                            "text": "the host did not introduce itself"})
                        break
                    continue
                await self._handle(message)
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            self._control_writer = None
            if not self._stop:
                await self._emit({"type": "status", "state": "disconnected"})

    async def _serve_frames(self, reader, writer) -> None:
        try:
            while not self._stop:
                payload = await self._frames.get()
                if payload is None:
                    break
                writer.write(encode_frame(payload))
                await writer.drain()
        except (ConnectionError, asyncio.CancelledError):
            pass

    # -- lifecycle --------------------------------------------------------

    async def run(self) -> int:
        handler = _make_handler(self.project_dir, self._static)
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        server.daemon_threads = True
        self._http_port = server.server_address[1]
        self._base_url = "http://127.0.0.1:" + str(self._http_port) + "/"
        threading.Thread(target=server.serve_forever, daemon=True,
                         name="vis-http").start()

        control = await asyncio.start_server(self._serve_control, "127.0.0.1", 0)
        frames = await asyncio.start_server(self._serve_frames, "127.0.0.1", 0)
        control_port = control.sockets[0].getsockname()[1]
        frame_port = frames.sockets[0].getsockname()[1]

        handshake = {
            "type": "handshake",
            "control_port": control_port,
            "frame_port": frame_port,
            "token": self.token,
            "http_port": self._http_port,
            "width": self.width,
            "height": self.height,
            "scale": self.scale,
        }
        _log(json.dumps(handshake))

        pump = asyncio.ensure_future(self._pump_events())
        try:
            await self._launch()
        except Exception as exc:
            _log("the browser did not start: " + str(exc))
            await self._emit({"type": "error", "text": "the browser did not start: "
                              + str(exc)})

        stop_wait = asyncio.ensure_future(self._wait_for_stop())
        try:
            await stop_wait
        finally:
            self._stop = True
            pump.cancel()
            control.close()
            frames.close()
            server.shutdown()
            try:
                if self._browser is not None:
                    await self._browser.close()
            except Exception:
                pass
            try:
                if self._pw is not None:
                    await self._pw.stop()
            except Exception:
                pass
        return 0

    async def _wait_for_stop(self) -> None:
        while not self._stop:
            await asyncio.sleep(0.2)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="The visualization runtime")
    parser.add_argument("--project", required=True)
    parser.add_argument("--token", default="")
    parser.add_argument("--width", type=int, default=1280)
    parser.add_argument("--height", type=int, default=720)
    parser.add_argument("--scale", type=float, default=1.0)
    args = parser.parse_args(argv)

    folder = Path(args.project).resolve()
    if not folder.is_dir():
        _log("the project folder is missing: " + str(folder))
        return 2
    worker = Worker(folder, str(args.token), args.width, args.height,
                    args.scale)
    try:
        return asyncio.run(worker.run())
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main())
