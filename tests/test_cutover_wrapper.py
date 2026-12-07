"""Isolated unit, controller, and real-CLI E2E tests for cutover_wrapper."""

from __future__ import annotations

from contextlib import closing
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

from bin.lib import cutover_wrapper as cw
from bin.lib.instance_scope import read_scope
from test_scope_migrate_data import legacy_fixture
from test_scope_migrate_runner import query


ROOT = Path(__file__).resolve().parents[1]
WRAPPER_CLI = ROOT / "bin/agentstack-cutover"


def _proc(rc: int = 0, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=["stub"], returncode=rc, stdout=stdout, stderr=stderr)


def _plan(result: str, reason: str, exit_code: int, *, reasons: list[dict] | None = None,
          mcp_url: str = "http://127.0.0.1:18765/mcp") -> dict:
    return {
        "schema_version": 1,
        "result": "ready" if exit_code == 0 else result,
        "exit_code": exit_code,
        "database": {"scope_mode": "instance" if reason == "ALREADY_INSTANCE" else "project", "state": "readable"},
        "mail": {"managed": True, "mcp_url": mcp_url, "pidfile": "/tmp/fake/mail.pid"},
        "writers": [],
        "reasons": reasons or [],
        "cutover": {"result": result, "reason": reason, "exit_code": exit_code},
    }


class FakeController:
    def __init__(
        self,
        services: list[cw.ManagedService],
        *,
        fail_stop_id: str | None = None,
        fail_start_id: str | None = None,
        sentinel_snapshots: list[tuple[int, dict]] | None = None,
    ) -> None:
        self._services = services
        self.fail_stop_id = fail_stop_id
        self.fail_start_id = fail_start_id
        self.events: list[tuple[str, str]] = []
        self.sentinel_snapshots = sentinel_snapshots if sentinel_snapshots is not None else []

    def list_services(self, home: Path, plan: dict | None = None) -> list[cw.ManagedService]:
        return list(self._services)

    def stop_service(self, home: Path, service: cw.ManagedService) -> None:
        sentinel = home / cw.SENTINEL_REL
        if sentinel.exists():
            mode = stat.S_IMODE(sentinel.stat().st_mode)
            self.sentinel_snapshots.append((mode, json.loads(sentinel.read_text(encoding="utf-8"))))
        self.events.append(("stop", service.id))
        if service.id == self.fail_stop_id:
            raise cw.ServiceControlError(f"could not verify {service.id} stopped")

    def start_service(self, home: Path, service: cw.ManagedService) -> None:
        self.events.append(("start", service.id))
        if service.id == self.fail_start_id:
            raise cw.ServiceControlError(f"failed to start {service.id}")

    def wait_mail_ready(self, home: Path, mcp_url: str, timeout: float = 15.0) -> None:
        self.events.append(("mail_ready", mcp_url))


def _sample_services() -> list[cw.ManagedService]:
    return [
        cw.ManagedService("dashboard", "systemd-user", "org.example.dashboard.service"),
        cw.ManagedService("mail-watcher", "systemd-user", "org.example.watcher.service"),
        cw.ManagedService("codex-app-bridge", "systemd-user", "org.example.bridge.service"),
        cw.ManagedService("mail-autostart", "systemd-user", "org.example.mail.timer"),
        cw.ManagedService("mail-server", "nohup", "/tmp/fake/mail.pid", is_mail=True),
    ]


