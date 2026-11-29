"""FastAPI WebSocket endpoint for voice: ``/ws/voice``. Protocol: docs/voice_protocol.md."""

from __future__ import annotations

import asyncio
import contextlib

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.voice.transport import VoiceConnectionHandler, VoiceSessionRegistry, dumps, keepalive_loop

router = APIRouter()


def get_registry(ws: WebSocket) -> VoiceSessionRegistry:
    """The app's session registry (set in app.api.main)."""
    reg: VoiceSessionRegistry = ws.app.state.voice_registry
    return reg


@router.websocket("/ws/voice")
async def voice_ws(ws: WebSocket) -> None:
    """One browser tab's voice connection."""
    await ws.accept()
    registry = get_registry(ws)
    options = dict(ws.query_params)
    options.pop("_user", None)
    settings = getattr(ws.app.state, "settings", None)
    if settings is not None:
        from app.auth.deps import ACCESS_COOKIE
        from app.auth.tokens import read_access

        options["_user"] = (
            read_access(ws.cookies.get(ACCESS_COOKIE) or "", settings.jwt_secret) or ""
        )
    check = getattr(ws.app.state, "recipe_check", None)
    if check is not None and "recipe" in options and not check(options["recipe"]):
        await ws.send_text(
            dumps(
                {
                    "type": "error",
                    "code": "unknown_recipe",
                    "message": options["recipe"],
                    "fatal": True,
                }
            )
        )
        await ws.close(code=4000)
        return

    async def send_json(msg: dict[str, object]) -> None:
        await ws.send_text(dumps(msg))

    async def send_bytes(data: bytes) -> None:
        await ws.send_bytes(data)

    handler = VoiceConnectionHandler(registry, send_json, send_bytes, options)

    async def close() -> None:
        with contextlib.suppress(Exception):
            await ws.close(code=1001)

    ka = asyncio.create_task(keepalive_loop(handler, close))
    try:
        while True:
            msg = await ws.receive()
            if msg["type"] == "websocket.disconnect":
                break
            if msg.get("bytes") is not None:
                ok = await handler.on_bytes(msg["bytes"])
            elif msg.get("text") is not None:
                ok = await handler.on_text(msg["text"])
            else:
                continue
            if not ok:
                await ws.close(code=4000)
                break
    except WebSocketDisconnect:
        pass
    finally:
        ka.cancel()
        handler.detach()
        await registry.expire()
