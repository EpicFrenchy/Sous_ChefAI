"""ArUco marker detection on real images, and the windowed container recognizer.

Design decision 1: loose ingredients are identified by the tagged container, never by how the
powder looks. Fiducial detection is reliable; the logic here is about *when* to believe it.

``ArucoDetector`` wraps OpenCV's detector for ``DICT_4X4_50``. OpenCV 4.7+ (including 5.x) has
``cv2.aruco.ArucoDetector``; older builds only have the free function ``cv2.aruco.detectMarkers``.
The API is chosen once at construction (``api`` says which).

``ContainerRecognizer`` turns per-frame detections into container events:

- **Primary marker**: with several registered markers in view, the one with the highest
  ``area * centrality`` wins (the container held up to the camera is usually the biggest and the
  most central). Unregistered ids never win; they are counted for diagnostics.
- **Presented**: the marker must have been seen for at least ``confirm_s`` and been the primary
  in at least ``min_fraction`` of the frames since it appeared (looking back at most
  ``window_s``). Gaps longer than ``max_gap_s`` restart the sighting. One sharp frame
  is not enough (glare and motion blur cause brief misreads); a brief glimpse is not enough.
- **Switching** to a different container needs the same evidence again, which debounces a
  wrong-container announcement that would otherwise flicker.
- **Removed**: after ``forget_after_s`` without the presented id, ``ContainerRemoved``.
- **Nothing visible** produces no events at all: a hidden marker is never "wrong".
- ``confidence`` on ``ContainerPresented`` is the window fraction.

The same recognizer runs in the simulation harness on synthetic detections, so simulated and
real behaviour share one implementation.
"""

from __future__ import annotations

import json
import math
from collections import deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import numpy.typing as npt

from app.domain.events import ContainerPresented, ContainerRemoved, EventBase
from app.domain.recipe import Recipe
from app.vision.camera import Image, ImageFrame

DICTIONARY = cv2.aruco.DICT_4X4_50
DICTIONARY_NAME = "DICT_4X4_50"
MAX_MARKER_ID = 49
UNKNOWN_LABEL = "an unlabeled container"
DEFAULT_REGISTRY = Path(__file__).resolve().parents[3] / "data" / "containers.json"


@dataclass(frozen=True)
class MarkerDetection:
    """One detected marker. ``corners`` are 4 (x, y) image points, clockwise from top-left."""

    id: int
    corners: tuple[tuple[float, float], ...]
    center: tuple[float, float]
    area: float
    #: 0 at the image center, 1 at a corner.
    off_center: float

    @property
    def score(self) -> float:
        """Selection score: bigger and more central wins."""
        return self.area * (1.0 - 0.7 * self.off_center)


def detection_from_corners(
    marker_id: int,
    corners: npt.NDArray[np.float32] | Sequence[Sequence[float]],
    width: int,
    height: int,
) -> MarkerDetection:
    """Build a detection from 4 corner points."""
    pts = np.asarray(corners, dtype=np.float64).reshape(4, 2)
    cx, cy = float(pts[:, 0].mean()), float(pts[:, 1].mean())
    area = float(abs(cv2.contourArea(pts.astype(np.float32))))
    half_diag = math.hypot(width / 2, height / 2)
    off = math.hypot(cx - width / 2, cy - height / 2) / half_diag
    return MarkerDetection(
        int(marker_id),
        tuple((float(x), float(y)) for x, y in pts),
        (cx, cy),
        area,
        min(1.0, off),
    )


