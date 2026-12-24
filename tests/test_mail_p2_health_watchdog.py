"""Isolated HTTP and process checks for the managed Mail watchdog."""

from __future__ import annotations

from contextlib import contextmanager
import errno
import http.client
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
from types import SimpleNamespace
from unittest.mock import Mock

import psutil
import pytest

from agentstack_mail import service


PREFIX = "AGENTSTACK_MAIL_HEALTH_WATCHDOG"
LIVENESS = "/health/liveness"
SECRET = "synthetic-watchdog-secret"

STUB = r"""
import json
import os
from pathlib import Path
import signal
import socket
import socketserver
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

root = Path(os.environ["WATCHDOG_FIXTURE_DIR"])
mode = os.environ["WATCHDOG_FIXTURE_MODE"]
host = os.environ.get("WATCHDOG_FIXTURE_HOST", "127.0.0.1")
port = int(os.environ["AGENTSTACK_MAIL_HTTP_PORT"])
pid = os.getpid()

def record(event, **info):
    with (root / "events").open("a") as log:
        log.write(json.dumps(dict(event=event, pid=pid, at=time.monotonic(), **info)) + "\n")

events = root / "events"
first = not events.exists()
record("start")

def stop(*_):
    record("term")
    if mode != "ignore_term" and not (first and mode == "ignore"):
        raise SystemExit(0)

signal.signal(signal.SIGTERM, stop)
if first and mode == "ignore":
    child = subprocess.Popen([sys.executable, "-c",
                              "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(120)"])
    record("descendant", child=child.pid)
if not first and mode == "replacement_exits":
    raise SystemExit(9)
if mode in ("wait_for_term", "ignore_term"):
    record("ready")
    while not (root / "release").exists():
        time.sleep(0.025)
    raise SystemExit(0)
if mode == "slow":
    time.sleep(0.8)
if mode == "idle":
    while True:
        time.sleep(1)

class Health(BaseHTTPRequestHandler):
    probes = 0

    def log_message(self, *_):
        pass

    def do_GET(self):
        assert self.path == "/health/liveness"
        type(self).probes += 1
        number = self.probes
        hung = (mode == "stuck" or (mode == "transient" and number in (1, 2, 4, 5))
                or (first and mode in ("recover", "ignore", "replacement_exits")))
        record("probe", hung=hung, has_auth="Authorization" in self.headers)
        if hung:
            threading.Event().wait(120)
            return
        if mode == "unavailable":
            self.send_error(503)
            return
        self.send_response(204)
        self.send_header("X-Orrery-Mail-Pid", str(pid))
        self.end_headers()

class LoopbackHTTPServer(ThreadingHTTPServer):
    address_family = socket.AF_INET6 if host == "::1" else socket.AF_INET
    daemon_threads = True

    def server_bind(self):
        # HTTPServer resolves the bind address before it starts listening.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def unexpected_reverse_lookup(*_args, **_kwargs):
    raise AssertionError("the watchdog stub must bind without a reverse lookup")


socket.getfqdn = unexpected_reverse_lookup
with LoopbackHTTPServer((host, port), Health) as server:
    record("ready")
    server.serve_forever()
"""

SPAWN_FAILURES = """
import errno
import os
from pathlib import Path
import subprocess
import time

from agentstack_mail import service

record = Path(os.environ["WATCHDOG_FIXTURE_DIR"]) / "spawn-attempts"
remaining = int(os.environ["WATCHDOG_FIXTURE_SPAWN_ERRORS"])
original_popen = subprocess.Popen
attempts = 0

def spawn(*args, **kwargs):
    global attempts
    attempts += 1
    with record.open("a") as stream:
        stream.write(f"{time.monotonic()}\\n")
    if 1 < attempts <= 1 + remaining:
        raise OSError(errno.EAGAIN, os.environ["WATCHDOG_FIXTURE_ERROR_MESSAGE"])
    return original_popen(*args, **kwargs)

subprocess.Popen = spawn
service.main()
"""

