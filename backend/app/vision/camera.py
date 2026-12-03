"""Camera sources: real images in, timestamped frames out.

``CameraSource.frames()`` is an async iterator of ``ImageFrame`` (BGR uint8). It yields ``None``
when a frame was due but none arrived (camera unplugged, browser tab hidden), so downstream code
can declare the camera lost. All blocking OpenCV calls run in an executor, off the event loop.

- ``WebcamSource``: a laptop or USB webcam via ``cv2.VideoCapture`` (the default setup). It
  asks for 1280x720: markers need about 48 px to be read while handheld (docs/marker_sweep.md),
  which at 640x480 limits a 50 mm marker to about 0.4 m.
- ``VideoFileSource``: a recorded video, in real time or as fast as possible (tests, tuning).
- ``BrowserStreamSource``: JPEG frames pushed from a browser over ``/ws/camera``
  (``docs/camera_protocol.md``).
- ``ArraySource``: frames from memory (synthetic tests).

Sources honour ``set_fps`` so the pipeline can lower the rate while nothing is happening.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import deque
from collections.abc import AsyncIterator, Callable, Iterable, Sequence
from concurrent.futures import Executor, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import cv2
import numpy as np
import numpy.typing as npt

from app.events.clock import Clock

log = logging.getLogger(__name__)

Image = npt.NDArray[np.uint8]

#: One shared worker pool for camera I/O and decoding.
_POOL: ThreadPoolExecutor | None = None


def camera_pool() -> ThreadPoolExecutor:
    """The process-wide thread pool for blocking camera work."""
    global _POOL
    if _POOL is None:
        _POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="camera")
    return _POOL


@dataclass(frozen=True)
class ImageFrame:
    """One captured image. ``t`` is host clock time at capture."""

    t: float
    seq: int
    image: Image
    source: str = "camera"

    @property
    def size(self) -> tuple[int, int]:
        """(width, height)."""
        h, w = self.image.shape[:2]
        return w, h


class CameraSource(Protocol):
    """A live stream of images."""

    def frames(self) -> AsyncIterator[ImageFrame | None]:
        """Frames in order; ``None`` when one was due and did not arrive."""

    def set_fps(self, fps: float) -> None:
        """Request a frame rate (sources may deliver less)."""

    async def close(self) -> None:
        """Release the device."""


class Capture(Protocol):
    """The subset of ``cv2.VideoCapture`` used here (fakeable in tests)."""

    def isOpened(self) -> bool:
        """Whether the device is open."""

    def read(self) -> tuple[bool, Any]:
        """Grab and decode a frame."""

    def set(self, prop: int, value: float) -> bool:
        """Set a property."""

    def get(self, prop: int) -> float:
        """Get a property."""

    def release(self) -> None:
        """Close."""


def open_webcam(index: int | str) -> Capture:
    """Open a webcam by index (or device path / URL)."""
    cap: Capture = cv2.VideoCapture(index)
    return cap


class WebcamSource:
    """A webcam via OpenCV, paced by a clock, reopened with backoff if it fails."""

    def __init__(
        self,
        clock: Clock,
        index: int | str = 0,
        *,
        width: int = 1280,
        height: int = 720,
        fps: float = 10.0,
        opener: Callable[[int | str], Capture] = open_webcam,
        executor: Executor | None = None,
        reopen_backoff_s: Sequence[float] = (0.5, 1.0, 2.0, 5.0),
        name: str = "webcam",
    ) -> None:
        self.clock = clock
        self.index = index
        self.width, self.height = width, height
        self.fps = fps
        self.opener = opener
        self.executor = executor or camera_pool()
        self.backoff = tuple(reopen_backoff_s)
        self.name = name
        self.cap: Capture | None = None
        self.failures = 0
        self.opens = 0
        self._closed = False
        self._seq = 0

    def set_fps(self, fps: float) -> None:
        """Change the capture pace."""
        self.fps = max(0.5, fps)

    async def _run(self, fn: Callable[[], Any]) -> Any:
        return await asyncio.get_running_loop().run_in_executor(self.executor, fn)

    async def _open(self) -> bool:
        def do() -> Capture | None:
            cap = self.opener(self.index)
            if not cap.isOpened():
                cap.release()
                return None
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, self.width)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self.height)
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)  # latest frame, not a stale queue
            return cap

        self.cap = await self._run(do)
        if self.cap is not None:
            self.opens += 1
        return self.cap is not None

    async def frames(self) -> AsyncIterator[ImageFrame | None]:
        """Capture until closed."""
        attempt = 0
        while not self._closed:
            if self.cap is None:
                if not await self._open():
                    yield None
                    await self.clock.sleep(self.backoff[min(attempt, len(self.backoff) - 1)])
                    attempt += 1
                    continue
                attempt = 0
            cap = self.cap
            assert cap is not None
            start = self.clock.monotonic()
            ok, img = await self._run(cap.read)
            if not ok or img is None:
                self.failures += 1
                log.warning("%s: read failed, reopening", self.name)
                with contextlib.suppress(Exception):
                    await self._run(cap.release)
                self.cap = None
                yield None
                continue
            self._seq += 1
            yield ImageFrame(
                self.clock.monotonic(), self._seq, np.ascontiguousarray(img), self.name
            )
            spent = self.clock.monotonic() - start
            await self.clock.sleep(max(0.0, 1.0 / self.fps - spent))

    async def close(self) -> None:
        """Release the camera."""
        self._closed = True
        if self.cap is not None:
            cap, self.cap = self.cap, None
            await self._run(cap.release)


class VideoFileSource:
    """A recorded video. ``clock=None`` replays as fast as possible with video timestamps.

    Frames are decimated to the requested fps (e.g. a 30 fps file at 10 fps keeps every third).
    """

    def __init__(
        self,
        path: Path,
        clock: Clock | None = None,
        *,
        fps: float | None = None,
        loop: bool = False,
        executor: Executor | None = None,
    ) -> None:
        self.path = path
        self.clock = clock
        self.loop = loop
        self.executor = executor or camera_pool()
        cap = cv2.VideoCapture(str(path))
        if not cap.isOpened():
            raise FileNotFoundError(f"cannot open video {path}")
        self.native_fps = float(cap.get(cv2.CAP_PROP_FPS)) or 30.0
        self.frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        cap.release()
        self.fps = fps or self.native_fps
        self._closed = False

    @property
    def duration_s(self) -> float:
        """Length of the video."""
        return self.frame_count / self.native_fps

    def set_fps(self, fps: float) -> None:
        """Change the decimation."""
        self.fps = max(0.5, min(fps, self.native_fps))

    async def frames(self) -> AsyncIterator[ImageFrame | None]:
        """Frames with ``t`` = video time (offset by the clock's start when real-time)."""
        loop = asyncio.get_running_loop()
        cap = cv2.VideoCapture(str(self.path))
        t0 = self.clock.monotonic() if self.clock else 0.0
        base = 0.0
        seq = 0
        next_t = 0.0
        try:
            while not self._closed:
                ok, img = await loop.run_in_executor(self.executor, cap.read)
                if not ok:
                    if not self.loop:
                        return
                    base += self.duration_s
                    cap.release()
                    cap = cv2.VideoCapture(str(self.path))
                    continue
                vt = base + (cap.get(cv2.CAP_PROP_POS_FRAMES) - 1) / self.native_fps
                if vt + 1e-6 < next_t:
                    continue  # decimate
                next_t = vt + 1.0 / self.fps
                if self.clock:
                    await self.clock.sleep(max(0.0, t0 + vt - self.clock.monotonic()))
                seq += 1
                yield ImageFrame(t0 + vt, seq, np.asarray(img, dtype=np.uint8), self.path.name)
        finally:
            cap.release()

    async def close(self) -> None:
        """Stop."""
        self._closed = True


#: The name the M5 tests and docs use for a recorded-video camera.
VideoFileCameraSource = VideoFileSource


class ArraySource:
    """Frames from memory at a fixed rate, timestamps ``i / fps`` (tests, synthetic video).

    With a ``clock`` the frames are paced in real time and stamped with the clock, like a
    camera; ``delay_s`` waits before the first one.
    """

    def __init__(
        self,
        images: Iterable[Image],
        fps: float = 10.0,
        t0: float = 0.0,
        clock: Clock | None = None,
        delay_s: float = 0.0,
    ) -> None:
        self.images = images
        self.fps = fps
        self.t0 = t0
        self.clock = clock
        self.delay_s = delay_s

    def set_fps(self, fps: float) -> None:
        """Ignored: synthetic frames are fixed-rate."""

    async def frames(self) -> AsyncIterator[ImageFrame | None]:
        """All frames (as fast as possible without a clock)."""
        if self.clock is not None and self.delay_s:
            await self.clock.sleep(self.delay_s)
        for i, img in enumerate(self.images):
            if self.clock is not None:
                yield ImageFrame(self.clock.monotonic(), i + 1, img, "array")
                await self.clock.sleep(1.0 / self.fps)
            else:
                yield ImageFrame(self.t0 + i / self.fps, i + 1, img, "array")

    async def close(self) -> None:
        """Nothing to release."""


def decode_jpeg(data: bytes) -> Image | None:
    """Decode a JPEG (or PNG) to BGR; None if it is not a valid image."""
    arr = np.frombuffer(data, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    return None if img is None else np.asarray(img, dtype=np.uint8)


def encode_jpeg(img: Image, quality: int = 80) -> bytes:
    """Encode BGR to JPEG."""
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise ValueError("JPEG encoding failed")
    return bytes(buf.tobytes())


class BrowserStreamSource:
    """Frames pushed by a browser (``/ws/camera``). Keeps only the newest undecoded frame, so a
    slow consumer drops frames instead of falling behind. Yields ``None`` after ``lost_after_s``
    without a frame."""

    def __init__(
        self,
        clock: Clock,
        *,
        lost_after_s: float = 1.5,
        executor: Executor | None = None,
        name: str = "browser",
    ) -> None:
        self.clock = clock
        self.lost_after_s = lost_after_s
        self.executor = executor or camera_pool()
        self.name = name
        self.fps = 10.0
        self.on_fps: Callable[[float], None] | None = None
        self.received = 0
        self.dropped = 0
        self.bad = 0
        self._latest: tuple[float, int, bytes] | None = None
        self._event = asyncio.Event()
        self._closed = False
        self._arrivals: deque[float] = deque(maxlen=64)

    def fps_in(self, now: float | None = None, window_s: float = 2.0) -> float:
        """Frames per second actually arriving from the browser (0 when none lately)."""
        now = self.clock.monotonic() if now is None else now
        recent = [t for t in self._arrivals if now - t <= window_s]
        return round(len(recent) / window_s, 1)

    @property
    def last_frame_t(self) -> float | None:
        """Host time of the newest frame (None if none yet)."""
        return self._arrivals[-1] if self._arrivals else None

    def set_fps(self, fps: float) -> None:
        """Ask the browser for a different rate (sent as a ``rate`` message)."""
        if fps != self.fps:
            self.fps = fps
            if self.on_fps:
                self.on_fps(fps)

    def push(self, jpeg: bytes, seq: int, t: float | None = None) -> None:
        """A frame arrived from the browser."""
        self.received += 1
        if self._latest is not None:
            self.dropped += 1
        now = self.clock.monotonic() if t is None else t
        self._arrivals.append(now)
        self._latest = (now, seq, jpeg)
        self._event.set()

    async def frames(self) -> AsyncIterator[ImageFrame | None]:
        """Decoded frames as they arrive."""
        loop = asyncio.get_running_loop()
        while not self._closed:
            try:
                await asyncio.wait_for(self._event.wait(), self.lost_after_s)
            except TimeoutError:
                yield None
                continue
            self._event.clear()
            item, self._latest = self._latest, None
            if item is None:
                continue
            t, seq, data = item
            img = await loop.run_in_executor(self.executor, decode_jpeg, data)
            if img is None:
                self.bad += 1
                continue
            yield ImageFrame(t, seq, img, self.name)

    async def close(self) -> None:
        """Stop."""
        self._closed = True
        self._event.set()
