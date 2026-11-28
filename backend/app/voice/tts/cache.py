"""LRU cache for synthesized assistant audio, keyed by (text, voice, rate).

Repeated phrases ("Almost there.", "Stop.", the instruction you ask to repeat) are served from
memory instead of re-synthesized. Holds assistant audio only, never user audio, in memory only.
"""

from __future__ import annotations

from collections import OrderedDict

from app.voice.tts.base import TtsAudio, TTSProvider


class CachingTTS:
    """Wraps a provider with an in-memory LRU cache bounded by total audio seconds."""

    def __init__(
        self, inner: TTSProvider, max_seconds: float = 600.0, max_items: int = 512
    ) -> None:
        self.inner = inner
        self.name = f"{inner.name}+cache"
        self.max_seconds = max_seconds
        self.max_items = max_items
        self._lru: OrderedDict[tuple[str, str, float], TtsAudio] = OrderedDict()
        self._seconds = 0.0
        self.hits = 0
        self.misses = 0

    async def synthesize(self, text: str, voice: str, rate: float) -> TtsAudio:
        """Cached synthesis."""
        key = (text, voice, round(rate, 3))
        if key in self._lru:
            self.hits += 1
            self._lru.move_to_end(key)
            return self._lru[key]
        self.misses += 1
        audio = await self.inner.synthesize(text, voice, rate)
        self._lru[key] = audio
        self._seconds += audio.duration_s
        while self._lru and (self._seconds > self.max_seconds or len(self._lru) > self.max_items):
            _, old = self._lru.popitem(last=False)
            self._seconds -= old.duration_s
        return audio

    async def prewarm(self, texts: list[str], voice: str, rate: float) -> None:
        """Synthesize common phrases ahead of time."""
        for t in texts:
            await self.synthesize(t, voice, rate)

    def __len__(self) -> int:
        return len(self._lru)
