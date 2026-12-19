import re

_WS = re.compile(r"\s+")
# Plain handles ("areeba") or email addresses ("adeel@frosty.com").
USERNAME_RE = re.compile(r"^[a-z0-9._@+-]{3,64}$")


def clean(value: str | None) -> str:
    """Trim and collapse internal whitespace."""
    return _WS.sub(" ", value or "").strip()


def initials_of(name: str) -> str:
    return "".join(p[0].upper() for p in name.split()[:2])


def like_pattern(term: str) -> str:
    """Substring LIKE pattern with user input escaped."""
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"
