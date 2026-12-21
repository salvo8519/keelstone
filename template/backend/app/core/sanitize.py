"""Input sanitization utilities.

This module provides security-focused input sanitization functions:
- HTML sanitization to prevent XSS attacks
- Path traversal prevention for file operations
- Webhook URL validation to prevent SSRF attacks
- Common input cleaning utilities

Note: SQL injection is prevented by using SQLAlchemy ORM with parameterized queries.
"""

import html
import ipaddress
import logging
import os
import re
import socket
import unicodedata
from pathlib import Path
from typing import TypeVar
from urllib.parse import urlparse, urlsplit

DEFAULT_ALLOWED_TAGS = frozenset({
    "a", "abbr", "acronym", "b", "blockquote", "br", "code",
    "em", "i", "li", "ol", "p", "pre", "strong", "ul",
})

DEFAULT_ALLOWED_ATTRIBUTES = {
    "a": frozenset({"href", "title", "rel"}),
    "abbr": frozenset({"title"}),
    "acronym": frozenset({"title"}),
}

WEBHOOK_ALLOWED_SCHEMES = frozenset({"http", "https"})

# Shared Address Space (RFC 6598) — CGNAT range.
# Python 3.11+ no longer classifies 100.64.0.0/10 as private or reserved,
# so we block it explicitly. Covers cloud metadata endpoints like
# Alibaba Cloud's 100.100.100.200.
_CGNAT_NETWORK = ipaddress.ip_network("100.64.0.0/10")

logger = logging.getLogger(__name__)

# The message of every refused address: the resolved address goes to the log only, never
# to the user, the model or a stored delivery (it would map the internal network).
BLOCKED_ADDRESS_MESSAGE = "The address is not public: requests to internal networks are not allowed"


class SSRFBlockedError(ValueError):
    """Raised when a URL is blocked by SSRF protection.

    Dedicated exception type to avoid fragile string matching when
    distinguishing SSRF blocks from other ValueErrors.
    """


def sanitize_html(
    content: str,
    allowed_tags: frozenset[str] | None = None,
    strip: bool = True,
) -> str:
    """Sanitize HTML content to prevent XSS attacks.

    This is a simple implementation that escapes all HTML.
    For rich text support, consider using the `bleach` library.

    Args:
        content: The HTML content to sanitize.
        allowed_tags: Not used in simple mode (for bleach compatibility).
        strip: Not used in simple mode (for bleach compatibility).

    Returns:
        Escaped HTML-safe string.

    Example:
        >>> sanitize_html("<script>alert('xss')</script>")
        "&lt;script&gt;alert('xss')&lt;/script&gt;"
    """
    if not content:
        return ""

    return html.escape(content)


def sanitize_filename(filename: str, allow_unicode: bool = False) -> str:
    """Sanitize a filename to prevent path traversal and unsafe characters.

    Args:
        filename: The filename to sanitize.
        allow_unicode: Whether to allow unicode characters.

    Returns:
        A safe filename string.

    Example:
        >>> sanitize_filename("../../../etc/passwd")
        "etc_passwd"
        >>> sanitize_filename("hello world.txt")
        "hello_world.txt"
    """
    if not filename:
        return ""

    if allow_unicode:
        filename = unicodedata.normalize("NFKC", filename)
    else:
        filename = (
            unicodedata.normalize("NFKD", filename)
            .encode("ascii", "ignore")
            .decode("ascii")
        )

    filename = os.path.basename(filename)
    filename = filename.replace("\x00", "")

    filename = re.sub(r"[/\\:*?\"<>|]", "_", filename)
    filename = re.sub(r"[\s_]+", "_", filename)
    filename = filename.strip("._")

    if not filename:
        return "unnamed"

    return filename


def validate_safe_path(
    base_dir: Path | str,
    user_path: str,
) -> Path:
    """Validate that a user-provided path is within the allowed base directory.

    Prevents path traversal attacks by ensuring the resolved path (symbolic links
    followed) is within the expected directory. A relative path is taken from
    ``base_dir``; an absolute one must already lie inside it.

    Keelstone: upstream reduced the path to its last component (sanitize_filename), so
    "images/photo.jpg" became "photo.jpg" and "/etc/passwd" became "etc_passwd" under
    the base directory instead of being refused.

    Args:
        base_dir: The base directory that all paths must be within.
        user_path: The user-provided path to validate.

    Returns:
        The resolved, safe path.

    Raises:
        ValueError: If the path would escape the base directory, or holds a NUL byte.

    Example:
        >>> validate_safe_path("/uploads", "../../../etc/passwd")
        Raises ValueError
        >>> validate_safe_path("/uploads", "images/photo.jpg")
        Path("/uploads/images/photo.jpg")
    """
    if "\x00" in user_path:
        raise ValueError("Path contains a NUL byte")
    base_path = Path(base_dir).resolve()
    full_path = (base_path / user_path).resolve()

    try:
        full_path.relative_to(base_path)
    except ValueError as err:
        raise ValueError(
            f"Path traversal detected: {user_path!r} would escape {base_dir!r}"
        ) from err

    return full_path


