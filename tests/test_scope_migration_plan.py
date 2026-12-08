"""Read-only preflight for the project -> instance scope migration (PR5a)."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import plistlib
import shlex
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile

import pytest


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "bin/agentstack-scope-migrate"
PREFIX = "org.agentstack.test.scope"


def _install_protected_roots_reader(home: Path) -> None:
    lib = home / "bin/lib"
    lib.mkdir(parents=True, exist_ok=True)
    shutil.copy(ROOT / "bin/lib/protected_roots.py", lib)
    shutil.copy(ROOT / "packages/agentstack_mail/src/agentstack_mail/reservation_paths.py", lib)


class Stack:
    def __init__(self, tmp_path: Path, *, projects, mail="managed", extras="",
                 project_key: str | None = None, sessions=(), persistent=(),
                 services="launchd", windows=None, scope_mode="project",
                 ledger=None, deployment_db=None, vault_path=None,
                 source_id="fixture-source", wal=False, keep_writer=False):
        self.tmp_path = tmp_path
        self.home = tmp_path / "stack"
        self.user_home = tmp_path / "user"
        self.vault = Path(vault_path) if vault_path else tmp_path / "vault"
        self.extra = tmp_path / "extra"
        self.work = tmp_path / "work"
        for path in (self.home, self.user_home, self.vault, self.extra, self.work):
            path.mkdir(parents=True, exist_ok=True)
        self.project_key = str(self.vault) if project_key is None else project_key
        self.sock = None
        self.mail = mail
        self.source_id = source_id
        self.wal = wal
        self.writer = None
        self.sessions = list(sessions)
        self.service_manager = "launchd" if sys.platform == "darwin" else "systemd"
        # The macOS Unix socket address limit is shorter than pytest's TMPDIR.
        self._tmux_tmp = tempfile.TemporaryDirectory(prefix="scope-tmux-", dir="/tmp")
        self.tmux_root = Path(self._tmux_tmp.name).resolve()
        self.tmux_rc = 0
        self.hide_tmux = False
        self.launchctl_rc = 0
        self.launchctl_output = ""
        self.systemctl_rc = 0
        self.systemctl_output = ""
        self.services = services
        port = 1
        if mail in {"managed", "external"}:
            self.sock = socket.socket()
            self.sock.bind(("127.0.0.1", 0))
            self.sock.listen(8)
            port = self.sock.getsockname()[1]
        self.port = port
        self._write_stack(projects, windows or {}, scope_mode, deployment_db, keep_writer)
        self._write_env(extras, mail)
        if ledger is not None:
            self._write_ledger(ledger)
        self._write_sessions(sessions)
        self._write_persistent(persistent)

    def close(self):
        if self.sock is not None:
            self.sock.close()
        if self.writer is not None:
            self.writer.close()
            self.writer = None
        self._tmux_tmp.cleanup()

    def _write_stack(self, projects, windows, scope_mode, deployment_db, keep_writer):
        db = self.home / "mail/storage.sqlite3"
        db.parent.mkdir(parents=True)
        connection = sqlite3.connect(db)
        connection.executescript(
            ("PRAGMA journal_mode=WAL;" if self.wal else "PRAGMA journal_mode=DELETE;") +
            "CREATE TABLE projects(id INTEGER PRIMARY KEY, slug TEXT UNIQUE, human_key TEXT,"
            " created_at TEXT, archived_at TEXT);"
            "CREATE TABLE agents(id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT,"
            " program TEXT, model TEXT, retired_at TEXT);"
            "CREATE TABLE window_identities(id INTEGER PRIMARY KEY, project_id INTEGER,"
            " window_uuid TEXT, display_name TEXT, expires_ts TEXT);"
            "CREATE TABLE mail_instances(id INTEGER PRIMARY KEY, instance_id TEXT, created_at TEXT);"
        )
        connection.execute("INSERT INTO mail_instances VALUES (1, 'fixture-instance', NULL)")
        agent_id = 1
        window_id = 1
        for project_id, project in enumerate(projects, 1):
            connection.execute("INSERT INTO projects VALUES (?,?,?,?,NULL)",
                               (project_id, project["slug"], project.get("human_key", f"/k/{project_id}"),
                                "2026-01-01T00:00:00Z"))
            for name, retired in project.get("agents", []):
                connection.execute("INSERT INTO agents VALUES (?,?,?,?,?,?)",
                                   (agent_id, project_id, name, "fixture", "fixture",
                                    "2026-01-01T00:00:00Z" if retired else None))
                agent_id += 1
            for uuid, expired in windows.get(project["slug"], []):
                connection.execute("INSERT INTO window_identities VALUES (?,?,?,?,?)",
                                   (window_id, project_id, uuid, f"window-{window_id}",
                                    "2020-01-01T00:00:00Z" if expired else None))
                window_id += 1
        if scope_mode == "instance":
            connection.execute("CREATE TABLE namespace_metadata(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            connection.execute("INSERT INTO namespace_metadata VALUES ('scope_mode', 'instance')")
        connection.commit()
        if keep_writer:
            self.writer = connection
        else:
            connection.close()
        self.db = db

        render = self.home / "mail-service/renders/fixture-run"
        render.mkdir(parents=True)
        (render / "run-agentstack-mail.sh").write_text("#!/bin/sh\n")
        (render / "service.env").write_text("AGENTSTACK_MAIL_DB=%s\n" % db)
        if self.mail == "managed":
            deployment_db = deployment_db or db.parent
            (render / "deployment.json").write_text(json.dumps({
                "kind": "orrery-mail-deployment-v1",
                "source_id": self.source_id,
                "service_env": str(render / "service.env"),
                "state_root": str(deployment_db),
                "mcp_url": f"http://127.0.0.1:{self.port}/mcp",
                "candidate_venv": str(self.home / "venv"),
            }))
        if self.mail == "managed":
            (self.home / "mail-service/runtime").mkdir(parents=True)
            (self.home / "mail-service/runtime/agentstack-mail.pid").write_text(
                f"{os.getpid()}\n{render / 'run-agentstack-mail.sh'}\n")
        services = []
        if self.services == "launchd":
            directory = self.user_home / "Library/LaunchAgents"
            directory.mkdir(parents=True)
            for suffix, role in (("dashboard", ""), ("mail-watcher", "mail-watcher"),
                                 ("mail", "agent-mail-autostart")):
                path = directory / f"{PREFIX}.{suffix}.plist"
                path.write_text("<plist/>")
                entry = {"kind": "launchd", "label": f"{PREFIX}.{suffix}", "path": str(path)}
                if role:
                    entry["role"] = role
                services.append(entry)
        elif self.services == "systemd":
            directory = self.user_home / ".config/systemd/user"
            directory.mkdir(parents=True)
            for suffix, unit, role in (("dashboard", "dashboard", ""),
                                       ("mail-watcher", "mail-watcher", "mail-watcher"),
                                       ("mail", "mail", "agent-mail-autostart")):
                path = directory / f"{PREFIX}.{unit}.service"
                path.write_text("[Service]\n")
                entry = {"kind": "systemd-user", "unit": f"{PREFIX}.{unit}.service",
                         "path": str(path)}
                if role:
                    entry["role"] = role
                services.append(entry)
        bridge = self.home / "integrations/codex_app"
        bridge.mkdir(parents=True)
        (bridge / "install-state.json").write_text(json.dumps({
            "tool": "agentstack-codex-app", "install_dir": str(bridge),
            "plugin": {"enabled": True}}))
        state = {
            "schema_version": 1,
            "tool": "claude-agent-stack",
            "install_dir": str(self.home),
            "repo_root": str(ROOT),
            "agent_mail": {
                "provider": "agentstack",
                "deployment_identified": self.mail == "managed",
                "state_root": str(db.parent),
                "service_env": str(render / "service.env"),
                "deployment_metadata": str(render / "deployment.json"),
            },
            "services": services,
            "env": {"AGENTSTACK_MAIL_DB": str(db), "AGENTSTACK_PROJECT_KEY": self.project_key},
        }
        (self.home / "install-state.json").write_text(json.dumps(state))

    def _write_env(self, extras, mail):
        exports = {
            "AGENTSTACK_PROJECT_KEY": self.project_key,
            "AGENTSTACK_MAIL_DB": str(self.db),
            "AGENTSTACK_MAIL_DIR": str(self.home / "mail-service"),
            "AGENTSTACK_MAIL_HOME": str(self.home / "mail"),
            "AGENTSTACK_MCP_URL": f"http://127.0.0.1:{self.port}/mcp",
            "AGENTSTACK_PORT": "1",
            "AGENTSTACK_RUNTIME_DIR": str(self.home / "runtime"),
            "AGENTSTACK_WORKTREE_ROOT": str(self.tmp_path / "worktrees"),
            "AGENTSTACK_SPAWN_DIRS": "",
            "AGENTSTACK_LABEL_PREFIX": PREFIX,
            "AGENTSTACK_PERSISTENT_PROFILES_DIR": str(self.home / "profiles"),
        }
        if extras is not None:
            exports["AGENTSTACK_EXTRA_PROTECTED_ROOTS"] = extras
        for name in ("AGENTSTACK_MAIL_DIR",) if mail == "external" else ():
            exports[name] = str(self.home / "mail-service")
        lines = [f"export {name}={json.dumps(value)}" for name, value in exports.items()]
        (self.home / "env.sh").write_text("\n".join(lines) + "\n")

    def _write_ledger(self, roots):
        (self.home / "protected-roots.json").write_text(json.dumps({
            "schema_version": 1, "state": "active",
            "roots": [{"path": str(Path(root).resolve()), "shared_id": None} for root in roots],
        }))
        (self.home / "protected-roots.json").chmod(0o600)

    def _write_sessions(self, sessions):
        # Always isolate tmux: a test must never inspect the developer's panes.
        bin_dir = self.tmp_path / "fake-bin"
        bin_dir.mkdir(exist_ok=True)
        script = bin_dir / "tmux"
        script.write_text("""#!/bin/sh
