"""No installed runtime, device, or external delivery required."""
import asyncio
import hashlib
import http.client
import json
import socket
import sqlite3
import uuid
from types import SimpleNamespace

import pytest

from dashboard import mobile_relay as relay, mobile_stickers as notes, server
from agentstack_mail import app, config, db, peer_stickers, peer_mail
from test_mobile_relay import Store, serving
from test_mobile_push import env


def operation(item):
    return dict(origin_instance=item['origin_instance'], key=item['key'], revision=item['revision'], operation_id=str(uuid.uuid4()))


def test_real_mail(tmp_path, monkeypatch):
    asyncio.run(_real_mail(tmp_path, monkeypatch))


async def _real_mail(tmp_path, monkeypatch):
    from fastmcp import Client
    path = tmp_path / 'fixture.db'
    project = str(tmp_path / 'example')
    monkeypatch.setenv('HOME', str(tmp_path))
    for k, v in dict(ENV_FILE=tmp_path/'missing', DATABASE_URL='sqlite+aiosqlite:///'+str(path),
                     DB=path, STORAGE_ROOT=tmp_path/'archive', NOTIFICATIONS_ENABLED='false',
                     TOOLS_LOG_ENABLED='false').items():
        monkeypatch.setenv('AGENTSTACK_MAIL_'+k, str(v))
    db.reset_database_state()
    config.clear_settings_cache()
    monkeypatch.setattr(peer_stickers, '_display_routes', lambda *_: {'status':'app_offline'})
    monkeypatch.setattr(server, '_INSTANCE_SCOPE', None)
    monkeypatch.setattr(server, 'DB_PATH', str(path))
    loop = asyncio.get_running_loop()
    try:
        async with Client(app.build_mcp_server()) as client:
            async def call(name, **kw):
                result = await client.call_tool(name, dict(project_key=project, **kw))
                return result.structured_content or result.data
            await client.call_tool('ensure_project', dict(human_key=project))
            async def dispatch(params):
                result = await client.call_tool(params['name'], params['arguments'], raise_on_error=False)
                if result.is_error:
                    return {'ok':False}
                return {'ok':True, 'result':{'structuredContent':result.structured_content or result.data}}
            def rpc(method, params, timeout):
                assert method == 'tools/call'
                return asyncio.run_coroutine_threadsafe(dispatch(params), loop).result(timeout=10)
            monkeypatch.setattr(server, '_mcp_jsonrpc', rpc)
            monkeypatch.setattr(server, '_mcp_tool_parameters', lambda _:set(
                'project_key sender_name sender_token request_id question resolution'.split()))
            credentials = {}
            monkeypatch.setattr(server, '_runtime_agent_token', credentials.get)
            def page():
                with server._db() as conn:
                    conn.row_factory = sqlite3.Row
                    return notes.page(conn)
            for program in ('claude-code','codex','dsh','hermes','antigravity'):
                credential = uuid.uuid4().hex
                row = await call('register_agent', program=program, model='fixture', registration_token=credential)
                name = row['name']
                credentials[name] = credential
                args = dict(sender_name=name, sender_token=credential, request_id='one', question='確認？', detail='note')
                assert (await call('send_sticker', **args))['stored']
                assert (await call('send_sticker', **args))['status'] == 'pending'
                assert (await call('send_sticker', **dict(args,question='Other')))['code'] == 409
                [item] = page()['items']
                assert item['name'] == name
                request = dict(operation(item), text='確認済み')
                def reply():
                    return notes.resolve(server._db,'reply',request,server._deliver_sticker)
                assert await asyncio.gather(asyncio.to_thread(reply), asyncio.to_thread(reply)) == [200, 200]
                for change in (dict(text='Changed'), dict(revision=request['revision']+1)):
                    assert notes.resolve(server._db,'reply',dict(request,**change),None) == 409
                assert await asyncio.to_thread(reply) == 200
                assert notes.resolve(server._db,'dismiss',operation(item),None) == 409
                assert page()['count'] == 0
                with server._db() as conn:
                    assert conn.execute('SELECT question,detail FROM sticker_requests WHERE handle=?',
                                        (item['key'],)).fetchone() == (None,None)
                    assert conn.execute('SELECT body_md FROM messages WHERE sender_id=?',(row['id'],)).fetchall() == [('確認済み',)]
            await call('send_sticker', **dict(args, request_id='race'))
            # Old ledgers may have unresolved requests before the next insert.
            with sqlite3.connect(path) as legacy:
                legacy.execute('ALTER TABLE sticker_requests DROP COLUMN operation_revision')
                legacy.execute('ALTER TABLE sticker_requests DROP COLUMN operation_digest')
            [item] = page()['items']
            async def act(action):
                value = operation(item)
                if action=='reply':
                    value.update(text='race')
                return await asyncio.to_thread(notes.resolve,server._db,action,value,server._deliver_sticker)
            assert sorted(await asyncio.gather(act('reply'),act('dismiss'))) == [200,409]
            with server._db() as conn:
                state = conn.execute('SELECT state FROM sticker_requests WHERE handle=?',(item['key'],)).fetchone()[0]
                assert conn.execute("SELECT count(*) FROM messages WHERE body_md='race'").fetchone()[0] == (state=='replied')
    finally:
        db.reset_database_state()
        config.clear_settings_cache()


def test_routes():
    for method, suffix in [('GET',''),('POST','/reply'),('POST','/dismiss')]:
        path = '/view/stickers'+suffix
        for check in (relay._validate_peer_relay_target,server._validate_peer_relay_target,peer_mail.validate_relay_target):
            assert check(method,path)
            assert not check(method,'/view/peer-relay/a'+path)
            assert not check(method,path+'/extra')
            assert not check('POST' if method=='GET' else 'GET',path)


@pytest.mark.parametrize('enabled',[True,False])
def test_phone_boundary(enabled, tmp_path):
    cfg=relay.Config('owner@example.test','https://phone.example.ts.net',input_enabled=enabled,phone_policy_reviewed=True)
    demo_state={'on':True}
    srv=relay.make_server(cfg,store=Store(),test_port=0,demo_client=SimpleNamespace(status=lambda:demo_state))
    assert srv.mobile_upstream.sticker_bridge is None
    assert not (tmp_path/'stack/runtime/mobile-stickers').exists()
    calls=[]
    def source(action,**fields):
        calls.append((action,fields))
        return {'status':200,'items':[dict(name='Private',question='Private',detail='Private')]}
    srv.mobile_stickers=source
    with serving(srv) as port:
        def request(suffix='', **overrides):
            headers={'Host':'phone.example.ts.net','Origin':cfg.public_origin,
                     'Tailscale-User-Login':cfg.owner_login,'Content-Type':'application/json',**overrides}
            client=http.client.HTTPConnection('localhost',port)
            body=json.dumps(dict(operation(dict(key='a'*32,revision=1,origin_instance='b'*32)),text='実値')) if suffix else None
            client.request('POST' if suffix else 'GET','/view/stickers'+suffix,body,headers)
            result=client.getresponse()
            assert result.getheader('Cache-Control')=='no-store'
            data=result.read()
            client.close()
            return result.status, data
        # Demo is about the screen that shows the text. This relay's own state changes nothing.
        for state in ({'on':True},{'on':False},{}):
            demo_state.clear();demo_state.update(state)
            status, data=request()
            assert status==200 and b'Private' in data
        for hdrs in (dict(Origin='https://wrong.test'),dict(Host='wrong.test'),{'Tailscale-User-Login':'wrong'}):
            status, data=request('/reply',**hdrs)
            assert status==403 and b'Private' not in data
        status, data=request('/reply')
        assert status==(200 if enabled else 403) and (b'Private' in data)==enabled
        if enabled:
            assert calls[-1][1]['text']=='実値'


