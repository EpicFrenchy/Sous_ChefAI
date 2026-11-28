"""Check marker recognition with your camera or a video.

    uv run python -m app.vision.markers_cli --camera 0 [--seconds 30] [--snapshot out.png]
    uv run python -m app.vision.markers_cli --video clip.mp4

Prints what the camera reads (marker ids, their size in pixels, the presented container) and
container events. ``--snapshot`` writes the last frame with the detections drawn on it.
"""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Sequence
from pathlib import Path

import cv2
import numpy as np

from app.events.clock import RealClock
from app.vision.camera import CameraSource, Image, ImageFrame, VideoFileSource, WebcamSource
from app.vision.markers import ContainerRecognizer, ContainerRegistry, MarkerDetection
from app.vision.pipeline import FrameResult, VisionPipeline


def draw_detections(
    img: Image,
    detections: Sequence[MarkerDetection],
    registry: ContainerRegistry,
    presented: int | None = None,
) -> Image:
    """A copy of ``img`` with marker outlines, ids and sizes drawn on (debug overlay)."""
    out = img.copy()
    for d in detections:
        pts = np.array(d.corners, dtype=np.int32).reshape(-1, 1, 2)
        colour = (0, 200, 0) if d.id == presented else (0, 200, 255)
        cv2.polylines(out, [pts], True, colour, 2)
        side = int(np.sqrt(d.area))
        text = f"#{d.id} {registry.label(d.id)} ({side}px)"
        x, y = int(d.corners[0][0]), int(d.corners[0][1]) - 8
        cv2.putText(
            out, text, (x, max(12, y)), cv2.FONT_HERSHEY_SIMPLEX, 0.5, colour, 1, cv2.LINE_AA
        )
    return out


async def run(source: CameraSource, seconds: float | None, snapshot: Path | None) -> None:
    """Run recognition and print what happens."""
    clock = RealClock()
    reg = ContainerRegistry.from_file()
    rec = ContainerRecognizer(reg)
    last: list[ImageFrame] = []
    start = clock.monotonic()

    def on_result(r: FrameResult) -> None:
        last[:] = [r.frame]
        dets = ", ".join(f"#{d.id} {int(np.sqrt(d.area))}px" for d in rec.last_detections) or "-"
        print(f"{r.frame.t - start:6.1f}s  markers: {dets:30}  presented: {rec.presented}")
        if seconds is not None and clock.monotonic() - start > seconds:
            asyncio.get_running_loop().create_task(source.close())

    pipe = VisionPipeline(
        source,
        clock,
        [rec],
        post=lambda e: print(f"        EVENT {type(e).__name__}: {e}"),
        on_result=on_result,
        log_every=0,
    )
    await pipe.run()
    print(pipe.stats.summary())
    if snapshot and last:
        cv2.imwrite(
            str(snapshot), draw_detections(last[0].image, rec.last_detections, reg, rec.presented)
        )
        print(f"wrote {snapshot}")


def main(argv: list[str] | None = None) -> None:
    """Entry point."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--camera", help="webcam index or device path")
    g.add_argument("--video", type=Path)
    ap.add_argument("--seconds", type=float)
    ap.add_argument("--snapshot", type=Path)
    args = ap.parse_args(argv)
    clock = RealClock()
    src: CameraSource
    if args.video:
        src = VideoFileSource(args.video, clock)
    else:
        cam = int(args.camera) if str(args.camera).isdigit() else args.camera
        src = WebcamSource(clock, cam)
    asyncio.run(run(src, args.seconds, args.snapshot))


if __name__ == "__main__":
    main()
