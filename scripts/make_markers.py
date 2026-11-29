"""Printable ArUco markers (DICT_4X4_50) for the container registry, as a PDF.

    cd backend && uv run python ../scripts/make_markers.py [--size-mm 50] [--out markers.pdf] [--ids 1 2 3]

Each marker gets a white quiet zone (2 cells wide), a dashed cut line, and a label with its id,
contents and printed size. Print at 100% ("actual size", not "fit to page") and check the size
with a ruler: the printed side length is what detection distance depends on (docs/markers.md).
"""

from __future__ import annotations

import argparse
from pathlib import Path

from app.vision.marker_sheet import DPI, pages
from app.vision.markers import DEFAULT_REGISTRY, ContainerRegistry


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
        (c.marker_id, c.label)
        for c in sorted(reg.containers.values(), key=lambda c: c.marker_id)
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
