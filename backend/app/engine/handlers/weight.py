"""Weight, scale and container events.

Weight is the *reliable* signal (design decision 2): the engine trusts TargetReached/Overshoot
from the tracker. Smoothing and spike rejection live at the edge (app.sensors.weight_tracker).
"""

from __future__ import annotations

from app.domain.actions import SpeechPriority, StopWeightTracking
from app.domain.events import (
    BowlLifted,
    BowlReplaced,
    CameraLost,
    CameraRestored,
    ContainerPresented,
    Overshoot,
    PourProgress,
    ScaleDisconnected,
    ScaleReconnected,
    TargetReached,
    WrongContainer,
)
from app.engine import templates as T
from app.engine.flow import begin_pour, current_plan, mark_satisfied
from app.engine.state import Status, WeightPhase
from app.engine.txn import Txn

P = SpeechPriority
ACTIVE = (WeightPhase.POURING, WeightPhase.OVERSHOOT)


def _running(tx: Txn) -> bool:
    return tx.state.status is Status.RUNNING


def _same_target(tx: Txn, target: float) -> bool:
    """Reject stale tracker events that belong to a previous pour."""
    plan = current_plan(tx.state)
    return plan.weight_target is not None and abs(plan.weight_target - target) < 0.01


def on_container(tx: Txn, ev: ContainerPresented | WrongContainer) -> None:
    """A tagged container was shown. Accept it or correct the user (with cooldown)."""
    s = tx.state
    if not _running(tx) or s.weight_phase is not WeightPhase.AWAIT_CONTAINER:
        return
    plan = current_plan(s)
    ing = plan.ingredient
    assert ing is not None
    if isinstance(ev, ContainerPresented) and ev.tag_id == ing.container_tag_id:
        tx.set(last_wrong=None)
        tx.say(tx.pick("pour", ingredient=ing.name), P.INSTRUCTION, "pour")
        begin_pour(tx, plan)
        return
    tx.set(last_wrong=(ev.tag_id, ev.label))
    last = s.wrong_container_said_at.get(ev.tag_id)
    if last is not None and tx.now - last < s.config.wrong_container_cooldown_s:
        return  # anti-nagging cooldown
    tx.set(wrong_container_said_at={**s.wrong_container_said_at, ev.tag_id: tx.now})
    tx.say(T.WRONG_CONTAINER.format(detected=ev.label, expected=ing.name), P.CORRECTION, "wrong")


def override_container(tx: Txn, claimed: str | None) -> None:
    """User says "no, this is {X}": accept if X is the expected ingredient; always log."""
    s = tx.state
    if not _running(tx) or s.weight_phase is not WeightPhase.AWAIT_CONTAINER:
        return
    plan = current_plan(s)
    ing = plan.ingredient
    assert ing is not None
    claimed_text = (claimed or "").strip().lower()
    detected = s.last_wrong
    matches = bool(claimed_text) and (
        claimed_text in ing.name.lower() or ing.name.lower() in claimed_text
    )
    tx.note(
        "container_override",
        "User overrode container identification",
        claimed=claimed_text,
        expected=ing.name,
        detected_tag=detected[0] if detected else None,
        detected_label=detected[1] if detected else None,
        accepted=matches,
    )
    if matches:
        tx.set(last_wrong=None)
        tx.say(T.OVERRIDE_ACCEPTED.format(expected=ing.name), P.INSTRUCTION, "pour")
        begin_pour(tx, plan)
    else:
        tx.say(
            T.OVERRIDE_MISMATCH.format(claimed=claimed_text or "something else", expected=ing.name),
            P.CORRECTION,
            "override_mismatch",
        )


