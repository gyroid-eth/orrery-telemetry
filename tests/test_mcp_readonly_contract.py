"""MCP projections against the real Dashboard builder and HTTP handler.

Registration data, runtime paths and process observations are isolated fixtures.
No production Mail, tmux, credentials or provider transcripts are consulted.
"""
from __future__ import annotations

import contextlib
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
import sys
import threading
from urllib.error import HTTPError
from urllib.request import urlopen

import pytest
from dashboard import server
from test_dashboard_claude_history_binding import binding as claude_receipt  # noqa: F401
from test_dsh_history_binding import binding as dsh_receipt  # noqa: F401
from test_hermes_history_binding import binding as hermes_receipt  # noqa: F401

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "integrations/chatgpt_mcp/src"))
from orrery_chatgpt_mcp.model import Dashboard, SUPPORTED_APIS, ToolError, invoke, snapshot

PROJECT = "/fixture/selected"
INSTANCE = "c0ffee00-1234-4567-89ab-123456789abc"


def test_served_dashboard_generation_is_supported_by_both_readonly_modes():
    assert all({67, 68, 69, server.API_GENERATION} <= versions for versions in SUPPORTED_APIS.values())


@pytest.fixture
def isolated_roster(monkeypatch, tmp_path):
    database = tmp_path / "mail.sqlite3"
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    recent = now.strftime("%Y-%m-%d %H:%M:%S")
    old = (now - timedelta(days=40)).strftime("%Y-%m-%d %H:%M:%S")
    records = [
        (1, 1, "ScopedLive", recent, None), (2, 2, "ForeignLive", recent, None),
        (3, 1, "Finished", recent, None), (4, 1, "Gone", recent, None),
        (5, 1, "Retired", recent, recent), (6, 1, "TooOld", old, None),
        (7, 1, "Ambiguous", recent, None), (8, 2, "Ambiguous", recent, None),
        (9, 1, "RetiredButLive", recent, recent),
    ]
    with sqlite3.connect(database) as db:
        db.executescript("""
            CREATE TABLE projects (id INTEGER PRIMARY KEY, human_key TEXT);
            CREATE TABLE agents (
                id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT, model TEXT,
                program TEXT, task_description TEXT, inception_ts TEXT,
                last_active_ts TEXT, retired_at TEXT
            );
        """)
        db.executemany("INSERT INTO projects VALUES (?, ?)", [(1, PROJECT), (2, "/fixture/foreign")])
        db.executemany("INSERT INTO agents VALUES (?, ?, ?, 'fixture-model', 'codex-cli', "
                       "'private task', '2020-01-01 00:00:00', ?, ?)", records)
    sessions = {name: dict(cmd="codex", title="", activity=1, created=1, attached=False,
                          pane_pid=1, session_id="$1")
                for name in ("ScopedLive", "ForeignLive", "Finished", "Ambiguous", "Unregistered", "RetiredButLive")}
    monkeypatch.setattr(server, "DB_PATH", str(database))
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(server, "CODEX_LAUNCH_DIR", str(tmp_path / "codex-launches"))
    monkeypatch.setattr(server, "SESSION_INDEX_DIR", str(tmp_path / "session-index"))
    monkeypatch.setattr(server, "PROJECT_KEY", PROJECT)
    monkeypatch.setattr(server, "tmux_state", lambda: sessions)
    monkeypatch.setattr(server, "_display_tmux_state", lambda: server.tmux_state())
    for attr in ("_codex_app_runtimes", "_deliverables_index", "_name_substitutions", "_persistent_profiles"):
        monkeypatch.setattr(server, attr, lambda: {})
    monkeypatch.setattr(server, "_process_tree_snapshot", lambda: None)
    monkeypatch.setattr(server, "_tmux_row_state", lambda name, *_args:
                        ("codex-cli", "finished" if name == "Finished" else "agent", name != "Finished", None))
    monkeypatch.setattr(server, "_agent_runtime", lambda *a, **k: {})
    monkeypatch.setattr(server, "_native_context_runtime", lambda *a, **k: {})
    monkeypatch.setattr(server, "_resume_capability_for_row", lambda *a, **k: "unavailable")
    monkeypatch.setattr(server.harness_runtime, "metadata", lambda *a, **k: {})
    server._RETIRED_AT_CACHE.clear()
    server.invalidate_display_reuse()
    return database


