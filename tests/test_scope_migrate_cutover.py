"""Exercise the isolated handoff of fixture writes to a verified PR5b pair."""

from dataclasses import replace
from itertools import count
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import socket
import subprocess
import sys

import pytest

from agentstack_mail.enrollment_cli import _inspect
from agentstack_mail.namespace_state_io import atomic_json, tree_manifest
from bin.lib import scope_migrate_runner as migration
from bin.lib.scope_migrate_supervised import SupervisedWriter
from test_reservation_conflict_http import call
from test_scope_migrate_data import AS_OF, ROOT, bytes_of, legacy_fixture
from test_scope_migrate_recovery import (
    BridgeFixture, MailFixture, eventually, executable, fixture_planner, isolated_environment,
)
from test_scope_migrate_runner import query, synthetic_plan
from test_scope_migrate_service import prepare_old_signals


MAIL, BRIDGE = migration.MAIL_WRITER, migration.DELIVERY_WRITER
CODEX_APP_SRC = ROOT / "integrations/codex_app/src"


@pytest.mark.parametrize("command,accepted", [
    ("legacy", True),
    ("logger", True),
    ("bare-python", True),
    ("wrong-log", False),
    ("wrong-helper", False),
    ("wrong-python", False),
    ("wrong-bare-python", False),
    ("empty-python", False),
    ("wrong-image", False),
    ("bare-wrong-image", False),
    ("extra-argument", False),
])
def test_mail_scope_migration_checks_the_complete_supervisor_command(monkeypatch, command, accepted):
    with migration.isolated_backup_runner() as runner:
        script = runner.root / "run-agentstack-mail.sh"
        script.touch()
        pidfile = runner.root / "agentstack-mail.pid"
        pidfile.write_text(f"{os.getpid()}\n{script}\n")
        writer = SupervisedWriter(os.getpid, lambda: None, lambda: None, lambda: None, pidfile, script)
        logger = ROOT / "bin/lib/mail_log_runner.py"
        log = runner.root / "agentstack-mail.log"
        if command == "wrong-log":
            log = runner.root / "other.log"
        if command == "wrong-helper":
            logger = runner.root / "mail_log_runner.py"
            logger.touch()
        python = {
            "wrong-python": "/bin/sh",
            "wrong-bare-python": "sh",
            "empty-python": "",
            "bare-python": "python3",
            "bare-wrong-image": "python3",
        }.get(command, sys.executable)
        argv = ("/bin/bash", str(script))
        if command != "legacy":
            argv = (python, str(logger), str(log), *argv)
        if command == "extra-argument":
            argv += ("extra",)
        image = Path("/bin/bash" if command == "legacy" else sys.executable).resolve(strict=True)
        if command in {"wrong-image", "bare-wrong-image"}:
            image = Path("/bin/sh").resolve(strict=True)
        monkeypatch.setattr(migration, "_mail_process_arguments", lambda pid: (image, argv))
        monkeypatch.setattr(migration, "process_identity", lambda pid: {
            "pid": pid, "uid": os.getuid(), "command": " ".join(argv), "start": "fixture-start",
        })
        if accepted:
            authority, start = runner._supervised_authority(MAIL, writer)
            assert authority["pid"] == os.getpid() and start == "fixture-start"
        else:
            with pytest.raises(migration.BackupError, match="Supervisor ownership is unresolved"):
                runner._supervised_authority(MAIL, writer)


