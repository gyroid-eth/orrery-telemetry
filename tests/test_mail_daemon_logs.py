"""The installed Mail lifecycle keeps even newline-free output bounded."""

from __future__ import annotations

import os
from pathlib import Path
import plistlib
import shlex
import signal
import socket
import stat
import subprocess
import sys
import time

import pytest

from agentstack_mail.config import clear_settings_cache, get_settings
from agentstack_mail.rich_logger import ToolCallContext, render_tool_call_panel
from agentstack_mail import service as mail_service


ROOT = Path(__file__).resolve().parents[1]
MAILCTL = ROOT / "bin" / "agentstack-mailctl"
LOG_RUNNER = ROOT / "bin" / "lib" / "mail_log_runner.py"
SETTINGS = ("AGENTSTACK_MAIL_LOG_RICH_ENABLED", "AGENTSTACK_MAIL_TOOLS_LOG_ENABLED")


def _installer_function(name):
    source = (ROOT / "scripts" / "install.sh").read_text()
    header = f"{name}() {{"
    body = source.split(f"\n{header}", 1)[1]
    boundary = "\nPY\n}\n" if name == "emit_native_mail_env" else "\n}\n"
    return header + body[:body.index(boundary)] + boundary


def _isolated_env(tmp_path):
    return {
        "HOME": str(tmp_path),
        "PATH": os.environ["PATH"],
        "PYTEST_CURRENT_TEST": os.environ.get("PYTEST_CURRENT_TEST", "mail-daemon-logs"),
    }


def _service_env_render(tmp_path, mode):
    target = tmp_path / "render" / "service.env"
    target.parent.mkdir()
    if mode == "legacy":
        function = _installer_function("emit_native_mail_env")
        args = [str(target), "127.0.0.1", "12765", "/mcp", str(tmp_path / "state"), ""]
        script = function + "\nemit_native_mail_env \"$@\""
    else:
        args = []
        script = "\n".join([
            "plan() { :; }",
            "render_native_mail_runner() { :; }",
            f"NATIVE_MAIL_SERVICE_ROOT={shlex.quote(str(tmp_path))}",
            f"NATIVE_MAIL_ENV={shlex.quote(str(target))}",
            "NATIVE_MAIL_RUNNER=unused",
            "AGENTSTACK_FRESH_SERVER_CONFIG=/test/fresh/config.json",
            "ORRERY_FRESH_MAIL_INSTANCE_ID=fixture",
            "DRY_RUN=false",
            _installer_function("write_fresh_mail_runner"),
            "write_fresh_mail_runner",
        ])
    env = dict(_isolated_env(tmp_path), PYTHON_BIN=sys.executable)
    return target, ["/bin/bash", "-ec", script, "mail-test", *args], env


@pytest.mark.parametrize("mode", ["legacy", "fresh"])
def test_rendered_service_env_disables_rich_and_tool_logging(mode, tmp_path, monkeypatch):
    target, command, env = _service_env_render(tmp_path, mode)
    for _ in range(2):
        subprocess.run(command, env=env, check=True)
    lines = target.read_text().splitlines()
    assert all(f"{key}=false" in lines for key in SETTINGS)
    assert stat.S_IMODE(target.stat().st_mode) == 0o600

    monkeypatch.setenv("AGENTSTACK_MAIL_ENV_FILE", str(target))
    try:
        for key in SETTINGS:
            monkeypatch.delenv(key, raising=False)
        clear_settings_cache()
        assert not get_settings().log_rich_enabled and not get_settings().tools_log_enabled
        for key in SETTINGS:
            monkeypatch.setenv(key, "true")
        clear_settings_cache()
        assert get_settings().log_rich_enabled and get_settings().tools_log_enabled
    finally:
        clear_settings_cache()


@pytest.mark.parametrize("mode", ["legacy", "fresh"])
def test_watchdog_default_preserves_p0_immutable_service_env(mode, tmp_path):
    target, command, env = _service_env_render(tmp_path, mode)
    state = tmp_path / "state"
    if mode == "legacy":
        p0_payload = (
            "AGENTSTACK_MAIL_HTTP_HOST=127.0.0.1\n"
            "AGENTSTACK_MAIL_HTTP_PORT=12765\n"
            "AGENTSTACK_MAIL_HTTP_PATH=/mcp\n"
            "AGENTSTACK_MAIL_HTTP_PATH_ALIASES=/mcp,/api\n"
            f"AGENTSTACK_MAIL_DATABASE_URL=sqlite+aiosqlite:///{state / 'storage.sqlite3'}\n"
            f"AGENTSTACK_MAIL_STORAGE_ROOT={state / 'archive'}\n"
            "AGENTSTACK_MAIL_NOTIFICATIONS_ENABLED=true\n"
            f"AGENTSTACK_MAIL_NOTIFICATIONS_SIGNALS_DIR={state / 'signals'}\n"
            "AGENTSTACK_MAIL_AGENT_NAME_ENFORCEMENT_MODE=passthrough\n"
            "AGENTSTACK_MAIL_MANAGEMENT_SOCKET=\n"
        )
    else:
        p0_payload = (
            "AGENTSTACK_RUNTIME_MODE=fresh\n"
            "AGENTSTACK_FRESH_SERVER_CONFIG=/test/fresh/config.json\n"
            "ORRERY_FRESH_MAIL_INSTANCE_ID=fixture\n"
        )
    p0_bytes = (p0_payload + "AGENTSTACK_MAIL_LOG_RICH_ENABLED=false\n"
                "AGENTSTACK_MAIL_TOOLS_LOG_ENABLED=false\n").encode()
    target.write_bytes(p0_bytes)
    target.chmod(0o600)
    subprocess.run(command, env=env, check=True)
    assert target.read_bytes() == p0_bytes


def test_inbox_diagnostic_does_not_serialize_or_print_the_response(capsys):
    class Inbox:
        def __str__(self):
            pytest.fail("Inbox content was serialized for logging")

    panel = render_tool_call_panel(ToolCallContext("fetch_inbox", [], {}, result=Inbox()))
    assert "Inbox response omitted" in panel
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("service_value,job_value,expected", [
    (None, None, "false false"),
    ("true", None, "true true"),
    ("false", "true", "true true"),
    ("true", "false", "false false"),
])
def test_direct_launchd_service_uses_job_env_then_service_env(tmp_path, service_value, job_value, expected):
    state = tmp_path / "state"
    state.mkdir()
    (state / "archive").mkdir()
    (state / "storage.sqlite3").touch()
    service_env = tmp_path / "service.env"
    service_env.write_text("AGENTSTACK_MAIL_AGENT_NAME_ENFORCEMENT_MODE=passthrough\n" +
                           "".join(f"{key}={service_value}\n" for key in SETTINGS
                                   if service_value is not None))
    installed = tmp_path / ".agentstack"
    installed.mkdir()
    (installed / "env.sh").write_text("".join(f"export {key}=true\n" for key in SETTINGS))
    observed = tmp_path / "observed"
    server = tmp_path / "server"
    server.write_text(f"#!{sys.executable}\nimport os\nfrom pathlib import Path\n"
                      f"Path({str(observed)!r}).write_text(' '.join(os.environ[k] for k in {SETTINGS!r}))\n")
    server.chmod(0o700)
    service = Path(sys.executable).with_name("agentstack-mail-service")
    result = mail_service.render_launchd(output_dir=tmp_path / "artifacts", service_executable=service,
                                         server_executable=server, env_file=service_env, state_root=state)
    plist = plistlib.loads(Path(result.artifact).read_bytes())
    assert all(key not in plist["EnvironmentVariables"] for key in SETTINGS)
    env = dict(_isolated_env(tmp_path), **plist["EnvironmentVariables"])
    env["PYTHONPATH"] = os.pathsep.join([str(ROOT / "packages/agentstack_mail/src"), str(ROOT)])
    if job_value is not None:
        env.update({key: job_value for key in SETTINGS})
    completed = subprocess.run(plist["ProgramArguments"], env=env, capture_output=True, timeout=10)
    assert completed.returncode == 0, completed.stderr
    assert observed.read_text() == expected


@pytest.mark.parametrize("entry,unsafe", [
    ("agentstack-mail.log", "symlink"),
    ("agentstack-mail.log.1", "symlink"),
    (".agentstack-mail.log.lock", "symlink"),
    ("agentstack-mail.log", "writable"),
    ("agentstack-mail.log.4", "writable"),
    ("agentstack-mail.log", "hardlink"),
    ("agentstack-mail.log", "fifo"),
])
def test_unsafe_log_entries_refuse_to_start(tmp_path, entry, unsafe):
    outside = tmp_path / "untouched"
    outside.write_bytes(b"keep")
    path = tmp_path / entry
    if unsafe == "symlink":
        path.symlink_to(outside)
    elif unsafe == "hardlink":
        os.link(outside, path)
    elif unsafe == "fifo":
        os.mkfifo(path)
    else:
        path.touch(mode=0o666)
        path.chmod(0o662)
    marker = tmp_path / "child-was-started"
    command = [sys.executable, str(LOG_RUNNER), str(tmp_path / "agentstack-mail.log"),
               "/usr/bin/touch", str(marker)]
    result = subprocess.run(command, env=_isolated_env(tmp_path), capture_output=True, timeout=5)
    assert result.returncode == 1 and b"unsafe Mail log file" in result.stderr, result
    assert outside.read_bytes() == b"keep"
    assert not marker.exists()


