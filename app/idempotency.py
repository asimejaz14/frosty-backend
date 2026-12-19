"""Idempotency-Key support for POST endpoints that must not run twice on a
double tap or a network retry (create order, add item, checkout).

The key row is inserted inside the request's transaction. A concurrent
duplicate blocks on the primary key until the first request commits, then
replays its stored response. If the first request fails, its key row rolls
back with it, so a retry runs normally.
"""

import asyncpg
from fastapi import Request

from .deps import Actor
from .errors import ApiError, bad_request

HEADER = "idempotency-key"


def key_of(request: Request) -> str | None:
    key = request.headers.get(HEADER)
    if key is None:
        return None
    key = key.strip()
    if not key or len(key) > 200:
        raise bad_request("Idempotency-Key must be 1 to 200 characters")
    return key


async def begin(conn: asyncpg.Connection, actor: Actor, key: str | None, endpoint: str) -> tuple[int, str] | None:
    """Claim the key. Returns (status, body) to replay when it was already used."""
    if key is None:
        return None
    claimed = await conn.fetchval(
        """
        INSERT INTO idempotency_keys (staff_id, key, endpoint) VALUES ($1, $2, $3)
        ON CONFLICT DO NOTHING RETURNING true
        """,
        actor.id,
        key,
        endpoint,
    )
    if claimed:
        return None
    row = await conn.fetchrow(
        "SELECT endpoint, status, response FROM idempotency_keys WHERE staff_id = $1 AND key = $2",
        actor.id,
        key,
    )
    if row["endpoint"] != endpoint:
        raise bad_request("This Idempotency-Key was already used for a different request", "IDEMPOTENCY_MISMATCH")
    if row["status"] is None:
        raise ApiError(409, "The same request is still being processed", "IDEMPOTENCY_IN_PROGRESS")
    return row["status"], row["response"]


async def finish(conn: asyncpg.Connection, actor: Actor, key: str | None, status: int, body: str) -> None:
    if key is None:
        return
    await conn.execute(
        "UPDATE idempotency_keys SET status = $3, response = $4 WHERE staff_id = $1 AND key = $2",
        actor.id,
        key,
        status,
        body,
    )
