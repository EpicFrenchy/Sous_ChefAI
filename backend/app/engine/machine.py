"""The dialogue state machine: ``step(state, event) -> (state, actions)``.

Pure and deterministic (design decision 4): no I/O, no randomness, no clock reads. Time comes
from ``event.ts_mono``, which the edges stamp from an injected ``Clock``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from app.domain.actions import Action, SpeechPriority
from app.domain.events import (
    BowlLifted,
    BowlReplaced,
    CameraLost,
    CameraRestored,
    EventBase,
    IngredientCandidateSeen,
    IngredientConfirmed,
    IngredientLost,
    Intent,
    MixingDoneEvent,
    MixingInconclusive,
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
from app.domain.recipe import Recipe
from app.engine import templates as T
from app.engine.config import EngineConfig
from app.engine.flow import end_session
from app.engine.handlers import info, mixing, timers, voice, weight
from app.engine.state import EngineState, Status
from app.engine.txn import Txn


def initial_state(recipe: Recipe, config: EngineConfig | None = None) -> EngineState:
    """A fresh, idle state for ``recipe``."""
    return EngineState(recipe=recipe, config=config or EngineConfig())


def _ignore(tx: Txn, ev: Any) -> None:
    return None


def _session_started(tx: Txn, ev: SessionStarted) -> None:
    if ev.recipe_id != tx.state.recipe.id:
        tx.note("recipe_mismatch", "SessionStarted for another recipe", recipe_id=ev.recipe_id)
        return
    voice.start(tx)


def _session_ended(tx: Txn, ev: SessionEnded) -> None:
    if tx.state.status is not Status.ENDED:
        tx.say(T.SESSION_ENDED, SpeechPriority.INSTRUCTION, "ended", remember=False)
        end_session(tx, ev.reason)


def _camera_lost(tx: Txn, ev: CameraLost) -> None:
    on_mixing = tx.state.mix_phase is not None and tx.state.camera_ok
    weight.on_camera_lost(tx, ev)
    if on_mixing:
        mixing.on_mixing_inconclusive(
            tx, MixingInconclusive(reason="vision_lost", ts_mono=ev.ts_mono, source=ev.source)
        )


def _user_done(tx: Txn, ev: UserDone) -> None:
    voice.on_voice(tx, VoiceCommand(intent=Intent.DONE, ts_mono=ev.ts_mono, source="user"))


_HANDLERS: dict[type[EventBase], Callable[[Txn, Any], None]] = {
    VoiceCommand: voice.on_voice,
    UserDone: _user_done,
    IngredientConfirmed: weight.on_ingredient_confirmed,
    WrongIngredientShown: weight.on_wrong_ingredient,
    IngredientCandidateSeen: _ignore,  # screen and log only
    # Recorded in the log only. ``last_wrong`` is kept so a later "no, this is X" override
    # still logs which container was detected.
    IngredientLost: _ignore,
    PourProgress: weight.on_progress,
    TargetReached: weight.on_target,
    Overshoot: weight.on_overshoot,
    BowlLifted: weight.on_bowl_lifted,
    BowlReplaced: weight.on_bowl_replaced,
    ScaleDisconnected: weight.on_scale_disconnected,
    ScaleReconnected: weight.on_scale_reconnected,
    CameraLost: _camera_lost,
    CameraRestored: weight.on_camera_restored,
    WeightStable: _ignore,
    MixingStarted: _ignore,  # the user starts the timer, not the camera
    MixingPlateau: _ignore,
    MixingDoneEvent: mixing.on_mixing_done,
    MixingInconclusive: mixing.on_mixing_inconclusive,
    TimerStarted: timers.on_timer_started,
    TimerFired: timers.on_timer_fired,
    SessionStarted: _session_started,
    SessionEnded: _session_ended,
    QuestionAnswered: info.on_question_answered,
}


#: Completion events tied to the step that armed the sensor (``step_id`` stamped at the edge).
STEP_SCOPED = (TargetReached, MixingDoneEvent)


def _for_another_step(state: EngineState, event: EventBase) -> bool:
    """A step-scoped completion event stamped with a step that is not the current one."""
    if not isinstance(event, STEP_SCOPED) or event.step_id is None:
        return False
    return state.status is not Status.RUNNING or event.step_id != state.step.id


def step(state: EngineState, event: EventBase) -> tuple[EngineState, list[Action]]:
    """Apply one event. Returns the new state and the actions for the edges to perform."""
    handler = _HANDLERS.get(type(event))
    if handler is None:  # pragma: no cover - every Event type is mapped (tested)
        return state, []
    if state.status is Status.ENDED and not isinstance(event, TimerFired):
        return state, []
    tx = Txn(state, event.ts_mono)
    if _for_another_step(state, event):
        # Produced for a step the session has already left (a queued sensor event racing a
        # step change): it must never complete the step that is current now.
        tx.note(
            "event_wrong_step",
            "Sensor event for another step ignored",
            event=str(getattr(event, "type", "")),
            event_step=getattr(event, "step_id", None),
        )
        return tx.result()
    handler(tx, event)
    return tx.result()


def run(state: EngineState, events: Iterable[EventBase]) -> tuple[EngineState, list[Action]]:
    """Fold ``step`` over ``events`` (convenience for tests and replay)."""
    out: list[Action] = []
    for ev in events:
        state, actions = step(state, ev)
        out.extend(actions)
    return state, out
