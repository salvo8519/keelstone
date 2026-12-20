"""Outbound requests connect to the address that was validated and keep TLS on the host name.

Ported from the upstream template (vstorm 0.2.23, ``tests/test_public_http.py``) and extended
with the cases of the 0.2.0 threat model: every address class, DNS rebinding, redirects and a
real TLS handshake.
"""

import asyncio
import datetime
import itertools
import ssl
import threading
import time
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from app.core import public_http
from app.core.public_http import MAX_ADDRESSES_TRIED, MAX_CONCURRENT_RESOLUTIONS, PublicHTTPTransport
from app.core.sanitize import SSRFBlockedError, validate_webhook_url

pytestmark = pytest.mark.anyio

PUBLIC = "93.184.216.34"


def _addrinfo(*addresses: str) -> list[tuple]:
    return [(2 if ":" not in a else 10, 1, 6, "", (a, 443)) for a in addresses]


def _dns(table: dict[str, list[str]]) -> Callable[..., list[tuple]]:
    """A resolver that answers from ``table``; each lookup takes the next answer of a list."""
    answers = {name: list(values) for name, values in table.items()}

    def getaddrinfo(host: str, *_args: object, **_kwargs: object) -> list[tuple]:
        values = answers[host]
        return _addrinfo(values.pop(0) if len(values) > 1 else values[0])

    return getaddrinfo


async def test_transport_connects_to_the_resolved_address() -> None:
    request = httpx.Request("GET", "https://example.com:8443/page")
    send = AsyncMock(return_value=httpx.Response(200))
    with (
        patch("app.core.public_http.resolve_public_addresses", return_value=("1.1.1.1",)) as resolve,
        patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send),
    ):
        async with PublicHTTPTransport() as transport:
            response = await transport.handle_async_request(request)

    assert response.status_code == 200
    resolve.assert_called_once_with("https://example.com:8443/page")
    pinned = send.call_args.args[0]
    assert str(pinned.url) == "https://1.1.1.1:8443/page"
    assert pinned.headers["host"] == "example.com:8443"
    assert pinned.extensions["sni_hostname"] == "example.com"


async def test_transport_pins_an_ipv6_address() -> None:
    send = AsyncMock(return_value=httpx.Response(200))
    with (
        patch("app.core.public_http.resolve_public_addresses", return_value=("2606:2800:220:1::1",)),
        patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send),
    ):
        async with PublicHTTPTransport() as transport:
            await transport.handle_async_request(httpx.Request("GET", "https://example.com/"))

    assert str(send.call_args.args[0].url) == "https://[2606:2800:220:1::1]/"


async def test_transport_does_not_send_without_a_validated_address() -> None:
    request = httpx.Request("GET", "https://example.com/page")
    send = AsyncMock()
    with (
        patch("app.core.public_http.resolve_public_addresses", side_effect=SSRFBlockedError),
        patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send),
    ):
        async with PublicHTTPTransport() as transport:
            with pytest.raises(SSRFBlockedError):
                await transport.handle_async_request(request)
    send.assert_not_awaited()


@pytest.mark.parametrize(
    "address",
    [
        "10.0.0.1",
        "172.16.0.1",
        "192.168.1.1",
        "127.0.0.1",
        "169.254.169.254",
        "240.0.0.1",
        "100.64.0.1",
        "::1",
        "fe80::1",
        "fd00::1",
        "::ffff:127.0.0.1",
        "::ffff:169.254.169.254",
    ],
)
async def test_name_resolving_to_an_internal_address_is_never_contacted(address: str) -> None:
    send = AsyncMock()
    with (
        patch("app.core.sanitize.socket.getaddrinfo", return_value=_addrinfo(address)),
        patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send),
    ):
        async with httpx.AsyncClient(transport=PublicHTTPTransport()) as client:
            with pytest.raises(SSRFBlockedError):
                await client.get("https://internal.example/")
    send.assert_not_awaited()


