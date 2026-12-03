"""From transcript to engine events, with the voice safety rules.

Order for one final transcript:

1. **Self-hearing filter**: drop text that closely matches what the assistant itself said
   recently (echo that got past the browser's echo cancellation).
2. **Layer 1** (rules). If the result is UNKNOWN or OTHER_QUESTION and **layer 2** (Claude) is
   available, ask it (with a timeout). A cooking answer becomes a ``QuestionAnswered`` event.
3. **Barge-in policy**: while the assistant is speaking, only a short whitelist is acted on
   (stop/wait, pause, repeat). Questions that change nothing ("how much time is left?") are
   **held and answered once the assistant stops** (``RouteResult.deferred``). Anything else is
   dropped (it is probably echo or cross-talk).
4. "How much time is left?" is never taken for echo unless it is word for word something the
   assistant just said: the assistant never asks it, and dropping it is what made it "not
   understood" while the assistant was talking.

Low-confidence skip / back / stop session are NOT handled here: the engine asks for a spoken
yes/no itself, so the confirmation is part of the replayable session log.
"""

from __future__ import annotations

import logging
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from rapidfuzz import fuzz

from app.domain.events import EventBase, Intent, QuestionAnswered
from app.domain.recipe import Recipe, Step
from app.voice.intents import (
    IDENTIFY_SLOT,
    ParsedIntent,
    command_from,
    normalize,
    parse_intent,
)
from app.voice.llm_fallback import ClaudeIntentFallback

if TYPE_CHECKING:
    from app.vision.identify import ItemIdentifier

log = logging.getLogger(__name__)

#: Commands honoured while the assistant is talking ("stop" maps to WAIT).
BARGE_IN = frozenset({Intent.WAIT, Intent.PAUSE, Intent.REPEAT})
#: Read-only questions heard while the assistant talks: held, then answered when it stops.
AFTER_SPEECH = frozenset({Intent.TIME_LEFT, Intent.PLAN, Intent.READ_AGAIN})


@dataclass
class SelfHearingFilter:
    """Remembers recent assistant speech and recognizes it when the mic picks it up.

    Long transcripts (>= 3 words) are echo if they fuzzily match a recent utterance
    (partial ratio >= ``threshold``). Short transcripts are echo only if they equal a whole
    sentence the assistant said, and only while it is speaking or within ``tail_s`` after,
    so a user's own "stop" or "done" later on is never dropped.
    """

    window_s: float = 15.0
    tail_s: float = 1.5
    threshold: float = 88.0
    _recent: deque[tuple[float, float, str, list[str]]] = field(default_factory=deque)

    def spoke(self, text: str, start_t: float, end_t: float | None = None) -> None:
        """Record assistant speech (``end_t`` unknown yet: use start + estimate)."""
        norm = normalize(text)
        sentences = [normalize(s) for s in text.replace("!", ".").replace("?", ".").split(".")]
        end = end_t if end_t is not None else start_t + max(0.5, len(norm.split()) / 2.7)
        self._recent.append((start_t, end, norm, [s for s in sentences if s]))

    def ended(self, end_t: float) -> None:
        """Playback of the latest utterance ended at ``end_t`` (from the browser)."""
        if self._recent:
            s, _, n, sents = self._recent[-1]
            self._recent[-1] = (s, end_t, n, sents)

    def is_echo(self, transcript: str, t: float, assistant_speaking: bool) -> bool:
        """Whether ``transcript`` heard at ``t`` is the assistant's own voice."""
        while self._recent and self._recent[0][1] < t - self.window_s:
            self._recent.popleft()
        norm = normalize(transcript)
        if not norm:
            return False
        words = norm.split()
        for start, end, said, sentences in self._recent:
            if start > t:
                continue
            if len(words) >= 3 and fuzz.partial_ratio(norm, said) >= self.threshold:
                return True
            near = assistant_speaking or t <= end + self.tail_s
            if len(words) < 3 and near and norm in sentences:
                return True
        return False

    def is_exact_echo(self, transcript: str, t: float) -> bool:
        """Whether ``transcript`` is, word for word, a recent utterance or one of its
        sentences (the only way a question the assistant never asks can be echo)."""
        norm = normalize(transcript)
        return bool(norm) and any(
            start <= t and (norm == said or norm in sentences)
            for start, _end, said, sentences in self._recent
        )


@dataclass(frozen=True)
class RouteResult:
    """What the router decided for one transcript."""

    parsed: ParsedIntent
    events: list[EventBase]
    accepted: bool
    reason: str
    llm_ms: float | None = None
    #: Heard while the assistant spoke: deliver ``events`` once it stops (``AFTER_SPEECH``).
    deferred: bool = False


Context = Callable[[], tuple[Recipe | None, Step | None]]


class IntentRouter:
    """Transcript -> (policy) -> VoiceCommand / QuestionAnswered events."""

    def __init__(
        self,
        llm: ClaudeIntentFallback | None = None,
        context: Context | None = None,
        echo: SelfHearingFilter | None = None,
        identifier: ItemIdentifier | None = None,
    ) -> None:
        self.llm = llm
        #: Answers "what is this?" from the camera (optional).
        self.identifier = identifier
        self.context = context or (lambda: (None, None))
        self.echo = echo or SelfHearingFilter()

    async def route(
        self, text: str, stt_confidence: float, t: float, assistant_speaking: bool = False
    ) -> RouteResult:
        """Decide what to do with one final transcript heard at time ``t``."""
        parsed = parse_intent(text)
        if self.echo.is_echo(text, t, assistant_speaking) and not (
            parsed.intent in AFTER_SPEECH and not self.echo.is_exact_echo(text, t)
        ):
            p = ParsedIntent(Intent.UNKNOWN, confidence=0.0, layer="none")
            return RouteResult(p, [], False, "self_hearing")
        llm_ms = None
        if parsed.slot == IDENTIFY_SLOT and parsed.intent is Intent.OTHER_QUESTION:
            if assistant_speaking:
                return RouteResult(parsed, [], False, "assistant_speaking")
            if self.identifier is not None:
                answer = await self.identifier.answer(text)
                return RouteResult(parsed, [answer], True, "identified")
            # No camera: the engine's deterministic reply for questions it cannot answer.
            return RouteResult(parsed, [command_from(parsed, text, stt_confidence)], True, "ok")
        if parsed.intent in (Intent.UNKNOWN, Intent.OTHER_QUESTION) and self.llm is not None:
            recipe, step = self.context()
            res = await self.llm.classify(text, recipe, step)
            if res is not None:
                parsed, llm_ms = res.parsed, res.latency_ms
        if assistant_speaking and parsed.intent in AFTER_SPEECH:
            cmd = command_from(parsed, text, stt_confidence)
            return RouteResult(parsed, [cmd], True, "after_speech", llm_ms, deferred=True)
        if assistant_speaking and parsed.intent not in BARGE_IN:
            return RouteResult(parsed, [], False, "assistant_speaking", llm_ms)
        if parsed.intent is Intent.OTHER_QUESTION and parsed.answer:
            ev: EventBase = QuestionAnswered(source="voice", question=text, answer=parsed.answer)
            return RouteResult(parsed, [ev], True, "answered", llm_ms)
        if parsed.intent is Intent.UNKNOWN:
            # Still sent: the engine replies with the deterministic help prompt.
            return RouteResult(
                parsed, [command_from(parsed, text, stt_confidence)], True, "unknown", llm_ms
            )
        return RouteResult(parsed, [command_from(parsed, text, stt_confidence)], True, "ok", llm_ms)
