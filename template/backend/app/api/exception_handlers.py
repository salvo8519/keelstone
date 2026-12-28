"""Exception handlers for FastAPI application.

These handlers convert domain exceptions to proper HTTP responses.
WebSocket connections that raise an ``AppException`` before ``accept()`` are
handled too — Starlette closes the socket with 403 and we just log the
incident; we cannot return an HTTP body for a non-HTTP scope.
"""

import json
import logging
from collections.abc import Sequence
from typing import Any

from fastapi import FastAPI
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError, WebSocketRequestValidationError
from fastapi.responses import JSONResponse
from starlette.requests import HTTPConnection
from starlette.status import WS_1008_POLICY_VIOLATION
from starlette.websockets import WebSocket

from starlette.exceptions import HTTPException as StarletteHTTPException

from sqlalchemy.exc import DBAPIError

from app.core.exceptions import (
    AppException,
    AuthorizationError,
    DatabaseBusyError,
    DatabaseConflictError,
    ValidationError,
)
from app.core.i18n import N_
from app.core.log_privacy import CLIENT_ERROR_FIELDS, LOGGED_ERROR_FIELDS, error_fields, private_url
from app.core.problems import problem_response
from app.db.results import (
    LOCK_NOT_AVAILABLE,
    QUERY_CANCELED,
    refused_by_database,
    sqlstate,
    unstorable_text,
)

# Keelstone: messages of the framework's own errors, so that they are translated too.
FRAMEWORK_MESSAGES = (
    N_("Not authenticated"),
    N_("Not Found"),
    N_("Method Not Allowed"),
)

logger = logging.getLogger(__name__)


def _route_template(conn: HTTPConnection) -> str:
    """The path of ``conn`` with each segment that is the value of a path parameter written as
    the parameter's name. The route object of a nested router knows only its own part of the
    path, so the template is rebuilt from the path and the parameters matched."""
    names = {str(value): name for name, value in (conn.scope.get("path_params") or {}).items()}
    segments = [f"{{{names[segment]}}}" if segment in names else segment for segment in conn.url.path.split("/")]
    return private_url("/".join(segments))


def _connection_meta(conn: HTTPConnection) -> dict[str, Any]:
    """Common log fields shared by HTTP requests and WebSocket connections.

    ``method`` exists only on HTTP ``Request`` — for WebSockets we surface the
    scope type so log filters can still distinguish the two.

    Keelstone (#108): the path is written as its route template
    (``/api/v1/conversations/shared/{token}``), never with the values of its parameters, which
    may be credentials, and without the credentials ``private_url`` knows.
    """
    return {
        "path": _route_template(conn),
        "method": getattr(conn, "method", None) or conn.scope.get("type", "unknown"),
    }


def _is_websocket(conn: HTTPConnection) -> bool:
    return conn.scope.get("type") == "websocket"


async def app_exception_handler(
    request: HTTPConnection, exc: AppException
) -> JSONResponse | None:
    """Handle application exceptions for both HTTP and WebSocket scopes.

    Logs 5xx errors as errors and 4xx as warnings. Returns a JSON response
    for HTTP scopes; returns ``None`` for WebSocket scopes (Starlette will
    close the socket on its own).
    """
    log_extra = {
        "error_code": exc.code,
        "status_code": exc.status_code,
        "details": exc.details,
        **_connection_meta(request),
    }

    if exc.status_code >= 500:
        logger.error("%s: %s", exc.code, exc.message, extra=log_extra)
    else:
        logger.warning("%s: %s", exc.code, exc.message, extra=log_extra)

    if _is_websocket(request):
        return None

    headers: dict[str, str] = dict(exc.headers or {})
    if exc.status_code == 401:
        headers["WWW-Authenticate"] = "Bearer"

    # Keelstone: Problem Details (RFC 9457) with a translated detail (app/core/problems.py).
    return problem_response(
        status=exc.status_code,
        code=exc.code,
        detail=exc.message,
        details=exc.details,
        request_id=getattr(request.state, "request_id", None),
        headers=headers,
    )


async def request_validation_handler(request: HTTPConnection, exc: RequestValidationError) -> JSONResponse:
    """Keelstone (#108): FastAPI's 422 without the values the client sent. Each failure keeps
    ``loc``, ``msg`` and ``type`` and loses ``input`` and ``ctx`` (app/core/log_privacy.py), so a
    proxy or an access log that records response bodies never holds a password or a token."""
    return JSONResponse(
        status_code=422,
        content={"detail": jsonable_encoder(error_fields(exc.errors(), CLIENT_ERROR_FIELDS))},
    )


# RFC 6455: the reason of a close frame has at most 123 bytes (125 less the code); a longer one
# fails the close in the server's WebSocket library.
WS_CLOSE_REASON_MAX_BYTES = 123
WS_VALIDATION_REASON = "Request validation failed"


def _close_reason(errors: Sequence[Any]) -> str:
    """The failures as compact JSON, with their messages when they fit a close frame, without
    them otherwise, and a fixed text when even that does not fit: never a cut list."""
    for fields in (CLIENT_ERROR_FIELDS, LOGGED_ERROR_FIELDS):
        reason = json.dumps(jsonable_encoder(error_fields(errors, fields)), separators=(",", ":"))
        if len(reason.encode()) <= WS_CLOSE_REASON_MAX_BYTES:
            return reason
    return WS_VALIDATION_REASON