sock=""
if [ "$1" = "-S" ]; then sock=$2; shift 2; fi
[ "$1" = list-panes ] || exit 1
if [ -n "$FAKE_TMUX_ROOT" ] && [ -n "$sock" ]; then
  case "$sock" in "$FAKE_TMUX_ROOT"/*) ;; *)
    printf 'no server running on %s\n' "$sock" >&2; exit 1 ;; esac
fi
if [ -z "$FAKE_TMUX_ROWS" ]; then
  printf 'no server running on %s\n' "${sock:-default}" >&2; exit 1
fi
printf '%s\n' "$FAKE_TMUX_ROWS"
exit "${FAKE_TMUX_RC:-0}"
""")
        script.chmod(0o755)
        for name, variable in (("launchctl", "LAUNCHCTL"), ("systemctl", "SYSTEMCTL")):
            command = bin_dir / name
            command.write_text(
                f"#!/bin/sh\nprintf '%s\\n' \"$FAKE_{variable}_OUTPUT\"\n"
                f"exit \"${{FAKE_{variable}_RC:-0}}\"\n")
            command.chmod(0o755)
        self.fake_bin = bin_dir
        self.tmux_rows = "\n".join(
            f"%{index}\t{name}\t{command}\t{cwd}"
            for index, (name, command, cwd) in enumerate(sessions, 1))
        if sessions:
            self.add_tmux_socket()

    def add_tmux_socket(self, name="default"):
        directory = self.tmux_root / f"tmux-{os.getuid()}"
        directory.mkdir(mode=0o700, exist_ok=True)
        path = directory / name
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
            server.bind(str(path))
        path.chmod(0o600)
        return path

    def _write_persistent(self, persistent):
        directory = self.home / "runtime/persistent"
        directory.mkdir(parents=True, exist_ok=True)
        for index, record in enumerate(persistent):
            profile = self.home / f"profiles/bot-{index}.json"
            profile.parent.mkdir(exist_ok=True)
            profile.write_text(json.dumps({"working_directory": record.get("cwd", str(self.vault))}))
            (directory / f"{record['name']}.json").write_text(json.dumps({
                "kind": "orrery-persistent-runtime-v1",
                "pid": os.getpid(),
                "profile_path": str(profile),
                "name": record["name"],
                "provider": record.get("provider", "hermes"),
            }))


def stack_env(stack: Stack):
    env = {
        **{key: value for key, value in os.environ.items()
           if not key.startswith(("AGENTSTACK_", "ORRERY_"))},
        "HOME": str(stack.user_home),
        "AGENTSTACK_HOME": str(stack.home),
        "AGENTSTACK_PYTHON": sys.executable,
        "AGENTSTACK_LABEL_PREFIX": PREFIX,
        "TMPDIR": str(stack.tmux_root),
        "TMUX_TMPDIR": str(stack.tmux_root),
        "AGENTSTACK_SCOPE_TMUX_ROOT": str(stack.tmux_root),
        "AGENTSTACK_SCOPE_TMUX_ROOT_ONLY": "1",
        "AGENTSTACK_SCOPE_TOOL_DIRS": str(stack.fake_bin),
    }
    if stack.hide_tmux:
        env["PATH"] = str(stack.fake_bin)
    elif getattr(stack, "fake_bin", None):
        env["PATH"] = str(stack.fake_bin) + os.pathsep + env["PATH"]
        env["FAKE_TMUX_ROWS"] = stack.tmux_rows
        env["FAKE_TMUX_ROOT"] = str(stack.tmux_root)
        env["FAKE_TMUX_RC"] = str(stack.tmux_rc)
        env["AGENTSTACK_SCOPE_SERVICE_MANAGER"] = stack.service_manager
        env["FAKE_LAUNCHCTL_RC"] = str(stack.launchctl_rc)
        env["FAKE_LAUNCHCTL_OUTPUT"] = stack.launchctl_output
        env["FAKE_SYSTEMCTL_RC"] = str(stack.systemctl_rc)
        env["FAKE_SYSTEMCTL_OUTPUT"] = stack.systemctl_output
    return env


def _only_unexpected_process_table_failure(plan, expected_reason_codes):
    failures = [check for check in plan["preflight_checks"]["checks"] if not check["ok"]]
    if len(failures) != 1:
        return False
    failure = failures[0]
    if (failure["code"] != "PREFLIGHT_LEGACY_MAIL_LOOP"
            or failure["severity"] != "unknown"
            or not failure["message"].startswith("The process table cannot be inspected,")):
        return False
    reasons = [reason for reason in plan["reasons"]
               if reason["code"] not in expected_reason_codes]
    return len(reasons) == 1 and all(
        reasons[0][field] == failure[field] for field in ("code", "severity", "message"))


def run(stack: Stack, *args, mode=None, explicit=False, json_output=True,
        expected_reason_codes=()):
    env = stack_env(stack)
    argv = [str(CLI), "plan", "--home", str(stack.home)]
    if json_output:
        argv.insert(2, "--json")
    if mode:
        argv += ["--mail-mode", mode]
    if explicit:
        argv += ["--keep-explicit"]
    argv += list(args)
    done = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=30)
    if not json_output:
        return done.returncode, done.stdout, done
    plan = json.loads(done.stdout)
    if _only_unexpected_process_table_failure(plan, expected_reason_codes):
        done = subprocess.run(argv, env=env, capture_output=True, text=True, timeout=30)
        plan = json.loads(done.stdout)
    return done.returncode, plan, done


@pytest.mark.parametrize("case,retry", [
    ("process-table-only", True),
    ("expected-collision", True),
    ("unreadable-on-retry", True),
    ("legacy-loop-running", False),
    ("another-preflight-failure", False),
    ("unexpected-collision", False),
])
def test_run_retries_only_an_unavailable_process_table(tmp_path, monkeypatch, case, retry):
    issue = {
        "code": "PREFLIGHT_LEGACY_MAIL_LOOP",
        "severity": "unknown",
        "message": "The process table cannot be inspected, so an old Mail restart loop is unknown.",
    }
    if case == "legacy-loop-running":
        issue.update(severity="blocked", message="An old Mail restart loop is still running.")
    reasons = [issue]
    checks = [{**issue, "ok": False}]
    expected_reason_codes = ()
    if case == "another-preflight-failure":
        other = {"code": "PREFLIGHT_TOOL", "severity": "blocked", "message": "Unsafe tool"}
        reasons.append(other)
        checks.append({**other, "ok": False})
    if case in {"expected-collision", "unexpected-collision"}:
        reasons.append({"code": "AGENT_NAME_COLLISION", "severity": "blocked", "message": "Collision"})
        if case == "expected-collision":
            expected_reason_codes = ("AGENT_NAME_COLLISION",)
    first = {"reasons": reasons, "preflight_checks": {"checks": checks}}
    first_rc = 2 if any(reason["severity"] == "blocked" for reason in reasons) else 3
    first_result = subprocess.CompletedProcess([], first_rc, json.dumps(first), "")
    if case == "unreadable-on-retry":
        second, second_result = first, first_result
    else:
        second = {"reasons": reasons[1:], "preflight_checks": {"checks": []}}
        second_rc = 2 if second["reasons"] else 0
        second_result = subprocess.CompletedProcess([], second_rc, json.dumps(second), "")
    responses = iter([first_result, second_result])
    commands = []

    def run_plan(argv, **kwargs):
        commands.append(argv)
        return next(responses)

    stack = Stack(tmp_path, projects=[])
    try:
        monkeypatch.setattr(subprocess, "run", run_plan)
        rc, plan, done = run(stack, expected_reason_codes=expected_reason_codes)
        assert len(commands) == (2 if retry else 1)
        if retry:
            assert commands[0] == commands[1]
        assert plan == (second if retry else first)
        assert done is (second_result if retry else first_result)
        assert rc == done.returncode
    finally:
        stack.close()


def digest(root: Path) -> dict[str, str]:
    result = {}
    for path in sorted(root.rglob("*")):
        key = str(path.relative_to(root))
        if path.is_symlink():
            result[key] = "link:" + os.readlink(path)
        elif path.is_file():
            result[key] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def _snapshot(stack):
    return digest(stack.home), digest(stack.user_home)


def _assert_read_only(stack, before):
    assert _snapshot(stack) == before, "the plan changed installed bytes"
    assert not list(stack.home.rglob("__pycache__")), "the plan wrote bytecode into the installation"
    assert not list(stack.user_home.rglob("__pycache__")), "the plan wrote bytecode under HOME"


def test_fresh_home_is_ready_and_writes_nothing(tmp_path):
    stack = Stack(tmp_path, projects=[], mail="absent", services=None)
    try:
        stack.home.joinpath("env.sh").unlink()
        stack.home.joinpath("install-state.json").unlink()
        stack.db.unlink()
        before = _snapshot(stack)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            url = f"http://127.0.0.1:{probe.getsockname()[1]}/mcp"
            rc, plan, _ = run(stack, "--fresh-mcp-url", url)
        assert plan["mail"]["mcp_url"] == url
        assert plan["mail"]["reachable"] is False
        assert (rc, plan["result"]) == (0, "ready"), plan["reasons"]
        assert plan["fresh_install"] is True
        assert plan["database"]["projects"] == []
        assert plan["writers"] == []
        _assert_read_only(stack, before)
    finally:
        stack.close()


def test_mac_like_single_project_reports_writers_and_protections(tmp_path):
    stack = Stack(
        tmp_path,
        projects=[{"slug": "vault", "agents": [("Alpha", False), ("Retired", True)]}],
        extras=str(tmp_path / "extra"),
        sessions=[
            ("ClaudeOne", "claude", str(tmp_path / "work/claude")),
            ("CodexOne", "codex", str(tmp_path / "work/codex")),
            ("DshOne", "dsh", str(tmp_path / "work/dsh")),
            ("HermesOne", "hermes", str(tmp_path / "work/hermes")),
            ("AgyOne", "agy", str(tmp_path / "work/agy")),
            ("mail-watcher", "python3", str(tmp_path / "work")),
        ],
        persistent=[{"name": "TelegramBot", "provider": "hermes"}],
        ledger=[str(tmp_path / "vault"), str(tmp_path / "extra")],
    )
    try:
        for name in ("claude", "codex", "dsh", "hermes", "agy"):
            (tmp_path / "work" / name).mkdir(parents=True)
        before = _snapshot(stack)
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (0, "ready"), plan["reasons"]
        assert len(plan["database"]["projects"]) == 1
        ids = {writer["id"] for writer in plan["writers"]}
        assert {"mail-server", "mail-watcher", "persistent-TelegramBot",
                "codex-app-bridge"} <= ids
        assert {session["harness"] for session in plan["sessions"]
                if session["name"] != "mail-watcher"} == {
            "claude", "codex", "dsh", "hermes", "antigravity"}
        assert any(session["name"] == "mail-watcher" for session in plan["sessions"])
        keep = set(plan["protected"]["keep"])
        assert str(stack.vault) in keep
        assert str(tmp_path / "extra") in keep
        assert all(str(tmp_path / "work" / name) in keep
                   for name in ("claude", "codex", "dsh", "hermes", "agy"))
        add = set(plan["protected"]["add"])
        assert str(stack.vault) not in add and str(tmp_path / "extra") not in add
        assert all(str(tmp_path / "work" / name) in add
                   for name in ("claude", "codex", "dsh", "hermes", "agy"))
        _assert_read_only(stack, before)
    finally:
        stack.close()


def test_multiple_projects_without_collision_is_ready(tmp_path):
    stack = Stack(
        tmp_path,
        projects=[
            {"slug": "one", "agents": [("Alpha", False)]},
            {"slug": "two", "agents": [("Beta", False), ("Gone", True)]},
        ],
        services="systemd",
        windows={"one": [("window-one", False)], "two": [("window-two", False)]},
    )
    try:
        before = _snapshot(stack)
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (0, "ready"), plan["reasons"]
        assert [item["slug"] for item in plan["database"]["projects"]] == ["one", "two"]
        assert plan["database"]["collisions"] == {"agent_names": [], "windows": []}
        assert plan["database"]["namespace_plan"] == "ready"
        assert any(writer["kind"] == "systemd-user" for writer in plan["writers"])
        assert any(str(writer["path"]).endswith(".service") for writer in plan["writers"])
        _assert_read_only(stack, before)
    finally:
        stack.close()


def test_multiple_projects_with_live_collisions_is_blocked(tmp_path):
    stack = Stack(
        tmp_path,
        projects=[
            {"slug": "one", "agents": [("Alpha", False)]},
            {"slug": "two", "agents": [("Alpha", False)]},
        ],
        windows={"one": [("same-window", False)], "two": [("same-window", False)]},
    )
    try:
        before = _snapshot(stack)
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (2, "blocked")
        codes = {reason["code"] for reason in plan["reasons"]}
        assert {"AGENT_NAME_COLLISION", "WINDOW_MAPPING_REQUIRED"} <= codes
        name_issue = next(item for item in plan["reasons"]
                          if item["code"] == "AGENT_NAME_COLLISION")
        assert "Alpha" in name_issue["message"]
        assert "retire" in name_issue["fix"].lower()
        assert plan["database"]["collisions"]["agent_names"][0]["live"] is True
        for reason in plan["reasons"]:
            assert {"code", "message", "fix", "severity"} <= set(reason)
        _assert_read_only(stack, before)
    finally:
        stack.close()


def test_explicit_keep_blocks_before_any_switch(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    try:
        before = _snapshot(stack)
        rc, plan, _ = run(stack, mode="keep", explicit=True)
        assert (rc, plan["result"]) == (2, "blocked")
        assert plan["mail"]["mode_explicit"] is True
        assert {reason["code"] for reason in plan["reasons"]} >= {"MAIL_KEEP_EXPLICIT"}
        assert any("auto" in reason["fix"] for reason in plan["reasons"]
                   if reason["code"] == "MAIL_KEEP_EXPLICIT")
        _assert_read_only(stack, before)
    finally:
        stack.close()


def test_default_keep_is_not_treated_as_explicit_keep(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    try:
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (0, "ready"), plan["reasons"]
        assert plan["mail"]["mode"] == "keep"
        assert plan["mail"]["mode_explicit"] is False
    finally:
        stack.close()


def test_external_mail_is_blocked(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}],
                  mail="external")
    try:
        before = _snapshot(stack)
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (2, "blocked")
        assert plan["mail"]["state"] == "external"
        assert "MAIL_EXTERNAL" in {reason["code"] for reason in plan["reasons"]}
        _assert_read_only(stack, before)
    finally:
        stack.close()


def test_non_git_vault_is_kept_by_default(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "vault", "agents": [("Alpha", False)]}])
    try:
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (0, "ready"), plan["reasons"]
        vault = str(stack.vault)
        assert vault in plan["protected"]["keep"]
        assert vault not in plan["protected"]["drop"]
        entry = next(item for item in plan["protected"]["current"] if item["path"] == vault)
        assert entry["git"] is False
        assert "project-key" in entry["sources"]
    finally:
        stack.close()


def test_symlinked_vault_is_resolved_once(tmp_path):
    library = tmp_path / "library"
    library.mkdir()
    link = tmp_path / "vault-link"
    link.symlink_to(library, target_is_directory=True)
    stack = Stack(tmp_path, projects=[{"slug": "vault", "agents": [("Alpha", False)]}],
                  project_key=str(link), extras=str(link), vault_path=library)
    try:
        before = _snapshot(stack)
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (0, "ready"), plan["reasons"]
        matches = [item for item in plan["protected"]["current"]
                   if item["path"] in {str(library), str(library.resolve())}]
        assert len(matches) == 1
        assert matches[0]["path"] == str(library.resolve())
        assert str(link) not in plan["protected"]["keep"]
        _assert_read_only(stack, before)
    finally:
        stack.close()


def test_retired_only_name_collision_gets_a_suffix(tmp_path):
    stack = Stack(
        tmp_path,
        projects=[
            {"slug": "one", "agents": [("Gone", True)]},
            {"slug": "two", "agents": [("Gone", True)]},
        ],
    )
    try:
        before = _snapshot(stack)
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (0, "ready"), plan["reasons"]
        entry = plan["database"]["collisions"]["agent_names"][0]
        assert entry["live"] is False
        assert entry["resolution"] == "retired-suffix"
        assert set(entry["renames"].values()) == {"Gone__retired_p1", "Gone__retired_p2"}
        _assert_read_only(stack, before)
    finally:
        stack.close()


def test_independent_retired_name_collisions_are_planned_together(tmp_path):
    stack = Stack(tmp_path, projects=[
        {"slug": "one", "agents": [("Gone", True), ("Old", True), ("Live", False)]},
        {"slug": "two", "agents": [("Gone", True), ("Old", True), ("Live", False)]},
    ])
    try:
        before = _snapshot(stack)
        rc, plan, _ = run(stack, expected_reason_codes=("AGENT_NAME_COLLISION",))
        assert (rc, plan["result"]) == (2, "blocked")
        collisions = {entry["name"]: entry for entry in plan["database"]["collisions"]["agent_names"]}
        for name in ("Gone", "Old"):
            assert collisions[name]["resolution"] == "retired-suffix"
            assert set(collisions[name]["renames"].values()) == {
                f"{name}__retired_p1", f"{name}__retired_p2"}
        assert collisions["Live"]["resolution"] == "rename-or-retire-one"
        assert {reason["code"] for reason in plan["reasons"]} == {"AGENT_NAME_COLLISION"}
        _assert_read_only(stack, before)
    finally:
        stack.close()


def test_existing_retired_suffix_blocks_only_its_collision_group(tmp_path):
    stack = Stack(tmp_path, projects=[
        {"slug": "one", "agents": [("Gone", True), ("Old", True), ("Gone__retired_p2", True)]},
        {"slug": "two", "agents": [("Gone", True), ("Old", True)]},
    ])
    try:
        before = _snapshot(stack)
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (2, "blocked")
        collisions = {entry["name"]: entry for entry in plan["database"]["collisions"]["agent_names"]}
        assert collisions["Gone"]["resolution"] == "unresolved-retired-suffix"
        assert collisions["Old"]["resolution"] == "retired-suffix"
        assert [reason["code"] for reason in plan["reasons"]] == ["AGENT_NAME_COLLISION_UNRESOLVED"]
        _assert_read_only(stack, before)
    finally:
        stack.close()


def test_missing_managed_database_is_unknown(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    try:
        stack.db.unlink()
        before = _snapshot(stack)
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (3, "unknown")
        assert "MAIL_DB_MISSING" in {reason["code"] for reason in plan["reasons"]}
        _assert_read_only(stack, before)
    finally:
        stack.close()


def test_invalid_installed_settings_block_instead_of_resetting(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    try:
        env = stack.home / "env.sh"
        env.write_text(env.read_text() +
                       'export AGENTSTACK_EXTRA_PROTECTED_ROOTS="$(rm -rf /)"\n')
        before = _snapshot(stack)
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (2, "blocked")
        assert "PROTECTION_SETTINGS_INVALID" in {reason["code"] for reason in plan["reasons"]}
        _assert_read_only(stack, before)
    finally:
        stack.close()


def test_json_reasons_are_complete_and_machine_readable(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}],
                  mail="external")
    try:
        rc, plan, done = run(stack)
        assert done.returncode == rc
        assert plan["schema_version"] == 1
        assert plan["exit_code"] == rc
        for reason in plan["reasons"]:
            assert {"code", "message", "fix", "severity"} <= set(reason)
        assert isinstance(plan["protected"]["add"], list)
        assert isinstance(plan["writers"], list)
    finally:
        stack.close()


def test_git_project_is_optional_and_the_flag_keeps_it(tmp_path):
    repository = tmp_path / "git-project"
    repository.mkdir()
    subprocess.run(["git", "-C", str(repository), "init", "-q"], check=True)
    stack = Stack(tmp_path, projects=[{"slug": "repo", "agents": [("Alpha", False)]}],
                  project_key=str(repository))
    try:
        before = _snapshot(stack)
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (0, "ready"), plan["reasons"]
        assert str(repository) in plan["protected"]["drop"]
        entry = next(item for item in plan["protected"]["current"]
                     if item["path"] == str(repository))
        assert entry["git"] is True
        rc, kept, _ = run(stack, "--keep-legacy-project-protected")
        assert (rc, kept["result"]) == (0, "ready")
        assert str(repository) in kept["protected"]["keep"]
        assert str(repository) not in kept["protected"]["drop"]
        _assert_read_only(stack, before)
    finally:
        stack.close()


def test_fresh_endpoint_override_does_not_hide_installed_mail(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    try:
        before = _snapshot(stack)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            url = f"http://127.0.0.1:{probe.getsockname()[1]}/mcp"
            rc, plan, _ = run(stack, "--fresh-mcp-url", url)
        assert plan["mail"]["mcp_url"] == f"http://127.0.0.1:{stack.port}/mcp"
        assert plan["mail"]["reachable"] is True
        assert (rc, plan["result"]) == (0, "ready"), plan["reasons"]
        _assert_read_only(stack, before)
    finally:
        stack.close()


@pytest.mark.parametrize("installed_ledger", [False, True], ids=["fresh", "installed"])
def test_install_dry_run_prints_the_same_plan(tmp_path, installed_ledger):
    from test_install_preflight import (
        _env_for_a_complete_dry_run,
        _installed_env_sh,
        _run as run_installer,
        _write_command,
    )

    env = _env_for_a_complete_dry_run(tmp_path)
    env.pop("PYTHONPATH", None)
    home = Path(env["AGENTSTACK_HOME"])
    if installed_ledger:
        _install_protected_roots_reader(home)
        path = Path(env["AGENTSTACK_PROJECT_KEY"]).resolve()
        _installed_env_sh(env, "".join(
            f"export {name}={json.dumps(env[name])}\n"
            for name in ("AGENTSTACK_PROJECT_KEY", "AGENTSTACK_MCP_URL", "AGENTSTACK_LABEL_PREFIX")
        ))
        env["AGENTSTACK_SCOPE_SERVICE_MANAGER"] = "systemd"
        _write_command(tmp_path / "fake-bin", "systemctl", "#!/bin/sh\nexit 0\n")
        ledger = home / "protected-roots.json"
        ledger.write_text(json.dumps({
            "schema_version": 1, "state": "active",
            "roots": [{"path": str(path), "shared_id": None}],
        }))
        ledger.chmod(0o600)
    before = digest(home)
    result = run_installer(env, "--dry-run")
    assert result.returncode == 0, result.stderr
    marker = "Scope migration preflight (read-only):"
    assert marker in result.stdout
    plan = result.stdout.split(marker, 1)[1].partition("\n  exit:")[0]
    assert "scope-migration: ready" in plan, plan
    if installed_ledger:
        assert "protected folders: keep=1 add=0 drop=0" in plan, plan
    assert result.stdout.rstrip().splitlines()[-1].startswith("mail-plan:")
    assert digest(home) == before


def test_installed_settings_reader_leaves_no_bytecode(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    try:
        hooks = stack.home / "hooks"
        hooks.mkdir()
        shutil.copy(ROOT / "hooks/installed-env.py", hooks / "installed-env.py")
        before = _snapshot(stack)
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (0, "ready"), plan["reasons"]
        _assert_read_only(stack, before)
        assert not list(hooks.rglob("__pycache__"))
    finally:
        stack.close()


def test_explicit_keep_is_ready_when_mail_already_runs_this_build(tmp_path):
    head = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"],
                          capture_output=True, text=True, check=True).stdout.strip()
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}],
                  source_id=head)
    try:
        before = _snapshot(stack)
        rc, plan, _ = run(stack, mode="keep", explicit=True)
        assert (rc, plan["result"]) == (0, "ready"), plan["reasons"]
        assert plan["mail"]["switch_required"] is False
        assert plan["mail"]["candidate_source"] == head
        _assert_read_only(stack, before)
    finally:
        stack.close()


def test_running_mail_on_another_database_is_blocked(tmp_path):
    other = tmp_path / "other-db"
    other.mkdir()
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}],
                  deployment_db=other)
    try:
        before = _snapshot(stack)
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (2, "blocked")
        assert plan["mail"]["db_mismatch"] is True
        assert "MAIL_DB_MISMATCH" in {reason["code"] for reason in plan["reasons"]}
        _assert_read_only(stack, before)
    finally:
        stack.close()


def test_missing_extra_root_blocks_before_it_is_dropped(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}],
                  extras=str(tmp_path / "unmounted"))
    try:
        before = _snapshot(stack)
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (2, "blocked")
        assert "PROTECTION_SOURCE_MISSING" in {reason["code"] for reason in plan["reasons"]}
        _assert_read_only(stack, before)
    finally:
        stack.close()


@pytest.mark.parametrize("scope_mode", ["project", "instance"])
def test_invalid_protected_roots_ledger_blocks(tmp_path, scope_mode):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}],
                  scope_mode=scope_mode)
    try:
        ledger = stack.home / "protected-roots.json"
        ledger.write_text('{"schema_version":1,"state":"migrating","roots":[]}')
        ledger.chmod(0o600)
        before = _snapshot(stack)
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (2, "blocked")
        assert "PROTECTED_ROOTS_STATE_INVALID" in {reason["code"] for reason in plan["reasons"]}
        _assert_read_only(stack, before)
    finally:
        stack.close()


def test_live_wal_is_snapshotted_without_touching_sidecars(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}],
                  wal=True, keep_writer=True)
    try:
        stack.writer.execute("INSERT INTO agents VALUES (2, 1, 'Beta', 'fixture', 'fixture', NULL)")
        stack.writer.commit()
        wal = Path(str(stack.db) + "-wal")
        shm = Path(str(stack.db) + "-shm")
        assert wal.is_file() and shm.is_file()
        before = _snapshot(stack)
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (0, "ready"), plan["reasons"]
        assert plan["database"]["agent_count"] == 2
        _assert_read_only(stack, before)
        assert wal.is_file() and shm.is_file()
    finally:
        stack.close()


def test_closed_wal_database_gains_no_sidecars(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}],
                  wal=True)
    try:
        assert not Path(str(stack.db) + "-wal").exists()
        before = _snapshot(stack)
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (0, "ready"), plan["reasons"]
        assert plan["database"]["agent_count"] == 1
        _assert_read_only(stack, before)
        assert not Path(str(stack.db) + "-wal").exists()
        assert not Path(str(stack.db) + "-shm").exists()
    finally:
        stack.close()


def test_checkpoint_between_database_and_wal_copies_is_retried(tmp_path, monkeypatch):
    from bin.lib import scope_migrate, sqlite_snapshot

    home = tmp_path / "home"
    home.mkdir()
    database = tmp_path / "storage.sqlite3"
    writer = sqlite3.connect(database)
    try:
        # Leave the whole schema in the WAL: copying the main file before a
        # checkpoint and the WAL after it would produce an empty snapshot.
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.executescript(
            "CREATE TABLE projects(id INTEGER PRIMARY KEY, slug TEXT UNIQUE, human_key TEXT,"
            " created_at TEXT, archived_at TEXT);"
            "CREATE TABLE agents(id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT,"
            " program TEXT, model TEXT, retired_at TEXT);"
            "CREATE TABLE mail_instances(id INTEGER PRIMARY KEY, instance_id TEXT, created_at TEXT);"
        )
        writer.execute("INSERT INTO mail_instances VALUES (1, 'fixture-instance', NULL)")
        writer.execute("INSERT INTO projects VALUES (1, 'one', '/k/one', '2026-01-01', NULL)")
        writer.execute("INSERT INTO agents VALUES (1, 1, 'Alpha', 'fixture', 'fixture', NULL)")
        writer.commit()
        assert Path(str(database) + "-wal").stat().st_size > 0

        real_copy = sqlite_snapshot._copy_file
        checkpoints = []

        def copying(source, target):
            real_copy(source, target)
            if Path(source) == database and not checkpoints:
                writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                checkpoints.append(True)

        monkeypatch.setattr(sqlite_snapshot, "_copy_file", copying)
        report = scope_migrate.inspect_database(database, home, {})
    finally:
        writer.close()

    assert checkpoints == [True]
    assert report["state"] == "readable", report
    assert report["agent_count"] == 1, report
    assert report["projects"][0]["human_key"] == "/k/one"


def _stopped_old_schema_wal_database(tmp_path: Path, *, with_shm: bool) -> Path:
    """Create a stopped WAL database whose ``agents`` table lacks ``retired_at``."""
    live = tmp_path / "live"
    live.mkdir()
    live_db = live / "storage.sqlite3"
    writer = sqlite3.connect(live_db)
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.executescript(
            "CREATE TABLE projects(id INTEGER PRIMARY KEY, slug TEXT UNIQUE, human_key TEXT,"
            " created_at TEXT, archived_at TEXT);"
            "CREATE TABLE agents(id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT,"
            " program TEXT, model TEXT);"
            "CREATE TABLE mail_instances(id INTEGER PRIMARY KEY, instance_id TEXT, created_at TEXT);"
        )
        writer.execute("INSERT INTO mail_instances VALUES (1, 'fixture-instance', NULL)")
        writer.execute("INSERT INTO projects VALUES (1, 'one', '/k/one', '2026-01-01', NULL)")
        writer.execute("INSERT INTO agents VALUES (1, 1, 'Alpha', 'fixture', 'fixture')")
        writer.commit()
        live_wal = Path(str(live_db) + "-wal")
        assert live_wal.is_file() and live_wal.stat().st_size > 0
        stopped = tmp_path / "stopped"
        stopped.mkdir()
        database = stopped / "storage.sqlite3"
        shutil.copyfile(live_db, database)
        shutil.copyfile(live_wal, Path(str(database) + "-wal"))
        if with_shm:
            Path(str(database) + "-shm").write_bytes(b"sentinel-shm-bytes")
    finally:
        writer.close()
    return database


def test_stopped_old_schema_wal_only_propagates_without_retry_or_shm(tmp_path, monkeypatch):
    from bin.lib import scope_migrate, sqlite_snapshot

    database = _stopped_old_schema_wal_database(tmp_path, with_shm=False)
    wal = Path(str(database) + "-wal")
    shm = Path(str(database) + "-shm")
    assert wal.is_file() and not shm.exists()
    db_before = database.read_bytes()
    wal_before = wal.read_bytes()

    real_copy = sqlite_snapshot._copy_snapshot
    real_backup = sqlite_snapshot._read_with_backup
    copy_calls = []
    backup_calls = []

    def tracking_copy(source, target):
        copy_calls.append(Path(source))
        return real_copy(source, target)

    def tracking_backup(source, reader):
        backup_calls.append(Path(source))
        return real_backup(source, reader)

    monkeypatch.setattr(sqlite_snapshot, "_copy_snapshot", tracking_copy)
    monkeypatch.setattr(sqlite_snapshot, "_read_with_backup", tracking_backup)

    with pytest.raises(sqlite3.OperationalError, match="retired_at"):
        sqlite_snapshot.read_snapshot(
            database,
            lambda conn: conn.execute("SELECT retired_at FROM agents").fetchall(),
        )

    assert len(copy_calls) == 1
    assert backup_calls == []
    assert not shm.exists()
    assert database.read_bytes() == db_before
    assert wal.read_bytes() == wal_before

    copy_calls.clear()
    home = tmp_path / "home"
    home.mkdir()
    with pytest.raises(scope_migrate.PlanUnavailable) as exc_info:
        scope_migrate.inspect_database(database, home, {})

    assert isinstance(exc_info.value.__cause__, sqlite3.OperationalError)
    assert len(copy_calls) == 1
    assert backup_calls == []
    assert not shm.exists()
    assert database.read_bytes() == db_before
    assert wal.read_bytes() == wal_before


@pytest.mark.parametrize("case", ["old-schema", "corrupt"])
def test_stopped_wal_and_shm_are_untouched_on_schema_error_and_corruption(
        tmp_path, monkeypatch, case):
    from bin.lib import sqlite_snapshot

    if case == "old-schema":
        database = _stopped_old_schema_wal_database(tmp_path, with_shm=True)
    else:
        stopped = tmp_path / "stopped"
        stopped.mkdir()
        database = stopped / "storage.sqlite3"
        database.write_bytes(b"not a sqlite database")
        Path(str(database) + "-wal").write_bytes(b"sentinel-wal-bytes")
        Path(str(database) + "-shm").write_bytes(b"sentinel-shm-bytes")

    wal = Path(str(database) + "-wal")
    shm = Path(str(database) + "-shm")
    db_before = database.read_bytes()
    wal_before = wal.read_bytes()
    shm_before = shm.read_bytes()

    real_copy = sqlite_snapshot._copy_snapshot
    real_backup = sqlite_snapshot._read_with_backup
    copy_calls = []
    backup_calls = []

    def tracking_copy(source, target):
        copy_calls.append(Path(source))
        return real_copy(source, target)

    def tracking_backup(source, reader):
        backup_calls.append(Path(source))
        return real_backup(source, reader)

    monkeypatch.setattr(sqlite_snapshot, "_copy_snapshot", tracking_copy)
    monkeypatch.setattr(sqlite_snapshot, "_read_with_backup", tracking_backup)

    if case == "old-schema":
        with pytest.raises(sqlite3.OperationalError, match="retired_at"):
            sqlite_snapshot.read_snapshot(
                database,
                lambda conn: conn.execute("SELECT retired_at FROM agents").fetchall(),
            )
        assert len(copy_calls) == 1
    else:
        with pytest.raises(sqlite3.DatabaseError):
            sqlite_snapshot.read_snapshot(
                database,
                lambda conn: conn.execute("SELECT 1").fetchall(),
            )
        assert len(copy_calls) == sqlite_snapshot.COPY_ATTEMPTS

    assert backup_calls == []
    assert database.read_bytes() == db_before
    assert wal.read_bytes() == wal_before
    assert shm.read_bytes() == shm_before


def test_open_copy_and_read_snapshot_close_connections_on_corrupt_file(tmp_path, monkeypatch):
    from bin.lib import sqlite_snapshot

    corrupt = tmp_path / "storage.sqlite3"
    corrupt.write_bytes(b"not a sqlite database")

    counts = {"connect": 0, "close": 0}
    real_connect = sqlite3.connect

    class TrackingConnection(sqlite3.Connection):
        def close(self):
            counts["close"] += 1
            super().close()

    def tracking_connect(*args, **kwargs):
        counts["connect"] += 1
        kwargs.setdefault("factory", TrackingConnection)
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(sqlite_snapshot.sqlite3, "connect", tracking_connect)

    with pytest.raises(sqlite3.DatabaseError):
        sqlite_snapshot._open_copy(corrupt)
    assert counts == {"connect": 1, "close": 1}

    counts["connect"] = 0
    counts["close"] = 0
    with pytest.raises(sqlite3.DatabaseError):
        sqlite_snapshot.read_snapshot(corrupt, lambda conn: conn.execute("SELECT 1").fetchall())
    assert counts["connect"] == sqlite_snapshot.COPY_ATTEMPTS
    assert counts["close"] == counts["connect"]

    valid = tmp_path / "valid.sqlite3"
    with real_connect(valid) as connection:
        connection.execute("CREATE TABLE items(id INTEGER PRIMARY KEY)")

    class FailingQuickCheckConnection(TrackingConnection):
        def execute(self, sql, *args, **kwargs):
            if sql == "PRAGMA quick_check":
                return super().execute("SELECT 'corrupt'")
            return super().execute(sql, *args, **kwargs)

    counts["connect"] = 0
    counts["close"] = 0

    def quick_check_connect(*args, **kwargs):
        counts["connect"] += 1
        kwargs["factory"] = FailingQuickCheckConnection
        return real_connect(*args, **kwargs)

    monkeypatch.setattr(sqlite_snapshot.sqlite3, "connect", quick_check_connect)
    with pytest.raises(sqlite3.DatabaseError, match="inconsistent"):
        sqlite_snapshot._open_copy(valid)
    assert counts == {"connect": 1, "close": 1}


@pytest.mark.parametrize("races", [0, 1, 2, 3])
def test_checkpoint_race_retries_copy_then_falls_back_to_backup(tmp_path, monkeypatch, races):
    from bin.lib import scope_migrate, sqlite_snapshot

    home = tmp_path / "home"
    home.mkdir()
    database = tmp_path / "storage.sqlite3"
    writer = sqlite3.connect(database)
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.executescript(
            "CREATE TABLE projects(id INTEGER PRIMARY KEY, slug TEXT UNIQUE, human_key TEXT,"
            " created_at TEXT, archived_at TEXT);"
            "CREATE TABLE agents(id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT,"
            " program TEXT, model TEXT, retired_at TEXT);"
            "CREATE TABLE mail_instances(id INTEGER PRIMARY KEY, instance_id TEXT, created_at TEXT);"
        )
        writer.execute("INSERT INTO mail_instances VALUES (1, 'fixture-instance', NULL)")
        writer.execute("INSERT INTO projects VALUES (1, 'one', '/k/one', '2026-01-01', NULL)")
        writer.execute("INSERT INTO agents VALUES (1, 1, 'Alpha', 'fixture', 'fixture', NULL)")
        writer.commit()
        assert Path(str(database) + "-wal").stat().st_size > 0

        real_copy_file = sqlite_snapshot._copy_file
        real_copy_snapshot = sqlite_snapshot._copy_snapshot
        real_backup = sqlite_snapshot._read_with_backup
        injected = 0
        copy_calls = []
        backup_calls = []

        def tracking_copy_snapshot(source, target):
            copy_calls.append(Path(source))
            return real_copy_snapshot(source, target)

        def racing_copy_file(source, target):
            nonlocal injected
            real_copy_file(source, target)
            if Path(source) == database and injected < races:
                if injected % 2 == 0:
                    writer.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                else:
                    writer.execute(
                        "INSERT INTO agents VALUES (?, 1, ?, 'fixture', 'fixture', NULL)",
                        (injected + 10, f"Extra{injected}"),
                    )
                    writer.commit()
                injected += 1

        def tracking_backup(source, reader):
            backup_calls.append(Path(source))
            return real_backup(source, reader)

        monkeypatch.setattr(sqlite_snapshot, "_copy_snapshot", tracking_copy_snapshot)
        monkeypatch.setattr(sqlite_snapshot, "_copy_file", racing_copy_file)
        monkeypatch.setattr(sqlite_snapshot, "_read_with_backup", tracking_backup)

        report = scope_migrate.inspect_database(database, home, {})
    finally:
        writer.close()

    assert injected == races
    assert report["state"] == "readable", report
    assert report["projects"][0]["human_key"] == "/k/one"
    if races < sqlite_snapshot.COPY_ATTEMPTS:
        assert len(copy_calls) == races + 1
        assert backup_calls == []
    else:
        assert len(copy_calls) == sqlite_snapshot.COPY_ATTEMPTS
        assert len(backup_calls) == 1


def test_tmux_watcher_alone_is_a_writer(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}],
                  services=None,
                  sessions=[("mail-watcher", "python3", str(tmp_path))])
    try:
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (0, "ready"), plan["reasons"]
        watcher = [writer for writer in plan["writers"] if writer["id"] == "mail-watcher"]
        assert watcher and watcher[0]["kind"] == "tmux" and watcher[0]["state"] == "running"
    finally:
        stack.close()


def test_missing_tmux_is_unknown_for_an_installed_home(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    try:
        (stack.fake_bin / "tmux").unlink()
        for name in ("dirname", "git"):
            (stack.fake_bin / name).symlink_to(shutil.which(name))
        stack.add_tmux_socket()
        stack.hide_tmux = True
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (3, "unknown")
        assert any(reason["code"] == "WRITER_STATE_UNVERIFIED" and "tmux is not installed" in reason["message"]
                   for reason in plan["reasons"])
    finally:
        stack.close()


def test_tmux_without_a_server_is_unknown(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    try:
        stack.add_tmux_socket()
        stack.tmux_rc = 1
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (0, "ready"), plan["reasons"]
    finally:
        stack.close()


def test_watcher_pidfile_is_a_writer(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}],
                  services=None)
    try:
        lock = stack.home / "runtime/mail-watcher.lock"
        lock.mkdir(parents=True)
        (lock / "watcher.pid").write_text(f"{os.getpid()}\n")
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (0, "ready"), plan["reasons"]
        watcher = [writer for writer in plan["writers"] if writer["id"] == "mail-watcher"]
        assert watcher and watcher[0]["kind"] == "pidfile" and watcher[0]["state"] == "running"
    finally:
        stack.close()


def test_broken_bridge_and_persistent_records_are_unknown(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}],
                  persistent=[{"name": "Bot", "provider": "hermes"}])
    try:
        (stack.home / "integrations/codex_app/install-state.json").write_text("{broken")
        (stack.home / "runtime/persistent/Bot.json").write_text("{broken")
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (3, "unknown")
        messages = [reason["message"] for reason in plan["reasons"]
                    if reason["code"] == "WRITER_STATE_UNVERIFIED"]
        assert any("Codex App bridge" in message for message in messages)
        assert any("Persistent record" in message for message in messages)
    finally:
        stack.close()


def test_service_list_failure_is_unknown(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    try:
        stack.service_manager = "launchd"
        stack.launchctl_rc = 1
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (3, "unknown")
        assert "WRITER_STATE_UNVERIFIED" in {reason["code"] for reason in plan["reasons"]}
    finally:
        stack.close()


def test_systemd_list_failure_is_unknown(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}],
                  services="systemd")
    try:
        stack.service_manager = "systemd"
        stack.systemctl_rc = 1
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (3, "unknown")
        assert "WRITER_STATE_UNVERIFIED" in {reason["code"] for reason in plan["reasons"]}
    finally:
        stack.close()


def test_service_list_adds_a_writer_outside_unit_files(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    try:
        stack.service_manager = "launchd"
        stack.launchctl_output = "123\t0\t%s.extra-service" % PREFIX
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (0, "ready"), plan["reasons"]
        extra = [writer for writer in plan["writers"]
                 if writer["id"] == f"{PREFIX}.extra-service"]
        assert extra and extra[0]["state"] == "running"
    finally:
        stack.close()


def _mail_autostart_renderer():
    installer = (ROOT / "scripts/install.sh").read_text()
    functions = []
    for name in ("mail_autostart_environment", "render_mail_autostart_unit"):
        start = installer.index(f"\n{name}() {{")
        end = installer.index(f"\n}} # end {name}", start)
        functions.append(installer[start:end + 2])
    return functions


def _render_scope_service_units(stack, manager, bridge_label="org.agentstack.codex-app-bridge"):
    """Run only the product renderers, with manager doubles for the planner."""
    functions = _mail_autostart_renderer()
    bridge = stack.home / "integrations/codex_app"
    mail_label = f"{PREFIX}.mail"
    user_launchd = stack.user_home / "Library/LaunchAgents"
    user_systemd = stack.user_home / ".config/systemd/user"
    mail_kind = "launchd" if manager == "launchd" else "systemd-user"
    values = {
        "HOME": stack.user_home, "INSTALL_DIR": stack.home, "BIN_DIR": stack.home / "bin",
        "PYTHON_BIN": sys.executable, "PATH_VALUE": "/usr/bin:/bin", "DRY_RUN": "false",
        "NATIVE_MAIL_SERVICE_ROOT": stack.home / "mail-service", "MAIL_AUTOSTART_LABEL": mail_label,
    }
    (stack.home / "bin").mkdir()
    shutil.copy(ROOT / "bin/agentstack-mailctl", stack.home / "bin/agentstack-mailctl")
    command = "render_mail_autostart_unit " + mail_kind
    if manager == "launchd":
        (bridge / "launchd").mkdir()
        (bridge / "bin").mkdir()
        shutil.copy(ROOT / "scripts/run-codex-app-bridge.sh", bridge / "bin/run-bridge")
        template = "org.agentstack.codex-app-bridge.plist.template"
        shutil.copy(ROOT / "integrations/codex_app/launchd" / template, bridge / "launchd" / template)
        installer = (ROOT / "scripts/lib/codex-app-integration.sh").read_text()
        start = installer.index("\nrender_plist() {")
        end = installer.index("\n}\n\ninstall_plugin()", start)
        functions.append(installer[start:end + 2])
        values.update(PLIST_INSTALLED=user_launchd / f"{bridge_label}.plist", LABEL=bridge_label,
                      RUNNER=bridge / "bin/run-bridge", RUNTIME_DIR=bridge / "runtime")
        command += f"\nINSTALL_DIR={shlex.quote(str(bridge))}\nrender_plist"
    script = "\n".join(["set -eu", "plan() { :; }", *functions,
                        *(f"{key}={shlex.quote(str(value))}" for key, value in values.items()), command])
    subprocess.run(["/bin/bash", "-s"], input=script, text=True, check=True, timeout=10,
                   env={**os.environ, "HOME": str(stack.user_home), "PATH": f"{stack.fake_bin}:/usr/bin:/bin"})

    state_path = stack.home / "install-state.json"
    state = json.loads(state_path.read_text())
    pidfile = stack.home / "mail-service/runtime/agentstack-mail.pid"
    state["services"] = [{"kind": "nohup", "role": "ORRERY Mail", "pidfile": str(pidfile)}]
    stack.service_manager = manager
    details = {}
    if manager == "launchd":
        mail_path, bridge_path = [user_launchd / f"{label}.plist" for label in (mail_label, bridge_label)]
        state["services"].append({"kind": mail_kind, "role": "agent-mail-autostart",
                                  "label": mail_label, "path": str(mail_path)})
        bridge_job = {"label": bridge_label, "path": str(bridge_path)}
        (bridge / "install-state.json").write_text(json.dumps({
            "tool": "agentstack-codex-app", "install_dir": str(bridge), "runtime_dir": str(bridge / "runtime"),
            "launchd": {"enabled": True, **bridge_job}, "service": {"kind": "launchd", **bridge_job},
        }))
        with sqlite3.connect(stack.db) as connection:
            project_key = connection.execute(
                "SELECT human_key FROM projects ORDER BY id LIMIT 1").fetchone()[0]
        (bridge / "env.sh").write_text("".join(
            f"export {name}={shlex.quote(str(value))}\n" for name, value in {
                "AGENTSTACK_CODEX_APP_INSTALL_DIR": bridge,
                "AGENTSTACK_MCP_URL": f"http://127.0.0.1:{stack.port}/mcp",
                "AGENTSTACK_PROJECT_KEY": project_key,
                "AGENTSTACK_SIGNALS_DIR": stack.home / "mail/signals",
                "AGENTSTACK_CODEX_APP_DELIVERY_DB": bridge / "runtime/delivery.sqlite3",
                "AGENTSTACK_MAIL_HTTP_BEARER_MODE": "disabled",
            }.items()))
        (bridge / "env.sh").chmod(0o600)
        stack.launchctl_output = f"-\t0\t{mail_label}\n12021\t0\t{bridge_label}\n"
        for path, active in ((mail_path, "not running"), (bridge_path, "running")):
            args = plistlib.loads(path.read_bytes())["ProgramArguments"]
            details[path.stem] = (f"gui/{os.getuid()}/{path.stem} = {{\n\tpath = {path}\n\tstate = {active}\n"
                                  "\targuments = {\n\t\t" + "\n\t\t".join(args) + "\n\t}\n"
                                  + ("\tpid = 12021\n" if active == "running" else "") + "}\n")
    else:
        timer, service = [user_systemd / f"{mail_label}.{suffix}" for suffix in ("timer", "service")]
        state["services"].append({"kind": mail_kind, "role": "agent-mail-autostart",
                                  "unit": timer.name, "path": str(timer)})
        stack.systemctl_output = (f"{service.name} loaded inactive dead Mail controller\n"
                                  f"{timer.name} loaded active waiting Mail sweep\n")
        for path, active, enabled in ((timer, "active", "enabled"), (service, "inactive", "static")):
            details[path.name] = (f"Id={path.name}\nLoadState=loaded\nActiveState={active}\n"
                                  f"FragmentPath={path}\nDropInPaths=\nNeedDaemonReload=no\n"
                                  f"UnitFileState={enabled}\nTriggers={service.name if path == timer else ''}\n")
    state_path.write_text(json.dumps(state))
    return details, mail_label, bridge_label


def _scope_manager_double(stack, details):
    listed = stack.launchctl_output if stack.service_manager == "launchd" else stack.systemctl_output
    command = "launchctl" if stack.service_manager == "launchd" else "systemctl"
    path = stack.fake_bin / command
    path.write_text(
        f"#!{sys.executable}\nimport sys\nargs = sys.argv[1:]\n"
        f"details = {details!r}\n"
        f"if args == ['list'] or args[:2] == ['--user', 'list-units']:\n    print({listed!r}, end='')\n"
        "elif (len(args) == 2 and args[0] == 'print' and args[1].startswith('gui/')) "
        "or args[:2] == ['--user', 'show']:\n"
        "    value = details.get(args[-1].rsplit('/', 1)[-1])\n"
        "    if value is None: sys.exit(1)\n"
        "    print(value, end='')\n"
        "else:\n    print('Unexpected manager operation', args, file=sys.stderr)\n    sys.exit(98)\n")
    path.chmod(0o755)


@pytest.mark.parametrize("manager,bridge_label", [
    ("launchd", "org.agentstack.codex-app-bridge"),  # Independent of the core prefix.
    ("launchd", f"{PREFIX}.codex-app-bridge"),
    ("systemd", "org.agentstack.codex-app-bridge"),
])
def test_installer_writer_routes_are_counted_once_with_configuration(tmp_path, manager, bridge_label):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": []}], services=None)
    try:
        details, mail_label, bridge_label = _render_scope_service_units(stack, manager, bridge_label)
        _scope_manager_double(stack, details)
        before = _snapshot(stack)
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (0, "ready"), plan["reasons"]
        rows = {row["id"]: row for row in plan["writers"]}
        assert set(rows) == {"mail-server", "mail-autostart", "codex-app-bridge"}, rows
        assert rows["mail-server"]["state"] == "running"
        assert rows["mail-autostart"]["state"] == "configured"
        activation = rows["mail-autostart"]["supervision"]
        assert activation["status"] == "matched"
        assert "authority" not in rows["mail-autostart"]
        if manager == "launchd":
            assert [unit["name"] for unit in activation["units"]] == [mail_label]
            policy = activation["units"][0]["file_policy"]
            assert policy["start_interval_seconds"] == 300 and policy["keep_alive"] is False
            bridge = rows["codex-app-bridge"]
            assert bridge["state"] == "running" and bridge["kind"] == "launchd"
            assert "authority" not in bridge
            job, = bridge["supervision"]["units"]
            assert job["name"] == bridge_label and job["file_policy"]["keep_alive"] is True
        else:
            timer, service = activation["units"]
            assert timer["name"] == f"{mail_label}.timer" and timer["triggers"] == service["name"]
            assert timer["unit_file_state"] == "enabled"
            assert service["name"] == f"{mail_label}.service" and service["file_policy"]["type"] == "oneshot"
        _assert_read_only(stack, before)
    finally:
        stack.close()


@pytest.mark.parametrize("manager", ["launchd", "systemd"])
def test_existing_instance_accepts_a_mail_sweep_finishing_between_manager_reads(tmp_path, manager):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": []}], services=None, scope_mode="instance")
    try:
        details, mail_label, bridge_label = _render_scope_service_units(stack, manager)
        if manager == "launchd":
            stack.launchctl_output = stack.launchctl_output.replace(f"-\t0\t{mail_label}", f"12020\t0\t{mail_label}")
            details[bridge_label] = details[bridge_label].removesuffix("}\n") + (
                "\tresource coalition = {\n\t\tpath = unrelated\n\t\tpid = 1\n\t}\n}\n"
            )
        else:
            stack.systemctl_output = stack.systemctl_output.replace(
                "loaded inactive dead Mail controller", "loaded activating start Mail controller",
            )
        _scope_manager_double(stack, details)
        before = _snapshot(stack)
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (0, "ready"), plan["reasons"]
        assert plan["database"]["namespace_plan"] == "already-instance"
        rows = {row["id"]: row for row in plan["writers"]}
        activation = rows["mail-autostart"]
        assert activation["state"] == "configured"
        assert activation["supervision"]["status"] == "matched"
        job = activation["supervision"]["units"][-1]
        assert job["manager_state"] == ("loaded" if manager == "launchd" else "inactive")
        assert "authority" not in activation
        if manager == "launchd":
            assert rows["codex-app-bridge"]["supervision"]["units"][0]["pid"] == 12021
        _assert_read_only(stack, before)
    finally:
        stack.close()


@pytest.mark.parametrize("manager,defect", [
    ("launchd", "mail-arguments"), ("launchd", "bridge-path"), ("launchd", "missing-details"),
    ("systemd", "fragment"), ("systemd", "timer-target"), ("systemd", "drop-in"), ("systemd", "alternate-home"),
])
def test_installer_service_name_alone_does_not_bind_another_route(tmp_path, manager, defect):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": []}], services=None)
    try:
        details, mail_label, bridge_label = _render_scope_service_units(stack, manager)
        if defect == "mail-arguments":
            details[mail_label] = details[mail_label].replace(str(stack.home / "bin"), str(tmp_path / "other/bin"))
        elif defect == "bridge-path":
            details[bridge_label] = details[bridge_label].replace(
                str(stack.user_home / "Library/LaunchAgents"), str(tmp_path / "other"))
        elif defect == "missing-details":
            details.pop(bridge_label)
        elif defect == "fragment":
            details[f"{mail_label}.service"] = details[f"{mail_label}.service"].replace(
                str(stack.user_home / ".config/systemd/user"), str(tmp_path / "other"))
        elif defect == "timer-target":
            details[f"{mail_label}.timer"] = details[f"{mail_label}.timer"].replace(
                f"Triggers={mail_label}.service", "Triggers=other.service")
        elif defect == "alternate-home":
            unit = stack.user_home / f".config/systemd/user/{mail_label}.service"
            unit.write_text(unit.read_text() + f'Environment=AGENTSTACK_HOME="{tmp_path}/other"\n')
        else:
            details[f"{mail_label}.service"] = details[f"{mail_label}.service"].replace(
                "DropInPaths=\n", f"DropInPaths={tmp_path}/override.conf\n")
        _scope_manager_double(stack, details)
        before = _snapshot(stack)
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (3, "unknown"), plan["reasons"]
        identifier = "codex-app-bridge" if defect in {"bridge-path", "missing-details"} else "mail-autostart"
        row = next(row for row in plan["writers"] if row["id"] == identifier)
        assert row["supervision"]["status"] == "unverified" and "authority" not in row
        assert any(reason["code"] == "WRITER_STATE_UNVERIFIED" and identifier in reason["message"]
                   for reason in plan["reasons"])
        _assert_read_only(stack, before)
    finally:
        stack.close()


@pytest.mark.parametrize("recorded", ["launchd", "nohup"])
def test_writer_plan_keeps_a_second_bridge_control_path_visible(tmp_path, recorded):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": []}], services=None)
    try:
        details, _, label = _render_scope_service_units(stack, "launchd")
        _scope_manager_double(stack, details)
        pidfile = stack.home / "integrations/codex_app/runtime/bridge-supervisor.pid"
        pidfile.parent.mkdir()
        pidfile.write_text(f"{os.getpid()}\n")
        if recorded == "nohup":
            record = pidfile.parents[1] / "install-state.json"
            state = json.loads(record.read_text())
            state["launchd"]["enabled"] = False
            state["service"] = {"kind": "nohup", "pidfile": str(pidfile)}
            record.write_text(json.dumps(state))
        before = _snapshot(stack)
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (3, "unknown"), plan["reasons"]
        rows = {row["id"]: row for row in plan["writers"]}
        if recorded == "launchd":
            assert rows["codex-app-bridge-background"]["path"] == str(pidfile)
            conflict = "background receipt alongside launchd"
        else:
            assert rows[label]["state"] == "running"
            conflict = "loaded launchd job alongside nohup"
        assert "authority" not in rows["codex-app-bridge"]
        assert any(conflict in reason["message"] for reason in plan["reasons"])
        _assert_read_only(stack, before)
    finally:
        stack.close()


def test_writer_plan_does_not_fold_unrelated_systemd_service_and_timer(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": []}], services=None)
    try:
        details, _, _ = _render_scope_service_units(stack, "systemd")
        directory = stack.user_home / ".config/systemd/user"
        service, timer = [directory / f"{PREFIX}.other.{suffix}" for suffix in ("service", "timer")]
        service.write_text("[Service]\nType=simple\nRestart=always\n")
        timer.write_text(f"[Timer]\nUnit={service.name}\n")
        stack.systemctl_output += f"{service.name} loaded active running\n{timer.name} loaded active waiting\n"
        _scope_manager_double(stack, details)
        before = _snapshot(stack)
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (0, "ready"), plan["reasons"]
        rows = {row["id"]: row for row in plan["writers"]}
        assert rows[service.name]["state"] == "running"
        assert rows[timer.name]["state"] == "configured"
        _assert_read_only(stack, before)
    finally:
        stack.close()


def test_installed_cli_never_sources_env_sh(tmp_path):
    home = tmp_path / "home"
    (home / "bin/lib").mkdir(parents=True)
    (home / "hooks").mkdir()
    shutil.copy(ROOT / "bin/agentstack-scope-migrate", home / "bin/")
    for name in ("scope_migrate.py", "sqlite_snapshot.py", "protected_roots.py",
                 "instance_scope.py"):
        shutil.copy(ROOT / "bin/lib" / name, home / "bin/lib" / name)
    shutil.copy(ROOT / "packages/agentstack_mail/src/agentstack_mail/reservation_paths.py",
                home / "bin/lib/reservation_paths.py")
    shutil.copy(ROOT / "hooks/installed-env.py", home / "hooks/installed-env.py")
    marker = tmp_path / "pwned"
    (home / "env.sh").write_text(
        f'export AGENTSTACK_EXTRA_PROTECTED_ROOTS="$(touch {marker})"\n')
    fake_bin = tmp_path / "isolated-bin"
    fake_bin.mkdir()
    for tool in ("tmux", "launchctl", "systemctl"):
        stub = fake_bin / tool
        stub.write_text("#!/bin/sh\nexit 1\n")
        stub.chmod(0o700)
    env = {
        "HOME": str(tmp_path / "user"),
        "PATH": os.pathsep.join((str(fake_bin), "/usr/bin", "/bin")),
        "TMPDIR": str(tmp_path),
        "TMUX_TMPDIR": str(tmp_path / "tmux-tmp"),
        "AGENTSTACK_SCOPE_TMUX_ROOT": str(tmp_path / "tmux-tmp"),
        "AGENTSTACK_SCOPE_TMUX_ROOT_ONLY": "1",
        "AGENTSTACK_SCOPE_TOOL_DIRS": str(fake_bin),
    }
    done = subprocess.run(
        [str(home / "bin/agentstack-scope-migrate"), "plan", "--json"],
        env=env, capture_output=True, text=True, timeout=30)
    assert done.returncode == 2, done.stderr
    plan = json.loads(done.stdout)
    assert plan["result"] == "blocked"
    assert "PROTECTION_SETTINGS_INVALID" in {reason["code"] for reason in plan["reasons"]}
    assert not marker.exists()
    assert not list(home.rglob("__pycache__"))


@pytest.mark.parametrize("case", ["valid", "multiple-projects", "bad-aliases", "unknown-mode", "nontext-mode"])
def test_strict_instance_preflight_matches_mail_without_tmux(tmp_path, case):
    import asyncio

    from agentstack_mail.single_scope import ScopeError
    from test_scope_migrate_data import read_scope

    projects = [{"slug": "one"}]
    if case == "multiple-projects":
        projects.append({"slug": "two"})
    stack = Stack(tmp_path, projects=projects, services=None, scope_mode="instance")
    try:
        stack.add_tmux_socket()
        stack.tmux_rc = 1
        with sqlite3.connect(stack.db) as connection:
            if case == "bad-aliases":
                connection.execute("INSERT INTO namespace_metadata VALUES ('legacy_project_keys_json','[1]')")
            elif case == "unknown-mode":
                connection.execute("UPDATE namespace_metadata SET value='unrecognized' WHERE key='scope_mode'")
            elif case == "nontext-mode":
                connection.execute("UPDATE namespace_metadata SET value=x'00' WHERE key='scope_mode'")
        before = _snapshot(stack)
        rc, plan, _ = run(stack, "--for-cutover", mode="auto")
        if case == "valid":
            assert asyncio.run(read_scope(stack.db)).project.id == 1
            assert rc == 0 and plan["cutover"]["reason"] == "ALREADY_INSTANCE"
        else:
            with pytest.raises(ScopeError) as error:
                asyncio.run(read_scope(stack.db))
            assert error.value.code == "SCOPE_STATE_INVALID"
            assert rc == 2 and plan["cutover"]["reason"] == error.value.code
        _assert_read_only(stack, before)
    finally:
        stack.close()


def test_extra_empty_and_unset_are_distinct(tmp_path):
    empty = Stack(tmp_path / "empty", projects=[{"slug": "one", "agents": [("Alpha", False)]}],
                  extras="")
    unset = Stack(tmp_path / "unset", projects=[{"slug": "one", "agents": [("Alpha", False)]}],
                  extras=None)
    try:
        rc, plan, _ = run(empty)
        assert (rc, plan["result"]) == (0, "ready")
        assert plan["protected"]["extra_state"] == "present-empty"
        rc, text, _ = run(empty, json_output=False)
        assert "extra=present-empty" in text
        rc, plan, _ = run(unset)
        assert plan["protected"]["extra_state"] == "absent"
        rc, text, _ = run(unset, json_output=False)
        assert "extra=absent" in text
    finally:
        empty.close()
        unset.close()


def test_missing_project_key_blocks(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}],
                  project_key=str(tmp_path / "missing-vault"))
    try:
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (2, "blocked")
        assert "PROTECTION_SOURCE_MISSING" in {reason["code"] for reason in plan["reasons"]}
    finally:
        stack.close()


def test_project_key_file_blocks_as_not_a_directory(tmp_path):
    target = tmp_path / "not-a-folder"
    target.write_text("x")
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}],
                  project_key=str(target))
    try:
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (2, "blocked")
        issue = next(reason for reason in plan["reasons"]
                     if reason["code"] == "PROTECTION_SOURCE_MISSING")
        assert "not a directory" in issue["message"]
    finally:
        stack.close()


def test_empty_project_key_blocks(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}],
                  project_key="")
    try:
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (2, "blocked")
        assert "PROTECTION_PROJECT_KEY_MISSING" in {reason["code"] for reason in plan["reasons"]}
    finally:
        stack.close()


def test_missing_persistent_workdir_is_unknown(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}],
                  persistent=[{"name": "Bot", "provider": "hermes",
                               "cwd": str(tmp_path / "gone")}])
    try:
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (3, "unknown")
        issue = next(reason for reason in plan["reasons"]
                     if reason["code"] == "PROTECTION_SOURCE_MISSING")
        assert issue["severity"] == "unknown"
    finally:
        stack.close()


def test_dead_pid_with_live_endpoint_is_unknown(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    try:
        runner = next((stack.home / "mail-service/renders").glob("*/run-agentstack-mail.sh"))
        (stack.home / "mail-service/runtime/agentstack-mail.pid").write_text(
            f"999999\\n{runner}\\n")
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (3, "unknown")
        assert "MAIL_STATE_UNVERIFIED" in {reason["code"] for reason in plan["reasons"]}
    finally:
        stack.close()


