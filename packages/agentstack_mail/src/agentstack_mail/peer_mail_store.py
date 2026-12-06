"""Additive SQLite storage, DB preparation, preflight checks, and atomic ingest for Peer-Mail v1."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import tempfile
import time
import uuid
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

from .contract import PUBLISHED_TOOLS
from .peer_mail_wire import (
    ERROR_ADDRESS_UNCONFIRMED,
    ERROR_IDEMPOTENCY_CONFLICT,
    ERROR_INVALID_REQUEST,
    ERROR_NOT_AUTHORIZED,
    ERROR_NOT_OBSERVED,
    ERROR_PUSH_EXPIRED,
    ERROR_QUERY_EXPIRED,
    ERROR_REPLY_CONTEXT_MISMATCH,
    MAX_CONFIRMATION_TTL_SECONDS,
    MAX_ENVELOPE_TTL_SECONDS,
    NONCE_WINDOW_SECONDS,
    PROTOCOL_VERSION,
    canonical_json_bytes,
    envelope_digest,
    opposite_direction,
    parse_canonical_json,
    validate_push_envelope,
)

DEFAULT_QUERY_GRACE_SECONDS = 86_400
PEER_STREAM_VERSION = 1

ERROR_PEER_MAIL_UNSUPPORTED = "PEER_MAIL_UNSUPPORTED"
ERROR_INVALID_PEER_CURSOR = "INVALID_PEER_CURSOR"
ERROR_REMOTE_MESSAGE_NOT_FOUND = "REMOTE_MESSAGE_NOT_FOUND"
REMOTE_MESSAGE_NOT_FOUND_MESSAGE = "Remote message reference is not found or not accessible."

_FORBIDDEN_NORMAL_TOOLS = frozenset({"hard_delete_agent", "hard_delete_project", "deregister_agent"})
_OPAQUE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{16,128}$")
_CURSOR_PREFIX = "pm1c."

REQUIRED_PEER_TABLES = frozenset(
    {
        "peer_mail_runtime_meta",
        "peer_links",
        "peer_retired_agent_blocks",
        "peer_inbound_grants",
        "peer_wake_approvals",
        "peer_used_nonces",
        "address_confirmations",
        "peer_issued_refs",
        "peer_remote_authors",
        "peer_ingest_receipts",
        "peer_remote_messages",
        "peer_remote_recipients",
        "peer_human_notifications",
        "peer_wake_queue",
        "peer_outbox",
    }
)

REQUIRED_PEER_TRIGGERS = frozenset(
    {
        "trg_peer_agents_retire_revoke",
        "trg_peer_agents_forbid_id_update",
        "trg_peer_agents_forbid_delete",
    }
)

_ADDITIVE_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS peer_mail_runtime_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS peer_links (
    peer_id TEXT NOT NULL,
    direction TEXT NOT NULL CHECK (direction IN ('a_to_b', 'b_to_a')),
    local_instance_id TEXT NOT NULL,
    remote_instance_id TEXT NOT NULL,
    remote_label TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('inbound', 'outbound')),
    auth_version INTEGER NOT NULL DEFAULT 1,
    current_key_id TEXT NOT NULL,
    current_key_hex TEXT NOT NULL,
    remote_principal TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('active', 'revoked')) DEFAULT 'active',
    expires_at INTEGER NOT NULL,
    revoked_at INTEGER,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    PRIMARY KEY (peer_id, direction)
);

CREATE INDEX IF NOT EXISTS idx_peer_links_label_role
    ON peer_links (remote_label, role, status);

CREATE TABLE IF NOT EXISTS peer_retired_agent_blocks (
    peer_id TEXT NOT NULL,
    agent_id INTEGER NOT NULL,
    retired_at INTEGER NOT NULL,
    PRIMARY KEY (peer_id, agent_id)
);

CREATE TABLE IF NOT EXISTS peer_inbound_grants (
    peer_id TEXT NOT NULL,
    direction TEXT NOT NULL,
    target_agent_id INTEGER NOT NULL,
    auth_version INTEGER NOT NULL,
    receive_status TEXT NOT NULL CHECK (receive_status IN ('approved', 'denied', 'revoked')),
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    PRIMARY KEY (peer_id, direction, target_agent_id),
    FOREIGN KEY (peer_id, direction) REFERENCES peer_links (peer_id, direction),
    FOREIGN KEY (target_agent_id) REFERENCES agents (id)
);

CREATE TABLE IF NOT EXISTS peer_wake_approvals (
    peer_id TEXT NOT NULL,
    direction TEXT NOT NULL,
    source_instance_id TEXT NOT NULL,
    source_agent_id TEXT NOT NULL,
    target_agent_id INTEGER NOT NULL,
    auth_version INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('approved', 'revoked')),
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    PRIMARY KEY (peer_id, direction, source_instance_id, source_agent_id, target_agent_id),
    FOREIGN KEY (peer_id, direction) REFERENCES peer_links (peer_id, direction),
    FOREIGN KEY (target_agent_id) REFERENCES agents (id)
);

CREATE TABLE IF NOT EXISTS peer_used_nonces (
    peer_id TEXT NOT NULL,
    direction TEXT NOT NULL,
    key_id TEXT NOT NULL,
    nonce TEXT NOT NULL,
    request_time INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    PRIMARY KEY (peer_id, direction, key_id, nonce)
);

CREATE INDEX IF NOT EXISTS idx_peer_used_nonces_expires
    ON peer_used_nonces (expires_at);

CREATE TABLE IF NOT EXISTS address_confirmations (
    confirmation_id TEXT PRIMARY KEY,
    peer_id TEXT NOT NULL,
    direction TEXT NOT NULL,
    auth_version INTEGER NOT NULL,
    source_instance_id TEXT NOT NULL,
    target_instance_id TEXT NOT NULL,
    source_agent_id TEXT NOT NULL,
    target_agent_id INTEGER NOT NULL,
    expected_target_name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind = 'to'),
    issued_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    FOREIGN KEY (peer_id, direction) REFERENCES peer_links (peer_id, direction),
    FOREIGN KEY (target_agent_id) REFERENCES agents (id)
);

CREATE INDEX IF NOT EXISTS idx_address_confirmations_pair
    ON address_confirmations (peer_id, direction, target_agent_id);

CREATE TABLE IF NOT EXISTS peer_issued_refs (
    ref_token TEXT PRIMARY KEY,
    ref_version INTEGER NOT NULL DEFAULT 1 CHECK (ref_version = 1),
    ref_kind TEXT NOT NULL CHECK (ref_kind IN ('recipient', 'message')),
    owner_agent_id INTEGER NOT NULL,
    peer_id TEXT,
    direction TEXT,
    remote_label TEXT,
    remote_instance_id TEXT,
    target_agent_id TEXT,
    target_name TEXT,
    confirmation_id TEXT,
    remote_message_id INTEGER,
    issued_at INTEGER NOT NULL,
    expires_at INTEGER,
    FOREIGN KEY (owner_agent_id) REFERENCES agents (id)
);

CREATE INDEX IF NOT EXISTS idx_peer_issued_refs_owner_kind
    ON peer_issued_refs (owner_agent_id, ref_kind);

CREATE UNIQUE INDEX IF NOT EXISTS idx_peer_issued_refs_msg_unique
    ON peer_issued_refs (owner_agent_id, remote_message_id)
    WHERE ref_kind = 'message';

CREATE TABLE IF NOT EXISTS peer_remote_authors (
    source_instance_id TEXT NOT NULL,
    source_agent_id TEXT NOT NULL,
    source_name TEXT NOT NULL,
    display_name_snapshot TEXT NOT NULL,
    first_seen_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    PRIMARY KEY (source_instance_id, source_agent_id)
);

CREATE TABLE IF NOT EXISTS peer_ingest_receipts (
    source_instance_id TEXT NOT NULL,
    remote_delivery_id TEXT NOT NULL,
    peer_id TEXT NOT NULL,
    direction TEXT NOT NULL,
    target_instance_id TEXT NOT NULL,
    target_agent_id INTEGER NOT NULL,
    remote_message_ref TEXT NOT NULL,
    envelope_digest TEXT NOT NULL,
    delivered_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    query_expires_at INTEGER NOT NULL,
    PRIMARY KEY (source_instance_id, remote_delivery_id)
);

CREATE TABLE IF NOT EXISTS peer_remote_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    peer_id TEXT NOT NULL,
    direction TEXT NOT NULL,
    source_instance_id TEXT NOT NULL,
    target_instance_id TEXT NOT NULL,
    remote_delivery_id TEXT NOT NULL,
    source_agent_id TEXT NOT NULL,
    source_name TEXT NOT NULL,
    target_agent_id INTEGER NOT NULL,
    target_name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'to',
    confirmation_id TEXT NOT NULL,
    origin_instance_id TEXT NOT NULL,
    origin_thread_id TEXT NOT NULL,
    reply_to_source_instance_id TEXT,
    reply_to_remote_delivery_id TEXT,
    subject TEXT NOT NULL,
    body_md TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    importance TEXT NOT NULL DEFAULT 'normal',
    ack_required INTEGER NOT NULL DEFAULT 0,
    topic TEXT,
    envelope_digest TEXT NOT NULL,
    ingested_at INTEGER NOT NULL,
    UNIQUE (source_instance_id, remote_delivery_id),
    FOREIGN KEY (target_agent_id) REFERENCES agents (id)
);

CREATE INDEX IF NOT EXISTS idx_peer_remote_messages_thread
    ON peer_remote_messages (origin_instance_id, origin_thread_id);

CREATE INDEX IF NOT EXISTS idx_peer_remote_messages_target
    ON peer_remote_messages (target_agent_id, id);

CREATE TABLE IF NOT EXISTS peer_remote_recipients (
    remote_message_id INTEGER NOT NULL,
    target_agent_id INTEGER NOT NULL,
    kind TEXT NOT NULL DEFAULT 'to',
    read_at INTEGER,
    ack_at INTEGER,
    PRIMARY KEY (remote_message_id, target_agent_id),
    FOREIGN KEY (remote_message_id) REFERENCES peer_remote_messages (id),
    FOREIGN KEY (target_agent_id) REFERENCES agents (id)
);

CREATE TABLE IF NOT EXISTS peer_human_notifications (
    notification_id TEXT PRIMARY KEY,
    remote_message_id INTEGER NOT NULL UNIQUE,
    peer_id TEXT NOT NULL,
    direction TEXT NOT NULL,
    source_instance_id TEXT NOT NULL,
    remote_delivery_id TEXT NOT NULL,
    target_agent_id INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'delivered', 'dismissed')) DEFAULT 'pending',
    payload_json TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    FOREIGN KEY (remote_message_id) REFERENCES peer_remote_messages (id),
    FOREIGN KEY (target_agent_id) REFERENCES agents (id)
);

CREATE INDEX IF NOT EXISTS idx_peer_human_notifications_target
    ON peer_human_notifications (target_agent_id, status, created_at);

CREATE TABLE IF NOT EXISTS peer_wake_queue (
    notification_id TEXT PRIMARY KEY,
    remote_message_id INTEGER NOT NULL UNIQUE,
    peer_id TEXT NOT NULL,
    direction TEXT NOT NULL,
    source_instance_id TEXT NOT NULL,
    source_agent_id TEXT NOT NULL,
    target_agent_id INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'in_flight', 'started', 'completed', 'cancelled', 'revoked')) DEFAULT 'pending',
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    FOREIGN KEY (notification_id) REFERENCES peer_human_notifications (notification_id),
    FOREIGN KEY (remote_message_id) REFERENCES peer_remote_messages (id),
    FOREIGN KEY (target_agent_id) REFERENCES agents (id)
);

CREATE INDEX IF NOT EXISTS idx_peer_wake_queue_target
    ON peer_wake_queue (target_agent_id, status, created_at);

CREATE TABLE IF NOT EXISTS peer_outbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    operation_kind TEXT NOT NULL CHECK (operation_kind IN ('send', 'reply')) DEFAULT 'send',
    request_uuid TEXT NOT NULL,
    request_args_digest TEXT NOT NULL,
    peer_id TEXT NOT NULL,
    direction TEXT NOT NULL,
    source_instance_id TEXT NOT NULL,
    target_instance_id TEXT NOT NULL,
    remote_delivery_id TEXT NOT NULL UNIQUE,
    source_agent_id INTEGER NOT NULL,
    source_name TEXT NOT NULL,
    target_agent_id TEXT NOT NULL,
    target_name TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'to',
    confirmation_id TEXT NOT NULL,
    origin_instance_id TEXT NOT NULL,
    origin_thread_id TEXT NOT NULL,
    reply_to_source_instance_id TEXT,
    reply_to_remote_delivery_id TEXT,
    subject TEXT NOT NULL,
    body_md TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    importance TEXT NOT NULL DEFAULT 'normal',
    ack_required INTEGER NOT NULL DEFAULT 0,
    topic TEXT,
    envelope_json TEXT NOT NULL,
    envelope_digest TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('Queued', 'Delivery unknown', 'Delivered', 'Failed', 'Expired')) DEFAULT 'Queued',
    attempt_count INTEGER NOT NULL DEFAULT 0,
    first_attempt_at INTEGER,
    last_attempt_at INTEGER,
    delivered_at INTEGER,
    receipt_json TEXT,
    terminal_reason TEXT,
    updated_at INTEGER NOT NULL,
    UNIQUE (source_agent_id, request_uuid),
    FOREIGN KEY (source_agent_id) REFERENCES agents (id)
);

CREATE INDEX IF NOT EXISTS idx_peer_outbox_thread
    ON peer_outbox (origin_instance_id, origin_thread_id);

CREATE INDEX IF NOT EXISTS idx_peer_outbox_delivery
    ON peer_outbox (source_instance_id, remote_delivery_id);

CREATE TRIGGER IF NOT EXISTS trg_peer_agents_retire_revoke
AFTER UPDATE OF retired_at ON agents
WHEN NEW.retired_at IS NOT NULL
BEGIN
    INSERT OR IGNORE INTO peer_retired_agent_blocks (peer_id, agent_id, retired_at)
    SELECT DISTINCT peer_id, NEW.id, CAST(strftime('%s', 'now') AS INTEGER)
      FROM peer_links;

    UPDATE peer_inbound_grants
       SET receive_status = 'revoked',
           updated_at = CAST(strftime('%s', 'now') AS INTEGER)
     WHERE target_agent_id = NEW.id
       AND receive_status != 'revoked';

    UPDATE peer_wake_approvals
       SET status = 'revoked',
           updated_at = CAST(strftime('%s', 'now') AS INTEGER)
     WHERE target_agent_id = NEW.id
       AND status != 'revoked';

    UPDATE peer_wake_queue
       SET status = 'revoked',
           updated_at = CAST(strftime('%s', 'now') AS INTEGER)
     WHERE target_agent_id = NEW.id
       AND status = 'pending';

    UPDATE peer_outbox
       SET status = 'Failed',
           terminal_reason = 'AGENT_RETIRED',
           updated_at = CAST(strftime('%s', 'now') AS INTEGER)
     WHERE source_agent_id = NEW.id
       AND status = 'Queued'
       AND attempt_count = 0
       AND first_attempt_at IS NULL;
END;

CREATE TRIGGER IF NOT EXISTS trg_peer_agents_forbid_id_update
BEFORE UPDATE OF id ON agents
WHEN NEW.id != OLD.id
BEGIN
    SELECT RAISE(ABORT, 'agents.id is immutable under peer_mail_v1');
END;

CREATE TRIGGER IF NOT EXISTS trg_peer_agents_forbid_delete
BEFORE DELETE ON agents
BEGIN
    SELECT RAISE(ABORT, 'physical deletion of agents rows is forbidden under peer_mail_v1');
END;
"""

_AUTOINCREMENT_RE = re.compile(r"\bPRIMARY\s+KEY\s+AUTOINCREMENT\b", re.IGNORECASE)
_UNIQUE_PROJECT_NAME_RE = re.compile(
    r"\bUNIQUE\s*\(\s*[\"`\[]?project_id[\"`\]]?\s*,\s*[\"`\[]?name[\"`\]]?\s*\)",
    re.IGNORECASE,
)


