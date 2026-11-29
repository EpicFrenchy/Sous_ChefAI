"""Account-level data tools: export everything, delete my data, printable markers, voices.

- ``GET /api/me/export``: a zip of JSON (account, settings, pantry, tags, recordings metadata,
  sessions with notes and engine logs, recipes you added). Videos are not included: they live in
  your browser (or as cloud copies you can download from Home).
- ``POST /api/me/delete-data``: removes all personal data but keeps the account. Shared recipes
  stay in the shared list. Files on the server (session logs, cloud copies) are deleted too.
"""

from __future__ import annotations

import io
import json
import shutil
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request, Response
from sqlalchemy import delete, select

from app.auth.deps import DB, CurrentUser, get_limiter, get_settings
from app.config import APP_NAME, Settings
from app.db.models import (
    AuditLog,
    ContainerTag,
    CookingSessionRow,
    PantryItem,
    RecordingMetadata,
    SessionNote,
    User,
)
from app.db.models import Recipe as RecipeRow
from app.vision.marker_sheet import pdf_bytes
from app.voice.models import PIPER_VOICES

router = APIRouter(tags=["me"])

#: Voices offered to users. Only voices whose training data allows product use are listed
#: (``en_US-joe-medium`` is CC0); the other downloaded voices are test-only.
PRODUCT_VOICES = {"en_US-joe-medium": "Joe (US English)"}


def _json(obj: Any) -> str:
    return json.dumps(obj, indent=2, default=str, ensure_ascii=False)


@router.get("/api/me/voices")
def voices(user: CurrentUser) -> list[dict[str, str]]:
    """Voices the assistant can speak with."""
    return [{"id": k, "label": v} for k, v in PRODUCT_VOICES.items() if k in PIPER_VOICES]


@router.get("/api/me/export")
def export(request: Request, user: CurrentUser, db: DB) -> Response:
    """Everything stored about you, as a zip of JSON files."""
    get_limiter(request).hit("export", user.id, 10, 3600)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(
            "README.txt",
            f"{APP_NAME} data export for {user.email}, {datetime.now(UTC):%Y-%m-%d %H:%M} UTC.\n"
            "Videos are not included: they are stored in your browser. Session logs are the "
            "engine's JSONL logs (replayable with app.storage.replay).\n",
        )
        z.writestr(
            "account.json",
            _json({"id": user.id, "email": user.email, "display_name": user.display_name,
                   "created_at": user.created_at}),
        )  # fmt: skip
        z.writestr("settings.json", _json(user.settings or {}))
        pantry = db.scalars(select(PantryItem).where(PantryItem.user_id == user.id))
        z.writestr("pantry.json", _json([{"name": p.name} for p in pantry]))
        tags = db.scalars(select(ContainerTag).where(ContainerTag.user_id == user.id))
        z.writestr(
            "container_tags.json",
            _json([{"marker_id": t.marker_id, "ingredient": t.ingredient, "label": t.label}
                   for t in tags]),
        )  # fmt: skip
        recs = db.scalars(select(RecordingMetadata).where(RecordingMetadata.user_id == user.id))
        z.writestr(
            "recordings.json",
            _json([{"id": r.id, "name": r.name, "session_id": r.session_id,
                    "duration_s": r.duration_s, "size_bytes": r.size_bytes, "mime": r.mime,
                    "storage": r.storage} for r in recs]),
        )  # fmt: skip
        sessions = list(
            db.scalars(select(CookingSessionRow).where(CookingSessionRow.user_id == user.id))
        )
        notes = {
            n.session_id: n
            for n in db.scalars(select(SessionNote).where(SessionNote.user_id == user.id))
        }
        out = []
        for s in sessions:
            n = notes.get(s.id)
            out.append(
                {"id": s.id, "recipe": s.recipe_title, "mode": s.mode, "status": s.status,
                 "started_at": s.started_at, "ended_at": s.ended_at,
                 "capabilities": s.capabilities,
                 "notes": {"metrics": n.metrics, "narrative": n.narrative} if n else None}
            )  # fmt: skip
            if s.log_path and Path(s.log_path).is_file():
                z.write(s.log_path, f"session_logs/{s.id}.jsonl")
        z.writestr("sessions.json", _json(out))
        added = db.scalars(select(RecipeRow).where(RecipeRow.created_by == user.id))
        z.writestr(
            "recipes_added.json",
            _json([{"id": r.id, "title": r.title, "status": r.status, "body": r.body}
                   for r in added]),
        )  # fmt: skip
    stamp = datetime.now(UTC).strftime("%Y%m%d")
    return Response(
        buf.getvalue(),
        media_type="application/zip",
        headers={"content-disposition": f'attachment; filename="my-data-{stamp}.zip"'},
    )


def delete_personal_files(settings: Settings, user: User, db: DB) -> None:
    """Session logs and uploaded recordings of a user (before their rows go)."""
    for s in db.scalars(select(CookingSessionRow).where(CookingSessionRow.user_id == user.id)):
        if s.log_path:
            Path(s.log_path).unlink(missing_ok=True)
    shutil.rmtree(settings.upload_dir / user.id, ignore_errors=True)
    shutil.rmtree(settings.session_log_dir / user.id, ignore_errors=True)


@router.post("/api/me/delete-data", status_code=204)
def delete_data(request: Request, user: CurrentUser, db: DB) -> Response:
    """Delete all personal data and keep the account (sign-in still works)."""
    cooking = getattr(request.app.state, "cooking", None)
    if cooking is not None:
        for sid, owner in list(cooking.owners.items()):
            if owner == user.id:
                cooking.sessions.pop(sid, None)
                cooking.owners.pop(sid, None)
    delete_personal_files(get_settings(request), user, db)
    for model in (SessionNote, RecordingMetadata, CookingSessionRow, PantryItem, ContainerTag):
        db.execute(delete(model).where(model.user_id == user.id))
    user.settings = {}
    db.add(AuditLog(actor_id=user.id, action="data_deleted", target_type="user", target_id=user.id))
    db.commit()
    return Response(status_code=204)


@router.get("/api/markers.pdf")
def markers_pdf(
    user: CurrentUser,
    db: DB,
    ids: str = Query(default="", max_length=200, description="comma-separated marker ids"),
    size_mm: float = Query(default=50, ge=15, le=150),
) -> Response:
    """Printable markers: your tagged containers (or the given ids), labelled with contents."""
    labels = {
        t.marker_id: t.label or t.ingredient
        for t in db.scalars(select(ContainerTag).where(ContainerTag.user_id == user.id))
    }
    try:
        wanted = sorted({int(x) for x in ids.split(",") if x.strip()}) or sorted(labels)
    except ValueError as e:
        raise HTTPException(422, "ids must be numbers") from e
    if not wanted or any(not 0 <= i < 50 for i in wanted):
        raise HTTPException(422, "Choose marker ids between 0 and 49.")
    data = pdf_bytes([(i, labels.get(i, "(spare)")) for i in wanted[:50]], size_mm)
    return Response(
        data,
        media_type="application/pdf",
        headers={"content-disposition": 'inline; filename="markers.pdf"'},
    )