def test_unknown_mail_build_is_unknown(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    try:
        next((stack.home / "mail-service/renders").glob("*/deployment.json")).unlink()
        (stack.home / "mail-service/runtime/agentstack-mail.pid").write_text(f"{os.getpid()}\\n")
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (3, "unknown")
        assert plan["mail"]["switch_required"] is None
        assert "MAIL_BUILD_UNKNOWN" in {reason["code"] for reason in plan["reasons"]}
    finally:
        stack.close()


@pytest.mark.parametrize("layout", ["checkout", "installed"])
def test_cli_uses_bundled_namespace_planner_and_ledger_helpers(tmp_path, layout):
    stack = Stack(tmp_path, projects=[
        {"slug": "one", "agents": [("Alpha", False)]},
        {"slug": "two", "agents": [("Alpha", False)]},
    ], ledger=[tmp_path / "extra"])
    try:
        state = json.loads((stack.home / "install-state.json").read_text())
        state["repo_root"] = str(tmp_path / "checkout-gone")
        (stack.home / "install-state.json").write_text(json.dumps(state))
        (stack.home / "hooks").mkdir()
        _install_protected_roots_reader(stack.home)
        shutil.copy(ROOT / "hooks/installed-env.py", stack.home / "hooks/installed-env.py")
        for name in ("scope_migrate.py", "sqlite_snapshot.py", "instance_scope.py"):
            shutil.copy(ROOT / "bin/lib" / name, stack.home / "bin/lib" / name)
        shutil.copy(ROOT / "bin/agentstack-scope-migrate", stack.home / "bin/")
        package = stack.home / "bin/lib/scope_namespace"
        package.mkdir()
        shutil.copy(ROOT / "bin/lib/scope_namespace/__init__.py", package / "__init__.py")
        for name in ("namespace_plan.py", "utils.py"):
            shutil.copy(ROOT / "packages/agentstack_mail/src/agentstack_mail" / name,
                        package / name)
        unrelated = tmp_path / "unrelated-python"
        unrelated.mkdir()
        (unrelated / "reservation_paths.py").write_text(
            'raise AssertionError("unrelated reservation_paths imported")\n')
        env = {
            **os.environ, "HOME": str(stack.user_home), "AGENTSTACK_HOME": str(stack.home),
            "AGENTSTACK_LABEL_PREFIX": PREFIX,
            "AGENTSTACK_PYTHON": sys.executable, "PATH": str(stack.fake_bin) + os.pathsep + os.environ["PATH"],
            "PYTHONPATH": str(unrelated),
            "FAKE_TMUX_ROWS": "", "FAKE_TMUX_RC": "0",
            "FAKE_LAUNCHCTL_RC": "0", "FAKE_LAUNCHCTL_OUTPUT": "",
            "AGENTSTACK_SCOPE_SERVICE_MANAGER": stack.service_manager,
            "TMUX_TMPDIR": str(stack.tmux_root),
            "AGENTSTACK_SCOPE_TMUX_ROOT": str(stack.tmux_root),
        "AGENTSTACK_SCOPE_TMUX_ROOT_ONLY": "1",
            "AGENTSTACK_SCOPE_TOOL_DIRS": str(stack.fake_bin),
        }
        cli = CLI if layout == "checkout" else stack.home / "bin/agentstack-scope-migrate"
        before = _snapshot(stack)
        done = subprocess.run(
            [str(cli), "plan", "--json", "--home", str(stack.home)],
            env=env, capture_output=True, text=True, timeout=30)
        plan = json.loads(done.stdout)
        assert done.returncode == 2, (plan["reasons"], done.stderr)
        codes = {reason["code"] for reason in plan["reasons"]}
        assert "AGENT_NAME_COLLISION" in codes
        assert "NAMESPACE_PLAN_UNAVAILABLE" not in codes
        assert plan["protected"]["ledger"] == [str(stack.extra.resolve())]
        _assert_read_only(stack, before)
    finally:
        stack.close()


def test_keep_explicit_is_ignored_when_the_mode_is_not_keep(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    try:
        rc, plan, _ = run(stack, mode="auto", explicit=True)
        assert (rc, plan["result"]) == (0, "ready"), plan["reasons"]
        assert plan["mail"]["mode"] == "auto"
        assert plan["mail"]["mode_explicit"] is False
    finally:
        stack.close()


def test_instance_scope_without_project_key_is_ready(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}],
                  project_key="", scope_mode="instance")
    try:
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (0, "ready"), plan["reasons"]
        assert plan["database"]["scope_mode"] == "instance"
        assert "PROTECTION_PROJECT_KEY_MISSING" not in {
            reason["code"] for reason in plan["reasons"]}
    finally:
        stack.close()


