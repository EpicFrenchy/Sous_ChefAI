"""Turn-taking, duplex modes, barge-in, self-hearing and the echo self-test."""

import asyncio
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from app.domain.actions import Speak, SpeechPriority
from app.events.clock import FakeClock
from app.voice.audio import F32, read_wav
from app.voice.config import VoiceSettings
from app.voice.intent_router import IntentRouter
from app.voice.pipeline import SELFTEST_UTT, VoicePipeline
from app.voice.protocol import Playback, Ptt, SelfTest, Settings
from app.voice.selftest import analyze_leak, make_chirp
from app.voice.speech_queue import SpeechQueue
from app.voice.stt.base import FakeSTT
from app.voice.transport import Outbox
from app.voice.tts.base import FakeTTS
from app.voice.turns import TurnManager, TurnState

FIX = Path(__file__).resolve().parents[1] / "fixtures" / "audio"


# --- TurnManager --------------------------------------------------------------------------


def test_turn_states() -> None:
    changes: list[TurnState] = []
    tm = TurnManager(on_change=changes.append)
    tm.user_started(1)
    tm.user_ended(2)
    tm.processed(2.5)
    tm.assistant_started(3)
    tm.user_started(3.5)  # barge-in attempt: assistant state wins while it speaks
    tm.assistant_ended(4)
    tm.user_discarded(4.2)
    assert changes == [
        TurnState.USER_SPEAKING,
        TurnState.PROCESSING,
        TurnState.LISTENING,
        TurnState.ASSISTANT_SPEAKING,
        TurnState.USER_SPEAKING,
        TurnState.LISTENING,
    ]


def test_half_duplex_mic_gating_with_tail() -> None:
    tm = TurnManager(duplex="half", tail_s=0.3)
    assert tm.mic_open(0)
    tm.assistant_started(1)
    assert not tm.mic_open(1.5)
    tm.assistant_ended(2)
    assert not tm.mic_open(2.2)
    assert tm.mic_open(2.31)
    full = TurnManager(duplex="full")
    full.assistant_started(1)
    assert full.mic_open(1.5)  # full duplex keeps listening


def test_push_to_talk_gating() -> None:
    tm = TurnManager(ptt=True, release_tail_s=0.3)
    assert not tm.mic_open(0)
    tm.set_ptt(True, 1)
    assert tm.mic_open(1.5)
    tm.set_ptt(False, 2)
    assert tm.mic_open(2.2) and not tm.mic_open(2.4)
    tm.configure(ptt=False)
    assert tm.mic_open(3)


# --- self-test analysis -------------------------------------------------------------------


def _mic(leak: float, delay_s: float, noise: float = 0.01, seed: int = 0) -> tuple[F32, F32, F32]:
    rng = np.random.default_rng(seed)
    chirp = make_chirp()
    n = len(chirp) + 16000
    mic = noise * rng.standard_normal(n)
    d = int(delay_s * 16000)
    mic[d : d + len(chirp)] += leak * chirp
    baseline = (noise * rng.standard_normal(16000)).astype(np.float32)
    return chirp, mic.astype(np.float32), baseline


@pytest.mark.parametrize(
    ("leak", "expected"), [(0.3, "half"), (0.05, "half"), (0.0, "full"), (0.005, "full")]
)
def test_analyze_leak_recommendation(leak: float, expected: str) -> None:
    chirp, mic, base = _mic(leak, delay_s=0.12)
    rep = analyze_leak(chirp, mic, base, max_lag_s=1.0)
    assert rep.recommended == expected, rep


def test_analyze_leak_robust_to_delay_and_loud_noise() -> None:
    chirp, mic, base = _mic(0.2, delay_s=0.45, noise=0.05)
    assert analyze_leak(chirp, mic, base, max_lag_s=1.0).recommended == "half"
    chirp, mic, base = _mic(0.0, delay_s=0.0, noise=0.2)  # loud noise but no echo
    assert analyze_leak(chirp, mic, base, max_lag_s=1.0).recommended == "full"


def test_analyze_leak_needs_audio() -> None:
    assert (
        "Not enough"
        in analyze_leak(make_chirp(), np.zeros(10, np.float32), np.zeros(0, np.float32)).message
    )


# --- pipeline integration -----------------------------------------------------------------


class Wire:
    def __init__(self) -> None:
        self.json: list[dict[str, Any]] = []
        self.frames: list[bytes] = []

    async def send_json(self, m: dict[str, Any]) -> None:
        self.json.append(m)

    async def send_bytes(self, b: bytes) -> None:
        self.frames.append(b)

    def of(self, t: str) -> list[dict[str, Any]]:
        return [m for m in self.json if m["type"] == t]


