"""Mixing-completion detector. THIS IS A HEURISTIC, tuned per recipe (design decision 7).

It does not measure how well a batter is mixed. It watches a *uniformity* signal (spatial colour
spread, entropy and texture inside the bowl; see ``mixing_features.py``) that falls while
ingredients blend and flattens once they stop changing, and an optical-flow signal that says
someone is mixing. The rules (all in ``MixingCore``, all tunable in ``MixingParams``):

- **Started**: flow at or above ``flow_start`` for ``start_s``. The uniformity *reference* is the
  peak of the smoothed signal since then (first judged after ``baseline_s``); adding an
  ingredient mid-mix raises it again.
- **Plateau**: over the last ``window_s`` of mixing frames, the least-squares slope of the
  smoothed uniformity, as a fraction of the reference, is within ±``slope_eps`` per second (it
  has stopped changing), AND the window's mean is at least ``min_drop`` below the reference
  (it did change). A plateau is relative to the
  batter's own start, never an absolute threshold: a dark chocolate batter and a pale pancake
  batter start at very different levels.
- **Done**: the plateau holds for ``plateau_hold_s`` AND ``min_mix_seconds`` of mixing have
  passed.
- **Inconclusive**: the view is unusable (mean brightness under ``dark_level`` for ``dark_s``, or
  a baseline too flat to measure, under ``min_baseline``). The engine then gives a time cue.
- After ``max_mix_seconds`` of mixing the detector stops judging; the engine's own max-time
  fallback asks the user.
- Frames without flow are skipped: the batter doesn't change while nobody mixes.

Known failure cases (``docs/mixing_detector.md``): bubbles and foam, chocolate chips or other
add-ins (texture that never goes away), lighting changes and moving shadows, a spoon or hand
filling the view, and batters that look uniform long before they are mixed.

Two adapters feed the same core: ``HeuristicMixingDetector`` (simulator ``Frame`` features, used
by the scenario harness) and ``CameraMixingDetector`` (real images through ``FeatureExtractor``).
"""

from __future__ import annotations

import statistics
from collections import deque
from dataclasses import asdict, dataclass, fields, replace
from typing import Any

from app.domain.events import (
    EventBase,
    MixingDoneEvent,
    MixingInconclusive,
    MixingPlateau,
    MixingStarted,
)
from app.sensors.pour import slope
from app.vision.base import Frame
from app.vision.camera import ImageFrame
from app.vision.mixing_features import FeatureExtractor, MixFeatures


@dataclass(frozen=True)
class MixingParams:
    """Tunables. ``tune_mixing`` searches the plateau ones and stores them per recipe step."""

    flow_start: float = 0.3
    start_s: float = 0.5
    baseline_s: float = 2.0
    smooth_n: int = 5
    window_s: float = 4.0
    slope_eps: float = 0.006
    min_drop: float = 0.35
    plateau_hold_s: float = 3.0
    min_mix_seconds: float = 0.0
    max_mix_seconds: float = 600.0
    dark_level: float = 25.0
    dark_s: float = 3.0
    min_baseline: float = 1e-3

    TUNABLE = ("flow_start", "window_s", "slope_eps", "min_drop", "plateau_hold_s")

    @classmethod
    def for_camera(cls) -> MixingParams:
        """Defaults for real images (flow in pixels per frame at 160 px wide).

        Rounded from a tuning run on SYNTHETIC videos (docs/mixing_tuning_report.md): a starting
        point until recipes are tuned on real footage, not a validated setting.
        """
        return cls(flow_start=0.4, window_s=5.0, slope_eps=0.009, min_drop=0.1, plateau_hold_s=1.5)

    def with_overrides(self, overrides: dict[str, float] | None) -> MixingParams:
        """Apply tuned values (unknown keys are ignored)."""
        if not overrides:
            return self
        names = {f.name for f in fields(self)}
        ok: dict[str, Any] = {
            k: (int(v) if k == "smooth_n" else float(v)) for k, v in overrides.items() if k in names
        }
        return replace(self, **ok)

    def tuned(self) -> dict[str, float]:
        """The tunable subset, for storing in a recipe."""
        d = asdict(self)
        return {k: float(d[k]) for k in self.TUNABLE}


