"""``/ws/camera``: JPEG frames from a browser tab into a ``BrowserStreamSource``.

Protocol: ``docs/camera_protocol.md``. One browser camera at a time is the active source
(``app.state.browser_camera``); a new connection replaces the previous one. ``?session=<id>``
feeds that cooking session's detector; ``?purpose=test`` is the camera test page: each frame is
analysed on this connection only and the tags found are sent back (``detections`` messages).
"""

from __future__ import annotations

import asyncio
import contextlib

from fastapi import APIRouter, WebSocket

from app.vision.camera import BrowserStreamSource
from app.vision.camera_protocol import (
    CAMERA_PROTOCOL_VERSION,
    MAX_FRAME_BYTES,
    CameraProtocolError,
    camera_message,
    clamp_fps,
    decode_camera_frame,
    parse_camera_hello,
)
from app.vision.camera_test import CameraTester
from app.vision.markers import Container, ContainerRegistry

router = APIRouter()
TEST_FPS = 8.0  # the camera test page's rate: enough to judge, light on a small server


def browser_camera(ws: WebSocket) -> BrowserStreamSource:
    """The app's browser camera source (created on first use)."""
    src: BrowserStreamSource | None = getattr(ws.app.state, "browser_camera", None)
    if src is None:
        src = BrowserStreamSource(ws.app.state.clock)
        ws.app.state.browser_camera = src
    return src


def _user_id(ws: WebSocket) -> str | None:
    from app.auth.deps import ACCESS_COOKIE
    from app.auth.tokens import read_access

    return read_access(ws.cookies.get(ACCESS_COOKIE) or "", ws.app.state.settings.jwt_secret)


def _user_registry(ws: WebSocket, uid: str) -> ContainerRegistry:
    """data/containers.json overridden by the user's own tags (as in cooking sessions)."""
    from sqlalchemy import select

    from app.db.models import ContainerTag

    reg = ContainerRegistry.from_file()
    with ws.app.state.db_factory() as db:
        for t in db.scalars(select(ContainerTag).where(ContainerTag.user_id == uid)):
            reg.containers[t.marker_id] = Container(
                t.marker_id, t.ingredient, t.label or t.ingredient
            )
    return reg


async def _close(ws: WebSocket, code: str, message: str, close_code: int) -> None:
    with contextlib.suppress(Exception):
        await ws.send_text(camera_message("error", code=code, message=message, fatal=True))
        await ws.close(code=close_code)


async def _test_page(ws: WebSocket, uid: str, hello_fps: float) -> None:
    """The camera test page: analyse the newest frame, send back what was found.

    Frames that arrive while one is being analysed replace each other (only the newest waits),
    so a slow server lowers the analysed rate instead of building a queue."""
    tester = CameraTester(await asyncio.to_thread(_user_registry, ws, uid), ws.app.state.clock)
    fps = clamp_fps(min(hello_fps, TEST_FPS))
    await ws.send_text(
        camera_message(
            "welcome", protocol=CAMERA_PROTOCOL_VERSION, fps=fps, max_bytes=MAX_FRAME_BYTES
        )
    )
    pending: list[tuple[bytes, int]] = []
    wake = asyncio.Event()
    closed = False

    async def worker() -> None:
        while not closed:
            await wake.wait()
            wake.clear()
            while pending:
                jpeg, seq = pending.pop()
                result = await asyncio.to_thread(tester.analyse, jpeg, seq)
                with contextlib.suppress(Exception):
                    await ws.send_text(camera_message("detections", **result))

    task = asyncio.create_task(worker())
    try:
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                break
            data = msg.get("bytes")
            if data is None:
                continue
            try:
                f = decode_camera_frame(data)
            except CameraProtocolError as e:
                await ws.send_text(
                    camera_message("error", code="bad_frame", message=str(e), fatal=False)
                )
                continue
            if pending:
                tester.dropped += 1
                pending.clear()
            pending.append((f.jpeg, f.seq))
            wake.set()
    finally:
        closed = True
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


def _source_for(ws: WebSocket) -> BrowserStreamSource | None:
    """``?session=<id>``: that cooking session's camera (owner only). Otherwise the app-wide
    source used by the sensors dashboard."""
    sid = ws.query_params.get("session")
    if not sid:
        return browser_camera(ws)
    uid = _user_id(ws)
    cs = ws.app.state.cooking.get(sid, uid) if uid else None
    cam = getattr(getattr(cs, "live", None), "camera", None)
    return cam if isinstance(cam, BrowserStreamSource) else None


@router.websocket("/ws/camera")
async def camera_ws(ws: WebSocket) -> None:
    """One browser tab's camera stream."""
    await ws.accept()
    try:
        hello = parse_camera_hello(await ws.receive_text())
    except (CameraProtocolError, KeyError, RuntimeError) as e:
        with contextlib.suppress(Exception):
            await ws.send_text(
                camera_message("error", code="bad_hello", message=str(e), fatal=True)
            )
            await ws.close(code=4000)
        return
    if ws.query_params.get("purpose") == "test":
        uid = _user_id(ws)
        if not uid:
            await _close(ws, "unauthorized", "sign in to test the camera", 4001)
            return
        await _test_page(ws, uid, hello.fps)
        return
    src = _source_for(ws)
    if src is None:
        await _close(ws, "not_found", "no such session", 4004)
        return
    loop = asyncio.get_running_loop()
    sends: set[asyncio.Task[None]] = set()

    def on_fps(fps: float) -> None:
        t = loop.create_task(ws.send_text(camera_message("rate", fps=clamp_fps(fps))))
        sends.add(t)
        t.add_done_callback(sends.discard)

    src.on_fps = on_fps
    await ws.send_text(
        camera_message(
            "welcome",
            protocol=CAMERA_PROTOCOL_VERSION,
            fps=clamp_fps(min(hello.fps, src.fps)),
            max_bytes=MAX_FRAME_BYTES,
        )
    )
    try:
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                break
            data = msg.get("bytes")
            if data is None:
                continue  # text after hello: ignored (reserved)
            try:
                f = decode_camera_frame(data)
            except CameraProtocolError as e:
                await ws.send_text(
                    camera_message("error", code="bad_frame", message=str(e), fatal=False)
                )
                continue
            src.push(f.jpeg, f.seq)
    finally:
        if src.on_fps is on_fps:
            src.on_fps = None
