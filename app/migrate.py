"""Minimal forward-only SQL migrations.

Files in /migrations named NNNN_description.sql run once each, in order,
inside a transaction, and are recorded in schema_migrations.

    python -m app.migrate
"""

import asyncio
import sys
from pathlib import Path

import asyncpg

from .config import get_settings

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"
_LOCK_ID = 7_352_118  # advisory lock so two deploys never migrate at once


async def migrate(dsn: str | None = None, verbose: bool = True) -> list[str]:
    conn = await asyncpg.connect(dsn or get_settings().database_url, statement_cache_size=0)
    applied_now: list[str] = []
    try:
        await conn.execute("SELECT pg_advisory_lock($1)", _LOCK_ID)
        await conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            " version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        done = {r["version"] for r in await conn.fetch("SELECT version FROM schema_migrations")}
        for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
            version = path.stem
            if version in done:
                continue
            async with conn.transaction():
                await conn.execute(path.read_text(encoding="utf-8"))
                await conn.execute("INSERT INTO schema_migrations (version) VALUES ($1)", version)
            applied_now.append(version)
            if verbose:
                print(f"applied {version}")
        if verbose and not applied_now:
            print("database is up to date")
    finally:
        await conn.execute("SELECT pg_advisory_unlock($1)", _LOCK_ID)
        await conn.close()
    return applied_now


if __name__ == "__main__":
    asyncio.run(migrate(sys.argv[1] if len(sys.argv) > 1 else None))
