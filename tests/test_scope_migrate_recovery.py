"""Fixture-owned Mail and Bridge supervisor recovery. No host service manager."""

from dataclasses import replace
from datetime import timedelta
import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time

import pytest

from bin.lib import scope_migrate_data as data
from bin.lib import scope_migrate_runner as runner_module
from bin.lib.scope_migrate_supervised import SupervisedWriter, WriterRecoveryError, pause_supervised_writers
from test_reservation_conflict_http import call
from test_scope_migrate_data import AS_OF, ROOT, bytes_of, legacy_fixture, query
from test_scope_migrate_service import prepare_old_signals
from test_scope_migration_plan import _mail_autostart_renderer


def executable(path, command):
    path.write_text("#!/bin/sh\nexec " + shlex.join(command) + ' "$@"\n')
    path.chmod(0o700)
    return path


def checked(command, env):
    done = subprocess.run(command, env=env, capture_output=True, text=True, timeout=150)
    assert done.returncode == 0, (done.stdout, done.stderr)
    return done


def eventually(probe, detail, *, timeout=20):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if value := probe():
            return value
        time.sleep(0.05)
    pytest.fail(detail)


def bridge_socket_responds(path):
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(0.5)
            client.connect(str(path))
            client.sendall(b"{}\n")
            return json.loads(client.recv(4096)) == {"ok": False, "error": "invalid runtime event"}
    except OSError:
        return False


def isolated_environment(root):
    home, fence = root / "home", root / "system-guard"
    home.mkdir(mode=0o700)
    fence.mkdir(mode=0o700)
    for tool in ("launchctl", "systemctl"):
        path = fence / tool
        path.write_text("#!/bin/sh\nprintf '%s %s\\n' " + tool + ' "$*" >> '
                        + shlex.quote(str(root / "system-probes")) + "\nexit 113\n")
        path.chmod(0o700)
    return {
        "HOME": str(home), "TMPDIR": str(root), "CODEX_HOME": str(home / ".codex"),
        "AGENTSTACK_HOME": str(home / ".agentstack"), "AGENTSTACK_PYTHON": sys.executable,
        "AGENTSTACK_LABEL_PREFIX": "org.agentstack.test.scope-migrate-recovery",
        "PATH": f"{fence}:/usr/bin:/bin:/usr/sbin:/sbin",
        "PYTHONPATH": os.pathsep.join(str(ROOT / part) for part in (
            "packages/agentstack_mail/src", "integrations/codex_app/src",
        )),
        "PYTHONDONTWRITEBYTECODE": "1", "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": str(home / "absent-gitconfig"),
    }


class MailFixture:
    def __init__(self, root, source, env, *, port=None, scope_mode="project"):
        self.source = source
        self.scope_mode = scope_mode
        self.socket = root / "mail.sock"
        self.runtime = root / "mail-service/runtime"
        self.runtime.mkdir(mode=0o700, parents=True)
        self.pidfile = self.runtime / "agentstack-mail.pid"
        self.marker = self.runtime / "agentstack-mail.stopped"
        self.runner = root / "run-agentstack-mail.sh"
        self.log = self.runtime / "agentstack-mail.log"
        if port is None:
            with socket.socket() as probe:
                probe.bind(("127.0.0.1", 0))
                port = probe.getsockname()[1]
        self.port = port
        assert self.port not in {8765, 8770, 8791, 9250, 18765}
        self.service = {"url": f"http://127.0.0.1:{self.port}/mcp"}
        service_env = root / "mail.env"
        settings = {
            "AGENTSTACK_MAIL_HTTP_PORT": self.port,
            "AGENTSTACK_MAIL_DATABASE_URL": f"sqlite+aiosqlite:///{source.mail}",
            "AGENTSTACK_MAIL_STORAGE_ROOT": source.archive,
            "AGENTSTACK_MAIL_NOTIFICATIONS_SIGNALS_DIR": source.signals,
            "AGENTSTACK_MAIL_MANAGEMENT_SOCKET": self.socket,
            "AGENTSTACK_MAIL_AGENT_NAME_ENFORCEMENT_MODE": "passthrough",
            "AGENTSTACK_MAIL_NOTIFICATIONS_ENABLED": "true",
            "AGENTSTACK_MAIL_TOOLS_LOG_ENABLED": "false",
            "AGENTSTACK_MAIL_LOG_RICH_ENABLED": "false",
            "AGENTSTACK_MAIL_LLM_ENABLED": "false",
        }
        service_env.write_text("".join(f"{key}={value}\n" for key, value in settings.items()))
        # Keep the native foreground authority and restrict its home overlap check
        # to this fixture, including when pwd would supply a different home.
        foreground = executable(root / "native-mail-service", [sys.executable, "-c",
            "from pathlib import Path; from agentstack_mail import service; "
            "service._user_homes = lambda: (Path.home(),); service.main()"])
        server = executable(root / "mail-server", [sys.executable, "-m", "agentstack_mail.cli"])
        renderer = (ROOT / "scripts/install.sh").read_text().split("render_native_mail_runner() {", 1)[1]
        renderer = renderer.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
        checked([sys.executable, "-c", renderer, str(self.runner), str(foreground), str(server),
                 str(service_env), str(source.mail.parent), "fixture-source", str(root), self.service["url"],
                 str(root / "enroll-unused"), str(root / "deployment.json"),
                 str(root / "global-unused"), sys.executable, "legacy", "", ""], env)
        self.env = dict(env, AGENTSTACK_MAILCTL_SKIP_ENV="1", AGENTSTACK_MAIL_RUNTIME_DIR=str(self.runtime),
                        AGENTSTACK_MAIL_RUNNER=str(self.runner), AGENTSTACK_MAIL_ENV=str(service_env),
                        AGENTSTACK_MAIL_DB=str(source.mail), AGENTSTACK_MCP_URL=self.service["url"],
                        AGENTSTACK_MAIL_LAUNCHD_LABEL="org.agentstack.test.scope-recovery",
                        AGENTSTACK_MAIL_START_GRACE="90", AGENTSTACK_MAIL_HEALTH_GRACE="30")

    def controller(self, command, *, sweep=False):
        return checked(["/bin/bash", str(ROOT / "bin/agentstack-mailctl"), command],
                       dict(self.env, AGENTSTACK_MAILCTL_SWEEP="1" if sweep else "0"))

    def pid(self):
        if not self.pidfile.exists():
            return None
        pid, runner = self.pidfile.read_text().splitlines()
        assert runner == str(self.runner)
        return int(pid)

    def start(self):
        try:
            result = self.controller("start")
        except AssertionError as exc:
            raise AssertionError(self.log.read_text() if self.log.exists() else str(exc)) from exc
        assert not self.marker.exists()
        started = re.search(r"^ORRERY Mail started \(pid (\d+),", result.stdout, re.MULTILINE)
        return int(started.group(1)) if started else None

    def health(self):
        health = call(self.service, "health_check")
        assert health["scope_mode"] == self.scope_mode and health["server_instance_id"] == "fixture-instance"
        assert health["database_url"].endswith(str(self.source.mail))
        assert self.socket.is_socket()

    def stop(self):
        self.controller("stop")
        assert self.marker.is_file() and not self.socket.exists()

    def prove_sweep_held(self):
        sweep = self.controller("start", sweep=True)
        assert "held down by an explicit stop" in sweep.stderr
        assert self.pid() is None
        with pytest.raises(OSError):
            socket.create_connection(("127.0.0.1", self.port), timeout=0.5).close()
        with (self.source.mail.parent / "runtime/authority.lock").open() as authority:
            fcntl.flock(authority, fcntl.LOCK_EX | fcntl.LOCK_NB)


