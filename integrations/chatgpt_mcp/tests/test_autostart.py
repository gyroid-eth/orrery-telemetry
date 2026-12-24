"""`autostart on/off/status` with a temporary HOME and a fake service manager."""
import contextlib
import json
import os
from pathlib import Path
import plistlib
import socket
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from orrery_chatgpt_mcp import autostart, dot_events, dot_server, server
from test_readonly import AGENTS_INSTANCE, LEGACY_INSTANCE, fake_http_server

ROOT = Path(__file__).resolve().parents[3]
SECRET = "S" * 43


@contextlib.contextmanager
def listener():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        yield sock.getsockname()[1]


@pytest.fixture(params=[False, True], ids=["systemd", "launchd"])
def world(request, tmp_path, monkeypatch):
    home = tmp_path / "home"
    state = tmp_path / 'my "100%" bridge'
    state.mkdir(mode=0o700)
    home.mkdir()
    for key in list(os.environ):
        if key.startswith(("ORRERY_", "AGENTSTACK_")):
            monkeypatch.delenv(key)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(autostart, "MAC", request.param)
    with listener() as port:
        pass
    monkeypatch.setenv("ORRERY_MCP_MODE", "legacy")
    monkeypatch.setenv("ORRERY_MCP_STATE_DIR", str(state))
    monkeypatch.setenv("ORRERY_MCP_PORT", str(port))
    (state / "pairing.json").write_text(json.dumps({"secret": SECRET}))
    (state / "pairing.json").chmod(0o600)
    calls = []

    def call(*args, check=True):
        calls.append(args)
        return subprocess.CompletedProcess(args, 113 if "print" in args else 0, "", "")

    monkeypatch.setattr(autostart, "_call", call)
    monkeypatch.setattr(autostart.time, "sleep", lambda _: None)
    with fake_http_server({"/api/version": LEGACY_INSTANCE, "/api/agents?days=30": AGENTS_INSTANCE}) as dashboard:
        monkeypatch.setenv("ORRERY_MCP_DASHBOARD_URL", f"http://127.0.0.1:{dashboard}")
        yield {"state": state.resolve(), "calls": calls, "port": port, "home": home}


def test_on_saves_the_settings_privately_and_off_removes_everything(world, monkeypatch, capsys):
    monkeypatch.setenv("AGENTSTACK_TEST_TOKEN", SECRET)
    autostart.main(["on", "chatgpt"])
    row = json.loads(capsys.readouterr().out)
    assert row["port"] == world["port"] and row["listening"] is False and row["stale"] is False
    (state, unit), = autostart.installed().items()
    assert state == world["state"]
    conf = state / "autostart.json"
    assert {path.stat().st_mode & 0o777 for path in (conf, unit)} == {0o600}
    assert SECRET not in conf.read_text() + unit.read_text()
    assert "ORRERY_MCP_PORT" not in unit.read_text()
    if autostart.MAC:
        job = plistlib.loads(unit.read_bytes())
        assert job["KeepAlive"] == {"SuccessfulExit": False} and job["ThrottleInterval"] >= 300
    else:
        text = unit.read_text()
        assert "StartLimitBurst=5" in text and "Restart=on-failure" in text
        assert '100%%' in text and '\\"' in text
    assert autostart.main(["off"]) == 0
    assert not unit.exists() and not conf.exists()
    assert (state / "pairing.json").exists()
    assert autostart.main(["status"]) == 0


def test_on_refuses_a_failed_check_and_a_server_started_by_hand(world, monkeypatch, capsys):
    with listener() as port:
        monkeypatch.setenv("ORRERY_MCP_PORT", str(port))
        assert autostart.main(["on", "chatgpt"]) == 2
        assert "is in use" in capsys.readouterr().err
    (world["state"] / "pairing.json").unlink()
    assert autostart.main(["on", "dot"]) == 2
    assert autostart.installed() == {} and world["calls"] == []


@contextlib.contextmanager
def served(handler, port=0):
    with ThreadingHTTPServer(("127.0.0.1", port), handler) as service:
        threading.Thread(target=service.serve_forever, daemon=True).start()
        try:
            yield service.server_address[1]
        finally:
            service.shutdown()


@pytest.fixture
def status(world, monkeypatch, capsys):
    autostart.main(["on", "dot"])
    capsys.readouterr()
    word = "running" if autostart.MAC else "active"

    def ask(port, state=word):
        saved = world["state"] / "autostart.json"
        conf = json.loads(saved.read_text())
        conf["env"]["ORRERY_MCP_PORT"] = str(port)
        saved.write_text(json.dumps(conf))
        monkeypatch.setattr(autostart, "_state", lambda unit: state)
        code = autostart.main(["status"])
        row = json.loads(capsys.readouterr().out)
        assert code == (0 if row["ok"] else 1)
        return row

    return ask


