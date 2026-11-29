"""Metrics from a session log (``SessionLog``). Pure computation, no LLM.

- ``total_s``: SessionStarted to the end (EndSession or the last event).
- ``steps``: per step, the time from its ShowStep to the next one, against an **expected** time
  (estimated: a timer's duration; mixing between its min and max windows (midpoint); weighing
  ~20 s + grams / 25 g/s; other steps 30 s). ``over_by_s`` is the excess beyond 1.5× expected.
- ``idle_gaps``: stretches over ``idle_gap_s`` with no event at all while the step was not
  waiting for a timer.
- counts: wrong-container corrections, overshoots, repeat requests, skipped steps, pauses.
- ``mixing_s``: total time spent on mixing steps.
"""

from __future__ import annotations

import itertools
from typing import Any

from app.domain.actions import EndSession, ShowStep, Speak
from app.domain.conditions import MixingDone, TimerElapsed, WeightReached, iter_leaves
from app.domain.events import Intent, Overshoot, SessionStarted, VoiceCommand
from app.domain.recipe import Recipe, Step
from app.storage.session_log import SessionLog


def expected_s(step: Step, recipe: Recipe) -> float:
    """An estimate of how long a step should take."""
    leaves = list(iter_leaves(step.completion))
    for leaf in leaves:
        if isinstance(leaf, TimerElapsed):
            return leaf.seconds
    for leaf in leaves:
        if isinstance(leaf, MixingDone):
            return (leaf.min_seconds + leaf.max_seconds) / 2
    for leaf in leaves:
        if isinstance(leaf, WeightReached):
            grams = leaf.target_grams
            if grams is None and step.ingredient_refs:
                grams = recipe.ingredient(step.ingredient_refs[0]).grams
            return 20 + (grams or 0) / 25
    return 30.0


def compute_metrics(log: SessionLog, idle_gap_s: float = 90.0) -> dict[str, Any]:
    """All metrics for the notes (JSON-ready)."""
    recipe = log.recipe
    by_id = {s.id: s for s in recipe.steps}
    times = [e.ts_mono for e in log.events]
    start = next(
        (e.ts_mono for e in log.events if isinstance(e, SessionStarted)), times[0] if times else 0.0
    )
    end = times[-1] if times else start
    shows: list[tuple[float, str]] = []
    counts = {"wrong_container": 0, "overshoots": 0, "repeats": 0, "skips": 0, "pauses": 0}
    for ev, acts in zip(log.events, log.actions, strict=True):
        if isinstance(ev, Overshoot):
            counts["overshoots"] += 1
        if isinstance(ev, VoiceCommand):
            if ev.intent in (Intent.REPEAT, Intent.SAY_DIFFERENTLY):
                counts["repeats"] += 1
            if ev.intent in (Intent.PAUSE, Intent.WAIT):
                counts["pauses"] += 1
        for a in acts:
            if isinstance(a, ShowStep):
                shows.append((ev.ts_mono, a.step_id))
            elif isinstance(a, Speak) and a.key == "wrong":
                counts["wrong_container"] += 1
            elif isinstance(a, EndSession):
                end = ev.ts_mono
            elif getattr(a, "code", None) == "step_skipped":
                counts["skips"] += 1
    steps: list[dict[str, Any]] = []
    mixing_s = 0.0
    timer_windows: list[tuple[float, float]] = []
    for k, (t, sid) in enumerate(shows):
        t_next = shows[k + 1][0] if k + 1 < len(shows) else end
        step = by_id.get(sid)
        if step is None:
            continue
        actual = max(0.0, t_next - t)
        exp = expected_s(step, recipe)
        kinds = [leaf.kind for leaf in iter_leaves(step.completion)]
        if "mixing_done" in kinds:
            mixing_s += actual
        if "timer_elapsed" in kinds:
            timer_windows.append((t, t_next))
        steps.append(
            {
                "order": step.order,
                "step_id": sid,
                "text": step.instruction_text,
                "actual_s": round(actual, 1),
                "expected_s": round(exp, 1),
                "over_by_s": round(max(0.0, actual - 1.5 * exp), 1),
            }
        )
    gaps: list[dict[str, float]] = []
    for t1, t2 in itertools.pairwise(times):
        quiet = not any(w0 <= t1 and t2 <= w1 + 1 for w0, w1 in timer_windows)
        if t2 - t1 >= idle_gap_s and quiet:
            gaps.append({"from_s": round(t1 - start, 1), "length_s": round(t2 - t1, 1)})
    return {
        "recipe": recipe.title,
        "total_s": round(max(0.0, end - start), 1),
        "steps_completed": len(shows),
        "steps_total": len(recipe.steps),
        "steps": steps,
        "slowest_step": max(steps, key=lambda s: s["over_by_s"])["order"]
        if any(s["over_by_s"] for s in steps)
        else None,
        "idle_gaps": gaps,
        "mixing_s": round(mixing_s, 1),
        **counts,
    }
