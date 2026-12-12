"""The wire protocol between JARVIS and a visualization runtime.

Two channels, both on the loopback interface:

  control  newline-delimited JSON, both ways. Commands go down, events come
           up: ready, log, error, state, metrics.
  frames   length-prefixed JPEG. A separate binary channel keeps the picture
           data off the JSON path - base64 would add a third again to every
           frame, and the whole point of a live surface is that it keeps up.

The runtime is given a random port and a token at startup and prints them on
its first line of output. The token travels in every message on both
channels, so another process on the same machine cannot drive the runtime by
guessing a port.
"""
from __future__ import annotations

import json
import struct
from dataclasses import dataclass, field


FRAME_MAGIC = b"JVR1"
FRAME_HEADER = struct.Struct("!4sI")     # magic + payload length


class CommandError(RuntimeError):
    """The runtime refused a command, or the command itself was wrong."""


class RuntimeError_(RuntimeError):
    """The runtime process failed, died, or could not be started."""


def encode_frame(payload: bytes) -> bytes:
    """One picture: magic, length, then the bytes."""
    return FRAME_MAGIC + struct.pack("!I", len(payload)) + payload


def read_frame(buffer: bytearray) -> bytes | None:
    """Pull one picture out of a buffer, or None if it is not all here yet."""
    if len(buffer) < FRAME_HEADER.size:
        return None
    magic, size = FRAME_HEADER.unpack(bytes(buffer[:FRAME_HEADER.size]))
    if magic != FRAME_MAGIC:
        raise ValueError("frame channel has the wrong magic")
    end = FRAME_HEADER.size + size
    if len(buffer) < end:
        return None
    payload = bytes(buffer[FRAME_HEADER.size:end])
    del buffer[:end]
    return payload


# ── control messages ───────────────────────────────────────────────────────

def encode_message(message: dict) -> bytes:
    """One JSON line, newline terminated."""
    return (json.dumps(message, separators=(",", ":"), default=str) + "\n").encode("utf-8")


def decode_message(line: bytes) -> dict:
    """One JSON line into a dict. Raises ValueError on anything malformed."""
    text = line.decode("utf-8", "replace").strip()
    if not text:
        raise ValueError("empty control message")
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("a control message must be an object")
    return data


@dataclass
class Command:
    """A request for the running visualization."""

    name: str
    args: dict = field(default_factory=dict)

    def to_message(self) -> dict:
        return {"type": "command", "name": self.name, "args": dict(self.args)}


# The command vocabulary every generated project is asked to implement. The
# generator is told about it, so the code it writes always answers these and
# JARVIS can drive a scene it has never seen before.
COMMAND_VOCABULARY: dict[str, str] = {
    "rotate": "Turn the model. args: {axis: 'x'|'y'|'z', delta: degrees}",
    "orbit": "Move the camera around the model. args: {yaw: degrees, pitch: degrees}",
    "zoom": "Move the camera closer or further. args: {delta: number}",
    "resetCamera": "Put the camera back where it started. args: {}",
    "focus": "Frame one named part. args: {id: string}",
    "isolate": "Show one part alone and hide the rest. args: {id: string}",
    "showAll": "Show every part again. args: {}",
    "setOpacity": "Make a part see-through. args: {id: string, value: 0..1}",
    "highlight": "Draw attention to one part. args: {id: string, on: bool}",
    "setLabel": "Change the text on a part. args: {id: string, text: string}",
    "setLabels": "Show or hide every label. args: {visible: bool}",
    "setParam": "Move a slider. args: {name: string, value: number}",
    "setParams": "Move several sliders at once. args: {values: {name: number}}",
    "step": "Advance the simulation by hand. args: {dt: seconds}",
    "play": "Start the simulation. args: {}",
    "pause": "Stop the simulation. args: {}",
    "toggleField": "Turn a vector field on or off. args: {name: string, on: bool}",
    "setCamera": "Place the camera exactly. args: {position: [x,y,z], target: [x,y,z]}",
    "compare": "Put another configuration beside this one. args: {id: string}",
    "explode": "Pull the assembly apart. args: {factor: 0..1}",
    "section": "Cut the model open. args: {on: bool, axis: 'x'|'y'|'z', position: number}",
    "select": "Select one part. args: {id: string}",
    "setVisible": "Show or hide one part. args: {id: string, visible: bool}",
    "quality": "Rendering quality. args: {preset: 'low'|'medium'|'high'}",
    "measure": "The measurement tool. args: {on: bool, from: [x,y,z], to: [x,y,z]}",
    "reset": "Put the scene, the camera and the view back. args: {}",
}

# The shape a generated project reports back: what is in the scene, what the
# simulation is doing, and what its sliders are set to.
STATE_SCHEMA = {
    "scene": "list of {id, name, kind, visible, opacity}",
    "telemetry": "list of {name, value, unit}",
    "params": "object of slider name -> value",
    "status": "free text, one line",
    "camera": "optional {position: [x,y,z], target: [x,y,z]} - the view, so it can be put back",
    "hierarchy": "optional - the parts as a tree of {id, name, kind, children}",
    "metrics": "optional {fps, drawCalls, triangles, geometries, textures, quality, pixelRatio}",
    "quality": "optional - the rendering preset in use",
    "explode": "optional - 0..1, how far apart the assembly is",
    "section": "optional {enabled, axis}",
    "selection": "optional - the id of the selected part",
}
