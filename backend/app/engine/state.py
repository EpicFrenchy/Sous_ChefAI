"""Immutable engine state."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.domain.actions import TimerKind
from app.domain.recipe import Recipe, Step
from app.engine.config import EngineConfig


class Status(StrEnum):
    """Session lifecycle."""

    IDLE = "idle"
    #: Before step 1: the recipe is read out; "start" (or "skip") begins cooking.
    BRIEFING = "briefing"
    RUNNING = "running"
    #: All steps done but parallel timers (e.g. the oven) are still running.
    FINISHING = "finishing"
    ENDED = "ended"


class WeightPhase(StrEnum):
    """Sub-state of a weight leaf on the current step."""

    AWAIT_CONTAINER = "await_container"
    POURING = "pouring"
    OVERSHOOT = "overshoot"
    DONE = "done"


class MixPhase(StrEnum):
    """Sub-state of a mixing leaf on the current step.

    The mixing detector (a HEURISTIC) only suggests: it never completes the step."""

    MIXING = "mixing"
    #: The detector thinks it is mixed and said so once; the user decides ("done").
    SUGGESTED = "suggested"
    DONE = "done"


class TimerPhase(StrEnum):
    """The current step's own duration timer ("beat for 3 minutes"), controlled by voice."""

    #: Announced; waits for "start" (the user may still be getting ready).
    READY = "ready"
    RUNNING = "running"
    #: Frozen by "wait"/"pause"; "resume" carries on with the time that was left.
    PAUSED = "paused"
    DONE = "done"


Hold = Literal["paused", "held"]


class TimerState(StrEnum):
    """Lifecycle of one timer."""

    #: Announced but waiting for "start" (a step's own timer only).
    NOT_STARTED = "not_started"
    RUNNING = "running"
    PAUSED = "paused"
    FINISHED = "finished"
    CANCELLED = "cancelled"


#: A ``TimerFired`` this early (seconds before the running time reaches the duration) is still
#: accepted: deadlines from a real clock land a hair either side of the exact instant.
FIRE_TOLERANCE_S = 0.5


