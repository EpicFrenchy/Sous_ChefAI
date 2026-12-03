"""Synthetic camera images for tests and sweeps: ArUco markers on containers, with the usual
kitchen nuisances (rotation, perspective tilt, motion/defocus blur, sensor noise, glare,
occlusion by a hand). SYNTHETIC: real webcams add rolling shutter, compression and white-balance
effects these images do not model; numbers derived from them are a first estimate only.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import cv2
import numpy as np

from app.vision.camera import Image
from app.vision.markers import marker_image


@dataclass(frozen=True)
class MarkerPlacement:
    """One marker in the scene. ``side_px`` excludes the white quiet zone."""

    marker_id: int
    center: tuple[float, float]
    side_px: float
    rotation_deg: float = 0.0
    #: Perspective tilt about the horizontal axis (0 = facing the camera).
    tilt_deg: float = 0.0
    quiet_zone_cells: float = 1.0


@dataclass(frozen=True)
class Scene:
    """A synthetic frame description."""

    width: int = 640
    height: int = 480
    markers: tuple[MarkerPlacement, ...] = ()
    background: int = 90
    blur_sigma: float = 0.0
    motion_blur_px: int = 0
    noise_std: float = 0.0
    #: Bright glare blob over the first marker (0..1 strength).
    glare: float = 0.0
    #: Fraction of the first marker's width covered by a dark bar from the left (a finger).
    occlusion: float = 0.0
    seed: int = 0
    extras: dict[str, float] = field(default_factory=dict)


def _marker_quad(m: MarkerPlacement, total_cells: float) -> np.ndarray:
    """Corner points of the marker plus quiet zone, after rotation and tilt."""
    half = m.side_px * total_cells / 6.0 / 2.0
    pts = np.array([[-half, -half], [half, -half], [half, half], [-half, half]], dtype=np.float64)
    # Tilt: shrink the top edge (foreshortening) and compress vertically.
    k = math.cos(math.radians(m.tilt_deg))
    shrink = 1.0 - 0.35 * math.sin(math.radians(m.tilt_deg))
    pts[:2, 0] *= shrink
    pts[:, 1] *= k
    a = math.radians(m.rotation_deg)
    rot = np.array([[math.cos(a), -math.sin(a)], [math.sin(a), math.cos(a)]])
    pts = pts @ rot.T
    pts[:, 0] += m.center[0]
    pts[:, 1] += m.center[1]
    out: np.ndarray = pts
    return out


def paste_marker(img: Image, m: MarkerPlacement) -> Image:
    """Draw a printed tag (marker plus white quiet zone) into ``img`` in place, on top of
    whatever is there (a container held in front of the table). Returns ``img``."""
    h, w = img.shape[:2]
    q = m.quiet_zone_cells
    cells = 6 + 2 * q
    res = 300
    tile = np.full((res, res), 255, dtype=np.uint8)
    inner = round(res * 6 / cells)
    off = (res - inner) // 2
    tile[off : off + inner, off : off + inner] = cv2.resize(
        marker_image(m.marker_id, 120), (inner, inner), interpolation=cv2.INTER_NEAREST
    )
    src = np.array([[0, 0], [res, 0], [res, res], [0, res]], dtype=np.float32)
    dst = _marker_quad(m, cells).astype(np.float32)
    hmat = cv2.getPerspectiveTransform(src, dst)
    warped = cv2.warpPerspective(
        cv2.cvtColor(tile, cv2.COLOR_GRAY2BGR), hmat, (w, h), flags=cv2.INTER_AREA
    )
    mask = cv2.warpPerspective(np.full((res, res), 255, dtype=np.uint8), hmat, (w, h))
    img[mask > 127] = warped[mask > 127]
    return img


def render(scene: Scene) -> Image:
    """Render a BGR frame."""
    rng = np.random.default_rng(scene.seed)
    img = np.full((scene.height, scene.width, 3), scene.background, dtype=np.uint8)
    # Mild texture so the background is not perfectly flat.
    small = rng.normal(0, 6, (scene.height // 8 + 1, scene.width // 8 + 1)).astype(np.float32)
    tex = np.asarray(
        cv2.resize(small, (scene.width, scene.height), interpolation=cv2.INTER_CUBIC),
        dtype=np.float32,
    )
    img = np.clip(img.astype(np.float32) + tex[..., None], 0, 255).astype(np.uint8)
    for m in scene.markers:
        paste_marker(img, m)
    if scene.markers and scene.occlusion > 0:
        m = scene.markers[0]
        quad = _marker_quad(m, 6 + 2 * m.quiet_zone_cells)
        x0, x1 = quad[:, 0].min(), quad[:, 0].max()
        y0, y1 = quad[:, 1].min(), quad[:, 1].max()
        xe = int(x0 + (x1 - x0) * scene.occlusion)
        cv2.rectangle(img, (int(x0) - 5, int(y0) - 5), (xe, int(y1) + 5), (60, 80, 120), -1)
    if scene.markers and scene.glare > 0:
        m = scene.markers[0]
        cx, cy = m.center
        r = m.side_px * 0.35
        yy, xx = np.mgrid[0 : scene.height, 0 : scene.width]
        blob = np.exp(-(((xx - cx - r * 0.3) ** 2 + (yy - cy) ** 2) / (2 * r**2)))
        img = np.clip(img + (blob[..., None] * 255 * scene.glare), 0, 255).astype(np.uint8)
    if scene.motion_blur_px > 1:
        k = np.zeros((scene.motion_blur_px, scene.motion_blur_px), dtype=np.float32)
        k[scene.motion_blur_px // 2, :] = 1.0 / scene.motion_blur_px
        img = np.asarray(cv2.filter2D(img, -1, k), dtype=np.uint8)
    if scene.blur_sigma > 0:
        img = np.asarray(cv2.GaussianBlur(img, (0, 0), scene.blur_sigma), dtype=np.uint8)
    if scene.noise_std > 0:
        noise = rng.normal(0, scene.noise_std, img.shape)
        img = np.clip(img.astype(np.float64) + noise, 0, 255).astype(np.uint8)
    result: Image = img
    return result


def held_container_video(
    marker_id: int,
    *,
    seconds: float = 2.0,
    fps: float = 10.0,
    start: float = 0.3,
    side_px: float = 90.0,
    seed: int = 0,
    blur_every: int = 4,
) -> list[Image]:
    """A container raised into view at ``start``, held with hand shake, motion-blurred every
    ``blur_every``-th frame (a typical handheld sighting)."""
    rng = np.random.default_rng(seed)
    frames = []
    for i in range(int(seconds * fps)):
        t = i / fps
        if t < start:
            frames.append(render(Scene(seed=seed + i, noise_std=4)))
            continue
        rise = min(1.0, (t - start) / 0.3)  # raised over 0.3 s
        cy = 480 + (240 - 480) * rise + rng.normal(0, 3)
        cx = 320 + rng.normal(0, 4)
        m = MarkerPlacement(
            marker_id,
            (cx, cy),
            side_px,
            rotation_deg=8 + rng.normal(0, 4),
            tilt_deg=15 + rng.normal(0, 5),
        )
        blur = 9 if (blur_every and i % blur_every == 0) or rise < 1 else 0
        frames.append(render(Scene(markers=(m,), motion_blur_px=blur, noise_std=4, seed=seed + i)))
    return frames


# --- a kitchen table with no ingredient on it ---------------------------------------------------


def wood_table(w: int = 640, h: int = 480, seed: int = 0) -> Image:
    """A wood-grain table top (BGR): warm brown, wavy grain lines, a little noise. SYNTHETIC."""
    rng = np.random.default_rng(seed)
    y, x = np.mgrid[0:h, 0:w].astype(np.float64)
    warp = 6 * np.sin(x / 90 + rng.uniform(0, 6)) + 3 * np.sin(x / 23 + rng.uniform(0, 6))
    grain = 0.5 + 0.5 * np.sin((y + warp) / 3.1) * np.sin((y + warp) / 17.0 + 1.3)
    planks = ((y // (h / 4)) % 2) * 0.06
    shade = 0.75 + 0.25 * grain - planks
    base = np.array([60.0, 105.0, 160.0])  # BGR brown
    img = shade[..., None] * base[None, None, :]
    img += rng.normal(0, 4, img.shape)
    out: Image = np.clip(img, 0, 255).astype(np.uint8)
    return out


def add_glare(
    img: Image, center: tuple[float, float], radius: float, strength: float = 1.0
) -> Image:
    """A specular reflection: a bright, partly blown-out elliptical patch."""
    h, w = img.shape[:2]
    y, x = np.mgrid[0:h, 0:w].astype(np.float64)
    d = ((x - center[0]) / radius) ** 2 + ((y - center[1]) / (radius * 0.6)) ** 2
    g = np.clip(1.4 - d, 0, 1) * strength
    out = img.astype(np.float64) + g[..., None] * 255
    res: Image = np.clip(out, 0, 255).astype(np.uint8)
    return res


def _blob(img: Image, center: tuple[float, float], axes: tuple[int, int], angle: float,
          color: tuple[int, int, int]) -> None:  # fmt: skip
    cv2.ellipse(img, (int(center[0]), int(center[1])), axes, angle, 0, 360, color, -1, cv2.LINE_AA)


def empty_table_video(
    *,
    seconds: float = 6.0,
    fps: float = 10.0,
    w: int = 640,
    h: int = 480,
    seed: int = 0,
    hands: bool = True,
    white_object: bool = True,
    glare: bool = True,
) -> list[Image]:
    """What the camera sees above an empty table: wood, a glare patch, two skin-coloured hands
    moving around, and a small white rounded box (like an earbud case) being nudged. There is
    no tag anywhere, so nothing may be detected. SYNTHETIC (see the module docstring)."""
    rng = np.random.default_rng(seed)
    table = wood_table(w, h, seed)
    if glare:
        table = add_glare(table, (w * 0.62, h * 0.35), w * 0.16)
    skin = [(120, 160, 225), (95, 135, 200)]  # BGR skin tones
    frames = []
    for i in range(int(seconds * fps)):
        t = i / fps
        img = table.copy()
        if white_object:
            ox = w * 0.35 + 25 * math.sin(t * 0.7)
            oy = h * 0.6 + 10 * math.cos(t * 0.5)
            cv2.ellipse(
                img, (int(ox + 6), int(oy + 8)), (48, 34), 0, 0, 360, (40, 70, 110), -1
            )  # shadow
            cv2.rectangle(
                img, (int(ox - 40), int(oy - 30)), (int(ox + 40), int(oy + 30)), (238, 240, 242), -1
            )
            cv2.circle(img, (int(ox), int(oy)), 6, (215, 218, 220), 1, cv2.LINE_AA)  # the hinge dot
        if hands:
            for k, (phase, base_y) in enumerate(((0.0, h * 0.75), (2.1, h * 0.3))):
                hx = w * (0.5 + 0.35 * math.sin(t * 0.9 + phase)) + rng.normal(0, 2)
                hy = base_y + 30 * math.cos(t * 1.3 + phase)
                c = skin[k % 2]
                _blob(img, (hx, hy), (60, 38), 30 * math.sin(t + phase), c)
                for f in range(4):  # fingers
                    fx = hx + 50 * math.cos(math.radians(-40 + f * 22))
                    fy = hy - 50 * math.sin(math.radians(-40 + f * 22)) - 10
                    _blob(img, (fx, fy), (22, 9), -40 + f * 22, c)
        if i % 3 == 0:
            img = np.asarray(cv2.GaussianBlur(img, (0, 0), 1.6), dtype=np.uint8)  # motion softness
        img = np.clip(
            img.astype(np.int16) + rng.normal(0, 3, img.shape).astype(np.int16), 0, 255
        ).astype(np.uint8)
        frames.append(img)
    return frames


def write_video(frames: list[Image], path: str, fps: float = 10.0) -> str:
    """Frames to an MJPG .avi (readable by OpenCV everywhere, no extra codecs)."""
    h, w = frames[0].shape[:2]
    fourcc = cv2.VideoWriter.fourcc(*"MJPG")
    vw = cv2.VideoWriter(path, fourcc, fps, (w, h))
    for f in frames:
        vw.write(f)
    vw.release()
    return path


def overlay_marker_video(
    frames: list[Image],
    marker_id: int,
    *,
    from_s: float,
    fps: float = 10.0,
    side_px: float = 90.0,
    seed: int = 0,
) -> list[Image]:
    """``frames`` with a tag held in view from ``from_s`` on (slight hand shake and rotation),
    pasted on top of the scene. Frames before ``from_s`` are unchanged. SYNTHETIC."""
    rng = np.random.default_rng(seed)
    out = []
    for i, f in enumerate(frames):
        img = f.copy()
        if i / fps >= from_s:
            h, w = img.shape[:2]
            m = MarkerPlacement(
                marker_id,
                (w * 0.62 + rng.normal(0, 3), h * 0.5 + rng.normal(0, 3)),
                side_px,
                rotation_deg=10 + rng.normal(0, 3),
                tilt_deg=12 + rng.normal(0, 3),
            )
            paste_marker(img, m)
        out.append(img)
    return out
