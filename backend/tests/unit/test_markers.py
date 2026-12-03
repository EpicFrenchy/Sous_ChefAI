"""H4: ArUco detection on synthetic images, the windowed recognizer, registry, marker PDF."""

from __future__ import annotations

import io
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest

from app.domain.events import (
    EventBase,
    IngredientCandidateSeen,
    IngredientConfirmed,
    IngredientLost,
    WrongIngredientShown,
)
from app.events.clock import FakeClock
from app.recipes.loader import find_recipe, load_recipe
from app.vision.camera import ArraySource, ImageFrame
from app.vision.markers import (
    ArucoDetector,
    ContainerRecognizer,
    ContainerRegistry,
    RecognizerParams,
    marker_image,
    synthetic_detections,
)
from app.vision.markers_cli import draw_detections
from app.vision.pipeline import VisionPipeline
from app.vision.synthetic import MarkerPlacement, Scene, held_container_video, render

ROOT = Path(__file__).resolve().parents[3]
DET = ArucoDetector()


def one(**kw: float) -> list[int]:
    scene_kw = {
        k: v
        for k, v in kw.items()
        if k in ("blur_sigma", "noise_std", "glare", "occlusion", "motion_blur_px")
    }
    place_kw = {k: v for k, v in kw.items() if k in ("rotation_deg", "tilt_deg")}
    side = kw.get("side", 80.0)
    m = MarkerPlacement(7, (320, 240), side, **place_kw)
    return [d.id for d in DET.detect(render(Scene(markers=(m,), **scene_kw)))]  # type: ignore[arg-type]


# --- detector on synthetic images ----------------------------------------------------------
def test_detector_api_and_marker_images() -> None:
    assert DET.api in ("ArucoDetector", "detectMarkers")
    assert marker_image(0).shape == (200, 200)
    with pytest.raises(ValueError):
        marker_image(50)


@pytest.mark.parametrize("rot", [0, 45, 90, 135, 180, 270])
def test_rotation(rot: float) -> None:
    assert one(rotation_deg=rot) == [7]


@pytest.mark.parametrize(
    "kw",
    [
        dict(tilt_deg=45),
        dict(tilt_deg=60),
        dict(blur_sigma=3),
        dict(noise_std=25),
        dict(motion_blur_px=9),
        dict(glare=0.6),
        dict(occlusion=0.1),
        dict(side=16),
    ],
    ids=lambda d: ",".join(f"{k}={v}" for k, v in d.items()),
)
def test_robust_conditions(kw: dict[str, float]) -> None:
    assert one(**kw) == [7]


@pytest.mark.parametrize(
    "kw",
    [dict(glare=1.0), dict(occlusion=0.3), dict(side=7)],
    ids=["full glare", "30% occluded", "7 px"],
)
def test_documented_failures(kw: dict[str, float]) -> None:
    """docs/markers.md lists these as misses; if they start passing, update the doc."""
    assert one(**kw) == []


def test_corners_center_area() -> None:
    img = render(Scene(markers=(MarkerPlacement(3, (200, 150), 100),)))
    (d,) = DET.detect(img)
    assert d.id == 3 and abs(d.center[0] - 200) < 2 and abs(d.center[1] - 150) < 2
    assert d.area == pytest.approx(100 * 100, rel=0.08)
    assert 0 < d.off_center < 0.4


# --- recognizer ----------------------------------------------------------------------------
def reg() -> ContainerRegistry:
    return ContainerRegistry({1: "flour", 2: "sugar", 11: "sugar"})


def feed(
    rec: ContainerRecognizer, seq: list[tuple[float, tuple[int, ...]]]
) -> list[tuple[float, EventBase]]:
    return [(t, e) for t, tags in seq for e in rec.update(t, synthetic_detections(tags))]


def frames(
    t0: float, t1: float, tags: tuple[int, ...], fps: float = 10
) -> list[tuple[float, tuple[int, ...]]]:
    n = round((t1 - t0) * fps)
    return [(round(t0 + i / fps, 3), tags) for i in range(n)]


