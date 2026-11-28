"""Browser camera protocol (``docs/camera_protocol.md``): binary JPEG frames plus JSON control.

The TypeScript codec is ``frontend/src/camera/protocol.ts``; both are checked against
``data/fixtures/camera_frame_vector.json``.
"""

from __future__ import annotations

import json
import struct
from dataclasses import dataclass
from typing import Any

CAMERA_PROTOCOL_VERSION = 1
KIND_JPEG = 1
HEADER = struct.Struct("<BBHId")  # version, kind, reserved, seq, capture time (ms)
HEADER_BYTES = HEADER.size  # 16
MAX_FRAME_BYTES = 512 * 1024
MIN_FPS, MAX_FPS = 0.5, 15.0


class CameraProtocolError(ValueError):
    """A malformed message."""


@dataclass(frozen=True)
class CameraFrame:
    """One binary frame."""

    seq: int
    capture_ms: float
    jpeg: bytes


def encode_camera_frame(seq: int, capture_ms: float, jpeg: bytes) -> bytes:
    """Header + JPEG payload."""
    return HEADER.pack(CAMERA_PROTOCOL_VERSION, KIND_JPEG, 0, seq & 0xFFFFFFFF, capture_ms) + jpeg


def decode_camera_frame(data: bytes) -> CameraFrame:
    """Parse a binary frame."""
    if len(data) < HEADER_BYTES:
        raise CameraProtocolError("frame shorter than the 16-byte header")
    if len(data) > MAX_FRAME_BYTES:
        raise CameraProtocolError(f"frame larger than {MAX_FRAME_BYTES} bytes")
    version, kind, _reserved, seq, ms = HEADER.unpack_from(data)
    if version != CAMERA_PROTOCOL_VERSION:
        raise CameraProtocolError(f"unsupported camera protocol version {version}")
    if kind != KIND_JPEG:
        raise CameraProtocolError(f"unknown frame kind {kind}")
    payload = data[HEADER_BYTES:]
    if not payload.startswith(b"\xff\xd8"):
        raise CameraProtocolError("payload is not a JPEG")
    return CameraFrame(seq, ms, payload)


@dataclass(frozen=True)
class CameraHello:
    """First message from the browser."""

    protocol: int
    width: int
    height: int
    fps: float


def parse_camera_hello(text: str) -> CameraHello:
    """Parse the hello message."""
    try:
        d = json.loads(text)
    except ValueError as e:
        raise CameraProtocolError("not JSON") from e
    if not isinstance(d, dict) or d.get("type") != "hello":
        raise CameraProtocolError("expected a hello message")
    try:
        h = CameraHello(int(d["protocol"]), int(d["width"]), int(d["height"]), float(d["fps"]))
    except (KeyError, TypeError, ValueError) as e:
        raise CameraProtocolError(f"bad hello: {e}") from e
    if h.protocol != CAMERA_PROTOCOL_VERSION:
        raise CameraProtocolError(f"need camera protocol {CAMERA_PROTOCOL_VERSION}")
    return h


def camera_message(type_: str, **fields: Any) -> str:
    """A server -> browser JSON message."""
    return json.dumps({"type": type_, **fields}, separators=(",", ":"))


def clamp_fps(fps: float) -> float:
    """Keep requested rates in the supported range."""
    return max(MIN_FPS, min(MAX_FPS, fps))
