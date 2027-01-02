"""Profile and verify the roster against isolated Mail and history fixtures."""
from __future__ import annotations

import cProfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import gc
import hashlib
from http.server import ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import pstats
import sqlite3
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import weakref

import pytest

from dashboard import server
from test_codex_transcript_prefers_session_index import _compress
from test_legacy_default_tmux_compatibility import native_default  # noqa: F401 (fixture)


@pytest.mark.parametrize("program", ["claude-code", "codex-cli", "antigravity", "dsh", "hermes"])
@pytest.mark.parametrize("platform", ["darwin", "linux"])
def test_fresh_roster_births_are_request_local(monkeypatch, platform, program):
    stamp = "Fri Jan  1 01:02:03 2027"
    monkeypatch.setattr(server.sys, "platform", platform)
    monkeypatch.setattr(server, "_PROCESS_TREE_CACHE", {})
    monkeypatch.setattr(server, "_linux_roster_tree", lambda: None)
    calls = []

    def run(argv, **opts):
        calls.append(argv[-1])
        if "lstart" in argv[-1]:
            assert opts["env"]["LC_ALL"] == "C"
            return SimpleNamespace(returncode=0, stdout=f"42 1 {stamp} /App Dir/{program}\n")
        return SimpleNamespace(returncode=0, stdout=f"42 1 /App Dir/{program}\n")

    monkeypatch.setattr(server.subprocess, "run", run)
    with server._fresh_roster_observation_scope():
        tree, births = server._roster_tree()
    assert tree == ({42: program}, {1: [42]})
    assert births == ({42: stamp} if platform == "darwin" else None)
    assert server._roster_tree() == (tree, None)
    assert len(calls) == 1
    assert server._roster_tree(fresh=True)[0] == tree
    assert len(calls) == 2


def test_invalid_combined_snapshot_discards_partial_births(monkeypatch):
    monkeypatch.setattr(server.sys, "platform", "darwin")
    monkeypatch.setattr(server, "_PROCESS_TREE_CACHE", {})
    replies = iter(["42 1 Fri Jan  1 01:02:03 2027 codex\n43 1 invalid\n", "43 1 dsh\n"])
    monkeypatch.setattr(server.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0, stdout=next(replies)))
    assert server._roster_tree(fresh=True) == (({43: "dsh"}, {1: [43]}), None)


def _clear_roster_caches():
    server.invalidate_display_reuse()
    for cache in (server._STOPPED_BINDINGS, server._FINISHED_CARDS, server._FINISHED_HARNESS_METADATA,
                  server._ROSTER_HISTORY_FILES, server._FINISHED_CLAUDE_CWDS, server._FINISHED_RESUME,
                  server._FINISHED_PERMISSION_CONTROLS, server._LEGACY_CHILD_DISPLAY):
        cache.invalidate()


@pytest.fixture
def roster_world(tmp_path, monkeypatch):
    def create(stopped, running=8):
        runtime = tmp_path / "runtime"
        children = runtime / "child-agents"
        receipts = runtime / "session_index"
        projects = tmp_path / "projects"
        transcripts = projects / "workspace"
        for folder in (children, receipts, transcripts):
            folder.mkdir(parents=True)
        project = str(tmp_path)
        db = tmp_path / "mail.sqlite3"
        now = int(time.time())
        stamp = datetime.fromtimestamp(now - 60, timezone.utc).isoformat(timespec="seconds")
        sessions = {}
        with sqlite3.connect(db) as con:
            con.executescript("""
                CREATE TABLE projects (id INTEGER PRIMARY KEY, human_key TEXT);
                CREATE TABLE agents (id INTEGER PRIMARY KEY, project_id INTEGER,
                    name TEXT, program TEXT, model TEXT, task_description TEXT,
                    inception_ts TEXT, last_active_ts TEXT, retired_at TEXT);
                CREATE TABLE messages (id INTEGER PRIMARY KEY, project_id INTEGER, sender_id INTEGER,
                    subject TEXT, body_md TEXT, created_ts TEXT, importance TEXT);
                CREATE TABLE message_recipients (message_id INTEGER, agent_id INTEGER, kind TEXT);
            """)
            con.execute("INSERT INTO projects VALUES (1, ?)", (project,))
            for i in range(stopped + running):
                agent_id = i + 1
                name = f"Worker{i:04d}"
                sid = f"00000000-1111-4222-8333-{i:012d}"
                transcript = transcripts / f"{sid}.jsonl"
                transcript.write_text(json.dumps({"type": "user", "sessionId": sid, "cwd": project}) + "\n"
                                      + json.dumps({"type": "assistant", "sessionId": sid, "cwd": project,
                                                    "message": {"model": "claude-sonnet-5-5"},
                                                    "padding": "x" * 60000}) + "\n")
                retired = stamp if i < stopped and i % 10 != 1 else None
                con.execute("INSERT INTO agents VALUES (?, 1, ?, 'claude-code', 'sonnet', 'Task', ?, ?, ?)",
                            (agent_id, name, stamp, stamp, retired))
                (receipts / f"{agent_id}.json").write_text(json.dumps({
                    "schema_version": 2, "binding_kind": "self", "agent_id": agent_id, "agent_name": name,
                    "registered_by": name, "project_key": project, "session_id": sid,
                    "transcript_path": str(transcript), "cwd": project, "ts": stamp,
                }))
                if i >= stopped:
                    sessions[name] = {"cmd": "claude", "title": "", "activity": now - 60,
                                      "created": now - 120, "attached": False}
        for key, value in {
            "DB_PATH": str(db), "RUNTIME_DIR": str(runtime), "SESSION_INDEX_DIR": str(receipts),
            "CLAUDE_PROJECTS": str(projects), "ANNOT_PATH": str(runtime / "annotations.json"),
            "CODEX_LAUNCH_DIR": str(runtime / "codex_launches"),
            "LEGACY_ANNOT_PATH": str(runtime / "legacy.json"), "ABS_CLAUDE": str(tmp_path / "claude"),
            "_INSTANCE_SCOPE": None, "_observed": {}, "_TPATH_CACHE": server.OrderedDict(),
            "_RESUME_CAPABILITY_CACHE": {}, "_STOPPED_BINDING_REUSE": server._TimedReuse(30),
            "_AGENTS_REUSE": server._RosterReuse(), "_AGENTS_ROTATION_REUSE": server._RosterReuse(),
        }.items():
            monkeypatch.setattr(server, key, value)
        monkeypatch.setenv("AGENTSTACK_AUTO_OPEN_CHILD", "0")
        monkeypatch.setenv("AGENTSTACK_HOME", str(tmp_path))
        monkeypatch.setenv("AGENTSTACK_CLAUDE_JSON", str(tmp_path / "claude.json"))
        monkeypatch.setenv("AGENTSTACK_CHILD_RESUME_HELPER",
                           str(Path(__file__).resolve().parents[1] / "hooks" / "child_resume.py"))
        monkeypatch.setattr(server.time, "time", lambda: now)
        monkeypatch.setattr(server, "_project_key", lambda: project)
        monkeypatch.setattr(server, "_display_tmux_state", lambda: sessions)
        # Without this, a tmux server on the machine answers in place of a test's tmux_state.
        monkeypatch.setattr(server, "_display_tmux_identity", lambda: None)
        monkeypatch.setattr(server, "_process_tree_snapshot", lambda: None)
        monkeypatch.setattr(server, "_roster_tmux_observations", lambda *_: ({}, {}))
        monkeypatch.setattr(server, "_roster_runtime", lambda *_: {"act_state": "work"})
        monkeypatch.setattr(server, "_provider_stall_view", lambda *_: None)
        for name in ("_codex_app_runtimes", "_deliverables_index", "_name_substitutions",
                     "_persistent_profiles", "_card_screen_launches"):
            monkeypatch.setattr(server, name, lambda: {})
        return db, runtime, transcripts, sessions

    return create


def test_replay_preserves_escaped_block_types_and_wait_threshold(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "_ASK_CACHE", {})
    path = tmp_path / "fixture.jsonl"
    start = int(datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp())
    path.write_bytes(
        b'{"timestamp":"2026-01-01T00:00:00.000Z","message":{"content":['
        b'{"type":"tool\\u005fuse","name":"Bash","id":"first"},'
        b'{"type":"tool_use","name":"Edit","id":"short"}]}}\n'
        b'{"timestamp":"2026-01-01T00:00:24.900Z","message":{"content":['
        b'{"type":"tool_result","tool_use_id":"short"}]}}\n'
        b'{"timestamp":"2026-01-01T00:00:25.000Z","message":{"content":['
        b'{"type":"tool\\u005fresult","tool\\u005fuse\\u005fid":"first"}]}}\n'
    )
    events = server._extract_ask_events(str(path), "Fixture", start, start + 60)
    assert [(e["kind"], e["ts"]) for e in events] == [
        ("ask_start", start), ("ask_end", start + 25)]


def test_replay_keeps_older_and_unindexed_claude_waits(roster_world, http, monkeypatch):
    db, runtime, _, _ = roster_world(stopped=1, running=2)
    index = runtime / "session_index"
    unindexed = Path(json.loads((index / "1.json").read_text())["transcript_path"])
    (index / "1.json").unlink()
    with closing(sqlite3.connect(db)) as con, con:
        con.executescript("""
            UPDATE agents SET program='codex' WHERE id=2;
            ALTER TABLE messages ADD COLUMN thread_id TEXT;
            INSERT INTO messages VALUES (1, 1, 2, 'Replay', '', datetime('now'), 'normal', NULL);
            INSERT INTO message_recipients VALUES (1, 1, 'to');
        """)

    def record(age, **block):
        ts = datetime.fromtimestamp(time.time() - age, timezone.utc).isoformat()
        return (json.dumps({"timestamp": ts, "message": {"content": [block]}}) + "\n").encode()

    recent = (record(90, type="tool_use", name="Edit", id="new")
              + record(30, type="tool_result", tool_use_id="new"))
    old = (record(300, type="tool_use", name="Bash", id="old")
           + record(240, type="tool_result", tool_use_id="old"))
    unindexed.write_bytes(b'{"agent_name":"Worker0000"}\n' + recent)
    indexed = Path(json.loads((index / "3.json").read_text())["transcript_path"])
    indexed.write_bytes(old + (b'{"text":"' + b'x' * 65536 + b'"}\n') * 257 + recent)
    monkeypatch.setattr(server, "_HIST_CACHE", {})
    monkeypatch.setattr(server, "_ASK_CACHE", {})
    monkeypatch.setattr(server, "_TPATH_OWNER", {})
    probes = []

    def no_pane(args, **kwargs):
        probes.append(args[args.index("-t") + 1])
        return subprocess.CompletedProcess(args, 1, "", "")

    monkeypatch.setattr(server, "_tmux_run", no_pane)
    replay = http("/api/agent-history?names=Worker0000,Worker0001,Worker0002&include_pane_states=1")
    assert replay["ok"] and probes == ["Worker0000"]
    assert [e["agent"] for e in replay["events"] if e["kind"] == "ask_start"] == [
        "Worker0002", "Worker0000", "Worker0002"]
    assert any(e["kind"] == "retire" and e["agent"] == "Worker0000" for e in replay["events"])
    assert any(e["subject"] == "Replay" and e["agent"] == "Worker0001" for e in replay["events"])


def test_recent_spawn_failure_on_retired_row_is_bound_to_registration(roster_world, monkeypatch):
    roster_world(stopped=2, running=0)
    monkeypatch.setattr(server, "_SPAWN_LAUNCHES", {})
    for name in ("Worker0000", "Worker0001"):
        server._spawn_launch_record(name, dict(ok=False, child_agent_id=1, parent_notice="unconfirmed",
                                               error="private detail", launch_failure={"code": "early_exit"}))
    rows = {row["name"]: row for row in server.build_agents()}
    failed = rows["Worker0000"]
    assert failed["retired"] and failed["spawn_failure"]["code"] == "early_exit"
    assert "Mail unconfirmed" in failed["live"] and "private detail" not in failed["live"]
    assert "spawn_failure" not in rows["Worker0001"]
    monkeypatch.setattr(server, "_SPAWN_LAUNCH_RETENTION", -1)
    assert all("spawn_failure" not in row for row in server.build_agents())


@pytest.fixture
def http():
    listener = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=listener.serve_forever)
    thread.start()

    def request_json(path="/api/agents", *, rotation=False, body=None, expected_status=None):
        headers = {server.context_rotation_evidence.HEADER: "1"} if rotation else {}
        data = None
        if body is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(body).encode()
        request = Request(f"http://127.0.0.1:{listener.server_port}{path}", data=data, headers=headers)
        with urlopen(request, timeout=10) as response:
            if expected_status is not None:
                assert response.status == expected_status
            return json.load(response)

    request_json.port = listener.server_port
    try:
        yield request_json
    finally:
        listener.shutdown()
        listener.server_close()
        thread.join(timeout=5)


def test_agent_history_keeps_events_when_a_pane_is_missing(roster_world, http, monkeypatch, native_default):
    db, runtime, _, _ = roster_world(stopped=1, running=1)
    monkeypatch.setattr(server, "_HIST_CACHE", {})
    monkeypatch.setattr(server, "_TPATH_OWNER", {})
    monkeypatch.setattr(server, "HOOKS_DIR", str(Path(__file__).resolve().parents[1] / "hooks"))
    # Force the cwd lookup for the retired agent, without an indexed transcript.
    (runtime / "session_index" / "1.json").unlink()
    with closing(sqlite3.connect(db)) as con, con:
        con.executescript("""
            ALTER TABLE messages ADD COLUMN thread_id TEXT;
            INSERT INTO messages VALUES (1, 1, 2, 'Replay', '', datetime('now'), 'normal', NULL);
            INSERT INTO message_recipients VALUES (1, 1, 'to');
        """)
    binary, socket, _, _ = native_default
    subprocess.run([binary, "-L", socket.name, "new-session", "-d", "-s", "Worker0001",
                    "/bin/sleep", "30"], check=True, timeout=5)
    payload = http("/api/agent-history?include_pane_states=1&names=Worker0000,Worker0001", expected_status=200)
    assert payload["ok"] and payload["include_pane_states"]
    assert payload["names"] == ["Worker0000", "Worker0001"]
    assert any(e["agent"] == "Worker0001" and e["subject"] == "Replay" for e in payload["events"])


def private_json(path, record):
    path.write_text(json.dumps(record))
    path.chmod(0o600)


def named_rows(payload):
    return {row["name"]: row for row in payload["agents"]}


def prime_claude_no_history(runtime, names, monkeypatch):
    monkeypatch.setattr(server, "_tmux_run", lambda args, **_: subprocess.CompletedProcess(args, 1, "", ""))
    monkeypatch.setattr(server, "_TPATH_OWNER", {})
    for name in names:
        agent_id = int(name.removeprefix("Worker")) + 1
        (runtime / "session_index" / f"{agent_id}.json").unlink(missing_ok=True)
        assert server._resume_capability(name, "claude-code", category="retired") == "no_history"


def install_codex_history(db, runtime, target):
    receipt = runtime / "session_index" / "2.json"
    record = json.loads(receipt.read_text())
    sid = record["session_id"]
    target.write_text(json.dumps({"type": "session_meta", "payload": {"id": sid, "cwd": record["cwd"]}}) + "\n")
    common = {"provider": "codex", "program": "codex-cli", "agent_name": record["agent_name"],
              "agent_id": 2, "project_key": record["project_key"], "launch_id": "fixture-launch",
              "receipt_id": "fixture-receipt"}
    private_json(receipt, {**record, **common, "transcript_path": str(target), "launch_origin": "standalone"})
    directory = runtime / "codex_launches"
    directory.mkdir()
    private_json(directory / "2.json", {**common, "schema_version": 1, "launch_kind": "startup",
                                        "binding_conflicted": False, "history_mode": "enabled",
                                        "binding_expected": True, "claimed_session_id": sid})
    with sqlite3.connect(db) as con:
        con.execute("UPDATE agents SET program='codex-cli', model='gpt-5.6-sol' WHERE id=2")


