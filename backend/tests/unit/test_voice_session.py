"""VoiceSession: voice events drive the engine; engine speech reaches the speech queue."""

import asyncio
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from app.events.clock import FakeClock
from app.recipes.loader import find_recipe, load_recipe
from app.voice.audio import read_wav
from app.voice.config import VoiceSettings
from app.voice.protocol import Playback, TextInput
from app.voice.session import VoiceSession
from app.voice.stt.base import FakeSTT
from app.voice.transport import Outbox
from app.voice.tts.base import FakeTTS

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "audio"


class Wire:
    def __init__(self) -> None:
        self.json: list[dict[str, Any]] = []

    async def send_json(self, m: dict[str, Any]) -> None:
        self.json.append(m)

    async def send_bytes(self, b: bytes) -> None:
        pass

    def of(self, t: str) -> list[dict[str, Any]]:
        return [m for m in self.json if m["type"] == t]


async def make(texts: list[str] | None = None, **kw: Any) -> tuple[VoiceSession, Wire, FakeClock]:
    wire = Wire()
    out = Outbox()
    out.attach(wire.send_json, wire.send_bytes)
    clock = FakeClock()
    s = VoiceSession(
        out,
        "sid",
        load_recipe(find_recipe("chocolate_chip_cookies")),
        clock,
        FakeSTT(texts or []),
        FakeTTS(),
        VoiceSettings(),
        **kw,
    )
    await s.on_attach(False)
    await settle(s)
    return s, wire, clock


async def settle(s: VoiceSession) -> None:
    for _ in range(5):
        await s.drain()
        for _ in range(20):
            await asyncio.sleep(0)


async def finish_speech(s: VoiceSession, wire: Wire) -> None:
    """Simulated browser: acknowledge every sentence until the queue is empty."""
    for _ in range(50):
        await settle(s)
        speaks = wire.of("speak")
        if not s.speech.speaking:
            return
        await s.on_message(Playback(event="ended", utt_id=speaks[-1]["utt_id"]))


async def test_session_starts_and_speaks_first_step() -> None:
    s, wire, _ = await make()
    await finish_speech(s, wire)
    assert wire.of("step")[0]["order"] == 1
    assert wire.of("speak")[0]["text"].startswith("Let's start by preheating the oven")
    assert s.runtime.state.status.value == "running"


async def test_typed_commands_drive_the_engine_and_speech() -> None:
    s, wire, _ = await make()
    await finish_speech(s, wire)
    await s.on_message(TextInput(text="done"))
    await finish_speech(s, wire)
    assert s.runtime.state.step.id == "butter"
    await s.on_message(TextInput(text="repeat that"))
    await finish_speech(s, wire)
    spoken = [m["text"] for m in wire.of("speak")]
    assert spoken.count("Add 227 grams of softened butter.") == 2  # repeat is verbatim
    await s.on_message(TextInput(text="how much time is left"))
    await finish_speech(s, wire)
    assert any(t.startswith("Oven preheat:") for t in [m["text"] for m in wire.of("speak")])
    await s.on_message(TextInput(text="louder"))
    await finish_speech(s, wire)
    assert wire.of("volume")[-1]["gain"] == 1.25


async def test_audio_commands_via_stt() -> None:
    s, wire, clock = await make(["Done."])
    await finish_speech(s, wire)
    x, _ = read_wav(FIX / "done.wav")
    for i in range(0, len(x) - 319, 320):
        clock.advance(0.02)
        await s.on_audio(x[i : i + 320], clock.monotonic(), False)
    await finish_speech(s, wire)
    assert s.runtime.state.step.id == "butter"


async def test_no_audio_written_without_session_recording(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import wave

    def no_write(*a: Any, **k: Any) -> Any:
        if len(a) > 1 and "w" in str(a[1]):
            raise AssertionError("audio must not be written to disk")
        return real_open(*a, **k)

    real_open = wave.open
    monkeypatch.setattr(wave, "open", no_write)
    s, wire, clock = await make(["Done."], recording_dir=tmp_path)
    x, _ = read_wav(FIX / "done.wav")
    for i in range(0, len(x) - 319, 320):
        clock.advance(0.02)
        await s.on_audio(x[i : i + 320], clock.monotonic(), False)
    await finish_speech(s, wire)
    assert list(tmp_path.rglob("*")) == []


async def test_session_recording_when_enabled(tmp_path: Path) -> None:
    wire = Wire()
    out = Outbox()
    out.attach(wire.send_json, wire.send_bytes)
    clock = FakeClock()
    s = VoiceSession(
        out, "rec", load_recipe(find_recipe("pancakes")), clock, FakeSTT(["Done."]), FakeTTS(),
        VoiceSettings(session_recording=True), recording_dir=tmp_path,
    )  # fmt: skip
    await s.on_attach(False)
    x, _ = read_wav(FIX / "done.wav")
    for i in range(0, len(x) - 319, 320):
        clock.advance(0.02)
        await s.on_audio(x[i : i + 320], clock.monotonic(), False)
    await settle(s)
    assert len(list((tmp_path / "rec").glob("utt_*.wav"))) == 1
    assert np.isfinite(read_wav(next((tmp_path / "rec").glob("*.wav")))[0]).all()


async def test_session_log_written_and_replays(tmp_path: Path) -> None:
    from app.storage.replay import replay
    from app.storage.session_log import read_log

    s, wire, _ = await make(log_dir=tmp_path)
    await finish_speech(s, wire)
    await s.on_message(TextInput(text="done"))
    await finish_speech(s, wire)
    await s.close()
    log = read_log(tmp_path / "sid.jsonl")
    assert replay(log).identical
