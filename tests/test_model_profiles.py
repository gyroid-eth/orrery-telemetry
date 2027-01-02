"""Tests for zero-config Ollama detection, custom model profiles, and multi-source merging."""
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from dashboard import server
from test_model_loading import KEY, URL, native

controller = server.model_controller


def _reset_state(monkeypatch):
    server.model_loading._unsupported.clear()
    server.model_loading._known.clear()
    if hasattr(server.model_loading, '_kinds'):
        server.model_loading._kinds.clear()
    for attr, val in [('_cache', None), ('_next', 0.0), ('READ_INTERVAL', 0), ('_job', {}), ('_recent', [])]:
        monkeypatch.setattr(controller, attr, val)
    if hasattr(controller, '_routes'):
        controller._routes.clear()
    monkeypatch.setattr(controller, '_fallback', server._builtin_model_request)
    monkeypatch.setattr(controller, '_default_fallback', server._builtin_model_request)
    monkeypatch.setattr(controller, '_extra', server._extra_model_request)
    monkeypatch.setattr(controller, '_dispatch', server._dispatch_model_request)
    monkeypatch.setattr(server, '_model_users', dict)
    monkeypatch.delenv('ORRERY_MODEL_COMMAND', raising=False)


def _studio_manifest(tmp_path):
    manifest = tmp_path / 'studio_catalog.json'
    manifest.write_text(json.dumps({'backends': {
        'studio': {'label': 'Studio', 'model_source': 'server', 'urls': [URL],
                   'credential_ref': {'store': 'none'}}}}))
    return str(manifest)


def _ollama_tag(name, size=2_000_000_000):
    return {
        'name': name,
        'model': name,
        'modified_at': '2026-12-01T10:00:00Z',
        'size': size,
        'digest': 'sha256:' + 'a' * 64,
        'details': {
            'parent_model': '',
            'format': 'gguf',
            'family': 'llama',
            'families': ['llama'],
            'parameter_size': '3B',
            'quantization_level': 'Q4_K_M',
        },
    }


def _ollama_ps(name, size_vram=2_000_000_000):
    return {
        'name': name,
        'model': name,
        'size': size_vram,
        'digest': 'sha256:' + 'a' * 64,
        'details': {'format': 'gguf', 'family': 'llama', 'parameter_size': '3B', 'quantization_level': 'Q4_K_M'},
        'expires_at': '2026-12-01T10:05:00Z',
        'size_vram': size_vram,
    }


@pytest.fixture
def fake_ollama(monkeypatch, tmp_path):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def reply(self, data, code=200):
            self.send_response(code)
            self.send_header('Content-Type', 'application/json')
            if code == 302:
                self.send_header('Location', '/api/ps')
            self.end_headers()
            self.wfile.write(json.dumps(data).encode())

        def do_GET(self):
            if self.path == '/api/tags':
                return self.reply({'models': [_ollama_tag(n) for n in httpd.tags]})
            if self.path == '/api/ps':
                return self.reply({'models': [_ollama_ps(n) for n in httpd.loaded]})
            self.reply({'error': 'not found'}, 404)

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            httpd.posts.append((self.path, body))
            if httpd.refusal:
                return self.reply({'error': 'refused'}, httpd.refusal)
            if self.path == '/api/generate':
                if body.get('keep_alive') == 0:
                    if not httpd.stick_unload:
                        httpd.loaded = [m for m in httpd.loaded if m != body['model']]
                    return self.reply({'model': body['model'], 'done': True, 'done_reason': 'unload'})
                if not httpd.skip_load:
                    httpd.loaded = sorted({*httpd.loaded, body['model']})
                return self.reply({'model': body['model'], 'done': True, 'done_reason': 'load'})
            self.reply({'error': 'not found'}, 404)

    with HTTPServer(('127.0.0.1', 0), Handler) as httpd:
        httpd.tags = ['juniper:3b', 'harbor:8b', 'sable:14b']
        httpd.loaded = ['juniper:3b']
        httpd.posts = []
        httpd.refusal = None
        httpd.skip_load = False
        httpd.stick_unload = False
        httpd.url = f'http://127.0.0.1:{httpd.server_port}'
        manifest = tmp_path / 'catalog.json'
        manifest.write_text(json.dumps({'backends': {
            'ollama': {'label': 'Ollama', 'model_source': 'server', 'urls': [httpd.url + '/v1'],
                       'credential_ref': {'store': 'none'}}}}))
        monkeypatch.setenv('AGENTSTACK_MANAGED_SPAWN_CONFIG', str(manifest))
        monkeypatch.setattr(server, 'RUNTIME_DIR', str(tmp_path))
        _reset_state(monkeypatch)
        thread = threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            yield httpd
        finally:
            httpd.shutdown()
            thread.join()


