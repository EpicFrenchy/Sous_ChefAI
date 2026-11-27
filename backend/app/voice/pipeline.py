"""The server-side voice pipeline for one session (an ``AudioConsumer``).

Stages, each added by a milestone: VAD + endpointing (V2) -> STT (V3) -> intent (V4) ->
engine (V8). Speech output goes the other way through the speech queue (V5). Turn-taking
(V6) gates what is heard while the assistant speaks.

Per-utterance timings are logged (``app.voice.pipeline`` logger) and sent to the client as
``metrics`` messages. Raw audio is never written to disk here.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from app.events.clock import Clock
from app.voice.audio import F32, dbfs, peak_dbfs
from app.voice.config import VoiceSettings
from app.voice.endpointer import Discarded, Endpointer, SpeechStarted, Utterance, UtteranceTiming
from app.voice.protocol import ClientMessage, server_message
from app.voice.transport import Outbox
from app.voice.vad import StreamingVAD, VadModel, make_vad

log = logging.getLogger(__name__)

UtteranceHandler = Callable[[Utterance, int], Awaitable[None]]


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
    ) -> None:
        self.outbox = outbox
        self.clock = clock
        self.settings = settings or VoiceSettings()
        self.vad = StreamingVAD(vad or make_vad(self.settings.vad))
        self.endpointer = Endpointer(self.settings.endpoint_config())
        self.on_utterance = on_utterance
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

    async def on_message(self, msg: ClientMessage) -> None:
        """Control messages are handled by later stages."""

    async def on_attach(self, resumed: bool) -> None:
        """A (re)connection: start a fresh audio stream."""
        self.vad.reset()
        self.endpointer.reset()

    async def close(self) -> None:
        """Nothing to release yet."""
