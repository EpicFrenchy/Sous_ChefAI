"""Bugfix 7 M6: the recipe is read out before cooking.

- ``render_plan`` is built from the recipe data only: snapshots of the 4 bundled recipes, no
  "undefined"/"None"/empty phrases, only the recipe's own ingredients, each step at most once,
  rotating connectors, under the ~75 s budget (also at a slow speaking rate).
- The engine: ``readout: on`` reads it in ``BRIEFING``; start / skip / done go to step 1; "read
  it again" and "what is the plan" read it again; ``ask`` asks yes/no; ``off`` goes to step 1.
"""

from __future__ import annotations

import itertools
import os
import re
from pathlib import Path

import pytest

from app.domain.events import Intent
from app.domain.recipe import Recipe
from app.engine import templates as T
from app.engine.config import EngineConfig
from app.engine.state import Status
from app.recipes.loader import find_recipe, load_recipe
from app.voice.intents import parse_intent
from tests.engine_helpers import Driver, keys, said

RECIPES = ["chocolate_chip_cookies", "pancakes", "apple_pie", "test_mini"]
SNAPSHOTS = Path(__file__).resolve().parents[1] / "snapshots" / "readout"


def _recipe(name: str) -> Recipe:
    return load_recipe(find_recipe(name))


@pytest.mark.parametrize("name", RECIPES)
def test_readout_snapshot(name: str) -> None:
    """The read-out text is stable (UPDATE_SNAPSHOTS=1 rewrites the files)."""
    text = T.render_plan(_recipe(name))
    path = SNAPSHOTS / f"{name}.txt"
    if os.environ.get("UPDATE_SNAPSHOTS") or not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text + "\n")
    assert text == path.read_text().rstrip("\n")


@pytest.mark.parametrize("name", RECIPES)
@pytest.mark.parametrize("rate", [1.0, 0.7])
def test_readout_is_clean_and_short(name: str, rate: float) -> None:
    recipe = _recipe(name)
    text = T.render_plan(recipe, rate=rate)
    low = text.lower()
    for bad in ("undefined", "{", "}", "..", " ,", ", ,", ", .", "  "):
        assert bad not in low, (bad, text)
    assert not re.search(r"\b(none|null|nan)\b", low), text
    assert text.startswith(f"Here is the plan for {recipe.title}")
    assert text.endswith(T.PLAN_END)
    assert T.plan_seconds(text, rate) <= T.PLAN_BUDGET_S
    # Every sentence carries words: no empty phrase between connectors.
    for sentence in re.split(r"(?<=[.!?])\s+", text):
        assert len(sentence.split()) >= 2, sentence


@pytest.mark.parametrize("name", RECIPES)
def test_readout_names_only_recipe_ingredients(name: str) -> None:
    recipe = _recipe(name)
    names = {i.name.lower() for i in recipe.ingredients}
    clauses = {T._clause(s, short) for s in recipe.steps for short in (False, True)}
    generated = [p for p in T._phrases(recipe, False) if p not in clauses]
    assert generated, "the add steps are grouped into ingredient lists"
    for phrase in generated:
        assert phrase.startswith("add the ")
        for item in re.split(r", | and ", phrase.removeprefix("add the ")):
            assert item in names, (item, sorted(names))


@pytest.mark.parametrize("name", RECIPES)
def test_each_step_at_most_once(name: str) -> None:
    recipe = _recipe(name)
    text = T.render_plan(recipe)
    for step in recipe.steps:
        for short in (False, True):
            clause = T._clause(step, short)
            if len(clause.split()) >= 3 and not clause.startswith("add"):
                assert text.count(clause) <= 1, clause
    # Each ingredient is announced at most once in a generated "add the" list.
    clauses = {T._clause(s, False) for s in recipe.steps}
    lists = [p for p in T._phrases(recipe, False) if p not in clauses]
    added = [x for p in lists for x in re.split(r", | and ", p.removeprefix("add the "))]
    assert len(added) == len(set(added))


def test_connectors_rotate() -> None:
    text = T.render_plan(_recipe("chocolate_chip_cookies"))
    conns = re.findall(r"(?:^|\. )(First|Then|After that|Next|Finally),", text)
    assert conns[0] == "First" and conns[-1] == "Finally"
    assert conns.count("First") == 1 and conns.count("Finally") == 1
    assert all(a != b for a, b in itertools.pairwise(conns))


