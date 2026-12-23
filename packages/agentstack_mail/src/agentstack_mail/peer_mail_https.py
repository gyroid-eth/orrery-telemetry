"""Mutual-TLS (mTLS) HTTPS transport and ECDSA P-256 cert helpers for Peer Mail."""

from __future__ import annotations

import datetime
import hashlib
import hmac
import http.client
import io
import ipaddress
import json
import os
import secrets
import socket
import ssl
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

DELIVER_PATH = "/v1/deliver"
AGENTS_PATH = "/v1/agents"
MAX_DELIVER_BODY_BYTES = 256 * 1024  # 256 KiB
# The Codex proxy waits 10 seconds for the whole Mail HTTP request.
PEER_DELIVERY_BUDGET_SECONDS = 5.0
PEER_DELIVERY_UNCONFIRMED = "PEER_DELIVERY_UNCONFIRMED"
PEER_DELIVERY_NOT_SENT = "PEER_DELIVERY_NOT_SENT"
_DELIVERY_CONNECT_TIMEOUT_SECONDS = 1.5
# Connections that have not yet shown a pinned certificate. A handshake takes
# milliseconds, so pinned peers do not fill this; anyone else is refused at once.
MAX_PENDING_HANDSHAKES = 32


class PeerMailDeliveryError(RuntimeError):
    """Structured error raised when outbound Peer Mail delivery fails."""

    def __init__(self, code: str, message: str, *, status: int = 500) -> None:
        super().__init__(message)
        self.code = code
        self.status = int(status)

    @property
    def message_with_code(self) -> str:
        message = str(self)
        return message if message.startswith(f"{self.code}:") else f"{self.code}: {message}"

    @property
    def recoverable(self) -> bool:
        return self.code in {"PEER_UNREACHABLE", PEER_DELIVERY_NOT_SENT}

    @classmethod
    def not_sent(cls, peer_label: str) -> PeerMailDeliveryError:
        return cls(
            PEER_DELIVERY_NOT_SENT,
            f"Delivery to peer machine '{peer_label}' did not start before the deadline.",
            status=503,
        )

    @classmethod
    def unconfirmed(cls, peer_label: str) -> PeerMailDeliveryError:
        return cls(
            PEER_DELIVERY_UNCONFIRMED,
            f"Delivery to peer machine '{peer_label}' could not be confirmed. The message may already have arrived.",
            status=504,
        )

    @classmethod
    def unreachable(cls, peer_label: str, detail: str) -> PeerMailDeliveryError:
        return cls(
            "PEER_UNREACHABLE",
            f"PEER_UNREACHABLE: Could not reach peer machine '{peer_label}' ({detail}). "
            "The peer machine may be asleep or disconnected; retry sending later.",
            status=503,
        )


@dataclass(frozen=True, slots=True)
class PeerEndpoint:
    """Configured remote Peer Mail HTTPS endpoint pinned by leaf cert SHA-256."""

    label: str
    base_url: str
    ca_cert_path: str
    cert_sha256: str


# ---------------------------------------------------------------------------
# Explicit IP & mTLS Certificate / Fingerprint Helpers
# ---------------------------------------------------------------------------


