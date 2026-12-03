"""FastAPI app: health check, voice WebSocket, and the built frontend (if present)."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import Response
from starlette.types import Scope

from app.api.camera_ws import router as camera_router
from app.api.routes.admin import router as admin_router
from app.api.routes.me_data import router as me_router
from app.api.routes.me_extra import router as me_extra_router
from app.api.routes.recipes import router as recipes_router
from app.api.routes.recipes_import import router as import_router
from app.api.routes.recipes_read import router as recipes_read_router
from app.api.routes.scale import router as scale_router
from app.api.routes.sessions import router as sessions_router
from app.api.sensors_ws import router as sensors_router
from app.api.ws import router as ws_router
from app.auth.ratelimit import RateLimiter
from app.auth.routes import router as auth_router
from app.config import APP_NAME, Settings
from app.cooking.session import SessionRegistry
from app.db.engine import make_engine, migrate, session_factory
from app.events.clock import RealClock
from app.recipes.loader import find_recipe, load_recipe
from app.recipes.store import refresh_seeded, seed
from app.voice.config import VoiceSettings
from app.voice.llm_fallback import ClaudeIntentFallback, credentials_available
from app.voice.readiness import voice_status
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


log = logging.getLogger("app")


class SPAStaticFiles(StaticFiles):
    """Static files, with the app shell (``index.html``) for client routes such as ``/settings``."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        """Serve the file, or ``index.html`` for an unknown path without an extension."""
        try:
            return await super().get_response(path, scope)
        except StarletteHTTPException as e:
            last = path.rsplit("/", 1)[-1]
            if e.status_code != 404 or "." in last or path.startswith(("api", "ws")):
                raise
            return await super().get_response("index.html", scope)


def create_app(
    registry: VoiceSessionRegistry | None = None,
    serve_frontend: bool = True,
    settings: Settings | None = None,
) -> FastAPI:
    """Build the app. Tests pass their own registry (fake clock, fake pipeline) and settings
    (a temporary database)."""
    settings = settings or Settings.from_env()
    app = FastAPI(title=APP_NAME)
    app.state.settings = settings
    engine = make_engine(settings.database_url)
    migrate(engine)
    app.state.db_engine = engine
    app.state.db_factory = session_factory(engine)
    if settings.seed:
        with app.state.db_factory() as db:
            if not seed(db):
                refresh_seeded(db)  # an existing database gets corrected built-in recipes
    app.state.limiter = RateLimiter()
    app.state.cooking = SessionRegistry()
    app.router.on_shutdown.append(app.state.cooking.stop_all)
    app.state.bg_tasks = set()
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors_origins),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["content-type", "x-csrf-token", "if-none-match"],
        expose_headers=["etag"],
    )
    clock = RealClock()
    voice_settings = VoiceSettings.from_env()
    app.state.voice_settings = voice_settings
    if registry is None:
        for part, c in voice_status(voice_settings).items():
            if not c["ok"]:
                log.warning("voice %s unavailable: %s %s", part, c["detail"], c["fix"])
        stt = LazySTT(voice_settings)  # loaded on first use, shared by sessions (calls serialized)
        tts = make_tts(voice_settings)  # models load lazily on first synthesis
        use_llm = voice_settings.llm_fallback and credentials_available()
        llm = (
            ClaudeIntentFallback(
                model=voice_settings.llm_model, timeout_s=voice_settings.llm_timeout_s
            )
            if use_llm
            else None
        )
        log_dir = Path(os.environ["SESSION_LOG_DIR"]) if os.environ.get("SESSION_LOG_DIR") else None
        rec_dir = Path(os.environ.get("SESSION_RECORDING_DIR", "sessions/recordings"))

        def factory(outbox: Outbox, sid: str, options: dict[str, str]) -> VoiceSession:
            cook_id = options.get("cook_session")
            if cook_id:
                cs = app.state.cooking.get(cook_id, options.get("_user", ""))
                if cs is not None:
                    # Voice joins the cooking session's engine: one session for voice + sensors.
                    return VoiceSession(
                        outbox,
                        sid,
                        cs.recipe,
                        clock,
                        stt,
                        tts,
                        voice_settings.model_copy(update=cs.voice_overrides),
                        llm=llm,
                        runtime=cs.runtime,
                        post_event=cs.post_event,
                        on_heard=cs.on_heard,
                        on_routed=cs.on_voice_routed,
                    )
            recipe = load_recipe(find_recipe(options.get("recipe", DEFAULT_RECIPE)))
            return VoiceSession(
                outbox, sid, recipe, clock, stt, tts, voice_settings, llm=llm,
                log_dir=log_dir, recording_dir=rec_dir,
            )  # fmt: skip

        registry = VoiceSessionRegistry(clock, factory)
    app.state.voice_registry = registry
    app.state.recipe_check = _recipe_exists
    app.state.clock = clock

    @app.get("/api/voice/status")
    def voice_ready() -> dict[str, Any]:
        """Whether speech recognition and the assistant's voice can work on this server (model
        files / API keys; nothing is loaded). The browser's audio check starts here."""
        return voice_status(voice_settings)

    @app.get("/health")
    def health() -> dict[str, str]:
        """Liveness probe."""
        return {"status": "ok"}

    app.include_router(auth_router)
    app.include_router(me_router)
    app.include_router(import_router)
    app.include_router(recipes_router)
    app.include_router(recipes_read_router)
    app.include_router(admin_router)
    app.include_router(sessions_router)
    app.include_router(scale_router)
    app.include_router(me_extra_router)
    app.include_router(ws_router)
    app.include_router(camera_router)
    app.include_router(sensors_router)
    if serve_frontend and FRONTEND_DIST.exists():
        app.mount("/", SPAStaticFiles(directory=FRONTEND_DIST, html=True), name="frontend")
    return app


app = create_app()
