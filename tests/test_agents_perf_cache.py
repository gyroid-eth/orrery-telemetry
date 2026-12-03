"""Profile and verify the roster against isolated Mail and history fixtures."""
from __future__ import annotations

import cProfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from datetime import datetime, timezone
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
from urllib.request import Request, urlopen

import pytest

from dashboard import server
from test_legacy_default_tmux_compatibility import native_default  # noqa: F401 (fixture)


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
            "_INSTANCE_SCOPE": None, "_observed": {}, "_TPATH_CACHE": {},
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
        monkeypatch.setattr(server, "_process_tree_snapshot", lambda: None)
        monkeypatch.setattr(server, "_roster_tmux_observations", lambda *_: ({}, {}))
        monkeypatch.setattr(server, "_roster_runtime", lambda *_: {"act_state": "work"})
        monkeypatch.setattr(server, "_provider_stall_view", lambda *_: None)
        for name in ("_codex_app_runtimes", "_deliverables_index", "_name_substitutions",
                     "_persistent_profiles", "_card_screen_launches"):
            monkeypatch.setattr(server, name, lambda: {})
        return db, runtime, transcripts, sessions

    return create


@pytest.fixture
def http():
    listener = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=listener.serve_forever)
    thread.start()

    def get(path="/api/agents", *, rotation=False):
        headers = {server.context_rotation_evidence.HEADER: "1"} if rotation else {}
        request = Request(f"http://127.0.0.1:{listener.server_port}{path}", headers=headers)
        with urlopen(request, timeout=10) as response:
            return json.load(response)

    try:
        yield get
    finally:
        listener.shutdown()
        listener.server_close()
        thread.join(timeout=5)


def private_json(path, record):
    path.write_text(json.dumps(record))
    path.chmod(0o600)


def named_rows(payload):
    return {row["name"]: row for row in payload["agents"]}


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


@pytest.mark.parametrize("instance", [False, True])
def test_warm_roster_matches_uncached_through_resume_and_name_reuse(roster_world, http, monkeypatch, instance):
    db, runtime, transcripts, sessions = roster_world(3, running=1)
    install_codex_history(db, runtime, transcripts / "rollout.jsonl")
    if instance:
        project = server._project_key()
        with sqlite3.connect(db) as con:
            con.executescript("""
                CREATE TABLE mail_instances (id INTEGER PRIMARY KEY, instance_id TEXT);
                INSERT INTO mail_instances VALUES (1, 'synthetic-instance');
                CREATE TABLE namespace_metadata (key TEXT, value TEXT);
                INSERT INTO namespace_metadata VALUES ('scope_mode', 'instance');
            """)
        monkeypatch.setattr(server, "_INSTANCE_SCOPE", SimpleNamespace(
            canonical_project_key=project, mail_instance_id="synthetic-instance", project_matches=lambda a, b: a == b))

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


def test_six_hundred_stopped_agents_reuse_cards_and_read_settings_once(roster_world, monkeypatch, caplog):
    _, runtime, _, _ = roster_world(600)
    server.invalidate_display_reuse()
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
        assert len(config_reads) == (0 if sys.platform == "darwin" else 1)

        warm_elapsed = []
        for i in range(3):
            calls.clear()
            config_reads.clear()
            private_json(runtime / "child-agents" / f"Unrelated{i}.json", {})
            start = time.perf_counter()
            assert json.loads(server._AgentsAnswer(30).body("")) == cold
            warm_elapsed.append(time.perf_counter() - start)
            assert calls == [True] * 8
            assert len(config_reads) == (0 if sys.platform == "darwin" else 1)

        calls.clear()
        start = time.perf_counter()
        rotation = json.loads(server._AgentsAnswer(30, live_first=True, rotation=True).body("live"))
        rotation_elapsed = time.perf_counter() - start
        assert len(rotation["agents"]) == 8 and len(rotation["retired"]) == 540
        assert calls == [True] * 8

    assert min(warm_elapsed) < min(0.6, cold_elapsed * 0.8)
    assert rotation_elapsed < min(warm_elapsed)
    if os.environ.get("ORRERY_PROFILE_AGENTS") == "1":
        for message in caplog.messages:
            if "/api/agents refresh" in message:
                print(message)
        print(f"cold={cold_elapsed * 1000:.1f}ms warm={min(warm_elapsed) * 1000:.1f}ms "
              f"rotation={rotation_elapsed * 1000:.1f}ms")
        with cProfile.Profile() as profile:
            server._AgentsAnswer(30).body("")
        pstats.Stats(profile).strip_dirs().sort_stats("cumulative").print_stats(36)
