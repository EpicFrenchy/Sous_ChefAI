import pytest

from app.domain.events import Intent
from app.voice.intents import ParsedIntent, parse_intent, to_command


@pytest.mark.parametrize(
    ("text", "intent"),
    [
        ("repeat", Intent.REPEAT),
        ("Can you say that again?", Intent.REPEAT),
        ("skip", Intent.SKIP),
        ("next step please", Intent.SKIP),
        ("go back", Intent.BACK),
        ("back", Intent.BACK),
        ("pause", Intent.PAUSE),
        ("resume", Intent.RESUME),
        ("I'm back", Intent.RESUME),
        ("wait", Intent.WAIT),
        ("hold on", Intent.WAIT),
        ("continue", Intent.CONTINUE),
        ("keep going", Intent.CONTINUE),
        ("how much time is left?", Intent.TIME_LEFT),
        ("how long on the oven", Intent.TIME_LEFT),
        ("done", Intent.DONE),
        ("it's done", Intent.DONE),
        ("okay, it's in", Intent.DONE),
        ("that's close enough", Intent.CLOSE_ENOUGH),
        ("good enough", Intent.CLOSE_ENOUGH),
        ("oops, too much", Intent.REMOVE_SOME),
        ("let's start", Intent.START),
        ("stop cooking", Intent.STOP_SESSION),
        ("banana phone", Intent.UNKNOWN),
    ],
)
def test_rules(text: str, intent: Intent) -> None:
    assert parse_intent(text).intent is intent


@pytest.mark.parametrize(
    ("text", "slot"),
    [
        ("no, this is the flour", "flour"),
        ("No this is sugar", "sugar"),
        ("that's the brown sugar", "brown sugar"),
        ("it's actually cocoa powder", "cocoa powder"),
    ],
)
def test_override(text: str, slot: str) -> None:
    p = parse_intent(text)
    assert p.intent is Intent.OVERRIDE_CONTAINER and p.slot == slot


@pytest.mark.parametrize(
    ("text", "seconds", "label"),
    [
        ("set a timer for 5 minutes", 300, None),
        ("set timer for ten seconds", 10, None),
        ("set a timer for 2 minutes for the eggs", 120, "Eggs"),
        ("set a timer for an hour", 3600, None),
        ("set a timer for half an hour", 1800, None),
    ],
)
def test_set_timer(text: str, seconds: float, label: str | None) -> None:
    p = parse_intent(text)
    assert p == ParsedIntent(Intent.SET_TIMER, slot=label, value=seconds)


def test_cancel_timer() -> None:
    assert parse_intent("cancel the oven timer") == ParsedIntent(Intent.CANCEL_TIMER, slot="oven")
    assert parse_intent("cancel timer") == ParsedIntent(Intent.CANCEL_TIMER)


def test_fallback_only_when_rules_fail() -> None:
    class Fallback:
        calls = 0

        def classify(self, text: str) -> ParsedIntent | None:
            Fallback.calls += 1
            return ParsedIntent(Intent.SKIP)

    fb = Fallback()
    assert parse_intent("repeat", fb).intent is Intent.REPEAT
    assert Fallback.calls == 0
    assert parse_intent("let's do the next bit", fb).intent is Intent.SKIP
    assert Fallback.calls == 1


def test_to_command_keeps_text() -> None:
    c = to_command("No, this is the flour")
    assert c.text == "No, this is the flour" and c.slot == "flour" and c.source == "voice"
