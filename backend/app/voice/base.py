"""Voice interfaces. Real implementations (wake word, STT, TTS) come later."""

from __future__ import annotations

from typing import Protocol

from app.domain.actions import Speak


class VoiceInput(Protocol):
    """Source of transcribed utterances."""

    def due(self, t: float) -> list[str]:
        """Utterances that arrived up to time ``t`` and were not returned before."""


class SpeechOutput(Protocol):
    """Text-to-speech sink. Implementations enforce the preemption rules in engine_rules.md."""

    def say(self, speak: Speak, t: float) -> None:
        """Request speech at time ``t``."""
