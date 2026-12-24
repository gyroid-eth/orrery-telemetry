"""Connect two computers' Peer Mail with one-line codes.

``pair`` prepares this computer (certificate and ``peer-mail.json``) and
prints a connection code. ``join`` adds the other computer from its code,
restarts ORRERY Mail and checks that the other computer answers. ``status``
reports each connection. The code holds the label, address and public
certificate only; the private key never leaves this computer.
"""

from __future__ import annotations

import base64
import binascii
import datetime
import errno
import http.client
import ipaddress
import json
import os
import shutil
import socket
import ssl
import subprocess
import tempfile
import time
import unicodedata
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import serialization

from .peer_mail import (
    ACCESS_FULL,
    ACCESS_MAIL,
    PeerMailConfig,
    load_peer_mail_config,
    peer_access_level,
    validate_peer_label,
)
from .peer_mail_https import (
    PeerEndpoint,
    PeerMailDeliveryError,
    PeerMailHttpsClient,
    cert_sha256_fingerprint,
    generate_self_signed_ip_cert,
    validate_explicit_bind_ip,
)

CODE_PREFIX = "orrery-peer1:"
CODE_VERSION = 1
DEFAULT_PORT = 18766
DEFAULT_DAYS = 90
# `pair` makes a new certificate when the current one has less than this left.
RENEW_BEFORE_DAYS = 14
CERT_DIR = "peer-tls"
DEFAULT_CERT = f"./{CERT_DIR}/peer.pem"
DEFAULT_KEY = f"./{CERT_DIR}/peer.key"
PROBE_TIMEOUT = 5.0
RESTART_TIMEOUT = 300.0
_DISABLE_VALUES = frozenset({"0", "false", "off"})
_TAILSCALE_APP = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"


class PairError(RuntimeError):
    """A pairing step failed before anything was changed (or after a rollback)."""


@dataclass(frozen=True)
class PeerCode:
    label: str
    ip: str
    port: int
    cert_der: bytes
    cert_sha256: str
    not_after: datetime.datetime

    @property
    def base_url(self) -> str:
        return _base_url(self.ip, self.port)

    @property
    def cert_pem(self) -> bytes:
        cert = x509.load_der_x509_certificate(self.cert_der)
        return cert.public_bytes(serialization.Encoding.PEM)


@dataclass(frozen=True)
class ProbeResult:
    ok: bool
    kind: str
    message: str
    agents: int | None = None

    @property
    def waitable(self) -> bool:
        return self.kind in {"not_joined_yet", "refused", "unreachable", "starting"}

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"ok": self.ok, "kind": self.kind, "message": self.message}
        if self.agents is not None:
            out["agents"] = self.agents
        return out


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _base_url(ip: str, port: int) -> str:
    host = f"[{ip}]" if ":" in ip else ip
    return f"https://{host}:{port}"


def short_fingerprint(fp: str) -> str:
    """First 64 bits of a SHA-256 fingerprint, grouped for comparing by eye."""
    head = fp.strip().lower()[:16].upper()
    return "-".join(head[i : i + 4] for i in range(0, 16, 4))


def _utcnow() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def _not_after(cert: x509.Certificate) -> datetime.datetime:
    value = getattr(cert, "not_valid_after_utc", None)
    if value is None:  # cryptography < 42
        value = cert.not_valid_after.replace(tzinfo=datetime.timezone.utc)
    return value


def _days_left(not_after: datetime.datetime) -> int:
    return (not_after.date() - _utcnow().date()).days


def _san_ips(cert: x509.Certificate) -> list[str]:
    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        return []
    return [str(ip) for ip in san.get_values_for_type(x509.IPAddress)]


def _load_cert(path: Path) -> x509.Certificate:
    return x509.load_pem_x509_certificate(path.read_bytes())


def _resolve(raw: str, base_dir: Path) -> Path:
    p = Path(raw).expanduser()
    return p if p.is_absolute() else (base_dir / p).resolve()


