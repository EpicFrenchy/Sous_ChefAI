import struct

import pytest

from app.voice.protocol import (
    FRAME_BYTES,
    FrameFlags,
    FrameKind,
    Hello,
    Playback,
    ProtocolError,
    Settings,
    decode_frame,
    encode_frame,
    parse_client_message,
    seq_gap,
)

# Same vector as frontend/src/voice/protocol.test.ts.
VECTOR = "0102000004030201d0c0b0a00100ffffff7f0080"


def test_shared_vector() -> None:
    b = encode_frame(
        FrameKind.MIC_PCM,
        0x01020304,
        0xA0B0C0D0,
        struct.pack("<4h", 1, -1, 32767, -32768),
        FrameFlags.MUTED,
    )
    assert b.hex() == VECTOR


def test_roundtrip_and_validation() -> None:
    payload = bytes(FRAME_BYTES)
    f = decode_frame(encode_frame(FrameKind.MIC_PCM, 2**32 + 3, 7, payload))
    assert (f.kind, f.seq, f.ref, f.payload) == (FrameKind.MIC_PCM, 3, 7, payload)
    tts = decode_frame(encode_frame(FrameKind.TTS_PCM, 1, 9, b"\x00\x00" * 5, FrameFlags.LAST))
    assert tts.flags & FrameFlags.LAST
    with pytest.raises(ProtocolError, match="too short"):
        decode_frame(b"\x01")
    with pytest.raises(ProtocolError, match="unknown frame kind"):
        decode_frame(bytes([9]) + bytes(11))
    with pytest.raises(ProtocolError, match="must be 640"):
        decode_frame(encode_frame(FrameKind.MIC_PCM, 0, 0, bytes(100)))
    with pytest.raises(ProtocolError, match="whole 16-bit"):
        decode_frame(encode_frame(FrameKind.TTS_PCM, 0, 0, bytes(3)))


@pytest.mark.parametrize(
    ("prev", "seq", "gap"),
    [
        (None, 5, 0),
        (4, 5, 0),
        (4, 7, 2),
        (5, 5, -1),
        (5, 3, -1),
        (2**32 - 1, 0, 0),
        (2**32 - 2, 1, 2),
    ],
)
def test_seq_gap(prev: int | None, seq: int, gap: int) -> None:
    assert seq_gap(prev, seq) == gap


def test_parse_client_messages() -> None:
    assert isinstance(parse_client_message('{"type":"hello","session_id":null}'), Hello)
    p = parse_client_message('{"type":"playback","event":"started","utt_id":3,"t":1}')
    assert isinstance(p, Playback) and p.utt_id == 3
    s = parse_client_message('{"type":"settings","duplex":"half","extra":1}')
    assert isinstance(s, Settings) and s.duplex == "half"
    for bad in [
        "nope",
        '{"type":"wat"}',
        '{"type":"playback","event":"exploded","utt_id":1}',
        '{"type":"settings","rate":9}',
    ]:
        with pytest.raises(ProtocolError):
            parse_client_message(bad)
