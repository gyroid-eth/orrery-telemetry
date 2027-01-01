"""Metadata-only Mail reads: real SQLite, mixed timestamps, no mailbox writes."""
from datetime import datetime, timezone
import sqlite3
import time

import pytest

from dashboard import graph_data


@pytest.fixture
def mail():
    con = sqlite3.connect(':memory:')
    con.row_factory = sqlite3.Row
    con.executescript('''
        CREATE TABLE agents(id INTEGER PRIMARY KEY,project_id INTEGER,name TEXT);
        CREATE TABLE messages(id INTEGER PRIMARY KEY,project_id INTEGER,sender_id INTEGER,created_ts,
                              subject TEXT,body_md TEXT);
        CREATE TABLE message_recipients(message_id INTEGER,agent_id INTEGER,kind TEXT,read_ts,ack_ts,
                                       PRIMARY KEY(message_id,agent_id));
        INSERT INTO agents VALUES(1,1,'Alpha'),(2,1,'Beta'),(3,1,'Gamma'),(4,1,'Blind'),(5,2,'Other');
    ''')
    now = 1792915200
    stamps = [now * 1_000_000 - 60_000_000,
              datetime.fromtimestamp(now - 120, timezone.utc).isoformat(),
              (now - 7200) * 1_000_000,
              datetime.fromtimestamp(now - 172800, timezone.utc).isoformat(),
              'invalid-date']
    con.executemany('INSERT INTO messages VALUES(?,1,1,?,?,?)',
                    [(i + 1, stamp, 'NEVER-SUBJECT', 'NEVER-BODY') for i, stamp in enumerate(stamps)])
    con.executemany('INSERT INTO message_recipients VALUES(?,?,?,?,?)',
                    [(i, 2, 'to', None, None) for i in range(1, 6)] +
                    [(1, 3, 'cc', None, None), (1, 4, 'bcc', None, None),
                     (1, 5, 'to', None, None)])
    yield con, now
    con.close()


@pytest.mark.parametrize('body, expected', [
    ('- **WSL の live**: master `a1b3b4e9`', 'WSL の live: master a1b3b4e9'),
    ('> 1. [**See this**](https://example.org/a_(b)) and `a_b * c`', 'See this and a_b * c'),
    ('\n>\n> * A_B x*y **done**\nprivate', 'A_B x*y done'),
])
def test_activity_preview_plain_text(body, expected):
    assert graph_data._preview_line(body) == expected


def test_activity_preview_is_bounded_and_scoped(mail):
    con, now = mail
    con.execute("UPDATE messages SET subject=?,body_md=? WHERE id=1",
                ("題"*200, "\n```md\n### " + "空"*150 + "\nprivate second line"))
    con.execute("ALTER TABLE agents ADD COLUMN program TEXT")
    con.execute("UPDATE agents SET program='peer-mail' WHERE id=3")
    traced = []
    con.set_trace_callback(traced.append)
    page = graph_data.mobile_mail_page(con, 1, '15m', now=now, include_shadow=True, preview=True)
    assert len([q for q in traced if 'body_md' in q]) == 1
    assert len(page['previews']) == 2
    assert all(e['target'] == 'Beta' for e in page['events'] if e['key'] in page['previews'])
    assert ('題'*160, '空'*120) in page['previews'].values()
    assert 'private second line' not in str(page)
    assert 'previews' not in graph_data.mobile_mail_page(con, 1, '15m', now=now)
    con.execute("UPDATE agents SET name='Gamma@air' WHERE id=3")
    page = graph_data.mobile_mail_page(con, 1, '15m', now=now, include_shadow=True, preview=True)
    assert len(page['previews']) == 3
    assert not con.execute('SELECT 1 FROM message_recipients WHERE read_ts OR ack_ts').fetchone()


def test_recipient_row_counts_window_and_event_metadata(mail):
    con, now = mail
    traced = []
    con.set_trace_callback(traced.append)
    recent = graph_data.mobile_mail_metadata(con, 1, '15m', now=now)
    assert recent['status'] == 'available'
    assert {(e['source'], e['target'], e['kind'], e['count']) for e in recent['edges']} == {
        ('Alpha', 'Beta', 'to', 2), ('Alpha', 'Gamma', 'cc', 1)}
    assert len(recent['events']) == 3
    assert {e['event_at'] for e in recent['events']} == {now - 60, now - 120}
    assert all(set(e) == {'key', 'source', 'target', 'kind', 'count', 'event_at'} for e in recent['events'])
    assert len({e['key'] for e in recent['events']}) == 3
    assert recent['events'] == graph_data.mobile_mail_metadata(con, 1, '15m', now=now)['events']
    assert sum(e['count'] for e in graph_data.mobile_mail_metadata(con, 1, 'day', now=now)['edges']) == 4
    all_time = graph_data.mobile_mail_metadata(con, 1, 'all', now=now)
    assert sum(e['count'] for e in all_time['edges']) == 5
    assert all_time['invalid_timestamps'] == 1
    assert all_time['degraded'] is True
    assert not any('subject' in q.lower() or 'body_md' in q.lower() for q in traced)
    assert con.execute('SELECT count(*) FROM message_recipients WHERE read_ts IS NOT NULL OR ack_ts IS NOT NULL').fetchone()[0] == 0


