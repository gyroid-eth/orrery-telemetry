"""Roster rows say whose stickers still wait, and never call an unreadable ledger zero."""
import sqlite3
from types import SimpleNamespace

import pytest

from agentstack_mail import peer_stickers
from dashboard import server

HARNESSES = ("claude-code", "codex-cli", "antigravity", "dsh", "hermes")


@pytest.fixture
def mail(tmp_path, monkeypatch):
    path = tmp_path / "mail.db"
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE projects(id INTEGER PRIMARY KEY, human_key TEXT);
            CREATE TABLE mail_instances(id INTEGER PRIMARY KEY, instance_id TEXT);
            CREATE TABLE namespace_metadata(key TEXT, value TEXT);
            CREATE TABLE agents(id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT, program TEXT,
                retired_at TEXT, credential_generation INTEGER, registration_token TEXT);
            INSERT INTO projects VALUES(1, '/fixture');
            INSERT INTO mail_instances VALUES(1, 'fixture-instance');
            INSERT INTO namespace_metadata VALUES('scope_mode', 'instance');
        """)
        for number, program in enumerate(HARNESSES, 1):
            db.execute("INSERT INTO agents VALUES(?,1,?,?,NULL,1,'fixture')", (number, f"Agent{number}", program))
    monkeypatch.setattr(server, "DB_PATH", str(path))
    return path


@pytest.fixture(params=["name", "instance"])
def scope(request, monkeypatch):
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", None if request.param == "name" else SimpleNamespace(
        mail_instance_id="fixture-instance", canonical_project_key="/fixture"))


def ask(path, number, request, created):
    sender = SimpleNamespace(id=number, project_id=1, name=f"Agent{number}", credential_generation=1,
                             registration_token="fixture")
    assert type(peer_stickers._record_request(
        path, sender, dict(request=request, question="Private?", detail=None))) is int
    with sqlite3.connect(path) as db:
        db.execute("UPDATE sticker_requests SET created=? WHERE sender_id=? AND request_id=?", (created, number, request))


def rows(*running):
    made = [dict(name=f"Agent{n}", mail_agent_id=n, running=n in running) for n in range(1, 6)]
    server._add_open_stickers(made)
    return [row.get("open_stickers", "absent") for row in made]


NONE = {"count": 0, "since": None}


@pytest.mark.parametrize("number", range(1, 6), ids=HARNESSES)
def test_each_harness_gets_its_own_count_and_oldest_time(mail, scope, number):
    ask(mail, number, "later", 300)
    ask(mail, number, "first", 200)
    assert rows(1, 2, 3, 4, 5) == [{"count": 2, "since": 200} if n == number else NONE for n in range(1, 6)]
    with sqlite3.connect(mail) as db:
        db.execute("UPDATE sticker_requests SET state='replied' WHERE request_id='first'")
    assert rows(1, 2, 3, 4, 5)[number - 1] == {"count": 1, "since": 300}


@pytest.mark.parametrize("display", ["shown", "unsent", "unconfirmed"])
def test_time_and_the_screen_never_close_a_sticker(mail, scope, display):
    ask(mail, 1, "old", 200)
    ask(mail, 1, "closed", 100)
    with sqlite3.connect(mail) as db:
        db.execute("UPDATE sticker_requests SET display_status=?", (display,))
        db.execute("UPDATE sticker_requests SET state='dismissed' WHERE request_id='closed'")
    ask(mail, 2, "new", 300)  # Writing the ledger does not prune the old one.
    assert rows(1, 2, 3)[:3] == [{"count": 1, "since": 200}, {"count": 1, "since": 300}, NONE]


def test_a_revoked_sender_has_nothing_to_answer(mail, scope):
    ask(mail, 1, "one", 200)
    ask(mail, 2, "two", 200)
    with sqlite3.connect(mail) as db:
        db.execute("UPDATE agents SET credential_generation=2 WHERE id=1")
        db.execute("UPDATE agents SET retired_at='2026-01-01' WHERE id=2")
    assert rows(1, 2)[:2] == [NONE, NONE]


def test_a_stopped_sender_keeps_its_waiting_sticker(mail, scope):
    assert rows(1) == [NONE] + ["absent"] * 4  # No sticker was ever sent, so there is no ledger yet.
    ask(mail, 2, "one", 200)
    assert rows(1) == [NONE, {"count": 1, "since": 200}] + ["absent"] * 3


def test_an_unreadable_ledger_is_not_zero(mail, scope, tmp_path, monkeypatch):
    ask(mail, 1, "one", 200)
    monkeypatch.setattr(server, "DB_PATH", str(tmp_path / "missing.db"))
    assert rows(1, 2) == [None, None] + ["absent"] * 3


def test_a_pane_without_a_mail_identity_is_unknown(mail, monkeypatch):
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", SimpleNamespace(
        mail_instance_id="fixture-instance", canonical_project_key="/fixture"))
    ask(mail, 1, "one", 200)
    pane = dict(name="Agent1", mail_agent_id=None, running=True)
    server._add_open_stickers([pane])
    assert pane["open_stickers"] is None


def test_a_paired_machine_shows_the_row_as_it_came():
    machine = dict(
        id="peer-b", mail_instance_id="peer-b", peer_id="b", name="b", slug="b", glyph="●", glyph_id="circle",
        emoji=None, color="#fff", tone_token="peer-a", pattern_id="solid")
    row = dict(name="Agent1", category="agent", program="codex-cli", running=True)
    for value in ({"count": 1, "since": 200}, None):
        # The previous roster of a peer that did not answer keeps its stickers.
        for stale in (False, True):
            entry = server._format_peer_snapshot_agent(
                dict(row, open_stickers=value), machine, is_local=False, directory_stale=stale)
            assert entry["open_stickers"] == value
    assert "open_stickers" not in server._format_peer_snapshot_agent(row, machine, is_local=False, directory_stale=False)