def test_push(env):
    page=dict(status=200, revision=1,items=[])
    env.service.sticker_pending=lambda key:dict(status=200,pending=True)
    env.service.stickers=lambda:page
    env.tick()
    env.state['demo']=True
    page.update(revision=2,items=[dict(revision=2,key='a'*32,question='Private')])
    env.tick(count=2)
    [(_,message)]=env.state['calls']
    assert message==dict(kind='sticker',title='ORRERY',body='Reply needed',tag=message['tag'])
    assert len(message['tag'])==32

def test_keyset_and_generation(tmp_path,monkeypatch):
    from contextlib import closing
    path = tmp_path/'fixture.db'
    monkeypatch.setattr(server, '_INSTANCE_SCOPE', None)
    monkeypatch.setattr(server, 'DB_PATH', str(path))
    actor = SimpleNamespace(id=1, name='Example', project_id=1, credential_generation=1,
                            registration_token=uuid.uuid4().hex)
    with closing(sqlite3.connect(path, isolation_level=None)) as conn:
        conn.row_factory=sqlite3.Row
        conn.executescript("""
            CREATE TABLE mail_instances(id,instance_id);
            INSERT INTO mail_instances VALUES(1,'fixture');
            CREATE TABLE projects(id,human_key);
            INSERT INTO projects VALUES(1,'test');
            CREATE TABLE agents(id,name,project_id,credential_generation,registration_token,retired_at,program);
        """)
        conn.execute("INSERT INTO agents VALUES(1,'Example',1,1,?,NULL,'codex')",(actor.registration_token,))
        for i in range(52):
            if i and i%6==0:
                conn.execute('UPDATE sticker_requests SET created=0')
            value=dict(sender='Example',id=1,request=str(i),question='Question',detail=None,file='/example/excluded')
            assert peer_stickers._record_request(path,actor,value)>0
        first=notes.page(conn)
        conn.commit()
        second=notes.page(conn,before=first['before'])
        conn.commit()
        assert (len(first['items']),len(second['items']),second['before'])==(50,2,None)
        assert len({r['key'] for r in first['items']+second['items']})==52
        request=operation(first['items'][0])
        from _dashboard_http_fixture import dashboard_http_fixture
        with serving(dashboard_http_fixture(server)) as port:
            client=authenticated(port,False)
            assert client.stickers('pending',key=request['key'])==dict(status=200,pending=True)
            assert client.stickers('pending',key='0'*32)==dict(status=200,pending=False)
            # Only this signed loopback call names the path; the page has the file name.
            assert client.stickers('file',key=request['key'])==dict(status=200,file='/example/excluded')
            assert client.stickers('file',key='0'*32)==dict(status=200,file=None)
            assert first['items'][0]['file']=='excluded'
            grant=client.stickers('expand',key=request['key'])
            assert grant['image_origin']==first['items'][0]['image_origin']
            assert client.stickers('image-check',key=request['key'])['image_origin']==grant['image_origin']
            assert client.stickers('image-check',key=grant['reopen'])['status']==409
            for state in ('dismissed', 'replied'):
                conn.execute('UPDATE sticker_requests SET state=? WHERE handle=?',(state,request['key']))
                conn.commit()
                assert client.stickers('image-check',key=request['key'])['status']==409
                assert client.stickers('expand',key=grant['reopen'])['status']==200
            conn.execute("UPDATE sticker_requests SET state='pending' WHERE handle=?",(request['key'],))
            conn.commit()
        assert notes.page(conn,summary=True)['items'][0]['name']==''
        conn.commit()
        def dismiss(project, name, request_id, resolution):
            conn.execute("UPDATE sticker_requests SET state='dismissed',operation_id=?,operation_digest=?,operation_revision=revision,revision=53 WHERE handle=?",
                         (uuid.UUID(resolution['operation_id']).hex,hashlib.sha256(b'dismiss\0').hexdigest(),resolution['key']))
            return True
        assert notes.resolve(server._db,'dismiss',request,dismiss)==200
        assert notes.resolve(server._db,'dismiss',request,None)==200
        assert notes.resolve(server._db,'dismiss',dict(request,operation_id=str(uuid.uuid4())),None)==409
        other = operation(second['items'][0])
        assert notes.resolve(server._db,'dismiss',dict(other,operation_id=request['operation_id']),None)==409
        assert notes.resolve(server._db,'dismiss',dict(other,origin_instance='0'*32),None)==409
        assert notes.page(conn)['revision']==53
        conn.commit()
        conn.execute('UPDATE agents SET credential_generation=2')
        assert notes.resolve(server._db,'dismiss',operation(second['items'][0]),None)==409
        assert notes.page(conn)['count']==0


def test_push_recheck(env):
    page=dict(status=200, revision=1, items=[])
    env.service.sticker_summary=lambda:page
    env.service.sticker_pending=lambda key:dict(status=200,pending=True)
    env.service.stickers=lambda:page
    env.tick()
    def arrive(i):
        page.update(revision=i,items=[dict(revision=i,key=str(i)*32,question='Private')])
        env.tick()
    arrive(2)
    assert env.state['calls'][0][1]['body']=='Reply needed'
    env.save(reply_needed=False)
    arrive(3)
    env.save()
    reads=[]
    def resolved():
        reads.append(True)
        return page if len(reads)==1 else {'items':[]}
    env.service.stickers=resolved
    env.service.sticker_pending=lambda key:(reads.append(key) or dict(status=200,pending=False))
    arrive(4)
    assert len(env.state['calls'])==1 and reads==[True,'4'*32]


def test_worker_routes_without_agent():
    import subprocess
    from pathlib import Path
    sw=Path(__file__).parents[1]/'dashboard/mobile/push-sw.js'
    subprocess.run(['node','-e',"""
const events={}, assert=require('assert');
let data, destination;
global.self={addEventListener:(n,f)=>events[n]=f,registration:{showNotification:(title,v)=>data=v.data},
 location:{origin:'https://example.invalid'},clients:{matchAll:async()=>[],openWindow:u=>destination=u}};
require(process.argv[1]);
const value={kind:'sticker',title:'ORRERY',body:'Reply needed',tag:'a'.repeat(32)};
events.push({data:{json:()=>value},waitUntil(){}});
assert.deepStrictEqual(data,{kind:'sticker'});
events.notificationclick({notification:{data,close(){}},waitUntil:p=>p.then(()=>assert.equal(destination,'https://example.invalid/#stickers'))});
""",str(sw)],check=True)