def test_unknown_window_and_limits_are_explicit(mail):
    con, now = mail
    with pytest.raises(ValueError):
        graph_data.mobile_mail_metadata(con, 1, 'arbitrary', now=now)
    result = graph_data.mobile_mail_metadata(con, 1, 'all', now=now, event_limit=2)
    assert len(result['events']) == 2
    assert result['events_truncated'] is True
    assert sum(e['count'] for e in result['edges']) == 5


def test_real_dashboard_metadata_route_refuses_unavailable_and_global(mail,tmp_path,monkeypatch):
    import http.client
    import sys
    import threading
    from dashboard import server
    from _dashboard_http_fixture import dashboard_http_fixture
    con,_=mail;path=tmp_path/'fixture.sqlite3'
    con.commit()
    with sqlite3.connect(path) as copied:con.backup(copied)
    monkeypatch.setitem(sys.modules,'graph_data',graph_data)
    monkeypatch.setattr(graph_data,'PROJECT_HUMAN_KEY','')
    monkeypatch.setattr(graph_data,'PROJECT_ID',1)
    monkeypatch.setattr(server,'_INSTANCE_SCOPE',None)
    monkeypatch.setattr(server,'DB_PATH',str(path))
    httpd=dashboard_http_fixture(server);worker=threading.Thread(target=httpd.serve_forever,daemon=True);worker.start()
    def get(query=''):
        c=http.client.HTTPConnection('127.0.0.1',httpd.server_port,timeout=3)
        try:
            c.request('GET','/api/mobile-mail'+query)
            r=c.getresponse();return r.status,r.read()
        finally:c.close()
    try:
        assert get('?window=all')[0]==200
        assert get('?window=all&window=day')[0]==400
        monkeypatch.setattr(server,'DB_PATH',str(tmp_path/'missing.sqlite3'))
        status,body=get();assert status==503 and b'unavailable' in body
    finally:
        httpd.shutdown();httpd.server_close();worker.join(3)
        assert not worker.is_alive()


def test_approved_synthetic_roster_period_counts_and_projection():
    import json
    from pathlib import Path
    from dashboard.mobile_projection import SnapshotStore
    fixture=json.loads((Path(__file__).parent/'fixtures/mobile_snapshot.json').read_text())
    con=sqlite3.connect(':memory:');con.row_factory=sqlite3.Row;now=1792915200
    try:
        con.executescript('CREATE TABLE agents(id INTEGER PRIMARY KEY,project_id INTEGER,name TEXT);CREATE TABLE messages(id INTEGER PRIMARY KEY,project_id INTEGER,sender_id INTEGER,created_ts);CREATE TABLE message_recipients(message_id INTEGER,agent_id INTEGER,kind TEXT,PRIMARY KEY(message_id,agent_id));')
        ids={a['name']:i+1 for i,a in enumerate(fixture['agents'])}
        con.executemany('INSERT INTO agents VALUES(?,1,?)',[(i,n) for n,i in ids.items()])
        for i,row in enumerate(fixture['recipient_rows'],1):
            con.execute('INSERT INTO messages VALUES(?,1,?,?)',(i,ids[row['source']],(now-row['age_seconds'])*1000000))
            con.execute('INSERT INTO message_recipients VALUES(?,?,?)',(i,ids[row['target']],row['kind']))
        def fetch(key):
            if key=='agents':return {'agents':fixture['agents']}
            if key=='graph':return {'nodes':fixture['agents'],'spawn':fixture['spawn']}
            return graph_data.mobile_mail_metadata(con,1,key[5:],now=now)
        store=SnapshotStore(fetch,clock=lambda:now)
        all_time=store.snapshot('all');recent=store.snapshot('15m');day=store.snapshot('day')
        assert len(all_time['agents'])==36 and len(all_time['graph']['edges'])==47
        assert len(all_time['graph']['spawn'])==5 and len(all_time['timeline']['mail'])==82
        assert [len(x['graph']['edges']) for x in (recent,day)]==[7,25]
        unknown=next(a for a in all_time['agents'] if a['name']=='BrightHopper')
        assert unknown['running'] is None and unknown['ctx_used'] is None
        assert all_time['timeline']['states']==[] and all_time['quota']['status']=='unavailable'
    finally:con.close()


