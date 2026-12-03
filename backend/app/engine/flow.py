"""Step lifecycle: enter, complete, advance, go back, finish."""

from __future__ import annotations

from app.domain.actions import (
    CancelTimer,
    EndSession,
    ExpectContainer,
    ShowStep,
    SpeechPriority,
    StartMixingDetection,
    StartTimer,
    StartWeightTracking,
    StopMixingDetection,
    StopWeightTracking,
    Tare,
    TimerKind,
)
from app.domain.conditions import MixingDone, TimerElapsed, is_satisfied
from app.engine import templates as T
from app.engine.plan import StepPlan, plan_step
from app.engine.state import (
    EngineState,
    MixPhase,
    Status,
    TimerInfo,
    TimerPhase,
    TimerState,
    WeightPhase,
)
from app.engine.txn import Txn

P = SpeechPriority


def current_plan(state: EngineState) -> StepPlan:
    """Effective plan of the current step."""
    return plan_step(state.recipe, state.step, state.config, state.step_scale_ok)


def step_timer_id(step_id: str) -> str:
    """Id of the timer backing a step's TimerElapsed condition."""
    return f"step:{step_id}"


def manual_offer_id(step_id: str) -> str:
    """Internal timer: offer manual confirmation after the camera has been lost a while."""
    return f"manual:{step_id}"


def step_duration(state: EngineState) -> tuple[float, str] | None:
    """The step's own duration, run by a voice-controlled timer: (seconds, label).

    A ``TimerElapsed`` leaf ("let it rest 5 minutes", "cook side one 2 minutes"), else a mixing
    leaf's ``min_seconds`` ("beat for 90 seconds"). None if the step has no duration."""
    plan = current_plan(state)
    for leaf in plan.leaves:
        if isinstance(leaf, TimerElapsed):
            return leaf.seconds, leaf.label or f"Step {state.step.order}"
    for leaf in plan.leaves:
        if isinstance(leaf, MixingDone) and leaf.min_seconds > 0:
            return leaf.min_seconds, "Mixing"
    return None


#: Finished and cancelled timers kept in ``EngineState.past_timers`` (for the debug page).
PAST_TIMERS_KEPT = 20


def put_timer(tx: Txn, info: TimerInfo) -> None:
    """Insert or replace a live timer in state (no action)."""
    others = tuple(t for t in tx.state.timers if t.id != info.id)
    tx.set(timers=(*others, info))


def retire_timer(tx: Txn, info: TimerInfo, state: TimerState) -> None:
    """Move a live timer to ``past_timers`` as FINISHED or CANCELLED (no action)."""
    done = info.ended(state, tx.now)
    if info.state is not TimerState.NOT_STARTED and info.kind is not TimerKind.INTERNAL:
        # The review's "timer ran" figure comes from these notes (never from the plan).
        tx.note(
            f"timer_{state.value}",
            "Timer finished" if state is TimerState.FINISHED else "Timer cancelled",
            id=info.id,
            step_id=info.step_id,
            running_s=round(done.accumulated_s, 1),
        )
    tx.set(
        timers=tuple(t for t in tx.state.timers if t.id != info.id),
        past_timers=(*tx.state.past_timers, done)[-PAST_TIMERS_KEPT:],
    )


def start_timer(
    tx: Txn, timer_id: str, label: str, seconds: float, kind: TimerKind, step_id: str | None
) -> None:
    """Start a timer now and ask the runtime to run it (replacing a live one with the same id).

    Durations are whole seconds (at least 1)."""
    old = tx.state.timer(timer_id)
    if old is not None and old.state is not TimerState.NOT_STARTED:
        tx.emit(CancelTimer(timer_id=timer_id))
    duration = max(1, round(seconds))
    info = TimerInfo(
        id=timer_id,
        label=label,
        kind=kind,
        duration_s=duration,
        step_id=step_id,
        state=TimerState.RUNNING,
        running_since=tx.now,
    )
    put_timer(tx, info)
    tx.emit(
        StartTimer(timer_id=timer_id, label=label, seconds=duration, kind=kind, step_id=step_id)
    )


def cancel_timer(tx: Txn, timer_id: str) -> None:
    """Cancel a live timer (the runtime drops its deadline if it had one)."""
    info = tx.state.timer(timer_id)
    if info is None:
        return
    retire_timer(tx, info, TimerState.CANCELLED)
    if info.state is not TimerState.NOT_STARTED:
        tx.emit(CancelTimer(timer_id=timer_id))


