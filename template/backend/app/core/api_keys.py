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
from datetime import timedelta
from enum import StrEnum

from app.core.exceptions import AuthorizationError
from app.core.i18n import N_

PREFIX_TAG = "key_"
PREFIX_RANDOM_LENGTH = 12
SECRET_BYTES = 32
SEPARATOR = "."

# Rotation keeps the previous key valid for a grace period, so clients can switch over.
DEFAULT_ROTATION_GRACE = timedelta(hours=1)
MAX_ROTATION_GRACE = timedelta(days=7)

# last_used_at is written at most once per interval per key, to keep authentication cheap.
LAST_USED_RESOLUTION = timedelta(minutes=1)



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


def unknown_scopes(scopes: list[str]) -> list[str]:
    """Scopes not in ``SCOPES``, in the order given."""
    return [scope for scope in scopes if scope not in SCOPES]
