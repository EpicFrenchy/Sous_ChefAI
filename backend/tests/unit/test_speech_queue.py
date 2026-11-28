"""Speech queue rules with a fake TTS, a recording wire and simulated browser playback."""

import asyncio
from typing import Any

import httpx
import numpy as np
import pytest

from app.domain.actions import Speak, SpeechPriority
from app.events.clock import FakeClock
from app.voice.models import have_piper
from app.voice.protocol import FrameFlags, decode_frame
from app.voice.speech_queue import SpeechQueue
from app.voice.transport import Outbox
from app.voice.tts.base import FakeTTS
from app.voice.tts.cache import CachingTTS
from app.voice.tts.deepgram import DeepgramTTS

P = SpeechPriority


class Wire:
    def __init__(self) -> None:
        self.json: list[dict[str, Any]] = []
        self.frames: list[bytes] = []

    async def send_json(self, m: dict[str, Any]) -> None:
        self.json.append(m)

    async def send_bytes(self, b: bytes) -> None:
        self.frames.append(b)

    def spoken(self) -> list[str]:
        return [m["text"] for m in self.json if m["type"] == "speak"]

    def stops(self) -> list[dict[str, Any]]:
        return [m for m in self.json if m["type"] == "stop_audio"]


class Listener:
    def __init__(self) -> None:
        self.events: list[str] = []

    def speech_started(self, text: str, t: float) -> None:
        self.events.append(f"start:{text}")

    def speech_ended(self, t: float) -> None:
        self.events.append("end")


async def settle() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


def make(tts: Any = None) -> tuple[SpeechQueue, Wire, FakeTTS, FakeClock]:
    wire = Wire()
    out = Outbox()
    out.attach(wire.send_json, wire.send_bytes)
    fake = tts if tts is not None else FakeTTS()
    clock = FakeClock()
    return SpeechQueue(fake, out, clock, voice="test-voice"), wire, fake, clock


async def finish(q: SpeechQueue, wire: Wire) -> None:
    """Browser reports the current unit ended."""
    await settle()
    speaks = [m for m in wire.json if m["type"] == "speak"]
    if speaks:
        await q.on_playback("started", speaks[-1]["utt_id"])
        await q.on_playback("ended", speaks[-1]["utt_id"])
    await settle()


def sp(text: str, p: SpeechPriority, key: str = "") -> Speak:
    return Speak(text=text, priority=p, key=key)


async def test_sentences_play_in_order_with_normalized_tts_text() -> None:
    q, wire, tts, _ = make()
    await q.say(sp("Add 120 g flour. Pour it into the bowl.", P.INSTRUCTION, "step"))
    await finish(q, wire)
    await finish(q, wire)
    assert wire.spoken() == ["Add 120 g flour.", "Pour it into the bowl."]
    assert tts.calls[0][0] == "Add one hundred twenty grams flour."
    assert tts.calls[0][1] == "test-voice"
    speak = next(m for m in wire.json if m["type"] == "speak")
    assert speak["sentence"] == 0 and speak["sentences"] == 2 and speak["priority"] == "instruction"
    frames = [decode_frame(f) for f in wire.frames]
    assert frames[0].ref == speak["utt_id"]
    last = [f for f in frames if f.ref == speak["utt_id"]][-1]
    assert last.flags & FrameFlags.LAST
    assert q.stats.played == 2 and not q.speaking


async def test_safety_interrupts_without_resume() -> None:
    q, wire, _, _ = make()
    await q.say(sp("Pour the flour in slowly. Then level it off.", P.INSTRUCTION, "step"))
    await settle()
    await q.say(sp("Oven timer is done!", P.SAFETY, "timer_fired"))
    await finish(q, wire)
    await finish(q, wire)
    assert wire.spoken() == ["Pour the flour in slowly.", "Oven timer is done!"]
    assert wire.stops()[0]["reason"] == "preempted_by_safety"
    assert q.stats.resumed == 0


async def test_correction_interrupts_and_instruction_resumes_from_sentence() -> None:
    q, wire, _, _ = make()
    await q.say(sp("First sentence. Second sentence. Third sentence.", P.INSTRUCTION, "step"))
    await finish(q, wire)  # first sentence done
    await settle()  # second sentence now playing
    await q.say(sp("That's sugar. Please get the flour.", P.CORRECTION, "wrong"))
    for _ in range(5):
        await finish(q, wire)
    assert wire.spoken() == [
        "First sentence.",
        "Second sentence.",  # interrupted
        "That's sugar.",
        "Please get the flour.",
        "Second sentence.",  # resumed from the interrupted sentence
        "Third sentence.",
    ]
    assert q.stats.resumed == 1


async def test_cue_plays_at_next_sentence_boundary_not_after_instruction() -> None:
    q, wire, _, _ = make()
    await q.say(sp("One. Two. Three.", P.INSTRUCTION, "step"))
    await settle()
    await q.say(sp("Almost there.", P.CUE, "cue"))
    for _ in range(4):
        await finish(q, wire)
    assert wire.spoken() == ["One.", "Almost there.", "Two.", "Three."]
    assert wire.stops() == []  # nothing was cut mid-sentence


