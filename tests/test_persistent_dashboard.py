from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

import dashboard.server as server


def _write_profile(
    path: Path,
    *,
    name: str,
    project: str,
    interaction: object,
    agent_id: int = 1,
    provider: object = "claude",
    server_instance_id: str = "mail-instance-fixture",
    state_dir: str = "/state",
) -> None:
    connection = path.with_name(f"{path.stem}-connection.json")
    connection.write_text(
        json.dumps(
            {
                "kind": "orrery-mail-connection-v1",
                "expected_server_instance_id": server_instance_id,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    connection.chmod(0o600)
    path.write_text(
        json.dumps(
            {
                "kind": "orrery-persistent-agent-v1",
                "name": name,
                "agent_id": agent_id,
                "project_key": project,
                "connection": connection.name,
                "provider": provider,
                "parentless": True,
                "lifecycle": "persistent",
                "interaction": interaction,
                "state_dir": state_dir,
                "working_directory": "/project",
                "command": ["claude", "--channels", "telegram"],
            }
        )
        + "\n",
        encoding="utf-8",
    )
    path.chmod(0o600)


def test_profile_metadata_is_separate_and_invalid_or_legacy_rows_are_unknown(
    tmp_path: Path, monkeypatch
):
    database = tmp_path / "mail.sqlite3"
    with sqlite3.connect(database) as connection:
        connection.executescript(
            """
            CREATE TABLE mail_instances (
                id INTEGER PRIMARY KEY, instance_id TEXT NOT NULL
            );
            CREATE TABLE projects (id INTEGER PRIMARY KEY, human_key TEXT);
            CREATE TABLE agents (id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT);
            INSERT INTO mail_instances VALUES (1, 'mail-instance-fixture');
            INSERT INTO projects VALUES (1, '/project');
            INSERT INTO projects VALUES (2, '/other');
            INSERT INTO agents VALUES (1, 1, 'PersistentBot');
            INSERT INTO agents VALUES (2, 2, 'OtherBot');
            INSERT INTO agents VALUES (3, 1, 'BadProvider');
            INSERT INTO agents VALUES (4, 1, 'ForeignAuthority');
            INSERT INTO agents VALUES (5, 1, 'BadInteraction');
            INSERT INTO agents VALUES (6, 1, 'NullProvider');
            """
        )
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    _write_profile(
        profiles / "interactive.json",
        name="PersistentBot",
        project="/project",
        interaction="interactive",
    )
    _write_profile(
        profiles / "other-project.json",
        name="OtherBot",
        project="/other",
        interaction="headless",
    )
    unsafe = profiles / "unsafe.json"
    _write_profile(unsafe, name="UnsafeBot", project="/project", interaction="headless")
    unsafe.chmod(0o644)
    _write_profile(
        profiles / "bad-provider.json",
        name="BadProvider",
        project="/project",
        interaction="headless",
        agent_id=3,
        provider=[],
    )
    _write_profile(
        profiles / "wrong-id.json",
        name="PersistentBot",
        project="/project",
        interaction="headless",
        agent_id=999,
    )
    _write_profile(
        profiles / "foreign-authority.json",
        name="ForeignAuthority",
        project="/project",
        interaction="headless",
        agent_id=4,
        server_instance_id="another-mail-instance",
    )
    _write_profile(
        profiles / "bad-interaction.json",
        name="BadInteraction",
        project="/project",
        interaction={},
        agent_id=5,
    )
    _write_profile(
        profiles / "null-provider.json",
        name="NullProvider",
        project="/project",
        interaction="interactive",
        agent_id=6,
        provider=None,
    )
    monkeypatch.setattr(server, "DB_PATH", str(database))
    monkeypatch.setattr(server, "PERSISTENT_PROFILES_DIR", str(profiles))
    monkeypatch.setattr(server, "PROJECT_KEY", "/project")
    monkeypatch.setattr(server, "VAULT", "")

    assert server._persistent_profiles() == {
        "PersistentBot": {
            "profile_provider": "claude",
            "parentless": True,
            "lifecycle": "persistent",
            "interaction": "interactive",
        }
    }


def test_dashboard_row_keeps_tmux_surface_and_adds_profile_interaction(
    tmp_path: Path, monkeypatch
):
    database = tmp_path / "mail.sqlite3"
    with sqlite3.connect(database) as connection:
        connection.executescript(
            """
            CREATE TABLE projects (id INTEGER PRIMARY KEY, human_key TEXT);
            CREATE TABLE mail_instances (
                id INTEGER PRIMARY KEY, instance_id TEXT NOT NULL
            );
            CREATE TABLE agents (
                id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT, model TEXT,
                program TEXT, task_description TEXT, last_active_ts TEXT,
                inception_ts TEXT, retired_at TEXT
            );
            INSERT INTO projects VALUES (1, '/project');
            INSERT INTO mail_instances VALUES (1, 'mail-instance-fixture');
            INSERT INTO agents VALUES (
                1, 1, 'PersistentBot', 'claude-opus-5', 'claude-code', 'bot',
                datetime('now'), datetime('now'), NULL
            );
            INSERT INTO agents VALUES (
                2, 1, 'LegacyBot', 'claude-sonnet-5', 'claude-code', 'legacy',
                datetime('now'), datetime('now'), NULL
            );
            """
        )
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    _write_profile(
        profiles / "persistent.json",
        name="PersistentBot",
        project="/project",
        interaction="headless",
    )
    monkeypatch.setattr(server, "DB_PATH", str(database))
    monkeypatch.setattr(server, "PROJECT_KEY", "/project")
    monkeypatch.setattr(server, "VAULT", "")
    monkeypatch.setattr(server, "PERSISTENT_PROFILES_DIR", str(profiles))
    monkeypatch.setattr(server, "tmux_state", lambda: {})
    monkeypatch.setattr(server, "agentmail_state", lambda: ({}, {}))
    monkeypatch.setattr(server, "_codex_app_runtimes", lambda: {})
    monkeypatch.setattr(server, "_deliverables_index", lambda: {})
    monkeypatch.setattr(server, "_retired_names", lambda _key: set())
    monkeypatch.setattr(server, "_name_substitutions", lambda: {})
    monkeypatch.setattr(server, "_observe_activity", lambda *_args, **_kwargs: 0)
    monkeypatch.setattr(server, "_prune_observed", lambda _names: None)

    rows = {row["name"]: row for row in server.build_agents()}
    persistent = rows["PersistentBot"]
    assert persistent["surface"] == "tmux"
    assert persistent["provider"] == "anthropic"
    assert persistent["profile_provider"] == "claude"
    assert persistent["parentless"] is True
    assert persistent["lifecycle"] == "persistent"
    assert persistent["interaction"] == "headless"
    legacy = rows["LegacyBot"]
    assert legacy["surface"] == "tmux"
    assert legacy["profile_provider"] == ""
    assert legacy["parentless"] is None
    assert legacy["lifecycle"] == "unknown"
    assert legacy["interaction"] == "unknown"


def test_deck_marks_only_the_headless_interaction_exception() -> None:
    html = (Path(__file__).resolve().parents[1] / "dashboard" / "index.html").read_text(
        encoding="utf-8"
    )
    assert "a.interaction==='headless'" in html
    assert "BRIDGE · HEADLESS" in html
    assert "INTERACTIVE" not in html


@pytest.fixture(params=["project", "instance-canonical", "instance-legacy"])
def bridge_roster(request, tmp_path, monkeypatch):
    project = "/fixture/project"
    legacy_project = "/fixture/previous"
    instance_id = "mail-instance-fixture"
    database = tmp_path / "mail.sqlite3"
    scope = None
    with sqlite3.connect(database) as connection:
        connection.executescript(
            """
            CREATE TABLE projects (id INTEGER PRIMARY KEY, human_key TEXT);
            CREATE TABLE mail_instances (id INTEGER PRIMARY KEY, instance_id TEXT);
            CREATE TABLE agents (
                id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT, model TEXT,
                program TEXT, task_description TEXT, last_active_ts TEXT,
                inception_ts TEXT, retired_at TEXT
            );
            INSERT INTO agents VALUES
                (1, 1, 'BridgeBot', 'claude-opus-5', 'claude-code', '',
                 datetime('now'), datetime('now'), NULL),
                (2, 1, 'TerminalBot', 'claude-opus-5', 'claude-code', '',
                 datetime('now'), datetime('now'), NULL),
                (3, 1, 'PlainBot', 'claude-opus-5', 'claude-code', '',
                 datetime('now'), datetime('now'), NULL);
            """
        )
        connection.execute("INSERT INTO projects VALUES (1, ?)", (project,))
        connection.execute("INSERT INTO mail_instances VALUES (1, ?)", (instance_id,))
        if request.param != "project":
            connection.executescript(
                """
                CREATE TABLE namespace_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                INSERT INTO namespace_metadata VALUES ('scope_mode', 'instance');
                """
            )
            scope = server._SCOPE_API["InstanceScope"](project, frozenset({legacy_project}), instance_id)

    profiles = tmp_path / "profiles"
    profiles.mkdir()
    state = profiles / "state"
    state.mkdir(mode=0o700)
    _write_profile(
        profiles / "bridge.json",
        name="BridgeBot",
        project=legacy_project if request.param == "instance-legacy" else project,
        interaction="headless",
        state_dir="state",
    )
    _write_profile(
        profiles / "terminal.json", name="TerminalBot", project=project,
        interaction="interactive", agent_id=2, state_dir="state",
    )
    sessions = {
        name: dict(cmd="zsh", title="", pane_pid=pid, attached=False, created=1, activity=1)
        for pid, name in enumerate(("BridgeBot", "TerminalBot", "PlainBot"), 101)
    }
    tree = server._parse_process_tree(
        "101 1 zsh\n102 1 zsh\n103 1 zsh\n104 101 python3\n105 102 claude\n106 103 claude\n"
    )
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", scope)
    monkeypatch.setattr(server, "DB_PATH", str(database))
    monkeypatch.setattr(server, "PROJECT_KEY", project if scope is None else "")
    monkeypatch.setattr(server, "VAULT", "")
    monkeypatch.setattr(server, "PERSISTENT_PROFILES_DIR", str(profiles))
    monkeypatch.setattr(server, "tmux_state", lambda: sessions)
    monkeypatch.setattr(server, "_tmux", lambda *_args, **_kwargs: "")
    monkeypatch.setattr(server, "_process_tree_snapshot", lambda: tree)
    monkeypatch.setattr(server, "_agent_runtime", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(server, "_codex_app_runtimes", lambda: {})
    monkeypatch.setattr(server, "_deliverables_index", lambda: {})
    monkeypatch.setattr(server, "_name_substitutions", lambda: {})
    # Ordinary fixture panes have a verified binding. The bridge has no transcript.
    monkeypatch.setattr(
        server, "_instance_pane_binding",
        lambda row, *_args, **_kwargs: None if row["name"] == "BridgeBot" else {},
    )
    return state / "instance.lock", tree


def _assert_tmux_verdict(name, category, running, interaction):
    row = next(row for row in server.build_agents() if row["name"] == name)
    assert (row["category"], row["running"], row["interaction"]) == (category, running, interaction)
    if interaction == "headless" and server._INSTANCE_SCOPE is not None:
        assert row["observation"]["state"] == "unknown"
        assert "session_action_revision" not in row
    lookup = server.lookup_agent(name)
    assert (lookup["category"], lookup["running"]) == (category, running)


def test_headless_deck_and_lookup_follow_inherited_lock(bridge_roster):
    fcntl = pytest.importorskip("fcntl")
    lock_path, tree = bridge_roster
    with lock_path.open("wb") as lock:
        lock_path.chmod(0o600)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        holder = subprocess.Popen(
            [sys.executable, "-c", "import sys; sys.stdin.read()"],
            stdin=subprocess.PIPE,
            pass_fds=(lock.fileno(),),
        )
    try:
        assert holder.poll() is None
        _assert_tmux_verdict("BridgeBot", "agent", True, "headless")
        assert server.do_kill("BridgeBot", mode="tmux") == {
            "ok": False,
            "error": "agent 'BridgeBot' is running - refusing to kill",
            "category": "agent",
        }
        _assert_tmux_verdict("TerminalBot", "agent", True, "interactive")
        _assert_tmux_verdict("PlainBot", "agent", True, "unknown")
        tree[1][102].clear()
        tree[1][103].clear()
        _assert_tmux_verdict("TerminalBot", "finished", False, "interactive")
        _assert_tmux_verdict("PlainBot", "finished", False, "unknown")
    finally:
        holder.stdin.close()
        try:
            holder.wait(timeout=5)
        except subprocess.TimeoutExpired:
            holder.kill()
            holder.wait(timeout=5)
    assert lock_path.is_file()
    _assert_tmux_verdict("BridgeBot", "finished", False, "headless")
    with lock_path.open("rb") as reader:
        fcntl.flock(reader, fcntl.LOCK_SH | fcntl.LOCK_NB)
        _assert_tmux_verdict("BridgeBot", "finished", False, "headless")


@pytest.mark.parametrize("mode", [None, 0o644, 0o000], ids=["missing", "public", "unreadable"])
def test_headless_needs_a_held_private_lock(bridge_roster, mode):
    fcntl = pytest.importorskip("fcntl")
    lock_path, tree = bridge_roster
    # A provider under the same pane must not make a headless profile live.
    tree[0][104] = "claude"
    if mode is None:
        _assert_tmux_verdict("BridgeBot", "finished", False, "headless")
    else:
        with lock_path.open("wb") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            lock_path.chmod(mode)
            _assert_tmux_verdict("BridgeBot", "finished", False, "headless")