@pytest.fixture
def mixed_roster(roster_world, monkeypatch):
    def create(counts, *, running=3):
        stopped = sum(counts.values())
        db, runtime, transcripts, sessions = roster_world(stopped, running=running)
        project = runtime.parent
        hooks = project / "hooks"
        hooks.mkdir()
        for script in ("child_resume.py", "child_tools.py", "claude_chrome_policy.py",
                       "native_connections.py", "gemini_interactive.py"):
            (hooks / script).symlink_to(Path(__file__).resolve().parents[1] / "hooks" / script)
        monkeypatch.setattr(server, "HOOKS_DIR", str(hooks))
        monkeypatch.setattr(server, "_is_wsl", lambda: True)
        monkeypatch.setattr(server._child_tools_module(), "running_in_wsl", lambda: False)
        monkeypatch.setattr(server._child_tools_module(), "ego_on_wsl", lambda: False)
        monkeypatch.setattr(server.chrome_readiness, "personal_browser_reason", lambda **_: ("", False))
        monkeypatch.setattr(server, "_managed_personal_status", lambda *a, **kw: {
            "state": "stopped", "unavailable": True, "reason": "Fixture browser stopped"})
        Path(server.ABS_CLAUDE).touch()
        launcher = project / "launch-native"
        launcher.write_text("NATIVE_RESUME_CONTRACT=1\n")
        monkeypatch.setattr(server, "SPAWN_SCRIPT", str(launcher))
        children = runtime / "child-agents"
        codex_launches = Path(server.CODEX_LAUNCH_DIR)
        codex_launches.mkdir()
        (runtime / "dsh-history").mkdir()
        (runtime / "agy-history").mkdir()
        (project / "bin").mkdir()
        (project / "codex").mkdir()
        monkeypatch.setenv("CODEX_HOME", str(project / "codex"))
        monkeypatch.setenv("PATH", f"{project / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}")
        monkeypatch.setenv("AGENTSTACK_MCP_PROXY", str(project / "bin" / "fixture-proxy"))
        for name in ("codex", "agentstack-codex-bootstrap", "fixture-proxy"):
            executable = project / "bin" / name
            executable.touch(mode=0o700)
        (hooks / "cleanup-child-agent.sh").touch()
        project_hash = hashlib.sha256(os.fsencode(project)).hexdigest()
        workspace_id = [project.stat().st_dev, project.stat().st_ino]
        created_at = datetime.fromtimestamp(time.time() - 600, timezone.utc).isoformat()
        expires_at = datetime.fromtimestamp(time.time() + 86400 * 30, timezone.utc).isoformat()
        rows = {}
        with sqlite3.connect(db) as con:
            i = 0
            for program, count in counts.items():
                for j in range(count):
                    name, agent_id = f"Worker{i:04d}", i + 1
                    i += 1
                    rows.setdefault(program, []).append(name)
                    con.execute("UPDATE agents SET program=?, retired_at=last_active_ts WHERE id=?",
                                (program, agent_id))
                    receipt = runtime / "session_index" / f"{agent_id}.json"
                    record = json.loads(receipt.read_text())
                    sid = record["session_id"]
                    identity = dict(agent_name=name, agent_id=agent_id, program=program,
                                    project_key=str(project))
                    if program == "claude-code":
                        if j % 4 == 1:
                            receipt.unlink()
                        if j % 2 == 0:
                            token = runtime / f"agent_token_{name}"
                            token.write_text("fixture-token")
                            token.chmod(0o600)
                        continue
                    if program == "codex-cli" and j % 4 != 1:
                        target = transcripts / f"{sid}.jsonl"
                        target.write_text(json.dumps({"type": "session_meta",
                                           "payload": {"id": sid, "cwd": str(project)}}) + "\n")
                        common = dict(identity, provider="codex", launch_id=f"launch-{agent_id}",
                                      receipt_id=f"receipt-{agent_id}")
                        private_json(receipt, dict(record, **common, launch_origin="standalone"))
                        private_json(codex_launches / f"{agent_id}.json",
                                     dict(common, schema_version=1, launch_kind="startup",
                                          binding_conflicted=False, history_mode="enabled",
                                          binding_expected=True, claimed_session_id=sid))
                        (runtime / f"agent_token_{name}").touch(mode=0o600)
                        (runtime / f"agent_token_{name}").write_text("fixture-token")
                        continue
                    receipt.unlink()
                    if program not in {"dsh", "hermes", "antigravity"}:
                        continue
                    token = runtime / f"agent_token_{name}"
                    token.write_text("fixture-token")
                    token.chmod(0o600)
                    (children / f".{name}.resume.lock").touch(mode=0o600)
                    state = dict(identity, schema_version=1, launch_origin="child",
                                 registration_token="fixture-token", retired_at=created_at,
                                 resume_expires_at=expires_at, parent_agent="FixtureParent")
                    if program == "antigravity":
                        plan = dict(cwd=str(project), workspace_file_id=workspace_id, binary=sys.executable,
                                    python=sys.executable, model="gemini", effort="high", tools=[], worktree=False)
                        private_json(children / f"{name}.json", dict(state, provider=program, gemini_launch=plan))
                        if j % 4 != 1:
                            home = project / "agy"
                            transcript = (home / ".gemini/antigravity-cli/brain" / sid
                                          / ".system_generated/logs/transcript.jsonl")
                            transcript.parent.mkdir(parents=True)
                            transcript.write_text("{}\n")
                            nonce = f"{agent_id:032x}"
                            index = runtime / "agy-history" / f"{name}.json"
                            launch = dict(identity, schema=1, launch_id=nonce, home=str(home),
                                          created=int(time.time()) - 1200, workspace=str(project))
                            private_json(index, launch)
                            private_json(index.with_name(f"{name}-{nonce}.json"),
                                         dict(launch, conversation_id=sid, transcript_path=str(transcript),
                                              received_at=created_at))
                        continue
                    generation = f"{agent_id:032x}"
                    directory = children / (name + ".harness") / generation
                    directory.mkdir(parents=True, mode=0o700)
                    private_json(children / f"{name}.json",
                                 dict(state, provider=program, harness=program, harness_backend="strata",
                                      harness_state_dir=str(directory)))
                    source = dict(identity, backend_id="strata", state_dir=str(directory),
                                  runtime_dir=str(runtime), product_root=str(project), cwd=str(project),
                                  model="strata-model", resume_session_id=sid, parent_agent="FixtureParent")
                    private_json(directory / "native-session.json",
                                 dict(agent_name=name, harness=program, native_session_id=sid, created_at=created_at))
                    if program == "dsh":
                        home = runtime / "native/dsh" / name
                        transcript = home / "sessions" / "workspace" / sid / "session.jsonl"
                        transcript.parent.mkdir(parents=True)
                        transcript.write_text("{}\n")
                        launch = dict(identity, schema_version=1, provider="dsh", launch_id=generation,
                                      state_dir=str(directory), native_home=str(home))
                        private_json(runtime / "dsh-history" / f"{name}.json", launch)
                        private_json(directory / "dsh-history.json",
                                     dict(launch, created_at=created_at, session_id=sid, conflicted=False,
                                          transcript_path=str(transcript), device=transcript.stat().st_dev,
                                          inode=transcript.stat().st_ino))
                    else:
                        home = project / "harnesses/hermes/profiles/children" / project_hash / name
                        home.mkdir(parents=True)
                        source["native_profile_env"] = {"HERMES_HOME": str(home)}
                        private_json(directory / "launch.json", dict(program=program, cwd=str(project),
                                     profile_home=str(home), env={**source["native_profile_env"],
                                     "AGENTSTACK_NATIVE_SESSION_FILE": str(directory / "native-session.json")}))
                        with closing(sqlite3.connect(home / "state.db")) as native_db, native_db:
                            native_db.executescript(
                                "CREATE TABLE sessions (id TEXT PRIMARY KEY, source TEXT);"
                                "CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, "
                                "content TEXT, timestamp REAL, tool_calls TEXT, tool_call_id TEXT, tool_name TEXT);")
                            native_db.execute("INSERT INTO sessions VALUES (?, 'cli')", (sid,))
                    private_json(directory / "input.json", source)
        return db, runtime, transcripts, sessions, rows
    return create


def test_mixed_http_benchmark(mixed_roster, http, monkeypatch, caplog):
    profile = os.environ.get("ORRERY_PROFILE_AGENTS") == "1"
    counts = {"claude-code": 350, "codex-cli": 39, "dsh": 123, "hermes": 48,
              "antigravity": 37, "selftest": 16}
    if not profile:
        counts = dict.fromkeys(counts, 3)
    _, runtime, _, sessions, names = mixed_roster(counts)
    _clear_roster_caches()
    negatives = names["claude-code"][1::4][:24] if profile else ()
    if negatives:
        prime_claude_no_history(runtime, negatives, monkeypatch)
        live_name = next(iter(sessions))
        live_id = int(live_name.removeprefix("Worker")) + 1
        live_receipt = json.loads((runtime / "session_index" / f"{live_id}.json").read_text())
        live_transcript = Path(live_receipt["transcript_path"])
        read = server._read_claude_selfref_prefix
        reads = []

        def counted_read(path):
            reads.append(path)
            return read(path)

        monkeypatch.setattr(server, "_read_claude_selfref_prefix", counted_read)
    assert http("/api/version")["api"] == server.API_GENERATION
    with caplog.at_level(logging.DEBUG):
        durations = []
        for _ in range(5 if profile else 2):
            start = time.perf_counter()
            payload = http()
            durations.append((time.perf_counter() - start) * 1000)
            if len(durations) == 1:
                cold = payload
            assert payload == cold
        append_durations = []
        if profile:
            assert not reads
            for _ in range(4):
                with live_transcript.open("a") as handle:
                    handle.write(json.dumps({"agent_name": live_name}) + "\n")
                start = time.perf_counter()
                assert http() == cold
                append_durations.append((time.perf_counter() - start) * 1000)
                assert reads == [str(live_transcript)]
                reads.clear()
        with monkeypatch.context() as uncached:
            uncached.setattr(server._VersionedDisplayCache, "get", lambda self, key, version, build: build())
            assert http() == cold
    rows = named_rows(cold)
    assert len(rows) == sum(counts.values()) + 3
    assert all(rows[name]["resume_capability"] == "no_history" for name in negatives)
    for program, program_names in names.items():
        assert all(rows[name]["program"] == program and rows[name]["category"] == "retired"
                   for name in program_names)
    assert rows[names["dsh"][0]]["history_binding"] == "bound"
    assert rows[names["hermes"][0]]["history_binding"] == "bound"
    assert rows[names["antigravity"][0]]["history_binding"] == "bound"
    for program in ("claude-code", "codex-cli", "dsh", "hermes", "antigravity"):
        assert rows[names[program][0]]["resume_capability"] == "ready"
    for program in ("claude-code", "codex-cli", "antigravity"):
        assert rows[names[program][1]]["history_binding"] != "bound"
    if profile:
        print("HTTP elapsed ms (cold, then warm):", [round(value, 1) for value in durations])
        print("HTTP elapsed ms (warm after live appends):", [round(value, 1) for value in append_durations])
        for message in caplog.messages:
            if "/api/agents refresh" in message:
                print(message)
        with cProfile.Profile() as profiler:
            server._AgentsAnswer(30).body("")
        pstats.Stats(profiler).strip_dirs().sort_stats("cumulative").print_stats(36)


def test_slow_record_says_which_roster_and_where_the_time_went(mixed_roster, monkeypatch, caplog):
    _, _, _, _, names = mixed_roster({"codex-cli": 2, "dsh": 2, "hermes": 3}, running=1)
    _clear_roster_caches()
    clock, card, levels = [100.0], server._agent_card_fields, server._native_effort_levels

    def slow(cost, call):
        def run(*args, **kwargs):
            clock[0] += cost
            return call(*args, **kwargs)
        return run

    monkeypatch.setattr(server.time, "perf_counter", lambda: clock[0])
    monkeypatch.setattr(server, "_agent_card_fields", slow(1, card))
    monkeypatch.setattr(server, "_native_effort_levels", slow(2, levels))
    monkeypatch.setattr(server, "_codex_history_binding", slow(4, server._codex_history_binding))
    with caplog.at_level(logging.DEBUG):
        server.build_agents(30)
        server.build_agents(30, defer_history=True)
    full, live = [line for line in caplog.messages if "/api/agents refresh" in line]
    fields = dict(part.split("=", 1) for part in full.split() if "=" in part)
    assert (fields["scope"], fields["rows"], fields["read"]) == ("all", "8", "8")
    assert fields["history.codex_ms"] == "8000(2,max=4000)" and fields["transcripts_ms"] == "8000"
    assert fields["card.hermes_ms"] == "9000(3,max=3000)" and fields["card.dsh_ms"] == "6000(2,max=3000)" and fields["effort_ms"] == "10000"
    assert fields["cards_ms"] == "18000" and fields["total_ms"] == "26000"
    assert not any(name in full for rows in names.values() for name in rows)
    assert full.startswith("Slow ") and " scope=live rows=8 read=1 " in live


