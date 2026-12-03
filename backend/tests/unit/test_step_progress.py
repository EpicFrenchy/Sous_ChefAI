"""Bugfix 7 M2: progress counts unique steps, one path forward, the review has one row per step.

- ``advance`` is the only way forward; it records the step as completed or skipped, by id.
- Repeat changes nothing; going back reopens the step gone back to.
- Sensor completion events carry the step that armed them; another step drops them.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path

from app.cooking.session import CookingSession
from app.domain.actions import LogNote, ShowStep
from app.domain.events import Intent, MixingDoneEvent, TargetReached
from app.engine.state import Status
from app.fusion.hub import SensorFusion
from app.notes.metrics import compute_metrics
from app.notes.narrative import template_narrative
from app.recipes.loader import find_recipe, load_recipe
from app.sensors.weight_tracker import WeightTracker
from app.storage.session_log import read_log
from app.voice.intents import to_command
from tests.engine_helpers import Driver, of_type


def codes(acts: Sequence[object]) -> list[str]:
    return [a.code for a in acts if isinstance(a, LogNote)]


def test_skip_back_and_repeat_keep_progress_by_unique_id() -> None:
    d = Driver()
    d.start()
    first = d.state.step.id
    acts = d.at(d.t + 2).voice(Intent.SKIP)
    assert "step_skipped" in codes(acts) and d.state.skipped_steps == {first}
    second = d.state.step.id
    before = (d.state.completed_steps, d.state.skipped_steps, d.state.step_index)
    acts = d.at(d.t + 2).voice(Intent.REPEAT)
    assert not of_type(acts, ShowStep) and not codes(acts)
    assert (d.state.completed_steps, d.state.skipped_steps, d.state.step_index) == before
    acts = d.at(d.t + 2).voice(Intent.BACK)
    assert "step_uncompleted" in codes(acts) and d.state.step.id == first
    assert first not in d.state.skipped_steps | d.state.completed_steps
    d.at(d.t + 2).voice(Intent.SKIP)
    d.at(d.t + 2).voice(Intent.SKIP)
    assert d.state.skipped_steps == {first, second}  # each once, however often entered
    assert d.state.step_index == 2


def test_a_pour_event_for_a_step_already_left_is_dropped() -> None:
    d = Driver()
    d.start()
    flour = d.state.step.id
    d.at(d.t + 2).voice(Intent.SKIP)
    now = d.state.step.id
    acts = d.at(d.t + 1).send(TargetReached(grams=120, target_grams=120, step_id=flour))
    assert "event_wrong_step" in codes(acts) and d.state.step.id == now
    acts = d.at(d.t + 1).send(MixingDoneEvent(step_id=flour))
    assert "event_wrong_step" in codes(acts) and d.state.step.id == now


def test_the_fusion_hub_stamps_completion_events_with_the_step_that_armed_them() -> None:
    got: list[object] = []
    hub = SensorFusion(got.append, tracker=WeightTracker())
    hub.on_action(0.0, ShowStep(step_id="sugar", order=2, total_steps=5, instruction_text="x"))
    hub._post(TargetReached(grams=1, target_grams=1))
    hub._post(MixingDoneEvent())
    assert [getattr(e, "step_id", None) for e in got] == ["sugar", "sugar"]


async def _cookies_with_a_back(out: Path) -> None:
    cs = CookingSession(
        "m2",
        load_recipe(find_recipe("chocolate_chip_cookies")),
        autopilot="full",
        speed=0,
        fast_timers=True,
        log_path=out,
    )
    await cs.start()
    went_back = False
    while not cs.ended:
        st = cs.runtime.state
        if st.status is Status.RUNNING and st.step.id == "rack" and not went_back:
            went_back = True
            cs.post_event(to_command("last step"))
        await asyncio.sleep(0)
    await cs.stop()


def test_cookies_with_a_back_on_the_last_step_is_18_of_18_each_step_once(tmp_path: Path) -> None:
    out = tmp_path / "run.jsonl"
    asyncio.run(_cookies_with_a_back(out))
    m = compute_metrics(read_log(out))
    assert (m["steps_completed"], m["steps_total"], m["skips"]) == (18, 18, 0)
    rows = m["steps"]
    assert [r["step_id"] for r in rows] == [s.id for s in read_log(out).recipe.steps]
    assert all(r["status"] == "completed" for r in rows)
    cool = next(r for r in rows if r["step_id"] == "cool")
    assert cool["visits"] == 2  # the back is one row with two visits, not a repeated step 17
    bake = next(r for r in rows if r["step_id"] == "bake")
    # The timer ran 9 minutes, the check, then 2 more: measured, not copied from the plan.
    assert bake["timer_s"] is not None and 655 <= bake["timer_s"] <= 665
    assert "finishing 18 of 18 steps." in template_narrative(m).summary


def test_review_rows_show_skipped_and_not_reached_steps(tmp_path: Path) -> None:
    async def go() -> None:
        cs = CookingSession(
            "m2b", load_recipe(find_recipe("test_mini")), autopilot="off", log_path=tmp_path / "l"
        )
        await cs.start()
        await asyncio.sleep(0.05)
        cs.post_event(to_command("skip"))
        await asyncio.sleep(0.05)
        await cs.stop()

    asyncio.run(go())
    m = compute_metrics(read_log(tmp_path / "l"))
    status = [r["status"] for r in m["steps"]]
    assert status[0] == "skipped" and status[1] == "unfinished"
    assert set(status[2:]) == {"not_reached"} and m["skips"] == 1 and m["steps_completed"] == 0
    assert "1 skipped" in template_narrative(m).summary
