"""PR5b's disposable writer stop and SQLite backup, with no installed services."""

from contextlib import closing
import os
from pathlib import Path
import runpy
import sqlite3
import stat
import subprocess
import sys
import time

import pytest

from bin.lib import scope_migrate_runner as runner_module
from test_scope_migration_plan import Stack, run


ROOT = Path(__file__).resolve().parents[1]
WRITERS = (runner_module.MAIL_WRITER, runner_module.DELIVERY_WRITER)
CHILD = """
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import time

with closing(sqlite3.connect(sys.argv[1])) as db:
    db.execute("PRAGMA wal_autocheckpoint=0")
    db.executescript(sys.argv[3])
    db.commit()
    Path(sys.argv[2]).touch()
    sys.stdin.read()
    time.sleep(float(sys.argv[4]))
"""


def query(path, sql):
    with closing(sqlite3.connect(path)) as db:
        return db.execute(sql).fetchall()


def start_writers(runner, paths, *, sql="", delivery_delay=0):
    children = []
    for identifier, path, delay in zip(WRITERS, paths, (0, delivery_delay), strict=True):
        ready = runner.root / f"{identifier}.ready"
        child = runner.start_writer(
            identifier, [sys.executable, "-c", CHILD, str(path), str(ready), sql, str(delay)],
        )
        deadline = time.monotonic() + 5
        while not ready.exists() and child.poll() is None and time.monotonic() < deadline:
            time.sleep(0.005)
        assert ready.exists() and child.poll() is None
        children.append(child)
    return children


def synthetic_plan(mail):
    return {
        "schema_version": 1, "result": "ready", "fresh_install": False,
        "mail": {"state": "managed", "mode": "auto", "reachable": True, "db_mismatch": False,
                 "db": str(mail)},
        "database": {"path": str(mail), "state": "readable", "scope_mode": "project"},
        "writers": [{"id": identifier, "state": "running"} for identifier in WRITERS],
    }