class Rig:
    def __init__(self, texts: list[str], **settings: Any) -> None:
        self.clock = FakeClock()
        self.wire = Wire()
        out = Outbox()
        out.attach(self.wire.send_json, self.wire.send_bytes)
        self.speech = SpeechQueue(FakeTTS(), out, self.clock, "v", playback_margin_s=30)
        self.events: list[Any] = []

        async def on_events(evs: list[Any], res: Any, n: int) -> None:
            self.events.extend(evs)

        self.p = VoicePipeline(
            out, self.clock, VoiceSettings(**settings), stt=FakeSTT(texts),
            router=IntentRouter(), on_events=on_events, speech=self.speech,
        )  # fmt: skip

    async def settle(self) -> None:
        for _ in range(30):
            await asyncio.sleep(0)

    async def feed(self, x: F32) -> None:
        for i in range(0, len(x) - 319, 320):
            self.clock.advance(0.02)
            await self.p.on_audio(x[i : i + 320], self.clock.monotonic(), False)
        await self.p.drain()
        await self.settle()

    async def assistant_says(self, text: str) -> int:
        await self.speech.say(Speak(text=text, priority=SpeechPriority.INSTRUCTION, key="step"))
        await self.settle()
        utt = self.wire.of("speak")[-1]["utt_id"]
        await self.p.on_message(Playback(event="started", utt_id=utt))
        await self.settle()
        return int(utt)

    async def playback_ended(self, utt: int) -> None:
        await self.p.on_message(Playback(event="ended", utt_id=utt))
        await self.settle()


def speech(name: str) -> F32:
    return read_wav(FIX / f"{name}.wav")[0]


async def test_full_duplex_ignores_non_barge_in_while_speaking() -> None:
    rig = Rig(["Skip."])
    await rig.assistant_says("This is a long instruction about the flour.")
    assert rig.p.assistant_speaking()
    await rig.feed(speech("done"))
    intent = rig.wire.of("intent")[-1]
    assert (
        intent["intent"] == "skip"
        and not intent["accepted"]
        and intent["reason"] == "assistant_speaking"
    )
    assert rig.events == []


async def test_full_duplex_barge_in_stops_playback() -> None:
    rig = Rig(["Stop."])
    await rig.assistant_says("This is a long instruction about the flour.")
    await rig.feed(speech("done"))
    assert rig.wire.of("intent")[-1]["accepted"]
    assert rig.wire.of("stop_audio")[-1]["reason"] == "barge_in"
    assert rig.events[0].intent.value == "wait"
    assert not rig.p.assistant_speaking()


async def test_self_hearing_dropped_in_full_duplex() -> None:
    rig = Rig(["Next, 160 grams of brown sugar."])
    utt = await rig.assistant_says("Next, 160 grams of brown sugar.")
    await rig.playback_ended(utt)
    await rig.feed(speech("done"))  # the mic "heard" the assistant
    assert rig.wire.of("intent")[-1]["reason"] == "self_hearing"
    assert rig.events == []


async def test_half_duplex_never_hears_assistant() -> None:
    rig = Rig(["Skip."], duplex="half")
    utt = await rig.assistant_says("This is a long instruction about the flour.")
    await rig.feed(speech("done"))  # speech during playback: ignored entirely
    assert rig.wire.of("transcript") == [] and rig.p.stt.texts == ["Skip."]  # type: ignore[union-attr]
    await rig.playback_ended(utt)
    rig.clock.advance(0.5)  # past the 300 ms tail
    await rig.feed(speech("done"))
    assert rig.wire.of("intent")[-1]["accepted"]
    assert rig.events[0].intent.value == "skip"


async def test_settings_switch_duplex_and_report_state() -> None:
    rig = Rig([])
    await rig.p.on_message(Settings(duplex="half"))
    assert rig.p.turns.duplex == "half"
    assert rig.wire.of("state")[-1]["duplex"] == "half"


async def test_push_to_talk() -> None:
    rig = Rig(["Done.", "Done."], ptt=True)
    await rig.feed(speech("done"))  # not pressed: ignored
    assert rig.wire.of("transcript") == []
    await rig.p.on_message(Ptt(pressed=True))
    x = speech("done")
    speech_part = x[: int(0.95 * 16000)]  # release right after the word, no trailing silence
    await rig.feed(speech_part)
    await rig.p.on_message(Ptt(pressed=False))
    await rig.p.drain()
    await rig.settle()
    assert len(rig.wire.of("transcript")) == 1  # endpointed on release, not after 500 ms silence
    assert rig.events[0].intent.value == "done"


async def test_echo_selftest_end_to_end() -> None:
    for leak, expected in ((0.25, "half"), (0.0, "full")):
        rig = Rig([])
        await rig.feed(0.005 * np.random.default_rng(1).standard_normal(16000).astype(np.float32))
        await rig.p.on_message(SelfTest())
        speak = rig.wire.of("speak")[-1]
        assert speak["utt_id"] == SELFTEST_UTT and speak["priority"] == "selftest"
        chirp = make_chirp()
        mic = 0.005 * np.random.default_rng(2).standard_normal(len(chirp) + 8000)
        mic[2000 : 2000 + len(chirp)] += leak * chirp
        await rig.p.on_message(Playback(event="started", utt_id=SELFTEST_UTT))
        await rig.feed(mic[: len(chirp)].astype(np.float32))
        await rig.p.on_message(Playback(event="ended", utt_id=SELFTEST_UTT))
        await rig.feed(mic[len(chirp) :].astype(np.float32))
        res = rig.wire.of("selftest")[-1]
        assert res["recommended"] == expected, res
        assert rig.wire.of("transcript") == []  # the tone never reached STT
