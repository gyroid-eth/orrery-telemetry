"""Exercise PR5b consolidation against disposable copies of the current schema."""

import asyncio
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import runpy
import sqlite3

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from agentstack_mail.namespace_state_io import StateMigrationError
from agentstack_mail.single_scope import read_instance_scope
from bin.lib import scope_migrate_data as migration
from bin.lib.scope_migrate import inspect_database
from bin.lib import scope_migrate_runner as runner_module
from test_scope_migrate_runner import query, start_writers, synthetic_plan


ROOT = Path(__file__).resolve().parents[1]
AS_OF = datetime(2026, 10, 8, 10, tzinfo=timezone.utc)
FTS_QUERY = "SELECT message_id FROM fts_messages WHERE fts_messages MATCH '検索' ORDER BY message_id"
RECIPIENTS = "SELECT * FROM message_recipients ORDER BY message_id,agent_id"
DELIVERY_ROWS = "SELECT * FROM codex_app_delivery_state ORDER BY message_id,agent_name"
SCHEMA = "SELECT type,name,tbl_name,sql FROM sqlite_master WHERE sql IS NOT NULL"


def legacy_fixture(runner, refusal=None):
    build = runpy.run_path(str(
        ROOT / "packages/agentstack_mail/tests/fixtures/namespace_state.py",
    ))["build"]
    source, _ = build(runner.root / "state")
    project_keys = {}
    with closing(sqlite3.connect(source.mail)) as db, db:
        for project_id, slug, filename in ((1, "one", "a.py"), (2, "two", "b.py")):
            root = runner.root / slug
            (root / "src").mkdir(parents=True)
            (root / "src" / filename).touch()
            project_keys[project_id] = str(root)
            db.execute("UPDATE projects SET human_key=? WHERE id=?", (str(root), project_id))
        if refusal != "AGENT_NAME_COLLISION":
            db.execute("UPDATE agents SET name='Beta' WHERE id=2")
            db.execute("UPDATE window_identities SET display_name='Beta' WHERE id=22")
        if refusal != "WINDOW_MAPPING_REQUIRED":
            db.execute("UPDATE window_identities SET expires_ts='2026-01-01T00:00:00+00:00'")
        db.execute("UPDATE messages SET thread_id='review' WHERE id=101")
        db.execute("UPDATE message_recipients SET read_ts=NULL WHERE message_id=103")
        if refusal == "ABSOLUTE_LEASE_COLLISION":
            db.execute("UPDATE file_reservations SET path_pattern=? WHERE id=2",
                       (str(runner.root / "one/src/a.py"),))

    with closing(sqlite3.connect(source.delivery)) as db, db:
        db.execute("UPDATE codex_app_delivery_state SET project_key=?,agent_name=?",
                   (project_keys[2], "Alpha" if refusal == "AGENT_NAME_COLLISION" else "Beta"))
        if refusal == "DELIVERY_IDENTITY_MISMATCH":
            db.execute("UPDATE codex_app_delivery_state SET agent_name='Unknown' WHERE message_id=103")
    if refusal == "ATTACHMENT_MISSING":
        (source.archive / "projects/one/attachments/proof.txt").unlink()
    return source, project_keys


def stopped_backup(runner, source):
    start_writers(runner, (source.mail, source.delivery))
    plan = runner.prepare(lambda: synthetic_plan(source.mail), source.mail, source.delivery)
    return runner.stop_and_backup(plan)


def schema(path):
    return {(kind, name): (table, sql) for kind, name, table, sql in query(path, SCHEMA)}


def bytes_of(pair):
    return pair.mail.read_bytes(), pair.delivery.read_bytes()


