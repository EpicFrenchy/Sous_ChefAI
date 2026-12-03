"""Intent parsing, layer 1: deterministic rules (normalization + regex + fuzzy phrase bank).

Pipeline for one utterance:

1. ``normalize``: lower case, unify apostrophes, strip punctuation, expand contractions.
2. Structured regexes on the normalized text: set/cancel timer, container override
   ("no, this is flour", "that's actually brown sugar"), quantity questions ("how much flour"),
   cooking questions ("can I use butter instead?").
3. Strip fillers and politeness ("um", "please", "could you", "hey chef").
4. Phrase bank: exact match (confidence 1.0); otherwise the best of
   (a) whole-utterance fuzzy ratio, also with spaces removed so "reap eat that" ~ "repeat that",
   (b) a bank phrase contained in the utterance, scored by how much of the utterance it covers.
   Accept at score >= ``ACCEPT``; the score / 100 is the confidence.
5. Otherwise UNKNOWN, and the optional layer 2 (``IntentFallback``, an LLM) may classify it.
   The fallback produces an intent (and, for cooking questions, a short answer). It never
   produces instruction speech (design decision 5).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal, Protocol

from rapidfuzz import fuzz

from app.domain.events import Intent, VoiceCommand

ACCEPT = 80.0
#: Strings this short (letters, no spaces) must match exactly: "now" must not become "no".
MIN_FUZZY_CHARS = 3
#: A bank phrase found inside a longer utterance only counts if it covers this much of it:
#: "let's do the next bit" must not become DONE just because it contains "next".
MIN_COVERAGE = 0.4

Layer = Literal["rules", "llm", "none"]


@dataclass(frozen=True)
class ParsedIntent:
    """Result of parsing one utterance."""

    intent: Intent
    slot: str | None = None
    value: float | None = None
    confidence: float = 1.0
    layer: Layer = "rules"
    matched: str = ""
    #: For OTHER_QUESTION answered by layer 2: the short spoken answer.
    answer: str | None = None


class IntentFallback(Protocol):
    """Classifier for utterances the rules do not understand (e.g. an LLM). Sync variant."""

    def classify(self, text: str) -> ParsedIntent | None:
        """Return an intent, or None to keep UNKNOWN."""


# --- normalization ---------------------------------------------------------------------

_CONTRACTIONS = {
    "what's": "what is", "that's": "that is", "it's": "it is", "i'm": "i am", "let's": "let us",
    "don't": "do not", "dont": "do not", "can't": "cannot", "cant": "cannot", "won't": "will not",
    "i've": "i have", "i'll": "i will", "we're": "we are", "you're": "you are", "isn't": "is not",
    "there's": "there is", "how's": "how is", "where's": "where is", "i'd": "i would",
    "didn't": "did not", "doesn't": "does not", "wasn't": "was not", "we've": "we have",
    "ok": "okay", "o.k.": "okay", "k": "okay",
}  # fmt: skip

_FILLERS = re.compile(
    r"\b(um+|uh+|er+|erm|hmm+|mm+|ah+|oh|like|you know|i mean|so|well|just|actually|really|"
    r"please|thanks|thank you|hey|hi|chef|sous chef|assistant|alright|all right|"
    r"could you|can you|would you|will you|would you mind|i want you to|i would like you to|"
    r"i need you to|go ahead and|for me|now)\b"
)


def normalize(text: str) -> str:
    """Lower case, apostrophes unified, punctuation removed, contractions expanded."""
    t = text.lower().replace("’", "'").replace("‘", "'")
    t = re.sub(r"[^\w\s'.]", " ", t)
    t = re.sub(r"(?<!\d)\.|\.(?!\d)", " ", t)  # keep decimal points only
    words = [_CONTRACTIONS.get(w, w) for w in t.split()]
    return " ".join(w.strip("'") for w in words if w.strip("'"))


def strip_fillers(norm: str) -> str:
    """Remove fillers and politeness (keeps the text if nothing else is left)."""
    out = re.sub(r"\s+", " ", _FILLERS.sub(" ", norm)).strip()
    return out or norm


# --- phrase bank -----------------------------------------------------------------------

PHRASES: dict[Intent, tuple[str, ...]] = {
    Intent.REPEAT: (
        "repeat", "repeat that", "repeat it", "repeat the step", "say that again", "say it again",
        "say again", "what was that", "what did you say", "come again", "pardon", "sorry what",
        "once more", "again", "i did not catch that", "i missed that", "one more time",
        "what was the step", "repeat please",
    ),
    Intent.SAY_DIFFERENTLY: (
        "say it differently", "say that differently", "say it another way", "say that another way",
        "explain that differently", "explain that", "rephrase that", "rephrase", "what do you mean",
        "i do not understand", "put it another way", "explain it another way",
    ),
    Intent.DONE: (
        "done", "i am done", "all done", "done with that", "finished", "i am finished", "okay",
        "okay done", "next", "next step", "ready", "it is in", "all in", "added it", "i added it",
        "i have added it", "got it", "that is it", "that is done", "complete", "completed",
        "move on", "let us move on", "okay next", "next one",
    ),
    Intent.SKIP: (
        "skip", "skip it", "skip this", "skip that", "skip this step", "skip this one",
        "skip the step", "skip ahead", "pass", "we can skip that", "i will skip this",
        "skipped", "skipping",
    ),
    Intent.BACK: (
        "back", "go back", "go back a step", "go back one step", "previous", "previous step",
        "last step", "back up", "the step before", "the previous one", "back one step", "undo",
    ),
    Intent.PAUSE: (
        "pause", "pause it", "pause the recipe", "pause for a moment", "take a break",
        "let us take a break", "pause cooking",
    ),
    Intent.WAIT: (
        "wait", "wait a second", "wait a minute", "hold on", "hang on", "one second", "one sec",
        "a second", "a moment", "one moment", "give me a second", "give me a minute", "hold it",
        "stop", "stop talking", "quiet", "be quiet", "shh", "shush", "hold up",
        "wait please", "pause the timer", "hold the timer", "freeze",
    ),
    Intent.RESUME: (
        "resume", "i am back", "okay i am back", "unpause", "let us resume", "resume cooking",
        "start again", "back again", "resume the timer", "unpause the timer", "restart the timer",
        "carry on with the timer",
    ),
    Intent.CONTINUE: (
        "continue", "go on", "carry on", "keep going", "proceed", "okay continue",
        "continue please",
        "let us continue", "continue anyway",
    ),
    Intent.TIME_LEFT: (
        "how much time is left", "how much time left", "how long left", "how long is left",
        "time left", "how much longer", "how long on the timer", "how long on the oven",
        "time check", "how is the timer", "when is the timer done", "how many minutes left",
        "how long until the timer", "how long do i have", "how much time do i have",
        "how long until it is done", "timer status", "what is the timer at", "what is the time",
        "how long till done", "how long until done", "how much longer on the timer",
        "how long to go", "how much time remaining", "time remaining", "check the timer",
        "how long is it got", "what does the timer say", "how many minutes are left",
        "is it done yet", "how much time have i got", "how long has it got", "the timer",
        "timer", "time",
    ),
    Intent.WHATS_NEXT: (
        "what is next", "what comes next", "what is after this", "what is the next step",
        "what do i do next", "what is coming up", "what happens next", "what is the step after",
        "next step please what is it",
    ),
    Intent.HOW_MUCH: (
        "how much", "how much do i need", "how many grams", "what is the amount", "how much is it",
        "how much should i add", "what quantity", "how much again", "how many",
    ),
    Intent.CLOSE_ENOUGH: (
        "close enough", "good enough", "that is fine", "near enough", "that will do",
        "that is enough", "it is fine", "that works", "fine",
    ),
    Intent.REMOVE_SOME: (
        "too much", "i put too much", "remove some", "take some out", "i will take some out",
        "oops too much", "i overpoured", "that is too much", "way too much",
    ),
    Intent.STOP_SESSION: (
        "stop cooking", "end session", "end the session", "quit", "exit", "i am done cooking",
        "cancel the recipe", "stop the recipe", "we are finished cooking", "finish the session",
        "end cooking", "stop the session",
    ),
    Intent.SPEAK_SLOWER: (
        "slower", "speak slower", "slow down", "talk slower", "too fast", "more slowly",
        "speak more slowly", "you are talking too fast",
    ),
    Intent.SPEAK_FASTER: (
        "faster", "speak faster", "speed up", "talk faster", "too slow", "hurry up",
        "you are talking too slow",
    ),
    Intent.LOUDER: (
        "louder", "speak up", "i cannot hear you", "volume up", "turn it up", "a bit louder",
        "turn up the volume", "speak louder",
    ),
    Intent.QUIETER: (
        "quieter", "softer", "too loud", "volume down", "turn it down", "lower the volume",
        "turn down the volume", "speak quieter", "speak softer",
    ),
    Intent.PLAN: (
        "what is the plan", "what is the plan again", "read me the recipe", "read the recipe",
        "what are the steps", "go through the recipe", "tell me the plan", "give me the plan",
        "what is the recipe", "read out the recipe", "read me the steps", "the plan",
        "walk me through the recipe", "what do we have to do",
    ),
    Intent.READ_AGAIN: (
        "read it again", "read that again", "read the recipe again", "read it one more time",
        "read again", "read the plan again", "say the plan again", "read it out again",
    ),
    Intent.CONFIRM_YES: (
        "yes", "yeah", "yep", "yup", "yes please", "sure", "correct", "do it", "affirmative",
        "that is right", "right", "yes do it", "uh huh",
    ),
    Intent.CONFIRM_NO: (
        "no", "nope", "no thanks", "do not", "cancel", "never mind", "nah", "not now", "no no",
        "no do not",
    ),
    Intent.START: (
        "start", "let us start", "let us cook", "begin", "let us go", "start cooking",
        "let us begin", "i am ready to start", "start the recipe", "go", "start the timer",
        "start timer", "start it", "starting", "starting now", "i am starting", "begin now",
        "start mixing", "start beating", "start whisking", "i am beating", "i am mixing",
    ),
}  # fmt: skip

#: Known mishearings of short commands (seen with Whisper on accented / noisy speech).
ALIASES: dict[str, Intent] = {
    "dun": Intent.DONE, "don": Intent.DONE, "dumb": Intent.DONE, "down": Intent.DONE,
    "dan": Intent.DONE, "then": Intent.DONE, "doing": Intent.DONE, "nest": Intent.DONE,
    "text": Intent.DONE, "neck": Intent.DONE, "skit": Intent.SKIP, "skips": Intent.SKIP,
    "scape": Intent.SKIP, "go bag": Intent.BACK, "go buck": Intent.BACK, "weight": Intent.WAIT,
    "way": Intent.WAIT, "wade": Intent.WAIT, "pours": Intent.PAUSE, "paws": Intent.PAUSE,
    "wate": Intent.WAIT, "weight please": Intent.WAIT, "resoom": Intent.RESUME,
    "resum": Intent.RESUME, "rezoom": Intent.RESUME, "re zoom": Intent.RESUME,
    "star": Intent.START, "stark": Intent.START, "re peat": Intent.REPEAT,
    "repeats": Intent.REPEAT, "repeat dat": Intent.REPEAT,
    # "How much time is left?" as Whisper mishears it in a noisy kitchen.
    "how much times left": Intent.TIME_LEFT, "how much time is lift": Intent.TIME_LEFT,
    "how much time lift": Intent.TIME_LEFT, "how much tim left": Intent.TIME_LEFT,
    "how much dime left": Intent.TIME_LEFT, "how much time is last": Intent.TIME_LEFT,
    "how mush time is left": Intent.TIME_LEFT, "how much time's left": Intent.TIME_LEFT,
    "how much time s left": Intent.TIME_LEFT, "how much tie is left": Intent.TIME_LEFT,
    "time lift": Intent.TIME_LEFT, "times left": Intent.TIME_LEFT,
}  # fmt: skip

#: Tie-break order (earlier wins on equal score). Confirmations last: "no, skip it" is a skip.
PRIORITY = [
    Intent.STOP_SESSION, Intent.TIME_LEFT, Intent.READ_AGAIN, Intent.PLAN,
    Intent.WHATS_NEXT, Intent.HOW_MUCH,
    Intent.SAY_DIFFERENTLY, Intent.REPEAT, Intent.CLOSE_ENOUGH, Intent.REMOVE_SOME, Intent.SKIP,
    Intent.BACK, Intent.RESUME, Intent.CONTINUE, Intent.PAUSE, Intent.WAIT, Intent.SPEAK_SLOWER,
    Intent.SPEAK_FASTER, Intent.LOUDER, Intent.QUIETER, Intent.START, Intent.DONE,
    Intent.CONFIRM_YES, Intent.CONFIRM_NO,
]  # fmt: skip

_BANK: list[tuple[str, Intent]] = [(p, i) for i, ps in PHRASES.items() for p in ps]
_EXACT: dict[str, Intent] = {p: i for p, i in _BANK} | ALIASES

# --- structured regexes (run on normalized text, before filler stripping) --------------

_NUMBERS = {
    "a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "fifteen": 15,
    "twenty": 20, "thirty": 30, "forty": 40, "forty-five": 45, "sixty": 60, "ninety": 90,
}  # fmt: skip
_UNIT_S = {"second": 1, "sec": 1, "minute": 60, "min": 60, "hour": 3600}

_TIMER = re.compile(
    r"\b(?:set|start) (?:a |the |an )?timer for (?P<n>[\w.-]+) (?P<u>second|sec|minute|min|hour)s?"
    r"(?: for (?:the )?(?P<label>[a-z ]+))?"
)
_TIMER_HALF_HOUR = re.compile(r"\b(?:set|start) (?:a |the )?timer for half an hour\b")
_CANCEL = re.compile(r"\b(?:cancel|stop|turn off) (?:the )?(?P<label>[a-z ]+?)?\s*timer\b")
_OVERRIDE = re.compile(
    r"^(?:no|nope|wrong|wrong one|that is wrong|no no)?\s*(?:this|that|it)(?: one)? is "
    r"(?:actually |really |the |a |an |my |some )*(?P<what>[a-z][a-z ]*?)$"
)
_HOW_MUCH = re.compile(
    r"^how (?:much|many(?: grams of)?) (?P<what>[a-z][a-z ]*?)"
    r"(?: do i (?:need|add|use|put in)| should i (?:add|use)| goes in| is it| again)?$"
)
#: Quantity questions that mention time words but ask for an amount ("how many minutes of
#: flour" is not a thing, but "how much flour is left in the bag" is not a timer question).
_HOW_MUCH_INGREDIENT = re.compile(r"\b(?:grams?|cups?|spoons?|tablespoons?|teaspoons?|bag|jar)\b")
_NOT_INGREDIENT = {
    "time", "longer", "time is left", "is left", "left", "do i need", "should i add", "is it",
}  # fmt: skip
#: "How much time is left?" in its many shapes: a question word, then a time word. Checked
#: after "how much <ingredient>" and the cooking questions, so "how much flour" stays HOW_MUCH.
_TIME_LEFT = re.compile(
    r"^(?:(?:so|okay|um|uh|hey|and)\s+)*"
    r"(?:how (?:much|many|long)|what is the|what does the|when is|when will|is the|is it|check)\b"
    r".*\b(?:times?|timers?|tim|tie|dime|left|lift|longer|remaining|to go|minutes?|"
    r"seconds?|countdown|clock|done yet)\b"
    r"|^how long (?:until|till|before|for)\b.*\b(?:done|ready|finished|out)\b"
)
_QUESTION = [
    re.compile(p)
    for p in (
        r"^(?:can|could|should|may) i (?:use|substitute|replace|swap|leave out|add|make|freeze|"
        r"bake|double|halve)\b",
        r"^can i skip the (?!step)",
        r"\binstead of\b",
        r"\bsubstitut",
        r"\bwhat if i (?:do not|cannot|did not) have\b",
        r"^(?:why|how come)\b",
        r"^is it (?:okay|alright|fine|safe|bad) (?:to|if)\b",
        r"\bdo i have to\b",
        r"^what can i use\b",
        r"^how do i know\b",
        r"^what (?:does|is) [a-z ]+ (?:mean|for)\b",
        r"^(?:is|are|does|do) [a-z ]+ (?:need|okay|matter)\b",
    )
]


#: "What is this?" is answered from the camera (``app/vision/identify.py``), not by the engine.
WHAT_IS_THIS = re.compile(
    r"^(?:(?:hey |so )?what(?:s| is) (?:this|that|it)(?: (?:thing|one|container|package|item))?"
    r"(?: (?:here|i am holding|im holding))?|what am i holding(?: up)?|what do you see|"
    r"can you (?:see|tell) what (?:this|that) is|do you know what (?:this|that) is)"
    r"(?: please)?$"
)
IDENTIFY_SLOT = "identify"


_LEADING_FILLER = re.compile(r"^(?:(?:um+|uh+|er+|erm|so|well|okay|oh|hmm+)\s+)+")


_NOT_CONTAINER_START = {
    "what", "how", "why", "when", "where", "who", "going", "gonna", "not", "so", "very", "too",
    "great", "good", "fine", "okay", "right", "wrong", "true", "it", "that", "this", "all",
}  # fmt: skip


def _plausible_container(what: str) -> bool:
    """An override names a container's contents: a short noun phrase, not a sentence."""
    words = what.split()
    return 0 < len(words) <= 4 and words[0] not in _NOT_CONTAINER_START