def test_file_backed_displays_version_a_symlink_and_its_physical_target(tmp_path):
    target = tmp_path / "settings.json"
    link = tmp_path / "settings-link.json"
    link.symlink_to(target)
    missing = server._file_target_version(link)
    private_json(target, {"mode": "off"})
    original = server._file_target_version(link)
    assert original != missing
    link_version = server.file_version(link)
    stamp = target.stat()
    private_json(target, {"mode": "new"})
    os.utime(target, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert server.file_version(link) == link_version
    assert server._file_target_version(link) != original
    target.unlink()
    assert server._file_target_version(link) == missing


def test_retired_rows_reuse_enrichment_but_active_and_finished_panes_do_not(mixed_roster, http, monkeypatch):
    db, _, _, panes, names = mixed_roster(dict.fromkeys(
        ("claude-code", "codex-cli", "dsh", "hermes", "antigravity", "selftest"), 2))
    apps = {}
    monkeypatch.setattr(server, "_codex_app_runtimes", lambda: apps)
    calls = {}

    def track(target, attribute):
        original = getattr(target, attribute)
        seen = calls[attribute] = []

        def recorded(row_or_name, *args, **kwargs):
            seen.append(row_or_name["name"] if isinstance(row_or_name, dict) else row_or_name)
            return original(row_or_name, *args, **kwargs)

        monkeypatch.setattr(target, attribute, recorded)

    for attribute in ("_agent_card_fields", "_resume_capability_for_row", "_claude_row_mail_fields"):
        track(server, attribute)
    track(server.agent_card, "permission_controls")

    initial = http()
    retired = {name for program_names in names.values() for name in program_names}
    for seen in calls.values():
        assert retired <= set(seen)
        seen.clear()
    assert http() == initial
    for seen in calls.values():
        assert set(seen) == set(panes)

    claude, codex = names["claude-code"][0], names["codex-cli"][0]
    panes[claude] = dict(next(iter(panes.values())), session_id="$2")
    apps[codex] = dict(state="working", model="gpt-5.6-sol",
                       last_seen_at=datetime.fromtimestamp(time.time(), timezone.utc).isoformat())
    with sqlite3.connect(db) as con:
        con.execute("UPDATE agents SET retired_at=NULL WHERE name IN (?, ?)", (claude, codex))
    for expected_state in ("working", "dormant"):
        apps[codex]["state"] = expected_state
        for seen in calls.values():
            seen.clear()
        rows = named_rows(http())
        assert rows[claude]["running"] and rows[claude]["act_state"] == "work"
        assert rows[codex]["surface"] == "codex-app"
        assert rows[codex]["running"] is (expected_state == "working")
        for seen in calls.values():
            assert {claude, codex} <= set(seen)

    panes.pop(claude)
    apps.clear()
    with sqlite3.connect(db) as con:
        con.execute("UPDATE agents SET retired_at=last_active_ts WHERE name IN (?, ?)", (claude, codex))
    rows = named_rows(http())
    assert all(rows[name]["category"] == "retired" and rows[name]["running"] is False for name in (claude, codex))


def test_stopped_native_updates_manifest_launch_and_history_immediately(mixed_roster, http, monkeypatch):
    _, runtime, _, _, names = mixed_roster({"dsh": 1, "hermes": 1}, running=0)
    dsh, hermes = names["dsh"][0], names["hermes"][0]
    manifest = runtime / "manifest.json"
    source_manifest = runtime / "connections.json"
    manifest.symlink_to(source_manifest)
    monkeypatch.setenv("AGENTSTACK_MANAGED_SPAWN_CONFIG", str(manifest))

    def manifest_with(level):
        return {"backends": {"strata": {"kind": "strata", "efforts": ["low", level], "default_effort": level}}}

    private_json(source_manifest, manifest_with("high"))
    rows = named_rows(http())
    assert rows[dsh]["resume_capability"] == "ready"
    assert rows[dsh]["efforts"] == ["low", "high"]
    stamp = source_manifest.stat()
    # Same pathname, size and mtime. The target's ctime still changes.
    private_json(source_manifest, manifest_with("maxx"))
    os.utime(source_manifest, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert named_rows(http())[dsh]["efforts"] == ["low", "maxx"]

    children = runtime / "child-agents"
    state = json.loads((children / f"{dsh}.json").read_text())
    directory = Path(state["harness_state_dir"])
    workspace = runtime / "workspace"
    workspace.mkdir()
    launch = directory / "input.json"
    config = json.loads(launch.read_text())
    private_json(launch, dict(config, model="edited-model", cwd=str(workspace)))
    changed = named_rows(http())[dsh]
    assert (changed["model_id"], changed["cwd"]) == ("edited-model", str(workspace))
    workspace.rmdir()
    changed = named_rows(http())[dsh]
    assert changed["resume_capability"] == "cwd_missing"
    assert changed["model_id"] is None
    workspace.mkdir()
    assert named_rows(http())[dsh]["resume_capability"] == "ready"

    transcript = Path(rows[dsh]["transcript_path"])
    transcript.write_text("")
    assert named_rows(http())[dsh]["history_binding_reason_code"] == "artifact_changed"
    transcript.write_text("{}\n")
    assert named_rows(http())[dsh]["model_id"] == "edited-model"

    with closing(sqlite3.connect(rows[hermes]["transcript_path"])) as native_db:
        native_db.execute("PRAGMA journal_mode=WAL")
        native_db.execute("DELETE FROM sessions")
        native_db.commit()
        assert named_rows(http())[hermes]["history_binding_reason_code"] == "history_unavailable"
        native_db.execute("INSERT INTO sessions VALUES (?, 'cli')", (rows[hermes]["history_session_id"],))
        native_db.commit()
        assert named_rows(http())[hermes]["history_binding"] == "bound"


def test_stopped_retention_and_decode_deadlines_follow_the_clock(mixed_roster, http, monkeypatch):
    _, runtime, _, _, names = mixed_roster({"dsh": 1}, running=0)
    name = names["dsh"][0]
    children = runtime / "child-agents"
    path = children / f"{name}.json"
    state = json.loads(path.read_text())
    now = datetime.fromtimestamp(time.time(), timezone.utc)
    clock = [now]
    helper = server._child_resume_module()
    monkeypatch.setattr(helper, "_utc_now", lambda _: clock[0])
    monkeypatch.setattr(server.time, "time", lambda: clock[0].timestamp())
    private_json(path, dict(state, resume_expires_at=(now + timedelta(minutes=7)).isoformat()))
    directory = Path(state["harness_state_dir"])
    event = json.loads((directory / "native-session.json").read_text())
    private_json(directory / "decode.json", {
        "at": now.timestamp(), "session_id": event["native_session_id"], "source": "stream",
        "active": True, "estimated": True, "tps": 25,
    })
    private_json(directory / "effort-applied.json", {"at": now.timestamp(), "revision": 1, "value": "high"})
    original = named_rows(http())[name]
    assert (original["resume_capability"], original["decode_tps"], original["effort"]) == ("ready", 25, "high")
    assert named_rows(http())[name] == original
    clock[0] += timedelta(minutes=7)
    expired = named_rows(http())[name]
    assert expired["resume_capability"] == "retention_expired"
    assert "decode_tps" not in expired
    assert expired["effort"] is None
    assert expired["last_active_rel"] != original["last_active_rel"]


@pytest.mark.parametrize(("effort", "stamp"), [
    ("INVALID!", 10**400),
    ("high", 10**400),
    ("high", float("inf")),
    ("high", float("-inf")),
    ("high", float("nan")),
    ("high", "invalid"),
], ids=["invalid-effort-and-overflow", "overflow", "infinity", "negative-infinity", "nan", "text"])
def test_malformed_effort_timestamp_preserves_http_parity(mixed_roster, http, monkeypatch, effort, stamp):
    _, runtime, _, _, names = mixed_roster({"dsh": 1}, running=0)
    name = names["dsh"][0]
    now = float(time.time())
    monkeypatch.setattr(server.time, "time", lambda: now)
    original = http()
    assert named_rows(original)[name]["history_binding"] == "bound"
    state = json.loads((runtime / "child-agents" / f"{name}.json").read_text())
    private_json(Path(state["harness_state_dir"]) / "effort-applied.json",
                 {"value": effort, "at": stamp, "revision": 1})
    assert http() == original
    assert http() == original
    with monkeypatch.context() as uncached:
        uncached.setattr(server._VersionedDisplayCache, "get", lambda self, key, version, build: build())
        assert http() == original


def test_stopped_enrichment_returns_independent_nested_values(mixed_roster, http, monkeypatch):
    _, runtime, _, _, names = mixed_roster({"claude-code": 1, "dsh": 1}, running=0)
    claude, dsh = names["claude-code"][0], names["dsh"][0]
    manifest = runtime / "manifest.json"
    private_json(manifest, {"backends": {"strata": {"kind": "strata", "efforts": ["low", "high"]}}})
    monkeypatch.setenv("AGENTSTACK_MANAGED_SPAWN_CONFIG", str(manifest))
    monkeypatch.setattr(server, "_permission_browser_catalog", lambda: (
        {"claude-code": ["off", "personal"]}, {"temporary": {"reason": "Fixture unavailable"}}, {}))

    original = http()
    expected = named_rows(original)
    for cold in (True, False):
        if cold:
            _clear_roster_caches()
        rows = {row["name"]: row for row in server.build_agents()}
        assert rows == expected
        browser = rows[claude]["permission_controls"]["browser_use"]
        browser["observation_reason"] = "Edited by caller"
        browser["options"].append("caller-option")
        browser["unavailable"]["temporary"]["reason"] = "Edited nested value"
        rows[dsh]["efforts"].append("caller-effort")
        assert http() == original

    assert {row["name"]: row for row in server.build_agents()} == expected


def test_roster_field_cache_detaches_saved_values_from_the_builder():
    cache = server._RosterFieldCache(1)
    raw = {"controls": {"options": [("off", {"reason": "Fixture"})]}}
    first = cache.get("Worker", lambda: 1, lambda: raw)
    raw["controls"]["options"][0][1]["reason"] = "builder-edit"
    first["controls"]["options"].append("caller-edit")
    assert cache.get("Worker", lambda: 1, lambda: raw) == {
        "controls": {"options": [("off", {"reason": "Fixture"})]},
    }


@pytest.mark.parametrize("mail_edit", [False, True])
def test_retired_claude_rechecks_a_negative_scan_after_an_in_place_append(mixed_roster, http, monkeypatch, mail_edit):
    db, runtime, _, _, names = mixed_roster({"claude-code": 1}, running=0)
    name = names["claude-code"][0]
    index = runtime / "session_index" / "1.json"
    receipt = json.loads(index.read_text())
    transcript = Path(receipt["transcript_path"])
    prime_claude_no_history(runtime, [name], monkeypatch)

    read = server._read_claude_selfref_prefix
    reads = []

    def counted_read(path):
        reads.append(path)
        return read(path)

    monkeypatch.setattr(server, "_read_claude_selfref_prefix", counted_read)
    assert named_rows(http())[name]["resume_capability"] == "no_history"
    assert not reads
    mtime = transcript.parent.stat().st_mtime_ns
    with transcript.open("a") as handle:
        handle.write(json.dumps({"agent_name": name, "cwd": receipt["cwd"]}) + "\n")
    if mail_edit:
        with sqlite3.connect(db) as con:
            con.execute("UPDATE agents SET task_description='Edited task' WHERE id=1")
    assert transcript.parent.stat().st_mtime_ns == mtime
    fresh = named_rows(http())[name]
    assert fresh["history_binding"] == "unbound"
    assert (fresh["resume_capability"], fresh["resume_mode"]) == ("ready", "mail")
    assert reads == [str(transcript)]
    reads.clear()
    assert named_rows(http())[name] == fresh
    assert not reads


def test_retired_claude_negative_polls_share_changed_transcript_reads(mixed_roster, http, monkeypatch):
    _, runtime, transcripts, sessions, names = mixed_roster({"claude-code": 24}, running=1)
    negatives = names["claude-code"]
    live_name = next(iter(sessions))
    live_index = runtime / "session_index" / "25.json"
    live_transcript = Path(json.loads(live_index.read_text())["transcript_path"])
    retired_transcript = Path(json.loads((runtime / "session_index" / "1.json").read_text())["transcript_path"])
    # Both legacy scan windows have plenty of unchanged files to choose from.
    for i in range(130):
        (transcripts / f"other-{i:04d}.jsonl").write_text("{}\n")
    prime_claude_no_history(runtime, negatives, monkeypatch)
    initial = http()
    assert all(named_rows(initial)[name]["resume_capability"] == "no_history" for name in negatives)

    read = server._read_claude_selfref_prefix
    reads = []

    def counted_read(path):
        reads.append(path)
        return read(path)

    monkeypatch.setattr(server, "_read_claude_selfref_prefix", counted_read)
    assert http() == initial
    assert not reads
    for _ in range(2):
        with live_transcript.open("a") as handle:
            handle.write(json.dumps({"agent_name": live_name}) + "\n")
        assert http() == initial
        assert reads == [str(live_transcript)]
        reads.clear()

    with retired_transcript.open("a") as handle:
        handle.write(json.dumps({"agent_name": negatives[0]}) + "\n")
    fresh = named_rows(http())
    assert fresh[negatives[0]]["resume_capability"] == "ready"
    assert all(fresh[name]["resume_capability"] == "no_history" for name in negatives[1:])
    assert reads == [str(retired_transcript)]
    reads.clear()

    discovered = transcripts / "00000000-2222-4222-8333-000000000001.jsonl"
    discovered.write_text(json.dumps({"cwd": str(runtime.parent), "sender_name": negatives[1]}) + "\n")
    assert named_rows(http())[negatives[1]]["resume_capability"] == "ready"
    assert reads == [str(discovered)]


def test_shared_claude_transcript_scores_match_the_legacy_scoring(tmp_path):
    path = tmp_path / "sample.jsonl"
    path.write_text('"sender_name":"Worker1":"Worker1"\n'
                    '{"agent_name": "Worker1", "sender_name":"Worker2"}\n'
                    '"Worker1"Worker1"Worker2"\n'
                    '"agent_name":"agent_name":"agent_name"\n')
    names = {"Worker1", "Worker2", "agent_name", "Absent"}
    scores = server._claude_transcript_scores(str(path), server._file_target_version(path), names)
    assert {name: scores.get(name, 0) for name in names} == {
        name: server._ownership_score(path.read_text(), name) for name in names
    }


def test_retired_claude_checks_an_unchanged_transcript_promoted_after_deletion(mixed_roster, http, monkeypatch):
    _, runtime, transcripts, _, names = mixed_roster({"claude-code": 1}, running=0)
    name = names["claude-code"][0]
    receipt = json.loads((runtime / "session_index" / "1.json").read_text())
    matching = Path(receipt["transcript_path"])
    with matching.open("a") as handle:
        handle.write(json.dumps({"agent_name": name}) + "\n")
    now = time.time()
    os.utime(matching, (now - 600, now - 600))
    for i in range(120):
        path = transcripts / f"newer-{i:03d}.jsonl"
        path.write_text("{}\n")
        os.utime(path, (now - 240 + i, now - 240 + i))
    prime_claude_no_history(runtime, [name], monkeypatch)
    assert named_rows(http())[name]["resume_capability"] == "no_history"

    reads = []
    read = server._read_claude_selfref_prefix

    def counted_read(path):
        reads.append(path)
        return read(path)

    monkeypatch.setattr(server, "_read_claude_selfref_prefix", counted_read)
    (transcripts / "newer-119.jsonl").unlink()
    assert named_rows(http())[name]["resume_capability"] == "ready"
    assert reads == [str(matching)]
    assert named_rows(http())[name]["resume_capability"] == "ready"
    assert reads == [str(matching)]


def test_retired_claude_retains_bounded_search_evidence_and_releases_it(mixed_roster, monkeypatch):
    _, runtime, transcripts, _, names = mixed_roster({"claude-code": 25}, running=0)
    fresh = transcripts / "changing.jsonl"
    fresh.touch()
    for i in range(613 - 26):
        (transcripts / f"filler-{i:04d}.jsonl").write_text("{}\n")
    _clear_roster_caches()
    inventory_refs = set()
    inventory = server._claude_transcript_file_versions

    def tracked_inventory():
        snapshot = inventory()
        inventory_refs.add(weakref.ref(snapshot))
        return snapshot

    monkeypatch.setattr(server, "_claude_transcript_file_versions", tracked_inventory)
    negatives = names["claude-code"]
    for name in negatives[:24]:
        with fresh.open("a") as handle:
            handle.write("{}\n")
        prime_claude_no_history(runtime, [name], monkeypatch)

    gc.collect()
    assert len(server._TPATH_CACHE) == 24
    assert len(inventory_refs) >= 24
    retained = [ref() for ref in inventory_refs if ref() is not None]
    assert len(retained) <= 4
    assert sum(len(snapshot.versions) for snapshot in retained) <= 4 * 613
    del retained

    monkeypatch.setattr(server, "_TPATH_CACHE_MAX", 24)
    prime_claude_no_history(runtime, [negatives[0]], monkeypatch)
    prime_claude_no_history(runtime, [negatives[24]], monkeypatch)
    assert len(server._TPATH_CACHE) == 24
    assert negatives[0] in server._TPATH_CACHE
    assert negatives[1] not in server._TPATH_CACHE
    assert all(len(hit.negative_search.scores) <= 200 for hit in server._TPATH_CACHE.values())
    assert server._claim_transcript(str(fresh), negatives[0], 1, exact=True)
    _clear_roster_caches()
    gc.collect()
    assert not server._TPATH_CACHE
    assert server._TPATH_OWNER == {str(fresh): (negatives[0], 1, True)}
    assert all(ref() is None for ref in inventory_refs)


def test_annotation_invalidation_preserves_receipt_transcript_ownership(roster_world, http, monkeypatch):
    _, runtime, _, _ = roster_world(2, running=0)
    owner, other = "Worker0000", "Worker0001"
    receipt = json.loads((runtime / "session_index" / "1.json").read_text())
    (runtime / "session_index" / "2.json").unlink()
    marker = "Synthetic conversation visible to its receipt owner"
    with Path(receipt["transcript_path"]).open("a") as transcript:
        transcript.write(json.dumps({
            "type": "user", "sessionId": receipt["session_id"], "agent_name": other,
            "message": {"content": marker},
        }) + "\n")
    monkeypatch.setattr(server, "_TPATH_OWNER", {})
    monkeypatch.setattr(server, "_tmux_run", lambda args, **_: subprocess.CompletedProcess(args, 1, "", ""))

    owned = http(f"/api/history?session={owner}")
    assert owned["ok"]
    assert [event["text"] for event in owned["events"]] == [marker]

    def assert_other_history_denied():
        with pytest.raises(HTTPError) as refused:
            http(f"/api/history?session={other}")
        assert refused.value.code == 400
        with refused.value as response:
            payload = json.load(response)
        assert payload["ok"] is False
        assert "events" not in payload and marker not in json.dumps(payload)

    assert_other_history_denied()
    annotated = http("/api/annotate", body={"name": other, "role": "Reviewer"})
    assert annotated["ok"] and annotated["annot"]["role"] == "Reviewer"
    assert_other_history_denied()


def test_stopped_claude_rechecks_launch_settings_mail_and_permission_catalog(mixed_roster, http, monkeypatch):
    _, runtime, _, _, names = mixed_roster({"claude-code": 1}, running=0)
    name = names["claude-code"][0]
    children = runtime / "child-agents"
    now = datetime.fromtimestamp(time.time(), timezone.utc)
    private_json(children / f"{name}.json", {
        "agent_name": name, "agent_id": 1, "project_key": str(runtime.parent), "program": "claude-code",
        "launch_origin": "child", "provider": "claude", "schema_version": 1,
        "registration_token": "fixture-token", "parent_agent": "FixtureParent",
        "retired_at": now.isoformat(), "resume_expires_at": (now + timedelta(days=30)).isoformat(),
    })
    (children / f".{name}.resume.lock").touch(mode=0o600)
    initial = named_rows(http())[name]
    session_id = initial["history_session_id"]
    launch = children / f"{name}.claude-launch.{session_id}.json"
    record = dict(version=4, agent_name=name, session_id=session_id, launch_id="fixture-launch",
                  claude_chrome=False, chrome_device="", standalone=False, base="mail-only",
                  tools={"browser_mode": "off", "mcp": ["fixture-tool"]})
    private_json(launch, record)
    settings = runtime.parent / "claude.json"
    actual = runtime.parent / "settings-target.json"
    settings.symlink_to(actual)
    executable = {"command": sys.executable}
    private_json(actual, {"mcpServers": {"fixture-tool": executable}})
    catalog = {"claude-code": ["off", "personal"]}
    monkeypatch.setattr(server, "_permission_browser_catalog", lambda: (catalog, {}, {}))

    def row():
        return named_rows(http())[name]

    calls = []
    original = server._resume_capability_for_row

    def counted(*args, **kwargs):
        calls.append(args[0])
        return original(*args, **kwargs)

    monkeypatch.setattr(server, "_resume_capability_for_row", counted)
    tools = server._child_tools_module()
    reads = []
    load = tools._load_claude_settings

    def read(path):
        reads.append(path)
        return load(path)

    monkeypatch.setattr(tools, "_load_claude_settings", read)
    current = row()
    assert (current["resume_capability"], current["resume_mode"], current["browser_use"]) == ("ready", "mail", False)
    assert reads.count(str(settings)) == 1

    def graph_capability():
        server._RESUME_CAPABILITY_CACHE.clear()
        return original(name, "claude-code", category="retired")

    # NETWORK shares the roster's parsed settings instead of reading them per row.
    reads.clear()
    assert graph_capability() == "ready" and not reads
    calls.clear()
    private_json(actual, {"mcpServers": {"fixture-tool": executable}, "numStartups": 17})
    assert row()["resume_capability"] == "ready"
    assert not calls
    private_json(actual, {"projects": {current["cwd"]: {"mcpServers": {"fixture-tool": executable}}}})
    assert row()["resume_capability"] == "ready"
    private_json(actual, {"projects": {current["cwd"]: {"mcpServers": {}}}})
    assert row()["resume_capability"] == "config_unrestorable"
    actual.write_text("{")
    assert row()["resume_capability"] == graph_capability() == "config_unrestorable"
    private_json(actual, {"mcpServers": {"fixture-tool": executable}})
    assert row()["resume_capability"] == graph_capability() == "ready"
    assert current["permission_controls"]["browser_use"]["options"] == ["off", "personal"]
    if sys.platform != "darwin":
        assert "view" in current["permission_controls"]["computer_use"]["unavailable"]
    catalog["claude-code"] = ["off", "temporary"]
    private_json(actual, {"mcpServers": {"fixture-tool": executable, "cua-driver": executable}})
    assert http("/api/annotate", body={"name": name, "role": "Reviewer"})["ok"]
    current = row()
    assert current["permission_controls"]["browser_use"]["options"] == ["off", "temporary"]
    assert "unavailable" not in current["permission_controls"]["computer_use"]

    private_json(actual, {"mcpServers": {}})
    assert row()["resume_capability"] == "config_unrestorable"
    private_json(actual, {"mcpServers": {"fixture-tool": executable}})
    private_json(launch, dict(record, tools={"browser_mode": "personal"}))
    assert row()["browser_use"] is True
    (runtime / f"agent_token_{name}").unlink()
    conversation = row()
    assert conversation["resume_mode"] == "conversation_only"
    assert conversation["mail_reason"] == "credential_absent"
    assert conversation["permission_resume_supported"] is False
    (runtime / "session_index" / "1.json").unlink()
    unbound = row()
    assert unbound["history_binding"] == "unbound"
    assert unbound["resume_capability"] == "verification_required"


def _post_and_read(http, name):
    assert http("/api/annotate", body={"name": name, "role": "Reviewer"})["ok"]
    return named_rows(http())[name]


def test_stopped_codex_hook_grace_expires(mixed_roster, http, monkeypatch):
    *_, names = mixed_roster({"codex-cli": 1}, running=0)
    name = names["codex-cli"][0]
    launch = Path(server.CODEX_LAUNCH_DIR) / "1.json"
    now = time.time()
    private_json(launch, dict(json.loads(launch.read_text()), expected_at=now,
                              claimed_session_id=None, receipt_id=None))
    assert named_rows(http())[name]["history_binding_reason_code"] == "awaiting_hook"
    monkeypatch.setattr(server.time, "time", lambda: now + server.CODEX_BINDING_GRACE_SECONDS + 1)
    assert _post_and_read(http, name)["history_binding_reason_code"] == "hook_not_observed"


@pytest.mark.parametrize("archive", [False, True])
def test_stopped_codex_finds_relocated_history_after_gap(mixed_roster, http, archive):
    _, runtime, _, _, names = mixed_roster({"codex-cli": 1}, running=0)
    name = names["codex-cli"][0]
    index = runtime / "session_index" / "1.json"
    receipt = json.loads(index.read_text())
    original = Path(receipt["transcript_path"])
    plain = original.read_bytes()
    original.unlink()
    if archive:
        target = original.with_suffix(".jsonl.zst")
        preferred = original
    else:
        preferred = runtime / "child-agents" / f"{name}.codex-home" / "sessions" / original.name
        private_json(index, dict(receipt, transcript_path=str(preferred)))
        target = runtime.parent / "codex" / "sessions" / original.name
        target.parent.mkdir()
    assert named_rows(http())[name]["resume_capability"] == "no_history"
    target.write_bytes(_compress(plain) if archive else plain)
    row = _post_and_read(http, name)
    assert row["transcript_path"] == str(target)
    assert row["resume_capability"] == "ready"
    # The preferred path can come back while the fallback still exists.
    preferred.parent.mkdir(parents=True, exist_ok=True)
    preferred.write_bytes(plain)
    assert _post_and_read(http, name)["transcript_path"] == str(preferred)


def test_stopped_codex_checks_configured_cli_once_per_poll(mixed_roster, http, monkeypatch):
    _, runtime, _, _, names = mixed_roster({"codex-cli": 8}, running=0)
    root = runtime.parent
    (root / "bin" / "codex").unlink()
    monkeypatch.setenv("PATH", os.defpath)
    monkeypatch.setenv("HOME", str(root))
    monkeypatch.setenv("AGENTSTACK_HOOKS_DIR", str(Path(__file__).resolve().parents[1] / "hooks"))
    monkeypatch.setenv("AGENTSTACK_CHILD_SHELL", "/bin/bash")
    monkeypatch.delenv("AGENTSTACK_CODEX_BIN", raising=False)
    monkeypatch.setenv("AGENTSTACK_HOME", str(root))
    name = names["codex-cli"][0]
    assert named_rows(http())[name]["resume_capability"] == "cli_missing"
    binary = root / "custom-codex"
    binary.write_text("#!/bin/sh\necho codex-cli 0.156.0\n")
    binary.chmod(0o700)
    (root / "env.sh").write_text(f"export AGENTSTACK_CODEX_BIN={binary}\n")
    calls, available = [], server._codex_resume_available
    monkeypatch.setattr(server, "_codex_resume_available", lambda path: calls.append(path) or available(path))
    builds, build = [], server.build_agents
    monkeypatch.setattr(server, "build_agents", lambda *args, **kwargs: builds.append(1) or build(*args, **kwargs))
    assert _post_and_read(http, name)["resume_capability"] == "ready"
    # A roster invalidated while it is built is built again. Each build may check once, not once per agent.
    assert set(calls) == {str(root)} and len(calls) <= len(builds)
    binary.unlink()
    checked = len(calls)
    assert _post_and_read(http, name)["resume_capability"] == "cli_missing"
    assert checked < len(calls) <= len(builds)


def test_stopped_claude_rechecks_launch_under_original_id(mixed_roster, http):
    _, runtime, _, _, names = mixed_roster({"claude-code": 1}, running=0)
    name = names["claude-code"][0]
    receipt = json.loads((runtime / "session_index" / "1.json").read_text())
    path = Path(receipt["transcript_path"])
    old = "aaaaaaaa-1111-4222-8333-000000000001"
    source = {"type": "derived-from", "sessionId": receipt["session_id"], "sessions": [{"id": old}]}
    path.write_text(json.dumps(source) + "\n" + path.read_text())
    path.with_name(old + ".jsonl").write_text(json.dumps({"type": "user", "sessionId": old}) + "\n")
    launch = runtime / "child-agents" / f"{name}.claude-launch.{old}.json"
    before = _post_and_read(http, name)
    launch.write_text("{")
    launch.chmod(0o600)
    assert _post_and_read(http, name) != before
    launch.unlink()
    assert _post_and_read(http, name) == before


def test_stopped_codex_rechecks_launch_receipt_and_cli(mixed_roster, http, monkeypatch):
    _, runtime, _, _, names = mixed_roster({"codex-cli": 1}, running=0)
    name = names["codex-cli"][0]
    monkeypatch.setenv("PATH", str(runtime.parent / "bin"))

    def row():
        return named_rows(http())[name]

    ready = row()
    assert ready["resume_capability"] == "ready"
    assert row() == ready
    cli = runtime.parent / "bin" / "codex"
    cli.chmod(0o600)
    assert row()["resume_capability"] == "cli_missing"
    cli.chmod(0o700)
    assert row()["resume_capability"] == "ready"
    launch = Path(server.CODEX_LAUNCH_DIR) / "1.json"
    record = json.loads(launch.read_text())
    private_json(launch, dict(record, history_mode="disabled", binding_expected=False))
    disabled = row()
    assert disabled["history_binding"] == "disabled"
    assert disabled["resume_capability"] == "no_history"
    private_json(launch, record)
    assert row()["resume_capability"] == "ready"
    transcript = Path(ready["transcript_path"])
    record = json.loads(transcript.read_text())
    private_json(transcript, {**record, "payload": {**record["payload"], "cwd": str(runtime / "absent")}})
    assert row()["resume_capability"] == "cwd_missing"


def test_temporary_browser_probe_is_shared_only_within_one_roster(mixed_roster, http, monkeypatch):
    _, runtime, _, _, names = mixed_roster({"codex-cli": 3}, running=0)
    pair = names["codex-cli"][::2]
    for aid, name in zip((1, 3), pair):
        tools_record = _retained_codex_tools(runtime, name, aid)
        private_json(tools_record, {
            "version": 1, "base": "default", "tools": {"browser_mode": "temporary"}})
    tools = server._child_tools_module()
    probes = []

    def browser(*args):
        if not args:  # The separate permission catalog supplies home and browser.
            probes.append(available)
        if not available:
            raise tools.ToolsError("Temporary browser unavailable")
        return {"command": "npx"}, []

    monkeypatch.setattr(tools, "_temporary_browser_runtime", browser)
    for available in (True, False, True):
        probes.clear()
        rows = named_rows(http())
        assert [rows[n]["resume_capability"] for n in pair] == ["ready" if available else "config_unrestorable"] * 2
        assert probes == [available]


@pytest.mark.parametrize("reachable", (True, False))
def test_personal_browser_is_looked_up_once_for_all_rows_of_one_roster(mixed_roster, monkeypatch, reachable):
    _, runtime, _, _, names = mixed_roster({"codex-cli": 5, "antigravity": 5}, running=0)
    project, tools = runtime.parent, server._child_tools_module()
    codex = [name for i, name in enumerate(names["codex-cli"]) if i % 4 != 1]
    agy = [name for i, name in enumerate(names["antigravity"]) if i % 4 != 1]
    lookups = []

    def windows_browser():
        lookups.append(reachable)
        if not reachable:
            raise tools.ToolsError("Windows interop is unavailable for My Browser.")
        return {"command": "/fixture/npx"}

    monkeypatch.setattr(tools.sys, "platform", "linux")
    monkeypatch.setattr(tools, "running_in_wsl", lambda *_: True)
    monkeypatch.setattr(tools, "_windows_browser_npx", windows_browser)
    for name in codex:
        private_json(_retained_codex_tools(runtime, name, int(name.removeprefix("Worker")) + 1),
                     {"version": 1, "base": "default", "tools": {"browser_mode": "personal"}})
    # Workspaces of earlier launches have no saved hash, so their configuration is built again to compare.
    helper = server._gemini_interactive_module(str(Path(server.HOOKS_DIR) / "gemini_interactive.py"))
    agents = project / ".agents"
    agents.mkdir()
    private_json(agents / "hooks.json", helper["_configured_hooks"](sys.executable))
    definition = tools._browser_mcp_definition({"command": "/fixture/npx"}, ["--autoConnect"])[1]
    private_json(agents / "mcp_config.json", {"mcpServers": {
        "orrery-mail": helper["_mail_server"](), "chrome-devtools": definition}})
    for name in agy:
        path = runtime / "child-agents" / f"{name}.json"
        state = json.loads(path.read_text())
        del state["gemini_launch"]["worktree"]
        state["gemini_launch"]["tools"] = ["browser-mode:personal"]
        private_json(path, state)
    for _ in range(2):
        lookups.clear()
        rows = {row["name"]: row for row in server.build_agents(30)}
        assert lookups == [reachable]  # Each answer looks again, once.
        assert {rows[name]["resume_capability"] for name in codex} == {"ready" if reachable else "config_unrestorable"}
        assert {rows[name]["permission_resume_supported"] for name in agy} == {reachable}
    # The resume itself looks for the browser again.
    lookups.clear()
    assert server._resume_capability(codex[0], "codex-cli", category="retired") == rows[codex[0]]["resume_capability"]
    assert lookups == [reachable]


def test_finished_antigravity_card_follows_the_model_list_that_arrives_later(mixed_roster, monkeypatch):
    _, _, _, _, names = mixed_roster({"antigravity": 1}, running=0)
    catalog = server._gemini_catalog_module()
    monkeypatch.delenv("AGENTSTACK_GEMINI_MODELS", raising=False)
    monkeypatch.setattr(catalog, "_CLI_CATALOG_CACHE", None)

    def efforts():
        return next(row for row in server.build_agents(30) if row["name"] == names["antigravity"][0])["efforts"]

    before = efforts()
    monkeypatch.setattr(catalog, "_CLI_CATALOG_CACHE", (("fixture", 0, 0), 1e12, ("gemini-low",), 0.0))
    assert efforts() == ("low",) != before


def _retained_codex_tools(runtime, name, aid):
    children = runtime / "child-agents"
    receipt = runtime / "session_index" / f"{aid}.json"
    record = json.loads(receipt.read_text())
    private_json(receipt, dict(record, launch_origin="child", codex_mcp_profile="inherit"))
    now = datetime.fromtimestamp(time.time(), timezone.utc)
    private_json(children / f"{name}.json", {
        "agent_name": name, "agent_id": aid, "project_key": str(runtime.parent), "program": "codex-cli",
        "launch_origin": "child", "provider": "codex", "schema_version": 1, "codex_mcp_profile": "inherit",
        "registration_token": "fixture-token", "parent_agent": "FixtureParent",
        "retired_at": now.isoformat(), "resume_expires_at": (now + timedelta(days=30)).isoformat(),
    })
    (children / f".{name}.resume.lock").touch(mode=0o600)
    return children / f"{name}.tools.json"


def test_stopped_codex_child_rechecks_shared_tools_config_and_browser_probe(mixed_roster, http, monkeypatch):
    _, runtime, _, _, names = mixed_roster({"codex-cli": 1}, running=0)
    name = names["codex-cli"][0]
    tools_record = _retained_codex_tools(runtime, name, 1)
    private_json(tools_record, {"version": 1, "base": "default", "tools": {"mcp": ["fixture-tool"]}})
    config = runtime.parent / "codex" / "config.toml"

    def capability():
        return named_rows(http())[name]["resume_capability"]

    assert capability() == "config_unrestorable"
    config.write_text('[mcp_servers.fixture-tool]\ncommand = "fixture"\n')
    assert capability() == "ready"
    config.unlink()
    assert capability() == "config_unrestorable"

    tools = server._child_tools_module()
    browser_available = [True]

    def browser():
        if not browser_available[0]:
            raise tools.ToolsError("Temporary browser unavailable")
        return {"command": "npx"}, []

    monkeypatch.setattr(tools, "_temporary_browser_runtime", lambda *_: browser())
    private_json(tools_record, {"version": 1, "base": "default", "tools": {"browser_mode": "temporary"}})
    assert capability() == "ready"
    browser_available[0] = False
    assert capability() == "config_unrestorable"


def test_retired_codex_archive_matches_uncached_and_rechecks_corruption(mixed_roster, http, monkeypatch):
    _, runtime, _, _, names = mixed_roster({"codex-cli": 1}, running=0)
    name = names["codex-cli"][0]
    index = json.loads((runtime / "session_index" / "1.json").read_text())
    plain = Path(index["transcript_path"])
    archive = plain.with_suffix(".jsonl.zst")
    archive.write_bytes(_compress(plain.read_bytes()))
    plain.unlink()
    initial = http()
    row = named_rows(initial)[name]
    assert row["transcript_path"] == str(archive)
    assert row["resume_capability"] == "ready"
    assert http() == initial
    with monkeypatch.context() as uncached:
        uncached.setattr(server._VersionedDisplayCache, "get", lambda self, key, version, build: build())
        assert http() == initial
    archive.write_bytes(archive.read_bytes()[:-1])
    row = named_rows(http())[name]
    assert row["history_binding_reason_code"] == "compressed_history_invalid"
    assert row["resume_capability"] == "compressed_history_invalid"


def test_stopped_gemini_rechecks_workspace_and_global_mcp(mixed_roster, http, monkeypatch):
    _, runtime, _, _, names = mixed_roster({"antigravity": 1}, running=0)
    name = names["antigravity"][0]
    home = runtime / "fixture-home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    config = home / ".gemini" / "config" / "mcp_config.json"
    config.parent.mkdir(parents=True)

    def row():
        return named_rows(http())[name]

    assert row()["resume_capability"] == "ready"
    private_json(config, {"mcpServers": {"cua-driver": {"command": sys.executable}}})
    assert row()["resume_capability"] == "config_unrestorable"
    config.unlink()
    assert row()["resume_capability"] == "ready"

    workspace = runtime / "gemini-workspace"
    workspace.mkdir()
    state = runtime / "child-agents" / f"{name}.json"
    saved = json.loads(state.read_text())
    saved["gemini_launch"].update(cwd=str(workspace), workspace_file_id=[workspace.stat().st_dev, workspace.stat().st_ino])
    private_json(state, saved)
    assert row()["cwd"] == str(workspace)
    assert row()["resume_capability"] == "ready"
    workspace.rename(workspace.with_name("former-workspace"))
    workspace.mkdir()
    current = row()
    assert current["resume_capability"] == "config_unrestorable"
    assert current["permission_resume_supported"] is False


def test_stopped_legacy_claude_refreshes_mail_ownership_and_schema(mixed_roster, http, monkeypatch):
    db, runtime, _, _, names = mixed_roster({"claude-code": 1}, running=0)
    name = names["claude-code"][0]
    with sqlite3.connect(db) as con:
        con.execute("ALTER TABLE agents ADD COLUMN registration_token TEXT")
        con.execute("UPDATE agents SET registration_token='fixture-token'")
    private_json(runtime / "child-agents" / f"{name}.json",
                 {"agent_name": name, "project_key": str(runtime.parent), "registration_token": "fixture-token"})
    parameters = {"name"}
    monkeypatch.setattr(server, "_MCP_TOOL_PARAMETER_CACHE", {})
    monkeypatch.setattr(server, "_mcp_jsonrpc", lambda method, _: {
        "ok": method == "tools/list",
        "result": {"tools": [{"name": "register_agent",
                              "inputSchema": {"properties": dict.fromkeys(parameters, {})}}]},
    })

    def row():
        return named_rows(http())[name]

    assert row()["mail_reason"] == "mail_schema_unsupported"
    parameters.add("existing_agent_id")
    assert row()["resume_mode"] == "mail"
    with sqlite3.connect(db) as con:
        con.execute("UPDATE agents SET registration_token=''")
    assert row()["resume_capability"] == "credential_missing"


def enable_instance_scope(db, monkeypatch, instance="synthetic-instance"):
    project = server._project_key()
    with sqlite3.connect(db) as con:
        con.executescript("""
                CREATE TABLE mail_instances (id INTEGER PRIMARY KEY, instance_id TEXT);
                CREATE TABLE namespace_metadata (key TEXT, value TEXT);
                INSERT INTO namespace_metadata VALUES ('scope_mode', 'instance');
            """)
        con.execute("INSERT INTO mail_instances VALUES (1, ?)", (instance,))
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", server._SCOPE_API["InstanceScope"](
        project, frozenset(), instance))


