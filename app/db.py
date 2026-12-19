"""asyncpg connection pool.

asyncpg is used directly (no ORM) because it is the fastest Postgres driver
for Python, and most read endpoints return JSON that Postgres has already
built, so the response body goes from the socket to the client untouched.
"""

from collections.abc import AsyncIterator

import asyncpg
import orjson

from .config import get_settings

_pool: asyncpg.Pool | None = None


async def _init_connection(conn: asyncpg.Connection) -> None:
    # jsonb parameters/results as Python objects; plain json stays as text so
    # pre-built documents pass straight through to the response.
    await conn.set_type_codec(
        "jsonb",
        encoder=lambda v: orjson.dumps(v).decode(),
        decoder=orjson.loads,
        schema="pg_catalog",
    )


async def open_pool() -> asyncpg.Pool:
    global _pool
    s = get_settings()
    _pool = await asyncpg.create_pool(
        dsn=s.database_url,
        min_size=s.db_pool_min,
        max_size=s.db_pool_max,
        statement_cache_size=s.db_statement_cache_size,
        command_timeout=s.db_command_timeout,
        init=_init_connection,
        server_settings={"application_name": "frosty-api", "jit": "off"},
    )
    return _pool


async def close_pool() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


def pool() -> asyncpg.Pool:
    if _pool is None:
        raise RuntimeError("Database pool is not open")
    return _pool


async def get_conn() -> AsyncIterator[asyncpg.Connection]:
    """Request-scoped connection. FastAPI caches it per request, so the auth
    dependency and the endpoint share one connection."""
    async with pool().acquire() as conn:
        yield conn
