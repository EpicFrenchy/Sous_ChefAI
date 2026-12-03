"""Behavior tests for the pure dialogue state machine (one section per specified behavior)."""

from app.domain.actions import (
    CancelTimer,
    EndSession,
    ExpectContainer,
    LogNote,
    PlaySound,
    ShowStep,
    Speak,
    SpeechPriority,
    StartMixingDetection,
    StartTimer,
    StartWeightTracking,
    StopMixingDetection,
    StopWeightTracking,
    Tare,
    TimerKind,
)
from app.domain.events import (
    BowlLifted,
    BowlReplaced,
    CameraLost,
    CameraRestored,
    IngredientConfirmed,
    Intent,
    MixingDoneEvent,
    MixingInconclusive,
    MixingStarted,
    Overshoot,
    PourProgress,
    ScaleDisconnected,
    ScaleReconnected,
    SessionEnded,
    SessionStarted,
    TargetReached,
    TimerFired,
    UserDone,
    WeightStable,
    WrongIngredientShown,
)
from app.engine.config import EngineConfig
from app.engine.machine import _HANDLERS, initial_state, step
from app.engine.state import Status, TimerPhase, TimerState, WeightPhase
from tests.engine_helpers import Driver, has_priority, keys, make_recipe, of_type, phase, said

P = SpeechPriority


def pour_flour(d: Driver) -> None:
    d.send(IngredientConfirmed(marker_id=1, ingredient="flour", evidence="camera"))
    d.send(TargetReached(grams=120, target_grams=120))


def confirm_sugar(d: Driver) -> None:
    """Sugar has no tag: the user confirms it explicitly."""
    d.at(d.t + 0.5).voice(Intent.OVERRIDE_CONTAINER, slot="sugar")


def to_step(d: Driver, step_id: str) -> None:
    """Skip until the given step is current."""
    while d.state.step.id != step_id:
        d.at(d.t + 2).voice(Intent.SKIP)


# --- every event type is handled ----------------------------------------------------------


def test_every_event_type_has_a_handler() -> None:
    import typing

    from app.domain.events import Event

    union = typing.get_args(typing.get_args(Event)[0])
    assert set(union) == set(_HANDLERS)


# --- start and linear progression ---------------------------------------------------------


def test_start_announces_first_step_and_arms_container() -> None:
    d = Driver()
    acts = d.start()
    assert of_type(acts, ShowStep)[0].order == 1
    assert said(acts)[0] == "Put the bowl on the scale. Pour the flour. One cup, about 120 grams."
    assert of_type(acts, ExpectContainer)[0].tag_id == 1
    assert [t.timer_id for t in of_type(acts, StartTimer)] == ["oven"]
    assert d.state.weight_phase is WeightPhase.AWAIT_CONTAINER


def test_start_is_idempotent() -> None:
    d = Driver()
    d.start()
    assert d.start() == []
    assert d.voice(Intent.START) == []


def test_wrong_recipe_id_ignored() -> None:
    d = Driver()
    acts = d.send(SessionStarted(recipe_id="other"))
    assert of_type(acts, LogNote)[0].code == "recipe_mismatch"
    assert d.state.status is Status.IDLE


def test_events_before_start_do_nothing() -> None:
    d = Driver()
    assert d.send(TargetReached(grams=120, target_grams=120)) == []
    assert d.state.step_index == 0


def test_correct_container_then_pour_to_target_advances() -> None:
    d = Driver()
    d.start()
    acts = d.send(IngredientConfirmed(marker_id=1, ingredient="flour", evidence="camera"))
    assert said(acts) == ["Got the flour. Start pouring."]
    assert of_type(acts, Tare) and of_type(acts, StartWeightTracking)[0].target_grams == 120
    acts = d.send(TargetReached(grams=119, target_grams=120))
    assert said(acts)[0] == "Stop. That's 119 grams."
    assert of_type(acts, StopWeightTracking)
    assert d.state.step.id == "sugar"
    assert "flour" in d.state.completed_weight_steps


def test_untagged_ingredient_waits_for_an_explicit_confirmation() -> None:
    """No tag is not "seen": the step waits, says why, and accepts "this is sugar"."""
    d = Driver()
    d.start()
    pour_flour(d)
    assert d.state.weight_phase is WeightPhase.AWAIT_CONTAINER
    exp = of_type(d.last, ExpectContainer)[0]
    assert exp.tag_id is None and exp.ingredient_name == "sugar"
    assert not of_type(d.last, StartWeightTracking)
    assert any(x.startswith("The sugar has no tag yet.") for x in said(d.last))
    acts = d.at(d.t + 1).voice(Intent.OVERRIDE_CONTAINER, slot="sugar")
    assert of_type(acts, StartWeightTracking)[0].target_grams == 100


