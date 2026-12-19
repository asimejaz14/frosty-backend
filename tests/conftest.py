import os

TEST_DB = os.environ.get("TEST_DATABASE_URL", "postgresql://admin:admin@localhost:5432/frosty_test")
os.environ["DATABASE_URL"] = TEST_DB
os.environ.setdefault("JWT_SECRET", "test-secret-test-secret-test-secret-0123456789")
os.environ["LOGIN_IP_MAX_ATTEMPTS"] = "1000"

import asyncpg  # noqa: E402
import httpx  # noqa: E402
import pytest  # noqa: E402
import pytest_asyncio  # noqa: E402

from app import db  # noqa: E402
from app.main import app  # noqa: E402
from app.migrate import migrate  # noqa: E402
from app.security import hash_password  # noqa: E402

PREFIX = "/api/v1"
PASSWORD = "frosty-test-pw"


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def database():
    conn = await asyncpg.connect(TEST_DB)
    await conn.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
    await conn.close()
    await migrate(TEST_DB, verbose=False)
    conn = await asyncpg.connect(TEST_DB)
    pw = await hash_password(PASSWORD)
    for sid, name, username in [("stf_a", "Areeba Khan", "areeba"), ("stf_b", "Bilal Siddiqui", "bilal")]:
        await conn.execute(
            "INSERT INTO staff (id, name, initials, username, password_hash) VALUES ($1, $2, $3, $4, $5)",
            sid, name, "".join(p[0] for p in name.split()), username, pw,
        )
    await conn.close()
    await db.open_pool()
    yield
    await db.close_pool()


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def client(database):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test" + PREFIX) as c:
        yield c


async def login(client: httpx.AsyncClient, username: str = "areeba", password: str = PASSWORD, remember=False):
    r = await client.post("/auth/login", json={"username": username, "password": password, "remember": remember})
    assert r.status_code == 200, r.text
    return r.json()


def bearer(session: dict) -> dict:
    return {"Authorization": f"Bearer {session['token']}"}


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def auth(client):
    return bearer(await login(client))
