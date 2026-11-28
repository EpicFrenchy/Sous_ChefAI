"""Camera pipeline: source -> motion gate -> frame processors, all off the event loop.

- **Off-loop**: the gate and every processor for one frame run as a single job in a thread pool.
  If the previous job is still running when a new frame arrives, the new frame is dropped (and
  counted), so a slow detector lowers the effective rate instead of building a backlog.
- **Latency**: per frame, capture-to-result latency and processing time are kept in rolling
  stats (p50/p95/max) and logged every ``log_every`` frames.
- **Motion gate** (HEURISTIC): frame differencing on a downscaled grey ROI. Processors that
  declare ``needs_motion`` only run on moving frames, plus one ``keepalive_s`` frame so slow
  state changes (a marker leaving) still resolve.
- **Adaptive rate**: ``idle_fps`` while nothing moves, ``active_fps`` for ``hold_s`` after motion
  or while a step demands vision (a container is expected, mixing is armed).
- **Camera lost**: ``lost_after_s`` without a frame calls ``on_status(False)``; the next frame
  calls ``on_status(True)``.
"""

from __future__ import annotations

import asyncio
import logging
import statistics
from collections import deque
from collections.abc import Callable, Sequence
from concurrent.futures import Executor
from dataclasses import dataclass, field
from typing import Protocol

import cv2
import numpy as np

from app.domain.events import EventBase
from app.events.clock import Clock
from app.vision.camera import CameraSource, Image, ImageFrame, camera_pool

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Roi:
    """A region of interest as fractions of the frame (x, y, width, height in 0..1)."""

    x: float = 0.0
    y: float = 0.0
    w: float = 1.0
    h: float = 1.0

    def pixels(self, width: int, height: int) -> tuple[int, int, int, int]:
        """(x0, y0, x1, y1) in pixels, clipped and at least 1 px."""
        x0 = round(self.x * width)
        y0 = round(self.y * height)
        x1 = max(x0 + 1, min(width, round((self.x + self.w) * width)))
        y1 = max(y0 + 1, min(height, round((self.y + self.h) * height)))
        return x0, y0, x1, y1

    def crop(self, img: Image) -> Image:
        """The ROI of an image (a view, not a copy)."""
        h, w = img.shape[:2]
        x0, y0, x1, y1 = self.pixels(w, h)
        return img[y0:y1, x0:x1]


@dataclass(frozen=True)
class MotionParams:
    """Tunables for the motion gate."""

    width: int = 160
    #: Grey-level change that counts a pixel as moving.
    pixel_delta: int = 18
    #: Fraction of ROI pixels that must change.
    min_fraction: float = 0.01


class MotionGate:
    """Frame differencing in an ROI. HEURISTIC: lighting flicker or auto-exposure can read as
    motion; a perfectly still hand reads as none."""

    def __init__(self, roi: Roi | None = None, p: MotionParams | None = None) -> None:
        self.roi = roi or Roi()
        self.p = p or MotionParams()
        self._prev: Image | None = None
        self.score = 0.0

    def reset(self) -> None:
        """Forget the previous frame."""
        self._prev = None

    def update(self, img: Image) -> bool:
        """Whether this frame moved relative to the previous one."""
        crop = self.roi.crop(img)
        h, w = crop.shape[:2]
        scale = self.p.width / max(1, w)
        small = cv2.resize(
            crop, (self.p.width, max(1, int(h * scale))), interpolation=cv2.INTER_AREA
        )
        grey: Image = np.asarray(
            cv2.GaussianBlur(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), (5, 5), 0), dtype=np.uint8
        )
        prev, self._prev = self._prev, grey
        if prev is None or prev.shape != grey.shape:
            self.score = 0.0
            return True  # first frame: let processors see it
        diff = cv2.absdiff(grey, prev)
        self.score = float(np.count_nonzero(diff > self.p.pixel_delta)) / diff.size
        return self.score >= self.p.min_fraction


@dataclass
class AdaptiveRate:
    """Chooses the capture rate."""

    idle_fps: float = 2.0
    active_fps: float = 10.0
    hold_s: float = 3.0
    demand: bool = False
    _last_motion: float | None = None

    def update(self, t: float, moving: bool) -> float:
        """The rate to request after a frame at ``t``."""
        if moving:
            self._last_motion = t
        recent = self._last_motion is not None and t - self._last_motion <= self.hold_s
        return self.active_fps if (self.demand or recent) else self.idle_fps


