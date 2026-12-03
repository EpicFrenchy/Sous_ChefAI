"""Milestone 5: detection and step flow, end to end, with positive evidence only.

- Real ``cv2.aruco`` markers rendered onto the wood table under rotation, blur, glare and
  partial occlusion are detected; the negatives (empty table, hands only, white object, the
  wrong tag, an unregistered tag) never confirm the expected ingredient.
- A recorded video through ``VideoFileCameraSource`` → ``VisionPipeline`` →
  ``ContainerRecognizer`` → ``SensorFusion`` → engine: the empty table gives 0 confirmations;
  the same video with the sugar tag from second 3 gives exactly one, after the stability window.
- With the simulated scale, a weight step advances only when the container is confirmed **and**
  the weight is reached; either one alone is not enough.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import numpy as np
import pytest

from app.domain.actions import Speak
from app.domain.events import (
    EventBase,
    IngredientConfirmed,
    SessionStarted,
    WrongIngredientShown,
)
from app.domain.recipe import Recipe
from app.engine.state import WeightPhase
from app.events.bus import EventBus
from app.events.clock import FakeClock
from app.fusion.hub import SensorFusion
from app.recipes.loader import find_recipe, load_recipe
from app.runtime import SessionRuntime
from app.scenarios.simulation import Simulation
from app.sensors.weight_tracker import WeightTracker
from app.vision.camera import ImageFrame, VideoFileCameraSource
from app.vision.markers import ArucoDetector, ContainerRecognizer, ContainerRegistry
from app.vision.pipeline import FrameResult, VisionPipeline
from app.vision.synthetic import (
    MarkerPlacement,
    _marker_quad,
    empty_table_video,
    overlay_marker_video,
    paste_marker,
    wood_table,
    write_video,
)

SUGAR = 2  # test_mini: granulated sugar (data/containers.json)
FLOUR = 1
UNREGISTERED = 33
FPS = 10.0


def sugar_first() -> Recipe:
    """test_mini starting at its sugar step (tag 2)."""
    d = load_recipe(find_recipe("test_mini")).model_dump(mode="json")
    d["steps"] = [s for s in d["steps"] if s["id"] != "flour"]
    for i, s in enumerate(d["steps"], 1):
        s["order"] = i
    return Recipe.model_validate(d)


# --- detector + recognizer on rendered frames ------------------------------------------------
def table_with(marker: MarkerPlacement | None, **fx: float) -> np.ndarray:
    """A wood-table frame, optionally with a tag, then the requested degradations."""
    import cv2

    img = wood_table(640, 480, 0).copy()
    if marker is not None:
        paste_marker(img, marker)
    if fx.get("glare"):
        cx, cy = marker.center if marker else (320, 240)
        r = (marker.side_px if marker else 90) * 0.35
        yy, xx = np.mgrid[0:480, 0:640]
        blob = np.exp(-(((xx - cx - r * 0.3) ** 2 + (yy - cy) ** 2) / (2 * r**2)))
        img = np.clip(img + blob[..., None] * 255 * fx["glare"], 0, 255).astype(np.uint8)
    if fx.get("occlusion") and marker is not None:
        # A thumb over the left part of the tag (its white border and the first cells).
        quad = _marker_quad(marker, 6 + 2 * marker.quiet_zone_cells)
        x0, x1 = quad[:, 0].min(), quad[:, 0].max()
        y0, y1 = quad[:, 1].min(), quad[:, 1].max()
        xe = int(x0 + (x1 - x0) * fx["occlusion"])
        cv2.rectangle(img, (int(x0) - 5, int(y0) - 5), (xe, int(y1) + 5), (95, 135, 200), -1)
    if fx.get("blur"):
        img = np.asarray(cv2.GaussianBlur(img, (0, 0), fx["blur"]), dtype=np.uint8)
    return img


@pytest.mark.parametrize(
    "rot,fx",
    [
        (0, {}),
        (37, {}),
        (135, {}),
        (250, {}),
        (20, {"blur": 2.0}),
        (60, {"glare": 0.5}),
        (20, {"occlusion": 0.1}),
        (15, {"blur": 1.5, "glare": 0.4}),
    ],
    ids=["plain", "rot37", "rot135", "rot250", "blur", "glare", "occluded", "blur+glare"],
)
def test_rendered_tag_on_the_table_is_detected_and_confirmed(
    rot: float, fx: dict[str, float]
) -> None:
    m = MarkerPlacement(SUGAR, (330, 250), 90, rotation_deg=rot, tilt_deg=10)
    img = table_with(m, **fx)
    assert [d.id for d in ArucoDetector().detect(img)] == [SUGAR]
    rec = ContainerRecognizer(ContainerRegistry.from_file())
    rec.expect(SUGAR, "granulated sugar")
    events = feed(rec, [img] * 15)
    assert [type(e).__name__ for e in events if not _candidate(e)] == ["IngredientConfirmed"]


def _candidate(e: EventBase) -> bool:
    return type(e).__name__ == "IngredientCandidateSeen"


def feed(rec: ContainerRecognizer, frames: list[np.ndarray]) -> list[EventBase]:
    out: list[EventBase] = []
    for i, img in enumerate(frames):
        out += rec.process(ImageFrame(i / FPS, i + 1, img, "test"))
    return out


def negatives() -> dict[str, list[np.ndarray]]:
    w, h = 640, 480
    return {
        "empty table": empty_table_video(seconds=3, hands=False, white_object=False),
        "hands only": empty_table_video(seconds=3, white_object=False, glare=False),
        "white object": empty_table_video(seconds=3, hands=False, glare=False),
        "everything": empty_table_video(seconds=3, seed=4),
        "unregistered tag": [
            table_with(MarkerPlacement(UNREGISTERED, (w / 2, h / 2), 90, rotation_deg=5))
        ]
        * 30,
    }


@pytest.mark.parametrize("name", list(negatives()))
def test_negatives_confirm_nothing(name: str) -> None:
    rec = ContainerRecognizer(ContainerRegistry.from_file())
    rec.expect(SUGAR, "granulated sugar")
    events = feed(rec, negatives()[name])
    assert [e for e in events if isinstance(e, IngredientConfirmed | WrongIngredientShown)] == []
    if name == "unregistered tag":
        assert UNREGISTERED in rec.unregistered_seen
    else:
        assert not rec.unregistered_seen


def test_wrong_tag_gives_a_wrong_ingredient_event_not_a_confirmation() -> None:
    rec = ContainerRecognizer(ContainerRegistry.from_file())
    rec.expect(SUGAR, "granulated sugar")
    img = table_with(MarkerPlacement(FLOUR, (320, 240), 90, rotation_deg=12))
    events = feed(rec, [img] * 20)
    assert not [e for e in events if isinstance(e, IngredientConfirmed)]
    wrong = [e for e in events if isinstance(e, WrongIngredientShown)]
    assert len(wrong) == 1
    assert (wrong[0].ingredient, wrong[0].expected) == ("all-purpose flour", "granulated sugar")


# --- recorded video through the whole chain -------------------------------------------------
async def run_video(path: Path) -> tuple[list[tuple[float, IngredientConfirmed]], SessionRuntime]:
    """``VideoFileCameraSource`` → pipeline → recognizer → fusion → engine, on a FakeClock that
    follows the video's timestamps. Returns (frame time, confirmation) pairs."""
    recipe = sugar_first()
    clock = FakeClock()
    bus = EventBus(clock)
    tracker = WeightTracker()
    rt = SessionRuntime(recipe, clock, bus, tracker=tracker)
    rec = ContainerRecognizer(
        ContainerRegistry.from_recipe(recipe, base=ContainerRegistry.from_file())
    )
    fusion = SensorFusion(rt.post, tracker=tracker, recognizer=rec)
    rt.on_action = fusion.on_action
    confirmed: list[tuple[float, IngredientConfirmed]] = []

    def on_result(res: FrameResult) -> None:
        clock.advance_to(max(clock.monotonic(), res.frame.t))
        for ev in res.events:
            if isinstance(ev, IngredientConfirmed):
                confirmed.append((res.frame.t, ev))
        fusion.on_frame_result(res)

    await bus.start()
    rt.post(SessionStarted(recipe_id=recipe.id))
    await rt.pump()
    assert rt.state.weight_phase is WeightPhase.AWAIT_CONTAINER
    pipe = VisionPipeline(
        VideoFileCameraSource(path, fps=FPS), clock, [rec], post=lambda e: None, on_result=on_result
    )
    await pipe.run(sequential=True)
    await rt.pump()
    await bus.stop()
    assert pipe.stats.frames >= 50
    return confirmed, rt


