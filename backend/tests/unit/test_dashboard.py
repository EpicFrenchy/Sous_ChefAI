"""H8: dashboard feed, simulated and live sessions, /ws/sensors."""

from __future__ import annotations

import asyncio
import base64
import json
from typing import Any

from fastapi.testclient import TestClient

from app.api.main import create_app
from app.dashboard.feed import DashboardFeed
from app.dashboard.live import LiveSession
from app.dashboard.sim import SimDashboard
from app.domain.actions import ShowStep, Speak, SpeechPriority
from app.events.clock import RealClock
from app.recipes.loader import find_recipe, load_recipe
from app.sensors.emulator import EmulatorPort, FirmwareEmulator
from app.sensors.serial_scale import SerialScale
from app.sensors.sim_scale import SimulatedScale
from app.sensors.weight_tracker import TrackerParams
from app.vision.camera import ArraySource
from app.vision.synthetic import held_container_video


def test_feed_snapshot_drains_series() -> None:
    f = DashboardFeed()
    f.on_signal(0.1, "scale_raw", {"g": 400.0})
    f.on_signal(0.2, "scale_filtered", {"filtered": 400.0, "net": 0.0, "target": 120.0})
    f.on_signal(0.3, "mixing", {"uniformity": 0.3, "flow": 1.2, "plateau": False})
    f.on_signal(0.4, "scale_status", {"connected": False})
    f.on_action(0.5, Speak(text="Hello", priority=SpeechPriority.INSTRUCTION))
    f.on_action(0.5, ShowStep(step_id="a", order=1, total_steps=2, instruction_text="Do it"))
    s = f.snapshot(1.0, None)
    assert s["weight"]["raw_g"] == 400.0 and s["weight"]["connected"] is False
    assert s["series"]["weight"] == [[0.2, 400.0, 0.0]] and s["series"]["mixing"] == [
        [0.3, 0.3, 1.2]
    ]
    assert s["speech"][0]["text"] == "Hello"
    assert f.snapshot(2.0, None)["series"] == {"weight": [], "mixing": []}
    assert f.preview() is None


async def test_sim_dashboard_streams() -> None:
    msgs: list[dict[str, Any]] = []

    async def send(m: dict[str, Any]) -> None:
        msgs.append(m)

    dash = SimDashboard(speed=0)
    await dash.run(send, until=30)
    kinds = {m["type"] for m in msgs}
    assert kinds == {"snapshot", "preview", "ended"}
    snaps = [m for m in msgs if m["type"] == "snapshot"]
    assert len(snaps) >= 100  # 5 Hz of sim time
    assert any(s["weight"].get("target") for s in snaps)  # a pour with a target
    assert any(s["markers"].get("presented") is not None for s in snaps)
    assert snaps[-1]["engine"]["step"] >= 4
    jpeg = base64.b64decode(next(m for m in msgs if m["type"] == "preview")["jpeg"])
    assert jpeg[:2] == b"\xff\xd8"


async def test_live_session_with_emulated_scale_and_camera() -> None:
    """The hardware path end to end, with the firmware emulator and synthetic camera frames."""
    clock = RealClock()
    sim = SimulatedScale(seed=3, bowl_g=0.0, noise_g=0.1)
    port = EmulatorPort(FirmwareEmulator(sim), clock, rate_hz=50)
    scale = SerialScale(
        clock,
        port.device,
        opener=port.open,
        list_ports=port.ports,
        heartbeat_s=0.05,
        handshake_s=0.5,
    )
    frames = held_container_video(1, seconds=3.0, start=0.2)
    session = LiveSession(
        load_recipe(find_recipe("test_mini")),
        clock,
        scale,
        ArraySource(frames, fps=10, clock=clock, delay_s=0.5),
        tracker_params=TrackerParams(),
        preview_every_s=0.2,
    )
    poured = False
    msgs: list[dict[str, Any]] = []

    async def send(m: dict[str, Any]) -> None:
        nonlocal poured
        msgs.append(m)
        st = session.runtime.state
        if not poured and st.weight_phase is not None and st.weight_phase.value == "pouring":
            poured = True
            sim.pour(clock.monotonic() + 0.3, 120, rate=400)

    start = clock.monotonic()

    def until() -> bool:
        return session.runtime.state.step.id == "sugar" or clock.monotonic() - start > 12

    await asyncio.wait_for(session.run(send, snapshot_hz=20, until=until), 20)
    assert session.runtime.state.step.id == "sugar", [s["text"] for s in session.feed.speech]
    texts = [s["text"] for s in session.feed.speech]
    assert any("Got the all-purpose flour" in t for t in texts)
    assert any(t.startswith("Stop.") for t in texts)
    assert any(m["type"] == "preview" for m in msgs)


def test_ws_sensors_sim_mode() -> None:
    client = TestClient(create_app(serve_frontend=False))
    with client.websocket_connect("/ws/sensors?mode=sim&speed=0&until=8") as ws:
        assert json.loads(ws.receive_text()) == {"type": "hello", "mode": "sim"}
        seen = set()
        while True:
            m = json.loads(ws.receive_text())
            seen.add(m["type"])
            if m["type"] == "ended":
                break
    assert {"snapshot", "preview"} <= seen
