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
        status, data=request()
        assert status==200 and b'Private' not in data
        status, data=request(**{'X-ORRERY-Mobile-Demo-Mask':'1'})
        assert status==200 and b'Private' in data
        demo_state.clear()
        status, data=request(**{'X-ORRERY-Mobile-Demo-Mask':'1'})
        assert status==200 and b'Private' not in data
        demo_state['on']=True
        for hdrs in (dict(Origin='https://wrong.test'),dict(Host='wrong.test'),{'Tailscale-User-Login':'wrong'}):
            status, data=request('/reply',**hdrs)
            assert status==403 and b'Private' not in data
        status, data=request('/reply')
        assert status==(200 if enabled else 403) and b'Private' not in data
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


def test_summary_hitches_a_ride_on_roster(tmp_path, monkeypatch):
    from _dashboard_http_fixture import dashboard_http_fixture
    path=tmp_path/'fixture.db'
    with sqlite3.connect(path) as conn:
        conn.execute('CREATE TABLE fixture(id INTEGER)')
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


def test_demo_summary_never_reuses_plaintext():
    state={'on':False}
    handler=SimpleNamespace(server=SimpleNamespace(mobile_can_send=lambda:True,
        mobile_demo=SimpleNamespace(status=lambda:state)))
    page=dict(items=[dict(name='Private',question='Private',detail='Private')])
    assert 'Private' in str(relay.Handler._project_stickers(handler,page))
    assert 'Private' not in str(relay.Handler._project_stickers(handler,page,summary=True))
    state['on']=True
    assert 'Private' not in str(relay.Handler._project_stickers(handler,page,summary=True))
    assert 'Private' not in str(relay.Handler._project_stickers(handler,page,summary=True,partial_mask=True))
    assert 'Private' not in str(relay.Handler._project_stickers(handler,page))
    assert 'Private' in str(relay.Handler._project_stickers(handler,page,partial_mask=True))
    state.clear()
    assert 'Private' not in str(relay.Handler._project_stickers(handler,page,partial_mask=True))


def test_peer_stickers_demo_mask_header_boundary(tmp_path, monkeypatch):
    from test_peer_relay_bridge import _make_bridge_stack, _teardown_bridge_stack
    stack = _make_bridge_stack(tmp_path, monkeypatch)
    try:
        upstream_port = stack['dash_httpd'].server_port
        demo_state = {'on': True}
        cfg = relay.Config('owner@example.test', 'https://phone.example.ts.net',
                           upstream_port=upstream_port, input_enabled=True, phone_policy_reviewed=True)
        srv = relay.make_server(cfg, store=Store(), test_port=0,
                                demo_client=SimpleNamespace(status=lambda: demo_state))
        srv.mobile_upstream.sticker_bridge = notes.Bridge(cfg)
        item = dict(key='a'*32, revision=1, created=100, name='PeerAgent',
                    question='Peer Private', detail='Peer Detail', origin_instance='b'*32)
        peer_item = [item]
        orig_peer_relay = srv.mobile_upstream.peer_relay
        def peer_relay_stub(method, machine, target, **kw):
            status, ctype, raw, extra, head_len = orig_peer_relay(method, machine, target, **kw)
            assert status == 200
            assert 'x-orrery-mobile-demo-mask' not in {k.lower() for k in stack['recorded'][-1]['headers']}
            return 200, 'application/json', json.dumps(dict(
                origin_instance='b'*32, revision=1, count=1, items=peer_item, before=None)).encode(), [], None
        srv.mobile_upstream.peer_relay = peer_relay_stub
        with serving(srv) as port:
            def get_peer(**overrides):
                headers = {'Host': 'phone.example.ts.net', 'Tailscale-User-Login': cfg.owner_login, **overrides}
                con = http.client.HTTPConnection('localhost', port)
                con.request('GET', '/view/peer-relay/node-b/view/stickers', headers=headers)
                res = con.getresponse()
                data = json.loads(res.read())
                con.close()
                return res.status, data
            status, data = get_peer()
            assert status == 200 and data['items'][0]['question'] == '••••' and data['items'][0]['name'] == ''
            status, data = get_peer(**{'X-ORRERY-Mobile-Demo-Mask': '1'})
            assert status == 200 and data['items'][0]['question'] == 'Peer Private' and data['items'][0]['name'] == 'PeerAgent'
            # Peer itself in Demo ON returns masked items; header is not forwarded so peer mask stays intact.
            peer_item[0] = dict(item, name='', question='••••', detail='••••')
            status, data = get_peer(**{'X-ORRERY-Mobile-Demo-Mask': '1'})
            assert status == 200 and data['items'][0]['question'] == '••••' and data['items'][0]['name'] == ''
            peer_item[0] = item
            demo_state.clear()
            status, data = get_peer(**{'X-ORRERY-Mobile-Demo-Mask': '1'})
            assert status == 200 and data['items'][0]['question'] == '••••'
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
const element=()=>({setAttribute(){},append(){},replaceChildren(){},querySelector(){},addEventListener(){}});
global.document={body:element(),createElement:element,createElementNS:element,getElementById:element};
global.location={pathname:'/'};
global.window={addEventListener(){}};
global.MutationObserver=class{observe(){}};
eval(fs.readFileSync(process.argv[1],'utf8').replace('={observe,peers};',
 '={observe,source,rows,bind,drafts,operations};'));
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


