"""Rehearse the in-place candidate against the installed Mail and wake contracts."""

from contextlib import closing, contextmanager
from hashlib import sha256
import json
from pathlib import Path
import re
import shlex
import socket
import sqlite3
import subprocess
import sys
import time
from uuid import uuid4

from PIL import Image
import pytest

from agentstack_mail.enrollment_cli import _pending_path, _request, _write_exclusive
from agentstack_mail.namespace_state_io import StateMigrationError, tree_manifest
from bin.lib.scope_migrate_runner import isolated_backup_runner
from test_reservation_conflict_http import call, clean_env
from test_scope_migrate_data import AS_OF, ROOT, bytes_of, legacy_fixture, stopped_backup


@contextmanager
def mail_listener(root, mail, archive, signals, phase, *, control=None):
    home = root / phase
    home.mkdir(mode=0o700)
    control = control or root / f"{phase}.sock"
    log_path = home / "mail.log"
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = clean_env()
    env.update(
        HOME=str(home),
        PYTHONPATH=str(ROOT / "packages/agentstack_mail/src"),
        GIT_CONFIG_GLOBAL=str(home / "absent-gitconfig"),
        GIT_CONFIG_NOSYSTEM="1",
        AGENTSTACK_MAIL_ENV_FILE=str(home / "absent.env"),
        AGENTSTACK_MAIL_DATABASE_URL=f"sqlite+aiosqlite:///{mail}",
        AGENTSTACK_MAIL_STORAGE_ROOT=str(archive),
        AGENTSTACK_MAIL_NOTIFICATIONS_ENABLED="true",
        AGENTSTACK_MAIL_NOTIFICATIONS_SIGNALS_DIR=str(signals),
        AGENTSTACK_MAIL_NOTIFICATIONS_INCLUDE_METADATA="true",
        AGENTSTACK_MAIL_SIGNAL_CLEAR_GRACE_SECONDS="0",
        AGENTSTACK_MAIL_MANAGEMENT_SOCKET=str(control),
        AGENTSTACK_MAIL_AGENT_NAME_ENFORCEMENT_MODE="passthrough",
        AGENTSTACK_MAIL_ALLOW_ABSOLUTE_ATTACHMENT_PATHS="true",
        AGENTSTACK_MAIL_INLINE_IMAGE_MAX_BYTES="1",
        AGENTSTACK_MAIL_KEEP_ORIGINAL_IMAGES="true",
        AGENTSTACK_MAIL_TOOLS_LOG_ENABLED="false",
        AGENTSTACK_MAIL_LOG_RICH_ENABLED="false",
        AGENTSTACK_MAIL_LLM_ENABLED="false",
    )
    with log_path.open("wb") as log:
        child = subprocess.Popen(
            [sys.executable, "-m", "agentstack_mail.cli", "--host", "127.0.0.1", "--port", str(port)],
            cwd=home, env=env, stdout=log, stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + 25
            while True:
                output = log_path.read_text()
                match = re.search(r"Uvicorn running on http://127\.0\.0\.1:(\d+)", output)
                if match and control.is_socket():
                    assert int(match.group(1)) == port
                    yield {"url": f"http://127.0.0.1:{port}/mcp"}
                    break
                assert child.poll() is None and time.monotonic() < deadline, output
                time.sleep(0.05)
        finally:
            if child.poll() is None:
                child.terminate()
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=3)


def prepare_old_signals(source):
    agents = source.signals / "projects/two/agents"
    old = agents / "Alpha"
    target = agents / "Beta"
    old.rename(target)
    current = target / "103.signal"
    payload = json.loads(current.read_text())
    current.write_text(json.dumps(dict(payload, agent="Beta")))
    (agents / "Beta.signal").write_text(json.dumps(dict(
        payload, agent="Beta", message={"id": 105, "from": "Alpha", "subject": "legacy signal"},
    )))
    marker = source.signals / "projects/one/agents/Alpha.signal"
    marker.parent.mkdir(parents=True)
    marker.write_text(json.dumps({"project": "one", "agent": "Alpha", "timestamp": payload["timestamp"]}))


def send(service, project, subject, **attachments):
    result = call(service, "send_message", project_key=project, sender_name="Alpha",
                  to=["NotifyPeer"], subject=subject, body_md="Synthetic rehearsal.", **attachments)
    return result["deliveries"][0]["payload"]


