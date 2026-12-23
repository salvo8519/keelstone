"""What logs and spans may say about personal data (Keelstone, block B).

Two rules shared by every writer of logs and spans:

* ``keyed_ref`` names a value (a file's path, for instance) without revealing it: an HMAC-SHA256
  with a key derived from ``SECRET_KEY`` under a label of its own, so a reader of the logs cannot
  confirm a guessed value by hashing it. The same value gives the same reference while
  ``SECRET_KEY`` stays the same; rotating ``SECRET_KEY`` breaks the correlation with older logs.
* ``error_trace`` is the traceback of an error without its message: the type and the frames.
  Parsers, clients and drivers put paths, names and content in their messages, in forms (encoded,
  shortened, recased) that no replacement can catch.
"""

import functools
import hashlib
import hmac
import traceback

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
