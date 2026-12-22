"""Declared effort lists for dynamic connections and the dsh live change."""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from dashboard import managed_catalog, server
from dashboard import connection_efforts


def manifest(tmp_path, **overrides):
    spec = {
        'kind': 'strata', 'model_source': 'server', 'label': 'Maya',
        'urls': ['http://127.0.0.1:9/v1'], 'models': ['m1', 'm2'],
        'efforts': ['low', 'high'], 'default_effort': 'high',
        'model_efforts': {'m2': ['low', 'medium', 'high', 'max']},
        'model_effort_defaults': {'m2': 'max'},
    }
    spec.update(overrides)
    path = tmp_path / 'manifest.json'
    path.write_text(json.dumps({'enabled': True, 'backends': {'maya': spec}}))
    os.chmod(path, 0o600)
    return path


def test_declared_efforts_inherits_and_never_guesses():
    spec = {'efforts': ['low', 'high'], 'default_effort': 'high',
            'model_efforts': {'m2': ['low', 'max']},
            'model_effort_defaults': {'m2': 'max'}}
    assert managed_catalog.declared_efforts(spec, 'm1') == (['low', 'high'], 'high')
    assert managed_catalog.declared_efforts(spec, 'm2') == (['low', 'max'], 'max')
    assert managed_catalog.declared_efforts({'efforts': []}, 'm1') == (None, None)
    assert managed_catalog.declared_efforts({'efforts': 'low'}, 'm1') == (None, None)
    assert managed_catalog.declared_efforts({'efforts': ['low', 'low']}, 'm1') == (None, None)
    assert managed_catalog.declared_efforts({'efforts': ['low'], 'default_effort': 'high'}, 'm1') == (['low'], None)
    # A malformed override is not replaced with the broader connection list.
    assert managed_catalog.declared_efforts(
        {'efforts': ['low', 'high'], 'model_efforts': {'m2': 'max'}}, 'm2') == (None, None)


def test_dynamic_admission_uses_the_declared_list(tmp_path, monkeypatch):
    path = manifest(tmp_path)
    monkeypatch.setenv('AGENTSTACK_MANAGED_SPAWN_CONFIG', str(path))
    assert server.dynamic_effort_error('maya', 'm1', '', None) is None
    assert server.dynamic_effort_error('maya', 'm1', 'high', 'same') is None
    assert server.dynamic_effort_error('maya', 'm2', 'medium', None) is None
    assert server.dynamic_effort_error('maya', 'm1', 'max', None)['error_code'] == 'effort_not_declared'
    assert server.dynamic_effort_error('maya', 'm2', 'xhigh', None)['error_code'] == 'effort_not_declared'
    assert server.dynamic_effort_error('maya', 'm1', '', 'other')['ok'] is False


@pytest.fixture
def dynamic_spawn_http(tmp_path, monkeypatch):
    if sys.platform not in ('darwin', 'linux'):
        pytest.skip('native launch requires macOS or Linux')
    path = manifest(tmp_path, credential_ref={'fixture': True}, efforts=['low', 'high', 'turbo'])
    document = json.loads(path.read_text())
    document['backends']['fixture-local'] = document['backends'].pop('maya')
    config = tmp_path / 'runtime.json'
    receipt = tmp_path / 'receipt.json'
    config.write_text(json.dumps({'generation_receipt': str(receipt)}))
    receipt.write_text(json.dumps({'available': True}))
    document['harnesses'] = {
        harness: {'python': sys.executable, 'config_file': str(config)}
        for harness in ('dsh', 'hermes')}
    path.write_text(json.dumps(document))
    generator = tmp_path / 'validate.py'
    generator.write_text(
        "def validate_input(document):\n"
        "    if document.get('effort') == 'turbo':\n"
        "        raise ValueError('invalid_effort')\n")
    launcher = managed_catalog.thin_launcher()
    monkeypatch.setattr(launcher, 'config_generator', lambda *_: generator)
    monkeypatch.setattr(launcher, 'static_check', lambda receipt, *_, **__: receipt)
    monkeypatch.setenv('AGENTSTACK_MANAGED_SPAWN_CONFIG', str(path))
    monkeypatch.setattr(server, '_project_key', lambda: '/fixture/project')
    monkeypatch.setattr(server, 'SPAWN_SCRIPT', str(Path(__file__).resolve().parents[1] / 'hooks/spawn_child.sh'))

    http = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
    worker = threading.Thread(target=http.serve_forever, kwargs={'poll_interval': 0.02}, daemon=True)
    worker.start()

    def post(payload):
        request = Request(f'http://127.0.0.1:{http.server_port}/api/spawn',
                          data=json.dumps(payload).encode(), headers={'Content-Type': 'application/json'})
        try:
            response = urlopen(request, timeout=5)
        except HTTPError as error:
            response = error
        with response:
            return response.code, json.load(response)

    endpoint = document['backends']['fixture-local']['urls'][0]
    payload = dict(standalone=True, task='Fixture task', dir=str(tmp_path), dry_run=True,
                   provider='fixture-local', harness='dsh', model='m1', url_index=0,
                   url_key=launcher.native_server_models.url_key(endpoint))
    try:
        yield post, payload, path
    finally:
        http.shutdown()
        http.server_close()
        worker.join()


