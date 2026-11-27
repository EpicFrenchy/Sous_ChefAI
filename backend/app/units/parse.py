"""Parse recipe quantities: decimals, fractions, mixed numbers, unicode fractions, ranges."""

from __future__ import annotations

import re
from dataclasses import dataclass
from fractions import Fraction

UNICODE_FRACTIONS: dict[str, Fraction] = {
    "½": Fraction(1, 2),
    "⅓": Fraction(1, 3),
    "⅔": Fraction(2, 3),
    "¼": Fraction(1, 4),
    "¾": Fraction(3, 4),
    "⅕": Fraction(1, 5),
    "⅖": Fraction(2, 5),
    "⅗": Fraction(3, 5),
    "⅘": Fraction(4, 5),
    "⅙": Fraction(1, 6),
    "⅚": Fraction(5, 6),
    "⅛": Fraction(1, 8),
    "⅜": Fraction(3, 8),
    "⅝": Fraction(5, 8),
    "⅞": Fraction(7, 8),
}

_NUMBER = re.compile(r"^\d+(?:\.\d+)?$")
_FRACTION = re.compile(r"^(\d+)\s*/\s*(\d+)$")


class QuantityParseError(ValueError):
    """Raised when a quantity string cannot be parsed."""


@dataclass(frozen=True)
class ParsedQuantity:
    """A parsed quantity. ``is_range`` is set for "2-3"; ``value`` is then the lower bound."""

    value: Fraction
    is_range: bool = False
    upper: Fraction | None = None


def _expand_unicode(text: str) -> str:
    out = []
    for ch in text:
        if ch in UNICODE_FRACTIONS:
            f = UNICODE_FRACTIONS[ch]
            out.append(f" {f.numerator}/{f.denominator}")
        else:
            out.append(ch)
    return "".join(out).replace("⁄", "/").strip()


def _parse_simple(text: str) -> Fraction:
    """Parse a single (non-range) quantity such as "1 1/2", "3/4", "2.5" or "1½"."""
    parts = _expand_unicode(text).split()
    if not parts:
        raise QuantityParseError(f"empty quantity: {text!r}")
    total = Fraction(0)
    # A fraction may be split into "1", "/", "2" tokens if written with spaces.
    joined = " ".join(parts)
    tokens = re.findall(r"\d+\s*/\s*\d+|\d+(?:\.\d+)?", joined)
    if "".join(tokens).replace(" ", "") != joined.replace(" ", ""):
        raise QuantityParseError(f"not a quantity: {text!r}")
    if len(tokens) > 2:
        raise QuantityParseError(f"too many parts: {text!r}")
    for i, tok in enumerate(tokens):
        m = _FRACTION.match(tok)
        if m:
            den = int(m.group(2))
            if den == 0:
                raise QuantityParseError(f"zero denominator: {text!r}")
            total += Fraction(int(m.group(1)), den)
        elif _NUMBER.match(tok):
            if i > 0:
                raise QuantityParseError(f"whole number must come first: {text!r}")
            total += Fraction(tok)
        else:  # pragma: no cover - regex guarantees one of the two
            raise QuantityParseError(f"bad token {tok!r}")
    if len(tokens) == 2 and _FRACTION.match(tokens[0]):
        raise QuantityParseError(f"fraction must come last: {text!r}")
    return total


def parse_quantity(text: str) -> ParsedQuantity:
    """Parse a quantity string.

    Supports "2", "2.5", "3/4", "1 1/2", "1½", "1 ½", and ranges "2-3" / "2 to 3" (lower bound
    is used as ``value`` and ``is_range`` is set so callers can flag lower confidence).
    """
    text = text.strip().lower()
    for sep in ("–", "—", " to ", "-"):
        if sep in text:
            lo, hi = text.split(sep, 1)
            low, high = _parse_simple(lo), _parse_simple(hi)
            if high < low:
                raise QuantityParseError(f"range upper < lower: {text!r}")
            return ParsedQuantity(value=low, is_range=True, upper=high)
    return ParsedQuantity(value=_parse_simple(text))
