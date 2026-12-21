"""HTTP transport for outbound requests that may reach public networks only.

Ported from the upstream template (vstorm 0.2.23, ``app/core/public_http.py``). Keelstone moved
the request handling into ``PinnedAddressMixin`` so the same code serves ``httpx`` here and
``httpx2`` (the MCP client, ``app/agents/mcp.py``), and lets a caller pass transport options.

Every request resolves its host once (``resolve_public_addresses``), refuses the whole request if
any answer is internal, and connects to a checked address literal: the connection makes no second
lookup, so DNS rebinding cannot move it. The ``Host`` header and the TLS server name stay those of
the URL, so certificates are verified against the host name. Redirect hops are requests of their
own and pass through the same check.

Keelstone: requests through this transport go to addresses chosen by tenants or by content, so
they carry no trace context of this service.

Proxies from the environment are not used by a client built with an explicit transport; a proxy
would resolve the name again. Deployments that need an egress proxy configure it as an allowlist
of its own.
"""

import asyncio
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, cast

import httpx
from opentelemetry.instrumentation.utils import suppress_http_instrumentation

from app.core.sanitize import SSRFBlockedError, resolve_public_addresses

# Addresses of one host tried per request. A tenant's DNS can answer with many unreachable
# addresses; each attempt waits for a connection, so the number of attempts is bounded.
MAX_ADDRESSES_TRIED = 3
# Longest wait for the name resolution of one request. The lookup runs in a thread, which
# is abandoned (not stopped) when the wait ends.
DNS_TIMEOUT_SECONDS = 5.0
# Resolutions of outbound host names running at once, abandoned ones included. They run on
# their own threads ("outbound-dns"), never on the event loop's default executor, which
# also resolves the database and Redis hosts: a tenant's slow DNS cannot stall them.
MAX_CONCURRENT_RESOLUTIONS = 8
# Connections a transport may open at once; none is kept idle (see ``without_keepalive``).
MAX_CONNECTIONS = 100


_resolver = ThreadPoolExecutor(max_workers=MAX_CONCURRENT_RESOLUTIONS, thread_name_prefix="outbound-dns")
_resolutions_lock = threading.Lock()
_resolutions_running = 0


def _resolution_finished(_future: object) -> None:
    global _resolutions_running
    with _resolutions_lock:
        _resolutions_running -= 1


async def _resolve(url: str) -> tuple[str, ...]:
    """Resolve on the dedicated pool; refuse at once when every resolver thread is busy.

    Admission counts threads, not waiting requests: a lookup abandoned after
    ``DNS_TIMEOUT_SECONDS`` keeps its thread, and its slot, until it returns.
    """
    global _resolutions_running
    with _resolutions_lock:
        if _resolutions_running >= MAX_CONCURRENT_RESOLUTIONS:
            raise SSRFBlockedError("Too many host names are being resolved: try again later")
        _resolutions_running += 1
    future = _resolver.submit(resolve_public_addresses, url)
    future.add_done_callback(_resolution_finished)
    try:
        return await asyncio.wait_for(asyncio.wrap_future(future), DNS_TIMEOUT_SECONDS)
    except TimeoutError as err:
        raise SSRFBlockedError("The host name could not be resolved in time") from err


class PinnedAddressMixin:
    """Send each request to a validated address of its host; mix in before an HTTP transport.

    At most ``MAX_ADDRESSES_TRIED`` addresses are tried, and together they share the request's
    connect timeout: each attempt gets what is left of it. Before the response, a request waits
    at most ``DNS_TIMEOUT_SECONDS`` for the resolution plus one connect timeout for the
    addresses tried. ``connect_errors`` names the exceptions after which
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
                # Keelstone: a tenant's endpoint does not receive this service's trace context
                # (trace id, sampling): its client span and ``traceparent`` header are skipped.
                with suppress_http_instrumentation():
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
