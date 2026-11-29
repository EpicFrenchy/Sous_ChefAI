"""B1: auth flows, cookies, CSRF, rate limits, CORS, per-user isolation, migrations."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi import FastAPI
from sqlalchemy import inspect, select, text

from app.api.main import create_app
from app.auth.tokens import make_access
from app.db.engine import make_engine, migrate
from app.db.models import RefreshToken
from tests.api.conftest import csrf, make_settings, new_client, signup


def test_register_sets_secure_cookies(client) -> None:  # type: ignore[no-untyped-def]
    r = client.post(
        "/api/auth/register", json={"email": "A@Example.com", "password": "correct horse 1"}
    )
    assert r.status_code == 201 and r.json()["email"] == "a@example.com"
    raw = r.headers.get_list("set-cookie")
    access = next(c for c in raw if c.startswith("access_token="))
    refresh = next(c for c in raw if c.startswith("refresh_token="))
    csrf_c = next(c for c in raw if c.startswith("csrf_token="))
    for c in (access, refresh):
        assert "HttpOnly" in c and "Secure" in c and "samesite=lax" in c.lower()
    assert "Path=/api/auth" in refresh and "HttpOnly" not in csrf_c
    assert client.get("/api/auth/me").json()["email"] == "a@example.com"


def test_register_rules(client) -> None:  # type: ignore[no-untyped-def]
    assert (
        client.post(
            "/api/auth/register", json={"email": "b@example.com", "password": "short"}
        ).status_code
        == 422
    )
    assert (
        client.post(
            "/api/auth/register", json={"email": "not-an-email", "password": "long enough 123"}
        ).status_code
        == 422
    )
    signup(client, "b@example.com")
    r = client.post(
        "/api/auth/register", json={"email": "B@example.com", "password": "another pass 1"}
    )
    assert r.status_code == 409


def test_login_logout(app: FastAPI) -> None:
    c = new_client(app)
    signup(c)
    c.cookies.clear()
    assert c.get("/api/auth/me").status_code == 401
    assert (
        c.post(
            "/api/auth/login", json={"email": "a@example.com", "password": "wrong password!"}
        ).status_code
        == 401
    )
    assert (
        c.post(
            "/api/auth/login", json={"email": "nobody@example.com", "password": "whatever 123"}
        ).status_code
        == 401
    )
    assert (
        c.post(
            "/api/auth/login", json={"email": "a@example.com", "password": "correct horse 1"}
        ).status_code
        == 200
    )
    assert c.get("/api/auth/me").status_code == 200
    old_refresh = c.cookies.get("refresh_token")
    assert c.post("/api/auth/logout").status_code == 204
    c.cookies.set("refresh_token", old_refresh or "", domain="testserver.local", path="/api/auth")
    c.cookies.set("csrf_token", "t")
    assert c.post("/api/auth/refresh", headers={"x-csrf-token": "t"}).status_code == 401


def test_refresh_rotation_and_reuse_detection(app: FastAPI) -> None:
    c = new_client(app)
    signup(c)
    first = c.cookies.get("refresh_token")
    r = c.post("/api/auth/refresh", headers=csrf(c))
    assert r.status_code == 200
    second = c.cookies.get("refresh_token")
    assert second and second != first
    # Replaying the old token revokes the whole family, including the new one.
    thief = new_client(app)
    thief.cookies.set("refresh_token", first or "", domain="testserver.local", path="/api/auth")
    thief.cookies.set("csrf_token", "t", domain="testserver.local")
    assert thief.post("/api/auth/refresh", headers={"x-csrf-token": "t"}).status_code == 401
    assert c.post("/api/auth/refresh", headers=csrf(c)).status_code == 401


def test_refresh_requires_csrf(client) -> None:  # type: ignore[no-untyped-def]
    signup(client)
    assert client.post("/api/auth/refresh").status_code == 403


def test_expired_access_token_rejected(app: FastAPI) -> None:
    c = new_client(app)
    u = signup(c)
    s = app.state.settings
    old = make_access(u["id"], s.jwt_secret, 60, now=datetime.now(UTC) - timedelta(hours=1))
    assert c.get("/api/auth/me", headers={"authorization": f"Bearer {old}"}).status_code == 401
    forged = make_access(u["id"], "another-secret-" + "y" * 32, 60)
    assert c.get("/api/auth/me", headers={"authorization": f"Bearer {forged}"}).status_code == 401
    good = make_access(u["id"], s.jwt_secret, 60)
    assert c.get("/api/auth/me", headers={"authorization": f"Bearer {good}"}).status_code == 200


def test_expired_refresh_token(app: FastAPI) -> None:
    c = new_client(app)
    signup(c)
    with app.state.db_factory() as db:
        for row in db.scalars(select(RefreshToken)):
            row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        db.commit()
    assert c.post("/api/auth/refresh", headers=csrf(c)).status_code == 401


def test_csrf_on_cookie_authenticated_writes(client) -> None:  # type: ignore[no-untyped-def]
    signup(client)
    assert client.post("/api/me/pantry", json={"name": "flour"}).status_code == 403
    assert (
        client.post("/api/me/pantry", json={"name": "flour"}, headers=csrf(client)).status_code
        == 201
    )


def test_auth_rate_limit(client) -> None:  # type: ignore[no-untyped-def]
    for _ in range(10):
        client.post("/api/auth/login", json={"email": "x@example.com", "password": "nope nope 1"})
    r = client.post("/api/auth/login", json={"email": "x@example.com", "password": "nope nope 1"})
    assert r.status_code == 429 and int(r.headers["retry-after"]) >= 1


def test_cors_locked_to_configured_origins(tmp_path: Path) -> None:
    app = create_app(
        serve_frontend=False,
        settings=make_settings(tmp_path, cors_origins=("https://app.example",)),
    )
    c = new_client(app)
    ok = c.options(
        "/api/auth/me",
        headers={"origin": "https://app.example", "access-control-request-method": "GET"},
    )
    assert ok.headers.get("access-control-allow-origin") == "https://app.example"
    assert ok.headers.get("access-control-allow-credentials") == "true"
    bad = c.options(
        "/api/auth/me",
        headers={"origin": "https://evil.example", "access-control-request-method": "GET"},
    )
    assert "access-control-allow-origin" not in bad.headers


def test_per_user_isolation(app: FastAPI) -> None:
    a, b = new_client(app), new_client(app)
    signup(a, "a@example.com")
    signup(b, "b@example.com")
    pid = a.post("/api/me/pantry", json={"name": "Flour"}, headers=csrf(a)).json()["id"]
    a.put("/api/me/container-tags/3", json={"marker_id": 3, "ingredient": "salt"}, headers=csrf(a))
    rid = a.post(
        "/api/me/recordings", json={"name": "Pancakes", "duration_s": 60}, headers=csrf(a)
    ).json()["id"]
    assert b.get("/api/me/pantry").json() == []
    assert b.get("/api/me/container-tags").json() == []
    assert b.get("/api/me/recordings").json() == []
    assert b.get(f"/api/me/recordings/{rid}").status_code == 404
    assert b.delete(f"/api/me/recordings/{rid}", headers=csrf(b)).status_code == 404
    assert b.delete(f"/api/me/pantry/{pid}", headers=csrf(b)).status_code == 404
    assert b.delete("/api/me/container-tags/3", headers=csrf(b)).status_code == 404
    assert a.get(f"/api/me/recordings/{rid}").status_code == 200
    assert len(a.get("/api/me/pantry").json()) == 1


def test_delete_account_removes_personal_data(app: FastAPI) -> None:
    a = new_client(app)
    signup(a)
    a.post("/api/me/pantry", json={"name": "Flour"}, headers=csrf(a))
    assert (
        a.post("/api/auth/delete-account", json={"password": "wrong"}, headers=csrf(a)).status_code
        == 403
    )
    assert (
        a.post(
            "/api/auth/delete-account", json={"password": "correct horse 1"}, headers=csrf(a)
        ).status_code
        == 204
    )
    with app.state.db_factory() as db:
        assert db.execute(text("select count(*) from user_pantry")).scalar() == 0
        assert db.execute(text("select count(*) from users")).scalar() == 0


def _tables(url: str) -> set[str]:
    eng = make_engine(url)
    migrate(eng)
    migrate(eng)  # idempotent
    names = set(inspect(eng).get_table_names())
    eng.dispose()
    return names


EXPECTED = {
    "users",
    "recipes",
    "recipe_ingredients",
    "recipe_steps",
    "recipe_sources",
    "recipe_reports",
    "user_pantry",
    "user_container_tags",
    "sessions",
    "session_notes",
    "recording_metadata",
    "audit_log",
    "refresh_tokens",
    "recipe_changes",
    "alembic_version",
}


def test_migrations_sqlite(tmp_path: Path) -> None:
    assert _tables(f"sqlite:///{tmp_path / 'm.db'}") >= EXPECTED


@pytest.mark.postgres
def test_migrations_and_auth_on_postgres(pg_url: str, tmp_path: Path) -> None:
    assert _tables(pg_url) >= EXPECTED
    app = create_app(serve_frontend=False, settings=make_settings(tmp_path, database_url=pg_url))
    c = new_client(app)
    signup(c, "pg@example.com")
    assert c.get("/api/auth/me").json()["email"] == "pg@example.com"


def test_settings_round_trip_and_validation(tmp_path: Path) -> None:
    with new_client(create_app(serve_frontend=False, settings=make_settings(tmp_path))) as c:
        signup(c)
        assert c.get("/api/me/settings").json()["recording_storage"] == "local"
        r = c.put(
            "/api/me/settings",
            json={"recording_storage": "cloud", "units": "us", "voice_speed": 1.2},
            headers=csrf(c),
        )
        assert r.status_code == 200, r.text
        got = c.get("/api/me/settings").json()
        assert got["recording_storage"] == "cloud" and got["units"] == "us"
        assert got["verbosity"] == "normal"
        bad = c.put("/api/me/settings", json={"voice_speed": 5}, headers=csrf(c))
        assert bad.status_code == 422
        # Staples live in the same JSON column and survive a settings write.
        c.put("/api/me/staples", json={"staples": ["water"]}, headers=csrf(c))
        c.put("/api/me/settings", json={"units": "metric"}, headers=csrf(c))
        assert c.get("/api/me/staples").json()["staples"] == ["water"]
