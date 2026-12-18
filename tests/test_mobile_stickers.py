"""No installed runtime, device, or external delivery required."""
import asyncio
import http.client
import json
import sqlite3
import uuid
from types import SimpleNamespace

import pytest

from dashboard import mobile_relay as relay, mobile_stickers as notes, server
from agentstack_mail import app, config, db, peer_stickers, peer_mail
from test_mobile_relay import Store, serving
from test_mobile_push import env


def operation(item):
    return dict(key=item['key'], revision=item['revision'], operation_id=str(uuid.uuid4()))


@pytest.mark.asyncio
async def test_real_mail(tmp_path, monkeypatch):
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
                assert await asyncio.to_thread(reply) == 200
                assert await asyncio.to_thread(reply) == 200
                assert notes.resolve(server._db,'dismiss',operation(item),None) == 409
                assert page()['count'] == 0
                with server._db() as conn:
                    assert conn.execute('SELECT question,detail FROM sticker_requests WHERE handle=?',
                                        (item['key'],)).fetchone() == (None,None)
                    assert conn.execute('SELECT body_md FROM messages WHERE sender_id=?',(row['id'],)).fetchall() == [('確認済み',)]
            await call('send_sticker', **dict(args, request_id='race'))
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
def test_phone_boundary(enabled):
    cfg=relay.Config('owner@example.test','https://phone.example.ts.net',input_enabled=enabled,phone_policy_reviewed=True)
    srv=relay.make_server(cfg,store=Store(),test_port=0,demo_client=SimpleNamespace(status=lambda:{'on':True}))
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
            body=json.dumps(dict(operation(dict(key='a'*32,revision=1)),text='実値')) if suffix else None
            client.request('POST' if suffix else 'GET','/view/stickers'+suffix,body,headers)
            result=client.getresponse()
            assert result.getheader('Cache-Control')=='no-store'
            assert b'Private' not in result.read()
            client.close()
            return result.status
        assert request()==200
        assert request('/reply',Origin='https://wrong.test')==403
        assert request('/reply',Host='wrong.test')==403
        assert request('/reply',**{'Tailscale-User-Login':'wrong'})==403
        assert request('/reply')==(200 if enabled else 403)
        if enabled:
            assert calls[-1][1]['text']=='実値'


def test_push(env):
    page=dict(status=200, revision=1,items=[])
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
            value=dict(sender='Example',id=1,request=str(i),question='Question',detail=None,file='excluded')
            assert peer_stickers._record_request(path,actor,value)=='created'
        first=notes.page(conn)
        conn.commit()
        second=notes.page(conn,before=first['before'])
        conn.commit()
        assert (len(first['items']),len(second['items']),second['before'])==(50,2,None)
        assert len({r['key'] for r in first['items']+second['items']})==52
        request=operation(first['items'][0])
        def dismiss(project, name, request_id, resolution):
            conn.execute("UPDATE sticker_requests SET state='dismissed',operation_id=?,revision=53 WHERE handle=?",
                         (uuid.UUID(resolution['operation_id']).hex,resolution['key']))
            return True
        assert notes.resolve(server._db,'dismiss',request,dismiss)==200
        assert notes.resolve(server._db,'dismiss',request,None)==200
        assert notes.resolve(server._db,'dismiss',dict(request,operation_id=str(uuid.uuid4())),None)==409
        assert notes.page(conn)['revision']==53
        conn.commit()
        conn.execute('UPDATE agents SET credential_generation=2')
        assert notes.resolve(server._db,'dismiss',operation(second['items'][0]),None)==409
        assert notes.page(conn)['count']==0


def test_push_recheck(env):
    page=dict(status=200, revision=1, items=[])
    env.service.sticker_summary=lambda:page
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
    arrive(4)
    assert len(env.state['calls'])==1 and len(reads)==2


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


def test_pinned_peer_sticker_transport(tmp_path,monkeypatch):
    from test_peer_relay_bridge import _make_bridge_stack, _teardown_bridge_stack, _http_req
    stack = _make_bridge_stack(tmp_path,monkeypatch)
    try:
        port = stack['dash_httpd'].server_port
        assert _http_req(port,'GET','/api/peer-relay/node-b/view/stickers')[0]==403
        upstream=relay.Upstream(port)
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
        client=relay.Upstream(port)
        assert client('agents')=={'agents':[]}
        assert client.sticker_summary==dict(status=200,revision=0,count=0,items=[],before=None)
        assert client.stickers('list')==client.sticker_summary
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