def test_settings_only_in_install_state_block_instead_of_dropping(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}],
                  project_key="", extras="")
    try:
        extra = tmp_path / "extra-root"
        extra.mkdir()
        state = json.loads((stack.home / "install-state.json").read_text())
        state["env"]["AGENTSTACK_PROJECT_KEY"] = str(stack.vault)
        state["env"]["AGENTSTACK_EXTRA_PROTECTED_ROOTS"] = str(extra)
        (stack.home / "install-state.json").write_text(json.dumps(state))
        env = stack.home / "env.sh"
        kept = [line for line in env.read_text().splitlines()
                if "AGENTSTACK_PROJECT_KEY" not in line
                and "AGENTSTACK_EXTRA_PROTECTED_ROOTS" not in line]
        env.write_text("\n".join(kept) + "\n")
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (2, "blocked")
        codes = {reason["code"] for reason in plan["reasons"]}
        assert "PROTECTION_SETTINGS_INCOMPLETE" in codes
        assert str(stack.vault) in plan["protected"]["keep"]
    finally:
        stack.close()


def test_conflicting_protection_records_keep_both_sources(tmp_path):
    shared = tmp_path / "extra-shared"
    stack = Stack(tmp_path, projects=[{"slug": "one"}],
                  extras=f"{tmp_path / 'extra'}:{shared}")
    try:
        other_vault = tmp_path / "other-vault"
        other_extra = tmp_path / "other-extra"
        legacy = tmp_path / "legacy"
        other_legacy = tmp_path / "other-legacy"
        for path in (other_vault, other_extra, legacy, other_legacy, shared):
            path.mkdir()
        subprocess.run(["git", "-C", str(other_vault), "init", "-q"], check=True)
        env = stack.home / "env.sh"
        with env.open("a") as file:
            file.write(f"export AGENTSTACK_PROTECTED_ROOTS={json.dumps(str(legacy))}\n")
        state_path = stack.home / "install-state.json"
        state = json.loads(state_path.read_text())
        state["env"].update(
            AGENTSTACK_PROJECT_KEY=str(other_vault),
            AGENTSTACK_EXTRA_PROTECTED_ROOTS=f"{other_extra}:{shared}",
            AGENTSTACK_PROTECTED_ROOTS=str(other_legacy),
        )
        state_path.write_text(json.dumps(state))
        before = _snapshot(stack)

        rc, plan, _ = run(stack)

        assert (rc, plan["result"]) == (2, "blocked")
        assert [reason["code"] for reason in plan["reasons"]] == [
            "PROTECTION_SETTINGS_CONFLICT"] * 3
        roots = plan["protected"]
        assert set(roots["keep"]) == {
            str(path) for path in (stack.vault, stack.extra, legacy, other_vault,
                                   other_extra, other_legacy, shared)
        }
        assert roots["drop"] == []
        sources = {entry["path"]: entry["sources"] for entry in roots["current"]}
        assert sources[str(stack.vault)] == ["project-key", "project-key:env.sh"]
        assert sources[str(other_vault)] == ["project-key", "project-key:install-state.json"]
        assert sources[str(shared)] == ["extra", "extra:env.sh", "extra:install-state.json"]
        _assert_read_only(stack, before)
    finally:
        stack.close()


