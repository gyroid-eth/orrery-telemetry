"""Verify offline apply and recovery using only disposable legacy state."""

from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shlex
import socket
import sqlite3
import stat
import subprocess
import sys
from types import SimpleNamespace

import pytest

from bin.lib.instance_scope import read_scope
from scripts.lib import scope_migrate_apply as cutover
from test_scope_migrate_data import legacy_fixture
from test_scope_migrate_runner import query


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "bin/agentstack-scope-migrate"


def _json(path, data):
    path.write_text(json.dumps(data) + "\n")
    path.chmod(0o600)


def _exports(path, **settings):
    path.write_text("".join(f"export {key}={shlex.quote(str(value))}\n" for key, value in settings.items()))
    path.chmod(0o600)


def _files(root, *, skip_backup=False):
    return {path.relative_to(root): (stat.S_IMODE(path.stat().st_mode), path.read_bytes())
            for path in root.rglob("*") if path.is_file()
            and (not skip_backup or cutover.BACKUPS not in path.relative_to(root).parts)}


@pytest.fixture
def installation(tmp_path, monkeypatch, request):
    tmp_path = tmp_path.resolve()
    source, projects = legacy_fixture(SimpleNamespace(root=tmp_path), getattr(request, "param", None))
    with closing(sqlite3.connect(source.mail)) as db, db:
        db.execute("UPDATE file_reservations SET released_ts='2025-01-01T00:00:00Z'")
    home = tmp_path / "stack"
    user = tmp_path / "user"
    stubs = tmp_path / "commands"
    for path in (home / "connections", user, stubs):
        path.mkdir(parents=True, mode=0o700)
    for name, body in {"tmux": 'echo "no server running on fixture-socket" >&2; exit 1',
                       "systemctl": "exit 0", "launchctl": "exit 0"}.items():
        stub = stubs / name
        stub.write_text(f"#!/bin/sh\n{body}\n")
        stub.chmod(0o700)
    monkeypatch.setenv("HOME", str(user))
    monkeypatch.setenv("TMPDIR", str(user))
    monkeypatch.setenv("TMUX_TMPDIR", str(user))
    monkeypatch.setenv("AGENTSTACK_SCOPE_TMUX_ROOT", str(user))
    monkeypatch.setenv("AGENTSTACK_SCOPE_TMUX_ROOT_ONLY", "1")
    monkeypatch.setenv("AGENTSTACK_SCOPE_TOOL_DIRS", str(stubs))
    monkeypatch.setenv("PATH", str(stubs) + os.pathsep + os.environ["PATH"])
    manager = "launchd" if sys.platform == "darwin" else "systemd"
    monkeypatch.setenv("AGENTSTACK_SCOPE_SERVICE_MANAGER", manager)
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    monkeypatch.setenv("AGENTSTACK_PYTHON", sys.executable)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    url = f"http://127.0.0.1:{port}/mcp"
    signals = source.mail.parent / "offline-signals"
    service_env = source.mail.parent / "service.env"
    service_env.write_text(
        f"AGENTSTACK_MAIL_DATABASE_URL=sqlite+aiosqlite:///{source.mail}\n"
        f"AGENTSTACK_MAIL_STORAGE_ROOT={source.archive}\n"
        f"AGENTSTACK_MAIL_NOTIFICATIONS_SIGNALS_DIR={signals}\n"
        f"AGENTSTACK_MAIL_HTTP_HOST=127.0.0.1\nAGENTSTACK_MAIL_HTTP_PORT={port}\n"
    )
    service_env.chmod(0o600)
    deployment = source.mail.parent / "deployment.json"
    _json(deployment, dict(kind="orrery-mail-deployment-v1", source_id="fixture-build",
                           state_root=str(source.mail.parent), service_env=str(service_env), mcp_url=url))
    _exports(home / "env.sh", AGENTSTACK_PROJECT_KEY=projects[1],
             AGENTSTACK_MAIL_DB=source.mail, AGENTSTACK_MCP_URL=url)
    _json(home / "install-state.json", {
        "repo_root": str(ROOT), "agent_mail": {"deployment_identified": True,
            "service_env": str(service_env), "deployment_metadata": str(deployment)},
        "env": {"AGENTSTACK_PROJECT_KEY": projects[1]},
    })
    _json(home / "connections/local.json", {
        "kind": "orrery-mail-connection-v1", "mcp_url": url, "mail_env": str(service_env),
        "operator_field": "preserved",
    })

    bridge = home / "integrations/codex_app"
    bridge.mkdir(parents=True, mode=0o700)
    runtime = source.delivery.parent
    _exports(bridge / "env.sh", AGENTSTACK_PROJECT_KEY=projects[2],
             AGENTSTACK_MCP_URL=url, AGENTSTACK_CODEX_APP_DELIVERY_DB=source.delivery,
             AGENTSTACK_SIGNALS_DIR=signals)
    _json(bridge / "install-state.json", {
        "tool": "agentstack-codex-app", "install_dir": str(bridge), "runtime_dir": str(runtime),
        "project_key": projects[2], "agent_mail_url": url, "signals_dir": str(signals),
        "service": {"kind": "nohup", "pidfile": str(runtime / "bridge-supervisor.pid")},
    })
    return SimpleNamespace(home=home, source=source, projects=projects, root=tmp_path,
                           stubs=stubs, port=port, signals=signals, bridge=bridge)