async def test_dns_rebinding_after_validation_is_refused() -> None:
    """The name is public when the URL is saved and private when the request is sent."""
    send = AsyncMock()
    resolver = _dns({"rebind.example": [PUBLIC, "169.254.169.254"]})
    with (
        patch("app.core.sanitize.socket.getaddrinfo", side_effect=resolver),
        patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send),
    ):
        assert validate_webhook_url("https://rebind.example/hook") == "https://rebind.example/hook"
        async with httpx.AsyncClient(transport=PublicHTTPTransport()) as client:
            with pytest.raises(SSRFBlockedError):
                await client.post("https://rebind.example/hook", content=b"{}")
    send.assert_not_awaited()


async def test_connection_uses_the_answer_that_was_checked() -> None:
    """One lookup per request; the connection gets an address literal, so no second lookup."""
    send = AsyncMock(return_value=httpx.Response(200))
    resolver = MagicMock(side_effect=_dns({"example.com": [PUBLIC, "10.0.0.1"]}))
    with (
        patch("app.core.sanitize.socket.getaddrinfo", side_effect=resolver),
        patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send),
    ):
        async with httpx.AsyncClient(transport=PublicHTTPTransport()) as client:
            await client.get("https://example.com/")

    assert resolver.call_count == 1
    assert send.call_args.args[0].url.host == PUBLIC


@pytest.mark.parametrize("location", ["http://169.254.169.254/latest/meta-data/", "http://internal.example/"])
async def test_redirect_to_an_internal_address_is_refused(location: str) -> None:
    seen: list[str] = []

    async def send(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(302, headers={"Location": location})

    resolver = _dns({"example.com": [PUBLIC], "internal.example": ["10.0.0.7"]})
    with (
        patch("app.core.sanitize.socket.getaddrinfo", side_effect=resolver),
        patch.object(httpx.AsyncHTTPTransport, "handle_async_request", AsyncMock(side_effect=send)),
    ):
        async with httpx.AsyncClient(transport=PublicHTTPTransport(), follow_redirects=True) as client:
            with pytest.raises(SSRFBlockedError):
                await client.get("https://example.com/start")

    assert seen == [f"https://{PUBLIC}/start"]


async def test_next_address_is_tried_when_a_connection_fails() -> None:
    send = AsyncMock(side_effect=[httpx.ConnectError("refused"), httpx.Response(200)])
    with (
        patch("app.core.public_http.resolve_public_addresses", return_value=("1.1.1.1", "1.0.0.1")),
        patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send),
    ):
        async with PublicHTTPTransport() as transport:
            response = await transport.handle_async_request(httpx.Request("GET", "https://example.com/"))

    assert response.status_code == 200
    assert [call.args[0].url.host for call in send.call_args_list] == ["1.1.1.1", "1.0.0.1"]


# TLS: a real handshake with a local server whose certificate names a host, not an address.


def _certificate_authority(tmp: Path, server_name: str) -> tuple[ssl.SSLContext, ssl.SSLContext]:
    """A client context trusting a new CA, and a server context with a certificate for ``server_name``."""
    now = datetime.datetime.now(datetime.UTC)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Test CA")])
    ca = (
        x509.CertificateBuilder()
        .subject_name(ca_name)
        .issuer_name(ca_name)
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=1))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=False,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    key = ec.generate_private_key(ec.SECP256R1())
    leaf = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, server_name)]))
        .issuer_name(ca_name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=1))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(server_name)]), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256())
    )
    cert_file, key_file = tmp / "server.pem", tmp / "server.key"
    cert_file.write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    server = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    server.load_cert_chain(cert_file, key_file)
    client = ssl.create_default_context(cadata=ca.public_bytes(serialization.Encoding.PEM).decode())
    return client, server


@asynccontextmanager
async def _tls_server(context: ssl.SSLContext, seen_sni: list[str | None]) -> AsyncGenerator[int]:
    def sni(_sock: ssl.SSLObject, name: str | None, _ctx: ssl.SSLContext) -> None:
        seen_sni.append(name)

    context.sni_callback = sni

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nok")
            await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError, ssl.SSLError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=context)
    try:
        yield server.sockets[0].getsockname()[1]
    finally:
        server.close()
        await server.wait_closed()


