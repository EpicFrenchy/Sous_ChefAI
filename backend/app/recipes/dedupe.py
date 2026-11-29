"""Duplicate detection for new recipes against the shared database.

Three signals:
1. **Exact canonical key**. This is also the database's unique constraint, so it holds under
   concurrency.
2. **Fuzzy name** (rapidfuzz on canonical names):
   - ``ratio`` of the sorted tokens, for "strong";
   - ``token_set_ratio`` (subset-friendly: "Apple Pie" vs "Dutch Apple Pie") for "ambiguous".
3. **Embedding cosine** over "name + sorted ingredient names" (``embeddings.py``).

A **dish-noun guard** runs first: when both names contain known dish nouns (pie, crumble,
bread, muffins...) and share none of them, the outcome is "none". "Apple Crumble" is not a
duplicate of "Apple Pie", however similar the ingredients.

Outcomes (thresholds in ``Thresholds``, tuned on ``data/dedupe_eval.jsonl``, report in
``docs/dedupe_report.md``):
- **strong**: same key, or (sorted-name ratio ≥ ``strong_name`` and embedding ≥ ``strong_emb``).
  Show the existing recipe and offer to discard the new one.
- **ambiguous**: subset-name score ≥ ``amb_name``, or embedding ≥ ``amb_emb``. Ask the user.
- **none**: add it.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from rapidfuzz import fuzz

from app.recipes.canonical import CanonicalName, singular
from app.recipes.embeddings import Embedder, cosine, default_embedder, recipe_text

#: Head dish nouns (singular). A different head noun means a different dish.
DISH_NOUNS = {
    "pie",
    "crumble",
    "crisp",
    "cobbler",
    "tart",
    "galette",
    "cake",
    "cupcake",
    "cheesecake",
    "cookie",
    "biscuit",
    "bar",
    "brownie",
    "blondie",
    "bread",
    "loaf",
    "muffin",
    "scone",
    "roll",
    "bun",
    "pancake",
    "waffle",
    "crepe",
    "pudding",
    "custard",
    "mousse",
    "fudge",
    "granola",
    "smoothie",
    "soup",
    "stew",
    "chili",
    "curry",
    "salad",
    "risotto",
    "pasta",
    "lasagna",
    "lasagne",
    "pizza",
    "dough",
    "sauce",
    "gravy",
    "dressing",
    "roast",
    "rib",
    "burger",
    "sandwich",
    "taco",
    "burrito",
    "quiche",
    "omelette",
    "omelet",
    "frittata",
    "casserole",
    "dumpling",
    "noodle",
    "stir",
    "fry",
    "kebab",
    "skewer",
    "wing",
    "nugget",
    "meatball",
    "flatbread",
    "focaccia",
    "bagel",
    "pretzel",
    "donut",
    "doughnut",
    "eclair",
    "macaron",
    "meringue",
    "pavlova",
    "trifle",
    "sorbet",
    "ice",
    "cream",
    "jam",
    "chutney",
    "pickle",
    "hummus",
    "dip",
    "salsa",
    "guacamole",
    "porridge",
    "oatmeal",
    "shortbread",
    "strudel",
    "turnover",
    "danish",
    "croissant",
    "brioche",
    "tea",
    "lemonade",
    "punch",
}
#: Treated as the same head noun.
SAME_HEAD = {"loaf": "bread", "lasagne": "lasagna", "omelet": "omelette", "doughnut": "donut"}


def dish_nouns(key: str) -> set[str]:
    """All dish nouns in a canonical key, normalized ("shortbread_cookie" -> both)."""
    out = set()
    for w in key.split("_"):
        w = singular(w)
        if w in DISH_NOUNS:
            out.add(SAME_HEAD.get(w, w))
    return out


def head_noun(key: str) -> str | None:
    """The last dish noun in a canonical key, normalized."""
    for w in reversed(key.split("_")):
        w = singular(w)
        if w in DISH_NOUNS:
            return SAME_HEAD.get(w, w)
    return None


@dataclass(frozen=True)
class Thresholds:
    """Decision thresholds (0-100 for names, cosine for embeddings)."""

    strong_name: float = 92.0
    strong_emb: float = 0.90
    amb_name: float = 85.0
    amb_emb: float = 0.92


@dataclass(frozen=True)
class Candidate:
    """An existing recipe."""

    id: str
    key: str
    name: str
    ingredients: tuple[str, ...]
    title: str = ""


@dataclass(frozen=True)
class Match:
    """One comparison."""

    candidate: Candidate
    outcome: str
    name_score: float
    subset_score: float
    emb_score: float
    reason: str


@dataclass
class DedupeResult:
    """The decision for a new recipe."""

    outcome: str
    canonical: CanonicalName
    matches: list[Match] = field(default_factory=list)


_RANK = {"strong": 2, "ambiguous": 1, "none": 0}


def compare(
    new: CanonicalName,
    new_vec: object,
    cand: Candidate,
    cand_vec: object,
    th: Thresholds | None = None,
) -> Match:
    """Classify one pair."""
    th = th or Thresholds()
    if new.key == cand.key:
        return Match(cand, "strong", 100, 100, 1.0, "same canonical name")
    a, b = new.name.lower(), cand.name.lower()
    name = fuzz.ratio(" ".join(sorted(a.split())), " ".join(sorted(b.split())))
    subset = fuzz.token_set_ratio(a, b)
    emb = cosine(new_vec, cand_vec)  # type: ignore[arg-type]
    na, nb = dish_nouns(new.key), dish_nouns(cand.key)
    if na and nb and not (na & nb):
        ha, hb = head_noun(new.key), head_noun(cand.key)
        return Match(cand, "none", name, subset, emb, f"different dish ({ha} vs {hb})")
    if name >= th.strong_name and emb >= th.strong_emb:
        return Match(cand, "strong", name, subset, emb, "nearly the same name and ingredients")
    if subset >= th.amb_name or emb >= th.amb_emb:
        return Match(cand, "ambiguous", name, subset, emb, "similar name or ingredients")
    return Match(cand, "none", name, subset, emb, "different")


def find_duplicates(
    new: CanonicalName,
    ingredients: list[str],
    candidates: list[Candidate],
    *,
    embedder: Embedder | None = None,
    th: Thresholds | None = None,
    limit: int = 3,
) -> DedupeResult:
    """Compare a new recipe with every candidate; return the strongest outcome and matches."""
    th = th or Thresholds()
    if not candidates:
        return DedupeResult("none", new)
    emb = embedder or default_embedder()
    vecs = emb.embed(
        [recipe_text(new.name, ingredients)]
        + [recipe_text(c.name, list(c.ingredients)) for c in candidates]
    )
    matches = [compare(new, vecs[0], c, v, th) for c, v in zip(candidates, vecs[1:], strict=True)]
    matches.sort(key=lambda m: (_RANK[m.outcome], m.emb_score, m.name_score), reverse=True)
    top = [m for m in matches if m.outcome != "none"][:limit]
    return DedupeResult(top[0].outcome if top else "none", new, top)
