"""Layer-1 intent parser unit tests (per-intent accuracy: test_intent_accuracy.py)."""

import pytest

from app.domain.events import Intent
from app.voice.intents import (
    ParsedIntent,
    command_from,
    normalize,
    parse_intent,
    strip_fillers,
    to_command,
)


def test_normalize_and_fillers() -> None:
    assert normalize("What's NEXT?!") == "what is next"
    assert normalize("I’m done.") == "i am done"
    assert normalize("set a timer for 2.5 minutes") == "set a timer for 2.5 minutes"
    assert strip_fillers("um could you please repeat that") == "repeat that"
    assert strip_fillers("please") == "please"  # never empties the text


@pytest.mark.parametrize(
    ("text", "slot"),
    [
        ("no, this is the flour", "flour"),
        ("No this is sugar", "sugar"),
        ("that's actually brown sugar", "brown sugar"),
        ("it's actually cocoa powder", "cocoa powder"),
        ("wrong one, this is the baking soda", "baking soda"),
    ],
)
def test_override(text: str, slot: str) -> None:
    p = parse_intent(text)
    assert p.intent is Intent.OVERRIDE_CONTAINER and p.slot == slot


@pytest.mark.parametrize(
    "text", ["that's close enough", "it's done", "that's too much", "that's fine"]
)
def test_command_phrases_are_not_overrides(text: str) -> None:
    assert parse_intent(text).intent is not Intent.OVERRIDE_CONTAINER


@pytest.mark.parametrize(
    ("text", "seconds", "label"),
    [
        ("set a timer for 5 minutes", 300, None),
        ("set timer for ten seconds", 10, None),
        ("set a timer for 2 minutes for the eggs", 120, "Eggs"),
        ("set a timer for an hour", 3600, None),
        ("set a timer for half an hour", 1800, None),
        ("start a timer for 90 seconds", 90, None),
    ],
)
def test_set_timer(text: str, seconds: float, label: str | None) -> None:
    p = parse_intent(text)
    assert (p.intent, p.value, p.slot) == (Intent.SET_TIMER, seconds, label)


def test_cancel_timer() -> None:
    p = parse_intent("cancel the oven timer")
    assert (p.intent, p.slot) == (Intent.CANCEL_TIMER, "oven")
    assert parse_intent("cancel timer").slot is None


def test_how_much_slot_and_time_left_not_confused() -> None:
    p = parse_intent("how much flour do I need")
    assert (p.intent, p.slot) == (Intent.HOW_MUCH, "flour")
    assert parse_intent("how much time is left").intent is Intent.TIME_LEFT
    assert parse_intent("how much longer").intent is Intent.TIME_LEFT
    assert parse_intent("how much").slot is None


def test_questions() -> None:
    for q in [
        "can I use margarine instead of butter",
        "what if I don't have eggs",
        "can I skip the nuts",
    ]:
        assert parse_intent(q).intent is Intent.OTHER_QUESTION, q
    assert parse_intent("can you skip this step").intent is Intent.SKIP


def test_asr_style_errors_and_confidence() -> None:
    p = parse_intent("reap eat that")
    assert p.intent is Intent.REPEAT and 0.8 <= p.confidence < 1.0
    assert parse_intent("repeat that").confidence == 1.0
    assert parse_intent("dun").intent is Intent.DONE  # known mishearing


def test_weak_containment_is_rejected() -> None:
    assert parse_intent("let's do the next bit with the other bowl").intent is Intent.UNKNOWN
    assert parse_intent("okay I'm done now").intent is Intent.DONE


def test_unknown_and_fallback_only_when_rules_fail() -> None:
    assert parse_intent("banana phone").intent is Intent.UNKNOWN
    assert parse_intent("").intent is Intent.UNKNOWN

    class Fallback:
        calls = 0

        def classify(self, text: str) -> ParsedIntent | None:
            Fallback.calls += 1
            return ParsedIntent(Intent.SKIP, layer="llm", confidence=0.7)

    fb = Fallback()
    assert parse_intent("repeat", fb).intent is Intent.REPEAT
    assert Fallback.calls == 0
    assert parse_intent("banana phone", fb).layer == "llm"
    assert Fallback.calls == 1


def test_command_confidence_is_min_of_intent_and_stt() -> None:
    c = to_command("skip", stt_confidence=0.6)
    assert c.intent is Intent.SKIP and c.confidence == 0.6 and c.text == "skip"
    assert command_from(ParsedIntent(Intent.SKIP, confidence=0.82), "skp", 0.95).confidence == 0.82


def test_found_by_noise_harness() -> None:
    """Real Whisper outputs from docs/voice_report.md that the parser got wrong."""
    assert (
        parse_intent("That's what I'm talking about.").intent is Intent.UNKNOWN
    )  # not an override
    assert parse_intent("Now,").intent is Intent.UNKNOWN  # "yeah" misheard; must not become "no"
    assert parse_intent("no").intent is Intent.CONFIRM_NO  # exact still works
    assert parse_intent("No, this is flour.").slot == "flour"
