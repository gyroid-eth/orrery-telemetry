from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from agentstack_codex_app.delivery import DeliveryManager, DeliveryScope


class MutableClock:
    def __init__(self):
        self.value = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def __call__(self):
        return self.value

    def advance(self, seconds: float):
        self.value += timedelta(seconds=seconds)


def _manager(tmp_path, clock):
    return DeliveryManager(tmp_path / "delivery.sqlite3", clock=clock)


def test_instance_delivery_uses_one_primary_key_and_checks_both_instance_ids(tmp_path):
    alias, canonical, owner = "/workspace/previous", "/workspace/primary", "TestActor"
    current = ["instance-one"]
    manager = DeliveryManager(tmp_path / "delivery.sqlite3", clock=MutableClock(),
                              scope=DeliveryScope(canonical, frozenset({canonical, alias}), current[0]),
                              mail_instance=lambda: current[0])
    manager.observe(alias, owner, [1, 2], signal_generation="fixture-directory")
    assert manager.reconcile_absent(canonical, owner, [2], signal_generation="fixture-directory") == [1]
    ready = manager.ready_ids(alias, owner, [2], coalesce_seconds=0,
                              base_backoff_seconds=2, max_backoff_seconds=30)
    assert manager.acquire(canonical, owner, ready, lease_owner="first", lease_seconds=30) == [2]
    manager.mark_failed(alias, owner, ready, lease_owner="first", error_code="fixture", max_attempts=1)
    assert manager.status(canonical, owner).dead_letter_count == 1
    assert manager.requeue(alias, owner, 2)
    assert manager.acquire(alias, owner, [2], lease_owner="second", lease_seconds=30) == [2]
    manager.mark_delivered(canonical, owner, [2], lease_owner="second")
    assert [(row["project_key"], row["message_id"], row["status"]) for row in manager.rows()] == [
        (canonical, 1, "delivered"), (canonical, 2, "delivered"),
    ]
    with pytest.raises(ValueError, match="outside the active Mail instance"):
        manager.observe("/workspace/unknown", owner, [3])
    current[0] = "another-mail"
    with pytest.raises(ValueError, match="Mail instance does not match"):
        manager.observe(alias, owner, [3])
    current[0] = "instance-one"
    with closing(sqlite3.connect(manager.database_path)) as conn, conn:
        conn.execute("UPDATE codex_app_delivery_metadata SET value = 'another-ledger'")
    with pytest.raises(ValueError, match="another or unverified Mail instance"):
        manager.status(alias, owner)


def test_delivery_is_idempotent_and_delivered_rows_are_terminal(tmp_path):
    clock = MutableClock()
    manager = _manager(tmp_path, clock)
    manager.observe("/workspace/example", "Calm-Noether", [7, 7])
    clock.advance(2)

    ready = manager.ready_ids(
        "/workspace/example",
        "Calm-Noether",
        [7],
        coalesce_seconds=2,
        base_backoff_seconds=2,
        max_backoff_seconds=30,
    )
    assert ready == [7]
    assert manager.acquire(
        "/workspace/example",
        "Calm-Noether",
        ready,
        lease_owner="wake-one",
        lease_seconds=30,
    ) == [7]
    manager.mark_delivered(
        "/workspace/example",
        "Calm-Noether",
        [7],
        lease_owner="wake-one",
    )
    manager.observe("/workspace/example", "Calm-Noether", [7])

    row = manager.rows()[0]
    assert row["status"] == "delivered"
    assert row["attempt_count"] == 1
    assert os.stat(manager.database_path).st_mode & 0o777 == 0o600


def test_expired_lease_and_failed_attempt_use_exponential_retry(tmp_path):
    clock = MutableClock()
    manager = _manager(tmp_path, clock)
    manager.observe("/workspace/example", "Calm-Noether", [8])
    clock.advance(2)
    manager.acquire(
        "/workspace/example",
        "Calm-Noether",
        [8],
        lease_owner="wake-one",
        lease_seconds=1,
    )
    clock.advance(2)

    assert manager.ready_ids(
        "/workspace/example",
        "Calm-Noether",
        [8],
        coalesce_seconds=0,
        base_backoff_seconds=2,
        max_backoff_seconds=30,
    ) == [8]
    manager.acquire(
        "/workspace/example",
        "Calm-Noether",
        [8],
        lease_owner="wake-two",
        lease_seconds=30,
    )
    manager.mark_failed(
        "/workspace/example",
        "Calm-Noether",
        [8],
        lease_owner="wake-two",
        error_code="resume_failed",
        max_attempts=5,
    )

    assert manager.ready_ids(
        "/workspace/example",
        "Calm-Noether",
        [8],
        coalesce_seconds=0,
        base_backoff_seconds=2,
        max_backoff_seconds=30,
    ) == []
    clock.advance(4)
    assert manager.ready_ids(
        "/workspace/example",
        "Calm-Noether",
        [8],
        coalesce_seconds=0,
        base_backoff_seconds=2,
        max_backoff_seconds=30,
    ) == [8]


