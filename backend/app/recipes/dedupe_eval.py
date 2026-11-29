"""Evaluate duplicate detection on ``data/dedupe_eval.jsonl`` (labelled pairs) and sweep the
thresholds. Used by ``scripts/dedupe_eval.py`` (writes ``docs/dedupe_report.md``) and tests."""

from __future__ import annotations

import itertools
import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from app.recipes.canonical import canonicalize
from app.recipes.dedupe import Candidate, Match, Thresholds, compare
from app.recipes.embeddings import Embedder, recipe_text

ROOT = Path(__file__).resolve().parents[3]
EVAL = ROOT / "data" / "dedupe_eval.jsonl"
OUTCOMES = ("strong", "ambiguous", "none")


@dataclass(frozen=True)
class Pair:
    """One labelled pair."""

    new_title: str
    new_ings: tuple[str, ...]
    old_title: str
    old_ings: tuple[str, ...]
    expected: str
    note: str


def load_pairs(path: Path = EVAL) -> list[Pair]:
    """Read the evaluation set."""
    out = []
    for line in path.read_text().splitlines():
        if not line.strip():
            continue
        d: dict[str, Any] = json.loads(line)
        out.append(
            Pair(
                d["new"]["title"],
                tuple(d["new"]["ingredients"]),
                d["existing"]["title"],
                tuple(d["existing"]["ingredients"]),
                d["expected"],
                d.get("note", ""),
            )
        )
    return out


@dataclass
class Scored:
    """Precomputed signals for a pair (so threshold sweeps don't re-embed)."""

    pair: Pair
    new_vec: Any
    old_vec: Any


def precompute(pairs: list[Pair], embedder: Embedder) -> list[Scored]:
    """Embed every pair once."""
    texts = []
    for p in pairs:
        texts.append(recipe_text(canonicalize(p.new_title).name, list(p.new_ings)))
        texts.append(recipe_text(canonicalize(p.old_title).name, list(p.old_ings)))
    vecs = embedder.embed(texts)
    return [Scored(p, vecs[2 * i], vecs[2 * i + 1]) for i, p in enumerate(pairs)]


def run(scored: list[Scored], th: Thresholds) -> list[Match]:
    """Outcome for every pair."""
    out = []
    for s in scored:
        old = canonicalize(s.pair.old_title)
        cand = Candidate("x", old.key, old.name, s.pair.old_ings, s.pair.old_title)
        out.append(compare(canonicalize(s.pair.new_title), s.new_vec, cand, s.old_vec, th))
    return out


@dataclass
class Metrics:
    """Per-outcome precision/recall, the confusion matrix, and the binary "flag" view."""

    confusion: dict[str, dict[str, int]]
    per: dict[str, tuple[float, float]]
    accuracy: float
    flag_precision: float
    flag_recall: float
    errors: list[tuple[Pair, Match]]

    @property
    def macro_f1(self) -> float:
        """Mean F1 over the three outcomes."""
        f1 = [2 * p * r / (p + r) if p + r else 0.0 for p, r in self.per.values()]
        return sum(f1) / len(f1)


def metrics(scored: list[Scored], matches: list[Match]) -> Metrics:
    """Score outcomes against labels."""
    conf = {e: dict.fromkeys(OUTCOMES, 0) for e in OUTCOMES}
    errors = []
    for s, m in zip(scored, matches, strict=True):
        conf[s.pair.expected][m.outcome] += 1
        if m.outcome != s.pair.expected:
            errors.append((s.pair, m))
    per = {}
    for o in OUTCOMES:
        tp = conf[o][o]
        pred = sum(conf[e][o] for e in OUTCOMES)
        gold = sum(conf[o].values())
        per[o] = (tp / pred if pred else 0.0, tp / gold if gold else 0.0)
    n = len(scored)
    acc = sum(conf[o][o] for o in OUTCOMES) / n
    flag_tp = sum(conf[e][o] for e in ("strong", "ambiguous") for o in ("strong", "ambiguous"))
    flag_pred = sum(conf[e][o] for e in OUTCOMES for o in ("strong", "ambiguous"))
    flag_gold = sum(sum(conf[e].values()) for e in ("strong", "ambiguous"))
    return Metrics(
        conf,
        per,
        acc,
        flag_tp / flag_pred if flag_pred else 0.0,
        flag_tp / flag_gold if flag_gold else 0.0,
        errors,
    )


def sweep(scored: list[Scored], base: Thresholds | None = None) -> tuple[Thresholds, Metrics, int]:
    """Grid search; ties prefer the defaults' neighbourhood (then higher thresholds)."""
    base = base or Thresholds()
    grid = {
        "strong_name": [85.0, 88.0, 90.0, 92.0, 95.0],
        "strong_emb": [0.80, 0.85, 0.88, 0.90, 0.93, 0.95],
        "amb_name": [70.0, 75.0, 80.0, 85.0, 90.0],
        "amb_emb": [0.85, 0.88, 0.90, 0.92, 0.94, 0.96],
    }
    best: tuple[float, float, Thresholds, Metrics] | None = None
    count = 0
    for vals in itertools.product(*grid.values()):
        th = replace(base, **dict(zip(grid, vals, strict=True)))
        m = metrics(scored, run(scored, th))
        count += 1
        key = (m.macro_f1, m.flag_recall)
        if best is None or key > (best[0], best[1]):
            best = (key[0], key[1], th, m)
    assert best is not None
    return best[2], best[3], count
