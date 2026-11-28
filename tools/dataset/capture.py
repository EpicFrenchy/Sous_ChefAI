"""Capture training photos with variety prompts. Webcam → dataset/raw/<class>/<n>.jpg.

    cd backend && uv run python ../tools/dataset/capture.py --classes butter_stick egg_carton --per-class 60

Press Enter to take each shot (the prompt says what to vary), "s" + Enter to skip, "q" to quit.
Photos are written only where you point ``--out``; nothing is uploaded.
"""

from __future__ import annotations

import argparse
import itertools
from pathlib import Path

import cv2

VARIETY = [
    "near the camera, facing it",
    "at arm's length, tilted",
    "on the counter, from above",
    "upside down or on its side",
    "half covered by your hand",
    "with another item next to it",
    "under the range hood light",
    "in dim light",
    "with a window behind it",
    "moving (wave it slowly)",
]


def prompts(per_class: int) -> list[str]:
    """``per_class`` prompts cycling through the variety list."""
    return list(itertools.islice(itertools.cycle(VARIETY), per_class))


def main(argv: list[str] | None = None) -> None:
    """Interactive capture."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--classes", nargs="+", required=True)
    ap.add_argument("--per-class", type=int, default=60)
    ap.add_argument("--camera", default="0")
    ap.add_argument("--out", type=Path, default=Path("../dataset/raw"))
    ap.add_argument("--negatives", type=int, default=30, help="empty-scene shots")
    args = ap.parse_args(argv)
    cap = cv2.VideoCapture(int(args.camera) if args.camera.isdigit() else args.camera)
    if not cap.isOpened():
        raise SystemExit("cannot open the camera")
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
    jobs = [(c, p) for c in args.classes for p in prompts(args.per_class)]
    jobs += [("_negative", "nothing of interest in view")] * args.negatives
    try:
        for i, (cls, prompt) in enumerate(jobs):
            ans = input(f"[{i + 1}/{len(jobs)}] {cls}: {prompt}. Enter = shoot, s = skip, q = quit: ")
            if ans.strip().lower() == "q":
                break
            if ans.strip().lower() == "s":
                continue
            for _ in range(3):
                cap.read()  # flush stale frames
            ok, img = cap.read()
            if not ok:
                print("   capture failed")
                continue
            d = args.out / cls
            d.mkdir(parents=True, exist_ok=True)
            path = d / f"{len(list(d.glob('*.jpg'))):04d}.jpg"
            cv2.imwrite(str(path), img)
            print(f"   saved {path}")
    finally:
        cap.release()


if __name__ == "__main__":
    main()
