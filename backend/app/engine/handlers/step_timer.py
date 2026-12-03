"""The current step's own timer, controlled by voice ("start", "wait", "resume") or the buttons.

A step with a duration (``flow.step_duration``: a ``TimerElapsed`` leaf, or a mixing leaf's
``min_seconds``) announces itself and waits in READY: "Beat for 3 minutes. Say start when you
begin." Then:

- READY --start--> RUNNING: "Timer started, 3 minutes."
- RUNNING --wait/pause--> PAUSED: "Okay, waiting until you resume." Only this timer freezes;
  oven and other parallel timers keep running.
- PAUSED --resume/continue/start--> RUNNING: "Resuming, 1 minute 42 seconds left."
- RUNNING --time up--> DONE: a chime and "Time's up.", and the step's leaf is satisfied.

A range ("bake 9 to 11 minutes") runs to the low end, asks the cook to check ("It has been 9
minutes. Check if it is golden brown. I will check again in 2 minutes."), runs on to the high end
and only then says "Time's up."

A **background** timer (``Step.background_timer``, the bake) asks "Put the tray in the oven. Say
start when it is in.", is shown next to the oven timers, and at the end chimes and says "The bake
time is up. Take the tray out. Say done when it is out." It never advances the step by itself:
"done" does.

Remaining time is the duration minus the time spent RUNNING, from event timestamps
(``TimerInfo``), so this module stays pure. The runtime only cancels and reschedules deadlines
(``PauseTimer`` / ``ResumeTimer``); it never counts ticks.
"""

from __future__ import annotations

from app.domain.actions import (
    PauseTimer,
    PlaySound,
    ResumeTimer,
    SpeechPriority,
    StartTimer,
    TimerKind,
)
from app.domain.conditions import TimerElapsed
from app.domain.events import Intent
from app.engine import templates as T
from app.engine.flow import (
    cancel_timer,
    current_plan,
    mark_satisfied,
    put_timer,
    retire_timer,
    start_timer,
    step_duration,
    step_timer_id,
)
from app.engine.handlers import mixing
from app.engine.state import Status, TimerInfo, TimerPhase, TimerState
from app.engine.txn import Txn

P = SpeechPriority

#: Intents this module answers while the step has an unfinished timer.
TIMER_INTENTS = frozenset({Intent.START, Intent.PAUSE, Intent.WAIT, Intent.RESUME, Intent.CONTINUE})


def active(tx: Txn) -> bool:
    """The current step has a timer that isn't finished."""
    s = tx.state
    return s.status is Status.RUNNING and s.timer_phase in (
        TimerPhase.READY,
        TimerPhase.RUNNING,
        TimerPhase.PAUSED,
    )


def _info(tx: Txn) -> TimerInfo | None:
    return tx.state.timer(step_timer_id(tx.state.step.id))


def start(tx: Txn) -> None:
    """ "start": begin the step's timer (or resume it if it is paused)."""
    phase = tx.state.timer_phase
    if phase is TimerPhase.RUNNING:
        tx.say(T.TIMER_ALREADY_RUNNING, P.CUE, "timer_already_running")
        return
    if phase is TimerPhase.PAUSED:
        resume(tx)
        return
    dur = step_duration(tx.state)
    if dur is None:  # pragma: no cover - guarded by active()
        return
    seconds, label = dur
    s = tx.state
    start_timer(tx, step_timer_id(s.step.id), label, seconds, TimerKind.STEP, s.step.id)
    tx.set(timer_phase=TimerPhase.RUNNING, mix_started_at=tx.now)
    tx.note("step_timer_started", "Step timer started", step_id=s.step.id, seconds=seconds)
    tx.say(T.TIMER_STARTED.format(left=T.fmt_duration(seconds)), P.CUE, "timer_started")


def pause(tx: Txn) -> None:
    """ "wait" / "pause": freeze the step's timer."""
    info = _info(tx)
    if tx.state.timer_phase is not TimerPhase.RUNNING or info is None:
        tx.say(T.TIMER_NOTHING_RUNNING, P.CUE, "timer_nothing_running")
        return
    paused = info.paused_at(tx.now)
    put_timer(tx, paused)
    tx.set(timer_phase=TimerPhase.PAUSED)
    tx.emit(PauseTimer(timer_id=info.id))
    left = paused.remaining(tx.now)
    tx.note("step_timer_paused", "Step timer paused", step_id=tx.state.step.id, left_s=left)
    tx.say(T.TIMER_WAITING, P.CUE, "timer_paused")


def resume(tx: Txn) -> None:
    """ "resume" / "continue": carry on from the frozen remaining time."""
    info = _info(tx)
    if tx.state.timer_phase is not TimerPhase.PAUSED or info is None:
        tx.say(T.TIMER_NOTHING_PAUSED, P.CUE, "timer_nothing_paused")
        return
    running = info.resumed_at(tx.now)
    put_timer(tx, running)
    tx.set(timer_phase=TimerPhase.RUNNING)
    left = running.remaining(tx.now)
    tx.emit(
        ResumeTimer(
            timer_id=info.id, label=info.label, seconds=left, kind=info.kind, step_id=info.step_id
        )
    )
    tx.note("step_timer_resumed", "Step timer resumed", step_id=tx.state.step.id, left_s=left)
    tx.say(T.TIMER_RESUMING.format(left=T.fmt_duration(left)), P.CUE, "timer_resumed")


