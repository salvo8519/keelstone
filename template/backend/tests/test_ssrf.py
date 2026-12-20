"""Tests for SSRF protection in webhook URL validation.

Covers validate_webhook_url() and _is_ip_blocked() from app.core.sanitize.
"""

from unittest.mock import patch

import pytest

from app.core.sanitize import (
    SSRFBlockedError,
    _is_ip_blocked,
    normalize_endpoint_url,
    resolve_public_addresses,
    validate_webhook_url,
)


# _is_ip_blocked


class TestIsIpBlocked:
    """Tests for the _is_ip_blocked helper."""

    @pytest.mark.parametrize(
        "ip",
        [
            "127.0.0.1",
            "10.0.0.1",
            "172.16.0.1",
            "192.168.1.1",
            "169.254.169.254",
            "0.0.0.0",
            "::1",
            "fe80::1",
            "fc00::1",
            "100.100.100.200",  # CGNAT / Alibaba Cloud metadata
            "100.64.0.1",  # CGNAT range start (RFC 6598)
        ],
    )
    def test_blocked_ips(self, ip: str):
        assert _is_ip_blocked(ip) is True

    @pytest.mark.parametrize(
        "ip",
        [
            "8.8.8.8",
            "1.1.1.1",
            "93.184.216.34",  # example.com
            "2606:4700:4700::1111",  # Cloudflare public DNS IPv6
        ],
    )
    def test_allowed_ips(self, ip: str):
        assert _is_ip_blocked(ip) is False

    def test_unparseable_ip_is_blocked(self):
        """If we can't parse it, we block it (fail-closed)."""
        assert _is_ip_blocked("not-an-ip") is True


# validate_webhook_url — scheme validation


class TestSchemeValidation:
    """Blocked schemes must raise SSRFBlockedError."""

    @pytest.mark.parametrize(
        "url",
        [
            "file:///etc/passwd",
            "ftp://mirror.example.com/pub",
            "gopher://evil.com/",
            "data:text/html,<h1>hi</h1>",
        ],
    )
    def test_blocked_schemes(self, url: str):
        with pytest.raises(SSRFBlockedError):
            validate_webhook_url(url)

    def test_empty_scheme_is_rejected(self):
        with pytest.raises((SSRFBlockedError, ValueError)):
            validate_webhook_url("://example.com/hook")


# validate_webhook_url — IP-literal URLs


class TestDirectIpUrls:
    """URLs with IP-address hostnames (no DNS involved)."""

    @pytest.mark.parametrize(
        "url",
        [
            "http://127.0.0.1/hook",
            "https://169.254.169.254/latest/meta-data/",
            "http://10.0.0.1:8080/callback",
            "http://192.168.1.1/hook",
            "http://[::1]/hook",
            "http://0.0.0.0/hook",
            "http://100.100.100.200/latest/meta-data/",  # CGNAT / Alibaba metadata
        ],
    )
    def test_private_ip_blocked(self, url: str):
        with pytest.raises(SSRFBlockedError):
            validate_webhook_url(url)

    def test_public_ip_allowed(self):
        """A public IP should pass validation (DNS resolution is skipped)."""
        url = "https://93.184.216.34/webhook"
        assert validate_webhook_url(url) == url


# validate_webhook_url — DNS resolution to private IP


class TestDnsResolution:
    """DNS resolving to a private IP must be blocked."""

    def _mock_getaddrinfo_private(self, *args, **kwargs):
        """Return a private IP for any hostname."""
        return [
            (2, 1, 6, "", ("127.0.0.1", 443)),
        ]

    def _mock_getaddrinfo_public(self, *args, **kwargs):
        """Return a public IP for any hostname."""
        return [
            (2, 1, 6, "", ("93.184.216.34", 443)),
        ]

    def test_dns_resolves_to_private_ip(self):
        with (
            patch("app.core.sanitize.socket.getaddrinfo", self._mock_getaddrinfo_private),
            pytest.raises(SSRFBlockedError),
        ):
            validate_webhook_url("https://evil.attacker.com/hook")

    def test_dns_resolves_to_public_ip(self):
        with patch("app.core.sanitize.socket.getaddrinfo", self._mock_getaddrinfo_public):
            result = validate_webhook_url("https://example.com/webhook")
            assert result == "https://example.com/webhook"


# validate_webhook_url — edge cases


class TestEdgeCases:
    """Edge cases: empty URL, missing hostname, credentials in URL."""

    def test_empty_url(self):
        with pytest.raises((SSRFBlockedError, ValueError)):
            validate_webhook_url("")

    def test_no_hostname(self):
        with pytest.raises(ValueError):
            validate_webhook_url("https:///path")

    def test_url_with_credentials_rejected(self):
        """URLs with userinfo (user:pass@) should be rejected."""
        with pytest.raises(SSRFBlockedError):
            validate_webhook_url("http://user:pass@internal.example.com/hook")

    def test_url_with_username_only_rejected(self):
        with pytest.raises(SSRFBlockedError):
            validate_webhook_url("http://admin@169.254.169.254/")

    def test_allowed_https_url(self):
        """A normal public URL should pass (mock DNS to avoid network calls)."""
        with patch(
            "app.core.sanitize.socket.getaddrinfo",
            return_value=[(2, 1, 6, "", ("93.184.216.34", 443))],
        ):
            result = validate_webhook_url("https://example.com/webhook")
            assert result == "https://example.com/webhook"

    def test_allowed_http_url(self):
        """An http:// URL to a public IP should also pass."""
        with patch(
            "app.core.sanitize.socket.getaddrinfo",
            return_value=[(2, 1, 6, "", ("93.184.216.34", 80))],
        ):
            result = validate_webhook_url("http://example.com/webhook")
            assert result == "http://example.com/webhook"