def on_progress(tx: Txn, ev: PourProgress) -> None:
    """Give short cues as thresholds are crossed (one cue per event, highest crossed)."""
    s = tx.state
    if not _running(tx) or s.weight_phase is not WeightPhase.POURING:
        return
    if not _same_target(tx, ev.target_grams):
        return
    tx.set(poured_g=ev.grams)
    frac = ev.grams / ev.target_grams
    crossed = [t for t in s.config.cue_thresholds if frac >= t and t not in s.cues_given]
    if not crossed or s.hold is not None:
        return
    tx.set(cues_given=tuple(sorted({*s.cues_given, *crossed})))
    idx = min(s.config.cue_thresholds.index(max(crossed)), len(T.CUES) - 1)
    if s.config.verbosity == "terse" and idx == 0 and len(s.config.cue_thresholds) > 1:
        return  # terse: only the final cue
    tx.say(tx.pick(f"cue{idx}"), P.CUE, "cue")


def on_target(tx: Txn, ev: TargetReached) -> None:
    """Target reached within tolerance: say stop and complete the weight leaf."""
    s = tx.state
    if not _running(tx) or s.weight_phase not in ACTIVE or not _same_target(tx, ev.target_grams):
        return
    was_over = s.weight_phase is WeightPhase.OVERSHOOT
    tx.set(weight_phase=WeightPhase.DONE, poured_g=ev.grams)
    tx.emit(StopWeightTracking())
    if s.hold is not None:
        tx.say(T.STOP_WHILE_HELD, P.INSTRUCTION, "stop", remember=False)
    elif was_over:
        tx.say(T.BACK_IN_RANGE, P.CUE, "stop")
    else:
        tx.say(tx.pick("stop", grams=T.fmt_grams(ev.grams)), P.INSTRUCTION, "stop", remember=False)
    mark_satisfied(tx, "weight_reached")


def on_overshoot(tx: Txn, ev: Overshoot) -> None:
    """Too much: calm, specific message with options. Spoken once per step."""
    s = tx.state
    if not _running(tx) or s.weight_phase is not WeightPhase.POURING:
        return
    if not _same_target(tx, ev.target_grams):
        return
    tx.set(weight_phase=WeightPhase.OVERSHOOT, poured_g=ev.grams)
    tx.say(
        T.OVERSHOOT.format(
            over=T.fmt_grams(ev.grams - ev.target_grams),
            grams=T.fmt_grams(ev.grams),
            target=T.fmt_grams(ev.target_grams),
        ),
        P.CORRECTION,
        "overshoot",
    )


def accept_weight(tx: Txn, how: str) -> bool:
    """ "Close enough" / "done" on a weight step: accept whatever is in the bowl. Never blocks."""
    s = tx.state
    if s.weight_phase is None or s.weight_phase is WeightPhase.DONE:
        return False
    if s.weight_phase in ACTIVE:
        tx.emit(StopWeightTracking())
    plan = current_plan(s)
    tx.note(
        how,
        "User accepted the amount without the scale reaching target",
        poured_g=s.poured_g,
        target_g=plan.weight_target,
        phase=s.weight_phase.value,
    )
    tx.set(weight_phase=WeightPhase.DONE)
    if s.scale_paused:
        tx.set(scale_paused=False, hold=None)
    text = T.CLOSE_ENOUGH if how == "close_enough" else T.WEIGHT_CONFIRMED_BY_USER
    tx.say(text, P.CUE, how)
    mark_satisfied(tx, "weight_reached")
    return True


def remove_some(tx: Txn) -> None:
    """User will take some out after an overshoot; keep tracking."""
    if tx.state.weight_phase is WeightPhase.OVERSHOOT:
        tx.say(T.REMOVE_SOME, P.CUE, "remove_some")


def on_bowl_lifted(tx: Txn, _: BowlLifted) -> None:
    """Bowl removed mid-step."""
    tx.set(bowl_on_scale=False)
    if _running(tx) and tx.state.weight_phase in ACTIVE:
        tx.say(T.BOWL_LIFTED, P.CORRECTION, "bowl_lifted")


