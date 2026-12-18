"""Phone stickers. Only the origin can resolve one. No session or pane selection."""
from ipaddress import ip_address
import json
import re
import sqlite3
import uuid

PATH = '/api/mobile-stickers'
MAX_BYTES = 16384
_KEY = re.compile('[0-9a-f]{32}')
_CURRENT = """ FROM sticker_requests s
    JOIN mail_instances m ON m.id=1 AND m.instance_id=s.origin_instance
    JOIN agents a ON a.id=s.sender_id AND a.name=s.sender_name
    JOIN projects p ON p.id=a.project_id
    WHERE a.retired_at IS NULL AND a.credential_generation=s.generation
    AND a.registration_token IS NOT NULL AND a.program!='peer-mail' """


def validate(action, value):
    if not isinstance(value, dict):
        raise ValueError
    if action in ('list', 'summary'):
        if set(value) - {'before'} or type(value.get('before', 0)) is not int or not 0 <= value.get('before', 0) < 2**63:
            raise ValueError
        return
    fields = {'key', 'revision', 'operation_id'}
    if action == 'reply':
        fields.add('text')
        message = value.get('text')
        if not isinstance(message, str) or not message.strip() or len(message) > 2000 or '\0' in message:
            raise ValueError
        message.encode()
    if (action not in ('reply', 'dismiss') or set(value) != fields
            or not isinstance(value['key'], str) or not _KEY.fullmatch(value['key'])
            or type(value['revision']) is not int or not 0 < value['revision'] < 10**18
            or not isinstance(value['operation_id'], str)):
        raise ValueError
    operation = uuid.UUID(value['operation_id'])
    if operation.version != 4 or str(operation) != value['operation_id']:
        raise ValueError


def page(db, *, summary=False, before=0):
    if not db.in_transaction:
        db.execute('BEGIN')
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sticker_requests'").fetchone():
        return dict(revision=0, count=0, items=[], before=None)
    revision = db.execute('SELECT coalesce(max(revision),0) FROM sticker_requests').fetchone()[0]
    pending = _CURRENT + " AND s.state='pending'"
    count = db.execute('SELECT count(*)' + pending).fetchone()[0]
    limit = 1 if summary else 50
    rows = db.execute("""SELECT s.handle AS key,s.revision,s.created,s.sender_name AS name,
        s.question,s.detail,s.color""" + pending +
        ' AND s.revision<? ORDER BY s.revision DESC LIMIT ?', (before or 2**63-1, limit+1)).fetchall()
    items = [dict(r) for r in rows[:limit]]
    if summary and items:
        items[0].pop('detail')
    return dict(revision=revision, count=count, items=items,
                before=items[-1]['revision'] if len(rows)>limit else None)


def resolve(read_db, action, value, deliver):
    validate(action, value)
    op = uuid.UUID(value['operation_id']).hex
    state = 'replied' if action == 'reply' else 'dismissed'
    with read_db() as db:
        db.row_factory = sqlite3.Row
        row = db.execute('SELECT s.state,s.revision,s.request_id,s.sender_name,s.operation_id,p.human_key' + _CURRENT + ' AND s.handle=?', (value['key'],)).fetchone()
        if not row:
            return 409
        if row['state'] != 'pending':
            return 200 if (row['operation_id'], row['state']) == (op, state) else 409
        if row['revision'] != value['revision'] or db.execute(
                'SELECT 1 FROM sticker_requests WHERE operation_id=?', (op,)).fetchone():
            return 409
    # No open transaction across MCP. Mail verifies the owner and performs
    # the compare-and-swap together with any message and recipient writes.
    verified = deliver(row['human_key'], row['sender_name'], row['request_id'], dict(value,action=action))
    with read_db() as db:
        current = db.execute('SELECT state,operation_id FROM sticker_requests WHERE handle=?',
                             (value['key'],)).fetchone()
        if tuple(current or ()) == (state, op):
            return 200 if verified else 503
        return 503 if current and current[0] == 'pending' else 409


def trusted(handler):
    headers = handler.headers
    host = handler.client_address[0]
    return (ip_address(host).is_loopback
            and headers.get_all('Host') == [f'{host}:{handler.server.server_port}']
            and headers.get_all('X-Orrery-Stickers') == ['1']
            and not any(k in headers for k in ('Origin', 'Sec-Fetch-Site', 'Transfer-Encoding', 'Content-Encoding')))


def with_summary(handler, body, read_db):
    if not trusted(handler):
        return body
    try:
        with read_db() as db:
            db.row_factory = sqlite3.Row
            summary = page(db, summary=True)
        payload = json.loads(body)
        payload['stickers'] = dict(summary, status=200)
        return json.dumps(payload, separators=(',', ':')).encode()
    except (OSError, sqlite3.Error, ValueError):
        return body


def internal(handler, path, read_db, deliver):
    """Non-browser loopback adapter, reached only with a fixed private header."""
    handler.close_connection = True
    def reply(status, **fields):
        handler._send(status, json.dumps(dict(fields, status=status)).encode(), 'application/json; charset=utf-8')
    headers = handler.headers
    if (not path or handler.path != PATH or not trusted(handler)
            or headers.get_all('Content-Type') != ['application/json']
            or len(headers.get_all('Content-Length', [])) != 1):
        return reply(403)
    try:
        size = int(headers['Content-Length'])
        if not 0 < size <= MAX_BYTES:
            raise ValueError
        body = json.loads(handler.rfile.read(size))
        if not isinstance(body, dict) or not isinstance(body.get('action'), str):
            raise ValueError
        action = body.pop('action')
        validate(action, body)
    except (ValueError, RecursionError):
        return reply(400)
    try:
        with read_db() as db:
            if action in ('list', 'summary'):
                db.row_factory = sqlite3.Row
                return reply(200, **page(db, summary=action == 'summary', **body))
        status = resolve(read_db, action, body, deliver)
    except (OSError, sqlite3.Error, ValueError, RuntimeError):
        status = 503
    return reply(status)
