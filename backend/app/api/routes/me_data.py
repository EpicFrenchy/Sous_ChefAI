"""Per-user data: settings, pantry, container tags, recording metadata. Every query is scoped to the
signed-in user; another user's ids are indistinguishable from missing ones (404)."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.auth.deps import DB, CurrentUser
from app.db.models import ContainerTag, PantryItem, RecordingMetadata
from app.units.density import normalize_name

router = APIRouter(prefix="/api/me", tags=["me"])


class UserSettings(BaseModel):
    """Preferences (stored in ``users.settings``; staples have their own endpoint)."""

    voice: Literal["en_US-joe-medium"] = "en_US-joe-medium"
    #: Speaking rate (1 = normal); passed to TTS.
    voice_speed: float = Field(default=1.0, ge=0.7, le=1.4)
    #: How much the assistant says (the engine's template verbosity).
    verbosity: Literal["terse", "normal", "detailed"] = "normal"
    units: Literal["metric", "us"] = "metric"
    recording_enabled: bool = True
    #: "local": videos stay in this browser; "cloud": a copy is uploaded through signed URLs.
    recording_storage: Literal["local", "cloud"] = "local"
    #: Read the recipe out before step 1: on, off, or ask first.
    readout: Literal["on", "off", "ask"] = "on"


def user_settings(raw: dict[str, object] | None) -> UserSettings:
    known = {k: v for k, v in (raw or {}).items() if k in UserSettings.model_fields}
    try:
        return UserSettings.model_validate(known)
    except ValueError:
        return UserSettings()


@router.get("/settings")
def get_settings_(user: CurrentUser) -> UserSettings:
    """The user's preferences (defaults filled in)."""
    return user_settings(user.settings)


@router.put("/settings")
def put_settings(body: UserSettings, user: CurrentUser, db: DB) -> UserSettings:
    """Replace the preferences (other keys in ``users.settings``, like staples, are kept)."""
    user.settings = {**(user.settings or {}), **body.model_dump()}
    db.commit()
    return body


class PantryIn(BaseModel):
    """Add an item."""

    name: str = Field(min_length=1, max_length=200)


class PantryOut(BaseModel):
    """A pantry item."""

    id: str
    name: str
    norm_name: str


@router.get("/pantry")
def list_pantry(user: CurrentUser, db: DB) -> list[PantryOut]:
    """The user's pantry."""
    rows = db.scalars(
        select(PantryItem).where(PantryItem.user_id == user.id).order_by(PantryItem.norm_name)
    )
    return [PantryOut(id=r.id, name=r.name, norm_name=r.norm_name) for r in rows]


@router.post("/pantry", status_code=201)
def add_pantry(body: PantryIn, user: CurrentUser, db: DB) -> PantryOut:
    """Add an item (idempotent by normalized name)."""
    norm = normalize_name(body.name)
    row = db.scalar(
        select(PantryItem).where(PantryItem.user_id == user.id, PantryItem.norm_name == norm)
    )
    if row is None:
        row = PantryItem(user_id=user.id, name=body.name.strip(), norm_name=norm)
        db.add(row)
        db.flush()
    return PantryOut(id=row.id, name=row.name, norm_name=row.norm_name)


@router.delete("/pantry/{item_id}", status_code=204)
def delete_pantry(item_id: str, user: CurrentUser, db: DB) -> None:
    """Remove an item."""
    row = db.get(PantryItem, item_id)
    if row is None or row.user_id != user.id:
        raise HTTPException(404, "Not found.")
    db.delete(row)


class TagIn(BaseModel):
    """Assign a marker to an ingredient."""

    marker_id: int = Field(ge=0, le=49)
    ingredient: str = Field(min_length=1, max_length=200)
    label: str = Field(default="", max_length=100)
    tare_g: float | None = Field(default=None, ge=0)


class TagOut(TagIn):
    """A marker assignment."""

    id: str


@router.get("/container-tags")
def list_tags(user: CurrentUser, db: DB) -> list[TagOut]:
    """The user's marker assignments."""
    rows = db.scalars(
        select(ContainerTag).where(ContainerTag.user_id == user.id).order_by(ContainerTag.marker_id)
    )
    return [
        TagOut(
            id=r.id, marker_id=r.marker_id, ingredient=r.ingredient, label=r.label, tare_g=r.tare_g
        )
        for r in rows
    ]


