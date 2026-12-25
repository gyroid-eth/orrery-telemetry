"""GET /api/mail/terminal-delivery: whether each Mail's notice appeared in the recipient's terminal.

The answer is only what the watcher recorded. It is never worked out from the
read or ACK times, and reading it changes neither.
"""
import json
import sqlite3

import pytest

from dashboard import mail_signals, mobile_relay, server
from test_dashboard_topic_messages import _get

PATH = "/api/mail/terminal-delivery"
AT = 1766500000
KINDS = {"FixtureWorker": "claude-code", "FixtureReviewer": "codex", "FixtureGemini": "antigravity", "FixtureDsh": "dsh",
         "FixtureHermes": "hermes", "FixtureDaemon": "orrery-daemon", "FixtureApp": "codex-app", "FixtureDot": "orrery-dot",
         "FixtureMuse": "orrery-muse", "FixtureOther": "fixture-tool", "FixtureUnknown": ""}


def row(result, source="watcher", *, agent="FixtureWorker", mail="100"):
    return {"agent": agent, "msg_key": mail, "last_result": result, "source": source, "last_attempt_epoch": AT}


@pytest.mark.parametrize("entry,expected", [
    (row("success", "watcher-terminal"), "shown"),
    (row("session_not_found"), "no_session"),
    (row("submit_deferred"), "unconfirmed"),
    (row("session_lookup_failed"), "unconfirmed"),
    # Enter was pressed before the session ended, so the notice may have appeared.
    (row("session_not_found", "watcher-terminal"), None),
    # Not proof of anything in a terminal: already read or an older watcher, never typed, answered without a terminal.
    (row("success"), None),
    (row("below_min_importance"), None),
    (row("success", "persistent-headless-replied"), None),
    (row("headless_reply_failed", "persistent-headless"), None),
    ("success", None),
    ({"msg_key": ["100"]}, None),
])
def test_one_record_becomes_one_state_or_none(entry, expected):
    answer = mail_signals.terminal_delivery({"FixtureWorker:100": entry}, ["100"], {"100": ["FixtureWorker"]})
    assert answer == {"100": {"FixtureWorker": {"state": expected, "ts_unix": AT}} if expected else {}}


@pytest.fixture
def record(tmp_path, monkeypatch):
    """The watcher's record, and a Mail database that knows the recipients: Mails 100 to 105 went to everyone in
    this project, and Mail 200 to everyone in another one, where two names are the same."""
    db = tmp_path / "storage.sqlite3"
    with sqlite3.connect(db) as con:
        con.executescript("""CREATE TABLE projects (id INTEGER PRIMARY KEY, human_key TEXT);
            CREATE TABLE agents (id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT, program TEXT, last_active_ts TEXT);
            CREATE TABLE message_recipients (message_id INTEGER, agent_id INTEGER, PRIMARY KEY (message_id, agent_id));
            INSERT INTO projects VALUES (1, '/proj'), (2, '/elsewhere');
            INSERT INTO agents (project_id, name, program) VALUES (2, 'FixtureElsewhere', 'claude-code'),
                (2, 'FixtureWorker', 'claude-code'), (2, 'FixtureDaemon', 'claude-code');""")
        con.executemany("INSERT INTO agents (project_id, name, program) VALUES (1, ?, ?)", KINDS.items())
        con.executemany("INSERT INTO message_recipients SELECT ?, id FROM agents WHERE project_id=?",
                        [*((mail, 1) for mail in range(100, 106)), (200, 2)])
    con.close()
    monkeypatch.setattr(server, "DB_PATH", str(db))
    monkeypatch.setattr(server, "PROJECT_KEY", "/proj")
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", None)
    monkeypatch.setattr(server, "NOTIFY_STATE_FILE", str(tmp_path / "notify-state.json"))
    return tmp_path / "notify-state.json"


