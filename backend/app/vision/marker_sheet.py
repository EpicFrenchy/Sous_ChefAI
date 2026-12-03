"""Printable ArUco marker sheets (A4 PDF): one tile per marker, quiet zone, cut line, label.

Used by ``scripts/make_markers.py`` and ``GET /api/markers.pdf``. Print at 100% ("actual size")
and check the printed side with a ruler: detection distance depends on it (docs/markers.md).
"""

from __future__ import annotations

import io

from PIL import Image, ImageDraw, ImageFont

from app.config import APP_NAME
from app.vision.markers import DICTIONARY_NAME, marker_image

DPI = 300
A4_MM = (210.0, 297.0)
MARGIN_MM = 12.0
QUIET_CELLS = 2  # white border, in marker cells (a 4x4 marker is 6 cells wide with its border)
#: Smallest printed side we allow: below ~4 cm a tag held at arm's length from a 640 px camera
#: decodes unreliably (docs/marker_sweep.md).
MIN_SIZE_MM = 40.0
MAX_SIZE_MM = 150.0


def mm(v: float) -> int:
    """Millimetres to pixels at DPI."""
    return round(v / 25.4 * DPI)


def tile(marker_id: int, label: str, size_mm: float) -> Image.Image:
    """One marker with quiet zone, cut line and label."""
    side = mm(size_mm)
    cell = side / 6
    quiet = round(cell * QUIET_CELLS)
    font = ImageFont.load_default(size=max(18, mm(3.2)))
    small = ImageFont.load_default(size=max(14, mm(2.4)))
    text_h = mm(11)
    w, h = side + 2 * quiet, side + 2 * quiet + text_h
    img = Image.new("L", (w, h), 255)
    m = Image.fromarray(marker_image(marker_id, 600)).resize((side, side), Image.Resampling.NEAREST)
    img.paste(m, (quiet, quiet))
    d = ImageDraw.Draw(img)
    for x in range(0, w, 24):  # dashed cut line around the tile
        d.line([(x, 0), (min(x + 12, w - 1), 0)], fill=170, width=2)
        d.line([(x, h - 1), (min(x + 12, w - 1), h - 1)], fill=170, width=2)
    for y in range(0, h, 24):
        d.line([(0, y), (0, min(y + 12, h - 1))], fill=170, width=2)
        d.line([(w - 1, y), (w - 1, min(y + 12, h - 1))], fill=170, width=2)
    ty = side + 2 * quiet + mm(0.5)
    d.text((quiet, ty), f"#{marker_id}  {label}", fill=0, font=font)
    d.text(
        (quiet, ty + mm(5)),
        f"{DICTIONARY_NAME} · {size_mm:g} mm · keep the white border",
        fill=90,
        font=small,
    )
    return img


def pages(items: list[tuple[int, str]], size_mm: float) -> list[Image.Image]:
    """Lay tiles out on A4 pages."""
    pw, ph = mm(A4_MM[0]), mm(A4_MM[1])
    margin, gap = mm(MARGIN_MM), mm(6)
    tiles = [tile(i, label, size_mm) for i, label in items]
    out: list[Image.Image] = []
    page: Image.Image | None = None
    x = y = row_h = 0
    for t in tiles:
        if page is None or x + t.width > pw - margin:
            x = margin
            y += row_h + gap if page is not None else 0
            row_h = 0
        if page is None or y + t.height > ph - margin:
            page = Image.new("L", (pw, ph), 255)
            ImageDraw.Draw(page).text(
                (margin, mm(4)),
                f"{APP_NAME} container tags · print at 100% on matte paper · {size_mm:g} mm · "
                "keep the white border",
                fill=60,
                font=ImageFont.load_default(size=mm(3)),
            )
            out.append(page)
            x, y, row_h = margin, margin, 0
        page.paste(t, (x, y))
        x += t.width + gap
        row_h = max(row_h, t.height)
    return out


def pdf_bytes(items: list[tuple[int, str]], size_mm: float) -> bytes:
    """The sheets as one PDF."""
    ps = pages(items, size_mm)
    buf = io.BytesIO()
    ps[0].save(buf, "PDF", resolution=DPI, save_all=True, append_images=ps[1:])
    return buf.getvalue()
