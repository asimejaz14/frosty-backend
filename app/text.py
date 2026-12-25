import re

_WS = re.compile(r"\s+")
_NUMBERED_TABLE = re.compile(r"[0-9]\S*")
# Plain handles ("areeba") or email addresses ("adeel@frosty.com").
USERNAME_RE = re.compile(r"^[a-z0-9._@+-]{3,64}$")


def clean(value: str | None) -> str:
    """Trim and collapse internal whitespace."""
    return _WS.sub(" ", value or "").strip()


def table_label(table: str) -> str:
    """"5" -> "Table 5"; a table stored with its area already reads well: "Inside 5"."""
    return f"Table {table}" if _NUMBERED_TABLE.fullmatch(table) else table


def initials_of(name: str) -> str:
    return "".join(p[0].upper() for p in name.split()[:2])


def like_pattern(term: str) -> str:
    """Substring LIKE pattern with user input escaped."""
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"