@pytest.mark.parametrize("paths", ["default-python", "python-alias", "temp-alias", "configured"])
def test_mail_scope_migration_accepts_configured_or_equivalent_logger_paths(paths):
    with migration.isolated_backup_runner() as runner:
        source, _ = legacy_fixture(runner)
        storage = source.mail.with_name("storage.sqlite3")
        source.mail.rename(storage)
        source = replace(source, mail=storage)
        prepare_old_signals(source)
        mail = MailFixture(runner.root, source, isolated_environment(runner.root))
        writer = controller(MAIL, mail)
        if paths == "default-python":
            python_bin = runner.root / "python-bin"
            python_bin.mkdir()
            (python_bin / "python3").symlink_to(sys.executable)
            mail.env.pop("AGENTSTACK_PYTHON")
            mail.env["PATH"] = f"{python_bin}:{mail.env['PATH']}"
        if paths in {"python-alias", "configured"}:
            python = runner.root / "Python alias"
            python.symlink_to(sys.executable)
            mail.env["AGENTSTACK_PYTHON"] = str(python)
        if paths == "temp-alias":
            if runner.root.is_relative_to("/private/tmp") and Path("/tmp").resolve() == Path("/private/tmp"):
                alias = Path("/tmp") / runner.root.relative_to("/private/tmp")
            else:
                alias = runner.root / "temp alias"
                alias.symlink_to(runner.root, target_is_directory=True)
            mail.env["AGENTSTACK_MAIL_LOG"] = str(alias / mail.log.relative_to(runner.root))
        if paths == "configured":
            custom_log = runner.root / "custom Mail.log"
            mail.env["AGENTSTACK_MAIL_LOG"] = str(custom_log)
            mail.log = custom_log
            writer = replace(writer, mail_python=python, mail_log=custom_log)
        try:
            assert mail.start() is not None
            authority, start = runner._supervised_authority(MAIL, writer)
            assert authority["pid"] == mail.pid() and start
            if paths == "default-python":
                image, argv = migration._mail_process_arguments(authority["pid"])
                # Framework Python can re-exec itself with an absolute argv[0].
                assert argv[0] == "python3" or Path(argv[0]).resolve() == image
            if paths == "configured":
                assert runner._launch_binding(MAIL, writer)["mail_logger"][-1] == str(custom_log)
                with pytest.raises(migration.BackupError, match="Supervisor ownership is unresolved"):
                    runner._supervised_authority(MAIL, replace(writer, mail_log=None))
        finally:
            if mail.pid() is not None:
                mail.stop()