def _numeric_ip(raw: str) -> str:
    try:
        return str(validate_explicit_bind_ip(raw))
    except ValueError as exc:
        raise PairError(
            f"--ip must be a numeric IP address such as 100.64.1.2 or 127.0.0.1, not {raw!r} "
            "(host names are not accepted, and 0.0.0.0 / :: cannot be used)."
        ) from exc


# ---------------------------------------------------------------------------
# Where the configuration lives
# ---------------------------------------------------------------------------


def resolve_config_path(explicit: str | None = None) -> Path:
    """Find peer-mail.json the same way ORRERY Mail does."""
    if explicit:
        return Path(explicit).expanduser()
    env_cfg = (os.environ.get("AGENTSTACK_MAIL_PEER_CONFIG") or "").strip()
    if env_cfg:
        if env_cfg.lower() in _DISABLE_VALUES:
            raise PairError(
                f"Peer Mail is turned off on this computer (AGENTSTACK_MAIL_PEER_CONFIG={env_cfg}). "
                "Remove that setting first."
            )
        return Path(env_cfg).expanduser()
    db = (os.environ.get("AGENTSTACK_MAIL_DB") or "").strip()
    if db:
        return Path(db).expanduser().parent / "peer-mail.json"
    raise PairError(
        "Could not find ORRERY Mail's data folder (AGENTSTACK_MAIL_DB is not set). "
        "Run ~/.agentstack/bin/agentstack-peer-mail, or pass --config <path to peer-mail.json>."
    )


