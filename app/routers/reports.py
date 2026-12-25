"""Reports. Each endpoint is a single SQL statement that aggregates in
Postgres and returns the finished JSON document: one round trip, no row
data shipped to Python.

All filtering is by the order's stored business_date (assigned at creation).
Order lines are scanned once per report: they are grouped into `grp`
(per menu item / per shisha combination) and `flv` (per flavor), and every
ranking is a cheap slice of those small sets.
"""

from datetime import date

from fastapi import APIRouter, Query

from ..deps import Conn, CurrentActor
from ..errors import bad_request
from ..responses import RawJSON
from ..sqljson import ORDER

router = APIRouter(prefix="/reports", tags=["reports"])

MAX_RANGE_DAYS = 3700
TOP = 6

# ---------------------------------------------------------------- SQL builders


def _orders_cte(name: str, where: str) -> str:
    """Orders in scope joined with their (single) payment."""
    return f"""{name} AS MATERIALIZED (
        SELECT o.id, o.number, o.status, o.payment_status, o.business_date, o.created_at,
               o.completed_at, o.total, o.service_charge, o.customer_id, p.amount AS pay_amount, p.method AS pay_method
        FROM orders o LEFT JOIN payments p ON p.order_id = o.id
        WHERE o.discarded_at IS NULL AND ({where}))"""


def _lines_cte(name: str, orders: str) -> str:
    """Live (not removed) lines of the orders in scope."""
    return f"""{name} AS MATERIALIZED (
        SELECT i.kind, i.category, i.menu_item_id, i.name, i.base_price, i.unit_price, i.quantity,
               i.line_total, i.combo_key, i.flavors, i.added_at,
               x.id AS order_id, x.number, x.business_date, x.status, x.created_at
        FROM order_items i JOIN {orders} x ON x.id = i.order_id
        WHERE i.removed_at IS NULL)"""


def _grouped_ctes(lines: str, where: str) -> str:
    """grp: one row per menu item / shisha combination; flv: one row per flavor.
    A shisha counts once per flavor it contains, its sales split evenly."""
    return f"""grp AS MATERIALIZED (
        SELECT category, CASE WHEN kind = 'shisha' THEN combo_key ELSE menu_item_id END AS key,
               max(name) AS label, sum(quantity) AS qty, sum(line_total) AS sales
        FROM {lines} WHERE {where} GROUP BY 1, 2),
    flv AS MATERIALIZED (
        SELECT f->>'flavorId' AS key, max(f->>'flavorName') AS label, sum(l.quantity) AS qty,
               round(sum(l.line_total::numeric / jsonb_array_length(l.flavors)))::bigint AS sales
        FROM {lines} l CROSS JOIN LATERAL jsonb_array_elements(l.flavors) f
        WHERE l.kind = 'shisha' AND {where} GROUP BY 1)"""


def _ranked(src: str, where: str = "TRUE", limit: int | None = None) -> str:
    lim = f" LIMIT {limit}" if limit else ""
    return f"""(SELECT coalesce(json_agg(json_build_object(
                    'key', r.key, 'label', r.label, 'quantity', r.qty, 'sales', r.sales)
                ORDER BY r.qty DESC, r.sales DESC, r.label), '[]'::json)
        FROM (SELECT * FROM {src} WHERE {where} ORDER BY qty DESC, sales DESC, label{lim}) r)"""


_COMBO = "category = 'shisha' AND key LIKE '%+%'"


def _items() -> str:
    return f"""json_build_object(
        'food', {_ranked("grp", "category = 'food'")},
        'beverage', {_ranked("grp", "category = 'beverage'")},
        'shisha', {_ranked("grp", "category = 'shisha'")})"""


def _totals(src: str, paid_extra: str = "") -> str:
    paid = f"status = 'completed' AND payment_status = 'paid'{paid_extra}"
    return f"""(SELECT json_build_object(
            'revenue', t.revenue, 'serviceCharges', t.service_charges, 'cash', t.cash, 'online', t.online, 'orders', t.orders,
            'completed', t.completed, 'running', t.running, 'cancelled', t.cancelled,
            'averageOrderValue', CASE WHEN t.completed > 0
                                      THEN round(t.revenue::numeric / t.completed)::bigint ELSE 0 END)
        FROM (SELECT count(*) AS orders,
                     count(*) FILTER (WHERE status = 'completed') AS completed,
                     count(*) FILTER (WHERE status = 'running') AS running,
                     count(*) FILTER (WHERE status = 'cancelled') AS cancelled,
                     coalesce(sum(pay_amount) FILTER (WHERE {paid}), 0) AS revenue,
                     coalesce(sum(service_charge) FILTER (WHERE {paid}), 0) AS service_charges,
                     coalesce(sum(pay_amount) FILTER (WHERE {paid} AND pay_method = 'cash'), 0) AS cash,
                     coalesce(sum(pay_amount) FILTER (WHERE {paid} AND pay_method = 'online'), 0) AS online
              FROM {src}) t)"""


