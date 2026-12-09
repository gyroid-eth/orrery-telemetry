"""GET /api/mail/topic: one topic's messages with every recipient, paged by message id.

An add-on that keeps one Mail topic per team board used to gather the topic
pair by pair through /api/edge-messages (200 messages per pair, every topic
together). These tests pin the read that replaces it: every recipient with its
kind and read and ack times, other topics and projects left out, the topic
matched without regard to case as Mail's fetch_topic does, newest-first pages by
``before_id`` and oldest-first reads by ``after_id`` that skip nothing beyond
``limit``, strict queries, and 503 when Mail cannot be read.
"""
from __future__ import annotations

from http.server import ThreadingHTTPServer
import json
import pathlib
import sqlite3
import threading
import urllib.error
import urllib.parse
import urllib.request

import pytest

SCHEMA = """
CREATE TABLE projects (id INTEGER PRIMARY KEY, human_key TEXT);
CREATE TABLE agents (id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT);
CREATE TABLE messages (id INTEGER PRIMARY KEY, project_id INTEGER, sender_id INTEGER, thread_id TEXT, topic TEXT,
                       subject TEXT, body_md TEXT, importance TEXT, ack_required INTEGER, created_ts TEXT);
CREATE TABLE message_recipients (message_id INTEGER, agent_id INTEGER, kind TEXT, read_ts TEXT, ack_ts TEXT,
                                 PRIMARY KEY (message_id, agent_id));
INSERT INTO projects VALUES (1, '/proj'), (2, '/other');
INSERT INTO agents VALUES (1, 1, 'CoolChief'), (2, 1, 'AceAlpha'), (3, 1, 'BoldBeta'), (4, 2, 'Elsewhere');
"""
INSTANCE_KEY = "/home/me/instance"


def _make_db(directory: pathlib.Path) -> pathlib.Path:
    db = directory / "storage.sqlite3"
    con = sqlite3.connect(db)
    con.executescript(SCHEMA)
    for number in range(1, 8):  # seven posts on the board's topic, from CoolChief
        con.execute("INSERT INTO messages VALUES (?, 1, 1, ?, 'board-demo', ?, ?, ?, ?, ?)",
                    (number, "t-%d" % number, "[demo] post %d" % number, "body %d" % number,
                     "high" if number == 7 else "normal", int(number == 7), "2026-12-09T00:00:%02d" % number))
        con.execute("INSERT INTO message_recipients VALUES (?, 3, 'bcc', NULL, NULL)", (number,))
        con.execute("INSERT INTO message_recipients VALUES (?, 2, 'to', ?, ?)",
                    (number, "2026-12-09T01:00:00" if number == 7 else None, "2026-12-09T02:00:00" if number == 7 else None))
    con.execute("INSERT INTO message_recipients VALUES (7, 1, 'cc', NULL, NULL)")  # the sender in cc: listed like anyone
    con.execute("INSERT INTO messages VALUES (8, 1, 2, NULL, 'elsewhere', 'other topic', 'x', 'normal', 0, '2026-12-09T00:00:08')")
    con.execute("INSERT INTO message_recipients VALUES (8, 1, 'to', NULL, NULL)")
    con.execute("INSERT INTO messages VALUES (9, 2, 4, NULL, 'board-demo', 'other project', 'x', 'normal', 0, '2026-12-09T00:00:09')")
    con.execute("INSERT INTO message_recipients VALUES (9, 4, 'to', NULL, NULL)")
    # A second topic: two recipients of one kind, a message with no recipient, and its name in capitals.
    con.execute("INSERT INTO messages VALUES (10, 1, 1, NULL, 'board-two', 'two', 'x', 'normal', 0, '2026-12-09T00:00:10')")
    con.execute("INSERT INTO message_recipients VALUES (10, 3, 'to', NULL, NULL), (10, 2, 'to', NULL, NULL)")
    con.execute("INSERT INTO messages VALUES (11, 1, 1, NULL, 'board-two', 'nobody', 'x', 'normal', 0, '2026-12-09T00:00:11')")
    con.execute("INSERT INTO messages VALUES (12, 1, 2, NULL, 'BOARD-TWO', 'capitals', 'x', 'normal', 0, '2026-12-09T00:00:12')")
    con.execute("INSERT INTO message_recipients VALUES (12, 1, 'to', NULL, NULL)")
    con.commit()
    con.close()
    return db


