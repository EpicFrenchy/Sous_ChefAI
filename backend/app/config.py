"""Application settings from the environment (one place; read once at app creation)."""

from __future__ import annotations

import json
import os
import secrets
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

#: The product name (UI, PWA manifest, API title). Single source: ``config/app.json``, which the
#: frontend build also reads. Placeholder until it is decided.
APP_CONFIG: dict[str, str] = json.loads((REPO_ROOT / "config" / "app.json").read_text())
APP_NAME: str = APP_CONFIG["name"]


def _csv(value: str) -> list[str]:
    return [v.strip() for v in value.split(",") if v.strip()]


@dataclass(frozen=True)
class Settings:
    """Runtime configuration. Every field has a safe development default."""

    database_url: str = f"sqlite:///{REPO_ROOT / 'data' / 'app.db'}"
    #: HS256 signing key for access tokens. Generated per process if unset (dev only:
    #: tokens then die with the process). Set ``JWT_SECRET`` in production.
    jwt_secret: str = field(default_factory=lambda: secrets.token_urlsafe(48))
    access_ttl_s: int = 15 * 60
    refresh_ttl_s: int = 30 * 24 * 3600
    #: Secure cookies (HTTPS only). Off only for plain-http local development and tests.
    cookie_secure: bool = True
    cors_origins: tuple[str, ...] = ("http://localhost:5173", "http://127.0.0.1:5173")
    auth_rate_per_min: int = 10
    import_rate_per_hour: int = 20
    report_rate_per_hour: int = 10
    seed: bool = True
    #: Accounts with these emails are admins (moderation). Comma-separated ``ADMIN_EMAILS``.
    admin_emails: tuple[str, ...] = ()
    #: TEST/DEV ONLY: let link imports reach private/loopback addresses (local fixture pages).
    #: Never enable in production: it disables the SSRF address check.
    import_allow_private: bool = False
    session_log_dir: Path = REPO_ROOT / "data" / "session_logs"
    upload_dir: Path = REPO_ROOT / "data" / "uploads"

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Settings:
        """Read ``DATABASE_URL``, ``JWT_SECRET``, ``COOKIE_SECURE``, ``CORS_ORIGINS`` etc."""
        e = dict(os.environ if env is None else env)
        base = cls()
        kw: dict[str, object] = {}
        if e.get("DATABASE_URL"):
            kw["database_url"] = e["DATABASE_URL"]
        if e.get("JWT_SECRET"):
            kw["jwt_secret"] = e["JWT_SECRET"]
        if "COOKIE_SECURE" in e:
            kw["cookie_secure"] = e["COOKIE_SECURE"].lower() in ("1", "true", "yes")
        if e.get("CORS_ORIGINS"):
            kw["cors_origins"] = tuple(_csv(e["CORS_ORIGINS"]))
        if e.get("ADMIN_EMAILS"):
            kw["admin_emails"] = tuple(x.lower() for x in _csv(e["ADMIN_EMAILS"]))
        if "SEED_DB" in e:
            kw["seed"] = e["SEED_DB"].lower() in ("1", "true", "yes")
        if "IMPORT_ALLOW_PRIVATE" in e:
            kw["import_allow_private"] = e["IMPORT_ALLOW_PRIVATE"].lower() in ("1", "true", "yes")
        if e.get("SESSION_LOG_DIR"):
            kw["session_log_dir"] = Path(e["SESSION_LOG_DIR"])
        if e.get("UPLOAD_DIR"):
            kw["upload_dir"] = Path(e["UPLOAD_DIR"])
        for name, key in (
            ("auth_rate_per_min", "AUTH_RATE_PER_MIN"),
            ("import_rate_per_hour", "IMPORT_RATE_PER_HOUR"),
        ):
            if e.get(key):
                kw[name] = int(e[key])
        from dataclasses import replace

        return replace(base, **kw)  # type: ignore[arg-type]