def _read_config(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PairError(f"{path} could not be read as JSON ({exc}). Fix or move it, then run this again.") from exc
    if not isinstance(data, dict):
        raise PairError(f"{path} is not a JSON object. Fix or move it, then run this again.")
    return data


def _write_atomic(path: Path, payload: bytes, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp")
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        with suppress(OSError):
            os.unlink(tmp)
        raise


def _config_bytes(data: dict[str, Any]) -> bytes:
    return (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _validate(cfg_path: Path, data: dict[str, Any]) -> PeerMailConfig:
    """Check that ORRERY Mail can start with this configuration, without writing it."""
    fd, tmp = tempfile.mkstemp(dir=str(cfg_path.parent), prefix=f".{cfg_path.name}.check.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(_config_bytes(data))
        cfg = load_peer_mail_config(tmp)
        # The same TLS loads the Mail server does at start: a key that does not
        # match the certificate, or a peer file that is not a certificate, fails here.
        PeerMailHttpsClient(cert_path=cfg.tls_cert_path, key_path=cfg.tls_key_path, peers=cfg.peers)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(certfile=str(cfg.tls_cert_path), keyfile=str(cfg.tls_key_path))
        for endpoint in cfg.peers.values():
            ctx.load_verify_locations(cafile=endpoint.ca_cert_path)
        return cfg
    except (OSError, ValueError) as exc:
        raise PairError(f"The new Peer Mail settings would not load, so nothing was changed: {exc}") from exc
    finally:
        with suppress(OSError):
            os.unlink(tmp)


# ---------------------------------------------------------------------------
# Connection code
# ---------------------------------------------------------------------------


def encode_code(label: str, ip: str, port: int, cert_path: Path) -> str:
    # One base64 layer: a compact JSON header, a newline, then the DER certificate.
    cert = _load_cert(cert_path)
    der = cert.public_bytes(serialization.Encoding.DER)
    header = {"v": CODE_VERSION, "label": label, "ip": ip, "port": port}
    raw = json.dumps(header, separators=(",", ":"), sort_keys=True).encode("utf-8") + b"\n" + der
    return CODE_PREFIX + base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_code(text: str) -> PeerCode:
    damaged = PairError(
        "The connection code is incomplete or damaged. Copy the whole line again "
        f"(it starts with {CODE_PREFIX})."
    )
    compact = "".join(str(text or "").split()).strip("'\"")
    if not compact.startswith(CODE_PREFIX):
        raise PairError(f"That is not a connection code. A code starts with {CODE_PREFIX}")
    body = compact[len(CODE_PREFIX) :]
    try:
        raw = base64.b64decode(body + "=" * (-len(body) % 4), altchars=b"-_", validate=True)
        head, sep, der = raw.partition(b"\n")
        payload = json.loads(head.decode("utf-8"))
    except (binascii.Error, ValueError):
        raise damaged from None
    if not sep or not isinstance(payload, dict):
        raise damaged
    if payload.get("v") != CODE_VERSION:
        raise PairError("This code was made by a different ORRERY version. Update ORRERY on both computers.")
    try:
        label = validate_peer_label(payload.get("label"), field="label")
        ip = str(validate_explicit_bind_ip(str(payload.get("ip") or "")))
        port = payload.get("port")
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError("port")
        cert = x509.load_der_x509_certificate(der)
    except ValueError:
        raise damaged from None
    if ip not in _san_ips(cert):
        raise PairError(f"The code's certificate is not for {ip}. Run pair again on the other computer.")
    not_after = _not_after(cert)
    if not_after <= _utcnow():
        raise PairError(
            f"The certificate in this code expired on {not_after:%Y-%m-%d}. "
            f"On {label}, run `agentstack-peer-mail pair` again and use the new code."
        )
    return PeerCode(
        label=label,
        ip=ip,
        port=port,
        cert_der=der,
        cert_sha256=cert_sha256_fingerprint(der),
        not_after=not_after,
    )


# ---------------------------------------------------------------------------
# Address and port
# ---------------------------------------------------------------------------


def tailscale_ipv4(run: Callable[..., Any] = subprocess.run) -> str | None:
    """This computer's Tailscale IPv4 address, or None when Tailscale is absent or down."""
    override = os.environ.get("AGENTSTACK_TAILSCALE")
    if override is not None:
        binary = override if override and os.access(override, os.X_OK) else None
    else:
        binary = shutil.which("tailscale") or (_TAILSCALE_APP if os.access(_TAILSCALE_APP, os.X_OK) else None)
    if not binary:
        return None
    try:
        done = run([binary, "ip", "-4"], capture_output=True, text=True, timeout=5, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode != 0:
        return None
    for line in str(done.stdout or "").split():
        try:
            ip = ipaddress.ip_address(line.strip())
        except ValueError:
            continue
        if ip.version == 4 and not ip.is_unspecified:
            return str(ip)
    return None


def check_bind(ip: str, port: int, *, port_in_use_by_mail: bool) -> None:
    """Fail now, not at Mail start, when this address or port cannot be used."""
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((ip, 0))
        except OSError as exc:
            raise PairError(
                f"{ip} is not an address of this computer ({exc.strerror or exc}). "
                "Use this computer's own Tailscale or LAN IP, or 127.0.0.1 for an SSH tunnel."
            ) from exc
    if port_in_use_by_mail:
        return
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((ip, port))
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE:
                raise PairError(f"Port {port} on {ip} is already in use. Choose another with --port.") from exc
            raise PairError(f"Port {port} on {ip} cannot be used ({exc.strerror or exc}).") from exc


# ---------------------------------------------------------------------------
# Restarting Mail and reaching the other computer
# ---------------------------------------------------------------------------


def mailctl_path() -> Path:
    home = os.environ.get("AGENTSTACK_HOME") or str(Path.home() / ".agentstack")
    return Path(home).expanduser() / "bin" / "agentstack-mailctl"


def _require_mailctl() -> None:
    if not os.access(mailctl_path(), os.X_OK):
        raise PairError(
            f"{mailctl_path()} was not found, so ORRERY Mail cannot be restarted. Nothing was changed. "
            "Pass --no-restart and restart ORRERY Mail yourself."
        )


def restart_mail() -> tuple[bool, str]:
    ctl = mailctl_path()
    try:
        done = subprocess.run(
            [str(ctl), "restart"],
            capture_output=True,
            text=True,
            timeout=RESTART_TIMEOUT,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, str(exc)
    detail = "\n".join(s for s in (done.stdout.strip(), done.stderr.strip()) if s)
    return done.returncode == 0, detail


def _root_cause(exc: BaseException) -> BaseException:
    seen = exc
    while seen.__cause__ is not None:
        seen = seen.__cause__
    return seen


def probe_peer(cfg: PeerMailConfig, label: str, *, timeout: float = PROBE_TIMEOUT) -> ProbeResult:
    """Ask the other computer for its agent list over the real mTLS path."""
    endpoint = cfg.peers[label]
    url = endpoint.base_url
    try:
        client = PeerMailHttpsClient(
            cert_path=cfg.tls_cert_path, key_path=cfg.tls_key_path, peers={label: endpoint}, timeout=timeout
        )
        roster = client.get_agents(label, timeout=timeout)
    except PeerMailDeliveryError as exc:
        return _classify(exc, label, url)
    except (OSError, ValueError) as exc:
        return ProbeResult(False, "error", f"Could not check {label}: {_printable(str(exc))}")
    agents = roster.get("agents") if isinstance(roster, dict) else None
    count = len(agents) if isinstance(agents, list) else 0
    return ProbeResult(True, "ok", f"{label} answers at {url}", count)


def _classify(exc: PeerMailDeliveryError, label: str, url: str) -> ProbeResult:
    cause = _root_cause(exc)
    text = f"{exc} {cause}".upper()
    if isinstance(cause, ssl.SSLCertVerificationError) and "EXPIRED" in str(
        getattr(cause, "verify_message", "") or ""
    ).upper():
        return ProbeResult(
            False,
            "peer_cert_expired",
            f"{label}'s certificate has expired. Run `agentstack-peer-mail pair` on {label} and join its new code here.",
        )
    if "DOES NOT MATCH PINNED" in text or isinstance(cause, ssl.SSLCertVerificationError):
        return ProbeResult(
            False,
            "cert_changed",
            f"{label}'s certificate has changed since you joined it. Run `agentstack-peer-mail pair` on {label} "
            "and join its new code here.",
        )
    if "ALERT_CERTIFICATE_EXPIRED" in text:
        return ProbeResult(
            False,
            "own_cert_expired",
            f"{label} says this computer's certificate has expired. Run `agentstack-peer-mail pair` here "
            f"and join the new code on {label}.",
        )
    if exc.code == "SERVICE_UNAVAILABLE":
        return ProbeResult(False, "starting", f"ORRERY Mail on {label} is still starting.")
    if isinstance(cause, ConnectionRefusedError):
        return ProbeResult(
            False,
            "refused",
            f"Nothing is listening at {url}. Either {label} has not run join yet, or ORRERY Mail is stopped "
            f"there (check with `agentstack-mailctl status` on {label}); with an SSH tunnel, check the tunnel.",
        )
    if isinstance(cause, (ssl.SSLError, ConnectionResetError, http.client.RemoteDisconnected)) or "ALERT" in text:
        return ProbeResult(
            False,
            "not_joined_yet",
            f"{label} does not accept this computer yet. Run join with this computer's code on {label}.",
        )
    if isinstance(cause, (TimeoutError, socket.timeout)) or (
        isinstance(cause, OSError) and cause.errno in {errno.EHOSTUNREACH, errno.ENETUNREACH, errno.ETIMEDOUT}
    ):
        return ProbeResult(
            False,
            "unreachable",
            f"{url} cannot be reached. Check the route: Tailscale, the LAN and its firewall, or the SSH tunnel.",
        )
    return ProbeResult(False, "error", f"{label}: {_printable(str(exc))}")


def _printable(text: str, limit: int = 300) -> str:
    """Text a peer sent, without control or bidi characters that could rewrite the terminal."""
    kept = "".join(c if unicodedata.category(c)[0] != "C" else " " for c in text)
    return " ".join(kept.split())[:limit]


def wait_for_peer(
    cfg: PeerMailConfig,
    label: str,
    wait_seconds: float,
    *,
    on_wait: Callable[[ProbeResult], None] | None = None,
) -> ProbeResult:
    deadline = time.monotonic() + max(0.0, wait_seconds)
    result = probe_peer(cfg, label)
    announced = False
    while not result.ok and result.waitable and time.monotonic() < deadline:
        if not announced and on_wait is not None:
            on_wait(result)
            announced = True
        time.sleep(min(2.0, max(0.0, deadline - time.monotonic())))
        result = probe_peer(cfg, label)
    return result


# ---------------------------------------------------------------------------
# pair / join / status
# ---------------------------------------------------------------------------


def _self_section(cfg_path: Path, data: dict[str, Any]) -> tuple[Path, Path]:
    base = cfg_path.parent
    cert = _resolve(str(data.get("tls_cert_path") or DEFAULT_CERT), base)
    key = _resolve(str(data.get("tls_key_path") or DEFAULT_KEY), base)
    return cert, key


def _cert_needs_renewal(cert_path: Path, key_path: Path, ip: str) -> str | None:
    if not cert_path.is_file() or not key_path.is_file():
        return "new"
    try:
        cert = _load_cert(cert_path)
    except (OSError, ValueError):
        return "unreadable"
    if ip not in _san_ips(cert):
        return "address changed"
    left = _days_left(_not_after(cert))
    if left < 0:
        return "expired"
    if left < RENEW_BEFORE_DAYS:
        return f"expires in {left} days"
    return None


def pair(
    *,
    config: str | None = None,
    label: str | None = None,
    ip: str | None = None,
    port: int | None = None,
    days: int = DEFAULT_DAYS,
    renew: bool = False,
    restart: bool = True,
) -> dict[str, Any]:
    cfg_path = resolve_config_path(config)
    existing = _read_config(cfg_path)
    data: dict[str, Any] = dict(existing or {})
    peers = data.get("peers") if isinstance(data.get("peers"), dict) else {}

    chosen_label = label or data.get("self_label")
    if not chosen_label:
        raise PairError("Name this computer the first time: agentstack-peer-mail pair --label <name> (for example mac).")
    try:
        chosen_label = validate_peer_label(chosen_label, field="--label")
    except ValueError as exc:
        raise PairError(
            "--label may use letters, digits, '_', '.' and '-' (up to 64, starting with a letter or digit)."
        ) from exc

    if ip is not None and ip != "auto":
        chosen_ip = _numeric_ip(ip)
    elif ip is None and data.get("bind_ip"):
        chosen_ip = _numeric_ip(str(data["bind_ip"]))
    else:
        found = tailscale_ipv4()
        if found is None:
            raise PairError(
                "Could not find a Tailscale address (`tailscale ip -4`). Give the address with --ip: "
                "this computer's LAN IP, or 127.0.0.1 when the two computers connect through an SSH tunnel."
            )
        chosen_ip = found

    chosen_port = port if port is not None else data.get("https_port") or DEFAULT_PORT
    if type(chosen_port) is not int or not 1 <= chosen_port <= 65535:
        raise PairError(f"--port must be a number between 1 and 65535, got {chosen_port!r}.")
    if type(days) is not int or not 1 <= days <= 3650:
        raise PairError("--days must be between 1 and 3650.")

    was_enabled = data.get("enabled") is True
    port_in_use_by_mail = (
        was_enabled and data.get("bind_ip") == chosen_ip and data.get("https_port") == chosen_port
    )
    check_bind(chosen_ip, chosen_port, port_in_use_by_mail=port_in_use_by_mail)

    cert_path, key_path = _self_section(cfg_path, data)
    reason = "requested" if renew else _cert_needs_renewal(cert_path, key_path, chosen_ip)
    endpoint_changed = existing is not None and (
        data.get("bind_ip") != chosen_ip or data.get("https_port") != chosen_port
    )
    # The other computers know this one by its certificate, so a new name needs
    # only a restart here, not a new join there.
    label_changed = existing is not None and data.get("self_label") != chosen_label
    needs_restart = was_enabled and (reason is not None or endpoint_changed or label_changed)
    if needs_restart and restart:
        _require_mailctl()

    data["self_label"] = chosen_label
    data["bind_ip"] = chosen_ip
    data["https_port"] = chosen_port
    data.setdefault("tls_cert_path", DEFAULT_CERT)
    data.setdefault("tls_key_path", DEFAULT_KEY)
    data.setdefault("enabled", False)
    data.setdefault("peers", {})
    data.setdefault("created_at", int(time.time()))

    old_cert = cert_path.read_bytes() if cert_path.is_file() else None
    old_key = key_path.read_bytes() if key_path.is_file() else None
    if reason is not None:
        # The default name (peer-mail-<ip>) keeps the label out of what any caller sees before the handshake.
        generate_self_signed_ip_cert(cert_path, key_path, bind_ip=chosen_ip, days=days)
    try:
        _validate(cfg_path, data)
    except PairError:
        _restore(cert_path, old_cert, 0o644)
        _restore(key_path, old_key, 0o600)
        raise
    changed = existing != data or reason is not None
    if changed:
        _write_atomic(cfg_path, _config_bytes(data))

    restarted = None
    if needs_restart and restart:
        restarted = _restart_or_rollback(cfg_path, existing, [(cert_path, old_cert, 0o644), (key_path, old_key, 0o600)])

    cert = _load_cert(cert_path)
    fp = cert_sha256_fingerprint(cert_path)
    return {
        "ok": True,
        "config_path": str(cfg_path),
        "label": chosen_label,
        "url": _base_url(chosen_ip, chosen_port),
        "fingerprint": fp,
        "fingerprint_short": short_fingerprint(fp),
        "expires": _not_after(cert).date().isoformat(),
        "days_left": _days_left(_not_after(cert)),
        "new_certificate": reason,
        "rejoin_needed": sorted(peers) if (reason is not None or endpoint_changed) and peers else [],
        "restart_needed": bool(needs_restart and not restart),
        "restarted": restarted,
        "code": encode_code(chosen_label, chosen_ip, chosen_port, cert_path),
    }


def _restore(path: Path, content: bytes | None, mode: int) -> None:
    if content is None:
        with suppress(OSError):
            path.unlink()
    else:
        _write_atomic(path, content, mode)


def _restart_or_rollback(
    cfg_path: Path,
    previous_config: dict[str, Any] | None,
    previous_files: list[tuple[Path, bytes | None, int]],
) -> bool:
    ok, detail = restart_mail()
    if ok:
        return True
    if previous_config is None:
        with suppress(OSError):
            cfg_path.unlink()
    else:
        _write_atomic(cfg_path, _config_bytes(previous_config))
    for path, content, mode in previous_files:
        _restore(path, content, mode)
    back_ok, back_detail = restart_mail()
    state = "ORRERY Mail is running with the previous settings." if back_ok else (
        f"ORRERY Mail did not start again either: {back_detail or 'no output'}. "
        "Run `agentstack-mailctl status` and read ~/.agentstack/mail-service/runtime/agentstack-mail.log."
    )
    raise PairError(
        f"ORRERY Mail did not restart with the new settings ({detail or 'no output'}). "
        f"The previous settings were put back. {state}"
    )


def join(
    code_text: str,
    *,
    config: str | None = None,
    restart: bool = True,
    wait_seconds: float = 120.0,
    on_wait: Callable[[ProbeResult], None] | None = None,
    on_restart: Callable[[], None] | None = None,
    access: str | None = None,
) -> dict[str, Any]:
    """`access=None` keeps the level this computer already gave the other one."""
    cfg_path = resolve_config_path(config)
    existing = _read_config(cfg_path)
    if not existing or not existing.get("self_label"):
        raise PairError(
            "This computer is not paired yet. Run `agentstack-peer-mail pair --label <name>` here first."
        )
    code = decode_code(code_text)
    self_label = str(existing["self_label"])
    cert_path, key_path = _self_section(cfg_path, existing)
    if not cert_path.is_file() or not key_path.is_file():
        raise PairError("This computer's certificate is missing. Run `agentstack-peer-mail pair` here again.")
    own_fp = cert_sha256_fingerprint(cert_path)
    if code.cert_sha256 == own_fp:
        raise PairError("That is this computer's own code. Paste the code shown on the other computer.")
    peer_cert_rel = f"./{CERT_DIR}/{code.label}.pem"
    peer_cert_path = _resolve(peer_cert_rel, cfg_path.parent)
    # A peer named like this computer's own files (`peer` writes peer-tls/peer.pem;
    # macOS folds case) would overwrite them.
    if str(peer_cert_path).lower() in {str(cert_path).lower(), str(key_path).lower()}:
        raise PairError(
            f"A computer named {code.label!r} would overwrite this computer's own certificate. "
            f"On {code.label}, run `agentstack-peer-mail pair --label <another name>` and use its new code."
        )

    data = json.loads(json.dumps(existing))
    peers: dict[str, Any] = data.get("peers") if isinstance(data.get("peers"), dict) else {}
    replaced: list[str] = []
    previous_fp = None
    for name in list(peers):
        entry = peers[name] if isinstance(peers[name], dict) else {}
        same_label = name.lower() == code.label.lower()
        same_cert = str(entry.get("cert_sha256") or "").lower() == code.cert_sha256
        if same_label or same_cert:
            if access is None and peer_access_level(peers[name]) != ACCESS_FULL:
                access = ACCESS_MAIL
            if same_label:
                previous_fp = str(entry.get("cert_sha256") or "") or None
            if name != code.label:
                replaced.append(name)
            del peers[name]
    peers[code.label] = {
        "base_url": code.base_url,
        "ca_cert_path": peer_cert_rel,
        "cert_sha256": code.cert_sha256,
        **({"access": ACCESS_MAIL} if access == ACCESS_MAIL else {}),
    }
    data["peers"] = peers
    data["enabled"] = True
    data.setdefault("created_at", int(time.time()))

    old_peer_cert = peer_cert_path.read_bytes() if peer_cert_path.is_file() else None
    unchanged = data == existing and old_peer_cert == code.cert_pem
    port_in_use_by_mail = existing.get("enabled") is True
    if not unchanged and restart:
        _require_mailctl()
    if not unchanged:
        check_bind(str(data["bind_ip"]), int(data["https_port"]), port_in_use_by_mail=port_in_use_by_mail)
        _write_atomic(peer_cert_path, code.cert_pem, 0o644)
        try:
            cfg = _validate(cfg_path, data)
        except PairError:
            _restore(peer_cert_path, old_peer_cert, 0o644)
            raise
        _write_atomic(cfg_path, _config_bytes(data))
    else:
        cfg = load_peer_mail_config(cfg_path)

    restarted = None
    if not unchanged and restart:
        if on_restart is not None:
            on_restart()
        restarted = _restart_or_rollback(cfg_path, existing, [(peer_cert_path, old_peer_cert, 0o644)])

    probe: ProbeResult | None = None
    if restart or unchanged:
        probe = wait_for_peer(cfg, code.label, wait_seconds, on_wait=on_wait)
    return {
        "ok": True,
        "config_path": str(cfg_path),
        "self_label": self_label,
        "peer": code.label,
        "access": access or ACCESS_FULL,
        "url": code.base_url,
        "fingerprint": code.cert_sha256,
        "fingerprint_short": short_fingerprint(code.cert_sha256),
        "expires": code.not_after.date().isoformat(),
        "changed": not unchanged,
        "updated_from": short_fingerprint(previous_fp) if previous_fp and previous_fp != code.cert_sha256 else None,
        "renamed_from": replaced,
        "restarted": restarted,
        "restart_needed": bool(not unchanged and not restart),
        "reachable": probe.as_dict() if probe is not None else None,
    }


def set_access(label: str, level: str, *, config: str | None = None) -> dict[str, Any]:
    """Save what one joined computer may do here. Mail reads it on the next request."""
    cfg_path = resolve_config_path(config)
    data = _read_config(cfg_path) or {}
    peers = data.get("peers") if isinstance(data.get("peers"), dict) else {}
    name = next((name for name in peers if name.lower() == label.lower()), None)
    if name is None or not isinstance(peers[name], dict):
        raise PairError(f"{label!r} is not joined. Joined computers: {', '.join(sorted(peers)) or 'none'}.")
    before = dict(peers[name])
    if level == ACCESS_FULL:
        peers[name].pop("access", None)
    else:
        peers[name]["access"] = ACCESS_MAIL
    if peers[name] != before:
        _write_atomic(cfg_path, _config_bytes(data))
    return {"ok": True, "config_path": str(cfg_path), "peer": name, "access": peer_access_level(peers[name])}


def current_pin(label: str, *, config: str | None = None) -> str | None:
    """The fingerprint already pinned for this label, or None; refuses when not paired yet."""
    existing = _read_config(resolve_config_path(config))
    if not existing or not existing.get("self_label"):
        raise PairError(
            "This computer is not paired yet. Run `agentstack-peer-mail pair --label <name>` here first."
        )
    peers = existing.get("peers") if isinstance(existing.get("peers"), dict) else {}
    for name, entry in peers.items():
        if str(name).lower() == label.lower() and isinstance(entry, dict):
            return str(entry.get("cert_sha256") or "").lower() or None
    return None


def fingerprint_matches(given: str, fp: str) -> bool:
    """True when `given` (the short form or the full 64 hex digits) is this fingerprint."""
    digits = "".join(c for c in given.lower() if c in "0123456789abcdef")
    return len(digits) >= 16 and fp.lower().startswith(digits)


def status(*, config: str | None = None, check: bool = True) -> dict[str, Any]:
    cfg_path = resolve_config_path(config)
    data = _read_config(cfg_path)
    if not data or not data.get("self_label"):
        return {"ok": False, "configured": False, "config_path": str(cfg_path), "peers": []}
    cfg = load_peer_mail_config(cfg_path)
    own = _load_cert(cfg.tls_cert_path)
    own_fp = cert_sha256_fingerprint(cfg.tls_cert_path)
    peers_out: list[dict[str, Any]] = []
    entries = data.get("peers") or {}
    all_ok = cfg.enabled and bool(cfg.peers)
    for label, endpoint in sorted(cfg.peers.items()):
        item: dict[str, Any] = {
            "label": label,
            "url": endpoint.base_url,
            "access": peer_access_level(entries.get(label)),
            "fingerprint_short": short_fingerprint(endpoint.cert_sha256),
        }
        try:
            peer_cert = _load_cert(Path(endpoint.ca_cert_path))
            item["expires"] = _not_after(peer_cert).date().isoformat()
            item["days_left"] = _days_left(_not_after(peer_cert))
        except (OSError, ValueError):
            item["expires"] = None
        if check and cfg.enabled:
            result = probe_peer(cfg, label)
            item["reachable"] = result.as_dict()
            all_ok = all_ok and result.ok
        peers_out.append(item)
    return {
        "ok": bool(all_ok),
        "configured": True,
        "enabled": cfg.enabled,
        "config_path": str(cfg_path),
        "label": cfg.self_label,
        "url": _base_url(cfg.bind_ip, cfg.https_port),
        "fingerprint_short": short_fingerprint(own_fp),
        "expires": _not_after(own).date().isoformat(),
        "days_left": _days_left(_not_after(own)),
        "peers": peers_out,
    }


__all__ = [
    "CODE_PREFIX",
    "PairError",
    "PeerCode",
    "PeerEndpoint",
    "ProbeResult",
    "check_bind",
    "current_pin",
    "decode_code",
    "encode_code",
    "fingerprint_matches",
    "join",
    "pair",
    "probe_peer",
    "resolve_config_path",
    "set_access",
    "short_fingerprint",
    "status",
    "tailscale_ipv4",
]
