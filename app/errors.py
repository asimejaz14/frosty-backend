"""Error contract: every non-2xx body is {"message": str, "code"?: str, "fields"?: {}}.

`message` is shown to staff as-is, so it is always a plain sentence.
"""

import logging

import asyncpg
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException

from .responses import JSON

log = logging.getLogger("frosty")


class ApiError(Exception):
    def __init__(self, status: int, message: str, code: str | None = None, fields: dict | None = None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.code = code
        self.fields = fields


def bad_request(message: str, code: str = "VALIDATION", fields: dict | None = None) -> ApiError:
    return ApiError(422, message, code, fields)


def not_found(message: str) -> ApiError:
    return ApiError(404, message, "NOT_FOUND")


def conflict(message: str, code: str = "CONFLICT", fields: dict | None = None) -> ApiError:
    return ApiError(409, message, code, fields)


def unauthorized(message: str = "Your session has ended. Sign in again.", code: str = "UNAUTHORIZED") -> ApiError:
    return ApiError(401, message, code)


def _body(message: str, code: str | None, fields: dict | None = None) -> dict:
    body: dict = {"message": message}
    if code:
        body["code"] = code
    if fields:
        body["fields"] = fields
    return body


_FIELD_LABELS = {
    "basePrice": "Price",
    "unitPrice": "Price",
    "amountReceived": "Amount received",
    "dayStartHour": "Business day start",
    "categoryId": "Category",
    "menuItemId": "Menu item",
    "flavorIds": "Flavors",
    "imageUrl": "Image URL",
    "newPassword": "New password",
    "currentPassword": "Current password",
}


def _label(field: str) -> str:
    if field in _FIELD_LABELS:
        return _FIELD_LABELS[field]
    words = "".join(" " + c.lower() if c.isupper() else c for c in field).strip()
    return words[:1].upper() + words[1:]


def install(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(_: Request, exc: ApiError):
        return JSON(_body(exc.message, exc.code, exc.fields), status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError):
        fields: dict[str, str] = {}
        first = "The request is not valid"
        for i, err in enumerate(exc.errors()):
            loc = [str(p) for p in err.get("loc", ()) if p not in ("body", "query", "path")]
            # Custom validators raise ValueError("...") whose text is already a sentence.
            msg = str(err.get("ctx", {}).get("error") or err.get("msg", "is invalid"))
            if err.get("type") == "missing":
                msg = "is required"
            key = ".".join(loc) or "body"
            if loc and not msg[:1].isupper():
                text = f"{_label(loc[-1] if not loc[-1].isdigit() else loc[0])} {msg}"
            else:
                text = msg
            fields.setdefault(key, text)
            if i == 0:
                first = text[:1].upper() + text[1:]
        return JSON(_body(first, "VALIDATION", fields), status_code=422)

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException):
        message = exc.detail if isinstance(exc.detail, str) else "Request failed"
        if exc.status_code == 404 and message == "Not Found":
            message = "Not found"
        return JSON(_body(message, None), status_code=exc.status_code, headers=getattr(exc, "headers", None))

    @app.exception_handler(asyncpg.exceptions.CheckViolationError)
    async def _check(_: Request, exc: asyncpg.exceptions.CheckViolationError):
        log.warning("check violation: %s", exc)
        return JSON(_body("Some values are not valid", "CONSTRAINT"), status_code=422)

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, exc: Exception):
        log.exception("unhandled error", exc_info=exc)
        return JSON(_body("Something went wrong on the server. Please try again.", "INTERNAL"), status_code=500)
