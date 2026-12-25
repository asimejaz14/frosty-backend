"""Build each exportable report from the same SQL the API's report and list
endpoints use, so a file always matches what staff see on screen."""

import re
from collections import OrderedDict
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import asyncpg
import orjson

from ..routers.audit import audit_where
from ..routers.orders import orders_where
from ..routers.reports import _CLOSING_SQL, _RANGE_SQL
from ..sqljson import ORDER
from ..text import table_label
from . import theme as t
from .model import Chart, Column, Facts, Kpi, Notice, Report, Sheet, Table

PDF_ROW_LIMIT = 2000


@dataclass(slots=True)
class Ctx:
    conn: asyncpg.Connection
    business: str
    tz: ZoneInfo
    actor: str
    now: datetime
    tiers: dict[str, str]  # shisha type id -> name

    def local(self, iso: str | None) -> datetime | None:
        if not iso:
            return None
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(self.tz)

    def report(self, id_: str, title: str, period: str, stem: str, sheets: list[Sheet], **kw) -> Report:
        return Report(
            id=id_,
            title=title,
            period=period,
            business=self.business,
            generated_at=self.now,
            generated_by=self.actor,
            sheets=sheets,
            file_stem=f"{_slug(self.business)}_{stem}",
            **kw,
        )


async def context(conn: asyncpg.Connection, actor_name: str) -> Ctx:
    s = await conn.fetchrow("SELECT business_name, timezone FROM settings WHERE id = 1")
    tiers = {r["id"]: r["name"] for r in await conn.fetch("SELECT id, name FROM shisha_tiers")}
    tz = ZoneInfo(s["timezone"])
    return Ctx(conn, s["business_name"], tz, actor_name, datetime.now(tz), tiers)


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "report"


def _dates(start: date, end: date) -> str:
    return start.isoformat() if start == end else f"{start.isoformat()}_to_{end.isoformat()}"


def _json(v) -> dict | list:
    return orjson.loads(v) if isinstance(v, (str, bytes)) else v


async def _range(ctx: Ctx, start: date, end: date) -> dict:
    return _json(await ctx.conn.fetchval(_RANGE_SQL, start, end))  # type: ignore[return-value]


def _previous(start: date, end: date) -> tuple[date, date]:
    days = (end - start).days + 1
    return start - timedelta(days=days), start - timedelta(days=1)


def _change(now: float, before: float | None, invert: bool = False) -> tuple[str, str | None]:
    if before is None:
        return "", None
    if not before:
        return "No data for the previous period", None
    pct = (now - before) / before * 100
    up = pct >= 0
    good = up != invert
    return f"{'+' if up else '-'}{abs(pct):.1f}% vs previous period", "up" if good else "down"


def _share(part: float, whole: float) -> float | None:
    return part / whole if whole else None


# ---------------------------------------------------------------- shared tables


SALES_COLUMNS = [
    Column("Item", "text", 34),
    Column("Quantity", "int", 11),
    Column("Sales (PKR)", "money", 15),
    Column("Share of sales", "percent", 14),
]


def _sales_table(title: str, rows: list[dict], subtitle: str | None = None, empty="No sales in this period.") -> Table:
    total = sum(r["sales"] for r in rows)
    qty = sum(r["quantity"] for r in rows)
    return Table(
        title,
        SALES_COLUMNS,
        [[r["label"], r["quantity"], r["sales"], _share(r["sales"], total)] for r in rows],
        subtitle=subtitle,
        totals=["Total", qty, total, 1.0 if total else None] if rows else None,
        empty=empty,
    )


def _shisha_table(rows: list[dict], title="Every shisha, by flavors ordered") -> Table:
    total = sum(r["sales"] for r in rows)
    qty = sum(r["quantity"] for r in rows)
    return Table(
        title,
        [
            Column("Shisha", "text", 32),
            Column("Type", "text", 13),
            Column("Shishas", "int", 10),
            Column("Sales (PKR)", "money", 15),
            Column("Share of sales", "percent", 14),
        ],
        [
            [r["label"], "Mixed" if "+" in r["key"] else "Single flavor", r["quantity"], r["sales"], _share(r["sales"], total)]
            for r in rows
        ],
        subtitle="Mint + Paan and Paan + Mint count as the same shisha",
        totals=["Total", None, qty, total, 1.0 if total else None] if rows else None,
        empty="No shishas sold in this period.",
    )