async def test_tls_is_verified_against_the_host_name(tmp_path: Path) -> None:
    client_context, server_context = _certificate_authority(tmp_path, "public.example")
    seen_sni: list[str | None] = []
    async with _tls_server(server_context, seen_sni) as port:
        # The test server listens on loopback; the resolver is replaced so it counts as validated.
        with patch("app.core.public_http.resolve_public_addresses", return_value=("127.0.0.1",)):
            async with httpx.AsyncClient(transport=PublicHTTPTransport(verify=client_context)) as client:
                response = await client.get(f"https://public.example:{port}/")

    assert response.status_code == 200
    assert response.text == "ok"
    assert seen_sni == ["public.example"]
    # The certificate names no address: the handshake succeeded on the host name alone.


async def test_tls_refuses_a_certificate_for_another_host(tmp_path: Path) -> None:
    client_context, server_context = _certificate_authority(tmp_path, "other.example")
    async with _tls_server(server_context, []) as port:
        with patch("app.core.public_http.resolve_public_addresses", return_value=("127.0.0.1",)):
            async with httpx.AsyncClient(transport=PublicHTTPTransport(verify=client_context)) as client:
                with pytest.raises(httpx.ConnectError, match=r"[Hh]ostname mismatch"):
                    await client.get(f"https://public.example:{port}/")


# Limits: unreachable addresses, slow resolvers, connection reuse and proxies.


async def test_unreachable_addresses_share_one_connect_timeout() -> None:
    """A host with many unreachable addresses holds the request for one connect timeout."""
    attempts: list[float] = []

    async def unreachable(request: httpx.Request) -> httpx.Response:
        budget = request.extensions["timeout"]["connect"]
        attempts.append(budget)
        await asyncio.sleep(min(budget, 0.25))
        raise httpx.ConnectTimeout("timed out")

    addresses = tuple(f"93.184.216.{n}" for n in range(1, 31))
    connect_timeout = 0.6
    with (
        patch("app.core.public_http.resolve_public_addresses", return_value=addresses),
        patch.object(httpx.AsyncHTTPTransport, "handle_async_request", AsyncMock(side_effect=unreachable)),
    ):
        async with httpx.AsyncClient(
            transport=PublicHTTPTransport(), timeout=httpx.Timeout(30.0, connect=connect_timeout)
        ) as client:
            started = time.monotonic()
            with pytest.raises(httpx.ConnectTimeout):
                await client.get("https://many.example/")
            elapsed = time.monotonic() - started

    assert len(attempts) <= MAX_ADDRESSES_TRIED
    assert elapsed < connect_timeout + 0.2
    # Each attempt gets what is left of the budget, never a full connect timeout again.
    assert all(later < earlier for earlier, later in itertools.pairwise(attempts))


async def test_at_most_three_addresses_are_tried() -> None:
    send = AsyncMock(side_effect=httpx.ConnectError("refused"))
    addresses = tuple(f"93.184.216.{n}" for n in range(1, 31))
    with (
        patch("app.core.public_http.resolve_public_addresses", return_value=addresses),
        patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send),
    ):
        async with httpx.AsyncClient(transport=PublicHTTPTransport()) as client:
            with pytest.raises(httpx.ConnectError):
                await client.get("https://many.example/")

    assert send.await_count == MAX_ADDRESSES_TRIED == 3


async def test_read_timeout_is_left_to_the_connection() -> None:
    send = AsyncMock(return_value=httpx.Response(200))
    with (
        patch("app.core.public_http.resolve_public_addresses", return_value=(PUBLIC,)),
        patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send),
    ):
        async with httpx.AsyncClient(
            transport=PublicHTTPTransport(), timeout=httpx.Timeout(30.0, connect=2.0)
        ) as client:
            await client.get("https://example.com/")

    timeouts = send.call_args.args[0].extensions["timeout"]
    assert timeouts["read"] == 30.0
    assert 0 < timeouts["connect"] <= 2.0


async def test_slow_resolution_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    def slow(*_args: object, **_kwargs: object) -> list[tuple]:
        time.sleep(0.5)
        return _addrinfo(PUBLIC)

    monkeypatch.setattr("app.core.public_http.DNS_TIMEOUT_SECONDS", 0.05)
    send = AsyncMock()
    with (
        patch("app.core.sanitize.socket.getaddrinfo", side_effect=slow),
        patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send),
    ):
        async with httpx.AsyncClient(transport=PublicHTTPTransport()) as client:
            with pytest.raises(SSRFBlockedError):
                await client.get("https://slow.example/")
    send.assert_not_awaited()


