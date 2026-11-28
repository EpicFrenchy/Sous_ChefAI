"""Packaged-item detection (OPTIONAL, off by default: ``VISION_PACKAGED_ITEMS=1``).

Loose ingredients are identified by ArUco containers (design decision 1). Packaged goods (a
butter stick, an egg carton, a chocolate-chip bag) can additionally be recognized by a small
object detector trained on your own photos (``tools/dataset/``). This is a convenience for
"what is this?" questions; it never drives a weight step.

- ``OnnxYoloDetector`` runs a YOLOv8-format ONNX export with onnxruntime (no torch needed at
  runtime): letterbox to ``input_size``, decode ``[1, 4 + classes, anchors]``, NMS.
- ``TemporalSmoother``: a label is *stable* when it appears with confidence of at least
  ``conf_threshold`` in ``n`` of the last ``m`` frames. Persistent *low* confidence (something is
  there, but below threshold for ``low_conf_s``) is reported so the identifier can prefetch the
  on-demand vision fallback.
- ``PackagedItemDetector`` is a pipeline ``Processor`` combining both.

Licensing: see ``docs/licenses.md`` (training with Ultralytics is AGPL-3.0; the runtime here only
needs onnxruntime and an exported model).
"""

from __future__ import annotations

import os
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

import cv2
import numpy as np
import numpy.typing as npt

from app.domain.events import EventBase
from app.vision.camera import Image, ImageFrame


@dataclass(frozen=True)
class Detection:
    """One detected object (box in original image pixels)."""

    label: str
    confidence: float
    box: tuple[float, float, float, float]  # x0, y0, x1, y1


@dataclass(frozen=True)
class PackagedSettings:
    """Feature flag and model location."""

    enabled: bool = False
    model: Path | None = None
    classes: tuple[str, ...] = ()
    conf_threshold: float = 0.5
    n: int = 4
    m: int = 6

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> PackagedSettings:
        """``VISION_PACKAGED_ITEMS``, ``VISION_PACKAGED_MODEL`` (an .onnx with a sibling
        ``.classes.txt``, one class per line)."""
        e = os.environ if env is None else env
        enabled = e.get("VISION_PACKAGED_ITEMS", "0").lower() in ("1", "true", "yes", "on")
        model = Path(e["VISION_PACKAGED_MODEL"]) if e.get("VISION_PACKAGED_MODEL") else None
        classes: tuple[str, ...] = ()
        if model is not None:
            names = model.with_suffix(".classes.txt")
            if names.exists():
                classes = tuple(x.strip() for x in names.read_text().splitlines() if x.strip())
        return cls(enabled=enabled and model is not None, model=model, classes=classes)


class Session(Protocol):
    """The part of ``onnxruntime.InferenceSession`` used here (fakeable)."""

    def run(self, output_names: Any, input_feed: dict[str, Any]) -> list[Any]:
        """Run the model."""

    def get_inputs(self) -> list[Any]:
        """Model inputs."""


def letterbox(img: Image, size: int) -> tuple[npt.NDArray[np.float32], float, tuple[int, int]]:
    """Resize keeping aspect ratio and pad to ``size``; returns NCHW float input, scale, pad."""
    h, w = img.shape[:2]
    r = min(size / w, size / h)
    nw, nh = round(w * r), round(h * r)
    resized = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_LINEAR)
    px, py = (size - nw) // 2, (size - nh) // 2
    canvas = np.full((size, size, 3), 114, dtype=np.uint8)
    canvas[py : py + nh, px : px + nw] = resized
    rgb = canvas[:, :, ::-1].astype(np.float32) / 255.0
    return np.ascontiguousarray(rgb.transpose(2, 0, 1)[None]), r, (px, py)


