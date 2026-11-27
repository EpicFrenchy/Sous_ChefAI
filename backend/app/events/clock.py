"""Injectable clocks. Nothing else in the codebase reads system time directly.

``RealClock`` uses the OS clocks and the asyncio loop for scheduling. ``FakeClock`` keeps time in
a float that tests advance explicitly; scheduled callbacks fire in (deadline, insertion) order,
which makes timer behavior fully deterministic.
"""

from __future__ import annotations

import asyncio
import heapq
import itertools
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol


class TimerHandle(Protocol):
    """Something that can be cancelled."""

    def cancel(self) -> None:
        """Cancel the scheduled callback (no-op if it already ran)."""


class Clock(Protocol):
    """Time source and scheduler."""

    def monotonic(self) -> float:
        """Seconds on a monotonic clock (for durations and engine logic)."""

    def wall(self) -> float:
        """Epoch seconds (for humans and logs only)."""

    def call_later(self, delay: float, callback: Callable[[], None]) -> TimerHandle:
        """Run ``callback`` after ``delay`` seconds."""

    async def sleep(self, seconds: float) -> None:
        """Sleep for ``seconds`` of this clock's time."""


class RealClock:
    """Clock backed by the OS and the running asyncio loop."""

    def monotonic(self) -> float:
        """Return ``time.monotonic()``."""
        return time.monotonic()

    def wall(self) -> float:
        """Return ``time.time()``."""
        return time.time()

    def call_later(self, delay: float, callback: Callable[[], None]) -> TimerHandle:
        """Schedule on the running loop."""
        return asyncio.get_running_loop().call_later(max(0.0, delay), callback)

    async def sleep(self, seconds: float) -> None:
        """``asyncio.sleep``."""
        await asyncio.sleep(seconds)


@dataclass(order=True)
class _Scheduled:
    deadline: float
    seq: int
    callback: Callable[[], None] = field(compare=False)
    cancelled: bool = field(default=False, compare=False)

    def cancel(self) -> None:
        self.cancelled = True


class FakeClock:
    """Manually advanced clock for tests, scenarios and replay.

    ``wall`` is ``wall_offset + monotonic`` so logs still show plausible timestamps.
    """

    def __init__(self, start: float = 0.0, wall_offset: float = 1_700_000_000.0) -> None:
        self._now = start
        self._wall_offset = wall_offset
        self._heap: list[_Scheduled] = []
        self._seq = itertools.count()

    def monotonic(self) -> float:
        """Current fake time."""
        return self._now

    def wall(self) -> float:
        """Fake epoch time."""
        return self._wall_offset + self._now

    def call_later(self, delay: float, callback: Callable[[], None]) -> _Scheduled:
        """Schedule ``callback`` at ``now + delay``; fires during ``advance``."""
        item = _Scheduled(self._now + max(0.0, delay), next(self._seq), callback)
        heapq.heappush(self._heap, item)
        return item

    async def sleep(self, seconds: float) -> None:
        """Wait until the clock is advanced past ``now + seconds``."""
        fut: asyncio.Future[None] = asyncio.get_running_loop().create_future()

        def _wake() -> None:
            if not fut.done():
                fut.set_result(None)

        self.call_later(seconds, _wake)
        await fut

    def next_deadline(self) -> float | None:
        """Deadline of the earliest pending callback, if any."""
        while self._heap and self._heap[0].cancelled:
            heapq.heappop(self._heap)
        return self._heap[0].deadline if self._heap else None

    def advance_to(self, t: float) -> int:
        """Move time to ``t``, firing due callbacks in order. Returns how many fired.

        Callbacks scheduled by callbacks are honoured if they fall due before ``t``.
        """
        if t < self._now:
            raise ValueError(f"cannot move fake clock backwards ({t} < {self._now})")
        fired = 0
        while True:
            nd = self.next_deadline()
            if nd is None or nd > t:
                break
            item = heapq.heappop(self._heap)
            self._now = item.deadline
            item.callback()
            fired += 1
        self._now = t
        return fired

    def advance(self, dt: float) -> int:
        """Advance by ``dt`` seconds."""
        return self.advance_to(self._now + dt)
