"""Is the voice pipeline able to work here? Model files and API keys, checked without loading.

Used by ``GET /api/voice/status`` (the browser's audio check) and ``make audio-check``, and to
turn STT/TTS exceptions into one plain sentence the browser can show (``error`` messages with
codes ``stt_failed`` / ``tts_failed``).
"""

from __future__ import annotations

import os
from dataclasses import asdict, dataclass

from app.voice.config import VoiceSettings
from app.voice.models import have_piper, have_whisper

FIX_MODELS = (
    "On the computer running the app, run `make models` (a few hundred MB), then restart it."
)


@dataclass(frozen=True)
class Component:
    """One part of the voice pipeline."""

    provider: str
    ok: bool
    detail: str
    fix: str = ""


def _deepgram(local: str) -> Component:
    ok = bool(os.environ.get("DEEPGRAM_API_KEY"))
    detail = "Deepgram key set." if ok else "DEEPGRAM_API_KEY is not set."
    fix = "" if ok else f"Set DEEPGRAM_API_KEY, or use the local engine ({local})."
    return Component("deepgram", ok, detail, fix)


def stt_status(s: VoiceSettings) -> Component:
    """Speech recognition."""
    if s.stt == "fake":
        return Component("fake", True, "Fake STT (tests only): it does not hear real speech.")
    if s.stt == "deepgram":
        return _deepgram("VOICE_STT=whisper")
    ok = have_whisper(s.whisper_model)
    detail = (
        f"Whisper {s.whisper_model} is downloaded."
        if ok
        else f"The speech recognition model (Whisper {s.whisper_model}) isn't downloaded."
    )
    return Component("whisper", ok, detail, "" if ok else FIX_MODELS)


def tts_status(s: VoiceSettings, voice: str | None = None) -> Component:
    """Speech synthesis."""
    v = voice or s.voice
    if s.tts == "fake":
        return Component("fake", True, "Fake TTS (tests only): it speaks silence.")
    if s.tts == "deepgram":
        return _deepgram("VOICE_TTS=piper")
    try:
        ok = have_piper(v)
    except KeyError:
        return Component("piper", False, f"Unknown voice {v!r}.", "Pick one in Settings → Voice.")
    detail = f"Voice {v} is downloaded." if ok else f"The assistant's voice ({v}) isn't downloaded."
    return Component("piper", ok, detail, "" if ok else FIX_MODELS)


def voice_status(s: VoiceSettings) -> dict[str, dict[str, object]]:
    """Both components, JSON-ready."""
    return {"stt": asdict(stt_status(s)), "tts": asdict(tts_status(s))}


def explain(err: BaseException, stage: str) -> str:
    """One sentence for the browser about an STT or TTS failure."""
    what = "Speech recognition" if stage == "stt" else "The assistant's voice"
    if isinstance(err, FileNotFoundError):
        return f"{what} isn't installed on the server. {FIX_MODELS}"
    text = str(err).strip() or type(err).__name__
    return f"{what} failed: {text[:200]}"
