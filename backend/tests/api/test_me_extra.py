"""Export, delete my data, account deletion file cleanup, marker sheets, voice preferences."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from app.api.main import create_app
from tests.api.conftest import csrf, make_settings, new_client, signup


def _rid(c: TestClient, title: str = "Pancakes") -> str:
    return str(next(r["id"] for r in c.get("/api/recipes").json()["items"] if title in r["title"]))


def _session(c: TestClient, **kw: Any) -> str:
    body = {"recipe_id": _rid(c), "vision": "simulated", "autopilot": "full", "speed": 0, **kw}
    r = c.post("/api/sessions", json=body, headers=csrf(c))
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def test_export_contains_everything_and_only_mine(tmp_path: Path) -> None:
    app = create_app(serve_frontend=False, settings=make_settings(tmp_path, seed=True))
    with new_client(app) as c:
        signup(c, "a@example.com")
        c.post("/api/me/pantry", json={"name": "flour"}, headers=csrf(c))
        c.put(
            "/api/me/container-tags/3",
            json={"marker_id": 3, "ingredient": "sugar"},
            headers=csrf(c),
        )
        sid = _session(c)
        c.post("/api/sessions/" + sid + "/end", headers=csrf(c))
        r = c.get("/api/me/export")
        assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
        z = zipfile.ZipFile(io.BytesIO(r.content))
        names = set(z.namelist())
        assert {"README.txt", "account.json", "settings.json", "pantry.json"} <= names
        assert f"session_logs/{sid}.jsonl" in names
        assert json.loads(z.read("pantry.json")) == [{"name": "flour"}]
        assert json.loads(z.read("container_tags.json"))[0]["marker_id"] == 3
        assert json.loads(z.read("account.json"))["email"] == "a@example.com"
    with new_client(app) as c2:
        signup(c2, "b@example.com")
        z = zipfile.ZipFile(io.BytesIO(c2.get("/api/me/export").content))
        assert json.loads(z.read("pantry.json")) == [] and json.loads(z.read("sessions.json")) == []


def test_delete_my_data_keeps_account_and_shared_recipes(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, seed=True)
    with new_client(create_app(serve_frontend=False, settings=settings)) as c:
        user = signup(c)
        c.post("/api/me/pantry", json={"name": "flour"}, headers=csrf(c))
        c.put("/api/me/settings", json={"units": "us"}, headers=csrf(c))
        sid = _session(c)
        c.post(f"/api/sessions/{sid}/end", headers=csrf(c))
        logs = list((settings.session_log_dir / user["id"]).glob("*.jsonl"))
        assert logs
        before = len(c.get("/api/recipes").json()["items"])
        assert c.post("/api/me/delete-data", headers=csrf(c)).status_code == 204
        assert not any(p.exists() for p in logs)
        assert c.get("/api/me/pantry").json() == []
        assert c.get("/api/sessions").json() == []
        assert c.get("/api/me/settings").json()["units"] == "metric"
        assert c.get("/api/auth/me").status_code == 200
        assert len(c.get("/api/recipes").json()["items"]) == before


def test_delete_account_removes_files(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, seed=True)
    with new_client(create_app(serve_frontend=False, settings=settings)) as c:
        user = signup(c, password="correct horse 1")
        sid = _session(c)
        c.post(f"/api/sessions/{sid}/end", headers=csrf(c))
        folder = settings.session_log_dir / user["id"]
        assert folder.exists()
        r = c.post(
            "/api/auth/delete-account", json={"password": "correct horse 1"}, headers=csrf(c)
        )
        assert r.status_code == 204
        assert not folder.exists()


def test_marker_sheet_pdf(tmp_path: Path) -> None:
    with new_client(create_app(serve_frontend=False, settings=make_settings(tmp_path))) as c:
        signup(c)
        c.put(
            "/api/me/container-tags/7",
            json={"marker_id": 7, "ingredient": "flour"},
            headers=csrf(c),
        )
        r = c.get("/api/markers.pdf")
        assert r.status_code == 200 and r.content.startswith(b"%PDF")
        assert c.get("/api/markers.pdf?ids=1,2&size_mm=40").content.startswith(b"%PDF")
        assert c.get("/api/markers.pdf?ids=99").status_code == 422
        assert c.get("/api/markers.pdf?ids=x").status_code == 422


def test_voice_preferences_reach_the_session(tmp_path: Path) -> None:
    app = create_app(serve_frontend=False, settings=make_settings(tmp_path, seed=True))
    with new_client(app) as c:
        signup(c)
        assert c.get("/api/me/voices").json()[0]["id"] == "en_US-joe-medium"
        c.put("/api/me/settings", json={"voice_speed": 1.2, "verbosity": "terse"}, headers=csrf(c))
        sid = _session(c)
        cs = next(iter(app.state.cooking.sessions.values()))
        assert cs.id == sid
        assert cs.voice_overrides == {
            "voice": "en_US-joe-medium",
            "rate": 1.2,
            "verbosity": "terse",
        }
        assert cs.runtime.state.config.verbosity == "terse"


def test_effective_container_tags(client: TestClient) -> None:
    signup(client)
    eff = client.get("/api/me/container-tags/effective").json()
    assert next(t for t in eff if t["marker_id"] == 1)["source"] == "built-in"
    client.put(
        "/api/me/container-tags/1",
        json={"marker_id": 1, "ingredient": "rye flour", "label": "", "tare_g": None},
        headers=csrf(client),
    )
    eff = client.get("/api/me/container-tags/effective").json()
    one = next(t for t in eff if t["marker_id"] == 1)
    assert one == {
        "marker_id": 1,
        "ingredient": "rye flour",
        "label": "rye flour",
        "source": "yours",
    }
