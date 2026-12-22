"""Offline Mail/delivery migration helpers and signal envelope validation."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from .namespace_state_io import (
    StateMigrationError,
    connection,
    rows,
    tables,
    tree_manifest,
)


def timestamp(value: str) -> datetime:
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return (
            result.replace(tzinfo=timezone.utc)
            if result.tzinfo is None
            else result.astimezone(timezone.utc)
        )
    except (ValueError, TypeError, AttributeError):
        raise StateMigrationError("INVALID_STATE_TIMESTAMP") from None


def quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def mail_rows(path: Path) -> dict[str, list[dict]]:
    with connection(path) as database:
        if (
            database.execute("PRAGMA quick_check").fetchone()[0] != "ok"
            or database.execute("PRAGMA foreign_key_check").fetchall()
        ):
            raise StateMigrationError("SOURCE_DATABASE_INVALID")
        return {name: rows(database, name) for name in tables(database)}


DELIVERY_SQL = """CREATE TABLE codex_app_delivery_state(
mail_instance_id TEXT NOT NULL, agent_id INTEGER NOT NULL CHECK(agent_id>0), message_id INTEGER NOT NULL CHECK(message_id>0),
status TEXT NOT NULL CHECK(status IN ('pending','leased','delivered','failed','dead_letter')),
lease_owner TEXT, lease_expires_at TEXT, attempt_count INTEGER NOT NULL CHECK(attempt_count>=0),last_error TEXT,
created_at TEXT NOT NULL,updated_at TEXT NOT NULL,delivered_at TEXT,legacy_project_key TEXT,legacy_agent_name TEXT,
policy_json TEXT NOT NULL,next_attempt_at TEXT NOT NULL,coalesce_ready_at TEXT NOT NULL,
PRIMARY KEY(mail_instance_id,agent_id,message_id),
CHECK((status='leased' AND lease_owner IS NOT NULL AND lease_expires_at IS NOT NULL) OR (status<>'leased' AND lease_owner IS NULL AND lease_expires_at IS NULL)),
CHECK((status='delivered' AND delivered_at IS NOT NULL) OR (status<>'delivered' AND delivered_at IS NULL)))"""


def same_rows(left: list[dict], right: list[dict]) -> bool:
    def ordered(values):
        return sorted(
            values,
            key=lambda row: json.dumps(
                row, sort_keys=True, default=lambda value: {"bytes": value.hex()}
            ),
        )

    return ordered(left) == ordered(right)


def _signal_envelope(
    signals, resolved, relative, projects, agents, messages, recipients
):
    parts = Path(relative).parts
    if (
        len(parts) not in (4, 5)
        or parts[0] != "projects"
        or parts[2] != "agents"
        or parts[1] not in projects
    ):
        raise StateMigrationError("SIGNAL_LAYOUT_UNKNOWN")
    per_message = len(parts) == 5
    name = parts[3] if per_message else parts[3].removesuffix(".signal")
    if not per_message and not parts[3].endswith(".signal"):
        raise StateMigrationError("SIGNAL_LAYOUT_UNKNOWN")
    agent = agents.get((projects[parts[1]], name))
    if agent is None:
        raise StateMigrationError("SIGNAL_AGENT_UNKNOWN")
    try:
        payload = json.loads((signals / relative).read_text())
    except (ValueError, UnicodeError):
        raise StateMigrationError("SIGNAL_PAYLOAD_INVALID") from None
    if not isinstance(payload, dict):
        raise StateMigrationError("SIGNAL_PAYLOAD_INVALID")
    if payload.get("project") != parts[1] or payload.get("agent") != name:
        raise StateMigrationError("SIGNAL_IDENTITY_MISMATCH")
    metadata = payload.get("message")
    if metadata is not None and not isinstance(metadata, dict):
        raise StateMigrationError("SIGNAL_PAYLOAD_INVALID")
    message = (metadata or {}).get("id")
    if per_message:
        stem = parts[4].removesuffix(".signal")
        if (
            not stem.isascii()
            or not 1 <= len(stem) <= 19
            or not stem.isdecimal()
            or int(stem) <= 0
            or parts[4] != str(int(stem)) + ".signal"
        ):
            raise StateMigrationError("SIGNAL_FILE_ID_INVALID")
        file_id = int(stem)
        if message is not None and (type(message) is not int or message != file_id):
            raise StateMigrationError("SIGNAL_IDENTITY_MISMATCH")
        message = file_id
    if message is not None:
        if (
            type(message) is not int
            or message <= 0
            or message not in messages
            or (message, agent) not in recipients
        ):
            raise StateMigrationError("SIGNAL_MESSAGE_UNAVAILABLE")
        if metadata is not None:
            # Do not enrich metadata-disabled signals with subjects, sender or body.
            metadata = {
                **metadata,
                "sender_id": messages[message]["sender_id"],
                "from": resolved["names"][str(messages[message]["sender_id"])],
            }
    filename = (
        (str(message) + ".signal")
        if per_message
        else (
            "legacy-" + str(message) + ".signal"
            if message is not None
            else "legacy.signal"
        )
    )
    return {
        "path": "signals/agents/" + str(agent) + "/" + filename,
        "payload": {
            "mail_instance_id": resolved["instance_id"],
            "agent_id": agent,
            "timestamp": payload.get("timestamp"),
            "message_id": message,
            "message": metadata,
            "needs_inbox": message is None or metadata is None,
            "legacy_signal_path": "legacy-signals/" + relative,
        },
    }


def read_source_signal_envelopes(
    mail_path: Path, signals: Path, resolved: dict, *, problems: list | None = None,
) -> dict:
    mail = mail_rows(mail_path)
    projects = {row["slug"]: row["id"] for row in mail["projects"]}
    agents = {(row["project_id"], row["name"]): row["id"] for row in mail["agents"]}
    messages = {row["id"]: row for row in mail["messages"]}
    recipients = {
        (row["message_id"], row["agent_id"]) for row in mail["message_recipients"]
    }
    result = {}
    for relative in tree_manifest(signals):
        try:
            result[relative] = _signal_envelope(
                signals, resolved, relative, projects, agents, messages, recipients
            )
        except StateMigrationError as error:
            if problems is None:
                raise
            problems.append({"path": relative, "reason": str(error)})
    return result


DELIVERY_TRANSITION_SQL = """CREATE TRIGGER namespace_delivery_status_transition
BEFORE UPDATE OF status ON codex_app_delivery_state
WHEN NOT (OLD.status=NEW.status
OR (OLD.status='pending' AND NEW.status IN ('leased','dead_letter'))
OR (OLD.status='leased' AND NEW.status IN ('pending','delivered','failed','dead_letter'))
OR (OLD.status='failed' AND NEW.status IN ('pending','leased','dead_letter')))
BEGIN SELECT RAISE(ABORT,'invalid candidate delivery transition'); END"""
