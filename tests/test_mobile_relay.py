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
    worker=threading.Thread(target=server.serve_forever,daemon=True)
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
            opted_in = self.headers.get_all(STEER_HEADER, []) == ['1']
            calls.append((operation, opted_in, payload))
            value = dict(contract=CONTRACT, epoch=epoch)
            if operation == 'capability':
                value.update(api=31, supported='legacy-managed-pane', enabled=True, ack='tmux-command-accepted')
                if opted_in and supports_steer:
                    value['steer'] = True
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
                headers = {**base, **({STEER_HEADER: '1'} if steer else {})}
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
    assert status==200 and b'Thinking Machines Lab' in body
    status,headers,body=request(port,'/assets/thinking-machines.svg')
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
    for logo in ('orbit','anthropic','openai','google','deepseek','qwen','glm','thinking-machines'):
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
    ('/api/agents',404),('/api/quotas',404),('/api/ptty?session=Any',404),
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
        def page(self,window,cursor):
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
        ('/api/graph?all=1', 'application/json', relay.MAX_UPSTREAM_BYTES, None),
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
            elif self.path == '/api/graph?all=1':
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
    assert headers['Cache-Control']=='no-store' and calls==['FixtureBot']
    for path,status in [('/view/portrait?name=UnknownFixture',404),('/view/portrait?name=../bad',400),
                        ('/view/portrait?name=FixtureBot&window=m31',400),
                        ('/view/portrait?name=FixtureBot&name=Other',400)]:
        assert request(port,path)[0]==status
    assert request(port,'/view/portrait?name=FixtureBot',headers={'Host':'viewer.example.ts.net:9443'})[0]==403
    assert calls==['FixtureBot']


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
    assert headers['Content-Type']=='text/html; charset=utf-8'
    assert int(headers['Content-Length'])==len(expected)
    assert body==(expected if method=='GET' else b'')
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


@pytest.mark.parametrize('api,supported,valid',[(31,'legacy-managed-pane',True),(34,'fresh-managed-pane',True),
    (31,'fresh-managed-pane',False),(34,'legacy-managed-pane',False),(33,'fresh-managed-pane',False)])
def test_input_profiles_keep_identity_selectors_separate_and_targets_exact(api,supported,valid):
    from dashboard.mobile_input import InputClient,InputUnavailable,CONTRACT
    client=InputClient(1,'fixture@example.invalid');calls=[]
    ref=dict(mail_instance_id='a'*32,mail_agent_id=7)
    def post(operation,data):
        calls.append((operation,json.loads(data)))
        if operation=='capability':return dict(contract=CONTRACT,api=api,supported=supported,ack='tmux-command-accepted',epoch='b'*32,enabled=True)
        return dict(contract=CONTRACT,epoch='b'*32,truncated=False,targets=[dict(name='Alpha',pane_label='Window 0 · pane 0',choice='c'*64,**(ref if api==34 else {}))])
    client._post=post
    if not valid:
        with pytest.raises(InputUnavailable):client.call('capability')
        return
    client.call('capability')
    selector=dict(epoch='b'*32,name='Alpha',**ref)
    if api==31:
        with pytest.raises(InputUnavailable):client.call('targets',selector)
        assert len(calls)==1
        assert client.call('targets',dict(epoch='b'*32,name='Alpha'))['targets'][0]['name']=='Alpha'
    else:
        assert all(client.call('targets',selector)['targets'][0][k]==v for k,v in ref.items())
        with pytest.raises(InputUnavailable):client.call('targets',dict(selector,mail_agent_id=8))
        before=len(calls)
        for bad in [dict(selector,mail_agent_id=True),dict(selector,owner='other'),dict(epoch='b'*32,name='Alpha',mail_instance_id='a'*32)]:
            with pytest.raises(InputUnavailable):client.call('targets',bad)
        assert len(calls)==before


@pytest.mark.parametrize('case',['fresh','legacy','unknown','changed-id'])
def test_real_terminal_javascript_pins_mail_ref_through_review_and_once_send(case):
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
 setAttribute(){}addEventListener(){}focus(){}querySelectorAll(){return [];}querySelector(){return null;}closest(){return null;}after(value){this.afterValue=value;}remove(){}
 getBoundingClientRect(){return {top:0,right:300,width:300};}
 showModal(){this.open=true;}close(){this.open=false;}
}
const q=s=>{if(!elements.has(s))elements.set(s,new Element());return elements.get(s);};
q('#selected-name').textContent='Masked display name';
q('#agent-picker').value='Alpha';
const doc={querySelector:q,querySelectorAll:()=>[],createElement:t=>new Element(t),createElementNS:(ns,t)=>new Element(t),addEventListener(){},hidden:false,activeElement:new Element()};
const timers=new Map();let timer=0;
function target(){return {name:'Alpha',pane_label:'Window 0 · pane 0',choice:'c'.repeat(64),revision:'d'.repeat(64),...(kind==='legacy'?{}:ids)};}
const context={document:doc,console,TextEncoder,AbortController,MutationObserver:class{observe(){}},innerHeight:900,
 setTimeout(fn){timers.set(++timer,fn);return timer;},clearTimeout(id){timers.delete(id);},
 fetch:async(url,options)=>{const operation=url.split('/').pop(),payload=options.body?JSON.parse(options.body):null;calls.push({operation,payload});
 let value={contract:'orrery-mobile-pane-v1',epoch:'b'.repeat(32)};
 if(!payload)value={...value,api:kind==='legacy'?31:34,supported:kind==='legacy'?'legacy-managed-pane':'fresh-managed-pane',enabled:true,ack:'tmux-command-accepted'};
 else if(operation==='targets')value={...value,targets:[target()],truncated:false};
 else if(operation==='preview')value={...value,target:{...target(),...(kind==='changed-id'?{mail_agent_id:8}:{})},text:'selected terminal',observed_at:1};
 else value={...value,target:target(),intent:'e'.repeat(64),state:operation==='prepare'?'prepared':kind==='unknown'?'unknown':'accepted',
   ...(operation==='prepare'?{text:payload.text,expires_in:30,confirmation:'f'.repeat(64)}:{})};
 return {ok:true,text:async()=>JSON.stringify(value)};}};
