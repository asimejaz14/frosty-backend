import asyncpg
from fastapi import APIRouter, Response

from ..audit import AuditBatch
from ..deps import Conn, CurrentActor
from ..errors import bad_request, conflict, not_found
from ..ids import new_id
from ..responses import RawJSON
from ..schemas import ResetPasswordIn, StaffCreateIn, StaffUpdateIn
from ..security import check_new_password, hash_password
from ..sqljson import STAFF, array
from ..text import USERNAME_RE, clean, initials_of

router = APIRouter(prefix="/staff", tags=["staff"])

USERNAME_RULE = "Username needs 3 to 64 lowercase letters, numbers, dots, dashes, or an email address"


def _username(raw: str) -> str:
    u = raw.strip().lower()
    if not USERNAME_RE.match(u):
        raise bad_request(USERNAME_RULE, fields={"username": USERNAME_RULE})
    return u


def _name(raw: str) -> str:
    n = clean(raw)
    if not n:
        raise bad_request("Name is required", fields={"name": "Required"})
    return n


def _taken(username: str):
    return conflict(f'Username "{username}" is already taken', "USERNAME_TAKEN")


@router.get("", summary="List staff accounts (active first, then by name)")
async def list_staff(_: CurrentActor, conn: Conn):
    return RawJSON(
        await conn.fetchval(
            f"SELECT {array(STAFF + ' ORDER BY s.active DESC, s.name')} FROM staff s"
        )
    )


@router.post("", status_code=201, summary="Create a staff account")
async def create_staff(body: StaffCreateIn, actor: CurrentActor, conn: Conn):
    name = _name(body.name)
    username = _username(body.username)
    check_new_password(body.password)
    pw_hash = await hash_password(body.password)
    staff_id = new_id("stf")
    try:
        async with conn.transaction():
            doc = await conn.fetchval(
                f"""
                INSERT INTO staff AS s (id, name, initials, username, password_hash)
                VALUES ($1, $2, $3, $4, $5) RETURNING {STAFF}
                """,
                staff_id,
                name,
                initials_of(name),
                username,
                pw_hash,
            )
            audit = AuditBatch.of(actor)
            audit.add("staff.created", "staff", staff_id, name, next=username)
            await audit.flush(conn)
    except asyncpg.UniqueViolationError:
        raise _taken(username) from None
    return RawJSON(doc, status_code=201)


@router.patch("/{staff_id}", summary="Update name, username or active state")
async def update_staff(staff_id: str, body: StaffUpdateIn, actor: CurrentActor, conn: Conn):
    patch = body.model_dump(exclude_unset=True)
    try:
        async with conn.transaction():
            cur = await conn.fetchrow(
                "SELECT name, username, active FROM staff WHERE id = $1 FOR UPDATE", staff_id
            )
            if cur is None:
                raise not_found("Staff account not found")

            name, username, active = cur["name"], cur["username"], cur["active"]
            changes: list[str] = []
            if patch.get("name") is not None:
                new_name = _name(patch["name"])
                if new_name != name:
                    changes.append(f"name: {name} to {new_name}")
                    name = new_name
            if patch.get("username") is not None:
                new_username = _username(patch["username"])
                if new_username != username:
                    changes.append(f"username: {username} to {new_username}")
                    username = new_username
            if patch.get("active") is not None and patch["active"] != active:
                if not patch["active"] and staff_id == actor.id:
                    raise conflict("You cannot deactivate your own account", "SELF_DEACTIVATE")
                active = patch["active"]
                changes.append("reactivated" if active else "deactivated")

            if changes:
                doc = await conn.fetchval(
                    f"""
                    UPDATE staff s SET name = $2, initials = $3, username = $4, active = $5
                    WHERE id = $1 RETURNING {STAFF}
                    """,
                    staff_id,
                    name,
                    initials_of(name),
                    username,
                    active,
                )
                if not active:
                    await conn.execute(
                        "UPDATE auth_sessions SET revoked_at = now() WHERE staff_id = $1 AND revoked_at IS NULL",
                        staff_id,
                    )
                audit = AuditBatch.of(actor)
                audit.add("staff.updated", "staff", staff_id, name, details="; ".join(changes))
                await audit.flush(conn)
            else:
                doc = await conn.fetchval(f"SELECT {STAFF} FROM staff s WHERE s.id = $1", staff_id)
    except asyncpg.UniqueViolationError:
        raise _taken(username) from None
    return RawJSON(doc)


@router.post("/{staff_id}/reset-password", status_code=204, summary="Set a new password for someone")
async def reset_password(staff_id: str, body: ResetPasswordIn, actor: CurrentActor, conn: Conn):
    check_new_password(body.password)
    pw_hash = await hash_password(body.password)
    async with conn.transaction():
        name = await conn.fetchval(
            "UPDATE staff SET password_hash = $2 WHERE id = $1 RETURNING name", staff_id, pw_hash
        )
        if name is None:
            raise not_found("Staff account not found")
        await conn.execute(
            "UPDATE auth_sessions SET revoked_at = now() WHERE staff_id = $1 AND revoked_at IS NULL", staff_id
        )
        audit = AuditBatch.of(actor)
        audit.add("staff.password_reset", "staff", staff_id, name)
        await audit.flush(conn)
    return Response(status_code=204)
