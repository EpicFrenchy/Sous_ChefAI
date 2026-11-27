"""Resolve a step's *effective* completion condition.

A ``WeightReached`` leaf is replaced by ``VoiceConfirm`` when the scale cannot be trusted:
unknown density (no target grams), target below the scale's reliable resolution, or the scale is
disconnected. The reason is spoken so the user knows why.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.domain.conditions import (
    CompletionCondition,
    Composite,
    LeafCondition,
    VoiceConfirm,
    WeightReached,
    iter_leaves,
)
from app.domain.recipe import Ingredient, Recipe, Step
from app.engine import templates as T
from app.engine.config import EngineConfig


@dataclass(frozen=True)
class StepPlan:
    """How the engine will run one step."""

    condition: CompletionCondition
    ingredient: Ingredient | None
    weight_target: float | None
    weight_tolerance: float
    fallback_reason: str | None

    @property
    def leaves(self) -> list[LeafCondition]:
        """Effective leaf conditions."""
        return iter_leaves(self.condition)

    def leaf_kinds(self) -> frozenset[str]:
        """Kinds of the effective leaves."""
        return frozenset(leaf.kind for leaf in self.leaves)

    def has(self, kind: str) -> bool:
        """Whether the effective condition includes a leaf of ``kind``."""
        return kind in self.leaf_kinds()


def _replace_weight(cond: CompletionCondition) -> CompletionCondition:
    if isinstance(cond, WeightReached):
        return VoiceConfirm()
    if isinstance(cond, Composite):
        new = [_replace_weight(c) for c in cond.conditions]
        # Avoid duplicate VoiceConfirm leaves after replacement.
        dedup: list[CompletionCondition] = []
        seen_voice = False
        for c in new:
            if isinstance(c, VoiceConfirm):
                if seen_voice:
                    continue
                seen_voice = True
            dedup.append(c)
        return Composite(mode=cond.mode, conditions=dedup)
    return cond


def plan_step(recipe: Recipe, step: Step, config: EngineConfig, scale_connected: bool) -> StepPlan:
    """Compute the effective plan for ``step`` (pure)."""
    ingredient = recipe.ingredient(step.ingredient_refs[0]) if step.ingredient_refs else None
    weights = [c for c in iter_leaves(step.completion) if isinstance(c, WeightReached)]
    if not weights:
        return StepPlan(step.completion, ingredient, None, 0.0, None)
    leaf = weights[0]
    target = (
        leaf.target_grams
        if leaf.target_grams is not None
        else (ingredient.grams if ingredient else None)
    )
    name = ingredient.name if ingredient else "this"
    reason: str | None = None
    if target is None:
        reason = T.REASON_NO_DENSITY.format(ingredient=name)
    elif target < config.scale_min_reliable_g:
        reason = T.REASON_TINY.format(grams=T.fmt_grams(target))
    elif not scale_connected:
        reason = T.REASON_NO_SCALE
    if reason is not None:
        return StepPlan(_replace_weight(step.completion), ingredient, None, 0.0, reason)
    assert target is not None
    return StepPlan(step.completion, ingredient, target, leaf.tolerance_g(target), None)
