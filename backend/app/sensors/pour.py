"""Pour tracking relative to the step's tare: delta, rate, ETA, and the pour events.

``PourTracker`` is fed the net weight (already filtered, drift-compensated and tared) and
decides when to emit ``PourProgress``, ``TargetReached`` and ``Overshoot``:

- ``TargetReached`` needs the net within tolerance AND stable, so a fast pour passing through the
  window does not count.
- ``Overshoot`` needs net > target + tolerance for ``overshoot_hold_s`` (rejects brief bumps).
- Neither fires while the bump detector holds an excursion as suspect.
- ``PourProgress`` is rate-limited and carries the pour rate and an ETA to the target. The rate
  is a least-squares slope over the last ``rate_window_s``; HEURISTIC smoothing, telemetry only.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

from app.domain.events import EventBase, Overshoot, PourProgress, TargetReached


@dataclass(frozen=True)
class PourParams:
    """Tunables for pour events."""

    progress_interval_s: float = 0.25
    progress_min_delta_g: float = 0.5
    overshoot_hold_s: float = 0.3
    rate_window_s: float = 1.0
    #: Below this rate (g/s) no ETA is reported.
    min_rate_for_eta: float = 0.3


def slope(points: deque[tuple[float, float]] | list[tuple[float, float]]) -> float:
    """Least-squares slope dv/dt of (t, v) points; 0 for fewer than two distinct times."""
    n = len(points)
    if n < 2:
        return 0.0
    mt = sum(t for t, _ in points) / n
    mv = sum(v for _, v in points) / n
    den = sum((t - mt) ** 2 for t, _ in points)
    if den <= 0:
        return 0.0
    return sum((t - mt) * (v - mv) for t, v in points) / den


class PourTracker:
    """Pour state for one tracked target."""

    def __init__(self, p: PourParams | None = None) -> None:
        self.p = p or PourParams()
        self.target: float | None = None
        self.tolerance = 0.0
        self.rate = 0.0
        self.eta: float | None = None
        self._hist: deque[tuple[float, float]] = deque()
        self._reached = False
        self._over_since: float | None = None
        self._over_sent = False
        self._last_progress: tuple[float, float] | None = None

    @property
    def active(self) -> bool:
        """Whether a target is being tracked."""
        return self.target is not None

    def start(self, target: float, tolerance: float) -> None:
        """Track a pour toward ``target`` net grams."""
        self.target, self.tolerance = target, tolerance
        self._reached = self._over_sent = False
        self._over_since = None
        self._last_progress = None
        self._hist.clear()
        self.rate, self.eta = 0.0, None

    def stop(self) -> None:
        """Stop tracking."""
        self.target = None

    def reset_history(self) -> None:
        """Forget the rate history (after a re-baseline)."""
        self._hist.clear()
        self._last_progress = None

    def update(self, t: float, net: float, stable: bool, suspect: bool) -> list[EventBase]:
        """Feed the net weight; return pour events."""
        self._hist.append((t, net))
        while self._hist and self._hist[0][0] < t - self.p.rate_window_s:
            self._hist.popleft()
        self.rate = slope(self._hist)
        if self.target is None:
            self.eta = None
            return []
        target, tol = self.target, self.tolerance
        remaining = target - net
        self.eta = (
            round(remaining / self.rate, 1)
            if self.rate >= self.p.min_rate_for_eta and remaining > 0
            else None
        )
        out: list[EventBase] = []
        if net > target + tol and not suspect:
            self._over_since = t if self._over_since is None else self._over_since
            if not self._over_sent and t - self._over_since >= self.p.overshoot_hold_s:
                self._over_sent = True
                self._reached = False
                out.append(Overshoot(source="scale", grams=round(net, 1), target_grams=target))
        else:
            self._over_since = None

        if abs(net - target) <= tol and stable and not suspect and not self._reached:
            self._reached = True
            out.append(TargetReached(source="scale", grams=round(net, 1), target_grams=target))
        elif not self._reached and not self._over_sent:
            lp = self._last_progress
            if lp is None or (
                t - lp[0] >= self.p.progress_interval_s
                and abs(net - lp[1]) >= self.p.progress_min_delta_g
            ):
                self._last_progress = (t, net)
                out.append(
                    PourProgress(
                        source="scale",
                        grams=round(net, 1),
                        target_grams=target,
                        rate_g_s=round(self.rate, 1),
                        eta_s=self.eta,
                    )
                )
        return out
