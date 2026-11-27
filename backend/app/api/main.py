"""Minimal FastAPI app. The real session API arrives with the frontend."""

from fastapi import FastAPI

app = FastAPI(title="Sous Chef AI")


@app.get("/health")
def health() -> dict[str, str]:
    """Liveness probe."""
    return {"status": "ok"}