def authenticated(port, enabled=True):
    client = relay.Upstream(port)
    cfg = relay.Config('owner@example.test','https://phone.example.ts.net',upstream_port=port,
                       input_enabled=enabled, phone_policy_reviewed=True)
    client.sticker_bridge = notes.Bridge(cfg)
    return client


def test_pinned_peer_sticker_transport(tmp_path,monkeypatch):
    from test_peer_relay_bridge import _make_bridge_stack, _teardown_bridge_stack, _http_req
    stack = _make_bridge_stack(tmp_path,monkeypatch)
    try:
        port = stack['dash_httpd'].server_port
        assert _http_req(port,'GET','/api/peer-relay/node-b/view/stickers')[0]==403
        upstream=authenticated(port)
        readonly=authenticated(port,False)
        denied=readonly.peer_relay('POST','node-b','/view/stickers/dismiss',body=b'{}')
        assert denied[0]==403
        for method,tail in [('GET','?before=12'),('POST','/reply'),('POST','/dismiss')]:
            path='/view/stickers'+tail
            status,_,body,_,_=upstream.peer_relay(method,'node-b',path,body=b'{}' if method=='POST' else None)
            assert status==200 and json.loads(body)['path']==path
            assert 'x-orrery-stickers' not in stack['recorded'][-1]['headers']
    finally:
        _teardown_bridge_stack(stack)


def test_the_cockpit_reads_one_stickers_file_and_no_question(tmp_path, monkeypatch):
    from test_peer_relay_bridge import _make_bridge_stack, _teardown_bridge_stack, _http_req
    stack = _make_bridge_stack(tmp_path, monkeypatch)
    row = dict(origin_instance='a'*32, revision=11, name='Example', key='b'*32, question='Private question',
               detail='Private detail', created=1, color='gold', file=dict(label='plan.md', ref='c'*32, note='Vault/plan.md'))
    page = json.dumps(dict(status=200, revision=11, count=2, writable=True,
                           items=[row, dict(row, revision=10, file=None)])).encode()
    answer, asked = [200, 'application/json', page, {}, None], []
    monkeypatch.setattr(server, '_mtls_peer_relay', lambda _cfg, _peer, method, target, *_a, **_k:
                        asked.append((method, target)) or tuple(answer))
    route = '/api/peer-relay/node-b/view/stickers'
    try:
        port = stack['dash_httpd'].server_port
        status, _, body = _http_req(port, 'GET', route+'?before=12')[:3]
        assert status == 200 and json.loads(body) == {'items': [
            {k: row[k] for k in ('origin_instance', 'revision', 'name', 'file')}]}
        assert json.loads(_http_req(port, 'GET', route+'?before=11')[2])['items'][0]['file'] is None
        assert json.loads(_http_req(port, 'GET', route+'?before=9')[2]) == {'items': []}
        assert asked[0] == ('GET', '/view/stickers?before=12')
        # The list, answering and dismissing stay with the phone.
        asked.clear()
        for method, tail in [('GET', ''), ('GET', '?before=0'), ('GET', '?before=12&x=1'),
                             ('POST', '/reply'), ('POST', '/dismiss')]:
            assert _http_req(port, method, route+tail)[0] in (400, 403, 404), (method, tail)
        assert not asked
        phone = authenticated(port).peer_relay('GET', 'node-b', '/view/stickers?before=12')
        assert phone[0] == 200 and b'Private question' in phone[2]
        answer[2] = b'[]'
        assert _http_req(port, 'GET', route+'?before=12')[0] == 502
        answer[:3] = 403, 'application/json', b'{"error":"mail_only","reason":"x"}'
        assert _http_req(port, 'GET', route+'?before=12')[0] == 403
    finally:
        _teardown_bridge_stack(stack)


def test_summary_hitches_a_ride_on_roster(tmp_path, monkeypatch):
    from _dashboard_http_fixture import dashboard_http_fixture
    path=tmp_path/'fixture.db'
    with sqlite3.connect(path) as conn:
        conn.execute('CREATE TABLE fixture(id INTEGER)')
    monkeypatch.setattr(server,'_INSTANCE_SCOPE',None)
    monkeypatch.setattr(server,'DB_PATH',str(path))
    monkeypatch.setattr(server,'_roster_response_body',lambda *_args,**_kw:b'{"agents":[]}')
    with serving(dashboard_http_fixture(server)) as port:
        client=authenticated(port)
        assert client('agents')=={'agents':[]}
        assert client.sticker_summary==dict(status=200,revision=0,count=0,items=[],before=None)
        assert client.stickers('list')==client.sticker_summary
        readonly=authenticated(port,False)
        assert readonly.stickers('dismiss',**operation(dict(key='a'*32,revision=1,origin_instance='b'*32)))['status']==403
        from dashboard import mobile_settings
        settings=tmp_path/'settings.json'
        cfg=relay.Config('owner@example.test','https://phone.example.ts.net',upstream_port=port,
                         input_enabled=True,phone_policy_reviewed=True)
        mobile_settings.save(dict(access=True,send=False,public_origin=cfg.public_origin,
                                  owner_login=cfg.owner_login,upstream_port=port,
                                  policy_reviewed_at='2026-01-01T00:00:00Z'),settings)
        managed=relay.Upstream(port)
        managed.sticker_bridge=notes.Bridge(cfg,settings)
        assert managed.stickers('list')['status']==200
        assert managed.stickers('dismiss',**operation(dict(key='a'*32,revision=1,origin_instance='b'*32)))['status']==403
        managed.sticker_bridge.path.chmod(0o644)
        assert managed.stickers('list')['status']==403
        client.sticker_bridge.secret = uuid.uuid4().bytes
        assert client.stickers('list')['status']==403
        proof = authenticated(port)
        signature = proof.sticker_bridge.header('POST',notes.PATH,body=b'{}')
        for header in ('1',signature):
            conn=http.client.HTTPConnection('localhost',port)
            conn.request('POST',notes.PATH,'{"action":"list"}',
                         {'Host':f'{socket.gethostbyname("localhost")}:{port}',
                          'Content-Type':'application/json','X-Orrery-Stickers':header})
            assert conn.getresponse().status==403
            conn.close()
        # A normal dashboard request does not acquire access to the bridge.
        con=http.client.HTTPConnection('localhost',port)
        con.request('POST',notes.PATH,'{}',{'Content-Type':'application/json'})
        assert con.getresponse().status==403
        con.close()


def test_storage_failure_precedes_display(tmp_path,monkeypatch):
    monkeypatch.setattr(peer_stickers,'_display_routes',lambda *_:pytest.fail('unexpected display'))
    sender=SimpleNamespace(id=1,project_id=1,name='Example')
    result=peer_stickers.send(None,sender,'sample','Question?',None,
                              database_url='sqlite:///'+str(tmp_path/'missing.db'))
    assert result=={'status':'storage_unavailable'}

