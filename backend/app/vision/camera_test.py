"""The camera test page's analysis (``/ws/camera?purpose=test``).

Each frame goes through the same ``ArucoDetector`` the cooking sessions use. The result is what
the page needs to show: every tag found (corners, id, and the ingredient it is registered to, or
none), the frame rate actually analysed, and the lighting (brightness, glare, too dark).

Nothing here confirms anything: it is a diagnostic view. Unknown objects produce no output at
all, only tags do.
"""

from __future__ import annotations

from collections import deque
from typing import Any

import cv2
import numpy as np

from app.events.clock import Clock
from app.vision.markers import ArucoDetector, ContainerRegistry

FPS_WINDOW_S = 2.0


class CameraTester:
    """Analyse JPEG frames one at a time; keeps a short history for the frame rate."""

    def __init__(self, registry: ContainerRegistry, clock: Clock) -> None:
        """``registry`` maps marker ids to ingredients (the user's tags included)."""
        self.registry = registry
        self.clock = clock
        self.detector = ArucoDetector()
        self._times: deque[float] = deque()
        self.frames = 0
        self.dropped = 0

    def fps(self, now: float) -> float:
        """Frames analysed per second over the last ``FPS_WINDOW_S`` seconds."""
        while self._times and now - self._times[0] > FPS_WINDOW_S:
            self._times.popleft()
        if len(self._times) < 2:
            return 0.0
        span = self._times[-1] - self._times[0]
        return round((len(self._times) - 1) / span, 1) if span > 0 else 0.0

    def analyse(self, jpeg: bytes, seq: int) -> dict[str, Any]:
        """One frame → the fields of the page's ``detections`` message (docs/camera_protocol.md)."""
        t0 = self.clock.monotonic()
        img = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            return {"seq": seq, "error": "could not decode the JPEG"}
        found = self.detector.detect(np.asarray(img, dtype=np.uint8))
        q = self.detector.last_quality
        now = self.clock.monotonic()
        self._times.append(now)
        self.frames += 1
        h, w = img.shape[:2]
        markers = []
        for d in found:
            c = self.registry.containers.get(d.id)
            markers.append(
                {
                    "id": d.id,
                    "corners": [[round(x, 1), round(y, 1)] for x, y in d.corners],
                    "ingredient": c.ingredient if c else None,
                    "label": c.label if c else None,
                }
            )
        return {
            "seq": seq,
            "frame_size": [w, h],
            "markers": markers,
            "quality": q.as_dict() if q else None,
            "fps": self.fps(now),
            "ms": round((now - t0) * 1000, 1),
            "dropped": self.dropped,
        }