@pytest.mark.parametrize('changes,error_code', [
    ({'effort': 'high'}, None),
    ({'model': 'm2', 'harness': 'hermes', 'effort': 'medium'}, None),
    ({}, None),
    ({'effort': 'max'}, 'effort_not_declared'),
    ({'effort': 'high', 'url_key': '0' * 64}, 'spawn_pair_unavailable'),
    ({'effort': 'high', 'harness': 'codex-cli'}, 'unsupported_harness'),
])
def test_dynamic_local_spawn_effort_http(dynamic_spawn_http, changes, error_code, caplog):
    post, payload, _ = dynamic_spawn_http
    payload = {**payload, **changes}

    status, result = post(payload)

    if error_code:
        assert status == 400 and result['ok'] is False
        assert result['error_code'] == error_code
        if error_code == 'spawn_pair_unavailable':
            assert 'url_index' in result['hint'] and 'url_key' in result['hint']
            assert result['failure']['code'] == 'server_url_changed'
        elif error_code == 'effort_not_declared':
            assert result['failure']['code'] == error_code
            assert 'Clear Effort' in result['failure']['text']
            assert error_code not in result['failure']['text']
            assert 'code=effort_not_declared' in caplog.text
        elif error_code == 'unsupported_harness':
            assert 'dsh' in result['hint'] and 'hermes' in result['hint']
    else:
        assert status == 200 and result['ok'] is True, result
        assert result['effort'] == payload.get('effort', '')
        args = result['argv']
        assert args[args.index('--url-index'):args.index('--model')] == [
            '--url-index', '0', '--url-key', payload['url_key']]
        if 'effort' in payload:
            assert args[args.index('--effort') + 1] == payload['effort']
        else:
            assert '--effort' not in args


@pytest.mark.parametrize('harness', ['dsh', 'hermes'])
def test_local_reviewed_model_and_unknown_admission(dynamic_spawn_http, harness):
    post, payload, path = dynamic_spawn_http
    data = json.loads(path.read_text())
    spec = data['backends']['fixture-local']
    spec.pop('efforts')
    path.write_text(json.dumps(data))
    payload.update(harness=harness, model='qwen4-35b-a3b')
    for level in ('off', 'low', 'high', 'xhigh'):
        status, result = post(dict(payload, effort=level))
        assert status == 200 and result['effort'] == level
    assert post(dict(payload, effort='max'))[1]['error_code'] == 'effort_not_declared'
    assert post(dict(payload, model='unknown', effort='low'))[1]['error_code'] == 'effort_not_declared'
    assert '--effort' not in post(dict(payload, model='unknown'))[1]['argv']
    for override in ([], 'invalid', ['low']):
        spec['model_efforts'][payload['model']] = override
        path.write_text(json.dumps(data))
        assert post(dict(payload, effort='high'))[1]['error_code'] == 'effort_not_declared'


def test_dynamic_spawn_accepts_single_pass_catalog(dynamic_spawn_http, monkeypatch):
    post, payload, _ = dynamic_spawn_http
    rows = iter(server._spawn_catalog_providers())
    monkeypatch.setattr(server, '_spawn_catalog_providers', lambda: rows)

    status, result = post(dict(payload, effort='high'))

    assert status == 200 and result['effort'] == 'high', result


def test_dynamic_spawn_rejects_effort_disallowed_by_harness(dynamic_spawn_http):
    post, payload, _ = dynamic_spawn_http

    status, result = post(dict(payload, effort='turbo'))

    assert status == 400 and result['ok'] is False
    assert result['error'] == 'effort not supported for model and harness'
    assert result['failure']['code'] == 'invalid_effort'


def test_dynamic_spawn_rejects_unavailable_harness(dynamic_spawn_http):
    post, payload, path = dynamic_spawn_http
    document = json.loads(path.read_text())
    del document['harnesses']['dsh']
    path.write_text(json.dumps(document))

    status, result = post(dict(payload, effort='high'))

    assert status == 400 and result['ok'] is False
    assert result['error_code'] == 'spawn_pair_unavailable'