# One test per address class. The IPv4-mapped shared addresses, IPv6 site-local and zoned
# addresses passed before Keelstone #68; the other classes document the rule.


@pytest.mark.parametrize(
    ("address_class", "ip"),
    [
        ("IPv4-mapped shared address (Alibaba Cloud metadata)", "::ffff:100.100.100.200"),
        ("IPv4-mapped shared address space", "::ffff:100.64.0.1"),
        ("IPv6 site-local", "fec0::1"),
        ("IPv6 with a zone", "fe80::1%eth0"),
        ("IPv6 global with a zone", "2606:2800:220:1::1%1"),
        ("private", "10.1.2.3"),
        ("loopback", "127.0.0.1"),
        ("link-local metadata", "169.254.169.254"),
        ("reserved", "240.0.0.1"),
        ("multicast", "224.0.0.1"),
        ("unspecified", "::"),
        ("shared address space", "100.64.0.1"),
        ("unique local IPv6", "fd00::1"),
        ("IPv4-mapped loopback", "::ffff:127.0.0.1"),
        ("IPv4-mapped metadata", "::ffff:169.254.169.254"),
        ("6to4", "2002:a00:1::1"),
        ("NAT64", "64:ff9b::a9fe:a9fe"),
        ("Teredo", "2001:0:4136:e378:8000:63bf:3fff:fdd2"),
    ],
)
def test_address_class_is_refused(address_class: str, ip: str):
    assert _is_ip_blocked(ip) is True, address_class
    if "%" not in ip:
        with pytest.raises(SSRFBlockedError):
            resolve_public_addresses(f"http://{ip if ':' not in ip else f'[{ip}]'}/")


def test_a_zoned_answer_is_refused():
    infos = [(10, 1, 6, "", ("fe80::1", 443, 0, 2))]
    with (
        patch("app.core.sanitize.socket.getaddrinfo", return_value=infos),
        pytest.raises(SSRFBlockedError),
    ):
        resolve_public_addresses("https://zoned.example/")


def test_refusal_does_not_reveal_the_internal_address(caplog):
    infos = [(2, 1, 6, "", ("10.20.30.40", 443))]
    with (
        caplog.at_level("WARNING", logger="app.core.sanitize"),
        patch("app.core.sanitize.socket.getaddrinfo", return_value=infos),
        pytest.raises(SSRFBlockedError) as exc_info,
    ):
        resolve_public_addresses("https://internal.example/")
    assert "10.20.30.40" not in str(exc_info.value)
    assert any(getattr(record, "address", "") == "10.20.30.40" for record in caplog.records)


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("HTTPS://MinIO.Example.com:443/", "https://minio.example.com"),
        ("http://minio.example.com:80", "http://minio.example.com"),
        ("http://minio:9000", "http://minio:9000"),
        ("https://[2001:DB8::1]:8443", "https://[2001:db8::1]:8443"),
    ],
)
def test_endpoint_url_is_normalised(url: str, expected: str):
    assert normalize_endpoint_url(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "ftp://minio.example.com",
        "https://user:pass@minio.example.com",
        "https://minio.example.com/bucket",
        "https://minio.example.com/?x=1",
        "https://minio.example.com/#f",
        "https://minio.example.com:99999",
        "minio.example.com",
    ],
)
def test_endpoint_url_with_more_than_an_origin_is_refused(url: str):
    with pytest.raises(ValueError):
        normalize_endpoint_url(url)


def test_ipv4_mapped_public_address_is_allowed():
    assert _is_ip_blocked("::ffff:93.184.216.34") is False


def test_resolution_returns_every_public_address_once():
    infos = [
        (2, 1, 6, "", ("93.184.216.34", 443)),
        (10, 1, 6, "", ("2606:2800:220:1::1", 443, 0, 0)),
        (2, 1, 6, "", ("93.184.216.34", 443)),
    ]
    with patch("app.core.sanitize.socket.getaddrinfo", return_value=infos):
        assert resolve_public_addresses("https://example.com/") == ("93.184.216.34", "2606:2800:220:1::1")


def test_resolution_refuses_a_name_with_one_private_address():
    infos = [(2, 1, 6, "", ("93.184.216.34", 443)), (2, 1, 6, "", ("10.0.0.5", 443))]
    with (
        patch("app.core.sanitize.socket.getaddrinfo", return_value=infos),
        pytest.raises(SSRFBlockedError),
    ):
        resolve_public_addresses("https://example.com/")


# SSRFBlockedError is a subclass of ValueError


class TestSSRFBlockedError:
    """The dedicated exception type preserves backward compatibility."""

    def test_is_value_error_subclass(self):
        assert issubclass(SSRFBlockedError, ValueError)

    def test_catchable_as_value_error(self):
        with pytest.raises(ValueError):
            raise SSRFBlockedError("blocked")