@pytest.mark.parametrize("program", ["claude-code", "antigravity", "dsh", "hermes"])
def test_pending_launch_is_not_a_conversation(roster_world, http, monkeypatch, program):
    db, runtime, _, sessions = roster_world(0, running=1)
    enable_instance_scope(db, monkeypatch)
    name, = sessions
    with sqlite3.connect(db) as con:
        con.execute("UPDATE agents SET program=?", (program,))
    session = sessions[name]
    session.update(session_id="$12", pane_pid=1234)
    monkeypatch.setattr(server, "_agent_process_alive", lambda *_: True)
    receipt = runtime / "session_index/1.json"
    original = receipt.read_bytes()
    receipt.unlink()
    path = runtime / "child-agents" / f"{name}.json"
    path.parent.chmod(0o700)
    identity = dict(agent_name=name, agent_id=1, program=program, project_key=server._project_key())
    marker = "a"*32
    launch = dict(identity, schema_version=1, binding_conflicted=False, launch_id=marker)
    state = dict(identity, launch_origin="child", schema_version=1)
    key = "AGENTSTACK_PANE_LAUNCH_ID"
    local = {key: marker}

    def read(args):
        if args == ["show-environment", "-t", "$12", key] and key in local:
            return f"{key}={local[key]}\n"
        return ""

    monkeypatch.setattr(server, "_tmux", read)
    def live():
        _clear_roster_caches()
        return named_rows(http("/api/agents?scope=live"))

    assert name not in live()
    for change in [dict(agent_id=2), dict(project_key="/elsewhere"), dict(program="codex-cli"),
                   dict(agent_name="Other"), dict(launch_id="b"*32), dict(binding_conflicted=True),
                   dict(schema_version=True), {}]:
        path.write_text(json.dumps(dict(state, pane_launch={**launch, **change})))
        path.chmod(0o600)
        if change:
            assert name not in live()
    row = live()[name]
    assert row["category"] == "agent" and row["running"] and row["mail_agent_id"] == 1
    assert row["history_binding"] == "unbound" and not row.get("transcript_path")
    assert row.get("access_mode") != "full"
    session["pane_launch_id"] = marker  # tmux formats alone can see a global value
    local.clear()
    assert name not in live()
    if program == "claude-code":
        monkeypatch.setattr(server, "_tmux_run", lambda *a, **kw: SimpleNamespace(
            returncode=1, stderr="unknown variable: AGENTSTACK_CLAUDE_LAUNCH_ID"))
        assert server._claude_live_default_tools(session, state)["base"] == "default"
        receipt.write_bytes(original)
        assert live()[name]["history_binding"] == "bound"


