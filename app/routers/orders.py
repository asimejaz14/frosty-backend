"""Orders: create, edit running orders, checkout, cancel, discard.

Every mutation locks the order row (SELECT ... FOR UPDATE) for the whole
transaction, so several tills editing one ticket never race on
consolidation or totals, and returns the full updated order.

Round trips are kept low because each one costs a network hop to Postgres:
a typical write is BEGIN, lock-and-read, change, finish (audit + totals +
response document in one statement), COMMIT.
"""

from datetime import date
from typing import Literal

import asyncpg
from fastapi import APIRouter, Query, Request, Response

from .. import idempotency
from ..audit import AuditBatch
from ..deps import Conn, CurrentActor
from ..errors import bad_request, conflict, not_found
from ..ids import new_id
from ..responses import RawJSON
from ..schemas import (
    AddItemIn,
    AddShishaIn,
    CancelIn,
    CheckoutIn,
    LinePatchIn,
    OrderCreateIn,
    OrderUpdateIn,
    RemoveLineIn,
)
from ..sqljson import ORDER
from ..text import clean, like_pattern, table_label
from .customers import customer_name, insert_customer

router = APIRouter(prefix="/orders", tags=["orders"])


# ---------------------------------------------------------------- helpers


def _assert_found(row: asyncpg.Record | None) -> asyncpg.Record:
    if row is None:
        raise not_found("Order not found")
    return row


def _assert_running(o: asyncpg.Record) -> None:
    if o["status"] != "running":
        raise conflict(f"Order #{o['number']} is {o['status']} and can no longer change", "ORDER_CLOSED")


async def _finish(conn: asyncpg.Connection, order_id: str, audit: AuditBatch) -> str:
    """Write the audit events, recalculate totals (and the service charge,
    unless staff set it) and return the order document, all in one statement. The document sees every line change made
    by earlier statements of the transaction."""
    args: list = [order_id]
    audit_cte = audit.cte(args)
    return await conn.fetchval(
        f"""
        {"WITH " + audit_cte if audit_cte else ""}
        UPDATE orders o
        SET subtotal = s.subtotal,
            service_charge = CASE WHEN o.service_charge_edited THEN o.service_charge ELSE s.usual END,
            total = s.subtotal + CASE WHEN o.service_charge_edited THEN o.service_charge ELSE s.usual END,
            updated_at = now()
        FROM (SELECT x.subtotal, usual_service_charge(x.subtotal) AS usual
              FROM (SELECT coalesce(sum(line_total), 0)::int AS subtotal
                    FROM order_items WHERE order_id = $1 AND removed_at IS NULL) x) s
        WHERE o.id = $1
        RETURNING {ORDER}
        """,
        *args,
    )


async def _doc(conn: asyncpg.Connection, order_id: str) -> str | None:
    return await conn.fetchval(f"SELECT {ORDER} FROM orders o WHERE o.id = $1 AND o.discarded_at IS NULL", order_id)


# Lock the order and read one of its live lines in a single round trip.
_LOCK_WITH_LINE = """
SELECT o.number, o.status, i.id AS line_id, i.name, i.quantity, i.unit_price,
       CASE WHEN i.kind = 'shisha' THEN coalesce(t.name, initcap(i.shisha_tier)) || ' shisha: ' || i.name
            ELSE i.name END AS label
FROM orders o
LEFT JOIN order_items i ON i.id = $2 AND i.order_id = o.id AND i.removed_at IS NULL
LEFT JOIN shisha_tiers t ON t.id = i.shisha_tier
WHERE o.id = $1 AND o.discarded_at IS NULL
FOR UPDATE OF o
"""


async def _lock_line(conn: asyncpg.Connection, order_id: str, line_id: str) -> asyncpg.Record:
    row = _assert_found(await conn.fetchrow(_LOCK_WITH_LINE, order_id, line_id))
    _assert_running(row)
    if row["line_id"] is None:
        raise not_found("Line not found")
    return row


def _who(customer_name: str | None, table: str | None) -> str:
    """"Hira Malik, Table 7", "Inside 5", "Hira Malik" or "" (the order.created details format)."""
    return ", ".join(p for p in (customer_name, table and table_label(table)) if p)


def _removed_event(audit: AuditBatch, order_id: str, row: asyncpg.Record, reason: str | None) -> None:
    audit.order(
        "item.removed",
        order_id,
        row["number"],
        prev=f"{row['quantity']} × {row['label']}",
        details=clean(reason) or None,
    )