def _num(tok: str) -> float | None:
    if re.fullmatch(r"\d+(?:\.\d+)?", tok):
        return float(tok)
    return float(_NUMBERS[tok]) if tok in _NUMBERS else None


def _structured(norm: str) -> ParsedIntent | None:
    if _TIMER_HALF_HOUR.search(norm):
        return ParsedIntent(Intent.SET_TIMER, value=1800.0, matched="timer")
    m = _TIMER.search(norm)
    if m and (n := _num(m.group("n"))) is not None:
        label = m.group("label").strip().title() if m.group("label") else None
        return ParsedIntent(
            Intent.SET_TIMER, slot=label, value=n * _UNIT_S[m.group("u")], matched="timer"
        )
    m = _CANCEL.search(norm)
    if m:
        label = (m.group("label") or "").strip() or None
        return ParsedIntent(Intent.CANCEL_TIMER, slot=label, matched="cancel timer")
    if WHAT_IS_THIS.search(norm):
        return ParsedIntent(
            Intent.OTHER_QUESTION, slot=IDENTIFY_SLOT, confidence=0.9, matched="what is this"
        )
    for q in _QUESTION:
        if q.search(norm):
            return ParsedIntent(Intent.OTHER_QUESTION, confidence=0.9, matched=q.pattern)
    m = _HOW_MUCH.match(norm)
    if m:
        what = m.group("what").strip()
        timeish = re.search(r"\b(time|minutes?|seconds?|hours?|left|longer)\b", what)
        if what not in _NOT_INGREDIENT and not timeish:
            return ParsedIntent(Intent.HOW_MUCH, slot=what, matched="how much X")
    if _TIME_LEFT.search(norm) and not _HOW_MUCH_INGREDIENT.search(norm):
        return ParsedIntent(Intent.TIME_LEFT, confidence=0.95, matched="time left")
    m = _OVERRIDE.match(_LEADING_FILLER.sub("", norm))
    if m and _plausible_container(m.group("what")):
        what = strip_fillers(m.group("what").strip())
        # "that is close enough", "it is done", "that is too much" are commands, not overrides.
        cmd = _bank_match(what) or _bank_match(norm)
        if cmd is None or cmd.confidence < 0.9:
            return ParsedIntent(
                Intent.OVERRIDE_CONTAINER, slot=what, confidence=0.95, matched="override"
            )
    return None