def test_push_retries_failed_fetch(env):
    page=dict(status=200, revision=1, items=[])
    env.service.sticker_summary=lambda:page
    env.service.stickers=lambda:dict(status=503)
    env.tick()
    page.update(revision=2,items=[dict(key='b'*32,revision=2,question='Private')])
    env.tick()
    assert env.service.sticker_revision==1
    env.service.stickers=lambda:page
    env.service.sticker_pending=lambda key:dict(status=503)
    env.tick()
    assert env.service.sticker_revision==1
    env.service.sticker_pending=lambda key:dict(status=200,pending=True)
    env.tick(count=2)
    assert len(env.state['calls'])==1 and env.service.sticker_revision==2


def test_snapshot_carries_sticker_counts_only():
    snapshot = lambda window: {'sources': {'agents': {'status': 'available'}}}
    srv = relay.make_server(relay.Config('owner@example.test', 'https://phone.example.ts.net'),
                            store=SimpleNamespace(snapshot=snapshot), test_port=0)
    srv.mobile_mail = SimpleNamespace(observe=lambda value: None, progress=lambda: {}, close=lambda: None)
    srv.mobile_upstream.sticker_summary = dict(revision=3, count=1, origin_instance='b'*32, items=[dict(question='Private')])
    with serving(srv) as port:
        client = http.client.HTTPConnection('localhost', port)
        client.request('GET', '/view/snapshot', headers={'Host': 'phone.example.ts.net', 'Tailscale-User-Login': 'owner@example.test'})
        value = json.loads(client.getresponse().read())
        client.close()
    assert value['stickers'] == dict(revision=3, count=1, origin_instance='b'*32)


@pytest.mark.parametrize('demo', [{'on': True}, {'on': False}, {}], ids=['on', 'off', 'unreadable'])
def test_peer_stickers_arrive_whole_in_any_demo_state(tmp_path, monkeypatch, demo):
    from test_peer_relay_bridge import _make_bridge_stack, _teardown_bridge_stack
    stack = _make_bridge_stack(tmp_path, monkeypatch)
    try:
        cfg = relay.Config('owner@example.test', 'https://phone.example.ts.net',
                           upstream_port=stack['dash_httpd'].server_port, input_enabled=True, phone_policy_reviewed=True)
        srv = relay.make_server(cfg, store=Store(), test_port=0, demo_client=SimpleNamespace(status=lambda: demo))
        item = dict(key='a'*32, revision=1, created=100, name='PeerAgent', question='Peer Private', detail='Peer Detail',
                    file=dict(label='plan.md', ref='c'*32), origin_instance='b'*32)
        page = dict(origin_instance='b'*32, revision=1, count=1, items=[item], before=None)
        srv.mobile_upstream.peer_relay = lambda *a, **kw: (200, 'application/json', json.dumps(page).encode(), [], None)
        with serving(srv) as port:
            client = http.client.HTTPConnection('localhost', port)
            client.request('GET', '/view/peer-relay/node-b/view/stickers',
                           headers={'Host': 'phone.example.ts.net', 'Tailscale-User-Login': cfg.owner_login})
            value = json.loads(client.getresponse().read())
            client.close()
        assert value['items'] == [item] and value['writable'] is True
    finally:
        _teardown_bridge_stack(stack)


@pytest.mark.parametrize('outcome',['shown','unconfirmed'])
@pytest.mark.parametrize('route',['direct','absent','refused','mixed'])
def test_bridge_release_and_file_digest(tmp_path,monkeypatch,outcome,route):
    path=tmp_path/'fixture.db'
    actor=SimpleNamespace(id=1,name='Example',project_id=1,credential_generation=1,
                          registration_token=uuid.uuid4().hex)
    with sqlite3.connect(path) as conn:
        conn.executescript("""
          CREATE TABLE mail_instances(id,instance_id);
          INSERT INTO mail_instances VALUES(1,'fixture');
          CREATE TABLE agents(id,name,project_id,credential_generation,registration_token,retired_at);
        """)
        conn.execute("INSERT INTO agents VALUES(1,'Example',1,1,?,NULL)",(actor.registration_token,))
    monkeypatch.setattr(peer_stickers.sys,'platform','linux')
    monkeypatch.setattr(peer_stickers,'_load_bridge',lambda:('ok',{}))
    runtime=None
    if route!='direct':
        targets=('@self','remote') if route=='mixed' else ('@self',)
        runtime=SimpleNamespace(config=SimpleNamespace(sticker_targets=targets,
                peers={"remote": SimpleNamespace(cert_sha256=uuid.uuid4().hex*2)}),
                                delivery_store=peer_mail.PeerDeliveryStore(path))
        if route=='mixed':
            def deliver(peer,data,**kwargs):
                return {'idle_seconds':None} if data==peer_stickers.PROBE else {'status':outcome}
            runtime.client=SimpleNamespace(deliver=deliver)
    ready={'idle_seconds':None}
    screens=iter([{'status':'app_offline'},ready] if route=='absent' else [ready,ready])
    monkeypatch.setattr(peer_stickers,'_screen',lambda deadline=None:next(screens))
    attempts=iter([outcome] if route=='absent' else [peer_stickers._BRIDGE_UNREACHABLE,outcome])
    displayed = []
    def capture(desc, data, *args):
        displayed.append(data['created'])
        return next(attempts)
    monkeypatch.setattr(peer_stickers,'_post_bridge',capture)
    def send(file='/example/one'):
        return peer_stickers.send(runtime,actor,'example','Question',None,file=file,
                                  database_url='sqlite+aiosqlite:///'+str(path))
    if route!='mixed':
        assert send()['status']=='app_offline'
        if runtime:
            with sqlite3.connect(path) as conn:
                assert conn.execute('SELECT status FROM sticker_routes').fetchone()==('unsent',)
                assert conn.execute('SELECT display_status FROM sticker_requests').fetchone()==('unsent',)
        with sqlite3.connect(path) as conn:
            conn.execute('UPDATE sticker_requests SET created=1797809100')
    assert send()['status']==outcome
    if route!='mixed':
        assert displayed[-1] == 1797809100
    assert send('/example/two')['code']==409
    if runtime:
        with sqlite3.connect(path) as conn:
            assert conn.execute('SELECT status FROM sticker_routes').fetchone()==(outcome,)
            assert conn.execute('SELECT display_status FROM sticker_requests').fetchone()==(outcome,)
    assert send()['status']=='pending'
    # The path stays only while the sticker is open. Its digest never reveals it.
    with sqlite3.connect(path) as conn:
        row = str(conn.execute('SELECT * FROM sticker_requests').fetchall())
        assert row.count('/example/') == 1 and '/example/two' not in row
        assert conn.execute('SELECT file FROM sticker_requests').fetchone() == ('/example/one',)
        conn.execute("UPDATE sticker_requests SET state='dismissed'")
        assert '/example/' not in str(conn.execute('SELECT * FROM sticker_requests').fetchall())


