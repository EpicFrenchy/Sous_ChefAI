"""Property-based tests: invariants hold for arbitrary event sequences."""

from __future__ import annotations

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from app.domain.actions import LogNote, ResumeTimer, Speak, SpeechPriority, TimerKind
from app.domain.events import (
    BowlLifted,
    BowlReplaced,
    CameraLost,
    CameraRestored,
    EventBase,
    IngredientConfirmed,
    Intent,
    MixingDoneEvent,
    MixingPlateau,
    MixingStarted,
    Overshoot,
    PourProgress,
    QuestionAnswered,
    ScaleDisconnected,
    ScaleReconnected,
    SessionEnded,
    SessionStarted,
    TargetReached,
    TimerFired,
    TimerStarted,
    UserDone,
    VoiceCommand,
    WeightStable,
    WrongIngredientShown,
)
from app.engine.machine import initial_state, step
from app.engine.state import Status
from app.engine.validate import check_invariants
from tests.engine_helpers import make_recipe

RECIPE = make_recipe()
NON_TERMINAL = [i for i in Intent if i is not Intent.STOP_SESSION]
TARGETS = st.sampled_from([120.0, 100.0, 50.0])
GRAMS = st.floats(min_value=0, max_value=300, allow_nan=False)
TIMER_IDS = st.sampled_from(
    ["oven", "step:rest", "mixmax:mix", "mixmin:mix", "user:1", "ghost", "step:flour"]
)

events: st.SearchStrategy[EventBase] = st.one_of(
    st.builds(
        VoiceCommand,
        intent=st.sampled_from(NON_TERMINAL),
        slot=st.sampled_from([None, "flour", "sugar", "oven"]),
        value=st.sampled_from([None, 30.0, 300.0]),
    ),
    st.builds(
        IngredientConfirmed,
        marker_id=st.one_of(st.none(), st.integers(1, 4)),
        ingredient=st.sampled_from(["flour", "sugar", "salt"]),
        evidence=st.sampled_from(["camera", "manual", "simulated"]),
    ),
    st.builds(WrongIngredientShown, marker_id=st.integers(1, 4), ingredient=st.just("sugar")),
    st.builds(CameraLost),
    st.builds(CameraRestored),
    st.builds(WeightStable, grams=GRAMS),
    st.builds(PourProgress, grams=GRAMS, target_grams=TARGETS),
    st.builds(TargetReached, grams=GRAMS, target_grams=TARGETS),
    st.builds(Overshoot, grams=GRAMS, target_grams=TARGETS),
    st.builds(BowlLifted),
    st.builds(BowlReplaced, grams=GRAMS),
    st.builds(ScaleDisconnected),
    st.builds(ScaleReconnected),
    st.builds(MixingStarted),
    st.builds(MixingPlateau, score=st.floats(0, 1)),
    st.builds(MixingDoneEvent),
    st.builds(TimerStarted, timer_id=TIMER_IDS, label=st.just("x"), seconds=st.just(5.0)),
    st.builds(TimerFired, timer_id=TIMER_IDS, label=st.sampled_from(["", "Oven"])),
    st.builds(UserDone),
    st.builds(SessionStarted, recipe_id=st.sampled_from(["test_recipe", "other"])),
)

# Bias toward commands that move through the recipe so later steps get explored.
progress: st.SearchStrategy[EventBase] = st.one_of(
    st.builds(VoiceCommand, intent=st.sampled_from([Intent.DONE, Intent.SKIP, Intent.BACK])),
    st.builds(TimerFired, timer_id=st.sampled_from(["mixmax:mix", "step:rest", "oven"])),
)

_body = st.lists(
    st.tuples(
        st.floats(min_value=0, max_value=30, allow_nan=False),
        st.one_of(events, progress, progress),
    ),
    min_size=1,
    max_size=60,
).flatmap(
    # Terminal events go last (if at all) so most of each sequence explores the recipe.
    lambda seq: st.sampled_from(
        [
            seq,
            [*seq, (1.0, SessionEnded())],
            [*seq, (1.0, VoiceCommand(intent=Intent.STOP_SESSION))],
            [*seq, (1.0, SessionEnded()), (5.0, TimerFired(timer_id="oven"))],
        ]
    )
)

# Start at a random step (k skips, spaced past the voice debounce) so every step is explored.
timeline = st.tuples(st.integers(0, len(RECIPE.steps) - 1), _body).map(
    lambda kb: [(2.0, VoiceCommand(intent=Intent.SKIP))] * kb[0] + kb[1]
)

ADVANCING_VOICE = {
    Intent.DONE,
    Intent.CLOSE_ENOUGH,
    Intent.CONTINUE,
    Intent.RESUME,
    Intent.SKIP,
    Intent.START,
    Intent.CONFIRM_YES,  # confirms a pending low-confidence skip
}

