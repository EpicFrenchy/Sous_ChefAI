"""``DashboardFeed``: everything the sensor dashboard shows, assembled from the same signals the
session log records (``app/fusion/signals.py``) plus engine actions and a camera preview.

Messages (JSON over ``/ws/sensors``):

- ``{"type": "snapshot", "t", "weight": {...}, "markers": {...}, "mixing": {...},
  "engine": {...}, "speech": [...], "series": {"weight": [[t, gross, net]...],
  "mixing": [[t, uniformity, flow]...]}}`` about 5 times a second; ``series`` holds only the
  points since the previous snapshot.
- ``{"type": "preview", "t", "jpeg": "<base64>"}`` about twice a second: the camera frame with
  the detected markers and the bowl ROI drawn on it.
- ``{"type": "ended"}`` when the session is over.
"""

from __future__ import annotations

import base64
from collections import deque
from typing import Any

from app.domain.actions import Action, ShowStep, Speak
from app.engine.state import EngineState
from app.vision.camera import Image, encode_jpeg


class DashboardFeed:
    """Collects state between snapshots."""

    def __init__(self) -> None:
        self.weight: dict[str, Any] = {"connected": True}
        self.markers: dict[str, Any] = {"ids": [], "presented": None}
        self.mixing: dict[str, Any] = {}
        self.camera_ok = True
        self.speech: deque[dict[str, Any]] = deque(maxlen=6)
        self.step_text = ""
        self._series_w: list[list[float | None]] = []
        self._series_m: list[list[float]] = []
        self._preview: str | None = None
        self._preview_t = 0.0

    # --- inputs ---------------------------------------------------------------------------
    def on_signal(self, t: float, name: str, data: dict[str, Any]) -> None:
        """A fusion signal (tee'd from the session log sink)."""
        if name == "scale_raw":
            self.weight["raw_g"] = data.get("g")
        elif name == "scale_filtered":
            self.weight.update(data)
            self._series_w.append([round(t, 2), data.get("filtered"), data.get("net")])
        elif name == "scale_status":
            self.weight["connected"] = data["connected"]
        elif name == "markers":
            self.markers.update(data)
        elif name == "mixing":
            self.mixing = dict(data)
            u, f = data.get("uniformity"), data.get("flow")
            if u is not None and f is not None:
                self._series_m.append([round(t, 2), float(u), float(f)])
        elif name == "camera":
            self.camera_ok = bool(data["ok"])

    def on_action(self, t: float, a: Action) -> None:
        """An engine action (speech and step changes are shown)."""
        if isinstance(a, Speak):
            self.speech.append({"t": round(t, 1), "text": a.text, "priority": a.priority.name})
        elif isinstance(a, ShowStep):
            self.step_text = a.instruction_text

    def set_preview(self, t: float, img: Image) -> None:
        """A new annotated camera frame."""
        self._preview = base64.b64encode(encode_jpeg(img, 70)).decode("ascii")
        self._preview_t = t

    # --- outputs --------------------------------------------------------------------------
    def snapshot(self, t: float, state: EngineState | None) -> dict[str, Any]:
        """The periodic state message (drains the series buffers)."""
        engine: dict[str, Any] = {}
        if state is not None:
            engine = {
                "status": state.status.value,
                "step": state.step_index + 1,
                "steps": len(state.recipe.steps),
                "step_id": state.step.id,
                "step_text": self.step_text or state.step.instruction_text,
                "weight_phase": state.weight_phase.value if state.weight_phase else None,
                "mix_phase": state.mix_phase.value if state.mix_phase else None,
                "hold": state.hold,
                "scale_connected": state.scale_connected,
                "camera_ok": state.camera_ok,
                "poured_g": state.poured_g,
            }
        msg = {
            "type": "snapshot",
            "t": round(t, 2),
            "weight": dict(self.weight),
            "markers": dict(self.markers),
            "mixing": dict(self.mixing),
            "camera_ok": self.camera_ok,
            "engine": engine,
            "speech": list(self.speech),
            "series": {"weight": self._series_w, "mixing": self._series_m},
        }
        self._series_w, self._series_m = [], []
        return msg

    def preview(self) -> dict[str, Any] | None:
        """The latest preview message, once (None if nothing new)."""
        if self._preview is None:
            return None
        msg = {"type": "preview", "t": round(self._preview_t, 2), "jpeg": self._preview}
        self._preview = None
        return msg
