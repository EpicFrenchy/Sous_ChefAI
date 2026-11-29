"""B3: canonical names, duplicate detection, evaluation set, commit flow, variants, races."""

from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import func, select

from app.api.main import create_app
from app.db.engine import make_engine, migrate, session_factory
from app.db.models import Recipe as RecipeRow
from app.db.models import RecipeChange
from app.recipes.canonical import canonicalize, canonicalize_llm, singular
from app.recipes.dedupe import Candidate, Thresholds, find_duplicates
from app.recipes.dedupe_eval import load_pairs, metrics, precompute, run
from app.recipes.embeddings import HashedNgrams
from app.recipes.loader import RECIPE_DIR, load_recipe
from app.recipes.store import DuplicateRecipe, commit_recipe, seed
from tests.api.conftest import csrf, make_settings, new_client, signup

ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize(
    "title,name",
    [
        ("Jemma's Apple Pie", "Apple Pie"),
        ("Easy Chocolate Chip Cookies", "Chocolate Chip Cookies"),
        ("Apple Crumble", "Apple Crumble"),
        ("Banana Bread", "Banana Bread"),
        ("Banana Muffins", "Banana Muffins"),
        ("Grandma's Best Ever Banana Bread (Video)", "Banana Bread"),
        ("The Ultimate Fudgy Brownies Recipe", "Fudgy Brownies"),
        ("Aunt Mary's Classic Pot Roast", "Pot Roast"),
        ("Simple Homemade Pizza Dough by Chef John", "Pizza Dough"),
        ("Perfect Pancakes: fluffy every time!", "Pancakes"),
        ("Vegan Chocolate Cake", "Vegan Chocolate Cake"),
        ("BBQ Ribs", "BBQ Ribs"),
    ],
)
def test_canonical_names(title: str, name: str) -> None:
    assert canonicalize(title).name == name


def test_required_distinctions() -> None:
    def k(t: str) -> str:
        return canonicalize(t).key

    assert k("Jemma's Apple Pie") == k("Apple Pie") == "apple_pie"
    assert k("Easy Chocolate Chip Cookies") == k("Chocolate Chip Cookie")
    assert k("Apple Crumble") != k("Apple Pie")
    assert k("Banana Bread") != k("Banana Muffins")
    assert [singular(w) for w in ("cookies", "berries", "tomatoes", "hummus")] == [
        "cookie",
        "berry",
        "tomato",
        "hummus",
    ]


def _cands(*titles_ings: tuple[str, list[str]]) -> list[Candidate]:
    return [
        Candidate(str(i), canonicalize(t).key, canonicalize(t).name, tuple(ing), t)
        for i, (t, ing) in enumerate(titles_ings)
    ]


PIE = ["apples", "sugar", "flour", "cinnamon", "butter", "pie crust"]


def test_acceptance_pairs_with_both_embedders() -> None:
    cands = _cands(("Apple Pie", PIE))
    for emb in (HashedNgrams(), None):
        jemma = find_duplicates(canonicalize("Jemma's Apple Pie"), PIE, cands, embedder=emb)
        crumble = find_duplicates(
            canonicalize("Apple Crumble"),
            ["apples", "sugar", "flour", "oats", "butter"],
            cands,
            embedder=emb,
        )
        assert jemma.outcome == "strong" and jemma.matches[0].candidate.title == "Apple Pie"
        assert crumble.outcome == "none"


def test_eval_set_size_and_quality() -> None:
    pairs = load_pairs()
    assert len(pairs) >= 40
    scored = precompute(pairs, HashedNgrams())
    m = metrics(scored, run(scored, Thresholds()))
    assert m.per["strong"][0] == 1.0 and m.per["none"][1] == 1.0  # never a false duplicate
    assert m.accuracy >= 0.9


def test_report_is_committed() -> None:
    text = (ROOT / "docs" / "dedupe_report.md").read_text()
    assert "Known weak spots" in text and "Precision" in text


async def test_llm_canonical_may_only_remove_words() -> None:
    class Fake:
        def __init__(self, name: str) -> None:
            self.name = name
            self.beta = SimpleNamespace(messages=self)

        async def parse(self, **kw: Any) -> Any:
            return SimpleNamespace(
                stop_reason="end_turn", parsed_output=kw["output_format"](name=self.name)
            )

    ok = await canonicalize_llm("Jemma's Lovely Apple Pie", Fake("Apple Pie"))
    assert ok.key == "apple_pie" and "lovely" in ok.removed
    sneaky = await canonicalize_llm("Apple Crumble", Fake("Apple Pie"))  # invented "pie"
    assert sneaky.key == "apple_crumble"


# --- API -------------------------------------------------------------------------------------
@pytest.fixture
def seeded(tmp_path: Path) -> FastAPI:
    return create_app(serve_frontend=False, settings=make_settings(tmp_path, seed=True))


def draft(title: str, ings: list[str] | None = None) -> dict[str, Any]:
    r = load_recipe(RECIPE_DIR / "apple_pie.json").model_dump(mode="json")
    r["title"] = title
    if ings is not None:
        r["ingredients"] = [{"id": f"i{k}", "name": n} for k, n in enumerate(ings)]
        for s in r["steps"]:
            s["ingredient_refs"] = []
            if s["completion"]["kind"] == "weight_reached":
                s["completion"] = {"kind": "voice_confirm"}
    return r


CRUMBLE = ["apples", "sugar", "all-purpose flour", "rolled oats", "butter", "cinnamon"]


