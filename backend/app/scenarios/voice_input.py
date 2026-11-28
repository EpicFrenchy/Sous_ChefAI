"""Simulated microphone for scenarios and the console: recorded or TTS-generated audio is mixed
into a mic track and run through the real VAD -> endpointer -> STT -> intent router, producing
the same VoiceCommand events the live pipeline would.

Runs on simulated time. STT is called synchronously (it takes real wall time, but simulated
time does not advance meanwhile), so latency is not modelled here; see docs/voice_report.md.
"""

from __future__ import annotations

from collections.abc import Callable

import numpy as np

from app.domain.events import EventBase
from app.domain.recipe import Recipe, Step
from app.voice.audio import F32
from app.voice.endpointer import EndpointConfig, Endpointer, Utterance
from app.voice.intent_router import IntentRouter
from app.voice.stt.base import SttContext, Transcript
from app.voice.stt.filters import garbage_reason
from app.voice.vad import SileroVAD, StreamingVAD

RATE = 16_000
Transcriber = Callable[[F32, SttContext], Transcript]


class SimulatedMic:
    """A mic track built from scheduled clips; read in order, tick by tick."""

    def __init__(self) -> None:
        self._clips: list[tuple[int, F32]] = []
        self._pos = 0

    def add(self, t: float, audio: F32) -> None:
        """Play ``audio`` into the mic starting at simulated time ``t``."""
        self._clips.append((int(t * RATE), audio.astype(np.float32)))

    def read(self, until_t: float) -> F32:
        """Samples from the last read position up to ``until_t``."""
        end = int(until_t * RATE)
        out = np.zeros(max(0, end - self._pos), dtype=np.float32)
        for start, clip in self._clips:
            a, b = max(start, self._pos), min(start + len(clip), end)
            if a < b:
                out[a - self._pos : b - self._pos] += clip[a - start : b - start]
        self._pos = max(self._pos, end)
        return out

    @property
    def active(self) -> bool:
        """Whether any clip is still ahead of the read position."""
        return any(start + len(c) > self._pos for start, c in self._clips)


class OfflineVoice:
    """VAD + endpointer + STT + router over a SimulatedMic."""

    def __init__(
        self,
        transcribe: Transcriber,
        context: Callable[[], tuple[Recipe | None, Step | None]],
        endpoint: EndpointConfig | None = None,
    ) -> None:
        self.mic = SimulatedMic()
        self.vad = StreamingVAD(SileroVAD())
        self.endpointer = Endpointer(endpoint)
        self.transcribe = transcribe
        self.context = context
        self.router = IntentRouter(context=context)
        self.transcripts: list[str] = []
        self._buf = np.zeros(0, dtype=np.float32)

    async def tick(self, t: float) -> list[EventBase]:
        """Process mic audio up to ``t``; returns engine events for finished utterances."""
        self._buf = np.concatenate([self._buf, self.mic.read(t)])
        events: list[EventBase] = []
        while len(self._buf) >= 320:
            frame, self._buf = self._buf[:320], self._buf[320:]
            for win in self.vad.push(frame):
                for ev in self.endpointer.push(win):
                    if isinstance(ev, Utterance):
                        events += await self._utterance(ev, t)
        return events

    async def _utterance(self, utt: Utterance, t: float) -> list[EventBase]:
        tr = self.transcribe(utt.audio, SttContext.for_step(*self.context()))
        if tr.rejected or garbage_reason(tr.text):
            return []
        self.transcripts.append(tr.text)
        res = await self.router.route(tr.text, tr.confidence, t)
        return list(res.events) if res.accepted else []
