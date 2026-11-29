"""Deterministic extraction from plain page or PDF text (no LLM): find an Ingredients section
and a Method / Instructions / Directions section by their headings. Low confidence by design.
"""

from __future__ import annotations

import re

from app.importer.raw import RawRecipe

_ING = re.compile(r"^\s*(ingredients?|you will need|what you need)\s*:?\s*$", re.I)
_STEPS = re.compile(
    r"^\s*(method|instructions?|directions?|steps?|preparation|how to make( it)?)\s*:?\s*$", re.I
)
_END = re.compile(
    r"^\s*(notes?|nutrition|tips?|comments?|reviews?|related|you may also like|storage)\b", re.I
)
_BULLET = re.compile(r"^\s*(?:[•\-*·▪]|\d+[.)]|step\s*\d+[:.)]?)\s*", re.I)
_QTY_START = re.compile(r"^\s*(?:\d|[½⅓⅔¼¾⅛]|a |an |one |two |three |pinch|dash|handful)", re.I)


def _clean(line: str) -> str:
    return _BULLET.sub("", line).strip()


def extract_heuristic(text: str, title_hint: str = "") -> RawRecipe | None:
    """Ingredients and steps from section headings; None if neither section is found."""
    lines = [ln.strip() for ln in text.splitlines()]
    ing: list[str] = []
    steps: list[str] = []
    mode: str | None = None
    for ln in lines:
        if not ln:
            continue
        if _ING.match(ln):
            mode = "ing"
            continue
        if _STEPS.match(ln):
            mode = "steps"
            continue
        if _END.match(ln) and mode:
            mode = None
            continue
        if mode == "ing" and len(ln) < 160:
            ing.append(_clean(ln))
        elif mode == "steps" and len(ln) > 3:
            steps.append(_clean(ln))
    ing = [i for i in ing if i]
    steps = [s for s in steps if s]
    if not ing or not steps:
        return None
    qty_share = sum(bool(_QTY_START.match(i)) for i in ing) / len(ing)
    title = title_hint.split("|")[0].split(" - ")[0].strip() or "Untitled recipe"
    return RawRecipe(
        title=title[:300],
        ingredients=ing[:200],
        instructions=steps[:200],
        method="heuristic",
        confidence={
            "title": 0.5,
            "ingredients": round(0.4 + 0.4 * qty_share, 2),
            "instructions": 0.55,
        },
    )
