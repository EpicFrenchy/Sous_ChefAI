"""B4: recipe list and filters, can-make-now, detail, delta sync with ETags, staples, reports,
moderation, audit, rate limits."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI

from app.api.main import create_app
from app.recipes.pantry import match, matches
from tests.api.conftest import csrf, make_settings, new_client, signup
from tests.api.test_dedupe import CRUMBLE, draft


@pytest.fixture
def app(tmp_path: Path) -> FastAPI:
    return create_app(
        serve_frontend=False,
        settings=make_settings(tmp_path, seed=True, admin_emails=("admin@example.com",)),
    )


def titles(page: dict[str, Any]) -> list[str]:
    return [r["title"] for r in page["items"]]


def test_pantry_matching_rules() -> None:
    assert matches("flour", "all-purpose flour") and matches("table salt", "salt")
    # Whole-word subset in either direction: "sugar" covers "brown sugar" (documented trade-off).
    assert matches("sugar", "brown sugar")
    assert not matches("milk", "butter")
    m = match(["apples", "sugar", "salt", "water"], ["apples"], ["salt", "water"])
    assert m.missing == ["sugar"] and m.pct == 75


def test_list_filters_and_search(app: FastAPI) -> None:
    c = new_client(app)
    signup(c)
    all_ = c.get("/api/recipes").json()
    assert titles(all_) == ["Apple Pie", "Chocolate Chip Cookies", "Fluffy Pancakes"]
    assert all(r["match_pct"] is not None for r in all_["items"])
    assert titles(c.get("/api/recipes", params={"category": "dessert"}).json()) == [
        "Apple Pie",
        "Chocolate Chip Cookies",
    ]
    assert titles(c.get("/api/recipes", params={"q": "chip"}).json()) == ["Chocolate Chip Cookies"]
    assert titles(c.get("/api/recipes", params={"q": "cinnamon"}).json()) == [
        "Apple Pie"
    ]  # by ingredient
    assert titles(c.get("/api/recipes", params={"tag": "apple"}).json()) == ["Apple Pie"]
    p1 = c.get("/api/recipes", params={"limit": 2}).json()
    assert len(p1["items"]) == 2 and p1["next_cursor"]
    p2 = c.get("/api/recipes", params={"limit": 2, "cursor": p1["next_cursor"]}).json()
    assert titles(p2) == ["Fluffy Pancakes"] and p2["next_cursor"] is None
    assert c.get("/api/recipes", params={"cursor": "%%%"}).status_code == 400


def test_can_make_now_and_missing_two(app: FastAPI) -> None:
    c = new_client(app)
    signup(c)
    assert c.get("/api/recipes", params={"can_make": "now"}).json()["items"] == []
    for item in ["apples", "sugar", "flour", "cinnamon", "butter"]:
        c.post("/api/me/pantry", json={"name": item}, headers=csrf(c))
    m2 = c.get("/api/recipes", params={"can_make": "missing2"}).json()["items"]
    pie = next(r for r in m2 if r["title"] == "Apple Pie")
    assert pie["missing"] == ["pie crusts"] and pie["match_pct"] == 86
    c.post("/api/me/pantry", json={"name": "pie crusts"}, headers=csrf(c))
    assert titles(c.get("/api/recipes", params={"can_make": "now"}).json()) == ["Apple Pie"]
    # Staples are assumptions the user controls: without salt, the pie is missing it.
    assert c.put("/api/me/staples", json={"staples": ["Water"]}, headers=csrf(c)).json() == {
        "staples": ["water"]
    }
    assert c.get("/api/recipes", params={"can_make": "now"}).json()["items"] == []


def test_detail_has_have_flags_and_sources(app: FastAPI) -> None:
    c = new_client(app)
    signup(c)
    pie_id = c.get("/api/recipes", params={"q": "apple pie"}).json()["items"][0]["id"]
    c.post("/api/me/pantry", json={"name": "apples"}, headers=csrf(c))
    d = c.get(f"/api/recipes/{pie_id}").json()
    have = {i["name"]: i["have"] for i in d["ingredients"]}
    assert have["apples"] and not have["granulated sugar"] and have["table salt"]  # salt = staple
    assert d["recipe"]["steps"] and d["sources"][0]["attribution"]
    assert c.get("/api/recipes/does-not-exist").status_code == 404


def test_two_users_sync_by_polling(app: FastAPI) -> None:
    a, b = new_client(app), new_client(app)
    signup(a, "a@example.com")
    signup(b, "b@example.com")
    first = b.get("/api/sync/recipes")
    cur, etag = first.json()["cursor"], first.headers["etag"]
    assert {ch["recipe"]["title"] for ch in first.json()["changes"]} == {
        "Apple Pie",
        "Chocolate Chip Cookies",
        "Fluffy Pancakes",
    }
    again = b.get(
        "/api/sync/recipes",
        params={"since": cur},
        headers={
            "if-none-match": b.get("/api/sync/recipes", params={"since": cur}).headers["etag"]
        },
    )
    assert again.status_code == 304
    assert (
        a.post(
            "/api/recipes", json={"recipe": draft("Apple Crumble", CRUMBLE)}, headers=csrf(a)
        ).status_code
        == 201
    )
    delta = b.get("/api/sync/recipes", params={"since": cur}, headers={"if-none-match": etag})
    assert delta.status_code == 200
    ch = delta.json()["changes"]
    assert [(c["kind"], c["recipe"]["title"]) for c in ch] == [("upsert", "Apple Crumble")]
    assert delta.json()["cursor"] > cur


def test_reports_moderation_and_audit(app: FastAPI) -> None:
    user, admin = new_client(app), new_client(app)
    signup(user, "u@example.com")
    signup(admin, "admin@example.com")
    pie = user.get("/api/recipes", params={"q": "apple pie"}).json()["items"][0]["id"]
    assert (
        user.post(
            f"/api/recipes/{pie}/report", json={"reason": "spam"}, headers=csrf(user)
        ).status_code
        == 201
    )
    assert user.get("/api/admin/reports").status_code == 403
    assert (
        user.post(
            f"/api/admin/recipes/{pie}/moderate", json={"action": "remove"}, headers=csrf(user)
        ).status_code
        == 403
    )
    reps = admin.get("/api/admin/reports").json()
    assert reps[0]["recipe_title"] == "Apple Pie"
    cur = user.get("/api/sync/recipes").json()["cursor"]
    assert admin.post(
        f"/api/admin/recipes/{pie}/moderate", json={"action": "hide"}, headers=csrf(admin)
    ).json() == {"status": "hidden"}
    assert "Apple Pie" not in titles(user.get("/api/recipes").json())
    assert (
        user.get(f"/api/recipes/{pie}").status_code == 404
        and admin.get(f"/api/recipes/{pie}").status_code == 200
    )
    delta = user.get("/api/sync/recipes", params={"since": cur}).json()["changes"]
    assert delta == [
        {"change_id": delta[0]["change_id"], "recipe_id": pie, "kind": "delete", "recipe": None}
    ]
    assert admin.get("/api/admin/reports").json() == []  # resolved
    admin.post(
        f"/api/admin/recipes/{pie}/moderate", json={"action": "restore"}, headers=csrf(admin)
    )
    assert "Apple Pie" in titles(user.get("/api/recipes").json())
    actions = [e["action"] for e in admin.get("/api/admin/audit").json()]
    assert {"recipe_reported", "recipe_hide", "recipe_restore"} <= set(actions)


def test_report_rate_limit(tmp_path: Path) -> None:
    app = create_app(
        serve_frontend=False, settings=make_settings(tmp_path, seed=True, report_rate_per_hour=2)
    )
    c = new_client(app)
    signup(c)
    pie = c.get("/api/recipes").json()["items"][0]["id"]
    codes = [
        c.post(f"/api/recipes/{pie}/report", json={"reason": "bad"}, headers=csrf(c)).status_code
        for _ in range(3)
    ]
    assert codes == [201, 201, 429]
