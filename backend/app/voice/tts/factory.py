"""Build the configured TTS provider (with cache)."""

from __future__ import annotations

from app.voice.config import VoiceSettings
from app.voice.tts.base import FakeTTS, TTSProvider
from app.voice.tts.cache import CachingTTS


def make_tts(settings: VoiceSettings) -> CachingTTS:
    """piper | deepgram | fake, wrapped in the LRU cache."""
    inner: TTSProvider
    if settings.tts == "fake":
        inner = FakeTTS()
    elif settings.tts == "deepgram":
        from app.voice.tts.deepgram import DeepgramTTS

        inner = DeepgramTTS()
    else:
        from app.voice.tts.piper_local import PiperTTS

        inner = PiperTTS()
    return CachingTTS(inner)
