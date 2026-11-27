"""Ingredient density table and ``grams_for``.

Confidence levels:
- ``high``: the quantity was given as a mass (no density involved).
- ``medium``: volume (or count) converted with a verified density entry. Volume measuring is
  itself imprecise (scooped vs spooned flour can differ 20%), so this is never ``high``.
- ``low``: density marked ``needs_verification``, an ambiguous name ("salt"), an informal unit
  (pinch, dash), or a range quantity.

Unknown ingredients return ``None``; the engine then falls back to VoiceConfirm for that step.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.units.convert import (
    IMPRECISE_UNITS,
    Dimension,
    Unit,
    dimension,
    normalize_unit,
    to_grams_mass,
    to_ml,
)

DEFAULT_DENSITY_PATH = Path(__file__).resolve().parents[3] / "data" / "densities.json"


class Confidence(StrEnum):
    """How much to trust a computed gram value."""

    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class DensitySource(BaseModel):
    """Citation for a density value."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    name: str = Field(min_length=3)
    url: str | None = None


class DensityEntry(BaseModel):
    """Grams per US volume unit (and/or per item) for one ingredient."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    key: str
    aliases: list[str] = Field(default_factory=list)
    g_per_cup: float | None = Field(default=None, gt=0)
    g_per_tbsp: float | None = Field(default=None, gt=0)
    g_per_tsp: float | None = Field(default=None, gt=0)
    g_per_each: float | None = Field(default=None, gt=0)
    source: DensitySource
    needs_verification: bool
    notes: str = ""

    def g_per_ml(self) -> float | None:
        """Best grams-per-millilitre estimate, preferring the entry's own unit."""
        if self.g_per_cup is not None:
            return self.g_per_cup / to_ml(1, Unit.CUP)
        if self.g_per_tbsp is not None:
            return self.g_per_tbsp / to_ml(1, Unit.TBSP)
        if self.g_per_tsp is not None:
            return self.g_per_tsp / to_ml(1, Unit.TSP)
        return None

    def g_per_volume_unit(self, unit: Unit) -> float | None:
        """Grams for one ``unit``, using a direct value when the entry has one."""
        direct = {Unit.CUP: self.g_per_cup, Unit.TBSP: self.g_per_tbsp, Unit.TSP: self.g_per_tsp}
        if direct.get(unit) is not None:
            return direct[unit]
        gpm = self.g_per_ml()
        return None if gpm is None else gpm * to_ml(1, unit)


class AmbiguousAlias(BaseModel):
    """A name that maps to a default entry but should be flagged."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    resolves_to: str
    reason: str


class DensityTable(BaseModel):
    """The whole ``data/densities.json`` document."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    schema_version: int
    description: str = ""
    ambiguous_aliases: dict[str, AmbiguousAlias] = Field(default_factory=dict)
    entries: list[DensityEntry]

    def lookup(self, name: str) -> tuple[DensityEntry, str | None] | None:
        """Find an entry by key, alias or ambiguous alias. Returns (entry, ambiguity reason)."""
        n = normalize_name(name)
        by_key = {e.key: e for e in self.entries}
        if n.replace(" ", "_") in by_key:
            return by_key[n.replace(" ", "_")], None
        if n in self.ambiguous_aliases:
            amb = self.ambiguous_aliases[n]
            return by_key[amb.resolves_to], amb.reason
        for e in self.entries:
            if n in (normalize_name(a) for a in e.aliases):
                return e, None
        return None


@dataclass(frozen=True)
class GramsResult:
    """Grams computed for an ingredient quantity, with how much to trust it."""

    grams: float
    confidence: Confidence
    reasons: tuple[str, ...] = ()
    density_key: str | None = None


def normalize_name(name: str) -> str:
    """Lowercase, strip punctuation and extra whitespace."""
    s = re.sub(r"[^\w\s'-]", " ", name.lower())
    return re.sub(r"\s+", " ", s).strip()


def load_density_table(path: Path = DEFAULT_DENSITY_PATH) -> DensityTable:
    """Load and validate the density table from JSON."""
    data: Any = json.loads(path.read_text())
    return DensityTable.model_validate(data)


def grams_for(
    name: str,
    quantity: float,
    unit: str | Unit | None,
    table: DensityTable,
    *,
    density_key: str | None = None,
    is_range: bool = False,
) -> GramsResult | None:
    """Convert an ingredient quantity to grams.

    Returns ``None`` when grams cannot be determined (unknown ingredient for a volume or count
    unit, or an entry without the needed density). Mass units never need the table.
    """
    u = unit if isinstance(unit, Unit) else normalize_unit(unit)
    reasons: list[str] = []
    if is_range:
        reasons.append("quantity is a range; using the lower bound")
    dim = dimension(u)
    if dim is Dimension.MASS:
        conf = Confidence.LOW if is_range else Confidence.HIGH
        return GramsResult(to_grams_mass(quantity, u), conf, tuple(reasons))

    found = table.lookup(density_key or name)
    if found is None:
        return None
    entry, ambiguity = found
    if dim is Dimension.COUNT:
        if entry.g_per_each is None:
            return None
        grams = quantity * entry.g_per_each
    else:
        per = entry.g_per_volume_unit(u)
        if per is None:
            return None
        grams = quantity * per

    if ambiguity:
        reasons.append(ambiguity)
    if entry.needs_verification:
        reasons.append(f"density for {entry.key} is unverified")
    if u in IMPRECISE_UNITS:
        reasons.append(f"'{u.value}' is an informal measure")
    conf = Confidence.LOW if reasons else Confidence.MEDIUM
    return GramsResult(grams, conf, tuple(reasons), entry.key)