def test_distributed_enrollment_keeps_legacy_project_binding_after_working_copy_migration():
    with isolated_backup_runner() as runner:
        source, keys = legacy_fixture(runner)
        instance = str(uuid4())
        with closing(sqlite3.connect(source.mail)) as db, db:
            db.execute("UPDATE mail_instances SET instance_id=?", (instance,))
            db.execute("UPDATE agents SET registration_token=NULL, credential_generation=0 WHERE id=2")
        home = runner.root / "client-home"
        stack = home / ".agentstack"
        stack.mkdir(mode=0o700, parents=True)
        launcher = Path(sys.executable).with_name("agentstack-enroll")
        (stack / "env.sh").write_text(
            "export AGENTSTACK_RUNTIME_MODE=legacy\n"
            f"export AGENTSTACK_MAIL_ENROLL_BIN={shlex.quote(str(launcher))}\n"
        )
        control = runner.root / "enroll.sock"
        runtime = stack / "runtime"
        profile = stack / "connection.json"
        profile.write_text(json.dumps({
            "kind": "orrery-mail-connection-v1",
            "management_socket": str(control),
            "runtime_dir": str(runtime),
        }))
        profile.chmod(0o600)
        token = runtime / "agent_token_Alpha"
        identity = token.with_name(token.name + ".identity.json")

        def enroll(action, project=keys[1], agent=1, name="Alpha", *, connection=profile, extra=()):
            result = subprocess.run(
                ["/bin/bash", str(ROOT / "bin/agentstack-enroll"), action,
                 "--connection", str(connection), "--project-key", project,
                 "--agent-id", str(agent), "--name", name, *extra],
                env=dict(clean_env(), HOME=str(home), AGENTSTACK_HOME=str(stack)),
                capture_output=True, text=True, timeout=10,
            )
            return result.returncode, json.loads(result.stdout or result.stderr)

        with mail_listener(runner.root, source.mail, source.archive, source.signals, "old", control=control):
            assert enroll("inspect", extra=("--pin-server", instance))[0] == 0
            code, old_receipt = enroll("recover")
            assert code == 0 and old_receipt["new_generation"] == 8
            code, original = enroll("inspect")
            assert code == 0 and original["local_credential_state"] == "present"
            assert original["project_key"] == keys[1] and original["server_instance_id"] == instance
            # Recreate the journal left by interruption after local activation.
            pending = _pending_path(runtime, connection_path=profile, server_instance_id=instance,
                                    project_key=keys[1], agent_id=1, operation="recover")
            _write_exclusive(pending, json.dumps({
                "kind": "orrery-enrollment-pending-v1", "operation": "recover",
                "connection_path": str(profile), "expected_server_instance_id": instance,
                "project_key": keys[1], "agent_id": 1, "expected_name": "Alpha", "agent_name": "Alpha",
                "expected_generation": old_receipt["old_generation"], "request_id": old_receipt["request_id"],
                "new_credential": token.read_text().strip(),
            }).encode())
        assert not control.exists()

        backup = stopped_backup(runner, source)
        original_source = bytes_of(source)
        original_backup = bytes_of(backup)
        migrated = runner.migrate_backup(backup, as_of=AS_OF, canonical_project_id=2, archive=source.archive)
        saved_profile, saved_identity = profile.read_bytes(), identity.read_bytes()

        with mail_listener(runner.root, migrated.mail, source.archive, source.signals, "new", control=control):
            assert enroll("inspect") == (0, original)
            assert (profile.read_bytes(), identity.read_bytes()) == (saved_profile, saved_identity)
            assert enroll("recover") == (0, old_receipt)
            assert not pending.exists()
            assert enroll("inspect") == (0, original)
            wrong_pin = profile.with_name("wrong-server.json")
            wrong_pin.write_text(json.dumps(dict(json.loads(saved_profile), expected_server_instance_id=str(uuid4()))))
            wrong_pin.chmod(0o600)
            for (code, failure), expected in (
                (enroll("inspect", keys[2], 1), (3, "agent-not-found")),
                (enroll("claim", keys[1], 2, "Beta"), (3, "agent-not-found")),
                (enroll("inspect", str(runner.root / "unknown")), (3, "project-not-found")),
                (enroll("inspect", name="Beta"), (3, "name-mismatch")),
                (enroll("recover", connection=wrong_pin), (2, "server-identity-mismatch")),
            ):
                assert (code, failure["reason"]) == expected

            # A caller reaching the mutation endpoint must pass the same origin check as inspect.
            rejected = _request(control, {
                "version": 1, "action": "recover", "request_id": str(uuid4()),
                "expected_server_instance_id": instance, "project_key": keys[2],
                "agent_id": 1, "expected_name": "Alpha", "expected_generation": 8,
                "new_credential": uuid4().hex,
            })
            assert rejected["reason"] == "agent-not-found"
            assert rejected["receipt"]["old_fingerprint"] is None
            assert enroll("inspect") == (0, original)

            token.unlink()
            assert enroll("inspect")[1]["local_credential_state"] == "missing-token-same-identity"
            for action, key, agent, name, generation in (
                ("recover", keys[1], 1, "Alpha", 9), ("claim", keys[2], 2, "Beta", 1),
            ):
                code, receipt = enroll(action, key, agent, name)
                assert code == 0 and receipt["result"] == "accepted"
                assert (receipt["project_key"], receipt["server_instance_id"], receipt["agent_id"]) == (
                    key, instance, agent,
                )
                assert receipt["new_generation"] == generation
                code, current = enroll("inspect", key, agent, name)
                assert code == 0 and current["local_credential_state"] == "present"
                assert current["credential_fingerprint"] == receipt["new_fingerprint"]
        assert not control.exists()
        assert bytes_of(source) == original_source
        assert bytes_of(backup) == original_backup


