"""Minimal operator CLI and opt-in runtime loader for isolated Peer-Mail v1."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sqlite3
import sys
import time
import uuid
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from .peer_mail_https import (
    HttpsPeerTransport,
    PeerHttpsEndpoint,
    PeerMailHttpsServer,
    cert_sha256_fingerprint,
    generate_self_signed_ip_cert,
    validate_explicit_bind_ip,
)
from .peer_mail_service import PeerMailService
from .peer_mail_store import (
    PeerMailStore,
    prepare_isolated_peer_mail_db,
    verify_peer_mail_db_binding,
)
from .peer_mail_wake import (
    clear_peer_wake_signals,
    emit_peer_wake_signal,
    reconcile_pending_wake_signals,
)


@dataclass
class PeerMailRuntimeStack:
    """In-process opt-in Peer-Mail v1 runtime (store + HTTPS transport + service + HTTPS ingress)."""

    config_path: Path
    config: dict[str, Any]
    store: PeerMailStore
    transport: HttpsPeerTransport
    service: PeerMailService
    https_server: PeerMailHttpsServer
    signals_dir: Path | None = None
    project_slug: str | None = None

    def start(self) -> None:
        if self.signals_dir is not None and self.project_slug:
            reconcile_pending_wake_signals(
                self.store,
                signals_dir=self.signals_dir,
                project_slug=self.project_slug,
            )
        self.https_server.start()

    def stop(self) -> None:
        self.https_server.stop()

    def __enter__(self) -> "PeerMailRuntimeStack":
        self.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()


def load_peer_mail_config(config_path: str | Path) -> dict[str, Any]:
    path = Path(config_path)
    if not path.is_file():
        raise FileNotFoundError(f"peer-mail config not found: {path}")
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("peer-mail config must be a JSON object")
    return data


def _resolve_default_project_slug(db_path: Path) -> str | None:
    if not db_path.is_file():
        return None
    with closing(sqlite3.connect(str(db_path))) as conn:
        row = conn.execute("SELECT slug FROM projects ORDER BY id ASC LIMIT 1").fetchone()
    return str(row[0]) if row is not None and row[0] else None


def _resolve_signal_target(
    db_path: Path,
    *,
    config_path: str | Path | None = None,
    signals_dir: str | Path | None = None,
    project_slug: str | None = None,
) -> tuple[Path | None, str | None]:
    cfg: dict[str, Any] = {}
    if config_path:
        cfg = load_peer_mail_config(config_path)
    raw_dir = signals_dir or cfg.get("signals_dir")
    if not raw_dir:
        return None, None
    resolved_slug = project_slug or cfg.get("project_slug") or _resolve_default_project_slug(db_path)
    if not resolved_slug:
        return None, None
    return Path(str(raw_dir)), str(resolved_slug)


def build_peer_mail_runtime_stack(
    config_path: str | Path,
    *,
    normal_database_url: str | None = None,
    run_preflight: bool = True,
) -> PeerMailRuntimeStack:
    """Build the opt-in Peer-Mail v1 runtime stack from a JSON configuration file."""
    cfg_path = Path(config_path)
    cfg = load_peer_mail_config(cfg_path)
    if cfg.get("enabled", True) is False:
        raise ValueError("peer-mail config has enabled=false")

    db_path = Path(str(cfg["db_path"]))
    bind_ip = str(cfg["bind_ip"])
    validate_explicit_bind_ip(bind_ip)
    https_port = int(cfg["https_port"])
    cert_path = Path(str(cfg["tls_cert_path"]))
    key_path = Path(str(cfg["tls_key_path"]))
    local_principal = str(cfg.get("local_principal") or f"peer:{cfg.get('label', 'local')}")

    store = PeerMailStore(db_path)
    if run_preflight:
        store.verify_ready()
    if normal_database_url is not None:
        verify_peer_mail_db_binding(normal_database_url, store)

    endpoints: list[PeerHttpsEndpoint] = []
    for raw_ep in cfg.get("endpoints", []):
        if not isinstance(raw_ep, Mapping):
            continue
        ca_cert = str(raw_ep["ca_cert_path"])
        fp = str(raw_ep.get("cert_sha256") or cert_sha256_fingerprint(ca_cert))
        endpoints.append(
            PeerHttpsEndpoint(
                peer_id=str(raw_ep["peer_id"]),
                remote_instance_id=str(raw_ep["remote_instance_id"]),
                base_url=str(raw_ep["base_url"]),
                ca_cert_path=ca_cert,
                expected_cert_sha256=fp,
                remote_principal=str(raw_ep["remote_principal"]),
            )
        )
    transport = HttpsPeerTransport(endpoints, timeout=float(cfg.get("http_timeout_seconds", 15.0)))

    signals_dir, project_slug = _resolve_signal_target(
        db_path,
        signals_dir=cfg.get("signals_dir"),
        project_slug=cfg.get("project_slug"),
    )

    def _on_remote_ingested(receipt_body: dict[str, Any]) -> None:
        if signals_dir is None or not project_slug:
            return
        remote_message_id = store.get_remote_message_id_by_delivery(
            str(receipt_body["source_instance_id"]),
            str(receipt_body["remote_delivery_id"]),
        )
        if remote_message_id is not None:
            emit_peer_wake_signal(
                store,
                remote_message_id,
                signals_dir=signals_dir,
                project_slug=project_slug,
            )

    service = PeerMailService(
        store,
        transport=transport,
        local_principal=local_principal,
        on_remote_ingested=_on_remote_ingested if signals_dir is not None else None,
    )

    principal_by_ip = cfg.get("principal_by_client_ip")
    principal_by_ip_map = (
        principal_by_ip if isinstance(principal_by_ip, Mapping) and principal_by_ip else None
    )
    remote_principal = cfg.get("remote_principal")
    if not remote_principal and not principal_by_ip_map and len(endpoints) == 1:
        remote_principal = endpoints[0].remote_principal
    https_server = PeerMailHttpsServer(
        bind_ip=bind_ip,
        port=https_port,
        cert_path=cert_path,
        key_path=key_path,
        service=service,
        remote_principal=remote_principal,
        principal_by_client_ip=principal_by_ip_map,
        handshake_timeout=float(cfg.get("tls_handshake_timeout_seconds", 5.0)),
        request_timeout=float(cfg.get("http_request_timeout_seconds", 10.0)),
    )
    return PeerMailRuntimeStack(
        config_path=cfg_path,
        config=cfg,
        store=store,
        transport=transport,
        service=service,
        https_server=https_server,
        signals_dir=signals_dir,
        project_slug=project_slug,
    )


def _init_fresh_instance_db(
    db_path: Path, *, project_key: str = "/isolated-pair", local_instance_id: str | None = None
) -> None:
    """Create a fresh isolated instance-scope ORRERY Mail SQLite database if it does not yet exist."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    prev_env = {
        k: os.environ.get(k)
        for k in (
            "AGENTSTACK_MAIL_ENV_FILE",
            "AGENTSTACK_MAIL_DATABASE_URL",
            "AGENTSTACK_MAIL_STORAGE_ROOT",
            "AGENTSTACK_MAIL_NOTIFICATIONS_ENABLED",
            "AGENTSTACK_MAIL_AGENT_NAME_ENFORCEMENT_MODE",
        )
    }
    try:
        os.environ["AGENTSTACK_MAIL_ENV_FILE"] = str(db_path.parent / "missing.env")
        os.environ["AGENTSTACK_MAIL_DATABASE_URL"] = f"sqlite+aiosqlite:///{db_path.resolve()}"
        os.environ["AGENTSTACK_MAIL_STORAGE_ROOT"] = str(db_path.parent / "archive")
        os.environ["AGENTSTACK_MAIL_NOTIFICATIONS_ENABLED"] = "false"
        os.environ["AGENTSTACK_MAIL_AGENT_NAME_ENFORCEMENT_MODE"] = "passthrough"

        from . import config as mail_config
        from . import db as mail_db
        from . import models as _mail_models  # noqa: F401 - registers SQLModel tables
        from .utils import slugify

        mail_db.reset_database_state()
        mail_config.clear_settings_cache()

        async def _create() -> None:
            await mail_db.ensure_schema()
            await mail_db.dispose_database_for_shutdown()

        asyncio.run(_create())
        mail_db.reset_database_state()
        mail_config.clear_settings_cache()
    finally:
        for k, v in prev_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    slug = slugify(project_key) or "instance-root"
    inst_id = local_instance_id or f"inst-{uuid.uuid4().hex[:16]}"
    with closing(sqlite3.connect(str(db_path))) as conn, conn:
        conn.execute(
            "INSERT OR IGNORE INTO projects (slug, human_key, created_at) VALUES (?, ?, datetime('now'))",
            (slug, project_key),
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS namespace_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        conn.execute("DELETE FROM namespace_metadata")
        conn.executemany(
            "INSERT INTO namespace_metadata (key, value) VALUES (?, ?)",
            [
                ("scope_mode", "instance"),
                ("legacy_project_keys_json", "[]"),
                ("legacy_agent_ids_json", "{}"),
            ],
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS mail_instances (
                id INTEGER PRIMARY KEY,
                instance_id TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute("DELETE FROM mail_instances")
        conn.execute(
            "INSERT INTO mail_instances (id, instance_id, created_at) VALUES (1, ?, datetime('now'))",
            (inst_id,),
        )


def _print_json(data: Any) -> None:
    print(json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False))


def _cmd_prepare_db(args: argparse.Namespace) -> int:
    db_path = Path(args.db)
    if args.init_fresh and not db_path.exists():
        _init_fresh_instance_db(db_path)
    report = prepare_isolated_peer_mail_db(db_path)
    store = PeerMailStore(db_path)
    _print_json(
        {
            "ok": report.ok,
            "db_path": str(db_path),
            "instance_id": store.local_instance_id(),
            "storage_scope": report.local_scope_mode,
            "agents_autoincrement_ok": report.agents_autoincrement,
        }
    )
    return 0 if report.ok else 1


def _cmd_init_tls(args: argparse.Namespace) -> int:
    info = generate_self_signed_ip_cert(
        args.cert,
        args.key,
        bind_ip=args.bind_ip,
        days=args.days,
        common_name=args.common_name,
    )
    _print_json({"ok": True, **info})
    return 0


def _cmd_pair_register(args: argparse.Namespace) -> int:
    store = PeerMailStore(args.db)
    store.verify_ready()
    now = int(time.time())
    expires_at = args.expires_at if args.expires_at is not None else now + int(args.expires_in)
    link = store.register_peer_link(
        peer_id=args.peer_id,
        direction=args.direction,
        local_instance_id=store.local_instance_id(),
        remote_instance_id=args.remote_instance_id,
        remote_label=args.remote_label,
        role=args.role,
        key_id=args.key_id,
        key=bytes.fromhex(args.key_hex),
        remote_principal=args.remote_principal,
        expires_at=expires_at,
        remote_scope_mode=args.remote_scope_mode,
        now=now,
    )
    _print_json(
        {
            "ok": True,
            "peer_id": link["peer_id"],
            "direction": link["direction"],
            "role": link["role"],
            "remote_instance_id": link["remote_instance_id"],
            "remote_label": link["remote_label"],
            "remote_principal": link["remote_principal"],
            "current_key_id": link["current_key_id"],
            "auth_version": link["auth_version"],
            "status": link["status"],
            "expires_at": link["expires_at"],
        }
    )
    return 0


def _resolve_agent_id(store: PeerMailStore, agent_ref: str) -> int:
    if agent_ref.isdigit():
        return int(agent_ref)
    agent = store.get_agent_by_name(agent_ref)
    if agent is None:
        raise ValueError(f"local agent not found: {agent_ref!r}")
    return int(agent["id"])


def _cmd_approve_receive(args: argparse.Namespace) -> int:
    store = PeerMailStore(args.db)
    store.verify_ready()
    target_agent_id = _resolve_agent_id(store, args.agent)
    if args.contact_policy:
        with closing(sqlite3.connect(str(args.db))) as conn, conn:
            conn.execute(
                "UPDATE agents SET contact_policy = ? WHERE id = ?",
                (args.contact_policy, target_agent_id),
            )
    grant = store.set_inbound_grant(
        peer_id=args.peer_id,
        direction=args.direction,
        target_agent_id=target_agent_id,
        receive_status="revoked" if args.revoke else "approved",
    )
    _print_json({"ok": True, "grant": grant})
    return 0


def _cmd_approve_wake(args: argparse.Namespace) -> int:
    store = PeerMailStore(args.db)
    store.verify_ready()
    target_agent_id = _resolve_agent_id(store, args.target_agent)
    approval = store.set_wake_approval(
        peer_id=args.peer_id,
        direction=args.direction,
        source_agent_id=args.source_agent_id,
        target_agent_id=target_agent_id,
        approved=True,
    )
    _print_json({"ok": True, "wake_approval": approval})
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    store = PeerMailStore(args.db)
    links = []
    counts: dict[str, int] = {}
    instance_id: str | None = None
    error: str | None = None
    ready = False
    try:
        store.verify_ready()
        ready = True
        instance_id = store.local_instance_id()
        counts = store.table_counts()
        for row in store.list_peer_links():
            sanitized = dict(row)
            sanitized.pop("current_key_hex", None)
            links.append(sanitized)
    except Exception as exc:
        error = str(exc)
    _print_json(
        {
            "ok": ready,
            "ready": ready,
            "db_path": str(args.db),
            "instance_id": instance_id,
            "error": error,
            "links": links,
            "table_counts": counts,
            "config_loaded": bool(args.config and Path(args.config).is_file()),
        }
    )
    return 0 if ready else 1


def _cmd_revoke(args: argparse.Namespace) -> int:
    db_path = Path(args.db)
    store = PeerMailStore(db_path)
    store.verify_ready()
    signals_dir, project_slug = _resolve_signal_target(
        db_path,
        config_path=args.config,
        signals_dir=args.signals_dir,
        project_slug=args.project_slug,
    )
    cleared_signals = 0

    if args.wake_only:
        if not args.direction or not args.source_agent_id or not args.target_agent:
            raise ValueError("--wake-only requires --direction, --source-agent-id, and --target-agent")
        target_agent_id = _resolve_agent_id(store, args.target_agent)
        res = store.set_wake_approval(
            peer_id=args.peer_id,
            direction=args.direction,
            source_agent_id=args.source_agent_id,
            target_agent_id=target_agent_id,
            approved=False,
        )
        if signals_dir is not None and project_slug:
            targets = store.list_remote_message_ids_for_peer(
                args.peer_id, direction=args.direction, target_agent_id=target_agent_id
            )
            by_agent: dict[str, list[int]] = {}
            for agent_name, mid in targets:
                by_agent.setdefault(agent_name, []).append(mid)
            for agent_name, mids in by_agent.items():
                cleared_signals += clear_peer_wake_signals(
                    signals_dir, project_slug, agent_name, remote_message_ids=mids
                )
        _print_json({"ok": True, "mode": "wake_only", "wake_approval": res, "cleared_signals": cleared_signals})
        return 0

    revoked = store.revoke_peer_link(peer_id=args.peer_id, direction=args.direction)
    if signals_dir is not None and project_slug:
        targets = store.list_remote_message_ids_for_peer(args.peer_id, direction=args.direction)
        by_agent = {}
        for agent_name, mid in targets:
            by_agent.setdefault(agent_name, []).append(mid)
        for agent_name, mids in by_agent.items():
            cleared_signals += clear_peer_wake_signals(
                signals_dir, project_slug, agent_name, remote_message_ids=mids
            )
    _print_json({"ok": True, "mode": "peer_link", "revoked": revoked, "cleared_signals": cleared_signals})
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agentstack-peer-mail",
        description="Minimal operator CLI for opt-in isolated Peer-Mail v1.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_prep = sub.add_parser("prepare-db", help="Prepare an isolated instance-scope DB for Peer-Mail v1")
    p_prep.add_argument("--db", required=True, help="Path to isolated SQLite database")
    p_prep.add_argument("--init-fresh", action="store_true", help="Initialize a brand-new instance-scope DB if absent")
    p_prep.set_defaults(func=_cmd_prepare_db)

    p_tls = sub.add_parser("init-tls", help="Generate self-signed ECDSA P-256 IP-SAN TLS cert and 0600 key")
    p_tls.add_argument("--cert", required=True, help="Output certificate PEM path")
    p_tls.add_argument("--key", required=True, help="Output private key PEM path")
    p_tls.add_argument("--bind-ip", required=True, help="Explicit non-wildcard bind IPv4/IPv6 address")
    p_tls.add_argument("--days", type=int, default=30, help="Certificate validity days (default: 30)")
    p_tls.add_argument("--common-name", default=None, help="Optional X.509 Common Name")
    p_tls.set_defaults(func=_cmd_init_tls)

    p_pair = sub.add_parser("pair-register", help="Register an inbound or outbound Peer-Mail v1 directional link")
    p_pair.add_argument("--db", required=True)
    p_pair.add_argument("--peer-id", required=True)
    p_pair.add_argument("--direction", required=True, choices=["a_to_b", "b_to_a"])
    p_pair.add_argument("--role", required=True, choices=["inbound", "outbound"])
    p_pair.add_argument("--remote-instance-id", required=True)
    p_pair.add_argument("--remote-label", required=True)
    p_pair.add_argument("--remote-principal", required=True)
    p_pair.add_argument("--key-id", required=True)
    p_pair.add_argument("--key-hex", required=True)
    p_pair.add_argument("--expires-in", type=int, default=2_592_000, help="Seconds from now until link expires (default: 30d)")
    p_pair.add_argument("--expires-at", type=int, default=None, help="Explicit UTC epoch expiry timestamp")
    p_pair.add_argument("--remote-scope-mode", default="instance", help="Verified remote scope_mode (must be 'instance')")
    p_pair.set_defaults(func=_cmd_pair_register)

    p_recv = sub.add_parser("approve-receive", help="Approve or revoke inbound remote mail for a local agent")
    p_recv.add_argument("--db", required=True)
    p_recv.add_argument("--peer-id", required=True)
    p_recv.add_argument("--direction", required=True, choices=["a_to_b", "b_to_a"])
    p_recv.add_argument("--agent", required=True, help="Local agent name or numeric ID")
    p_recv.add_argument("--contact-policy", choices=["open", "auto", "contacts_only", "block_all"], default=None)
    p_recv.add_argument("--revoke", action="store_true")
    p_recv.set_defaults(func=_cmd_approve_receive)

    p_wake = sub.add_parser("approve-wake", help="Approve signal-based auto-wake for a fixed remote sender + local target")
    p_wake.add_argument("--db", required=True)
    p_wake.add_argument("--peer-id", required=True)
    p_wake.add_argument("--direction", required=True, choices=["a_to_b", "b_to_a"])
    p_wake.add_argument("--source-instance-id", required=True)
    p_wake.add_argument("--source-agent-id", required=True)
    p_wake.add_argument("--target-agent", required=True, help="Local recipient agent name or numeric ID")
    p_wake.set_defaults(func=_cmd_approve_wake)

    p_stat = sub.add_parser("status", help="Inspect isolated Peer-Mail v1 readiness and links")
    p_stat.add_argument("--db", required=True)
    p_stat.add_argument("--config", default=None)
    p_stat.set_defaults(func=_cmd_status)

    p_rev = sub.add_parser("revoke", help="Immediately revoke a peer link/direction or single wake approval and clear pending signals")
    p_rev.add_argument("--db", required=True)
    p_rev.add_argument("--peer-id", required=True)
    p_rev.add_argument("--direction", choices=["a_to_b", "b_to_a"], default=None)
    p_rev.add_argument("--wake-only", action="store_true")
    p_rev.add_argument("--source-instance-id", default=None)
    p_rev.add_argument("--source-agent-id", default=None)
    p_rev.add_argument("--target-agent", default=None)
    p_rev.add_argument("--config", default=None, help="Optional peer-mail config JSON for signal cleanup")
    p_rev.add_argument("--signals-dir", default=None, help="Optional signals root directory for signal cleanup")
    p_rev.add_argument("--project-slug", default=None, help="Optional project slug for signal cleanup")
    p_rev.set_defaults(func=_cmd_revoke)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
