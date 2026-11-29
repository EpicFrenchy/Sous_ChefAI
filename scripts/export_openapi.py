"""Write the backend's OpenAPI schema to frontend/src/app/api/openapi.json (typed API client).

    make api-types   # this script, then openapi-typescript -> schema.d.ts
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "frontend" / "src" / "app" / "api" / "openapi.json"


def schema() -> dict[str, object]:
    """The OpenAPI document of a fresh app (temporary database)."""
    from app.api.main import create_app
    from app.config import Settings

    with tempfile.TemporaryDirectory() as d:
        app = create_app(serve_frontend=False, settings=Settings(
            database_url=f"sqlite:///{d}/o.db", seed=False, jwt_secret="x" * 40))
        return dict(app.openapi())


def main() -> None:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(schema(), indent=1, sort_keys=True) + "\n")
    print(f"wrote {OUT}")


if __name__ == "__main__":
    os.environ.setdefault("SEED_DB", "0")
    sys.exit(main())
