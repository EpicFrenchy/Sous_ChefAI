"""ORM models. Portable column types only (no Postgres-specific types), so the same schema and
migrations run on SQLite and Postgres. Ids are UUID strings.

The full recipe (steps with completion conditions) is stored as validated ``Recipe`` JSON in
``recipes.body``, so the engine loads it unchanged; ingredients and steps are also normalized
into their own tables for search, pantry matching and editing.

Sync: every change to a shared recipe appends a row to ``recipe_changes``; its autoincrement id
is the monotonic cursor clients poll with.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, ClassVar

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def new_id() -> str:
    """A random UUID string."""
    return str(uuid.uuid4())


def utcnow() -> datetime:
    """Timezone-aware now (the only wall-clock read in the data layer)."""
    return datetime.now(UTC)


class Base(DeclarativeBase):
    """Declarative base."""

    type_annotation_map: ClassVar[dict[Any, Any]] = {dict[str, Any]: JSON, list[str]: JSON}


def _id() -> Mapped[str]:
    return mapped_column(String(36), primary_key=True, default=new_id)


def _ts() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


def _owner() -> Mapped[str]:
    return mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), index=True)


class User(Base):
    """An account."""

    __tablename__ = "users"
    id: Mapped[str] = _id()
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    display_name: Mapped[str] = mapped_column(String(100), default="")
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    #: User preferences (voice, units, recording mode, staples...), validated in the API layer.
    settings: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = _ts()


class RefreshToken(Base):
    """A refresh token (stored hashed). Rotated on every use; reuse revokes the family."""

    __tablename__ = "refresh_tokens"
    id: Mapped[str] = _id()
    user_id: Mapped[str] = _owner()
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    family_id: Mapped[str] = mapped_column(String(36), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = _ts()


class Recipe(Base):
    """A shared recipe."""

    __tablename__ = "recipes"
    id: Mapped[str] = _id()
    canonical_key: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    canonical_name: Mapped[str] = mapped_column(String(200))
    title: Mapped[str] = mapped_column(String(300))
    slug: Mapped[str] = mapped_column(String(160), index=True)
    categories: Mapped[list[str]] = mapped_column(JSON, default=list)
    tags: Mapped[list[str]] = mapped_column(JSON, default=list)
    body: Mapped[dict[str, Any]] = mapped_column(JSON)
    servings: Mapped[int] = mapped_column(Integer, default=1)
    total_time_minutes: Mapped[float] = mapped_column(Float, default=0)
    variant_of: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("recipes.id", ondelete="SET NULL"), nullable=True
    )
    #: visible | hidden | removed
    status: Mapped[str] = mapped_column(String(16), default="visible", index=True)
    created_by: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime] = _ts()
    version: Mapped[int] = mapped_column(Integer, default=1)

    ingredients: Mapped[list[RecipeIngredient]] = relationship(
        cascade="all, delete-orphan", order_by="RecipeIngredient.position"
    )
    steps: Mapped[list[RecipeStep]] = relationship(
        cascade="all, delete-orphan", order_by="RecipeStep.order"
    )
    sources: Mapped[list[RecipeSource]] = relationship(cascade="all, delete-orphan")


class RecipeIngredient(Base):
    """One ingredient line (normalized for search and pantry matching)."""

    __tablename__ = "recipe_ingredients"
    id: Mapped[str] = _id()
    recipe_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("recipes.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(200))
    norm_name: Mapped[str] = mapped_column(String(200), index=True)
    quantity: Mapped[float | None] = mapped_column(Float, nullable=True)
    unit: Mapped[str | None] = mapped_column(String(32), nullable=True)
    grams: Mapped[float | None] = mapped_column(Float, nullable=True)


class RecipeStep(Base):
    """One step (for listing and editing; the authoritative copy is in ``recipes.body``)."""

    __tablename__ = "recipe_steps"
    id: Mapped[str] = _id()
    recipe_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("recipes.id", ondelete="CASCADE"), index=True
    )
    order: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    condition_kind: Mapped[str] = mapped_column(String(32))
    auto: Mapped[bool] = mapped_column(Boolean, default=False)


class RecipeSource(Base):
    """Where a recipe came from (always kept, for attribution)."""

    __tablename__ = "recipe_sources"
    id: Mapped[str] = _id()
    recipe_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("recipes.id", ondelete="CASCADE"), index=True
    )
    url: Mapped[str | None] = mapped_column(Text, nullable=True)
    file_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    attribution: Mapped[str] = mapped_column(String(300))


class RecipeChange(Base):
    """Append-only change log; ``id`` is the sync cursor."""

    __tablename__ = "recipe_changes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    recipe_id: Mapped[str] = mapped_column(String(36), index=True)
    #: upsert | delete
    kind: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = _ts()


class RecipeReport(Base):
    """A user's report of a recipe (flagged content)."""

    __tablename__ = "recipe_reports"
    id: Mapped[str] = _id()
    recipe_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("recipes.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[str] = _owner()
    reason: Mapped[str] = mapped_column(Text)
    resolved: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = _ts()


class PantryItem(Base):
    """An ingredient the user has on hand."""

    __tablename__ = "user_pantry"
    __table_args__ = (UniqueConstraint("user_id", "norm_name"),)
    id: Mapped[str] = _id()
    user_id: Mapped[str] = _owner()
    name: Mapped[str] = mapped_column(String(200))
    norm_name: Mapped[str] = mapped_column(String(200))


class ContainerTag(Base):
    """The user's own marker id -> ingredient assignment."""

    __tablename__ = "user_container_tags"
    __table_args__ = (UniqueConstraint("user_id", "marker_id"),)
    id: Mapped[str] = _id()
    user_id: Mapped[str] = _owner()
    marker_id: Mapped[int] = mapped_column(Integer)
    ingredient: Mapped[str] = mapped_column(String(200))
    label: Mapped[str] = mapped_column(String(100), default="")
    tare_g: Mapped[float | None] = mapped_column(Float, nullable=True)


class CookingSessionRow(Base):
    """One cooking session (the engine log is a JSONL file referenced by ``log_path``)."""

    __tablename__ = "sessions"
    id: Mapped[str] = _id()
    user_id: Mapped[str] = _owner()
    recipe_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("recipes.id", ondelete="SET NULL"), nullable=True
    )
    recipe_title: Mapped[str] = mapped_column(String(300), default="")
    #: sim | hardware
    mode: Mapped[str] = mapped_column(String(16), default="sim")
    capabilities: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    #: running | completed | abandoned
    status: Mapped[str] = mapped_column(String(16), default="running")
    log_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = _ts()
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class SessionNote(Base):
    """Performance notes: metrics computed in code, narrative written from them."""

    __tablename__ = "session_notes"
    id: Mapped[str] = _id()
    session_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("sessions.id", ondelete="CASCADE"), unique=True
    )
    user_id: Mapped[str] = _owner()
    metrics: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    narrative: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    #: pending | ready | failed
    status: Mapped[str] = mapped_column(String(16), default="pending")
    created_at: Mapped[datetime] = _ts()


class RecordingMetadata(Base):
    """Metadata of a recording. The video itself stays on the device unless uploaded."""

    __tablename__ = "recording_metadata"
    id: Mapped[str] = _id()
    user_id: Mapped[str] = _owner()
    session_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("sessions.id", ondelete="SET NULL"), nullable=True
    )
    name: Mapped[str] = mapped_column(String(300))
    duration_s: Mapped[float] = mapped_column(Float, default=0)
    size_bytes: Mapped[int] = mapped_column(Integer, default=0)
    mime: Mapped[str] = mapped_column(String(100), default="")
    #: local (device only) | cloud
    storage: Mapped[str] = mapped_column(String(16), default="local")
    object_key: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_at: Mapped[datetime] = _ts()


class AuditLog(Base):
    """Who did what (moderation and admin actions, account deletion, imports)."""

    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    actor_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    action: Mapped[str] = mapped_column(String(64))
    target_type: Mapped[str] = mapped_column(String(32), default="")
    target_id: Mapped[str] = mapped_column(String(64), default="")
    data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = _ts()