def test_no_advance_without_completion() -> None:
    d = Driver()
    d.start()
    d.send(IngredientConfirmed(marker_id=1, ingredient="flour", evidence="camera"))
    d.send(PourProgress(grams=60, target_grams=120))
    d.send(WeightStable(grams=60))
    assert d.state.step.id == "flour"


def test_stale_target_from_previous_pour_ignored() -> None:
    d = Driver()
    d.start()
    pour_flour(d)
    # Duplicate flour TargetReached arrives after we moved to sugar (target 100).
    assert d.send(TargetReached(grams=120, target_grams=120)) == []
    assert d.state.step.id == "sugar"


# --- repeat -------------------------------------------------------------------------------


def test_repeat_reemits_last_instruction_verbatim_and_is_idempotent() -> None:
    d = Driver()
    d.start()
    d.send(IngredientConfirmed(marker_id=1, ingredient="flour", evidence="camera"))
    before = d.state
    a1 = d.at(1).voice(Intent.REPEAT)
    a2 = d.at(1.1).voice(Intent.REPEAT)
    assert said(a1) == said(a2) == ["Got the flour. Start pouring."]
    assert d.state is before


def test_repeat_before_start_is_silent() -> None:
    d = Driver()
    assert d.voice(Intent.REPEAT) == []


# --- skip and back ------------------------------------------------------------------------


def test_skip_advances_and_logs() -> None:
    d = Driver()
    d.start()
    acts = d.voice(Intent.SKIP)
    assert d.state.step.id == "sugar"
    assert of_type(acts, LogNote)[0].code == "step_skipped"
    assert "oven" in [t.id for t in d.state.timers]  # recipe timer survives the skip


def test_back_to_unweighed_step_reannounces() -> None:
    d = Driver()
    d.start()
    d.voice(Intent.SKIP)  # flour skipped before any pour
    acts = d.at(2).voice(Intent.BACK)
    assert d.state.step.id == "flour"
    assert said(acts)[0] == "Put the bowl on the scale. Pour the flour. One cup, about 120 grams."
    assert d.state.weight_phase is WeightPhase.AWAIT_CONTAINER


def test_back_to_completed_weight_step_says_cannot_undo() -> None:
    d = Driver()
    d.start()
    pour_flour(d)
    acts = d.at(1).voice(Intent.BACK)
    assert d.state.step.id == "flour" and d.state.review_only
    assert "can't take it back out" in said(acts)[0]
    assert not of_type(acts, StartWeightTracking)
    assert not of_type(acts, ExpectContainer)
    # Repeating the oven timer is not re-started on review.
    assert not of_type(acts, StartTimer)
    d.at(2).voice(Intent.CONTINUE)
    assert d.state.step.id == "sugar"


def test_back_mid_pour_stops_tracking() -> None:
    d = Driver()
    d.start()
    pour_flour(d)
    confirm_sugar(d)
    d.send(PourProgress(grams=40, target_grams=100))
    acts = d.at(d.t + 1).voice(Intent.BACK)
    assert of_type(acts, StopWeightTracking)


def test_back_on_first_step() -> None:
    d = Driver()
    d.start()
    acts = d.voice(Intent.BACK)
    assert "first step" in said(acts)[0]
    assert d.state.step_index == 0


# --- pause / resume / wait / continue -----------------------------------------------------


def test_pause_freezes_advancement_but_timers_keep_running() -> None:
    d = Driver()
    d.start()
    d.send(IngredientConfirmed(marker_id=1, ingredient="flour", evidence="camera"))
    d.at(1).voice(Intent.PAUSE)
    acts = d.send(TargetReached(grams=120, target_grams=120))
    assert d.state.step.id == "flour"
    assert "wait until you say continue" in said(acts)[0]
    fired = d.at(600).send(TimerFired(timer_id="oven"))
    assert has_priority(fired, P.SAFETY)
    d.at(601).voice(Intent.RESUME)
    assert d.state.step.id == "sugar"


def test_wait_beats_simultaneous_target_reached() -> None:
    d = Driver()
    d.start()
    d.send(IngredientConfirmed(marker_id=1, ingredient="flour", evidence="camera"))
    d.at(5).voice(Intent.WAIT)
    d.send(TargetReached(grams=120, target_grams=120))  # same instant
    assert d.state.step.id == "flour" and d.state.hold == "held"
    d.at(6).voice(Intent.CONTINUE)
    assert d.state.step.id == "sugar" and d.state.hold is None