def test_video_of_an_empty_table_confirms_nothing(tmp_path: Path) -> None:
    path = Path(write_video(empty_table_video(seconds=6, fps=FPS), str(tmp_path / "e.avi"), FPS))
    confirmed, rt = asyncio.run(run_video(path))
    assert confirmed == []
    assert rt.state.step.id == "sugar" and rt.state.weight_phase is WeightPhase.AWAIT_CONTAINER
    said = [i.action.text for i in rt.trace if isinstance(i.action, Speak)]
    assert not any(t.startswith("Got the") for t in said)


def test_video_with_the_sugar_tag_from_second_3_confirms_once(tmp_path: Path) -> None:
    frames = overlay_marker_video(empty_table_video(seconds=6, fps=FPS), SUGAR, from_s=3.0)
    path = Path(write_video(frames, str(tmp_path / "s.avi"), FPS))
    confirmed, rt = asyncio.run(run_video(path))
    assert len(confirmed) == 1, confirmed
    t, ev = confirmed[0]
    assert ev.marker_id == SUGAR and ev.ingredient == "granulated sugar" and ev.evidence == "camera"
    # Not before the tag appeared plus the stability window (8 frames over >= 0.7 s).
    assert 3.0 + 0.7 - 1e-6 <= t <= 3.0 + 1.5, t
    said = [i.action.text for i in rt.trace if isinstance(i.action, Speak)]
    assert sum(x.startswith("Got the") for x in said) == 1
    assert rt.state.weight_phase is WeightPhase.POURING


