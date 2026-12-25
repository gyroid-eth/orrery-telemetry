from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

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
    runtime_dir: str = "runtime",
) -> None:
    connection = path.with_name(f"{path.stem}-connection.json")
    connection.write_text(
        json.dumps(
            {
                "kind": "orrery-mail-connection-v1",
                "expected_server_instance_id": server_instance_id,
                "runtime_dir": runtime_dir,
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
        "PersistentBot": [{
            "profile_provider": "claude",
            "parentless": True,
            "lifecycle": "persistent",
            "interaction": "interactive",
        }]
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


@pytest.fixture(params=["project", "instance-canonical", "instance-legacy"])
def bridge_roster(request, tmp_path, monkeypatch):
    if os.name != "posix":
        pytest.skip("headless persistent wrappers use POSIX process observations")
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
        profiles / "BridgeBot.json",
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
    monkeypatch.setattr(server, "_process_tree_snapshot", lambda **_kwargs: tree)
    monkeypatch.setattr(server, "_agent_runtime", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(server, "_codex_app_runtimes", lambda: {})
    monkeypatch.setattr(server, "_deliverables_index", lambda: {})
    monkeypatch.setattr(server, "_name_substitutions", lambda: {})
    # Ordinary fixture panes have a verified binding. The bridge has no transcript.
    monkeypatch.setattr(
        server, "_instance_pane_binding",
        lambda row, *_args, **_kwargs: None if row["name"] == "BridgeBot" else {},
    )
    return profiles, tree


def _deck_row(name):
    return next(row for row in server.build_agents() if row["name"] == name)


def _assert_deck_verdict(name, category, running, interaction):
    row = _deck_row(name)
    assert (row["category"], row["running"], row["interaction"]) == (category, running, interaction)
    if interaction == "headless" and server._INSTANCE_SCOPE is not None:
        assert row["observation"]["state"] == "unknown"
        assert "session_action_revision" not in row
    if interaction != "headless":
        lookup = server.lookup_agent(name)
        assert (lookup["category"], lookup["running"]) == (category, running)


def _manifest_path(profiles, name="BridgeBot"):
    return profiles / "runtime" / "persistent" / f"{name}.json"


def _write_manifest(profiles, pid, *, profile_name="BridgeBot", manifest_path=None, **overrides):
    profile = profiles / f"{profile_name}.json"
    saved = json.loads(profile.read_text())
    manifest = manifest_path or _manifest_path(profiles, saved["name"])
    manifest.parent.mkdir(parents=True, exist_ok=True)
    value = {
        "kind": "orrery-persistent-runtime-v1",
        "pid": pid,
        "profile_path": str(profile),
        "name": saved["name"],
        "agent_id": saved["agent_id"],
        "project_key": saved["project_key"],
        "server_instance_id": "mail-instance-fixture",
        "interaction": "headless",
        "started_at": int(time.time()),
    }
    manifest.write_text(json.dumps({**value, **overrides}))
    manifest.chmod(0o600)


@contextmanager
def _bridge_process(profiles, *, launch_profile=None, launch_manifest=None, **manifest_overrides):
    manifest = launch_manifest or _manifest_path(profiles)
    profile = launch_profile or profiles / "BridgeBot.json"
    environment = dict(os.environ, AGENTSTACK_PERSISTENT_RUNTIME_MANIFEST=str(manifest),
                       AGENTSTACK_PERSISTENT_PROFILE=str(profile))
    # The wrapper's exec replaces its argv while preserving PID and environment.
    program = "import sys; print('ready', flush=True); sys.stdin.read()"
    wrapper = f"import os, sys; os.execv(sys.executable, [sys.executable, '-c', {program!r}])"
    bridge = subprocess.Popen([sys.executable, "-c", wrapper], env=environment,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:
        assert bridge.stdout.readline().strip() == "ready"
        manifest_overrides.setdefault("profile_path", str(profile))
        _write_manifest(profiles, bridge.pid, profile_name=profile.stem, manifest_path=manifest,
                        **manifest_overrides)
        yield bridge
    finally:
        try:
            bridge.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            bridge.kill()
            bridge.communicate(timeout=5)


@contextmanager
def _hold_launch_lock(path):
    fcntl = pytest.importorskip("fcntl")
    with path.open("wb") as lock:
        path.chmod(0o600)
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def test_headless_manifest_updates_display_and_leaves_terminal_lookup_alone(bridge_roster, monkeypatch):
    profiles, tree = bridge_roster
    sessions = {name: row for name, row in server.tmux_state().items() if name != "BridgeBot"}
    monkeypatch.setattr(server, "tmux_state", lambda: sessions)
    with _bridge_process(profiles):
        _assert_deck_verdict("BridgeBot", "agent", True, "headless")
        assert server.lookup_agent("BridgeBot")["category"] == "gone"
        _assert_deck_verdict("TerminalBot", "agent", True, "interactive")
        _assert_deck_verdict("PlainBot", "agent", True, "unknown")
        tree[1][102].clear()
        tree[1][103].clear()
        _assert_deck_verdict("TerminalBot", "finished", False, "interactive")
        _assert_deck_verdict("PlainBot", "finished", False, "unknown")
    assert _manifest_path(profiles).is_file()
    assert not server.lookup_agent("BridgeBot")["running"]
    assert not next(row for row in server.build_agents() if row["name"] == "BridgeBot")["running"]


def test_dashboard_does_not_open_the_launch_lock(bridge_roster, monkeypatch):
    profiles, _ = bridge_roster
    monkeypatch.setattr(server, "tmux_state", lambda: {})
    lock = profiles / "state" / "instance.lock"
    lock.touch(mode=0o600)
    opened = []
    original = os.open

    def observe(path, *args, **kwargs):
        if path == lock:
            opened.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(server.os, "open", observe)
    server.build_agents()
    server.lookup_agent("BridgeBot")
    assert opened == []


def test_symlinked_launch_lock_cannot_hide_live_bridge(bridge_roster, monkeypatch):
    profiles, _ = bridge_roster
    lock = profiles / "state" / "instance.lock"
    target = lock.with_name("target.lock")
    lock.symlink_to(target)
    monkeypatch.setattr(server, "tmux_state", lambda: {})
    monkeypatch.setattr(server, "_has_session", lambda _name: False)
    writes = []

    def tmux_write(args, **_kwargs):
        writes.append(args)
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(server, "_tmux_run", tmux_write)
    with _hold_launch_lock(target), _bridge_process(profiles):
        result = server.do_kill("BridgeBot", mode="tmux")
    assert not writes
    assert "is running" in result["error"]


def test_standalone_bridge_leaves_normal_jump_and_exit_refusals(bridge_roster, monkeypatch):
    from _exit_terminal import ExitTerminal

    profiles, tree = bridge_roster
    terminal = ExitTerminal(monkeypatch, server, "BridgeBot", editor="claude", pane_command="zsh")
    monkeypatch.setattr(server, "_tmux", lambda args: terminal.command(args).stdout)
    monkeypatch.setattr(server, "_pane_agent_process", lambda _pane: "")
    tree[1][101].clear()
    monkeypatch.setattr(server, "tmux_state", lambda: {})
    monkeypatch.setattr(server, "_has_session", lambda _name: False)
    monkeypatch.setattr(server, "_resume_capability", lambda *_args, **_kwargs: "no_history")
    monkeypatch.setattr(server, "do_resume", lambda *_args, **_kwargs: pytest.fail("unexpected resume"))
    effects = []
    monkeypatch.setattr(server, "_mcp_call", lambda *args, **kwargs: effects.append(args) or {"ok": True})
    with sqlite3.connect(server.DB_PATH) as connection:
        connection.execute("UPDATE agents SET last_active_ts='2000-01-01' WHERE name='BridgeBot'")
    no_history = server._resume_unavailable("no_history")
    baseline_exit = server.do_exit("BridgeBot")
    assert baseline_exit["ok"] is False
    with _bridge_process(profiles):
        results = [server.do_kill("BridgeBot", mode=mode) for mode in ("retire", "tmux", "both")]
        assert effects == []
        assert all(not result["ok"] and "is running" in result["error"] for result in results)
        assert results[0]["actions"] == results[2]["actions"] == ["retire-running"]
        _assert_deck_verdict("BridgeBot", "agent", True, "headless")
        assert _deck_row("BridgeBot")["terminal"] is False
        for open_terminal in (False, True, None):
            assert server.do_jump("BridgeBot", open_terminal=open_terminal) == no_history
        assert server.do_exit("BridgeBot") == baseline_exit
        assert not terminal.mutations


def test_verified_python_bridge_under_pane_is_live_and_protected(bridge_roster, monkeypatch):
    from _exit_terminal import ExitTerminal
    from test_dashboard_embed_resume import _panel_outcome

    profiles, tree = bridge_roster
    terminal = ExitTerminal(monkeypatch, server, "BridgeBot", editor="claude", pane_command="zsh")
    monkeypatch.setattr(server, "_tmux", lambda args: terminal.command(args).stdout)
    monkeypatch.setattr(server, "_pane_agent_process", lambda _pane: "")
    node = {"name": "BridgeBot", "program": "claude-code", "last_active": 1, "_mail_agent_id": 1}
    now_node = {"name": "PlainBot", "program": "claude-code", "last_active": int(time.time())}
    monkeypatch.setattr(server, "_raw_graph",
                        lambda **_kw: {"nodes": [node, now_node], "edges": [], "spawn": []})
    with _bridge_process(profiles) as bridge:
        tree[0][bridge.pid] = "python3"
        tree[1][101] = [bridge.pid]
        deck = _deck_row("BridgeBot")
        net = next(row for row in server.graph_payload(1, True)["nodes"] if row["name"] == "BridgeBot")
        assert server.do_exit("BridgeBot") == {
            "ok": False, "category": "finished",
            "error": "The agent has already exited. Close the remaining shell from its terminal.",
        }
        assert not terminal.mutations
        effects = _record_kill_effects(monkeypatch, has_session=True)
        results = [server.do_kill("BridgeBot", mode=mode) for mode in ("tmux", "both", "retire")]
        assert ((deck["category"], deck["running"]), (net["state"], net["running"]), effects) == (
            ("agent", True), ("run", True), [],
        )
        assert all(not result["ok"] and "is running" in result["error"] for result in results)
        assert "terminal" not in deck and "terminal" not in net
        assert "BridgeBot" in {row["name"] for row in server.graph_payload(1, False)["nodes"]}
        assert _panel_outcome(net)["calls"] == [["/api/jump", {"session": "BridgeBot", "open": False}],
                                                ["/api/exit", {"session": "BridgeBot"}]]


def test_profiles_sharing_a_state_dir_do_not_share_liveness(bridge_roster, monkeypatch):
    profiles, _ = bridge_roster
    _write_profile(profiles / "TerminalBot.json", name="TerminalBot", project="/fixture/project",
                   interaction="headless", agent_id=2, state_dir="state")
    (profiles / "terminal.json").unlink()
    monkeypatch.setattr(server, "tmux_state", lambda: {})
    with _bridge_process(profiles), _hold_launch_lock(profiles / "state" / "instance.lock"):
        # A stale manifest must also be harmless if its PID exceeds ps's input range.
        _write_manifest(profiles, 2**31 - 1, profile_name="TerminalBot")
        _assert_deck_verdict("BridgeBot", "agent", True, "headless")
        assert server.lookup_agent("TerminalBot")["running"] is False
        assert not next(row for row in server.build_agents() if row["name"] == "TerminalBot")["running"]


def test_verified_bridge_leaves_codex_app_dispatch_alone(bridge_roster, monkeypatch):
    profiles, _ = bridge_roster
    monkeypatch.setattr(server, "tmux_state", lambda: {})
    monkeypatch.setattr(server, "_has_session", lambda _name: False)
    with sqlite3.connect(server.DB_PATH) as connection:
        connection.execute("UPDATE agents SET program='codex-app' WHERE name='BridgeBot'")
    snapshot = {"agent_id": None, "agent_name": "BridgeBot", "program": "codex-app",
                "surface": "codex-app", "project_key": "/fixture/project", "state": "working",
                "model": "gpt-5.6-sol", "last_seen_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    monkeypatch.setattr(server, "_codex_app_runtimes", lambda: {"BridgeBot": snapshot})
    opened = []
    monkeypatch.setattr(server, "_open_codex_app",
                        lambda name: opened.append(name) or {"ok": True, "action": "opened"})
    with _bridge_process(profiles):
        row = _deck_row("BridgeBot")
        assert (row["surface"], row["category"], row["running"]) == ("codex-app", "agent", True)
        assert "terminal" not in row
        assert server.do_jump("BridgeBot", open_terminal=False) == {
            "ok": True, "action": "already_running", "terminal": "codex-app",
        }
        assert server.do_jump("BridgeBot", open_terminal=True) == {"ok": True, "action": "opened"}
        assert opened == ["BridgeBot"]
        assert server.do_exit("BridgeBot") == {"ok": False, "error": "tmux session 'BridgeBot' not found"}


@pytest.mark.parametrize("codex_agent_id", [None, "subagent-01"])
def test_codex_app_snapshot_matching_uses_program_name_and_project(bridge_roster, monkeypatch, codex_agent_id):
    monkeypatch.setattr(server, "tmux_state", lambda: {})
    with sqlite3.connect(server.DB_PATH) as connection:
        connection.execute("UPDATE agents SET program='codex-app' WHERE name='BridgeBot'")
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    base = {"agent_id": codex_agent_id, "agent_name": "BridgeBot", "program": "codex-app",
            "surface": "codex-app", "project_key": "/fixture/project", "state": "working",
            "model": "gpt-5.6-sol", "last_seen_at": now_iso}

    # Live root (None) and subagent (str) snapshots promote from gone in both lookup and roster.
    monkeypatch.setattr(server, "_codex_app_runtimes", lambda: {"BridgeBot": dict(base)})
    for row in (server.lookup_agent("BridgeBot"), _deck_row("BridgeBot")):
        assert (row["surface"], row["category"], row["running"]) == ("codex-app", "agent", True)

    # Absent snapshot (closed conversation) stays gone.
    monkeypatch.setattr(server, "_codex_app_runtimes", lambda: {})
    for row in (server.lookup_agent("BridgeBot"), _deck_row("BridgeBot")):
        assert (row["category"], row["running"]) == ("gone", False)

    # Dormant snapshot becomes finished.
    monkeypatch.setattr(server, "_codex_app_runtimes", lambda: {"BridgeBot": {**base, "state": "dormant"}})
    for row in (server.lookup_agent("BridgeBot"), _deck_row("BridgeBot")):
        assert (row["surface"], row["category"], row["running"]) == ("codex-app", "finished", False)

    if server._INSTANCE_SCOPE is not None:
        # Different project or wrong program/name must not match under instance scope.
        for bad in (
            {**base, "project_key": "/fixture/other"},
            {**base, "program": "claude-code"},
            {**base, "agent_name": "OtherBot"},
        ):
            monkeypatch.setattr(server, "_codex_app_runtimes", lambda b=bad: {"BridgeBot": b})
            for row in (server.lookup_agent("BridgeBot"), _deck_row("BridgeBot")):
                assert (row["category"], row["running"]) == ("gone", False)

        # A stopped same-name registration with a non-codex-app program must not match either.
        with sqlite3.connect(server.DB_PATH) as connection:
            connection.execute("UPDATE agents SET program='claude-code' WHERE name='BridgeBot'")
        monkeypatch.setattr(server, "_codex_app_runtimes", lambda: {"BridgeBot": dict(base)})
        for row in (server.lookup_agent("BridgeBot"), _deck_row("BridgeBot")):
            assert (row["category"], row["running"]) == ("gone", False)


def test_codex_app_uses_snapshot_last_seen_for_display_and_history_window(bridge_roster, monkeypatch):
    monkeypatch.setattr(server, "tmux_state", lambda: {})
    with sqlite3.connect(server.DB_PATH) as connection:
        # Simulate reconcile_bindings() bumping Mail's last_active_ts to Bridge startup time.
        connection.execute(
            "UPDATE agents SET program='codex-app', last_active_ts=datetime('now') WHERE name='BridgeBot'"
        )
    now_dt = datetime.now(timezone.utc)
    old_epoch = int(now_dt.timestamp()) - 150 * 86400
    old_iso = datetime.fromtimestamp(old_epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    old_snapshot = {
        "agent_id": None, "agent_name": "BridgeBot", "program": "codex-app",
        "surface": "codex-app", "project_key": "/fixture/project", "state": "dormant",
        "model": "gpt-5.6-sol", "last_seen_at": old_iso,
    }
    monkeypatch.setattr(server, "_codex_app_runtimes", lambda: {"BridgeBot": dict(old_snapshot)})

    # ① Full history shows the real old timestamp, not Bridge startup time.
    all_rows = {row["name"]: row for row in server.build_agents(history_days=None)}
    old_row = all_rows["BridgeBot"]
    assert (old_row["category"], old_row["running"]) == ("finished", False)
    assert old_row["last_active"] == old_epoch
    assert old_row["last_active_rel"] == "150d 前"

    # ② Outside the 30-day window it is omitted from the roster, yet lookup_agent still finds it.
    window_rows = {row["name"]: row for row in server.build_agents(history_days=30)}
    assert "BridgeBot" not in window_rows
    found = server.lookup_agent("BridgeBot")
    assert (found["category"], found["running"], found["last_active"]) == ("finished", False, old_epoch)

    # ③ Recently active conversations stay in the roster as live agents.
    recent_epoch = int(now_dt.timestamp()) - 60
    recent_iso = datetime.fromtimestamp(recent_epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    monkeypatch.setattr(
        server, "_codex_app_runtimes",
        lambda: {"BridgeBot": {**old_snapshot, "state": "working", "last_seen_at": recent_iso}},
    )
    live_row = {row["name"]: row for row in server.build_agents(history_days=30)}["BridgeBot"]
    assert (live_row["category"], live_row["running"], live_row["last_active"]) == ("agent", True, recent_epoch)


def test_verified_standalone_bridge_leaves_same_name_interactive_pane_actions_alone(bridge_roster, monkeypatch):
    from _exit_terminal import ExitTerminal

    profiles, tree = bridge_roster
    tree[0][104] = "claude"
    if server._INSTANCE_SCOPE is None:
        # In project scope the selected bridge and the normal pane may have separate Mail IDs.
        with sqlite3.connect(server.DB_PATH) as connection:
            connection.execute("INSERT INTO projects VALUES (2, '/fixture/other')")
            connection.execute("""
                INSERT INTO agents
                SELECT 4, 2, name, model, program, task_description,
                       datetime('now', '+1 minute'), inception_ts, retired_at
                FROM agents WHERE id = 1
                """)
        assert server.agentmail_state()[0]["BridgeBot"]["last_active"] > time.time()
    monkeypatch.setattr(server, "_instance_pane_binding", lambda *_args, **_kwargs: {})
    terminal = ExitTerminal(monkeypatch, server, "BridgeBot", editor="claude", pane_command="zsh")
    monkeypatch.setattr(server, "_tmux", lambda args: terminal.command(args).stdout)

    def outcome():
        row = _deck_row("BridgeBot")
        jump = server.do_jump("BridgeBot", open_terminal=False)
        exited = server.do_exit("BridgeBot")
        return (row["category"], row["running"], jump, exited)

    profile = profiles / "BridgeBot.json"
    inactive = profile.with_suffix(".disabled")
    profile.rename(inactive)
    baseline = outcome()
    assert baseline[:2] == ("agent", True)
    assert baseline[2]["action"] == "already_running" and baseline[3]["ok"] is True
    expected_keys = list(terminal.mutations)
    assert ("paste", "/exit") in expected_keys
    terminal.mutations.clear()
    inactive.rename(profile)
    with _bridge_process(profiles):
        assert outcome() == baseline
        assert terminal.mutations == expected_keys


@pytest.mark.parametrize("bridge_roster", ["project"], indirect=True)
@pytest.mark.parametrize("foreign_activity", [None, "+1 minute", "-1 minute"],
                         ids=["same-registration", "foreign-newer", "bridge-newer"])
def test_same_name_stopped_pane_uses_ordinary_actions(bridge_roster, monkeypatch, foreign_activity):
    from _exit_terminal import ExitTerminal
    from test_dashboard_embed_resume import _panel_outcome

    profiles, tree = bridge_roster
    tree[1][101].clear()
    if foreign_activity is not None:
        with sqlite3.connect(server.DB_PATH) as connection:
            connection.execute("INSERT INTO projects VALUES (2, '/fixture/other')")
            connection.execute("""
                INSERT INTO agents
                SELECT 10, 2, name, model, program, 'foreign agent',
                       datetime('now', ?), inception_ts, retired_at
                FROM agents WHERE id = 1
                """, (foreign_activity,))
        expected_task = "foreign agent" if foreign_activity == "+1 minute" else ""
        assert server._mail_agent_for("BridgeBot")["task"] == expected_task

    terminal = ExitTerminal(monkeypatch, server, "BridgeBot", editor="claude", pane_command="zsh")
    monkeypatch.setattr(server, "_tmux", lambda args: terminal.command(args).stdout)
    monkeypatch.setattr(server, "_pane_agent_process", lambda _pane: "")
    effects = _record_kill_effects(monkeypatch, has_session=True)
    kill_tmux = server._tmux_run

    def tmux_command(args, **kwargs):
        return kill_tmux(args, **kwargs) if args[0] == "kill-session" else terminal.command(args, **kwargs)

    monkeypatch.setattr(server, "_tmux_run", tmux_command)
    monkeypatch.setattr(server, "_resume_capability", lambda *_args, **_kwargs: "no_history")
    monkeypatch.setattr(server, "_resume_capability_for_row", lambda *_args, **_kwargs: "no_history")
    monkeypatch.setattr(server, "do_resume", lambda *_args, **_kwargs: pytest.fail("unexpected resume"))
    node = {"name": "BridgeBot", "program": "claude-code", "last_active": 1, "_mail_agent_id": 1}
    now_node = {"name": "PlainBot", "program": "claude-code", "last_active": int(time.time())}
    monkeypatch.setattr(server, "_raw_graph",
                        lambda **_kw: {"nodes": [node, now_node], "edges": [], "spawn": []})

    def outcome():
        deck = _deck_row("BridgeBot")
        net = next(row for row in server.graph_payload(1, True)["nodes"] if row["name"] == "BridgeBot")
        return {
            "deck": (deck["category"], deck["running"], "terminal" in deck),
            "network": (net["state"], net["running"], "terminal" in net),
            "network_recent": {row["name"] for row in server.graph_payload(1, False)["nodes"]},
            "panel": _panel_outcome(net),
            "jump": [server.do_jump("BridgeBot", open_terminal=value) for value in (False, True, None)],
            "exit": server.do_exit("BridgeBot"),
            "kill": server.do_kill("BridgeBot", mode="tmux"),
        }

    baseline = outcome()
    assert baseline["deck"] == baseline["network"] == ("finished", False, False)
    assert "BridgeBot" not in baseline["network_recent"]
    assert baseline["panel"] == {"calls": [], "posted": [], "toasts": [["RESUME UNAVAILABLE", "true:none", False]]}
    assert baseline["jump"] == [server._resume_unavailable("no_history")] * 3
    assert baseline["exit"]["ok"] is False
    assert baseline["kill"] == {
        "ok": True, "session": "BridgeBot", "mode": "tmux", "actions": ["tmux-killed"],
    }
    assert effects == ["kill-session"] and not terminal.mutations
    effects.clear()
    with _bridge_process(profiles):
        assert outcome() == baseline
        assert effects == ["kill-session"] and not terminal.mutations
        effects.clear()
        retired = server.do_kill("BridgeBot", mode="retire")
        assert not retired["ok"] and retired["actions"] == ["retire-running"]
        assert effects == []
        assert server.do_kill("BridgeBot") == {
            "ok": True, "session": "BridgeBot", "mode": "both",
            "actions": ["retire-running", "tmux-killed"],
        }
        assert effects == ["kill-session"]


def test_network_keeps_a_running_bridge_past_the_activity_cutoff(bridge_roster, monkeypatch):
    from dashboard import graph_data

    profiles, _ = bridge_roster
    monkeypatch.setattr(server, "tmux_state", lambda: {})
    with sqlite3.connect(server.DB_PATH) as connection:
        connection.executescript("""
            CREATE TABLE messages (
                id INTEGER PRIMARY KEY, project_id INTEGER, sender_id INTEGER, created_ts TEXT, importance TEXT
            );
            CREATE TABLE message_recipients (message_id INTEGER, agent_id INTEGER, kind TEXT);
            UPDATE agents SET last_active_ts='2000-01-01' WHERE name='BridgeBot';
            """)
    monkeypatch.setattr(graph_data, "DB_PATH", server.DB_PATH)
    monkeypatch.setattr(graph_data, "PROJECT_HUMAN_KEY", "/fixture/project")
    monkeypatch.setattr(graph_data, "_live_parents", lambda: {})
    monkeypatch.setattr(server, "_raw_graph", graph_data.build_graph)
    assert "BridgeBot" not in {row["name"] for row in server.graph_payload(1, False)["nodes"]}
    with _bridge_process(profiles):
        row = next(row for row in server.graph_payload(1, False)["nodes"] if row["name"] == "BridgeBot")
        assert (row["state"], row["running"]) == ("run", True)
        assert row["terminal"] is False
        assert "_mail_agent_id" not in row


def test_network_bridge_requires_matching_mail_id(bridge_roster, monkeypatch):
    profiles, _ = bridge_roster
    monkeypatch.setattr(server, "tmux_state", lambda: {})
    node = {"name": "BridgeBot", "program": "claude-code", "last_active": int(time.time())}
    monkeypatch.setattr(server, "_raw_graph", lambda **_kw: {"nodes": [node], "edges": [], "spawn": []})
    with _bridge_process(profiles):
        for mail_fields in ({}, {"_mail_agent_id": 4}):
            node.update(mail_fields)
            row, = server.graph_payload(1, True)["nodes"]
            assert (row["state"], row["running"]) == ("gone", False)
            assert "terminal" not in row


@pytest.mark.parametrize("old_manifest", ["dead-pid", "wrong-markers", "second-live-bridge"])
def test_multiple_manifests_are_ambiguous_only_after_verifying_processes(bridge_roster, monkeypatch, old_manifest):
    profiles, _ = bridge_roster
    monkeypatch.setattr(server, "tmux_state", lambda: {})
    effects = _record_kill_effects(monkeypatch, has_session=False)
    project = json.loads((profiles / "BridgeBot.json").read_text())["project_key"]
    old_profile = profiles / "BridgeBot-old.json"
    _write_profile(old_profile, name="BridgeBot", project=project, interaction="headless",
                   runtime_dir="old-runtime")
    old_path = profiles / "old-runtime" / "persistent" / "BridgeBot.json"
    node = {"name": "BridgeBot", "program": "claude-code", "last_active": int(time.time()), "_mail_agent_id": 1}
    monkeypatch.setattr(server, "_raw_graph", lambda **_kw: {"nodes": [node], "edges": [], "spawn": []})

    if old_manifest == "dead-pid":
        with _bridge_process(profiles, launch_profile=old_profile, launch_manifest=old_path):
            pass
    with _bridge_process(profiles) as current:
        if old_manifest == "second-live-bridge":
            with _bridge_process(profiles, launch_profile=old_profile, launch_manifest=old_path):
                assert not _deck_row("BridgeBot")["running"]
                net, = server.graph_payload(1, True)["nodes"]
                assert not net["running"]
                results = [server.do_kill("BridgeBot", mode=mode) for mode in ("retire", "both")]
                assert effects == []
                assert all(not result["ok"] and result["actions"] == ["retire-running"] for result in results)
            return
        if old_manifest == "wrong-markers":
            _write_manifest(profiles, current.pid, profile_name=old_profile.stem, manifest_path=old_path)
        deck = _deck_row("BridgeBot")
        net, = server.graph_payload(1, True)["nodes"]
        results = [server.do_kill("BridgeBot", mode=mode) for mode in ("tmux", "retire", "both")]
        assert ((deck["category"], deck["running"]), (net["state"], net["running"]), effects) == (
            ("agent", True), ("run", True), [],
        )
        assert deck["terminal"] is False and net["terminal"] is False
        assert all(not result["ok"] and "is running" in result["error"] for result in results)


def test_broken_connection_does_not_break_other_operations(bridge_roster):
    profiles, _ = bridge_roster
    profile = profiles / "BridgeBot.json"
    value = json.loads(profile.read_text())
    profile.write_text(json.dumps(dict(value, connection="~fixture-nosuchuser/connection.json")))
    assert server.lookup_agent("PlainBot")["running"] is True
    assert "is running" in server.do_kill("PlainBot", mode="tmux")["error"]


@pytest.mark.parametrize("environment", [True, False, None], ids=["match", "mismatch", "unreadable"])
def test_manifest_requires_matching_process_environment(bridge_roster, monkeypatch, environment):
    profiles, _ = bridge_roster
    monkeypatch.setattr(server, "tmux_state", lambda: {})
    # Simulate a platform that can or cannot read the process environment.
    monkeypatch.setattr(server.agent_process, "environment_matches", lambda *_args: environment, raising=False)
    with _bridge_process(profiles):
        assert _deck_row("BridgeBot")["running"] is (environment is True)


@pytest.mark.parametrize("overrides", [
    {"name": "TerminalBot"}, {"agent_id": 2}, {"profile_path": "/fixture/wrong.json"},
    {"server_instance_id": "different-instance"}, {"interaction": "interactive"},
])
def test_manifest_must_belong_to_the_profile(bridge_roster, monkeypatch, overrides):
    profiles, _ = bridge_roster
    monkeypatch.setattr(server, "tmux_state", lambda: {})
    with _bridge_process(profiles, **overrides), _hold_launch_lock(profiles / "state" / "instance.lock"):
        assert _deck_row("BridgeBot")["running"] is False


def _record_kill_effects(monkeypatch, *, has_session):
    effects = []
    monkeypatch.setattr(server, "_has_session", lambda _name: has_session)
    monkeypatch.setattr(server, "_mcp_call", lambda *args, **_kwargs: effects.append(args[0]) or {"ok": True})

    def tmux_write(args, **_kwargs):
        effects.append(args[0])
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(server, "_tmux_run", tmux_write)
    return effects


def test_kill_refuses_when_fresh_tree_is_unavailable_for_live_bridge(bridge_roster, monkeypatch):
    profiles, tree = bridge_roster
    effects = _record_kill_effects(monkeypatch, has_session=True)
    fresh_reads = []

    def process_tree(*, fresh=False):
        if fresh:
            fresh_reads.append(fresh)
            return None
        return tree

    monkeypatch.setattr(server, "_process_tree_snapshot", process_tree)
    with _bridge_process(profiles) as bridge:
        tree[0][bridge.pid] = "python3"
        tree[1][101] = [bridge.pid]
        assert _deck_row("BridgeBot")["running"] is True
        results = [server.do_kill("BridgeBot", mode=mode) for mode in ("tmux", "both")]
        assert effects == []
        for result in results:
            assert not result["ok"] and result["category"] == "finished"
            assert "process tree" in result["error"] and "refusing to kill" in result["error"]

    assert server.do_kill("BridgeBot", mode="both")["ok"] is True
    assert effects == ["retire_agent", "kill-session"]
    assert len(fresh_reads) == 2


@pytest.mark.parametrize("has_session", [True, False], ids=["pane", "standalone"])
def test_failed_process_observation_uses_ordinary_cleanup(bridge_roster, monkeypatch, has_session):
    profiles, _ = bridge_roster
    effect = _record_kill_effects(monkeypatch, has_session=has_session)
    if not has_session:
        monkeypatch.setattr(server, "tmux_state", lambda: {})
    original = subprocess.run

    def timed_out(command, **kwargs):
        if command[:2] == ["ps", "-axo"] and "stat=" in command[-1]:
            raise subprocess.TimeoutExpired(command, 3)
        return original(command, **kwargs)

    monkeypatch.setattr(server.subprocess, "run", timed_out)
    with _bridge_process(profiles):
        assert server.do_kill("BridgeBot", mode="both")["ok"] is True
        assert effect == (["retire_agent", "kill-session"] if has_session else ["retire_agent"])


def test_physical_profile_and_manifest_aliases_are_live(bridge_roster, monkeypatch):
    profiles, _ = bridge_roster
    alias = profiles / ".." / profiles.name
    monkeypatch.setattr(server, "tmux_state", lambda: {})
    effects = _record_kill_effects(monkeypatch, has_session=False)
    with _bridge_process(profiles, launch_profile=alias / "BridgeBot.json", launch_manifest=_manifest_path(alias)):
        result = server.do_kill("BridgeBot", mode="tmux")
        assert effects == []
        assert result["ok"] is False
        _assert_deck_verdict("BridgeBot", "agent", True, "headless")


def _copy_bridge_profile_last(profiles, monkeypatch):
    backup = profiles / "BridgeBot-backup.json"
    backup.write_bytes((profiles / "BridgeBot.json").read_bytes())
    backup.chmod(0o600)
    original = Path.glob

    def glob(path, pattern, **kwargs):
        entries = original(path, pattern, **kwargs)
        if path == profiles and pattern == "*.json":
            return iter(sorted(entries, key=lambda entry: entry == backup))
        return entries

    monkeypatch.setattr(Path, "glob", glob)


def test_profile_backup_does_not_hide_the_manifest_owner(bridge_roster, monkeypatch):
    profiles, _ = bridge_roster
    _copy_bridge_profile_last(profiles, monkeypatch)
    monkeypatch.setattr(server, "tmux_state", lambda: {})
    effects = _record_kill_effects(monkeypatch, has_session=False)
    with _bridge_process(profiles):
        result = server.do_kill("BridgeBot", mode="tmux")
        assert effects == []
        assert result["ok"] is False
        _assert_deck_verdict("BridgeBot", "agent", True, "headless")


@pytest.mark.parametrize("reason", ["absent", "unreadable", "different-profile"])
def test_unverified_manifest_uses_ordinary_cleanup(bridge_roster, monkeypatch, reason):
    profiles, _ = bridge_roster
    effects = _record_kill_effects(monkeypatch, has_session=True)
    overrides = {"profile_path": str(profiles / "Other.json")} if reason == "different-profile" else {}
    with _bridge_process(profiles, **overrides):
        if reason == "absent":
            _manifest_path(profiles).unlink()
        elif reason == "unreadable":
            _manifest_path(profiles).chmod(0o644)
        assert server.do_kill("BridgeBot", mode="both")["ok"] is True
        assert effects == ["retire_agent", "kill-session"]


def test_unrelated_process_arguments_do_not_prevent_cleanup(bridge_roster, monkeypatch):
    profiles, _ = bridge_roster
    with _bridge_process(profiles):
        pass
    effects = _record_kill_effects(monkeypatch, has_session=True)
    command = [sys.executable, "-c", "import sys; print('ready', flush=True); sys.stdin.read()",
               "/tmp/agentstack-persistent", "run", "--profile", str(profiles / "BridgeBot.json")]
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as process:
        try:
            assert process.stdout.readline().strip() == "ready"
            assert server.do_kill("BridgeBot", mode="both")["ok"] is True
            assert effects == ["retire_agent", "kill-session"]
        finally:
            process.communicate(timeout=5)
