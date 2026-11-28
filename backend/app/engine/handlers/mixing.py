"""Mixing-step events.

HEURISTIC (design decision 7): ``MixingDone`` from vision is a tunable texture/motion signal,
not ground truth. The engine therefore (a) never stops the user before ``min_seconds``, and
(b) after ``max_seconds`` without a detection asks the user instead, and logs that vision did
not conclude.

The mixing clock starts on step entry and is restarted by ``MixingStarted`` (the moment the user
really began). The windows are internal timers, so the engine never polls time.
"""

from __future__ import annotations

from app.domain.actions import SpeechPriority, StopMixingDetection, TimerKind
from app.domain.conditions import MixingDone, iter_leaves
from app.domain.events import MixingDoneEvent, MixingInconclusive, MixingStarted
from app.engine import templates as T
from app.engine.flow import cancel_timer, mark_satisfied, mix_max_id, mix_min_id, start_timer
from app.engine.state import MixPhase, Status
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


def _complete(tx: Txn, spoken: bool) -> None:
    step_id = tx.state.step.id
    cancel_timer(tx, mix_min_id(step_id))
    cancel_timer(tx, mix_max_id(step_id))
    tx.set(mix_phase=MixPhase.DONE)
    tx.emit(StopMixingDetection())
    if spoken:
        tx.say(tx.pick("mix_stop"), P.INSTRUCTION, "mix_stop", remember=False)
    mark_satisfied(tx, "mixing_done")


def on_mixing_started(tx: Txn, _: MixingStarted) -> None:
    """User began mixing: restart the min/max windows from now (once per step)."""
    s = tx.state
    leaf = _leaf(tx)
    if s.status is not Status.RUNNING or leaf is None or s.mix_phase is not MixPhase.MIXING:
        return
    if s.mix_seen_start:
        return
    tx.set(mix_started_at=tx.now, mix_seen_start=True)
    start_timer(
        tx, mix_max_id(s.step.id), "mixing max", leaf.max_seconds, TimerKind.INTERNAL, s.step.id
    )


def on_mixing_done(tx: Txn, ev: MixingDoneEvent) -> None:
    """Vision thinks it is mixed. Stop now if past min_seconds, else wait for the min window."""
    s = tx.state
    leaf = _leaf(tx)
    if s.status is not Status.RUNNING or leaf is None or s.mix_phase is not MixPhase.MIXING:
        return
    remaining = leaf.min_seconds - _elapsed(tx)
    tx.note("mixing_detected", "Vision heuristic reported mixing done", confidence=ev.confidence)
    if remaining > 0:
        tx.set(mix_phase=MixPhase.DETECTED_EARLY)
        start_timer(
            tx, mix_min_id(s.step.id), "mixing min", remaining, TimerKind.INTERNAL, s.step.id
        )
        return
    _complete(tx, True)


def on_min_window(tx: Txn) -> None:
    """Min window elapsed after an early detection: now say stop."""
    if tx.state.mix_phase is MixPhase.DETECTED_EARLY:
        _complete(tx, True)


def on_max_window(tx: Txn) -> None:
    """Max window elapsed with no detection: fall back to asking the user."""
    if tx.state.mix_phase is not MixPhase.MIXING:
        return
    tx.set(mix_phase=MixPhase.FALLBACK)
    tx.emit(StopMixingDetection())
    tx.note(
        "vision_inconclusive",
        "Mixing detection did not conclude before max_seconds; asked the user",
        step_id=tx.state.step.id,
        elapsed_s=_elapsed(tx),
    )
    tx.say(
        T.MIX_FALLBACK.format(seconds=T.fmt_duration(_elapsed(tx))), P.INSTRUCTION, "mix_fallback"
    )


def user_done(tx: Txn) -> bool:
    """User says done on a mixing step. Enforces min_seconds. Returns True if handled."""
    s = tx.state
    leaf = _leaf(tx)
    if leaf is None or s.mix_phase in (None, MixPhase.DONE):
        return False
    remaining = leaf.min_seconds - _elapsed(tx)
    # Enforced in FALLBACK too: after an early MixingInconclusive the time cue still applies
    # (after the max-time fallback, remaining is already <= 0).
    if remaining > 0:
        tx.say(T.MIX_KEEP_GOING.format(seconds=T.fmt_duration(remaining)), P.CUE, "mix_keep_going")
        return True
    tx.note("mixing_user_confirmed", "User confirmed mixing", elapsed_s=_elapsed(tx))
    _complete(tx, False)
    return True


def on_mixing_inconclusive(tx: Txn, ev: MixingInconclusive) -> None:
    """Vision can't judge this mix (dark, no contrast, camera lost): switch to a time cue."""
    s = tx.state
    leaf = _leaf(tx)
    if s.status is not Status.RUNNING or leaf is None or s.mix_phase is not MixPhase.MIXING:
        return
    step_id = s.step.id
    cancel_timer(tx, mix_max_id(step_id))
    tx.set(mix_phase=MixPhase.FALLBACK)
    tx.emit(StopMixingDetection())
    tx.note(
        "vision_inconclusive",
        "Mixing detection cannot judge this mix; gave a time cue",
        step_id=step_id,
        reason=ev.reason,
        elapsed_s=_elapsed(tx),
    )
    remaining = leaf.min_seconds - _elapsed(tx)
    if remaining > 0:
        tx.say(
            T.MIX_TIME_CUE.format(seconds=T.fmt_duration(remaining)), P.INSTRUCTION, "mix_time_cue"
        )
    else:
        tx.say(T.MIX_TIME_CUE_NOW, P.INSTRUCTION, "mix_time_cue")
