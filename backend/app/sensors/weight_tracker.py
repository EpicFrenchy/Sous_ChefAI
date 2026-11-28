"""Turn raw scale readings into weight events. This is edge logic, not engine logic.

Weight itself is reliable (design decision 2), but turning a noisy stream into discrete events
needs filtering choices. The pipeline, per reading:

1. No data (``grams`` None) for ``disconnect_after_s`` -> ``ScaleDisconnected``; the next good
   reading -> ``ScaleReconnected`` and every filter is reset.
2. Saturated or implausible samples are discarded.
3. ``MedianEma`` (median then adaptive EMA), ``Stability`` (rolling std and range), drift
   compensation and bump detection; see ``app/sensors/processing.py``.
4. Bowl lifted: filtered gross falls below ``empty_g`` after a bowl was seen. Pour events are
   suspended. Replaced: gross back above it and stable -> ``BowlReplaced`` with the net amount,
   then the filters re-baseline (bump, drift and rate history reset), so putting the bowl back is
   never mistaken for a pour.
5. ``PourTracker`` (``app/sensors/pour.py``): progress with rate and ETA, ``TargetReached``,
   ``Overshoot``, all relative to the step's tare.

The stability band shrinks to the pour's tolerance (floor ``min_band_g``) for small targets, so a
slow trickle into a 6 g target is not mistaken for "stable".

Known limit: for very small targets (a few grams) filter lag plus tare noise means TargetReached
can fire up to about 1 g early. It stays inside the step's tolerance, which is why tiny targets use
a loose absolute tolerance, and below ``scale_min_reliable_g`` the engine does not weigh at all.

Lift detection assumes the platform reads about 0 g with no bowl (the scale was zeroed empty, see
``docs/hardware.md``). If it was zeroed with the bowl on, lifting reads negative, which still
falls below ``empty_g``, but a replaced bowl is only recognized once the gross is above it again.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.domain.events import (
    BowlLifted,
    BowlReplaced,
    EventBase,
    ScaleDisconnected,
    ScaleReconnected,
    WeightStable,
)
from app.sensors.base import ScaleReading
from app.sensors.pour import PourParams, PourTracker
from app.sensors.processing import (
    BumpDetector,
    BumpParams,
    DriftCompensator,
    DriftParams,
    FilterParams,
    MedianEma,
    Stability,
    StabilityParams,
)


@dataclass(frozen=True)
class TrackerParams:
    """Tunables for the weight tracker."""

    filter: FilterParams = field(default_factory=FilterParams)
    stability: StabilityParams = field(default_factory=StabilityParams)
    drift: DriftParams = field(default_factory=DriftParams)
    bump: BumpParams = field(default_factory=BumpParams)
    pour: PourParams = field(default_factory=PourParams)
    min_band_g: float = 0.6
    empty_g: float = 30.0
    disconnect_after_s: float = 0.5

    @classmethod
    def for_hx711(cls) -> TrackerParams:
        """Defaults for the real ESP32 + HX711 scale at 10 lines/s (``docs/hardware.md``).

        Slower stream than the simulator, so windows are a little longer and a disconnect is
        declared after 1.5 s without a line (the protocol's timeout).
        """
        return cls(
            filter=FilterParams(median_n=3),
            stability=StabilityParams(window_s=0.8, band_g=1.5, std_g=0.6),
            disconnect_after_s=1.5,
        )


class WeightTracker:
    """Stateful filter: feed readings in time order, get events back."""

    def __init__(self, params: TrackerParams | None = None) -> None:
        self.p = params or TrackerParams()
        self.filt = MedianEma(self.p.filter)
        self.stability = Stability(self.p.stability)
        self.drift = DriftCompensator(self.p.drift)
        self.bump = BumpDetector(self.p.bump)
        self.pour = PourTracker(self.p.pour)
        self.filtered: float | None = None
        self.stable = False
        self.tare_g = 0.0
        self._tare_pending = False
        self._was_stable = False
        self.lifted = False
        self._seen_bowl = False
        self.connected = True
        self._last_sample_t: float | None = None
        self.discarded = 0

    # --- commands from engine actions ------------------------------------------------
    def tare(self) -> None:
        """Zero on the current filtered gross weight.

        If the filter has no full window yet (e.g. a tare right at session start), the tare is
        deferred to the first full window, and tracking events are held back until then.
        """
        if self.filtered is not None and self.filt.full:
            self.tare_g = self.filtered
            self.drift.offset = 0.0
            self.drift.reset()
            self._tare_pending = False
        else:
            self._tare_pending = True

    def start(self, target: float, tolerance: float) -> None:
        """Track a pour toward ``target`` net grams."""
        self.pour.start(target, tolerance)
        self.stability.band_g = min(self.p.stability.band_g, max(self.p.min_band_g, tolerance))

    def stop(self) -> None:
        """Stop tracking."""
        self.pour.stop()
        self.stability.band_g = self.p.stability.band_g

    @property
    def target(self) -> float | None:
        """The tracked target, if any."""
        return self.pour.target

    @property
    def net(self) -> float | None:
        """Net weight since the last tare, drift-compensated."""
        if self.filtered is None:
            return None
        return self.filtered - self.tare_g - self.drift.offset

    def _reset_filters(self) -> None:
        self.filt.reset()
        self.stability.reset()
        self.bump.reset()
        self.drift.reset()
        self.pour.reset_history()

    # --- per reading -----------------------------------------------------------------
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
            self._reset_filters()
        self._last_sample_t = t
        if r.saturated or r.fault is not None:
            self.discarded += 1
            return out
        self.filtered = self.filt.update(r.grams)
        if self._tare_pending:
            if not self.filt.full:
                return out
            self.tare()
        stable = self.stability.update(t, self.filtered)
        self.stable = stable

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
                net = self.net or 0.0
                out.append(BowlReplaced(source="scale", grams=round(net, 1)))
                # Re-baseline: the replacement itself is not a pour or a bump.
                self.bump.reset()
                self.drift.reset()
                self.pour.reset_history()
            return out

        self.drift.update(t, self.filtered, stable)
        suspect = self.bump.update(t, self.filtered, stable)
        net = self.filtered - self.tare_g - self.drift.offset
        if stable and not self._was_stable:
            out.append(WeightStable(source="scale", grams=round(net, 1)))
        self._was_stable = stable
        out.extend(self.pour.update(t, net, stable, suspect))
        return out
