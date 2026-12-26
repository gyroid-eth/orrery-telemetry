"""Graph compatibility across Python TEXT and Rust INTEGER timestamps."""

from __future__ import annotations

import json
import pathlib
import sqlite3
import threading
import urllib.request
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer

import pytest

from dashboard import graph_data
from dashboard import server


ROOT = pathlib.Path(__file__).resolve().parents[1]
PROJECT = "/timestamp-fixture"
BASE = int(datetime(2026, 8, 5, tzinfo=timezone.utc).timestamp())


@pytest.fixture(autouse=True)
def _local_lineage_state(monkeypatch, tmp_path):
    runtime = tmp_path / "runtime"
    state = runtime / "child-agents" / "Child.json"
    state.parent.mkdir(parents=True)
    state.write_text('{"agent_name": "Child"}', encoding="utf-8")
    monkeypatch.setattr(graph_data, "RUNTIME_DIR", str(runtime))
    monkeypatch.setattr(graph_data, "_live_parents", lambda: {})


def _iso(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime(
        "%Y-%m-%d %H:%M:%S.%f"
    )


def _stored(epoch: int, storage: str, index: int) -> object:
    if storage == "text":
        return _iso(epoch)
    if storage == "integer":
        return epoch * 1_000_000 + index
    if storage == "mixed":
        return _iso(epoch) if index % 2 == 0 else epoch * 1_000_000 + index
    raise AssertionError(storage)


def _make_db(
    path: pathlib.Path,
    storage: str,
    *,
    retired_at: bool,
) -> pathlib.Path:
    retired_column = ", retired_at TEXT" if retired_at else ""
    connection = sqlite3.connect(path)
    try:
        connection.executescript(f"""
            CREATE TABLE projects (id INTEGER PRIMARY KEY, human_key TEXT);
            CREATE TABLE agents (
                id INTEGER PRIMARY KEY,
                project_id INTEGER,
                name TEXT,
                model TEXT,
                program TEXT,
                task_description TEXT,
                last_active_ts INTEGER,
                inception_ts INTEGER
                {retired_column}
            );
            CREATE TABLE messages (
                id INTEGER PRIMARY KEY,
                project_id INTEGER,
                sender_id INTEGER,
                created_ts INTEGER,
                importance TEXT
            );
            CREATE TABLE message_recipients (
                message_id INTEGER,
                agent_id INTEGER,
                kind TEXT
            );
            INSERT INTO projects VALUES (1, '{PROJECT}');
        """)
        agents = (
            (1, "Parent", BASE, BASE + 20 * 60),
            (2, "Child", BASE + 60, BASE + 21 * 60),
            # Duplicate display names pin the two-stage identity semantics:
            # aggregate by ids first, then re-aggregate by names.
            (3, "Parent", BASE + 2 * 60, BASE + 22 * 60),
            (4, "Child", BASE + 3 * 60, BASE + 23 * 60),
        )
        for index, (agent_id, name, inception, active) in enumerate(agents):
            columns = (
                "id, project_id, name, model, program, task_description, "
                "last_active_ts, inception_ts"
            )
            values = [
                agent_id, 1, name, "model", "codex", "task",
                _stored(active, storage, index),
                _stored(inception, storage, index + 1),
            ]
            if retired_at:
                columns += ", retired_at"
                values.append(None)
            placeholders = ", ".join("?" for _ in values)
            connection.execute(
                f"INSERT INTO agents ({columns}) VALUES ({placeholders})", values
            )

        messages = (
            (1, 1, 2, BASE + 10 * 60, "high"),
            # In the mixed fixture this newer INTEGER loses to the older TEXT
            # under raw SQLite MAX. The normalized result must still be newer.
            (2, 3, 4, BASE + 20 * 60, "normal"),
        )
        for index, (message_id, sender, recipient, created, importance) in enumerate(messages):
            connection.execute(
                "INSERT INTO messages VALUES (?, 1, ?, ?, ?)",
                (message_id, sender, _stored(created, storage, index), importance),
            )
            connection.execute(
                "INSERT INTO message_recipients VALUES (?, ?, 'to')",
                (message_id, recipient),
            )
        connection.commit()
    finally:
        connection.close()
    return path


def _build(monkeypatch, database: pathlib.Path) -> dict:
    monkeypatch.setattr(graph_data, "DB_PATH", str(database))
    monkeypatch.setattr(graph_data, "PROJECT_HUMAN_KEY", PROJECT)
    monkeypatch.setattr(graph_data, "PROJECT_ID", 1)
    return graph_data.build_graph()


def test_lineage_reads_importance_only_for_first_valid_delivery(monkeypatch, tmp_path):
    db = _make_db(tmp_path / "lineage.sqlite3", "mixed", retired_at=True)
    calls = []
    with sqlite3.connect(db) as con:
        con.executescript("""
            UPDATE messages SET created_ts=(SELECT created_ts FROM messages WHERE id=1), importance='urgent'
            WHERE id=2;
            UPDATE messages SET importance='normal' WHERE id=1;
            INSERT INTO messages VALUES (0, 1, 1, 'invalid', 'high');
            INSERT INTO message_recipients VALUES (0, 2, 'to');
            ALTER TABLE messages RENAME TO original;
            CREATE VIEW messages AS SELECT id, project_id, sender_id, created_ts,
                observe(id, importance) AS importance FROM original;
        """)
        con.create_function("observe", 2, lambda mid, value: calls.append(mid) or value)
        monkeypatch.setattr(graph_data, "PROJECT_HUMAN_KEY", PROJECT)
        assert graph_data.build_graph(connection=con, lineage_only=True)["spawn"] == []
    assert calls == [1]


@pytest.mark.parametrize(
    ("storage", "retired_at"),
    (("text", True), ("integer", False), ("mixed", False)),
)
def test_logical_graph_is_identical_across_timestamp_storage(
    monkeypatch, tmp_path, storage, retired_at
):
    data = _build(
        monkeypatch,
        _make_db(tmp_path / f"{storage}.sqlite3", storage, retired_at=retired_at),
    )

    assert data["degraded"] is False
    assert data["timestamp_diagnostics"] == {"invalid_count": 0, "fields": {}}
    assert data["edges"] == [{
        "source": "Parent",
        "target": "Child",
        "count": 2,
        "last_ts": BASE + 20 * 60,
        "kind": "to",
    }]
    assert data["spawn"] == [
        {"source": "Parent", "target": "Child", "type": "spawn"}
    ]
    assert {node["act"] for node in data["nodes"]} == {2}
    assert all(node["retired"] is False for node in data["nodes"])


def test_invalid_and_null_timestamps_degrade_without_looking_valid(
    monkeypatch, tmp_path
):
    database = _make_db(
        tmp_path / "invalid.sqlite3", "mixed", retired_at=False
    )
    connection = sqlite3.connect(database)
    try:
        connection.execute(
            "INSERT INTO messages VALUES (3, 1, 1, 'not-a-time', 'normal')"
        )
        connection.execute(
            "INSERT INTO message_recipients VALUES (3, 2, 'to')"
        )
        connection.execute(
            "INSERT INTO messages VALUES (4, 1, 1, NULL, 'normal')"
        )
        connection.execute(
            "INSERT INTO message_recipients VALUES (4, 2, 'to')"
        )
        connection.execute(
            "UPDATE agents SET last_active_ts='bad-active' WHERE id=4"
        )
        connection.execute(
            "UPDATE agents SET inception_ts='bad-inception' WHERE id=3"
        )
        connection.commit()
    finally:
        connection.close()

    data = _build(monkeypatch, database)

    assert data["degraded"] is True
    assert data["timestamp_diagnostics"] == {
        "invalid_count": 3,
        "fields": {
            "agents.inception_ts": 1,
            "agents.last_active_ts": 1,
            "messages.created_ts": 1,
        },
    }
    edge = data["edges"][0]
    assert edge["count"] == 4
    assert edge["last_ts"] == BASE + 20 * 60
    assert any(node["last_active"] is None for node in data["nodes"])
    assert data["spawn"] == [
        {"source": "Parent", "target": "Child", "type": "spawn"}
    ]


def test_python_timestamp_adapter_accepts_offsets_and_numeric_microseconds():
    diagnostics = graph_data._TimestampDiagnostics()
    assert graph_data._to_epoch((BASE + 1) * 1_000_000) == BASE + 1
    assert graph_data._to_epoch(float((BASE + 2) * 1_000_000)) == BASE + 2
    assert graph_data._to_epoch("2026-08-05T09:00:00+09:00") == BASE
    assert graph_data._to_epoch("2026-08-05 00:00:00.123456") == BASE
    assert graph_data._to_epoch(
        "broken", field="messages.created_ts", diagnostics=diagnostics
    ) is None
    assert diagnostics.payload()["invalid_count"] == 1


def test_graph_payload_and_spawn_only_preserve_timestamp_health(monkeypatch):
    unhealthy = {
        "nodes": [],
        "edges": [],
        "spawn": [],
        "timestamp_diagnostics": {
            "invalid_count": 1,
            "fields": {"messages.created_ts": 1},
        },
        "degraded": True,
    }
    monkeypatch.setattr(server, "_raw_graph", lambda **kwargs: unhealthy)
    server.invalidate_display_reuse()  # an answer another test left must not stand in
    payload = server.graph_payload(4, True)
    assert payload["degraded"] is True
    assert payload["timestamp_diagnostics"]["invalid_count"] == 1

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    def get_spawn_only():
        with urllib.request.urlopen(
            f"http://127.0.0.1:{httpd.server_port}/api/graph?spawn_only=1"
        ) as response:
            return json.load(response)

    try:
        # spawn_only reads the raw graph's health without the per-row payload.
        spawn_only = get_spawn_only()
        assert "error" not in spawn_only
        assert spawn_only["degraded"] is True
        assert spawn_only["timestamp_diagnostics"]["invalid_count"] == 1

        def failing(_days, _all):
            raise RuntimeError("timestamp fixture failed")

        monkeypatch.setattr(server, "graph_spawn_payload", failing)
        server.invalidate_display_reuse()  # the second request must compute again
        spawn_only = get_spawn_only()
    finally:
        httpd.shutdown()
        thread.join()
    assert spawn_only["error"] == "RuntimeError: timestamp fixture failed"
    assert spawn_only["degraded"] is True and spawn_only["spawn_only"] is True


def test_lineage_only_skips_aggregation_and_preserves_mixed_timestamp_health(monkeypatch, tmp_path):
    database = _make_db(tmp_path / "lineage.sqlite3", "mixed", retired_at=True)
    monkeypatch.setattr(graph_data, "PROJECT_HUMAN_KEY", PROJECT)
    monkeypatch.setattr(graph_data, "_live_parents", lambda: {})
    statements = []
    with sqlite3.connect(database) as connection:
        connection.execute("UPDATE agents SET retired_at = 'retired' WHERE id = 4")
        connection.execute("INSERT INTO messages VALUES (3, 1, 1, 'malformed', 'normal')")
        connection.execute("INSERT INTO message_recipients VALUES (3, 2, 'to')")
        full = graph_data.build_graph(connection=connection)
        connection.set_trace_callback(statements.append)
        lineage = graph_data.build_graph(connection=connection, lineage_only=True)

    assert full["edges"] and lineage["edges"] == []
    assert lineage["spawn"] == full["spawn"]
    assert lineage["degraded"] is full["degraded"] is True
    assert lineage["timestamp_diagnostics"] == full["timestamp_diagnostics"]
    projection = lambda data: [
        (node["name"], node["program"], node["last_active"], node["retired"])
        for node in data["nodes"]
    ]
    assert projection(lineage) == projection(full)
    assert all("GROUP BY" not in sql for sql in statements)


@pytest.mark.parametrize("change", [None, "contents", "during_upgrade", "no_mark"])
def test_cold_mixed_mode_reuses_lineage_only_with_a_verified_snapshot(monkeypatch, tmp_path, change):
    import os

    database = _make_db(tmp_path / "mixed-cache.sqlite3", "mixed", retired_at=True)
    monkeypatch.setattr(graph_data, "PROJECT_HUMAN_KEY", PROJECT)
    monkeypatch.setattr(graph_data, "DB_PATH", str(database))
    monkeypatch.setattr(graph_data, "_live_parents", lambda: {})
    monkeypatch.setattr(server, "_GRAPH_CACHE", {"ts": 0, "data": None, "mail": None})
    os.utime(database, (1, 1))
    build = graph_data.build_graph
    connect = sqlite3.connect
    statements = []

    def read_connection(*args, **kwargs):
        con = connect(*args, **kwargs)
        con.set_trace_callback(statements.append)
        return con

    monkeypatch.setattr(graph_data.sqlite3, "connect", read_connection)
    def update_mail():
        with connect(database) as con:
            con.execute("UPDATE messages SET importance='normal' WHERE id=1")

    partial = server._cached_raw_graph(graph_data, lineage_only=True)
    if change == "contents":
        update_mail()
    if change == "during_upgrade":
        def build_while_mail_changes(**kwargs):
            if "lineage" in kwargs:
                update_mail()
            return build(**kwargs)

        monkeypatch.setattr(graph_data, "build_graph", build_while_mail_changes)
    if change == "no_mark":
        monkeypatch.setattr(graph_data, "mail_mark", lambda **_: None)
    full = server._cached_raw_graph(graph_data)

    history_queries = [sql for sql in statements if "WITH inbound AS" in sql]
    assert len(history_queries) == (1 if change is None else 2)
    assert full == build()
    if change in ("contents", "during_upgrade"):
        assert full["spawn"] != partial["spawn"]
    else:
        assert full["spawn"] == partial["spawn"]
        assert full["timestamp_diagnostics"] == partial["timestamp_diagnostics"]


def test_dashboard_startup_never_analyzes_the_foreign_mail_database():
    source = (ROOT / "dashboard" / "server.py").read_text(encoding="utf-8")
    assert "_analyze_mail_db" not in source
    assert 'con.execute("ANALYZE")' not in source


@pytest.mark.parametrize("project_one_has_agents", (True, False))
@pytest.mark.parametrize(
    ("project_key", "expected_names"),
    ((PROJECT, {"Parent", "Child"}), ("/other-project", {"Other"}),
     ("", {"Parent", "Child"}), ("/missing-project", set())),
)
def test_explicit_project_never_falls_back_to_another_project(
    monkeypatch, tmp_path, project_one_has_agents, project_key, expected_names
):
    """明示key不一致と未指定を、別projectにデータがあるDBで区別する。"""
    database = _make_db(tmp_path / "projects.sqlite3", "integer", retired_at=False)
    with sqlite3.connect(database) as connection:
        connection.execute("INSERT INTO projects VALUES (2, '/other-project')")
        connection.execute(
            "INSERT INTO agents VALUES (5, 2, 'Other', 'model', 'codex', '', ?, ?)",
            (BASE * 1_000_000, BASE * 1_000_000),
        )
        if not project_one_has_agents:
            connection.execute("DELETE FROM message_recipients")
            connection.execute("DELETE FROM messages")
            connection.execute("DELETE FROM agents WHERE project_id = 1")
    monkeypatch.setattr(graph_data, "DB_PATH", str(database))
    monkeypatch.setattr(graph_data, "PROJECT_HUMAN_KEY", project_key)
    monkeypatch.setattr(graph_data, "PROJECT_ID", 1)
    monkeypatch.setattr(graph_data, "_live_parents", lambda: {})

    data = graph_data.build_graph()

    if project_key == "/missing-project":
        assert data["nodes"] == data["edges"] == data["spawn"] == []
        assert data["degraded"] is True
        assert data["error"] == "Mail project not found"
    else:
        if not project_one_has_agents and project_key in (PROJECT, ""):
            expected_names = set()
        assert {node["name"] for node in data["nodes"]} == expected_names
        assert data["degraded"] is False
        assert "error" not in data


@pytest.mark.parametrize("failure", ("missing-project", "sqlite-error"))
@pytest.mark.parametrize("spawn_only", (False, True))
def test_project_resolution_errors_survive_graph_http_wrapper(
    monkeypatch, tmp_path, failure, spawn_only
):
    """DB解決の失敗理由を通常graphとspawn-onlyの両HTTP応答に残す。"""
    database = _make_db(tmp_path / "project-error.sqlite3", "integer", retired_at=False)
    if failure == "sqlite-error":
        with sqlite3.connect(database) as connection:
            connection.execute("DROP TABLE projects")
    monkeypatch.setattr(graph_data, "DB_PATH", str(database))
    monkeypatch.setattr(graph_data, "PROJECT_HUMAN_KEY", "/missing-project")
    monkeypatch.setattr(graph_data, "PROJECT_ID", 1)
    monkeypatch.setattr(graph_data, "_live_parents", lambda: {})
    data = graph_data.build_graph()
    assert data["nodes"] == data["edges"] == data["spawn"] == []
    assert data["degraded"] is True
    expected_error = (
        "Mail project lookup failed (SQLite error)"
        if failure == "sqlite-error" else "Mail project not found"
    )
    assert data["error"] == expected_error
    monkeypatch.setattr(server, "_raw_graph", lambda **kwargs: data)
    payload = server._graph_response(4, True, spawn_only)
    assert payload["nodes"] == payload["edges"] == payload["spawn"] == []
    assert payload["degraded"] is True
    assert payload["error"] == expected_error
