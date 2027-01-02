import json

import pytest
from dashboard import server
from test_model_loading import native, URL, KEY


@pytest.mark.parametrize('program', ['claude', 'codex', 'antigravity', 'dsh', 'hermes'])
def test_users_follow_launch_not_program(monkeypatch, program):
    monkeypatch.setattr(server, '_roster_response_body', lambda *args, **kw: json.dumps({'agents':[
        dict(name='Nova', running=True, act_state='wait', program=program),
        dict(name='Past', running=False), dict(name='Cloud', running=True, model='other')]}))
    monkeypatch.setattr(server, '_model_launch', lambda name: {} if name=='Cloud' else dict(url_key=KEY, model='iris'))
    assert server._model_users()[KEY, 'iris'] == [dict(name='Nova', state='waiting')]


def test_disabled(monkeypatch):
    monkeypatch.delenv('ORRERY_MODEL_COMMAND', raising=False)
    assert not server.model_controller.enabled()


def test_missing_load_plan_does_not_expose_controller_text(monkeypatch):
    controller = server.model_controller
    rows = [dict(id='iris', phase='idle', no_action_reason='/private/location'),
            dict(id='oak', phase='ready'), dict(id='pine', phase='unknown'),
            dict(id='rose', phase='loading')]
    monkeypatch.setenv('ORRERY_MODEL_COMMAND', '[]')
    monkeypatch.setattr(controller, 'read', lambda: [dict(provider='shop', url_index=0, kind='llama-swap', models=rows)])
    models = controller.inventory({('shop', 0): URL}, native, {})[0]['models']
    assert all('no_action_reason' not in m for m in models)


def test_controller_is_shared_and_filters_private_fields(monkeypatch):
    controller = server.model_controller
    calls = []
    def status(request):
        calls.append(request)
        return [dict(provider='shop', url_index=0, models=[
            dict(id='iris', phase='loading', elapsed=12, private='secret')],
            gpus=[dict(used=16, total=32, util=None, private='secret')])]
    monkeypatch.setattr(controller, 'invoke', status)
    monkeypatch.setattr(controller, '_next', 0)
    monkeypatch.setattr(controller, '_cache', None)
    monkeypatch.setenv('ORRERY_MODEL_COMMAND', '[]')
    monkeypatch.setattr(server, '_model_users', dict)
    monkeypatch.delenv('AGENTSTACK_MANAGED_SPAWN_CONFIG', raising=False)
    for _ in range(2):
        result = server.model_load_payload()
        assert result['inventory'][0]['users_unknown']
        assert result['loads'][0]['elapsed'] == 12
        assert 'secret' not in json.dumps(result)
    assert calls == [{'operation':'status'}]


def test_missing_status_preserves_names_and_only_projects_our_load(monkeypatch):
    c = server.model_controller
    now = c.time.monotonic()
    for name, value in [('_cache',None),('_next',0),('READ_INTERVAL',0),('_job',{})]:
        monkeypatch.setattr(c,name,value)
    monkeypatch.setenv('ORRERY_MODEL_COMMAND','[]')
    monkeypatch.setattr(server,'_model_users',dict)
    monkeypatch.delenv('AGENTSTACK_MANAGED_SPAWN_CONFIG',raising=False)
    def status(req):
        return [dict(provider='shop',url_index=i,busy=False,inflight=0,revision='r',
                     models=[dict(id='oak',phase='ready',slots=[0],unload=dict(drops=['oak'])),
                             dict(id='iris',phase='idle',load=dict(drops=['oak']))]) for i in (0,1)]
    monkeypatch.setattr(c,'invoke',status)
    before = server.model_load_payload()['inventory']
    assert before[1]['models'][1]['review']['token']
    def unavailable(req):
        return [status(req)[0],dict(provider='shop',url_index=1,unavailable=True,models=[],gpus=[dict(util=42)])]
    monkeypatch.setattr(c,'invoke',unavailable)
    host = server.model_load_payload()['inventory'][1]
    assert host['unavailable'] and host['inflight'] is None and host['gpus'][0]['util']==42
    assert all('no_action_reason' not in m for m in host['models'])
    assert all(m['phase']=='unknown' and not m['slots'] and 'review' not in m for m in host['models'])
    c._job.update(phase='load',server=('shop',1),model='iris',message='Loading',start=now-30)
    data = server.model_load_payload()
    assert data['inventory'][0]['models'][1]['phase']=='idle'
    assert 'no_action_reason' not in data['inventory'][1]['models'][1]
    assert data['loads']==[dict(provider='shop',url_index=1,id='iris',elapsed=data['job']['elapsed'],phase='loading')]
    assert data['job']['elapsed']>=30
    check = server.model_load_payload(check=True)['inventory'][1]
    assert check['models'][1]['phase']=='unknown'
    assert c._differences(dict(model='iris',operation='load',drops=['oak']),before[1],[check])
    monkeypatch.setattr(c,'invoke',lambda req:None)
    assert all(s['unavailable'] and not s['gpus'] for s in server.model_load_payload()['inventory'])
    c._job.clear()
    monkeypatch.setattr(c,'invoke',status)
    assert server.model_load_payload()['inventory'][1]['models'][0]['phase']=='ready'
    monkeypatch.setattr(c,'invoke',lambda req:[dict(provider='shop',url_index=1,models=[])])
    assert not server.model_load_payload()['inventory'][0]['models']


