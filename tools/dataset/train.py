"""Fine-tune a small YOLO detector and export ONNX. Needs Ultralytics (AGPL-3.0, optional; not a
project dependency; see docs/licenses.md).

    uv pip install ultralytics
    uv run python ../tools/dataset/train.py --data ../dataset/data.yaml --epochs 80
"""

from __future__ import annotations

import argparse
from pathlib import Path

#: Augmentation for kitchen conditions: colour/brightness swings, scale and rotation, perspective,
#: blur from motion. Mosaic helps with small datasets.
AUGMENT = dict(
    hsv_h=0.02, hsv_s=0.6, hsv_v=0.5, degrees=15.0, translate=0.1, scale=0.5, shear=2.0,
    perspective=0.0005, flipud=0.1, fliplr=0.5, mosaic=1.0, mixup=0.1,
)


def main(argv: list[str] | None = None) -> None:
    """Train, then export ``best.onnx`` and ``best.classes.txt``."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--data", type=Path, required=True)
    ap.add_argument("--model", default="yolov8n.pt")
    ap.add_argument("--epochs", type=int, default=80)
    ap.add_argument("--imgsz", type=int, default=640)
    args = ap.parse_args(argv)
    try:
        from ultralytics import YOLO  # type: ignore[import-not-found]
    except ImportError as e:
        raise SystemExit("install the optional trainer first: uv pip install ultralytics") from e
    model = YOLO(args.model)
    model.train(data=str(args.data), epochs=args.epochs, imgsz=args.imgsz, **AUGMENT)
    best = Path(model.trainer.best)
    onnx = Path(YOLO(str(best)).export(format="onnx", imgsz=args.imgsz, opset=17))
    names = YOLO(str(best)).names
    onnx.with_suffix(".classes.txt").write_text("\n".join(names[i] for i in sorted(names)) + "\n")
    print(f"exported {onnx}")


if __name__ == "__main__":
    main()