# ---------------------------------------------------------------- reads


OrderStatusFilter = Literal["running", "completed", "cancelled", "all"]
MethodFilter = Literal["cash", "online", "all"]


def orders_where(
    status: str = "all",
    from_: date | None = None,
    to: date | None = None,
    method: str = "all",
    search: str | None = None,
) -> tuple[str, list]:
    """WHERE clause (on alias o) and its arguments for the order list filters."""
    where: list[str] = ["o.discarded_at IS NULL"]
    args: list = []

    def arg(v) -> str:
        args.append(v)
        return f"${len(args)}"

    if status != "all":
        where.append(f"o.status = {arg(status)}")
    if from_:
        where.append(f"o.business_date >= {arg(from_)}")
    if to:
        where.append(f"o.business_date <= {arg(to)}")
    if method != "all":
        where.append(f"EXISTS (SELECT 1 FROM payments p WHERE p.order_id = o.id AND p.method = {arg(method)})")
    term = clean(search).lower().lstrip("#").strip()
    if term:
        where.append(f"o.search_text LIKE {arg(like_pattern(term))}")
    return " AND ".join(where), args


@router.get("", summary="List orders, newest first")
async def list_orders(
    _: CurrentActor,
    conn: Conn,
    status: OrderStatusFilter = "all",
    from_: date | None = Query(default=None, alias="from"),
    to: date | None = None,
    method: MethodFilter = "all",
    search: str | None = Query(default=None, max_length=120),
    limit: int | None = Query(default=None, ge=1, le=100_000),
    offset: int = Query(default=0, ge=0),
):
    cond, args = orders_where(status, from_, to, method, search)

    def arg(v) -> str:
        args.append(v)
        return f"${len(args)}"

    page = ""
    if limit is not None:
        page = f" LIMIT {arg(limit)} OFFSET {arg(offset)}"
    elif offset:
        page = f" OFFSET {arg(offset)}"

    sql = f"""
        SELECT coalesce(json_agg({ORDER} ORDER BY o.created_at DESC, o.number DESC), '[]'::json)
        FROM (SELECT * FROM orders o WHERE {cond}
              ORDER BY o.created_at DESC, o.number DESC{page}) o
    """
    return RawJSON(await conn.fetchval(sql, *args))


@router.get("/{order_id}", summary="One order")
async def get_order(order_id: str, _: CurrentActor, conn: Conn):
    doc = await _doc(conn, order_id)
    if doc is None:
        raise not_found("Order not found")
    return RawJSON(doc)


# ---------------------------------------------------------------- create


@router.post("", status_code=201, summary="Open a new running order")
async def create_order(body: OrderCreateIn, request: Request, actor: CurrentActor, conn: Conn):
    table = clean(body.tableNumber) or None
    new_name = clean(body.newCustomerName) or None
    if not body.customerId and not new_name and not table:
        raise bad_request("Enter a customer name or a table number")

    key = idempotency.key_of(request)
    async with conn.transaction():
        if replay := await idempotency.begin(conn, actor, key, "POST /orders"):
            return RawJSON(replay[1], status_code=replay[0])

        audit = AuditBatch.of(actor)
        customer_id = name = None
        if body.customerId:
            row = await conn.fetchrow("SELECT id, name FROM customers WHERE id = $1", body.customerId)
            if row is None:
                raise not_found("Selected customer no longer exists")
            customer_id, name = row["id"], row["name"]
        elif new_name:
            row = await insert_customer(conn, audit, customer_name(new_name))
            customer_id, name = row["id"], row["name"]

        order_id = new_id("ord")
        row = await conn.fetchrow(
            f"""
            INSERT INTO orders AS o (id, customer_id, customer_name, table_number, business_date, created_by)
            VALUES ($1, $2, $3, $4, bdate(now()), $5)
            RETURNING o.number, {ORDER} AS doc
            """,
            order_id,
            customer_id,
            name,
            table,
            actor.id,
        )
        audit.order("order.created", order_id, row["number"], details=_who(name, table) or None)
        await audit.flush(conn)
        await idempotency.finish(conn, actor, key, 201, row["doc"])
    return RawJSON(row["doc"], status_code=201)


# ---------------------------------------------------------------- add item

_LOCK_FOR_MENU = """
SELECT o.number, o.status, m.id AS item_id, m.name, m.category_id, m.base_price, m.available
FROM orders o LEFT JOIN menu_items m ON m.id = $2 AND m.deleted_at IS NULL
WHERE o.id = $1 AND o.discarded_at IS NULL
FOR UPDATE OF o
"""

