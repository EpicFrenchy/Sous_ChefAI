"""``/ws/sensors``: the live sensor dashboard stream (``frontend/sensors.html``).

Query parameters:
- ``mode=sim`` (default, or ``SOUS_CHEF_SENSORS=sim``): the cookie recipe on the simulators,
  ``speed`` times real time (default 4).
- ``mode=live`` (or ``SOUS_CHEF_SENSORS=live``): real sensors. ``SOUS_CHEF_SCALE_PORT`` (serial
  port; auto-detect if unset, ``emulator`` for the firmware emulator), ``SOUS_CHEF_CAMERA``
  (webcam index or path, ``browser`` for ``/ws/camera``, ``none``), ``recipe``.

Messages are described in ``app/dashboard/feed.py``. In live mode the page can send
``{"type": "command", "text": "start" | "done" | ...}``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.dashboard.live import LiveSession
from app.dashboard.sim import SimDashboard
from app.recipes.loader import find_recipe, load_recipe
from app.sensors.emulator import EmulatorPort, FirmwareEmulator
from app.sensors.serial_scale import SerialScale
from app.sensors.sim_scale import SimulatedScale
from app.vision.camera import BrowserStreamSource, CameraSource, WebcamSource

router = APIRouter()


def make_live(ws: WebSocket, recipe_name: str) -> LiveSession:
    """A LiveSession from the environment's device settings."""
    clock = ws.app.state.clock
    port = os.environ.get("SOUS_CHEF_SCALE_PORT")
    if port == "emulator":
        emu = EmulatorPort(FirmwareEmulator(SimulatedScale(seed=1, bowl_g=0.0)), clock)
        scale = SerialScale(clock, emu.device, opener=emu.open, list_ports=emu.ports)
    else:
        scale = SerialScale(clock, port or None)
    cam_env = os.environ.get("SOUS_CHEF_CAMERA", "0")
    camera: CameraSource | None
    if cam_env == "none":
        camera = None
    elif cam_env == "browser":
        camera = ws.app.state.__dict__.get("browser_camera") or BrowserStreamSource(clock)
        ws.app.state.browser_camera = camera
    else:
        camera = WebcamSource(clock, int(cam_env) if cam_env.isdigit() else cam_env)
    return LiveSession(load_recipe(find_recipe(recipe_name)), clock, scale, camera)


@router.websocket("/ws/sensors")
async def sensors_ws(ws: WebSocket) -> None:
    """Stream dashboard snapshots until the session ends or the page closes."""
    await ws.accept()
    q = ws.query_params
    mode = q.get("mode") or os.environ.get("SOUS_CHEF_SENSORS", "sim")

    async def send(msg: dict[str, Any]) -> None:
        await ws.send_text(json.dumps(msg, separators=(",", ":")))

    live: LiveSession | None = None
    closed = False

    async def reader() -> None:
        nonlocal closed
        try:
            while True:
                msg = json.loads(await ws.receive_text())
                if live is not None and msg.get("type") == "command":
                    live.command(str(msg.get("text", "")))
        except (WebSocketDisconnect, RuntimeError, ValueError):
            closed = True

    rd = asyncio.create_task(reader())
    try:
        await send({"type": "hello", "mode": mode})
        if mode == "live":
            live = make_live(ws, q.get("recipe", "chocolate_chip_cookies"))
            await live.run(send, until=lambda: closed)
        else:
            until = float(q["until"]) if q.get("until") else None
            await SimDashboard(speed=float(q.get("speed", "4"))).run(send, until=until)
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        rd.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await rd
        with contextlib.suppress(Exception):
            await ws.close()
