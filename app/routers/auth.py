from datetime import datetime

import orjson
from fastapi import APIRouter, Request, Response

from ..audit import AuditBatch
from ..config import get_settings
from ..deps import Conn, CurrentActor
from ..errors import ApiError, bad_request, unauthorized
from ..ids import new_id
from ..ratelimit import SlidingWindow, client_ip
from ..responses import JSON, RawJSON
from ..schemas import ChangePasswordIn, LoginIn, RefreshIn
from ..security import (
    TokenPair,
    check_new_password,
    decode_token,
    hash_password,
    issue_tokens,
    needs_rehash,
    verify_password,
)
from ..sqljson import STAFF

router = APIRouter(prefix="/auth", tags=["auth"])

_settings = get_settings()
_ip_limiter = SlidingWindow(_settings.login_ip_max_attempts, _settings.login_ip_window_seconds)

BAD_CREDENTIALS = "Username or password is incorrect"
REFRESH_GRACE_SECONDS = 30


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _session_body(tokens: TokenPair, user_json: str) -> JSON:
    return JSON(
        {
            # `token` / `expiresAt` are the access token, as the frontend expects.
            "token": tokens.access_token,
            "expiresAt": _iso(tokens.access_expires_at),
            "tokenType": "Bearer",
            "refreshToken": tokens.refresh_token,
            "refreshExpiresAt": _iso(tokens.refresh_expires_at),
            "user": orjson.Fragment(user_json),
        }
    )


def _too_many(minutes: int) -> ApiError:
    return ApiError(
        429, f"Too many attempts. Try again in {minutes} minute{'s' if minutes != 1 else ''}.", "RATE_LIMITED"
    )