def test_real_mail_fetch_inbox_and_codex_signal_reader_share_the_migrated_copy(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "integrations/codex_app/src"))
    from agentstack_codex_app.wake import read_signal_messages

    with isolated_backup_runner() as runner:
        source, keys = legacy_fixture(runner)
        prepare_old_signals(source)
        picture = runner.root / "test.png"
        Image.new("RGB", (4, 4), "blue").save(picture)
        with mail_listener(runner.root, source.mail, source.archive, source.signals, "old") as service:
            assert call(service, "health_check")["scope_mode"] == "project"
            receiver = call(service, "register_agent", project_key=keys[1], name="NotifyPeer",
                            program="codex", model="fixture")
            attached = send(service, keys[1], "File test", attachment_paths=[str(picture)])
            second = send(service, keys[1], "Second notification")
        assert not (runner.root / "old.sock").exists()
        actual_paths = [attached["attachments"][0][field] for field in ("path", "original_path")]
        assert all(path.startswith("projects/one/attachments/") for path in actual_paths)
        expected_hashes = {path: sha256((source.archive / path).read_bytes()).hexdigest()
                           for path in actual_paths}
        old_source = source.archive / "projects/one/attachments/proof.txt"
        expected_hashes["projects/one/attachments/proof.txt"] = sha256(old_source.read_bytes()).hexdigest()
        # A same-name file in the canonical project must never win resolution.
        decoy = source.archive / "projects/two/attachments/proof.txt"
        decoy.parent.mkdir(parents=True, exist_ok=True)
        decoy.write_bytes(b"wrong project artifact")

        before_signals = tree_manifest(source.signals)
        old_receiver = read_signal_messages(source.signals, "one", "NotifyPeer")
        old_beta = read_signal_messages(source.signals, "two", "Beta")
        assert [item.message_id for item in old_receiver] == [attached["id"], second["id"]]
        assert [item.message_id for item in old_beta] == [103, 105]
        backup = stopped_backup(runner, source)
        backup_bytes = bytes_of(backup)
        migrated = runner.migrate_backup(backup, as_of=AS_OF, canonical_project_id=2,
                                         archive=source.archive, signals=source.signals)
        assert tree_manifest(source.signals) == before_signals
        assert len(tree_manifest(migrated.signals)) == len(before_signals) == 5
        assert read_signal_messages(migrated.signals, "two", "NotifyPeer") == old_receiver
        assert read_signal_messages(migrated.signals, "two", "Beta") == old_beta
        assert not read_signal_messages(migrated.signals, "one", "NotifyPeer")
        assert not read_signal_messages(migrated.signals, "two", "Gamma")
        marker = json.loads((migrated.signals / "projects/two/agents/Alpha.signal").read_text())
        assert set(marker) == {"project", "agent", "timestamp"}
        assert marker["project"] == "two" and marker["agent"] == "Alpha"
        assert migrated.receipt.legacy_agent_ids[keys[1]]["notifypeer"] == receiver["id"]

        with mail_listener(runner.root, migrated.mail, source.archive, migrated.signals, "new") as service:
            health = call(service, "health_check")
            assert health["scope_mode"] == "instance" and health["server_instance_id"] == "fixture-instance"

            peer = call(service, "fetch_inbox", project_key=keys[1], agent_name="NotifyPeer", include_bodies=True)["result"]
            assert {item["id"] for item in peer} == {attached["id"], second["id"]}
            assert not read_signal_messages(migrated.signals, "two", "NotifyPeer")
            assert read_signal_messages(migrated.signals, "two", "Beta") == old_beta
            beta = call(service, "fetch_inbox", project_key=keys[2], agent_name="Beta", include_bodies=True)["result"]
            assert {item["id"] for item in beta} == {101, 103, 104, 105, 106}
            assert not read_signal_messages(migrated.signals, "two", "Beta")
            assert (migrated.signals / "projects/two/agents/Alpha.signal").is_file()

            actual_attachment = next(item for item in peer if item["id"] == attached["id"])["attachments"][0]
            legacy_attachment = next(item for item in beta if item["id"] == 101)["attachments"][0]
            paths = [actual_attachment["path"], actual_attachment["original_path"], legacy_attachment["path"]]
            assert {path: sha256((source.archive / path).read_bytes()).hexdigest() for path in paths} == expected_hashes
        assert not (runner.root / "new.sock").exists()
        assert bytes_of(backup) == backup_bytes
        assert tree_manifest(source.signals) == before_signals