def test_resume_without_completion_reminds() -> None:
    d = Driver()
    d.start()
    d.voice(Intent.PAUSE)
    acts = d.at(2).voice(Intent.RESUME)
    assert d.state.step.id == "flour"
    assert "Pour the flour" in said(acts)[0]


def test_no_cues_while_paused() -> None:
    d = Driver()
    d.start()
    d.send(IngredientConfirmed(marker_id=1, ingredient="flour", evidence="camera"))
    d.voice(Intent.PAUSE)
    assert said(d.send(PourProgress(grams=110, target_grams=120))) == []


# --- time left ----------------------------------------------------------------------------


def test_time_left_lists_timers() -> None:
    d = Driver()
    d.start()
    acts = d.at(90).voice(Intent.TIME_LEFT)
    assert said(acts) == ["About 9 minutes left on oven preheat."]


def test_time_left_no_timers() -> None:
    d = Driver(config=EngineConfig())
    d.start()
    d.at(600).send(TimerFired(timer_id="oven"))
    assert said(d.at(601).voice(Intent.TIME_LEFT)) == ["There is no timer right now."]


def test_user_timer_set_and_cancel() -> None:
    d = Driver()
    d.start()
    acts = d.voice(Intent.SET_TIMER, value=300, slot="Sauce")
    assert said(acts) == ["Timer set for 5 minutes."]
    st = of_type(acts, StartTimer)[0]
    assert st.kind is TimerKind.USER and st.seconds == 300
    acts = d.at(2).voice(Intent.CANCEL_TIMER, slot="sauce")
    assert of_type(acts, CancelTimer)[0].timer_id == st.timer_id
    assert d.state.timer(st.timer_id) is None


# --- wrong container ----------------------------------------------------------------------


def test_wrong_container_correction_with_cooldown() -> None:
    """At most one correction per 10 s, whichever wrong container is shown (no nagging)."""
    d = Driver()
    d.start()
    a1 = d.at(1).send(WrongIngredientShown(marker_id=2, ingredient="sugar", expected="flour"))
    assert said(a1) == ["That looks like sugar, I need flour."]
    assert has_priority(a1, P.CORRECTION)
    assert d.at(5).send(WrongIngredientShown(marker_id=2, ingredient="sugar")) == []
    assert d.at(5.5).send(WrongIngredientShown(marker_id=4, ingredient="salt")) == []
    a4 = d.at(11.5).send(WrongIngredientShown(marker_id=2, ingredient="sugar"))
    assert said(a4) == ["That looks like sugar, I need flour."]
    d.at(12).send(IngredientConfirmed(marker_id=1, ingredient="flour", evidence="camera"))
    assert phase(d) is WeightPhase.POURING


def test_confirmation_for_another_tag_is_rejected() -> None:
    d = Driver()
    d.start()
    acts = d.send(IngredientConfirmed(marker_id=2, ingredient="sugar", evidence="camera"))
    assert said(acts) == [] and of_type(acts, LogNote)[0].code == "evidence_rejected"
    assert d.state.weight_phase is WeightPhase.AWAIT_CONTAINER


def test_evidence_must_match_the_vision_mode() -> None:
    real = Driver()
    real.start()
    real.send(IngredientConfirmed(marker_id=1, ingredient="flour", evidence="simulated"))
    assert real.state.weight_phase is WeightPhase.AWAIT_CONTAINER
    sim = Driver(config=EngineConfig(vision_mode="simulated"))
    sim.start()
    sim.send(IngredientConfirmed(marker_id=1, ingredient="flour", evidence="camera"))
    assert sim.state.weight_phase is WeightPhase.AWAIT_CONTAINER
    sim.send(IngredientConfirmed(marker_id=1, ingredient="flour", evidence="simulated"))
    assert phase(sim) is WeightPhase.POURING


def test_saying_this_is_flour_needs_the_tag_in_real_mode() -> None:
    d = Driver()
    d.start()
    d.send(WrongIngredientShown(marker_id=2, ingredient="sugar", expected="flour"))
    acts = d.at(1).voice(Intent.OVERRIDE_CONTAINER, slot="flour", text="no, this is flour")
    assert said(acts) == ["I can only tell the flour by its tag. Show the tag to the camera."]
    note = of_type(acts, LogNote)[0]
    assert note.code == "ingredient_manual" and note.data["allowed"] is False
    assert d.state.weight_phase is WeightPhase.AWAIT_CONTAINER


