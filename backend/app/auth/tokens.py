"""Access tokens (JWT, HS256, short-lived) and refresh tokens (random, stored as SHA-256)."""

from __future__ import annotations

import hashlib
import secrets
from datetime import UTC, datetime, timedelta

import jwt

ALGORITHM = "HS256"


def make_access(user_id: str, secret: str, ttl_s: int, now: datetime | None = None) -> str:
    """A signed access token for ``user_id``."""
    now = now or datetime.now(UTC)
    payload = {
        "sub": user_id,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=ttl_s)).timestamp()),
        "typ": "access",
    }
    return jwt.encode(payload, secret, algorithm=ALGORITHM)


def read_access(token: str, secret: str) -> str | None:
    """The user id in a valid, unexpired access token, else None."""
    try:
        data = jwt.decode(
            token, secret, algorithms=[ALGORITHM], options={"require": ["exp", "sub"]}
        )
    except jwt.PyJWTError:
        return None
    if data.get("typ") != "access":
        return None
    sub = data.get("sub")
    return sub if isinstance(sub, str) else None


def new_refresh() -> tuple[str, str]:
    """(token for the cookie, hash for the database)."""
    tok = secrets.token_urlsafe(32)
    return tok, hash_token(tok)


def hash_token(token: str) -> str:
    """SHA-256 hex of a refresh token."""
    return hashlib.sha256(token.encode()).hexdigest()
