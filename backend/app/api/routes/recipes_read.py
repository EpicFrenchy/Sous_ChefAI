"""``/api/recipes`` reads: list (filters, can-make-now), detail, delta sync, reports; staples."""

from __future__ import annotations

import base64
import json
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select

from app.auth.deps import DB, CurrentUser, get_limiter, get_settings
from app.db.models import AuditLog, PantryItem, RecipeChange, RecipeIngredient, RecipeReport, User
from app.db.models import Recipe as RecipeRow
from app.recipes.pantry import DEFAULT_STAPLES, PantryMatch, match

router = APIRouter(tags=["recipes"])
SAVORY_CATS = {"savory", "main", "side"}


class RecipeCard(BaseModel):
    """A recipe in a list."""

    id: str
    title: str
    canonical_name: str
    categories: list[str]
    tags: list[str]
    servings: int
    total_time_minutes: float
    ingredient_count: int
    variant_of: str | None
    updated_at: datetime
    version: int
    #: Only in pantry-aware responses (list, detail).
    match_pct: int | None = None
    missing: list[str] | None = None


class RecipePage(BaseModel):
    """A page of recipes."""

    items: list[RecipeCard]
    next_cursor: str | None


def staples_of(user: User) -> list[str]:
    """The user's staples (configurable; defaults: water, salt, ice)."""
    st = (user.settings or {}).get("staples")
    return list(st) if isinstance(st, list) else list(DEFAULT_STAPLES)


def pantry_of(db: DB, user: User) -> list[str]:
    """The user's pantry item names."""
    return list(db.scalars(select(PantryItem.name).where(PantryItem.user_id == user.id)))


def card(row: RecipeRow, m: PantryMatch | None = None) -> RecipeCard:
    """Serialize a row."""
    return RecipeCard(
        id=row.id,
        title=row.title,
        canonical_name=row.canonical_name,
        categories=list(row.categories),
        tags=list(row.tags),
        servings=row.servings,
        total_time_minutes=row.total_time_minutes,
        ingredient_count=len(row.ingredients),
        variant_of=row.variant_of,
        updated_at=row.updated_at,
        version=row.version,
        match_pct=m.pct if m else None,
        missing=m.missing if m else None,
    )


def _enc(offset: int) -> str:
    return base64.urlsafe_b64encode(json.dumps({"o": offset}).encode()).decode().rstrip("=")


def _dec(cursor: str | None) -> int:
    if not cursor:
        return 0
    try:
        pad = "=" * (-len(cursor) % 4)
        return max(0, int(json.loads(base64.urlsafe_b64decode(cursor + pad))["o"]))
    except (ValueError, KeyError, TypeError) as e:
        raise HTTPException(400, "Bad cursor.") from e


@router.get("/api/recipes")
def list_recipes(
    user: CurrentUser,
    db: DB,
    category: str | None = None,
    tag: str | None = None,
    q: str | None = Query(default=None, max_length=100),
    can_make: Literal["now", "missing2"] | None = None,
    cursor: str | None = None,
    limit: int = Query(default=30, ge=1, le=100),
) -> RecipePage:
    """Visible recipes with filters. ``category=savory`` also covers main and side dishes.
    ``can_make=now``: every ingredient on hand; ``missing2``: at most two missing."""
    stmt = (
        select(RecipeRow)
        .where(RecipeRow.status == "visible")
        .order_by(func.lower(RecipeRow.title), RecipeRow.id)
    )
    if q:
        like = f"%{q.strip().lower()}%"
        ing = select(RecipeIngredient.recipe_id).where(func.lower(RecipeIngredient.name).like(like))
        stmt = stmt.where(
            or_(
                func.lower(RecipeRow.title).like(like),
                func.lower(RecipeRow.canonical_name).like(like),
                RecipeRow.id.in_(ing),
            )
        )
    rows = list(db.scalars(stmt))
    if category:
        want = SAVORY_CATS if category == "savory" else {category}
        rows = [r for r in rows if want & set(r.categories)]
    if tag:
        rows = [r for r in rows if tag.lower() in [t.lower() for t in r.tags]]
    pantry, staples = pantry_of(db, user), staples_of(user)
    scored = [(r, match([i.name for i in r.ingredients], pantry, staples)) for r in rows]
    if can_make == "now":
        scored = [x for x in scored if not x[1].missing]
    elif can_make == "missing2":
        scored = [x for x in scored if len(x[1].missing) <= 2]
        scored.sort(key=lambda x: len(x[1].missing))
    start = _dec(cursor)
    page = scored[start : start + limit]
    nxt = _enc(start + limit) if start + limit < len(scored) else None
    return RecipePage(items=[card(r, m) for r, m in page], next_cursor=nxt)


class IngredientOut(BaseModel):
    """An ingredient with an on-hand flag."""

    name: str
    quantity: float | None
    unit: str | None
    grams: float | None
    have: bool


class RecipeDetail(BaseModel):
    """Everything about one recipe."""

    card: RecipeCard
    recipe: dict[str, Any]
    ingredients: list[IngredientOut]
    sources: list[dict[str, Any]]
    variants: list[RecipeCard]


