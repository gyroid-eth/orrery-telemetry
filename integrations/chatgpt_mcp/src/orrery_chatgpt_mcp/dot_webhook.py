"""SSRF-resistant HTTPS webhook transport and Standard Webhooks signing.

The destination is resolved once per attempt, every resolved address must be
globally routable, and the TCP connection is pinned to a validated address while
TLS still verifies the original hostname. Redirects are never followed.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import ipaddress
import socket
import ssl
from dataclasses import dataclass
from typing import Any, Callable, Iterable
from urllib.parse import urlsplit

MAX_URL_LENGTH = 4096
MAX_RESPONSE_BODY = 64 * 1024
DEFAULT_TIMEOUT = 10.0
_SECRET_PREFIX = "whsec_"
_BASE64_CHARS = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=_-"
)


class WebhookError(Exception):
    """A categorized webhook failure. ``reason`` is safe to expose."""

    def __init__(self, reason: str, *, retryable: bool = False):
        self.reason = reason
        self.retryable = retryable
        super().__init__(reason)


class WebhookPausedError(WebhookError):
    """Raised before any socket write when a local pause/stop check fails."""

    def __init__(self):
        super().__init__("dot_paused", retryable=False)


class WebhookSecretError(ValueError):
    pass


@dataclass(frozen=True)
class CallbackTarget:
    url: str
    host: str
    port: int
    request_target: str
    host_header: str
    addresses: tuple[str, ...]


@dataclass(frozen=True)
class WebhookResponse:
    status: int
    body: bytes


def decode_secret(secret: Any) -> bytes:
    """Validate a Standard Webhooks ``whsec_`` secret and return its key bytes."""
    if not isinstance(secret, str) or not secret.startswith(_SECRET_PREFIX):
        raise WebhookSecretError("secret must start with whsec_")
    encoded = secret[len(_SECRET_PREFIX):]
    if not encoded or any(char not in _BASE64_CHARS for char in encoded):
        raise WebhookSecretError("secret is not base64")
    if any(char in encoded for char in "_-") and any(char in encoded for char in "+/"):
        raise WebhookSecretError("secret mixes base64 alphabets")
    normalized = encoded.translate(str.maketrans("-_", "+/"))
    padded = normalized + "=" * (-len(normalized) % 4)
    try:
        key = base64.b64decode(padded, validate=True)
    except Exception:
        raise WebhookSecretError("secret is not valid base64") from None
    if not 24 <= len(key) <= 64:
        raise WebhookSecretError("secret must decode to 24 to 64 bytes")
    return key


def sign(event_id: str, timestamp: int, body: bytes, secret: str) -> str:
    key = decode_secret(secret)
    message = (
        event_id.encode("utf-8") + b"." + str(int(timestamp)).encode("ascii")
        + b"." + body
    )
    digest = hmac.new(key, message, hashlib.sha256).digest()
    return "v1," + base64.b64encode(digest).decode("ascii")


def build_headers(
    event_id: str,
    timestamp: int,
    body: bytes,
    secret: str,
    subscription_id: str,
    *,
    old_secret: str | None = None,
) -> dict[str, str]:
    for label, value in (("event id", event_id), ("subscription id", subscription_id)):
        if not isinstance(value, str) or not value or any(
            char in value for char in "\r\n" + chr(0)
        ):
            raise WebhookSecretError("invalid " + label)
    signatures = [sign(event_id, timestamp, body, secret)]
    if old_secret is not None:
        signatures.append(sign(event_id, timestamp, body, old_secret))
    return {
        "Content-Type": "application/json",
        "webhook-id": event_id,
        "webhook-timestamp": str(int(timestamp)),
        "webhook-signature": " ".join(signatures),
        "X-MCP-Subscription-Id": subscription_id,
    }


def verify_signature(
    event_id: str,
    timestamp: int,
    body: bytes,
    secret: str,
    header: str,
) -> bool:
    """Verify a Standard Webhooks signature header using any listed v1 key."""
    key = decode_secret(secret)
    message = (
        event_id.encode("utf-8") + b"." + str(int(timestamp)).encode("ascii")
        + b"." + body
    )
    expected = base64.b64encode(hmac.new(key, message, hashlib.sha256).digest()).decode("ascii")
    if not isinstance(header, str):
        return False
    for token in header.split():
        if token.startswith("v1,") and hmac.compare_digest(token[3:], expected):
            return True
    return False


_BLOCKED_V4 = (ipaddress.ip_network("100.64.0.0/10"),)
_BLOCKED_V6 = (
    ipaddress.ip_network("64:ff9b::/96"),
    ipaddress.ip_network("64:ff9b:1::/48"),
)


def _check_address(address) -> None:
    if (
        not address.is_global
        or address.is_multicast
        or address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_reserved
        or address.is_unspecified
    ):
        raise WebhookError("non_public_address")
    if isinstance(address, ipaddress.IPv4Address):
        if any(address in network for network in _BLOCKED_V4):
            raise WebhookError("non_public_address")
        return
    if any(address in network for network in _BLOCKED_V6):
        raise WebhookError("non_public_address")
    if (
        address.ipv4_mapped is not None
        or address.sixtofour is not None
        or address.teredo is not None
    ):
        raise WebhookError("non_public_address")


def _check_public(ip_text: str) -> str:
    if not isinstance(ip_text, str) or "%" in ip_text:
        raise WebhookError("non_public_address")
    try:
        address = ipaddress.ip_address(ip_text)
    except ValueError:
        raise WebhookError("non_public_address") from None
    _check_address(address)
    return str(address)


def parse_callback_url(url: Any) -> tuple[str, str, str, str, str]:
    """Validate the literal URL constraints without touching the network."""
    if not isinstance(url, str) or not url or len(url) > MAX_URL_LENGTH:
        raise WebhookError("invalid_url")
    if any(ord(char) < 0x20 or ord(char) == 0x7F or char.isspace() for char in url):
        raise WebhookError("invalid_url")
    if "\\" in url or "#" in url:
        raise WebhookError("invalid_url")
    try:
        parts = urlsplit(url)
    except ValueError:
        raise WebhookError("invalid_url") from None
    if parts.scheme != "https":
        raise WebhookError("invalid_url")
    if parts.username is not None or parts.password is not None:
        raise WebhookError("invalid_url")
    if not parts.hostname:
        raise WebhookError("invalid_url")
    if "%" in parts.hostname:
        raise WebhookError("non_public_address")
    try:
        port = parts.port
    except ValueError:
        raise WebhookError("invalid_url") from None
    if port is None:
        port = 443
    if port != 443:
        raise WebhookError("invalid_url")
    try:
        host = parts.hostname.encode("idna").decode("ascii").lower()
    except (UnicodeError, ValueError):
        raise WebhookError("invalid_url") from None
    if not host or any(char in host for char in " /\\@?#"):
        raise WebhookError("invalid_url")
    path = parts.path or "/"
    if not path.startswith("/"):
        raise WebhookError("invalid_url")
    target = path + ("?" + parts.query if parts.query else "")
    host_header = f"[{host}]" if ":" in host else host
    return url, host, target, host_header, port


def _check_allow_send(allow_send: Callable[[], bool] | None) -> None:
    if allow_send is not None and not allow_send():
        raise WebhookPausedError()


class WebhookClient:
    """Validated, pinned HTTPS POST client with dependency seams for tests."""

    def __init__(
        self,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        resolver: Callable[..., Iterable[Any]] | None = None,
        ssl_context: Any | None = None,
        connect: Callable[..., socket.socket] | None = None,
    ):
        self.timeout = timeout
        self.resolver = resolver or socket.getaddrinfo
        self.ssl_context = ssl_context if ssl_context is not None else ssl.create_default_context()
        self.connect = connect or socket.create_connection

    def resolve_public(self, host: str) -> tuple[str, ...]:
        try:
            infos = list(self.resolver(host, 443, type=socket.SOCK_STREAM))
        except OSError:
            raise WebhookError("dns_failed", retryable=True) from None
        if not infos:
            raise WebhookError("dns_failed", retryable=True)
        addresses: list[str] = []
        for info in infos:
            try:
                sockaddr = info[4]
                if len(sockaddr) >= 4 and sockaddr[3] != 0:
                    raise WebhookError("non_public_address")
                ip_text = sockaddr[0]
            except WebhookError:
                raise
            except (IndexError, TypeError):
                raise WebhookError("non_public_address") from None
            address = _check_public(ip_text)
            if address not in addresses:
                addresses.append(address)
        if not addresses:
            raise WebhookError("dns_failed", retryable=True)
        return tuple(addresses)

    def validate_url(self, url: Any) -> CallbackTarget:
        raw, host, target, host_header, port = parse_callback_url(url)
        addresses = self.resolve_public(host)
        return CallbackTarget(raw, host, port, target, host_header, addresses)

    def post_headers(
        self,
        url: str,
        headers: dict[str, str],
        body: bytes,
        *,
        timeout: float | None = None,
        allow_send: Callable[[], bool] | None = None,
    ) -> WebhookResponse:
        target = self.validate_url(url)
        _check_allow_send(allow_send)
        limit = self.timeout if timeout is None else timeout
        request = self._build_request(target, headers, body)
        last_error: WebhookError | None = None
        for address in target.addresses:
            _check_allow_send(allow_send)
            raw_socket: socket.socket | None = None
            tls_socket: socket.socket | None = None
            sending = False
            try:
                raw_socket = self.connect((address, target.port), limit)
                raw_socket.settimeout(limit)
                tls_socket = self.ssl_context.wrap_socket(
                    raw_socket, server_hostname=target.host
                )
                raw_socket = None
                tls_socket.settimeout(limit)
                _check_allow_send(allow_send)
                sending = True
                tls_socket.sendall(request)
                response = http.client.HTTPResponse(tls_socket)
                try:
                    response.begin()
                    status = response.status
                    data = response.read(MAX_RESPONSE_BODY + 1)
                finally:
                    response.close()
                if len(data) > MAX_RESPONSE_BODY:
                    data = data[:MAX_RESPONSE_BODY]
                if 300 <= status < 400:
                    raise WebhookError("redirect_not_allowed")
                return WebhookResponse(status, data)
            except WebhookError:
                raise
            except ssl.SSLCertVerificationError:
                raise WebhookError("tls_verification_failed") from None
            except (socket.timeout, TimeoutError):
                last_error = WebhookError("timeout", retryable=True)
                if sending:
                    raise last_error from None
            except ssl.SSLError:
                last_error = WebhookError("connection_failed", retryable=True)
                if sending:
                    raise last_error from None
            except (OSError, http.client.HTTPException):
                last_error = WebhookError("connection_failed", retryable=True)
                if sending:
                    raise last_error from None
            finally:
                if tls_socket is not None:
                    try:
                        tls_socket.close()
                    except OSError:
                        pass
                if raw_socket is not None:
                    try:
                        raw_socket.close()
                    except OSError:
                        pass
        raise last_error or WebhookError("connection_failed", retryable=True)

    def post(
        self,
        url: str,
        event_id: str,
        timestamp: int,
        body: bytes,
        secret: str,
        subscription_id: str,
        *,
        old_secret: str | None = None,
        timeout: float | None = None,
        allow_send: Callable[[], bool] | None = None,
    ) -> WebhookResponse:
        headers = build_headers(
            event_id, timestamp, body, secret, subscription_id, old_secret=old_secret
        )
        return self.post_headers(
            url, headers, body, timeout=timeout, allow_send=allow_send
        )

    @staticmethod
    def _build_request(
        target: CallbackTarget, headers: dict[str, str], body: bytes
    ) -> bytes:
        lines = [
            f"POST {target.request_target} HTTP/1.1",
            f"Host: {target.host_header}",
        ]
        for name, value in headers.items():
            try:
                line = f"{name}: {value}"
                line.encode("ascii")
            except UnicodeError:
                raise WebhookError("invalid_header") from None
            if "\r" in line or "\n" in line:
                raise WebhookError("invalid_header")
            lines.append(line)
        lines.extend(
            [
                f"Content-Length: {len(body)}",
                "Connection: close",
                "User-Agent: orrery-mcp-events",
            ]
        )
        try:
            head = ("\r\n".join(lines) + "\r\n\r\n").encode("ascii")
        except UnicodeError:
            raise WebhookError("invalid_url") from None
        return head + body