def test_deck_demo_partial_masking_and_actions():
    import subprocess
    from pathlib import Path
    script=Path(__file__).parents[1]/'dashboard/mobile/stickers.js'
    subprocess.run(['node','-e',"""
const assert=require('assert'),fs=require('fs');
class El{
 constructor(tag){
  this.tagName=tag.toUpperCase();this.children=[];this.attrs={};this.className='';
  this.classList={add:(...c)=>{for(const x of c)if(!this.className.split(/\\s+/).includes(x))this.className=(this.className?this.className+' ':'')+x;}};
  this.hidden=false;this.open=false;this.disabled=false;this.value='';this._text='';this.dataset={};this.parentNode=null;
  this.replaceCount=0;
 }
 set textContent(v){this._text=String(v);this.children=[];}
 get textContent(){return this.children.length?this.children.map(c=>c.nodeType===3?c.data:c.textContent).join(''):this._text;}
 setAttribute(k,v){this.attrs[k]=String(v);}
 getAttribute(k){return this.attrs[k];}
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
 documentElement:html,body,
 createElement:t=>new El(t),createElementNS:(_ns,t)=>new El(t),
 getElementById:id=>id==='terminal-sheet'?reader:null,
};
global.location={pathname:'/',hash:''};
const visited=[],posted=[],fetches=[];
const maskText=s=>String(s).replace(/demo-user/g,'*********').replace(/demo-host/g,'*********').replace(/Orchid/g,'******');
const maskNode=el=>{
 for(const c of el.children||[]){
  if(c.nodeType===3){c.data=maskText(c.data);}
  else maskNode(c);
 }
 if(el.children.length===0&&el._text)el._text=maskText(el._text);
};
global.window={
 addEventListener(){},
 AGENTSTACK_DEMO:{portraitURL:n=>'/view/portrait?name='+encodeURIComponent(n)},
 OrreryMobileTerminal:{available:()=>true,canLeave:()=>true,current:()=>'OtherAgent',open:(n)=>visited.push(n)},
};
global.MutationObserver=class{
 constructor(fn){this.fn=fn;this.target=null;this.opts=null;observers.push(this);}
 observe(target,opts){this.target=target;this.opts=opts||{};}
};
function triggerAttr(target,attr){
 for(const o of observers){
  if(o.target!==target||!o.opts.attributes)continue;
  if(Array.isArray(o.opts.attributeFilter)&&!o.opts.attributeFilter.includes(attr))continue;
  o.fn([{type:'attributes',target,attributeName:attr}]);
 }
}
const origin='a'.repeat(32),key='b'.repeat(32),key2='d'.repeat(32);
const plainRow={key,revision:2,created:100,name:'OrchidAgent',question:'Check /Users/demo-user/notes on demo-host?',detail:'Details for Orchid on demo-host.',color:'gold',origin_instance:origin};
const secondRow={key:key2,revision:2,created:95,name:'OrchidTwo',question:'Second /Users/demo-user task',detail:'Second detail.',color:'blue',origin_instance:origin};
let serverDemoOn=false;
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
 const hdrs=init.headers||{};
 fetches.push([url,hdrs['X-ORRERY-Mobile-Demo-Mask']||null]);
 const maskOnServer=serverDemoOn&&hdrs['X-ORRERY-Mobile-Demo-Mask']!=='1';
 const items=activeRows.map(r=>maskOnServer?{...r,name:'',question:'••••',detail:'••••'}:r);
 return {ok:true,status:200,json:async()=>({origin_instance:origin,revision:plainRow.revision,count:items.length,items,before:null,writable:true})};
};
eval(fs.readFileSync(process.argv[1],'utf8').replace('={observe,peers};',
 '={observe,peers,open,pill,deck,card,valid};'));
(async()=>{
 const {observe,peers,open,pill,deck,card:makeCard,valid}=window.OrreryStickers;
 const legacy={...plainRow,source:{}};
 delete legacy.created;
 assert.ok(valid(legacy));
 for(const compact of [true,false]){
  assert.equal(makeCard(legacy,compact).querySelector('.sticker-created'),null);
  const dated=makeCard({...legacy,created:1797809100},compact);
  assert.equal(dated.querySelector('.sticker-created').textContent,'12/21 08:25');
 }
 // 1. demo-sync.js not loaded (no data-demo-sync, no data-demo) -> fail-closed!
 peers([{name:'demo-host',online:true,stats:{origin_instance:origin,revision:1,count:2,items:[{key,revision:1,created:90,name:'',question:'••••',origin_instance:origin}]}}]);
 observe({origin_instance:origin,revision:2,count:2,items:[{key,revision:2,created:100,name:'',question:'••••',origin_instance:origin}]},'demo-host');
 await new Promise(r=>setTimeout(r,20));
 assert.equal(pill.querySelector('.sticker-summary').textContent,'••••');
 await open();
 let card=deck.querySelector('.sticker-card');
 assert.equal(card.querySelector('.sticker-face'),null);
 assert.equal(card.querySelector('.sticker-grow').textContent,'••••01/01 09:01');
 assert.equal(card.children[1].textContent,'••••');
 assert.equal(card.children[2].textContent,'••••');
 assert.equal(card.querySelector('.sticker-field').children[0].type,'password');
 assert.equal(card.children[0].children[1].attrs['aria-label'],'Dismiss without replying');

 // 2. data-demo-sync alone changing undefined -> ready (initial Demo OFF, data-demo unset) -> recovers unmasked!
 html.dataset.demoSync='ready';
 triggerAttr(html,'data-demo-sync');
 await new Promise(r=>setTimeout(r,20));
 card=deck.querySelector('.sticker-card');
 assert.equal(card.children[1].textContent,plainRow.question);
 assert.equal(card.querySelector('.sticker-field').children[0].type,'text');

 // 3. Repeated ready mutations (4s poll) -> 0 wasted re-renders and input node is preserved!
 const savedInput=card.querySelector('.sticker-field').children[0];
 savedInput.value='Keep draft';savedInput.oninput();
 const beforeDeckReplaces=deck.replaceCount,beforePillReplaces=pill.replaceCount,beforeFetches=fetches.length;
 html.dataset.demoSync='ready';
 triggerAttr(html,'data-demo-sync');
 await new Promise(r=>setTimeout(r,20));
 assert.equal(deck.replaceCount,beforeDeckReplaces);
 assert.equal(pill.replaceCount,beforePillReplaces);
 assert.equal(fetches.length,beforeFetches);
 assert.strictEqual(deck.querySelector('.sticker-field').children[0],savedInput);

 // 4. failed -> ready recovery (Demo OFF).
 html.dataset.demoSync='failed';
 triggerAttr(html,'data-demo-sync');
 assert.equal(deck.querySelector('.sticker-card').children[1].textContent,'••••');
 assert.equal(deck.querySelector('.sticker-field').children[0].type,'password');
 html.dataset.demoSync='ready';
 triggerAttr(html,'data-demo-sync');
 assert.equal(deck.querySelector('.sticker-card').children[1].textContent,plainRow.question);
 assert.equal(deck.querySelector('.sticker-field').children[0].value,'Keep draft');

 // 5. Server Demo ON while client still OFF (4s lag window) -> server returns masked placeholder ->
 //    client transitions to Demo ON + maskContent ready -> re-fetches ONCE with X-ORRERY-Mobile-Demo-Mask: 1!
 serverDemoOn=true;
 deck.close();
 observe({origin_instance:origin,revision:3,count:2,items:[{key,revision:3,created:101,name:'',question:'••••',origin_instance:origin}]},'demo-host');
 plainRow.revision=3;
 await new Promise(r=>setTimeout(r,20));
 assert.equal(fetches[fetches.length-1][1],null);
 assert.equal(pill.querySelector('.sticker-summary').textContent,'••••');

 // 5b. OrreryDemo with mask only (no maskContent) -> treated as unready -> fail-closed!
 window.OrreryDemo={on:true,mask:maskText};
 html.dataset.demo='on';
 triggerAttr(html,'data-demo');
 assert.equal(pill.querySelector('.sticker-summary').textContent,'••••');

 // 5c. OrreryDemo.maskContent becomes ready (demo-sync transitions pending -> ready) -> re-fetches ONCE with header!
 html.dataset.demoSync='pending';
 triggerAttr(html,'data-demo-sync');
 window.OrreryDemo={on:true,mask:maskText,maskContent:maskNode};
 html.dataset.demoSync='ready';
 const fetchCountBefore=fetches.length;
 triggerAttr(html,'data-demo-sync');
 await new Promise(r=>setTimeout(r,20));
 assert.equal(fetches.length,fetchCountBefore+1);
 assert.equal(fetches[fetches.length-1][1],'1');
 assert.equal(pill.querySelector('.sticker-summary').textContent,'Check /Users/*********/notes on *********?');

 // 6. Open deck in Demo ON: portrait, masked labels, type=text, Open sender Reader, reply, and dismiss.
 await open();
 card=deck.querySelector('.sticker-card');
 assert.equal(card.querySelector('.sticker-face').src,'/view/portrait?name=OrchidAgent%40demo-host');
 assert.equal(card.querySelector('.sticker-grow').textContent,'******Agent · *********01/01 09:01');
 assert.equal(card.children[1].textContent,'Check /Users/*********/notes on *********?');
 assert.equal(card.children[2].textContent,'Details for ****** on *********.');
 const input=card.querySelector('.sticker-field').children[0];
 assert.equal(input.type,'text');
 input.value='Reply with /Users/demo-user';
 input.oninput();
 const openReaderBtn=card.children[0].children[2];
 assert.equal(openReaderBtn.attrs['aria-label'],'Open sender Reader');
 openReaderBtn.onclick();
 assert.deepStrictEqual(visited,['OrchidAgent@demo-host']);
 await open();
 deck.querySelector('.sticker-field').children[1].onclick();
 await new Promise(r=>setTimeout(r,20));
 assert.equal(posted[0][0],'/view/peer-relay/demo-host/view/stickers/reply');
 assert.equal(posted[0][1].text,'Reply with /Users/demo-user');
 assert.equal(posted[0][1].key,key);

 // 7. Dismiss second sticker in Demo ON -> no text field, real key & target!
 const dismissBtn=deck.querySelector('.sticker-card').children[0].children[3];
 assert.equal(dismissBtn.attrs['aria-label'],'Dismiss without replying');
 dismissBtn.onclick();
 await new Promise(r=>setTimeout(r,20));
 assert.equal(posted[1][0],'/view/peer-relay/demo-host/view/stickers/dismiss');
 assert.equal(posted[1][1].key,key2);
 assert.equal('text' in posted[1][1],false);

 // 8. Anonymous !r.name row stays masked with password input.
 plainRow.name='';plainRow.revision=4;activeRows=[plainRow];
 observe({origin_instance:origin,revision:4,count:1,items:[{key,revision:4,created:102,name:'',question:'Hidden',origin_instance:origin}]},'demo-host');
 await new Promise(r=>setTimeout(r,20));
 await open();
 const anon=deck.querySelector('.sticker-card');
 assert.equal(anon.querySelector('.sticker-face'),null);
 assert.equal(anon.querySelector('.sticker-field').children[0].type,'password');
})().catch(e=>{console.error(e);process.exit(1);});
""",str(script)],check=True)
    # 9. Initial #stickers open while GET is pending -> ON+ready commits before response ->
    #    held masked response resolves -> 1 extra headered re-fetch recovers partial mask + Reader button.
    subprocess.run(['node','-e',"""
const assert=require('assert'),fs=require('fs');
class El{
 constructor(tag){
  this.tagName=tag.toUpperCase();this.children=[];this.attrs={};this.className='';
  this.classList={add:()=>{}};this.hidden=false;this.open=false;this.disabled=false;this.value='';this._text='';this.dataset={};this.parentNode=null;
 }
 set textContent(v){this._text=String(v);this.children=[];}
 get textContent(){return this.children.length?this.children.map(c=>c.nodeType===3?c.data:c.textContent).join(''):this._text;}
 setAttribute(k,v){this.attrs[k]=String(v);}
 append(...nodes){for(const n of nodes){const item=typeof n==='string'?{nodeType:3,data:n,parentNode:this}:n;item.parentNode=this;this.children.push(item);}}
 replaceChildren(...nodes){this.children=[];this.append(...nodes);}
 querySelector(sel){
  const cls=sel.startsWith('.')?sel.slice(1):null;
  for(const c of this.children){if(c.nodeType===3)continue;if(cls&&(c.className||'').split(/\\s+/).includes(cls))return c;const f=c.querySelector?.(sel);if(f)return f;}
  return null;
 }
 addEventListener(){}
 showModal(){this.open=true;}
 close(){this.open=false;}
}
const html=new El('html'),body=new El('body'),reader=new El('dialog'),observers=[];
html.dataset.demoSync='pending';
global.NodeFilter={SHOW_TEXT:4};
global.AbortSignal={timeout:()=>undefined};
global.document={documentElement:html,body,createElement:t=>new El(t),createElementNS:(_ns,t)=>new El(t),getElementById:id=>id==='terminal-sheet'?reader:null};
global.location={pathname:'/',hash:'#stickers'};
global.history={state:null,replaceState(){}};
const maskText=s=>String(s).replace(/demo-user/g,'*********').replace(/Orchid/g,'******');
const maskNode=el=>{for(const c of el.children||[]){if(c.nodeType===3)c.data=maskText(c.data);else maskNode(c);}if(el.children.length===0&&el._text)el._text=maskText(el._text);};
global.window={
 addEventListener(){},
 AGENTSTACK_DEMO:{portraitURL:n=>'/view/portrait?name='+encodeURIComponent(n)},
 OrreryMobileTerminal:{available:()=>true,canLeave:()=>true,current:()=>'',open(){}},
};
global.MutationObserver=class{
 constructor(fn){this.fn=fn;this.target=null;this.opts=null;observers.push(this);}
 observe(target,opts){this.target=target;this.opts=opts||{};}
};
function triggerAttr(target,attr){
 for(const o of observers){
  if(o.target!==target||!o.opts.attributes)continue;
  if(Array.isArray(o.opts.attributeFilter)&&!o.opts.attributeFilter.includes(attr))continue;
  o.fn([{type:'attributes',target,attributeName:attr}]);
 }
}
const origin='a'.repeat(32),key='b'.repeat(32);
const row={key,revision:2,created:100,name:'OrchidAgent',question:'Check /Users/demo-user/notes?',detail:'Orchid detail.',color:'gold',origin_instance:origin};
let releaseFirst=null;
const fetches=[];
global.fetch=(url,init={})=>{
 const hdr=(init.headers||{})['X-ORRERY-Mobile-Demo-Mask']||null;
 fetches.push(hdr);
 if(fetches.length===1){
  return new Promise(resolve=>{releaseFirst=()=>resolve({ok:true,status:200,json:async()=>({origin_instance:origin,revision:2,count:1,items:[{...row,name:'',question:'••••',detail:'••••'}],before:null,writable:true})});});
 }
 const items=[hdr==='1'?row:{...row,name:'',question:'••••',detail:'••••'}];
 return Promise.resolve({ok:true,status:200,json:async()=>({origin_instance:origin,revision:2,count:1,items,before:null,writable:true})});
};
eval(fs.readFileSync(process.argv[1],'utf8').replace('={observe,peers};','={observe,peers,deck};'));
(async()=>{
 const {deck}=window.OrreryStickers;
 assert.equal(fetches.length,1);
 assert.equal(fetches[0],null);
 window.OrreryDemo={on:true,mask:maskText,maskContent:maskNode};
 html.dataset.demo='on';
 html.dataset.demoSync='ready';
 triggerAttr(html,'data-demo-sync');
 releaseFirst();
 await new Promise(r=>setTimeout(r,30));
 assert.deepStrictEqual(fetches,[null,'1']);
 const card=deck.querySelector('.sticker-card');
 assert.equal(card.querySelector('.sticker-grow').textContent,'******Agent · Local01/01 09:01');
 assert.equal(card.children[1].textContent,'Check /Users/*********/notes?');
 assert.equal(card.children[0].children[2].attrs['aria-label'],'Open sender Reader');
 html.dataset.demoSync='ready';
 triggerAttr(html,'data-demo-sync');
 await new Promise(r=>setTimeout(r,20));
 assert.deepStrictEqual(fetches,[null,'1']);
})().catch(e=>{console.error(e);process.exit(1);});
""",str(script)],check=True)