@pytest.fixture
def instance_roster(isolated_roster, monkeypatch, tmp_path):
    path = tmp_path / "connections/local.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"scope_mode": "instance", "canonical_project_key": PROJECT,
                               "legacy_project_keys": ["/fixture/foreign"],
                               "expected_server_instance_id": INSTANCE}))
    with sqlite3.connect(isolated_roster) as db:
        db.executescript("""
            DELETE FROM agents WHERE project_id = 2;
            DELETE FROM projects WHERE id = 2;
            UPDATE projects SET id = 7 WHERE id = 1;
            UPDATE agents SET project_id = 7;
            CREATE TABLE mail_instances (id INTEGER PRIMARY KEY, instance_id TEXT);
            CREATE TABLE namespace_metadata (key TEXT PRIMARY KEY, value TEXT);
            INSERT INTO namespace_metadata VALUES ('scope_mode', 'instance');
            CREATE TABLE messages (id INTEGER PRIMARY KEY, project_id INTEGER, sender_id INTEGER,
                                   created_ts TEXT, importance TEXT, subject TEXT, body_md TEXT);
            CREATE TABLE message_recipients (message_id INTEGER, agent_id INTEGER, kind TEXT);
            INSERT INTO messages VALUES (1, 7, 1, datetime('now'), 'normal', 'Fixture subject', 'Fixture body');
            INSERT INTO message_recipients VALUES (1, 4, 'to');
        """)
        db.execute("INSERT INTO mail_instances VALUES (1, ?)", (INSTANCE,))
    monkeypatch.setattr(server, "PROJECT_KEY", "")
    monkeypatch.setattr(server, "VAULT", "")
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", server._read_instance_scope(tmp_path))
    return isolated_roster


@contextlib.contextmanager
def real_dashboard():
    with ThreadingHTTPServer(("127.0.0.1", 0), server.Handler) as http:
        thread = threading.Thread(target=http.serve_forever, daemon=True)
        thread.start()
        try:
            yield Dashboard(f"http://127.0.0.1:{http.server_port}")
        finally:
            http.shutdown()
            thread.join(5)


def test_mixed_projects_and_stopped_agents_from_real_dashboard(isolated_roster):
    with real_dashboard() as dashboard:
        raw = dashboard.read("/api/agents?days=30")
        assert raw["project_key"] == PROJECT
        assert raw["scope_mode"] == dashboard.read("/api/version")["scope_mode"] == "project"
        rows = {row["name"]: row for row in raw["agents"]}
        assert rows["ForeignLive"]["project_key"] == "/fixture/foreign"
        assert rows["Ambiguous"]["project_key"] is None
        assert rows["Unregistered"]["project_key"] is None
        assert "TooOld" not in rows
        projected = snapshot(dashboard, "legacy", project_key=PROJECT)
        expected = {"ScopedLive", "Finished", "Gone", "Retired", "RetiredButLive"}
        assert {row["name"] for row in projected.agents} == expected
        assert {row["category"] for row in projected.agents} == {"agent", "finished", "gone", "retired"}
        status = invoke("orrery_status", {}, dashboard, "legacy", project_key=PROJECT)
        assert status["observations"]["registered"] == len(expected)
        assert "ForeignLive" not in json.dumps(status)
        for name in expected:
            result = invoke("orrery_get_agent", {"name": name}, dashboard, "legacy", project_key=PROJECT)
            assert result["agent"]["name"] == name
        for name in ("ForeignLive", "Ambiguous", "Unregistered", "TooOld"):
            with pytest.raises(ToolError):
                invoke("orrery_get_agent", {"name": name}, dashboard, "legacy", project_key=PROJECT)
        with pytest.raises(ToolError):
            invoke("orrery_list_agents", {}, dashboard, "legacy", project_key="/fixture/foreign")


