"""ArUco marker detection on real images, and the windowed container recognizer.

Design decision 1: loose ingredients are identified by the tagged container, never by how the
powder looks. Fiducial detection is reliable; the logic here is about *when* to believe it.

``ArucoDetector`` wraps OpenCV's detector for ``DICT_4X4_50``. OpenCV 4.7+ (including 5.x) has
``cv2.aruco.ArucoDetector``; older builds only have the free function ``cv2.aruco.detectMarkers``.
The API is chosen once at construction (``api`` says which).

``ContainerRecognizer`` turns per-frame detections into ingredient events. It is evidence-based:
absence of data never confirms anything.

- **Primary marker**: with several registered markers in view, the one with the highest
  ``area * centrality`` wins (the container held up is usually the biggest and most central).
  Unregistered ids never win; they are listed in ``unregistered_seen`` for an on-screen hint.
- **Consecutive frames**: a marker counts only once it has been decoded as the primary in
  ``confirm_frames`` processed frames of one unbroken sighting spanning at least ``confirm_s``
  (default 8 frames and 0.7 s: about one second at the pipeline's 10 fps). The sighting breaks
  on a frame where a *different* tag is primary, on more than ``max_missed`` frames in a row
  without the tag (default 1: one blurred frame from hand shake is tolerated, two are not;
  0 = strictly consecutive), or when the camera stalls (frames more than ``max_gap_s`` apart).
  A flickering or briefly glimpsed tag never confirms.
- **Expected ingredient**: ``expected`` (set from the engine's ``ExpectContainer``) decides the
  outcome. The expected tag → ``IngredientConfirmed(evidence="camera")``; another registered tag
  → ``WrongIngredientShown``; with nothing expected, nothing is posted (it is remembered and
  re-checked when the next step asks).
- **Candidate**: the first frame of a new sighting → ``IngredientCandidateSeen`` (screen/log).
- **Lost**: after ``forget_after_s`` without the presented id, ``IngredientLost``.
- **Nothing visible** (an empty table, hands, an earbud case) produces no events at all.

The same recognizer runs in the simulation harness on synthetic detections, so simulated and
real behaviour share one implementation.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import numpy.typing as npt

from app.domain.events import (
    EventBase,
    Evidence,
    IngredientCandidateSeen,
    IngredientConfirmed,
    IngredientLost,
    WrongIngredientShown,
)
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


#: A pixel this bright is blown out by glare (grey level, 0-255).
GLARE_LEVEL = 245
#: Share of blown-out pixels above which a frame "has glare" (worth a second pass / a warning).
GLARE_FRACTION = 0.01
#: Mean grey level below which a frame is too dark for reliable decoding.
DARK_LEVEL = 40.0


@dataclass(frozen=True)
class FrameQuality:
    """Lighting of one frame, for the "glare or too dark" warning. HEURISTIC thresholds."""

    brightness: float
    glare_fraction: float

    @property
    def glare(self) -> bool:
        return self.glare_fraction >= GLARE_FRACTION

    @property
    def dark(self) -> bool:
        return self.brightness < DARK_LEVEL

    def as_dict(self) -> dict[str, Any]:
        return {
            "brightness": round(self.brightness, 1),
            "glare_fraction": round(self.glare_fraction, 4),
            "glare": self.glare,
            "dark": self.dark,
        }


def frame_quality(grey: Image) -> FrameQuality:
    """Mean brightness and the blown-out share of a grey image (sampled for speed)."""
    small = grey[::4, ::4]
    return FrameQuality(float(small.mean()), float((small >= GLARE_LEVEL).mean()))


class ArucoDetector:
    """OpenCV ArUco detection for DICT_4X4_50, tolerant of a bright reflection.

    Parameters: sub-pixel corners; adaptive thresholds over many window sizes (3 to 53 px in
    steps of 4) so a marker half in glare and half in shadow still binarizes; smaller markers
    allowed. If a frame has blown highlights and nothing was found, a second pass runs on a
    CLAHE-equalized copy (local contrast recovers a marker next to a reflection).
    """

    def __init__(self) -> None:
        aruco = cv2.aruco
        self.dictionary = aruco.getPredefinedDictionary(DICTIONARY)
        params = aruco.DetectorParameters()
        params.cornerRefinementMethod = aruco.CORNER_REFINE_SUBPIX
        params.adaptiveThreshWinSizeMin = 3
        params.adaptiveThreshWinSizeMax = 53
        params.adaptiveThreshWinSizeStep = 4
        params.minMarkerPerimeterRate = 0.02
        self.params = params
        self._clahe = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8))
        self.last_quality: FrameQuality | None = None
        self.second_pass_hits = 0
        if hasattr(aruco, "ArucoDetector"):
            self._detector: Any = aruco.ArucoDetector(self.dictionary, params)
            self.api = "ArucoDetector"
        else:  # pragma: no cover - OpenCV < 4.7
            self._detector = None
            self.api = "detectMarkers"

    def _raw(self, grey: Any) -> tuple[Any, Any]:
        if self._detector is not None:
            corners, ids, _ = self._detector.detectMarkers(grey)
        else:  # pragma: no cover - OpenCV < 4.7
            legacy: Any = cv2.aruco
            corners, ids, _ = legacy.detectMarkers(grey, self.dictionary, parameters=self.params)
        return corners, ids

    def detect(self, image: Image) -> list[MarkerDetection]:
        """All markers in a BGR or grey image."""
        grey: Image = np.asarray(
            image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), dtype=np.uint8
        )
        q = frame_quality(grey)
        self.last_quality = q
        corners, ids = self._raw(grey)
        if ids is None and q.glare:
            corners, ids = self._raw(np.asarray(self._clahe.apply(grey), dtype=np.uint8))
            if ids is not None:
                self.second_pass_hits += 1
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
    """Tunables for container recognition (``VISION_CONFIRM_FRAMES``, ``VISION_CONFIRM_S``,
    ``VISION_MAX_MISSED_FRAMES``)."""

    #: Consecutive processed frames in which the marker must be the primary one.
    confirm_frames: int = 8
    #: ...spanning at least this long (8 frames at 10 fps = 0.7 s between first and last).
    confirm_s: float = 0.7
    #: Frames in a row without the tag that a sighting survives (a blurred frame). 0: strict.
    max_missed: int = 1
    #: Frames further apart than this are not "consecutive" (the camera stalled).
    max_gap_s: float = 0.35
    forget_after_s: float = 1.0

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> RecognizerParams:
        """Defaults overridden by ``VISION_CONFIRM_FRAMES`` / ``VISION_CONFIRM_S``."""
        import os

        e = os.environ if env is None else env
        return cls(
            confirm_frames=max(2, int(e.get("VISION_CONFIRM_FRAMES", cls.confirm_frames))),
            confirm_s=max(0.0, float(e.get("VISION_CONFIRM_S", cls.confirm_s))),
            max_missed=max(0, int(e.get("VISION_MAX_MISSED_FRAMES", cls.max_missed))),
        )


class ContainerRecognizer:
    """Per-frame marker detections -> ingredient events (see the module docstring)."""

    name = "containers"
    needs_motion = False

    def __init__(
        self,
        registry: ContainerRegistry,
        params: RecognizerParams | None = None,
        detector: ArucoDetector | None = None,
        evidence: Evidence = "camera",
    ) -> None:
        self.registry = registry
        self.p = params or RecognizerParams()
        self._detector = detector
        self.evidence: Evidence = evidence
        #: The marker id the engine is waiting for (None: not waiting for a container).
        self.expected: int | None = None
        self.expected_name: str | None = None
        self.run_id: int | None = None
        self.run_frames = 0
        self._missed = 0
        self._run_start = 0.0
        self._last_t: float | None = None
        #: The marker last confirmed stable (expected or not).
        self.presented: int | None = None
        self._presented_last: float | None = None
        self._announced: tuple[int, int | None] | None = None
        self.unregistered_seen: set[int] = set()
        self.last_detections: list[MarkerDetection] = []
        self.frames = 0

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
        """The registered marker id that counts for this frame (unregistered ones never do)."""
        cands = []
        for d in detections:
            if d.id in self.registry:
                cands.append(d)
            else:
                self.unregistered_seen.add(d.id)
        if not cands:
            return None
        return max(cands, key=lambda d: d.score).id

    def expect(
        self, marker_id: int | None, name: str | None, t: float | None = None
    ) -> list[EventBase]:
        """The engine now waits for ``marker_id`` (None: stops waiting). If a container is still
        being held steadily (seen within ``forget_after_s`` of ``t``), it is judged now."""
        self.expected, self.expected_name = marker_id, name
        self._announced = None
        if self.presented is None or marker_id is None:
            return []
        last = self._presented_last
        if t is not None and (last is None or t - last >= self.p.forget_after_s):
            return []  # not seen lately: it is no longer being held up
        return self._outcome(self.presented, self.run_frames)

    def _outcome(self, pid: int, frames: int) -> list[EventBase]:
        if self.expected is None or self._announced == (pid, self.expected):
            return []
        self._announced = (pid, self.expected)
        label = self.registry.label(pid)
        src = "sim" if self.evidence == "simulated" else "vision"
        if pid == self.expected:
            ev = IngredientConfirmed(
                source=src,
                marker_id=pid,
                ingredient=label,
                frames_seen=frames,
                evidence=self.evidence,
            )
            return [ev]
        return [
            WrongIngredientShown(
                source=src, marker_id=pid, ingredient=label, expected=self.expected_name
            )
        ]

    @property
    def candidate(self) -> dict[str, Any] | None:
        """The current sighting for the screen: id, frames so far, frames needed."""
        if self.run_id is None:
            return None
        return {
            "marker_id": self.run_id,
            "ingredient": self.registry.label(self.run_id),
            "frames": self.run_frames,
            "needed": self.p.confirm_frames,
        }

    def update(self, t: float, detections: Sequence[MarkerDetection]) -> list[EventBase]:
        """Consume one frame's detections."""
        self.frames += 1
        self.last_detections = list(detections)
        pid = self.primary(detections)
        out: list[EventBase] = []
        stalled = self._last_t is not None and t - self._last_t > self.p.max_gap_s
        self._last_t = t
        if pid is not None and pid == self.run_id and not stalled:
            self.run_frames += 1
            self._missed = 0
        elif (
            pid is None
            and self.run_id is not None
            and not stalled
            and (self._missed < self.p.max_missed)
        ):
            self._missed += 1  # one blurred frame: the sighting survives, but gains nothing
        else:
            self.run_id = pid
            self.run_frames = 1 if pid is not None else 0
            self._run_start = t
            self._missed = 0
            if pid is not None and pid != self.presented:
                out.append(
                    IngredientCandidateSeen(
                        source="sim" if self.evidence == "simulated" else "vision",
                        marker_id=pid,
                        ingredient=self.registry.label(pid),
                        frames_seen=1,
                    )
                )
        if self.presented is not None:
            if pid == self.presented:
                self._presented_last = t
            elif (
                self._presented_last is not None
                and t - self._presented_last >= self.p.forget_after_s
            ):
                out.append(IngredientLost(source="vision", marker_id=self.presented))
                self.presented = None
                self._presented_last = None
                self._announced = None
        if pid is None or pid == self.presented:
            return out
        if (
            self.run_frames >= self.p.confirm_frames
            and t - self._run_start >= self.p.confirm_s - 1e-6
        ):
            if self.presented is not None:
                out.append(IngredientLost(source="vision", marker_id=self.presented))
            self.presented = pid
            self._presented_last = t
            self._announced = None
            out += self._outcome(pid, self.run_frames)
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
