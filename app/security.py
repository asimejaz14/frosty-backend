"""Passwords (argon2id) and JWTs (access + rotating refresh)."""

import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import anyio.to_thread
import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from .config import get_settings
from .errors import bad_request

_hasher = PasswordHasher()  # argon2id, library defaults (RFC 9106 low-memory profile)
# Verified against when the username does not exist, so a miss costs the same
# time as a wrong password and usernames cannot be discovered by timing.
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe(16))

MIN_PASSWORD = 8


def check_new_password(pw: str | None) -> None:
    if not pw or len(pw) < MIN_PASSWORD:
        raise bad_request(f"Password must be at least {MIN_PASSWORD} characters", "WEAK_PASSWORD")


async def hash_password(password: str) -> str:
    return await anyio.to_thread.run_sync(_hasher.hash, password)


def _verify(hash_: str | None, password: str) -> bool:
    try:
        return _hasher.verify(hash_ or _DUMMY_HASH, password) and hash_ is not None
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


async def verify_password(hash_: str | None, password: str) -> bool:
    """CPU-bound; runs off the event loop so other requests keep flowing."""
    return await anyio.to_thread.run_sync(_verify, hash_, password)


def needs_rehash(hash_: str) -> bool:
    return _hasher.check_needs_rehash(hash_)


# ---------------------------------------------------------------- JWT


@dataclass(slots=True)
class TokenPair:
    access_token: str
    access_expires_at: datetime
    refresh_token: str
    refresh_expires_at: datetime
    refresh_jti: str


def new_jti() -> str:
    return secrets.token_urlsafe(18)


def issue_tokens(
    staff_id: str,
    session_id: str,
    refresh_expires_at: datetime | None = None,
    jti: str | None = None,
) -> TokenPair:
    """New access + refresh pair. The refresh token keeps the session's fixed
    30-day expiry when rotated, so refreshing never extends a session.
    Passing `jti` re-signs the session's current refresh token instead of
    rotating it."""
    s = get_settings()
    now = datetime.now(UTC)
    access_exp = now + timedelta(seconds=s.access_token_ttl_seconds)
    refresh_exp = refresh_expires_at or now + timedelta(seconds=s.refresh_token_ttl_seconds)
    # An access token never outlives its session.
    access_exp = min(access_exp, refresh_exp)
    jti = jti or new_jti()
    base = {"iss": s.jwt_issuer, "sub": staff_id, "sid": session_id, "iat": int(now.timestamp())}
    access = jwt.encode(
        {**base, "typ": "access", "exp": int(access_exp.timestamp())}, s.jwt_secret, algorithm=s.jwt_algorithm
    )
    refresh = jwt.encode(
        {**base, "typ": "refresh", "jti": jti, "exp": int(refresh_exp.timestamp())},
        s.jwt_secret,
        algorithm=s.jwt_algorithm,
    )
    return TokenPair(access, access_exp, refresh, refresh_exp, jti)


def decode_token(token: str, expected_type: str) -> dict | None:
    s = get_settings()
    try:
        claims = jwt.decode(
            token,
            s.jwt_secret,
            algorithms=[s.jwt_algorithm],
            issuer=s.jwt_issuer,
            options={"require": ["exp", "sub", "sid", "typ"]},
        )
    except jwt.PyJWTError:
        return None
    if claims.get("typ") != expected_type:
        return None
    return claims
