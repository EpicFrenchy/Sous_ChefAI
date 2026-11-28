"""Local TTS with Piper (ONNX). Default voice ``en_US-joe-medium`` (dataset CC0).

Piper renders about 30x faster than real time on this project's 4-core CPU (3.7 s of speech in
125 ms), so per-sentence synthesis keeps first-audio latency low. Rate maps to Piper's
``length_scale`` (1 / rate).
"""

from __future__ import annotations

import asyncio
from typing import Any

import numpy as np

from app.voice.models import piper_voice_paths
from app.voice.tts.base import TtsAudio


class PiperTTS:
    """Piper provider; voices load lazily and stay in memory."""

    name = "piper"

    def __init__(self) -> None:
        self._voices: dict[str, Any] = {}
        self._lock = asyncio.Lock()

    def _voice(self, name: str) -> Any:
        if name not in self._voices:
            from piper import PiperVoice

            onnx, _cfg = piper_voice_paths(name)
            if not onnx.exists():
                raise FileNotFoundError(f"Piper voice {name} not downloaded (run `make models`)")
            self._voices[name] = PiperVoice.load(str(onnx))
        return self._voices[name]

    def synthesize_sync(
        self, text: str, voice: str, rate: float, deterministic: bool = False
    ) -> TtsAudio:
        """Blocking synthesis.

        Piper (VITS) samples noise internally, so by default each rendering of a sentence is
        slightly different, which sounds natural. ``deterministic=True`` zeroes the noise scales
        for reproducible test audio.
        """
        from piper import SynthesisConfig

        v = self._voice(voice)
        cfg = SynthesisConfig(length_scale=1.0 / max(0.5, min(2.0, rate)))
        if deterministic:
            cfg = SynthesisConfig(length_scale=cfg.length_scale, noise_scale=0.0, noise_w_scale=0.0)
        chunks = list(v.synthesize(text, syn_config=cfg))
        if not chunks:
            return TtsAudio(np.zeros(0, np.float32), 22050)
        x = np.concatenate([c.audio_float_array for c in chunks]).astype(np.float32)
        return TtsAudio(x, int(chunks[0].sample_rate))

    async def synthesize(self, text: str, voice: str, rate: float) -> TtsAudio:
        """Synthesize in a worker thread."""
        async with self._lock:
            return await asyncio.to_thread(self.synthesize_sync, text, voice, rate)