def test_log_directory_must_be_a_private_write_location(tmp_path):
    public = tmp_path / "public"
    public.mkdir()
    public.chmod(0o777)
    command = [sys.executable, str(LOG_RUNNER), "--check", str(public / "agentstack-mail.log")]
    result = subprocess.run(command, env=_isolated_env(tmp_path), capture_output=True, timeout=5)
    assert result.returncode == 1 and b"unsafe Mail log directory" in result.stderr, result


def test_world_writable_ancestor_is_rejected(tmp_path):
    ancestor = tmp_path / "public"
    ancestor.mkdir(mode=0o777)
    ancestor.chmod(0o777)
    private = ancestor / "private"
    private.mkdir(mode=0o700)
    result = subprocess.run([sys.executable, str(LOG_RUNNER), "--check", str(private / "mail.log")],
                            env=_isolated_env(tmp_path), capture_output=True, timeout=5)
    assert result.returncode == 1 and b"unsafe Mail log directory ancestor" in result.stderr


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS extended ACLs")
@pytest.mark.parametrize("target", ["ancestor", "directory", "file"])
def test_macos_permissive_acl_is_rejected(tmp_path, target):
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o700)
    directory = parent / "private"
    directory.mkdir(mode=0o700)
    log = directory / "mail.log"
    log.touch(mode=0o600)
    affected = {"ancestor": parent, "directory": directory, "file": log}[target]
    subprocess.run(["/bin/chmod", "+a", "everyone allow read", str(affected)], check=True)
    try:
        result = subprocess.run([sys.executable, str(LOG_RUNNER), "--check", str(log)],
                                env=_isolated_env(tmp_path), capture_output=True, timeout=5)
        assert result.returncode == 1 and b"unsafe Mail log ACL" in result.stderr, result
    finally:
        subprocess.run(["/bin/chmod", "-N", str(affected)], check=True)


def test_runner_kills_grandchild_after_closed_pipe_eof(tmp_path):
    pidfile = tmp_path / "grandchild.pid"
    code = (
        "import os,time\n"
        "pid=os.fork()\n"
        "if pid == 0:\n"
        " os.close(1); os.close(2)\n"
        f" open({str(pidfile)!r}, 'w').write(str(os.getpid()))\n"
        " time.sleep(60)\n"
        "else:\n"
        f"\n while not os.path.exists({str(pidfile)!r}): time.sleep(.01)\n"
    )
    pid = None
    try:
        result = subprocess.run([sys.executable, str(LOG_RUNNER), str(tmp_path / "mail.log"),
                                 sys.executable, "-c", code], env=_isolated_env(tmp_path),
                                capture_output=True, timeout=8)
        assert result.returncode == 0, result.stderr
        pid = int(pidfile.read_text())
        for _ in range(100):
            if not _pid_exists(pid):
                break
            time.sleep(0.02)
        assert not _pid_exists(pid)
    finally:
        if pid is None and pidfile.exists():
            pid = int(pidfile.read_text())
        if pid and _pid_exists(pid):
            os.kill(pid, signal.SIGKILL)


@pytest.mark.parametrize("size,backups", [("0", "0"), ("bad", "-2"), ("99999999999", "99")])
def test_invalid_limits_use_defaults_and_bound_a_legacy_log(tmp_path, size, backups):
    log = tmp_path / "agentstack-mail.log"
    with log.open("wb") as stream:
        stream.seek(82 * 1024**3)
        stream.write(b"legacy tail")
    log.chmod(0o644)
    stale = log.with_suffix(".log.4")
    stale.touch(mode=0o600)
    env = dict(_isolated_env(tmp_path), AGENTSTACK_MAIL_LOG_MAX_BYTES=size,
               AGENTSTACK_MAIL_LOG_BACKUPS=backups)
    subprocess.run([sys.executable, str(LOG_RUNNER), str(log),
                    sys.executable, "-c", "print('new output')"], env=env, check=True, timeout=8)
    assert not stale.exists()
    backup = log.with_suffix(".log.1")
    assert backup.stat().st_size == 5242880
    with backup.open("rb") as stream:
        stream.seek(-len(b"legacy tail"), os.SEEK_END)
        assert stream.read() == b"legacy tail"
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    assert log.read_bytes() == b"new output\n"


