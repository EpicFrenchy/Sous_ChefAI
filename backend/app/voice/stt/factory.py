"""Build the configured STT provider."""

from __future__ import annotations

from app.voice.audio import F32
from app.voice.config import VoiceSettings
from app.voice.stt.base import FakeSTT, SttContext, STTProvider, Transcript


def make_stt(settings: VoiceSettings) -> STTProvider:
    """STT provider from settings (whisper | deepgram | fake)."""
    if settings.stt == "fake":
        return FakeSTT()
    if settings.stt == "deepgram":
        from app.voice.stt.deepgram import DeepgramSTT

        return DeepgramSTT()
    from app.voice.stt.whisper_local import FasterWhisperSTT

    return FasterWhisperSTT(
        settings.whisper_model,
        device=settings.whisper_device,
        compute_type=settings.whisper_compute_type,
        beam_size=settings.whisper_beam_size,
    )


class LazySTT:
    """Defers building the real provider (model load) until the first utterance."""

    def __init__(self, settings: VoiceSettings) -> None:
        self.settings = settings
        self._impl: STTProvider | None = None
        self.name: str = settings.stt

    @property
    def impl(self) -> STTProvider:
        """The underlying provider (built on first use)."""
        if self._impl is None:
            self._impl = make_stt(self.settings)
        return self._impl

    async def transcribe(self, audio: F32, context: SttContext) -> Transcript:
        """Delegate."""
        return await self.impl.transcribe(audio, context)
