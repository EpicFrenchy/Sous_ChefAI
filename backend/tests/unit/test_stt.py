"""STT: filters, context biasing, Deepgram adapter (fake transport), faster-whisper on fixtures."""

import json
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest

from app.domain.recipe import Recipe
from app.events.clock import FakeClock
from app.recipes.loader import find_recipe, load_recipe
from app.voice.audio import read_wav
from app.voice.config import VoiceSettings
from app.voice.models import have_whisper
from app.voice.pipeline import VoicePipeline
from app.voice.stt.base import COMMAND_WORDS, FakeSTT, SttContext, Transcript
from app.voice.stt.deepgram import DeepgramSTT
from app.voice.stt.factory import LazySTT, make_stt
from app.voice.stt.filters import garbage_reason, normalize
from app.voice.transport import Outbox

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "audio"
COOKIES: Recipe = load_recipe(find_recipe("chocolate_chip_cookies"))


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("", "empty"),
        ("   ", "empty"),
        ("♪♪", "empty"),
        ("...", "empty"),
        ("Thanks for watching!", "known_hallucination"),
        ("Thank you.", "known_hallucination"),
        ("you", "known_hallucination"),
        ("[Music]", "known_hallucination"),
        ("Um.", "known_hallucination"),
    ],
)
def test_garbage_texts(text: str, reason: str) -> None:
    assert garbage_reason(text) == reason


def test_garbage_by_stats_and_real_speech_passes() -> None:
    assert garbage_reason("done", no_speech_prob=0.9, avg_logprob=-1.2) == "no_speech"
    assert garbage_reason("flour flour flour", avg_logprob=-2.0) == "low_logprob"
    assert garbage_reason("next next next next", compression_ratio=3.1) == "repetitive"
    for ok in ["Done.", "Repeat that.", "No, this is flour.", "Thank you, next."]:
        assert garbage_reason(ok, no_speech_prob=0.05, avg_logprob=-0.2) is None
    assert normalize("  No, THIS is   flour! ") == "no this is flour"


def test_context_biases_toward_recipe_and_step() -> None:
    step = next(s for s in COOKIES.steps if s.id == "brown_sugar")
    ctx = SttContext.for_step(COOKIES, step)
    assert ctx.hotwords[0] == "brown sugar"  # current step's ingredient first
    assert "all-purpose flour" in ctx.hotwords and "repeat that" in ctx.hotwords
    assert "brown sugar" in ctx.prompt and "repeat that" in ctx.prompt
    assert set(COMMAND_WORDS) <= set(SttContext.for_step(None).hotwords)


# --- Deepgram adapter with a fake transport -------------------------------------------------

DG_RESPONSE = {
    "results": {
        "channels": [{"alternatives": [{"transcript": "no this is flour", "confidence": 0.93}]}]
    }
}


async def test_deepgram_adapter_request_and_parse() -> None:
    seen: dict[str, Any] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"] = str(req.url)
        seen["auth"] = req.headers["authorization"]
        seen["ctype"] = req.headers["content-type"]
        seen["body"] = req.content[:4]
        return httpx.Response(200, json=DG_RESPONSE)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    stt = DeepgramSTT(api_key="test-key", client=client)
    tr = await stt.transcribe(np.zeros(8000, np.float32), SttContext.for_step(COOKIES))
    assert tr.text == "no this is flour" and tr.confidence == 0.93 and tr.usable
    assert tr.provider == "deepgram:nova-3"
    assert (
        seen["auth"] == "Token test-key"
        and seen["ctype"] == "audio/wav"
        and seen["body"] == b"RIFF"
    )
    assert "model=nova-3" in seen["url"] and "keyterm=all-purpose+flour" in seen["url"]


async def test_deepgram_errors_and_missing_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DEEPGRAM_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="DEEPGRAM_API_KEY"):
        DeepgramSTT()
    client = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(401, json={}))
    )
    with pytest.raises(httpx.HTTPStatusError):
        await DeepgramSTT(api_key="k", client=client).transcribe(
            np.zeros(100, np.float32), SttContext()
        )


def test_factory_and_lazy() -> None:
    assert isinstance(make_stt(VoiceSettings(stt="fake")), FakeSTT)
    lazy = LazySTT(VoiceSettings(stt="fake"))
    assert lazy._impl is None
    assert isinstance(lazy.impl, FakeSTT)


# --- pipeline: VAD -> STT -> transcript ---------------------------------------------------


class Wire:
    def __init__(self) -> None:
        self.json: list[dict[str, Any]] = []

    async def send_json(self, m: dict[str, Any]) -> None:
        self.json.append(m)

    async def send_bytes(self, b: bytes) -> None:
        pass


async def run_pipeline(name: str, stt: Any) -> tuple[Wire, list[Transcript], VoicePipeline]:
    clock = FakeClock()
    wire = Wire()
    out = Outbox()
    out.attach(wire.send_json, wire.send_bytes)
    got: list[Transcript] = []

    async def on_tr(tr: Transcript, n: int, timing: Any) -> None:
        got.append(tr)

    p = VoicePipeline(
        out,
        clock,
        VoiceSettings(),
        stt=stt,
        context=lambda: SttContext.for_step(COOKIES),
        on_transcript=on_tr,
    )
    x, _ = read_wav(FIX / f"{name}.wav")
    for i in range(0, len(x) - 319, 320):
        clock.advance(0.02)
        await p.on_audio(x[i : i + 320], clock.monotonic(), False)
    await p.drain()
    await p.close()
    return wire, got, p


async def test_pipeline_transcribes_with_fake_stt_and_drops_garbage() -> None:
    wire, got, p = await run_pipeline("long_pause", FakeSTT(["Skip.", "Thanks for watching!"]))
    transcripts = [m for m in wire.json if m["type"] == "transcript"]
    assert [t["text"] for t in transcripts] == ["Skip.", "Thanks for watching!"]
    assert transcripts[1]["rejected"] == "known_hallucination"
    assert [t.text for t in got] == ["Skip."]  # garbage never reaches intent parsing
    assert p.records[0].extra["text"] == "Skip."


needs_whisper = pytest.mark.skipif(not have_whisper("base.en"), reason="run `make models`")


@pytest.fixture(scope="module")
def whisper() -> Any:
    from app.voice.stt.whisper_local import FasterWhisperSTT

    return FasterWhisperSTT("base.en")


@pytest.mark.models
@needs_whisper
@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("done", "done"),
        ("repeat_that", "repeat that"),
        ("time_left", "how much time is left"),
        ("override_flour", "no this is flour"),
    ],
)
async def test_whisper_on_fixtures(whisper, name: str, expected: str) -> None:  # type: ignore[no-untyped-def]
    _, got, _ = await run_pipeline(name, whisper)
    assert len(got) == 1
    assert normalize(got[0].text) == expected
    assert got[0].confidence > 0.5
    assert got[0].stt_ms < 3000


@pytest.mark.models
@needs_whisper
def test_whisper_silence_and_noise_are_rejected(whisper) -> None:  # type: ignore[no-untyped-def]
    rng = np.random.default_rng(1)
    for audio in (
        np.zeros(16000, np.float32),
        (0.08 * rng.standard_normal(24000)).astype(np.float32),
    ):
        tr = whisper.transcribe_sync(audio, SttContext.for_step(COOKIES))
        assert not tr.usable, tr


def test_index_fixture_is_valid() -> None:
    assert "done" in json.loads((FIX / "index.json").read_text())