class ArucoDetector:
    """OpenCV ArUco detection for DICT_4X4_50."""

    def __init__(self) -> None:
        aruco = cv2.aruco
        self.dictionary = aruco.getPredefinedDictionary(DICTIONARY)
        params = aruco.DetectorParameters()
        params.cornerRefinementMethod = aruco.CORNER_REFINE_SUBPIX
        # Kitchen lighting: allow somewhat smaller markers and adaptive thresholds over a
        # wider range of window sizes than the defaults.
        params.adaptiveThreshWinSizeMax = 53
        params.minMarkerPerimeterRate = 0.02
        self.params = params
        if hasattr(aruco, "ArucoDetector"):
            self._detector: Any = aruco.ArucoDetector(self.dictionary, params)
            self.api = "ArucoDetector"
        else:  # pragma: no cover - OpenCV < 4.7
            self._detector = None
            self.api = "detectMarkers"

    def detect(self, image: Image) -> list[MarkerDetection]:
        """All markers in a BGR or grey image."""
        grey = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
        if self._detector is not None:
            corners, ids, _ = self._detector.detectMarkers(grey)
        else:  # pragma: no cover - OpenCV < 4.7
            legacy: Any = cv2.aruco
            corners, ids, _ = legacy.detectMarkers(grey, self.dictionary, parameters=self.params)
        if ids is None:
            return []
        h, w = grey.shape[:2]
        return [
            detection_from_corners(int(i), c, w, h)
            for c, i in zip(corners, ids.flatten(), strict=True)
        ]


def marker_image(marker_id: int, size_px: int = 200) -> Image:
    """The marker's black-and-white image (no quiet zone)."""
    if not 0 <= marker_id <= MAX_MARKER_ID:
        raise ValueError(f"{DICTIONARY_NAME} has ids 0-{MAX_MARKER_ID}")
    d = cv2.aruco.getPredefinedDictionary(DICTIONARY)
    return np.asarray(cv2.aruco.generateImageMarker(d, marker_id, size_px), dtype=np.uint8)


# --- registry -----------------------------------------------------------------------------
@dataclass(frozen=True)
class Container:
    """A tagged container in the kitchen."""

    marker_id: int
    ingredient: str
    label: str
    capacity_g: float | None = None
    tare_g: float | None = None


class ContainerRegistry:
    """Marker id -> container. Loaded from ``data/containers.json`` plus recipe tags."""

    def __init__(self, containers: Iterable[Container] | dict[int, str] = ()) -> None:
        if isinstance(containers, dict):  # {marker id: ingredient} shorthand
            containers = [Container(k, v, v) for k, v in containers.items()]
        self.containers: dict[int, Container] = {c.marker_id: c for c in containers}

    @classmethod
    def from_file(cls, path: Path = DEFAULT_REGISTRY) -> ContainerRegistry:
        """Load a registry JSON file (see ``docs/markers.md``)."""
        data = json.loads(path.read_text())
        items = []
        for m in data["containers"]:
            mid = int(m["marker_id"])
            if not 0 <= mid <= MAX_MARKER_ID:
                raise ValueError(f"marker {mid} is outside {DICTIONARY_NAME}")
            items.append(
                Container(
                    mid,
                    str(m["ingredient"]),
                    str(m.get("label", m["ingredient"])),
                    m.get("capacity_g"),
                    m.get("tare_g"),
                )
            )
        if len({c.marker_id for c in items}) != len(items):
            raise ValueError("duplicate marker ids in the container registry")
        return cls(items)

    @classmethod
    def from_recipe(
        cls,
        recipe: Recipe,
        extra: dict[int, str] | None = None,
        base: ContainerRegistry | None = None,
    ) -> ContainerRegistry:
        """The recipe's tagged ingredients over an optional base registry, plus extras."""
        reg = cls(base.containers.values() if base else ())
        for i in recipe.ingredients:
            if i.container_tag_id is not None and i.container_tag_id not in reg.containers:
                reg.containers[i.container_tag_id] = Container(i.container_tag_id, i.name, i.name)
        for mid, name in (extra or {}).items():
            reg.containers[mid] = Container(mid, name, name)
        return reg

    def __contains__(self, marker_id: int) -> bool:
        return marker_id in self.containers

    def label(self, marker_id: int) -> str:
        """What the container holds, or a generic label for unregistered ids."""
        c = self.containers.get(marker_id)
        return c.ingredient if c else UNKNOWN_LABEL


# --- recognizer ---------------------------------------------------------------------------
@dataclass(frozen=True)
class RecognizerParams:
    """Tunables for container recognition."""

    window_s: float = 1.0
    min_fraction: float = 0.8
    #: Sighted for at least this long (0.7 s: 8 frames at 10 fps, within the 1 s window).
    confirm_s: float = 0.7
    forget_after_s: float = 1.0
    #: A longer gap in sightings restarts the ``confirm_s`` clock for that marker.
    max_gap_s: float = 0.35
    #: Accept unregistered markers as "an unlabeled container" (the engine then corrects).
    report_unregistered: bool = True