def _despace(s: str) -> str:
    return s.replace(" ", "")


def _bank_match(clean: str) -> ParsedIntent | None:
    """Best phrase-bank match for already-cleaned text, or None if below ACCEPT."""
    if clean in _EXACT:
        return ParsedIntent(_EXACT[clean], confidence=1.0, matched=clean)
    if len(_despace(clean)) <= MIN_FUZZY_CHARS:
        # Very short strings fuzzy-match everything ("now" ~ "no"); only exact matches count.
        return None
    tokens = clean.split()
    best: tuple[float, int, int, str, Intent] | None = None
    for phrase, intent in _BANK:
        score = max(fuzz.ratio(clean, phrase), fuzz.ratio(_despace(clean), _despace(phrase)))
        ptoks = phrase.split()
        if len(ptoks) < len(tokens) and f" {phrase} " in f" {clean} ":
            coverage = len(ptoks) / len(tokens)
            if coverage >= MIN_COVERAGE:
                score = max(score, 80 + 18 * coverage)
        # Higher score, then longer phrase, then priority order.
        key = (score, len(ptoks), -PRIORITY.index(intent), phrase, intent)
        if best is None or key[:3] > best[:3]:
            best = key
    if best is None or best[0] < ACCEPT:
        return None
    return ParsedIntent(best[4], confidence=round(best[0] / 100, 3), matched=best[3])