@pytest.mark.parametrize(
    "boundary", ["config-error", "config-incomplete", "owner-before-launch", "launch-without-proof", "intent-only"],
)
def test_cutover_rollback_and_unproven_launch_boundaries(monkeypatch, boundary):
    with migration.isolated_backup_runner() as runner:
        source, _ = legacy_fixture(runner)
        pids = count(1000)
        live = set()
        events = []

        def controls(group):
            folder = runner.root / group
            folder.mkdir(mode=0o700)
            writers = {}
            for name in migration.STOP_ORDER:
                process = folder / f"{name}.sh"
                process.touch()
                pidfile = folder / f"{name}.pid"

                def pid(pidfile=pidfile):
                    return int(pidfile.read_text()) if pidfile.exists() else None

                def start(name=name, pidfile=pidfile):
                    events.append((group, "start", name))
                    uncertain = (group == "replacement" and name == BRIDGE
                                 and boundary in {"launch-without-proof", "intent-only"})
                    if uncertain and boundary == "intent-only":
                        raise OSError("unacknowledged launch")
                    launched = next(pids)
                    live.add(launched)
                    pidfile.write_text(str(launched))
                    if uncertain:
                        raise OSError("unacknowledged launch")
                    return launched

                def stop(name=name, pidfile=pidfile):
                    live.remove(int(pidfile.read_text()))
                    events.append((group, "stop", name))
                    pidfile.unlink()

                writers[name] = SupervisedWriter(pid, lambda: None, stop, start, pidfile, process)
            return writers

        def authority(name, writer=None):
            writer = runner._supervised[name] if writer is None else writer
            return {"pid": writer.pid(), "runner": str(writer.runner)}, "synthetic-generation"

        monkeypatch.setattr(runner, "_supervised_authority", authority)
        monkeypatch.setattr(migration, "process_identity", lambda pid: True if pid in live else None)
        old = controls("original")
        for name, writer in old.items():
            writer.start()
            runner.register_supervised_writer(name, writer)
        replacements = controls("replacement")
        readings = synthetic_plan(source.mail)
        for record in readings["writers"]:
            record["authority"] = authority(record["id"])[0]
        preflight = runner.prepare(lambda: readings, source.mail, source.delivery)

        def configure(files):
            if boundary == "config-error":
                raise ValueError("invalid private settings")
            if boundary == "config-incomplete":
                return {MAIL: replacements[MAIL]}
            return replacements

        if boundary == "owner-before-launch":
            def interrupt_after_handoff(path, document):
                atomic_json(path, document)
                if document.get("cutover", {}).get("owner") == "candidate":
                    monkeypatch.setattr(migration, "atomic_json", atomic_json)
                    raise InterruptedError("handoff recorded before launch")

            monkeypatch.setattr(migration, "atomic_json", interrupt_after_handoff)

        expected = {
            "config-error": (ValueError, "invalid private settings"),
            "config-incomplete": (migration.BackupError, "both private replacement controllers"),
            "owner-before-launch": (InterruptedError, "handoff recorded before launch"),
            "launch-without-proof": (OSError, "unacknowledged launch"),
            "intent-only": (OSError, "unacknowledged launch"),
        }
        error, detail = expected[boundary]
        with pytest.raises(error, match=detail):
            with runner.supervised_attempt(preflight) as backup:
                runner.migrate_backup(backup, as_of=AS_OF, canonical_project_id=1, archive=source.archive)
                with runner.activated_candidate(configure):
                    pytest.fail("an unacknowledged replacement reached the active phase")
        journal = runner.root / "writer-attempt-1.json"
        evidence = journal.read_bytes()
        state = json.loads(evidence)
        assert runner.candidate_status() == "verified"
        if boundary.startswith("config-"):
            assert state["phase"] == "restored" and "cutover" not in state
            assert events == [
                ("original", "start", BRIDGE), ("original", "start", MAIL),
                ("original", "stop", BRIDGE), ("original", "stop", MAIL),
                ("original", "start", MAIL), ("original", "start", BRIDGE),
            ]
            assert not runner.recover_supervised_attempt()
            return
        assert all(writer.pid() is None for writer in old.values())
        assert state["phase"] == "cutover" and state["cutover"]["owner"] == "candidate"
        with pytest.raises(migration.BackupError, match="outside the isolated stop recovery boundary"):
            runner.recover_supervised_attempt()
        if boundary == "owner-before-launch":
            assert state["cutover"]["writers"] == {}
            assert all(writer.pid() is None for writer in replacements.values())
            swapped = runner._cutover_files().delivery
            saved = swapped.rename(swapped.with_suffix(".saved"))
            shutil.copyfile(saved, swapped)
            with pytest.raises(migration.BackupError, match="Recorded writable cutover files changed"):
                runner.resume_cutover(replacements)
            saved.replace(swapped)
            assert runner.resume_cutover(replacements) == runner._cutover_files()
            assert events[-2:] == [("replacement", "start", MAIL), ("replacement", "start", BRIDGE)]
            assert all(writer.pid() is None for writer in old.values())
            return
        assert replacements[MAIL].pid() is not None
        assert (replacements[BRIDGE].pid() is not None) == (boundary == "launch-without-proof")
        intent = state["cutover"]["writers"][BRIDGE]
        assert intent == runner._cutover_launch_intent(BRIDGE, replacements[BRIDGE], state["cutover"])
        before_resume = list(events)
        if boundary == "launch-without-proof":
            legacy = json.loads(evidence)
            legacy["cutover"]["writers"][BRIDGE] = {}
            atomic_json(journal, legacy)
            with pytest.raises(migration.BackupError, match="Cannot prove who started the replacement"):
                runner.resume_cutover(replacements)
            assert events == before_resume
            journal.write_bytes(evidence)
            directory = replacements[BRIDGE].pidfile.parent
            saved = directory.rename(directory.with_name("saved-receipts"))
            shutil.copytree(saved, directory)
            try:
                with pytest.raises(migration.BackupError, match="Cannot prove who started the replacement"):
                    runner.resume_cutover(replacements)
                assert journal.read_bytes() == evidence and events == before_resume
            finally:
                shutil.rmtree(directory)
                saved.rename(directory)
            assert runner.resume_cutover(replacements) == runner._cutover_files()
            assert events == before_resume
            assert json.loads(journal.read_text())["cutover"]["writers"][BRIDGE]["pid"] == replacements[BRIDGE].pid()
            return
        with pytest.raises(migration.BackupError, match="Cannot prove who started the replacement"):
            runner.resume_cutover(replacements)
        assert journal.read_bytes() == evidence and events == before_resume