def _instance_db(directory: pathlib.Path) -> pathlib.Path:
    """A Mail in instance scope: one project, its instance id and scope mode recorded."""
    db = directory / "instance.sqlite3"
    con = sqlite3.connect(db)
    con.executescript(SCHEMA.replace("(1, '/proj'), (2, '/other')", "(1, '%s')" % INSTANCE_KEY) + """
        CREATE TABLE mail_instances (id INTEGER PRIMARY KEY, instance_id TEXT);
        INSERT INTO mail_instances VALUES (1, 'inst-1');
        CREATE TABLE namespace_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        INSERT INTO namespace_metadata VALUES ('scope_mode', 'instance');
        INSERT INTO messages VALUES (1, 1, 1, NULL, 'board-demo', 'hello', 'x', 'normal', 0, '2026-12-09T00:00:01');
        INSERT INTO message_recipients VALUES (1, 2, 'to', NULL, NULL), (1, 3, 'bcc', NULL, NULL);
    """)
    con.commit()
    con.close()
    return db


@pytest.fixture
def server(tmp_path, monkeypatch):
    """The dashboard module the other tests import, set to the test database in project scope.

    The module reads its configuration once, from the runner's HOME and environment, which may hold an installed
    Mail instance or select another mode; so the mode, the database, the project and the scope are set here,
    whoever runs the test.
    """
    from dashboard import server as module

    monkeypatch.setattr(module, "GLOBAL_MODE", False)
    monkeypatch.setattr(module, "FRESH_MODE", False)
    monkeypatch.setattr(module, "DB_PATH", str(_make_db(tmp_path)))
    monkeypatch.setattr(module, "PROJECT_KEY", "/proj")
    monkeypatch.setattr(module, "_INSTANCE_SCOPE", None)
    return module


def _ids(page):
    return [m["id"] for m in page["messages"]]


def test_a_page_carries_every_recipient_and_leaves_out_other_topics_and_projects(server):
    page = server.topic_messages_payload("board-demo")
    assert page["ok"] and page["order"] == "newest_first" and page["has_more"] is False
    assert _ids(page) == [7, 6, 5, 4, 3, 2, 1]
    newest = page["messages"][0]
    assert newest["sender"] == "CoolChief" and newest["subject"] == "[demo] post 7" and newest["body_md"] == "body 7"
    assert newest["importance"] == "high" and newest["ack_required"] is True and newest["thread_id"] == "t-7"
    assert newest["reply_to"] is None and newest["ts"] == "2026-12-09T00:00:07"
    assert newest["ts_unix"] == server._iso_to_epoch("2026-12-09T00:00:07") > 0
    assert newest["recipients"] == [
        {"name": "AceAlpha", "kind": "to", "read_ts": "2026-12-09T01:00:00", "ack_ts": "2026-12-09T02:00:00"},
        {"name": "CoolChief", "kind": "cc", "read_ts": None, "ack_ts": None},
        {"name": "BoldBeta", "kind": "bcc", "read_ts": None, "ack_ts": None},
    ]


def test_case_order_within_a_kind_and_a_message_without_recipients(server):
    page = server.topic_messages_payload("board-two")
    assert _ids(page) == [12, 11, 10]  # BOARD-TWO matches board-two, as Mail's fetch_topic matches it
    assert page["messages"][1]["recipients"] == []
    assert [r["name"] for r in page["messages"][2]["recipients"]] == ["AceAlpha", "BoldBeta"]  # one kind: by name


def test_before_id_pages_back_and_after_id_reads_forward_without_skipping(server):
    first = server.topic_messages_payload("board-demo", limit=3)
    assert _ids(first) == [7, 6, 5] and first["has_more"] and first["next_before_id"] == 5
    second = server.topic_messages_payload("board-demo", limit=3, before_id=first["next_before_id"])
    third = server.topic_messages_payload("board-demo", limit=3, before_id=second["next_before_id"])
    assert _ids(second) == [4, 3, 2] and _ids(third) == [1] and third["has_more"] is False
    # A reader that had post 2 asks for what came after it: oldest first, so nothing past the limit is skipped.
    forward = server.topic_messages_payload("board-demo", limit=2, after_id=2)
    assert forward["order"] == "oldest_first" and _ids(forward) == [3, 4]
    assert forward["has_more"] and forward["next_after_id"] == 4
    rest = server.topic_messages_payload("board-demo", limit=10, after_id=forward["next_after_id"])
    assert _ids(rest) == [5, 6, 7] and rest["has_more"] is False and rest["next_after_id"] == 7


def test_page_edges(server):
    assert server.topic_messages_payload("board-demo", limit=7)["has_more"] is False  # exactly all of them
    assert _ids(server.topic_messages_payload("board-demo", after_id=0)) == [1, 2, 3, 4, 5, 6, 7]
    for empty in (server.topic_messages_payload("board-demo", before_id=0),
                  server.topic_messages_payload("board-demo", after_id=7),
                  server.topic_messages_payload("nothing-here")):
        assert empty["ok"] and empty["messages"] == [] and empty["has_more"] is False
        assert "next_before_id" not in empty and "next_after_id" not in empty


