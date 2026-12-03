"""Container identification for feature-level frames (the simulation harness).

The real implementation is ``app/vision/markers.py`` (OpenCV detection + ``ContainerRecognizer``).
``ArucoContainerDetector`` feeds the simulator's visible tag ids through the *same* recognizer as
synthetic detections, so the simulated debounce and timing are the real ones.
"""

from __future__ import annotations

from app.domain.events import EventBase
from app.vision.base import Frame
from app.vision.markers import (
    UNKNOWN_LABEL,
    ContainerRecognizer,
    ContainerRegistry,
    RecognizerParams,
    synthetic_detections,
)

__all__ = ["UNKNOWN_LABEL", "ArucoContainerDetector", "ContainerRegistry", "RecognizerParams"]


class ArucoContainerDetector:
    """Simulated tags -> container events, via ``ContainerRecognizer``."""

    def __init__(self, registry: ContainerRegistry, params: RecognizerParams | None = None) -> None:
        self.recognizer = ContainerRecognizer(registry, params, evidence="simulated")
        self.registry = registry

    def process(self, frame: Frame) -> list[EventBase]:
        """Consume one frame."""
        return self.recognizer.update(frame.t, synthetic_detections(frame.tags))