async def read_scope(path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{path}")
    try:
        async with AsyncSession(engine) as session:
            return await read_instance_scope(session)
    finally:
        await engine.dispose()


def test_multi_project_consolidates_state_and_preserves_existing_schema(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "integrations/codex_app/src"))
    from agentstack_codex_app.delivery import DeliveryManager, DeliveryScope

    with runner_module.isolated_backup_runner() as runner:
        source, keys = legacy_fixture(runner)
        with closing(sqlite3.connect(source.mail)) as db, db:
            db.execute("INSERT INTO product_project_links VALUES (2,1,2,?)", (AS_OF.isoformat(),))
            retired = dict(zip((row[1] for row in db.execute("PRAGMA table_info(agents)")),
                               db.execute("SELECT * FROM agents WHERE id=4").fetchone(), strict=True))
            retired.update(id=5, project_id=2)
            db.execute("INSERT INTO agents VALUES (" + ",".join("?" for _ in retired) + ")",
                       tuple(retired.values()))
            db.execute("INSERT INTO message_recipients (message_id,agent_id,kind) VALUES (103,1,'cc')")
        with closing(sqlite3.connect(source.delivery)) as db, db:
            db.execute("INSERT INTO codex_app_delivery_state(project_key,agent_name,message_id) "
                       "VALUES (?,'Alpha',103)", (keys[1],))
        backup = stopped_backup(runner, source)
        before = bytes_of(backup)
        result = runner.migrate_backup(backup, canonical_project_id=2, as_of=AS_OF, archive=source.archive)

        assert bytes_of(backup) == before
        assert result.mail != backup.mail and result.delivery != backup.delivery
        assert query(result.mail, "SELECT id,slug,human_key FROM projects") == [(2, "two", keys[2])]
        assert query(result.mail, "SELECT id FROM product_project_links") == [(2,)]
        assert query(result.mail, "SELECT * FROM project_sibling_suggestions") == []
        receipt = result.receipt
        assert receipt.project_ids == {1: 2, 2: 2}
        assert receipt.legacy_agent_ids[keys[1]] == {"alpha": 1, "retired": 4}
        assert receipt.legacy_agent_ids[keys[2]] == {"beta": 2, "gamma": 3, "retired": 5}
        assert receipt.renamed_agents == {4: "Retired__retired_p1", 5: "Retired__retired_p2"}
        assert receipt.removed_rows["product_project_links"][0]["id"] == 1
        assert len(receipt.removed_rows["project_sibling_suggestions"]) == 1
        assert query(result.mail, "SELECT id,credential_generation FROM agents ORDER BY id") == (
            query(backup.mail, "SELECT id,credential_generation FROM agents ORDER BY id")
        )
        assert query(result.mail, "SELECT id,thread_id FROM messages WHERE id IN (101,103) ORDER BY id") == [
            (101, "one:review"), (103, "review"),
        ]
        assert set(receipt.window_uuids) == {11, 22}
        assert len(set(receipt.window_uuids.values())) == 2
        assert query(result.mail, RECIPIENTS) == query(backup.mail, RECIPIENTS)
        assert query(result.mail, FTS_QUERY) == query(backup.mail, FTS_QUERY)
        assert query(result.mail, "SELECT path_pattern FROM file_reservations WHERE id=1") == [
            (keys[1] + "/src/a.py",),
        ]
        attachment = source.archive / "projects/one/attachments/proof.txt"
        assert query(result.mail, "SELECT * FROM namespace_attachment_map") == [
            (101, "attachments/proof.txt", "archive/projects/one/attachments/proof.txt",
             hashlib.sha256(attachment.read_bytes()).hexdigest()),
        ]
        assert query(result.mail, "SELECT * FROM enrollment_audits") == (
            query(backup.mail, "SELECT * FROM enrollment_audits")
        )
        for original, copy in ((backup.mail, result.mail), (backup.delivery, result.delivery)):
            assert schema(original).items() <= schema(copy).items()
            assert query(copy, "PRAGMA foreign_key_check") == []
            assert query(copy, "PRAGMA quick_check") == [("ok",)]
        assert query(result.delivery, "SELECT * FROM codex_app_delivery_metadata") == [
            ("expected_mail_instance_id", "fixture-instance"),
        ]
        old_delivery, copied_delivery = query(backup.delivery, DELIVERY_ROWS), query(result.delivery, DELIVERY_ROWS)
        assert copied_delivery == [(keys[2], *row[1:]) for row in old_delivery]
        assert len(receipt.delivery_ids) == 6
        assert receipt.delivery_ids[keys[1], "Alpha", 103] == ("fixture-instance", 1, 103)
        assert receipt.delivery_ids[keys[2], "Beta", 105] == ("fixture-instance", 2, 105)

        scope = asyncio.run(read_scope(result.mail))
        assert scope.project.id == 2
        assert scope.agent_ids_for("one") == {"alpha": 1, "retired": 4}
        manager = DeliveryManager(
            result.delivery,
            migration_path=ROOT / "integrations/codex_app/schemas/migrations/001_delivery_state.sql",
            scope=DeliveryScope(keys[2], frozenset(keys.values()), receipt.mail_instance_id),
            mail_instance=lambda: "fixture-instance",
        )
        status = manager.status(keys[1], "Beta")
        assert (status.pending_count, status.leased_count, status.failed_count, status.dead_letter_count) == (
            3, 1, 1, 1,
        )


