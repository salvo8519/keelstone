"""MCP server toolsets for the assistant agent.

Two kinds of servers end up here as uniform :class:`McpServerSpec` entries:
  - deployment-managed servers from ``settings.MCP_SERVERS``, and
  - per-user connections configured in Settings → Integrations
    (built by :mod:`app.services.mcp_connection`).

Each spec is probed with a short ``tools/list`` round-trip before the turn;
unreachable servers are skipped (with a warning) instead of failing the chat,
because pydantic-ai enters every toolset when the run starts and a dead
server would otherwise abort the whole turn.

The transport (streamable HTTP or SSE) is inferred from each server's URL, so
SSE-only servers such as Atlassian/Jira work alongside streamable-HTTP ones.
"""

from __future__ import annotations

import asyncio
import functools
import logging
import re
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx2
from mcp.shared._httpx_utils import MCP_DEFAULT_SSE_READ_TIMEOUT, MCP_DEFAULT_TIMEOUT

from app.core.config import settings
from app.core.public_http import PinnedAddressMixin, without_keepalive
from app.core.sanitize import validate_webhook_url

logger = logging.getLogger(__name__)


class McpProbeError(Exception):
    """A failed liveness probe, with its root cause already unwrapped.

    The MCP client runs on anyio task groups, so a failure surfaces as a
    (possibly ``BaseException``-carrying) group that ``except Exception``
    would miss. :func:`probe_mcp_server` collapses those into this type so
    every caller can handle a dead server with a plain ``except Exception``.
    """


async def validate_mcp_url(url: str) -> str:
    """SSRF-check a URL when it is saved or handed to the browser (same policy as webhooks).

    Requests themselves go through :func:`public_mcp_http_client`, which checks
    and pins the address of every request, redirects and OAuth discovery
    included. Runs in a thread because validation resolves DNS.
    """
    return await asyncio.to_thread(validate_webhook_url, url)


class PublicHTTP2Transport(PinnedAddressMixin, httpx2.AsyncHTTPTransport):
    """``httpx2`` transport that connects only to validated public addresses.

    Keelstone: the MCP SDK and its OAuth helpers speak httpx2; the address rule and
    the pinning are those of ``app.core.public_http``.
    """

    connect_errors = (httpx2.ConnectError, httpx2.ConnectTimeout)
    connect_timeout_error = httpx2.ConnectTimeout

    def __init__(self, **options: Any) -> None:
        super().__init__(**without_keepalive(options, httpx2.Limits))


def public_mcp_http_client(
    headers: dict[str, str] | None = None,
    timeout: httpx2.Timeout | None = None,
    auth: httpx2.Auth | None = None,
) -> httpx2.AsyncClient:
    """An MCP HTTP client (the SDK's ``McpHttpClientFactory``) on the pinned transport.

    Same defaults as the SDK's ``create_mcp_http_client``: redirects off, 30 s for
    connect and write, 300 s to read a stream. Used for every URL a user or a remote
    server chose (user connections, OAuth); servers of ``MCP_SERVERS`` are deployment
    configuration and keep the SDK client, so they may live on the internal network.
    """
    return httpx2.AsyncClient(
        headers=headers,
        timeout=timeout or httpx2.Timeout(MCP_DEFAULT_TIMEOUT, read=MCP_DEFAULT_SSE_READ_TIMEOUT),
        auth=auth,
        transport=PublicHTTP2Transport(),
    )


@dataclass(frozen=True)
class McpToolInfo:
    """One tool advertised by an MCP server (for the /test endpoint and UI)."""

    name: str
    description: str


@dataclass(frozen=True)
class McpServerSpec:
    """Transport-level description of one MCP server to attach to a run."""

    name: str
    url: str
    headers: dict[str, str] = field(default_factory=dict)
    # None = expose every tool the server offers.
    allowed_tools: list[str] | None = None
    # Keelstone: True only for MCP_SERVERS (deployment configuration, trusted like the
    # other operator settings): such a server may be internal and uses the SDK client.
    # Every other spec comes from a user and goes through the pinned client.
    trusted: bool = False


