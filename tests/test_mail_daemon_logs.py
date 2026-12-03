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
