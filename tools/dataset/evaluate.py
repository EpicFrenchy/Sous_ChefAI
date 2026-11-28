"""Evaluate an exported detector on a YOLO split → docs/packaged_eval.md.

    uv run python ../tools/dataset/evaluate.py --model best.onnx --split ../dataset/val
"""

from __future__ import annotations

import argparse
from pathlib import Path

from app.vision.packaged import OnnxYoloDetector
from app.vision.packaged_eval import evaluate_dir

OUT = Path(__file__).resolve().parents[2] / "docs" / "packaged_eval.md"


def main(argv: list[str] | None = None) -> None:
    """Run the evaluation and write the report."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--model", type=Path, required=True)
    ap.add_argument("--split", type=Path, required=True, help="folder with images/ and labels/")
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args(argv)
    classes = args.model.with_suffix(".classes.txt").read_text().split()
    det = OnnxYoloDetector(args.model, classes)
    res = evaluate_dir(args.split / "images", args.split / "labels", classes, det.detect)
    args.out.write_text(res.markdown())
    print(res.markdown())


if __name__ == "__main__":
    main()