DELIVERY = ("SELECT status,attempt_count FROM codex_app_delivery_state "
            "WHERE agent_name='Gamma' AND message_id=102")
ACCEPTED_SUBJECT = "Accepted on the candidate before Bridge"
ACCEPTED_BODY = "Fixture work must survive the switch."


class ReattachableBridge(BridgeFixture):
    def pid(self):
        if self.process is not None:
            return super().pid()
        try:
            return int(self.supervisor.read_text())
        except FileNotFoundError:
            return None

    def stop(self):
        if self.process is not None:
            return super().stop()
        pid = self.pid()
        self.authority("stop")
        eventually(lambda: self.pid() is None and migration.process_identity(pid) is None,
                   "reattached private Bridge did not stop")
        assert not self.child.exists() and not self.listening()


def controller(name, fixture, *, start=None, health=None):
    if name == MAIL:
        pidfile = fixture.pidfile
        launch_files = (Path(fixture.env["AGENTSTACK_MAIL_ENV"]),)
    else:
        pidfile = fixture.supervisor
        launch_files = (fixture.runner.parent.parent / "env.sh",)
        descriptor = Path(fixture.env["AGENTSTACK_HOME"]) / "connections/local.json"
        if descriptor.exists():
            launch_files += (descriptor,)
    return SupervisedWriter(fixture.pid, health or fixture.health, fixture.stop, start or fixture.start,
                            pidfile, fixture.runner, launch_files)


def require_private_pid_before_writing(runner, pidfile, *, identity=False):
    """Hold a native fixture before its first write until its own receipt exists."""
    first, newline, body = runner.read_text().partition("\n")
    receipt = shlex.quote(str(pidfile))
    identity_check = f" && [[ -f {receipt}.identity.json ]]" if identity else ""
    # Bridge records the runner shell. Mail records the logger that starts it.
    supervisor_pid = "$$" if identity else "$PPID"
    gate = f"""
for ((attempt=0; attempt<200; attempt++)); do
    if [[ -f {receipt} ]] && read -r recorded_pid < {receipt} && [[ "$recorded_pid" == "{supervisor_pid}" ]]{identity_check}; then
        break
    fi
    sleep 0.05
done
(( attempt < 200 )) || exit 1
"""
    runner.write_text(first + newline + gate + body)


def write_checkpoint(root, mail, bridge, original, *, accepted_id=None):
    def serialize(obj, excluded):
        return {key: str(value) if isinstance(value, Path) else value
                for key, value in vars(obj).items() if key not in excluded}

    atomic_json(root / "checkpoint.json", {
        "accepted_id": accepted_id,
        "mail": serialize(mail, {"source"}),
        "bridge": serialize(bridge, {"process"}),
        "original": {name: {"pidfile": str(writer.pidfile), "runner": str(writer.runner),
                            "launch_files": list(map(str, writer.launch_files))}
                     for name, writer in original.items()},
    })


