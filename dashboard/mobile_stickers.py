"""Phone stickers. Only the origin can resolve one. No session or pane selection."""
from ipaddress import ip_address
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import stat
import time
import threading
import re
import sqlite3
import uuid

PATH = '/api/mobile-stickers'
MAX_BYTES = 16384
_clock = time.monotonic
_reads_lock = threading.Lock()
_KEY = re.compile('[0-9a-f]{32}')
# The id human_wait.py gives the sticker it sends while an agent waits at its terminal.
_HUMAN_WAIT = re.compile('hw-[0-9a-f]{16}')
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
    if action in ('pending', 'file', 'expand', 'image-check') and set(value) == {'key'} and isinstance(value['key'], str) and _KEY.fullmatch(value['key']):
        return
    fields = {'key', 'revision', 'operation_id', 'origin_instance'}
    if action == 'reply':
        fields.add('text')
        message = value.get('text')
        if not isinstance(message, str) or not message.strip() or len(message) > 2000 or '\0' in message:
            raise ValueError
        message.encode()
    if (action not in ('reply', 'dismiss') or set(value) != fields
            or not isinstance(value['origin_instance'], str) or not _KEY.fullmatch(value['origin_instance'])
            or not isinstance(value['key'], str) or not _KEY.fullmatch(value['key'])
            or type(value['revision']) is not int or not 0 < value['revision'] < 10**18
            or not isinstance(value['operation_id'], str)):
        raise ValueError
    operation = uuid.UUID(value['operation_id'])
    if operation.version != 4 or str(operation) != value['operation_id']:
        raise ValueError


def origin(identity):
    return hashlib.sha256(identity.encode()).hexdigest()[:32]


def _file(db):
    # A ledger written before this column has no files to offer.
    return 's.file' if any(r[1] == 'file' for r in db.execute('PRAGMA table_info(sticker_requests)')) else 'NULL AS file'


def _note(path):
    """A vault note as the vault's folder name and the place inside it, or None.
    Another computer finds its own copy by this. The rest of the path stays here."""
    note = Path(path)
    if note.is_absolute() and note.suffix.lower() == '.md' and '..' not in note.parts:
        for folder in note.parents:
            if folder.name and os.path.isdir(folder/'.obsidian'):
                return str(note.relative_to(folder.parent))
    return None


def _image_origin(key, name, sender, instance, generation, path, revision):
    return hashlib.sha256(json.dumps([key, name, sender, instance, generation, path, revision]).encode()).hexdigest()


def page(db, *, summary=False, before=0):
    if not db.in_transaction:
        db.execute('BEGIN')
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sticker_requests'").fetchone():
        empty = dict(revision=0, count=0, items=[], before=None)
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='mail_instances'").fetchone():
            identity = db.execute('SELECT instance_id FROM mail_instances WHERE id=1').fetchone()
            if identity:
                empty['origin_instance'] = origin(identity[0])
        return empty
    revision = db.execute('SELECT coalesce(max(revision),0) FROM sticker_requests').fetchone()[0]
    pending = _CURRENT + " AND s.state='pending'"
    count = db.execute('SELECT count(*)' + pending).fetchone()[0]
    limit = 1 if summary else 50
    rows = db.execute("""SELECT s.handle AS key,s.revision,s.created,s.sender_name AS name,s.sender_id,s.generation,s.origin_instance AS instance,
        s.question,s.detail,s.color,s.request_id,""" + _file(db) + pending +
        ' AND s.revision<? ORDER BY s.revision DESC LIMIT ?', (before or 2**63-1, limit+1)).fetchall()
    items = [dict(r) for r in rows[:limit]]
    if summary and items:
        items[0].pop('detail')
        items[0].update(name='', question='••••')
    identity = origin(db.execute('SELECT instance_id FROM mail_instances WHERE id=1').fetchone()[0])
    for item in items:
        item['origin_instance'] = identity
        # A reply to that sticker allows nothing, so the phone shows it without OK.
        if _HUMAN_WAIT.fullmatch(item.pop('request_id')) and not summary:
            item['human_wait'] = True
        # Only the name leaves here, and a note's place in its vault. The relay asks again with the key to open it.
        sender, generation, instance = (item.pop(k) for k in ('sender_id','generation','instance'))
        path = item.pop('file')
        if path and not summary:
            item['file'] = Path(path).name[:160]
            item['image_origin'] = _image_origin(item['key'], item['name'], sender, instance, generation, path, item['revision'])
            if note := _note(path):
                item['note'] = note
    return dict(origin_instance=identity, revision=revision, count=count, items=items,
                before=items[-1]['revision'] if len(rows)>limit else None)


