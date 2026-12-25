"""API keys of organizations: format, hashing and scopes (Keelstone).

A key is shown once, at creation, as ``<prefix>.<secret>``:

* the prefix (``key_`` and 12 random characters) identifies the key; it is stored in clear and
  shown in the interface, so a key can be recognised without revealing it;
* the secret (43 random characters) is never stored: the database keeps its HMAC-SHA256 with
  the server's ``SECRET_KEY``, so a copy of the database cannot be replayed as a key.

Pure functions only: no database, no settings import. Callers pass the server key.
"""

import hashlib
import hmac
import secrets
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from app.core.exceptions import AuthorizationError
from app.core.i18n import N_

PREFIX_TAG = "key_"
PREFIX_RANDOM_LENGTH = 12
SECRET_BYTES = 32
SEPARATOR = "."

# Rotation keeps the previous key valid for a grace period, so clients can switch over. Keelstone
# (block C, #70): an owner or administrator chooses one of these overlaps (none, for a key that
# leaked) or any whole number of minutes up to ``MAX_ROTATION_GRACE``; the interface reads the
# presets and the maximum from ``GET /api-keys/policy`` and offers a custom value in hours.
ROTATION_GRACE_CHOICES: tuple[timedelta, ...] = (
    timedelta(0), timedelta(hours=1), timedelta(hours=24), timedelta(days=7)
)
DEFAULT_ROTATION_GRACE = timedelta(hours=1)
MAX_ROTATION_GRACE = max(ROTATION_GRACE_CHOICES)

# Keelstone (#70): the longest a key may be issued for, in days. A custom expiry lies within it
# (a key without expiry is the separate choice "no expiry"), and so does a custom maximum age.
# It also bounds the lifetime a rotation renews, so no stored expiry can push a replacement past
# the calendar.
MAX_KEY_LIFETIME_DAYS = 3650
# Keelstone (#70): the clock difference the database allows between the expiry the service
# computes and the start of its transaction, when it checks a new key (KEY_ISSUE_TRIGGER in
# app/db/tenancy.py).
ISSUE_CLOCK_TOLERANCE = timedelta(minutes=1)
# The expiries the interface offers at creation and rotation, in days, besides a custom date (and
# "no expiry" where the organization sets no maximum); the first choice of a new key is
# ``DEFAULT_EXPIRY_DAYS``, capped by the maximum age.
EXPIRY_CHOICES_DAYS: tuple[int, ...] = (7, 30, 60, 90)
DEFAULT_EXPIRY_DAYS = 30

# Keelstone (block C, #70): the maximum ages, in days, an organization may set for its keys
# (``organizations.api_key_max_age_days``; none means no maximum): these presets or any whole
# number of days from ``MIN_MAX_AGE_DAYS`` to ``MAX_KEY_LIFETIME_DAYS``. A key created or rotated
# under a maximum expires no later than its creation plus the maximum.
MAX_AGE_CHOICES_DAYS: tuple[int, ...] = (90, 180, 365)
MIN_MAX_AGE_DAYS = 1
# Days before its expiry when the managers of an organization are reminded of a key, once per key
# and threshold (``api_keys.expiry_reminder_days`` records the last), in one e-mail a day per
# recipient listing every key that reached one (the daily retention task,
# ``api_key_repo.queue_expiry_reminders``). The largest is also when the interface labels a key as
# expiring soon.
EXPIRY_REMINDER_DAYS: tuple[int, ...] = (7, 1)
# The outbox kind of a reminder (sent by app/services/account_emails.py).
EXPIRY_REMINDER_KIND = "api_key.expiry_reminder"

# last_used_at is written at most once per interval per key, to keep authentication cheap.
LAST_USED_RESOLUTION = timedelta(minutes=1)


