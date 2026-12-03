"""Recipes in the shared database: candidates for dedupe, race-safe commit, seeding.

Concurrency: ``recipes.canonical_key`` is UNIQUE. Two users committing the same dish at the same
moment both pass the dedupe check, but only one INSERT succeeds; the other gets an
``IntegrityError``, which ``commit_recipe`` turns into ``DuplicateRecipe`` pointing at the
winner, so the API answers with the normal duplicate flow instead of an error.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import AuditLog, RecipeChange, RecipeIngredient, RecipeSource, RecipeStep
from app.db.models import Recipe as RecipeRow
from app.domain.conditions import Composite, iter_leaves
from app.domain.recipe import Recipe
from app.recipes.canonical import CanonicalName, canonicalize
from app.recipes.dedupe import Candidate
from app.recipes.loader import RECIPE_DIR, load_recipe
from app.units.density import normalize_name

SEED = ("pancakes", "chocolate_chip_cookies", "apple_pie")


class DuplicateRecipe(Exception):
    """The canonical key is taken (detected by the unique constraint)."""

    def __init__(self, existing: RecipeRow) -> None:
        super().__init__(existing.canonical_key)
        self.existing = existing


def candidates(db: Session) -> list[Candidate]:
    """Every visible recipe, for duplicate checks."""
    rows = db.scalars(select(RecipeRow).where(RecipeRow.status == "visible"))
    return [
        Candidate(
            r.id, r.canonical_key, r.canonical_name, tuple(i.name for i in r.ingredients), r.title
        )
        for r in rows
    ]


def _condition_kind(step: object) -> tuple[str, bool]:
    comp = step.completion  # type: ignore[attr-defined]
    if isinstance(comp, Composite):
        leaves = list(iter_leaves(comp))
        return "composite", any(getattr(x, "auto", False) for x in leaves)
    return str(comp.kind), bool(getattr(comp, "auto", False))


def log_change(db: Session, recipe_id: str, kind: str = "upsert") -> None:
    """Append to the sync change log."""
    db.add(RecipeChange(recipe_id=recipe_id, kind=kind))


def commit_recipe(
    db: Session,
    recipe: Recipe,
    canonical: CanonicalName,
    *,
    user_id: str | None,
    variant_of: str | None = None,
) -> RecipeRow:
    """Insert a recipe. Raises ``DuplicateRecipe`` if the key was taken meanwhile."""
    body = recipe.model_copy(update={"canonical_key": canonical.key, "variant_of": None})
    row = RecipeRow(
        canonical_key=canonical.key,
        canonical_name=canonical.name,
        title=recipe.title,
        slug=canonical.key.replace("_", "-"),
        categories=[c.value for c in recipe.categories],
        tags=list(recipe.tags),
        body={},
        servings=recipe.servings,
        total_time_minutes=recipe.total_time_minutes,
        variant_of=variant_of,
        created_by=user_id,
    )
    row.ingredients = [
        RecipeIngredient(
            position=k,
            name=i.name,
            norm_name=normalize_name(i.name),
            quantity=i.quantity,
            unit=i.unit,
            grams=i.grams,
        )
        for k, i in enumerate(recipe.ingredients)
    ]
    row.steps = []
    for s in recipe.steps:
        kind, auto = _condition_kind(s)
        row.steps.append(
            RecipeStep(order=s.order, text=s.instruction_text, condition_kind=kind, auto=auto)
        )
    row.sources = [
        RecipeSource(
            url=recipe.source.url,
            file_name=recipe.source.file_name,
            attribution=recipe.source.attribution,
        )
    ]
    try:
        with db.begin_nested():
            db.add(row)
            db.flush()
    except IntegrityError:
        existing = db.scalar(select(RecipeRow).where(RecipeRow.canonical_key == canonical.key))
        if existing is None:  # pragma: no cover - a different integrity problem
            raise
        raise DuplicateRecipe(existing) from None
    if variant_of:
        parent = db.get(RecipeRow, variant_of)
        body = body.model_copy(update={"variant_of": parent.canonical_key if parent else None})
    row.body = body.model_copy(update={"id": row.id}).model_dump(mode="json")
    log_change(db, row.id)
    db.add(
        AuditLog(
            actor_id=user_id,
            action="recipe_added",
            target_type="recipe",
            target_id=row.id,
            data={"key": canonical.key, "variant_of": variant_of},
        )
    )
    return row


def touch(row: RecipeRow) -> None:
    """Bump version and timestamp after an edit."""
    row.version += 1
    row.updated_at = datetime.now(UTC)


def seed(db: Session) -> int:
    """Load the bundled recipes into an empty database. Returns how many were added."""
    if db.scalar(select(RecipeRow.id).limit(1)) is not None:
        return 0
    n = 0
    for name in SEED:
        path = RECIPE_DIR / f"{name}.json"
        if not path.exists():
            continue
        r = load_recipe(path)
        try:
            commit_recipe(db, r, canonicalize(r.title), user_id=None)
            n += 1
        except DuplicateRecipe:
            continue
    db.commit()
    return n


def refresh_seeded(db: Session) -> int:
    """Bring the built-in recipes (no owner) up to date with their bundled files.

    ``seed`` only fills an empty database, so a corrected bundled recipe (e.g. a bake range
    that was stored as one midpoint) would otherwise never reach an existing install. Only
    rows the app added itself are touched; user recipes and edits by admins to other rows are
    not. Returns how many rows changed."""
    n = 0
    for name in SEED:
        path = RECIPE_DIR / f"{name}.json"
        if not path.exists():
            continue
        r = load_recipe(path)
        key = canonicalize(r.title).key
        row = db.scalar(
            select(RecipeRow).where(RecipeRow.canonical_key == key, RecipeRow.created_by.is_(None))
        )
        if row is None:
            continue
        body = r.model_copy(update={"id": row.id, "canonical_key": key, "variant_of": None})
        new = body.model_dump(mode="json")
        if new == row.body:
            continue
        row.body = new
        row.title = r.title
        row.servings = r.servings
        row.total_time_minutes = r.total_time_minutes
        row.ingredients = [
            RecipeIngredient(
                position=k,
                name=i.name,
                norm_name=normalize_name(i.name),
                quantity=i.quantity,
                unit=i.unit,
                grams=i.grams,
            )
            for k, i in enumerate(r.ingredients)
        ]
        row.steps = []
        for st in r.steps:
            kind, auto = _condition_kind(st)
            row.steps.append(
                RecipeStep(order=st.order, text=st.instruction_text, condition_kind=kind, auto=auto)
            )
        touch(row)
        log_change(db, row.id)
        n += 1
    db.commit()
    return n


@dataclass(frozen=True)
class RecipeSummary:
    """What lists show."""

    id: str
    title: str
    canonical_name: str
    categories: list[str]
    total_time_minutes: float
    servings: int


def summary(row: RecipeRow) -> RecipeSummary:
    """Summarize a row."""
    return RecipeSummary(
        row.id,
        row.title,
        row.canonical_name,
        list(row.categories),
        row.total_time_minutes,
        row.servings,
    )
