"""B5: cooking sessions (sim), live websocket, voice on the same engine, reduced capabilities,
logs and timeline, notes (metrics + fact-checked narrative), signed uploads, isolation."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api.main import create_app
from app.cooking.session import Capabilities, CookingSession
from app.db.models import Recipe as RecipeRow
from app.db.models import User
from app.notes.metrics import compute_metrics
from app.notes.narrative import Narrative, Tip, template_narrative, validate, write_narrative
from app.recipes.canonical import canonicalize
from app.recipes.loader import find_recipe, load_recipe
from app.recipes.store import commit_recipe
from app.storage.session_log import read_log
from app.voice.config import VoiceSettings
from app.voice.protocol import TextInput
from app.voice.session import VoiceSession
from app.voice.stt.base import FakeSTT
from app.voice.transport import Outbox
from app.voice.tts.base import FakeTTS
from tests.api.conftest import csrf, make_settings, new_client, signup

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def app(tmp_path: Path) -> FastAPI:
    a = create_app(serve_frontend=False, settings=make_settings(tmp_path, seed=True))
    with a.state.db_factory() as db:  # a short recipe for fast end-to-end sessions
        commit_recipe(
            db, load_recipe(find_recipe("test_mini")), canonicalize("Test Batter"), user_id=None
        )
        db.commit()
    return a


def recipe_id(app: FastAPI, key: str = "test_batter") -> str:
    with app.state.db_factory() as db:
        rid = db.scalar(select(RecipeRow.id).where(RecipeRow.canonical_key == key))
        assert rid
        return str(rid)


def wait_for(fn: Any, timeout: float = 60.0) -> Any:
    deadline = time.time() + timeout
    while time.time() < deadline:
        v = fn()
        if v:
            return v
        time.sleep(0.05)
    raise AssertionError("timed out")


def ws_cookie(c: TestClient) -> dict[str, str]:
    """The test client's WebSocket doesn't send Secure cookies; browsers do over wss."""
    return {"cookie": f"access_token={c.cookies.get('access_token')}"}


def start(c: TestClient, rid: str, **kw: Any) -> dict[str, Any]:
    # The read-out has its own tests (test_readout_api); these start at step 1.
    body = {
        "recipe_id": rid,
        "vision": "simulated",
        "autopilot": "full",
        "speed": 0,
        "readout": "off",
        **kw,
    }
    r = c.post("/api/sessions", json=body, headers=csrf(c))
    assert r.status_code == 201, r.text
    return dict(r.json())


def test_full_simulated_session_with_live_socket(app: FastAPI) -> None:
    with TestClient(app, base_url="https://testserver") as c:
        signup(c)
        s = start(c, recipe_id(app), speed=20)
        with c.websocket_connect(f"/ws/cook/{s['id']}", headers=ws_cookie(c)) as ws:
            first = json.loads(ws.receive_text())
            assert first["type"] == "snapshot" and first["simulated"] and first["steps"]
            seen: dict[str, Any] = {"weights": False, "detections": False, "captions": False}
            while True:
                m = json.loads(ws.receive_text())
                if m["type"] == "ended":
                    break
                if m["type"] != "snapshot":
                    continue
                seen["weights"] |= m["weight"].get("target") is not None
                seen["detections"] |= bool(m["detections"])
                seen["captions"] |= any(cap["who"] == "assistant" for cap in m["captions"])
            assert all(seen.values()), seen
        end = c.post(f"/api/sessions/{s['id']}/end", headers=csrf(c)).json()
        assert end["status"] == "completed"
        log = c.get(f"/api/sessions/{s['id']}/log")
        assert log.status_code == 200 and log.text.startswith('{"config"')
        tl = c.get(f"/api/sessions/{s['id']}/timeline").json()["markers"]
        assert [m for m in tl if m["kind"] == "step"] and [m for m in tl if m["kind"] == "timer"]


def test_buttons_drive_the_engine(app: FastAPI) -> None:
    with TestClient(app, base_url="https://testserver") as c:
        signup(c)
        s = start(c, recipe_id(app), autopilot="off", speed=50)
        sid = s["id"]
        cs = app.state.cooking.sessions[sid]
        wait_for(lambda: cs.runtime.state.status.value == "running")
        # Step 1 waits for the flour's tag: Next ("done") must not confirm it.
        assert (
            c.post(
                f"/api/sessions/{sid}/command", json={"text": "next"}, headers=csrf(c)
            ).status_code
            == 204
        )
        wait_for(lambda: any("tag to the camera" in cap.text for cap in cs.captions))
        assert cs.runtime.state.step_index == 0
        assert any(cap.who == "you" and "next" in cap.text for cap in cs.captions)
        c.post(f"/api/sessions/{sid}/command", json={"text": "skip"}, headers=csrf(c))
        wait_for(lambda: cs.runtime.state.step_index >= 1)
        c.post(f"/api/sessions/{sid}/command", json={"text": "pause"}, headers=csrf(c))
        wait_for(lambda: cs.runtime.state.hold == "paused")
        assert c.post(f"/api/sessions/{sid}/end", headers=csrf(c)).json()["status"] == "abandoned"


def test_reduced_capabilities_fall_back_to_voice(app: FastAPI) -> None:
    with TestClient(app, base_url="https://testserver") as c:
        signup(c)
        s = start(c, recipe_id(app), scale=False, camera=False)
        cs = app.state.cooking.sessions[s["id"]]
        wait_for(lambda: cs.ended, 120)
        said = " ".join(cap.text for cap in cs.captions if cap.who == "assistant")
        assert "scale isn't connected" in said or "lost the scale" in said
        assert "camera" in said
        assert cs.end_reason == "completed"


def test_session_isolation(app: FastAPI) -> None:
    with TestClient(app, base_url="https://testserver") as a:
        signup(a, "a@example.com")
        s = start(a, recipe_id(app))
        b = new_client(app)
        signup(b, "b@example.com")
        for path in (
            f"/api/sessions/{s['id']}",
            f"/api/sessions/{s['id']}/log",
            f"/api/sessions/{s['id']}/timeline",
        ):
            assert b.get(path).status_code == 404
        assert (
            b.post(
                f"/api/sessions/{s['id']}/command", json={"text": "next"}, headers=csrf(b)
            ).status_code
            == 404
        )
        assert b.get("/api/sessions").json() == []
        with b.websocket_connect(f"/ws/cook/{s['id']}", headers=ws_cookie(b)) as ws:
            assert json.loads(ws.receive_text())["code"] == "not_found"


def test_notes_metrics_and_narrative(app: FastAPI) -> None:
    with TestClient(app, base_url="https://testserver") as c:
        signup(c)
        s = start(c, recipe_id(app))
        cs = app.state.cooking.sessions[s["id"]]
        wait_for(lambda: cs.ended, 120)
        c.post(f"/api/sessions/{s['id']}/end", headers=csrf(c))
        assert c.post(f"/api/sessions/{s['id']}/notes", headers=csrf(c)).status_code == 202
        notes = wait_for(
            lambda: (n := c.get(f"/api/sessions/{s['id']}/notes").json())["status"] == "ready" and n
        )
        m = notes["metrics"]
        assert m["steps_completed"] == m["steps_total"] == 8 and m["total_s"] > 0
        assert notes["narrative"]["source"] == "template" and notes["narrative"]["summary"]
        assert not validate(Narrative(**notes["narrative"]), m)


def test_metrics_from_golden_logs() -> None:
    m = compute_metrics(read_log(ROOT / "data" / "golden" / "16_cookies_end_to_end.jsonl"))
    assert m["recipe"] == "Chocolate Chip Cookies" and m["steps_total"] == 18
    assert m["mixing_s"] > 0 and len(m["steps"]) == m["steps_completed"]
    assert (
        compute_metrics(read_log(ROOT / "data" / "golden" / "03_overshoot.jsonl"))["overshoots"]
        >= 1
    )
    w = compute_metrics(read_log(ROOT / "data" / "golden" / "02_wrong_container.jsonl"))
    assert w["wrong_container"] >= 1


def test_narrative_rejects_invented_facts() -> None:
    m = compute_metrics(read_log(ROOT / "data" / "golden" / "16_cookies_end_to_end.jsonl"))
    lie = Narrative(
        summary="You burned 3 trays in 99 minutes.",
        tips=[Tip(text="Use less salt.", metric_keys=["salt_g"])],
    )
    assert len(validate(lie, m)) >= 2
    assert not validate(template_narrative(m), m)

    class Fake:
        def __init__(self, out: Narrative) -> None:
            self.out = out
            self.beta = SimpleNamespace(messages=self)
            self.prompt = ""

        async def parse(self, **kw: Any) -> Any:
            self.prompt = kw["messages"][0]["content"]
            return SimpleNamespace(stop_reason="end_turn", parsed_output=self.out)

    fooled = asyncio.run(write_narrative(m, Fake(lie)))
    assert fooled.source == "template"  # rejected, fell back
    good = Narrative(
        summary=f"You finished {m['steps_completed']} steps.",
        tips=[Tip(text="Nice pacing.", metric_keys=["steps"])],
    )
    fake = Fake(good)
    out = asyncio.run(write_narrative(m, fake))
    assert out.source == "llm" and "METRICS" in fake.prompt


def test_signed_uploads_only_when_opted_in(app: FastAPI) -> None:
    c = new_client(app)
    u = signup(c)
    rid = c.post(
        "/api/me/recordings", json={"name": "Pie", "duration_s": 5}, headers=csrf(c)
    ).json()["id"]
    assert c.post(f"/api/me/recordings/{rid}/upload-url", headers=csrf(c)).status_code == 409
    with app.state.db_factory() as db:
        user = db.get(User, u["id"])
        assert user is not None
        user.settings = {"recording_storage": "cloud"}
        db.commit()
    url = c.post(f"/api/me/recordings/{rid}/upload-url", headers=csrf(c)).json()["url"]
    assert c.put(url, content=b"\x1aE\xdf\xa3video").status_code == 204
    assert c.put(url.replace("/api/uploads/", "/api/uploads/x"), content=b"x").status_code == 403
    dl = c.get(f"/api/me/recordings/{rid}/download-url").json()["url"]
    assert c.get(dl).content == b"\x1aE\xdf\xa3video"
    other = new_client(app)
    signup(other, "o@example.com")
    assert other.get(f"/api/me/recordings/{rid}/download-url").status_code == 404
    assert other.get(url).status_code == 403  # a PUT link can't be used to read


async def test_voice_joins_the_cooking_session() -> None:
    """One engine: an utterance through the voice pipeline advances the cooking session."""
    cs = CookingSession(
        "v1",
        load_recipe(find_recipe("test_mini")),
        autopilot="off",
        speed=0,
        capabilities=Capabilities(),
    )
    out = Outbox()
    sent: list[dict[str, Any]] = []

    async def j(m: dict[str, Any]) -> None:
        sent.append(m)

    async def b(_: bytes) -> None:
        return None

    out.attach(j, b)
    vs = VoiceSession(
        out,
        "v",
        cs.recipe,
        cs.runtime.clock,
        FakeSTT([]),
        FakeTTS(),
        VoiceSettings(),
        runtime=cs.runtime,
        post_event=cs.post_event,
        on_heard=cs.on_heard,
    )
    await cs.start()
    for _ in range(50):
        await asyncio.sleep(0)
        if cs.runtime.state.status.value == "running":
            break
    await vs.on_attach(False)
    await vs.on_message(TextInput(text="skip"))
    for _ in range(200):
        await asyncio.sleep(0.001)
        if cs.runtime.state.step_index >= 1 or any("Skip" in m.get("text", "") for m in sent):
            break
    assert any(c.who == "you" and c.text == "skip" for c in cs.captions)
    assert cs.runtime in (vs.runtime,) and vs._on_action in cs.runtime.listeners
    await vs.close()
    assert vs._on_action not in cs.runtime.listeners
    await cs.stop()


def test_readout_api(app: FastAPI) -> None:
    """Bugfix 7 M6: the read-out setting (default on), the per-session override, the briefing in
    the snapshot, buttons that go through it, and the Preview recipe's read-out endpoint."""
    with TestClient(app, base_url="https://testserver") as c:
        signup(c)
        rid = recipe_id(app)
        assert c.get("/api/me/settings").json()["readout"] == "on"
        ro = c.get(f"/api/recipes/{rid}/readout").json()
        assert ro["text"].startswith("Here is the plan for") and 0 < ro["estimated_s"] <= 75
        assert c.get("/api/recipes/nope/readout").status_code == 404

        # The user's setting (on) applies when the session doesn't say.
        body = {"recipe_id": rid, "vision": "simulated", "autopilot": "off", "speed": 0}
        sid = c.post("/api/sessions", json=body, headers=csrf(c)).json()["id"]
        cs = app.state.cooking.sessions[sid]
        wait_for(lambda: cs.runtime.state.status.value == "briefing")
        snap = cs.snapshot()
        assert snap["briefing"]["text"] == ro["text"] and snap["briefing"]["asked"] is False
        c.post(f"/api/sessions/{sid}/command", json={"text": "read it again"}, headers=csrf(c))
        wait_for(lambda: sum(cap.text == ro["text"] for cap in cs.captions) >= 2)
        c.post(f"/api/sessions/{sid}/command", json={"text": "start"}, headers=csrf(c))
        wait_for(lambda: cs.runtime.state.status.value == "running")
        assert cs.runtime.state.step_index == 0 and cs.snapshot()["briefing"] is None

        # "ask" from settings; the simulated cook answers "no" and cooks.
        s = c.get("/api/me/settings").json()
        assert (
            c.put("/api/me/settings", json={**s, "readout": "ask"}, headers=csrf(c)).status_code
            == 200
        )
        sid = start(c, rid, readout=None)["id"]
        cs = app.state.cooking.sessions[sid]
        wait_for(lambda: cs.runtime.state.status.value in ("running", "finishing", "ended"))
        assert any("read the recipe first" in cap.text for cap in cs.captions)