def test_long_recipe_is_grouped_harder() -> None:
    recipe = _recipe("chocolate_chip_cookies")
    long_text = " ".join(["step"] * 300)
    steps = [
        s.model_copy(update={"instruction_text": f"{long_text} {i}"})
        for i, s in enumerate(recipe.steps)
    ]
    big = recipe.model_copy(update={"steps": steps})
    text = T.render_plan(big)
    # Even when it can't fit, it stays a valid read-out (the most compact form).
    assert text.endswith(T.PLAN_END) and "First," in text


# --- engine ---------------------------------------------------------------------------------


def _status(d: Driver) -> Status:
    return d.state.status  # a call, so mypy doesn't narrow across events


def _driver(readout: str = "on") -> Driver:
    return Driver(_recipe("test_mini"), EngineConfig.model_validate({"readout": readout}))


def test_readout_on_reads_then_start_goes_to_step_1() -> None:
    d = _driver()
    acts = d.start()
    assert _status(d) is Status.BRIEFING
    assert keys(acts) == ["plan"] and said(acts)[0].endswith(T.PLAN_END)
    acts = d.at(5).voice(Intent.START)
    assert _status(d) is Status.RUNNING and d.state.step_index == 0
    assert keys(acts) == ["step"]


def test_skip_goes_to_step_1_without_skipping_a_step() -> None:
    d = _driver()
    d.start()
    d.at(2).voice(Intent.SKIP)
    assert _status(d) is Status.RUNNING and d.state.step_index == 0
    assert not d.state.skipped_steps


def test_read_again_and_plan_repeat_the_readout() -> None:
    d = _driver()
    first = said(d.start())
    for t, intent in ((3, Intent.READ_AGAIN), (6, Intent.PLAN), (9, Intent.REPEAT)):
        assert said(d.at(t).voice(intent)) == first
        assert _status(d) is Status.BRIEFING


def test_plan_mid_recipe_does_not_change_state_or_repeat() -> None:
    d = _driver("off")
    d.start()
    before = d.state
    acts = d.at(4).voice(Intent.PLAN)
    assert keys(acts) == ["plan"] and not said(acts)[0].endswith(T.PLAN_END)
    assert d.state.step_index == before.step_index
    assert d.state.last_instruction == before.last_instruction  # "repeat" = the step


def test_ask_yes_reads_no_starts() -> None:
    d = _driver("ask")
    assert keys(d.start()) == ["plan_ask"] and d.state.briefing_asked
    assert keys(d.at(2).voice(Intent.CONFIRM_YES)) == ["plan"]
    assert not d.state.briefing_asked
    d.at(4).voice(Intent.START)
    assert _status(d) is Status.RUNNING

    d = _driver("ask")
    d.start()
    d.at(2).voice(Intent.CONFIRM_NO)
    assert _status(d) is Status.RUNNING and d.state.step_index == 0


def test_readout_off_starts_at_step_1() -> None:
    d = _driver("off")
    d.start()
    assert _status(d) is Status.RUNNING and d.state.step_index == 0


def test_time_left_and_unknown_during_readout() -> None:
    d = _driver()
    d.start()
    assert said(d.at(1).voice(Intent.TIME_LEFT)) == [T.NO_TIMERS]
    d.at(2).voice(Intent.UNKNOWN)
    assert _status(d) is Status.BRIEFING


def test_done_button_during_readout_starts() -> None:
    from app.domain.events import UserDone

    d = _driver()
    d.start()
    d.at(1).send(UserDone())
    assert _status(d) is Status.RUNNING and d.state.step_index == 0


@pytest.mark.parametrize(
    ("text", "intent"),
    [
        ("what is the plan", Intent.PLAN),
        ("what's the plan?", Intent.PLAN),
        ("read me the recipe", Intent.PLAN),
        ("what are the steps", Intent.PLAN),
        ("read it again", Intent.READ_AGAIN),
        ("read that again please", Intent.READ_AGAIN),
        ("repeat", Intent.REPEAT),
        ("start", Intent.START),
        ("skip", Intent.SKIP),
    ],
)
def test_phrases(text: str, intent: Intent) -> None:
    assert parse_intent(text).intent is intent
