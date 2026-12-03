"""The add-ingredient step end to end, in a real-camera session with the simulated scale.

Frames go over ``/ws/camera`` into the tag detector, exactly as the live screen sends them:
an empty table first (nothing happens: no confirmation, and the simulated scale doesn't pour),
then the flour container with its tag (confirmed), then the simulated scale pours, the engine
says "Stop." when the weight is in tolerance and stable, and the next step starts.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

import cv2

from app.domain.events import (
    BowlLifted,
    BowlReplaced,
    IngredientConfirmed,
    IngredientLost,
    Intent,
    Overshoot,
    PourProgress,
    TargetReached,
)
from app.engine.state import WeightPhase
from app.vision.camera_protocol import CAMERA_PROTOCOL_VERSION, encode_camera_frame
from app.vision.synthetic import empty_table_video, held_container_video
from tests.api.conftest import csrf, make_settings, new_client, signup
from tests.engine_helpers import Driver, phase, said


def _stream(ws: Any, frames: list[Any], seq0: int) -> int:
    for i, f in enumerate(frames):
        ok, jpg = cv2.imencode(".jpg", f)
        assert ok
        ws.send_bytes(encode_camera_frame(seq0 + i, (seq0 + i) * 100.0, jpg.tobytes()))
        time.sleep(0.1)
    return seq0 + len(frames)


def test_flour_step_real_camera_and_simulated_scale(tmp_path: Path) -> None:
    from app.api.main import create_app

    s = make_settings(tmp_path, seed=True)
    with new_client(create_app(serve_frontend=False, settings=s)) as c:
        signup(c)
        rid = next(
            r["id"] for r in c.get("/api/recipes").json()["items"] if "Pancakes" in r["title"]
        )
        sid = c.post(
            "/api/sessions",
            json={"recipe_id": rid, "voice": False, "readout": "off"},
            headers=csrf(c),
        ).json()["id"]
        uid = c.get("/api/auth/me").json()["id"]
        cs = c.app.state.cooking.get(sid, uid)  # type: ignore[attr-defined]
        assert cs.live.sim_scale is not None  # no USB scale here: the simulated one
        c.post(f"/api/sessions/{sid}/command", json={"text": "done"}, headers=csrf(c))
        cookie = {"cookie": f"access_token={c.cookies.get('access_token')}"}
        with c.websocket_connect(f"/ws/camera?session={sid}", headers=cookie) as ws:
            hello = {"type": "hello", "protocol": CAMERA_PROTOCOL_VERSION}
            ws.send_text(json.dumps({**hello, "width": 640, "height": 480, "fps": 10}))
            assert json.loads(ws.receive_text())["type"] == "welcome"
            seq = _stream(ws, empty_table_video(seconds=2, fps=10), 0)
            snap = cs.snapshot()
            assert snap["detection"]["state"] == "looking"
            assert snap["engine"]["weight_phase"] == "await_container"
            assert (snap["weight"].get("net") or 0) < 5  # the simulated scale did not pour
            seq = _stream(ws, held_container_video(1, seconds=2.5, start=0.2), seq)
            # Keep the camera alive (an empty table) while the simulated scale pours.
            done = threading.Event()

            def keep_alive() -> None:
                frames = empty_table_video(seconds=1, fps=10)
                n = seq
                while not done.is_set():
                    n = _stream(ws, frames[:2], n)

            th = threading.Thread(target=keep_alive, daemon=True)
            th.start()
            deadline = time.time() + 30
            while time.time() < deadline and cs.runtime.state.step.id == "flour":
                time.sleep(0.2)
            done.set()
            th.join(5)
        state = cs.runtime.state
        said_ = [x.text for x in cs.captions if x.who == "assistant"]
        c.post(f"/api/sessions/{sid}/end", headers=csrf(c))
        log = next(s.session_log_dir.rglob(f"{sid}.jsonl"))
        events = [json.loads(x).get("event", {}) for x in log.read_text().splitlines()]
    flour_announce = next(x for x in said_ if "Pour the all-purpose flour." in x)
    assert flour_announce.startswith("Put the bowl on the scale.")  # the first weighed step
    assert "One and a half cups, about 180 grams." in flour_announce
    i_got = next(i for i, x in enumerate(said_) if "all-purpose flour. Start pouring." in x)
    i_stop = next(i for i, x in enumerate(said_) if x.startswith("Stop."))
    assert said_.index(flour_announce) < i_got < i_stop
    assert state.step.id == "baking_powder"
    conf = [e for e in events if e.get("type") == "ingredient_confirmed"]
    assert len(conf) == 1 and conf[0]["evidence"] == "camera" and conf[0]["marker_id"] == 1
    reached = [e for e in events if e.get("type") == "target_reached"]
    assert reached and conf[0]["ts_mono"] < reached[0]["ts_mono"]


# --- the pour's edge cases (pure engine) -------------------------------------------------


def _pouring_flour() -> Driver:
    d = Driver()
    d.start()
    d.send(IngredientConfirmed(marker_id=1, ingredient="flour", evidence="camera"))
    assert phase(d) is WeightPhase.POURING
    return d


def test_announcement_and_pour_wording() -> None:
    d = Driver()
    acts = d.start()
    assert said(acts)[0] == "Put the bowl on the scale. Pour the flour. One cup, about 120 grams."
    acts = d.send(IngredientConfirmed(marker_id=1, ingredient="flour", evidence="camera"))
    assert said(acts) == ["Got the flour. Start pouring."]


def test_overshoot_then_close_enough_moves_on() -> None:
    d = _pouring_flour()
    acts = d.send(Overshoot(grams=135, target_grams=120))
    assert "15 grams over" in said(acts)[0]
    d.at(d.t + 1).voice(Intent.CLOSE_ENOUGH)
    assert d.state.step.id == "sugar"


def test_bowl_lifted_and_replaced_mid_pour() -> None:
    d = _pouring_flour()
    d.send(PourProgress(grams=60, target_grams=120))
    lifted = said(d.send(BowlLifted()))
    assert lifted and "bowl" in lifted[0].lower()
    back = said(d.send(BowlReplaced(grams=60)))
    assert back and "60" in back[0]
    assert phase(d) is WeightPhase.POURING
    d.send(TargetReached(grams=120, target_grams=120))
    assert d.state.step.id == "sugar"


def test_container_removed_mid_pour_changes_nothing() -> None:
    d = _pouring_flour()
    assert said(d.send(IngredientLost(marker_id=1))) == []
    assert phase(d) is WeightPhase.POURING
    d.send(TargetReached(grams=120, target_grams=120))
    assert d.state.step.id == "sugar"