def test_manual_mode_confirmation_is_logged_as_manual() -> None:
    d = Driver(config=EngineConfig(vision_mode="manual"))
    d.start()
    d.send(WrongIngredientShown(marker_id=2, ingredient="sugar", expected="flour"))
    acts = d.at(1).voice(Intent.OVERRIDE_CONTAINER, slot="flour", text="this is flour")
    note = of_type(acts, LogNote)[0]
    assert note.code == "ingredient_manual" and note.data["how"] == "voice"
    assert note.data["detected_label"] == "sugar" and note.data["accepted"] is True
    assert said(acts)[0] == "Okay, flour, confirmed by you. Start pouring."
    assert phase(d) is WeightPhase.POURING and of_type(acts, StartWeightTracking)


def test_manual_mode_mismatch() -> None:
    d = Driver(config=EngineConfig(vision_mode="manual"))
    d.start()
    acts = d.at(1).voice(Intent.OVERRIDE_CONTAINER, slot="cocoa")
    assert said(acts) == ["Okay, that's cocoa. This step needs the flour."]
    assert of_type(acts, LogNote)[0].data["accepted"] is False
    assert d.state.weight_phase is WeightPhase.AWAIT_CONTAINER


def test_manual_confirmation_is_offered_after_20s_without_camera() -> None:
    d = Driver()
    d.start()
    acts = d.at(1).send(CameraLost(source="vision"))
    assert "isn't sending video" in said(acts)[0]
    timer = of_type(acts, StartTimer)[0]
    assert timer.kind is TimerKind.INTERNAL and timer.seconds == 20
    d.at(10).voice(Intent.OVERRIDE_CONTAINER, slot="flour")
    assert d.state.weight_phase is WeightPhase.AWAIT_CONTAINER  # 9 s: not yet
    acts = d.at(21).send(TimerFired(timer_id=timer.timer_id, label="manual offer"))
    assert "Say this is flour, or press confirm" in said(acts)[0]
    d.at(22).send(IngredientConfirmed(marker_id=None, ingredient="flour", evidence="manual"))
    assert phase(d) is WeightPhase.POURING


def test_camera_back_cancels_the_manual_offer() -> None:
    d = Driver()
    d.start()
    timer = of_type(d.at(1).send(CameraLost(source="vision")), StartTimer)[0]
    acts = d.at(5).send(CameraRestored(source="vision"))
    assert [c.timer_id for c in of_type(acts, CancelTimer)] == [timer.timer_id]
    assert d.state.camera_lost_at is None


# --- weight cues, overshoot, close enough -------------------------------------------------


def test_progress_cues_at_thresholds_once_each() -> None:
    d = Driver()
    d.start()
    d.send(IngredientConfirmed(marker_id=1, ingredient="flour", evidence="camera"))
    assert said(d.send(PourProgress(grams=50, target_grams=120))) == []
    assert said(d.send(PourProgress(grams=97, target_grams=120))) == ["Almost there."]
    assert said(d.send(PourProgress(grams=98, target_grams=120))) == []
    assert said(d.send(PourProgress(grams=115, target_grams=120))) == [
        "Slowly now, just a little more."
    ]
    assert has_priority(d.log, P.CUE)


def test_progress_jump_past_both_thresholds_gives_one_cue() -> None:
    d = Driver()
    d.start()
    d.send(IngredientConfirmed(marker_id=1, ingredient="flour", evidence="camera"))
    assert said(d.send(PourProgress(grams=118, target_grams=120))) == [
        "Slowly now, just a little more."
    ]
    assert said(d.send(PourProgress(grams=119, target_grams=120))) == []


def test_custom_thresholds() -> None:
    d = Driver(config=EngineConfig(cue_thresholds=(0.5,)))
    d.start()
    d.send(IngredientConfirmed(marker_id=1, ingredient="flour", evidence="camera"))
    assert said(d.send(PourProgress(grams=61, target_grams=120))) == ["Almost there."]


def test_overshoot_message_and_close_enough() -> None:
    d = Driver()
    d.start()
    d.send(IngredientConfirmed(marker_id=1, ingredient="flour", evidence="camera"))
    acts = d.send(Overshoot(grams=135, target_grams=120))
    text = said(acts)[0]
    assert "15 grams over" in text and "close enough" in text
    assert has_priority(acts, P.CORRECTION)
    assert d.send(Overshoot(grams=140, target_grams=120)) == []  # said once
    acts = d.at(1).voice(Intent.CLOSE_ENOUGH)
    assert of_type(acts, LogNote)[0].code == "close_enough"
    assert of_type(acts, StopWeightTracking)
    assert d.state.step.id == "sugar"