@pytest.mark.parametrize("result,reason,expected_rc,reasons", [
    ("not-needed", "ALREADY_INSTANCE", 0, []),
    ("blocked", "PLAN_BLOCKED", 2, [{"code": "AGENT_NAME_COLLISION", "message": "Duplicate name.", "fix": "Rename one agent."}]),
    ("unknown", "MAIL_STATE_UNVERIFIED", 3, [{"code": "MAIL_STATE_UNVERIFIED", "message": "Pidfile unreadable.", "fix": "Check status."}]),
])
def test_preflight_outcomes_write_no_files(tmp_path, capsys, result, reason, expected_rc, reasons):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    plan = _plan(result, reason, expected_rc, reasons=reasons)
    seen_args: list[list[str]] = []

    def runner(_cli: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
        seen_args.append(args)
        return _proc(expected_rc, stdout=json.dumps(plan))

    rc = cw.main(["preflight", "--home", str(home)], cli_runner=runner)
    captured = capsys.readouterr()
    assert rc == expected_rc
    assert seen_args == [["plan", "--home", str(home.resolve()), "--json", "--for-cutover", "--mail-mode", "auto"]]
    output = captured.out if expected_rc == 0 else captured.err
    assert result in output
    for item in reasons:
        assert item["code"] in output and item["fix"] in output
    assert list(home.rglob("*")) == []


@pytest.mark.parametrize("result,reason,expected_rc", [
    ("not-needed", "FRESH_INSTALL", 0),
    ("blocked", "PLAN_BLOCKED", 2),
    ("unknown", "PLAN_UNKNOWN", 3),
])
def test_run_stops_at_preflight_without_side_effects(tmp_path, capsys, result, reason, expected_rc):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    ctrl = FakeController(_sample_services())
    plan = _plan(result, reason, expected_rc, reasons=[{"code": "TEST_REASON", "message": "Stop here.", "fix": "Fix it."}] if expected_rc else [])

    rc = cw.main(["run", "--home", str(home)], controller=ctrl,
                 cli_runner=lambda _cli, _args: _proc(expected_rc, stdout=json.dumps(plan)))
    assert rc == expected_rc
    assert ctrl.events == []
    assert not (home / cw.SENTINEL_REL).exists()
    assert list(home.rglob("*")) == []


def test_run_dry_run_makes_zero_writes_and_no_stops(tmp_path, capsys):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    ctrl = FakeController(_sample_services())
    plan = _plan("ready", "MANAGED_PROJECT_SCOPE", 0)
    calls: list[list[str]] = []

    def runner(_cli: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        return _proc(0, stdout=json.dumps(plan))

    rc = cw.main(["run", "--home", str(home), "--canonical-project-id", "1", "--dry-run", "--json"],
                 controller=ctrl, cli_runner=runner)
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "DRY_RUN"
    assert payload["stop_order"][0] == "mail-autostart"
    assert payload["stop_order"][-1] == "mail-server"
    assert payload["restart_order"][0] == "mail-server"
    assert payload["restart_order"][-1] == "mail-autostart"
    assert len(calls) == 1 and calls[0][0] == "plan"
    assert ctrl.events == []
    assert list(home.rglob("*")) == []


def test_run_happy_path_sentinel_mode_service_order_and_cleanup(tmp_path, capsys):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    backup_dir = home / cw.BACKUPS_REL / "run-test123"
    ctrl = FakeController(_sample_services())
    plan = _plan("ready", "MANAGED_PROJECT_SCOPE", 0)
    cli_calls: list[list[str]] = []

    def runner(_cli: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
        cli_calls.append(args)
        if args[0] == "plan":
            return _proc(0, stdout=json.dumps(plan))
        assert args == ["apply", "--home", str(home.resolve()), "--writers-stopped", "--canonical-project-id", "1"]
        assert (home / cw.SENTINEL_REL).is_file()
        return _proc(0, stdout=f"CUTOVER_COMPLETE ({backup_dir})\n")

    rc = cw.main(["run", "--home", str(home), "--canonical-project-id", "1"], controller=ctrl, cli_runner=runner)
    out = capsys.readouterr().out
    assert rc == 0
    assert len(cli_calls) == 2
    assert not (home / cw.SENTINEL_REL).exists()
    assert ctrl.sentinel_snapshots
    mode, sentinel = ctrl.sentinel_snapshots[0]
    assert mode == 0o600
    assert sentinel["active"] is True and sentinel["phase"] == "cutover" and isinstance(sentinel["pid"], int)

    stop_ids = [name for op, name in ctrl.events if op == "stop"]
    assert stop_ids[0] == "mail-autostart" and stop_ids[-1] == "mail-server"
    post_stop = [ev for ev in ctrl.events if ev[0] != "stop"]
    assert post_stop[0] == ("start", "mail-server")
    assert post_stop[1] == ("mail_ready", "http://127.0.0.1:18765/mcp")
    assert post_stop[2][0] == "start" and post_stop[2][1] != "mail-server"
    assert str(backup_dir) in out
    assert f"bin/agentstack-cutover rollback --home {home.resolve()} --backup {backup_dir}" in out


def test_run_stop_failure_fails_closed_restores_and_clears_sentinel(tmp_path, capsys):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    ctrl = FakeController(_sample_services(), fail_stop_id="dashboard")
    plan = _plan("ready", "MANAGED_PROJECT_SCOPE", 0)
    cli_calls: list[list[str]] = []

    def runner(_cli: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
        cli_calls.append(args)
        return _proc(0, stdout=json.dumps(plan))

    rc = cw.main(["run", "--home", str(home)], controller=ctrl, cli_runner=runner)
    err = capsys.readouterr().err
    assert rc == 2
    assert len(cli_calls) == 1  # apply was NEVER invoked
    assert not (home / cw.SENTINEL_REL).exists()
    restarted = [name for op, name in ctrl.events if op == "start"]
    assert set(restarted) == {"mail-autostart", "codex-app-bridge"}
    assert "aborted before apply" in err


def test_run_rolled_back_restarts_services_clears_sentinel_and_exits_nonzero(tmp_path, capsys):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    backup_dir = home / cw.BACKUPS_REL / "run-rb1"
    ctrl = FakeController(_sample_services())
    plan = _plan("ready", "MANAGED_PROJECT_SCOPE", 0)

    def runner(_cli: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
        if args[0] == "plan":
            return _proc(0, stdout=json.dumps(plan))
        return _proc(2, stderr=f"CUTOVER_ROLLED_BACK: CUTOVER_VERIFICATION_FAILED ({backup_dir})\n")

    rc = cw.main(["run", "--home", str(home)], controller=ctrl, cli_runner=runner)
    err = capsys.readouterr().err
    assert rc == 2
    assert not (home / cw.SENTINEL_REL).exists()
    starts = [ev for ev in ctrl.events if ev[0] in {"start", "mail_ready"}]
    assert starts[0] == ("start", "mail-server")
    assert starts[1][0] == "mail_ready"
    assert len([s for op, s in starts if op == "start"]) == len(_sample_services())
    assert str(backup_dir) in err
    assert f"bin/agentstack-cutover rollback --home {home.resolve()} --backup {backup_dir}" in err


@pytest.mark.parametrize("failure_mode", ["recovery_required", "ambiguous"])
def test_run_recovery_required_keeps_services_stopped_and_updates_sentinel(tmp_path, capsys, failure_mode):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    backup_dir = home / cw.BACKUPS_REL / "run-rec1"
    backup_dir.mkdir(parents=True, mode=0o700)
    (backup_dir / "manifest.json").write_text(json.dumps({"phase": "publishing"}), encoding="utf-8")
    ctrl = FakeController(_sample_services())
    plan = _plan("ready", "MANAGED_PROJECT_SCOPE", 0)

    def runner(_cli: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
        if args[0] == "plan":
            return _proc(0, stdout=json.dumps(plan))
        if failure_mode == "recovery_required":
            return _proc(2, stderr=f"CUTOVER_RECOVERY_REQUIRED ({backup_dir})\n")
        return _proc(3, stderr="CUTOVER_UNVERIFIED (OSError)\n")

    rc = cw.main(["run", "--home", str(home)], controller=ctrl, cli_runner=runner)
    err = capsys.readouterr().err
    assert rc == (2 if failure_mode == "recovery_required" else 3)
    assert all(op == "stop" for op, _ in ctrl.events)  # NO services started!
    sentinel_path = home / cw.SENTINEL_REL
    assert sentinel_path.is_file()
    assert stat.S_IMODE(sentinel_path.stat().st_mode) == 0o600
    sentinel = json.loads(sentinel_path.read_text(encoding="utf-8"))
    assert sentinel["active"] is True
    assert sentinel["phase"] == "recovery_required"
    assert sentinel["backup"] == str(backup_dir)
    assert f"bin/agentstack-cutover rollback --home {home.resolve()} --backup {backup_dir}" in err


def test_rollback_happy_path_and_failure_path(tmp_path, capsys):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    backup_dir = home / cw.BACKUPS_REL / "run-ok"
    backup_dir.mkdir(parents=True, mode=0o700)

    ctrl = FakeController(_sample_services())
    rc = cw.main(["rollback", "--home", str(home), "--backup", str(backup_dir)], controller=ctrl,
                 cli_runner=lambda _c, args: _proc(0, stdout="CUTOVER_ROLLED_BACK\n") if args[0] == "rollback" else _proc(1))
    out = capsys.readouterr().out
    assert rc == 0
    assert not (home / cw.SENTINEL_REL).exists()
    assert ctrl.sentinel_snapshots[0][1]["phase"] == "rollback"
    starts = [ev for ev in ctrl.events if ev[0] in {"start", "mail_ready"}]
    assert starts[0] == ("start", "mail-server") and starts[1][0] == "mail_ready"
    assert "CUTOVER_ROLLED_BACK" in out

    ctrl_fail = FakeController(_sample_services())
    rc_fail = cw.main(["rollback", "--home", str(home), "--backup", str(backup_dir)], controller=ctrl_fail,
                      cli_runner=lambda _c, _args: _proc(2, stderr="CUTOVER_BACKUP_HASH_MISMATCH\n"))
    err = capsys.readouterr().err
    assert rc_fail == 2
    assert all(op == "stop" for op, _ in ctrl_fail.events)
    sentinel = json.loads((home / cw.SENTINEL_REL).read_text(encoding="utf-8"))
    assert sentinel["phase"] == "recovery_required"
    assert "CUTOVER_BACKUP_HASH_MISMATCH" in err


def test_system_controller_launchd_and_systemd_verification(tmp_path):
    uid = os.getuid()
    label = "org.example.dashboard"
    expected_msg = f'Could not find service "{label}" in domain for user gui: {uid}'

    # launchd: bootout + 1x still loaded -> 2x 113 UNLOADED
    responses = iter([
        _proc(0),
        _proc(0, stdout="loaded"),
        _proc(113, stderr=expected_msg + "\n"),
        _proc(113, stderr=expected_msg + "\n"),
    ])
    cmds: list[list[str]] = []

    def fake_launchd(cmd, **_kwargs):
        cmds.append(cmd)
        return next(responses)

    ctrl_launchd = cw.SystemServiceController(platform="darwin", run_cmd=fake_launchd, sleep=lambda _s: None, timeout=5.0)
    svc_launchd = cw.ManagedService("dashboard", "launchd", label, str(tmp_path / "dash.plist"))
    ctrl_launchd.stop_service(tmp_path, svc_launchd)
    assert cmds[0] == ["launchctl", "bootout", f"gui/{uid}/{label}"]
    assert len(cmds) == 4

    # launchd UNOBSERVABLE (wrong diagnostic on 113)
    ctrl_unobs = cw.SystemServiceController(
        platform="darwin",
        run_cmd=lambda cmd, **_kw: _proc(0) if cmd[1] == "bootout" else _proc(113, stderr="domain vanished\n"),
        sleep=lambda _s: None,
    )
    with pytest.raises(cw.ServiceControlError, match="unobservable"):
        ctrl_unobs.stop_service(tmp_path, svc_launchd)

    # systemd-user: timer stop also stops matching .service and verifies inactive
    sd_cmds: list[list[str]] = []

    def fake_systemd(cmd, **_kw):
        sd_cmds.append(cmd)
        if "show" in cmd:
            return _proc(0, stdout="inactive\n")
        return _proc(0)

    ctrl_lin = cw.SystemServiceController(platform="linux", run_cmd=fake_systemd, sleep=lambda _s: None, timeout=5.0)
    ctrl_lin.stop_service(tmp_path, cw.ManagedService("mail-autostart", "systemd-user", "org.example.mail.timer"))
    assert ["systemctl", "--user", "stop", "--", "org.example.mail.timer"] in sd_cmds
    assert ["systemctl", "--user", "stop", "--", "org.example.mail.service"] in sd_cmds

    # unsafe identifier rejected
    with pytest.raises(cw.ServiceControlError, match="Unsafe"):
        ctrl_lin.stop_service(tmp_path, cw.ManagedService("bad", "systemd-user", "../bad unit"))


def test_sentinel_refuses_symlink(tmp_path):
    home = tmp_path / "home"
    real_dir = tmp_path / "elsewhere"
    home.mkdir(mode=0o700)
    real_dir.mkdir(mode=0o700)
    (home / "runtime").symlink_to(real_dir)
    with pytest.raises(OSError, match="symlink"):
        cw.write_sentinel(home, "cutover")


def _json_file(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data) + "\n", encoding="utf-8")
    path.chmod(0o600)


def _exports_file(path: Path, **settings: object) -> None:
    path.write_text("".join(f"export {k}={shlex.quote(str(v))}\n" for k, v in settings.items()), encoding="utf-8")
    path.chmod(0o600)


class EphemeralMailController:
    """Mock service controller managing a real isolated loopback listener + pidfile."""

    def __init__(self, host: str, port: int, pidfile: Path, services: list[cw.ManagedService]) -> None:
        self.host, self.port, self.pidfile = host, port, pidfile
        self._services = services
        self._sock: socket.socket | None = None
        self.events: list[tuple[str, str]] = []

    def list_services(self, home: Path, plan: dict | None = None) -> list[cw.ManagedService]:
        return list(self._services)

    def start_mail_listener(self) -> None:
        if self._sock is None:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((self.host, self.port))
            sock.listen(5)
            self._sock = sock
        self.pidfile.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
        self.pidfile.write_text(f"{os.getpid()}\n", encoding="utf-8")
        self.pidfile.chmod(0o600)

    def stop_mail_listener(self) -> None:
        if self._sock is not None:
            self._sock.close()
            self._sock = None
        self.pidfile.unlink(missing_ok=True)

    def stop_service(self, home: Path, service: cw.ManagedService) -> None:
        self.events.append(("stop", service.id))
        if service.is_mail:
            self.stop_mail_listener()

    def start_service(self, home: Path, service: cw.ManagedService) -> None:
        self.events.append(("start", service.id))
        if service.is_mail:
            self.start_mail_listener()

    def wait_mail_ready(self, home: Path, mcp_url: str, timeout: float = 15.0) -> None:
        self.events.append(("mail_ready", mcp_url))
        with socket.create_connection((self.host, self.port), timeout=2.0):
            return


def test_e2e_real_scope_migrate_preflight_apply_and_rollback(tmp_path, monkeypatch, capsys):
    tmp_path = tmp_path.resolve()
    source, projects = legacy_fixture(SimpleNamespace(root=tmp_path))
    with closing(sqlite3.connect(source.mail)) as db, db:
        db.execute("UPDATE file_reservations SET released_ts='2025-01-01T00:00:00Z'")

    home = tmp_path / "stack"
    user = tmp_path / "user"
    stubs = tmp_path / "commands"
    for folder in (home / "connections", home / "mail-service/runtime", user, stubs):
        folder.mkdir(parents=True, mode=0o700)
    for name, body in {"tmux": 'echo "no server running on fixture-socket" >&2; exit 1',
                       "systemctl": "exit 0", "launchctl": "exit 0"}.items():
        stub = stubs / name
        stub.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        stub.chmod(0o700)

    monkeypatch.setenv("HOME", str(user))
    monkeypatch.setenv("TMPDIR", str(user))
    monkeypatch.setenv("TMUX_TMPDIR", str(user))
    monkeypatch.setenv("AGENTSTACK_SCOPE_TMUX_ROOT", str(user))
    monkeypatch.setenv("AGENTSTACK_SCOPE_TMUX_ROOT_ONLY", "1")
    monkeypatch.setenv("AGENTSTACK_SCOPE_TOOL_DIRS", str(stubs))
    monkeypatch.setenv("PATH", str(stubs) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("AGENTSTACK_SCOPE_SERVICE_MANAGER", "launchd" if sys.platform == "darwin" else "systemd")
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
        f"AGENTSTACK_MAIL_HTTP_HOST=127.0.0.1\nAGENTSTACK_MAIL_HTTP_PORT={port}\n",
        encoding="utf-8",
    )
    service_env.chmod(0o600)
    deployment = source.mail.parent / "deployment.json"
    _json_file(deployment, {
        "kind": "orrery-mail-deployment-v1", "source_id": "fixture-build",
        "state_root": str(source.mail.parent), "service_env": str(service_env), "mcp_url": url,
    })
    _exports_file(home / "env.sh", AGENTSTACK_PROJECT_KEY=projects[1],
                  AGENTSTACK_MAIL_DB=source.mail, AGENTSTACK_MCP_URL=url)
    _json_file(home / "install-state.json", {
        "repo_root": str(ROOT),
        "agent_mail": {"deployment_identified": True, "service_env": str(service_env),
                       "deployment_metadata": str(deployment)},
        "env": {"AGENTSTACK_PROJECT_KEY": projects[1]},
    })
    _json_file(home / "connections/local.json", {
        "kind": "orrery-mail-connection-v1", "mcp_url": url, "mail_env": str(service_env),
    })

    bridge = home / "integrations/codex_app"
    bridge.mkdir(parents=True, mode=0o700)
    _exports_file(bridge / "env.sh", AGENTSTACK_PROJECT_KEY=projects[2], AGENTSTACK_MCP_URL=url,
                  AGENTSTACK_CODEX_APP_DELIVERY_DB=source.delivery, AGENTSTACK_SIGNALS_DIR=signals)
    _json_file(bridge / "install-state.json", {
        "tool": "agentstack-codex-app", "install_dir": str(bridge), "runtime_dir": str(source.delivery.parent),
        "project_key": projects[2], "agent_mail_url": url, "signals_dir": str(signals),
        "service": {"kind": "nohup", "pidfile": str(source.delivery.parent / "bridge-supervisor.pid")},
    })

    pidfile = home / "mail-service/runtime/agentstack-mail.pid"
    services = [
        cw.ManagedService("dashboard", "systemd-user", "org.example.dashboard.service"),
        cw.ManagedService("mail-server", "nohup", str(pidfile), is_mail=True),
    ]
    ctrl = EphemeralMailController("127.0.0.1", port, pidfile, services)
    ctrl.start_mail_listener()
    try:
        # 1. Real shell entrypoint preflight reports ready (exit 0)
        cli_pre = subprocess.run([str(WRAPPER_CLI), "preflight", "--home", str(home), "--json"],
                                 capture_output=True, text=True, timeout=30)
        assert cli_pre.returncode == 0, cli_pre.stderr
        assert json.loads(cli_pre.stdout)["cutover"]["result"] == "ready"

        # 2. Real orchestrated cutover (real plan + real apply via cutover_wrapper)
        rc = cw.main(["run", "--home", str(home), "--canonical-project-id", "1", "--json"], controller=ctrl)
        run_out = json.loads(capsys.readouterr().out)
        assert rc == 0, run_out
        assert run_out["status"] == "CUTOVER_COMPLETE"
        backup = Path(run_out["backup"])
        assert backup.is_dir() and (backup / "manifest.json").is_file()
        assert not (home / cw.SENTINEL_REL).exists()
        assert query(source.mail, "SELECT value FROM namespace_metadata WHERE key='scope_mode'") == [("instance",)]
        assert read_scope(home).canonical_project_key == projects[1]
        assert ctrl.events == [
            ("stop", "dashboard"), ("stop", "mail-server"),
            ("start", "mail-server"), ("mail_ready", url), ("start", "dashboard"),
        ]

        # 3. Re-running cutover reports NOT_NEEDED with zero side effects
        ctrl.events.clear()
        rc_again = cw.main(["run", "--home", str(home), "--json"], controller=ctrl)
        again_out = json.loads(capsys.readouterr().out)
        assert rc_again == 0 and again_out["status"] == "NOT_NEEDED"
        assert ctrl.events == []

        # 4. Real 1-command rollback restores project scope & restarts services
        rc_rb = cw.main(["rollback", "--home", str(home), "--backup", str(backup), "--json"], controller=ctrl)
        rb_out = json.loads(capsys.readouterr().out)
        assert rc_rb == 0, rb_out
        assert rb_out["status"] == "CUTOVER_ROLLED_BACK"
        assert not (home / cw.SENTINEL_REL).exists()
        assert query(source.mail, "SELECT name FROM sqlite_master WHERE type='table' AND name='namespace_metadata'") == []
        assert read_scope(home) is None
        assert ctrl.events == [
            ("stop", "dashboard"), ("stop", "mail-server"),
            ("start", "mail-server"), ("mail_ready", url), ("start", "dashboard"),
        ]
    finally:
        ctrl.stop_mail_listener()
