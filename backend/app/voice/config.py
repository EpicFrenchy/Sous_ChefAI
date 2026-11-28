"""Voice pipeline settings. Defaults are documented in docs/voice_choices.md.

Every field can be overridden by an environment variable ``VOICE_<FIELD>`` (upper case),
for example ``VOICE_END_SILENCE_MS=400`` or ``VOICE_STT=deepgram``.
"""

from __future__ import annotations

import os
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.voice.endpointer import EndpointConfig


class VoiceSettings(BaseModel):
    """All voice tunables in one place."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    # VAD and endpointing (V2)
    vad: Literal["silero", "webrtc"] = "silero"
    start_threshold: float = Field(default=0.5, ge=0, le=1)
    end_threshold: float = Field(default=0.35, ge=0, le=1)
    start_ms: int = 64
    end_silence_ms: int = 500
    min_utterance_ms: int = 150
    max_utterance_ms: int = 8000
    pre_roll_ms: int = 300

    # STT (V3)
    stt: Literal["whisper", "deepgram", "fake"] = "whisper"
    whisper_model: str = "base.en"
    whisper_device: Literal["auto", "cpu", "cuda"] = "auto"
    whisper_compute_type: str = "int8"
    whisper_beam_size: int = 1

    # Intent (V4)
    llm_fallback: bool = True  # only active when ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN is set
    llm_model: str = "claude-opus-5-5"
    llm_timeout_s: float = 2.5

    # TTS (V5)
    tts: Literal["piper", "deepgram", "fake"] = "piper"
    voice: str = "en_US-joe-medium"
    rate: float = Field(default=1.0, gt=0.3, lt=3.0)
    verbosity: Literal["terse", "normal", "detailed"] = "normal"

    # Turn-taking (V6)
    duplex: Literal["full", "half"] = "full"
    ptt: bool = False
    half_duplex_tail_ms: int = 300

    # Privacy (V8)
    session_recording: bool = False

    def endpoint_config(self) -> EndpointConfig:
        """Endpointer config from these settings."""
        return EndpointConfig(
            start_threshold=self.start_threshold,
            end_threshold=self.end_threshold,
            start_ms=self.start_ms,
            end_silence_ms=self.end_silence_ms,
            min_utterance_ms=self.min_utterance_ms,
            max_utterance_ms=self.max_utterance_ms,
            pre_roll_ms=self.pre_roll_ms,
        )

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> VoiceSettings:
        """Defaults overridden by ``VOICE_*`` environment variables."""
        env = dict(os.environ if env is None else env)
        raw = {
            name: env[f"VOICE_{name.upper()}"]
            for name in cls.model_fields
            if f"VOICE_{name.upper()}" in env
        }
        if "SESSION_RECORDING" in env and "session_recording" not in raw:
            raw["session_recording"] = env["SESSION_RECORDING"]
        return cls.model_validate(raw)
