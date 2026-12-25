"""Render a `Report` as a styled Excel workbook (one worksheet per `Sheet`).

Each sheet opens with the report header (business, title, period, who and
when), an ember rule, then key-figure tiles and the tables. Values are real
numbers and dates with display formats, so they sort, filter and sum in Excel.
"""

from io import BytesIO

from openpyxl import Workbook
from openpyxl.chart import BarChart, Reference
from openpyxl.chart.shapes import GraphicalProperties
from openpyxl.drawing.line import LineProperties
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from . import theme as t
from .model import Facts, Kind, Kpi, Notice, Report, Sheet, Table, Value

FONT = "Calibri"
FIRST_COL = 2  # column A is a narrow margin
KPI_PER_ROW = 4
KPI_WIDTH = 19

FORMATS: dict[Kind, str] = {
    "int": "#,##0",
    "money": '"Rs" #,##0;-"Rs" #,##0;"Rs" 0',
    "signed_money": '+"Rs" #,##0;-"Rs" #,##0;"Rs" 0',
    "percent": "0.0%",
    "date": "ddd d mmm yyyy",
    "datetime": "d mmm yyyy, h:mm AM/PM",
}
NUMERIC: set[Kind] = {"int", "money", "signed_money", "percent"}


def _fill(hex_: str) -> PatternFill:
    return PatternFill("solid", start_color=hex_, end_color=hex_)


def _font(size: float = 10, color: str = t.INK, bold: bool = False, italic: bool = False) -> Font:
    return Font(name=FONT, size=size, color=color, bold=bold, italic=italic)


def _side(color: str = t.LINE, style: str = "thin") -> Side:
    return Side(style=style, color=color)