def _flavor_table(rows: list[dict]) -> Table:
    return Table(
        "Flavor popularity",
        [Column("Flavor", "text", 30), Column("Shishas with it", "int", 14), Column("Sales share (PKR)", "money", 16)],
        [[r["label"], r["quantity"], r["sales"]] for r in rows],
        subtitle="A mixed shisha counts once for each of its flavors, its sales split evenly",
        empty="No shishas sold in this period.",
    )


def _adjustments_table(rows: list[dict]) -> Table:
    net = sum(a["difference"] for a in rows)
    return Table(
        "Price adjustments",
        [
            Column("Order", "text", 9),
            Column("Business date", "date", 16),
            Column("Item", "text", 30),
            Column("Qty", "int", 7),
            Column("Menu price", "money", 13),
            Column("Sold at", "money", 13),
            Column("Difference", "signed_money", 14),
            Column("Status", "status", 12),
        ],
        [
            [f"#{a['orderNumber']}", date.fromisoformat(a["businessDate"]), a["itemName"], a["quantity"], a["basePrice"],
             a["unitPrice"], a["difference"], a["status"]]
            for a in rows
        ],  # fmt: skip
        subtitle="Lines sold at a price different from the menu price when added. Cancelled orders are left out.",
        totals=["Net", None, None, sum(a["quantity"] for a in rows), None, None, net, None] if rows else None,
        empty="Every item in this period sold at its menu price.",
    )


DAILY_COLUMNS = [
    Column("Business date", "date", 17),
    Column("Orders", "int", 10),
    Column("Revenue (PKR)", "money", 16),
    Column("Cash (PKR)", "money", 15),
    Column("Online (PKR)", "money", 15),
    Column("Cash share", "percent", 12),
]


def _daily_table(r: dict, title="Daily sales") -> Table:
    tot = r["totals"]
    return Table(
        title,
        DAILY_COLUMNS,
        [[date.fromisoformat(d["date"]), d["orders"], d["revenue"], d["cash"], d["online"], _share(d["cash"], d["revenue"])]
         for d in r["series"]],  # fmt: skip
        subtitle="Revenue counts completed, paid orders. Orders counts every order started that day.",
        totals=["Total", tot["orders"], tot["revenue"], tot["cash"], tot["online"], _share(tot["cash"], tot["revenue"])],
        chart=Chart(category=0, values=[3, 4], colors=[t.INK, t.ACCENT]),
    )


def _revenue_kpis(tot: dict, prev: dict | None, visits: int | None = None, prev_visits: int | None = None) -> list[Kpi]:
    def k(label, key, kind="int", invert=False, hero=False):
        note, tone = _change(tot[key], prev[key] if prev else None, invert)
        if tone is None and not hero:
            note = ""  # "No data for the previous period" once, on the revenue tile
        return Kpi(label, tot[key], kind, note or None, tone, hero)  # type: ignore[arg-type]

    cash_note = f"{tot['cash'] / tot['revenue'] * 100:.0f}% of revenue" if tot["revenue"] else None
    kpis = [
        k("Revenue", "revenue", "money", hero=True),
        k("Orders", "orders"),
        k("Completed", "completed"),
        k("Cancelled", "cancelled", invert=True),
        k("Average order", "averageOrderValue", "money"),
        Kpi("Service charges", tot["serviceCharges"], "money", "Included in revenue"),
        Kpi("Cash", tot["cash"], "money", cash_note),
        Kpi("Online", tot["online"], "money"),
    ]
    if visits is not None:
        note, tone = _change(visits, prev_visits)
        note = note if tone else ""
        kpis.append(Kpi("Customer visits", visits, "int", note or None, tone))  # type: ignore[arg-type]
    else:
        kpis.append(Kpi("Still running", tot["running"], "int", "Not in revenue yet" if tot["running"] else None))
    return kpis


