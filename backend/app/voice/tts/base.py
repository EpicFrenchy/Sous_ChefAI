"""TTS interface and a fake for tests."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

import numpy as np

from app.voice.audio import F32


@dataclass(frozen=True)
class TtsAudio:
    """Synthesized mono audio."""

    samples: F32
    sample_rate: int

    @property
    def duration_s(self) -> float:
        """Length in seconds."""
        return len(self.samples) / self.sample_rate


class TTSProvider(Protocol):
    """Synthesizes one sentence of already-normalized text."""

    name: str

    async def synthesize(self, text: str, voice: str, rate: float) -> TtsAudio:
        """Render ``text`` with ``voice`` at speaking ``rate`` (1.0 = normal)."""


class FakeTTS:
    """Deterministic stand-in: a quiet tone lasting about as long as speech would."""

    name = "fake"

    def __init__(self, sample_rate: int = 16000, words_per_s: float = 2.7) -> None:
        self.sample_rate = sample_rate
        self.words_per_s = words_per_s
        self.calls: list[tuple[str, str, float]] = []

    async def synthesize(self, text: str, voice: str, rate: float) -> TtsAudio:
        """Tone of duration words / (words_per_s * rate)."""
        self.calls.append((text, voice, rate))
        dur = max(0.3, len(text.split()) / (self.words_per_s * rate))
        t = np.arange(int(dur * self.sample_rate)) / self.sample_rate
        return TtsAudio((0.1 * np.sin(2 * np.pi * 220 * t)).astype(np.float32), self.sample_rate)