def _run_apply(token, change=None):
    def snapshot(check):
        data = server.model_load_payload(check=check)
        if change and controller._job.get('phase') == 'checking':
            change()
        return data

    controller._job.clear()
    controller._job.update(ticket='c' * 32, phase='checking', message='Checking activity',
                           start=time.monotonic())
    controller._apply(token, snapshot)
    return controller.receipts()[-1]


def test_ollama_zero_config_detects_real_response_shape(fake_ollama):
    fake_ollama.loaded.append('ghost:1b')  # Loaded but not in /api/tags: hidden from rows.
    payload = server.model_load_payload()
    host, = payload['inventory']
    assert host['provider'] == 'ollama'
    assert host['label'] == 'Ollama'
    by_id = {m['id']: m for m in host['models']}
    assert set(by_id) == {'juniper:3b', 'harbor:8b', 'sable:14b'}
    assert by_id['juniper:3b']['phase'] == 'ready'
    assert by_id['juniper:3b']['review']['drops'] == ['juniper:3b']
    assert by_id['harbor:8b']['phase'] == 'idle'
    assert by_id['harbor:8b']['review']['drops_unknown'] is True
    assert by_id['harbor:8b']['review']['inflight_unknown'] is True


def test_ollama_zero_config_empty_tags_and_ps(fake_ollama):
    fake_ollama.tags = []
    fake_ollama.loaded = []
    host, = server.model_load_payload()['inventory']
    assert host['provider'] == 'ollama'
    assert host['models'] == []


def test_ollama_zero_config_load_and_unload(fake_ollama, monkeypatch):
    fake_ollama.loaded = []
    host, = server.model_load_payload()['inventory']
    harbor = next(m for m in host['models'] if m['id'] == 'harbor:8b')
    assert harbor['review']['drops'] == []
    res = _run_apply(harbor['review']['token'])
    assert res == {'ticket': 'c' * 32, 'phase': 'done', 'message': 'Loaded · verified'}
    assert fake_ollama.posts[-1] == ('/api/generate', {'model': 'harbor:8b'})

    host, = server.model_load_payload()['inventory']
    harbor = next(m for m in host['models'] if m['id'] == 'harbor:8b')
    res2 = _run_apply(harbor['review']['token'])
    assert res2 == {'ticket': 'c' * 32, 'phase': 'done', 'message': 'Unloaded · verified'}
    assert fake_ollama.posts[-1] == ('/api/generate', {'model': 'harbor:8b', 'keep_alive': 0})


def test_ollama_zero_config_failure_and_changed_state(fake_ollama):
    fake_ollama.loaded = []
    token = next(m for m in server.model_load_payload()['inventory'][0]['models']
                 if m['id'] == 'harbor:8b')['review']['token']
    fake_ollama.refusal = 500
    res = _run_apply(token)
    assert res['phase'] == 'error'
    assert 'failed' in res['message'].lower()

    fake_ollama.refusal = None
    fake_ollama.posts.clear()
    token = next(m for m in server.model_load_payload()['inventory'][0]['models']
                 if m['id'] == 'harbor:8b')['review']['token']
    res2 = _run_apply(token, lambda: fake_ollama.tags.append('meadow:7b'))
    assert res2['phase'] == 'error'
    assert not fake_ollama.posts