_LOCK_FOR_SHISHA = """
SELECT o.number, o.status,
       (SELECT coalesce(jsonb_agg(jsonb_build_object(
                    'id', m.id, 'name', m.name, 'available', m.available, 'category', m.category_id,
                    'tier', m.shisha_tier, 'tierName', t.name, 'tierPrice', t.price)), '[]'::jsonb)
        FROM menu_items m LEFT JOIN shisha_tiers t ON t.id = m.shisha_tier
        WHERE m.id = ANY($2::text[]) AND m.deleted_at IS NULL) AS flavors
FROM orders o
WHERE o.id = $1 AND o.discarded_at IS NULL
FOR UPDATE OF o
"""

# Consolidate into a matching live line, or insert a new one. Returns the
# matched line's previous quantity, or NULL when a new line was inserted.
_UPSERT_MENU_LINE = """
WITH ex AS (
    SELECT id, quantity FROM order_items
    WHERE order_id = $1 AND removed_at IS NULL AND kind = 'menu'
      AND menu_item_id = $2 AND unit_price = $3 AND notes IS NOT DISTINCT FROM $4::text
    LIMIT 1
),
up AS (
    UPDATE order_items i SET quantity = i.quantity + $5 FROM ex WHERE i.id = ex.id
    RETURNING ex.quantity AS prev
),
ins AS (
    INSERT INTO order_items (id, order_id, kind, category, menu_item_id, name, base_price, unit_price, quantity, notes)
    SELECT $6, $1, 'menu', $7, $2, $8, $9, $3, $5, $4::text
    WHERE NOT EXISTS (SELECT 1 FROM ex)
)
SELECT prev FROM up
"""

_UPSERT_SHISHA_LINE = """
WITH ex AS (
    SELECT id, quantity FROM order_items
    WHERE order_id = $1 AND removed_at IS NULL AND kind = 'shisha'
      AND combo_key = $2 AND shisha_tier = $10 AND unit_price = $3 AND notes IS NOT DISTINCT FROM $4::text
    LIMIT 1
),
up AS (
    UPDATE order_items i SET quantity = i.quantity + $5 FROM ex WHERE i.id = ex.id
    RETURNING ex.quantity AS prev
),
ins AS (
    INSERT INTO order_items (id, order_id, kind, category, name, base_price, unit_price, quantity, notes,
                             combo_key, flavors, shisha_tier)
    SELECT $6, $1, 'shisha', 'shisha', $7, $8, $3, $5, $4::text, $2, $9::jsonb, $10
    WHERE NOT EXISTS (SELECT 1 FROM ex)
)
SELECT prev FROM up
"""


MAX_FLAVORS = 3


def _combo_name(names: list[str]) -> str:
    return " + ".join(sorted(names, key=lambda n: (n.casefold(), n)))