class _Writer:
    def __init__(self, ws: Worksheet, report: Report, sheet: Sheet):
        self.ws = ws
        self.report = report
        self.sheet = sheet
        self.row = 1
        tables = [b for b in sheet.blocks if isinstance(b, Table)]
        self.ncols = max([len(tb.columns) for tb in tables] + [KPI_PER_ROW if sheet.kpis else 2, 2])
        self.widths = [10.0] * self.ncols
        for tb in tables:
            for i, c in enumerate(tb.columns):
                self.widths[i] = max(self.widths[i], c.width)
        if sheet.kpis:
            for i in range(KPI_PER_ROW):
                self.widths[i] = max(self.widths[i], KPI_WIDTH)
        if any(isinstance(b, Facts) for b in sheet.blocks):
            self.widths[0] = max(self.widths[0], 30)
            self.widths[1] = max(self.widths[1], 22)

    # -------------------------------------------------------------- helpers

    def col(self, i: int) -> int:
        return FIRST_COL + i

    def cell(self, i: int, value=None, **style):
        c = self.ws.cell(row=self.row, column=self.col(i), value=value)
        for k, v in style.items():
            setattr(c, k, v)
        return c

    def span(self, value, font: Font, height: float | None = None, fill: PatternFill | None = None, wrap=False):
        """One merged line across the sheet's width."""
        self.ws.merge_cells(
            start_row=self.row, start_column=self.col(0), end_row=self.row, end_column=self.col(self.ncols - 1)
        )
        c = self.cell(0, value, font=font, alignment=Alignment(vertical="center", wrap_text=wrap))
        if fill:
            for i in range(self.ncols):
                self.ws.cell(row=self.row, column=self.col(i)).fill = fill
        if height:
            self.ws.row_dimensions[self.row].height = height
        self.row += 1
        return c

    def gap(self, height: float = 10):
        self.ws.row_dimensions[self.row].height = height
        self.row += 1

    def put(self, i: int, value: Value, kind: Kind, font: Font, fill: PatternFill | None = None, border=None):
        c = self.cell(i, _excel_value(value, kind), font=font)
        if kind in FORMATS:
            c.number_format = FORMATS[kind]
        c.alignment = Alignment(
            horizontal="right" if kind in NUMERIC else "left", vertical="center", wrap_text=kind == "text"
        )
        if fill:
            c.fill = fill
        if border:
            c.border = border
        return c

    # -------------------------------------------------------------- sections

    def header(self):
        r = self.report
        ws = self.ws
        ws.column_dimensions["A"].width = 2.5
        for i, w in enumerate(self.widths):
            ws.column_dimensions[get_column_letter(self.col(i))].width = w
        self.gap(14)
        self.span(r.business.upper(), _font(9, t.ACCENT_TEXT, bold=True), 16)
        self.span(r.title, _font(20, t.INK, bold=True), 30)
        self.span(r.period, _font(11, t.INK_2), 18)
        meta = f"Generated {t.stamp(r.generated_at)} by {r.generated_by}"
        self.span(f"{meta}  ·  {r.note}" if r.note else meta, _font(9, t.INK_3), 15)
        self.gap(6)
        self.span(None, _font(), 3, fill=_fill(t.ACCENT))
        self.gap(14)

    def kpis(self, kpis: list[Kpi]):
        per_row = 3 if len(kpis) == 9 else KPI_PER_ROW  # nine as 3 x 3, not a lone ninth
        for start in range(0, len(kpis), per_row):
            chunk = kpis[start : start + per_row]
            rows = (self.row, self.row + 1, self.row + 2)
            for i, k in enumerate(chunk):
                bg = _fill(t.INVERSE if k.hero else t.SURFACE_2)
                edge = Border(left=_side(t.SURFACE, "medium"), right=_side(t.SURFACE, "medium"))
                c = self.ws.cell(row=rows[0], column=self.col(i), value=k.label)
                c.font, c.fill, c.border = _font(9, t.INVERSE_INK_2 if k.hero else t.INK_3), bg, edge
                c.alignment = Alignment(vertical="bottom", indent=1)
                c = self.ws.cell(row=rows[1], column=self.col(i), value=_excel_value(k.value, k.kind))
                c.font = _font(18, t.INVERSE_INK if k.hero else t.INK, bold=k.hero)
                c.fill, c.border = bg, edge
                c.alignment = Alignment(horizontal="left", vertical="center", indent=1)
                if k.kind in FORMATS:
                    c.number_format = FORMATS[k.kind]
                note_color = {"up": t.SUCCESS, "down": t.DANGER}.get(k.tone or "", t.INVERSE_INK_2 if k.hero else t.INK_3)
                c = self.ws.cell(row=rows[2], column=self.col(i), value=k.note)
                c.font, c.fill, c.border = _font(8.5, note_color), bg, edge
                c.alignment = Alignment(vertical="top", indent=1)
            for r_, h in zip(rows, (20, 28, 18)):
                self.ws.row_dimensions[r_].height = h
            self.row += 3
            self.gap(8)
        self.gap(10)

    def notice(self, n: Notice):
        color, soft = (t.WARNING, t.WARNING_SOFT) if n.tone == "warning" else (t.INK_2, t.SURFACE_2)
        lines = max(1, len(n.text) // 110 + 1)
        c = self.span(n.text, _font(10, color, bold=n.tone == "warning"), 18 * lines + 6, fill=_fill(soft), wrap=True)
        c.alignment = Alignment(vertical="center", wrap_text=True, indent=1)
        self.gap(14)

    def facts(self, f: Facts):
        self.cell(0, f.title, font=_font(12, t.INK, bold=True))
        self.ws.row_dimensions[self.row].height = 20
        self.row += 1
        for label, value, kind in f.rows:
            line = Border(bottom=_side())
            self.put(0, label, "text", _font(10, t.INK_2), border=line)
            c = self.put(1, value, kind, _font(10, t.INK, bold=True), border=line)
            c.alignment = Alignment(horizontal="right", vertical="center")
            self.ws.row_dimensions[self.row].height = 18
            self.row += 1
        self.gap(16)

    def table(self, tb: Table, single: bool):
        ws = self.ws
        self.cell(0, tb.title, font=_font(13, t.INK, bold=True))
        ws.row_dimensions[self.row].height = 22
        self.row += 1
        if tb.subtitle:
            self.cell(0, tb.subtitle, font=_font(9, t.INK_3))
            self.row += 1
        self.gap(4)

        head = self.row
        for i, c in enumerate(tb.columns):
            cell = self.cell(i, c.header, font=_font(9.5, t.INVERSE_INK, bold=True), fill=_fill(t.INK))
            cell.alignment = Alignment(
                horizontal="right" if c.kind in NUMERIC else "left", vertical="center", wrap_text=True, indent=0
            )
        ws.row_dimensions[head].height = 24
        self.row += 1

        if not tb.rows:
            self.span(tb.empty, _font(10, t.INK_3, italic=True), 24)
            self.gap(18)
            return
        first = self.row
        for n, values in enumerate(tb.rows):
            fill = _fill(t.SURFACE_2) if n % 2 else None
            line = Border(bottom=_side())
            for i, (c, v) in enumerate(zip(tb.columns, values)):
                cell = self.put(i, v, c.kind, _font(10, _value_color(c.kind, v)), fill=fill, border=line)
                if c.kind == "status" and isinstance(v, str):
                    cell.value = v.capitalize()
            self.row += 1
        last = self.row - 1
        if tb.totals:
            top = Border(top=_side(t.INK, "medium"), bottom=_side(t.LINE_STRONG))
            for i, (c, v) in enumerate(zip(tb.columns, tb.totals)):
                self.put(i, v, c.kind if i else "text", _font(10, t.INK, bold=True), fill=_fill(t.SURFACE_3), border=top)
            ws.row_dimensions[self.row].height = 20
            self.row += 1

        if single:
            if not self.sheet.kpis:  # with key figures above, freezing would pin half the screen
                ws.freeze_panes = ws.cell(row=head + 1, column=1)
            ws.auto_filter.ref = f"{get_column_letter(self.col(0))}{head}:{get_column_letter(self.col(len(tb.columns) - 1))}{last}"
            ws.print_title_rows = f"{head}:{head}"
        if tb.chart and len(tb.rows) > 1:
            self.chart(tb, head, first, last)
        self.gap(20)

    def chart(self, tb: Table, head: int, first: int, last: int):
        ch = tb.chart
        bar = BarChart()
        bar.type, bar.grouping, bar.overlap, bar.gapWidth = "col", "stacked", 100, 55
        bar.height, bar.width = 7.5, max(14.0, min(30.0, 1.1 * (last - first + 1)))
        bar.legend.position = "b"
        bar.y_axis.numFmt = FORMATS["money"]
        bar.y_axis.majorGridlines.spPr = GraphicalProperties(ln=LineProperties(solidFill=t.LINE))
        bar.x_axis.delete = bar.y_axis.delete = False
        for idx, color in zip(ch.values, ch.colors):
            col = self.col(idx)
            bar.add_data(Reference(self.ws, min_col=col, min_row=head, max_row=last), titles_from_data=True)
            s = bar.series[-1]
            s.graphicalProperties.solidFill = color
            s.graphicalProperties.line.solidFill = color
        cat = self.col(ch.category)
        bar.set_categories(Reference(self.ws, min_col=cat, min_row=first, max_row=last))
        anchor = f"{get_column_letter(self.col(self.ncols) + 1)}{head}"
        self.ws.add_chart(bar, anchor)

    def write(self):
        ws = self.ws
        ws.sheet_view.showGridLines = False
        ws.sheet_view.zoomScale = 100
        self.header()
        if self.sheet.kpis:
            self.kpis(self.sheet.kpis)
        tables = [b for b in self.sheet.blocks if isinstance(b, Table)]
        for b in self.sheet.blocks:
            if isinstance(b, Table):
                self.table(b, single=len(tables) == 1)
            elif isinstance(b, Facts):
                self.facts(b)
            elif isinstance(b, Notice):
                self.notice(b)

        ps = ws.page_setup
        ps.orientation = "landscape" if self.report.landscape or self.ncols > 7 else "portrait"
        ps.paperSize = ws.PAPERSIZE_A4
        ps.fitToWidth, ps.fitToHeight = 1, 0
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.page_margins.left = ws.page_margins.right = 0.4
        ws.page_margins.top = ws.page_margins.bottom = 0.5
        ws.print_options.horizontalCentered = True
        ws.oddFooter.left.text = f"{self.report.business} · {self.report.title} · {self.report.period}"
        ws.oddFooter.left.size = ws.oddFooter.right.size = 8
        ws.oddFooter.left.color = ws.oddFooter.right.color = t.INK_3
        ws.oddFooter.right.text = "Page &P of &N"


def _excel_value(v: Value, kind: Kind):
    if v is None or v == "":
        return None
    if kind in NUMERIC and isinstance(v, (int, float)):
        return v
    if kind == "datetime" and hasattr(v, "tzinfo"):
        return v.replace(tzinfo=None)  # Excel has no time zones; values are already local
    return v


def _value_color(kind: Kind, v: Value) -> str:
    if kind == "status" and isinstance(v, str):
        return t.STATUS_COLORS.get(v, t.INK)
    if kind == "signed_money" and isinstance(v, (int, float)) and v:
        return t.ACCENT_TEXT if v < 0 else t.SUCCESS
    return t.INK


def render(report: Report) -> bytes:
    wb = Workbook()
    wb.remove(wb.active)
    used: set[str] = set()
    for sheet in report.sheets:
        name = _sheet_name(sheet.name, used)
        _Writer(wb.create_sheet(name), report, sheet).write()
    wb.properties.title = f"{report.title}, {report.period}"
    wb.properties.creator = report.business
    wb.properties.subject = report.title
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _sheet_name(name: str, used: set[str]) -> str:
    base = "".join(ch for ch in name if ch not in '[]:*?/\\')[:31] or "Sheet"
    out, n = base, 2
    while out.lower() in used:
        out = f"{base[:28]} {n}"
        n += 1
    used.add(out.lower())
    return out