def test_instance_roster_and_chatgpt_reads_from_real_dashboard(instance_roster):
    with real_dashboard() as dashboard:
        version = dashboard.read("/api/version")
        assert version["scope_mode"] == "instance"
        assert version["mail_instance_id"] == INSTANCE
        for route in ("/api/agents?days=30", "/api/agents"):
            roster = dashboard.read(route)
            assert roster["scope_mode"] == "instance"
            assert roster["mail_instance_id"] == INSTANCE
            assert "project_key" not in roster
            rows = {row["name"]: row for row in roster["agents"]}
            assert rows["ScopedLive"]["mail_agent_id"] == 1
            assert rows["ScopedLive"]["observation"]["state"] == "unknown"
            assert rows["Gone"]["mail_agent_id"] == 4
            assert rows["Unregistered"]["mail_agent_id"] is None
            assert rows["Unregistered"]["observation"]["state"] == "unknown"
            assert rows["ForeignLive"]["mail_agent_id"] is None
        status = invoke("orrery_status", {}, dashboard, "legacy")
        assert status["scope"]["kind"] == "mail_instance"
        assert status["observations"]["registered"] == 6
        agents = invoke("orrery_list_agents", {}, dashboard, "legacy")["agents"]
        assert any(agent["name"] == "Unregistered" and agent["running"] is None for agent in agents)
        result = invoke("orrery_get_agent", {"mail_instance_id": INSTANCE, "mail_agent_id": 4}, dashboard, "legacy")
        assert result["agent"]["name"] == "Gone"
        retired = invoke("orrery_get_agent", {"mail_instance_id": INSTANCE, "mail_agent_id": 9}, dashboard, "legacy")["agent"]
        assert retired["name"] == "RetiredButLive" and retired["retired"]
        assert retired["running"] is None and retired["observation"]["state"] == "unknown"
        for agent_id in (2, 6):
            with pytest.raises(ToolError, match="unique registered identity"):
                invoke("orrery_get_agent", {"mail_instance_id": INSTANCE, "mail_agent_id": agent_id}, dashboard, "legacy")


def test_instance_pane_observation_requires_a_matching_launch(instance_roster, monkeypatch):
    sessions = server.tmux_state()
    sessions["ScopedLive"]["parent_agent"] = "FixtureParent"
    monkeypatch.setattr(server, "_roster_tmux_observations", lambda *_: (
        {}, {"ScopedLive": {"PARENT_AGENT": "PARENT_AGENT=FixtureParent"}},
    ))
    _codex_launch("ScopedLive", 1, sessions["ScopedLive"], monkeypatch)

    def agent():
        return next(row for row in server.build_agents() if row["name"] == "ScopedLive")

    row = agent()
    assert row["observation"]["state"] == "observed"
    assert row["parent_agent"] == "FixtureParent"
    sessions["ScopedLive"]["codex_launch_id"] = "cd" * 16
    row = agent()
    assert row["mail_agent_id"] == 1 and row["observation"]["state"] == "unknown"
    assert row["parent_agent"] is None


def _codex_launch(name, agent_id, session, monkeypatch):
    marker = "ab" * 16
    session["codex_launch_id"] = marker
    launch_dir = Path(server.CODEX_LAUNCH_DIR)
    launch_dir.mkdir()
    launch = launch_dir / f"{agent_id}.json"
    launch.write_text(json.dumps({"schema_version": 1, "provider": "codex", "program": "codex-cli",
                                  "agent_id": agent_id, "agent_name": name, "project_key": PROJECT,
                                  "launch_id": marker, "binding_conflicted": False}))
    launch.chmod(0o600)
    key = "AGENTSTACK_CODEX_LAUNCH_ID"
    monkeypatch.setattr(server, "_tmux", lambda args: f"{key}={marker}\n"
                        if args == ["show-environment", "-t", "=" + name, key] else "")


def _get_json(dashboard, route):
    with urlopen(f"http://{dashboard.host}:{dashboard.port}{route}", timeout=3) as response:
        return json.load(response)