@pytest.mark.parametrize("record", ["install-state-only", "conflict"])
def test_healthy_instance_reports_protection_discrepancy_without_stop(tmp_path, record):
    source = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    stack = Stack(tmp_path, projects=[{"slug": "one"}], scope_mode="instance", source_id=source)
    try:
        other_vault = tmp_path / "other-vault"
        other_vault.mkdir()
        state_path = stack.home / "install-state.json"
        state = json.loads(state_path.read_text())
        state["env"]["AGENTSTACK_PROJECT_KEY"] = str(other_vault)
        state_path.write_text(json.dumps(state))
        if record == "install-state-only":
            env = stack.home / "env.sh"
            env.write_text("".join(line for line in env.read_text().splitlines(keepends=True)
                                   if not line.startswith("export AGENTSTACK_PROJECT_KEY=")))
        before = _snapshot(stack)

        rc, plan, _ = run(stack, mode="keep", explicit=True)

        assert (rc, plan["result"]) == (0, "ready"), plan["reasons"]
        assert plan["database"]["namespace_plan"] == "already-instance"
        assert plan["mail"]["switch_required"] is False
        assert plan["reasons"] == []
        code = ("PROTECTION_SETTINGS_INCOMPLETE" if record == "install-state-only"
                else "PROTECTION_SETTINGS_CONFLICT")
        assert any(code in note and "AGENTSTACK_PROJECT_KEY" in note for note in plan["notes"])
        assert any("no migration is pending" in note for note in plan["notes"])
        expected = {str(other_vault)}
        if record == "conflict":
            expected.add(str(stack.vault))
        assert set(plan["protected"]["keep"]) == expected
        assert plan["writers"]  # Retain the observed inventory for consumers of the JSON plan.
        text_rc, output, _ = run(stack, mode="keep", explicit=True, json_output=False)
        assert text_rc == 0 and "observed writers:" in output and "writers to stop:" not in output
        _assert_read_only(stack, before)
    finally:
        stack.close()