@pytest.mark.parametrize('broken', [
    {'ok':False}, 'offline', [3], [dict(url_index=0,models=[])],
    [dict(provider='shop',url_index='0',models=[])],
    [dict(provider='shop',url_index=0,models=[]),{}],
    [dict(provider='shop',url_index=0)], [dict(provider='shop',url_index=0,models=[3])],
    [dict(provider='shop',url_index=0,models=[dict(id='new')],gpus=[None])],
    [{}], [dict(provider='shop',url_index=0,models=[None])],
    [dict(provider='shop',url_index=0,models=[dict(id='-bad')])],
    [dict(provider='shop',url_index=0,models=[dict(id='new',aliases=[None])])],
])
def test_bad_status_never_replaces_names_or_restores_actions(monkeypatch, broken):
    c = server.model_controller
    for name, value in [('_cache',None),('_next',0),('READ_INTERVAL',0)]:
        monkeypatch.setattr(c,name,value)
    monkeypatch.setenv('ORRERY_MODEL_COMMAND','[]')
    host = dict(provider='shop', url_index=0)
    ready = dict(host, busy=False, revision='one', inflight=0, models=[
        dict(id='oak', aliases=['tree'], phase='ready', slots=[0], unload=dict(drops=['oak']))])
    answers = iter([[ready],broken,[dict(host,unavailable=True)],None,[dict(host,models=[])],None,[]])
    monkeypatch.setattr(c,'invoke',lambda req:next(answers))
    def read(users=None):
        return c.inventory({}, native, users or {}, check=True)
    assert read()[0]['models'][0]['review']['token']
    for _ in range(3):
        server_row, = read({(None,'tree'):[dict(name='Nova',state='working')]})
        assert server_row['unavailable'] and server_row['inflight'] is None
        row, = server_row['models']
        assert row['id']=='oak' and row['phase']=='unknown' and row['users'][0]['name']=='Nova'
        assert not row['slots'] and 'review' not in row
    assert read()[0]['models']==[]
    assert read()[0]['models']==[]
    assert read()==[]


def test_load_displays_elapsed_during_timeout_but_never_verifies_it(managed, monkeypatch):
    c, snapshot, raw, _ = managed
    token = snapshot()['inventory'][0]['models'][2]['review']['token']
    def invoke(command, timeout):
        raw.update(c._retain_names(None, [raw])[0])
        display = snapshot()['inventory']
        job = c.job_status(display)
        assert display[0]['models'][2]['phase']=='loading'
        assert display[0]['models'][2]['elapsed']==job['elapsed']
        return {'ok':True}
    monkeypatch.setattr(c,'invoke',invoke)
    c._job['start'] = c.time.monotonic()
    c._apply(token,snapshot)
    assert c.job_status()['differences'] and c.job_status()['phase']=='error'


def test_windows_roster_without_fcntl(monkeypatch):
    import http.client
    import http.server
    import sys
    from contextlib import closing

    # Force the launcher's POSIX dependency even when another test cached it.
    monkeypatch.setattr(sys, 'platform', 'win32')
    monkeypatch.setitem(sys.modules, 'fcntl', None)
    monkeypatch.setattr(server._standard_catalog_module(), 'thin_launcher', lambda: __import__('fcntl'))
    monkeypatch.delenv('ORRERY_MODEL_COMMAND', raising=False)
    monkeypatch.setattr(server, '_roster_response_body', lambda *a, **kw: b'{"agents":[]}')
    with http.server.HTTPServer(('127.0.0.1', 0), server.Handler) as httpd:
        def request(path, body=None):
            with closing(http.client.HTTPConnection(*httpd.server_address, timeout=5)) as conn:
                conn.request('GET' if body is None else 'POST', path, body, {'Content-Type': 'application/json'})
                httpd.handle_request()
                response = conn.getresponse()
                return response.status, json.loads(response.read())

        assert request('/api/agents') == (200, {'agents': []})
        monkeypatch.setenv('ORRERY_MODEL_COMMAND', '[]')
        assert request('/api/agents') == (200, {'agents': []})
        assert request('/api/model-inventory')[0] == 404
        assert request('/api/model-load') == (200, {'loads': []})
        assert request('/api/model-load?name=Sample') == (200, {'supported': False, 'load': None})
        assert request('/api/model-control', '{}')[0] == 404
        assert request('/api/find', '{"words":"sample"}') == (409, {'ok': False, 'error': 'find_unavailable'})


def test_peer_inventory_is_read_only():
    path = '/api/model-inventory'
    assert server._validate_peer_relay_target('GET', path) == (path, path)
    assert server._validate_peer_relay_target('GET', path+'?name=Nova') is None
    assert server._validate_peer_relay_target('POST', path) is None


def test_peer_control_is_post_only_without_query():
    path = '/api/model-control'
    assert server._validate_peer_relay_target('POST', path) == (path, path)
    assert server._validate_peer_relay_target('POST', path + '?extra=1') is None
    assert server._validate_peer_relay_target('GET', path) is None
    assert server._validate_peer_relay_target('HEAD', path) is None


def test_two_routes_on_one_host_and_roster_alias(monkeypatch):
    controller = server.model_controller
    other = URL.replace('/v1', '/second/v1')
    roster = [dict(name='Nova', running=True, act_state='work', model_raw='relay'),
              dict(name='Pine', running=True, act_state='wait', model='iris')]
    monkeypatch.setattr(server, '_roster_response_body', lambda *args, **kw: json.dumps(dict(agents=roster)))
    monkeypatch.setattr(server, '_model_launch', lambda n: {} if n=='Nova' else dict(model='iris', url_key=KEY))
    monkeypatch.setattr(controller, 'read', lambda: [dict(provider='shop', label='Studio', url_index=0,
        models=[dict(id='iris', base_url=other.removesuffix('/v1'), aliases=['relay'], phase='ready'),
                dict(id='iris', base_url=URL, phase='ready')])])
    result, = controller.inventory({('shop',0):URL, ('shop',1):other}, native, server._model_users())
    assert result['label'] == 'Studio' and not result['users_unknown']
    assert [(m['url_index'],m['users']) for m in result['models']] == [
        (1,[dict(name='Nova', state='working')]), (0,[dict(name='Pine', state='waiting')])]
    assert 'relay' not in json.dumps(result) and URL not in json.dumps(result)


