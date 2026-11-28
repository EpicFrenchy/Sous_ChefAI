"""Reject empty and garbage transcripts.

Whisper is known to "hallucinate" fluent text on silence or noise (YouTube-style closers,
subtitles credits, single filler words, music symbols). These are dropped before intent
parsing so noise never becomes a command. Rules:

1. Exact (normalized) match against known hallucination phrases.
2. Decoder statistics: very high no-speech probability with low log-probability, or a high
   compression ratio (repetition loops).
3. No letters at all (punctuation, music symbols).
"""

from __future__ import annotations

import re

HALLUCINATIONS = frozenset(
    {
        "you", "thank you", "thanks", "thank you very much", "thanks for watching",
        "thank you for watching", "thank you so much for watching", "please subscribe",
        "subscribe", "like and subscribe", "bye", "bye bye", "goodbye", "see you next time",
        "see you in the next video", "subtitles by the amara org community",
        "transcription by castingwords", "i'm sorry", "so", "the", "uh", "um", "hmm",
        "mm", "oh", "ah", "music", "applause", "silence", "foreign", "you're welcome",
    }
)  # fmt: skip

MAX_NO_SPEECH = 0.6
MIN_LOGPROB_WITH_NO_SPEECH = -1.0
MIN_LOGPROB = -1.5
MAX_COMPRESSION = 2.4


def normalize(text: str) -> str:
    """Lowercase, strip punctuation and brackets, collapse spaces."""
    t = re.sub(r"[\[\]()♪♫*]", " ", text.lower())
    t = re.sub(r"[^\w\s']", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def garbage_reason(
    text: str,
    no_speech_prob: float = 0.0,
    avg_logprob: float = 0.0,
    compression_ratio: float = 1.0,
) -> str | None:
    """Why ``text`` should be rejected, or None if it looks like real speech."""
    norm = normalize(text)
    if not norm:
        return "empty"
    if not re.search(r"[a-z]", norm):
        return "no_letters"
    if norm in HALLUCINATIONS:
        return "known_hallucination"
    if no_speech_prob > MAX_NO_SPEECH and avg_logprob < MIN_LOGPROB_WITH_NO_SPEECH:
        return "no_speech"
    if avg_logprob < MIN_LOGPROB:
        return "low_logprob"
    if compression_ratio > MAX_COMPRESSION:
        return "repetitive"
    return None