def _is_ip_blocked(ip_str: str) -> bool:
    """Check if an IP address is private, reserved, loopback, or link-local.

    The one rule for outbound addresses: validation and the pinned transport
    (``app/core/public_http.py``) both use it. An IPv4-mapped IPv6 address is
    judged as its IPv4 address (Python leaves ``::ffff:100.64.0.0/106`` public);
    IPv6 site-local addresses and any address with a zone (scope id) are refused.
    The 6to4 (``2002::/16``), Teredo (``2001::/32``) and NAT64 (``64:ff9b::/96``)
    prefixes need no decoding: Python 3.13 classifies them as private or reserved,
    so they are refused whole.

    Args:
        ip_str: The IP address string to check.

    Returns:
        True if the address should be blocked, False if it's safe.
    """
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        # If we can't parse it, block it to be safe
        return True

    if isinstance(addr, ipaddress.IPv6Address):
        if addr.scope_id or addr.is_site_local:
            return True
        if addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
    return (
        addr.is_private
        or addr.is_reserved
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_multicast
        or addr.is_unspecified
        or addr in _CGNAT_NETWORK
    )


def validate_webhook_url(
    url: str,
    allowed_schemes: frozenset[str] | None = None,
) -> str:
    """Check the syntax and the current DNS answers of a URL before it is saved.

    This does not protect the request itself: DNS can answer differently when
    the client connects (DNS rebinding). Every outbound request to a URL chosen
    by a user, a tenant or a remote server goes through
    ``app.core.public_http.PublicHTTPTransport``, which resolves once and
    connects to the address it checked.

    Raises:
        SSRFBlockedError: If the URL is blocked by SSRF protection.
        ValueError: If the URL is malformed.
    """
    resolve_public_addresses(url, allowed_schemes)
    return url