def test_deck_origin_isolation():
    import subprocess
    from pathlib import Path
    script=Path(__file__).parents[1]/'dashboard/mobile/stickers.js'
    subprocess.run(['node','-e',"""
const assert=require('assert'),fs=require('fs');
const element=()=>({dataset:{},style:{},classList:{toggle(){},contains:()=>false,remove(){}},setAttribute(){},append(){},replaceChildren(){},querySelector(){},addEventListener(){}});
global.document={body:element(),querySelector:()=>null,createElement:element,createElementNS:element,getElementById:element,addEventListener(){}};
global.location={pathname:'/'};
global.window={addEventListener(){}};
global.MutationObserver=class{observe(){}};
eval(fs.readFileSync(process.argv[1],'utf8').replace('window.OrreryStickers={',
 'window.OrreryStickers={source,rows,bind,drafts,operations,'));
const {observe,source,rows,bind,drafts,operations}=window.OrreryStickers;
for(const n of ['a','b']){
 observe({origin_instance:n.repeat(32),count:1,revision:2},n);
 const s=source(n),r=bind(s,{key:'c'.repeat(32)});
 s.rows=[r];drafts.set(r.uid,n);operations.set(r.uid+'reply',n);
}
assert.equal(rows().length,2);
assert.deepStrictEqual(rows().map(r=>drafts.get(r.uid)),['a','b']);
observe({origin_instance:'d'.repeat(32),count:0,revision:1},'a');
assert.equal(rows().length,1);
assert.deepStrictEqual([...drafts.values()],['b']);
assert.deepStrictEqual([...operations.values()],['b']);
""",str(script)],check=True)

def test_push_recovery_skips_already_sent_lookup(env):
    page=dict(status=200, revision=1, items=[])
    env.service.sticker_summary=lambda:page
    env.service.stickers=lambda:page
    env.tick()
    page.update(revision=3,items=[dict(key=k*32,revision=i,question='Example')
                                  for k,i in [('a',3),('b',2)]])
    checks=[]
    def pending(key):
        checks.append(key)
        return dict(status=503 if len(checks)==2 else 200,pending=True)
    env.service.sticker_pending=pending
    env.tick()
    assert env.service.sticker_revision==1
    env.tick()
    assert checks==['a'*32,'b'*32,'b'*32]
    assert len(env.state['calls'])==2 and env.service.sticker_revision==3


DECK_PAGE = """
const assert=require('assert'),fs=require('fs');
class El{
 constructor(tag){
  this.tagName=tag.toUpperCase();this.style={};this.children=[];this.attrs={};this.className='';
  this.classList={
   contains:x=>this.className.split(' ').includes(x),
   remove:x=>this.classList.toggle(x,false),
   add:(...c)=>{for(const x of c)if(!this.className.split(/\\s+/).includes(x))this.className=(this.className?this.className+' ':'')+x;},
   toggle:(x,on)=>{if(on)this.classList.add(x);else this.className=this.className.split(/\\s+/).filter(v=>v!==x).join(' ');}
  };
  this.hidden=false;this.open=false;this.disabled=false;this.value='';this._text='';this.dataset={};this.parentNode=null;
  this.replaceCount=0;
 }
 set textContent(v){this._text=String(v);this.children=[];}
 get textContent(){return this.children.length?this.children.map(c=>c.nodeType===3?c.data:c.textContent).join(''):this._text;}
 setAttribute(k,v){this.attrs[k]=String(v);}
 getAttribute(k){return this.attrs[k];}
 matches(s){return s.startsWith('.')&&this.classList.contains(s.slice(1));}
 closest(s){return s.split(',').some(p=>this.matches(p))?this:this.parentNode?.closest(s);}
 append(...nodes){
  for(const n of nodes){
   const item=typeof n==='string'?{nodeType:3,data:n,parentNode:this}:n;
   item.parentNode=this;this.children.push(item);
  }
 }
 replaceChildren(...nodes){this.replaceCount++;this.children=[];this.append(...nodes);}
 querySelector(sel){
  const cls=sel.startsWith('.')?sel.slice(1):null;
  for(const c of this.children){
   if(c.nodeType===3)continue;
   if(cls&&(c.className||'').split(/\\s+/).includes(cls))return c;
   const found=c.querySelector?.(sel);if(found)return found;
  }
  return null;
 }
 querySelectorAll(sel){
  const out=[],cls=sel.startsWith('.')?sel.slice(1):null;
  const walk=el=>{for(const c of el.children||[]){if(c.nodeType===3)continue;if(cls&&(c.className||'').split(/\\s+/).includes(cls))out.push(c);walk(c);}};
  walk(this);return out;
 }
 addEventListener(){}
 showModal(){this.open=true;}
 close(){this.open=false;}
}
const html=new El('html'),body=new El('body'),reader=new El('dialog');
const observers=[];
global.NodeFilter={SHOW_TEXT:4};
global.AbortSignal={timeout:()=>undefined};
let uuidSeq=0;
global.crypto={randomUUID:()=>`11111111-1111-4111-8111-11111111111${++uuidSeq}`};
global.document={
 documentElement:html,body,querySelector:s=>body.querySelector(s),addEventListener(){},
 createElement:t=>new El(t),createElementNS:(_ns,t)=>new El(t),
 getElementById:id=>id==='terminal-sheet'?reader:null,
};
global.location={pathname:'/',hash:''};
const visited=[],posted=[];
global.window={
 addEventListener(){},
 AGENTSTACK_DEMO:{portraitURL:n=>'/view/portrait?name='+encodeURIComponent(n)},
 OrreryMobileTerminal:{available:()=>true,canLeave:()=>true,current:()=>'OtherAgent',open:(n)=>visited.push(n)},
};
global.MutationObserver=class{
 constructor(fn){this.fn=fn;this.target=null;this.opts=null;observers.push(this);}
 observe(target,opts){this.target=target;this.opts=opts||{};}
};
"""


@pytest.mark.parametrize('tz,expected', [('America/New_York', '12/20 18:25'), ('Asia/Tokyo', '12/21 08:25')])
def test_sticker_created_label_follows_device_timezone(tz, expected):
    import os
    import subprocess
    from pathlib import Path
    script = Path(__file__).parents[1] / 'dashboard/mobile/stickers.js'
    env = dict(os.environ, TZ=tz)
    subprocess.run(['node', '-e', DECK_PAGE + """
eval(fs.readFileSync(process.argv[1],'utf8').replace('window.OrreryStickers={',
 'window.OrreryStickers={card,'));
const row={key:'a'.repeat(32),revision:2,created:1797809100,name:'SampleAgent',question:'Question?',color:'gold',origin_instance:'b'.repeat(32),source:{}};
const dated=window.OrreryStickers.card(row,false);
assert.equal(dated.querySelector('.sticker-created').textContent,process.argv[2]);
""", str(script), expected], check=True, env=env)


