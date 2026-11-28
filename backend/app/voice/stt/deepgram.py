"""Deepgram cloud STT adapter (pre-recorded endpoint, one request per utterance).

Enabled with ``VOICE_STT=deepgram`` and ``DEEPGRAM_API_KEY``. Biasing uses Deepgram's
``keyterm`` parameter (Nova-3). Tested against recorded response shapes with a fake transport;
not exercised live in this repo's CI (no key). Tradeoffs are in docs/voice_choices.md.
"""

from __future__ import annotations

import io
import os
import time
from typing import Any

import httpx

from app.voice.audio import F32, write_wav
from app.voice.stt.base import SttContext, Transcript
from app.voice.stt.filters import garbage_reason

API_URL = "https://api.deepgram.com/v1/listen"


class DeepgramSTT:
    """Deepgram Nova-3 over HTTPS."""

    name = "deepgram"

    def __init__(
        self,
        api_key: str | None = None,
        model: str = "nova-3",
        client: httpx.AsyncClient | None = None,
        timeout_s: float = 5.0,
    ) -> None:
        key = api_key or os.environ.get("DEEPGRAM_API_KEY", "")
        if not key:
            raise RuntimeError("DEEPGRAM_API_KEY is not set")
        self.model = model
        self._client = client or httpx.AsyncClient(timeout=timeout_s)
        self._headers = {"Authorization": f"Token {key}", "Content-Type": "audio/wav"}

    def params(self, context: SttContext) -> list[tuple[str, str | int | float | bool | None]]:
        """Query parameters, including key terms for biasing."""
        p: list[tuple[str, str | int | float | bool | None]] = [
            ("model", self.model),
            ("language", "en"),
            ("punctuate", "true"),
            ("smart_format", "false"),
        ]
        p += [("keyterm", k) for k in context.hotwords[:50]]
        return p

    async def transcribe(self, audio: F32, context: SttContext) -> Transcript:
        """POST the utterance as WAV and parse the best alternative."""
        buf = io.BytesIO()
        write_wav(buf, audio, 16000)
        t0 = time.perf_counter()
        r = await self._client.post(
            API_URL, params=self.params(context), headers=self._headers, content=buf.getvalue()
        )
        ms = (time.perf_counter() - t0) * 1000
        r.raise_for_status()
        data: Any = r.json()
        alt = data["results"]["channels"][0]["alternatives"][0]
        text = str(alt.get("transcript", "")).strip()
        conf = float(alt.get("confidence", 0.0))
        return Transcript(
            text=text,
            confidence=round(conf, 3),
            stt_ms=round(ms, 1),
            audio_s=round(len(audio) / 16000, 3),
            provider=f"deepgram:{self.model}",
            rejected=garbage_reason(text),
        )