class EffectiveTag(BaseModel):
    """What the camera will read a marker as: the user's tag, else the built-in one."""

    marker_id: int
    ingredient: str
    label: str
    source: Literal["yours", "built-in"]


@router.get("/container-tags/effective")
def effective_tags(user: CurrentUser, db: DB) -> list[EffectiveTag]:
    """``data/containers.json`` overridden by the user's own tags (the cooking registry)."""
    from app.vision.markers import ContainerRegistry

    out = {
        c.marker_id: EffectiveTag(
            marker_id=c.marker_id, ingredient=c.ingredient, label=c.label, source="built-in"
        )
        for c in ContainerRegistry.from_file().containers.values()
    }
    for t in db.scalars(select(ContainerTag).where(ContainerTag.user_id == user.id)):
        out[t.marker_id] = EffectiveTag(
            marker_id=t.marker_id,
            ingredient=t.ingredient,
            label=t.label or t.ingredient,
            source="yours",
        )
    return [out[k] for k in sorted(out)]


@router.put("/container-tags/{marker_id}")
def put_tag(marker_id: int, body: TagIn, user: CurrentUser, db: DB) -> TagOut:
    """Create or replace the assignment of one marker."""
    if body.marker_id != marker_id:
        raise HTTPException(422, "marker_id in the path and body differ.")
    row = db.scalar(
        select(ContainerTag).where(
            ContainerTag.user_id == user.id, ContainerTag.marker_id == marker_id
        )
    )
    if row is None:
        row = ContainerTag(user_id=user.id, marker_id=marker_id, ingredient="")
        db.add(row)
    row.ingredient, row.label, row.tare_g = body.ingredient.strip(), body.label, body.tare_g
    db.flush()
    return TagOut(
        id=row.id,
        marker_id=row.marker_id,
        ingredient=row.ingredient,
        label=row.label,
        tare_g=row.tare_g,
    )


@router.delete("/container-tags/{marker_id}", status_code=204)
def delete_tag(marker_id: int, user: CurrentUser, db: DB) -> None:
    """Remove an assignment."""
    row = db.scalar(
        select(ContainerTag).where(
            ContainerTag.user_id == user.id, ContainerTag.marker_id == marker_id
        )
    )
    if row is None:
        raise HTTPException(404, "Not found.")
    db.delete(row)


class RecordingIn(BaseModel):
    """Metadata of a recording kept on the device."""

    name: str = Field(min_length=1, max_length=300)
    session_id: str | None = None
    duration_s: float = Field(default=0, ge=0)
    size_bytes: int = Field(default=0, ge=0)
    mime: str = Field(default="", max_length=100)


class RecordingOut(RecordingIn):
    """A recording's metadata."""

    id: str
    storage: str
    created_at: datetime


def _rec_out(r: RecordingMetadata) -> RecordingOut:
    return RecordingOut(
        id=r.id,
        name=r.name,
        session_id=r.session_id,
        duration_s=r.duration_s,
        size_bytes=r.size_bytes,
        mime=r.mime,
        storage=r.storage,
        created_at=r.created_at,
    )


@router.get("/recordings")
def list_recordings(user: CurrentUser, db: DB) -> list[RecordingOut]:
    """The user's recordings, newest first."""
    rows = db.scalars(
        select(RecordingMetadata)
        .where(RecordingMetadata.user_id == user.id)
        .order_by(RecordingMetadata.created_at.desc())
    )
    return [_rec_out(r) for r in rows]


@router.post("/recordings", status_code=201)
def add_recording(body: RecordingIn, user: CurrentUser, db: DB) -> RecordingOut:
    """Register a recording's metadata (the video stays on the device)."""
    row = RecordingMetadata(user_id=user.id, **body.model_dump())
    db.add(row)
    db.flush()
    return _rec_out(row)


@router.get("/recordings/{rec_id}")
def get_recording(rec_id: str, user: CurrentUser, db: DB) -> RecordingOut:
    """One recording's metadata."""
    row = db.get(RecordingMetadata, rec_id)
    if row is None or row.user_id != user.id:
        raise HTTPException(404, "Not found.")
    return _rec_out(row)


@router.delete("/recordings/{rec_id}", status_code=204)
def delete_recording(rec_id: str, user: CurrentUser, db: DB) -> None:
    """Forget a recording's metadata."""
    row = db.get(RecordingMetadata, rec_id)
    if row is None or row.user_id != user.id:
        raise HTTPException(404, "Not found.")
    db.delete(row)