# --- step flow with the simulated scale ------------------------------------------------------
async def _sim(container_at: float | None, pour_at: float | None, until: float) -> Simulation:
    sim = Simulation(sugar_first())
    async with sim:
        await sim.post_now(SessionStarted(recipe_id="test_mini"))
        if container_at is not None:
            sim.camera.show(SUGAR, container_at, duration=2.0)
        if pour_at is not None:
            sim.scale.pour(pour_at, 99.0, rate=30.0)
        await sim.run_until(until)
    return sim


def test_weight_alone_does_not_advance() -> None:
    """Sugar poured but its container never shown: still on the sugar step, not weighing."""
    sim = asyncio.run(_sim(container_at=None, pour_at=1.0, until=15.0))
    st = sim.runtime.state
    assert st.step.id == "sugar" and st.weight_phase is WeightPhase.AWAIT_CONTAINER


def test_confirmation_alone_does_not_advance() -> None:
    sim = asyncio.run(_sim(container_at=1.0, pour_at=None, until=15.0))
    st = sim.runtime.state
    assert st.step.id == "sugar" and st.weight_phase is WeightPhase.POURING


def test_confirmation_then_weight_advances() -> None:
    sim = asyncio.run(_sim(container_at=1.0, pour_at=4.0, until=15.0))
    assert sim.runtime.state.step.id == "salt"
    said = [i.action.text for i in sim.runtime.trace if isinstance(i.action, Speak)]
    got = next(i for i, x in enumerate(said) if x.startswith("Got the"))
    stop = next(i for i, x in enumerate(said) if x.startswith("Stop"))
    assert got < stop
