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


class TimerInfo(BaseModel):
    """A timer the engine knows is running."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    id: str
    label: str
    kind: TimerKind
    ends_at: float
    step_id: str | None = None
    #: Seconds left when paused (None while running). A paused timer never fires.
    paused_remaining: float | None = None

    def remaining(self, now: float) -> float:
        """Seconds left at ``now`` (frozen while paused)."""
        if self.paused_remaining is not None:
            return self.paused_remaining
        return max(0.0, self.ends_at - now)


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
    #: Re-visiting a step whose ingredient is already in the bowl (after "back").
    review_only: bool = False
    #: Scale state captured on step entry; the step's plan does not change mid-step.
    step_scale_ok: bool = True
    #: Last wrong container seen on this step: (marker id, ingredient).
    last_wrong: tuple[int, str] | None = None

    # Cross-step state.
    hold: Hold | None = None
    last_instruction: str = ""
    timers: tuple[TimerInfo, ...] = ()
    timer_seq: int = 0
    #: When the wrong-container correction was last spoken (one cooldown for all containers).
    wrong_said_at: float | None = None
    completed_weight_steps: frozenset[str] = frozenset()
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
        """Look up a running timer."""
        for t in self.timers:
            if t.id == timer_id:
                return t
        return None

    def user_visible_timers(self) -> list[TimerInfo]:
        """Non-internal timers, soonest first."""
        return sorted(
            (t for t in self.timers if t.kind is not TimerKind.INTERNAL),
            key=lambda t: (t.paused_remaining is not None, t.ends_at, t.id),
        )
