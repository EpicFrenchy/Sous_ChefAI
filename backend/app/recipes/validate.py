"""Recipe validator CLI: ``python -m app.recipes.validate data/recipes/*.json``.

Errors (exit 1): schema violations, duplicate container tags, spoken templates with unknown
placeholders or ``{grams}`` where grams cannot be computed, weight steps whose ingredient has no
quantity. Warnings: weight steps that will fall back to voice confirmation, low-confidence
grams, ``_notes`` markers that need human verification.
"""

from __future__ import annotations

import argparse
import json
import string
import sys
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import ValidationError

from app.domain.conditions import MixingDone, TimerElapsed, WeightReached, iter_leaves
from app.engine.config import EngineConfig
from app.recipes.loader import load_recipe_raw, resolve_grams
from app.units.density import Confidence, DensityTable, load_density_table

ALLOWED_PLACEHOLDERS = {"ingredient", "grams", "quantity", "unit"}


@dataclass
class Report:
    """Validation findings for one file."""

    path: Path
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """No errors."""
        return not self.errors


def _notes(obj: object, where: str = "recipe") -> list[str]:
    """Collect ``_notes*`` values with a readable location (e.g. ``steps/bake``)."""
    out: list[str] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k.startswith("_notes"):
                out.append(f"{where}: {v}")
            elif isinstance(v, list):
                out.extend(_notes(v, k))
            elif isinstance(v, dict):
                out.extend(_notes(v, f"{where}/{k}"))
    elif isinstance(obj, list):
        for v in obj:
            label = f"{where}/{v['id']}" if isinstance(v, dict) and "id" in v else where
            out.extend(_notes(v, label))
    return out


def validate_file(
    path: Path, table: DensityTable | None = None, config: EngineConfig | None = None
) -> Report:
    """Validate one recipe file."""
    rep = Report(path)
    table = table or load_density_table()
    config = config or EngineConfig()
    try:
        raw = load_recipe_raw(path)
    except (ValidationError, json.JSONDecodeError) as e:
        rep.errors.append(f"schema: {e}")
        return rep
    recipe, gnotes = resolve_grams(raw, table)

    tags = [i.container_tag_id for i in recipe.ingredients if i.container_tag_id is not None]
    dupes = sorted({t for t in tags if tags.count(t) > 1})
    if dupes:
        rep.errors.append(f"container tags used by more than one ingredient: {dupes}")

    for n in gnotes:
        if n.confidence is Confidence.LOW:
            rep.warnings.append(
                f"ingredient {n.ingredient_id}: low-confidence grams ({'; '.join(n.reasons)})"
            )

    for s in recipe.steps:
        fields = {f for _, f, _, _ in string.Formatter().parse(s.spoken_text) if f is not None}
        unknown = fields - ALLOWED_PLACEHOLDERS
        if unknown:
            rep.errors.append(f"step {s.id}: unknown placeholders {sorted(unknown)}")
        ing = recipe.ingredient(s.ingredient_refs[0]) if s.ingredient_refs else None
        if fields & {"ingredient", "grams", "quantity", "unit"} and ing is None:
            rep.errors.append(
                f"step {s.id}: template uses ingredient placeholders but has no ingredient"
            )
        for leaf in iter_leaves(s.completion):
            if isinstance(leaf, WeightReached):
                assert ing is not None  # enforced by the Step model
                target = leaf.target_grams or ing.grams
                if ing.quantity is None and leaf.target_grams is None and ing.grams is None:
                    rep.errors.append(f"step {s.id}: weight step but no quantity or grams")
                elif target is None:
                    rep.warnings.append(
                        f"step {s.id}: no density for '{ing.name}'; will use voice confirm"
                    )
                    if "grams" in fields:
                        rep.errors.append(
                            f"step {s.id}: template says {{grams}} but grams are unknown"
                        )
                elif target < config.scale_min_reliable_g:
                    rep.warnings.append(
                        f"step {s.id}: {target:.1f} g is below the scale's reliable "
                        f"{config.scale_min_reliable_g:g} g; will use voice confirm"
                    )
            elif isinstance(leaf, MixingDone) and leaf.max_seconds > 1800:
                rep.warnings.append(
                    f"step {s.id}: mixing max of {leaf.max_seconds:g} s is unusually long"
                )
            elif isinstance(leaf, TimerElapsed) and leaf.seconds > 4 * 3600:
                rep.warnings.append(f"step {s.id}: timer of {leaf.seconds:g} s is unusually long")

    for note in _notes(json.loads(path.read_text())):
        rep.warnings.append(f"needs verification: {note}")
    return rep


def main(argv: list[str] | None = None) -> int:
    """CLI entry point."""
    ap = argparse.ArgumentParser(description="Validate recipe JSON files")
    ap.add_argument("files", nargs="+", type=Path)
    ap.add_argument("-q", "--quiet", action="store_true", help="only print errors")
    args = ap.parse_args(argv)
    table = load_density_table()
    bad = 0
    for f in args.files:
        rep = validate_file(f, table)
        print(f"{'OK  ' if rep.ok else 'FAIL'} {f}")
        for e in rep.errors:
            print(f"   error: {e}")
        if not args.quiet:
            for w in rep.warnings:
                print(f"   warn:  {w}")
        bad += not rep.ok
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
