"""Vision interfaces.

A real camera pipeline would run OpenCV's ArUco detector and compute motion/texture features per
frame. Everything downstream only sees ``Frame``, so the simulator and real camera are
interchangeable.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from app.domain.events import EventBase


@dataclass(frozen=True)
class Frame:
    """Per-frame perception features.

    - ``tags``: ArUco marker ids visible in the frame (reliable: fiducials are designed for this).
    - ``motion``: 0..1 motion energy in the bowl region (e.g. mean optical-flow magnitude).
    - ``texture_change``: 0..1 frame-to-frame change of bowl texture; falls as batter homogenizes.
    """

    t: float
    tags: tuple[int, ...] = ()
    motion: float = 0.0
    texture_change: float = 0.0


class Camera(Protocol):
    """Produces frames at a given clock time."""

    def frame(self, t: float) -> Frame:
        """Capture the frame at time ``t``."""


class FrameProcessor(Protocol):
    """Turns frames into events."""

    def process(self, frame: Frame) -> list[EventBase]:
        """Consume one frame."""
