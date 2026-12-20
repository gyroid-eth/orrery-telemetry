"""Read-only preflight checks shared by the migration plan and apply path."""

from __future__ import annotations

import json
import os
from pathlib import Path
import pathlib
import shlex
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time

import pytest

from bin.lib import scope_migrate
from bin.lib import scope_migrate_checks as checks
from scripts.lib import install_examples
from test_scope_migration_plan import (
    ROOT,
    Stack,
    _render_scope_service_units,
    _scope_manager_double,
    run,
    stack_env,
)


def _write_executable(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    path.chmod(0o700)
    return path


def _fake_tmux(tmp_path: Path) -> Path:
    return _write_executable(tmp_path / "probe-bin/tmux", """#!/bin/sh
printf '%s\\n' "$@" > "$FAKE_ARGV"
env > "$FAKE_ENV_OUT"
printf '%s\\n' "$FAKE_ROWS"
if [ -n "$FAKE_STDERR" ]; then printf '%s\\n' "$FAKE_STDERR" >&2; fi
exit "${FAKE_RC:-0}"
""")


def _session_probe(tmp_path, monkeypatch, *, rows="", rc=0, stderr=""):
    # Accept the historical 3-column fixture rows, but send 4 columns to the
    # strict production parser; intentionally broken rows stay broken.
    normalized = []
    for index, line in enumerate(rows.splitlines(), 1):
        columns = line.split("\t")
        normalized.append(f"%{index}\t{line}" if len(columns) == 3 else line)
    rows = "\n".join(normalized)
    tmux = _fake_tmux(tmp_path)
    argv_log = tmp_path / "probe-argv"
    env_log = tmp_path / "probe-env"
    monkeypatch.setenv("FAKE_ARGV", str(argv_log))
    monkeypatch.setenv("FAKE_ENV_OUT", str(env_log))
    monkeypatch.setenv("FAKE_ROWS", rows)
    monkeypatch.setenv("FAKE_STDERR", stderr)
    monkeypatch.setenv("FAKE_RC", str(rc))
    monkeypatch.setenv("LC_ALL", "C")
    monkeypatch.setenv("TMUX", f"/tmp/other-tmux-server,{os.getpid()},0")
    monkeypatch.setenv("TMUX_PANE", "%999")
    monkeypatch.setattr(checks, "resolve_tool", lambda *args, **kwargs: str(tmux))
    monkeypatch.setattr(checks, "managed_tmux_sockets",
                        lambda environ=None, **kwargs: ([tmp_path / "managed.sock"], []))
    return argv_log, env_log


def test_inspect_sessions_ignores_lc_all_and_inherited_tmux(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    rows = f"ClaudeOne\tclaude\t{work}\nmail-watcher\tpython3\t{work}"
    argv_log, env_log = _session_probe(tmp_path, monkeypatch, rows=rows)

    sessions, notes, issues = scope_migrate.inspect_sessions({}, state={})

    assert issues == [] and notes == []
    assert {session["name"] for session in sessions} == {"ClaudeOne", "mail-watcher"}
    assert all(session["source"] == "tmux" for session in sessions)
    argv = argv_log.read_text().splitlines()
    assert argv[:3] == ["-S", str(tmp_path / "managed.sock"), "list-panes"]
    environment = dict(line.split("=", 1) for line in env_log.read_text().splitlines()
                       if "=" in line)
    assert "TMUX" not in environment and "TMUX_PANE" not in environment
    assert "LC_ALL" not in environment
    assert environment["LC_MESSAGES"] == "C"
    assert environment["LC_CTYPE"] in {"C.UTF-8", "en_US.UTF-8", "UTF-8", "utf8"}


def _unix_socket(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(str(path))
    path.chmod(0o600)


@pytest.fixture
def short_path():
    # Unix socket addresses and shebangs have independent byte limits.
    with tempfile.TemporaryDirectory(prefix="scope-", dir="/tmp") as directory:
        yield Path(directory).resolve()


def test_inspect_sessions_reports_missing_tmux_tool_as_missing(tmp_path, monkeypatch):
    empty = tmp_path / "empty-tools"
    empty.mkdir(mode=0o700)
    monkeypatch.setenv("AGENTSTACK_SCOPE_TOOL_DIRS", str(empty))
    monkeypatch.setattr(
        checks, "managed_tmux_sockets",
        lambda environ=None, **kwargs: ([tmp_path / "managed.sock"], []))
    missing = str(tmp_path / "gone/Cellar/tmux/3.8/bin/tmux")
    state = {"resolved_tools": {"tmux": missing}}

    sessions, notes, issues = scope_migrate.inspect_sessions({}, state=state)

    assert sessions == []
    assert any("missing" in note for note in notes), notes
    assert any("missing" in issue["message"] for issue in issues), issues
    assert all("ownership/mode" not in issue["message"] for issue in issues)


def test_managed_sockets_are_enumerated_and_permission_checked(short_path):
    base = short_path
    global_dir = base / f"orrery-tmux-{os.getuid()}"
    global_dir.mkdir(parents=True)
    global_dir.chmod(0o700)
    _unix_socket(global_dir / "one.sock")
    _unix_socket(global_dir / "two.sock")
    legacy = base / f"tmux-{os.getuid()}"
    legacy.mkdir()
    legacy.chmod(0o700)
    _unix_socket(legacy / "default")

    sockets, issues = checks.managed_tmux_sockets(
        {"TMUX_TMPDIR": str(base)}, base=base)
    assert issues == []
    assert {path.name for path in sockets} == {"one.sock", "two.sock", "default"}

    for mode in (0o770, 0o660):
        (global_dir / "two.sock").chmod(mode)
        sockets, issues = checks.managed_tmux_sockets(
            {"TMUX_TMPDIR": str(base)}, base=base)
        assert issues == []
        assert {path.name for path in sockets} == {"one.sock", "two.sock", "default"}

    (global_dir / "two.sock").chmod(0o666)
    sockets, issues = checks.managed_tmux_sockets(
        {"TMUX_TMPDIR": str(base)}, base=base)
    assert [path.name for path in sockets] == ["one.sock", "default"]
    assert [issue["code"] for issue in issues] == ["WRITER_STATE_UNVERIFIED"]


def test_inspect_sessions_rejects_one_malformed_row(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    rows = f"GoodOne\tclaude\t{work}\nBroken\trow"
    _session_probe(tmp_path, monkeypatch, rows=rows)

    sessions, _, issues = scope_migrate.inspect_sessions({}, state={})

    assert sessions == []
    assert [issue["code"] for issue in issues] == ["WRITER_STATE_UNVERIFIED"]
    assert "malformed" in issues[0]["message"].lower()


@pytest.mark.parametrize("stderr", [
    "no server running on /tmp/tmux-1000/default",
    "error connecting to /tmp/tmux-1000/default (No such file or directory)",
])
def test_inspect_sessions_normalizes_a_missing_server_to_zero(tmp_path, monkeypatch, stderr):
    _session_probe(tmp_path, monkeypatch, rc=1, stderr=stderr)

    sessions, notes, issues = scope_migrate.inspect_sessions({}, state={})

    assert sessions == [] and notes == [] and issues == []


def test_inspect_sessions_fails_closed_on_an_unsafe_socket(tmp_path, monkeypatch):
    _fake_tmux(tmp_path)
    issue = {
        "code": "WRITER_STATE_UNVERIFIED",
        "message": "The tmux endpoint is not owner-controlled.",
        "fix": "Repair the socket directory.",
        "severity": "unknown",
    }
    monkeypatch.setattr(checks, "managed_tmux_sockets",
                        lambda environ=None, **kwargs: ([], [issue]))

    sessions, _, issues = scope_migrate.inspect_sessions({}, state={})

    assert sessions == [] and issues == [issue]


def _bridge_fixture(stack: Stack, tmp_path: Path):
    home = stack.home
    bridge = home / "integrations/codex_app"
    runtime = home / "runtime/codex-app"
    runtime.mkdir(parents=True, exist_ok=True)
    signals = home / "mail/signals"
    signals.mkdir(parents=True, exist_ok=True)
    signals.chmod(0o700)
    archive = home / "mail/archive"
    archive.mkdir(parents=True, exist_ok=True)
    service_env = next((home / "mail-service/renders").glob("*/service.env"))
    service_env.write_text("".join([
        f"AGENTSTACK_MAIL_DATABASE_URL=sqlite+aiosqlite:///{stack.db}\n",
        f"AGENTSTACK_MAIL_STORAGE_ROOT={archive}\n",
        f"AGENTSTACK_MAIL_NOTIFICATIONS_SIGNALS_DIR={signals}\n",
        "AGENTSTACK_MAIL_HTTP_HOST=127.0.0.1\n",
        f"AGENTSTACK_MAIL_HTTP_PORT={stack.port}\n",
    ]))
    service_env.chmod(0o600)
    project_key = "/k/1"
    delivery = runtime / "delivery.sqlite3"
    bridge_env = bridge / "env.sh"
    bridge_env.write_text("".join(
        f"export {name}={shlex.quote(str(value))}\n" for name, value in {
            "AGENTSTACK_PROJECT_KEY": project_key,
            "AGENTSTACK_MCP_URL": f"http://127.0.0.1:{stack.port}/mcp",
            "AGENTSTACK_SIGNALS_DIR": signals,
            "AGENTSTACK_MAIL_ENV": service_env,
            "AGENTSTACK_CODEX_APP_DELIVERY_DB": delivery,
            "AGENTSTACK_MAIL_HTTP_BEARER_MODE": "auto",
        }.items()))
    bridge_env.chmod(0o600)
    (bridge / "install-state.json").write_text(json.dumps({
        "tool": "agentstack-codex-app",
        "install_dir": str(bridge),
        "runtime_dir": str(runtime),
        "project_key": project_key,
        "agent_mail_url": f"http://127.0.0.1:{stack.port}/mcp",
        "signals_dir": str(signals),
    }))
    state = json.loads((home / "install-state.json").read_text())
    return {
        "state": state,
        "mail": {
            "state": "managed",
            "db": str(stack.db),
            "deployment": str(next((home / "mail-service/renders").glob("*/deployment.json"))),
            "mcp_url": f"http://127.0.0.1:{stack.port}/mcp",
            "pidfile": str(home / "mail-service/runtime/agentstack-mail.pid"),
        },
        "database": {"projects": [{"human_key": project_key}]},
        "protected": {"keep": []},
    }


def test_bridge_conditions_are_reported_individually(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    try:
        fixture = _bridge_fixture(stack, tmp_path)
        bridge = checks.inspect_bridge(stack.home, fixture["mail"], fixture["state"],
                                       project_keys={"/k/1"})
        assert bridge is not None and bridge["ok"] is True
        assert {item["condition"] for item in bridge["conditions"]} == {
            "install_dir", "signals_dir", "agent_mail_url", "project_key",
            "delivery_db", "mail_env", "bearer"}

        state_path = stack.home / "integrations/codex_app/install-state.json"
        state = json.loads(state_path.read_text())
        state["agent_mail_url"] = "http://127.0.0.1:1/mcp"
        state_path.write_text(json.dumps(state))

        bridge = checks.inspect_bridge(stack.home, fixture["mail"], fixture["state"],
                                       project_keys={"/k/1"})
        mismatch = [item for item in bridge["conditions"] if not item["ok"]]
        assert [item["code"] for item in mismatch] == ["CUTOVER_BRIDGE_MAIL_URL_MISMATCH"]
        assert mismatch[0]["auto_fixable"] is True
        assert all(item["ok"] for item in bridge["conditions"]
                   if item["condition"] != "agent_mail_url")
        connections = stack.home / "connections"
        connections.mkdir(mode=0o700, exist_ok=True)
        (connections / "local.json").write_text("{}\n")
        (connections / "local.json").chmod(0o600)
        with pytest.raises(checks.CutoverError, match="CUTOVER_BRIDGE_MISMATCH"):
            checks.source_paths(stack.home, {"mail": fixture["mail"],
                                             "database": fixture["database"]},
                                fixture["state"])
    finally:
        stack.close()


@pytest.mark.parametrize("condition", [
    "install_dir", "signals_dir", "agent_mail_url", "project_key",
    "delivery_db", "mail_env", "bearer",
])
def test_each_bridge_condition_can_fail(tmp_path, condition):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    try:
        fixture = _bridge_fixture(stack, tmp_path)
        bridge_root = stack.home / "integrations/codex_app"
        state_path = bridge_root / "install-state.json"
        state = json.loads(state_path.read_text())
        if condition == "install_dir":
            state["install_dir"] = str(tmp_path / "other-install")
        elif condition == "signals_dir":
            state["signals_dir"] = str(tmp_path / "other-signals")
        elif condition == "agent_mail_url":
            state["agent_mail_url"] = "http://127.0.0.1:1/mcp"
        elif condition == "project_key":
            state["project_key"] = "/k/other"
        elif condition == "delivery_db":
            state["delivery_db"] = str(tmp_path / "other-delivery.sqlite3")
        elif condition == "mail_env":
            state["agent_mail_env"] = str(tmp_path / "other-mail.env")
        state_path.write_text(json.dumps(state))
        if condition == "bearer":
            env_path = bridge_root / "env.sh"
            env_path.write_text(env_path.read_text().replace(
                "export AGENTSTACK_MAIL_HTTP_BEARER_MODE=auto",
                "export AGENTSTACK_MAIL_HTTP_BEARER_MODE=invalid"))

        report = checks.inspect_bridge(stack.home, fixture["mail"], fixture["state"],
                                       project_keys={"/k/1"})
        failed = [item for item in report["conditions"] if not item["ok"]]
        assert [item["condition"] for item in failed] == [condition]
        assert failed[0]["code"] == checks.BRIDGE_MISMATCH_CODES[condition]
    finally:
        stack.close()


def test_bridge_partial_manifest_uses_the_effective_env(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    try:
        fixture = _bridge_fixture(stack, tmp_path)
        bridge_root = stack.home / "integrations/codex_app"
        state_path = bridge_root / "install-state.json"
        state = json.loads(state_path.read_text())
        for key in ("agent_mail_url", "signals_dir", "project_key"):
            state.pop(key, None)
        state_path.write_text(json.dumps(state))

        # This mirrors the real Bridge fixture: a partial manifest, no
        # AGENTSTACK_MAIL_ENV, bearer disabled, and a delivery DB outside the
        # manifest runtime directory.
        delivery = stack.home / "mail/delivery.sqlite3"
        delivery.parent.mkdir(parents=True, exist_ok=True)
        delivery.write_bytes(b"")
        env_path = bridge_root / "env.sh"
        assignments = {
            "AGENTSTACK_CODEX_APP_INSTALL_DIR": bridge_root,
            "AGENTSTACK_MCP_URL": fixture["mail"]["mcp_url"],
            "AGENTSTACK_SIGNALS_DIR": stack.home / "mail/signals",
            "AGENTSTACK_PROJECT_KEY": "/k/1",
            "AGENTSTACK_CODEX_APP_DELIVERY_DB": delivery,
            "AGENTSTACK_MAIL_HTTP_BEARER_MODE": "disabled",
        }
        env_path.write_text("".join(
            f"export {name}={shlex.quote(str(value))}\n"
            for name, value in assignments.items()))
        env_path.chmod(0o600)

        bridge = checks.inspect_bridge(stack.home, fixture["mail"], fixture["state"],
                                       project_keys={"/k/1"})
        assert bridge is not None and bridge["ok"] is True, bridge["conditions"]
        assert [item["condition"] for item in bridge["conditions"]] == [
            "install_dir", "signals_dir", "agent_mail_url", "project_key",
            "delivery_db", "mail_env", "bearer"]
    finally:
        stack.close()


def test_signals_directory_group_write_is_detected(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    try:
        fixture = _bridge_fixture(stack, tmp_path)
        signals = stack.home / "mail/signals"
        signals.chmod(0o775)

        report = checks.preflight_report(
            stack.home, fixture["state"], {}, fixture["mail"], fixture["database"],
            fixture["protected"])

        check = next(item for item in report["checks"]
                     if item["code"] == "PREFLIGHT_SIGNALS_DIRECTORY")
        assert check["ok"] is False and check["mode"] == 0o775
        assert report["result"] == "blocked"
        assert "PREFLIGHT_SIGNALS_DIRECTORY" in {issue["code"] for issue in report["issues"]}
    finally:
        stack.close()


def test_shebang_and_candidate_python_accept_a_safe_path_in_a_home_with_spaces(tmp_path, short_path):
    home = tmp_path / "home with space"
    home.mkdir()
    python = short_path / "tools/python3"
    _write_executable(python, "#!/bin/sh\nexit 0\n")
    state = {"bootstrap_python": str(python)}
    mail = {"state": "absent", "db": "", "deployment": "", "mcp_url": "", "pidfile": ""}

    report = checks.preflight_report(home, state, {}, mail, {"projects": []},
                                     {"keep": []})

    assert checks.shebang_safe(str(python)) is True
    assert not any(item["code"] == "BOOTSTRAP_PATH_NOT_SHEBANG_SAFE"
                   for item in report["checks"])
    assert any(item["code"] == "BOOTSTRAP_PATH_SHEBANG_SAFE" and item["ok"]
               for item in report["checks"])


def test_shebang_rejects_a_whitespace_path_even_when_the_python_is_safe(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    unsafe = tmp_path / "space dir/python3"
    _write_executable(unsafe, "#!/bin/sh\nexit 0\n")
    state = {"bootstrap_python": str(unsafe)}
    mail = {"state": "absent", "db": "", "deployment": "", "mcp_url": "", "pidfile": ""}

    report = checks.preflight_report(home, state, {}, mail, {"projects": []},
                                     {"keep": []})

    assert checks.shebang_safe(str(unsafe)) is False
    assert report["result"] == "blocked"
    assert "BOOTSTRAP_PATH_NOT_SHEBANG_SAFE" in {
        issue["code"] for issue in report["issues"]}
    assert checks.inspect_python(unsafe)["ok"] is True


def test_homebrew_tool_resolution_checks_owner_and_mode(tmp_path):
    brew = tmp_path / "opt/homebrew/bin"
    tmux = _write_executable(brew / "tmux", "#!/bin/sh\nexit 0\n")
    tmux.chmod(0o755)

    assert checks.resolve_tool("tmux", state={}, search_dirs=[str(brew)]) == str(tmux)

    tmux.chmod(0o775)
    assert checks.resolve_tool("tmux", state={}, search_dirs=[str(brew)]) is None
    unsafe_state = {"resolved_tools": {"tmux": str(tmux)}}
    assert checks.resolve_tool("tmux", state=unsafe_state) is None
    report = checks.tool_report("tmux", state=unsafe_state)
    assert report["ok"] is False and report["reason"] == "RESOLVED_TOOL_UNSAFE"


def test_explicit_tool_directories_are_authoritative(tmp_path, monkeypatch):
    empty = tmp_path / "empty-tools"
    empty.mkdir(mode=0o700)
    monkeypatch.setenv("AGENTSTACK_SCOPE_TOOL_DIRS", str(empty))
    assert checks.resolve_tool("tmux", state={}) is None
    assert checks.tool_report("tmux", state={})["reason"] == "TOOL_NOT_FOUND"


def test_old_mail_restart_loop_is_detected_without_the_port(tmp_path, monkeypatch):
    home = tmp_path / "stack"
    runner = home / "mail-service/renders/old/run-agentstack-mail.sh"
    _write_executable(runner, "#!/bin/sh\nsleep 30\n")
    pid = os.getpid() + 1
    monkeypatch.setattr(checks, "_process_table", lambda **kwargs: [(pid, os.getuid(), ["/bin/sh", str(runner)])])
    monkeypatch.setattr(checks, "_process_ppid", lambda pid: 1)
    monkeypatch.setattr(checks, "_process_birth_token", lambda pid: None)
    result = checks.legacy_mail_loops(home)
    assert result["verified"] is True
    assert [item["path"] for item in result["loops"]] == [str(runner)]

    mail = {"state": "absent", "db": "", "deployment": "", "mcp_url": "", "pidfile": ""}
    report = checks.preflight_report(home, {}, {}, mail, {"projects": []},
                                     {"keep": []})
    assert "PREFLIGHT_LEGACY_MAIL_LOOP" in {issue["code"] for issue in report["issues"]}
    assert report["result"] == "blocked"


@pytest.mark.parametrize("unreadable_live", [False, True])
def test_darwin_process_scan_rechecks_unreadable_pids(tmp_path, monkeypatch, unreadable_live):
    uid = os.getuid()
    zombie, gone, dying, readable, unreadable, foreign = range(os.getpid() + 1, os.getpid() + 7)
    first = f"{zombie} {uid} Z+\n{gone} {uid} S\n{dying} {uid} R+\n{readable} {uid} S\n"
    first += f"{foreign} {uid + 1} S\n"
    second = f"{dying} {uid} Z\n{readable} {uid} S\n"
    if unreadable_live:
        first += f"{unreadable} {uid} S\n"
        second += f"{unreadable} {uid} S\n"
    snapshots = iter([first] + [second] * (3 if unreadable_live else 1))
    argv_reads = []

    def fake_ps(argv, **kwargs):
        assert argv == ["/bin/ps", "-axo", "pid=,uid=,state="]
        return subprocess.CompletedProcess(argv, 0, next(snapshots), "")

    def read_argv(pid):
        argv_reads.append(pid)
        return ["/bin/sleep", "1"] if pid == readable else None

    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(checks.subprocess, "run", fake_ps)
    monkeypatch.setattr(checks, "_darwin_arguments", read_argv)
    monkeypatch.setattr(checks, "sleep", lambda delay: None)
    rows = checks._darwin_processes()
    expected = [(readable, uid, ["/bin/sleep", "1"])]
    if unreadable_live:
        expected.append((unreadable, uid, None))
    assert rows == expected
    assert argv_reads == [gone, dying, readable] + (
        [unreadable] * 4 if unreadable_live else [])
    assert checks.legacy_mail_loops(tmp_path, processes=rows) == {
        "verified": not unreadable_live, "loops": [],
    }


@pytest.mark.parametrize("followups,recovered", [
    pytest.param(("alive",), "harmless", id="first-retry"),
    pytest.param(("alive", "alive"), "harmless", id="second-retry"),
    pytest.param(("alive", "alive", "alive"), "legacy-loop", id="third-retry-legacy-loop"),
    pytest.param(("alive", "alive", "alive"), None, id="three-failed-retries"),
    pytest.param(("unavailable",), None, id="snapshot-unavailable"),
    pytest.param(("uid-changed",), None, id="uid-changed"),
    pytest.param(("alive", "uid-changed"), None, id="uid-changed-before-second-retry"),
    pytest.param(("alive", "alive", "unavailable"), None, id="snapshot-lost-before-third-retry"),
    pytest.param(("alive", "gone"), None, id="gone-before-second-retry"),
    pytest.param(("alive", "alive", "zombie"), None, id="zombie-before-third-retry"),
])
def test_darwin_process_scan_retries_only_live_pids_with_the_same_uid(
        tmp_path, monkeypatch, followups, recovered):
    pid = os.getpid() + 1
    uid = os.getuid()
    runner = str(tmp_path / "mail-service/run-agentstack-mail.sh")
    expected = {
        "harmless": ["/bin/sleep", "1"],
        "legacy-loop": ["/bin/sh", runner],
        None: None,
    }[recovered]
    states = {
        "alive": {pid: (uid, "S")},
        "unavailable": None,
        "uid-changed": {pid: (uid + 1, "S")},
        "gone": {},
        "zombie": {pid: (uid, "Z+")},
    }
    snapshots = iter([{pid: (uid, "R")}, *(states[state] for state in followups)])
    reads = []
    waits = []

    def read_argv(observed_pid):
        reads.append(observed_pid)
        return expected if len(reads) == len(followups) + 1 else None

    monkeypatch.setattr(checks, "_darwin_process_states", lambda: next(snapshots))
    monkeypatch.setattr(checks, "_darwin_arguments", read_argv)
    monkeypatch.setattr(checks, "sleep", waits.append)
    monkeypatch.setattr(checks, "_process_ppid", lambda pid: None)
    monkeypatch.setattr(checks, "_process_birth_token", lambda pid: None)

    rows = checks._darwin_processes()
    assert reads == [pid] * (1 + followups.count("alive"))
    assert waits == [0.05, 0.1, 0.2][:len(followups)]
    removed = followups[-1] in {"gone", "zombie"}
    assert rows == ([] if removed else [(pid, uid, expected)])
    assert checks.legacy_mail_loops(tmp_path, processes=rows) == {
        "verified": recovered is not None or removed,
        "loops": [{"pid": pid, "path": runner, "listening": None}]
        if recovered == "legacy-loop" else [],
    }


def _minimal_gitless_path(stack: Stack, tmp_path: Path) -> Path:
    directory = tmp_path / "minimal-bin"
    directory.mkdir()
    for name in ("tmux", "launchctl", "systemctl"):
        shutil.copy(stack.fake_bin / name, directory / name)
    dirname = shutil.which("dirname")
    assert dirname
    (directory / "dirname").symlink_to(dirname)
    return directory


def test_capability_gate_works_without_repo_root_or_git(tmp_path, monkeypatch):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    try:
        state_path = stack.home / "install-state.json"
        state = json.loads(state_path.read_text())
        state.pop("repo_root", None)
        state["installed_capabilities"] = {
            "instance_origin_key_v1": True,
            "dashboard_instance_resume_v1": True,
            "cockpit_clean_env_v1": True,
        }
        state["dashboard"] = {"capabilities": {"dashboard_instance_resume_v1": True}}
        state["cockpit"] = {"capabilities": {"cockpit_clean_env_v1": True}}
        state_path.write_text(json.dumps(state))
        deployment_path = Path(state["agent_mail"]["deployment_metadata"])
        deployment = json.loads(deployment_path.read_text())
        deployment["installed_capabilities"] = dict(state["installed_capabilities"])
        deployment["dashboard"] = {"capabilities": {"dashboard_instance_resume_v1": True}}
        deployment["cockpit"] = {"capabilities": {"cockpit_clean_env_v1": True}}
        deployment_path.write_text(json.dumps(deployment))
        monkeypatch.setenv("PATH", str(_minimal_gitless_path(stack, tmp_path)))

        rc, plan, done = run(stack)
        assert (rc, plan["result"]) == (0, "ready"), (plan["reasons"], done.stderr)
        assert plan["mail"]["candidate_source"] == "installed-capabilities"
        assert plan["mail"]["switch_required"] is False
        assert "MAIL_BUILD_UNKNOWN" not in {reason["code"] for reason in plan["reasons"]}
        assert plan["preflight_checks"]["capabilities"]["complete"] is True

        state["installed_capabilities"].pop("dashboard_instance_resume_v1")
        state_path.write_text(json.dumps(state))
        deployment["installed_capabilities"] = dict(state["installed_capabilities"])
        deployment_path.write_text(json.dumps(deployment))
        rc, plan, done = run(stack)
        assert (rc, plan["result"]) == (2, "blocked"), (plan["reasons"], done.stderr)
        missing = next(reason for reason in plan["reasons"]
                       if reason["code"] == "CAPABILITY_MISSING_DASHBOARD_INSTANCE_RESUME_V1")
        assert missing["component"] == "Dashboard"
        assert "dashboard" in missing["fix"].lower()
    finally:
        stack.close()


@pytest.mark.parametrize(("mode", "expected_rc", "reason"), [
    ("keep", 2, "MAIL_AUTO_REQUIRED"),
    ("auto", 0, "MANAGED_PROJECT_SCOPE"),
    ("update", 2, "MAIL_AUTO_REQUIRED"),
])
def test_plan_for_cutover_mail_modes_keep_their_json_and_exit_contract(
        tmp_path, mode, expected_rc, reason):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    try:
        rc, plan, done = run(stack, "--for-cutover", mode=mode)
        assert rc == expected_rc, (plan.get("reasons"), done.stderr)
        assert plan["schema_version"] == 1
        assert {"result", "exit_code", "mail", "database", "protected", "writers",
                "sessions", "persistent", "reasons", "notes", "cutover",
                "preflight_checks"} <= set(plan)
        assert plan["cutover"]["reason"] == reason
    finally:
        stack.close()


def _multi_row_probe(tmp_path, monkeypatch, rows: str):
    tmux = _fake_tmux(tmp_path)
    monkeypatch.setenv("FAKE_ROWS", rows)
    monkeypatch.setattr(checks, "resolve_tool", lambda *args, **kwargs: str(tmux))
    sockets = [tmp_path / "one.sock", tmp_path / "two.sock"]
    monkeypatch.setattr(checks, "managed_tmux_sockets",
                        lambda environ=None, **kwargs: (sockets, []))
    return sockets


def test_two_sockets_keep_pane_identity_and_cwd_slash(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    rows = "\n".join([
        f"%1\tSame\tclaude\t{work}",
        f"%2\tSame\tclaude\t{work}",
        "%3\tRoot\tclaude\t/",
    ])
    sockets = _multi_row_probe(tmp_path, monkeypatch, rows)

    sessions, _, issues = scope_migrate.inspect_sessions({}, state={})

    assert issues == []
    assert len(sessions) == 6
    assert {(session["socket"], session["pane_id"]) for session in sessions} == {
        (str(socket), pane) for socket in sockets for pane in ("%1", "%2", "%3")}
    root = next(session for session in sessions if session["pane_id"] == "%3")
    assert root["cwd"] == "" and root["protectable"] is False
    assert root["raw_cwd"] == "/"


def test_no_managed_socket_is_zero_without_starting_tmux(tmp_path, monkeypatch):
    monkeypatch.setattr(checks, "managed_tmux_sockets", lambda environ=None, **kwargs: ([], []))

    def forbidden(*args, **kwargs):
        raise AssertionError("tmux must not be resolved or started when no socket exists")

    monkeypatch.setattr(checks, "tool_report", forbidden)
    assert scope_migrate.inspect_sessions({}, state={}) == ([], [], [])


def test_tmux_directory_must_be_owner_readable_and_searchable(tmp_path):
    base = tmp_path / "tmp"
    directory = base / f"orrery-tmux-{os.getuid()}"
    directory.mkdir(parents=True)
    directory.chmod(0o300)
    try:
        sockets, issues = checks.managed_tmux_sockets(
            {"TMUX_TMPDIR": str(base)}, base=base)
        assert sockets == []
        assert [issue["code"] for issue in issues] == ["WRITER_STATE_UNVERIFIED"]
    finally:
        directory.chmod(0o700)


def test_whitespace_only_tmux_output_is_not_zero_panes():
    assert checks.parse_tmux_rows("") == ([], "")
    assert checks.parse_tmux_rows("   \n") == ([], "blank")
    rows, detail = checks.parse_tmux_rows("%1\tone\tclaude\t/work\n")
    assert rows == [("%1", "one", "claude", "/work")] and detail == ""


def test_locale_unconfirmed_fails_closed(tmp_path, monkeypatch):
    _multi_row_probe(tmp_path, monkeypatch, "one\tclaude\t/tmp")
    monkeypatch.setattr(checks, "utf8_locale", lambda: None)

    sessions, _, issues = scope_migrate.inspect_sessions({}, state={})

    assert sessions == []
    assert [issue["code"] for issue in issues] == ["WRITER_STATE_UNVERIFIED"]


def test_invalid_utf8_from_tmux_fails_closed(tmp_path, monkeypatch):
    tmux = _write_executable(tmp_path / "bad-bin/tmux", """#!/bin/sh
printf '\\377\\n'
""")
    monkeypatch.setattr(checks, "resolve_tool", lambda *args, **kwargs: str(tmux))
    monkeypatch.setattr(checks, "managed_tmux_sockets",
                        lambda environ=None, **kwargs: ([tmp_path / "one.sock"], []))

    sessions, _, issues = scope_migrate.inspect_sessions({}, state={})

    assert sessions == []
    assert [issue["code"] for issue in issues] == ["WRITER_STATE_UNVERIFIED"]


def test_bridge_duplicate_or_empty_url_export_is_not_hidden(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    try:
        fixture = _bridge_fixture(stack, tmp_path)
        env_path = stack.home / "integrations/codex_app/env.sh"
        original = env_path.read_text()
        env_path.write_text(original + f"export AGENTSTACK_MCP_URL={fixture['mail']['mcp_url']}\n")
        report = checks.inspect_bridge(stack.home, fixture["mail"], fixture["state"],
                                       project_keys={"/k/1"})
        assert [item["condition"] for item in report["conditions"] if not item["ok"]] == [
            "agent_mail_url"]

        env_path.write_text(original.replace(
            f"export AGENTSTACK_MCP_URL={fixture['mail']['mcp_url']}",
            'export AGENTSTACK_MCP_URL=""'))
        report = checks.inspect_bridge(stack.home, fixture["mail"], fixture["state"],
                                       project_keys={"/k/1"})
        assert [item["condition"] for item in report["conditions"] if not item["ok"]] == [
            "agent_mail_url"]
    finally:
        stack.close()


def test_bridge_unregistered_project_key_blocks_even_when_both_records_agree(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    try:
        fixture = _bridge_fixture(stack, tmp_path)
        state_path = stack.home / "integrations/codex_app/install-state.json"
        state = json.loads(state_path.read_text())
        state["project_key"] = "/k/other"
        state_path.write_text(json.dumps(state))
        env_path = stack.home / "integrations/codex_app/env.sh"
        lines = []
        for line in env_path.read_text().splitlines():
            if line.startswith("export AGENTSTACK_PROJECT_KEY="):
                line = 'export AGENTSTACK_PROJECT_KEY="/k/other"'
            lines.append(line)
        env_path.write_text("\n".join(lines) + "\n")
        report = checks.inspect_bridge(stack.home, fixture["mail"], fixture["state"],
                                       project_keys={"/k/1"})
        assert [item["condition"] for item in report["conditions"] if not item["ok"]] == [
            "project_key"]
    finally:
        stack.close()


def test_bridge_delivery_must_be_under_a_managed_root(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    try:
        fixture = _bridge_fixture(stack, tmp_path)
        env_path = stack.home / "integrations/codex_app/env.sh"
        env_path.write_text(env_path.read_text().replace(
            "AGENTSTACK_CODEX_APP_DELIVERY_DB=",
            "AGENTSTACK_CODEX_APP_DELIVERY_DB=/tmp/unmanaged-delivery.sqlite3#"))
        report = checks.inspect_bridge(stack.home, fixture["mail"], fixture["state"],
                                       project_keys={"/k/1"})
        assert [item["condition"] for item in report["conditions"] if not item["ok"]] == [
            "delivery_db"]
    finally:
        stack.close()


def test_bridge_bearer_mode_and_disabled_repair_classification(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    try:
        fixture = _bridge_fixture(stack, tmp_path)
        env_path = stack.home / "integrations/codex_app/env.sh"
        original = env_path.read_text()
        env_path.write_text(original.replace(
            "AGENTSTACK_MAIL_HTTP_BEARER_MODE=auto",
            "AGENTSTACK_MAIL_HTTP_BEARER_MODE=off"))
        report = checks.inspect_bridge(stack.home, fixture["mail"], fixture["state"],
                                       project_keys={"/k/1"})
        assert [item["condition"] for item in report["conditions"] if not item["ok"]] == [
            "bearer"]

        env_path.write_text(original.replace(
            "AGENTSTACK_MAIL_HTTP_BEARER_MODE=auto",
            "AGENTSTACK_MAIL_HTTP_BEARER_MODE=enabled"))
        report = checks.inspect_bridge(stack.home, fixture["mail"], fixture["state"],
                                       project_keys={"/k/1"})
        bearer = next(item for item in report["conditions"] if item["condition"] == "bearer")
        assert bearer["ok"] is False

        env_path.write_text(original.replace(
            "AGENTSTACK_MAIL_HTTP_BEARER_MODE=auto",
            "AGENTSTACK_MAIL_HTTP_BEARER_MODE=disabled"))
        state_path = stack.home / "integrations/codex_app/install-state.json"
        state = json.loads(state_path.read_text())
        state["agent_mail_env"] = str(tmp_path / "gone.env")
        state_path.write_text(json.dumps(state))
        report = checks.inspect_bridge(stack.home, fixture["mail"], fixture["state"],
                                       project_keys={"/k/1"})
        bearer = next(item for item in report["conditions"] if item["condition"] == "bearer")
        mail_env = next(item for item in report["conditions"]
                        if item["condition"] == "mail_env")
        assert bearer["ok"] is True and mail_env["ok"] is False
        assert mail_env["auto_fixable"] is True
    finally:
        stack.close()


def test_capability_explicit_false_and_empty_map_block(tmp_path):
    install = {
        "installed_capabilities": {
            "instance_origin_key_v1": True,
            "dashboard_instance_resume_v1": True,
            "cockpit_clean_env_v1": True,
        },
        "dashboard": {"capabilities": {"dashboard_instance_resume_v1": True}},
        "cockpit": {"capabilities": {"cockpit_clean_env_v1": True}},
    }
    deployment = {
        "installed_capabilities": {
            "instance_origin_key_v1": False,
            "dashboard_instance_resume_v1": True,
            "cockpit_clean_env_v1": True,
        },
        "dashboard": {"capabilities": {"dashboard_instance_resume_v1": True}},
        "cockpit": {"capabilities": {"cockpit_clean_env_v1": True}},
    }
    gate = checks.capability_gate(install, deployment)
    assert gate["complete"] is False
    assert [item["capability"] for item in gate["missing"]] == ["instance_origin_key_v1"]

    empty = checks.capability_gate({"installed_capabilities": {}}, None)
    assert empty["declared"] is True and empty["complete"] is False
    assert len(empty["missing"]) == 3


def test_recorded_invalid_tool_value_and_world_writable_parent(tmp_path):
    for value in ("", 5, None):
        state = {"resolved_tools": {"tmux": value}}
        assert checks.resolve_tool("tmux", state=state) is None
        report = checks.tool_report("tmux", state=state)
        assert report["ok"] is False and report["reason"] == "RESOLVED_TOOL_UNSAFE"

    parent = tmp_path / "world"
    parent.mkdir()
    parent.chmod(0o777)
    tool = _write_executable(parent / "tmux", "#!/bin/sh\nexit 0\n")
    tool.chmod(0o755)
    assert checks.resolve_tool("tmux", search_dirs=[str(parent)]) is None


def test_bootstrap_shebang_is_separate_from_candidate_venv(tmp_path, short_path):
    home = tmp_path / "home with space"
    home.mkdir()
    bootstrap = short_path / "tools/python3"
    _write_executable(bootstrap, "#!/bin/sh\nexit 0\n")
    venv = home / "venv"
    candidate = venv / "bin/python"
    _write_executable(candidate, "#!/bin/sh\nexit 0\n")
    deployment_path = home / "deployment.json"
    deployment_path.write_text(json.dumps({"candidate_venv": str(venv)}))
    deployment_path.chmod(0o600)
    state = {"bootstrap_python": str(bootstrap)}
    report = checks.preflight_report(
        home, state, {}, {"deployment": str(deployment_path), "db": "", "mcp_url": "",
                          "pidfile": ""}, {"projects": []}, {"keep": []})
    assert not any(item["code"] == "BOOTSTRAP_PATH_NOT_SHEBANG_SAFE"
                   for item in report["checks"])
    assert any(item["code"] == "PREFLIGHT_PYTHON" and item["ok"]
               for item in report["checks"])


def test_python_owner_execute_bit_and_unicode_space(tmp_path):
    owner_no_exec = tmp_path / "python-0645"
    _write_executable(owner_no_exec, "#!/bin/sh\nexit 0\n")
    owner_no_exec.chmod(0o645)
    assert checks.inspect_python(owner_no_exec)["ok"] is False
    assert checks.shebang_safe(str(tmp_path / "python\u00a0x")) is False


def test_legacy_loop_accepts_interpreter_and_rejects_grep(tmp_path):
    home = tmp_path / "stack"
    script = home / "mail-service/run-agentstack-mail.sh"
    _write_executable(script, "#!/bin/sh\nexit 0\n")
    uid = os.getuid()
    flattened = [(4242, uid, [f"/bin/sh {script}"])]
    assert checks.legacy_mail_loops(home, processes=flattened)["loops"][0]["path"] == str(script)
    unrelated = [(4243, uid, ["grep", str(script)])]
    assert checks.legacy_mail_loops(home, processes=unrelated)["loops"] == []


def test_broken_bridge_manifest_has_actionable_condition(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    try:
        fixture = _bridge_fixture(stack, tmp_path)
        (stack.home / "integrations/codex_app/install-state.json").write_text("{broken")
        report = checks.preflight_report(
            stack.home, fixture["state"], {}, fixture["mail"], fixture["database"],
            fixture["protected"])
        check = next(item for item in report["checks"]
                     if item["code"] == "CUTOVER_BRIDGE_RECORD_INVALID")
        assert check["ok"] is False and check["message"] and check["fix"]
        assert report["result"] == "blocked"
    finally:
        stack.close()


def test_gitless_build_fallback_requires_the_running_mail_capability(tmp_path, monkeypatch):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    try:
        state_path = stack.home / "install-state.json"
        state = json.loads(state_path.read_text())
        state.pop("repo_root", None)
        state["installed_capabilities"] = {
            "instance_origin_key_v1": True,
            "dashboard_instance_resume_v1": True,
            "cockpit_clean_env_v1": True,
        }
        state["dashboard"] = {"capabilities": {"dashboard_instance_resume_v1": True}}
        state["cockpit"] = {"capabilities": {"cockpit_clean_env_v1": True}}
        state_path.write_text(json.dumps(state))
        deployment_path = Path(state["agent_mail"]["deployment_metadata"])
        deployment = json.loads(deployment_path.read_text())
        deployment["installed_capabilities"] = {"instance_origin_key_v1": False}
        deployment_path.write_text(json.dumps(deployment))
        monkeypatch.setenv("PATH", str(_minimal_gitless_path(stack, tmp_path)))

        rc, plan, done = run(stack)

        assert plan["mail"]["candidate_source"] != "installed-capabilities"
        assert "CAPABILITY_MISSING_INSTANCE_ORIGIN_KEY_V1" in {
            reason["code"] for reason in plan["reasons"]}
        assert rc != 0, done.stderr
    finally:
        stack.close()


def test_bridge_env_missing_is_a_configuration_error_not_absence(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    try:
        fixture = _bridge_fixture(stack, tmp_path)
        (stack.home / "integrations/codex_app/env.sh").unlink()
        report = checks.preflight_report(
            stack.home, fixture["state"], {}, fixture["mail"], fixture["database"],
            fixture["protected"])
        assert "PREFLIGHT_BRIDGE_ENV_MISSING" in {
            issue["code"] for issue in report["issues"]}
        connections = stack.home / "connections"
        connections.mkdir(mode=0o700, exist_ok=True)
        (connections / "local.json").write_text("{}\n")
        (connections / "local.json").chmod(0o600)
        with pytest.raises(checks.CutoverError, match="CUTOVER_BRIDGE_MISMATCH"):
            checks.source_paths(stack.home, {"mail": fixture["mail"],
                                             "database": fixture["database"]},
                                fixture["state"])
    finally:
        stack.close()


def test_source_paths_keeps_mail_sidecars_when_bridge_is_only_a_partial_record(tmp_path):
    home = tmp_path / "home"
    (home / "connections").mkdir(parents=True, mode=0o700)
    mail = home / "mail/storage.sqlite3"
    mail.parent.mkdir()
    mail.write_bytes(b"")
    mail.chmod(0o600)
    archive = home / "mail/archive"
    archive.mkdir()
    signals = home / "mail/signals"
    signals.mkdir()
    service_env = home / "mail-service.env"
    service_env.write_text(
        f"AGENTSTACK_MAIL_DATABASE_URL=sqlite+aiosqlite:///{mail}\n"
        f"AGENTSTACK_MAIL_STORAGE_ROOT={archive}\n"
        f"AGENTSTACK_MAIL_NOTIFICATIONS_SIGNALS_DIR={signals}\n"
        "AGENTSTACK_MAIL_HTTP_HOST=127.0.0.1\n"
        "AGENTSTACK_MAIL_HTTP_PORT=18765\n")
    service_env.chmod(0o600)
    deployment = home / "deployment.json"
    deployment.write_text(json.dumps({
        "kind": "orrery-mail-deployment-v1",
        "runtime_mode": "legacy",
        "state_root": str(mail.parent),
        "service_env": str(service_env),
        "mcp_url": "http://127.0.0.1:18765/mcp",
    }))
    deployment.chmod(0o600)
    (home / "env.sh").write_text("")
    (home / "install-state.json").write_text(json.dumps({
        "agent_mail": {"service_env": str(service_env)}}))
    (home / "connections/local.json").write_text("{}")
    (home / "connections/local.json").chmod(0o600)
    for path in (home / "env.sh", home / "install-state.json"):
        path.chmod(0o600)
    bridge = home / "integrations/codex_app"
    bridge.mkdir(parents=True)
    (bridge / "install-state.json").write_text(json.dumps({
        "tool": "agentstack-codex-app", "install_dir": str(bridge)}))
    (bridge / "install-state.json").chmod(0o600)

    plan = {"mail": {"db": str(mail), "deployment": str(deployment),
                     "mcp_url": "http://127.0.0.1:18765/mcp"}}
    state = {"agent_mail": {"service_env": str(service_env)}}
    paths, _, signals_result = checks.source_paths(home, plan, state)

    assert signals_result == signals
    assert "mail.sqlite3-wal" in paths and "mail.sqlite3-shm" in paths
    assert "delivery.sqlite3" not in paths


def test_writer_ids_include_socket_and_pane(tmp_path):
    home = tmp_path / "stack"
    home.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    sessions = [
        {"name": "Same", "harness": "claude", "command": "claude", "cwd": str(work),
         "socket": "/tmp/one.sock", "pane_id": "%0", "running": True},
        {"name": "Same", "harness": "claude", "command": "claude", "cwd": str(work),
         "socket": "/tmp/two.sock", "pane_id": "%0", "running": True},
        {"name": "Same", "harness": "claude", "command": "claude", "cwd": str(work),
         "socket": "/tmp/three.sock", "pane_id": "%0", "running": True},
    ]
    issues = []
    writers = scope_migrate.inspect_writers(home, {}, {}, sessions, [], issues)
    session_ids = [row["id"] for row in writers if row["kind"] == "harness-session"]
    assert len(session_ids) == 3 and len(set(session_ids)) == 3, session_ids


def test_parse_tmux_rows_expected_four_columns_is_strict():
    rows, detail = checks.parse_tmux_rows("%1\tone\tclaude\t/work", expected_columns=4)
    assert rows and detail == ""
    rows, detail = checks.parse_tmux_rows(
        "%1\tone\tclaude\t/work\none\tclaude\t/work", expected_columns=4)
    assert rows == [] and detail == "malformed"


def test_bridge_missing_or_unexported_url_is_not_hidden(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    try:
        fixture = _bridge_fixture(stack, tmp_path)
        env_path = stack.home / "integrations/codex_app/env.sh"
        original = env_path.read_text()
        env_path.write_text("\n".join(
            line for line in original.splitlines()
            if not line.startswith("export AGENTSTACK_MCP_URL=")) + "\n")
        report = checks.inspect_bridge(stack.home, fixture["mail"], fixture["state"],
                                       project_keys={"/k/1"})
        assert [item["condition"] for item in report["conditions"] if not item["ok"]] == [
            "agent_mail_url"]

        env_path.write_text(original.replace(
            "export AGENTSTACK_MCP_URL=", "AGENTSTACK_MCP_URL="))
        report = checks.inspect_bridge(stack.home, fixture["mail"], fixture["state"],
                                       project_keys={"/k/1"})
        assert [item["condition"] for item in report["conditions"] if not item["ok"]] == [
            "agent_mail_url"]
    finally:
        stack.close()


def test_bridge_delivery_parent_traversal_is_rejected(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    try:
        fixture = _bridge_fixture(stack, tmp_path)
        env_path = stack.home / "integrations/codex_app/env.sh"
        env_path.write_text(env_path.read_text().replace(
            "AGENTSTACK_CODEX_APP_DELIVERY_DB=",
            "AGENTSTACK_CODEX_APP_DELIVERY_DB=../../../delivery.sqlite3#"))
        report = checks.inspect_bridge(stack.home, fixture["mail"], fixture["state"],
                                       project_keys={"/k/1"})
        assert [item["condition"] for item in report["conditions"] if not item["ok"]] == [
            "delivery_db"]
    finally:
        stack.close()


def test_bearer_enabled_uses_unquoted_final_assignment(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    try:
        fixture = _bridge_fixture(stack, tmp_path)
        env_path = stack.home / "integrations/codex_app/env.sh"
        env_path.write_text(env_path.read_text().replace(
            "AGENTSTACK_MAIL_HTTP_BEARER_MODE=auto",
            "AGENTSTACK_MAIL_HTTP_BEARER_MODE=enabled"))
        mail_env = stack.home / "mail-service/renders/fixture-run/service.env"
        mail_env.write_text(mail_env.read_text() + 'HTTP_BEARER_TOKEN=""\n')
        report = checks.inspect_bridge(stack.home, fixture["mail"], fixture["state"],
                                       project_keys={"/k/1"})
        assert next(item for item in report["conditions"]
                    if item["condition"] == "bearer")["ok"] is False
        mail_env.write_text(mail_env.read_text() + 'HTTP_BEARER_TOKEN="final-token"\n')
        report = checks.inspect_bridge(stack.home, fixture["mail"], fixture["state"],
                                       project_keys={"/k/1"})
        assert next(item for item in report["conditions"]
                    if item["condition"] == "bearer")["ok"] is True
    finally:
        stack.close()


def test_mail_deployment_alone_cannot_satisfy_dashboard_or_cockpit():
    deployment = {"installed_capabilities": {
        "instance_origin_key_v1": True,
        "dashboard_instance_resume_v1": True,
        "cockpit_clean_env_v1": True,
    }}
    gate = checks.capability_gate({}, deployment)
    missing = {item["capability"] for item in gate["missing"]}
    assert {"dashboard_instance_resume_v1", "cockpit_clean_env_v1"} <= missing


def test_tool_symlink_inside_world_writable_directory_is_rejected(tmp_path):
    safe = tmp_path / "safe"
    safe.mkdir(mode=0o700)
    tool = _write_executable(safe / "tmux", "#!/bin/sh\nexit 0\n")
    tool.chmod(0o755)
    world = tmp_path / "world"
    world.mkdir()
    world.chmod(0o777)
    link = world / "tmux"
    link.symlink_to(tool)
    assert checks.resolve_tool("tmux", search_dirs=[str(world)]) is None


def test_legacy_loop_requires_shell_as_executable_and_reports_unverified(tmp_path):
    home = tmp_path / "stack"
    script = home / "mail-service/run-agentstack-mail.sh"
    _write_executable(script, "#!/bin/sh\nexit 0\n")
    uid = os.getuid()
    python_data = [(5555, uid, ["python3", "sh", str(script)])]
    assert checks.legacy_mail_loops(home, processes=python_data)["loops"] == []
    unreadable = [(5556, uid, None)]
    result = checks.legacy_mail_loops(home, processes=unreadable)
    assert result["verified"] is False and result["loops"] == []


def test_valid_unicode_shebang_path_is_allowed(short_path):
    path = str(short_path / "検証-py")
    assert checks.shebang_safe(path) is True


def test_invalid_resolved_tools_type_does_not_crash_preflight(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    state = {"resolved_tools": "not-a-map"}
    mail = {"deployment": "", "db": "", "mcp_url": "", "pidfile": ""}
    report = checks.preflight_report(home, state, {}, mail, {"projects": []}, {"keep": []})
    assert report["tools"] == {}
    assert any(item["code"] == "PREFLIGHT_TOOL" and item["ok"] is False
               for item in report["checks"])


def test_mail_watcher_on_three_sockets_is_three_writers(tmp_path):
    home = tmp_path / "stack"
    home.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    sessions = [
        {"name": "mail-watcher", "harness": "watcher", "command": "python3",
         "cwd": str(work), "socket": f"/tmp/{index}.sock", "pane_id": "%0",
         "running": True} for index in range(3)
    ]
    writers = scope_migrate.inspect_writers(home, {}, {}, sessions, [], [])
    watchers = [row for row in writers if row["kind"] == "tmux"]
    assert len(watchers) == 3 and len({row["id"] for row in watchers}) == 3


def test_four_column_pane_id_must_be_percent_digits():
    for invalid in ("one\tname\tcmd\t/work", "%\tname\tcmd\t/work",
                    "%x\tname\tcmd\t/work"):
        rows, detail = checks.parse_tmux_rows(invalid, expected_columns=4)
        assert rows == [] and detail == "malformed"


def test_bridge_requires_exported_project_key_even_with_manifest(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    try:
        fixture = _bridge_fixture(stack, tmp_path)
        env_path = stack.home / "integrations/codex_app/env.sh"
        env_path.write_text("\n".join(
            line for line in env_path.read_text().splitlines()
            if not line.startswith("export AGENTSTACK_PROJECT_KEY=")) + "\n")
        report = checks.inspect_bridge(stack.home, fixture["mail"], fixture["state"],
                                       project_keys={"/k/1"})
        assert [item["condition"] for item in report["conditions"] if not item["ok"]] == [
            "project_key"]
    finally:
        stack.close()


def test_bridge_requires_agentstack_mcp_url_not_only_agent_mail_url(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    try:
        fixture = _bridge_fixture(stack, tmp_path)
        env_path = stack.home / "integrations/codex_app/env.sh"
        env_path.write_text(env_path.read_text().replace(
            "AGENTSTACK_MCP_URL=", "AGENT_MAIL_URL="))
        report = checks.inspect_bridge(stack.home, fixture["mail"], fixture["state"],
                                       project_keys={"/k/1"})
        assert [item["condition"] for item in report["conditions"] if not item["ok"]] == [
            "agent_mail_url"]
    finally:
        stack.close()


def test_bridge_dotdot_delivery_path_is_not_physical(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    try:
        fixture = _bridge_fixture(stack, tmp_path)
        env_path = stack.home / "integrations/codex_app/env.sh"
        original = env_path.read_text()
        replacement = f"{stack.home}/integrations/codex_app/runtime/sub/../delivery.sqlite3"
        lines = []
        for line in original.splitlines():
            if line.startswith("export AGENTSTACK_CODEX_APP_DELIVERY_DB="):
                line = f'export AGENTSTACK_CODEX_APP_DELIVERY_DB="{replacement}"'
            lines.append(line)
        env_path.write_text("\n".join(lines) + "\n")
        report = checks.inspect_bridge(stack.home, fixture["mail"], fixture["state"],
                                       project_keys={"/k/1"})
        assert [item["condition"] for item in report["conditions"] if not item["ok"]] == [
            "delivery_db"]
    finally:
        stack.close()


def test_bearer_token_with_spaces_around_equals_is_empty(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    try:
        fixture = _bridge_fixture(stack, tmp_path)
        env_path = stack.home / "integrations/codex_app/env.sh"
        env_path.write_text(env_path.read_text().replace(
            "AGENTSTACK_MAIL_HTTP_BEARER_MODE=auto",
            "AGENTSTACK_MAIL_HTTP_BEARER_MODE=enabled"))
        mail_env = stack.home / "mail-service/renders/fixture-run/service.env"
        mail_env.write_text(mail_env.read_text() + 'HTTP_BEARER_TOKEN = \'""\'\n')
        report = checks.inspect_bridge(stack.home, fixture["mail"], fixture["state"],
                                       project_keys={"/k/1"})
        assert next(item for item in report["conditions"]
                    if item["condition"] == "bearer")["ok"] is False
        mail_env.write_text(mail_env.read_text() + 'HTTP_BEARER_TOKEN = "tok"\n')
        report = checks.inspect_bridge(stack.home, fixture["mail"], fixture["state"],
                                       project_keys={"/k/1"})
        assert next(item for item in report["conditions"]
                    if item["condition"] == "bearer")["ok"] is True
    finally:
        stack.close()


def test_component_generation_records_are_both_required():
    install = {"installed_capabilities": {
        "instance_origin_key_v1": True,
        "dashboard_instance_resume_v1": True,
        "cockpit_clean_env_v1": True,
    }}
    deployment = {"installed_capabilities": {"instance_origin_key_v1": True}}
    gate = checks.capability_gate(install, deployment)
    missing = {item["capability"] for item in gate["missing"]}
    assert {"dashboard_instance_resume_v1", "cockpit_clean_env_v1"} <= missing

    install["dashboard"] = {"capabilities": {"dashboard_instance_resume_v1": True}}
    install["cockpit"] = {"capabilities": {"cockpit_clean_env_v1": True}}
    deployment["dashboard"] = {"capabilities": {"dashboard_instance_resume_v1": True}}
    deployment["cockpit"] = {"capabilities": {"cockpit_clean_env_v1": True}}
    assert checks.capability_gate(install, deployment)["complete"] is True


def test_intermediate_symlink_inside_world_writable_dir_is_rejected(tmp_path):
    safe = tmp_path / "safe"
    safe.mkdir(mode=0o700)
    safe2 = tmp_path / "safe2"
    safe2.mkdir(mode=0o700)
    tool = _write_executable(safe2 / "real-tmux", "#!/bin/sh\nexit 0\n")
    tool.chmod(0o755)
    world = tmp_path / "world"
    world.mkdir()
    world.chmod(0o777)
    intermediate = world / "tmux"
    intermediate.symlink_to(tool)
    entry = safe / "tmux"
    entry.symlink_to(intermediate)
    assert checks.resolve_tool("tmux", search_dirs=[str(safe)]) is None

    # A two-hop all-safe chain still resolves to the physical file.
    safe3 = tmp_path / "safe3"
    safe3.mkdir(mode=0o700)
    real = _write_executable(safe3 / "tmux", "#!/bin/sh\nexit 0\n")
    real.chmod(0o755)
    middle = safe2 / "middle"
    middle.symlink_to(real)
    entry2 = safe / "tmux"
    entry2.unlink()
    entry2.symlink_to(middle)
    assert checks.resolve_tool("tmux", search_dirs=[str(safe)]) == str(real.resolve())


def test_verified_tool_returns_resolved_realpath(tmp_path):
    safe = tmp_path / "safe"
    safe.mkdir(mode=0o700)
    tool = _write_executable(safe / "target", "#!/bin/sh\nexit 0\n")
    tool.chmod(0o755)
    link = safe / "tmux"
    link.symlink_to(tool)
    assert checks.resolve_tool("tmux", search_dirs=[str(safe)]) == str(tool.resolve())


def test_sh_c_is_not_a_script_execution_and_missing_pid_does_not_exclude(tmp_path):
    home = tmp_path / "stack"
    script = home / "mail-service/run-agentstack-mail.sh"
    _write_executable(script, "#!/bin/sh\nexit 0\n")
    uid = os.getuid()
    command = [(6000, uid, ["sh", "-c", f"exec {script}"])]
    assert checks.legacy_mail_loops(home, processes=command)["loops"] == []
    direct = [(6001, uid, ["/bin/sh", str(script)])]
    result = checks.legacy_mail_loops(home, current_runners=[str(script)],
                                      processes=direct)
    assert result["loops"] and result["loops"][0]["pid"] == 6001


def test_component_only_capability_map_is_not_legacy_absent():
    state = {"components": {
        "dashboard": {"capabilities": {"dashboard_instance_resume_v1": False}},
        "cockpit": {"capabilities": {"cockpit_clean_env_v1": True}},
    }}
    gate = checks.capability_gate(state, {})
    assert gate["declared"] is True and gate["complete"] is False
    assert "dashboard_instance_resume_v1" in {
        item["capability"] for item in gate["missing"]}


def test_legacy_tmux_tmpdir_socket_is_enumerated(short_path):
    base = short_path
    legacy = base / f"tmux-{os.getuid()}"
    legacy.mkdir(parents=True)
    legacy.chmod(0o700)
    _unix_socket(legacy / "default")
    sockets, issues = checks.managed_tmux_sockets({"TMUX_TMPDIR": str(base)})
    assert issues == []
    assert legacy / "default" in sockets


def test_current_runner_exclusion_requires_recorded_birth_and_supervisor(tmp_path):
    home = tmp_path / "stack"
    script = home / "mail-service/run-agentstack-mail.sh"
    _write_executable(script, "#!/bin/sh\nsleep 30\n")
    process = subprocess.Popen(["/bin/sh", str(script)])
    try:
        birth = checks._process_birth_token(process.pid)
        supervisor = checks._process_ppid(process.pid)
        assert birth and supervisor is not None
        # A pidfile with PID+runner alone is not an authority receipt.
        loops = checks.legacy_mail_loops(
            home, current_runners=[str(script)], current_pids=[process.pid])
        assert [item["pid"] for item in loops["loops"]] == [process.pid]
        # Only the exact recorded birth and the recorded supervising parent exclude it.
        loops = checks.legacy_mail_loops(
            home, current_runners=[str(script)], current_pids=[process.pid],
            current_birth=birth, current_supervisor_pid=supervisor)
        assert loops["loops"] == []
        loops = checks.legacy_mail_loops(
            home, current_runners=[str(script)], current_pids=[process.pid],
            current_birth="linux:0", current_supervisor_pid=supervisor)
        assert [item["pid"] for item in loops["loops"]] == [process.pid]
    finally:
        process.terminate()
        process.wait(timeout=5)


def test_log_runner_supervisor_child_is_not_an_old_loop(tmp_path):
    home = tmp_path / "stack"
    runner = home / "mail-service/run-agentstack-mail.sh"
    _write_executable(runner, "#!/bin/sh\nsleep 30\n")
    supervisor = home / "bin/lib/mail_log_runner.py"
    supervisor.parent.mkdir(parents=True)
    receipt = tmp_path / "child.pid"
    supervisor.write_text(
        "import pathlib, subprocess, sys, time\n"
        "child = subprocess.Popen(['/bin/sh', sys.argv[3]])\n"
        "pathlib.Path(sys.argv[1]).write_text(str(child.pid))\n"
        "time.sleep(30)\n")
    process = subprocess.Popen([sys.executable, str(supervisor), str(receipt),
                                "/bin/bash", str(runner)])
    try:
        deadline = time.monotonic() + 5
        child_pid = None
        while time.monotonic() < deadline:
            if receipt.exists():
                child_pid = int(receipt.read_text())
                break
            time.sleep(0.02)
        assert child_pid
        loops = checks.legacy_mail_loops(
            home, current_runners=[str(runner)], current_pids=[process.pid],
            current_supervisor_pid=process.pid)
        assert loops["loops"] == []

        unrelated = subprocess.Popen(["/bin/sh", str(runner)])
        try:
            time.sleep(0.1)
            loops = checks.legacy_mail_loops(
                home, current_runners=[str(runner)], current_pids=[process.pid],
                current_supervisor_pid=process.pid)
            assert any(item["pid"] == unrelated.pid for item in loops["loops"])
        finally:
            unrelated.terminate()
            unrelated.wait(timeout=5)
    finally:
        process.terminate()
        process.wait(timeout=5)


def test_component_capability_conflicting_records_block():
    state = {
        "installed_capabilities": {"dashboard_instance_resume_v1": True},
        "dashboard": {"capabilities": {"dashboard_instance_resume_v1": True}},
        "components": {"dashboard": {"capabilities": {
            "dashboard_instance_resume_v1": False}}},
    }
    deployment = {"dashboard": {"capabilities": {
        "dashboard_instance_resume_v1": True}}}
    gate = checks.capability_gate(state, deployment)
    assert "dashboard_instance_resume_v1" in {
        item["capability"] for item in gate["missing"]}


def test_tool_resolution_normalizes_dotdot_in_verified_path(tmp_path):
    safe = tmp_path / "safe"
    safe.mkdir(mode=0o700)
    tool = _write_executable(safe / "tmux", "#!/bin/sh\nexit 0\n")
    tool.chmod(0o755)
    exposed = safe / ".." / "safe" / "tmux"
    resolved = checks.resolve_tool("tmux", search_dirs=[str(safe / ".." / "safe")])
    assert resolved == str(tool.resolve())
    assert ".." not in resolved


def test_bearer_mismatched_quotes_are_empty(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    try:
        fixture = _bridge_fixture(stack, tmp_path)
        env_path = stack.home / "integrations/codex_app/env.sh"
        env_path.write_text(env_path.read_text().replace(
            "AGENTSTACK_MAIL_HTTP_BEARER_MODE=auto",
            "AGENTSTACK_MAIL_HTTP_BEARER_MODE=enabled"))
        mail_env = stack.home / "mail-service/renders/fixture-run/service.env"
        mail_env.write_text(mail_env.read_text() + "HTTP_BEARER_TOKEN = \"'\n")
        report = checks.inspect_bridge(stack.home, fixture["mail"], fixture["state"],
                                       project_keys={"/k/1"})
        assert next(item for item in report["conditions"]
                    if item["condition"] == "bearer")["ok"] is False
    finally:
        stack.close()


def test_old_render_under_log_runner_is_detected(tmp_path):
    home = tmp_path / "stack"
    old = home / "mail-service/renders/old/run-agentstack-mail.sh"
    new = home / "mail-service/renders/new/run-agentstack-mail.sh"
    _write_executable(old, "#!/bin/sh\nsleep 30\n")
    _write_executable(new, "#!/bin/sh\nexit 0\n")
    supervisor = home / "bin/lib/mail_log_runner.py"
    supervisor.parent.mkdir(parents=True)
    receipt = tmp_path / "old-child.pid"
    supervisor.write_text(
        "import pathlib, subprocess, sys, time\n"
        "child = subprocess.Popen(['/bin/sh', sys.argv[3]])\n"
        "pathlib.Path(sys.argv[1]).write_text(str(child.pid))\n"
        "time.sleep(30)\n")
    process = subprocess.Popen([sys.executable, str(supervisor), str(receipt),
                                "/bin/bash", str(old)])
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not receipt.exists():
            time.sleep(0.02)
        child = int(receipt.read_text())
        loops = checks.legacy_mail_loops(
            home, current_runners=[str(new)], current_pids=[process.pid],
            current_supervisor_pid=process.pid)
        assert child in {item["pid"] for item in loops["loops"]}
    finally:
        process.terminate()
        process.wait(timeout=5)


def test_auto_bearer_requires_canonical_mail_env_with_mail_token(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    try:
        fixture = _bridge_fixture(stack, tmp_path)
        env_path = stack.home / "integrations/codex_app/env.sh"
        env_path.write_text("\n".join(
            line for line in env_path.read_text().splitlines()
            if not line.startswith("export AGENTSTACK_MAIL_ENV=")) + "\n")
        service_env = stack.home / "mail-service/renders/fixture-run/service.env"
        service_env.write_text(service_env.read_text() +
                               "AGENTSTACK_MAIL_HTTP_BEARER_TOKEN=mail-token\n")
        report = checks.inspect_bridge(stack.home, fixture["mail"], fixture["state"],
                                       project_keys={"/k/1"})
        failed = {item["condition"] for item in report["conditions"] if not item["ok"]}
        assert {"mail_env", "bearer"} <= failed
    finally:
        stack.close()


def test_same_component_object_two_maps_conflict_blocks():
    state = {"dashboard": {
        "installed_capabilities": {"dashboard_instance_resume_v1": True},
        "capabilities": {"dashboard_instance_resume_v1": False},
    }}
    gate = checks.capability_gate(state, {})
    assert "dashboard_instance_resume_v1" in {
        item["capability"] for item in gate["missing"]}


def test_auto_bearer_requires_client_token_in_canonical_mail_env(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    try:
        fixture = _bridge_fixture(stack, tmp_path)
        service_env = stack.home / "mail-service/renders/fixture-run/service.env"
        service_env.write_text(service_env.read_text() +
                               "AGENTSTACK_MAIL_HTTP_BEARER_TOKEN=mail-token\n"
                               "AGENTSTACK_MAIL_HTTP_ALLOW_LOCALHOST_UNAUTHENTICATED=false\n")
        # The canonical reference exists but carries no client HTTP_BEARER_TOKEN.
        report = checks.inspect_bridge(stack.home, fixture["mail"], fixture["state"],
                                       project_keys={"/k/1"})
        failed = {item["condition"] for item in report["conditions"] if not item["ok"]}
        assert "mail_env" in failed and "bearer" in failed
    finally:
        stack.close()


def test_file_component_then_dotdot_is_rejected(tmp_path):
    safe = tmp_path / "safe"
    safe.mkdir(mode=0o700)
    file_component = safe / "file"
    file_component.write_text("not a directory\n")
    # OS cannot traverse a regular file as a directory.
    assert checks.resolve_tool("tmux", search_dirs=[
        str(file_component / ".." / "safe")]) is None


def test_recorded_tool_returns_verified_physical_path(tmp_path):
    safe = tmp_path / "safe"
    safe.mkdir(mode=0o700)
    tool = _write_executable(safe / "target", "#!/bin/sh\nexit 0\n")
    tool.chmod(0o755)
    link = safe / "tmux"
    link.symlink_to(tool)
    state = {"resolved_tools": {"tmux": str(link)}}
    assert checks.recorded_tool("tmux", state=state) == str(tool.resolve())
    assert checks.resolve_tool("tmux", state=state) == str(tool.resolve())
    report = checks.tool_report("tmux", state=state)
    assert report["path"] == str(tool.resolve())


def test_install_state_runner_wins_over_stale_pidfile(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    old_runner = stack.home / "mail-service/renders/old/run-agentstack-mail.sh"
    _write_executable(old_runner, "#!/bin/sh\nsleep 30\n")
    new_runner = next((stack.home / "mail-service/renders").glob("*/run-agentstack-mail.sh"))
    supervisor = stack.home / "bin/lib/mail_log_runner.py"
    supervisor.parent.mkdir(parents=True)
    receipt = tmp_path / "cli-child.pid"
    supervisor.write_text(
        "import pathlib, subprocess, sys, time\n"
        "child = subprocess.Popen(['/bin/sh', sys.argv[3]])\n"
        "pathlib.Path(sys.argv[1]).write_text(str(child.pid))\n"
        "time.sleep(30)\n")
    process = subprocess.Popen([sys.executable, str(supervisor), str(receipt),
                                "/bin/bash", str(old_runner)])
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not receipt.exists():
            time.sleep(0.02)
        pidfile = stack.home / "mail-service/runtime/agentstack-mail.pid"
        pidfile.write_text(f"{process.pid}\n{old_runner}\n")
        command = [str(ROOT / "bin/agentstack-scope-migrate"), "plan", "--for-cutover",
                   "--mail-mode", "auto", "--json", "--home", str(stack.home)]
        done = subprocess.run(command, env=stack_env(stack), capture_output=True,
                              text=True, timeout=30)
        plan = json.loads(done.stdout)
        assert done.returncode == 2, (plan["reasons"], done.stderr)
        assert "PREFLIGHT_LEGACY_MAIL_LOOP" in {
            reason["code"] for reason in plan["reasons"]}
    finally:
        process.terminate()
        process.wait(timeout=5)
        stack.close()


def test_install_state_and_pidfile_same_runner_is_not_blocked(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    runner = next((stack.home / "mail-service/renders").glob("*/run-agentstack-mail.sh"))
    supervisor = stack.home / "bin/lib/mail_log_runner.py"
    supervisor.parent.mkdir(parents=True)
    receipt = tmp_path / "cli-same.pid"
    supervisor.write_text(
        "import pathlib, subprocess, sys, time\n"
        "child = subprocess.Popen(['/bin/sh', sys.argv[3]])\n"
        "pathlib.Path(sys.argv[1]).write_text(str(child.pid))\n"
        "time.sleep(30)\n")
    process = subprocess.Popen([sys.executable, str(supervisor), str(receipt),
                                "/bin/bash", str(runner)])
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not receipt.exists():
            time.sleep(0.02)
        (stack.home / "mail-service/runtime/agentstack-mail.pid").write_text(
            f"{process.pid}\n{runner}\n")
        done = subprocess.run(
            [str(ROOT / "bin/agentstack-scope-migrate"), "plan", "--for-cutover",
             "--mail-mode", "auto", "--json", "--home", str(stack.home)],
            env=stack_env(stack), capture_output=True, text=True, timeout=30)
        plan = json.loads(done.stdout)
        assert done.returncode == 0, (plan["reasons"], done.stderr)
        assert plan["cutover"]["result"] == "ready"
    finally:
        process.terminate()
        process.wait(timeout=5)
        stack.close()


def test_install_state_conflicting_render_pointers_block(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    try:
        other = stack.home / "mail-service/renders/other"
        other.mkdir(parents=True)
        (other / "run-agentstack-mail.sh").write_text("#!/bin/sh\n")
        metadata = other / "deployment.json"
        metadata.write_text(json.dumps({"service_env": str(other / "service.env")}))
        metadata.chmod(0o600)
        state_path = stack.home / "install-state.json"
        state = json.loads(state_path.read_text())
        state["agent_mail"]["deployment_metadata"] = str(metadata)
        state_path.write_text(json.dumps(state))
        done = subprocess.run(
            [str(ROOT / "bin/agentstack-scope-migrate"), "plan", "--for-cutover",
             "--mail-mode", "auto", "--json", "--home", str(stack.home)],
            env=stack_env(stack), capture_output=True, text=True, timeout=30)
        plan = json.loads(done.stdout)
        assert done.returncode == 2, (plan["reasons"], done.stderr)
        assert "CUTOVER_DEPLOYMENT_MISMATCH" in {
            reason["code"] for reason in plan["reasons"]}
    finally:
        stack.close()


def _install_capability_records(monkeypatch):
    """Run the installer's real capability producer against a fake manifest."""
    text = (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
    start = text.index(
        'origin_capable = os.environ.get("AGENTSTACK_INSTALL_MAIL_ORIGIN_CAPABLE")')
    end = text.index("\n\n\ndef _resolved_tool(name):", start)
    namespace: dict[str, object] = {"os": os, "manifest": {}}
    monkeypatch.setenv("AGENTSTACK_INSTALL_MAIL_ORIGIN_CAPABLE", "true")
    exec(text[start:end], namespace)
    return namespace["manifest"]


def _install_resolved_tools(monkeypatch, tools_dir):
    """Run the installer's real resolved-tools producer with an isolated PATH."""
    text = (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
    start = text.index("def _resolved_tool(name):")
    anchor = text.index('manifest["resolved_tools"]', start)
    snippet = text[start:text.index("}\n", anchor) + 1]
    namespace: dict[str, object] = {
        "os": os, "pathlib": pathlib, "shutil": shutil, "sys": sys, "manifest": {},
    }
    monkeypatch.setenv("PATH", str(tools_dir))
    exec(snippet, namespace)
    return namespace["manifest"]["resolved_tools"]


def _render_installed_deployment(stack):
    text = (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
    renderer = text.split("render_native_mail_runner() {", 1)[1]
    renderer = renderer.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
    render = stack.home / "mail-service/renders/fixture-run"
    # The renderer refuses to replace a different immutable runner/deployment;
    # the fixture's placeholders are replaced by the real producer output.
    (render / "run-agentstack-mail.sh").unlink()
    (render / "deployment.json").unlink()
    deployment = render / "deployment.json"
    arguments = [
        str(render / "run-agentstack-mail.sh"),
        str(render / "agentstack-mail-service"),
        str(render / "agentstack-mail"),
        str(render / "service.env"),
        str(stack.db.parent),
        "fixture-source",
        str(stack.home / "venv"),
        f"http://127.0.0.1:{stack.port}/mcp",
        str(render / "enroll-unused"),
        str(deployment),
        str(render / "runtime_client.py"),
        sys.executable,
        "legacy",
        "",
        "",
        "true",
    ]
    done = subprocess.run(
        [sys.executable, "-c", renderer, *arguments],
        env={"PATH": "/usr/bin:/bin", "HOME": str(stack.user_home)},
        text=True, capture_output=True, timeout=30,
    )
    assert done.returncode == 0, done.stderr
    return deployment


def _write_installed_dashboard_state(stack):
    """Write the real producer payload from a short-lived process.

    The producer records its own PID and birth. Running it in a child that then
    exits models a stopped generation with a dead supervisor, so the stopped
    branch is exercised without inventing a payload by hand.
    """
    runtime = stack.home / "runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    state_path = runtime / "dashboard-service.json"
    code = (
        "import importlib.util, pathlib, sys\n"
        "spec = importlib.util.spec_from_file_location('runner', sys.argv[1])\n"
        "module = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(module)\n"
        "module._write_state(pathlib.Path(sys.argv[2]))\n"
    )
    done = subprocess.run(
        [sys.executable, "-c", code, str(ROOT / "dashboard" / "service_runner.py"),
         str(stack.home / "dashboard" / "server.py")],
        env={"PATH": "/usr/bin:/bin", "HOME": str(stack.user_home),
             "AGENTSTACK_RUNTIME_DIR": str(runtime),
             "AGENTSTACK_DASHBOARD_RUN_STATE": str(state_path),
             "AGENTSTACK_DASHBOARD_LOG": str(runtime / "dashboard.log")},
        text=True, capture_output=True, timeout=30,
    )
    assert done.returncode == 0, done.stderr
    return state_path


def _native_mail_renderer():
    text = (ROOT / "scripts" / "install.sh").read_text(encoding="utf-8")
    renderer = text.split("render_native_mail_runner() {", 1)[1]
    return renderer.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]


def _render_native_mail_deployment(tmp_path, base, *origin):
    base.mkdir(parents=True, exist_ok=True)
    deployment = base / "deployment.json"
    arguments = [
        str(base / "run-agentstack-mail.sh"), str(base / "service"),
        str(base / "server"), str(base / "service.env"), str(base / "state"),
        "fixture-source", str(base / "venv"),
        "http://127.0.0.1:1/mcp", str(base / "enroll"), str(deployment),
        str(base / "client.py"), sys.executable, "legacy", "", "",
    ]
    done = subprocess.run(
        [sys.executable, "-c", _native_mail_renderer(), *arguments, *origin],
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)},
        text=True, capture_output=True, timeout=30,
    )
    return done, deployment


def test_native_mail_runner_keeps_legacy_fifteen_argument_renders(tmp_path):
    done, deployment = _render_native_mail_deployment(tmp_path, tmp_path / "legacy")
    assert done.returncode == 0, done.stderr
    assert "installed_capabilities" not in json.loads(deployment.read_text())

    done, deployment = _render_native_mail_deployment(
        tmp_path, tmp_path / "current", "true")
    assert done.returncode == 0, done.stderr
    assert json.loads(deployment.read_text())["installed_capabilities"] == {
        "instance_origin_key_v1": True}


def test_native_mail_runner_reuses_an_old_deployment_without_rewriting(tmp_path):
    base = tmp_path / "reused"
    done, deployment = _render_native_mail_deployment(tmp_path, base)
    assert done.returncode == 0, done.stderr
    original = deployment.read_bytes()
    assert "installed_capabilities" not in json.loads(original)

    done, deployment = _render_native_mail_deployment(tmp_path, base, "true")
    assert done.returncode == 0, done.stderr
    assert deployment.read_bytes() == original
    assert "installed_capabilities" not in json.loads(deployment.read_text())


def test_native_mail_runner_refuses_a_modified_deployment(tmp_path):
    base = tmp_path / "modified"
    done, deployment = _render_native_mail_deployment(tmp_path, base)
    assert done.returncode == 0, done.stderr
    payload = json.loads(deployment.read_text())
    payload["mcp_url"] = "http://127.0.0.1:9/mcp"
    deployment.write_text(
        json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n",
        encoding="utf-8")
    original = deployment.read_bytes()

    done, _ = _render_native_mail_deployment(tmp_path, base, "true")
    assert done.returncode != 0
    assert "refusing to rewrite immutable deployment metadata" in done.stderr
    assert deployment.read_bytes() == original


def test_real_installer_artifacts_pass_the_capability_preflight(tmp_path, monkeypatch):
    """Artifacts from the real producers, with no checkout or git available."""
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}],
                  services=None)
    try:
        # The real installer renderer produces the Mail systemd units, including
        # UMask=0077, and records the observations the planner reconciles.
        details, _, _ = _render_scope_service_units(stack, "systemd")
        _scope_manager_double(stack, details)
        deployment = _render_installed_deployment(stack)
        deployment_payload = json.loads(deployment.read_text())
        assert deployment_payload["installed_capabilities"] == {
            "instance_origin_key_v1": True}

        state_path = stack.home / "install-state.json"
        state = json.loads(state_path.read_text())
        state.pop("repo_root", None)
        capabilities = _install_capability_records(monkeypatch)
        state["installed_capabilities"] = capabilities["installed_capabilities"]
        state["components"] = capabilities["components"]
        state["resolved_tools"] = _install_resolved_tools(monkeypatch, stack.fake_bin)
        install_examples.write_manifest(
            state, state_path, repo=ROOT, python=sys.executable)

        runtime_state = _write_installed_dashboard_state(stack)
        assert json.loads(runtime_state.read_text())["installed_capabilities"] == {
            "dashboard_instance_resume_v1": True}

        # No checkout and no git: the capability records alone must satisfy the
        # preflight, so drop git from PATH while keeping the planner's stubs.
        minimal = tmp_path / "minimal-bin"
        minimal.mkdir()
        for name in ("tmux", "launchctl", "systemctl"):
            shutil.copy(stack.fake_bin / name, minimal / name)
        dirname = next((path for path in ("/usr/bin/dirname", "/bin/dirname")
                        if Path(path).exists()), None)
        assert dirname
        (minimal / "dirname").symlink_to(dirname)
        monkeypatch.setenv("PATH", str(minimal))

        rc, plan, done = run(stack, "--for-cutover", mode="auto")
        assert plan["preflight_checks"]["capabilities"]["declared"] is True
        checks_by_capability = {
            item["capability"]: item
            for item in plan["preflight_checks"]["checks"]
            if "capability" in item
        }
        assert checks_by_capability["instance_origin_key_v1"]["ok"] is True
        assert checks_by_capability["dashboard_instance_resume_v1"]["ok"] is True
        reason_codes = {reason["code"] for reason in plan["reasons"]}
        assert "CAPABILITY_MISSING_INSTANCE_ORIGIN_KEY_V1" not in reason_codes
        assert "CAPABILITY_MISSING_DASHBOARD_INSTANCE_RESUME_V1" not in reason_codes
        tool_checks = [item for item in plan["preflight_checks"]["checks"]
                       if item["code"] == "PREFLIGHT_TOOL"]
        assert tool_checks and all(item["ok"] for item in tool_checks), tool_checks
        assert "WRITER_STATE_UNVERIFIED" not in reason_codes, plan["reasons"]
    finally:
        stack.close()


def _dashboard_next_start_state():
    return {
        "installed_capabilities": {"dashboard_instance_resume_v1": True},
        "components": {"dashboard": {"installed_capabilities": {
            "dashboard_instance_resume_v1": True}}},
    }


def _dashboard_capability_item(home, state=None):
    gate = checks.capability_gate(
        state or _dashboard_next_start_state(),
        {"installed_capabilities": {"instance_origin_key_v1": True}},
        home=home)
    return next(check for check in gate["checks"]
                if check["capability"] == "dashboard_instance_resume_v1")


def test_python_script_detection_ignores_options_and_data_arguments():
    target = "/opt/stack/dashboard/service_runner.py"
    assert checks._python_executes_script(["python3", target], target)
    assert checks._python_executes_script(["python3", "-u", target], target)
    assert checks._python_executes_script(["python3", "-X", "dev", target], target)
    assert checks._python_executes_script(["python3", "-Xdev", target], target)
    assert checks._python_executes_script(["python3", "-W", "ignore", target], target)
    assert checks._python_executes_script(["python3", "--", target], target)
    assert not checks._python_executes_script(["python3", "-c", "pass", target], target)
    assert not checks._python_executes_script(["python3", "-m", "pkg", target], target)
    assert not checks._python_executes_script(["python3", "other.py", target], target)
    assert not checks._python_executes_script(["python3", "--unknown", target], target)
    assert not checks._python_executes_script(["/bin/sh", target], target)


def test_dashboard_nohup_record_and_launchd_label_are_one_writer(tmp_path, monkeypatch):
    home = tmp_path / "home"
    user_home = tmp_path / "user-home"
    (home / "runtime").mkdir(parents=True, mode=0o700)
    (user_home / "Library/LaunchAgents").mkdir(parents=True, mode=0o700)
    prefix = "org.example.scope"
    plist = user_home / "Library/LaunchAgents" / f"{prefix}.agentdashboard.plist"
    plist.write_text("<plist/>", encoding="utf-8")
    tools = tmp_path / "tools"
    tools.mkdir(mode=0o700)
    launchctl = _write_executable(
        tools / "launchctl",
        f"#!/bin/sh\nprintf '123\\t0\\t{prefix}.agentdashboard\\n'\n",
    )
    state = {
        "services": [{"kind": "nohup", "pidfile": str(home / "runtime/dashboard.pid")}],
        "env": {"AGENTSTACK_RUNTIME_DIR": str(home / "runtime")},
        "resolved_tools": {"launchctl": str(launchctl)},
    }
    settings = {"AGENTSTACK_LABEL_PREFIX": ("present-value", prefix)}
    monkeypatch.setenv("HOME", str(user_home))
    monkeypatch.setenv("AGENTSTACK_SCOPE_SERVICE_MANAGER", "launchd")

    issues = []
    writers = scope_migrate.inspect_writers(home, settings, state, [], [], issues)

    assert issues == []
    dashboard = [
        writer for writer in writers
        if writer["id"] == "dashboard" or writer["id"].startswith(f"{prefix}.agentdashboard")
    ]
    assert len(dashboard) == 1, writers
    assert dashboard[0]["id"] == f"{prefix}.agentdashboard"
    assert dashboard[0]["kind"] == "launchd"
    assert dashboard[0]["state"] == "running"
    assert dashboard[0]["path"] == str(plist)


def test_dashboard_process_table_unavailable_is_unverified(tmp_path, monkeypatch):
    home = tmp_path / "stack"
    runtime = home / "runtime"
    runtime.mkdir(parents=True)
    monkeypatch.setattr(checks, "_process_table", lambda: None)

    # A live-looking service record must not be approved without a table...
    (runtime / "dashboard-service.json").write_text(json.dumps({
        "supervisor_pid": os.getpid(),
        "process_birth": checks._process_birth_token(os.getpid()),
    }))
    item = _dashboard_capability_item(home)
    assert item["ok"] is False
    assert item["reason"] == "running-generation-unverified"

    # ...and a missing record must not be read as a proven absence either.
    (runtime / "dashboard-service.json").unlink()
    item = _dashboard_capability_item(home)
    assert item["ok"] is False
    assert item["reason"] == "running-generation-unverified"


def test_dashboard_data_argument_does_not_bind_a_supervisor(tmp_path):
    home = tmp_path / "stack"
    (home / "dashboard").mkdir(parents=True)
    runtime = home / "runtime"
    runtime.mkdir()
    child = subprocess.Popen([
        sys.executable, "-c", "import time; time.sleep(30)",
        str(home / "dashboard/service_runner.py"),
    ])
    try:
        (runtime / "dashboard-service.json").write_text(json.dumps({
            "supervisor_pid": child.pid,
            "process_birth": checks._process_birth_token(child.pid),
            "installed_capabilities": {"dashboard_instance_resume_v1": True},
        }))
        observed = checks.inspect_dashboard_runtime(home)
        assert observed["matched_supervisor"] is False
        assert observed["running"] is True
        item = _dashboard_capability_item(home)
        assert item["ok"] is False
        assert item["reason"] == "running-generation-unverified"
    finally:
        child.terminate()
        child.wait(timeout=5)


def test_darwin_framework_python_is_recognized_as_a_service_supervisor(tmp_path, monkeypatch):
    monkeypatch.setattr(checks.sys, "platform", "darwin")
    python = ("/Library/Frameworks/Python.framework/Versions/3.12/Resources/"
              "Python.app/Contents/MacOS/Python")
    dashboard_runner = str(tmp_path / "dashboard/service_runner.py")
    assert checks._python_executes_script([python, dashboard_runner], dashboard_runner)
    assert not checks._python_executes_script(["/tmp/Python", dashboard_runner], dashboard_runner)
    assert not checks._python_executes_script([python, "-c", "pass", dashboard_runner],
                                             dashboard_runner)

    mail_runner = str(tmp_path / "mail-service/run-agentstack-mail.sh")
    supervisor = str(tmp_path / "bin/lib/mail_log_runner.py")
    arguments = [python, supervisor, "--", "/bin/bash", mail_runner]
    monkeypatch.setattr(checks, "_process_arguments", lambda pid: arguments)
    monkeypatch.setattr(checks, "_process_uid", lambda pid: os.getuid())
    monkeypatch.setattr(checks, "_process_birth_token", lambda pid: "darwin:birth")

    assert checks._is_log_runner_supervisor(123, mail_runner, os.getuid()) == "darwin:birth"
    assert checks._is_log_runner_supervisor(123, mail_runner + ".other", os.getuid()) is None
    arguments[0] = "/tmp/Python"
    assert checks._is_log_runner_supervisor(123, mail_runner, os.getuid()) is None


def test_dashboard_runtime_and_state_are_private_under_a_permissive_umask(tmp_path):
    home = tmp_path / "stack"
    runtime = home / "runtime"
    state_path = runtime / "dashboard-service.json"
    (home / "dashboard").mkdir(parents=True)
    shutil.copy(ROOT / "dashboard" / "service_runner.py",
                home / "dashboard" / "service_runner.py")
    server = home / "dashboard" / "server.py"
    server.write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(tmp_path),
        "AGENTSTACK_RUNTIME_DIR": str(runtime),
        "AGENTSTACK_DASHBOARD_RUN_STATE": str(state_path),
        "AGENTSTACK_DASHBOARD_LOG": str(runtime / "dashboard.log"),
    }
    original_umask = os.umask(0o002)
    try:
        process = subprocess.Popen(
            [sys.executable, str(home / "dashboard" / "service_runner.py"),
             str(server)],
            env=env, text=True,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    finally:
        os.umask(original_umask)
    try:
        _wait_for_dashboard_state(state_path)
        # _configure_logger creates the directory before _write_state runs; the
        # first creator must already make it private.
        assert stat.S_IMODE(runtime.stat().st_mode) == 0o700
        assert stat.S_IMODE(state_path.stat().st_mode) == 0o600
        assert checks.read_record(state_path)["installed_capabilities"] == {
            "dashboard_instance_resume_v1": True}
        assert _dashboard_capability_item(home)["ok"] is True
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def _spawn_real_dashboard_runner(tmp_path, home):
    (home / "dashboard").mkdir(parents=True)
    runtime = home / "runtime"
    runtime.mkdir()
    shutil.copy(ROOT / "dashboard" / "service_runner.py",
                home / "dashboard" / "service_runner.py")
    server = tmp_path / "fake_dashboard_server.py"
    server.write_text("import time\ntime.sleep(60)\n", encoding="utf-8")
    env = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(tmp_path),
        "AGENTSTACK_RUNTIME_DIR": str(runtime),
        "AGENTSTACK_DASHBOARD_RUN_STATE": str(runtime / "dashboard-service.json"),
        "AGENTSTACK_DASHBOARD_LOG": str(runtime / "dashboard.log"),
    }
    return subprocess.Popen(
        [sys.executable, str(home / "dashboard" / "service_runner.py"), str(server)],
        env=env, text=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _wait_for_dashboard_state(path, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            payload = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError):
            payload = None
        if isinstance(payload, dict) and payload.get("process_birth"):
            return payload
        time.sleep(0.02)
    raise AssertionError("the Dashboard service state was not written")


def test_dashboard_real_runner_binds_birth_and_runtime_capability(tmp_path):
    home = tmp_path / "stack"
    process = _spawn_real_dashboard_runner(tmp_path, home)
    state_path = home / "runtime/dashboard-service.json"
    try:
        payload = _wait_for_dashboard_state(state_path)
        assert payload["supervisor_pid"] == process.pid
        assert payload["process_birth"] == checks._process_birth_token(process.pid)
        assert _dashboard_capability_item(home)["ok"] is True

        tampered = dict(payload, process_birth="linux:0")
        state_path.write_text(json.dumps(tampered))
        item = _dashboard_capability_item(home)
        assert item["ok"] is False
        assert item["reason"] == "running-generation-unverified"

        missing = dict(payload)
        missing.pop("installed_capabilities", None)
        state_path.write_text(json.dumps(missing))
        item = _dashboard_capability_item(home)
        assert item["ok"] is False
        assert item["reason"] == "running-generation-missing"
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def test_live_dashboard_pid_without_a_bound_generation_blocks(tmp_path):
    home = tmp_path / "stack"
    runtime = home / "runtime"
    runtime.mkdir(parents=True)
    (runtime / "dashboard-service.json").write_text(json.dumps({
        "supervisor_pid": 2_000_000_000,
        "server_path": str(home / "dashboard/server.py"),
    }))
    (runtime / "dashboard.pid").write_text(f"{os.getpid()}\n")
    item = _dashboard_capability_item(home)
    assert item["ok"] is False
    assert item["reason"] == "running-generation-unverified"


def _systemd_mail_units(tmp_path, umask):
    home = tmp_path / "stack"
    user_home = tmp_path / "user"
    directory = user_home / ".config/systemd/user"
    directory.mkdir(parents=True)
    label = "org.agentstack.mail"
    timer = directory / f"{label}.timer"
    service = directory / f"{label}.service"
    timer.write_text(
        "[Unit]\nDescription=Mail sweep\n\n[Timer]\nOnBootSec=1min\n"
        f"OnUnitActiveSec=5min\nAccuracySec=30s\nUnit={service.name}\n")
    lines = ["[Unit]", "Description=Mail", "", "[Service]",
             "Type=oneshot", "KillMode=process"]
    if umask is not None:
        lines.append(f"UMask={umask}")
    lines.extend([
        f'Environment=HOME="{user_home}"',
        f'Environment=AGENTSTACK_HOME="{home}"',
        'Environment=PATH="/usr/bin:/bin"',
        "Environment=AGENTSTACK_MAILCTL_SWEEP=1",
        f'ExecStart="{home}/bin/agentstack-mailctl" start',
        "StandardOutput=append:/tmp/mail.log",
        "StandardError=append:/tmp/mail.log",
    ])
    service.write_text("\n".join(lines) + "\n")
    record = {"kind": "systemd-user", "unit": timer.name, "path": str(timer)}
    return record, home, user_home, service


def test_mail_oneshot_accepts_umask_0077_and_an_old_unit(tmp_path):
    for umask in ("0077", None):
        record, home, user_home, _ = _systemd_mail_units(tmp_path / str(umask), umask)
        units = scope_migrate._systemd_mail_supervision(record, home, user_home, {})
        assert [unit["name"] for unit in units] == [record["unit"],
                                                    record["unit"].replace(".timer", ".service")]


def test_mail_oneshot_rejects_a_modified_umask(tmp_path):
    record, home, user_home, _ = _systemd_mail_units(tmp_path, "0000")
    with pytest.raises(ValueError, match="differs from the installer definition"):
        scope_migrate._systemd_mail_supervision(record, home, user_home, {})


def test_platform_inapplicable_null_tool_is_not_an_unsafe_path(tmp_path):
    phantom = "launchctl" if sys.platform != "darwin" else "systemctl"
    state = {"resolved_tools": {phantom: None, "tmux": None}}
    report = checks.tool_report(phantom, state=state)
    assert report == {
        "name": phantom, "path": "", "ok": True, "not_applicable": True,
        "reason": "TOOL_NOT_APPLICABLE", "recorded": "",
    }
    # An applicable tool with a recorded null remains a hard failure.
    tmux = checks.tool_report("tmux", state=state)
    assert tmux["ok"] is False and tmux["reason"] == "RESOLVED_TOOL_UNSAFE"
    # An inapplicable tool with any other invalid value is still unsafe.
    for value in ("", 5, str(tmp_path / "elsewhere")):
        invalid = checks.tool_report(phantom, state={"resolved_tools": {phantom: value}})
        assert invalid["ok"] is False
        assert invalid["reason"] == "RESOLVED_TOOL_UNSAFE"

    home = tmp_path / "home"
    home.mkdir()
    preflight = checks.preflight_report(
        home, state, {}, {"deployment": "", "db": "", "mcp_url": "", "pidfile": ""},
        {"projects": []}, {"keep": []})
    item = next(check for check in preflight["checks"]
                if check["code"] == "PREFLIGHT_TOOL" and check.get("tool") == phantom)
    assert item["ok"] is True
    assert item["message"] == f"{phantom} is not applicable on this platform."
