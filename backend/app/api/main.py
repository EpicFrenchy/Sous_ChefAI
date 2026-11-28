"""FastAPI app: health check, voice WebSocket, and the built frontend (if present)."""

from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.api.camera_ws import router as camera_router
from app.api.sensors_ws import router as sensors_router
from app.api.ws import router as ws_router
from app.events.clock import RealClock
from app.recipes.loader import find_recipe, load_recipe
from app.voice.config import VoiceSettings
from app.voice.llm_fallback import ClaudeIntentFallback, credentials_available
from app.voice.session import VoiceSession
from app.voice.stt.factory import LazySTT
from app.voice.transport import Outbox, VoiceSessionRegistry
from app.voice.tts.factory import make_tts

FRONTEND_DIST = Path(__file__).resolve().parents[3] / "frontend" / "dist"
DEFAULT_RECIPE = "chocolate_chip_cookies"


def _recipe_exists(name: str) -> bool:
    try:
        find_recipe(name)
    except FileNotFoundError:
        return False
    return True


def create_app(
    registry: VoiceSessionRegistry | None = None, serve_frontend: bool = True
) -> FastAPI:
    """Build the app. Tests pass their own registry (fake clock, fake pipeline)."""
    app = FastAPI(title="Sous Chef AI")
    clock = RealClock()
    settings = VoiceSettings.from_env()
    if registry is None:
        stt = LazySTT(settings)  # loaded on first use, shared by sessions (calls serialized)
        tts = make_tts(settings)  # models load lazily on first synthesis
        use_llm = settings.llm_fallback and credentials_available()
        llm = (
            ClaudeIntentFallback(model=settings.llm_model, timeout_s=settings.llm_timeout_s)
            if use_llm
            else None
        )
        log_dir = Path(os.environ["SESSION_LOG_DIR"]) if os.environ.get("SESSION_LOG_DIR") else None
        rec_dir = Path(os.environ.get("SESSION_RECORDING_DIR", "sessions/recordings"))

        def factory(outbox: Outbox, sid: str, options: dict[str, str]) -> VoiceSession:
            recipe = load_recipe(find_recipe(options.get("recipe", DEFAULT_RECIPE)))
            return VoiceSession(
                outbox, sid, recipe, clock, stt, tts, settings, llm=llm,
                log_dir=log_dir, recording_dir=rec_dir,
            )  # fmt: skip

        registry = VoiceSessionRegistry(clock, factory)
    app.state.voice_registry = registry
    app.state.recipe_check = _recipe_exists
    app.state.clock = clock

    @app.get("/health")
    def health() -> dict[str, str]:
        """Liveness probe."""
        return {"status": "ok"}

    app.include_router(ws_router)
    app.include_router(camera_router)
    app.include_router(sensors_router)
    if serve_frontend and FRONTEND_DIST.exists():
        app.mount("/", StaticFiles(directory=FRONTEND_DIST, html=True), name="frontend")
    return app


app = create_app()
