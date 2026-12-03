"""PR5b candidate verification at the directory rename, with synthetic sources."""

import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys

import pytest

from agentstack_mail.namespace_state_io import tree_manifest
from bin.lib import scope_migrate_runner as migration
from bin.lib.scope_migrate_supervised import SupervisedWriter, WriterRecoveryError
from test_scope_migrate_data import AS_OF, ROOT, bytes_of, legacy_fixture, stopped_backup
from test_scope_migrate_runner import query, synthetic_plan
from test_scope_migrate_service import prepare_old_signals


def run_until_rename(root, boundary):
    runner = migration._IsolatedBackupRunner(root)
    source, _ = legacy_fixture(runner)
    prepare_old_signals(source)
    pair = stopped_backup(runner, source)
    rename = Path.rename

    def interrupt(staged, destination):
        if destination == root / "migrated":
            if boundary == "after":
                rename(staged, destination)
            os.kill(os.getpid(), signal.SIGKILL)
        return rename(staged, destination)

    Path.rename = interrupt
    runner.migrate_backup(pair, as_of=AS_OF, canonical_project_id=2, archive=source.archive, signals=source.signals)
    raise AssertionError("The coordinator reached beyond the chosen boundary")


@pytest.mark.parametrize(("boundary", "status"), [("before", "incomplete"), ("after", "verified")])
def test_candidate_verification_survives_sigkill_at_rename(boundary, status):
    with migration.isolated_backup_runner() as runner:
        child = subprocess.run([
            sys.executable, "-c",
            "import sys; from pathlib import Path; from test_scope_migrate_candidate import run_until_rename; "
            "run_until_rename(Path(sys.argv[1]), sys.argv[2])",
            str(runner.root), boundary,
        ], cwd=ROOT, env={**os.environ, "PYTHONPATH": f"{ROOT}:{ROOT / 'tests'}"}, timeout=25)
        assert child.returncode == -signal.SIGKILL

        resumed = migration._IsolatedBackupRunner(runner.root)
        assert resumed.candidate_status() == status
        state = json.loads((runner.root / migration.CANDIDATE_RECORD).read_bytes())
        record = state["candidate"]
        staged = runner.root / record["staged"]
        migrated = runner.root / "migrated"
        assert migrated.exists() is (boundary == "after")
        assert staged.exists() is (boundary == "before")
        candidate = migrated if migrated.exists() else staged
        assert query(runner.root / "state/mail.sqlite3", "SELECT id FROM projects ORDER BY id") == [(1,), (2,)]
        assert query(candidate / "mail.sqlite3", "SELECT id FROM projects") == [(2,)]
        assert record["attachment_sha256"]["projects/one/attachments/proof.txt"]
        assert record["artifacts"]["signals"] == tree_manifest(candidate / "signals")
        assert record["artifacts"]["signals"]
        assert set(record["artifacts"]["signal_directories"]) == {
            ".", "projects", "projects/two", "projects/two/agents", "projects/two/agents/Beta",
        }
        for name, expected in record["artifacts"]["database_sha256"].items():
            assert migration._sha256(candidate / name) == expected


@pytest.mark.parametrize("change", [
    "mail", "delivery", "attachment", "signal", "extra-signal", "sidecar",
    "new-directory", "both-locations", "missing-pair", "missing-record", "invalid-record",
])
def test_candidate_verification_refuses_changed_or_conflicting_evidence(change):
    with migration.isolated_backup_runner() as runner:
        assert runner.candidate_status() == "incomplete"
        source, _ = legacy_fixture(runner)
        prepare_old_signals(source)
        pair = stopped_backup(runner, source)
        original = bytes_of(source)
        before_signals = tree_manifest(source.signals)
        result = runner.migrate_backup(pair, as_of=AS_OF, canonical_project_id=2,
                                       archive=source.archive, signals=source.signals)
        assert bytes_of(source) == original and tree_manifest(source.signals) == before_signals
        # An archive file without a legacy reference is outside the candidate receipt.
        (source.archive / "unreferenced").write_text("new unrelated file")
        assert runner.candidate_status() == "verified"
        record_file = runner.root / migration.CANDIDATE_RECORD
        published = result.mail.parent
        if change == "mail":
            result.mail.write_bytes(result.mail.read_bytes() + b"changed")
        elif change == "delivery":
            result.delivery.write_bytes(result.delivery.read_bytes() + b"changed")
        elif change == "attachment":
            (source.archive / "projects/one/attachments/proof.txt").write_text("changed")
        elif change == "signal":
            next(result.signals.rglob("*.signal")).unlink()
        elif change == "extra-signal":
            (result.signals / "unexpected.signal").write_text("{}")
        elif change == "sidecar":
            result.mail.with_name(result.mail.name + "-wal").touch()
        elif change == "new-directory":
            saved = published.rename(runner.root / "saved")
            shutil.copytree(saved, published)
        elif change == "both-locations":
            staged = runner.root / json.loads(record_file.read_bytes())["candidate"]["staged"]
            staged.mkdir(parents=True)
        elif change == "missing-pair":
            shutil.rmtree(published)
        elif change == "missing-record":
            record_file.unlink()
        else:
            record_file.write_text('{"schema_version":1,"schema_version":1}')
        assert migration._IsolatedBackupRunner(runner.root).candidate_status() == "ambiguous"