def reattach_candidate(root, checkpoint, files):
    mail = MailFixture.__new__(MailFixture)
    vars(mail).update(checkpoint["mail"], source=files)
    for name in ("socket", "runtime", "pidfile", "marker", "runner", "log"):
        setattr(mail, name, Path(getattr(mail, name)))
    bridge = ReattachableBridge.__new__(ReattachableBridge)
    vars(bridge).update(checkpoint["bridge"], process=None)
    for name in ("runtime", "socket", "runner", "supervisor", "child", "log", "unexpected_wake"):
        setattr(bridge, name, Path(getattr(bridge, name)))
    for path in (mail.runner, mail.socket, bridge.runner, bridge.socket):
        assert path.is_relative_to(root)
    return mail, bridge


def assert_closed(port, bridge_socket):
    assert not bridge_socket.exists()
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), timeout=0.5).close()


def run_native_cutover(runner, boundary):
    root = runner.root
    source, keys = legacy_fixture(runner)
    storage = source.mail.with_name("storage.sqlite3")
    source.mail.rename(storage)
    source = replace(source, mail=storage)
    prepare_old_signals(source)
    env = isolated_environment(root)
    clock = root / "wake.clock"
    clock.write_text(AS_OF.isoformat())
    mail = MailFixture(root, source, env)
    bridge = BridgeFixture(root, source, keys[2], mail.service["url"], env, delivery_clock=clock)
    read_plan = fixture_planner(root, source, keys[2], env, mail, bridge)
    originals = {MAIL: controller(MAIL, mail), BRIDGE: controller(BRIDGE, bridge)}
    replacements = []
    controllers = {}
    accepted = []
    starts = []
    wake_log = root / "wake.log"
    wake = executable(root / "record-wake", [sys.executable, "-c", '''
import json, sys
from pathlib import Path
messages = json.loads(sys.argv[-1].split('Pending message metadata: ', 1)[1])
with Path(sys.argv[1]).open('a') as log:
    print(json.dumps([message['message_id'] for message in messages]), file=log, flush=True)
''', str(wake_log)])

    def configure(files):
        if boundary == "before-start":
            raise ValueError("fixture configuration rejected")
        next_root = root / "next"
        next_root.mkdir(mode=0o700)
        next_stack = next_root / "stack"
        (next_stack / "bin/lib").mkdir(mode=0o700, parents=True)
        shutil.copyfile(ROOT / "bin/lib/instance_scope.py", next_stack / "bin/lib/instance_scope.py")
        atomic_json(next_stack / "connections/local.json", {
            "scope_mode": "instance", "canonical_project_key": keys[1], "legacy_project_keys": [keys[2]],
            "expected_server_instance_id": instance,
        })
        new_mail = MailFixture(next_root, files, env, port=mail.port, scope_mode="instance")
        new_bridge = ReattachableBridge(
            next_root, files, keys[2], mail.service["url"], dict(env, AGENTSTACK_HOME=str(next_stack)),
            bridge_socket=bridge.socket, project_slug="one", seed_signal=False,
            wake_binary=wake, delivery_clock=clock, poll_receipt=root / "last-wake-poll",
        )
        require_private_pid_before_writing(new_mail.runner, new_mail.pidfile)
        require_private_pid_before_writing(new_bridge.runner, new_bridge.supervisor, identity=True)
        replacements.extend((new_mail, new_bridge))

        def start_mail():
            starts.append(MAIL)
            pid = new_mail.start()
            if boundary == "mail-before-pid-journal":
                reply = call(new_mail.service, "send_message", project_key=keys[1], sender_name="Alpha",
                             to=["AcceptedPeer"], subject=ACCEPTED_SUBJECT, body_md=ACCEPTED_BODY)
                message_id = reply["deliveries"][0]["payload"]["id"]
                write_checkpoint(root, new_mail, new_bridge, originals, accepted_id=message_id)
                sys.stdin.buffer.read()
                raise AssertionError("coordinator must be interrupted before recording the Mail PID")
            return pid

        def start_bridge():
            starts.append(BRIDGE)
            return new_bridge.start_supervisor()

        def mail_health():
            new_mail.health()
            if boundary == "bridge-fails" and not accepted:
                assert starts == [MAIL]
                reply = call(new_mail.service, "send_message", project_key=keys[1], sender_name="Alpha",
                             to=["AcceptedPeer"], subject=ACCEPTED_SUBJECT, body_md=ACCEPTED_BODY)
                accepted.append(reply["deliveries"][0]["payload"]["id"])
                # The daemon must refuse a non-socket at the shared private path.
                bridge.socket.mkdir(mode=0o700)

        def bridge_health():
            if bridge.socket.is_dir():
                eventually(lambda: "refusing to replace non-socket bridge path" in new_bridge.log.read_text(),
                           "expected native Bridge startup failure")
                assert not new_bridge.listening()
                raise OSError("replacement Bridge refused the occupied fixture path")
            eventually(new_bridge.listening, "replacement Bridge never became healthy")

        controllers.update({MAIL: controller(MAIL, new_mail, start=start_mail, health=mail_health),
                            BRIDGE: controller(BRIDGE, new_bridge, start=start_bridge, health=bridge_health)})
        return controllers

    def inspect_gamma(sock, key):
        return _inspect(sock, project_key=key, agent_id=3, expected_name="Gamma")

    def assert_candidate_delivery(active):
        new_mail, new_bridge = replacements
        assert mail.pid() is None and bridge.pid() is None
        assert new_mail.port == mail.port and new_bridge.socket == bridge.socket
        assert inspect_gamma(new_mail.socket, keys[2]) == membership
        assert inspect_gamma(new_mail.socket, keys[1])["reason"] == "agent-not-found"
        assert call(mail.service, "whois", project_key=keys[2], agent_name="Gamma")["id"] == 3
        try:
            eventually(lambda: query(active.delivery, DELIVERY) == [("delivered", 1)],
                       "replacement Bridge did not deliver the migrated pending row")
        except pytest.fail.Exception as exc:
            raise AssertionError((query(active.delivery, DELIVERY), new_bridge.log.read_text()[-6000:])) from exc
        assert query(active.delivery, "SELECT project_key FROM codex_app_delivery_state "
                     "WHERE agent_name='Gamma' AND message_id=102") == [(keys[1],)]
        assert query(active.delivery, "SELECT value FROM codex_app_delivery_metadata "
                     "WHERE key='expected_mail_instance_id'") == [(instance,)]
        assert json.loads(wake_log.read_text()) == [102]
        assert not (active.signals / "projects/one/agents/Gamma/102.signal").exists()

    try:
        for name, writer in originals.items():
            writer.start()
            runner.register_supervised_writer(name, writer)
        eventually(lambda: query(source.delivery, DELIVERY) == [("pending", 0)],
                   "original Bridge did not record the old pending delivery")
        instance = call(mail.service, "health_check")["server_instance_id"]
        call(mail.service, "register_agent", project_key=keys[1], name="AcceptedPeer", program="codex",
             model="fixture")
        membership = inspect_gamma(mail.socket, keys[2])
        assert membership["ok"] and membership["agent_id"] == 3
        plan = runner.prepare(read_plan, source.mail, source.delivery)

        def attempt():
            with runner.supervised_attempt(plan) as backup:
                before = bytes_of(backup), tree_manifest(source.signals)
                candidate = runner.migrate_backup(backup, as_of=AS_OF, canonical_project_id=1,
                                                   archive=source.archive, signals=source.signals)
                sealed = bytes_of(candidate), tree_manifest(candidate.signals)
                try:
                    with runner.activated_candidate(configure) as active:
                        assert boundary == "after-delivered"
                        assert candidate.receipt.delivery_ids[keys[2], "Gamma", 102] == (instance, 3, 102)
                        assert_candidate_delivery(active)
                        write_checkpoint(root, *replacements, originals)
                        assert not sys.stdin.buffer.read(1), "coordinator should be interrupted at the checkpoint"
                finally:
                    assert (bytes_of(backup), tree_manifest(source.signals)) == before
                    assert (bytes_of(candidate), tree_manifest(candidate.signals)) == sealed
                    assert query(source.delivery, DELIVERY) == [("pending", 0)]

        if boundary in {"after-delivered", "mail-before-pid-journal"}:
            attempt()
            return
        journal = root / "writer-attempt-1.json"
        if boundary == "before-start":
            with pytest.raises(ValueError, match="fixture configuration rejected"):
                attempt()
            mail.health()
            bridge.health()
            assert not starts and not wake_log.exists()
            assert json.loads(journal.read_text())["phase"] == "restored"
            assert not runner.recover_supervised_attempt()
            return

        with pytest.raises(OSError, match="replacement Bridge refused"):
            attempt()
        assert starts == [MAIL, BRIDGE] and not wake_log.exists()
        new_mail, new_bridge = replacements
        assert new_mail.pid() is not None and new_bridge.pid() is None
        mail_pid = new_mail.pid()
        assert mail.pid() is None and bridge.pid() is None
        state = json.loads(journal.read_text())
        assert (state["phase"], state["cutover"]["owner"], state["failure"]) == ("cutover", "candidate", "OSError")
        assert not query(source.mail, f"SELECT id FROM messages WHERE id={accepted[0]}")
        with pytest.raises(migration.BackupError, match="outside the isolated stop recovery boundary"):
            runner.recover_supervised_attempt()
        bridge.socket.rmdir()
        successor = migration._IsolatedBackupRunner(root)
        for name, writer in originals.items():
            successor.register_supervised_writer(name, writer)
        active = successor.resume_cutover(controllers)
        assert new_mail.pid() == mail_pid
        assert starts == [MAIL, BRIDGE, BRIDGE]
        received = call(new_mail.service, "fetch_inbox", project_key=keys[1], agent_name="AcceptedPeer",
                        include_bodies=True)["result"]
        assert [(item["id"], item["subject"], item["body_md"]) for item in received] == [
            (accepted[0], ACCEPTED_SUBJECT, ACCEPTED_BODY),
        ]
        assert_candidate_delivery(active)
        assert successor.candidate_status() == "verified"
    finally:
        try:
            if replacements:
                new_mail, new_bridge = replacements
                try:
                    new_bridge.cleanup()
                finally:
                    if new_mail.pid() is not None:
                        new_mail.stop()
        finally:
            if bridge.socket.is_dir():
                bridge.socket.rmdir()
            try:
                bridge.cleanup()
            finally:
                if mail.pid() is not None:
                    mail.stop()
        assert_closed(mail.port, bridge.socket)