GROUP_SIGNAL_EPERM = """
import errno
import os
from pathlib import Path

import psutil

from agentstack_mail import service

original_killpg = os.killpg
deny_zombie = os.environ["WATCHDOG_FIXTURE_KILLPG_EPERM"] == "zombie"

def killpg(pgid, signum):
    try:
        zombie = psutil.Process(pgid).status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return original_killpg(pgid, signum)
    if signum and zombie == deny_zombie:
        record = Path(os.environ["WATCHDOG_FIXTURE_DIR"]) / "signal-eperm"
        record.write_text(f"{pgid} {signum}")
        raise PermissionError(errno.EPERM, os.strerror(errno.EPERM))
    return original_killpg(pgid, signum)

os.killpg = killpg
service.main()
"""


def _running(pid):
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


def _unused_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _descendants(pid):
    try:
        return psutil.Process(pid).children(recursive=True)
    except psutil.NoSuchProcess:
        return []


class MailFixture:
    def __init__(self, root):
        self.root = root
        self.log = root / "supervisor.log"
        self.process = None

    def events(self, kind):
        path = self.root / "events"
        if not path.exists():
            return []
        return [event for line in path.read_text().splitlines()
                if (event := json.loads(line))["event"] == kind]

    def pids(self):
        return [event["pid"] for event in self.events("start")]

    def spawn_attempts(self):
        return [float(line) for line in (self.root / "spawn-attempts").read_text().splitlines()]

    def wait_for(self, predicate, timeout=8):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if value := predicate():
                return value
            if self.process is not None and self.process.poll() is not None:
                break
            time.sleep(0.025)
        pytest.fail(f"Mail condition did not arrive. Supervisor log:\n{self.log.read_text()}")


@contextmanager
def _mail(tmp_path, mode, *, port=None, settings=None, overrides=None, executable=None,
          spawn_errors=0, killpg_eperm=None):
    tmp_path.mkdir(exist_ok=True)
    fixture = MailFixture(tmp_path)
    port = _unused_port() if port is None else port
    state = tmp_path / "mail"
    (state / "archive").mkdir(parents=True)
    (state / "storage.sqlite3").touch()
    service_env = tmp_path / "service.env"
    values = {
        "AGENTSTACK_MAIL_AGENT_NAME_ENFORCEMENT_MODE": "passthrough",
        "AGENTSTACK_MAIL_HTTP_PORT": str(port),
        PREFIX: "1",
        f"{PREFIX}_START_GRACE": "0.5",
        f"{PREFIX}_INTERVAL": "0.12",
        f"{PREFIX}_TIMEOUT": "0.35",
        f"{PREFIX}_FAILURES": "3",
        f"{PREFIX}_COOLDOWN": "0.1",
        **(settings or {}),
    }
    service_env.write_text("".join(f"{key}={value}\n" for key, value in values.items()))
    stub = tmp_path / "fixture-server"
    stub.write_text(f"#!{sys.executable}\n{STUB}")
    stub.chmod(0o700)
    env = {
        "HOME": str(tmp_path),
        "PATH": os.environ["PATH"],
        "WATCHDOG_FIXTURE_DIR": str(tmp_path),
        "WATCHDOG_FIXTURE_MODE": mode,
        "AGENTSTACK_MAIL_HTTP_PORT": str(port),
        **(overrides or {}),
    }
    entry = ["-m", "agentstack_mail.service"]
    if spawn_errors:
        entry = ["-c", SPAWN_FAILURES]
        env["WATCHDOG_FIXTURE_SPAWN_ERRORS"] = str(spawn_errors)
        env["WATCHDOG_FIXTURE_ERROR_MESSAGE"] = SECRET
    elif killpg_eperm:
        entry = ["-c", GROUP_SIGNAL_EPERM]
        env["WATCHDOG_FIXTURE_KILLPG_EPERM"] = killpg_eperm
    args = [
        sys.executable, *entry, "foreground",
        "--server-executable", str(executable or stub),
        "--env-file", str(service_env), "--state-root", str(state),
    ]
    with fixture.log.open("wb") as log:
        fixture.process = subprocess.Popen(args, stdout=log, stderr=subprocess.STDOUT, env=env)
        try:
            yield fixture, port
        finally:
            owned = _descendants(fixture.process.pid)
            if fixture.process.poll() is None:
                fixture.process.terminate()
            try:
                fixture.process.wait(timeout=13)
            except subprocess.TimeoutExpired:
                owned += _descendants(fixture.process.pid)
                fixture.process.kill()
                fixture.process.wait(timeout=3)
                pytest.fail(f"Supervisor did not stop. Log:\n{fixture.log.read_text()}")
            finally:
                leaked = []
                for child in owned:
                    if child.is_running() and _running(child.pid):
                        leaked.append(child.pid)
                        child.kill()
                assert not leaked
                assert not [pid for pid in fixture.pids() if _running(pid)]