def test_non_ollama_v1_models_is_not_misidentified(monkeypatch, tmp_path):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(200 if self.path == '/v1/models' else 404)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            body = {'object': 'list', 'data': [{'id': 'plain-model', 'owned_by': 'other'}]} if self.path == '/v1/models' else {}
            self.wfile.write(json.dumps(body).encode())

    with HTTPServer(('127.0.0.1', 0), Handler) as httpd:
        url = f'http://127.0.0.1:{httpd.server_port}'
        manifest = tmp_path / 'catalog.json'
        manifest.write_text(json.dumps({'backends': {
            'plain': {'model_source': 'server', 'urls': [url + '/v1'], 'credential_ref': {'store': 'none'}}}}))
        monkeypatch.setenv('AGENTSTACK_MANAGED_SPAWN_CONFIG', str(manifest))
        monkeypatch.setattr(server, 'RUNTIME_DIR', str(tmp_path))
        _reset_state(monkeypatch)
        thread = threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            assert server.model_load_payload() == {'loads': [], 'job': None}
        finally:
            httpd.shutdown()
            thread.join()


def test_external_command_coexists_with_direct_and_wins_same_connection(fake_ollama, monkeypatch):
    monkeypatch.setenv('ORRERY_MODEL_COMMAND', '[]')
    ext_calls = []
    ext_entry = dict(provider='other', url_index=0, label='External', revision='e1', busy=False, inflight=0,
                     models=[dict(id='river', phase='loading', elapsed=7)])
    def fake_ext(req, **kw):
        ext_calls.append(req)
        return [ext_entry]
    monkeypatch.setattr(controller, 'invoke', fake_ext)
    fake_ollama.loaded = []
    payload = server.model_load_payload()
    providers = {(s['provider'], s['url_index']) for s in payload['inventory']}
    assert providers == {('other', 0), ('ollama', 0)}
    assert any(l['provider'] == 'other' and l['id'] == 'river' for l in payload['loads'])

    # Executing Load on direct Ollama while ORRERY_MODEL_COMMAND is active must NOT call external command.
    ollama_host = next(s for s in payload['inventory'] if s['provider'] == 'ollama')
    harbor_token = next(m for m in ollama_host['models'] if m['id'] == 'harbor:8b')['review']['token']
    ext_calls.clear()
    res = _run_apply(harbor_token)
    assert res == {'ticket': 'c' * 32, 'phase': 'done', 'message': 'Loaded · verified'}
    assert all(c.get('operation') == 'status' for c in ext_calls)
    assert fake_ollama.posts[-1] == ('/api/generate', {'model': 'harbor:8b'})

    # Same (provider, url_index) as Ollama: external wins even when unavailable (no fallback!).
    unavailable_ollama = dict(provider='ollama', url_index=0, label='Ollama', unavailable=True, models=[])
    monkeypatch.setattr(controller, 'invoke', lambda req, **kw: [unavailable_ollama])
    controller._next = 0.0
    payload2 = server.model_load_payload()
    host, = payload2['inventory']
    assert host['provider'] == 'ollama'
    assert host.get('unavailable') is True
    assert host['models'] == []