@router.get("/api/recipes/{recipe_id}")
def get_recipe(recipe_id: str, user: CurrentUser, db: DB) -> RecipeDetail:
    """One recipe (hidden ones only for admins; removed ones never)."""
    row = db.get(RecipeRow, recipe_id)
    if row is None or row.status == "removed" or (row.status == "hidden" and not user.is_admin):
        raise HTTPException(404, "Not found.")
    pantry, staples = pantry_of(db, user), staples_of(user)
    m = match([i.name for i in row.ingredients], pantry, staples)
    have = set(m.have)
    variants = db.scalars(
        select(RecipeRow).where(RecipeRow.variant_of == row.id, RecipeRow.status == "visible")
    )
    return RecipeDetail(
        card=card(row, m),
        recipe=row.body,
        ingredients=[
            IngredientOut(
                name=i.name, quantity=i.quantity, unit=i.unit, grams=i.grams, have=i.name in have
            )
            for i in row.ingredients
        ],
        sources=[
            {"url": s.url, "file_name": s.file_name, "attribution": s.attribution}
            for s in row.sources
        ],
        variants=[card(v) for v in variants],
    )


class ReadoutOut(BaseModel):
    """The spoken read-out of a recipe (the same template text the session speaks)."""

    text: str
    estimated_s: float


@router.get("/api/recipes/{recipe_id}/readout")
def get_readout(recipe_id: str, user: CurrentUser, db: DB) -> ReadoutOut:
    """The read-out text for the Preview recipe view, at the user's speaking rate."""
    from app.api.routes.me_data import user_settings
    from app.domain.recipe import Recipe
    from app.engine.templates import plan_seconds, render_plan

    row = db.get(RecipeRow, recipe_id)
    if row is None or row.status == "removed" or (row.status == "hidden" and not user.is_admin):
        raise HTTPException(404, "Not found.")
    rate = user_settings(user.settings).voice_speed
    text = render_plan(Recipe.model_validate(row.body), rate=rate)
    return ReadoutOut(text=text, estimated_s=round(plan_seconds(text, rate), 1))


class Change(BaseModel):
    """One change since the cursor."""

    change_id: int
    recipe_id: str
    #: upsert: add or replace ``recipe``; delete: remove it from the list
    kind: Literal["upsert", "delete"]
    recipe: RecipeCard | None


class SyncOut(BaseModel):
    """Changes since a cursor."""

    changes: list[Change]
    cursor: int
    more: bool


@router.get(
    "/api/sync/recipes", response_model=SyncOut, responses={304: {"description": "No changes"}}
)
def sync(
    request: Request,
    response: Response,
    user: CurrentUser,
    db: DB,
    since: int = Query(default=0, ge=0),
    limit: int = Query(default=200, ge=1, le=500),
) -> Any:
    """Delta sync for polling clients. The cursor is the last change id; ``ETag`` is the newest
    change id overall, so an unchanged database answers ``304`` to ``If-None-Match``."""
    latest = db.scalar(select(func.max(RecipeChange.id))) or 0
    etag = f'W/"recipes-{latest}-{since}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"etag": etag})
    rows = list(
        db.scalars(
            select(RecipeChange)
            .where(RecipeChange.id > since)
            .order_by(RecipeChange.id)
            .limit(limit + 1)
        )
    )
    more = len(rows) > limit
    rows = rows[:limit]
    # Coalesce: only the newest change per recipe matters to the client.
    newest: dict[str, RecipeChange] = {}
    for ch in rows:
        newest[ch.recipe_id] = ch
    changes = []
    for ch in sorted(newest.values(), key=lambda c: c.id):
        r = db.get(RecipeRow, ch.recipe_id)
        visible = r is not None and r.status == "visible"
        kind: Literal["upsert", "delete"] = (
            "upsert" if (ch.kind == "upsert" and visible) else "delete"
        )
        changes.append(
            Change(
                change_id=ch.id,
                recipe_id=ch.recipe_id,
                kind=kind,
                recipe=card(r) if kind == "upsert" and r is not None else None,
            )
        )
    cursor = rows[-1].id if rows else since
    response.headers["etag"] = etag
    return SyncOut(changes=changes, cursor=cursor, more=more)


class ReportIn(BaseModel):
    """A report about a recipe."""

    reason: str = Field(min_length=3, max_length=1000)


@router.post("/api/recipes/{recipe_id}/report", status_code=201)
def report(
    recipe_id: str, body: ReportIn, request: Request, user: CurrentUser, db: DB
) -> dict[str, str]:
    """Flag a recipe for moderation (rate-limited per user)."""
    get_limiter(request).hit("report", user.id, get_settings(request).report_rate_per_hour, 3600)
    row = db.get(RecipeRow, recipe_id)
    if row is None or row.status == "removed":
        raise HTTPException(404, "Not found.")
    rep = RecipeReport(recipe_id=recipe_id, user_id=user.id, reason=body.reason.strip())
    db.add(rep)
    db.add(
        AuditLog(
            actor_id=user.id, action="recipe_reported", target_type="recipe", target_id=recipe_id
        )
    )
    db.flush()
    return {"id": rep.id}


class StaplesIn(BaseModel):
    """The ingredients assumed to always be on hand."""

    staples: list[str] = Field(max_length=50)


@router.get("/api/me/staples")
def get_staples(user: CurrentUser) -> StaplesIn:
    """Current staples."""
    return StaplesIn(staples=staples_of(user))


@router.put("/api/me/staples")
def put_staples(body: StaplesIn, user: CurrentUser, db: DB) -> StaplesIn:
    """Replace the staples."""
    clean = sorted({s.strip().lower() for s in body.staples if s.strip()})
    user.settings = {**(user.settings or {}), "staples": clean}
    db.add(user)
    return StaplesIn(staples=clean)