@router.post("/login", summary="Sign in")
async def login(body: LoginIn, request: Request, conn: Conn):
    s = _settings
    if not _ip_limiter.hit(client_ip(request)):
        raise _too_many(max(1, s.login_ip_window_seconds // 60))

    username = body.username.strip().lower()
    row = await conn.fetchrow(
        """
        SELECT st.id, st.name, st.password_hash, st.active,
               la.locked_until > now() AS locked,
               ceil(extract(epoch FROM la.locked_until - now()) / 60)::int AS lock_minutes
        FROM (SELECT $1::text AS u) q
        LEFT JOIN staff st ON st.username = q.u
        LEFT JOIN login_attempts la ON la.username = q.u
        """,
        username,
    )
    if row["locked"]:
        raise _too_many(max(1, row["lock_minutes"] or 1))

    if not await verify_password(row["password_hash"], body.password):
        await conn.execute(
            """
            INSERT INTO login_attempts AS la (username, failures) VALUES ($1, 1)
            ON CONFLICT (username) DO UPDATE SET
                failures = CASE WHEN la.failures + 1 >= $2 THEN 0 ELSE la.failures + 1 END,
                locked_until = CASE WHEN la.failures + 1 >= $2
                                    THEN now() + make_interval(secs => $3) ELSE la.locked_until END,
                updated_at = now()
            """,
            username,
            s.login_max_failures,
            float(s.login_lock_seconds),
        )
        raise ApiError(401, BAD_CREDENTIALS, "BAD_CREDENTIALS")

    if not row["active"]:
        raise ApiError(403, "This account is deactivated. Ask a colleague to reactivate it.", "ACCOUNT_DEACTIVATED")

    staff_id = row["id"]
    session_id = new_id("ses")
    tokens = issue_tokens(staff_id, session_id)
    new_hash = await hash_password(body.password) if needs_rehash(row["password_hash"]) else None

    async with conn.transaction():
        await conn.execute("DELETE FROM login_attempts WHERE username = $1", username)
        await conn.execute(
            """
            INSERT INTO auth_sessions (id, staff_id, refresh_jti, remember, expires_at, user_agent, ip)
            VALUES ($1, $2, $3, $4, $5, $6, $7)
            """,
            session_id,
            staff_id,
            tokens.refresh_jti,
            body.remember,
            tokens.refresh_expires_at,
            (request.headers.get("user-agent") or "")[:300] or None,
            client_ip(request),
        )
        user_json = await conn.fetchval(
            f"""
            UPDATE staff s SET last_sign_in_at = now(), password_hash = coalesce($2, password_hash)
            WHERE id = $1 RETURNING {STAFF}
            """,
            staff_id,
            new_hash,
        )
        audit = AuditBatch(staff_id, row["name"])
        audit.add(
            "auth.signed_in", "staff", staff_id, row["name"], details="Remembered device" if body.remember else None
        )
        await audit.flush(conn)

    return _session_body(tokens, user_json)


@router.post("/refresh", summary="Exchange a refresh token for a new token pair")
async def refresh(body: RefreshIn, conn: Conn):
    claims = decode_token(body.refreshToken, "refresh")
    if not claims or "jti" not in claims:
        raise unauthorized()

    reused = False
    async with conn.transaction():
        row = await conn.fetchrow(
            """
            SELECT s.refresh_jti, s.prev_refresh_jti, s.expires_at,
                   s.refreshed_at > now() - make_interval(secs => $3) AS in_grace
            FROM auth_sessions s JOIN staff st ON st.id = s.staff_id
            WHERE s.id = $1 AND s.staff_id = $2 AND s.revoked_at IS NULL
              AND s.expires_at > now() AND st.active
            FOR UPDATE OF s
            """,
            claims["sid"],
            claims["sub"],
            float(REFRESH_GRACE_SECONDS),
        )
        if row is None:
            raise unauthorized()

        jti = claims["jti"]
        if jti == row["refresh_jti"]:
            tokens = issue_tokens(claims["sub"], claims["sid"], row["expires_at"])
            await conn.execute(
                """
                UPDATE auth_sessions
                SET prev_refresh_jti = refresh_jti, refresh_jti = $2, refreshed_at = now()
                WHERE id = $1
                """,
                claims["sid"],
                tokens.refresh_jti,
            )
        elif jti == row["prev_refresh_jti"] and row["in_grace"]:
            # Another tab rotated a moment ago: hand back the current refresh token.
            tokens = issue_tokens(claims["sub"], claims["sid"], row["expires_at"], jti=row["refresh_jti"])
        else:
            # An old refresh token came back: assume it was stolen and end the session.
            await conn.execute("UPDATE auth_sessions SET revoked_at = now() WHERE id = $1", claims["sid"])
            reused = True

        if not reused:
            user_json = await conn.fetchval(f"SELECT {STAFF} FROM staff s WHERE s.id = $1", claims["sub"])

    if reused:
        raise unauthorized(code="REFRESH_REUSED")
    return _session_body(tokens, user_json)


@router.post("/logout", status_code=204, summary="Sign out (revokes this session)")
async def logout(actor: CurrentActor, conn: Conn):
    async with conn.transaction():
        await conn.execute(
            "UPDATE auth_sessions SET revoked_at = now() WHERE id = $1 AND revoked_at IS NULL", actor.session_id
        )
        audit = AuditBatch.of(actor)
        audit.add("auth.signed_out", "staff", actor.id, actor.name)
        await audit.flush(conn)
    return Response(status_code=204)


@router.get("/me", summary="The signed-in staff member")
async def me(actor: CurrentActor, conn: Conn):
    return RawJSON(await conn.fetchval(f"SELECT {STAFF} FROM staff s WHERE s.id = $1", actor.id))


@router.post("/change-password", status_code=204, summary="Change your own password")
async def change_password(body: ChangePasswordIn, actor: CurrentActor, conn: Conn):
    current_hash = await conn.fetchval("SELECT password_hash FROM staff WHERE id = $1", actor.id)
    if not await verify_password(current_hash, body.currentPassword):
        raise bad_request("Current password is incorrect", "BAD_PASSWORD", {"currentPassword": "Incorrect"})
    check_new_password(body.newPassword)
    if body.newPassword == body.currentPassword:
        raise bad_request("Choose a password different from the current one", "SAME_PASSWORD")
    new_hash = await hash_password(body.newPassword)
    async with conn.transaction():
        await conn.execute("UPDATE staff SET password_hash = $2 WHERE id = $1", actor.id, new_hash)
        audit = AuditBatch.of(actor)
        audit.add("auth.password_changed", "staff", actor.id, actor.name)
        await audit.flush(conn)
    return Response(status_code=204)