def validate_explicit_bind_ip(bind_ip: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    """Validate that bind_ip is an explicit non-wildcard IPv4/IPv6 address (forbids 0.0.0.0, ::, empty)."""
    if not isinstance(bind_ip, str) or not bind_ip.strip():
        raise ValueError("bind_ip must be a non-empty explicit IP address")
    cleaned = bind_ip.strip().strip("[]")
    try:
        ip_obj = ipaddress.ip_address(cleaned)
    except ValueError as exc:
        raise ValueError(f"bind_ip must be a literal IPv4 or IPv6 address, got {bind_ip!r}") from exc
    if ip_obj.is_unspecified:
        raise ValueError(f"wildcard bind address {bind_ip!r} is forbidden for peer-mail HTTPS ingress")
    return ip_obj


def cert_sha256_fingerprint(cert_pem_or_der: bytes | str | Path) -> str:
    """Return the lowercase hex SHA-256 fingerprint of an X.509 certificate's DER encoding."""
    if isinstance(cert_pem_or_der, Path):
        raw = cert_pem_or_der.read_bytes()
    elif isinstance(cert_pem_or_der, str):
        stripped = cert_pem_or_der.strip()
        if stripped.startswith("-----BEGIN "):
            raw = stripped.encode("ascii")
        else:
            raw = Path(stripped).read_bytes()
    elif isinstance(cert_pem_or_der, (bytes, bytearray)):
        raw = bytes(cert_pem_or_der)
    else:
        raise TypeError("cert_pem_or_der must be bytes, PEM string, or Path")

    if b"-----BEGIN CERTIFICATE-----" in raw:
        cert = x509.load_pem_x509_certificate(raw)
    else:
        cert = x509.load_der_x509_certificate(raw)
    der = cert.public_bytes(serialization.Encoding.DER)
    return hashlib.sha256(der).hexdigest()


def generate_self_signed_ip_cert(
    cert_path: str | Path,
    key_path: str | Path,
    *,
    bind_ip: str,
    days: int = 90,
    common_name: str | None = None,
) -> dict[str, Any]:
    """Generate a self-signed ECDSA P-256 mTLS certificate (serverAuth + clientAuth) with 0o600 key."""
    ip_obj = validate_explicit_bind_ip(bind_ip)
    if type(days) is not int or days < 1 or days > 3650:
        raise ValueError("days must be an integer between 1 and 3650")

    cert_file = Path(cert_path)
    key_file = Path(key_path)
    cert_file.parent.mkdir(parents=True, exist_ok=True)
    key_file.parent.mkdir(parents=True, exist_ok=True)

    private_key = ec.generate_private_key(ec.SECP256R1())
    cn = (common_name or f"peer-mail-{ip_obj}").strip()
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])
    now_utc = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now_utc - datetime.timedelta(minutes=5))
        .not_valid_after(now_utc + datetime.timedelta(days=days))
        .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ip_obj)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH, ExtendedKeyUsageOID.CLIENT_AUTH]),
            critical=False,
        )
        .sign(private_key=private_key, algorithm=hashes.SHA256())
    )

    key_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    cert_pem = cert.public_bytes(serialization.Encoding.PEM)

    key_tmp = key_file.parent / f".{key_file.name}.{secrets.token_hex(4)}.tmp"
    fd = os.open(str(key_tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, key_pem)
    finally:
        os.close(fd)
    os.chmod(key_tmp, 0o600)
    os.replace(key_tmp, key_file)
    os.chmod(key_file, 0o600)

    cert_tmp = cert_file.parent / f".{cert_file.name}.{secrets.token_hex(4)}.tmp"
    cert_tmp.write_bytes(cert_pem)
    os.chmod(cert_tmp, 0o644)
    os.replace(cert_tmp, cert_file)

    fp = cert_sha256_fingerprint(cert_pem)
    return {
        "cert_path": str(cert_file),
        "key_path": str(key_file),
        "bind_ip": str(ip_obj),
        "cert_sha256": fp,
        "days": days,
    }


def _normalize_peers(peers: Mapping[str, PeerEndpoint] | Sequence[PeerEndpoint]) -> list[PeerEndpoint]:
    items = list(peers.values()) if isinstance(peers, Mapping) else list(peers)
    normalized: list[PeerEndpoint] = []
    seen_labels: set[str] = set()
    for ep in items:
        parsed = urlparse(ep.base_url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.port is None:
            raise ValueError(f"peer base_url must be https://<ip>:<port>, got {ep.base_url!r}")
        if parsed.query or parsed.fragment or (parsed.path not in {"", "/"}):
            raise ValueError(f"peer base_url must not contain path/query/fragment: {ep.base_url!r}")
        validate_explicit_bind_ip(parsed.hostname)
        fp = ep.cert_sha256.strip().lower()
        if len(fp) != 64 or any(c not in "0123456789abcdef" for c in fp):
            raise ValueError(f"peer {ep.label!r} cert_sha256 must be a 64-char hex SHA-256 digest")
        ca_path = Path(ep.ca_cert_path)
        if not ca_path.is_file():
            raise FileNotFoundError(f"peer {ep.label!r} ca_cert_path does not exist: {ca_path}")
        label_key = ep.label.lower()
        if label_key in seen_labels:
            raise ValueError(f"duplicate peer label: {ep.label!r}")
        seen_labels.add(label_key)
        normalized.append(
            PeerEndpoint(
                label=ep.label,
                base_url=ep.base_url.rstrip("/"),
                ca_cert_path=str(ca_path),
                cert_sha256=fp,
            )
        )
    return normalized


# ---------------------------------------------------------------------------
# Dedicated mTLS HTTPS Ingress Server (POST /v1/deliver, optional GET /v1/agents)
# ---------------------------------------------------------------------------


class _PeerHttpsThreadingServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    block_on_close = False
    request_queue_size = 64
    max_pending_handshakes = MAX_PENDING_HANDSHAKES

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.handshake_slots = threading.BoundedSemaphore(self.max_pending_handshakes)
        super().__init__(*args, **kwargs)

    def process_request(self, request: Any, client_address: Any) -> None:
        # Each connection takes a slot before it gets a thread and keeps it
        # until its certificate matches a pin, so unauthenticated clients
        # cannot pile up threads. A full set closes the newcomer without waiting.
        if not self.handshake_slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.handshake_slots.release()
            raise

    def handle_error(self, request: Any, client_address: Any) -> None:
        return


def _serve_peer_connection(
    srv: _PeerHttpsThreadingServer,
    request: socket.socket,
    client_address: Any,
    ssl_ctx: ssl.SSLContext,
    owner: "PeerMailHttpsServer",
) -> None:
    """Complete the TLS handshake, free the pending slot once the peer is pinned, then serve."""
    tls_sock: ssl.SSLSocket | None = None
    pending = True
    try:
        tls_sock = ssl_ctx.wrap_socket(request, server_side=True, do_handshake_on_connect=False)
        tls_sock.settimeout(owner.handshake_timeout)
        tls_sock.do_handshake()
        if owner._identify_peer_label(tls_sock) is not None:
            srv.handshake_slots.release()
            pending = False
        tls_sock.settimeout(owner.request_timeout)
        srv.finish_request(tls_sock, client_address)
    except Exception:
        srv.handle_error(tls_sock or request, client_address)
    finally:
        try:
            srv.shutdown_request(tls_sock or request)
        finally:
            if pending:
                srv.handshake_slots.release()


class PeerMailHttpsServer:
    """mTLS HTTPS server bound to an explicit non-wildcard IP serving /v1/deliver and optional /v1/agents."""

    def __init__(
        self,
        *,
        bind_ip: str,
        port: int,
        cert_path: str | Path,
        key_path: str | Path,
        peers: Mapping[str, PeerEndpoint] | Sequence[PeerEndpoint],
        on_deliver: Callable[[str, dict[str, Any]], tuple[int, dict[str, Any]]],
        on_agents: Callable[[str], tuple[int, dict[str, Any]]] | None = None,
        max_body_bytes: int = MAX_DELIVER_BODY_BYTES,
        handshake_timeout: float = 5.0,
        request_timeout: float = 10.0,
        max_pending_handshakes: int = MAX_PENDING_HANDSHAKES,
    ) -> None:
        self._ip_obj = validate_explicit_bind_ip(bind_ip)
        if type(port) is not int or not 0 <= port <= 65535:
            raise ValueError(f"invalid HTTPS port: {port!r}")
        self.bind_ip = str(self._ip_obj)
        self.requested_port = port
        self.cert_path = Path(cert_path)
        self.key_path = Path(key_path)
        if not self.cert_path.is_file() or not self.key_path.is_file():
            raise FileNotFoundError("HTTPS cert_path and key_path must exist")
        self.cert_sha256 = cert_sha256_fingerprint(self.cert_path)
        self._peers = _normalize_peers(peers)
        self._peer_pins: list[tuple[str, str]] = []
        seen_fps: set[str] = set()
        for ep in self._peers:
            if ep.cert_sha256 in seen_fps:
                raise ValueError(f"duplicate peer cert_sha256 across peers: {ep.cert_sha256}")
            seen_fps.add(ep.cert_sha256)
            self._peer_pins.append((ep.cert_sha256, ep.label))
        self._on_deliver = on_deliver
        self._on_agents = on_agents
        self.max_body_bytes = int(max_body_bytes)
        self.handshake_timeout = max(0.1, float(handshake_timeout))
        self.request_timeout = max(0.1, float(request_timeout))
        self.max_pending_handshakes = max(1, int(max_pending_handshakes))
        self._httpd: _PeerHttpsThreadingServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def bound_port(self) -> int:
        if self._httpd is None:
            return self.requested_port
        return int(self._httpd.server_address[1])

    @property
    def base_url(self) -> str:
        host = f"[{self.bind_ip}]" if self._ip_obj.version == 6 else self.bind_ip
        return f"https://{host}:{self.bound_port}"

    def _identify_peer_label(self, conn: Any) -> str | None:
        getpeercert = getattr(conn, "getpeercert", None)
        if getpeercert is None:
            return None
        peer_der = getpeercert(binary_form=True)
        if not peer_der:
            return None
        actual_fp = hashlib.sha256(peer_der).hexdigest()
        matched: str | None = None
        for expected_fp, label in self._peer_pins:
            if hmac.compare_digest(actual_fp, expected_fp):
                matched = label
        return matched

    def start(self) -> None:
        if self._httpd is not None:
            return
        owner = self

        class _DeliverHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send_json(self, status: int, body: Mapping[str, Any]) -> None:
                raw = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Connection", "close")
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(raw)

            def _is_known_path(self) -> bool:
                if self.path == DELIVER_PATH:
                    return True
                return owner._on_agents is not None and self.path == AGENTS_PATH

            def _handle_non_post(self) -> None:
                if not self._is_known_path():
                    self._send_json(404, {"error": "NOT_FOUND", "message": "Not found."})
                    return
                self._send_json(405, {"error": "METHOD_NOT_ALLOWED", "message": "Method not allowed."})

            def do_GET(self) -> None:
                if self.path == AGENTS_PATH and owner._on_agents is not None:
                    peer_label = owner._identify_peer_label(self.connection)
                    if peer_label is None:
                        self._send_json(
                            403,
                            {"error": "NOT_AUTHORIZED", "message": "Client certificate is not authorized."},
                        )
                        return
                    try:
                        status, resp_body = owner._on_agents(peer_label)
                    except Exception:
                        self._send_json(500, {"error": "INTERNAL_ERROR", "message": "Internal roster error."})
                        return
                    self._send_json(int(status), resp_body)
                    return
                self._handle_non_post()

            do_PUT = _handle_non_post
            do_DELETE = _handle_non_post
            do_PATCH = _handle_non_post
            do_HEAD = _handle_non_post
            do_OPTIONS = _handle_non_post

            def do_POST(self) -> None:
                if self.path != DELIVER_PATH:
                    if owner._on_agents is not None and self.path == AGENTS_PATH:
                        self._send_json(405, {"error": "METHOD_NOT_ALLOWED", "message": "Method not allowed."})
                        return
                    self._send_json(404, {"error": "NOT_FOUND", "message": "Not found."})
                    return

                peer_label = owner._identify_peer_label(self.connection)
                if peer_label is None:
                    self._send_json(403, {"error": "NOT_AUTHORIZED", "message": "Client certificate is not authorized."})
                    return

                content_length_raw = self.headers.get("Content-Length")
                if content_length_raw is None:
                    self._send_json(400, {"error": "INVALID_ARGUMENT", "message": "Content-Length header is required."})
                    return
                try:
                    content_length = int(content_length_raw)
                except ValueError:
                    self._send_json(400, {"error": "INVALID_ARGUMENT", "message": "Invalid Content-Length header."})
                    return
                if content_length < 0:
                    self._send_json(400, {"error": "INVALID_ARGUMENT", "message": "Negative Content-Length."})
                    return
                if content_length > owner.max_body_bytes:
                    self._send_json(
                        413,
                        {"error": "PAYLOAD_TOO_LARGE", "message": f"Payload exceeds {owner.max_body_bytes} bytes."},
                    )
                    return

                body_bytes = self.rfile.read(content_length) if content_length > 0 else b""
                if len(body_bytes) != content_length:
                    self._send_json(400, {"error": "INVALID_ARGUMENT", "message": "Truncated request body."})
                    return

                try:
                    payload = json.loads(body_bytes.decode("utf-8"))
                except Exception:
                    self._send_json(400, {"error": "INVALID_ARGUMENT", "message": "Request body must be valid UTF-8 JSON."})
                    return
                if not isinstance(payload, dict):
                    self._send_json(400, {"error": "INVALID_ARGUMENT", "message": "Request body must be a JSON object."})
                    return

                try:
                    status, resp_body = owner._on_deliver(peer_label, payload)
                except Exception:
                    self._send_json(500, {"error": "INTERNAL_ERROR", "message": "Internal delivery error."})
                    return
                self._send_json(int(status), resp_body)

        ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ssl_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ssl_ctx.verify_mode = ssl.CERT_REQUIRED
        ssl_ctx.load_cert_chain(certfile=str(self.cert_path), keyfile=str(self.key_path))
        for ep in self._peers:
            ssl_ctx.load_verify_locations(cafile=ep.ca_cert_path)

        def _process_request_thread(srv: _PeerHttpsThreadingServer, request: socket.socket, client_address: Any) -> None:
            _serve_peer_connection(srv, request, client_address, ssl_ctx, owner)

        server_cls = type(
            "_BoundPeerHttpsServer",
            (_PeerHttpsThreadingServer,),
            {
                "address_family": socket.AF_INET6 if self._ip_obj.version == 6 else socket.AF_INET,
                "process_request_thread": _process_request_thread,
                "max_pending_handshakes": self.max_pending_handshakes,
            },
        )
        httpd = server_cls((self.bind_ip, self.requested_port), _DeliverHandler)
        self._httpd = httpd
        self._thread = threading.Thread(
            target=httpd.serve_forever,
            kwargs={"poll_interval": 0.1},
            name="peer-mail-https",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        httpd = self._httpd
        thread = self._thread
        self._httpd = None
        self._thread = None
        if httpd is not None:
            httpd.shutdown()
            httpd.server_close()
        if thread is not None:
            thread.join(timeout=5.0)

    def __enter__(self) -> "PeerMailHttpsServer":
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()


# ---------------------------------------------------------------------------
# Outbound mTLS HTTPS Client (Client Cert + Pinned Server Cert SHA-256)
# ---------------------------------------------------------------------------


class _DeadlineReader(io.RawIOBase):
    """Bound the entire wire response, including headers and chunk framing."""
    def __init__(self, sock, deadline):
        self.sock = sock
        self.deadline = deadline
        self.remaining = 8192

    def makefile(self, mode):
        return io.BufferedReader(self)

    def readable(self):
        return True

    def readinto(self, buffer):
        left = self.deadline - time.monotonic()
        if left <= 0 or not self.remaining:
            raise TimeoutError("sticker response budget exhausted")
        self.sock.settimeout(left)
        count = self.sock.recv_into(buffer, min(len(buffer), self.remaining))
        self.remaining -= count
        return count


def _read_pending_tls_alert(sock: Any, timeout: float) -> ssl.SSLError | None:
    if sock is None or timeout <= 0:
        return None
    try:
        sock.settimeout(timeout)
        sock.recv(1)
    except ssl.SSLEOFError:
        return None
    except ssl.SSLError as exc:
        if "_ALERT_" in (exc.reason or ""):
            return exc
        return None
    except OSError:
        return None
    return None


def sticker_response(sock, deadline):
    # These requests always use Connection: close and never reuse the socket.
    with http.client.HTTPResponse(_DeadlineReader(sock, deadline)) as response:
        response.begin()
        if response.length is not None and response.length > 4096:
            raise OSError("oversized sticker response")
        raw = response.read(4097)
        if len(raw) > 4096 or response.length or time.monotonic() >= deadline:
            raise OSError("incomplete or oversized sticker response")
        return response.status, raw


class PeerMailHttpsClient:
    """Outbound mTLS client posting JSON to {base_url}/v1/deliver with 1-shot retry."""

    def __init__(
        self,
        *,
        cert_path: str | Path,
        key_path: str | Path,
        peers: Mapping[str, PeerEndpoint] | Sequence[PeerEndpoint],
        timeout: float = 10.0,
        retry_delay: float = 1.0,
    ) -> None:
        self.cert_path = Path(cert_path)
        self.key_path = Path(key_path)
        if not self.cert_path.is_file() or not self.key_path.is_file():
            raise FileNotFoundError("client cert_path and key_path must exist")
        self.timeout = max(0.1, float(timeout))
        self.retry_delay = max(0.0, float(retry_delay))
        self._peers: dict[str, PeerEndpoint] = {ep.label.lower(): ep for ep in _normalize_peers(peers)}

    def _request_once(
        self,
        endpoint: PeerEndpoint,
        method: str,
        path: str,
        *,
        body_bytes: bytes | None = None,
        timeout: float | None = None,
        deadline: float | None = None,
        on_post: Callable[[], None] | None = None,
        bounded_sticker: bool = False,
    ) -> tuple[int, dict[str, Any]]:
        parsed = urlparse(endpoint.base_url)
        assert parsed.hostname is not None and parsed.port is not None

        ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ssl_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ssl_ctx.check_hostname = True
        ssl_ctx.verify_mode = ssl.CERT_REQUIRED
        ssl_ctx.load_verify_locations(cafile=endpoint.ca_cert_path)
        ssl_ctx.load_cert_chain(certfile=str(self.cert_path), keyfile=str(self.key_path))

        req_timeout = self.timeout if timeout is None else max(0.1, float(timeout))

        def time_left(limit: float) -> float:
            return limit if deadline is None else min(limit, deadline - time.monotonic())

        connect_limit = req_timeout if body_bytes is None else min(req_timeout, _DELIVERY_CONNECT_TIMEOUT_SECONDS)
        connect_timeout = time_left(connect_limit)
        if connect_timeout <= 0:
            raise PeerMailDeliveryError.not_sent(endpoint.label)
        conn = http.client.HTTPSConnection(
            host=parsed.hostname,
            port=parsed.port,
            timeout=connect_timeout,
            context=ssl_ctx,
        )
        try:
            conn.connect()
            sock = conn.sock
            if sock is None:
                raise PeerMailDeliveryError("NOT_AUTHORIZED", "TLS socket missing after connect.", status=403)
            peer_der = sock.getpeercert(binary_form=True)
            if not peer_der:
                raise PeerMailDeliveryError("NOT_AUTHORIZED", "Remote peer did not present a TLS certificate.", status=403)
            actual_fp = hashlib.sha256(peer_der).hexdigest()
            if not hmac.compare_digest(actual_fp, endpoint.cert_sha256):
                raise PeerMailDeliveryError(
                    "NOT_AUTHORIZED",
                    "Remote TLS certificate SHA-256 fingerprint does not match pinned peer certificate.",
                    status=403,
                )

            send_timeout = time_left(req_timeout)
            if send_timeout <= 0:
                raise PeerMailDeliveryError.not_sent(endpoint.label)
            sock.settimeout(send_timeout)
            try:
                if body_bytes is not None:
                    headers = {
                        "Content-Type": "application/json",
                        "Content-Length": str(len(body_bytes)),
                        "Connection": "close",
                    }
                    if on_post is not None:
                        on_post()
                    conn.request(method, path, body=body_bytes, headers=headers)
                    response_timeout = time_left(req_timeout)
                    if response_timeout <= 0:
                        raise PeerMailDeliveryError.unconfirmed(endpoint.label)
                    sock.settimeout(response_timeout)
                else:
                    try:
                        conn.request(method, path, headers={"Accept": "application/json", "Connection": "close"})
                    except BrokenPipeError:
                        # TLS 1.3 can deliver a rejected-client-cert alert just before closing;
                        # read the pending alert instead of misreporting it as a broken pipe.
                        alert = _read_pending_tls_alert(conn.sock, time_left(min(0.5, req_timeout)))
                        if alert is not None:
                            raise alert from None
                        raise
                if bounded_sticker and deadline is not None:
                    status, raw = sticker_response(sock, deadline)
                else:
                    resp = conn.getresponse()
                    status = int(resp.status)
                    raw = resp.read()
            except (OSError, http.client.HTTPException) as exc:
                if body_bytes is None:
                    raise
                # TLS 1.3 can report a rejected client certificate on the first read.
                if isinstance(exc, ssl.SSLError) and (
                    "_ALERT_CERTIFICATE_" in (exc.reason or "")
                    or (exc.reason or "").endswith(("_ALERT_BAD_CERTIFICATE", "_ALERT_UNKNOWN_CA"))
                ):
                    raise
                raise PeerMailDeliveryError.unconfirmed(endpoint.label) from exc
        finally:
            conn.close()

        try:
            parsed_body = json.loads(raw.decode("utf-8")) if raw else {}
            if not isinstance(parsed_body, dict):
                parsed_body = {}
        except Exception:
            parsed_body = {}
        return status, parsed_body

    def get_agents(self, peer_label: str, *, timeout: float | None = None) -> dict[str, Any]:
        endpoint = self._peers.get(peer_label.lower())
        if endpoint is None:
            raise PeerMailDeliveryError(
                "PEER_NOT_CONFIGURED",
                f"PEER_NOT_CONFIGURED: Unknown peer label {peer_label!r}.",
                status=400,
            )
        try:
            status, resp_body = self._request_once(endpoint, "GET", AGENTS_PATH, timeout=timeout)
            if status == 200:
                return resp_body
            code = str(resp_body.get("error") or f"HTTP_{status}")
            message = str(resp_body.get("message") or f"Peer '{endpoint.label}' returned HTTP {status}.")
            raise PeerMailDeliveryError(code, message, status=status)
        except PeerMailDeliveryError:
            raise
        except ssl.SSLError as exc:
            raise PeerMailDeliveryError(
                "NOT_AUTHORIZED",
                f"NOT_AUTHORIZED: TLS authentication failed for peer '{endpoint.label}': {exc}",
                status=403,
            ) from exc
        except (TimeoutError, OSError, http.client.HTTPException) as exc:
            raise PeerMailDeliveryError(
                "PEER_UNREACHABLE",
                f"PEER_UNREACHABLE: Could not reach peer machine '{endpoint.label}' ({exc}).",
                status=503,
            ) from exc

    def deliver(
        self,
        peer_label: str,
        payload: Mapping[str, Any],
        *,
        deadline: float | None = None,
        on_post: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        endpoint = self._peers.get(peer_label.lower())
        if endpoint is None:
            raise PeerMailDeliveryError(
                "PEER_NOT_CONFIGURED",
                f"PEER_NOT_CONFIGURED: Unknown peer label {peer_label!r}.",
                status=400,
            )

        body_bytes = json.dumps(dict(payload), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        if deadline is None:
            deadline = time.monotonic() + PEER_DELIVERY_BUDGET_SECONDS
        last_exc: Exception | None = None
        for attempt in range(2):
            try:
                status, resp_body = self._request_once(
                    endpoint, "POST", DELIVER_PATH, body_bytes=body_bytes,
                    deadline=deadline, on_post=on_post,
                    **({"bounded_sticker": True} if payload.get("kind") == "sticker-sync-v1" else {}),
                )
                if 200 <= status < 300:
                    return resp_body
                if status >= 500:
                    raise PeerMailDeliveryError.unconfirmed(endpoint.label)
                code = str(resp_body.get("error") or f"HTTP_{status}")
                message = str(resp_body.get("message") or f"Peer '{endpoint.label}' returned HTTP {status}.")
                raise PeerMailDeliveryError(code, message, status=status)
            except PeerMailDeliveryError as exc:
                if exc.code == PEER_DELIVERY_NOT_SENT and last_exc is not None:
                    break
                raise
            except ssl.SSLError as exc:
                raise PeerMailDeliveryError(
                    "NOT_AUTHORIZED",
                    f"NOT_AUTHORIZED: TLS authentication failed for peer '{endpoint.label}': {exc}",
                    status=403,
                ) from exc
            except (TimeoutError, OSError, http.client.HTTPException) as exc:
                last_exc = exc
                if attempt == 0:
                    if self.retry_delay >= deadline - time.monotonic():
                        break
                    if self.retry_delay > 0:
                        time.sleep(self.retry_delay)
        detail = str(last_exc) if last_exc is not None else "connection failed"
        raise PeerMailDeliveryError.unreachable(endpoint.label, detail)