def parse_intent(text: str, fallback: IntentFallback | None = None) -> ParsedIntent:
    """Parse a transcribed utterance (layer 1, then the optional sync fallback)."""
    norm = normalize(text)
    if not norm:
        return ParsedIntent(Intent.UNKNOWN, confidence=0.0, layer="none")
    structured = _structured(norm)
    if structured is not None:
        return structured
    got = _bank_match(strip_fillers(norm))
    if got is not None:
        return got
    if fallback is not None:
        fb = fallback.classify(text)
        if fb is not None:
            return fb
    return ParsedIntent(Intent.UNKNOWN, confidence=0.0, layer="none")


def to_command(
    text: str, fallback: IntentFallback | None = None, stt_confidence: float = 1.0
) -> VoiceCommand:
    """Parse text into an (unstamped) VoiceCommand. Confidence = min(intent, recognition)."""
    return command_from(parse_intent(text, fallback), text, stt_confidence)


def command_from(p: ParsedIntent, text: str, stt_confidence: float = 1.0) -> VoiceCommand:
    """Build the VoiceCommand event for a parsed intent."""
    return VoiceCommand(
        source="voice",
        intent=p.intent,
        text=text,
        slot=p.slot,
        value=p.value,
        confidence=round(max(0.0, min(1.0, p.confidence, stt_confidence)), 3),
    )
