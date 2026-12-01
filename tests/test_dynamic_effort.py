"""Declared effort lists for dynamic connections and the dsh live change."""
import json
import os
from pathlib import Path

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
    state_dir = child / 'Worker.harness' / ('a' * 32)
    state_dir.mkdir(parents=True)
    (child / 'Worker.harness').mkdir(exist_ok=True)
    state = {'agent_name': 'Worker', 'program': 'dsh', 'launch_origin': 'child',
             'harness_state_dir': str(state_dir), 'project_key': 'p', 'agent_id': 1}
    (child / 'Worker.json').write_text(json.dumps(state))
    (state_dir / 'input.json').write_text(json.dumps({'backend_id': 'maya', 'model': 'm1'}))
    os.chmod(state_dir / 'input.json', 0o600)
    (state_dir / 'effort-capability.json').write_text(json.dumps({'version': 1}))
    os.chmod(state_dir / 'effort-capability.json', 0o600)
    monkeypatch.setattr(server, '_card_private_mapping', lambda p: state if Path(p).name == 'Worker.json' else {})
    monkeypatch.setattr(server, '_has_session', lambda name: True)
    monkeypatch.setattr(server, 'lookup_agent', lambda name: {'name': name, 'session_action_revision': 'rev1'})

    result = server.apply_effort_change('Worker', 'high', 'rev1')
    assert result['ok'] and result['pending'] is True
    assert json.loads((state_dir / 'effort.json').read_text())['value'] == 'high'
    assert server.apply_effort_change('Worker', 'max', 'rev1')['error_code'] == 'effort_not_declared'
    assert server.apply_effort_change('Worker', 'high', 'other')['ok'] is False
    reset = server.apply_effort_change('Worker', None, 'rev1')
    assert reset['ok'] and json.loads((state_dir / 'effort.json').read_text())['value'] is None
    # A child launched with an effort resets to that value, not to the adapter default.
    (state_dir / 'input.json').write_text(json.dumps(
        {'backend_id': 'maya', 'model': 'm1', 'effort': 'high'}))
    os.chmod(state_dir / 'input.json', 0o600)
    launched = server.apply_effort_change('Worker', None, 'rev1')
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