def static_server_specs() -> list[McpServerSpec]:
    """Specs for the deployment-managed servers from ``MCP_SERVERS``."""
    return [
        McpServerSpec(
            name=cfg.name,
            url=cfg.url,
            headers=cfg.headers,
            allowed_tools=cfg.allowed_tools,
            trusted=True,
        )
        for cfg in settings.MCP_SERVERS
    ]


@asynccontextmanager
async def _mcp_transport(
    url: str, headers: dict[str, str] | None, *, trusted: bool = False
) -> AsyncGenerator[tuple[Any, Any]]:
    """Open the right client transport for *url*, yielding ``(read, write)``.

    The transport is inferred from the URL exactly as the toolset layer does it
    (FastMCP): a path segment ``/sse`` selects the SSE client (used by servers
    like Atlassian/Jira), everything else uses streamable HTTP, whose headers
    ride on the HTTP client it is handed.
    """
    from mcp.client.streamable_http import create_mcp_http_client
    from pydantic_ai.mcp import infer_transport_type_from_url

    client_factory = create_mcp_http_client if trusted else public_mcp_http_client
    if infer_transport_type_from_url(url) == "sse":
        from mcp.client.sse import sse_client

        async with sse_client(url, headers=headers or None, httpx_client_factory=client_factory) as (
            read,
            write,
        ):
            yield read, write
    else:
        from mcp.client.streamable_http import streamable_http_client

        async with (
            client_factory(headers=headers or None) as http_client,
            streamable_http_client(url, http_client=http_client) as (read, write),
        ):
            yield read, write


async def probe_mcp_server(
    url: str,
    headers: dict[str, str] | None = None,
    timeout: float | None = None,
    *,
    trusted: bool = False,
) -> list[McpToolInfo]:
    """Connect to an MCP server and list its tools.

    Any failure is raised as :class:`McpProbeError` with the root cause already
    unwrapped, so callers can skip a dead server with ``except Exception``.
    Cancellation always propagates.

    Used both as the pre-flight liveness check before a chat turn and as the
    backing call for the connection "test" endpoint. The transport (streamable
    HTTP or SSE) is inferred from the URL, matching the toolset layer.
    """
    from mcp import ClientSession

    try:
        async with asyncio.timeout(timeout or settings.MCP_CONNECT_TIMEOUT_SECS):
            async with (
                _mcp_transport(url, headers, trusted=trusted) as (read, write),
                ClientSession(read, write) as session,
            ):
                await session.initialize()
                result = await session.list_tools()
    except (Exception, BaseExceptionGroup) as exc:
        if _carries_base_exception(exc):
            raise
        raise McpProbeError(probe_error_message(exc)) from exc
    return [McpToolInfo(name=t.name, description=t.description or "") for t in result.tools]


def _carries_base_exception(exc: BaseException) -> bool:
    """True when *exc* is (or wraps) something that isn't an ``Exception``.

    A group carrying a ``CancelledError`` means the turn was cancelled, not
    that the server is down — swallowing it would keep the run alive.
    """
    if isinstance(exc, BaseExceptionGroup):
        return any(_carries_base_exception(inner) for inner in exc.exceptions)
    return not isinstance(exc, Exception)


def probe_error_message(exc: BaseException) -> str:
    """Human-readable reason for a failed probe.

    The MCP client runs on anyio task groups, so failures surface as nested
    ExceptionGroups ("unhandled errors in a TaskGroup") — unwrap to the root
    cause before showing anything to a user.
    """
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    if isinstance(exc, TimeoutError):
        return f"Connection timed out after {settings.MCP_CONNECT_TIMEOUT_SECS:g}s"
    return str(exc) or exc.__class__.__name__


def _host(url: str) -> str:
    return urlsplit(url).hostname or "unknown host"


def _log_reason(exc: BaseException) -> str:
    """The reason of a failed probe for the log, without any URL.

    The message of an HTTP status error names the full URL; the log keeps its status,
    other failures keep their type.
    """
    root: BaseException = exc.__cause__ if isinstance(exc, McpProbeError) and exc.__cause__ else exc
    while isinstance(root, BaseExceptionGroup) and root.exceptions:
        root = root.exceptions[0]
    response = getattr(root, "response", None)
    status = getattr(response, "status_code", None)
    if status is not None:
        return f"HTTP {status}"
    if isinstance(root, TimeoutError):
        return "timed out"
    return type(root).__name__


