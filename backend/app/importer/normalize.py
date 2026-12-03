"""Raw extraction -> a draft engine ``Recipe`` plus warnings.

Completion conditions are generated automatically and marked ``auto=True`` so the editor shows
"auto-generated, please check":

- **Weight** (``WeightReached``) when the step adds exactly one ingredient whose grams are known
  (at least 5 g, below that the engine would ask by voice anyway) and that ingredient has not
  been weighed in an earlier step.
- **Timer** (``TimerElapsed``) for waiting and baking steps with a stated duration ("bake 10-12
  minutes" uses the lower bound, "rest 1 hour").
- **Mixing** (``MixingDone``) for mix / whisk / beat / stir / fold / cream steps, with default
  min/max windows by verb (heuristic detector defaults; tune per recipe later).
- **Voice confirm** otherwise.
"""

from __future__ import annotations

import contextlib
import hashlib
import re
from dataclasses import dataclass, field

from app.domain.conditions import (
    CompletionCondition,
    MixingDone,
    TimerElapsed,
    VoiceConfirm,
    WeightReached,
)
from app.domain.recipe import ActionType, Category, Ingredient, Recipe, Source, Step
from app.importer.ingredients import ParsedIngredient, lookup_name, parse_ingredient
from app.importer.raw import RawRecipe
from app.units.convert import UnknownUnitError, normalize_unit
from app.units.density import DensityTable, grams_for, load_density_table

_MIX = {
    "cream": (60, 240),
    "beat": (45, 240),
    "whisk": (20, 120),
    "mix": (20, 120),
    "stir": (10, 90),
    "fold": (15, 90),
    "combine": (15, 90),
    "knead": (240, 900),
    "toss": (15, 90),
}
_ADD = re.compile(
    r"^(?:add|pour|sprinkle|stir in|mix in|fold in|whisk in|measure|put|place|"
    r"tip|drop|spoon|melt)\b",
    re.I,
)
_WAIT = re.compile(
    r"\b(?:rest|chill|refrigerate|cool|let (?:it |the \w+ )?(?:sit|stand|rest|rise|cool)|"
    r"rise|proof|marinate|set aside for)\b",
    re.I,
)
_HEAT = re.compile(
    r"\b(?:bake|roast|preheat|cook|fry|simmer|boil|grill|toast|saut[ée]|broil|heat)\b", re.I
)
_DUR = re.compile(
    r"(\d+(?:\.\d+)?)(?:\s*(?:-|–|to)\s*(\d+(?:\.\d+)?))?\s*"
    r"(hours?|hrs?|minutes?|mins?|seconds?|secs?)\b",
    re.I,
)
#: "until golden brown", "until a toothpick comes out clean" (what done looks like).
_UNTIL = re.compile(r"\buntil\s+([^.,;]{3,60})", re.I)
_DESSERT = re.compile(
    r"\b(?:dessert|cake|cookie|pie|tart|brownie|muffin|cupcake|pudding|crumble|"
    r"sweet|ice cream|cheesecake|pastry|biscuit|scone|fudge|candy|sugar cookie)",
    re.I,
)
_SAVORY = re.compile(
    r"\b(?:main|dinner|lunch|soup|stew|salad|savou?ry|side|pasta|curry|chicken|"
    r"beef|pork|fish|vegetable|pizza|sauce|appetizer|starter|onion|garlic)",
    re.I,
)
_SWEET_ING = re.compile(r"\b(?:sugar|chocolate|honey|maple syrup|cocoa|vanilla|jam|caramel)", re.I)
_TO_TASTE = re.compile(r"\bto taste\b|\bfor serving\b|\boptional\b|\bas needed\b", re.I)
STAPLE_NO_QTY = {"salt", "pepper", "black pepper", "water", "oil", "ice"}
#: Defence in depth against injected content: never put these in a recipe.
#: Step types for steps that are not a weighed add, a timer or a mix (checked in this order).
_SETUP = re.compile(
    r"\b(?:preheat|line|grease|prepare|set out|get out|set up|butter (?:a|the) (?:pan|dish|tin))\b",
    re.I,
)
_SHAPE = re.compile(
    r"\b(?:shape|roll|scoop|form|knead|pipe|divide|portion|press|flatten|"
    r"drop (?:rounded|by|heaping)|cut out|crimp|fill the)\b",
    re.I,
)
_FINISH = re.compile(
    r"\b(?:serve|enjoy|garnish|store|cool completely|transfer to (?:a )?(?:wire )?racks?|"
    r"move to (?:a )?(?:wire )?racks?|slice|plate)\b",
    re.I,
)
NON_FOOD = re.compile(
    r"\b(?:bleach|detergent|ammonia|drain cleaner|antifreeze|rat poison|"
    r"pesticide|gasoline|petrol|kerosene|lighter fluid|paint thinner|"
    r"window cleaner|dish ?soap|laundry)\b",
    re.I,
)


