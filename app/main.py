"""Frosty Terrace POS API.

    uvicorn app.main:app --reload            # development
    uvicorn app.main:app --workers 4         # production (see README)
"""

import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware

from . import errors
from .config import get_settings
from .db import close_pool, open_pool, pool
from .responses import JSON
from .routers import audit, auth, customers, exports, menu, orders, reports, settings, staff

log = logging.getLogger("frosty")
CLEANUP_INTERVAL_SECONDS = 3600


async def _cleanup_loop() -> None:
    """Hourly housekeeping: expired sessions, stale throttling rows, old idempotency keys."""
    while True:
        await asyncio.sleep(CLEANUP_INTERVAL_SECONDS)
        try:
            async with pool().acquire() as conn:
                await conn.execute(
                    "DELETE FROM auth_sessions WHERE expires_at < now() - interval '7 days'"
                    " OR revoked_at < now() - interval '7 days'"
                )
                await conn.execute("DELETE FROM login_attempts WHERE updated_at < now() - interval '1 day'")
                await conn.execute("DELETE FROM idempotency_keys WHERE created_at < now() - interval '1 day'")
        except Exception:  # never let housekeeping take the API down
            log.exception("cleanup failed")


@asynccontextmanager
async def lifespan(_: FastAPI):
    await open_pool()
    task = asyncio.create_task(_cleanup_loop())
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        await close_pool()


def create_app() -> FastAPI:
    s = get_settings()
    app = FastAPI(
        title="Frosty Terrace POS API",
        version="1.0.0",
        lifespan=lifespan,
        default_response_class=JSON,
        docs_url=f"{s.api_prefix}/docs" if s.docs_enabled else None,
        redoc_url=None,
        openapi_url=f"{s.api_prefix}/openapi.json" if s.docs_enabled else None,
    )
    errors.install(app)

    app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=5)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=s.cors_origin_list,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],
        expose_headers=["Content-Disposition"],  # export file names
        max_age=86400,  # cache preflights for a day: one OPTIONS per route per browser
    )

    v1 = APIRouter(prefix=s.api_prefix)
    for r in (auth, staff, settings, menu, customers, orders, audit, reports, exports):
        v1.include_router(r.router)

    # HEAD too: uptime monitors (UptimeRobot) probe with HEAD by default.
    @v1.api_route("/health", methods=["GET", "HEAD"], tags=["meta"], summary="Liveness and database check")
    async def health():
        async with pool().acquire() as conn:
            await conn.fetchval("SELECT 1")
        return {"status": "ok"}

    app.include_router(v1)
    return app


app = create_app()
