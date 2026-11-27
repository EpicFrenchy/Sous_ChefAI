"""Export JSON Schemas for Recipe, Event and Action into docs/schemas/.

Run with ``make schemas``. ``tests/unit/test_schemas.py`` fails if the committed files are stale.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.domain.actions import ACTION_ADAPTER  # noqa: E402
from app.domain.events import EVENT_ADAPTER  # noqa: E402
from app.domain.recipe import Recipe  # noqa: E402

SCHEMA_DIR = ROOT / "docs" / "schemas"


def render() -> dict[str, str]:
    """Return {file name: schema JSON text}."""
    schemas = {
        "recipe.schema.json": Recipe.model_json_schema(),
        "event.schema.json": EVENT_ADAPTER.json_schema(),
        "action.schema.json": ACTION_ADAPTER.json_schema(),
    }
    return {name: json.dumps(s, indent=2, sort_keys=True) + "\n" for name, s in schemas.items()}


def main() -> None:
    """Write the schema files."""
    SCHEMA_DIR.mkdir(parents=True, exist_ok=True)
    for name, text in render().items():
        (SCHEMA_DIR / name).write_text(text)
        print(f"wrote docs/schemas/{name}")


if __name__ == "__main__":
    main()
