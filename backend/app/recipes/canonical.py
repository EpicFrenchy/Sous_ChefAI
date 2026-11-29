"""Canonical dish names: "Jemma's Easy Apple Pie" -> "Apple Pie" (key ``apple_pie``).

Rules (deterministic; the LLM path is optional and validated against the same output shape):
- strip possessive owners at the start ("Jemma's", "Grandma's", "Aunt Mary's", "My", "Our"),
  "by <name>" / "(<name>'s recipe)" endings, and noise ("recipe", "how to make", "(video)");
- strip marketing adjectives: easy, best, perfect, ultimate, simple, quick, amazing...;
- keep words that change the dish: ingredients, cuisines, diets (vegan, gluten-free), forms
  (deep dish, mini), textures that name a style (chewy, crumble, bread vs muffins).
The *key* also singularizes words, so "Cookie"/"Cookies" share a key while the display name
keeps the plural.
"""

from __future__ import annotations

import re
from typing import Any

from pydantic import BaseModel, Field

from app import llm

MARKETING = {
    "easy",
    "easiest",
    "best",
    "perfect",
    "perfectly",
    "ultimate",
    "simple",
    "quick",
    "quickest",
    "amazing",
    "delicious",
    "the",
    "world's",
    "worlds",
    "famous",
    "favorite",
    "favourite",
    "foolproof",
    "fool-proof",
    "super",
    "really",
    "absolutely",
    "incredible",
    "awesome",
    "yummy",
    "tasty",
    "classic",
    "homemade",
    "home-made",
    "traditional",
    "authentic",
    "epic",
    "insanely",
    "seriously",
    "irresistible",
    "addictive",
    "heavenly",
    "mouthwatering",
    "scrumptious",
    "lazy",
    "no-fail",
    "nofail",
    "minute",
    "minutes",
    "5-minute",
    "10-minute",
    "15-minute",
    "30-minute",
    "best-ever",
    "ever",
    "my",
    "our",
    "your",
    "mom's",
    "moms",
    "copycat",
    "great",
    "good",
}
NOISE = re.compile(
    r"\((?:video|easy|best|recipe|with video|step[- ]by[- ]step|[a-z]+'s recipe)[^)]*\)|"
    r"\b(?:recipe|how to make|how to)\b|\bby [A-Z][\w'. ]+$",
    re.I,
)
_POSSESSIVE = re.compile(
    r"^(?:(?:aunt|auntie|uncle|grandma|grandpa|granny|nana|mom|mum|dad|chef|mrs?\.?|ms\.?)\s+)?"
    r"(?:[A-Z][a-z]+\s+){0,2}[A-Z]?[a-z]*['’]s\s+",
)
#: Nouns whose singular ends in "-ie" (cookies -> cookie, not "cooky").
_IE = {
    "cookie",
    "brownie",
    "pie",
    "smoothie",
    "veggie",
    "goodie",
    "calorie",
    "toastie",
    "sweetie",
    "beanie",
    "birdie",
    "rookie",
    "hippie",
    "blondie",
    "pierogie",
    "sarnie",
    "bootie",
    "tie",
    "lie",
    "die",
}
_KEEP_PLURAL = {"brussels", "molasses", "hummus", "couscous", "asparagus", "swiss", "cheesecloth"}


def singular(word: str) -> str:
    """A light singularizer for keys (cookies->cookie, berries->berry, tomatoes->tomato)."""
    w = word.lower()
    if w in _KEEP_PLURAL or len(w) <= 3 or w.endswith("ss") or w.endswith("us"):
        return w
    if w.endswith("ies"):
        return w[:-1] if w[:-1] in _IE else w[:-3] + "y"
    if w.endswith(("oes", "ches", "shes", "xes")):
        return w[:-2]
    if w.endswith("s"):
        return w[:-1]
    return w


def _title(words: list[str]) -> str:
    small = {"and", "or", "with", "of", "in", "on", "a", "the", "for", "to"}
    out = []
    for i, w in enumerate(words):
        out.append(w if (i and w in small) or w.isupper() else (w[:1].upper() + w[1:]))
    return " ".join(out)


class CanonicalName(BaseModel):
    """A canonical dish name."""

    name: str = Field(min_length=1, max_length=120)
    key: str = Field(pattern=r"^[a-z0-9_]+$", max_length=120)
    removed: list[str] = Field(default_factory=list)


def key_for(name: str) -> str:
    """The canonical key of an already-canonical name."""
    words = re.findall(r"[a-z0-9]+", name.lower().replace("&", " and "))
    return "_".join(singular(w) for w in words) or "recipe"


def canonicalize(title: str) -> CanonicalName:
    """Rule-based canonical name."""
    t = " ".join(title.replace("’", "'").split())
    removed: list[str] = []
    m = _POSSESSIVE.match(t)
    if m:
        removed.append(m.group().strip())
        t = t[m.end() :]
    t2 = NOISE.sub(" ", t)
    if t2 != t:
        removed.append("noise")
    t = re.sub(r"[!?:|]+.*$", "", t2) if re.search(r"[|:]", t2) else t2.replace("!", " ")
    words = [w for w in re.split(r"\s+", t.strip(" -–,.")) if w]
    kept = []
    for w in words:
        bare = w.lower().strip(",.!()")
        if bare in MARKETING:
            removed.append(bare)
            continue
        kept.append(w.strip(",.!()"))
    if not kept:
        kept = [w for w in re.split(r"\s+", title.strip()) if w][:4] or ["Recipe"]
    name = _title([k if (k.isupper() and len(k) <= 4) else k.lower() for k in kept])
    return CanonicalName(name=name, key=key_for(name), removed=removed)


SYSTEM = (
    "Produce the canonical dish name for a recipe title: remove people's names and possessives, "
    "marketing adjectives (easy, best, perfect, ultimate...) and noise, but keep every word "
    "that changes what the dish is (ingredients, cuisine, diet, form such as deep dish or "
    "muffins vs bread). Title case. " + llm.DATA_RULE
)


class _LLMOut(BaseModel):
    name: str = Field(min_length=1, max_length=120)


async def canonicalize_llm(title: str, client: Any | None = None) -> CanonicalName:
    """LLM canonical name when available, validated; rule-based otherwise or on any doubt."""
    rule = canonicalize(title)
    if client is None and not llm.available():
        return rule
    out = await llm.structured(_LLMOut, SYSTEM, llm.document_block(title, 300), client=client)
    if out is None:
        return rule
    words = set(re.findall(r"[a-z]+", out.name.lower()))
    source = set(re.findall(r"[a-z]+", title.lower()))
    if not words or not words <= source:  # the model may only remove words, never add them
        return rule
    return CanonicalName(
        name=_title(out.name.split()), key=key_for(out.name), removed=sorted(source - words)
    )
