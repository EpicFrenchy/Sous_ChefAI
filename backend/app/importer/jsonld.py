"""schema.org Recipe from JSON-LD (handles ``@graph``, arrays, ``@type`` lists, HowToSection)."""

from __future__ import annotations

import re
from typing import Any

from app.importer.raw import RawRecipe


def _is_recipe(node: Any) -> bool:
    if not isinstance(node, dict):
        return False
    t = node.get("@type")
    types = t if isinstance(t, list) else [t]
    return any(isinstance(x, str) and x.split("/")[-1].lower() == "recipe" for x in types)


def find_recipe_node(blocks: list[Any]) -> dict[str, Any] | None:
    """The first Recipe node anywhere in the JSON-LD blocks."""
    stack: list[Any] = list(blocks)
    seen = 0
    while stack and seen < 10_000:
        seen += 1
        node = stack.pop(0)
        if _is_recipe(node):
            return dict(node)
        if isinstance(node, list):
            stack.extend(node)
        elif isinstance(node, dict):
            for key in ("@graph", "mainEntity", "itemListElement"):
                if key in node:
                    stack.append(node[key])
    return None


def _text(x: Any) -> str:
    if isinstance(x, str):
        return re.sub(r"<[^>]+>", " ", x).strip()
    if isinstance(x, dict):
        return _text(x.get("text") or x.get("name") or "")
    return ""


def _strings(x: Any) -> list[str]:
    if x is None:
        return []
    if isinstance(x, str):
        return [s.strip() for s in re.split(r"[,\n]", x) if s.strip()]
    if isinstance(x, list):
        out: list[str] = []
        for i in x:
            # A list item is one entry ("2 tbsp butter, cut in pieces"): never split it.
            out.append(_text(i) if isinstance(i, dict) else str(i).strip())
        return [s for s in out if s]
    return [_text(x)] if _text(x) else []


def _instructions(x: Any) -> list[str]:
    if isinstance(x, str):
        parts = re.split(r"\n+|(?<=[.!?])\s+(?=[A-Z])", re.sub(r"<[^>]+>", "\n", x))
        return [p.strip() for p in parts if p.strip()]
    out: list[str] = []
    if isinstance(x, list):
        for item in x:
            out.extend(_instructions(item))
    elif isinstance(x, dict):
        t = x.get("@type")
        if t == "HowToSection" or "itemListElement" in x:
            out.extend(_instructions(x.get("itemListElement")))
        else:
            s = _text(x)
            if s:
                out.append(s)
    return out


def iso_minutes(value: Any) -> float | None:
    """ISO 8601 duration (PT1H20M) -> minutes."""
    if not isinstance(value, str):
        return None
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", value.strip().upper())
    if not m or not any(m.groups()):
        return None
    d, h, mi, s = (int(g) if g else 0 for g in m.groups())
    return d * 1440 + h * 60 + mi + s / 60


def _servings(x: Any) -> int | None:
    for v in x if isinstance(x, list) else [x]:
        m = re.search(r"\d+", str(v)) if v is not None else None
        if m and 1 <= int(m.group()) <= 200:
            return int(m.group())
    return None


def from_jsonld(node: dict[str, Any]) -> RawRecipe:
    """Map a Recipe node to ``RawRecipe``."""
    author = node.get("author")
    if isinstance(author, list) and author:
        author = author[0]
    total = iso_minutes(node.get("totalTime"))
    if total is None:
        parts = [iso_minutes(node.get(k)) for k in ("prepTime", "cookTime")]
        total = sum(p for p in parts if p) or None
    return RawRecipe(
        title=_text(node.get("name"))[:300] or "Untitled recipe",
        description=_text(node.get("description"))[:2000],
        ingredients=_strings(node.get("recipeIngredient") or node.get("ingredients"))[:200],
        instructions=_instructions(node.get("recipeInstructions"))[:200],
        servings=_servings(node.get("recipeYield")),
        total_minutes=total,
        categories=_strings(node.get("recipeCategory"))[:20],
        keywords=_strings(node.get("keywords"))[:50],
        author=(_text(author) or None) if author else None,
        method="jsonld",
        confidence={"title": 0.95, "ingredients": 0.95, "instructions": 0.9},
    )