def _live_instance(instance_roster, monkeypatch, tmp_path, request, program, receipt_fixture):
    project_key, resume_registration = server._project_key, server._resume_registration
    session = {**server.tmux_state()["ScopedLive"], "tmux_pid": 42}
    identity = {"agent_name": "ScopedLive", "agent_id": 1, "project_key": PROJECT}
    if receipt_fixture:
        receipt = request.getfixturevalue(receipt_fixture)
        identity = receipt.get("registration") or receipt.get("launch") or receipt["record"]
    elif program == "codex-cli":
        _codex_launch("ScopedLive", 1, session, monkeypatch)
    else:
        runtime = Path(server.RUNTIME_DIR)
        home, workspace = tmp_path / "agy-home", tmp_path / "workspace"
        sid = "12345678-1234-4321-8421-123456789abc"
        launch = server.agy_history.prepare(runtime, home, "ScopedLive", 1, PROJECT, workspace, "ScopedLive|$1|1|42")
        path = home / ".gemini/antigravity-cli/brain" / sid / ".system_generated/logs/transcript.jsonl"
        path.parent.mkdir(parents=True)
        path.write_text("{}\n")
        server.agy_history.record(runtime, "ScopedLive", launch, {
            "conversationId": sid, "transcriptPath": str(path), "workspacePaths": [str(workspace)],
        })

    name, agent_id, project = (identity[key] for key in ("agent_name", "agent_id", "project_key"))
    with sqlite3.connect(instance_roster) as db:
        db.execute("UPDATE projects SET human_key=?", (project,))
        db.execute("DELETE FROM agents WHERE id<>1")
        db.execute("UPDATE agents SET id=?, name=?, program=?", (agent_id, name, program))
    scope_path = tmp_path / "connections/local.json"
    scope_path.write_text(json.dumps({"scope_mode": "instance", "canonical_project_key": project,
                                     "expected_server_instance_id": INSTANCE}))
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", server._read_instance_scope(tmp_path))
    monkeypatch.setattr(server, "DB_PATH", str(instance_roster))
    monkeypatch.setattr(server, "_project_key", project_key)
    monkeypatch.setattr(server, "_resume_registration", resume_registration)
    monkeypatch.setattr(server, "tmux_state", lambda: {name: session})
    monkeypatch.setattr(server, "_tmux_row_state", lambda *_: (program, "agent", True, None))
    monkeypatch.setattr(server, "_card_screen_launches", lambda: {})
    return name, agent_id, session


@pytest.mark.parametrize("program,receipt_fixture", [
    ("claude-code", "claude_receipt"), ("codex-cli", None), ("antigravity", None),
    ("dsh", "dsh_receipt"), ("hermes", "hermes_receipt"),
])
def test_instance_live_roster_and_history_binding_agree_for_each_harness(
        instance_roster, monkeypatch, tmp_path, request, program, receipt_fixture):
    name, agent_id, session = _live_instance(instance_roster, monkeypatch, tmp_path, request, program, receipt_fixture)
    history_path = f"/api/agents/{name}/history-binding"

    with real_dashboard() as dashboard:
        row, = _get_json(dashboard, "/api/agents?scope=live")["agents"]
        history = _get_json(dashboard, history_path)["agent"]
        assert row["running"] is True and row["category"] == "agent"
        assert row["mail_agent_id"] == agent_id and row["observation"]["state"] == "observed"
        assert (history.get("mail_instance_id"), history.get("mail_agent_id")) == (INSTANCE, agent_id)
        assert history == {key: row.get(key) for key in server.HISTORY_BINDING_FIELDS}
        assert history["history_binding"] == ("unconfirmed" if program == "codex-cli" else "bound")
        ref = {"mail_instance_id": INSTANCE, "mail_agent_id": agent_id}
        assert invoke("orrery_get_agent", ref, dashboard, "legacy")["agent"]["running"] is True

        if program == "codex-cli":
            session["codex_launch_id"] = "cd" * 16
        else:
            session["created"] = max(session["created"], server._iso_to_epoch(history["history_receipt_ts"])) + 1
        server.invalidate_display_reuse()
        assert _get_json(dashboard, "/api/agents?scope=live")["agents"] == []
        with pytest.raises(HTTPError) as denied:
            _get_json(dashboard, history_path)
        assert denied.value.code == 404
        assert invoke("orrery_get_agent", ref, dashboard, "legacy")["agent"]["running"] is None