@pytest.mark.parametrize("boundary", ["before-start", "bridge-fails"])
def test_native_cutover_before_and_after_work_ownership(boundary, monkeypatch):
    monkeypatch.syspath_prepend(str(CODEX_APP_SRC))
    with migration.isolated_backup_runner() as runner:
        run_native_cutover(runner, boundary)


@pytest.mark.parametrize("boundary", ["after-delivered", "mail-before-pid-journal"])
def test_native_cutover_resumes_after_coordinator_sigkill_without_rewake(boundary):
    with migration.isolated_backup_runner() as successor:
        root = successor.root
        module_paths = (ROOT, ROOT / "tests", ROOT / "packages/agentstack_mail/src", CODEX_APP_SRC)
        env = dict(os.environ, TMPDIR=str(root), PYTHONPATH=os.pathsep.join(map(str, module_paths)))
        with (root / "coordinator.log").open("w+") as log, subprocess.Popen(
            [sys.executable, "-c", "import sys; from pathlib import Path;"
             "from test_scope_migrate_cutover import migration, run_native_cutover;"
             "run_native_cutover(migration._IsolatedBackupRunner(Path(sys.argv[1])), sys.argv[2])",
             str(root), boundary],
            cwd=ROOT, env=env, stdin=subprocess.PIPE, stdout=log, stderr=log,
        ) as child:
            checkpoint = root / "checkpoint.json"

            def reached_checkpoint():
                if child.poll() is not None:
                    log.seek(0)
                    pytest.fail(log.read())
                return checkpoint.is_file()

            try:
                eventually(reached_checkpoint, "private coordinator did not reach the cutover boundary", timeout=90)
            except pytest.fail.Exception as exc:
                log.seek(0)
                raise AssertionError(log.read()[-6000:]) from exc
            files = successor._cutover_files()
            state = json.loads(checkpoint.read_text())
            mail, bridge = reattach_candidate(root, state, files)
            try:
                child.kill()
                assert child.wait(timeout=5) == -signal.SIGKILL
                journal = root / "writer-attempt-1.json"
                evidence = json.loads(journal.read_text())
                assert evidence["phase"] == "cutover" and evidence["cutover"]["owner"] == "candidate"
                if boundary == "mail-before-pid-journal":
                    assert "launch" in evidence["cutover"]["writers"][MAIL]
                    assert "pid" not in evidence["cutover"]["writers"][MAIL]
                    assert BRIDGE not in evidence["cutover"]["writers"]
                for name, recorded in state["original"].items():
                    pidfile = Path(recorded["pidfile"])

                    def forbidden(name=name):
                        pytest.fail(f"original fixture controller was invoked: {name}")

                    assert not pidfile.exists()
                    successor.register_supervised_writer(name, SupervisedWriter(
                        lambda pidfile=pidfile: int(pidfile.read_text().splitlines()[0]) if pidfile.exists() else None,
                        forbidden, forbidden, forbidden, pidfile, Path(recorded["runner"]),
                        tuple(map(Path, recorded["launch_files"])),
                    ))
                with pytest.raises(migration.BackupError, match="outside the isolated stop recovery boundary"):
                    successor.recover_supervised_attempt()
                controllers = {MAIL: controller(MAIL, mail), BRIDGE: controller(BRIDGE, bridge)}
                pids = mail.pid(), bridge.pid()
                assert successor.resume_cutover(controllers) == files
                assert mail.pid() == pids[0]
                if boundary == "mail-before-pid-journal":
                    assert pids[1] is None and bridge.pid() is not None
                    key = query(files.mail, "SELECT human_key FROM projects")[0][0]
                    received = call(mail.service, "fetch_inbox", project_key=key, agent_name="AcceptedPeer",
                                    include_bodies=True)["result"]
                    message_id = state["accepted_id"]
                    assert [(item["id"], item["subject"], item["body_md"]) for item in received] == [
                        (message_id, ACCEPTED_SUBJECT, ACCEPTED_BODY),
                    ]
                    assert not query(root / "state/storage.sqlite3", f"SELECT id FROM messages WHERE id={message_id}")
                    eventually(lambda: query(files.delivery, DELIVERY) == [("delivered", 1)],
                               "replacement Bridge did not complete the first wake")
                else:
                    assert bridge.pid() == pids[1]
                assert not (files.signals / "projects/one/agents/Gamma/102.signal").exists()
                bridge_pid = bridge.pid()
                bridge.stop()
                assert successor.resume_cutover(controllers) == files
                assert mail.pid() == pids[0] and bridge.pid() != bridge_pid
                poll = root / "last-wake-poll"
                eventually(lambda: bridge.child.is_file() and poll.is_file()
                           and poll.read_text() == bridge.child.read_text().strip(),
                           "restarted Bridge did not complete a wake poll")
                assert query(files.delivery, DELIVERY) == [("delivered", 1)]
                assert query(root / "state/delivery.sqlite3", DELIVERY) == [("pending", 0)]
                assert json.loads((root / "wake.log").read_text()) == [102]
                assert successor.candidate_status() == "verified"
                assert all(not Path(item["pidfile"]).exists() for item in state["original"].values())
            finally:
                try:
                    if bridge.pid() is not None:
                        bridge.stop()
                finally:
                    if mail.pid() is not None:
                        mail.stop()
                assert_closed(mail.port, bridge.socket)
