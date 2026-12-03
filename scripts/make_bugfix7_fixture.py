"""Record a session log that reproduces the cookies run from bugfix report 7.

The real run's log was on the user's machine, not in the repo, so this drives a real
``CookingSession`` the way the setup screen started it (simulated mode, the simulated cook's
"full" autopilot, ``fast_timers`` on, as ``Setup.tsx`` sends) through all 18 steps of Chocolate
Chip Cookies, and adds what the user did: "how much time is left?" on the creaming step, and a
"last step" on the final step (recognized as BACK, so step 17 is entered again).

    uv run --project backend python scripts/make_bugfix7_fixture.py [OUT.jsonl]
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.cooking.session import CookingSession  # noqa: E402
from app.engine.state import Status  # noqa: E402
from app.recipes.loader import find_recipe, load_recipe  # noqa: E402
from app.voice.intents import to_command  # noqa: E402

OUT = ROOT / "backend" / "tests" / "fixtures" / "sessions" / "cookies_symptoms.jsonl"


async def record(out: Path, *, fast_timers: bool = True) -> CookingSession:
    """Run the session to its end and write its log to ``out``."""
    cs = CookingSession(
        "bugfix7",
        load_recipe(find_recipe("chocolate_chip_cookies")),
        autopilot="full",
        speed=0,
        fast_timers=fast_timers,
        log_path=out,
    )
    await cs.start()
    asked = went_back = False
    while not cs.ended:
        st = cs.runtime.state
        if st.status is Status.RUNNING:
            if st.step.id == "cream" and not asked:
                asked = True
                cs.on_heard("how much time is left")
                cs.post_event(to_command("how much time is left"))
            if st.step.id == "rack" and not went_back:
                went_back = True
                cs.on_heard("last step")
                cs.post_event(to_command("last step"))
        await asyncio.sleep(0)
    await cs.stop()
    return cs


def main() -> None:
    """Write the fixture."""
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else OUT
    out.parent.mkdir(parents=True, exist_ok=True)
    asyncio.run(record(out))
    # Keep events and actions only: the signal lines (raw scale and camera samples) are 2 MB
    # and not needed to replay the engine.
    lines = [x for x in out.read_text().splitlines() if '"kind":"signal"' not in x]
    out.write_text("\n".join(lines) + "\n")
    print(f"wrote {out} ({len(lines)} lines)")


if __name__ == "__main__":
    main()