def test_deck_actions_and_an_earlier_relays_dots():
    import subprocess
    from pathlib import Path
    script=Path(__file__).parents[1]/'dashboard/mobile/stickers.js'
    subprocess.run(['node','-e',DECK_PAGE+"""
const origin='a'.repeat(32),key='b'.repeat(32),key2='d'.repeat(32);
const plainRow={key,revision:2,created:100,name:'OrchidAgent',question:'Check /Users/demo-user/notes on demo-host?',detail:'Details for Orchid on demo-host.',color:'gold',origin_instance:origin};
const secondRow={key:key2,revision:2,created:95,name:'OrchidTwo',question:'Second /Users/demo-user task',detail:'Second detail.',color:'blue',origin_instance:origin};
let activeRows=[plainRow,secondRow];
global.fetch=async(url,init={})=>{
 if(init.method==='POST'){
  const body=JSON.parse(init.body);
  posted.push([url,body]);
  activeRows=activeRows.filter(r=>r.key!==body.key);
  return {ok:true,status:200,json:async()=>({status:200})};
 }
 if(!url.startsWith('/view/peer-relay/')){
  return {ok:true,status:200,json:async()=>({origin_instance:'e'.repeat(32),revision:1,count:0,items:[],before:null,writable:true})};
 }
 const items=activeRows;
 return {ok:true,status:200,json:async()=>({origin_instance:origin,revision:plainRow.revision,count:items.length,items,before:null,writable:true})};
};
eval(fs.readFileSync(process.argv[1],'utf8').replace('window.OrreryStickers={',
 'window.OrreryStickers={open,pill,deck,card,valid,'));
(async()=>{
 const {observe,peers,open,pill,deck,card:makeCard,valid}=window.OrreryStickers;
 const legacy={...plainRow,source:{}};
 delete legacy.created;
 assert.ok(valid(legacy));
 for(const compact of [true,false]){
  assert.equal(makeCard(legacy,compact).querySelector('.sticker-created'),null);
  const dated=makeCard({...legacy,created:1797809100},compact);
  const expected=new Intl.DateTimeFormat('ja-JP',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).format(1797809100*1000);
  assert.equal(dated.querySelector('.sticker-created').textContent,expected);
 }
 const arrive=async revision=>{
  observe({origin_instance:origin,revision,count:activeRows.length},'demo-host');await new Promise(r=>setTimeout(r,20));
 };
 peers([{name:'demo-host',online:true,stats:{origin_instance:origin,revision:1,count:2}}]);
 await arrive(2);
 assert.equal(pill.querySelector('.sticker-summary').textContent,plainRow.question);
 await open();
 let card=deck.querySelector('.sticker-card');
 assert.equal(card.querySelector('.sticker-face').src,'/view/portrait?name=OrchidAgent%40demo-host');
 const plainStamp=new Intl.DateTimeFormat('ja-JP',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',hourCycle:'h23'}).format(plainRow.created*1000);
 assert.equal(card.querySelector('.sticker-grow').textContent,'OrchidAgent · demo-host'+plainStamp);
 assert.equal(card.children[1].textContent,plainRow.question);
 assert.equal(card.children[2].textContent,plainRow.detail);
 const input=card.querySelector('.sticker-field').children[1];
 assert.equal(input.type,'text');
 input.value='Reply with /Users/demo-user';
 input.oninput();
 const openReaderBtn=card.children[0].children[2];
 assert.equal(openReaderBtn.attrs['aria-label'],'Open sender Reader');
 openReaderBtn.onclick();
 assert.deepStrictEqual(visited,['OrchidAgent@demo-host']);
 await open();
 deck.querySelector('.sticker-field').children.find(b=>b.getAttribute('aria-label')==='Send reply').onclick();
 await new Promise(r=>setTimeout(r,20));
 assert.equal(posted[0][0],'/view/peer-relay/demo-host/view/stickers/reply');
 assert.equal(posted[0][1].text,'Reply with /Users/demo-user');
 assert.equal(posted[0][1].key,key);

 const dismissBtn=deck.querySelector('.sticker-card').children[0].children[3];
 assert.equal(dismissBtn.attrs['aria-label'],'Dismiss without replying');
 dismissBtn.onclick();
 await new Promise(r=>setTimeout(r,20));
 assert.equal(posted[1][0],'/view/peer-relay/demo-host/view/stickers/dismiss');
 assert.equal(posted[1][1].key,key2);
 assert.equal('text' in posted[1][1],false);

 // An earlier relay in Demo sends dots without a name. The sticker can still be answered.
 plainRow.revision=4;activeRows=[{...plainRow,name:'',question:'••••',detail:'••••'}];
 await arrive(4);await open();
 const dots=deck.querySelector('.sticker-card');
 assert.equal(dots.querySelector('.sticker-face'),null);
 const reply=dots.querySelector('.sticker-field').children[1];
 reply.value='Yes';reply.oninput();dots.querySelector('.sticker-field').children.find(b=>b.getAttribute('aria-label')==='Send reply').onclick();
 await new Promise(r=>setTimeout(r,20));
 assert.equal(posted[2][1].text,'Yes');
})().catch(e=>{console.error(e);process.exit(1);});
""",str(script)],check=True)