class BridgeFixture:
    def __init__(self, root, source, project, mail_url, env, *, wake_binary=None, delivery_clock=None,
                 bridge_socket=None, seed_signal=True, project_slug="two", poll_receipt=None):
        from agentstack_codex_app.identity_store import IdentityStore, build_binding
        from agentstack_codex_app.snapshot import SnapshotStore, runtime_record

        install, self.runtime = Path(env["AGENTSTACK_HOME"]) / "integrations/codex_app", root / "br"
        (install / "bin").mkdir(mode=0o700, parents=True)
        self.runtime.mkdir(mode=0o700)
        self.socket = bridge_socket if bridge_socket is not None else root / "bridge.sock"
        self.runner = install / "bin/run-bridge"
        self.supervisor = self.runtime / "bridge-supervisor.pid"
        self.child = self.runtime / "bridge-child.pid"
        self.log = self.runtime / "bridge.log"
        self.process = None
        self.env = env
        self.unexpected_wake = root / "unexpected-codex"
        no_codex = executable(root / "codex-disabled", [
            "/bin/sh", "-c", f"/usr/bin/touch {shlex.quote(str(self.unexpected_wake))}; exit 1",
        ])
        shutil.copyfile(ROOT / "scripts/run-codex-app-bridge.sh", self.runner)
        bridge_env = {
            "AGENTSTACK_CODEX_APP_INSTALL_DIR": install,
            "AGENTSTACK_CODEX_APP_RUNTIME_DIR": self.runtime,
            "AGENTSTACK_CODEX_APP_SOCKET": self.socket,
            "AGENTSTACK_CODEX_APP_DELIVERY_DB": source.delivery,
            "AGENTSTACK_CODEX_APP_SELF_RESTART": "1",
            "AGENTSTACK_CODEX_APP_RESTART_DELAY": "1",
            "AGENTSTACK_CODEX_APP_WAKE_POLL_SECONDS": "0.05",
            "AGENTSTACK_MAIL_HTTP_BEARER_MODE": "disabled",
            "AGENTSTACK_CODEX_BINARY": wake_binary or no_codex,
            "AGENTSTACK_MCP_URL": mail_url,
            "AGENTSTACK_PROJECT_KEY": project,
            "AGENTSTACK_PROJECT_SLUG": project_slug,
            "AGENTSTACK_SIGNALS_DIR": source.signals,
        }
        if delivery_clock is not None:
            bridge_env["AGENTSTACK_CODEX_APP_WAKE_COALESCE_SECONDS"] = 0
            bridge_env["AGENTSTACK_CODEX_APP_WAKE_LEASE_SECONDS"] = 30
            bridge_env["AGENTSTACK_PYTHON"] = executable(root / "bridge-python", [sys.executable, "-c", """
import os
import sys
from datetime import datetime
from pathlib import Path
from agentstack_codex_app import daemon

clock = Path(sys.argv[1])
open_delivery = daemon.open_delivery_manager

def with_fixture_clock(*args, **kwargs):
    delivery = open_delivery(*args, **kwargs)
    delivery.clock = lambda: datetime.fromisoformat(clock.read_text())
    return delivery

daemon.open_delivery_manager = with_fixture_clock
if sys.argv[2]:
    receipt = Path(sys.argv[2])
    tick_wake = daemon.WakeCoordinator.tick

    def with_poll_receipt(self, bindings):
        tick_wake(self, bindings)
        temporary = receipt.with_suffix(".new")
        temporary.write_text(str(os.getpid()))
        temporary.replace(receipt)

    daemon.WakeCoordinator.tick = with_poll_receipt
daemon.serve()
""", str(delivery_clock), str(poll_receipt) if poll_receipt is not None else ""])
        (install / "env.sh").write_text("".join(
            f"export {key}={shlex.quote(str(value))}\n" for key, value in bridge_env.items()
        ))
        identities = IdentityStore(self.runtime / "identity")
        binding = identities.save(build_binding(
            session_id="fixture-bridge", agent_id=None, agent_name="Gamma", project_key=project,
        ))
        if wake_binary is not None:
            identities.store_owner_token(binding["external_id"], "fixture-wake-owner")
            SnapshotStore(self.runtime / "snapshot.json").upsert(runtime_record(
                binding, {"cwd": project}, state="waiting",
            ))
        if seed_signal:
            pending = source.signals / "projects/two/agents/Gamma/102.signal"
            pending.parent.mkdir(parents=True)
            pending.write_text(json.dumps({
                "project": "two", "agent": "Gamma", "timestamp": AS_OF.isoformat(),
                "message": {"id": 102, "from": "Alpha", "subject": "writer rehearsal"},
            }))

    def authority(self, command):
        checked([sys.executable, str(ROOT / "scripts/codex_plugin_ownership.py"), command,
                 "--pidfile", str(self.supervisor), "--runner", str(self.runner)], self.env)

    def pid(self):
        return self.process.pid if self.process is not None and self.process.poll() is None else None

    def listening(self):
        return bridge_socket_responds(self.socket)

    def health(self):
        assert self.pid() and self.listening()

    def start_supervisor(self):
        assert self.pid() is None
        with self.log.open("ab") as log:
            self.process = subprocess.Popen(["/bin/bash", str(self.runner)], env=self.env,
                                            cwd=self.runner.parent, stdout=log, stderr=log,
                                            start_new_session=True)
        self.supervisor.write_text(f"{self.process.pid}\n")
        self.authority("record")
        return self.process.pid

    def start(self):
        try:
            pid = self.start_supervisor()
            eventually(self.listening, "fixture Bridge never served its private socket")
        except (AssertionError, pytest.fail.Exception) as exc:
            raise AssertionError(self.log.read_text()) from exc
        return pid

    def stop(self):
        self.authority("stop")
        assert self.process.wait(timeout=5) == 0
        assert not self.child.exists() and not self.listening()

    def cleanup(self):
        if self.pid() is not None:
            try:
                self.stop()
            finally:
                if self.pid() is not None:
                    # Popen created this supervisor group. The fake wake has its own gate.
                    os.killpg(self.process.pid, signal.SIGKILL)
                    self.process.wait(timeout=5)

    def witness_child_restart(self):
        child = int(self.child.read_text())
        row = subprocess.check_output(["ps", "-p", str(child), "-o", "ppid=", "-o", "command="],
                                      env=self.env, text=True).strip().split(maxsplit=1)
        assert int(row[0]) == self.pid() and "agentstack_codex_app.daemon" in row[1]
        os.kill(child, signal.SIGTERM)

        def new_child():
            try:
                return int(self.child.read_text()) != child and self.listening()
            except (FileNotFoundError, ValueError):
                return False

        eventually(new_child, "fixture Bridge supervisor did not replace its child")
        assert "bridge_supervisor_restart" in self.log.read_text()


