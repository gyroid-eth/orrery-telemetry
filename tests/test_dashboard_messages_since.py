"""The new-mail poll must not fetch every old message body."""
import sqlite3

import pytest

from dashboard import server
from test_dashboard_fd_leak import _create_mail_db


@pytest.mark.parametrize("analyze", [False, True])
def test_recent_mail_filters_before_fetching_bodies(tmp_path, monkeypatch, analyze):
    db = tmp_path / "mail.sqlite3"
    _create_mail_db(db, "local")
    monkeypatch.setattr(server, "DB_PATH", str(db))
    monkeypatch.setattr(server, "_project_key", lambda: "local")
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", None)
    monkeypatch.setattr(server.time, "time", lambda: 1700000000)
    with sqlite3.connect(db) as con:
        con.executescript("""
            CREATE INDEX project_key ON projects(human_key);
            CREATE INDEX project ON messages(project_id);
            CREATE INDEX project_time ON messages(project_id, created_ts);
            CREATE UNIQUE INDEX recipients ON message_recipients(message_id, agent_id);
            INSERT INTO projects VALUES (2, 'other');
            UPDATE messages SET created_ts=datetime(1699999700, 'unixepoch');
            INSERT INTO messages SELECT 2,1,1,'fresh','body','normal',NULL,'2023-11-14 23:13:19+01:00';
            INSERT INTO messages SELECT 3,2,1,'outside','body','normal',NULL,created_ts FROM messages WHERE id=2;
            INSERT INTO message_recipients VALUES (2,1,'cc'),(2,2,'bcc'),(3,2,'to');
        """)
        if analyze:
            con.execute("ANALYZE")
    queries = []
    connect = server._db

    def traced():
        con = connect()
        con.set_trace_callback(queries.append)
        return con

    monkeypatch.setattr(server, "_db", traced)
    rows = server.messages_since_payload(0)["messages"]
    assert sorted((r["id"], r["kind"]) for r in rows) == [(2, "bcc"), (2, "cc")]
    assert not server.messages_since_payload(1699999999)["messages"]
    with sqlite3.connect(db) as con:
        sql = next(q for q in queries if "ts_unix" in q)
        plan = con.execute("EXPLAIN QUERY PLAN " + sql)
        assert any("COVERING INDEX project_time" in r[3] for r in plan)