def test_seed_and_duplicate_flow(seeded: FastAPI) -> None:
    c = new_client(seeded)
    signup(c)
    with seeded.state.db_factory() as db:
        keys = set(db.scalars(select(RecipeRow.canonical_key)))
    assert {"apple_pie", "fluffy_pancake", "chocolate_chip_cookie"} <= keys
    chk = c.post(
        "/api/recipes/check", json={"recipe": draft("Jemma's Apple Pie")}, headers=csrf(c)
    ).json()
    assert chk["outcome"] == "strong" and chk["canonical_name"] == "Apple Pie"
    assert chk["matches"][0]["title"] == "Apple Pie" and "jemma's" in [
        w.lower() for w in chk["removed_words"]
    ]
    r = c.post("/api/recipes", json={"recipe": draft("Jemma's Apple Pie")}, headers=csrf(c))
    assert r.status_code == 409 and r.json()["outcome"] == "strong"
    crumble = c.post(
        "/api/recipes/check", json={"recipe": draft("Apple Crumble", CRUMBLE)}, headers=csrf(c)
    ).json()
    assert crumble["outcome"] == "none"
    ok = c.post("/api/recipes", json={"recipe": draft("Apple Crumble", CRUMBLE)}, headers=csrf(c))
    assert ok.status_code == 201 and ok.json()["canonical_key"] == "apple_crumble"


def test_ambiguous_needs_acknowledgement(seeded: FastAPI) -> None:
    c = new_client(seeded)
    signup(c)
    d = draft(
        "Dutch Apple Pie",
        [
            "apples",
            "sugar",
            "all-purpose flour",
            "cinnamon",
            "butter",
            "pie crust",
            "rolled oats",
            "brown sugar",
        ],
    )
    r = c.post("/api/recipes", json={"recipe": d}, headers=csrf(c))
    assert r.status_code == 409 and r.json()["outcome"] == "ambiguous"
    r = c.post("/api/recipes", json={"recipe": d, "acknowledge_ambiguous": True}, headers=csrf(c))
    assert r.status_code == 201 and r.json()["canonical_key"] == "dutch_apple_pie"


def test_variant_flow(seeded: FastAPI) -> None:
    c = new_client(seeded)
    signup(c)
    with seeded.state.db_factory() as db:
        pie_id = db.scalar(select(RecipeRow.id).where(RecipeRow.canonical_key == "apple_pie"))
    base = {"recipe": draft("Jemma's Apple Pie"), "decision": "variant", "variant_of": pie_id}
    assert (
        c.post("/api/recipes", json=base, headers=csrf(c)).json()["detail"]["code"]
        == "variant_name_required"
    )
    taken = c.post("/api/recipes", json={**base, "variant_name": "Easy Apple Pie"}, headers=csrf(c))
    assert taken.status_code == 422 and taken.json()["detail"]["code"] == "variant_name_taken"
    ok = c.post(
        "/api/recipes", json={**base, "variant_name": "Apple Pie (Deep Dish)"}, headers=csrf(c)
    )
    assert ok.status_code == 201, ok.text
    body = ok.json()
    assert body["canonical_key"] == "apple_pie_deep_dish" and body["variant_of"] == pie_id
    with seeded.state.db_factory() as db:
        row = db.get(RecipeRow, body["id"])
        assert (
            row is not None
            and row.body["variant_of"] == "apple_pie"
            and row.title == "Apple Pie (Deep Dish)"
        )
        assert db.scalar(select(func.count()).select_from(RecipeChange)) >= 4


def test_invalid_recipe_rejected(seeded: FastAPI) -> None:
    c = new_client(seeded)
    signup(c)
    r = c.post("/api/recipes", json={"recipe": {"title": "x"}}, headers=csrf(c))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "invalid_recipe"


# --- races -----------------------------------------------------------------------------------
def _race(url: str) -> list[str]:
    eng = make_engine(url)
    migrate(eng)
    factory = session_factory(eng)
    recipe = load_recipe(RECIPE_DIR / "apple_pie.json").model_copy(update={"title": "Banana Bread"})
    barrier = threading.Barrier(4)
    outcomes: list[str] = []
    lock = threading.Lock()

    def worker() -> None:
        with factory() as db:
            barrier.wait()
            try:
                commit_recipe(db, recipe, canonicalize("Banana Bread"), user_id=None)
                db.commit()
                res = "added"
            except DuplicateRecipe as e:
                db.rollback()
                res = f"duplicate:{e.existing.canonical_key}"
            except Exception as e:  # SQLite may report the race as "database is locked" first
                db.rollback()
                res = f"error:{type(e).__name__}"
            with lock:
                outcomes.append(res)

    ts = [threading.Thread(target=worker) for _ in range(4)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    with factory() as db:
        n = db.scalar(
            select(func.count())
            .select_from(RecipeRow)
            .where(RecipeRow.canonical_key == "banana_bread")
        )
    eng.dispose()
    assert n == 1, outcomes
    return outcomes


def test_concurrent_commits_sqlite(tmp_path: Path) -> None:
    out = _race(f"sqlite:///{tmp_path / 'race.db'}")
    assert out.count("added") == 1


@pytest.mark.postgres
def test_concurrent_commits_postgres(pg_url: str) -> None:
    out = _race(pg_url)
    assert out.count("added") == 1
    assert out.count("duplicate:banana_bread") == 3  # every loser gets the graceful duplicate


def test_seed_is_idempotent(tmp_path: Path) -> None:
    eng = make_engine(f"sqlite:///{tmp_path / 's.db'}")
    migrate(eng)
    f = session_factory(eng)
    with f() as db:
        assert seed(db) == 3
        assert seed(db) == 0