def _run(install, action="apply", *args, canonical=True, home=None):
    selection = ["--canonical-project-id", "1"] if action == "apply" and canonical else []
    return subprocess.run([str(CLI), action, "--home", str(home or install.home), "--writers-stopped",
                           *selection, *map(str, args)], text=True, capture_output=True, timeout=25)


def _leave_wal(path):
    subprocess.run([sys.executable, "-c", """
import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.execute('PRAGMA journal_mode=WAL')
db.execute('PRAGMA wal_autocheckpoint=0')
db.execute("UPDATE messages SET subject='Committed WAL frame' WHERE id=101")
db.commit()
os._exit(0)
""", str(path)], check=True, timeout=10)
    assert Path(str(path) + "-wal").stat().st_size > 0
    assert Path(str(path) + "-shm").is_file()


def test_apply_backs_up_wal_and_activates_scope_then_is_a_byte_for_byte_noop(installation):
    target = installation
    _leave_wal(target.source.mail)
    before = _files(target.root)
    applied = _run(target)
    assert applied.returncode == 0, applied.stderr
    assert "CUTOVER_COMPLETE" in applied.stdout
    backup, = (target.home / cutover.BACKUPS).glob("run-*")
    assert stat.S_IMODE(backup.stat().st_mode) == 0o700
    manifest = json.loads((backup / "manifest.json").read_text())
    assert manifest["phase"] == "committed"
    assert {"mail.sqlite3-wal", "mail.sqlite3-shm", "delivery.sqlite3", "env.sh",
            "install-state.json", "local.json", "protected-roots.json"} <= manifest["files"].keys()
    for name, item in manifest["files"].items():
        if item["original"] is None:
            assert not (backup / name).exists()
            continue
        mode, payload = before[Path(item["path"]).relative_to(target.root)]
        assert item["original"] == {"mode": mode, "sha256": hashlib.sha256(payload).hexdigest()}
        assert (backup / name).read_bytes() == payload
        assert stat.S_IMODE((backup / name).stat().st_mode) == 0o600
    assert stat.S_IMODE((backup / "manifest.json").stat().st_mode) == 0o600
    scope = read_scope(target.home)
    assert scope.internal_keys == {*target.projects.values(), "one", "two"}
    assert scope.canonical_project_key == target.projects[1]
    assert query(target.source.mail, "SELECT value FROM namespace_metadata WHERE key='scope_mode'") == [("instance",)]
    assert query(target.source.mail, "SELECT subject FROM messages WHERE id=101") == [("Committed WAL frame",)]
    assert query(target.source.delivery, "SELECT DISTINCT project_key FROM codex_app_delivery_state") == [
        (target.projects[1],)]
    assert json.loads((target.home / "connections/local.json").read_text())["operator_field"] == "preserved"
    assert json.loads((target.home / "protected-roots.json").read_text())["roots"] == [
        {"path": target.projects[1], "shared_id": None}]
    migrated = _files(target.root)
    second = _run(target, canonical=False)
    assert second.returncode == 0, second.stderr
    assert second.stdout.strip() == "ALREADY_INSTANCE"
    assert _files(target.root) == migrated


