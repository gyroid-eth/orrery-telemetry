"""Authenticated HTTPS ingress and outbound TLS-pinned transport for Peer-Mail v1."""

from __future__ import annotations

import datetime
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
import secrets
import socket
import ssl
import threading
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import urlparse

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from .peer_mail_service import PeerMailService, PeerMailServiceError, WireHttpResponse
from .peer_mail_wire import (
    ERROR_INVALID_REQUEST,
    ERROR_NOT_AUTHORIZED,
    ERROR_UNAVAILABLE,
    HEADER_META,
    HEADER_SIGNATURE,
    PROTOCOL_VERSION,
    VALID_PATHS,
    canonical_json_bytes,
)

MAX_INGRESS_BODY_BYTES = 2 * 1024 * 1024  # 2 MiB


# ---------------------------------------------------------------------------
# Explicit IP & TLS Certificate / Fingerprint Helpers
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
    days: int = 30,
    common_name: str | None = None,
) -> dict[str, Any]:
    """Generate a self-signed ECDSA P-256 certificate pinned to an explicit IP SAN with 0o600 private key."""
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
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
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


# ---------------------------------------------------------------------------
# Dedicated HTTPS Ingress Server (In-Process PeerMailService)
# ---------------------------------------------------------------------------


class _PeerHttpsThreadingServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    block_on_close = False
    request_queue_size = 64

    def handle_error(self, request: Any, client_address: Any) -> None:
        return


