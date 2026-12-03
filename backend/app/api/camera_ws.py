"""``/ws/camera``: JPEG frames from a browser tab into a ``BrowserStreamSource``.

Protocol: ``docs/camera_protocol.md``. One browser camera at a time is the active source
(``app.state.browser_camera``); a new connection replaces the previous one.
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

router = APIRouter()


def browser_camera(ws: WebSocket) -> BrowserStreamSource:
    """The app's browser camera source (created on first use)."""
    src: BrowserStreamSource | None = getattr(ws.app.state, "browser_camera", None)
    if src is None:
        src = BrowserStreamSource(ws.app.state.clock)
        ws.app.state.browser_camera = src
    return src


def _source_for(ws: WebSocket) -> BrowserStreamSource | None:
    """``?session=<id>``: that cooking session's camera (owner only). Otherwise the app-wide
    source used by the sensors dashboard."""
    sid = ws.query_params.get("session")
    if not sid:
        return browser_camera(ws)
    from app.auth.deps import ACCESS_COOKIE
    from app.auth.tokens import read_access

    uid = read_access(ws.cookies.get(ACCESS_COOKIE) or "", ws.app.state.settings.jwt_secret)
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
    src = _source_for(ws)
    if src is None:
        with contextlib.suppress(Exception):
            await ws.send_text(
                camera_message("error", code="not_found", message="no such session", fatal=True)
            )
            await ws.close(code=4004)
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