def arm_manual_offer(tx: Txn, ingredient: str) -> None:
    """Camera not delivering frames while a container is expected: say so, and offer manual
    confirmation once it has been gone ``manual_after_camera_lost_s`` (an internal timer)."""
    s = tx.state
    lost_for = 0.0 if s.camera_lost_at is None else tx.now - s.camera_lost_at
    wait = s.config.manual_after_camera_lost_s - lost_for
    if wait <= 0:
        tx.say(T.MANUAL_OFFER.format(ingredient=ingredient), P.CORRECTION, "manual_offer")
        return
    tx.say(T.CAMERA_LOST_CONTAINER.format(ingredient=ingredient), P.CORRECTION, "camera_lost")
    start_timer(tx, manual_offer_id(s.step.id), "manual offer", wait, TimerKind.INTERNAL, s.step.id)


def begin_pour(tx: Txn, plan: StepPlan) -> None:
    """Tare and start weight tracking for the current step."""
    assert plan.weight_target is not None
    tx.set(weight_phase=WeightPhase.POURING, poured_g=0.0, cues_given=())
    tx.emit(
        Tare(),
        StartWeightTracking(target_grams=plan.weight_target, tolerance_g=plan.weight_tolerance),
    )


def cleanup_step(tx: Txn) -> None:
    """Stop sensors and step-scoped timers for the current step (recipe timers keep running)."""
    s = tx.state
    if s.weight_phase in (WeightPhase.POURING, WeightPhase.OVERSHOOT):
        tx.emit(StopWeightTracking())
    if s.mix_phase is MixPhase.MIXING:
        tx.emit(StopMixingDetection())
    for t in s.timers:
        if t.step_id == s.step.id and t.kind in (TimerKind.STEP, TimerKind.INTERNAL):
            cancel_timer(tx, t.id)


def _reset_step_fields(tx: Txn, index: int, review_only: bool) -> None:
    tx.set(
        step_index=index,
        satisfied=frozenset(),
        weight_phase=None,
        poured_g=0.0,
        cues_given=(),
        mix_phase=None,
        mix_started_at=None,
        timer_phase=None,
        range_checked=False,
        done_asked=False,
        review_only=review_only,
        last_wrong=None,
        step_scale_ok=tx.state.scale_connected,
    )


def enter_step(tx: Txn, index: int, review_only: bool = False) -> None:
    """Make ``index`` the current step: show it, speak it, and arm its completion sensors."""
    _reset_step_fields(tx, index, review_only)
    s = tx.state
    step = s.step
    plan = current_plan(s)
    tx.emit(
        ShowStep(
            step_id=step.id,
            order=step.order,
            total_steps=len(s.recipe.steps),
            instruction_text=step.instruction_text,
        )
    )
    text = T.render_step(step, plan.ingredient, plan.weight_target, s.config.verbosity)
    if (
        plan.ingredient is not None
        and plan.weight_target is not None
        and plan.has("weight_reached")
    ):
        # Weighed ingredients: one fixed template ("Pour the sugar. Half a cup, about 100
        # grams."); the very first one also asks for the bowl on the scale.
        first = not s.completed_weight_steps
        text = T.render_add(plan.ingredient, plan.weight_target, s.config.verbosity, first)
    if review_only:
        name = plan.ingredient.name if plan.ingredient else "ingredient"
        tx.say(f"{text} {T.BACK_ALREADY_ADDED.format(ingredient=name)}", P.INSTRUCTION, "review")
        return
    if plan.fallback_reason:
        text = f"{text} {T.FALLBACK_VOICE.format(reason=plan.fallback_reason)}"
    if step_duration(s) is not None:
        text = f"{text} {T.BAKE_READY if step.background_timer else T.TIMER_READY}"
    tx.say(text, P.INSTRUCTION, "step")

    for spec in step.starts_timers:
        start_timer(tx, spec.id, spec.label, spec.seconds, TimerKind.RECIPE, None)

    for leaf in plan.leaves:
        if leaf.kind == "weight_reached":
            ing = plan.ingredient
            assert ing is not None
            # Identity first, always: the tag seen by the camera, or the user's explicit
            # confirmation. An untagged ingredient or a missing camera never counts as "seen".
            tx.set(weight_phase=WeightPhase.AWAIT_CONTAINER)
            tx.emit(
                ExpectContainer(
                    ingredient_id=ing.id, ingredient_name=ing.name, tag_id=ing.container_tag_id
                )
            )
            if ing.container_tag_id is None:
                tx.say(T.NO_TAG.format(ingredient=ing.name), P.CORRECTION, "no_tag")
            elif not tx.state.camera_ok:
                arm_manual_offer(tx, ing.name)
        elif isinstance(leaf, MixingDone):
            tx.set(mix_phase=MixPhase.MIXING, mix_started_at=tx.now)
            if tx.state.camera_ok:
                # HEURISTIC detector: it may suggest "looks mixed", never decides.
                tx.emit(
                    StartMixingDetection(
                        min_seconds=leaf.min_seconds,
                        max_seconds=leaf.max_seconds,
                        detector=leaf.detector,
                    )
                )
            else:
                tx.set(mix_phase=MixPhase.SUGGESTED)  # nothing will come from a camera
                tx.note(
                    "vision_inconclusive",
                    "No camera for this mixing step; the cook decides",
                    step_id=step.id,
                    reason="vision_lost",
                    elapsed_s=0.0,
                )
    dur = step_duration(tx.state)
    if dur is not None:
        # The step's own timer waits for "start": the user may still be getting ready. It is
        # known (NOT_STARTED) so "how much time is left" can say so, but has no deadline yet.
        seconds, label = dur
        sid = tx.state.step.id
        put_timer(
            tx,
            TimerInfo(
                id=step_timer_id(sid),
                label=label,
                kind=TimerKind.STEP,
                duration_s=max(1, round(seconds)),
                step_id=sid,
                state=TimerState.NOT_STARTED,
            ),
        )
        tx.set(timer_phase=TimerPhase.READY)