@dataclass
class LatencyStats:
    """Rolling latency statistics in milliseconds."""

    window: int = 200
    latency_ms: deque[float] = field(default_factory=deque)
    process_ms: deque[float] = field(default_factory=deque)
    frames: int = 0
    dropped: int = 0
    gated: int = 0

    def add(self, latency_ms: float, process_ms: float) -> None:
        """Record one processed frame."""
        self.frames += 1
        for q, v in ((self.latency_ms, latency_ms), (self.process_ms, process_ms)):
            q.append(v)
            while len(q) > self.window:
                q.popleft()

    @staticmethod
    def _pct(q: Sequence[float], p: float) -> float:
        if not q:
            return 0.0
        s = sorted(q)
        return s[min(len(s) - 1, round(p * (len(s) - 1)))]

    def summary(self) -> dict[str, float]:
        """p50/p95/max of latency and processing time, plus counters."""
        lat, proc = list(self.latency_ms), list(self.process_ms)
        return {
            "frames": self.frames,
            "dropped": self.dropped,
            "gated": self.gated,
            "latency_p50_ms": round(self._pct(lat, 0.5), 1),
            "latency_p95_ms": round(self._pct(lat, 0.95), 1),
            "latency_max_ms": round(max(lat, default=0.0), 1),
            "process_p50_ms": round(statistics.median(proc), 1) if proc else 0.0,
        }


class Processor(Protocol):
    """Turns an image frame into events. Runs in a worker thread: no asyncio inside."""

    name: str
    needs_motion: bool

    def process(self, frame: ImageFrame, moving: bool) -> list[EventBase]:
        """Consume one frame."""


@dataclass(frozen=True)
class FrameResult:
    """What one frame produced (for the dashboard and the session log)."""

    frame: ImageFrame
    moving: bool
    motion_score: float
    events: list[EventBase]
    latency_ms: float
    process_ms: float


class VisionPipeline:
    """Runs processors on a camera source."""

    def __init__(
        self,
        source: CameraSource,
        clock: Clock,
        processors: Sequence[Processor],
        *,
        post: Callable[[EventBase], None],
        gate: MotionGate | None = None,
        rate: AdaptiveRate | None = None,
        executor: Executor | None = None,
        keepalive_s: float = 1.0,
        lost_after_s: float = 2.0,
        log_every: int = 100,
        on_result: Callable[[FrameResult], None] | None = None,
        on_status: Callable[[bool], None] | None = None,
    ) -> None:
        self.source = source
        self.clock = clock
        self.processors = list(processors)
        self.post = post
        self.gate = gate or MotionGate()
        self.rate = rate or AdaptiveRate()
        self.executor = executor or camera_pool()
        self.keepalive_s = keepalive_s
        self.lost_after_s = lost_after_s
        self.log_every = log_every
        self.on_result = on_result
        self.on_status = on_status
        self.stats = LatencyStats()
        self.lost = False
        self._last_frame_t: float | None = None
        self._last_full: float | None = None
        self._busy: asyncio.Future[FrameResult] | None = None

    def _work(self, frame: ImageFrame, now: Callable[[], float]) -> FrameResult:
        start = now()
        moving = self.gate.update(frame.image)
        full = moving or self._last_full is None or frame.t - self._last_full >= self.keepalive_s
        events: list[EventBase] = []
        for p in self.processors:
            if p.needs_motion and not full:
                continue
            events.extend(p.process(frame, moving))
        if full:
            self._last_full = frame.t
        else:
            self.stats.gated += 1
        end = now()
        return FrameResult(
            frame,
            moving,
            self.gate.score,
            events,
            latency_ms=(end - frame.t) * 1000,
            process_ms=(end - start) * 1000,
        )

    def _done(self, res: FrameResult) -> None:
        self.stats.add(res.latency_ms, res.process_ms)
        for ev in res.events:
            self.post(ev)
        fps = self.rate.update(res.frame.t, res.moving)
        self.source.set_fps(fps)
        if self.on_result:
            self.on_result(res)
        if self.log_every and self.stats.frames % self.log_every == 0:
            log.info("vision %s", self.stats.summary())

    def _set_lost(self, lost: bool) -> None:
        if lost != self.lost:
            self.lost = lost
            log.warning("camera %s", "lost" if lost else "restored")
            if self.on_status:
                self.on_status(not lost)

    async def run(self, *, sequential: bool = False) -> None:
        """Process frames until the source ends.

        ``sequential=True`` waits for every frame (deterministic; recorded-video tests and
        tuning). The default drops frames while a job is still running (live cameras).
        """
        loop = asyncio.get_running_loop()
        async for frame in self.source.frames():
            now = self.clock.monotonic()
            if frame is None:
                if self._last_frame_t is None or now - self._last_frame_t >= self.lost_after_s:
                    self._set_lost(True)
                continue
            self._last_frame_t = now
            self._set_lost(False)
            if sequential:
                res = await loop.run_in_executor(self.executor, self._work, frame, self._now)
                self._done(res)
                continue
            if self._busy is not None and not self._busy.done():
                self.stats.dropped += 1
                continue
            fut = loop.run_in_executor(self.executor, self._work, frame, self._now)
            self._busy = fut
            fut.add_done_callback(self._finish)
        if self._busy is not None:
            await asyncio.gather(self._busy, return_exceptions=True)

    def _now(self) -> float:
        return self.clock.monotonic()

    def _finish(self, fut: asyncio.Future[FrameResult]) -> None:
        if fut.cancelled():
            return
        exc = fut.exception()
        if exc is not None:
            log.exception("vision processor failed", exc_info=exc)
            return
        self._done(fut.result())