def test_dynamic_go_spawn_passes_declared_effort_http(dynamic_spawn_http, tmp_path):
    post, payload, path = dynamic_spawn_http
    workspace = (tmp_path / 'workspace').resolve()
    subprocess.run(['git', 'init', '--quiet', str(workspace)], check=True)
    document = json.loads(path.read_text())
    document['backends']['opencode-go'] = {
        'kind': 'deepseek', 'model_source': 'opencode-go', 'credential_ref': {'fixture': True},
        'efforts': ['high'], 'allowed_workspaces': [str(workspace)],
        'workspace_git_pins': {str(workspace): managed_catalog.CONNECTIONS['git_workspace_pin'](workspace)},
    }
    path.write_text(json.dumps(document))
    del payload['url_index'], payload['url_key']

    status, result = post(dict(payload, provider='opencode-go', dir=str(workspace), effort='high'))

    assert status == 200 and result['ok'] is True, result
    args = result['argv']
    assert args[args.index('--effort') + 1] == 'high'
    assert '--url-index' not in args
    with pytest.raises(ValueError, match='^invalid_effort$'):
        managed_catalog.thin_launcher().selection(path, 'dsh', 'opencode-go', payload['model'], effort='low')


def test_dynamic_go_spawn_uses_cached_server_efforts_and_allows_unrestricted_manifest(dynamic_spawn_http, tmp_path):
    post, payload, path = dynamic_spawn_http
    workspace = (tmp_path / 'workspace').resolve()
    subprocess.run(['git', 'init', '--quiet', str(workspace)], check=True)
    document = json.loads(path.read_text())
    document['backends']['opencode-go'] = {
        'kind': 'deepseek', 'model_source': 'opencode-go', 'credential_ref': {'fixture': True},
        'allowed_workspaces': [str(workspace)],
        'workspace_git_pins': {str(workspace): managed_catalog.CONNECTIONS['git_workspace_pin'](workspace)},
    }
    path.write_text(json.dumps(document))
    del payload['url_index'], payload['url_key']
    managed_catalog._server_efforts[(str(path), 'opencode-go', None)] = {
        payload['model']: ['none', 'low', 'medium', 'high'],
    }
    try:
        status, result = post(dict(payload, provider='opencode-go', dir=str(workspace), effort='medium'))
        assert status == 200 and result['effort'] == 'medium', result
        status, refused = post(dict(payload, provider='opencode-go', dir=str(workspace), effort='max'))
        assert status == 400 and refused['error_code'] == 'effort_not_declared'
    finally:
        managed_catalog._server_efforts.pop((str(path), 'opencode-go', None), None)


def test_connection_view_and_save_patch_only_the_effort_keys(tmp_path, monkeypatch):
    path = manifest(tmp_path, credential_ref={'store': 'keychain', 'service': 'x', 'account': 'y'})
    original = json.loads(path.read_text())
    rows = connection_efforts.view(str(path))
    assert rows == [{'id': 'maya', 'label': 'Maya', 'models': ['m1', 'm2'],
                     'efforts': ['low', 'high'], 'default_effort': 'high',
                     'model_efforts': {'m2': ['low', 'medium', 'high', 'max']},
                     'model_effort_defaults': {'m2': 'max'}}]
    assert 'credential_ref' not in json.dumps(rows)
    saved = connection_efforts.save(str(path), 'maya', {
        'efforts': ['none', 'low', 'medium', 'high'],
        'default_effort': 'medium',
        'model_efforts': {'m2': ['low', 'high']},
        'model_effort_defaults': {'m2': 'high'},
    })
    assert saved['efforts'] == ['none', 'low', 'medium', 'high']
    after = json.loads(path.read_text())
    assert after['backends']['maya']['credential_ref'] == original['backends']['maya']['credential_ref']
    assert after['backends']['maya']['urls'] == original['backends']['maya']['urls']
    assert after['enabled'] is True
    backups = list(tmp_path.glob('manifest.json.bak-effort-*'))
    assert len(backups) == 1 and json.loads(backups[0].read_text()) == original
    with pytest.raises(ValueError):
        connection_efforts.save(str(path), 'maya', {
            'efforts': ['low'], 'default_effort': 'high', 'model_efforts': {},
            'model_effort_defaults': {}})
    with pytest.raises(ValueError):
        connection_efforts.save(str(path), 'maya', {
            'efforts': ['hgih'], 'default_effort': None, 'model_efforts': {},
            'model_effort_defaults': {}})


