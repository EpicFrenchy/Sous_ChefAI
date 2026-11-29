"""``/api/recipes/import``: link or PDF -> draft recipe + warnings (nothing is saved yet)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field

from app.auth.deps import DB, CurrentUser, get_limiter, get_settings
from app.db.models import AuditLog
from app.importer.errors import ImportRejected
from app.importer.fetch import SafeFetcher
from app.importer.normalize import Draft
from app.importer.pdf import MAX_BYTES
from app.importer.pipeline import import_link, import_pdf

router = APIRouter(prefix="/api/recipes/import", tags=["import"])


class LinkIn(BaseModel):
    """A link to import."""

    url: str = Field(min_length=8, max_length=2000)


class WarningOut(BaseModel):
    """Something the user should check."""

    code: str
    message: str
    field: str = ""
    ref: str = ""


class DraftOut(BaseModel):
    """A draft recipe (the engine's Recipe JSON) plus warnings."""

    recipe: dict[str, Any]
    warnings: list[WarningOut]
    method: str


def draft_out(d: Draft) -> DraftOut:
    """Serialize a draft."""
    return DraftOut(
        recipe=d.recipe.model_dump(mode="json"),
        method=d.method,
        warnings=[
            WarningOut(code=w.code, message=w.message, field=w.field, ref=w.ref) for w in d.warnings
        ],
    )


def fetcher_for(request: Request) -> SafeFetcher:
    """The fetcher (tests may install one on ``app.state.fetcher``)."""
    f: SafeFetcher | None = getattr(request.app.state, "fetcher", None)
    if f is not None:
        return f
    return SafeFetcher(allow_private=get_settings(request).import_allow_private)


def _limit(request: Request, user_id: str) -> None:
    get_limiter(request).hit("import", user_id, get_settings(request).import_rate_per_hour, 3600)


def _fail(e: ImportRejected) -> HTTPException:
    return HTTPException(422, {"code": e.code, "message": e.message})


@router.post("/link")
async def import_from_link(body: LinkIn, request: Request, user: CurrentUser, db: DB) -> DraftOut:
    """Fetch a page (SSRF-protected, robots.txt honoured) and draft a recipe from it."""
    _limit(request, user.id)
    try:
        draft = await import_link(
            body.url.strip(),
            fetcher_for(request),
            client=getattr(request.app.state, "llm_client", None),
        )
    except ImportRejected as e:
        db.add(
            AuditLog(
                actor_id=user.id,
                action="import_rejected",
                target_type="url",
                target_id=body.url[:64],
                data={"code": e.code},
            )
        )
        raise _fail(e) from e
    return draft_out(draft)


@router.post("/pdf")
async def import_from_pdf(
    request: Request, user: CurrentUser, file: Annotated[UploadFile, File()]
) -> DraftOut:
    """Draft a recipe from an uploaded PDF (10 MB / 30 pages max)."""
    _limit(request, user.id)
    data = await file.read(MAX_BYTES + 1)
    try:
        draft = await import_pdf(
            data,
            (file.filename or "recipe.pdf")[:255],
            client=getattr(request.app.state, "llm_client", None),
        )
    except ImportRejected as e:
        raise _fail(e) from e
    return draft_out(draft)
