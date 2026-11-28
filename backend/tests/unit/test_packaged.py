"""H5: packaged-item detection (optional), "what is this?" identification, evaluation."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import cv2
import numpy as np
import pytest

from app.domain.events import Intent, QuestionAnswered, VoiceCommand
from app.engine import templates as T
from app.events.clock import FakeClock
from app.vision.camera import ImageFrame
from app.vision.identify import ClaudeVisionFallback, ItemIdentifier, dhash
from app.vision.markers import ContainerRecognizer, ContainerRegistry, synthetic_detections
from app.vision.packaged import (
    Detection,
    OnnxYoloDetector,
    PackagedItemDetector,
    PackagedSettings,
    TemporalSmoother,
    decode_yolov8,
    letterbox,
)
from app.vision.packaged_eval import Truth, evaluate, evaluate_dir, iou
from app.voice.intent_router import IntentRouter

ROOT = Path(__file__).resolve().parents[3]
CLASSES = ("butter_stick", "egg_carton")


def yolo_output(
    boxes: list[tuple[float, float, float, float, int, float]], anchors: int = 50
) -> np.ndarray:
    """[1, 4 + nc, anchors] with given (cx, cy, w, h, class, conf) rows, the rest empty."""
    out = np.zeros((1, 4 + len(CLASSES), anchors), dtype=np.float32)
    for i, (cx, cy, w, h, c, conf) in enumerate(boxes):
        out[0, :4, i] = (cx, cy, w, h)
        out[0, 4 + c, i] = conf
    return out


class FakeSession:
    def __init__(self, out: np.ndarray) -> None:
        self.out = out
        self.inputs: list[np.ndarray] = []

    def get_inputs(self) -> list[Any]:
        return [SimpleNamespace(name="images")]

    def run(self, names: Any, feed: dict[str, Any]) -> list[Any]:
        self.inputs.append(feed["images"])
        return [self.out]


def test_letterbox_shape_and_padding() -> None:
    img = np.zeros((480, 640, 3), dtype=np.uint8)
    x, r, (px, py) = letterbox(img, 640)
    assert x.shape == (1, 3, 640, 640) and x.dtype == np.float32
    assert r == 1.0 and (px, py) == (0, 80)


def test_decode_nms_and_unletterbox() -> None:
    out = yolo_output([(320, 320, 100, 60, 0, 0.9), (322, 321, 100, 60, 0, 0.8),  # duplicate
                       (100, 400, 50, 50, 1, 0.6), (500, 100, 40, 40, 1, 0.1)])  # fmt: skip
    dets = decode_yolov8(out, CLASSES, scale=1.0, pad=(0, 80))
    assert [d.label for d in dets] == ["butter_stick", "egg_carton"]
    assert dets[0].box == pytest.approx((270, 210, 370, 270), abs=0.5)
    with pytest.raises(ValueError):
        decode_yolov8(out, ("one",), 1.0, (0, 0))


def test_onnx_detector_with_fake_session() -> None:
    sess = FakeSession(yolo_output([(320, 320, 100, 60, 1, 0.95)]))
    det = OnnxYoloDetector(None, CLASSES, session=sess)
    got = det.detect(np.zeros((480, 640, 3), dtype=np.uint8))
    assert got[0].label == "egg_carton" and sess.inputs[0].shape == (1, 3, 640, 640)


def test_smoother_n_of_m_and_persistent_low() -> None:
    sm = TemporalSmoother(n=4, m=6, low_conf_s=1.0)
    hi = [Detection("egg_carton", 0.8, (0, 0, 1, 1))]
    lo = [Detection("egg_carton", 0.3, (0, 0, 1, 1))]
    seq = [hi, [], hi, hi, [], hi]
    res = [sm.update(i * 0.1, d)[0] for i, d in enumerate(seq)]
    assert res[:5] == [None] * 5 and res[5] == "egg_carton"
    sm2 = TemporalSmoother(low_conf_s=1.0)
    flags = [sm2.update(i * 0.25, lo)[1] for i in range(6)]
    assert flags == [False] * 4 + [True, True]


def test_settings_flag_is_off_by_default(tmp_path: Path) -> None:
    assert not PackagedSettings.from_env({}).enabled
    assert not PackagedSettings.from_env({"VISION_PACKAGED_ITEMS": "1"}).enabled  # no model
    m = tmp_path / "best.onnx"
    m.write_bytes(b"")
    m.with_suffix(".classes.txt").write_text("butter_stick\negg_carton\n")
    s = PackagedSettings.from_env({"VISION_PACKAGED_ITEMS": "1", "VISION_PACKAGED_MODEL": str(m)})
    assert s.enabled and s.classes == CLASSES


# --- identifier ---------------------------------------------------------------------------
class FakeVision:
    def __init__(self, name: str | None = "a bag of flour") -> None:
        self.name = name
        self.calls = 0

    async def name_item(self, jpeg: bytes) -> str | None:
        assert jpeg.startswith(b"\xff\xd8")
        self.calls += 1
        return self.name


def frame(seed: int = 0) -> ImageFrame:
    rng = np.random.default_rng(seed)
    img = cv2.resize(
        rng.integers(0, 255, (12, 16, 3), dtype=np.uint8),
        (640, 480),
        interpolation=cv2.INTER_NEAREST,
    )
    return ImageFrame(0.0, 1, np.asarray(img, dtype=np.uint8))


def packaged_with(label: str | None) -> PackagedItemDetector:
    p = PackagedItemDetector(OnnxYoloDetector(None, CLASSES, session=FakeSession(yolo_output([]))))
    p.smoother.stable = label
    return p


async def test_identifier_prefers_marker_then_packaged_then_llm() -> None:
    clock = FakeClock()
    rec = ContainerRecognizer(ContainerRegistry({1: "all-purpose flour"}))
    for i in range(10):
        rec.update(i / 10, synthetic_detections((1,)))
    vis = FakeVision()
    ident = ItemIdentifier(clock, rec, packaged_with("butter_stick"), vis)
    ident.observe(frame())
    a = await ident.identify()
    assert a.source == "marker" and a.answer == T.WHAT_IS_THIS_MARKER.format(
        label="all-purpose flour"
    )
    ident.recognizer = None
    assert (await ident.identify()).answer == "That looks like butter stick."
    ident.packaged = packaged_with(None)
    a = await ident.identify()
    assert a.source == "llm" and "a bag of flour" in a.answer and "can't be sure" in a.answer
    assert vis.calls == 1


async def test_identifier_cache_and_rate_limit() -> None:
    clock = FakeClock()
    vis = FakeVision()
    ident = ItemIdentifier(clock, fallback=vis, min_interval_s=10, max_calls=2)
    ident.observe(frame(0))
    await ident.identify()
    await ident.identify()  # same view: cached
    assert vis.calls == 1
    ident.observe(frame(1))
    a = await ident.identify()  # new view, but within 10 s: rate-limited
    assert a.source == "none" and a.answer == T.WHAT_IS_THIS_UNKNOWN and vis.calls == 1
    clock.advance(11)
    assert (await ident.identify()).source == "llm" and vis.calls == 2
    clock.advance(11)
    ident.observe(frame(2))
    assert (await ident.identify()).source == "none"  # max_calls reached
    assert dhash(frame(0).image) == dhash(frame(0).image)


async def test_identifier_without_any_source_and_failing_llm() -> None:
    ident = ItemIdentifier(FakeClock())
    assert (await ident.identify()).answer == T.WHAT_IS_THIS_UNKNOWN

    class Broken:
        async def name_item(self, jpeg: bytes) -> str | None:
            raise RuntimeError("network down")

    ident = ItemIdentifier(FakeClock(), fallback=Broken())
    ident.observe(frame())
    assert (await ident.identify()).source == "none"
    ev = await ident.answer("what is this")
    assert isinstance(ev, QuestionAnswered) and ev.question == "what is this"


async def test_persistent_low_confidence_prefetches_once() -> None:
    loop = asyncio.get_running_loop()
    vis = FakeVision()
    ident = ItemIdentifier(FakeClock(), fallback=vis)
    sess = FakeSession(yolo_output([(320, 320, 100, 60, 0, 0.35)]))
    p = PackagedItemDetector(
        OnnxYoloDetector(None, CLASSES, session=sess),
        TemporalSmoother(low_conf_s=0.5),
        on_persistent_low=ident.prefetch_from_thread(loop),
    )
    for i in range(10):
        p.process(ImageFrame(i * 0.1, i, frame().image))
    await asyncio.sleep(0.05)
    assert vis.calls == 1  # prefetched into the cache, nothing spoken
    ident.observe(frame())
    assert (await ident.identify()).source == "llm" and vis.calls == 1


async def test_claude_vision_request_shape() -> None:
    sent: dict[str, Any] = {}

    class Messages:
        async def create(self, **kw: Any) -> Any:
            sent.update(kw)
            return SimpleNamespace(
                stop_reason="end_turn",
                content=[SimpleNamespace(type="text", text="A stick of butter.")],
            )

    client = SimpleNamespace(beta=SimpleNamespace(messages=Messages()))
    fb = ClaudeVisionFallback(client=client)
    assert await fb.name_item(b"\xff\xd8x") == "a stick of butter"
    assert sent["model"] == "claude-opus-5-5" and sent["fallbacks"] == "default"
    img = sent["messages"][0]["content"][0]
    assert img["type"] == "image" and img["source"]["media_type"] == "image/jpeg"
    for reply, stop in (("unknown", "end_turn"), ("x", "refusal"), ("a b c d e f g h", "end_turn")):

        async def create(stop: str = stop, reply: str = reply, **kw: Any) -> Any:
            return SimpleNamespace(
                stop_reason=stop, content=[SimpleNamespace(type="text", text=reply)]
            )

        client.beta.messages.create = create
        assert await fb.name_item(b"\xff\xd8x") is None


# --- voice routing ------------------------------------------------------------------------
async def test_router_sends_what_is_this_to_the_identifier() -> None:
    ident = ItemIdentifier(FakeClock())
    r = IntentRouter(identifier=ident)
    res = await r.route("What's this?", 0.9, 1.0)
    assert res.reason == "identified" and isinstance(res.events[0], QuestionAnswered)
    plain = await IntentRouter().route("what am I holding", 0.9, 1.0)
    assert isinstance(plain.events[0], VoiceCommand)
    assert plain.events[0].intent is Intent.OTHER_QUESTION
    busy = await r.route("what is this", 0.9, 1.0, assistant_speaking=True)
    assert busy.events == []


# --- evaluation ---------------------------------------------------------------------------
def test_iou() -> None:
    assert iou((0, 0, 10, 10), (0, 0, 10, 10)) == 1.0
    assert iou((0, 0, 10, 10), (5, 0, 15, 10)) == pytest.approx(1 / 3)
    assert iou((0, 0, 1, 1), (2, 2, 3, 3)) == 0.0


def test_evaluate_counts_and_report() -> None:
    b = (0.0, 0.0, 10.0, 10.0)
    samples = [
        ([Truth("butter_stick", b)], [Detection("butter_stick", 0.9, b)]),  # TP
        ([Truth("butter_stick", b)], [Detection("egg_carton", 0.9, b)]),  # confusion
        ([Truth("egg_carton", b)], []),  # miss
        ([], [Detection("egg_carton", 0.8, b)]),  # false positive
        ([], [Detection("egg_carton", 0.3, b)]),  # below threshold: ignored
    ]
    res = evaluate(samples, CLASSES)
    pr = res.precision_recall()
    assert pr["butter_stick"] == (1.0, 0.5, 2)
    assert pr["egg_carton"] == (0.0, 0.0, 1)
    assert res.confusion["background"]["egg_carton"] == 1
    md = res.markdown()
    assert "| butter_stick | 1.00 | 0.50 | 2 |" in md and "Confusion matrix" in md


def test_evaluate_dir_with_yolo_labels(tmp_path: Path) -> None:
    (tmp_path / "images").mkdir()
    (tmp_path / "labels").mkdir()
    cv2.imwrite(str(tmp_path / "images" / "a.jpg"), np.zeros((100, 200, 3), dtype=np.uint8))
    (tmp_path / "labels" / "a.txt").write_text("1 0.5 0.5 0.2 0.4\n")
    res = evaluate_dir(
        tmp_path / "images",
        tmp_path / "labels",
        CLASSES,
        lambda img: [Detection("egg_carton", 0.9, (80, 30, 120, 70))],
    )
    assert res.precision_recall()["egg_carton"] == (1.0, 1.0, 1)


def test_capture_prompts_cover_variety() -> None:
    sys.path.insert(0, str(ROOT / "tools" / "dataset"))
    import capture  # type: ignore[import-not-found]

    p = capture.prompts(25)
    assert len(p) == 25 and len(set(p)) == len(capture.VARIETY)