def test_overshoot_remove_some_back_in_range() -> None:
    d = Driver()
    d.start()
    d.send(IngredientConfirmed(marker_id=1, ingredient="flour", evidence="camera"))
    d.send(Overshoot(grams=135, target_grams=120))
    assert "Take a little out" in said(d.at(1).voice(Intent.REMOVE_SOME))[0]
    acts = d.send(TargetReached(grams=121, target_grams=120))
    assert said(acts)[0] == "That's right now."
    assert d.state.step.id == "sugar"


def test_overshoot_continue_anyway() -> None:
    d = Driver()
    d.start()
    d.send(IngredientConfirmed(marker_id=1, ingredient="flour", evidence="camera"))
    d.send(Overshoot(grams=135, target_grams=120))
    d.at(1).voice(Intent.CONTINUE)
    assert d.state.step.id == "sugar"


def test_close_enough_mid_pour_never_blocks() -> None:
    d = Driver()
    d.start()
    pour_flour(d)
    confirm_sugar(d)
    d.send(PourProgress(grams=60, target_grams=100))
    d.at(d.t + 1).voice(Intent.CLOSE_ENOUGH)
    assert d.state.step.id == "salt"


def test_done_before_the_container_is_confirmed_confirms_nothing() -> None:
    """ "Done" (or the Next button) never stands in for the flour's tag."""
    d = Driver()
    d.start()
    acts = d.voice(Intent.DONE)
    assert said(acts) == ["Show the flour container's tag to the camera first."]
    assert d.state.step.id == "flour" and d.state.weight_phase is WeightPhase.AWAIT_CONTAINER


# --- bowl lifted, scale disconnect --------------------------------------------------------


def test_bowl_lifted_and_replaced() -> None:
    d = Driver()
    d.start()
    d.send(IngredientConfirmed(marker_id=1, ingredient="flour", evidence="camera"))
    acts = d.send(BowlLifted())
    assert "off the scale" in said(acts)[0] and has_priority(acts, P.CORRECTION)
    acts = d.send(BowlReplaced(grams=60))
    assert said(acts) == ["Got it, 60 grams so far. Keep going."]
    d.send(TargetReached(grams=120, target_grams=120))
    assert d.state.step.id == "sugar"


def test_scale_disconnect_mid_pour_falls_back_to_voice() -> None:
    d = Driver()
    d.start()
    d.send(IngredientConfirmed(marker_id=1, ingredient="flour", evidence="camera"))
    acts = d.send(ScaleDisconnected(source="scale"))
    assert "lost the scale" in said(acts)[0]
    assert of_type(acts, LogNote)[0].code == "scale_disconnected"
    d.at(3).voice(Intent.DONE)
    assert d.state.step.id == "sugar"
    # Next weight step uses voice confirm with a spoken reason.
    assert "isn't connected" in said(d.last)[-1]
    assert d.state.weight_phase is None
    d.send(ScaleReconnected(source="scale"))
    d.at(5).voice(Intent.DONE)
    assert d.state.step.id == "salt"


# --- unknown density / tiny quantities ----------------------------------------------------


def test_tiny_quantity_uses_voice_confirm_and_says_why() -> None:
    d = Driver()
    d.start()
    to_step(d, "salt")
    text = said(d.last)[-1]
    assert "below what the scale can measure" in text
    assert not of_type(d.last, ExpectContainer)
    d.at(d.t + 2).voice(Intent.DONE)
    assert d.state.step.id == "mystery"


def test_unknown_density_uses_voice_confirm() -> None:
    d = Driver()
    d.start()
    to_step(d, "mystery")
    assert "don't have a reliable weight for mystery powder" in said(d.last)[-1]
    d.at(d.t + 2).send(UserDone(source="user"))
    assert d.state.step.id == "mix"


def test_scale_min_configurable() -> None:
    d = Driver(config=EngineConfig(scale_min_reliable_g=1.0))
    d.start()
    to_step(d, "salt")
    assert of_type(d.last, ExpectContainer)


# --- mixing -------------------------------------------------------------------------------


def test_mixing_detector_only_suggests() -> None:
    d = Driver()
    d.start()
    to_step(d, "mix")
    t0 = d.t
    assert of_type(d.last, StartMixingDetection)
    assert said(d.last)[-1].endswith("Say start when you begin.")
    assert said(d.at(t0 + 2).send(MixingStarted(source="vision"))) == []  # camera never starts
    assert d.state.timer_phase is TimerPhase.READY
    acts = d.at(t0 + 20).send(MixingDoneEvent(confidence=0.8))
    assert said(acts) == ["This looks mixed. Say done when you're happy."]
    assert of_type(acts, LogNote)[0].code == "mixing_detected"
    assert d.state.step.id == "mix"  # a suggestion, not a decision
    assert said(d.at(t0 + 25).send(MixingDoneEvent(confidence=0.9))) == []  # said once
    d.at(t0 + 30).voice(Intent.DONE)
    assert d.state.step.id == "rest"