class PeerMailStoreError(RuntimeError):
    """Domain error raised by the peer mail store with HTTP-compatible status and wire code."""

    def __init__(self, code: str, message: str, *, status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


class PreflightError(PeerMailStoreError):
    """Raised when an instance DB fails peer-mail v1 enablement prerequisites."""

    def __init__(self, message: str) -> None:
        super().__init__("PREFLIGHT_FAILED", message, status=412)


def validate_opaque_ref_object(value: Any, *, field: str = "ref") -> dict[str, Any]:
    """Validate an opaque versioned reference object {'v': 1, 'ref': '<opaque>'}."""
    if not isinstance(value, Mapping):
        raise PeerMailStoreError(
            ERROR_INVALID_REQUEST,
            f"{field} must be an object of shape {{'v': 1, 'ref': '<opaque>'}}",
            status=400,
        )
    if set(value.keys()) != {"v", "ref"}:
        raise PeerMailStoreError(
            ERROR_INVALID_REQUEST,
            f"{field} must contain exactly keys 'v' and 'ref'",
            status=400,
        )
    if type(value["v"]) is not int or value["v"] != PROTOCOL_VERSION:
        raise PeerMailStoreError(
            ERROR_INVALID_REQUEST,
            f"{field}.v must be integer {PROTOCOL_VERSION}",
            status=400,
        )
    token = value["ref"]
    if not isinstance(token, str) or _OPAQUE_TOKEN_RE.fullmatch(token) is None:
        raise PeerMailStoreError(
            ERROR_INVALID_REQUEST,
            f"{field}.ref must be a valid opaque reference token",
            status=400,
        )
    return {"v": PROTOCOL_VERSION, "ref": token}


def validate_request_uuid(value: Any) -> str:
    """Validate that request_uuid is a required, canonical standard UUID string."""
    if not isinstance(value, str) or not value:
        raise PeerMailStoreError(
            ERROR_INVALID_REQUEST,
            "request_uuid is required and must be a valid UUID string",
            status=400,
        )
    try:
        parsed = uuid.UUID(value)
    except (ValueError, AttributeError) as exc:
        raise PeerMailStoreError(
            ERROR_INVALID_REQUEST,
            "request_uuid must be a valid standard UUID string",
            status=400,
        ) from exc
    if str(parsed) != value.lower():
        raise PeerMailStoreError(
            ERROR_INVALID_REQUEST,
            "request_uuid must use canonical hyphenated UUID format",
            status=400,
        )
    return str(parsed)


def compute_send_request_args_digest(
    *,
    to: list[str] | None,
    peer_recipient_ref: Mapping[str, Any] | None,
    subject: str,
    body_md: str,
    importance: str,
    ack_required: bool,
    topic: str | None,
) -> str:
    """Compute canonical JSON SHA-256 digest of raw remote send_message arguments."""
    clean_ref = (
        {"v": int(peer_recipient_ref["v"]), "ref": str(peer_recipient_ref["ref"])}
        if peer_recipient_ref is not None
        else None
    )
    payload = {
        "operation_kind": "send",
        "to": list(to) if to is not None else None,
        "peer_recipient_ref": clean_ref,
        "subject": subject,
        "body_md": body_md,
        "importance": importance,
        "ack_required": bool(ack_required),
        "topic": topic,
    }
    return hashlib.sha256(canonical_json_bytes(payload)).hexdigest()


def compute_reply_request_args_digest(
    *,
    peer_message_ref: Mapping[str, Any],
    body_md: str,
    to: list[str] | None = None,
    subject_prefix: str = "Re:",
) -> str:
    """Compute canonical JSON SHA-256 digest of raw remote reply_message arguments."""
    clean_ref = {"v": int(peer_message_ref["v"]), "ref": str(peer_message_ref["ref"])}
    payload = {
        "operation_kind": "reply",
        "peer_message_ref": clean_ref,
        "body_md": body_md,
        "to": list(to) if to is not None else None,
        "subject_prefix": subject_prefix,
    }
    return hashlib.sha256(canonical_json_bytes(payload)).hexdigest()


@dataclass(frozen=True, slots=True)
class AuthenticatedPeerContext:
    peer_id: str
    direction: str
    source_instance_id: str
    target_instance_id: str
    key_id: str
    auth_version: int
    remote_principal: str
    request_time: int
    nonce: str


@dataclass(frozen=True, slots=True)
class PreflightReport:
    ok: bool
    local_scope_mode: str
    remote_scope_mode: str | None
    agents_autoincrement: bool
    agents_unique_project_name: bool
    foreign_keys_ok: bool
    constraints_preserved: bool
    views_preserved: bool
    triggers_preserved: bool
    sequence_ceiling_ok: bool
    monotonic_id_verified: bool
    retired_insert_rejected: bool
    unretire_preserves_id: bool
    retired_old_pair_blocked: bool
    normal_entrypoint_guards_ok: bool


def _connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=30.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


def _agents_ddl(conn: sqlite3.Connection) -> str:
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='agents'"
    ).fetchone()
    if row is None or not row["sql"]:
        raise PreflightError("agents table does not exist in target SQLite database")
    return str(row["sql"])


def _has_agents_unique_project_name(conn: sqlite3.Connection, ddl: str) -> bool:
    if _UNIQUE_PROJECT_NAME_RE.search(ddl):
        return True
    for idx in conn.execute("PRAGMA index_list('agents')").fetchall():
        if not idx["unique"]:
            continue
        cols = [
            col["name"]
            for col in conn.execute(f"PRAGMA index_info('{idx['name']}')").fetchall()
        ]
        if cols == ["project_id", "name"]:
            return True
    return False


def _read_scope_mode(conn: sqlite3.Connection) -> str:
    has_meta = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='namespace_metadata'"
    ).fetchone()
    if has_meta is None:
        return "project"
    row = conn.execute(
        "SELECT value FROM namespace_metadata WHERE key='scope_mode'"
    ).fetchone()
    if row is None or not row["value"]:
        return "project"
    return str(row["value"])


def _read_sqlite_sequence_for(conn: sqlite3.Connection, table_name: str) -> int:
    has_seq = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sqlite_sequence'"
    ).fetchone()
    if has_seq is None:
        return 0
    row = conn.execute(
        "SELECT seq FROM sqlite_sequence WHERE name = ?",
        (table_name,),
    ).fetchone()
    return int(row["seq"]) if row is not None and row["seq"] is not None else 0


def _extract_check_clauses(ddl: str) -> list[str]:
    """Extract normalized CHECK(...) clauses from a table DDL for before/after verification."""
    checks: list[str] = []
    idx = 0
    upper = ddl.upper()
    while True:
        pos = upper.find("CHECK", idx)
        if pos == -1:
            break
        paren = ddl.find("(", pos + 5)
        if paren == -1:
            break
        depth = 0
        end = paren
        while end < len(ddl):
            ch = ddl[end]
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    checks.append(" ".join(ddl[pos : end + 1].split()))
                    break
            end += 1
        idx = end + 1
    return sorted(checks)


def _snapshot_db_for_agents_rebuild(conn: sqlite3.Connection) -> dict[str, Any]:
    ddl = _agents_ddl(conn)
    indexes = sorted(
        (
            str(row["name"]),
            bool(row["unique"]),
            tuple(
                str(col["name"])
                for col in conn.execute(f"PRAGMA index_info('{row['name']}')").fetchall()
            ),
        )
        for row in conn.execute("PRAGMA index_list('agents')").fetchall()
        if not str(row["name"]).startswith("sqlite_autoindex_")
    )
    unique_col_sets = sorted(
        tuple(
            str(col["name"])
            for col in conn.execute(f"PRAGMA index_info('{row['name']}')").fetchall()
        )
        for row in conn.execute("PRAGMA index_list('agents')").fetchall()
        if row["unique"]
    )
    fks = sorted(
        (str(fk["table"]), str(fk["from"]), str(fk["to"]))
        for fk in conn.execute("PRAGMA foreign_key_list('agents')").fetchall()
    )
    views = sorted(
        (str(v["name"]), str(v["sql"]))
        for v in conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='view' AND sql IS NOT NULL"
        ).fetchall()
    )
    triggers = sorted(
        (str(t["name"]), str(t["tbl_name"]), str(t["sql"]))
        for t in conn.execute(
            "SELECT name, tbl_name, sql FROM sqlite_master WHERE type='trigger' AND sql IS NOT NULL"
        ).fetchall()
    )
    agent_rows = [
        (int(r["id"]), int(r["project_id"]), str(r["name"]))
        for r in conn.execute("SELECT id, project_id, name FROM agents ORDER BY id ASC").fetchall()
    ]
    # Capture referencing rows from every table holding a FK to agents
    ref_counts: dict[str, list[tuple[Any, ...]]] = {}
    all_tables = [
        str(r["name"])
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    ]
    for tbl in sorted(all_tables):
        if tbl == "agents":
            continue
        tbl_fks = conn.execute(f'PRAGMA foreign_key_list("{tbl}")').fetchall()
        agent_cols = [str(fk["from"]) for fk in tbl_fks if str(fk["table"]).lower() == "agents"]
        for col in sorted(agent_cols):
            rows = conn.execute(
                f'SELECT "{col}", COUNT(*) FROM "{tbl}" GROUP BY "{col}" ORDER BY "{col}"'
            ).fetchall()
            ref_counts[f"{tbl}.{col}"] = [(r[0], int(r[1])) for r in rows]

    max_id = max((r[0] for r in agent_rows), default=0)
    existing_seq = _read_sqlite_sequence_for(conn, "agents")
    return {
        "indexes": indexes,
        "unique_col_sets": unique_col_sets,
        "fks": fks,
        "checks": _extract_check_clauses(ddl),
        "views": views,
        "triggers": triggers,
        "agent_rows": agent_rows,
        "ref_counts": ref_counts,
        "max_id": max_id,
        "existing_seq": existing_seq,
    }


def _rewrite_agents_ddl_for_autoincrement(ddl: str) -> str:
    """Rewrite existing agents CREATE TABLE DDL verbatim into agents__peer_prep with INTEGER PRIMARY KEY AUTOINCREMENT."""
    rewritten, count = re.subn(
        r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[\"`\[]?agents[\"`\]]?",
        'CREATE TABLE "agents__peer_prep"',
        ddl,
        count=1,
        flags=re.IGNORECASE,
    )
    if count != 1:
        raise PreflightError("failed to parse CREATE TABLE agents statement")

    if _AUTOINCREMENT_RE.search(rewritten):
        return rewritten

    # Case 1: Inline `id INTEGER [NOT NULL] PRIMARY KEY`
    inline_pk = re.compile(
        r'(\b["`\[]?id["`\]]?\s+INTEGER\b[^,)]*?\bPRIMARY\s+KEY\b)(?!\s+AUTOINCREMENT)',
        re.IGNORECASE,
    )
    if inline_pk.search(rewritten):
        return inline_pk.sub(r"\1 AUTOINCREMENT", rewritten, count=1)

    # Case 2: Table-level `PRIMARY KEY (id)` (SQLModel / SQLAlchemy default)
    table_pk = re.compile(
        r",\s*(?:CONSTRAINT\s+[\"`\[]?\w+[\"`\]]?\s+)?PRIMARY\s+KEY\s*\(\s*[\"`\[]?id[\"`\]]?\s*\)",
        re.IGNORECASE,
    )
    if table_pk.search(rewritten):
        without_table_pk = table_pk.sub("", rewritten, count=1)
        id_col = re.compile(
            r'(\b["`\[]?id["`\]]?\s+INTEGER(?:\s+NOT\s+NULL)?)',
            re.IGNORECASE,
        )
        upgraded, col_count = id_col.subn(r"\1 PRIMARY KEY AUTOINCREMENT", without_table_pk, count=1)
        if col_count == 1:
            return upgraded

    raise PreflightError("unable to safely rewrite agents DDL to INTEGER PRIMARY KEY AUTOINCREMENT")


def _upgrade_agents_to_autoincrement(conn: sqlite3.Connection) -> tuple[bool, dict[str, Any]]:
    """Rebuild agents on a working copy preserving all views, triggers, CHECK/UNIQUE/FK constraints, and verifying pre-commit."""
    before = _snapshot_db_for_agents_rebuild(conn)
    ddl = _agents_ddl(conn)
    if _AUTOINCREMENT_RE.search(ddl):
        if not _has_agents_unique_project_name(conn, ddl):
            raise PreflightError("agents table is missing UNIQUE(project_id, name)")
        return False, before

    columns = conn.execute("PRAGMA table_info('agents')").fetchall()
    if not columns:
        raise PreflightError("agents table has no columns")
    col_names = [str(col["name"]) for col in columns]
    quoted_cols = ", ".join(f'"{name}"' for name in col_names)
    create_sql = _rewrite_agents_ddl_for_autoincrement(ddl)

    agent_indexes = conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE type='index' AND tbl_name='agents' AND sql IS NOT NULL ORDER BY rowid ASC"
    ).fetchall()
    all_views = conn.execute(
        "SELECT name, sql FROM sqlite_master WHERE type='view' AND sql IS NOT NULL ORDER BY rowid ASC"
    ).fetchall()
    all_triggers = conn.execute(
        "SELECT name, tbl_name, sql FROM sqlite_master WHERE type='trigger' AND sql IS NOT NULL ORDER BY rowid ASC"
    ).fetchall()

    target_seq_floor = max(before["max_id"], before["existing_seq"])

    conn.execute("PRAGMA foreign_keys = OFF")
    conn.execute("BEGIN IMMEDIATE")
    try:
        # 1. Drop all triggers (including other-table triggers and view INSTEAD OF triggers) in reverse order.
        for trg in reversed(all_triggers):
            escaped = str(trg["name"]).replace('"', '""')
            conn.execute(f'DROP TRIGGER IF EXISTS "{escaped}"')
        # 2. Drop all views in reverse order.
        for view in reversed(all_views):
            escaped = str(view["name"]).replace('"', '""')
            conn.execute(f'DROP VIEW IF EXISTS "{escaped}"')

        # 3. Create working table with verbatim constraints + AUTOINCREMENT, copy all rows.
        conn.execute(create_sql)
        conn.execute(
            f'INSERT INTO "agents__peer_prep" ({quoted_cols}) SELECT {quoted_cols} FROM "agents"'
        )
        copied_max_id = int(
            conn.execute('SELECT COALESCE(MAX(id), 0) FROM "agents__peer_prep"').fetchone()[0]
        )

        # 4. Drop old agents directly (never rename old table first), then rename working table to agents.
        conn.execute('DROP TABLE "agents"')
        conn.execute('ALTER TABLE "agents__peer_prep" RENAME TO "agents"')

        # 5. Restore indexes, views, and all triggers (other tables + view INSTEAD OF triggers included).
        for idx in agent_indexes:
            conn.execute(str(idx["sql"]))
        for view in all_views:
            conn.execute(str(view["sql"]))
        for trg in all_triggers:
            conn.execute(str(trg["sql"]))

        # 6. Guarantee sqlite_sequence >= max(copied_max_id, existing_seq).
        final_seq = max(copied_max_id, target_seq_floor)
        conn.execute("DELETE FROM sqlite_sequence WHERE name = 'agents__peer_prep'")
        seq_row = conn.execute("SELECT seq FROM sqlite_sequence WHERE name='agents'").fetchone()
        if seq_row is None:
            conn.execute("INSERT INTO sqlite_sequence (name, seq) VALUES ('agents', ?)", (final_seq,))
        elif int(seq_row["seq"]) < final_seq:
            conn.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = 'agents'", (final_seq,))

        # 7. MANDATORY PRE-COMMIT COMPARISON & INTEGRITY VERIFICATION inside the same transaction!
        after = _snapshot_db_for_agents_rebuild(conn)
        if after["agent_rows"] != before["agent_rows"]:
            raise PreflightError("agents IDs/rows mismatch before commit during rebuild")
        if after["ref_counts"] != before["ref_counts"]:
            raise PreflightError("referencing foreign-key counts mismatch before commit during rebuild")
        if after["indexes"] != before["indexes"]:
            raise PreflightError("agents indexes mismatch before commit during rebuild")
        if after["fks"] != before["fks"]:
            raise PreflightError("agents foreign keys mismatch before commit during rebuild")
        if after["checks"] != before["checks"]:
            raise PreflightError("agents CHECK constraints mismatch before commit during rebuild")
        for uq in before["unique_col_sets"]:
            if uq not in after["unique_col_sets"]:
                raise PreflightError(f"agents unique constraint lost before commit: {uq}")
        if after["views"] != before["views"]:
            raise PreflightError("views mismatch before commit during rebuild")
        if after["triggers"] != before["triggers"]:
            raise PreflightError("triggers mismatch before commit during rebuild")
        for view_name, _ in after["views"]:
            escaped = view_name.replace('"', '""')
            conn.execute(f'SELECT * FROM "{escaped}" LIMIT 0').fetchall()
        if after["existing_seq"] < final_seq:
            raise PreflightError("sqlite_sequence ceiling below required floor before commit")
        fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
        if fk_errors:
            raise PreflightError(f"foreign_key_check failed before commit ({len(fk_errors)} violation(s))")
        integrity = conn.execute("PRAGMA integrity_check").fetchone()
        if integrity is None or integrity[0] != "ok":
            raise PreflightError("integrity_check failed before commit")

        conn.execute("COMMIT")
    except Exception:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        conn.execute("PRAGMA foreign_keys = ON")

    return True, before


