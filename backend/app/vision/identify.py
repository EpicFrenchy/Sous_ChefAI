"""Answers "what is this?" from what the camera sees, most reliable source first:

1. the presented ArUco container (reliable, design decision 1);
2. the optional packaged-item detector's stable label (``app/vision/packaged.py``);
3. an on-demand vision LLM (``VisionFallback``), only when asked or prefetched after persistent
   low detector confidence. Never continuous: answers are cached by a perceptual hash of the
   frame and calls are rate-limited (``min_interval_s``, ``max_calls``).

Answers are worded by templates in ``app/engine/templates.py``; the LLM supplies only a short
noun phrase. The result is a ``QuestionAnswered`` event, which the engine speaks without changing
state.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

import cv2
import numpy as np

from app.domain.events import QuestionAnswered
from app.engine import templates as T
from app.events.clock import Clock
from app.vision.camera import Image, ImageFrame, encode_jpeg
from app.vision.markers import ContainerRecognizer
from app.vision.packaged import PackagedItemDetector

log = logging.getLogger(__name__)


class VisionFallback(Protocol):
    """Names the item in a JPEG crop with a short noun phrase, or None if unsure."""

    async def name_item(self, jpeg: bytes) -> str | None:
        """One call."""


def dhash(img: Image, size: int = 8) -> int:
    """64-bit difference hash (robust to small changes) for caching."""
    grey = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    small = cv2.resize(grey, (size + 1, size), interpolation=cv2.INTER_AREA)
    bits = (small[:, 1:] > small[:, :-1]).flatten()
    return int(sum(1 << i for i, b in enumerate(bits) if b))


@dataclass(frozen=True)
class Identification:
    """What the item is and how we know."""

    label: str | None
    source: str  # marker | packaged | llm | none
    answer: str


class ItemIdentifier:
    """Combines the sources; holds the latest frame (set it from the pipeline)."""

    def __init__(
        self,
        clock: Clock,
        recognizer: ContainerRecognizer | None = None,
        packaged: PackagedItemDetector | None = None,
        fallback: VisionFallback | None = None,
        *,
        min_interval_s: float = 10.0,
        max_calls: int = 30,
        cache_distance: int = 6,
        timeout_s: float = 6.0,
    ) -> None:
        self.clock = clock
        self.recognizer = recognizer
        self.packaged = packaged
        self.fallback = fallback
        self.min_interval_s = min_interval_s
        self.max_calls = max_calls
        self.cache_distance = cache_distance
        self.timeout_s = timeout_s
        self.latest: ImageFrame | None = None
        self.calls = 0
        self._last_call: float | None = None
        self._cache: list[tuple[int, str | None]] = []

    def observe(self, frame: ImageFrame) -> None:
        """Remember the newest frame (pipeline ``on_result`` hook)."""
        self.latest = frame

    def _cached(self, h: int) -> tuple[bool, str | None]:
        for k, v in self._cache:
            if bin(k ^ h).count("1") <= self.cache_distance:
                return True, v
        return False, None

    async def ask_fallback(self, frame: ImageFrame) -> tuple[bool, str | None]:
        """(asked_or_cached, name). Respects cache and rate limit."""
        if self.fallback is None:
            return False, None
        h = dhash(frame.image)
        hit, name = self._cached(h)
        if hit:
            return True, name
        now = self.clock.monotonic()
        if self.calls >= self.max_calls or (
            self._last_call is not None and now - self._last_call < self.min_interval_s
        ):
            log.info("vision fallback rate-limited")
            return False, None
        self.calls += 1
        self._last_call = now
        try:
            jpeg = encode_jpeg(_center_crop(frame.image), 85)
            name = await asyncio.wait_for(self.fallback.name_item(jpeg), self.timeout_s)
        except Exception as e:  # network, timeout, refusal: degrade to "can't tell"
            log.warning("vision fallback failed: %s", e)
            return False, None
        self._cache.append((h, name))
        return True, name

    async def prefetch(self, frame: ImageFrame) -> None:
        """Warm the cache after persistent low confidence (never speaks)."""
        await self.ask_fallback(frame)

    async def identify(self) -> Identification:
        """Best answer for the current view."""
        rec = self.recognizer
        if rec is not None and rec.presented is not None:
            label = rec.registry.label(rec.presented)
            return Identification(label, "marker", T.WHAT_IS_THIS_MARKER.format(label=label))
        if self.packaged is not None and self.packaged.stable:
            label = self.packaged.stable.replace("_", " ")
            return Identification(label, "packaged", T.WHAT_IS_THIS_PACKAGED.format(label=label))
        if self.latest is not None:
            asked, name = await self.ask_fallback(self.latest)
            if asked and name:
                return Identification(name, "llm", T.WHAT_IS_THIS_GUESS.format(label=name))
        return Identification(None, "none", T.WHAT_IS_THIS_UNKNOWN)

    async def answer(self, question: str) -> QuestionAnswered:
        """The event for a "what is this?" question."""
        ident = await self.identify()
        log.info("what-is-this: %s via %s", ident.label, ident.source)
        return QuestionAnswered(source="vision", question=question, answer=ident.answer)

    def prefetch_from_thread(self, loop: asyncio.AbstractEventLoop) -> Callable[[ImageFrame], None]:
        """A callback for ``PackagedItemDetector.on_persistent_low`` (called in a worker)."""

        def cb(frame: ImageFrame) -> None:
            loop.call_soon_threadsafe(lambda: loop.create_task(self.prefetch(frame)))

        return cb


def _center_crop(img: Image, frac: float = 0.7) -> Image:
    """The central part of the frame (where a held item usually is), at most 768 px."""
    h, w = img.shape[:2]
    ch, cw = int(h * frac), int(w * frac)
    y0, x0 = (h - ch) // 2, (w - cw) // 2
    crop = img[y0 : y0 + ch, x0 : x0 + cw]
    s = 768 / max(ch, cw)
    if s < 1:
        crop = np.asarray(
            cv2.resize(crop, (int(cw * s), int(ch * s)), interpolation=cv2.INTER_AREA),
            dtype=np.uint8,
        )
    out: Image = np.ascontiguousarray(crop)
    return out


_NAME_PROMPT = (
    "You help a cook who is holding up a kitchen item to a camera. Name the item in at most five "
    "words as a lowercase noun phrase, such as 'a carton of eggs' or 'a stick of butter'. If you "
    "cannot tell, reply exactly: unknown. Reply with the phrase only."
)


class ClaudeVisionFallback:
    """``VisionFallback`` using Claude (needs Anthropic credentials; tested with fakes)."""

    def __init__(
        self, client: Any | None = None, model: str = "claude-opus-5-5", timeout_s: float = 6.0
    ) -> None:
        if client is None:
            import anthropic

            client = anthropic.AsyncAnthropic(max_retries=0, timeout=timeout_s)
        self.client: Any = client
        self.model = model

    async def name_item(self, jpeg: bytes) -> str | None:
        """One short identification."""
        resp = await self.client.beta.messages.create(
            model=self.model,
            max_tokens=256,
            output_config={"effort": "low"},
            system=_NAME_PROMPT,
            messages=[
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "image",
                            "source": {
                                "type": "base64",
                                "media_type": "image/jpeg",
                                "data": base64.standard_b64encode(jpeg).decode("ascii"),
                            },
                        },
                        {"type": "text", "text": "What is this item?"},
                    ],
                }
            ],
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        if resp.stop_reason == "refusal":
            return None
        text = " ".join(b.text for b in resp.content if b.type == "text").strip().lower()
        text = re.sub(r"[^a-z0-9 ,'-]", "", text).strip()
        if not text or text == "unknown" or len(text.split()) > 6:
            return None
        return text
