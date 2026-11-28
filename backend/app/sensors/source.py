"""Real-time scale sources and the loop that feeds them to the weight tracker.

``ScaleSource`` is the async counterpart of the clock-sampled ``Scale``: an async iterator of
``ScaleReading`` plus device commands. While a source has no data (unplugged, rebooting) it keeps
yielding ``ScaleReading(t, None)`` heartbeats so the tracker can declare ``ScaleDisconnected``.

Implementations:
- ``SimulatedScaleSource``: a ``SimulatedScale`` paced by a ``Clock`` (dashboard, demos).
- ``RecordedScaleSource``: replays a recorded serial log (``data/fixtures/scale/*.jsonl``).
- ``SerialScale`` (``serial_scale.py``): the ESP32 firmware over USB serial.
- ``BleScale``: a stub; Bluetooth is not implemented.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from app.domain.events import EventBase
from app.events.clock import Clock
from app.sensors.base import ScaleReading
from app.sensors.protocol import Ack, DeviceError, Reading, parse_line
from app.sensors.sim_scale import SimulatedScale
from app.sensors.weight_tracker import WeightTracker


@dataclass(frozen=True)
class CommandResult:
    """Outcome of a device command."""

    ok: bool
    err: str | None = None
    data: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SourceStatus:
    """Connection status change, for logs and the dashboard."""

    t: float
    connected: bool
    detail: str = ""


class ScaleSource(Protocol):
    """A live stream of scale readings."""

    def readings(self) -> AsyncIterator[ScaleReading]:
        """Readings in arrival order, with ``grams=None`` heartbeats while there is no data."""

    async def tare(self) -> CommandResult:
        """Zero the device (empty platform). Not the per-step tare; that is software."""

    async def calibrate(self, grams: float) -> CommandResult:
        """Calibrate with a known weight on the platform."""

    async def close(self) -> None:
        """Release the device."""


def reading_from_message(msg: Reading, t: float) -> ScaleReading:
    """Convert a parsed firmware reading to a ``ScaleReading`` at host time ``t``."""
    fault = "uncalibrated" if msg.uncalibrated else "implausible" if msg.implausible else None
    return ScaleReading(
        t=t,
        grams=msg.grams if msg.grams is not None else (0.0 if msg.saturated else None),
        saturated=msg.saturated,
        raw=msg.raw,
        device_t=msg.device_t,
        fault=fault,
    )


class SimulatedScaleSource:
    """A ``SimulatedScale`` sampled at ``rate_hz`` on a clock."""

    def __init__(self, scale: SimulatedScale, clock: Clock, rate_hz: float = 10.0) -> None:
        self.scale = scale
        self.clock = clock
        self.period = 1.0 / rate_hz
        self._closed = False
        self._zero = 0.0

    async def readings(self) -> AsyncIterator[ScaleReading]:
        """Sample forever (until closed)."""
        while not self._closed:
            r = self.scale.sample(self.clock.monotonic())
            if r.grams is not None and not r.saturated:
                r = ScaleReading(r.t, r.grams - self._zero)
            yield r
            await self.clock.sleep(self.period)

    async def tare(self) -> CommandResult:
        """Zero on the current true weight."""
        r = self.scale.sample(self.clock.monotonic())
        if r.grams is None:
            return CommandResult(False, "HX711_NOT_FOUND")
        self._zero = r.grams
        return CommandResult(True)

    async def calibrate(self, grams: float) -> CommandResult:
        """The simulator is always calibrated."""
        return CommandResult(True, data={"points": 1, "simulated": True})

    async def close(self) -> None:
        """Stop the stream."""
        self._closed = True


class RecordedScaleSource:
    """Replays a recorded serial log: JSONL lines ``{"t": host_seconds, "line": "<firmware>"}``.

    A gap longer than ``heartbeat_s`` in the log yields ``grams=None`` heartbeats, the same as
    ``SerialScale`` does for a real outage. With ``clock=None`` it replays as fast as possible.
    """

    def __init__(
        self,
        path: Path | Iterable[dict[str, Any]],
        clock: Clock | None = None,
        heartbeat_s: float = 0.25,
    ) -> None:
        if isinstance(path, Path):
            self.rows = [json.loads(x) for x in path.read_text().splitlines() if x.strip()]
        else:
            self.rows = list(path)
        self.clock = clock
        self.heartbeat_s = heartbeat_s
        self.errors: list[str] = []

    async def readings(self) -> AsyncIterator[ScaleReading]:
        """Readings from the log, in order."""
        start = self.clock.monotonic() if self.clock else 0.0
        last_t: float | None = None
        for row in self.rows:
            t = float(row["t"])
            if last_t is not None:
                hb = last_t + self.heartbeat_s
                while hb < t - 1e-9:
                    yield ScaleReading(hb, None)
                    hb += self.heartbeat_s
            if self.clock:
                await self.clock.sleep(max(0.0, start + t - self.clock.monotonic()))
            msg = parse_line(str(row["line"]))
            last_t = t
            if isinstance(msg, Reading):
                yield reading_from_message(msg, t)
            elif isinstance(msg, DeviceError):
                self.errors.append(msg.code)

    async def tare(self) -> CommandResult:
        """Recorded logs cannot be commanded."""
        return CommandResult(False, "READ_ONLY")

    async def calibrate(self, grams: float) -> CommandResult:
        """Recorded logs cannot be commanded."""
        return CommandResult(False, "READ_ONLY")

    async def close(self) -> None:
        """Nothing to release."""


class BleScale:
    """Placeholder for a Bluetooth LE scale. Not implemented: the ESP32 build uses USB serial.

    A BLE version would expose the same NDJSON lines over a Nordic UART-style characteristic, so
    only the transport would change (``SerialScale`` parses lines; see ``docs/scale_protocol.md``).
    """

    def __init__(self, address: str | None = None) -> None:
        self.address = address

    def readings(self) -> AsyncIterator[ScaleReading]:
        """Not implemented."""
        raise NotImplementedError("BLE scales are not supported yet; use SerialScale")

    async def tare(self) -> CommandResult:
        """Not implemented."""
        raise NotImplementedError("BLE scales are not supported yet")

    async def calibrate(self, grams: float) -> CommandResult:
        """Not implemented."""
        raise NotImplementedError("BLE scales are not supported yet")

    async def close(self) -> None:
        """Nothing to release."""


async def feed_tracker(
    source: ScaleSource,
    tracker: WeightTracker,
    post: Callable[[EventBase], None],
    on_reading: Callable[[ScaleReading], None] | None = None,
) -> None:
    """Pump a source into a tracker and post the resulting events (runs until the source ends)."""
    async for r in source.readings():
        if on_reading:
            on_reading(r)
        for ev in tracker.update(r):
            post(ev)


def ack_result(ack: Ack) -> CommandResult:
    """Convert a firmware ack to a ``CommandResult``."""
    return CommandResult(ack.ok, ack.err, dict(ack.data))
