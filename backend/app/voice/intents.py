"""Deterministic keyword/regex intent parser for transcribed speech.

Rules are tried in order; the first match wins. If nothing matches, an optional ``IntentFallback``
(e.g. an LLM) may classify the text. That fallback is the ONLY LLM touchpoint in the voice path,
and it only produces an intent. It never produces the words the assistant speaks (design
decision 5). No fallback is wired by default.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Protocol

from app.domain.events import Intent, VoiceCommand

_NUMBERS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15,
    "twenty": 20, "thirty": 30, "forty": 40, "forty-five": 45, "sixty": 60, "ninety": 90,
}  # fmt: skip
_UNIT_S = {"second": 1, "sec": 1, "minute": 60, "min": 60, "hour": 3600}


@dataclass(frozen=True)
class ParsedIntent:
    """Result of parsing one utterance."""

    intent: Intent
    slot: str | None = None
    value: float | None = None


class IntentFallback(Protocol):
    """Classifier for utterances the rules do not understand (e.g. an LLM)."""

    def classify(self, text: str) -> ParsedIntent | None:
        """Return an intent, or None to keep UNKNOWN."""


def _num(tok: str) -> float | None:
    tok = tok.strip().lower()
    if re.fullmatch(r"\d+(?:\.\d+)?", tok):
        return float(tok)
    return float(_NUMBERS[tok]) if tok in _NUMBERS else None


_TIMER = re.compile(
    r"\bset (?:a |the )?timer for (?P<n>[\w.-]+) (?P<u>second|sec|minute|min|hour)s?"
    r"(?: for (?:the )?(?P<label>[\w ]+))?"
)
_TIMER_HALF_HOUR = re.compile(r"\bset (?:a |the )?timer for half an hour\b")
_CANCEL = re.compile(r"\bcancel (?:the )?(?P<label>[\w ]+?)?\s*timer\b")
_OVERRIDE = re.compile(
    r"^(?:no[,.!]?\s+)?(?:this|that|it)(?: one)?(?: is|'s)(?: actually)? (?:the |a |an |my )?"
    r"(?P<what>[\w ]+?)[.!]?$"
)

_RULES: list[tuple[Intent, re.Pattern[str]]] = [
    (Intent.STOP_SESSION, re.compile(r"\b(stop cooking|end (the )?session|quit|exit)\b")),
    (
        Intent.TIME_LEFT,
        re.compile(r"\b(time left|how long|how much (more )?time|time remaining)\b"),
    ),
    (Intent.REPEAT, re.compile(r"\b(repeat|say (that|it) again|what did you say|come again)\b")),
    (Intent.CLOSE_ENOUGH, re.compile(r"\b(close enough|good enough|that'?s fine|near enough)\b")),
    (Intent.REMOVE_SOME, re.compile(r"\b(remove some|take (some|a little) out|too much)\b")),
    (Intent.BACK, re.compile(r"\b(go back|previous( step)?|back up|last step)\b|^back$")),
    (Intent.SKIP, re.compile(r"\b(skip|next step|move on)\b")),
    (Intent.PAUSE, re.compile(r"\b(pause)\b")),
    (Intent.RESUME, re.compile(r"\b(resume|i'?m back|unpause)\b")),
    (Intent.WAIT, re.compile(r"\b(wait|hold on|one (sec|second|moment)|just a (sec|second))\b")),
    (Intent.CONTINUE, re.compile(r"\b(continue|go on|carry on|keep going|go ahead)\b")),
    (Intent.DONE, re.compile(r"\b(done|finished|ready|it'?s in|all in|added it)\b")),
    (Intent.START, re.compile(r"\b(start|begin|let'?s (go|cook))\b")),
]


def parse_intent(text: str, fallback: IntentFallback | None = None) -> ParsedIntent:
    """Parse a transcribed utterance into an intent (deterministic)."""
    t = text.strip().lower()
    if _TIMER_HALF_HOUR.search(t):
        return ParsedIntent(Intent.SET_TIMER, value=1800.0)
    m = _TIMER.search(t)
    if m:
        n = _num(m.group("n"))
        if n is not None:
            label = m.group("label").strip().title() if m.group("label") else None
            return ParsedIntent(Intent.SET_TIMER, slot=label, value=n * _UNIT_S[m.group("u")])
    m = _CANCEL.search(t)
    if m:
        label = (m.group("label") or "").strip() or None
        return ParsedIntent(Intent.CANCEL_TIMER, slot=label)
    for intent, pat in _RULES:
        if pat.search(t):
            return ParsedIntent(intent)
    # Last, so fixed phrases win: "that's close enough" / "it's done" are not overrides.
    m = _OVERRIDE.match(t)
    if m:
        return ParsedIntent(Intent.OVERRIDE_CONTAINER, slot=m.group("what").strip())
    if fallback is not None:
        got = fallback.classify(text)
        if got is not None:
            return got
    return ParsedIntent(Intent.UNKNOWN)


def to_command(text: str, fallback: IntentFallback | None = None) -> VoiceCommand:
    """Parse text into an (unstamped) VoiceCommand event."""
    p = parse_intent(text, fallback)
    return VoiceCommand(source="voice", intent=p.intent, text=text, slot=p.slot, value=p.value)
