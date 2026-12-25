"""One error shape for the whole API:

    {"error": {"code": "SITE_NOT_FOUND", "message": "...", "details": {...}}}

Services raise `AppError` (or a subclass); the handlers registered in `main.py`
turn it — and FastAPI's own validation / HTTP errors — into that shape.
In Gin terms: this replaces `c.AbortWithStatusJSON(...)` scattered in handlers.
"""

import logging
from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger(__name__)


class AppError(Exception):
    status_code: int = 400
    code: str = "BAD_REQUEST"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        status_code: int | None = None,
        details: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        if status_code is not None:
            self.status_code = status_code
        self.details = details or {}
        self.headers = headers


class NotFoundError(AppError):
    status_code = 404
    code = "NOT_FOUND"


class ConflictError(AppError):
    status_code = 409
    code = "CONFLICT"


class UnauthorizedError(AppError):
    """401. Always carries `WWW-Authenticate: Bearer` (RFC 6750)."""

    status_code = 401
    code = "UNAUTHORIZED"

    def __init__(self, message: str, **kwargs: Any) -> None:
        kwargs.setdefault("headers", {"WWW-Authenticate": "Bearer"})
        super().__init__(message, **kwargs)


class ForbiddenError(AppError):
    status_code = 403
    code = "FORBIDDEN"


class LakeUnavailableError(AppError):
    """503. The Delta lakehouse is missing, unreadable, or the table/version is not there."""

    status_code = 503
    code = "LAKE_UNAVAILABLE"


class GraphUnavailableError(AppError):
    """503. Neo4j is not configured or not reachable. Never answered with substitute data."""

    status_code = 503
    code = "GRAPH_UNAVAILABLE"


class QueryNotAllowedError(AppError):
    """400. Free-form SQL / Cypher that is not a single read-only query."""

    status_code = 400
    code = "QUERY_NOT_ALLOWED"


class AgentsUnavailableError(AppError):
    """503. An optional agent framework is not installed (`uv sync --extra agents`)."""

    status_code = 503
    code = "AGENTS_UNAVAILABLE"


class AgentTimeoutError(AppError):
    status_code = 504
    code = "AGENT_TIMEOUT"


class AgentOutputInvalidError(AppError):
    """502. The model's final answer failed a deterministic check (typed output, disclaimer)."""

    status_code = 502
    code = "AGENT_OUTPUT_INVALID"


class AgentModelError(AppError):
    """502. The model provider refused or broke the agent run (bad request, malformed tool
    call). A rate limit or outage is reported as 503 CHAT_UNAVAILABLE instead."""

    status_code = 502
    code = "AGENT_MODEL_ERROR"


class AgentToolFailureError(AppError):
    """502. Every tool call of the run failed, so there is nothing true to report."""

    status_code = 502
    code = "TOOL_FAILURE"


class FieldValidationError(AppError):
    """422 for a check that needs the database (e.g. "unknown turbine class") or looks at
    several items at once (duplicate labels). Same body as FastAPI's own validation errors:
    `details.fields = [{field, message, type}]`, so clients handle both the same way.
    """

    status_code = 422
    code = "VALIDATION_ERROR"

    def __init__(self, field: str, message: str, type_: str) -> None:
        super().__init__(
            "Request validation failed.",
            details={"fields": [{"field": field, "message": message, "type": type_}]},
        )


def error_body(code: str, message: str, details: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"error": {"code": code, "message": message, "details": details or {}}}


_HTTP_CODES = {
    400: "BAD_REQUEST",
    401: "UNAUTHORIZED",
    403: "FORBIDDEN",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    409: "CONFLICT",
    422: "VALIDATION_ERROR",
    429: "RATE_LIMITED",
}


async def _app_error(_: Request, exc: AppError) -> JSONResponse:
    return JSONResponse(
        error_body(exc.code, exc.message, exc.details),
        status_code=exc.status_code,
        headers=exc.headers,
    )


async def _http_error(_: Request, exc: StarletteHTTPException) -> JSONResponse:
    code = _HTTP_CODES.get(exc.status_code, f"HTTP_{exc.status_code}")
    message = exc.detail if isinstance(exc.detail, str) else HTTPStatus(exc.status_code).phrase
    return JSONResponse(
        error_body(code, message),
        status_code=exc.status_code,
        headers=getattr(exc, "headers", None),
    )


async def _validation_error(_: Request, exc: RequestValidationError) -> JSONResponse:
    fields = [
        {
            "field": ".".join(str(p) for p in err["loc"] if p != "body"),
            "message": err["msg"],
            "type": err["type"],
        }
        for err in exc.errors()
    ]
    return JSONResponse(
        jsonable_encoder(
            error_body("VALIDATION_ERROR", "Request validation failed.", {"fields": fields})
        ),
        status_code=422,
    )


async def _unhandled_error(_: Request, exc: Exception) -> JSONResponse:
    logger.exception("unhandled error", exc_info=exc)
    return JSONResponse(
        error_body("INTERNAL_ERROR", "An unexpected error occurred."), status_code=500
    )


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(AppError, _app_error)  # type: ignore[arg-type]
    app.add_exception_handler(StarletteHTTPException, _http_error)  # type: ignore[arg-type]
    app.add_exception_handler(RequestValidationError, _validation_error)  # type: ignore[arg-type]
    app.add_exception_handler(Exception, _unhandled_error)
