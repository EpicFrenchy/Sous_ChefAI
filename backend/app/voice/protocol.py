"""Voice WebSocket protocol v1: binary frame codec and JSON message models.

Spec: docs/voice_protocol.md. Mirrored by frontend/src/voice/protocol.ts; both are tested
against the same vectors (tests/unit/test_voice_protocol.py and protocol.test.ts).
"""

from __future__ import annotations

import struct
from dataclasses import dataclass
from enum import IntEnum, IntFlag
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

PROTOCOL_VERSION = 1
MIC_SAMPLE_RATE = 16_000
FRAME_SAMPLES = 320  # 20 ms at 16 kHz
FRAME_BYTES = FRAME_SAMPLES * 2
HEADER = struct.Struct("<BBHII")
HEADER_BYTES = HEADER.size  # 12
KEEPALIVE_S = 10.0
DEAD_AFTER_S = 30.0
RESUME_TTL_S = 60.0
U32 = 2**32


class FrameKind(IntEnum):
    """Binary frame kind."""

    MIC_PCM = 1
    TTS_PCM = 2


class FrameFlags(IntFlag):
    """Binary frame flags."""

    NONE = 0
    LAST = 1
    MUTED = 2


class ProtocolError(ValueError):
    """A malformed frame or message."""


@dataclass(frozen=True)
class Frame:
    """A decoded binary frame."""

    kind: FrameKind
    flags: FrameFlags
    seq: int
    ref: int
    payload: bytes


def encode_frame(
    kind: FrameKind, seq: int, ref: int, payload: bytes, flags: FrameFlags = FrameFlags.NONE
) -> bytes:
    """Encode a binary frame."""
    return HEADER.pack(int(kind), int(flags), 0, seq % U32, ref % U32) + payload


def decode_frame(data: bytes) -> Frame:
    """Decode a binary frame; validates kind and MIC frame size."""
    if len(data) < HEADER_BYTES:
        raise ProtocolError(f"frame too short ({len(data)} bytes)")
    kind, flags, _reserved, seq, ref = HEADER.unpack_from(data)
    try:
        k = FrameKind(kind)
    except ValueError as e:
        raise ProtocolError(f"unknown frame kind {kind}") from e
    payload = data[HEADER_BYTES:]
    if k is FrameKind.MIC_PCM and len(payload) != FRAME_BYTES:
        raise ProtocolError(f"mic frame must be {FRAME_BYTES} bytes, got {len(payload)}")
    if len(payload) % 2:
        raise ProtocolError("PCM payload must be whole 16-bit samples")
    return Frame(k, FrameFlags(flags), seq, ref, payload)


def seq_gap(prev: int | None, seq: int) -> int:
    """Frames missing between ``prev`` and ``seq`` (wrap-aware); -1 means duplicate/old."""
    if prev is None:
        return 0
    d = (seq - prev) % U32
    if d == 0 or d > U32 // 2:
        return -1
    return d - 1


# --- JSON messages ----------------------------------------------------------------------


class _Msg(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class Hello(_Msg):
    """Client hello / resume."""

    type: Literal["hello"] = "hello"
    protocol: int = PROTOCOL_VERSION
    session_id: str | None = None
    sample_rate: int = MIC_SAMPLE_RATE
    frame_samples: int = FRAME_SAMPLES
    client: str = ""


class Ping(_Msg):
    """Keepalive ping."""

    type: Literal["ping"] = "ping"
    t: float = 0


class Pong(_Msg):
    """Keepalive pong."""

    type: Literal["pong"] = "pong"
    t: float = 0


class Playback(_Msg):
    """Browser playback state report."""

    type: Literal["playback"] = "playback"
    event: Literal["started", "ended", "interrupted"]
    utt_id: int
    t: float = 0


class Ptt(_Msg):
    """Push-to-talk button state."""

    type: Literal["ptt"] = "ptt"
    pressed: bool


class Settings(_Msg):
    """Settings change (all optional)."""

    type: Literal["settings"] = "settings"
    duplex: Literal["full", "half"] | None = None
    ptt: bool | None = None
    verbosity: Literal["terse", "normal", "detailed"] | None = None
    voice: str | None = None
    rate: float | None = Field(default=None, gt=0.3, lt=3.0)
    volume: float | None = Field(default=None, ge=0.0, le=2.0)


class TextInput(_Msg):
    """Typed utterance (debug)."""

    type: Literal["text"] = "text"
    text: str


class SelfTest(_Msg):
    """Echo self-test request."""

    type: Literal["selftest"] = "selftest"
    action: Literal["start"] = "start"


ClientMessage = Annotated[
    Hello | Ping | Pong | Playback | Ptt | Settings | TextInput | SelfTest,
    Field(discriminator="type"),
]
_CLIENT: TypeAdapter[ClientMessage] = TypeAdapter(ClientMessage)


def parse_client_message(text: str) -> ClientMessage:
    """Parse a client JSON message or raise ProtocolError."""
    try:
        return _CLIENT.validate_json(text)
    except ValidationError as e:
        raise ProtocolError(f"bad message: {e.errors()[0]['msg']}") from e


def server_message(type_: str, **fields: Any) -> dict[str, Any]:
    """Build a server JSON message (kept as plain dicts: many small, open-ended types)."""
    return {"type": type_, **fields}
