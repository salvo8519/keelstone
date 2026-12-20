"""HTTP transport for outbound requests that may reach public networks only.

Ported from the upstream template (vstorm 0.2.23, ``app/core/public_http.py``). Keelstone moved
the request handling into ``PinnedAddressMixin`` so the same code serves ``httpx`` here and
``httpx2`` (the MCP client, ``app/agents/mcp.py``), and lets a caller pass transport options.

Every request resolves its host once (``resolve_public_addresses``), refuses the whole request if
any answer is internal, and connects to a checked address literal: the connection makes no second
lookup, so DNS rebinding cannot move it. The ``Host`` header and the TLS server name stay those of
the URL, so certificates are verified against the host name. Redirect hops are requests of their
own and pass through the same check.

Proxies from the environment are not used by a client built with an explicit transport; a proxy
would resolve the name again. Deployments that need an egress proxy configure it as an allowlist
of its own.
"""

import asyncio
import time
from typing import Any, cast

import httpx

from app.core.sanitize import SSRFBlockedError, resolve_public_addresses

# Addresses of one host tried per request. A tenant's DNS can answer with many unreachable
# addresses; each attempt waits for a connection, so the number of attempts is bounded.
MAX_ADDRESSES_TRIED = 3
# Longest wait for the name resolution of one request. The lookup runs in a thread, which
# is abandoned (not stopped) when the wait ends.
DNS_TIMEOUT_SECONDS = 5.0
# Connections a transport may open at once; none is kept idle (see ``without_keepalive``).
MAX_CONNECTIONS = 100


async def _resolve(url: str) -> tuple[str, ...]:
    try:
        return await asyncio.wait_for(asyncio.to_thread(resolve_public_addresses, url), DNS_TIMEOUT_SECONDS)
    except TimeoutError as err:
        raise SSRFBlockedError("The host name could not be resolved in time") from err


class PinnedAddressMixin:
    """Send each request to a validated address of its host; mix in before an HTTP transport.

    At most ``MAX_ADDRESSES_TRIED`` addresses are tried, and together they share the request's
    connect timeout: each attempt gets what is left of it, so unreachable addresses cannot hold
    a worker beyond one connect timeout. ``connect_errors`` names the exceptions after which
    the next address is tried; ``connect_timeout_error`` is raised when the time is spent.
    """

    connect_errors: tuple[type[Exception], ...] = ()
    connect_timeout_error: type[Exception] = TimeoutError

    async def handle_async_request(self, request: Any) -> Any:
        addresses = (await _resolve(str(request.url)))[:MAX_ADDRESSES_TRIED]
        timeouts = dict(request.extensions.get("timeout") or {})
        connect_budget = timeouts.get("connect")
        deadline = None if connect_budget is None else time.monotonic() + connect_budget
        # The HTTP transport this class is mixed into, after it in the method order.
        transport = cast(Any, super())
        for index, address in enumerate(addresses):
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise self.connect_timeout_error("Timed out connecting to the host's addresses")
                timeouts["connect"] = remaining
            extensions = {
                **request.extensions,
                "timeout": timeouts.copy(),
                "sni_hostname": request.url.raw_host.decode("ascii"),
            }
            pinned_request = type(request)(
                request.method,
                request.url.copy_with(host=address),
                headers=request.headers,
                stream=request.stream,
                extensions=extensions,
            )
            try:
                return await transport.handle_async_request(pinned_request)
            except self.connect_errors:
                if index == len(addresses) - 1:
                    raise
        raise RuntimeError("Public address resolution returned no addresses")


def without_keepalive(options: dict[str, Any], limits_type: Any) -> dict[str, Any]:
    """Transport options with no idle connection kept for reuse."""
    # The pool keys connections by address after pinning: never reuse a connection
    # across host names that resolve to the same address.
    return {**options, "limits": limits_type(max_connections=MAX_CONNECTIONS, max_keepalive_connections=0)}


class PublicHTTPTransport(PinnedAddressMixin, httpx.AsyncHTTPTransport):
    """``httpx`` transport that connects only to validated public addresses."""

    connect_errors = (httpx.ConnectError, httpx.ConnectTimeout)
    connect_timeout_error = httpx.ConnectTimeout

    def __init__(self, **options: Any) -> None:
        super().__init__(**without_keepalive(options, httpx.Limits))
