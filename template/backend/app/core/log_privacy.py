"""What logs and spans may say about personal data (Keelstone, block B).

Two rules shared by every writer of logs and spans:

* ``keyed_ref`` names a value (a file's path, for instance) without revealing it: an HMAC-SHA256
  with a key derived from ``LOG_REFERENCE_KEY`` under a label of its own, so a reader of the logs
  cannot confirm a guessed value by hashing it. Every process that logs receives that key, the
  turn worker included, which does not receive the signing key ``SECRET_KEY``; a deployed
  environment refuses a weak one. The same value gives the same reference while the key stays
  the same; a new key breaks the correlation with older logs.
* ``error_trace`` is the traceback of an error without its message: the type and the frames.
  Parsers, clients and drivers put paths, names and content in their messages, in forms (encoded,
  shortened, recased) that no replacement can catch.
* ``validation_summary`` is the text of a validation error (pydantic, or FastAPI's request,
  response and WebSocket errors) without the values it rejected: the location and the type of
  each error. Their own text carries the ``input`` (a password that breaks the password rules, a
  token, an address) and the ``ctx`` of each error, and a custom validator's message may quote
  the input. ``database_summary`` is the text of a database error (SQLAlchemy's and its
  driver's): the SQLSTATE only, since a driver's message may quote the value of a parameter.
  ``error_summary`` applies the one that fits. ``exception_text`` is a traceback with every
  such error of its chain, exception groups included, summarised so; the log formatters write
  exceptions with it (app/core/logging.py).
* ``error_fields`` is the one rule for the failures of a validation error wherever they go:
  ``LOGGED_ERROR_FIELDS`` to logs and spans (app/core/logfire_setup.py),
  ``CLIENT_ERROR_FIELDS`` to the client in the 422 (app/api/exception_handlers.py). Neither has
  ``input`` or ``ctx``, so a proxy or an access log that records response bodies never holds the
  values either.
* ``private_url`` hides the parts of a request URL that are credentials: the token of a shared
  conversation in its path, and the values of ``URL_SECRET_QUERY_KEYS`` in its query (the code
  and state of a sign-in callback, a token). Log lines (``PiiRedactionFilter``, the server's
  access lines included) and span attributes (``app/core/telemetry_context.py``) use it.
"""

import functools
import hashlib
import hmac
import re
import traceback
from collections.abc import Iterable, Mapping
from typing import Any

from fastapi.exceptions import ValidationException
from pydantic import ValidationError
from sqlalchemy.exc import DBAPIError

from app.db.results import sqlstate

# The label of the key of the references. v2 came with LOG_REFERENCE_KEY: a copy of SECRET_KEY
# does not keep the references of v1, so nothing invites reusing the signing key.
KEYED_REF_LABEL = b"keelstone:log-reference:v2"
# Hexadecimal digits kept: 64 bits, enough to tell apart the values of one deployment.
KEYED_REF_DIGITS = 16


@functools.cache
def _key(secret: str) -> bytes:
    return hmac.new(secret.encode(), KEYED_REF_LABEL, hashlib.sha256).digest()


def keyed_ref(value: str) -> str:
    """A stable reference to ``value`` that does not reveal it (see the module)."""
    # Imported here: the settings load after the logging and telemetry modules that use this one.
    from app.core.config import settings

    digest = hmac.new(_key(settings.LOG_REFERENCE_KEY), value.encode(), hashlib.sha256).hexdigest()
    return digest[:KEYED_REF_DIGITS]


def error_trace(error: BaseException) -> str:
    """The type of ``error`` and the frames of its traceback, without its message."""
    frames = "".join(traceback.format_tb(error.__traceback__))
    return f"Traceback (most recent call last):\n{frames}{type(error).__module__}.{type(error).__qualname__}"


# What each failure of a validation error may carry, by reader: never its input or context.
LOGGED_ERROR_FIELDS = ("loc", "type")
CLIENT_ERROR_FIELDS = ("loc", "msg", "type")


def error_fields(
    errors: Iterable[Any], fields: tuple[str, ...] = LOGGED_ERROR_FIELDS
) -> list[dict[str, Any]]:
    """The failures of a validation error with ``fields`` only (see the module)."""
    return [
        {field: error[field] for field in fields if field in error}
        for error in errors
        if isinstance(error, Mapping)
    ]