def test_mixing_done_by_voice_completes_even_while_timer_runs() -> None:
    d = Driver()
    d.start()
    to_step(d, "mix")
    acts = d.at(d.t + 1).voice(Intent.START)
    assert said(acts) == ["Timer started, 10 seconds."]
    acts = d.at(d.t + 3).voice(Intent.DONE)  # 7 of 10 s left: asked once
    assert said(acts)[0].startswith("There are still 10 seconds left. Say done again")
    assert d.state.step.id == "mix"
    acts = d.at(d.t + 2).voice(Intent.DONE)
    assert "step:mix" in [a.timer_id for a in of_type(acts, CancelTimer)]
    assert d.state.step.id == "rest"


def test_mixing_timer_runs_out_completes_the_step() -> None:
    d = Driver()
    d.start()
    to_step(d, "mix")
    d.at(d.t + 1).voice(Intent.START)
    acts = d.at(d.t + 10).send(TimerFired(timer_id="step:mix", label="Mixing"))
    assert of_type(acts, PlaySound) and said(acts)[0] == "Time's up."
    assert of_type(acts, StopMixingDetection)
    assert d.state.step.id == "rest"


def test_mixing_camera_inconclusive_says_so_once() -> None:
    d = Driver()
    d.start()
    to_step(d, "mix")
    acts = d.at(d.t + 5).send(MixingInconclusive(reason="low_contrast"))
    assert of_type(acts, LogNote)[0].code == "vision_inconclusive"
    assert "Say done when it looks smooth" in said(acts)[0]
    d.at(d.t + 2).voice(Intent.DONE)
    assert d.state.step.id == "rest"


# --- timers -------------------------------------------------------------------------------


def test_timer_interrupts_during_pour_with_safety_then_reminds() -> None:
    d = Driver()
    d.start()
    d.send(IngredientConfirmed(marker_id=1, ingredient="flour", evidence="camera"))
    acts = d.at(600).send(TimerFired(timer_id="oven", label="Oven preheat"))
    sp = [(s.priority, s.text) for s in of_type(acts, Speak)]
    assert sp[0] == (P.SAFETY, "Oven preheat timer is done!")
    assert keys(acts) == ["timer_fired", "reminder"]
    assert "Back to step 1. Got the flour. Start pouring." in said(acts)[1]
    assert phase(d) is WeightPhase.POURING  # pour continues
    d.send(TargetReached(grams=120, target_grams=120))
    assert d.state.step.id == "sugar"


def test_step_timer_completes_step() -> None:
    d = Driver()
    d.start()
    to_step(d, "rest")
    st = d.state.timer("step:rest")
    assert st is not None and st.state is TimerState.NOT_STARTED  # waits for "start"
    assert "hasn't started" in said(d.voice(Intent.DONE))[0]
    d.at(d.t + 1).voice(Intent.START)
    st = d.state.timer("step:rest")
    assert st is not None and st.state is TimerState.RUNNING
    assert "still 30 seconds" in said(d.at(d.t).voice(Intent.DONE))[0]
    acts = d.at(d.t + 30).send(TimerFired(timer_id="step:rest"))
    assert has_priority(acts, P.SAFETY) and said(acts)[0] == "Time's up."
    assert d.state.step.id == "serve"


def test_stale_and_unknown_timers_never_lost() -> None:
    d = Driver()
    d.start()
    acts = d.send(TimerFired(timer_id="ghost", label="Kettle"))
    assert said(acts) == ["Kettle timer is done!"]
    acts = d.send(TimerFired(timer_id="ghost2"))
    assert of_type(acts, LogNote)[0].code == "timer_unknown"


def test_skip_cancels_step_timers_only() -> None:
    d = Driver()
    d.start()
    to_step(d, "rest")
    d.at(d.t + 1).voice(Intent.START)
    acts = d.at(d.t + 1).voice(Intent.SKIP)
    assert "step:rest" in [a.timer_id for a in of_type(acts, CancelTimer)]


# --- finishing ----------------------------------------------------------------------------


def test_finish_waits_for_running_recipe_timer() -> None:
    d = Driver()
    d.start()
    to_step(d, "serve")
    d.at(d.t + 2).voice(Intent.DONE)
    assert d.state.status is Status.FINISHING
    assert "Oven preheat" in said(d.last)[-1]
    acts = d.at(600).send(TimerFired(timer_id="oven"))
    assert of_type(acts, EndSession)[0].reason == "completed"
    assert d.state.status.value == "ended"  # .value: mypy keeps the earlier narrowing


