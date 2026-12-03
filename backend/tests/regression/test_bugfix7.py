"""Bugfix report 7 (docs/bugfix_report_7.md): one failing test per observed problem, written
before the fixes. Each is ``xfail(strict=True)`` until the milestone that fixes it removes the
marker, so a fix that doesn't really fix it (or fixes it by accident) is noticed.

The user's own session log was not available; ``cookies_symptoms.jsonl`` reproduces the run
(``scripts/make_bugfix7_fixture.py``): Chocolate Chip Cookies, simulated with the setup screen's
defaults, all 18 steps, "how much time is left" on the creaming step, "last step" on step 18.
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest

from app.api.routes.sessions import StartIn
from app.cooking.session import CookingSession
from app.domain.actions import ShowStep
from app.domain.conditions import TimerElapsed
from app.domain.events import Intent, TimerFired
from app.domain.recipe import Recipe
from app.engine.state import TimerPhase
from app.notes.metrics import compute_metrics
from app.recipes.loader import find_recipe, load_recipe
from app.storage.session_log import read_log
from app.voice.intent_router import IntentRouter
from tests.engine_helpers import Driver, said
from tests.unit.test_step_timers import at_beat, beat_recipe

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "bugfix7" / "cookies_symptoms.jsonl"


def test_fixture_is_the_recorded_run() -> None:
    """The reproduction is a real engine log (it replayed identically with the engine that
    recorded it, commit e2e5c17; the fixed engine now answers differently, so it diverges by
    design). The review metrics read it as a log, without re-running the engine."""
    log = read_log(FIXTURE)
    assert log.recipe.id == "chocolate_chip_cookies" and len(log.recipe.steps) == 18
    shows = [a.step_id for acts in log.actions for a in acts if isinstance(a, ShowStep)]
    assert shows.count("cool") == 2 and shows.count("rack") == 2  # the re-entry


# --- 1. "finishing 20 of 18 steps" ---------------------------------------------------------
@pytest.mark.xfail(strict=True, reason="M2: progress counts ShowStep actions, not unique steps")
def test_progress_never_exceeds_the_total() -> None:
    m = compute_metrics(read_log(FIXTURE))
    assert m["steps_completed"] <= m["steps_total"] == 18
    assert m["steps_completed"] == 18


# --- 2. step 17 twice, "actual" equal to the plan --------------------------------------------
@pytest.mark.xfail(strict=True, reason="M2: one review row per visit, not per step")
def test_review_lists_each_step_once() -> None:
    rows = compute_metrics(read_log(FIXTURE))["steps"]
    ids = [r["step_id"] for r in rows]
    assert len(ids) == len(set(ids)) == 18


def test_a_late_timer_fired_does_not_reenter_a_step() -> None:
    """Hypothesis (d) ruled out: a stray TimerFired for the previous step's timer is ignored;
    the re-entry in the fixture comes from a BACK command ("last step")."""
    d = Driver(recipe=beat_recipe(seconds=30))
    d.start()
    at_beat(d)
    d.at(d.t + 1).voice(Intent.START)
    d.at(d.t + 30).send(TimerFired(timer_id="step:rest"))
    assert d.state.step.id == "serve"
    d.at(d.t + 1).send(TimerFired(timer_id="step:rest"))
    assert d.state.step.id == "serve" and d.state.status.value == "running"


# --- 3. the bake timer finished after about 2 seconds --------------------------------------
def _ten_minute_recipe() -> Recipe:
    d = load_recipe(find_recipe("test_mini")).model_dump(mode="json")
    rest = next(s for s in d["steps"] if s["id"] == "rest")
    rest["completion"] = {"kind": "timer_elapsed", "seconds": 600, "label": "Baking"}
    rest["order"] = 1
    d["steps"] = [rest]
    return Recipe.model_validate(d)


def test_a_ten_minute_timer_takes_ten_minutes_with_the_default_session_settings() -> None:
    """A session started as the setup screen starts it: 2 s of wall time is 2 s of timer."""
    body = StartIn(recipe_id="x", vision="simulated")

    async def go() -> float:
        cs = CookingSession(
            "t", _ten_minute_recipe(), speed=body.speed, fast_timers=body.fast_timers
        )
        await cs.start()
        await asyncio.sleep(0.3)
        cs.command("start")
        t0 = time.monotonic()
        while time.monotonic() - t0 < 2.0:
            await asyncio.sleep(0.05)
        st = cs.snapshot()["step_timer"]
        await cs.stop()
        assert cs.runtime.state.timer_phase is TimerPhase.RUNNING
        return float(st["remaining_s"])

    assert asyncio.run(go()) >= 595


def test_bake_range_keeps_both_ends() -> None:
    bake = next(
        s for s in load_recipe(find_recipe("chocolate_chip_cookies")).steps if s.id == "bake"
    )
    assert isinstance(bake.completion, TimerElapsed)
    assert (bake.completion.seconds, bake.completion.max_seconds) == (540, 660)


# --- 4. "how much time is left?" ------------------------------------------------------------
@pytest.mark.xfail(strict=True, reason="M3: the router drops it while the assistant speaks")
async def test_time_left_while_the_assistant_speaks_is_answered() -> None:
    res = await IntentRouter().route("how much time is left", 0.9, 10.0, assistant_speaking=True)
    assert res.accepted and res.events[0].intent is Intent.TIME_LEFT  # type: ignore[attr-defined]


@pytest.mark.xfail(strict=True, reason="M3: a not-started step timer is not mentioned")
def test_time_left_mentions_a_step_timer_that_has_not_started() -> None:
    d = Driver(recipe=beat_recipe())
    d.start()
    at_beat(d)
    answer = said(d.at(d.t + 1).voice(Intent.TIME_LEFT))[0]
    assert "has not started" in answer and "Say start when you begin" in answer


@pytest.mark.xfail(strict=True, reason="M3: 'done' on a running timer answers with time left")
def test_done_with_most_of_the_timer_left_asks_once() -> None:
    d = Driver(recipe=beat_recipe())
    d.start()
    at_beat(d)
    d.at(d.t + 1).voice(Intent.START)
    first = said(d.at(d.t + 10).voice(Intent.DONE))
    assert first and first[0].startswith("There are still")
    assert d.state.step.id == "rest"
    d.at(d.t + 2).voice(Intent.DONE)
    assert d.state.step.id == "serve"