def test_status_reports_what_the_running_adapter_says(world, status):
    for read_only in (True, False):
        gateway = dot_server.DotGateway(dot_server.Config.from_env(), events_enabled=False,
                                        tool_provider=SimpleNamespace(read_only=read_only))
        with served(dot_server.handler(gateway), world["port"]) as port:
            for paused in (False, True):  # A pause is the user's choice, not a fault.
                dot_events.set_pause(world["state"], paused)
                row = status(port)
                assert (row["ok"], row["read_only"], row["paused"]) == (True, read_only, paused)
            assert status(port, "inactive")["ok"] is False  # Someone else's server.
        dot_events.set_pause(world["state"], False)
    with served(server.handler(server.Gateway(server.Config.from_env())), world["port"]) as port:
        row = status(port)
    assert (row["ok"], row["read_only"], row["paused"], row["waiting"]) == (True, True, None, False)


def test_status_does_not_call_a_hung_or_foreign_server_healthy(status):
    with listener() as port:  # Accepts, never answers.
        row = status(port)
    assert row["listening"] and not row["ok"] and row["read_only"] is None
    with dashboard(lambda path: (200, {"ok": True, "read_only": True})) as port:
        assert status(port)["ok"] is False


def test_status_tells_waiting_for_the_dashboard_from_a_stopped_service(world, status):
    row = status(world["port"])
    assert row["waiting"] and not row["ok"] and not row["listening"]
    assert status(world["port"], "failed")["waiting"] is False


def test_two_state_directories_get_two_services_and_never_share_a_unit(world, monkeypatch, tmp_path):
    autostart.main(["on", "chatgpt"])
    for name in ("muse", 'elsewhere/my "100%" bridge'):
        other = tmp_path / name
        other.mkdir(mode=0o700, parents=True)
        (other / "pairing.json").write_bytes((world["state"] / "pairing.json").read_bytes())
        (other / "pairing.json").chmod(0o600)
        monkeypatch.setenv("ORRERY_MCP_STATE_DIR", str(other))
        assert autostart.main(["on", "chatgpt"]) == (1 if name == "muse" else 2)
    assert set(autostart.installed()) == {world["state"], (tmp_path / "muse").resolve()}


def test_the_service_becomes_the_adapter_or_leaves_a_running_one_alone(world, monkeypatch):
    autostart.main(["on", "dot"])
    monkeypatch.setenv("AGENTSTACK_LEAK", "1")
    ran = []
    monkeypatch.setattr(autostart.os, "execve", lambda *args: ran.append(args))
    monkeypatch.chdir(world["home"])
    autostart.main(["run", str(world["state"])])
    (_, argv, env), = ran
    assert argv == [sys.executable, "-m", "orrery_chatgpt_mcp.dot_server", "serve"]
    assert env["ORRERY_MCP_STATE_DIR"] == str(world["state"]) and "AGENTSTACK_LEAK" not in env
    saved = world["state"] / "autostart.json"
    conf = json.loads(saved.read_text())
    assert not autostart._stale(conf, saved.stat().st_mtime)
    assert autostart._stale(conf, 0)  # the checkout is newer than that start
    with listener() as port:
        conf["env"]["ORRERY_MCP_PORT"] = str(port)
        (world["state"] / "autostart.json").write_text(json.dumps(conf))
        assert autostart.main(["run", str(world["state"])]) == 0
    assert len(ran) == 1


@pytest.mark.parametrize("installed_copy", [False, True])
@pytest.mark.parametrize("own", [True, False])
def test_uninstall_removes_only_the_service_of_that_install(tmp_path, own, installed_copy):
    linux = sys.platform != "darwin"
    home, state, install = tmp_path / "home", tmp_path / "bridge", tmp_path / "home/.agentstack"
    units = home / (".config/systemd/user" if linux else "Library/LaunchAgents")
    for folder in (units, state, install / "bin"):
        folder.mkdir(parents=True)
    (install / "install-state.json").write_text(json.dumps(
        {"install_dir": str(install), "services": [], "owned_files": [], "owned_dirs": [], "purge_paths": []}))
    (state / "autostart.json").write_text(json.dumps({"home": str(install if own else tmp_path / "other")}))
    script = str(Path(autostart.__file__))
    unit = units / ("org.orrery.mcp.bridge" + (".service" if linux else ".plist"))
    unit.write_bytes(f'{autostart.MARK}{json.dumps(str(state))}\nExecStart=:"python" "{script}"\n'.encode() if linux
                     else plistlib.dumps({"ProgramArguments": ["python", script, "run", str(state)]}))
    fake = tmp_path / "bin"
    fake.mkdir()
    for name in ("systemctl", "launchctl"):
        (fake / name).write_text(f'#!/bin/sh\necho "$*" >> {tmp_path}/calls\n[ "$1" != print ]\n')
        (fake / name).chmod(0o755)
    uninstall = ROOT / "scripts/uninstall.sh"
    if installed_copy:  # install.sh keeps this copy, away from the checkout
        copy = install / "bin/agentstack-uninstall"
        copy.write_bytes(uninstall.read_bytes())
        (install / "bin/lib").symlink_to(ROOT / "bin/lib")
        uninstall = copy
    env = {"HOME": str(home), "PATH": f"{fake}:{Path(sys.executable).parent}:/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"}
    done = subprocess.run(["/bin/bash", str(uninstall)], env=env, cwd=home, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=60)
    assert unit.exists() is not own, done.stdout + done.stderr
    assert (state / "autostart.json").exists() is not own
    if own:
        assert "org.orrery.mcp.bridge" in (tmp_path / "calls").read_text()


