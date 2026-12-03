"""Metrics from a session log (``SessionLog``). Pure computation, no LLM.

- ``total_s``: SessionStarted to the end (EndSession or the last event).
- **Progress** counts **unique step ids**: ``steps_completed`` = steps finished, ``skips`` = steps
  skipped, never more than ``steps_total``. The source is the engine's ``step_completed`` /
  ``step_skipped`` / ``step_uncompleted`` notes (going back reopens a step); logs written before
  those notes existed are read from the ShowStep sequence (forward = left complete, back =
  reopened). Re-entering a step never counts it twice.
- ``steps``: **one row per recipe step, in recipe order**: ``status`` (completed, skipped,
  unfinished = visited but not finished, not_reached), ``visits``, ``actual_s`` (time on the step
  across all visits, measured from the log), ``timer_s`` (how long the step's own timer really
  ran, from the engine's timer notes; None if the step has no timer or it never ran) and
  ``expected_s`` (an **estimate**: a timer's duration; mixing between its min and max windows
  (midpoint); weighing ~20 s + grams / 25 g/s; other steps 30 s). The plan is never copied
  into ``actual_s``. ``over_by_s`` is the excess beyond 1.5x expected.
- ``idle_gaps``: stretches over ``idle_gap_s`` with no event at all while the step was not
  waiting for a timer.
- counts: wrong-container corrections, overshoots, repeat requests, skipped steps, pauses.
- ``mixing_s``: total time spent on mixing steps.
"""

from __future__ import annotations

import itertools
from typing import Any

from app.domain.actions import EndSession, LogNote, ShowStep, Speak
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


PROGRESS_NOTES = ("step_completed", "step_skipped", "step_uncompleted")


def _progress(log: SessionLog) -> tuple[set[str], set[str]]:
    """Completed and skipped step ids at the end of the session (unique ids)."""
    acts_all = [a for acts in log.actions for a in acts]
    notes = [a for a in acts_all if isinstance(a, LogNote) and a.code in PROGRESS_NOTES]
    completed: set[str] = set()
    skipped: set[str] = set()
    if any(n.code != "step_skipped" for n in notes):
        for n in notes:
            sid = str(n.data.get("step_id"))
            completed.discard(sid)
            skipped.discard(sid)
            if n.code == "step_completed":
                completed.add(sid)
            elif n.code == "step_skipped":
                skipped.add(sid)
        return completed, skipped
    # Older logs: read the ShowStep sequence.
    order = {st.id: i for i, st in enumerate(log.recipe.steps)}
    current: str | None = None
    for acts in log.actions:
        skip_ids = {
            str(a.data.get("step_id"))
            for a in acts
            if isinstance(a, LogNote) and a.code == "step_skipped"
        }
        for a in acts:
            if isinstance(a, ShowStep):
                if current is not None and order.get(a.step_id, -1) > order.get(current, -1):
                    (skipped if current in skip_ids else completed).add(current)
                elif current is not None:  # back: the step shown is open again
                    completed.discard(a.step_id)
                    skipped.discard(a.step_id)
                current = a.step_id
            elif isinstance(a, EndSession) and a.reason == "completed" and current is not None:
                (skipped if current in skip_ids else completed).add(current)
                current = None
    # The last step left by finishing: the session ended completed after it.
    return completed, skipped


def _timer_running(log: SessionLog) -> dict[str, float]:
    """Seconds each step's own timer really ran (finished or cancelled notes)."""
    out: dict[str, float] = {}
    for acts in log.actions:
        for a in acts:
            if isinstance(a, LogNote) and a.code in ("timer_finished", "timer_cancelled"):
                tid = str(a.data.get("id", ""))
                if tid.startswith("step:"):
                    sid = tid.removeprefix("step:")
                    out[sid] = out.get(sid, 0.0) + float(a.data.get("running_s") or 0.0)
    return out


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
    counts = {"wrong_container": 0, "overshoots": 0, "repeats": 0, "pauses": 0}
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
    completed, skipped = _progress(log)
    timer_ran = _timer_running(log)
    visits: dict[str, int] = {}
    on_step: dict[str, float] = {}
    mixing_s = 0.0
    timer_windows: list[tuple[float, float]] = []
    for k, (t, sid) in enumerate(shows):
        t_next = shows[k + 1][0] if k + 1 < len(shows) else end
        step = by_id.get(sid)
        if step is None:
            continue
        actual = max(0.0, t_next - t)
        visits[sid] = visits.get(sid, 0) + 1
        on_step[sid] = on_step.get(sid, 0.0) + actual
        kinds = [leaf.kind for leaf in iter_leaves(step.completion)]
        if "mixing_done" in kinds:
            mixing_s += actual
        if "timer_elapsed" in kinds:
            timer_windows.append((t, t_next))
    steps: list[dict[str, Any]] = []
    for step in recipe.steps:
        sid = step.id
        exp = expected_s(step, recipe)
        actual = on_step.get(sid, 0.0)
        if sid in completed:
            status = "completed"
        elif sid in skipped:
            status = "skipped"
        elif sid in visits:
            status = "unfinished"
        else:
            status = "not_reached"
        ran = timer_ran.get(sid)
        steps.append(
            {
                "order": step.order,
                "step_id": sid,
                "text": step.instruction_text,
                "status": status,
                "visits": visits.get(sid, 0),
                "actual_s": round(actual, 1),
                "timer_s": None if ran is None else round(ran, 1),
                "expected_s": round(exp, 1),
                "over_by_s": round(max(0.0, actual - 1.5 * exp), 1) if sid in visits else 0.0,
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
        "steps_completed": len(completed & by_id.keys()),
        "steps_total": len(recipe.steps),
        "steps": steps,
        "slowest_step": max(steps, key=lambda s: s["over_by_s"])["order"]
        if any(s["over_by_s"] for s in steps)
        else None,
        "idle_gaps": gaps,
        "mixing_s": round(mixing_s, 1),
        "skips": len(skipped & by_id.keys()),
        **counts,
    }
