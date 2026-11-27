"""Load recipes from JSON and fill in ingredient grams from the density table.

This is where density lookups happen (at the edge, at load time), so the engine only ever sees
``Ingredient.grams`` (or None, which makes the engine fall back to VoiceConfirm).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.domain.recipe import Recipe
from app.units.density import Confidence, DensityTable, grams_for, load_density_table

REPO_ROOT = Path(__file__).resolve().parents[3]
RECIPE_DIR = REPO_ROOT / "data" / "recipes"


@dataclass(frozen=True)
class GramsNote:
    """How an ingredient's grams were determined."""

    ingredient_id: str
    grams: float | None
    confidence: Confidence | None
    reasons: tuple[str, ...]
    source: str  # "authored" | "computed" | "unknown"


def _strip_comments(obj: Any) -> Any:
    """Drop ``_notes`` / ``_comment`` keys (JSON has no comments; we use these instead)."""
    if isinstance(obj, dict):
        return {k: _strip_comments(v) for k, v in obj.items() if not k.startswith("_")}
    if isinstance(obj, list):
        return [_strip_comments(v) for v in obj]
    return obj


def resolve_grams(recipe: Recipe, table: DensityTable) -> tuple[Recipe, list[GramsNote]]:
    """Compute grams for ingredients that do not have them authored."""
    notes: list[GramsNote] = []
    new_ings = []
    for ing in recipe.ingredients:
        if ing.grams is not None:
            notes.append(GramsNote(ing.id, ing.grams, None, (), "authored"))
            new_ings.append(ing)
            continue
        res = None
        if ing.quantity is not None:
            res = grams_for(ing.name, ing.quantity, ing.unit, table, density_key=ing.density_key)
        if res is None:
            notes.append(GramsNote(ing.id, None, None, ("no density",), "unknown"))
            new_ings.append(ing)
        else:
            grams = round(res.grams, 1)
            notes.append(GramsNote(ing.id, grams, res.confidence, res.reasons, "computed"))
            new_ings.append(ing.model_copy(update={"grams": grams}))
    return recipe.model_copy(update={"ingredients": new_ings}), notes


def load_recipe_raw(path: Path) -> Recipe:
    """Parse and validate a recipe file without resolving grams."""
    return Recipe.model_validate(_strip_comments(json.loads(path.read_text())))


def load_recipe(path: Path, table: DensityTable | None = None) -> Recipe:
    """Load a recipe file and resolve grams."""
    recipe, _ = resolve_grams(load_recipe_raw(path), table or load_density_table())
    return recipe


def find_recipe(name_or_path: str) -> Path:
    """Resolve a recipe argument: a path, or a name in data/recipes/ (with or without .json)."""
    p = Path(name_or_path)
    if p.exists():
        return p
    for cand in (RECIPE_DIR / name_or_path, RECIPE_DIR / f"{name_or_path}.json"):
        if cand.exists():
            return cand
    raise FileNotFoundError(name_or_path)