def kinds(out: list[tuple[float, EventBase]]) -> list[tuple[str, int | None]]:
    return [
        (type(e).__name__, getattr(e, "marker_id", None))
        for _, e in out
        if not isinstance(e, IngredientCandidateSeen)
    ]


def test_confirmed_after_about_a_second_when_expected_and_lost() -> None:
    rec = ContainerRecognizer(reg())
    rec.expect(1, "flour")
    out = feed(rec, frames(0, 2, (1,)) + frames(2, 4, ()))
    conf = [(t, e) for t, e in out if isinstance(e, IngredientConfirmed)]
    assert len(conf) == 1 and 0.6 <= conf[0][0] <= 1.0
    assert conf[0][1].evidence == "camera" and conf[0][1].frames_seen == 8
    lost = [(t, e) for t, e in out if isinstance(e, IngredientLost)]
    assert len(lost) == 1 and lost[0][0] == pytest.approx(2.9, abs=0.15)


def test_no_marker_no_events() -> None:
    rec = ContainerRecognizer(reg())
    rec.expect(1, "flour")
    assert feed(rec, frames(0, 5, ())) == []


def test_nothing_expected_posts_no_confirmation() -> None:
    rec = ContainerRecognizer(reg())
    assert kinds(feed(rec, frames(0, 3, (1,)))) == []
    assert rec.presented == 1  # remembered, and judged when the engine asks
    assert [type(e).__name__ for e in rec.expect(1, "flour")] == ["IngredientConfirmed"]


def test_flicker_never_confirms() -> None:
    rec = ContainerRecognizer(reg())
    rec.expect(1, "flour")
    # Two frames on, two off, for 4 s: never one unbroken sighting.
    seq: list[tuple[float, tuple[int, ...]]] = [
        (round(i / 10, 2), (1,) if i % 4 < 2 else ()) for i in range(40)
    ]
    assert kinds(feed(rec, seq)) == []


def test_one_blurred_frame_is_tolerated_two_are_not() -> None:
    rec = ContainerRecognizer(reg())
    rec.expect(1, "flour")
    one: list[tuple[float, tuple[int, ...]]] = [
        (round(i / 10, 2), () if i % 4 == 3 else (1,)) for i in range(30)
    ]
    assert kinds(feed(rec, one)) == [("IngredientConfirmed", 1)]
    rec = ContainerRecognizer(reg())
    rec.expect(1, "flour")
    two: list[tuple[float, tuple[int, ...]]] = [
        (round(i / 10, 2), () if i % 5 in (3, 4) else (1,)) for i in range(40)
    ]
    assert kinds(feed(rec, two)) == []
    strict = ContainerRecognizer(reg(), RecognizerParams(max_missed=0))
    strict.expect(1, "flour")
    assert kinds(feed(strict, one)) == []


def test_another_tag_breaks_the_sighting() -> None:
    rec = ContainerRecognizer(reg())
    rec.expect(1, "flour")
    # Sugar decoded in 1 of every 4 frames while flour is held: ambiguous, so no decision.
    seq: list[tuple[float, tuple[int, ...]]] = [
        (round(i / 10, 2), (2,) if i % 4 == 3 else (1,)) for i in range(30)
    ]
    assert kinds(feed(rec, seq)) == []


def test_camera_stall_breaks_the_sighting() -> None:
    rec = ContainerRecognizer(reg())
    rec.expect(1, "flour")
    seq = frames(0, 0.5, (1,)) + frames(1.0, 1.4, (1,))  # 0.5 s without any frame
    assert kinds(feed(rec, seq)) == []


def test_wrong_container_needs_the_same_evidence() -> None:
    rec = ContainerRecognizer(reg())
    rec.expect(1, "flour")
    assert kinds(feed(rec, frames(0, 0.5, (2,)))) == []  # 0.5 s of sugar: undecided
    out = feed(rec, frames(0.5, 2.0, (2,)))
    assert kinds(out) == [("WrongIngredientShown", 2)]
    wrong = next(e for _, e in out if isinstance(e, WrongIngredientShown))
    assert wrong.ingredient == "sugar" and wrong.expected == "flour"
    out = feed(rec, frames(2.0, 4.0, (1,)))
    assert kinds(out) == [("IngredientLost", 2), ("IngredientConfirmed", 1)]