def fixture_planner(root, source, project, env, mail, bridge):
    home = Path(env["AGENTSTACK_HOME"])
    settings = {
        "AGENTSTACK_PROJECT_KEY": project,
        "AGENTSTACK_MAIL_DIR": str(mail.runtime.parent),
        "AGENTSTACK_MAIL_DB": str(source.mail),
        "AGENTSTACK_MAIL_HOME": str(source.mail.parent),
        "AGENTSTACK_MCP_URL": mail.service["url"],
        "AGENTSTACK_RUNTIME_DIR": str(home / "runtime"),
        "AGENTSTACK_LABEL_PREFIX": "org.agentstack.test.scope-recovery",
    }
    (home / "env.sh").write_text("".join(f"export {key}={shlex.quote(value)}\n" for key, value in settings.items()))
    (home / "install-state.json").write_text(json.dumps({
        "schema_version": 1, "repo_root": str(ROOT),
        "agent_mail": {"deployment_identified": True}, "services": [], "env": settings,
    }))
    (mail.runner.parent / "deployment.json").write_text(json.dumps({
        "source_id": "fixture-source", "state_root": str(source.mail.parent),
    }))
    install = bridge.runner.parent.parent
    (install / "install-state.json").write_text(json.dumps({
        "schema_version": 1, "tool": "agentstack-codex-app", "install_dir": str(install),
        "runtime_dir": str(bridge.runtime),
        "service": {"kind": "nohup", "pidfile": str(bridge.supervisor)},
    }))

    # The planner gets read-only inventory stubs. The actual controllers retain
    # the stricter PATH above, which records and refuses any host manager call.
    inventory = root / "planner-bin"
    inventory.mkdir(mode=0o700)
    launchctl = inventory / "launchctl"
    launchctl.write_text('#!/bin/sh\n[ "$*" = list ] || exit 113\nprintf "%s\\n" "$FIXTURE_SERVICES"\n')
    tmux = inventory / "tmux"
    tmux.write_text("""#!/bin/sh
sock=""
if [ "$1" = "-S" ]; then sock=$2; shift 2; fi
[ "$1" = list-panes ] || exit 113
if [ -n "$sock" ] && [ -n "$FIXTURE_TMUX_ROOT" ]; then
  case "$sock" in "$FIXTURE_TMUX_ROOT"/*) ;; *)
    printf 'no server running on %s\n' "$sock" >&2; exit 1 ;; esac
fi
printf '%s\n' "$FIXTURE_TMUX_ROWS"
""")
    for command in (launchctl, tmux):
        command.chmod(0o700)

    def plan(*, sessions="", services=""):
        tmux_root = root / "planner-tmux"
        tmux_root.mkdir(mode=0o700, exist_ok=True)
        socket_dir = tmux_root / f"tmux-{os.getuid()}"
        socket_path = socket_dir / "default"
        if sessions:
            socket_dir.mkdir(mode=0o700, exist_ok=True)
            if not socket_path.exists():
                with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
                    server.bind(str(socket_path))
                socket_path.chmod(0o600)
        else:
            socket_path.unlink(missing_ok=True)
        result = checked([str(ROOT / "bin/agentstack-scope-migrate"), "plan", "--json",
                          "--home", str(home), "--mail-mode", "auto"],
                         dict(env, PATH=f"{inventory}:{env['PATH']}", FIXTURE_TMUX_ROWS=sessions,
                              FIXTURE_SERVICES=services,
                              AGENTSTACK_SCOPE_SERVICE_MANAGER="launchd",
                              AGENTSTACK_SCOPE_TOOL_DIRS=str(inventory),
                              AGENTSTACK_SCOPE_TMUX_ROOT=str(tmux_root),
                              AGENTSTACK_SCOPE_TMUX_ROOT_ONLY="1",
                              FIXTURE_TMUX_ROOT=str(tmux_root),
                              TMUX_TMPDIR=str(tmux_root)))
        return json.loads(result.stdout)

    return plan


def stop_then_wait_for_coordinator_exit(root):
    root = Path(root)
    config = json.loads((root / "coordinator.json").read_text())
    runner = runner_module._IsolatedBackupRunner(root)

    def register(name, options):
        pidfile = Path(options["pidfile"])

        def pid():
            try:
                return int(pidfile.read_text().splitlines()[0])
            except FileNotFoundError:
                return None

        def health():
            if name == runner_module.MAIL_WRITER:
                result = call(config["mail_service"], "health_check")
                assert result["scope_mode"] == "project"
                assert result["database_url"].endswith(config["mail"])
            else:
                assert bridge_socket_responds(config["bridge_socket"])

        def stop():
            checked(options["stop"], options["env"])
            if name == config["boundary"]:
                # The real controller has exited. Stop acknowledgement in the
                # coordinator has deliberately not reached the durable journal.
                (root / "stop-returned").touch()
                sys.stdin.buffer.read()
                raise AssertionError("Coordinator must be killed at this boundary")

        def start():
            raise AssertionError("The interrupted coordinator must never restore a writer")

        runner.register_supervised_writer(name, SupervisedWriter(
            pid, health, stop, start, pidfile, Path(options["runner"]), tuple(map(Path, options["launch_files"])),
        ))

    for name, options in config["controllers"].items():
        register(name, options)
    preflight = runner.prepare(lambda: config["plan"], Path(config["mail"]), Path(config["delivery"]))
    if config["boundary"] == "backup-published":
        backup_stopped = runner._backup_stopped

        def after_publish(*args, **kwargs):
            backup_stopped(*args, **kwargs)
            assert (root / "backup-1").is_dir()
            assert json.loads((root / "writer-attempt-1.json").read_text())["phase"] == "stopped"
            (root / "stop-returned").touch()
            sys.stdin.buffer.read()
            raise AssertionError("Coordinator must be killed before recording backed_up")

        runner._backup_stopped = after_publish
    with runner.supervised_attempt(preflight):
        assert config["boundary"] == "backed_up"
        (root / "stop-returned").touch()
        sys.stdin.buffer.read()
        raise AssertionError("Coordinator must be killed after the backup")


