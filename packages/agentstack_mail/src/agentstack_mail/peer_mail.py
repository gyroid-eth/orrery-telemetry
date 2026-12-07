"""Generic all-agents Peer Mail configuration, deduplication store, and runtime."""

from __future__ import annotations

import asyncio
import datetime
import json
import re
import sqlite3
import threading
import uuid
from collections.abc import Awaitable, Callable, Mapping, Set as AbstractSet
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .peer_mail_https import (
    PeerEndpoint,
    PeerMailDeliveryError,
    PeerMailHttpsClient,
    PeerMailHttpsServer,
    cert_sha256_fingerprint,
    validate_explicit_bind_ip,
)

LABEL_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
AGENT_NAME_PATTERN = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,127}$")
VALID_IMPORTANCE = frozenset({"low", "normal", "high", "urgent"})

InboundHandler = Callable[[str, dict[str, Any]], Awaitable[tuple[int, dict[str, Any]]]]


def validate_peer_label(value: Any, *, field: str = "label") -> str:
    """Validate a Peer Mail machine label."""
    if not isinstance(value, str) or not LABEL_PATTERN.fullmatch(value) or ".." in value:
        raise ValueError(
            f"{field} must match ^[A-Za-z0-9][A-Za-z0-9_.-]{{0,63}}$ without '..', got {value!r}"
        )
    return value


def parse_peer_address(raw: str, known_labels: AbstractSet[str]) -> tuple[str, str] | None:
    """Parse '@?Name@label' ONLY when label (case-insensitive) is in known_labels."""
    if not isinstance(raw, str) or not known_labels:
        return None
    trimmed = raw.strip()
    if not trimmed or "@" not in trimmed:
        return None
    if trimmed.startswith("@"):
        trimmed = trimmed[1:]
    if trimmed.count("@") != 1:
        return None
    name_part, label_part = trimmed.split("@", 1)
    if not AGENT_NAME_PATTERN.fullmatch(name_part):
        return None
    label_map = {lbl.lower(): lbl for lbl in known_labels}
    canonical_label = label_map.get(label_part.lower())
    if canonical_label is None:
        return None
    return name_part, canonical_label


def sqlite_path_from_database_url(database_url: str | None) -> Path | None:
    """Resolve a local SQLite file path from a SQLAlchemy database URL, or None if not file-backed."""
    if not database_url or not isinstance(database_url, str):
        return None
    raw = database_url.strip()
    if not raw:
        return None
    try:
        from sqlalchemy.engine import make_url

        parsed = make_url(raw)
    except Exception:
        return None
    if parsed.get_backend_name() != "sqlite":
        return None
    db_path = parsed.database
    if not db_path or db_path == ":memory:":
        return None
    return Path(db_path)


def discover_default_peer_config(database_url: str | None) -> Path | None:
    """Return <db_dir>/peer-mail.json iff it is a regular JSON file with enabled=true."""
    db_path = sqlite_path_from_database_url(database_url)
    if db_path is None:
        return None
    candidate = db_path.parent / "peer-mail.json"
    if not candidate.is_file():
        return None
    try:
        data = json.loads(candidate.read_text(encoding="utf-8"))
    except Exception:
        return None
    if isinstance(data, dict) and data.get("enabled") is True:
        return candidate
    return None


@dataclass(frozen=True, slots=True)
class PeerMailConfig:
    """Validated Peer Mail runtime configuration."""

    enabled: bool
    self_label: str
    bind_ip: str
    https_port: int
    tls_cert_path: Path
    tls_key_path: Path
    peers: dict[str, PeerEndpoint]
    timeout_seconds: float = 10.0
    retry_delay_seconds: float = 1.0
    handshake_timeout_seconds: float = 5.0
    request_timeout_seconds: float = 10.0


def _resolve_config_path(raw: Any, base_dir: Path, *, field: str) -> Path:
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"{field} must be a non-empty file path")
    p = Path(raw.strip()).expanduser()
    if not p.is_absolute():
        p = (base_dir / p).resolve()
    return p