@pytest.mark.parametrize("args, error", [
    (dict(topic=""), "topic must be"),
    (dict(topic="board demo"), "topic must be"),
    (dict(topic="x" * 65), "topic must be"),
    (dict(topic="board-demo", before_id=5, after_id=2), "do not go together"),
    (dict(topic="board-demo", before_id=-1), "message ids"),
    (dict(topic="board-demo", after_id=2**63), "message ids"),
])
def test_bad_arguments_are_refused(server, args, error):
    page = server.topic_messages_payload(**args)
    assert page["ok"] is False and error in page["error"] and not page.get("unavailable")


def test_an_unknown_project_is_an_empty_page(server, monkeypatch):
    monkeypatch.setattr(server, "PROJECT_KEY", "/not/registered")
    page = server.topic_messages_payload("board-demo")
    assert page["ok"] and page["messages"] == [] and page["has_more"] is False


def test_limit_is_clamped(server):
    assert server.topic_messages_payload("board-demo", limit=0)["count"] == 1
    assert server.topic_messages_payload("board-demo", limit=10_000)["count"] == 7  # at most 200 a page


def _get(module, path):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), module.Handler)
    httpd.timeout = 5
    worker = threading.Thread(target=httpd.handle_request, daemon=True)
    worker.start()
    try:
        url = "http://127.0.0.1:%d%s" % (httpd.server_address[1], path)
        try:
            with urllib.request.urlopen(url, timeout=10) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())
    finally:
        worker.join(timeout=10)
        httpd.server_close()


def test_the_route_answers_pages(server):
    status, page = _get(server, "/api/mail/topic?topic=board-demo&limit=2")
    assert status == 200 and _ids(page) == [7, 6] and page["next_before_id"] == 6
    status, page = _get(server, "/api/mail/topic?topic=board-demo&after_id=5")
    assert status == 200 and _ids(page) == [6, 7]
    status, page = _get(server, "/api/mail/topic")
    assert status == 400 and "topic must be" in page["error"]


@pytest.mark.parametrize("query", [
    "topic=board-demo&limit=abc",
    "topic=board-demo&before_id=9223372036854775808",  # past SQLite's 64-bit integers
    "topic=board-demo&topic=board-two",  # a key given twice
    "topic=board-demo&before=5",  # a mistyped key would otherwise page the newest messages forever
    "topic=board-demo&before_id=",  # an empty value
    "topic=",  # an empty topic, like any empty value
    "topic=board-demo&limit=-1",
    "topic=board-demo&limit=1_0",
    "topic=board-demo&limit=" + urllib.parse.quote("１０"),  # full-width digits
])
def test_the_route_refuses_a_malformed_query(server, query):
    status, page = _get(server, "/api/mail/topic?" + query)
    assert status == 400 and page["error"] == "QUERY_INVALID"


def test_a_mail_that_cannot_be_read_is_unavailable(server, tmp_path, monkeypatch):
    monkeypatch.setattr(server, "DB_PATH", str(tmp_path / "missing.sqlite3"))
    page = server.topic_messages_payload("board-demo")
    assert page["ok"] is False and page["unavailable"] and page["error"].startswith("OperationalError")
    status, body = _get(server, "/api/mail/topic?topic=board-demo")
    assert status == 503 and body["unavailable"]


def test_instance_scope_reads_its_one_project_and_refuses_another_instance(server, tmp_path, monkeypatch):
    """New installs keep one project per Mail instance: the read uses the canonical key and the dashboard's
    instance check, so it works there unchanged; a database of another instance gives no data, and the route
    answers 503 like the other reads."""
    from bin.lib.instance_scope import InstanceScope

    monkeypatch.setattr(server, "DB_PATH", str(_instance_db(tmp_path)))
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", InstanceScope(INSTANCE_KEY, frozenset(), "inst-1"))
    page = server.topic_messages_payload("board-demo")
    assert page["ok"] and _ids(page) == [1]
    assert [r["kind"] for r in page["messages"][0]["recipients"]] == ["to", "bcc"]
    opened, real_db = [], server._db

    def counted_db():
        opened.append(1)
        return real_db()

    monkeypatch.setattr(server, "_db", counted_db)
    assert _get(server, "/api/mail/topic?topic=board-demo")[0] == 200
    assert len(opened) == 1  # one connection checks the instance and reads the page
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", InstanceScope(INSTANCE_KEY, frozenset(), "inst-2"))
    with pytest.raises(sqlite3.OperationalError, match="scope mismatch"):
        server.topic_messages_payload("board-demo")  # raised for the route, which answers 503 below
    assert _get(server, "/api/mail/topic?topic=board-demo") == (503, {"error": "mail_instance_scope_unavailable"})


def test_the_api_generation_says_the_endpoint_is_there_and_it_stays_local(server):
    from dashboard.fresh_readers import ROUTES

    assert server.API_GENERATION >= 80
    assert "/api/mail/topic" not in server._PEER_RELAY_ALLOWED_GET_PATHS  # it lists bcc recipients: local only
    assert "/api/mail/topic" not in ROUTES  # the fresh runtime answers 501 for it until it has a reader
