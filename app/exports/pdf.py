"""Render a `Report` as a designed A4 PDF.

Page 1 opens with the logo tile, business name, title, period and an ember
rule; later pages carry a slim running header. Every page has a footer with
"Page x of y". Key figures are rounded tiles (revenue on the dark tile, as in
the app), tables have a dark header row that repeats on each page.
"""

from io import BytesIO
from math import cos, radians, sin
from xml.sax.saxutils import escape

from reportlab.graphics.charts.barcharts import VerticalBarChart
from reportlab.graphics.shapes import Drawing, Line, Rect, String
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import (
    BaseDocTemplate,
    CondPageBreak,
    Flowable,
    Frame,
    KeepTogether,
    LongTable,
    NextPageTemplate,
    PageTemplate,
    Paragraph,
    Spacer,
    Table,
    TableStyle,
)

from . import theme as t
from .model import Facts, Kind, Kpi, Notice, Report, Table as TableBlock, Value

REGULAR, BOLD = "Helvetica", "Helvetica-Bold"
NUMERIC: set[Kind] = {"int", "money", "signed_money", "percent"}
DEFAULT_PDF_LIMIT = 2000


def c(hex_: str) -> colors.Color:
    return colors.HexColor("#" + hex_)


def style(size=9, color=t.INK, bold=False, align=TA_LEFT, leading=None, space_after=0) -> ParagraphStyle:
    return ParagraphStyle(
        "s",
        fontName=BOLD if bold else REGULAR,
        fontSize=size,
        leading=leading or size * 1.28,
        textColor=c(color),
        alignment=align,
        spaceAfter=space_after,
    )


def plain(text) -> str:
    """Keep to what the built-in fonts can draw (Windows-1252)."""
    s = str(text).replace("−", "-").replace("→", "to").replace("\u00a0", " ")
    return s.encode("cp1252", errors="replace").decode("cp1252")


def safe(text) -> str:
    """`plain`, escaped for Paragraph markup."""
    return escape(plain(text))


def fmt(v: Value, kind: Kind, compact: bool = False) -> str:
    """Display text. `compact` is for table cells: dates without the weekday,
    times without the year (the period is in the page header)."""
    if v is None or v == "":
        return ""
    if kind == "int" and isinstance(v, (int, float)):
        return t.num(v)
    if kind == "money" and isinstance(v, (int, float)):
        return t.money(v)
    if kind == "signed_money" and isinstance(v, (int, float)):
        return t.signed_money(v)
    if kind == "percent" and isinstance(v, (int, float)):
        return f"{v * 100:.1f}%"
    if kind == "date" and hasattr(v, "year") and not hasattr(v, "hour"):
        return f"{v.day} {v:%b %Y}" if compact else t.day(v)  # type: ignore[union-attr,arg-type]
    if kind == "datetime" and hasattr(v, "hour"):
        return f"{v.day} {v:%b}, {t.clock(v)}" if compact else t.stamp(v)  # type: ignore[union-attr,arg-type]
    if kind == "status":
        return str(v).capitalize()
    return str(v)


def value_color(kind: Kind, v: Value) -> str:
    if kind == "status" and isinstance(v, str):
        return t.STATUS_COLORS.get(v, t.INK)
    if kind == "signed_money" and isinstance(v, (int, float)) and v:
        return t.ACCENT_TEXT if v < 0 else t.SUCCESS
    return t.INK


class TextLine(Flowable):
    """One line of text that never wraps, placed exactly like a one-line
    Paragraph of the same size and leading (baseline at height - fontSize),
    so it shares a baseline with wrapping Paragraph cells in the same row.
    Much cheaper than a Paragraph, which matters for 2,000-row tables."""

    def __init__(self, text: str, font: str, size: float, leading: float, color: colors.Color, right: bool):
        super().__init__()
        self.text, self.font, self.size, self.leading, self.color, self.right = text, font, size, leading, color, right

    def wrap(self, avail_w, avail_h):
        self.width, self.height = avail_w, self.leading
        return avail_w, self.leading

    def draw(self):
        canvas = self.canv
        canvas.setFont(self.font, self.size)
        canvas.setFillColor(self.color)
        y = self.height - self.size
        if self.right:
            canvas.drawRightString(self.width, y, self.text)
        else:
            canvas.drawString(0, y, self.text)


