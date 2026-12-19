from typing import Any

import orjson
from starlette.responses import Response


class JSON(Response):
    """orjson-backed JSON response (several times faster than the stdlib)."""

    media_type = "application/json"

    def render(self, content: Any) -> bytes:
        return orjson.dumps(content, option=orjson.OPT_NON_STR_KEYS)


class RawJSON(Response):
    """A JSON document already serialised by Postgres: sent as-is."""

    media_type = "application/json"

    def render(self, content: Any) -> bytes:
        if isinstance(content, bytes):
            return content
        return content.encode() if content is not None else b"null"