@pytest.mark.parametrize('peer', ['', 'demo-host'], ids=['this-computer', 'another-computer'])
def test_a_reply_the_sender_closed_first_is_never_lost(peer):
    import subprocess
    from pathlib import Path
    script=Path(__file__).parents[1]/'dashboard/mobile/stickers.js'
    subprocess.run(['node','-e',DECK_PAGE+"""
const origin='a'.repeat(32),peer=process.argv[2],prefix=peer?'/view/peer-relay/'+peer:'';
const row=(n,extra)=>({key:n.repeat(32),revision:2,created:100,name:'OrchidAgent',question:'Question '+n,origin_instance:origin,...extra});
let open_=[],revision=1,before=null,answer=()=>409;
global.fetch=async(url,init={})=>{
 if(init.method==='POST'){
  const body=JSON.parse(init.body);posted.push(body);
  const status=answer(body);if(!status)throw Error('timeout');
  return {ok:status===200,status,json:async()=>({status})};
 }
 if(!url.startsWith(prefix+'/view/stickers'))return {ok:true,json:async()=>({origin_instance:'e'.repeat(32),revision:1,count:0,items:[],before:null,writable:true})};
 return {ok:true,json:async()=>({origin_instance:origin,revision,count:open_.length+(before?1:0),items:open_,before,writable:true})};
};
eval(fs.readFileSync(process.argv[1],'utf8').replace('window.OrreryStickers={',
 'window.OrreryStickers={open,pill,deck,drafts,'));
(async()=>{
 const {observe,open,pill,deck,drafts}=window.OrreryStickers;
 const wait=()=>new Promise(r=>setTimeout(r,20)),$=c=>deck.querySelector('.'+c),field=()=>{
  const children=$('sticker-field').children;
  return [children.find(e=>label(e)==='Reply'),children.find(e=>['Send reply','Copy reply'].includes(label(e)))];
 };
 const show=async rows=>{open_=rows;observe({origin_instance:origin,revision:++revision,count:rows.length},peer);await wait();};
 const write=text=>{field()[0].value=text;field()[0].oninput();};
 const label=b=>b.attrs['aria-label'];

 // Closed before the reply arrives, and nothing else is open.
 await show([row('b')]);await open();write('Late answer');
 open_=[];revision++;field()[1].onclick();await wait();
 assert.equal(posted.length,1);
 assert.ok(deck.open);
 assert.equal($('sticker-unsent')?.textContent,'Closed · Not sent');
 assert.equal(field()[0].value,'Late answer');
 assert.equal(label(field()[1]),'Copy reply');
 // It stays within reach after the deck is folded, until the person discards it.
 deck.close();observe({origin_instance:origin,revision:++revision,count:0},peer);
 assert.equal(pill.hidden,false);
 await open();assert.equal(field()[0].value,'Late answer');
 const discard=$('sticker-card').children[0].children.at(-1);
 assert.equal(label(discard),'Discard reply');discard.onclick();
 assert.equal(posted.length,1);assert.equal(drafts.size,0);assert.equal(deck.open,false);assert.equal(pill.hidden,true);

 // Closed while the person is still writing. Another sticker is open.
 await show([row('c',{created:200}),row('d')]);await open();write('Half writ');
 await show([row('d')]);
 assert.equal($('sticker-unsent')?.textContent,'Closed · Not sent');
 assert.equal(field()[0].value,'Half writ');
 $('sticker-card').children[0].children.at(-1).onclick();
 assert.equal($('sticker-unsent'),null);

 // A kept reply does not hide that another one was sent.
 await show([row('7',{created:300}),row('8')]);await open();write('Kept');await show([row('8')]);
 deck.querySelectorAll('.sticker-action').find(b=>label(b)==='Next').onclick();write('Delivered');
 answer=()=>200;open_=[];revision++;field()[1].onclick();await wait();
 assert.equal($('sticker-notice')?.textContent,'Reply sent');
 assert.equal(field()[0].value,'Kept');
 $('sticker-card').children[0].children.at(-1).onclick();

 // A sticker without a written reply leaves as before.
 await show([]);assert.equal($('sticker-card'),null);

 // The answer to a sent reply was lost. Retry with the same operation settles it.
 // Until then the words stay as sent: a changed reply could not tell that the first one arrived.
 answer=()=>0;await show([row('e')]);await open();write('Sent once');assert.equal(field()[0].readOnly,false);
 field()[1].onclick();await wait();assert.equal(field()[0].readOnly,true);
 await show([]);
 assert.equal($('sticker-unsent')?.textContent,'Unconfirmed · Retry');
 assert.equal(field()[0].readOnly,true);
 answer=()=>200;field()[1].onclick();await wait();
 const [first,again]=posted.slice(-2);assert.deepStrictEqual(again,first);
 assert.equal(drafts.size,0);assert.equal(deck.open,false);

 // The sender changed the sticker. It is still open, so the reply can be sent again.
 answer=()=>409;await show([row('f')]);await open();write('Try again');
 open_=[row('f',{revision:20})];revision=20;field()[1].onclick();await wait();
 assert.equal($('sticker-unsent'),null);
 assert.equal($('sticker-notice').textContent,'Not sent');
 answer=()=>200;field()[1].onclick();await wait();
 assert.equal(posted.at(-1).text,'Try again');assert.equal(posted.at(-1).revision,20);
 assert.notEqual(posted.at(-1).operation_id,posted.at(-2).operation_id);

 // Beyond the first page a sticker is not listed, but it is not closed either.
 await show([row('1',{revision:12}),row('2',{revision:5})]);await open();
 deck.querySelectorAll('.sticker-action').find(b=>label(b)==='Next').onclick();write('Older');
 before=12;await show([row('1',{revision:12})]);await wait();
 deck.querySelectorAll('.sticker-action').find(b=>label(b)==='Next')?.onclick();
 assert.equal($('sticker-unsent'),null);assert.equal([...drafts.values()][0],'Older');
})().catch(e=>{console.error(e);process.exit(1);});
""",str(script),peer],check=True)


def test_sticker_pdf_streams_and_revokes_when_closed(tmp_path):
    from dashboard import mobile_history as mh
    pdf_path = tmp_path / 'report-2p.pdf'
    other_path = tmp_path / 'secret.pdf'
    pdf_bytes = b'%PDF-1.4\n%\xe2\xe3\xcf\xd3\n' + b'0' * 1024 + b'\n%%EOF\n'
    pdf_path.write_bytes(pdf_bytes)
    other_path.write_bytes(b'%PDF-1.4\nsecret')

    ledger = {'k1': str(pdf_path)}
    cockpit_token = 'A' * 32
    client = mh.HistoryClient(1)
    client.sticker_file = ledger.get

    def fake_get(path, *, limit=mh.MAX_UPSTREAM_BYTES, too_large='history_unavailable', body=None):
        assert path == '/telemetry/conversation/path-image?mobile=1'
        assert body == {'name': 'Vega', 'path': str(pdf_path)}
        return 200, {'ok': True, 'kind': 'pdf', 'mime': 'application/pdf', 'label': 'report-2p.pdf', 'media': cockpit_token}

    client._get = fake_get
    ref = client.sticker_ref('Vega', 'k1')
    result = client.preview('Vega', ref)
    assert result['kind'] == 'pdf' and result['mime'] == 'application/pdf' and result['label'] == 'report-2p.pdf'
    media_ref = result['media_ref']
    assert client.document_media_label('Vega', media_ref) == 'report-2p.pdf'

    # Different agent cannot reuse this media ref.
    with pytest.raises(LookupError):
        with client.document_stream('Other', media_ref, 'GET', None):
            pass

    # Unattached sticker key cannot open any file.
    unattached_ref = client.sticker_ref('Vega', 'k2')
    with pytest.raises(LookupError, match='preview_expired'):
        client.preview('Vega', unattached_ref)

    # Active sticker streams cleanly.
    seen_paths = []
    from contextlib import contextmanager
    @contextmanager
    def fake_binary(path, kind, method, range_header):
        seen_paths.append((path, kind, method, range_header))
        yield SimpleNamespace(status=200), 'application/pdf', len(pdf_bytes)
    client._document_binary = fake_binary
    with client.document_stream('Vega', media_ref, 'GET', None) as (_, mime, length):
        assert mime == 'application/pdf' and length == len(pdf_bytes)
    assert seen_paths == [('/telemetry/conversation/markdown-media?media=' + cockpit_token, 'pdf', 'GET', None)]

    # Answering or dismissing the sticker immediately revokes the already-issued media_ref.
    ledger.clear()
    with pytest.raises(LookupError, match='preview_expired'):
        with client.document_stream('Vega', media_ref, 'GET', None):
            pass

    # Arbitrary phone-supplied paths cannot open PDFs or videos without a sticker.
    for kind, mime, path_val in (('pdf', 'application/pdf', str(other_path)), ('video', 'video/mp4', str(tmp_path / 'clip.mp4'))):
        def fake_arbitrary(path, *, limit=mh.MAX_UPSTREAM_BYTES, too_large='history_unavailable', body=None):
            return 200, {'ok': True, 'kind': kind, 'mime': mime, 'label': 'x', 'media': 'B' * 32}
        client._get = fake_arbitrary
        with pytest.raises(mh.HistoryUnavailable, match='preview_type_denied'):
            client.path('Vega', path_val)


