"""Scale interface. Real hardware (HX711-class load cell over serial) will implement ``Scale``."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class ScaleReading:
    """One raw sample. ``grams`` is gross weight on the platform; None if no data arrived."""

    t: float
    grams: float | None
    saturated: bool = False

    @property
    def connected(self) -> bool:
        """Whether a sample arrived."""
        return self.grams is not None


class Scale(Protocol):
    """A load cell that can be sampled at a given (clock) time."""

    def sample(self, t: float) -> ScaleReading:
        """Return the reading at time ``t``."""