async def test_stale_cue_dropped_and_chatter_dropped_when_busy() -> None:
    q, wire, _, _ = make()
    await q.say(sp("A long instruction.", P.INSTRUCTION, "step"))
    await settle()
    await q.say(sp("Almost there.", P.CUE, "cue"))
    await q.say(sp("Just a little more.", P.CUE, "cue"))
    await q.say(sp("Sorry, I didn't catch that.", P.CHATTER, "unknown"))
    for _ in range(3):
        await finish(q, wire)
    assert wire.spoken() == ["A long instruction.", "Just a little more."]
    assert ("dropped:stale_cue", "Almost there.") in q.log
    assert ("dropped:chatter_busy", "Sorry, I didn't catch that.") in q.log


async def test_new_step_cancels_stale_step_instruction() -> None:
    q, wire, _, _ = make()
    await q.say(sp("Old step one. Old step two.", P.INSTRUCTION, "step"))
    await settle()
    await q.say(sp("Skipping this step.", P.CUE, "skip"))
    await q.say(sp("New step.", P.INSTRUCTION, "step"))
    for _ in range(3):
        await finish(q, wire)
    assert wire.spoken() == ["Old step one.", "Skipping this step.", "New step."]
    assert wire.stops()[0]["reason"] == "stale_step"


async def test_barge_in_keeps_only_safety() -> None:
    q, wire, _, _ = make()
    await q.say(sp("Long instruction one. Two.", P.INSTRUCTION, "step"))
    await settle()
    await q.say(sp("Almost there.", P.CUE, "cue"))
    await q.barge_in()
    await settle()
    assert not q.speaking
    assert wire.stops()[0]["reason"] == "barge_in"
    await q.say(sp("Okay, I'll wait.", P.CUE, "held"))
    await finish(q, wire)
    assert wire.spoken()[-1] == "Okay, I'll wait."


async def test_timeout_when_browser_never_reports() -> None:
    q, wire, _, clock = make()
    await q.say(sp("One. Two.", P.INSTRUCTION, "step"))
    await settle()
    assert wire.spoken() == ["One."]
    clock.advance(0.5)  # less than duration + margin
    await settle()
    assert wire.spoken() == ["One."]
    clock.advance(5)
    await settle()
    assert wire.spoken() == ["One.", "Two."]
    assert q.stats.timeouts == 1


async def test_rate_and_volume_adjustment() -> None:
    q, wire, tts, _ = make()
    await q.adjust(rate_step=-1)
    await q.adjust(volume_step=1)
    await q.say(sp("Hello.", P.CUE))
    await finish(q, wire)
    assert tts.calls[-1][2] == 0.85
    assert {"type": "volume", "gain": 1.25} in wire.json
    for _ in range(10):
        await q.adjust(rate_step=-1)
    assert q.rate == 0.7  # clamped


async def test_listeners_and_metrics() -> None:
    metrics: list[str] = []
    q, wire, _, _ = make()
    q.on_metric = lambda name, ms: metrics.append(name)
    lst = Listener()
    q.listeners.append(lst)
    await q.say(sp("Hi there.", P.CUE))
    await finish(q, wire)
    assert lst.events == ["start:Hi there.", "end"]
    assert {"tts", "first_audio", "playback_start"} <= set(metrics)


async def test_cache_hits_on_repeated_phrase() -> None:
    inner = FakeTTS()
    cache = CachingTTS(inner)
    q, wire, _, _ = make(cache)
    for _ in range(3):
        await q.say(sp("Almost there.", P.CUE, "cue"))
        await finish(q, wire)
    assert cache.hits == 2 and cache.misses == 1 and len(inner.calls) == 1


async def test_cache_eviction() -> None:
    cache = CachingTTS(FakeTTS(), max_seconds=1.0)
    for i in range(5):
        await cache.synthesize(f"phrase number {i}", "v", 1.0)
    assert len(cache) < 5


async def test_deepgram_tts_adapter_fake_transport() -> None:
    seen: dict[str, Any] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"] = str(req.url)
        seen["json"] = req.content
        return httpx.Response(200, content=np.zeros(2400, dtype="<i2").tobytes())

    tts = DeepgramTTS(api_key="k", client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    audio = await tts.synthesize("Hello there.", "aura-2-thalia-en", 1.0)
    assert audio.sample_rate == 24000 and len(audio.samples) == 2400
    assert "encoding=linear16" in seen["url"] and "container=none" in seen["url"]
    assert b"Hello there." in seen["json"]


@pytest.mark.models
@pytest.mark.skipif(not have_piper(), reason="run `make models`")
async def test_piper_synthesizes_fast() -> None:
    from app.voice.tts.piper_local import PiperTTS

    tts = PiperTTS()
    await tts.synthesize("Warm up.", "en_US-joe-medium", 1.0)
    import time

    t = time.perf_counter()
    audio = await tts.synthesize("Add one hundred twenty grams of flour.", "en_US-joe-medium", 1.0)
    ms = (time.perf_counter() - t) * 1000
    assert audio.sample_rate == 22050 and 1.0 < audio.duration_s < 5.0
    assert ms < 1000
    slow = await tts.synthesize("Add one hundred twenty grams of flour.", "en_US-joe-medium", 0.7)
    assert slow.duration_s > audio.duration_s * 1.2