def waiting(db, column):
    """{sender: {count, since}} of unanswered stickers, by 'sender_id' or 'sender_name'."""
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sticker_requests'").fetchone():
        return {}
    return {sender: {'count': count, 'since': since} for sender, count, since in db.execute(
        f'SELECT s.{column},count(*),min(s.created)' + _CURRENT + f" AND s.state='pending' GROUP BY s.{column}")}


def resolve(read_db, action, value, deliver):
    validate(action, value)
    op = uuid.UUID(value['operation_id']).hex
    state = 'replied' if action == 'reply' else 'dismissed'
    digest = hashlib.sha256((action + '\0' + value.get('text', '')).encode()).hexdigest()

    def inspect():
        with read_db() as db:
            db.row_factory = sqlite3.Row
            if not db.in_transaction:
                db.execute('BEGIN')
            row = db.execute('SELECT s.*,p.human_key' + _CURRENT + ' AND s.handle=?',
                             (value['key'],)).fetchone()
            if not row or origin(row['origin_instance']) != value['origin_instance']:
                return 409, None
            if row['state'] != 'pending':
                expected = (op, state, value['revision'], digest)
                actual = tuple(dict(row).get(k) for k in
                               ('operation_id', 'state', 'operation_revision', 'operation_digest'))
                return (200 if actual == expected else 409), None
            if row['revision'] != value['revision'] or db.execute(
                    'SELECT 1 FROM sticker_requests WHERE operation_id=?', (op,)).fetchone():
                return 409, None
            return 503, row

    status, row = inspect()
    if row is None:
        return status
    resolution = dict(value, action=action)
    resolution.pop('origin_instance')
    try:
        deliver(row['human_key'], row['sender_name'], row['request_id'], resolution)
    except (OSError, RuntimeError, ValueError):
        pass
    # A concurrent writer can win the CAS or its response can be lost.
    return inspect()[0]


def _directory(*, create=False):
    root = Path(os.environ.get('AGENTSTACK_HOME') or Path.home()/'.agentstack')/'runtime'/'mobile-stickers'
    if create:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError('unsafe_sticker_directory')
    return root


def _proof(secret, port, method, path, scope, stamp):
    data = json.dumps([port, method, path, scope, stamp], separators=(',', ':')).encode()
    return hmac.digest(secret, data, 'sha256').hex()


class Bridge:
    """One relay lifetime. No secrets in URLs, peer forwarding or logs."""
    def __init__(self, config, settings_path=None):
        self.port = config.upstream_port
        self.secret = secrets.token_bytes(32)
        self.path = _directory(create=True)/secrets.token_hex(16)
        record = dict(secret=self.secret.hex(), writable=config.input_enabled,
                      owner=config.owner_login, origin=config.public_origin,
                      settings=str(settings_path.absolute()) if settings_path else None)
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'w') as out:
            json.dump(record, out)

    def header(self, method, path, *, write=False, body=b''):
        scope = 'w' if write else 'r'
        stamp = str(int(time.time())) + '.' + hashlib.sha256(body).hexdigest()
        return '.'.join((self.path.name, scope, stamp,
                         _proof(self.secret, self.port, method, path, scope, stamp)))

    def close(self):
        self.path.unlink(missing_ok=True)