def mark_satisfied(tx: Txn, kind: str) -> None:
    """Record that a leaf of ``kind`` completed, then advance if the step is complete."""
    tx.set(satisfied=tx.state.satisfied | {kind})
    maybe_advance(tx)


def step_complete(state: EngineState) -> bool:
    """Whether the current step's effective condition is satisfied (or it is review-only)."""
    if state.review_only:
        return False
    return is_satisfied(current_plan(state).condition, state.satisfied)


def maybe_advance(tx: Txn) -> None:
    """Advance if the step is complete and the user has not paused/held."""
    s = tx.state
    if s.status is not Status.RUNNING or s.hold is not None:
        return
    if step_complete(s):
        advance(tx)


def advance(tx: Txn, skipped: bool = False) -> None:
    """Leave the current step (complete or skipped) and enter the next, or finish.

    The **only** way forward: it records the step as completed (or skipped) once, by id, so
    progress counts unique steps however often a step was entered."""
    s = tx.state
    sid = s.step.id
    if skipped:
        tx.set(skipped_steps=s.skipped_steps | {sid}, completed_steps=s.completed_steps - {sid})
        tx.note("step_skipped", "User skipped step", step_id=sid, order=s.step.order)
    else:
        tx.set(completed_steps=s.completed_steps | {sid}, skipped_steps=s.skipped_steps - {sid})
        tx.note("step_completed", "Step completed", step_id=sid, order=s.step.order)
    s = tx.state
    # Anything poured is physically in the bowl, even if the step was skipped mid-pour.
    poured = s.weight_phase in (WeightPhase.POURING, WeightPhase.OVERSHOOT, WeightPhase.DONE)
    if "weight_reached" in s.satisfied or poured:
        tx.set(completed_weight_steps=s.completed_weight_steps | {s.step.id})
    cleanup_step(tx)
    if tx.state.is_last_step:
        finish(tx)
    else:
        enter_step(tx, tx.state.step_index + 1)


def finish(tx: Txn) -> None:
    """All steps done: end now, or wait for remaining parallel timers."""
    _reset_step_fields(tx, tx.state.step_index, False)
    tx.set(hold=None)
    remaining = tx.state.user_visible_timers()
    if remaining:
        labels = " and ".join(t.label for t in remaining)
        tx.set(status=Status.FINISHING)
        tx.say(T.FINISHED_WAITING.format(labels=labels), P.INSTRUCTION, "finished")
    else:
        tx.say(tx.pick("finished", title=tx.state.recipe.title), P.INSTRUCTION, "finished")
        end_session(tx, "completed")


def end_session(tx: Txn, reason: str) -> None:
    """Cancel everything and end."""
    if tx.state.status is Status.RUNNING:
        cleanup_step(tx)
    _reset_step_fields(tx, tx.state.step_index, False)
    for t in tx.state.timers:
        cancel_timer(tx, t.id)
    tx.set(status=Status.ENDED, timers=(), hold=None)
    tx.emit(EndSession(reason=reason))