# ---------------------------------------------------------------- reports


# A summary PDF stays short enough to read on a phone; the Excel file and the
# detailed reports keep every row.
SUMMARY_PDF_ROWS = {"items": 25, "adjustments": 25}


async def summary(ctx: Ctx, start: date, end: date) -> Report:
    r = await _range(ctx, start, end)
    p = await _range(ctx, *_previous(start, end))
    tot, c = r["totals"], r["customers"]
    head = Sheet("Summary", kpis=_revenue_kpis(tot, p["totals"], c["visitsInPeriod"], p["customers"]["visitsInPeriod"]))
    if tot["running"]:
        head.blocks.append(Notice(
            f"{tot['running']} order{'s are' if tot['running'] > 1 else ' is'} still running and not counted in revenue yet.",
            "warning",
        ))  # fmt: skip
    head.blocks.append(_daily_table(r))
    items = Sheet("Items", [
        replace(_sales_table("Food", r["items"]["food"]), pdf_limit=SUMMARY_PDF_ROWS["items"]),
        replace(_sales_table("Drinks and beverages", r["items"]["beverage"]), pdf_limit=SUMMARY_PDF_ROWS["items"]),
        replace(_shisha_table(r["items"]["shisha"], "Shisha"), pdf_limit=SUMMARY_PDF_ROWS["items"]),
    ])  # fmt: skip
    customers = Sheet("Customers", [
        Facts("Customers", [
            ("Registered customers (end of period)", c["totalRegistered"], "int"),
            ("New customers", c["newInPeriod"], "int"),
            ("Repeat customers (2+ visits in total)", c["repeatInPeriod"], "int"),
            ("Completed visits by registered customers", c["visitsInPeriod"], "int"),
        ]),
        _frequent_table(ctx, c["frequent"]),
    ])  # fmt: skip
    # Largest differences first, so a long list still reads well in the PDF.
    biggest = sorted(r["adjustments"], key=lambda a: -abs(a["difference"]))
    adjust = Sheet("Price adjustments", [replace(
        _adjustments_table(biggest), pdf_limit=SUMMARY_PDF_ROWS["adjustments"],
        subtitle="Largest differences first. Lines sold at a price different from the menu; cancelled orders are left out.",
    )])  # fmt: skip
    return ctx.report(
        "summary", "Sales summary", t.period(start, end), f"summary_{_dates(start, end)}",
        [head, items, customers, adjust],
        note="Business dates. Revenue counts completed, paid orders only. Changes compare with the period just before.",
    )  # fmt: skip


def _frequent_table(ctx: Ctx, rows: list[dict]) -> Table:
    return Table(
        "Most frequent customers",
        [
            Column("Customer", "text", 26),
            Column("Visits in period", "int", 15),
            Column("Visits all time", "int", 15),
            Column("Last visit", "datetime", 22),
        ],
        [[f["name"], f["periodVisits"], f["visits"], ctx.local(f["lastVisitAt"])] for f in rows],
        subtitle="Top 12 by completed visits in this period",
        empty="No registered customers completed a visit in this period.",
    )