@pytest.mark.parametrize("canonical", [1, 2])
def test_moving_retired_agents_releases_names_needed_by_other_groups(canonical):
    with runner_module.isolated_backup_runner() as runner:
        source, _ = legacy_fixture(runner)
        names = ("Gone", "Gone__retired_p2", "Gone__retired_p2__retired_p1")
        expected = {}
        with closing(sqlite3.connect(source.mail)) as db, db:
            db.row_factory = sqlite3.Row
            retired = dict(db.execute("SELECT * FROM agents WHERE id=4").fetchone())
            for index, name in enumerate(names):
                for project in (1, 2):
                    agent_id = 10 + 2 * index + project
                    row = dict(retired, id=agent_id, project_id=project, name=name)
                    db.execute("INSERT INTO agents VALUES (" + ",".join("?" for _ in row) + ")",
                               tuple(row.values()))
                    expected[agent_id] = f"{name}__retired_p{project}"
        backup = stopped_backup(runner, source)
        before = bytes_of(backup)
        result = runner.migrate_backup(backup, canonical_project_id=canonical, as_of=AS_OF,
                                       archive=source.archive)
        preview = inspect_database(backup.mail, runner.root / "preview", {})
        planned = {int(agent_id): name for group in preview["collisions"]["agent_names"]
                   for agent_id, name in group.get("renames", {}).items()}
        assert preview["namespace_plan"] == "ready"
        assert result.receipt.renamed_agents == planned == expected
        assert query(result.mail, "SELECT id,project_id,name FROM agents WHERE id>10 ORDER BY id") == [
            (agent_id, canonical, name) for agent_id, name in sorted(expected.items())
        ]
        assert bytes_of(backup) == before


def _retain_first_project(source, key):
    with closing(sqlite3.connect(source.mail)) as db, db:
        db.executescript("""
            DELETE FROM message_recipients;
            DELETE FROM messages WHERE project_id=2;
            INSERT INTO message_recipients (message_id,agent_id,kind) VALUES (101,1,'to');
            DELETE FROM agent_links;
            DELETE FROM window_identities WHERE project_id=2;
            DELETE FROM file_reservations WHERE project_id=2;
            DELETE FROM project_sibling_suggestions;
            DELETE FROM enrollment_audits;
            DELETE FROM agents WHERE project_id=2;
            DELETE FROM projects WHERE id=2;
        """)
    with closing(sqlite3.connect(source.delivery)) as db, db:
        db.execute("DELETE FROM codex_app_delivery_state")
        db.execute("INSERT INTO codex_app_delivery_state(project_key,agent_name,message_id) "
                   "VALUES (?,'Alpha',101)", (key,))


def test_single_project_retains_project_row_and_anchors_active_file_reservation():
    with runner_module.isolated_backup_runner() as runner:
        source, keys = legacy_fixture(runner)
        _retain_first_project(source, keys[1])
        backup = stopped_backup(runner, source)
        before = bytes_of(backup)
        result = runner.migrate_backup(backup, as_of=AS_OF, archive=source.archive)

        assert bytes_of(backup) == before
        assert result.receipt.project_ids == {1: 1}
        assert result.receipt.legacy_agent_ids == {}
        for table, in query(backup.mail, "SELECT name FROM sqlite_master WHERE type='table'"):
            if table == "file_reservations":
                continue
            statement = f"SELECT * FROM {migration.quoted(table)}"
            assert query(backup.mail, statement) == query(result.mail, statement), table
        assert query(result.mail, "SELECT id,path_pattern FROM file_reservations") == [
            (1, keys[1] + "/src/a.py"),
        ]
        assert query(backup.delivery, DELIVERY_ROWS) == query(result.delivery, DELIVERY_ROWS)
        assert query(result.mail, "SELECT value FROM namespace_metadata WHERE key='scope_mode'") == [
            ("instance",),
        ]
        assert runner.candidate_status() == "verified"
        attachment = source.archive / "projects/one/attachments/proof.txt"
        attachment.write_bytes(attachment.read_bytes() + b" changed")
        assert runner.candidate_status() == "ambiguous"