@pytest.mark.parametrize("roster_first", [False, True])
def test_file_grant_across_history_fallback(instance_roster, monkeypatch, tmp_path, request, roster_first):
    bridge = os.environ.get("ORRERY_DEMO_BRIDGE_ROOT")
    if not bridge:
        pytest.skip("paired cockpit required")
    monkeypatch.syspath_prepend(bridge)
    from PIL import Image
    from conversation_history import open_reader
    from conversation_preview import ReferenceStore, PreviewUnavailable

    name, _, _ = _live_instance(instance_roster, monkeypatch, tmp_path, request, "claude-code", "claude_receipt")
    receipt = request.getfixturevalue("claude_receipt")
    record = receipt["record"]
    image = tmp_path / "example.jpg"
    Image.new("RGB", (40, 40)).save(image)
    call = dict(type="tool_use", id="example-call", name="mcp__orrery-mail__show_files", input={"paths": [str(image)]})
    with receipt["transcript"].open("a") as stream:
        stream.write(json.dumps(dict(type="assistant", sessionId=record["session_id"], cwd=str(tmp_path),
                                     message=dict(role="assistant", content=[call]))) + "\n")
    with real_dashboard() as dashboard:
        def owner(roster):
            if roster:
                return _get_json(dashboard, "/api/agents?scope=live")["agents"][0]
            return _get_json(dashboard, f"/api/agents/{name}/history-binding")["agent"]

        original = owner(roster_first)
        store = ReferenceStore(workspace_roots=[str(tmp_path)])
        with open_reader(original) as reader:
            event = next(e for e in reader.read_page()["events"] if e["kind"] == "tool")
            store.decorate(original, reader, event)
        ref = event["references"][0]["id"]
        updated = receipt["path"].with_suffix(".tmp")
        updated.write_text(json.dumps(dict(record, ts="2026-11-04T17:00:00Z")))
        updated.replace(receipt["path"])
        current = owner(not roster_first)
        for mobile in (True, False):
            assert store.read(ref, current, mobile=mobile)["kind"] == "image"
            for field in ("mail_instance_id", "mail_agent_id", "history_session_id"):
                with pytest.raises(PreviewUnavailable, match="reference_expired"):
                    store.read(ref, dict(current, **{field: "other"}), mobile=mobile)


def test_instance_graph_and_mobile_mail_use_the_verified_project_id(instance_roster, monkeypatch, tmp_path):
    from dashboard import graph_data

    monkeypatch.setitem(sys.modules, "graph_data", graph_data)
    monkeypatch.setattr(graph_data, "DB_PATH", str(tmp_path / "unused-legacy-graph.sqlite3"))
    monkeypatch.setattr(graph_data, "PROJECT_HUMAN_KEY", "")
    monkeypatch.setattr(graph_data, "PROJECT_ID", 1)
    monkeypatch.setattr(graph_data, "_live_parents", lambda: {})
    monkeypatch.setattr(server, "_GRAPH_CACHE", {"ts": 0, "data": None, "mail": None})
    with real_dashboard() as dashboard:
        def get(route):
            return _get_json(dashboard, route)

        graph_route = "/api/graph?all=1"
        graph = get(graph_route)
        assert graph["nodes"] and graph["edges"][0]["target"] == "Gone"
        assert get(graph_route + "&spawn_only=1")["spawn_only"] is True
        metadata = get("/api/mobile-mail?window=all")
        page = get("/api/mobile-mail-page?window=all")
        event = metadata["events"][0]
        assert event == page["events"][0] and event["target"] == "Gone"
        detail = get(f"/api/mobile-message?window=all&event={event['key']}")
        assert detail["body"] == "Fixture body"
        assert get("/api/mobile-cache-page")["items"][0]["body"] == "Fixture body"

        with sqlite3.connect(instance_roster) as db:
            db.execute("UPDATE mail_instances SET instance_id = 'another-instance'")
        for route in (graph_route, graph_route + "&spawn_only=1", "/api/mobile-mail?window=all"):
            with pytest.raises(HTTPError) as denied:
                get(route)
            assert denied.value.code == 503
        with pytest.raises(sqlite3.OperationalError, match="instance scope mismatch"):
            server._raw_graph()


