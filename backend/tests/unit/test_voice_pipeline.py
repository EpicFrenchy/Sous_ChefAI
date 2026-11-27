from pathlib import Path
from typing import Any

import pytest

from app.events.clock import FakeClock
from app.voice.audio import read_wav
from app.voice.config import VoiceSettings
from app.voice.endpointer import Utterance
from app.voice.pipeline import VoicePipeline
from app.voice.transport import Outbox

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "audio"


class Wire:
    def __init__(self) -> None:
        self.json: list[dict[str, Any]] = []

    async def send_json(self, m: dict[str, Any]) -> None:
        self.json.append(m)

    async def send_bytes(self, b: bytes) -> None:
        pass


async def feed(p: VoicePipeline, clock: FakeClock, name: str) -> None:
    x, _ = read_wav(FIX / f"{name}.wav")
    for i in range(0, len(x) - 319, 320):
        clock.advance(0.02)
        await p.on_audio(x[i : i + 320], clock.monotonic(), False)


async def test_pipeline_emits_vad_metrics_and_utterances() -> None:
    clock = FakeClock()
    wire = Wire()
    out = Outbox()
    out.attach(wire.send_json, wire.send_bytes)
    got: list[tuple[Utterance, int]] = []

    async def on_utt(u: Utterance, n: int) -> None:
        got.append((u, n))

    p = VoicePipeline(out, clock, VoiceSettings(), on_utterance=on_utt)
    await feed(p, clock, "long_pause")
    types = [m["type"] for m in wire.json]
    assert "level" in types
    vad = [m["speaking"] for m in wire.json if m["type"] == "vad"]
    assert vad == [True, False, True, False]
    metrics = [m for m in wire.json if m["type"] == "metrics"]
    assert [m["utt"] for m in metrics] == [1, 2]
    assert all(450 <= m["ms"] <= 560 for m in metrics)
    assert [n for _, n in got] == [1, 2]
    rec = p.records[0].as_dict()
    assert rec["reason"] == "silence" and rec["duration_ms"] > 200


def test_settings_from_env() -> None:
    s = VoiceSettings.from_env(
        {"VOICE_END_SILENCE_MS": "400", "VOICE_VAD": "webrtc", "SESSION_RECORDING": "true"}
    )
    assert s.end_silence_ms == 400 and s.vad == "webrtc" and s.session_recording is True
    assert s.endpoint_config().end_silence_ms == 400
    with pytest.raises(ValueError):
        VoiceSettings.from_env({"VOICE_VAD": "magic"})
