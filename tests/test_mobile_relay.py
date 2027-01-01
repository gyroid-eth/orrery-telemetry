"""Real HTTP on ephemeral loopback fixtures; no Tailscale or production service."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import socket
import threading
import time

import pytest

from dashboard import mobile_relay as relay


@contextmanager
def serving(server):
    worker=threading.Thread(target=server.serve_forever,kwargs={'poll_interval': 0.02},daemon=True)
    worker.start()
    try:yield server.server_address[1]
    finally:
        server.shutdown();server.server_close();worker.join(3)
        assert not worker.is_alive()


class Store:
    def __init__(self):self.calls=[]
    def snapshot(self,window):
        self.calls.append(window)
        return {'schema':1,'sources':{'agents':{'status':'available'}},'agents':[]}


@pytest.mark.parametrize('case',['valid','origin_missing','origin_other','owner_other','host_other',
    'duplicate_json','owner_payload','method_override','content_encoding','length_non_ascii','oversize','unknown_route'])
def test_input_post_requires_owner_fixed_origin_policy_and_finite_json(case):
    calls=[]
    class Input:
        def call(self,operation,payload=None):
            calls.append((operation,payload));return {'state':'available'}
    config=relay.Config('owner@example.test','https://viewer.example.ts.net:9443',
                        input_enabled=True,phone_policy_reviewed=True)
    server=relay.make_server(config,store=Store(),input_client=Input(),test_port=0)
    with serving(server) as port:
        headers={'Host':'viewer.example.ts.net:9443','Tailscale-User-Login':'owner@example.test',
                 'Origin':'https://viewer.example.ts.net:9443','Content-Type':'application/json'}
        value={'name':'FixtureCurie','epoch':'a'*32}
        if case=='origin_missing': del headers['Origin']
        elif case=='origin_other': headers['Origin']='https://other.example.ts.net:9443'
        elif case=='owner_other': headers['Tailscale-User-Login']='other@example.test'
        elif case=='host_other': headers['Host']='other.example.ts.net:9443'
        elif case=='owner_payload': value['owner']='other@example.test'
        elif case=='method_override': headers['X-HTTP-Method-Override']='GET'
        elif case=='content_encoding': headers['Content-Encoding']='gzip'
        elif case=='length_non_ascii': headers['Content-Length']='²'
        body=json.dumps(value).encode()
        if case=='duplicate_json': body=b'{"name":"a","name":"b","epoch":"' + b'a'*32+b'"}'
        elif case=='oversize': body=b'x'*16385
        path='/view/terminal/targets' if case!='unknown_route' else '/view/terminal/proxy'
        con=http.client.HTTPConnection('127.0.0.1',port,timeout=3)
        try:
            con.request('POST',path,body=body,headers=headers)
            response=con.getresponse(); response.read()
            assert response.status==(200 if case=='valid' else 405 if case=='unknown_route' else 400 if case in {'duplicate_json','owner_payload'} else 403)
            assert response.getheader('Cache-Control')=='no-store'
        finally: con.close()
        assert len(calls)==(1 if case=='valid' else 0)


def test_input_policy_is_an_explicit_gate_and_normal_reader_stays_read_only():
    with pytest.raises(ValueError):
        relay.Config('owner@example.test','https://viewer.example.ts.net',input_enabled=True)
    assert relay.Config('owner@example.test','https://viewer.example.ts.net').input_enabled is False


@pytest.mark.parametrize('supports_steer', [False, True])
def test_input_steer_negotiation_and_refusal_preserve_the_intent(supports_steer):
    from dashboard.mobile_input import CONTRACT, STEER_HEADER, InputClient

    calls = []
    epoch, choice, revision, intent, confirmation = 'a'*32, 'b'*64, 'c'*64, 'd'*64, 'e'*64
    target = dict(name='FixtureCurie', pane_label='Main', choice=choice, revision=revision)

    class Adapter(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            operation = self.path.rsplit('/', 1)[-1]
            opted_in = self.headers.get_all(STEER_HEADER, []) in (['1'], ['2'])
            calls.append((operation, opted_in, payload))
            value = dict(contract=CONTRACT, epoch=epoch)
            if operation == 'capability':
                value.update(api=31, supported='legacy-managed-pane', enabled=True, ack='tmux-command-accepted')
                if opted_in and supports_steer:
                    value['steer'] = True
            elif operation == 'queue':
                assert self.headers.get_all(STEER_HEADER) == ['2']
                value.update(state='accepted', queueId='4' * 32)
            else:
                value.update(target=target, intent=intent, state='refused')
                if opted_in and supports_steer:
                    value['mode'] = 'steer'
                if operation == 'prepare':
                    value.update(state='prepared', expires_in=30, confirmation=confirmation, text=payload['text'])
            body = json.dumps(value).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with serving(ThreadingHTTPServer(('127.0.0.1', 0), Adapter)) as adapter:
        config = relay.Config('owner@example.test', 'https://viewer.example.ts.net:9443',
                              input_enabled=True, phone_policy_reviewed=True)
        client = InputClient(adapter, config.owner_login)
        server = relay.make_server(config, store=Store(), input_client=client, test_port=0)
        with serving(server) as port:
            base = {'Host': 'viewer.example.ts.net:9443', 'Tailscale-User-Login': 'owner@example.test',
                    'Origin': 'https://viewer.example.ts.net:9443', 'Content-Type': 'application/json'}

            def interact(operation='', value=None, *, steer=True):
                headers = {**base, **({STEER_HEADER: '2' if steer == 2 else '1'} if steer else {})}
                connection = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
                try:
                    path = '/view/terminal' + ('/' + operation if operation else '')
                    connection.request('POST' if operation else 'GET', path,
                                       body=json.dumps(value) if operation else None, headers=headers)
                    response = connection.getresponse()
                    return response.status, json.loads(response.read())
                finally:
                    connection.close()

            assert 'steer' not in interact(steer=False)[1]
            assert interact()[1].get('steer', False) is supports_steer
            prepare = dict(epoch=epoch, choice=choice, revision=revision, text='Review timeout', mode='steer')
            assert interact('prepare', prepare, steer=False)[0] == 400
            for text in ('/status', '!pwd', '$skill', '> quote', 'two\nlines', ' padded', 'a\u202eb'):
                assert interact('prepare', dict(prepare, text=text))[0] == 400
            assert interact('preview', dict(epoch=epoch, choice=choice))[0] == 400
            assert [operation for operation, _, _ in calls] == ['capability', 'capability']
            status, body = interact('prepare', prepare)
            if not supports_steer:
                assert status == 503
            else:
                assert status == 200 and body['mode'] == 'steer'
                for operation in ('commit', 'status', 'cancel'):
                    request_body = dict(epoch=epoch, intent=intent)
                    if operation == 'commit':
                        request_body['confirmation'] = confirmation
                    assert interact(operation, request_body) == (200, dict(contract=CONTRACT, epoch=epoch,
                        target=target, intent=intent, state='refused', mode='steer'))
                assert [operation for operation, _, _ in calls[2:]] == ['prepare', 'commit', 'status', 'cancel']
            assert not calls[0][1] and all(opted_in for _, opted_in, _ in calls[1:])
            assert calls[2][2]['mode'] == 'steer'
            wire = 'Notes\n\n  資料 @file '
            assert interact('prepare', dict(prepare, text=wire), steer=2)[0] == (200 if supports_steer else 503)
            assert calls[-1][2]['text'] == wire
            queue = dict(epoch=epoch, choice=choice, revision=revision, text=wire, action='queue')
            assert interact('queue', queue, steer=2)[1]['queueId'] == '4'*32
            for action in ('queue-status', 'promote'):
                request = dict(queue, action=action)
                assert interact('queue', request, steer=2)[0] == 400
                assert interact('queue', dict(request, queueId='5'*32), steer=2)[0] == 503
                assert interact('queue', dict(request, queueId='4'*32), steer=2)[0] == 200
            for invalid in ('a\rb', 'x'*4097, 'a\x1bb'):
                assert interact('prepare', dict(prepare, text=invalid), steer=2)[0] == 400


@pytest.fixture
def reader():
    config=relay.Config('owner@example.test','https://viewer.example.ts.net:9443')
    store=Store();server=relay.make_server(config,store=store,test_port=0)
    with serving(server) as port:yield port,store


def request(port,path='/view/snapshot',method='GET',headers=None,*,timeout=3):
    con=http.client.HTTPConnection('127.0.0.1',port,timeout=timeout)
    try:
        con.request(method,path,headers=headers if headers is not None else {
            'Host':'viewer.example.ts.net:9443','Tailscale-User-Login':'owner@example.test'})
        response=con.getresponse();return response.status,dict(response.getheaders()),response.read()
    finally:con.close()


def test_reader_listen_backlog_has_room_for_parallel_assets():
    config = relay.Config('owner@example.test', 'https://viewer.example.ts.net:9443')
    with relay.make_server(config, store=Store(), test_port=0) as server:
        assert server.request_queue_size >= 64


def test_reader_serves_24_parallel_asset_requests():
    config = relay.Config('owner@example.test', 'https://viewer.example.ts.net:9443')
    headers = {'Host': 'viewer.example.ts.net:9443', 'Tailscale-User-Login': 'owner@example.test'}
    with relay.make_server(config, store=Store(), test_port=0) as server, ExitStack() as clients:
        connections = [
            clients.enter_context(closing(http.client.HTTPConnection(*server.server_address, timeout=5)))
            for _ in range(24)
        ]
        # Queue the full burst before accepting any connections.
        with ThreadPoolExecutor(max_workers=len(connections)) as workers:
            sends = [
                workers.submit(connection.request, 'GET', '/mobile.js', headers=headers)
                for connection in connections
            ]
            for send in sends:
                send.result()

        server.timeout = 5
        for _ in connections:
            server.handle_request()
        for connection in connections:
            with connection.getresponse() as response:
                assert response.status == 200
                assert response.read()


def test_usage_projects_only_public_readings_through_the_owner_route():
    now = int(time.time())
    private = 'account@example.test'
    calls = []

    def window(bucket_id, seconds, percent, **extra):
        return dict(id=bucket_id, label=private, window_seconds=seconds,
                    remaining_percent=percent, **extra)

    upstream = {'providers': [
        dict(provider='claude', status='ok', observed_at=now - 20, account=private, buckets=[
            window('five_hour', 18000, 64, resets_at=now + 300),
            window('seven_day', 604800, 83),
            window(private, 604800, 4),
        ]),
        dict(provider='codex', status='stale', observed_at=now - 380, reason=private, buckets=[
            window(private, 18000, 18, resets_at=now - 5),
            window(private, 604800, 5, value_status='unknown'),
        ]),
        dict(provider='antigravity', status='unavailable', reason=private),
        dict(provider='dsh', status='ok', observed_at=now - 25,
             token=private, balance=dict(currency='USD', is_available=True,
                                         total_balance='8.40', account=private)),
        dict(provider='opencode-go', status='ok', observed_at=now - 25, buckets=[
            window('rolling', 18000, 70), window('weekly', 604800, 50),
            window('monthly', None, 25),
        ]),
        dict(provider=private, status='ok'),
    ]}

    class Quotas(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            calls.append((self.path, self.headers.get('Tailscale-User-Login')))
            response = json.dumps(upstream).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(response)))
            self.end_headers()
            self.wfile.write(response)

    with serving(ThreadingHTTPServer(('127.0.0.1', 0), Quotas)) as upstream_port:
        config = relay.Config('owner@example.test', 'https://viewer.example.ts.net:9443',
                              upstream_port=upstream_port)
        with serving(relay.make_server(config, store=Store(), test_port=0)) as port:
            assert request(port, '/view/quotas', headers={'Host': 'viewer.example.ts.net:9443'})[0] == 403
            assert request(port, '/view/quotas?provider=claude')[0] == 400
            assert request(port, '/view/quotas', method='POST')[0] == 405
            assert request(port, '/view/quotas', method='HEAD')[0::2] == (200, b'')
            assert calls == []

            status, headers, body = request(port, '/view/quotas')
            assert status == 200 and headers['Cache-Control'] == 'no-store'
            assert private.encode() not in body
            payload = json.loads(body)
            assert payload['fresh_seconds'] == 300
            claude, codex, antigravity, go, dsh = payload['providers']
            assert claude['windows'] == [
                dict(window_seconds=18000, status='available', observed_at=now - 20,
                     resets_at=now + 300, remaining_percent=64),
                dict(window_seconds=604800, status='available', observed_at=now - 20,
                     resets_at=None, remaining_percent=83),
            ]
            assert codex['status'] == codex['windows'][0]['status'] == 'stale'
            assert codex['windows'][0]['observed_at'] == now - 380
            assert codex['windows'][1]['remaining_percent'] is None
            assert antigravity == dict(provider='antigravity', windows=[], status='unavailable')
            assert dsh == dict(provider='dsh', status='available', windows=[],
                               balance_usd='8.40', balance_available=True, observed_at=now - 25)
            assert go['provider'] == 'opencode-go' and go['status'] == 'available'
            assert [(w['window_seconds'], w['remaining_percent']) for w in go['windows']] == [
                (18000, 70), (604800, 50), (None, 25),
            ]
            assert calls == [('/api/quotas', None)]

            upstream['providers'][3]['balance'].update(total_balance='-0.021', is_available=False)
            balance = next(provider for provider in json.loads(request(port, '/view/quotas')[2])['providers']
                           if provider['provider'] == 'dsh')
            assert balance['balance_usd'] == '-0.03' and balance['balance_available'] is False

            upstream.clear()
            status, _, body = request(port, '/view/quotas')
            assert status == 503 and json.loads(body) == {'error': 'usage_unavailable'}


def test_peer_snapshot_relays_authenticated_loopback_get():
    payload = {'configured': True, 'version': 1, 'synthetic': False, 'machines': [],
               'agents': [{'name': 'RemoteFixture', 'isLocal': False}], 'messages': []}
    calls = []

    class Backend(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            calls.append((self.path, self.headers.get('Tailscale-User-Login')))
            self.send_response(200 if len(calls) == 1 else 503)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode())

    with serving(ThreadingHTTPServer(('127.0.0.1', 0), Backend)) as upstream_port:
        config = relay.Config('owner@example.test', 'https://viewer.example.ts.net:9443',
                              upstream_port=upstream_port)
        with serving(relay.make_server(config, store=Store(), test_port=0)) as port:
            path = '/view/peer-snapshot'
            assert request(port, path, headers={'Host': 'viewer.example.ts.net:9443'})[0] == 403
            for query in ('?', '?window=day', '?window=%64ay'):
                status, _, body = request(port, path + query)
                assert status == 400 and json.loads(body) == {'error': 'invalid_peer_snapshot_query'}
            assert request(port, path, method='HEAD')[0::2] == (200, b'')
            assert not calls

            status, headers, body = request(port, path)
            assert status == 200 and headers['Cache-Control'] == 'no-store'
            assert json.loads(body) == payload
            assert calls == [('/api/peer-snapshot', None)]
            status, _, body = request(port, path)
            assert status == 503 and json.loads(body) == {'error': 'peer_snapshot_unavailable'}


def test_owner_and_outer_authority_accept_originless_get_and_assets(reader):
    port,store=reader
    status,headers,_=request(port)
    assert status==200 and store.calls==['day']
    assert headers['Cache-Control']=='no-store'
    assert "connect-src 'self'" in headers['Content-Security-Policy']
    directives = dict(part.strip().split(' ', 1) for part in headers['Content-Security-Policy'].split(';') if part.strip())
    assert set(directives['img-src'].split()) == {"'self'", 'data:', 'blob:'}
    assert directives['script-src'] == directives['connect-src'] == "'self'"
    status,_,body=request(port,'/network_node.js')
    assert status==200 and b'OrreryNetworkNode' in body
    status,_,body=request(port,'/local_model_makers.js')
    assert status==200 and b'Thinking Machines Lab' in body and b'"Meta"' in body and b'"Mistral"' in body
    for maker in ('thinking-machines','meta','mistral'):
        status,headers,body=request(port,f'/assets/{maker}.svg')
        assert status==200 and headers['Content-Type']=='image/svg+xml' and b'<svg ' in body
    status,_,css=request(port,'/network.css')
    assert status==200 and b'--serif:' in css and b'--ln-local:' in css
    for font in ('fraunces-normal','fraunces-italic','ibm-plex-mono-400','ibm-plex-mono-500','ibm-plex-mono-600',
                 'ibm-plex-sans','ibm-plex-sans-jp-400'):
        status,headers,body=request(port,'/fonts/'+font+'.woff2')
        assert status==200 and headers['Content-Type']=='font/woff2' and body[:4]==b'wOF2'
        assert request(port,'/fonts/'+font+'.woff2',headers={'Host':'viewer.example.ts.net:9443'})[0]==403
    assert request(port,'/network_node.js',method='HEAD')[0]==200


def test_only_admitted_reader_pane_can_be_framed_by_the_shell(reader):
    port,_=reader
    status,headers,shell=request(port,'/')
    assert status==200 and headers['Content-Security-Policy']==relay.SHELL_CSP
    assert headers['X-Frame-Options']=='DENY'
    status,headers,pane=request(port,'/reader-pane')
    assert status==200 and pane==shell
    assert headers['Content-Security-Policy']==relay.PANE_CSP and headers['X-Frame-Options']=='SAMEORIGIN'
    assert request(port,'/reader-pane?agent=Alpha')[0]==404
    assert request(port,'/reader-pane',headers={'Host':'viewer.example.ts.net:9443'})[0]==403
    assert request(port,'/reader-pane',headers={'Host':'viewer.example.ts.net:9443',
        'Tailscale-User-Login':'owner@example.test','Sec-Fetch-Site':'cross-site'})[0]==403


def test_mobile_default_is_one_day_and_fine_window_is_allowlisted(reader):
    port,store=reader
    assert request(port)[0]==200 and store.calls==['day']
    assert request(port,'/view/snapshot?window=m120')[0]==200
    assert store.calls[-1]=='m120'
    for window in ('m31','m00015','m43215'):
        assert request(port,'/view/snapshot?window='+window)[0]==400


def test_every_fixed_logo_is_authenticated_svg_and_matches_canonical_bytes(reader):
    from pathlib import Path
    port,store=reader;root=Path(__file__).resolve().parents[1]
    for logo in ('orbit','anthropic','openai','google','deepseek','qwen','glm','thinking-machines','meta','mistral'):
        path='/assets/'+logo+'.svg'
        source=(root/'integrations/dsh/assets/deepseek.svg' if logo=='deepseek'
                else root/'dashboard/assets'/(logo+'.svg'))
        status,headers,body=request(port,path)
        assert status==200,logo
        assert headers['Content-Type']=='image/svg+xml' and body and body==source.read_bytes(),logo
        assert request(port,path,headers={'Host':'viewer.example.ts.net:9443'})[0]==403
    assert store.calls==[]


@pytest.mark.parametrize('headers',[
    {'Host':'viewer.example.ts.net:9443'},
    {'Host':'viewer.example.ts.net:9443','Tailscale-User-Login':'other@example.test'},
    {'Host':'127.0.0.1:8781','Tailscale-User-Login':'owner@example.test'},
    {'Host':'attacker.test','Tailscale-User-Login':'owner@example.test'},
    {'Host':'viewer.example.ts.net','Tailscale-User-Login':'owner@example.test'},
    {'Host':'viewer.example.ts.net:9443','Tailscale-User-Login':'owner@example.test','Origin':'https://other.example.ts.net:9443'},
    {'Host':'viewer.example.ts.net:9443','Tailscale-User-Login':'owner@example.test','Origin':'null'},
    {'Host':'viewer.example.ts.net:9443','Tailscale-User-Login':'owner@example.test','Sec-Fetch-Site':'cross-site'},
    {'Host':'viewer.example.ts.net:9443','Tailscale-User-Login':'owner@example.test','X-HTTP-Method-Override':'POST'},
    {'Host':'viewer.example.ts.net:9443','Tailscale-User-Login':'owner@example.test','Upgrade':'websocket'},
])
def test_auth_and_cross_origin_refusals_do_not_observe_upstream(reader,headers):
    port,store=reader
    assert request(port,headers=headers)[0]==403
    assert store.calls==[]


@pytest.mark.parametrize('field',['Host','Origin','Tailscale-User-Login'])
def test_duplicate_headers_fail_closed(reader,field):
    port,store=reader
    lines=['GET /view/snapshot HTTP/1.1','Host: viewer.example.ts.net:9443',
           'Tailscale-User-Login: owner@example.test','Origin: https://viewer.example.ts.net:9443',
           field+': '+{'Host':'viewer.example.ts.net:9443','Origin':'https://viewer.example.ts.net:9443','Tailscale-User-Login':'owner@example.test'}[field],
           'Connection: close','','']
    with socket.create_connection(('127.0.0.1',port),timeout=3) as sock:
        sock.sendall('\r\n'.join(lines).encode());answer=sock.recv(1024)
    assert b' 403 ' in answer and store.calls==[]


@pytest.mark.parametrize('path,status',[
    ('/api/agents',404),('/api/annotations',404),('/api/quotas',404),('/api/ptty?session=Any',404),
    ('/view/snapshot?window=unknown',400),('/view/snapshot?window=all&window=day',400),
    ('/view/snapshot?url=http://elsewhere/',400),('/../index.html',404),
    ('/fonts/../index.html',404),('/%2e%2e/index.html',403),
    ('http://elsewhere.test/view/snapshot',403),('//elsewhere.test/',403),
    ('/network_node.js?any=value',404),
    # API30 admits the fixed detail route, but never an unissued event.
    ('/view/message?event='+'a'*32,410),('/view/mail',400),('/api/mobile-cache-page',404),
])
def test_fixed_routes_and_query(reader,path,status):
    port,store=reader
    assert request(port,path)[0]==status and store.calls==[]


@pytest.mark.parametrize('method',['POST','PUT','PATCH','DELETE','OPTIONS','TRACE','CONNECT'])
def test_no_operation_method(reader,method):
    port,store=reader
    assert request(port,method=method)[0]==405 and store.calls==[]


def test_default_off_and_missing_enabled_config_never_listen(monkeypatch):
    monkeypatch.setattr(relay,'make_server',lambda *a,**k:pytest.fail('must not listen'))
    assert relay.main([])==0
    with pytest.raises(SystemExit):relay.main(['--enable'])
    assert relay.main(['--check','--owner-login','owner@example.test','--public-origin','https://viewer.example.ts.net:9443'])==0
    with pytest.raises(ValueError):relay.Config('owner@example.test','http://viewer.example.ts.net')
    with pytest.raises(ValueError):relay.Config('owner@example.test','https://untrusted.test')


def test_single_message_and_page_dispatch_only_after_owner_admission():
    calls=[]
    class Content:
        def message(self,window,event):
            calls.append((window,event))
            return {'status':'available','subject':'SYNTHETIC-SUBJECT','body':'<img src="https://example.invalid/no">'}
        def page(self,window,cursor,*,include_shadow=False):
            calls.append(('page',window,cursor));return {'status':'available','events':[],'next_cursor':None}
        def close(self):pass
    server=relay.make_server(relay.Config('owner@example.test','https://viewer.example.ts.net:9443'),store=Store(),test_port=0)
    server.mobile_mail=Content()
    with serving(server) as port:
        target='/view/message?window=day&event='+'a'*32
        assert request(port,target,headers={'Host':'viewer.example.ts.net:9443'})[0]==403
        assert calls==[]
        status,headers,body=request(port,target)
        assert status==200 and json.loads(body)['subject']=='SYNTHETIC-SUBJECT'
        assert headers['Cache-Control']=='no-store' and calls==[('day','a'*32)]
        assert request(port,target,method='HEAD')[0]==200 and len(calls)==1
        assert request(port,target+'&url=elsewhere')[0]==400 and len(calls)==1
        assert request(port,'/view/mail?window=day&cursor='+'b'*32)[0]==200
        assert request(port,'/api/mobile-cache-page')[0]==404


def test_content_worker_cannot_start_before_valid_owner_snapshot():
    class Content:
        def __init__(self):self.calls=[]
        def observe(self,p):self.calls.append('observe')
        def start_warm(self):self.calls.append('warm')
        def progress(self):return {'status':'idle','messages':0}
        def close(self):self.calls.append('close')
        def page(self,*args,**kwargs):pytest.fail('no page before admission')
        def message(self,*args):pytest.fail('no detail before admission')
    class Snapshot(Store):
        def snapshot(self,window):return {'sources':{'mail':{'status':'available'}},'timeline':{}}
    content=Content();server=relay.make_server(relay.Config('owner@example.test','https://viewer.example.ts.net:9443'),store=Snapshot(),mail_store=content,test_port=0)
    with serving(server) as port:
        for path,method,headers in [('/view/snapshot','GET',{'Host':'viewer.example.ts.net:9443'}),
                                    ('/view/snapshot','HEAD',None),('/mobile.js','GET',None),
                                    ('/view/snapshot?bad=1','GET',None),('/api/mobile-cache-page','GET',None)]:
            request(port,path,method,headers);assert content.calls==[]
        assert request(port)[0]==200 and content.calls==['observe','warm']
    assert content.calls[-1]=='close'


def test_pair_name_direction_query_validation_precedes_metadata_reader():
    class Known(Store):
        def known_agent(self,window,n):return n in {'Alpha','Beta'}
    class Content:
        def __init__(self):self.calls=[]
        def page(self,window,cursor,**kwargs):
            self.calls.append((window,cursor,kwargs));return {'events':[]}
        def close(self):pass
    content=Content();server=relay.make_server(relay.Config('owner@example.test','https://viewer.example.ts.net:9443'),store=Known(),mail_store=content,test_port=0)
    with serving(server) as port:
        for query,status in [('a=Alpha&b=Beta&direction=both',200),
                             ('a=Alpha&b=Other&direction=both',404),
                             ('a=Alpha&b=Beta',400),('a=Alpha&b=Beta&direction=bcc',400),
                             ('a=Alpha&b=Beta&direction=both&cursor=bad',400),
                             ('a=Alpha&b=Beta&direction=both&a=Beta',400)]:
            assert request(port,'/view/mail?window=day&'+query)[0]==status
        assert content.calls==[('day',None,{'pair':('Alpha','Beta'),'direction':'both'})]


def test_upstream_expiry_remains_explicit_without_reading_error_body():
    class Expired(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):
            self.send_response(410);self.send_header('Content-Length','0');self.end_headers()
    backend=ThreadingHTTPServer(('127.0.0.1',0),Expired)
    with serving(backend) as port:
        source=relay.Upstream(port)
        with pytest.raises(LookupError):source.mail_page('day','a'*32)
        with pytest.raises(LookupError):source.message('day','a'*32,'content')
        # Portrait failures keep their existing unavailable-image behavior.
        with pytest.raises(ValueError):source.portrait('Alpha')


def test_upstream_redirect_wrong_type_size_and_headers(monkeypatch):
    seen=[];mode=['ok']
    class Fixture(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path,dict(self.headers)))
            if mode[0]=='redirect':
                self.send_response(302);self.send_header('Location','http://127.0.0.1:1/private');self.end_headers();return
            self.send_response(200)
            self.send_header('Content-Type','text/html' if mode[0]=='mime' else 'application/json')
            if mode[0]=='large':self.send_header('Content-Length',str(relay.MAX_UPSTREAM_BYTES+1))
            self.end_headers()
            if mode[0]!='large':self.wfile.write(b'{"agents":[]}')
        def log_message(self,*a):pass
    with serving(ThreadingHTTPServer(('127.0.0.1',0),Fixture)) as port:
        upstream=relay.Upstream(port)
        assert upstream('agents')=={'agents':[]}
        assert seen[0][0]=='/api/agents'
        assert seen[0][1]['X-Orrery-Mobile-Roster']=='1'
        assert seen[0][1]['Host']==f'127.0.0.1:{port}'
        assert 'Origin' not in seen[0][1] and 'Tailscale-User-Login' not in seen[0][1]
        for case in ['redirect','mime','large']:
            mode[0]=case
            with pytest.raises(ValueError):upstream('agents')
        assert len(seen)==4
        with pytest.raises(ValueError):upstream('http://untrusted.test/')


def test_snapshot_upstream_timeouts_by_route(monkeypatch):
    reads = []

    def read(path, mime, limit, *, timeout=None):
        reads.append((path, mime, limit, timeout))
        return b'{}'

    upstream = relay.Upstream(0)
    monkeypatch.setattr(upstream, '_read', read)
    for key in ('agents', 'graph', 'mail:day'):
        assert upstream(key) == {}
    assert relay.UPSTREAM_TIMEOUT == 2
    assert relay.AGENTS_TIMEOUT == 6
    assert reads == [
        ('/api/agents', 'application/json', relay.MAX_UPSTREAM_BYTES, relay.AGENTS_TIMEOUT),
        ('/api/graph?all=1&reader=1', 'application/json', relay.MAX_UPSTREAM_BYTES, None),
        ('/api/mobile-mail?window=day', 'application/json', relay.MAX_UPSTREAM_BYTES, None),
    ]


@contextmanager
def snapshot_reader(read_agents):
    class Backend(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            if self.path == '/api/agents':
                data = read_agents()
                if data is None:
                    return
            elif self.path == '/api/graph?all=1&reader=1':
                data = dict(nodes=[], spawn=[])
            elif self.path == '/api/mobile-mail?window=day':
                data = dict(status='available', window='day', scope='b'*32, next_cursor=None,
                            edges=[], events=[], events_truncated=False, edges_truncated=False,
                            degraded=False)
            else:
                self.send_error(404)
                return
            body = json.dumps(data).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except BrokenPipeError:
                pass

    backend = ThreadingHTTPServer(('127.0.0.1', 0), Backend)
    backend.daemon_threads = False
    with serving(backend) as upstream_port:
        config = relay.Config('owner@example.test', 'https://viewer.example.ts.net:9443',
                              upstream_port=upstream_port)
        server = relay.make_server(config, test_port=0)
        with serving(server) as port:
            yield port, server.mobile_store


def test_relay_without_store_uses_private_bridge_home(tmp_path):
    config = relay.Config('owner@example.test', 'https://viewer.example.ts.net')
    server = relay.make_server(config, test_port=0)
    with server:
        key = server.mobile_upstream.sticker_bridge.path
        assert key.parent == tmp_path / 'stack' / 'runtime' / 'mobile-stickers'
        assert key.is_file()
    assert not key.exists()


def test_slow_agents_read_produces_an_available_snapshot():
    def read_agents():
        time.sleep(relay.UPSTREAM_TIMEOUT + .2)
        return {'agents': [{'name': 'Alpha', 'running': True, 'act_state': 'work',
                            'last_active': time.time()}]}

    with snapshot_reader(read_agents) as (port, _):
        status, _, body = request(port, timeout=8)

    snapshot = json.loads(body)
    assert status == 200
    assert snapshot['sources']['agents']['status'] == 'available'
    assert relay.UPSTREAM_TIMEOUT <= snapshot['sources']['agents']['age_seconds'] < 30
    assert snapshot['agents'][0]['act_state'] == 'work'


def test_hung_agents_read_times_out_and_other_requests_get_the_cached_snapshot():
    started, release = threading.Event(), threading.Event()
    clock = [time.time()]
    block_agents = False

    def read_agents():
        if block_agents:
            started.set()
            release.wait(10)
            return None
        return {'agents': [{'name': 'Alpha', 'last_active': clock[0]}]}

    with snapshot_reader(read_agents) as (port, store):
        store._swr = False  # Exercise the synchronous blocking refresh timeout path.
        store.clock = lambda: clock[0]
        status, _, body = request(port)
        assert status == 200
        first = json.loads(body)
        assert first['sources']['agents']['status'] == 'available'

        block_agents = True
        clock[0] += store.refresh_seconds + 1
        with ThreadPoolExecutor(max_workers=1) as worker:
            began = time.monotonic()
            refreshing = worker.submit(request, port, timeout=8)
            try:
                assert started.wait(3)
                status, _, body = request(port)
                cached = json.loads(body)
                assert status == 200 and cached['refreshing'] is True
                assert cached['agents'] == first['agents']
                assert cached['sources']['agents']['status'] == 'available'
                assert not refreshing.done()

                status, _, body = refreshing.result(timeout=8)
                assert relay.AGENTS_TIMEOUT <= time.monotonic() - began < 8
                assert status == 200
            finally:
                release.set()

        snapshot = json.loads(body)
        assert snapshot['agents'] == first['agents']
        assert snapshot['sources']['agents'] == dict(
            status='stale', observed_at=first['sources']['agents']['observed_at'],
            age_seconds=store.refresh_seconds + 1, error='upstream_unavailable')
        for source in ('graph', 'mail'):
            assert snapshot['sources'][source]['status'] == 'available'
            assert snapshot['sources'][source]['observed_at'] == clock[0]


def test_trickling_upstream_cannot_extend_total_deadline(monkeypatch):
    stop=threading.Event()
    class Trickle(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200);self.send_header('Content-Type','application/json')
            self.send_header('Content-Length','1000');self.end_headers()
            try:
                while not stop.wait(.025):self.wfile.write(b' ');self.wfile.flush()
            except (OSError,ValueError):pass
        def log_message(self,*args):pass
    monkeypatch.setattr(relay,'AGENTS_TIMEOUT',.2)
    server=ThreadingHTTPServer(('127.0.0.1',0),Trickle);server.daemon_threads=True
    try:
        with serving(server) as port:
            start=time.monotonic()
            with pytest.raises((OSError,ValueError)):
                relay.Upstream(port)('agents')
            assert time.monotonic()-start<1
    finally:stop.set()


def test_named_portrait_requires_owner_and_published_period_roster(reader,monkeypatch):
    from test_portraits import _fixture_png
    port,store=reader;calls=[];png=_fixture_png()
    store.known_agent=lambda window,name:window=='day' and name=='FixtureBot'
    def portrait(self,name):calls.append(name);return png
    monkeypatch.setattr(relay.Upstream,'portrait',portrait,raising=False)
    status,headers,body=request(port,'/view/portrait?name=FixtureBot')
    assert status==200 and body==png and headers['Content-Type']=='image/png'
    assert headers['Cache-Control'] == 'private, max-age=3600, stale-while-revalidate=604800'
    status, headers, body = request(port, '/view/portrait?name=FixtureBot', method='HEAD')
    assert status == 200 and headers['Cache-Control'] == 'no-store' and not body
    assert calls == ['FixtureBot']
    for path,status in [('/view/portrait?name=UnknownFixture',404),('/view/portrait?name=../bad',400),
                        ('/view/portrait?name=FixtureBot&window=m31',400),
                        ('/view/portrait?name=FixtureBot&name=Other',400)]:
        code, headers, _ = request(port, path)
        assert code == status and headers['Cache-Control'] == 'no-store'
    code, headers, _ = request(port, '/view/portrait?name=FixtureBot',
                               headers={'Host':'viewer.example.ts.net:9443'})
    assert code == 403 and headers['Cache-Control'] == 'no-store'
    assert calls == ['FixtureBot']

    def unavailable(self, name):
        raise OSError('fixture portrait unavailable')

    monkeypatch.setattr(relay.Upstream, 'portrait', unavailable)
    status, headers, _ = request(port, '/view/portrait?name=FixtureBot')
    assert status == 503 and headers['Cache-Control'] == 'no-store'


def test_only_allowlisted_fixed_portraits_get_private_caching(reader):
    port, _ = reader
    for method in ('GET', 'HEAD'):
        status, headers, body = request(port, '/portraits/Curie.png', method=method)
        assert status == 200 and headers['Content-Type'] == 'image/png'
        assert headers['Cache-Control'] == 'private, max-age=3600, stale-while-revalidate=604800'
        assert body.startswith(b'\x89PNG') if method == 'GET' else not body

    for path, expected in (
        ('/portraits/NotAnAsset.png', 404),
        ('/portraits/Curie.png?v=1', 404),
        ('/icons/orbit-192.png', 200),
        ('/icons/orbit-badge-96.png', 200),
    ):
        status, headers, _ = request(port, path)
        assert status == expected and headers['Cache-Control'] == 'no-store'


def test_named_portrait_accepts_remote_agent_from_latest_peer_snapshot(reader, monkeypatch):
    from test_portraits import _fixture_png

    port, store = reader
    store.known_agent = lambda window, name: False
    agents = [{'name': 'RemoteFixture', 'isLocal': False}, {'name': 'LocalFixture', 'isLocal': True}]
    png = _fixture_png()
    calls = []

    def portrait(self, name):
        calls.append(name)
        return png

    monkeypatch.setattr(relay.Upstream, 'peer_snapshot', lambda self: {'agents': agents})
    monkeypatch.setattr(relay.Upstream, 'portrait', portrait)
    path = '/view/portrait?name=RemoteFixture'
    assert request(port, path)[0] == 404
    assert request(port, '/view/peer-snapshot')[0] == 200
    status, headers, body = request(port, path)
    assert status == 200 and headers['Content-Type'] == 'image/png' and body == png
    for name in ('UnknownFixture', 'LocalFixture'):
        assert request(port, '/view/portrait?name=' + name)[0] == 404
    agents.clear()
    assert request(port, '/view/peer-snapshot')[0] == 200
    assert request(port, path)[0] == 404
    assert calls == ['RemoteFixture']


def test_portrait_upstream_is_fixed_png_bounded_without_redirect_or_identity_headers():
    from test_portraits import _fixture_png
    png=_fixture_png();seen=[];mode=['png']
    class Backend(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):
            seen.append((self.path,dict(self.headers)))
            self.send_response(302 if mode[0]=='redirect' else 200)
            self.send_header('Content-Type','image/svg+xml' if mode[0]=='svg' else 'image/png')
            if mode[0]=='redirect':self.send_header('Location','http://elsewhere.test/')
            if mode[0]=='huge':self.send_header('Content-Length','524289')
            self.end_headers()
            if mode[0]!='huge':self.wfile.write(png if mode[0]!='invalid' else b'not a PNG')
    with serving(ThreadingHTTPServer(('127.0.0.1',0),Backend)) as port:
        upstream=relay.Upstream(port)
        assert upstream.portrait('FixtureBot')==png
        assert seen[0][0]=='/api/mobile-portrait?name=FixtureBot'
        assert seen[0][1]['Host']==f'127.0.0.1:{port}'
        assert 'Tailscale-User-Login' not in seen[0][1] and 'Origin' not in seen[0][1]
        for case in ('redirect','svg','huge','invalid'):
            mode[0]=case
            with pytest.raises(ValueError):upstream.portrait('FixtureBot')
        for name in ('../bad','http://elsewhere/','a%2fb'):
            with pytest.raises(ValueError):upstream.portrait(name)
        assert len(seen)==5


def shortcut_request(port,path='/',method='GET',*,replace=None,omit=(),extra=()):
    """Send the exact request-target and duplicate headers without normalization."""
    fields=[('Host','viewer.example.ts.net:9443'),('Tailscale-User-Login','owner@example.test'),
            ('Sec-Fetch-Site','cross-site'),('Sec-Fetch-Mode','navigate'),('Sec-Fetch-Dest','document')]
    fields=[(key,(replace or {}).get(key,value)) for key,value in fields if key not in omit]
    fields.extend(extra)
    wire='\r\n'.join([f'{method} {path} HTTP/1.1',*[f'{key}: {value}' for key,value in fields],
                       'Connection: close','','']).encode('ascii')
    with socket.create_connection(('127.0.0.1',port),timeout=3) as sock:
        sock.sendall(wire);chunks=[]
        while data:=sock.recv(65536):chunks.append(data)
    headers,body=b''.join(chunks).split(b'\r\n\r\n',1)
    lines=headers.decode('ascii').split('\r\n')
    return int(lines[0].split()[1]),dict(line.split(': ',1) for line in lines[1:]),body


@pytest.fixture
def shortcut_reader(monkeypatch):
    calls=[];store=Store()
    def upstream(*args,**kwargs):
        calls.append('upstream');raise AssertionError('root navigation must not read upstream')
    monkeypatch.setattr(relay.Upstream,'_read',upstream)
    server=relay.make_server(relay.Config('owner@example.test','https://viewer.example.ts.net:9443'),
                             store=store,test_port=0)
    server.mobile_mail.observe=lambda *args:calls.append('observe')
    server.mobile_mail.start_warm=lambda:calls.append('warm')
    with serving(server) as port:yield port,store,calls
    assert store.calls==calls==[]


@pytest.mark.parametrize('method',['GET','HEAD'])
@pytest.mark.parametrize('origin',[None,'https://viewer.example.ts.net:9443'])
def test_shortcut_root_document_navigation_accepts_only_the_authenticated_shell(shortcut_reader,method,origin):
    from pathlib import Path
    port,store,calls=shortcut_reader
    extra=[] if origin is None else [('Origin',origin)]
    status,headers,body=shortcut_request(port,method=method,extra=extra)
    assert status==200
    expected=(Path(relay.__file__).parent/'mobile/index.html').read_text(encoding='utf-8')
    expected=expected.replace('<title>ORRERY</title>','<title>ORRERY · viewer</title>').replace(
        'name="apple-mobile-web-app-title" content="ORRERY"',
        'name="apple-mobile-web-app-title" content="ORRERY · viewer"').encode('utf-8')
    import re
    stripped = re.sub(rb'\?v=[0-9a-f]{12}(?=["\'])', b'', body) if method=='GET' else b''
    stripped = re.sub(rb'<meta name="orrery-ui-version" content="[0-9a-f]{12}">', b'', stripped)
    assert headers['Content-Type']=='text/html; charset=utf-8'
    if method=='GET':
        assert re.search(rb'src="/mobile\.js\?v=[0-9a-f]{12}"', body)
        assert re.search(rb'<meta name="orrery-ui-version" content="[0-9a-f]{12}">', body)
        assert stripped==expected
    else:
        assert body==b''
    assert int(headers['Content-Length'])>=len(expected)
    assert headers['Cache-Control']=='no-store' and headers['Content-Security-Policy']==relay.SHELL_CSP
    assert headers['X-Frame-Options']=='DENY' and store.calls==calls==[]


@pytest.mark.parametrize('path',[
    '/?','/?window=day','/index.html','/./','//','//viewer.example.ts.net/',
    'http://viewer.example.ts.net:9443/','/%2f','/\\','/#fragment',
    '/view/snapshot','/view/message?window=day&event='+'a'*32,
    '/view/mail?window=day','/view/portrait?name=FixtureCurie',
    '/assets/orbit.svg','/network_node.js','/network.css','/mobile.js','/fonts/fraunces-normal.woff2'])
def test_shortcut_navigation_cannot_open_data_assets_or_ambiguous_root(shortcut_reader,path):
    port,store,calls=shortcut_reader
    assert shortcut_request(port,path)[0]==403,path
    assert store.calls==calls==[]


@pytest.mark.parametrize('case',[
    'missing_mode','missing_dest','cors','no_cors','iframe','embed','mode_case','dest_case',
    'unknown_site','site_list','duplicate_site','duplicate_mode','duplicate_dest',
    'missing_owner','owner_other','missing_host','host_other','origin_other','origin_null',
    'duplicate_owner','duplicate_host','duplicate_origin','authority','override','upgrade',
    'body_length','duplicate_length','transfer_encoding'])
def test_shortcut_root_keeps_fetch_metadata_auth_origin_and_framing_guards(shortcut_reader,case):
    port,store,calls=shortcut_reader;replace={};omit=[];extra=[]
    changes={
        'missing_mode':('omit','Sec-Fetch-Mode',None),'missing_dest':('omit','Sec-Fetch-Dest',None),
        'cors':('replace','Sec-Fetch-Mode','cors'),'no_cors':('replace','Sec-Fetch-Mode','no-cors'),
        'iframe':('replace','Sec-Fetch-Dest','iframe'),'embed':('replace','Sec-Fetch-Dest','embed'),
        'mode_case':('replace','Sec-Fetch-Mode','NAVIGATE'),'dest_case':('replace','Sec-Fetch-Dest','DOCUMENT'),
        'unknown_site':('replace','Sec-Fetch-Site','unknown'),'site_list':('replace','Sec-Fetch-Site','cross-site, none'),
        'duplicate_site':('extra','Sec-Fetch-Site','none'),'duplicate_mode':('extra','Sec-Fetch-Mode','navigate'),
        'duplicate_dest':('extra','Sec-Fetch-Dest','document'),'missing_owner':('omit','Tailscale-User-Login',None),
        'owner_other':('replace','Tailscale-User-Login','other@example.test'),'missing_host':('omit','Host',None),
        'host_other':('replace','Host','other.example.ts.net:9443'),
        'origin_other':('extra','Origin','https://other.example.ts.net:9443'),'origin_null':('extra','Origin','null'),
        'duplicate_owner':('extra','Tailscale-User-Login','owner@example.test'),
        'duplicate_host':('extra','Host','viewer.example.ts.net:9443'),
        'duplicate_origin':('extra','Origin','https://viewer.example.ts.net:9443'),
        'authority':('extra','Authority','viewer.example.ts.net:9443'),
        'override':('extra','X-HTTP-Method-Override','POST'),'upgrade':('extra','Upgrade','websocket'),
        'body_length':('extra','Content-Length','1'),'duplicate_length':('extra','Content-Length','0'),
        'transfer_encoding':('extra','Transfer-Encoding','chunked')}
    kind,key,value=changes[case]
    if kind=='omit':omit.append(key)
    elif kind=='replace':replace[key]=value
    else:extra.append((key,value))
    if case in {'duplicate_origin','duplicate_length'}:extra.append((key,value))
    assert shortcut_request(port,replace=replace,omit=omit,extra=extra)[0]==403,case
    assert store.calls==calls==[]


@pytest.mark.parametrize('method',['POST','PUT','PATCH','DELETE','OPTIONS','TRACE','CONNECT'])
def test_shortcut_document_headers_never_enable_an_operation(shortcut_reader,method):
    assert shortcut_request(shortcut_reader[0],method=method)[0]==405


@pytest.mark.parametrize('site',[None,'none','same-origin'])
def test_existing_root_navigation_without_the_shortcut_exception_stays_available(shortcut_reader,site):
    omit=['Sec-Fetch-Mode','Sec-Fetch-Dest'];replace={}
    if site is None:omit.append('Sec-Fetch-Site')
    else:replace['Sec-Fetch-Site']=site
    assert shortcut_request(shortcut_reader[0],omit=omit,replace=replace)[0]==200


@pytest.mark.parametrize('target_prefix', ['', '/view/peer-relay/mac'])
@pytest.mark.parametrize('method', ['GET', 'HEAD'])
def test_cross_site_navigation_opens_only_issued_pdf_media(monkeypatch, target_prefix, method):
    from contextlib import contextmanager
    import io
    pdf_bytes = b'%PDF-1.4\n%test\n%%EOF\n'
    ref_pdf = 'a' * 32
    ref_video = 'b' * 32
    ref_expired = 'c' * 32
    seen = []

    class FakeResp:
        def __init__(self, status, data):
            self.status = status
            self._io = io.BytesIO(data)
        def read(self, n=-1): return self._io.read(n)
        def getheader(self, k, d=None): return d

    class FakeHistory:
        def document_media_label(self, name, ref): return 'report.pdf' if ref == ref_pdf else ''
        @contextmanager
        def document_stream(self, name, ref, cmd, range_hdr):
            seen.append((name, ref, cmd))
            if ref == ref_pdf:
                yield FakeResp(200, pdf_bytes), 'application/pdf', len(pdf_bytes)
            elif ref == ref_video:
                yield FakeResp(200, b'ftypmp4'), 'video/mp4', 7
            else:
                raise LookupError('preview_expired')

    class FakeUpstream:
        def peer_relay(self, cmd, machine, target, req_headers=None, body=None, timeout=None):
            seen.append((machine, target, cmd))
            if f'ref={ref_pdf}' in target:
                return 200, 'application/pdf', pdf_bytes, [('Accept-Ranges', 'bytes')], len(pdf_bytes)
            if f'ref={ref_video}' in target:
                return 200, 'video/mp4', b'ftypmp4', [], 7
            return 410, 'application/json', b'{"ok":false,"error":"preview_expired"}', [], 38

    cfg = relay.Config('owner@example.test', 'https://viewer.example.ts.net:9443',
                       history_enabled=True, phone_policy_reviewed=True)
    srv = relay.make_server(cfg, store=Store(), test_port=0)
    srv.mobile_history = FakeHistory()
    srv.mobile_upstream = FakeUpstream()
    srv.ensure_known_name = lambda n: n == 'FixtureAgent'
    with serving(srv) as port:
        pdf_path = f'{target_prefix}/view/conversation/document-media?name=FixtureAgent&ref={ref_pdf}'
        status, headers, body = shortcut_request(port, pdf_path, method=method)
        assert status == 200
        assert headers['Content-Type'] == 'application/pdf'
        assert headers['X-Content-Type-Options'] == 'nosniff'
        assert headers['Referrer-Policy'] == 'no-referrer'
        assert body == (pdf_bytes if method == 'GET' else b'')

        # Cross-site video on the same route must stay denied with a readable HTML sentence.
        video_path = f'{target_prefix}/view/conversation/document-media?name=FixtureAgent&ref={ref_video}'
        status, headers, body = shortcut_request(port, video_path, method=method)
        assert status == 403
        assert headers['Content-Type'] == 'text/html; charset=utf-8'
        assert (b'Go back to ORRERY' in body) if method == 'GET' else body == b''

        # Expired PDF link returns a readable 410 HTML sentence instead of JSON.
        expired_path = f'{target_prefix}/view/conversation/document-media?name=FixtureAgent&ref={ref_expired}'
        status, headers, body = shortcut_request(port, expired_path, method=method)
        assert status == 410
        assert headers['Content-Type'] == 'text/html; charset=utf-8'
        assert (b'expired' in body.lower() and b'ORRERY' in body) if method == 'GET' else body == b''

        # Non-navigation fetches, other routes, and malformed queries stay denied.
        assert shortcut_request(port, pdf_path, replace={'Sec-Fetch-Mode': 'cors'})[0] == 403
        assert shortcut_request(port, pdf_path, replace={'Sec-Fetch-Dest': 'iframe'})[0] == 403
        assert shortcut_request(port, pdf_path, replace={'Tailscale-User-Login': 'other@example.test'})[0] == 403
        assert shortcut_request(port, pdf_path, extra=[('Origin', 'https://evil.example')]) [0] == 403
        assert shortcut_request(port, pdf_path + '&extra=1')[0] == 403
        assert shortcut_request(port, f'{target_prefix}/view/conversation/document-media?name=FixtureAgent&ref={"A"*32}')[0] == 403
        assert shortcut_request(port, f'{target_prefix}/view/conversation/document-media?name=FixtureAgent%20x&ref={ref_pdf}')[0] == 403
        assert shortcut_request(port, f'{target_prefix}/view/conversation/document-media?name=FixtureAgent&ref={ref_pdf}', method='POST')[0] in (403, 405)
        for denied in (
            f'{target_prefix}/view/conversation?name=FixtureAgent',
            f'{target_prefix}/view/conversation/preview?name=FixtureAgent&ref={ref_pdf}',
            f'{target_prefix}/view/stickers',
        ):
            st, hdr, b = shortcut_request(port, denied)
            assert st == 403, denied
            assert hdr['Content-Type'] == 'text/html; charset=utf-8'
            assert b'Go back to ORRERY' in b
        # Non-navigation cross-site fetch still receives JSON 403.
        st, hdr, b = shortcut_request(port, pdf_path, replace={'Sec-Fetch-Mode': 'cors', 'Sec-Fetch-Dest': 'empty'})
        assert st == 403 and hdr['Content-Type'] == 'application/json; charset=utf-8' and b'"request_denied"' in b
        assert seen == [
            (('FixtureAgent', ref_pdf, method) if not target_prefix else ('mac', f'/view/conversation/document-media?name=FixtureAgent&ref={ref_pdf}', method)),
            (('FixtureAgent', ref_video, method) if not target_prefix else ('mac', f'/view/conversation/document-media?name=FixtureAgent&ref={ref_video}', method)),
            (('FixtureAgent', ref_expired, method) if not target_prefix else ('mac', f'/view/conversation/document-media?name=FixtureAgent&ref={ref_expired}', method)),
        ]


def test_cross_site_pdf_denied_when_history_disabled():
    cfg = relay.Config('owner@example.test', 'https://viewer.example.ts.net:9443', history_enabled=False)
    srv = relay.make_server(cfg, store=Store(), test_port=0)
    with serving(srv) as port:
        for prefix in ('', '/view/peer-relay/mac'):
            path = f'{prefix}/view/conversation/document-media?name=FixtureAgent&ref={"a"*32}'
            status, headers, body = shortcut_request(port, path)
            assert status == 403
            assert headers['Content-Type'] == 'text/html; charset=utf-8'
            assert b'Go back to ORRERY' in body


@pytest.mark.parametrize('operation', ['commit','queue'])
def test_ink_ticket_only_reaches_actual_delivery(operation):
    from dashboard.mobile_input import InputClient
    calls=[]

    class Adapter(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_POST(self):
            body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            calls.append((self.path,self.headers.get_all('X-ORRERY-Ink-Ticket'),body))
            self.close_connection=True  # Simulate loss after receipt. Never retry.

    owner='owner@example.test'
    config=relay.Config(owner,'https://viewer.example.ts.net:9443',input_enabled=True,phone_policy_reviewed=True)
    headers={'Host':'viewer.example.ts.net:9443','Tailscale-User-Login':owner,
             'Origin':'https://viewer.example.ts.net:9443','Content-Type':'application/json'}
    ticket='ab'*24
    payload=(dict(intent='b'*64,confirmation='c'*64) if operation=='commit' else
             dict(action='queue',choice='b'*64,revision='c'*64,text='Sample'))
    with serving(ThreadingHTTPServer(('127.0.0.1',0),Adapter)) as upstream:
        server=relay.make_server(config,store=Store(),input_client=InputClient(upstream,owner),test_port=0)
        with serving(server) as port:
            def post(op,**fields):
                with closing(http.client.HTTPConnection('127.0.0.1',port,timeout=3)) as con:
                    con.request('POST','/view/terminal/'+op,json.dumps(dict(epoch='a'*32,**fields)),headers)
                    response=con.getresponse()
                    response.read()
                    return response.status
            assert post(operation,inkTicket=ticket.upper(),**payload)==400
            assert post('status',inkTicket=ticket,intent='b'*64)==400
            if operation=='queue':
                assert post(operation,inkTicket=ticket,**dict(payload,action='queue-status'))==400
            assert post(operation,inkTicket=ticket,**payload)==503
            (path,tickets,body),=calls
            assert path=='/_mobile/terminal/'+operation and tickets==[ticket]
            assert 'inkTicket' not in body


@pytest.mark.parametrize('case',['valid','old_api','wrong_contract','duplicate_json','redirect',
                                 'wrong_mime','encoded','duplicate_length','oversize','lost_commit'])
def test_input_client_checks_adapter_contract_and_never_retries_lost_commit(case):
    from dashboard.mobile_input import CONTRACT,InputClient,InputUnavailable
    calls=[]
    class Adapter(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_POST(self):
            payload=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            calls.append((self.path,dict(self.headers),payload))
            value=dict(contract='other' if case=='wrong_contract' else CONTRACT,
                       api=30 if case=='old_api' else 31,epoch='a'*32,enabled=True,
                       supported='legacy-managed-pane',ack='tmux-command-accepted')
            data=json.dumps(value).encode()
            if case=='duplicate_json':data=data[:-1]+b',"api":31}'
            if case=='oversize':data=b'x'*16385
            self.send_response(302 if case=='redirect' else 200)
            self.send_header('Content-Type','text/html' if case=='wrong_mime' else 'application/json')
            self.send_header('Cache-Control','no-store')
            self.send_header('Content-Length',str(len(data)))
            if case=='duplicate_length':self.send_header('Content-Length',str(len(data)))
            if case=='encoded':self.send_header('Content-Encoding','gzip')
            if case=='redirect':self.send_header('Location','http://elsewhere.invalid/input')
            self.end_headers()
            if case=='lost_commit':self.close_connection=True;return
            self.wfile.write(data)
    with serving(ThreadingHTTPServer(('127.0.0.1',0),Adapter)) as port:
        client=InputClient(port,'owner@example.test')
        operation='commit' if case=='lost_commit' else 'capability'
        payload=dict(epoch='a'*32,intent='b'*64,confirmation='c'*64) if operation=='commit' else {}
        if case=='valid':assert client.call(operation,payload)['enabled'] is True
        else:
            with pytest.raises(InputUnavailable):client.call(operation,payload)
        assert len(calls)==1 and calls[0][0]=='/_mobile/terminal/'+operation
        assert calls[0][1]['Host']==f'127.0.0.1:{port}'
        assert calls[0][1]['Origin']==f'http://127.0.0.1:{port}'
        assert 'Tailscale-User-Login' not in calls[0][1]
        assert calls[0][2]['owner']=='owner@example.test' and calls[0][2]['reader_epoch']==client.reader_epoch


@pytest.mark.parametrize('case',['probe','upload','extensionless','wrong_format','wrong_directory','wrong_choice','supplied_path'])
def test_file_transport_checks_format_and_verified_attachment_response(monkeypatch,case):
    from dashboard import mobile_input as mobile

    client=mobile.InputClient(1,'owner@example.test')
    proof=dict(epoch='a'*32,choice='b'*64,revision='c'*64)
    upload={'format':'md','data':'IyBGaXh0dXJlCg=='}
    target=dict(name='FixtureCurie',pane_label='Main',choice=proof['choice'],revision=proof['revision'])
    response=dict(contract=mobile.CONTRACT,epoch=proof['epoch'],target=target,enabled=True)
    path='/workspace/.orrery-input-files/'+'d'*32+'.md'
    if case=='extensionless':
        upload['format']=''
        path=path.removesuffix('.md')
    if case!='probe':response['path']=path
    if case=='wrong_format':response['path']=path.removesuffix('.md')+'.pdf'
    if case=='wrong_directory':response['path']=path.replace('input-files','input-images')
    if case=='wrong_choice':target['choice']='e'*64
    if case=='supplied_path':upload['path']='/workspace/forged.md'
    calls=[]

    def post(operation,data):
        calls.append((operation,json.loads(data)))
        return response

    monkeypatch.setattr(client,'_post',post)
    args=dict(proof,file=None if case=='probe' else upload)
    if case in {'probe','upload','extensionless'}:
        assert client.call('file',args)==response
        assert calls[0][1]['reader_epoch']==client.reader_epoch
    else:
        with pytest.raises(mobile.InputUnavailable):client.call('file',args)
    if case=='supplied_path':assert not calls


def test_document_request_uses_the_opt_in_owner_and_attachment_limit():
    from dashboard import mobile_input as mobile

    calls=[]

    class Input:
        def call(self,operation,payload):
            calls.append((operation,payload));return {'ok':True}

    config=relay.Config('owner@example.test','https://viewer.example.ts.net:9443',
                        input_enabled=True,phone_policy_reviewed=True)
    server=relay.make_server(config,store=Store(),input_client=Input(),test_port=0)
    scope=dict(epoch='a'*32,choice='b'*64,revision='c'*64)
    document=dict(format='mov',data='YWFh'*5000)
    controlled=json.dumps(dict(scope,file=document)).encode()
    assert len(controlled)>mobile.MAX_JSON_BYTES
    with serving(server) as port:
        headers={'Host':'viewer.example.ts.net:9443','Tailscale-User-Login':'owner@example.test',
                 'Origin':'https://viewer.example.ts.net:9443','Content-Type':'application/json'}
        for body,expected in [(controlled,200),(json.dumps(dict(scope,file=dict(document,format='../mov'))).encode(),400)]:
            con=http.client.HTTPConnection('127.0.0.1',port,timeout=3)
            try:
                con.request('POST','/view/terminal/file',body=body,headers=headers)
                response=con.getresponse();response.read()
                assert response.status==expected
            finally:
                con.close()
        con=http.client.HTTPConnection('127.0.0.1',port,timeout=3)
        try:
            con.request('POST','/view/terminal/file',headers={**headers,'Content-Length':str(mobile.MAX_FILE_JSON+1)})
            response=con.getresponse();response.read()
            assert response.status==403
        finally:
            con.close()
    assert calls==[('file',dict(scope,file=document))]


def test_disabled_terminal_capability_does_not_contact_cockpit():
    class NoInput:
        def call(self,*a,**kw):raise AssertionError('disabled terminal must not contact cockpit')
    server=relay.make_server(relay.Config('owner@example.test','https://viewer.example.ts.net:9443'),store=Store(),input_client=NoInput(),test_port=0)
    with serving(server) as port:
        status,headers,body=request(port,'/view/terminal')
        assert status==200 and json.loads(body)['enabled'] is False
        assert request(port,'/view/terminal',headers={'Host':'viewer.example.ts.net:9443'})[0]==403
        assert request(port,'/view/terminal/preview',method='POST')[0]==405


def test_terminal_flags_require_policy_acknowledgement_without_starting_listener(monkeypatch):
    monkeypatch.setattr(relay,'make_server',lambda *a,**kw:pytest.fail('option check must not listen'))
    base=['--owner-login','owner@example.test','--public-origin','https://viewer.example.ts.net:9443']
    with pytest.raises(SystemExit):relay.main(['--enable','--enable-terminal',*base])
    assert relay.main(['--check','--enable-terminal','--phone-policy-reviewed',*base])==0


@pytest.mark.parametrize('api,supported,valid',[(31,'legacy-managed-pane',True),(34,'fresh-managed-pane',False),
    (31,'fresh-managed-pane',False),(34,'legacy-managed-pane',False),(33,'fresh-managed-pane',False)])
def test_input_profiles_keep_identity_selectors_separate_and_targets_exact(api,supported,valid):
    from dashboard.mobile_input import InputClient,InputUnavailable,CONTRACT
    client=InputClient(1,'fixture@example.invalid');calls=[]
    ref=dict(mail_instance_id='a'*32,mail_agent_id=7)
    def post(operation,data):
        calls.append((operation,json.loads(data)))
        if operation=='capability':return dict(contract=CONTRACT,api=api,supported=supported,ack='tmux-command-accepted',epoch='b'*32,enabled=True)
        return dict(contract=CONTRACT,epoch='b'*32,truncated=False,targets=[dict(name='Alpha',pane_label='Window 0 · pane 0',choice='c'*64)])
    client._post=post
    if not valid:
        with pytest.raises(InputUnavailable):client.call('capability')
        return
    client.call('capability')
    selector=dict(epoch='b'*32,name='Alpha',**ref)
    with pytest.raises(InputUnavailable):client.call('targets',selector)
    assert len(calls)==1
    assert client.call('targets',dict(epoch='b'*32,name='Alpha'))['targets'][0]['name']=='Alpha'


@pytest.mark.parametrize('case',['legacy','unknown'])
def test_real_terminal_javascript_pins_mail_ref_through_prepare_and_commit(case):
    from pathlib import Path
    import subprocess
    import shutil
    node=shutil.which('node')
    if not node:pytest.skip('node is unavailable')
    source=(Path(__file__).parents[1]/'dashboard/mobile/mobile.js').read_text().split('/* Common, opt-in pane terminal.')[1]
    source='/* Common, opt-in pane terminal.'+source
    script=r'''
const vm=require('node:vm'),assert=require('node:assert/strict');
const source=SOURCE,kind=CASE,ids={mail_instance_id:'a'.repeat(32),mail_agent_id:7},calls=[];
const elements=new Map();
class Element{
 constructor(tag='div'){this.tag=tag;this.children=[];this.dataset={};this.style={};this._classes=new Set();this.classList={add:(...v)=>v.forEach(x=>this._classes.add(x)),remove:(...v)=>v.forEach(x=>this._classes.delete(x)),toggle:(v,f)=>{const on=f===undefined?!this._classes.has(v):Boolean(f);if(on)this._classes.add(v);else this._classes.delete(v);return on;},contains:v=>this._classes.has(v)};this.isConnected=true;this.open=false;this.textContent='';}
 set id(value){this._id=value;elements.set('#'+value,this);}get id(){return this._id;}
 append(...values){this.children.push(...values);}replaceChildren(...values){this.children=[...values];}
 attrs=new Map();
 setAttribute(k,v){this.attrs.set(k,String(v));}
 hasAttribute(k){return this.attrs.has(k);}
 toggleAttribute(k,on=!this.hasAttribute(k)){if(on)this.setAttribute(k,'');else this.attrs.delete(k);return on;}
 addEventListener(){}focus(){}querySelectorAll(){return [];}querySelector(){return null;}closest(){return null;}after(value){this.afterValue=value;}remove(){}
 getBoundingClientRect(){return {top:0,right:300,width:300};}
 showModal(){this.open=true;}close(){this.open=false;}
}
const q=s=>{if(!elements.has(s))elements.set(s,new Element());return elements.get(s);};
q('#selected-name').textContent='Masked display name';
q('#agent-picker').value='Alpha';
const doc={documentElement:new Element('html'),body:new Element('body'),querySelector:q,querySelectorAll:()=>[],createElement:t=>new Element(t),createElementNS:(ns,t)=>new Element(t),addEventListener(){},hidden:false,activeElement:new Element()};
const timers=new Map();let timer=0;
function target(){return {name:'Alpha',pane_label:'Window 0 · pane 0',choice:'c'.repeat(64),revision:'d'.repeat(64)};}
const context={document:doc,console,TextEncoder,AbortController,MutationObserver:class{observe(){}},innerHeight:900,
 setTimeout(fn){timers.set(++timer,fn);return timer;},clearTimeout(id){timers.delete(id);},
 fetch:async(url,options)=>{const operation=url.split('/').pop(),payload=options.body?JSON.parse(options.body):null;calls.push({operation,payload});
 let value={contract:'orrery-mobile-pane-v1',epoch:'b'.repeat(32)};
 if(!payload)value={...value,api:31,supported:'legacy-managed-pane',enabled:true,ack:'tmux-command-accepted'};
 else if(operation==='targets')value={...value,targets:[target()],truncated:false};
 else if(operation==='preview')value={...value,target:target(),text:'selected terminal',observed_at:1};
 else value={...value,target:target(),intent:'e'.repeat(64),state:operation==='prepare'?'prepared':kind==='unknown'?'unknown':'accepted',
   ...(operation==='prepare'?{text:payload.text,expires_in:30,confirmation:'f'.repeat(64)}:{})};
 return {ok:true,text:async()=>JSON.stringify(value)};}};
context.window=context;context.addEventListener=()=>{};context.scrollTo=()=>{};
const targets=new WeakMap();
context.OrreryPeople={identify:(el,name)=>targets.set(el,name),target:el=>targets.get(el),masked:()=>false};
context.AGENTSTACK_DEMO={portraitURL:()=>'/fixture.svg'};context.OrreryMobileIdentity={forName:()=>ids};
vm.runInNewContext(source,context);
const settle=async()=>{for(let i=0;i<15;i++)await new Promise(resolve=>setImmediate(resolve));};
function button(label){const visit=n=>{if(n.tag==='button'&&n.textContent===label)return n;for(const child of n.children||[]){const found=visit(child);if(found)return found;}};return visit(q('#terminal-sheet'));}
(async()=>{await settle();
 // The graph/search callback supplies the raw name and current Mail identity.
 await context.OrreryMobileTerminal.open('Alpha',context.OrreryMobileIdentity.forName('Alpha'));await settle();
const selected=calls.find(c=>c.operation==='targets').payload;
 assert.equal(selected.name,'Alpha');assert.equal('owner' in selected,false);
 assert.equal('mail_instance_id' in selected,false);
 {
  const field=q('#terminal-text');field.value='literal selected input';field.oninput();assert.equal(q('#terminal-review').disabled,false);
  await q('#terminal-review').onclick();await settle();assert.ok(!button('Send once'));
  assert.equal(calls.filter(c=>c.operation==='commit').length,1);
  if(kind==='unknown'){assert.ok(button('Check receipt'));await button('Check receipt').onclick();await settle();assert.equal(calls.filter(c=>c.operation==='commit').length,1);assert.equal(calls.filter(c=>c.operation==='status').length,1);}
 }
 context.OrreryMobileTerminal.close();
 // Mail participant entry carries the actual event identity, not name lookup.
 const mailTo=context.OrreryMobileTerminal.mail('Beta',{mail_instance_id:ids.mail_instance_id,mail_agent_id:8});
 await mailTo.onclick();await settle();
 const mailSelector=calls.filter(c=>c.operation==='targets').at(-1).payload;
 assert.equal(mailSelector.name,'Beta');
 assert.equal('mail_agent_id' in mailSelector,false);
 console.log(JSON.stringify({case:kind,targets:selected,commits:calls.filter(c=>c.operation==='commit').length,ok:true}));
})().catch(e=>{console.error(e);process.exitCode=1;});
'''.replace('SOURCE',json.dumps(source)).replace('CASE',json.dumps(case))
    result=subprocess.run([node,'-'],input=script,text=True,capture_output=True,timeout=10)
    assert result.returncode==0,result.stderr
    assert json.loads(result.stdout)['ok'] is True


@pytest.mark.parametrize('limits', [(40, 6144), (120, 12288), (200, 16384)])
@pytest.mark.parametrize('case', ['valid', 'too_many_lines', 'too_many_bytes', 'unbounded_lines', 'unbounded_bytes'])
def test_preview_limits_are_declared_bounded_and_checked(limits, case):
    from dashboard.mobile_input import CONTRACT, InputClient, InputUnavailable
    lines, size = limits
    text = ('界' * 3 + '\n') * (lines - 1) + 'ready'
    if case == 'too_many_lines': text = 'x\n' * lines + 'x'
    if case == 'too_many_bytes': text = 'x' * (size + 1)
    declared_lines = 201 if case == 'unbounded_lines' else lines
    declared_bytes = 16385 if case == 'unbounded_bytes' else size
    value = dict(contract=CONTRACT, epoch='a'*32, target=dict(name='TailFixture', pane_label='Pane 0',
        choice='b'*64, revision='c'*64), text=text, truncated=False, controls_removed=False,
        observed_at=1, max_lines=declared_lines, max_bytes=declared_bytes)
    calls = []
    class Adapter(BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            calls.append(self.headers.get('X-ORRERY-Mobile-Preview'))
            data=json.dumps(value, ensure_ascii=False).encode()
            self.send_response(200)
            for key, val in [('Content-Type','application/json'), ('Cache-Control','no-store'), ('Content-Length',str(len(data)))]: self.send_header(key,val)
            self.end_headers(); self.wfile.write(data)
    with serving(ThreadingHTTPServer(('127.0.0.1',0),Adapter)) as port:
        client=InputClient(port,'owner@example.test')
        payload=dict(epoch='a'*32,choice='b'*64)
        if case == 'valid': assert client.call('preview',payload)['text']==text
        else:
            with pytest.raises(InputUnavailable): client.call('preview',payload)
        assert calls == ['200/16384']
        if case == 'valid':
            config=relay.Config('owner@example.test','https://viewer.example.ts.net:9443',input_enabled=True,phone_policy_reviewed=True)
            server=relay.make_server(config,store=Store(),input_client=client,test_port=0)
            with serving(server) as relay_port:
                con=http.client.HTTPConnection('127.0.0.1',relay_port,timeout=3)
                try:
                    con.request('POST','/view/terminal/preview',body=json.dumps(payload),headers={
                        'Host':'viewer.example.ts.net:9443','Tailscale-User-Login':'owner@example.test',
                        'Origin':'https://viewer.example.ts.net:9443','Content-Type':'application/json'})
                    response=con.getresponse(); data=response.read()
                    assert response.status==200 and json.loads(data)['text']==text
                    assert len(data)<=65536 and b'\\u754c' not in data
                finally: con.close()


@pytest.mark.parametrize('case', ['owner', 'read_only', 'wrong_owner', 'wrong_origin'])
def test_session_operation_uses_the_phone_write_boundary(case):
    calls = []
    class Input:
        def call(self, operation, payload=None):
            calls.append((operation, payload))
            return dict(ok=True, result='exited')
    config = relay.Config('owner@example.test', 'https://viewer.example.ts.net:9443',
                          input_enabled=case != 'read_only', phone_policy_reviewed=True)
    server = relay.make_server(config, store=Store(), input_client=Input(), test_port=0)
    payload = dict(action='exit', epoch='a'*32, ticket='b'*32)
    headers = {'Host':'viewer.example.ts.net:9443', 'Tailscale-User-Login':'owner@example.test',
               'Origin':'https://viewer.example.ts.net:9443', 'Content-Type':'application/json'}
    if case == 'wrong_owner':
        headers['Tailscale-User-Login'] = 'someone@example.test'
    if case == 'wrong_origin':
        headers['Origin'] = 'https://other.example.ts.net:9443'
    with serving(server) as port:
        connection = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
        try:
            connection.request('POST', '/view/terminal/session', body=json.dumps(payload), headers=headers)
            response = connection.getresponse()
            response.read()
            assert response.status == {'owner':200, 'read_only':405, 'wrong_owner':403, 'wrong_origin':403}[case]
        finally:
            connection.close()
    assert calls == ([('session', payload)] if case == 'owner' else [])


def test_disabling_send_keeps_the_pending_result_connected():
    entered, finish = threading.Event(), threading.Event()
    replies = []
    allowed = True

    class Input:
        def call(self, operation, payload):
            assert operation == 'session'
            entered.set()
            assert finish.wait(3)
            return dict(ok=False, error='Resume skipped', stopped=True)

    config = relay.Config('owner@example.test', 'https://viewer.example.ts.net:9443',
                          input_enabled=True, phone_policy_reviewed=True)
    server = relay.make_server(config, store=Store(), input_client=Input(), test_port=0,
                               can_send=lambda: allowed)
    headers = {'Host':'viewer.example.ts.net:9443', 'Tailscale-User-Login':'owner@example.test',
               'Origin':'https://viewer.example.ts.net:9443', 'Content-Type':'application/json'}
    payload = json.dumps(dict(action='exit', epoch='a'*32, ticket='b'*32))

    def send(port):
        conn = http.client.HTTPConnection('127.0.0.1', port, timeout=4)
        try:
            conn.request('POST', '/view/terminal/session', body=payload, headers=headers)
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    with serving(server) as port:
        worker = threading.Thread(target=lambda: replies.append(send(port)))
        worker.start()
        try:
            assert entered.wait(3)
            allowed = False
            assert send(port)[0] == 405
        finally:
            finish.set()
            worker.join(4)
    assert replies == [(200, dict(ok=False, error='Resume skipped', stopped=True))]


@pytest.mark.parametrize('managed', [False, True])
def test_session_client_marks_only_managed_send_requests(managed):
    from dashboard.mobile_input import CONTRACT, InputClient

    headers = []
    class Cockpit(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass
        def do_POST(self):
            headers.append(self.headers.get('X-ORRERY-Mobile-Managed-Send'))
            value = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            body = json.dumps(dict(contract=CONTRACT, epoch=value['epoch'], ok=True, result='exited', stopped=True)).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with serving(ThreadingHTTPServer(('127.0.0.1', 0), Cockpit)) as port:
        client = InputClient(port, 'owner@example.test', managed_send=managed)
        result = client.call('session', dict(epoch='a'*32, action='exit', ticket='b'*32))
    assert result['stopped'] is True
    assert headers == ['1' if managed else None]


@pytest.mark.parametrize('fields,ok', [
    ({}, True),
    ({'lines': 200}, True),
    ({'bytes': 16384}, True),
    ({'offset': 0}, True),
    ({'offset': 44, 'snapshot': 'a' * 32}, True),
    ({'offset': 0, 'snapshot': '0123456789abcdef' * 2}, True),
    ({'offset': -1}, False),
    ({'offset': 1000001}, False),
    ({'offset': True}, False),
    ({'snapshot': 'a' * 32}, False),
    ({'offset': 0, 'snapshot': ''}, False),
    ({'offset': 0, 'snapshot': 'g' * 32}, False),
    ({'lines': 0}, False),
    ({'lines': 201}, False),
    ({'bytes': 0}, False),
    ({'bytes': 3}, False),
    ({'bytes': 16385}, False),
    ({'before': 0}, False),
    ({'history_size': 20}, False),
    ({'cursor': 0}, False),
])
def test_preview_paging_fields_are_bounded(fields, ok):
    from dashboard.mobile_input import request_fields
    payload = dict(epoch='a'*32, choice='b'*64, **fields)
    assert request_fields('preview', payload) is ok


def _preview_target():
    return dict(name='TailFixture', pane_label='Pane 0', choice='b'*64, revision='c'*64)


def test_preview_paging_passes_offset_and_snapshot():
    from dashboard.mobile_input import CONTRACT, InputClient, InputUnavailable

    value = dict(contract=CONTRACT, epoch='a'*32, target=_preview_target(), text='earlier rows',
                 truncated=False, controls_removed=False, observed_at=1, max_lines=20,
                 max_bytes=16384, snapshot='a'*32, offset=40, at_top=False, clipped=False)
    seen = []

    class Adapter(BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def do_POST(self):
            seen.append((self.path, json.loads(self.rfile.read(int(self.headers['Content-Length']))),
                         self.headers.get('X-ORRERY-Mobile-Preview')))
            data = json.dumps(value, ensure_ascii=False).encode()
            self.send_response(200)
            for key, val in [('Content-Type','application/json'), ('Cache-Control','no-store'),
                             ('Content-Length',str(len(data)))]: self.send_header(key,val)
            self.end_headers(); self.wfile.write(data)

    with serving(ThreadingHTTPServer(('127.0.0.1',0),Adapter)) as port:
        client = InputClient(port, 'owner@example.test')
        payload = dict(epoch='a'*32, choice='b'*64, offset=20, snapshot='a'*32,
                       lines=20, bytes=16384)
        result = client.call('preview', payload)
        assert (result['offset'], result['at_top'], result['clipped']) == (40, False, False)
        assert result['snapshot'] == 'a'*32
        assert seen[0][0] == '/_mobile/terminal/preview' and seen[0][2] == '200/16384'
        assert {key: seen[0][1][key] for key in payload} == payload
        assert seen[0][1]['contract'] == CONTRACT and seen[0][1]['owner'] == 'owner@example.test'
        del value['clipped']
        with pytest.raises(InputUnavailable):
            client.call('preview', payload)


def test_preview_tail_accepts_history_and_rejects_a_non_boolean():
    from dashboard.mobile_input import CONTRACT, InputClient, InputUnavailable

    value = dict(contract=CONTRACT, epoch='a'*32, target=_preview_target(), text='tail',
                 truncated=False, controls_removed=False, observed_at=1, max_lines=40,
                 max_bytes=6144, history=True)

    class Adapter(BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            data = json.dumps(value, ensure_ascii=False).encode()
            self.send_response(200)
            for key, val in [('Content-Type','application/json'), ('Cache-Control','no-store'),
                             ('Content-Length',str(len(data)))]: self.send_header(key,val)
            self.end_headers(); self.wfile.write(data)

    with serving(ThreadingHTTPServer(('127.0.0.1',0),Adapter)) as port:
        client = InputClient(port, 'owner@example.test')
        payload = dict(epoch='a'*32, choice='b'*64, lines=40, bytes=6144)
        assert client.call('preview', payload)['history'] is True
        value['history'] = 'yes'
        with pytest.raises(InputUnavailable):
            client.call('preview', payload)


def test_preview_falls_back_to_a_legacy_bridge_and_stops_paging():
    from dashboard.mobile_input import CONTRACT, InputClient

    calls = []

    class Adapter(BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            calls.append((self.headers.get('X-ORRERY-Mobile-Preview'), body))
            if self.headers.get('X-ORRERY-Mobile-Preview') or any(
                    key in body for key in ('offset', 'snapshot', 'lines', 'bytes')):
                data = json.dumps({'error': 'input_request_denied'}).encode()
                status = 403
            else:
                data = json.dumps(dict(contract=CONTRACT, epoch='a'*32, target=_preview_target(),
                    text='legacy tail', truncated=False, controls_removed=False, observed_at=1,
                    max_lines=40, max_bytes=6144), ensure_ascii=False).encode()
                status = 200
            self.send_response(status)
            for key, val in [('Content-Type','application/json'), ('Cache-Control','no-store'),
                             ('Content-Length',str(len(data)))]: self.send_header(key,val)
            self.end_headers(); self.wfile.write(data)

    with serving(ThreadingHTTPServer(('127.0.0.1',0),Adapter)) as port:
        client = InputClient(port, 'owner@example.test')
        paging = dict(epoch='a'*32, choice='b'*64, offset=0, lines=40, bytes=16384)
        assert client.call('preview', paging)['text'] == 'legacy tail'
        assert calls[0][0] == '200/16384'
        assert calls[1][0] is None
        assert {'offset', 'snapshot', 'lines', 'bytes'}.isdisjoint(calls[1][1])
        assert calls[1][1]['epoch'] == paging['epoch'] and calls[1][1]['choice'] == paging['choice']
        assert client.call('preview', paging)['text'] == 'legacy tail'
        assert len(calls) == 3 and calls[2][0] is None


def test_preview_does_not_switch_to_legacy_on_busy_or_ambiguous_denial():
    from dashboard.mobile_input import CONTRACT, InputClient, InputUnavailable

    value = dict(contract=CONTRACT, epoch='a'*32, target=_preview_target(), text='tail',
                 truncated=False, controls_removed=False, observed_at=1, max_lines=40,
                 max_bytes=6144, history=True)
    attempts = []

    class Adapter(BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            attempts.append(self.headers.get('X-ORRERY-Mobile-Preview'))
            if len(attempts) == 1:
                status, data = 503, json.dumps({'error': 'preview_busy'}).encode()
            elif len(attempts) == 2:
                status, data = 403, json.dumps({'error': 'input_unavailable'}).encode()
            else:
                status = 200
                data = json.dumps(value, ensure_ascii=False).encode()
            self.send_response(status)
            for key, val in [('Content-Type','application/json'), ('Cache-Control','no-store'),
                             ('Content-Length',str(len(data)))]: self.send_header(key,val)
            self.end_headers(); self.wfile.write(data)

    with serving(ThreadingHTTPServer(('127.0.0.1',0),Adapter)) as port:
        client = InputClient(port, 'owner@example.test')
        payload = dict(epoch='a'*32, choice='b'*64, lines=40, bytes=6144)
        with pytest.raises(InputUnavailable):
            client.call('preview', payload)
        with pytest.raises(InputUnavailable):
            client.call('preview', payload)
        assert client.call('preview', payload)['text'] == 'tail'
        assert attempts == ['200/16384'] * 3, 'every attempt keeps the expanded shape'


def test_preview_legacy_fallback_expires_and_tries_the_new_shape_again():
    from dashboard.mobile_input import CONTRACT, InputClient

    target = _preview_target()
    calls = []
    bridge = {'mode': 'old'}
    now = [1000.0]

    class Adapter(BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            header = self.headers.get('X-ORRERY-Mobile-Preview')
            calls.append((header, body))
            if bridge['mode'] == 'old' and (header or any(
                    key in body for key in ('offset', 'snapshot', 'lines', 'bytes'))):
                status, data = 403, json.dumps({'error': 'input_request_denied'}).encode()
            elif header and 'offset' in body:
                status = 200
                data = json.dumps(dict(contract=CONTRACT, epoch='a'*32, target=target,
                    text='page', truncated=False, controls_removed=False, observed_at=1,
                    max_lines=40, max_bytes=6144, snapshot='a'*32, offset=40,
                    at_top=False, clipped=False), ensure_ascii=False).encode()
            elif header:
                status = 200
                data = json.dumps(dict(contract=CONTRACT, epoch='a'*32, target=target,
                    text='tail', truncated=False, controls_removed=False, observed_at=1,
                    max_lines=40, max_bytes=6144, history=True), ensure_ascii=False).encode()
            else:
                status = 200
                data = json.dumps(dict(contract=CONTRACT, epoch='a'*32, target=target,
                    text='legacy tail', truncated=False, controls_removed=False, observed_at=1,
                    max_lines=40, max_bytes=6144), ensure_ascii=False).encode()
            self.send_response(status)
            for key, val in [('Content-Type','application/json'), ('Cache-Control','no-store'),
                             ('Content-Length',str(len(data)))]: self.send_header(key,val)
            self.end_headers(); self.wfile.write(data)

    with serving(ThreadingHTTPServer(('127.0.0.1',0),Adapter)) as port:
        client = InputClient(port, 'owner@example.test')
        client.clock = lambda: now[0]
        payload = dict(epoch='a'*32, choice='b'*64, offset=0, lines=40, bytes=6144)
        assert client.call('preview', payload)['text'] == 'legacy tail'
        assert len(calls) == 2 and calls[0][0] == '200/16384' and calls[1][0] is None
        assert client.call('preview', payload)['text'] == 'legacy tail'
        assert len(calls) == 3 and calls[2][0] is None, 'no repeated 403 inside the window'

        now[0] += 61
        bridge['mode'] = 'new'
        assert client.call('preview', payload)['text'] == 'page'
        assert calls[3][0] == '200/16384' and calls[3][1]['offset'] == 0
        assert payload['choice'] not in client.legacy_preview
        assert client.call('preview', payload)['text'] == 'page'
        assert calls[4][0] == '200/16384'


def test_relay_snapshot_and_push_accept_uuid_instance_id_with_non_mail_sessions(tmp_path):
    from dashboard import mobile_push as push
    from test_mobile_push import recipient

    uuid_str = '4ae7652e-8db9-4382-888b-a2b966981be8'
    hex_str = '4ae7652e8db94382888ba2b966981be8'
    now = int(time.time())
    agents_payload = {
        'scope_mode': 'instance',
        'mail_instance_id': uuid_str,
        'agents': [
            {'name': 'Alpha', 'running': True, 'state': 'run', 'act_state': 'wait', 'retired': False,
             'last_active': now - 5, 'mail_instance_id': uuid_str, 'mail_agent_id': 3},
            {'name': 'HelperSession', 'running': True, 'state': 'run', 'act_state': '', 'retired': False,
             'last_active': now - 5, 'mail_instance_id': uuid_str, 'mail_agent_id': None},
            {'name': 'BrokenRow', 'running': True, 'state': 'run', 'act_state': '', 'retired': False,
             'last_active': now - 5, 'mail_instance_id': 'INVALID', 'mail_agent_id': 4},
        ],
    }

    class Backend(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            if self.path == '/api/agents':
                data = agents_payload
            elif self.path == '/api/graph?all=1&reader=1':
                data = {'scope_mode': 'instance', 'mail_instance_id': uuid_str,
                        'nodes': [{'name': 'Alpha', 'last_active': now - 5, 'running': True}], 'spawn': []}
            elif self.path == '/api/mobile-mail?window=day':
                data = {'scope_mode': 'instance', 'mail_instance_id': uuid_str,
                        'status': 'available', 'window': 'day', 'scope': 'b' * 32, 'next_cursor': None,
                        'edges': [], 'events': [], 'events_truncated': False, 'edges_truncated': False, 'degraded': False}
            else:
                self.send_error(404)
                return
            body = json.dumps(data).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with serving(ThreadingHTTPServer(('127.0.0.1', 0), Backend)) as upstream_port:
        config = relay.Config('owner@example.test', 'https://viewer.example.ts.net:9443',
                              upstream_port=upstream_port)
        upstream = relay.Upstream(upstream_port)
        push_service = push.PushService(
            tmp_path / 'push', config.owner_login, config.public_origin,
            lambda: push.project_roster(upstream('agents')),
            lambda name: {'events': []},
            lambda: {'on': False, 'supported': True},
            enabled=True, sender=lambda *_: 201, ready=lambda: True,
        )
        push_service.public_key()
        server = relay.make_server(config, push_service=push_service, test_port=0)
        headers = {'Host': 'viewer.example.ts.net:9443', 'Tailscale-User-Login': 'owner@example.test',
                   'Origin': 'https://viewer.example.ts.net:9443', 'Content-Type': 'application/json'}
        _, sub = recipient()

        def post_push(op, payload):
            con = http.client.HTTPConnection('127.0.0.1', port, timeout=4)
            try:
                con.request('POST', '/view/push/' + op, body=json.dumps(payload).encode(), headers=headers)
                response = con.getresponse()
                return response.status, json.loads(response.read())
            finally:
                con.close()

        with serving(server) as port:
            status, _, body = request(port, '/view/snapshot')
            assert status == 200
            snapshot = json.loads(body)
            assert all(src['status'] == 'available' for src in snapshot['sources'].values())
            by_name = {a['name']: a for a in snapshot['agents']}
            assert by_name['Alpha']['mail_instance_id'] == hex_str and by_name['Alpha']['mail_agent_id'] == 3
            assert 'mail_instance_id' not in by_name['HelperSession']
            assert 'mail_instance_id' not in by_name['BrokenRow']

            code, result = post_push('status', {'subscription': sub, 'agent': 'Alpha'})
            assert code == 200 and result['enabled'] is False
            code, result = post_push('save', {'subscription': sub, 'agent': 'Alpha',
                                              'reply_needed': True, 'finished': True, 'previews': False})
            assert code == 200 and result == {'enabled': True, 'reply_needed': True, 'finished': True, 'previews': False}
            code, result = post_push('save', {'subscription': sub, 'agent': 'Alpha',
                                              'reply_needed': True, 'finished': False, 'previews': False})
            assert code == 200 and result['finished'] is False
            code, result = post_push('status', {'subscription': sub, 'agent': 'HelperSession'})
            assert code == 200 and result == {'enabled': True, 'reply_needed': True, 'finished': False, 'previews': False}
            code, result = post_push('save', {'subscription': sub, 'agent': 'HelperSession',
                                              'reply_needed': True, 'finished': True, 'previews': False})
            assert code == 409 and result == {'error': 'agent_unavailable'}

            # Duplicate (mail_instance_id, mail_agent_id) quarantines only the colliding pair.
            agents_payload['agents'] = [
                {'name': 'Alpha', 'running': True, 'state': 'run', 'act_state': 'wait', 'retired': False,
                 'last_active': now - 5, 'mail_instance_id': uuid_str, 'mail_agent_id': 3},
                {'name': 'Broken', 'running': True, 'state': 'run', 'act_state': 'wait', 'retired': False,
                 'last_active': now - 5, 'mail_instance_id': uuid_str, 'mail_agent_id': 3},
                {'name': 'Beta', 'running': True, 'state': 'run', 'act_state': 'wait', 'retired': False,
                 'last_active': now - 5, 'mail_instance_id': uuid_str, 'mail_agent_id': 9},
            ]
            code, result = post_push('save', {'subscription': sub, 'agent': 'Alpha',
                                              'reply_needed': True, 'finished': True, 'previews': False})
            assert code == 409 and result == {'error': 'agent_unavailable'}
            code, result = post_push('save', {'subscription': sub, 'agent': 'Beta',
                                              'reply_needed': True, 'finished': True, 'previews': False})
            assert code == 200 and result['finished'] is True


def test_relay_mail_page_and_message_reject_instance_mismatch_after_upstream_switch():
    inst_a = '11111111-1111-4111-8111-111111111111'
    inst_b = '22222222-2222-4222-8222-222222222222'
    now = int(time.time())
    scope_hex = 'b' * 32
    event_key = 'c' * 32
    event = {'key': event_key, 'source': 'Alpha', 'target': 'Beta', 'kind': 'to', 'count': 1, 'event_at': now - 5}
    state = {'snapshot_mode': 'instance', 'mail_content_instance': inst_a}

    class Backend(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            inst = state['mail_content_instance']
            mail_scope = {'scope_mode': 'instance', 'mail_instance_id': inst} if inst else {}
            if self.path == '/api/agents':
                if state['snapshot_mode'] == 'instance':
                    data = {'scope_mode': 'instance', 'mail_instance_id': inst_a, 'agents': [
                        {'name': 'Alpha', 'running': True, 'last_active': now - 5, 'mail_instance_id': inst_a, 'mail_agent_id': 1},
                        {'name': 'Beta', 'running': True, 'last_active': now - 5, 'mail_instance_id': inst_a, 'mail_agent_id': 2},
                    ]}
                else:
                    data = {'scope_mode': 'project', 'agents': [
                        {'name': 'Alpha', 'running': True, 'last_active': now - 5},
                        {'name': 'Beta', 'running': True, 'last_active': now - 5},
                    ]}
            elif self.path == '/api/graph?all=1&reader=1':
                snap_scope = {'scope_mode': 'instance', 'mail_instance_id': inst_a} if state['snapshot_mode'] == 'instance' else {}
                data = {**snap_scope, 'nodes': [{'name': 'Alpha', 'last_active': now - 5}, {'name': 'Beta', 'last_active': now - 5}], 'spawn': []}
            elif self.path == '/api/mobile-mail?window=day':
                snap_scope = {'scope_mode': 'instance', 'mail_instance_id': inst_a} if state['snapshot_mode'] == 'instance' else {}
                data = {**snap_scope, 'status': 'available', 'window': 'day', 'scope': scope_hex, 'next_cursor': None,
                        'edges': [{'source': 'Alpha', 'target': 'Beta', 'kind': 'to', 'count': 1, 'last_ts': now - 5}],
                        'events': [event], 'events_truncated': False, 'edges_truncated': False, 'degraded': False}
            elif self.path.startswith('/api/mobile-mail-page?'):
                data = {**mail_scope, 'status': 'available', 'window': 'day', 'scope': scope_hex, 'next_cursor': None,
                        'events': [event], 'pair': ['Alpha', 'Beta'], 'direction': 'both'}
                if 'preview=1' in self.path:
                    data.update(pair=None, previews={event_key:['Title','Line'], 'd'*32:['Unknown','Discard']})
            elif self.path.startswith('/api/mobile-message?'):
                if 'mode=subject' in self.path:
                    data = {**mail_scope, 'scope': scope_hex, 'event': event, 'subject': 'Fixture subject', 'importance': 'normal'}
                elif 'mode=revision' in self.path:
                    data = {**mail_scope, 'scope': scope_hex, 'event': event, 'fingerprint': 'd' * 32, 'revision': 'e' * 32}
                else:
                    data = {**mail_scope, 'scope': scope_hex, 'event': event, 'fingerprint': 'd' * 32, 'revision': 'e' * 32,
                            'subject': 'Fixture subject', 'body': 'Fixture body', 'subject_truncated': False, 'body_truncated': False}
            elif self.path.startswith('/api/mobile-cache-page'):
                data = {**mail_scope, 'scope': scope_hex, 'items': [], 'complete': True, 'next_cursor': None}
            else:
                self.send_error(404)
                return
            body = json.dumps(data).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with serving(ThreadingHTTPServer(('127.0.0.1', 0), Backend)) as upstream_port:
        config = relay.Config('owner@example.test', 'https://viewer.example.ts.net:9443', upstream_port=upstream_port)
        with serving(relay.make_server(config, test_port=0)) as port:
            assert request(port, '/view/snapshot?window=day')[0] == 200
            # A preview is opt-in and never enters the issued metadata used for details.
            assert request(port, '/view/mail?window=day&preview=0')[0] == 400
            status, _, body = request(port, '/view/mail?window=day&preview=1')
            assert status == 200 and json.loads(body)['events'] == [dict(event, subject='Title', excerpt='Line')]
            assert request(port, f'/view/message?window=day&event={event_key}&mode=subject')[0] == 200
            # Same instance A succeeds.
            status, _, body = request(port, '/view/mail?window=day&a=Alpha&b=Beta&direction=both')
            assert status == 200 and json.loads(body)['events'][0]['key'] == event_key
            assert request(port, f'/view/message?window=day&event={event_key}&mode=subject')[0] == 200

            # Upstream switches to instance B (and also missing instance): initial pair /view/mail
            # and /view/message must be rejected (503), never 200.
            for bad_inst in (inst_b, None):
                state['mail_content_instance'] = bad_inst
                assert request(port, '/view/mail?window=day&preview=1')[0] == 503
                status, _, body = request(port, '/view/mail?window=day&a=Alpha&b=Beta&direction=both')
                assert status == 503 and json.loads(body) == {'error': 'mail_unavailable'}
                assert request(port, f'/view/message?window=day&event={event_key}&mode=subject')[0] == 503
                assert request(port, f'/view/message?window=day&event={event_key}&mode=content')[0] == 503

        # Reverse: published project-mode snapshot rejects instance-scoped /view/mail response.
        state['snapshot_mode'] = 'project'
        state['mail_content_instance'] = inst_b
        with serving(relay.make_server(config, test_port=0)) as port:
            assert request(port, '/view/snapshot?window=day')[0] == 200
            status, _, body = request(port, '/view/mail?window=day&a=Alpha&b=Beta&direction=both')
            assert status == 503 and json.loads(body) == {'error': 'mail_unavailable'}


def test_atomic_record_and_observe_generation_prevent_concurrent_instance_races():
    inst_a = '11111111-1111-4111-8111-111111111111'
    inst_b = '22222222-2222-4222-8222-222222222222'
    scope_a, scope_b = 'a' * 32, 'b' * 32
    key_a, key_b = 'c' * 32, 'd' * 32
    clock = [1000.0]
    current = {'inst': inst_a, 'scope': scope_a, 'key': key_a, 'subject': 'Subject A'}

    def current_event():
        return {'key': current['key'], 'source': 'Alpha', 'target': 'Beta',
                'kind': 'to', 'count': 1, 'event_at': int(clock[0]) - 5}

    class Backend(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            inst = current['inst']
            scope = current['scope']
            ev = current_event()
            if self.path == '/api/agents':
                data = {'scope_mode': 'instance', 'mail_instance_id': inst, 'agents': [
                    {'name': 'Alpha', 'running': True, 'last_active': int(clock[0]) - 5,
                     'mail_instance_id': inst, 'mail_agent_id': 1},
                    {'name': 'Beta', 'running': True, 'last_active': int(clock[0]) - 5,
                     'mail_instance_id': inst, 'mail_agent_id': 2},
                ]}
            elif self.path == '/api/graph?all=1&reader=1':
                data = {'scope_mode': 'instance', 'mail_instance_id': inst,
                        'nodes': [{'name': 'Alpha', 'last_active': int(clock[0]) - 5},
                                  {'name': 'Beta', 'last_active': int(clock[0]) - 5}],
                        'spawn': []}
            elif self.path == '/api/mobile-mail?window=day':
                data = {'scope_mode': 'instance', 'mail_instance_id': inst,
                        'status': 'available', 'window': 'day', 'scope': scope, 'next_cursor': None,
                        'edges': [{'source': 'Alpha', 'target': 'Beta', 'kind': 'to', 'count': 1,
                                   'last_ts': int(clock[0]) - 5}],
                        'events': [ev], 'events_truncated': False, 'edges_truncated': False, 'degraded': False}
            elif self.path.startswith('/api/mobile-mail-page?'):
                data = {'scope_mode': 'instance', 'mail_instance_id': inst,
                        'status': 'available', 'window': 'day', 'scope': scope, 'next_cursor': None,
                        'events': [ev], 'pair': ['Alpha', 'Beta'], 'direction': 'both'}
            elif self.path.startswith('/api/mobile-message?'):
                data = {'scope_mode': 'instance', 'mail_instance_id': inst,
                        'scope': scope, 'event': ev, 'subject': current['subject'], 'importance': 'normal'}
            elif self.path.startswith('/api/mobile-cache-page'):
                data = {'scope_mode': 'instance', 'mail_instance_id': inst,
                        'scope': scope, 'items': [], 'complete': True, 'next_cursor': None}
            else:
                self.send_error(404)
                return
            body = json.dumps(data).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    # Scenario 1: Another thread publishes B between A's pair check and upstream page fetch.
    # Because /view/mail reads (payload, mail_instance, generation) atomically in one record,
    # A's request still validates against A and rejects B's page with 503.
    with serving(ThreadingHTTPServer(('127.0.0.1', 0), Backend)) as upstream_port:
        config = relay.Config('owner@example.test', 'https://viewer.example.ts.net:9443', upstream_port=upstream_port)
        server = relay.make_server(config, test_port=0)
        server.mobile_store._swr = False  # Scenario 1 expects synchronous refresh publication.
        server.mobile_store.clock = lambda: clock[0]
        server.mobile_mail.clock = lambda: clock[0]
        with serving(server) as port:
            assert request(port, '/view/snapshot?window=day')[0] == 200
            current.update(inst=inst_b, scope=scope_b, key=key_b, subject='Subject B')

            original_record = server.mobile_store.published_record
            switched_mid_request = [False]

            def record_then_publish_b(window):
                record = original_record(window)
                if not switched_mid_request[0]:
                    switched_mid_request[0] = True
                    clock[0] += 11
                    worker = threading.Thread(target=server.mobile_store.snapshot_with_meta, args=('day',))
                    worker.start()
                    worker.join(3)
                return record

            server.mobile_store.published_record = record_then_publish_b
            status, _, body = request(port, '/view/mail?window=day&a=Alpha&b=Beta&direction=both')
            assert switched_mid_request[0] is True
            assert status == 503 and json.loads(body) == {'error': 'mail_unavailable'}
            # Next request sees the published B record and succeeds.
            status, _, body = request(port, '/view/mail?window=day&a=Alpha&b=Beta&direction=both')
            assert status == 200 and json.loads(body)['events'][0]['key'] == key_b

    # Scenario 2: Delayed observe() of older generation A arriving after newer generation B
    # must be ignored and never evict B's issued subject key (200 stays 200, never 410).
    current.update(inst=inst_a, scope=scope_a, key=key_a, subject='Subject A')
    clock[0] = 2000.0
    with serving(ThreadingHTTPServer(('127.0.0.1', 0), Backend)) as upstream_port:
        config = relay.Config('owner@example.test', 'https://viewer.example.ts.net:9443', upstream_port=upstream_port)
        server = relay.make_server(config, test_port=0)
        server.mobile_store._swr = False  # Scenario 2 expects synchronous refresh publication.
        server.mobile_store.clock = lambda: clock[0]
        server.mobile_mail.clock = lambda: clock[0]
        paused_a = threading.Event()
        release_a = threading.Event()
        original_observe = server.mobile_mail.observe

        def delayed_observe(snapshot, **kwargs):
            if kwargs.get('generation') == 1:
                paused_a.set()
                assert release_a.wait(5)
            return original_observe(snapshot, **kwargs)

        server.mobile_mail.observe = delayed_observe
        with serving(server) as port:
            snap_a_result = []
            t_a = threading.Thread(target=lambda: snap_a_result.append(request(port, '/view/snapshot?window=day')))
            t_a.start()
            try:
                assert paused_a.wait(3)
                clock[0] += 11
                current.update(inst=inst_b, scope=scope_b, key=key_b, subject='Subject B')
                assert request(port, '/view/snapshot?window=day')[0] == 200
                status, _, body = request(port, f'/view/message?window=day&event={key_b}&mode=subject')
                assert status == 200 and json.loads(body)['subject'] == 'Subject B'
            finally:
                release_a.set()
                t_a.join(5)
            assert snap_a_result and snap_a_result[0][0] == 200
            status, _, body = request(port, f'/view/message?window=day&event={key_b}&mode=subject')
            assert status == 200 and json.loads(body)['subject'] == 'Subject B'


def test_inflight_mail_page_survives_same_scope_poll_and_rejects_cross_instance_switch():
    inst_a = '11111111-1111-4111-8111-111111111111'
    inst_b = '22222222-2222-4222-8222-222222222222'
    scope_a, scope_b = 'a' * 32, 'b' * 32
    snap_key_a, page_key_a, snap_key_b = '1' * 32, '2' * 32, '3' * 32
    clock = [3000.0]
    current = {'inst': inst_a, 'scope': scope_a, 'snap_key': snap_key_a, 'subject': 'Page A subject'}
    page_paused = threading.Event()
    page_release = threading.Event()
    pause_next_page = [False]

    def snap_event():
        return {'key': current['snap_key'], 'source': 'Alpha', 'target': 'Beta',
                'kind': 'to', 'count': 1, 'event_at': int(clock[0]) - 5}

    page_event_a = {'key': page_key_a, 'source': 'Alpha', 'target': 'Beta',
                    'kind': 'to', 'count': 1, 'event_at': 2950}

    class Backend(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            inst = current['inst']
            scope = current['scope']
            ev = snap_event()
            if self.path == '/api/agents':
                data = {'scope_mode': 'instance', 'mail_instance_id': inst, 'agents': [
                    {'name': 'Alpha', 'running': True, 'last_active': int(clock[0]) - 5,
                     'mail_instance_id': inst, 'mail_agent_id': 1},
                    {'name': 'Beta', 'running': True, 'last_active': int(clock[0]) - 5,
                     'mail_instance_id': inst, 'mail_agent_id': 2},
                ]}
            elif self.path == '/api/graph?all=1&reader=1':
                data = {'scope_mode': 'instance', 'mail_instance_id': inst,
                        'nodes': [{'name': 'Alpha', 'last_active': int(clock[0]) - 5},
                                  {'name': 'Beta', 'last_active': int(clock[0]) - 5}],
                        'spawn': []}
            elif self.path == '/api/mobile-mail?window=day':
                data = {'scope_mode': 'instance', 'mail_instance_id': inst,
                        'status': 'available', 'window': 'day', 'scope': scope, 'next_cursor': None,
                        'edges': [{'source': 'Alpha', 'target': 'Beta', 'kind': 'to', 'count': 1,
                                   'last_ts': int(clock[0]) - 5}],
                        'events': [ev], 'events_truncated': False, 'edges_truncated': False, 'degraded': False}
            elif self.path.startswith('/api/mobile-mail-page?'):
                # Capture the instance/scope that was active when the page request started.
                page_inst, page_scope = inst, scope
                if pause_next_page[0]:
                    pause_next_page[0] = False
                    page_paused.set()
                    assert page_release.wait(5)
                data = {'scope_mode': 'instance', 'mail_instance_id': page_inst,
                        'status': 'available', 'window': 'day', 'scope': page_scope, 'next_cursor': None,
                        'events': [page_event_a], 'pair': ['Alpha', 'Beta'], 'direction': 'both'}
            elif self.path.startswith('/api/mobile-message?'):
                target_ev = page_event_a if page_key_a in self.path else ev
                data = {'scope_mode': 'instance', 'mail_instance_id': inst,
                        'scope': scope, 'event': target_ev, 'subject': current['subject'], 'importance': 'normal'}
            elif self.path.startswith('/api/mobile-cache-page'):
                data = {'scope_mode': 'instance', 'mail_instance_id': inst,
                        'scope': scope, 'items': [], 'complete': True, 'next_cursor': None}
            else:
                self.send_error(404)
                return
            body = json.dumps(data).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with serving(ThreadingHTTPServer(('127.0.0.1', 0), Backend)) as upstream_port:
        config = relay.Config('owner@example.test', 'https://viewer.example.ts.net:9443', upstream_port=upstream_port)
        server = relay.make_server(config, test_port=0)
        server.mobile_store._swr = False  # Case 1/2 expect synchronous snapshot publication.
        server.mobile_store.clock = lambda: clock[0]
        server.mobile_mail.clock = lambda: clock[0]
        with serving(server) as port:
            # Case 1: Same instance A & same scope A: snapshot #1 -> pause /view/mail ->
            # normal poll publishes snapshot #2 -> resume page -> 200 and its unique event opens 200 (not 410).
            assert request(port, '/view/snapshot?window=day')[0] == 200
            pause_next_page[0] = True
            page_result = []
            worker = threading.Thread(
                target=lambda: page_result.append(request(port, '/view/mail?window=day&a=Alpha&b=Beta&direction=both', timeout=6))
            )
            worker.start()
            try:
                assert page_paused.wait(3)
                clock[0] += 11
                assert request(port, '/view/snapshot?window=day')[0] == 200
            finally:
                page_release.set()
                worker.join(6)
            assert page_result and page_result[0][0] == 200
            assert json.loads(page_result[0][2])['events'][0]['key'] == page_key_a
            status, _, body = request(port, f'/view/message?window=day&event={page_key_a}&mode=subject')
            assert status == 200 and json.loads(body)['subject'] == 'Page A subject'

            # Case 2: Snapshot #2 (A) -> pause /view/mail (upstream captures old A) ->
            # snapshot #3 switches to B -> resume page with old A response -> must fail with 503 (not 200).
            page_paused.clear()
            page_release.clear()
            pause_next_page[0] = True
            stale_page_result = []
            worker2 = threading.Thread(
                target=lambda: stale_page_result.append(request(port, '/view/mail?window=day&a=Alpha&b=Beta&direction=both', timeout=6))
            )
            worker2.start()
            try:
                assert page_paused.wait(3)
                clock[0] += 11
                current.update(inst=inst_b, scope=scope_b, snap_key=snap_key_b, subject='Subject B')
                assert request(port, '/view/snapshot?window=day')[0] == 200
            finally:
                page_release.set()
                worker2.join(6)
            assert stale_page_result and stale_page_result[0][0] == 503
            assert json.loads(stale_page_result[0][2]) == {'error': 'mail_unavailable'}
            # B's issued event remains intact and readable.
            status, _, body = request(port, f'/view/message?window=day&event={snap_key_b}&mode=subject')
            assert status == 200 and json.loads(body)['subject'] == 'Subject B'


def test_inflight_mail_page_rejected_when_new_instance_snapshot_has_mail_503():
    inst_a = '11111111-1111-4111-8111-111111111111'
    inst_b = '22222222-2222-4222-8222-222222222222'
    scope_a = 'a' * 32
    snap_key_a, page_key_a = '1' * 32, '2' * 32
    clock = [4000.0]
    current = {'inst': inst_a, 'mail_503': False}
    page_paused = threading.Event()
    page_release = threading.Event()
    pause_next_page = [False]
    snap_event_a = {'key': snap_key_a, 'source': 'Alpha', 'target': 'Beta',
                    'kind': 'to', 'count': 1, 'event_at': 3995}
    page_event_a = {'key': page_key_a, 'source': 'Alpha', 'target': 'Beta',
                    'kind': 'to', 'count': 1, 'event_at': 3950}

    class Backend(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            inst = current['inst']
            if self.path == '/api/agents':
                data = {'scope_mode': 'instance', 'mail_instance_id': inst, 'agents': [
                    {'name': 'Alpha', 'running': True, 'last_active': int(clock[0]) - 5,
                     'mail_instance_id': inst, 'mail_agent_id': 1},
                    {'name': 'Beta', 'running': True, 'last_active': int(clock[0]) - 5,
                     'mail_instance_id': inst, 'mail_agent_id': 2},
                ]}
            elif self.path == '/api/graph?all=1&reader=1':
                data = {'scope_mode': 'instance', 'mail_instance_id': inst,
                        'nodes': [{'name': 'Alpha', 'last_active': int(clock[0]) - 5},
                                  {'name': 'Beta', 'last_active': int(clock[0]) - 5}],
                        'spawn': []}
            elif self.path == '/api/mobile-mail?window=day':
                if current['mail_503']:
                    body = json.dumps({'status': 'unavailable', 'error': 'mail_unavailable'}).encode()
                    self.send_response(503)
                    self.send_header('Content-Type', 'application/json')
                    self.send_header('Content-Length', str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                data = {'scope_mode': 'instance', 'mail_instance_id': inst,
                        'status': 'available', 'window': 'day', 'scope': scope_a, 'next_cursor': None,
                        'edges': [{'source': 'Alpha', 'target': 'Beta', 'kind': 'to', 'count': 1, 'last_ts': 3995}],
                        'events': [snap_event_a], 'events_truncated': False, 'edges_truncated': False, 'degraded': False}
            elif self.path.startswith('/api/mobile-mail-page?'):
                page_inst = inst
                if pause_next_page[0]:
                    pause_next_page[0] = False
                    page_paused.set()
                    assert page_release.wait(5)
                data = {'scope_mode': 'instance', 'mail_instance_id': page_inst,
                        'status': 'available', 'window': 'day', 'scope': scope_a, 'next_cursor': None,
                        'events': [page_event_a], 'pair': ['Alpha', 'Beta'], 'direction': 'both'}
            elif self.path.startswith('/api/mobile-cache-page'):
                data = {'scope_mode': 'instance', 'mail_instance_id': inst,
                        'scope': scope_a, 'items': [], 'complete': True, 'next_cursor': None}
            else:
                self.send_error(404)
                return
            body = json.dumps(data).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with serving(ThreadingHTTPServer(('127.0.0.1', 0), Backend)) as upstream_port:
        config = relay.Config('owner@example.test', 'https://viewer.example.ts.net:9443', upstream_port=upstream_port)
        server = relay.make_server(config, test_port=0)
        server.mobile_store._swr = False  # Expects synchronous instance-B mail-503 publication.
        server.mobile_store.clock = lambda: clock[0]
        server.mobile_mail.clock = lambda: clock[0]
        with serving(server) as port:
            assert request(port, '/view/snapshot?window=day')[0] == 200
            pause_next_page[0] = True
            page_result = []
            worker = threading.Thread(
                target=lambda: page_result.append(request(port, '/view/mail?window=day&a=Alpha&b=Beta&direction=both', timeout=6))
            )
            worker.start()
            try:
                assert page_paused.wait(3)
                clock[0] += 11
                current.update(inst=inst_b, mail_503=True)
                status, _, snap_body = request(port, '/view/snapshot?window=day')
                assert status == 200
                snap = json.loads(snap_body)
                assert snap['sources']['agents']['status'] == 'available'
                assert snap['sources']['graph']['status'] == 'available'
                assert snap['sources']['mail']['status'] == 'unavailable'
            finally:
                page_release.set()
                worker.join(6)
            assert page_result and page_result[0][0] == 503
            assert json.loads(page_result[0][2]) == {'error': 'mail_unavailable'}


def _push_subscription(suffix='a'):
    import base64
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    key = ec.generate_private_key(ec.SECP256R1())
    b64 = lambda value: base64.urlsafe_b64encode(value).decode().rstrip('=')
    return {
        'endpoint': 'https://fcm.googleapis.com/fcm/send/' + suffix * 40,
        'keys': {
            'auth': b64(b'a' * 16),
            'p256dh': b64(key.public_key().public_bytes(
                serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)),
        },
    }


def _push_post(port, operation, payload, *, timeout=25):
    headers = {
        'Host': 'viewer.example.ts.net:9443',
        'Tailscale-User-Login': 'owner@example.test',
        'Origin': 'https://viewer.example.ts.net:9443',
        'Content-Type': 'application/json',
    }
    con = http.client.HTTPConnection('127.0.0.1', port, timeout=timeout)
    try:
        con.request('POST', '/view/push/' + operation, body=json.dumps(payload).encode(), headers=headers)
        response = con.getresponse()
        return response.status, json.loads(response.read())
    finally:
        con.close()


def test_push_status_skips_slow_agents_and_save_tolerates_8s_agents(tmp_path, monkeypatch):
    monkeypatch.setenv('AGENTSTACK_HOME', str(tmp_path))
    monkeypatch.setattr(relay.mobile_push.importlib.metadata, 'version', lambda pkg: relay.mobile_push.VERSION)
    uuid_str = '4ae7652e-8db9-4382-888b-a2b966981be8'
    release = threading.Event()
    agents_fetches = [0]

    class SlowAgents(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            if self.path != '/api/agents':
                self.send_error(404)
                return
            agents_fetches[0] += 1
            release.wait(8.0)
            body = json.dumps({
                'scope_mode': 'instance',
                'mail_instance_id': uuid_str,
                'agents': [{
                    'name': 'Alpha',
                    'mail_instance_id': uuid_str,
                    'mail_agent_id': 1,
                    'running': True,
                    'act_state': 'wait',
                    'retired': False,
                }],
            }).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except OSError:
                pass

    backend = ThreadingHTTPServer(('127.0.0.1', 0), SlowAgents)
    backend.daemon_threads = True
    try:
        with serving(backend) as upstream_port:
            config = relay.Config(
                'owner@example.test',
                'https://viewer.example.ts.net:9443',
                upstream_port=upstream_port,
                phone_policy_reviewed=True,
                history_enabled=True,
                push_enabled=True,
            )
            server = relay.make_server(config, store=Store(), test_port=0)
            with serving(server) as port:
                sub = _push_subscription('s')
                assert _push_post(port, 'key', {})[0] == 200
                started = time.monotonic()
                status, body = _push_post(port, 'status', {'subscription': sub, 'agent': 'Alpha'})
                elapsed = time.monotonic() - started
                assert status == 200 and elapsed < 1.0 and agents_fetches[0] == 0
                assert body == {'enabled': False, 'reply_needed': True, 'finished': False, 'previews': False}

                save_started = time.monotonic()
                status, body = _push_post(port, 'save', {
                    'subscription': sub,
                    'agent': 'Alpha',
                    'reply_needed': True,
                    'finished': True,
                    'previews': False,
                })
                save_elapsed = time.monotonic() - save_started
                assert status == 200 and agents_fetches[0] == 1 and save_elapsed >= 7.5
                assert body == {'enabled': True, 'reply_needed': True, 'finished': True, 'previews': False}
                release.set()
    finally:
        release.set()


def test_push_roster_timeout_returns_503_and_push_js_explains_busy(tmp_path, monkeypatch):
    from pathlib import Path
    import shutil
    import subprocess

    monkeypatch.setenv('AGENTSTACK_HOME', str(tmp_path))
    monkeypatch.setattr(relay.mobile_push.importlib.metadata, 'version', lambda pkg: relay.mobile_push.VERSION)
    monkeypatch.setattr(relay, 'PUSH_AGENTS_TIMEOUT', 0.2)
    release = threading.Event()

    class HungAgents(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            release.wait(10)

    backend = ThreadingHTTPServer(('127.0.0.1', 0), HungAgents)
    backend.daemon_threads = True
    try:
        with serving(backend) as upstream_port:
            config = relay.Config(
                'owner@example.test',
                'https://viewer.example.ts.net:9443',
                upstream_port=upstream_port,
                phone_policy_reviewed=True,
                history_enabled=True,
                push_enabled=True,
            )
            server = relay.make_server(config, store=Store(), test_port=0)
            with serving(server) as port:
                sub = _push_subscription('t')
                assert _push_post(port, 'key', {})[0] == 200
                status, body = _push_post(port, 'save', {
                    'subscription': sub,
                    'agent': 'Alpha',
                    'reply_needed': True,
                    'finished': True,
                    'previews': False,
                })
                assert status == 503
                assert body == {'error': 'roster_timeout'}
                release.set()
    finally:
        release.set()

    source = (Path(__file__).parents[1] / 'dashboard/mobile/push.js').read_text(encoding='utf-8')
    assert "this mac" not in source.lower()
    assert '25000' in source and 'This computer is busy loading agents. Wait a moment and try again.' in source
    node = shutil.which('node')
    if not node:
        return
    script = r'''
const vm = require('node:vm'), assert = require('node:assert/strict');
const source = SOURCE;
const timeouts = [];
let mode = 'status_abort', sheet = null;
class El {
 constructor(tag){ this.tag = tag; this.children = []; this.dataset = {}; this.attrs = {}; this.classList = { toggle(){}, add(){}, remove(){} }; }
 append(...v){ this.children.push(...v); }
 replaceChildren(...v){ this.children = [...v]; }
 setAttribute(k, v){ this.attrs[k] = v; }
 addEventListener(){}
 showModal(){}
 close(){}
 remove(){}
}
const findMsg = node => {
 if (!node) return '';
 if (node.className === 'push-message') return node.textContent;
 for (const c of node.children || []) { const r = findMsg(c); if (r) return r; }
 return '';
};
const fakeSub = { toJSON: () => ({ endpoint: 'https://fcm.googleapis.com/fcm/send/' + 'a'.repeat(40), keys: { auth: 'a', p256dh: 'b' } }) };
const ctx = {
 isSecureContext: true,
 Notification: { permission: 'granted', requestPermission: async () => 'granted' },
 PushManager: {},
 navigator: { serviceWorker: { getRegistration: async () => ({ pushManager: { getSubscription: async () => fakeSub } }) } },
 document: {
  documentElement: { dataset: {} },
  body: { append(el){ sheet = el; } },
  createElement: t => new El(t),
  createElementNS: (_, t) => new El(t),
  querySelectorAll: () => [],
 },
 AbortController,
 MutationObserver: class { observe(){} },
 setTimeout(fn, ms){ timeouts.push(ms); return 1; },
 clearTimeout(){},
 fetch: async (url) => {
  if (url === '/view/push') {
   if (mode === 'cap_abort') { const e = new Error('aborted'); e.name = 'AbortError'; throw e; }
   return { ok: true, json: async () => ({ available: true }) };
  }
  if (url === '/view/push/status') {
   if (mode === 'status_abort') { const e = new Error('aborted'); e.name = 'AbortError'; throw e; }
   return { ok: false, json: async () => ({ error: 'roster_timeout' }) };
  }
  return { ok: true, json: async () => ({}) };
 },
};
ctx.window = ctx;
vm.runInNewContext(source, ctx);
const settle = async () => { for (let i = 0; i < 10; i++) await new Promise(r => setImmediate(r)); };
(async () => {
 const btn = ctx.OrreryMobilePush.button('Alpha');
 await settle();
 btn.onclick(); await settle();
 assert.equal(findMsg(sheet), 'This computer is busy loading agents. Wait a moment and try again.');
 assert.ok(timeouts.includes(8000) && timeouts.includes(25000));
 mode = 'status_503';
 btn.onclick(); await settle();
 assert.equal(findMsg(sheet), 'This computer is busy loading agents. Wait a moment and try again.');
 mode = 'cap_abort';
 btn.onclick(); await settle();
 assert.equal(findMsg(sheet), 'The request timed out. Try again.');
 console.log('ok');
})().catch(e => { console.error(e); process.exitCode = 1; });
'''.replace('SOURCE', json.dumps(source))
    result = subprocess.run([node, '-'], input=script, text=True, capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == 'ok'


def test_push_tick_uses_live_scope_and_matches_running_agents(tmp_path, monkeypatch):
    """Mobile push polling fetches /api/agents?scope=live and detects the same running agent."""
    monkeypatch.setenv('AGENTSTACK_HOME', str(tmp_path))
    monkeypatch.setattr(relay.mobile_push.importlib.metadata, 'version', lambda pkg: relay.mobile_push.VERSION)
    uuid_str = '4ae7652e-8db9-4382-888b-a2b966981be8'
    paths = []
    state = {'act_state': 'wait'}
    sent = []

    class ScopedAgents(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            paths.append(self.path)
            live_row = {
                'name': 'Alpha', 'mail_instance_id': uuid_str, 'mail_agent_id': 1,
                'running': True, 'act_state': state['act_state'], 'retired': False,
            }
            stopped_row = {
                'name': 'RetiredOne', 'mail_instance_id': uuid_str, 'mail_agent_id': 2,
                'running': False, 'act_state': None, 'retired': True,
            }
            if self.path == '/api/agents?scope=live':
                payload = {'scope_mode': 'instance', 'mail_instance_id': uuid_str,
                           'scope': 'live', 'agents': [live_row]}
            elif self.path == '/api/agents':
                payload = {'scope_mode': 'instance', 'mail_instance_id': uuid_str,
                           'agents': [live_row, stopped_row]}
            elif self.path.startswith('/api/agents/Alpha/conversation'):
                payload = {'events': state.get('events', [])}
            else:
                self.send_error(404)
                return
            body = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    backend = ThreadingHTTPServer(('127.0.0.1', 0), ScopedAgents)
    backend.daemon_threads = True
    try:
        with serving(backend) as upstream_port:
            config = relay.Config(
                'owner@example.test',
                'https://viewer.example.ts.net:9443',
                upstream_port=upstream_port,
                phone_policy_reviewed=True,
                history_enabled=True,
                push_enabled=True,
            )
            events = [{'id': 'e0', 'kind': 'text', 'role': 'assistant', 'text': 'Started.'}]
            srv = relay.make_server(
                config, store=Store(), test_port=0,
                history_client=relay.mobile_push.SimpleNamespace(page=lambda name: {'events': list(events)}),
            )
            srv.mobile_push.stop.set()
            if srv.mobile_push.thread is not None:
                srv.mobile_push.thread.join(2.0)
            srv.mobile_push.stop.clear()
            clock = [1000.0]
            srv.mobile_push.clock = lambda: clock[0]
            srv.mobile_push.demo = lambda: {'supported': True, 'on': False}
            srv.mobile_push.sender = lambda sub, data, *_: (sent.append((sub, data)) or 201)
            with serving(srv) as port:
                sub = _push_subscription('live')
                assert _push_post(port, 'key', {})[0] == 200
                status, _ = _push_post(port, 'save', {
                    'subscription': sub, 'agent': 'Alpha',
                    'reply_needed': True, 'finished': True, 'previews': False,
                })
                assert status == 200
                paths.clear()
                srv.mobile_push.tick()  # initial baseline (wait)
                clock[0] += relay.mobile_push.INTERVAL
                state['act_state'] = 'work'
                srv.mobile_push.tick()  # arm work
                clock[0] += relay.mobile_push.INTERVAL
                events.append({'id': 'e1', 'kind': 'text', 'role': 'assistant', 'text': 'Done.'})
                state['act_state'] = 'wait'
                srv.mobile_push.tick()  # observe transition -> pending
                clock[0] += relay.mobile_push.INTERVAL
                srv.mobile_push.tick()  # deliver pending
                assert '/api/agents?scope=live' in paths
                assert '/api/agents' not in paths
                assert len(sent) == 1 and sent[0][1]['agent'] == 'Alpha'
    finally:
        backend.server_close()


@pytest.mark.parametrize("instance", ["ab" * 16, "12345678-9abc-4def-8123-456789abcdef", "12345678-9ABC-4DEF-8123-456789ABCDEF", "a" * 36, "a" * 32 + "\n"])
def test_mobile_input_mail_identity(instance):
    from dashboard.mobile_input import InputUnavailable, _public_target, request_fields

    valid = instance in ("ab" * 16, "12345678-9abc-4def-8123-456789abcdef")
    ref = dict(name="QuietBohr", mail_agent_id=7, mail_instance_id=instance)
    payload = dict(ref, epoch="a" * 32)
    assert request_fields("targets", payload, instance_identity=True) is valid
    assert request_fields("session", dict(payload, action="view")) is valid
    assert not request_fields("session", dict(payload, action="view", epoch="12345678-9abc-4def-8123-456789abcdef"))
    target = dict(ref, pane_label="sample", choice="a" * 64, revision="b" * 64)
    if valid:
        assert _public_target(target, instance_identity=True) == target
    else:
        with pytest.raises(InputUnavailable):
            _public_target(target, instance_identity=True)


@pytest.mark.parametrize(
    ('api', 'supported', 'extra', 'valid', 'expected_flag'),
    [
        (31, 'legacy-managed-pane', {'instance_identity': True}, True, True),
        (31, 'legacy-managed-pane', {}, True, False),
        (31, 'legacy-managed-pane', {'instance_identity': False}, False, False),
        (31, 'legacy-managed-pane', {'instance_identity': 1}, False, False),
        (31, 'legacy-managed-pane', {'instance_identity': 'true'}, False, False),
        (31, 'legacy-managed-pane', {'instance_identity': None}, False, False),
        (34, 'fresh-managed-pane', {}, False, False),
        (34, 'fresh-managed-pane', {'instance_identity': True}, False, False),
        (34, 'fresh-managed-pane', {'instance_identity': False}, False, False),
    ],
)
def test_legacy_instance_identity_capability_matrix(api, supported, extra, valid, expected_flag):
    from dashboard.mobile_input import CONTRACT, INSTANCE_IDENTITY_HEADER, InputClient, InputUnavailable

    seen_headers = []

    class Adapter(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            seen_headers.append(self.headers.get_all(INSTANCE_IDENTITY_HEADER, []))
            _ = self.rfile.read(int(self.headers['Content-Length']))
            body = json.dumps({
                'contract': CONTRACT,
                'api': api,
                'supported': supported,
                'enabled': True,
                'ack': 'tmux-command-accepted',
                'epoch': 'a' * 32,
                **extra,
            }).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with serving(ThreadingHTTPServer(('127.0.0.1', 0), Adapter)) as port:
        client = InputClient(port, 'fixture@example.invalid')
        if valid:
            cap = client.call('capability')
            assert client.instance_identity is expected_flag
            assert cap.get('instance_identity', False) is expected_flag
        else:
            with pytest.raises(InputUnavailable, match='input_capability_incompatible'):
                client.call('capability')
            assert client.instance_identity is False
        assert seen_headers == [['1']]


@pytest.mark.parametrize('instance_id', ['01234567-89ab-cdef-0123-456789abcdef', 'a' * 32])
def test_legacy_instance_identity_relay_and_client_end_to_end(instance_id):
    from dashboard.mobile_input import CONTRACT, INSTANCE_IDENTITY_HEADER, InputClient

    epoch = 'b' * 32
    strict_choice = 'c' * 64
    legacy_choice_1 = 'd' * 64
    legacy_choice_2 = 'e' * 64
    revision = 'f' * 64
    strict_intent = '1' * 64
    legacy_intent = '2' * 64
    confirmation = '3' * 64
    ref = {'mail_instance_id': instance_id, 'mail_agent_id': 17}
    calls = []

    class Adapter(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            operation = self.path.rsplit('/', 1)[-1]
            payload = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            identity_hdr = self.headers.get_all(INSTANCE_IDENTITY_HEADER, [])
            calls.append((operation, identity_hdr, payload))
            strict_bound = (
                (operation == 'targets' and 'mail_instance_id' in payload)
                or (operation in {'preview', 'prepare', 'keys', 'interrupt', 'image', 'file'}
                    and payload.get('choice') == strict_choice)
                or (operation in {'commit', 'status', 'cancel'} and payload.get('intent') == strict_intent)
            )
            if strict_bound and identity_hdr != ['1']:
                body = json.dumps({'error': 'input_unavailable'}).encode()
                self.send_response(403)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Cache-Control', 'no-store')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            target_base = {'name': 'FixtureAlpha', 'pane_label': 'Window 0 · pane 0'}
            if operation == 'capability':
                value = {
                    'contract': CONTRACT, 'api': 31, 'supported': 'legacy-managed-pane',
                    'enabled': True, 'ack': 'tmux-command-accepted', 'epoch': epoch,
                    **({'instance_identity': True} if identity_hdr == ['1'] else {}),
                }
            elif operation == 'targets':
                if 'mail_instance_id' in payload:
                    value = {
                        'contract': CONTRACT, 'epoch': epoch, 'truncated': False,
                        'targets': [{**target_base, 'choice': strict_choice, **ref}],
                    }
                else:
                    value = {
                        'contract': CONTRACT, 'epoch': epoch, 'truncated': False,
                        'targets': [
                            {**target_base, 'choice': legacy_choice_1},
                            {'name': 'FixtureAlpha', 'pane_label': 'Window 0 · pane 1', 'choice': legacy_choice_2},
                        ],
                    }
            elif operation == 'preview':
                choice = payload['choice']
                target = {**target_base, 'choice': choice, 'revision': revision,
                          **(ref if choice == strict_choice else {})}
                value = {
                    'contract': CONTRACT, 'epoch': epoch, 'target': target,
                    'text': '❯ ', 'truncated': False, 'controls_removed': False,
                    'observed_at': 1700000000, 'max_lines': 200, 'max_bytes': 16384,
                }
            elif operation == 'prepare':
                choice = payload['choice']
                intent = strict_intent if choice == strict_choice else legacy_intent
                target = {**target_base, 'choice': choice, 'revision': revision,
                          **(ref if choice == strict_choice else {})}
                value = {
                    'contract': CONTRACT, 'epoch': epoch, 'target': target,
                    'intent': intent, 'confirmation': confirmation, 'expires_in': 30,
                    'state': 'prepared', 'text': payload['text'],
                }
            elif operation in {'commit', 'status', 'cancel'}:
                intent = payload['intent']
                choice = strict_choice if intent == strict_intent else legacy_choice_1
                target = {**target_base, 'choice': choice, 'revision': revision,
                          **(ref if intent == strict_intent else {})}
                state = 'cancelled' if operation == 'cancel' else 'accepted'
                value = {'contract': CONTRACT, 'epoch': epoch, 'target': target, 'intent': intent, 'state': state}
            elif operation == 'keys':
                choice = payload['choice']
                target = {**target_base, 'choice': choice, 'revision': revision,
                          **(ref if choice == strict_choice else {})}
                value = {'contract': CONTRACT, 'epoch': epoch, 'target': target, 'state': 'accepted', 'key': payload['key']}
            elif operation == 'interrupt':
                choice = payload['choice']
                target = {**target_base, 'choice': choice, 'revision': revision,
                          **(ref if choice == strict_choice else {})}
                value = {'contract': CONTRACT, 'epoch': epoch, 'target': target, 'state': 'accepted'}
            elif operation in {'image', 'file'}:
                choice = payload['choice']
                target = {**target_base, 'choice': choice, 'revision': revision,
                          **(ref if choice == strict_choice else {})}
                value = {'contract': CONTRACT, 'epoch': epoch, 'target': target, 'enabled': True}
            elif operation == 'queue':
                value = {'contract': CONTRACT, 'epoch': epoch, 'state': 'accepted'}
            else:
                raise AssertionError(f'unexpected op {operation}')

            body = json.dumps(value).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    with serving(ThreadingHTTPServer(('127.0.0.1', 0), Adapter)) as adapter_port:
        cfg = relay.Config('owner@example.test', 'https://viewer.example.ts.net:9443',
                           input_enabled=True, phone_policy_reviewed=True)
        client = InputClient(adapter_port, cfg.owner_login)
        srv = relay.make_server(cfg, store=Store(), input_client=client, test_port=0)
        with serving(srv) as port:
            base = {'Host': 'viewer.example.ts.net:9443', 'Tailscale-User-Login': 'owner@example.test',
                    'Origin': 'https://viewer.example.ts.net:9443', 'Content-Type': 'application/json'}

            def interact(operation='', payload=None, *, identity_hdr=None):
                hdrs = dict(base)
                if identity_hdr is not None:
                    hdrs[INSTANCE_IDENTITY_HEADER] = identity_hdr
                con = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
                try:
                    path = '/view/terminal' + ('/' + operation if operation else '')
                    con.request('POST' if operation else 'GET', path,
                                body=json.dumps(payload) if operation else None, headers=hdrs)
                    resp = con.getresponse()
                    return resp.status, json.loads(resp.read())
                finally:
                    con.close()

            # 1. Legacy GET /view/terminal without opt-in header keeps legacy shape without instance_identity.
            st, cap_plain = interact('')
            assert st == 200 and cap_plain['api'] == 31 and 'instance_identity' not in cap_plain
            assert client.instance_identity is True

            # 2. Opt-in GET /view/terminal returns instance_identity=True; invalid header value is 400.
            st, cap_opt = interact('', identity_hdr='1')
            assert st == 200 and cap_opt['api'] == 31 and cap_opt['instance_identity'] is True
            assert interact('', identity_hdr='0')[0] == 400

            # 3. Session operation never allows X-ORRERY-Mobile-Instance-Identity: 1.
            assert interact('session', {'epoch': epoch, 'action': 'view', 'name': 'FixtureAlpha'}, identity_hdr='1')[0] == 400

            # 4. Strict targets without opt-in header is refused on legacy.
            assert interact('targets', {'epoch': epoch, 'name': 'FixtureAlpha', **ref})[0] == 400
            assert interact('targets', {'epoch': epoch, 'name': 'FixtureAlpha', **ref}, identity_hdr='0')[0] == 400

            # 5. Strict targets with opt-in header succeeds and binds the strict choice.
            st, t_strict = interact('targets', {'epoch': epoch, 'name': 'FixtureAlpha', **ref}, identity_hdr='1')
            assert st == 200 and len(t_strict['targets']) == 1
            assert t_strict['targets'][0]['mail_instance_id'] == instance_id
            assert t_strict['targets'][0]['mail_agent_id'] == 17

            # 6. Normal legacy (mobile.js) multi-pane targets without IDs succeeds concurrently without clobbering.
            st, t_legacy = interact('targets', {'epoch': epoch, 'name': 'FixtureAlpha'})
            assert st == 200 and len(t_legacy['targets']) == 2
            assert all('mail_instance_id' not in t and 'mail_agent_id' not in t for t in t_legacy['targets'])

            # Re-reading capability without opt-in header (e.g., mobile.js or spawn) preserves instance_identity=True.
            st, cap_plain_again = interact('')
            assert st == 200 and 'instance_identity' not in cap_plain_again
            assert client.instance_identity is True

            # 7. cockpit.html does NOT send X-ORRERY-Mobile-Instance-Identity on preview/prepare/commit;
            #    InputClient still adds it to bridge and verifies target IDs end-to-end.
            st, prev = interact('preview', {'epoch': epoch, 'choice': strict_choice})
            assert st == 200 and prev['target']['mail_instance_id'] == instance_id and prev['target']['mail_agent_id'] == 17

            st, prep = interact('prepare', {'epoch': epoch, 'choice': strict_choice, 'revision': revision, 'text': 'hello'})
            assert st == 200 and prep['target']['mail_instance_id'] == instance_id and prep['target']['mail_agent_id'] == 17

            st, comm = interact('commit', {'epoch': epoch, 'intent': strict_intent, 'confirmation': confirmation})
            assert st == 200 and comm['state'] == 'accepted'
            assert comm['target']['mail_instance_id'] == instance_id and comm['target']['mail_agent_id'] == 17

            for op, body in (
                ('status', {'epoch': epoch, 'intent': strict_intent}),
                ('cancel', {'epoch': epoch, 'intent': strict_intent}),
                ('keys', {'epoch': epoch, 'choice': strict_choice, 'revision': revision, 'key': 'enter'}),
                ('interrupt', {'epoch': epoch, 'choice': strict_choice, 'revision': revision}),
                ('image', {'epoch': epoch, 'choice': strict_choice, 'revision': revision, 'image': None}),
                ('file', {'epoch': epoch, 'choice': strict_choice, 'revision': revision, 'file': None}),
                ('queue', {'epoch': epoch, 'action': 'queue', 'choice': strict_choice, 'revision': revision, 'text': 'hi'}),
            ):
                st, res = interact(op, body)
                assert st == 200, f'{op} failed: {res}'
                if 'target' in res:
                    assert res['target']['mail_instance_id'] == instance_id
                    assert res['target']['mail_agent_id'] == 17

            # 8. Normal legacy flow on legacy_choice_1 works without IDs and without sending opt-in header.
            st, prev_l = interact('preview', {'epoch': epoch, 'choice': legacy_choice_1})
            assert st == 200 and 'mail_instance_id' not in prev_l['target']
            st, prep_l = interact('prepare', {'epoch': epoch, 'choice': legacy_choice_1, 'revision': revision, 'text': 'mobile'})
            assert st == 200 and 'mail_instance_id' not in prep_l['target']
            st, comm_l = interact('commit', {'epoch': epoch, 'intent': legacy_intent, 'confirmation': confirmation})
            assert st == 200 and comm_l['state'] == 'accepted' and 'mail_instance_id' not in comm_l['target']

    # Verify Adapter received X-ORRERY-Mobile-Instance-Identity: 1 on strict ops and NOT on normal legacy targets/preview/prepare/commit.
    strict_calls = [c for c in calls if c[0] != 'capability' and (
        c[2].get('choice') == strict_choice or c[2].get('intent') == strict_intent or 'mail_instance_id' in c[2]
    )]
    legacy_calls = [c for c in calls if c[0] != 'capability' and c not in strict_calls]
    assert strict_calls and all(hdr == ['1'] for _, hdr, _ in strict_calls)
    assert legacy_calls and all(hdr == [] for _, hdr, _ in legacy_calls)


@pytest.mark.parametrize(
    'case',
    [
        'old_bridge_ignores_header',
        'unmigrated_legacy_rejects_targets_ids',
        'targets_missing_one_field',
        'targets_invalid_agent_id',
        'targets_uppercase_uuid',
        'targets_response_missing_ids',
        'targets_response_mismatched_instance',
        'targets_response_mismatched_agent',
        'normal_targets_unexpected_ids',
        'preview_missing_ids',
        'preview_mismatched_ids',
        'prepare_mismatched_ids',
        'commit_mismatched_ids',
        'keys_mismatched_ids',
        'interrupt_mismatched_ids',
        'image_mismatched_ids',
        'file_mismatched_ids',
        'normal_preview_unexpected_ids',
    ],
)
def test_legacy_instance_identity_fail_closed_validation(case):
    from dashboard.mobile_input import CONTRACT, InputClient, InputUnavailable

    epoch = 'a' * 32
    choice = 'b' * 64
    revision = 'c' * 64
    intent = 'd' * 64
    confirmation = 'e' * 64
    inst = '01234567-89ab-cdef-0123-456789abcdef'
    ref = {'mail_instance_id': inst, 'mail_agent_id': 7}
    other_ref = {'mail_instance_id': inst, 'mail_agent_id': 8}
    base_target = {'name': 'Alpha', 'pane_label': 'Window 0 · pane 0', 'choice': choice}

    client = InputClient(1, 'fixture@example.invalid')
    calls = []

    def respond(operation, data, **kwargs):
        payload = json.loads(data)
        calls.append((operation, payload, kwargs))
        if operation == 'capability':
            extra = {} if case in {'old_bridge_ignores_header', 'unmigrated_legacy_rejects_targets_ids'} else {'instance_identity': True}
            return {'contract': CONTRACT, 'api': 31, 'supported': 'legacy-managed-pane',
                    'enabled': True, 'ack': 'tmux-command-accepted', 'epoch': epoch, **extra}
        if operation == 'targets':
            if case == 'targets_response_missing_ids':
                t = dict(base_target)
            elif case == 'targets_response_mismatched_instance':
                t = {**base_target, 'mail_instance_id': 'f' * 32, 'mail_agent_id': 7}
            elif case == 'targets_response_mismatched_agent':
                t = {**base_target, **other_ref}
            elif case == 'normal_targets_unexpected_ids':
                t = {**base_target, **ref}
            elif case in {'normal_preview_unexpected_ids', 'old_bridge_ignores_header'}:
                t = dict(base_target)
            else:
                t = {**base_target, **ref}
            return {'contract': CONTRACT, 'epoch': epoch, 'truncated': False, 'targets': [t]}
        if operation == 'preview':
            if case == 'preview_missing_ids':
                t = {**base_target, 'revision': revision}
            elif case == 'preview_mismatched_ids':
                t = {**base_target, 'revision': revision, **other_ref}
            elif case == 'normal_preview_unexpected_ids':
                t = {**base_target, 'revision': revision, **ref}
            else:
                t = {**base_target, 'revision': revision, **ref}
            return {'contract': CONTRACT, 'epoch': epoch, 'target': t, 'text': 'ok',
                    'truncated': False, 'controls_removed': False, 'observed_at': 1,
                    'max_lines': 200, 'max_bytes': 16384}
        if operation == 'prepare':
            t = {**base_target, 'revision': revision, **(other_ref if case == 'prepare_mismatched_ids' else ref)}
            return {'contract': CONTRACT, 'epoch': epoch, 'target': t, 'intent': intent,
                    'confirmation': confirmation, 'expires_in': 30, 'state': 'prepared', 'text': payload['text']}
        if operation == 'commit':
            t = {**base_target, 'revision': revision, **(other_ref if case == 'commit_mismatched_ids' else ref)}
            return {'contract': CONTRACT, 'epoch': epoch, 'target': t, 'intent': intent, 'state': 'accepted'}
        if operation == 'keys':
            t = {**base_target, 'revision': revision, **(other_ref if case == 'keys_mismatched_ids' else ref)}
            return {'contract': CONTRACT, 'epoch': epoch, 'target': t, 'state': 'accepted', 'key': payload['key']}
        if operation == 'interrupt':
            t = {**base_target, 'revision': revision, **(other_ref if case == 'interrupt_mismatched_ids' else ref)}
            return {'contract': CONTRACT, 'epoch': epoch, 'target': t, 'state': 'accepted'}
        if operation in {'image', 'file'}:
            t = {**base_target, 'revision': revision, **(other_ref if case == f'{operation}_mismatched_ids' else ref)}
            return {'contract': CONTRACT, 'epoch': epoch, 'target': t, 'enabled': True}
        raise AssertionError(operation)

    client._post = respond
    cap = client.call('capability', instance_identity=True)
    assert cap['epoch'] == epoch

    if case == 'old_bridge_ignores_header':
        assert client.instance_identity is False
        assert client.call('targets', {'epoch': epoch, 'name': 'Alpha'})['targets'][0]['choice'] == choice
        return
    if case == 'unmigrated_legacy_rejects_targets_ids':
        assert client.instance_identity is False
        with pytest.raises(InputUnavailable, match='input_request_invalid'):
            client.call('targets', {'epoch': epoch, 'name': 'Alpha', **ref})
        assert len(calls) == 1
        return
    if case in {'targets_missing_one_field', 'targets_invalid_agent_id', 'targets_uppercase_uuid'}:
        bad = {'epoch': epoch, 'name': 'Alpha', **ref}
        if case == 'targets_missing_one_field':
            del bad['mail_agent_id']
        elif case == 'targets_invalid_agent_id':
            bad['mail_agent_id'] = 0
        else:
            bad['mail_instance_id'] = inst.upper()
        with pytest.raises(InputUnavailable, match='input_request_invalid'):
            client.call('targets', bad)
        if case == 'targets_invalid_agent_id':
            with pytest.raises(InputUnavailable, match='input_request_invalid'):
                client.call('targets', {'epoch': epoch, 'name': 'Alpha', 'mail_instance_id': inst, 'mail_agent_id': True})
        assert len(calls) == 1
        return
    if case in {'targets_response_missing_ids', 'targets_response_mismatched_instance', 'targets_response_mismatched_agent'}:
        with pytest.raises(InputUnavailable, match='input_response_invalid'):
            client.call('targets', {'epoch': epoch, 'name': 'Alpha', **ref})
        return
    if case == 'normal_targets_unexpected_ids':
        with pytest.raises(InputUnavailable, match='input_response_invalid'):
            client.call('targets', {'epoch': epoch, 'name': 'Alpha'})
        return
    if case == 'normal_preview_unexpected_ids':
        client.call('targets', {'epoch': epoch, 'name': 'Alpha'})
        with pytest.raises(InputUnavailable, match='input_response_invalid'):
            client.call('preview', {'epoch': epoch, 'choice': choice})
        return

    client.call('targets', {'epoch': epoch, 'name': 'Alpha', **ref})
    if case in {'preview_missing_ids', 'preview_mismatched_ids'}:
        with pytest.raises(InputUnavailable, match='input_response_invalid'):
            client.call('preview', {'epoch': epoch, 'choice': choice})
        return
    client.call('preview', {'epoch': epoch, 'choice': choice})
    if case == 'prepare_mismatched_ids':
        with pytest.raises(InputUnavailable, match='input_response_invalid'):
            client.call('prepare', {'epoch': epoch, 'choice': choice, 'revision': revision, 'text': 'hi'})
        return
    if case == 'keys_mismatched_ids':
        with pytest.raises(InputUnavailable, match='input_response_invalid'):
            client.call('keys', {'epoch': epoch, 'choice': choice, 'revision': revision, 'key': 'enter'})
        return
    if case == 'interrupt_mismatched_ids':
        with pytest.raises(InputUnavailable, match='input_response_invalid'):
            client.call('interrupt', {'epoch': epoch, 'choice': choice, 'revision': revision})
        return
    if case in {'image_mismatched_ids', 'file_mismatched_ids'}:
        op = case.split('_', 1)[0]
        with pytest.raises(InputUnavailable, match='input_response_invalid'):
            client.call(op, {'epoch': epoch, 'choice': choice, 'revision': revision, op: None})
        return
    client.call('prepare', {'epoch': epoch, 'choice': choice, 'revision': revision, 'text': 'hi'})
    if case == 'commit_mismatched_ids':
        with pytest.raises(InputUnavailable, match='input_response_invalid'):
            client.call('commit', {'epoch': epoch, 'intent': intent, 'confirmation': confirmation})
        return
    raise AssertionError(f'unhandled case {case}')


def test_legacy_instance_identity_omission_recovery_preserves_bindings():
    from dashboard.mobile_input import CONTRACT, InputClient

    epoch = 'a' * 32
    strict_choice = 'b' * 64
    legacy_choice = 'c' * 64
    revision = 'd' * 64
    strict_intent = '1' * 64
    legacy_intent = '2' * 64
    confirmation = '3' * 64
    ref = {'mail_instance_id': '01234567-89ab-cdef-0123-456789abcdef', 'mail_agent_id': 7}
    cap_has_identity = [True]

    client = InputClient(1, 'fixture@example.invalid')

    def respond(operation, data, **kwargs):
        payload = json.loads(data)
        if operation == 'capability':
            return {
                'contract': CONTRACT, 'api': 31, 'supported': 'legacy-managed-pane',
                'enabled': True, 'ack': 'tmux-command-accepted', 'epoch': epoch,
                **({'instance_identity': True} if cap_has_identity[0] else {}),
            }
        if operation == 'targets':
            if 'mail_instance_id' in payload:
                return {'contract': CONTRACT, 'epoch': epoch, 'truncated': False,
                        'targets': [{'name': 'Alpha', 'pane_label': 'Window 0 · pane 0', 'choice': strict_choice, **ref}]}
            return {'contract': CONTRACT, 'epoch': epoch, 'truncated': False,
                    'targets': [{'name': 'Alpha', 'pane_label': 'Window 0 · pane 1', 'choice': legacy_choice}]}
        if operation == 'preview':
            choice = payload['choice']
            target = {'name': 'Alpha', 'pane_label': 'Window 0 · pane 0', 'choice': choice, 'revision': revision,
                      **(ref if choice == strict_choice else {})}
            return {'contract': CONTRACT, 'epoch': epoch, 'target': target, 'text': 'ok',
                    'truncated': False, 'controls_removed': False, 'observed_at': 1,
                    'max_lines': 200, 'max_bytes': 16384}
        if operation == 'prepare':
            choice = payload['choice']
            intent = strict_intent if choice == strict_choice else legacy_intent
            target = {'name': 'Alpha', 'pane_label': 'Window 0 · pane 0', 'choice': choice, 'revision': revision,
                      **(ref if choice == strict_choice else {})}
            return {'contract': CONTRACT, 'epoch': epoch, 'target': target, 'intent': intent,
                    'confirmation': confirmation, 'expires_in': 30, 'state': 'prepared', 'text': payload['text']}
        if operation in {'commit', 'status'}:
            intent = payload['intent']
            choice = strict_choice if intent == strict_intent else legacy_choice
            target = {'name': 'Alpha', 'pane_label': 'Window 0 · pane 0', 'choice': choice, 'revision': revision,
                      **(ref if intent == strict_intent else {})}
            return {'contract': CONTRACT, 'epoch': epoch, 'target': target, 'intent': intent, 'state': 'accepted'}
        raise AssertionError(operation)

    client._post = respond
    client.call('capability')
    client.call('targets', {'epoch': epoch, 'name': 'Alpha', **ref})
    client.call('targets', {'epoch': epoch, 'name': 'Alpha'})
    client.call('preview', {'epoch': epoch, 'choice': strict_choice})
    client.call('preview', {'epoch': epoch, 'choice': legacy_choice})
    client.call('prepare', {'epoch': epoch, 'choice': strict_choice, 'revision': revision, 'text': 'strict'})
    client.call('prepare', {'epoch': epoch, 'choice': legacy_choice, 'revision': revision, 'text': 'legacy'})

    # Temporary capability omission in the same epoch must not clear existing bindings.
    cap_has_identity[0] = False
    client.call('capability')
    assert client.instance_identity is False
    assert strict_choice in client.identity_targets and legacy_choice in client.identity_targets
    assert strict_intent in client.identity_intents and legacy_intent in client.identity_intents

    # Recovery restores instance_identity and commit/status succeed for both strict and legacy intents.
    cap_has_identity[0] = True
    client.call('capability')
    assert client.instance_identity is True
    comm = client.call('commit', {'epoch': epoch, 'intent': strict_intent, 'confirmation': confirmation})
    assert comm['state'] == 'accepted' and comm['target']['mail_agent_id'] == 7
    st = client.call('status', {'epoch': epoch, 'intent': strict_intent})
    assert st['state'] == 'accepted' and st['target']['mail_instance_id'] == ref['mail_instance_id']
    comm_leg = client.call('commit', {'epoch': epoch, 'intent': legacy_intent, 'confirmation': confirmation})
    assert comm_leg['state'] == 'accepted' and 'mail_instance_id' not in comm_leg['target']


def test_legacy_instance_identity_capacity_rejects_new_without_eviction():
    from dashboard.mobile_input import CONTRACT, InputClient, InputUnavailable

    epoch = 'a' * 32
    revision = 'b' * 64
    confirmation = 'c' * 64
    ref = {'mail_instance_id': '01234567-89ab-cdef-0123-456789abcdef', 'mail_agent_id': 7}
    client = InputClient(1, 'fixture@example.invalid')
    next_choice = [None]
    next_intent = [None]
    post_calls = []

    def respond(operation, data, **kwargs):
        payload = json.loads(data)
        post_calls.append(operation)
        if operation == 'capability':
            return {'contract': CONTRACT, 'api': 31, 'supported': 'legacy-managed-pane',
                    'enabled': True, 'ack': 'tmux-command-accepted', 'epoch': epoch, 'instance_identity': True}
        if operation == 'targets':
            c = next_choice[0]
            return {'contract': CONTRACT, 'epoch': epoch, 'truncated': False,
                    'targets': [{'name': 'Alpha', 'pane_label': 'Window 0 · pane 0', 'choice': c,
                                 **(ref if 'mail_instance_id' in payload else {})}]}
        if operation == 'preview':
            c = payload['choice']
            return {'contract': CONTRACT, 'epoch': epoch,
                    'target': {'name': 'Alpha', 'pane_label': 'Window 0 · pane 0', 'choice': c, 'revision': revision, **ref},
                    'text': 'ok', 'truncated': False, 'controls_removed': False, 'observed_at': 1,
                    'max_lines': 200, 'max_bytes': 16384}
        if operation == 'prepare':
            c = payload['choice']
            return {'contract': CONTRACT, 'epoch': epoch,
                    'target': {'name': 'Alpha', 'pane_label': 'Window 0 · pane 0', 'choice': c, 'revision': revision, **ref},
                    'intent': next_intent[0], 'confirmation': confirmation, 'expires_in': 30,
                    'state': 'prepared', 'text': payload['text']}
        if operation == 'commit':
            return {'contract': CONTRACT, 'epoch': epoch,
                    'target': {'name': 'Alpha', 'pane_label': 'Window 0 · pane 0', 'choice': f'{0:064x}', 'revision': revision, **ref},
                    'intent': payload['intent'], 'state': 'accepted'}
        raise AssertionError(operation)

    client._post = respond
    client.call('capability')

    for i in range(256):
        next_choice[0] = f'{i:064x}'
        if i == 255:
            client.call('targets', {'epoch': epoch, 'name': 'Alpha'})
        else:
            client.call('targets', {'epoch': epoch, 'name': 'Alpha', **ref})
    assert len(client.identity_targets) == 256

    # 257th new choice is refused; existing 0th and 255th entries remain untouched (no FIFO eviction).
    next_choice[0] = f'{256:064x}'
    with pytest.raises(InputUnavailable, match='input_capacity'):
        client.call('targets', {'epoch': epoch, 'name': 'Alpha', **ref})
    assert f'{256:064x}' not in client.identity_targets
    assert len(client.identity_targets) == 256
    assert f'{0:064x}' in client.identity_targets and f'{255:064x}' in client.identity_targets

    # Repeating an existing choice at capacity still succeeds.
    next_choice[0] = f'{0:064x}'
    assert client.call('targets', {'epoch': epoch, 'name': 'Alpha', **ref})['targets'][0]['choice'] == f'{0:064x}'
    assert client.call('preview', {'epoch': epoch, 'choice': f'{0:064x}'})['target']['choice'] == f'{0:064x}'

    for i in range(256):
        next_intent[0] = f'{i:064x}'
        client.call('prepare', {'epoch': epoch, 'choice': f'{0:064x}', 'revision': revision, 'text': f'msg-{i}'})
    assert len(client.identity_intents) == 256

    # 257th new prepare is refused before calling _post; existing 0th and 255th intents remain intact.
    before_calls = len(post_calls)
    next_intent[0] = f'{256:064x}'
    with pytest.raises(InputUnavailable, match='input_capacity'):
        client.call('prepare', {'epoch': epoch, 'choice': f'{0:064x}', 'revision': revision, 'text': 'overflow'})
    assert len(post_calls) == before_calls
    assert f'{256:064x}' not in client.identity_intents
    assert len(client.identity_intents) == 256
    assert client.call('commit', {'epoch': epoch, 'intent': f'{0:064x}', 'confirmation': confirmation})['state'] == 'accepted'


def test_legacy_instance_identity_unregistered_choice_and_intent_zero_sends():
    from dashboard.mobile_input import CONTRACT, InputClient, InputUnavailable

    epoch = 'a' * 32
    leg_choice = 'b' * 64
    unknown_choice = 'c' * 64
    revision = 'd' * 64
    leg_intent = 'e' * 64
    unknown_intent = 'f' * 64
    confirmation = '1' * 64

    client = InputClient(1, 'fixture@example.invalid')
    sent = []

    def respond(operation, data, **kwargs):
        payload = json.loads(data)
        sent.append(operation)
        if operation == 'capability':
            return {'contract': CONTRACT, 'api': 31, 'supported': 'legacy-managed-pane',
                    'enabled': True, 'ack': 'tmux-command-accepted', 'epoch': epoch, 'instance_identity': True}
        if operation == 'targets':
            return {'contract': CONTRACT, 'epoch': epoch, 'truncated': False,
                    'targets': [{'name': 'Alpha', 'pane_label': 'Window 0 · pane 0', 'choice': leg_choice}]}
        if operation == 'preview':
            return {'contract': CONTRACT, 'epoch': epoch,
                    'target': {'name': 'Alpha', 'pane_label': 'Window 0 · pane 0', 'choice': leg_choice, 'revision': revision},
                    'text': 'ok', 'truncated': False, 'controls_removed': False, 'observed_at': 1,
                    'max_lines': 200, 'max_bytes': 16384}
        if operation == 'prepare':
            return {'contract': CONTRACT, 'epoch': epoch,
                    'target': {'name': 'Alpha', 'pane_label': 'Window 0 · pane 0', 'choice': leg_choice, 'revision': revision},
                    'intent': leg_intent, 'confirmation': confirmation, 'expires_in': 30,
                    'state': 'prepared', 'text': payload['text']}
        if operation == 'commit':
            return {'contract': CONTRACT, 'epoch': epoch,
                    'target': {'name': 'Alpha', 'pane_label': 'Window 0 · pane 0', 'choice': leg_choice, 'revision': revision},
                    'intent': leg_intent, 'state': 'accepted'}
        raise AssertionError(operation)

    client._post = respond
    client.call('capability')
    client.call('targets', {'epoch': epoch, 'name': 'Alpha'})
    sent.clear()

    # Unregistered choice must fail closed before _post (0 actual sends).
    for op, extra in (
        ('preview', {}),
        ('prepare', {'revision': revision, 'text': 'hi'}),
        ('keys', {'revision': revision, 'key': 'enter'}),
        ('interrupt', {'revision': revision}),
        ('image', {'revision': revision, 'image': None}),
        ('file', {'revision': revision, 'file': None}),
        ('queue', {'action': 'queue', 'revision': revision, 'text': 'hi'}),
    ):
        with pytest.raises(InputUnavailable, match='input_choice_unavailable'):
            client.call(op, {'epoch': epoch, 'choice': unknown_choice, **extra})
    assert sent == []

    # Unregistered intent must fail closed before _post (0 actual sends).
    for op, extra in (
        ('commit', {'confirmation': confirmation}),
        ('cancel', {}),
        ('status', {}),
    ):
        with pytest.raises(InputUnavailable, match='input_intent_unavailable'):
            client.call(op, {'epoch': epoch, 'intent': unknown_intent, **extra})
    assert sent == []

    # Registered normal legacy choice (sentinel) still works end-to-end without IDs.
    assert client.call('preview', {'epoch': epoch, 'choice': leg_choice})['target']['choice'] == leg_choice
    assert client.call('prepare', {'epoch': epoch, 'choice': leg_choice, 'revision': revision, 'text': 'hi'})['intent'] == leg_intent
    assert client.call('commit', {'epoch': epoch, 'intent': leg_intent, 'confirmation': confirmation})['state'] == 'accepted'


def test_legacy_instance_identity_late_capability_does_not_rollback():
    from dashboard.mobile_input import CONTRACT, InputClient, InputUnavailable

    epoch_1 = '1' * 32
    epoch_2 = '2' * 32
    choice_2 = 'b' * 64
    revision_2 = 'c' * 64
    intent_2 = 'd' * 64
    confirmation = 'e' * 64
    ref = {'mail_instance_id': '01234567-89ab-cdef-0123-456789abcdef', 'mail_agent_id': 9}

    client = InputClient(1, 'fixture@example.invalid')
    slow_started = threading.Event()
    slow_release = threading.Event()
    phase = ['slow_diff_epoch']

    def respond(operation, data, **kwargs):
        payload = json.loads(data)
        if operation == 'capability':
            if phase[0] == 'slow_diff_epoch':
                phase[0] = 'fast'
                slow_started.set()
                assert slow_release.wait(3)
                # Old capability arrives late without instance_identity and with old epoch.
                return {'contract': CONTRACT, 'api': 31, 'supported': 'legacy-managed-pane',
                        'enabled': True, 'ack': 'tmux-command-accepted', 'epoch': epoch_1}
            if phase[0] == 'slow_same_epoch':
                phase[0] = 'fast'
                slow_started.set()
                assert slow_release.wait(3)
                return {'contract': CONTRACT, 'api': 31, 'supported': 'legacy-managed-pane',
                        'enabled': True, 'ack': 'tmux-command-accepted', 'epoch': epoch_2}
            return {'contract': CONTRACT, 'api': 31, 'supported': 'legacy-managed-pane',
                    'enabled': True, 'ack': 'tmux-command-accepted', 'epoch': epoch_2, 'instance_identity': True}
        if operation == 'targets':
            return {'contract': CONTRACT, 'epoch': epoch_2, 'truncated': False,
                    'targets': [{'name': 'Alpha', 'pane_label': 'Window 0 · pane 0', 'choice': choice_2, **ref}]}
        if operation == 'preview':
            return {'contract': CONTRACT, 'epoch': epoch_2,
                    'target': {'name': 'Alpha', 'pane_label': 'Window 0 · pane 0', 'choice': choice_2, 'revision': revision_2, **ref},
                    'text': 'ok', 'truncated': False, 'controls_removed': False, 'observed_at': 1,
                    'max_lines': 200, 'max_bytes': 16384}
        if operation == 'prepare':
            return {'contract': CONTRACT, 'epoch': epoch_2,
                    'target': {'name': 'Alpha', 'pane_label': 'Window 0 · pane 0', 'choice': choice_2, 'revision': revision_2, **ref},
                    'intent': intent_2, 'confirmation': confirmation, 'expires_in': 30,
                    'state': 'prepared', 'text': payload['text']}
        if operation == 'commit':
            return {'contract': CONTRACT, 'epoch': epoch_2,
                    'target': {'name': 'Alpha', 'pane_label': 'Window 0 · pane 0', 'choice': choice_2, 'revision': revision_2, **ref},
                    'intent': intent_2, 'state': 'accepted'}
        raise AssertionError(operation)

    client._post = respond
    outcome = []

    def slow_cap():
        try:
            outcome.append(('ok', client.call('capability')))
        except InputUnavailable as exc:
            outcome.append(('err', str(exc)))

    worker = threading.Thread(target=slow_cap)
    worker.start()
    try:
        assert slow_started.wait(3)
        cap_new = client.call('capability')
        assert cap_new['epoch'] == epoch_2 and client.instance_identity is True
        client.call('targets', {'epoch': epoch_2, 'name': 'Alpha', **ref})
        client.call('preview', {'epoch': epoch_2, 'choice': choice_2})
        client.call('prepare', {'epoch': epoch_2, 'choice': choice_2, 'revision': revision_2, 'text': 'hi'})
    finally:
        slow_release.set()
        worker.join(3)
    assert outcome == [('err', 'input_epoch_changed')]
    assert client.epoch == epoch_2
    assert client.instance_identity is True
    assert choice_2 in client.identity_targets and intent_2 in client.identity_intents

    # Same-epoch late capability without instance_identity also does not rollback instance_identity.
    slow_started.clear()
    slow_release.clear()
    outcome.clear()
    phase[0] = 'slow_same_epoch'
    worker = threading.Thread(target=slow_cap)
    worker.start()
    try:
        assert slow_started.wait(3)
        client.call('capability')
    finally:
        slow_release.set()
        worker.join(3)
    assert outcome and outcome[0][0] == 'ok'
    assert client.instance_identity is True
    assert client.call('commit', {'epoch': epoch_2, 'intent': intent_2, 'confirmation': confirmation})['state'] == 'accepted'


@pytest.mark.parametrize('op', ['targets', 'prepare'])
def test_legacy_instance_identity_late_old_epoch_targets_and_prepare_discarded(op):
    from dashboard.mobile_input import CONTRACT, InputClient, InputUnavailable

    epoch_1 = '1' * 32
    epoch_2 = '2' * 32
    choice_1 = 'a' * 64
    choice_2 = 'b' * 64
    revision = 'c' * 64
    intent_1 = 'd' * 64
    intent_2 = 'e' * 64
    confirmation = 'f' * 64
    ref_1 = {'mail_instance_id': '01234567-89ab-cdef-0123-456789abcdef', 'mail_agent_id': 7}
    ref_2 = {'mail_instance_id': '01234567-89ab-cdef-0123-456789abcdef', 'mail_agent_id': 8}

    client = InputClient(1, 'fixture@example.invalid')
    current_epoch = [epoch_1]
    slow_started = threading.Event()
    slow_release = threading.Event()

    def respond(operation, data, **kwargs):
        payload = json.loads(data)
        if operation == 'capability':
            return {'contract': CONTRACT, 'api': 31, 'supported': 'legacy-managed-pane',
                    'enabled': True, 'ack': 'tmux-command-accepted', 'epoch': current_epoch[0], 'instance_identity': True}
        if operation == op and payload['epoch'] == epoch_1:
            slow_started.set()
            assert slow_release.wait(3)
            if op == 'targets':
                return {'contract': CONTRACT, 'epoch': epoch_1, 'truncated': False,
                        'targets': [{'name': 'Alpha', 'pane_label': 'Window 0 · pane 0', 'choice': choice_1, **ref_1}]}
            return {'contract': CONTRACT, 'epoch': epoch_1,
                    'target': {'name': 'Alpha', 'pane_label': 'Window 0 · pane 0', 'choice': choice_1, 'revision': revision, **ref_1},
                    'intent': intent_1, 'confirmation': confirmation, 'expires_in': 30,
                    'state': 'prepared', 'text': payload['text']}
        if operation == 'targets':
            ep = payload['epoch']
            ch, rf = (choice_1, ref_1) if ep == epoch_1 else (choice_2, ref_2)
            return {'contract': CONTRACT, 'epoch': ep, 'truncated': False,
                    'targets': [{'name': 'Alpha', 'pane_label': 'Window 0 · pane 0', 'choice': ch, **rf}]}
        if operation == 'preview':
            ep = payload['epoch']
            ch, rf = (choice_1, ref_1) if ep == epoch_1 else (choice_2, ref_2)
            return {'contract': CONTRACT, 'epoch': ep,
                    'target': {'name': 'Alpha', 'pane_label': 'Window 0 · pane 0', 'choice': ch, 'revision': revision, **rf},
                    'text': 'ok', 'truncated': False, 'controls_removed': False, 'observed_at': 1,
                    'max_lines': 200, 'max_bytes': 16384}
        if operation == 'prepare':
            return {'contract': CONTRACT, 'epoch': epoch_2,
                    'target': {'name': 'Alpha', 'pane_label': 'Window 0 · pane 0', 'choice': choice_2, 'revision': revision, **ref_2},
                    'intent': intent_2, 'confirmation': confirmation, 'expires_in': 30,
                    'state': 'prepared', 'text': payload['text']}
        if operation == 'commit':
            return {'contract': CONTRACT, 'epoch': epoch_2,
                    'target': {'name': 'Alpha', 'pane_label': 'Window 0 · pane 0', 'choice': choice_2, 'revision': revision, **ref_2},
                    'intent': intent_2, 'state': 'accepted'}
        raise AssertionError((operation, payload))

    client._post = respond
    client.call('capability')
    if op == 'prepare':
        client.call('targets', {'epoch': epoch_1, 'name': 'Alpha', **ref_1})
        client.call('preview', {'epoch': epoch_1, 'choice': choice_1})

    outcome = []

    def slow_old():
        try:
            if op == 'targets':
                client.call('targets', {'epoch': epoch_1, 'name': 'Alpha', **ref_1})
            else:
                client.call('prepare', {'epoch': epoch_1, 'choice': choice_1, 'revision': revision, 'text': 'stale'})
            outcome.append('unexpected_ok')
        except InputUnavailable as exc:
            outcome.append(str(exc))

    worker = threading.Thread(target=slow_old)
    worker.start()
    try:
        assert slow_started.wait(3)
        current_epoch[0] = epoch_2
        client.call('capability')
        client.call('targets', {'epoch': epoch_2, 'name': 'Alpha', **ref_2})
        client.call('preview', {'epoch': epoch_2, 'choice': choice_2})
        client.call('prepare', {'epoch': epoch_2, 'choice': choice_2, 'revision': revision, 'text': 'fresh'})
    finally:
        slow_release.set()
        worker.join(3)

    assert outcome == ['input_epoch_changed']
    assert client.epoch == epoch_2
    assert list(client.identity_targets) == [choice_2]
    assert list(client.identity_intents) == [intent_2]
    assert client.call('commit', {'epoch': epoch_2, 'intent': intent_2, 'confirmation': confirmation})['state'] == 'accepted'


def test_legacy_instance_identity_expiry_reclaim_allows_257th():
    from dashboard.mobile_input import CONTRACT, InputClient, InputUnavailable

    epoch = 'a' * 32
    revision = 'b' * 64
    confirmation = 'c' * 64
    ref = {'mail_instance_id': '01234567-89ab-cdef-0123-456789abcdef', 'mail_agent_id': 7}
    now = [1000.0]
    next_choice = [None]
    next_intent = [None]
    inflight_gate = {'started': threading.Event(), 'release': threading.Event(), 'target': None}

    client = InputClient(1, 'fixture@example.invalid')
    client.clock = lambda: now[0]

    def respond(operation, data, **kwargs):
        payload = json.loads(data)
        if operation == 'capability':
            return {'contract': CONTRACT, 'api': 31, 'supported': 'legacy-managed-pane',
                    'enabled': True, 'ack': 'tmux-command-accepted', 'epoch': epoch, 'instance_identity': True}
        if operation == 'targets':
            return {'contract': CONTRACT, 'epoch': epoch, 'truncated': False,
                    'targets': [{'name': 'Alpha', 'pane_label': 'Window 0 · pane 0', 'choice': next_choice[0], **ref}]}
        if operation == 'preview':
            c = payload['choice']
            if inflight_gate['target'] == ('preview', c):
                inflight_gate['started'].set()
                assert inflight_gate['release'].wait(3)
            return {'contract': CONTRACT, 'epoch': epoch,
                    'target': {'name': 'Alpha', 'pane_label': 'Window 0 · pane 0', 'choice': c, 'revision': revision, **ref},
                    'text': 'ok', 'truncated': False, 'controls_removed': False, 'observed_at': 1,
                    'max_lines': 200, 'max_bytes': 16384}
        if operation == 'prepare':
            c = payload['choice']
            return {'contract': CONTRACT, 'epoch': epoch,
                    'target': {'name': 'Alpha', 'pane_label': 'Window 0 · pane 0', 'choice': c, 'revision': revision, **ref},
                    'intent': next_intent[0], 'confirmation': confirmation, 'expires_in': 30,
                    'state': 'prepared', 'text': payload['text']}
        if operation == 'commit':
            return {'contract': CONTRACT, 'epoch': epoch,
                    'target': {'name': 'Alpha', 'pane_label': 'Window 0 · pane 0', 'choice': f'{0:064x}', 'revision': revision, **ref},
                    'intent': payload['intent'], 'state': 'accepted'}
        raise AssertionError(operation)

    client._post = respond
    client.call('capability')

    # Fill 256 choices at t=1000..1001, refresh choice_0 via preview at t=1020 (expires at t=1050).
    for i in range(256):
        next_choice[0] = f'{i:064x}'
        client.call('targets', {'epoch': epoch, 'name': 'Alpha', **ref})
    now[0] = 1020.0
    client.call('preview', {'epoch': epoch, 'choice': f'{0:064x}'})

    # Hold choice_1 in-flight while clock passes 1030 so inflight choice is NOT reclaimed.
    inflight_gate['target'] = ('preview', f'{1:064x}')
    inflight_res = []
    t_inflight = threading.Thread(target=lambda: inflight_res.append(
        client.call('preview', {'epoch': epoch, 'choice': f'{1:064x}'})
    ))
    t_inflight.start()
    try:
        assert inflight_gate['started'].wait(3)
        now[0] = 1031.0  # choices 2..255 expired (1000+30=1030), choice 0 refreshed (1050), choice 1 inflight
        next_choice[0] = f'{256:064x}'
        assert client.call('targets', {'epoch': epoch, 'name': 'Alpha', **ref})['targets'][0]['choice'] == f'{256:064x}'
        assert f'{0:064x}' in client.identity_targets
        assert f'{1:064x}' in client.identity_targets
        assert f'{256:064x}' in client.identity_targets
    finally:
        inflight_gate['release'].set()
        t_inflight.join(3)
    assert inflight_res and inflight_res[0]['target']['choice'] == f'{1:064x}'

    # Fill 256 intents: commit intent_0 at t=1032 (expires at 1632), keep intents 1..255 uncommitted (expire at 1031+630=1661).
    now[0] = 1031.0
    for i in range(256):
        next_intent[0] = f'{i:064x}'
        client.call('prepare', {'epoch': epoch, 'choice': f'{0:064x}', 'revision': revision, 'text': f'm-{i}'})
    now[0] = 1032.0
    client.call('commit', {'epoch': epoch, 'intent': f'{0:064x}', 'confirmation': confirmation})

    # Before 1632 nothing is expired -> 257th prepare is refused.
    now[0] = 1631.0
    next_intent[0] = f'{256:064x}'
    with pytest.raises(InputUnavailable, match='input_capacity'):
        client.call('prepare', {'epoch': epoch, 'choice': f'{0:064x}', 'revision': revision, 'text': 'early'})

    # At t=1632 committed intent_0 (finished + 600) is reclaimed -> 257th prepare succeeds while 1..255 remain alive!
    now[0] = 1632.0
    assert client.call('prepare', {'epoch': epoch, 'choice': f'{0:064x}', 'revision': revision, 'text': 'after-600'})['intent'] == f'{256:064x}'
    assert f'{0:064x}' not in client.identity_intents
    assert f'{1:064x}' in client.identity_intents and f'{256:064x}' in client.identity_intents


def test_legacy_instance_identity_disabled_does_not_accumulate_or_block_257th():
    from dashboard.mobile_input import CONTRACT, InputClient

    epoch = 'a' * 32
    revision = 'b' * 64
    confirmation = 'c' * 64
    client = InputClient(1, 'fixture@example.invalid')
    seq = [0]

    def respond(operation, data, **kwargs):
        payload = json.loads(data)
        if operation == 'capability':
            return {'contract': CONTRACT, 'api': 31, 'supported': 'legacy-managed-pane',
                    'enabled': True, 'ack': 'tmux-command-accepted', 'epoch': epoch}
        if operation == 'targets':
            c = f'{seq[0]:064x}'
            return {'contract': CONTRACT, 'epoch': epoch, 'truncated': False,
                    'targets': [{'name': 'Alpha', 'pane_label': 'Window 0 · pane 0', 'choice': c}]}
        if operation == 'prepare':
            i = f'{seq[0]:064x}'
            return {'contract': CONTRACT, 'epoch': epoch,
                    'target': {'name': 'Alpha', 'pane_label': 'Window 0 · pane 0', 'choice': payload['choice'], 'revision': revision},
                    'intent': i, 'confirmation': confirmation, 'expires_in': 30,
                    'state': 'prepared', 'text': payload['text']}
        if operation == 'commit':
            return {'contract': CONTRACT, 'epoch': epoch,
                    'target': {'name': 'Alpha', 'pane_label': 'Window 0 · pane 0', 'choice': f'{seq[0]:064x}', 'revision': revision},
                    'intent': payload['intent'], 'state': 'accepted'}
        raise AssertionError(operation)

    client._post = respond
    client.call('capability')
    assert client.instance_identity is False and client.identity_epoch_active is False

    for idx in range(300):
        seq[0] = idx
        c = client.call('targets', {'epoch': epoch, 'name': 'Alpha'})['targets'][0]['choice']
        prep = client.call('prepare', {'epoch': epoch, 'choice': c, 'revision': revision, 'text': f't-{idx}'})
        assert client.call('commit', {'epoch': epoch, 'intent': prep['intent'], 'confirmation': confirmation})['state'] == 'accepted'
    assert client.identity_targets == {} and client.identity_intents == {}


def test_legacy_instance_identity_concurrent_prepare_reserves_last_slot():
    from dashboard.mobile_input import CONTRACT, InputClient, InputUnavailable

    epoch = 'a' * 32
    choice = f'{0:064x}'
    revision = 'b' * 64
    confirmation = 'c' * 64
    ref = {'mail_instance_id': '01234567-89ab-cdef-0123-456789abcdef', 'mail_agent_id': 7}
    client = InputClient(1, 'fixture@example.invalid')
    next_intent = [None]
    prepare_sends = []
    gate_started = threading.Event()
    gate_release = threading.Event()
    fail_next = [False]

    def respond(operation, data, **kwargs):
        payload = json.loads(data)
        if operation == 'capability':
            return {'contract': CONTRACT, 'api': 31, 'supported': 'legacy-managed-pane',
                    'enabled': True, 'ack': 'tmux-command-accepted', 'epoch': epoch, 'instance_identity': True}
        if operation == 'targets':
            return {'contract': CONTRACT, 'epoch': epoch, 'truncated': False,
                    'targets': [{'name': 'Alpha', 'pane_label': 'Window 0 · pane 0', 'choice': choice, **ref}]}
        if operation == 'prepare':
            prepare_sends.append(payload['text'])
            if payload['text'] == 'slot-winner':
                gate_started.set()
                assert gate_release.wait(3)
            if fail_next[0]:
                raise InputUnavailable('input_unavailable')
            return {'contract': CONTRACT, 'epoch': epoch,
                    'target': {'name': 'Alpha', 'pane_label': 'Window 0 · pane 0', 'choice': choice, 'revision': revision, **ref},
                    'intent': next_intent[0], 'confirmation': confirmation, 'expires_in': 30,
                    'state': 'prepared', 'text': payload['text']}
        raise AssertionError(operation)

    client._post = respond
    client.call('capability')
    client.call('targets', {'epoch': epoch, 'name': 'Alpha', **ref})
    for i in range(254):
        next_intent[0] = f'{i:064x}'
        client.call('prepare', {'epoch': epoch, 'choice': choice, 'revision': revision, 'text': f'fill-{i}'})
    assert len(client.identity_intents) == 254

    # Failure in _post releases the reserved slot so the 255th slot stays available.
    fail_next[0] = True
    with pytest.raises(InputUnavailable, match='input_unavailable'):
        client.call('prepare', {'epoch': epoch, 'choice': choice, 'revision': revision, 'text': 'transient-fail'})
    fail_next[0] = False
    assert client._reserved_intents == 0 and len(client.identity_intents) == 254

    next_intent[0] = f'{254:064x}'
    client.call('prepare', {'epoch': epoch, 'choice': choice, 'revision': revision, 'text': 'fill-254'})
    assert len(client.identity_intents) == 255  # Exactly 1 slot remaining.

    prepare_sends.clear()
    next_intent[0] = f'{255:064x}'
    winner_res = []

    def run_winner():
        winner_res.append(client.call('prepare', {'epoch': epoch, 'choice': choice, 'revision': revision, 'text': 'slot-winner'}))

    worker = threading.Thread(target=run_winner)
    worker.start()
    try:
        assert gate_started.wait(3)
        # While slot-winner holds the last slot in-flight, concurrent prepares must fail BEFORE _post.
        for label in ('loser-1', 'loser-2'):
            with pytest.raises(InputUnavailable, match='input_capacity'):
                client.call('prepare', {'epoch': epoch, 'choice': choice, 'revision': revision, 'text': label})
        assert prepare_sends == ['slot-winner']
    finally:
        gate_release.set()
        worker.join(3)

    assert len(winner_res) == 1 and winner_res[0]['intent'] == f'{255:064x}'
    assert len(client.identity_intents) == 256 and client._reserved_intents == 0
    assert prepare_sends == ['slot-winner']


def test_static_assets_use_no_cache_etag_304_and_gzip_while_apis_stay_no_store(reader):
    import gzip

    port, _store = reader
    base_headers = {'Host': 'viewer.example.ts.net:9443', 'Tailscale-User-Login': 'owner@example.test'}
    status, headers, raw_js = request(port, '/mobile.js', headers=base_headers)
    assert status == 200
    assert headers['Cache-Control'] == 'no-cache'
    assert headers.get('ETag')
    assert 'Accept-Encoding' in headers.get('Vary', '')
    assert 'Content-Encoding' not in headers
    etag = headers['ETag']

    # Matching If-None-Match returns 304 with empty body and keeps ETag/Cache-Control.
    status_304, headers_304, body_304 = request(port, '/mobile.js', headers={**base_headers, 'If-None-Match': etag})
    assert status_304 == 304 and body_304 == b''
    assert headers_304['Cache-Control'] == 'no-cache' and headers_304['ETag'] == etag

    # gzip requested returns smaller valid gzip payload.
    status_gz, headers_gz, body_gz = request(port, '/mobile.js', headers={**base_headers, 'Accept-Encoding': 'gzip'})
    assert status_gz == 200 and headers_gz.get('Content-Encoding') == 'gzip'
    assert gzip.decompress(body_gz) == raw_js and len(body_gz) < len(raw_js)

    # Fonts get no-cache + ETag + 304, never re-gzipped.
    status_f, headers_f, _ = request(port, '/fonts/fraunces-normal.woff2', headers={**base_headers, 'Accept-Encoding': 'gzip'})
    assert status_f == 200 and headers_f['Cache-Control'] == 'no-cache'
    assert headers_f.get('ETag') and 'Content-Encoding' not in headers_f
    status_f304, _, body_f304 = request(port, '/fonts/fraunces-normal.woff2', headers={**base_headers, 'If-None-Match': headers_f['ETag']})
    assert status_f304 == 304 and body_f304 == b''

    # /network.css also gets no-cache + ETag + gzip.
    status_css, headers_css, body_css = request(port, '/network.css', headers={**base_headers, 'Accept-Encoding': 'gzip'})
    assert status_css == 200 and headers_css['Cache-Control'] == 'no-cache'
    assert headers_css.get('ETag') and headers_css.get('Content-Encoding') == 'gzip'
    assert len(gzip.decompress(body_css)) > len(body_css)

    # /view/snapshot stays no-store, supports gzip when requested (and payload >= GZIP_MIN_BYTES).
    orig_snapshot = _store.snapshot
    _store.snapshot = lambda window: {
        **orig_snapshot(window),
        'agents': [{'name': f'Agent{i}', 'state': 'run', 'running': True} for i in range(40)],
    }
    try:
        status_snap, headers_snap, body_snap = request(port, '/view/snapshot?window=day', headers={**base_headers, 'Accept-Encoding': 'gzip'})
        assert status_snap == 200 and headers_snap['Cache-Control'] == 'no-store'
        assert 'Accept-Encoding' in headers_snap.get('Vary', '')
        assert headers_snap.get('Content-Encoding') == 'gzip'
        assert json.loads(gzip.decompress(body_snap))['schema'] == 1
    finally:
        _store.snapshot = orig_snapshot

    # Shell HTML stays no-store.
    status_root, headers_root, _ = request(port, '/', headers=base_headers)
    assert status_root == 200 and headers_root['Cache-Control'] == 'no-store'


def test_pdfjs_vendor_assets_served_with_strict_csp_etag_gzip_and_allowlist(reader):
    import gzip

    port, _store = reader
    base_headers = {'Host': 'viewer.example.ts.net:9443', 'Tailscale-User-Login': 'owner@example.test'}
    for path, mime, expect_gzip in [
        ('/pdf_viewer.js', 'text/javascript; charset=utf-8', True),
        ('/pdf_viewer.css', 'text/css; charset=utf-8', True),
        ('/vendor/pdfjs/pdf.min.mjs', 'text/javascript; charset=utf-8', True),
        ('/vendor/pdfjs/pdf.worker.min.mjs', 'text/javascript; charset=utf-8', True),
        ('/vendor/pdfjs/wasm/jbig2_nowasm_fallback.js', 'text/javascript; charset=utf-8', True),
        ('/vendor/pdfjs/wasm/openjpeg_nowasm_fallback.js', 'text/javascript; charset=utf-8', True),
        ('/vendor/pdfjs/cmaps/UniJIS-UTF16-H.bcmap', 'application/octet-stream', False),
        ('/vendor/pdfjs/standard_fonts/LiberationSans-Regular.ttf', 'font/ttf', False),
    ]:
        status, headers, raw = request(port, path, headers=base_headers)
        assert status == 200, path
        assert headers['Content-Type'] == mime, path
        assert headers['Cache-Control'] == 'no-cache', path
        assert headers.get('ETag'), path
        csp = headers['Content-Security-Policy']
        csp_parts = {part.strip().split()[0]: part.strip() for part in csp.split(';') if part.strip()}
        assert csp_parts['script-src'] == "script-src 'self'"
        assert csp_parts['worker-src'] == "worker-src 'self'"
        assert 'unsafe-eval' not in csp and 'wasm-unsafe-eval' not in csp
        status_304, _, body_304 = request(port, path, headers={**base_headers, 'If-None-Match': headers['ETag']})
        assert status_304 == 304 and body_304 == b'', path
        if expect_gzip:
            st_gz, h_gz, b_gz = request(port, path, headers={**base_headers, 'Accept-Encoding': 'gzip'})
            assert st_gz == 200 and h_gz.get('Content-Encoding') == 'gzip', path
            assert gzip.decompress(b_gz) == raw and len(b_gz) < len(raw), path

    for denied in (
        '/vendor/pdfjs/SOURCE.md',
        '/vendor/pdfjs/LICENSE',
        '/vendor/pdfjs/wasm/quickjs-eval.wasm',
        '/vendor/pdfjs/pdf.sandbox.min.mjs',
        '/vendor/pdfjs/../mobile.js',
    ):
        status, _, _ = request(port, denied, headers=base_headers)
        assert status in (403, 404), (denied, status)


def test_maybe_warm_snapshot_waits_for_fresh_roster_and_joins_inflight_swr():
    import threading
    inst = 'a' * 32
    clock = [100.0]
    names = ['Agent001']
    agents_calls = [0]
    release = threading.Event()
    started = threading.Event()

    def fetch(key):
        if key == 'agents':
            agents_calls[0] += 1
            if agents_calls[0] == 2:
                started.set()
                release.wait(5.0)
            return {
                'scope_mode': 'instance', 'mail_instance_id': inst,
                'agents': [
                    {'name': n, 'running': True, 'state': 'run', 'act_state': 'work',
                     'last_active': clock[0], 'mail_instance_id': inst, 'mail_agent_id': idx + 1}
                    for idx, n in enumerate(names)
                ],
            }
        if key == 'graph':
            return {'scope_mode': 'instance', 'mail_instance_id': inst, 'nodes': [], 'spawn': [], 'degraded': False}
        if key == 'mail:day':
            return {'status': 'available', 'window': 'day', 'scope_mode': 'instance', 'mail_instance_id': inst,
                    'scope': 'b' * 32, 'next_cursor': None, 'edges': [], 'events': [],
                    'events_truncated': False, 'edges_truncated': False, 'degraded': False}
        raise ValueError(key)

    store = relay.SnapshotStore(fetch, clock=lambda: clock[0], refresh_seconds=10, stale_while_revalidate=True)
    srv = relay.ReaderServer.__new__(relay.ReaderServer)
    srv.mobile_store = store
    srv._warm_lock = threading.Lock()
    srv._warmed_at = {}

    # Initial warm sees Agent001 only.
    srv._maybe_warm_snapshot('day')
    assert srv.mobile_store.known_name('Agent001') is True

    # A new agent spawns and the previous snapshot is now stale.
    names.append('Agent002')
    clock[0] += 60.0
    srv._warmed_at = {'day': 0.0}

    # Start an in-flight SWR background refresh first.
    swr_snap = store.snapshot('day')
    assert swr_snap.get('refreshing') is True
    assert started.wait(3.0)

    # _maybe_warm_snapshot must JOIN that single in-flight refresh (not start a 2nd one)
    # and wait until Agent002 is present in the published roster.
    worker_done = threading.Event()
    def call_warm():
        srv._maybe_warm_snapshot('day')
        worker_done.set()

    t = threading.Thread(target=call_warm)
    t.start()
    assert not worker_done.wait(0.15)
    release.set()
    t.join(3.0)
    assert worker_done.is_set()
    assert agents_calls[0] == 2
    assert srv.mobile_store.known_name('Agent002') is True


def test_agent_identity_endpoint_verifies_fresh_live_row_and_rejects_ambiguous_or_missing():
    inst_uuid = '11223344-5566-7788-9900-aabbccddeeff'
    inst_hex = inst_uuid.replace('-', '')
    calls = []
    mode = ['ok']

    class FakeUpstreamHandler(BaseHTTPRequestHandler):
        def log_message(self, *args): pass
        def do_GET(self):
            calls.append(self.path)
            if self.path != '/api/agents?scope=live':
                self.send_response(404); self.end_headers(); return
            if mode[0] == 'error':
                self.send_response(500); self.end_headers(); return
            if mode[0] == 'project':
                payload = {'scope_mode': 'project', 'agents': [{'name': 'Alpha', 'mail_agent_id': 7}]}
            elif mode[0] == 'duplicate':
                payload = {'scope_mode': 'instance', 'mail_instance_id': inst_uuid, 'retired': [],
                           'agents': [{'name': 'Alpha', 'mail_agent_id': 7}, {'name': 'Alpha', 'mail_agent_id': 8}]}
            elif mode[0] == 'missing_id':
                payload = {'scope_mode': 'instance', 'mail_instance_id': inst_uuid, 'retired': [],
                           'agents': [{'name': 'Alpha'}]}
            elif mode[0] == 'mismatch_row_inst':
                payload = {'scope_mode': 'instance', 'mail_instance_id': inst_uuid, 'retired': [],
                           'agents': [{'name': 'Alpha', 'mail_instance_id': 'f' * 32, 'mail_agent_id': 7}]}
            elif mode[0] == 'retired':
                payload = {'scope_mode': 'instance', 'mail_instance_id': inst_uuid, 'retired': ['Alpha'],
                           'agents': [{'name': 'Alpha', 'mail_agent_id': 7}]}
            elif mode[0] == 'absent':
                payload = {'scope_mode': 'instance', 'mail_instance_id': inst_uuid, 'retired': [], 'agents': []}
            else:
                payload = {'scope_mode': 'instance', 'mail_instance_id': inst_uuid, 'retired': [],
                           'agents': [{'name': 'Alpha', 'mail_instance_id': inst_uuid, 'mail_agent_id': 7}]}
            body = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    upstream = ThreadingHTTPServer(('127.0.0.1', 0), FakeUpstreamHandler)
    up_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
    up_thread.start()
    try:
        config = relay.Config('owner@example.test', 'https://viewer.example.ts.net:9443',
                              upstream_port=upstream.server_address[1], phone_policy_reviewed=True)
        server = relay.make_server(config, store=Store(), test_port=0)
        headers = {'Host': 'viewer.example.ts.net:9443', 'Tailscale-User-Login': 'owner@example.test'}
        with serving(server) as port:
            def get(path, extra_headers=None):
                con = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
                try:
                    con.request('GET', path, headers=headers if extra_headers is None else extra_headers)
                    res = con.getresponse()
                    return res.status, dict(res.getheaders()), json.loads(res.read().decode())
                finally:
                    con.close()

            # Fresh read every time (never cached across calls), UUID normalized to 32-hex, no-store.
            st, hdrs, body = get('/view/agent-identity?name=Alpha')
            assert st == 200
            assert hdrs.get('Cache-Control') == 'no-store'
            assert body == {'ok': True, 'found': True, 'name': 'Alpha',
                            'mail_instance_id': inst_hex, 'mail_agent_id': 7}
            st2, _, body2 = get('/view/agent-identity?name=Alpha')
            assert st2 == 200 and body2 == body
            assert len(calls) == 2

            # Ambiguous / missing / retired / absent -> found: False
            for case in ('duplicate', 'missing_id', 'mismatch_row_inst', 'retired', 'absent'):
                mode[0] = case
                st, _, body = get('/view/agent-identity?name=Alpha')
                assert st == 200 and body == {'ok': True, 'found': False}, case

            # Non-instance scope or upstream error -> 503
            for case in ('project', 'error'):
                mode[0] = case
                st, _, body = get('/view/agent-identity?name=Alpha')
                assert st == 503 and body == {'ok': False, 'error': 'identity_unavailable'}, case

            # Bad query / invalid name -> 400
            for bad in ('/view/agent-identity', '/view/agent-identity?name=../x',
                        '/view/agent-identity?name=Alpha&window=day'):
                st, _, _ = get(bad)
                assert st == 400, bad

            # Unauthorized owner rejected
            st, _, _ = get('/view/agent-identity?name=Alpha',
                           {'Host': 'viewer.example.ts.net:9443', 'Tailscale-User-Login': 'other@example.test'})
            assert st == 403
    finally:
        upstream.shutdown(); upstream.server_close(); up_thread.join(3)


def test_versioned_static_assets_use_immutable_and_reject_mismatched_versions(tmp_path):
    import re
    config = relay.Config('owner@example.test', 'https://viewer.example.ts.net:9443', phone_policy_reviewed=True)
    server = relay.make_server(config, store=Store(), test_port=0)
    headers = {'Host': 'viewer.example.ts.net:9443', 'Tailscale-User-Login': 'owner@example.test'}
    with serving(server) as port:
        def get(path, extra=None):
            con = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
            try:
                con.request('GET', path, headers={**headers, **(extra or {})})
                res = con.getresponse()
                return res.status, dict(res.getheaders()), res.read()
            finally:
                con.close()

        st, hdrs, html = get('/')
        assert st == 200 and hdrs['Cache-Control'] == 'no-store'
        m = re.search(rb'src="(/mobile\.js\?v=([0-9a-f]{12}))"', html)
        assert m is not None
        js_url = m.group(1).decode('ascii')
        st_css_m = re.search(rb'href="(/network\.css\?v=([0-9a-f]{12}))"', html)
        assert st_css_m is not None

        # Exact version gets immutable + gzip; unversioned keeps no-cache.
        st_v, h_v, _ = get(js_url, {'Accept-Encoding': 'gzip'})
        assert st_v == 200 and h_v['Cache-Control'] == relay.IMMUTABLE_CACHE_CONTROL
        assert h_v.get('Content-Encoding') == 'gzip'
        st_c, h_c, _ = get(st_css_m.group(1).decode('ascii'))
        assert st_c == 200 and h_c['Cache-Control'] == relay.IMMUTABLE_CACHE_CONTROL
        st_u, h_u, _ = get('/mobile.js')
        assert st_u == 200 and h_u['Cache-Control'] == 'no-cache'

        # Wrong hash serves current bytes with no-cache (never stalls or poisons immutable cache);
        # arbitrary query is still rejected with 404.
        bad_ver = '0' * 12 if m.group(2).decode('ascii') != '0' * 12 else '1' * 12
        st_bad, h_bad, body_bad = get(f'/mobile.js?v={bad_ver}')
        assert st_bad == 200 and h_bad['Cache-Control'] == 'no-cache' and len(body_bad) > 0
        st_cbad, h_cbad, body_cbad = get(f'/network.css?v={bad_ver}')
        assert st_cbad == 200 and h_cbad['Cache-Control'] == 'no-cache' and len(body_cbad) > 0
        st_q, _, _ = get('/mobile.js?other=1')
        assert st_q == 404

    # Live update: after mobile.js changes, the old ?v= serves the new bytes with no-cache (never immutable),
    # the unversioned URL stays no-cache, and the new HTML points to the new immutable ?v=.
    import shutil
    src_dash = relay.HERE
    copy_dash = tmp_path / 'dashboard'
    shutil.copytree(src_dash / 'mobile', copy_dash / 'mobile')
    shutil.copy2(src_dash / 'index.html', copy_dash / 'index.html')
    srv2 = relay.make_server(config, store=Store(), root=copy_dash, test_port=0)
    with serving(srv2) as port2:
        def get2(path):
            con = http.client.HTTPConnection('127.0.0.1', port2, timeout=3)
            try:
                con.request('GET', path, headers=headers)
                res = con.getresponse()
                return res.status, dict(res.getheaders()), res.read()
            finally:
                con.close()

        _, _, html1 = get2('/')
        m1 = re.search(rb'src="(/mobile\.js\?v=([0-9a-f]{12}))"', html1)
        assert m1 is not None
        old_url, old_ver = m1.group(1).decode('ascii'), m1.group(2).decode('ascii')

        js_file = copy_dash / 'mobile' / 'mobile.js'
        js_file.write_bytes(js_file.read_bytes() + b'\n/* update-marker */\n')

        _, h_html2, html2 = get2('/')
        assert h_html2['Cache-Control'] == 'no-store'
        m2 = re.search(rb'src="(/mobile\.js\?v=([0-9a-f]{12}))"', html2)
        assert m2 is not None
        new_url, new_ver = m2.group(1).decode('ascii'), m2.group(2).decode('ascii')
        assert new_ver != old_ver

        st_old, h_old, body_old = get2(old_url)
        assert st_old == 200 and h_old['Cache-Control'] == 'no-cache' and b'update-marker' in body_old
        st_plain, h_plain, body_plain = get2('/mobile.js')
        assert st_plain == 200 and h_plain['Cache-Control'] == 'no-cache' and b'update-marker' in body_plain
        st_new, h_new, body_new = get2(new_url)
        assert st_new == 200 and h_new['Cache-Control'] == relay.IMMUTABLE_CACHE_CONTROL and b'update-marker' in body_new


@pytest.mark.parametrize('peer', [False, True])
@pytest.mark.parametrize('operation', ['file', 'image'])
def test_attachment_body_timeout_is_per_read(monkeypatch, peer, operation):
    calls = []

    class Sink:
        def call(self, op, data):
            calls.append(data)
            return {'enabled': True}

        def peer_relay(self, method, machine, target, **kwargs):
            calls.append(json.loads(kwargs['body']))
            return 200, 'application/json', b'{}', {}, None

    config = relay.Config('owner@example.test', 'https://viewer.example.ts.net:9443',
                          input_enabled=True, phone_policy_reviewed=True)
    server = relay.make_server(config, store=Store(), input_client=Sink(), test_port=0)
    server.mobile_upstream = Sink()
    monkeypatch.setattr(relay, 'ATTACHMENT_IDLE_TIMEOUT', 0.5)
    path = ('/view/peer-relay/node-b' if peer else '') + '/view/terminal/' + operation
    data = dict(epoch='a'*32, choice='target', revision='r')
    data[operation] = 'YQ==' if operation == 'image' else dict(format='txt', data='YQ==')
    body = json.dumps(data).encode()
    headers = {'Host': 'viewer.example.ts.net:9443', 'Tailscale-User-Login': 'owner@example.test',
               'Origin': config.public_origin, 'Content-Type': 'application/json',
               'Content-Length': str(len(body))}
    with serving(server) as port:
        for stall in (True, False):
            with closing(http.client.HTTPConnection('127.0.0.1', port, timeout=2)) as con:
                con.request('POST', path, body=body[:1], headers=headers)
                if not stall:
                    for i in range(1, 5):
                        time.sleep(0.17)
                        con.send(body[i:i+1] if i < 4 else body[i:])
                response = con.getresponse()
                response.read()
                assert response.status == (400 if stall else 200)
                assert calls == ([] if stall else [data])


def test_photo_uses_only_static_scientist_stems(reader,monkeypatch):
    from test_portraits import _fixture_png
    port,_=reader
    calls=[]
    def photo(self,path,mime,limit):
        calls.append(path)
        return _fixture_png()
    monkeypatch.setattr(relay.Upstream,'_read',photo)
    for bad in ['UnknownAgent.png','../Curie.png','Curie.png?name=Other','%2e%2e.png']:
        assert request(port,'/portraits/photo/'+bad)[0] in (403,404)
    assert not calls
    status,headers,data=request(port,'/portraits/photo/Curie.png')
    assert status==200 and data==_fixture_png()
    assert headers['Cache-Control']==relay.PORTRAIT_CACHE_CONTROL
    assert calls==['/telemetry/portrait?v=4&name=Curie&hi=1']