def test_fine_period_sql_counts_and_inclusive_mixed_timestamp_boundary(mail):
    con,now=mail
    assert sum(e['count'] for e in graph_data.mobile_mail_metadata(con,1,'m60',now=now)['edges'])==3
    assert sum(e['count'] for e in graph_data.mobile_mail_metadata(con,1,'m180',now=now)['edges'])==4
    con.executemany('INSERT INTO messages VALUES(?,1,1,?,?,?)',[
        (10,(now-3600)*1000000,'SUBJECT','BODY'),
        (11,(now-3600)*1000000-1,'SUBJECT','BODY'),
        (12,datetime.fromtimestamp(now-3600,timezone.utc).isoformat(),'SUBJECT','BODY')])
    con.executemany('INSERT INTO message_recipients VALUES(?,2,\'to\',NULL,NULL)',[(10,),(11,),(12,)])
    result=graph_data.mobile_mail_metadata(con,1,'m60',now=now)
    assert sum(e['count'] for e in result['edges'])==5
    assert sum(e['event_at']==now-3600 for e in result['events'])==2
    for period in ('m0','m1','m31','m43215','m1.5','m-15','m00015'):
        with pytest.raises(ValueError):graph_data.mobile_mail_metadata(con,1,period,now=now)


def test_detail_resolves_exact_delivery_before_bounded_content(mail):
    con,now=mail
    recent=graph_data.mobile_mail_metadata(con,1,'day',now=now)
    event=recent['events'][0]
    content=graph_data.mobile_mail_detail(con,1,'day',event['key'],now=now)
    assert content['event']==event and content['subject']=='NEVER-SUBJECT'
    assert content['body']=='NEVER-BODY'
    revision=graph_data.mobile_mail_detail(con,1,'day',event['key'],mode='revision',now=now)
    assert revision['revision']==content['revision'] and 'body' not in revision and 'subject' not in revision
    trace=[];con.set_trace_callback(trace.append)
    with pytest.raises(LookupError):
        graph_data.mobile_mail_detail(con,1,'day','f'*32,now=now)
    assert not any('body_md' in sql.lower() or 'subject' in sql.lower() for sql in trace)
    assert con.execute('SELECT count(*) FROM message_recipients WHERE read_ts IS NOT NULL OR ack_ts IS NOT NULL').fetchone()[0]==0


def test_graph_preview_reads_only_subject_of_a_canonical_delivery(mail):
    con,now=mail
    con.execute("ALTER TABLE messages ADD COLUMN importance DEFAULT 'high'")
    con.execute('UPDATE messages SET subject=?',('サ'*170,))
    event=graph_data.mobile_mail_metadata(con,1,'15m',now=now)['events'][0]
    trace=[]
    con.set_trace_callback(trace.append)
    result=graph_data.mobile_mail_detail(con,1,'15m',event['key'],mode='subject',now=now)
    assert result==dict(scope=result['scope'],event=event,subject='サ'*160,importance='high')
    assert not any('body_md' in sql.lower() for sql in trace)
    with pytest.raises(LookupError):
        graph_data.mobile_mail_detail(con,1,'15m','f'*32,mode='subject',now=now)
    with pytest.raises(LookupError):
        graph_data.mobile_mail_detail(con,1,'15m',event['key'],mode='subject',now=now+900)


def test_mail_cursor_reaches_older_event_without_exposing_content(mail):
    import json
    con,now=mail;registry=graph_data.MobileMailCursors(clock=lambda:now)
    head=graph_data.mobile_mail_metadata(con,1,'all',now=now,event_limit=2,cursors=registry)
    assert head['next_cursor'] and len(head['scope'])==32
    page=graph_data.mobile_mail_page(con,1,'all',head['next_cursor'],now=now,cursors=registry)
    assert not {e['key'] for e in page['events']} & {e['key'] for e in head['events']}
    assert 'NEVER' not in json.dumps(page)
    assert page['next_cursor']
    last=graph_data.mobile_mail_page(con,1,'all',page['next_cursor'],now=now,cursors=registry)
    old=next(e for e in last['events'] if e['event_at']<now-86400)
    assert graph_data.mobile_mail_detail(con,1,'all',old['key'],now=now)['body']=='NEVER-BODY'


def test_exact_detail_rejects_bcc_project_deleted_or_changed_delivery_before_content(mail):
    import hashlib
    con,now=mail;trace=[];con.set_trace_callback(trace.append)
    key=lambda mid,rid:hashlib.sha256(f'1:{mid}:{rid}'.encode()).hexdigest()[:32]
    for pid,event in [(1,key(1,4)),(1,key(1,5)),(2,key(1,2))]:
        trace.clear()
        with pytest.raises(LookupError):graph_data.mobile_mail_detail(con,pid,'all',event,now=now)
        assert not any('body_md' in q.lower() or 'subject' in q.lower() for q in trace)
    con.execute("UPDATE message_recipients SET kind='bcc' WHERE message_id=1 AND agent_id=2")
    trace.clear()
    with pytest.raises(LookupError):graph_data.mobile_mail_detail(con,1,'all',key(1,2),now=now)
    assert not any('body_md' in q.lower() for q in trace)