def test_apply_effort_change_writes_the_next_request_file(tmp_path, monkeypatch):
    path = manifest(tmp_path)
    monkeypatch.setenv('AGENTSTACK_MANAGED_SPAWN_CONFIG', str(path))
    monkeypatch.setattr(server, 'RUNTIME_DIR', str(tmp_path))
    child = tmp_path / 'child-agents'
    child.mkdir(mode=0o700)
    state_dir = child / 'Worker.harness' / ('a' * 32)
    state_dir.mkdir(parents=True)
    (child / 'Worker.harness').mkdir(exist_ok=True)
    state = {'agent_name': 'Worker', 'program': 'dsh', 'launch_origin': 'child',
             'harness_state_dir': str(state_dir), 'project_key': 'p', 'agent_id': 1}
    (child / 'Worker.json').write_text(json.dumps(state))
    os.chmod(child / 'Worker.json', 0o600)
    (state_dir / 'input.json').write_text(json.dumps({'backend_id': 'maya', 'model': 'm1'}))
    os.chmod(state_dir / 'input.json', 0o600)
    (state_dir / 'effort-capability.json').write_text(json.dumps({'version': 1}))
    os.chmod(state_dir / 'effort-capability.json', 0o600)
    monkeypatch.setattr(server, '_has_session', lambda name: True)
    row = {'name': 'Worker', 'program': 'dsh', 'running': True}
    pane = {'session_id': '$4', 'server_pid': '52', 'created': 1200, 'pane_pid': 82}
    sessions = {'Worker': pane}
    tree = ({82: 'zsh', 95: 'node'}, {82: [95]})
    births = {82: 'pane start', 95: 'provider start'}
    monkeypatch.setattr(server, 'lookup_agent', lambda name: row)
    monkeypatch.setattr(server, 'tmux_state', lambda: sessions)
    monkeypatch.setattr(server, '_process_tree_snapshot', lambda **_: tree)
    monkeypatch.setattr(server, '_agent_process_pid', lambda *_: 95)
    monkeypatch.setattr(server, '_action_process_births', lambda pids: {pid: births[pid] for pid in pids})
    fields = server._action_launch_fields(pane, 'dsh', tree)
    proof = server._action_launch_revision(fields, births)

    result = server.apply_effort_change('Worker', 'high', proof)
    assert result['ok'] and result['pending'] is True, result
    after_write = (state_dir / 'effort.json').read_bytes()
    assert json.loads(after_write)['value'] == 'high'
    assert server.apply_effort_change('Worker', 'max', proof)['error_code'] == 'effort_not_declared'
    assert server.apply_effort_change('Worker', 'low', 'a' * 64)['ok'] is False
    assert server.apply_effort_change('Worker', 'low')['ok'] is False
    sessions.clear()
    assert server.apply_effort_change('Worker', 'low', proof)['ok'] is False
    sessions['Worker'] = dict(pane, session_id='$5')
    assert server.apply_effort_change('Worker', 'low', proof)['ok'] is False
    sessions['Worker'] = pane
    births[95] = 'replacement provider start'
    assert server.apply_effort_change('Worker', 'low', proof)['ok'] is False
    births[95] = 'provider start'
    row['running'] = False
    assert server.apply_effort_change('Worker', 'low', proof)['error_code'] == 'effort_not_live'
    row['running'] = True
    assert (state_dir / 'effort.json').read_bytes() == after_write
    assert (state_dir / 'effort-pending.json').read_bytes() == after_write

    reset = server.apply_effort_change('Worker', None, proof)
    assert reset['ok'] and json.loads((state_dir / 'effort.json').read_text())['value'] is None
    # A child launched with an effort resets to that value, not to the adapter default.
    (state_dir / 'input.json').write_text(json.dumps(
        {'backend_id': 'maya', 'model': 'm1', 'effort': 'high'}))
    os.chmod(state_dir / 'input.json', 0o600)
    launched = server.apply_effort_change('Worker', None, proof)
    assert launched['value'] == 'high' and launched['reset'] is True
    assert json.loads((state_dir / 'effort.json').read_text())['value'] == 'high'