def load_peer_mail_config(path: str | Path) -> PeerMailConfig:
    """Load and strictly validate a Peer Mail JSON configuration file."""
    cfg_path = Path(path)
    if not cfg_path.is_file():
        raise FileNotFoundError(f"peer-mail config not found: {cfg_path}")
    data = json.loads(cfg_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("peer-mail config must be a JSON object")

    enabled = data.get("enabled", True)
    if type(enabled) is not bool:
        raise ValueError("peer-mail config 'enabled' must be a boolean")

    base_dir = cfg_path.parent
    self_label = validate_peer_label(data.get("self_label"), field="self_label")
    ip_obj = validate_explicit_bind_ip(str(data.get("bind_ip", "")))

    https_port = data.get("https_port")
    if type(https_port) is not int or not 0 <= https_port <= 65535:
        raise ValueError(f"https_port must be an integer in 0..65535, got {https_port!r}")

    cert_path = _resolve_config_path(data.get("tls_cert_path"), base_dir, field="tls_cert_path")
    key_path = _resolve_config_path(data.get("tls_key_path"), base_dir, field="tls_key_path")
    if not cert_path.is_file():
        raise FileNotFoundError(f"tls_cert_path does not exist: {cert_path}")
    if not key_path.is_file():
        raise FileNotFoundError(f"tls_key_path does not exist: {key_path}")

    raw_peers = data.get("peers")
    if raw_peers is None:
        raw_peers = {}
    if not isinstance(raw_peers, Mapping):
        raise ValueError("peer-mail config 'peers' must be a JSON object mapping label -> peer config")

    peers: dict[str, PeerEndpoint] = {}
    seen_lower: set[str] = set()
    for raw_label, raw_entry in raw_peers.items():
        label = validate_peer_label(raw_label, field="peer label")
        label_lower = label.lower()
        if label_lower == self_label.lower():
            raise ValueError(f"peer label {label!r} cannot equal self_label {self_label!r}")
        if label_lower in seen_lower:
            raise ValueError(f"duplicate peer label (case-insensitive): {label!r}")
        seen_lower.add(label_lower)
        if not isinstance(raw_entry, Mapping):
            raise ValueError(f"peer {label!r} config must be a JSON object")
        base_url = raw_entry.get("base_url")
        if not isinstance(base_url, str) or not base_url.strip():
            raise ValueError(f"peer {label!r} requires non-empty base_url")
        ca_path = _resolve_config_path(raw_entry.get("ca_cert_path"), base_dir, field=f"peers.{label}.ca_cert_path")
        if not ca_path.is_file():
            raise FileNotFoundError(f"peer {label!r} ca_cert_path does not exist: {ca_path}")
        raw_sha = raw_entry.get("cert_sha256")
        fp = str(raw_sha).strip().lower() if isinstance(raw_sha, str) and raw_sha.strip() else cert_sha256_fingerprint(ca_path)
        peers[label] = PeerEndpoint(
            label=label,
            base_url=base_url.strip().rstrip("/"),
            ca_cert_path=str(ca_path),
            cert_sha256=fp,
        )

    return PeerMailConfig(
        enabled=enabled,
        self_label=self_label,
        bind_ip=str(ip_obj),
        https_port=https_port,
        tls_cert_path=cert_path,
        tls_key_path=key_path,
        peers=peers,
        timeout_seconds=float(data.get("timeout_seconds", 10.0)),
        retry_delay_seconds=float(data.get("retry_delay_seconds", 1.0)),
        handshake_timeout_seconds=float(data.get("handshake_timeout_seconds", 5.0)),
        request_timeout_seconds=float(data.get("request_timeout_seconds", 10.0)),
    )


class PeerDeliveryStore:
    """Single-table SQLite deduplication store for inbound Peer Mail deliveries."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self._lock = threading.Lock()
        self._ensure_table()

    def _connect(self) -> sqlite3.Connection:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    def _ensure_table(self) -> None:
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS peer_deliveries (
                    peer_label TEXT NOT NULL,
                    delivery_id TEXT NOT NULL,
                    local_message_id INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (peer_label, delivery_id)
                )
                """
            )

    def get(self, peer_label: str, delivery_id: str) -> int | None:
        with self._lock, closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT local_message_id FROM peer_deliveries WHERE peer_label = ? AND delivery_id = ?",
                (peer_label, delivery_id),
            ).fetchone()
        return int(row[0]) if row is not None else None

    def record(self, peer_label: str, delivery_id: str, local_message_id: int) -> None:
        now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
        with self._lock, closing(self._connect()) as conn, conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO peer_deliveries (
                    peer_label, delivery_id, local_message_id, created_at
                ) VALUES (?, ?, ?, ?)
                """,
                (peer_label, delivery_id, int(local_message_id), now_iso),
            )


class PeerMailRuntime:
    """In-process Peer Mail runtime owning mTLS server, client, and deduplication store."""

    def __init__(
        self,
        config: PeerMailConfig,
        *,
        db_path: str | Path | None = None,
        database_url: str | None = None,
    ) -> None:
        self.config = config
        resolved_db = Path(db_path) if db_path is not None else sqlite_path_from_database_url(database_url)
        if resolved_db is None:
            raise ValueError("PeerMailRuntime requires a file-backed SQLite db_path or database_url")
        self.db_path = resolved_db
        self.known_labels: frozenset[str] = frozenset(config.peers.keys())
        self.delivery_store = PeerDeliveryStore(resolved_db)
        self.client = PeerMailHttpsClient(
            cert_path=config.tls_cert_path,
            key_path=config.tls_key_path,
            peers=config.peers,
            timeout=config.timeout_seconds,
            retry_delay=config.retry_delay_seconds,
        )
        self._handler_lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._inbound_handler: InboundHandler | None = None
        self._started = False
        self.server = PeerMailHttpsServer(
            bind_ip=config.bind_ip,
            port=config.https_port,
            cert_path=config.tls_cert_path,
            key_path=config.tls_key_path,
            peers=config.peers,
            on_deliver=self._dispatch_inbound,
            handshake_timeout=config.handshake_timeout_seconds,
            request_timeout=config.request_timeout_seconds,
        )

    @property
    def is_running(self) -> bool:
        return self._started

    @property
    def bound_port(self) -> int:
        return self.server.bound_port

    def parse_address(self, raw: str) -> tuple[str, str] | None:
        return parse_peer_address(raw, self.known_labels)

    def attach_inbound_handler(self, loop: asyncio.AbstractEventLoop, coro_fn: InboundHandler) -> None:
        with self._handler_lock:
            self._loop = loop
            self._inbound_handler = coro_fn

    def detach_inbound_handler(self) -> None:
        with self._handler_lock:
            self._loop = None
            self._inbound_handler = None

    def _dispatch_inbound(self, peer_label: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        with self._handler_lock:
            loop = self._loop
            handler = self._inbound_handler
        if loop is None or handler is None or loop.is_closed():
            return 503, {"error": "SERVICE_UNAVAILABLE", "message": "Mail server is still starting"}
        fut = asyncio.run_coroutine_threadsafe(handler(peer_label, payload), loop)
        try:
            return fut.result(timeout=self.config.request_timeout_seconds)
        except TimeoutError:
            fut.cancel()
            return 504, {"error": "TIMEOUT", "message": "Inbound delivery timed out."}

    def start(self) -> None:
        if self._started:
            return
        self.server.start()
        self._started = True

    def stop(self) -> None:
        if not self._started:
            return
        self._started = False
        self.server.stop()

    def send_to_peer(
        self,
        *,
        peer_label: str,
        sender_name: str,
        recipient_name: str,
        subject: str,
        body_md: str,
        recipient_kind: str = "to",
        importance: str = "normal",
        ack_required: bool = False,
        thread_id: str | None = None,
        topic: str | None = None,
        delivery_id: str | None = None,
        wake: str | None = None,
    ) -> dict[str, Any]:
        if recipient_kind not in {"to", "cc"}:
            raise ValueError(f"recipient_kind must be 'to' or 'cc', got {recipient_kind!r}")
        if wake is not None and wake not in {"all", "to", "none"}:
            raise ValueError(f"wake must be 'all', 'to', or 'none', got {wake!r}")
        req_id = delivery_id or str(uuid.uuid4())
        payload: dict[str, Any] = {
            "delivery_id": req_id,
            "sender_name": sender_name,
            "recipient_name": recipient_name,
            "recipient_kind": recipient_kind,
            "subject": subject,
            "body_md": body_md,
            "importance": importance,
            "ack_required": bool(ack_required),
        }
        if thread_id is not None:
            payload["thread_id"] = thread_id
        if topic is not None:
            payload["topic"] = topic
        if wake is not None:
            payload["wake"] = wake
        response = self.client.deliver(peer_label, payload)
        return {"delivery_id": req_id, **response}

    def __enter__(self) -> "PeerMailRuntime":
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()


__all__ = [
    "AGENT_NAME_PATTERN",
    "LABEL_PATTERN",
    "VALID_IMPORTANCE",
    "PeerDeliveryStore",
    "PeerEndpoint",
    "PeerMailConfig",
    "PeerMailDeliveryError",
    "PeerMailRuntime",
    "discover_default_peer_config",
    "load_peer_mail_config",
    "parse_peer_address",
    "sqlite_path_from_database_url",
    "validate_peer_label",
]