def _pid_exists(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@pytest.mark.parametrize("installed_values,caller_value,expected", [
    (("true", "false"), "true", "true true"),
    (("true", "true"), None, "true true"),
    (None, None, "false false"),
])
def test_mailctl_rotates_running_server_output_and_stops_the_process_tree(
    tmp_path, installed_values, caller_value, expected
):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    state = tmp_path / "state"
    state.mkdir()
    (state / "storage.sqlite3").touch()
    (state / "archive").mkdir()
    service_env = tmp_path / "service.env"
    service_env.write_text("AGENTSTACK_MAIL_AGENT_NAME_ENFORCEMENT_MODE=passthrough\n"
                           + "".join(f"{key}=false\n" for key in SETTINGS))
    (tmp_path / "env.sh").write_text(
        "".join(f"export {key}={value}\n" for key, value in zip(SETTINGS, installed_values or ()))
    )
    runner = tmp_path / "run-agentstack-mail.sh"
    server = tmp_path / "fixture-server"
    server.write_text(f"""#!{sys.executable}
import json
import os
from pathlib import Path
import signal
import socketserver
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

def stop(*_):
    Path({str(tmp_path / 'stopped')!r}).touch()
    raise SystemExit(0)

class Health(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        payload = json.dumps({{"result": {{"status": "ok"}}}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

class LoopbackHTTPServer(HTTPServer):
    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

def flood():
    while True:
        os.write(1, b'x' * 10000)
        os.write(2, b'y' * 10000)
        time.sleep(0.04)

with LoopbackHTTPServer(("127.0.0.1", {port}), Health) as http:
    signal.signal(signal.SIGTERM, stop)
    Path({str(tmp_path / 'server-pids')!r}).write_text(f"{{os.getpid()}} {{os.getppid()}}")
    Path({str(tmp_path / 'log-settings')!r}).write_text(" ".join(os.environ[k] for k in {SETTINGS!r}))
    threading.Thread(target=flood, daemon=True).start()
    http.serve_forever()
""")
    server.chmod(0o700)
    service = Path(sys.executable).with_name("agentstack-mail-service")
    command = shlex.join([str(service), "foreground", "--server-executable", str(server),
                          "--env-file", str(service_env), "--state-root", str(state)])
    runner.write_text(f"""#!/bin/bash
printf '%s\\n' "$$" > {shlex.quote(str(tmp_path / 'runner-pid'))}
trap 'kill "$child"; wait "$child"; exit 0' TERM INT
{command} &
child=$!
wait "$child"
""")
    env = dict(
        _isolated_env(tmp_path),
        AGENTSTACK_HOME=str(tmp_path),
        AGENTSTACK_MAIL_LAUNCHD_LABEL=f"org.orrery.test.log-rotation.{port}",
        AGENTSTACK_MAIL_DIR=str(tmp_path),
        AGENTSTACK_MAIL_ENV=str(service_env),
        AGENTSTACK_MAIL_RUNNER=str(runner),
        AGENTSTACK_MCP_URL=f"http://127.0.0.1:{port}/mcp",
        AGENTSTACK_PYTHON=sys.executable,
        AGENTSTACK_MAIL_LOG_MAX_BYTES="1024",
        AGENTSTACK_MAIL_LOG_BACKUPS="3",
        # This integration test checks rotation and shutdown. Allow the real
        # subprocess stack to start under parallel CI without imposing a
        # startup latency requirement.
        AGENTSTACK_MAIL_START_GRACE="40",
        AGENTSTACK_MAIL_HEALTH_GRACE="10",
        NO_PROXY="127.0.0.1",
        PYTHONPATH=os.pathsep.join([str(ROOT / "packages/agentstack_mail/src"), str(ROOT)]),
    )
    if caller_value is not None:
        env[SETTINGS[1]] = caller_value

    def mailctl(action):
        return subprocess.run(["/bin/bash", str(MAILCTL), action], env=env,
                              capture_output=True, text=True, timeout=70)

    runtime = tmp_path / "runtime"
    log = runtime / "agentstack-mail.log"
    pids = []
    try:
        started = mailctl("start")
        assert started.returncode == 0, (
            started.stdout, started.stderr, log.read_text(errors="replace") if log.exists() else ""
        )
        assert (tmp_path / "log-settings").read_text() == expected
        wrapper_pid = int((runtime / "agentstack-mail.pid").read_text().splitlines()[0])
        server_pid, supervisor_pid = map(int, (tmp_path / "server-pids").read_text().split())
        rendered_runner_pid = int((tmp_path / "runner-pid").read_text())
        pids = [wrapper_pid, rendered_runner_pid, supervisor_pid, server_pid]
        assert len(set(pids)) == 4 and all(_pid_exists(pid) for pid in pids)
        observed_generations = set()
        expected_generations = {f"agentstack-mail.log.{index}" for index in range(1, 4)}
        deadline = time.monotonic() + 10
        while True:
            observed_generations.update(path.name for path in runtime.glob("agentstack-mail.log.*"))
            for path in runtime.glob("agentstack-mail.log*"):
                try:
                    info = path.stat()
                except FileNotFoundError:  # active file is briefly absent during rename
                    continue
                assert stat.S_IMODE(info.st_mode) == 0o600
                assert info.st_size <= 1024
            if expected_generations <= observed_generations or time.monotonic() >= deadline:
                break
            time.sleep(0.06)
        assert observed_generations == expected_generations
        assert mailctl("status").returncode == 0
    finally:
        stopped = mailctl("stop")
        # Still clean up the isolated process tree if an assertion or stop failed.
        remaining = [pid for pid in reversed(pids) if _pid_exists(pid)]
        for pid in remaining:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
    assert stopped.returncode == 0, stopped
    assert not remaining
    assert not (runtime / "agentstack-mail.pid").exists()
    assert (tmp_path / "stopped").is_file()


def _load_log_runner():
    import importlib.util

    spec = importlib.util.spec_from_file_location("mail_log_runner_mod", LOG_RUNNER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["mail_log_runner_mod"] = module
    spec.loader.exec_module(module)
    return module


def test_cleanup_and_run_send_zero_signals_on_pid_reuse_or_unverified_identity(tmp_path, monkeypatch):
    runner_mod = _load_log_runner()
    monkeypatch.setattr(runner_mod.sys, "platform", "linux")
    service_root = tmp_path / "mail-service"
    render = service_root / "renders" / "r1"
    render.mkdir(parents=True)
    script = render / "run-agentstack-mail.sh"
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    script.chmod(0o700)

    argv = ["/bin/bash", str(script)]
    target_pid = 424242
    records = {
        os.getpid(): runner_mod._ProcRecord(os.getpid(), os.getppid(), os.getpgrp(), os.getsid(0), "linux:1", "python3", [sys.executable]),
        target_pid: runner_mod._ProcRecord(target_pid, 1, target_pid, target_pid, "linux:100", "bash", argv),
    }
    sent: list[tuple[str, int, int]] = []
    real_close = os.close
    monkeypatch.setattr(runner_mod, "_process_snapshot", lambda **_kw: records)
    monkeypatch.setattr(runner_mod, "_open_pidfd", lambda pid: ("ok", 777))
    monkeypatch.setattr(os, "close", lambda fd: None if fd in {777, 778} else real_close(fd))
    monkeypatch.setattr(signal, "pidfd_send_signal", lambda fd, sig: sent.append(("pidfd", fd, sig)), raising=False)
    monkeypatch.setattr(os, "kill", lambda pid, sig: sent.append(("kill", pid, sig)))
    monkeypatch.setattr(os, "killpg", lambda pgid, sig: sent.append(("killpg", pgid, sig)))

    # Case A: PID was reused between snapshot (birth linux:100) and verification (birth linux:999).
    monkeypatch.setattr(runner_mod, "_read_identity", lambda pid, **_kw: ("ok", (os.getuid(), "linux:999", argv)))
    rc = runner_mod.cleanup_managed_processes(service_root=service_root, runner=str(script))
    assert rc == 1
    assert sent == []

    # Case B: pidfd unavailable (fail-closed -> zero signals).
    monkeypatch.setattr(runner_mod, "_open_pidfd", lambda _pid: ("error", None))
    monkeypatch.setattr(runner_mod, "_read_identity", lambda pid, **_kw: ("ok", (os.getuid(), "linux:100", argv)))
    rc = runner_mod.cleanup_managed_processes(service_root=service_root, runner=str(script))
    assert rc == 1
    assert sent == []

    # Case C: _collect_run_targets excludes reused leader_pid (tree & SID) and unrelated cross-session child.
    monkeypatch.setattr(runner_mod, "_open_pidfd", lambda _pid: ("ok", 778))
    run_records = {
        5000: runner_mod._ProcRecord(5000, os.getpid(), 5000, 5000, "linux:100", "bash", argv),
        5001: runner_mod._ProcRecord(5001, 5000, 5001, 5001, "linux:101", "python3", [sys.executable, "-c", "pass"]),
        5002: runner_mod._ProcRecord(5002, 1, 5000, 5000, "linux:102", "python3", [sys.executable, "-c", "pass"]),
    }
    monkeypatch.setattr(runner_mod, "_process_snapshot", lambda **_kw: run_records)
    monkeypatch.setattr(
        runner_mod,
        "_read_identity",
        lambda pid, **_kw: ("ok", (os.getuid(), run_records[pid].birth, run_records[pid].argv)),
    )
    targets = runner_mod._collect_run_targets(5000, "linux:100", "linux:200")
    assert set(targets) == {5000, 5002}
    assert 5001 not in targets
    assert sent == []


def test_cleanup_refuses_symlink_escape_to_foreign_home_and_unrelated_session(tmp_path):
    service_root = tmp_path / "home" / ".agentstack" / "mail-service"
    (service_root / "renders").mkdir(parents=True)
    foreign_root = tmp_path / "foreign" / ".agentstack" / "mail-service"
    foreign_render = foreign_root / "renders" / "f1"
    foreign_render.mkdir(parents=True)
    foreign_runner = foreign_render / "run-agentstack-mail.sh"
    foreign_runner.write_text("#!/bin/sh\nsleep 30\n", encoding="utf-8")
    foreign_runner.chmod(0o700)

    # Symlink traps inside service_root pointing out to foreign_root.
    escape_dir = service_root / "renders" / "escape_dir"
    escape_dir.symlink_to(foreign_render)
    escape_file_dir = service_root / "renders" / "escape_file"
    escape_file_dir.mkdir()
    escape_file = escape_file_dir / "run-agentstack-mail.sh"
    escape_file.symlink_to(foreign_runner)

    proc = subprocess.Popen(
        ["/bin/bash", str(foreign_runner)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    unrelated_session = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        time.sleep(0.2)
        for runner_arg in (str(escape_dir / "run-agentstack-mail.sh"), str(escape_file)):
            done = subprocess.run(
                [
                    sys.executable, str(LOG_RUNNER), "--cleanup",
                    "--service-root", str(service_root),
                    "--runner", runner_arg,
                    "--include-service",
                ],
                env=_isolated_env(tmp_path),
                capture_output=True, text=True, timeout=15,
            )
            assert done.returncode == 0, done.stderr
            assert proc.poll() is None, "symlink escape stopped a foreign Mail runner"
            assert unrelated_session.poll() is None
    finally:
        for p in (proc, unrelated_session):
            if p.poll() is None:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                p.wait(timeout=5)


def test_cleanup_detects_wrapperless_shebang_agentstack_mail_service_only_for_owned_env(tmp_path):
    service_root = tmp_path / "home" / ".agentstack" / "mail-service"
    venv_bin = service_root / "candidates" / "c1" / "venv" / "bin"
    venv_bin.mkdir(parents=True)
    py_link = venv_bin / "python"
    py_link.symlink_to(sys.executable)
    entry = venv_bin / "agentstack-mail-service"
    entry.write_text(
        f"#!{py_link}\nimport signal, time\nsignal.signal(signal.SIGTERM, lambda *_: exit(0))\ntime.sleep(30)\n",
        encoding="utf-8",
    )
    entry.chmod(0o700)

    owned_render = service_root / "renders" / "r1"
    owned_render.mkdir(parents=True)
    owned_env = owned_render / "service.env"
    owned_env.write_text("AGENTSTACK_MAIL_HTTP_PORT=0\n", encoding="utf-8")

    foreign_render = tmp_path / "other" / "mail-service" / "renders" / "r2"
    foreign_render.mkdir(parents=True)
    foreign_env = foreign_render / "service.env"
    foreign_env.write_text("AGENTSTACK_MAIL_HTTP_PORT=0\n", encoding="utf-8")

    owned_proc = subprocess.Popen(
        [str(entry), "foreground", "--env-file", str(owned_env)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
    )
    foreign_proc = subprocess.Popen(
        [str(entry), "foreground", "--env-file", str(foreign_env)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
    )
    try:
        time.sleep(0.3)
        assert owned_proc.poll() is None and foreign_proc.poll() is None
        done = subprocess.run(
            [
                sys.executable, str(LOG_RUNNER), "--cleanup",
                "--service-root", str(service_root),
                "--include-service",
            ],
            env=_isolated_env(tmp_path),
            capture_output=True, text=True, timeout=20,
        )
        assert done.returncode == 0, done.stderr
        assert owned_proc.poll() is not None, "wrapper-less shebang service was not stopped"
        assert foreign_proc.poll() is None, "foreign service.env process was stopped"
    finally:
        for p in (owned_proc, foreign_proc):
            if p.poll() is None:
                p.kill()
                p.wait(timeout=5)


def test_cleanup_returns_nonzero_when_enumeration_fails_and_setsid_checks_leader(tmp_path, monkeypatch):
    runner_mod = _load_log_runner()
    monkeypatch.setattr(runner_mod, "_process_snapshot", lambda **_kw: None)
    assert runner_mod.cleanup_managed_processes(service_root=tmp_path) == 1

    log = tmp_path / "mail.log"
    monkeypatch.setattr(sys, "argv", [str(LOG_RUNNER), str(log), sys.executable, "-c", "pass"])
    monkeypatch.setattr(os, "setsid", lambda: (_ for _ in ()).throw(PermissionError("denied")))
    monkeypatch.setattr(os, "getsid", lambda _pid: os.getpid() + 1)
    assert runner_mod.main() == 1


def test_stop_new_agent_mail_does_not_fallback_to_raw_kill_on_refusal(tmp_path):
    dummy = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        bindir = tmp_path / "bin"
        bindir.mkdir()
        (bindir / "agentstack-mailctl").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        (bindir / "agentstack-mailctl").chmod(0o755)
        pidfile = tmp_path / "agentstack-mail.pid"
        pidfile.write_text(f"{dummy.pid}\n/foreign/run-agentstack-mail.sh\n", encoding="utf-8")
        script = "\n".join([
            "set -u",
            f"BIN_DIR={shlex.quote(str(bindir))}",
            f"AGENT_MAIL_PIDFILE={shlex.quote(str(pidfile))}",
            "NATIVE_MAIL_ENV=/tmp/env",
            "NATIVE_MAIL_RUNNER=/tmp/run-agentstack-mail.sh",
            f"NATIVE_MAIL_SERVICE_ROOT={shlex.quote(str(tmp_path))}",
            "native_mailctl() { return 1; }",
            _installer_function("stop_new_agent_mail"),
            "stop_new_agent_mail",
        ])
        done = subprocess.run(["/bin/bash", "-c", script], capture_output=True, text=True, timeout=10)
        assert done.returncode == 1
        assert dummy.poll() is None, "stop_new_agent_mail fell back to raw kill after refusal"
        assert pidfile.exists()
    finally:
        if dummy.poll() is None:
            dummy.kill()
            dummy.wait(timeout=5)


def test_run_finally_sends_zero_signals_when_first_snapshot_already_sees_reused_leader(tmp_path, monkeypatch):
    """Even when the very first snapshot sees leader_pid stably reused at a new birth, send 0 signals."""
    runner_mod = _load_log_runner()
    sent: list[tuple[str, int, int]] = []
    real_close = os.close
    monkeypatch.setattr(runner_mod, "_open_pidfd", lambda pid: ("ok", 779))
    monkeypatch.setattr(os, "close", lambda fd: None if fd == 779 else real_close(fd))
    monkeypatch.setattr(signal, "pidfd_send_signal", lambda fd, sig: sent.append(("pidfd", fd, sig)), raising=False)
    monkeypatch.setattr(os, "kill", lambda pid, sig: sent.append(("kill", pid, sig)))
    monkeypatch.setattr(os, "killpg", lambda pgid, sig: sent.append(("killpg", pgid, sig)))

    class FakePopen:
        def __init__(self, *_a, **_kw):
            self.pid = 6000
            self.returncode = 0
            r_fd, w_fd = os.pipe()
            os.close(w_fd)
            self.stdout = os.fdopen(r_fd, "rb", buffering=0)

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            return self.returncode

    birth_calls = {"n": 0}

    def fake_birth_status(pid):
        if pid == 6000 and birth_calls["n"] == 0:
            birth_calls["n"] += 1
            return "ok", "linux:100"
        return "ok", "linux:200"

    reused_records = {
        6000: runner_mod._ProcRecord(6000, 1, 6000, 6000, "linux:200", "python3", [sys.executable, "-c", "pass"]),
        6001: runner_mod._ProcRecord(6001, 6000, 6000, 6000, "linux:201", "python3", [sys.executable, "-c", "pass"]),
    }

    def fake_identity(pid, **_kw):
        rec = reused_records.get(pid)
        if rec is not None:
            return "ok", (os.getuid(), rec.birth, rec.argv)
        return "ok", (os.getuid(), "linux:100", [sys.executable])

    monkeypatch.setattr(subprocess, "Popen", FakePopen)
    monkeypatch.setattr(runner_mod, "_read_birth_status", fake_birth_status)
    monkeypatch.setattr(runner_mod, "_read_identity", fake_identity)
    monkeypatch.setattr(runner_mod, "_process_snapshot", lambda **_kw: reused_records)

    monkeypatch.setattr(runner_mod.signal, "signal", lambda *_a: signal.SIG_DFL)
    directory = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        log = runner_mod.MailLog(directory, "agentstack-mail.log")
        assert runner_mod.run(log, [sys.executable, "-c", "pass"]) == 0
    finally:
        os.close(directory)
    assert sent == []


def test_cleanup_spares_unrelated_python_child_in_different_session_under_same_parent(tmp_path):
    """An unrelated Python child spawned into its own session under the managed wrapper must not be killed."""
    service_root = tmp_path / "home" / ".agentstack" / "mail-service"
    render = service_root / "renders" / "r1"
    render.mkdir(parents=True)
    unrelated_pidfile = tmp_path / "unrelated-python.pid"
    wrapper_pidfile = tmp_path / "wrapper.pid"
    script = render / "run-agentstack-mail.sh"
    script.write_text(
        "\n".join([
            "#!/bin/bash",
            f"echo $$ > {shlex.quote(str(wrapper_pidfile))}",
            f"{shlex.quote(sys.executable)} -c "
            + shlex.quote(
                f"import os, time; os.setsid(); open({str(unrelated_pidfile)!r}, 'w').write(str(os.getpid())); time.sleep(30)"
            )
            + " </dev/null >/dev/null 2>&1 &",
            "sleep 30",
        ]) + "\n",
        encoding="utf-8",
    )
    script.chmod(0o700)

    proc = subprocess.Popen(
        ["/bin/bash", str(script)],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
    )
    unrelated_pid = 0
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and (not unrelated_pidfile.exists() or not unrelated_pidfile.read_text().strip()):
            time.sleep(0.05)
        unrelated_pid = int(unrelated_pidfile.read_text().strip())
        assert _pid_exists(unrelated_pid)

        done = subprocess.run(
            [
                sys.executable, str(LOG_RUNNER), "--cleanup",
                "--service-root", str(service_root),
                "--runner", str(script),
                "--include-service",
            ],
            env=_isolated_env(tmp_path),
            capture_output=True, text=True, timeout=15,
        )
        assert done.returncode == 0, done.stderr
        assert proc.poll() is not None, "managed wrapper was not stopped"
        assert _pid_exists(unrelated_pid), "unrelated different-session Python child was killed"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        if unrelated_pid and _pid_exists(unrelated_pid):
            os.kill(unrelated_pid, signal.SIGKILL)


def test_cleanup_partial_acquire_error_nonzero_and_kern_procargs_strictness(tmp_path, monkeypatch):
    runner_mod = _load_log_runner()
    service_root = tmp_path / "mail-service"
    render = service_root / "renders" / "r1"
    render.mkdir(parents=True)
    script = render / "run-agentstack-mail.sh"
    script.write_text("#!/bin/sh\n", encoding="utf-8")
    script.chmod(0o700)

    argv = ["/bin/bash", str(script)]
    records = {
        7001: runner_mod._ProcRecord(7001, 1, 7001, 7001, "linux:100", "bash", argv),
        7002: runner_mod._ProcRecord(7002, 1, 7002, 7002, "linux:101", "bash", argv),
    }
    monkeypatch.setattr(runner_mod, "_process_snapshot", lambda **_kw: records)
    monkeypatch.setattr(
        runner_mod,
        "_acquire_handle",
        lambda pid, _b, _a=None: ("gone", None) if pid == 7001 else ("error", None),
    )
    # Even when one target is already gone, an unreadable/unverified target must fail non-zero.
    assert runner_mod.cleanup_managed_processes(service_root=service_root, runner=str(script)) == 1

    # Verify _darwin_arguments rejects missing trailing NUL on the argc-th argument.
    import ctypes, struct

    class FakeCDLL:
        def __init__(self, payload: bytes):
            self.payload = payload

        def sysctl(self, _mib, _n, buf, size_ptr, _new, _newlen):
            if buf is None:
                size_ptr._obj.value = len(self.payload)
                return 0
            ctypes.memmove(buf, self.payload, len(self.payload))
            size_ptr._obj.value = len(self.payload)
            return 0

    valid_payload = struct.pack("=i", 2) + b"/bin/bash\0\0arg0\0arg1\0"
    truncated_payload = struct.pack("=i", 2) + b"/bin/bash\0\0arg0\0arg1"
    monkeypatch.setattr(ctypes, "CDLL", lambda *_a, **_kw: FakeCDLL(valid_payload))
    assert runner_mod._darwin_arguments(123) == ["arg0", "arg1"]
    monkeypatch.setattr(ctypes, "CDLL", lambda *_a, **_kw: FakeCDLL(truncated_payload))
    assert runner_mod._darwin_arguments(123) is None


def test_darwin_run_stop_sends_sigterm_to_leader_once_with_zero_restarts(tmp_path, monkeypatch):
    """Darwin (no pidfd) normal stop after startup must deliver SIGTERM once to leader and never restart."""
    runner_mod = _load_log_runner()
    monkeypatch.setattr(runner_mod.sys, "platform", "darwin")
    monkeypatch.setattr(runner_mod, "_check_acl", lambda *_a: None)
    real_is_dir = Path.is_dir
    monkeypatch.setattr(Path, "is_dir", lambda self: False if str(self) == "/proc" else real_is_dir(self))
    monkeypatch.delattr(os, "pidfd_open", raising=False)

    leader_pid = 8100
    state = {"alive": True, "spawned": 0, "stop_triggered": False}
    sent: list[tuple[int, int]] = []
    handlers: dict[int, object] = {}
    r_fd, w_fd = os.pipe()
    os.write(w_fd, b"ready\n")

    class FakePopen:
        def __init__(self, *_a, **_kw):
            state["spawned"] += 1
            self.pid = leader_pid
            self.returncode = None
            self.stdout = os.fdopen(r_fd, "rb", buffering=0)

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            return self.returncode

    def fake_darwin_start(pid):
        if pid == leader_pid and state["alive"]:
            return "ok", "darwin:100.000000"
        return "gone", None

    def fake_subproc_run(cmd, **_kw):
        if cmd[:2] == ["/bin/ps", "-p"]:
            if not state["alive"]:
                return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{os.getuid()} S\n", stderr="")
        if cmd[:2] == ["/bin/ps", "-ww"]:
            if not state["alive"]:
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
            return subprocess.CompletedProcess(
                cmd, 0, stdout=f"{leader_pid} 1 {leader_pid} {os.getuid()} S bash\n", stderr="",
            )
        raise AssertionError(f"unexpected subprocess.run: {cmd}")

    def fake_kill(pid, sig):
        sent.append((pid, sig))
        if pid == leader_pid and sig == signal.SIGTERM:
            state["alive"] = False
            try:
                os.close(w_fd)
            except OSError:
                pass
            if fake_popen_ref["inst"] is not None:
                fake_popen_ref["inst"].returncode = 0

    fake_popen_ref: dict[str, FakePopen | None] = {"inst": None}

    def make_popen(*args, **kwargs):
        inst = FakePopen(*args, **kwargs)
        fake_popen_ref["inst"] = inst
        return inst

    def fake_signal(sig, fn):
        prev = handlers.get(sig, signal.SIG_DFL)
        handlers[sig] = fn
        return prev

    class FakeSelector:
        def __init__(self):
            self.fds: dict[int, object] = {}
            self.ticks = 0

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def register(self, fileobj, events):
            fd = fileobj if isinstance(fileobj, int) else fileobj.fileno()
            self.fds[fd] = type("Key", (), {"fd": fd})()

        def unregister(self, fileobj):
            fd = fileobj if isinstance(fileobj, int) else fileobj.fileno()
            self.fds.pop(fd, None)

        def get_map(self):
            return self.fds

        def select(self, _timeout=None):
            self.ticks += 1
            if not state["stop_triggered"] and self.ticks == 2:
                state["stop_triggered"] = True
                handlers[signal.SIGTERM](signal.SIGTERM, None)
            events = []
            if state["alive"] and r_fd in self.fds and self.ticks == 1:
                events.append((type("Key", (), {"fd": r_fd})(), 1))
            elif not state["alive"] and r_fd in self.fds:
                events.append((type("Key", (), {"fd": r_fd})(), 1))
            return events

    monkeypatch.setattr(subprocess, "Popen", make_popen)
    monkeypatch.setattr(subprocess, "run", fake_subproc_run)
    monkeypatch.setattr(runner_mod, "_darwin_process_start", fake_darwin_start)
    monkeypatch.setattr(runner_mod, "_darwin_arguments_status", lambda pid: ("ok", ["/bin/bash", "/tmp/run-agentstack-mail.sh"]) if pid == leader_pid and state["alive"] else ("gone", None))
    monkeypatch.setattr(os, "getsid", lambda pid: leader_pid if pid == leader_pid and state["alive"] else (_ for _ in ()).throw(ProcessLookupError()))
    monkeypatch.setattr(os, "kill", fake_kill)
    monkeypatch.setattr(signal, "signal", fake_signal)
    monkeypatch.setattr(runner_mod.selectors, "DefaultSelector", FakeSelector)

    directory = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        log = runner_mod.MailLog(directory, "agentstack-mail.log")
        assert runner_mod.run(log, ["/bin/bash", "/tmp/run-agentstack-mail.sh"]) == 0
    finally:
        os.close(directory)
        try:
            os.close(w_fd)
        except OSError:
            pass
    assert state["spawned"] == 1
    assert sent == [(leader_pid, signal.SIGTERM)]


def test_fresh_mode_spares_unrelated_cross_session_python_child_under_service(tmp_path):
    """Under fresh foreground service, stop fresh_cli serve match but spare unrelated Python child."""
    runner_mod = _load_log_runner()
    service_root = tmp_path / "home" / ".agentstack" / "mail-service"
    render = service_root / "renders" / "r1"
    venv_bin = tmp_path / "venv" / "bin"
    render.mkdir(parents=True)
    venv_bin.mkdir(parents=True)

    venv_py = venv_bin / "python3"
    venv_py.symlink_to(sys.executable)
    env_file = render / "service.env"
    env_file.write_text("AGENTSTACK_RUNTIME_MODE=fresh\n", encoding="utf-8")
    fresh_cfg = tmp_path / "fresh.json"
    other_cfg = tmp_path / "other.json"
    fresh_cfg.write_text("{}", encoding="utf-8")
    other_cfg.write_text("{}", encoding="utf-8")

    # Unit check of _is_managed_cross_session_child / _walk_descendants for fresh mode.
    svc_argv = [
        str(venv_py),
        str(venv_bin / "agentstack-mail-service"),
        "foreground",
        "--server-executable", str(venv_py),
        "--env-file", str(env_file),
        "--state-root", str(tmp_path / "state"),
        "--fresh-config", str(fresh_cfg),
        "--fresh-port", "19876",
    ]
    records = {
        100: runner_mod._ProcRecord(100, 1, 100, 100, "linux:10", "agentstack-mail", svc_argv),
        101: runner_mod._ProcRecord(
            101, 100, 101, 101, "linux:11", "python3",
            [str(venv_py), "-m", "agentstack_mail.fresh_cli", "serve", "--config", str(fresh_cfg), "--port", "19876"],
        ),
        102: runner_mod._ProcRecord(
            102, 100, 102, 102, "linux:12", "python3",
            [str(venv_py), "-m", "agentstack_mail.fresh_cli", "serve", "--config", str(other_cfg), "--port", "19876"],
        ),
        103: runner_mod._ProcRecord(
            103, 100, 103, 103, "linux:13", "python3",
            [sys.executable, "-c", "import time; time.sleep(30)"],
        ),
    }
    walked = runner_mod._walk_descendants(
        records,
        [100],
        restrict_cross_session=True,
        service_root=service_root,
        trusted_renders=service_root / "renders",
        exact_env=env_file,
        require_owned_env=True,
    )
    assert [rec.pid for rec in walked] == [100, 101]

    # Live process check: real service -> cross-session fresh child stopped, unrelated Python child spared.
    fresh_pidfile = tmp_path / "fresh.pid"
    unrelated_pidfile = tmp_path / "unrelated-under-service.pid"
    fake_pkg = tmp_path / "fake_site" / "agentstack_mail"
    fake_pkg.mkdir(parents=True)
    (fake_pkg / "__init__.py").write_text("", encoding="utf-8")
    (fake_pkg / "fresh_cli.py").write_text(
        f"import os, time; open({str(fresh_pidfile)!r}, 'w').write(str(os.getpid())); time.sleep(30)\n",
        encoding="utf-8",
    )
    fake_svc = venv_bin / "agentstack-mail-service"
    fake_svc.write_text(
        "\n".join([
            f"#!{venv_py}",
            "import signal, subprocess, sys, time",
            "srv = sys.argv[sys.argv.index('--server-executable') + 1]",
            "cfg = sys.argv[sys.argv.index('--fresh-config') + 1]",
            "port = sys.argv[sys.argv.index('--fresh-port') + 1]",
            f"env = dict(__import__('os').environ, PYTHONPATH={str(tmp_path / 'fake_site')!r})",
            "p1 = subprocess.Popen([srv, '-m', 'agentstack_mail.fresh_cli', 'serve', '--config', cfg, '--port', port], start_new_session=True, env=env)",
            f"subprocess.Popen([srv, '-c', {repr(f'import os, time; open({str(unrelated_pidfile)!r}, chr(119)).write(str(os.getpid())); time.sleep(30)')}], start_new_session=True)",
            "signal.signal(signal.SIGTERM, lambda *_a: (p1.terminate(), sys.exit(0)))",
            "time.sleep(30)",
        ]) + "\n",
        encoding="utf-8",
    )
    fake_svc.chmod(0o700)
    proc = subprocess.Popen(
        [
            str(fake_svc), "foreground",
            "--server-executable", str(venv_py),
            "--env-file", str(env_file),
            "--state-root", str(tmp_path / "state"),
            "--fresh-config", str(fresh_cfg),
            "--fresh-port", "19876",
        ],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
    )
    fresh_pid = 0
    unrelated_pid = 0
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not (
            fresh_pidfile.exists() and fresh_pidfile.read_text().strip()
            and unrelated_pidfile.exists() and unrelated_pidfile.read_text().strip()
        ):
            time.sleep(0.05)
        fresh_pid = int(fresh_pidfile.read_text().strip())
        unrelated_pid = int(unrelated_pidfile.read_text().strip())
        assert _pid_exists(fresh_pid)
        assert _pid_exists(unrelated_pid)

        done = subprocess.run(
            [sys.executable, str(LOG_RUNNER), "--cleanup", "--service-root", str(service_root), "--include-service"],
            env=_isolated_env(tmp_path),
            capture_output=True, text=True, timeout=15,
        )
        assert done.returncode == 0, done.stderr
        assert proc.poll() is not None, "managed service was not stopped"
        assert not _pid_exists(fresh_pid), "matched fresh_cli serve child was not stopped"
        assert _pid_exists(unrelated_pid), "unrelated cross-session Python child under service was killed"
    finally:
        for pid in (fresh_pid, unrelated_pid):
            if pid and _pid_exists(pid):
                os.kill(pid, signal.SIGKILL)
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_enumeration_and_run_errors_vs_esrch_and_unrelated_python(tmp_path, monkeypatch):
    """Unreadable strict candidates or run() cleanup errors fail non-zero; ESRCH and unrelated python do not."""
    runner_mod = _load_log_runner()
    service_root = tmp_path / "mail-service"
    service_root.mkdir(parents=True)

    # 1. Strict candidate with argv_error fails non-zero even when 0 confirmed roots;
    #    unrelated global python with argv_error does NOT block cleanup.
    strict_err_records = {
        7100: runner_mod._ProcRecord(7100, 1, 7100, 7100, "linux:10", "bash", None, argv_error=True),
    }
    monkeypatch.setattr(runner_mod, "_process_snapshot", lambda **_kw: strict_err_records)
    assert runner_mod.cleanup_managed_processes(service_root=service_root) == 1

    unrelated_py_err_records = {
        7101: runner_mod._ProcRecord(7101, 1, 7101, 7101, "linux:10", "python3", None, argv_error=True),
    }
    monkeypatch.setattr(runner_mod, "_process_snapshot", lambda **_kw: unrelated_py_err_records)
    assert runner_mod.cleanup_managed_processes(service_root=service_root) == 0

    # 2. _parse_linux_stat_status distinguishes gone (FileNotFoundError) from error (PermissionError).
    monkeypatch.setattr(
        Path,
        "read_bytes",
        lambda self: (_ for _ in ()).throw(FileNotFoundError("gone")) if str(self) == "/proc/999991/stat"
        else (_ for _ in ()).throw(PermissionError("denied")),
    )
    assert runner_mod._parse_linux_stat_status(999991) == ("gone", None)
    assert runner_mod._parse_linux_stat_status(999992) == ("error", None)

    # 3. run() propagates _collect_run_targets enumeration error as non-zero even when child returned 0.
    class FakePopen:
        def __init__(self, *_a, **_kw):
            self.pid = 7200
            self.returncode = 0
            r_fd, w_fd = os.pipe()
            os.close(w_fd)
            self.stdout = os.fdopen(r_fd, "rb", buffering=0)

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            return self.returncode

    monkeypatch.setattr(subprocess, "Popen", FakePopen)
    monkeypatch.setattr(runner_mod, "_read_birth_status", lambda _pid: ("ok", "linux:100"))
    monkeypatch.setattr(runner_mod, "_acquire_handle", lambda _pid, _b, _a=None: ("gone", None))
    monkeypatch.setattr(runner_mod, "_process_snapshot", lambda **_kw: None)
    monkeypatch.setattr(runner_mod.signal, "signal", lambda *_a: signal.SIG_DFL)

    directory = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        log = runner_mod.MailLog(directory, "agentstack-mail.log")
        assert runner_mod.run(log, ["/bin/true"]) == 1
        # When snapshot is gone/empty cleanly without errors, returncode 0 is preserved.
        monkeypatch.setattr(runner_mod, "_process_snapshot", lambda **_kw: {})
        assert runner_mod.run(log, ["/bin/true"]) == 0
    finally:
        os.close(directory)


def test_darwin_kinfo_szomb_is_immediately_gone(monkeypatch):
    """Unreaped Darwin SZOMB with matching birth must immediately report gone without timing out."""
    import ctypes
    import struct

    runner_mod = _load_log_runner()
    monkeypatch.setattr(runner_mod.sys, "platform", "darwin")
    real_is_dir = Path.is_dir
    monkeypatch.setattr(Path, "is_dir", lambda self: False if str(self) == "/proc" else real_is_dir(self))

    def build_kinfo(tv_sec: int, tv_usec: int, p_stat: int) -> bytes:
        buf = bytearray(64)
        struct.pack_into("=qi", buf, 0, tv_sec, tv_usec)
        buf[runner_mod._DARWIN_KINFO_P_STAT_OFFSET] = p_stat
        return bytes(buf)

    payload_ref = {"data": build_kinfo(1700000000, 123456, 2)}  # SRUN

    class FakeCDLL:
        def sysctl(self, _mib, _n, buf, size_ptr, _new, _newlen):
            data = payload_ref["data"]
            ctypes.memmove(buf, data, len(data))
            size_ptr._obj.value = len(data)
            return 0

    monkeypatch.setattr(ctypes, "CDLL", lambda *_a, **_kw: FakeCDLL())
    handle = runner_mod._TargetHandle(pid=9123, birth="darwin:1700000000.123456", argv=None)
    assert runner_mod._darwin_process_start(9123) == ("ok", "darwin:1700000000.123456")
    assert runner_mod._handle_status(handle) == "alive"

    # Same birth time, now transitioned to SZOMB (5): must report gone immediately.
    payload_ref["data"] = build_kinfo(1700000000, 123456, 5)
    assert runner_mod._darwin_process_start(9123) == ("gone", None)
    assert runner_mod._handle_status(handle) == "gone"
    assert runner_mod._wait_handles_gone([handle], 1.0, poll_interval=0.2) is True


def test_macos_framework_python_argv0_matching_and_negative_controls(tmp_path):
    """Framework Python argv[0] rewrites still verify managed venvs while rejecting other versions/scripts."""
    runner_mod = _load_log_runner()
    fw312 = tmp_path / "Library" / "Frameworks" / "Python.framework" / "Versions" / "3.12"
    fw312_bin = fw312 / "bin" / "python3"
    fw312_app = fw312 / "Resources" / "Python.app" / "Contents" / "MacOS" / "Python"
    fw311 = tmp_path / "Library" / "Frameworks" / "Python.framework" / "Versions" / "3.11"
    fw311_bin = fw311 / "bin" / "python3"
    fw311_app = fw311 / "Resources" / "Python.app" / "Contents" / "MacOS" / "Python"
    for p in (fw312_bin, fw312_app, fw311_bin, fw311_app):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("", encoding="utf-8")

    venv_bin = tmp_path / "venv" / "bin"
    venv_bin.mkdir(parents=True)
    venv_py = venv_bin / "python3"
    venv_py.symlink_to(fw312_bin)
    entry = venv_bin / "agentstack-mail-service"
    entry.write_text(f"#!{venv_py}\n", encoding="utf-8")

    other_bin = tmp_path / "other_venv" / "bin"
    other_bin.mkdir(parents=True)
    other_py = other_bin / "python3"
    other_py.symlink_to(fw311_bin)
    other_entry = other_bin / "agentstack-mail-service"
    other_entry.write_text(f"#!{other_py}\n", encoding="utf-8")

    escaped_entry = tmp_path / "escaped" / "agentstack-mail-service"
    escaped_entry.parent.mkdir(parents=True)
    escaped_entry.write_text(f"#!{fw312_bin}\n", encoding="utf-8")

    env_file = tmp_path / "service.env"
    fresh_cfg = tmp_path / "fresh.json"
    other_cfg = tmp_path / "other.json"
    for f in (env_file, fresh_cfg, other_cfg):
        f.write_text("", encoding="utf-8")

    # _parse_foreground_options accepts matching 3.12 Python.app argv[0] and rejects 3.11 / escaped shebangs.
    opts = runner_mod._parse_foreground_options([
        str(fw312_app), str(entry), "foreground",
        "--env-file", str(env_file),
        "--server-executable", str(venv_py),
        "--fresh-config", str(fresh_cfg),
        "--fresh-port", "19876",
    ])
    assert opts == (str(env_file), str(venv_py), str(fresh_cfg), "19876")
    assert runner_mod._parse_foreground_options([
        str(fw311_app), str(entry), "foreground", "--env-file", str(env_file),
    ]) is None
    assert runner_mod._parse_foreground_options([
        str(fw312_app), str(other_entry), "foreground", "--env-file", str(env_file),
    ]) is None
    assert runner_mod._parse_foreground_options([
        str(fw312_app), str(escaped_entry), "foreground", "--env-file", str(env_file),
    ]) is None

    # _matches_same_venv_python and _matches_fresh_server accept matching 3.12 Python.app + exact fresh args,
    # while rejecting unrelated scripts or mismatched versions/config/port.
    assert runner_mod._matches_same_venv_python(str(fw312_app), str(venv_py)) is True
    assert runner_mod._matches_same_venv_python(str(fw311_app), str(venv_py)) is False
    assert runner_mod._matches_same_venv_python("/usr/bin/python3", str(venv_py)) is False

    assert runner_mod._matches_fresh_server(
        [str(fw312_app), "-m", "agentstack_mail.fresh_cli", "serve", "--config", str(fresh_cfg), "--port", "19876"],
        str(venv_py), str(fresh_cfg), "19876",
    ) is True
    assert runner_mod._matches_fresh_server(
        [str(fw312_app), "-c", "import time; time.sleep(30)"],
        str(venv_py), str(fresh_cfg), "19876",
    ) is False
    assert runner_mod._matches_fresh_server(
        [str(fw312_app), "-m", "agentstack_mail.fresh_cli", "serve", "--config", str(other_cfg), "--port", "19876"],
        str(venv_py), str(fresh_cfg), "19876",
    ) is False
    assert runner_mod._matches_fresh_server(
        [str(fw311_app), "-m", "agentstack_mail.fresh_cli", "serve", "--config", str(fresh_cfg), "--port", "19876"],
        str(venv_py), str(fresh_cfg), "19876",
    ) is False

    # Same-version non-Python.app binary (arbitrary tail under Versions/3.12) must be rejected.
    other_tool_312 = fw312 / "Resources" / "OtherTool" / "Helper"
    other_tool_312.parent.mkdir(parents=True, exist_ok=True)
    other_tool_312.write_text("", encoding="utf-8")
    assert runner_mod._is_python_exe(str(other_tool_312)) is False
    other_py_312 = fw312 / "Resources" / "OtherTool" / "python_helper"
    other_py_312.write_text("", encoding="utf-8")
    for candidate_312 in (other_tool_312, other_py_312):
        assert runner_mod._parse_foreground_options([
            str(candidate_312), str(entry), "foreground", "--env-file", str(env_file),
        ]) is None
        assert runner_mod._matches_same_venv_python(str(candidate_312), str(venv_py)) is False
        assert runner_mod._matches_fresh_server(
            [str(candidate_312), "-m", "agentstack_mail.fresh_cli", "serve", "--config", str(fresh_cfg), "--port", "19876"],
            str(venv_py), str(fresh_cfg), "19876",
        ) is False

    # Missing entry even with adjacent venv python3, or broken/relative/sh shebang, must fail closed.
    missing_entry = venv_bin / "agentstack-mail-service-missing"
    assert runner_mod._entry_matches_interpreter(str(fw312_app), str(missing_entry)) is False
    assert runner_mod._parse_foreground_options([
        str(fw312_app), str(missing_entry), "foreground", "--env-file", str(env_file),
    ]) is None
    for idx, bad_head in enumerate(["", "#!\n", "#!python3\n", "#!/bin/sh\n"]):
        bad_entry = venv_bin / f"bad-{idx}-agentstack-mail-service"
        bad_entry.write_text(bad_head, encoding="utf-8")
        assert runner_mod._entry_matches_interpreter(str(fw312_app), str(bad_entry)) is False

    # Symlink and FIFO entry must be rejected quickly without following or blocking.
    sym_dir = tmp_path / "sym_venv" / "bin"
    sym_dir.mkdir(parents=True)
    sym_entry = sym_dir / "agentstack-mail-service"
    sym_entry.symlink_to(entry)
    assert runner_mod._shebang_interpreter(sym_entry) == ""
    assert runner_mod._entry_matches_interpreter(str(fw312_app), str(sym_entry)) is False

    fifo_dir = tmp_path / "fifo_venv" / "bin"
    fifo_dir.mkdir(parents=True)
    fifo_entry = fifo_dir / "agentstack-mail-service"
    os.mkfifo(fifo_entry)
    assert runner_mod._shebang_interpreter(fifo_entry) == ""
    assert runner_mod._entry_matches_interpreter(str(fw312_app), str(fifo_entry)) is False


def test_cleanup_skips_shebang_read_for_foreign_env_before_opening_fifo(tmp_path, monkeypatch):
    """cleanup_managed_processes must filter out foreign service.env before opening entry files."""
    runner_mod = _load_log_runner()
    owned_root = tmp_path / "owned" / "mail-service"
    owned_root.mkdir(parents=True)
    foreign_env = tmp_path / "foreign" / "renders" / "r1" / "service.env"
    foreign_env.parent.mkdir(parents=True)
    foreign_env.write_text("AGENTSTACK_MAIL_HTTP_PORT=0\n", encoding="utf-8")

    fw312_app = (
        tmp_path / "Library" / "Frameworks" / "Python.framework" / "Versions" / "3.12"
        / "Resources" / "Python.app" / "Contents" / "MacOS" / "Python"
    )
    fw312_app.parent.mkdir(parents=True)
    fw312_app.write_text("", encoding="utf-8")
    fifo_entry = tmp_path / "fifo_venv" / "bin" / "agentstack-mail-service"
    fifo_entry.parent.mkdir(parents=True)
    os.mkfifo(fifo_entry)

    records = {
        9200: runner_mod._ProcRecord(
            9200, 1, 9200, 9200, "linux:10", "python3",
            [str(fw312_app), str(fifo_entry), "foreground", "--env-file", str(foreign_env)],
        ),
    }
    monkeypatch.setattr(runner_mod, "_process_snapshot", lambda **_kw: records)
    monkeypatch.setattr(
        runner_mod,
        "_shebang_interpreter",
        lambda _path: (_ for _ in ()).throw(AssertionError("should not read entry when env is foreign")),
    )
    assert runner_mod.cleanup_managed_processes(service_root=owned_root, include_service=True) == 0


def test_run_short_lived_darwin_and_linux_teardown_races_preserve_zero_while_live_errors_fail(tmp_path, monkeypatch):
    """Short-lived exiting processes in teardown transitions must not flip exit 0 to 1, while live errors fail."""
    import ctypes
    import errno
    import struct

    runner_mod = _load_log_runner()

    # 1. Darwin P_WEXIT (0x2000) in KERN_PROC_PID reports gone, and KERN_PROCARGS2 size=0 during exit1 returns gone.
    monkeypatch.setattr(runner_mod.sys, "platform", "darwin")
    real_is_dir = Path.is_dir
    monkeypatch.setattr(Path, "is_dir", lambda self: False if str(self) == "/proc" else real_is_dir(self))

    def build_kinfo(tv_sec: int, tv_usec: int, p_flag: int, p_stat: int) -> bytes:
        buf = bytearray(64)
        struct.pack_into("=qi", buf, 0, tv_sec, tv_usec)
        struct.pack_into("=i", buf, runner_mod._DARWIN_KINFO_P_FLAG_OFFSET, p_flag)
        buf[runner_mod._DARWIN_KINFO_P_STAT_OFFSET] = p_stat
        return bytes(buf)

    kinfo_ref = {"data": build_kinfo(1700000000, 100, runner_mod._DARWIN_P_WEXIT, 2)}

    class FakeCDLL:
        def sysctl(self, mib, _n, buf, size_ptr, _new, _newlen):
            if mib[1] == 14:  # KERN_PROC_PID
                data = kinfo_ref["data"]
                if buf is not None:
                    ctypes.memmove(buf, data, len(data))
                size_ptr._obj.value = len(data)
                return 0
            # KERN_PROCARGS2 returns size 0 during exit teardown.
            size_ptr._obj.value = 0
            return 0

    monkeypatch.setattr(ctypes, "CDLL", lambda *_a, **_kw: FakeCDLL())
    assert runner_mod._darwin_process_start(9100) == ("gone", None)
    assert runner_mod._darwin_arguments_status(9100) == ("gone", None)
    # Fail-closed invariant: if the process is still alive (not P_WEXIT/SZOMB), KERN_PROCARGS2 failure is "error".
    kinfo_ref["data"] = build_kinfo(1700000000, 100, 0, 2)
    assert runner_mod._darwin_arguments_status(9100) == ("error", None)

    # 2. _read_identity(include_argv=False) skips KERN_PROCARGS2 when expected_argv is None;
    #    Darwin /bin/ps empty stdout checks _darwin_error_or_gone rather than blindly claiming gone.
    called_args = {"n": 0}
    monkeypatch.setattr(runner_mod, "_darwin_arguments_status", lambda _p: (called_args.__setitem__("n", called_args["n"] + 1) or ("error", None)))
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_kw: subprocess.CompletedProcess([], 0, stdout=f"{os.getuid()} S\n", stderr=""))
    assert runner_mod._read_identity(9100, include_argv=False) == ("ok", (os.getuid(), "darwin:1700000000.000100", None))
    assert called_args["n"] == 0
    for rc in (0, 1):
        monkeypatch.setattr(subprocess, "run", lambda *_a, rc=rc, **_kw: subprocess.CompletedProcess([], rc, stdout="", stderr=""))
        kinfo_ref["data"] = build_kinfo(1700000000, 100, 0, 2)  # alive -> empty ps output must fail-closed as error
        assert runner_mod._read_identity(9100, include_argv=False) == ("error", None)
        kinfo_ref["data"] = build_kinfo(1700000000, 100, runner_mod._DARWIN_P_WEXIT, 2)  # P_WEXIT -> gone
        assert runner_mod._read_identity(9100, include_argv=False) == ("gone", None)

    # 3. Linux ESRCH / ENOENT in _open_pidfd, _read_identity, _handle_status report gone cleanly.
    monkeypatch.setattr(runner_mod.sys, "platform", "linux")
    monkeypatch.setattr(Path, "is_dir", real_is_dir)
    monkeypatch.setattr(os, "pidfd_open", lambda _pid: (_ for _ in ()).throw(OSError(errno.ESRCH, "no proc")), raising=False)
    monkeypatch.setattr(signal, "pidfd_send_signal", lambda *_a: None, raising=False)
    assert runner_mod._open_pidfd(9101) == ("gone", None)
    assert runner_mod._handle_status(runner_mod._TargetHandle(9101, "linux:10", None)) == "gone"

    # 4. _collect_run_targets never acquires new handles or signals argv_error descendants (live -> error+0 signals, gone -> 0).
    sent_desc: list[tuple[int, int]] = []
    real_close = os.close
    monkeypatch.setattr(runner_mod, "_open_pidfd", lambda _p: ("ok", 790))
    monkeypatch.setattr(os, "close", lambda fd: None if fd == 790 else real_close(fd))
    monkeypatch.setattr(signal, "pidfd_send_signal", lambda fd, sig: sent_desc.append((fd, sig)), raising=False)
    monkeypatch.setattr(os, "kill", lambda pid, sig: sent_desc.append((pid, sig)))
    child_records = {
        9105: runner_mod._ProcRecord(9105, os.getpid(), 9105, 9105, "linux:10", "bash", ["/bin/bash", "/tmp/w.sh"]),
        9106: runner_mod._ProcRecord(9106, 9105, 9106, 9105, "linux:11", "python3", None, argv_error=True),
    }
    monkeypatch.setattr(runner_mod, "_process_snapshot", lambda **_kw: child_records)
    live_errs: list[int] = []
    monkeypatch.setattr(runner_mod, "_read_identity", lambda pid, **_kw: ("ok", (os.getuid(), child_records[pid].birth, child_records[pid].argv)))
    targets_live = runner_mod._collect_run_targets(9105, "linux:10", "linux:20", errors=live_errs)
    assert set(targets_live) == {9105} and 9106 not in targets_live and live_errs == [9106] and sent_desc == []

    gone_errs: list[int] = []
    monkeypatch.setattr(
        runner_mod,
        "_read_identity",
        lambda pid, **_kw: ("gone", None) if pid == 9106 else ("ok", (os.getuid(), child_records[pid].birth, child_records[pid].argv)),
    )
    targets_gone = runner_mod._collect_run_targets(9105, "linux:10", "linux:20", errors=gone_errs)
    assert set(targets_gone) == {9105} and 9106 not in targets_gone and gone_errs == [] and sent_desc == []

    # 5. run(): protect real signals, test P_WEXIT startup race, and test startup-ok -> finally collection transition.
    monkeypatch.setattr(runner_mod.signal, "signal", lambda *_a: signal.SIG_DFL)

    class FastPopen:
        def __init__(self, *_a, **_kw):
            self.pid = 9102
            self.polls = 0
            r_fd, w_fd = os.pipe()
            os.close(w_fd)
            self.stdout = os.fdopen(r_fd, "rb", buffering=0)

        def poll(self):
            self.polls += 1
            return None if self.polls <= 2 else 0

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(subprocess, "Popen", FastPopen)
    monkeypatch.setattr(runner_mod, "_parse_linux_stat_status", lambda _p: ("gone", None))
    directory = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        log = runner_mod.MailLog(directory, "agentstack-mail.log")
        # 5a: Child exited mid-startup (_read_birth_status=="gone", poll initially None) -> preserves 0.
        assert runner_mod.run(log, [sys.executable, "-c", "pass"]) == 0
        # 5b: Live unreadable stat while child is alive at startup -> fails non-zero.
        monkeypatch.setattr(runner_mod, "_parse_linux_stat_status", lambda _p: ("error", None))
        assert runner_mod.run(log, [sys.executable, "-c", "pass"]) == 1
        # 5c: Startup birth ok -> leader acquired -> exits cleanly -> finally collect runs:
        # live argv_error descendant fails non-zero with 0 signals; gone descendant preserves 0.
        run_child_records = {
            9102: runner_mod._ProcRecord(9102, os.getpid(), 9102, 9102, "linux:10", "python3", [sys.executable]),
            9103: runner_mod._ProcRecord(9103, 9102, 9103, 9102, "linux:11", "python3", None, argv_error=True),
        }
        monkeypatch.setattr(runner_mod, "_read_birth_status", lambda _p: ("ok", "linux:10"))
        monkeypatch.setattr(runner_mod, "_process_snapshot", lambda **_kw: run_child_records)
        monkeypatch.setattr(runner_mod, "_open_pidfd", lambda _p: ("ok", 790))
        monkeypatch.setattr(
            runner_mod,
            "_handle_status",
            lambda h: "gone" if h.pid == 9102 else "alive",
        )
        # Child 9103 live + argv_error=True -> 0 signals to 9103 and returns 1.
        leader_calls = {"n": 0}

        def transition_identity(pid, **_kw):
            if pid == 9102:
                leader_calls["n"] += 1
                if leader_calls["n"] == 1:
                    return ("ok", (os.getuid(), "linux:10", None))
                return ("gone", None)
            return ("ok", (os.getuid(), "linux:11", None))

        monkeypatch.setattr(runner_mod, "_read_identity", transition_identity)
        assert runner_mod.run(log, [sys.executable, "-c", "pass"]) == 1
        assert sent_desc == []
        # Same startup-ok -> finally path when 9103 is gone -> preserves 0 and 0 signals.
        leader_calls["n"] = 0
        monkeypatch.setattr(
            runner_mod,
            "_read_identity",
            lambda pid, **_kw: ("ok", (os.getuid(), "linux:10", None)) if (pid == 9102 and (leader_calls.__setitem__("n", leader_calls["n"] + 1) or leader_calls["n"] == 1)) else ("gone", None),
        )
        assert runner_mod.run(log, [sys.executable, "-c", "pass"]) == 0
        assert sent_desc == []
    finally:
        os.close(directory)


def test_run_short_lived_real_command_stress_iteration(tmp_path):
    """Repeated real executions of ultra-short-lived child commands must always return 0."""
    env = _isolated_env(tmp_path)
    log = tmp_path / "stress.log"
    for i in range(15):
        done = subprocess.run(
            [sys.executable, str(LOG_RUNNER), str(log), sys.executable, "-c", f"print('tick-{i}')"],
            env=env, capture_output=True, text=True, timeout=8,
        )
        assert done.returncode == 0, f"iteration {i} failed: {done.stderr}"