def _tool_prefix(name: str) -> str:
    """Connection name → tool prefix, e.g. "github-work" → "github_work"."""
    return re.sub(r"[^a-z0-9_]", "_", name.lower()).strip("_") or "mcp"


def _make_toolset(spec: McpServerSpec) -> Any:
    """Build a pydantic-ai toolset for one MCP server.

    Tools are prefixed with the connection name so two servers exposing the
    same tool name can't collide (pydantic-ai raises on duplicates). The
    allowlist filter runs before prefixing, so it compares against the
    unprefixed names the user picked in the UI.
    """
    from mcp.client.streamable_http import create_mcp_http_client

    # Both kinds own a client the run closes. Trusted servers (MCP_SERVERS) get the SDK
    # client, which may reach the internal network; both clients leave redirects off, so
    # a server cannot send the session elsewhere (FastMCP's own client would follow them).
    client_factory = create_mcp_http_client if spec.trusted else public_mcp_http_client
    server: Any = _client_owning_toolset_class()(
        spec.url,
        owned_client=client_factory(headers=spec.headers or None),
        id=f"mcp:{spec.name}",
        init_timeout=settings.MCP_CONNECT_TIMEOUT_SECS,
    )
    if spec.allowed_tools is not None:
        allowed = set(spec.allowed_tools)
        server = server.filtered(lambda _ctx, tool: tool.name in allowed)
    return server.prefixed(_tool_prefix(spec.name))


@functools.cache
def _client_owning_toolset_class() -> type[Any]:
    """``MCPToolset`` that closes its pinned client when its last run exits.

    The toolset borrows a client and never closes it. Toolsets of user connections are
    built for one turn (``build_toolsets_for_user``), so the client is closed when that
    turn's run leaves the toolset; entering it again afterwards fails loudly.
    """
    from pydantic_ai.mcp import MCPToolset

    class ClientOwningMCPToolset(MCPToolset):
        def __init__(self, *args: Any, owned_client: httpx2.AsyncClient, **kwargs: Any) -> None:
            super().__init__(*args, http_client=owned_client, **kwargs)
            self._owned_client = owned_client

        async def __aenter__(self) -> Any:
            try:
                return await super().__aenter__()
            except BaseException:
                if not self.is_running:
                    await self._owned_client.aclose()
                raise

        async def __aexit__(self, *args: Any) -> bool | None:
            try:
                return await super().__aexit__(*args)
            finally:
                if not self.is_running:
                    await self._owned_client.aclose()

    return ClientOwningMCPToolset


def _dedupe_by_prefix(specs: list[McpServerSpec]) -> list[McpServerSpec]:
    """Drop specs whose tool prefix an earlier spec already claimed.

    Two servers sharing a prefix emit identical tool names and pydantic-ai
    raises on duplicates, which aborts the whole turn. Deployment-managed
    servers come first, so they win over a user connection that happens to
    pick the same name (e.g. both called "github").
    """
    unique: list[McpServerSpec] = []
    taken: set[str] = set()
    for spec in specs:
        prefix = _tool_prefix(spec.name)
        if prefix in taken:
            logger.warning(
                "Skipping MCP server %r: tool prefix %r is already used by another server",
                spec.name,
                prefix,
            )
            continue
        taken.add(prefix)
        unique.append(spec)
    return unique


async def build_mcp_toolsets(specs: list[McpServerSpec]) -> list[Any]:
    """Toolsets for every reachable server in *specs* (probed concurrently)."""
    specs = _dedupe_by_prefix(specs)
    if not specs:
        return []

    async def _try(spec: McpServerSpec) -> Any | None:
        try:
            await probe_mcp_server(spec.url, spec.headers, trusted=spec.trusted)
        except Exception as exc:
            # The host only: a connection URL can carry a secret in its path or query.
            logger.warning(
                "Skipping MCP server %r (%s) for this turn: %s",
                spec.name,
                _host(spec.url),
                _log_reason(exc),
            )
            return None
        return _make_toolset(spec)

    results = await asyncio.gather(*(_try(spec) for spec in specs))
    return [toolset for toolset in results if toolset is not None]
