"""State invariants. Used by property-based tests and available as a runtime assertion."""

from __future__ import annotations

import math

from app.domain.actions import TimerKind
from app.engine.flow import current_plan, step_timer_id
from app.engine.state import EngineState, Status, TimerPhase


class InvariantError(AssertionError):
    """A state invariant was violated."""


def check_invariants(state: EngineState) -> None:
    """Raise ``InvariantError`` if ``state`` is not internally consistent."""
    problems: list[str] = []
    n = len(state.recipe.steps)
    if not 0 <= state.step_index < n:
        problems.append(f"step_index {state.step_index} out of range 0..{n - 1}")
    ids = [t.id for t in state.timers]
    if len(ids) != len(set(ids)):
        problems.append(f"duplicate timer ids {ids}")
    for t in state.timers:
        if not math.isfinite(t.ends_at):
            problems.append(f"timer {t.id} has non-finite end")
    if state.status is Status.ENDED and state.timers:
        problems.append("ended session still has timers")
    if state.status is Status.FINISHING and not state.user_visible_timers():
        problems.append("finishing without timers")
    step_ids = {s.id for s in state.recipe.steps}
    if not state.completed_weight_steps <= step_ids:
        problems.append("completed_weight_steps has unknown ids")

    if state.status is Status.RUNNING and not problems:
        plan = current_plan(state)
        kinds = plan.leaf_kinds()
        if not state.satisfied <= kinds:
            problems.append(f"satisfied {set(state.satisfied)} not within {set(kinds)}")
        if state.weight_phase is not None and "weight_reached" not in kinds:
            problems.append("weight phase set on a step without an effective weight leaf")
        if state.mix_phase is not None and "mixing_done" not in kinds:
            problems.append("mix phase set on a step without a mixing leaf")
        if state.review_only and (state.weight_phase or state.mix_phase):
            problems.append("review-only step has active sensors")
        for t in state.timers:
            if t.kind in (TimerKind.STEP, TimerKind.INTERNAL) and t.step_id != state.step.id:
                problems.append(f"step-scoped timer {t.id} outlived its step")
            if t.kind is TimerKind.STEP and t.id != step_timer_id(state.step.id):
                problems.append(f"unexpected step timer {t.id}")
        st = state.timer(step_timer_id(state.step.id))
        if state.timer_phase in (TimerPhase.RUNNING, TimerPhase.PAUSED) and st is None:
            problems.append(f"step timer {state.timer_phase.value} but not in timers")
        if st is not None and state.timer_phase not in (TimerPhase.RUNNING, TimerPhase.PAUSED):
            problems.append("step timer exists while the step's timer is not started")
        if st is not None and (st.paused_remaining is not None) != (
            state.timer_phase is TimerPhase.PAUSED
        ):
            problems.append("step timer pause flag disagrees with the timer phase")
    if state.status is not Status.RUNNING and (
        state.weight_phase or state.mix_phase or state.timer_phase
    ):
        problems.append("sensor phases set while not running")
    if problems:
        raise InvariantError("; ".join(problems))
