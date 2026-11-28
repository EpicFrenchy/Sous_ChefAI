"""Where voice models live, and which ones we know about."""

from __future__ import annotations

import os
from pathlib import Path

VENDORED = Path(__file__).resolve().parent / "models"
SILERO_VAD_ONNX = VENDORED / "silero_vad.onnx"

#: faster-whisper size -> Hugging Face repo.
WHISPER_MODELS = {
    "tiny.en": "Systran/faster-whisper-tiny.en",
    "base.en": "Systran/faster-whisper-base.en",
    "small.en": "Systran/faster-whisper-small.en",
    "distil-small.en": "Systran/faster-distil-whisper-small.en",
}

#: Piper voice name -> path inside rhasspy/piper-voices (without extension).
PIPER_VOICES = {
    # Assistant voice (default). Dataset license: CC0, so it is safe for a product and for
    # committed audio fixtures.
    "en_US-joe-medium": "en/en_US/joe/medium/en_US-joe-medium",
    # Synthesizes the simulated *user* in tests and the noise harness, so assistant and user are
    # different speakers. Dataset license: CC BY-NC-SA 4.0. Generated at test time only;
    # never committed, never shipped.
    "en_US-ryan-medium": "en/en_US/ryan/medium/en_US-ryan-medium",
    # Second simulated user (female) for the noise harness; test-time only, never committed.
    "en_US-amy-medium": "en/en_US/amy/medium/en_US-amy-medium",
}

DEFAULT_VOICE = "en_US-joe-medium"
TEST_USER_VOICE = "en_US-ryan-medium"
TEST_USER_VOICES = ("en_US-ryan-medium", "en_US-amy-medium")


def model_dir() -> Path:
    """Model cache root (``$SOUS_CHEF_MODELS`` or ``~/.cache/sous_chef/models``)."""
    return Path(os.environ.get("SOUS_CHEF_MODELS", Path.home() / ".cache" / "sous_chef" / "models"))


def whisper_model_path(size: str) -> Path:
    """Local directory for a faster-whisper model."""
    return model_dir() / "whisper" / size


def piper_voice_paths(voice: str) -> tuple[Path, Path]:
    """(onnx, json) paths for a Piper voice."""
    rel = PIPER_VOICES[voice]
    base = model_dir() / "piper" / rel
    return base.with_suffix(".onnx"), Path(str(base) + ".onnx.json")


def have_whisper(size: str = "base.en") -> bool:
    """Whether a whisper model is downloaded."""
    return (whisper_model_path(size) / "model.bin").exists()


def have_piper(voice: str = DEFAULT_VOICE) -> bool:
    """Whether a Piper voice is downloaded."""
    onnx, cfg = piper_voice_paths(voice)
    return onnx.exists() and cfg.exists()
