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
from app.engine.handlers import briefing, info, mixing, step_timer, timers, weight
from app.engine.state import Status, WeightPhase
from app.engine.txn import Txn

P = SpeechPriority


def start(tx: Txn) -> None:
    """Begin the session (idempotent): the read-out first unless ``config.readout`` is off."""
    if tx.state.status is not Status.IDLE:
        return
    readout = tx.state.config.readout
    if readout != "off":
        briefing.open_briefing(tx, ask=readout == "ask")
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


#: Commands that can't be undone by voice: confirmed when recognition confidence is low.
DESTRUCTIVE = frozenset({Intent.SKIP, Intent.BACK, Intent.STOP_SESSION})
_CONFIRM_KEY = {Intent.SKIP: "skip", Intent.BACK: "back", Intent.STOP_SESSION: "stop_session"}
#: Information and speech-adjustment intents: they never change session state.
STATELESS = frozenset(
    {
        Intent.REPEAT,
        Intent.SAY_DIFFERENTLY,
        Intent.WHATS_NEXT,
        Intent.HOW_MUCH,
        Intent.OTHER_QUESTION,
        Intent.SPEAK_SLOWER,
        Intent.SPEAK_FASTER,
        Intent.LOUDER,
        Intent.QUIETER,
        Intent.PLAN,
        Intent.READ_AGAIN,
    }
)


def _stateless(tx: Txn, ev: VoiceCommand) -> None:
    intent = ev.intent
    if tx.state.status is Status.ENDED:
        return
    if intent is Intent.REPEAT:
        if tx.state.last_instruction:
            tx.say(tx.state.last_instruction, P.INSTRUCTION, "repeat", remember=False)
    elif intent is Intent.SAY_DIFFERENTLY:
        _say_differently(tx)
    elif intent is Intent.WHATS_NEXT:
        info.whats_next(tx)
    elif intent is Intent.HOW_MUCH:
        info.how_much(tx, ev.slot)
    elif intent is Intent.OTHER_QUESTION:
        info.no_qa(tx)
    elif intent is Intent.PLAN:
        # "What is the plan?" mid-recipe: the read-out without "say start", not remembered, so
        # "repeat" still repeats the current step.
        s = tx.state
        text = T.render_plan(s.recipe, ending=False, rate=s.config.speech_rate)
        tx.say(text, P.INSTRUCTION, "plan", remember=False)
    elif intent is Intent.READ_AGAIN:
        if tx.state.last_instruction:  # outside the read-out "read it again" = repeat
            tx.say(tx.state.last_instruction, P.INSTRUCTION, "repeat", remember=False)
    else:
        info.adjust_speech(tx, intent)


def _say_differently(tx: Txn) -> None:
    """Re-express the current step another way, without changing state.

    Uses the step's authored ``spoken_alternates`` if any, otherwise its written instruction
    text. Deterministic: the same state always gives the same alternate.
    """
    s = tx.state
    if s.status is not Status.RUNNING:
        if s.last_instruction:
            tx.say(s.last_instruction, P.INSTRUCTION, "repeat", remember=False)
        return
    step = s.step
    plan = current_plan(s)
    if step.spoken_alternates:
        text = T.render_template(step.spoken_alternates[0], plan.ingredient, plan.weight_target)
    else:
        text = T.SAY_DIFFERENTLY.format(instruction=step.instruction_text)
    tx.say(text, P.INSTRUCTION, "say_differently", remember=False)


