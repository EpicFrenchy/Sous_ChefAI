"""The default configuration needs no paid service: voice, intents and vision run locally.

Paid options (Deepgram STT/TTS, Claude for the intent fallback, recipe import, notes and
"what is this?") are opt-in and only active with their keys; each has a free local default.
"""

from __future__ import annotations

from app.llm import available
from app.vision.packaged import PackagedSettings
from app.voice.config import VoiceSettings
from app.voice.llm_fallback import credentials_available


def test_voice_defaults_are_local() -> None:
    s = VoiceSettings.from_env({})
    assert s.stt == "whisper"  # faster-whisper, on this machine
    assert s.tts == "piper"  # Piper, on this machine


def test_no_llm_without_a_key() -> None:
    assert credentials_available({}) is False
    import os

    if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
        assert available() is False


def test_object_detection_is_off_by_default() -> None:
    assert PackagedSettings.from_env({}).enabled is False
