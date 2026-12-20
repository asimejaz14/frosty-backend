"""Designed Excel and PDF files for every report and list.

One route, `GET /exports/{report}?format=pdf|xlsx`, takes the same filters as
the screen it comes from. Files are built in memory on a worker thread and
sent as an attachment; nothing is stored on the server.
"""

from datetime import date
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Query, Response
from starlette.concurrency import run_in_threadpool

from ..deps import Conn, CurrentActor
from ..errors import bad_request
from ..exports import builders, pdf, xlsx
from .orders import MethodFilter, OrderStatusFilter
from .reports import _check_range

router = APIRouter(prefix="/exports", tags=["exports"])

ReportId = Literal[
    "summary", "closing", "daily-sales", "monthly-revenue", "item-sales", "shisha",
    "payments", "adjustments", "customers", "orders", "audit",
]  # fmt: skip
RANGE_REPORTS = {
    "summary": builders.summary,
    "daily-sales": builders.daily_sales,
    "monthly-revenue": builders.monthly_revenue,
    "item-sales": builders.item_sales,
    "shisha": builders.shisha,
    "payments": builders.payments,
    "adjustments": builders.adjustments,
    "customers": builders.customers,
}
MEDIA = {
    "pdf": "application/pdf",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}


@router.get("/{report}", summary="Download a report or list as a designed PDF or Excel file")
async def export(
    report: ReportId,
    actor: CurrentActor,
    conn: Conn,
    format: Literal["pdf", "xlsx"] = "pdf",
    from_: date | None = Query(default=None, alias="from"),
    to: date | None = None,
    businessDate: date | None = None,
    # orders
    status: OrderStatusFilter = "all",
    method: MethodFilter = "all",
    search: str | None = Query(default=None, max_length=200),
    # audit
    type: str | None = Query(default=None, max_length=40),
    types: str | None = Query(default=None, max_length=1000),
    orderId: str | None = Query(default=None, max_length=64),
):
    if (from_ is None) != (to is None):
        raise bad_request("Send both from and to, or neither")
    if from_ and to:
        _check_range(from_, to)

    ctx = await builders.context(conn, actor.name)
    if report == "closing":
        day = businessDate or to
        if day is None:
            raise bad_request("Choose a business date")
        doc = await builders.closing(ctx, day)
    elif report == "orders":
        doc = await builders.orders(ctx, from_, to, status, method, search)
    elif report == "audit":
        doc = await builders.audit(ctx, from_, to, search, type, types, orderId)
    else:
        if not (from_ and to):
            raise bad_request("Choose a date range")
        doc = await RANGE_REPORTS[report](ctx, from_, to)

    render = pdf.render if format == "pdf" else xlsx.render
    body = await run_in_threadpool(render, doc)
    name = f"{doc.file_stem}.{format}"
    return Response(
        body,
        media_type=MEDIA[format],
        headers={
            "Content-Disposition": f"attachment; filename=\"{name}\"; filename*=UTF-8''{quote(name)}",
            "Cache-Control": "no-store",
        },
    )
