"""Parse an ingredient line: "2 1/4 cups (270 g) all-purpose flour, sifted"."""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.units.convert import UnknownUnitError, normalize_unit
from app.units.parse import QuantityParseError, parse_quantity

_UF = "½⅓⅔¼¾⅕⅖⅗⅘⅙⅚⅛⅜⅝⅞"
_NUM = rf"(?:\d+\s*[{_UF}]|[{_UF}]|\d+\s+\d+/\d+|\d+/\d+|\d+(?:\.\d+)?)"
_ATTACHED = re.compile(r"(\d)(g|kg|ml|l|oz|lb|lbs)\b", re.I)
_LEAD = re.compile(rf"^\s*(?P<q>{_NUM}(?:\s*(?:-|–|to)\s*{_NUM})?)\s*(?P<rest>.*)$", re.I)
_GRAMS = re.compile(r"\(\s*(?:about\s+)?(\d+(?:\.\d+)?)\s*(g|grams?|kg|ml)\s*\)", re.I)
_WORD_NUM = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "half": 0.5}
_SIZES = {"large", "medium", "small", "whole", "big"}


@dataclass(frozen=True)
class ParsedIngredient:
    """One parsed line."""

    raw: str
    name: str
    quantity: float | None
    unit: str | None
    grams: float | None
    note: str | None
    is_range: bool = False


def parse_ingredient(line: str) -> ParsedIngredient:
    """Best-effort parse; never raises (unparsed parts stay in ``name``)."""
    raw = " ".join(line.split())
    text = raw
    grams = None
    m = _GRAMS.search(text)
    if m:
        v, u = float(m.group(1)), m.group(2).lower()
        grams = v * 1000 if u == "kg" else v if u != "ml" else None
        text = (text[: m.start()] + text[m.end() :]).strip()
    text = re.sub(r"\([^)]*\)", "", text).strip()
    text = _ATTACHED.sub(r"\1 \2", text)
    qty: float | None = None
    is_range = False
    rest = text
    lm = _LEAD.match(text)
    if lm:
        try:
            pq = parse_quantity(lm.group("q").replace("–", "-"))
            qty, is_range = float(pq.value), pq.is_range
            rest = lm.group("rest")
        except QuantityParseError:
            qty = None
    else:
        first = text.split(" ", 1)
        if first[0].lower() in _WORD_NUM and len(first) > 1:
            qty, rest = float(_WORD_NUM[first[0].lower()]), first[1]
        elif first[0].lower() in ("pinch", "dash", "handful") and len(first) > 1:
            qty, rest = 1.0, text
    unit: str | None = None
    words = rest.split(" ", 1)
    if qty is not None and words and words[0]:
        cand = words[0].rstrip(".,").lower()
        if cand not in _SIZES:
            try:
                normalize_unit(cand)
                unit, rest = cand, words[1] if len(words) > 1 else ""
            except UnknownUnitError:
                unit = None
    rest = re.sub(r"^(?:of\s+)", "", rest.strip(), flags=re.I)
    name, note = rest, None
    if "," in rest:
        name, note = (p.strip() for p in rest.split(",", 1))
    name = name.strip(" .;:-") or raw
    return ParsedIngredient(raw, name, qty, unit, grams, note or None, is_range)


_PREP = re.compile(
    r"\b(?:melted|softened|chilled|cold|warm|room temperature|ripe|overripe|beaten|lightly|"
    r"finely|roughly|coarsely|chopped|diced|minced|sliced|grated|sifted|packed|firmly|"
    r"freshly|fresh|ground|mashed|peeled|cubed|toasted|large|medium|small|whole)\b",
    re.I,
)


def lookup_name(name: str) -> str:
    """The name without preparation words, for density lookups ("melted butter" -> butter)."""
    out = re.sub(r"\s+", " ", _PREP.sub(" ", name)).strip(" ,-")
    return out or name
