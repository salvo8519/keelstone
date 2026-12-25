"""What logs and spans may say about personal data (Keelstone, block B).

Two rules shared by every writer of logs and spans:

* ``keyed_ref`` names a value (a file's path, for instance) without revealing it: an HMAC-SHA256
  with a key derived from ``SECRET_KEY`` under a label of its own, so a reader of the logs cannot
  confirm a guessed value by hashing it. The same value gives the same reference while
  ``SECRET_KEY`` stays the same; rotating ``SECRET_KEY`` breaks the correlation with older logs.
* ``error_trace`` is the traceback of an error without its message: the type and the frames.
  Parsers, clients and drivers put paths, names and content in their messages, in forms (encoded,
  shortened, recased) that no replacement can catch.
* ``validation_summary`` is the text of a validation error (pydantic, or FastAPI's request,
  response and WebSocket errors) without the values it rejected: the location and the type of
  each error. Their own text carries the ``input`` (a password that breaks the password rules, a
  token, an address) and the ``ctx`` of each error, and a custom validator's message may quote
  the input. ``exception_text`` is a traceback with every validation error of its chain
  summarised so; the log formatters write exceptions with it (app/core/logging.py).
* ``error_fields`` is the one rule for the failures of a validation error wherever they go:
  ``LOGGED_ERROR_FIELDS`` to logs and spans (app/core/logfire_setup.py),
  ``CLIENT_ERROR_FIELDS`` to the client in the 422 (app/api/exception_handlers.py). Neither has
  ``input`` or ``ctx``, so a proxy or an access log that records response bodies never holds the
  values either.
"""

import functools
import hashlib
import hmac
import traceback
from collections.abc import Iterable, Iterator, Mapping
from typing import Any

from fastapi.exceptions import ValidationException
from pydantic import ValidationError

# The label of the key of the references: another use of SECRET_KEY never yields the same key.
KEYED_REF_LABEL = b"keelstone:log-reference:v1"
# Hexadecimal digits kept: 64 bits, enough to tell apart the values of one deployment.
KEYED_REF_DIGITS = 16


@functools.cache
def _key(secret: str) -> bytes:
    return hmac.new(secret.encode(), KEYED_REF_LABEL, hashlib.sha256).digest()


def keyed_ref(value: str) -> str:
    """A stable reference to ``value`` that does not reveal it (see the module)."""
    # Imported here: the settings load after the logging and telemetry modules that use this one.
    from app.core.config import settings

    digest = hmac.new(_key(settings.SECRET_KEY), value.encode(), hashlib.sha256).hexdigest()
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


def _chain(error: BaseException, seen: set[int]) -> Iterator[BaseException]:
    """``error``, its causes and contexts, and the members of exception groups, once each."""
    if id(error) in seen:
        return
    seen.add(id(error))
    yield error
    for linked in (error.__cause__, error.__context__, *getattr(error, "exceptions", ())):
        if isinstance(linked, BaseException):
            yield from _chain(linked, seen)


def exception_text(exc_info: tuple[Any, Any, Any]) -> str:
    """The traceback ``logging`` writes, with each validation error in it summarised by
    ``validation_summary`` instead of its own text (see the module)."""
    error = exc_info[1]
    text = "".join(traceback.format_exception(*exc_info)).rstrip("\n")
    if not isinstance(error, BaseException):
        return text
    for linked in _chain(error, set()):
        summary = validation_summary(linked)
        if summary is None:
            continue
        original = str(linked)
        if original:
            text = text.replace(original, summary)
    return text