def ensure_peer_mail_schema(conn: sqlite3.Connection) -> None:
    """Create all additive peer-mail tables, runtime metadata, and guard triggers."""
    conn.executescript(_ADDITIVE_SCHEMA_SQL)
    conn.execute(
        "INSERT OR IGNORE INTO peer_mail_runtime_meta (key, value) VALUES ('cursor_secret_hex', ?)",
        (secrets.token_hex(32),),
    )
    conn.execute(
        "INSERT OR IGNORE INTO peer_mail_runtime_meta (key, value) VALUES ('peer_stream_version', ?)",
        (str(PEER_STREAM_VERSION),),
    )


def resolve_sqlite_db_path(database_url: str) -> Path:
    """Resolve a SQLite database URL or path to its canonical real path."""
    raw = str(database_url or "").strip()
    if not raw:
        raise PreflightError("normal Mail database URL is empty")
    if "://" in raw:
        scheme, rest = raw.split("://", 1)
        if not scheme.lower().startswith("sqlite"):
            raise PreflightError(f"unsupported non-SQLite normal Mail database URL scheme: {scheme!r}")
        if rest.startswith("/"):
            path_part = rest[1:]
        else:
            path_part = rest
        path_part = path_part.split("?", 1)[0]
    else:
        path_part = raw
    if not path_part or path_part == ":memory:":
        raise PreflightError(f"cannot bind Peer-Mail storage to non-file SQLite database: {database_url!r}")
    return Path(os.path.realpath(str(Path(path_part).expanduser())))


def verify_peer_mail_db_binding(
    normal_database_url: str,
    peer_store: "PeerMailStore",
    *,
    normal_instance_id: str | None = None,
) -> None:
    """Fail closed unless PeerMailStore uses the exact same canonical SQLite file and server instance_id as normal Mail."""
    normal_path = resolve_sqlite_db_path(normal_database_url)
    peer_path = Path(os.path.realpath(str(peer_store.db_path.expanduser())))
    if normal_path != peer_path:
        raise PreflightError(
            f"Peer-Mail storage DB ({peer_path}) does not match normal Mail DB ({normal_path}); "
            "MCP authentication and Peer-Mail storage MUST share the exact same database."
        )

    expected_inst = normal_instance_id
    if expected_inst is None:
        with closing(_connect(normal_path)) as conn:
            has_inst = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='mail_instances'"
            ).fetchone()
            if has_inst is not None:
                row = conn.execute("SELECT instance_id FROM mail_instances WHERE id = 1").fetchone()
                if row is not None and row["instance_id"]:
                    expected_inst = str(row["instance_id"])
    if not expected_inst:
        raise PreflightError(
            "normal Mail server mail_instances.instance_id is missing; cannot bind Peer-Mail instance identity"
        )
    peer_inst = peer_store.local_instance_id()
    if peer_inst != expected_inst:
        raise PreflightError(
            f"Peer-Mail local_instance_id ({peer_inst!r}) does not match normal Mail server "
            f"instance_id ({expected_inst!r})"
        )


def _check_normal_write_entrypoint_rejects_explicit_id() -> bool:
    """Verify normal published MCP tools disallow physical delete and reject explicit new 'id' on register_agent."""
    if _FORBIDDEN_NORMAL_TOOLS & PUBLISHED_TOOLS:
        return False
    import inspect
    from . import app as _mail_app

    mcp = _mail_app.build_mcp_server()
    manager = getattr(mcp, "_tool_manager", None)
    tools = getattr(manager, "_tools", None)
    if not isinstance(tools, dict) or "register_agent" not in tools:
        return False
    reg_params = tools["register_agent"].parameters
    if not isinstance(reg_params, dict):
        return False
    props = reg_params.get("properties", {})
    if "id" in props or "agent_id" in props:
        return False
    if reg_params.get("additionalProperties", False) is not False:
        return False
    return "def register_agent(" in inspect.getsource(_mail_app.build_mcp_server)


def _run_preflight_probe_on_copy(db_path: Path) -> tuple[bool, bool, bool, bool, bool, bool]:
    """Run real behavioral verification probes on an isolated DB copy."""
    with tempfile.TemporaryDirectory(prefix="peer-mail-preflight-") as tmpdir:
        probe_path = Path(tmpdir) / "probe.sqlite3"
        with closing(_connect(db_path)) as src, closing(_connect(probe_path)) as dst:
            src.backup(dst)
        with closing(_connect(probe_path)) as conn:
            ensure_peer_mail_schema(conn)
            max_before = int(conn.execute("SELECT COALESCE(MAX(id), 0) FROM agents").fetchone()[0])
            seq_before = _read_sqlite_sequence_for(conn, "agents")
            sequence_ceiling_ok = (seq_before >= max_before) if max_before > 0 else True

            proj = conn.execute("SELECT id FROM projects ORDER BY id ASC LIMIT 1").fetchone()
            if proj is None:
                conn.execute(
                    "INSERT INTO projects (slug, human_key, created_at) VALUES (?, ?, ?)",
                    ("preflight-probe", "/__preflight_probe__", "2026-01-01 00:00:00"),
                )
                project_id = int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])
            else:
                project_id = int(proj["id"])

            columns = {row["name"] for row in conn.execute("PRAGMA table_info('agents')").fetchall()}

            def _insert_agent(agent_name: str, *, retired_at: str | None = None) -> int:
                now_iso = "2026-01-01 00:00:00"
                base_vals: dict[str, Any] = {
                    "project_id": project_id,
                    "name": agent_name,
                    "program": "probe",
                    "model": "probe",
                    "task_description": "",
                    "inception_ts": now_iso,
                    "last_active_ts": now_iso,
                    "attachments_policy": "auto",
                    "contact_policy": "open",
                    "credential_generation": 0,
                    "retired_at": retired_at,
                }
                present = {k: v for k, v in base_vals.items() if k in columns}
                cols_sql = ", ".join(f'"{k}"' for k in present)
                ph_sql = ", ".join("?" for _ in present)
                cur = conn.execute(
                    f"INSERT INTO agents ({cols_sql}) VALUES ({ph_sql})",
                    tuple(present.values()),
                )
                return int(cur.lastrowid)

            # 1. Distinct-name allocation strictly monotonic > max(max_before, seq_before)
            probe_a = f"ProbeA_{secrets.token_hex(4)}"
            probe_b = f"ProbeB_{secrets.token_hex(4)}"
            id_a = _insert_agent(probe_a)
            id_b = _insert_agent(probe_b)
            seq_after_b = _read_sqlite_sequence_for(conn, "agents")
            monotonic_ok = id_a > max(max_before, seq_before) and id_b > id_a and seq_after_b >= id_b

            # 2. Retire probe_b, then verify same-name INSERT rejected by UNIQUE(project_id, name)
            conn.execute("UPDATE agents SET retired_at = '2026-01-02 00:00:00' WHERE id = ?", (id_b,))
            retired_insert_rejected = False
            try:
                _insert_agent(probe_b)
            except sqlite3.IntegrityError:
                retired_insert_rejected = True

            # 3. Verify real write-entrypoint / DB guards on isolated copy:
            #    (a) normal entrypoint rejects explicit id (checked via published schema + boundary)
            #    (b) UPDATE agents SET id = ... is rejected
            #    (c) physical DELETE of retired agent row is rejected
            #    (d) DELETE of parent project row is rejected (no cascade delete)
            id_update_rejected = False
            try:
                conn.execute("UPDATE agents SET id = ? WHERE id = ?", (id_b + 5000, id_b))
            except sqlite3.IntegrityError:
                id_update_rejected = True

            retired_delete_rejected = False
            try:
                conn.execute("DELETE FROM agents WHERE id = ?", (id_b,))
            except sqlite3.IntegrityError:
                retired_delete_rejected = True

            parent_delete_rejected = False
            try:
                conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))
            except sqlite3.IntegrityError:
                parent_delete_rejected = True

            write_guards_ok = (
                _check_normal_write_entrypoint_rejects_explicit_id()
                and id_update_rejected
                and retired_delete_rejected
                and parent_delete_rejected
            )

            # 4. Explicit unretire preserves exact ID
            conn.execute("UPDATE agents SET retired_at = NULL WHERE id = ?", (id_b,))
            restored = conn.execute(
                "SELECT id, retired_at FROM agents WHERE project_id = ? AND name = ?",
                (project_id, probe_b),
            ).fetchone()
            unretire_preserves_id = (
                restored is not None
                and int(restored["id"]) == id_b
                and restored["retired_at"] is None
            )

            # 5. Permanent old-pair block on retire + unretire
            now_s = 1_765_000_000
            peer_id = f"probe-peer-{secrets.token_hex(4)}"
            conn.execute(
                """
                INSERT INTO peer_links (
                    peer_id, direction, local_instance_id, remote_instance_id, remote_label,
                    role, auth_version, current_key_id, current_key_hex, remote_principal,
                    status, expires_at, created_at, updated_at
                ) VALUES (?, 'a_to_b', 'local-inst', 'remote-inst', 'peer-r', 'inbound', 1, 'K', '00', 'peer-r', 'active', ?, ?, ?)
                """,
                (peer_id, now_s + 3600, now_s, now_s),
            )
            conn.execute(
                """
                INSERT INTO peer_inbound_grants (
                    peer_id, direction, target_agent_id, auth_version,
                    receive_status, created_at, updated_at
                ) VALUES (?, 'a_to_b', ?, 1, 'approved', ?, ?)
                """,
                (peer_id, id_b, now_s, now_s),
            )
            conn.execute(
                """
                INSERT INTO peer_outbox (
                    operation_kind, request_uuid, request_args_digest, peer_id, direction, source_instance_id, target_instance_id,
                    remote_delivery_id, source_agent_id, source_name, target_agent_id, target_name,
                    kind, confirmation_id, origin_instance_id, origin_thread_id,
                    subject, body_md, created_at, expires_at, importance, ack_required,
                    envelope_json, envelope_digest, status, attempt_count, updated_at
                ) VALUES ('send', ?, ?, ?, 'b_to_a', 'local-inst', 'remote-inst', ?, ?, ?, '9', 'Remote', 'to', 'c1', 'local-inst', 't1',
                          's', 'b', ?, ?, 'normal', 0, '{}', ?, 'Queued', 0, ?)
                """,
                (
                    str(uuid.uuid4()),
                    "1" * 64,
                    peer_id,
                    str(uuid.uuid4()),
                    id_b,
                    probe_b,
                    now_s,
                    now_s + 3600,
                    "0" * 64,
                    now_s,
                ),
            )
            conn.execute("UPDATE agents SET retired_at = '2026-01-03 00:00:00' WHERE id = ?", (id_b,))
            conn.execute("UPDATE agents SET retired_at = NULL WHERE id = ?", (id_b,))
            grant_row = conn.execute(
                "SELECT receive_status FROM peer_inbound_grants WHERE peer_id = ? AND target_agent_id = ?",
                (peer_id, id_b),
            ).fetchone()
            outbox_row = conn.execute(
                "SELECT status, terminal_reason FROM peer_outbox WHERE peer_id = ? AND source_agent_id = ?",
                (peer_id, id_b),
            ).fetchone()
            block_row = conn.execute(
                "SELECT 1 FROM peer_retired_agent_blocks WHERE peer_id = ? AND agent_id = ?",
                (peer_id, id_b),
            ).fetchone()
            old_pair_blocked = (
                grant_row is not None
                and grant_row["receive_status"] == "revoked"
                and outbox_row is not None
                and outbox_row["status"] == "Failed"
                and outbox_row["terminal_reason"] == "AGENT_RETIRED"
                and block_row is not None
            )
            return (
                sequence_ceiling_ok,
                monotonic_ok,
                retired_insert_rejected,
                unretire_preserves_id,
                old_pair_blocked,
                write_guards_ok,
            )


