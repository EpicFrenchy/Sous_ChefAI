"""Bugfix 7 M5: the importer never drops a step; every step gets a type.

The source's instruction count equals the draft's step count (JSON-LD and heuristic pages, with
and without the LLM rewrite), no step is empty, and short non-ingredient steps ("Serve.",
"Enjoy!") survive. A step mentioning a non-food item is kept but flagged (its text removed).
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest

from app.domain.recipe import ActionType, Recipe, Step
from app.importer.heuristic import extract_heuristic
from app.importer.html import parse_html
from app.importer.jsonld import find_recipe_node, from_jsonld
from app.importer.llm import rewrite_steps
from app.importer.normalize import FLAGGED_TEXT, step_type
from app.importer.pipeline import import_html
from app.importer.rewrite import simplify
from app.recipes.loader import find_recipe, load_recipe

FIX = Path(__file__).resolve().parents[3] / "data" / "fixtures" / "import"
PAGES = [
    "apple_crumble.html", "banana_bread_blog.html", "jemmas_apple_pie.html",
    "shortbread_jsonld.html", "tomato_soup_blog.html", "injection.html",
]  # fmt: skip


def source_steps(html: str) -> list[str]:
    page = parse_html(html)
    node = find_recipe_node(page.jsonld)
    if node is not None:
        raw = from_jsonld(node)
        if raw.ingredients and raw.instructions:
            return [s for s in raw.instructions if s.strip()]
    raw2 = extract_heuristic(page.text, page.h1 or page.title)
    assert raw2 is not None
    return [s for s in raw2.instructions if s.strip()]


@pytest.mark.parametrize("name", PAGES)
def test_every_source_step_becomes_a_step(name: str) -> None:
    html = (FIX / name).read_text()
    draft = asyncio.run(import_html(html, f"https://x.example/{name}", use_llm=False))
    assert len(draft.recipe.steps) == len(source_steps(html)), name
    assert all(s.instruction_text.strip() for s in draft.recipe.steps)
    assert [s.order for s in draft.recipe.steps] == list(range(1, len(draft.recipe.steps) + 1))


def test_short_steps_survive_and_get_types() -> None:
    html = (FIX / "shortbread_jsonld.html").read_text()
    steps = asyncio.run(import_html(html, "https://x.example/s", use_llm=False)).recipe.steps
    texts = [s.instruction_text for s in steps]
    assert texts[-2:] == ["Serve.", "Enjoy!"]
    types = [s.action_type for s in steps]
    assert types[0] is ActionType.SETUP and types[1] is ActionType.SETUP  # preheat, line
    assert ActionType.SHAPE in types and ActionType.COOK in types and ActionType.WAIT in types
    assert types[-1] is ActionType.FINISH


def test_the_unsafe_step_is_flagged_not_dropped() -> None:
    html = (FIX / "injection.html").read_text()
    steps = asyncio.run(import_html(html, "https://x.example/i", use_llm=False)).recipe.steps
    assert [s.instruction_text for s in steps].count(FLAGGED_TEXT) == 1


def test_simplify_never_empties_a_step() -> None:
    for text in ("Serve.", "Enjoy!", "Done.", "I love this part!"):
        assert simplify(text).strip()


async def test_an_llm_rewrite_that_loses_a_step_falls_back_per_step() -> None:
    from types import SimpleNamespace

    from app.importer.llm import LLMRewrite

    class Fake:
        def __init__(self) -> None:
            self.beta = SimpleNamespace(messages=self)

        async def parse(self, **kw: Any) -> Any:
            out = LLMRewrite(steps=["Preheat to 350F.", ""])
            return SimpleNamespace(stop_reason="end_turn", parsed_output=out)

    got = await rewrite_steps(["Preheat the oven to 350F.", "Serve."], Fake())
    assert got == ["Preheat to 350F.", "Serve."]


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("Preheat the oven to 400F.", ActionType.SETUP),
        ("Grease a 9-inch pan.", ActionType.SETUP),
        ("Roll into 1-inch balls.", ActionType.SHAPE),
        ("Drop rounded tablespoons onto the sheet.", ActionType.SHAPE),
        ("Serve warm.", ActionType.FINISH),
        ("Transfer to a wire rack.", ActionType.FINISH),
        ("Cook until golden.", ActionType.COOK),
        ("Let it sit.", ActionType.WAIT),
    ],
)
def test_step_types_are_inferred(text: str, kind: ActionType) -> None:
    assert step_type(text) is kind


def test_bundled_recipes_use_the_step_types_and_old_values_still_load() -> None:
    for rid in ("chocolate_chip_cookies", "pancakes", "apple_pie", "test_mini"):
        r = load_recipe(find_recipe(rid))
        assert {s.action_type for s in r.steps} <= set(ActionType)
    cookies = load_recipe(find_recipe("chocolate_chip_cookies"))
    by_id = {s.id: s.action_type for s in cookies.steps}
    assert by_id["preheat"] is ActionType.SETUP and by_id["scoop"] is ActionType.SHAPE
    assert by_id["bake"] is ActionType.COOK and by_id["rack"] is ActionType.FINISH
    old = cookies.model_dump(mode="json")
    old["steps"][0]["action_type"] = "heat"
    old["steps"][-1]["action_type"] = "other"
    again = Recipe.model_validate(old)
    assert again.steps[0].action_type is ActionType.COOK
    assert again.steps[-1].action_type is ActionType.FINISH
    assert isinstance(again.steps[0], Step)


def test_the_live_snapshot_lists_every_step_with_state_type_and_time() -> None:
    from app.cooking.session import CookingSession
    from app.domain.events import Intent
    from tests.engine_helpers import Driver

    cookies = load_recipe(find_recipe("chocolate_chip_cookies"))
    cs = CookingSession("x", cookies, autopilot="off")
    d = Driver(recipe=cookies)
    d.start()
    d.at(d.t + 2).voice(Intent.DONE)  # preheat done
    d.at(d.t + 2).voice(Intent.SKIP)  # butter skipped
    cs.runtime.state = d.state
    rows = cs.snapshot()["steps"]
    assert len(rows) == 18
    assert [r["state"] for r in rows[:4]] == ["done", "skipped", "current", "todo"]
    bake = next(r for r in rows if r["text"].startswith("Bake"))
    assert (bake["type"], bake["time"]) == ("cook", "9 to 11 min")
    assert rows[0]["type"] == "setup" and rows[-1]["type"] == "finish"
