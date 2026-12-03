"""H7: sensor fusion race rules, signal logging rates, schema v3, replay --signals."""

from __future__ import annotations

import io
from pathlib import Path

import pytest

from app.domain.actions import (
    ExpectContainer,
    StartMixingDetection,
    StartWeightTracking,
    StopWeightTracking,
)
from app.domain.events import (
    BowlLifted,
    BowlReplaced,
    CameraLost,
    CameraRestored,
    EventBase,
    IngredientConfirmed,
    WrongIngredientShown,
)
from app.fusion.hub import SensorFusion
from app.fusion.rederive import rederive
from app.fusion.signals import SignalLogger
from app.recipes.loader import find_recipe, load_recipe
from app.scenarios.dsl import load_scenario
from app.scenarios.runner import run_scenario, scenario_config
from app.sensors.base import ScaleReading
from app.sensors.weight_tracker import WeightTracker
from app.storage.replay import main as replay_main
from app.storage.session_log import LogFormatError, SessionLogWriter, parse_log, read_log
from app.vision.aruco import ArucoContainerDetector, ContainerRegistry
from app.vision.base import Frame
from app.vision.mixing import HeuristicMixingDetector
from app.vision.pipeline import AdaptiveRate

SCEN = Path(__file__).resolve().parents[3] / "data" / "scenarios"


Line = tuple[float, str, dict[str, object]]


def hub(**kw: object) -> tuple[SensorFusion, list[EventBase], list[Line]]:
    posted: list[EventBase] = []
    lines: list[Line] = []
    f = SensorFusion(
        posted.append,
        tracker=WeightTracker(),
        sim_containers=ArucoContainerDetector(ContainerRegistry({1: "flour", 2: "sugar"})),
        mixing=HeuristicMixingDetector(),
        signals=lambda t, n, d: lines.append((t, n, d)),
        **kw,  # type: ignore[arg-type]
    )
    return f, posted, lines


def test_marker_during_pour_is_dropped_and_logged() -> None:
    f, posted, lines = hub()
    f.on_action(0, StartWeightTracking(target_grams=100, tolerance_g=3))
    for i in range(15):
        f.on_sim_frame(Frame(t=i / 10, tags=(2,)))
    assert not [e for e in posted if isinstance(e, IngredientConfirmed | WrongIngredientShown)]
    assert "marker_during_pour" in [r for _, r in f.dropped]
    assert any(n == "fusion" and d["rule"] == "marker_during_pour" for _, n, d in lines)
    f.on_action(2, StopWeightTracking())
    f.on_action(2, ExpectContainer(ingredient_id="sugar", ingredient_name="sugar", tag_id=2))
    for i in range(20, 35):
        f.on_sim_frame(Frame(t=i / 10, tags=(2,)))
    assert [e.marker_id for e in posted if isinstance(e, IngredientConfirmed)] == [2]
    assert any(n == "marker_frame" for _, n, _ in lines)


def test_bowl_lifted_suspends_mixing() -> None:
    f, posted, _ = hub()
    assert f.mixing is not None
    f.mixing.arm()
    f.post(1.0, BowlLifted(source="scale"))
    assert f.mixing.suspended
    assert isinstance(f.mixing, HeuristicMixingDetector)
    assert f.mixing.process(Frame(t=1.1, motion=0.9, texture_change=0.5)) == []
    f.post(2.0, BowlReplaced(source="scale", grams=0))
    assert not f.mixing.suspended
    assert [type(e) for e in posted] == [BowlLifted, BowlReplaced]


def test_camera_status_posts_once_per_change() -> None:
    f, posted, lines = hub()
    for ok in (True, False, False, True, True):
        f.on_camera_status(ok, 1.0)
    assert [type(e) for e in posted] == [CameraLost, CameraRestored]
    assert [d["ok"] for _, n, d in lines if n == "camera"] == [False, True]
    f.on_camera_status(False)
    f.on_sim_frame(Frame(t=5, tags=(1,)))  # frames ignored while lost
    assert len(posted) == 3