def test_instance_mixed_graph_promotes_one_verified_snapshot(instance_roster, monkeypatch):
    import os
    from dashboard import graph_data

    monkeypatch.setitem(sys.modules, "graph_data", graph_data)
    monkeypatch.setattr(graph_data, "_live_parents", lambda: {})
    statements = []
    open_verified = server._db

    def open_traced():
        con = open_verified()
        con.set_trace_callback(statements.append)
        return con

    monkeypatch.setattr(server, "_db", open_traced)
    os.utime(instance_roster, (1, 1))
    partial = server._raw_graph(lineage_only=True)
    assert partial["edges"] == []
    full = server._raw_graph()
    assert full["edges"]
    assert full["spawn"] == partial["spawn"]
    assert [node["name"] for node in full["nodes"]] == [node["name"] for node in partial["nodes"]]
    assert sum("WITH inbound AS" in sql for sql in statements) == 1


@pytest.mark.parametrize("spawn_only", [False, True])
def test_graph_rejects_a_mail_scope_change_between_verification_and_read(instance_roster, monkeypatch, spawn_only):
    from dashboard import graph_data

    monkeypatch.setitem(sys.modules, "graph_data", graph_data)
    monkeypatch.setattr(graph_data, "build_graph", lambda **_: pytest.fail("must not query unverified Mail"))
    verify = server._roster_scope

    def switch_after_verifying():
        payload = verify()
        with sqlite3.connect(instance_roster) as db:
            db.execute("UPDATE mail_instances SET instance_id = 'another-instance'")
        return payload

    monkeypatch.setattr(server, "_roster_scope", switch_after_verifying)
    with real_dashboard() as dashboard:
        with pytest.raises(HTTPError) as denied:
            _get_json(dashboard, f"/api/graph?spawn_only={int(spawn_only)}")
        assert denied.value.code == 503
        assert json.load(denied.value) == {"error": "mail_instance_scope_unavailable"}
    key = ("graph", 4.0, False, spawn_only)
    retry = object()
    assert server._GRAPH_REUSE.get(key, lambda: retry) is retry


def test_instance_http_and_mail_calls_refuse_mismatched_scope(instance_roster, monkeypatch):
    with real_dashboard() as dashboard:
        dashboard.read("/api/agents")  # Prime the roster cache before the DB changes.
        with sqlite3.connect(instance_roster) as db:
            db.execute("UPDATE mail_instances SET instance_id = 'another-instance'")
        for route in ("/api/version", "/api/agents"):
            with pytest.raises(HTTPError) as error:
                urlopen(f"http://{dashboard.host}:{dashboard.port}{route}", timeout=3)
            assert error.value.code == 503

    calls = []

    def mail_call(method, params, timeout):
        calls.append(params["name"])
        return {"ok": True, "result": {"structuredContent": {
            "status": "ok", "scope_mode": "instance", "server_instance_id": "another-instance",
        }}}

    monkeypatch.setattr(server, "_mcp_tool_parameters", lambda *args: None)
    monkeypatch.setattr(server, "_mcp_jsonrpc", mail_call)
    result = server._mcp_call("register_agent", {"name": "FixtureAgent"})
    assert result["error_code"] == "mail_instance_scope_mismatch"
    assert calls == ["health_check"]


def test_instance_mail_calls_omit_the_canonical_key_but_keep_an_explicit_origin(instance_roster, monkeypatch):
    calls = []

    def mail_call(method, params, timeout):
        calls.append((params["name"], params["arguments"]))
        result = {"status": "ok", "scope_mode": "instance", "server_instance_id": INSTANCE}
        return {"ok": True, "result": {"structuredContent": result}}

    monkeypatch.setattr(server, "_mcp_tool_parameters", lambda *args: None)
    monkeypatch.setattr(server, "_mcp_jsonrpc", mail_call)
    for project in (PROJECT, "/fixture/foreign"):
        assert server._mcp_call("retire_agent", {"project_key": project, "agent_name": "NewAgent"})["ok"]
    assert calls == [("health_check", {}), ("retire_agent", {"agent_name": "NewAgent"}),
                     ("health_check", {}), ("retire_agent", {"agent_name": "NewAgent", "project_key": "/fixture/foreign"})]


