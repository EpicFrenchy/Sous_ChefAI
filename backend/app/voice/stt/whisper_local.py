"""Local STT with faster-whisper (CTranslate2).

Defaults: ``base.en``, int8 on CPU (float16 on CUDA when ``device=auto`` finds a GPU), greedy
decoding, no conditioning on previous text. Biasing uses Whisper's ``initial_prompt`` with
cooking vocabulary (it fixed "Done." being heard as "Then" in testing), plus faster-whisper's
``hotwords``.

Whisper always encodes a padded 30 s window, so latency is nearly constant per utterance
(about 370 ms for base.en on 4 CPU cores, measured in docs/voice_report.md).
"""

from __future__ import annotations

import asyncio
import math
import os
import time
from typing import Any

from app.voice.audio import F32
from app.voice.models import whisper_model_path
from app.voice.stt.base import SttContext, Transcript
from app.voice.stt.filters import garbage_reason


def _cuda_available() -> bool:
    try:
        import ctranslate2

        return int(ctranslate2.get_cuda_device_count()) > 0
    except Exception:
        return False


class FasterWhisperSTT:
    """faster-whisper provider. Thread-safe for one call at a time (calls are serialized)."""

    name = "whisper"

    def __init__(
        self,
        model: str = "base.en",
        device: str = "auto",
        compute_type: str = "int8",
        beam_size: int = 1,
        cpu_threads: int = 4,
        use_hotwords: bool = True,
    ) -> None:
        from faster_whisper import WhisperModel

        if device == "auto":
            device = "cuda" if _cuda_available() else "cpu"
        if device == "cuda" and compute_type == "int8":
            compute_type = "float16"
        path = whisper_model_path(model)
        if (path / "model.bin").exists():
            src = str(path)
        elif os.environ.get("VOICE_ALLOW_DOWNLOAD") == "1":
            src = model  # faster-whisper downloads it from Hugging Face
        else:
            # Fail fast: a silent multi-minute download in the middle of a session (or a hang
            # without network) looks to the user like "the mic doesn't work".
            raise FileNotFoundError(
                f"Whisper model {model!r} not downloaded (run `make models`, "
                "or set VOICE_ALLOW_DOWNLOAD=1)"
            )
        self.model_name = model
        self.device = device
        self.beam_size = beam_size
        self.use_hotwords = use_hotwords
        self._model: Any = WhisperModel(
            src, device=device, compute_type=compute_type, cpu_threads=cpu_threads
        )
        self._lock = asyncio.Lock()

    def transcribe_sync(self, audio: F32, context: SttContext) -> Transcript:
        """Blocking transcription."""
        t0 = time.perf_counter()
        segments, _info = self._model.transcribe(
            audio,
            language="en",
            beam_size=self.beam_size,
            condition_on_previous_text=False,
            initial_prompt=context.prompt or None,
            hotwords=", ".join(context.hotwords[:40])
            if self.use_hotwords and context.hotwords
            else None,
            without_timestamps=True,
            vad_filter=False,
        )
        segs = list(segments)
        ms = (time.perf_counter() - t0) * 1000
        text = " ".join(s.text.strip() for s in segs).strip()
        if segs:
            avg_lp = sum(s.avg_logprob for s in segs) / len(segs)
            no_speech = max(s.no_speech_prob for s in segs)
            compression = max(s.compression_ratio for s in segs)
        else:
            avg_lp, no_speech, compression = -10.0, 1.0, 0.0
        conf = math.exp(min(0.0, avg_lp)) * (1.0 - no_speech)
        reason = garbage_reason(text, no_speech, avg_lp, compression)
        return Transcript(
            text=text,
            confidence=round(conf, 3),
            stt_ms=round(ms, 1),
            audio_s=round(len(audio) / 16000, 3),
            provider=f"whisper:{self.model_name}",
            rejected=reason,
            stats={
                "avg_logprob": round(avg_lp, 3),
                "no_speech_prob": round(no_speech, 3),
                "compression_ratio": round(compression, 3),
            },
        )

    async def transcribe(self, audio: F32, context: SttContext) -> Transcript:
        """Run in a worker thread so the event loop keeps streaming audio."""
        async with self._lock:
            return await asyncio.to_thread(self.transcribe_sync, audio, context)