def _adjustments(lines: str) -> str:
    return f"""(SELECT coalesce(json_agg(json_build_object(
            'orderId', order_id, 'orderNumber', number, 'businessDate', business_date,
            'itemName', CASE WHEN kind = 'shisha' THEN 'Shisha: ' || name ELSE name END,
            'quantity', quantity, 'basePrice', base_price, 'unitPrice', unit_price,
            'difference', (unit_price - base_price) * quantity, 'status', status)
            ORDER BY created_at DESC, number DESC, added_at), '[]'::json)
        FROM {lines} WHERE status <> 'cancelled' AND unit_price <> base_price)"""


def _running_docs(where: str) -> str:
    return f"""(SELECT coalesce(json_agg({ORDER} ORDER BY o.created_at), '[]'::json)
        FROM orders o WHERE o.status = 'running' AND o.discarded_at IS NULL AND {where})"""


def _check_range(start: date, end: date) -> None:
    if start > end:
        raise bad_request("The start date must be on or before the end date")
    if (end - start).days > MAX_RANGE_DAYS:
        raise bad_request("Choose a range of at most 10 years")


# ---------------------------------------------------------------- dashboard

_DASHBOARD_SQL = f"""
WITH
    cfg AS (SELECT timezone, day_start_hour, bdate(now()) = $1::date AS is_today,
                   now() - interval '1 day' AS cutoff
            FROM settings WHERE id = 1),
    {_orders_cte("dord", "o.business_date = $1::date")},
    {_lines_cte("dli", "dord")},
    {_grouped_ctes("dli", "status <> 'cancelled'")},
    {_orders_cte("pord", '''o.business_date = $1::date - 1
                 AND (NOT (SELECT is_today FROM cfg) OR o.created_at <= (SELECT cutoff FROM cfg))''')},
    -- `orders`: orders started in the hour (created_at, any status).
    -- `revenue` / `paidOrders`: money in by the hour it was paid (completed_at),
    -- so the 24 slots add up to totals.revenue / totals.completed. An order
    -- paid after its business day ended counts in the last slot.
    hourly AS (
        SELECT s.slot,
               (s.slot + cfg.day_start_hour) % 24 AS hour,
               coalesce(p.revenue, 0) AS revenue,
               coalesce(h.orders, 0) AS orders,
               coalesce(p.paid_orders, 0) AS paid_orders
        FROM cfg CROSS JOIN generate_series(0, 23) AS s(slot)
        LEFT JOIN (
            SELECT ((extract(hour FROM d.created_at AT TIME ZONE c.timezone)::int - c.day_start_hour + 24) % 24) AS slot,
                   count(*) AS orders
            FROM dord d CROSS JOIN cfg c GROUP BY 1
        ) h ON h.slot = s.slot
        LEFT JOIN (
            SELECT CASE WHEN bdate(d.completed_at) > d.business_date THEN 23
                        ELSE (extract(hour FROM d.completed_at AT TIME ZONE c.timezone)::int - c.day_start_hour + 24) % 24
                   END AS slot,
                   count(*) AS paid_orders,
                   sum(d.pay_amount) AS revenue
            FROM dord d CROSS JOIN cfg c
            WHERE d.status = 'completed' AND d.payment_status = 'paid'
            GROUP BY 1
        ) p ON p.slot = s.slot
    )
SELECT json_build_object(
    'businessDate', $1::date,
    'totals', {_totals("dord")},
    -- On the live day compare with yesterday up to this time of day: orders
    -- created by now-24h, revenue only from payments completed by then.
    'previous', {_totals("pord", " AND (NOT (SELECT is_today FROM cfg) OR completed_at <= (SELECT cutoff FROM cfg))")},
    'hourly', (SELECT json_agg(json_build_object('slot', slot, 'hour', hour, 'revenue', revenue, 'orders', orders,
                                                 'paidOrders', paid_orders) ORDER BY slot) FROM hourly),
    'popular', json_build_object(
        'food', {_ranked("grp", "category = 'food'", TOP)},
        'beverage', {_ranked("grp", "category = 'beverage'", TOP)},
        'flavors', {_ranked("flv", "TRUE", TOP)},
        'combos', {_ranked("grp", _COMBO, TOP)},
        -- Every shisha by the flavors it was ordered with, single or mixed.
        'shisha', {_ranked("grp", "category = 'shisha'", TOP)}
    ),
    'runningOrders', {_running_docs("TRUE")}
)
"""


@router.get("/dashboard", summary="Live overview for one business date")
async def dashboard(_: CurrentActor, conn: Conn, businessDate: date = Query()):
    return RawJSON(await conn.fetchval(_DASHBOARD_SQL, businessDate))


