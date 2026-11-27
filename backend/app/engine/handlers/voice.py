"""Voice commands (and the UserDone button).

Explicit user commands win races against sensors (see docs/engine_rules.md): "wait" holds the
step even if the scale reports target reached in the same instant; the step advances on
"continue".
"""

from __future__ import annotations

from app.domain.actions import SpeechPriority
from app.domain.events import Intent, VoiceCommand
from app.engine import templates as T
from app.engine.flow import (
    advance,
    cleanup_step,
    current_plan,
    end_session,
    enter_step,
    mark_satisfied,
    maybe_advance,
    step_complete,
)
from app.engine.handlers import mixing, timers, weight
from app.engine.state import Status, WeightPhase
from app.engine.txn import Txn

P = SpeechPriority


def start(tx: Txn) -> None:
    """Begin the session at step 1 (idempotent)."""
    if tx.state.status is not Status.IDLE:
        return
    tx.set(status=Status.RUNNING)
    enter_step(tx, 0)


def _debounced(tx: Txn, intent: Intent) -> bool:
    last = tx.state.last_voice
    if (
        last is not None
        and last[0] == intent.value
        and tx.now - last[1] < tx.state.config.voice_debounce_s
    ):
        return True
    tx.set(last_voice=(intent.value, tx.now))
    return False


def on_voice(tx: Txn, ev: VoiceCommand) -> None:
    """Handle a recognized voice command."""
    intent = ev.intent
    status = tx.state.status
    if intent is Intent.REPEAT:
        # Repeat never changes state, so it is not debounced (debouncing records a timestamp).
        if tx.state.last_instruction:
            tx.say(tx.state.last_instruction, P.INSTRUCTION, "repeat", remember=False)
        return
    if _debounced(tx, intent):
        return
    if intent is Intent.START:
        start(tx)
        return
    if status is Status.ENDED:
        return
    if intent is Intent.TIME_LEFT:
        timers.time_left(tx)
    elif intent is Intent.SET_TIMER:
        timers.set_timer(tx, ev.value, ev.slot)
    elif intent is Intent.CANCEL_TIMER:
        timers.cancel_named_timer(tx, ev.slot)
    elif intent is Intent.STOP_SESSION:
        tx.say(T.SESSION_ENDED, P.INSTRUCTION, "ended", remember=False)
        end_session(tx, "user")
    elif status is not Status.RUNNING:
        if intent is Intent.UNKNOWN:
            tx.say(T.UNKNOWN, P.CHATTER, "unknown")
    elif intent is Intent.SKIP:
        tx.note("step_skipped", "User skipped step", step_id=tx.state.step.id)
        tx.say(T.SKIPPING, P.CUE, "skip")
        advance(tx)
    elif intent is Intent.BACK:
        go_back(tx)
    elif intent is Intent.PAUSE:
        tx.set(hold="paused")
        tx.say(T.PAUSED, P.CUE, "paused")
    elif intent is Intent.WAIT:
        tx.set(hold="held")
        tx.say(T.HELD, P.CUE, "held")
    elif intent in (Intent.RESUME, Intent.CONTINUE):
        resume_or_continue(tx)
    elif intent is Intent.DONE:
        done(tx)
    elif intent is Intent.CLOSE_ENOUGH:
        if not weight.accept_weight(tx, "close_enough"):
            done(tx)
    elif intent is Intent.REMOVE_SOME:
        weight.remove_some(tx)
    elif intent is Intent.OVERRIDE_CONTAINER:
        weight.override_container(tx, ev.slot)
    else:
        tx.say(T.UNKNOWN, P.CHATTER, "unknown")


def resume_or_continue(tx: Txn) -> None:
    """Release a pause/hold, accept an overshoot, or move on from a review-only step."""
    s = tx.state
    if s.hold is not None:
        tx.set(hold=None)
        if step_complete(tx.state):
            tx.say(T.RESUMED, P.CUE, "resumed")
            maybe_advance(tx)
        else:
            tx.say(f"{T.RESUMED} {s.last_instruction}".strip(), P.CUE, "resumed")
        return
    if s.review_only:
        advance(tx)
        return
    if s.weight_phase is WeightPhase.OVERSHOOT:
        weight.accept_weight(tx, "close_enough")  # "continue anyway"
        return
    tx.say(
        T.STATUS.format(order=s.step.order, instruction=s.last_instruction).strip(),
        P.CHATTER,
        "status",
    )


def done(tx: Txn) -> None:
    """Explicit user confirmation ("done" or the done button)."""
    s = tx.state
    if s.status is not Status.RUNNING:
        return
    if s.review_only:
        advance(tx)
        return
    plan = current_plan(s)
    if plan.has("voice_confirm") and "voice_confirm" not in s.satisfied:
        mark_satisfied(tx, "voice_confirm")
        return
    if plan.has("weight_reached") and weight.accept_weight(tx, "user_confirmed_weight"):
        return
    if plan.has("mixing_done") and mixing.user_done(tx):
        return
    if plan.has("timer_elapsed") and "timer_elapsed" not in s.satisfied:
        t = s.timer(f"step:{s.step.id}")
        left = T.fmt_duration(t.ends_at - tx.now) if t else "a little time"
        tx.say(T.TIMER_STEP_NOT_DONE.format(left=left), P.CUE, "timer_not_done")
        return
    maybe_advance(tx)


def go_back(tx: Txn) -> None:
    """Return to the previous step and re-announce it.

    If that step's ingredient is already in the bowl, say so: it can't be un-poured.
    """
    s = tx.state
    if s.step_index == 0:
        tx.say(f"{T.FIRST_STEP} {s.last_instruction}".strip(), P.CUE, "back_first")
        return
    cleanup_step(tx)
    prev = s.step_index - 1
    already = s.recipe.steps[prev].id in s.completed_weight_steps
    tx.note("step_back", "User went back", from_step=s.step.id, to_step=s.recipe.steps[prev].id)
    enter_step(tx, prev, review_only=already)
