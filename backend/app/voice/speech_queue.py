"""Priority speech queue: engine ``Speak`` actions -> TTS -> audio to the browser.

Rules (docs/engine_rules.md §9, refined for real playback):

- Text is split into sentences; each sentence is one playback unit (its own ``utt_id``).
  The browser reports ``started`` / ``ended`` / ``interrupted`` per unit; if it never reports,
  a unit counts as finished after its duration plus ``playback_margin_s``.
- **SAFETY** interrupts anything immediately. An interrupted instruction is dropped (the engine
  follows a timer alert with its own "Back to step N" reminder).
- **CORRECTION** interrupts an instruction, which **resumes from the interrupted sentence**
  afterwards. It interrupts and drops cues and chatter.
- **Cues never queue behind long instructions**: a cue that arrives during an instruction plays
  at the next sentence boundary, then the instruction continues.
- A queued cue is dropped when a newer cue, a correction or a safety alert arrives: it would be
  stale ("almost there" after "almost there"). A following instruction does not drop it, so
  "Skipping this step." still plays before the next step's announcement.
- **CHATTER** is dropped if anything is playing or queued.
- A new step announcement (keys ``step``, ``review``, ``finished``) cancels a stale one still
  playing or queued.
- ``barge_in()`` (user said stop/wait) stops playback and clears everything except SAFETY.

Text is normalized for speech (``normalize_for_speech``) only here; the display text stays
as the engine wrote it.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

import numpy as np

from app.domain.actions import Speak, SpeechPriority
from app.events.clock import Clock
from app.voice.audio import float_to_pcm16
from app.voice.normalize import normalize_for_speech, split_sentences
from app.voice.protocol import server_message
from app.voice.readiness import explain
from app.voice.transport import Outbox
from app.voice.tts.base import TTSProvider

log = logging.getLogger(__name__)
P = SpeechPriority

STEP_KEYS = frozenset({"step", "review", "finished"})
RATE_STEP, RATE_MIN, RATE_MAX = 0.15, 0.7, 1.45
VOLUME_STEP, VOLUME_MIN, VOLUME_MAX = 0.25, 0.25, 2.0


class SpeechListener(Protocol):
    """Notified as the assistant starts and stops speaking (turn-taking, self-hearing)."""

    def speech_started(self, text: str, t: float) -> None:
        """A sentence started playing."""

    def speech_ended(self, t: float) -> None:
        """Playback stopped (ended or interrupted)."""


@dataclass
class _Item:
    seq: int
    speak: Speak
    sentences: list[str]
    queued_at: float
    next_idx: int = 0

    @property
    def priority(self) -> SpeechPriority:
        return self.speak.priority

    def rank(self) -> float:
        # A cue jumps ahead of instructions at sentence boundaries (never cut mid-sentence).
        return 35.0 if self.priority is P.CUE else float(self.priority)


@dataclass
class _Playing:
    item: _Item
    idx: int
    utt_id: int
    done: asyncio.Event = field(default_factory=asyncio.Event)
    outcome: str | None = None
    sent_at: float | None = None


@dataclass
class SpeechStats:
    """Counters for tests and metrics."""

    played: int = 0
    interrupted: int = 0
    dropped: int = 0
    resumed: int = 0
    timeouts: int = 0


class SpeechQueue:
    """Per-session speech output."""

    def __init__(
        self,
        tts: TTSProvider,
        outbox: Outbox,
        clock: Clock,
        voice: str,
        rate: float = 1.0,
        volume: float = 1.0,
        playback_margin_s: float = 1.5,
        chunk_ms: int = 100,
        on_metric: Callable[[str, float], None] | None = None,
    ) -> None:
        self.tts = tts
        self.outbox = outbox
        self._last_tts_error = float("-inf")
        self.clock = clock
        self.voice = voice
        self.rate = rate
        self.volume = volume
        self.playback_margin_s = playback_margin_s
        self.chunk_ms = chunk_ms
        self.on_metric = on_metric
        self.listeners: list[SpeechListener] = []
        self.stats = SpeechStats()
        self.log: list[tuple[str, str]] = []  # (event, text) for tests and debugging
        self._queue: list[_Item] = []
        self._current: _Playing | None = None
        self._seq = itertools.count()
        self._utt = itertools.count(1)
        self._worker: asyncio.Task[None] | None = None

    # --- public API -------------------------------------------------------------------
    @property
    def speaking(self) -> bool:
        """Whether assistant audio is playing (or about to)."""
        return self._current is not None

    async def say(self, speak: Speak) -> None:
        """Queue an engine Speak action, applying preemption rules."""
        p = speak.priority
        sentences = split_sentences(speak.text)
        if not sentences:
            return
        cur = self._current
        if p is P.CHATTER and (cur is not None or self._queue):
            self._drop(speak.text, "chatter_busy")
            return
        if speak.key in STEP_KEYS:
            for q in [q for q in self._queue if q.speak.key in STEP_KEYS]:
                self._queue.remove(q)
                self._drop(q.speak.text, "stale_step")
            if cur is not None and cur.item.speak.key in STEP_KEYS:
                await self._interrupt(cur, resume=False, reason="stale_step")
                cur = None
        if p is P.CUE or p > P.INSTRUCTION:
            for q in [q for q in self._queue if q.priority is P.CUE]:
                self._queue.remove(q)
                self._drop(q.speak.text, "stale_cue")
        if (
            cur is not None
            and p > cur.item.priority
            and not (p is P.CUE and cur.item.priority is P.INSTRUCTION)
        ):
            resume = p is P.CORRECTION and cur.item.priority is P.INSTRUCTION
            await self._interrupt(cur, resume=resume, reason=f"preempted_by_{p.name.lower()}")
        self._queue.append(_Item(next(self._seq), speak, sentences, self.clock.monotonic()))
        self._kick()

    async def barge_in(self) -> None:
        """User said stop/wait: stop now, keep only SAFETY items."""
        for q in [q for q in self._queue if q.priority is not P.SAFETY]:
            self._queue.remove(q)
            self._drop(q.speak.text, "barge_in")
        cur = self._current
        if cur is not None and cur.item.priority is not P.SAFETY:
            await self._interrupt(cur, resume=False, reason="barge_in")

    async def on_playback(self, event: str, utt_id: int) -> None:
        """Browser playback report."""
        cur = self._current
        if cur is None or cur.utt_id != utt_id:
            return
        now = self.clock.monotonic()
        if event == "started":
            if cur.idx == 0 and self.on_metric:
                self.on_metric("playback_start", (now - cur.item.queued_at) * 1000)
            return
        if cur.outcome is None:
            cur.outcome = "ended" if event == "ended" else "interrupted"
        cur.done.set()

    async def adjust(self, rate_step: int = 0, volume_step: int = 0) -> None:
        """Apply an AdjustSpeech action."""
        if rate_step:
            self.rate = round(min(RATE_MAX, max(RATE_MIN, self.rate + RATE_STEP * rate_step)), 3)
        if volume_step:
            self.volume = round(
                min(VOLUME_MAX, max(VOLUME_MIN, self.volume + VOLUME_STEP * volume_step)), 3
            )
            await self.outbox.json(server_message("volume", gain=self.volume))

    async def idle(self) -> None:
        """Wait until nothing is playing or queued (tests, offline runs)."""
        while self._worker is not None and not self._worker.done():
            await asyncio.sleep(0)
            await asyncio.wait({self._worker}, timeout=0.01)

    async def close(self) -> None:
        """Stop everything."""
        self._queue.clear()
        if self._current is not None:
            await self._interrupt(self._current, resume=False, reason="closed")
        if self._worker is not None:
            self._worker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._worker

    # --- internals --------------------------------------------------------------------
    def _drop(self, text: str, reason: str) -> None:
        self.stats.dropped += 1
        self.log.append((f"dropped:{reason}", text))

    async def _interrupt(self, cur: _Playing, resume: bool, reason: str) -> None:
        if cur.outcome is not None:
            return
        cur.outcome = "interrupted"
        self.stats.interrupted += 1
        self.log.append((f"interrupted:{reason}", cur.item.sentences[cur.idx]))
        if resume:
            cur.item.next_idx = cur.idx
            self._queue.append(cur.item)
            self.stats.resumed += 1
        await self.outbox.json(server_message("stop_audio", utt_ids=[cur.utt_id], reason=reason))
        cur.done.set()

    def _kick(self) -> None:
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._run())

    def _next(self) -> _Item | None:
        if not self._queue:
            return None
        best = max(self._queue, key=lambda i: (i.rank(), -i.seq))
        self._queue.remove(best)
        return best

    async def _run(self) -> None:
        while (item := self._next()) is not None:
            await self._play_sentence(item)

    async def _play_sentence(self, item: _Item) -> None:
        idx = item.next_idx
        text = item.sentences[idx]
        cur = _Playing(item, idx, next(self._utt))
        self._current = cur
        t0 = self.clock.monotonic()
        try:
            audio = await self.tts.synthesize(normalize_for_speech(text), self.voice, self.rate)
        except Exception as e:
            log.exception("TTS failed for %r", text)
            self._current = None
            now = self.clock.monotonic()
            if now - self._last_tts_error >= 10.0:  # don't flood the browser sentence by sentence
                self._last_tts_error = now
                await self.outbox.json(
                    server_message(
                        "error", code="tts_failed", message=explain(e, "tts"), fatal=False
                    )
                )
            return
        if self.on_metric:
            self.on_metric("tts", (self.clock.monotonic() - t0) * 1000)
        if cur.outcome is not None:  # preempted while synthesizing
            self._current = None
            return
        await self._send(cur, text, audio.samples, audio.sample_rate)
        if idx == 0 and self.on_metric:
            self.on_metric("first_audio", (self.clock.monotonic() - item.queued_at) * 1000)
        for listener in self.listeners:
            listener.speech_started(text, self.clock.monotonic())
        await self._wait_done(cur, audio.duration_s + self.playback_margin_s)
        for listener in self.listeners:
            listener.speech_ended(self.clock.monotonic())
        if self._current is cur:
            self._current = None
        if cur.outcome in ("ended", "timeout"):
            self.stats.played += 1
            self.log.append(("played", text))
            if idx + 1 < len(item.sentences):
                item.next_idx = idx + 1
                self._queue.append(item)

    async def _send(self, cur: _Playing, text: str, samples: np.ndarray, rate: int) -> None:
        item = cur.item
        await self.outbox.json(
            server_message(
                "speak",
                utt_id=cur.utt_id,
                text=text,
                priority=item.priority.name.lower(),
                key=item.speak.key,
                sample_rate=rate,
                sentence=cur.idx,
                sentences=len(item.sentences),
            ),
            keep=item.priority is P.SAFETY,
        )
        step = max(1, rate * self.chunk_ms // 1000)
        n = len(samples)
        for start in range(0, max(n, 1), step):
            chunk = samples[start : start + step]
            await self.outbox.audio(cur.utt_id, float_to_pcm16(chunk), last=start + step >= n)
        await self.outbox.json(server_message("speak_end", utt_id=cur.utt_id))
        cur.sent_at = self.clock.monotonic()

    async def _wait_done(self, cur: _Playing, timeout_s: float) -> None:
        waiter = asyncio.ensure_future(cur.done.wait())
        sleeper = asyncio.ensure_future(self.clock.sleep(timeout_s))
        try:
            await asyncio.wait({waiter, sleeper}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            waiter.cancel()
            sleeper.cancel()
        if cur.outcome is None:
            cur.outcome = "timeout"
            self.stats.timeouts += 1