def minutes(duration: timedelta) -> int:
    """``duration`` in whole minutes, as the API states a grace period."""
    return int(duration.total_seconds() // 60)


GRACE_MINUTES_CHOICES: tuple[int, ...] = tuple(minutes(grace) for grace in ROTATION_GRACE_CHOICES)
MAX_GRACE_MINUTES = minutes(MAX_ROTATION_GRACE)


def out_of_bounds(value: int, low: int, high: int) -> str | None:
    """Why ``value`` is refused as a custom period, or None when it lies from ``low`` to ``high``."""
    return None if low <= value <= high else f"must be from {low} to {high}"


EXPIRY_IN_PAST = "must be in the future"
EXPIRY_TOO_FAR = f"must be within {MAX_KEY_LIFETIME_DAYS} days"


def expiry_problem(expires_at: datetime, now: datetime) -> str | None:
    """Keelstone (#70): why ``expires_at`` cannot be the expiry of a key issued at ``now``, or None.
    The one rule of a requested expiry, applied by the schemas (422) and the service (400): in the
    future and within ``MAX_KEY_LIFETIME_DAYS``. A later expiry than the organization's maximum age
    is not refused: it is capped (``capped_expiry``), and the answer states the expiry given."""
    if expires_at <= now:
        return EXPIRY_IN_PAST
    if expires_at > now + timedelta(days=MAX_KEY_LIFETIME_DAYS):
        return EXPIRY_TOO_FAR
    return None


def replacement_expiry(
    created_at: datetime, expires_at: datetime | None, now: datetime, max_age_days: int | None
) -> datetime | None:
    """Keelstone (block C, #70): when the replacement of a key expires when the rotation keeps the
    same duration. A rotation renews a key: the replacement has the lifetime of the key it replaces
    (at most ``MAX_KEY_LIFETIME_DAYS``), counted from ``now`` (none for a key without expiry),
    within the organization's maximum age."""
    if expires_at is None:
        renewed = None
    else:
        renewed = now + min(expires_at - created_at, timedelta(days=MAX_KEY_LIFETIME_DAYS))
    return capped_expiry(renewed, now, max_age_days)


def loosens(current_days: int | None, new_days: int | None) -> bool:
    """Keelstone (block C, #70): whether setting the maximum age ``new_days`` over ``current_days``
    loosens it (raises or removes a maximum), which only an owner may do; an administrator may
    set one where there is none or lower it. The database applies the same rule
    (``KEY_MAX_AGE_TRIGGER`` in app/db/tenancy.py)."""
    return current_days is not None and (new_days is None or new_days > current_days)


def capped_expiry(expires_at: datetime | None, now: datetime, max_age_days: int | None) -> datetime | None:
    """``expires_at`` of a key issued at ``now``, no later than ``now`` plus the maximum age. A
    maximum out of the bounds (stored before k0026 bounded the column) counts as the nearest
    bound, so no stored value overflows the expiry."""
    if max_age_days is None:
        return expires_at
    limit = now + timedelta(days=min(max(max_age_days, MIN_MAX_AGE_DAYS), MAX_KEY_LIFETIME_DAYS))
    return limit if expires_at is None else min(expires_at, limit)


class Scope(StrEnum):
    """What an organization grants an API key (Keelstone, block C). The one list of scopes: route
    dependencies (``app/api/deps.py``), row level security (``app/db/tenancy.py``), the tools of
    the agent (``TOOL_SCOPES``), the key creation API and the tests read it."""

    CONVERSATIONS_READ = "conversations:read"
    CONVERSATIONS_WRITE = "conversations:write"
    KNOWLEDGE_READ = "knowledge:read"
    KNOWLEDGE_WRITE = "knowledge:write"
    AGENT_RUN = "agent:run"


# The scopes an organization can grant, described in the interface, translated (``N_`` puts the
# descriptions in the message catalogs). Extend ``Scope`` and this mapping together.
SCOPES: dict[str, str] = {
    Scope.CONVERSATIONS_READ: N_("Read conversations and messages"),
    Scope.CONVERSATIONS_WRITE: N_("Create conversations and send messages"),
    Scope.KNOWLEDGE_READ: N_("Search and read knowledge bases"),
    Scope.KNOWLEDGE_WRITE: N_("Upload documents to knowledge bases"),
    Scope.AGENT_RUN: N_("Run the agent"),
}

# A scope that cannot be used without another one grants it: a conversation is written by
# reading it back, a document is uploaded into a knowledge base the key reads. Least privilege
# otherwise: a key holds what it was granted and nothing else.
IMPLIED_SCOPES: dict[str, frozenset[str]] = {
    Scope.CONVERSATIONS_WRITE: frozenset({Scope.CONVERSATIONS_READ}),
    Scope.KNOWLEDGE_WRITE: frozenset({Scope.KNOWLEDGE_READ}),
}

# Keelstone (block C, maintainer decision): the scopes of what a key owns. A conversation belongs
# to the key that created it (and to its successors by rotation), never to the organization's
# other keys; a workload credential, which is no key, is refused them.
KEY_OWNED_SCOPES = frozenset({Scope.CONVERSATIONS_READ, Scope.CONVERSATIONS_WRITE})

# The tools of the agent a key's turn may use, with the scopes each needs. Deny by default: a
# tool not listed here (web search, page fetch, code execution, MCP servers of a person) is not
# offered to a turn run with an API key. A person's turn is not filtered.
TOOL_SCOPES: dict[str, frozenset[str]] = {
    "current_datetime": frozenset(),
    "search_documents": frozenset({Scope.KNOWLEDGE_READ}),
}


def effective_scopes(granted: Iterable[str]) -> frozenset[str]:
    """The scopes a key acts with: the known ones it was granted, with those they imply. A scope
    no longer in ``SCOPES`` grants nothing."""
    known = {scope for scope in granted if scope in SCOPES}
    return frozenset(known.union(*(IMPLIED_SCOPES.get(scope, frozenset()) for scope in known)))


@dataclass(frozen=True)
class Person:
    """The principal of a person's turn: every tool, within the person's role."""


@dataclass(frozen=True)
class KeyScopes:
    """The principal of a turn run with an API key: its effective scopes."""

    scopes: frozenset[str]


# Who a turn of the agent runs for. Every agent factory requires one, with no default, so a turn
# that forgets to say it runs for an API key fails the type check instead of getting every tool.
ToolPrincipal = Person | KeyScopes
PERSON = Person()
# The agent frameworks whose turns filter their tools by ``TOOL_SCOPES``; the others refuse a
# turn of an API key (``refuse_key_turn``) until they do.
TOOL_FILTERED_FRAMEWORKS = frozenset({"pydantic_ai", "pydantic_deep"})


def tool_allowed(name: str, principal: ToolPrincipal) -> bool:
    """Whether a turn may offer the tool ``name``: every tool to a person, to an API key only a
    tool of ``TOOL_SCOPES`` whose scopes it holds."""
    if isinstance(principal, Person):
        return True
    required = TOOL_SCOPES.get(name)
    return required is not None and required <= principal.scopes


def refuse_key_turn(principal: ToolPrincipal, framework: str) -> None:
    """403 for a turn of an API key on a framework that does not filter its tools."""
    if isinstance(principal, KeyScopes) and framework not in TOOL_FILTERED_FRAMEWORKS:
        raise AuthorizationError(
            message="This agent does not run turns of API keys", details={"framework": framework}
        )


def generate() -> tuple[str, str, str]:
    """A new key: ``(prefix, secret, token)``, where ``token`` is what the client sends."""
    prefix = PREFIX_TAG + secrets.token_urlsafe(PREFIX_RANDOM_LENGTH)[:PREFIX_RANDOM_LENGTH]
    secret = secrets.token_urlsafe(SECRET_BYTES)
    return prefix, secret, f"{prefix}{SEPARATOR}{secret}"


def parse(token: str) -> tuple[str, str] | None:
    """``(prefix, secret)`` of a well-formed token, otherwise None."""
    prefix, separator, secret = token.strip().partition(SEPARATOR)
    if not separator or not prefix.startswith(PREFIX_TAG) or not secret:
        return None
    if len(prefix) != len(PREFIX_TAG) + PREFIX_RANDOM_LENGTH:
        return None
    return prefix, secret


def hash_secret(secret: str, server_key: str) -> str:
    """HMAC-SHA256 of the secret with the server key, hex encoded."""
    return hmac.new(server_key.encode(), secret.encode(), hashlib.sha256).hexdigest()


def secret_matches(secret: str, stored_hash: str, server_key: str) -> bool:
    """Constant-time check of a secret against its stored hash."""
    return hmac.compare_digest(hash_secret(secret, server_key), stored_hash)


def hash_token(context: str, token: str, server_key: str) -> str:
    """Keelstone (#114): what the database keeps of a token that grants access (an invitation, a
    public link): the HMAC of key secrets, under a context of its own, so a token never hashes
    alike in two contexts and one set of hashes cannot stand for another."""
    return hash_secret(f"{context}:{token}", server_key)


def token_matches(context: str, token: str, stored_hash: str, server_key: str) -> bool:
    """Constant-time check of a token of ``context`` against its stored hash."""
    return hmac.compare_digest(hash_token(context, token, server_key), stored_hash)


def unknown_scopes(scopes: list[str]) -> list[str]:
    """Scopes not in ``SCOPES``, in the order given."""
    return [scope for scope in scopes if scope not in SCOPES]