@router.post("/{order_id}/items", summary="Add a food, drink or shisha line (consolidates identical lines)")
async def add_item(order_id: str, body: AddItemIn, request: Request, actor: CurrentActor, conn: Conn):
    key = idempotency.key_of(request)
    notes = clean(body.notes) or None
    qty = body.quantity
    async with conn.transaction():
        if replay := await idempotency.begin(conn, actor, key, f"POST /orders/{order_id}/items"):
            return RawJSON(replay[1], status_code=replay[0])

        if isinstance(body, AddShishaIn):
            flavor_ids = list(dict.fromkeys(body.flavorIds))
            o = _assert_found(await conn.fetchrow(_LOCK_FOR_SHISHA, order_id, flavor_ids))
            _assert_running(o)
            flavors = o["flavors"]
            if (
                not flavor_ids
                or len(flavors) != len(flavor_ids)
                or any(f["category"] != "shisha" or f["tier"] is None for f in flavors)
            ):
                raise bad_request("Choose at least one valid flavor", fields={"flavorIds": "Choose at least one valid flavor"})
            flavors.sort(key=lambda f: (f["name"].casefold(), f["name"]))
            for f in flavors:
                if not f["available"]:
                    raise bad_request(f"{f['name']} is marked unavailable", "ITEM_UNAVAILABLE")
            if len(flavors) > MAX_FLAVORS:
                raise bad_request(f"A shisha can have up to {MAX_FLAVORS} flavors", fields={"flavorIds": "Too many flavors"})
            if len({f["tier"] for f in flavors}) > 1:
                raise bad_request(
                    "All flavors in one shisha must be the same type: all Normal or all Premium", "MIXED_SHISHA_TYPES"
                )
            if body.unitPrice is not None and body.unitPrice < 0:
                raise bad_request("Price cannot be negative", fields={"unitPrice": "Cannot be negative"})

            tier, tier_name, base_price = flavors[0]["tier"], flavors[0]["tierName"], flavors[0]["tierPrice"]
            name = _combo_name([f["name"] for f in flavors])
            label = f"{tier_name} shisha: {name}"
            unit_price = body.unitPrice if body.unitPrice is not None else base_price
            prev_qty = await conn.fetchval(
                _UPSERT_SHISHA_LINE,
                order_id,
                "+".join(sorted(flavor_ids)),
                unit_price,
                notes,
                qty,
                new_id("li"),
                name,
                base_price,
                [{"id": new_id("fs"), "flavorId": f["id"], "flavorName": f["name"]} for f in flavors],
                tier,
            )
        else:
            o = _assert_found(await conn.fetchrow(_LOCK_FOR_MENU, order_id, body.menuItemId))
            _assert_running(o)
            if o["item_id"] is None:
                raise not_found("Menu item not found")
            if not o["available"]:
                raise bad_request(f"{o['name']} is marked unavailable", "ITEM_UNAVAILABLE")
            name = label = o["name"]
            base_price = o["base_price"]
            unit_price = body.unitPrice if body.unitPrice is not None else base_price
            prev_qty = await conn.fetchval(
                _UPSERT_MENU_LINE,
                order_id,
                o["item_id"],
                unit_price,
                notes,
                qty,
                new_id("li"),
                o["category_id"],
                name,
                base_price,
            )

        audit = AuditBatch.of(actor)
        if prev_qty is not None:
            audit.order(
                "item.quantity_changed", order_id, o["number"], prev=str(prev_qty), next=str(prev_qty + qty), details=label
            )
        else:
            audit.order("item.added", order_id, o["number"], next=f"{qty} × {label}")
            if unit_price != base_price:
                audit.order(
                    "item.price_changed", order_id, o["number"], prev=str(base_price), next=str(unit_price), details=label
                )

        doc = await _finish(conn, order_id, audit)
        await idempotency.finish(conn, actor, key, 200, doc)
    return RawJSON(doc)


# ---------------------------------------------------------------- change / remove lines


@router.patch("/{order_id}/items/{line_id}", summary="Change a line's quantity (<= 0 removes it) or selling price")
async def patch_line(order_id: str, line_id: str, body: LinePatchIn, actor: CurrentActor, conn: Conn):
    if body.quantity is None and body.unitPrice is None:
        raise bad_request("Send a quantity or a unitPrice")
    async with conn.transaction():
        row = await _lock_line(conn, order_id, line_id)
        audit = AuditBatch.of(actor)

        if body.quantity is not None and body.quantity <= 0:
            await conn.execute("UPDATE order_items SET removed_at = now() WHERE id = $1", line_id)
            _removed_event(audit, order_id, row, None)
        else:
            quantity, price = row["quantity"], row["unit_price"]
            if body.quantity is not None and body.quantity != quantity:
                audit.order(
                    "item.quantity_changed", order_id, row["number"],
                    prev=str(quantity), next=str(body.quantity), details=row["label"],
                )  # fmt: skip
                quantity = body.quantity
            if body.unitPrice is not None and body.unitPrice != price:
                audit.order(
                    "item.price_changed", order_id, row["number"],
                    prev=str(price), next=str(body.unitPrice), details=row["label"],
                )  # fmt: skip
                price = body.unitPrice
            if not audit.events:
                return RawJSON(await _doc(conn, order_id))
            await conn.execute(
                "UPDATE order_items SET quantity = $2, unit_price = $3 WHERE id = $1", line_id, quantity, price
            )

        doc = await _finish(conn, order_id, audit)
    return RawJSON(doc)


@router.delete("/{order_id}/items/{line_id}", summary="Remove a line (kept in history)")
async def remove_line(
    order_id: str, line_id: str, actor: CurrentActor, conn: Conn, body: RemoveLineIn | None = None
):
    async with conn.transaction():
        row = await _lock_line(conn, order_id, line_id)
        await conn.execute("UPDATE order_items SET removed_at = now() WHERE id = $1", line_id)
        audit = AuditBatch.of(actor)
        _removed_event(audit, order_id, row, body.reason if body else None)
        doc = await _finish(conn, order_id, audit)
    return RawJSON(doc)