def test_signal_disappearance_marks_active_turn_delivery_complete(tmp_path):
    clock = MutableClock()
    manager = _manager(tmp_path, clock)
    manager.observe("/workspace/example", "Calm-Noether", [9, 10], signal_generation="old-directory")

    assert manager.reconcile_absent(
        "/workspace/example", "Calm-Noether", [10], signal_generation="replacement-directory",
    ) == []
    assert manager.reconcile_absent(
        "/workspace/example", "Calm-Noether", [10], signal_generation="old-directory",
    ) == [9]
    rows = {row["message_id"]: row for row in manager.rows()}
    assert rows[9]["status"] == "delivered"
    assert rows[10]["status"] == "pending"


def test_reconcile_absent_clears_legacy_dead_letter_across_signal_generations(tmp_path):
    clock = MutableClock()
    manager = _manager(tmp_path, clock)
    # One dead_letter from an older directory generation, one still present, one with NULL generation.
    manager.observe("/workspace/example", "Calm-Noether", [21, 22], signal_generation="old-directory")
    manager.observe("/workspace/example", "Calm-Noether", [23], signal_generation=None)
    manager.acquire("/workspace/example", "Calm-Noether", [21, 22, 23], lease_owner="w1", lease_seconds=30)
    manager.mark_failed(
        "/workspace/example", "Calm-Noether", [21, 22, 23],
        lease_owner="w1", error_code="boom", max_attempts=1,
    )
    cleared = manager.reconcile_absent(
        "/workspace/example", "Calm-Noether", [22], signal_generation="replacement-directory",
    )
    assert sorted(cleared) == [21, 23]
    rows = {row["message_id"]: row for row in manager.rows()}
    assert rows[21]["status"] == "delivered"
    assert rows[22]["status"] == "dead_letter"
    assert rows[23]["status"] == "delivered"


def test_upgrade_keeps_lease_without_signal_generation_retryable(tmp_path):
    clock = MutableClock()
    migration = Path(__file__).resolve().parents[1] / "schemas" / "migrations" / "001_delivery_state.sql"
    db = tmp_path / "delivery.sqlite3"
    now = clock().strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    with closing(sqlite3.connect(db)) as connection, connection:
        connection.executescript(migration.read_text(encoding="utf-8"))
        connection.execute(
            """
            INSERT INTO codex_app_delivery_state
                (project_key, agent_name, message_id, status, lease_owner, lease_expires_at,
                 attempt_count, created_at)
            VALUES ('/workspace/example', 'LeaseOwner', 42, 'leased', 'previous-owner', ?, 1, ?)
            """,
            (now, now),
        )

    manager = DeliveryManager(db, clock=clock)
    assert manager.reconcile_absent(
        "/workspace/example", "LeaseOwner", [], signal_generation="observed-directory",
    ) == []
    assert manager.rows()[0]["status"] == "leased"
    ready = manager.ready_ids(
        "/workspace/example", "LeaseOwner", [42], coalesce_seconds=0,
        base_backoff_seconds=2, max_backoff_seconds=30,
    )
    assert ready == [42]
    assert manager.acquire(
        "/workspace/example", "LeaseOwner", ready, lease_owner="retry", lease_seconds=1,
        signal_generation="observed-directory",
    ) == [42]
    clock.advance(1)
    assert manager.reconcile_absent(
        "/workspace/example", "LeaseOwner", [], signal_generation="observed-directory",
    ) == [42]
    assert manager.rows()[0]["attempt_count"] == 2


def test_exhausted_attempt_moves_to_dead_letter(tmp_path):
    clock = MutableClock()
    manager = _manager(tmp_path, clock)
    manager.observe("/workspace/example", "Calm-Noether", [11])
    manager.acquire(
        "/workspace/example",
        "Calm-Noether",
        [11],
        lease_owner="wake-one",
        lease_seconds=30,
    )
    manager.mark_failed(
        "/workspace/example",
        "Calm-Noether",
        [11],
        lease_owner="wake-one",
        error_code="resume_failed",
        max_attempts=1,
    )

    status = manager.status("/workspace/example", "Calm-Noether")
    assert status.pending_count == 0
    assert status.dead_letter_count == 1
    assert status.last_error == "resume_failed"


def test_failure_detail_is_bounded_redacted_and_dead_letter_can_be_requeued(
    tmp_path,
):
    clock = MutableClock()
    manager = _manager(tmp_path, clock)
    manager.observe("/workspace/example", "Calm-Noether", [12])
    manager.acquire(
        "/workspace/example",
        "Calm-Noether",
        [12],
        lease_owner="wake-one",
        lease_seconds=30,
    )
    manager.mark_failed(
        "/workspace/example",
        "Calm-Noether",
        [12],
        lease_owner="wake-one",
        error_code=(
            "untrusted_workspace exit=0 "
            "token=owner-secret-value "
            + "Bear"
            + "er abcdefghijklmnopqrstuvwxyz123456 "
            + "x" * 400
        ),
        max_attempts=5,
        terminal=True,
    )

    row = manager.rows()[0]
    assert row["status"] == "dead_letter"
    assert len(row["last_error"]) <= 256
    assert "owner-secret-value" not in row["last_error"]
    assert "abcdefghijklmnopqrstuvwxyz123456" not in row["last_error"]
    assert "<redacted>" in row["last_error"]

    assert manager.requeue("/workspace/example", "Calm-Noether", 12) is True
    row = manager.rows()[0]
    assert row["status"] == "pending"
    assert row["attempt_count"] == 0
    assert row["last_error"] is None
    assert manager.requeue("/workspace/example", "Calm-Noether", 12) is False