@pytest.mark.parametrize("provider,program", [
    ("claude", "claude-code"), ("codex", "codex-cli"), ("gemini", "antigravity"),
    ("strata", "dsh"), ("deepseek", "hermes"),
])
def test_wsl_instance_spawn_requires_an_explicit_root_outside_home(instance_roster, monkeypatch, tmp_path, provider, program):
    home, windows = (tmp_path / "home"), (tmp_path / "mnt/c/work")
    home.mkdir()
    windows.mkdir(parents=True)
    script = tmp_path / "launcher"
    script.touch()
    monkeypatch.setattr(server, "_is_wsl", lambda: True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("AGENTSTACK_SPAWN_ROOTS", raising=False)
    spec = server.SpawnLaunchSpec(provider=provider, program=program, model="fixture", script=str(script))
    payload = {"parent": "FixtureParent", "task": "verify", "dry_run": True, "dir": str(windows)}
    assert "AGENTSTACK_SPAWN_ROOTS" in server.spawn_with_launch_spec(payload, spec)["error"]
    monkeypatch.setenv("AGENTSTACK_SPAWN_ROOTS", str(windows))
    result = server.spawn_with_launch_spec(payload, spec)
    assert result["ok"] and result["argv"][-1] == str(windows)


def test_unavailable_registration_index_never_assigns_live_project(isolated_roster, monkeypatch):
    monkeypatch.setattr(server, "_batched_registrations", lambda: None)
    rows = {row["name"]: row for row in server.build_agents()}
    assert rows["ScopedLive"]["project_key"] is None
    assert rows["ForeignLive"]["project_key"] is None
    assert rows["Gone"]["project_key"] == PROJECT
    assert rows["Retired"]["project_key"] == PROJECT


def test_annotations_stay_private_through_real_dashboard(isolated_roster, monkeypatch, tmp_path):
    monkeypatch.setattr(server, "ANNOT_PATH", str(tmp_path / "annotations.json"))
    monkeypatch.setattr(server, "LEGACY_ANNOT_PATH", str(tmp_path / "legacy-annotations.json"))
    monkeypatch.setattr(server, "_ANNOT_CACHE", {"path": "", "mtime": -1, "data": {}})
    server._write_annotation("ScopedLive", role="private-marker-role", task="private-marker-task")
    with real_dashboard() as dashboard:
        version = dashboard.read("/api/version")
        assert version["api"] == server.API_GENERATION
        assert version["session_action_revision"] is True
        raw = dashboard.read("/api/agents?days=30")
        row = next(row for row in raw["agents"] if row["name"] == "ScopedLive")
        assert row["annot"]["task"] == "private-marker-task"
        for tool, args in (("orrery_status", {}), ("orrery_list_agents", {}),
                           ("orrery_get_agent", {"name": "ScopedLive"})):
            result = invoke(tool, args, dashboard, "legacy", project_key=PROJECT)
            assert "private-marker" not in json.dumps(result)
            assert '"annot"' not in json.dumps(result)
            assert '"task"' not in json.dumps(result)
        # The operator's opt-in adds the role and the time the Dashboard kept for it, nothing else.
        opted = invoke("orrery_get_agent", {"name": "ScopedLive"}, dashboard, "legacy",
                       project_key=PROJECT, enable_role=True)["agent"]
        assert opted["role"] == "private-marker-role"
        assert opted["role_updated_at"] == row["annot"]["role_updated_at"] > 0
        assert "private-marker-task" not in json.dumps(opted)


def test_registration_scope_is_not_a_per_agent_query(isolated_roster, monkeypatch):
    calls = []
    original = server._db

    def counted():
        calls.append(1)
        return original()

    monkeypatch.setattr(server, "_db", counted)
    server.build_agents()
    assert len(calls) <= 6
