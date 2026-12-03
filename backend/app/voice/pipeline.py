"""The server-side voice pipeline for one session (an ``AudioConsumer``).

Stages, each added by a milestone: VAD + endpointing (V2) -> STT (V3) -> intent (V4) ->
engine (V8). Speech output goes the other way through the speech queue (V5). Turn-taking
(V6) gates what is heard while the assistant speaks.

Per-utterance timings are logged (``app.voice.pipeline`` logger) and sent to the client as
``metrics`` messages. Raw audio is never written to disk here.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from app.domain.events import EventBase
from app.events.clock import Clock
from app.voice.audio import F32, dbfs, peak_dbfs
from app.voice.config import VoiceSettings
from app.voice.endpointer import Discarded, Endpointer, SpeechStarted, Utterance, UtteranceTiming
from app.voice.intent_router import BARGE_IN, IntentRouter, RouteResult
from app.voice.protocol import ClientMessage, server_message
from app.voice.readiness import explain
from app.voice.selftest import EchoReport, analyze_leak, make_chirp
from app.voice.speech_queue import SpeechQueue
from app.voice.stt.base import SttContext, STTProvider, Transcript
from app.voice.stt.filters import garbage_reason
from app.voice.transport import Outbox
from app.voice.turns import TurnManager, TurnState
from app.voice.vad import StreamingVAD, VadModel, make_vad

log = logging.getLogger(__name__)

UtteranceHandler = Callable[[Utterance, int], Awaitable[None]]
TranscriptHandler = Callable[[Transcript, int, UtteranceTiming], Awaitable[None]]
EventsHandler = Callable[[list[EventBase], RouteResult, int], Awaitable[None]]
#: (raw transcript, STT confidence, route result): called for every final transcript.
RoutedHandler = Callable[[str, float, RouteResult], None]


@dataclass
class UtteranceRecord:
    """Timing record for one utterance (what the timing log contains)."""

    utt: int
    timing: UtteranceTiming
    wall_start: float
    extra: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        """JSON-friendly form."""
        t = self.timing
        return {
            "utt": self.utt,
            "speech_start_s": round(t.speech_start_s, 3),
            "speech_end_s": round(t.speech_end_s, 3),
            "duration_ms": round(t.duration_s * 1000),
            "endpoint_delay_ms": round(t.endpoint_delay_ms),
            "reason": t.reason,
            **self.extra,
        }


class VoicePipeline:
    """VAD and endpointing over the incoming mic stream, with a hook for utterances."""

    def __init__(
        self,
        outbox: Outbox,
        clock: Clock,
        settings: VoiceSettings | None = None,
        vad: VadModel | None = None,
        on_utterance: UtteranceHandler | None = None,
        stt: STTProvider | None = None,
        context: Callable[[], SttContext] | None = None,
        on_transcript: TranscriptHandler | None = None,
        router: IntentRouter | None = None,
        on_events: EventsHandler | None = None,
        speech: SpeechQueue | None = None,
        on_routed: RoutedHandler | None = None,
    ) -> None:
        self.outbox = outbox
        self.clock = clock
        self.settings = settings or VoiceSettings()
        self.vad = StreamingVAD(vad or make_vad(self.settings.vad))
        self.endpointer = Endpointer(self.settings.endpoint_config())
        self.on_utterance = on_utterance
        self.stt = stt
        self.context = context or (lambda: SttContext.for_step(None))
        self.on_transcript = on_transcript
        self.router = router
        self.on_events = on_events
        #: Every routed transcript, accepted or dropped (the session log's ``voice_heard``).
        self.on_routed = on_routed
        #: Questions heard while the assistant spoke, answered when it stops.
        self._after_speech: list[tuple[list[EventBase], RouteResult, int]] = []
        st = self.settings
        self.turns = TurnManager(
            st.duplex, st.ptt, st.half_duplex_tail_ms / 1000, on_change=self._turn_changed
        )
        self.speech = speech
        if speech is not None:
            speech.listeners.append(_SpeechHooks(self))
        self._gated = False
        self._bg: set[asyncio.Future[None]] = set()
        self._recent_mic: list[F32] = []  # last ~1 s, in memory only (self-test baseline)
        self._selftest: _SelfTestRun | None = None
        self.last_selftest: EchoReport | None = None
        self._queue: asyncio.Queue[tuple[Utterance, int]] = asyncio.Queue()
        self._worker: asyncio.Task[None] | None = None
        self.records: list[UtteranceRecord] = []
        self._utt = 0
        self._speaking = False
        self._level_acc: list[F32] = []
        self._last_level = 0.0

    def assistant_speaking(self) -> bool:
        """Whether the assistant's audio is playing."""
        return self.turns.assistant_speaking

    def _turn_changed(self, state: TurnState) -> None:
        msg = server_message(
            "state", turn=state.value, duplex=self.turns.duplex, ptt=self.turns.ptt
        )
        task = asyncio.ensure_future(self.outbox.json(msg))
        self._bg.add(task)  # keep a reference until done (unreferenced tasks can be collected)
        task.add_done_callback(self._bg.discard)

    async def on_audio(self, samples: F32, t: float, muted: bool) -> None:
        """One 20 ms frame."""
        self._recent_mic.append(samples)
        if len(self._recent_mic) > 50:
            self._recent_mic.pop(0)
        await self._level(samples, t)
        if self._selftest is not None:
            await self._selftest.feed(samples, t)
            return  # no VAD while the test tone plays
        if muted or not self.turns.mic_open(t):
            if not self._gated:
                self._gated = True
                self._drop_partial(t)
            return
        self._gated = False
        await self._process(samples)

    async def _process(self, samples: F32) -> None:
        for win in self.vad.push(samples):
            for ev in self.endpointer.push(win):
                await self._on_endpoint_event(ev)

    def _drop_partial(self, t: float) -> None:
        """Mic closed (half duplex / PTT released / muted): forget any partial utterance."""
        self.endpointer.reset()
        self.vad.reset()
        if self._speaking:
            self._speaking = False
            self.turns.user_discarded(t)

    async def _flush(self) -> None:
        """Feed silence so a pending utterance is endpointed now (push-to-talk release)."""
        silence = np.zeros(320, dtype=np.float32)
        for _ in range((self.settings.end_silence_ms + 120) // 20):
            await self._process(silence)

    async def _level(self, samples: F32, t: float) -> None:
        self._level_acc.append(samples)
        if t - self._last_level >= 0.2:
            x = np.concatenate(self._level_acc)
            self._level_acc.clear()
            self._last_level = t
            await self.outbox.json(
                server_message("level", dbfs=round(dbfs(x), 1), peak_dbfs=round(peak_dbfs(x), 1))
            )

    async def _on_endpoint_event(self, ev: SpeechStarted | Utterance | Discarded) -> None:
        now = self.clock.monotonic()
        if isinstance(ev, SpeechStarted):
            self._speaking = True
            self.turns.user_started(now)
            await self.outbox.json(server_message("vad", speaking=True, prob=1.0))
            return
        self._speaking = False
        await self.outbox.json(server_message("vad", speaking=False, prob=0.0))
        if isinstance(ev, Discarded):
            self.turns.user_discarded(now)
            log.debug("discarded %.0f ms of activity", ev.timing.duration_s * 1000)
            return
        self._utt += 1
        rec = UtteranceRecord(self._utt, ev.timing, self.clock.wall())
        self.records.append(rec)
        log.info("utterance %s", rec.as_dict())
        await self.outbox.json(
            server_message(
                "metrics",
                name="endpoint_delay",
                ms=round(ev.timing.endpoint_delay_ms),
                utt=self._utt,
            )
        )
        if self.on_utterance is not None:
            await self.on_utterance(ev, self._utt)
        if self.stt is None:
            return
        self.turns.user_ended(now)
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._stt_worker())
        self._queue.put_nowait((ev, self._utt))

    async def _stt_worker(self) -> None:
        """Transcribe utterances in order, off the audio path."""
        assert self.stt is not None
        while True:
            utt, n = await self._queue.get()
            try:
                await self._transcribe_and_route(utt, n)
            except Exception as e:
                log.exception("STT/routing failed for utterance %d", n)
                # Tell the browser (once per utterance): otherwise a missing model is just silence.
                await self.outbox.json(
                    server_message(
                        "error", code="stt_failed", message=explain(e, "stt"), fatal=False
                    )
                )
            finally:
                self.turns.processed(self.clock.monotonic())
                self._queue.task_done()

    async def _transcribe_and_route(self, utt: Utterance, n: int) -> None:
        assert self.stt is not None
        tr = await self.stt.transcribe(utt.audio, self.context())
        if tr.rejected is None:
            # Text-level filter for every provider (stat-based checks are provider-specific).
            tr = dataclasses.replace(tr, rejected=garbage_reason(tr.text))
        rec = next((r for r in self.records if r.utt == n), None)
        if rec is not None:
            rec.extra.update(stt_ms=tr.stt_ms, text=tr.text, rejected=tr.rejected)
        await self.outbox.json(
            server_message(
                "transcript",
                utt=n,
                text=tr.text,
                final=True,
                confidence=tr.confidence,
                stt_ms=tr.stt_ms,
                rejected=tr.rejected,
            )
        )
        await self.outbox.json(server_message("metrics", name="stt", ms=tr.stt_ms, utt=n))
        if tr.usable and self.on_transcript is not None:
            await self.on_transcript(tr, n, utt.timing)
        if tr.usable and self.router is not None:
            await self._route(tr, n)

    async def _route(self, tr: Transcript, n: int) -> None:
        assert self.router is not None
        speaking = self.assistant_speaking()
        res = await self.router.route(tr.text, tr.confidence, self.clock.monotonic(), speaking)
        if res.accepted and speaking and res.parsed.intent in BARGE_IN and self.speech:
            await self.speech.barge_in()  # stop talking now; the engine then answers
            await self.outbox.json(server_message("metrics", name="barge_in", ms=0, utt=n))
        rec = next((r for r in self.records if r.utt == n), None)
        if rec is not None:
            rec.extra.update(
                intent=res.parsed.intent.value, accepted=res.accepted, reason=res.reason
            )
        await self.outbox.json(
            server_message(
                "intent",
                utt=n,
                intent=res.parsed.intent.value,
                slot=res.parsed.slot,
                confidence=res.parsed.confidence,
                layer=res.parsed.layer,
                accepted=res.accepted,
                reason=res.reason,
            )
        )
        if res.llm_ms is not None:
            await self.outbox.json(server_message("metrics", name="llm", ms=res.llm_ms, utt=n))
        if self.on_routed is not None:
            self.on_routed(tr.text, tr.confidence, res)
        if res.deferred and self.assistant_speaking():
            self._after_speech.append((res.events, res, n))
            return
        if res.accepted and res.events and self.on_events is not None:
            await self.on_events(res.events, res, n)

    def answer_held(self) -> None:
        """The assistant stopped talking: deliver the questions heard meanwhile (once each)."""
        held, self._after_speech = self._after_speech, []
        if not held or self.on_events is None:
            return
        handler = self.on_events

        async def deliver() -> None:
            for events, res, n in held:
                await handler(events, res, n)

        task = asyncio.ensure_future(deliver())
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)

    async def handle_text(self, text: str) -> None:
        """A typed utterance (debug page): skips VAD/STT, goes through the router."""
        self._utt += 1
        tr = Transcript(text, 1.0, 0.0, 0.0, "typed")
        await self.outbox.json(
            server_message(
                "transcript",
                utt=self._utt,
                text=text,
                final=True,
                confidence=1.0,
                stt_ms=0.0,
                rejected=None,
            )
        )
        if self.router is not None:
            await self._route(tr, self._utt)

    async def drain(self) -> None:
        """Wait until all queued utterances are transcribed (tests, offline runs)."""
        await self._queue.join()

    async def on_message(self, msg: ClientMessage) -> None:
        """Typed text, playback reports, push-to-talk, settings, self-test."""
        from app.voice.protocol import Playback, Ptt, SelfTest, Settings, TextInput

        now = self.clock.monotonic()
        if isinstance(msg, TextInput):
            await self.handle_text(msg.text)
        elif isinstance(msg, Playback):
            if self._selftest is not None:
                self._selftest.on_playback(msg.event, msg.utt_id, now)
            if self.speech is not None:
                await self.speech.on_playback(msg.event, msg.utt_id)
        elif isinstance(msg, Ptt):
            was = self.turns.ptt_pressed
            self.turns.set_ptt(msg.pressed, now)
            if self.turns.ptt and was and not msg.pressed:
                await self._flush()
        elif isinstance(msg, Settings):
            self.turns.configure(duplex=msg.duplex, ptt=msg.ptt)
            if self.speech is not None:
                if msg.rate is not None:
                    self.speech.rate = msg.rate
                if msg.volume is not None:
                    self.speech.volume = msg.volume
            await self.outbox.json(
                server_message(
                    "state",
                    turn=self.turns.state.value,
                    duplex=self.turns.duplex,
                    ptt=self.turns.ptt,
                )
            )
        elif isinstance(msg, SelfTest) and self._selftest is None:
            if self.speech is not None:
                # Silence assistant speech first: it would delay the tone and pollute the test.
                await self.speech.barge_in()
            self._selftest = _SelfTestRun(self, now)
            await self._selftest.start()

    async def _selftest_done(self, report: EchoReport) -> None:
        self._selftest = None
        self.last_selftest = report
        await self.outbox.json(
            server_message(
                "selftest",
                correlation=report.correlation,
                energy_rise_db=report.energy_rise_db,
                recommended=report.recommended,
                message=report.message,
            )
        )

    async def on_attach(self, resumed: bool) -> None:
        """A (re)connection: start a fresh audio stream."""
        self.vad.reset()
        self.endpointer.reset()

    async def close(self) -> None:
        """Stop the STT worker."""
        if self._worker is not None:
            self._worker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._worker


