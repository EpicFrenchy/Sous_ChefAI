"""Scripted camera: tags held up, and synthetic mixing features."""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field

from app.vision.base import Frame


@dataclass(frozen=True)
class TagShow:
    """Marker ``tag_id`` visible from ``start`` for ``duration`` seconds."""

    tag_id: int
    start: float
    duration: float = 1.0


@dataclass(frozen=True)
class MixSession:
    """Someone mixes from ``start`` for ``duration`` s.

    Texture change decays from ~0.6 toward ~0.02 with time constant ``converge_tau`` seconds.
    ``converge_tau=None`` simulates a camera that never sees a plateau (e.g. bad lighting): the
    texture signal stays noisy and high, so the heuristic never concludes.
    """

    start: float
    duration: float
    converge_tau: float | None = 5.0


@dataclass
class SimulatedCamera:
    """Deterministic camera simulator."""

    seed: int = 0
    tags: list[TagShow] = field(default_factory=list)
    mixes: list[MixSession] = field(default_factory=list)
    outages: list[tuple[float, float]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._rng = random.Random(self.seed)

    def show(self, tag_id: int, start: float, duration: float = 1.0) -> None:
        """Hold a tagged container up to the camera."""
        self.tags.append(TagShow(tag_id, start, duration))

    def lose(self, start: float, duration: float) -> None:
        """No frames between ``start`` and ``start + duration`` (unplugged, covered)."""
        self.outages.append((start, start + duration))

    def available(self, t: float) -> bool:
        """Whether a frame arrives at ``t``."""
        return not any(a <= t < b for a, b in self.outages)

    def mix(self, start: float, duration: float, converge_tau: float | None = 5.0) -> None:
        """Script a mixing session."""
        self.mixes.append(MixSession(start, duration, converge_tau))

    def frame(self, t: float) -> Frame:
        """Frame at time ``t``."""
        jitter = self._rng.random()  # always draw: keeps the RNG stream stable
        visible = tuple(
            sorted({s.tag_id for s in self.tags if s.start <= t < s.start + s.duration})
        )
        motion = 0.02
        texture = 0.01
        for m in self.mixes:
            if m.start <= t < m.start + m.duration:
                motion = 0.7 + 0.1 * jitter
                el = t - m.start
                if m.converge_tau is None:
                    texture = 0.35 + 0.3 * jitter
                else:
                    texture = 0.02 + 0.58 * math.exp(-el / m.converge_tau) + 0.01 * jitter
        return Frame(t=t, tags=visible, motion=motion, texture_change=texture)