def _error_line(error: Any) -> str:
    location = ".".join(str(part) for part in error.get("loc", ())) or "-"
    return f"{location} [type={error.get('type', 'unknown')}]"


def validation_summary(error: BaseException) -> str | None:
    """The locations and types of a validation error's failures, without their values (see the
    module); None for any other error."""
    if isinstance(error, ValidationError):
        title = f" for {error.title}"
        raw: Iterable[Any] = error.errors(include_url=False, include_context=False, include_input=False)
    elif isinstance(error, ValidationException):
        title = ""
        raw = error.errors()
    else:
        return None
    errors = error_fields(raw)
    count = len(errors)
    heading = f"{count} validation error{'' if count == 1 else 's'}{title}"
    return "\n".join([heading, *(f"  {_error_line(entry)}" for entry in errors)])


# Modules whose errors are database errors although they do not derive from SQLAlchemy's: the
# driver and SQLAlchemy's adaptation of it, which raise the original under a DBAPIError.
DATABASE_ERROR_MODULES = ("asyncpg", "psycopg", "sqlalchemy.dialects")


def database_summary(error: BaseException) -> str | None:
    """The SQLSTATE of a database error, without the driver's message (see the module); None
    for any other error."""
    if isinstance(error, DBAPIError):
        code = sqlstate(error)
    elif type(error).__module__.startswith(DATABASE_ERROR_MODULES):
        code = getattr(error, "sqlstate", None) or getattr(error, "pgcode", None)
    else:
        return None
    return f"SQLSTATE {code}" if code else "database error"


def error_summary(error: BaseException) -> str | None:
    """The text of ``error`` that logs and spans may carry, when its own may carry values: a
    validation error or a database error (see the module); None for any other error."""
    return validation_summary(error) or database_summary(error)


def _summarise(formatted: traceback.TracebackException, error: BaseException, seen: set[int]) -> None:
    """Replace the message of every summarised error of a traceback, walked alongside the
    errors it was built from: causes, contexts and the members of exception groups."""
    if id(formatted) in seen:
        return
    seen.add(id(formatted))
    summary = error_summary(error)
    if summary is not None:
        # The message a TracebackException formats: a private attribute of the standard
        # library, pinned by tests/test_log_trap.py.
        formatted._str = summary  # ty: ignore[missing-attribute]
    linked = (
        (formatted.__cause__, error.__cause__),
        (formatted.__context__, error.__context__),
        *zip(formatted.exceptions or (), getattr(error, "exceptions", None) or (), strict=False),
    )
    for formatted_link, error_link in linked:
        if formatted_link is not None and isinstance(error_link, BaseException):
            _summarise(formatted_link, error_link, seen)


def exception_text(exc_info: tuple[Any, Any, Any]) -> str:
    """The traceback ``logging`` writes, with each error of its chain that ``error_summary``
    knows written as its summary instead of its own text (see the module)."""
    error_type, error, frames = exc_info
    if not isinstance(error, BaseException):
        return "".join(traceback.format_exception(error_type, error, frames)).rstrip("\n")
    formatted = traceback.TracebackException(type(error), error, frames, compact=True)
    _summarise(formatted, error, set())
    return "".join(formatted.format()).rstrip("\n")


# Parts of a request URL that are credentials (see the module), as (pattern, replacement).
URL_SECRET_QUERY_KEYS = (
    "code",
    "state",
    "token",
    "access_token",
    "refresh_token",
    "id_token",
    "api_key",
)
URL_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # The public link of a shared conversation (GET /conversations/shared/{token}); the route
    # template itself, "{token}", stays.
    (re.compile(r"(/conversations/shared/)(?!\{token\}(?:[/?#\s\"']|$))[^/?#\s\"']+"), r"\1[REDACTED]"),
    (
        re.compile(
            rf"([?&](?:{'|'.join(URL_SECRET_QUERY_KEYS)})=)[^&#\s\"']*", re.IGNORECASE
        ),
        r"\1[REDACTED]",
    ),
)


def private_url(text: str) -> str:
    """``text`` with the credentials of the request URLs in it hidden (see the module)."""
    for pattern, replacement in URL_SECRET_PATTERNS:
        text = pattern.sub(replacement, text)
    return text
