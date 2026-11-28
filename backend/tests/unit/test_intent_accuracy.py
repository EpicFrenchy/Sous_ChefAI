"""Per-intent accuracy of the layer-1 parser over tests/intent_phrases.yaml.

Gate: >= 95% on clean phrases. The other categories are reported (pytest -s) and have looser
floors so regressions there are visible too.
"""

from collections import defaultdict
from pathlib import Path
from typing import Any

import yaml

from app.domain.events import Intent
from app.voice.intents import parse_intent

DATA = yaml.safe_load((Path(__file__).resolve().parents[1] / "intent_phrases.yaml").read_text())[
    "phrases"
]
FLOORS = {"clean": 0.95, "polite": 0.90, "filler": 0.90, "asr": 0.75}


def _ok(item: dict[str, Any]) -> bool:
    p = parse_intent(item["text"])
    if p.intent is not Intent(item["intent"]):
        return False
    if "slot" in item and (p.slot or "").lower() != str(item["slot"]).lower():
        return False
    return "value" not in item or p.value == float(item["value"])


def report() -> tuple[dict[str, list[bool]], dict[str, list[bool]], list[str]]:
    by_cat: dict[str, list[bool]] = defaultdict(list)
    by_intent: dict[str, list[bool]] = defaultdict(list)
    misses = []
    for item in DATA:
        ok = _ok(item)
        by_cat[item["category"]].append(ok)
        by_intent[item["intent"]].append(ok)
        if not ok:
            p = parse_intent(item["text"])
            misses.append(
                f"[{item['category']}] {item['text']!r}: want {item['intent']}, "
                f"got {p.intent.value} ({p.slot}, {p.confidence})"
            )
    return by_cat, by_intent, misses


def test_enough_labeled_phrases() -> None:
    assert len(DATA) >= 150
    assert {d["category"] for d in DATA} == set(FLOORS)


def test_intent_accuracy() -> None:
    by_cat, by_intent, misses = report()
    print("\nIntent accuracy by category:")
    for cat, v in sorted(by_cat.items()):
        print(f"  {cat:7s} {sum(v):3d}/{len(v):3d} = {sum(v) / len(v):.1%}")
    print("By intent:")
    for intent, v in sorted(by_intent.items()):
        print(f"  {intent:20s} {sum(v):3d}/{len(v):3d} = {sum(v) / len(v):.1%}")
    if misses:
        print("Misses:\n  " + "\n  ".join(misses))
    for cat, floor in FLOORS.items():
        v = by_cat[cat]
        assert sum(v) / len(v) >= floor, f"{cat} accuracy below {floor:.0%}: " + "; ".join(
            m for m in misses if m.startswith(f"[{cat}]")
        )
