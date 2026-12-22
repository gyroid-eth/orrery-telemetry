import io
import json
from http.server import ThreadingHTTPServer
from threading import Thread
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import pytest

from dashboard import managed_catalog, server
from dashboard.quotas.opencode_go import OpenCodeGoUsageProvider
from dashboard.quotas.opencode_go_worker import ENDPOINT, fetch_usage
from hooks import harness_child, opencode_go_models


MODEL_LIST = {'data': [
    {'id': 'deepseek-v4.1-flash', 'name': 'DeepSeek V4.1 Flash', 'type': 'chat',
     'limit': {'context': 1000000, 'output': 384000}, 'api': {'chat-completions': {}},
     'modalities': {'input': ['text', 'image/jpeg']}},
    {'id': 'next-model', 'name': 'New Chat Model', 'type': 'chat',
     'api': {'responses': {}}, 'capabilities': {'tools': {'supported': False}}},
    {'id': 'embed', 'type': 'embedding'},
    {'id': 'sample-chat', 'type': 'chat',
     'cost': {'text': {'input': {'price': 0}, 'output': {'price': 0}}}},
]}


def test_go_catalog_admits_translated_chat_and_explains_unavailable_pairs(tmp_path, monkeypatch):
    manifest = tmp_path / 'manifest.json'
    manifest.write_text(json.dumps({'enabled': True, 'backends': {
        'opencode-go': {'kind': 'deepseek', 'label': 'OpenCode Go', 'model_source': 'opencode-go',
                        'credential_ref': {'fixture': True}, 'allowed_workspaces': [str(tmp_path)],
                        'workspace_git_pins': {str(tmp_path): {'root': [1, 2], 'git_common_dir': [1, 3]}}},
    }}))
    models_api = managed_catalog.thin_launcher().opencode_go_models
    monkeypatch.setattr(managed_catalog, 'dynamic_selection', lambda *args, **kwargs: {})
    monkeypatch.setattr(models_api, 'read_models', lambda *args, **kwargs: models_api.parse_models(MODEL_LIST))
    rows = managed_catalog.standard_catalog(manifest, mode='legacy')
    assert rows[0]['dynamic_models'] and rows[0]['workspace_restricted'] and rows[0]['relayed']
    assert rows[0]['locality'] == 'cloud'
    assert not rows[0]['models']
    result, = managed_catalog.discover_catalog(rows, manifest, mode='legacy')
    default, new, embedding, free = result['models']
    assert default['default'] and default['display_name'] == 'DeepSeek V4.1 Flash'
    assert default['context'] == 1000000 and default['vision']
    assert models_api.parse_models(MODEL_LIST)['deepseek-v4.1-flash']['output'] == 384000
    assert all(row['available'] for row in default['harnesses'])
    assert [(row['available'], row['reason']) for row in new['harnesses']] == [
        (False, 'model_tools_unsupported'), (True, None),
    ]
    assert {row['reason'] for row in embedding['harnesses']} == {'chat_model_required'}
    assert {row['reason'] for row in free['harnesses']} == {'opencode_app_required'}
    assert all(not row['available'] for row in free['harnesses'])
    assert all('url_index' not in model for model in result['models'])


def test_workspace_preview_checks_selected_folder_and_does_not_disclose_roots(tmp_path, monkeypatch):
    allowed = tmp_path.resolve() / 'public'
    allowed.mkdir()
    manifest = tmp_path / 'manifest.json'
    manifest.write_text(json.dumps({'enabled': True, 'backends': {
        'preview': {'kind': 'strata', 'allowed_workspaces': [str(allowed)]},
    }}))
    monkeypatch.setenv('AGENTSTACK_MANAGED_SPAWN_CONFIG', str(manifest))
    http = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
    worker = Thread(target=http.serve_forever, daemon=True)
    worker.start()
    try:
        def fetch(directory, **headers):
            query = urlencode({'provider': 'preview', 'dir': directory})
            request = Request(f'http://127.0.0.1:{http.server_port}/api/spawn-workspace?{query}', headers=headers)
            with urlopen(request, timeout=3) as response:
                return json.load(response)
        assert fetch(allowed) == {'allowed': True}
        assert fetch(tmp_path) == {'allowed': False}
        with pytest.raises(HTTPError) as error:
            fetch(allowed, Origin='https://foreign.example')
        assert error.value.code == 403
    finally:
        http.shutdown()
        http.server_close()
        worker.join(timeout=2)


