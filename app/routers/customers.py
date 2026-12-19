import asyncpg
from fastapi import APIRouter, Query

from ..audit import AuditBatch
from ..deps import Conn, CurrentActor
from ..errors import bad_request, not_found
from ..ids import new_id
from ..responses import RawJSON
from ..schemas import CustomerIn
from ..sqljson import CUSTOMER, array
from ..text import clean, like_pattern

router = APIRouter(prefix="/customers", tags=["customers"])


def customer_name(raw: str | None) -> str:
    name = clean(raw)
    if not name:
        raise bad_request("Customer name is required", fields={"name": "Required"})
    return name


async def insert_customer(conn: asyncpg.Connection, audit: AuditBatch, name: str) -> asyncpg.Record:
    """Create a customer (duplicate names are allowed by design). Caller owns the transaction."""
    cid = new_id("cus")
    row = await conn.fetchrow(
        f"INSERT INTO customers AS c (id, name) VALUES ($1, $2) RETURNING c.id, c.name, {CUSTOMER} AS doc",
        cid,
        name,
    )
    audit.add("customer.created", "customer", cid, name)
    return row


@router.get("", summary="List or search customers, most visits first")
async def list_customers(_: CurrentActor, conn: Conn, search: str | None = Query(default=None, max_length=120)):
    term = clean(search).lower()
    if term:
        # The trigram index on lower(name) serves this substring match.
        sql = f"SELECT {array(CUSTOMER + ' ORDER BY c.visits DESC, c.name')} FROM customers c WHERE lower(c.name) LIKE $1"
        return RawJSON(await conn.fetchval(sql, like_pattern(term)))
    return RawJSON(await conn.fetchval(f"SELECT {array(CUSTOMER + ' ORDER BY c.visits DESC, c.name')} FROM customers c"))


@router.post("", status_code=201, summary="Create a customer (names need not be unique)")
async def create_customer(body: CustomerIn, actor: CurrentActor, conn: Conn):
    name = customer_name(body.name)
    async with conn.transaction():
        audit = AuditBatch.of(actor)
        row = await insert_customer(conn, audit, name)
        await audit.flush(conn)
    return RawJSON(row["doc"], status_code=201)


@router.patch("/{customer_id}", summary="Rename a customer (also updates their running orders)")
async def rename_customer(customer_id: str, body: CustomerIn, actor: CurrentActor, conn: Conn):
    name = customer_name(body.name)
    async with conn.transaction():
        old = await conn.fetchval("SELECT name FROM customers WHERE id = $1 FOR UPDATE", customer_id)
        if old is None:
            raise not_found("Customer not found")
        if old != name:
            await conn.execute("UPDATE customers SET name = $2, updated_at = now() WHERE id = $1", customer_id, name)
            # Running orders show the current name; closed orders keep their snapshot.
            await conn.execute(
                "UPDATE orders SET customer_name = $2 WHERE customer_id = $1 AND status = 'running' AND discarded_at IS NULL",
                customer_id,
                name,
            )
            audit = AuditBatch.of(actor)
            audit.add("customer.updated", "customer", customer_id, name, prev=f"name: {old}", next=f"name: {name}")
            await audit.flush(conn)
        doc = await conn.fetchval(f"SELECT {CUSTOMER} FROM customers c WHERE c.id = $1", customer_id)
    return RawJSON(doc)