class MixingCore:
    """Feature stream -> mixing events. Pure logic: no OpenCV, no clock."""

    def __init__(self, params: MixingParams | None = None) -> None:
        self.p = params or MixingParams()
        self.reset()

    def reset(self) -> None:
        """Fresh state."""
        self.started_at: float | None = None
        self._flow_since: float | None = None
        self._baseline_vals: list[float] = []
        self.baseline: float | None = None
        self._raw: deque[float] = deque(maxlen=max(1, self.p.smooth_n))
        self._win: deque[tuple[float, float]] = deque()
        self.plateau_since: float | None = None
        self._plateau_sent = False
        self._dark_since: float | None = None
        self.done = False
        self.finished = False
        self.smoothed: float | None = None
        self.rel_slope: float | None = None

    def update(
        self, t: float, flow: float, uniformity: float, brightness: float = 128.0
    ) -> list[EventBase]:
        """One frame's signals."""
        if self.finished:
            return []
        p = self.p
        if brightness < p.dark_level:
            self._dark_since = t if self._dark_since is None else self._dark_since
            if t - self._dark_since >= p.dark_s:
                self.finished = True
                return [MixingInconclusive(source="vision", reason="too_dark")]
            return []
        self._dark_since = None
        mixing = flow >= p.flow_start
        out: list[EventBase] = []
        if self.started_at is None:
            if mixing:
                self._flow_since = t if self._flow_since is None else self._flow_since
                if t - self._flow_since >= p.start_s:
                    self.started_at = t
                    out.append(MixingStarted(source="vision"))
            else:
                self._flow_since = None
            return out
        if t - self.started_at >= p.max_mix_seconds:
            self.finished = True  # the engine's max-time fallback takes it from here
            return out
        if not mixing:
            return out
        self._raw.append(uniformity)
        u = statistics.median(self._raw)
        self.smoothed = u
        if self.baseline is None:
            self._baseline_vals.append(u)
            if t - self.started_at >= p.baseline_s:
                self.baseline = max(self._baseline_vals)
                if self.baseline < p.min_baseline:
                    self.finished = True
                    return [MixingInconclusive(source="vision", reason="no_contrast")]
            return out
        # The reference is the peak: adding an ingredient mid-mix raises it again.
        self.baseline = max(self.baseline, u)
        self._win.append((t, u))
        while self._win and self._win[0][0] < t - p.window_s:
            self._win.popleft()
        if self._win[0][0] > t - p.window_s * 0.8:
            return out  # not enough history
        level = statistics.fmean(v for _, v in self._win)
        self.rel_slope = slope(self._win) / self.baseline
        dropped = level <= self.baseline * (1.0 - p.min_drop)
        flat = abs(self.rel_slope) <= p.slope_eps and dropped
        if not flat:
            self.plateau_since = None
            return out
        if self.plateau_since is None:
            self.plateau_since = t
        if not self._plateau_sent:
            self._plateau_sent = True
            score = min(1.0, max(0.0, 1.0 - u / self.baseline))
            out.append(MixingPlateau(source="vision", score=round(score, 3)))
        held = t - self.plateau_since >= p.plateau_hold_s
        if held and t - self.started_at >= p.min_mix_seconds and not self.done:
            self.done = self.finished = True
            drop = 1.0 - u / self.baseline
            conf = round(
                min(0.95, 0.5 + 0.5 * min(1.0, drop / max(p.min_drop, 1e-6) - 1.0 + 0.5)), 3
            )
            out.append(MixingDoneEvent(source="vision", confidence=max(0.5, conf)))
        return out

    def interrupt(self) -> None:
        """Forget the plateau window (the view jumped, e.g. the bowl was moved)."""
        self._win.clear()
        self._raw.clear()
        self.plateau_since = None

    def state(self) -> dict[str, Any]:
        """For the dashboard and logs."""
        return {
            "started": self.started_at is not None,
            "baseline": None if self.baseline is None else round(self.baseline, 4),
            "smoothed": None if self.smoothed is None else round(self.smoothed, 4),
            "rel_slope": None if self.rel_slope is None else round(self.rel_slope, 4),
            "plateau": self.plateau_since is not None,
            "done": self.done,
        }


class _Armable:
    core: MixingCore
    base: MixingParams

    def _init_arm(self, params: MixingParams) -> None:
        self.base = params
        self.core = MixingCore(params)
        self.armed = False
        self.suspended = False

    def arm(
        self,
        min_seconds: float = 0.0,
        max_seconds: float | None = None,
        overrides: dict[str, float] | None = None,
    ) -> None:
        """Start looking (engine ``StartMixingDetection``), with the step's tuned params."""
        p = self.base.with_overrides(overrides)
        p = replace(p, min_mix_seconds=max(p.min_mix_seconds, min_seconds))
        if max_seconds is not None:
            p = replace(p, max_mix_seconds=max_seconds)
        self.core = MixingCore(p)
        self.armed = True
        self.suspended = False

    def disarm(self) -> None:
        """Stop looking."""
        self.armed = False
        self.suspended = False

    def suspend(self) -> None:
        """Ignore frames for now (race rule: the bowl was lifted off the scale mid-mix)."""
        self.suspended = True

    def resume(self) -> None:
        """Back to watching; the plateau window restarts (the bowl moved)."""
        if self.suspended:
            self.suspended = False
            self.core.interrupt()


class HeuristicMixingDetector(_Armable):
    """Simulator adapter: ``Frame.motion`` is the flow, ``Frame.texture_change`` the uniformity.

    The simulator does not model a min-time on the detector side by default: the engine
    enforces ``min_seconds`` itself.
    """

    def __init__(self, params: MixingParams | None = None) -> None:
        self._init_arm(params or MixingParams())

    def arm(
        self,
        min_seconds: float = 0.0,
        max_seconds: float | None = None,
        overrides: dict[str, float] | None = None,
    ) -> None:
        """Arm without applying the step's min time (the engine handles it)."""
        super().arm(0.0, max_seconds, overrides)

    def process(self, frame: Frame) -> list[EventBase]:
        """Consume one simulated frame."""
        if not self.armed or self.suspended:
            return []
        return self.core.update(frame.t, frame.motion, frame.texture_change)


class CameraMixingDetector(_Armable):
    """Pipeline processor for real images. Runs only while armed."""

    name = "mixing"
    needs_motion = False  # it needs every frame while armed (flow is computed here)

    def __init__(
        self, params: MixingParams | None = None, extractor: FeatureExtractor | None = None
    ) -> None:
        self._init_arm(params or MixingParams.for_camera())
        self.extractor = extractor or FeatureExtractor()
        self.last: MixFeatures | None = None

    def arm(
        self,
        min_seconds: float = 0.0,
        max_seconds: float | None = None,
        overrides: dict[str, float] | None = None,
    ) -> None:
        """Arm and forget the previous frame (flow restarts)."""
        super().arm(min_seconds, max_seconds, overrides)
        self.extractor.reset()

    def process(self, frame: ImageFrame, moving: bool = True) -> list[EventBase]:
        """Extract features and update the core (worker thread)."""
        if not self.armed or self.suspended:
            return []
        f = self.extractor.extract(frame.t, frame.image)
        self.last = f
        return self.core.update(f.t, f.flow, f.uniformity, f.brightness)