@pytest.mark.parametrize("corrupt_delivery", [False, True], ids=["valid", "corrupt-delivery"])
def test_file_only_candidate_manifest_without_signal_leases(corrupt_delivery):
    with migration.isolated_backup_runner() as runner:
        source, _ = legacy_fixture(runner)
        prepare_old_signals(source)
        pair = stopped_backup(runner, source)
        result = runner.migrate_backup(pair, as_of=AS_OF, canonical_project_id=2,
                                       archive=source.archive, signals=source.signals)
        state = runner._standalone_candidate_record()
        record = state["candidate"]
        del record["artifacts"]["signal_directories"]
        migration.atomic_json(runner.root / migration.CANDIDATE_RECORD, state)
        if corrupt_delivery:
            result.delivery.write_bytes(b"invalid SQLite payload")
            assert runner.candidate_status() == "ambiguous"
            return
        assert runner.candidate_status() == "verified"
        active = runner._stage_cutover(record)
        assert tree_manifest(active.signals) == tree_manifest(result.signals)


def test_incomplete_rename_can_retry_from_the_same_verified_backup(monkeypatch):
    with migration.isolated_backup_runner() as runner:
        source, _ = legacy_fixture(runner)
        backup = stopped_backup(runner, source)
        before = bytes_of(backup)
        rename = Path.rename

        def fail_rename(staged, destination):
            if destination == runner.root / "migrated":
                raise OSError("fixture rename failed")
            return rename(staged, destination)

        options = dict(as_of=AS_OF, canonical_project_id=2, archive=source.archive)
        with monkeypatch.context() as injection:
            injection.setattr(Path, "rename", fail_rename)
            with pytest.raises(OSError, match="fixture rename failed"):
                runner.migrate_backup(backup, **options)
        assert runner.candidate_status() == "incomplete"
        runner.migrate_backup(backup, **options)
        assert runner.candidate_status() == "verified"
        assert bytes_of(backup) == before