async def websocket_validation_handler(websocket: WebSocket, exc: WebSocketRequestValidationError) -> None:
    """Keelstone (#108): FastAPI's close of a WebSocket refused by validation (policy violation,
    1008), with a reason that carries no value the client sent (``CLIENT_ERROR_FIELDS``) and fits
    a close frame. FastAPI's own reason was the list of failures with their input, and not text."""
    await websocket.close(code=WS_1008_POLICY_VIOLATION, reason=_close_reason(exc.errors()))


async def unhandled_exception_handler(
    request: HTTPConnection, exc: Exception
) -> JSONResponse | None:
    """Handle unexpected exceptions.

    Logs the full exception but returns a generic error to the client
    to avoid leaking sensitive information.
    """
    logger.exception("Unhandled exception", extra=_connection_meta(request))

    if _is_websocket(request):
        return None

    return problem_response(
        status=500,
        code="INTERNAL_ERROR",
        detail=N_("An unexpected error occurred"),
        request_id=getattr(request.state, "request_id", None),
    )


async def http_exception_handler(
    request: HTTPConnection, exc: StarletteHTTPException
) -> JSONResponse | None:
    """Keelstone: errors raised by the framework (401 of the OAuth2 scheme, unknown routes)
    as Problem Details too. A non-string detail keeps the framework's response."""
    if _is_websocket(request):
        return None
    if not isinstance(exc.detail, str):
        return JSONResponse(
            status_code=exc.status_code, content={"detail": exc.detail}, headers=exc.headers
        )
    return problem_response(
        status=exc.status_code,
        code=f"HTTP_{exc.status_code}",
        detail=exc.detail,
        request_id=getattr(request.state, "request_id", None),
        headers=dict(exc.headers or {}),
    )


# Keelstone: SQLSTATE of a statement stopped by lock_timeout (lock_not_available) or by
# statement_timeout (query_canceled), the limits of the application login (app/db/session.py).
DATABASE_BUSY_STATES = frozenset({LOCK_NOT_AVAILABLE, QUERY_CANCELED})


# Keelstone (block B): SQLSTATE of a transaction the database ended to break a deadlock.
DEADLOCK_STATE = "40P01"


def _sqlstate(exc: BaseException) -> str | None:
    return sqlstate(exc)


def database_busy(exc: BaseException) -> bool:
    """Whether a database error is a statement stopped by the API's lock or statement timeout."""
    return _sqlstate(exc) in DATABASE_BUSY_STATES


async def database_exception_handler(request: HTTPConnection, exc: DBAPIError) -> JSONResponse | None:
    """Keelstone: a statement stopped by a timeout is a 503 the client may retry (``DATABASE_BUSY``);
    any other database error is unexpected (500)."""
    if database_busy(exc):
        return await app_exception_handler(request, DatabaseBusyError())
    # Keelstone (block B): a deadlock is a safety net, not an expected answer (the locks are taken
    # in one order): 409 with a static message, the transaction rolled back.
    if _sqlstate(exc) == DEADLOCK_STATE:
        return await app_exception_handler(request, DatabaseConflictError())
    # Keelstone (#88): row level security or a privilege refused the statement: the caller may not
    # do it (403), not a failure of the server; a service check should have answered first.
    if refused_by_database(exc):
        return await app_exception_handler(request, AuthorizationError(message="Your role does not allow this action"))
    # Keelstone (#88): the net behind StoredText: a text the database cannot hold is the client's.
    if unstorable_text(exc):
        return await app_exception_handler(
            request, ValidationError(message="The text contains a character that cannot be stored")
        )
    return await unhandled_exception_handler(request, exc)


async def error_response(request: HTTPConnection, exc: Exception) -> JSONResponse | None:
    """The answer the registered handlers give to ``exc``, for a route that must add to it."""
    if isinstance(exc, AppException):
        return await app_exception_handler(request, exc)
    if isinstance(exc, DBAPIError):
        return await database_exception_handler(request, exc)
    return await unhandled_exception_handler(request, exc)


def register_exception_handlers(app: FastAPI) -> None:
    """Register all exception handlers on the FastAPI app.

    Call this after creating the FastAPI application instance.
    """
    # Handler returns None for WebSocket connections (no JSONResponse there),
    # which Starlette's HTTP-handler type doesn't model.
    app.add_exception_handler(AppException, app_exception_handler)  # ty: ignore[invalid-argument-type]
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)  # ty: ignore[invalid-argument-type]
    app.add_exception_handler(RequestValidationError, request_validation_handler)  # ty: ignore[invalid-argument-type]
    app.add_exception_handler(WebSocketRequestValidationError, websocket_validation_handler)  # ty: ignore[invalid-argument-type]
    app.add_exception_handler(DBAPIError, database_exception_handler)  # ty: ignore[invalid-argument-type]
    app.add_exception_handler(Exception, unhandled_exception_handler)  # ty: ignore[invalid-argument-type]