def command(tx: Txn, intent: Intent) -> None:
    """Dispatch a timer intent (the caller checked ``active`` and ``TIMER_INTENTS``)."""
    if intent is Intent.START:
        start(tx)
    elif intent in (Intent.PAUSE, Intent.WAIT):
        pause(tx)
    else:
        resume(tx)


def _range(tx: Txn) -> TimerElapsed | None:
    for leaf in current_plan(tx.state).leaves:
        if isinstance(leaf, TimerElapsed) and leaf.max_seconds is not None:
            return leaf
    return None


def time_up(tx: Txn, info: TimerInfo) -> None:
    """The step's timer ran its full duration (the caller checked ``info.due``).

    A range's low end asks the cook to check and runs on to the high end; otherwise a chime,
    "Time's up.", and the step's duration is satisfied."""
    s = tx.state
    rng = _range(tx)
    if rng is not None and rng.max_seconds is not None and not s.range_checked:
        gap = rng.max_seconds - rng.seconds
        retire_timer(tx, info, TimerState.FINISHED)
        # The same timer runs on for the rest of the range (a fresh deadline, same id).
        follow = TimerInfo(
            id=info.id,
            label=info.label,
            kind=info.kind,
            duration_s=max(1, round(gap)),
            step_id=info.step_id,
            state=TimerState.RUNNING,
            running_since=tx.now,
        )
        put_timer(tx, follow)
        tx.set(range_checked=True)
        tx.emit(
            StartTimer(
                timer_id=follow.id,
                label=follow.label,
                seconds=follow.duration_s,
                kind=follow.kind,
                step_id=follow.step_id,
            )
        )
        tx.emit(PlaySound(sound="chime"))
        cue = s.step.done_cue or "ready"
        tx.say(
            T.RANGE_CHECK.format(
                elapsed=T.fmt_duration(rng.seconds), cue=cue, gap=T.fmt_duration(gap)
            ),
            P.SAFETY,
            "range_check",
        )
        return
    retire_timer(tx, info, TimerState.FINISHED)
    tx.set(timer_phase=TimerPhase.DONE)
    tx.emit(PlaySound(sound="chime"))
    if s.step.background_timer:
        # The bake: the tray must come out. Only the cook's "done" ends the step.
        tx.say(T.BAKE_UP, P.SAFETY, "bake_up")
        return
    tx.say(T.TIMES_UP, P.SAFETY, "times_up")
    if current_plan(s).has("timer_elapsed"):
        mark_satisfied(tx, "timer_elapsed")
    else:
        mixing.complete(tx)


def done_after_check(tx: Txn) -> None:
    """ "done" after a range's low-end check ("it's golden brown"): the step is done."""
    s = tx.state
    cancel_timer(tx, step_timer_id(s.step.id))
    tx.set(timer_phase=TimerPhase.DONE)
    tx.note("range_done_by_user", "Cook ended a range timer after the check", step_id=s.step.id)
    mark_satisfied(tx, "timer_elapsed")


#: "done" with more than this fraction of the step's timer left asks once before moving on.
EARLY_DONE_FRACTION = 0.2


def done_while_timing(tx: Txn) -> bool:
    """ "done" while the step's timer is running or paused. Returns True if handled.

    After a range's check, "done" ends the step. With more than 20 % of the timer left, the
    first "done" asks ("There are still 2 minutes left. Say done again to move on, or keep
    going.") and the next one moves on; with less left, it moves on at once. "how much time is
    left" never counts as either."""
    s = tx.state
    info = _info(tx)
    if s.timer_phase not in (TimerPhase.RUNNING, TimerPhase.PAUSED) or info is None:
        return False
    if s.range_checked:
        done_after_check(tx)
        return True
    left = info.remaining(tx.now)
    if left > EARLY_DONE_FRACTION * info.duration_s and not s.done_asked:
        tx.set(done_asked=True)
        tx.note("done_early_asked", "Done with the timer still running", left_s=round(left, 1))
        tx.say(T.DONE_EARLY_CONFIRM.format(left=T.fmt_about(left)), P.CUE, "done_early")
        return True
    cancel_timer(tx, info.id)
    tx.set(timer_phase=TimerPhase.DONE)
    tx.note("step_timer_ended_by_user", "Cook moved on before the timer", left_s=round(left, 1))
    if current_plan(tx.state).has("timer_elapsed"):
        mark_satisfied(tx, "timer_elapsed")
    elif not mixing.user_done(tx):
        mixing.complete(tx)
    return True


def done_after_time_up(tx: Txn) -> bool:
    """ "done" after a background (bake) timer ran out: the tray is out, the step is done."""
    s = tx.state
    if not s.step.background_timer or s.timer_phase is not TimerPhase.DONE:
        return False
    tx.note("bake_done_by_user", "Tray out after the bake timer", step_id=s.step.id)
    mark_satisfied(tx, "timer_elapsed")
    return True


def not_started_reply(tx: Txn) -> None:
    """ "done" on a timed (non-mixing) step whose timer hasn't been started."""
    dur = step_duration(tx.state)
    left = T.fmt_duration(dur[0]) if dur else "a little time"
    tx.say(T.TIMER_NOT_STARTED.format(left=left), P.CUE, "timer_not_started")
