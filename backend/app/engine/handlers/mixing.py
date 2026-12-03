"""Mixing-step events.

HEURISTIC (design decision 7): ``MixingDone`` from vision is a tunable texture/motion signal,
not ground truth, so it only **suggests**: "This looks mixed. Say done when you're happy." It
never completes the step, and never starts, pauses or stops a timer. A mixing step completes
on the user's "done" (or the Done button), or when its duration timer runs out (a step with
``min_seconds`` gets a voice-controlled timer, ``handlers/step_timer.py``).
"""

from __future__ import annotations

from app.domain.actions import SpeechPriority, StopMixingDetection
from app.domain.conditions import MixingDone, iter_leaves
from app.domain.events import MixingDoneEvent, MixingInconclusive, MixingStarted
from app.engine import templates as T
from app.engine.flow import cancel_timer, mark_satisfied, step_timer_id
from app.engine.state import MixPhase, Status, TimerPhase
from app.engine.txn import Txn

P = SpeechPriority


def _leaf(tx: Txn) -> MixingDone | None:
    for leaf in iter_leaves(tx.state.step.completion):
        if isinstance(leaf, MixingDone):
            return leaf
    return None


def _elapsed(tx: Txn) -> float:
    start = tx.state.mix_started_at
    return 0.0 if start is None else tx.now - start


def complete(tx: Txn) -> None:
    """The mixing leaf is satisfied (the user said done, or its timer ran out)."""
    s = tx.state
    if s.mix_phase is MixPhase.MIXING:  # SUGGESTED: the detector was already stopped
        tx.emit(StopMixingDetection())
    if s.timer_phase in (TimerPhase.RUNNING, TimerPhase.PAUSED):
        cancel_timer(tx, step_timer_id(s.step.id))
    tx.set(mix_phase=MixPhase.DONE)
    if s.timer_phase is not None:
        tx.set(timer_phase=TimerPhase.DONE)
    mark_satisfied(tx, "mixing_done")


def on_mixing_started(tx: Txn, _: MixingStarted) -> None:
    """Vision saw mixing begin. Logged only: the user starts the timer, not the camera."""


def on_mixing_done(tx: Txn, ev: MixingDoneEvent) -> None:
    """Vision thinks it is mixed: suggest it once. The user decides."""
    s = tx.state
    if s.status is not Status.RUNNING or _leaf(tx) is None or s.mix_phase is not MixPhase.MIXING:
        return
    tx.note(
        "mixing_detected",
        "Vision heuristic suggests mixing is done (not acted on)",
        confidence=ev.confidence,
        elapsed_s=round(_elapsed(tx), 1),
    )
    tx.set(mix_phase=MixPhase.SUGGESTED)
    tx.emit(StopMixingDetection())
    tx.say(tx.pick("mix_suggest"), P.CUE, "mix_suggest", remember=False)


def user_done(tx: Txn) -> bool:
    """User says done on a mixing step: it is done (an explicit command wins). Returns True if
    handled."""
    s = tx.state
    if _leaf(tx) is None or s.mix_phase is MixPhase.DONE or "mixing_done" in s.satisfied:
        return False
    tx.note("mixing_user_confirmed", "User confirmed mixing", elapsed_s=round(_elapsed(tx), 1))
    complete(tx)
    return True


def on_mixing_inconclusive(tx: Txn, ev: MixingInconclusive) -> None:
    """Vision can't judge this mix (dark, no contrast, camera lost): say so once; the timer (if
    any) and "done" still work."""
    s = tx.state
    if s.status is not Status.RUNNING or _leaf(tx) is None or s.mix_phase is not MixPhase.MIXING:
        return
    tx.emit(StopMixingDetection())
    tx.set(mix_phase=MixPhase.SUGGESTED)  # nothing more will come from the detector
    tx.note(
        "vision_inconclusive",
        "Mixing detection cannot judge this mix",
        step_id=s.step.id,
        reason=ev.reason,
        elapsed_s=round(_elapsed(tx), 1),
    )
    if s.timer_phase in (TimerPhase.RUNNING, TimerPhase.PAUSED):
        return  # the timer will say when; nothing to add
    tx.say(T.MIX_TIME_CUE_NOW, P.CUE, "mix_time_cue")