def small_databases(runner):
    paths = tuple(runner.root / name for name in runner_module.BACKUP_NAMES)
    for path in paths:
        with closing(sqlite3.connect(path)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("CREATE TABLE records (id INTEGER PRIMARY KEY, value TEXT);"
                             "INSERT INTO records VALUES (1, 'initial');")
    return paths


def test_wal_pair_is_stopped_and_frozen_through_publication(monkeypatch):
    with runner_module.isolated_backup_runner() as runner:
        paths = small_databases(runner)
        children = start_writers(runner, paths, sql="INSERT INTO records VALUES (2, 'in WAL');")
        mail, delivery = paths

        # Pinned connections keep SQLite from checkpointing on last close.
        with (
            closing(sqlite3.connect(mail)) as mail_pin,
            closing(sqlite3.connect(delivery)) as delivery_pin,
        ):
            for path, pin in zip(paths, (mail_pin, delivery_pin), strict=True):
                assert pin.execute("SELECT count(*) FROM records").fetchone() == (2,)
                assert path.with_name(path.name + "-wal").stat().st_size > 0
                with closing(sqlite3.connect(path.as_uri() + "?immutable=1", uri=True)) as main:
                    assert main.execute("SELECT count(*) FROM records").fetchone() == (1,)

            create_backup = runner_module._sqlite_backup

            def check_before_copy(source, target):
                assert [child.poll() for child in children] == [0, 0]
                assert not (runner.root / "backup").exists()
                for path in paths:
                    with closing(sqlite3.connect(path, timeout=0)) as contender:
                        with pytest.raises(sqlite3.OperationalError, match="locked"):
                            contender.execute("BEGIN IMMEDIATE")
                create_backup(source, target)

            monkeypatch.setattr(runner_module, "_sqlite_backup", check_before_copy)
            prepared = runner.prepare(lambda: synthetic_plan(mail), mail, delivery)
            backup = runner.stop_and_backup(prepared)

            assert backup.source_digest == prepared.source_digest
            assert set(backup.stopped_writers) == set(WRITERS)
            assert stat.S_IMODE(backup.mail.parent.stat().st_mode) == 0o700
            assert {path.name for path in backup.mail.parent.iterdir()} == set(runner_module.BACKUP_NAMES)
            for original, copy in zip(paths, (backup.mail, backup.delivery), strict=True):
                assert copy != original and stat.S_IMODE(copy.stat().st_mode) == 0o600
                assert query(copy, "SELECT * FROM records ORDER BY id") == [(1, "initial"), (2, "in WAL")]
                assert query(original, "SELECT * FROM records ORDER BY id") == [
                    (1, "initial"), (2, "in WAL"),
                ]
                assert query(copy, "PRAGMA quick_check") == [("ok",)]
            with pytest.raises(runner_module.BackupError, match="Backup already exists"):
                runner.stop_and_backup(prepared)


@pytest.mark.parametrize("source_index", [0, 1])
def test_committed_change_aborts_without_backup(source_index):
    with runner_module.isolated_backup_runner() as runner:
        paths = small_databases(runner)
        children = start_writers(runner, paths)
        prepared = runner.prepare(lambda: synthetic_plan(paths[0]), *paths)
        with closing(sqlite3.connect(paths[source_index])) as db:
            db.execute("INSERT INTO records VALUES (2, 'changed')")
            db.commit()
        with pytest.raises(runner_module.BackupError, match="changed after preflight"):
            runner.stop_and_backup(prepared)
        assert [child.poll() for child in children] == [0, 0]
        assert not (runner.root / "backup").exists()
        assert query(paths[source_index], "SELECT value FROM records WHERE id=2") == [("changed",)]


def test_change_during_planning_never_stops_the_writers():
    with runner_module.isolated_backup_runner() as runner:
        paths = small_databases(runner)
        children = start_writers(runner, paths)

        def stale_plan():
            with closing(sqlite3.connect(paths[0])) as db:
                db.execute("INSERT INTO records VALUES (2, 'changed during planning')")
                db.commit()
            return synthetic_plan(paths[0])

        with pytest.raises(runner_module.BackupError, match="changed while preparing"):
            runner.prepare(stale_plan, *paths)
        assert all(child.poll() is None for child in children)


def test_stop_timeout_and_fixture_cleanup():
    with runner_module.isolated_backup_runner() as runner:
        paths = small_databases(runner)
        children = start_writers(runner, paths, delivery_delay=60)
        prepared = runner.prepare(lambda: synthetic_plan(paths[0]), *paths)
        with pytest.raises(runner_module.BackupError, match="did not stop in time: codex-app-bridge"):
            runner.stop_and_backup(prepared, stop_timeout=0.1)
        assert not (runner.root / "backup").exists()
    assert all(child.poll() is not None for child in children)


def test_underreported_writer_cannot_start_backup():
    with runner_module.isolated_backup_runner() as runner:
        paths = small_databases(runner)
        children = start_writers(runner, paths)
        plan = synthetic_plan(paths[0])
        plan["writers"].append({"id": "unowned-watcher", "state": "configured"})
        with pytest.raises(runner_module.BackupError, match="writer roster"):
            runner.prepare(lambda: plan, *paths)
        assert all(child.poll() is None for child in children)


def test_second_writer_lock_failure_releases_the_first():
    with runner_module.isolated_backup_runner() as runner:
        paths = small_databases(runner)
        start_writers(runner, paths)
        prepared = runner.prepare(lambda: synthetic_plan(paths[0]), *paths)
        with closing(sqlite3.connect(paths[1])) as extra:
            extra.execute("BEGIN IMMEDIATE")
            with pytest.raises(runner_module.BackupError, match="write lock for delivery.sqlite3"):
                runner.stop_and_backup(prepared)
            assert not (runner.root / "backup").exists()
            with closing(sqlite3.connect(paths[0], timeout=0)) as mail:
                mail.execute("BEGIN IMMEDIATE")


def test_second_backup_failure_has_no_published_half_and_can_be_retried(monkeypatch):
    with runner_module.isolated_backup_runner() as runner:
        paths = small_databases(runner)
        start_writers(runner, paths)
        prepared = runner.prepare(lambda: synthetic_plan(paths[0]), *paths)
        create_backup = runner_module._sqlite_backup

        def fail_second(source, target):
            if source == paths[1]:
                raise OSError("fixture delivery copy failure")
            create_backup(source, target)

        with monkeypatch.context() as fault:
            fault.setattr(runner_module, "_sqlite_backup", fail_second)
            with pytest.raises(OSError, match="fixture delivery copy failure"):
                runner.stop_and_backup(prepared)
        assert not (runner.root / "backup").exists()
        assert not list(runner.root.glob(".backup-*"))
        result = runner.stop_and_backup(prepared)
        assert result.mail.is_file() and result.delivery.is_file()


@pytest.mark.parametrize("link_type", ["symlink", "hardlink"])
def test_aliased_source_files_are_refused(link_type):
    with runner_module.isolated_backup_runner() as runner:
        mail, delivery = small_databases(runner)
        delivery.unlink()
        if link_type == "symlink":
            delivery.symlink_to(mail)
        else:
            os.link(mail, delivery)
        with pytest.raises(runner_module.BackupError, match="physical fixture directory|hard links"):
            runner.prepare(lambda: synthetic_plan(mail), mail, delivery)


@pytest.mark.parametrize("scope_mode", ["project", "instance"])
def test_real_planner_connects_without_stopping_an_existing_instance(scope_mode):
    with runner_module.isolated_backup_runner() as runner:
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
        stack = Stack(runner.root, projects=[{"slug": "one"}], scope_mode=scope_mode,
                      source_id=head, services="none")
        try:
            mail, delivery = stack.db, small_databases(runner)[1]
            children = start_writers(runner, (mail, delivery))
            already_instance = scope_mode == "instance"

            def read_plan():
                code, plan, _ = run(stack, mode="keep" if already_instance else "auto",
                                    explicit=already_instance)
                assert code == 0, plan["reasons"]
                assert (plan["database"]["namespace_plan"] == "already-instance") is already_instance
                return plan

            prepared = runner.prepare(read_plan, mail, None if already_instance else delivery)
            if already_instance:
                assert prepared is None
                assert all(child.poll() is None and not child.stdin.closed for child in children)
                assert not (runner.root / "backup").exists()
            else:
                backup = runner.stop_and_backup(prepared)
                assert [child.poll() for child in children] == [0, 0]
                assert query(backup.mail, "SELECT slug FROM projects") == [("one",)]
        finally:
            stack.close()


def test_existing_instance_invalidates_a_previous_project_preflight():
    with runner_module.isolated_backup_runner() as runner:
        paths = small_databases(runner)
        children = start_writers(runner, paths)
        plan = synthetic_plan(paths[0])
        previous = runner.prepare(lambda: plan, *paths)
        plan["database"].update(scope_mode="instance", namespace_plan="already-instance")
        assert runner.prepare(lambda: plan, paths[0]) is None
        with pytest.raises(runner_module.BackupError, match="current preflight"):
            runner.stop_and_backup(previous)
        assert all(child.poll() is None and not child.stdin.closed for child in children)


def test_pr0_fixture_preserves_instance_credentials_and_delivery_rows():
    build = runpy.run_path(str(
        ROOT / "packages/agentstack_mail/tests/fixtures/namespace_state.py",
    ))["build"]
    with runner_module.isolated_backup_runner() as runner:
        source, _ = build(runner.root / "legacy")
        before = source.manifest()
        start_writers(runner, (source.mail, source.delivery))
        prepared = runner.prepare(lambda: synthetic_plan(source.mail), source.mail, source.delivery)
        backup = runner.stop_and_backup(prepared)

        assert source.manifest() == before
        assert query(backup.mail, "SELECT instance_id FROM mail_instances") == [("fixture-instance",)]
        assert query(backup.mail, "SELECT credential_generation FROM agents ORDER BY id") == [
            (7,), (9,), (2,), (0,),
        ]
        assert query(backup.delivery, "SELECT status FROM codex_app_delivery_state ORDER BY message_id") == [
            ("delivered",), ("pending",), ("failed",), ("leased",), ("dead_letter",),
        ]