@asynccontextmanager
async def _http_server(connections: list[str]) -> AsyncGenerator[int]:
    """A plain HTTP server on loopback that records the Host header of every connection."""

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            host = next(
                line.split(b":", 1)[1].strip().decode()
                for line in head.split(b"\r\n")
                if line.lower().startswith(b"host:")
            )
            connections.append(host)
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
            await writer.drain()
            # Keep the connection open, as a server allowing keep-alive would.
            await reader.read()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    try:
        yield server.sockets[0].getsockname()[1]
    finally:
        server.close()


async def test_no_connection_is_reused_across_host_names() -> None:
    """Two names on one address get two connections: the pool keeps none idle."""
    connections: list[str] = []
    async with _http_server(connections) as port:
        with patch("app.core.public_http.resolve_public_addresses", return_value=("127.0.0.1",)):
            async with httpx.AsyncClient(transport=PublicHTTPTransport()) as client:
                await client.get(f"http://first.example:{port}/")
                await client.get(f"http://second.example:{port}/")
                await client.get(f"http://first.example:{port}/")

    assert connections == [f"first.example:{port}", f"second.example:{port}", f"first.example:{port}"]


async def test_environment_proxies_are_not_used(monkeypatch: pytest.MonkeyPatch) -> None:
    """A proxy would resolve the name again: the request goes straight to the pinned address."""
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        monkeypatch.setenv(name, "http://proxy.invalid:3128")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)
    connections: list[str] = []
    async with _http_server(connections) as port:
        with patch("app.core.public_http.resolve_public_addresses", return_value=("127.0.0.1",)):
            async with httpx.AsyncClient(transport=PublicHTTPTransport(), timeout=5.0) as client:
                response = await client.get(f"http://public.example:{port}/")

    assert response.text == "ok"
    assert connections == [f"public.example:{port}"]


async def test_slow_outbound_dns_does_not_stall_other_resolutions(monkeypatch: pytest.MonkeyPatch) -> None:
    """Outbound lookups run on their own bounded pool: the default executor, which also
    resolves the database and Redis hosts, stays free, and an extra lookup is refused at once."""
    release = threading.Event()
    threads: list[str] = []

    def stuck(url: str) -> tuple[str, ...]:
        threads.append(threading.current_thread().name)
        release.wait(10)
        return (PUBLIC,)

    assert await _resolver_idle()
    monkeypatch.setattr("app.core.public_http.resolve_public_addresses", stuck)
    monkeypatch.setattr("app.core.public_http.DNS_TIMEOUT_SECONDS", 0.2)
    send = AsyncMock(return_value=httpx.Response(200))
    loop = asyncio.get_running_loop()
    try:
        with patch.object(httpx.AsyncHTTPTransport, "handle_async_request", send):
            async with httpx.AsyncClient(transport=PublicHTTPTransport()) as client:
                # Every resolver thread is taken; the waits end, the threads stay busy.
                results = await asyncio.gather(
                    *(client.get(f"https://slow{n}.example/") for n in range(MAX_CONCURRENT_RESOLUTIONS)),
                    return_exceptions=True,
                )
                assert all(isinstance(result, SSRFBlockedError) for result in results)
                assert len(threads) == MAX_CONCURRENT_RESOLUTIONS
                assert all(name.startswith("outbound-dns") for name in threads)

                started = time.monotonic()
                await loop.getaddrinfo("localhost", 80)
                assert time.monotonic() - started < 1.0

                started = time.monotonic()
                with pytest.raises(SSRFBlockedError, match="Too many"):
                    await client.get("https://one-more.example/")
                assert time.monotonic() - started < 0.1
                send.assert_not_awaited()
    finally:
        release.set()
    # The slots come back when the lookups return.
    assert await _resolver_idle()


async def _resolver_idle(seconds: float = 5.0) -> bool:
    """Wait for lookups abandoned by earlier tests to return their resolver slots."""
    deadline = time.monotonic() + seconds
    while public_http._resolutions_running and time.monotonic() < deadline:
        await asyncio.sleep(0.01)
    return public_http._resolutions_running == 0
