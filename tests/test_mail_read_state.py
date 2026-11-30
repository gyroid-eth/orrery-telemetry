"""The receipt lookup must read only one row, never message content."""
import runpy
import sqlite3
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
read_state = runpy.run_path(str(ROOT / 'bin/lib/mail_read_state.py'))['read_state']


def _database(path, *, read_ts=None, ack_ts=None):
    with sqlite3.connect(path) as connection:
        connection.executescript(
            'CREATE TABLE agents (id INTEGER PRIMARY KEY, name TEXT);'
            'CREATE TABLE messages (id INTEGER PRIMARY KEY);'
            'CREATE TABLE message_recipients (message_id INTEGER, agent_id INTEGER,'
            ' read_ts TEXT, ack_ts TEXT);'
        )
        connection.execute("INSERT INTO agents VALUES (1, 'Reader')")
        connection.execute('INSERT INTO messages VALUES (7)')
        connection.execute('INSERT INTO message_recipients VALUES (7, 1, ?, ?)',
                           (read_ts, ack_ts))
    return path


def test_an_unread_receipt_is_distinct_from_a_read_one(tmp_path):
    path = _database(tmp_path / 'mail.sqlite3')
    assert read_state('Reader', 7, database=path) == 'unread'
    assert read_state('Reader', 7, database=tmp_path / 'missing.sqlite3') is None


@pytest.mark.parametrize('column', ['read_ts', 'ack_ts'])
def test_read_and_acknowledged_receipts_both_mean_delivered(tmp_path, column):
    stamp = '2026-11-30T00:00:00+00:00'
    path = _database(tmp_path / 'mail.sqlite3', **{column: stamp})
    assert read_state('Reader', 7, database=path) == 'read'


@pytest.mark.parametrize('agent,message_id', [('Other', 7), ('Reader', 8), ('Reader', 'x'), ('Reader', True), ('', 7)])
def test_an_unknown_pair_is_not_guessed(tmp_path, agent, message_id):
    path = _database(tmp_path / 'mail.sqlite3')
    assert read_state(agent, message_id, database=path) is None


def test_the_lookup_does_not_require_a_body_column(tmp_path):
    # The fixture schema has no messages.body_md: a receipt read must not
    # select content and must still work against this minimal shape.
    path = _database(tmp_path / 'mail.sqlite3')
    assert read_state('Reader', 7, database=path) == 'unread'
