"""Milestone 0: reproduce "an ingredient is confirmed while the camera sees an empty table".

See docs/detection_diagnosis.md. The real detector is fine (first test). The bug is in how
the product wires it: the three ``xfail(strict=True)`` tests reproduce causes A, C and D and
must start passing (and lose the marker) in Milestone 1.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest

from app.domain.events import CameraLost, ContainerPresented, EventBase, Intent, WrongContainer
from app.engine.state import WeightPhase
from app.events.clock import FakeClock
from app.vision.camera import VideoFileSource
from app.vision.markers import ContainerRecognizer, ContainerRegistry
from app.vision.pipeline import VisionPipeline
from app.vision.synthetic import empty_table_video, write_video
from tests.api.conftest import csrf, make_settings, new_client, signup
from tests.engine_helpers import Driver

RECORDING = Path(__file__).resolve().parents[1] / "fixtures" / "empty_table_with_hands.webm"


def empty_table_file(tmp_path: Path) -> Path:
    """Your recording if present, else a synthetic wood table with hands and a white box."""
    if RECORDING.exists():
        return RECORDING
    return Path(write_video(empty_table_video(seconds=6, fps=10), str(tmp_path / "empty.avi")))


def test_real_detector_on_an_empty_table_produces_nothing(tmp_path: Path) -> None:
    """Frames → VideoFileSource → VisionPipeline → ContainerRecognizer: zero ingredient events."""
    rec = ContainerRecognizer(ContainerRegistry.from_file())
    events: list[EventBase] = []
    clock = FakeClock()

    async def go() -> VisionPipeline:
        pipe = VisionPipeline(
            VideoFileSource(empty_table_file(tmp_path), fps=10), clock, [rec], post=events.append
        )
        await pipe.run(sequential=True)
        return pipe

    t0 = time.perf_counter()
    pipe = asyncio.run(go())
    wall = time.perf_counter() - t0
    frames = pipe.stats.frames
    print(f"frames reaching the detector: {frames} in {wall:.2f} s ({frames / wall:.0f} fps)")
    assert frames >= 50
    assert [e for e in events if isinstance(e, ContainerPresented | WrongContainer)] == []
    assert rec.last_detections == []


@pytest.mark.xfail(
    strict=True, reason="cause A: simulated autopilot confirms containers (M1 fixes)"
)
def test_default_session_confirms_nothing_without_a_marker(tmp_path: Path) -> None:
    """A session started with the setup screen's defaults must not confirm an ingredient that
    no camera has seen. Today the default is simulated, and its autopilot shows the expected
    container to a simulated camera one second after the engine asks."""
    from app.api.main import create_app

    s = make_settings(tmp_path, seed=True)
    with new_client(create_app(serve_frontend=False, settings=s)) as c:
        signup(c)
        rid = next(
            r["id"] for r in c.get("/api/recipes").json()["items"] if "Cookies" in r["title"]
        )
        # What Setup.tsx sends when you just press Start (speed raised to keep the test short).
        body = {
            "recipe_id": rid,
            "mode": "sim",
            "scale": True,
            "camera": True,
            "voice": False,
            "speed": 20,
        }
        sid = c.post("/api/sessions", json=body, headers=csrf(c)).json()["id"]
        for _ in range(2):
            time.sleep(1.5)
            c.post(f"/api/sessions/{sid}/command", json={"text": "next"}, headers=csrf(c))
        time.sleep(3)
        c.post(f"/api/sessions/{sid}/end", headers=csrf(c))
        log = next(s.session_log_dir.rglob(f"{sid}.jsonl"))
        types = [json.loads(x).get("event", {}).get("type") for x in log.read_text().splitlines()]
    assert "container_presented" not in types


@pytest.mark.xfail(strict=True, reason="cause C: untagged ingredients skip the check (M1 fixes)")
def test_untagged_ingredient_is_not_poured_without_confirmation() -> None:
    d = Driver()
    d.start()
    d.send(ContainerPresented(tag_id=1, label="flour"))
    from app.domain.events import TargetReached

    d.send(TargetReached(grams=120, target_grams=120))
    assert d.state.step.id == "sugar"  # sugar has no tag in the test recipe
    assert d.state.weight_phase is not WeightPhase.POURING


@pytest.mark.xfail(strict=True, reason="cause D: camera lost + 'continue' confirms (M1 fixes)")
def test_lost_camera_plus_continue_is_not_a_confirmation() -> None:
    d = Driver()
    d.start()
    d.send(CameraLost(source="vision"))
    d.at(d.t + 2).voice(Intent.CONTINUE)
    assert d.state.weight_phase is WeightPhase.AWAIT_CONTAINER
