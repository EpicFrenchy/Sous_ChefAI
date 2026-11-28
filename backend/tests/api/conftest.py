"""App fixtures with a temporary database. Clients use https://testserver so Secure cookies
behave as in production."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.main import create_app
from app.config import Settings
from tests.pg import postgres_url


def make_settings(tmp: Path, **kw: Any) -> Settings:
    base: dict[str, Any] = dict(
        database_url=f"sqlite:///{tmp / 'test.db'}",
        jwt_secret="test-secret-" + "x" * 32,
        seed=False,
        session_log_dir=tmp / "logs",
        upload_dir=tmp / "uploads",
    )
    base.update(kw)
    return Settings(**base)


@pytest.fixture
def app(tmp_path: Path) -> FastAPI:
    return create_app(serve_frontend=False, settings=make_settings(tmp_path))


def new_client(app: FastAPI) -> TestClient:
    return TestClient(app, base_url="https://testserver")


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return new_client(app)


def signup(
    c: TestClient, email: str = "a@example.com", password: str = "correct horse 1"
) -> dict[str, Any]:
    r = c.post("/api/auth/register", json={"email": email, "password": password})
    assert r.status_code == 201, r.text
    return dict(r.json())


def csrf(c: TestClient) -> dict[str, str]:
    """The CSRF header for unsafe requests (double-submit)."""
    return {"x-csrf-token": c.cookies.get("csrf_token") or ""}


@pytest.fixture(scope="session")
def pg_url() -> Iterator[str]:
    with postgres_url() as url:
        if url is None:
            pytest.skip("no PostgreSQL available (set TEST_POSTGRES_URL or install postgresql)")
        yield url