@pytest.mark.parametrize("commit", [None, "a" * 40])
def test_worktrees_mail_capability_without_agents(roster_world, http, monkeypatch, commit):
    monkeypatch.setattr(server, "INSTALLED_COMMIT", commit)
    roster_world(0, running=0)
    live = http("/api/agents?scope=live")
    assert live["agents"] == [] and live["worktrees_mail_v1"] is True
    assert live.get("telemetry_commit") == commit
    assert ("telemetry_commit" in live) == bool(commit)
    full = http("/api/agents")
    assert "worktrees_mail_v1" not in full and "telemetry_commit" not in full


def test_live_formats_only_visible_models_and_preserves_response_bytes(roster_world):
    from unittest.mock import patch

    roster_world(30, running=2)
    eager = server._AgentsAnswer(30)
    with patch.object(server, "_agent_model_fields", wraps=server._agent_model_fields) as fields, \
         patch.object(server, "_display_model", wraps=server._display_model) as display:
        answer = server._AgentsAnswer(30, live_first=True)
        assert answer.body("live") == eager.body("live")
        assert fields.call_count == 2
        assert display.call_count <= 4
    # A full follower already inserts observed_active before card metadata.
    assert json.loads(answer.body("")) == json.loads(eager.body(""))

    switching = server._AgentsAnswer(30, live_first=True)
    with server._kept_in_roster("Worker0001"):
        promoted = named_rows(json.loads(switching.body("live")))["Worker0001"]
    original = named_rows(json.loads(eager.body("")))["Worker0001"]
    for key in ("model", "model_raw", "provider", "ctx_window"):
        assert promoted[key] == original[key]


def test_instance_live_poll_defers_history_without_losing_full_card_fields(roster_world, http, monkeypatch):
    db, runtime, transcripts, _ = roster_world(2, running=1)
    rollout = transcripts / "rollout.jsonl"
    install_codex_history(db, runtime, rollout)
    enable_instance_scope(db, monkeypatch)
    real_binding = server._history_binding_fields
    checked = []

    def record_binding(row, **options):
        checked.append(row["name"])
        return real_binding(row, **options)

    monkeypatch.setattr(server, "_history_binding_fields", record_binding)
    live = http("/api/agents?scope=live")
    assert checked == ["Worker0002"]
    assert list(named_rows(live)) == ["Worker0002"]
    assert live["retired"] == ["Worker0000"]
    assert "project_key" not in live["agents"][0]

    # A full follower can still enrich a snapshot captured for a live poll.
    answer = server._AgentsAnswer(server.HISTORY_DAYS_DEFAULT, live_first=True)
    full = json.loads(answer.body(""))
    stopped = named_rows(full)["Worker0001"]
    assert stopped["transcript_path"] == str(rollout)
    assert stopped["parent_state"] == "top"
    assert stopped["cwd"] == str(runtime.parent)
    assert all("project_key" not in row for row in full["agents"])


@pytest.mark.parametrize("instance", [False, True])
def test_warm_roster_matches_uncached_through_resume_and_name_reuse(roster_world, http, monkeypatch, instance):
    db, runtime, transcripts, sessions = roster_world(3, running=1)
    install_codex_history(db, runtime, transcripts / "rollout.jsonl")
    if instance:
        enable_instance_scope(db, monkeypatch)

    def compare():
        rows = server.build_agents()
        full = http()
        live = http("/api/agents?scope=live")
        rotation = http("/api/agents?scope=live", rotation=True)
        assert rotation == {**live, "context_rotation_evidence_version": 1}
        with monkeypatch.context() as uncached:
            uncached.setattr(server._VersionedDisplayCache, "get", lambda self, key, version, build: build())
            assert server.build_agents() == rows
            assert http() == full
            assert http("/api/agents?scope=live") == live
            assert http("/api/agents?scope=live", rotation=True) == rotation
        return named_rows(full)

    cold = server.build_agents()
    assert server.build_agents() == cold
    rows = compare()
    assert rows["Worker0000"]["category"] == "retired"
    assert rows["Worker0001"]["category"] == "gone"
    assert rows["Worker0001"]["history_binding"] == "bound"
    assert rows["Worker0003"]["running"] is True

    with sqlite3.connect(db) as con:
        con.execute("UPDATE agents SET retired_at=NULL WHERE id=1")
    sessions["Worker0000"] = dict(sessions["Worker0003"], session_id="$2")
    assert compare()["Worker0000"]["act_state"] == "work"

    sessions.pop("Worker0000")
    with sqlite3.connect(db) as con:
        con.execute("UPDATE agents SET id=42, task_description='New owner' WHERE id=1")
    current = compare()["Worker0000"]
    assert current["task"] == "New owner"
    assert current["category"] == "gone" and current["transcript_path"] is None


def test_history_edits_appear_on_the_next_http_request(roster_world, http):
    _, runtime, transcripts, _ = roster_world(2, running=0)
    name = "Worker0000"
    state = runtime / "child-agents" / f"{name}.json"
    record = {"agent_id": 1, "agent_name": name, "program": "claude-code",
              "project_key": server._project_key(), "launch_origin": "child", "parent_agent": "ParentOne"}
    private_json(state, record)
    annotation = runtime / "annotations.json"
    private_json(annotation, {name: {"role": "First"}})
    transcript = sorted(transcripts.glob("*.jsonl"))[0]
    assert named_rows(http())[name]["parent_agent"] == "ParentOne"
    assert named_rows(http())[name]["annot"]["role"] == "First"

    # A replacement can have exactly the same size and nanosecond mtime.
    def replace(path, update):
        info = path.stat()
        replacement = path.with_suffix(".new")
        private_json(replacement, update)
        assert replacement.stat().st_size == info.st_size
        os.utime(replacement, ns=(info.st_atime_ns, info.st_mtime_ns))
        replacement.replace(path)

    replace(state, {**record, "parent_agent": "ParentTwo"})
    assert named_rows(http())[name]["parent_agent"] == "ParentTwo"
    replace(annotation, {name: {"role": "Next!"}})
    assert named_rows(http())[name]["annot"]["role"] == "Next!"
    with transcript.open("a") as handle:
        handle.write(json.dumps({"type": "assistant", "sessionId": transcript.stem,
                                 "message": {"model": "claude-opus-5-5"}}) + "\n")
    updated = named_rows(http())[name]
    assert updated["parent_agent"] == "ParentTwo"
    assert updated["annot"]["role"] == "Next!"
    assert updated["model_id"] == "claude-opus-5-5"

    transcript.write_text('{"type":"user","sessionId":"wrong-owner"}\n')
    assert named_rows(http())[name]["history_binding_reason_code"] == "id_mismatch"


def test_codex_binding_rechecks_the_transcript_after_an_in_place_edit(roster_world, http):
    db, runtime, transcripts, _ = roster_world(2, running=0)
    target = transcripts / "rollout.jsonl"
    install_codex_history(db, runtime, target)
    assert named_rows(http())["Worker0001"]["history_binding"] == "bound"
    assert named_rows(http())["Worker0001"]["history_binding"] == "bound"
    before = target.stat()
    header = json.loads(target.read_text())
    header["payload"]["id"] = "9" + header["payload"]["id"][1:]
    target.write_text(json.dumps(header) + "\n")
    assert target.stat().st_size == before.st_size
    os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert named_rows(http())["Worker0001"]["history_binding"] == "unconfirmed"


def test_rotation_reads_gone_child_lineage_only_with_a_candidate(roster_world, http, monkeypatch):
    db, runtime, _, _ = roster_world(2, running=1)
    name = "Worker0001"
    parent = "Worker0002"
    private_json(runtime / "child-agents" / f"{name}.json", {
        "agent_id": 2, "agent_name": name, "program": "claude-code", "parent_agent": parent,
        "project_key": server._project_key(), "launch_origin": "child",
    })
    candidates = set()
    parent_observations = []

    class LineageProbe(server.context_rotation_evidence.Evidence):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.pending.update(dict.fromkeys(candidates))

        def attach(self, rows):
            parent_observations.append({row["parent_agent"] for row in rows
                                        if row.get("parent_state") == "child" and row["category"] != "retired"})

    monkeypatch.setattr(server.context_rotation_evidence, "Evidence", LineageProbe)
    path = "/api/agents?scope=live"
    http(path, rotation=True)
    assert parent_observations[-1] == set()
    candidates.add(parent)
    http(path, rotation=True)
    assert parent_observations[-1] == {parent}
    with sqlite3.connect(db) as con:
        con.execute("UPDATE agents SET retired_at=last_active_ts WHERE id=2")
    assert name in http(path, rotation=True)["retired"]
    assert parent_observations[-1] == set()


def observe_queued_requests(reuse, monkeypatch):
    arrived = threading.Semaphore(0)
    wait = reuse._ready.wait

    def note_wait(*, timeout):
        arrived.release()
        return wait(timeout=timeout)

    monkeypatch.setattr(reuse._ready, "wait", note_wait)
    return arrived


