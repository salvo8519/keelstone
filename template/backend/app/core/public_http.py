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
from typing import Any, cast

import httpx

from app.core.sanitize import resolve_public_addresses


class PinnedAddressMixin:
    """Send each request to a validated address of its host; mix in before an HTTP transport.

    ``connect_errors`` names the exceptions after which the next address is tried.
    """

    connect_errors: tuple[type[Exception], ...] = ()

    async def handle_async_request(self, request: Any) -> Any:
        addresses = await asyncio.to_thread(resolve_public_addresses, str(request.url))
        extensions = {**request.extensions, "sni_hostname": request.url.raw_host.decode("ascii")}
        # The HTTP transport this class is mixed into, after it in the method order.
        transport = cast(Any, super())
        for index, address in enumerate(addresses):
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
    return {**options, "limits": limits_type(max_keepalive_connections=0)}


class PublicHTTPTransport(PinnedAddressMixin, httpx.AsyncHTTPTransport):
    """``httpx`` transport that connects only to validated public addresses."""

    connect_errors = (httpx.ConnectError, httpx.ConnectTimeout)

    def __init__(self, **options: Any) -> None:
        super().__init__(**without_keepalive(options, httpx.Limits))
