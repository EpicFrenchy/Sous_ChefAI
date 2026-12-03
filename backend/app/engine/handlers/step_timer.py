"""The current step's own timer, controlled by voice ("start", "wait", "resume") or the buttons.

A step with a duration (``flow.step_duration``: a ``TimerElapsed`` leaf, or a mixing leaf's
``min_seconds``) announces itself and waits in READY: "Beat for 3 minutes. Say start when you
begin." Then:

- READY --start--> RUNNING: "Timer started, 3 minutes."
- RUNNING --wait/pause--> PAUSED: "Okay, waiting until you resume." Only this timer freezes;
  oven and other parallel timers keep running.
- PAUSED --resume/continue/start--> RUNNING: "Resuming, 1 minute 42 seconds left."
- RUNNING --time up--> DONE: a chime and "Time's up.", and the step's leaf is satisfied.

Remaining time is ``ends_at - now`` while running and frozen in ``paused_remaining`` while
paused; ``now`` is the event timestamp, so this module stays pure. The runtime only cancels and
reschedules deadlines (``PauseTimer`` / ``ResumeTimer``); it never counts ticks.
"""

from __future__ import annotations

from app.domain.actions import PauseTimer, PlaySound, ResumeTimer, SpeechPriority, TimerKind
from app.domain.events import Intent
from app.engine import templates as T
from app.engine.flow import current_plan, mark_satisfied, start_timer, step_duration, step_timer_id
from app.engine.handlers import mixing
from app.engine.state import Status, TimerInfo, TimerPhase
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
    left = info.remaining(tx.now)
    paused = info.model_copy(update={"paused_remaining": left})
    tx.set(
        timers=tuple(paused if t.id == info.id else t for t in tx.state.timers),
        timer_phase=TimerPhase.PAUSED,
    )
    tx.emit(PauseTimer(timer_id=info.id))
    tx.note("step_timer_paused", "Step timer paused", step_id=tx.state.step.id, left_s=left)
    tx.say(T.TIMER_WAITING, P.CUE, "timer_paused")


def resume(tx: Txn) -> None:
    """ "resume" / "continue": carry on from the frozen remaining time."""
    info = _info(tx)
    if tx.state.timer_phase is not TimerPhase.PAUSED or info is None:
        tx.say(T.TIMER_NOTHING_PAUSED, P.CUE, "timer_nothing_paused")
        return
    left = info.remaining(tx.now)
    running = info.model_copy(update={"paused_remaining": None, "ends_at": tx.now + left})
    tx.set(
        timers=tuple(running if t.id == info.id else t for t in tx.state.timers),
        timer_phase=TimerPhase.RUNNING,
    )
    tx.emit(ResumeTimer(timer_id=info.id, label=info.label, seconds=left, kind=info.kind))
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


def time_up(tx: Txn) -> None:
    """The step's timer ran out: chime, "Time's up.", and the step's duration is satisfied."""
    s = tx.state
    tx.set(timer_phase=TimerPhase.DONE)
    tx.emit(PlaySound(sound="chime"))
    tx.say(T.TIMES_UP, P.SAFETY, "times_up")
    if current_plan(s).has("timer_elapsed"):
        mark_satisfied(tx, "timer_elapsed")
    else:
        mixing.complete(tx)


def not_done_reply(tx: Txn) -> None:
    """ "done" on a timed (non-mixing) step whose timer hasn't run out."""
    s = tx.state
    info = _info(tx)
    if s.timer_phase is TimerPhase.READY or info is None:
        dur = step_duration(s)
        left = T.fmt_duration(dur[0]) if dur else "a little time"
        tx.say(T.TIMER_NOT_STARTED.format(left=left), P.CUE, "timer_not_started")
        return
    left = T.fmt_duration(info.remaining(tx.now))
    tx.say(T.TIMER_STEP_NOT_DONE.format(left=left), P.CUE, "timer_not_done")
