"""Regenerate golden session logs in data/golden/ from scenarios.

Run with ``make golden`` after an intentional engine behavior change, then review the diff.
"""

from __future__ import annotations

import asyncio
import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.engine.config import EngineConfig  # noqa: E402
from app.recipes.loader import find_recipe, load_recipe  # noqa: E402
from app.scenarios.dsl import Scenario, load_scenario  # noqa: E402
from app.scenarios.runner import run_scenario_async  # noqa: E402
from app.storage.session_log import SessionLogWriter  # noqa: E402

SCENARIOS = ROOT / "data" / "scenarios"
GOLDEN = ROOT / "data" / "golden"

#: Scenarios with golden logs (a representative subset keeps the repo small).
GOLDEN_SCENARIOS = [
    "01_happy_path",
    "02_wrong_container",
    "03_overshoot",
    "05_scale_disconnect",
    "07_timer_during_pour",
    "08_mixing_fallback",
    "15_pancakes_end_to_end",
    "16_cookies_end_to_end",
]


def render(sc: Scenario) -> str:
    """Run a scenario and return its session log text."""
    buf = io.StringIO()
    recipe = load_recipe(find_recipe(sc.recipe))
    writer = SessionLogWriter(
        buf, recipe, EngineConfig.model_validate(sc.config), meta={"scenario": sc.name}
    )
    asyncio.run(run_scenario_async(sc, writer))
    return buf.getvalue()


def main() -> None:
    """Write golden logs for scenarios that exist."""
    GOLDEN.mkdir(parents=True, exist_ok=True)
    for name in GOLDEN_SCENARIOS:
        path = SCENARIOS / f"{name}.yaml"
        if not path.exists():
            print(f"skip {name} (no scenario file)")
            continue
        (GOLDEN / f"{name}.jsonl").write_text(render(load_scenario(path)))
        print(f"wrote data/golden/{name}.jsonl")


if __name__ == "__main__":
    main()