class _SpeechHooks:
    """Speech-queue listener: keeps turn state and the self-hearing filter in sync."""

    def __init__(self, pipeline: VoicePipeline) -> None:
        self.p = pipeline

    def speech_started(self, text: str, t: float) -> None:
        self.p.turns.assistant_started(t)
        if self.p.router is not None:
            self.p.router.echo.spoke(text, t)

    def speech_ended(self, t: float) -> None:
        self.p.turns.assistant_ended(t)
        if self.p.router is not None:
            self.p.router.echo.ended(t)
        if not self.p.assistant_speaking():
            self.p.answer_held()


SELFTEST_UTT = 4_000_000_000  # outside the speech queue's utterance-id range


class _SelfTestRun:
    """Plays a chirp in the browser and records the mic while it plays (memory only)."""

    def __init__(self, pipeline: VoicePipeline, now: float) -> None:
        self.p = pipeline
        self.chirp = make_chirp(16000, 1.0)
        self.baseline = (
            np.concatenate(pipeline._recent_mic)
            if pipeline._recent_mic
            else np.zeros(0, np.float32)
        )
        self.recording: list[F32] = []
        self.started = now
        self.ended_at: float | None = None

    async def start(self) -> None:
        from app.voice.audio import float_to_pcm16

        out = self.p.outbox
        await out.json(
            server_message(
                "speak", utt_id=SELFTEST_UTT, text="(echo self-test tone)", priority="selftest",
                key="selftest", sample_rate=16000, sentence=0, sentences=1,
            )
        )  # fmt: skip
        for i in range(0, len(self.chirp), 1600):
            last = i + 1600 >= len(self.chirp)
            await out.audio(SELFTEST_UTT, float_to_pcm16(self.chirp[i : i + 1600]), last=last)
        await out.json(server_message("speak_end", utt_id=SELFTEST_UTT))

    def on_playback(self, event: str, utt_id: int, now: float) -> None:
        if utt_id == SELFTEST_UTT and event in ("ended", "interrupted"):
            self.ended_at = now

    async def feed(self, samples: F32, t: float) -> None:
        self.recording.append(samples)
        timed_out = t - self.started > len(self.chirp) / 16000 + 3.0
        if (self.ended_at is not None and t - self.ended_at >= 0.4) or timed_out:
            mic = np.concatenate(self.recording)
            report = analyze_leak(self.chirp, mic, self.baseline, max_lag_s=1.0)
            await self.p._selftest_done(report)