def saved_mail_launchd_definition(env, mail):
    home = Path(env["HOME"])
    install = Path(env["AGENTSTACK_HOME"])
    label = mail.env["AGENTSTACK_MAIL_LAUNCHD_LABEL"]
    values = {
        "HOME": home, "INSTALL_DIR": install, "BIN_DIR": install / "bin",
        "PYTHON_BIN": sys.executable, "PATH_VALUE": "/usr/bin:/bin", "DRY_RUN": "false",
        "NATIVE_MAIL_SERVICE_ROOT": mail.runtime.parent, "MAIL_AUTOSTART_LABEL": label,
    }
    (install / "bin").mkdir()
    shutil.copyfile(ROOT / "bin/agentstack-mailctl", install / "bin/agentstack-mailctl")
    script = "\n".join(["set -eu", "plan() { :; }", *_mail_autostart_renderer(),
                        *(f"{key}={shlex.quote(str(value))}" for key, value in values.items()),
                        "render_mail_autostart_unit launchd"])
    checked(["/bin/bash", "-c", script], env)
    # The fixture owns the file as launch input without registering a job.
    definition = home / "Library/LaunchAgents" / f"{label}.plist"
    saved = home / "saved-supervisor"
    saved.mkdir()
    return definition.replace(saved / definition.name)


