"""Turn raw scale readings into weight events. This is edge logic, not engine logic.

Weight itself is reliable (design decision 2), but turning a noisy stream into discrete events
needs filtering choices, documented here:

- Saturated samples are discarded; a 5-sample median filter rejects remaining spikes.
- *Stable* means the filtered value moved less than a band over ``stable_window_s``. The band is
  ``stable_band_g`` but shrinks to the pour's tolerance (floor ``min_band_g``) for small targets,
  so a slow trickle into a 6 g target is not mistaken for "stable".
- ``TargetReached`` needs the net weight within tolerance AND stable (so a fast pour passing
  through the window does not count).
- ``Overshoot`` needs net > target + tolerance for ``overshoot_hold_s`` (rejects bumps).
- Bowl lifted: filtered gross falls below ``empty_g``. Replaced: gross back above it and stable.
- Disconnected: no samples for ``disconnect_after_s``.

Known limit: for very small targets (a few grams) the median filter's lag (~2 samples) plus tare
noise means TargetReached can fire up to about 1 g early. It stays inside the step's tolerance,
which is why tiny targets use a loose absolute tolerance, and below ``scale_min_reliable_g`` the
engine does not weigh at all.

Note on drift: slow drift accumulates between tares. The engine tares before every pour, so
drift only matters within a single pour.
"""

from __future__ import annotations

import statistics
from collections import deque
from dataclasses import dataclass

from app.domain.events import (
    BowlLifted,
    BowlReplaced,
    EventBase,
    Overshoot,
    PourProgress,
    ScaleDisconnected,
    ScaleReconnected,
    TargetReached,
    WeightStable,
)
from app.sensors.base import ScaleReading


@dataclass(frozen=True)
class TrackerParams:
    """Tunables for the weight tracker."""

    median_n: int = 5
    stable_window_s: float = 0.6
    stable_band_g: float = 1.5
    min_band_g: float = 0.6
    progress_interval_s: float = 0.25
    progress_min_delta_g: float = 0.5
    overshoot_hold_s: float = 0.3
    empty_g: float = 30.0
    disconnect_after_s: float = 0.5


class WeightTracker:
    """Stateful filter: feed readings in time order, get events back."""

    def __init__(self, params: TrackerParams | None = None) -> None:
        self.p = params or TrackerParams()
        self._raw: deque[float] = deque(maxlen=self.p.median_n)
        self._hist: deque[tuple[float, float]] = deque()
        self.filtered: float | None = None
        self.tare_g = 0.0
        self._tare_pending = False
        self.target: float | None = None
        self.tolerance = 0.0
        self._band = self.p.stable_band_g
        self._reached = False
        self._over_since: float | None = None
        self._over_sent = False
        self._last_progress: tuple[float, float] | None = None
        self._was_stable = False
        self.lifted = False
        self._seen_bowl = False
        self.connected = True
        self._last_sample_t: float | None = None

    # --- commands from engine actions ------------------------------------------------
    def tare(self) -> None:
        """Zero on the current filtered gross weight.

        If the filter has no full window yet (e.g. a tare right at session start), the tare is
        deferred to the first full window, and tracking events are held back until then.
        """
        if self.filtered is not None and len(self._raw) == self.p.median_n:
            self.tare_g = self.filtered
            self._tare_pending = False
        else:
            self._tare_pending = True

    def start(self, target: float, tolerance: float) -> None:
        """Track a pour toward ``target`` net grams."""
        self.target, self.tolerance = target, tolerance
        self._band = min(self.p.stable_band_g, max(self.p.min_band_g, tolerance))
        self._reached = self._over_sent = False
        self._over_since = None
        self._last_progress = None

    def stop(self) -> None:
        """Stop tracking."""
        self.target = None
        self._band = self.p.stable_band_g

    @property
    def net(self) -> float | None:
        """Net weight since the last tare."""
        return None if self.filtered is None else self.filtered - self.tare_g

    # --- internals -------------------------------------------------------------------
    def _stable(self, t: float) -> bool:
        while self._hist and self._hist[0][0] < t - self.p.stable_window_s:
            self._hist.popleft()
        if not self._hist or self._hist[0][0] > t - self.p.stable_window_s * 0.8:
            return False  # not enough history yet
        vals = [v for _, v in self._hist]
        return max(vals) - min(vals) <= self._band

    def update(self, r: ScaleReading) -> list[EventBase]:
        """Consume one reading; return events (unstamped; the runtime stamps them)."""
        out: list[EventBase] = []
        t = r.t
        if r.grams is None:
            if (
                self.connected
                and self._last_sample_t is not None
                and t - self._last_sample_t >= self.p.disconnect_after_s
            ):
                self.connected = False
                out.append(ScaleDisconnected(source="scale"))
            return out
        if not self.connected:
            self.connected = True
            out.append(ScaleReconnected(source="scale"))
            self._raw.clear()
            self._hist.clear()
        self._last_sample_t = t
        if r.saturated:
            return out
        self._raw.append(r.grams)
        self.filtered = statistics.median(self._raw)
        self._hist.append((t, self.filtered))
        if self._tare_pending:
            if len(self._raw) < self.p.median_n:
                return out
            self.tare()
        stable = self._stable(t)

        # Bowl lifted / replaced.
        if self.filtered >= self.p.empty_g:
            self._seen_bowl = True
        if not self.lifted and self._seen_bowl and self.filtered < self.p.empty_g:
            self.lifted = True
            self._was_stable = False
            out.append(BowlLifted(source="scale"))
            return out
        if self.lifted:
            if self.filtered >= self.p.empty_g and stable:
                self.lifted = False
                out.append(
                    BowlReplaced(source="scale", grams=round(self.filtered - self.tare_g, 1))
                )
            return out

        net = self.filtered - self.tare_g
        if stable and not self._was_stable:
            out.append(WeightStable(source="scale", grams=round(net, 1)))
        self._was_stable = stable

        if self.target is None:
            return out
        target, tol = self.target, self.tolerance

        if net > target + tol:
            self._over_since = t if self._over_since is None else self._over_since
            if not self._over_sent and t - self._over_since >= self.p.overshoot_hold_s:
                self._over_sent = True
                self._reached = False
                out.append(Overshoot(source="scale", grams=round(net, 1), target_grams=target))
        else:
            self._over_since = None

        if abs(net - target) <= tol and stable and not self._reached:
            self._reached = True
            out.append(TargetReached(source="scale", grams=round(net, 1), target_grams=target))
        elif not self._reached and not self._over_sent:
            lp = self._last_progress
            if lp is None or (
                t - lp[0] >= self.p.progress_interval_s
                and abs(net - lp[1]) >= self.p.progress_min_delta_g
            ):
                self._last_progress = (t, net)
                out.append(PourProgress(source="scale", grams=round(net, 1), target_grams=target))
        return out