@pytest.mark.parametrize('launch,current,running,expected', [
    ({}, 'iris', True, ['iris']),
    (dict(url_key=KEY, model='oak'), 'iris', True, ['iris', 'oak']),
    (dict(url_key=KEY, model='iris'), 'Iris 30B', True, ['iris']),
    (dict(url_key=KEY, model='iris'), 'iris', None, ['iris']),
    ({}, 'relay', True, ['iris']),
    (dict(url_key='different', model='relay'), 'relay', True, []),
    (dict(url_key=KEY, model='relay'), 'relay', True, ['iris']),
])
def test_current_model_and_connection_limit_aliases(monkeypatch, launch, current, running, expected):
    roster = [dict(name='Nova', running=running, model_raw=current, act_state='work')]
    monkeypatch.setattr(server, '_roster_response_body', lambda *a, **kw: json.dumps(dict(agents=roster)))
    monkeypatch.setattr(server, '_model_launch', lambda _: launch)
    c = server.model_controller
    monkeypatch.setattr(c, 'read', lambda: [dict(provider='shop', url_index=0, models=[
        dict(id='iris', aliases=['relay'], phase='ready'), dict(id='oak', phase='ready')])])
    host, = c.inventory({('shop',0):URL}, native, server._model_users())
    assert [m['id'] for m in host['models'] if m['users']] == expected
    if running is None:
        assert host['models'][0]['users'][0]['state'] == 'unknown'


def test_large_launch_input(monkeypatch, tmp_path):
    monkeypatch.setattr(server,'RUNTIME_DIR',str(tmp_path))
    state = tmp_path / 'child-agents' / 'Nova.json'
    state.parent.mkdir()
    state.write_text(json.dumps(dict(harness_state_dir=str(tmp_path))))
    source = tmp_path / 'input.json'
    source.write_text(json.dumps(dict(url_key=KEY, model='iris', task='x' * 90000)))
    state.chmod(0o600)
    source.chmod(0o600)
    assert server._model_launch('Nova')['url_key'] == KEY

@pytest.fixture
def managed(monkeypatch):
    c = server.model_controller
    monkeypatch.setenv('ORRERY_MODEL_COMMAND', '[]')
    monkeypatch.setenv('ORRERY_MODEL_WRITES', '0')
    monkeypatch.setattr(c, '_next', 0)
    monkeypatch.setattr(c, '_job', {})
    rows = [dict(id='oak', phase='ready', slots=[0], unload=dict(drops=['oak'])),
            dict(id='cedar', phase='ready', slots=[1]),
            dict(id='iris', phase='idle', load=dict(drops=['oak','cedar'], previous_seconds=32))]
    raw = dict(provider='shop', url_index=0, revision='one', busy=False, models=rows)
    users = {(KEY,'cedar'):[dict(name='Nova', state='waiting')]}
    monkeypatch.setattr(c, 'read', lambda:[raw])
    def snapshot(check=False):
        return dict(inventory=c.inventory({('shop',0):URL}, native, users, check=check))
    return c, snapshot, raw, users


@pytest.mark.parametrize('state', ['working', 'unknown'])
def test_other_device_busy(managed, state):
    _, snapshot, _, users = managed
    users[KEY,'cedar'][0]['state'] = state
    review = snapshot()['inventory'][0]['models'][2]['review']
    assert review['blocked'] and 'token' not in review


def test_impact_required(managed):
    _, snapshot, raw, _ = managed
    raw['models'][2]['load'] = {}
    models = snapshot()['inventory'][0]['models']
    assert 'review' not in models[1]
    assert models[2]['review']['blocked'] == 'Impact unknown.'


@pytest.mark.parametrize('change', ['revision','activity','placement'])
def test_recheck_before_submit(managed, monkeypatch, change):
    c, snapshot, raw, users = managed
    token = snapshot()['inventory'][0]['models'][2]['review']['token']
    if change == 'revision':
        raw['revision'] = 'two'
    elif change == 'placement':
        raw['models'][0]['slots'] = [1]
    else:
        users[KEY,'cedar'][0]['state'] = 'working'
    calls = []
    monkeypatch.setattr(c,'invoke',lambda *args, **kwargs: calls.append(args))
    c._apply(token, snapshot)
    assert not calls and c._job['phase'] == 'error'


@pytest.mark.parametrize('operation,verified', [('load',True),('unload',True),('load',False)])
def test_confirm_only_after_readback(managed, monkeypatch, operation, verified):
    c, snapshot, raw, _ = managed
    model = 2 if operation == 'load' else 0
    plan = snapshot()['inventory'][0]['models'][model]['review']
    assert not plan['blocked'] and '_command' not in plan
    def invoke(request, timeout):
        assert request['operation'] == operation
        assert c.submit(plan['token'], snapshot)[0] == 409
        if verified:
            for row in raw['models']:
                if row['id'] in request['drops']:
                    row['phase'] = 'idle'
            if operation == 'load':
                raw['models'][2]['phase'] = 'ready'
        return {'ok':True}
    monkeypatch.setattr(c, 'invoke', invoke)
    c._apply(plan['token'], snapshot)
    assert c._job['phase'] == ('done' if verified else 'error')


def test_active_request_blocks_even_if_busy_flag_disagrees(managed):
    _, snapshot, raw, _ = managed
    raw['inflight'] = 1
    assert 'token' not in snapshot()['inventory'][0]['models'][2]['review']


