import json
from typing import Any

import numpy as np

from app.events.clock import FakeClock
from app.voice.audio import F32, float_to_pcm16
from app.voice.protocol import (
    FRAME_SAMPLES,
    ClientMessage,
    FrameFlags,
    FrameKind,
    decode_frame,
    encode_frame,
)
from app.voice.transport import (
    LevelOnlyConsumer,
    Outbox,
    VoiceConnectionHandler,
    VoiceSessionRegistry,
)


class RecordingConsumer:
    def __init__(self, outbox: Outbox) -> None:
        self.outbox = outbox
        self.audio: list[tuple[float, bool]] = []
        self.messages: list[ClientMessage] = []
        self.attached: list[bool] = []
        self.closed = False

    async def on_audio(self, samples: F32, t: float, muted: bool) -> None:
        self.audio.append((float(np.abs(samples).max()), muted))

    async def on_message(self, msg: ClientMessage) -> None:
        self.messages.append(msg)

    async def on_attach(self, resumed: bool) -> None:
        self.attached.append(resumed)

    async def close(self) -> None:
        self.closed = True


class Wire:
    def __init__(self) -> None:
        self.json: list[dict[str, Any]] = []
        self.bytes: list[bytes] = []

    async def send_json(self, m: dict[str, Any]) -> None:
        self.json.append(m)

    async def send_bytes(self, b: bytes) -> None:
        self.bytes.append(b)

    def types(self) -> list[str]:
        return [m["type"] for m in self.json]


def make() -> tuple[FakeClock, VoiceSessionRegistry, dict[str, RecordingConsumer]]:
    clock = FakeClock()
    consumers: dict[str, RecordingConsumer] = {}

    def factory(outbox: Outbox, sid: str, options: dict[str, str]) -> RecordingConsumer:
        consumers[sid] = RecordingConsumer(outbox)
        return consumers[sid]

    return clock, VoiceSessionRegistry(clock, factory, ttl_s=60), consumers


def hello(sid: str | None = None, **kw: Any) -> str:
    return json.dumps({"type": "hello", "session_id": sid, **kw})


def mic(seq: int, value: float = 0.5) -> bytes:
    return encode_frame(FrameKind.MIC_PCM, seq, 0, float_to_pcm16(np.full(FRAME_SAMPLES, value)))


async def test_hello_welcome_and_audio() -> None:
    _, reg, consumers = make()
    wire = Wire()
    h = VoiceConnectionHandler(reg, wire.send_json, wire.send_bytes)
    assert await h.on_text(hello())
    w = wire.json[0]
    assert w["type"] == "welcome" and w["resumed"] is False and w["frame_samples"] == 320
    c = consumers[w["session_id"]]
    assert c.attached == [False]
    assert await h.on_bytes(mic(0))
    assert await h.on_bytes(mic(1))
    assert len(c.audio) == 2 and c.audio[0][0] > 0.49


async def test_rejects_audio_before_hello_and_bad_format() -> None:
    _, reg, _ = make()
    wire = Wire()
    h = VoiceConnectionHandler(reg, wire.send_json, wire.send_bytes)
    assert not await h.on_bytes(mic(0))
    assert wire.json[-1]["code"] == "no_hello"
    assert not await h.on_text(hello(sample_rate=48000))
    assert wire.json[-1]["code"] == "bad_audio_format"
    assert await h.on_text("garbage")  # non-fatal
    assert wire.json[-1]["code"] == "bad_message"
    assert await h.on_text(hello())
    assert not await h.on_bytes(encode_frame(FrameKind.MIC_PCM, 0, 0, bytes(10)))
    assert wire.json[-1]["fatal"] is True


