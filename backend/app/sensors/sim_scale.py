"""Simulated kitchen scale with scripted physical events and realistic sensor faults.

Physics: the gross weight is bowl (when on the platform) + contents, where contents change with
scripted pours/removals at a given rate. Sensor model: seeded Gaussian noise, slow linear drift,
short bumps (a hand leaning on the bowl), ADC saturation spikes, and disconnection windows.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field

from app.sensors.base import ScaleReading


@dataclass(frozen=True)
class Flow:
    """Add (``grams`` > 0) or remove (< 0) contents at ``rate`` g/s starting at ``start``."""

    start: float
    grams: float
    rate: float

    def amount_at(self, t: float) -> float:
        """Contents change contributed by this flow up to time ``t``."""
        if t <= self.start:
            return 0.0
        done = min(abs(self.grams), self.rate * (t - self.start))
        return done if self.grams >= 0 else -done


@dataclass
class SimulatedScale:
    """Deterministic (seeded) scale simulator."""

    seed: int = 0
    bowl_g: float = 350.0
    noise_g: float = 0.3
    drift_g_per_s: float = 0.0
    max_g: float = 5000.0
    flows: list[Flow] = field(default_factory=list)
    lifted: list[tuple[float, float]] = field(default_factory=list)  # (lift_at, replace_at)
    disconnected: list[tuple[float, float]] = field(default_factory=list)
    bumps: list[tuple[float, float, float]] = field(default_factory=list)  # (at, grams, dur)
    spikes: list[float] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._rng = random.Random(self.seed)

    # --- scripting ---------------------------------------------------------------------
    def pour(self, start: float, grams: float, rate: float = 25.0) -> None:
        """Pour ``grams`` at ``rate`` g/s from ``start``."""
        self.flows.append(Flow(start, abs(grams), rate))

    def remove(self, start: float, grams: float, rate: float = 10.0) -> None:
        """Spoon out ``grams``."""
        self.flows.append(Flow(start, -abs(grams), rate))

    def lift(self, at: float, replace_at: float = float("inf")) -> None:
        """Bowl off the platform between ``at`` and ``replace_at``."""
        self.lifted.append((at, replace_at))

    def replace(self, at: float) -> None:
        """Put the bowl back (closes the most recent open lift)."""
        for i in range(len(self.lifted) - 1, -1, -1):
            start, end = self.lifted[i]
            if end == float("inf") and start <= at:
                self.lifted[i] = (start, at)
                return
        raise ValueError("replace without a preceding lift")

    def disconnect(self, at: float, duration: float = float("inf")) -> None:
        """No samples between ``at`` and ``at + duration``."""
        self.disconnected.append((at, at + duration))

    def bump(self, at: float, grams: float, duration: float = 0.3) -> None:
        """Transient extra force (a hand on the bowl)."""
        self.bumps.append((at, grams, duration))

    def spike(self, at: float) -> None:
        """One saturated ADC sample at the next sample after ``at``."""
        self.spikes.append(at)

    # --- sampling ----------------------------------------------------------------------
    def contents_at(self, t: float) -> float:
        """True contents weight in the bowl."""
        return max(0.0, sum(f.amount_at(t) for f in self.flows))

    def _bowl_on(self, t: float) -> bool:
        return not any(a <= t < b for a, b in self.lifted)

    def sample(self, t: float) -> ScaleReading:
        """Sample the scale at time ``t``. Call with non-decreasing ``t``."""
        noise = self._rng.gauss(0.0, self.noise_g)  # always draw: keeps the RNG stream stable
        if any(a <= t < b for a, b in self.disconnected):
            return ScaleReading(t, None)
        for s in list(self.spikes):
            if t >= s:
                self.spikes.remove(s)
                return ScaleReading(t, self.max_g, saturated=True)
        gross = (self.bowl_g + self.contents_at(t)) if self._bowl_on(t) else 0.0
        gross += sum(g for at, g, d in self.bumps if at <= t < at + d)
        gross += self.drift_g_per_s * t + noise
        gross = min(max(gross, -self.max_g), self.max_g)
        return ScaleReading(t, gross, saturated=abs(gross) >= self.max_g)
