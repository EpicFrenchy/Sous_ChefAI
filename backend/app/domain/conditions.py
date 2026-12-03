"""Step completion conditions, as a discriminated union on ``kind``.

Reliability notes (design decision 7):
- ``WeightReached`` is reliable: it is checked against a load cell.
- ``VoiceConfirm`` and ``TimerElapsed`` are reliable by construction.
- ``MixingDone`` is a HEURISTIC: it depends on a tunable video signal and always has a
  time-based fallback (``max_seconds``).
"""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class _Leaf(_Frozen):
    #: Generated automatically by the recipe importer: a human should check it in the editor.
    auto: bool = False


class WeightReached(_Leaf):
    """Complete when the bowl gains ``target_grams`` within tolerance.

    ``target_grams=None`` means "use the referenced ingredient's computed grams". If those are
    also unknown (no density), the engine falls back to ``VoiceConfirm``.
    """

    kind: Literal["weight_reached"] = "weight_reached"
    target_grams: float | None = Field(default=None, gt=0)
    tolerance_pct: float = Field(default=0.03, ge=0, le=0.5)
    tolerance_abs_g: float = Field(default=2.0, ge=0)

    def tolerance_g(self, target_grams: float | None = None) -> float:
        """Allowed deviation in grams: the larger of the relative and absolute tolerances."""
        target = target_grams if target_grams is not None else (self.target_grams or 0.0)
        return max(target * self.tolerance_pct, self.tolerance_abs_g)


class VoiceConfirm(_Leaf):
    """Complete when the user says "done" (or presses the done button)."""

    kind: Literal["voice_confirm"] = "voice_confirm"
    prompt: str | None = None


class TimerElapsed(_Leaf):
    """Complete when a step timer of ``seconds`` fires.

    A range ("bake 9 to 11 minutes") keeps both ends: ``seconds`` is the low end (the timer),
    ``max_seconds`` the high end. At the low end the cook is asked to check; a second alert
    follows at the high end.
    """

    kind: Literal["timer_elapsed"] = "timer_elapsed"
    seconds: float = Field(gt=0)
    max_seconds: float | None = None
    label: str | None = None

    @model_validator(mode="after")
    def _check_range(self) -> TimerElapsed:
        if self.max_seconds is not None and self.max_seconds <= self.seconds:
            raise ValueError("max_seconds must be greater than seconds (the low end)")
        return self


class MixingDone(_Leaf):
    """Complete when the (heuristic) mixing detector concludes and ``min_seconds`` have passed.

    If ``max_seconds`` pass without a detection, the engine falls back to asking the user.
    """

    kind: Literal["mixing_done"] = "mixing_done"
    min_seconds: float = Field(default=0, ge=0)
    max_seconds: float = Field(gt=0)
    #: Detector parameters tuned for this step (``tune_mixing``); None means defaults.
    detector: dict[str, float] | None = None

    @model_validator(mode="after")
    def _check_range(self) -> MixingDone:
        if self.max_seconds < self.min_seconds:
            raise ValueError("max_seconds must be >= min_seconds")
        return self


class Composite(_Frozen):
    """Complete when all (``mode='all'``) or any (``mode='any'``) sub-conditions complete."""

    kind: Literal["composite"] = "composite"
    mode: Literal["all", "any"]
    conditions: list[CompletionCondition] = Field(min_length=1)


CompletionCondition = Annotated[
    WeightReached | VoiceConfirm | TimerElapsed | MixingDone | Composite,
    Field(discriminator="kind"),
]

LeafCondition = WeightReached | VoiceConfirm | TimerElapsed | MixingDone

Composite.model_rebuild()


def iter_leaves(cond: CompletionCondition) -> list[LeafCondition]:
    """Return the leaf conditions of ``cond`` in depth-first order."""
    if isinstance(cond, Composite):
        out: list[LeafCondition] = []
        for c in cond.conditions:
            out.extend(iter_leaves(c))
        return out
    return [cond]


def is_satisfied(cond: CompletionCondition, satisfied_kinds: frozenset[str]) -> bool:
    """Evaluate ``cond`` given the set of leaf kinds that have completed for this step."""
    if isinstance(cond, Composite):
        results = [is_satisfied(c, satisfied_kinds) for c in cond.conditions]
        return all(results) if cond.mode == "all" else any(results)
    return cond.kind in satisfied_kinds
