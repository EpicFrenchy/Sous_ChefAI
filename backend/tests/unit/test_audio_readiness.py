"""Voice readiness, plain errors to the browser, fail-fast Whisper, and `make audio-check`."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api.main import create_app
from app.config import Settings
from app.domain.actions import Speak, SpeechPriority
from app.events.clock import FakeClock
from app.voice import audio_check
from app.voice.config import VoiceSettings
from app.voice.pipeline import VoicePipeline
from app.voice.readiness import FIX_MODELS, explain, stt_status, tts_status, voice_status
from app.voice.speech_queue import SpeechQueue
from app.voice.stt.base import SttContext, Transcript
from app.voice.transport import Outbox
from tests.unit.test_voice_pipeline import feed


class Wire:
    def __init__(self) -> None:
        self.json: list[dict[str, Any]] = []

    async def send_json(self, m: dict[str, Any]) -> None:
        self.json.append(m)

    async def send_bytes(self, b: bytes) -> None:
        pass


def outbox() -> tuple[Outbox, Wire]:
    w, out = Wire(), Outbox()
    out.attach(w.send_json, w.send_bytes)
    return out, w


@pytest.fixture
def no_models(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SOUS_CHEF_MODELS", str(tmp_path / "models"))
    monkeypatch.delenv("VOICE_ALLOW_DOWNLOAD", raising=False)
    return tmp_path


def test_status_reports_missing_models_with_the_fix(no_models: Path) -> None:
    s = VoiceSettings()
    st, tt = stt_status(s), tts_status(s)
    assert not st.ok and "Whisper base.en" in st.detail and st.fix == FIX_MODELS
    assert not tt.ok and "en_US-joe-medium" in tt.detail
    assert voice_status(s)["stt"]["ok"] is False
    assert stt_status(VoiceSettings(stt="fake")).ok
    assert not tts_status(s, voice="nope").ok


def test_deepgram_needs_a_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DEEPGRAM_API_KEY", raising=False)
    c = stt_status(VoiceSettings(stt="deepgram"))
    assert not c.ok and "DEEPGRAM_API_KEY" in c.detail


def test_explain_is_one_plain_sentence() -> None:
    assert explain(FileNotFoundError("x"), "stt").startswith("Speech recognition isn't installed")
    assert "make models" in explain(FileNotFoundError("x"), "tts")
    assert explain(RuntimeError("boom"), "tts") == "The assistant's voice failed: boom"


def test_whisper_fails_fast_instead_of_downloading(no_models: Path) -> None:
    pytest.importorskip("faster_whisper")
    from app.voice.stt.whisper_local import FasterWhisperSTT

    with pytest.raises(FileNotFoundError, match="make models"):
        FasterWhisperSTT("base.en", device="cpu")


def test_status_endpoint(no_models: Path, tmp_path: Path) -> None:
    app = create_app(
        serve_frontend=False,
        settings=Settings(
            database_url=f"sqlite:///{tmp_path}/a.db", seed=False, jwt_secret="x" * 40
        ),
    )
    with TestClient(app) as c:
        body = c.get("/api/voice/status").json()
    assert body["stt"]["ok"] is False and body["tts"]["fix"] == FIX_MODELS


class BrokenSTT:
    name = "broken"

    async def transcribe(self, audio: Any, context: SttContext) -> Transcript:
        raise FileNotFoundError("model missing")


async def test_stt_failure_reaches_the_browser() -> None:
    clock = FakeClock()
    out, wire = outbox()
    p = VoicePipeline(out, clock, VoiceSettings(), stt=BrokenSTT())
    await feed(p, clock, "long_pause")
    for _ in range(50):
        await asyncio.sleep(0)
    errors = [m for m in wire.json if m["type"] == "error"]
    assert errors and errors[0]["code"] == "stt_failed" and errors[0]["fatal"] is False
    assert "make models" in errors[0]["message"]


class BrokenTTS:
    name = "broken"

    async def synthesize(self, text: str, voice: str, rate: float) -> Any:
        raise FileNotFoundError("voice missing")


async def test_tts_failure_reaches_the_browser_once_per_10s() -> None:
    out, wire = outbox()
    clock = FakeClock()
    q = SpeechQueue(BrokenTTS(), out, clock, voice="v")
    for text in ("One. Two. Three.", "Four."):
        await q.say(Speak(text=text, priority=SpeechPriority.INSTRUCTION, key="k"))
        for _ in range(50):
            await asyncio.sleep(0)
    errors = [m for m in wire.json if m["type"] == "error"]
    assert len(errors) == 1 and errors[0]["code"] == "tts_failed"
    clock.advance(11)
    await q.say(Speak(text="Five.", priority=SpeechPriority.INSTRUCTION, key="k"))
    for _ in range(50):
        await asyncio.sleep(0)
    assert len([m for m in wire.json if m["type"] == "error"]) == 2


def test_audio_check_without_models_names_the_failing_step(no_models: Path) -> None:
    r = audio_check.run()
    by = {s.name: s for s in r.steps}
    assert not r.ok
    assert by["Voice models"].status == "fail" and "make models" in by["Voice models"].fix
    assert by["Speech synthesis (TTS)"].status == "skip"
    assert by["WebSocket round trip"].status == "skip"
    text = audio_check.render(r)
    assert "[FAIL] Voice models" in text and "Fix:" in text
    assert audio_check.main([]) == 1


@pytest.mark.models
def test_audio_check_passes_with_models(tmp_path: Path) -> None:
    from app.voice.models import have_piper, have_whisper

    if not (have_whisper() and have_piper()):
        pytest.skip("voice models not downloaded (make models)")
    r = audio_check.run(wav=tmp_path / "t.wav")
    assert r.ok, audio_check.render(r)
    assert (tmp_path / "t.wav").stat().st_size > 10_000
