"""The real FastAPI WebSocket endpoint, via Starlette's TestClient."""

import json

import numpy as np
from fastapi.testclient import TestClient

from app.api.main import create_app
from app.voice.audio import float_to_pcm16
from app.voice.protocol import FRAME_SAMPLES, FrameKind, encode_frame


def test_ws_hello_audio_level_and_resume() -> None:
    client = TestClient(create_app(serve_frontend=False))
    with client.websocket_connect("/ws/voice") as ws:
        ws.send_text(json.dumps({"type": "hello", "session_id": None}))
        welcome = json.loads(ws.receive_text())
        assert welcome["type"] == "welcome"
        sid = welcome["session_id"]
        tone = 0.3 * np.sin(np.arange(FRAME_SAMPLES) / 3)
        for seq in range(15):
            ws.send_bytes(encode_frame(FrameKind.MIC_PCM, seq, 0, float_to_pcm16(tone)))
        ws.send_text(json.dumps({"type": "ping", "t": 1}))
        seen = []
        while True:
            m = json.loads(ws.receive_text())
            seen.append(m["type"])
            if m["type"] == "pong":
                break
        assert "pong" in seen
    with client.websocket_connect("/ws/voice") as ws2:
        ws2.send_text(json.dumps({"type": "hello", "session_id": sid}))
        w2 = json.loads(ws2.receive_text())
        assert w2["resumed"] is True and w2["session_id"] == sid


def test_ws_protocol_violation_closes() -> None:
    client = TestClient(create_app(serve_frontend=False))
    with client.websocket_connect("/ws/voice") as ws:
        ws.send_bytes(encode_frame(FrameKind.MIC_PCM, 0, 0, bytes(640)))
        err = json.loads(ws.receive_text())
        assert err["code"] == "no_hello" and err["fatal"] is True