@pytest.mark.parametrize('count', [None, False, '0', 1, 0])
def test_unregistered_requires_zero_and_checks_all_routes(managed, count):
    c, _, raw, users = managed
    raw['inflight'] = count
    raw['models'][0]['aliases'] = ['remote']
    def plan():
        return c.inventory({},native,users)[0]['models'][0]['review']
    assert ('token' in plan()) == (type(count) is int and count == 0)
    users[KEY, 'remote'] = [dict(name='Nova',state='working')]
    assert 'token' not in plan()
    users.clear()
    users[None, None] = [dict(name='Unknown',state='waiting')]
    assert 'token' not in plan()
    users.clear()
    del raw['inflight']
    assert 'token' not in plan()


def test_review_and_apply_use_same_fresh_live_scope(managed, monkeypatch, tmp_path):
    c, _, raw, _ = managed
    monkeypatch.setattr(server,'_INSTANCE_SCOPE',None)
    monkeypatch.setattr(server,'_project_key',lambda:'project')
    monkeypatch.setattr(server,'_model_launch',lambda name:dict(url_key=KEY,model='oak'))
    monkeypatch.delenv('AGENTSTACK_MANAGED_SPAWN_CONFIG', raising=False)
    raw['inflight'] = 0
    observations = iter([True, True, False])
    monkeypatch.setattr(server,'_observe_display_tmux',lambda:({},next(observations)))
    states = iter(['wait','work'])
    def roster(*a,**kw):
        assert server._fresh_roster_observation()
        server._display_tmux_state()
        return [dict(name='Excluded',running=True,mail_agent_id=None,act_state='work'),
                dict(name='Nova',running=True,act_state=next(states))]
    monkeypatch.setattr(server,'build_agents',roster)
    def row(check):
        return server.model_load_payload(check=check)['inventory'][0]['models'][0]
    first = row(False)
    assert 'token' in first['review'] and len(first['users']) == 1
    assert 'token' not in row(True)['review']
    assert row(True)['review']['blocked'] == 'Agent activity unknown.'


@pytest.mark.parametrize('phase', ['idle','unknown','missing','moved'])
def test_unexpected_change_on_other_device(managed, monkeypatch, phase):
    c, snapshot, raw, users = managed
    token = snapshot()['inventory'][0]['models'][0]['review']['token']
    users[KEY,'cedar'][0]['state'] = 'working'
    assert snapshot()['inventory'][0]['models'][0]['review']['token'] == token
    def invoke(request, timeout):
        raw['models'][0]['phase'] = 'idle'
        if phase == 'missing':
            raw['models'].pop(1)
        elif phase == 'moved':
            raw['models'][1]['slots'] = [0]
        else:
            raw['models'][1]['phase'] = phase
        return {'ok':True}
    monkeypatch.setattr(c, 'invoke', invoke)
    c._job['start'] = c.time.monotonic()
    c._apply(token,snapshot)
    job = c.job_status()
    assert job['phase'] == 'error' and job['model'] == 'oak'
    assert job['differences'][0]['model'] == 'cedar'
    c._job['expires'] = 0
    assert c.job_status() is None


@pytest.mark.parametrize('outcome', ['ok', 'failed', 'timeout'])
def test_controller_command_round_trip(monkeypatch, tmp_path, outcome):
    """Real Handler, temporary HTTP listener, synthetic controller and roster."""
    import http.client
    from contextlib import closing
    import http.server
    import sys
    import threading

    c = server.model_controller
    manifest = tmp_path / 'catalog.json'
    manifest.write_text(json.dumps(dict(backends=dict(shop=dict(model_source='server', urls=[URL])))))
    fixture = """
import json, sys
from pathlib import Path
request = json.load(sys.stdin)
path = Path(sys.argv[1])
if request['operation'] == 'status':
    phase = 'idle' if path.exists() else 'ready'
    print(json.dumps([dict(provider='shop', url_index=0, busy=False, revision='one',
        models=[dict(id='iris', phase=phase, unload=dict(drops=['iris']))])]))
else:
    import time
    path.write_text(json.dumps(request))
    time.sleep(float(sys.argv[2]))
    print(json.dumps(dict(ok=sys.argv[3]=='ok',reason='capacity')))
"""
    output = tmp_path / 'received.json'
    import os
    delay = '30' if outcome == 'timeout' else os.environ.get('ORRERY_TEST_FAKE_MODEL_DELAY','0') if outcome == 'ok' else '0'
    monkeypatch.setenv('ORRERY_MODEL_COMMAND', json.dumps([sys.executable, '-c', fixture, str(output), delay, outcome]))
    monkeypatch.setattr(c, '_recent', [])
    if outcome == 'timeout':
        invoke = c.invoke
        monkeypatch.setattr(c, 'invoke', lambda request, timeout=3.3:
                            invoke(request, timeout=1 if request['operation']!='status' else timeout))
    monkeypatch.setenv('AGENTSTACK_MANAGED_SPAWN_CONFIG', str(manifest))
    monkeypatch.delenv('ORRERY_MODEL_WRITES', raising=False)
    for attr, value in [('_next',0), ('_cache',None), ('_job',{}), ('READ_INTERVAL',0)]:
        monkeypatch.setattr(c, attr, value)
    monkeypatch.setattr(server,'_roster_response_body',lambda *a, **kw:b'{"agents":[]}')
    monkeypatch.setattr(server,'build_agents',lambda **kw:[])
    completed = threading.Event()
    original = c._apply
    def observe(*args):
        try:
            original(*args)
        finally:
            completed.set()
    monkeypatch.setattr(c,'_apply',observe)
    with http.server.HTTPServer(('127.0.0.1',0), server.Handler) as httpd:
        def request(method, path, body=None, headers=None):
            with closing(http.client.HTTPConnection(*httpd.server_address, timeout=6)) as conn:
                conn.request(method, path, body, headers or {})
                httpd.handle_request()
                response = conn.getresponse()
                reply = response.read()
                return response.status, json.loads(reply) if response.status < 300 else reply
        code, data = request('GET','/api/model-inventory')
        assert code == 200
        token = data['inventory'][0]['models'][0]['review']['token']
        post = ('POST','/api/model-control',json.dumps(dict(token=token)))
        headers = {'Content-Type':'application/json'}
        assert request(*post, {**headers,'Sec-Fetch-Site':'cross-site'})[0] == 403
        assert not output.exists()
        status, receipt = request(*post, headers)
        assert status == 202
        assert completed.wait(timeout=6+float(delay))
        result, = c.receipts()
        status, roster = request('GET', '/api/agents')
        assert status == 200 and roster == dict(agents=[], model_inventory=True, model_results=[result])
        assert result['ticket'] == receipt['ticket']
        assert result['phase'] == c.job_status()['phase'] == ('done' if outcome=='ok' else 'error')
        assert {'ok':'verified','failed':'Not enough memory','timeout':'Timed out'}[outcome] in result['message']
        assert c.job_status()['server'] == ('shop', 0)
        assert json.loads(output.read_text()) == dict(operation='unload',model='iris',drops=['iris'],
                                                     revision='one',provider='shop',url_index=0)


