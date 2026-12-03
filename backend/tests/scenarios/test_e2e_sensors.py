"""H8 end-to-end: the full cookie recipe on simulators only, through sensor fusion; and, if
recorded fixtures exist, a session driven by a recorded tagged-container video plus a recorded
scale log."""

from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path

import pytest

from app.engine.config import EngineConfig
from app.events.clock import RealClock
from app.fusion.rederive import rederive
from app.recipes.loader import find_recipe, load_recipe
from app.scenarios.dsl import load_scenario
from app.scenarios.runner import run_scenario
from app.storage.replay import replay
from app.storage.session_log import SessionLogWriter, parse_log

ROOT = Path(__file__).resolve().parents[3]
E2E = ROOT / "data" / "fixtures" / "e2e"


def test_full_cookie_recipe_through_fusion() -> None:
    sc = load_scenario(ROOT / "data" / "scenarios" / "16_cookies_end_to_end.yaml")
    buf = io.StringIO()
    w = SessionLogWriter(
        buf, load_recipe(find_recipe(sc.recipe)), EngineConfig(vision_mode="simulated")
    )
    res = run_scenario(sc, w, signals=True)
    assert res.passed, res.failures
    assert any(item.action.type == "end_session" for item in res.trace)  # ran to completion
    log = parse_log(buf.getvalue())
    names = {n for _, _, n, _ in log.signals}
    assert {"scale_raw", "scale_filtered", "marker_frame", "markers", "mixing"} <= names
    assert replay(log).identical
    rd = rederive(log)
    assert rd.ok and len(rd.logged) >= 10


@pytest.mark.skipif(
    not (E2E / "session.json").exists(),
    reason=(
        "no recorded hardware fixtures: add data/fixtures/e2e/session.json "
        '{"recipe": ..., "video": "containers.mp4", "scale": "scale.jsonl", '
        '"commands": [[seconds, "start"], ...], "expect_steps": [...]} to run this test '
        "(record with `python -m app.sensors.cli monitor --record` and a webcam recording)"
    ),
)
def test_recorded_video_and_scale_log() -> None:  # pragma: no cover - needs recordings
    from app.dashboard.live import LiveSession
    from app.sensors.source import RecordedScaleSource
    from app.vision.camera import VideoFileSource

    meta = json.loads((E2E / "session.json").read_text())
    clock = RealClock()
    session = LiveSession(
        load_recipe(find_recipe(meta["recipe"])),
        clock,
        RecordedScaleSource(E2E / meta["scale"], clock),
        VideoFileSource(E2E / meta["video"], clock),
    )
    start = clock.monotonic()

    async def drive() -> None:
        for at, text in meta.get("commands", []):
            await asyncio.sleep(max(0.0, at - (clock.monotonic() - start)))
            session.command(text)

    async def go() -> None:
        cmd = asyncio.create_task(drive())
        await session.run(until=lambda: clock.monotonic() - start > meta.get("duration_s", 120))
        cmd.cancel()

    asyncio.run(go())
    reached = [s["text"] for s in session.feed.speech]
    for step in meta["expect_steps"]:
        assert step in str(reached) or session.runtime.state.step.id == step