def test_only_recipients_in_this_project_that_run_in_a_terminal_are_listed(record):
    """The watcher keeps one record, by name, for every project and every kind of recipient."""
    names = [*KINDS, "FixtureElsewhere", "FixtureUnregistered"]
    results = {"100": ("session_not_found", "watcher"), "101": ("submit_deferred", "watcher"), "102": ("success", "watcher-terminal"),
               "200": ("success", "watcher-terminal")}
    record.write_text(json.dumps({f"{name}:{mail}": row(*result, agent=name, mail=mail) for name in names for mail, result in results.items()}))
    listed = {"FixtureWorker", "FixtureReviewer", "FixtureGemini", "FixtureDsh", "FixtureHermes"}
    status, answer = _get(server, PATH + "?ids=100,101,102,200")
    assert status == 200 and {mail: {name: found["state"] for name, found in recipients.items()}
                              for mail, recipients in answer["deliveries"].items()} == {
        "100": dict.fromkeys(listed, "no_session"), "101": dict.fromkeys(listed, "unconfirmed"), "102": dict.fromkeys(listed, "shown"), "200": {}}


def test_the_route_answers_for_each_mail_and_changes_nothing(record, monkeypatch):
    mail, before = record.with_name("storage.sqlite3"), record.with_name("storage.sqlite3").read_bytes()
    assert _get(server, PATH + "?ids=100") == (200, {"ok": True, "deliveries": {"100": {}}})  # no record yet
    saved = json.dumps({"a": row("session_not_found"), "b": row("success", "watcher-terminal", agent="FixtureReviewer"),
                        "c": row("success", "watcher-terminal", mail="101"), "d": row("session_not_found", mail="102")})
    record.write_text(saved)
    assert _get(server, PATH + "?ids=100,101,999") == (200, {"ok": True, "deliveries": {
        "100": {"FixtureWorker": {"state": "no_session", "ts_unix": AT}, "FixtureReviewer": {"state": "shown", "ts_unix": AT}},
        "101": {"FixtureWorker": {"state": "shown", "ts_unix": AT}},
        "999": {}}})
    assert record.read_text() == saved and mail.read_bytes() == before
    # Without the Mail database nobody's kind is known.
    monkeypatch.setattr(server, "DB_PATH", str(record))
    assert _get(server, PATH + "?ids=100,102") == (200, {"ok": True, "deliveries": {"100": {}, "102": {}}})
    record.write_text("{")
    assert _get(server, PATH + "?ids=100") == (200, {"ok": True, "deliveries": {"100": {}}})


@pytest.mark.parametrize("count,queries", [(3, 1), (4, 2), (6, 2)])
def test_more_mails_than_sqlite_binds_at_once_are_all_answered(record, monkeypatch, count, queries):
    """This connection binds 4 values: 3 Mails and the project fill it, and one more Mail is asked for separately."""
    asked, connect = [], server._db

    def limited():
        con = connect()
        con.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 4)
        con.set_trace_callback(asked.append)
        return con
    monkeypatch.setattr(server, "_db", limited)
    mails = [str(mail) for mail in range(100, 100 + count)]
    record.write_text(json.dumps({mail: row("success", "watcher-terminal", mail=mail) for mail in mails}))
    assert _get(server, PATH + "?ids=" + ",".join(mails)) == (200, {"ok": True, "deliveries": {
        mail: {"FixtureWorker": {"state": "shown", "ts_unix": AT}} for mail in mails}})
    assert sum("message_recipients" in sql for sql in asked) == queries


@pytest.mark.parametrize("query", ["", "?ids=", "?ids=100,", "?ids=x", "?ids=-1", "?ids=100%20101", "?id=100"])
def test_the_route_refuses_anything_but_mail_ids(query):
    status, answer = _get(server, PATH + query)
    assert status == 400 and answer["ok"] is False


def test_phones_and_other_computers_cannot_ask():
    assert PATH not in server._PEER_RELAY_ALLOWED_GET_PATHS | mobile_relay.PEER_RELAY_ALLOWED_GET_PATHS
