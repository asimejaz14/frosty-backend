"""Request dependencies: DB connection and the signed-in staff member."""

from dataclasses import dataclass
from typing import Annotated

import asyncpg
from fastapi import Depends, Request

from .db import get_conn
from .errors import unauthorized
from .security import decode_token

Conn = Annotated[asyncpg.Connection, Depends(get_conn)]


@dataclass(slots=True, frozen=True)
class Actor:
    id: str
    name: str
    session_id: str


# One indexed lookup per request: the JWT proves who you are, this proves the
# session has not been revoked (logout, reset, deactivation) since it was issued.
_SESSION_SQL = """
SELECT st.name
FROM auth_sessions s
JOIN staff st ON st.id = s.staff_id
WHERE s.id = $1 AND s.staff_id = $2 AND s.revoked_at IS NULL
  AND s.expires_at > now() AND st.active
"""


def bearer_token(request: Request) -> str | None:
    header = request.headers.get("authorization")
    if not header:
        return None
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token:
        return None
    return token.strip()


async def current_actor(request: Request, conn: Conn) -> Actor:
    token = bearer_token(request)
    claims = decode_token(token, "access") if token else None
    if not claims:
        raise unauthorized()
    name = await conn.fetchval(_SESSION_SQL, claims["sid"], claims["sub"])
    if name is None:
        raise unauthorized()
    return Actor(id=claims["sub"], name=name, session_id=claims["sid"])


CurrentActor = Annotated[Actor, Depends(current_actor)]
