from datetime import date

from fastapi import APIRouter, Query

from ..deps import Conn, CurrentActor
from ..errors import bad_request
from ..responses import RawJSON
from ..sqljson import AUDIT_EVENT
from ..text import clean, like_pattern

router = APIRouter(prefix="/audit", tags=["audit"])

EVENT_TYPES = {
    "order.created", "item.added", "item.quantity_changed", "item.price_changed", "item.removed",
    "payment.recorded", "order.completed", "order.cancelled", "order.updated", "order.discarded",
    "order.service_charge_changed",
    "customer.created", "customer.updated",
    "menu.created", "menu.updated", "menu.deleted", "settings.updated", "auth.signed_in", "auth.signed_out",
    "auth.password_changed", "staff.created", "staff.updated", "staff.password_reset",
}  # fmt: skip


def audit_where(
    search: str | None = None,
    type: str | None = None,
    types: str | None = None,
    from_: date | None = None,
    to: date | None = None,
    orderId: str | None = None,
) -> tuple[str, list]:
    """WHERE clause (on alias e, "" when unfiltered) and its arguments for the audit filters."""
    where: list[str] = []
    args: list = []

    def arg(v) -> str:
        args.append(v)
        return f"${len(args)}"

    if orderId:
        where.append(f"e.entity_id = {arg(orderId)}")
    if type and type != "all":
        if type not in EVENT_TYPES:
            raise bad_request(f"Unknown event type {type}")
        where.append(f"e.type = {arg(type)}")
    if types:
        wanted = [t.strip() for t in types.split(",") if t.strip()]
        unknown = [t for t in wanted if t not in EVENT_TYPES]
        if unknown:
            raise bad_request(f"Unknown event type {unknown[0]}")
        if wanted:
            where.append(f"e.type = ANY({arg(wanted)}::text[])")
    # Business dates of the event time: [start of `from`, start of the day after `to`).
    if from_:
        where.append(f"e.at >= bday_start({arg(from_)}::date)")
    if to:
        where.append(f"e.at < bday_start({arg(to)}::date + 1)")
    term = clean(search).lower()
    if term:
        where.append(f"e.search_text LIKE {arg(like_pattern(term))}")
    return ("WHERE " + " AND ".join(where)) if where else "", args


@router.get("", summary="Search the append-only audit log, newest first")
async def list_audit(
    _: CurrentActor,
    conn: Conn,
    search: str | None = Query(default=None, max_length=200),
    type: str | None = Query(default=None, max_length=40),
    types: str | None = Query(default=None, max_length=1000, description="Comma-separated event types"),
    from_: date | None = Query(default=None, alias="from"),
    to: date | None = None,
    orderId: str | None = Query(default=None, max_length=64),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=60, ge=1, le=100_000),
):
    cond, args = audit_where(search, type, types, from_, to, orderId)

    def arg(v) -> str:
        args.append(v)
        return f"${len(args)}"

    page_args = f"LIMIT {arg(limit)} OFFSET {arg(offset)}"
    sql = f"""
        SELECT json_build_object(
            'items', coalesce((
                SELECT json_agg({AUDIT_EVENT} ORDER BY e.id DESC)
                FROM (SELECT * FROM audit_events e {cond} ORDER BY e.id DESC {page_args}) e
            ), '[]'::json),
            'total', (SELECT count(*) FROM audit_events e {cond})
        )
    """
    return RawJSON(await conn.fetchval(sql, *args))