@pytest.mark.parametrize("rotation", [False, True])
def test_simultaneous_http_requests_share_one_queued_refresh(roster_world, http, monkeypatch, rotation):
    roster_world(2)
    reuse = server._AGENTS_ROTATION_REUSE if rotation else server._AGENTS_REUSE
    build = server.build_agents
    gate, entered = threading.Event(), threading.Event()
    queued = observe_queued_requests(reuse, monkeypatch)
    counts_lock = threading.Lock()
    running = peak = calls = 0

    def slow_build(*args, **kwargs):
        nonlocal running, peak, calls
        with counts_lock:
            running += 1
            peak = max(peak, running)
            calls += 1
            revision = calls
        try:
            if revision == 1:
                entered.set()
                assert gate.wait(8)
            rows = build(*args, **kwargs)
            for row in rows:
                if row["running"]:
                    row["fixture_capture"] = revision
            return rows
        finally:
            with counts_lock:
                running -= 1

    monkeypatch.setattr(server, "build_agents", slow_build)
    path = "/api/agents?scope=live" if rotation else "/api/agents"
    with ThreadPoolExecutor(max_workers=8) as pool:
        first = pool.submit(http, path, rotation=rotation)
        try:
            assert entered.wait(5)
            requests = [pool.submit(http, path, rotation=rotation) for _ in range(7)]
            assert all(queued.acquire(timeout=5) for _ in requests)
            assert calls == 1
        finally:
            gate.set()
        payloads = [request.result(timeout=8) for request in requests]
        assert first.result(timeout=8)["agents"][0]["fixture_capture"] == 1
    assert peak == 1 and calls == 2
    assert all(payload == payloads[0] for payload in payloads)
    assert payloads[0]["agents"][0]["fixture_capture"] == 2
    assert not reuse._queues

    assert http(path, rotation=rotation)["agents"][0]["fixture_capture"] == 3


@contextmanager
def hold_first_roster(http, monkeypatch, *, rotation=False):
    reuse = server._AGENTS_ROTATION_REUSE if rotation else server._AGENTS_REUSE
    queued = observe_queued_requests(reuse, monkeypatch)
    build = server.build_agents
    gate, entered = threading.Event(), threading.Event()

    def hold_first(*args, **kwargs):
        rows = build(*args, **kwargs)
        if not entered.is_set():
            entered.set()
            assert gate.wait(8)
        return rows

    monkeypatch.setattr(server, "build_agents", hold_first)
    path = "/api/agents?scope=live" if rotation else "/api/agents"
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(http, path, rotation=rotation)

        def read_current():
            current = pool.submit(http, path, rotation=rotation)
            assert queued.acquire(timeout=5)
            assert not current.done()
            gate.set()
            return current.result(timeout=5)

        try:
            assert entered.wait(5)
            yield read_current
        finally:
            gate.set()
        first.result(timeout=8)
    assert not reuse._queues


def test_mail_commit_opens_a_fresh_flight_while_an_old_reader_is_waiting(roster_world, http, monkeypatch):
    db, _, _, _ = roster_world(1, running=0)
    with hold_first_roster(http, monkeypatch) as read_current:
        with sqlite3.connect(db) as con:
            con.execute("UPDATE agents SET id=42, task_description='Replacement' WHERE id=1")
        row = named_rows(read_current())["Worker0000"]
        assert row["task"] == "Replacement" and row["transcript_path"] is None


def test_symlinked_mail_db_tracks_commits_to_the_physical_wal(roster_world, http, monkeypatch):
    db, _, _, _ = roster_world(1, running=0)
    alias = db.with_name("mail-alias.sqlite3")
    alias.symlink_to(db)
    monkeypatch.setattr(server, "DB_PATH", str(alias))
    with closing(sqlite3.connect(db)) as writer:
        assert writer.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("UPDATE agents SET task_description='Before commit' WHERE id=1")
        writer.commit()
        with hold_first_roster(http, monkeypatch) as read_current:
            db_version = server.file_version(db)
            wal = db.with_name(db.name + "-wal")
            wal_version = server.file_version(wal)
            assert wal_version is not None and not alias.with_name(alias.name + "-wal").exists()
            writer.execute("UPDATE agents SET id=42, task_description='Committed to WAL' WHERE id=1")
            writer.commit()
            assert server.file_version(db) == db_version
            assert server.file_version(wal) != wal_version
            row = named_rows(read_current())["Worker0000"]
            assert row["task"] == "Committed to WAL" and row["transcript_path"] is None


@pytest.mark.parametrize("source", ["child state", "annotation"])
def test_retained_metadata_edit_opens_a_fresh_flight(roster_world, http, monkeypatch, source):
    _, runtime, _, _ = roster_world(1, running=0)
    name = "Worker0000"
    if source == "child state":
        path = runtime / "child-agents" / f"{name}.json"
        record = {"agent_id": 1, "agent_name": name, "program": "claude-code",
                  "project_key": server._project_key(), "launch_origin": "child", "parent_agent": "ParentOne"}
    else:
        path = runtime / "annotations.json"
        record = {name: {"role": "ParentOne"}}
    private_json(path, record)

    with hold_first_roster(http, monkeypatch) as read_current:
        before = path.stat()
        path.write_text(path.read_text().replace("ParentOne", "ParentTwo"))
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        after = path.stat()
        assert (after.st_ino, after.st_size, after.st_mtime_ns) == (before.st_ino, before.st_size, before.st_mtime_ns)
        row = named_rows(read_current())[name]
        assert (row["parent_agent"] if source == "child state" else row["annot"]["role"]) == "ParentTwo"


@pytest.mark.parametrize("rotation", [False, True])
def test_pane_exit_opens_a_fresh_flight(roster_world, http, monkeypatch, native_default, rotation):
    _, _, _, sessions = roster_world(0, running=1)
    binary, socket, _, _ = native_default
    name = "Worker0000"
    socket.parent.mkdir(mode=0o700)

    def tmux(*args):
        return subprocess.run([binary, "-S", str(socket), *args], check=True, capture_output=True, timeout=5)

    # Keep the same server and socket after the agent's pane disappears.
    tmux("new-session", "-d", "-s", "FixtureKeep", "/bin/sleep", "30")
    tmux("new-session", "-d", "-s", name, "/bin/sleep", "30")
    monkeypatch.setattr(server, "_display_tmux_state", lambda: sessions if name in server.tmux_state() else {})
    assert name in server.tmux_state()
    with hold_first_roster(http, monkeypatch, rotation=rotation) as read_current:
        tmux("kill-pane", "-t", name)
        assert set(server.tmux_state()) == {"FixtureKeep"}
        rows = named_rows(read_current())
        if rotation:
            assert name not in rows
        else:
            assert rows[name]["running"] is False and rows[name]["category"] == "gone"


@pytest.mark.parametrize("rotation", [False, True])
def test_queued_refresh_observes_activity_changes_in_the_same_pane(roster_world, http, monkeypatch, rotation):
    read_runtime = server._roster_runtime
    roster_world(0, running=1)
    screen = ["work"]
    monkeypatch.setattr(server, "_roster_runtime", read_runtime)
    monkeypatch.setattr(server, "_rt_cache", {})
    monkeypatch.setattr(server, "_runtime_screen", lambda *_: screen[0])
    monkeypatch.setattr(server, "_runtime_activity", lambda text, **_: (text, ""))
    with hold_first_roster(http, monkeypatch, rotation=rotation) as read_current:
        screen[0] = "wait"
        assert read_current()["agents"][0]["act_state"] == "wait"


def test_late_request_gets_new_transcript_and_activity_during_old_delivery(roster_world, http, monkeypatch):
    read_runtime = server._roster_runtime
    _, _, transcripts, _ = roster_world(1, running=1)
    screen = ["work"]
    monkeypatch.setattr(server, "_roster_runtime", read_runtime)
    monkeypatch.setattr(server, "_rt_cache", {})
    monkeypatch.setattr(server, "_runtime_screen", lambda *_: screen[0])
    monkeypatch.setattr(server, "_runtime_activity", lambda text, **_: (text, ""))
    prior_body = server._AgentsAnswer.body
    entered, release = threading.Event(), threading.Event()

    def hold_delivery(answer, *args, **kwargs):
        body = prior_body(answer, *args, **kwargs)
        if not entered.is_set():
            entered.set()
            assert release.wait(8)
        return body

    monkeypatch.setattr(server._AgentsAnswer, "body", hold_delivery)
    transcript = sorted(transcripts.glob("*.jsonl"))[0]
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(http)
        try:
            assert entered.wait(5)
            screen[0] = "wait"
            transcript.write_text('{"type":"user","sessionId":"another-session"}\n')
            current = named_rows(pool.submit(http).result(timeout=5))
            assert current["Worker0001"]["act_state"] == "wait"
            assert current["Worker0000"]["history_binding_reason_code"] == "id_mismatch"
        finally:
            release.set()
        previous = named_rows(first.result(timeout=5))
        assert previous["Worker0001"]["act_state"] == "work"
        assert previous["Worker0000"]["history_binding_reason_code"] == "bound"
    assert not server._AGENTS_REUSE._queues


def test_queued_capture_recovers_from_timeout_and_leader_error(monkeypatch):
    reuse = server._RosterReuse()
    key = ("agents", 30)
    entered, release = threading.Event(), threading.Event()
    queued = observe_queued_requests(reuse, monkeypatch)

    def fail():
        entered.set()
        assert release.wait(8)
        raise ValueError("fixture capture failed")

    with ThreadPoolExecutor(max_workers=2) as pool:
        deadline = time.monotonic() + 8
        first = pool.submit(reuse.capture, key, fail, deadline=deadline)
        try:
            assert entered.wait(5)
            with pytest.raises(server._DisplayBusy):
                reuse.capture(key, lambda: pytest.fail("timed out capture started"), deadline=time.monotonic() + .05)
            assert queued.acquire(timeout=5)
            second = pool.submit(reuse.capture, key, lambda: "new observation", deadline=deadline)
            assert queued.acquire(timeout=5)
            reuse.invalidate()
            assert not second.done()
        finally:
            release.set()
        with pytest.raises(ValueError, match="fixture capture failed"):
            first.result(timeout=5)
        assert second.result(timeout=5) == (1, "new observation")
    assert not reuse._queues


NEUTRAL_POSTS = {"/api/wsl-anchor/lease": {"id": "fixturepage1"},
                 "/api/jserr": {"where": "fixture", "msg": "synthetic"}}


def test_post_reuses_only_unchanged_stopped_cards(mixed_roster, http, monkeypatch):
    db, _, _, sessions, names = mixed_roster(
        dict.fromkeys(("claude-code", "codex-cli", "dsh", "hermes", "antigravity"), 3), running=1)
    built, card = set(), server._agent_card_fields

    def record(row, *args, **kwargs):
        built.add(row["name"])
        return card(row, *args, **kwargs)

    monkeypatch.setattr(server, "_agent_card_fields", record)
    name = names["claude-code"][0]
    live = next(iter(sessions))
    before = named_rows(http())

    def after_post(role):
        built.clear()
        assert http("/api/annotate", body={"name": name, "role": role, "group": role})["ok"]
        rows = named_rows(http())
        assert rows[name]["annot"]["role"] == rows[name]["annot"]["group"] == role
        assert live in built
        assert built <= {live, name}
        return rows[name]

    def update(statement):
        with closing(sqlite3.connect(db)) as con, con:
            # The fixture DB shares the native agents' cwd. A disk journal
            # would change that directory's version on every write.
            con.execute("PRAGMA journal_mode=MEMORY")
            con.execute(statement, (name,))

    assert after_post("Review")["category"] == "retired"
    update("UPDATE agents SET retired_at=NULL WHERE name=?")
    sessions[name] = dict(sessions[live], session_id="$9")
    assert after_post("Resume")["running"]
    sessions.pop(name)
    update("UPDATE agents SET retired_at=last_active_ts WHERE name=?")
    assert after_post("Retire")["category"] == "retired"
    update("UPDATE agents SET id=99, task_description='New owner' WHERE name=?")
    current = after_post("Reused")
    assert current["task"] == "New owner"
    assert before[name]["transcript_path"] and current["transcript_path"] is None
    update("UPDATE agents SET name='Renamed' WHERE name=?")
    assert http("/api/annotate", body={"name": "Renamed", "role": "New"})["ok"]
    renamed = named_rows(http())
    assert name not in renamed and renamed["Renamed"]["annot"]["role"] == "New"


@pytest.mark.parametrize("path", NEUTRAL_POSTS)
def test_a_post_that_changes_no_agent_keeps_the_roster_cached(mixed_roster, http, monkeypatch, path):
    db, runtime, _, _, names = mixed_roster(
        dict.fromkeys(("claude-code", "codex-cli", "dsh", "hermes", "antigravity"), 4), running=1)
    monkeypatch.setattr(server, "JS_ERROR_LOG", str(runtime / "logs" / "js-errors.log"))
    monkeypatch.setitem(server._WSL_ANCHOR, "controller",
                        SimpleNamespace(dir=runtime / "wsl-anchor", wake=threading.Event()))
    built, card = [], server._agent_card_fields

    def record(row, *args, **kwargs):
        built.append(row["name"])
        return card(row, *args, **kwargs)

    monkeypatch.setattr(server, "_agent_card_fields", record)

    def roster():
        built.clear()
        return named_rows(http())

    def post():
        assert http(path, body=NEUTRAL_POSTS[path], expected_status=200)["ok"]

    roster()
    before = roster()
    uncached = set(built)
    stopped = set(sum(names.values(), []))
    assert not stopped & uncached
    post()
    assert roster() == before and set(built) == uncached

    # Changes made around such a POST still reach the next answer.
    name = names["claude-code"][0]
    assert server._write_annotation(name, role="Changed role")["ok"]
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("UPDATE agents SET task_description='Changed task', retired_at=NULL WHERE name=?", (name,))
    (runtime / f"agent_token_{name}").unlink()
    post()
    after = roster()
    assert after[name]["annot"]["role"] == "Changed role"
    assert (after[name]["task"], after[name]["category"]) == ("Changed task", "gone")
    assert after[name] != before[name] and name in built
    _clear_roster_caches()
    assert roster() == after


@pytest.mark.parametrize("path", ["/api/jump", "/api/kill", "/api/exit", "/api/annotate", "/api/agent-role",
                                  "/api/spawn", "/api/reactivate", "/api/connection-efforts",
                                  "/api/browser-prefs", "/api/peer-style", "/api/unknown"])
def test_every_other_post_still_invalidates_the_roster_answer(http, monkeypatch, path):
    calls = []
    monkeypatch.setattr(server, "invalidate_display_reuse", lambda: calls.append(1))
    try:
        # An invalid body is refused before the operation, and still counts.
        http(path, body=[])
    except HTTPError as error:
        assert error.code >= 400
    assert calls


def test_worktree_translation_post_keeps_the_roster_cached(http, monkeypatch):
    calls = []
    monkeypatch.setattr(server, "invalidate_display_reuse", lambda: calls.append(1))
    with pytest.raises(HTTPError) as error:
        http("/api/worktrees/translate", body=[])
    assert error.value.code == 403
    assert not calls


def test_stopped_rows_stay_cached_when_the_running_codex_catalog_changes(mixed_roster, monkeypatch):
    db, _, _, sessions, names = mixed_roster(
        dict.fromkeys(("claude-code", "codex-cli", "dsh", "hermes", "antigravity"), 4), running=1)
    pane = next(iter(sessions))
    with closing(sqlite3.connect(db)) as con, con:
        con.execute("UPDATE agents SET program='codex-cli' WHERE name=?", (pane,))
    monkeypatch.setattr(server, "_tmux_row_state", lambda *_: ("codex-cli", "agent", True, None))
    label, catalog, built = ["GPT-9.1 Fixture"], [], []
    monkeypatch.setattr(server, "_roster_runtime", lambda *_: {"act_state": "work", "codex_card_model": label[0]})
    monkeypatch.setattr(server.codex_models, "discover_models", lambda *_: dict.fromkeys(catalog))
    for attribute in ("_agent_card_fields", "_resume_capability_for_row"):
        def record(*args, build=getattr(server, attribute), **kwargs):
            built.append(args[0] if isinstance(args[0], str) else args[0]["name"])
            return build(*args, **kwargs)
        monkeypatch.setattr(server, attribute, record)

    def roster():
        built.clear()
        return named_rows(json.loads(server._AgentsAnswer(30).body("")))

    roster()
    roster()
    uncached = set(built)
    # The pane hides its model line, then the shared Codex cache gains the model.
    for shown, models, expected in ((None, [], None), ("GPT-9.1 Fixture", ["gpt-9.1-fixture"], "gpt-9.1-fixture"),
                                    ("GPT-9.1 Fixture", ["gpt-9.2-fixture"], None)):
        label[0], catalog[:] = shown, models
        cached = roster()
        assert set(built) == uncached
        assert cached[pane]["model_id"] == expected
        _clear_roster_caches()
        assert roster() == cached
        assert set(sum(names.values(), [])) <= set(built)
        roster()