@pytest.mark.parametrize("boundary", (*runner_module.STOP_ORDER, "backed_up", "backup-published"))
def test_restart_old_supervisors_after_coordinator_sigkill(boundary, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "integrations/codex_app/src"))
    with runner_module.isolated_backup_runner() as original:
        root = original.root
        source, keys = legacy_fixture(original)
        storage = source.mail.with_name("storage.sqlite3")
        source.mail.rename(storage)
        source = replace(source, mail=storage)
        env = isolated_environment(root)
        mail = MailFixture(root, source, env)
        bridge = BridgeFixture(root, source, keys[2], mail.service["url"], env)
        plan = fixture_planner(root, source, keys[2], env, mail, bridge)
        restarted = []
        backed_up = boundary in {"backed_up", "backup-published"}
        mail_was_stopped = boundary != runner_module.DELIVERY_WRITER
        interrupt_restore = False
        successor = runner_module._IsolatedBackupRunner(root)
        mail_env = Path(mail.env["AGENTSTACK_MAIL_ENV"])
        bridge_env = bridge.runner.parent.parent / "env.sh"
        mail_definition = saved_mail_launchd_definition(env, mail) if backed_up else None
        mail_files = (mail_env, mail_definition) if mail_definition else (mail_env,)
        bridge_files = (bridge_env,)

        def register(name, fixture, pidfile, launch_files):
            def start():
                restarted.append(name)
                return fixture.start()

            def health():
                fixture.health()
                if interrupt_restore and name == runner_module.MAIL_WRITER:
                    raise OSError("fixture interruption after Mail launch was recorded")

            successor.register_supervised_writer(name, SupervisedWriter(
                fixture.pid, health, fixture.stop, start, pidfile, fixture.runner, launch_files,
            ))

        try:
            mail.start()
            bridge.start()
            original_mail, original_bridge = mail.pid(), bridge.pid()
            fixture_plan = plan()
            register(runner_module.MAIL_WRITER, mail, mail.pidfile, mail_files)
            register(runner_module.DELIVERY_WRITER, bridge, bridge.supervisor, bridge_files)
            config = {
                "mail": str(source.mail), "delivery": str(source.delivery),
                "mail_service": mail.service, "bridge_socket": str(bridge.socket),
                "boundary": boundary, "plan": fixture_plan,
                "controllers": {
                    runner_module.MAIL_WRITER: {
                        "pidfile": str(mail.pidfile), "runner": str(mail.runner),
                        "launch_files": list(map(str, mail_files)),
                        "stop": ["/bin/bash", str(ROOT / "bin/agentstack-mailctl"), "stop"], "env": mail.env,
                    },
                    runner_module.DELIVERY_WRITER: {
                        "pidfile": str(bridge.supervisor), "runner": str(bridge.runner), "env": bridge.env,
                        "launch_files": list(map(str, bridge_files)),
                        "stop": [sys.executable, str(ROOT / "scripts/codex_plugin_ownership.py"), "stop",
                                 "--pidfile", str(bridge.supervisor), "--runner", str(bridge.runner)],
                    },
                },
            }
            (root / "coordinator.json").write_text(json.dumps(config))
            child_env = dict(env, PYTHONPATH=os.pathsep.join((str(ROOT), str(ROOT / "tests"), env["PYTHONPATH"])))
            journal = root / "writer-attempt-1.json"
            with (root / "coordinator.log").open("w+") as log, subprocess.Popen(
                [sys.executable, "-c",
                 "import sys; from test_scope_migrate_recovery import stop_then_wait_for_coordinator_exit; "
                 "stop_then_wait_for_coordinator_exit(sys.argv[1])", str(root)],
                env=child_env, stdin=subprocess.PIPE, stdout=log, stderr=log,
            ) as child:
                try:
                    def waiting_after_stop():
                        if child.poll() is not None:
                            log.seek(0)
                            pytest.fail(log.read())
                        return (root / "stop-returned").exists()

                    eventually(waiting_after_stop, "Coordinator did not reach the requested stop")
                    with pytest.raises(runner_module.BackupError, match="Another coordinator"):
                        successor.recover_supervised_attempt()
                finally:
                    if child.poll() is None:
                        child.kill()
                assert child.wait(timeout=5) == -signal.SIGKILL

            interrupted = journal.read_bytes()
            state = json.loads(interrupted)
            assert state["phase"] == {
                "backup-published": "stopped", "backed_up": "backed_up",
            }.get(boundary, "stopping")
            if backed_up:
                assert all(entry["stop_requested"] and entry["stopped"] for entry in state["writers"].values())
                pair = tuple(root / "backup-1" / name for name in runner_module.BACKUP_NAMES)
                backup_bytes = tuple(path.read_bytes() for path in pair)
            else:
                assert state["writers"][boundary]["stop_requested"]
                assert not state["writers"][boundary]["stopped"]
                assert not list(root.glob("backup-*"))
            assert not restarted and bridge.pid() is None and not bridge.listening()
            assert state["writers"][runner_module.MAIL_WRITER]["stop_requested"] == mail_was_stopped
            if mail_was_stopped:
                assert mail.pid() is None
                mail.prove_sweep_held()
            else:
                assert mail.pid() == original_mail
                mail.health()
            assert not (root / "migrated").exists()

            # A different launch must not trigger even the first restart.
            changed = bridge_env if mail_was_stopped else bridge.runner
            previous_bytes = changed.read_bytes()
            changed.write_bytes(previous_bytes + b"\n")
            try:
                with pytest.raises(runner_module.BackupError, match="binding changed"):
                    successor.recover_supervised_attempt()
                assert not restarted and journal.read_bytes() == interrupted
            finally:
                changed.write_bytes(previous_bytes)

            if not mail_was_stopped:
                state["writers"][runner_module.DELIVERY_WRITER]["stopped"] = True
                state["writers"][runner_module.MAIL_WRITER]["stop_requested"] = True
                journal.write_text(json.dumps(state))
                try:
                    with pytest.raises(runner_module.BackupError, match="stopped or unchanged: mail-server"):
                        successor.recover_supervised_attempt()
                    assert not restarted and mail.pid() == original_mail
                finally:
                    journal.write_bytes(interrupted)

            expected_projects = [(1,), (2,)]
            if backed_up:
                def held(reason):
                    written = journal.read_bytes()
                    with pytest.raises(runner_module.BackupError, match=reason):
                        successor.recover_supervised_attempt()
                    assert journal.read_bytes() == written
                    assert not restarted and mail.pid() is None and bridge.pid() is None

                definition = mail_definition.read_bytes()
                assert state["bindings"][runner_module.MAIL_WRITER]["files"][str(mail_definition)]
                mail_definition.write_bytes(definition.replace(b"<integer>300</integer>", b"<integer>60</integer>"))
                assert mail_definition.read_bytes() != definition
                try:
                    held("Recorded supervisor binding changed: mail-server")
                    assert tuple(path.read_bytes() for path in pair) == backup_bytes
                finally:
                    mail_definition.write_bytes(definition)

                pair[1].write_bytes(backup_bytes[1] + b"corruption")
                try:
                    held("backup pair changed")
                finally:
                    pair[1].write_bytes(backup_bytes[1])

                query(source.delivery, "CREATE TABLE recovery_probe (id INTEGER)")
                try:
                    held("SQLite source changed")
                finally:
                    query(source.delivery, "DROP TABLE recovery_probe")

                saved_source = source.delivery.with_name("saved-delivery.sqlite3")
                source.delivery.rename(saved_source)
                source.delivery.write_bytes(saved_source.read_bytes())
                try:
                    held("source identity changed")
                finally:
                    saved_source.replace(source.delivery)

                for changes, reason in (
                    ({"schema_version": 1}, "does not bind both isolated supervisor controls"),
                    ({"phase": "publishing"}, "recovery boundary"),
                    ({"sources": []}, "source record"),
                    ({"phase": "prepublish_restoring", "interrupted_phase": "backed_up", "writers": {
                        **state["writers"], runner_module.MAIL_WRITER: {
                            **state["writers"][runner_module.MAIL_WRITER], "restart_requested": True,
                        },
                    }}, "stopped or unchanged: mail-server"),
                    ({"writers": {**state["writers"], runner_module.MAIL_WRITER: {
                        **state["writers"][runner_module.MAIL_WRITER], "stopped": False,
                    }}}, "stop record"),
                ):
                    journal.write_text(json.dumps({**state, **changes}))
                    held(reason)
                journal.write_bytes(b'{"phase":"publishing",' + interrupted[1:])
                held("Cannot read the fixture attempt record")
                journal.write_bytes(interrupted)

                (root / "migrated").mkdir()
                try:
                    held("recovery boundary")
                finally:
                    (root / "migrated").rmdir()

                # A separate controller can start the same fixture after an
                # intent was recorded, before the recovery controller did so.
                intent = json.loads(interrupted)
                intent.update(phase="prepublish_restoring", interrupted_phase="backed_up")
                intent["writers"][runner_module.MAIL_WRITER]["restart_requested"] = True
                journal.write_text(json.dumps(intent))
                written = journal.read_bytes()
                independent_pid = mail.start()
                try:
                    with pytest.raises(runner_module.BackupError, match="stopped or unchanged: mail-server"):
                        successor.recover_supervised_attempt()
                    assert independent_pid and mail.pid() == independent_pid and bridge.pid() is None
                    assert not restarted and journal.read_bytes() == written
                    assert tuple(path.read_bytes() for path in pair) == backup_bytes
                finally:
                    mail.stop()
                    journal.write_bytes(interrupted)

                interrupt_restore = True
                with pytest.raises(OSError, match="after Mail launch"):
                    successor.recover_supervised_attempt()
                interrupt_restore = False
                assert restarted == [runner_module.MAIL_WRITER] and bridge.pid() is None
                resumed_mail = mail.pid()
                receipt = json.loads(journal.read_bytes())["writers"][runner_module.MAIL_WRITER]
                assert receipt["restored_pid"] == resumed_mail and receipt["restored_authority"]
                added = root / "recovery-project"
                added.mkdir()
                created = call(mail.service, "ensure_project", human_key=str(added))
                expected_projects.append((created["id"],))
                successor = runner_module._IsolatedBackupRunner(root)
                register(runner_module.MAIL_WRITER, mail, mail.pidfile, mail_files)
                register(runner_module.DELIVERY_WRITER, bridge, bridge.supervisor, bridge_files)

            assert successor.recover_supervised_attempt()
            assert restarted == ([runner_module.MAIL_WRITER, runner_module.DELIVERY_WRITER]
                                 if mail_was_stopped else [runner_module.DELIVERY_WRITER])
            assert (mail.pid() != original_mail) == mail_was_stopped
            assert bridge.pid() != original_bridge
            assert call(mail.service, "whois", project_key=keys[2], agent_name="Gamma")["id"] == 3
            assert query(source.mail, "SELECT id FROM projects ORDER BY id") == expected_projects
            restored = json.loads(journal.read_bytes())
            assert restored["phase"] == "restored" and restored["interrupted_phase"] == state["phase"]
            assert restored["failure"] == "CoordinatorInterrupted"
            assert restored["writers"][runner_module.MAIL_WRITER]["restored_pid"] == mail.pid()
            assert restored["writers"][runner_module.DELIVERY_WRITER]["restored_pid"] == bridge.pid()
            assert not successor.recover_supervised_attempt()
            assert not (root / "migrated").exists()
            if backed_up:
                assert mail.pid() == resumed_mail
                assert restarted == [runner_module.MAIL_WRITER, runner_module.DELIVERY_WRITER]
                assert tuple(path.read_bytes() for path in pair) == backup_bytes
                assert list(root.glob("backup-*")) == [root / "backup-1"]
            else:
                assert not list(root.glob("backup-*"))
        finally:
            try:
                bridge.cleanup()
            finally:
                mail.stop()
        operations = root / "system-probes"
        if operations.exists():
            target = f"launchctl print gui/{os.getuid()}/{mail.env['AGENTSTACK_MAIL_LAUNCHD_LABEL']}"
            assert set(operations.read_text().splitlines()) <= {target}


