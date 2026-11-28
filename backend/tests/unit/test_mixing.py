"""H6: mixing features, the plateau heuristic, inconclusive handling, tuning, labeling page."""

from __future__ import annotations

import json
import shutil
import urllib.request
from pathlib import Path

import numpy as np
import pytest

from app.domain.conditions import MixingDone
from app.domain.events import (
    MixingDoneEvent,
    MixingInconclusive,
)
from app.events.clock import FakeClock
from app.recipes.loader import find_recipe, load_recipe
from app.vision import tune_mixing as tm
from app.vision.camera import ArraySource, ImageFrame
from app.vision.mixing import CameraMixingDetector, MixingCore, MixingParams
from app.vision.mixing_features import (
    BowlRoi,
    FeatureExtractor,
    draw_overlay,
    find_bowl,
    glcm_homogeneity,
)
from app.vision.mixing_synth import SynthMixer, SynthSpec, write_video
from app.vision.pipeline import Roi, VisionPipeline

ROOT = Path(__file__).resolve().parents[3]
SPEC = SynthSpec("t_fast", tau_s=2.0, start_s=1.5, tail_s=4.0, seed=7)


def kinds(evs: list[object]) -> list[str]:
    return [type(e).__name__ for e in evs]


# --- features -------------------------------------------------------------------------------
def test_features_on_synthetic_mix() -> None:
    mx = SynthMixer(SPEC)
    ex = FeatureExtractor()
    feats = [ex.extract(t, img) for t, img in mx.frames()]
    assert isinstance(ex.roi, BowlRoi) and abs(ex.roi.cx - 320) < 15 and abs(ex.roi.cy - 240) < 15
    still = [f for f in feats if f.t < SPEC.start_s]
    moving = [f for f in feats if f.t > SPEC.start_s + 1]
    assert max(f.flow for f in still[1:]) < 0.3 < min(f.flow for f in moving)
    early = np.mean([f.uniformity for f in feats if SPEC.start_s + 0.5 < f.t < SPEC.start_s + 1.5])
    late = np.mean([f.uniformity for f in feats if f.t > SPEC.done_s])
    assert late < early * 0.9  # falls as it blends
    assert feats[-1].homogeneity > feats[0].homogeneity


def test_glcm_and_find_bowl_edge_cases() -> None:
    flat = np.full((100, 100), 128, dtype=np.uint8)
    assert glcm_homogeneity(flat) == pytest.approx(1.0)
    noise = np.random.default_rng(0).integers(0, 255, (100, 100), dtype=np.uint8)
    assert glcm_homogeneity(noise) < 0.5
    assert find_bowl(np.zeros((480, 640, 3), dtype=np.uint8)) is None
    ex = FeatureExtractor(roi=Roi(0.25, 0.25, 0.5, 0.5))
    f = ex.extract(0.0, np.full((480, 640, 3), 100, dtype=np.uint8))
    assert f.flow == 0.0 and f.brightness > 0


def test_overlay() -> None:
    img = SynthMixer(SPEC).frame(3.0)
    ex = FeatureExtractor()
    f = ex.extract(3.0, img)
    out = draw_overlay(img, ex.roi, f, "MIXING")
    assert out.shape == img.shape and (out != img).any()


# --- core heuristic -------------------------------------------------------------------------
def run_core(p: MixingParams, u_of_t, flow: float = 1.0, until: float = 60, bright: float = 120):  # type: ignore[no-untyped-def]
    core = MixingCore(p)
    out = []
    for k in range(int(until * 10)):
        t = k / 10
        out += [(t, e) for e in core.update(t, flow if t >= 1 else 0.0, u_of_t(t), bright)]
    return out, core


def decay(level: float, tau: float = 3.0):  # type: ignore[no-untyped-def]
    return lambda t: level * (0.3 + 0.7 * np.exp(-max(0.0, t - 1) / tau))


def test_plateau_is_relative_not_absolute() -> None:
    """A pale and a dark batter at 10x different levels are detected at the same time."""
    p = MixingParams()
    a, _ = run_core(p, decay(0.6))
    b, _ = run_core(p, decay(0.06))
    ta = [t for t, e in a if isinstance(e, MixingDoneEvent)]
    tb = [t for t, e in b if isinstance(e, MixingDoneEvent)]
    assert ta and tb and abs(ta[0] - tb[0]) < 0.5
    assert kinds([e for _, e in a]) == ["MixingStarted", "MixingPlateau", "MixingDoneEvent"]


def test_min_mix_seconds_and_no_flow() -> None:
    p = MixingParams(min_mix_seconds=40)
    out, _ = run_core(p, decay(0.5))
    done = [t for t, e in out if isinstance(e, MixingDoneEvent)]
    assert done and done[0] >= 41
    out, _ = run_core(MixingParams(), decay(0.5), flow=0.0)
    assert out == []  # nobody is mixing


def test_never_flattens_never_done() -> None:
    rng = np.random.default_rng(0)
    out, _ = run_core(MixingParams(), lambda t: 0.5 + 0.2 * rng.random())
    assert not [e for _, e in out if isinstance(e, MixingDoneEvent)]


def test_ingredient_added_mid_mix_raises_reference() -> None:
    def u(t: float) -> float:
        return float(decay(0.5)(t) if t < 20 else decay(0.5, 3)(t - 19))

    out, _core = run_core(MixingParams(), u, until=50)
    done = [t for t, e in out if isinstance(e, MixingDoneEvent)]
    assert len(done) == 1  # done once (it may conclude before or after the addition)
    core2 = MixingCore(MixingParams())
    for k in range(300):
        core2.update(k / 10, 1.0, 0.1 if k < 100 else 0.6)
    assert core2.baseline == pytest.approx(0.6)