def _start_fake_server(handler_cls):
    import http.server
    import threading
    httpd = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler_cls)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, f'http://127.0.0.1:{httpd.server_address[1]}/v1', thread


def _reset_direct():
    c = server.model_controller
    server.model_loading._unsupported.clear()
    server.model_loading._known.clear()
    c._cache = None
    c._next = 0.0
    c._job.clear()


def test_direct_llama_swap_unload_only_and_plain_ok(monkeypatch):
    import http.server
    state = {'running': [{'model': 'org/oak', 'state': 'ready', 'name': 'Oak', 'cmd': 'secret', 'proxy': 'http://x'}],
             'posts': [], 'gets': []}

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            state['gets'].append(self.path)
            if self.path == '/running':
                body = json.dumps({'running': state['running']}).encode()
            elif self.path == '/v1/models':
                body = json.dumps({'data': [
                    {'id': 'org/oak', 'owned_by': 'llama-swap'},
                    {'id': 'iris', 'owned_by': 'llama-swap'}]}).encode()
            else:
                self.send_response(404); self.end_headers(); return
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(body)
        def do_POST(self):
            state['posts'].append(self.path)
            if self.path == '/api/models/unload/org/oak':
                state['running'] = []
                self.send_response(200)
                self.send_header('Content-Type', 'text/plain')
                self.end_headers()
                self.wfile.write(b'OK')
                return
            self.send_response(404); self.end_headers()

    _reset_direct()
    monkeypatch.delenv('ORRERY_MODEL_COMMAND', raising=False)
    c = server.model_controller
    monkeypatch.setattr(c, 'READ_INTERVAL', 0)
    httpd, url, thread = _start_fake_server(Handler)
    try:
        servers = {('shop', 0): url}
        fb = server.model_loading.builtin_controller(servers, native, {'shop': 'Workshop'})
        monkeypatch.setattr(c, '_fallback', fb)
        entries = c.read()
        assert len(entries) == 1
        assert 'secret' not in json.dumps(entries) and 'proxy' not in json.dumps(entries)
        inv = c.inventory(servers, native, {}, check=True)
        oak, iris = inv[0]['models']
        assert oak['review']['operation'] == 'unload' and oak['review']['inflight_unknown'] is True
        assert 'review' not in iris  # llama-swap has no load endpoint
        assert iris['no_action_reason'] == 'manual_load_unsupported'
        assert 'no_action_reason' not in oak
        token = oak['review']['token']
        # Working agent blocks unload.
        blocked = c.inventory(
            servers, native, {(native.url_key(url), 'org/oak'): [{'name': 'Nova', 'state': 'working'}]},
            check=True)
        assert blocked[0]['models'][0]['review']['blocked']
        # Waiting agent is allowed and succeeds with plain-text OK.
        def snap(check=False):
            return {'inventory': c.inventory(servers, native, {}, check=check)}
        c._job['start'] = c.time.monotonic()
        c._apply(token, snap)
        assert state['posts'] == ['/api/models/unload/org/oak']
        assert c.job_status()['phase'] == 'done'
        assert c.job_status()['server'] == ('shop', 0)
    finally:
        httpd.shutdown(); httpd.server_close(); thread.join(timeout=5)


