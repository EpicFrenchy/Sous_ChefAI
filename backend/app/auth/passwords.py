"""Password hashing with argon2id (argon2-cffi defaults: RFC 9106 low-memory profile)."""

from __future__ import annotations

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

_ph = PasswordHasher()
MIN_LENGTH = 10
#: Compared against when the email is unknown, so login timing doesn't reveal accounts.
DUMMY_HASH = _ph.hash("not-a-real-password-placeholder")


def hash_password(password: str) -> str:
    """An argon2id hash."""
    return _ph.hash(password)


def verify_password(stored: str, password: str) -> bool:
    """Constant-time verification; False on mismatch or a malformed hash."""
    try:
        return _ph.verify(stored, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def password_problem(password: str, email: str) -> str | None:
    """Why a password is unacceptable, or None."""
    if len(password) < MIN_LENGTH:
        return f"Use at least {MIN_LENGTH} characters."
    if len(password) > 256:
        return "That password is too long."
    if password.lower() == email.lower():
        return "Don't use your email address as the password."
    return None