def _write_helper_script(tmp_path):
    state_file = tmp_path / 'studio_state.json'
    state_file.write_text(json.dumps({
        'models': [
            {'id': 'alpha', 'state': 'ready', 'gpus': [0]},
            {'id': 'beta', 'state': 'ready', 'gpus': [1]},
            {'id': 'gamma', 'state': 'idle', 'gpus': []},
            {'id': 'fail', 'state': 'idle', 'gpus': []},
            {'id': 'lie', 'state': 'idle', 'gpus': []},
            {'id': 'slow', 'state': 'idle', 'gpus': []},
        ]
    }))
    script = tmp_path / 'modelctl.py'
    script.write_text(f"""#!/usr/bin/env python3
import json, sys, time
from pathlib import Path
STATE = Path({str(state_file)!r})
LOG = Path({str(tmp_path / 'calls.jsonl')!r})
args = sys.argv[1:]
with LOG.open('a') as f:
    f.write(json.dumps(args) + '\\n')
cmd = args[0] if args else ''
if cmd == 'status':
    print(STATE.read_text())
elif cmd == 'start':
    target = args[1]
    if target == 'fail':
        sys.exit(2)
    if target == 'slow':
        time.sleep(2.0)
        sys.exit(0)
    if target == 'lie':
        sys.exit(0)
    if target == 'pair_ab':
        STATE.write_text(json.dumps({{'models': [
            {{'id': 'alpha', 'state': 'ready', 'gpus': [0]}},
            {{'id': 'beta', 'state': 'ready', 'gpus': [1]}},
            {{'id': 'gamma', 'state': 'idle', 'gpus': []}},
            {{'id': 'fail', 'state': 'idle', 'gpus': []}},
            {{'id': 'lie', 'state': 'idle', 'gpus': []}},
            {{'id': 'slow', 'state': 'idle', 'gpus': []}},
        ]}}))
    elif target == 'gamma':
        STATE.write_text(json.dumps({{'models': [
            {{'id': 'alpha', 'state': 'idle', 'gpus': []}},
            {{'id': 'beta', 'state': 'idle', 'gpus': []}},
            {{'id': 'gamma', 'state': 'ready', 'gpus': [0, 1]}},
            {{'id': 'fail', 'state': 'idle', 'gpus': []}},
            {{'id': 'lie', 'state': 'idle', 'gpus': []}},
            {{'id': 'slow', 'state': 'idle', 'gpus': []}},
        ]}}))
elif cmd == 'stop':
    STATE.write_text(json.dumps({{'models': [
        {{'id': 'alpha', 'state': 'idle', 'gpus': []}},
        {{'id': 'beta', 'state': 'idle', 'gpus': []}},
        {{'id': 'gamma', 'state': 'idle', 'gpus': []}},
        {{'id': 'fail', 'state': 'idle', 'gpus': []}},
        {{'id': 'lie', 'state': 'idle', 'gpus': []}},
        {{'id': 'slow', 'state': 'idle', 'gpus': []}},
    ]}}))
elif cmd == 'check':
    target = args[1]
    data = json.loads(STATE.read_text())
    row = next((m for m in data['models'] if m['id'] == target), None)
    sys.exit(0 if row and row['state'] == 'ready' else 3)
else:
    sys.exit(1)
""")
    script.chmod(0o755)
    return script, state_file, tmp_path / 'calls.jsonl'


def test_exclusive_setup_switch_warnings_and_member_users(monkeypatch, tmp_path):
    script, state_file, log_file = _write_helper_script(tmp_path)
    profiles = tmp_path / 'model-profiles.json'
    profiles.write_text(json.dumps({
        'provider': 'studio',
        'label': 'Studio',
        'gpus': [0, 1],
        'exclusive': True,
        'status': {
            'command': [sys.executable, str(script), 'status'],
            'items': 'models',
            'id_key': 'id',
            'state_key': 'state',
        },
        'models': [
            {
                'name': 'Alpha + Beta',
                'id': 'pair_ab',
                'members': ['alpha', 'beta'],
                'gpus': [0, 1],
                'estimate_seconds': 120,
                'previous_seconds': 140,
                'on_stop': 'Chat bot stops replying.',
                'load': [sys.executable, str(script), 'start', 'pair_ab'],
                'unload': [sys.executable, str(script), 'stop', 'pair_ab'],
            },
            {
                'name': 'Gamma 70B',
                'id': 'gamma',
                'gpus': [0, 1],
                'estimate_seconds': 180,
                'before_load': 'Check cooling fan first.',
                'load': [sys.executable, str(script), 'start', 'gamma'],
            },
            {
                'name': 'Broken Setup',
                'id': 'fail',
                'gpus': [0, 1],
                'load': [sys.executable, str(script), 'start', 'fail'],
            },
            {
                'name': 'Unverified Setup',
                'id': 'lie',
                'gpus': [0, 1],
                'load': [sys.executable, str(script), 'start', 'lie'],
            },
        ],
    }))
    monkeypatch.setenv('AGENTSTACK_MANAGED_SPAWN_CONFIG', _studio_manifest(tmp_path))
    monkeypatch.setattr(server, 'RUNTIME_DIR', str(tmp_path))
    _reset_state(monkeypatch)

    # Working agent on member "beta" blocks switching away from pair_ab.
    monkeypatch.setattr(server, '_model_users', lambda: {(None, 'beta'): [dict(name='Orion', state='working')]})
    host, = server.model_load_payload()['inventory']
    assert host['gpu_label'] == 'GPU 0 + 1'
    by_id = {m['id']: m for m in host['models']}
    assert by_id['pair_ab']['phase'] == 'ready'
    assert by_id['pair_ab']['name'] == 'Alpha + Beta'
    assert by_id['gamma']['review']['blocked'] == 'Agent working or activity unknown.'

    # Clear active agent -> switching to Gamma shows stops, notes, estimate, previous separately.
    monkeypatch.setattr(server, '_model_users', dict)
    controller._next = 0.0
    host, = server.model_load_payload()['inventory']
    gamma = next(m for m in host['models'] if m['id'] == 'gamma')
    rev = gamma['review']
    assert rev['drops'] == ['pair_ab']
    assert rev['estimate'] == 180
    assert rev['note'] == 'Check cooling fan first.'
    assert rev['stop_notes'] == [{'id': 'pair_ab', 'name': 'Alpha + Beta', 'text': 'Chat bot stops replying.'}]
    assert not rev['blocked']

    # Execute switch and verify fresh re-read confirms Gamma loaded.
    res = _run_apply(rev['token'])
    assert res == {'ticket': 'c' * 32, 'phase': 'done', 'message': 'Loaded · verified'}
    host, = server.model_load_payload()['inventory']
    assert {m['id']: m['phase'] for m in host['models']}['gamma'] == 'ready'
    assert {m['id']: m['phase'] for m in host['models']}['pair_ab'] == 'idle'