def verify_peer_mail_runtime_gate(
    db_path: str | Path,
    *,
    remote_scope_mode: str | None = None,
    require_remote_scope: bool = False,
) -> None:
    """Runtime enablement gate verifying instance scope, AUTOINCREMENT, UNIQUE, FK, AND all additive peer tables/triggers."""
    path = Path(db_path)
    if not path.is_file():
        raise PreflightError(f"database file does not exist: {path}")
    with closing(_connect(path)) as conn:
        local_scope_mode = _read_scope_mode(conn)
        if local_scope_mode != "instance":
            raise PreflightError(
                "Peer-Mail v1 requires instance scope on both endpoints "
                f"(local scope_mode={local_scope_mode!r}). "
                "Verify health_check.scope_mode == 'instance' on both local and remote Mail servers "
                "before enabling peer-mail."
            )
        if require_remote_scope and remote_scope_mode != "instance":
            raise PreflightError(
                "Peer-Mail v1 requires explicit remote_scope_mode='instance' on both endpoints "
                f"(remote scope_mode={remote_scope_mode!r}). "
                "Verify health_check.scope_mode == 'instance' on both local and remote Mail servers "
                "before registering a peer link."
            )
        if remote_scope_mode is not None and remote_scope_mode != "instance":
            raise PreflightError(
                "Peer-Mail v1 requires instance scope on both endpoints "
                f"(remote scope_mode={remote_scope_mode!r}). "
                "Verify health_check.scope_mode == 'instance' on both local and remote Mail servers "
                "before enabling peer-mail."
            )
        project_count = int(conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0])
        if project_count > 1:
            raise PreflightError(
                "Peer-Mail v1 instance scope requires at most one canonical project row; "
                "verify health_check.scope_mode == 'instance'."
            )
        ddl = _agents_ddl(conn)
        if not _AUTOINCREMENT_RE.search(ddl):
            raise PreflightError(
                "agents table must use INTEGER PRIMARY KEY AUTOINCREMENT before enabling peer-mail v1; "
                "run prepare_isolated_peer_mail_db first."
            )
        if not _has_agents_unique_project_name(conn, ddl):
            raise PreflightError("agents table must enforce UNIQUE(project_id, name)")

        # Verify all additive peer-mail tables AND guard triggers actually exist!
        existing_tables = {
            str(r["name"])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        missing_tables = sorted(REQUIRED_PEER_TABLES - existing_tables)
        if missing_tables:
            raise PreflightError(
                f"Peer-Mail v1 additive tables are not prepared (missing={missing_tables}); "
                "run prepare_isolated_peer_mail_db first."
            )
        existing_triggers = {
            str(r["name"])
            for r in conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall()
        }
        missing_triggers = sorted(REQUIRED_PEER_TRIGGERS - existing_triggers)
        if missing_triggers:
            raise PreflightError(
                f"Peer-Mail v1 guard triggers are not prepared (missing={missing_triggers}); "
                "run prepare_isolated_peer_mail_db first."
            )
        fk_errors = conn.execute("PRAGMA foreign_key_check").fetchall()
        if fk_errors:
            raise PreflightError(f"database foreign_key_check failed ({len(fk_errors)} violation(s))")


def verify_peer_mail_preflight(
    db_path: str | Path,
    *,
    remote_scope_mode: str | None = None,
) -> PreflightReport:
    """Verify all mandatory prerequisites and behavioral probes before enabling peer-mail v1."""
    path = Path(db_path)
    verify_peer_mail_runtime_gate(path, remote_scope_mode=remote_scope_mode)

    with closing(_connect(path)) as conn:
        for view in conn.execute("SELECT name FROM sqlite_master WHERE type='view'").fetchall():
            escaped = str(view["name"]).replace('"', '""')
            conn.execute(f'SELECT * FROM "{escaped}" LIMIT 0').fetchall()

    (
        seq_ok,
        monotonic_ok,
        retired_rejected,
        unretire_ok,
        old_pair_blocked,
        guards_ok,
    ) = _run_preflight_probe_on_copy(path)
    if not (guards_ok and seq_ok and monotonic_ok and retired_rejected and unretire_ok and old_pair_blocked):
        raise PreflightError(
            "peer-mail preflight behavior check failed "
            f"(guards={guards_ok}, seq={seq_ok}, monotonic={monotonic_ok}, "
            f"retired_rejected={retired_rejected}, unretire_preserves_id={unretire_ok}, "
            f"old_pair_blocked={old_pair_blocked})"
        )
    return PreflightReport(
        ok=True,
        local_scope_mode="instance",
        remote_scope_mode=remote_scope_mode,
        agents_autoincrement=True,
        agents_unique_project_name=True,
        foreign_keys_ok=True,
        constraints_preserved=True,
        views_preserved=True,
        triggers_preserved=True,
        sequence_ceiling_ok=seq_ok,
        monotonic_id_verified=monotonic_ok,
        retired_insert_rejected=retired_rejected,
        unretire_preserves_id=unretire_ok,
        retired_old_pair_blocked=old_pair_blocked,
        normal_entrypoint_guards_ok=guards_ok,
    )


def prepare_isolated_peer_mail_db(
    db_path: str | Path,
    *,
    remote_scope_mode: str | None = None,
) -> PreflightReport:
    """Upgrade an isolated SQLite DB via a working copy, add additive peer-mail tables, and verify preflight."""
    target = Path(db_path)
    if not target.is_file():
        raise PreflightError(f"database file does not exist: {target}")

    with closing(_connect(target)) as src_check:
        local_scope = _read_scope_mode(src_check)
        if local_scope != "instance":
            raise PreflightError(
                "Peer-Mail v1 requires instance scope on both endpoints "
                f"(local scope_mode={local_scope!r}). "
                "Check health_check.scope_mode on both sides and complete instance-scope migration first."
            )
        if remote_scope_mode is not None and remote_scope_mode != "instance":
            raise PreflightError(
                "Peer-Mail v1 requires instance scope on both endpoints "
                f"(remote scope_mode={remote_scope_mode!r}). "
                "Check health_check.scope_mode on both sides and complete instance-scope migration first."
            )

    work_dir = target.parent
    work_copy = work_dir / f".{target.name}.peer-prep-{secrets.token_hex(6)}.tmp"
    try:
        with closing(_connect(target)) as src, closing(_connect(work_copy)) as dst:
            src.backup(dst)

        with closing(_connect(work_copy)) as conn:
            _upgrade_agents_to_autoincrement(conn)
            ensure_peer_mail_schema(conn)

        report = verify_peer_mail_preflight(work_copy, remote_scope_mode=remote_scope_mode)

        os.replace(work_copy, target)
        for suffix in ("-wal", "-shm"):
            sidecar = Path(f"{target}{suffix}")
            if sidecar.exists():
                sidecar.unlink()
        return report
    finally:
        if work_copy.exists():
            work_copy.unlink()
        for suffix in ("-wal", "-shm"):
            sidecar = Path(f"{work_copy}{suffix}")
            if sidecar.exists():
                sidecar.unlink()


class PeerMailStore:
    """SQLite-backed store for additive Peer-Mail v1 state and atomic ingest/confirm/outbox operations."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        local_instance_id: str | None = None,
        query_grace_seconds: int = DEFAULT_QUERY_GRACE_SECONDS,
        clock: Callable[[], int] | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self._explicit_local_instance_id = local_instance_id
        self.query_grace_seconds = int(query_grace_seconds)
        self._clock = clock or (lambda: int(time.time()))
        self.on_list_remote_inbox_page: Callable[[], None] | None = None

    def _resolve_clock(
        self,
        *,
        now: int | None = None,
        clock: Callable[[], int] | None = None,
    ) -> Callable[[], int]:
        if clock is not None:
            return clock
        if now is not None:
            fixed = int(now)
            return lambda: fixed
        return self._clock

    def ensure_schema(self) -> None:
        with closing(_connect(self.db_path)) as conn:
            ensure_peer_mail_schema(conn)

    def verify_ready(
        self,
        *,
        remote_scope_mode: str | None = None,
        require_remote_scope: bool = False,
    ) -> None:
        verify_peer_mail_runtime_gate(
            self.db_path,
            remote_scope_mode=remote_scope_mode,
            require_remote_scope=require_remote_scope,
        )

    def _cursor_secret(self, conn: sqlite3.Connection) -> bytes:
        row = conn.execute(
            "SELECT value FROM peer_mail_runtime_meta WHERE key = 'cursor_secret_hex'"
        ).fetchone()
        if row is None or not row["value"]:
            secret_hex = secrets.token_hex(32)
            conn.execute(
                "INSERT OR REPLACE INTO peer_mail_runtime_meta (key, value) VALUES ('cursor_secret_hex', ?)",
                (secret_hex,),
            )
            return bytes.fromhex(secret_hex)
        return bytes.fromhex(str(row["value"]))

    def _encode_peer_cursor(
        self,
        conn: sqlite3.Connection,
        *,
        target_agent_id: int,
        after_id: int,
        stream_version: int = PEER_STREAM_VERSION,
    ) -> str:
        payload = {
            "v": PROTOCOL_VERSION,
            "stream_v": int(stream_version),
            "agent_id": int(target_agent_id),
            "after_id": int(after_id),
        }
        payload_bytes = canonical_json_bytes(payload)
        b64 = base64.urlsafe_b64encode(payload_bytes).rstrip(b"=").decode("ascii")
        tag = hmac.new(self._cursor_secret(conn), b"PM1-CUR\n" + payload_bytes, hashlib.sha256).hexdigest()[:32]
        return f"{_CURSOR_PREFIX}{b64}.{tag}"

    def _decode_peer_cursor(
        self,
        conn: sqlite3.Connection,
        *,
        target_agent_id: int,
        cursor: str | None,
    ) -> int:
        if cursor is None:
            return 0
        if not isinstance(cursor, str) or not cursor.startswith(_CURSOR_PREFIX):
            raise PeerMailStoreError(
                ERROR_INVALID_PEER_CURSOR,
                "peer_cursor is invalid or does not match caller",
                status=400,
            )
        rest = cursor[len(_CURSOR_PREFIX) :]
        if rest.count(".") != 1:
            raise PeerMailStoreError(
                ERROR_INVALID_PEER_CURSOR,
                "peer_cursor is invalid or does not match caller",
                status=400,
            )
        b64_part, tag_part = rest.split(".", 1)
        if not b64_part or not re.fullmatch(r"[0-9a-f]{32}", tag_part):
            raise PeerMailStoreError(
                ERROR_INVALID_PEER_CURSOR,
                "peer_cursor is invalid or does not match caller",
                status=400,
            )
        try:
            padded = b64_part + ("=" * ((4 - len(b64_part) % 4) % 4))
            payload_bytes = base64.urlsafe_b64decode(padded.encode("ascii"))
            if base64.urlsafe_b64encode(payload_bytes).rstrip(b"=").decode("ascii") != b64_part:
                raise ValueError("non-canonical b64url")
            expected_tag = hmac.new(
                self._cursor_secret(conn), b"PM1-CUR\n" + payload_bytes, hashlib.sha256
            ).hexdigest()[:32]
            if not hmac.compare_digest(tag_part, expected_tag):
                raise ValueError("cursor signature mismatch")
            parsed = parse_canonical_json(payload_bytes)
        except Exception as exc:
            raise PeerMailStoreError(
                ERROR_INVALID_PEER_CURSOR,
                "peer_cursor is invalid or does not match caller",
                status=400,
            ) from exc
        if (
            set(parsed.keys()) != {"v", "stream_v", "agent_id", "after_id"}
            or parsed["v"] != PROTOCOL_VERSION
            or parsed["stream_v"] != PEER_STREAM_VERSION
            or parsed["agent_id"] != int(target_agent_id)
            or type(parsed["after_id"]) is not int
            or parsed["after_id"] < 0
        ):
            raise PeerMailStoreError(
                ERROR_INVALID_PEER_CURSOR,
                "peer_cursor is invalid or does not match caller",
                status=400,
            )
        return int(parsed["after_id"])

    def local_instance_id(self) -> str:
        if self._explicit_local_instance_id:
            return self._explicit_local_instance_id
        with closing(_connect(self.db_path)) as conn:
            has_table = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='mail_instances'"
            ).fetchone()
            if has_table is not None:
                row = conn.execute("SELECT instance_id FROM mail_instances WHERE id = 1").fetchone()
                if row is not None and row["instance_id"]:
                    return str(row["instance_id"])
        raise PeerMailStoreError(
            ERROR_INVALID_REQUEST,
            "local mail_instances.instance_id is not initialized",
            status=500,
        )

    def register_peer_link(
        self,
        *,
        peer_id: str,
        direction: str,
        local_instance_id: str,
        remote_instance_id: str,
        remote_label: str,
        role: str,
        key_id: str,
        key: bytes,
        remote_principal: str,
        expires_at: int,
        auth_version: int = 1,
        remote_scope_mode: str | None = None,
        now: int | None = None,
    ) -> dict[str, Any]:
        """Register an immutable peer link after explicit both-endpoint instance-scope + DB gate checks."""
        verify_peer_mail_runtime_gate(
            self.db_path,
            remote_scope_mode=remote_scope_mode,
            require_remote_scope=True,
        )
        if direction not in {"a_to_b", "b_to_a"}:
            raise PeerMailStoreError(ERROR_INVALID_REQUEST, "invalid direction", status=400)
        if role not in {"inbound", "outbound"}:
            raise PeerMailStoreError(ERROR_INVALID_REQUEST, "invalid role", status=400)
        if type(auth_version) is not int or auth_version < 1:
            raise PeerMailStoreError(ERROR_INVALID_REQUEST, "auth_version must be a positive integer", status=400)
        key_hex = bytes(key).hex()
        active_clock = self._resolve_clock(now=now)
        with closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                ts = int(active_clock())
                revoked_any = conn.execute(
                    "SELECT 1 FROM peer_links WHERE peer_id = ? AND status = 'revoked' LIMIT 1",
                    (peer_id,),
                ).fetchone()
                if revoked_any is not None:
                    raise PeerMailStoreError(
                        ERROR_NOT_AUTHORIZED,
                        f"revoked peer_id {peer_id!r} cannot be reactivated; create a new peer_id",
                        status=403,
                    )
                existing = conn.execute(
                    "SELECT status FROM peer_links WHERE peer_id = ? AND direction = ?",
                    (peer_id, direction),
                ).fetchone()
                if existing is not None:
                    raise PeerMailStoreError(
                        ERROR_NOT_AUTHORIZED,
                        f"peer link ({peer_id!r}, {direction!r}) already exists and cannot be overwritten; "
                        "use rotate_peer_key for key rotation or create a new peer_id",
                        status=403,
                    )
                conn.execute(
                    """
                    INSERT INTO peer_links (
                        peer_id, direction, local_instance_id, remote_instance_id, remote_label,
                        role, auth_version, current_key_id, current_key_hex, remote_principal,
                        status, expires_at, revoked_at, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', ?, NULL, ?, ?)
                    """,
                    (
                        peer_id,
                        direction,
                        local_instance_id,
                        remote_instance_id,
                        remote_label,
                        role,
                        auth_version,
                        key_id,
                        key_hex,
                        remote_principal,
                        expires_at,
                        ts,
                        ts,
                    ),
                )
                row = conn.execute(
                    "SELECT * FROM peer_links WHERE peer_id = ? AND direction = ?",
                    (peer_id, direction),
                ).fetchone()
                conn.execute("COMMIT")
                return dict(row)
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def rotate_peer_key(
        self,
        *,
        peer_id: str,
        direction: str,
        new_key_id: str,
        new_key: bytes,
        now: int | None = None,
    ) -> dict[str, Any]:
        """Rotate the single active HMAC key and monotonically increment auth_version."""
        active_clock = self._resolve_clock(now=now)
        with closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                ts = int(active_clock())
                cur = conn.execute(
                    """
                    UPDATE peer_links
                       SET current_key_id = ?,
                           current_key_hex = ?,
                           auth_version = auth_version + 1,
                           updated_at = ?
                     WHERE peer_id = ? AND direction = ? AND status = 'active'
                    """,
                    (new_key_id, bytes(new_key).hex(), ts, peer_id, direction),
                )
                if cur.rowcount != 1:
                    raise PeerMailStoreError(ERROR_NOT_AUTHORIZED, "active peer link not found", status=403)
                row = conn.execute(
                    "SELECT * FROM peer_links WHERE peer_id = ? AND direction = ?",
                    (peer_id, direction),
                ).fetchone()
                new_ver = int(row["auth_version"])
                conn.execute(
                    """
                    UPDATE peer_inbound_grants
                       SET auth_version = ?, updated_at = ?
                     WHERE peer_id = ? AND direction = ? AND receive_status = 'approved'
                    """,
                    (new_ver, ts, peer_id, direction),
                )
                conn.execute(
                    """
                    UPDATE peer_wake_approvals
                       SET auth_version = ?, updated_at = ?
                     WHERE peer_id = ? AND direction = ? AND status = 'approved'
                    """,
                    (new_ver, ts, peer_id, direction),
                )
                conn.execute("COMMIT")
                return dict(row)
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def revoke_peer_link(
        self,
        *,
        peer_id: str,
        direction: str | None = None,
        now: int | None = None,
    ) -> int:
        """Atomically revoke one direction or all directions of a peer pair, incrementing auth_version."""
        active_clock = self._resolve_clock(now=now)
        with closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                ts = int(active_clock())
                if direction is None:
                    cur = conn.execute(
                        """
                        UPDATE peer_links
                           SET status = 'revoked',
                               auth_version = auth_version + 1,
                               revoked_at = ?,
                               updated_at = ?
                         WHERE peer_id = ?
                        """,
                        (ts, ts, peer_id),
                    )
                    conn.execute(
                        """
                        UPDATE peer_wake_approvals
                           SET status = 'revoked', updated_at = ?
                         WHERE peer_id = ? AND status = 'approved'
                        """,
                        (ts, peer_id),
                    )
                    conn.execute(
                        """
                        UPDATE peer_wake_queue
                           SET status = 'revoked', updated_at = ?
                         WHERE peer_id = ? AND status = 'pending'
                        """,
                        (ts, peer_id),
                    )
                else:
                    cur = conn.execute(
                        """
                        UPDATE peer_links
                           SET status = 'revoked',
                               auth_version = auth_version + 1,
                               revoked_at = ?,
                               updated_at = ?
                         WHERE peer_id = ? AND direction = ?
                        """,
                        (ts, ts, peer_id, direction),
                    )
                    conn.execute(
                        """
                        UPDATE peer_wake_approvals
                           SET status = 'revoked', updated_at = ?
                         WHERE peer_id = ? AND direction = ? AND status = 'approved'
                        """,
                        (ts, peer_id, direction),
                    )
                    conn.execute(
                        """
                        UPDATE peer_wake_queue
                           SET status = 'revoked', updated_at = ?
                         WHERE peer_id = ? AND direction = ? AND status = 'pending'
                        """,
                        (ts, peer_id, direction),
                    )
                conn.execute("COMMIT")
                return int(cur.rowcount)
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def get_peer_link(self, peer_id: str, direction: str) -> dict[str, Any] | None:
        with closing(_connect(self.db_path)) as conn:
            row = conn.execute(
                "SELECT * FROM peer_links WHERE peer_id = ? AND direction = ?",
                (peer_id, direction),
            ).fetchone()
            return dict(row) if row is not None else None

    def get_outbound_link_by_label(self, remote_label: str) -> dict[str, Any] | None:
        with closing(_connect(self.db_path)) as conn:
            row = conn.execute(
                """
                SELECT * FROM peer_links
                 WHERE remote_label = ? AND role = 'outbound' AND status = 'active'
                 ORDER BY updated_at DESC
                 LIMIT 1
                """,
                (remote_label,),
            ).fetchone()
            return dict(row) if row is not None else None

    def get_outbound_link_by_peer(self, peer_id: str, direction: str) -> dict[str, Any] | None:
        with closing(_connect(self.db_path)) as conn:
            row = conn.execute(
                """
                SELECT * FROM peer_links
                 WHERE peer_id = ? AND direction = ? AND role = 'outbound'
                """,
                (peer_id, direction),
            ).fetchone()
            return dict(row) if row is not None else None

    def set_inbound_grant(
        self,
        *,
        peer_id: str,
        direction: str,
        target_agent_id: int,
        receive_status: str = "approved",
        wake_approved: bool = False,
        wake_source_agent_id: str | None = None,
        now: int | None = None,
    ) -> dict[str, Any]:
        """Set fixed-recipient inbound permission (and optionally pair-bound wake approval)."""
        if receive_status not in {"approved", "denied", "revoked"}:
            raise PeerMailStoreError(ERROR_INVALID_REQUEST, "invalid receive_status", status=400)
        if wake_approved and wake_source_agent_id is None:
            raise PeerMailStoreError(
                ERROR_INVALID_REQUEST,
                "wake_approved=True requires wake_source_agent_id to bind wake to a fixed (remote_sender, local_recipient) pair",
                status=400,
            )
        active_clock = self._resolve_clock(now=now)
        with closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                ts = int(active_clock())
                link = conn.execute(
                    "SELECT * FROM peer_links WHERE peer_id = ? AND direction = ? AND role = 'inbound'",
                    (peer_id, direction),
                ).fetchone()
                if link is None or link["status"] != "active":
                    raise PeerMailStoreError(ERROR_NOT_AUTHORIZED, "active inbound peer link required", status=403)
                agent = conn.execute(
                    "SELECT id, retired_at FROM agents WHERE id = ?",
                    (target_agent_id,),
                ).fetchone()
                if agent is None:
                    raise PeerMailStoreError(ERROR_INVALID_REQUEST, "target agent not found", status=404)
                if receive_status == "approved":
                    if agent["retired_at"] is not None:
                        raise PeerMailStoreError(
                            ERROR_NOT_AUTHORIZED,
                            "cannot approve inbound grant for retired agent",
                            status=403,
                        )
                    blocked = conn.execute(
                        "SELECT 1 FROM peer_retired_agent_blocks WHERE peer_id = ? AND agent_id = ?",
                        (peer_id, target_agent_id),
                    ).fetchone()
                    if blocked is not None:
                        raise PeerMailStoreError(
                            ERROR_NOT_AUTHORIZED,
                            "retired agent cannot resume inbound reception on an old peer pair",
                            status=403,
                        )
                conn.execute(
                    """
                    INSERT INTO peer_inbound_grants (
                        peer_id, direction, target_agent_id, auth_version,
                        receive_status, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(peer_id, direction, target_agent_id) DO UPDATE SET
                        auth_version = excluded.auth_version,
                        receive_status = excluded.receive_status,
                        updated_at = excluded.updated_at
                    """,
                    (
                        peer_id,
                        direction,
                        target_agent_id,
                        int(link["auth_version"]),
                        receive_status,
                        ts,
                        ts,
                    ),
                )
                if receive_status != "approved":
                    conn.execute(
                        """
                        UPDATE peer_wake_approvals
                           SET status = 'revoked', updated_at = ?
                         WHERE peer_id = ? AND direction = ? AND target_agent_id = ?
                        """,
                        (ts, peer_id, direction, target_agent_id),
                    )
                    conn.execute(
                        """
                        UPDATE peer_wake_queue
                           SET status = 'revoked', updated_at = ?
                         WHERE peer_id = ? AND direction = ? AND target_agent_id = ? AND status = 'pending'
                        """,
                        (ts, peer_id, direction, target_agent_id),
                    )
                elif wake_source_agent_id is not None:
                    wake_status = "approved" if wake_approved else "revoked"
                    conn.execute(
                        """
                        INSERT INTO peer_wake_approvals (
                            peer_id, direction, source_instance_id, source_agent_id,
                            target_agent_id, auth_version, status, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(peer_id, direction, source_instance_id, source_agent_id, target_agent_id)
                        DO UPDATE SET
                            auth_version = excluded.auth_version,
                            status = excluded.status,
                            updated_at = excluded.updated_at
                        """,
                        (
                            peer_id,
                            direction,
                            str(link["remote_instance_id"]),
                            str(wake_source_agent_id),
                            target_agent_id,
                            int(link["auth_version"]),
                            wake_status,
                            ts,
                            ts,
                        ),
                    )
                    if not wake_approved:
                        conn.execute(
                            """
                            UPDATE peer_wake_queue
                               SET status = 'revoked', updated_at = ?
                             WHERE peer_id = ? AND direction = ?
                               AND source_instance_id = ? AND source_agent_id = ?
                               AND target_agent_id = ? AND status = 'pending'
                            """,
                            (
                                ts,
                                peer_id,
                                direction,
                                str(link["remote_instance_id"]),
                                str(wake_source_agent_id),
                                target_agent_id,
                            ),
                        )
                row = conn.execute(
                    """
                    SELECT * FROM peer_inbound_grants
                     WHERE peer_id = ? AND direction = ? AND target_agent_id = ?
                    """,
                    (peer_id, direction, target_agent_id),
                ).fetchone()
                conn.execute("COMMIT")
                return dict(row)
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def set_wake_approval(
        self,
        *,
        peer_id: str,
        direction: str,
        source_agent_id: str,
        target_agent_id: int,
        approved: bool,
        now: int | None = None,
    ) -> dict[str, Any]:
        """Approve or revoke wake strictly for one (fixed remote sender, fixed local recipient) pair."""
        active_clock = self._resolve_clock(now=now)
        with closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                ts = int(active_clock())
                link = conn.execute(
                    "SELECT * FROM peer_links WHERE peer_id = ? AND direction = ? AND role = 'inbound'",
                    (peer_id, direction),
                ).fetchone()
                if link is None:
                    raise PeerMailStoreError(ERROR_NOT_AUTHORIZED, "inbound peer link not found", status=403)
                if approved:
                    if link["status"] != "active":
                        raise PeerMailStoreError(ERROR_NOT_AUTHORIZED, "active inbound peer link required", status=403)
                    agent = conn.execute(
                        "SELECT id, retired_at FROM agents WHERE id = ?",
                        (target_agent_id,),
                    ).fetchone()
                    if agent is None or agent["retired_at"] is not None:
                        raise PeerMailStoreError(ERROR_NOT_AUTHORIZED, "target agent is missing or retired", status=403)
                    blocked = conn.execute(
                        "SELECT 1 FROM peer_retired_agent_blocks WHERE peer_id = ? AND agent_id = ?",
                        (peer_id, target_agent_id),
                    ).fetchone()
                    if blocked is not None:
                        raise PeerMailStoreError(
                            ERROR_NOT_AUTHORIZED,
                            "retired agent cannot resume wake approval on an old peer pair",
                            status=403,
                        )
                    grant = conn.execute(
                        """
                        SELECT receive_status, auth_version FROM peer_inbound_grants
                         WHERE peer_id = ? AND direction = ? AND target_agent_id = ?
                        """,
                        (peer_id, direction, target_agent_id),
                    ).fetchone()
                    if (
                        grant is None
                        or grant["receive_status"] != "approved"
                        or int(grant["auth_version"]) != int(link["auth_version"])
                    ):
                        raise PeerMailStoreError(
                            ERROR_NOT_AUTHORIZED,
                            "fixed recipient inbound grant must be approved before approving wake",
                            status=403,
                        )

                status = "approved" if approved else "revoked"
                src_inst = str(link["remote_instance_id"])
                conn.execute(
                    """
                    INSERT INTO peer_wake_approvals (
                        peer_id, direction, source_instance_id, source_agent_id,
                        target_agent_id, auth_version, status, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(peer_id, direction, source_instance_id, source_agent_id, target_agent_id)
                    DO UPDATE SET
                        auth_version = excluded.auth_version,
                        status = excluded.status,
                        updated_at = excluded.updated_at
                    """,
                    (
                        peer_id,
                        direction,
                        src_inst,
                        str(source_agent_id),
                        target_agent_id,
                        int(link["auth_version"]),
                        status,
                        ts,
                        ts,
                    ),
                )
                if not approved:
                    conn.execute(
                        """
                        UPDATE peer_wake_queue
                           SET status = 'revoked', updated_at = ?
                         WHERE peer_id = ? AND direction = ?
                           AND source_instance_id = ? AND source_agent_id = ?
                           AND target_agent_id = ? AND status = 'pending'
                        """,
                        (ts, peer_id, direction, src_inst, str(source_agent_id), target_agent_id),
                    )
                row = conn.execute(
                    """
                    SELECT * FROM peer_wake_approvals
                     WHERE peer_id = ? AND direction = ?
                       AND source_instance_id = ? AND source_agent_id = ?
                       AND target_agent_id = ?
                    """,
                    (peer_id, direction, src_inst, str(source_agent_id), target_agent_id),
                ).fetchone()
                conn.execute("COMMIT")
                return dict(row)
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    # ------------------------------------------------------------------
    # Opaque Issued Reference Store (peer_issued_refs)
    # ------------------------------------------------------------------

    def issue_recipient_ref(
        self,
        *,
        owner_agent_id: int,
        peer_id: str,
        direction: str,
        remote_label: str,
        remote_instance_id: str,
        target_agent_id: str,
        target_name: str,
        confirmation_id: str,
        issued_at: int,
        expires_at: int,
    ) -> dict[str, Any]:
        """Persist an opaque recipient ref in peer_issued_refs and return {'v': 1, 'ref': '<opaque>'}."""
        token = secrets.token_urlsafe(24)
        with closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    """
                    INSERT INTO peer_issued_refs (
                        ref_token, ref_version, ref_kind, owner_agent_id,
                        peer_id, direction, remote_label, remote_instance_id,
                        target_agent_id, target_name, confirmation_id,
                        remote_message_id, issued_at, expires_at
                    ) VALUES (?, 1, 'recipient', ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?)
                    """,
                    (
                        token,
                        int(owner_agent_id),
                        peer_id,
                        direction,
                        remote_label,
                        remote_instance_id,
                        target_agent_id,
                        target_name,
                        confirmation_id,
                        int(issued_at),
                        int(expires_at),
                    ),
                )
                conn.execute("COMMIT")
                return {"v": PROTOCOL_VERSION, "ref": token}
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def get_issued_recipient_ref_raw(
        self,
        *,
        owner_agent_id: int,
        peer_recipient_ref: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Resolve a caller-owned recipient ref record WITHOUT checking expiry (used before request_uuid lookup)."""
        clean = validate_opaque_ref_object(peer_recipient_ref, field="peer_recipient_ref")
        with closing(_connect(self.db_path)) as conn:
            row = conn.execute(
                "SELECT * FROM peer_issued_refs WHERE ref_token = ?",
                (clean["ref"],),
            ).fetchone()
        if (
            row is None
            or int(row["ref_version"]) != PROTOCOL_VERSION
            or row["ref_kind"] != "recipient"
            or int(row["owner_agent_id"]) != int(owner_agent_id)
        ):
            raise PeerMailStoreError(
                ERROR_ADDRESS_UNCONFIRMED,
                "peer_recipient_ref is unknown, wrong kind, or not bound to this caller",
                status=403,
            )
        return dict(row)

    def resolve_issued_recipient_ref(
        self,
        *,
        owner_agent_id: int,
        peer_recipient_ref: Mapping[str, Any],
        now: int | None = None,
        clock: Callable[[], int] | None = None,
    ) -> dict[str, Any]:
        """Resolve a caller-owned recipient ref and enforce strict expiry (now < expires_at)."""
        record = self.get_issued_recipient_ref_raw(
            owner_agent_id=owner_agent_id,
            peer_recipient_ref=peer_recipient_ref,
        )
        ts = int(self._resolve_clock(now=now, clock=clock)())
        if record["expires_at"] is not None and ts >= int(record["expires_at"]):
            raise PeerMailStoreError(
                ERROR_ADDRESS_UNCONFIRMED,
                "peer_recipient_ref has expired",
                status=403,
            )
        return record

    # ------------------------------------------------------------------
    # Commit-point Link, Key Generation, Auth Version & Nonce Verification
    # ------------------------------------------------------------------

    def _verify_link_and_record_nonce(
        self,
        conn: sqlite3.Connection,
        auth: AuthenticatedPeerContext,
        *,
        now: int,
    ) -> sqlite3.Row:
        link = conn.execute(
            "SELECT * FROM peer_links WHERE peer_id = ? AND direction = ?",
            (auth.peer_id, auth.direction),
        ).fetchone()
        if (
            link is None
            or link["role"] != "inbound"
            or link["status"] != "active"
            or link["remote_principal"] != auth.remote_principal
            or link["remote_instance_id"] != auth.source_instance_id
            or link["local_instance_id"] != auth.target_instance_id
            or link["current_key_id"] != auth.key_id
            or int(link["auth_version"]) != int(auth.auth_version)
            or now >= int(link["expires_at"])
        ):
            raise PeerMailStoreError(ERROR_NOT_AUTHORIZED, "peer link is not authorized or active", status=403)

        if abs(now - auth.request_time) > NONCE_WINDOW_SECONDS:
            raise PeerMailStoreError(ERROR_NOT_AUTHORIZED, "request time outside 120s window", status=403)

        conn.execute("DELETE FROM peer_used_nonces WHERE expires_at < ?", (now,))
        existing = conn.execute(
            """
            SELECT 1 FROM peer_used_nonces
             WHERE peer_id = ? AND direction = ? AND key_id = ? AND nonce = ?
            """,
            (auth.peer_id, auth.direction, auth.key_id, auth.nonce),
        ).fetchone()
        if existing is not None:
            raise PeerMailStoreError(ERROR_NOT_AUTHORIZED, "nonce replay detected", status=403)

        conn.execute(
            """
            INSERT INTO peer_used_nonces (peer_id, direction, key_id, nonce, request_time, expires_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                auth.peer_id,
                auth.direction,
                auth.key_id,
                auth.nonce,
                auth.request_time,
                auth.request_time + NONCE_WINDOW_SECONDS,
            ),
        )
        return link

    def consume_authenticated_nonce(
        self,
        auth: AuthenticatedPeerContext,
        *,
        now: int | None = None,
        clock: Callable[[], int] | None = None,
    ) -> None:
        """Durably record a nonce for an HMAC-authenticated request using post-lock clock."""
        active_clock = self._resolve_clock(now=now, clock=clock)
        with closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                ts = int(active_clock())
                self._verify_link_and_record_nonce(conn, auth, now=ts)
                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def issue_address_confirmation(
        self,
        auth: AuthenticatedPeerContext,
        *,
        source_agent_id: str,
        target_name: str,
        kind: str = "to",
        ttl_seconds: int = MAX_CONFIRMATION_TTL_SECONDS,
        now: int | None = None,
        clock: Callable[[], int] | None = None,
        before_commit_point: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """Issue an authoritative address confirmation serialized against revocation/key rotation with post-lock clock."""
        if kind != "to":
            raise PeerMailStoreError(ERROR_INVALID_REQUEST, "kind must be 'to'", status=400)
        bounded_ttl = min(max(1, int(ttl_seconds)), MAX_CONFIRMATION_TTL_SECONDS)
        active_clock = self._resolve_clock(now=now, clock=clock)

        if before_commit_point is not None:
            before_commit_point()

        with closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                ts = int(active_clock())
                link = self._verify_link_and_record_nonce(conn, auth, now=ts)
                conn.execute("SAVEPOINT ac_body")
                try:
                    agent = conn.execute(
                        "SELECT id, name, contact_policy, retired_at FROM agents WHERE name = ?",
                        (target_name,),
                    ).fetchone()
                    if (
                        agent is None
                        or agent["retired_at"] is not None
                        or (agent["contact_policy"] or "").lower() != "open"
                    ):
                        raise PeerMailStoreError(
                            ERROR_NOT_AUTHORIZED,
                            "target agent is unavailable or not open for peer mail",
                            status=403,
                        )
                    target_agent_id = int(agent["id"])
                    blocked = conn.execute(
                        "SELECT 1 FROM peer_retired_agent_blocks WHERE peer_id = ? AND agent_id = ?",
                        (auth.peer_id, target_agent_id),
                    ).fetchone()
                    if blocked is not None:
                        raise PeerMailStoreError(
                            ERROR_NOT_AUTHORIZED,
                            "retired agent cannot resume reception on an old peer pair",
                            status=403,
                        )
                    grant = conn.execute(
                        """
                        SELECT receive_status, auth_version FROM peer_inbound_grants
                         WHERE peer_id = ? AND direction = ? AND target_agent_id = ?
                        """,
                        (auth.peer_id, auth.direction, target_agent_id),
                    ).fetchone()
                    if (
                        grant is None
                        or grant["receive_status"] != "approved"
                        or int(grant["auth_version"]) != int(link["auth_version"])
                    ):
                        raise PeerMailStoreError(
                            ERROR_NOT_AUTHORIZED,
                            "fixed recipient is not approved on this peer link",
                            status=403,
                        )

                    expires_at = min(ts + bounded_ttl, int(link["expires_at"]))
                    confirmation_id = str(uuid.uuid4())
                    conn.execute(
                        """
                        INSERT INTO address_confirmations (
                            confirmation_id, peer_id, direction, auth_version,
                            source_instance_id, target_instance_id, source_agent_id,
                            target_agent_id, expected_target_name, kind, issued_at, expires_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            confirmation_id,
                            auth.peer_id,
                            auth.direction,
                            int(link["auth_version"]),
                            auth.source_instance_id,
                            auth.target_instance_id,
                            source_agent_id,
                            target_agent_id,
                            str(agent["name"]),
                            kind,
                            ts,
                            expires_at,
                        ),
                    )
                    conn.execute("RELEASE SAVEPOINT ac_body")
                    conn.execute("COMMIT")
                    return {
                        "v": PROTOCOL_VERSION,
                        "source_agent_id": source_agent_id,
                        "target_name": str(agent["name"]),
                        "kind": kind,
                        "confirmation_id": confirmation_id,
                        "target_agent_id": str(target_agent_id),
                        "issued_at": ts,
                        "expires_at": expires_at,
                    }
                except PeerMailStoreError:
                    conn.execute("ROLLBACK TO SAVEPOINT ac_body")
                    conn.execute("RELEASE SAVEPOINT ac_body")
                    conn.execute("COMMIT")
                    raise
            except PeerMailStoreError:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def ingest_remote_message(
        self,
        auth: AuthenticatedPeerContext,
        envelope: Mapping[str, Any],
        *,
        now: int | None = None,
        clock: Callable[[], int] | None = None,
        before_commit_point: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """Atomically validate and ingest one remote message using post-lock clock in a single transaction."""
        clean = validate_push_envelope(envelope)
        digest = envelope_digest(clean)
        active_clock = self._resolve_clock(now=now, clock=clock)

        if before_commit_point is not None:
            before_commit_point()

        with closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                ts = int(active_clock())
                link = self._verify_link_and_record_nonce(conn, auth, now=ts)
                conn.execute("SAVEPOINT ingest_body")
                try:
                    if (
                        clean["peer_id"] != auth.peer_id
                        or clean["direction"] != auth.direction
                        or clean["source_instance_id"] != auth.source_instance_id
                        or clean["target_instance_id"] != auth.target_instance_id
                    ):
                        raise PeerMailStoreError(
                            ERROR_NOT_AUTHORIZED,
                            "envelope routing fields do not match authenticated peer binding",
                            status=403,
                        )

                    # Strict post-lock push deadline check BEFORE receipt lookup (now < T required).
                    if ts >= int(clean["expires_at"]):
                        raise PeerMailStoreError(
                            ERROR_PUSH_EXPIRED,
                            "push envelope has expired",
                            status=410,
                        )

                    existing = conn.execute(
                        """
                        SELECT * FROM peer_ingest_receipts
                         WHERE source_instance_id = ? AND remote_delivery_id = ?
                        """,
                        (clean["source_instance_id"], clean["remote_delivery_id"]),
                    ).fetchone()
                    if existing is not None:
                        same = (
                            existing["peer_id"] == clean["peer_id"]
                            and existing["direction"] == clean["direction"]
                            and existing["target_instance_id"] == clean["target_instance_id"]
                            and str(existing["target_agent_id"]) == clean["target_agent_id"]
                            and existing["envelope_digest"] == digest
                        )
                        if not same:
                            raise PeerMailStoreError(
                                ERROR_IDEMPOTENCY_CONFLICT,
                                "delivery key already ingested with different route, recipient, or digest",
                                status=409,
                            )
                        receipt = self._receipt_from_row(existing)
                        conn.execute("RELEASE SAVEPOINT ingest_body")
                        conn.execute("COMMIT")
                        return receipt

                    conf = conn.execute(
                        "SELECT * FROM address_confirmations WHERE confirmation_id = ?",
                        (clean["confirmation_id"],),
                    ).fetchone()
                    if conf is None:
                        raise PeerMailStoreError(
                            ERROR_ADDRESS_UNCONFIRMED,
                            "address confirmation record not found",
                            status=403,
                        )
                    conf_matches = (
                        conf["peer_id"] == auth.peer_id
                        and conf["direction"] == auth.direction
                        and int(conf["auth_version"]) == int(link["auth_version"])
                        and conf["source_instance_id"] == auth.source_instance_id
                        and conf["target_instance_id"] == auth.target_instance_id
                        and conf["source_agent_id"] == clean["source_agent_id"]
                        and str(conf["target_agent_id"]) == clean["target_agent_id"]
                        and conf["expected_target_name"] == clean["target_name"]
                        and conf["kind"] == clean["kind"]
                    )
                    if (
                        not conf_matches
                        or ts >= int(conf["expires_at"])
                        or int(clean["expires_at"]) > int(conf["expires_at"])
                    ):
                        raise PeerMailStoreError(
                            ERROR_ADDRESS_UNCONFIRMED,
                            "address confirmation mismatch or expired",
                            status=403,
                        )

                    target_agent_id = int(clean["target_agent_id"])
                    blocked = conn.execute(
                        "SELECT 1 FROM peer_retired_agent_blocks WHERE peer_id = ? AND agent_id = ?",
                        (auth.peer_id, target_agent_id),
                    ).fetchone()
                    if blocked is not None:
                        raise PeerMailStoreError(
                            ERROR_NOT_AUTHORIZED,
                            "retired agent cannot resume inbound reception on an old peer pair",
                            status=403,
                        )
                    agent = conn.execute(
                        "SELECT id, name, contact_policy, retired_at FROM agents WHERE id = ?",
                        (target_agent_id,),
                    ).fetchone()
                    if (
                        agent is None
                        or agent["retired_at"] is not None
                        or str(agent["name"]) != clean["target_name"]
                        or (agent["contact_policy"] or "").lower() != "open"
                    ):
                        raise PeerMailStoreError(
                            ERROR_NOT_AUTHORIZED,
                            "target agent is not eligible to receive peer mail",
                            status=403,
                        )
                    grant = conn.execute(
                        """
                        SELECT receive_status, auth_version FROM peer_inbound_grants
                         WHERE peer_id = ? AND direction = ? AND target_agent_id = ?
                        """,
                        (auth.peer_id, auth.direction, target_agent_id),
                    ).fetchone()
                    if (
                        grant is None
                        or grant["receive_status"] != "approved"
                        or int(grant["auth_version"]) != int(link["auth_version"])
                    ):
                        raise PeerMailStoreError(
                            ERROR_NOT_AUTHORIZED,
                            "fixed recipient is not approved for inbound peer delivery",
                            status=403,
                        )

                    reply_to = clean["reply_to"]
                    if reply_to is None:
                        if clean["origin_instance_id"] != auth.source_instance_id:
                            raise PeerMailStoreError(
                                ERROR_REPLY_CONTEXT_MISMATCH,
                                "new delivery origin_instance_id does not match authenticated source",
                                status=409,
                            )
                        conflict_in = conn.execute(
                            """
                            SELECT 1 FROM peer_remote_messages
                             WHERE origin_instance_id = ? AND origin_thread_id = ?
                             LIMIT 1
                            """,
                            (clean["origin_instance_id"], clean["origin_thread_id"]),
                        ).fetchone()
                        conflict_out = conn.execute(
                            """
                            SELECT 1 FROM peer_outbox
                             WHERE origin_instance_id = ? AND origin_thread_id = ?
                             LIMIT 1
                            """,
                            (clean["origin_instance_id"], clean["origin_thread_id"]),
                        ).fetchone()
                        if conflict_in is not None or conflict_out is not None:
                            raise PeerMailStoreError(
                                ERROR_REPLY_CONTEXT_MISMATCH,
                                "new delivery thread key collides with an existing conversation",
                                status=409,
                            )
                        reply_to_src = None
                        reply_to_did = None
                    else:
                        reply_to_src = str(reply_to["source_instance_id"])
                        reply_to_did = str(reply_to["remote_delivery_id"])
                        orig = conn.execute(
                            """
                            SELECT * FROM peer_outbox
                             WHERE source_instance_id = ? AND remote_delivery_id = ?
                               AND (attempt_count >= 1 OR status IN ('Delivery unknown', 'Delivered'))
                            """,
                            (reply_to_src, reply_to_did),
                        ).fetchone()
                        if orig is None:
                            raise PeerMailStoreError(
                                ERROR_REPLY_CONTEXT_MISMATCH,
                                "referenced original outbound delivery was not found",
                                status=409,
                            )
                        reply_valid = (
                            orig["peer_id"] == auth.peer_id
                            and orig["direction"] == opposite_direction(auth.direction)
                            and orig["source_instance_id"] == auth.target_instance_id
                            and orig["target_instance_id"] == auth.source_instance_id
                            and str(orig["source_agent_id"]) == clean["target_agent_id"]
                            and str(orig["target_agent_id"]) == clean["source_agent_id"]
                            and orig["origin_instance_id"] == clean["origin_instance_id"]
                            and orig["origin_thread_id"] == clean["origin_thread_id"]
                        )
                        if not reply_valid:
                            raise PeerMailStoreError(
                                ERROR_REPLY_CONTEXT_MISMATCH,
                                "reply context does not match original outbound delivery",
                                status=409,
                            )

                    author = conn.execute(
                        """
                        SELECT source_name, display_name_snapshot FROM peer_remote_authors
                         WHERE source_instance_id = ? AND source_agent_id = ?
                        """,
                        (clean["source_instance_id"], clean["source_agent_id"]),
                    ).fetchone()
                    if author is None:
                        display_snapshot = clean["source_name"]
                        conn.execute(
                            """
                            INSERT INTO peer_remote_authors (
                                source_instance_id, source_agent_id, source_name,
                                display_name_snapshot, first_seen_at, updated_at
                            ) VALUES (?, ?, ?, ?, ?, ?)
                            """,
                            (
                                clean["source_instance_id"],
                                clean["source_agent_id"],
                                clean["source_name"],
                                display_snapshot,
                                ts,
                                ts,
                            ),
                        )
                    else:
                        display_snapshot = str(author["display_name_snapshot"])

                    cur = conn.execute(
                        """
                        INSERT INTO peer_remote_messages (
                            peer_id, direction, source_instance_id, target_instance_id,
                            remote_delivery_id, source_agent_id, source_name,
                            target_agent_id, target_name, kind, confirmation_id,
                            origin_instance_id, origin_thread_id,
                            reply_to_source_instance_id, reply_to_remote_delivery_id,
                            subject, body_md, created_at, expires_at,
                            importance, ack_required, topic, envelope_digest, ingested_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            clean["peer_id"],
                            clean["direction"],
                            clean["source_instance_id"],
                            clean["target_instance_id"],
                            clean["remote_delivery_id"],
                            clean["source_agent_id"],
                            clean["source_name"],
                            target_agent_id,
                            clean["target_name"],
                            clean["kind"],
                            clean["confirmation_id"],
                            clean["origin_instance_id"],
                            clean["origin_thread_id"],
                            reply_to_src,
                            reply_to_did,
                            clean["subject"],
                            clean["body_md"],
                            int(clean["created_at"]),
                            int(clean["expires_at"]),
                            clean["importance"],
                            1 if clean["ack_required"] else 0,
                            clean["topic"],
                            digest,
                            ts,
                        ),
                    )
                    remote_message_id = int(cur.lastrowid)

                    # Issue opaque versioned message ref in peer_issued_refs and pin it in peer_ingest_receipts!
                    msg_ref_token = secrets.token_urlsafe(24)
                    msg_ref_obj = {"v": PROTOCOL_VERSION, "ref": msg_ref_token}
                    msg_ref_json = json.dumps(msg_ref_obj, separators=(",", ":"))
                    conn.execute(
                        """
                        INSERT INTO peer_issued_refs (
                            ref_token, ref_version, ref_kind, owner_agent_id,
                            peer_id, direction, remote_label, remote_instance_id,
                            target_agent_id, target_name, confirmation_id,
                            remote_message_id, issued_at, expires_at
                        ) VALUES (?, 1, 'message', ?, ?, ?, NULL, ?, NULL, NULL, NULL, ?, ?, NULL)
                        """,
                        (
                            msg_ref_token,
                            target_agent_id,
                            clean["peer_id"],
                            clean["direction"],
                            clean["source_instance_id"],
                            remote_message_id,
                            ts,
                        ),
                    )

                    query_expires_at = int(clean["expires_at"]) + self.query_grace_seconds
                    conn.execute(
                        """
                        INSERT INTO peer_ingest_receipts (
                            source_instance_id, remote_delivery_id, peer_id, direction,
                            target_instance_id, target_agent_id, remote_message_ref,
                            envelope_digest, delivered_at, expires_at, query_expires_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            clean["source_instance_id"],
                            clean["remote_delivery_id"],
                            clean["peer_id"],
                            clean["direction"],
                            clean["target_instance_id"],
                            target_agent_id,
                            msg_ref_json,
                            digest,
                            ts,
                            int(clean["expires_at"]),
                            query_expires_at,
                        ),
                    )
                    conn.execute(
                        """
                        INSERT INTO peer_remote_recipients (remote_message_id, target_agent_id, kind)
                        VALUES (?, ?, ?)
                        """,
                        (remote_message_id, target_agent_id, clean["kind"]),
                    )

                    notification_id = (
                        "pm1n-"
                        + hashlib.sha256(
                            f"{clean['source_instance_id']}\x00{clean['remote_delivery_id']}\x00{target_agent_id}".encode(
                                "utf-8"
                            )
                        ).hexdigest()[:32]
                    )
                    notif_payload = {
                        "type": "remote_mail",
                        "mail_capability": "peer_mail_v1",
                        "notification_id": notification_id,
                        "remote_message_id": remote_message_id,
                        "peer_message_ref": msg_ref_obj,
                        "peer_id": clean["peer_id"],
                        "direction": clean["direction"],
                        "source_instance_id": clean["source_instance_id"],
                        "remote_delivery_id": clean["remote_delivery_id"],
                        "source_agent_id": clean["source_agent_id"],
                        "source_name": clean["source_name"],
                        "display_name_snapshot": display_snapshot,
                        "target_agent_id": str(target_agent_id),
                        "target_name": clean["target_name"],
                        "thread_key": {
                            "origin_instance_id": clean["origin_instance_id"],
                            "origin_thread_id": clean["origin_thread_id"],
                        },
                        "subject": clean["subject"],
                        "importance": clean["importance"],
                        "ack_required": bool(clean["ack_required"]),
                        "created_at": int(clean["created_at"]),
                        "delivered_at": ts,
                    }
                    conn.execute(
                        """
                        INSERT INTO peer_human_notifications (
                            notification_id, remote_message_id, peer_id, direction,
                            source_instance_id, remote_delivery_id, target_agent_id,
                            status, payload_json, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                        """,
                        (
                            notification_id,
                            remote_message_id,
                            clean["peer_id"],
                            clean["direction"],
                            clean["source_instance_id"],
                            clean["remote_delivery_id"],
                            target_agent_id,
                            json.dumps(notif_payload, ensure_ascii=False, separators=(",", ":")),
                            ts,
                        ),
                    )

                    wake_approval = conn.execute(
                        """
                        SELECT status, auth_version FROM peer_wake_approvals
                         WHERE peer_id = ? AND direction = ?
                           AND source_instance_id = ? AND source_agent_id = ?
                           AND target_agent_id = ?
                        """,
                        (
                            auth.peer_id,
                            auth.direction,
                            clean["source_instance_id"],
                            clean["source_agent_id"],
                            target_agent_id,
                        ),
                    ).fetchone()
                    if (
                        wake_approval is not None
                        and wake_approval["status"] == "approved"
                        and int(wake_approval["auth_version"]) == int(link["auth_version"])
                    ):
                        conn.execute(
                            """
                            INSERT INTO peer_wake_queue (
                                notification_id, remote_message_id, peer_id, direction,
                                source_instance_id, source_agent_id, target_agent_id,
                                status, created_at, updated_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                            """,
                            (
                                notification_id,
                                remote_message_id,
                                clean["peer_id"],
                                clean["direction"],
                                clean["source_instance_id"],
                                clean["source_agent_id"],
                                target_agent_id,
                                ts,
                                ts,
                            ),
                        )

                    receipt = {
                        "v": PROTOCOL_VERSION,
                        "peer_id": clean["peer_id"],
                        "direction": clean["direction"],
                        "source_instance_id": clean["source_instance_id"],
                        "remote_delivery_id": clean["remote_delivery_id"],
                        "target_instance_id": clean["target_instance_id"],
                        "target_agent_id": str(target_agent_id),
                        "envelope_digest": digest,
                        "delivered_at": ts,
                        "expires_at": int(clean["expires_at"]),
                    }
                    conn.execute("RELEASE SAVEPOINT ingest_body")
                    conn.execute("COMMIT")
                    return receipt
                except PeerMailStoreError:
                    conn.execute("ROLLBACK TO SAVEPOINT ingest_body")
                    conn.execute("RELEASE SAVEPOINT ingest_body")
                    conn.execute("COMMIT")
                    raise
            except PeerMailStoreError:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def query_receipt(
        self,
        auth: AuthenticatedPeerContext,
        *,
        remote_delivery_id: str,
        target_agent_id: str,
        envelope_digest_hex: str,
        now: int | None = None,
        clock: Callable[[], int] | None = None,
        before_commit_point: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """Query an observed receipt using post-lock clock (strict now < Q), zero ledger writes."""
        active_clock = self._resolve_clock(now=now, clock=clock)
        if before_commit_point is not None:
            before_commit_point()
        with closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                ts = int(active_clock())
                self._verify_link_and_record_nonce(conn, auth, now=ts)
                row = conn.execute(
                    """
                    SELECT * FROM peer_ingest_receipts
                     WHERE source_instance_id = ? AND remote_delivery_id = ?
                    """,
                    (auth.source_instance_id, remote_delivery_id),
                ).fetchone()
                conn.execute("COMMIT")
            except PeerMailStoreError:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

        if row is None:
            raise PeerMailStoreError(ERROR_NOT_OBSERVED, "receipt not observed", status=404)
        matches = (
            row["peer_id"] == auth.peer_id
            and row["direction"] == auth.direction
            and row["target_instance_id"] == auth.target_instance_id
            and str(row["target_agent_id"]) == target_agent_id
            and row["envelope_digest"] == envelope_digest_hex
        )
        if not matches:
            raise PeerMailStoreError(ERROR_NOT_OBSERVED, "receipt not observed", status=404)
        if ts >= int(row["query_expires_at"]):
            raise PeerMailStoreError(ERROR_QUERY_EXPIRED, "receipt query window expired", status=410)
        return self._receipt_from_row(row)

    def get_stored_receipt_record(
        self, *, source_instance_id: str, remote_delivery_id: str
    ) -> dict[str, Any] | None:
        """Read the stored receipt row including parsed opaque remote_message_ref."""
        with closing(_connect(self.db_path)) as conn:
            row = conn.execute(
                """
                SELECT * FROM peer_ingest_receipts
                 WHERE source_instance_id = ? AND remote_delivery_id = ?
                """,
                (source_instance_id, remote_delivery_id),
            ).fetchone()
            if row is None:
                return None
            data = dict(row)
            parsed_ref = json.loads(str(data["remote_message_ref"]))
            data["remote_message_ref"] = parsed_ref
            data["remote_message_ref_obj"] = parsed_ref
            return data

    @staticmethod
    def _receipt_from_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "v": PROTOCOL_VERSION,
            "peer_id": str(row["peer_id"]),
            "direction": str(row["direction"]),
            "source_instance_id": str(row["source_instance_id"]),
            "remote_delivery_id": str(row["remote_delivery_id"]),
            "target_instance_id": str(row["target_instance_id"]),
            "target_agent_id": str(row["target_agent_id"]),
            "envelope_digest": str(row["envelope_digest"]),
            "delivered_at": int(row["delivered_at"]),
            "expires_at": int(row["expires_at"]),
        }

    def update_remote_author_display_snapshot(
        self,
        *,
        source_instance_id: str,
        source_agent_id: str,
        display_name_snapshot: str,
        now: int | None = None,
    ) -> dict[str, Any]:
        """Update receiver-local display-only snapshot without altering immutable source_name."""
        active_clock = self._resolve_clock(now=now)
        with closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                ts = int(active_clock())
                cur = conn.execute(
                    """
                    UPDATE peer_remote_authors
                       SET display_name_snapshot = ?, updated_at = ?
                     WHERE source_instance_id = ? AND source_agent_id = ?
                    """,
                    (display_name_snapshot, ts, source_instance_id, source_agent_id),
                )
                if cur.rowcount != 1:
                    raise PeerMailStoreError(ERROR_NOT_OBSERVED, "remote author not found", status=404)
                row = conn.execute(
                    """
                    SELECT * FROM peer_remote_authors
                     WHERE source_instance_id = ? AND source_agent_id = ?
                    """,
                    (source_instance_id, source_agent_id),
                ).fetchone()
                conn.execute("COMMIT")
                return dict(row)
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def lookup_outbox_by_request_uuid(
        self,
        *,
        source_agent_id: int,
        request_uuid: str,
        request_args_digest: str,
    ) -> dict[str, Any] | None:
        """Check per-sender (source_agent_id, request_uuid) idempotency using raw request_args_digest BEFORE alias/link/ref resolution."""
        clean_uuid = validate_request_uuid(request_uuid)
        with closing(_connect(self.db_path)) as conn:
            existing = conn.execute(
                "SELECT * FROM peer_outbox WHERE source_agent_id = ? AND request_uuid = ?",
                (int(source_agent_id), clean_uuid),
            ).fetchone()
        if existing is None:
            return None
        if not hmac.compare_digest(str(existing["request_args_digest"]), str(request_args_digest)):
            raise PeerMailStoreError(
                ERROR_IDEMPOTENCY_CONFLICT,
                "request_uuid already used by this sender for a different operation or payload",
                status=409,
            )
        return self._outbox_row_to_dict(existing)

    def enqueue_outbox_message(
        self,
        *,
        operation_kind: str = "send",
        request_uuid: str,
        request_args_digest: str | None = None,
        peer_id: str,
        direction: str,
        source_agent_id: int,
        target_agent_id: str,
        target_name: str,
        confirmation_id: str,
        confirmation_expires_at: int,
        origin_instance_id: str,
        origin_thread_id: str,
        reply_to: dict[str, str] | None,
        subject: str,
        body_md: str,
        importance: str = "normal",
        ack_required: bool = False,
        topic: str | None = None,
        now: int | None = None,
        clock: Callable[[], int] | None = None,
        before_commit_point: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """Enqueue one outbound peer delivery idempotently per (source_agent_id, request_uuid) with post-lock clock."""
        if operation_kind not in {"send", "reply"}:
            raise PeerMailStoreError(ERROR_INVALID_REQUEST, "operation_kind must be 'send' or 'reply'", status=400)
        clean_uuid = validate_request_uuid(request_uuid)
        effective_args_digest = (
            str(request_args_digest)
            if request_args_digest is not None
            else hashlib.sha256(
                canonical_json_bytes(
                    {
                        "operation_kind": operation_kind,
                        "peer_id": peer_id,
                        "direction": direction,
                        "target_agent_id": str(target_agent_id),
                        "target_name": target_name,
                        "reply_to": dict(reply_to) if reply_to is not None else None,
                        "subject": subject,
                        "body_md": body_md,
                        "importance": importance,
                        "ack_required": bool(ack_required),
                        "topic": topic,
                    }
                )
            ).hexdigest()
        )
        active_clock = self._resolve_clock(now=now, clock=clock)
        if before_commit_point is not None:
            before_commit_point()
        with closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                ts = int(active_clock())
                existing = conn.execute(
                    "SELECT * FROM peer_outbox WHERE source_agent_id = ? AND request_uuid = ?",
                    (int(source_agent_id), clean_uuid),
                ).fetchone()
                if existing is not None:
                    if not hmac.compare_digest(str(existing["request_args_digest"]), effective_args_digest):
                        raise PeerMailStoreError(
                            ERROR_IDEMPOTENCY_CONFLICT,
                            "request_uuid already used by this sender for a different operation or payload",
                            status=409,
                        )
                    conn.execute("COMMIT")
                    return self._outbox_row_to_dict(existing)

                link = conn.execute(
                    "SELECT * FROM peer_links WHERE peer_id = ? AND direction = ? AND role = 'outbound'",
                    (peer_id, direction),
                ).fetchone()
                if link is None or link["status"] != "active" or ts >= int(link["expires_at"]):
                    raise PeerMailStoreError(ERROR_NOT_AUTHORIZED, "active outbound peer link not found", status=403)

                blocked = conn.execute(
                    "SELECT 1 FROM peer_retired_agent_blocks WHERE peer_id = ? AND agent_id = ?",
                    (peer_id, int(source_agent_id)),
                ).fetchone()
                if blocked is not None:
                    raise PeerMailStoreError(
                        ERROR_NOT_AUTHORIZED,
                        "retired agent cannot send on an old peer pair even after unretire",
                        status=403,
                    )

                sender = conn.execute(
                    "SELECT id, name, retired_at FROM agents WHERE id = ?",
                    (source_agent_id,),
                ).fetchone()
                if sender is None or sender["retired_at"] is not None:
                    raise PeerMailStoreError(ERROR_NOT_AUTHORIZED, "sender agent is missing or retired", status=403)

                source_name = str(sender["name"])
                expires_at = min(ts + MAX_ENVELOPE_TTL_SECONDS, int(confirmation_expires_at), int(link["expires_at"]))
                if ts >= expires_at:
                    raise PeerMailStoreError(ERROR_PUSH_EXPIRED, "confirmation or peer link already expired", status=410)

                remote_delivery_id = str(uuid.uuid4())
                envelope: dict[str, Any] = {
                    "v": PROTOCOL_VERSION,
                    "peer_id": peer_id,
                    "direction": direction,
                    "source_instance_id": str(link["local_instance_id"]),
                    "target_instance_id": str(link["remote_instance_id"]),
                    "remote_delivery_id": remote_delivery_id,
                    "source_agent_id": str(int(sender["id"])),
                    "source_name": source_name,
                    "target_agent_id": str(target_agent_id),
                    "target_name": target_name,
                    "kind": "to",
                    "confirmation_id": confirmation_id,
                    "origin_instance_id": origin_instance_id,
                    "origin_thread_id": origin_thread_id,
                    "reply_to": dict(reply_to) if reply_to is not None else None,
                    "subject": subject,
                    "body_md": body_md,
                    "created_at": ts,
                    "expires_at": expires_at,
                    "importance": importance,
                    "ack_required": bool(ack_required),
                    "topic": topic,
                }
                clean_env = validate_push_envelope(envelope)
                env_bytes = canonical_json_bytes(clean_env)
                digest = envelope_digest(clean_env)

                cur = conn.execute(
                    """
                    INSERT INTO peer_outbox (
                        operation_kind, request_uuid, request_args_digest, peer_id, direction, source_instance_id, target_instance_id,
                        remote_delivery_id, source_agent_id, source_name, target_agent_id, target_name,
                        kind, confirmation_id, origin_instance_id, origin_thread_id,
                        reply_to_source_instance_id, reply_to_remote_delivery_id,
                        subject, body_md, created_at, expires_at,
                        importance, ack_required, topic,
                        envelope_json, envelope_digest, status, attempt_count, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'to', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Queued', 0, ?)
                    """,
                    (
                        operation_kind,
                        clean_uuid,
                        effective_args_digest,
                        peer_id,
                        direction,
                        clean_env["source_instance_id"],
                        clean_env["target_instance_id"],
                        remote_delivery_id,
                        int(sender["id"]),
                        source_name,
                        str(target_agent_id),
                        target_name,
                        confirmation_id,
                        origin_instance_id,
                        origin_thread_id,
                        reply_to["source_instance_id"] if reply_to else None,
                        reply_to["remote_delivery_id"] if reply_to else None,
                        subject,
                        body_md,
                        ts,
                        expires_at,
                        importance,
                        1 if ack_required else 0,
                        topic,
                        env_bytes.decode("utf-8"),
                        digest,
                        ts,
                    ),
                )
                row = conn.execute("SELECT * FROM peer_outbox WHERE id = ?", (int(cur.lastrowid),)).fetchone()
                conn.execute("COMMIT")
                return self._outbox_row_to_dict(row)
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def begin_delivery_attempt(
        self,
        outbox_id: int,
        *,
        now: int | None = None,
        clock: Callable[[], int] | None = None,
        before_commit_point: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """Atomically transition a queued/unknown outbox entry to 'Delivery unknown' using post-lock clock."""
        active_clock = self._resolve_clock(now=now, clock=clock)
        if before_commit_point is not None:
            before_commit_point()
        with closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                ts = int(active_clock())
                row = conn.execute("SELECT * FROM peer_outbox WHERE id = ?", (outbox_id,)).fetchone()
                if row is None:
                    raise PeerMailStoreError(ERROR_NOT_OBSERVED, "outbox record not found", status=404)
                if row["status"] in {"Failed", "Expired", "Delivered"}:
                    raise PeerMailStoreError(
                        ERROR_INVALID_REQUEST,
                        f"cannot start delivery attempt for terminal outbox status {row['status']!r}",
                        status=409,
                    )
                if ts >= int(row["expires_at"]):
                    raise PeerMailStoreError(
                        ERROR_PUSH_EXPIRED,
                        "outbox delivery has passed its expires_at deadline",
                        status=410,
                    )
                link = conn.execute(
                    "SELECT status, expires_at FROM peer_links WHERE peer_id = ? AND direction = ? AND role = 'outbound'",
                    (row["peer_id"], row["direction"]),
                ).fetchone()
                if link is None or link["status"] != "active" or ts >= int(link["expires_at"]):
                    raise PeerMailStoreError(ERROR_NOT_AUTHORIZED, "outbound peer link is revoked or expired", status=403)
                blocked = conn.execute(
                    "SELECT 1 FROM peer_retired_agent_blocks WHERE peer_id = ? AND agent_id = ?",
                    (row["peer_id"], int(row["source_agent_id"])),
                ).fetchone()
                if blocked is not None:
                    raise PeerMailStoreError(
                        ERROR_NOT_AUTHORIZED,
                        "retired sender cannot resume pending or prior sends on an old peer pair",
                        status=403,
                    )
                sender = conn.execute(
                    "SELECT retired_at FROM agents WHERE id = ?",
                    (row["source_agent_id"],),
                ).fetchone()
                if sender is None or sender["retired_at"] is not None:
                    raise PeerMailStoreError(ERROR_NOT_AUTHORIZED, "sender agent is retired", status=403)

                conn.execute(
                    """
                    UPDATE peer_outbox
                       SET status = 'Delivery unknown',
                           attempt_count = attempt_count + 1,
                           first_attempt_at = COALESCE(first_attempt_at, ?),
                           last_attempt_at = ?,
                           updated_at = ?
                     WHERE id = ?
                    """,
                    (ts, ts, ts, outbox_id),
                )
                updated = conn.execute("SELECT * FROM peer_outbox WHERE id = ?", (outbox_id,)).fetchone()
                conn.execute("COMMIT")
                return self._outbox_row_to_dict(updated)
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def claim_initial_delivery_attempt(
        self,
        outbox_id: int,
        *,
        now: int | None = None,
        clock: Callable[[], int] | None = None,
        before_commit_point: Callable[[], None] | None = None,
    ) -> tuple[bool, dict[str, Any]]:
        """Atomically claim the single initial tool-driven attempt (Queued & attempt_count == 0) in BEGIN IMMEDIATE.

        If the row has already transitioned to any non-Queued status (Failed, Expired, Delivered,
        Delivery unknown) or attempt_count > 0, makes no changes and returns (False, current_outbox_row)
        so callers return saved state without raising 409 or double-attempting.
        """
        active_clock = self._resolve_clock(now=now, clock=clock)
        if before_commit_point is not None:
            before_commit_point()
        with closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                ts = int(active_clock())
                row = conn.execute("SELECT * FROM peer_outbox WHERE id = ?", (outbox_id,)).fetchone()
                if row is None:
                    raise PeerMailStoreError(ERROR_NOT_OBSERVED, "outbox record not found", status=404)
                if row["status"] != "Queued" or int(row["attempt_count"]) != 0:
                    current = self._outbox_row_to_dict(row)
                    conn.execute("COMMIT")
                    return False, current
                if ts >= int(row["expires_at"]):
                    raise PeerMailStoreError(
                        ERROR_PUSH_EXPIRED,
                        "outbox delivery has passed its expires_at deadline",
                        status=410,
                    )
                link = conn.execute(
                    """
                    SELECT status, expires_at, local_instance_id, remote_instance_id
                      FROM peer_links
                     WHERE peer_id = ? AND direction = ? AND role = 'outbound'
                    """,
                    (row["peer_id"], row["direction"]),
                ).fetchone()
                if (
                    link is None
                    or link["status"] != "active"
                    or ts >= int(link["expires_at"])
                    or str(link["local_instance_id"]) != str(row["source_instance_id"])
                    or str(link["remote_instance_id"]) != str(row["target_instance_id"])
                ):
                    raise PeerMailStoreError(ERROR_NOT_AUTHORIZED, "outbound peer link is revoked or expired", status=403)
                blocked = conn.execute(
                    "SELECT 1 FROM peer_retired_agent_blocks WHERE peer_id = ? AND agent_id = ?",
                    (row["peer_id"], int(row["source_agent_id"])),
                ).fetchone()
                if blocked is not None:
                    raise PeerMailStoreError(
                        ERROR_NOT_AUTHORIZED,
                        "retired sender cannot resume pending or prior sends on an old peer pair",
                        status=403,
                    )
                sender = conn.execute(
                    "SELECT retired_at FROM agents WHERE id = ?",
                    (row["source_agent_id"],),
                ).fetchone()
                if sender is None or sender["retired_at"] is not None:
                    raise PeerMailStoreError(ERROR_NOT_AUTHORIZED, "sender agent is retired", status=403)

                conn.execute(
                    """
                    UPDATE peer_outbox
                       SET status = 'Delivery unknown',
                           attempt_count = 1,
                           first_attempt_at = ?,
                           last_attempt_at = ?,
                           updated_at = ?
                     WHERE id = ?
                       AND status = 'Queued'
                       AND attempt_count = 0
                    """,
                    (ts, ts, ts, outbox_id),
                )
                updated = conn.execute("SELECT * FROM peer_outbox WHERE id = ?", (outbox_id,)).fetchone()
                conn.execute("COMMIT")
                return True, self._outbox_row_to_dict(updated)
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def finalize_unattempted_outbox(
        self,
        outbox_id: int,
        *,
        terminal_status: str,
        reason: str,
        now: int | None = None,
    ) -> dict[str, Any]:
        """Transition an outbox row to Failed/Expired ONLY if local non-attempt is proven atomically."""
        if terminal_status not in {"Failed", "Expired"}:
            raise PeerMailStoreError(ERROR_INVALID_REQUEST, "terminal_status must be 'Failed' or 'Expired'", status=400)
        active_clock = self._resolve_clock(now=now)
        with closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                ts = int(active_clock())
                row = conn.execute("SELECT * FROM peer_outbox WHERE id = ?", (outbox_id,)).fetchone()
                if row is None:
                    raise PeerMailStoreError(ERROR_NOT_OBSERVED, "outbox record not found", status=404)
                if row["status"] != "Queued" or int(row["attempt_count"]) != 0 or row["first_attempt_at"] is not None:
                    raise PeerMailStoreError(
                        ERROR_INVALID_REQUEST,
                        "cannot finalize outbox as Failed/Expired once delivery attempt has started",
                        status=409,
                    )
                conn.execute(
                    """
                    UPDATE peer_outbox
                       SET status = ?, terminal_reason = ?, updated_at = ?
                     WHERE id = ?
                    """,
                    (terminal_status, reason, ts, outbox_id),
                )
                updated = conn.execute("SELECT * FROM peer_outbox WHERE id = ?", (outbox_id,)).fetchone()
                conn.execute("COMMIT")
                return self._outbox_row_to_dict(updated)
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def confirm_outbox_delivered(
        self,
        outbox_id: int,
        receipt: Mapping[str, Any],
        *,
        now: int | None = None,
        clock: Callable[[], int] | None = None,
    ) -> dict[str, Any]:
        """Confirm outbox delivery only when the verified receipt matches every outbox field."""
        active_clock = self._resolve_clock(now=now, clock=clock)
        with closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                ts = int(active_clock())
                row = conn.execute("SELECT * FROM peer_outbox WHERE id = ?", (outbox_id,)).fetchone()
                if row is None:
                    raise PeerMailStoreError(ERROR_NOT_OBSERVED, "outbox record not found", status=404)
                matches = (
                    receipt.get("v") == PROTOCOL_VERSION
                    and receipt.get("peer_id") == row["peer_id"]
                    and receipt.get("direction") == row["direction"]
                    and receipt.get("source_instance_id") == row["source_instance_id"]
                    and receipt.get("remote_delivery_id") == row["remote_delivery_id"]
                    and receipt.get("target_instance_id") == row["target_instance_id"]
                    and receipt.get("target_agent_id") == str(row["target_agent_id"])
                    and receipt.get("envelope_digest") == row["envelope_digest"]
                    and receipt.get("expires_at") == int(row["expires_at"])
                )
                if not matches:
                    raise PeerMailStoreError(
                        ERROR_NOT_AUTHORIZED,
                        "receipt does not match outbox record",
                        status=403,
                    )
                conn.execute(
                    """
                    UPDATE peer_outbox
                       SET status = 'Delivered',
                           delivered_at = ?,
                           receipt_json = ?,
                           updated_at = ?
                     WHERE id = ?
                    """,
                    (
                        int(receipt["delivered_at"]),
                        json.dumps(dict(receipt), ensure_ascii=False, separators=(",", ":")),
                        ts,
                        outbox_id,
                    ),
                )
                updated = conn.execute("SELECT * FROM peer_outbox WHERE id = ?", (outbox_id,)).fetchone()
                conn.execute("COMMIT")
                return self._outbox_row_to_dict(updated)
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise

    def get_outbox_message(self, outbox_id: int) -> dict[str, Any] | None:
        with closing(_connect(self.db_path)) as conn:
            row = conn.execute("SELECT * FROM peer_outbox WHERE id = ?", (outbox_id,)).fetchone()
            return self._outbox_row_to_dict(row) if row is not None else None

    @staticmethod
    def _outbox_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["envelope"] = json.loads(data["envelope_json"])
        data["receipt"] = json.loads(data["receipt_json"]) if data.get("receipt_json") else None
        data["ack_required"] = bool(data["ack_required"])
        return data

    def list_remote_inbox(
        self,
        *,
        target_agent_id: int,
        peer_cursor: str | None = None,
        limit: int = 20,
        include_bodies: bool = False,
    ) -> dict[str, Any]:
        """Cursor-paginated remote inbox with principal+stream-bound cursor, limit 1..100, and DB-issued opaque refs."""
        if type(limit) is not int or not 1 <= limit <= 100:
            raise PeerMailStoreError(ERROR_INVALID_REQUEST, "limit must be between 1 and 100", status=400)
        if type(include_bodies) is not bool:
            raise PeerMailStoreError(ERROR_INVALID_REQUEST, "include_bodies must be a boolean", status=400)

        with closing(_connect(self.db_path)) as conn:
            after_id = self._decode_peer_cursor(conn, target_agent_id=target_agent_id, cursor=peer_cursor)
            query = """
                SELECT m.*, r.kind AS recipient_kind, r.read_at, r.ack_at,
                       a.display_name_snapshot,
                       ir.ref_token AS issued_msg_ref_token,
                       (SELECT pl.remote_label FROM peer_links pl
                         WHERE pl.peer_id = m.peer_id AND pl.direction = m.direction
                         LIMIT 1) AS remote_label
                  FROM peer_remote_messages m
                  JOIN peer_remote_recipients r
                    ON r.remote_message_id = m.id AND r.target_agent_id = m.target_agent_id
                  JOIN peer_issued_refs ir
                    ON ir.ref_kind = 'message'
                   AND ir.owner_agent_id = m.target_agent_id
                   AND ir.remote_message_id = m.id
                  LEFT JOIN peer_remote_authors a
                    ON a.source_instance_id = m.source_instance_id
                   AND a.source_agent_id = m.source_agent_id
                 WHERE r.target_agent_id = ? AND m.id > ?
                 ORDER BY m.id ASC
                 LIMIT ?
            """
            rows = conn.execute(query, (int(target_agent_id), after_id, limit + 1)).fetchall()
            if self.on_list_remote_inbox_page is not None:
                self.on_list_remote_inbox_page()
            has_more = len(rows) > limit
            page_rows = rows[:limit]
            items = [self._remote_message_row_to_item(row, include_body=include_bodies) for row in page_rows]
            next_pos = int(page_rows[-1]["id"]) if page_rows else after_id
            next_cursor = self._encode_peer_cursor(conn, target_agent_id=target_agent_id, after_id=next_pos)
            return {
                "items": items,
                "next_peer_cursor": next_cursor,
                "has_more": has_more,
            }

    def get_remote_message_for_agent(
        self,
        *,
        target_agent_id: int,
        peer_message_ref: Mapping[str, Any],
        include_body: bool = True,
    ) -> dict[str, Any]:
        """Authorized single-item read via DB-issued opaque ref; foreign & unknown refs yield identical non-disclosing error."""
        clean_ref = validate_opaque_ref_object(peer_message_ref, field="peer_message_ref")
        with closing(_connect(self.db_path)) as conn:
            issued = conn.execute(
                """
                SELECT owner_agent_id, ref_version, ref_kind, remote_message_id
                  FROM peer_issued_refs
                 WHERE ref_token = ?
                """,
                (clean_ref["ref"],),
            ).fetchone()
            if (
                issued is None
                or int(issued["ref_version"]) != PROTOCOL_VERSION
                or issued["ref_kind"] != "message"
                or int(issued["owner_agent_id"]) != int(target_agent_id)
                or issued["remote_message_id"] is None
            ):
                raise PeerMailStoreError(
                    ERROR_REMOTE_MESSAGE_NOT_FOUND,
                    REMOTE_MESSAGE_NOT_FOUND_MESSAGE,
                    status=404,
                )
            row = conn.execute(
                """
                SELECT m.*, r.kind AS recipient_kind, r.read_at, r.ack_at,
                       a.display_name_snapshot,
                       ir.ref_token AS issued_msg_ref_token,
                       (SELECT pl.remote_label FROM peer_links pl
                         WHERE pl.peer_id = m.peer_id AND pl.direction = m.direction
                         LIMIT 1) AS remote_label
                  FROM peer_remote_messages m
                  JOIN peer_remote_recipients r
                    ON r.remote_message_id = m.id AND r.target_agent_id = m.target_agent_id
                  JOIN peer_issued_refs ir
                    ON ir.ref_kind = 'message'
                   AND ir.owner_agent_id = m.target_agent_id
                   AND ir.remote_message_id = m.id
                  LEFT JOIN peer_remote_authors a
                    ON a.source_instance_id = m.source_instance_id
                   AND a.source_agent_id = m.source_agent_id
                 WHERE m.id = ? AND r.target_agent_id = ?
                """,
                (int(issued["remote_message_id"]), int(target_agent_id)),
            ).fetchone()
        if row is None:
            raise PeerMailStoreError(
                ERROR_REMOTE_MESSAGE_NOT_FOUND,
                REMOTE_MESSAGE_NOT_FOUND_MESSAGE,
                status=404,
            )
        return self._remote_message_row_to_item(row, include_body=include_body)

    @staticmethod
    def _remote_message_row_to_item(row: sqlite3.Row, *, include_body: bool) -> dict[str, Any]:
        remote_label = row["remote_label"] or row["source_instance_id"]
        display_name = row["display_name_snapshot"] or row["source_name"]
        target_agent_id = int(row["target_agent_id"])
        remote_id = int(row["id"])
        peer_msg_ref = {"v": PROTOCOL_VERSION, "ref": str(row["issued_msg_ref_token"])}
        item: dict[str, Any] = {
            "mail_capability": "peer_mail_v1",
            "scope": "remote",
            "id": remote_id,
            "peer_message_ref": peer_msg_ref,
            "peer_id": str(row["peer_id"]),
            "direction": str(row["direction"]),
            "source_instance_id": str(row["source_instance_id"]),
            "remote_delivery_id": str(row["remote_delivery_id"]),
            "source_agent_id": str(row["source_agent_id"]),
            "source_name": str(row["source_name"]),
            "display_name_snapshot": str(display_name),
            "from": f"@{row['source_name']}@{remote_label}",
            "target_agent_id": str(target_agent_id),
            "target_name": str(row["target_name"]),
            "kind": str(row["recipient_kind"]),
            "thread_id": str(row["origin_thread_id"]),
            "thread_key": {
                "origin_instance_id": str(row["origin_instance_id"]),
                "origin_thread_id": str(row["origin_thread_id"]),
            },
            "reply_to": (
                {
                    "source_instance_id": str(row["reply_to_source_instance_id"]),
                    "remote_delivery_id": str(row["reply_to_remote_delivery_id"]),
                }
                if row["reply_to_remote_delivery_id"]
                else None
            ),
            "subject": str(row["subject"]),
            "created_at": int(row["created_at"]),
            "expires_at": int(row["expires_at"]),
            "importance": str(row["importance"]),
            "ack_required": bool(row["ack_required"]),
            "topic": row["topic"],
            "envelope_digest": str(row["envelope_digest"]),
            "ingested_at": int(row["ingested_at"]),
        }
        if include_body:
            item["body_md"] = str(row["body_md"])
        return item

    def list_human_notifications(
        self,
        *,
        target_agent_id: int | None = None,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if target_agent_id is not None:
            clauses.append("target_agent_id = ?")
            params.append(target_agent_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with closing(_connect(self.db_path)) as conn:
            rows = conn.execute(
                f"SELECT * FROM peer_human_notifications{where_sql} ORDER BY created_at ASC, remote_message_id ASC",
                tuple(params),
            ).fetchall()
        results: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            item["payload"] = json.loads(item["payload_json"])
            results.append(item)
        return results

    def list_wake_queue(
        self,
        *,
        target_agent_id: int | None = None,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if target_agent_id is not None:
            clauses.append("target_agent_id = ?")
            params.append(target_agent_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        where_sql = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with closing(_connect(self.db_path)) as conn:
            rows = conn.execute(
                f"SELECT * FROM peer_wake_queue{where_sql} ORDER BY created_at ASC, remote_message_id ASC",
                tuple(params),
            ).fetchall()
        return [dict(row) for row in rows]

    def table_counts(self) -> dict[str, int]:
        tables = (
            "address_confirmations",
            "peer_issued_refs",
            "peer_remote_authors",
            "peer_ingest_receipts",
            "peer_remote_messages",
            "peer_remote_recipients",
            "peer_human_notifications",
            "peer_wake_approvals",
            "peer_wake_queue",
            "peer_outbox",
        )
        with closing(_connect(self.db_path)) as conn:
            return {
                name: int(conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0])
                for name in tables
            }

    def list_peer_links(self) -> list[dict[str, Any]]:
        with closing(_connect(self.db_path)) as conn:
            rows = conn.execute(
                "SELECT * FROM peer_links ORDER BY peer_id ASC, direction ASC"
            ).fetchall()
        return [dict(row) for row in rows]

    def get_agent_by_name(self, name: str) -> dict[str, Any] | None:
        with closing(_connect(self.db_path)) as conn:
            row = conn.execute(
                "SELECT id, project_id, name, contact_policy, retired_at FROM agents WHERE lower(name) = lower(?) LIMIT 1",
                (name,),
            ).fetchone()
        return dict(row) if row is not None else None

    def get_remote_message_id_by_delivery(
        self, source_instance_id: str, remote_delivery_id: str
    ) -> int | None:
        with closing(_connect(self.db_path)) as conn:
            row = conn.execute(
                "SELECT id FROM peer_remote_messages WHERE source_instance_id = ? AND remote_delivery_id = ?",
                (source_instance_id, remote_delivery_id),
            ).fetchone()
        return int(row["id"]) if row is not None else None

    def get_eligible_wake_signal_record(
        self, remote_message_id: int, *, now: int | None = None
    ) -> dict[str, Any] | None:
        """Return wake signal metadata only when queue is pending and both link and wake approval are active."""
        ts = int(self._resolve_clock(now=now)())
        with closing(_connect(self.db_path)) as conn:
            row = conn.execute(
                """
                SELECT
                    q.notification_id,
                    q.remote_message_id,
                    q.source_agent_id,
                    m.source_name,
                    m.importance,
                    a.name AS recipient_name,
                    l.remote_label,
                    r.remote_message_ref
                FROM peer_wake_queue AS q
                JOIN peer_remote_messages AS m ON m.id = q.remote_message_id
                JOIN agents AS a ON a.id = q.target_agent_id
                JOIN peer_links AS l
                  ON l.peer_id = q.peer_id AND l.direction = q.direction
                JOIN peer_wake_approvals AS w
                  ON w.peer_id = q.peer_id
                 AND w.direction = q.direction
                 AND w.source_instance_id = q.source_instance_id
                 AND w.source_agent_id = q.source_agent_id
                 AND w.target_agent_id = q.target_agent_id
                JOIN peer_ingest_receipts AS r
                  ON r.source_instance_id = m.source_instance_id
                 AND r.remote_delivery_id = m.remote_delivery_id
                WHERE q.remote_message_id = ?
                  AND q.status = 'pending'
                  AND a.retired_at IS NULL
                  AND l.status = 'active'
                  AND l.expires_at > ?
                  AND w.status = 'approved'
                """,
                (int(remote_message_id), ts),
            ).fetchone()
        if row is None:
            return None
        record = dict(row)
        record["peer_message_ref"] = json.loads(str(record.pop("remote_message_ref")))
        return record

    def mark_wake_queue_completed(self, remote_message_id: int, *, now: int | None = None) -> bool:
        ts = int(self._resolve_clock(now=now)())
        with closing(_connect(self.db_path)) as conn:
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.execute(
                """
                UPDATE peer_wake_queue
                   SET status = 'completed', updated_at = ?
                 WHERE remote_message_id = ? AND status = 'pending'
                """,
                (ts, int(remote_message_id)),
            )
            conn.execute("COMMIT")
            return cur.rowcount > 0

    def list_remote_message_ids_for_peer(
        self, peer_id: str, *, direction: str | None = None, target_agent_id: int | None = None
    ) -> list[tuple[str, int]]:
        """Return (recipient_name, remote_message_id) pairs for peer messages (used to clear signal files on revoke)."""
        clauses = ["m.peer_id = ?"]
        params: list[Any] = [peer_id]
        if direction is not None:
            clauses.append("m.direction = ?")
            params.append(direction)
        if target_agent_id is not None:
            clauses.append("m.target_agent_id = ?")
            params.append(int(target_agent_id))
        with closing(_connect(self.db_path)) as conn:
            rows = conn.execute(
                f"""
                SELECT a.name AS recipient_name, m.id AS remote_message_id
                FROM peer_remote_messages AS m
                JOIN agents AS a ON a.id = m.target_agent_id
                WHERE {' AND '.join(clauses)}
                """,
                tuple(params),
            ).fetchall()
        return [(str(r["recipient_name"]), int(r["remote_message_id"])) for r in rows]