def test_adaptive_rate_demand_follows_the_engine() -> None:
    rate = AdaptiveRate()
    f, _, _ = hub(rate=rate)
    f.on_action(0, ExpectContainer(ingredient_id="x", ingredient_name="x", tag_id=1))
    assert rate.demand
    f.on_action(1, StartWeightTracking(target_grams=10, tolerance_g=1))
    assert not rate.demand
    f.on_action(2, StartMixingDetection(min_seconds=1, max_seconds=2))
    assert rate.demand


def test_signal_rates() -> None:
    out: list[tuple[float, str]] = []
    sl = SignalLogger(lambda t, n, d: out.append((t, n)))
    for i in range(100):  # 10 s at 10 Hz
        t = i / 10
        sl.log(t, "scale_raw", {})
        sl.log(t, "scale_filtered", {})
        sl.log(t, "mixing", {})
        sl.log(t, "markers", {}, change_key=(1,) if 30 <= i < 60 else ())
    c = {
        n: sum(1 for _, k in out if k == n)
        for n in ("scale_raw", "scale_filtered", "mixing", "markers")
    }
    assert c["scale_raw"] == 100 and c["scale_filtered"] == 50 and c["mixing"] == 20
    assert 10 <= c["markers"] <= 13  # 1 Hz plus the two changes
    assert not SignalLogger(None).log(0, "scale_raw", {})


def test_fusion_scale_signals() -> None:
    f, _posted, lines = hub()
    for i in range(30):
        f.on_scale_reading(ScaleReading(i / 10, 400.0))
    for i in range(30, 40):
        f.on_scale_reading(ScaleReading(i / 10, None))
    names = [n for _, n, _ in lines]
    assert names.count("scale_raw") == 40 and "scale_filtered" in names
    assert [d for _, n, d in lines if n == "scale_status"] == [{"connected": False}]


@pytest.mark.parametrize(
    "name",
    [
        "19_wait_then_target",
        "20_marker_during_pour",
        "21_bowl_lifted_while_mixing",
        "22_camera_lost",
        "23_scale_lost_mid_pour",
    ],
)
def test_race_rule_scenarios(name: str) -> None:
    res = run_scenario(SCEN / f"{name}.yaml")
    assert res.passed, res.failures


def _logged(name: str) -> str:
    sc = load_scenario(SCEN / f"{name}.yaml")
    buf = io.StringIO()
    w = SessionLogWriter(buf, load_recipe(find_recipe(sc.recipe)), scenario_config(sc))
    run_scenario(sc, w, signals=True)
    return buf.getvalue()


@pytest.mark.parametrize(
    "name",
    [
        "01_happy_path",
        "04_bowl_lifted",
        "05_scale_disconnect",
        "13_noisy_scale",
        "20_marker_during_pour",
        "23_scale_lost_mid_pour",
    ],
)
def test_signals_rederive_the_same_events(name: str) -> None:
    log = parse_log(_logged(name))
    assert log.schema_version == 4 and log.signals
    r = rederive(log)
    assert r.ok, (r.missing, r.extra)
    assert r.logged  # something was compared


def test_replay_cli_with_signals(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    p = tmp_path / "s.jsonl"
    p.write_text(_logged("01_happy_path"))
    assert replay_main(["--signals", str(p)]) == 0
    out = capsys.readouterr().out
    assert "SIGNALS: OK" in out and "replayed identically" in out
    plain = tmp_path / "plain.jsonl"
    buf = io.StringIO()
    sc = load_scenario(SCEN / "01_happy_path.yaml")
    run_scenario(
        sc, SessionLogWriter(buf, load_recipe(find_recipe(sc.recipe)), scenario_config(sc))
    )
    plain.write_text(buf.getvalue())
    assert replay_main(["--signals", str(plain)]) == 1  # no signals recorded
    assert read_log(plain).signals == []


def test_v2_logs_rejected_with_hint() -> None:
    text = _logged("01_happy_path").replace('"schema_version":4', '"schema_version":2', 1)
    with pytest.raises(LogFormatError, match="v2 logs predate"):
        parse_log(text)
