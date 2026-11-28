"""Evaluation of a packaged-item detector on a YOLO-format labeled set: per-class precision and
recall at IoU 0.5, and a confusion matrix (with a "background" row/column for misses and false
positives). Used by ``tools/dataset/evaluate.py``; pure functions, tested without a model.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

import cv2

from app.vision.packaged import Detection

BACKGROUND = "background"


@dataclass(frozen=True)
class Truth:
    """A labeled box in pixels."""

    label: str
    box: tuple[float, float, float, float]


def iou(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    """Intersection over union of two x0,y0,x1,y1 boxes."""
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def read_yolo_labels(path: Path, classes: Sequence[str], w: int, h: int) -> list[Truth]:
    """YOLO txt: ``class cx cy bw bh`` normalized, one box per line."""
    out: list[Truth] = []
    if not path.exists():
        return out
    for line in path.read_text().splitlines():
        parts = line.split()
        if len(parts) != 5:
            continue
        c, cx, cy, bw, bh = int(parts[0]), *map(float, parts[1:])
        out.append(
            Truth(
                classes[c],
                ((cx - bw / 2) * w, (cy - bh / 2) * h, (cx + bw / 2) * w, (cy + bh / 2) * h),
            )
        )
    return out


@dataclass
class EvalResult:
    """Counts and the confusion matrix (rows: truth, columns: prediction)."""

    classes: list[str]
    confusion: dict[str, dict[str, int]]
    images: int = 0

    def precision_recall(self) -> dict[str, tuple[float, float, int]]:
        """Per class: (precision, recall, support)."""
        out = {}
        for c in self.classes:
            tp = self.confusion[c][c]
            predicted = sum(self.confusion[r][c] for r in self.confusion)
            support = sum(self.confusion[c].values())
            out[c] = (
                tp / predicted if predicted else 0.0,
                tp / support if support else 0.0,
                support,
            )
        return out

    def markdown(self, title: str = "Packaged-item detector evaluation") -> str:
        """A report for docs/."""
        pr = self.precision_recall()
        cols = [*self.classes, BACKGROUND]
        lines = [
            f"# {title}",
            "",
            f"{self.images} images, IoU ≥ 0.5.",
            "",
            "| Class | Precision | Recall | Support |",
            "|---|---|---|---|",
        ]
        lines += [f"| {c} | {p:.2f} | {r:.2f} | {n} |" for c, (p, r, n) in pr.items()]
        lines += [
            "",
            "## Confusion matrix (rows: truth, columns: predicted)",
            "",
            "| | " + " | ".join(cols) + " |",
            "|---|" + "---|" * len(cols),
        ]
        for r in cols:
            lines.append(
                f"| **{r}** | " + " | ".join(str(self.confusion[r][c]) for c in cols) + " |"
            )
        return "\n".join(lines) + "\n"


def evaluate(
    samples: Sequence[tuple[list[Truth], list[Detection]]],
    classes: Sequence[str],
    iou_threshold: float = 0.5,
    conf_threshold: float = 0.5,
) -> EvalResult:
    """Greedy matching of predictions (by confidence) to truths per image."""
    cols = [*classes, BACKGROUND]
    conf = {r: dict.fromkeys(cols, 0) for r in cols}
    for truths, preds in samples:
        used: set[int] = set()
        for p in sorted(
            (p for p in preds if p.confidence >= conf_threshold), key=lambda p: -p.confidence
        ):
            best, bi = 0.0, -1
            for i, t in enumerate(truths):
                if i not in used and (v := iou(p.box, t.box)) > best:
                    best, bi = v, i
            if bi >= 0 and best >= iou_threshold:
                used.add(bi)
                conf[truths[bi].label][p.label] += 1
            else:
                conf[BACKGROUND][p.label] += 1
        for i, t in enumerate(truths):
            if i not in used:
                conf[t.label][BACKGROUND] += 1
    return EvalResult(list(classes), conf, len(samples))


def evaluate_dir(
    images: Path,
    labels: Path,
    classes: Sequence[str],
    detect: Callable[..., list[Detection]],
) -> EvalResult:
    """Run ``detect(image)`` over a YOLO dataset split (images/*.jpg + labels/*.txt)."""
    samples = []
    for img_path in sorted(images.glob("*.jpg")) + sorted(images.glob("*.png")):
        img = cv2.imread(str(img_path))
        if img is None:
            continue
        h, w = img.shape[:2]
        truths = read_yolo_labels(labels / f"{img_path.stem}.txt", classes, w, h)
        samples.append((truths, detect(img)))
    return evaluate(samples, classes)
