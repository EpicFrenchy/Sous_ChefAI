"""An empty table must never confirm an ingredient (docs/detection_diagnosis.md).

Milestone 0 reproduced four causes (A-D); these tests now assert the fixed behaviour:

- the real detector reports nothing on an empty table (it never did);
- A+B: a session started with the setup screen's defaults is a *real camera* session, the
  browser's frames reach the tag detector through ``/ws/camera``, and an empty table produces
  no confirmation;
- C: an untagged ingredient waits for an explicit confirmation instead of pouring;
- D: a lost camera plus "continue" (or the Next button's "done") confirms nothing.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import cv2
import pytest

from app.domain.events import (
    CameraLost,
    EventBase,
    IngredientConfirmed,
    Intent,
    TargetReached,
    WrongIngredientShown,
)
from app.engine.state import WeightPhase
from app.events.clock import FakeClock
from app.vision.camera import VideoFileSource
from app.vision.camera_protocol import CAMERA_PROTOCOL_VERSION, encode_camera_frame
from app.vision.markers import ContainerRecognizer, ContainerRegistry
from app.vision.pipeline import VisionPipeline
from app.vision.synthetic import empty_table_video, write_video
from tests.api.conftest import csrf, make_settings, new_client, signup
from tests.engine_helpers import Driver, phase, said

RECORDING = Path(__file__).resolve().parents[1] / "fixtures" / "empty_table_with_hands.webm"


def empty_table_file(tmp_path: Path) -> Path:
    """Your recording if present, else a synthetic wood table with hands and a white box."""
    if RECORDING.exists():
        return RECORDING
    return Path(write_video(empty_table_video(seconds=6, fps=10), str(tmp_path / "empty.avi")))


def test_real_detector_on_an_empty_table_produces_nothing(tmp_path: Path) -> None:
    """Frames → VideoFileSource → VisionPipeline → ContainerRecognizer: zero ingredient events,
    even while an ingredient is expected."""
    rec = ContainerRecognizer(ContainerRegistry.from_file())
    rec.expect(11, "granulated sugar")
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
    assert [e for e in events if isinstance(e, IngredientConfirmed | WrongIngredientShown)] == []
    assert rec.last_detections == [] and rec.candidate is None


def ws_cookie(c) -> dict[str, str]:  # type: ignore[no-untyped-def]
    return {"cookie": f"access_token={c.cookies.get('access_token')}"}


def test_default_session_streams_the_camera_and_confirms_nothing(tmp_path: Path) -> None:
    """A+B: the setup screen's defaults start a real-camera session; the empty-table frames
    reach the detector over /ws/camera, and nothing is confirmed."""
    from app.api.main import create_app

    s = make_settings(tmp_path, seed=True)
    frames = empty_table_video(seconds=4, fps=10)
    with new_client(create_app(serve_frontend=False, settings=s)) as c:
        signup(c)
        rid = next(
            r["id"] for r in c.get("/api/recipes").json()["items"] if "Pancakes" in r["title"]
        )
        body = {"recipe_id": rid, "scale": True, "camera": True, "voice": False, "readout": "off"}
        sid = c.post("/api/sessions", json=body, headers=csrf(c)).json()["id"]
        cs = c.app.state.cooking.get(sid, c.get("/api/auth/me").json()["id"])  # type: ignore[attr-defined]
        assert cs.config.vision_mode == "real" and cs.sim is None
        # Step 1 (melt butter) is confirmed by voice; step 2 waits for the flour's tag.
        c.post(f"/api/sessions/{sid}/command", json={"text": "done"}, headers=csrf(c))
        time.sleep(0.5)
        assert cs.snapshot()["expected"]["ingredient"] == "all-purpose flour"
        with c.websocket_connect(f"/ws/camera?session={sid}", headers=ws_cookie(c)) as ws:
            hello = {
                "type": "hello",
                "protocol": CAMERA_PROTOCOL_VERSION,
                "width": 640,
                "height": 480,
                "fps": 10,
            }
            ws.send_text(json.dumps(hello))
            assert json.loads(ws.receive_text())["type"] == "welcome"
            for i, f in enumerate(frames):
                ok, jpg = cv2.imencode(".jpg", f)
                assert ok
                ws.send_bytes(encode_camera_frame(i, i * 100.0, jpg.tobytes()))
                time.sleep(0.1)
            snap = cs.snapshot()
        assert snap["detection"]["state"] == "looking"
        received = cs.live.camera.received
        processed = cs.live.recognizer.frames
        c.post(f"/api/sessions/{sid}/end", headers=csrf(c))
        log = next(s.session_log_dir.rglob(f"{sid}.jsonl"))
        types = [json.loads(x).get("event", {}).get("type") for x in log.read_text().splitlines()]
    print(f"frames sent {len(frames)}, received {received}, through the detector {processed}")
    assert received >= len(frames) - 2 and processed >= 10
    assert snap["vision_mode"] == "real" and snap["camera_simulated"] is False
    assert "ingredient_confirmed" not in types and "wrong_ingredient_shown" not in types


def test_untagged_ingredient_is_not_poured_without_confirmation() -> None:
    """C: sugar has no tag in the test recipe. It waits; "done" doesn't confirm it; only an
    explicit "this is sugar" does (allowed because there is no tag)."""
    d = Driver()
    d.start()
    d.send(IngredientConfirmed(marker_id=1, ingredient="flour", evidence="camera"))
    d.send(TargetReached(grams=120, target_grams=120))
    assert d.state.step.id == "sugar"
    assert d.state.weight_phase is WeightPhase.AWAIT_CONTAINER
    assert any("has no tag" in x for x in said(d.last))
    d.at(d.t + 2).voice(Intent.DONE)
    assert d.state.weight_phase is WeightPhase.AWAIT_CONTAINER
    d.at(d.t + 2).voice(Intent.OVERRIDE_CONTAINER, slot="sugar")
    assert phase(d) is WeightPhase.POURING


@pytest.mark.parametrize("intent", [Intent.CONTINUE, Intent.DONE])
def test_lost_camera_plus_continue_is_not_a_confirmation(intent: Intent) -> None:
    """D: camera lost, then "continue" or Next ("done"): still waiting for the tag."""
    d = Driver()
    d.start()
    d.send(CameraLost(source="vision"))
    d.at(d.t + 2).voice(intent)
    assert d.state.weight_phase is WeightPhase.AWAIT_CONTAINER
    assert any("tag to the camera" in x for x in said(d.last))