def test_real_supervisors_stop_restore_old_writers_and_retry_fresh(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "integrations/codex_app/src"))
    with runner_module.isolated_backup_runner() as runner:
        source, keys = legacy_fixture(runner)
        storage = source.mail.with_name("storage.sqlite3")
        source.mail.rename(storage)
        source = replace(source, mail=storage)
        prepare_old_signals(source)
        env = isolated_environment(runner.root)
        mail = MailFixture(runner.root, source, env)
        bridge = BridgeFixture(runner.root, source, keys[2], mail.service["url"], env)
        plan = fixture_planner(runner.root, source, keys[2], env, mail, bridge)
        before = {}
        stops = []
        invalidate_after_health = False
        try:
            mail.start()
            bridge.start()
            eventually(lambda: query(source.delivery, "SELECT status FROM codex_app_delivery_state "
                                                      "WHERE agent_name='Gamma' AND message_id=102") == [("pending",)],
                       "The real Bridge did not record the pending Gamma delivery")
            bridge.witness_child_restart()

            for name, fixture in ((runner_module.MAIL_WRITER, mail), (runner_module.DELIVERY_WRITER, bridge)):
                before[name] = fixture.pid()

                def stop(name=name, fixture=fixture):
                    stops.append(name)
                    fixture.stop()

                def health(fixture=fixture):
                    fixture.health()
                    if invalidate_after_health and fixture is mail:
                        identity_file.write_bytes(saved + b"\n")

                runner.register_supervised_writer(name, SupervisedWriter(
                    fixture.pid, health, stop, fixture.start,
                    mail.pidfile if fixture is mail else bridge.supervisor, fixture.runner,
                ))

            unknown = plan(sessions=f"%1\tFixtureUnknown\tclaude\t{keys[2]}")
            assert {record["id"] for record in unknown["writers"]} == {*before, "session-FixtureUnknown"}
            with pytest.raises(runner_module.BackupError, match="writer roster"):
                runner.prepare(lambda: plan(sessions=f"%1\tFixtureUnknown\tclaude\t{keys[2]}"), source.mail, source.delivery)
            with pytest.raises(runner_module.BackupError, match="unresolved supervisors"):
                runner.prepare(lambda: plan(services="- 0 org.agentstack.test.scope-recovery.unknown"),
                               source.mail, source.delivery)
            install_state = Path(env["AGENTSTACK_HOME"]) / "install-state.json"
            installed = install_state.read_bytes()
            conflict = json.loads(installed)
            conflict["services"] = [{"role": "ORRERY Mail", "kind": "nohup", "pidfile": str(bridge.supervisor)}]
            install_state.write_text(json.dumps(conflict))
            try:
                with pytest.raises(runner_module.BackupError, match="ownership does not match"):
                    runner.prepare(plan, source.mail, source.delivery)
            finally:
                install_state.write_bytes(installed)
            identity_file = bridge.supervisor.with_name(bridge.supervisor.name + ".identity.json")
            saved = identity_file.read_bytes()
            stale = json.loads(saved)
            stale["start"] += "-stale"
            identity_file.write_text(json.dumps(stale))
            try:
                with pytest.raises(runner_module.BackupError, match="ownership is unresolved"):
                    runner.prepare(plan, source.mail, source.delivery)
            finally:
                identity_file.write_bytes(saved)
            assert not stops and not list(runner.root.glob("writer-attempt-*"))
            assert mail.pid() == before[runner_module.MAIL_WRITER]
            assert bridge.pid() == before[runner_module.DELIVERY_WRITER]
            mail.health()
            bridge.health()

            first = runner.prepare(plan, source.mail, source.delivery)
            assert set(dict(first.authorities)) == set(before)
            identity_file.write_bytes(saved + b"\n")
            with pytest.raises(runner_module.BackupError, match="ownership changed after planning"):
                with runner.supervised_attempt(first):
                    pytest.fail("stale ownership must not reach backup")
            identity_file.write_bytes(saved)
            assert not stops and not list(runner.root.glob("writer-attempt-*"))

            first = runner.prepare(plan, source.mail, source.delivery)
            invalidate_after_health = True
            try:
                with pytest.raises(runner_module.BackupError, match="ownership changed after planning"):
                    with runner.supervised_attempt(first):
                        pytest.fail("changed ownership must not reach backup")
            finally:
                invalidate_after_health = False
                identity_file.write_bytes(saved)
            assert not stops and not list(runner.root.glob("writer-attempt-*"))

            first = runner.prepare(plan, source.mail, source.delivery)
            verify = data._verify

            def fail_after_writes(db, schema, original_schema, expected):
                verify(db, schema, original_schema, expected)
                if schema == "delivery":
                    raise OSError("fixture failure after both work DB writes")

            with monkeypatch.context() as fault:
                fault.setattr(data, "_verify", fail_after_writes)
                with pytest.raises(OSError, match="after both work DB writes"):
                    with runner.supervised_attempt(first) as failed_backup:
                        mail.prove_sweep_held()
                        time.sleep(1.1)  # longer than the verified Bridge restart interval
                        assert bridge.pid() is None and not bridge.child.exists() and not bridge.listening()
                        first_bytes = bytes_of(failed_backup)
                        runner.migrate_backup(failed_backup, as_of=AS_OF, canonical_project_id=2,
                                              archive=source.archive, signals=source.signals)

            assert not (runner.root / "migrated").exists()
            first_receipt = json.loads((runner.root / "writer-attempt-1.json").read_text())
            assert first_receipt["phase"] == "restored" and first_receipt["failure"] == "OSError"
            assert first_receipt["backup_sha256"] == list(failed_backup.sha256)
            for name, fixture in ((runner_module.MAIL_WRITER, mail), (runner_module.DELIVERY_WRITER, bridge)):
                record = first_receipt["writers"][name]
                assert record["stopped"] and record["original_pid"] == before[name]
                assert record["restored_pid"] == fixture.pid() != before[name]
            assert call(mail.service, "whois", project_key=keys[2], agent_name="Gamma")["id"] == 3
            assert query(source.mail, "SELECT id FROM projects ORDER BY id") == [(1,), (2,)]

            # A real write after recovery makes the first immutable backup stale.
            added = runner.root / "retry-project"
            added.mkdir()
            created = call(mail.service, "ensure_project", human_key=str(added))
            second = runner.prepare(plan, source.mail, source.delivery)
            assert second.source_digest != first.source_digest
            journal = runner.root / "writer-attempt-2.json"
            destination = runner.root / "migrated"
            rename = Path.rename
            publication_checked = False

            def verify_publication_record(staged, target):
                nonlocal publication_checked
                if target == destination:
                    assert not destination.exists()
                    assert json.loads(journal.read_text())["phase"] == "publishing"
                    publication_checked = True
                return rename(staged, target)

            with monkeypatch.context() as witness, runner.supervised_attempt(second) as retry_backup:
                witness.setattr(Path, "rename", verify_publication_record)
                assert retry_backup.mail.parent != failed_backup.mail.parent
                assert bytes_of(failed_backup) == first_bytes
                migrated = runner.migrate_backup(retry_backup, as_of=AS_OF, canonical_project_id=2,
                                                  archive=source.archive, signals=source.signals)
                assert publication_checked
                assert migrated.receipt.project_ids == {1: 2, 2: 2, created["id"]: 2}
                assert migrated.receipt.delivery_ids[keys[2], "Gamma", 102] == ("fixture-instance", 3, 102)

            second_receipt = json.loads(journal.read_text())
            assert second_receipt["phase"] == "restored" and second_receipt["failure"] is None
            assert second_receipt["source_digest"] == second.source_digest
            assert second_receipt["backup_sha256"] == list(retry_backup.sha256)
            assert call(mail.service, "health_check")["scope_mode"] == "project"
            assert query(source.mail, "SELECT COUNT(*) FROM projects") == [(3,)]
            assert query(migrated.mail, "SELECT COUNT(*) FROM projects") == [(1,)]
            assert bytes_of(failed_backup) == first_bytes
            assert not bridge.unexpected_wake.exists()
            assert stops == [runner_module.DELIVERY_WRITER, runner_module.MAIL_WRITER] * 2
        finally:
            try:
                bridge.cleanup()
            finally:
                mail.stop()
        assert bridge.pid() is None and mail.pid() is None
        commands = runner.root / "system-probes"
        if commands.exists():
            assert all(row.startswith("launchctl print gui/") and row.endswith("/org.agentstack.test.scope-recovery")
                       for row in commands.read_text().splitlines())


