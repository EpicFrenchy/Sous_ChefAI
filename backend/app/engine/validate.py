"""State invariants. Used by property-based tests and available as a runtime assertion."""

from __future__ import annotations

import math

from app.domain.actions import TimerKind
from app.engine.flow import current_plan, step_timer_id
from app.engine.state import EngineState, Status, TimerPhase, TimerState


class InvariantError(AssertionError):
    """A state invariant was violated."""


def check_invariants(state: EngineState) -> None:
    """Raise ``InvariantError`` if ``state`` is not internally consistent."""
    problems: list[str] = []
    n = len(state.recipe.steps)
    if not 0 <= state.step_index < n:
        problems.append(f"step_index {state.step_index} out of range 0..{n - 1}")
    step_ids = {st.id for st in state.recipe.steps}
    done, skipped = state.completed_steps, state.skipped_steps
    if done & skipped:
        problems.append(f"steps both completed and skipped: {sorted(done & skipped)}")
    if not (done | skipped) <= step_ids:
        problems.append(f"progress has unknown steps: {sorted((done | skipped) - step_ids)}")
    if state.status.value == "running" and state.step.id in done | skipped:
        problems.append(f"current step {state.step.id} is already counted as left")
    ids = [t.id for t in state.timers]
    if len(ids) != len(set(ids)):
        problems.append(f"duplicate timer ids {ids}")
    for t in state.timers:
        if t.state in (TimerState.FINISHED, TimerState.CANCELLED):
            problems.append(f"timer {t.id} is {t.state.value} but still live")
        if (t.state is TimerState.RUNNING) != (t.running_since is not None):
            problems.append(f"timer {t.id}: running_since disagrees with state {t.state.value}")
        if t.running_since is not None and not math.isfinite(t.running_since):
            problems.append(f"timer {t.id} has a non-finite start")
        if t.accumulated_s > t.duration_s + 1.0:
            problems.append(f"timer {t.id} ran {t.accumulated_s:.1f} s of {t.duration_s} s")
        if t.state is TimerState.NOT_STARTED and t.kind is not TimerKind.STEP:
            problems.append(f"only a step's own timer waits for start ({t.id})")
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
        expected = (
            {
                TimerPhase.READY: TimerState.NOT_STARTED,
                TimerPhase.RUNNING: TimerState.RUNNING,
                TimerPhase.PAUSED: TimerState.PAUSED,
            }.get(state.timer_phase)
            if state.timer_phase is not None
            else None
        )
        if expected is not None and (st is None or st.state is not expected):
            got = None if st is None else st.state.value
            problems.append(f"step timer phase {state.timer_phase} but timer state {got}")
        if st is not None and expected is None:
            problems.append("step timer exists while the step's timer is not live")
    if state.status is not Status.RUNNING and (
        state.weight_phase or state.mix_phase or state.timer_phase
    ):
        problems.append("sensor phases set while not running")
    if problems:
        raise InvariantError("; ".join(problems))