async def closing(ctx: Ctx, day: date) -> Report:
    r = _json(await ctx.conn.fetchval(_CLOSING_SQL, day))
    tot, q = r["totals"], r["quantities"]
    sheet = Sheet("Daily closing", kpis=_revenue_kpis(tot, None))
    running = r["runningOrders"]
    if running:
        names = ", ".join(f"#{o['number']} {_order_label(o)}" for o in running)
        sheet.blocks.append(Notice(
            f"{len(running)} order{'s are' if len(running) > 1 else ' is'} still running and not counted in revenue "
            f"yet: {names}. The cutoff never closes tickets automatically.",
            "warning",
        ))  # fmt: skip
    net = sum(a["difference"] for a in r["adjustments"])
    sheet.blocks.append(Facts("The day", [
        ("Day opened", ctx.local(r["startsAt"]), "datetime"),
        ("Day closes", ctx.local(r["endsAt"]), "datetime"),
        ("Food sold", q["food"], "int"),
        ("Drinks and beverages sold", q["beverage"], "int"),
        ("Shishas sold", q["shisha"], "int"),
        ("Price-adjusted lines", len(r["adjustments"]), "int"),
        ("Net price adjustment", net, "signed_money"),
    ]))  # fmt: skip
    if running:
        sheet.blocks.append(Table(
            "Running orders",
            [Column("Order", "text", 9), Column("Opened", "datetime", 22), Column("Customer or table", "text", 28),
             Column("Items", "int", 9), Column("Total so far (PKR)", "money", 17)],
            [[f"#{o['number']}", ctx.local(o["createdAt"]), _order_label(o), sum(i["quantity"] for i in o["items"]), o["total"]]
             for o in running],
        ))  # fmt: skip
    items = Sheet("Items", [
        _sales_table("Food", r["items"]["food"], "Completed orders", "No food sold."),
        _sales_table("Drinks and beverages", r["items"]["beverage"], "Completed orders", "No drinks sold."),
        _shisha_table(r["items"]["shisha"], "Shisha"),
    ])  # fmt: skip
    adjust = Sheet("Price adjustments", [_adjustments_table(r["adjustments"])])
    return ctx.report(
        "closing", "Daily closing report", t.long_day(day), f"daily-closing_{day.isoformat()}",
        [sheet, items, adjust], note="Revenue counts completed, paid orders only.",
    )  # fmt: skip


async def daily_sales(ctx: Ctx, start: date, end: date) -> Report:
    r = await _range(ctx, start, end)
    tot = r["totals"]
    days = len(r["series"]) or 1
    best = max(r["series"], key=lambda d: d["revenue"], default=None)
    kpis = [
        Kpi("Revenue", tot["revenue"], "money", hero=True),
        Kpi("Orders", tot["orders"], "int"),
        Kpi("Average per day", round(tot["revenue"] / days), "money"),
        Kpi("Best day", best["revenue"] if best and best["revenue"] else None, "money",
            t.day(date.fromisoformat(best["date"])) if best and best["revenue"] else None),
    ]  # fmt: skip
    return ctx.report(
        "daily-sales", "Daily sales", t.period(start, end), f"daily-sales_{_dates(start, end)}",
        [Sheet("Daily sales", [_daily_table(r)], kpis)],
    )  # fmt: skip


async def monthly_revenue(ctx: Ctx, start: date, end: date) -> Report:
    r = await _range(ctx, start, end)
    months: OrderedDict[str, dict] = OrderedDict()
    for d in r["series"]:
        m = months.setdefault(d["date"][:7], {"orders": 0, "revenue": 0, "cash": 0, "online": 0})
        for k in m:
            m[k] += d[k]
    tot = r["totals"]
    rows = [
        [datetime.strptime(k, "%Y-%m").strftime("%B %Y"), m["orders"], m["revenue"], m["cash"], m["online"], _share(m["cash"], m["revenue"])]
        for k, m in months.items()
    ]
    table = Table(
        "Revenue by month",
        [Column("Month", "text", 17)] + DAILY_COLUMNS[1:],
        rows,
        totals=["Total", tot["orders"], tot["revenue"], tot["cash"], tot["online"], _share(tot["cash"], tot["revenue"])],
        chart=Chart(category=0, values=[3, 4], colors=[t.INK, t.ACCENT]),
    )
    kpis = [Kpi("Revenue", tot["revenue"], "money", hero=True), Kpi("Orders", tot["orders"]),
            Kpi("Completed", tot["completed"]), Kpi("Average order", tot["averageOrderValue"], "money")]  # fmt: skip
    return ctx.report(
        "monthly-revenue", "Monthly revenue", t.period(start, end), f"monthly-revenue_{_dates(start, end)}",
        [Sheet("Monthly revenue", [table], kpis)],
    )  # fmt: skip