@pytest.mark.parametrize("project_count", [1, 2])
@pytest.mark.parametrize(("pattern", "covered", "supported"), [
    ("guarded/task.py", "guarded/task.py", True),
    ("guarded/task.py ", "guarded/task.py", False),
    ("guarded/*.py", "guarded/task.py", False),
    ("guarded/future", "guarded/future/task.py", False),
])
def test_real_mail_reservation_conflict_across_scope_migration(project_count, pattern, covered, supported):
    from test_reservation_conflict_http import call
    from test_scope_migrate_recovery import MailFixture, isolated_environment

    with runner_module.isolated_backup_runner() as runner:
        source, keys = legacy_fixture(runner)
        if project_count == 1:
            _retain_first_project(source, keys[1])
        storage = source.mail.with_name("storage.sqlite3")
        source.mail.rename(storage)
        source = replace(source, mail=storage)
        env = isolated_environment(runner.root)
        original = MailFixture(runner.root, source, env)
        candidate = None
        guarded = Path(keys[1]) / "guarded"
        guarded.mkdir()
        (guarded / "task.py").touch()
        (guarded / "task.py ").touch()
        assert not (guarded / "task.py").samefile(guarded / "task.py ")
        assert not (guarded / "future").exists()

        def reserve(mail, owner, path):
            return call(mail.service, "file_reservation_paths", project_key=keys[1],
                        agent_name=owner, paths=[path], exclusive=True, ttl_seconds=900)

        def assert_conflict(mail, path):
            denied = reserve(mail, "LeasePeer", path)
            assert not denied["granted"]
            assert [holder["agent"] for holder in denied["conflicts"][0]["holders"]] == ["Alpha"]

        try:
            original.start()
            call(original.service, "register_agent", project_key=keys[1], name="LeasePeer",
                 program="codex", model="fixture")
            lease, = reserve(original, "Alpha", pattern)["granted"]
            assert_conflict(original, covered)
            original.stop()
            backup = stopped_backup(runner, source)
            before = bytes_of(backup)
            args = dict(as_of=datetime.now(timezone.utc), canonical_project_id=1, archive=source.archive)
            if not supported:
                with pytest.raises(StateMigrationError, match="ACTIVE_RESERVATION_PATTERN_UNSUPPORTED"):
                    runner.migrate_backup(backup, **args)
                assert not (runner.root / "migrated").exists()
                original.start()
                assert_conflict(original, covered)
            else:
                runner.migrate_backup(backup, **args)
                target = runner._stage_cutover(runner._standalone_candidate_record()["candidate"])
                root = runner.root / "replacement"
                root.mkdir(mode=0o700)
                candidate = MailFixture(root, target, env, scope_mode="instance")
                candidate.start()
                path = str(Path(keys[1]) / "guarded/task.py")
                assert_conflict(candidate, path)
                assert reserve(candidate, "Alpha", path)["granted"][0]["id"] == lease["id"]
            assert bytes_of(backup) == before
        finally:
            if candidate is not None and candidate.pid() is not None:
                candidate.stop()
            if original.pid() is not None:
                original.stop()