def test_healthy_mail_keeps_its_original_child(tmp_path):
    with _mail(tmp_path, "healthy", settings={f"{PREFIX}_START_GRACE": "2.0"}) as (mail, _):
        mail.wait_for(lambda: len(mail.events("probe")) >= 6)
        assert len(mail.pids()) == 1
        assert "mail_health_watchdog" not in mail.log.read_text()
    assert [event["pid"] for event in mail.events("term")] == mail.pids()


def test_healthy_probe_resets_transient_failures(tmp_path):
    with _mail(tmp_path, "transient") as (mail, _):
        mail.wait_for(lambda: len(mail.events("probe")) >= 8)
        assert len(mail.pids()) == 1
        log = mail.log.read_text()
        assert log.count("consecutive=1") == 2
        assert log.count("consecutive=2") == 2
        assert log.count("event=healthy") == 2
        assert "event=restart" not in log


def test_startup_grace_lets_a_slow_boot_finish(tmp_path):
    grace = 1.5
    settings = {f"{PREFIX}_START_GRACE": str(grace)}
    with _mail(tmp_path, "slow", settings=settings) as (mail, _):
        mail.wait_for(lambda: len(mail.events("probe")) >= 3)
        first_probe = mail.events("probe")[0]
        ready = mail.events("ready")[0]
        # The child records start after exec. Allow scheduling and Python startup
        # time while still checking that the full slow startup passed untouched.
        assert first_probe["at"] >= ready["at"]
        assert len(mail.pids()) == 1
        assert "event=probe_failed" not in mail.log.read_text()


def test_stalled_child_is_replaced_and_shutdown_reaps_its_replacement(tmp_path):
    overrides = {
        "AGENTSTACK_MAIL_HTTP_BEARER_TOKEN": SECRET,
        "HTTP_PROXY": "http://127.0.0.1:1",
    }
    with _mail(tmp_path, "recover", overrides=overrides) as (mail, _):
        mail.wait_for(lambda: sum(not event["hung"] for event in mail.events("probe")) >= 4)
        old, replacement = mail.pids()
        assert not _running(old)
        log = mail.log.read_text()
        assert "reason=timeout consecutive=3" in log
        assert log.count("event=restart") == 1
        assert SECRET not in log
        assert all(not event["has_auth"] for event in mail.events("probe"))
        for pid in (mail.process.pid, replacement):
            assert not any(SECRET in arg for arg in psutil.Process(pid).cmdline())
    assert [event["pid"] for event in mail.events("term")] == [old, replacement]


def test_permanently_hung_child_hits_cooldown_then_circuit_breaker(tmp_path):
    # Three timed-out probes, their intervals and the startup grace consume
    # about 1.8 seconds before a replacement reaches the cooldown check.
    cooldown = 2.5
    settings = {f"{PREFIX}_COOLDOWN": str(cooldown), f"{PREFIX}_MAX_RESTARTS": "2"}
    with _mail(tmp_path, "stuck", settings=settings) as (mail, _):
        mail.wait_for(lambda: "event=circuit_open" in mail.log.read_text(), timeout=12)
        attempts = mail.events("term")
        assert len(attempts) == 2
        assert attempts[1]["at"] - attempts[0]["at"] >= cooldown - 0.03
        probes = len(mail.events("probe"))
        mail.wait_for(lambda: len(mail.events("probe")) >= probes + 7)
        assert len(mail.pids()) == 3
        log = mail.log.read_text()
        assert log.count("event=circuit_open") == 1
        assert log.count("event=restart") == 2
        assert "event=cooldown" in log


@pytest.mark.parametrize("killpg_eperm", [None, "zombie"])
def test_exiting_replacement_does_not_reset_the_supervisors_budget(tmp_path, killpg_eperm):
    with _mail(tmp_path, "replacement_exits", killpg_eperm=killpg_eperm) as (mail, _):
        mail.wait_for(lambda: "reason=child_exited" in mail.log.read_text())
        assert len(mail.pids()) == 2
        assert "event=circuit_open" in mail.log.read_text()
        if killpg_eperm:
            assert (tmp_path / "signal-eperm").read_text() == f"{mail.pids()[-1]} {signal.SIGTERM}"
        assert not any(_running(pid) for pid in mail.pids())
        assert mail.process.poll() is None