def test_direct_router_load_blocks_other_working_model_and_allows_eviction(monkeypatch):
    import http.server
    state = {
        'models': {
            'oak': {'value': 'loaded'},
            'iris': {'value': 'unloaded'},
            'pine': {'value': 'unloaded'},
            'cedar': {'value': 'sleeping'},
            'moss': {'value': 'incomplete'},
            'fern': {'value': 'downloading'},
            'reed': {'value': 'weird'},
        },
        'posts': [],
        'fail_next': False,
        'pending_load': None,
        'polls': 0,
        'load_outcome': 'loaded',
    }

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            if self.path == '/models':
                if state['pending_load']:
                    state['polls'] += 1
                    target = state['pending_load']
                    if state['polls'] >= 2:
                        if state['load_outcome'] == 'loaded':
                            # Simulate LRU eviction of oak while loading target.
                            state['models']['oak'] = {'value': 'unloaded'}
                            state['models'][target] = {'value': 'loaded'}
                        else:
                            state['models'][target] = {'value': 'unloaded', 'failed': True, 'exit_code': 1}
                        state['pending_load'] = None
                data = [{'id': mid, 'status': st} for mid, st in state['models'].items()]
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'data': data}).encode())
                return
            self.send_response(404); self.end_headers()
        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get('Content-Length', 0) or 0))
            body = json.loads(raw)
            state['posts'].append((self.path, body))
            if state['fail_next']:
                self.send_response(500); self.end_headers(); return
            if self.path == '/models/load':
                # Real llama.cpp router returns success before the model finishes loading.
                state['models'][body['model']] = {'value': 'loading'}
                state['pending_load'] = body['model']
                state['polls'] = 0
            elif self.path == '/models/unload?wait=1':
                state['models'][body['model']] = {'value': 'unloaded'}
            else:
                self.send_response(404); self.end_headers(); return
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(b'{"success":true}')

    _reset_direct()
    c = server.model_controller
    monkeypatch.delenv('ORRERY_MODEL_COMMAND', raising=False)
    monkeypatch.setattr(server.model_loading, 'LOAD_POLL_SECONDS', 0.01)
    monkeypatch.setattr(c, 'READ_INTERVAL', 0)
    httpd, url, thread = _start_fake_server(Handler)
    try:
        servers = {('shop', 0): url}
        uk = native.url_key(url)
        fb = server.model_loading.builtin_controller(servers, native)
        monkeypatch.setattr(c, '_fallback', fb)
        by_id = {m['id']: m for m in c.inventory(servers, native, {}, check=True)[0]['models']}
        # sleeping, incomplete, downloading, and unknown status show no button and do not block others.
        for name in ('cedar', 'moss', 'fern', 'reed'):
            assert by_id[name]['phase'] == 'unknown' and 'review' not in by_id[name]
        assert not by_id['oak']['review']['blocked']
        assert not by_id['iris']['review']['blocked']
        # Working agent on oak blocks loading iris because drops are unknown.
        working_users = {(uk, 'oak'): [{'name': 'Nova', 'state': 'working'}]}
        inv_blocked = c.inventory(servers, native, working_users, check=True)
        iris_blocked = next(m for m in inv_blocked[0]['models'] if m['id'] == 'iris')
        assert iris_blocked['review']['blocked'] and 'token' not in iris_blocked['review']
        assert iris_blocked['review']['drops_unknown'] is True
        assert iris_blocked['review']['inflight_unknown'] is True
        # Waiting agent on oak allows loading iris and names Pine.
        waiting_users = {(uk, 'oak'): [{'name': 'Pine', 'state': 'waiting'}]}
        inv_ok = c.inventory(servers, native, waiting_users, check=True)
        iris_ok = next(m for m in inv_ok[0]['models'] if m['id'] == 'iris')
        assert iris_ok['review']['waiting'] == ['Pine']
        token = iris_ok['review']['token']
        def snap(check=False):
            return {'inventory': c.inventory(servers, native, waiting_users, check=check)}
        c._job['start'] = c.time.monotonic()
        c._apply(token, snap)
        assert state['posts'] == [('/models/load', {'model': 'iris'})]
        assert c.job_status()['phase'] == 'done'
        assert c.job_status()['server'] == ('shop', 0)
        waiting_users.clear()
        # Async load failure (loading -> unloaded + failed/exit_code) reports load_failed without retry.
        state['load_outcome'] = 'failed'
        pine = next(m for m in c.inventory(servers, native, {}, check=True)[0]['models']
                    if m['id'] == 'pine')
        c._job.clear(); c._job['start'] = c.time.monotonic()
        c._apply(pine['review']['token'], snap)
        assert c.job_status()['phase'] == 'error'
        assert 'failed to load' in c.job_status()['message'].lower()
        assert len(state['posts']) == 2
        # Unload succeeds even while sleeping/incomplete/downloading/unknown models exist.
        iris_loaded = next(m for m in c.inventory(servers, native, {}, check=True)[0]['models']
                           if m['id'] == 'iris')
        c._job.clear(); c._job['start'] = c.time.monotonic()
        c._apply(iris_loaded['review']['token'], snap)
        assert c.job_status()['phase'] == 'done'
        assert c.job_status()['server'] == ('shop', 0)
        assert state['posts'][-1] == ('/models/unload?wait=1', {'model': 'iris'})
        # HTTP 500 reports Result unknown (not refused) and does NOT retry.
        state['fail_next'] = True
        pine2 = next(m for m in c.inventory(servers, native, {}, check=True)[0]['models']
                     if m['id'] == 'pine')
        c._job.clear(); c._job['start'] = c.time.monotonic()
        c._apply(pine2['review']['token'], snap)
        assert c.job_status()['phase'] == 'error'
        assert 'Result unknown' in c.job_status()['message']
        assert len(state['posts']) == 4
        # Timeout during POST reports Timed out (not refused) and does NOT retry.
        state['fail_next'] = False
        pine_to = next(m for m in c.inventory(servers, native, {}, check=True)[0]['models']
                       if m['id'] == 'pine')
        monkeypatch.setattr(server.model_loading, 'LOAD_TIMEOUT', 0.05)
        monkeypatch.setattr(server.model_loading, '_post',
                            lambda *a, **kw: (_ for _ in ()).throw(TimeoutError('timed out')))
        c._job.clear(); c._job['start'] = c.time.monotonic()
        c._apply(pine_to['review']['token'], snap)
        assert c.job_status()['phase'] == 'error'
        assert 'Timed out' in c.job_status()['message']
        assert len(state['posts']) == 4
        # Revision change before POST aborts without sending POST.
        state['fail_next'] = False
        pine3 = next(m for m in c.inventory(servers, native, {}, check=True)[0]['models']
                     if m['id'] == 'pine')
        state['models']['oak'] = {'value': 'loaded'}
        res = fb(pine3['review']['_command'])
        assert res == {'ok': False, 'reason': 'changed'}
        assert len(state['posts']) == 4
    finally:
        httpd.shutdown(); httpd.server_close(); thread.join(timeout=5)