@pytest.mark.parametrize("layout", [
    "per-message", "legacy", "replaced", "unread", "incomplete-copy",
    "missing-candidate-directory", "replaced-candidate-directory", "legacy-candidate-manifest",
])
def test_cutover_rebinds_consumed_signal_lease(monkeypatch, layout):
    monkeypatch.syspath_prepend(str(ROOT / "integrations/codex_app/src"))
    from agentstack_codex_app.delivery import DeliveryManager, DeliveryScope, _timestamp
    from agentstack_codex_app.wake import _scan_signal_messages
    from test_scope_migrate_service import prepare_old_signals

    with runner_module.isolated_backup_runner() as runner:
        source, keys = legacy_fixture(runner)
        prepare_old_signals(source)
        agents = source.signals / "projects/two/agents"
        (agents / "Beta/103.signal").unlink()
        if layout == "legacy":
            (agents / "Beta").rmdir()
        messages, old_generation, complete = _scan_signal_messages(source.signals, "two", "Beta")
        assert complete and old_generation and [message.message_id for message in messages] == [105]
        (agents / "Beta.signal").unlink()
        if layout == "replaced":
            agents.rename(runner.root / "retired-signals")
            (agents / "Beta").mkdir(parents=True)
        with closing(sqlite3.connect(source.mail)) as db, db:
            read_ts = None if layout == "unread" else AS_OF.isoformat()
            assert db.execute("UPDATE message_recipients SET read_ts=? WHERE message_id=105 AND agent_id=2",
                              (read_ts,)).rowcount == 1
        DeliveryManager(source.delivery)
        with closing(sqlite3.connect(source.delivery)) as db, db:
            assert db.execute("UPDATE codex_app_delivery_state SET signal_generation=?, lease_expires_at=? "
                              "WHERE message_id=105 AND status='leased'", (old_generation, _timestamp(AS_OF))).rowcount == 1

        backup = stopped_backup(runner, source)
        result = runner.migrate_backup(backup, canonical_project_id=1, as_of=AS_OF,
                                       archive=source.archive, signals=source.signals)
        record = runner._standalone_candidate_record()["candidate"]
        if layout in {"missing-candidate-directory", "replaced-candidate-directory", "legacy-candidate-manifest"}:
            manifest = runner_module.tree_manifest(result.signals)
            assert runner.candidate_status() == "verified"
            directory = result.signals / "projects/one/agents/Beta"
            assert directory.is_dir() and not list(directory.iterdir())
            if layout == "missing-candidate-directory":
                directory.rmdir()
            elif layout == "replaced-candidate-directory":
                directory.rename(runner.root / "retired-candidate-directory")
                directory.mkdir()
            else:
                state = runner._standalone_candidate_record()
                del state["candidate"]["artifacts"]["signal_directories"]
                runner_module.atomic_json(runner.root / runner_module.CANDIDATE_RECORD, state)
                record = state["candidate"]
            assert runner_module.tree_manifest(result.signals) == manifest
            assert runner.candidate_status() == "ambiguous"
            with pytest.raises(runner_module.BackupError, match="Candidate signals|Cutover signals"):
                runner._stage_cutover(record)
            assert not (runner.root / "activated").exists()
            return

        if layout == "incomplete-copy":
            copytree = runner_module.shutil.copytree

            def copy_without_empty_directory(src, dst, *args, **kwargs):
                target = copytree(src, dst, *args, **kwargs)
                if src == result.signals:
                    (Path(target) / "projects/one/agents/Beta").rmdir()
                return target

            monkeypatch.setattr(runner_module.shutil, "copytree", copy_without_empty_directory)
            with pytest.raises(runner_module.BackupError, match="Cutover signals differ"):
                runner._stage_cutover(record)
            assert not (runner.root / "activated").exists()
            return

        active = runner._stage_cutover(record)
        state = "SELECT status,signal_generation,attempt_count FROM codex_app_delivery_state WHERE message_id=105"
        assert query(backup.delivery, state) == [("leased", old_generation, 3)]
        messages, active_generation, complete = _scan_signal_messages(active.signals, "one", "Beta")
        assert complete and active_generation and active_generation != old_generation and not messages
        rebound = layout not in {"replaced", "unread"}
        if rebound:
            _, candidate_generation, _ = _scan_signal_messages(result.signals, "one", "Beta")
            assert candidate_generation and candidate_generation not in {old_generation, active_generation}
            assert query(result.delivery, state) == [("leased", candidate_generation, 3)]
        assert query(active.delivery, state) == [("leased", active_generation if rebound else old_generation, 3)]
        manager = DeliveryManager(
            active.delivery, clock=lambda: AS_OF,
            scope=DeliveryScope(canonical_project_key=keys[1], internal_keys=frozenset(keys.values()),
                                mail_instance_id="fixture-instance"),
            mail_instance=lambda: "fixture-instance",
        )
        # 106 is the fixture's signal-less dead_letter row; reconcile_absent clears
        # absent dead_letter rows across signal generations, while leased 105
        # still requires the rebound active_generation.
        assert manager.reconcile_absent(keys[1], "Beta", [], signal_generation=active_generation) == (
            [105, 106] if rebound else [106])
        assert query(active.delivery, state)[0][::2] == ("delivered" if rebound else "leased", 3)


def test_zero_projects_creates_only_the_first_canonical_project():
    with runner_module.isolated_backup_runner() as runner:
        source, _ = legacy_fixture(runner)
        with closing(sqlite3.connect(source.mail)) as db, db:
            for table, in db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name <> 'mail_instances' "
                "AND name NOT LIKE 'fts_messages%' AND name NOT LIKE 'sqlite_%'"
            ).fetchall():
                db.execute(f"DELETE FROM {migration.quoted(table)}")
        with closing(sqlite3.connect(source.delivery)) as db, db:
            db.execute("DELETE FROM codex_app_delivery_state")
        backup = stopped_backup(runner, source)
        result = runner.migrate_backup(backup, as_of=AS_OF)
        assert query(backup.mail, "SELECT * FROM projects") == []
        assert query(result.mail, "SELECT id,slug,human_key FROM projects") == [
            (1, "orrery-global", "/__orrery_global__"),
        ]
        assert query(result.mail, "SELECT instance_id FROM mail_instances") == [("fixture-instance",)]
        assert result.receipt.project_ids == {}