def test_partial_members_block_exclusive_switch(monkeypatch, tmp_path):
    script, state_file, _ = _write_helper_script(tmp_path)
    state_file.write_text(json.dumps({'models': [
        {'id': 'alpha', 'state': 'ready', 'gpus': [0]},
        {'id': 'beta', 'state': 'idle', 'gpus': []},
        {'id': 'gamma', 'state': 'idle', 'gpus': []},
    ]}))
    (tmp_path / 'model-profiles.json').write_text(json.dumps({
        'provider': 'studio',
        'exclusive': True,
        'status': {'command': [sys.executable, str(script), 'status']},
        'models': [
            {'name': 'Alpha + Beta', 'id': 'pair_ab', 'members': ['alpha', 'beta'],
             'load': [sys.executable, str(script), 'start', 'pair_ab']},
            {'name': 'Gamma', 'id': 'gamma',
             'load': [sys.executable, str(script), 'start', 'gamma']},
        ],
    }))
    monkeypatch.setenv('AGENTSTACK_MANAGED_SPAWN_CONFIG', _studio_manifest(tmp_path))
    monkeypatch.setattr(server, 'RUNTIME_DIR', str(tmp_path))
    _reset_state(monkeypatch)
    host, = server.model_load_payload()['inventory']
    by_id = {m['id']: m for m in host['models']}
    assert by_id['pair_ab']['phase'] == 'unknown'
    assert by_id['gamma']['review']['blocked']
    assert 'token' not in by_id['gamma']['review']


def test_profile_failure_unconfirmed_timeout_and_double_submit(monkeypatch, tmp_path):
    script, state_file, _ = _write_helper_script(tmp_path)
    (tmp_path / 'model-profiles.json').write_text(json.dumps({
        'provider': 'studio',
        'exclusive': True,
        'status': {'command': [sys.executable, str(script), 'status']},
        'models': [
            {'name': 'Alpha + Beta', 'id': 'pair_ab', 'members': ['alpha', 'beta'],
             'load': [sys.executable, str(script), 'start', 'pair_ab']},
            {'name': 'Fail', 'id': 'fail', 'load': [sys.executable, str(script), 'start', 'fail']},
            {'name': 'Lie', 'id': 'lie', 'load': [sys.executable, str(script), 'start', 'lie']},
            {'name': 'Slow', 'id': 'slow', 'load': [sys.executable, str(script), 'start', 'slow']},
        ],
    }))
    monkeypatch.setenv('AGENTSTACK_MANAGED_SPAWN_CONFIG', _studio_manifest(tmp_path))
    monkeypatch.setattr(server, 'RUNTIME_DIR', str(tmp_path))
    _reset_state(monkeypatch)

    models = {m['id']: m for m in server.model_load_payload()['inventory'][0]['models']}
    # Non-zero exit
    res_fail = _run_apply(models['fail']['review']['token'])
    assert res_fail['phase'] == 'error'

    # Exit 0 but state never changed -> Result unconfirmed.
    res_lie = _run_apply(models['lie']['review']['token'])
    assert res_lie['phase'] == 'error'
    assert res_lie['message'] == 'Result unconfirmed.'

    # Timeout
    monkeypatch.setattr(server.model_profiles, 'LOAD_TIMEOUT', 0.2)
    res_slow = _run_apply(models['slow']['review']['token'])
    assert res_slow['phase'] == 'error'
    assert 'timed out' in res_slow['message'].lower()

    # Double submit while active -> 409
    controller._job.clear()
    controller._job.update(ticket='d' * 32, phase='load', message='Loading', start=time.monotonic())
    code, body = controller.submit('e' * 64, lambda check=False: {'inventory': []})
    assert code == 409
    assert 'already submitted' in body['message'].lower()


