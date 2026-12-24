"""Reuse a roster during refresh, unless an operation invalidated it."""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from dashboard import display_cache, server


@pytest.fixture
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(server, "_AGENTS_REUSE", server._DisplayReuse(4.0, lambda: now[0]))
    return now


@pytest.fixture
def roster(monkeypatch, clock):
    calls = []

    def fake_build_agents(history_days=server.HISTORY_DAYS_DEFAULT, **kwargs):
        calls.append(history_days)
        return [{"name": "Worker", "category": "agent", "running": True, "n": len(calls)}]

    monkeypatch.setattr(server, "build_agents", fake_build_agents)
    return calls


@pytest.fixture
def http():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_port}"

    def get(path):
        return json.loads(urllib.request.urlopen(base + path, timeout=30).read())

    def post(path, payload):
        request = urllib.request.Request(
            base + path, data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        try:
            return urllib.request.urlopen(request, timeout=30).status
        except urllib.error.HTTPError as error:
            return error.code

    try:
        yield get, post
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_both_scopes_share_one_computation_within_the_window(roster, clock, http):
    get, _ = http
    full = get("/api/agents")
    clock[0] += 3.9
    live = get("/api/agents?scope=live")
    assert roster == [server.HISTORY_DAYS_DEFAULT]
    assert live["agents"] == full["agents"] and live["ts"] == full["ts"]


def test_expired_answer_is_served_during_one_refresh(roster, clock, http, monkeypatch):
    get, _ = http
    first = get("/api/agents")
    started, unblock = threading.Event(), threading.Event()
    build = server.build_agents

    def refresh(days, **kwargs):
        started.set()
        assert unblock.wait(5)
        return build(days, **kwargs)

    monkeypatch.setattr(server, "build_agents", refresh)
    clock[0] += 4.0
    try:
        assert get("/api/agents") == first
        assert started.wait(5)
        rebuild = server._AGENTS_REUSE._pending[("agents", server.HISTORY_DAYS_DEFAULT)][1]
        for _ in range(3):
            assert get("/api/agents?scope=live")["agents"] == first["agents"]
        assert len(roster) == 1
    finally:
        unblock.set()
    rebuild.result(timeout=5)
    assert get("/api/agents")["agents"][0]["n"] == 2
    assert len(roster) == 2


def test_each_history_window_has_its_own_answer(roster, clock, http):
    get, _ = http
    get("/api/agents")
    get("/api/agents?days=7")
    get("/api/agents?days=7")
    assert roster == [server.HISTORY_DAYS_DEFAULT, 7.0]


@pytest.mark.parametrize("path", ["/api/kill", "/api/exit", "/api/annotate", "/api/spawn",
                                  "/api/reactivate", "/api/jump"])
def test_a_post_drops_the_answer_even_when_it_is_refused(roster, clock, http, path):
    get, post = http
    get("/api/agents")
    post(path, {})  # an empty body is refused; the drop does not depend on success
    get("/api/agents")
    assert len(roster) == 2


def test_a_post_unrelated_to_state_still_leaves_nothing_stale(roster, clock, http):
    get, post = http
    get("/api/agents")
    assert post("/api/not-a-route", {}) == 404
    get("/api/agents")
    assert len(roster) == 2


def test_a_computation_overlapping_a_state_change_is_not_kept(roster, clock, monkeypatch):
    reuse = server._AGENTS_REUSE
    key = ("agents", 30)
    assert reuse.get(key, lambda: "first") == "first"
    clock[0] += 4.0
    entered, release, waiting = [threading.Event() for _ in range(3)]
    original_wait = display_cache.wait

    def observe_wait(*args, **kwargs):
        waiting.set()
        return original_wait(*args, **kwargs)

    def stale_build():
        entered.set()
        assert release.wait(5)
        return "old operation"

    monkeypatch.setattr(display_cache, "wait", observe_wait)
    assert reuse.get(key, stale_build) == "first"
    assert entered.wait(5)
    server.invalidate_display_reuse()
    answers = []
    request = threading.Thread(target=lambda: answers.append(reuse.get(key, lambda: "fresh")))
    request.start()
    try:
        assert waiting.wait(5)
    finally:
        release.set()
        request.join(timeout=5)
    assert answers == ["fresh"]
    assert reuse.get(key, pytest.fail) == "fresh"


def test_failed_refresh_keeps_the_last_success_and_recovers(clock):
    reuse = server._AGENTS_REUSE
    key = ("agents", 30)
    assert reuse.get(key, lambda: "first") == "first"
    clock[0] += 4.0
    entered, release = [threading.Event() for _ in range(2)]

    def fail():
        entered.set()
        assert release.wait(5)
        raise RuntimeError("fixture")

    try:
        assert reuse.get(key, fail) == "first"
        assert entered.wait(5)
        rebuild = reuse._pending[key][1]
    finally:
        release.set()
    with pytest.raises(RuntimeError, match="fixture"):
        rebuild.result(timeout=5)
    # Once the last observation is too old, a request waits for a fresh result.
    clock[0] += reuse.STALE_LIMIT
    assert reuse.get(key, lambda: "recovered") == "recovered"


def test_stopped_row_bindings_are_reused_until_invalidated(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(server, "_STOPPED_BINDING_REUSE", server._TimedReuse(30.0, lambda: clock[0]))
    calls = []
    # The provider lookup the real function falls through to, counted.
    monkeypatch.setattr(server, "_codex_history_binding",
                        lambda name, now=None: calls.append(name) or {"history_binding": "bound"})
    monkeypatch.setattr(server, "_resume_registration",
                        lambda name, programs: {"project_key": "/fixture", "agent_id": 7})
    stopped = {"name": "Old", "program": "codex", "category": "gone", "running": False, "created": 0}
    running = dict(stopped, name="Live", running=True)
    assert server._history_binding_fields(stopped, now=0, reuse_stopped=True) == server._history_binding_fields(stopped, now=0, reuse_stopped=True)
    assert calls == ["Old"]
    server._history_binding_fields(running, now=0, reuse_stopped=True)
    server._history_binding_fields(running, now=0, reuse_stopped=True)
    assert calls == ["Old", "Live", "Live"]  # a running row is judged every time
    server._history_binding_fields(stopped, now=0)  # the light route never reuses
    assert calls[-1] == "Old" and len(calls) == 4
    server.invalidate_display_reuse()
    server._history_binding_fields(stopped, now=0, reuse_stopped=True)
    assert len(calls) == 5
    clock[0] += 31
    server._history_binding_fields(stopped, now=0, reuse_stopped=True)
    assert len(calls) == 6


def test_stopped_binding_cache_is_scoped_to_the_mail_owner(monkeypatch):
    calls = []
    owner = {"project_key": "/fixture", "agent_id": 7}
    monkeypatch.setattr(server, "_STOPPED_BINDING_REUSE",
                        server._TimedReuse(30.0, lambda: 0.0))
    monkeypatch.setattr(server, "_resume_registration",
                        lambda name, programs: owner)
    monkeypatch.setattr(server, "_codex_history_binding",
                        lambda name, now=None: calls.append(name) or {
                            "history_binding": "bound", "call": len(calls)})
    monkeypatch.setattr(server, "DB_PATH", "/fixture/mail-a.sqlite3")
    stopped = {"name": "Old", "program": "codex", "category": "gone",
               "running": False, "created": 0, "mail_instance_id": "instance-a"}

    first = server._history_binding_fields(stopped, now=0, reuse_stopped=True)
    assert server._history_binding_fields(stopped, now=0, reuse_stopped=True) == first
    assert calls == ["Old"]

    owner = {"project_key": "/fixture-other", "agent_id": 8}
    assert server._history_binding_fields(stopped, now=0, reuse_stopped=True)["call"] == 2

    owner = {"project_key": "/fixture", "agent_id": 7}
    monkeypatch.setattr(server, "DB_PATH", "/fixture/mail-b.sqlite3")
    assert server._history_binding_fields(stopped, now=0, reuse_stopped=True)["call"] == 3

    assert server._history_binding_fields(dict(stopped, mail_instance_id="instance-b"),
                                          now=0, reuse_stopped=True)["call"] == 4
    assert server._history_binding_fields(dict(stopped, mail_instance_id="instance-b"),
                                          now=0, reuse_stopped=True)["call"] == 4
    assert calls == ["Old"] * 4


def test_mail_database_signature_is_withheld_while_the_database_is_fresh(monkeypatch, tmp_path):
    import os
    database = tmp_path / "mail.sqlite3"
    database.write_bytes(b"x")
    monkeypatch.setattr(server, "DB_PATH", str(database))
    assert server._mail_db_signature() is None  # just written: always recompute
    os.utime(database, (1, 1))
    quiet = server._mail_db_signature()
    assert quiet is not None
    assert server._mail_db_signature() == quiet
    database.write_bytes(b"xy")  # a commit changes the identity of the content
    os.utime(database, (2, 2))
    assert server._mail_db_signature() not in (None, quiet)
    wal = tmp_path / "mail.sqlite3-wal"
    wal.write_bytes(b"w")
    os.utime(wal, (3, 3))
    assert server._mail_db_signature()[2] is not None  # the WAL is part of it


def test_last_instructions_are_read_again_only_when_mail_changes(monkeypatch, tmp_path):
    import contextlib
    import sqlite3
    database = tmp_path / "mail.sqlite3"
    con = sqlite3.connect(database)
    con.executescript("""
        CREATE TABLE agents(id INTEGER PRIMARY KEY, name TEXT, seen INT);
        CREATE TABLE messages(id INTEGER PRIMARY KEY, sender_id INT, subject TEXT, created_ts TEXT, importance TEXT);
        CREATE TABLE message_recipients(message_id INT, agent_id INT);
        INSERT INTO agents VALUES (1, 'Boss', 0), (2, 'Worker', 0);
        INSERT INTO messages VALUES (1, 1, 'first', '2026-01-01 00:00:00', 'normal');
        INSERT INTO message_recipients VALUES (1, 2);
    """)
    con.commit()
    con.close()
    statements = []

    def connect():
        con = sqlite3.connect(database)
        con.set_trace_callback(statements.append)
        return con

    monkeypatch.setattr(server, "DB_PATH", str(database))
    monkeypatch.setattr(server, "_db", connect)
    monkeypatch.setattr(server, "_mail_registrations", lambda con: {})
    server._INSTRUCTION_MEMO.clear()
    def latest_after(change):
        """The newest subject, and whether the heavy query ran."""
        with contextlib.closing(sqlite3.connect(database)) as other, other:
            other.execute(change)
        statements.clear()
        subject = server.agentmail_state()[1].get("Worker", {}).get("subject")
        return subject, any("MAX(m2.created_ts)" in sql for sql in statements)

    assert latest_after("UPDATE agents SET seen=1") == ("first", True)
    # Every agent's activity writes to the database without changing any Mail.
    assert latest_after("UPDATE agents SET seen=2") == ("first", False)
    # A new Mail shows at once, also when its recipient row lands a moment later.
    assert latest_after("INSERT INTO messages VALUES (2, 1, 'second', '2026-01-02 00:00:00', 'normal')") == ("first", True)
    assert latest_after("INSERT INTO message_recipients VALUES (2, 2)") == ("second", True)
    assert latest_after("INSERT INTO message_recipients VALUES (2, 1)") == ("second", True)
    assert latest_after("DELETE FROM message_recipients WHERE message_id=2") == ("first", True)


def test_the_answer_is_dropped_before_a_post_reply_is_written(roster, clock, http, monkeypatch):
    get, post = http
    order = []
    real_invalidate = server.invalidate_display_reuse
    monkeypatch.setattr(server, "invalidate_display_reuse",
                        lambda: order.append("invalidate") or real_invalidate())
    real_end = server.Handler.end_headers
    monkeypatch.setattr(server.Handler, "end_headers",
                        lambda self: order.append("reply") or real_end(self))
    get("/api/agents")
    order.clear()
    post("/api/kill", {})
    assert order.index("invalidate") < order.index("reply")
    deadline = time.monotonic() + 5
    while order[-1] != "invalidate" and time.monotonic() < deadline:
        time.sleep(0.01)  # the handler thread finishes just after the reply
    assert order[-1] == "invalidate"  # and once more after the operation


def test_last_instruction_query_only_aggregates_requested_names(monkeypatch, tmp_path):
    import os
    import sqlite3
    database = tmp_path / "mail.sqlite3"
    with sqlite3.connect(database) as con:
        con.executescript("""
            CREATE TABLE agents(id INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE messages(id INTEGER PRIMARY KEY, sender_id INT,
                subject TEXT, created_ts TEXT, importance TEXT);
            CREATE TABLE message_recipients(message_id INT, agent_id INT);
            CREATE INDEX agent_names ON agents(name);
            CREATE INDEX recipient_agent ON message_recipients(agent_id, message_id);
            INSERT INTO agents VALUES (1, 'Boss'), (2, 'Worker'), (3, 'History');
            INSERT INTO messages VALUES
                (1, 1, 'old', '2026-01-01 00:00:00', 'normal'),
                (2, 1, 'new', '2026-01-02 00:00:00', 'high'),
                (3, 1, 'historical', '2026-01-03 00:00:00', 'normal');
            INSERT INTO message_recipients VALUES (1, 2), (2, 2), (3, 3);
        """)
    os.utime(database, (1, 1))
    statements = []
    bind_limit = None

    def connect():
        con = sqlite3.connect(database)
        if bind_limit is not None:
            con.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, bind_limit)
        con.set_trace_callback(statements.append)
        return con
    monkeypatch.setattr(server, "DB_PATH", str(database))
    monkeypatch.setattr(server, "_db", connect)
    monkeypatch.setattr(server, "_mail_registrations", lambda _: {"Worker": {}, "History": {}})
    monkeypatch.setattr(server, "_INSTRUCTION_MEMO", {})
    registrations, scoped = server.agentmail_state(instruction_names=["Worker"])
    assert set(registrations) == {"Worker", "History"}
    assert set(scoped) == {"Worker"} and scoped["Worker"]["subject"] == "new"
    assert any("WHERE a2.name IN ('Worker')" in sql for sql in statements)
    statements.clear()
    assert server.agentmail_state(instruction_names=["Worker"])[1] == scoped
    assert not any("MAX(m2.created_ts)" in sql for sql in statements)
    statements.clear()
    assert server.agentmail_state(instruction_names=[])[1] == {}
    assert not statements
    all_instructions = server.agentmail_state()[1]
    assert all_instructions["Worker"] == scoped["Worker"]
    assert all_instructions["History"]["subject"] == "historical"
    assert server.agentmail_state(instruction_names=["History"])[1] == {
        "History": all_instructions["History"]}

    # A limit too small to chunk usefully falls back to the unfiltered read.
    bind_limit = 1
    statements.clear()
    _, limited = server.agentmail_state(instruction_names=["Worker", "History"])
    assert limited == all_instructions
    instruction_queries = [sql for sql in statements if "MAX(m2.created_ts)" in sql]
    assert len(instruction_queries) == 1
    assert "WHERE a2.name IN" not in instruction_queries[0]


def test_instruction_query_chunks_more_names_than_sqlite_can_bind(monkeypatch, tmp_path):
    import os
    import sqlite3
    names = [f"Worker{index:04d}" for index in range(1000)]
    database = tmp_path / "mail.sqlite3"
    with sqlite3.connect(database) as con:
        con.executescript("""
            CREATE TABLE agents(id INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE messages(id INTEGER PRIMARY KEY, sender_id INT,
                subject TEXT, created_ts TEXT, importance TEXT);
            CREATE TABLE message_recipients(message_id INT, agent_id INT);
            INSERT INTO agents VALUES (1, 'Boss');
        """)
        con.executemany("INSERT INTO agents VALUES (?, ?)",
                        [(index + 2, name) for index, name in enumerate(names)])
        con.executemany("INSERT INTO messages VALUES (?, 1, ?, ?, 'normal')",
                        [(index + 1, f"subject-{name}",
                          f"2026-01-{index % 28 + 1:02d} 00:00:{index % 60:02d}")
                         for index, name in enumerate(names)])
        con.executemany("INSERT INTO message_recipients VALUES (?, ?)",
                        [(index + 1, index + 2) for index in range(len(names))])
    os.utime(database, (1, 1))
    statements = []

    def connect():
        con = sqlite3.connect(database)
        con.set_trace_callback(statements.append)
        return con

    monkeypatch.setattr(server, "DB_PATH", str(database))
    monkeypatch.setattr(server, "_db", connect)
    monkeypatch.setattr(server, "_mail_registrations", lambda _: {name: {} for name in names})
    monkeypatch.setattr(server, "_INSTRUCTION_MEMO", {})
    _, scoped = server.agentmail_state(instruction_names=names)
    assert set(scoped) == set(names)
    queries = [sql for sql in statements if "MAX(m2.created_ts)" in sql]
    assert len(queries) == 3  # 450 + 450 + 100 under the default bind limit.
    assert all("too many SQL variables" not in sql for sql in statements)