def test_content_caps_literal_utf8_and_revision_changes(mail):
    con,now=mail;event=graph_data.mobile_mail_metadata(con,1,'day',now=now)['events'][0]
    hostile='<img src="https://invalid.test/" onerror="alert(1)">\n'
    con.execute('UPDATE messages SET subject=?,body_md=? WHERE id=1',('S'*513,hostile+'猫'*30000))
    result=graph_data.mobile_mail_detail(con,1,'day',event['key'],now=now)
    assert result['body'].startswith(hostile) and len(result['body'].encode())<=65536
    assert len(result['subject'])==512 and result['subject_truncated'] and result['body_truncated']
    con.execute("UPDATE messages SET body_md='Changed' WHERE id=1")
    changed=graph_data.mobile_mail_detail(con,1,'day',event['key'],now=now)
    assert changed['revision']!=result['revision']
    con.execute('DELETE FROM messages WHERE id=1')
    with pytest.raises(LookupError):graph_data.mobile_mail_detail(con,1,'day',event['key'],now=now)


def test_pair_filter_before_limit_and_cursor_context_expiry(mail):
    con,now=mail;clock=[0];registry=graph_data.MobileMailCursors(clock=lambda:clock[0])
    con.executemany('INSERT INTO messages VALUES(?,1,1,?,?,?)',[(i,(now-1)*1000000,'SECRET','BODY') for i in range(100,310)])
    con.executemany("INSERT INTO message_recipients VALUES(?,3,'to',NULL,NULL)",[(i,) for i in range(100,310)])
    page=graph_data.mobile_mail_page(con,1,'all',now=now,cursors=registry,pair=('Alpha','Beta'),direction='forward')
    assert len(page['events'])==4 and all(e['target']=='Beta' for e in page['events'])
    reverse=graph_data.mobile_mail_page(con,1,'all',now=now,pair=('Alpha','Beta'),direction='reverse')
    assert reverse['events']==[]
    head=graph_data.mobile_mail_metadata(con,1,'all',now=now,cursors=registry)
    token=head['next_cursor'];assert token
    for opts in ({'window':'day'},{'window':'all','pair':('Alpha','Beta')},{'window':'all','pid':2}):
        opts={'pid':1,**opts}
        with pytest.raises(LookupError):graph_data.mobile_mail_page(con,cursor=token,now=now,cursors=registry,**opts)
    page=graph_data.mobile_mail_page(con,1,'all',token,now=now,cursors=registry)
    assert not {e['key'] for e in page['events']} & {e['key'] for e in head['events']}
    clock[0]=600
    with pytest.raises(LookupError):graph_data.mobile_mail_page(con,1,'all',token,now=now,cursors=registry)
    assert len(registry._items)==0


def test_batch_distinct_2000_boundary_and_actual_json_escape_budget(mail):
    import json
    con,now=mail;con.execute('DELETE FROM message_recipients');con.execute('DELETE FROM messages')
    con.executemany('INSERT INTO messages VALUES(?,1,1,?,?,?)',[(i,(now-1)*1000000,'S','B') for i in range(1,2002)])
    con.executemany("INSERT INTO message_recipients VALUES(?,?,'to',NULL,NULL)",[(i,r) for i in range(1,2002) for r in (2,3)])
    registry=graph_data.MobileMailCursors();cursor=None;items=[];pages=0
    while True:
        page=graph_data.mobile_mail_cache_page(con,1,cursor,now=now,cursors=registry);pages+=1
        assert len(page['items'])<=32 and len(json.dumps(page,separators=(',',':')).encode())<4*1024*1024
        items.extend(page['items']);cursor=page['next_cursor']
        if not cursor:break
        assert pages<64
    assert pages==63 and len(items)==2000 and len({x['fingerprint'] for x in items})==2000
    assert page['complete'] is False and page['reason']=='count_limit'
    large=[];cursor=None
    for _ in range(4):
        page=graph_data.mobile_mail_cache_page(con,1,cursor,now=now,cursors=registry,bulk=True)
        large.extend(page['items'])
        cursor=page['next_cursor']
    assert cursor is None and page['reason']=='count_limit' and large==items
    # Delete the oldest extra message: exact 2000 must be complete, recipients
    # never double body count. The final page has sixteen distinct messages.
    con.execute('DELETE FROM messages WHERE id=1');cursor=None;count=0
    while True:
        page=graph_data.mobile_mail_cache_page(con,1,cursor,now=now,cursors=registry);count+=len(page['items']);cursor=page['next_cursor']
        if not cursor:break
    assert count==2000 and page['complete'] is True and len(page['items'])==16
    # A byte-limited page can end between two legacy 32-message boundaries.
    bounded=[]
    for _ in range(63):
        page=graph_data.mobile_mail_cache_page(con,1,cursor,now=now,cursors=registry,bulk=True,max_bytes=20000)
        assert page['reason'] is None
        bounded.extend(page['items'])
        cursor=page['next_cursor']
        if not cursor:break
        assert 32<len(page['items'])<64
    assert page['complete'] and bounded==items
    con.execute('UPDATE messages SET body_md=?',('\x00'*65536,))
    escaped=graph_data.mobile_mail_cache_page(con,1,now=now)
    assert 0<len(escaped['items'])<32 and escaped['next_cursor'] and not escaped['complete']
    assert len(json.dumps(escaped,separators=(',',':')).encode())<4*1024*1024