@pytest.mark.skipif(sys.platform == "darwin", reason="systemd")
def test_uninstall_finishes_when_the_service_cannot_be_removed(tmp_path):
    home, state = tmp_path / "home", tmp_path / "bridge"
    install, units = home / ".agentstack", home / ".config/systemd/user"
    for folder in (install, state, units / "org.orrery.mcp.bridge.service.d"):
        folder.mkdir(parents=True)
    owned = install / "owned"
    owned.write_text("x")
    (install / "install-state.json").write_text(json.dumps(
        {"install_dir": str(install), "services": [], "owned_files": [str(owned)], "owned_dirs": [], "purge_paths": []}))
    (state / "autostart.json").write_text(json.dumps({"home": str(install)}))
    unit = units / "org.orrery.mcp.bridge.service"
    unit.write_text(f'{autostart.MARK}{json.dumps(str(state))}\nExecStart=:"python" "{autostart.__file__}"\n')
    fake = tmp_path / "bin"
    fake.mkdir()
    (fake / "systemctl").write_text("#!/bin/sh\necho no bus >&2\nexit 1\n")
    (fake / "systemctl").chmod(0o755)
    env = {"HOME": str(home), "PATH": f"{fake}:{Path(sys.executable).parent}:/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1"}
    done = subprocess.run(["/bin/bash", str(ROOT / "scripts/uninstall.sh")], env=env, cwd=home, stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert not owned.exists() and unit.exists()
    assert f"could not remove {unit}" in done.stderr


@contextlib.contextmanager
def dashboard(reply):
    """`reply(path)` -> (status, payload); it may sleep first."""
    class Api(BaseHTTPRequestHandler):
        def do_GET(self):
            status, payload = reply(self.path)
            body = json.dumps(payload).encode()
            with contextlib.suppress(OSError):
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Api) as service:
        threading.Thread(target=service.serve_forever, daemon=True).start()
        try:
            yield service.server_address[1]
        finally:
            service.shutdown()


def test_a_dashboard_slower_than_the_usual_limit_does_not_fail_the_start(tmp_path):
    def slow(path):
        if path == "/api/version":
            return 200, LEGACY_INSTANCE
        time.sleep(6)  # The adapter gives up after 5 s when started by hand.
        return 200, AGENTS_INSTANCE

    running = {}
    with dashboard(slow) as upstream:
        try:
            for entry in autostart.ENTRIES:
                state = tmp_path / entry
                state.mkdir(mode=0o700)
                (state / "pairing.json").write_text(json.dumps({"secret": SECRET}))
                (state / "pairing.json").chmod(0o600)
                with listener() as port:
                    pass
                (state / "autostart.json").write_text(json.dumps({"entry": entry, "env": {
                    "ORRERY_MCP_MODE": "legacy", "ORRERY_MCP_STATE_DIR": str(state), "ORRERY_MCP_PORT": str(port),
                    "ORRERY_MCP_DASHBOARD_URL": f"http://127.0.0.1:{upstream}",
                    "PYTHONPATH": str(ROOT / "integrations/chatgpt_mcp/src")}}))
                running[port] = subprocess.Popen(
                    [sys.executable, autostart.__file__, "run", str(state)], stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT, text=True, env={"HOME": str(tmp_path), "PATH": os.environ["PATH"]})
            deadline = time.monotonic() + 40
            waiting = set(running)
            while waiting and time.monotonic() < deadline and all(p.poll() is None for p in running.values()):
                waiting -= {port for port in waiting if autostart._listening(port)}
                time.sleep(0.1)
        finally:
            for process in running.values():
                process.terminate()
            output = [process.communicate(timeout=20)[0] for process in running.values()]
    assert not waiting, output


def test_an_unready_dashboard_is_waited_for_without_a_failed_start(world, monkeypatch):
    autostart.main(["on", "chatgpt"])
    slept, ran = [], []
    monkeypatch.setattr(autostart.time, "sleep", slept.append)
    monkeypatch.setattr(autostart.os, "execve", lambda *args: ran.append(args))
    monkeypatch.chdir(world["home"])  # The service changes folder; later tests must not start there.
    saved = world["state"] / "autostart.json"
    conf = json.loads(saved.read_text())
    with dashboard(lambda path: (503 if len(slept) < 2 else 404, {})) as port:
        conf["env"]["ORRERY_MCP_DASHBOARD_URL"] = f"http://127.0.0.1:{port}"
        saved.write_text(json.dumps(conf))
        autostart.main(["run", str(world["state"])])
    # A reply that waiting cannot fix goes to the adapter, which refuses it at once.
    assert slept == [30, 30] and len(ran) == 1