# ---------------------------------------------------------------- logo


def logo(size: float = 24) -> Drawing:
    """The app's logo: an ink tile with a snowflake."""
    d = Drawing(size, size)
    d.add(Rect(0, 0, size, size, rx=size * 0.3, ry=size * 0.3, fillColor=c(t.INK), strokeColor=None))
    cx = cy = size / 2
    arm, branch = size * 0.3, size * 0.1
    w = size * 0.065
    for k in range(6):
        a = radians(90 + 60 * k)
        ex, ey = cx + arm * cos(a), cy + arm * sin(a)
        d.add(Line(cx, cy, ex, ey, strokeColor=c(t.BG), strokeWidth=w, strokeLineCap=1))
        bx, by = cx + arm * 0.62 * cos(a), cy + arm * 0.62 * sin(a)
        for side in (-1, 1):
            b = a + side * radians(45)
            d.add(Line(bx, by, bx + branch * cos(b), by + branch * sin(b), strokeColor=c(t.BG), strokeWidth=w, strokeLineCap=1))
    return d


# ---------------------------------------------------------------- page decoration


def numbered_canvas(report: Report):
    class NumberedCanvas(Canvas):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self._pages = []

        def showPage(self):
            self._pages.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            total = len(self._pages)
            for state in self._pages:
                self.__dict__.update(state)
                self._decorate(total)
                super().showPage()
            super().save()

        def _decorate(self, total: int):
            w, _ = self._pagesize
            m = 16 * mm
            self.setStrokeColor(c(t.LINE))
            self.setLineWidth(0.6)
            self.line(m, 13 * mm, w - m, 13 * mm)
            self.setFont(REGULAR, 7.5)
            self.setFillColor(c(t.INK_3))
            self.drawString(m, 9 * mm, plain(f"{report.business} · {report.title} · {report.period}"))
            self.drawRightString(w - m, 9 * mm, f"Page {self._pageNumber} of {total}")

    return NumberedCanvas


def running_header(report: Report):
    def draw(canvas: Canvas, doc):
        w, h = doc.pagesize
        m = 16 * mm
        canvas.saveState()
        canvas.setFont(BOLD, 7.5)
        canvas.setFillColor(c(t.ACCENT_TEXT))
        label = report.business.upper()
        canvas.drawString(m, h - 10 * mm, plain(label))
        canvas.setFont(REGULAR, 7.5)
        canvas.setFillColor(c(t.INK_3))
        canvas.drawString(m + canvas.stringWidth(label, BOLD, 7.5) + 6, h - 10 * mm, plain(f"{report.title} · {report.period}"))
        canvas.setStrokeColor(c(t.LINE))
        canvas.setLineWidth(0.6)
        canvas.line(m, h - 12.5 * mm, w - m, h - 12.5 * mm)
        canvas.restoreState()

    return draw


# ---------------------------------------------------------------- flowables