@pytest.mark.parametrize('kind', ['single', 'lmstudio', 'unknown'])
def test_direct_ignores_unsupported_servers_and_never_posts(monkeypatch, kind):
    import http.server
    posts = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            if kind == 'single' and self.path == '/models':
                body = json.dumps({'data': [{'id': 'solo'}]})
            elif kind == 'ollama' and self.path in ('/api/tags', '/api/ps'):
                body = json.dumps({'models': [{'name': 'm'}]})
            elif kind == 'lmstudio' and self.path == '/api/v1/models':
                body = json.dumps({'models': [{'key': 'm', 'loaded_instances': []}]})
            else:
                self.send_response(404); self.end_headers(); return
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(body.encode())
        def do_POST(self):
            posts.append(self.path)
            self.send_response(500); self.end_headers()

    _reset_direct()
    httpd, url, thread = _start_fake_server(Handler)
    try:
        fb = server.model_loading.builtin_controller({('shop', 0): url}, native)
        assert fb({'operation': 'status'}) == [] and posts == []
    finally:
        httpd.shutdown(); httpd.server_close(); thread.join(timeout=5)


def test_direct_blocks_alias_and_idle_agents_on_same_route(monkeypatch):
    c = server.model_controller
    servers = {('shop', 0): URL}
    entry = dict(provider='shop', url_index=0, revision='r1', busy=False,
                 models=[dict(id='oak', phase='ready', unload=dict(drops=['oak'], inflight_unknown=True)),
                         dict(id='other', phase='ready', unload=dict(drops=['other'], inflight_unknown=True)),
                         dict(id='iris', phase='idle', load=dict(drops_unknown=True, inflight_unknown=True))])
    monkeypatch.setattr(c, '_fallback', lambda req: [entry])
    monkeypatch.setattr(c, 'READ_INTERVAL', 0)
    monkeypatch.setattr(c, '_cache', None)
    monkeypatch.setattr(c, '_next', 0.0)
    monkeypatch.delenv('ORRERY_MODEL_COMMAND', raising=False)
    # Working agent under an alias blocks both unload of oak and load of iris.
    alias_users = {(KEY, 'fast'): [dict(name='Nova', state='working')]}
    inv = {m['id']: m for m in c.inventory(servers, native, alias_users)[0]['models']}
    assert inv['oak']['review']['blocked'] and inv['iris']['review']['blocked']
    # Working agent on an idle model row also blocks both.
    idle_users = {(KEY, 'iris'): [dict(name='Nova', state='working')]}
    inv2 = {m['id']: m for m in c.inventory(servers, native, idle_users)[0]['models']}
    assert inv2['oak']['review']['blocked'] and inv2['iris']['review']['blocked']
    # Working agent strictly on another ready model blocks load (unknown drops) but not unload of oak.
    other_users = {(KEY, 'other'): [dict(name='Nova', state='working')]}
    inv3 = {m['id']: m for m in c.inventory(servers, native, other_users)[0]['models']}
    assert not inv3['oak']['review']['blocked'] and inv3['iris']['review']['blocked']
    # Unmatched agent guard also applies to external ORRERY_MODEL_COMMAND controllers.
    monkeypatch.setenv('ORRERY_MODEL_COMMAND', '[]')
    cmd_entry = dict(provider='shop', url_index=0, revision='r1', busy=False, inflight=0,
                     models=[dict(id='oak', phase='ready', unload=dict(drops=['oak']))])
    monkeypatch.setattr(c, 'invoke', lambda req, **kw: [cmd_entry])
    c._next = 0.0
    inv4 = c.inventory(servers, native, alias_users)
    assert inv4[0]['models'][0]['review']['blocked']


def test_unconfigured_and_keyed_servers_stay_silent_and_command_wins(monkeypatch, tmp_path):
    _reset_direct()
    monkeypatch.delenv('ORRERY_MODEL_COMMAND', raising=False)
    monkeypatch.delenv('AGENTSTACK_MANAGED_SPAWN_CONFIG', raising=False)
    assert not server._has_model_inventory()
    assert server.model_load_payload() == {'loads': []}

    manifest = tmp_path / 'catalog.json'
    manifest.write_text(json.dumps({'backends': {
        'keyed': {'model_source': 'server', 'urls': [URL], 'credential_ref': {'store': 'keychain'}}}}))
    monkeypatch.setenv('AGENTSTACK_MANAGED_SPAWN_CONFIG', str(manifest))
    assert not server._has_model_inventory()
    assert server.model_load_payload() == {'loads': []}

    # Separate connections coexist: external command owns ('other', 1000000) while direct handles ('shop', 0).
    manifest.write_text(json.dumps({'backends': {
        'shop': {'model_source': 'server', 'urls': [URL], 'credential_ref': {'store': 'none'}}}}))
    order = []
    c = server.model_controller
    for attr, val in [('_cache', None), ('_next', 0)]:
        monkeypatch.setattr(c, attr, val)
    monkeypatch.setenv('ORRERY_MODEL_COMMAND', '[]')
    seen_servers = []
    def fake_builtin(servers, *a, **kw):
        seen_servers.append(dict(servers))
        return lambda req: []
    monkeypatch.setattr(server.model_loading, 'builtin_controller', fake_builtin)
    def fake_cmd(req, **kw):
        order.append('server')
        return [dict(provider='other', url_index=1000000, busy=False, revision='r1',
                     models=[dict(id='oak', phase='ready', unload=dict(drops=['oak']))])]
    monkeypatch.setattr(c, 'invoke', fake_cmd)
    monkeypatch.setattr(server, '_model_users', lambda: (order.append('users') or {}))
    payload = server.model_load_payload()
    assert order == ['server', 'users']
    assert seen_servers == [{('shop', 0): URL}]
    assert payload['inventory'][0]['models'][0]['review']['blocked'] == 'Agent activity unknown.'

    # Same connection: external command wins and direct HTTP is excluded.
    seen_servers.clear()
    monkeypatch.setattr(c, 'invoke', lambda req, **kw: [dict(
        provider='shop', url_index=0, unavailable=True, models=[])])
    c._next = 0.0
    same_payload = server.model_load_payload()
    assert seen_servers == []
    assert same_payload['inventory'][0]['unavailable'] is True