@pytest.mark.parametrize(("boundary", "change"), [
    ("backed_up", None), ("before", None), ("after", None),
    ("before", "candidate"), ("after", "candidate"), ("after", "source"),
    ("after", "authority"), ("before", "unproven"), ("after", "before-restore"),
])
def test_interrupted_candidate_recovery_requires_artifacts_and_launch_proof(monkeypatch, boundary, change):
    with migration.isolated_backup_runner() as runner:
        source, _ = legacy_fixture(runner)
        prepare_old_signals(source)
        original_sources = bytes_of(source), tree_manifest(source.signals)
        names = migration.STOP_ORDER
        mail, bridge = migration.MAIL_WRITER, migration.DELIVERY_WRITER
        pids = dict(zip(names, (1001, 1002), strict=True))
        pidfiles = {name: runner.root / f"{name}.pid" for name in names}
        starts = dict.fromkeys(names, "fixture")
        restarted = []
        journal = runner.root / "writer-attempt-1.json"

        def set_pid(name, pid):
            pids[name] = pid
            if pid is None:
                pidfiles[name].unlink()
            else:
                pidfiles[name].write_text(str(pid))

        for name in names:
            set_pid(name, pids[name])
        monkeypatch.setattr(migration, "process_identity", lambda pid: None)

        def bind(target, *, interrupt_mail=False):
            for name in names:
                def start(name=name):
                    restarted.append(name)
                    pid = 2000 + len(restarted)
                    set_pid(name, pid)
                    if interrupt_mail and name == mail and change == "unproven":
                        return None
                    return pid

                def health(name=name):
                    if interrupt_mail and name == mail and restarted == [mail]:
                        raise InterruptedError("interrupted after Mail launch proof")

                target.register_supervised_writer(name, SupervisedWriter(
                    lambda name=name: pids[name], health, lambda name=name: set_pid(name, None), start,
                ))
            monkeypatch.setattr(target, "_supervised_authority", lambda name: ({"pid": pids[name]}, starts[name]))
            monkeypatch.setattr(target, "_launch_binding", lambda name: {"pidfile": str(pidfiles[name])})

        bind(runner, interrupt_mail=True)
        plan = synthetic_plan(source.mail)
        for row in plan["writers"]:
            row["authority"] = {"pid": pids[row["id"]]}
        preflight = runner.prepare(lambda: plan, source.mail, source.delivery)
        rename = Path.rename
        published_record = None

        def interrupt(staged, destination):
            nonlocal published_record
            if destination == runner.root / "migrated":
                record = json.loads(journal.read_bytes())
                assert record["phase"] == "publishing"
                published_record = record["candidate"]
                if boundary == "before":
                    raise InterruptedError("fixture interrupted before candidate rename")
                if change == "before-restore":
                    moved = rename(staged, destination)
                    (destination / "delivery.sqlite3").unlink()
                    return moved
            return rename(staged, destination)

        with monkeypatch.context() as injection:
            injection.setattr(Path, "rename", interrupt)
            with pytest.raises(WriterRecoveryError), runner.supervised_attempt(preflight) as pair:
                backup_bytes = bytes_of(pair)
                if boundary != "backed_up":
                    runner.migrate_backup(pair, as_of=AS_OF, canonical_project_id=2,
                                          archive=source.archive, signals=source.signals)
        checkpoint = journal.read_bytes()
        recorded = json.loads(checkpoint)
        assert recorded.get("candidate") == published_record
        resumed = migration._IsolatedBackupRunner(runner.root)
        bind(resumed)

        if change == "before-restore":
            assert not restarted and recorded["phase"] == "publishing"
            assert resumed.candidate_status() == "ambiguous"
            with pytest.raises(migration.BackupError, match="ambiguous candidate"):
                resumed.recover_supervised_attempt()
            assert journal.read_bytes() == checkpoint
        else:
            initial = "backed_up" if boundary == "backed_up" else "publishing"
            expected = "verified" if boundary == "after" else "incomplete"
            assert resumed.candidate_status() == expected
            assert recorded["phase"] == "prepublish_restoring" and recorded["interrupted_phase"] == initial
            assert restarted == [mail] and pids[bridge] is None
            mail_pid = pids[mail]
            proof = recorded["writers"][mail]
            assert proof["restart_requested"]
            if change == "unproven":
                assert "restored_pid" not in proof and "restored_authority" not in proof
            else:
                assert proof["restored_pid"] == mail_pid and proof["restored_authority"]

            old_delivery = None
            reason = None
            if change == "source":
                old_delivery = source.delivery.rename(source.delivery.with_suffix(".original"))
                shutil.copyfile(old_delivery, source.delivery)
                reason = "source identity changed"
            elif change == "candidate":
                directory = (runner.root / "migrated" if boundary == "after"
                             else runner.root / published_record["staged"])
                next((directory / "signals").rglob("*.signal")).unlink()
                assert resumed.candidate_status() == "ambiguous"
                reason = "ambiguous candidate"
            elif change in {"authority", "unproven"}:
                if change == "authority":
                    starts[mail] = "foreign generation at the same PID"
                reason = "stopped or unchanged: mail-server"

            try:
                if reason:
                    with pytest.raises(migration.BackupError, match=reason):
                        resumed.recover_supervised_attempt()
                    assert restarted == [mail] and pids[bridge] is None
                    assert journal.read_bytes() == checkpoint
                else:
                    assert resumed.recover_supervised_attempt()
                    assert restarted == [mail, bridge]
                    assert not resumed.recover_supervised_attempt()
                    final = json.loads(journal.read_bytes())
                    assert final["phase"] == "restored" and final["interrupted_phase"] == initial
                    assert final.get("candidate") == published_record
                    assert resumed.candidate_status() == expected
                assert pids[mail] == mail_pid
            finally:
                if old_delivery is not None:
                    old_delivery.replace(source.delivery)
        assert bytes_of(pair) == backup_bytes
        assert (bytes_of(source), tree_manifest(source.signals)) == original_sources
