"""FastAPI app: health check, voice WebSocket, and the built frontend (if present)."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from app.api.ws import router as ws_router
from app.events.clock import RealClock
from app.voice.config import VoiceSettings
from app.voice.intent_router import IntentRouter
from app.voice.llm_fallback import ClaudeIntentFallback, credentials_available
from app.voice.pipeline import VoicePipeline
from app.voice.stt.factory import LazySTT
from app.voice.transport import VoiceSessionRegistry

FRONTEND_DIST = Path(__file__).resolve().parents[3] / "frontend" / "dist"


def create_app(
    registry: VoiceSessionRegistry | None = None, serve_frontend: bool = True
) -> FastAPI:
    """Build the app. Tests pass their own registry (fake clock, fake pipeline)."""
    app = FastAPI(title="Sous Chef AI")
    clock = RealClock()
    settings = VoiceSettings.from_env()
    if registry is None:
        stt = LazySTT(settings)  # loaded on first use, shared by sessions (calls serialized)
        use_llm = settings.llm_fallback and credentials_available()
        llm = (
            ClaudeIntentFallback(model=settings.llm_model, timeout_s=settings.llm_timeout_s)
            if use_llm
            else None
        )
        registry = VoiceSessionRegistry(
            clock,
            lambda outbox, _sid: VoicePipeline(
                outbox, clock, settings, stt=stt, router=IntentRouter(llm=llm)
            ),
        )
    app.state.voice_registry = registry

    @app.get("/health")
    def health() -> dict[str, str]:
        """Liveness probe."""
        return {"status": "ok"}

    app.include_router(ws_router)
    if serve_frontend and FRONTEND_DIST.exists():
        app.mount("/", StaticFiles(directory=FRONTEND_DIST, html=True), name="frontend")
    return app


app = create_app()