class PeerMailHttpsServer:
    """Dedicated TLS 1.2+ HTTPS ingress bound to an explicit non-wildcard IP calling PeerMailService directly."""

    def __init__(
        self,
        *,
        bind_ip: str,
        port: int,
        cert_path: str | Path,
        key_path: str | Path,
        service: PeerMailService,
        remote_principal: str | None = None,
        principal_by_client_ip: Mapping[str, str] | None = None,
        remote_principal_resolver: Callable[[str], str | None] | None = None,
        max_body_bytes: int = MAX_INGRESS_BODY_BYTES,
        handshake_timeout: float = 5.0,
        request_timeout: float = 10.0,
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
        self._service = service
        self._remote_principal = remote_principal
        self._principal_by_client_ip = (
            {str(ipaddress.ip_address(k.strip("[]"))): str(v) for k, v in principal_by_client_ip.items()}
            if principal_by_client_ip is not None
            else None
        )
        self._remote_principal_resolver = remote_principal_resolver
        self.max_body_bytes = int(max_body_bytes)
        self.handshake_timeout = max(0.1, float(handshake_timeout))
        self.request_timeout = max(0.1, float(request_timeout))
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

    def _resolve_principal(self, client_ip: str) -> str | None:
        if self._remote_principal_resolver is not None:
            return self._remote_principal_resolver(client_ip)
        if self._principal_by_client_ip is not None:
            try:
                norm_ip = str(ipaddress.ip_address(client_ip.strip("[]")))
            except ValueError:
                return None
            return self._principal_by_client_ip.get(norm_ip)
        return self._remote_principal

    def start(self) -> None:
        if self._httpd is not None:
            return
        owner = self

        class _IngressHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send_raw(self, status: int, body_bytes: bytes, extra_headers: Mapping[str, str] | None = None) -> None:
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body_bytes)))
                self.send_header("Connection", "close")
                if extra_headers:
                    for hk, hv in extra_headers.items():
                        self.send_header(hk, hv)
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body_bytes)

            def _reject(self, status: int, code: str) -> None:
                payload = canonical_json_bytes({"v": PROTOCOL_VERSION, "code": code})
                self._send_raw(status, payload)

            def _handle_non_post(self) -> None:
                if self.path not in VALID_PATHS:
                    self._reject(404, ERROR_INVALID_REQUEST)
                    return
                self._reject(405, ERROR_INVALID_REQUEST)

            do_GET = _handle_non_post
            do_PUT = _handle_non_post
            do_DELETE = _handle_non_post
            do_PATCH = _handle_non_post
            do_HEAD = _handle_non_post
            do_OPTIONS = _handle_non_post

            def do_POST(self) -> None:
                if self.path not in VALID_PATHS:
                    self._reject(404, ERROR_INVALID_REQUEST)
                    return

                content_length_raw = self.headers.get("Content-Length")
                if content_length_raw is None:
                    self._reject(400, ERROR_INVALID_REQUEST)
                    return
                try:
                    content_length = int(content_length_raw)
                except ValueError:
                    self._reject(400, ERROR_INVALID_REQUEST)
                    return
                if content_length < 0:
                    self._reject(400, ERROR_INVALID_REQUEST)
                    return
                if content_length > owner.max_body_bytes:
                    self._reject(413, ERROR_INVALID_REQUEST)
                    return

                body_bytes = self.rfile.read(content_length) if content_length > 0 else b""
                if len(body_bytes) != content_length:
                    self._reject(400, ERROR_INVALID_REQUEST)
                    return

                meta_vals = self.headers.get_all(HEADER_META) or []
                sig_vals = self.headers.get_all(HEADER_SIGNATURE) or []
                if len(meta_vals) != 1 or len(sig_vals) != 1:
                    self._reject(403, ERROR_NOT_AUTHORIZED)
                    return

                client_ip = str(self.client_address[0])
                principal = owner._resolve_principal(client_ip)
                if not principal:
                    self._reject(403, ERROR_NOT_AUTHORIZED)
                    return

                fwd_headers = {
                    HEADER_META: meta_vals[0],
                    HEADER_SIGNATURE: sig_vals[0],
                }
                try:
                    resp = owner._service.handle_wire_request(
                        method="POST",
                        path=self.path,
                        headers=fwd_headers,
                        body_bytes=body_bytes,
                        remote_principal=principal,
                    )
                except Exception:
                    self._reject(503, ERROR_UNAVAILABLE)
                    return

                out_headers: dict[str, str] = {}
                for hk in (HEADER_META, HEADER_SIGNATURE):
                    if hk in resp.headers:
                        out_headers[hk] = resp.headers[hk]
                self._send_raw(resp.status, resp.body_bytes, out_headers)

        ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ssl_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ssl_ctx.load_cert_chain(certfile=str(self.cert_path), keyfile=str(self.key_path))

        def _process_request_thread(srv: _PeerHttpsThreadingServer, request: socket.socket, client_address: Any) -> None:
            tls_sock: ssl.SSLSocket | None = None
            try:
                tls_sock = ssl_ctx.wrap_socket(
                    request,
                    server_side=True,
                    do_handshake_on_connect=False,
                )
                tls_sock.settimeout(owner.handshake_timeout)
                tls_sock.do_handshake()
                tls_sock.settimeout(owner.request_timeout)
                srv.finish_request(tls_sock, client_address)
            except Exception:
                srv.handle_error(tls_sock or request, client_address)
            finally:
                srv.shutdown_request(tls_sock or request)

        server_cls = type(
            "_BoundPeerHttpsServer",
            (_PeerHttpsThreadingServer,),
            {
                "address_family": socket.AF_INET6 if self._ip_obj.version == 6 else socket.AF_INET,
                "process_request_thread": _process_request_thread,
            },
        )
        httpd = server_cls((self.bind_ip, self.requested_port), _IngressHandler)

        self._httpd = httpd
        self._thread = threading.Thread(
            target=httpd.serve_forever,
            kwargs={"poll_interval": 0.1},
            name="peer-mail-https-ingress",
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
# Outbound Authenticated HTTPS Transport (TLS + SHA-256 Leaf Cert Pinning)
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PeerHttpsEndpoint:
    peer_id: str
    remote_instance_id: str
    base_url: str
    ca_cert_path: str
    expected_cert_sha256: str
    remote_principal: str


class HttpsPeerTransport:
    """Outbound PeerWireTransport using TLS 1.2+ CA verification + exact DER cert SHA-256 pinning."""

    def __init__(
        self,
        endpoints: Sequence[PeerHttpsEndpoint] = (),
        *,
        timeout: float = 15.0,
    ) -> None:
        self.timeout = float(timeout)
        self._endpoints: dict[tuple[str, str], PeerHttpsEndpoint] = {}
        self.history: list[dict[str, Any]] = []
        for ep in endpoints:
            self.register_endpoint(ep)

    def register_endpoint(self, endpoint: PeerHttpsEndpoint) -> None:
        parsed = urlparse(endpoint.base_url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.port is None:
            raise ValueError(f"endpoint base_url must be https://<ip>:<port>, got {endpoint.base_url!r}")
        if parsed.query or parsed.fragment or (parsed.path not in {"", "/"}):
            raise ValueError(f"endpoint base_url must not contain path/query/fragment: {endpoint.base_url!r}")
        validate_explicit_bind_ip(parsed.hostname)
        fp = endpoint.expected_cert_sha256.strip().lower()
        if len(fp) != 64 or any(c not in "0123456789abcdef" for c in fp):
            raise ValueError("expected_cert_sha256 must be a 64-char lowercase hex SHA-256 digest")
        if not Path(endpoint.ca_cert_path).is_file():
            raise FileNotFoundError(f"ca_cert_path does not exist: {endpoint.ca_cert_path}")
        clean = PeerHttpsEndpoint(
            peer_id=endpoint.peer_id,
            remote_instance_id=endpoint.remote_instance_id,
            base_url=endpoint.base_url.rstrip("/"),
            ca_cert_path=str(Path(endpoint.ca_cert_path)),
            expected_cert_sha256=fp,
            remote_principal=endpoint.remote_principal,
        )
        self._endpoints[(clean.peer_id, clean.remote_instance_id)] = clean

    def can_deliver(self, *, peer_id: str, remote_instance_id: str) -> bool:
        return (peer_id, remote_instance_id) in self._endpoints

    def post(
        self,
        *,
        peer_id: str,
        remote_instance_id: str,
        path: str,
        headers: Mapping[str, str],
        body_bytes: bytes,
    ) -> WireHttpResponse:
        endpoint = self._endpoints.get((peer_id, remote_instance_id))
        if endpoint is None:
            raise PeerMailServiceError(
                ERROR_UNAVAILABLE,
                f"no HTTPS peer endpoint configured for ({peer_id!r}, {remote_instance_id!r})",
                status=503,
            )
        parsed = urlparse(endpoint.base_url)
        assert parsed.hostname is not None and parsed.port is not None

        ssl_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ssl_ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ssl_ctx.check_hostname = True
        ssl_ctx.verify_mode = ssl.CERT_REQUIRED
        ssl_ctx.load_verify_locations(cafile=endpoint.ca_cert_path)

        conn = http.client.HTTPSConnection(
            host=parsed.hostname,
            port=parsed.port,
            timeout=self.timeout,
            context=ssl_ctx,
        )
        try:
            conn.connect()
            sock = conn.sock
            if sock is None:
                raise PeerMailServiceError(ERROR_NOT_AUTHORIZED, "TLS socket missing after connect", status=403)
            peer_der = sock.getpeercert(binary_form=True)
            if not peer_der:
                raise PeerMailServiceError(ERROR_NOT_AUTHORIZED, "remote peer did not present a TLS certificate", status=403)
            actual_fp = hashlib.sha256(peer_der).hexdigest()
            if not hmac.compare_digest(actual_fp, endpoint.expected_cert_sha256):
                raise PeerMailServiceError(
                    ERROR_NOT_AUTHORIZED,
                    "remote TLS certificate SHA-256 fingerprint does not match pinned peer certificate",
                    status=403,
                )

            req_headers = dict(headers)
            req_headers["Content-Type"] = "application/json"
            req_headers["Content-Length"] = str(len(body_bytes))
            req_headers["Connection"] = "close"

            conn.request("POST", path, body=bytes(body_bytes), headers=req_headers)
            resp = conn.getresponse()
            resp_status = int(resp.status)
            resp_body_bytes = resp.read()
            resp_headers: dict[str, str] = {}
            for hk in (HEADER_META, HEADER_SIGNATURE):
                val = resp.getheader(hk)
                if val is not None:
                    resp_headers[hk] = val
        except PeerMailServiceError:
            raise
        except ssl.SSLError as exc:
            raise PeerMailServiceError(ERROR_NOT_AUTHORIZED, f"TLS verification failed: {exc}", status=403) from exc
        except (OSError, http.client.HTTPException) as exc:
            raise PeerMailServiceError(ERROR_UNAVAILABLE, f"HTTPS transport error: {exc}", status=503) from exc
        finally:
            conn.close()

        try:
            body_obj = json.loads(resp_body_bytes.decode("utf-8")) if resp_body_bytes else {}
            if not isinstance(body_obj, dict):
                body_obj = {}
        except Exception:
            body_obj = {}

        self.history.append(
            {
                "peer_id": peer_id,
                "remote_instance_id": remote_instance_id,
                "path": path,
                "status": resp_status,
            }
        )
        return WireHttpResponse(
            status=resp_status,
            headers=resp_headers,
            body_bytes=resp_body_bytes,
            body=body_obj,
            authenticated_principal=endpoint.remote_principal,
            signed=(HEADER_META in resp_headers and HEADER_SIGNATURE in resp_headers),
        )
