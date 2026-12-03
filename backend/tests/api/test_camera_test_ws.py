"""``/ws/camera?purpose=test``: the camera test page gets back what the detector found."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import cv2
import pytest
from starlette.websockets import WebSocketDisconnect

from app.vision.camera_protocol import CAMERA_PROTOCOL_VERSION, encode_camera_frame
from app.vision.synthetic import empty_table_video, held_container_video
from tests.api.conftest import csrf, make_settings, new_client, signup

HELLO = {"type": "hello", "protocol": CAMERA_PROTOCOL_VERSION, "width": 640, "height": 480}


def _frame(seq: int, img: Any) -> bytes:
    ok, jpg = cv2.imencode(".jpg", img)
    assert ok
    return encode_camera_frame(seq, seq * 100.0, jpg.tobytes())


def _detections(ws: Any) -> dict[str, Any]:
    while True:
        m: dict[str, Any] = json.loads(ws.receive_text())
        if m["type"] == "detections":
            return m


def test_tags_empty_table_and_user_registry(tmp_path: Path) -> None:
    from app.api.main import create_app

    with new_client(create_app(serve_frontend=False, settings=make_settings(tmp_path))) as c:
        signup(c)
        # The user's own tag overrides data/containers.json for marker 1.
        r = c.put(
            "/api/me/container-tags/1",
            json={"marker_id": 1, "ingredient": "rye flour", "label": "", "tare_g": None},
            headers=csrf(c),
        )
        assert r.status_code == 200, r.text
        cookie = {"cookie": f"access_token={c.cookies.get('access_token')}"}
        with c.websocket_connect("/ws/camera?purpose=test", headers=cookie) as ws:
            ws.send_text(json.dumps({**HELLO, "fps": 30}))
            welcome = json.loads(ws.receive_text())
            assert welcome["type"] == "welcome" and welcome["fps"] <= 8
            # An empty table with hands and glare: nothing at all.
            ws.send_bytes(_frame(0, empty_table_video(seconds=1, fps=10)[5]))
            m = _detections(ws)
            assert m["markers"] == [] and m["frame_size"] == [640, 480]
            assert set(m["quality"]) >= {"brightness", "glare", "dark"}
            # A held flour container: its tag, outlined, with the user's ingredient.
            frames = held_container_video(1, seconds=1.5, start=0.0)
            ws.send_bytes(_frame(1, frames[-1]))
            m = _detections(ws)
            assert [x["id"] for x in m["markers"]] == [1]
            assert m["markers"][0]["ingredient"] == "rye flour"
            assert len(m["markers"][0]["corners"]) == 4


def test_needs_sign_in(tmp_path: Path) -> None:
    from app.api.main import create_app

    app = create_app(serve_frontend=False, settings=make_settings(tmp_path))
    with new_client(app) as c, c.websocket_connect("/ws/camera?purpose=test") as ws:
        ws.send_text(json.dumps({**HELLO, "fps": 10}))
        m = json.loads(ws.receive_text())
        assert m["type"] == "error" and m["code"] == "unauthorized"
        with pytest.raises(WebSocketDisconnect):
            ws.receive_text()