# ---------------------------------------------------------------- checkout / cancel


@router.post("/{order_id}/checkout", summary="Record payment and complete the order")
async def checkout(order_id: str, body: CheckoutIn, request: Request, actor: CurrentActor, conn: Conn):
    key = idempotency.key_of(request)
    async with conn.transaction():
        if replay := await idempotency.begin(conn, actor, key, f"POST /orders/{order_id}/checkout"):
            return RawJSON(replay[1], status_code=replay[0])

        o = _assert_found(
            await conn.fetchrow(
                """
                SELECT o.number, o.status, o.payment_status, o.total, o.customer_id,
                       EXISTS (SELECT 1 FROM order_items i
                               WHERE i.order_id = o.id AND i.removed_at IS NULL) AS has_items
                FROM orders o WHERE o.id = $1 AND o.discarded_at IS NULL
                FOR UPDATE OF o
                """,
                order_id,
            )
        )
        if o["payment_status"] == "paid":
            raise conflict("Payment already recorded", "ALREADY_PAID")
        _assert_running(o)
        if not o["has_items"]:
            raise bad_request("Add at least one item before completing the order", "EMPTY_ORDER")
        total = o["total"]
        if body.amountReceived < total:
            raise bad_request(
                "Amount received is less than the order total. Split payments are not supported", "PAYMENT_SHORT"
            )

        await conn.execute(
            """
            INSERT INTO payments (id, order_id, amount, amount_received, method, actor_id)
            VALUES ($1, $2, $3, $4, $5, $6)
            """,
            new_id("pay"),
            order_id,
            total,
            body.amountReceived,
            body.method,
            actor.id,
        )
        audit = AuditBatch.of(actor)
        audit.order(
            "payment.recorded",
            order_id,
            o["number"],
            next=str(total),
            details=f"Cash, received {body.amountReceived}" if body.method == "cash" else "Online",
        )
        audit.order("order.completed", order_id, o["number"])
        args: list = [order_id, o["customer_id"]]
        audit_cte = audit.cte(args)
        doc = await conn.fetchval(
            f"""
            WITH {audit_cte},
            -- Visit cache: one completed order is one visit.
            visit AS (UPDATE customers SET visits = visits + 1, last_visit_at = now() WHERE id = $2::text)
            UPDATE orders o SET status = 'completed', payment_status = 'paid',
                   completed_at = now(), updated_at = now()
            WHERE o.id = $1
            RETURNING {ORDER}
            """,
            *args,
        )
        await idempotency.finish(conn, actor, key, 200, doc)
    return RawJSON(doc)


@router.post("/{order_id}/cancel", summary="Cancel a running, unpaid order")
async def cancel(order_id: str, actor: CurrentActor, conn: Conn, body: CancelIn | None = None):
    reason = clean(body.reason if body else None) or None
    async with conn.transaction():
        o = _assert_found(
            await conn.fetchrow(
                "SELECT number, status, payment_status FROM orders WHERE id = $1 AND discarded_at IS NULL FOR UPDATE",
                order_id,
            )
        )
        if o["payment_status"] == "paid":
            raise conflict("Paid orders cannot be cancelled", "ALREADY_PAID")
        _assert_running(o)
        audit = AuditBatch.of(actor)
        audit.order("order.cancelled", order_id, o["number"], details=reason)
        args: list = [order_id, reason]
        audit_cte = audit.cte(args)
        doc = await conn.fetchval(
            f"""
            WITH {audit_cte}
            UPDATE orders o SET status = 'cancelled', cancelled_at = now(), updated_at = now(),
                   cancellation_reason = $2::text
            WHERE o.id = $1
            RETURNING {ORDER}
            """,
            *args,
        )
    return RawJSON(doc)


# ---------------------------------------------------------------- customer / table / service charge

SERVICE_CHARGE_RULE = "Service charge must be a whole number, 0 or more"
MAX_SERVICE_CHARGE = 1_000_000


def _service_charge(value) -> int | None:
    """The amount sent, or None for the usual charge."""
    if value is None:
        return None
    whole = not isinstance(value, bool) and (isinstance(value, int) or (isinstance(value, float) and value.is_integer()))
    if not whole or value < 0:
        raise bad_request(SERVICE_CHARGE_RULE, fields={"serviceCharge": SERVICE_CHARGE_RULE})
    if value > MAX_SERVICE_CHARGE:
        msg = f"Service charge can be up to {MAX_SERVICE_CHARGE:,}"
        raise bad_request(msg, fields={"serviceCharge": msg})
    return int(value)



