"""A sticker's file: its path lives in the ledger only while the sticker is open."""
import http.client
import json
import sqlite3
import uuid
from types import SimpleNamespace as NS

import pytest

from agentstack_mail import peer_stickers, sticker_sync
from dashboard import mobile_history, mobile_relay as relay, mobile_stickers as notes, server
from test_mobile_relay import Store, serving
from test_mobile_stickers import authenticated, operation

BODY = 'Body marker that must never be stored'


def make_ledger(path):
    actor = NS(id=1, name='Example', project_id=1, credential_generation=1,
               registration_token=uuid.uuid4().hex)
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE mail_instances(id,instance_id);
            INSERT INTO mail_instances VALUES(1,'fixture');
            CREATE TABLE projects(id,human_key);
            INSERT INTO projects VALUES(1,'test');
            CREATE TABLE agents(id,name,project_id,credential_generation,registration_token,retired_at,program);
        """)
        db.execute("INSERT INTO agents VALUES(1,'Example',1,1,?,NULL,'codex')", (actor.registration_token,))
    return actor


def add(path, actor, file, request='one'):
    data = dict(sender=actor.name, id=actor.id, request=request, question='Question', detail='Details')
    if file:
        data['file'] = str(file)
    assert peer_stickers._record_request(path, actor, data) > 0


def rows(path):
    with sqlite3.connect(path) as db:
        db.row_factory = sqlite3.Row
        return [dict(r) for r in db.execute('SELECT * FROM sticker_requests ORDER BY revision')]


def by_desktop(action):
    def finish(path):
        row = rows(path)[0]
        assert sticker_sync.bind(path, '', dict(id=1, request='one', sender='Example'), None)
        message = dict(action=action, revision=row['revision'], operation_id=str(uuid.uuid4()),
                       key={k: row[k] for k in ('origin_instance', 'sender_id', 'request_id')})
        assert sticker_sync.dispatch(None, path, message)['code'] == 200
    return finish


def by_sql(statement):
    def finish(path):
        with sqlite3.connect(path) as db:
            db.execute(statement)
    return finish


@pytest.mark.parametrize('finish', [
    pytest.param(by_desktop('reply'), id='answered-on-another-computer'),
    pytest.param(by_desktop('dismiss'), id='closed-on-another-computer'),
    # What the release before this column runs after a rollback.
    pytest.param(by_sql("UPDATE sticker_requests SET state='replied',question=NULL,detail=NULL,"
                        "resolved=unixepoch(),revision=revision+1"), id='earlier-release'),
    pytest.param(by_sql("UPDATE agents SET retired_at='2026-01-01'"), id='sender-retired'),
    pytest.param(by_sql('UPDATE agents SET credential_generation=2'), id='sender-reissued'),
    pytest.param(by_sql('UPDATE agents SET registration_token=NULL'), id='sender-unregistered'),
    pytest.param(by_sql('DELETE FROM agents'), id='sender-deleted'),
])
def test_path_leaves_with_the_sticker(tmp_path, finish):
    path, note = tmp_path/'fixture.db', tmp_path/'plan.md'
    note.write_text(BODY)
    add(path, make_ledger(path), note)
    assert rows(path)[0]['file'] == str(note)
    assert BODY.encode() not in path.read_bytes()
    finish(path)
    assert 'plan.md' not in str(rows(path))


def test_other_stickers_and_live_senders_keep_their_files(tmp_path):
    path = tmp_path/'fixture.db'
    actor = make_ledger(path)
    add(path, actor, '/example/one.md')
    add(path, actor, '/example/two.md', 'two')
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO agents VALUES(2,'Other',1,1,'x',NULL,'codex')")
        db.execute("UPDATE agents SET retired_at='2026-01-01' WHERE id=2")
        db.execute("UPDATE agents SET registration_token='renewed' WHERE id=1")
        changed = db.execute("UPDATE sticker_requests SET state='dismissed' WHERE request_id='one'")
        assert changed.rowcount == 1
    assert [r['file'] for r in rows(path)] == [None, '/example/two.md']


def test_ledger_without_the_column_upgrades_and_rolls_back(tmp_path):
    path = tmp_path/'fixture.db'
    actor = make_ledger(path)
    add(path, actor, None)
    with sqlite3.connect(path) as db:
        for name in ('sticker_file_resolved', 'sticker_file_sender', 'sticker_file_deleted'):
            db.execute('DROP TRIGGER ' + name)
        db.execute('ALTER TABLE sticker_requests DROP COLUMN file')
        db.row_factory = sqlite3.Row
        [item] = notes.page(db)['items']
        assert item['question'] == 'Question' and 'file' not in item
    add(path, actor, '/example/plan.md', 'two')
    with sqlite3.connect(path) as db:
        db.row_factory = sqlite3.Row
        assert [i.get('file') for i in notes.page(db)['items']] == ['plan.md', None]
        db.commit()
        # An earlier release inserts without the column, and its reads ignore it.
        db.execute("""INSERT INTO sticker_requests (origin_instance,sender_id,request_id,generation,
            sender_name,digest,handle,revision,created,question,detail,color)
            VALUES('fixture',1,'three',1,'Example','d',?,3,unixepoch(),'Question',NULL,'gold')""", ('c'*32,))
        assert notes.page(db)['count'] == 3


class Cockpit(mobile_history.HistoryClient):
    """The existing clicked-path route, with its real answer shape."""
    ended = False

    def __init__(self):
        super().__init__(1)
        self.asked = []

    def _get(self, path, *, body=None, **_):
        self.asked.append((path, body))
        # The real route needs a live session only when the request names one.
        if self.ended and 'name' in body:
            return 400, dict(ok=False, error='reference_expired')
        if body['path'].endswith('.zip'):
            return 400, dict(ok=False, error='preview_not_text')
        if body['path'].endswith('big.md'):
            return 400, dict(ok=False, error='preview_text_too_large')
        return 200, dict(ok=True, kind='text', mime='text/plain', text=BODY, label='plan.md',
                         document='d'*32, document_path=body['path'])


@pytest.fixture
def phone(tmp_path, monkeypatch):
    from _dashboard_http_fixture import dashboard_http_fixture
    path = tmp_path/'fixture.db'
    monkeypatch.setenv('AGENTSTACK_HOME', str(tmp_path/'stack'))
    monkeypatch.setattr(server, 'DB_PATH', str(path))
    actor, cockpit, demo = make_ledger(path), Cockpit(), {'on': False}
    config = relay.Config('owner@example.test', 'https://phone.example.ts.net', input_enabled=True,
                          phone_policy_reviewed=True, history_enabled=True)
    phone_server = relay.make_server(config, store=Store(), test_port=0, history_client=cockpit,
                                     demo_client=NS(status=lambda: demo))
    monkeypatch.setattr(phone_server, 'ensure_known_name', lambda name: name in ('Example', 'Other'))
    with serving(dashboard_http_fixture(server)) as dashboard:
        # The signed loopback bridge between the relay and the dashboard is real.
        upstream = authenticated(dashboard)
        phone_server.mobile_stickers = upstream.stickers
        cockpit.sticker_proof = upstream.sticker_bridge.header
        cockpit.sticker_sender = lambda key: upstream.stickers('expand', key=key)
        cockpit.sticker_image_check = lambda key: upstream.stickers('image-check', key=key)
        cockpit.sticker_file = lambda key: phone_server.mobile_stickers('file', key=key).get('file')
        with serving(phone_server) as port:
            def get(url, **headers):
                client = http.client.HTTPConnection('localhost', port)
                client.request('GET', url, headers={'Host': 'phone.example.ts.net',
                                                    'Tailscale-User-Login': config.owner_login, **headers})
                response = client.getresponse()
                raw = response.read().decode()
                client.close()
                assert str(tmp_path) not in raw
                return response.status, json.loads(raw)

            def item(**headers):
                return get('/view/stickers', **headers)[1]['items'][0]

            def preview(row, name='Example'):
                return get(f"/view/conversation/preview?name={name}&ref={row['file']['ref']}")
            yield NS(path=path, actor=actor, cockpit=cockpit, demo=demo, item=item, preview=preview,
                     root=tmp_path, dashboard=dashboard)


@pytest.mark.parametrize('finish', ['reply', 'dismiss'])
def test_sticker_document_without_sender_session(phone, finish):
    path = phone.root/'slides.pptx'
    path.write_bytes(b'PK')
    add(phone.path, phone.actor, path)
    row = phone.item()
    calls = []

    def convert(route, *, body, **_):
        assert route == '/telemetry/conversation/path-image?mobile=1'
        assert set(body) == {'sticker', 'proof'}  # no session or path
        client = http.client.HTTPConnection('localhost', phone.dashboard)
        client.request('POST', notes.PATH, mobile_history.encode(dict(action='file', key=body['sticker'])),
                       {'Host': f'127.0.0.1:{phone.dashboard}', 'Content-Type': 'application/json',
                        'X-Orrery-Stickers': body['proof']})
        reply = json.loads(client.getresponse().read())
        client.close()
        calls.append(reply.get('file'))
        return 200, dict(ok=True, kind='pdf', mime='application/pdf', media='m'*32, label=path.name)

    phone.cockpit._get = convert
    status, data = phone.preview(row)
    assert calls == [str(path)]
    assert status == 200 and data['kind'] == 'pdf' and 'document_path' not in data
    by_desktop(finish)(phone.path)
    assert phone.preview(row)[0] == 410
    with pytest.raises(LookupError):
        phone.cockpit.document_stream('Example', data['media_ref'], 'GET', None)
    assert len(calls) == 1


def test_old_bridge_does_not_retry_a_sticker_as_a_path(phone):
    path = phone.root/'part.stl'
    path.write_bytes(b'solid')
    add(phone.path, phone.actor, path)
    def legacy(route, *, body, **_):
        phone.cockpit.asked.append(body)
        return 400, dict(error='invalid_query')
    phone.cockpit._get = legacy
    assert phone.preview(phone.item())[1]['error'] == 'preview_type_denied'
    assert len(phone.cockpit.asked) == 1 and 'path' not in phone.cockpit.asked[0]


def test_html_sticker_is_bounded_and_expires(phone):
    path = phone.root/'page.html'
    path.write_text('<p>Ready</p>' + ' ' * 6_700_000)
    add(phone.path, phone.actor, path)
    row = phone.item()
    assert phone.preview(row, 'Other')[0] == 410
    status, value = phone.preview(row)
    assert status == 200 and value['kind'] == 'html'
    assert value['text'] == path.read_text()
    ref = row['file']['ref']
    with pytest.raises(mobile_history.HistoryUnavailable):
        phone.cockpit.html_document('Example', ref, '6162')
    path.unlink()
    other = phone.root/'other.html'
    other.write_text(BODY)
    path.symlink_to(other)
    assert phone.preview(row)[1]['error'] == 'preview_path_denied'
    path.unlink()
    path.write_bytes(b'x' * (mobile_history.MAX_HTML_BYTES + 1))
    assert phone.preview(row)[1]['error'] == 'preview_too_large'
    by_desktop('dismiss')(phone.path)
    assert phone.preview(row)[0] == 410


def test_phone_reads_only_an_open_stickers_file(phone):
    note = phone.root/'plan.md'
    note.write_text(BODY)
    add(phone.path, phone.actor, note)
    row = phone.item()
    assert set(row['file']) == {'label', 'ref'} and row['file']['label'] == 'plan.md'
    status, value = phone.preview(row)
    assert (status, value['text']) == (200, BODY)
    assert not {'document', 'document_path'} & set(value)
    assert phone.cockpit.asked[-1][1] == dict(name='Example', path=str(note))
    assert phone.preview(row, 'Other')[0] == 410
    phone.cockpit.ended = True
    assert phone.preview(row)[1]['text'] == BODY
    asked = len(phone.cockpit.asked)
    by_desktop('reply')(phone.path)
    assert phone.preview(row) == (410, dict(ok=False, error='preview_expired'))
    assert len(phone.cockpit.asked) == asked


def test_expand_binds_agent_and_exact_file(phone):
    note = phone.root/'plan.md'
    note.write_text(BODY)
    add(phone.path, phone.actor, note)
    ticket = phone.preview(phone.item())[1]['expand']
    grant = phone.cockpit.preview('Example', ticket)
    assert grant['document_path'] == str(note)
    assert grant['mail_agent_id'] == 1 and grant['mail_instance_id'] == 'fixture'
    with pytest.raises(LookupError):
        phone.cockpit.preview('Other', ticket)
    with sqlite3.connect(phone.path) as db:
        db.execute("UPDATE sticker_requests SET file=?", (str(phone.root/'other.md'),))
    with pytest.raises(LookupError):
        phone.cockpit.preview('Example', ticket)
    by_desktop('reply')(phone.path)
    with pytest.raises(LookupError):
        phone.cockpit.preview('Example', ticket)


def test_expanded_crop_uses_the_ledger_file_and_rechecks_sender(phone):
    image = phone.root/'sample.png'
    image.write_bytes(b'image')
    add(phone.path, phone.actor, image)
    client = phone.cockpit
    row = phone.item()
    ticket = phone.preview(row)[1]['expand']
    grant = client.preview('Example', ticket)
    version = 'c'*64
    request = dict(ref=grant['ref'], image_version=version)
    client.image_region('Example', request)
    assert client.asked[-1][1] == dict(name='Example', path=str(image), image_version=version)
    with pytest.raises(mobile_history.HistoryUnavailable):
        client.image_region('Example', dict(request, ref=row['file']['ref']))
    calls = len(client.asked)
    by_desktop('reply')(phone.path)
    # Reopening remains allowed, but a resolved sticker no longer authorizes a crop.
    with pytest.raises(mobile_history.HistoryUnavailable, match='sticker_closed'):
        client.image_region('Example', request)
    assert len(client.asked) == calls
    assert client.preview('Example', grant['ref'])['document_path'] == str(image)
    calls = len(client.asked)
    with sqlite3.connect(phone.path) as db:
        db.execute('UPDATE agents SET credential_generation=2')
    with pytest.raises(mobile_history.HistoryUnavailable, match='sticker_closed'):
        client.image_region('Example', request)
    with pytest.raises(LookupError):
        client.preview('Example', grant['ref'])
    assert len(client.asked) == calls


@pytest.mark.parametrize('finish',['reply','dismiss'])
def test_only_expanded_file_survives_close_for_an_hour(phone, monkeypatch, finish):
    now = [100]
    monkeypatch.setattr(notes, '_clock', lambda: now[0], raising=False)
    file = phone.root/'plan.md'
    file.write_text(BODY)
    add(phone.path, phone.actor, file)
    row = phone.item()
    ticket = phone.preview(row)[1]['expand']
    client = phone.cockpit
    full = client.preview('Example', ticket)['ref']
    other = phone.root/'private.md'
    other.write_text('Private')
    add(phone.path, phone.actor, other, 'two')
    unopened = phone.item()
    by_desktop(finish)(phone.path)
    with sqlite3.connect(phone.path) as db:
        db.execute("UPDATE sticker_requests SET state='dismissed' WHERE request_id='two'")
    assert phone.preview(row)[0] == phone.preview(unopened)[0] == 410
    with pytest.raises(LookupError):
        client.preview('Example', ticket)
    alias = client._resolve_ref('Example', full, 'preview')[1]
    assert authenticated(phone.dashboard).stickers('file', key=alias)['file'] is None
    for elapsed in (901, 3599):
        now[0] = 100 + elapsed
        assert client.preview('Example', full)['document_path'] == str(file)
    now[0] += 1
    with pytest.raises(LookupError):
        client.preview('Example', full)


def test_only_a_vault_note_names_its_place(phone):
    vault = phone.root/'private/研究 Vault'
    (vault/'.obsidian').mkdir(parents=True)
    (vault/'日誌').mkdir()
    def place(file):
        with sqlite3.connect(phone.path) as db:
            db.execute('UPDATE sticker_requests SET file=?', (str(file),))
        row = phone.item()
        assert 'note' not in row and row['file']['label'] == file.name
        return row['file'].get('note')
    add(phone.path, phone.actor, '/example/first.md')
    assert place(vault/'日誌/plan 1.md') == '研究 Vault/日誌/plan 1.md'
    assert place(vault/'README.MD') == '研究 Vault/README.MD'
    # The nearest vault: less of the path leaves.
    (vault/'日誌/.obsidian').mkdir()
    assert place(vault/'日誌/plan 1.md') == '日誌/plan 1.md'
    for file in (vault/'chart.png', phone.root/'private/loose.md', vault/'../loose.md'):
        assert place(file) is None
    with server._db() as db:
        db.row_factory = sqlite3.Row
        assert not {'file', 'note'} & set(notes.page(db, summary=True)['items'][0])


@pytest.mark.parametrize('name,exists,error', [
    ('gone.md', False, 'preview_not_found'), ('big.md', True, 'preview_text_too_large'),
    ('sample.zip', True, 'preview_not_text')])
def test_unreadable_file_has_a_reason_and_can_still_be_answered(phone, name, exists, error):
    if exists:
        (phone.root/name).write_text('x')
    add(phone.path, phone.actor, phone.root/name)
    row = phone.item()
    assert phone.preview(row) == (200, dict(ok=False, error=error))
    with server._db() as db:
        assert notes._file(db) == 's.file'
    sent = []
    notes.resolve(server._db, 'reply', dict(operation(row), text='Yes'), lambda *a: sent.append(a))
    assert len(sent) == 1


@pytest.mark.parametrize('demo', [{'on': True}, {}], ids=['on', 'unreadable'])
def test_demo_keeps_the_file_readable(phone, demo):
    note = phone.root/'plan.md'
    note.write_text(BODY)
    add(phone.path, phone.actor, note)
    phone.demo.clear()
    phone.demo.update(demo)
    assert phone.preview(phone.item())[1]['text'] == BODY