def test_largest_most_central_wins() -> None:
    rec = ContainerRecognizer(reg())
    rec.expect(2, "sugar")
    # synthetic_detections: first tag is centred and largest.
    assert kinds(feed(rec, frames(0, 1.5, (2, 1)))) == [("IngredientConfirmed", 2)]


def test_unregistered_marker_is_ignored_and_listed() -> None:
    rec = ContainerRecognizer(reg())
    rec.expect(1, "flour")
    assert feed(rec, frames(0, 1.5, (33,))) == []
    assert 33 in rec.unregistered_seen and rec.candidate is None


def test_recognizer_on_synthetic_handheld_video() -> None:
    """The acceptance check: a container raised and held is recognized within 1-2 s."""
    rec = ContainerRecognizer(reg())
    rec.expect(1, "flour")
    events: list[EventBase] = []
    times: list[float] = []

    async def go() -> None:
        src = ArraySource(held_container_video(1, seconds=3.0, start=0.3), fps=10)
        pipe = VisionPipeline(
            src,
            _Clock(),
            [rec],
            post=events.append,
            on_result=lambda r: (
                times.append(r.frame.t)
                if any(isinstance(e, IngredientConfirmed) for e in r.events)
                else None
            ),
        )
        await pipe.run(sequential=True)

    import asyncio

    asyncio.run(go())
    conf = [e for e in events if isinstance(e, IngredientConfirmed)]
    assert len(conf) == 1 and conf[0].marker_id == 1
    assert 0.3 + 0.7 <= times[0] <= 0.3 + 2.0


def _Clock() -> FakeClock:
    return FakeClock()


@pytest.mark.skipif(
    not (ROOT / "data" / "fixtures" / "vision").exists(),
    reason=(
        "no recorded marker videos in data/fixtures/vision/ (add *.mp4 with a sidecar "
        '*.json {"marker_id": N, "presented_by_s": T} to test on real footage)'
    ),
)
def test_recorded_marker_videos() -> None:  # pragma: no cover - needs footage
    import asyncio

    from app.vision.camera import VideoFileSource

    vids = sorted((ROOT / "data" / "fixtures" / "vision").glob("*.mp4"))
    if not vids:
        pytest.skip("data/fixtures/vision/ has no .mp4 files")
    for v in vids:
        meta = json.loads(v.with_suffix(".json").read_text())
        rec = ContainerRecognizer(ContainerRegistry.from_file())
        rec.expect(int(meta["marker_id"]), "recorded")
        events: list[EventBase] = []

        async def go(
            path: Path = v, r: ContainerRecognizer = rec, ev: list[EventBase] = events
        ) -> None:
            pipe = VisionPipeline(VideoFileSource(path, fps=10), _Clock(), [r], post=ev.append)
            await pipe.run(sequential=True)

        asyncio.run(go())
        pres = [e for e in events if isinstance(e, IngredientConfirmed)]
        assert pres and pres[0].marker_id == meta["marker_id"], v.name


# --- registry, PDF, overlay ----------------------------------------------------------------
def test_registry_file_and_recipes_agree() -> None:
    r = ContainerRegistry.from_file()
    for name in ("chocolate_chip_cookies", "pancakes", "test_mini"):
        recipe = load_recipe(find_recipe(name))
        for ing in recipe.ingredients:
            if ing.container_tag_id is not None:
                c = r.containers.get(ing.container_tag_id)
                assert c is not None, (
                    f"{name}: marker {ing.container_tag_id} not in containers.json"
                )
                assert c.ingredient == ing.name, (name, ing.name, c.ingredient)


