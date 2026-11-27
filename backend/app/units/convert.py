"""Unit normalization and conversion (US customary volumes, metric, mass, counts)."""

from __future__ import annotations

from enum import StrEnum


class Dimension(StrEnum):
    """What a unit measures."""

    VOLUME = "volume"
    MASS = "mass"
    COUNT = "count"


class Unit(StrEnum):
    """Canonical units."""

    TSP = "tsp"
    TBSP = "tbsp"
    CUP = "cup"
    FL_OZ = "fl_oz"
    ML = "ml"
    L = "l"
    PINCH = "pinch"
    DASH = "dash"
    G = "g"
    KG = "kg"
    OZ = "oz"
    LB = "lb"
    COUNT = "count"


#: Millilitres per volume unit (US customary, per NIST Handbook 44 definitions).
ML_PER: dict[Unit, float] = {
    Unit.TSP: 4.928922,
    Unit.TBSP: 14.786765,
    Unit.CUP: 236.5882,
    Unit.FL_OZ: 29.57353,
    Unit.ML: 1.0,
    Unit.L: 1000.0,
    # Informal measures. Conventional definitions (pinch = 1/16 tsp, dash = 1/8 tsp); imprecise.
    Unit.PINCH: 4.928922 / 16,
    Unit.DASH: 4.928922 / 8,
}

#: Grams per mass unit (avoirdupois).
G_PER: dict[Unit, float] = {
    Unit.G: 1.0,
    Unit.KG: 1000.0,
    Unit.OZ: 28.349523125,
    Unit.LB: 453.59237,
}

#: Units whose size is conventional rather than defined; conversions get low confidence.
IMPRECISE_UNITS = frozenset({Unit.PINCH, Unit.DASH})

_ALIASES: dict[str, Unit] = {
    "t": Unit.TSP,
    "tsp": Unit.TSP,
    "tsps": Unit.TSP,
    "teaspoon": Unit.TSP,
    "teaspoons": Unit.TSP,
    "tbsp": Unit.TBSP,
    "tbsps": Unit.TBSP,
    "tbs": Unit.TBSP,
    "tbl": Unit.TBSP,
    "tablespoon": Unit.TBSP,
    "tablespoons": Unit.TBSP,
    "c": Unit.CUP,
    "cup": Unit.CUP,
    "cups": Unit.CUP,
    "fl oz": Unit.FL_OZ,
    "fl. oz": Unit.FL_OZ,
    "fl_oz": Unit.FL_OZ,
    "fluid ounce": Unit.FL_OZ,
    "fluid ounces": Unit.FL_OZ,
    "ml": Unit.ML,
    "milliliter": Unit.ML,
    "milliliters": Unit.ML,
    "millilitre": Unit.ML,
    "millilitres": Unit.ML,
    "l": Unit.L,
    "liter": Unit.L,
    "liters": Unit.L,
    "litre": Unit.L,
    "litres": Unit.L,
    "pinch": Unit.PINCH,
    "pinches": Unit.PINCH,
    "dash": Unit.DASH,
    "dashes": Unit.DASH,
    "g": Unit.G,
    "gram": Unit.G,
    "grams": Unit.G,
    "gr": Unit.G,
    "kg": Unit.KG,
    "kilogram": Unit.KG,
    "kilograms": Unit.KG,
    "oz": Unit.OZ,
    "ounce": Unit.OZ,
    "ounces": Unit.OZ,
    "lb": Unit.LB,
    "lbs": Unit.LB,
    "pound": Unit.LB,
    "pounds": Unit.LB,
    "": Unit.COUNT,
    "count": Unit.COUNT,
    "each": Unit.COUNT,
    "whole": Unit.COUNT,
    "large": Unit.COUNT,
    "medium": Unit.COUNT,
    "small": Unit.COUNT,
    "piece": Unit.COUNT,
    "pieces": Unit.COUNT,
}


class UnknownUnitError(ValueError):
    """Raised for a unit string we do not recognize."""


def normalize_unit(text: str | None) -> Unit:
    """Map a free-text unit ("Tablespoons", "fl. oz.", "") to a canonical ``Unit``.

    Note: a bare "T" is not distinguished from "t"; both map to teaspoon after lowercasing,
    so recipes must spell out tablespoon. Callers should pass the case-preserved form to
    ``normalize_unit_cased`` when the source uses the T/t convention.
    """
    if text is None:
        return Unit.COUNT
    key = text.strip().lower().rstrip(".").replace("  ", " ")
    if key in _ALIASES:
        return _ALIASES[key]
    raise UnknownUnitError(text)


def normalize_unit_cased(text: str) -> Unit:
    """Like ``normalize_unit`` but honours the cookbook convention "T" = tbsp, "t" = tsp."""
    if text.strip() == "T":
        return Unit.TBSP
    return normalize_unit(text)


def dimension(unit: Unit) -> Dimension:
    """Return the dimension of ``unit``."""
    if unit in ML_PER:
        return Dimension.VOLUME
    if unit in G_PER:
        return Dimension.MASS
    return Dimension.COUNT


def convert(value: float, src: Unit, dst: Unit) -> float:
    """Convert ``value`` between two units of the same dimension."""
    d = dimension(src)
    if d != dimension(dst):
        raise ValueError(f"cannot convert {src} ({d}) to {dst} ({dimension(dst)})")
    if d is Dimension.VOLUME:
        return value * ML_PER[src] / ML_PER[dst]
    if d is Dimension.MASS:
        return value * G_PER[src] / G_PER[dst]
    return value


def to_ml(value: float, unit: Unit) -> float:
    """Convert a volume to millilitres."""
    return convert(value, unit, Unit.ML)


def to_grams_mass(value: float, unit: Unit) -> float:
    """Convert a mass to grams."""
    return convert(value, unit, Unit.G)
