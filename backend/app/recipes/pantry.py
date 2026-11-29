"""Pantry matching: which of a recipe's ingredients the user has.

An ingredient is on hand when a pantry item or a staple matches it by normalized name, either
exactly or as whole words of one inside the other ("flour" matches "all-purpose flour",
"table salt" matches "salt"). Staples (default: water, salt, ice) are assumptions the user can
change in settings.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from app.units.density import normalize_name

DEFAULT_STAPLES = ("water", "salt", "ice")


def _words(name: str) -> set[str]:
    return set(re.findall(r"[a-z]+", normalize_name(name).replace("_", " ")))


def matches(have: str, need: str) -> bool:
    """Whether a pantry item covers a recipe ingredient."""
    a, b = _words(have), _words(need)
    if not a or not b:
        return False
    return a <= b or b <= a


@dataclass(frozen=True)
class PantryMatch:
    """Have/missing for one recipe."""

    have: list[str]
    missing: list[str]

    @property
    def pct(self) -> int:
        """Percentage of ingredients on hand."""
        total = len(self.have) + len(self.missing)
        return round(100 * len(self.have) / total) if total else 100


def match(ingredients: Iterable[str], pantry: Iterable[str], staples: Iterable[str]) -> PantryMatch:
    """Split ``ingredients`` into on hand and missing."""
    stock = [*pantry, *staples]
    have: list[str] = []
    missing: list[str] = []
    for ing in ingredients:
        (have if any(matches(p, ing) for p in stock) else missing).append(ing)
    return PantryMatch(have, missing)
