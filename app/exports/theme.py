"""The Frosty Terrace light palette, copied from the frontend's
`src/app/theme.css` (`:root`). Exported files always use the light theme:
they are printed and read on white."""

from datetime import date, datetime

INK = "141716"
INK_2 = "555B58"
INK_3 = "6F7572"
LINE = "E1E4DF"
LINE_STRONG = "CFD3CD"
BG = "EFF1EE"
SURFACE = "FBFCFA"
SURFACE_2 = "F4F5F3"
SURFACE_3 = "E9EBE7"
ACCENT = "E2552A"
ACCENT_SOFT = "FBE8E0"
ACCENT_TEXT = "B03C15"
SUCCESS = "18805A"
SUCCESS_SOFT = "E0F2E9"
DANGER = "C83737"
DANGER_SOFT = "FAE5E4"
WARNING = "A86A12"
WARNING_SOFT = "F8EED8"
INVERSE = "161A19"
INVERSE_INK = "EEF0EC"
INVERSE_INK_2 = "9DA49F"

STATUS_COLORS = {"completed": SUCCESS, "cancelled": DANGER, "running": WARNING}

# ---------------------------------------------------------------- text formats (PDF and labels)


def num(n: float | int) -> str:
    return f"{round(n):,}"


def money(n: float | int) -> str:
    n = round(n)
    return f"-Rs {abs(n):,}" if n < 0 else f"Rs {n:,}"


def signed_money(n: float | int) -> str:
    n = round(n)
    return f"+Rs {n:,}" if n > 0 else money(n)


def day(d: date) -> str:
    return f"{d:%a} {d.day} {d:%b %Y}"


def long_day(d: date) -> str:
    return f"{d:%A} {d.day} {d:%B %Y}"


def clock(dt: datetime) -> str:
    return f"{dt.hour % 12 or 12}:{dt:%M} {'AM' if dt.hour < 12 else 'PM'}"


def stamp(dt: datetime) -> str:
    return f"{dt.day} {dt:%b %Y}, {clock(dt)}"


def period(start: date, end: date) -> str:
    """"20 December 2026", "14–20 December 2026", "28 Nov – 4 Dec 2026"."""
    if start == end:
        return long_day(start)
    if (start.year, start.month) == (end.year, end.month):
        return f"{start.day}–{end.day} {end:%B %Y}"
    if start.year == end.year:
        return f"{start.day} {start:%b} – {end.day} {end:%b %Y}"
    return f"{start.day} {start:%b %Y} – {end.day} {end:%b %Y}"
