"""A report as a renderer-neutral document.

Builders (`builders.py`) turn API data into a `Report`; `xlsx.py` and
`pdf.py` render the same `Report`, so the Excel and PDF versions of a report
always hold the same figures.
"""

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Literal

# How a value is shown. Money is whole rupees.
Kind = Literal["text", "int", "money", "signed_money", "percent", "date", "datetime", "status"]
Value = str | int | float | date | datetime | None


@dataclass(slots=True)
class Column:
    header: str
    kind: Kind = "text"
    width: float = 14  # Excel characters; the PDF uses it as a relative weight


@dataclass(slots=True)
class Chart:
    """Stacked bars over a table's rows: one bar per row, one stack per value column."""

    category: int  # column index of the bar labels
    values: list[int]  # column indexes of the stacked series
    colors: list[str]  # hex, one per series


@dataclass(slots=True)
class Table:
    title: str
    columns: list[Column]
    rows: list[list[Value]]
    subtitle: str | None = None
    totals: list[Value] | None = None  # bold last row ("Total" in the first column)
    empty: str = "Nothing in this period."
    chart: Chart | None = None
    pdf_limit: int | None = None  # rows shown in the PDF; the Excel file has them all


@dataclass(slots=True)
class Kpi:
    label: str
    value: Value
    kind: Kind = "int"
    note: str | None = None
    tone: Literal["up", "down", "flat"] | None = None  # colours the note
    hero: bool = False  # the dark tile (revenue)


@dataclass(slots=True)
class Facts:
    """A short list of label / value pairs."""

    title: str
    rows: list[tuple[str, Value, Kind]]


@dataclass(slots=True)
class Notice:
    text: str
    tone: Literal["warning", "info"] = "info"


Block = Table | Facts | Notice


@dataclass(slots=True)
class Sheet:
    """A worksheet in Excel; a run of sections in the PDF."""

    name: str
    blocks: list[Block] = field(default_factory=list)
    kpis: list[Kpi] = field(default_factory=list)


@dataclass(slots=True)
class Report:
    id: str
    title: str
    period: str  # "14–20 December 2026", "Saturday 20 December 2026"
    business: str
    generated_at: datetime  # local time of the business
    generated_by: str
    sheets: list[Sheet]
    file_stem: str
    landscape: bool = False
    note: str | None = None  # one line under the title
