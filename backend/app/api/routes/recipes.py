"""``/api/recipes``: duplicate check and commit (B3); list, detail, sync, report (B4)."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError

from app.auth.deps import DB, CurrentUser, get_limiter
from app.db.models import Recipe as RecipeRow
from app.domain.recipe import Recipe
from app.recipes.canonical import CanonicalName, canonicalize, canonicalize_llm
from app.recipes.dedupe import DedupeResult, find_duplicates
from app.recipes.loader import resolve_grams
from app.recipes.store import DuplicateRecipe, candidates, commit_recipe
from app.units.density import load_density_table

router = APIRouter(prefix="/api/recipes", tags=["recipes"])


class MatchOut(BaseModel):
    """An existing recipe that looks like the new one."""

    id: str
    title: str
    canonical_name: str
    outcome: str
    reason: str
    name_score: float
    embedding_score: float


class CheckOut(BaseModel):
    """Duplicate check result."""

    outcome: Literal["strong", "ambiguous", "none"]
    canonical_name: str
    canonical_key: str
    removed_words: list[str]
    matches: list[MatchOut]


class CheckIn(BaseModel):
    """A draft to check."""

    recipe: dict[str, Any]


class CommitIn(BaseModel):
    """Commit a reviewed draft."""

    recipe: dict[str, Any]
    #: add = a new dish; variant = "this recipe is genuinely different" (needs ``variant_name``).
    decision: Literal["add", "variant"] = "add"
    variant_name: str | None = Field(default=None, max_length=120)
    variant_of: str | None = None
    #: The user saw an "ambiguous" result and chose to add anyway.
    acknowledge_ambiguous: bool = False


class CommitOut(BaseModel):
    """The committed recipe."""

    id: str
    canonical_key: str
    canonical_name: str
    variant_of: str | None


def _recipe(data: dict[str, Any]) -> Recipe:
    try:
        r = Recipe.model_validate(data)
    except ValidationError as e:
        raise HTTPException(
            422,
            {
                "code": "invalid_recipe",
                "errors": e.errors(include_url=False, include_context=False),
            },
        ) from e
    resolved, _ = resolve_grams(r, load_density_table())
    return resolved


def _check_out(res: DedupeResult) -> CheckOut:
    return CheckOut(
        outcome=res.outcome,
        canonical_name=res.canonical.name,
        canonical_key=res.canonical.key,
        removed_words=res.canonical.removed,
        matches=[
            MatchOut(
                id=m.candidate.id,
                title=m.candidate.title,
                canonical_name=m.candidate.name,
                outcome=m.outcome,
                reason=m.reason,
                name_score=round(m.name_score, 1),
                embedding_score=round(m.emb_score, 3),
            )
            for m in res.matches
        ],
    )


async def _canonical(request: Request, title: str) -> CanonicalName:
    client = getattr(request.app.state, "llm_client", None)
    if client is None:
        return canonicalize(title)
    return await canonicalize_llm(title, client)


@router.post("/check")
async def check(body: CheckIn, request: Request, user: CurrentUser, db: DB) -> CheckOut:
    """Canonical name and duplicate outcome for a draft (nothing is saved)."""
    r = _recipe(body.recipe)
    canon = await _canonical(request, r.title)
    res = find_duplicates(canon, [i.name for i in r.ingredients], candidates(db))
    return _check_out(res)


@router.post("", status_code=201, response_model=CommitOut, responses={409: {"model": CheckOut}})
async def commit(body: CommitIn, request: Request, user: CurrentUser, db: DB) -> Any:
    """Add a recipe to the shared database after the duplicate check.

    - strong match -> 409 (offer to discard the new one, or declare it a variant);
    - ambiguous -> 409 unless ``acknowledge_ambiguous``;
    - variant -> needs a distinguishing name whose canonical key is new; stores ``variant_of``;
    - a concurrent commit of the same dish -> 409 strong (unique constraint).
    """
    get_limiter(request).hit("commit", user.id, 30, 3600)
    r = _recipe(body.recipe)
    variant_of = None
    if body.decision == "variant":
        name = (body.variant_name or "").strip()
        if not name:
            raise HTTPException(
                422,
                {
                    "code": "variant_name_required",
                    "message": "Give the recipe a distinguishing name, for "
                    "example “Apple Pie (Deep Dish)”.",
                },
            )
        canon = canonicalize(name)
        cands = candidates(db)
        # The distinguishing words must survive canonicalization: "Easy Apple Pie" isn't one.
        if any(c.key == canon.key for c in cands):
            raise HTTPException(
                422,
                {
                    "code": "variant_name_taken",
                    "message": "That name matches an existing recipe. Add a word "
                    "that says what is different, like “Deep Dish” (words like "
                    "“easy” or “best” don't count).",
                },
            )
        if body.variant_of is not None and db.get(RecipeRow, body.variant_of) is None:
            raise HTTPException(
                422, {"code": "unknown_recipe", "message": "Unknown original recipe."}
            )
        r = r.model_copy(update={"title": name})
        variant_of = body.variant_of
    else:
        canon = await _canonical(request, r.title)
        res = find_duplicates(canon, [i.name for i in r.ingredients], candidates(db))
        if res.outcome == "strong" or (
            res.outcome == "ambiguous" and not body.acknowledge_ambiguous
        ):
            return JSONResponse(_check_out(res).model_dump(), status_code=409)
    try:
        row = commit_recipe(db, r, canon, user_id=user.id, variant_of=variant_of)
    except DuplicateRecipe as e:
        ex = e.existing
        out = CheckOut(
            outcome="strong",
            canonical_name=canon.name,
            canonical_key=canon.key,
            removed_words=canon.removed,
            matches=[
                MatchOut(
                    id=ex.id,
                    title=ex.title,
                    canonical_name=ex.canonical_name,
                    outcome="strong",
                    reason="added by someone else just now",
                    name_score=100,
                    embedding_score=1.0,
                )
            ],
        )
        return JSONResponse(out.model_dump(), status_code=409)
    return CommitOut(
        id=row.id,
        canonical_key=row.canonical_key,
        canonical_name=row.canonical_name,
        variant_of=row.variant_of,
    )
