"""Deepgram Aura TTS adapter (cloud alternative). Enabled with ``VOICE_TTS=deepgram`` and
``DEEPGRAM_API_KEY``. Requests raw 16-bit PCM (``encoding=linear16``, ``container=none``).

``voice`` is the Aura model name (e.g. ``aura-2-thalia-en``). The speaking rate is not sent
(not verified against Deepgram's API in this project); slower/faster only affects Piper.
Tested with a fake transport only (no key in this project).
"""

from __future__ import annotations

import os

import httpx

from app.voice.audio import pcm16_to_float
from app.voice.tts.base import TtsAudio

API_URL = "https://api.deepgram.com/v1/speak"
DEFAULT_VOICE = "aura-2-thalia-en"


class DeepgramTTS:
    """Deepgram Aura over HTTPS."""

    name = "deepgram"

    def __init__(
        self,
        api_key: str | None = None,
        sample_rate: int = 24000,
        client: httpx.AsyncClient | None = None,
        timeout_s: float = 5.0,
    ) -> None:
        key = api_key or os.environ.get("DEEPGRAM_API_KEY", "")
        if not key:
            raise RuntimeError("DEEPGRAM_API_KEY is not set")
        self.sample_rate = sample_rate
        self._client = client or httpx.AsyncClient(timeout=timeout_s)
        self._headers = {"Authorization": f"Token {key}", "Content-Type": "application/json"}

    async def synthesize(self, text: str, voice: str, rate: float) -> TtsAudio:
        """POST the text, receive raw PCM."""
        model = voice if voice.startswith("aura") else DEFAULT_VOICE
        params: dict[str, str | int] = {
            "model": model,
            "encoding": "linear16",
            "container": "none",
            "sample_rate": self.sample_rate,
        }
        r = await self._client.post(
            API_URL, params=params, headers=self._headers, json={"text": text}
        )
        r.raise_for_status()
        return TtsAudio(pcm16_to_float(r.content), self.sample_rate)