async def item_sales(ctx: Ctx, start: date, end: date) -> Report:
    r = await _range(ctx, start, end)
    cats = [("Food", r["items"]["food"]), ("Drinks and beverages", r["items"]["beverage"]), ("Shisha", r["items"]["shisha"])]
    total = sum(e["sales"] for _, rows in cats for e in rows)
    qty = sum(e["quantity"] for _, rows in cats for e in rows)
    table = Table(
        "Item sales",
        [Column("Category", "text", 20)] + SALES_COLUMNS,
        [[cat, e["label"], e["quantity"], e["sales"], _share(e["sales"], total)] for cat, rows in cats for e in rows],
        subtitle="Quantities and actual selling prices from completed orders",
        totals=["Total", None, qty, total, 1.0 if total else None],
        empty="No sales in this period.",
    )
    kpis = [Kpi("Item sales", total, "money", hero=True), Kpi("Items sold", qty)] + [
        Kpi(cat, sum(e["quantity"] for e in rows), "int", t.money(sum(e["sales"] for e in rows))) for cat, rows in cats if rows
    ]
    return ctx.report(
        "item-sales", "Item sales", t.period(start, end), f"item-sales_{_dates(start, end)}",
        [Sheet("Item sales", [table], kpis)],
    )  # fmt: skip


async def shisha(ctx: Ctx, start: date, end: date) -> Report:
    r = await _range(ctx, start, end)
    rows = r["items"]["shisha"]
    qty = sum(e["quantity"] for e in rows)
    sales = sum(e["sales"] for e in rows)
    mixed = sum(e["quantity"] for e in rows if "+" in e["key"])
    kpis = [
        Kpi("Shisha sales", sales, "money", hero=True),
        Kpi("Shishas served", qty),
        Kpi("Average price", round(sales / qty) if qty else 0, "money"),
        Kpi("Mixed flavors", _share(mixed, qty) or 0, "percent", f"{mixed:,} of {qty:,} shishas"),
    ]
    return ctx.report(
        "shisha", "Shisha sales", t.period(start, end), f"shisha_{_dates(start, end)}",
        [Sheet("Shishas", [_shisha_table(rows)], kpis), Sheet("Flavors", [_flavor_table(r["flavors"])])],
    )  # fmt: skip


async def payments(ctx: Ctx, start: date, end: date) -> Report:
    r = await _range(ctx, start, end)
    tot = r["totals"]
    kpis = [
        Kpi("Collected", tot["revenue"], "money", hero=True),
        Kpi("Cash", tot["cash"], "money", f"{tot['cash'] / tot['revenue'] * 100:.0f}% of the total" if tot["revenue"] else None),
        Kpi("Online", tot["online"], "money", f"{tot['online'] / tot['revenue'] * 100:.0f}% of the total" if tot["revenue"] else None),
        Kpi("Paid orders", tot["completed"]),
    ]
    return ctx.report(
        "payments", "Payment methods", t.period(start, end), f"payments_{_dates(start, end)}",
        [Sheet("Payments", [_daily_table(r, "Cash and online by day")], kpis)],
    )  # fmt: skip


async def adjustments(ctx: Ctx, start: date, end: date) -> Report:
    r = await _range(ctx, start, end)
    rows = r["adjustments"]
    net = sum(a["difference"] for a in rows)
    kpis = [
        Kpi("Net difference vs menu", net, "signed_money", hero=True),
        Kpi("Adjusted items", sum(a["quantity"] for a in rows)),
        Kpi("Given as discounts", sum(a["difference"] for a in rows if a["difference"] < 0), "signed_money"),
        Kpi("Charged above menu", sum(a["difference"] for a in rows if a["difference"] > 0), "signed_money"),
    ]
    return ctx.report(
        "adjustments", "Price adjustments", t.period(start, end), f"price-adjustments_{_dates(start, end)}",
        [Sheet("Price adjustments", [_adjustments_table(rows)], kpis)], landscape=True,
    )  # fmt: skip