def test_real_loopback_content_page_and_batch_routes_keep_global_fail_closed(mail,tmp_path,monkeypatch):
    import http.client,json,sys,threading
    from dashboard import server
    from _dashboard_http_fixture import dashboard_http_fixture
    con,now=mail;con.commit();path=tmp_path/'mail-fixture.sqlite3'
    with sqlite3.connect(path) as copied:con.backup(copied)
    monkeypatch.setitem(sys.modules,'graph_data',graph_data)
    monkeypatch.setattr(graph_data,'PROJECT_HUMAN_KEY','');monkeypatch.setattr(graph_data,'PROJECT_ID',1)
    monkeypatch.setattr(server,'_INSTANCE_SCOPE',None)
    monkeypatch.setattr(server,'DB_PATH',str(path))
    event=graph_data.mobile_mail_metadata(con,1,'all',now=now)['events'][0]
    httpd=dashboard_http_fixture(server);worker=threading.Thread(target=httpd.serve_forever,daemon=True);worker.start()
    def get(route):
        c=http.client.HTTPConnection('127.0.0.1',httpd.server_port,timeout=3)
        try:
            c.request('GET',route);r=c.getresponse();return r.status,dict(r.getheaders()),json.loads(r.read())
        finally:c.close()
    try:
        status,headers,detail=get('/api/mobile-message?window=all&event='+event['key'])
        assert status==200 and detail['body']=='NEVER-BODY' and headers['Cache-Control']=='no-store'
        assert get('/api/mobile-message?event='+event['key']+'&mode=invalid')[0]==400
        assert get('/api/mobile-message?event='+'f'*32)[0]==410
        assert get('/api/mobile-mail-page?window=all&shadow=0')[0]==400
        assert get('/api/mobile-mail-page?window=all&preview=0')[0]==400
        status,headers,activity=get('/api/mobile-mail-page?window=all&preview=1')
        assert status==200 and headers['Cache-Control']=='no-store'
        assert activity['previews'][event['key']]==['NEVER-SUBJECT','NEVER-BODY']
        status,_,mixed=get('/api/mobile-mail-page?window=all&shadow=1')
        assert status==200 and 'shadow' not in json.dumps(mixed)
        status,_,page=get('/api/mobile-mail-page?window=all&a=Alpha&b=Beta&direction=both')
        assert status==200 and all(e['target']=='Beta' for e in page['events']) and 'NEVER' not in json.dumps(page)
        status,headers,batch=get('/api/mobile-cache-page');assert status==200 and len(batch['items'])<=32
        assert int(headers['Content-Length'])==len(json.dumps(batch,separators=(',',':')).encode())
        assert con.execute('SELECT count(*) FROM message_recipients WHERE read_ts IS NOT NULL OR ack_ts IS NOT NULL').fetchone()[0]==0
    finally:httpd.shutdown();httpd.server_close();worker.join(3);assert not worker.is_alive()