def test_go_uses_workspace_inventory_and_blocks_unsupported_launch(monkeypatch, tmp_path):
    config = {'credential_ref': {'fixture': True}, 'model_source': 'opencode-go'}
    def payload(url, key, *, user_agent):
        assert url == 'https://opencode.ai/inference/go/v1/models'
        assert key == 'fixture-token'
        assert user_agent == 'orrery-telemetry/1.0'
        return MODEL_LIST
    monkeypatch.setattr(opencode_go_models.llm_secret_reader, 'read_ref', lambda ref: 'fixture-token')
    monkeypatch.setattr(opencode_go_models.native_server_models, 'model_payload', payload)
    monkeypatch.setattr(harness_child.native_connections, 'read_manifest', lambda path: {})
    monkeypatch.setattr(harness_child.native_connections, 'resolve_connection', lambda *args: ('deepseek', config))
    monkeypatch.setattr(harness_child.native_connections, 'require_workspace', lambda *args: None)
    monkeypatch.setattr(harness_child, 'selection', lambda *args: {'workspace_restricted': True})
    source = {'manifest_file': str(tmp_path/'manifest.json'), 'backend_id': 'opencode-go', 'cwd': str(tmp_path),
              'program': 'dsh', 'model': 'deepseek-v4.1-flash'}
    assert harness_child.dynamic_prelaunch(source)['workspace_restricted']
    assert source['server_context'] == {'n_ctx': 1000000}
    assert source['server_output'] == 384000
    assert source['server_input_modalities'] == ['text', 'image']
    with pytest.raises(ValueError, match='model_tools_unsupported'):
        harness_child.dynamic_prelaunch({**source, 'model': 'next-model'})
    with pytest.raises(ValueError, match='model_not_served'):
        harness_child.dynamic_prelaunch({**source, 'model': 'missing'})
    with pytest.raises(ValueError, match='chat_model_required'):
        harness_child.dynamic_prelaunch({**source, 'model': 'embed', 'program': 'hermes'})
    for harness in ('dsh', 'hermes'):
        with pytest.raises(ValueError, match='opencode_app_required'):
            harness_child.dynamic_prelaunch({**source, 'model': 'sample-chat', 'program': harness})


def test_go_worker_and_quota_projection_use_all_three_windows(tmp_path, monkeypatch):
    class FixtureEndpoint:
        def open(self, request, *, timeout):
            assert request.full_url == ENDPOINT and timeout == 8
            assert request.get_header('Authorization') == 'Bearer fixture-only'
            assert request.get_header('User-agent') == 'orrery-telemetry/1.0'
            return io.BytesIO(json.dumps({'usage': {
                'rolling': {'status': 'ok', 'percent': 30, 'resetsAt': '2026-11-29T23:00:00Z'},
                'weekly': {'status': 'rate-limited', 'percent': 100},
                'monthly': {'status': 'ok', 'percent': 12.5},
            }}).encode())

    response = fetch_usage('fixture-only', opener=FixtureEndpoint())
    assert response['ok'] and 'fixture-only' not in json.dumps(response)
    manifest = tmp_path / 'manifest.json'
    manifest.write_text(json.dumps({'enabled': True, 'backends': {
        'opencode-go': {'kind': 'deepseek', 'credential_ref': {'fixture': True}},
    }}))
    monkeypatch.setenv('AGENTSTACK_MANAGED_SPAWN_CONFIG', str(manifest))
    monkeypatch.setenv('OPENCODE_GO_API_KEY', 'a-key-in-the-parent')

    def runner(argv, **kwargs):
        assert argv[-1] == str(manifest)
        assert 'OPENCODE_GO_API_KEY' not in kwargs['env']
        return SimpleNamespace(returncode=0, stdout=json.dumps(response))

    provider = OpenCodeGoUsageProvider(runner=runner)
    assert provider.is_enabled()
    snapshot = provider.read()
    assert snapshot.status == 'ok' and snapshot.provider == 'opencode-go'
    assert [(window.id, window.remaining_percent) for window in snapshot.buckets] == [
        ('rolling', 70.0), ('weekly', 0.0), ('monthly', 87.5),
    ]
    assert snapshot.buckets[0].resets_at is not None


def test_go_catalog_wires_api_reasoning_efforts_and_caches_server_efforts(tmp_path, monkeypatch):
    payload = {'data': [
        {'id': 'deepseek-v4.1-flash', 'name': 'DeepSeek V4.1 Flash', 'type': 'chat',
         'limit': {'context': 128000, 'output': 64000},
         'capabilities': {'reasoning': {'supported': True, 'effort': ['low', 'medium', 'high'], 'toggle': True}}},
        {'id': 'no-think', 'name': 'No Think', 'type': 'chat',
         'limit': {'context': 64000},
         'capabilities': {'reasoning': {'supported': False}}},
    ]}
    manifest = tmp_path / 'manifest.json'
    manifest.write_text(json.dumps({'enabled': True, 'backends': {
        'opencode-go': {'kind': 'deepseek', 'label': 'OpenCode Go', 'model_source': 'opencode-go',
                        'credential_ref': {'fixture': True}, 'allowed_workspaces': [str(tmp_path)],
                        'workspace_git_pins': {str(tmp_path): {'root': [1, 2], 'git_common_dir': [1, 3]}}},
    }}))
    models_api = managed_catalog.thin_launcher().opencode_go_models
    monkeypatch.setattr(managed_catalog, 'dynamic_selection', lambda *args, **kwargs: {})
    monkeypatch.setattr(models_api, 'read_models', lambda *args, **kwargs: models_api.parse_models(payload))
    monkeypatch.setenv('AGENTSTACK_MANAGED_SPAWN_CONFIG', str(manifest))
    try:
        rows = managed_catalog.standard_catalog(manifest, mode='legacy')
        result, = managed_catalog.discover_catalog(rows, manifest, mode='legacy')
        flash, no_think = result['models']
        expected = ['none', 'low', 'medium', 'high']
        assert flash['efforts'] == expected and flash['effort_source'] == 'server'
        for harness in flash['harnesses']:
            assert harness['efforts'] == expected and harness['effort_source'] == 'server'
        assert 'efforts' not in no_think
        assert server.dynamic_effort_error('opencode-go', 'deepseek-v4.1-flash', 'medium', None) is None
        assert server.dynamic_effort_error('opencode-go', 'deepseek-v4.1-flash', 'max', None)['error_code'] == 'effort_not_declared'
        assert server.dynamic_effort_error('opencode-go', 'no-think', 'low', None)['error_code'] == 'effort_not_declared'
    finally:
        managed_catalog._server_efforts.pop((str(manifest), 'opencode-go', None), None)