class _Builder:
    def __init__(self, report: Report, width: float):
        self.r = report
        self.width = width
        self.story: list = []

    def header(self):
        r = self.r
        brand = Table(
            [[logo(22), Paragraph(safe(r.business.upper()), style(8.5, t.ACCENT_TEXT, bold=True))]],
            colWidths=[28, None],
            style=[("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0)],
        )
        meta = Paragraph(
            f"Generated {safe(t.stamp(r.generated_at))}<br/>by {safe(r.generated_by)}",
            style(7.5, t.INK_3, align=TA_RIGHT, leading=10),
        )
        top = Table([[brand, meta]], colWidths=[self.width * 0.6, self.width * 0.4])
        top.setStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0)])
        self.story += [
            top,
            Spacer(1, 14),
            Paragraph(safe(r.title), style(22, t.INK, bold=True, leading=26)),
            Spacer(1, 3),
            Paragraph(safe(r.period), style(11, t.INK_2, leading=14)),
        ]
        if r.note:
            self.story += [Spacer(1, 3), Paragraph(safe(r.note), style(8.5, t.INK_3))]
        rule = Drawing(self.width, 6)
        rule.add(Rect(0, 2, 36, 2.2, fillColor=c(t.ACCENT), strokeColor=None))
        rule.add(Rect(40, 2.8, self.width - 40, 0.6, fillColor=c(t.LINE), strokeColor=None))
        self.story += [Spacer(1, 10), rule, Spacer(1, 14)]

    def kpis(self, kpis: list[Kpi]):
        # Five tiles sit in one row (or rows of five), nine in three rows of three; otherwise rows of four.
        per_row = 3 if len(kpis) == 9 else 5 if len(kpis) % 5 == 0 and len(kpis) % 4 else 4
        gap = 6
        tile_w = (self.width - gap * (per_row - 1)) / per_row
        inner = tile_w - 9 - 6  # left and right padding
        pads = [(8, 1), (1, 1), (1, 8)]  # (top, bottom) for label, value, note
        rows = []
        for start in range(0, len(kpis), per_row):
            chunk = kpis[start : start + per_row]
            cells = []
            for k in chunk:
                ink = t.INVERSE_INK if k.hero else t.INK
                note_color = {"up": t.SUCCESS, "down": t.DANGER}.get(k.tone or "", t.INVERSE_INK_2 if k.hero else t.INK_3)
                value = plain(fmt(k.value, k.kind))
                # Shrink a long figure to fit the tile on one line rather than wrap it.
                size = 15 if k.hero else 14
                while size > 9 and stringWidth(value, BOLD if k.hero else REGULAR, size) > inner:
                    size -= 0.5
                cells.append([
                    Paragraph(safe(k.label), style(7.5, t.INVERSE_INK_2 if k.hero else t.INK_3)),
                    Paragraph(escape(value).replace(" ", "&nbsp;"), style(size, ink, bold=k.hero, leading=18)),
                    Paragraph(safe(k.note) if k.note else "&nbsp;", style(7, note_color)),
                ])
            # Every tile in the row gets the same row heights, so the row is even.
            heights = [
                max(cell[i].wrap(inner, 1000)[1] for cell in cells) + top + bottom
                for i, (top, bottom) in enumerate(pads)
            ]
            row = []
            for k, cell in zip(chunk, cells):
                tile = Table([[x] for x in cell], colWidths=[tile_w], rowHeights=heights)
                tile.setStyle([
                    ("BACKGROUND", (0, 0), (-1, -1), c(t.INVERSE if k.hero else t.SURFACE_2)),
                    ("ROUNDEDCORNERS", [7, 7, 7, 7]),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 9),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                    *[("TOPPADDING", (0, i), (-1, i), top) for i, (top, _) in enumerate(pads)],
                    *[("BOTTOMPADDING", (0, i), (-1, i), bottom) for i, (_, bottom) in enumerate(pads)],
                ])  # fmt: skip
                row += [tile, ""]
            row += [""] * (per_row * 2 - len(row))
            rows.append(row[: per_row * 2 - 1])
        widths = []
        for i in range(per_row):
            widths += [tile_w, gap]
        grid = Table(rows, colWidths=widths[:-1])
        grid.setStyle([
            ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), gap),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ])  # fmt: skip
        self.story += [grid, Spacer(1, 12)]

    def heading(self, title: str, subtitle: str | None) -> list:
        out = [Paragraph(safe(title), style(12.5, t.INK, bold=True, leading=16))]
        if subtitle:
            out += [Spacer(1, 1), Paragraph(safe(subtitle), style(8, t.INK_3))]
        return out + [Spacer(1, 7)]

    def notice(self, n: Notice):
        color, soft = (t.WARNING, t.WARNING_SOFT) if n.tone == "warning" else (t.INK_2, t.SURFACE_2)
        box = Table([[Paragraph(safe(n.text), style(8.5, color, bold=n.tone == "warning", leading=12))]], colWidths=[self.width])
        box.setStyle([
            ("BACKGROUND", (0, 0), (-1, -1), c(soft)), ("ROUNDEDCORNERS", [6, 6, 6, 6]),
            ("LEFTPADDING", (0, 0), (-1, -1), 10), ("RIGHTPADDING", (0, 0), (-1, -1), 10),
            ("TOPPADDING", (0, 0), (-1, -1), 7), ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ])  # fmt: skip
        self.story += [box, Spacer(1, 14)]

    def facts(self, f: Facts):
        w = min(self.width, 300)
        data = [
            [Paragraph(safe(label), style(9, t.INK_2)), Paragraph(safe(fmt(v, kind)), style(9, t.INK, bold=True, align=TA_RIGHT))]
            for label, v, kind in f.rows
        ]
        tb = Table(data, colWidths=[w * 0.6, w * 0.4], hAlign="LEFT")
        tb.setStyle([
            ("LINEBELOW", (0, 0), (-1, -1), 0.5, c(t.LINE)),
            ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ])  # fmt: skip
        self.story += [KeepTogether(self.heading(f.title, None) + [tb]), Spacer(1, 16)]

    def chart(self, tb: TableBlock) -> list:
        ch = tb.chart
        assert ch is not None
        rows = tb.rows
        h = 130
        d = Drawing(self.width, h + 22)
        bc = VerticalBarChart()
        bc.x, bc.y, bc.width, bc.height = 44, 18, self.width - 50, h - 10
        bc.data = [[float(r[i] or 0) for r in rows] for i in ch.values]
        bc.categoryAxis.style = "stacked"
        step = max(1, len(rows) // 14)
        names = []
        for n, r in enumerate(rows):
            v = r[ch.category]
            label = f"{v.day} {v:%b}" if hasattr(v, "day") else str(v)
            names.append(label if n % step == 0 else "")
        bc.categoryAxis.categoryNames = names
        bc.categoryAxis.labels.fontName = REGULAR
        bc.categoryAxis.labels.fontSize = 6.5
        bc.categoryAxis.labels.fillColor = c(t.INK_3)
        bc.categoryAxis.strokeColor = c(t.LINE_STRONG)
        bc.categoryAxis.tickDown = 0
        bc.valueAxis.labels.fontName = REGULAR
        bc.valueAxis.labels.fontSize = 6.5
        bc.valueAxis.labels.fillColor = c(t.INK_3)
        bc.valueAxis.strokeColor = None
        bc.valueAxis.gridStrokeColor = c(t.LINE)
        bc.valueAxis.visibleGrid = True
        bc.valueAxis.valueMin = 0
        bc.valueAxis.labelTextFormat = lambda v: "0" if not v else (f"{v / 1000:,.0f}k" if v >= 1000 else f"{v:,.0f}")
        bc.barSpacing = 0
        bc.groupSpacing = max(2, int(bc.width / max(len(rows), 1) * 0.35))
        for i, color in enumerate(ch.colors):
            bc.bars[i].fillColor = c(color.lstrip("#"))
            bc.bars[i].strokeColor = None
        d.add(bc)
        x = 44
        for i, color in zip(ch.values, ch.colors):
            name = tb.columns[i].header.replace(" (PKR)", "")
            d.add(Rect(x, h + 12, 7, 7, rx=1.5, ry=1.5, fillColor=c(color.lstrip("#")), strokeColor=None))
            d.add(String(x + 10, h + 13, name, fontName=REGULAR, fontSize=7.5, fillColor=c(t.INK_2)))
            x += 20 + len(name) * 4.2
        return [d, Spacer(1, 8)]

    def table(self, tb: TableBlock):
        head = self.heading(tb.title, tb.subtitle)
        if not tb.rows:
            empty = Paragraph(safe(tb.empty), style(9, t.INK_3))
            self.story += [KeepTogether(head + [empty]), Spacer(1, 16)]
            return
        limit = tb.pdf_limit or DEFAULT_PDF_LIMIT
        rows = tb.rows[:limit]

        weights = [col.width for col in tb.columns]
        scale = self.width / sum(weights)
        widths = [w * scale for w in weights]
        head_style = style(7.5, t.INVERSE_INK, bold=True, leading=9)
        data = [[
            Paragraph(safe(col.header), ParagraphStyle("h", parent=head_style, alignment=TA_RIGHT if col.kind in NUMERIC else TA_LEFT))
            for col in tb.columns
        ]]  # fmt: skip
        cmds: list = [
            ("BACKGROUND", (0, 0), (-1, 0), c(t.INK)),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4.5),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ("TOPPADDING", (0, 0), (-1, 0), 6),
            ("BOTTOMPADDING", (0, 0), (-1, 0), 6),
            ("LINEBELOW", (0, 1), (-1, -1), 0.4, c(t.LINE)),
        ]
        # Every body cell is 8 pt text with 10 pt leading, drawn as a Paragraph
        # (text that may wrap) or a TextLine placed like one, so text in all
        # columns of a row shares one baseline.
        styles: dict[tuple, ParagraphStyle] = {}

        def cell(text: str, col_kind: Kind, color: str, bold=False) -> Flowable:
            right = col_kind in NUMERIC
            # Numbers, statuses, dates and single words never wrap.
            if col_kind != "text" or (len(text) <= 14 and " " not in text):
                return TextLine(plain(text), BOLD if bold else REGULAR, 8, 10, c(color), right)
            key = (right, color, bold)
            if key not in styles:
                styles[key] = style(8, color, bold=bold, align=TA_RIGHT if right else TA_LEFT, leading=10)
            return Paragraph(safe(text), styles[key])

        for n, values in enumerate(rows, start=1):
            data.append([
                cell(fmt(v, col.kind, compact=True), col.kind, value_color(col.kind, v)) for col, v in zip(tb.columns, values)
            ])
            if n % 2 == 0:
                cmds.append(("BACKGROUND", (0, n), (-1, n), c(t.SURFACE_2)))
        if tb.totals:
            n = len(data)
            data.append([
                cell(fmt(v, col.kind, compact=True) if i else str(v or ""), col.kind if i else "text", t.INK, bold=True)
                for i, (col, v) in enumerate(zip(tb.columns, tb.totals))
            ])  # fmt: skip
            cmds += [
                ("BACKGROUND", (0, n), (-1, n), c(t.SURFACE_3)),
                ("LINEABOVE", (0, n), (-1, n), 1, c(t.INK)),
                ("TOPPADDING", (0, n), (-1, n), 5.5),
                ("BOTTOMPADDING", (0, n), (-1, n), 5.5),
            ]
        table = LongTable(data, colWidths=widths, repeatRows=1)
        table.setStyle(TableStyle(cmds))

        lead = head + (self.chart(tb) if tb.chart and len(rows) > 1 else [])
        self.story += [CondPageBreak(120), *lead[:-1], KeepTogether([lead[-1]]), table]
        if len(tb.rows) > limit:
            self.story += [
                Spacer(1, 5),
                Paragraph(safe(f"Showing {limit:,} of {len(tb.rows):,} rows. The Excel file has all of them."), style(7.5, t.INK_3)),
            ]
        self.story.append(Spacer(1, 18))

    def build(self) -> list:
        self.header()
        for n, sheet in enumerate(self.r.sheets):
            if n and (sheet.kpis or len(self.r.sheets) > 1):
                self.story.append(CondPageBreak(200))
            if sheet.kpis:
                self.kpis(sheet.kpis)
            for b in sheet.blocks:
                if isinstance(b, TableBlock):
                    self.table(b)
                elif isinstance(b, Facts):
                    self.facts(b)
                elif isinstance(b, Notice):
                    self.notice(b)
        return self.story


def render(report: Report) -> bytes:
    size = landscape(A4) if report.landscape else A4
    buf = BytesIO()
    m = 16 * mm
    doc = BaseDocTemplate(
        buf,
        pagesize=size,
        leftMargin=m,
        rightMargin=m,
        topMargin=14 * mm,
        bottomMargin=18 * mm,
        title=f"{report.title}, {report.period}",
        author=report.business,
        subject=report.title,
        creator=report.business,
    )
    w, h = size
    first = Frame(m, 18 * mm, w - 2 * m, h - 14 * mm - 18 * mm, id="first", leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
    later = Frame(m, 18 * mm, w - 2 * m, h - 18 * mm - 18 * mm, id="later", leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
    doc.addPageTemplates([
        PageTemplate(id="first", frames=[first], autoNextPageTemplate="later"),
        PageTemplate(id="later", frames=[later], onPage=running_header(report)),
    ])  # fmt: skip
    story = [NextPageTemplate("later"), *_Builder(report, w - 2 * m).build()]
    doc.build(story, canvasmaker=numbered_canvas(report))
    return buf.getvalue()
