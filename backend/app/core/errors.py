"""One error envelope for the whole API (spec 5.9)."""
from __future__ import annotations

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from .context import get_ctx

log = logging.getLogger("treasuryhub")


class AppError(Exception):
    status = 400
    code = "bad_request"

    def __init__(self, message: str, *, code: str | None = None, status: int | None = None,
                 field_errors: list[dict] | None = None, extra: dict | None = None):
        super().__init__(message)
        self.message = message
        if code:
            self.code = code
        if status:
            self.status = status
        self.field_errors = field_errors or []
        self.extra = extra or {}


class NotFound(AppError):
    status = 404
    code = "not_found"


class Forbidden(AppError):
    status = 403
    code = "forbidden"


class Unauthorized(AppError):
    status = 401
    code = "unauthorized"


class Conflict(AppError):
    status = 409
    code = "conflict"


class ValidationFailed(AppError):
    status = 422
    code = "validation_failed"


def envelope(code: str, message: str, field_errors=None, extra=None) -> dict:
    body = {"error": {"code": code, "message": message, "field_errors": field_errors or [],
                      "correlation_id": get_ctx().correlation_id}}
    if extra:
        body["error"].update(extra)
    return body


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _app_error(request: Request, exc: AppError):
        return JSONResponse(envelope(exc.code, exc.message, exc.field_errors, exc.extra), status_code=exc.status)

    @app.exception_handler(RequestValidationError)
    async def _validation(request: Request, exc: RequestValidationError):
        fes = []
        for e in exc.errors():
            loc = [str(x) for x in e.get("loc", []) if x not in ("body", "query", "path")]
            fes.append({"field": ".".join(loc), "message": e.get("msg", "Invalid value")})
        return JSONResponse(envelope("validation_failed", "Some fields need attention.", fes), status_code=422)

    @app.exception_handler(StarletteHTTPException)
    async def _http(request: Request, exc: StarletteHTTPException):
        return JSONResponse(envelope("http_" + str(exc.status_code), str(exc.detail)), status_code=exc.status_code)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):
        log.exception("unhandled error", extra={"correlation_id": get_ctx().correlation_id})
        return JSONResponse(envelope("internal_error", "Something went wrong on our side. Try again, and quote the reference if it keeps happening."), status_code=500)