async def test_dedupe_and_gap_fill() -> None:
    _, reg, consumers = make()
    wire = Wire()
    h = VoiceConnectionHandler(reg, wire.send_json, wire.send_bytes)
    await h.on_text(hello())
    c = consumers[wire.json[0]["session_id"]]
    await h.on_bytes(mic(0))
    await h.on_bytes(mic(0))  # duplicate
    await h.on_bytes(mic(4))  # frames 1-3 lost
    assert [a for a in c.audio] == [
        (0.5, False),
        (0.0, True),
        (0.0, True),
        (0.0, True),
        (0.5, False),
    ]
    assert h.session is not None and h.session.duplicates == 1 and h.session.gaps == 3


async def test_muted_flag_and_messages() -> None:
    _, reg, consumers = make()
    wire = Wire()
    h = VoiceConnectionHandler(reg, wire.send_json, wire.send_bytes)
    await h.on_text(hello())
    c = consumers[wire.json[0]["session_id"]]
    await h.on_bytes(encode_frame(FrameKind.MIC_PCM, 0, 0, bytes(640), FrameFlags.MUTED))
    assert c.audio[0][1] is True
    await h.on_text(json.dumps({"type": "ping", "t": 5}))
    assert wire.json[-1] == {"type": "pong", "t": 5}
    await h.on_text(json.dumps({"type": "ptt", "pressed": True}))
    assert c.messages[0].type == "ptt"


async def test_resume_within_ttl_replays_kept_messages() -> None:
    clock, reg, consumers = make()
    w1 = Wire()
    h1 = VoiceConnectionHandler(reg, w1.send_json, w1.send_bytes)
    await h1.on_text(hello())
    sid = w1.json[0]["session_id"]
    c = consumers[sid]
    h1.detach()
    await c.outbox.json({"type": "speak", "text": "Oven timer is done!"}, keep=True)
    await c.outbox.json({"type": "level"})  # dropped while detached
    await c.outbox.audio(1, b"\x00\x00", last=True)  # dropped
    clock.advance(30)
    w2 = Wire()
    h2 = VoiceConnectionHandler(reg, w2.send_json, w2.send_bytes)
    await h2.on_text(hello(sid))
    assert w2.json[0]["resumed"] is True and w2.json[0]["session_id"] == sid
    assert w2.types() == ["welcome", "speak"]
    assert c.attached == [False, True]
    await c.outbox.audio(7, b"\x01\x00", last=True)
    f = decode_frame(w2.bytes[0])
    assert f.kind is FrameKind.TTS_PCM and f.ref == 7 and f.flags & FrameFlags.LAST


async def test_expired_session_starts_fresh() -> None:
    clock, reg, consumers = make()
    w1 = Wire()
    h1 = VoiceConnectionHandler(reg, w1.send_json, w1.send_bytes)
    await h1.on_text(hello())
    sid = w1.json[0]["session_id"]
    h1.detach()
    clock.advance(61)
    assert await reg.expire() == [sid]
    assert consumers[sid].closed
    w2 = Wire()
    h2 = VoiceConnectionHandler(reg, w2.send_json, w2.send_bytes)
    await h2.on_text(hello(sid))
    assert w2.json[0]["resumed"] is False and w2.json[0]["session_id"] != sid


async def test_dead_detection() -> None:
    clock, reg, _ = make()
    wire = Wire()
    h = VoiceConnectionHandler(reg, wire.send_json, wire.send_bytes)
    await h.on_text(hello())
    clock.advance(29)
    assert not h.dead()
    clock.advance(2)
    assert h.dead()


async def test_level_only_consumer() -> None:
    clock = FakeClock()
    outbox = Outbox()
    wire = Wire()
    outbox.attach(wire.send_json, wire.send_bytes)
    c = LevelOnlyConsumer(outbox, clock)
    for k in range(20):
        await c.on_audio(np.full(FRAME_SAMPLES, 0.1, dtype=np.float32), 0.02 * (k + 1), False)
    levels = [m for m in wire.json if m["type"] == "level"]
    assert levels and abs(levels[0]["dbfs"] - (-20.0)) < 0.5