def on_bowl_replaced(tx: Txn, ev: BowlReplaced) -> None:
    """Bowl back on the scale; tracker keeps the tare, so just report and continue."""
    was_off = not tx.state.bowl_on_scale
    tx.set(bowl_on_scale=True)
    if _running(tx) and was_off and tx.state.weight_phase is WeightPhase.POURING:
        tx.set(poured_g=ev.grams)
        tx.say(T.BOWL_REPLACED.format(grams=T.fmt_grams(ev.grams)), P.CUE, "bowl_replaced")


def on_scale_disconnected(tx: Txn, _: ScaleDisconnected) -> None:
    """Scale lost. Current weight step falls back to the user's confirmation."""
    s = tx.state
    if not s.scale_connected:
        return
    tx.set(scale_connected=False)
    tx.note("scale_disconnected", "Scale stopped reporting", step_id=s.step.id)
    if not _running(tx):
        return
    ing = current_plan(s).ingredient
    name = ing.name if ing else "ingredient"
    if s.weight_phase in ACTIVE:
        # Race rule: scale lost mid-pour -> pause the step and ask to continue by voice.
        tx.set(hold="paused", scale_paused=True)
        tx.say(T.SCALE_LOST_PAUSED.format(ingredient=name), P.CORRECTION, "scale_lost")
    elif s.weight_phase is WeightPhase.AWAIT_CONTAINER:
        tx.say(T.SCALE_LOST.format(ingredient=name), P.CORRECTION, "scale_lost")
    else:
        tx.say(T.SCALE_LOST_NOTE, P.CUE, "scale_lost")


def on_scale_reconnected(tx: Txn, _: ScaleReconnected) -> None:
    """Scale back. The current step keeps its (fallback) plan; later steps weigh again."""
    if tx.state.scale_connected:
        return
    tx.set(scale_connected=True)
    tx.note("scale_reconnected", "Scale reporting again")
    if _running(tx):
        text = T.SCALE_BACK_PAUSED if tx.state.scale_paused else T.SCALE_BACK
        tx.say(text, P.CUE, "scale_back")


def continue_without_camera(tx: Txn, how: str) -> bool:
    """Camera lost while waiting for a container: the user vouches for it; still weigh the pour."""
    s = tx.state
    if not _running(tx) or s.camera_ok or s.weight_phase is not WeightPhase.AWAIT_CONTAINER:
        return False
    plan = current_plan(s)
    ing = plan.ingredient
    assert ing is not None
    tx.note(
        "container_unverified",
        "Camera unavailable; user confirmed the container",
        how=how,
        expected=ing.name,
    )
    tx.say(T.POUR_NO_CONTAINER.format(ingredient=ing.name), P.INSTRUCTION, "pour")
    begin_pour(tx, plan)
    return True


def resume_after_scale_pause(tx: Txn) -> bool:
    """ "Continue" after the scale dropped mid-pour. Returns True if handled."""
    s = tx.state
    if not s.scale_paused:
        return False
    tx.set(scale_paused=False, hold=None)
    if s.scale_connected:
        tx.say(f"{tx.pick('resumed')} {s.last_instruction}".strip(), P.CUE, "resumed")
        return True
    return accept_weight(tx, "user_confirmed_weight")


def on_camera_lost(tx: Txn, _: CameraLost) -> None:
    """Race rule: camera lost mid-step. Say so once; containers fall back to voice."""
    s = tx.state
    if not s.camera_ok:
        return
    tx.set(camera_ok=False)
    tx.note("camera_lost", "Camera stopped delivering frames", step_id=s.step.id)
    if not _running(tx):
        return
    if s.weight_phase is WeightPhase.AWAIT_CONTAINER:
        ing = current_plan(s).ingredient
        tx.say(
            T.CAMERA_LOST_CONTAINER.format(ingredient=ing.name if ing else "ingredient"),
            P.CORRECTION,
            "camera_lost",
        )


def on_camera_restored(tx: Txn, _: CameraRestored) -> None:
    """Camera back: recognition resumes silently."""
    if tx.state.camera_ok:
        return
    tx.set(camera_ok=True)
    tx.note("camera_restored", "Camera frames arriving again")
