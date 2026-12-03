"""Simulators, weight tracker, ArUco detector, mixing heuristic, speech scheduler, runtime."""

import pytest

from app.domain.actions import Speak, SpeechPriority
from app.domain.events import (
    BowlLifted,
    BowlReplaced,
    EventBase,
    IngredientCandidateSeen,
    IngredientConfirmed,
    IngredientLost,
    MixingDoneEvent,
    MixingPlateau,
    MixingStarted,
    Overshoot,
    PourProgress,
    ScaleDisconnected,
    ScaleReconnected,
    SessionStarted,
    TargetReached,
    WeightStable,
    WrongIngredientShown,
)
from app.events.bus import EventBus
from app.events.clock import FakeClock
from app.recipes.loader import find_recipe, load_recipe
from app.runtime import SessionRuntime
from app.sensors.base import ScaleReading
from app.sensors.sim_scale import SimulatedScale
from app.sensors.weight_tracker import WeightTracker
from app.vision.aruco import UNKNOWN_LABEL, ArucoContainerDetector, ContainerRegistry
from app.vision.base import Frame
from app.vision.mixing import HeuristicMixingDetector
from app.vision.sim_camera import SimulatedCamera
from app.voice.sim import SimulatedVoice, SpeechScheduler

P = SpeechPriority


def run_scale(
    scale: SimulatedScale, tracker: WeightTracker, t_end: float, dt: float = 0.1
) -> list[tuple[float, EventBase]]:
    out = []
    for k in range(1, round(t_end / dt) + 1):
        t = k * dt
        for ev in tracker.update(scale.sample(t)):
            out.append((t, ev))
    return out


def types(evs: list[tuple[float, EventBase]]) -> list[type]:
    return [type(e) for _, e in evs]


# --- SimulatedScale -----------------------------------------------------------------------


def test_scale_pour_and_noise_deterministic() -> None:
    a = SimulatedScale(seed=3)
    b = SimulatedScale(seed=3)
    a.pour(1, 100, 50)
    b.pour(1, 100, 50)
    ra = [a.sample(t / 10).grams for t in range(50)]
    rb = [b.sample(t / 10).grams for t in range(50)]
    assert ra == rb
    assert a.contents_at(2) == pytest.approx(50)
    assert a.contents_at(10) == pytest.approx(100)


def test_scale_lift_disconnect_spike_saturation() -> None:
    s = SimulatedScale(seed=0, noise_g=0)
    s.lift(1)
    s.replace(2)
    s.disconnect(3, 1)
    s.spike(5)
    assert s.sample(0.5).grams == pytest.approx(350)
    assert s.sample(1.5).grams == pytest.approx(0)
    assert s.sample(3.5).grams is None and not s.sample(3.6).connected
    r = s.sample(5.0)
    assert r.saturated and r.grams == s.max_g
    assert not s.sample(5.1).saturated


def test_scale_drift_and_remove() -> None:
    s = SimulatedScale(seed=0, noise_g=0, drift_g_per_s=1.0)
    s.pour(0, 50, 100)
    s.remove(1, 20, 100)
    assert s.sample(10).grams == pytest.approx(350 + 30 + 10)


def test_scale_replace_without_lift() -> None:
    with pytest.raises(ValueError):
        SimulatedScale().replace(1)


# --- WeightTracker ------------------------------------------------------------------------


def _tracking(scale: SimulatedScale, target: float, tol: float = 3.6) -> WeightTracker:
    tr = WeightTracker()
    # Settle on the bowl, then tare and track (as the engine would on container acceptance).
    for k in range(1, 11):
        tr.update(scale.sample(k * 0.1))
    tr.tare()
    tr.start(target, tol)
    return tr


def test_tracker_reaches_target_with_progress() -> None:
    s = SimulatedScale(seed=1)
    tr = _tracking(s, 120)
    s.pour(1.5, 120, 30)
    evs = [(t, e) for t, e in run_scale(s, tr, 10) if t > 1.0]
    ts = types(evs)
    assert PourProgress in ts
    assert ts.count(TargetReached) == 1
    assert Overshoot not in ts
    reached = next(e for _, e in evs if isinstance(e, TargetReached))
    assert reached.grams == pytest.approx(120, abs=3.6)


def test_tracker_fast_pour_through_window_is_not_target() -> None:
    s = SimulatedScale(seed=1, noise_g=0.1)
    tr = _tracking(s, 120, tol=3.6)
    s.pour(1.5, 160, 200)  # passes through 116..124 in a fraction of a second
    ts = types(run_scale(s, tr, 6))
    assert Overshoot in ts
    assert TargetReached not in ts


def test_tracker_overshoot_then_remove_reaches() -> None:
    s = SimulatedScale(seed=2)
    tr = _tracking(s, 100)
    s.pour(1.5, 115, 50)
    s.remove(6, 13, 10)
    ts = types(run_scale(s, tr, 12))
    assert ts.index(Overshoot) < ts.index(TargetReached)


