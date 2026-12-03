"""Recipe, Ingredient and Step models."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.domain.conditions import CompletionCondition, Composite, WeightReached, iter_leaves


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ActionType(StrEnum):
    """What kind of step this is (grouping in the overview and the read-out).

    setup: get ready (preheat, line a pan); add: an ingredient goes in; mix; shape: scoop,
    roll, form; cook: on the heat or in the oven; wait: rest, cool, chill; finish: serve,
    move to a rack, store."""

    SETUP = "setup"
    ADD = "add"
    MIX = "mix"
    SHAPE = "shape"
    COOK = "cook"
    WAIT = "wait"
    FINISH = "finish"


#: Step types of older recipes and drafts, read as the current ones.
LEGACY_ACTION_TYPES = {"heat": "cook", "prep": "setup", "other": "finish"}


class Category(StrEnum):
    """Recipe category tags."""

    DESSERT = "dessert"
    SAVORY = "savory"
    BREAKFAST = "breakfast"
    BAKING = "baking"
    SNACK = "snack"
    MAIN = "main"
    SIDE = "side"
    DRINK = "drink"


class Source(_Frozen):
    """Where a recipe came from."""

    url: str | None = None
    file_name: str | None = None
    attribution: str

    @model_validator(mode="after")
    def _one_location(self) -> Source:
        if not (self.url or self.file_name):
            raise ValueError("source needs a url or a file_name")
        return self


class Ingredient(_Frozen):
    """One ingredient line. ``grams`` is computed from quantity/unit via the density table."""

    id: str = Field(pattern=r"^[a-z0-9_]+$")
    name: str
    quantity: float | None = Field(default=None, ge=0)
    unit: str | None = None
    grams: float | None = Field(default=None, ge=0)
    density_key: str | None = None
    notes: str | None = None
    container_tag_id: int | None = Field(default=None, ge=0)


class TimerSpec(_Frozen):
    """A parallel timer a step starts (oven, stovetop). It does not block step flow."""

    id: str
    label: str
    seconds: float = Field(gt=0)


class Step(_Frozen):
    """One recipe step.

    ``spoken_text`` is a deterministic template; placeholders ``{ingredient}``, ``{grams}``,
    ``{quantity}`` and ``{unit}`` are filled from the first referenced ingredient.
    """

    id: str
    order: int = Field(ge=1)
    instruction_text: str
    spoken_text: str
    action_type: ActionType
    ingredient_refs: list[str] = Field(default_factory=list)
    completion: CompletionCondition
    starts_timers: list[TimerSpec] = Field(default_factory=list)
    #: Optional alternate phrasings for "say it differently" (same placeholders as spoken_text).
    spoken_alternates: list[str] = Field(default_factory=list)
    #: What "done" looks like ("golden brown"), from the instruction; used in timer checks.
    done_cue: str | None = None
    #: A timer that runs while the food is away (the bake): started on "start" when the tray is
    #: in, shown with the oven timers, and at the end it alerts and waits for "done" (the tray
    #: is out). It never advances the step by itself.
    background_timer: bool = False

    @field_validator("action_type", mode="before")
    @classmethod
    def _legacy_action_type(cls, v: object) -> object:
        """Older recipes used heat / prep / other."""
        return LEGACY_ACTION_TYPES.get(v, v) if isinstance(v, str) else v

    @model_validator(mode="after")
    def _check_composite(self) -> Step:
        if isinstance(self.completion, Composite):
            kinds = [leaf.kind for leaf in iter_leaves(self.completion)]
            if len(kinds) != len(set(kinds)):
                raise ValueError(f"step {self.id}: composite may contain each kind at most once")
        weight_leaves = [c for c in iter_leaves(self.completion) if isinstance(c, WeightReached)]
        if weight_leaves and not self.ingredient_refs:
            raise ValueError(f"step {self.id}: weight step must reference an ingredient")
        return self


class Recipe(_Frozen):
    """A complete recipe."""

    id: str
    title: str
    canonical_key: str = Field(pattern=r"^[a-z0-9_]+$")
    description: str = ""
    servings: int = Field(ge=1)
    categories: list[Category] = Field(default_factory=list)
    #: Free-form tags (cuisine, diet...). Categories drive the filter chips.
    tags: list[str] = Field(default_factory=list)
    #: Canonical key of the recipe this one is a declared variant of ("genuinely different").
    variant_of: str | None = None
    source: Source
    ingredients: list[Ingredient]
    steps: list[Step] = Field(min_length=1)
    equipment: list[str] = Field(default_factory=list)
    total_time_minutes: float = Field(ge=0)
    active_time_minutes: float = Field(ge=0)

    @model_validator(mode="after")
    def _check_integrity(self) -> Recipe:
        ing_ids = [i.id for i in self.ingredients]
        if len(ing_ids) != len(set(ing_ids)):
            raise ValueError("duplicate ingredient ids")
        step_ids = [s.id for s in self.steps]
        if len(step_ids) != len(set(step_ids)):
            raise ValueError("duplicate step ids")
        orders = [s.order for s in self.steps]
        if orders != list(range(1, len(self.steps) + 1)):
            raise ValueError("step orders must be 1..n in list order")
        known = set(ing_ids)
        for s in self.steps:
            missing = [r for r in s.ingredient_refs if r not in known]
            if missing:
                raise ValueError(f"step {s.id} references unknown ingredients {missing}")
        if self.active_time_minutes > self.total_time_minutes:
            raise ValueError("active time cannot exceed total time")
        return self

    def ingredient(self, ingredient_id: str) -> Ingredient:
        """Look up an ingredient by id."""
        for i in self.ingredients:
            if i.id == ingredient_id:
                return i
        raise KeyError(ingredient_id)