def test_profile_duplicate_definition_is_flagged(monkeypatch, tmp_path):
    script, _, _ = _write_helper_script(tmp_path)
    (tmp_path / 'model-profiles.json').write_text(json.dumps({
        'provider': 'studio',
        'models': [
            {'name': 'Harbor', 'id': 'harbor',
             'check': [sys.executable, str(script), 'check', 'alpha'],
             'stopped_codes': [3],
             'load': [sys.executable, str(script), 'start', 'gamma']},
            {'name': 'Harbor Copy', 'id': 'harbor',
             'check': [sys.executable, str(script), 'check', 'alpha'],
             'stopped_codes': [3],
             'load': [sys.executable, str(script), 'start', 'gamma']},
        ],
    }))
    monkeypatch.setenv('AGENTSTACK_MANAGED_SPAWN_CONFIG', str(tmp_path / 'missing.json'))
    monkeypatch.setattr(server, 'RUNTIME_DIR', str(tmp_path))
    _reset_state(monkeypatch)
    models = server.model_load_payload()['inventory'][0]['models']
    assert all(m.get('review', {}).get('blocked') == 'Duplicate definition.' for m in models)
    assert all('token' not in m.get('review', {}) for m in models)


def test_profile_supplements_direct_ollama_and_flags_duplicate_action(fake_ollama, monkeypatch, tmp_path):
    script, _, _ = _write_helper_script(tmp_path)
    (tmp_path / 'model-profiles.json').write_text(json.dumps({
        'provider': 'ollama',
        'models': [
            {'name': 'Harbor Custom', 'id': 'harbor:8b',
             'load': [sys.executable, str(script), 'start', 'gamma']},
            {'name': 'Sable Friendly', 'id': 'sable:14b'},
        ],
    }))
    _reset_state(monkeypatch)
    host, = server.model_load_payload()['inventory']
    by_id = {m['id']: m for m in host['models']}
    # Direct Ollama already defines load for harbor:8b -> duplicate action disabled, other rows intact!
    assert by_id['juniper:3b']['phase'] == 'ready'
    assert by_id['sable:14b']['name'] == 'Sable Friendly'
    assert by_id['harbor:8b']['review']['blocked'] == 'Duplicate action definition.'
    assert 'token' not in by_id['harbor:8b']['review']
    # Unload on direct Juniper MUST still work using original direct revision (not overwritten by profile merge).
    res = _run_apply(by_id['juniper:3b']['review']['token'])
    assert res == {'ticket': 'c' * 32, 'phase': 'done', 'message': 'Unloaded · verified'}


def test_profile_changed_argv_invalidates_token_and_conflicting_status_is_unknown(monkeypatch, tmp_path):
    script, state_file, log_file = _write_helper_script(tmp_path)
    prof_path = tmp_path / 'model-profiles.json'
    prof_path.write_text(json.dumps({
        'provider': 'studio',
        'status': {'command': [sys.executable, str(script), 'status']},
        'models': [
            {'name': 'Gamma', 'id': 'gamma', 'drops': [],
             'load': [sys.executable, str(script), 'start', 'gamma']},
        ],
    }))
    monkeypatch.setenv('AGENTSTACK_MANAGED_SPAWN_CONFIG', _studio_manifest(tmp_path))
    monkeypatch.setattr(server, 'RUNTIME_DIR', str(tmp_path))
    _reset_state(monkeypatch)
    token = server.model_load_payload()['inventory'][0]['models'][0]['review']['token']

    # Mutate argv for the same model id after review: old token must NOT run the new command.
    prof_path.write_text(json.dumps({
        'provider': 'studio',
        'status': {'command': [sys.executable, str(script), 'status']},
        'models': [
            {'name': 'Gamma', 'id': 'gamma', 'drops': [],
             'load': [sys.executable, str(script), 'start', 'fail']},
        ],
    }))
    res = _run_apply(token)
    assert res['phase'] == 'error'
    assert not any('fail' in line for line in (log_file.read_text().splitlines() if log_file.exists() else []))

    # Conflicting status rows for the same ID must become unknown (never last-write-wins ready).
    state_file.write_text(json.dumps({'models': [
        {'id': 'gamma', 'state': 'idle'},
        {'id': 'gamma', 'state': 'ready'},
    ]}))
    controller._next = 0.0
    host, = server.model_load_payload()['inventory']
    assert host['models'][0]['phase'] == 'unknown'

    # Invalid ready_values type is skipped per profile without crashing.
    prof_path.write_text(json.dumps({
        'provider': 'studio',
        'status': {'command': [sys.executable, str(script), 'status'], 'ready_values': [123]},
        'models': [{'name': 'Gamma', 'id': 'gamma', 'load': [sys.executable, str(script), 'start', 'gamma']}],
    }))
    controller._next = 0.0
    payload = server.model_load_payload()
    assert 'inventory' not in payload and payload['loads'] == []