# Pull requests run this file on Ubuntu only, so the macOS branches are checked there too.
@pytest.mark.parametrize("platform", sorted({sys.platform, "darwin"}))
def test_six_hundred_stopped_agents_reuse_cards_and_read_settings_once(roster_world, monkeypatch, caplog, platform):
    _, runtime, _, _ = roster_world(600)
    monkeypatch.setattr(sys, "platform", platform)
    _clear_roster_caches()
    card = server._agent_card_fields
    calls = []

    def count_card(row, *args, **kwargs):
        calls.append(row["running"])
        return card(row, *args, **kwargs)

    tools = server._child_tools_module()
    load_settings = tools._load_claude_settings
    config_reads = []

    def count_settings(path):
        config_reads.append(path)
        return load_settings(path)

    monkeypatch.setattr(server, "_agent_card_fields", count_card)
    monkeypatch.setattr(tools, "_load_claude_settings", count_settings)
    with caplog.at_level(logging.DEBUG):
        start = time.perf_counter()
        cold = json.loads(server._AgentsAnswer(30).body(""))
        cold_elapsed = time.perf_counter() - start
        assert len(cold["agents"]) == 608 and calls.count(False) == 600
        # Every platform needs the MCP definitions for the resume forecast: one read for all 600.
        assert config_reads == [os.environ["AGENTSTACK_CLAUDE_JSON"]]

        warm_elapsed = []
        for i in range(3):
            calls.clear()
            config_reads.clear()
            private_json(runtime / "child-agents" / f"Unrelated{i}.json", {})
            start = time.perf_counter()
            assert json.loads(server._AgentsAnswer(30).body("")) == cold
            warm_elapsed.append(time.perf_counter() - start)
            assert calls == [True] * 8
            # The parsed settings are shared by file version across builds.
            assert not config_reads

        rotation_elapsed = []
        for _ in range(3):
            calls.clear()
            start = time.perf_counter()
            rotation = json.loads(server._AgentsAnswer(30, live_first=True, rotation=True).body("live"))
            rotation_elapsed.append(time.perf_counter() - start)
            assert len(rotation["agents"]) == 8 and len(rotation["retired"]) == 540
            assert calls == [True] * 8

    assert min(warm_elapsed) < min(0.6, cold_elapsed * 0.8)
    # Compare best of three with best of three: one slow sample on a shared runner is not a regression.
    assert min(rotation_elapsed) < min(warm_elapsed)
    if os.environ.get("ORRERY_PROFILE_AGENTS") == "1":
        for message in caplog.messages:
            if "/api/agents refresh" in message:
                print(message)
        print(f"cold={cold_elapsed * 1000:.1f}ms warm={min(warm_elapsed) * 1000:.1f}ms "
              f"rotation={min(rotation_elapsed) * 1000:.1f}ms")
        with cProfile.Profile() as profile:
            server._AgentsAnswer(30).body("")
        pstats.Stats(profile).strip_dirs().sort_stats("cumulative").print_stats(36)


def test_stopped_bindings_reuse_and_refresh_when_files_or_wal_change(mixed_roster, http, monkeypatch):
    """Stopped bindings reuse on unchanged files and refresh when files or SQLite WAL change."""
    _, runtime, _, _, names = mixed_roster(
        {"claude-code": 1, "codex-cli": 1, "dsh": 1, "hermes": 1, "antigravity": 1}, running=1)
    claude_name = names["claude-code"][0]
    codex_name = names["codex-cli"][0]
    dsh_name = names["dsh"][0]
    hermes_name = names["hermes"][0]
    agy_name = names["antigravity"][0]

    initial = named_rows(http())
    for n in (claude_name, codex_name, dsh_name, hermes_name, agy_name):
        assert initial[n]["history_binding"] == "bound"

    # Warm pass: stopped-row bindings must be reused without invoking provider binders.
    calls = []
    for mod, attr in (
        (server.dsh_history, "binding"),
        (server.hermes_history, "history_binding"),
        (server.agy_history, "binding"),
        (server, "_claude_history_binding"),
        (server, "_codex_history_binding"),
    ):
        real = getattr(mod, attr)

        def wrap(fn, label):
            def inner(*args, **kwargs):
                calls.append(label)
                return fn(*args, **kwargs)
            return inner

        monkeypatch.setattr(mod, attr, wrap(real, attr))

    warm = named_rows(http())
    assert warm == initial
    # Only the 1 running claude-code agent should re-bind; none of the 5 stopped providers.
    assert calls == ["_claude_history_binding"]

    # 1. Hermes: modifying state.db via WAL (without replacing state.db) must invalidate immediately.
    hermes_db = Path(initial[hermes_name]["transcript_path"])
    with sqlite3.connect(hermes_db) as con:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA wal_autocheckpoint=0")
        con.execute("DELETE FROM sessions")
        con.commit()
    assert named_rows(http())[hermes_name]["history_binding"] == "unbound"

    # Restoring the session via WAL re-binds on the next refresh.
    with sqlite3.connect(hermes_db) as con:
        con.execute("PRAGMA wal_autocheckpoint=0")
        con.execute("INSERT INTO sessions VALUES (?, 'cli')", (initial[hermes_name]["history_session_id"],))
        con.commit()
    assert named_rows(http())[hermes_name]["history_binding"] == "bound"

    # 2. DSH: adding a conflict file invalidates; removing it re-binds.
    dsh_launch = json.loads((runtime / "dsh-history" / f"{dsh_name}.json").read_text())
    conflict = Path(dsh_launch["state_dir"]) / f"dsh-history-{dsh_launch['launch_id']}.conflict"
    conflict.write_text("{}\n")
    assert named_rows(http())[dsh_name]["history_binding_reason_code"] == "session_conflict"
    conflict.unlink()
    assert named_rows(http())[dsh_name]["history_binding"] == "bound"

    # 3. Claude: adding a competing self receipt in session_index invalidates immediately.
    claude_receipt = json.loads((runtime / "session_index" / "1.json").read_text())
    competing = runtime / "session_index" / "9999.json"
    private_json(competing, {**claude_receipt, "agent_id": 9999, "agent_name": "Rival", "registered_by": "Rival"})
    assert named_rows(http())[claude_name]["history_binding"] == "unbound"
    competing.unlink()
    assert named_rows(http())[claude_name]["history_binding"] == "bound"

    # 4. Codex: removing the rollout transcript updates the binding immediately; restoring re-binds.
    codex_transcript = Path(initial[codex_name]["transcript_path"])
    codex_backup = codex_transcript.read_text()
    codex_transcript.unlink()
    assert named_rows(http())[codex_name]["history_binding"] != "bound"
    codex_transcript.write_text(codex_backup)
    assert named_rows(http())[codex_name]["history_binding"] == "bound"

    # 5. Antigravity: emptying the transcript invalidates; restoring re-binds.
    agy_transcript = Path(initial[agy_name]["transcript_path"])
    agy_backup = agy_transcript.read_text()
    agy_transcript.write_text("")
    assert named_rows(http())[agy_name]["history_binding"] == "unbound"
    agy_transcript.write_text(agy_backup)
    assert named_rows(http())[agy_name]["history_binding"] == "bound"


def test_cached_full_and_live_match_uncached_agents(mixed_roster, http):
    """Both full and scope=live payloads match an uncached build exactly."""
    mixed_roster({"claude-code": 2, "codex-cli": 2, "dsh": 2, "hermes": 2, "antigravity": 2}, running=2)
    _clear_roster_caches()
    full_cold = http()
    full_warm = http()
    assert full_warm["agents"] == full_cold["agents"]

    _clear_roster_caches()
    live_cold = http("/api/agents?scope=live")
    live_warm = http("/api/agents?scope=live")
    assert live_warm["agents"] == live_cold["agents"]
    live_names = [row["name"] for row in full_cold["agents"] if server._is_live_roster_row(row)]
    assert [row["name"] for row in live_warm["agents"]] == live_names


@pytest.mark.parametrize("warm", [False, True])
def test_one_named_agent_gets_the_same_row_as_in_the_whole_roster(mixed_roster, http, monkeypatch, warm):
    programs = ("claude-code", "codex-cli", "antigravity", "dsh", "hermes")
    db, runtime, _, sessions, names = mixed_roster({**dict.fromkeys(programs, 4), "selftest": 1}, running=10)
    monkeypatch.setattr(server, "_TPATH_OWNER", {})
    # Five running agents, then five that only left their terminal behind.
    left = {}
    with closing(sqlite3.connect(db)) as con, con:
        for i, name in enumerate(sorted(sessions)):
            program = programs[i % 5]
            con.execute("UPDATE agents SET program=? WHERE name=?", (program, name))
            sessions[name]["pane_pid"] = 1000 + i
            if i >= 5:
                sessions[name].update(cmd="bash")
                left[1000 + i] = name
        con.executemany("UPDATE agents SET retired_at=NULL WHERE name=?", [(names[program][2],) for program in programs])
        con.execute("INSERT INTO projects VALUES (2, '/fixture/other')")
        con.execute("INSERT INTO agents VALUES (900, 2, 'Elsewhere', 'claude-code', 'sonnet', '', '2026-01-01', "
                    "(SELECT MAX(last_active_ts) FROM agents), NULL)")
        con.execute("INSERT INTO agents SELECT 901, 2, name, 'codex-cli', 'other', 'Other project', inception_ts, "
                    "last_active_ts, retired_at FROM agents WHERE name=?", (names["dsh"][0],))
    monkeypatch.setattr(server, "_process_tree_snapshot", lambda: ({}, {}))
    monkeypatch.setattr(server, "_agent_process_alive", lambda pid, *_: pid not in left)

    full = named_rows(http())
    assert len(full) == 31
    assert {(row["program"], row["category"]) for row in full.values()} >= {
        (program, category) for program in programs for category in ("agent", "finished", "gone", "retired")}
    for name, row in full.items():
        if not warm:
            _clear_roster_caches()
        answer = http(f"/api/agents?name={name}")
        assert answer["name"] == name
        assert answer["agents"] == [row]
    assert named_rows(http()) == full  # Asking about one agent leaves the roster as it was.
    for missing in ("Elsewhere", "Worker", "worker0000", "Worker00000", "Worker%25"):
        answer = http(f"/api/agents?name={missing}")
        assert answer["agents"] == [] and "name" in answer


def test_one_named_agent_is_not_kept_waiting_by_the_whole_roster(mixed_roster, http, monkeypatch):
    names = mixed_roster({"codex-cli": 4}, running=1)[-1]["codex-cli"]
    entered, release, read = threading.Event(), threading.Event(), server._agent_card_fields

    def card(row, *args, **kwargs):
        if row["name"] == names[0]:
            entered.set()
            assert release.wait(10)
        return read(row, *args, **kwargs)

    monkeypatch.setattr(server, "_agent_card_fields", card)
    with ThreadPoolExecutor(1) as pool:
        whole = pool.submit(http)
        try:
            assert entered.wait(5)
            assert [row["name"] for row in http(f"/api/agents?name={names[2]}")["agents"]] == [names[2]]
            assert not whole.done()
        finally:
            release.set()
        assert len(whole.result()["agents"]) == 5


def test_one_named_agent_does_not_read_every_registration(mixed_roster, http, monkeypatch):
    """SQLite lets another thread run at every row, so ten whole reads side by side took seconds."""
    programs = ("claude-code", "codex-cli", "antigravity", "dsh", "hermes")
    db, _, _, sessions, names = mixed_roster(dict.fromkeys(programs, 20), running=2)
    rows = []

    class CountedRows(server._ClosingConnection):
        @property
        def row_factory(self):
            return super().row_factory

        @row_factory.setter
        def row_factory(self, factory):
            def counted(cursor, row):
                rows.append(row)
                return factory(cursor, row) if factory else row
            sqlite3.Connection.row_factory.__set__(self, counted)

    def connect():
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, factory=CountedRows)
        con.row_factory = None
        return con

    monkeypatch.setattr(server, "_db", connect)
    assert len(http()["agents"]) == 102 and len(rows) > 300
    monkeypatch.setattr(server, "tmux_state", lambda: sessions)
    for name in sessions:
        rows.clear()
        assert server.history_binding_row(name)["name"] == name
        assert len(rows) < 15, name
    for name in (*(names[program][0] for program in programs), *sessions, "Nobody"):
        rows.clear()
        assert len(http(f"/api/agents?name={name}")["agents"]) == (name != "Nobody")
        assert len(rows) < 15, name


def test_bulk_scan_yields_once_even_when_readers_keep_arriving(monkeypatch):
    calls = []
    real_wait = server.wait

    def observe(readers, *, timeout):
        calls.append((len(readers), timeout))
        return real_wait(readers, timeout=timeout)

    monkeypatch.setattr(server, "wait", observe)
    checkpoint = server._bulk_checkpoint()
    checkpoint()  # A reader may arrive after the scan has started.
    with ThreadPoolExecutor(1) as pool, server._interactive_read():
        pool.submit(checkpoint).result(timeout=2)
        for _ in range(5):
            with server._interactive_read():
                checkpoint()
    assert calls == [(1, 0.3)]


def test_a_read_of_one_registration_does_not_answer_for_another(roster_world):
    roster_world(stopped=3, running=0)
    with server._registration_batch(snapshot=server._RegistrationIndex("Worker0001")):
        assert server._batched_registrations().by_name == {"Worker0001": 2}
        assert server._agent_id_for_name("Worker0002") == 3
        assert server._resume_registration("Worker0002", None)["agent_id"] == 3
        assert server._agent_id_for_name("Worker0001") == 2


def test_stalled_turn_samples_skip_empty_tmux_and_match_full_roster(roster_world, monkeypatch):
    """_stalled_turn_samples skips when tmux is empty and matches full roster when live."""
    _, _, _, sessions = roster_world(4, running=2)
    live_name = next(iter(sessions))

    # Empty tmux: must return [] immediately without calling build_agents.
    real_build = server.build_agents
    monkeypatch.setattr(server, "tmux_state", lambda: {})
    monkeypatch.setattr(server, "build_agents", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("called")))
    assert server._stalled_turn_samples() == []

    # Non-empty tmux: uses defer_history=True and detects the exact same stalled agent as full.
    monkeypatch.setattr(server, "tmux_state", lambda: sessions)
    monkeypatch.setattr(server, "_roster_runtime", lambda name, *_: {"act_state": "wait"})
    now = server.time.time()
    monkeypatch.setattr(
        server.turn_outcome, "observe",
        lambda program, path, **kw: {"state": "stalled", "reason": "interrupted", "at": now - 5},
    )
    seen_defer = []

    def spy_build(*args, **kwargs):
        seen_defer.append(kwargs.get("defer_history"))
        return real_build(*args, **kwargs)

    monkeypatch.setattr(server, "build_agents", spy_build)
    live_samples = server._stalled_turn_samples()
    assert seen_defer == [True]
    full_samples = server._stalled_turn_samples(rows=real_build(defer_history=False))
    assert live_samples == full_samples
    assert live_name in {sample["name"] for sample in live_samples}


def test_instruction_names_scoped_for_build_agents_and_provider_stalls(roster_world, monkeypatch):
    """build_agents scopes instructions to live sessions; provider_stalls requests none."""
    _, _, _, sessions = roster_world(3, running=2)
    seen = []
    real_state = server.agentmail_state

    def spy_state(*args, **kwargs):
        seen.append(kwargs.get("instruction_names"))
        return real_state(*args, **kwargs)

    monkeypatch.setattr(server, "agentmail_state", spy_state)
    server.build_agents()
    assert seen[-1] is not None and set(seen[-1]) == set(sessions)

    seen.clear()
    monkeypatch.setattr(server, "tmux_state", lambda: sessions)
    server._provider_stall_samples([])
    assert seen == [()]


