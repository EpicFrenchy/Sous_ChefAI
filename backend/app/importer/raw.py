"""``RawRecipe``: what an extractor found, before normalization into the engine's ``Recipe``."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

Method = Literal["jsonld", "llm", "heuristic"]


class RawRecipe(BaseModel):
    """Extracted fields (strings as found; nothing computed yet)."""

    title: str = Field(max_length=300)
    description: str = Field(default="", max_length=2000)
    ingredients: list[str] = Field(default_factory=list, max_length=200)
    instructions: list[str] = Field(default_factory=list, max_length=200)
    servings: int | None = Field(default=None, ge=1, le=200)
    total_minutes: float | None = Field(default=None, ge=0, le=60 * 48)
    categories: list[str] = Field(default_factory=list, max_length=20)
    keywords: list[str] = Field(default_factory=list, max_length=50)
    author: str | None = Field(default=None, max_length=200)
    method: Method = "heuristic"
    #: 0..1 per field name; below 0.6 becomes a warning.
    confidence: dict[str, float] = Field(default_factory=dict)
