"""One recipient's Mail read receipt, without reading message content.

The watcher needs to know whether a notification it could not confirm was
already consumed by the recipient.  This is a single-row receipt lookup, not
an inbox read: no body, subject, sender or attachment is selected.
"""
from __future__ import annotations

import os
from pathlib import Path
import sqlite3


def database_path() -> Path:
    configured = os.environ.get('AGENTSTACK_MAIL_DB', '').strip()
    if configured:
        return Path(configured).expanduser()
    return Path.home() / '.agentstack' / 'mail' / 'storage.sqlite3'


def read_state(agent, message_id, *, database=None):
    """Return ``read``, ``unread``, or ``None`` when the receipt is unknown."""
    if not isinstance(agent, str) or not agent:
        return None
    if isinstance(message_id, bool):
        return None
    try:
        number = int(message_id)
    except (TypeError, ValueError):
        return None
    if number <= 0:
        return None
    path = Path(database).expanduser() if database is not None else database_path()
    try:
        connection = sqlite3.connect(
            Path(path).expanduser().absolute().as_uri() + '?mode=ro',
            uri=True, timeout=2)
    except (sqlite3.Error, OSError):
        return None
    try:
        row = connection.execute(
            'SELECT r.read_ts, r.ack_ts FROM messages m '
            'JOIN message_recipients r ON r.message_id = m.id '
            'JOIN agents a ON a.id = r.agent_id '
            'WHERE m.id = ? AND a.name = ? LIMIT 1',
            (number, agent),
        ).fetchone()
    except sqlite3.Error:
        return None
    finally:
        connection.close()
    if row is None:
        return None
    return 'read' if row[0] or row[1] else 'unread'
