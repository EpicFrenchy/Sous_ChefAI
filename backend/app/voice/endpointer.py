"""Endpointing: turn per-window VAD probabilities into utterances.

State machine (hysteresis: start above ``start_threshold``, keep going above ``end_threshold``):

    SILENCE --p>=start--> MAYBE --(speech for start_ms)--> SPEECH --p<end--> TRAILING
       ^                    | p<start                         ^               |
       +--------------------+                                 +--p>=end-------+
    TRAILING --(silence for end_silence_ms)--> emit utterance, back to SILENCE
    SPEECH/TRAILING --(longer than max_utterance_ms)--> emit (reason=max_length)

A pre-roll ring buffer keeps the ``pre_roll_ms`` before speech start, so the first syllable is
not clipped. Utterances shorter than ``min_utterance_ms`` (clicks, a pan clank) are discarded;
the default is low because single-word commands ("done", "next") are short.
Time is measured in samples, so this is deterministic and needs no clock.
"""

from __future__ import annotations

import logging
from collections import deque
from dataclasses import dataclass
from enum import StrEnum

import numpy as np

from app.voice.audio import F32
from app.voice.vad import SAMPLE_RATE, VadWindow

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class EndpointConfig:
    """Endpointing tunables (all durations in ms)."""

    start_threshold: float = 0.5
    end_threshold: float = 0.35
    start_ms: int = 64
    end_silence_ms: int = 500
    #: "Done." can be ~230 ms of speech, so this must stay well below 250.
    min_utterance_ms: int = 150
    max_utterance_ms: int = 8000
    pre_roll_ms: int = 300
    tail_ms: int = 200


class EpState(StrEnum):
    """Endpointer state."""

    SILENCE = "silence"
    MAYBE = "maybe"
    SPEECH = "speech"
    TRAILING = "trailing"


@dataclass(frozen=True)
class UtteranceTiming:
    """Per-utterance timings, in seconds from the start of the stream."""

    speech_start_s: float
    speech_end_s: float
    endpoint_s: float
    reason: str

    @property
    def duration_s(self) -> float:
        """Speech duration."""
        return self.speech_end_s - self.speech_start_s

    @property
    def endpoint_delay_ms(self) -> float:
        """Time from the end of speech to the endpoint decision."""
        return (self.endpoint_s - self.speech_end_s) * 1000


@dataclass(frozen=True)
class SpeechStarted:
    """Speech onset detected (after ``start_ms`` of sustained speech)."""

    t_s: float


@dataclass(frozen=True)
class Utterance:
    """A complete utterance: pre-roll + speech + a short tail, at 16 kHz."""

    audio: F32
    timing: UtteranceTiming


@dataclass(frozen=True)
class Discarded:
    """Speech-like activity rejected as too short."""

    timing: UtteranceTiming


EndpointEvent = SpeechStarted | Utterance | Discarded


def _ms_to_samples(ms: int) -> int:
    return SAMPLE_RATE * ms // 1000


class Endpointer:
    """Consumes VAD windows, emits SpeechStarted / Utterance / Discarded."""

    def __init__(self, config: EndpointConfig | None = None) -> None:
        self.cfg = config or EndpointConfig()
        self.state = EpState.SILENCE
        self._pre: deque[F32] = deque()
        self._pre_len = 0
        self._speech: list[F32] = []
        self._start_sample = 0  # first sample of speech (excluding pre-roll)
        self._last_speech_sample = 0  # end of the last window above end_threshold
        self._maybe_since = 0
        self._now = 0

    @property
    def now_s(self) -> float:
        """Stream time in seconds."""
        return self._now / SAMPLE_RATE

    def _keep_pre(self, w: F32) -> None:
        self._pre.append(w)
        self._pre_len += len(w)
        limit = _ms_to_samples(self.cfg.pre_roll_ms)
        while self._pre and self._pre_len - len(self._pre[0]) >= limit:
            self._pre_len -= len(self._pre.popleft())

    def push(self, win: VadWindow) -> list[EndpointEvent]:
        """Process one VAD window."""
        c = self.cfg
        start_sample = win.end_sample - len(win.samples)
        self._now = win.end_sample
        out: list[EndpointEvent] = []
        if self.state is EpState.SILENCE:
            if win.prob >= c.start_threshold:
                self.state = EpState.MAYBE
                self._maybe_since = start_sample
                self._speech = [win.samples]
                self._last_speech_sample = win.end_sample
            else:
                self._keep_pre(win.samples)
        elif self.state is EpState.MAYBE:
            if win.prob >= c.start_threshold:
                self._speech.append(win.samples)
                self._last_speech_sample = win.end_sample
                if win.end_sample - self._maybe_since >= _ms_to_samples(c.start_ms):
                    self.state = EpState.SPEECH
                    self._start_sample = self._maybe_since
                    out.append(SpeechStarted(self._start_sample / SAMPLE_RATE))
            else:
                for s in self._speech:  # false start: fold back into pre-roll
                    self._keep_pre(s)
                self._keep_pre(win.samples)
                self._speech = []
                self.state = EpState.SILENCE
        else:  # SPEECH or TRAILING
            self._speech.append(win.samples)
            if win.prob >= c.end_threshold:
                self._last_speech_sample = win.end_sample
                self.state = EpState.SPEECH
            else:
                self.state = EpState.TRAILING
            silence = win.end_sample - self._last_speech_sample
            length = win.end_sample - self._start_sample
            if self.state is EpState.TRAILING and silence >= _ms_to_samples(c.end_silence_ms):
                out.append(self._finish("silence"))
            elif length >= _ms_to_samples(c.max_utterance_ms):
                out.append(self._finish("max_length"))
        return out

    def _finish(self, reason: str) -> Utterance | Discarded:
        c = self.cfg
        timing = UtteranceTiming(
            speech_start_s=self._start_sample / SAMPLE_RATE,
            speech_end_s=self._last_speech_sample / SAMPLE_RATE,
            endpoint_s=self._now / SAMPLE_RATE,
            reason=reason,
        )
        speech = np.concatenate(self._speech) if self._speech else np.zeros(0, np.float32)
        # Trim trailing silence to tail_ms after the last speech window.
        keep = (self._last_speech_sample - self._start_sample) + _ms_to_samples(c.tail_ms)
        speech = speech[: max(0, keep)]
        pre = np.concatenate(list(self._pre)) if self._pre else np.zeros(0, np.float32)
        pre = pre[-_ms_to_samples(c.pre_roll_ms) :] if len(pre) else pre
        self._speech = []
        self._pre.clear()
        self._pre_len = 0
        self.state = EpState.SILENCE
        if timing.duration_s * 1000 < c.min_utterance_ms:
            log.info("discarded short activity %.0f ms", timing.duration_s * 1000)
            return Discarded(timing)
        log.info(
            "utterance %.2f-%.2fs (%.0f ms), endpoint +%.0f ms (%s)",
            timing.speech_start_s,
            timing.speech_end_s,
            timing.duration_s * 1000,
            timing.endpoint_delay_ms,
            reason,
        )
        return Utterance(np.concatenate([pre, speech]).astype(np.float32), timing)

    def reset(self) -> None:
        """Drop any partial utterance (e.g. when the mic is gated)."""
        self.state = EpState.SILENCE
        self._speech = []
        self._pre.clear()
        self._pre_len = 0