@router.patch("/{order_id}", summary="Change the customer, table or service charge of a running order")
async def update_order(order_id: str, body: OrderUpdateIn, actor: CurrentActor, conn: Conn):
    sent = body.model_fields_set
    new_name = clean(body.newCustomerName) or None
    async with conn.transaction():
        o = _assert_found(
            await conn.fetchrow(
                """
                SELECT number, status, customer_id, customer_name, table_number, service_charge,
                       service_charge_edited, usual_service_charge(subtotal) AS usual_charge
                FROM orders WHERE id = $1 AND discarded_at IS NULL
                FOR UPDATE
                """,
                order_id,
            )
        )
        _assert_running(o)

        charge, edited = o["service_charge"], o["service_charge_edited"]
        if "serviceCharge" in sent:
            amount = _service_charge(body.serviceCharge)
            charge, edited = (o["usual_charge"], False) if amount is None else (amount, True)

        customer_id, name = o["customer_id"], o["customer_name"]
        if new_name:
            customer_id, name = None, customer_name(new_name)  # created below, once validated
        elif "customerId" in sent:
            if body.customerId:
                row = await conn.fetchrow("SELECT id, name FROM customers WHERE id = $1", body.customerId)
                if row is None:
                    raise not_found("Selected customer no longer exists")
                customer_id, name = row["id"], row["name"]
            else:
                customer_id = name = None
        table = (clean(body.tableNumber) or None) if "tableNumber" in sent else o["table_number"]

        if sent & {"customerId", "newCustomerName", "tableNumber"} and not (customer_id or new_name) and not table:
            raise bad_request("Enter a customer name or a table number")
        who_changed = bool(new_name) or customer_id != o["customer_id"] or table != o["table_number"]
        if not who_changed and (charge, edited) == (o["service_charge"], o["service_charge_edited"]):
            return RawJSON(await _doc(conn, order_id))

        audit = AuditBatch.of(actor)
        if new_name:
            row = await insert_customer(conn, audit, name)
            customer_id, name = row["id"], row["name"]
        if who_changed:
            audit.order(
                "order.updated",
                order_id,
                o["number"],
                prev=_who(o["customer_name"], o["table_number"]) or "None",
                next=_who(name, table) or "None",
            )
        if charge != o["service_charge"]:
            audit.order(
                "order.service_charge_changed", order_id, o["number"], prev=str(o["service_charge"]), next=str(charge)
            )
        args: list = [order_id, customer_id, name, table, charge, edited]
        audit_cte = audit.cte(args)
        doc = await conn.fetchval(
            f"""
            {"WITH " + audit_cte if audit_cte else ""}
            UPDATE orders o SET customer_id = $2::text, customer_name = $3::text, table_number = $4::text,
                   service_charge = $5::int, service_charge_edited = $6::bool, total = o.subtotal + $5::int,
                   updated_at = now()
            WHERE o.id = $1
            RETURNING {ORDER}
            """,
            *args,
        )
    return RawJSON(doc)


@router.delete("/{order_id}", status_code=204, summary="Discard a running order that has no items")
async def discard_order(order_id: str, actor: CurrentActor, conn: Conn):
    async with conn.transaction():
        o = _assert_found(
            await conn.fetchrow(
                """
                SELECT o.number, o.status, o.payment_status,
                       EXISTS (SELECT 1 FROM order_items i
                               WHERE i.order_id = o.id AND i.removed_at IS NULL) AS has_items,
                       EXISTS (SELECT 1 FROM payments p WHERE p.order_id = o.id) AS has_payments
                FROM orders o WHERE o.id = $1 AND o.discarded_at IS NULL
                FOR UPDATE OF o
                """,
                order_id,
            )
        )
        _assert_running(o)
        if o["has_items"]:
            raise conflict("Only an order with no items can be discarded. Cancel it instead", "ORDER_NOT_EMPTY")
        if o["has_payments"] or o["payment_status"] == "paid":
            raise conflict("Paid orders cannot be discarded", "ALREADY_PAID")
        audit = AuditBatch.of(actor)
        audit.order("order.discarded", order_id, o["number"])
        args: list = [order_id]
        audit_cte = audit.cte(args)
        await conn.execute(
            f"""
            WITH {audit_cte}
            UPDATE orders SET discarded_at = now(), updated_at = now() WHERE id = $1
            """,
            *args,
        )
    return Response(status_code=204)
