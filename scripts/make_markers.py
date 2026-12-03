"""Older name for ``tools/make_tags.py`` (printable ArUco container tags); same options."""

from __future__ import annotations

import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "make_tags", Path(__file__).resolve().parents[1] / "tools" / "make_tags.py"
)
assert _spec and _spec.loader
_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_mod)
main = _mod.main
pages = _mod.pages

if __name__ == "__main__":
    main()