def test_ended_agent_sticker_pdf_and_video_fallback_revokes_and_handles_old_cockpit(tmp_path):
    from contextlib import contextmanager
    from pathlib import Path
    from dashboard import mobile_history as mh

    pdf_path = tmp_path / 'ended.pdf'
    pdf_bytes = b'%PDF-1.4\n%\xe2\xe3\xcf\xd3\n' + b'0' * 1024 + b'\n%%EOF\n'
    pdf_path.write_bytes(pdf_bytes)
    video_path = tmp_path / 'ended.mp4'
    video_bytes = b'\x00\x00\x00\x18ftypmp42' + b'\x00' * 32
    video_path.write_bytes(video_bytes)
    note_path = tmp_path / 'ended.txt'
    note_path.write_text('still readable', encoding='utf-8')

    ledger = {'kp': str(pdf_path), 'kv': str(video_path), 'kt': str(note_path)}
    client = mh.HistoryClient(1)
    client.sticker_file = ledger.get

    for key, kind, mime, token, size in (
        ('kp', 'pdf', 'application/pdf', 'P' * 32, len(pdf_bytes)),
        ('kv', 'video', 'video/mp4', 'V' * 32, len(video_bytes)),
    ):
        calls = []

        def fake_get(path, *, limit=mh.MAX_UPSTREAM_BYTES, too_large='history_unavailable', body=None):
            calls.append((path, body))
            if body == {'name': 'EndedAgent', 'path': ledger[key]}:
                return 400, {'ok': False, 'error': 'reference_expired'}
            assert path == '/telemetry/conversation/path-image?mobile=1'
            assert body == {'path': ledger[key]}
            return 200, {'ok': True, 'kind': kind, 'mime': mime, 'label': Path(ledger[key]).name, 'media': token}

        @contextmanager
        def fake_binary(path, k, method, range_header):
            yield SimpleNamespace(status=206 if range_header else 200), mime, 16 if range_header else size

        client._get = fake_get
        client._document_binary = fake_binary
        ref = client.sticker_ref('EndedAgent', key)
        preview = client.preview('EndedAgent', ref)
        assert preview['kind'] == kind and preview['mime'] == mime
        assert calls == [
            ('/telemetry/conversation/path-image?mobile=1', {'name': 'EndedAgent', 'path': ledger[key]}),
            ('/telemetry/conversation/path-image?mobile=1', {'path': ledger[key]}),
        ]
        media_ref = preview['media_ref']
        with client.document_stream('EndedAgent', media_ref, 'GET', 'bytes=0-15') as (src, got_mime, got_len):
            assert src.status == 206 and got_mime == mime and got_len == 16

        # Closing/answering the sticker immediately revokes continuation reads too.
        saved = ledger.pop(key)
        with pytest.raises(LookupError, match='preview_expired'):
            with client.document_stream('EndedAgent', media_ref, 'GET', 'bytes=16-31'):
                pass
        ledger[key] = saved

    # Older cockpit rejecting mobile=1 without name falls back cleanly to legacy path-image.
    legacy_calls = []

    def fake_old_cockpit(path, *, limit=mh.MAX_UPSTREAM_BYTES, too_large='history_unavailable', body=None):
        legacy_calls.append((path, body))
        if body == {'name': 'EndedAgent', 'path': str(note_path)}:
            return 400, {'ok': False, 'error': 'reference_expired'}
        if path == '/telemetry/conversation/path-image?mobile=1' and body == {'path': str(note_path)}:
            return 400, {'ok': False, 'error': 'invalid_query'}
        assert path == '/telemetry/conversation/path-image' and body == {'path': str(note_path)}
        return 200, {'ok': True, 'kind': 'text', 'mime': 'text/plain', 'label': 'ended.txt', 'text': 'still readable'}

    client._get = fake_old_cockpit
    note_ref = client.sticker_ref('EndedAgent', 'kt')
    note_preview = client.preview('EndedAgent', note_ref)
    assert note_preview['kind'] == 'text' and note_preview['text'] == 'still readable'
    assert legacy_calls == [
        ('/telemetry/conversation/path-image?mobile=1', {'name': 'EndedAgent', 'path': str(note_path)}),
        ('/telemetry/conversation/path-image?mobile=1', {'path': str(note_path)}),
        ('/telemetry/conversation/path-image', {'path': str(note_path)}),
    ]


def test_pdf_uses_inapp_viewer_on_mobile_and_keeps_iframe_on_desktop():
    import shutil, subprocess
    from pathlib import Path
    node = shutil.which('node')
    if not node:
        pytest.skip('node not installed')
    conv_js = Path(__file__).resolve().parents[1] / 'dashboard' / 'mobile' / 'conversation.js'
    subprocess.run([node, '-e', """
const assert = require('node:assert/strict');
const fs = require('node:fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
const start = src.indexOf('function useInAppPdf(');
const end = src.indexOf('function enableDocumentZoom(', start);
assert(start > 0 && end > start);
const make = (tag, cls, txt) => {
  const el = {tagName: tag.toUpperCase(), className: cls || '', textContent: txt || '', children: [],
    append(...xs) { this.children.push(...xs); }};
  return el;
};
const fn2 = (ua, maxTouchPoints = 0) => new Function('make', 'REF', 'relayPrefix', 'baseName', 'navigator', 'window',
  'let previewPdfAbort=null; ' +
  src.slice(src.indexOf('function useInAppPdf('), src.indexOf('function ensurePdfStyles(')) +
  src.slice(src.indexOf('function nativeDocumentMedia('), src.indexOf('function enableDocumentZoom(')) +
  '; return nativeDocumentMedia;'
)(make, /^[a-f0-9]{32}$/, '/local', 'LocalAgent', {userAgent: ua, maxTouchPoints}, {
  OrreryConversationDocument: {mediaElement: (k, l) => make(k === 'pdf' ? 'iframe' : 'video', 'el', l)}
});
const val = {ok: true, kind: 'pdf', mime: 'application/pdf', media_ref: 'a'.repeat(32)};
for (const [ua, touch, prefix, targetName] of [
  ['Mozilla/5.0 (Linux; Android 15; Pixel 8) Chrome/124.0', 5, '/view/peer-relay/mac', 'RemoteAgent'],
  ['Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Safari/605.1', 5, '/local', 'LocalAgent'],
  ['Mozilla/5.0 (iPad; CPU OS 18_0 like Mac OS X) Safari/605.1', 5, '/local', 'LocalAgent'],
  ['Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Safari/605.1', 5, '/local', 'LocalAgent'], // iPadOS desktop UA
]) {
  const holder = fn2(ua, touch)(val, 'report-2p.pdf', '2', {prefix, targetName});
  assert.equal(holder.children.length, 1);
  assert.equal(holder.children[0].tagName, 'BUTTON');
  assert.equal(holder.children[0].type, 'button');
  assert.equal(holder.children[0].textContent, 'Open PDF · report-2p.pdf');
}
// Desktop PC keeps native iframe + Full screen PDF link.
const pc = fn2('Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) Chrome/130.0', 0)(val, 'report-2p.pdf', '2', {prefix: '/local', targetName: 'LocalAgent'});
assert.equal(pc.children.length, 2);
assert.equal(pc.children[0].tagName, 'A');
assert.equal(pc.children[0].textContent, 'Full screen PDF');
assert.equal(pc.children[0].href, '/local/view/conversation/document-media?name=LocalAgent&ref=' + 'a'.repeat(32) + '#page=2');
assert.equal(pc.children[1].tagName, 'IFRAME');
""", str(conv_js)], check=True)
