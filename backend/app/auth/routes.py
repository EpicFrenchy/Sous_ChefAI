"""``/api/auth``: register, login, refresh, logout, me, delete account."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select, update

from app.auth.deps import (
    ACCESS_COOKIE,
    CSRF_COOKIE,
    DB,
    REFRESH_COOKIE,
    CurrentUser,
    check_csrf,
    get_settings,
    rate_limit_ip,
)
from app.auth.passwords import DUMMY_HASH, hash_password, password_problem, verify_password
from app.auth.tokens import hash_token, make_access, new_refresh
from app.db.models import AuditLog, RefreshToken, User, new_id

router = APIRouter(prefix="/api/auth", tags=["auth"])
limited = Depends(rate_limit_ip("auth", "auth_rate_per_min", 60))


class Credentials(BaseModel):
    """Sign-in form."""

    email: EmailStr
    password: str = Field(min_length=1, max_length=256)


class Registration(Credentials):
    """Sign-up form."""

    display_name: str = Field(default="", max_length=100)


class UserOut(BaseModel):
    """The signed-in user."""

    id: str
    email: str
    display_name: str
    is_admin: bool


def user_out(u: User) -> UserOut:
    """Serialize."""
    return UserOut(id=u.id, email=u.email, display_name=u.display_name, is_admin=u.is_admin)


def _issue(
    request: Request, response: Response, db: DB, user: User, family: str | None = None
) -> None:
    s = get_settings(request)
    access = make_access(user.id, s.jwt_secret, s.access_ttl_s)
    tok, tok_hash = new_refresh()
    db.add(
        RefreshToken(
            user_id=user.id,
            token_hash=tok_hash,
            family_id=family or new_id(),
            expires_at=datetime.now(UTC) + timedelta(seconds=s.refresh_ttl_s),
        )
    )
    sec = s.cookie_secure
    response.set_cookie(
        ACCESS_COOKIE,
        access,
        max_age=s.access_ttl_s,
        httponly=True,
        path="/",
        secure=sec,
        samesite="lax",
    )
    response.set_cookie(
        REFRESH_COOKIE,
        tok,
        max_age=s.refresh_ttl_s,
        httponly=True,
        path="/api/auth",
        secure=sec,
        samesite="lax",
    )
    response.set_cookie(
        CSRF_COOKIE,
        secrets.token_urlsafe(24),
        max_age=s.refresh_ttl_s,
        httponly=False,
        path="/",
        secure=sec,
        samesite="lax",
    )


def _clear(response: Response) -> None:
    response.delete_cookie(ACCESS_COOKIE, path="/")
    response.delete_cookie(REFRESH_COOKIE, path="/api/auth")
    response.delete_cookie(CSRF_COOKIE, path="/")


def _norm(email: str) -> str:
    return email.strip().lower()


@router.post("/register", status_code=201, dependencies=[limited])
def register(body: Registration, request: Request, response: Response, db: DB) -> UserOut:
    """Create an account and sign in."""
    email = _norm(body.email)
    if (p := password_problem(body.password, email)) is not None:
        raise HTTPException(422, p)
    if db.scalar(select(User).where(User.email == email)) is not None:
        raise HTTPException(409, "An account with that email already exists.")
    user = User(
        email=email,
        password_hash=hash_password(body.password),
        display_name=body.display_name.strip(),
        is_admin=email in get_settings(request).admin_emails,
    )
    db.add(user)
    db.flush()
    _issue(request, response, db, user)
    return user_out(user)


@router.post("/login", dependencies=[limited])
def login(body: Credentials, request: Request, response: Response, db: DB) -> UserOut:
    """Sign in."""
    user = db.scalar(select(User).where(User.email == _norm(body.email)))
    ok = verify_password(user.password_hash if user else DUMMY_HASH, body.password)
    if user is None or not ok:
        raise HTTPException(401, "That email and password don't match.")
    if user.email in get_settings(request).admin_emails and not user.is_admin:
        user.is_admin = True
    _issue(request, response, db, user)
    return user_out(user)


@router.post("/refresh", dependencies=[limited])
def refresh(request: Request, response: Response, db: DB) -> UserOut:
    """Rotate the refresh token. Reusing an old one revokes the whole family (theft signal)."""
    check_csrf(request)
    tok = request.cookies.get(REFRESH_COOKIE)
    row = db.scalar(select(RefreshToken).where(RefreshToken.token_hash == hash_token(tok or "")))
    now = datetime.now(UTC)
    if row is None:
        _clear(response)
        raise HTTPException(401, "Your session has ended. Sign in again.")
    expires = row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=UTC)
    if row.revoked_at is not None or expires <= now:
        db.execute(
            update(RefreshToken)
            .where(RefreshToken.family_id == row.family_id)
            .values(revoked_at=now)
        )
        db.commit()
        _clear(response)
        raise HTTPException(401, "Your session has ended. Sign in again.")
    row.revoked_at = now
    user = db.get(User, row.user_id)
    if user is None:
        raise HTTPException(401, "Your session has ended. Sign in again.")
    _issue(request, response, db, user, family=row.family_id)
    return user_out(user)


@router.post("/logout", status_code=204)
def logout(request: Request, response: Response, db: DB) -> Response:
    """Sign out: revoke the refresh token family and clear cookies."""
    tok = request.cookies.get(REFRESH_COOKIE)
    if tok:
        row = db.scalar(select(RefreshToken).where(RefreshToken.token_hash == hash_token(tok)))
        if row is not None:
            db.execute(
                update(RefreshToken)
                .where(RefreshToken.family_id == row.family_id)
                .values(revoked_at=datetime.now(UTC))
            )
    response.status_code = 204
    _clear(response)
    return response


@router.get("/me")
def me(user: CurrentUser) -> UserOut:
    """The signed-in user."""
    return user_out(user)


class DeleteAccount(BaseModel):
    """Confirmation for deleting an account."""

    password: str


@router.post("/delete-account", status_code=204)
def delete_account(
    body: DeleteAccount, request: Request, user: CurrentUser, response: Response, db: DB
) -> Response:
    """Delete the account and all personal data (shared recipes stay, unattributed)."""
    if not verify_password(user.password_hash, body.password):
        raise HTTPException(403, "That password is not right.")
    from app.api.routes.me_extra import delete_personal_files

    delete_personal_files(get_settings(request), user, db)
    db.add(AuditLog(actor_id=None, action="account_deleted", target_type="user", target_id=user.id))
    db.delete(user)
    response.status_code = 204
    _clear(response)
    return response