@dataclass(frozen=True)
class Warning_:
    """Something a human should check."""

    code: str
    message: str
    field: str = ""
    ref: str = ""


@dataclass
class Draft:
    """A draft recipe ready for the editor."""

    recipe: Recipe
    warnings: list[Warning_] = field(default_factory=list)
    method: str = "heuristic"
    parsed: list[ParsedIngredient] = field(default_factory=list)


def _plain(text: str) -> str:
    """Typographic quotes and dashes to plain ASCII; collapse spaces."""
    table: dict[str, str | int | None] = {
        "\u2019": "'",
        "\u2018": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2013": "-",
        "\u2014": "-",
    }
    t = text.translate(str.maketrans(table))
    return " ".join(t.split())


def slugify(text: str, sep: str = "_") -> str:
    """ascii slug."""
    s = re.sub(r"[^a-z0-9]+", sep, text.lower()).strip(sep)
    return s or "recipe"


def _ing_id(name: str, used: set[str]) -> str:
    base = slugify(name)[:40] or "item"
    i, cand = 2, base
    while cand in used:
        cand, i = f"{base}_{i}", i + 1
    used.add(cand)
    return cand


def _duration_range(text: str) -> tuple[float, float | None] | None:
    """The first duration in ``text`` as (low, high) seconds; high is None unless a range
    ("9 to 11 minutes", "25-30 min")."""
    m = _DUR.search(text)
    if not m:
        return None
    u = m.group(3).lower()
    mult = 3600 if u.startswith("h") else 60 if u.startswith("m") else 1
    low = float(m.group(1)) * mult
    high = float(m.group(2)) * mult if m.group(2) else None
    return low, (high if high is not None and high > low else None)


def _duration_s(text: str) -> float | None:
    rng = _duration_range(text)
    return None if rng is None else rng[0]


def _done_cue(text: str) -> str | None:
    """What done looks like, from "... until golden brown"."""
    m = _UNTIL.search(text)
    return m.group(1).strip().rstrip(".") if m else None


def _key_words(name: str) -> list[str]:
    words = [w for w in re.findall(r"[a-z]+", name.lower()) if len(w) > 2]
    stop = {
        "and",
        "the",
        "for",
        "large",
        "small",
        "medium",
        "fresh",
        "softened",
        "melted",
        "unsalted",
        "salted",
        "packed",
        "chopped",
        "room",
        "temperature",
        "plus",
        "extra",
    }
    return [w for w in words if w not in stop]


def _mentions(step: str, ing: Ingredient) -> bool:
    words = _key_words(ing.name)
    if not words:
        return False
    low = step.lower()
    head = words[-1]
    stems = {head, head.rstrip("s"), head + "s"}
    return any(re.search(rf"\b{re.escape(s)}\b", low) for s in stems)


def _categories(raw: RawRecipe) -> list[Category]:
    hay = " ".join([raw.title, *raw.categories, *raw.keywords])
    ing_text = " ".join(raw.ingredients)
    sweet = bool(_SWEET_ING.search(ing_text)) and not _SAVORY.search(ing_text)
    cats: list[Category] = []
    for c in raw.categories:
        with contextlib.suppress(ValueError):
            cats.append(Category(c.strip().lower()))
    if (
        _DESSERT.search(hay) or (sweet and not _SAVORY.search(hay))
    ) and Category.DESSERT not in cats:
        cats.append(Category.DESSERT)
    elif _SAVORY.search(hay) and Category.SAVORY not in cats and Category.DESSERT not in cats:
        cats.append(Category.SAVORY)
    return cats