def test_tracker_ignores_spike_and_short_bump() -> None:
    s = SimulatedScale(seed=4)
    tr = _tracking(s, 120)
    s.spike(2)
    s.bump(3, 150, 0.2)
    ts = types(run_scale(s, tr, 6))
    assert Overshoot not in ts and TargetReached not in ts


def test_tracker_lift_replace() -> None:
    s = SimulatedScale(seed=5, noise_g=0.2)
    tr = _tracking(s, 120)
    s.pour(1.5, 40, 40)
    s.lift(4)
    s.replace(6)
    evs = run_scale(s, tr, 9)
    ts = types(evs)
    assert ts.index(BowlLifted) < ts.index(BowlReplaced)
    replaced = next(e for _, e in evs if isinstance(e, BowlReplaced))
    assert replaced.grams == pytest.approx(40, abs=1.5)


def test_tracker_disconnect_reconnect() -> None:
    s = SimulatedScale(seed=0)
    s.disconnect(2, 2)
    tr = WeightTracker()
    ts = types(run_scale(s, tr, 6))
    assert ts.count(ScaleDisconnected) == 1 and ts.count(ScaleReconnected) == 1
    assert ts.index(ScaleDisconnected) < ts.index(ScaleReconnected)


def test_tracker_weight_stable_when_idle() -> None:
    tr = WeightTracker()
    evs = [tr.update(ScaleReading(k * 0.1, 350.0)) for k in range(1, 12)]
    flat = [e for es in evs for e in es]
    assert [type(e) for e in flat] == [WeightStable]


# --- ArUco --------------------------------------------------------------------------------


def _run_tags(
    det: ArucoContainerDetector, seq: list[tuple[float, tuple[int, ...]]]
) -> list[EventBase]:
    return [e for t, tags in seq for e in det.process(Frame(t=t, tags=tags))]


def test_aruco_needs_consecutive_frames_and_reannounces() -> None:
    det = ArucoContainerDetector(ContainerRegistry({1: "flour"}))
    det.recognizer.expect(1, "flour")
    # Held up at 10 fps with one blurred frame (t=0.4): tolerated, but it adds nothing, so the
    # eighth decode (and the confirmation) is at t=0.9.
    seq: list[tuple[float, tuple[int, ...]]] = [
        (round(i * 0.1, 1), () if i == 4 else (1,)) for i in range(1, 13)
    ]
    out = _run_tags(det, seq)
    confirmed = [e for e in out if isinstance(e, IngredientConfirmed)]
    assert len(confirmed) == 1 and confirmed[0].ts_mono == 0.0
    assert confirmed[0].ingredient == "flour" and confirmed[0].evidence == "simulated"
    assert confirmed[0].frames_seen == 8
    assert [e.frames_seen for e in out if isinstance(e, IngredientCandidateSeen)] == [1]
    # Absent > 1 s: lost, then confirmed again when shown again (and expected again).
    later = _run_tags(det, [(round(1.2 + i * 0.1, 1), ()) for i in range(1, 13)])
    assert [type(e) for e in later] == [IngredientLost]
    det.recognizer.expect(1, "flour")
    again = _run_tags(det, [(round(2.5 + i * 0.1, 1), (1,)) for i in range(1, 11)])
    assert len([e for e in again if isinstance(e, IngredientConfirmed)]) == 1


def test_aruco_nothing_expected_posts_nothing() -> None:
    det = ArucoContainerDetector(ContainerRegistry({1: "flour", 2: "sugar"}))
    out = _run_tags(det, [(round(i * 0.1, 1), (2,)) for i in range(1, 20)])
    assert not [e for e in out if isinstance(e, IngredientConfirmed | WrongIngredientShown)]
    # The engine now asks for flour while sugar is still held: wrong container, once.
    assert [type(e) for e in det.recognizer.expect(1, "flour")] == [WrongIngredientShown]
    more = _run_tags(det, [(round(2 + i * 0.1, 1), (2,)) for i in range(1, 10)])
    assert not [e for e in more if isinstance(e, WrongIngredientShown)]


def test_aruco_single_frame_glimpse_ignored() -> None:
    det = ArucoContainerDetector(ContainerRegistry({1: "flour"}))
    det.recognizer.expect(1, "flour")

    def decided(evs: list[EventBase]) -> list[EventBase]:
        return [e for e in evs if not isinstance(e, IngredientCandidateSeen)]

    assert decided(det.process(Frame(t=0.1, tags=(1,)))) == []
    assert det.process(Frame(t=0.2, tags=())) == []
    # A 0.5 s glimpse is not enough either.
    assert decided(_run_tags(det, [(round(1 + i * 0.1, 1), (1,)) for i in range(5)])) == []


def test_registry_unknown_tag() -> None:
    assert ContainerRegistry({}).label(7) == UNKNOWN_LABEL


