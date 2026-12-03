"""Timer events and timer voice commands.

Timers are independent of step flow. A recipe or user timer firing interrupts with SAFETY speech
even mid-pour, then reminds the user where they were. TimerFired is never silently lost: every
firing yields at least a Speak or a LogNote.
"""

from __future__ import annotations

from app.domain.actions import SpeechPriority, TimerKind
from app.domain.events import TimerFired, TimerStarted
from app.engine import templates as T
from app.engine.flow import (
    cancel_timer,
    end_session,
    manual_offer_id,
    start_timer,
    step_timer_id,
)
from app.engine.handlers import step_timer, weight
from app.engine.state import Status, TimerInfo, TimerPhase
from app.engine.txn import Txn

P = SpeechPriority


def _remove(tx: Txn, timer_id: str) -> None:
    tx.set(timers=tuple(t for t in tx.state.timers if t.id != timer_id))


def on_timer_started(tx: Txn, ev: TimerStarted) -> None:
    """Runtime confirms a timer. Adopt timers the engine did not start (e.g. from the UI)."""
    if ev.timer_id.startswith(("step:", "manual:")):
        # Engine-owned ids: only the engine starts these (a stray adoption would fake a step
        # timer the cook never started).
        if tx.state.timer(ev.timer_id) is None:
            tx.note(
                "timer_reserved_id", "Ignored an outside timer with an engine id", id=ev.timer_id
            )
        return
    if tx.state.timer(ev.timer_id) is None and tx.state.status is not Status.ENDED:
        info = TimerInfo(
            id=ev.timer_id, label=ev.label, kind=TimerKind.USER, ends_at=tx.now + ev.seconds
        )
        tx.set(timers=(*tx.state.timers, info))


def on_timer_fired(tx: Txn, ev: TimerFired) -> None:
    """Dispatch a fired timer by kind."""
    s = tx.state
    info = s.timer(ev.timer_id)
    if info is None:
        if ev.label:
            # Unknown to the engine but labelled: still alert. Never drop a timer.
            tx.say(T.TIMER_FIRED.format(label=ev.label), P.SAFETY, "timer_fired")
        tx.note(
            "timer_unknown", "TimerFired for a timer the engine is not tracking", id=ev.timer_id
        )
        return
    if info.paused_remaining is not None:
        # A paused timer can't run out: a late deadline from before the pause is ignored.
        tx.note("timer_paused_fired", "Deadline of a paused timer ignored", id=info.id)
        return
    _remove(tx, info.id)

    if info.kind is TimerKind.INTERNAL:
        if s.status is Status.RUNNING and info.step_id == s.step.id:
            if info.id == manual_offer_id(s.step.id):
                weight.on_manual_offer(tx)
        else:
            tx.note("timer_stale", "Internal timer fired after its step ended", id=info.id)
        return

    if info.kind is TimerKind.STEP:
        if (
            s.status is Status.RUNNING
            and info.id == step_timer_id(s.step.id)
            and s.timer_phase is TimerPhase.RUNNING
        ):
            step_timer.time_up(tx)
        else:
            tx.say(T.TIMER_FIRED.format(label=info.label), P.SAFETY, "timer_fired")
        return

    tx.say(T.TIMER_FIRED.format(label=info.label), P.SAFETY, "timer_fired")

    # Recipe / user timer: interrupt, then bring the user back to where they were.
    if tx.state.status is Status.FINISHING and not tx.state.user_visible_timers():
        end_session(tx, "completed")
        return
    if tx.state.status is Status.RUNNING and tx.state.last_instruction:
        instruction = tx.state.last_instruction
        if tx.state.timer_phase not in (None, TimerPhase.READY):
            # The step's timer is already going: don't ask for "start" again.
            instruction = instruction.removesuffix(f" {T.TIMER_READY}")
        tx.say(
            T.TIMER_REMINDER.format(order=tx.state.step.order, instruction=instruction),
            P.INSTRUCTION,
            "reminder",
            remember=False,
        )


def time_left(tx: Txn) -> None:
    """Answer "how much time is left?" from running timers."""
    timers = tx.state.user_visible_timers()
    if not timers:
        tx.say(T.NO_TIMERS, P.CUE, "time_left")
        return
    parts = [
        (T.TIME_LEFT_PAUSED if t.paused_remaining is not None else T.TIME_LEFT_ONE).format(
            label=t.label, left=T.fmt_duration(t.remaining(tx.now))
        )
        for t in timers
    ]
    tx.say(" ".join(parts), P.CUE, "time_left")


def set_timer(tx: Txn, seconds: float | None, label: str | None) -> None:
    """User asks for a timer."""
    if seconds is None or seconds <= 0:
        tx.say(T.UNKNOWN, P.CHATTER, "unknown")
        return
    n = tx.state.timer_seq + 1
    tx.set(timer_seq=n)
    start_timer(tx, f"user:{n}", label or "Your", seconds, TimerKind.USER, None)
    tx.say(T.TIMER_SET.format(left=T.fmt_duration(seconds)), P.CUE, "timer_set")


def cancel_named_timer(tx: Txn, label: str | None) -> None:
    """Cancel a user/recipe timer by label, or the soonest one if no label given."""
    candidates = [t for t in tx.state.user_visible_timers() if t.kind is not TimerKind.STEP]
    if label:
        candidates = [t for t in candidates if label.lower() in t.label.lower()]
    if not candidates:
        tx.say(T.NO_TIMER_TO_CANCEL, P.CUE, "timer_cancel")
        return
    t = candidates[0]
    cancel_timer(tx, t.id)
    tx.say(T.TIMER_CANCELLED.format(label=t.label), P.CUE, "timer_cancel")