@pytest.mark.parametrize("has_live_member", [False, True])
def test_signal_process_group_only_ignores_eperm_without_live_members(monkeypatch, has_live_member):
    pgid = 100
    denied = PermissionError(errno.EPERM, "group signal denied")
    killpg, kill = Mock(side_effect=denied), Mock()
    live = Mock(return_value=has_live_member)
    monkeypatch.setattr(service, "os", SimpleNamespace(killpg=killpg, kill=kill))
    monkeypatch.setattr(service, "_group_has_live_member", live)

    if has_live_member:
        with pytest.raises(PermissionError) as raised:
            service._signal_process_group(pgid, signal.SIGTERM)
        assert raised.value is denied
    else:
        service._signal_process_group(pgid, signal.SIGTERM)
    killpg.assert_called_once_with(pgid, signal.SIGTERM)
    live.assert_called_once_with(pgid)
    kill.assert_not_called()


@pytest.mark.parametrize("signum,mode", [(signal.SIGTERM, "wait_for_term"),
                                        (signal.SIGINT, "ignore_term")])
@pytest.mark.parametrize("watchdog_enabled", ["0", "1"])
def test_shutdown_reaps_child_after_signal_permission_error(tmp_path, signum, mode, watchdog_enabled):
    settings = {f"{PREFIX}_START_GRACE": "30"}
    with _mail(tmp_path, mode, settings=settings, overrides={PREFIX: watchdog_enabled},
               killpg_eperm="live") as (mail, _):
        try:
            mail.wait_for(lambda: mail.events("ready"))
            pid, = mail.pids()
            mail.process.send_signal(signum)
            record = tmp_path / "signal-eperm"
            mail.wait_for(lambda: record.read_text() if record.exists() else "")
            assert record.read_text() == f"{pid} {signum}"
            assert mail.process.wait(timeout=8) == 1
            assert "Operation not permitted" in mail.log.read_text()
            assert [event["pid"] for event in mail.events("term")] == [pid]
            assert not psutil.pid_exists(pid)
        finally:
            (tmp_path / "release").touch()


def test_caller_can_disable_watchdog_enabled_in_service_env(tmp_path):
    with _mail(tmp_path, "stuck", overrides={PREFIX: "0"}) as (mail, _):
        mail.wait_for(lambda: mail.events("ready"))
        time.sleep(1)
        assert not mail.events("probe")
        assert len(mail.pids()) == 1
        assert "mail_health_watchdog" not in mail.log.read_text()


def test_restart_never_signals_the_foreign_listener(tmp_path):
    with _mail(tmp_path / "foreign", "healthy", overrides={PREFIX: "0"}) as (foreign, port):
        foreign.wait_for(lambda: foreign.events("ready"))
        with _mail(tmp_path / "owned", "idle", port=port) as (owned, _):
            owned.wait_for(lambda: len(owned.pids()) == 2)
            assert "reason=unexpected_response" in owned.log.read_text()
            assert len(foreign.pids()) == 1 and _running(foreign.pids()[0])
            assert not foreign.events("term")


@pytest.mark.parametrize("ipv4_response", ["healthy", "unavailable", "stuck"])
def test_localhost_probes_ipv6_after_an_unsuccessful_ipv4_probe(tmp_path, ipv4_response):
    try:
        with socket.socket(socket.AF_INET6) as listener:
            listener.bind(("::1", 0))
    except OSError:
        pytest.skip("IPv6 loopback is unavailable")

    with _mail(tmp_path / "ipv4", ipv4_response, overrides={PREFIX: "0"}) as (ipv4, port):
        ipv4.wait_for(lambda: ipv4.events("ready"))
        settings = {
            "AGENTSTACK_MAIL_HTTP_HOST": "localhost",
            f"{PREFIX}_TIMEOUT": "0.7",
            # Give the IPv6 stub time to import and bind under parallel CI load.
            f"{PREFIX}_START_GRACE": "2.0",
        }
        with _mail(tmp_path / "ipv6", "healthy", port=port, settings=settings,
                   overrides={"WATCHDOG_FIXTURE_HOST": "::1"}) as (ipv6, _):
            ipv6.wait_for(lambda: ipv6.events("ready"))
            ipv6.wait_for(lambda: len(ipv6.events("probe")) >= 5)
            assert len(ipv4.events("probe")) >= 5
            assert len(ipv6.pids()) == 1
            assert "event=probe_failed" not in ipv6.log.read_text()
            assert not ipv4.events("term")