def trusted(handler, *, write=False, body=None):
    headers = handler.headers
    host = handler.client_address[0]
    values = headers.get_all('X-Orrery-Stickers', [])
    if (not ip_address(host).is_loopback or len(values) != 1
            or headers.get_all('Host') != [f'{host}:{handler.server.server_port}']
            or any(k in headers for k in ('Origin', 'Sec-Fetch-Site', 'Transfer-Encoding', 'Content-Encoding'))
            or not re.fullmatch(r'[0-9a-f]{32}[.][rw][.][0-9]{1,12}[.][0-9a-f]{64}[.][0-9a-f]{64}', values[0])):
        return False
    ident, scope, stamp, digest, proof = values[0].split('.')
    if body is not None and hashlib.sha256(body).hexdigest() != digest:
        return False
    if abs(time.time()-int(stamp)) > 30 or (write and scope != 'w'):
        return False
    try:
        fd = os.open(_directory()/ident, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'r') as src:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                    or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > 8192):
                return False
            record = json.load(src)
        expected = _proof(bytes.fromhex(record['secret']), handler.server.server_port,
                          handler.command, handler.path, scope, stamp + '.' + digest)
        if not hmac.compare_digest(expected, proof) or (write and record['writable'] is not True):
            return False
        if record['settings']:
            try:
                from dashboard import mobile_settings
            except ModuleNotFoundError:
                import mobile_settings
            current = mobile_settings.load(Path(record['settings']))
            if (not current['access'] or current['owner_login'] != record['owner']
                    or current['public_origin'] != record['origin']
                    or current['upstream_port'] != handler.server.server_port
                    or (write and (not current['send'] or not current['policy_reviewed_at']))):
                return False
        return True
    except (KeyError, OSError, TypeError, ValueError, RecursionError):
        return False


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
    """Authenticate the relay before parsing, then require write authority for mutations."""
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
        raw = handler.rfile.read(size)
        if hashlib.sha256(raw).hexdigest() != headers['X-Orrery-Stickers'].split('.')[3]:
            return reply(403)
        body = json.loads(raw)
        if not isinstance(body, dict) or not isinstance(body.get('action'), str):
            raise ValueError
        action = body.pop('action')
        validate(action, body)
    except (ValueError, RecursionError):
        return reply(400)
    try:
        with read_db() as db:
            if action in ('pending', 'file', 'expand', 'image-check'):
                # Only a signed expansion creates a one-hour read for this relay.
                bridge, key = headers['X-Orrery-Stickers'].split('.')[0], body['key']
                with _reads_lock:
                    reads = vars(handler.server).setdefault('_sticker_reads', {})
                    while reads and next(iter(reads.values()))[0] <= _clock():
                        del reads[next(iter(reads))]
                    saved = reads.get((bridge, key)) if action in ('file', 'expand') else None
                row = db.execute('SELECT a.name,a.id,m.instance_id,s.generation,s.state,' + _file(db) + ',s.revision' +
                                 _CURRENT + ' AND s.handle=?', (saved[1] if saved else key,)).fetchone()
                if action == 'pending':
                    return reply(200, pending=bool(row and row[4] == 'pending'))
                path = row[5] if row and row[4] == 'pending' else None
                if saved:
                    path = saved[3] if row and row[:4] == saved[2] and (
                        row[4] in ('replied', 'dismissed') or path == saved[3]) else None
                if action == 'file':
                    return reply(200, file=path)
                if not path:
                    return reply(409)
                # Reopen tokens remain valid for viewing only. Bind crops to the live ledger.
                proof = {} if saved else dict(image_origin=_image_origin(key, *row[:4], path, row[6]))
                if action == 'image-check':
                    return reply(200, **proof)
                token = key if saved else secrets.token_hex(16)
                if not saved:
                    with _reads_lock:
                        reads[bridge, token] = (_clock()+3600, key, row[:4], path)
                        if len(reads) > 512:
                            del reads[next(iter(reads))]
                return reply(200, name=row[0], mail_agent_id=row[1], mail_instance_id=row[2], file=path, reopen=token, **proof)
            if action in ('list', 'summary'):
                db.row_factory = sqlite3.Row
                return reply(200, **page(db, summary=action == 'summary', **body))
        if not trusted(handler, write=True):
            return reply(403)
        status = resolve(read_db, action, body, deliver)
    except (OSError, sqlite3.Error, ValueError, RuntimeError):
        status = 503
    return reply(status)