SETTINGS = settings(max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow])


def _can_advance(ev: EventBase) -> bool:
    """Events that are completion signals or explicit skips (or that start the session)."""
    if isinstance(ev, VoiceCommand):
        return ev.intent in ADVANCING_VOICE
    return isinstance(ev, TargetReached | UserDone | TimerFired | MixingDoneEvent | SessionStarted)


def _drive(seq: list[tuple[float, EventBase]]):  # type: ignore[no-untyped-def]
    state = initial_state(RECIPE)
    state, _ = step(state, SessionStarted(recipe_id=RECIPE.id))
    t = 0.0
    for dt, ev in seq:
        t += dt
        ev = ev.model_copy(update={"ts_mono": t})
        new, actions = step(state, ev)
        yield state, ev, new, actions
        state = new


@SETTINGS
@given(timeline)
def test_state_always_valid(seq: list[tuple[float, EventBase]]) -> None:
    for _, _, new, _ in _drive(seq):
        check_invariants(new)


@SETTINGS
@given(timeline)
def test_never_advances_without_completion_or_skip(seq: list[tuple[float, EventBase]]) -> None:
    for old, ev, new, _ in _drive(seq):
        progressed = new.step_index > old.step_index or (
            old.status is Status.RUNNING
            and new.status in (Status.FINISHING, Status.ENDED)
            and not (isinstance(ev, VoiceCommand) and ev.intent is Intent.STOP_SESSION)
            and not isinstance(ev, SessionEnded)
        )
        if progressed:
            assert _can_advance(ev), f"advanced on {type(ev).__name__}"
        if new.step_index < old.step_index:
            assert isinstance(ev, VoiceCommand) and ev.intent in (Intent.BACK, Intent.CONFIRM_YES)


@SETTINGS
@given(timeline)
def test_timer_fired_is_never_lost(seq: list[tuple[float, EventBase]]) -> None:
    """Every TimerFired leaves a trace. A genuine one (the timer ran its whole duration, for its
    own step) alerts with SAFETY speech; an early, stale or unknown one is logged instead (and
    an early one is re-armed, never treated as finished)."""
    for old, ev, new, actions in _drive(seq):
        if not isinstance(ev, TimerFired):
            continue
        assert actions, "TimerFired produced no action at all"
        info = old.timer(ev.timer_id)
        genuine = (
            info is not None
            and info.kind is not TimerKind.INTERNAL
            and info.due(ev.ts_mono)
            and (ev.step_id is None or ev.step_id == info.step_id)
            and (
                info.kind is not TimerKind.STEP
                or (old.status is Status.RUNNING and info.step_id == old.step.id)
            )
        )
        if genuine:
            assert any(
                isinstance(a, Speak) and a.priority is SpeechPriority.SAFETY for a in actions
            )
        elif info is None or not info.due(ev.ts_mono):
            assert any(isinstance(a, LogNote) for a in actions)
        if info is not None and not info.due(ev.ts_mono) and info.state.value == "running":
            assert any(isinstance(a, ResumeTimer) for a in actions), "early fire not re-armed"
            assert any(t.id == info.id for t in new.timers), "early fire ended the timer"


@SETTINGS
@given(timeline)
def test_repeat_does_not_change_state(seq: list[tuple[float, EventBase]]) -> None:
    for _, _, new, _ in _drive(seq):
        again, actions = step(new, VoiceCommand(intent=Intent.REPEAT, ts_mono=1e6))
        assert again is new
        assert all(isinstance(a, Speak) for a in actions)


@SETTINGS
@given(timeline)
def test_deterministic(seq: list[tuple[float, EventBase]]) -> None:
    a = [x.model_dump() for *_, acts in _drive(seq) for x in acts]
    b = [x.model_dump() for *_, acts in _drive(seq) for x in acts]
    assert a == b


STATELESS_INTENTS = [
    Intent.REPEAT,
    Intent.SAY_DIFFERENTLY,
    Intent.WHATS_NEXT,
    Intent.HOW_MUCH,
    Intent.OTHER_QUESTION,
    Intent.SPEAK_SLOWER,
    Intent.SPEAK_FASTER,
    Intent.LOUDER,
    Intent.QUIETER,
]


@SETTINGS
@given(timeline, st.sampled_from(STATELESS_INTENTS))
def test_information_intents_and_answers_never_change_state(
    seq: list[tuple[float, EventBase]], intent: Intent
) -> None:
    for _, _, new, _ in _drive(seq):
        same, _ = step(new, VoiceCommand(intent=intent, slot="flour", ts_mono=1e6))
        assert same is new
        same, _ = step(new, QuestionAnswered(question="q", answer="a", ts_mono=1e6))
        assert same is new