def _confirmation(tx: Txn, ev: VoiceCommand) -> bool:
    """Resolve or request a yes/no confirmation. Returns True if the event was consumed."""
    s = tx.state
    pending = s.pending_confirm
    if ev.intent in (Intent.CONFIRM_YES, Intent.CONFIRM_NO):
        tx.set(pending_confirm=None)
        if pending is None or tx.now > pending[1]:
            tx.say(T.NOTHING_TO_CONFIRM, P.CHATTER, "nothing_to_confirm")
            return True
        if ev.intent is Intent.CONFIRM_NO:
            tx.note("confirm_declined", "User declined", intent=pending[0])
            tx.say(T.CONFIRM_CANCELLED, P.CUE, "confirm_no")
            return True
        tx.note("confirm_accepted", "User confirmed", intent=pending[0])
        confirmed = Intent(pending[0])
        tx.set(last_voice=(confirmed.value, tx.now))
        _dispatch(tx, ev.model_copy(update={"intent": confirmed, "confidence": 1.0}))
        return True
    if pending is not None:
        tx.set(pending_confirm=None)  # any other command cancels the open question
    active = s.status is Status.RUNNING or (
        ev.intent is Intent.STOP_SESSION and s.status is Status.FINISHING
    )
    if ev.intent in DESTRUCTIVE and active and ev.confidence < s.config.confirm_below:
        tx.set(pending_confirm=(ev.intent.value, tx.now + s.config.confirm_window_s))
        tx.note(
            "confirm_requested",
            "Low-confidence destructive command",
            intent=ev.intent.value,
            confidence=round(ev.confidence, 3),
            text=ev.text,
        )
        tx.say(T.CONFIRM[_CONFIRM_KEY[ev.intent]], P.CORRECTION, "confirm", remember=False)
        return True
    return False


def on_voice(tx: Txn, ev: VoiceCommand) -> None:
    """Handle a recognized voice command."""
    if tx.state.status is Status.BRIEFING and briefing.on_voice(tx, ev.intent):
        return
    if ev.intent in STATELESS:
        _stateless(tx, ev)
        return
    if tx.state.status is Status.ENDED:
        return
    if _confirmation(tx, ev):
        return
    if _debounced(tx, ev.intent):
        return
    _dispatch(tx, ev)


def _dispatch(tx: Txn, ev: VoiceCommand) -> None:
    intent = ev.intent
    status = tx.state.status
    if intent in step_timer.TIMER_INTENTS and step_timer.active(tx) and tx.state.hold is None:
        # A step with its own timer: start / wait / resume act on that timer. Elsewhere
        # these words keep their usual meaning ("wait" during a pour holds the step).
        step_timer.command(tx, intent)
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
        tx.say(tx.pick("skip"), P.CUE, "skip")
        advance(tx, skipped=True)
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
    if weight.resume_after_scale_pause(tx):
        return
    if s.hold is not None:
        tx.set(hold=None)
        if step_complete(tx.state):
            tx.say(tx.pick("resumed"), P.CUE, "resumed")
            maybe_advance(tx)
        else:
            tx.say(f"{tx.pick('resumed')} {s.last_instruction}".strip(), P.CUE, "resumed")
        return
    if s.review_only:
        advance(tx)
        return
    if s.weight_phase is WeightPhase.OVERSHOOT:
        weight.accept_weight(tx, "close_enough")  # "continue anyway"
        return
    if weight.refuse_unconfirmed(tx):  # "continue" never confirms an ingredient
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
    if weight.refuse_unconfirmed(tx):
        return
    plan = current_plan(s)
    if plan.has("voice_confirm") and "voice_confirm" not in s.satisfied:
        mark_satisfied(tx, "voice_confirm")
        return
    if plan.has("weight_reached") and weight.accept_weight(tx, "user_confirmed_weight"):
        return
    if step_timer.done_while_timing(tx) or step_timer.done_after_time_up(tx):
        return
    if plan.has("mixing_done") and mixing.user_done(tx):
        return  # a mixing step whose timer never started: the cook judged it by eye
    if plan.has("timer_elapsed") and "timer_elapsed" not in s.satisfied:
        step_timer.not_started_reply(tx)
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
    to = s.recipe.steps[prev].id
    tx.note("step_back", "User went back", from_step=s.step.id, to_step=to)
    # The step gone back to is open again: it counts once more only when it is left forward.
    tx.set(completed_steps=s.completed_steps - {to}, skipped_steps=s.skipped_steps - {to})
    tx.note("step_uncompleted", "Step reopened by going back", step_id=to)
    enter_step(tx, prev, review_only=already)
