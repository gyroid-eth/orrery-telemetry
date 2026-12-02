"""Read-only preflight for the project -> instance scope migration (PR5a)."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import subprocess
import sys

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
        script.write_text("#!/bin/sh\n[ \"$1\" = list-panes ] || exit 1\n"
                          "printf '%s\\n' \"$FAKE_TMUX_ROWS\"\n"
                          "exit \"${FAKE_TMUX_RC:-0}\"\n")
        script.chmod(0o755)
        for name, variable in (("launchctl", "LAUNCHCTL"), ("systemctl", "SYSTEMCTL")):
            command = bin_dir / name
            command.write_text(
                f"#!/bin/sh\nprintf '%s\\n' \"$FAKE_{variable}_OUTPUT\"\n"
                f"exit \"${{FAKE_{variable}_RC:-0}}\"\n")
            command.chmod(0o755)
        self.fake_bin = bin_dir
        self.tmux_rows = "\n".join(
            f"{name}\t{command}\t{cwd}" for name, command, cwd in sessions)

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


def run(stack: Stack, *args, mode=None, explicit=False, json_output=True):
    env = {
        **os.environ,
        "HOME": str(stack.user_home),
        "AGENTSTACK_HOME": str(stack.home),
        "AGENTSTACK_PYTHON": sys.executable,
        "AGENTSTACK_LABEL_PREFIX": PREFIX,
    }
    env.pop("AGENTSTACK_MAIL_UPDATE", None)
    if stack.hide_tmux:
        env["PATH"] = str(stack.fake_bin)
    elif getattr(stack, "fake_bin", None):
        env["PATH"] = str(stack.fake_bin) + os.pathsep + env["PATH"]
        env["FAKE_TMUX_ROWS"] = stack.tmux_rows
        env["FAKE_TMUX_RC"] = str(stack.tmux_rc)
        env["AGENTSTACK_SCOPE_SERVICE_MANAGER"] = stack.service_manager
        env["FAKE_LAUNCHCTL_RC"] = str(stack.launchctl_rc)
        env["FAKE_LAUNCHCTL_OUTPUT"] = stack.launchctl_output
        env["FAKE_SYSTEMCTL_RC"] = str(stack.systemctl_rc)
        env["FAKE_SYSTEMCTL_OUTPUT"] = stack.systemctl_output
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
    return done.returncode, json.loads(done.stdout), done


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
        rc, plan, _ = run(stack)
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


def test_invalid_protected_roots_ledger_blocks(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Alpha", False)]}])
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
        stack.tmux_rc = 1
        rc, plan, _ = run(stack)
        assert (rc, plan["result"]) == (3, "unknown")
        assert "WRITER_STATE_UNVERIFIED" in {reason["code"] for reason in plan["reasons"]}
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


def test_installed_cli_never_sources_env_sh(tmp_path):
    home = tmp_path / "home"
    (home / "bin/lib").mkdir(parents=True)
    (home / "hooks").mkdir()
    shutil.copy(ROOT / "bin/agentstack-scope-migrate", home / "bin/")
    for name in ("scope_migrate.py", "protected_roots.py", "instance_scope.py"):
        shutil.copy(ROOT / "bin/lib" / name, home / "bin/lib" / name)
    shutil.copy(ROOT / "packages/agentstack_mail/src/agentstack_mail/reservation_paths.py",
                home / "bin/lib/reservation_paths.py")
    shutil.copy(ROOT / "hooks/installed-env.py", home / "hooks/installed-env.py")
    marker = tmp_path / "pwned"
    (home / "env.sh").write_text(
        f'export AGENTSTACK_EXTRA_PROTECTED_ROOTS="$(touch {marker})"\n')
    env = {**os.environ, "HOME": str(tmp_path / "user")}
    env.pop("AGENTSTACK_HOME", None)
    env.pop("AGENTSTACK_PYTHON", None)
    done = subprocess.run(
        [str(home / "bin/agentstack-scope-migrate"), "plan", "--json"],
        env=env, capture_output=True, text=True, timeout=30)
    assert done.returncode == 2, done.stderr
    plan = json.loads(done.stdout)
    assert plan["result"] == "blocked"
    assert "PROTECTION_SETTINGS_INVALID" in {reason["code"] for reason in plan["reasons"]}
    assert not marker.exists()
    assert not list(home.rglob("__pycache__"))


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
        for name in ("scope_migrate.py", "instance_scope.py"):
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