def test_remember_exact_claude_transcript_skips_redundant_invalidation(monkeypatch):
    """Repeating the same exact transcript owner does not re-invalidate resume caches."""
    monkeypatch.setattr(server, "_TPATH_CACHE", server.OrderedDict())
    monkeypatch.setattr(server, "_TPATH_OWNER", {})
    invalidated = []
    monkeypatch.setattr(server, "_invalidate_resume_capability_cache", lambda s: invalidated.append(s))
    with server._TPATH_LOCK:
        gen = server._TPATH_GENERATION
    server._remember_exact_claude_transcript("WorkerA", "/tmp/a.jsonl", gen)
    server._remember_exact_claude_transcript("WorkerA", "/tmp/a.jsonl", gen)
    assert invalidated == ["WorkerA"]
    server._remember_exact_claude_transcript("WorkerA", "/tmp/b.jsonl", gen)
    assert invalidated == ["WorkerA", "WorkerA"]


def test_stopped_bindings_survive_unrelated_mail_write_and_reflect_stop_resume(mixed_roster, http, monkeypatch):
    """Unrelated Mail DB writes do not invalidate stopped bindings; stop/resume reflects next poll."""
    db, _, _, sessions, names = mixed_roster(
        {"claude-code": 1, "codex-cli": 1, "dsh": 1, "hermes": 1, "antigravity": 1}, running=1)
    live_name = next(iter(sessions))
    stopped_name = names["claude-code"][0]

    initial = named_rows(http())
    assert initial[live_name]["running"] is True
    assert initial[stopped_name]["running"] is False

    calls = []
    for mod, attr in (
        (server.dsh_history, "binding"),
        (server.hermes_history, "history_binding"),
        (server.agy_history, "binding"),
        (server, "_claude_history_binding"),
        (server, "_codex_history_binding"),
    ):
        real = getattr(mod, attr)

        def wrap(fn, label):
            def inner(*args, **kwargs):
                calls.append(label)
                return fn(*args, **kwargs)
            return inner

        monkeypatch.setattr(mod, attr, wrap(real, attr))

    # 1. Unrelated Mail write (modifies mail.sqlite3-wal) must NOT re-bind any stopped provider.
    with sqlite3.connect(db) as con:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("INSERT INTO messages VALUES (9001, 1, 1, 'Ping', 'Body', '2026-12-08T00:00:00+00:00', 'normal')")
        con.commit()
    assert named_rows(http()) == initial
    assert calls == ["_claude_history_binding"]

    # 2. Running agent stops -> immediately appears stopped on the next poll.
    saved_session = sessions.pop(live_name)
    after_stop = named_rows(http())
    assert after_stop[live_name]["running"] is False
    assert after_stop[live_name]["category"] == "gone"

    # 3. Stopped agent resumes -> immediately appears running on the next poll.
    sessions[stopped_name] = dict(saved_session)
    after_resume = named_rows(http())
    assert after_resume[stopped_name]["running"] is True
    assert after_resume[stopped_name]["category"] == "agent"


@pytest.mark.parametrize("instance", [False, True])
def test_mobile_roster_matches_list_and_push_for_all_harnesses(mixed_roster, http, monkeypatch, instance):
    from dashboard import mobile_projection, mobile_push, mobile_relay

    programs = ("claude-code", "codex-cli", "antigravity", "dsh", "hermes")
    db, _, _, sessions, names = mixed_roster(dict.fromkeys(programs, 3), running=5)
    with sqlite3.connect(db) as con:
        con.executemany("UPDATE agents SET program=? WHERE name=?", zip(programs, sessions))
    if instance:
        enable_instance_scope(db, monkeypatch)
    owner = names["claude-code"][0]
    monkeypatch.setattr(server, "_annotations", lambda: {owner: {"role": "Review", "task": "private"}})
    full = http()
    upstream = mobile_relay.Upstream(http.port)
    compact = upstream("agents")
    assert mobile_projection.project_agents(compact, retain_decode_at=True) == mobile_projection.project_agents(
        full, retain_decode_at=True)
    assert mobile_push.project_roster(compact) == mobile_push.project_roster(full)
    assert named_rows(compact)[owner]["annot"] == {"role": "Review"}
    assert all("task" not in row and "transcript_path" not in row for row in compact["agents"])
    if instance:
        assert all("project_key" not in row for row in compact["agents"])
    assert http()["agents"] == full["agents"]
    assert http("/api/agents?scope=mobile")["agents"] == full["agents"]
    assert upstream("agents:live")["agents"] == http("/api/agents?scope=live")["agents"]


def test_mobile_roster_over_legacy_size_limit_keeps_effort_and_push(roster_world, http, monkeypatch):
    from dashboard import mobile_projection, mobile_push, mobile_relay

    db, _, _, _ = roster_world(2, running=1)
    with sqlite3.connect(db) as con:
        con.execute("UPDATE agents SET task_description=? WHERE id=1", ("x" * mobile_relay.MAX_UPSTREAM_BYTES,))
    full = http()
    assert len(json.dumps(full)) > mobile_relay.MAX_UPSTREAM_BYTES
    upstream = mobile_relay.Upstream(http.port)
    name = "Worker0000"
    stopped = named_rows(full)[name]
    transcript = Path(stopped["transcript_path"])
    original = server._agent_card_fields

    def live_card(row, *args, **kwargs):
        assert row["running"]
        return original(row, *args, **kwargs)

    monkeypatch.setattr(server, "_agent_card_fields", live_card)
    _clear_roster_caches()
    compact = upstream("agents")
    assert mobile_push.project_roster(compact) == mobile_push.project_roster(full)

    def fetch(key):
        if key == "agents":
            return upstream(key)
        return {"nodes": [], "spawn": []} if key == "graph" else {"events": [], "edges": []}

    snapshot = mobile_projection.SnapshotStore(fetch).snapshot(wait=True)
    assert snapshot["sources"]["agents"]["status"] == "available"
    assert set(named_rows(snapshot)) == set(named_rows(full))
    with transcript.open("a") as fp:
        fp.write(json.dumps(dict(type="assistant", sessionId=stopped["history_session_id"], effort="high",
                                 message={"model": "claude-sonnet-5-5"})) + "\n")
    assert mobile_projection.project_agent(named_rows(upstream("agents"))[name])["effort"] == "high"
    transcript.unlink()
    assert "effort" not in mobile_projection.project_agent(named_rows(upstream("agents"))[name])


@pytest.mark.parametrize("instance", [False, True])
def test_the_phone_reads_the_same_graph_without_edges_or_resume_checks(mixed_roster, http, monkeypatch, instance):
    """The Reader's snapshot is unchanged for every harness, running or stopped."""
    from dashboard import mobile_projection

    programs = ("claude-code", "codex-cli", "antigravity", "dsh", "hermes")
    db, runtime, _, sessions, names = mixed_roster(dict.fromkeys(programs, 3), running=5)
    monkeypatch.setattr(server, "_roster_runtime", lambda *_: {"act_state": "ask", "work_disp": "2m03s"})
    monkeypatch.setattr(server, "_agent_process_alive", lambda *_: True)
    live = dict(zip(sessions, programs))
    old = names["codex-cli"][0]
    with sqlite3.connect(db) as con:
        for name, program in live.items():
            con.execute("UPDATE agents SET program=?, retired_at=NULL WHERE name=?", (program, name))
        # The roster stops at 30 days. Only the graph still names this agent.
        con.execute("UPDATE agents SET inception_ts='2020-01-01T00:00:00+00:00', "
                    "last_active_ts='2020-01-02T00:00:00+00:00' WHERE name=?", (old,))
        ids = dict(con.execute("SELECT name, id FROM agents"))
        parent, child = names["claude-code"][0], names["dsh"][0]
        con.execute("UPDATE agents SET inception_ts='2021-01-01T00:00:00+00:00' WHERE name=?", (parent,))
        con.execute("INSERT INTO messages SELECT 1, 1, ?, 'Task', 'Body', last_active_ts, 'high' "
                    "FROM agents WHERE name=?", (ids[parent], child))
        con.execute("INSERT INTO message_recipients VALUES (1, ?, 'to')", (ids[child],))
    if instance:
        enable_instance_scope(db, monkeypatch)
        uid = "11111111-2222-4333-8444-555555555555"
        with sqlite3.connect(db) as con:
            con.execute("UPDATE mail_instances SET instance_id=?", (uid,))
        monkeypatch.setattr(server, "_INSTANCE_SCOPE", server._SCOPE_API["InstanceScope"](
            server._project_key(), frozenset(), uid))
    monkeypatch.syspath_prepend(server.HERE)
    import graph_data
    for key, value in {"DB_PATH": str(db), "RUNTIME_DIR": str(runtime),
                       "PROJECT_HUMAN_KEY": server._project_key(), "_live_parents": dict}.items():
        monkeypatch.setattr(graph_data, key, value)
    monkeypatch.setattr(server, "_GRAPH_CACHE", {})
    monkeypatch.setattr(server, "_GRAPH_REUSE", server._DisplayReuse(4.0))
    full = http("/api/graph?all=1")
    monkeypatch.setattr(server, "_GRAPH_CACHE", {})
    with monkeypatch.context() as light:
        light.setattr(server, "_resume_capability", lambda *_a, **_k: pytest.fail("the phone shows no resume state"))
        reader = http("/api/graph?all=1&reader=1")
    assert full["edges"] and full["spawn"] == [{"source": parent, "target": child, "type": "spawn"}]
    assert reader["edges"] == []

    agents = http("/api/agents")
    mail = {"status": "available", "window": "all", "scope": "a" * 32, "edges": [], "events": [],
            "events_truncated": False, "edges_truncated": False, "degraded": False}
    if instance:
        mail.update({key: full[key] for key in ("scope_mode", "mail_instance_id")})

    def snapshot(graph, roster):
        def fetch(key):
            answer = {"agents": roster, "graph": graph}.get(key, mail)
            if answer is None:
                raise OSError("the roster did not answer")
            return answer
        return mobile_projection.SnapshotStore(fetch, clock=lambda: server.time.time()).snapshot("all")

    for roster in (agents, None):
        shown = snapshot(reader, roster)
        assert shown == snapshot(full, roster)
        if instance and roster is None:
            continue  # Without a roster the phone cannot match the instance.
        rows = {row["name"]: row for row in shown["agents"]}
        assert set(rows) == set(live) | {name for group in names.values() for name in group}
        assert [rows[name]["harness"] for name in live] == ["claude", "codex", "antigravity", "dsh", "hermes"]
        assert instance or all(rows[name]["act_state"] == "ask" for name in live)
        assert rows[old]["retired"] and len(shown["graph"]["spawn"]) == 1
    assert old not in named_rows(agents)


@pytest.mark.parametrize("view", ["graph", "monitor"])
def test_due_panes_are_read_together_and_missing_targets_fall_back(roster_world, monkeypatch, view):
    runtime = server._roster_runtime
    db, _, _, sessions = roster_world(0, running=3)
    monkeypatch.setattr(server, "_roster_runtime", runtime)
    names = list(sessions)
    for i, session in enumerate(sessions.values()):
        session.update(server_pid="40", pane_pid=100 + i, session_id=f"${i}")
    monkeypatch.setattr(server, "_rt_cache", {})
    monkeypatch.setattr(server, "_human_wait_captures", {})
    monkeypatch.setattr(server, "_provider_captures", {})
    monkeypatch.setattr(server, "_agent_process_alive", lambda *_: True)
    monkeypatch.setattr(server, "tmux_state", lambda: sessions)
    monkeypatch.setattr(server, "_stall_parent", lambda *_: "")
    monkeypatch.setattr(server, "_runtime_screen", lambda target, *args: fallback.append(target) or "Ready")
    batches, fallback = [], []

    def batch(inventory, captures, variables):
        batches.append(set(captures))
        assert not variables
        # A changed target is explicitly unavailable. Only an omitted target is retried.
        return {names[0]: "Ready", names[1]: None}, {}

    monkeypatch.setattr(server, "_legacy_tmux_consumer", lambda: SimpleNamespace(dashboard_observations=batch))
    if view == "graph":
        enable_instance_scope(db, monkeypatch)
        server.graph_payload(1, True, reader=True)
    else:
        server._provider_stall_samples([])
    assert batches == [set(names)]
    assert len(fallback) == 1 and names[2] in fallback[0]


@pytest.mark.parametrize("view", ["roster", "graph", "monitor"])
def test_empty_pane_list_never_reads_unrelated_commands(roster_world, monkeypatch, view):
    db, _, _, sessions = roster_world(0, running=1)
    name = next(iter(sessions))
    with sqlite3.connect(db) as con:
        con.execute("UPDATE agents SET program='dsh'")
    replies = {"list-sessions": server.SEP.join((name, "1", "2")), "list-panes": "", "list-clients": ""}
    inventory, _ = server._read_tmux_state(lambda args: replies[args[0]])
    assert inventory[name]["pane_pid"] == 0
    sessions.update(inventory)
    tree = server._parse_process_tree("1 0 init\n20 1 node\n21 1 node\n")
    monkeypatch.setattr(server, "tmux_state", lambda: sessions)
    monkeypatch.setattr(server, "_process_tree_snapshot", lambda: tree)
    monkeypatch.setattr(server, "_NATIVE_COMMAND_CACHE", {})
    calls = []

    def capture(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=1, stdout="")

    monkeypatch.setattr(server.subprocess, "run", capture)
    if view == "roster":
        server.build_agents()
    elif view == "graph":
        enable_instance_scope(db, monkeypatch)
        server.graph_payload(1, True, reader=True)
    else:
        server._provider_stall_samples([])
    assert not [argv for argv in calls if argv[0] == "ps"]


def test_pane_commands_share_ps_without_reusing_expired_or_unrelated_rows(monkeypatch):
    sessions = {name: {"pane_pid": pid} for pid, name in enumerate(("Deep", "Hermes", "Other"), 10)}
    agents = {"Deep": {"program": "dsh"}, "Hermes": {"program": "hermes"}, "Other": {"program": "claude"}}
    sessions["Deep"]["pane_pid"] = 9
    tree = server._parse_process_tree("9 1 bash\n10 9 node\n11 1 hermes\n12 1 node\n")
    calls = []

    def ps(argv, **options):
        assert "-ww" in argv
        calls.append(argv[2])
        if argv[2] == "10,11":
            return SimpleNamespace(returncode=0, stdout="10 node /x/node_modules/@deepseek-ai/dsh/lib/bin.js\n12 node\n")
        return SimpleNamespace(returncode=0, stdout="hermes")

    monkeypatch.setattr(server, "_NATIVE_COMMAND_CACHE", {10: (-10, "old")})
    monkeypatch.setattr(server.subprocess, "run", ps)
    server._read_pane_commands(sessions, agents, tree)
    assert server._agent_process_alive(10, tree, "dsh")
    assert server._agent_process_alive(11, tree, "hermes")
    server._read_pane_commands(sessions, agents, tree)
    assert calls == ["10,11", "11"]
    assert set(server._NATIVE_COMMAND_CACHE) == {10, 11}


def test_graph_reuses_unchanged_receipts_but_rechecks_ownership(roster_world, monkeypatch):
    db, runtime, _, sessions = roster_world(0, running=1)
    enable_instance_scope(db, monkeypatch)
    monkeypatch.setattr(server, "_agent_process_alive", lambda *_: True)
    monkeypatch.setattr(server, "tmux_state", lambda: sessions)
    reads, contexts = [], []
    read = server.claude_history._history_regular_json
    monkeypatch.setattr(server.claude_history, "_history_regular_json", lambda p: reads.append(p) or read(p))
    monkeypatch.setattr(server, "_session_context_fields", lambda row, *_: contexts.append(row["name"]) or {})

    def refresh():
        contexts.clear()
        reads.clear()
        server.graph_payload(1, True, reader=True)
        return contexts.copy()

    index = runtime / "session_index"
    claim = json.loads((index / "1.json").read_text())
    assert refresh() == list(sessions)
    assert refresh() == list(sessions)
    assert not reads
    rival = index / "9999.json"
    private_json(rival, dict(claim, agent_id=9999, agent_name="Rival", registered_by="Rival"))
    assert refresh() == []
    rival.unlink()
    assert refresh() == list(sessions)
    private_json(index / "1.json", dict(claim, registered_by="Rival"))
    assert refresh() == []
