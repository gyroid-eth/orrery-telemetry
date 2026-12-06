"""Fresh installations start in instance scope; existing installs never change.

The first class of tests exercises the decision and the two resumable writes
against a real SQLite schema and the migration tool's own readers. The second
class runs the installer end to end with a real isolated Mail service.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from contextlib import contextmanager
from pathlib import Path
import re
import secrets
import shlex
import shutil
import sqlite3
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from service_teardown import stop_dashboard
from test_install_agentstack_mail import (
    INSTALLER,
    ROOT,
    _base_env,
    _fake_linux_bin,
    _free_port,
    _health,
    _stop_mail,
    _wait_health,
)

sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "integrations" / "codex_app" / "src"))

MODULE = ROOT / "scripts/lib/fresh_instance_scope.py"
MAIL_ENTRYPOINTS = (
    "agentstack-mail",
    "agentstack-mail-service",
    "agentstack-mail-migrate",
    "agentstack-enroll",
)

from bin.lib import instance_scope, protected_roots, scope_migrate, sqlite_snapshot  # noqa: E402


def _schema(connection: sqlite3.Connection) -> None:
    connection.executescript(
        "CREATE TABLE projects (id INTEGER NOT NULL, slug VARCHAR(255) NOT NULL,"
        " human_key VARCHAR(255) NOT NULL, created_at DATETIME NOT NULL,"
        " archived_at DATETIME, PRIMARY KEY (id));"
        "CREATE TABLE agents (id INTEGER NOT NULL, project_id INTEGER,"
        " name VARCHAR(255) NOT NULL, program VARCHAR(255), model VARCHAR(255),"
        " retired_at DATETIME, PRIMARY KEY (id));"
        "CREATE TABLE messages (id INTEGER NOT NULL, project_id INTEGER,"
        " subject VARCHAR(255), body_md TEXT, created_ts DATETIME, PRIMARY KEY (id));"
        "CREATE TABLE file_reservations (id INTEGER NOT NULL, project_id INTEGER,"
        " agent_id INTEGER, path_pattern TEXT, released_ts DATETIME,"
        " expires_ts DATETIME, PRIMARY KEY (id));"
        "CREATE TABLE window_identities (id INTEGER NOT NULL, project_id INTEGER,"
        " window_uuid VARCHAR(255), display_name VARCHAR(255), expires_ts DATETIME,"
        " PRIMARY KEY (id));"
        "CREATE TABLE mail_instances (id INTEGER NOT NULL, instance_id VARCHAR(64),"
        " created_at DATETIME, PRIMARY KEY (id));"
    )
    connection.execute("INSERT INTO mail_instances VALUES (1, ?, NULL)",
                       ("fixture-instance",))


def _fresh_database(path: Path, *, project: str | None = None,
                    agent: bool = False, metadata: dict[str, str] | None = None) -> None:
    with sqlite3.connect(path) as connection:
        _schema(connection)
        if project is None and metadata is None and not agent:
            return
        if metadata is not None:
            connection.execute(
                "CREATE TABLE namespace_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            connection.executemany("INSERT INTO namespace_metadata VALUES (?, ?)",
                                   metadata.items())
        if project is not None:
            connection.execute(
                "INSERT INTO projects VALUES (1, 'fixture', ?,"
                " '2026-01-01 00:00:00.000000', NULL)", (project,))
        if agent:
            connection.execute(
                "INSERT INTO agents VALUES (1, 1, 'FixtureAgent', 'fixture', 'fixture', NULL)")


def _instance_metadata() -> dict[str, str]:
    return {
        "scope_mode": "instance",
        "legacy_project_keys_json": "[]",
        "legacy_agent_ids_json": "{}",
    }


def _wal_instance_database(path: Path, project: Path) -> sqlite3.Connection:
    """Build a complete instance DB whose schema and rows live only in the WAL."""
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA wal_autocheckpoint=0")
    _schema(connection)
    connection.execute(
        "CREATE TABLE namespace_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
    connection.executemany("INSERT INTO namespace_metadata VALUES (?, ?)",
                           _instance_metadata().items())
    connection.execute(
        "INSERT INTO projects VALUES (1, 'fixture', ?,"
        " '2026-01-01 00:00:00.000000', NULL)", (str(project),))
    connection.commit()
    return connection


def _write_instance_local_state(home: Path, project: Path) -> None:
    connections = home / "connections"
    connections.mkdir(parents=True, exist_ok=True)
    profile = connections / "local.json"
    profile.write_text(json.dumps({
        "kind": "orrery-mail-connection-v1",
        "scope_mode": "instance",
        "canonical_project_key": str(project),
        "legacy_project_keys": [],
        "expected_server_instance_id": "fixture-instance",
    }), encoding="utf-8")
    profile.chmod(0o600)
    ledger = home / "protected-roots.json"
    ledger.write_text(json.dumps({
        "schema_version": 1,
        "state": "active",
        "roots": [{"path": str(project.resolve()), "shared_id": None}],
    }), encoding="utf-8")
    ledger.chmod(0o600)


def _run(home: Path, database: Path, project: Path | str = "",
         *extra: str) -> subprocess.CompletedProcess[str]:
    command = [
        sys.executable, str(MODULE),
        "--home", str(home),
        "--mail-db", str(database),
        "--project-key", str(project),
        "--extra-protected-roots", str(home.parent / "extra"),
        "--mcp-url", "http://127.0.0.1:9/mcp",
        "--mail-env", str(home / "mail-service/renders/probe/service.env"),
        "--management-socket", str(home / "mail.sock"),
        "--runtime-dir", str(home / "runtime"),
        *extra,
    ]
    return subprocess.run(command, cwd=ROOT, text=True, capture_output=True)


def _module():
    spec = importlib.util.spec_from_file_location(
        "fresh_instance_scope_test", MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _profile(home: Path) -> dict:
    path = home / "connections/local.json"
    value = json.loads(path.read_text(encoding="utf-8"))
    assert path.stat().st_mode & 0o777 == 0o600
    return value


def _ledger(home: Path) -> dict:
    path = home / "protected-roots.json"
    value = json.loads(path.read_text(encoding="utf-8"))
    assert path.stat().st_mode & 0o777 == 0o600
    return value


def test_empty_database_initializes_instance_scope(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    extra = tmp_path / "extra"
    extra.mkdir()
    database = tmp_path / "storage.sqlite3"
    _fresh_database(database)

    result = _run(home, database, project)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "initialized instance scope" in result.stdout
    expected_slug = re.sub(
        r"[^a-z0-9]+", "-", str(project).strip().lower()).strip("-") or "project"
    with sqlite3.connect(database) as connection:
        row = connection.execute("SELECT human_key, slug FROM projects").fetchone()
        assert row[0] == str(project)
        assert row[1] == expected_slug
        assert connection.execute(
            "SELECT key, value FROM namespace_metadata ORDER BY key").fetchall() == [
                ("legacy_agent_ids_json", "{}"),
                ("legacy_project_keys_json", "[]"),
                ("scope_mode", "instance"),
            ]
    profile = _profile(home)
    assert profile["kind"] == "orrery-mail-connection-v1"
    assert profile["scope_mode"] == "instance"
    assert profile["canonical_project_key"] == str(project)
    assert profile["legacy_project_keys"] == []
    assert profile["expected_server_instance_id"] == "fixture-instance"
    assert profile["http_bearer_mode"] == "disabled"
    ledger = _ledger(home)
    assert ledger == {
        "schema_version": 1,
        "state": "active",
        "roots": [
            {"path": str(project.resolve()), "shared_id": None},
            {"path": str(extra.resolve()), "shared_id": None},
        ],
    }
    report = scope_migrate.inspect_database(database, home, {})
    assert report["namespace_plan"] == "already-instance"
    assert report["scope_mode"] == "instance"
    descriptor = instance_scope.read_scope(home)
    assert descriptor is not None
    assert descriptor.mail_instance_id == "fixture-instance"
    assert descriptor.canonical_project_key == str(project)
    assert protected_roots.read_ledger(home / "protected-roots.json")["state"] == "active"

    second = _run(home, database, project)
    assert second.returncode == 0, second.stdout + second.stderr
    assert "keep the completed instance scope" in second.stdout
    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 1


def test_resume_after_database_conversion_writes_missing_profile(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    database = tmp_path / "storage.sqlite3"
    _fresh_database(database)
    assert _run(home, database, project).returncode == 0
    (home / "connections/local.json").unlink()

    result = _run(home, database, project)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "resume the interrupted instance scope" in result.stdout
    assert "connections/local.json" in result.stdout
    profile = _profile(home)
    assert profile["scope_mode"] == "instance"
    assert profile["expected_server_instance_id"] == "fixture-instance"
    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 1


def test_resume_after_profile_writes_missing_ledger(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    database = tmp_path / "storage.sqlite3"
    _fresh_database(database)
    assert _run(home, database, project).returncode == 0
    profile_before = (home / "connections/local.json").read_bytes()
    (home / "protected-roots.json").unlink()

    result = _run(home, database, project)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "protected-roots.json" in result.stdout
    assert (home / "connections/local.json").read_bytes() == profile_before
    assert _ledger(home)["roots"] == [
        {"path": str(project.resolve()), "shared_id": None},
        {"path": str((home.parent / "extra").resolve()), "shared_id": None},
    ]


def test_instance_database_with_data_and_missing_profile_fails(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    database = tmp_path / "storage.sqlite3"
    _fresh_database(database, project=str(project.resolve()), agent=True,
                    metadata=_instance_metadata())

    result = _run(home, database, project)

    assert result.returncode != 0
    assert "FRESH_SCOPE_INCONSISTENT_INSTANCE" in result.stderr
    assert not (home / "connections/local.json").exists()
    assert not (home / "protected-roots.json").exists()


def test_instance_database_with_project_profile_fails_without_overwrite(tmp_path):
    home = tmp_path / "home"
    (home / "connections").mkdir(parents=True)
    project = tmp_path / "project"
    project.mkdir()
    database = tmp_path / "storage.sqlite3"
    _fresh_database(database, project=str(project.resolve()),
                    metadata=_instance_metadata())
    profile_path = home / "connections/local.json"
    profile_path.write_text(
        json.dumps({"kind": "orrery-mail-connection-v1", "scope_mode": "project"}) + "\n",
        encoding="utf-8")
    profile_path.chmod(0o600)
    before = profile_path.read_bytes()

    result = _run(home, database, project)

    assert result.returncode != 0
    assert "project-profile-on-instance-database" in result.stderr
    assert profile_path.read_bytes() == before


def test_existing_project_database_is_untouched(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    database = tmp_path / "storage.sqlite3"
    _fresh_database(database, project="/legacy/project", agent=True)

    result = _run(home, database, project)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "keep project scope" in result.stdout
    assert not (home / "connections/local.json").exists()
    assert not (home / "protected-roots.json").exists()
    with sqlite3.connect(database) as connection:
        assert connection.execute(
            "SELECT name FROM sqlite_master WHERE name='namespace_metadata'").fetchone() is None
        assert connection.execute("SELECT COUNT(*) FROM agents").fetchone()[0] == 1


def test_corrupt_database_falls_back_to_project_scope(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    database = tmp_path / "storage.sqlite3"
    database.write_bytes(b"not a sqlite database")

    result = _run(home, database, project)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "keep project scope" in result.stdout
    assert not (home / "connections/local.json").exists()
    assert not (home / "protected-roots.json").exists()


@pytest.mark.parametrize("extra", [("--update-mail",), ("--dry-run",)])
def test_update_and_dry_run_leave_the_database_alone(tmp_path, extra):
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    database = tmp_path / "storage.sqlite3"
    _fresh_database(database)

    result = _run(home, database, project, *extra)

    assert result.returncode == 0, result.stdout + result.stderr
    if extra == ("--dry-run",):
        assert "would initialize" in result.stdout
    else:
        assert "keep project scope" in result.stdout
    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 0
        assert connection.execute(
            "SELECT name FROM sqlite_master WHERE name='namespace_metadata'").fetchone() is None
    assert not (home / "connections/local.json").exists()
    assert not (home / "protected-roots.json").exists()


def test_existing_install_state_skips_an_empty_database(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    (home / "install-state.json").write_text("{}\n", encoding="utf-8")
    project = tmp_path / "project"
    project.mkdir()
    database = tmp_path / "storage.sqlite3"
    _fresh_database(database)

    result = _run(home, database, project)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "existing-install-state" in result.stdout
    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 0


def test_explicit_project_scope_is_never_initialized(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    database = tmp_path / "storage.sqlite3"
    _fresh_database(database, metadata={"scope_mode": "project"})

    result = _run(home, database, project)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "keep project scope (explicit-project-scope)" in result.stdout
    assert not (home / "connections/local.json").exists()
    assert not (home / "protected-roots.json").exists()
    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 0
        assert connection.execute(
            "SELECT value FROM namespace_metadata WHERE key='scope_mode'").fetchone()[0] == "project"


@pytest.mark.parametrize("table", [
    "agents", "messages", "message_recipients", "file_reservations",
    "window_identities", "products", "product_project_links", "agent_links",
    "project_sibling_suggestions", "message_summaries",
    "enrollment_requests", "enrollment_audits",
])
def test_any_business_table_row_blocks_initialization(tmp_path, table):
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    database = tmp_path / "storage.sqlite3"
    _fresh_database(database)
    with sqlite3.connect(database) as connection:
        if table == "agents":
            connection.execute("INSERT INTO agents VALUES (1, 1, 'Alpha', 'test', 'test', NULL)")
        elif table == "messages":
            connection.execute("INSERT INTO messages VALUES (1, 1, 'subject', 'body', 'now')")
        elif table == "file_reservations":
            connection.execute(
                "INSERT INTO file_reservations VALUES (1, 1, 1, 'path', NULL, NULL)")
        elif table == "window_identities":
            connection.execute(
                "INSERT INTO window_identities VALUES (1, 1, 'uuid', 'window', NULL)")
        else:
            connection.execute(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY)")
            connection.execute(f"INSERT INTO {table} (id) VALUES (1)")

    result = _run(home, database, project)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "keep project scope (existing-project-data)" in result.stdout
    assert not (home / "connections/local.json").exists()
    assert not (home / "protected-roots.json").exists()
    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 0
        assert connection.execute(
            "SELECT name FROM sqlite_master WHERE name='namespace_metadata'").fetchone() is None


def test_any_dynamic_business_table_row_blocks_initialization(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    database = tmp_path / "storage.sqlite3"
    _fresh_database(database)
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE future_history (id INTEGER PRIMARY KEY)")
        connection.execute("INSERT INTO future_history (id) VALUES (1)")

    result = _run(home, database, project)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "keep project scope (existing-project-data)" in result.stdout
    assert not (home / "connections/local.json").exists()


def test_instance_metadata_and_fts_rows_do_not_block_initialization(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    database = tmp_path / "storage.sqlite3"
    _fresh_database(database)
    with sqlite3.connect(database) as connection:
        connection.execute(
            "CREATE TABLE mail_message_id_floor "
            "(singleton INTEGER PRIMARY KEY, last_deleted_id INTEGER)")
        connection.execute("INSERT INTO mail_message_id_floor VALUES (1, 0)")
        connection.execute(
            "CREATE TABLE server_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        connection.execute("INSERT INTO server_metadata VALUES ('schema', '2')")
        connection.execute(
            "CREATE TABLE mail_instance_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        connection.execute("INSERT INTO mail_instance_meta VALUES ('generation', '1')")
        connection.execute("CREATE TABLE fts_messages (id INTEGER PRIMARY KEY)")
        connection.execute("INSERT INTO fts_messages (id) VALUES (1)")
        connection.execute("CREATE TABLE fts_messages_data (id INTEGER PRIMARY KEY)")
        connection.execute("INSERT INTO fts_messages_data (id) VALUES (1)")

    result = _run(home, database, project)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "initialized instance scope" in result.stdout
    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 1


@pytest.mark.parametrize("case", ["message-floor", "sqlite-sequence"])
def test_deleted_history_is_not_an_empty_database(tmp_path, case):
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    database = tmp_path / "storage.sqlite3"
    _fresh_database(database)
    with sqlite3.connect(database) as connection:
        if case == "message-floor":
            connection.execute(
                "CREATE TABLE mail_message_id_floor "
                "(singleton INTEGER PRIMARY KEY, last_deleted_id INTEGER NOT NULL)")
            connection.execute("INSERT INTO mail_message_id_floor VALUES (1, 1)")
        else:
            connection.execute(
                "CREATE TABLE future_auto (id INTEGER PRIMARY KEY AUTOINCREMENT)")
            connection.execute("INSERT INTO future_auto DEFAULT VALUES")
            connection.execute("DELETE FROM future_auto")

    result = _run(home, database, project)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "keep project scope (existing-project-history)" in result.stdout
    assert not (home / "connections/local.json").exists()
    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 0


def test_symlink_project_key_matches_env_database_and_profile(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    real_project = tmp_path / "real-project"
    real_project.mkdir()
    linked_project = tmp_path / "linked-project"
    linked_project.symlink_to(real_project, target_is_directory=True)
    (tmp_path / "extra").mkdir()
    database = tmp_path / "storage.sqlite3"
    _fresh_database(database)

    result = _run(home, database, linked_project)

    assert result.returncode == 0, result.stdout + result.stderr
    expected = str(linked_project)
    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT human_key FROM projects").fetchone()[0] == expected
    profile = _profile(home)
    assert profile["canonical_project_key"] == expected
    descriptor = instance_scope.read_scope(home)
    assert descriptor is not None
    assert descriptor.canonical_project_key == expected
    assert descriptor.internal_keys == {expected}
    ledger = _ledger(home)
    assert {"path": str(real_project.resolve()), "shared_id": None} in ledger["roots"]
    assert {"path": str(linked_project), "shared_id": None} not in ledger["roots"]

    parser = home / "bin/lib/instance_scope.py"
    parser.parent.mkdir(parents=True)
    shutil.copy(ROOT / "bin/lib/instance_scope.py", parser)
    from agentstack_codex_app.daemon import delivery_scope_from_env

    delivery = delivery_scope_from_env({
        "AGENTSTACK_HOME": str(home),
        "AGENTSTACK_LABEL_PREFIX": "org.agentstack.test.fresh-instance",
        "AGENTSTACK_PROJECT_KEY": expected,
    })
    assert delivery is not None
    assert delivery.canonical_project_key == expected
    assert expected in delivery.internal_keys


def test_reinstall_aligns_real_path_to_symlink_canonical(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    real_project = tmp_path / "real-project"
    real_project.mkdir()
    linked_project = tmp_path / "linked-project"
    linked_project.symlink_to(real_project, target_is_directory=True)
    (tmp_path / "extra").mkdir()
    database = tmp_path / "storage.sqlite3"
    _fresh_database(database)
    assert _run(home, database, linked_project).returncode == 0

    aligned = _run(home, database, real_project, "--align-project-key")

    assert aligned.returncode == 0, aligned.stdout + aligned.stderr
    assert aligned.stdout.strip() == str(linked_project)
    profile = _profile(home)
    assert profile["canonical_project_key"] == str(linked_project)
    (home / "env.sh").write_text(
        f'export AGENTSTACK_PROJECT_KEY="{aligned.stdout.strip()}"\n',
        encoding="utf-8",
    )
    assert aligned.stdout.strip() in (home / "env.sh").read_text(encoding="utf-8")

    parser = home / "bin/lib/instance_scope.py"
    parser.parent.mkdir(parents=True)
    shutil.copy(ROOT / "bin/lib/instance_scope.py", parser)
    from agentstack_codex_app.daemon import delivery_scope_from_env

    delivery = delivery_scope_from_env({
        "AGENTSTACK_HOME": str(home),
        "AGENTSTACK_LABEL_PREFIX": "org.agentstack.test.fresh-instance",
        "AGENTSTACK_PROJECT_KEY": aligned.stdout.strip(),
    })
    assert delivery is not None
    assert delivery.canonical_project_key == str(linked_project)

    other = tmp_path / "other-project"
    other.mkdir()
    refused = _run(home, database, other, "--align-project-key")
    assert refused.returncode != 0
    assert "FRESH_SCOPE_PROJECT_KEY_MISMATCH" in refused.stderr


@pytest.mark.parametrize("mutation", ["missing-profile", "project-profile",
                                      "wrong-instance", "extra-alias"])
def test_verify_only_rejects_inconsistent_instance_scope(tmp_path, mutation):
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    database = tmp_path / "storage.sqlite3"
    _fresh_database(database)
    assert _run(home, database, project).returncode == 0
    profile_path = home / "connections/local.json"
    profile = json.loads(profile_path.read_text(encoding="utf-8"))
    if mutation == "missing-profile":
        profile_path.unlink()
    elif mutation == "project-profile":
        profile["scope_mode"] = "project"
    elif mutation == "wrong-instance":
        profile["expected_server_instance_id"] = "another-instance"
    else:
        profile["legacy_project_keys"] = ["/not-in-the-database"]
    if mutation != "missing-profile":
        profile_path.write_text(json.dumps(profile) + "\n", encoding="utf-8")
        profile_path.chmod(0o600)

    result = _run(home, database, project, "--verify-only")

    assert result.returncode != 0
    assert "FRESH_SCOPE" in result.stderr
    if mutation == "missing-profile":
        assert not (home / "connections/local.json").exists()


def test_verify_only_allows_project_scope(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    database = tmp_path / "storage.sqlite3"
    _fresh_database(database, project="/legacy/project", agent=True)

    result = _run(home, database, project, "--verify-only")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "no instance database to verify" in result.stdout
    assert not (home / "connections/local.json").exists()


def test_verify_only_rejects_instance_profile_on_project_database(tmp_path):
    home = tmp_path / "home"
    (home / "connections").mkdir(parents=True)
    project = tmp_path / "project"
    project.mkdir()
    database = tmp_path / "storage.sqlite3"
    _fresh_database(database, project="/legacy/project", agent=True)
    profile_path = home / "connections/local.json"
    profile_path.write_text(json.dumps({
        "kind": "orrery-mail-connection-v1",
        "scope_mode": "instance",
        "canonical_project_key": "/legacy/project",
    }) + "\n", encoding="utf-8")
    profile_path.chmod(0o600)
    before = profile_path.read_bytes()

    result = _run(home, database, project, "--verify-only")

    assert result.returncode != 0
    assert "FRESH_SCOPE_INCONSISTENT_INSTANCE" in result.stderr
    assert profile_path.read_bytes() == before


@pytest.mark.parametrize("scope_mode", [None, "project"])
def test_verify_only_allows_an_unreadable_database_without_instance_profile(
        tmp_path, scope_mode):
    home = tmp_path / "home"
    home.mkdir()
    database = tmp_path / "storage.sqlite3"
    database.touch()
    if scope_mode is not None:
        connections = home / "connections"
        connections.mkdir()
        profile_path = connections / "local.json"
        profile_path.write_text(
            json.dumps({"scope_mode": scope_mode}) + "\n", encoding="utf-8")
        profile_path.chmod(0o600)

    result = _run(home, database, "", "--verify-only")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "no instance database to verify" in result.stdout


def test_verify_only_rejects_an_unreadable_database_with_an_instance_profile(tmp_path):
    home = tmp_path / "home"
    connections = home / "connections"
    connections.mkdir(parents=True)
    database = tmp_path / "storage.sqlite3"
    database.touch()
    profile_path = connections / "local.json"
    profile_path.write_text(json.dumps({
        "kind": "orrery-mail-connection-v1",
        "scope_mode": "instance",
    }) + "\n", encoding="utf-8")
    profile_path.chmod(0o600)

    result = _run(home, database, "", "--verify-only")

    assert result.returncode != 0
    assert "FRESH_SCOPE_DATABASE_UNREADABLE" in result.stderr


def test_already_instance_reuse_rejects_profile_alias_not_in_database(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    database = tmp_path / "storage.sqlite3"
    _fresh_database(database)
    assert _run(home, database, project).returncode == 0
    profile_path = home / "connections/local.json"
    profile = json.loads(profile_path.read_text(encoding="utf-8"))
    profile["legacy_project_keys"] = ["/not-in-the-database"]
    profile_path.write_text(json.dumps(profile) + "\n", encoding="utf-8")
    profile_path.chmod(0o600)
    before = profile_path.read_bytes()

    result = _run(home, database, project)

    assert result.returncode != 0
    assert "FRESH_SCOPE_VERIFICATION_FAILED" in result.stderr
    assert profile_path.read_bytes() == before


def test_resume_rejects_profile_alias_before_writing_the_missing_ledger(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    database = tmp_path / "storage.sqlite3"
    _fresh_database(database)
    assert _run(home, database, project).returncode == 0
    ledger_path = home / "protected-roots.json"
    ledger_path.unlink()
    profile_path = home / "connections/local.json"
    profile = json.loads(profile_path.read_text(encoding="utf-8"))
    profile["legacy_project_keys"] = ["/not-in-the-database"]
    profile_path.write_text(json.dumps(profile) + "\n", encoding="utf-8")
    profile_path.chmod(0o600)

    result = _run(home, database, project)

    assert result.returncode != 0
    assert "FRESH_SCOPE_VERIFICATION_FAILED" in result.stderr
    assert not ledger_path.exists()


def test_fresh_initialization_preserves_existing_ledger_roots(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    (tmp_path / "extra").mkdir()
    ledger_path = home / "protected-roots.json"
    ledger_path.write_text(json.dumps({
        "schema_version": 1,
        "state": "active",
        "roots": [{"path": str(other.resolve()), "shared_id": None}],
    }) + "\n", encoding="utf-8")
    ledger_path.chmod(0o600)
    database = tmp_path / "storage.sqlite3"
    _fresh_database(database)

    result = _run(home, database, project)

    assert result.returncode == 0, result.stdout + result.stderr
    roots = _ledger(home)["roots"]
    assert {"path": str(other.resolve()), "shared_id": None} in roots
    assert {"path": str(project.resolve()), "shared_id": None} in roots
    assert {"path": str((tmp_path / "extra").resolve()), "shared_id": None} in roots


def test_resume_after_database_commit_merges_existing_ledger(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    (tmp_path / "extra").mkdir()
    database = tmp_path / "storage.sqlite3"
    _fresh_database(database)
    _module()._initialize_database(database, str(project))
    ledger_path = home / "protected-roots.json"
    ledger_path.write_text(json.dumps({
        "schema_version": 1,
        "state": "active",
        "roots": [{"path": str(other.resolve()), "shared_id": None}],
    }) + "\n", encoding="utf-8")
    ledger_path.chmod(0o600)

    result = _run(home, database, project)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "resume the interrupted instance scope" in result.stdout
    roots = _ledger(home)["roots"]
    assert {"path": str(other.resolve()), "shared_id": None} in roots
    assert {"path": str(project.resolve()), "shared_id": None} in roots
    assert {"path": str((tmp_path / "extra").resolve()), "shared_id": None} in roots
    assert _profile(home)["canonical_project_key"] == str(project)


def test_resume_aligns_real_path_to_saved_symlink_without_profile(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    real_project = tmp_path / "real-project"
    real_project.mkdir()
    linked_project = tmp_path / "linked-project"
    linked_project.symlink_to(real_project, target_is_directory=True)
    (tmp_path / "extra").mkdir()
    database = tmp_path / "storage.sqlite3"
    _fresh_database(database)
    _module()._initialize_database(database, str(linked_project))

    aligned = _run(home, database, real_project, "--align-project-key")

    assert aligned.returncode == 0, aligned.stdout + aligned.stderr
    assert aligned.stdout.strip() == str(linked_project)
    result = _run(home, database, real_project)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "resume the interrupted instance scope" in result.stdout
    assert _profile(home)["canonical_project_key"] == str(linked_project)
    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT human_key FROM projects").fetchone()[0] == str(
            linked_project)


def test_resume_uses_saved_symlink_key_without_align(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    real_project = tmp_path / "real-project"
    real_project.mkdir()
    linked_project = tmp_path / "linked-project"
    linked_project.symlink_to(real_project, target_is_directory=True)
    (tmp_path / "extra").mkdir()
    database = tmp_path / "storage.sqlite3"
    _fresh_database(database)
    _module()._initialize_database(database, str(linked_project))

    result = _run(home, database, real_project)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "resume the interrupted instance scope" in result.stdout
    assert _profile(home)["canonical_project_key"] == str(linked_project)


@pytest.mark.parametrize("failure", ["protected-roots.json", "local.json"])
def test_resume_after_each_initialization_write_boundary(tmp_path, monkeypatch, failure):
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    extra = tmp_path / "extra"
    extra.mkdir()
    database = tmp_path / "storage.sqlite3"
    _fresh_database(database)
    ledger_path = home / "protected-roots.json"
    ledger_path.write_text(json.dumps({
        "schema_version": 1,
        "state": "active",
        "roots": [{"path": str(other.resolve()), "shared_id": None}],
    }) + "\n", encoding="utf-8")
    ledger_path.chmod(0o600)
    module = _module()
    real_write = module._atomic_write

    def failing_write(path, payload, mode=0o600):
        if Path(path).name == failure:
            raise OSError("injected write failure")
        return real_write(path, payload, mode)

    monkeypatch.setattr(module, "_atomic_write", failing_write)
    with pytest.raises(OSError):
        module.initialize(home, database, str(project), extra_roots=str(extra),
                          profile_base={})
    monkeypatch.setattr(module, "_atomic_write", real_write)

    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 1
    assert not (home / "connections/local.json").exists()
    if failure == "protected-roots.json":
        assert _ledger(home)["roots"] == [
            {"path": str(other.resolve()), "shared_id": None}]
    else:
        assert {"path": str(project.resolve()), "shared_id": None} in _ledger(home)["roots"]

    module.initialize(home, database, str(project), extra_roots=str(extra), profile_base={})

    roots = _ledger(home)["roots"]
    assert {"path": str(other.resolve()), "shared_id": None} in roots
    assert {"path": str(project.resolve()), "shared_id": None} in roots
    assert {"path": str(extra.resolve()), "shared_id": None} in roots
    assert _profile(home)["canonical_project_key"] == str(project)


def test_normal_reinstall_does_not_resurrect_a_removed_ledger_root(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    (tmp_path / "extra").mkdir()
    database = tmp_path / "storage.sqlite3"
    _fresh_database(database)
    ledger_path = home / "protected-roots.json"
    ledger_path.write_text(json.dumps({
        "schema_version": 1,
        "state": "active",
        "roots": [{"path": str(other.resolve()), "shared_id": None}],
    }) + "\n", encoding="utf-8")
    ledger_path.chmod(0o600)
    assert _run(home, database, project).returncode == 0
    kept = [entry for entry in _ledger(home)["roots"]
            if entry["path"] != str(other.resolve())]
    ledger_path.write_text(json.dumps({
        "schema_version": 1,
        "state": "active",
        "roots": kept,
    }) + "\n", encoding="utf-8")
    ledger_path.chmod(0o600)

    result = _run(home, database, project)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "keep the completed instance scope" in result.stdout
    assert str(other.resolve()) not in {
        entry["path"] for entry in _ledger(home)["roots"]}


def test_ledger_merge_reads_latest_under_writer_lock(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    other = tmp_path / "other"
    other.mkdir()
    concurrent = tmp_path / "concurrent"
    concurrent.mkdir()
    extra = tmp_path / "extra"
    extra.mkdir()
    database = tmp_path / "storage.sqlite3"
    _fresh_database(database)
    ledger_path = home / "protected-roots.json"
    ledger_path.write_text(json.dumps({
        "schema_version": 1,
        "state": "active",
        "roots": [{"path": str(other.resolve()), "shared_id": None}],
    }) + "\n", encoding="utf-8")
    ledger_path.chmod(0o600)
    module = _module()
    events = []
    real_existing = module._existing_ledger
    real_write = module._atomic_write

    @contextmanager
    def locking(path):
        events.append("lock-enter")
        # Simulate a concurrent ``protected-roots add`` that acquired the
        # lock just before this process did.
        data = protected_roots.read_ledger(path)
        data["roots"].append({"path": str(concurrent.resolve()), "shared_id": None})
        protected_roots.save_ledger(ledger_path, data)
        try:
            yield
        finally:
            events.append("lock-exit")

    def recording_existing(path):
        events.append("read")
        return real_existing(path)

    def recording_write(path, payload, mode=0o600):
        events.append(f"write:{Path(path).name}")
        return real_write(path, payload, mode)

    monkeypatch.setattr(protected_roots, "writer_lock", locking)
    monkeypatch.setattr(module, "_existing_ledger", recording_existing)
    monkeypatch.setattr(module, "_atomic_write", recording_write)

    module.initialize(home, database, str(project), extra_roots=str(extra),
                      profile_base={})

    assert events[:4] == ["lock-enter", "read", "write:protected-roots.json",
                          "lock-exit"]
    roots = _ledger(home)["roots"]
    assert {"path": str(concurrent.resolve()), "shared_id": None} in roots
    assert {"path": str(other.resolve()), "shared_id": None} in roots
    assert {"path": str(project.resolve()), "shared_id": None} in roots
    assert {"path": str(extra.resolve()), "shared_id": None} in roots


def test_fresh_initialization_refuses_an_invalid_existing_ledger(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    ledger_path = home / "protected-roots.json"
    original = (json.dumps({
        "schema_version": 1,
        "state": "unmigrated",
        "roots": [],
    }) + "\n").encode()
    ledger_path.write_bytes(original)
    ledger_path.chmod(0o600)
    database = tmp_path / "storage.sqlite3"
    _fresh_database(database)

    result = _run(home, database, project)

    assert result.returncode != 0
    assert "FRESH_SCOPE_LEDGER_INVALID" in result.stderr
    assert not (home / "connections/local.json").exists()
    assert ledger_path.read_bytes() == original
    with sqlite3.connect(database) as connection:
        # The invalid ledger is rejected before the database commit.
        assert connection.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 0
        assert connection.execute(
            "SELECT name FROM sqlite_master WHERE name='namespace_metadata'").fetchone() is None


def test_dry_run_does_not_touch_sqlite_sidecars(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    database = tmp_path / "storage.sqlite3"
    _fresh_database(database)
    shm = Path(str(database) + "-shm")
    shm.write_bytes(b"sentinel-shm")
    database_digest = hashlib.sha256(database.read_bytes()).hexdigest()
    shm_digest = hashlib.sha256(shm.read_bytes()).hexdigest()

    result = _run(home, database, project, "--dry-run")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "would initialize" in result.stdout
    assert hashlib.sha256(database.read_bytes()).hexdigest() == database_digest
    assert hashlib.sha256(shm.read_bytes()).hexdigest() == shm_digest
    assert not (home / "connections/local.json").exists()


def _checkpoint_between_copies(monkeypatch, database: Path, writer: sqlite3.Connection):
    """Checkpoint once after the main file copy, before the WAL copy."""
    real_copy = sqlite_snapshot._copy_file
    checkpoints = []

    def copying(source, target):
        real_copy(source, target)
        if Path(source) == database and not checkpoints:
            writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            checkpoints.append(True)

    monkeypatch.setattr(sqlite_snapshot, "_copy_file", copying)
    return checkpoints


def test_read_database_retries_a_checkpoint_during_the_copy(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    database = tmp_path / "storage.sqlite3"
    writer = _wal_instance_database(database, project)
    try:
        assert Path(str(database) + "-wal").stat().st_size > 0
        checkpoints = _checkpoint_between_copies(monkeypatch, database, writer)

        report = _module()._read_database(database)
    finally:
        writer.close()

    assert checkpoints == [True]
    assert report["state"] == "readable", report
    assert report["scope_mode"] == "instance"
    assert report["instance_id"] == "fixture-instance"
    assert report["projects"][0]["human_key"] == str(project)


def test_verify_install_scope_retries_a_checkpoint_during_the_copy(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    database = tmp_path / "storage.sqlite3"
    writer = _wal_instance_database(database, project)
    _write_instance_local_state(home, project)
    try:
        checkpoints = _checkpoint_between_copies(monkeypatch, database, writer)

        result = _module().verify_install_scope(home, database)
    finally:
        writer.close()

    assert checkpoints == [True]
    assert result == {"state": "instance", "checked": True}


@pytest.mark.parametrize("contents", [b"", b"not a sqlite database"])
def test_dry_run_rejects_an_unreadable_database_with_an_instance_profile(
        tmp_path, contents):
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    database = tmp_path / "storage.sqlite3"
    database.write_bytes(contents)
    (home / "connections").mkdir()
    (home / "connections/local.json").write_text(json.dumps({
        "kind": "orrery-mail-connection-v1",
        "scope_mode": "instance",
        "canonical_project_key": str(project),
        "legacy_project_keys": [],
        "expected_server_instance_id": "fixture-instance",
    }), encoding="utf-8")
    digest = hashlib.sha256(database.read_bytes()).hexdigest()

    result = _run(home, database, project, "--dry-run")

    assert result.returncode != 0
    assert "FRESH_SCOPE_DATABASE_UNREADABLE" in result.stderr
    assert hashlib.sha256(database.read_bytes()).hexdigest() == digest
    assert not (home / "protected-roots.json").exists()


@pytest.mark.parametrize("contents", [b"", b"not a sqlite database"])
def test_dry_run_keeps_project_scope_for_an_unreadable_database_without_a_profile(
        tmp_path, contents):
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    database = tmp_path / "storage.sqlite3"
    database.write_bytes(contents)

    result = _run(home, database, project, "--dry-run")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "keep project scope" in result.stdout
    assert not (home / "connections/local.json").exists()


def test_inspect_only_reports_initialize_for_an_empty_project_database(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    database = tmp_path / "storage.sqlite3"
    _fresh_database(database)
    digest = hashlib.sha256(database.read_bytes()).hexdigest()

    result = _run(home, database, project, "--inspect-only")

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "initialize"
    assert hashlib.sha256(database.read_bytes()).hexdigest() == digest
    assert not (home / "connections/local.json").exists()


@pytest.mark.parametrize("with_manifest", [False, True])
def test_dry_run_rejects_instance_id_mismatch_without_touching_the_database(
        tmp_path, with_manifest):
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    database = tmp_path / "storage.sqlite3"
    _fresh_database(database)
    assert _run(home, database, project).returncode == 0
    profile_path = home / "connections/local.json"
    profile = json.loads(profile_path.read_text(encoding="utf-8"))
    profile["expected_server_instance_id"] = "another-instance"
    profile_path.write_text(json.dumps(profile), encoding="utf-8")
    if with_manifest:
        (home / "install-state.json").write_text("{}\n", encoding="utf-8")
    shm = Path(str(database) + "-shm")
    shm.write_bytes(b"sentinel-shm")
    database_digest = hashlib.sha256(database.read_bytes()).hexdigest()
    shm_digest = hashlib.sha256(shm.read_bytes()).hexdigest()
    ledger = home / "protected-roots.json"
    ledger_digest = hashlib.sha256(ledger.read_bytes()).hexdigest()

    result = _run(home, database, project, "--dry-run")

    assert result.returncode != 0
    assert "FRESH_SCOPE" in result.stderr
    assert hashlib.sha256(database.read_bytes()).hexdigest() == database_digest
    assert hashlib.sha256(shm.read_bytes()).hexdigest() == shm_digest
    assert hashlib.sha256(ledger.read_bytes()).hexdigest() == ledger_digest


# ---------------------------------------------------------------------------
# End-to-end installer tests


def _git_head() -> str:
    result = subprocess.run(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
        text=True, capture_output=True, check=False)
    assert result.returncode == 0 and result.stdout.strip(), result.stderr
    return result.stdout.strip()


def _candidate(service_root: Path, source: str) -> Path:
    actual_bin = Path(sys.executable).parent
    venv = service_root / "candidates" / source / "venv"
    (venv / "bin").mkdir(parents=True)
    for name in MAIL_ENTRYPOINTS:
        assert (actual_bin / name).is_file(), name
        (venv / "bin" / name).symlink_to(actual_bin / name)
    origin = venv / ".orrery-venv-origin.json"
    origin.write_text(json.dumps({
        "kind": "orrery-mail-venv-origin-v1",
        "managed_checkout_build": True,
        "source_id": source,
        "package_source": str(ROOT / "packages/agentstack_mail"),
    }, sort_keys=True, separators=(",", ":")) + "\n", encoding="utf-8")
    origin.chmod(0o600)
    return venv


class Stack:
    def __init__(self, tmp_path: Path) -> None:
        # Some pytest/host combinations leave the per-test directory
        # group-writable; enforce privacy so the installer's trusted-tool
        # ancestor check accepts the fake bin on every host (macOS CI).
        tmp_path.chmod(0o700)
        self.home = tmp_path / "home"
        self.home.mkdir()
        self.fake_bin = _fake_linux_bin(tmp_path)
        # The fixture's tools must satisfy the same ownership/mode checks the
        # installer applies, regardless of the host's umask and Homebrew
        # permissions, so the recorded tmux is always the fake one below.
        self.fake_bin.chmod(0o700)
        self.tmux = self.fake_bin / "tmux"
        self.tmux.write_text(
            "#!/bin/sh\n"
            'echo "no server running on fixture-socket" >&2\n'
            "exit 1\n", encoding="utf-8")
        self.tmux.chmod(0o700)
        self.env = _base_env(tmp_path, self.home, self.fake_bin)
        # Keep the per-UID legacy tmux socket out of the host's default
        # directory: the plan must not depend on a real session list.
        self.tmux_tmpdir = tmp_path / "tmux"
        self.tmux_tmpdir.mkdir(mode=0o700)
        self.env["TMUX_TMPDIR"] = str(self.tmux_tmpdir)
        self.env["AGENTSTACK_SCOPE_TOOL_DIRS"] = os.pathsep.join(
            (str(self.fake_bin), "/usr/bin", "/bin"))
        self.env["AGENTSTACK_SCOPE_TMUX_ROOT"] = str(self.tmux_tmpdir)
        self.env["AGENTSTACK_SCOPE_TMUX_ROOT_ONLY"] = "1"
        self.service_root = self.home / ".agentstack" / "mail-service"
        self.state_root = tmp_path / "native-state"
        # Keep the env spelling for the scope comparison; the ledger records
        # the resolved physical path.
        self.project = Path(self.env["AGENTSTACK_PROJECT_KEY"])
        self.project_physical = self.project.resolve()
        self.extra = tmp_path / "extra"
        self.extra.mkdir()
        self.mail_port = _free_port()
        self.mail_url = f"http://127.0.0.1:{self.mail_port}/mcp"
        self.source = _git_head()
        _candidate(self.service_root, self.source)
        self.env.update({
            "AGENTSTACK_MAIL_STATE_ROOT": str(self.state_root),
            "AGENTSTACK_MAIL_SERVICE_ROOT": str(self.service_root),
            "AGENTSTACK_MAIL_CANDIDATE_ID": self.source,
            "AGENTSTACK_MCP_URL": self.mail_url,
            "AGENTSTACK_PORT": str(_free_port()),
            "AGENTSTACK_LABEL_PREFIX": f"org.agentstack.test.fresh-{self.mail_port}",
            "AGENTSTACK_EXTRA_PROTECTED_ROOTS": str(self.extra),
        })

    def install(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["/bin/bash", str(INSTALLER), "--assume-yes", *args],
            cwd=ROOT, env=self.env, text=True, capture_output=True,
            check=False, timeout=100)

    def connection(self) -> Path:
        return self.home / ".agentstack" / "connections" / "local.json"

    def ledger(self) -> Path:
        return self.home / ".agentstack" / "protected-roots.json"

    def manifest(self) -> Path:
        return self.home / ".agentstack" / "install-state.json"

    def generated_env(self) -> dict[str, str]:
        values: dict[str, str] = {}
        for line in (self.home / ".agentstack" / "env.sh").read_text(
                encoding="utf-8").splitlines():
            if line.startswith("export ") and "=" in line:
                key, raw = line.removeprefix("export ").split("=", 1)
                values[key] = shlex.split(raw, comments=True, posix=True)[0]
        return values

    def plan(self) -> subprocess.CompletedProcess[str]:
        stop_dashboard(self.home, label_prefix=self.env["AGENTSTACK_LABEL_PREFIX"],
                       launchd=False)
        return subprocess.run(
            [str(self.home / ".agentstack/bin/agentstack-scope-migrate"), "plan", "--json"],
            env=self.env, text=True, capture_output=True, check=False, timeout=60)

    def teardown(self) -> None:
        _stop_mail(self.home, self.state_root, self.mail_port)
        stop_dashboard(self.home, label_prefix=self.env["AGENTSTACK_LABEL_PREFIX"],
                       launchd=False)


def test_stack_provides_private_fixture_tools(tmp_path):
    stack = Stack(tmp_path)
    assert tmp_path.stat().st_mode & 0o777 == 0o700
    assert stack.fake_bin.stat().st_mode & 0o777 == 0o700
    assert stack.tmux.stat().st_mode & 0o777 == 0o700
    assert stack.tmux.read_text(encoding="utf-8").startswith("#!/bin/sh\n")
    assert stack.env["AGENTSTACK_SCOPE_TOOL_DIRS"].split(os.pathsep) == [
        str(stack.fake_bin), "/usr/bin", "/bin"]
    assert stack.env["AGENTSTACK_SCOPE_TMUX_ROOT"] == str(stack.tmux_tmpdir)
    assert stack.env["AGENTSTACK_SCOPE_TMUX_ROOT_ONLY"] == "1"


def test_dry_run_reports_initializing_a_stopped_empty_database(tmp_path):
    stack = Stack(tmp_path)
    try:
        # The state directory exists with an archive, but no install record and
        # no connection profile: this is the fresh-start path, not a resume.
        stack.state_root.mkdir()
        (stack.state_root / "archive").mkdir()
        _fresh_database(stack.state_root / "storage.sqlite3")
        install_dir = stack.home / ".agentstack"
        install_dir.mkdir(parents=True, exist_ok=True)
        (install_dir / "env.sh").write_text(
            "export AGENTSTACK_MAIL_STATE_ROOT="
            + shlex.quote(str(stack.state_root)) + "\n", encoding="utf-8")

        result = stack.install("--dry-run")

        assert result.returncode == 0, result.stdout + result.stderr
        assert "initialize empty ORRERY Mail state in instance scope" in result.stdout
        assert "start existing ORRERY Mail state" not in result.stdout
    finally:
        stack.teardown()


def test_dry_run_installer_rejects_an_instance_id_mismatch(tmp_path):
    stack = Stack(tmp_path)
    try:
        stack.state_root.mkdir()
        (stack.state_root / "archive").mkdir()
        database = stack.state_root / "storage.sqlite3"
        _fresh_database(database)
        install_dir = stack.home / ".agentstack"
        assert _run(install_dir, database, stack.project).returncode == 0
        (install_dir / "env.sh").write_text(
            "export AGENTSTACK_MAIL_STATE_ROOT="
            + shlex.quote(str(stack.state_root)) + "\n", encoding="utf-8")
        profile_path = install_dir / "connections" / "local.json"
        profile = json.loads(profile_path.read_text(encoding="utf-8"))
        profile["expected_server_instance_id"] = "another-instance"
        profile_path.write_text(json.dumps(profile), encoding="utf-8")
        shm = Path(str(database) + "-shm")
        shm.write_bytes(b"sentinel-shm")
        database_digest = hashlib.sha256(database.read_bytes()).hexdigest()
        shm_digest = hashlib.sha256(shm.read_bytes()).hexdigest()

        result = stack.install("--dry-run")

        assert result.returncode != 0
        assert "FRESH_SCOPE_INCONSISTENT_INSTANCE" in result.stderr
        assert hashlib.sha256(database.read_bytes()).hexdigest() == database_digest
        assert hashlib.sha256(shm.read_bytes()).hexdigest() == shm_digest
    finally:
        stack.teardown()


def test_dry_run_installer_rejects_an_unreadable_database_with_an_instance_profile(
        tmp_path):
    stack = Stack(tmp_path)
    try:
        stack.state_root.mkdir()
        (stack.state_root / "archive").mkdir()
        database = stack.state_root / "storage.sqlite3"
        database.write_bytes(b"not a sqlite database")
        install_dir = stack.home / ".agentstack"
        install_dir.mkdir(parents=True, exist_ok=True)
        (install_dir / "env.sh").write_text(
            "export AGENTSTACK_MAIL_STATE_ROOT="
            + shlex.quote(str(stack.state_root)) + "\n", encoding="utf-8")
        (install_dir / "connections").mkdir()
        (install_dir / "connections/local.json").write_text(json.dumps({
            "kind": "orrery-mail-connection-v1",
            "scope_mode": "instance",
            "canonical_project_key": str(stack.project),
            "legacy_project_keys": [],
            "expected_server_instance_id": "fixture-instance",
        }), encoding="utf-8")
        digest = hashlib.sha256(database.read_bytes()).hexdigest()

        result = stack.install("--dry-run")

        assert result.returncode != 0
        assert "FRESH_SCOPE_DATABASE_UNREADABLE" in result.stderr
        assert hashlib.sha256(database.read_bytes()).hexdigest() == digest
    finally:
        stack.teardown()


def _assert_instance_install(stack: Stack) -> dict:
    health = _wait_health(stack.mail_url)
    assert health["scope_mode"] == "instance"
    profile = json.loads(stack.connection().read_text(encoding="utf-8"))
    assert profile["kind"] == "orrery-mail-connection-v1"
    assert profile["scope_mode"] == "instance"
    assert profile["canonical_project_key"] == str(stack.project)
    assert profile["legacy_project_keys"] == []
    assert profile["expected_server_instance_id"] == health["server_instance_id"]
    assert stack.connection().stat().st_mode & 0o777 == 0o600
    ledger = json.loads(stack.ledger().read_text(encoding="utf-8"))
    assert ledger["schema_version"] == 1
    assert ledger["state"] == "active"
    assert {"path": str(stack.project_physical), "shared_id": None} in ledger["roots"]
    assert {"path": str(stack.extra.resolve()), "shared_id": None} in ledger["roots"]
    return health


def _roundtrip(stack: Stack) -> None:
    from agentstack_codex_app.agent_mail_client import AgentMailClient, HttpJsonRpcTransport

    client = AgentMailClient(HttpJsonRpcTransport(stack.mail_url))
    tokens = {name: secrets.token_hex(24) for name in ("BlueCurie", "GreenNoether")}
    for name, token in tokens.items():
        client.register_agent(
            project_key=str(stack.project), model="test", registration_token=token,
            agent_name=name)
    client.send_message(
        project_key=str(stack.project), agent_name="BlueCurie",
        registration_token=tokens["BlueCurie"], to=["GreenNoether"],
        subject="instance scope roundtrip", body_md="sent inside the single namespace")
    inbox = client.fetch_inbox(
        project_key=str(stack.project), agent_name="GreenNoether",
        registration_token=tokens["GreenNoether"])
    assert "instance scope roundtrip" in {item["subject"] for item in inbox}


def test_fresh_install_starts_in_instance_scope(tmp_path):
    stack = Stack(tmp_path)
    try:
        installed = stack.install()
        assert installed.returncode == 0, installed.stdout + installed.stderr
        assert "initialized instance scope" in installed.stdout
        _assert_instance_install(stack)
        manifest = json.loads(stack.manifest().read_text(encoding="utf-8"))
        recorded_tmux = manifest["resolved_tools"].get("tmux")
        assert recorded_tmux is not None
        assert Path(recorded_tmux).resolve() == stack.tmux.resolve()

        plan = stack.plan()
        assert plan.returncode == 0, plan.stdout + plan.stderr
        assert "{" in plan.stdout, plan.stdout + plan.stderr
        value = json.loads(plan.stdout[plan.stdout.index("{"):])
        assert value["result"] == "ready"
        assert value["database"]["namespace_plan"] == "already-instance"
        assert value["database"]["scope_mode"] == "instance"
        assert value["preflight_checks"]["result"] == "ready"
        assert value["preflight_checks"]["issues"] == []

        _roundtrip(stack)
    finally:
        stack.teardown()


def test_interrupted_install_resumes_missing_profile(tmp_path):
    stack = Stack(tmp_path)
    try:
        first = stack.install()
        assert first.returncode == 0, first.stdout + first.stderr
        _assert_instance_install(stack)
        _stop_mail(stack.home, stack.state_root, stack.mail_port)
        stack.manifest().unlink()
        stack.connection().unlink()

        resumed = stack.install()
        assert resumed.returncode == 0, resumed.stdout + resumed.stderr
        assert "resume the interrupted instance scope" in resumed.stdout
        _assert_instance_install(stack)
    finally:
        stack.teardown()


def test_interrupted_install_resumes_missing_ledger(tmp_path):
    stack = Stack(tmp_path)
    try:
        first = stack.install()
        assert first.returncode == 0, first.stdout + first.stderr
        _assert_instance_install(stack)
        _stop_mail(stack.home, stack.state_root, stack.mail_port)
        stack.manifest().unlink()
        stack.ledger().unlink()

        resumed = stack.install()
        assert resumed.returncode == 0, resumed.stdout + resumed.stderr
        assert "protected-roots.json" in resumed.stdout
        _assert_instance_install(stack)
    finally:
        stack.teardown()


def test_instance_database_with_data_and_no_profile_stops_the_installer(tmp_path):
    stack = Stack(tmp_path)
    try:
        first = stack.install()
        assert first.returncode == 0, first.stdout + first.stderr
        health = _assert_instance_install(stack)
        # A registered agent is data the installer must not bury under a new
        # project profile.
        from agentstack_codex_app.agent_mail_client import (
            AgentMailClient, HttpJsonRpcTransport,
        )
        AgentMailClient(HttpJsonRpcTransport(stack.mail_url)).register_agent(
            project_key=str(stack.project), model="test",
            registration_token=secrets.token_hex(24), agent_name="BlueCurie")
        assert health["scope_mode"] == "instance"
        _stop_mail(stack.home, stack.state_root, stack.mail_port)
        stack.manifest().unlink()
        stack.connection().unlink()

        refused = stack.install()
        assert refused.returncode != 0
        assert "FRESH_SCOPE_INCONSISTENT_INSTANCE" in refused.stderr
        assert not stack.connection().exists()
    finally:
        stack.teardown()