FLAGGED_TEXT = (
    "Flagged: this step of the source mentioned a non-food item, so its text was removed. "
    "Check the source and rewrite or delete this step."
)
FLAGGED_SPOKEN = "This step was flagged as unsafe to follow. Check the recipe before you go on."


def step_type(text: str) -> ActionType:
    """The type of a step that is not a weighed add, a timer or a mix (deterministic)."""
    if _SETUP.search(text):
        return ActionType.SETUP
    if _SHAPE.search(text):
        return ActionType.SHAPE
    if _FINISH.search(text):
        return ActionType.FINISH
    if _ADD.search(text):
        return ActionType.ADD
    if _HEAT.search(text):
        return ActionType.COOK
    if _WAIT.search(text):
        return ActionType.WAIT
    return ActionType.SETUP if re.match(r"(?i)\s*(?:in|on|using) a\b", text) else ActionType.FINISH


def build_draft(
    raw: RawRecipe,
    rewritten: list[str],
    *,
    url: str | None = None,
    file_name: str | None = None,
    site: str = "",
    table: DensityTable | None = None,
) -> Draft:
    """Normalize ``raw`` (with already-rewritten instructions) into a draft ``Recipe``."""
    table = table or load_density_table()
    warnings: list[Warning_] = []
    used: set[str] = set()
    ings: list[Ingredient] = []
    parsed = []
    for line in raw.ingredients:
        if not line.strip():
            continue
        if NON_FOOD.search(line):
            warnings.append(
                Warning_(
                    "non_food_item",
                    f"“{line[:80]}” is not food and was left out. Check this source carefully.",
                    "ingredients",
                )
            )
            continue
        parsed.append(parse_ingredient(line))
    for p in parsed:
        iid = _ing_id(p.name, used)
        grams = p.grams
        unit = p.unit
        if unit is not None:
            try:
                normalize_unit(unit)
            except UnknownUnitError:
                unit = None
        if grams is None and p.quantity is not None:
            res = grams_for(lookup_name(p.name), p.quantity, unit, table, is_range=p.is_range)
            if res is not None:
                grams = round(res.grams, 1)
            elif not _TO_TASTE.search(p.raw):
                warnings.append(
                    Warning_(
                        "unknown_density",
                        f"No reliable weight for “{p.name}”; this step will be confirmed by voice.",
                        "ingredients",
                        iid,
                    )
                )
        if (
            p.quantity is None
            and not _TO_TASTE.search(p.raw)
            and p.name.lower() not in STAPLE_NO_QTY
        ):
            warnings.append(
                Warning_("missing_quantity", f"No amount found for “{p.raw}”.", "ingredients", iid)
            )
        if p.is_range:
            warnings.append(
                Warning_(
                    "range_quantity",
                    f"“{p.raw}” is a range; the lower amount is used.",
                    "ingredients",
                    iid,
                )
            )
        ings.append(
            Ingredient(
                id=iid, name=p.name[:200], quantity=p.quantity, unit=unit, grams=grams, notes=p.note
            )
        )
    steps: list[Step] = []
    weighed: set[str] = set()
    texts: list[str] = []
    flagged: set[int] = set()
    for i, t in enumerate(rewritten):
        source = raw.instructions[i] if i < len(raw.instructions) else ""
        if not t.strip():
            t = re.sub(r"\s+", " ", source).strip()  # a rewrite that lost the step: the source
        if not t:
            continue  # nothing in the source either
        if NON_FOOD.search(t) or NON_FOOD.search(source):
            # Kept (the step count matches the source) but never read out as an instruction.
            flagged.add(len(texts) + 1)
        texts.append(t)
    for k, text in enumerate(texts, 1):
        if k in flagged:
            warnings.append(
                Warning_(
                    "non_food_item",
                    f"Step {k} mentions a non-food item. It is kept but flagged and will not be "
                    "read out as an instruction. Check this source carefully.",
                    "steps",
                    f"s{k}",
                )
            )
            steps.append(
                Step(
                    id=f"s{k}",
                    order=k,
                    # The hazardous text itself is never copied into the recipe.
                    instruction_text=FLAGGED_TEXT,
                    spoken_text=FLAGGED_SPOKEN,
                    action_type=ActionType.SETUP,
                    completion=VoiceConfirm(auto=True),
                )
            )
            continue
        refs = [i for i in ings if _mentions(text, i)]
        verb = (re.findall(r"[a-z]+", text.lower()) or [""])[0]
        cond: CompletionCondition
        action = ActionType.FINISH
        spoken = text.replace("{", "(").replace("}", ")")
        dur = _duration_s(text)
        mix_verb = next((v for v in _MIX if re.search(rf"\b{v}\b", text.lower())), None)
        add_refs = [i for i in refs if i.id not in weighed]
        if _ADD.search(text) and len(add_refs) == 1 and (add_refs[0].grams or 0) >= 5:
            ing = add_refs[0]
            weighed.add(ing.id)
            cond, action = WeightReached(auto=True), ActionType.ADD
            spoken = "Add {grams} grams of {ingredient}."
            refs = [ing]
        elif dur is not None and (_WAIT.search(text) or _HEAT.search(text)) and dur >= 30:
            rng = _duration_range(text)
            high = rng[1] if rng else None
            cond = TimerElapsed(seconds=dur, max_seconds=high, label=None, auto=True)
            action = ActionType.WAIT if _WAIT.search(text) else ActionType.COOK
        elif (mix_verb is not None and verb in _MIX) or (mix_verb and not _ADD.search(text)):
            lo, hi = _MIX[mix_verb or "mix"]
            cond, action = MixingDone(min_seconds=lo, max_seconds=hi, auto=True), ActionType.MIX
        else:
            cond = VoiceConfirm(auto=True)
            action = step_type(text)
        steps.append(
            Step(
                id=f"s{k}",
                order=k,
                instruction_text=text,
                spoken_text=spoken,
                action_type=action,
                ingredient_refs=[i.id for i in refs],
                completion=cond,
                done_cue=_done_cue(text) if isinstance(cond, TimerElapsed) else None,
            )
        )
    if not steps:
        from app.importer.errors import ImportRejected

        raise ImportRejected("no_recipe", "Couldn't find any recipe steps on that page.")
    for name, conf in raw.confidence.items():
        if conf < 0.6:
            warnings.append(
                Warning_(
                    "low_confidence",
                    f"The {name} were found heuristically; please check them.",
                    name,
                )
            )
    servings = raw.servings
    if servings is None:
        servings = 4
        warnings.append(Warning_("missing_servings", "No servings found; set to 4.", "servings"))
    timer_min = (
        sum(s.completion.seconds for s in steps if isinstance(s.completion, TimerElapsed)) / 60
    )
    total = (
        raw.total_minutes if raw.total_minutes is not None else round(timer_min + 5 * len(steps), 1)
    )
    if raw.total_minutes is None:
        warnings.append(Warning_("estimated_time", "Total time was estimated.", "total_time"))
    cats = _categories(raw)
    if not cats:
        warnings.append(
            Warning_("no_category", "Choose a category (dessert or savory).", "categories")
        )
    auto = sum(1 for s in steps if getattr(s.completion, "auto", False))
    warnings.append(
        Warning_(
            "auto_conditions",
            f"{auto} step completion rules were generated automatically; please check them.",
            "steps",
        )
    )
    author = (raw.author or "").strip()
    attribution = ", ".join(x for x in (author, site) if x) or (site or file_name or "Unknown")
    digest = hashlib.sha1((url or file_name or raw.title).encode()).hexdigest()[:8]
    recipe = Recipe(
        id=f"{slugify(raw.title)[:40]}_{digest}",
        title=_plain(raw.title)[:300],
        canonical_key=slugify(raw.title)[:120],
        description=raw.description[:500],
        servings=servings,
        categories=cats,
        tags=[k.lower() for k in raw.keywords[:10]],
        source=Source(url=url, file_name=file_name, attribution=attribution[:300]),
        ingredients=ings,
        steps=steps,
        total_time_minutes=float(total),
        active_time_minutes=min(float(total), round(5.0 * len(steps), 1)),
    )
    return Draft(recipe, warnings, raw.method, parsed)