def decode_yolov8(
    output: npt.NDArray[np.float32],
    classes: Sequence[str],
    scale: float,
    pad: tuple[int, int],
    min_conf: float = 0.25,
    iou: float = 0.45,
) -> list[Detection]:
    """Decode YOLOv8 output ``[1, 4 + nc, anchors]`` (cx, cy, w, h, class scores) with NMS."""
    pred = output[0].T  # anchors x (4 + nc)
    if pred.shape[1] != 4 + len(classes):
        raise ValueError(f"model has {pred.shape[1] - 4} classes, class list has {len(classes)}")
    scores = pred[:, 4:]
    cls = scores.argmax(axis=1)
    conf = scores[np.arange(len(cls)), cls]
    keep = conf >= min_conf
    if not keep.any():
        return []
    pred, cls, conf = pred[keep], cls[keep], conf[keep]
    px, py = pad
    x0 = (pred[:, 0] - pred[:, 2] / 2 - px) / scale
    y0 = (pred[:, 1] - pred[:, 3] / 2 - py) / scale
    w = pred[:, 2] / scale
    h = pred[:, 3] / scale
    boxes = [
        [float(a), float(b), float(c), float(d)] for a, b, c, d in zip(x0, y0, w, h, strict=True)
    ]
    idx = cv2.dnn.NMSBoxes(boxes, conf.astype(float).tolist(), min_conf, iou)
    out = []
    for i in np.asarray(idx).flatten():
        bx, by, bw, bh = boxes[int(i)]
        out.append(Detection(classes[int(cls[i])], float(conf[i]), (bx, by, bx + bw, by + bh)))
    return sorted(out, key=lambda d: -d.confidence)


class OnnxYoloDetector:
    """YOLOv8 ONNX inference."""

    def __init__(
        self,
        model: Path | None,
        classes: Sequence[str],
        *,
        input_size: int = 640,
        session: Session | None = None,
    ) -> None:
        if session is None:
            import onnxruntime as ort

            if model is None:
                raise ValueError("a model path is required")
            session = ort.InferenceSession(str(model), providers=["CPUExecutionProvider"])
        self.session = session
        self.classes = tuple(classes)
        self.input_size = input_size
        self.input_name = session.get_inputs()[0].name

    def detect(self, img: Image, min_conf: float = 0.25) -> list[Detection]:
        """Objects in a BGR image."""
        x, r, pad = letterbox(img, self.input_size)
        (out,) = self.session.run(None, {self.input_name: x})[:1]
        return decode_yolov8(np.asarray(out, dtype=np.float32), self.classes, r, pad, min_conf)


@dataclass
class TemporalSmoother:
    """N-of-M smoothing of the top label per frame."""

    conf_threshold: float = 0.5
    low_threshold: float = 0.25
    n: int = 4
    m: int = 6
    low_conf_s: float = 3.0
    _hist: deque[str | None] = field(default_factory=deque)
    _low_since: float | None = None
    stable: str | None = None
    stable_conf: float = 0.0

    def update(self, t: float, detections: Sequence[Detection]) -> tuple[str | None, bool]:
        """Feed one frame; return (stable label or None, persistent-low-confidence flag)."""
        top = detections[0] if detections else None
        label = top.label if top and top.confidence >= self.conf_threshold else None
        self._hist.append(label)
        while len(self._hist) > self.m:
            self._hist.popleft()
        counts: dict[str, int] = {}
        for x in self._hist:
            if x is not None:
                counts[x] = counts.get(x, 0) + 1
        best = max(counts.items(), key=lambda kv: kv[1], default=(None, 0))
        self.stable = best[0] if best[1] >= self.n else None
        if self.stable and top and top.label == self.stable:
            self.stable_conf = top.confidence
        low = top is not None and self.low_threshold <= top.confidence < self.conf_threshold
        if low and self.stable is None:
            self._low_since = t if self._low_since is None else self._low_since
        else:
            self._low_since = None
        persistent = self._low_since is not None and t - self._low_since >= self.low_conf_s
        return self.stable, persistent


class PackagedItemDetector:
    """Pipeline processor: detector + smoother. Produces no engine events (answers only)."""

    name = "packaged"
    needs_motion = True

    def __init__(
        self,
        detector: OnnxYoloDetector,
        smoother: TemporalSmoother | None = None,
        on_persistent_low: Callable[[ImageFrame], None] | None = None,
    ) -> None:
        self.detector = detector
        self.smoother = smoother or TemporalSmoother()
        self.on_persistent_low = on_persistent_low
        self.last: list[Detection] = []
        self._low_reported = False

    @property
    def stable(self) -> str | None:
        """The current stable label."""
        return self.smoother.stable

    def process(self, frame: ImageFrame, moving: bool = True) -> list[EventBase]:
        """Detect and smooth (runs in a worker thread)."""
        self.last = self.detector.detect(frame.image, self.smoother.low_threshold)
        _, persistent = self.smoother.update(frame.t, self.last)
        if persistent and not self._low_reported and self.on_persistent_low:
            self._low_reported = True
            self.on_persistent_low(frame)
        if not persistent:
            self._low_reported = False
        return []