_CUSTOMERS_SQL = """
SELECT c.name, c.visits, c.last_visit_at, c.created_at, coalesce(p.n, 0) AS period
FROM customers c
LEFT JOIN (SELECT customer_id, count(*) AS n FROM orders
           WHERE status = 'completed' AND discarded_at IS NULL AND customer_id IS NOT NULL
             AND business_date BETWEEN $1 AND $2
           GROUP BY 1) p ON p.customer_id = c.id
ORDER BY period DESC, c.visits DESC, c.name
"""


async def customers(ctx: Ctx, start: date, end: date) -> Report:
    r = await _range(ctx, start, end)
    c = r["customers"]
    rows = await ctx.conn.fetch(_CUSTOMERS_SQL, start, end)
    tz = ctx.tz
    table = Table(
        "Customer visits",
        [
            Column("Customer", "text", 28),
            Column("Visits in period", "int", 15),
            Column("Visits all time", "int", 15),
            Column("Last visit", "datetime", 22),
            Column("Customer since", "date", 16),
        ],
        [[x["name"], x["period"], x["visits"], x["last_visit_at"] and x["last_visit_at"].astimezone(tz),
          x["created_at"].astimezone(tz).date()] for x in rows],  # fmt: skip
        subtitle="Every registered customer, most visits in this period first. A visit is a completed order.",
        empty="No customers yet.",
    )
    kpis = [
        Kpi("Visits in period", c["visitsInPeriod"], hero=True),
        Kpi("Registered", c["totalRegistered"], note="At the end of the period"),
        Kpi("New", c["newInPeriod"], note="Added in this period"),
        Kpi("Repeat", c["repeatInPeriod"], note="2+ visits in total"),
    ]
    return ctx.report(
        "customers", "Customer visits", t.period(start, end), f"customers_{_dates(start, end)}",
        [Sheet("Customers", [table], kpis)],
    )  # fmt: skip


def _order_label(o: dict) -> str:
    parts = [o.get("customerName"), table_label(o["tableNumber"]) if o.get("tableNumber") else None]
    return ", ".join(p for p in parts if p) or "Walk-in"


def _line(ctx: Ctx, i: dict) -> str:
    if i["kind"] != "shisha":
        return f"{i['quantity']} × {i['name']}"
    tier = ctx.tiers.get(i.get("shishaTier") or "", "Shisha")
    return f"{i['quantity']} × {tier} shisha ({i['name']})"


_ORDER_TITLES = {"all": "Order history", "running": "Running orders", "completed": "Completed orders", "cancelled": "Cancelled orders"}


async def orders(
    ctx: Ctx, start: date | None, end: date | None, status: str, method: str, search: str | None
) -> Report:
    cond, args = orders_where(status, start, end, method, search)
    docs = _json(await ctx.conn.fetchval(
        f"SELECT coalesce(json_agg({ORDER} ORDER BY o.created_at DESC, o.number DESC), '[]'::json) FROM orders o WHERE {cond}",
        *args,
    ))  # fmt: skip
    rows = []
    for o in docs:  # type: ignore[union-attr]
        pay = o["payments"][0] if o["payments"] else None
        rows.append([
            f"#{o['number']}", date.fromisoformat(o["businessDate"]), ctx.local(o["createdAt"]), _order_label(o),
            o["status"], (pay["method"].capitalize() if pay else None),
            "; ".join(_line(ctx, i) for i in o["items"]), o["serviceCharge"], o["total"],
            ctx.local(o["completedAt"] or o["cancelledAt"]), o["cancellationReason"],
        ])  # fmt: skip
    completed = [o for o in docs if o["status"] == "completed"]  # type: ignore[union-attr]
    kpis = [
        Kpi("Collected", sum(o["total"] for o in completed), "money", "Completed orders", hero=True),
        Kpi("Orders", len(docs)),
        Kpi("Completed", len(completed)),
        Kpi("Cancelled", sum(1 for o in docs if o["status"] == "cancelled")),  # type: ignore[union-attr]
    ]
    table = Table(
        "Orders",
        [
            Column("Order", "text", 9),
            Column("Business date", "date", 14),
            Column("Opened", "datetime", 18),
            Column("Customer or table", "text", 20),
            Column("Status", "status", 14),
            Column("Paid by", "text", 9),
            Column("Items", "text", 40),
            Column("Service charge (PKR)", "money", 13),
            Column("Total (PKR)", "money", 13),
            Column("Closed", "datetime", 18),
            Column("Cancellation reason", "text", 20),
        ],
        rows,
        subtitle=_order_filters(status, method, search),
        totals=["Total", None, None, None, None, None, None, sum(o["serviceCharge"] for o in docs),
                sum(o["total"] for o in docs), None, None] if rows else None,  # type: ignore[union-attr]
        empty="No orders match these filters.",
        pdf_limit=PDF_ROW_LIMIT,
    )
    title = _ORDER_TITLES.get(status, "Orders")
    period = t.period(start, end) if start and end else "All dates"
    stem = f"{_slug(title)}_{_dates(start, end)}" if start and end else _slug(title)
    return ctx.report("orders", title, period, stem, [Sheet(title, [table], kpis)], landscape=True)