def test_registry_validation(tmp_path: Path) -> None:
    p = tmp_path / "c.json"
    p.write_text(
        json.dumps(
            {
                "containers": [
                    {"marker_id": 1, "ingredient": "a"},
                    {"marker_id": 1, "ingredient": "b"},
                ]
            }
        )
    )
    with pytest.raises(ValueError, match="duplicate"):
        ContainerRegistry.from_file(p)
    p.write_text(json.dumps({"containers": [{"marker_id": 77, "ingredient": "a"}]}))
    with pytest.raises(ValueError, match="outside"):
        ContainerRegistry.from_file(p)
    base = ContainerRegistry.from_file()
    merged = ContainerRegistry.from_recipe(
        load_recipe(find_recipe("test_mini")), {40: "cocoa"}, base
    )
    assert merged.label(40) == "cocoa" and merged.containers[1].tare_g == 410


def test_marker_pdf(tmp_path: Path) -> None:
    sys.path.insert(0, str(ROOT / "scripts"))
    import make_markers  # type: ignore[import-not-found]

    out = tmp_path / "m.pdf"
    with redirect_stdout(io.StringIO()):
        make_markers.main(["--out", str(out), "--size-mm", "40"])
    data = out.read_bytes()
    assert (
        data.startswith(b"%PDF") and data.count(b"/Type /Page\n") + data.count(b"/Type /Page ") >= 1
    )
    # Every printed marker is detectable from the rendered page.
    pages = make_markers.pages(
        [(c.marker_id, c.label) for c in ContainerRegistry.from_file().containers.values()], 40
    )
    found: set[int] = set()
    for p in pages:
        a = np.asarray(p, dtype=np.uint8)
        small = np.asarray(
            cv2.resize(a, (a.shape[1] // 3, a.shape[0] // 3), interpolation=cv2.INTER_AREA),
            dtype=np.uint8,
        )
        found |= {d.id for d in DET.detect(small)}
    assert found == set(ContainerRegistry.from_file().containers)


def test_overlay_draws() -> None:
    img = render(Scene(markers=(MarkerPlacement(1, (320, 240), 90),)))
    dets = DET.detect(img)
    out = draw_detections(img, dets, ContainerRegistry.from_file(), presented=1)
    assert out.shape == img.shape and (out != img).any()
    assert ImageFrame(0, 1, out).size == (640, 480)


def test_markers_cli_on_video(tmp_path: Path) -> None:
    from app.vision.markers_cli import main

    path = tmp_path / "held.avi"
    w = cv2.VideoWriter(str(path), cv2.VideoWriter.fourcc(*"MJPG"), 10, (640, 480))
    for f in held_container_video(11, seconds=2.5):
        w.write(f)
    w.release()
    snap = tmp_path / "snap.png"
    buf = io.StringIO()
    with redirect_stdout(buf):
        main(["--video", str(path), "--snapshot", str(snap)])
    out = buf.getvalue()
    assert "EVENT IngredientCandidateSeen" in out and "presented: 11" in out
    assert snap.exists()


def _make_tags() -> Any:
    import importlib.util

    spec = importlib.util.spec_from_file_location("make_tags", ROOT / "tools" / "make_tags.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_make_tags_refuses_small_tags_and_takes_labels(tmp_path: Path) -> None:
    mt = _make_tags()
    with pytest.raises(SystemExit, match="between 40"):
        mt.main(["--out", str(tmp_path / "x.pdf"), "--size-mm", "30"])
    items = mt.tag_items(ContainerRegistry.from_file(), [1, 9], [(9, "brown sugar")])
    assert items == [(1, ContainerRegistry.from_file().containers[1].label), (9, "brown sugar")]
    with pytest.raises(SystemExit, match="0 to 49"):
        mt.tag_items(ContainerRegistry.from_file(), [50], [])
    out = tmp_path / "t.pdf"
    with redirect_stdout(io.StringIO()) as buf:
        mt.main(["--out", str(out), "--ids", "7", "--label", "7=sugar"])
    assert out.read_bytes().startswith(b"%PDF") and "matte paper" in buf.getvalue()
