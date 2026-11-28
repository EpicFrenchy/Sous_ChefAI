"""Printable ArUco markers (DICT_4X4_50) for the container registry, as a PDF.

    cd backend && uv run python ../scripts/make_markers.py [--size-mm 50] [--out markers.pdf] [--ids 1 2 3]

Each marker gets a white quiet zone (2 cells wide), a dashed cut line, and a label with its id,
contents and printed size. Print at 100% ("actual size", not "fit to page") and check the size
with a ruler: the printed side length is what detection distance depends on (docs/markers.md).
"""

from __future__ import annotations

import argparse
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from app.vision.markers import DEFAULT_REGISTRY, DICTIONARY_NAME, ContainerRegistry, marker_image

DPI = 300
A4_MM = (210.0, 297.0)
MARGIN_MM = 12.0
QUIET_CELLS = 2  # white border, in marker cells (a 4x4 marker is 6 cells wide with its border)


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
    d.text((quiet, ty + mm(5)), f"{DICTIONARY_NAME} · {size_mm:g} mm · keep the white border",
           fill=90, font=small)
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
                (margin, mm(4)), f"Sous Chef container markers · print at 100% · {size_mm:g} mm",
                fill=60, font=ImageFont.load_default(size=mm(3)),
            )
            out.append(page)
            x, y, row_h = margin, margin, 0
        page.paste(t, (x, y))
        x += t.width + gap
        row_h = max(row_h, t.height)
    return out


def main(argv: list[str] | None = None) -> Path:
    """Write the PDF; returns its path."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--size-mm", type=float, default=50.0, help="printed marker side (default 50)")
    ap.add_argument("--out", type=Path, default=Path("markers.pdf"))
    ap.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY)
    ap.add_argument("--ids", type=int, nargs="*", help="only these marker ids")
    args = ap.parse_args(argv)
    if not 15 <= args.size_mm <= 150:
        raise SystemExit("--size-mm must be between 15 and 150")
    reg = ContainerRegistry.from_file(args.registry)
    items = [
        (c.marker_id, c.label) for c in sorted(reg.containers.values(), key=lambda c: c.marker_id)
        if not args.ids or c.marker_id in args.ids
    ]
    if args.ids:
        known = {i for i, _ in items}
        items += [(i, "(spare)") for i in args.ids if i not in known]
    ps = pages(items, args.size_mm)
    ps[0].save(args.out, "PDF", resolution=DPI, save_all=True, append_images=ps[1:])
    print(f"wrote {args.out} ({len(items)} markers, {len(ps)} page(s), {args.size_mm:g} mm)")
    return args.out


if __name__ == "__main__":
    main()
