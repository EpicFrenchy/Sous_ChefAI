"""Narrative and tips written FROM the metrics, never beyond them.

The LLM (only with credentials) returns ``Narrative``: every tip must name the metric keys it is
based on, and ``validate`` rejects any number in the text that does not appear in the metrics
(as given, or rounded to whole seconds or minutes) and any unknown metric key. On rejection or
without a key, ``template_narrative`` writes plain sentences from the same metrics. The UI shows
the metrics next to the narrative.
"""

from __future__ import annotations

import json
import re
from typing import Any

from pydantic import BaseModel, Field

from app import llm

METRIC_KEYS = {
    "total_s",
    "steps",
    "idle_gaps",
    "mixing_s",
    "wrong_container",
    "overshoots",
    "repeats",
    "skips",
    "pauses",
    "steps_completed",
    "steps_total",
    "slowest_step",
}


class Tip(BaseModel):
    """One tip, tied to metrics."""

    text: str = Field(max_length=300)
    metric_keys: list[str] = Field(min_length=1, max_length=4)


class Narrative(BaseModel):
    """What the notes say."""

    summary: str = Field(max_length=600)
    tips: list[Tip] = Field(default_factory=list, max_length=5)
    source: str = "template"


def _times(n: int) -> str:
    return "once" if n == 1 else "twice" if n == 2 else f"{n} times"


def _fmt_min(s: float) -> str:
    m, sec = divmod(round(s), 60)
    return f"{m} min {sec} s" if m else f"{sec} s"


def allowed_numbers(m: dict[str, Any]) -> set[str]:
    """Every number the narrative may mention."""
    nums: set[float] = set()

    def walk(x: Any) -> None:
        if isinstance(x, bool):
            return
        if isinstance(x, int | float):
            nums.update({float(x), float(round(x)), float(round(x / 60)), float(round(x / 60, 1))})
            m_, s_ = divmod(round(x), 60)
            nums.update({float(m_), float(s_)})
        elif isinstance(x, dict):
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    walk(m)
    return {f"{n:g}" for n in nums}


def validate(n: Narrative, m: dict[str, Any]) -> list[str]:
    """Problems that make a narrative unacceptable (empty list = fine)."""
    problems = []
    ok = allowed_numbers(m)
    texts = [n.summary, *(t.text for t in n.tips)]
    for t in texts:
        for num in re.findall(r"\d+(?:\.\d+)?", t):
            if f"{float(num):g}" not in ok:
                problems.append(f"number {num} is not in the metrics")
    for tip in n.tips:
        bad = [k for k in tip.metric_keys if k not in METRIC_KEYS]
        if bad:
            problems.append(f"unknown metric keys {bad}")
    return problems


def template_narrative(m: dict[str, Any]) -> Narrative:
    """Deterministic notes from the metrics."""
    parts = [
        f"You cooked {m['recipe']} in {_fmt_min(m['total_s'])}, "
        f"finishing {m['steps_completed']} of {m['steps_total']} steps"
        + (f", {m['skips']} skipped." if m.get("skips") else ".")
    ]
    tips: list[Tip] = []
    if m.get("slowest_step"):
        st = next(s for s in m["steps"] if s["order"] == m["slowest_step"])
        parts.append(
            f"Step {st['order']} took longest compared with what we expected "
            f"({_fmt_min(st['actual_s'])} instead of about {_fmt_min(st['expected_s'])})."
        )
        tips.append(
            Tip(
                text=f"Next time, get step {st['order']} ready before you start.",
                metric_keys=["steps", "slowest_step"],
            )
        )
    if m["wrong_container"]:
        tips.append(
            Tip(
                text=f"The wrong container came up {_times(m['wrong_container'])}; line "
                "up the tagged containers in recipe order first.",
                metric_keys=["wrong_container"],
            )
        )
    if m["overshoots"]:
        tips.append(
            Tip(
                text=f"You poured past the target {_times(m['overshoots'])}; slow down "
                "when you hear “almost there”.",
                metric_keys=["overshoots"],
            )
        )
    if m["repeats"] >= 2:
        tips.append(
            Tip(
                text=f"You asked for a repeat {_times(m['repeats'])}; try a slower speaking "
                "speed in settings.",
                metric_keys=["repeats"],
            )
        )
    if m["idle_gaps"]:
        tips.append(
            Tip(
                text=f"There were {len(m['idle_gaps'])} long pauses; reading the whole "
                "recipe once before starting helps.",
                metric_keys=["idle_gaps"],
            )
        )
    if m["skips"]:
        parts.append(f"You skipped {m['skips']} steps.")
    if not tips:
        parts.append("Everything went smoothly.")
    return Narrative(summary=" ".join(parts), tips=tips[:5], source="template")


SYSTEM = (
    "Write short, kind cooking feedback from session METRICS (JSON). Use ONLY facts and numbers "
    "present in the metrics; never invent steps, ingredients, times or counts. Every tip must "
    "list the metric keys it is based on. Plain language, at most 3 tips."
)


async def write_narrative(m: dict[str, Any], client: Any | None = None) -> Narrative:
    """LLM narrative if available and valid, else the template."""
    if client is None and not llm.available():
        return template_narrative(m)
    out = await llm.structured(Narrative, SYSTEM, f"METRICS:\n{json.dumps(m)}", client=client)
    if out is None or validate(out, m):
        return template_narrative(m)
    return out.model_copy(update={"source": "llm"})
