"""``python -m app.scenarios [paths...] [-v]``: run scenario files or directories."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from app.scenarios.runner import format_trace, run_scenario


def main(argv: list[str] | None = None) -> int:
    """Run scenarios; exit 1 if any fail."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("paths", nargs="+", type=Path)
    ap.add_argument("-v", "--verbose", action="store_true", help="print the full trace")
    args = ap.parse_args(argv)
    files: list[Path] = []
    for p in args.paths:
        files.extend(sorted(p.glob("*.yaml")) if p.is_dir() else [p])
    failed = 0
    for f in files:
        res = run_scenario(f)
        print(f"{'PASS' if res.passed else 'FAIL'}  {res.name}")
        for msg in res.failures:
            print(f"      - {msg}")
        if args.verbose or not res.passed:
            print(format_trace(res))
        failed += not res.passed
    print(f"\n{len(files) - failed}/{len(files)} scenarios passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
