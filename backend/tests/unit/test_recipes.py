import json
from pathlib import Path

import pytest

from app.domain.conditions import WeightReached
from app.recipes.loader import RECIPE_DIR, find_recipe, load_recipe
from app.recipes.validate import main, validate_file

REAL = ["chocolate_chip_cookies", "pancakes"]


@pytest.mark.parametrize("name", [*REAL, "test_mini"])
def test_recipes_validate_without_errors(name: str) -> None:
    rep = validate_file(find_recipe(name))
    assert rep.ok, rep.errors


@pytest.mark.parametrize("name", REAL)
def test_every_weight_step_has_a_target(name: str) -> None:
    r = load_recipe(find_recipe(name))
    for s in r.steps:
        if isinstance(s.completion, WeightReached):
            ing = r.ingredient(s.ingredient_refs[0])
            assert ing.grams is not None, f"{name}/{s.id}"


def test_cookie_grams_from_density_table() -> None:
    r = load_recipe(find_recipe("chocolate_chip_cookies"))
    g = {i.id: i.grams for i in r.ingredients}
    assert g["flour"] == 270.0  # 2 1/4 cups x 120 g
    assert g["butter"] == 227.0
    assert g["chocolate_chips"] == 340.0
    assert g["eggs"] == 100.0


def test_find_recipe() -> None:
    assert find_recipe("pancakes") == RECIPE_DIR / "pancakes.json"
    with pytest.raises(FileNotFoundError):
        find_recipe("no_such_recipe")


def _write(tmp_path: Path, mutate) -> Path:  # type: ignore[no-untyped-def]
    data = json.loads((RECIPE_DIR / "test_mini.json").read_text())
    mutate(data)
    p = tmp_path / "r.json"
    p.write_text(json.dumps(data))
    return p


def test_validator_catches_duplicate_tags(tmp_path: Path) -> None:
    def m(d: dict) -> None:  # type: ignore[type-arg]
        d["ingredients"][1]["container_tag_id"] = 1

    assert "container tags" in validate_file(_write(tmp_path, m)).errors[0]


def test_validator_catches_bad_placeholder(tmp_path: Path) -> None:
    def m(d: dict) -> None:  # type: ignore[type-arg]
        d["steps"][0]["spoken_text"] = "Add {amount} of {ingredient}"

    assert "unknown placeholders" in validate_file(_write(tmp_path, m)).errors[0]


def test_validator_catches_grams_placeholder_without_density(tmp_path: Path) -> None:
    def m(d: dict) -> None:  # type: ignore[type-arg]
        d["steps"][3]["spoken_text"] = "Add {grams} grams of {ingredient}"

    errors = validate_file(_write(tmp_path, m)).errors
    assert any("grams are unknown" in e for e in errors)


def test_validator_schema_error(tmp_path: Path) -> None:
    def m(d: dict) -> None:  # type: ignore[type-arg]
        d["steps"][0]["order"] = 5

    assert validate_file(_write(tmp_path, m)).errors[0].startswith("schema")


def test_validator_cli_exit_codes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main([str(find_recipe("pancakes")), "-q"]) == 0

    def m(d: dict) -> None:  # type: ignore[type-arg]
        d["ingredients"][1]["container_tag_id"] = 1

    assert main([str(_write(tmp_path, m))]) == 1
    assert "FAIL" in capsys.readouterr().out
