"""Exercise launch admission and desktop forwarding with ephemeral HTTP fixtures."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import http.client
import json
import threading
from urllib.parse import parse_qs, urlsplit

import pytest

from dashboard import mobile_relay as relay
from dashboard.mobile_spawn import MobileSpawn
from test_mobile_relay import Store, serving


CATALOG = {
    'providers':[
        {'id':'codex','label':'Codex','efforts':['low','high'],'effort_default':'low',
         'models':[{'id':'fixture-model','default':True,'url_index':2,'url_key':'catalog-key'}],
         'harnesses':[{'id':'codex-cli','available':True,'default':True},
                      {'id':'dsh','available':True},{'id':'hermes','available':False}]},
    ],
    'dirs':[{'path':'/workspace','label':'Workspace'},{'path':'/unavailable','exists':False}],
}
OWNER = 'owner@example.test'
ORIGIN = 'https://viewer.example.ts.net:9443'
HEADERS = {'Host':'viewer.example.ts.net:9443','Origin':ORIGIN,'Tailscale-User-Login':OWNER,
           'Content-Type':'application/json'}
RECEIPT = 'b'*32


class Input:
    enabled = True
    epoch = 'a'*32

    def __init__(self, api):
        self.api = api

    def call(self, operation):
        assert operation == 'capability'
        return {'contract':'orrery-mobile-pane-v1','enabled':self.enabled,'epoch':self.epoch,'api':self.api}


def request(port, method, path, body=None, headers=HEADERS):
    connection = http.client.HTTPConnection('127.0.0.1', port, timeout=4)
    try:
        connection.request(method, path, json.dumps(body) if body is not None else None, headers=headers)
        response = connection.getresponse()
        return response.status, json.load(response)
    finally:
        connection.close()


def fixture(log, *, catalog=CATALOG, launch_result=None, status_result=None, folders=None):
    class Upstream(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def respond(self, data, status=200):
            payload = json.dumps(data).encode()
            self.send_response(status)
            self.send_header('Content-Type','application/json')
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):
            log.append(self.path)
            if self.path == '/telemetry/spawn-catalog':
                self.respond(catalog)
            elif self.path == '/telemetry/demo':
                self.respond({'version': 1, 'on': False, 'words': [], 'identity': None})
            elif self.path == '/api/spawn-status?name=FixtureCurie':
                self.respond(status_result or {'ok':True,'name':'FixtureCurie','state':'ready','detail':'internal'})
            elif folders and urlsplit(self.path).path in {'/api/fs/dirs', '/api/fs/dir-search'}:
                self.respond(*folders(urlsplit(self.path)))
            elif self.path.startswith('/api/fs/dirs?mode=scope&'):
                path = parse_qs(urlsplit(self.path).query)['path'][0]
                self.respond({'path': path, 'roots': [path]})
            else:
                self.respond({'ok':False}, 404)

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            log.append((self.path, body))
            result = launch_result or {'ok':True,'child_name':'FixtureCurie','pending':True}
            self.respond(result, 202 if result['ok'] else 400)

    return ThreadingHTTPServer(('127.0.0.1', 0), Upstream)


def payload(catalog, *, configurable=True):
    return {'catalog':catalog['catalog'], 'receipt':RECEIPT, 'model':0, 'directory':0,
            'harness':'codex-cli', 'task':'Check the result.\nReport errors.',
            'role':'Review' if configurable else '', 'effort':'high',
            'browser':configurable, 'computer':configurable}


@pytest.mark.parametrize('api', [31,34])
def test_mobile_launch_reuses_catalog_and_dashboard_and_checks_receipt_once(api):
    calls = []
    entitlement = Input(api)
    configurable = api == 31
    with serving(fixture(calls)) as dashboard, serving(fixture(calls)) as desktop:
        config = relay.Config(OWNER, ORIGIN, upstream_port=dashboard, cockpit_port=desktop,
                              input_enabled=True, phone_policy_reviewed=True)
        server = relay.make_server(config,store=Store(),input_client=entitlement,test_port=0)
        with serving(server) as port:
            status, catalog = request(port,'GET','/view/spawn')
            assert status == 200 and catalog['configurable'] is configurable
            assert catalog['directories'] == [{'path':'/workspace','label':'Workspace'}]
            assert len(catalog['models'][0]['harnesses']) == 2
            assert 'url_key' not in catalog['models'][0]
            value = payload(catalog,configurable=configurable)
            assert request(port,'POST','/view/spawn',dict(value, directory=1))[0] == 400
            assert request(port,'POST','/view/spawn',dict(value, effort='invalid'))[0] == 400
            if not configurable:
                assert request(port,'POST','/view/spawn',dict(value, role='Refused'))[0] == 400
            assert request(port,'POST','/view/spawn',value,headers={**HEADERS,'Origin':'https://other.example.ts.net'})[0] == 403
            for _ in range(2):
                assert request(port,'POST','/view/spawn',value) == (200,{'state':'launching','name':'FixtureCurie'})
            expected = {'task':value['task'],'model':'fixture-model','provider':'codex','dir':'/workspace',
                        'standalone':True,'headless':True,'async':True,'effort':'high',
                        'url_index':2,'url_key':'catalog-key','require_spawn_root':True}
            if configurable:
                expected.update(role='Review',tools={'mcp':['cua-driver'],'browser':{}})
            scope = '/api/fs/dirs?mode=scope&path=%2Fworkspace'
            assert calls == ['/telemetry/spawn-catalog', scope, scope, scope, ('/api/spawn',expected)]
            query = '/view/spawn/status?receipt=' + RECEIPT
            assert request(port,'GET',query) == (200,{'state':'ready','name':'FixtureCurie'})
            assert calls[-1] == '/api/spawn-status?name=FixtureCurie'
            entitlement.epoch = 'c'*32
            assert request(port,'GET',query)[0] == 404
            assert request(port,'POST','/view/spawn',dict(value,receipt='c'*32))[0] == 409
            entitlement.enabled = False
            assert request(port,'GET','/view/spawn')[0] == 404
            assert request(port,'POST','/view/spawn',value)[0] == 404
            assert len(calls) == 6


def test_read_only_relay_denies_spawn_before_upstream():
    config = relay.Config(OWNER, ORIGIN)
    with serving(relay.make_server(config,store=Store(),test_port=0)) as port:
        assert request(port,'GET','/view/spawn')[0] == 404
        assert request(port,'POST','/view/spawn',{})[0] == 405


def test_mobile_preserves_workspace_restriction_and_uses_fixed_rejection_reason():
    provider = {'id':'opencode-go', 'label':'OpenCode Go', 'workspace_restricted':True, 'relayed':True,
                'allowed_workspaces':['/fixture/private-allowlist'],
                'models':[{'id':'fixture-model'}], 'harnesses':[{'id':'hermes','available':True}]}
    launches = []
    def launch(body):
        launches.append(body)
        return {'ok':False, 'error_code':'connection_workspace_not_allowed',
                'error':'/fixture/private-upstream-detail'}
    store = MobileSpawn(lambda: {**CATALOG, 'providers':[provider]}, launch, lambda _: {})
    catalog = store.catalog('a'*32, configurable=True)
    assert catalog['models'][0]['workspace_restricted'] is True
    assert catalog['models'][0]['relayed'] is True
    assert 'private-allowlist' not in json.dumps(catalog)
    value = dict(payload(catalog), harness='hermes', effort=None, computer=False, browser=False)
    assert store.launch('a'*32, value) == {
        'state':'failed', 'failure_reason':'workspace_not_allowed',
        'failure_stage':'settings',
        'failure_text':'The launch folder cannot be used. Choose another folder.'}
    assert launches[0]['tools'] == {'screen_off':True, 'browser_off':True}


def test_standalone_antigravity_lists_and_launches_fixed_effort_models():
    model = 'gemini-pro-orchestrator-argon'
    provider = {'id':'gemini','efforts':['low','high'],'model_efforts':{model:[]},
                'capabilities':{'standalone':True, 'effort_required':True},
                'models':[{'id':model,'default':True}],
                'harnesses':[{'id':'antigravity','available':True,'default':True}]}
    submitted = []
    def launch(body):
        submitted.append(body)
        return {'ok':True,'child_name':'FixtureCurie'}

    store = MobileSpawn(lambda: {**CATALOG, 'providers':[provider]}, launch, lambda _: {})
    catalog = store.catalog('a'*32, configurable=False)
    route = catalog['models'][0]['harnesses'][0]
    assert route['efforts'] == [] and route['effort_required'] is False
    request = dict(payload(catalog, configurable=False), harness='antigravity', effort=None)
    assert store.launch('a'*32, request) == {'state':'ready','name':'FixtureCurie'}
    assert submitted[0]['model'] == model and 'effort' not in submitted[0]


def test_antigravity_catalog_groups_effort_variants_and_keeps_the_native_launch_id():
    first = 'gemini-4-neon-high'
    fixed = 'gemini-pro-orchestrator-low'
    provider = {
        'id':'gemini', 'efforts':['low','high'], 'model_efforts':{fixed:[]},
        'effort_default':'high',
        'capabilities':{'standalone':True, 'effort_required':True},
        'models':[{'id':first}, {'id':'gemini-4-neon-low', 'default':True},
                  {'id':fixed}, {'id':'gemini-fixture-extra'}],
        'overflow_models':[fixed],
        'harnesses':[{'id':'antigravity', 'available':True, 'default':True}],
    }
    submitted = []
    def launch(body):
        submitted.append(body)
        return {'ok':True, 'child_name':'FixtureCurie'}

    store = MobileSpawn(lambda: {**CATALOG, 'providers':[provider]}, launch, lambda _: {})
    catalog = store.catalog('a'*32, configurable=False)
    neon, pinned, other = catalog['models']
    assert (neon['model'], neon['label'], neon['default']) == (first, 'gemini-4-neon', True)
    assert neon['harnesses'][0]['default_effort'] == 'high'
    assert 'overflow' not in neon
    assert pinned['model'] == fixed and pinned['overflow'] is True and 'label' not in pinned
    assert pinned['harnesses'][0]['effort_required'] is False
    assert other['model'] == 'gemini-fixture-extra' and 'label' not in other
    request = dict(payload(catalog, configurable=False), harness='antigravity', effort='low')
    assert store.launch('a'*32, request) == {'state':'ready', 'name':'FixtureCurie'}
    assert submitted[0]['model'] == first and submitted[0]['effort'] == 'low'


@pytest.mark.parametrize('unsuffixed_first', [True, False])
def test_antigravity_keeps_unsuffixed_and_effort_family_launches_separate(unsuffixed_first):
    base = 'gemini-4-neon'
    representative = base + '-xhigh'
    other_variant = base + '-medium'
    provider = {
        'id':'gemini', 'capabilities':{'standalone':True, 'effort_required':True},
        'efforts':['low','high','medium','xhigh'],
        'model_efforts':{base:['low','high'], representative:['medium','xhigh'],
                         other_variant:['medium','xhigh']},
        'harnesses':[{'id':'antigravity', 'available':True, 'default':True}],
    }
    ids = [base, representative, other_variant] if unsuffixed_first else [representative, base, other_variant]
    provider['models'] = [{'id':model, 'default':model == other_variant} for model in ids]
    submitted = []

    def launch(body):
        submitted.append(body)
        return {'ok':True, 'child_name':'FixtureCurie'}

    store = MobileSpawn(lambda: {**CATALOG, 'providers':[provider]}, launch, lambda _: {})
    catalog = store.catalog('a'*32, configurable=False)
    assert [model['model'] for model in catalog['models']] == ids[:2]
    native = next(model for model in catalog['models'] if model['model'] == base)
    grouped = next(model for model in catalog['models'] if model['model'] == representative)
    assert 'label' not in native and native['default'] is False
    assert grouped['label'] == f'{base} (per-effort)' and grouped['default'] is True
    assert native['harnesses'][0]['efforts'] == ['low','high']
    assert grouped['harnesses'][0]['efforts'] == ['medium','xhigh']

    chosen_efforts = {base:'high', representative:'medium'}
    for index, model in enumerate(ids[:2]):
        request = dict(payload(catalog, configurable=False), harness='antigravity',
                       model=index, effort=chosen_efforts[model], receipt=f'{index + 1:032x}')
        assert store.launch('a'*32, request) == {'state':'ready', 'name':'FixtureCurie'}
    assert [(body['model'], body['effort']) for body in submitted] == [
        (model, chosen_efforts[model]) for model in ids[:2]
    ]


def test_catalog_serializes_only_true_overflow_flags():
    provider = {**CATALOG['providers'][0],
                'models':[{'id':'fixture-listed'}, {'id':'fixture-marked', 'overflow':True},
                          {'id':'fixture-current', 'overflow':False}],
                'overflow_models':['fixture-listed']}
    store = MobileSpawn(lambda: {**CATALOG, 'providers':[provider]}, None, None)
    listed, marked, current = store.catalog('a'*32, configurable=False)['models']
    assert listed['overflow'] is True and marked['overflow'] is True
    assert 'overflow' not in current


def test_standalone_antigravity_forwards_only_offered_managed_tools():
    provider = {'id':'gemini','label':'Antigravity','efforts':['low','high'],
                'capabilities':{'standalone':True, 'resources_required':True, 'effort_required':True},
                'models':[{'id':'gemini-fixture','default':True}],
                'harnesses':[{'id':'antigravity','available':True,'default':True}]}
    submitted = []
    def launch(body):
        submitted.append(body)
        return {'ok':True,'child_name':'FixtureCurie'}

    source = {**CATALOG, 'providers':[provider], 'computer_modes':['off','view','control'],
              'browser_modes':{'antigravity':['off','temporary','personal']}}
    store = MobileSpawn(lambda: source, launch, lambda _: {})
    catalog = store.catalog('a'*32, configurable=True)
    route = catalog['models'][0]['harnesses'][0]
    assert route['browser_modes'] == ['off','temporary','personal'] and not route.get('launch_blocked')
    value = dict(payload(catalog), harness='antigravity', computer=False)
    value.pop('browser')
    for tools in ({'computer':True}, {'computer':'invalid'}, {'browser':True}, {'browser_mode':'invalid'}):
        with pytest.raises(relay.mobile_spawn.SpawnError, match='invalid_launch'):
            store.launch('a'*32, {**value, **tools})
    assert not submitted
    assert store.launch('a'*32, value) == {'state':'ready','name':'FixtureCurie'}
    assert submitted == [{
        'task':value['task'],'model':'gemini-fixture','provider':'gemini','dir':'/workspace',
        'standalone':True,'headless':True,'async':True,'effort':'high','role':'Review',
    }]
    assert store.launch('a'*32, {**value, 'receipt':'c'*32, 'computer':'view', 'browser_mode':'temporary'})['state'] == 'ready'
    assert submitted[1]['tools'] == {'screen':{'access':'read'}, 'browser_mode':'temporary'}


@pytest.mark.parametrize('harness', ['claude-code', 'codex-cli', 'dsh', 'hermes', 'antigravity'])
@pytest.mark.parametrize(('mode', 'access'), [('off', None), ('view', 'read'), ('control', 'operate')])
@pytest.mark.parametrize('managed', [False, True], ids=['mac', 'wsl'])
def test_computer_modes_forward_consistently_for_five_harnesses(harness, mode, access, managed):
    provider = 'gemini' if harness == 'antigravity' else 'codex'
    source = {**CATALOG, 'computer_modes':['off','view','control'], 'browser_modes':{},
              'providers':[{'id':provider,'capabilities':{'standalone':True},
                            'models':[{'id':'fixture-model'}],
                            'harnesses':[{'id':harness,'available':True}]}]}
    if managed:
        source.update(computer_use_transport='orrery-screen', computer_use=True)
    submitted = []

    def launch(body):
        submitted.append(body)
        return {'ok':True,'child_name':'FixtureCurie'}

    store = MobileSpawn(lambda: source, launch, lambda _: {})
    catalog = store.catalog('a'*32, configurable=True)
    value = dict(payload(catalog), harness=harness, effort=None, computer=mode)
    value.pop('browser')
    assert store.launch('a'*32, value)['state'] == 'ready'
    expected = {'access':access, **({'server':'orrery-screen'} if managed else {})} if access else None
    assert submitted[0].get('tools', {}).get('screen') == expected


def test_antigravity_models_are_listed_without_forwarding_an_invalid_standalone_launch():
    catalog_source = {**CATALOG, 'providers': [*CATALOG['providers'],
        {'id': 'gemini', 'label': 'Antigravity',
         'capabilities': {'effort_required': True, 'standalone': False, 'resources_required': True},
         'models': [{'id': f'gemini-fixture-{i}'} for i in range(17)],
         'harnesses': [{'id': 'antigravity', 'available': True, 'default': True}], 'efforts': ['low', 'high']},
        {'id': 'deepseek', 'label': 'DeepSeek',
         'models': [{'id': 'deepseek-fixture', 'harnesses': [{'id': 'dsh', 'available': True},
                                                             {'id': 'hermes', 'available': True}]}]},
        {'id': 'local', 'label': 'Local', 'locality': 'local',
         'models': [{'id': 'local-fixture', 'url_index': 1, 'url_key': 'fixture-key',
                     'harnesses': [{'id': 'hermes', 'available': True}]}]},
    ]}
    submitted = []
    store = MobileSpawn(lambda: catalog_source, submitted.append, lambda _: {})
    catalog = store.catalog('a'*32, configurable=True)
    models = catalog['models']
    gemini = [model for model in models if model['provider'] == 'gemini']
    assert len(gemini) == 17
    assert all(model['harnesses'][0]['launch_blocked'] for model in gemini)
    assert [(m['provider'], [h['key'] for h in m['harnesses']]) for m in models[-2:]] == [
        ('deepseek', ['dsh', 'hermes']), ('local', ['hermes'])]
    assert models[-1]['locality'] == 'local' and 'url_key' not in models[-1]
    with pytest.raises(relay.mobile_spawn.SpawnError, match='invalid_launch'):
        store.launch('a'*32, {**payload(catalog), 'model': models.index(gemini[0]), 'harness': 'antigravity'})
    assert not submitted


def local_catalog():
    return {
        'providers': [{
            'id': 'strata-epyc', 'label': 'Fixture connection', 'locality': 'local',
            'models': [{'id': 'inkling-2-mini', 'url_index': 0, 'url_key': 'a' * 64}],
            'harnesses': [{'id': 'hermes', 'label': 'Hermes', 'available': True, 'default': True},
                          {'id': 'dsh', 'label': 'dsh', 'available': True}],
        }],
        'dirs': [{'path': '/workspace', 'label': 'Workspace'},
                 {'path': '/workspace/browser', 'label': 'Browser workspace'}],
        'native_browser_dirs': ['/workspace/browser'],
    }


@pytest.mark.parametrize('mode', ['off', 'temporary', 'personal'])
def test_mobile_receipt_forwards_only_modes_offered_for_that_harness(mode):
    source = {**local_catalog(), 'browser_modes': {'hermes': ['off', 'temporary', 'personal'], 'dsh': ['off']}}
    submitted = []
    def launch(values):
        submitted.append(values)
        return {'ok': True, 'child_name': 'FixtureCurie'}
    store = MobileSpawn(lambda:source, launch, lambda _: {})
    catalog = store.catalog('a'*32, configurable=True)
    value = payload(catalog)
    value.pop('browser')
    value.update(harness='hermes', effort=None, browser_mode=mode)
    with pytest.raises(relay.mobile_spawn.SpawnError, match='invalid_launch'):
        store.launch('a'*32, {**value, 'harness':'dsh', 'browser_mode':'personal'})
    assert store.launch('a'*32, value)['state'] == 'ready'
    assert submitted[0]['tools'] == {'mcp':['cua-driver'],'browser_mode':mode}
    assert 'base' not in submitted[0]


@pytest.mark.parametrize('browser,state,reason,unavailable', [
    ('brave', 'ready', '', False),
    ('edge', 'approval', 'Allow remote debugging in Microsoft Edge.', False),
    ('chrome', 'stopped', 'Start Google Chrome.', True),
])
def test_mobile_catalog_uses_managed_browser_status_and_binds_the_reviewed_choice(browser, state, reason, unavailable):
    personal = {'id': browser, 'status_by_harness': {'hermes': {
        'state': state, 'reason': reason, 'unavailable': unavailable,
    }}}
    source = {**local_catalog(), 'browser_modes': {'hermes': ['off', 'temporary'], 'dsh': ['off', 'personal']},
              'personal_browser_status': {'hermes': {'reason': 'Legacy Chrome status', 'unavailable': True}},
              'browser': {'personal': personal}}
    launched = []
    def launch(values):
        launched.append(values)
        return {'ok': True, 'child_name': 'FixtureCurie'}
    store = MobileSpawn(lambda: source, launch, lambda _: {})
    catalog = store.catalog('a'*32, configurable=True)
    hermes, dsh = catalog['models'][0]['harnesses']
    assert hermes['browser_modes'] == ['off', 'temporary', 'personal']
    assert hermes['personal_browser'] == dict(id=browser, state=state, reason=reason, unavailable=unavailable)
    assert 'personal_browser_status' not in hermes
    assert dsh['browser_modes'] == ['off'] and 'personal_browser' not in dsh

    value = payload(catalog)
    value.pop('browser')
    value.update(harness='hermes', effort=None, browser_mode='personal')
    personal['id'] = 'edge' if browser != 'edge' else 'brave'
    if unavailable:
        with pytest.raises(relay.mobile_spawn.SpawnError, match='invalid_launch'):
            store.launch('a'*32, value)
        assert not launched
    else:
        assert store.launch('a'*32, value)['state'] == 'ready'
        assert launched[0]['tools']['personal_browser'] == browser


@pytest.mark.parametrize('harness', ['dsh', 'hermes'])
@pytest.mark.parametrize('directory,desired,expected', [
    (0, None, ['cua-driver']),
    (0, True, ['cua-driver']),
    (1, True, ['cua-driver', 'chrome-devtools']),
    (1, False, ['cua-driver']),
])
def test_local_launch_forwards_only_tools_available_in_the_selected_directory(harness, directory, desired, expected):
    calls = []
    with serving(fixture(calls)) as dashboard, serving(fixture(calls, catalog=local_catalog())) as desktop:
        config = relay.Config(OWNER, ORIGIN, upstream_port=dashboard, cockpit_port=desktop,
                              input_enabled=True, phone_policy_reviewed=True)
        with serving(relay.make_server(config,store=Store(),input_client=Input(31),test_port=0)) as port:
            status, catalog = request(port, 'GET', '/view/spawn')
            assert status == 200 and catalog['models'][0]['provider'] == 'strata-epyc'
            assert [item.get('native_browser') for item in catalog['directories']] == [None, True]
            value = {**payload(catalog), 'directory': directory, 'harness': harness, 'effort': None}
            if desired is None:
                value.pop('browser')
            else:
                value['browser'] = desired
            assert request(port, 'POST', '/view/spawn', value) == (200, {'state':'launching','name':'FixtureCurie'})
            path, submitted = calls[-1]
            assert path == '/api/spawn' and submitted['harness'] == harness
            assert submitted['provider'] == 'strata-epyc' and submitted['model'] == 'inkling-2-mini'
            assert submitted['url_index'] == 0 and submitted['url_key'] == 'a' * 64
            expected_tools = {'mcp': expected}
            if 'chrome-devtools' not in expected:
                expected_tools['browser_off'] = True
            assert submitted['tools'] == expected_tools
            assert 'base' not in submitted


@pytest.mark.parametrize('codex_browser', [False, True])
def test_catalog_probes_the_same_native_browser_copy_as_the_launcher(tmp_path, monkeypatch, codex_browser):
    from dashboard import server

    plain, allowed, blocked = [tmp_path / name for name in ('plain', 'allowed', 'blocked')]
    for directory in (plain, allowed, blocked):
        directory.mkdir()
    definition = {'command':'/usr/bin/true', 'args':[]}
    settings = tmp_path / 'harness-settings.json'
    settings.write_text(json.dumps({'projects': {
        str(allowed): {'mcpServers': {'chrome-devtools': definition}},
        str(blocked): {'mcpServers': {'chrome-devtools': {**definition, 'env': {'KEY':'private'}}}},
    }}))
    monkeypatch.setenv('AGENTSTACK_SPAWN_ROOTS', str(tmp_path))
    monkeypatch.setenv('AGENTSTACK_CLAUDE_JSON', str(settings))
    codex = tmp_path / 'codex'
    codex.mkdir()
    monkeypatch.setenv('CODEX_HOME', str(codex))
    if codex_browser:
        (codex / 'config.toml').write_text('''
[mcp_servers.chrome-devtools]
command = "npx"
args = ["-y", "chrome-devtools-mcp@latest", "--autoConnect"]
''')
    dirs = [str(plain), str(allowed), str(blocked)]
    assert server._native_browser_directories(dirs) == (dirs if codex_browser else [str(allowed)])


@pytest.mark.parametrize('asynchronous', [False, True])
def test_mobile_launch_returns_only_a_safe_failure_reason(asynchronous):
    calls = []
    failure = {'ok':False, 'error':'spawn launcher exited with status 1',
               'detail':'local log /fixture/private\nHarness prepare failed: unsupported_mcp_selection\n'}
    status_result = {'ok':True, 'name':'FixtureCurie', 'state':'failed', 'result':failure} if asynchronous else None
    dashboard_api = fixture(calls, launch_result=None if asynchronous else failure, status_result=status_result)
    with serving(dashboard_api) as dashboard, serving(fixture(calls)) as desktop:
        config = relay.Config(OWNER, ORIGIN, upstream_port=dashboard, cockpit_port=desktop,
                              input_enabled=True, phone_policy_reviewed=True)
        with serving(relay.make_server(config,store=Store(),input_client=Input(31),test_port=0)) as port:
            _, catalog = request(port, 'GET', '/view/spawn')
            expected = {'state':'failed','failure_reason':'unsupported_tools','failure_stage':'settings',
                        'failure_text':'The selected tools cannot be used with this harness.'}
            result = request(port, 'POST', '/view/spawn', payload(catalog))
            if asynchronous:
                assert result == (200, {'state':'launching','name':'FixtureCurie'})
                expected['name'] = 'FixtureCurie'
            else:
                assert result == (200, expected)
            for _ in range(2):
                assert request(port, 'GET', '/view/spawn/status?receipt=' + RECEIPT) == (200, expected)
            assert sum(call == '/api/spawn-status?name=FixtureCurie' for call in calls) == int(asynchronous)


def test_lost_acknowledgement_stays_unknown_even_if_confirmation_is_repeated():
    submitted = []
    submitted_event = threading.Event()
    let_finish = threading.Event()

    def launch(body):
        submitted.append(body)
        submitted_event.set()
        let_finish.wait(3)
        raise TimeoutError

    store = MobileSpawn(lambda: CATALOG, launch, lambda _: {})
    catalog = store.catalog('a'*32, configurable=True)
    values = payload(catalog)
    answer = []
    worker = threading.Thread(target=lambda: answer.append(store.launch('a'*32, values)))
    worker.start()
    try:
        assert submitted_event.wait(3)
        assert store.launch('a'*32, values) == {'state':'submitting'}
    finally:
        let_finish.set()
        worker.join(3)
    assert answer == [{'state':'unknown'}]
    assert store.launch('a'*32,values) == {'state':'unknown'}
    assert len(submitted) == 1


@pytest.mark.parametrize('structured', [False, True])
@pytest.mark.parametrize('asynchronous', [False, True])
def test_mobile_failure_text_never_carries_launcher_values(asynchronous, structured):
    private = ('/home/fixture-user/private-folder/key.pem', 'Authorization: Bearer fixture-short',
               '"api_key": "fixture-value"')
    failure = {'ok':False, 'registration_retained':True,
               'error':'agentstack: cannot resolve repository metadata for invocation target '
                       '(spawn launcher exited with status 1); ' + '; '.join(private),
               'detail':'\n'.join(private)}
    if structured:
        failure['failure'] = {'code':'git_metadata', 'stage':'workspace', 'exit_status':1,
                              'text':' '.join(private), 'reason':private[0]}
    calls = []
    status_result = {'ok':True, 'name':'FixtureCurie', 'state':'failed', 'result':failure,
                     **({'failure':failure['failure']} if structured else {})} if asynchronous else None
    dashboard_api = fixture(calls, launch_result=None if asynchronous else failure, status_result=status_result)
    with serving(dashboard_api) as dashboard, serving(fixture(calls)) as desktop:
        config = relay.Config(OWNER, ORIGIN, upstream_port=dashboard, cockpit_port=desktop,
                              input_enabled=True, phone_policy_reviewed=True)
        with serving(relay.make_server(config,store=Store(),input_client=Input(31),test_port=0)) as port:
            _, catalog = request(port, 'GET', '/view/spawn')
            request(port, 'POST', '/view/spawn', payload(catalog))
            _, result = request(port, 'GET', '/view/spawn/status?receipt=' + RECEIPT)
    assert result['state'] == 'failed' and result['failure_stage'] == 'workspace'
    assert result['failure_reason'] == 'check_graph'
    assert result['failure_text'].startswith("Git could not read the working folder's repository")
    flat = json.dumps(result)
    for fragment in ('fixture-user', 'private-folder', 'key.pem', 'fixture-short', 'fixture-value', 'Bearer'):
        assert fragment not in flat


def test_catalog_carries_the_ego_unavailable_reason():
    source = {**local_catalog(), 'browser': {'ego': {'state': 'platform_unsupported',
                                                      'reason': 'ego lite is waiting for its Linux build; WSL children cannot use it yet.'}}}
    store = MobileSpawn(lambda: source, lambda _: {'ok': True}, lambda _: {})
    catalog = store.catalog('a' * 32, configurable=True)
    assert catalog['browser_ego_reason'].startswith('ego lite is waiting')
    assert 'browser_ego_profiles' not in catalog


@pytest.mark.parametrize(('browser', 'expected'), [
    ({'public_profile': None}, {'public':False, 'login':False, 'login_count':0}),
    ({'public_profile': {'id':'fixture-profile'}, 'login_profile_count':2},
     {'public':True, 'login':False, 'login_count':2}),
    ({'login_profiles': [{'id':'fixture-profile'}]}, {'public':False, 'login':True, 'login_count':1}),
    ({'login_profile_count': True}, {'public':False, 'login':False, 'login_count':0}),
])
def test_catalog_exposes_only_ego_profile_availability(browser, expected):
    store = MobileSpawn(lambda: {**local_catalog(), 'browser':browser}, None, None)
    catalog = store.catalog('a' * 32, configurable=True)
    assert catalog['browser_ego_profiles'] == expected
    assert 'fixture-profile' not in json.dumps(catalog)


@pytest.mark.parametrize(('result', 'reason'), [
    ({'failure': {'code':'browser_setup'}}, 'browser_setup'),
    ({'failure': {'code':'ego_profile_setup'}}, 'browser_setup'),
    ({'failure': {'code':'launch_folder'}}, 'launch_directory'),
    ({'error':'ego_public_profile_required: set the public profile in Settings'}, 'browser_setup'),
    ({'error':'ego_public_profile_required: set the public profile in Settings',
      'failure':{'code':'launcher_exit'}}, 'browser_setup'),
    ({'result':{'error':'ego_public_profile_required: set the public profile in Settings',
                'failure':{'code':'launcher_exit', 'registration_retained':True}}}, 'check_graph'),
    ({'error':'ego_public_profile_required: set the public profile in Settings',
      'failure':{'code':'launcher_exit'}, 'cleanup_incomplete':True}, 'check_graph'),
    ({'error':'ego_not_running'}, 'browser_setup'),
    ({'error':'My Browser changed in Settings.'}, 'browser_setup'),
    ({'error':'Choose a directory allowed by AGENTSTACK_SPAWN_ROOTS'}, 'launch_directory'),
])
def test_mobile_receipt_classifies_preflight_without_launcher_details(result, reason):
    receipt = relay.mobile_spawn.Receipt('a' * 32, 0.0, state='failed')
    receipt.failed({**result, 'detail':'private fixture detail'})
    public = receipt.public()
    assert (public['failure_reason'], public['failure_stage']) == (reason, 'settings')
    assert 'spawn.log' not in public['failure_text']
    assert 'private fixture detail' not in json.dumps(public)


def test_peer_relay_allows_only_the_spawn_family_and_keeps_its_timeout(monkeypatch):
    seen = []

    def fake_peer_relay(self, method, machine, target, *, req_headers=None, body=None, timeout=None):
        seen.append((method, machine, target, timeout))
        return (200, 'application/json', b'{"ok":true}', [], None)

    monkeypatch.setattr(relay.Upstream, 'peer_relay', fake_peer_relay)
    config = relay.Config(OWNER, ORIGIN, input_enabled=True, phone_policy_reviewed=True)
    token = 'a'*32
    with serving(relay.make_server(config, store=Store(), test_port=0)) as port:
        for path in ('/view/peer-relay/beta/view/spawn',
                     f'/view/peer-relay/beta/view/spawn/dirs?catalog={token}&directory=0',
                     f'/view/peer-relay/beta/view/spawn/dir-search?catalog={token}&directory=0&q=proj',
                     f'/view/peer-relay/beta/view/spawn/status?receipt={token}'):
            assert request(port, 'GET', path)[0] == 200
        assert request(port, 'POST', '/view/peer-relay/beta/view/spawn', {'task':'Check.'})[0] == 200
        assert [item[2] for item in seen] == [
            '/view/spawn',
            f'/view/spawn/dirs?catalog={token}&directory=0',
            f'/view/spawn/dir-search?catalog={token}&directory=0&q=proj',
            f'/view/spawn/status?receipt={token}',
            '/view/spawn',
        ]
        assert all(item[3] == relay.PEER_RELAY_SPAWN_TIMEOUT for item in seen)
        assert relay.PEER_RELAY_SPAWN_TIMEOUT > relay.PEER_RELAY_TIMEOUT

        assert request(port, 'GET', '/view/peer-relay/beta/view/portrait?name=Fixture')[0] == 200
        assert seen[-1] == ('GET', 'beta', '/view/portrait?name=Fixture', None)

        # A path outside the allowlist never reaches the forwarder.
        assert request(port, 'GET', '/view/peer-relay/beta/view/push')[0] == 404
        # Session control is relayed by POST only; a GET to it stays outside.
        assert request(port, 'GET', '/view/peer-relay/beta/view/terminal/session')[0] == 404
        assert len(seen) == 6