def test_already_instance_keeps_missing_component_capability_in_notes(tmp_path):
    source = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    stack = Stack(tmp_path, projects=[{"slug": "one"}], scope_mode="instance", source_id=source)
    try:
        state_path = stack.home / "install-state.json"
        state = json.loads(state_path.read_text())
        # A fresh installation without a Cockpit has no cockpit record; the
        # cutover capability for it must not block a database already in scope.
        state["installed_capabilities"] = {
            "instance_origin_key_v1": True,
            "dashboard_instance_resume_v1": True,
        }
        state["components"] = {"dashboard": {"installed_capabilities": {
            "dashboard_instance_resume_v1": True}}}
        state_path.write_text(json.dumps(state))
        deployment_path = Path(state["agent_mail"]["deployment_metadata"])
        deployment = json.loads(deployment_path.read_text())
        deployment["installed_capabilities"] = {"instance_origin_key_v1": True}
        deployment_path.write_text(json.dumps(deployment))
        before = _snapshot(stack)

        rc, plan, _ = run(stack, "--for-cutover")

        assert (rc, plan["result"]) == (0, "ready"), plan["reasons"]
        assert plan["cutover"] == {
            "result": "not-needed", "reason": "ALREADY_INSTANCE", "exit_code": 0}
        assert plan["preflight_checks"]["result"] == "ready"
        assert plan["preflight_checks"]["issues"] == []
        assert any("CAPABILITY_MISSING_COCKPIT_CLEAN_ENV_V1" in note
                   for note in plan["notes"])
        assert "CAPABILITY_MISSING_COCKPIT_CLEAN_ENV_V1" not in {
            reason["code"] for reason in plan["reasons"]}
        _assert_read_only(stack, before)
    finally:
        stack.close()


