"""Timer events and timer voice commands.

Timers are independent of step flow. A recipe or user timer firing interrupts with SAFETY speech
even mid-pour, then reminds the user where they were. TimerFired is never silently lost: every
firing yields at least a Speak or a LogNote.

A ``TimerFired`` is **accepted only when the timer is RUNNING and has run (almost) its whole
duration** (``TimerInfo.due``), and only for the step it belongs to. Anything else (early, a
paused or finished timer, another step's timer) is dropped and logged as an anomaly; an early
deadline is re-armed for the time really left, so the timer keeps running.
"""

from __future__ import annotations

from app.domain.actions import ResumeTimer, SpeechPriority, TimerKind
from app.domain.events import TimerFired, TimerStarted
from app.engine import templates as T
from app.engine.flow import (
    cancel_timer,
    end_session,
    manual_offer_id,
    put_timer,
    retire_timer,
    start_timer,
    step_timer_id,
)
from app.engine.handlers import step_timer, weight
from app.engine.state import Status, TimerInfo, TimerPhase, TimerState
from app.engine.txn import Txn

P = SpeechPriority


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
            id=ev.timer_id,
            label=ev.label,
            kind=TimerKind.USER,
            duration_s=max(1, round(ev.seconds)),
            state=TimerState.RUNNING,
            running_since=tx.now,
        )
        put_timer(tx, info)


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
    if ev.step_id is not None and ev.step_id != info.step_id:
        tx.note(
            "timer_fired_wrong_step",
            "TimerFired for another step's timer ignored",
            id=info.id,
            fired_for=ev.step_id,
            timer_step=info.step_id,
        )
        return
    if info.state is not TimerState.RUNNING:
        # A paused (or not started) timer can't run out: a deadline from before is ignored.
        tx.note(
            "timer_fired_not_running",
            "TimerFired for a timer that is not running ignored",
            id=info.id,
            state=info.state.value,
        )
        return
    if not info.due(tx.now):
        left = info.remaining(tx.now)
        tx.note(
            "timer_fired_early",
            "TimerFired before the timer ran its duration; ignored and re-armed",
            id=info.id,
            duration_s=info.duration_s,
            running_s=round(info.running_s(tx.now), 3),
            left_s=round(left, 3),
        )
        tx.emit(
            ResumeTimer(
                timer_id=info.id,
                label=info.label,
                seconds=left,
                kind=info.kind,
                step_id=info.step_id,
            )
        )
        return

    if info.kind is TimerKind.INTERNAL:
        retire_timer(tx, info, TimerState.FINISHED)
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
            step_timer.time_up(tx, info)
        else:
            retire_timer(tx, info, TimerState.FINISHED)
            tx.note("timer_stale", "Step timer fired outside its step", id=info.id)
        return

    retire_timer(tx, info, TimerState.FINISHED)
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
        (T.TIME_LEFT_PAUSED if t.paused else T.TIME_LEFT_ONE).format(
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
