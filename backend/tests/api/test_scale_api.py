"""Scale commands (tare, calibrate, info) through the firmware emulator."""

from __future__ import annotations

from pathlib import Path

from app.api.main import create_app
from tests.api.conftest import csrf, make_settings, new_client, signup


def test_tare_calibrate_info_in_simulation(tmp_path: Path) -> None:
    with new_client(create_app(serve_frontend=False, settings=make_settings(tmp_path))) as c:
        signup(c)
        r = c.post("/api/scale/command", json={"command": "tare", "sim": True}, headers=csrf(c))
        assert r.status_code == 200, r.text
        assert r.json()["ok"] and r.json()["simulated"] and r.json()["message"] == "Scale zeroed."
        r = c.post(
            "/api/scale/command", json={"command": "calibrate", "sim": True}, headers=csrf(c)
        )
        assert r.status_code == 422
        r = c.post(
            "/api/scale/command",
            json={"command": "calibrate", "grams": 500, "sim": True},
            headers=csrf(c),
        )
        body = r.json()
        assert body["ok"] and body["message"] == "Calibration saved.", body
        r = c.post("/api/scale/command", json={"command": "info", "sim": True}, headers=csrf(c))
        assert r.json()["ok"], r.json()


def test_needs_sign_in(tmp_path: Path) -> None:
    with new_client(create_app(serve_frontend=False, settings=make_settings(tmp_path))) as c:
        assert c.post("/api/scale/command", json={"command": "tare", "sim": True}).status_code in (
            401,
            403,
        )