def test_instance_scoped_server_graph_and_mobile_mail_emit_db_verified_mail_instance_id(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace
    from dashboard import mobile_projection, server

    uuid_str = '4ae7652e-8db9-4382-888b-a2b966981be8'
    hex_str = '4ae7652e8db94382888ba2b966981be8'
    project_key = '/workspace/instance-fixture'
    now = int(datetime.now(timezone.utc).timestamp())
    db_path = tmp_path / 'instance-mail.sqlite3'
    with sqlite3.connect(db_path) as con:
        con.executescript('''
            CREATE TABLE mail_instances(id INTEGER PRIMARY KEY, instance_id TEXT);
            CREATE TABLE namespace_metadata(key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE projects(id INTEGER PRIMARY KEY, human_key TEXT);
            CREATE TABLE agents(id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT,
                                program TEXT, model TEXT, task_description TEXT,
                                last_active_ts, inception_ts, retired_at);
            CREATE TABLE messages(id INTEGER PRIMARY KEY, project_id INTEGER, sender_id INTEGER,
                                  created_ts, subject TEXT, body_md TEXT,
                                  importance TEXT DEFAULT 'normal');
            CREATE TABLE message_recipients(message_id INTEGER, agent_id INTEGER, kind TEXT,
                                            read_ts, ack_ts, PRIMARY KEY(message_id, agent_id));
        ''')
        con.execute('INSERT INTO mail_instances VALUES(1, ?)', (uuid_str,))
        con.execute("INSERT INTO namespace_metadata VALUES('scope_mode', 'instance')")
        con.execute('INSERT INTO projects VALUES(1, ?)', (project_key,))
        con.executemany(
            'INSERT INTO agents VALUES(?, 1, ?, ?, ?, ?, ?, ?, NULL)',
            [
                (1, 'Alpha', 'codex', 'gpt-fixture', '', (now - 10) * 1_000_000, (now - 20) * 1_000_000),
                (2, 'Beta', 'codex', 'gpt-fixture', '', (now - 10) * 1_000_000, (now - 20) * 1_000_000),
            ],
        )
        con.execute("INSERT INTO messages VALUES(1, 1, 1, ?, ?, ?, 'normal')",
                    ((now - 5) * 1_000_000, 'Subject', 'Body'))
        con.execute("INSERT INTO message_recipients VALUES(1, 2, 'to', NULL, NULL)")

    scope = SimpleNamespace(
        mail_instance_id=uuid_str,
        canonical_project_key=project_key,
        internal_keys=frozenset({project_key}),
        legacy_deliverable_roots=(),
        project_matches=lambda a, b: a == b,
    )
    monkeypatch.setitem(sys.modules, 'graph_data', graph_data)
    monkeypatch.setattr(graph_data, 'DB_PATH', str(db_path))
    monkeypatch.setattr(graph_data, 'PROJECT_HUMAN_KEY', project_key)
    monkeypatch.setattr(graph_data, 'PROJECT_ID', 1)
    monkeypatch.setattr(server, 'DB_PATH', str(db_path))
    monkeypatch.setattr(server, '_INSTANCE_SCOPE', scope)
    monkeypatch.setattr(server, '_GRAPH_CACHE', {'ts': 0, 'data': None, 'mail': None})
    monkeypatch.setattr(server, 'tmux_state', lambda: {})
    monkeypatch.setattr(server, '_codex_app_runtimes', lambda: {})
    monkeypatch.setattr(server, '_persistent_profiles', lambda: {})
    monkeypatch.setattr(server, '_deliverables_index', lambda: {})
    monkeypatch.setattr(server, '_annotations', lambda: {})
    monkeypatch.setattr(server, '_name_substitutions', lambda: {})
    monkeypatch.setattr(server, '_unregistered_legacy_children', lambda *_: [])

    graph_full = server.graph_payload(30, True)
    graph_spawn = server.graph_spawn_payload(30, True)
    mail_status, mail_body = server.mobile_mail_payload('day')
    assert graph_full['scope_mode'] == 'instance' and graph_full['mail_instance_id'] == uuid_str
    assert graph_spawn['scope_mode'] == 'instance' and graph_spawn['mail_instance_id'] == uuid_str
    assert mail_status == 200 and mail_body['scope_mode'] == 'instance' and mail_body['mail_instance_id'] == uuid_str

    event_key = mail_body['events'][0]['key']
    msg_status, msg_body = server.mobile_mail_content_payload('message', {'window': ['day'], 'event': [event_key]})
    page_status, page_body = server.mobile_mail_content_payload('page', {'window': ['day']})
    cache_status, cache_body = server.mobile_mail_content_payload('cache', {})
    for status, body in ((msg_status, msg_body), (page_status, page_body), (cache_status, cache_body)):
        assert status == 200 and body['scope_mode'] == 'instance' and body['mail_instance_id'] == uuid_str

    projected_graph = mobile_projection.project_graph(graph_full)
    projected_mail = mobile_projection.project_mail(mail_body, 'day')
    assert projected_graph['mail_instance_id'] == hex_str
    assert projected_mail['mail_instance_id'] == hex_str

    # Pure project mode keeps existing shape without mail_instance_id.
    monkeypatch.setattr(server, '_INSTANCE_SCOPE', None)
    monkeypatch.setattr(server, '_GRAPH_CACHE', {'ts': 0, 'data': None, 'mail': None})
    assert 'mail_instance_id' not in server.graph_payload(30, True)
    proj_status, proj_mail = server.mobile_mail_payload('day')
    assert proj_status == 200 and 'mail_instance_id' not in proj_mail


def test_peer_mail_shadow_rows_are_excluded_from_graph_and_mobile_mail(monkeypatch):
    con = sqlite3.connect(':memory:')
    con.row_factory = sqlite3.Row
    now = 1792915200
    us = now * 1_000_000
    try:
        con.executescript('''
            CREATE TABLE agents(
                id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT, program TEXT,
                model TEXT, task_description TEXT, retired_at TEXT,
                last_active_ts INTEGER, inception_ts INTEGER
            );
            CREATE TABLE messages(
                id INTEGER PRIMARY KEY, project_id INTEGER, sender_id INTEGER,
                created_ts INTEGER, importance TEXT, subject TEXT, body_md TEXT
            );
            CREATE TABLE message_recipients(
                message_id INTEGER, agent_id INTEGER, kind TEXT,
                read_ts INTEGER, ack_ts INTEGER, PRIMARY KEY(message_id, agent_id)
            );
        ''')
        con.executemany(
            'INSERT INTO agents VALUES(?,1,?,?,?,\"\",NULL,?,?)',
            [
                (1, 'Alpha', 'claude-code', 'claude-opus', us, us - 100_000_000),
                (2, 'Beta', 'antigravity', 'gemini', us, us - 50_000_000),
                (3, 'Gamma', 'claude-code', 'claude-sonnet', us, us - 50_000_000),
                (4, 'RemoteOne@host-b', 'peer-mail', 'none', us, us - 80_000_000),
                (5, 'ShadowRelay', 'peer-mail', 'none', us, us - 80_000_000),
            ],
        )
        con.executemany(
            'INSERT INTO messages VALUES(?,1,?,?,\"normal\",\"sub\",\"body\")',
            [
                (1, 1, us - 120_000_000),
                (2, 1, us - 90_000_000),
                (3, 4, us - 60_000_000),
                (4, 1, us - 30_000_000),
            ],
        )
        con.executemany(
            'INSERT INTO message_recipients VALUES(?,?,\"to\",NULL,NULL)',
            [(1, 2), (2, 3), (3, 1), (4, 5)],
        )
        monkeypatch.setattr(graph_data, 'PROJECT_HUMAN_KEY', '')
        monkeypatch.setattr(graph_data, 'PROJECT_ID', 1)

        built = graph_data.build_graph(connection=con)
        assert [n['name'] for n in built['nodes']] == ['Alpha', 'Beta', 'Gamma']
        assert {(e['source'], e['target']) for e in built['edges']} == {('Alpha', 'Beta'), ('Alpha', 'Gamma')}

        meta = graph_data.mobile_mail_metadata(con, 1, 'day', now=now)
        assert meta['status'] == 'available'
        assert {(e['source'], e['target']) for e in meta['edges']} == {('Alpha', 'Beta'), ('Alpha', 'Gamma')}
        assert {(e['source'], e['target']) for e in meta['events']} == {('Alpha', 'Beta'), ('Alpha', 'Gamma')}

        page = graph_data.mobile_mail_page(con, 1, 'day', now=now)
        assert {(e['source'], e['target']) for e in page['events']} == {('Alpha', 'Beta'), ('Alpha', 'Gamma')}

        # A mixed local/peer pair reads the inbound shadow row on demand; the
        # plain page above still keeps that row outside ordinary local reads.
        mixed = graph_data.mobile_mail_page(
            con, 1, 'day', now=now, pair=('Alpha', 'RemoteOne@host-b'), direction='both')
        assert [(e['source'], e['target']) for e in mixed['events']] == [
            ('RemoteOne@host-b', 'Alpha')]
    finally:
        con.close()


def test_metadata_edges_start_from_messages_without_analyze_stats():
    """A historical roster must not make the edge aggregate rescan messages."""
    con = sqlite3.connect(':memory:')
    con.row_factory = sqlite3.Row
    now = 1792915200
    us = now * 1_000_000
    try:
        con.executescript("""
            CREATE TABLE projects(id INTEGER PRIMARY KEY, human_key TEXT);
            CREATE TABLE agents(id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT,
                program TEXT, model TEXT, task_description TEXT, inception_ts INTEGER,
                last_active_ts INTEGER, retired_at TEXT);
            CREATE UNIQUE INDEX uq_agent_project_name ON agents(project_id,name);
            CREATE INDEX ix_agents_project_id ON agents(project_id);
            CREATE TABLE messages(id INTEGER PRIMARY KEY, project_id INTEGER, sender_id INTEGER,
                thread_id TEXT, subject TEXT, body_md TEXT, importance TEXT,
                ack_required INTEGER, created_ts INTEGER, attachments TEXT);
            CREATE INDEX idx_messages_project_created ON messages(project_id, created_ts);
            CREATE INDEX idx_messages_project_sender_created ON messages(project_id, sender_id, created_ts);
            CREATE TABLE message_recipients(message_id INTEGER, agent_id INTEGER, kind TEXT,
                read_ts INTEGER, ack_ts INTEGER, PRIMARY KEY(message_id, agent_id));
            CREATE INDEX idx_message_recipients_agent ON message_recipients(agent_id);
            CREATE INDEX idx_message_recipients_agent_message ON message_recipients(agent_id, message_id);
            INSERT INTO projects VALUES(1, '/project');
        """)
        con.executemany(
            'INSERT INTO agents VALUES(?,1,?,?,?,?,?,?,?)',
            [(i, f'Agent{i:04d}', 'claude-code', 'claude-opus', '', us, us, None)
             for i in range(1, 651)] +
            [(1000 + i, f'Old{i:04d}', 'claude-code', 'claude-opus', '', us, us, '2025-01-01')
             for i in range(1, 2001)])
        count = 5000
        con.executemany(
            'INSERT INTO messages VALUES(?,1,?,?,?,?,?,0,?,\'[]\')',
            [(i, (i % 650) + 1, None, f'subject {i}', 'body', 'normal',
              us - (count - i) * 60_000_000) for i in range(1, count + 1)])
        recipients = {}
        for i in range(1, count + 1):
            recipients[(i, ((i * 3) % 650) + 1)] = 'to'
            if i % 3 == 0:
                recipients[(i, ((i * 11 + 7) % 650) + 1)] = 'cc'
        con.executemany('INSERT INTO message_recipients VALUES(?,?,?,NULL,NULL)',
                        [(mid, aid, kind) for (mid, aid), kind in recipients.items()])
        con.commit()
        trace = []
        con.set_trace_callback(trace.append)
        started = time.monotonic()
        try:
            with graph_data.mobile_mail_read(con):
                metadata = graph_data.mobile_mail_metadata(con, 1, 'day', now=now)
        finally:
            con.set_trace_callback(None)
        elapsed = time.monotonic() - started
        assert metadata['status'] == 'available' and len(metadata['events']) == 200
        assert elapsed < 2.0, elapsed
        edge_sql = next(sql for sql in trace if sql.lstrip().startswith('WITH delivery'))
        plan = [row[3] for row in con.execute('EXPLAIN QUERY PLAN ' + edge_sql)]
        assert plan[0].startswith('SEARCH m '), plan
        assert not any('SEARCH ra USING INDEX ix_agents_project_id' in step for step in plan), plan
    finally:
        con.close()


def test_peer_shadow_pair_reads_inbound_rows_and_opens_only_with_its_name():
    """A paired peer shadow is readable; ordinary reads still exclude it."""
    con = sqlite3.connect(':memory:')
    con.row_factory = sqlite3.Row
    try:
        con.executescript('''
            CREATE TABLE agents(id INTEGER PRIMARY KEY,project_id INTEGER,name TEXT,program TEXT);
            CREATE TABLE messages(id INTEGER PRIMARY KEY,project_id INTEGER,sender_id INTEGER,created_ts,
                                  subject TEXT,body_md TEXT);
            CREATE TABLE message_recipients(message_id INTEGER,agent_id INTEGER,kind TEXT,read_ts,ack_ts,
                                           PRIMARY KEY(message_id,agent_id));
            INSERT INTO agents VALUES(1,1,'Alpha','claude'),(2,1,'Beta@other','peer-mail'),(3,1,'Gamma','claude');
        ''')
        now = 1792915200
        con.execute('INSERT INTO messages VALUES(1,1,2,?,?,?)',
                    ((now - 60) * 1_000_000, 'remote subject', 'remote body'))
        con.execute("INSERT INTO message_recipients VALUES(1,1,'to',NULL,NULL)")
        con.execute('INSERT INTO messages VALUES(2,1,1,?,?,?)',
                    ((now - 120) * 1_000_000, 'local subject', 'local body'))
        con.execute("INSERT INTO message_recipients VALUES(2,3,'to',NULL,NULL)")
        plain = graph_data.mobile_mail_page(con, 1, 'day', now=now)
        assert all('@' not in e['source'] and '@' not in e['target'] for e in plain['events'])
        pair = graph_data.mobile_mail_page(con, 1, 'day', now=now,
                                           pair=('Alpha', 'Beta@other'), direction='both')
        assert [(e['source'], e['target']) for e in pair['events']] == [('Beta@other', 'Alpha')]
        event = pair['events'][0]
        with pytest.raises(LookupError):
            graph_data.mobile_mail_detail(con, 1, 'day', event['key'], now=now)
        value = graph_data.mobile_mail_detail(con, 1, 'day', event['key'], now=now,
                                              shadow='Beta@other')
        assert value['subject'] == 'remote subject' and value['body'] == 'remote body'
    finally:
        con.close()


def test_activity_page_includes_peer_shadow_rows_only_when_asked():
    con = sqlite3.connect(':memory:')
    con.row_factory = sqlite3.Row
    try:
        con.executescript('''
            CREATE TABLE agents(id INTEGER PRIMARY KEY,project_id INTEGER,name TEXT,program TEXT);
            CREATE TABLE messages(id INTEGER PRIMARY KEY,project_id INTEGER,sender_id INTEGER,created_ts,
                                  subject TEXT,body_md TEXT);
            CREATE TABLE message_recipients(message_id INTEGER,agent_id INTEGER,kind TEXT,read_ts,ack_ts,
                                           PRIMARY KEY(message_id,agent_id));
            INSERT INTO agents VALUES(1,1,'Alpha','claude'),(2,1,'Beta@other','peer-mail'),(3,1,'Gamma','claude');
        ''')
        now = 1792915200
        con.execute('INSERT INTO messages VALUES(1,1,2,?,?,?)',
                    ((now - 60) * 1_000_000, 'remote subject', 'remote body'))
        con.execute("INSERT INTO message_recipients VALUES(1,1,'to',NULL,NULL)")
        con.execute('INSERT INTO messages VALUES(2,1,1,?,?,?)',
                    ((now - 120) * 1_000_000, 'local subject', 'local body'))
        con.execute("INSERT INTO message_recipients VALUES(2,3,'to',NULL,NULL)")
        plain = graph_data.mobile_mail_page(con, 1, 'day', now=now)
        assert [(e['source'], e['target']) for e in plain['events']] == [('Alpha', 'Gamma')]
        mixed = graph_data.mobile_mail_page(con, 1, 'day', now=now, include_shadow=True)
        assert [(e['source'], e['target']) for e in mixed['events']] == [
            ('Beta@other', 'Alpha'), ('Alpha', 'Gamma')]
        event = next(e for e in mixed['events'] if e['source'] == 'Beta@other')
        assert graph_data.mobile_mail_detail(
            con, 1, 'day', event['key'], now=now, shadow='Beta@other')['body'] == 'remote body'
    finally:
        con.close()
