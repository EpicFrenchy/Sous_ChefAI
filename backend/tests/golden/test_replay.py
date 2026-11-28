"""Session log and deterministic replay, including golden-file regression tests."""

import importlib.util
import io
import json
from pathlib import Path
from types import ModuleType

import pytest

from app.domain.actions import Speak, SpeechPriority
from app.domain.events import Intent, SessionStarted, TimerFired, VoiceCommand
from app.engine.config import EngineConfig
from app.engine.machine import initial_state, step
from app.storage.replay import replay
from app.storage.session_log import (
    SCHEMA_VERSION,
    LogFormatError,
    SessionLogWriter,
    parse_log,
)
from tests.engine_helpers import make_recipe

ROOT = Path(__file__).resolve().parents[3]
GOLDEN = ROOT / "data" / "golden"
GOLDEN_FILES = sorted(GOLDEN.glob("*.jsonl"))


def _load_make_golden() -> ModuleType:
    spec = importlib.util.spec_from_file_location("make_golden", ROOT / "scripts/make_golden.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _record_simple() -> str:
    recipe = make_recipe()
    buf = io.StringIO()
    w = SessionLogWriter(buf, recipe, EngineConfig(), meta={"test": True})
    state = initial_state(recipe)
    for ev in [
        SessionStarted(recipe_id=recipe.id, ts_mono=0.5),
        VoiceCommand(intent=Intent.SKIP, ts_mono=2.0),
        TimerFired(timer_id="oven", ts_mono=600.0),
    ]:
        w.record_event(ev)
        state, actions = step(state, ev)
        w.record_actions(actions)
    return buf.getvalue()


def test_log_roundtrip_and_replay_identical() -> None:
    text = _record_simple()
    log = parse_log(text)
    assert log.schema_version == SCHEMA_VERSION
    assert len(log.events) == 3 and len(log.actions) == 3
    assert log.meta == {"test": True}
    res = replay(log)
    assert res.identical


def test_log_is_byte_deterministic() -> None:
    assert _record_simple() == _record_simple()


def test_replay_detects_divergence() -> None:
    lines = _record_simple().splitlines()
    actions_line = json.loads(lines[2])
    actions_line["actions"].append(
        Speak(text="tampered", priority=SpeechPriority.CHATTER).model_dump(mode="json")
    )
    lines[2] = json.dumps(actions_line)
    res = replay(parse_log("\n".join(lines)))
    assert res.divergence is not None and res.divergence.seq == 1
    assert "tampered" in res.divergence.describe()


def test_rejects_v1_logs_with_hint() -> None:
    lines = _record_simple().splitlines()
    header = json.loads(lines[0])
    header["schema_version"] = 1
    lines[0] = json.dumps(header)
    with pytest.raises(LogFormatError, match="predate phrase variation"):
        parse_log("\n".join(lines))


def test_rejects_unknown_schema_version() -> None:
    lines = _record_simple().splitlines()
    header = json.loads(lines[0])
    header["schema_version"] = 99
    lines[0] = json.dumps(header)
    with pytest.raises(LogFormatError, match="schema_version"):
        parse_log("\n".join(lines))


@pytest.mark.parametrize(
    "mutate",
    [
        lambda ls: ls[1:],  # no header
        lambda ls: ls[:2],  # event without actions
        lambda ls: [ls[0], ls[2], ls[1], *ls[3:]],  # actions before event
        lambda ls: [*ls, "not json"],
        lambda ls: [*ls, json.dumps({"kind": "mystery", "seq": 9})],
        lambda ls: [],
    ],
)
def test_rejects_malformed(mutate) -> None:  # type: ignore[no-untyped-def]
    lines = _record_simple().splitlines()
    with pytest.raises(LogFormatError):
        parse_log("\n".join(mutate(lines)))


def test_golden_files_exist() -> None:
    assert len(GOLDEN_FILES) >= 6


@pytest.mark.parametrize("path", GOLDEN_FILES, ids=[p.stem for p in GOLDEN_FILES])
def test_golden_replays_identically(path: Path) -> None:
    res = replay(parse_log(path.read_text()))
    assert res.identical, res.divergence.describe() if res.divergence else ""


@pytest.mark.parametrize("path", GOLDEN_FILES, ids=[p.stem for p in GOLDEN_FILES])
def test_scenario_still_produces_golden_log(path: Path) -> None:
    """Regression: a behavior change shows up here. If intended, run `make golden`."""
    mg = _load_make_golden()
    from app.scenarios.dsl import load_scenario

    sc = load_scenario(ROOT / "data" / "scenarios" / f"{path.stem}.yaml")
    assert mg.render(sc) == path.read_text(), f"{path.name} is stale: run `make golden`"
