"""Printable ArUco container tags (DICT_4X4_50) as an A4 PDF.

    uv run --project backend python tools/make_tags.py                 # every registered container
    uv run --project backend python tools/make_tags.py --ids 1 2 7 --size-mm 50 --out tags.pdf
    uv run --project backend python tools/make_tags.py --label 7=sugar --label 8="brown sugar"

Each tag has a white border (two marker cells wide, do not trim it), a dashed cut line, and a
label with its number and contents. Rules that matter for detection:

- print at 100% ("actual size", never "fit to page") and check the side with a ruler;
- at least 40 mm per side (smaller is refused); 50 mm is recommended;
- matte paper: glossy paper reflects the kitchen lights and hides the pattern.

The same sheets are available in the app: Settings -> Containers -> Print tags
(``GET /api/markers.pdf``). Register which tag is on which container there.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from app.vision.marker_sheet import DPI, MAX_SIZE_MM, MIN_SIZE_MM, pages  # noqa: E402
from app.vision.markers import (  # noqa: E402
    DEFAULT_REGISTRY,
    MAX_MARKER_ID,
    ContainerRegistry,
)


def _label(text: str) -> tuple[int, str]:
    mid, _, name = text.partition("=")
    if not name.strip():
        raise argparse.ArgumentTypeError("use ID=contents, e.g. 7=sugar")
    return int(mid), name.strip()


def tag_items(
    registry: ContainerRegistry, ids: list[int] | None, labels: list[tuple[int, str]]
) -> list[tuple[int, str]]:
    """(marker id, label) for the sheet: the registry (or just ``ids``), labels overriding."""
    names = {c.marker_id: c.label for c in registry.containers.values()}
    names.update(dict(labels))
    wanted = sorted(set(ids)) if ids else sorted(names)
    for i in wanted:
        if not 0 <= i <= MAX_MARKER_ID:
            raise SystemExit(f"marker ids go from 0 to {MAX_MARKER_ID} (got {i})")
    return [(i, names.get(i, "(spare)")) for i in wanted]


def main(argv: list[str] | None = None) -> Path:
    """Write the PDF; returns its path."""
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    ap.add_argument("--size-mm", type=float, default=50.0, help="printed side, mm (default 50)")
    ap.add_argument("--out", type=Path, default=Path("tags.pdf"))
    ap.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY)
    ap.add_argument("--ids", type=int, nargs="*", help="only these marker ids")
    ap.add_argument("--label", type=_label, action="append", default=[], help="ID=contents")
    args = ap.parse_args(argv)
    if not MIN_SIZE_MM <= args.size_mm <= MAX_SIZE_MM:
        raise SystemExit(
            f"--size-mm must be between {MIN_SIZE_MM:g} and {MAX_SIZE_MM:g}: smaller tags are "
            "not read reliably at arm's length"
        )
    items = tag_items(ContainerRegistry.from_file(args.registry), args.ids, args.label)
    ps = pages(items, args.size_mm)
    ps[0].save(args.out, "PDF", resolution=DPI, save_all=True, append_images=ps[1:])
    print(
        f"wrote {args.out}: {len(items)} tag(s), {len(ps)} page(s), {args.size_mm:g} mm. "
        "Print at 100% on matte paper and keep the white border."
    )
    return args.out


if __name__ == "__main__":
    main()