class TimerInfo(BaseModel):
    """One timer the engine knows about.

    Remaining time is the duration minus the time spent RUNNING, measured from event
    timestamps (the injected clock): ``accumulated_s`` holds the running time of earlier
    stretches, ``running_since`` the start of the current one. Pauses add nothing. Nothing is
    counted in ticks.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")
    id: str
    label: str
    kind: TimerKind
    #: Whole seconds.
    duration_s: int = Field(ge=1)
    state: TimerState = TimerState.RUNNING
    #: The step it belongs to (None for a recipe timer started outside a step).
    step_id: str | None = None
    accumulated_s: float = Field(default=0.0, ge=0)
    running_since: float | None = None

    def running_s(self, now: float) -> float:
        """Seconds spent running up to ``now`` (pauses excluded)."""
        extra = 0.0
        if self.state is TimerState.RUNNING and self.running_since is not None:
            extra = max(0.0, now - self.running_since)
        return self.accumulated_s + extra

    def remaining(self, now: float) -> float:
        """Seconds left at ``now``: within [0, duration], frozen unless RUNNING."""
        return min(float(self.duration_s), max(0.0, self.duration_s - self.running_s(now)))

    @property
    def paused(self) -> bool:
        """Whether the timer is paused."""
        return self.state is TimerState.PAUSED

    @property
    def ends_at(self) -> float:
        """When a RUNNING timer runs out (infinite otherwise; for sorting)."""
        if self.state is TimerState.RUNNING and self.running_since is not None:
            return self.running_since + self.duration_s - self.accumulated_s
        return float("inf")

    def due(self, now: float) -> bool:
        """A firing at ``now`` is genuine: running, and run for (almost) the whole duration."""
        return (
            self.state is TimerState.RUNNING
            and self.running_s(now) >= self.duration_s - FIRE_TOLERANCE_S
        )

    def paused_at(self, now: float) -> TimerInfo:
        """This timer paused at ``now``."""
        return self.model_copy(
            update={
                "state": TimerState.PAUSED,
                "accumulated_s": min(float(self.duration_s), self.running_s(now)),
                "running_since": None,
            }
        )

    def resumed_at(self, now: float) -> TimerInfo:
        """This timer (paused or not started) running from ``now``."""
        return self.model_copy(update={"state": TimerState.RUNNING, "running_since": now})

    def ended(self, state: TimerState, now: float) -> TimerInfo:
        """This timer FINISHED or CANCELLED at ``now`` (its running time frozen)."""
        ran = min(float(self.duration_s), self.running_s(now))
        return self.model_copy(update={"state": state, "accumulated_s": ran, "running_since": None})


class EngineState(BaseModel):
    """Everything the engine knows. Replaced, never mutated."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    recipe: Recipe
    config: EngineConfig = Field(default_factory=EngineConfig)
    status: Status = Status.IDLE
    step_index: int = 0

    # Per-step progress (reset on step entry).
    satisfied: frozenset[str] = frozenset()
    weight_phase: WeightPhase | None = None
    poured_g: float = 0.0
    cues_given: tuple[float, ...] = ()
    mix_phase: MixPhase | None = None
    mix_started_at: float | None = None
    #: The step's own duration timer (None if the step has no duration).
    timer_phase: TimerPhase | None = None
    #: A range timer ("9 to 11 minutes") already gave its low-end check on this step.
    range_checked: bool = False
    #: "done" was said once with most of the step's timer left (the next "done" moves on).
    done_asked: bool = False
    #: Re-visiting a step whose ingredient is already in the bowl (after "back").
    review_only: bool = False
    #: Scale state captured on step entry; the step's plan does not change mid-step.
    step_scale_ok: bool = True
    #: Last wrong container seen on this step: (marker id, ingredient).
    last_wrong: tuple[int, str] | None = None

    # Cross-step state.
    hold: Hold | None = None
    last_instruction: str = ""
    #: Live timers: NOT_STARTED (a step's timer waiting for "start"), RUNNING or PAUSED.
    timers: tuple[TimerInfo, ...] = ()
    #: The last timers that FINISHED or were CANCELLED (newest last; for the debug page).
    past_timers: tuple[TimerInfo, ...] = ()
    timer_seq: int = 0
    #: When the wrong-container correction was last spoken (one cooldown for all containers).
    wrong_said_at: float | None = None
    completed_weight_steps: frozenset[str] = frozenset()
    #: Steps finished (condition met or "done"), and steps the cook skipped. Going back to a
    #: step takes it out of both. Progress = len(completed | skipped) (unique ids, never > total).
    completed_steps: frozenset[str] = frozenset()
    skipped_steps: frozenset[str] = frozenset()
    scale_connected: bool = True
    #: The current pour was paused because the scale disconnected mid-pour.
    scale_paused: bool = False
    camera_ok: bool = True
    #: When the camera stopped delivering frames (None while it works).
    camera_lost_at: float | None = None
    bowl_on_scale: bool = True
    last_voice: tuple[str, float] | None = None
    #: Uses per phrase-variant key (drives deterministic rotation).
    phrase_counts: dict[str, int] = Field(default_factory=dict)
    #: Read-out set to "ask": waiting for yes (read it) or no (start cooking).
    briefing_asked: bool = False
    #: A destructive command awaiting yes/no: (intent value, expires_at).
    pending_confirm: tuple[str, float] | None = None

    @property
    def step(self) -> Step:
        """The current step."""
        return self.recipe.steps[self.step_index]

    @property
    def is_last_step(self) -> bool:
        """Whether the current step is the final one."""
        return self.step_index == len(self.recipe.steps) - 1

    def timer(self, timer_id: str) -> TimerInfo | None:
        """Look up a live timer (not started, running or paused)."""
        for t in self.timers:
            if t.id == timer_id:
                return t
        return None

    def user_visible_timers(self) -> list[TimerInfo]:
        """Non-internal timers that are running or paused, soonest first (paused last)."""
        return sorted(
            (
                t
                for t in self.timers
                if t.kind is not TimerKind.INTERNAL and t.state is not TimerState.NOT_STARTED
            ),
            key=lambda t: (t.paused, t.ends_at, t.id),
        )
