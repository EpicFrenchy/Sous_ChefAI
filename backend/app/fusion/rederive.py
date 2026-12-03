"""Re-derive sensor events from a v3 session log's signal lines (``replay --signals``).

Weight events are re-derived from ``scale_raw`` (every reading is logged) through a fresh
``WeightTracker``, applying the engine's logged ``Tare`` / ``Start``/``StopWeightTracking``
actions at the points they happened. Container events are re-derived from ``marker_frame``
(the primary marker of every processed frame while a container is expected) through a fresh
``ContainerRecognizer``. The results are compared with the scale and vision events the engine
actually consumed. Mixing is logged at 2 Hz for inspection only and is not re-derived.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, field
from typing import Any

from app.domain.actions import (
    Action,
    ExpectContainer,
    ShowStep,
    StartWeightTracking,
    StopWeightTracking,
    Tare,
)
from app.domain.events import (
    BowlLifted,
    BowlReplaced,
    EventBase,
    IngredientConfirmed,
    Overshoot,
    ScaleDisconnected,
    ScaleReconnected,
    TargetReached,
    WrongIngredientShown,
)
from app.sensors.base import ScaleReading
from app.sensors.weight_tracker import TrackerParams, WeightTracker
from app.storage.session_log import SessionLog
from app.vision.markers import (
    ContainerRecognizer,
    ContainerRegistry,
    RecognizerParams,
    synthetic_detections,
)

#: Event types compared (telemetry such as PourProgress and WeightStable is not).
WEIGHT_TYPES = (
    TargetReached,
    Overshoot,
    BowlLifted,
    BowlReplaced,
    ScaleDisconnected,
    ScaleReconnected,
)


@dataclass
class RederiveResult:
    """Comparison of logged vs re-derived sensor events."""

    logged: list[tuple[float, str]] = field(default_factory=list)
    derived: list[tuple[float, str]] = field(default_factory=list)
    signals: int = 0

    @property
    def missing(self) -> list[tuple[float, str]]:
        """Logged but not re-derived (within 0.15 s)."""
        return [x for x in self.logged if not _near(x, self.derived)]

    @property
    def extra(self) -> list[tuple[float, str]]:
        """Re-derived but not logged."""
        return [x for x in self.derived if not _near(x, self.logged)]

    @property
    def ok(self) -> bool:
        """Everything matched."""
        return self.signals > 0 and not self.missing and not self.extra


def _near(x: tuple[float, str], pool: list[tuple[float, str]], tol: float = 0.15) -> bool:
    return any(k == x[1] and abs(t - x[0]) <= tol for t, k in pool)


def _key(ev: EventBase) -> str:
    if isinstance(ev, IngredientConfirmed | WrongIngredientShown):
        return f"{type(ev).__name__}:{ev.marker_id}"
    return type(ev).__name__


def rederive(log: SessionLog, tracker_params: TrackerParams | None = None) -> RederiveResult:
    """Re-run the tracker and recognizer over the logged signals."""
    tracker = WeightTracker(tracker_params)
    # The confirmation count is about 0.8 s of frames at the recorded frame rate (8 at the
    # real pipeline's 10 fps, fewer for a slower simulated camera), as when it was recorded.
    times = sorted(t for _, t, name, _ in log.signals if name == "marker_frame")
    gaps = sorted(b - a for a, b in itertools.pairwise(times) if b > a)
    dt = gaps[len(gaps) // 2] if gaps else 0.1
    params = RecognizerParams(confirm_frames=max(3, round(0.8 / max(dt, 1e-3))))
    rec = ContainerRecognizer(ContainerRegistry.from_recipe(log.recipe), params)
    res = RederiveResult()
    pouring = False
    by_seq: dict[int, list[tuple[float, str, dict[str, Any]]]] = {}
    for seq, t, name, data in log.signals:
        by_seq.setdefault(seq, []).append((t, name, data))
    res.signals = len(log.signals)

    def apply(actions: list[Action], t: float) -> None:
        nonlocal pouring
        for a in actions:
            if isinstance(a, ShowStep):
                rec.expect(None, None)
            elif isinstance(a, ExpectContainer):
                for ev in rec.expect(a.tag_id, a.ingredient_name, t):
                    res.derived.append((t, _key(ev)))
            elif isinstance(a, Tare):
                tracker.tare()
            elif isinstance(a, StartWeightTracking):
                tracker.start(a.target_grams, a.tolerance_g)
                pouring = True
            elif isinstance(a, StopWeightTracking):
                tracker.stop()
                pouring = False

    def signals_after(seq: int) -> None:
        for t, name, data in by_seq.get(seq, []):
            if name == "scale_raw":
                g = data.get("g")
                r = ScaleReading(
                    t, g, bool(data.get("sat")), data.get("raw"), None, data.get("fault")
                )
                for ev in tracker.update(r):
                    if isinstance(ev, WEIGHT_TYPES):
                        res.derived.append((t, _key(ev)))
            elif name == "marker_frame":
                p = data.get("primary")
                for ev in rec.update(t, synthetic_detections(() if p is None else (p,))):
                    if isinstance(ev, IngredientConfirmed | WrongIngredientShown) and not pouring:
                        res.derived.append((t, _key(ev)))

    signals_after(0)
    for seq, (ev, acts) in enumerate(zip(log.events, log.actions, strict=True), 1):
        if (isinstance(ev, WEIGHT_TYPES) and ev.source == "scale") or (
            isinstance(ev, IngredientConfirmed | WrongIngredientShown)
            and ev.source in ("vision", "sim")
        ):
            res.logged.append((ev.ts_mono, _key(ev)))
        apply(acts, ev.ts_mono)
        signals_after(seq)
    return res