def test_failed_spawns_use_the_restart_budget_and_cooldown(tmp_path):
    cooldown = 0.65
    settings = {f"{PREFIX}_COOLDOWN": str(cooldown), f"{PREFIX}_MAX_RESTARTS": "2"}
    with _mail(tmp_path, "recover", settings=settings, spawn_errors=5) as (mail, _):
        mail.wait_for(lambda: "event=circuit_open" in mail.log.read_text())
        _, first, second = mail.spawn_attempts()
        assert second - first >= cooldown
        assert time.monotonic() - second >= cooldown
        time.sleep(cooldown)
        assert mail.spawn_attempts()[-1] == second
        assert len(mail.pids()) == 1 and not _running(mail.pids()[0])
        assert mail.process.poll() is None
        log = mail.log.read_text()
        assert log.count("event=spawn_failed") == 2
        assert "event=circuit_open attempts=2 reason=spawn_failed" in log
        assert SECRET not in log


def test_replacement_can_start_after_a_spawn_failure(tmp_path):
    with _mail(tmp_path, "recover", spawn_errors=1) as (mail, _):
        mail.wait_for(lambda: sum(not event["hung"] for event in mail.events("probe")) >= 3)
        assert len(mail.spawn_attempts()) == 3
        assert len(mail.pids()) == 2
        assert mail.log.read_text().count("event=spawn_failed") == 1


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_shutdown_interrupts_spawn_failure_cooldown(tmp_path, signum):
    settings = {f"{PREFIX}_COOLDOWN": "15"}
    with _mail(tmp_path, "recover", settings=settings, spawn_errors=5) as (mail, _):
        mail.wait_for(lambda: "event=spawn_failed" in mail.log.read_text())
        mail.process.send_signal(signum)
        assert mail.process.wait(timeout=2) == 256 - signum
        assert len(mail.spawn_attempts()) == 2
        assert not any(_running(pid) for pid in mail.pids())


def test_restart_escalates_only_after_grace_for_a_child_ignoring_term(tmp_path):
    with _mail(tmp_path, "ignore") as (mail, _):
        mail.wait_for(lambda: any(not event["hung"] for event in mail.events("probe")), timeout=18)
        old, replacement = mail.events("start")
        term = mail.events("term")[0]
        assert term["pid"] == old["pid"]
        assert replacement["at"] - term["at"] >= 9.9
        assert not _running(old["pid"])
        assert not _running(mail.events("descendant")[0]["child"])
        assert "event=escalate" in mail.log.read_text()


def test_real_mail_serves_liveness_from_the_managed_child(tmp_path):
    executable = Path(sys.executable).with_name("agentstack-mail")
    # A busy runner can spend many seconds importing the real Mail. Keep the
    # watchdog out of this test: its restarts are covered with stub servers.
    settings = {f"{PREFIX}_START_GRACE": "300"}
    with _mail(tmp_path, "unused", settings=settings, executable=executable) as (mail, port):
        def probe():
            children = _descendants(mail.process.pid)
            if not children:
                return None
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    pass
            except OSError:
                return None
            local = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
            try:
                local.request("GET", LIVENESS)
                response = local.getresponse()
                assert response.status == 204
                assert response.getheader("X-Orrery-Mail-Pid") == str(children[0].pid)
                assert response.read() == b""
                return children[0].pid
            finally:
                local.close()

        pid = mail.wait_for(probe, timeout=90)
        assert LIVENESS not in mail.log.read_text()
    assert not _running(pid)


def test_invalid_watchdog_values_keep_the_safe_defaults():
    settings = {PREFIX: "1", f"{PREFIX}_FAILURES": "1", f"{PREFIX}_TIMEOUT": "nan"}
    watchdog = service._watchdog_config(settings, "127.0.0.1", 12345)
    assert watchdog is not None and watchdog.failures == 3 and watchdog.timeout == 2


@pytest.mark.parametrize("host", ["::1%lo0", "::1%lo\x00", "::1\x00"])
def test_watchdog_rejects_loopback_with_zone_id_or_nul(host):
    assert service._watchdog_config({PREFIX: "1"}, host, 12345) is None
