"""Synthetic mixing videos for tests and for tuning when no real footage exists.

SYNTHETIC: a bowl seen from above with a batter colour field whose unmixed blobs (flour, sugar
streaks) blend into the base colour exponentially (time constant ``tau_s``), a dark spoon
circling while mixing (gives optical flow), sensor noise, and optionally a shadow band sweeping
across the frame and a slow lighting drift. Real batters don't blend exponentially, real spoons
occlude differently, and real cameras compress and auto-expose. Parameters tuned on these videos
are a starting point only; ``docs/mixing_tuning_report.md`` says which kind was used.

Ground truth: ``done_s`` is when 95% of the blob contrast is gone (start + tau * ln 20).
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass
from pathlib import Path

import cv2
import numpy as np

from app.vision.camera import Image

W, H = 640, 480


@dataclass(frozen=True)
class SynthSpec:
    """One synthetic video."""

    name: str
    tau_s: float
    start_s: float = 3.0
    tail_s: float = 8.0
    fps: float = 10.0
    seed: int = 0
    shadow: bool = False
    lighting_drift: float = 0.0
    base_bgr: tuple[int, int, int] = (120, 190, 230)
    blob_bgr: tuple[int, int, int] = (235, 240, 245)
    noise: float = 3.0

    @property
    def done_s(self) -> float:
        """Ground truth: 95% blended."""
        return self.start_s + self.tau_s * math.log(20)

    @property
    def duration_s(self) -> float:
        """Video length."""
        return self.done_s + self.tail_s


def default_specs() -> list[SynthSpec]:
    """Five videos spanning fast and slow mixes, shadows, lighting drift and a dark batter."""
    return [
        SynthSpec("synth_fast", tau_s=3.0, seed=1),
        SynthSpec("synth_medium_shadow", tau_s=5.0, seed=2, shadow=True),
        SynthSpec("synth_slow", tau_s=8.0, seed=3, start_s=4.0),
        SynthSpec("synth_drift", tau_s=6.0, seed=4, lighting_drift=0.15),
        SynthSpec(
            "synth_dark_batter",
            tau_s=5.0,
            seed=5,
            base_bgr=(40, 60, 95),
            blob_bgr=(150, 170, 190),
            shadow=True,
        ),
    ]


class SynthMixer:
    """Renders frames of one spec."""

    def __init__(self, spec: SynthSpec) -> None:
        self.s = spec
        rng = np.random.default_rng(spec.seed)
        # Unmixed field: smooth random blobs, thresholded softly into patches.
        f = cv2.GaussianBlur(rng.normal(0, 1, (H, W)).astype(np.float32), (0, 0), 14)
        f = (f - f.mean()) / (f.std() + 1e-6)
        self.field = np.clip((f - 0.3) * 1.5, 0, 1).astype(np.float32)
        tex = cv2.GaussianBlur(rng.normal(0, 1, (H, W)).astype(np.float32), (0, 0), 3)
        self.table = np.clip(
            np.stack([60 + 8 * tex, 95 + 10 * tex, 140 + 12 * tex], axis=-1), 0, 255
        ).astype(np.float32)
        self.mask = np.zeros((H, W), dtype=np.uint8)
        cv2.circle(self.mask, (W // 2, H // 2), 190, 255, -1)
        self.rng = rng

    def blend(self, t: float) -> float:
        """Remaining unmixed fraction at time ``t``."""
        if t < self.s.start_s:
            return 1.0
        return math.exp(-(t - self.s.start_s) / self.s.tau_s)

    def frame(self, t: float) -> Image:
        """The frame at ``t`` seconds."""
        s = self.s
        a = self.blend(t)
        mixing = t >= s.start_s
        # Stirring rotates the unmixed pattern.
        ang = 40.0 * max(0.0, t - s.start_s)
        rot = cv2.getRotationMatrix2D((W / 2, H / 2), ang, 1.0)
        fld = cv2.warpAffine(self.field, rot, (W, H), borderMode=cv2.BORDER_REFLECT)[..., None]
        base = np.array(s.base_bgr, dtype=np.float32)
        blob = np.array(s.blob_bgr, dtype=np.float32)
        batter = base * (1 - fld * a) + blob * (fld * a)
        img = self.table.copy()
        m = self.mask > 0
        img[m] = batter[m]
        cv2.circle(img, (W // 2, H // 2), 190, (205, 205, 210), 10)  # bowl rim
        if mixing:  # spoon circling
            phase = 2 * math.pi * 0.5 * (t - s.start_s)
            x = W / 2 + 95 * math.cos(phase)
            y = H / 2 + 95 * math.sin(phase)
            cv2.ellipse(
                img, (int(x), int(y)), (55, 14), math.degrees(phase) + 90, 0, 360, (40, 45, 50), -1
            )
        gain = 1.0 + s.lighting_drift * math.sin(2 * math.pi * t / 20.0)
        img *= gain
        if s.shadow:
            pos = (t * 25.0) % (W + 300) - 150
            xs = np.arange(W, dtype=np.float32)
            band = 1.0 - 0.35 * np.exp(-(((xs - pos) / 80.0) ** 2))
            img *= band[None, :, None]
        img += self.rng.normal(0, s.noise, img.shape)
        return np.clip(img, 0, 255).astype(np.uint8)

    def frames(self) -> list[tuple[float, Image]]:
        """All frames."""
        n = int(self.s.duration_s * self.s.fps)
        return [(i / self.s.fps, self.frame(i / self.s.fps)) for i in range(n)]


def write_video(spec: SynthSpec, out_dir: Path) -> Path:
    """Write ``<name>.avi`` (MJPG) and ``<name>.json`` (labels) into ``out_dir``."""
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{spec.name}.avi"
    w = cv2.VideoWriter(str(path), cv2.VideoWriter.fourcc(*"MJPG"), spec.fps, (W, H))
    for _, img in SynthMixer(spec).frames():
        w.write(img)
    w.release()
    meta = {"done_s": round(spec.done_s, 2), "synthetic": True, "spec": asdict(spec)}
    path.with_suffix(".json").write_text(json.dumps(meta, indent=2) + "\n")
    return path
