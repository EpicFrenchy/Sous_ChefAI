"""FastAPI dependencies: database session, current user, CSRF, rate limits."""

from __future__ import annotations

import secrets
from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.auth.ratelimit import RateLimiter, client_ip
from app.auth.tokens import read_access
from app.config import Settings
from app.db.models import User

ACCESS_COOKIE = "access_token"
REFRESH_COOKIE = "refresh_token"
CSRF_COOKIE = "csrf_token"
CSRF_HEADER = "x-csrf-token"
UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}


def get_settings(request: Request) -> Settings:
    """The app's settings."""
    s: Settings = request.app.state.settings
    return s


def get_db(request: Request) -> Iterator[Session]:
    """A request-scoped session; committed on success."""
    with request.app.state.db_factory() as s:
        try:
            yield s
            s.commit()
        except Exception:
            s.rollback()
            raise


def get_limiter(request: Request) -> RateLimiter:
    """The app's rate limiter."""
    lim: RateLimiter = request.app.state.limiter
    return lim


DB = Annotated[Session, Depends(get_db)]


def current_user(request: Request, db: DB) -> User:
    """The signed-in user, from the access cookie (CSRF-checked) or a Bearer token."""
    settings = get_settings(request)
    auth = request.headers.get("authorization", "")
    token = None
    via_cookie = False
    if auth.lower().startswith("bearer "):
        token = auth[7:].strip()
    else:
        token = request.cookies.get(ACCESS_COOKIE)
        via_cookie = token is not None
    uid = read_access(token, settings.jwt_secret) if token else None
    if uid is None:
        raise HTTPException(401, "Sign in to continue.")
    if via_cookie and request.method in UNSAFE:
        check_csrf(request)
    user = db.get(User, uid)
    if user is None:
        raise HTTPException(401, "Sign in to continue.")
    return user


def check_csrf(request: Request) -> None:
    """Double-submit check: the header must echo the CSRF cookie."""
    cookie = request.cookies.get(CSRF_COOKIE)
    header = request.headers.get(CSRF_HEADER)
    if not cookie or not header or not secrets.compare_digest(cookie, header):
        raise HTTPException(403, "Missing or invalid CSRF token. Reload the page and try again.")


def require_admin(user: Annotated[User, Depends(current_user)]) -> User:
    """Admins only."""
    if not user.is_admin:
        raise HTTPException(403, "Admins only.")
    return user


CurrentUser = Annotated[User, Depends(current_user)]
AdminUser = Annotated[User, Depends(require_admin)]


def rate_limit_ip(bucket: str, limit_attr: str, window_s: float):  # type: ignore[no-untyped-def]
    """Dependency factory: limit by client IP using ``Settings.<limit_attr>``."""

    def dep(request: Request) -> None:
        settings = get_settings(request)
        get_limiter(request).hit(
            bucket, client_ip(request), int(getattr(settings, limit_attr)), window_s
        )

    return dep
