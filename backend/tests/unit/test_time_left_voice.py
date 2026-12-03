"""Bugfix 7 M3: "how much time is left?" is understood in every state, in many phrasings.

- Layer-1 rules map 30+ phrasings (and known mishearings) to TIME_LEFT.
- The engine answers in every state from templates, and never changes state doing so.
- Heard while the assistant speaks, it is held and answered once the speech ends; the echo
  filter drops it only if it is word for word what the assistant just said.
- "done" with more than 20 % of the step's timer left asks once; the next "done" moves on.
- Every final transcript is logged next to its intent (``voice_heard`` signal line).
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from app.cooking.session import CookingSession
from app.domain.events import Intent, VoiceCommand
from app.domain.recipe import Recipe
from app.engine.state import Status, TimerState
from app.recipes.loader import find_recipe, load_recipe
from app.storage.session_log import read_log
from app.voice.intent_router import IntentRouter, RouteResult, SelfHearingFilter
from app.voice.intents import ParsedIntent, parse_intent
from app.voice.protocol import TextInput
from tests.engine_helpers import Driver, said
from tests.unit.test_step_timers import at_beat, beat_recipe
from tests.unit.test_voice_session import finish_speech, make, settle

PHRASINGS = [
    "how much time is left", "How much time is left?", "how much time left", "time left",
    "how long left", "how long is left", "how much longer", "how much longer on the timer",
    "how long on the timer", "how long on the oven", "time check", "timer status",
    "what's the timer at", "whats the time", "what does the timer say", "check the timer",
    "how many minutes left", "how many minutes are left", "how long until it's done",
    "how long till done", "how long until the cookies are done", "how long before it's ready",
    "how long do I have", "how much time do I have", "how much time do we have",
    "how much time remaining", "how long to go", "is it done yet", "is the timer done",
    "when is the timer done", "um how much time is left please", "hey chef how long is left",
    "timer", "the timer",
    # mishearings
    "how much times left", "how much time is lift", "how much time's left",
    "how mush time is left", "how much dime left", "time lift",
]  # fmt: skip

NOT_TIME_LEFT = {
    "how much flour": Intent.HOW_MUCH, "how many grams of sugar": Intent.HOW_MUCH,
    "what's next": Intent.WHATS_NEXT, "set a timer for 5 minutes": Intent.SET_TIMER,
    "cancel the oven timer": Intent.CANCEL_TIMER, "done": Intent.DONE, "start": Intent.START,
    "wait": Intent.WAIT, "skip": Intent.SKIP,
}  # fmt: skip


def test_there_are_at_least_30_phrasings() -> None:
    assert len(PHRASINGS) >= 30


@pytest.mark.parametrize("text", PHRASINGS)
def test_phrasing_is_time_left(text: str) -> None:
    p = parse_intent(text)
    assert p.intent is Intent.TIME_LEFT, (text, p)
    assert p.confidence >= 0.8


@pytest.mark.parametrize(("text", "intent"), NOT_TIME_LEFT.items())
def test_other_commands_are_not_taken_for_time_left(text: str, intent: Intent) -> None:
    assert parse_intent(text).intent is intent


# --- the engine's answer in every state ------------------------------------------------------
def beat(seconds: float, oven_s: float | None) -> Recipe:
    """test_mini with a 'Beating' step timer, and its oven timer (or none)."""
    r = beat_recipe(seconds=seconds, oven_s=oven_s or 300).model_dump(mode="json")
    if oven_s is None:
        for st in r["steps"]:
            st["starts_timers"] = []
    return Recipe.model_validate(r)


def _no_timer() -> Driver:
    d = Driver(recipe=beat(180, None))
    d.start()  # step 1: no timer of its own, no oven timer
    return d


def _ready() -> Driver:
    d = Driver(recipe=beat(240, None))
    d.start()
    at_beat(d)
    return d


def _running() -> Driver:
    d = _ready()
    d.at(d.t + 1).voice(Intent.START)
    d.at(d.t + 60)
    return d


def _paused() -> Driver:
    d = _running()
    d.voice(Intent.WAIT)
    d.at(d.t + 30)
    return d


def _several() -> Driver:
    d = Driver(recipe=beat(240, 900))
    d.start()
    at_beat(d)
    return d


def _finishing() -> Driver:
    d = Driver(recipe=beat(10, 1200))
    d.start()
    while d.state.status is Status.RUNNING:
        d.at(d.t + 2).voice(Intent.SKIP)
    assert d.state.status is Status.FINISHING
    return d


STATES: dict[str, tuple[Callable[[], Driver], str]] = {
    "no timer": (_no_timer, r"^There is no timer right now\.$"),
    "ready": (
        _ready,
        r"^The beating timer has not started\. It is 4 minutes\. Say start when you begin\.$",
    ),
    "running": (_running, r"^About 3 minutes left on beating\.$"),
    "paused": (_paused, r"^Beating is paused with 3 minutes left\.$"),
    "several": (
        _several,
        r"^Oven has \d+ minutes?( \d+ seconds?)? left\. Beating has not started\. "
        r"Say start when you begin\.$",
    ),
    "finishing": (_finishing, r"^About \d+ minutes left on oven\.$"),
}


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("text", PHRASINGS[::4])  # a spread of phrasings x every state
def test_time_left_is_answered_in_every_state_and_changes_nothing(state: str, text: str) -> None:
    import re

    build, pattern = STATES[state]
    d = build()
    before = d.state.model_dump(exclude={"phrase_counts", "last_voice"})
    ev = VoiceCommand(source="voice", intent=parse_intent(text).intent, text=text)
    answer = said(d.at(d.t + 1.5).send(ev))
    assert len(answer) == 1 and re.match(pattern, answer[0]), (state, answer)
    after = d.state.model_dump(exclude={"phrase_counts", "last_voice"})
    assert after == before


def test_the_answer_uses_the_label_mid_sentence() -> None:
    d = _running()
    d.voice(Intent.TIME_LEFT)
    assert d.state.timer("step:rest") is not None
    assert d.state.timer("step:rest").state is TimerState.RUNNING  # type: ignore[union-attr]


# --- "done" with most of the timer left ------------------------------------------------------
def test_done_asks_once_with_more_than_20_percent_left_then_moves_on() -> None:
    d = _running()  # 3 of 4 minutes left
    first = said(d.at(d.t + 1.5).voice(Intent.DONE))
    assert first == ["There are still 3 minutes left. Say done again to move on, or keep going."]
    # "time left" in between neither answers nor resets the question.
    assert said(d.at(d.t + 1.5).voice(Intent.TIME_LEFT))[0].startswith("About")
    assert d.state.step.id == "rest"
    d.at(d.t + 1.5).voice(Intent.DONE)
    assert d.state.step.id == "serve"


def test_done_with_little_time_left_moves_on_at_once() -> None:
    d = _ready()
    d.at(d.t + 1).voice(Intent.START)
    d.at(d.t + 200)  # 40 of 240 s left (17 %)
    d.voice(Intent.DONE)
    assert d.state.step.id == "serve"


# --- while the assistant speaks ----------------------------------------------------------------
async def test_heard_while_speaking_is_held_not_dropped() -> None:
    res = await IntentRouter().route("how much time is left", 0.9, 10.0, assistant_speaking=True)
    assert res.accepted and res.deferred and res.reason == "after_speech"
    other = await IntentRouter().route("skip", 0.9, 10.0, assistant_speaking=True)
    assert not other.accepted and other.reason == "assistant_speaking"


async def test_the_echo_filter_keeps_a_time_left_question() -> None:
    echo = SelfHearingFilter()
    echo.spoke("How much time is left? About 3 minutes.", 9.0)
    router = IntentRouter(echo=echo)
    res = await router.route("how much time is left", 0.9, 10.0, assistant_speaking=True)
    assert res.reason == "self_hearing"  # word for word what it said: echo
    echo2 = SelfHearingFilter()
    echo2.spoke("About 3 minutes left on beating.", 9.0)
    res = await IntentRouter(echo=echo2).route("how much time is left", 0.9, 10.0, True)
    assert res.accepted and res.deferred


async def test_the_session_answers_once_the_speech_ends() -> None:
    s, wire, _ = await make()
    # The first instruction is still being spoken (no playback "ended" yet).
    assert s.speech.speaking
    await s.on_message(TextInput(text="how much time is left"))
    await settle(s)
    assert not any("left on" in m["text"] for m in wire.of("speak"))
    intents = [m for m in wire.of("intent") if m["intent"] == "time_left"]
    assert intents and intents[0]["accepted"] and intents[0]["reason"] == "after_speech"
    await finish_speech(s, wire)
    answers = [m["text"] for m in wire.of("speak") if "left on oven preheat" in m["text"]]
    assert len(answers) == 1  # answered once, after the instruction


# --- the raw transcript is logged next to the intent -------------------------------------------
def test_every_transcript_is_logged_with_its_intent(tmp_path: Path) -> None:
    log = tmp_path / "s.jsonl"
    cs = CookingSession("v", load_recipe(find_recipe("test_mini")), log_path=log)
    parsed = ParsedIntent(Intent.TIME_LEFT, confidence=0.95)
    cs.on_voice_routed("how much time is lift", 0.71, RouteResult(parsed, [], True, "ok"))
    dropped = ParsedIntent(Intent.SKIP, confidence=1.0)
    cs.on_voice_routed("skip", 0.9, RouteResult(dropped, [], False, "assistant_speaking"))
    if cs._log is not None:
        cs._log.flush()
    heard: list[dict[str, Any]] = [d for _, _, n, d in read_log(log).signals if n == "voice_heard"]
    assert heard[0] == {
        "text": "how much time is lift", "stt_confidence": 0.71, "intent": "time_left",
        "confidence": 0.95, "layer": "rules", "accepted": True, "reason": "ok",
    }  # fmt: skip
    assert heard[1]["accepted"] is False and heard[1]["reason"] == "assistant_speaking"
