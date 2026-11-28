"""Scale interfaces.

``Scale`` is the synchronous, clock-sampled interface the simulation harness uses. Real-time
sources (serial hardware, recorded logs, a paced simulator) implement ``ScaleSource`` in
``app/sensors/source.py``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class ScaleReading:
    """One sample. ``grams`` is gross weight on the platform; None if no data arrived.

    ``t`` is the host clock time the reading arrived. ``raw`` (ADC counts) and ``device_t``
    (firmware milliseconds) are kept for the session log when a real scale sends them.
    ``fault`` names a reading the scale flagged as unusable (``"implausible"``,
    ``"uncalibrated"``); the tracker discards those without treating them as a disconnect.
    """

    t: float
    grams: float | None
    saturated: bool = False
    raw: int | None = None
    device_t: int | None = None
    fault: str | None = None

    @property
    def connected(self) -> bool:
        """Whether a sample arrived."""
        return self.grams is not None


class Scale(Protocol):
    """A load cell that can be sampled at a given (clock) time."""

    def sample(self, t: float) -> ScaleReading:
        """Return the reading at time ``t``."""