def test_signal_target_must_match_the_saved_recipient():
    with isolated_backup_runner() as runner:
        source, _ = legacy_fixture(runner)
        prepare_old_signals(source)
        target = source.signals / "projects/two/agents/Beta/103.signal"
        payload = json.loads(target.read_text())
        payload["message"]["id"] = 102  # Message 102 belongs to Gamma.
        target.with_name("102.signal").write_text(json.dumps(payload))
        before = tree_manifest(source.signals)
        backup = stopped_backup(runner, source)
        backup_bytes = bytes_of(backup)
        with pytest.raises(StateMigrationError, match="SIGNAL_MESSAGE_UNAVAILABLE"):
            runner.migrate_backup(backup, as_of=AS_OF, canonical_project_id=2,
                                  archive=source.archive, signals=source.signals)
        assert not (runner.root / "migrated").exists()
        assert tree_manifest(source.signals) == before
        assert bytes_of(backup) == backup_bytes


@pytest.mark.parametrize("mid", [999, 102])
def test_read_source_signal_envelopes_rejects_missing_metadata_unavailable_message(mid):
    from agentstack_mail.namespace_transform import read_source_signal_envelopes

    with isolated_backup_runner() as runner:
        source, _ = legacy_fixture(runner)
        prepare_old_signals(source)
        old = source.signals / "projects/two/agents/Beta/103.signal"
        payload = json.loads(old.read_text())
        payload.pop("message")
        old.unlink()
        target = old.with_name(f"{mid}.signal")
        target.write_text(json.dumps(payload))
        with closing(sqlite3.connect(source.mail)) as database:
            names = {str(row[0]): row[1] for row in database.execute("SELECT id,name FROM agents")}
        resolved = {"names": names, "instance_id": "fixture-instance"}
        problems = []
        result = read_source_signal_envelopes(source.mail, source.signals, resolved, problems=problems)
        rel = f"projects/two/agents/Beta/{mid}.signal"
        assert rel not in result
        assert problems == [{"path": rel, "reason": "SIGNAL_MESSAGE_UNAVAILABLE"}]
        with pytest.raises(StateMigrationError, match="SIGNAL_MESSAGE_UNAVAILABLE"):
            read_source_signal_envelopes(source.mail, source.signals, resolved)


def test_read_source_signal_envelopes_checks_id_mismatch_and_omitted_metadata():
    from agentstack_mail.namespace_transform import read_source_signal_envelopes

    with isolated_backup_runner() as runner:
        source, _ = legacy_fixture(runner)
        prepare_old_signals(source)
        with closing(sqlite3.connect(source.mail)) as database:
            names = {str(row[0]): row[1] for row in database.execute("SELECT id,name FROM agents")}
        resolved = {"names": names, "instance_id": "fixture-instance"}
        target = source.signals / "projects/two/agents/Beta/103.signal"
        original = json.loads(target.read_text())

        # Filename ID vs message.id mismatch must fail closed.
        mismatch = json.loads(json.dumps(original))
        mismatch["message"]["id"] = 104
        target.write_text(json.dumps(mismatch))
        problems = []
        read_source_signal_envelopes(source.mail, source.signals, resolved, problems=problems)
        rel = "projects/two/agents/Beta/103.signal"
        assert problems == [{"path": rel, "reason": "SIGNAL_IDENTITY_MISMATCH"}]
        with pytest.raises(StateMigrationError, match="SIGNAL_IDENTITY_MISMATCH"):
            read_source_signal_envelopes(source.mail, source.signals, resolved)

        # Valid metadata-omitted signal must not be enriched with sender/subject/body.
        omitted = {k: v for k, v in original.items() if k != "message"}
        target.write_text(json.dumps(omitted))
        envelopes = read_source_signal_envelopes(source.mail, source.signals, resolved)
        payload = envelopes[rel]["payload"]
        assert payload["message_id"] == 103
        assert payload["message"] is None
        assert payload["needs_inbox"] is True
        assert "from" not in payload and "subject" not in payload and "body" not in payload