def test_inconclusive_dark_and_flat() -> None:
    out, core = run_core(MixingParams(), decay(0.5), bright=10)
    assert kinds([e for _, e in out]) == ["MixingInconclusive"]
    assert out[0][1].reason == "too_dark" and core.finished
    out, _ = run_core(MixingParams(), lambda t: 1e-5)
    assert [e.reason for _, e in out if isinstance(e, MixingInconclusive)] == ["no_contrast"]


def test_max_mix_seconds_stops_judging() -> None:
    out, core = run_core(MixingParams(max_mix_seconds=5), decay(0.5, tau=30))
    assert core.finished and not [e for _, e in out if isinstance(e, MixingDoneEvent)]


def test_params_overrides_and_tuned_subset() -> None:
    p = MixingParams().with_overrides({"slope_eps": 0.02, "bogus": 1.0, "smooth_n": 3.0})
    assert p.slope_eps == 0.02 and p.smooth_n == 3
    assert set(p.tuned()) == set(MixingParams.TUNABLE)


async def test_camera_detector_in_pipeline() -> None:
    frames = [img for _, img in SynthMixer(SPEC).frames()]
    det = CameraMixingDetector()
    det.arm(0.0, 60.0)
    events: list[object] = []
    pipe = VisionPipeline(ArraySource(frames, fps=SPEC.fps), _clock(), [det], post=events.append)
    await pipe.run(sequential=True)
    assert kinds(events)[:1] == ["MixingStarted"]
    assert det.last is not None
    det.disarm()
    assert det.process(ImageFrame(0, 0, frames[0])) == []


def _clock() -> FakeClock:
    return FakeClock()


# --- tuning ---------------------------------------------------------------------------------
@pytest.fixture
def two_videos(tmp_path: Path) -> Path:
    write_video(SPEC, tmp_path)
    write_video(
        SynthSpec("t_slow", tau_s=3.0, start_s=1.5, tail_s=4.0, seed=8, shadow=True), tmp_path
    )
    return tmp_path


def test_tune_on_synthetic(two_videos: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        tm, "GRID", {"slope_eps": [0.004, 0.01, 0.03], "min_drop": [0.05, 0.1, 0.3]}
    )
    clips = [tm.load_clip(p) for p in tm.labeled_videos(two_videos)]
    assert len(clips) == 2 and all(c.synthetic for c in clips)
    assert (two_videos / "t_fast.features.json").exists()  # cached
    res = tm.tune(clips, n_random=4)
    assert res.n_candidates == 13 and len(res.loo_errors) == 2
    text = tm.report(res)
    assert "Real tuning has NOT been done" in text and "Leave-one-out" in text
    hit = [e for e in res.errors_best if e is not None]
    assert hit and all(abs(e) < 6 for e in hit)


def test_write_recipe_params(tmp_path: Path) -> None:
    src = find_recipe("test_mini")
    dst = tmp_path / src.name
    shutil.copy(src, dst)
    before = dst.read_text()
    tm.write_recipe_params(dst, "mix", {"slope_eps": 0.01, "min_drop": 0.2})
    after = dst.read_text()
    assert after.count("\n") == before.count("\n")  # minimal edit, layout kept
    r = load_recipe(dst)
    leaf = next(s for s in r.steps if s.id == "mix").completion
    assert isinstance(leaf, MixingDone) and leaf.detector == {"slope_eps": 0.01, "min_drop": 0.2}
    with pytest.raises(ValueError):
        tm.write_recipe_params(dst, "flour", {"x": 1})
    with pytest.raises(ValueError):
        tm.write_recipe_params(dst, "nope", {"x": 1})


async def test_tuned_params_reach_the_detector(tmp_path: Path) -> None:
    from app.scenarios.simulation import Simulation

    src = find_recipe("test_mini")
    dst = tmp_path / src.name
    shutil.copy(src, dst)
    tm.write_recipe_params(dst, "mix", {"slope_eps": 0.0123})
    sim = Simulation(load_recipe(dst))
    async with sim:
        sim.voice.add(0.5, "start")
        for i, t in enumerate((1, 2, 3, 4, 5)):
            sim.voice.add(t, "skip")
            sim.voice.add(t + 0.5, "yes")
            del i
        await sim.run_until(7)
    assert sim.mixing.armed and sim.mixing.core.p.slope_eps == 0.0123


def test_labeling_server(two_videos: Path) -> None:
    httpd = tm.serve(two_videos, port=0, block=False)
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        page = urllib.request.urlopen(base + "/").read().decode()
        assert "Mixing tuner" in page
        vids = json.loads(urllib.request.urlopen(base + "/api/videos").read())
        assert {v["name"] for v in vids} == {"t_fast.avi", "t_slow.avi"}
        feats = json.loads(urllib.request.urlopen(base + "/api/features/t_fast.avi").read())
        assert feats["rows"] and feats["meta"]["done_s"] == pytest.approx(SPEC.done_s, abs=0.01)
        req = urllib.request.Request(
            base + "/api/label/t_fast.avi",
            data=b'{"done_s": 4.25}',
            headers={"content-type": "application/json"},
            method="POST",
        )
        assert json.loads(urllib.request.urlopen(req).read())["ok"]
        assert json.loads((two_videos / "t_fast.json").read_text())["done_s"] == 4.25
        assert urllib.request.urlopen(base + "/video/t_fast.avi").read()[:4] == b"RIFF"
    finally:
        httpd.shutdown()


def test_committed_report_exists_and_is_honest() -> None:
    text = (ROOT / "docs" / "mixing_tuning_report.md").read_text()
    real = [
        p for p in tm.labeled_videos(ROOT / "data" / "mixing_videos") if "synthetic" not in p.parts
    ]
    if not real:
        assert "Real tuning has NOT been done" in text
