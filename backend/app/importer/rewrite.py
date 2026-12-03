"""Rewrite source instructions into short plain-language steps.

Copyright care: we keep the ingredient list (facts) and store our own concise wording of each
step, never the source's prose. With an LLM configured, ``llm.py`` rewrites. Without one, this
deterministic simplifier compresses into recipe-card style: it drops personal asides, filler,
parentheticals, reasons, first-person sentences and articles, keeps the imperative actions,
times, temperatures and doneness cues, and caps length. Short factual commands ("Preheat the
oven to 180°C") can remain close to the source; procedures and facts are not protected
expression, the storytelling around them is.
"""

from __future__ import annotations

import re

_FILLER = [
    r"\b(?:i|we)\s+(?:like|love|prefer|always|usually|tend)\s+to\s+",
    r"\byou(?:'ll| will)?\s+(?:want|need)\s+to\s+",
    r"\bgo ahead and\s+",
    r"\bfeel free to\s+",
    r"\b(?:make|be) sure (?:to|that you)\s+",
    r"\bdon't forget to\s+",
    r"\bit's time to\s+",
    r"\bsimply\s+",
    r"\bjust\s+",
    r"\breally\s+",
    r"\bbasically,?\s+",
    r"\bof course,?\s+",
    r"\bhonestly,?\s+",
    r"\bnow,?\s+",
    r"^(?:then|next|finally|first),?\s+",
    r"\bcarefully\s+",
    r"\bnice and\s+",
]
_FIRST_PERSON = re.compile(r"\b(?:i|i'm|i've|my|we|we're|our|me)\b", re.I)
_STARTS_PERSONAL = re.compile(r"^(?:i|i'm|i've|we|we're|my|our)\b", re.I)
_ARTICLES = re.compile(r"\b(?:the|a|an)\s+", re.I)
_KEEP = re.compile(r"\d|°|degrees|minutes?|hours?|until|golden|smooth|combined", re.I)
MAX_WORDS = 28


def _sentences(text: str) -> list[str]:
    text = re.sub(r"\([^)]*\)", "", text)
    parts = re.split(r"(?<=[.!?])\s+|;\s+", text)
    return [p.strip() for p in parts if p.strip()]


def simplify(text: str) -> str:
    """One concise step from a source instruction (deterministic)."""
    kept: list[str] = []
    for s in _sentences(text):
        if _STARTS_PERSONAL.match(s) or (_FIRST_PERSON.search(s) and not _KEEP.search(s)):
            continue  # an aside ("I love this part!", "I always check at 40 minutes!")
        for pat in _FILLER:
            s = re.sub(pat, "", s, flags=re.I)
        s = re.sub(r"\b(?:my|your|our)\b", "the", s, flags=re.I)
        # Reasons and commentary, not actions.
        s = re.sub(
            r",?\s+(?:because|since|which|as this|this way|so that)\b[^.!?]*", "", s, flags=re.I
        )
        # Recipe-card style: no articles, no "everything is" padding.
        s = _ARTICLES.sub("", s)
        s = re.sub(r"\b(?:everything|it) is\s+", "", s, flags=re.I)
        s = re.sub(r"\s+", " ", s).strip(" ,")
        if len(s.split()) < 2:
            continue
        kept.append(s[0].upper() + s[1:])
    out = " ".join(kept)
    if not out:
        # Nothing left after trimming ("Serve.", "Enjoy!"): the step stays, in its own words.
        out = re.sub(r"\s+", " ", text).strip()
        out = out[:1].upper() + out[1:]
    words = out.split()
    if len(words) > MAX_WORDS:
        cut = " ".join(words[:MAX_WORDS])
        dot = max(cut.rfind(". "), cut.rfind(", "))
        out = (cut[: dot + 1] if dot > len(cut) // 2 else cut).rstrip(",")
    if out and out[-1] not in ".!?":
        out += "."
    return out


def longest_copied_run(source: str, rewritten: str) -> int:
    """Length (in words) of the longest word sequence copied from ``source`` (for tests)."""
    a = re.findall(r"\w+", source.lower())
    b = re.findall(r"\w+", rewritten.lower())
    best = 0
    prev = [0] * (len(b) + 1)
    for i in range(1, len(a) + 1):
        cur = [0] * (len(b) + 1)
        for j in range(1, len(b) + 1):
            if a[i - 1] == b[j - 1]:
                cur[j] = prev[j - 1] + 1
                best = max(best, cur[j])
        prev = cur
    return best
