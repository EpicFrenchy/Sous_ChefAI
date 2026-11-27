"""Mixing-completion detector. THIS IS A HEURISTIC (design decision 7).

Idea: while someone mixes, the bowl shows high motion. Early on the texture changes a lot frame to
frame (streaks of flour, lumps); as the batter becomes homogeneous the texture change falls and
flattens. "Done" = motion present AND texture change has plateaued at a low level for a while.

It is a proxy, not a measurement of mixedness. Lighting changes, a spoon covering the camera, or
very dark batter can all fool it. The engine therefore enforces min/max times and asks the user
when this detector does not conclude. All thresholds are tunable via ``MixingParams``.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

from app.domain.events import EventBase, MixingDoneEvent, MixingPlateau, MixingStarted
from app.vision.base import Frame


@dataclass(frozen=True)
class MixingParams:
    """Tunables for the mixing heuristic."""

    motion_start: float = 0.3
    start_frames: int = 5
    window_s: float = 2.0
    plateau_level: float = 0.08
    plateau_spread: float = 0.04
    done_after_plateau_s: float = 3.0


class HeuristicMixingDetector:
    """Frames -> MixingStarted / MixingPlateau / MixingDone events, only while armed."""

    def __init__(self, params: MixingParams | None = None) -> None:
        self.p = params or MixingParams()
        self.armed = False
        self._reset()

    def _reset(self) -> None:
        self._motion_streak = 0
        self._started = False
        self._window: deque[tuple[float, float]] = deque()
        self._plateau_since: float | None = None
        self._done = False

    def arm(self) -> None:
        """Start looking (engine StartMixingDetection)."""
        self.armed = True
        self._reset()

    def disarm(self) -> None:
        """Stop looking."""
        self.armed = False

    def process(self, frame: Frame) -> list[EventBase]:
        """Consume one frame."""
        if not self.armed or self._done:
            return []
        out: list[EventBase] = []
        mixing_now = frame.motion >= self.p.motion_start
        self._motion_streak = self._motion_streak + 1 if mixing_now else 0
        if not self._started:
            if self._motion_streak >= self.p.start_frames:
                self._started = True
                out.append(MixingStarted(source="vision"))
            return out
        if not mixing_now:
            self._plateau_since = None
            return out
        self._window.append((frame.t, frame.texture_change))
        while self._window and self._window[0][0] < frame.t - self.p.window_s:
            self._window.popleft()
        vals = [v for _, v in self._window]
        full = self._window[0][0] <= frame.t - self.p.window_s * 0.9
        flat = (
            full
            and max(vals) <= self.p.plateau_level
            and max(vals) - min(vals) <= self.p.plateau_spread
        )
        if flat:
            if self._plateau_since is None:
                self._plateau_since = frame.t
                score = 1.0 - min(1.0, max(vals) / self.p.plateau_level)
                out.append(MixingPlateau(source="vision", score=round(score, 3)))
            elif frame.t - self._plateau_since >= self.p.done_after_plateau_s:
                self._done = True
                conf = round(1.0 - min(1.0, max(vals) / self.p.plateau_level) * 0.5, 3)
                out.append(MixingDoneEvent(source="vision", confidence=conf))
        else:
            self._plateau_since = None
        return out