def test_direct_one_hanging_server_keeps_other_within_relay_deadline(monkeypatch):
    import http.server
    import time

    class Hang(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            time.sleep(3.0)
            self.send_response(404); self.end_headers()

    class Good(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            if self.path == '/models':
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'data': [
                    {'id': 'oak', 'status': {'value': 'loaded'}},
                    {'id': 'bad name', 'status': {'value': 'unloaded'}}]}).encode())
                return
            self.send_response(404); self.end_headers()

    class Junk(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            self.wfile.write(b'NOT-HTTP\r\n\r\n')

    _reset_direct()
    hang_srv, hang_url, hang_t = _start_fake_server(Hang)
    good_srv, good_url, good_t = _start_fake_server(Good)
    junk_srv, junk_url, junk_t = _start_fake_server(Junk)
    try:
        fb = server.model_loading.builtin_controller(
            {('dead', 0): hang_url, ('live', 0): good_url, ('junk', 0): junk_url}, native)
        started = time.monotonic()
        entries = fb({'operation': 'status'})
        elapsed = time.monotonic() - started
        # Never-known hanging or non-HTTP servers are skipped (not shown as unavailable) and cached 60s.
        assert [e['provider'] for e in entries] == ['live']
        assert [m['id'] for m in entries[0]['models']] == ['oak']
        assert elapsed < 3.0
        # Previously-known server that later fails reports unavailable: True.
        server.model_loading._known.add(native.url_key(junk_url))
        server.model_loading._unsupported.pop(native.url_key(junk_url), None)
        entries2 = fb({'operation': 'status'})
        by_p = {e['provider']: e for e in entries2}
        assert by_p['junk'].get('unavailable') is True and 'dead' not in by_p
    finally:
        hang_srv.shutdown(); hang_srv.server_close(); hang_t.join(timeout=5)
        good_srv.shutdown(); good_srv.server_close(); good_t.join(timeout=5)
        junk_srv.shutdown(); junk_srv.server_close(); junk_t.join(timeout=5)


@pytest.mark.parametrize('mode,expected', [
    ('timeout', 'Timed out'),
    ('disconnect', 'Result unknown'),
    ('junk', 'Result unknown'),
    ('500', 'Result unknown'),
    ('refused', 'refused'),
])
def test_direct_post_error_messages_distinguish_unknown_from_refused(monkeypatch, mode, expected):
    import http.server
    import time

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            if self.path == '/models':
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({'data': [{'id': 'oak', 'status': {'value': 'loaded'}}]}).encode())
                return
            self.send_response(404); self.end_headers()
        def do_POST(self):
            self.rfile.read(int(self.headers.get('Content-Length', 0) or 0))
            if mode == 'timeout':
                time.sleep(0.3)
            elif mode == 'disconnect':
                self.connection.close()
                return
            elif mode == 'junk':
                self.wfile.write(b'NOT-HTTP\r\n\r\n')
                return
            elif mode == '500':
                self.send_response(500); self.end_headers(); return
            elif mode == 'refused':
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(b'{"success":false}')

    _reset_direct()
    c = server.model_controller
    monkeypatch.delenv('ORRERY_MODEL_COMMAND', raising=False)
    monkeypatch.setattr(c, 'READ_INTERVAL', 0)
    monkeypatch.setattr(server.model_loading, 'UNLOAD_TIMEOUT', 0.08)
    httpd, url, thread = _start_fake_server(Handler)
    try:
        servers = {('shop', 0): url}
        fb = server.model_loading.builtin_controller(servers, native)
        monkeypatch.setattr(c, '_fallback', fb)
        oak = c.inventory(servers, native, {}, check=True)[0]['models'][0]
        def snap(check=False):
            return {'inventory': c.inventory(servers, native, {}, check=check)}
        c._job['start'] = c.time.monotonic()
        c._apply(oak['review']['token'], snap)
        assert c.job_status()['phase'] == 'error'
        assert expected in c.job_status()['message']
    finally:
        httpd.shutdown(); httpd.server_close(); thread.join(timeout=5)


def test_command_two_servers_and_empty_drops_load_stay_enabled(monkeypatch):
    c = server.model_controller
    url2 = URL.replace('/v1', '/two/v1')
    servers = {('shop', 0): URL, ('shop', 1): url2}
    entries = [
        dict(provider='shop', url_index=0, revision='r1', busy=False, inflight=0, models=[
            dict(id='oak', phase='ready', unload=dict(drops=['oak'])),
            dict(id='iris', phase='idle', load=dict(drops=[]))]),
        dict(provider='shop', url_index=1, revision='r2', busy=False, inflight=0, models=[
            dict(id='oak', phase='ready', unload=dict(drops=['oak']))]),
    ]
    monkeypatch.setenv('ORRERY_MODEL_COMMAND', '[]')
    monkeypatch.setattr(c, 'READ_INTERVAL', 0)
    monkeypatch.setattr(c, '_cache', None)
    monkeypatch.setattr(c, '_next', 0.0)
    monkeypatch.setattr(c, 'invoke', lambda req, **kw: entries)
    # Agent on server #2's ready oak must NOT block server #1's buttons.
    users = {(native.url_key(url2), 'oak'): [dict(name='Nova', state='working')]}
    inv = c.inventory(servers, native, users)
    assert not inv[0]['models'][0]['review']['blocked']
    assert not inv[0]['models'][1]['review']['blocked']
    # Working agent on unloaded iris must NOT block a drops: [] load.
    users2 = {(KEY, 'iris'): [dict(name='Nova', state='working')]}
    inv2 = c.inventory(servers, native, users2)
    assert not inv2[0]['models'][1]['review']['blocked']
