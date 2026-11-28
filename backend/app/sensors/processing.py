"""Signal processing stages for load-cell readings. Edge logic (design decision 4 keeps it out of
the engine); weight itself is reliable, but each stage below is a filtering *choice*:

- ``MedianEma``: a median filter (rejects single-sample spikes) followed by an adaptive EMA that
  smooths noise while the weight is steady and passes real changes through quickly.
- ``Stability``: the filtered value is stable when its rolling standard deviation AND its range
  over the last ``window_s`` are both under thresholds. Range catches slow trickles that a
  standard deviation alone would call stable.
- ``DriftCompensator``: while stable, the mean of each ``window_s`` window is compared with the
  previous one; a change within ``max_rate_g_s`` (plus the windows' noise) is drift or creep (no
  one pours at a gram per minute) and is absorbed into an offset. HEURISTIC: a genuinely slow
  drip below a few grams per minute would be absorbed too.
- ``BumpDetector``: a sudden jump away from a stable value is held as *suspect* for up to
  ``max_s``. If it returns, it was a bump (a hand on the bowl) and never counts as a pour.
  HEURISTIC: a real dump that is followed by a removal within ``max_s`` looks the same.
"""

from __future__ import annotations

import math
import statistics
from collections import deque
from dataclasses import dataclass


@dataclass(frozen=True)
class FilterParams:
    """Tunables for the median + EMA filter."""

    median_n: int = 5
    #: EMA weight while the value is steady (lower: smoother, more lag).
    alpha_steady: float = 0.5
    #: EMA weight once the median moves more than ``step_g`` from the EMA (1.0: no lag).
    alpha_moving: float = 1.0
    step_g: float = 0.75


class MedianEma:
    """Median filter then adaptive EMA."""

    def __init__(self, p: FilterParams | None = None) -> None:
        self.p = p or FilterParams()
        self._buf: deque[float] = deque(maxlen=self.p.median_n)
        self.value: float | None = None

    @property
    def full(self) -> bool:
        """Whether the median window is full."""
        return len(self._buf) == self.p.median_n

    def reset(self) -> None:
        """Forget history (after a disconnect or a re-baseline)."""
        self._buf.clear()
        self.value = None

    def update(self, x: float) -> float:
        """Add one sample; return the filtered value."""
        self._buf.append(x)
        m = statistics.median(self._buf)
        if self.value is None:
            self.value = m
        else:
            a = self.p.alpha_moving if abs(m - self.value) > self.p.step_g else self.p.alpha_steady
            self.value += a * (m - self.value)
        return self.value


@dataclass(frozen=True)
class StabilityParams:
    """Tunables for the stability detector."""

    window_s: float = 0.6
    #: Range limit over the window (the tracker shrinks it for small pour tolerances).
    band_g: float = 1.5
    #: Rolling standard deviation limit over the window.
    std_g: float = 0.6


class Stability:
    """Rolling-window stability: std and range both under limits for ``window_s``."""

    def __init__(self, p: StabilityParams | None = None) -> None:
        self.p = p or StabilityParams()
        self.band_g = self.p.band_g
        self._hist: deque[tuple[float, float]] = deque()
        self.std: float = math.inf

    def reset(self) -> None:
        """Forget history."""
        self._hist.clear()
        self.std = math.inf

    def update(self, t: float, v: float) -> bool:
        """Add a filtered value at time ``t``; return whether it is stable."""
        self._hist.append((t, v))
        while self._hist and self._hist[0][0] < t - self.p.window_s:
            self._hist.popleft()
        if not self._hist or self._hist[0][0] > t - self.p.window_s * 0.8:
            self.std = math.inf
            return False  # not enough history yet
        vals = [x for _, x in self._hist]
        self.std = statistics.pstdev(vals) if len(vals) > 1 else 0.0
        return max(vals) - min(vals) <= self.band_g and self.std <= self.p.std_g


@dataclass(frozen=True)
class DriftParams:
    """Tunables for drift compensation."""

    enabled: bool = True
    #: How long the value must stay stable before a change is judged.
    window_s: float = 5.0
    #: Changes slower than this are drift or creep (about 1.2 g per minute).
    max_rate_g_s: float = 0.02


class DriftCompensator:
    """Absorbs slow changes while stable into ``offset`` (subtract it from the value).

    Compares the *mean* of consecutive ``window_s`` windows of stable readings, so sample noise
    averages out; a single value would mostly measure noise.
    """

    def __init__(self, p: DriftParams | None = None) -> None:
        self.p = p or DriftParams()
        self.offset = 0.0
        self._t0: float | None = None
        self._sum = 0.0
        self._sq = 0.0
        self._n = 0
        self._prev: tuple[float, float] | None = None  # (mean, standard error)

    def reset(self) -> None:
        """Forget the windows (keep the accumulated offset)."""
        self._t0 = None
        self._sum = self._sq = 0.0
        self._n = 0
        self._prev = None

    def update(self, t: float, v: float, stable: bool) -> None:
        """Feed the filtered value (before compensation)."""
        if not self.p.enabled:
            return
        if not stable:
            self.reset()
            return
        if self._t0 is None:
            self._t0 = t
        self._sum += v
        self._sq += v * v
        self._n += 1
        if t - self._t0 < self.p.window_s:
            return
        mean = self._sum / self._n
        var = max(0.0, self._sq / self._n - mean * mean)
        sem = math.sqrt(var / self._n)
        if self._prev is not None:
            pm, ps = self._prev
            # Allow the drift rate plus 3 standard errors of the difference of the two means.
            allow = self.p.max_rate_g_s * (t - self._t0) + 3 * math.hypot(sem, ps)
            if abs(mean - pm) <= allow:
                self.offset += mean - pm
        self._prev = (mean, sem)
        self._t0 = t
        self._sum = self._sq = 0.0
        self._n = 0


@dataclass(frozen=True)
class BumpParams:
    """Tunables for bump detection."""

    #: A jump of at least this much away from the last stable value is suspect.
    jump_g: float = 15.0
    #: Within this long, returning to within ``return_g`` of the old value makes it a bump.
    max_s: float = 1.0
    return_g: float = 3.0


class BumpDetector:
    """Flags sudden excursions that may be a hand on the bowl rather than a pour."""

    def __init__(self, p: BumpParams | None = None) -> None:
        self.p = p or BumpParams()
        self._stable_v: float | None = None
        self._since: float | None = None
        self.suspect = False
        self.bumps = 0

    def reset(self) -> None:
        """Forget history."""
        self._stable_v = None
        self._since = None
        self.suspect = False

    def update(self, t: float, v: float, stable: bool) -> bool:
        """Feed a filtered value; return True while an excursion is suspect."""
        if self.suspect and self._stable_v is not None and self._since is not None:
            if abs(v - self._stable_v) <= self.p.return_g:
                self.suspect = False  # came back: a bump
                self.bumps += 1
            elif t - self._since >= self.p.max_s:
                self.suspect = False  # stayed: a real change
                self._stable_v = None
            return self.suspect
        if stable:
            self._stable_v = v
        elif self._stable_v is not None and abs(v - self._stable_v) >= self.p.jump_g:
            self.suspect = True
            self._since = t
        return self.suspect