def test_transient_extra_failure_retains_names_and_duplicate_server_blocks_rejected(monkeypatch, tmp_path):
    script, _, _ = _write_helper_script(tmp_path)
    prof_path = tmp_path / 'model-profiles.json'
    prof_path.write_text(json.dumps({
        'provider': 'studio',
        'status': {'command': [sys.executable, str(script), 'status']},
        'models': [{'name': 'Gamma', 'id': 'gamma', 'load': [sys.executable, str(script), 'start', 'gamma']}],
    }))
    monkeypatch.setenv('AGENTSTACK_MANAGED_SPAWN_CONFIG', _studio_manifest(tmp_path))
    monkeypatch.setattr(server, 'RUNTIME_DIR', str(tmp_path))
    _reset_state(monkeypatch)
    host, = server.model_load_payload()['inventory']
    assert [m['id'] for m in host['models']] == ['gamma']

    # Transient failure in _extra keeps previous model names with unavailable=True.
    def boom(request, exclude=()):
        raise OSError('transient')
    monkeypatch.setattr(controller, '_extra', boom)
    controller._next = 0.0
    host2, = server.model_load_payload()['inventory']
    assert host2['unavailable'] is True
    assert [m['id'] for m in host2['models']] == ['gamma']

    # Two blocks targeting the same (provider, url_index) are both rejected.
    monkeypatch.setattr(controller, '_extra', server._extra_model_request)
    prof_path.write_text(json.dumps([
        {'provider': 'studio', 'status': {'command': [sys.executable, str(script), 'status']},
         'models': [{'name': 'Gamma', 'id': 'gamma', 'load': [sys.executable, str(script), 'start', 'gamma']}]},
        {'provider': 'studio',
         'models': [{'name': 'Fail', 'id': 'fail', 'load': [sys.executable, str(script), 'start', 'fail']}]},
    ]))
    controller._next = 0.0
    payload = server.model_load_payload()
    assert 'inventory' not in payload and payload['loads'] == []


def test_profile_check_command_without_status(monkeypatch, tmp_path):
    script, state_file, _ = _write_helper_script(tmp_path)
    (tmp_path / 'model-profiles.json').write_text(json.dumps({
        'provider': 'studio',
        'models': [
            {'name': 'Gamma', 'id': 'gamma',
             'check': [sys.executable, str(script), 'check', 'gamma'],
             'stopped_codes': [3],
             'load': [sys.executable, str(script), 'start', 'gamma'],
             'unload': [sys.executable, str(script), 'stop', 'gamma']},
        ],
    }))
    monkeypatch.setenv('AGENTSTACK_MANAGED_SPAWN_CONFIG', _studio_manifest(tmp_path))
    monkeypatch.setattr(server, 'RUNTIME_DIR', str(tmp_path))
    _reset_state(monkeypatch)
    host, = server.model_load_payload()['inventory']
    assert host['models'][0]['phase'] == 'idle'
    assert host['models'][0]['review']['drops_unknown'] is True
    res = _run_apply(host['models'][0]['review']['token'])
    assert res == {'ticket': 'c' * 32, 'phase': 'done', 'message': 'Loaded · verified'}
