"""The built app shell is served for client-side routes; real 404s stay 404s."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.api import main

pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")


def test_client_routes_get_index(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<div id=root></div>")
    (dist / "debug.html").write_text("debug")
    monkeypatch.setattr(main, "FRONTEND_DIST", dist)
    from app.config import Settings

    app = main.create_app(settings=Settings(database_url=f"sqlite:///{tmp_path}/a.db", seed=False))
    with TestClient(app) as c:
        assert c.get("/settings").text == "<div id=root></div>"
        assert c.get("/record/overview/abc").status_code == 200
        assert c.get("/debug.html").text == "debug"
        assert c.get("/missing.js").status_code == 404
        assert c.get("/api/nope").status_code == 404