class ContainerRecognizer:
    """Per-frame marker detections -> ``ContainerPresented`` / ``ContainerRemoved``."""

    name = "containers"
    needs_motion = False

    def __init__(
        self,
        registry: ContainerRegistry,
        params: RecognizerParams | None = None,
        detector: ArucoDetector | None = None,
    ) -> None:
        self.registry = registry
        self.p = params or RecognizerParams()
        self._detector = detector
        self._hist: deque[tuple[float, int | None]] = deque()
        self._first_seen: dict[int, float] = {}
        self._last_seen: dict[int, float] = {}
        self.presented: int | None = None
        self._presented_last: float | None = None
        self.unregistered_seen: set[int] = set()
        self.last_detections: list[MarkerDetection] = []

    @property
    def detector(self) -> ArucoDetector:
        """The OpenCV detector (created on first image)."""
        if self._detector is None:
            self._detector = ArucoDetector()
        return self._detector

    def process(self, frame: ImageFrame, moving: bool = True) -> list[EventBase]:
        """Pipeline ``Processor`` entry point: detect, then update."""
        return self.update(frame.t, self.detector.detect(frame.image))

    def primary(self, detections: Sequence[MarkerDetection]) -> int | None:
        """The marker id that counts for this frame."""
        cands = []
        for d in detections:
            if d.id in self.registry:
                cands.append(d)
            else:
                self.unregistered_seen.add(d.id)
                if self.p.report_unregistered:
                    cands.append(d)
        if not cands:
            return None
        return max(cands, key=lambda d: d.score).id

    def update(self, t: float, detections: Sequence[MarkerDetection]) -> list[EventBase]:
        """Consume one frame's detections."""
        self.last_detections = list(detections)
        pid = self.primary(detections)
        self._hist.append((t, pid))
        while self._hist and self._hist[0][0] < t - self.p.window_s:
            self._hist.popleft()
        if pid is not None:
            last = self._last_seen.get(pid)
            if last is None or t - last > self.p.max_gap_s:
                self._first_seen[pid] = t  # (re)start the sighting
            self._last_seen[pid] = t
        out: list[EventBase] = []
        if self.presented is not None:
            if pid == self.presented:
                self._presented_last = t
            elif (
                self._presented_last is not None
                and t - self._presented_last >= self.p.forget_after_s
            ):
                out.append(ContainerRemoved(source="vision", tag_id=self.presented))
                self.presented = None
                self._presented_last = None
        if pid is None or pid == self.presented:
            return out
        # Fraction over the frames since this sighting began (at most the last ``window_s``):
        # frames before the container appeared do not count against it.
        since = [x for ft, x in self._hist if ft >= self._first_seen[pid] - 1e-9]
        frac = sum(1 for x in since if x == pid) / len(since)
        if frac >= self.p.min_fraction and t - self._first_seen[pid] >= self.p.confirm_s - 1e-6:
            if self.presented is not None:
                out.append(ContainerRemoved(source="vision", tag_id=self.presented))
            self.presented = pid
            self._presented_last = t
            out.append(
                ContainerPresented(
                    source="vision",
                    tag_id=pid,
                    label=self.registry.label(pid),
                    confidence=round(frac, 2),
                )
            )
        return out


def synthetic_detections(
    tags: Iterable[int], width: int = 640, height: int = 480, size: float = 120.0
) -> list[MarkerDetection]:
    """Detections for simulated tags: centred squares, the first one largest."""
    out = []
    for k, tag in enumerate(tags):
        s = size / (1 + k)
        cx, cy = width / 2 + k * 150, height / 2
        pts = [
            (cx - s / 2, cy - s / 2),
            (cx + s / 2, cy - s / 2),
            (cx + s / 2, cy + s / 2),
            (cx - s / 2, cy + s / 2),
        ]
        out.append(detection_from_corners(tag, pts, width, height))
    return out
