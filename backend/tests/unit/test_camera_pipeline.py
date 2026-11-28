"""H3: camera sources, browser camera protocol, motion gate, adaptive rate, pipeline."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.api.main import create_app
from app.domain.events import EventBase
from app.events.clock import RealClock
from app.vision.camera import (
    ArraySource,
    BrowserStreamSource,
    ImageFrame,
    VideoFileSource,
    WebcamSource,
    decode_jpeg,
    encode_jpeg,
)
from app.vision.camera_protocol import (
    CameraProtocolError,
    decode_camera_frame,
    encode_camera_frame,
    parse_camera_hello,
)
from app.vision.pipeline import AdaptiveRate, LatencyStats, MotionGate, Roi, VisionPipeline

ROOT = Path(__file__).resolve().parents[3]


def blank(w: int = 320, h: int = 240, v: int = 120) -> np.ndarray:
    return np.full((h, w, 3), v, dtype=np.uint8)


def with_square(x: int, y: int, s: int = 40) -> np.ndarray:
    img = blank()
    img[y : y + s, x : x + s] = 250
    return img


# --- protocol -------------------------------------------------------------------------------
def test_camera_frame_vector() -> None:
    v = json.loads((ROOT / "data" / "fixtures" / "camera_frame_vector.json").read_text())
    jpeg = bytes.fromhex(v["jpeg_hex"])
    assert encode_camera_frame(v["seq"], v["capture_ms"], jpeg).hex() == v["frame_hex"]
    f = decode_camera_frame(bytes.fromhex(v["frame_hex"]))
    assert (f.seq, f.capture_ms, f.jpeg) == (v["seq"], v["capture_ms"], jpeg)


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"\x01\x01" + b"\x00" * 10,
        encode_camera_frame(1, 0, b"notjpeg"),
        b"\x02" + encode_camera_frame(1, 0, b"\xff\xd8")[1:],
        encode_camera_frame(1, 0, b"\xff\xd8" + b"\x00" * (600 * 1024)),
    ],
)
def test_bad_frames(data: bytes) -> None:
    with pytest.raises(CameraProtocolError):
        decode_camera_frame(data)


def test_hello_parsing() -> None:
    h = parse_camera_hello('{"type":"hello","protocol":1,"width":640,"height":480,"fps":10}')
    assert (h.width, h.fps) == (640, 10.0)
    for bad in ("x", '{"type":"hello","protocol":2,"width":1,"height":1,"fps":1}', '{"type":"x"}'):
        with pytest.raises(CameraProtocolError):
            parse_camera_hello(bad)


def test_jpeg_roundtrip() -> None:
    img = with_square(50, 60)
    out = decode_jpeg(encode_jpeg(img, 90))
    assert out is not None and out.shape == img.shape
    assert np.abs(out.astype(int) - img.astype(int)).mean() < 3
    assert decode_jpeg(b"\xff\xd8garbage") is None


def test_ws_camera_endpoint() -> None:
    app = create_app(serve_frontend=False)
    client = TestClient(app)
    with client.websocket_connect("/ws/camera") as ws:
        ws.send_text(
            json.dumps({"type": "hello", "protocol": 1, "width": 320, "height": 240, "fps": 10})
        )
        welcome = json.loads(ws.receive_text())
        assert welcome["type"] == "welcome" and welcome["fps"] == 10
        ws.send_bytes(encode_camera_frame(7, 1.0, encode_jpeg(blank())))
        ws.send_bytes(b"\x01")
        err = json.loads(ws.receive_text())
        assert err["code"] == "bad_frame" and not err["fatal"]
        src: BrowserStreamSource = app.state.browser_camera
        assert src.received == 1
    with client.websocket_connect("/ws/camera") as ws:
        ws.send_text('{"type":"hello","protocol":9,"width":1,"height":1,"fps":1}')
        assert json.loads(ws.receive_text())["code"] == "bad_hello"


async def test_browser_source_keeps_newest_and_reports_loss() -> None:
    src = BrowserStreamSource(RealClock(), lost_after_s=0.2)
    rates: list[float] = []
    src.on_fps = rates.append
    for i in range(3):
        src.push(encode_jpeg(with_square(10 * i, 10)), i)
    src.push(b"\xff\xd8bad", 9)
    src.push(encode_jpeg(blank()), 10)
    got: list[ImageFrame | None] = []

    async def go() -> None:
        async for f in src.frames():
            got.append(f)
            if len(got) == 2:
                await src.close()

    await asyncio.wait_for(go(), 3)
    assert isinstance(got[0], ImageFrame) and got[0].seq == 10  # older ones dropped
    assert got[1] is None  # nothing more: lost
    assert src.dropped == 4
    src.set_fps(2.0)
    assert rates == [2.0]


# --- sources --------------------------------------------------------------------------------
class FakeCapture:
    def __init__(self, frames: list[np.ndarray | None], opened: bool = True) -> None:
        self.frames = frames
        self.opened = opened
        self.released = False
        self.props: dict[int, float] = {}

    def isOpened(self) -> bool:
        return self.opened

    def read(self) -> tuple[bool, Any]:
        if not self.frames:
            return False, None
        f = self.frames.pop(0)
        return (f is not None), f

    def set(self, prop: int, value: float) -> bool:
        self.props[prop] = value
        return True

    def get(self, prop: int) -> float:
        return self.props.get(prop, 0.0)

    def release(self) -> None:
        self.released = True


async def test_webcam_reopens_after_failure() -> None:
    caps = [FakeCapture([], opened=False), FakeCapture([blank(), None]), FakeCapture([blank()] * 3)]
    made: list[FakeCapture] = []

    def opener(_: int | str) -> FakeCapture:
        made.append(caps.pop(0))
        return made[-1]

    cam = WebcamSource(RealClock(), 0, fps=100, opener=opener, reopen_backoff_s=(0.01,))
    got: list[ImageFrame | None] = []

    async def go() -> None:
        async for f in cam.frames():
            got.append(f)
            if len([g for g in got if g is not None]) == 3:
                await cam.close()

    await asyncio.wait_for(go(), 3)
    kinds = ["F" if g is not None else "-" for g in got]
    assert kinds == ["-", "F", "-", "F", "F"]  # failed open, frame, read failure, reopened
    assert cam.opens == 2 and cam.failures == 1 and made[1].released
    assert made[2].props[cv2.CAP_PROP_FRAME_WIDTH] == 1280


async def test_video_file_source_decimates(tmp_path: Path) -> None:
    path = tmp_path / "v.avi"
    w = cv2.VideoWriter(str(path), cv2.VideoWriter.fourcc(*"MJPG"), 30, (320, 240))
    assert w.isOpened()
    for i in range(60):
        w.write(with_square(i * 4, 100))
    w.release()
    src = VideoFileSource(path, fps=10)
    assert src.native_fps == pytest.approx(30) and src.duration_s == pytest.approx(2.0)
    frames = [f async for f in src.frames() if f is not None]
    assert len(frames) == 20
    assert frames[1].t - frames[0].t == pytest.approx(0.1, abs=0.01)
    with pytest.raises(FileNotFoundError):
        VideoFileSource(tmp_path / "missing.avi")


# --- gate, rate, pipeline ------------------------------------------------------------------
def test_motion_gate_and_roi() -> None:
    g = MotionGate()
    assert g.update(blank())  # first frame passes
    assert not g.update(blank())
    noisy = (blank().astype(int) + np.random.default_rng(0).integers(-4, 5, (240, 320, 3))).astype(
        np.uint8
    )
    assert not g.update(noisy)  # sensor noise is not motion
    assert g.update(with_square(100, 100))
    left = MotionGate(Roi(0, 0, 0.3, 1.0))
    left.update(blank())
    assert not left.update(with_square(250, 100))  # outside the ROI
    assert left.update(with_square(10, 100))
    assert Roi(0.5, 0.5, 0.5, 0.5).pixels(640, 480) == (320, 240, 640, 480)


def test_adaptive_rate() -> None:
    r = AdaptiveRate(idle_fps=2, active_fps=10, hold_s=3)
    assert r.update(0, False) == 2
    assert r.update(1, True) == 10
    assert r.update(3.9, False) == 10
    assert r.update(4.5, False) == 2
    r.demand = True
    assert r.update(10, False) == 10


class Counter:
    name = "counter"

    def __init__(self, needs_motion: bool = True, delay: float = 0.0) -> None:
        self.needs_motion = needs_motion
        self.delay = delay
        self.calls = 0
        self.threads: set[str] = set()

    def process(self, frame: ImageFrame, moving: bool) -> list[EventBase]:
        self.calls += 1
        self.threads.add(threading.current_thread().name)
        if self.delay:
            time.sleep(self.delay)
        return []


async def test_pipeline_gates_still_frames_with_keepalive() -> None:
    imgs = [blank()] * 20 + [with_square(i * 10, 50) for i in range(10)]
    src = ArraySource(imgs, fps=10)
    gated, always = Counter(), Counter(needs_motion=False)
    results: list[object] = []
    pipe = VisionPipeline(
        src,
        RealClock(),
        [gated, always],
        post=lambda e: None,
        keepalive_s=1.0,
        on_result=results.append,
    )
    await pipe.run(sequential=True)
    assert always.calls == 30
    # 1 first frame + keepalives at 1.0 s steps during the 2 s still part + 10 moving frames
    assert 12 <= gated.calls <= 14
    assert pipe.stats.gated == 30 - gated.calls
    assert all(t.startswith("camera") for t in always.threads)  # ran off the event loop
    s = pipe.stats.summary()
    assert s["frames"] == 30 and "latency_p95_ms" in s


async def test_pipeline_drops_frames_when_busy_and_reports_loss() -> None:
    clock = RealClock()

    class Live:
        def __init__(self) -> None:
            self.fps_requests: list[float] = []

        def set_fps(self, fps: float) -> None:
            self.fps_requests.append(fps)

        async def frames(self):
            for i in range(10):
                yield ImageFrame(clock.monotonic(), i, with_square(i * 20, 50))
                await asyncio.sleep(0.01)
            for _ in range(3):
                yield None
                await asyncio.sleep(0.05)
            yield ImageFrame(clock.monotonic(), 99, blank())

        async def close(self) -> None:
            pass

    src = Live()
    slow = Counter(needs_motion=False, delay=0.05)
    statuses: list[bool] = []
    pipe = VisionPipeline(
        src, clock, [slow], post=lambda e: None, lost_after_s=0.1, on_status=statuses.append
    )
    await pipe.run()
    assert pipe.stats.dropped >= 4
    assert slow.calls + pipe.stats.dropped == 11
    assert statuses == [False, True]
    assert src.fps_requests and src.fps_requests[0] == 10


def test_latency_stats() -> None:
    s = LatencyStats(window=3)
    for v in (10, 20, 30, 40):
        s.add(v, 1)
    assert list(s.latency_ms) == [20, 30, 40]
    assert s.summary()["latency_p50_ms"] == 30