def test_go_prelaunch_enforces_api_reasoning_efforts_and_manifest_intersection(tmp_path, monkeypatch):
    payload = {'data': [
        {'id': 'deepseek-v4.1-flash', 'name': 'DeepSeek V4.1 Flash', 'type': 'chat',
         'limit': {'context': 128000, 'output': 64000},
         'capabilities': {'reasoning': {'supported': True, 'effort': ['low', 'medium', 'high'], 'toggle': True}}},
        {'id': 'no-think', 'name': 'No Think', 'type': 'chat',
         'limit': {'context': 64000},
         'capabilities': {'reasoning': {'supported': False}}},
    ]}
    config = {'credential_ref': {'fixture': True}, 'model_source': 'opencode-go'}
    monkeypatch.setattr(opencode_go_models.llm_secret_reader, 'read_ref', lambda ref: 'fixture-token')
    monkeypatch.setattr(opencode_go_models.native_server_models, 'model_payload', lambda *a, **k: payload)
    monkeypatch.setattr(harness_child.native_connections, 'read_manifest', lambda path: {})
    monkeypatch.setattr(harness_child.native_connections, 'resolve_connection', lambda *args: ('deepseek', config))
    monkeypatch.setattr(harness_child.native_connections, 'require_workspace', lambda *args: None)
    monkeypatch.setattr(harness_child, 'selection', lambda *args: {'ok': True})
    source = {'manifest_file': str(tmp_path / 'manifest.json'), 'backend_id': 'opencode-go',
              'cwd': str(tmp_path), 'program': 'dsh', 'model': 'deepseek-v4.1-flash', 'effort': 'medium'}
    assert harness_child.dynamic_prelaunch(source) == {'ok': True}
    assert source['server_efforts'] == ['none', 'low', 'medium', 'high']
    with pytest.raises(ValueError, match='^effort_not_declared$'):
        harness_child.dynamic_prelaunch({**source, 'effort': 'max'})
    with pytest.raises(ValueError, match='^effort_not_declared$'):
        harness_child.dynamic_prelaunch({**source, 'model': 'no-think', 'effort': 'low'})
    config['efforts'] = ['low', 'high']
    with pytest.raises(ValueError, match='^effort_not_declared$'):
        harness_child.dynamic_prelaunch({**source, 'effort': 'medium'})


def test_go_catalog_falls_back_default_model_to_first_available_chat(tmp_path, monkeypatch):
    payload = {'data': [
        {'id': 'embed', 'type': 'embedding'},
        {'id': 'free-chat', 'type': 'chat',
         'cost': {'text': {'input': {'price': 0}, 'output': {'price': 0}}}},
        {'id': 'replacement-chat', 'name': 'Replacement Chat', 'type': 'chat',
         'limit': {'context': 128000}},
        {'id': 'second-chat', 'name': 'Second Chat', 'type': 'chat',
         'limit': {'context': 128000}},
    ]}
    manifest = tmp_path / 'manifest.json'
    manifest.write_text(json.dumps({'enabled': True, 'backends': {
        'opencode-go': {'kind': 'deepseek', 'label': 'OpenCode Go', 'model_source': 'opencode-go',
                        'credential_ref': {'fixture': True}, 'allowed_workspaces': [str(tmp_path)],
                        'workspace_git_pins': {str(tmp_path): {'root': [1, 2], 'git_common_dir': [1, 3]}}},
    }}))
    models_api = managed_catalog.thin_launcher().opencode_go_models
    monkeypatch.setattr(managed_catalog, 'dynamic_selection', lambda *args, **kwargs: {})
    monkeypatch.setattr(models_api, 'read_models', lambda *args, **kwargs: models_api.parse_models(payload))
    try:
        rows = managed_catalog.standard_catalog(manifest, mode='legacy')
        result, = managed_catalog.discover_catalog(rows, manifest, mode='legacy')
        assert result['default_model'] == 'replacement-chat'
        assert {row['id']: row['default'] for row in result['models']} == {
            'embed': False, 'free-chat': False, 'replacement-chat': True, 'second-chat': False,
        }
    finally:
        managed_catalog._server_efforts.pop((str(manifest), 'opencode-go', None), None)
