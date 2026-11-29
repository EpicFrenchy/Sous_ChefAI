"""``/api/admin``: moderation (hide, remove, restore recipes; reports; audit log). Admins only."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select

from app.auth.deps import DB, AdminUser
from app.db.models import AuditLog, RecipeReport
from app.db.models import Recipe as RecipeRow
from app.recipes.store import log_change, touch

router = APIRouter(prefix="/api/admin", tags=["admin"])


class ReportOut(BaseModel):
    """A report."""

    id: str
    recipe_id: str
    recipe_title: str
    reason: str
    resolved: bool
    created_at: datetime


@router.get("/reports")
def reports(admin: AdminUser, db: DB, include_resolved: bool = False) -> list[ReportOut]:
    """Open reports, newest first."""
    stmt = select(RecipeReport).order_by(RecipeReport.created_at.desc())
    if not include_resolved:
        stmt = stmt.where(RecipeReport.resolved.is_(False))
    out = []
    for r in db.scalars(stmt):
        rec = db.get(RecipeRow, r.recipe_id)
        out.append(
            ReportOut(
                id=r.id,
                recipe_id=r.recipe_id,
                recipe_title=rec.title if rec else "",
                reason=r.reason,
                resolved=r.resolved,
                created_at=r.created_at,
            )
        )
    return out


class ModerateIn(BaseModel):
    """A moderation action."""

    action: Literal["hide", "remove", "restore"]
    note: str = ""


@router.post("/recipes/{recipe_id}/moderate")
def moderate(recipe_id: str, body: ModerateIn, admin: AdminUser, db: DB) -> dict[str, str]:
    """Hide (not listed, kept), remove (gone for users) or restore a recipe. Open reports on it
    are resolved; every action is audited and synced to clients."""
    row = db.get(RecipeRow, recipe_id)
    if row is None:
        raise HTTPException(404, "Not found.")
    row.status = {"hide": "hidden", "remove": "removed", "restore": "visible"}[body.action]
    touch(row)
    log_change(db, row.id, "upsert" if body.action == "restore" else "delete")
    for rep in db.scalars(
        select(RecipeReport).where(
            RecipeReport.recipe_id == recipe_id, RecipeReport.resolved.is_(False)
        )
    ):
        rep.resolved = True
    db.add(
        AuditLog(
            actor_id=admin.id,
            action=f"recipe_{body.action}",
            target_type="recipe",
            target_id=recipe_id,
            data={"note": body.note[:500]},
        )
    )
    return {"status": row.status}


class AuditOut(BaseModel):
    """An audit entry."""

    id: int
    actor_id: str | None
    action: str
    target_type: str
    target_id: str
    data: dict[str, Any]
    created_at: datetime


@router.get("/audit")
def audit(
    admin: AdminUser, db: DB, limit: int = Query(default=100, ge=1, le=500)
) -> list[AuditOut]:
    """Recent audit entries."""
    rows = db.scalars(select(AuditLog).order_by(AuditLog.id.desc()).limit(limit))
    return [
        AuditOut(
            id=r.id,
            actor_id=r.actor_id,
            action=r.action,
            target_type=r.target_type,
            target_id=r.target_id,
            data=r.data or {},
            created_at=r.created_at,
        )
        for r in rows
    ]