def _order_filters(status: str, method: str, search: str | None) -> str | None:
    parts = []
    if status != "all":
        parts.append(f"status {status}")
    if method != "all":
        parts.append(f"paid {method}")
    if search and search.strip():
        parts.append(f'matching "{search.strip()}"')
    return ("Filtered: " + ", ".join(parts)) if parts else "Newest first. Total adds every order listed, whatever its status."


EVENT_LABELS = {
    "order.created": "Order created", "item.added": "Item added", "item.quantity_changed": "Quantity changed",
    "item.removed": "Item removed", "item.price_changed": "Price changed", "payment.recorded": "Payment recorded",
    "order.completed": "Order completed", "order.cancelled": "Order cancelled", "order.updated": "Customer or table changed",
    "order.discarded": "Empty order discarded",
    "order.service_charge_changed": "Service charge changed", "customer.created": "Customer created", "customer.updated": "Customer updated",
    "menu.created": "Menu item created", "menu.updated": "Menu updated",
    "menu.deleted": "Menu item deleted", "settings.updated": "Settings updated",
    "auth.signed_in": "Signed in", "auth.signed_out": "Signed out", "auth.password_changed": "Password changed",
    "staff.created": "Staff account added", "staff.updated": "Staff account updated", "staff.password_reset": "Password reset",
}  # fmt: skip


async def audit(
    ctx: Ctx, start: date | None, end: date | None, search: str | None, type_: str | None, types: str | None,
    order_id: str | None,
) -> Report:
    cond, args = audit_where(search, type_, types, start, end, order_id)
    rows = await ctx.conn.fetch(
        f"""SELECT e.at, e.type, e.entity_label, e.actor_name, e.prev, e.next, e.details
            FROM audit_events e {cond} ORDER BY e.id DESC LIMIT 100000""",
        *args,
    )
    table = Table(
        "Activity",
        [
            Column("Time", "datetime", 19),
            Column("Event", "text", 22),
            Column("Reference", "text", 16),
            Column("By", "text", 16),
            Column("Before", "text", 22),
            Column("After", "text", 22),
            Column("Details", "text", 30),
        ],
        [[x["at"].astimezone(ctx.tz), EVENT_LABELS.get(x["type"], x["type"]), x["entity_label"], x["actor_name"],
          x["prev"], x["next"], x["details"]] for x in rows],  # fmt: skip
        subtitle="Newest first. The audit log is append-only.",
        empty="No activity matches these filters.",
        pdf_limit=PDF_ROW_LIMIT,
    )
    period = t.period(start, end) if start and end else "All dates"
    stem = f"audit-log_{_dates(start, end)}" if start and end else "audit-log"
    return ctx.report("audit", "Audit log", period, stem, [Sheet("Audit log", [table])], landscape=True)
