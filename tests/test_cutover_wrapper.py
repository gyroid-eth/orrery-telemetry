"""Isolated unit, controller, and real-CLI E2E tests for cutover_wrapper."""

from __future__ import annotations

from contextlib import closing
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import shlex
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace

import pytest

from bin.lib import cutover_wrapper as cw
from bin.lib.instance_scope import read_scope
from service_teardown import TEST_LABEL_PREFIX
from test_scope_migrate_data import legacy_fixture
from test_scope_migrate_runner import query


ROOT = Path(__file__).resolve().parents[1]
WRAPPER_CLI = ROOT / "bin/agentstack-cutover"


def _proc(rc: int = 0, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=["stub"], returncode=rc, stdout=stdout, stderr=stderr)


def _plan(result: str, reason: str, exit_code: int, *, reasons: list[dict] | None = None,
          mcp_url: str = "http://127.0.0.1:18765/mcp", writers: list[dict] | None = None) -> dict:
    return {
        "schema_version": 1,
        "result": "ready" if exit_code == 0 else result,
        "exit_code": exit_code,
        "database": {"scope_mode": "instance" if reason == "ALREADY_INSTANCE" else "project", "state": "readable"},
        "mail": {"managed": True, "mcp_url": mcp_url, "pidfile": "/tmp/fake/mail.pid"},
        "writers": writers or [],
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


def _harness_writer(identifier: str = "session-fixture", harness: str = "claude") -> dict:
    # Shape produced by scope_migrate.inspect_writers for a tmux harness pane.
    return {"id": identifier, "kind": "harness-session", "state": "running",
            "path": "/tmp/fixture-work", "role": harness, "detail": "tmux pane"}


def _persistent_writer() -> dict:
    # Shape produced by inspect_writers for a persistent agent profile.
    return {"id": "persistent-codex-bot", "kind": "codex-persistent", "state": "running",
            "path": "/tmp/fixture-persistent/codex-bot", "role": "persistent agent", "detail": "codex"}


def _tmux_writer() -> dict:
    # Shape produced by inspect_writers for the tmux Mail watcher.
    return {"id": "mail-watcher", "kind": "tmux", "state": "running",
            "path": "/tmp/fixture-work", "role": "watcher", "detail": "tmux session"}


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


def test_run_refuses_before_stopping_when_installed_payload_is_incomplete(tmp_path, capsys, monkeypatch):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    cli = home / "bin/agentstack-scope-migrate"
    cli.parent.mkdir(parents=True)
    cli.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    cli.chmod(0o700)
    monkeypatch.setattr(cw, "_scope_cli", lambda _home: cli)
    ctrl = FakeController(_sample_services())
    plan = _plan("ready", "MANAGED_PROJECT_SCOPE", 0)
    monkeypatch.setattr(cw, "_default_cli_runner",
                        lambda _cli, _args, **_kw: _proc(0, stdout=json.dumps(plan)))

    rc = cw.cmd_run(home.resolve(), json_output=True, controller=ctrl, cli_runner=cw._default_cli_runner)
    payload = json.loads(capsys.readouterr().out)
    assert rc == cw.EXIT_BLOCKED
    assert payload["reason"] == "CUTOVER_SOURCE_REQUIRED"
    assert "scope_migrate_apply" in payload["error"]
    assert ctrl.events == []
    assert not (home / cw.SENTINEL_REL).exists()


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
    assert payload["caution"] == cw.ROLLBACK_CAUTION
    assert payload["stop_order"][0] == "mail-autostart"
    assert payload["stop_order"][-1] == "mail-server"
    assert payload["restart_order"][0] == "mail-server"
    assert payload["restart_order"][-1] == "mail-autostart"
    assert len(calls) == 1 and calls[0][0] == "plan"
    assert ctrl.events == []
    assert list(home.rglob("*")) == []

    rc = cw.main(["run", "--home", str(home), "--canonical-project-id", "1", "--dry-run"],
                 controller=ctrl, cli_runner=runner)
    out = capsys.readouterr().out
    assert rc == 0
    assert len(calls) == 2 and calls[1][0] == "plan"
    assert ("Agent sessions are not stopped by this command: "
            "stop them before running and start them again after the cutover completes.") in out
    assert cw.ROLLBACK_CAUTION in out
    assert ctrl.events == []
    assert list(home.rglob("*")) == []


def test_run_apply_failure_without_manifest_restarts_and_clears_sentinel(tmp_path, capsys):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    partial = home / cw.BACKUPS_REL / "run-partial"
    partial.mkdir(parents=True, mode=0o700)
    (partial / "mail.sqlite3").write_text("copy", encoding="utf-8")  # no manifest.json
    ctrl = FakeController(_sample_services())
    plan = _plan("ready", "MANAGED_PROJECT_SCOPE", 0)

    def runner(_cli: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
        if args[0] == "plan":
            return _proc(0, stdout=json.dumps(plan))
        return _proc(cw.EXIT_UNKNOWN, stderr="CUTOVER_UNVERIFIED (PlannerUnavailable)\n")

    rc = cw.main(["run", "--home", str(home), "--json"], controller=ctrl, cli_runner=runner)
    payload = json.loads(capsys.readouterr().out)
    assert rc == cw.EXIT_BLOCKED
    assert payload["status"] == "BLOCKED"
    assert payload["reason"] == "CUTOVER_APPLY_BLOCKED"
    assert payload["backup"] == ""
    assert not (home / cw.SENTINEL_REL).exists()
    assert partial.is_dir()
    starts = {name for op, name in ctrl.events if op == "start"}
    assert starts == {svc.id for svc in _sample_services()}


@pytest.mark.parametrize("dry_run", [True, False])
def test_run_rehearses_stage_before_stopping(tmp_path, capsys, monkeypatch, dry_run):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    ctrl = FakeController(_sample_services())
    plan = _plan("ready", "MANAGED_PROJECT_SCOPE", 0)
    calls: list[list[str]] = []

    def runner(_cli: Path, args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        if args[0] == "plan":
            return _proc(0, stdout=json.dumps(plan))
        assert args[0] == "rehearse"
        return _proc(cw.EXIT_BLOCKED, stderr="CUTOVER_UNVERIFIED (PlannerUnavailable)\n")

    monkeypatch.setattr(cw, "_payload_blocker", lambda _home: "")
    monkeypatch.setattr(cw, "_default_cli_runner", runner)
    rc = cw.main(["run", "--home", str(home), "--json"] + (["--dry-run"] if dry_run else []),
                 controller=ctrl, cli_runner=cw._default_cli_runner)
    payload = json.loads(capsys.readouterr().out)
    assert rc == cw.EXIT_BLOCKED
    assert payload["status"] == "BLOCKED"
    assert payload["reason"] == "CUTOVER_STAGE_FAILED"
    assert [args[0] for args in calls] == ["plan", "rehearse"]
    assert ctrl.events == []
    assert not (home / cw.SENTINEL_REL).exists()


@pytest.mark.parametrize("dry_run", [True, False])
def test_run_blocks_on_running_harness_session_before_stopping(tmp_path, capsys, dry_run):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    ctrl = FakeController(_sample_services())
    plan = _plan("ready", "MANAGED_PROJECT_SCOPE", 0, writers=[_harness_writer()])
    calls: list[list[str]] = []

    def runner(_cli: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        return _proc(0, stdout=json.dumps(plan))

    args = ["run", "--home", str(home), "--json"] + (["--dry-run"] if dry_run else [])
    rc = cw.main(args, controller=ctrl, cli_runner=runner)
    payload = json.loads(capsys.readouterr().out)
    assert rc == cw.EXIT_BLOCKED
    assert payload["status"] == "BLOCKED"
    assert payload["reason"] == "CUTOVER_ACTIVE_WRITER"
    assert payload["active_writers"] == [{
        "id": "session-fixture", "kind": "harness-session", "path": "/tmp/fixture-work",
        "harness": "claude",
    }]
    assert len(calls) == 1 and calls[0][0] == "plan"  # apply was NEVER invoked
    assert ctrl.events == []  # no service was stopped or started
    assert not (home / cw.SENTINEL_REL).exists()
    assert list(home.rglob("*")) == []


def test_run_blocks_unmanaged_writers_with_human_output(tmp_path, capsys):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    ctrl = FakeController(_sample_services())
    plan = _plan("ready", "MANAGED_PROJECT_SCOPE", 0,
                 writers=[_harness_writer(), _persistent_writer(), _tmux_writer()])

    rc = cw.main(["run", "--home", str(home), "--dry-run"], controller=ctrl,
                 cli_runner=lambda _cli, _args: _proc(0, stdout=json.dumps(plan)))
    err = capsys.readouterr().err
    assert rc == cw.EXIT_BLOCKED
    assert "cutover: blocked (CUTOVER_ACTIVE_WRITER)" in err
    assert "- session-fixture: harness claude" in err
    assert "- persistent-codex-bot: /tmp/fixture-persistent/codex-bot" in err
    assert "- mail-watcher: /tmp/fixture-work" in err
    assert ("Stop these before running again. If something restarts them automatically, "
            "stop that too.") in err
    assert ctrl.events == []
    assert not (home / cw.SENTINEL_REL).exists()


def test_run_apply_plan_blocked_without_writes_restarts_and_clears_sentinel(tmp_path, capsys):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    ctrl = FakeController(_sample_services())
    plan = _plan("ready", "MANAGED_PROJECT_SCOPE", 0)
    apply_calls: list[list[str]] = []

    def runner(_cli: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
        if args[0] == "plan":
            return _proc(0, stdout=json.dumps(plan))
        apply_calls.append(args)
        return _proc(cw.EXIT_BLOCKED, stderr="PLAN_BLOCKED (ACTIVE_WRITER)\n")

    rc = cw.main(["run", "--home", str(home), "--json"], controller=ctrl, cli_runner=runner)
    payload = json.loads(capsys.readouterr().out)
    assert rc == cw.EXIT_BLOCKED
    assert len(apply_calls) == 1  # the apply really ran
    assert payload["status"] == "BLOCKED"
    assert payload["reason"] == "CUTOVER_APPLY_BLOCKED"
    assert payload["detail"] == "PLAN_BLOCKED (ACTIVE_WRITER)"
    assert payload["backup"] == ""
    assert not (home / cw.SENTINEL_REL).exists()
    stops = [name for op, name in ctrl.events if op == "stop"]
    starts = [name for op, name in ctrl.events if op == "start"]
    assert len(stops) == len(_sample_services())
    assert starts[0] == "mail-server"
    assert set(starts) == {svc.id for svc in _sample_services()}


def test_run_apply_plan_blocked_with_publishing_backup_keeps_recovery_required(tmp_path, capsys):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    backup_dir = home / cw.BACKUPS_REL / "run-blocked1"
    backup_dir.mkdir(parents=True, mode=0o700)
    (backup_dir / "manifest.json").write_text(json.dumps({"phase": "publishing"}), encoding="utf-8")
    ctrl = FakeController(_sample_services())
    plan = _plan("ready", "MANAGED_PROJECT_SCOPE", 0)

    def runner(_cli: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
        if args[0] == "plan":
            return _proc(0, stdout=json.dumps(plan))
        return _proc(cw.EXIT_BLOCKED, stderr="PLAN_BLOCKED (ACTIVE_WRITER)\n")

    rc = cw.main(["run", "--home", str(home), "--json"], controller=ctrl, cli_runner=runner)
    payload = json.loads(capsys.readouterr().out)
    assert rc == cw.EXIT_UNKNOWN
    assert payload["status"] == "CUTOVER_RECOVERY_REQUIRED"
    assert payload["backup"] == str(backup_dir)
    assert all(op == "stop" for op, _ in ctrl.events)  # NO services started
    sentinel = json.loads((home / cw.SENTINEL_REL).read_text(encoding="utf-8"))
    assert sentinel["phase"] == "recovery_required"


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
    assert "rollback:" not in out
    assert cw.ROLLBACK_CAUTION in out
    assert ("Agent sessions are not stopped by this command: "
            "stop them before running and start them again after the cutover completes.") in out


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
    assert set(restarted) == {"mail-autostart", "codex-app-bridge", "dashboard"}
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
    assert cw.SESSION_RESTART_NOTE not in err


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


def test_system_controller_starts_mail_without_sweep_before_other_services(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("AGENTSTACK_MAILCTL_SWEEP", raising=False)
    home = tmp_path / "home"
    (home / "bin").mkdir(parents=True, mode=0o700)
    marker = home / "runtime/agentstack-mail.stopped"
    mailctl = home / "bin/agentstack-mailctl"
    mailctl.write_text(
        "#!/bin/sh\nset -eu\n"
        'case "$1" in\n'
        '  stop) mkdir -p "$AGENTSTACK_HOME/runtime"; : > "$AGENTSTACK_HOME/runtime/agentstack-mail.stopped" ;;\n'
        '  start) rm -f "$AGENTSTACK_HOME/runtime/agentstack-mail.stopped" ;;\n'
        "  *) exit 2 ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    mailctl.chmod(0o700)
    units = {"dashboard": "org.example.dashboard.service", "watcher": "org.example.watcher.service",
             "autostart": "org.example.mail.timer"}
    (home / "install-state.json").write_text(json.dumps({"services": [
        {"kind": "nohup", "role": "ORRERY Mail", "pidfile": str(home / "runtime/mail.pid")},
        {"kind": "systemd-user", "unit": units["dashboard"], "path": str(home / "runtime/dashboard.pid")},
        {"kind": "systemd-user", "role": "mail-watcher", "unit": units["watcher"]},
        {"kind": "systemd-user", "role": "agent-mail-autostart", "unit": units["autostart"]},
    ]}), encoding="utf-8")
    calls: list[list[str]] = []
    mailctl_calls: list[tuple[list[str], dict[str, str]]] = []

    def fake_run(cmd, **kwargs):
        calls.append(list(cmd))
        if cmd[0] == str(mailctl):
            mailctl_calls.append((list(cmd), dict(kwargs.get("env") or {})))
            return subprocess.run(cmd, capture_output=True, text=True, env=kwargs.get("env"), timeout=10)
        if "show" in cmd:
            return _proc(0, stdout="inactive\n")
        return _proc(0)

    with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)
        port = listener.getsockname()[1]
        plan = _plan("ready", "MANAGED_PROJECT_SCOPE", 0, mcp_url=f"http://127.0.0.1:{port}/mcp")

        def runner(_cli: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
            if args[0] == "plan":
                return _proc(0, stdout=json.dumps(plan))
            return _proc(cw.EXIT_BLOCKED, stderr="PLAN_BLOCKED (ACTIVE_WRITER)\n")

        ctrl = cw.SystemServiceController(platform="linux", run_cmd=fake_run, sleep=lambda _s: None, timeout=5.0)
        rc = cw.main(["run", "--home", str(home)], controller=ctrl, cli_runner=runner)

    assert rc == cw.EXIT_BLOCKED
    assert [cmd for cmd, _env in mailctl_calls] == [[str(mailctl), "stop"], [str(mailctl), "start"]]
    assert not marker.exists()
    start_env = next(env for cmd, env in mailctl_calls if cmd == [str(mailctl), "start"])
    assert start_env["AGENTSTACK_HOME"] == str(home)
    assert "AGENTSTACK_MAILCTL_SWEEP" not in start_env
    assert not (home / cw.SENTINEL_REL).exists()
    start_index = calls.index([str(mailctl), "start"])
    systemd_starts = [i for i, cmd in enumerate(calls) if cmd[:3] == ["systemctl", "--user", "start"]]
    assert systemd_starts and start_index < min(systemd_starts)


def test_run_recovery_without_backup_lists_runnable_restore_commands(tmp_path, capsys):
    home = tmp_path / "home"
    (home / "dashboard").mkdir(parents=True, mode=0o700)
    agentctl = home / "dashboard/agentctl.sh"
    agentctl.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    agentctl.chmod(0o700)
    plist = home / "org.example.bridge.plist"
    services = [
        cw.ManagedService("mail-server", "nohup", str(home / "runtime/mail.pid"), is_mail=True),
        cw.ManagedService("dashboard", "nohup", str(home / "runtime/dashboard.pid")),
        cw.ManagedService("codex-app-bridge", "launchd", "org.example.bridge", str(plist)),
        cw.ManagedService("mail-watcher", "systemd-user", "org.example.watcher.service"),
        cw.ManagedService("mail-autostart", "systemd-user", "org.example.mail.timer"),
    ]
    plan = _plan("ready", "MANAGED_PROJECT_SCOPE", 0)

    def runner(_cli: Path, args: list[str]) -> subprocess.CompletedProcess[str]:
        if args[0] == "plan":
            return _proc(0, stdout=json.dumps(plan))
        return _proc(cw.EXIT_BLOCKED, stderr="PLAN_BLOCKED (ACTIVE_WRITER)\n")

    ctrl = FakeController(services, fail_start_id="mail-server")
    rc = cw.main(["run", "--home", str(home), "--json"], controller=ctrl, cli_runner=runner)
    payload = json.loads(capsys.readouterr().out)
    assert rc == cw.EXIT_UNKNOWN
    assert payload["status"] == "RESTART_FAILED"
    assert payload["backup"] == ""
    assert payload["rollback_command"] == ""
    steps = payload["recovery_steps"]
    assert steps[0] == (f"AGENTSTACK_HOME={shlex.quote(str(home))} "
                        f"{shlex.quote(str(home / 'bin/agentstack-mailctl'))} start")
    assert steps[1] == f"launchctl bootstrap gui/$(id -u) {plist}"
    assert steps[2] == (f"AGENTSTACK_HOME={shlex.quote(str(home))} "
                        f"{shlex.quote(str(home / 'dashboard/agentctl.sh'))} start")
    assert "systemctl --user start -- org.example.watcher.service" in steps
    assert "systemctl --user start -- org.example.mail.timer" in steps
    assert steps[-1] == f"rm -f {home / cw.SENTINEL_REL}"
    assert steps.index("systemctl --user start -- org.example.watcher.service") < \
        steps.index("systemctl --user start -- org.example.mail.timer")
    assert "<backup>" not in json.dumps(payload)

    rc = cw.main(["run", "--home", str(home)], controller=FakeController(services, fail_start_id="mail-server"),
                 cli_runner=runner)
    err = capsys.readouterr().err
    assert rc == cw.EXIT_UNKNOWN
    assert "nothing was written" in err
    assert "--backup" not in err and "<backup>" not in err
    for step in steps:
        assert step in err
    sentinel = json.loads((home / cw.SENTINEL_REL).read_text(encoding="utf-8"))
    assert sentinel["phase"] == "recovery_required"


def test_fail_recovery_with_unmanifested_backup_says_nothing_was_written(tmp_path, capsys):
    home = tmp_path / "home"
    partial = home / cw.BACKUPS_REL / "run-partial"
    partial.mkdir(parents=True, mode=0o700)
    (partial / "mail.sqlite3").write_text("copy", encoding="utf-8")  # no manifest.json
    services = [cw.ManagedService("mail-server", "nohup", str(home / "runtime/mail.pid"), is_mail=True)]

    rc = cw._fail_recovery(home, "RESTART_FAILED", "", "boom", json_output=True,
                           exit_code=cw.EXIT_UNKNOWN, services=services)
    payload = json.loads(capsys.readouterr().out)
    assert rc == cw.EXIT_UNKNOWN
    assert payload["recovery_steps"]
    assert payload["rollback_command"] == ""

    cw._fail_recovery(home, "RESTART_FAILED", "", "boom", json_output=False,
                      exit_code=cw.EXIT_UNKNOWN, services=services)
    err = capsys.readouterr().err
    assert "nothing was written" in err
    assert str(home / cw.SENTINEL_REL) in err


def test_fail_recovery_with_unidentified_backup_does_not_assert_a_procedure(tmp_path, capsys):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    backup_dir = home / cw.BACKUPS_REL / "run-partial"
    backup_dir.mkdir(parents=True, mode=0o700)
    (backup_dir / "manifest.json").write_text(json.dumps({"phase": "preparing"}), encoding="utf-8")
    services = [cw.ManagedService("mail-server", "nohup", str(home / "runtime/mail.pid"), is_mail=True)]

    rc = cw._fail_recovery(home, "RESTART_FAILED", "", "boom", json_output=True,
                           exit_code=cw.EXIT_UNKNOWN, services=services)
    payload = json.loads(capsys.readouterr().out)
    assert rc == cw.EXIT_UNKNOWN
    assert payload["rollback_command"] == ""
    assert payload["recovery_steps"] == []

    rc = cw._fail_recovery(home, "RESTART_FAILED", "", "boom", json_output=False,
                           exit_code=cw.EXIT_UNKNOWN, services=services)
    err = capsys.readouterr().err
    assert rc == cw.EXIT_UNKNOWN
    assert "may have been written" in err
    assert str(home / cw.BACKUPS_REL) in err
    assert "rm -f" not in err
    assert "agentstack-mailctl" not in err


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


def test_supervised_background_dashboard_uses_agentctl(tmp_path):
    home = tmp_path / "home"
    (home / "dashboard").mkdir(parents=True, mode=0o700)
    cli = home / "dashboard/agentctl.sh"
    cli.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    cli.chmod(0o700)
    calls: list[list[str]] = []

    def fake_run(command, **_kwargs):
        calls.append(list(command))
        return _proc(0)

    ctrl = cw.SystemServiceController(platform="linux", run_cmd=fake_run, sleep=lambda _s: None)
    service = cw.ManagedService("dashboard", "nohup", str(home / "runtime/dashboard.pid"))
    assert cw._service_blocker(home, [service]) == ""
    ctrl.stop_service(home, service)
    ctrl.start_service(home, service)
    assert calls == [[str(cli), "stop"], [str(cli), "start"]]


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


def test_discover_services_dedupes_plan_label_seen_in_manifest(tmp_path):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    _json_file(home / "install-state.json", {"services": [
        {"kind": "launchd", "label": "org.example.dashboard", "path": str(home / "dashboard.plist")},
    ]})
    services = cw.discover_services(home, {"writers": [
        {"id": "org.example.dashboard", "kind": "launchd", "state": "running",
         "path": str(home / "dashboard.plist")},
    ]})
    assert [(svc.id, svc.kind, svc.target) for svc in services] == [
        ("dashboard", "launchd", "org.example.dashboard"),
    ]


def test_discover_services_prefers_launchd_dashboard_over_stopped_nohup_record(tmp_path):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    pidfile = home / "runtime/dashboard.pid"
    plist = home / "org.example.agentdashboard.plist"
    _json_file(home / "install-state.json", {"services": [
        {"kind": "nohup", "pidfile": str(pidfile)},
    ]})
    plan = {"writers": [
        {"id": "org.example.agentdashboard", "kind": "launchd", "state": "running",
         "path": str(plist)},
    ]}

    services = cw.discover_services(home, plan)

    assert [(svc.id, svc.kind, svc.target, svc.path) for svc in services] == [
        ("dashboard", "launchd", "org.example.agentdashboard", str(plist)),
    ]


def test_launchd_start_reloads_an_already_loaded_job_from_its_plist(tmp_path):
    label = "org.example.dashboard"
    uid = os.getuid()
    expected = f'Could not find service "{label}" in domain for user gui: {uid}'
    state = {"loaded": True, "running": False}
    calls: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        calls.append(list(cmd))
        if cmd[:2] == ["launchctl", "print"]:
            if not state["loaded"]:
                return _proc(113, stderr=expected + "\n")
            if state["running"]:
                return _proc(0, stdout="state = running\npid = 4242\n")
            return _proc(0, stdout="state = waiting\n")
        if cmd[:2] == ["launchctl", "bootout"]:
            state["loaded"] = False
            state["running"] = False
            return _proc(0)
        if cmd[:2] == ["launchctl", "bootstrap"]:
            state["loaded"] = True
            return _proc(0)
        if cmd[:2] == ["launchctl", "kickstart"]:
            state["running"] = True
            return _proc(0)
        return _proc(0)

    ctrl = cw.SystemServiceController(
        platform="darwin", run_cmd=fake_run, sleep=lambda _s: None, timeout=0.05, poll_interval=0)
    ctrl.start_service(
        tmp_path, cw.ManagedService("dashboard", "launchd", label, str(tmp_path / "dash.plist")))

    ops = [cmd[1] for cmd in calls]
    assert "bootout" in ops and "bootstrap" in ops and "kickstart" in ops
    assert ops.index("bootout") < ops.index("bootstrap") < ops.index("kickstart")


def test_launchd_start_accepts_completed_one_shot_mail_autostart(tmp_path):
    label = "org.example.mail-autostart"
    plist = tmp_path / "mail-autostart.plist"
    plist.write_bytes(plistlib.dumps({
        "Label": label,
        "ProgramArguments": ["/bin/true"],
        "RunAtLoad": True,
        "KeepAlive": False,
        "StartInterval": 300,
    }))
    uid = os.getuid()
    expected = f'Could not find service "{label}" in domain for user gui: {uid}'
    started = {"value": False}
    calls: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        calls.append(list(cmd))
        if cmd[:2] == ["launchctl", "print"]:
            if not started["value"]:
                return _proc(113, stderr=expected + "\n")
            return _proc(0, stdout="state = not running\nruns = 1\nlast exit code = 0\n")
        if cmd[:2] == ["launchctl", "bootstrap"]:
            started["value"] = True
            return _proc(0)
        return _proc(0)

    ctrl = cw.SystemServiceController(
        platform="darwin", run_cmd=fake_run, sleep=lambda _s: None, timeout=0.05, poll_interval=0)
    ctrl.start_service(
        tmp_path,
        cw.ManagedService("mail-autostart", "launchd", label, str(plist)))

    ops = [cmd[1] for cmd in calls]
    assert "bootstrap" in ops and "kickstart" in ops


def test_launchd_start_reports_kickstart_failure(tmp_path):
    label = "org.example.dashboard"
    uid = os.getuid()
    expected = f'Could not find service "{label}" in domain for user gui: {uid}'

    def fake_run(cmd, **_kwargs):
        if cmd[:2] == ["launchctl", "print"]:
            return _proc(113, stderr=expected + "\n")
        if cmd[:2] == ["launchctl", "bootstrap"]:
            return _proc(0)
        if cmd[:2] == ["launchctl", "kickstart"]:
            return _proc(5, stderr="kickstart failed\n")
        return _proc(0)

    ctrl = cw.SystemServiceController(
        platform="darwin", run_cmd=fake_run, sleep=lambda _s: None, timeout=0.05, poll_interval=0)
    with pytest.raises(cw.ServiceControlError, match="Failed to kickstart"):
        ctrl.start_service(
            tmp_path, cw.ManagedService("dashboard", "launchd", label, str(tmp_path / "dash.plist")))


def test_launchd_wait_requires_a_current_pid_not_previous_exit(tmp_path):
    ctrl = cw.SystemServiceController(
        platform="darwin",
        run_cmd=lambda _cmd, **_kw: _proc(
            0, stdout="state = running\nruns = 1\nlast exit code = 0\n"),
        sleep=lambda _s: None, timeout=0.01, poll_interval=0)
    with pytest.raises(cw.ServiceControlError, match="org.example.dashboard did not start"):
        ctrl._wait_launchd_running("gui/1", "org.example.dashboard")


def test_run_blocks_on_running_writer_missing_from_stop_plan(tmp_path, capsys):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    ctrl = FakeController(_sample_services())
    plan = _plan("ready", "MANAGED_PROJECT_SCOPE", 0, writers=[
        {"id": "org.example.extra", "kind": "systemd-user", "state": "running",
         "path": "/tmp/fixture-extra.service"},
    ])
    rc = cw.main(["run", "--home", str(home), "--dry-run", "--json"], controller=ctrl,
                 cli_runner=lambda _cli, _args: _proc(0, stdout=json.dumps(plan)))
    payload = json.loads(capsys.readouterr().out)
    assert rc == cw.EXIT_BLOCKED
    assert payload["reason"] == "CUTOVER_ACTIVE_WRITER"
    assert [w["id"] for w in payload["active_writers"]] == ["org.example.extra"]
    assert ctrl.events == []


def test_rollback_refusal_without_writing_restarts_services(tmp_path, capsys):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    backup_dir = home / cw.BACKUPS_REL / "run-committed"
    backup_dir.mkdir(parents=True, mode=0o700)
    _json_file(backup_dir / "manifest.json", {"phase": "committed"})
    ctrl = FakeController(_sample_services())

    rc = cw.main(["rollback", "--home", str(home), "--backup", str(backup_dir), "--json"],
                 controller=ctrl, cli_runner=lambda _cli, _args: _proc(2, stderr="CUTOVER_SOURCE_CHANGED\n"))
    payload = json.loads(capsys.readouterr().out)
    assert rc == cw.EXIT_BLOCKED
    assert payload["reason"] == "CUTOVER_ROLLBACK_BLOCKED"
    assert json.loads((backup_dir / "manifest.json").read_text(encoding="utf-8"))["phase"] == "committed"
    assert not (home / cw.SENTINEL_REL).exists()
    assert {name for op, name in ctrl.events if op == "start"} == {svc.id for svc in _sample_services()}


def test_rollback_restart_failure_lists_remaining_commands_not_rollback(tmp_path, capsys):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    backup_dir = home / cw.BACKUPS_REL / "run-committed"
    backup_dir.mkdir(parents=True, mode=0o700)
    _json_file(backup_dir / "manifest.json", {"phase": "committed"})
    ctrl = FakeController(_sample_services(), fail_start_id="mail-server")

    rc = cw.main(["rollback", "--home", str(home), "--backup", str(backup_dir), "--json"],
                 controller=ctrl, cli_runner=lambda _cli, _args: _proc(0, stdout="CUTOVER_ROLLED_BACK\n"))
    payload = json.loads(capsys.readouterr().out)
    assert rc == cw.EXIT_UNKNOWN
    assert payload["status"] == "ROLLBACK_RESTART_FAILED"
    assert payload["rollback_command"] == ""
    assert payload["recovery_steps"][0].endswith("bin/agentstack-mailctl start")
    assert (home / cw.SENTINEL_REL).is_file()


def test_launchd_start_waits_for_a_pid_and_names_the_job(tmp_path):
    ctrl = cw.SystemServiceController(
        platform="darwin", run_cmd=lambda _cmd, **_kw: _proc(0, stdout="state = running\npid = 123\n"),
        sleep=lambda _s: None, timeout=0.01, poll_interval=0)
    ctrl._wait_launchd_running("gui/1", "org.example.dashboard")

    ctrl_missing = cw.SystemServiceController(
        platform="darwin", run_cmd=lambda _cmd, **_kw: _proc(0, stdout="state = waiting\n"),
        sleep=lambda _s: None, timeout=0.01, poll_interval=0)
    with pytest.raises(cw.ServiceControlError, match="org.example.dashboard did not start"):
        ctrl_missing._wait_launchd_running("gui/1", "org.example.dashboard")


def test_cli_runner_does_not_time_out_apply_or_rollback(monkeypatch):
    seen = []

    def run(_cmd, **kwargs):
        seen.append(kwargs.get("timeout"))
        return _proc(0)

    monkeypatch.setattr(cw.subprocess, "run", run)
    cw._default_cli_runner(Path("cli"), ["apply", "--home", "home"])
    cw._default_cli_runner(Path("cli"), ["rollback", "--backup", "backup"])
    cw._default_cli_runner(Path("cli"), ["plan"])
    assert seen == [None, None, 120]


def test_scope_python_prefers_recorded_mail_venv_over_configured_python(tmp_path, monkeypatch):
    home = tmp_path / "home"
    venv = home / "mail-service/candidates/test/venv"
    venv_bin = venv / "bin"
    venv_bin.mkdir(parents=True, mode=0o700)
    venv_python = venv_bin / "python"
    venv_python.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    venv_python.chmod(0o700)
    _json_file(home / "install-state.json", {"agent_mail": {"candidate_venv": str(venv)}})

    configured = tmp_path / "system-python"
    configured.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    configured.chmod(0o700)
    monkeypatch.setenv("AGENTSTACK_PYTHON", str(configured))

    # env.sh points AGENTSTACK_PYTHON at the system interpreter; the recorded
    # Mail virtualenv still wins so apply/rollback can import agentstack_mail.
    assert cw._scope_python(home) == venv_python

    _json_file(home / "install-state.json", {"agent_mail": {}})
    assert cw._scope_python(home) == configured


@pytest.mark.parametrize("stage_rc,stage_err,expected", [
    (0, "", "ok"),
    (2, "CUTOVER_UNVERIFIED (PlannerUnavailable)", "CUTOVER_UNVERIFIED (PlannerUnavailable)"),
])
def test_dry_run_with_writers_still_rehearses(tmp_path, capsys, monkeypatch, stage_rc, stage_err, expected):
    home = tmp_path / "home"
    home.mkdir(mode=0o700)
    ctrl = FakeController(_sample_services())
    plan = _plan("ready", "MANAGED_PROJECT_SCOPE", 0, writers=[_harness_writer()])
    calls: list[list[str]] = []

    def runner(_cli: Path, args: list[str], **_kwargs) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        if args[0] == "plan":
            return _proc(0, stdout=json.dumps(plan))
        return _proc(stage_rc, stdout="CUTOVER_REHEARSED" if stage_rc == 0 else "", stderr=stage_err)

    monkeypatch.setattr(cw, "_payload_blocker", lambda _home: "")
    monkeypatch.setattr(cw, "_default_cli_runner", runner)
    rc = cw.main(["run", "--home", str(home), "--dry-run", "--json"], controller=ctrl,
                 cli_runner=cw._default_cli_runner)
    payload = json.loads(capsys.readouterr().out)
    assert rc == cw.EXIT_BLOCKED
    assert payload["status"] == "BLOCKED" and payload["reason"] == "CUTOVER_ACTIVE_WRITER"
    assert payload["stage"] == expected
    assert [args[0] for args in calls] == ["plan", "rehearse"]
    assert ctrl.events == []
    assert not (home / cw.SENTINEL_REL).exists()


def _process_table_shim(directory: Path) -> Path:
    """A sitecustomize.py that gives child processes an empty process table."""
    directory.mkdir(parents=True, mode=0o700)
    shim = directory / "sitecustomize.py"
    shim.write_text(
        "try:\n"
        "    import scope_migrate_checks\n"
        "except Exception:\n"
        "    pass\n"
        "else:\n"
        "    scope_migrate_checks._process_table = lambda **kwargs: []\n",
        encoding="utf-8",
    )
    shim.chmod(0o600)
    return directory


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
    source.mail.parent.chmod(0o700)
    with closing(sqlite3.connect(source.mail)) as db, db:
        db.execute("UPDATE file_reservations SET released_ts='2025-01-01T00:00:00Z'")

    home = tmp_path / "stack"
    user = tmp_path / "user"
    stubs = tmp_path / "commands"
    for folder in (home / "connections", home / "mail-service/runtime", user, stubs):
        folder.mkdir(parents=True, mode=0o700)
    home.chmod(0o700)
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
    shim_dir = _process_table_shim(tmp_path / "process-shim")
    inherited_path = os.environ.get("PYTHONPATH", "")
    monkeypatch.setenv("PYTHONPATH", str(shim_dir) + (os.pathsep + inherited_path if inherited_path else ""))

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
    for path in tmp_path.rglob("*"):
        if path.is_dir() and not path.is_symlink():
            path.chmod(0o700)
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


def _run_installer_helpers(
    install_dir: Path,
    user_home: Path,
    path_env: str,
    *,
    project_key: str,
    mail_db: Path,
    mail_env: Path,
    mail_deployment: Path,
    mcp_url: str,
    port: int,
    python_path: str = "",
) -> None:
    """Run real install_payload + install_child_mcp_proxy + write_manifest into isolated home."""
    installer = (ROOT / "scripts/install.sh").read_text(encoding="utf-8")

    def extract(name: str, end_marker: str = "\n}\n") -> str:
        marker = f"{name}() {{"
        body = installer.split(marker, 1)[1].split(end_marker, 1)[0]
        return f"{marker}{body}{end_marker}"

    def extract_array(name: str) -> str:
        body = installer.split(f"\n{name}=(\n", 1)[1].split("\n)\n", 1)[0]
        return f"{name}=(\n{body}\n)"

    repo_head = subprocess.check_output(
        ["git", "-C", str(ROOT), "rev-parse", "HEAD"], text=True, timeout=5
    ).strip()
    candidate_venv = install_dir / "mail-service/candidates/test/venv"
    candidate_venv.mkdir(parents=True, mode=0o700, exist_ok=True)
    (candidate_venv / ".orrery-venv-origin.json").write_text('{"managed_checkout_build":true}\n', encoding="utf-8")
    (candidate_venv / ".orrery-venv-origin.json").chmod(0o600)
    (mail_deployment.with_name("mail-origin.json")).write_text('{"managed_checkout_build":true}\n', encoding="utf-8")
    (mail_deployment.with_name("mail-origin.json")).chmod(0o600)

    variables = {
        "TIER": "tier0",
        "DRY_RUN": "false",
        "REPO_ROOT": str(ROOT),
        "SCRIPT_DIR": str(ROOT / "scripts"),
        "INSTALL_DIR": str(install_dir),
        "HOOKS_DIR": str(install_dir / "hooks"),
        "SKILLS_DIR": str(install_dir / "skills"),
        "DASHBOARD_DIR": str(install_dir / "dashboard"),
        "BIN_DIR": str(install_dir / "bin"),
        "RUNTIME_DIR": str(install_dir / "runtime"),
        "PERSISTENT_PROFILES_DIR": str(install_dir / "runtime/persistent"),
        "CONNECTIONS_DIR": str(install_dir / "connections"),
        "ENV_FILE": str(install_dir / "env.sh"),
        "MANIFEST": str(install_dir / "install-state.json"),
        "SAFE_MERGE_RESULT_FILE": str(install_dir / "runtime/settings-merge-result.json"),
        "MCP_MERGE_RESULT_FILE": str(install_dir / "runtime/claude-mcp-merge-result.json"),
        "PYTHON_BIN": sys.executable,
        "MERGE_SETTINGS_SCRIPT": str(ROOT / "scripts/lib/merge_settings.py"),
        "MERGE_CLAUDE_MCP_SCRIPT": str(ROOT / "scripts/lib/merge_claude_mcp.py"),
        "RUNTIME_SCHEMA_SOURCE": str(ROOT / "packages/agentstack_mail/src/agentstack_mail/schema_contract.py"),
        "RUNTIME_FIXTURE_SOURCE": str(ROOT / "packages/agentstack_mail/fixtures/global-server-s2a.json"),
        "NATIVE_MAIL_PACKAGE_SOURCE": str(ROOT / "packages/agentstack_mail"),
        "NATIVE_MAIL_SERVICE_ROOT": str(install_dir / "mail-service"),
        "NATIVE_MAIL_STATE_ROOT": str(mail_db.parent),
        "NATIVE_MAIL_VENV": str(candidate_venv),
        "NATIVE_MAIL_ENV": str(mail_env),
        "NATIVE_MAIL_RUNNER": str(mail_env.parent / "run-agentstack-mail.sh"),
        "NATIVE_MAIL_DEPLOYMENT": str(mail_deployment),
        "NATIVE_MAIL_ENROLL_BIN": "",
        "NATIVE_MAIL_SOURCE_ID": repo_head,
        "NATIVE_MAIL_DEPLOYMENT_IDENTIFIED": "true",
        "NATIVE_MAIL_ENROLL_AVAILABLE": "false",
        "NATIVE_MAIL_AUTOSTART_MANAGED_BY_INSTALL": "false",
        "AGENT_MAIL_NAME_CAPABILITY_JSON": '{"status":"honored"}',
        "MAIL_UPDATE_RESULT": "",
        "MAIL_HTTP_BEARER_MODE": "auto",
        "MAIL_AUTOSTART_LABEL": "",
        "MAIL_WATCHER_LABEL": "",
        "CLAUDE_SKILLS_DIR": str(user_home / ".claude/skills"),
        "CODEX_SKILLS_DIR": str(user_home / ".codex/skills"),
        "GEMINI_SKILLS_DIR": str(user_home / ".gemini/skills"),
        "PORT": str(port),
        "LABEL_PREFIX": "org.example.isolated",
        "LABEL": "org.example.isolated.agentdashboard",
        "PROJECT_KEY": project_key,
        "EXTRA_PROTECTED_ROOTS": "",
        "DELIVERABLE_ROOTS": "",
        "LANG_SETTING": "en",
        "MURMUR_SETTING": "0",
        "SPAWN_DIRS_SETTING": "",
        "SPAWN_ROOTS_SETTING": "",
        "WORKTREE_ROOT_SETTING": "",
        "CODEX_SANDBOX_SETTING": "",
        "CHILD_SANDBOX_SETTING": "",
        "CODEX_CHILD_APPROVAL_SETTING": "",
        "CODEX_CHILD_CONFIG_OVERLAY_SETTING": "",
        "CODEX_NETWORK_SETTING": "",
        "CHILD_DEFAULT_TOOLS_SETTING": "",
        "CODEX_ADD_DIRS_SETTING": "",
        "CHILD_RESUME_RETENTION_DAYS_SETTING": "",
        "CODEX_BIN_SETTING": "",
        "PORTRAITS_DIR_SETTING": "",
        "CUSTOM_PORTRAITS_SETTING": "",
        "CODEX_MODELS_SETTING": "",
        "DSH_NODE": "",
        "MANAGED_SPAWN_CONFIG_SETTING": "",
        "MAIL_LAUNCHD_LABEL_SETTING": "",
        "DASHBOARD_LOG": str(install_dir / "runtime/dashboard.log"),
        "DASHBOARD_LOG_MAX_BYTES": "1048576",
        "DASHBOARD_LOG_BACKUPS": "3",
        "DASHBOARD_RESTART_DELAY": "2",
        "MAIL_DIR": str(install_dir / "mail-service"),
        "MAIL_DB": str(mail_db),
        "MAIL_ENV": str(mail_env),
        "MAIL_HOME": str(install_dir / "mail"),
        "SIGNALS_DIR": str(mail_db.parent / "offline-signals"),
        "MCP_URL": mcp_url,
        "CLAUDE_JSON": str(user_home / ".claude.json"),
        "TERMINAL": "",
        "AUTO_OPEN_CHILD_SETTING": "0",
    }
    shell_script = "\n".join([
        "set -euo pipefail",
        *[f"{k}={shlex.quote(v)}" for k, v in variables.items()],
        extract_array("RUNTIME_CLIENT_CONTRACT_SOURCES"),
        extract_array("RUNTIME_PUBLIC_ENTRY_SOURCES"),
        "plan() { :; }",
        "warn() { :; }",
        'copy_core_tree() { mkdir -p "$HOOKS_DIR"; cp "$REPO_ROOT/hooks/installed-env.py" "$HOOKS_DIR/installed-env.py"; }',
        extract("install_payload"),
        extract("install_child_mcp_proxy"),
        extract("write_manifest", "\nPY\n}\n"),
        "install_payload",
        "install_child_mcp_proxy",
        f'write_manifest none "" nohup {shlex.quote(str(install_dir / "mail-service/runtime/agentstack-mail.pid"))}',
    ])
    env = {
        "HOME": str(user_home),
        "PATH": path_env,
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    if python_path:
        env["PYTHONPATH"] = python_path
    done = subprocess.run(
        ["/bin/bash", "-c", shell_script],
        cwd=str(ROOT),
        stdin=subprocess.DEVNULL,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert done.returncode == 0, done.stderr


def test_e2e_installed_layout_cutover_run_completes(tmp_path, monkeypatch, capsys):
    """An install.sh payload must run apply end to end, not only from a checkout."""
    tmp_path = tmp_path.resolve()
    source, projects = legacy_fixture(SimpleNamespace(root=tmp_path))
    source.mail.parent.chmod(0o700)
    with closing(sqlite3.connect(source.mail)) as db, db:
        db.execute("UPDATE file_reservations SET released_ts='2025-01-01T00:00:00Z'")

    home, user, stubs = tmp_path / "stack", tmp_path / "user", tmp_path / "commands"
    for folder in (home / "connections", home / "mail-service/runtime", home / "runtime",
                   home / "bin", home / "hooks", home / "skills", user, stubs):
        folder.mkdir(parents=True, mode=0o700)
    home.chmod(0o700)
    for name, body in {"tmux": 'echo "no server running on fixture-socket" >&2; exit 1',
                       "systemctl": "exit 0", "launchctl": "exit 0",
                       "systemd-run": "exit 0", "lsof": "exit 0"}.items():
        stub = stubs / name
        stub.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        stub.chmod(0o700)
    path_env = str(stubs) + os.pathsep + os.environ["PATH"]
    monkeypatch.setenv("HOME", str(user))
    # macOS hands out temporary directories behind a symlink (/var -> /private/var).
    (tmp_path / "linked-tmp").symlink_to(user, target_is_directory=True)
    monkeypatch.setenv("TMPDIR", str(tmp_path / "linked-tmp"))
    monkeypatch.setattr(tempfile, "tempdir", None)
    monkeypatch.setenv("TMUX_TMPDIR", str(user))
    monkeypatch.setenv("AGENTSTACK_SCOPE_TMUX_ROOT", str(user))
    monkeypatch.setenv("AGENTSTACK_SCOPE_TMUX_ROOT_ONLY", "1")
    monkeypatch.setenv("AGENTSTACK_SCOPE_TOOL_DIRS", str(stubs))
    monkeypatch.setenv("PATH", path_env)
    monkeypatch.setenv("AGENTSTACK_SCOPE_SERVICE_MANAGER", "launchd" if sys.platform == "darwin" else "systemd")
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    monkeypatch.setenv("AGENTSTACK_PYTHON", sys.executable)
    shim_dir = _process_table_shim(tmp_path / "process-shim")
    inherited = os.environ.get("PYTHONPATH", "")
    monkeypatch.setenv("PYTHONPATH", str(shim_dir) + (os.pathsep + inherited if inherited else ""))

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
        "installed_capabilities": {"instance_origin_key_v1": True},
    })
    _exports_file(home / "env.sh", AGENTSTACK_PROJECT_KEY=projects[1],
                  AGENTSTACK_EXTRA_PROTECTED_ROOTS="", AGENTSTACK_MAIL_DB=source.mail,
                  AGENTSTACK_MCP_URL=url, AGENTSTACK_PYTHON=sys.executable)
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
        "tool": "agentstack-codex-app", "install_dir": str(bridge),
        "runtime_dir": str(source.delivery.parent), "project_key": projects[2],
        "agent_mail_url": url, "signals_dir": str(signals),
        "service": {"kind": "nohup", "pidfile": str(source.delivery.parent / "bridge-supervisor.pid")},
    })

    _run_installer_helpers(
        home, user, path_env,
        project_key=projects[1], mail_db=source.mail, mail_env=service_env,
        mail_deployment=deployment, mcp_url=url, port=port, python_path=str(shim_dir),
    )
    assert (home / "bin/lib/scope_namespace/namespace_plan.py").is_file()
    with open(home / "bin/lib/scope_migrate_checks.py", "a", encoding="utf-8") as stream:
        stream.write("\n_process_table = lambda **kwargs: []\n")
    for path in tmp_path.rglob("*"):
        if path.is_dir() and not path.is_symlink():
            path.chmod(0o700)

    pidfile = home / "mail-service/runtime/agentstack-mail.pid"
    services = [
        cw.ManagedService("dashboard", "systemd-user", "org.example.dashboard.service"),
        cw.ManagedService("mail-server", "nohup", str(pidfile), is_mail=True),
    ]
    ctrl = EphemeralMailController("127.0.0.1", port, pidfile, services)
    ctrl.start_mail_listener()
    holder = sqlite3.connect(source.mail)
    assert holder.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
    holder.execute("PRAGMA wal_autocheckpoint=0")
    with holder:
        holder.execute("UPDATE file_reservations SET released_ts='2025-01-02T00:00:00Z'")
    wal = Path(str(source.mail) + "-wal")
    assert wal.stat().st_size > 0
    original_stop = ctrl.stop_service
    def stop_and_close(h, svc):
        if svc.is_mail:
            holder.close()
        original_stop(h, svc)
    ctrl.stop_service = stop_and_close
    try:
        spec = importlib.util.spec_from_file_location(
            "installed_cutover_wrapper", home / "bin/lib/cutover_wrapper.py")
        installed = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = installed
        spec.loader.exec_module(installed)
        dry = installed.main(["run", "--home", str(home), "--canonical-project-id", "1",
                              "--dry-run", "--json"], controller=ctrl)
        dry_out = json.loads(capsys.readouterr().out)
        assert dry == 0, dry_out
        assert dry_out["status"] == "DRY_RUN" and dry_out["stage"] == "ok"
        assert dry_out["caution"] == installed.ROLLBACK_CAUTION
        assert ctrl.events == []
        rc = installed.main(["run", "--home", str(home), "--canonical-project-id", "1", "--json"],
                            controller=ctrl)
        run_out = json.loads(capsys.readouterr().out)
        assert rc == 0, run_out
        assert run_out["status"] == "CUTOVER_COMPLETE"
        assert run_out["caution"] == installed.ROLLBACK_CAUTION
        assert Path(run_out["backup"]).joinpath("manifest.json").is_file()
        assert not (home / installed.SENTINEL_REL).exists()
        assert query(source.mail, "SELECT value FROM namespace_metadata WHERE key='scope_mode'") == [("instance",)]
        assert read_scope(home).canonical_project_key == projects[1]
        assert ctrl.events == [
            ("stop", "dashboard"), ("stop", "mail-server"),
            ("start", "mail-server"), ("mail_ready", url), ("start", "dashboard"),
        ]
    finally:
        ctrl.stop_mail_listener()


def test_e2e_legacy_macos_style_upgrade_install_and_preflight_ready(tmp_path, monkeypatch):
    """Isolated legacy upgrade with Homebrew 0775 tmux, proxy-only codex_app, and no Cockpit."""
    tmp_path = tmp_path.resolve()
    source, projects = legacy_fixture(SimpleNamespace(root=tmp_path))
    source.mail.parent.chmod(0o700)
    with closing(sqlite3.connect(source.mail)) as db, db:
        db.execute("UPDATE file_reservations SET released_ts='2025-01-01T00:00:00Z'")

    home = tmp_path / "isolated-home"
    user = tmp_path / "user-home"
    for folder in (home / "connections", home / "mail-service/runtime", home / "runtime",
                   home / "bin", home / "hooks", home / "skills", user):
        folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    home.chmod(0o700)
    shim_dir = _process_table_shim(tmp_path / "process-shim")

    # Simulate standard Homebrew macOS layout: 0775 bin & Cellar dirs, symlink -> 0555 binary.
    brew_prefix = tmp_path / "opt/homebrew"
    brew_bin = brew_prefix / "bin"
    cellar_bin = brew_prefix / "Cellar/tmux/3.5a/bin"
    for folder in (brew_prefix, brew_bin, brew_prefix / "Cellar",
                   brew_prefix / "Cellar/tmux", brew_prefix / "Cellar/tmux/3.5a", cellar_bin):
        folder.mkdir(parents=True, exist_ok=True)
        folder.chmod(0o775)
    real_tmux = cellar_bin / "tmux"
    real_tmux.write_text('#!/bin/sh\necho "no server running on fixture-socket" >&2\nexit 1\n', encoding="utf-8")
    real_tmux.chmod(0o555)
    brew_tmux = brew_bin / "tmux"
    brew_tmux.symlink_to(Path("../Cellar/tmux/3.5a/bin/tmux"))

    # Stub platform service manager in a safe dir.
    sys_stubs = tmp_path / "sys-stubs"
    sys_stubs.mkdir(mode=0o700)
    for name in ("systemctl", "launchctl", "lsof", "systemd-run"):
        stub = sys_stubs / name
        stub.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        stub.chmod(0o755)

    tool_dirs = f"{brew_bin}{os.pathsep}{sys_stubs}"
    path_env = f"{brew_bin}{os.pathsep}{sys_stubs}{os.pathsep}/usr/bin:/bin"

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
        "kind": "orrery-mail-deployment-v1",
        "source_id": "fixture-build",
        "state_root": str(source.mail.parent),
        "service_env": str(service_env),
        "mcp_url": url,
        "installed_capabilities": {"instance_origin_key_v1": True},
    })
    _exports_file(
        home / "env.sh",
        AGENTSTACK_PROJECT_KEY=projects[1],
        AGENTSTACK_EXTRA_PROTECTED_ROOTS="",
        AGENTSTACK_MAIL_DB=source.mail,
        AGENTSTACK_MCP_URL=url,
        AGENTSTACK_PYTHON=sys.executable,
    )
    _json_file(home / "connections/local.json", {
        "kind": "orrery-mail-connection-v1",
        "mcp_url": url,
        "mail_env": str(service_env),
    })
    # Legacy install-state.json: NO resolved_tools / tmux entry, NO codex_app bridge record.
    _json_file(home / "install-state.json", {
        "schema_version": 1,
        "repo_root": str(ROOT),
        "agent_mail": {
            "deployment_identified": True,
            "service_env": str(service_env),
            "deployment_metadata": str(deployment),
        },
        "env": {"AGENTSTACK_PROJECT_KEY": projects[1]},
    })
    # Pre-existing codex_app directory without its own install-state.json.
    legacy_codex = home / "integrations/codex_app"
    legacy_codex.mkdir(parents=True, mode=0o700)

    # Run the real install.sh payload + child MCP proxy + manifest writer into isolated home.
    _run_installer_helpers(
        home, user, path_env,
        project_key=projects[1],
        mail_db=source.mail,
        mail_env=service_env,
        mail_deployment=deployment,
        mcp_url=url,
        port=port,
        python_path=str(shim_dir),
    )

    with open(home / "bin/lib/scope_migrate_checks.py", "a", encoding="utf-8") as stream:
        stream.write("\n_process_table = lambda **kwargs: []\n")

    installed_cli = home / "bin/agentstack-cutover"
    installed_lib = home / "bin/lib/cutover_wrapper.py"
    assert installed_cli.is_file() and os.access(installed_cli, os.X_OK)
    assert installed_lib.is_file()
    # The apply/rollback payload ships with the install: no checkout needed.
    assert (home / "scripts/lib/scope_migrate_apply.py").is_file()
    assert (home / "bin/lib/scope_migrate_data.py").is_file()
    assert (home / "bin/lib/scope_migrate_signals.py").is_file()
    monkeypatch.setattr(cw, "_scope_cli", lambda _home: home / "bin/agentstack-scope-migrate")
    assert cw._payload_blocker(home) == ""

    manifest = json.loads((home / "install-state.json").read_text(encoding="utf-8"))
    assert manifest["resolved_tools"]["tmux"] == str(brew_tmux)
    assert str(installed_cli) in manifest["owned_files"]
    assert str(installed_lib) in manifest["owned_files"]
    assert manifest["integrations"]["codex_app"]["mode"] == "child-mcp-proxy"
    assert not (home / "integrations/codex_app/install-state.json").exists()

    pidfile = home / "mail-service/runtime/agentstack-mail.pid"
    ctrl = EphemeralMailController("127.0.0.1", port, pidfile, [])
    ctrl.start_mail_listener()
    try:
        sub_env = {
            "HOME": str(user),
            "TMPDIR": str(user),
            "TMUX_TMPDIR": str(user),
            "AGENTSTACK_HOME": str(home),
            "AGENTSTACK_LABEL_PREFIX": TEST_LABEL_PREFIX,
            "AGENTSTACK_PYTHON": sys.executable,
            "AGENTSTACK_SCOPE_TOOL_DIRS": tool_dirs,
            "AGENTSTACK_SCOPE_SERVICE_MANAGER": "launchd" if sys.platform == "darwin" else "systemd",
            "PATH": path_env,
            "PYTHONPATH": str(shim_dir),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        # 1. Installed agentstack-cutover preflight succeeds with exit 0 (ready).
        pre = subprocess.run(
            [str(installed_cli), "preflight", "--home", str(home), "--json"],
            env=sub_env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert pre.returncode == 0, f"stdout={pre.stdout}\nstderr={pre.stderr}"
        plan = json.loads(pre.stdout)
        reason_codes = {r["code"] for r in plan.get("reasons", [])}
        assert plan["cutover"]["result"] == "ready"
        assert "WRITER_STATE_UNVERIFIED" not in reason_codes
        assert "PREFLIGHT_TOOL" not in reason_codes
        assert "CAPABILITY_MISSING_COCKPIT_CLEAN_ENV_V1" not in reason_codes

        # 2. Security fail-closed: world-writable 0777 tmux directory must block preflight.
        world_bin = tmp_path / "world-bin"
        world_bin.mkdir()
        world_bin.chmod(0o777)
        world_tmux = world_bin / "tmux"
        world_tmux.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        world_tmux.chmod(0o755)
        bad_manifest = dict(manifest)
        bad_manifest["resolved_tools"] = dict(manifest["resolved_tools"], tmux=str(world_tmux))
        _json_file(home / "install-state.json", bad_manifest)

        blocked_world = subprocess.run(
            [str(installed_cli), "preflight", "--home", str(home), "--json"],
            env=sub_env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert blocked_world.returncode != 0
        world_codes = {r["code"] for r in json.loads(blocked_world.stdout).get("reasons", [])}
        assert "PREFLIGHT_TOOL" in world_codes

        # 3. Security fail-closed: symlink inside world-writable dir pointing to safe target blocks.
        world_link = world_bin / "tmux-link"
        world_link.symlink_to(real_tmux)
        bad_link_manifest = dict(manifest)
        bad_link_manifest["resolved_tools"] = dict(manifest["resolved_tools"], tmux=str(world_link))
        _json_file(home / "install-state.json", bad_link_manifest)

        blocked_link = subprocess.run(
            [str(installed_cli), "preflight", "--home", str(home), "--json"],
            env=sub_env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert blocked_link.returncode != 0
        link_codes = {r["code"] for r in json.loads(blocked_link.stdout).get("reasons", [])}
        assert "PREFLIGHT_TOOL" in link_codes
    finally:
        ctrl.stop_mail_listener()