def resolve_public_addresses(
    url: str,
    allowed_schemes: frozenset[str] | None = None,
) -> tuple[str, ...]:
    """Resolve the host of ``url`` and return its addresses, only if every one is public.

    Checks the scheme (http and https by default), refuses userinfo, and refuses
    a host with any private, reserved, loopback, link-local or IPv4-embedding
    address (``_is_ip_blocked``). Blocking I/O: call it from a thread in async code.

    Raises:
        SSRFBlockedError: If the URL is blocked by SSRF protection.
        ValueError: If the URL is malformed.
    """
    if allowed_schemes is None:
        allowed_schemes = WEBHOOK_ALLOWED_SCHEMES

    try:
        parsed = urlparse(url)
    except Exception as err:
        raise ValueError(f"Invalid webhook URL: {url!r}") from err

    if parsed.scheme not in allowed_schemes:
        raise SSRFBlockedError(
            f"URL scheme {parsed.scheme!r} is not allowed. "
            f"Allowed schemes: {', '.join(sorted(allowed_schemes))}"
        )

    hostname = parsed.hostname
    if not hostname:
        raise ValueError(f"Invalid webhook URL: no hostname found in {url!r}")

    # Reject URLs with userinfo (credentials) to prevent URL parsing ambiguities
    # e.g. http://user:pass@host/ or http://foo@169.254.169.254%00@public.com/
    if parsed.username is not None or parsed.password is not None:
        raise SSRFBlockedError(
            "Webhook URL must not contain credentials (userinfo). "
            "Remove the user:password@ portion from the URL."
        )

    try:
        addr = ipaddress.ip_address(hostname)
        if _is_ip_blocked(str(addr)):
            logger.warning("outbound_address_refused", extra={"host": hostname, "address": str(addr)})
            raise SSRFBlockedError(BLOCKED_ADDRESS_MESSAGE)
        return (str(addr),)
    except SSRFBlockedError:
        raise
    except ValueError:
        # Not an IP literal — continue to DNS resolution below
        pass

    default_port = 443 if parsed.scheme == "https" else 80
    port = parsed.port or default_port

    try:
        addr_infos = socket.getaddrinfo(hostname, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as err:
        raise SSRFBlockedError(f"The host name {hostname!r} could not be resolved") from err

    if not addr_infos:
        raise SSRFBlockedError(f"The host name {hostname!r} could not be resolved")

    addresses = tuple(dict.fromkeys(str(info[4][0]) for info in addr_infos))
    # An IPv6 answer may carry its zone in the socket address rather than the text.
    zoned = any(len(info[4]) > 3 and info[4][3] for info in addr_infos)
    blocked = [address for address in addresses if _is_ip_blocked(address)]
    if blocked or zoned:
        logger.warning("outbound_address_refused", extra={"host": hostname, "address": ", ".join(blocked) or "zoned"})
        raise SSRFBlockedError(BLOCKED_ADDRESS_MESSAGE)

    return addresses



def normalize_endpoint_url(url: str) -> str:
    """The canonical form of a service endpoint: ``scheme://host[:port]``.

    Lower-case scheme and host, the default port dropped, IPv6 hosts in brackets.
    Refuses anything but http and https, user information, a path other than
    "/", a query and a fragment, so two spellings of one endpoint compare equal
    and an endpoint cannot smuggle a second address.

    Raises:
        ValueError: If the URL is not a bare http or https endpoint.
    """
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError as err:
        raise ValueError(f"Invalid endpoint URL: {url!r}") from err
    scheme = parts.scheme.lower()
    if scheme not in WEBHOOK_ALLOWED_SCHEMES or not parts.hostname:
        raise ValueError(f"Invalid endpoint URL: {url!r} (an http or https URL with a host is required)")
    if parts.username is not None or parts.password is not None:
        raise ValueError(f"Invalid endpoint URL: {url!r} (user information is not allowed)")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ValueError(f"Invalid endpoint URL: {url!r} (no path, query or fragment)")
    host = parts.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    default_port = 443 if scheme == "https" else 80
    return f"{scheme}://{host}" + (f":{port}" if port is not None and port != default_port else "")

def sanitize_string(
    value: str,
    max_length: int | None = None,
    allow_newlines: bool = True,
    strip_whitespace: bool = True,
) -> str:
    """Sanitize a string input with various options.

    Args:
        value: The string to sanitize.
        max_length: Maximum allowed length (truncates if exceeded).
        allow_newlines: Whether to preserve newlines.
        strip_whitespace: Whether to strip leading/trailing whitespace.

    Returns:
        Sanitized string.
    """
    if not value:
        return ""

    if allow_newlines:
        value = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", value)
    else:
        value = re.sub(r"[\x00-\x1f\x7f]", "", value)

    if strip_whitespace:
        value = value.strip()

    if max_length is not None and len(value) > max_length:
        value = value[:max_length]

    return value


def sanitize_email(email: str) -> str:
    """Basic email sanitization.

    Note: For proper email validation, use Pydantic's EmailStr type.
    This function only performs basic cleaning.

    Args:
        email: The email address to sanitize.

    Returns:
        Lowercased, stripped email.
    """
    if not email:
        return ""

    return email.strip().lower()


T = TypeVar("T", int, float)


def sanitize_numeric(
    value: str | int | float,
    value_type: type[T],
    min_value: T | None = None,
    max_value: T | None = None,
    default: T | None = None,
) -> T | None:
    """Sanitize and validate a numeric value.

    Args:
        value: The value to sanitize (can be string or numeric).
        value_type: The expected type (int or float).
        min_value: Minimum allowed value.
        max_value: Maximum allowed value.
        default: Default value if conversion fails.

    Returns:
        The sanitized numeric value, or default if invalid.

    Example:
        >>> sanitize_numeric("100", int, min_value=0, max_value=1000)
        100
        >>> sanitize_numeric("abc", int, default=0)
        0
    """
    try:
        result = value_type(value)

        if min_value is not None and result < min_value:
            result = min_value
        if max_value is not None and result > max_value:
            result = max_value

        return result
    except (ValueError, TypeError):
        return default


def escape_sql_like(pattern: str, escape_char: str = "\\") -> str:
    """Escape special characters in a LIKE pattern.

    Use this when building LIKE queries with user input.

    Args:
        pattern: The pattern to escape.
        escape_char: The escape character to use.

    Returns:
        Escaped pattern safe for use in LIKE queries.

    Example:
        >>> escape_sql_like("100%")
        "100\\%"
        >>> escape_sql_like("under_score")
        "under\\_score"
    """
    # Escape the escape character first, then special chars
    pattern = pattern.replace(escape_char, escape_char + escape_char)
    pattern = pattern.replace("%", escape_char + "%")
    pattern = pattern.replace("_", escape_char + "_")
    return pattern


# Keelstone: how much of a client address is kept where an address is stored or traced (span
# attributes, the session registry): the network, not the host, to limit personal data.
IPV4_PREFIX_LENGTH = 24
IPV6_PREFIX_LENGTH = 48


def ip_prefix(address: str) -> str | None:
    """The network of ``address`` (``203.0.113.0/24``, ``2001:db8:1::/48``), None if it is not
    an IP address (a host name or a socket path)."""
    try:
        ip = ipaddress.ip_address(address.strip())
    except ValueError:
        return None
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    length = IPV4_PREFIX_LENGTH if ip.version == 4 else IPV6_PREFIX_LENGTH
    return str(ipaddress.ip_network(f"{ip}/{length}", strict=False))