def test_inflight_wake_stops_before_backup_and_retries_once_after_rollback(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "integrations/codex_app/src"))
    with runner_module.isolated_backup_runner() as runner:
        source, keys = legacy_fixture(runner)
        storage = source.mail.with_name("storage.sqlite3")
        source.mail.rename(storage)
        source = replace(source, mail=storage)
        prepare_old_signals(source)
        env = isolated_environment(runner.root)
        mail = MailFixture(runner.root, source, env)
        clock = runner.root / "clock"
        clock.write_text(AS_OF.isoformat())
        starts, gate, lock = (runner.root / name for name in ("wake-starts", "wake-complete", "wake-lock"))
        fake_codex = executable(runner.root / "codex-fixture", [sys.executable, "-c", """
import fcntl
import json
import os
import signal
import sys
import time
from pathlib import Path

starts, gate, lock = map(Path, sys.argv[1:4])
with lock.open('a') as authority:
    fcntl.flock(authority, fcntl.LOCK_EX | fcntl.LOCK_NB)
    # Keep the first wake alive through TERM to exercise group escalation.
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    metadata = json.loads(sys.argv[-1].split('Pending message metadata: ', 1)[1])
    with starts.open('a') as log:
        print(os.getpid(), *(item['message_id'] for item in metadata), file=log, flush=True)
    for _ in range(1600):
        if gate.exists():
            sys.exit(0)
        time.sleep(0.05)
    sys.exit(1)
""", str(starts), str(gate), str(lock)])
        bridge = BridgeFixture(runner.root, source, keys[2], mail.service["url"], env,
                               wake_binary=fake_codex, delivery_clock=clock)
        plan_read = fixture_planner(runner.root, source, keys[2], env, mail, bridge)
        delivery_sql = ("SELECT status, lease_owner, lease_expires_at, attempt_count "
                        "FROM codex_app_delivery_state WHERE agent_name='Gamma' AND message_id=102")

        def wakes():
            return [tuple(map(int, row.split())) for row in starts.read_text().splitlines()] if starts.exists() else []

        def prepare():
            return runner.prepare(plan_read, source.mail, source.delivery)

        def migrate(pair):
            return runner.migrate_backup(pair, as_of=AS_OF, canonical_project_id=2,
                                         archive=source.archive, signals=source.signals)

        try:
            mail.start()
            bridge.start()
            [(first_pid, message_id)] = eventually(wakes, "first fixture wake did not start")
            assert message_id == 102
            first_lease, = query(source.delivery, delivery_sql)
            assert first_lease[0] == "leased" and first_lease[3] == 1
            before = {name: fixture.pid() for name, fixture in (
                (runner_module.MAIL_WRITER, mail), (runner_module.DELIVERY_WRITER, bridge),
            )}
            for name, fixture in ((runner_module.MAIL_WRITER, mail), (runner_module.DELIVERY_WRITER, bridge)):
                runner.register_supervised_writer(name, SupervisedWriter(
                    fixture.pid, fixture.health, fixture.stop, fixture.start,
                    mail.pidfile if fixture is mail else bridge.supervisor, fixture.runner,
                ))

            plan = prepare()
            verify = data._verify

            def fail_after_writes(db, schema, original_schema, expected):
                verify(db, schema, original_schema, expected)
                if schema == "delivery":
                    raise OSError("fixture failure with a stopped wake lease")

            with monkeypatch.context() as fault:
                fault.setattr(data, "_verify", fail_after_writes)
                with pytest.raises(OSError, match="stopped wake lease"):
                    with runner.supervised_attempt(plan) as backup:
                        assert mail.pid() is None and bridge.pid() is None
                        with pytest.raises(ProcessLookupError):
                            os.kill(first_pid, 0)
                        with lock.open("a") as authority:
                            fcntl.flock(authority, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        assert query(backup.delivery, delivery_sql) == [first_lease]
                        original_backup = bytes_of(backup)
                        migrate(backup)

            assert not (runner.root / "migrated").exists()
            assert call(mail.service, "health_check")["scope_mode"] == "project"
            assert mail.pid() != before[runner_module.MAIL_WRITER]
            assert bridge.pid() != before[runner_module.DELIVERY_WRITER]
            assert query(source.delivery, delivery_sql) == [first_lease]
            assert wakes() == [(first_pid, 102)]

            next_clock = clock.with_suffix(".next")
            next_clock.write_text((AS_OF + timedelta(seconds=30)).isoformat())
            next_clock.replace(clock)
            attempts = eventually(lambda: wakes() if len(wakes()) >= 2 else None, "wake was not reacquired after expiry")
            assert len(attempts) == 2 and attempts[1][0] != first_pid and attempts[1][1] == 102
            retry_lease, = query(source.delivery, delivery_sql)
            assert retry_lease[0] == "leased" and retry_lease[1] != first_lease[1] and retry_lease[3] == 2
            gate.touch()
            delivered = [("delivered", None, None, 2)]
            eventually(lambda: query(source.delivery, delivery_sql) == delivered, "retry did not commit delivery")

            retry_plan = prepare()
            assert retry_plan.source_digest != plan.source_digest
            with runner.supervised_attempt(retry_plan) as retry_backup:
                migrated = migrate(retry_backup)
                assert query(retry_backup.delivery, delivery_sql) == query(migrated.delivery, delivery_sql) == delivered
                assert migrated.receipt.delivery_ids[keys[2], "Gamma", 102] == ("fixture-instance", 3, 102)
            assert bytes_of(backup) == original_backup
            assert wakes() == attempts
        finally:
            gate.touch()
            try:
                bridge.cleanup()
            finally:
                mail.stop()


@pytest.mark.parametrize("restore_fails", [False, True])
def test_partial_stop_records_and_restores_in_dependency_order(tmp_path, restore_fails):
    stopped = {"bridge": 10, "mail": 11}
    events = []

    def control(name):
        def stop():
            events.append(("stop", name))
            stopped[name] = None
            if name == "mail":
                raise OSError("failure after stopping Mail")

        def start():
            events.append(("start", name))
            if name == "mail" and restore_fails:
                raise OSError("Mail recovery failed")
            stopped[name] = 20 if name == "bridge" else 21

        return SupervisedWriter(lambda: stopped[name], lambda: None, stop, start)

    journal = tmp_path / "attempt.json"
    writers = {name: control(name) for name in stopped}
    expected = WriterRecoveryError if restore_fails else OSError
    with pytest.raises(expected):
        with pause_supervised_writers(journal, writers, ("bridge", "mail"), "fixture-digest"):
            pytest.fail("partial stop did not permit a backup")
    record = json.loads(journal.read_text())
    assert record["phase"] == ("restore_failed" if restore_fails else "restored")
    assert record["writers"]["mail"]["stop_requested"] is True
    assert record["writers"]["mail"]["stopped"] is False
    assert events[:3] == [("stop", "bridge"), ("stop", "mail"), ("start", "mail")]
    assert stopped == ({"bridge": None, "mail": None} if restore_fails else {"bridge": 20, "mail": 21})


@pytest.mark.parametrize("hold_seconds", [0.15, 5.0])
def test_prepare_handles_brief_and_persistent_sqlite_lock(tmp_path, monkeypatch, hold_seconds):
    import sqlite3
    import threading
    import time

    monkeypatch.setattr(runner_module, "PREPARE_SQLITE_TIMEOUT", 0.5, raising=False)
    mail = tmp_path / "mail.sqlite3"
    delivery = tmp_path / "delivery.sqlite3"
    for path in (mail, delivery):
        with sqlite3.connect(path) as db:
            db.execute("PRAGMA journal_mode=DELETE")
            db.execute("CREATE TABLE items(id INTEGER PRIMARY KEY)")
            db.commit()

    locked = threading.Event()
    release = threading.Event()

    def hold():
        con = sqlite3.connect(mail, isolation_level=None)
        try:
            con.execute("BEGIN EXCLUSIVE")
            locked.set()
            if hold_seconds < 1.0:
                time.sleep(hold_seconds)
            else:
                release.wait(hold_seconds)
            con.execute("ROLLBACK")
        finally:
            con.close()

    holder = threading.Thread(target=hold, daemon=True)
    holder.start()
    assert locked.wait(3.0)
    try:
        runner = runner_module._IsolatedBackupRunner(tmp_path)
        plan = {
            "schema_version": 1,
            "result": "ready",
            "database": {"state": "readable", "scope_mode": "instance", "namespace_plan": "already-instance"},
        }
        start = time.monotonic()
        if hold_seconds < 0.5:
            assert runner.prepare(lambda: plan, mail, delivery) is None
        else:
            with pytest.raises(runner_module.BackupError, match="busy while preparing.*mail.sqlite3"):
                runner.prepare(lambda: plan, mail, delivery)
            assert time.monotonic() - start < 2.5
    finally:
        release.set()
        holder.join(3.0)


def test_prepare_still_rejects_write_committed_during_brief_lock(tmp_path):
    import sqlite3

    mail = tmp_path / "mail.sqlite3"
    delivery = tmp_path / "delivery.sqlite3"
    for path in (mail, delivery):
        with sqlite3.connect(path) as db:
            db.execute("PRAGMA journal_mode=DELETE")
            db.execute("CREATE TABLE items(id INTEGER PRIMARY KEY)")
            db.commit()

    def read_plan_with_write():
        with sqlite3.connect(mail) as writer:
            writer.execute("INSERT INTO items(id) VALUES (1)")
            writer.commit()
        return {
            "schema_version": 1,
            "result": "ready",
            "database": {"state": "readable", "scope_mode": "project", "namespace_plan": "migrate", "path": str(mail)},
            "mail": {"db": str(mail)},
            "writers": [],
        }

    runner = runner_module._IsolatedBackupRunner(tmp_path)
    with pytest.raises(runner_module.BackupError, match="changed while preparing"):
        runner.prepare(read_plan_with_write, mail, delivery)