def test_evidence_requires_a_fresh_record_and_ignores_broken_shapes(tmp_path, monkeypatch):
    state = {'harness_state_dir': str(tmp_path)}
    (tmp_path / 'effort-capability.json').write_text(json.dumps({'version': 1}))
    os.chmod(tmp_path / 'effort-capability.json', 0o600)
    (tmp_path / 'effort-applied.json').write_text(json.dumps([]))
    os.chmod(tmp_path / 'effort-applied.json', 0o600)
    assert server._effort_evidence(state)['kind'] == ''
    (tmp_path / 'effort-applied.json').write_text(json.dumps(
        {'value': 'high', 'at': 1.0, 'revision': 2}))
    old = server._effort_evidence(state)
    assert old['kind'] == '' and old['live'] is True
    (tmp_path / 'effort-pending.json').write_text(json.dumps(
        {'value': 'max', 'at': 'bad', 'revision': 3}))
    os.chmod(tmp_path / 'effort-pending.json', 0o600)
    assert server._effort_evidence(state)['kind'] == ''
    (tmp_path / 'effort-pending.json').write_text(json.dumps(
        {'value': 'max', 'at': server.time.time(), 'revision': 3}))
    pending = server._effort_evidence(state)
    assert pending['kind'] == 'pending' and pending['value'] == 'max'
    (tmp_path / 'effort-applied.json').write_text(json.dumps(
        {'value': 'max', 'at': server.time.time(), 'revision': 3}))
    os.chmod(tmp_path / 'effort-applied.json', 0o600)
    assert server._effort_evidence(state)['kind'] == 'applied'
    monkeypatch.setattr(server.time, 'time', lambda: pending['at'] + 600)
    assert server._effort_evidence(state)['kind'] == 'applied'


def test_pending_is_written_first_and_rolled_back_on_failure(tmp_path, monkeypatch):
    target = tmp_path / 'effort-pending.json'
    target.write_text(json.dumps({'value': 'high', 'revision': 1}))
    os.chmod(target, 0o600)
    calls = []
    real = server._write_private_json

    def failing(path, payload):
        calls.append(Path(path).name)
        if Path(path).name == 'effort.json':
            raise OSError('disk full')
        return real(path, payload)

    monkeypatch.setattr(server, '_write_private_json', failing)
    with pytest.raises(OSError):
        server._write_effort_state(str(tmp_path), 'max', 2)
    assert calls[0] == 'effort-pending.json'
    assert json.loads(target.read_text())['value'] == 'high'


@pytest.mark.parametrize('settings,reasoning,expected', [
    ({'efforts': False}, None, None),
    ({'efforts': ''}, None, None),
    ({'model_efforts': 'bad'}, None, None),
    ({'efforts': []}, None, ['off', 'low', 'high', 'xhigh']),
    ({}, {'supported': False}, None),
    ({}, {'supported': True, 'effort': ['low']}, ['low']),
    ({'efforts': ['low', 'high']}, {'supported': True, 'effort': ['low']}, ['low']),
    ({}, {'supported': True, 'effort': 'bad'}, None),
])
def test_local_discovered_effort_admission(dynamic_spawn_http, monkeypatch, settings, reasoning, expected):
    post, payload, path = dynamic_spawn_http
    data = json.loads(path.read_text())
    spec = data['backends'][payload['provider']]
    spec.pop('efforts')
    spec.update(settings)
    path.write_text(json.dumps(data))
    payload['model'] = 'qwen4-35b-a3b'
    launcher = managed_catalog.thin_launcher()
    api = launcher.native_server_models
    raw = {'id': payload['model']}
    if reasoning is not None:
        raw['capabilities'] = {'reasoning': reasoning}
    monkeypatch.setattr(api, 'read_key', lambda *_: 'fixture')
    monkeypatch.setattr(api, 'model_payload', lambda *_: {'data': [raw]})
    providers = managed_catalog.discover_catalog(server._spawn_catalog_providers(), str(path), mode='legacy')
    model = providers[0]['models'][0]
    assert [h['efforts'] for h in model['harnesses']] == [expected, expected]
    assert post(payload)[0] == 200
    assert post(dict(payload, effort='high'))[0] == (200 if 'high' in (expected or []) else 400)
    if expected:
        assert post(dict(payload, effort='low'))[0] == 200
    if reasoning is not None:
        with pytest.raises(ValueError, match='effort_not_declared'):
            launcher.dynamic_prelaunch(dict(payload, manifest_file=str(path), backend_id=payload['provider'],
                                           program='dsh', effort='high'))


def test_reasoning_without_explicit_levels_preserves_known_efforts():
    api = managed_catalog.thin_launcher().native_server_models
    model = 'qwen4-35b-a3b'
    for reasoning in (True, {}, {'supported': 'yes'}, {'supported': True}):
        reported = api.model_efforts({'id': model, 'capabilities': {'reasoning': reasoning}})
        assert reported is None
        assert managed_catalog.local_spawn_efforts({}, model, reported)[:2] == managed_catalog.known_model_efforts(model)
