"""Engine output actions, as a discriminated union on ``type``.

Actions are instructions to the edges (speech, UI, timers, sensors). They carry no timestamps so
that the same (state, event, now) always yields byte-identical actions.
"""

from __future__ import annotations

from enum import IntEnum, StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter


class SpeechPriority(IntEnum):
    """Higher value preempts lower. See docs/engine_rules.md for preemption rules."""

    CHATTER = 10
    CUE = 20
    INSTRUCTION = 30
    CORRECTION = 40
    SAFETY = 50


class TimerKind(StrEnum):
    """Why a timer exists.

    - ``recipe``: a parallel oven/stovetop timer; firing interrupts with a SAFETY alert.
    - ``step``: backs a ``TimerElapsed`` completion condition.
    - ``user``: set by voice ("set a timer for 5 minutes").
    - ``internal``: engine bookkeeping (e.g. the manual-confirmation offer); never spoken.
    """

    RECIPE = "recipe"
    STEP = "step"
    USER = "user"
    INTERNAL = "internal"


class _Action(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Speak(_Action):
    """Say ``text``. ``key`` identifies the utterance kind (for tests and dedupe)."""

    type: Literal["speak"] = "speak"
    text: str
    priority: SpeechPriority
    key: str = ""


class ShowStep(_Action):
    """Display a step on screen."""

    type: Literal["show_step"] = "show_step"
    step_id: str
    order: int
    total_steps: int
    instruction_text: str


class ExpectContainer(_Action):
    """Tell vision which tagged container we expect next."""

    type: Literal["expect_container"] = "expect_container"
    ingredient_id: str
    ingredient_name: str
    tag_id: int | None


class StartTimer(_Action):
    """Start a timer; the runtime emits TimerFired(timer_id) when it elapses."""

    type: Literal["start_timer"] = "start_timer"
    timer_id: str
    label: str
    seconds: float
    kind: TimerKind
    #: The step the timer belongs to; echoed back on its ``TimerFired``.
    step_id: str | None = None


class CancelTimer(_Action):
    """Cancel a timer if running."""

    type: Literal["cancel_timer"] = "cancel_timer"
    timer_id: str


class PauseTimer(_Action):
    """Freeze a running timer: the runtime cancels its deadline; the engine keeps what is left."""

    type: Literal["pause_timer"] = "pause_timer"
    timer_id: str


class ResumeTimer(_Action):
    """Run a paused timer again for the ``seconds`` it had left when it was paused (also used
    to re-arm a deadline that fired too early)."""

    type: Literal["resume_timer"] = "resume_timer"
    timer_id: str
    label: str
    seconds: float
    kind: TimerKind
    #: The step the timer belongs to; echoed back on its ``TimerFired``.
    step_id: str | None = None


class PlaySound(_Action):
    """A short sound on the cooking screen (the chime when a step's timer runs out)."""

    type: Literal["play_sound"] = "play_sound"
    sound: Literal["chime"] = "chime"


class StartWeightTracking(_Action):
    """Start tracking a pour toward ``target_grams`` (net of the tare)."""

    type: Literal["start_weight_tracking"] = "start_weight_tracking"
    target_grams: float
    tolerance_g: float


class StopWeightTracking(_Action):
    """Stop tracking the current pour."""

    type: Literal["stop_weight_tracking"] = "stop_weight_tracking"


class StartMixingDetection(_Action):
    """Start the (heuristic) mixing detector."""

    type: Literal["start_mixing_detection"] = "start_mixing_detection"
    min_seconds: float
    max_seconds: float
    #: Tuned detector parameters from the recipe step, if any.
    detector: dict[str, float] | None = None


class StopMixingDetection(_Action):
    """Stop the mixing detector."""

    type: Literal["stop_mixing_detection"] = "stop_mixing_detection"


class AdjustSpeech(_Action):
    """Change speaking rate / volume by steps (+1 faster/louder, -1 slower/quieter)."""

    type: Literal["adjust_speech"] = "adjust_speech"
    rate_step: int = 0
    volume_step: int = 0


class Tare(_Action):
    """Zero the scale with the bowl on it."""

    type: Literal["tare"] = "tare"


class EndSession(_Action):
    """The session is over."""

    type: Literal["end_session"] = "end_session"
    reason: str


class LogNote(_Action):
    """A structured note for the session log (overrides, fallbacks, anomalies)."""

    type: Literal["log_note"] = "log_note"
    code: str
    message: str
    data: dict[str, str | float | int | bool | None] = Field(default_factory=dict)


Action = Annotated[
    Speak
    | ShowStep
    | ExpectContainer
    | StartTimer
    | CancelTimer
    | PauseTimer
    | ResumeTimer
    | PlaySound
    | StartWeightTracking
    | StopWeightTracking
    | StartMixingDetection
    | StopMixingDetection
    | Tare
    | AdjustSpeech
    | EndSession
    | LogNote,
    Field(discriminator="type"),
]

ACTION_ADAPTER: TypeAdapter[Action] = TypeAdapter(Action)
