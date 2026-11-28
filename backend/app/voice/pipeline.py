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
from app.voice.intent_router import IntentRouter, RouteResult
from app.voice.protocol import ClientMessage, server_message
from app.voice.stt.base import SttContext, STTProvider, Transcript
from app.voice.stt.filters import garbage_reason
from app.voice.transport import Outbox
from app.voice.vad import StreamingVAD, VadModel, make_vad

log = logging.getLogger(__name__)

UtteranceHandler = Callable[[Utterance, int], Awaitable[None]]
TranscriptHandler = Callable[[Transcript, int, UtteranceTiming], Awaitable[None]]
EventsHandler = Callable[[list[EventBase], RouteResult, int], Awaitable[None]]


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
        assistant_speaking: Callable[[], bool] | None = None,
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
        self.assistant_speaking = assistant_speaking or (lambda: False)
        self._queue: asyncio.Queue[tuple[Utterance, int]] = asyncio.Queue()
        self._worker: asyncio.Task[None] | None = None
        self.records: list[UtteranceRecord] = []
        self._utt = 0
        self._speaking = False
        self._level_acc: list[F32] = []
        self._last_level = 0.0

    async def on_audio(self, samples: F32, t: float, muted: bool) -> None:
        """One 20 ms frame."""
        await self._level(samples, t)
        for win in self.vad.push(samples):
            for ev in self.endpointer.push(win):
                await self._on_endpoint_event(ev)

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
        if isinstance(ev, SpeechStarted):
            self._speaking = True
            await self.outbox.json(server_message("vad", speaking=True, prob=1.0))
            return
        self._speaking = False
        await self.outbox.json(server_message("vad", speaking=False, prob=0.0))
        if isinstance(ev, Discarded):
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
        if self.stt is not None:
            if self._worker is None or self._worker.done():
                self._worker = asyncio.create_task(self._stt_worker())
            self._queue.put_nowait((ev, self._utt))

    async def _stt_worker(self) -> None:
        """Transcribe utterances in order, off the audio path."""
        assert self.stt is not None
        while True:
            utt, n = await self._queue.get()
            try:
                tr = await self.stt.transcribe(utt.audio, self.context())
            except Exception:
                log.exception("STT failed for utterance %d", n)
                continue
            finally:
                self._queue.task_done()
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
        res = await self.router.route(
            tr.text, tr.confidence, self.clock.monotonic(), self.assistant_speaking()
        )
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
        if res.accepted and res.events and self.on_events is not None:
            await self.on_events(res.events, res, n)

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
        """Typed text goes through the router; other control messages: later stages."""
        from app.voice.protocol import TextInput

        if isinstance(msg, TextInput):
            await self.handle_text(msg.text)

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