def test_finish_ends_immediately_without_timers() -> None:
    d = Driver()
    d.start()
    d.at(600).send(TimerFired(timer_id="oven"))
    to_step(d, "serve")
    d.at(d.t + 2).voice(Intent.DONE)
    assert of_type(d.last, EndSession)
    assert "Enjoy your Test Cake!" in said(d.last)[0]


def test_stop_session() -> None:
    d = Driver()
    d.start()
    acts = d.at(1).voice(Intent.STOP_SESSION)
    assert of_type(acts, EndSession)[0].reason == "user"
    assert "oven" in [a.timer_id for a in of_type(acts, CancelTimer)]
    assert d.send(SessionEnded()) == []


# --- duplicates, unknown, determinism -----------------------------------------------------


def test_rapid_duplicate_done_is_debounced() -> None:
    d = Driver()
    d.start()
    to_step(d, "salt")
    t = d.t + 2
    d.at(t).voice(Intent.DONE)
    assert d.state.step.id == "mystery"
    assert d.at(t + 0.3).voice(Intent.DONE) == []
    assert d.state.step.id == "mystery"


def test_unknown_intent() -> None:
    d = Driver()
    d.start()
    acts = d.voice(Intent.UNKNOWN)
    assert has_priority(acts, P.CHATTER)


def test_determinism_same_inputs_same_outputs() -> None:
    def run_once() -> list[object]:
        d = Driver()
        d.start()
        pour_flour(d)
        d.at(3).voice(Intent.WAIT)
        d.at(600).send(TimerFired(timer_id="oven"))
        return [a.model_dump() for a in d.log]

    assert run_once() == run_once()


def test_step_is_pure_input_state_unchanged() -> None:
    s0 = initial_state(make_recipe())
    s1, _ = step(s0, SessionStarted(recipe_id="test_recipe"))
    assert s0.status is Status.IDLE and s1.status is Status.RUNNING


# --- V4: information intents, speech adjustment, confirmation ------------------------------

from app.domain.actions import AdjustSpeech  # noqa: E402
from app.domain.events import QuestionAnswered  # noqa: E402


def test_whats_next_previews_without_moving() -> None:
    d = Driver()
    d.start()
    before = d.state
    acts = d.voice(Intent.WHATS_NEXT)
    assert said(acts) == ["After this: Add 100 g sugar"]
    assert d.state is before
    to_step(d, "serve")
    assert said(d.at(d.t + 2).voice(Intent.WHATS_NEXT)) == ["This is the last step."]


def test_how_much_current_named_and_while_pouring() -> None:
    d = Driver()
    d.start()
    assert said(d.voice(Intent.HOW_MUCH)) == ["You need 120 grams of flour, that's 1 cup."]
    assert said(d.voice(Intent.HOW_MUCH, slot="the sugar")) == [
        "You need 100 grams of sugar, that's 1/2 cup."
    ]
    d.send(IngredientConfirmed(marker_id=1, ingredient="flour", evidence="camera"))
    d.send(PourProgress(grams=60, target_grams=120))
    assert said(d.voice(Intent.HOW_MUCH))[0].endswith("So far you have 60 of 120 grams.")
    to_step(d, "mix")
    assert said(d.at(d.t + 2).voice(Intent.HOW_MUCH)) == [
        "This step doesn't need a measured ingredient."
    ]


def test_speech_adjustments_emit_action_without_state_change() -> None:
    d = Driver()
    d.start()
    before = d.state
    acts = d.voice(Intent.SPEAK_SLOWER)
    assert of_type(acts, AdjustSpeech) == [AdjustSpeech(rate_step=-1)]
    assert of_type(d.voice(Intent.LOUDER), AdjustSpeech) == [AdjustSpeech(volume_step=1)]
    assert d.state is before


def test_question_answered_is_spoken_and_changes_nothing() -> None:
    d = Driver()
    d.start()
    before = d.state
    acts = d.send(
        QuestionAnswered(question="can I use margarine?", answer="Yes, stick margarine works.")
    )
    assert said(acts) == ["Yes, stick margarine works."]
    assert of_type(acts, LogNote)[0].code == "question_answered"
    assert d.state is before
    assert (
        d.state.last_instruction != "Yes, stick margarine works."
    )  # repeat still repeats the step


def test_other_question_without_answer_service() -> None:
    d = Driver()
    d.start()
    assert "can't answer cooking questions" in said(d.voice(Intent.OTHER_QUESTION))[0]