def test_already_instance_keeps_runtime_preflight_findings_blocking(tmp_path, monkeypatch):
    from bin.lib import scope_migrate

    stack = Stack(tmp_path, projects=[{"slug": "one"}], scope_mode="instance")
    try:
        runner = stack.home / "mail-service/renders/old/run-agentstack-mail.sh"
        runner.parent.mkdir(parents=True, exist_ok=True)
        runner.write_text("#!/bin/sh\n")
        runner.chmod(0o755)
        monkeypatch.setattr(
            scope_migrate.checks, "legacy_mail_loops",
            lambda *args, **kwargs: {
                "verified": True,
                "loops": [{"pid": os.getpid() + 1, "path": str(runner)}],
            })

        plan = scope_migrate.build_plan(stack.home, mail_mode="keep")

        assert plan["result"] == "blocked", plan["reasons"]
        assert "PREFLIGHT_LEGACY_MAIL_LOOP" in {
            reason["code"] for reason in plan["reasons"]}
    finally:
        stack.close()


def test_bridge_directory_without_record_is_unknown(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
    try:
        (stack.home / "integrations/codex_app/install-state.json").unlink()
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (3, "unknown")
        assert "WRITER_STATE_UNVERIFIED" in {reason["code"] for reason in plan["reasons"]}
    finally:
        stack.close()


def _persistent_location_observation(tmp_path, case):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": []}], services=None)
    try:
        directory = stack.home / "runtime/persistent"
        directory.rmdir()
        if case == "file":
            directory.write_text("not a directory")
        elif case == "dangling":
            directory.symlink_to(tmp_path / "missing", target_is_directory=True)
        elif case == "loop":
            directory.symlink_to(directory, target_is_directory=True)
        elif case == "ancestor-dangling":
            parent = tmp_path / "runtime-parent"
            parent.symlink_to(tmp_path / "missing", target_is_directory=True)
            env = stack.home / "env.sh"
            env.write_text(env.read_text().replace(
                str(stack.home / "runtime"), str(parent / "nested/runtime")))
        elif case == "valid-link":
            target = tmp_path / "target"
            target.mkdir()
            directory.symlink_to(target, target_is_directory=True)
        elif case == "unreadable":
            directory.mkdir()
        before = _snapshot(stack)
        if case == "unreadable":
            directory.chmod(0)
        try:
            if case == "unreadable" and os.access(directory, os.R_OK):
                import pytest
                pytest.skip("current user can bypass directory permissions")
            rc, plan, _ = run(stack)
        finally:
            if case == "unreadable":
                directory.chmod(0o700)
        _assert_read_only(stack, before)
        if case in {"file", "dangling", "loop", "ancestor-dangling", "unreadable"}:
            assert (rc, plan["result"]) == (3, "unknown"), plan["reasons"]
            assert "WRITER_STATE_UNVERIFIED" in {r["code"] for r in plan["reasons"]}
        else:
            assert (rc, plan["result"]) == (0, "ready"), plan["reasons"]
    finally:
        stack.close()


def test_persistent_location_file(tmp_path):
    _persistent_location_observation(tmp_path, "file")


def test_persistent_location_dangling(tmp_path):
    _persistent_location_observation(tmp_path, "dangling")


def test_persistent_location_loop(tmp_path):
    _persistent_location_observation(tmp_path, "loop")


def test_persistent_location_ancestor_dangling(tmp_path):
    _persistent_location_observation(tmp_path, "ancestor-dangling")


def test_persistent_location_unreadable(tmp_path):
    _persistent_location_observation(tmp_path, "unreadable")


def test_persistent_location_absent(tmp_path):
    _persistent_location_observation(tmp_path, "absent")


def test_persistent_location_valid_link(tmp_path):
    _persistent_location_observation(tmp_path, "valid-link")