context.window=context;context.addEventListener=()=>{};context.scrollTo=()=>{};
context.AGENTSTACK_DEMO={portraitURL:()=>'/fixture.svg'};context.OrreryMobileIdentity={forName:()=>ids};
vm.runInNewContext(source,context);
const settle=async()=>{for(let i=0;i<15;i++)await new Promise(resolve=>setImmediate(resolve));};
function button(label){const visit=n=>{if(n.tag==='button'&&n.textContent===label)return n;for(const child of n.children||[]){const found=visit(child);if(found)return found;}};return visit(q('#terminal-sheet'));}
(async()=>{await settle();
 // The graph/search callback supplies the raw name and current Mail identity.
 await context.OrreryMobileTerminal.open('Alpha',context.OrreryMobileIdentity.forName('Alpha'));await settle();
const selected=calls.find(c=>c.operation==='targets').payload;
 assert.equal(selected.name,'Alpha');assert.equal('owner' in selected,false);
 if(kind!=='legacy'){assert.equal(selected.mail_instance_id,ids.mail_instance_id);assert.equal(selected.mail_agent_id,ids.mail_agent_id);}
 else assert.equal('mail_instance_id' in selected,false);
 if(kind==='changed-id'){assert.equal(calls.some(c=>c.operation==='prepare'),false);assert.ok(q('#terminal-review').disabled);}
 else{
  const field=q('#terminal-text');field.value='literal selected input';field.oninput();assert.equal(q('#terminal-review').disabled,false);
  await q('#terminal-review').onclick();await settle();assert.ok(button('Send once'));
  await button('Send once').onclick();await settle();
  assert.equal(calls.filter(c=>c.operation==='commit').length,1);
  if(kind==='unknown'){assert.ok(button('Check receipt'));await button('Check receipt').onclick();await settle();assert.equal(calls.filter(c=>c.operation==='commit').length,1);assert.equal(calls.filter(c=>c.operation==='status').length,1);}
 }
 context.OrreryMobileTerminal.close();
 // Mail participant entry carries the actual event identity, not name lookup.
 context.OrreryMobileTerminal.mail({source:'Alpha',target:'Beta',mail_instance_id:ids.mail_instance_id,source_agent_id:7,target_agent_id:8});
 const mailTo=q('#message-route').afterValue.children[1].children[1];
 await mailTo.onclick();await settle();
 const mailSelector=calls.filter(c=>c.operation==='targets').at(-1).payload;
 assert.equal(mailSelector.name,'Beta');
 if(kind!=='legacy'){assert.equal(mailSelector.mail_instance_id,ids.mail_instance_id);assert.equal(mailSelector.mail_agent_id,8);}
 else assert.equal('mail_agent_id' in mailSelector,false);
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
            elif self.path == '/api/graph?all=1':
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
        push_clock = [1000.0]
        push_service = push.PushService(
            tmp_path / 'push', config.owner_login, config.public_origin,
            lambda: push.project_roster(upstream('agents')),
            lambda name: {'events': []},
            lambda: {'on': False, 'supported': True},
            enabled=True, sender=lambda *_: 201, ready=lambda: True,
            clock=lambda: push_clock[0],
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
            push_clock[0] += push.ROSTER_CACHE_TTL + 1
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
            elif self.path == '/api/graph?all=1':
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
            # Same instance A succeeds.
            status, _, body = request(port, '/view/mail?window=day&a=Alpha&b=Beta&direction=both')
            assert status == 200 and json.loads(body)['events'][0]['key'] == event_key
            assert request(port, f'/view/message?window=day&event={event_key}&mode=subject')[0] == 200

            # Upstream switches to instance B (and also missing instance): initial pair /view/mail
            # and /view/message must be rejected (503), never 200.
            for bad_inst in (inst_b, None):
                state['mail_content_instance'] = bad_inst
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
            elif self.path == '/api/graph?all=1':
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
            elif self.path == '/api/graph?all=1':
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
            elif self.path == '/api/graph?all=1':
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


def test_reader_snapshot_warms_push_roster_cache_with_zero_devices_and_slow_agents(tmp_path):
    from dashboard import mobile_push as push
    from test_mobile_push import recipient

    uuid_str = '4ae7652e-8db9-4382-888b-a2b966981be8'
    now = int(time.time())
    agents_calls = []
    slow_after_warm = [False]
    release_slow = threading.Event()

    class Backend(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            if self.path == '/api/agents':
                agents_calls.append(time.monotonic())
                if slow_after_warm[0]:
                    release_slow.wait(7.0)
                data = {
                    'scope_mode': 'instance',
                    'mail_instance_id': uuid_str,
                    'agents': [
                        {'name': 'Alpha', 'running': True, 'state': 'run', 'act_state': 'wait', 'retired': False,
                         'last_active': now - 5, 'mail_instance_id': uuid_str, 'mail_agent_id': 3},
                    ],
                }
            elif self.path == '/api/graph?all=1':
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
            try:
                self.wfile.write(body)
            except BrokenPipeError:
                pass

    backend = ThreadingHTTPServer(('127.0.0.1', 0), Backend)
    backend.daemon_threads = True
    try:
        with serving(backend) as upstream_port:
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
            assert not push_service.devices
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
                status, _, _ = request(port, '/view/snapshot')
                assert status == 200
                assert len(agents_calls) == 1

                # Subsequent /api/agents calls would block 7s (past AGENTS_TIMEOUT);
                # status and save must reuse the Reader-seeded cache in < 1.0s with 0 extra fetches.
                slow_after_warm[0] = True
                started = time.monotonic()
                code, result = post_push('status', {'subscription': sub, 'agent': 'Alpha'})
                assert code == 200 and result['enabled'] is False
                code, result = post_push('save', {'subscription': sub, 'agent': 'Alpha',
                                                  'reply_needed': True, 'finished': True, 'previews': False})
                elapsed = time.monotonic() - started
                assert code == 200 and result == {'enabled': True, 'reply_needed': True, 'finished': True, 'previews': False}
                assert elapsed < 1.0
                assert len(agents_calls) == 1
                assert len(push_service.devices) == 1
    finally:
        release_slow.set()


def test_push_post_returns_503_for_roster_timeout_and_unavailable_not_400(tmp_path, monkeypatch):
    from dashboard import mobile_push as push
    from test_mobile_push import recipient

    monkeypatch.setattr(relay, 'AGENTS_TIMEOUT', 0.25)
    release_hang = threading.Event()

    class HangingAgents(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            release_hang.wait(5)

    headers = {'Host': 'viewer.example.ts.net:9443', 'Tailscale-User-Login': 'owner@example.test',
               'Origin': 'https://viewer.example.ts.net:9443', 'Content-Type': 'application/json'}
    _, sub = recipient()

    def post_raw(port, op, raw_body):
        con = http.client.HTTPConnection('127.0.0.1', port, timeout=4)
        try:
            con.request('POST', '/view/push/' + op, body=raw_body, headers=headers)
            response = con.getresponse()
            return response.status, json.loads(response.read())
        finally:
            con.close()

    # 1. Real upstream timeout on cold cache -> 503 roster_timeout (never 400 request_invalid).
    backend = ThreadingHTTPServer(('127.0.0.1', 0), HangingAgents)
    backend.daemon_threads = True
    try:
        with serving(backend) as upstream_port:
            config = relay.Config('owner@example.test', 'https://viewer.example.ts.net:9443',
                                  upstream_port=upstream_port)
            upstream = relay.Upstream(upstream_port)
            push_service = push.PushService(
                tmp_path / 'push-timeout', config.owner_login, config.public_origin,
                lambda: push.project_roster(upstream('agents')),
                lambda name: {'events': []},
                lambda: {'on': False, 'supported': True},
                enabled=True, sender=lambda *_: 201, ready=lambda: True,
            )
            push_service.public_key()
            server = relay.make_server(config, store=Store(), push_service=push_service, test_port=0)
            with serving(server) as port:
                for op, payload in (
                    ('status', {'subscription': sub, 'agent': 'Alpha'}),
                    ('save', {'subscription': sub, 'agent': 'Alpha',
                              'reply_needed': True, 'finished': True, 'previews': False}),
                ):
                    code, body = post_raw(port, op, json.dumps(payload).encode())
                    assert code == 503 and body == {'error': 'roster_timeout'}
                # Malformed client JSON still returns 400 request_invalid.
                code, body = post_raw(port, 'status', b'{bad-json')
                assert code == 400 and body == {'error': 'request_invalid'}
    finally:
        release_hang.set()

    # 2. Upstream connection failure (OSError) -> 503 roster_unavailable.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as closed_sock:
        closed_sock.bind(('127.0.0.1', 0))
        closed_port = closed_sock.getsockname()[1]
    config = relay.Config('owner@example.test', 'https://viewer.example.ts.net:9443',
                          upstream_port=closed_port)
    upstream = relay.Upstream(closed_port)
    down_push = push.PushService(
        tmp_path / 'push-down', config.owner_login, config.public_origin,
        lambda: push.project_roster(upstream('agents')),
        lambda name: {'events': []},
        lambda: {'on': False, 'supported': True},
        enabled=True, sender=lambda *_: 201, ready=lambda: True,
    )
    down_push.public_key()
    with serving(relay.make_server(config, store=Store(), push_service=down_push, test_port=0)) as port:
        code, body = post_raw(port, 'status', json.dumps({'subscription': sub, 'agent': 'Alpha'}).encode())
        assert code == 503 and body == {'error': 'roster_unavailable'}

    # 3. Non-roster OSError (e.g. missing/unreadable vapid.pem or storage I/O) returns
    # 503 push_unavailable, NEVER roster_unavailable or roster_timeout.
    warm_push = push.PushService(
        tmp_path / 'push-key-io', config.owner_login, config.public_origin,
        lambda: [{'name': 'Alpha', 'mail_instance_id': 'a' * 32, 'mail_agent_id': 1,
                  'running': True, 'act_state': 'wait', 'retired': False}],
        lambda name: {'events': []},
        lambda: {'on': False, 'supported': True},
        enabled=True, sender=lambda *_: 201, ready=lambda: True,
    )
    warm_push.public_key()
    (warm_push.root / 'vapid.pem').unlink()
    with serving(relay.make_server(config, store=Store(), push_service=warm_push, test_port=0)) as port:
        code, body = post_raw(port, 'save', json.dumps({
            'subscription': sub, 'agent': 'Alpha',
            'reply_needed': True, 'finished': True, 'previews': False,
        }).encode())
        assert code == 503 and body == {'error': 'push_unavailable'}

    class FailingPush:
        def __init__(self, exc):
            self._exc = exc
        def call(self, op, value):
            raise self._exc
        def start(self):
            pass
        def close(self):
            pass

    for exc in (TimeoutError('non_roster_io'), PermissionError('vapid_unreadable')):
        server = relay.make_server(config, store=Store(), push_service=FailingPush(exc), test_port=0)
        with serving(server) as port:
            code, body = post_raw(port, 'status', json.dumps({'subscription': sub, 'agent': 'Alpha'}).encode())
            assert code == 503 and body == {'error': 'push_unavailable'}


def test_reader_push_and_active_observer_share_one_upstream_agents_request(tmp_path, monkeypatch):
    from dashboard import mobile_push as push
    from test_mobile_push import recipient

    uuid_str = '4ae7652e-8db9-4382-888b-a2b966981be8'
    now = int(time.time())
    agents_calls = []
    block_agents = [False]
    agents_entered = threading.Event()
    agents_release = threading.Event()

    class Backend(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            if self.path == '/api/agents':
                agents_calls.append(time.monotonic())
                if block_agents[0]:
                    agents_entered.set()
                    assert agents_release.wait(5)
                data = {
                    'scope_mode': 'instance',
                    'mail_instance_id': uuid_str,
                    'agents': [
                        {'name': 'Alpha', 'running': True, 'state': 'run', 'act_state': 'wait', 'retired': False,
                         'last_active': now - 5, 'mail_instance_id': uuid_str, 'mail_agent_id': 3, 'created': 1},
                    ],
                }
            elif self.path == '/api/graph?all=1':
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
            try:
                self.wfile.write(body)
            except BrokenPipeError:
                pass

    class FakeDemo:
        def status(self):
            return {'version': 1, 'supported': True, 'on': False, 'words': [], 'identity': None}

    class FakeHistory:
        def page(self, name):
            return {'events': []}

    monkeypatch.setenv('AGENTSTACK_HOME', str(tmp_path))
    monkeypatch.setattr(push, 'dependency_ready', lambda: True)
    monkeypatch.setattr(push, 'INTERVAL', 60)

    # Seed one persisted device on disk so make_server's default PushService starts with an active observer.
    _, sub = recipient()
    seed = push.PushService(
        tmp_path / 'runtime/mobile-push', 'owner@example.test', 'https://viewer.example.ts.net:9443',
        lambda: [{'name': 'Alpha', 'mail_instance_id': uuid_str, 'mail_agent_id': 3,
                  'running': True, 'act_state': 'wait', 'retired': False}],
        lambda name: {'events': []},
        lambda: {'supported': True, 'on': False},
        enabled=True, sender=lambda *_: 201, ready=lambda: True,
    )
    seed.public_key()
    seed.call('save', {'subscription': sub, 'agent': 'Alpha',
                       'reply_needed': True, 'finished': True, 'previews': False})
    seed.close()

    backend = ThreadingHTTPServer(('127.0.0.1', 0), Backend)
    backend.daemon_threads = True
    try:
        with serving(backend) as upstream_port:
            config = relay.Config(
                'owner@example.test', 'https://viewer.example.ts.net:9443',
                upstream_port=upstream_port, phone_policy_reviewed=True,
                history_enabled=True, push_enabled=True,
            )
            server = relay.make_server(
                config, demo_client=FakeDemo(), history_client=FakeHistory(), test_port=0,
            )
            server.mobile_push.ready = lambda: True
            assert server.mobile_push.capability()['available'] is True
            assert len(server.mobile_push.devices) == 1
            block_agents[0] = True
            agents_calls.clear()

            relay_joined = threading.Event()
            push_joined = threading.Event()
            server._agents_flight._on_join = relay_joined.set
            server.mobile_push._on_roster_join = push_joined.set

            headers = {'Host': 'viewer.example.ts.net:9443', 'Tailscale-User-Login': 'owner@example.test',
                       'Origin': 'https://viewer.example.ts.net:9443', 'Content-Type': 'application/json'}
            results = {}

            def run_reader(port):
                status, _, body = request(port, '/view/snapshot', timeout=6)
                results['reader'] = (status, json.loads(body))

            def run_status(port):
                con = http.client.HTTPConnection('127.0.0.1', port, timeout=6)
                try:
                    con.request('POST', '/view/push/status',
                                body=json.dumps({'subscription': sub, 'agent': 'Alpha'}).encode(),
                                headers=headers)
                    resp = con.getresponse()
                    results['push'] = (resp.status, json.loads(resp.read()))
                finally:
                    con.close()

            def run_tick():
                server.mobile_push.tick()
                results['tick'] = dict(server.mobile_push.previous)

            with serving(server) as port:
                t_reader = threading.Thread(target=run_reader, args=(port,))
                t_push = threading.Thread(target=run_status, args=(port,))
                t_tick = threading.Thread(target=run_tick)
                t_reader.start()
                try:
                    assert agents_entered.wait(3)
                    t_push.start()
                    assert relay_joined.wait(3)
                    t_tick.start()
                    assert push_joined.wait(3)
                finally:
                    agents_release.set()
                t_reader.join(5); t_push.join(5); t_tick.join(5)

            assert len(agents_calls) == 1
            assert results['reader'][0] == 200
            assert results['reader'][1]['sources']['agents']['status'] == 'available'
            assert results['push'] == (200, {'enabled': True, 'reply_needed': True, 'finished': True, 'previews': False})
            assert push.digest([uuid_str.replace('-', ''), 3]) in results['tick']
    finally:
        agents_release.set()


def test_reader_gap_interleaving_keeps_newer_push_transport_observation(tmp_path, monkeypatch):
    from dashboard import mobile_push as push
    from test_mobile_push import recipient

    inst_a = '11111111-1111-4111-8111-111111111111'
    inst_b = '22222222-2222-4222-8222-222222222222'
    hex_a = inst_a.replace('-', '')
    hex_b = inst_b.replace('-', '')
    now = int(time.time())
    agents_calls = []
    active = {'inst': inst_a, 'agent_id': 1}

    class Backend(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            inst = active['inst']
            aid = active['agent_id']
            if self.path == '/api/agents':
                agents_calls.append((inst, aid))
                data = {
                    'scope_mode': 'instance',
                    'mail_instance_id': inst,
                    'agents': [
                        {'name': 'Alpha', 'running': True, 'state': 'run', 'act_state': 'wait', 'retired': False,
                         'last_active': now - 5, 'mail_instance_id': inst, 'mail_agent_id': aid, 'created': 1},
                    ],
                }
            elif self.path == '/api/graph?all=1':
                data = {'scope_mode': 'instance', 'mail_instance_id': inst,
                        'nodes': [{'name': 'Alpha', 'last_active': now - 5, 'running': True}], 'spawn': []}
            elif self.path == '/api/mobile-mail?window=day':
                data = {'scope_mode': 'instance', 'mail_instance_id': inst,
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

    class FakeDemo:
        def status(self):
            return {'version': 1, 'supported': True, 'on': False, 'words': [], 'identity': None}

    class FakeHistory:
        def page(self, name):
            return {'events': []}

    monkeypatch.setenv('AGENTSTACK_HOME', str(tmp_path))
    monkeypatch.setattr(push, 'INTERVAL', 60)

    backend = ThreadingHTTPServer(('127.0.0.1', 0), Backend)
    backend.daemon_threads = True
    push_paused = threading.Event()
    push_release = threading.Event()
    try:
        with serving(backend) as upstream_port:
            config = relay.Config(
                'owner@example.test', 'https://viewer.example.ts.net:9443',
                upstream_port=upstream_port, phone_policy_reviewed=True,
                history_enabled=True, push_enabled=True,
            )
            server = relay.make_server(
                config, demo_client=FakeDemo(), history_client=FakeHistory(), test_port=0,
            )
            server.mobile_push.ready = lambda: True
            server.mobile_push.public_key()

            # Pause push caller AFTER _fetch_roster starts and BEFORE entering _AgentsSingleFlight.
            original_roster = server.mobile_push.roster
            pause_once = [True]

            def paused_roster():
                if pause_once[0]:
                    pause_once[0] = False
                    push_paused.set()
                    assert push_release.wait(3)
                return original_roster()

            server.mobile_push.roster = paused_roster
            _, sub = recipient()
            device_id = push.digest(sub['endpoint'])
            headers = {'Host': 'viewer.example.ts.net:9443', 'Tailscale-User-Login': 'owner@example.test',
                       'Origin': 'https://viewer.example.ts.net:9443', 'Content-Type': 'application/json'}
            outcome = {}

            def post_push(port, op, payload):
                con = http.client.HTTPConnection('127.0.0.1', port, timeout=6)
                try:
                    con.request('POST', '/view/push/' + op, body=json.dumps(payload).encode(), headers=headers)
                    resp = con.getresponse()
                    return resp.status, json.loads(resp.read())
                finally:
                    con.close()

            with serving(server) as port:
                t_save = threading.Thread(
                    target=lambda: outcome.setdefault('save', post_push(port, 'save', {
                        'subscription': sub, 'agent': 'Alpha',
                        'reply_needed': True, 'finished': True, 'previews': False,
                    }))
                )
                t_save.start()
                try:
                    assert push_paused.wait(3)
                    # Reader enters _AgentsSingleFlight first and observes instance A.
                    assert request(port, '/view/snapshot', timeout=5)[0] == 200
                    assert agents_calls == [(inst_a, 1)]
                    # Backend moves to newer instance B before push enters _AgentsSingleFlight.
                    active.update(inst=inst_b, agent_id=99)
                    push_release.set()
                    t_save.join(5)
                finally:
                    push_release.set()

                assert outcome['save'] == (200, {'enabled': True, 'reply_needed': True, 'finished': True, 'previews': False})
                saved_agents = server.mobile_push.devices[device_id]['agents']
                assert push.digest([hex_b, 99]) in saved_agents
                assert push.digest([hex_a, 1]) not in saved_agents
                # Newer B remains cached (0 extra /api/agents calls).
                code, status_body = post_push(port, 'status', {'subscription': sub, 'agent': 'Alpha'})
                assert code == 200 and status_body['finished'] is True
                assert agents_calls == [(inst_a, 1), (inst_b, 99)]
    finally:
        push_release.set()


def test_real_cold_seven_second_agents_exceeds_timeout_and_returns_503_roster_timeout(tmp_path):
    from dashboard import mobile_push as push
    from test_mobile_push import recipient

    assert relay.AGENTS_TIMEOUT == 6
    release_slow = threading.Event()

    class SlowAgents(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            release_slow.wait(7.0)
            body = json.dumps({'agents': []}).encode()
            try:
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except OSError:
                pass

    backend = ThreadingHTTPServer(('127.0.0.1', 0), SlowAgents)
    backend.daemon_threads = True
    try:
        with serving(backend) as upstream_port:
            config = relay.Config('owner@example.test', 'https://viewer.example.ts.net:9443',
                                  upstream_port=upstream_port)
            upstream = relay.Upstream(upstream_port)
            push_service = push.PushService(
                tmp_path / 'push-cold-7s', config.owner_login, config.public_origin,
                lambda: push.project_roster(upstream('agents')),
                lambda name: {'events': []},
                lambda: {'on': False, 'supported': True},
                enabled=True, sender=lambda *_: 201, ready=lambda: True,
            )
            push_service.public_key()
            _, sub = recipient()
            headers = {'Host': 'viewer.example.ts.net:9443', 'Tailscale-User-Login': 'owner@example.test',
                       'Origin': 'https://viewer.example.ts.net:9443', 'Content-Type': 'application/json'}
            with serving(relay.make_server(config, store=Store(), push_service=push_service, test_port=0)) as port:
                con = http.client.HTTPConnection('127.0.0.1', port, timeout=10)
                try:
                    started = time.monotonic()
                    con.request('POST', '/view/push/save', body=json.dumps({
                        'subscription': sub, 'agent': 'Alpha',
                        'reply_needed': True, 'finished': True, 'previews': False,
                    }).encode(), headers=headers)
                    resp = con.getresponse()
                    elapsed = time.monotonic() - started
                    body = json.loads(resp.read())
                finally:
                    con.close()
                assert resp.status == 503 and body == {'error': 'roster_timeout'}
                assert relay.AGENTS_TIMEOUT - 0.1 <= elapsed < 7.5
    finally:
        release_slow.set()


@pytest.mark.parametrize('truncate_mode', ['deadline', 'eof'])
def test_truncated_agents_body_on_deadline_or_eof_returns_503_and_does_not_cache(tmp_path, monkeypatch, truncate_mode):
    from dashboard import mobile_push as push
    from test_mobile_push import recipient

    monkeypatch.setattr(relay, 'AGENTS_TIMEOUT', 0.25)
    release_stall = threading.Event()

    class TruncatedAgents(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', '100')
            self.end_headers()
            try:
                self.wfile.write(b'{"agents": []}')
                self.wfile.flush()
                if truncate_mode == 'deadline':
                    release_stall.wait(5)
            except OSError:
                pass

    backend = ThreadingHTTPServer(('127.0.0.1', 0), TruncatedAgents)
    backend.daemon_threads = True
    try:
        with serving(backend) as upstream_port:
            config = relay.Config('owner@example.test', 'https://viewer.example.ts.net:9443',
                                  upstream_port=upstream_port)
            upstream = relay.Upstream(upstream_port)
            push_service = push.PushService(
                tmp_path / f'push-trunc-{truncate_mode}', config.owner_login, config.public_origin,
                lambda: push.project_roster(upstream('agents')),
                lambda name: {'events': []},
                lambda: {'on': False, 'supported': True},
                enabled=True, sender=lambda *_: 201, ready=lambda: True,
            )
            push_service.public_key()
            _, sub = recipient()
            headers = {'Host': 'viewer.example.ts.net:9443', 'Tailscale-User-Login': 'owner@example.test',
                       'Origin': 'https://viewer.example.ts.net:9443', 'Content-Type': 'application/json'}
            with serving(relay.make_server(config, store=Store(), push_service=push_service, test_port=0)) as port:
                con = http.client.HTTPConnection('127.0.0.1', port, timeout=4)
                try:
                    con.request('POST', '/view/push/status',
                                body=json.dumps({'subscription': sub, 'agent': 'Alpha'}).encode(),
                                headers=headers)
                    resp = con.getresponse()
                    body = json.loads(resp.read())
                finally:
                    con.close()
                expected = 'roster_timeout' if truncate_mode == 'deadline' else 'roster_unavailable'
                assert resp.status == 503 and body == {'error': expected}
                assert push_service._roster_cache is None
    finally:
        release_stall.set()


@pytest.mark.parametrize('mode', ['roster_timeout', 'roster_unavailable', 'abort', 'agent_unavailable'])
def test_push_js_maps_roster_timeout_unavailable_and_abort_to_clear_busy_message(mode):
    from pathlib import Path
    import shutil
    import subprocess

    node = shutil.which('node')
    if not node:
        pytest.skip('node is unavailable')
    source = (Path(__file__).parents[1] / 'dashboard/mobile/push.js').read_text(encoding='utf-8')
    script = r'''
const vm = require('node:vm'), assert = require('node:assert/strict');
const source = SOURCE, mode = MODE;
const busyCopy = 'This Mac is busy loading agents. Wait a moment and try again.';

class Element {
  constructor(tag = 'div') {
    this.tag = tag; this.className = ''; this.textContent = ''; this.children = [];
    this.dataset = {}; this.attrs = {}; this.disabled = false; this.checked = false;
    this._classes = new Set();
    this.classList = {
      add: (...v) => v.forEach(x => this._classes.add(x)),
      remove: (...v) => v.forEach(x => this._classes.delete(x)),
      toggle: (v, f) => { const on = f === undefined ? !this._classes.has(v) : Boolean(f); if (on) this._classes.add(v); else this._classes.delete(v); return on; },
    };
  }
  append(...values) { this.children.push(...values); }
  replaceChildren(...values) { this.children = [...values]; }
  setAttribute(k, v) { this.attrs[k] = v; }
  addEventListener() {}
  showModal() { this.open = true; }
  close() { this.open = false; }
  remove() { this.removed = true; }
}

const body = new Element('body');
const doc = {
  body,
  documentElement: { dataset: { demo: 'off' } },
  createElement: t => new Element(t),
  createElementNS: (_ns, t) => new Element(t),
  querySelectorAll: () => [],
};

const fakeSub = { toJSON: () => ({ endpoint: 'https://fcm.googleapis.com/fcm/send/' + 'a'.repeat(40), keys: { auth: 'x', p256dh: 'y' } }) };
let phase = 'open';

function abortError() {
  const err = new Error('The operation was aborted.');
  err.name = 'AbortError';
  return err;
}

const context = {
  document: doc,
  console,
  AbortController,
  MutationObserver: class { observe() {} },
  Notification: { permission: 'granted', requestPermission: async () => 'granted' },
  PushManager: function() {},
  navigator: {
    serviceWorker: {
      getRegistration: async () => ({ pushManager: { getSubscription: async () => fakeSub } }),
    },
  },
  isSecureContext: true,
  setTimeout: (fn, ms) => setTimeout(fn, ms),
  clearTimeout: id => clearTimeout(id),
  fetch: async (url) => {
    if (url === '/view/push') {
      return { ok: true, json: async () => ({ available: true, reason: '' }) };
    }
    if (url === '/view/push/status') {
      if (phase === 'open') {
        if (mode === 'abort') throw abortError();
        if (mode === 'roster_timeout' || mode === 'roster_unavailable') {
          return { ok: false, status: 503, json: async () => ({ error: mode }) };
        }
        return { ok: false, status: 409, json: async () => ({ error: mode }) };
      }
      return { ok: true, status: 200, json: async () => ({ enabled: true, reply_needed: true, finished: false, previews: false }) };
    }
    if (url === '/view/push/save') {
      if (mode === 'abort') throw abortError();
      const status = mode === 'agent_unavailable' ? 409 : 503;
      return { ok: false, status, json: async () => ({ error: mode }) };
    }
    throw new Error('unexpected url: ' + url);
  },
};
context.window = context;
vm.runInNewContext(source, context);

function findByClass(root, cls) {
  if (root.className === cls) return root;
  for (const child of root.children || []) {
    const found = findByClass(child, cls);
    if (found) return found;
  }
  return null;
}

function findInput(root, setting) {
  if (root.tag === 'input' && root.dataset && root.dataset.setting === setting) return root;
  for (const child of root.children || []) {
    const found = findInput(child, setting);
    if (found) return found;
  }
  return null;
}

const settle = async () => { for (let i = 0; i < 10; i++) await new Promise(r => setImmediate(r)); };

(async () => {
  const btn = context.OrreryMobilePush.button('Alpha');
  await settle();
  btn.onclick();
  await settle();
  const dialog = body.children.at(-1);
  const openMsg = findByClass(dialog, 'push-message').textContent;
  if (mode === 'agent_unavailable') {
    assert.equal(openMsg, 'Could not check notifications. Check the connection and try again.');
  } else {
    assert.equal(openMsg, busyCopy);
  }
  context.OrreryMobilePush.close();

  // Now open succeeds, then toggling "Work finished" fails on /view/push/save.
  phase = 'save';
  btn.onclick();
  await settle();
  const dialog2 = body.children.at(-1);
  const toggle = findInput(dialog2, 'finished');
  assert.ok(toggle);
  toggle.checked = true;
  await toggle.onchange();
  await settle();
  const saveMsg = findByClass(dialog2, 'push-message').textContent;
  const expectedSave = mode === 'agent_unavailable' ? 'This agent is no longer available.' : busyCopy;
  assert.equal(saveMsg, expectedSave);
  console.log(JSON.stringify({ ok: true, mode, openMsg, saveMsg }));
})().catch(e => { console.error(e); process.exitCode = 1; });
'''.replace('SOURCE', json.dumps(source)).replace('MODE', json.dumps(mode))
    result = subprocess.run([node, '-'], input=script, text=True, capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)['ok'] is True


@pytest.mark.parametrize('case', ['cap_abort', 'key_abort', 'remove_abort', 'subscribe_abort'])
def test_push_js_keeps_non_roster_aborts_and_push_manager_abort_distinct(case):
    from pathlib import Path
    import shutil
    import subprocess

    node = shutil.which('node')
    if not node:
        pytest.skip('node is unavailable')
    source = (Path(__file__).parents[1] / 'dashboard/mobile/push.js').read_text(encoding='utf-8')
    script = r'''
const vm = require('node:vm'), assert = require('node:assert/strict');
const source = SOURCE, kind = CASE;
const busyCopy = 'This Mac is busy loading agents. Wait a moment and try again.';
const timeoutCopy = 'The request timed out. Try again.';
const genericCopy = 'Could not update notifications. Check the connection and try again.';

class Element {
  constructor(tag = 'div') {
    this.tag = tag; this.className = ''; this.textContent = ''; this.children = [];
    this.dataset = {}; this.attrs = {}; this.disabled = false; this.checked = false;
    this._classes = new Set();
    this.classList = {
      add: (...v) => v.forEach(x => this._classes.add(x)),
      remove: (...v) => v.forEach(x => this._classes.delete(x)),
      toggle: (v, f) => { const on = f === undefined ? !this._classes.has(v) : Boolean(f); if (on) this._classes.add(v); else this._classes.delete(v); return on; },
    };
  }
  append(...values) { this.children.push(...values); }
  replaceChildren(...values) { this.children = [...values]; }
  setAttribute(k, v) { this.attrs[k] = v; }
  addEventListener() {}
  showModal() { this.open = true; }
  close() { this.open = false; }
  remove() { this.removed = true; }
}

const body = new Element('body');
const doc = {
  body,
  documentElement: { dataset: { demo: 'off' } },
  createElement: t => new Element(t),
  createElementNS: (_ns, t) => new Element(t),
  querySelectorAll: () => [],
};

const fakeSub = {
  toJSON: () => ({ endpoint: 'https://fcm.googleapis.com/fcm/send/' + 'a'.repeat(40), keys: { auth: 'x', p256dh: 'y' } }),
  unsubscribe: async () => true,
};
let failCap = false;

function abortError(msg = 'The operation was aborted.') {
  const err = new Error(msg);
  err.name = 'AbortError';
  return err;
}

const registration = {
  pushManager: {
    getSubscription: async () => (kind === 'remove_abort' ? fakeSub : null),
    subscribe: async () => {
      if (kind === 'subscribe_abort') throw abortError('Push service error');
      return fakeSub;
    },
  },
};

const context = {
  document: doc,
  console,
  atob: s => Buffer.from(s, 'base64').toString('binary'),
  Uint8Array,
  AbortController,
  MutationObserver: class { observe() {} },
  Notification: { permission: 'granted', requestPermission: async () => 'granted' },
  PushManager: function() {},
  navigator: {
    serviceWorker: {
      getRegistration: async () => registration,
      register: async () => registration,
      ready: Promise.resolve(registration),
    },
  },
  isSecureContext: true,
  setTimeout: (fn, ms) => setTimeout(fn, ms),
  clearTimeout: id => clearTimeout(id),
  fetch: async (url) => {
    if (url === '/view/push') {
      if (kind === 'cap_abort' && failCap) throw abortError();
      return { ok: true, json: async () => ({ available: true, reason: '' }) };
    }
    if (url === '/view/push/status') {
      return { ok: true, status: 200, json: async () => ({ enabled: true, reply_needed: true, finished: false, previews: false }) };
    }
    if (url === '/view/push/key') {
      if (kind === 'key_abort') throw abortError();
      return { ok: true, status: 200, json: async () => ({ key: Buffer.alloc(65, 4).toString('base64url') }) };
    }
    if (url === '/view/push/remove') {
      if (kind === 'remove_abort') throw abortError();
      return { ok: true, status: 200, json: async () => ({ enabled: false }) };
    }
    throw new Error('unexpected url: ' + url);
  },
};
context.window = context;
vm.runInNewContext(source, context);

function findByClass(root, cls) {
  if (root.className === cls) return root;
  for (const child of root.children || []) {
    const found = findByClass(child, cls);
    if (found) return found;
  }
  return null;
}

const settle = async () => { for (let i = 0; i < 12; i++) await new Promise(r => setImmediate(r)); };

(async () => {
  const btn = context.OrreryMobilePush.button('Alpha');
  await settle();
  if (kind === 'cap_abort') failCap = true;
  btn.onclick();
  await settle();
  const dialog = body.children.at(-1);
  if (kind === 'cap_abort') {
    const msg = findByClass(dialog, 'push-message').textContent;
    assert.equal(msg, timeoutCopy);
    assert.notEqual(msg, busyCopy);
  } else if (kind === 'key_abort' || kind === 'subscribe_abort') {
    const enableBtn = findByClass(dialog, 'push-enable');
    assert.ok(enableBtn);
    await enableBtn.onclick();
    await settle();
    const msg = findByClass(dialog, 'push-message').textContent;
    assert.equal(msg, kind === 'key_abort' ? timeoutCopy : genericCopy);
    assert.notEqual(msg, busyCopy);
  } else if (kind === 'remove_abort') {
    const disableBtn = findByClass(dialog, 'push-disable');
    assert.ok(disableBtn);
    await disableBtn.onclick();
    await settle();
    const msg = findByClass(dialog, 'push-message').textContent;
    assert.equal(msg, timeoutCopy);
    assert.notEqual(msg, busyCopy);
  }
  console.log(JSON.stringify({ ok: true, kind }));
})().catch(e => { console.error(e); process.exitCode = 1; });
'''.replace('SOURCE', json.dumps(source)).replace('CASE', json.dumps(case))
    result = subprocess.run([node, '-'], input=script, text=True, capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)['ok'] is True
