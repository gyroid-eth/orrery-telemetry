"""SQLite-backed at-least-once delivery leases for Codex App cold wake."""

from __future__ import annotations

import os
import re
import sqlite3
from collections.abc import Iterable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator


Clock = Callable[[], datetime]


@dataclass(frozen=True, slots=True)
class DeliveryScope:
    canonical_project_key: str
    internal_keys: frozenset[str]
    mail_instance_id: str


class DeliveryScopeError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class DeliveryStatus:
    pending_count: int
    leased_count: int
    failed_count: int
    dead_letter_count: int
    last_error: str | None


class DeliveryManager:
    """Apply the fixed migration and coordinate idempotent message delivery."""

    def __init__(
        self,
        database_path: str | os.PathLike[str],
        *,
        migration_path: str | os.PathLike[str] | None = None,
        clock: Clock | None = None,
        scope: DeliveryScope | None = None,
        mail_instance: Callable[[], str] | None = None,
    ) -> None:
        self.database_path = Path(database_path).expanduser()
        self.migration_path = (
            Path(migration_path).expanduser()
            if migration_path is not None
            else _default_migration_path()
        )
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.scope = scope
        self.mail_instance = mail_instance
        self._initialize()

    def _project(self, project_key: str) -> str:
        if self.scope is None:
            return project_key
        if project_key not in self.scope.internal_keys:
            raise ValueError("Delivery project is outside the active Mail instance")
        return self.scope.canonical_project_key

    def observe(
        self,
        project_key: str,
        agent_name: str,
        message_ids: Iterable[int],
        *,
        signal_generation: str | None = None,
    ) -> None:
        """Record present messages and the signal directories they were observed in."""

        project_key = self._project(project_key)
        rows = [
            (project_key, agent_name, message_id)
            for message_id in sorted(set(message_ids))
            if _positive_int(message_id)
        ]
        if not rows:
            return
        now = _timestamp(self.clock())
        with self._connect() as connection:
            connection.executemany(
                """
                INSERT INTO codex_app_delivery_state
                    (project_key, agent_name, message_id, created_at, updated_at, signal_generation)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT (project_key, agent_name, message_id) DO UPDATE
                SET signal_generation = excluded.signal_generation
                WHERE status IN ('pending', 'failed')
                  AND excluded.signal_generation IS NOT NULL
                  AND signal_generation IS NOT excluded.signal_generation
                """,
                [(*row, now, now, signal_generation) for row in rows],
            )

    def reconcile_absent(
        self,
        project_key: str,
        agent_name: str,
        present_message_ids: Iterable[int],
        *,
        signal_generation: str,
    ) -> list[int]:
        """Reconcile absence in the same signal directories previously observed."""

        project_key = self._project(project_key)
        present = {item for item in present_message_ids if _positive_int(item)}
        now_dt = self.clock()
        now = _timestamp(now_dt)
        lease_expiry = _timestamp(now_dt + timedelta(seconds=1))
        delivered: list[int] = []
        with self._connect() as connection:
            if not connection.in_transaction:
                connection.execute("BEGIN IMMEDIATE")
            rows = connection.execute(
                """
                SELECT message_id, status, attempt_count, created_at
                FROM codex_app_delivery_state
                WHERE project_key = ? AND agent_name = ?
                  AND (status = 'dead_letter'
                       OR (signal_generation = ?
                           AND (status IN ('pending', 'failed')
                                OR (status = 'leased' AND lease_expires_at <= ?))))
                """,
                (project_key, agent_name, signal_generation, now),
            ).fetchall()
            for row in rows:
                message_id = int(row["message_id"])
                if message_id in present:
                    continue
                if row["status"] == "leased":
                    changed = connection.execute(
                        """
                        UPDATE codex_app_delivery_state
                        SET status = 'delivered', lease_owner = NULL,
                            lease_expires_at = NULL, delivered_at = ?, updated_at = ?
                        WHERE project_key = ? AND agent_name = ? AND message_id = ?
                          AND status = 'leased' AND lease_expires_at <= ?
                        """,
                        (now, now, project_key, agent_name, message_id, now),
                    ).rowcount
                    if changed:
                        delivered.append(message_id)
                    continue
                if row["status"] == "dead_letter":
                    # dead_letter is terminal for UPDATE; replace the row directly
                    # (same pattern as requeue()) so existing DBs need no migration.
                    deleted = connection.execute(
                        """
                        DELETE FROM codex_app_delivery_state
                        WHERE project_key = ? AND agent_name = ? AND message_id = ?
                          AND status = 'dead_letter'
                        """,
                        (project_key, agent_name, message_id),
                    ).rowcount
                    if deleted:
                        connection.execute(
                            """
                            INSERT INTO codex_app_delivery_state
                                (project_key, agent_name, message_id, status, attempt_count,
                                 last_error, created_at, updated_at, delivered_at, signal_generation)
                            VALUES (?, ?, ?, 'delivered', ?, NULL, ?, ?, ?, ?)
                            """,
                            (
                                project_key,
                                agent_name,
                                message_id,
                                int(row["attempt_count"]),
                                row["created_at"],
                                now,
                                now,
                                signal_generation,
                            ),
                        )
                        delivered.append(message_id)
                    continue
                if row["status"] == "failed":
                    connection.execute(
                        """
                        UPDATE codex_app_delivery_state
                        SET status = 'pending', last_error = NULL, updated_at = ?
                        WHERE project_key = ? AND agent_name = ? AND message_id = ?
                          AND status = 'failed'
                        """,
                        (now, project_key, agent_name, message_id),
                    )
                connection.execute(
                    """
                    UPDATE codex_app_delivery_state
                    SET status = 'leased', lease_owner = 'signal-consumed',
                        lease_expires_at = ?, updated_at = ?
                    WHERE project_key = ? AND agent_name = ? AND message_id = ?
                      AND status = 'pending'
                    """,
                    (lease_expiry, now, project_key, agent_name, message_id),
                )
                changed = connection.execute(
                    """
                    UPDATE codex_app_delivery_state
                    SET status = 'delivered', lease_owner = NULL,
                        lease_expires_at = NULL, delivered_at = ?, updated_at = ?
                    WHERE project_key = ? AND agent_name = ? AND message_id = ?
                      AND status = 'leased' AND lease_owner = 'signal-consumed'
                    """,
                    (now, now, project_key, agent_name, message_id),
                ).rowcount
                if changed:
                    delivered.append(message_id)
        return delivered

    def ready_ids(
        self,
        project_key: str,
        agent_name: str,
        present_message_ids: Iterable[int],
        *,
        coalesce_seconds: float,
        base_backoff_seconds: float,
        max_backoff_seconds: float,
    ) -> list[int]:
        """Return one coalesced batch after recovering leases and due retries."""

        project_key = self._project(project_key)
        present = sorted(
            {item for item in present_message_ids if _positive_int(item)}
        )
        if not present:
            return []
        placeholders = ",".join("?" for _ in present)
        now_dt = self.clock()
        now = _timestamp(now_dt)
        with self._connect() as connection:
            connection.execute(
                f"""
                UPDATE codex_app_delivery_state
                SET status = 'pending', lease_owner = NULL,
                    lease_expires_at = NULL, updated_at = ?
                WHERE project_key = ? AND agent_name = ? AND status = 'leased'
                  AND lease_expires_at <= ? AND message_id IN ({placeholders})
                """,
                (now, project_key, agent_name, now, *present),
            )
            failed = connection.execute(
                """
                SELECT message_id, attempt_count, updated_at
                FROM codex_app_delivery_state
                WHERE project_key = ? AND agent_name = ? AND status = 'failed'
                """,
                (project_key, agent_name),
            ).fetchall()
            for row in failed:
                delay = min(
                    max_backoff_seconds,
                    base_backoff_seconds
                    * (2 ** max(0, int(row["attempt_count"]) - 1)),
                )
                if _parse_timestamp(row["updated_at"]) + timedelta(
                    seconds=delay
                ) <= now_dt:
                    connection.execute(
                        """
                        UPDATE codex_app_delivery_state
                        SET status = 'pending', last_error = NULL, updated_at = ?
                        WHERE project_key = ? AND agent_name = ? AND message_id = ?
                          AND status = 'failed'
                        """,
                        (now, project_key, agent_name, int(row["message_id"])),
                    )
            rows = connection.execute(
                f"""
                SELECT message_id, created_at
                FROM codex_app_delivery_state
                WHERE project_key = ? AND agent_name = ? AND status = 'pending'
                  AND message_id IN ({placeholders})
                ORDER BY message_id
                """,
                (project_key, agent_name, *present),
            ).fetchall()
        if not rows:
            return []
        oldest = min(_parse_timestamp(row["created_at"]) for row in rows)
        if oldest + timedelta(seconds=coalesce_seconds) > now_dt:
            return []
        return [int(row["message_id"]) for row in rows]

    def acquire(
        self,
        project_key: str,
        agent_name: str,
        message_ids: Iterable[int],
        *,
        lease_owner: str,
        lease_seconds: float,
        signal_generation: str | None = None,
    ) -> list[int]:
        """Acquire a batch lease and increment attempts exactly once."""

        project_key = self._project(project_key)
        ids = sorted({item for item in message_ids if _positive_int(item)})
        if not ids:
            return []
        now_dt = self.clock()
        now = _timestamp(now_dt)
        expires = _timestamp(now_dt + timedelta(seconds=lease_seconds))
        acquired: list[int] = []
        with self._connect() as connection:
            for message_id in ids:
                changed = connection.execute(
                    """
                    UPDATE codex_app_delivery_state
                    SET status = 'leased', lease_owner = ?, lease_expires_at = ?,
                        attempt_count = attempt_count + 1, last_error = NULL,
                        updated_at = ?, signal_generation = ?
                    WHERE project_key = ? AND agent_name = ? AND message_id = ?
                      AND status = 'pending'
                    """,
                    (
                        lease_owner,
                        expires,
                        now,
                        signal_generation,
                        project_key,
                        agent_name,
                        message_id,
                    ),
                ).rowcount
                if changed:
                    acquired.append(message_id)
        return acquired

    def mark_delivered(
        self,
        project_key: str,
        agent_name: str,
        message_ids: Iterable[int],
        *,
        lease_owner: str,
    ) -> None:
        project_key = self._project(project_key)
        now = _timestamp(self.clock())
        with self._connect() as connection:
            for message_id in set(message_ids):
                connection.execute(
                    """
                    UPDATE codex_app_delivery_state
                    SET status = 'delivered', lease_owner = NULL,
                        lease_expires_at = NULL, delivered_at = ?, updated_at = ?
                    WHERE project_key = ? AND agent_name = ? AND message_id = ?
                      AND status = 'leased' AND lease_owner = ?
                    """,
                    (
                        now,
                        now,
                        project_key,
                        agent_name,
                        message_id,
                        lease_owner,
                    ),
                )

    def mark_failed(
        self,
        project_key: str,
        agent_name: str,
        message_ids: Iterable[int],
        *,
        lease_owner: str,
        error_code: str,
        max_attempts: int,
        terminal: bool = False,
    ) -> None:
        """Fail a lease, promoting exhausted or blocked attempts to dead-letter."""

        project_key = self._project(project_key)
        now = _timestamp(self.clock())
        with self._connect() as connection:
            for message_id in set(message_ids):
                row = connection.execute(
                    """
                    SELECT attempt_count
                    FROM codex_app_delivery_state
                    WHERE project_key = ? AND agent_name = ? AND message_id = ?
                      AND status = 'leased' AND lease_owner = ?
                    """,
                    (project_key, agent_name, message_id, lease_owner),
                ).fetchone()
                if row is None:
                    continue
                status = (
                    "dead_letter"
                    if terminal or int(row["attempt_count"]) >= max_attempts
                    else "failed"
                )
                connection.execute(
                    """
                    UPDATE codex_app_delivery_state
                    SET status = ?, lease_owner = NULL, lease_expires_at = NULL,
                        last_error = ?, updated_at = ?
                    WHERE project_key = ? AND agent_name = ? AND message_id = ?
                      AND status = 'leased' AND lease_owner = ?
                    """,
                    (
                        status,
                        _error_detail(error_code),
                        now,
                        project_key,
                        agent_name,
                        message_id,
                        lease_owner,
                    ),
                )

    def requeue(
        self,
        project_key: str,
        agent_name: str,
        message_id: int,
        *,
        with_status: bool = False,
    ) -> bool | DeliveryStatus:
        """Explicitly reset one failed or terminal delivery for operator replay."""

        project_key = self._project(project_key)
        if not project_key or not agent_name or not _positive_int(message_id):
            raise ValueError("project_key, agent_name, and positive message_id required")
        now = _timestamp(self.clock())
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT status, created_at
                FROM codex_app_delivery_state
                WHERE project_key = ? AND agent_name = ? AND message_id = ?
                """,
                (project_key, agent_name, message_id),
            ).fetchone()
            if row is None or row["status"] not in {"failed", "dead_letter"}:
                return False
            connection.execute(
                """
                DELETE FROM codex_app_delivery_state
                WHERE project_key = ? AND agent_name = ? AND message_id = ?
                """,
                (project_key, agent_name, message_id),
            )
            connection.execute(
                """
                INSERT INTO codex_app_delivery_state
                    (project_key, agent_name, message_id, status, attempt_count,
                     last_error, created_at, updated_at)
                VALUES (?, ?, ?, 'pending', 0, NULL, ?, ?)
                """,
                (
                    project_key,
                    agent_name,
                    message_id,
                    row["created_at"],
                    now,
                ),
            )
            if with_status:
                return self._status(connection, project_key, agent_name)
        return True

    def status(self, project_key: str, agent_name: str) -> DeliveryStatus:
        project_key = self._project(project_key)
        with self._connect() as connection:
            return self._status(connection, project_key, agent_name)

    @staticmethod
    def _status(connection: sqlite3.Connection, project_key: str, agent_name: str) -> DeliveryStatus:
        rows = connection.execute(
            """
            SELECT status, COUNT(*) AS count
            FROM codex_app_delivery_state
            WHERE project_key = ? AND agent_name = ?
            GROUP BY status
            """,
            (project_key, agent_name),
        ).fetchall()
        error = connection.execute(
            """
            SELECT last_error
            FROM codex_app_delivery_state
            WHERE project_key = ? AND agent_name = ?
              AND last_error IS NOT NULL
            ORDER BY updated_at DESC
            LIMIT 1
            """,
            (project_key, agent_name),
        ).fetchone()
        counts = {str(row["status"]): int(row["count"]) for row in rows}
        return DeliveryStatus(
            pending_count=sum(
                counts.get(status, 0)
                for status in ("pending", "leased", "failed")
            ),
            leased_count=counts.get("leased", 0),
            failed_count=counts.get("failed", 0),
            dead_letter_count=counts.get("dead_letter", 0),
            last_error=str(error["last_error"]) if error is not None else None,
        )

    def rows(self) -> list[dict[str, Any]]:
        """Return test/diagnostic rows without exposing message bodies."""

        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT project_key, agent_name, message_id, status, lease_owner,
                       lease_expires_at, attempt_count, last_error, created_at,
                       updated_at, delivered_at
                FROM codex_app_delivery_state
                ORDER BY project_key, agent_name, message_id
                """
            ).fetchall()
        return [dict(row) for row in rows]

    def _initialize(self) -> None:
        if self.scope is not None:
            self._check_mail_instance()
        self.database_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(self.database_path.parent, 0o700)
        migration = self.migration_path.read_text(encoding="utf-8")
        with self._connect(check_scope=False) as connection:
            connection.executescript(migration)
            connection.execute("BEGIN IMMEDIATE")
            # Existing rows have no evidence about which directory was scanned.
            columns = connection.execute("PRAGMA table_info(codex_app_delivery_state)")
            if not any(column["name"] == "signal_generation" for column in columns):
                connection.execute("ALTER TABLE codex_app_delivery_state ADD COLUMN signal_generation TEXT")
            if self.scope is not None:
                connection.execute("CREATE TABLE IF NOT EXISTS codex_app_delivery_metadata "
                                   "(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
                if not connection.execute("SELECT 1 FROM codex_app_delivery_state LIMIT 1").fetchone():
                    connection.execute("INSERT OR IGNORE INTO codex_app_delivery_metadata VALUES (?, ?)",
                                       ("expected_mail_instance_id", self.scope.mail_instance_id))
                self._check_database_instance(connection)
        os.chmod(self.database_path, 0o600)

    def _check_mail_instance(self) -> None:
        if self.mail_instance is None or self.mail_instance() != self.scope.mail_instance_id:
            raise DeliveryScopeError("mail_instance_mismatch", "Delivery Mail instance does not match the active connection")

    def _check_database_instance(self, connection: sqlite3.Connection) -> None:
        row = connection.execute("SELECT value FROM codex_app_delivery_metadata WHERE key = ?",
                                 ("expected_mail_instance_id",)).fetchone()
        if row is None or row[0] != self.scope.mail_instance_id:
            raise DeliveryScopeError("delivery_ledger_instance_mismatch",
                                     "Delivery ledger belongs to another or unverified Mail instance")

    @contextmanager
    def _connect(self, *, check_scope: bool = True) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.database_path, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 5000")
        try:
            with connection:
                if check_scope and self.scope is not None:
                    self._check_mail_instance()
                    connection.execute("BEGIN IMMEDIATE")
                    self._check_database_instance(connection)
                yield connection
        finally:
            connection.close()


def _default_migration_path() -> Path:
    return (
        Path(__file__).resolve().parents[2]
        / "schemas"
        / "migrations"
        / "001_delivery_state.sql"
    )


def _timestamp(value: datetime) -> str:
    normalized = value.astimezone(timezone.utc)
    return normalized.strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _parse_timestamp(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(
        timezone.utc
    )


def _positive_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _error_detail(value: str) -> str:
    safe = "".join(
        character if character.isprintable() else " " for character in str(value)
    )
    safe = re.sub(
        r"(?i)\b(token|secret|password|api[_-]?key)\b(\s*[:=]\s*)(\S+)",
        r"\1\2<redacted>",
        safe,
    )
    safe = re.sub(r"(?i)\b(bearer\s+)(\S+)", r"\1<redacted>", safe)
    safe = re.sub(
        r"(?<![A-Za-z0-9])[A-Za-z0-9_~+/=-]{32,}",
        "<redacted>",
        safe,
    )
    safe = " ".join(safe.split())
    return (safe or "resume_failed")[:256]