@pytest.mark.parametrize("reason", [
    "AGENT_NAME_COLLISION",
    "WINDOW_MAPPING_REQUIRED",
    "ABSOLUTE_LEASE_COLLISION",
    "ATTACHMENT_MISSING",
    "DELIVERY_IDENTITY_MISMATCH",
    "DATABASE_INTEGRITY_CHECK_FAILED",
    "FTS_ROWS_MISMATCH",
])
def test_refusal_leaves_backup_and_discards_working_copies(reason):
    with runner_module.isolated_backup_runner() as runner:
        source, _ = legacy_fixture(runner, reason)
        with closing(sqlite3.connect(source.mail)) as db, db:
            if reason == "DATABASE_INTEGRITY_CHECK_FAILED":
                db.execute("INSERT INTO message_recipients (message_id,agent_id,kind) VALUES (999,1,'to')")
            if reason == "FTS_ROWS_MISMATCH":
                db.execute("DELETE FROM fts_messages WHERE rowid=101")
        backup = stopped_backup(runner, source)
        before = bytes_of(backup)
        with pytest.raises(StateMigrationError, match=reason):
            runner.migrate_backup(backup, canonical_project_id=2, as_of=AS_OF, archive=source.archive)
        assert bytes_of(backup) == before
        assert not (runner.root / "migrated").exists()
        assert not list(runner.root.glob(".migrated-*"))


def test_failure_after_both_writes_rolls_back_and_retry_uses_the_sealed_pair(monkeypatch):
    with runner_module.isolated_backup_runner() as runner:
        source, keys = legacy_fixture(runner)
        # Keep a different canonical choice so the delivery ledger must be rewritten.
        backup = stopped_backup(runner, source)
        before = bytes_of(backup)
        transform = runner_module.transform_working_pair
        verify = migration._verify

        def fail_before_commit(db, schema_name, original_schema, expected):
            verify(db, schema_name, original_schema, expected)
            if schema_name == "delivery":
                assert db.execute("SELECT count(*) FROM projects").fetchone()[0] == 1
                assert db.execute("SELECT DISTINCT project_key FROM delivery.codex_app_delivery_state").fetchone()[0] == keys[1]
                raise OSError("fixture after writes in both databases")

        def witness_rollback(mail, delivery, *args):
            with pytest.raises(OSError, match="fixture after writes"):
                transform(mail, delivery, *args)
            assert query(mail, "SELECT id FROM projects ORDER BY id") == [(1,), (2,)]
            assert query(delivery, DELIVERY_ROWS) == query(backup.delivery, DELIVERY_ROWS)
            assert migration.MAIL_META not in {name for _, name in schema(mail)}
            assert migration.DELIVERY_META not in {name for _, name in schema(delivery)}
            raise OSError("fixture after writes in both databases")

        with monkeypatch.context() as fault:
            fault.setattr(migration, "_verify", fail_before_commit)
            fault.setattr(runner_module, "transform_working_pair", witness_rollback)
            with pytest.raises(OSError, match="fixture after writes"):
                runner.migrate_backup(backup, canonical_project_id=1, as_of=AS_OF, archive=source.archive)
        assert bytes_of(backup) == before
        assert not (runner.root / "migrated").exists()

        result = runner.migrate_backup(backup, canonical_project_id=1, as_of=AS_OF, archive=source.archive)
        assert query(result.delivery, "SELECT DISTINCT project_key FROM codex_app_delivery_state") == [
            (keys[1],),
        ]
        assert bytes_of(backup) == before


def test_backup_byte_change_is_refused_before_copy():
    with runner_module.isolated_backup_runner() as runner:
        source, _ = legacy_fixture(runner)
        backup = stopped_backup(runner, source)
        with closing(sqlite3.connect(backup.delivery)) as db:
            db.execute("PRAGMA user_version=123")
        with pytest.raises(runner_module.BackupError, match="Verified backup pair changed"):
            runner.migrate_backup(backup, canonical_project_id=2, as_of=AS_OF, archive=source.archive)
        assert not (runner.root / "migrated").exists()