# ---------------------------------------------------------------- range

_RANGE_SQL = f"""
WITH
    {_orders_cte("ord", "o.business_date BETWEEN $1::date AND $2::date")},
    {_lines_cte("li", "ord")},
    {_grouped_ctes("li", "status = 'completed'")},
    pv AS (SELECT customer_id, count(*) AS n FROM ord
           WHERE status = 'completed' AND customer_id IS NOT NULL GROUP BY 1),
    pv_before AS (SELECT o.customer_id, count(*) AS n FROM orders o
                  WHERE o.status = 'completed' AND o.discarded_at IS NULL AND o.business_date < $1::date
                    AND o.customer_id IN (SELECT customer_id FROM pv)
                  GROUP BY 1),
    days AS (SELECT o.business_date, count(*) AS orders,
                    coalesce(sum(pay_amount) FILTER (WHERE status = 'completed'), 0) AS revenue,
                    coalesce(sum(pay_amount) FILTER (WHERE status = 'completed' AND pay_method = 'cash'), 0) AS cash,
                    coalesce(sum(pay_amount) FILTER (WHERE status = 'completed' AND pay_method = 'online'), 0) AS online
             FROM ord o GROUP BY 1)
SELECT json_build_object(
    'range', json_build_object('from', $1::date, 'to', $2::date),
    'totals', {_totals("ord")},
    'series', (SELECT json_agg(json_build_object(
                    'date', d::date, 'revenue', coalesce(x.revenue, 0), 'orders', coalesce(x.orders, 0),
                    'cash', coalesce(x.cash, 0), 'online', coalesce(x.online, 0)) ORDER BY d)
               FROM generate_series($1::date, $2::date, interval '1 day') d
               LEFT JOIN days x ON x.business_date = d::date),
    'items', {_items()},
    'flavors', {_ranked("flv")},
    'combos', {_ranked("grp", _COMBO)},
    'adjustments', {_adjustments("li")},
    'customers', json_build_object(
        'totalRegistered', (SELECT count(*) FROM customers WHERE created_at < bday_start($2::date + 1)),
        'newInPeriod', (SELECT count(*) FROM customers
                        WHERE created_at >= bday_start($1::date) AND created_at < bday_start($2::date + 1)),
        'repeatInPeriod', (SELECT count(*) FROM pv LEFT JOIN pv_before b USING (customer_id)
                           WHERE pv.n + coalesce(b.n, 0) >= 2),
        'visitsInPeriod', (SELECT coalesce(sum(n), 0) FROM pv),
        'frequent', (SELECT coalesce(json_agg(json_build_object(
                            'id', c.id, 'name', c.name, 'createdAt', iso(c.created_at),
                            'updatedAt', iso(c.updated_at), 'visits', c.visits,
                            'lastVisitAt', iso(c.last_visit_at), 'periodVisits', c.n)
                            ORDER BY c.n DESC, c.visits DESC, c.name), '[]'::json)
                     FROM (SELECT cu.*, pv.n FROM pv JOIN customers cu ON cu.id = pv.customer_id
                           ORDER BY pv.n DESC, cu.visits DESC, cu.name LIMIT 12) c)
    )
)
"""


@router.get("/range", summary="Analytics for a business-date range (inclusive)")
async def range_report(
    _: CurrentActor, conn: Conn, from_: date = Query(alias="from"), to: date = Query()
):
    _check_range(from_, to)
    return RawJSON(await conn.fetchval(_RANGE_SQL, from_, to))


# ---------------------------------------------------------------- closing

_CLOSING_SQL = f"""
WITH
    {_orders_cte("ord", "o.business_date = $1::date")},
    {_lines_cte("li", "ord")},
    {_grouped_ctes("li", "status = 'completed'")}
SELECT json_build_object(
    'businessDate', $1::date,
    'startsAt', iso(bday_start($1::date)),
    'endsAt', iso(bday_start($1::date + 1) - interval '1 second'),
    'totals', {_totals("ord")},
    'quantities', (SELECT json_build_object(
                       'food', coalesce(sum(qty) FILTER (WHERE category = 'food'), 0),
                       'beverage', coalesce(sum(qty) FILTER (WHERE category = 'beverage'), 0),
                       'shisha', coalesce(sum(qty) FILTER (WHERE category = 'shisha'), 0))
                   FROM grp),
    'items', {_items()},
    'flavors', {_ranked("flv")},
    'combos', {_ranked("grp", _COMBO)},
    'adjustments', {_adjustments("li")},
    'runningOrders', {_running_docs("o.business_date = $1::date")}
)
"""


@router.get("/closing", summary="Daily closing report for one business date")
async def closing(_: CurrentActor, conn: Conn, businessDate: date = Query()):
    return RawJSON(await conn.fetchval(_CLOSING_SQL, businessDate))