def test_registry_from_recipe() -> None:
    r = load_recipe(find_recipe("test_mini"))
    reg = ContainerRegistry.from_recipe(r, {9: "cocoa"})
    assert reg.label(1) == "all-purpose flour" and reg.label(9) == "cocoa"


# --- Mixing heuristic ---------------------------------------------------------------------


def _mix_events(converge_tau: float | None, armed: bool = True) -> list[EventBase]:
    cam = SimulatedCamera(seed=0)
    cam.mix(1, 40, converge_tau)
    det = HeuristicMixingDetector()
    if armed:
        det.arm()
    return [e for k in range(1, 450) for e in det.process(cam.frame(k * 0.1))]


def test_mixing_heuristic_converges() -> None:
    evs = _mix_events(4.0)
    assert [type(e) for e in evs] == [MixingStarted, MixingPlateau, MixingDoneEvent]


def test_mixing_heuristic_never_concludes_on_noisy_signal() -> None:
    assert [type(e) for e in _mix_events(None)] == [MixingStarted]


def test_mixing_detector_silent_when_disarmed() -> None:
    assert _mix_events(4.0, armed=False) == []


# --- Voice and speech ---------------------------------------------------------------------


def test_simulated_voice_due() -> None:
    v = SimulatedVoice()
    v.add(2, "b")
    v.add(1, "a")
    assert v.due(0.5) == []
    assert v.due(2) == ["a", "b"]
    assert v.due(5) == []


def sp(text: str, p: SpeechPriority) -> Speak:
    return Speak(text=text, priority=p)


def test_speech_preemption_rules() -> None:
    s = SpeechScheduler()
    s.say(sp("one two three four five six", P.INSTRUCTION), 0)
    s.say(sp("almost", P.CUE), 0.1)  # queued
    s.say(sp("more", P.CUE), 0.2)  # replaces the stale queued cue
    s.say(sp("chit chat", P.CHATTER), 0.3)  # dropped
    s.say(sp("OVEN", P.SAFETY), 0.4)  # preempts the instruction
    s.tick(100)
    outcome = {u.speak.text: u.outcome for u in s.history}
    assert outcome == {
        "one two three four five six": "interrupted",
        "almost": "dropped",
        "more": "dropped",  # rule 3: stale once the SAFETY alert arrives
        "chit chat": "dropped",
        "OVEN": "played",
    }


def test_speech_equal_priority_queues_in_order() -> None:
    s = SpeechScheduler()
    for i in range(3):
        s.say(sp(f"instruction {i}", P.INSTRUCTION), 0)
    s.tick(100)
    played = [u for u in s.history if u.outcome == "played"]
    assert [u.speak.text for u in played] == ["instruction 0", "instruction 1", "instruction 2"]
    starts = [u.started_at or 0.0 for u in played]
    assert starts == sorted(starts)


def test_safety_never_dropped() -> None:
    s = SpeechScheduler()
    s.say(sp("a", P.SAFETY), 0)
    s.say(sp("b", P.SAFETY), 0)
    s.tick(100)
    assert all(u.outcome == "played" for u in s.history)


# --- Runtime ------------------------------------------------------------------------------


async def test_runtime_runs_timers_on_fake_clock() -> None:
    recipe = load_recipe(find_recipe("test_mini"))
    clock = FakeClock()
    bus = EventBus(clock)
    rt = SessionRuntime(recipe, clock, bus)
    await bus.start()
    rt.post(SessionStarted(recipe_id=recipe.id))
    await rt.pump()
    assert rt.running_timer_ids() == ["oven"]
    clock.advance(300)
    await rt.pump()
    texts = [i.action.text for i in rt.trace if isinstance(i.action, Speak)]
    assert "Oven timer is done!" in texts
    assert rt.running_timer_ids() == []
    await bus.stop()


def test_tracker_slow_trickle_into_small_target_is_not_stable_early() -> None:
    s = SimulatedScale(seed=7)
    tr = _tracking(s, 6, tol=1.0)
    s.pour(1.5, 6, 2)  # 2 g/s trickle
    evs = run_scale(s, tr, 8)
    reached = [(t, e) for t, e in evs if isinstance(e, TargetReached)]
    assert len(reached) == 1
    t, e = reached[0]
    assert t >= 1.5 + 2.8  # not while the trickle is still well under way
    # Within the declared tolerance; median lag + tare noise make tiny pours read slightly low.
    assert isinstance(e, TargetReached) and e.grams == pytest.approx(6, abs=1.0)


def test_tracker_tare_before_any_reading_is_deferred() -> None:
    s = SimulatedScale(seed=8)
    tr = WeightTracker()
    tr.tare()  # engine tares at session start, before the first sample
    tr.start(227, 6.8)
    s.pour(2, 227, 40)
    ts = types(run_scale(s, tr, 12))
    assert Overshoot not in ts
    assert ts.count(TargetReached) == 1
    assert tr.tare_g == pytest.approx(350, abs=1.5)
