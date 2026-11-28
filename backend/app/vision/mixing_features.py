"""Per-frame features for the mixing heuristic, computed inside the bowl region.

HEURISTIC (design decision 7). None of these measure "mixedness"; they are proxies that fall as a
batter becomes uniform:

- ``std_s``, ``std_v``: spatial standard deviation of HSV saturation and value (streaks of flour,
  lumps of butter and unmixed egg raise them).
- ``entropy``: mean Shannon entropy (bits) of the H, S and V histograms (32 bins each).
- ``homogeneity``: GLCM homogeneity of 16-level grey at 64x64, averaged over the right and down
  neighbour (numpy only). Rises toward 1 as texture smooths out.
- ``flow``: mean Farneback optical-flow magnitude in pixels per frame at 160 px wide. Mixing is
  motion; no flow means nobody is mixing (or the camera can't see the bowl).
- ``brightness``: mean V, to notice darkness.

``uniformity`` folds the texture features into one number that *falls* as the batter homogenises
(weights in ``FeatureWeights``). The detector looks for a plateau in it relative to its own
starting value, so its absolute scale doesn't matter.

The bowl ROI is manual (``Roi``) or found automatically with a Hough circle on a downscaled frame
(``find_bowl``); only the inner part of the bowl is used (rim, hands and spoon edges add noise).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

import cv2
import numpy as np
import numpy.typing as npt

from app.vision.camera import Image
from app.vision.pipeline import Roi


@dataclass(frozen=True)
class MixFeatures:
    """Features of one frame."""

    t: float
    flow: float
    std_s: float
    std_v: float
    entropy: float
    homogeneity: float
    brightness: float
    uniformity: float

    def as_dict(self) -> dict[str, float]:
        """For logs and the tuning page."""
        return {k: round(v, 4) for k, v in asdict(self).items()}


@dataclass(frozen=True)
class FeatureWeights:
    """How the texture features combine into ``uniformity`` (each term is roughly 0..1)."""

    std_s: float = 1.0
    std_v: float = 1.0
    entropy: float = 0.5
    inhomogeneity: float = 1.0


@dataclass(frozen=True)
class BowlRoi:
    """A circular bowl region in pixels; ``inner`` is the fraction of the radius used."""

    cx: float
    cy: float
    r: float
    inner: float = 0.7

    def mask(self, w: int, h: int) -> npt.NDArray[np.uint8]:
        """A 0/255 mask of the inner bowl."""
        m = np.zeros((h, w), dtype=np.uint8)
        cv2.circle(m, (round(self.cx), round(self.cy)), max(1, round(self.r * self.inner)), 255, -1)
        return m

    def box(self, w: int, h: int) -> tuple[int, int, int, int]:
        """Bounding box (x0, y0, x1, y1) of the inner circle, clipped."""
        ri = self.r * self.inner
        return (
            max(0, int(self.cx - ri)),
            max(0, int(self.cy - ri)),
            min(w, int(self.cx + ri) + 1),
            min(h, int(self.cy + ri) + 1),
        )


def find_bowl(img: Image, min_frac: float = 0.15, max_frac: float = 0.5) -> BowlRoi | None:
    """The largest plausible circle (Hough), scaled back to the input size. HEURISTIC: bowls
    seen at an angle are ellipses; the circle fit then covers the middle of the bowl, which is
    what the features need anyway."""
    h, w = img.shape[:2]
    s = 320 / max(w, h)
    small = cv2.resize(img, (round(w * s), round(h * s)), interpolation=cv2.INTER_AREA)
    grey = cv2.medianBlur(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), 5)
    sh, sw = grey.shape
    m = min(sh, sw)
    circles = cv2.HoughCircles(
        grey,
        cv2.HOUGH_GRADIENT,
        dp=1.5,
        minDist=m / 2,
        param1=100,
        param2=40,
        minRadius=int(m * min_frac),
        maxRadius=int(m * max_frac),
    )
    if circles is None:
        return None
    cx, cy, r = max(circles[0], key=lambda c: c[2])
    return BowlRoi(float(cx) / s, float(cy) / s, float(r) / s)


def _entropy(
    channel: npt.NDArray[np.uint8], mask: npt.NDArray[np.uint8] | None, bins: int = 32
) -> float:
    hist = cv2.calcHist([channel], [0], mask, [bins], [0, 256]).flatten()
    total = hist.sum()
    if total <= 0:
        return 0.0
    p = hist[hist > 0] / total
    return float(-(p * np.log2(p)).sum())


def glcm_homogeneity(grey: npt.NDArray[np.uint8], levels: int = 16, size: int = 64) -> float:
    """GLCM homogeneity sum(P(i,j) / (1 + |i-j|)) over right and down neighbours."""
    g = cv2.resize(grey, (size, size), interpolation=cv2.INTER_AREA)
    q = (g.astype(np.int32) * levels) // 256
    vals = []
    for a, b in ((q[:, :-1], q[:, 1:]), (q[:-1, :], q[1:, :])):
        idx = a.flatten() * levels + b.flatten()
        glcm = (
            np.bincount(idx, minlength=levels * levels).reshape(levels, levels).astype(np.float64)
        )
        glcm /= max(1.0, glcm.sum())
        i, j = np.indices((levels, levels))
        vals.append(float((glcm / (1.0 + np.abs(i - j))).sum()))
    return float(np.mean(vals))


class FeatureExtractor:
    """Stateful (keeps the previous frame for optical flow)."""

    def __init__(
        self,
        roi: Roi | BowlRoi | None = None,
        weights: FeatureWeights | None = None,
        auto_roi: bool = True,
        flow_width: int = 160,
    ) -> None:
        self.roi = roi
        self.weights = weights or FeatureWeights()
        self.auto_roi = auto_roi
        self.flow_width = flow_width
        self._prev: npt.NDArray[np.uint8] | None = None

    def reset(self) -> None:
        """Forget the previous frame."""
        self._prev = None

    def _region(self, img: Image) -> tuple[Image, npt.NDArray[np.uint8] | None]:
        h, w = img.shape[:2]
        if self.roi is None and self.auto_roi:
            self.roi = find_bowl(img) or Roi(0.25, 0.25, 0.5, 0.5)
        if isinstance(self.roi, BowlRoi):
            x0, y0, x1, y1 = self.roi.box(w, h)
            return img[y0:y1, x0:x1], self.roi.mask(w, h)[y0:y1, x0:x1]
        roi = self.roi or Roi()
        return roi.crop(img), None

    def extract(self, t: float, img: Image) -> MixFeatures:
        """Features for one frame."""
        crop, mask = self._region(img)
        hsv = np.asarray(cv2.cvtColor(crop, cv2.COLOR_BGR2HSV), dtype=np.uint8)
        hch, sch, vch = hsv[..., 0], hsv[..., 1], hsv[..., 2]
        sel = mask > 0 if mask is not None else np.ones(sch.shape, dtype=bool)
        if not sel.any():
            sel = np.ones(sch.shape, dtype=bool)
        std_s = float(sch[sel].std())
        std_v = float(vch[sel].std())
        brightness = float(vch[sel].mean())
        ent = float(np.mean([_entropy(np.ascontiguousarray(c), mask) for c in (hch, sch, vch)]))
        grey: npt.NDArray[np.uint8] = np.asarray(
            cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY), dtype=np.uint8
        )
        homo = glcm_homogeneity(grey)
        ch, cw = grey.shape
        s = self.flow_width / max(1, cw)
        small: npt.NDArray[np.uint8] = np.asarray(
            cv2.resize(
                grey, (self.flow_width, max(8, round(ch * s))), interpolation=cv2.INTER_AREA
            ),
            dtype=np.uint8,
        )
        flow = 0.0
        if self._prev is not None and self._prev.shape == small.shape:
            f = cv2.calcOpticalFlowFarneback(self._prev, small, None, 0.5, 2, 15, 2, 5, 1.1, 0)
            flow = float(np.sqrt(f[..., 0] ** 2 + f[..., 1] ** 2).mean())
        self._prev = small
        wts = self.weights
        uni = (
            wts.std_s * std_s / 64.0
            + wts.std_v * std_v / 64.0
            + wts.entropy * ent / 5.0
            + wts.inhomogeneity * (1.0 - homo)
        ) / max(1e-9, wts.std_s + wts.std_v + wts.entropy + wts.inhomogeneity)
        return MixFeatures(t, flow, std_s, std_v, ent, homo, brightness, uni)


def draw_overlay(
    img: Image, roi: Roi | BowlRoi | None, f: MixFeatures | None, state: str = ""
) -> Image:
    """Debug overlay: ROI outline and the current feature values."""
    out = img.copy()
    h, w = out.shape[:2]
    if isinstance(roi, BowlRoi):
        cv2.circle(out, (round(roi.cx), round(roi.cy)), round(roi.r), (0, 200, 255), 2)
        cv2.circle(out, (round(roi.cx), round(roi.cy)), round(roi.r * roi.inner), (0, 255, 0), 1)
    elif isinstance(roi, Roi):
        x0, y0, x1, y1 = roi.pixels(w, h)
        cv2.rectangle(out, (x0, y0), (x1 - 1, y1 - 1), (0, 255, 0), 2)
    if f is not None:
        lines = [
            f"uniformity {f.uniformity:.3f}",
            f"flow {f.flow:.2f}px",
            f"homog {f.homogeneity:.3f}",
            f"bright {f.brightness:.0f}",
            state,
        ]
        for i, text in enumerate(x for x in lines if x):
            cv2.putText(
                out,
                text,
                (10, 22 + 20 * i),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.55,
                (255, 255, 255),
                2,
                cv2.LINE_AA,
            )
            cv2.putText(
                out,
                text,
                (10, 22 + 20 * i),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.55,
                (20, 20, 20),
                1,
                cv2.LINE_AA,
            )
    return out
