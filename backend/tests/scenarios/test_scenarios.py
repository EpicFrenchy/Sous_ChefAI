from pathlib import Path

import pytest

from app.scenarios.dsl import Expectation, Scenario, TimelineEntry, load_scenario
from app.scenarios.runner import format_trace, run_scenario

SCENARIO_DIR = Path(__file__).resolve().parents[3] / "data" / "scenarios"
FILES = sorted(SCENARIO_DIR.glob("*.yaml"))


def test_enough_scenarios() -> None:
    assert len(FILES) >= 12


@pytest.mark.parametrize("path", FILES, ids=[f.stem for f in FILES])
def test_scenario(path: Path) -> None:
    from app.voice.models import have_piper, have_whisper

    sc = load_scenario(path)
    if sc.requires_models and not (have_whisper() and have_piper("en_US-ryan-medium")):
        pytest.skip("needs `make models`")
    res = run_scenario(sc)
    assert res.passed, "\n".join(res.failures) + "\n" + format_trace(res)


def test_runner_detects_failures() -> None:
    sc = load_scenario(SCENARIO_DIR / "01_happy_path.yaml")
    bad = sc.model_copy(
        update={
            "expect": [
                Expectation(speak="this is never said"),
                Expectation(no_speak="Stop."),
                Expectation(step="flour", by=0.1),
            ]
        }
    )
    res = run_scenario(bad)
    assert len(res.failures) == 3


def test_scenarios_are_deterministic() -> None:
    a = run_scenario(SCENARIO_DIR / "13_noisy_scale.yaml")
    b = run_scenario(SCENARIO_DIR / "13_noisy_scale.yaml")
    assert [(i.t, i.action) for i in a.trace] == [(i.t, i.action) for i in b.trace]


def test_timeline_entry_needs_one_input() -> None:
    with pytest.raises(ValueError):
        TimelineEntry(at=1)
    with pytest.raises(ValueError):
        TimelineEntry(at=1, voice="x", lift=True)


def test_expectation_needs_one_kind() -> None:
    with pytest.raises(ValueError):
        Expectation(speak="a", step="b")


def test_scenario_requires_expectations() -> None:
    with pytest.raises(ValueError):
        Scenario(name="x", recipe="test_mini", duration=1, timeline=[], expect=[])