def _without_delivery(target):
    target.source.delivery.unlink()
    state_path = target.bridge / "install-state.json"
    state = json.loads(state_path.read_text())
    state["service"] = {"kind": "disabled"}
    _json(state_path, state)


@pytest.mark.parametrize("stray_delivery", [False, True])
def test_apply_and_rollback_preserve_absent_bridge_delivery(installation, stray_delivery):
    target = installation
    _without_delivery(target)
    before = _files(target.root)
    applied = _run(target)
    assert applied.returncode == 0, applied.stderr
    assert "CUTOVER_COMPLETE" in applied.stdout
    assert not target.source.delivery.exists()
    backup, = (target.home / cutover.BACKUPS).glob("run-*")
    manifest = json.loads((backup / "manifest.json").read_text())
    assert manifest["files"]["delivery.sqlite3"] == {
        "path": str(target.source.delivery), "original": None, "candidate": None,
    }
    assert not (backup / "delivery.sqlite3").exists()
    assert read_scope(target.home).canonical_project_key == target.projects[1]
    if stray_delivery:
        target.source.delivery.write_bytes(b"created after cutover\n")
        target.source.delivery.chmod(0o600)
    rolled_back = _run(target, "rollback", "--backup", backup)
    assert rolled_back.returncode == 0, rolled_back.stderr
    assert "CUTOVER_ROLLED_BACK" in rolled_back.stdout
    assert not target.source.delivery.exists()
    assert _files(target.root, skip_backup=True) == before


def test_apply_and_rollback_preserve_present_bridge_delivery(installation):
    target = installation
    before = _files(target.root)
    applied = _run(target)
    assert applied.returncode == 0, applied.stderr
    assert "CUTOVER_COMPLETE" in applied.stdout
    backup, = (target.home / cutover.BACKUPS).glob("run-*")
    manifest = json.loads((backup / "manifest.json").read_text())
    delivery = manifest["files"]["delivery.sqlite3"]
    assert cutover._snapshot_record_valid(delivery["original"])
    assert cutover._snapshot_record_valid(delivery["candidate"])
    assert query(target.source.delivery, "SELECT DISTINCT project_key FROM codex_app_delivery_state") == [
        (target.projects[1],)]
    rolled_back = _run(target, "rollback", "--backup", backup)
    assert rolled_back.returncode == 0, rolled_back.stderr
    assert "CUTOVER_ROLLED_BACK" in rolled_back.stdout
    assert _files(target.root, skip_backup=True) == before


@pytest.mark.parametrize("blocker", ["pidfile", "identity", "enabled-launchd", "loaded-job"])
def test_disabled_bridge_with_conflicting_writer_evidence_blocks_before_backup(installation, blocker):
    target = installation
    _without_delivery(target)
    state_path = target.bridge / "install-state.json"
    state = json.loads(state_path.read_text())
    label = "org.example.bridge"
    state["launchd"] = {"enabled": blocker == "enabled-launchd", "label": label}
    _json(state_path, state)
    if blocker in {"pidfile", "identity"}:
        name = "bridge-supervisor.pid" + (".identity.json" if blocker == "identity" else "")
        receipt = target.source.delivery.parent / name
        receipt.write_text("unverified supervisor receipt\n")
    elif blocker == "loaded-job":
        if sys.platform == "darwin":
            stub, output = "launchctl", f"- 0 {label}"
        else:
            stub, output = "systemctl", f"{label} loaded active running Bridge"
        (target.stubs / stub).write_text(f"#!/bin/sh\nprintf '%s\\n' {shlex.quote(output)}\n")
    before = _files(target.root)
    result = _run(target)
    assert result.returncode == 2, result.stderr
    assert "WRITER_STATE_UNVERIFIED" in result.stderr or "ACTIVE_WRITER" in result.stderr
    assert not (target.home / cutover.BACKUPS).exists()
    assert _files(target.root) == before


