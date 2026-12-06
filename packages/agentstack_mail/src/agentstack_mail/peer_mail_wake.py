"""Lean signal emitter bridging approved Peer-Mail v1 ingests into the existing ORRERY Mail wake pipeline."""

from __future__ import annotations

import datetime
import json
import os
import re
import secrets
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from .peer_mail_store import PeerMailStore

PEER_SIGNAL_MESSAGE_ID_OFFSET = 1_000_000_000
PEER_SIGNAL_SUBJECT = "Remote Mail notification (peer_mail_v1)"
_SAFE_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_SAFE_NOTIFICATION_ID_RE = re.compile(r"^pm1n-[0-9a-f]{32}$")
_VALID_IMPORTANCE = frozenset({"low", "normal", "high", "urgent"})


def _safe_identifier(value: str, *, fallback: str) -> str:
    if isinstance(value, str) and _SAFE_IDENTIFIER_RE.fullmatch(value):
        return value
    if _SAFE_IDENTIFIER_RE.fullmatch(fallback):
        return fallback
    raise ValueError(f"invalid peer wake identifier fallback: {fallback!r}")


def _validate_path_component(value: str, *, field: str) -> str:
    if not isinstance(value, str) or not value or "/" in value or "\\" in value or value in {".", ".."}:
        raise ValueError(f"invalid {field}: {value!r}")
    return value


def format_peer_wake_signal(
    *,
    project_slug: str,
    recipient_name: str,
    remote_message_id: int,
    notification_id: str,
    source_name: str,
    source_agent_id: str,
    remote_label: str,
    importance: str,
    peer_message_ref: Mapping[str, Any],
    timestamp: str | None = None,
) -> dict[str, Any]:
    """Build a metadata-only ORRERY Mail .signal JSON payload (zero free-form subject or body)."""
    if type(remote_message_id) is not int or remote_message_id <= 0:
        raise ValueError("remote_message_id must be a positive integer")
    if not isinstance(notification_id, str) or not _SAFE_NOTIFICATION_ID_RE.fullmatch(notification_id):
        raise ValueError("notification_id must match opaque pm1n-<32hex> format")
    clean_slug = _validate_path_component(project_slug, field="project_slug")
    clean_recipient = _validate_path_component(recipient_name, field="recipient_name")

    safe_agent_id = re.sub(r"[^A-Za-z0-9._-]", "_", str(source_agent_id or "remote"))[:48] or "remote"
    safe_sender = _safe_identifier(source_name, fallback=f"agent-{safe_agent_id}")
    safe_label = _safe_identifier(remote_label, fallback="peer")
    norm_importance = str(importance or "normal").strip().lower()
    if norm_importance not in _VALID_IMPORTANCE:
        norm_importance = "normal"

    ref_obj = dict(peer_message_ref)
    ref_json = json.dumps(ref_obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    ts_iso = timestamp or datetime.datetime.now(datetime.timezone.utc).isoformat()

    body_snippet = (
        f"notification_id={notification_id}\n"
        f"peer_message_ref={ref_json}\n"
        'Use fetch_inbox(mail_capability="peer_mail_v1", peer_message_ref=..., include_bodies=true) '
        "to read, and reply_message(...) to reply."
    )
    return {
        "timestamp": ts_iso,
        "project": clean_slug,
        "agent": clean_recipient,
        "message": {
            "id": PEER_SIGNAL_MESSAGE_ID_OFFSET + remote_message_id,
            "from": f"{safe_sender}@{safe_label}",
            "subject": PEER_SIGNAL_SUBJECT,
            "importance": norm_importance,
            "body_snippet": body_snippet,
            "body_truncated": False,
            "peer_message_ref": ref_obj,
        },
    }


def _agent_signal_dir(signals_dir: str | Path, project_slug: str, agent_name: str) -> Path:
    clean_slug = _validate_path_component(project_slug, field="project_slug")
    clean_agent = _validate_path_component(agent_name, field="agent_name")
    return Path(signals_dir) / "projects" / clean_slug / "agents" / clean_agent


def emit_peer_wake_signal(
    store: PeerMailStore,
    remote_message_id: int,
    *,
    signals_dir: str | Path,
    project_slug: str,
    now: int | None = None,
) -> Path | None:
    """Atomically emit a 0600 .signal file for an approved pending remote message and mark wake queue completed."""
    record = store.get_eligible_wake_signal_record(remote_message_id, now=now)
    if record is None:
        return None

    payload = format_peer_wake_signal(
        project_slug=project_slug,
        recipient_name=str(record["recipient_name"]),
        remote_message_id=int(record["remote_message_id"]),
        notification_id=str(record["notification_id"]),
        source_name=str(record["source_name"]),
        source_agent_id=str(record["source_agent_id"]),
        remote_label=str(record["remote_label"]),
        importance=str(record["importance"]),
        peer_message_ref=record["peer_message_ref"],
    )
    agent_dir = _agent_signal_dir(signals_dir, project_slug, str(record["recipient_name"]))
    agent_dir.mkdir(parents=True, exist_ok=True)
    target_path = agent_dir / f"peer_{int(record['remote_message_id'])}.signal"
    tmp_path = agent_dir / f".peer_{int(record['remote_message_id'])}.{secrets.token_hex(4)}.tmp"
    encoded = (json.dumps(payload, ensure_ascii=True, indent=2) + "\n").encode("utf-8")

    fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, encoded)
    finally:
        os.close(fd)
    try:
        os.chmod(tmp_path, 0o600)
    except OSError:
        pass
    os.replace(tmp_path, target_path)
    try:
        os.chmod(target_path, 0o600)
    except OSError:
        pass

    if store.get_eligible_wake_signal_record(int(record["remote_message_id"]), now=now) is None:
        target_path.unlink(missing_ok=True)
        return None

    store.mark_wake_queue_completed(int(record["remote_message_id"]), now=now)
    return target_path


def reconcile_pending_wake_signals(
    store: PeerMailStore,
    *,
    signals_dir: str | Path,
    project_slug: str,
    now: int | None = None,
) -> int:
    """Emit signal files for any pending approved wake queue rows left across a restart."""
    emitted = 0
    for row in store.list_wake_queue(status="pending"):
        if emit_peer_wake_signal(
            store,
            int(row["remote_message_id"]),
            signals_dir=signals_dir,
            project_slug=project_slug,
            now=now,
        ) is not None:
            emitted += 1
    return emitted


def clear_peer_wake_signals(
    signals_dir: str | Path,
    project_slug: str,
    agent_name: str | None = None,
    *,
    remote_message_ids: Iterable[int] | None = None,
) -> int:
    """Remove pending peer_*.signal files for an agent (or all agents in the project) on revocation."""
    clean_slug = _validate_path_component(project_slug, field="project_slug")
    agents_root = Path(signals_dir) / "projects" / clean_slug / "agents"
    if not agents_root.is_dir():
        return 0

    if agent_name is not None:
        dirs = [_agent_signal_dir(signals_dir, clean_slug, agent_name)]
    else:
        dirs = [entry for entry in agents_root.iterdir() if entry.is_dir()]

    id_filter = {int(mid) for mid in remote_message_ids} if remote_message_ids is not None else None
    removed = 0
    for agent_dir in dirs:
        if not agent_dir.is_dir():
            continue
        if id_filter is not None:
            candidates = [agent_dir / f"peer_{mid}.signal" for mid in id_filter]
        else:
            candidates = list(agent_dir.glob("peer_*.signal"))
        for path in candidates:
            try:
                if path.is_file() or path.is_symlink():
                    path.unlink()
                    removed += 1
            except OSError:
                continue
    return removed