def test_say_differently_uses_written_instruction_and_is_stateless() -> None:
    d = Driver()
    d.start()
    before = d.state
    assert said(d.voice(Intent.SAY_DIFFERENTLY)) == ["In other words: Add 120 g flour"]
    assert d.state is before
    assert said(d.voice(Intent.REPEAT)) == [
        "Put the bowl on the scale. Pour the flour. One cup, about 120 grams."
    ]  # verbatim


def test_say_differently_prefers_authored_alternate() -> None:
    r = make_recipe()
    steps = list(r.steps)
    steps[0] = steps[0].model_copy(
        update={"spoken_alternates": ["Time for {grams} grams of {ingredient}."]}
    )
    d = Driver(r.model_copy(update={"steps": steps}))
    d.start()
    assert said(d.voice(Intent.SAY_DIFFERENTLY)) == ["Time for 120 grams of flour."]


def test_phrase_variants_rotate_deterministically() -> None:
    def stops() -> list[str]:
        d = Driver()
        d.start()
        pour_flour(d)  # flour: tagged -> pour phrase + stop phrase
        confirm_sugar(d)
        d.send(TargetReached(grams=100, target_grams=100))  # sugar
        return [t for t in said(d.log) if t.startswith("Stop.")]

    first = stops()
    assert first == ["Stop. That's 120 grams.", "Stop. 100 grams, perfect."]
    assert stops() == first  # same inputs, same words


def test_phrase_variation_can_be_disabled() -> None:
    d = Driver(config=EngineConfig(phrase_variation=False))
    d.start()
    pour_flour(d)
    confirm_sugar(d)
    d.send(TargetReached(grams=100, target_grams=100))
    assert [t for t in said(d.log) if t.startswith("Stop.")] == [
        "Stop. That's 120 grams.",
        "Stop. That's 100 grams.",
    ]


def test_verbosity_terse_and_detailed() -> None:
    terse = Driver(config=EngineConfig(verbosity="terse"))
    assert said(terse.start())[0] == "Put the bowl on the scale. Pour the flour, 120 grams."
    terse.send(IngredientConfirmed(marker_id=1, ingredient="flour", evidence="camera"))
    assert said(terse.last) == ["flour: pour it into the bowl."]
    assert said(terse.send(PourProgress(grams=97, target_grams=120))) == []  # first cue skipped
    assert said(terse.send(PourProgress(grams=115, target_grams=120))) == [
        "Slowly now, just a little more."
    ]
    assert said(terse.send(TargetReached(grams=120, target_grams=120)))[0] == "Stop."
    detailed = Driver(config=EngineConfig(verbosity="detailed"))
    assert (
        said(detailed.start())[0]
        == "Put the bowl on the scale. Pour the flour. One cup, about 120 grams."
    )


def test_low_confidence_skip_asks_then_yes_skips() -> None:
    d = Driver()
    d.start()
    acts = d.at(1).voice(Intent.SKIP, confidence=0.5, text="skip")
    assert said(acts) == ["Did you want to skip this step? Say yes or no."]
    assert has_priority(acts, P.CORRECTION)
    assert of_type(acts, LogNote)[0].code == "confirm_requested"
    assert d.state.step.id == "flour"
    d.at(3).voice(Intent.CONFIRM_YES)
    assert d.state.step.id == "sugar"
    assert d.state.pending_confirm is None


def test_low_confidence_back_no_cancels() -> None:
    d = Driver()
    d.start()
    pour_flour(d)
    d.at(1).voice(Intent.BACK, confidence=0.6)
    acts = d.at(2).voice(Intent.CONFIRM_NO)
    assert said(acts) == ["Okay, carrying on."]
    assert d.state.step.id == "sugar"


def test_confirmation_expires_and_other_commands_cancel_it() -> None:
    d = Driver()
    d.start()
    d.at(1).voice(Intent.STOP_SESSION, confidence=0.4)
    assert d.state.status is Status.RUNNING
    acts = d.at(20).voice(Intent.CONFIRM_YES)  # window is 8 s
    assert said(acts) == ["Okay."]
    assert d.state.status is Status.RUNNING
    d.at(21).voice(Intent.SKIP, confidence=0.5)
    d.at(22).voice(Intent.REPEAT)  # stateless: does not cancel
    assert d.state.pending_confirm is not None
    d.at(23).voice(Intent.PAUSE)  # any state-changing command cancels the question
    assert d.state.pending_confirm is None
    d.at(24).voice(Intent.CONFIRM_YES)
    assert d.state.step.id == "flour"


def test_high_confidence_destructive_acts_immediately() -> None:
    d = Driver()
    d.start()
    d.voice(Intent.SKIP, confidence=0.9)
    assert d.state.step.id == "sugar"
