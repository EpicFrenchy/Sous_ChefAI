"""Bugfix 7 M1: timer correctness on the injected clock.

- Remaining = duration − running time (pauses excluded), from event timestamps; never ticks.
- A ``TimerFired`` counts only when the timer has run its whole duration (0.5 s tolerance), for
  its own step; an early, stale or foreign one is logged and the timer keeps running.
- Ranges ("9 to 11 minutes") check at the low end and alert again at the high end.
- Real sessions run on the real clock; simulated time only behind the SIMULATED banner.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app.cooking.session import CookingSession
from app.domain.actions import LogNote, PlaySound, ResumeTimer, Speak, StartTimer
from app.domain.events import Intent, SessionStarted, TimerFired
from app.domain.recipe import Recipe
from app.engine.state import TimerPhase, TimerState
from app.events.bus import EventBus
from app.events.clock import FakeClock
from app.importer.normalize import _done_cue, _duration_range
from app.recipes.loader import find_recipe, load_recipe
from app.runtime import SessionRuntime
from app.voice.intents import to_command
from tests.engine_helpers import Driver, of_type, said
from tests.unit.test_step_timers import at_beat, beat_recipe


def notes(acts: Sequence[object]) -> list[str]:
    return [a.code for a in acts if isinstance(a, LogNote)]


# --- a 10:00 timer can't finish early ---------------------------------------------------------
def test_an_early_or_duplicate_fire_never_finishes_a_ten_minute_timer() -> None:
    d = Driver(recipe=beat_recipe(seconds=600))
    d.start()
    at_beat(d)
    t0 = d.t + 1
    acts = d.at(t0).voice(Intent.START)
    assert of_type(acts, StartTimer)[0].step_id == "rest"
    for early in (2.0, 300.0, 599.0):
        acts = d.at(t0 + early).send(TimerFired(timer_id="step:rest", step_id="rest"))
        assert "timer_fired_early" in notes(acts) and not said(acts)
        assert of_type(acts, ResumeTimer)[0].seconds == pytest.approx(600 - early)
        assert d.state.step.id == "rest" and d.state.timer_phase is TimerPhase.RUNNING
    acts = d.at(t0 + 599.6).send(TimerFired(timer_id="step:rest", step_id="rest"))
    assert said(acts)[0] == "Time's up." and d.state.step.id == "serve"  # within 0.5 s
    # A duplicate after it finished is logged, never re-applied.
    acts = d.at(t0 + 601).send(TimerFired(timer_id="step:rest", step_id="rest"))
    assert "timer_unknown" in notes(acts) and d.state.step.id == "serve"
    past = [t for t in d.state.past_timers if t.id == "step:rest"]
    assert past[-1].state is TimerState.FINISHED and past[-1].accumulated_s >= 599.5


def test_a_fire_for_another_step_is_dropped() -> None:
    d = Driver(recipe=beat_recipe(seconds=60))
    d.start()
    at_beat(d)
    d.at(d.t + 1).voice(Intent.START)
    acts = d.at(d.t + 60).send(TimerFired(timer_id="step:rest", step_id="flour"))
    assert "timer_fired_wrong_step" in notes(acts) and d.state.step.id == "rest"


def test_a_paused_timer_does_not_finish_and_leaving_cancels() -> None:
    d = Driver(recipe=beat_recipe(seconds=60))
    d.start()
    at_beat(d)
    d.at(d.t + 1).voice(Intent.START)
    d.at(d.t + 10).voice(Intent.WAIT)
    acts = d.at(d.t + 100).send(TimerFired(timer_id="step:rest", step_id="rest"))
    assert "timer_fired_not_running" in notes(acts) and d.state.step.id == "rest"
    d.at(d.t + 1).voice(Intent.SKIP)
    assert d.state.timer("step:rest") is None
    assert d.state.past_timers[-1].state is TimerState.CANCELLED
    assert d.state.past_timers[-1].accumulated_s == pytest.approx(10)
    assert d.state.timer("oven") is not None  # the recipe timer runs on (parallel)


async def test_the_runtime_cannot_finish_a_ten_minute_timer_before_600_s() -> None:
    recipe = beat_recipe(seconds=600, oven_s=3000)
    clock = FakeClock()
    bus = EventBus(clock)
    rt = SessionRuntime(recipe, clock, bus)
    await bus.start()
    rt.post(SessionStarted(recipe_id=recipe.id))
    await rt.pump()
    while rt.state.step.id != "rest":
        clock.advance(2)
        rt.post(to_command("skip"))
        await rt.pump()
    rt.post(to_command("start"))
    await rt.pump()
    rt.post(TimerFired(timer_id="step:rest", step_id="rest"))  # a stray, immediate fire
    await rt.pump()
    clock.advance(599)
    await rt.pump()
    assert rt.state.step.id == "rest"
    clock.advance(1)
    await rt.pump()
    assert rt.state.step.id == "serve"
    await bus.stop()


# --- property: remaining time is sane under any start/wait/resume/fire sequence -------------
OPS = st.lists(
    st.tuples(
        st.sampled_from(["start", "wait", "resume", "fire", "time_left"]),
        st.floats(min_value=0.0, max_value=200.0, allow_nan=False),
    ),
    max_size=25,
)


@settings(max_examples=150, deadline=None)
@given(OPS)
def test_remaining_stays_in_range_and_never_rises_while_running(
    ops: list[tuple[str, float]],
) -> None:
    dur = 300
    d = Driver(recipe=beat_recipe(seconds=dur, oven_s=10_000))
    d.start()
    at_beat(d)
    intents = {"start": Intent.START, "wait": Intent.WAIT, "resume": Intent.RESUME}
    intents["time_left"] = Intent.TIME_LEFT
    prev: tuple[TimerState, float] | None = None
    for op, dt in ops:
        if d.state.step.id != "rest":
            break  # finished: the next step
        d.at(d.t + dt + 1.0)  # past the voice debounce
        info = d.state.timer("step:rest")
        if info is not None:
            left = info.remaining(d.t)
            assert 0.0 <= left <= dur
            if prev is not None and prev[0] is TimerState.RUNNING:
                assert left <= prev[1] + 1e-9, "remaining rose while running"
            if prev is not None and prev[0] is TimerState.PAUSED:
                assert left == pytest.approx(prev[1]), "remaining changed while paused"
        if op == "fire":
            d.send(TimerFired(timer_id="step:rest", step_id="rest"))
        else:
            d.voice(intents[op])
        info = d.state.timer("step:rest")
        prev = (info.state, info.remaining(d.t)) if info is not None else None
        if d.state.step.id != "rest":
            # It finished: only ever after its whole duration of running time.
            done = [t for t in d.state.past_timers if t.id == "step:rest"][-1]
            assert done.state is TimerState.FINISHED
            assert done.accumulated_s >= dur - 0.5


# --- ranges ----------------------------------------------------------------------------------
def range_recipe() -> Recipe:
    r = beat_recipe(seconds=540).model_dump(mode="json")
    rest = next(s for s in r["steps"] if s["id"] == "rest")
    rest["instruction_text"] = "Bake 9 to 11 minutes, until golden brown."
    rest["completion"] = {"kind": "timer_elapsed", "seconds": 540, "max_seconds": 660,
                          "label": "Baking"}  # fmt: skip
    rest["done_cue"] = "golden brown"
    return Recipe.model_validate(r)


def test_range_checks_at_the_low_end_and_alerts_at_the_high_end() -> None:
    d = Driver(recipe=range_recipe())
    d.start()
    at_beat(d)
    t0 = d.t + 1
    d.at(t0).voice(Intent.START)
    acts = d.at(t0 + 540).send(TimerFired(timer_id="step:rest", step_id="rest"))
    assert said(acts) == [
        "It has been 9 minutes. Check if it is golden brown. I will check again in 2 minutes."
    ]
    assert d.state.step.id == "rest" and d.state.range_checked
    follow = of_type(acts, StartTimer)[0]
    assert (follow.timer_id, follow.seconds) == ("step:rest", 120)
    acts = d.at(t0 + 660).send(TimerFired(timer_id="step:rest", step_id="rest"))
    assert said(acts)[0] == "Time's up." and d.state.step.id == "serve"


def test_done_after_the_check_finishes_the_step() -> None:
    d = Driver(recipe=range_recipe())
    d.start()
    at_beat(d)
    d.at(d.t + 1).voice(Intent.START)
    d.at(d.t + 540).send(TimerFired(timer_id="step:rest", step_id="rest"))
    d.at(d.t + 30).voice(Intent.DONE)
    assert d.state.step.id == "serve"


def test_cookies_bake_is_9_to_11_minutes_and_the_importer_keeps_ranges() -> None:
    bake = next(
        s for s in load_recipe(find_recipe("chocolate_chip_cookies")).steps if s.id == "bake"
    )
    assert bake.done_cue == "golden brown"
    assert _duration_range("Bake 9 to 11 minutes, until golden brown.") == (540, 660)
    assert _duration_range("Bake 25-30 min") == (1500, 1800)
    assert _duration_range("Rest 5 minutes") == (300, None)
    assert _done_cue("Simmer 1 to 2 hours until tender.") == "tender"


# --- real clock --------------------------------------------------------------------------------
def test_a_real_session_refuses_simulated_time() -> None:
    r = load_recipe(find_recipe("test_mini"))
    with pytest.raises(ValueError, match="real clock"):
        CookingSession("x", r, mode="hardware", fast_timers=True, hardware=object())
    with pytest.raises(ValueError, match="real clock"):
        CookingSession("x", r, mode="hardware", speed=10, hardware=object())


def test_the_api_refuses_fast_timers_for_real_sessions_and_reports_timers(tmp_path: Path) -> None:
    from app.api.main import create_app
    from tests.api.conftest import csrf, make_settings, new_client, signup

    with new_client(
        create_app(serve_frontend=False, settings=make_settings(tmp_path, seed=True))
    ) as c:
        signup(c)
        rid = c.get("/api/recipes").json()["items"][0]["id"]
        for body in ({"vision": "real", "fast_timers": True}, {"vision": "manual", "speed": 5}):
            r = c.post("/api/sessions", json={"recipe_id": rid, **body}, headers=csrf(c))
            assert r.status_code == 400 and "real clock" in r.json()["detail"]
        body = {"recipe_id": rid, "vision": "simulated", "autopilot": "off"}
        sid = c.post("/api/sessions", json=body, headers=csrf(c)).json()["id"]
        rows = c.get("/api/debug/timers").json()
        assert [s["session_id"] for s in rows] == [sid]
        assert rows[0]["clock"] == "simulated"
        assert rows[0]["time_scale"] == {"speed": 1.0, "fast_timers": False}
        c.post(f"/api/sessions/{sid}/end", headers=csrf(c))


def test_an_existing_database_gets_the_corrected_bundled_recipe(tmp_path: Path) -> None:
    from app.db.models import Recipe as RecipeRow
    from app.recipes.store import refresh_seeded, seed
    from tests.api.conftest import make_settings

    s = make_settings(tmp_path, seed=False)
    from app.db.engine import make_engine, migrate, session_factory

    eng = make_engine(s.database_url)
    migrate(eng)
    with session_factory(eng)() as db:
        seed(db)
        row = next(r for r in db.query(RecipeRow) if r.title == "Chocolate Chip Cookies")
        body = json.loads(json.dumps(row.body))
        bake = next(x for x in body["steps"] if x["id"] == "bake")
        bake["completion"] = {"kind": "timer_elapsed", "seconds": 600, "label": "Cookies"}
        row.body = body  # what an install seeded before the fix has
        db.commit()
        assert refresh_seeded(db) == 1
        fresh = db.get(RecipeRow, row.id)
        assert fresh is not None
        bake = next(x for x in fresh.body["steps"] if x["id"] == "bake")
        assert bake["completion"]["max_seconds"] == 660
        assert refresh_seeded(db) == 0  # idempotent


def test_speak_types_are_plain() -> None:
    """Range speech comes from templates (no LLM): the check sentence is a fixed format."""
    from app.engine import templates as T

    assert T.RANGE_CHECK.count("{") == 3
    assert T.fmt_range(540, 660) == "9 to 11 minutes"
    assert isinstance(Speak(text="x", priority=10, key="k"), Speak)


# --- M4: the bake timer, built like the preheat timer ----------------------------------------
def bake_recipe() -> Recipe:
    r = range_recipe().model_dump(mode="json")
    rest = next(s for s in r["steps"] if s["id"] == "rest")
    rest["background_timer"] = True
    return Recipe.model_validate(r)


def test_the_bake_asks_for_the_tray_alerts_at_the_end_and_never_advances_itself() -> None:
    d = Driver(recipe=bake_recipe())
    d.start()
    at_beat(d)
    assert said(d.last)[-1].endswith("Put the tray in the oven. Say start when it is in.")
    t0 = d.t + 1
    d.at(t0).voice(Intent.START)
    # An early fire can't end it (same acceptance rules as every timer).
    acts = d.at(t0 + 5).send(TimerFired(timer_id="step:rest", step_id="rest"))
    assert "timer_fired_early" in notes(acts)
    d.at(t0 + 540).send(TimerFired(timer_id="step:rest", step_id="rest"))  # the range check
    acts = d.at(t0 + 660).send(TimerFired(timer_id="step:rest", step_id="rest"))
    assert of_type(acts, PlaySound) and said(acts) == [
        "The bake time is up. Take the tray out. Say done when it is out."
    ]
    d.at(t0 + 3600)  # an hour later: still on the bake step, waiting for the cook
    assert d.state.step.id == "rest"
    d.voice(Intent.DONE)
    assert d.state.step.id == "serve"


def test_the_preheat_alert_uses_the_same_chime() -> None:
    d = Driver(recipe=beat_recipe(seconds=60, oven_s=30))
    d.start()
    acts = d.at(31).send(TimerFired(timer_id="oven", label="Oven"))
    assert [a.sound for a in of_type(acts, PlaySound)] == ["chime"]


def test_no_other_step_gets_a_background_timer() -> None:
    steps = load_recipe(find_recipe("chocolate_chip_cookies")).steps
    assert [s.id for s in steps if s.background_timer] == ["bake"]


def test_the_snapshot_shows_the_bake_with_the_oven_before_and_after_start() -> None:
    cs = CookingSession("b", bake_recipe(), autopilot="off")
    d = Driver(recipe=bake_recipe())
    d.start()
    at_beat(d)
    cs.runtime.state = d.state  # the engine state as it is on the bake step
    lines = cs.snapshot()["timers"]
    bake = next(t for t in lines if t["id"] == "step:rest")
    assert bake["background"] and bake["state"] == "not_started" and bake["label"] == "Baking"
    assert any(t["id"] == "oven" for t in lines)
    assert cs.snapshot()["step_timer"]["background"] is True