@pytest.mark.parametrize("originally_absent", [False, True])
def test_rollback_rejects_delivery_candidate_inconsistent_with_original_absence(installation, originally_absent):
    target = installation
    if originally_absent:
        _without_delivery(target)
    applied = _run(target)
    assert applied.returncode == 0, applied.stderr
    backup, = (target.home / cutover.BACKUPS).glob("run-*")
    manifest_path = backup / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    files = manifest["files"]
    files["delivery.sqlite3"]["candidate"] = files["mail.sqlite3"]["candidate"] if originally_absent else None
    _json(manifest_path, manifest)
    before = _files(target.root)
    result = _run(target, "rollback", "--backup", backup)
    assert result.returncode == 2 and "CUTOVER_MANIFEST_INVALID" in result.stderr
    assert _files(target.root) == before


@pytest.mark.parametrize("interrupted", [False, True])
def test_recovery_removes_delivery_created_during_absent_bridge_cutover(installation, monkeypatch, interrupted):
    target = installation
    _without_delivery(target)
    before = _files(target.root)
    write = cutover._write

    def fail_publish(path, **kwargs):
        if path == target.home / "connections/local.json":
            target.source.delivery.write_bytes(b"created during cutover\n")
            target.source.delivery.chmod(0o600)
            if interrupted:
                raise SystemExit(99)
            raise OSError("injected publish failure")
        return write(path, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(cutover, "_write", fail_publish)
        with pytest.raises(SystemExit if interrupted else cutover.CutoverError,
                           match="99" if interrupted else "CUTOVER_ROLLED_BACK"):
            cutover.apply(target.home, canonical_id=1)
    backup, = (target.home / cutover.BACKUPS).glob("run-*")
    if interrupted:
        rolled_back = _run(target, "rollback", "--backup", backup)
        assert rolled_back.returncode == 0, rolled_back.stderr
        assert "CUTOVER_ROLLED_BACK" in rolled_back.stdout
    assert json.loads((backup / "manifest.json").read_text())["phase"] == "rolled-back"
    assert not target.source.delivery.exists()
    assert _files(target.root, skip_backup=True) == before


@pytest.mark.parametrize("installation", ["AGENT_NAME_COLLISION"], indirect=True)
def test_collision_blocks_before_any_write(installation):
    before = _files(installation.root)
    result = _run(installation)
    assert result.returncode == 2
    assert "PLAN_BLOCKED (AGENT_NAME_COLLISION)" in result.stderr
    assert not (installation.home / cutover.BACKUPS).exists()
    assert _files(installation.root) == before


@pytest.mark.parametrize("ancestor", [False, True])
def test_cli_refuses_symlinked_home_before_backup(installation, ancestor):
    target = installation
    alias = target.root / "alias"
    alias.symlink_to(target.home.parent if ancestor else target.home, target_is_directory=True)
    home = alias / target.home.name if ancestor else alias
    before = _files(target.root)
    result = _run(target, home=home)
    assert result.returncode == 2 and "CUTOVER_PATH_NOT_PHYSICAL" in result.stderr
    assert not (target.home / cutover.BACKUPS).exists()
    assert _files(target.root) == before


@pytest.mark.parametrize("kind", ["hardlink", "symlink", "symlink-parent"])
def test_apply_validates_all_paths_before_any_sqlite_snapshot(installation, monkeypatch, kind):
    target = installation
    descriptor = target.home / "connections/local.json"
    copy = target.root / "descriptor"
    if kind == "hardlink":
        copy.hardlink_to(descriptor)
    elif kind == "symlink":
        descriptor.rename(copy)
        descriptor.symlink_to(copy)
    else:
        descriptor.parent.rename(copy)
        descriptor.parent.symlink_to(copy, target_is_directory=True)

    def unexpected_snapshot(*_args):
        pytest.fail("SQLite snapshot opened before validating the target files")

    monkeypatch.setattr(cutover.preflight, "_open_read_snapshot", unexpected_snapshot)
    before = _files(target.root)
    with pytest.raises(cutover.CutoverError, match="CUTOVER_(FILE_UNSAFE|PATH_NOT_PHYSICAL)"):
        cutover.apply(target.home, canonical_id=1)
    assert not (target.home / cutover.BACKUPS).exists()
    assert _files(target.root) == before


@pytest.mark.parametrize("blocker", ["active-reservation", "listener", "timer", "sqlite-writer", "pending-signal"])
def test_apply_blocks_writers_and_active_leases_before_backup(installation, blocker):
    target = installation
    with closing(socket.socket()) as listener:
        if blocker == "active-reservation":
            with closing(sqlite3.connect(target.source.mail)) as db, db:
                db.execute("UPDATE file_reservations SET released_ts=NULL,expires_ts='2199-01-01T00:00:00Z'")
            reason = "ACTIVE_RESERVATIONS"
        elif blocker == "listener":
            listener.bind(("127.0.0.1", target.port))
            listener.listen()
            reason = "ACTIVE_WRITER"
        elif blocker == "timer":
            if sys.platform == "darwin":
                (target.stubs / "launchctl").write_text(
                    "#!/bin/sh\nprintf '%s\\n' '- 0 org.agentstack.mail-autostart'\n")
            else:
                (target.stubs / "systemctl").write_text(
                    "#!/bin/sh\necho org.agentstack.mail.timer loaded active waiting\n")
            reason = "ACTIVE_WRITER"
        elif blocker == "pending-signal":
            target.signals.mkdir()
            (target.signals / "notice.signal").write_text("{}")
            reason = "CUTOVER_SIGNALS_PENDING"
        else:
            reason = "CUTOVER_SQLITE_BUSY_OR_UNVERIFIED"

        before = _files(target.root)
        with closing(sqlite3.connect(target.source.mail)) as writer:
            if blocker == "sqlite-writer":
                writer.execute("BEGIN IMMEDIATE")
            result = _run(target)
            assert result.returncode == 2, result.stderr
            assert reason in result.stderr
            assert not (target.home / cutover.BACKUPS).exists()
        assert _files(target.root) == before


@pytest.mark.parametrize("boundary", ["database", "settings", "verification"])
def test_failure_restores_exact_originals_and_can_be_retried(installation, monkeypatch, boundary):
    target = installation
    _leave_wal(target.source.mail)
    if boundary == "settings":
        _json(target.home / "protected-roots.json", {"schema_version": 1, "state": "active", "roots": []})
    before = _files(target.root)
    write, verify = cutover._write, cutover._verify_scope
    expected = {"database": target.source.delivery, "settings": target.home / "protected-roots.json"}

    def fail_write(path, **kwargs):
        if path == expected.get(boundary) and "working-" in str(kwargs.get("source")):
            raise OSError("injected publish failure")
        return write(path, **kwargs)

    def fail_verify(home, *args, **kwargs):
        if home == target.home and boundary == "verification":
            raise cutover.CutoverError("INJECTED_VERIFICATION_FAILURE")
        return verify(home, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(cutover, "_write", fail_write)
        patch.setattr(cutover, "_verify_scope", fail_verify)
        with pytest.raises(cutover.CutoverError, match="CUTOVER_ROLLED_BACK"):
            cutover.apply(target.home, canonical_id=1)
    backup, = (target.home / cutover.BACKUPS).glob("run-*")
    assert json.loads((backup / "manifest.json").read_text())["phase"] == "rolled-back"
    assert _files(target.root, skip_backup=True) == before
    result = _run(target)
    assert result.returncode == 0, result.stderr


def test_interrupted_publication_can_be_rolled_back(installation, monkeypatch):
    target = installation
    before = _files(target.root)
    write = cutover._write

    def interrupt(path, **kwargs):
        if path == target.home / "connections/local.json":
            kwargs["pending"].write_bytes(b"partial write")
            raise SystemExit(99)
        return write(path, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(cutover, "_write", interrupt)
        with pytest.raises(SystemExit, match="99"):
            cutover.apply(target.home, canonical_id=1)
    backup, = (target.home / cutover.BACKUPS).glob("run-*")
    result = _run(target)
    assert result.returncode == 2
    assert "CUTOVER_RECOVERY_REQUIRED" in result.stderr

    result = _run(target, "rollback", "--backup", backup)
    assert result.returncode == 0, result.stderr
    assert _files(target.root, skip_backup=True) == before


def _check_sqlite_writers_blocked(paths):
    result = subprocess.run([sys.executable, "-c", """
from contextlib import closing
import sqlite3
import sys

for path in sys.argv[1:]:
    with closing(sqlite3.connect(path, timeout=0)) as db:
        try:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE competing_writer (value TEXT)")
            db.commit()
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode & 255 != sqlite3.SQLITE_BUSY:
                raise
        else:
            raise SystemExit("SQLite writer committed during the cutover")
""", *map(str, paths)], text=True, capture_output=True, timeout=10)
    assert result.returncode == 0, result.stdout + result.stderr


def test_sqlite_writers_are_blocked_across_apply_verification_and_rollback(installation, monkeypatch):
    target = installation
    _leave_wal(target.source.mail)
    paths = (target.source.mail, target.source.delivery)
    before = _files(target.root)
    at_boundaries = []
    replace, verify, phase = os.replace, cutover._verify_scope, cutover._phase

    def check_after_replace(source, path, *args, **kwargs):
        replace(source, path, *args, **kwargs)
        if path in (*paths, target.home / "connections/local.json"):
            at_boundaries.append(path)
            _check_sqlite_writers_blocked(paths)

    def check_during_verification(home, *args, **kwargs):
        if home == target.home:
            _check_sqlite_writers_blocked(paths)
        verify(home, *args, **kwargs)
        if home == target.home:
            at_boundaries.append("verified")
            _check_sqlite_writers_blocked(paths)

    def check_after_phase(backup, record, state):
        phase(backup, record, state)
        if state in ("committed", "rolled-back"):
            at_boundaries.append(state)
            _check_sqlite_writers_blocked(paths)

    monkeypatch.setattr(cutover.os, "replace", check_after_replace)
    monkeypatch.setattr(cutover, "_verify_scope", check_during_verification)
    monkeypatch.setattr(cutover, "_phase", check_after_phase)
    assert cutover.apply(target.home, canonical_id=1).startswith("CUTOVER_COMPLETE")
    descriptor = target.home / "connections/local.json"
    assert at_boundaries == [*paths, descriptor, "verified", "committed"]

    backup, = (target.home / cutover.BACKUPS).glob("run-*")
    assert cutover.rollback(target.home, backup) == "CUTOVER_ROLLED_BACK"
    assert at_boundaries[5:] == [target.source.delivery, target.source.mail, descriptor, "rolled-back"]
    assert _files(target.root, skip_backup=True) == before


@pytest.mark.parametrize("damage", [
    "missing-descriptor", "missing-present-ledger", "missing-shm-entry", "missing-bridge-group",
    "wrong-destination", "wrong-hash",
])
def test_rollback_verifies_complete_backup_inventory_before_writing(installation, damage):
    target = installation
    _json(target.home / "protected-roots.json", {"schema_version": 1, "state": "active", "roots": []})
    result = _run(target)
    assert result.returncode == 0, result.stderr
    backup, = (target.home / cutover.BACKUPS).glob("run-*")
    manifest_path = backup / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    files = manifest["files"]
    if damage == "missing-descriptor":
        del files["local.json"]
    elif damage == "missing-present-ledger":
        del files["protected-roots.json"]
    elif damage == "missing-shm-entry":
        del files["mail.sqlite3-shm"]
    elif damage == "missing-bridge-group":
        for name in cutover.BRIDGE_FILES:
            del files[name]
    elif damage == "wrong-destination":
        files["local.json"]["path"] = str(target.home / "connections/unrelated.json")
    else:
        files["local.json"]["original"]["sha256"] = "0" * 64
    _json(manifest_path, manifest)

    before = _files(target.root)
    result = _run(target, "rollback", "--backup", backup)
    assert result.returncode == 2
    assert ("CUTOVER_BACKUP_HASH_MISMATCH" if damage == "wrong-hash"
            else "CUTOVER_MANIFEST_INVALID") in result.stderr
    assert _files(target.root) == before
    assert read_scope(target.home) is not None


def test_rollback_refuses_signals_added_since_apply(installation):
    target = installation
    result = _run(target)
    assert result.returncode == 0, result.stderr
    backup, = (target.home / cutover.BACKUPS).glob("run-*")
    signal = target.signals / "projects/one/agents/Alpha/194.signal"
    signal.parent.mkdir(parents=True)
    signal.write_text("{}")
    before = _files(target.root)
    result = _run(target, "rollback", "--backup", backup)
    assert result.returncode == 2 and "CUTOVER_SIGNALS_PENDING" in result.stderr
    assert _files(target.root) == before


@pytest.mark.parametrize("database", ["mail", "delivery"])
def test_rollback_refuses_modified_database_and_preserves_writes(installation, database):
    target = installation
    result = _run(target)
    assert result.returncode == 0, result.stderr
    backup, = (target.home / cutover.BACKUPS).glob("run-*")
    with closing(sqlite3.connect(getattr(target.source, database))) as db, db:
        if database == "mail":
            db.execute("UPDATE messages SET subject='New write after cutover' WHERE id=101")
        else:
            db.execute("UPDATE codex_app_delivery_state SET message_id=999 WHERE message_id=101")
            assert db.total_changes > 0
    before = _files(target.root)
    result = _run(target, "rollback", "--backup", backup)
    assert result.returncode == 2 and "CUTOVER_SOURCE_CHANGED" in result.stderr
    assert _files(target.root) == before


def test_apply_without_bridge_preserves_unselected_delivery_files(installation):
    target = installation
    target.bridge.rename(target.root / "archived-bridge")
    delivery = target.source.delivery.read_bytes()
    result = _run(target)
    assert result.returncode == 0, result.stderr
    assert target.source.delivery.read_bytes() == delivery
    assert read_scope(target.home).canonical_project_key == target.projects[1]


def test_rehearse_stages_copies_and_applies_running_safe_checks(installation):
    target = installation
    before = _files(target.root, skip_backup=True)
    assert cutover.rehearse(target.home, canonical_id=1) == "CUTOVER_REHEARSED"
    assert _files(target.root, skip_backup=True) == before
    assert not (target.home / cutover.BACKUPS).exists()

    target.signals.mkdir(mode=0o700, exist_ok=True)
    (target.signals / "pending").write_text("x", encoding="utf-8")
    with pytest.raises(cutover.CutoverError, match="CUTOVER_SIGNALS_PENDING"):
        cutover.rehearse(target.home, canonical_id=1)
    (target.signals / "pending").unlink()

    with closing(sqlite3.connect(target.source.mail)) as db, db:
        db.execute("UPDATE file_reservations SET released_ts=NULL, expires_ts='2099-01-01T00:00:00Z' WHERE id=1")
    with pytest.raises(cutover.CutoverError, match="ACTIVE_RESERVATIONS"):
        cutover.rehearse(target.home, canonical_id=1)
