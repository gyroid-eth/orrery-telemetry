"""Exercise dsh approval selection without a running dashboard or native CLI."""
import asyncio
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from dashboard import provider_server, server
from hooks import child_resume, harness_child, native_connections, native_server_models
import test_dsh_thin_config
from test_harness_child import staged
from test_spawn_child_harness import fixture as shell_fixture
from test_spawn_dry_run import spawn_http


ROOT = Path(__file__).resolve().parents[1]
DEFAULT = 'workspace-write'


@pytest.mark.parametrize(('configured', 'expected'), [
    (None, 'danger-full-access'), ('', 'danger-full-access'), ('workspace-write', DEFAULT),
    ('auto-review', 'auto-review'), ('danger-full-access', 'danger-full-access'),
    ('never', DEFAULT), ('AUTO-REVIEW', DEFAULT),
])
def test_resolve_dsh_approval_mode_falls_back_to_the_product_default(configured, expected):
    assert native_connections.resolve_dsh_approval_mode(None, configured=configured) == expected


def test_resolve_dsh_approval_mode_rejects_an_invalid_explicit_choice():
    with pytest.raises(ValueError, match='^invalid_dsh_approval_mode$'):
        native_connections.resolve_dsh_approval_mode('never')


@pytest.mark.parametrize(('configured', 'expected'), [
    (None, 'danger-full-access'), ('', 'danger-full-access'), ('workspace-write', DEFAULT),
    ('auto-review', 'auto-review'), ('danger-full-access', 'danger-full-access'),
    ('never', DEFAULT),
])
def test_ego_launch_sandboxes_reads_the_machine_dsh_default(
        monkeypatch, tmp_path, configured, expected):
    monkeypatch.delenv('AGENTSTACK_DSH_APPROVAL_MODE', raising=False)
    monkeypatch.setenv('AGENTSTACK_HOME', str(tmp_path))
    if configured is not None:
        (tmp_path / 'env.sh').write_text(
            "export AGENTSTACK_DSH_APPROVAL_MODE='%s'\n" % configured)
    assert server._ego_launch_sandboxes(
        standalone=False, install_home=str(tmp_path))['dsh'] == expected


def test_explicit_dsh_approval_mode_wins_over_the_machine_default(monkeypatch, tmp_path):
    monkeypatch.setenv('AGENTSTACK_DSH_APPROVAL_MODE', 'danger-full-access')
    assert server._ego_launch_sandboxes(
        standalone=False, dsh_approval_mode='auto-review')['dsh'] == 'auto-review'


@pytest.fixture
def dsh_catalog(monkeypatch, dsh_runtime, tmp_path):
    script = tmp_path / 'fixture-launcher'
    script.touch()
    monkeypatch.setenv('AGENTSTACK_MANAGED_SPAWN_CONFIG', str(dsh_runtime.manifest))
    for module in (server, provider_server):
        monkeypatch.setattr(module, 'FRESH_MODE', False)
        monkeypatch.setattr(module, '_is_wsl', lambda: False)
        monkeypatch.setattr(module, 'SPAWN_SCRIPT', str(script))
        monkeypatch.setattr(module, 'RUNTIME_DIR', str(tmp_path / 'runtime'))
        monkeypatch.setattr(module, '_project_key', lambda: '/fixture/project')
        monkeypatch.setattr(module, '_mcp_call', lambda *_: pytest.fail('launch attempted registration'))
        monkeypatch.setattr(module, '_suggest_any_spawn_name', lambda: 'FixtureChild')
        monkeypatch.setattr(module, '_spawn_catalog_providers', lambda: [
            {'id': 'strata', 'models': [{'id': dsh_runtime.doc['model'], 'harnesses': [
                {'id': 'dsh', 'available': True},
                {'id': 'hermes', 'available': True},
            ]}]},
        ])
    return tmp_path


@pytest.mark.parametrize('mode', [None, DEFAULT, 'auto-review', 'danger-full-access'])
def test_dsh_spawn_preview_passes_only_the_requested_approval_mode(
        spawn_http, dsh_catalog, dsh_runtime, mode):
    payload = dict(standalone=True, dir=str(dsh_catalog), task='Fixture', dry_run=True,
                   provider='strata', model=dsh_runtime.doc['model'], harness='dsh')
    if mode is not None:
        payload['dsh_approval_mode'] = mode
    status, result = spawn_http(payload)
    assert status == 200 and result['ok'], result
    argv = result['argv']
    if mode is None:
        assert '--dsh-approval-mode' not in argv
    else:
        assert argv[argv.index('--dsh-approval-mode') + 1] == mode


@pytest.mark.parametrize('mode', ['workspace-write', 'danger-full-access'])
def test_hermes_permission_choice_is_a_launcher_environment_value(
        spawn_http, dsh_catalog, dsh_runtime, mode):
    payload = dict(standalone=True, dir=str(dsh_catalog), task='Fixture', dry_run=True,
                   provider='strata', model=dsh_runtime.doc['model'], harness='hermes',
                   hermes_permission=mode)
    status, result = spawn_http(payload)
    assert status == 200 and result['ok'], result
    assert result['launcher_env']['AGENTSTACK_HERMES_PERMISSION'] == mode
    assert '--hermes-permission' not in result['argv']


@pytest.mark.parametrize('harness', ['dsh', 'claude', None])
def test_hermes_permission_rejects_other_harnesses(spawn_http, dsh_catalog, dsh_runtime, harness):
    payload = dict(standalone=True, dir=str(dsh_catalog), task='Fixture', dry_run=True,
                   provider='strata', model=dsh_runtime.doc['model'],
                   hermes_permission='workspace-write')
    if harness is not None:
        payload['harness'] = harness
    status, result = spawn_http(payload)
    assert status == 400
    assert result['error_code'] == 'invalid_hermes_permission'


def test_fresh_backend_rejects_hermes_permission(tmp_path):
    from dashboard.fresh_backend import Backend
    payload = dict(standalone=True, task='Fixture', dir=str(tmp_path), provider='strata',
                   harness='hermes', hermes_permission='danger-full-access')
    with pytest.raises(Exception, match='FRESH_SPAWN_FIELDS_INVALID'):
        Backend.validate(payload, [str(tmp_path)])


@pytest.mark.parametrize('mode', ['', None, 'never', {}, True])
def test_hermes_permission_rejects_unknown_values(spawn_http, dsh_catalog, dsh_runtime, mode):
    payload = dict(standalone=True, dir=str(dsh_catalog), task='Fixture', dry_run=True,
                   provider='strata', model=dsh_runtime.doc['model'], harness='hermes',
                   hermes_permission=mode)
    status, result = spawn_http(payload)
    assert status == 400
    assert result['error_code'] == 'invalid_hermes_permission'


@pytest.mark.parametrize(('harness', 'mode'), [
    ('dsh', ''), ('dsh', None), ('dsh', 'never'), ('dsh', {}), ('dsh', True),
    ('hermes', DEFAULT), ('hermes', 'danger-full-access'),
])
def test_spawn_rejects_invalid_or_non_dsh_approval_choices(spawn_http, dsh_catalog, harness, mode):
    status, result = spawn_http(dict(standalone=True, dir=str(dsh_catalog), task='Fixture', dry_run=True,
        provider='strata', model='fixture-model', harness=harness, dsh_approval_mode=mode))
    assert status == 400
    assert result['error_code'] == 'invalid_dsh_approval_mode'


@pytest.mark.parametrize('dynamic', [False, True])
def test_legacy_spawn_rejects_missing_reviewer_before_registration(
        spawn_http, dsh_catalog, dsh_runtime, monkeypatch, dynamic):
    payload = dict(standalone=True, dir=str(dsh_catalog), task='Fixture',
                   provider='strata', model=dsh_runtime.doc['model'], harness='dsh', dsh_approval_mode='auto-review')
    if dynamic:
        server_url = 'https://fixture.invalid/v1'
        manifest = harness_child.read(dsh_runtime.manifest)
        manifest['backends']['strata'].update(
            model_source='server', urls=[server_url], credential_ref={'store': 'fixture'})
        harness_child.save(dsh_runtime.manifest, manifest)
        for module in (server, provider_server):
            monkeypatch.setattr(module, '_spawn_catalog_providers', lambda: [
                {'id': 'strata', 'dynamic_models': True, 'models': []},
            ])
        payload.update(url_index=0, url_key=native_server_models.url_key(server_url))
    dsh_runtime.reviewer_entry.unlink()
    status, result = spawn_http(payload)
    assert status == 400
    assert result['error_code'] == 'spawn_pair_unavailable'
    assert 'Auto review package is unavailable' in result['error']


def test_standard_shell_preserves_the_dsh_approval_argument(tmp_path):
    env, work, token = shell_fixture(tmp_path)
    env['AGENTSTACK_CHILD_RESUME_RETENTION_DAYS'] = '0'
    result = subprocess.run(['/bin/bash', str(ROOT / 'hooks/spawn_child.sh'), '--pre-registered',
        'HarnessChild', '--child-token-file', str(token), '--harness', 'dsh', '--backend', 'strata',
        '--dsh-approval-mode', 'auto-review', '--model', 'fixture-model', '--standalone', '', str(work)],
        env=env, cwd=ROOT, capture_output=True, text=True, timeout=25)
    assert result.returncode == 0, result.stderr
    state = harness_child.read(Path(env['AGENTSTACK_RUNTIME_DIR']) / 'child-agents/HarnessChild.json')
    assert harness_child.read(Path(state['harness_state_dir']) / 'input.json')['dsh_approval_mode'] == 'auto-review'


def test_standard_shell_reads_the_machine_dsh_default_from_env_sh(tmp_path):
    env, work, token = shell_fixture(tmp_path)
    env['AGENTSTACK_CHILD_RESUME_RETENTION_DAYS'] = '0'
    env.pop('AGENTSTACK_DSH_APPROVAL_MODE', None)
    install_home = Path(env['AGENTSTACK_HOME'])
    install_home.mkdir(mode=0o700, parents=True, exist_ok=True)
    (install_home / 'env.sh').write_text(
        "export AGENTSTACK_DSH_APPROVAL_MODE=danger-full-access\n")
    (install_home / 'env.sh').chmod(0o600)
    result = subprocess.run(['/bin/bash', str(ROOT / 'hooks/spawn_child.sh'), '--pre-registered',
        'HarnessChild', '--child-token-file', str(token), '--harness', 'dsh', '--backend', 'strata',
        '--model', 'fixture-model', '--standalone', '', str(work)],
        env=env, cwd=ROOT, capture_output=True, text=True, timeout=25)
    assert result.returncode == 0, result.stderr
    state = harness_child.read(Path(env['AGENTSTACK_RUNTIME_DIR']) / 'child-agents/HarnessChild.json')
    assert harness_child.read(Path(state['harness_state_dir']) / 'input.json')['dsh_approval_mode'] == 'danger-full-access'


@pytest.fixture
def dsh_runtime():
    runtime = test_dsh_thin_config.ThinTests()
    runtime.setUp()
    try:
        yield runtime
    finally:
        runtime.doCleanups()


def test_static_preflight_cache_is_scoped_to_the_mode_and_reviewer_files(dsh_runtime):
    args = (str(dsh_runtime.manifest), 'dsh', 'strata', dsh_runtime.doc['model'])
    assert harness_child.selection(*args)['python'] == sys.executable
    assert harness_child.selection(*args, dsh_approval_mode='auto-review')['python'] == sys.executable
    entry = dsh_runtime.reviewer_entry.read_text()
    dsh_runtime.reviewer_entry.unlink()
    with pytest.raises(ValueError, match='^auto_review_unavailable$'):
        harness_child.selection(*args, dsh_approval_mode='auto-review')
    assert harness_child.selection(*args)['python'] == sys.executable
    dsh_runtime.reviewer_entry.write_text(entry)
    assert harness_child.selection(*args, dsh_approval_mode='auto-review')['python'] == sys.executable


@pytest.mark.parametrize('mode', [None, DEFAULT, 'auto-review', 'danger-full-access'])
def test_dsh_retains_the_mode_through_managed_resume(tmp_path, monkeypatch, dsh_runtime, mode):
    args = staged(tmp_path)
    args.manifest = str(dsh_runtime.manifest)
    args.mcp_config = dsh_runtime.doc['mcp_config']
    args.model = dsh_runtime.doc['model']
    args.dsh_approval_mode = mode
    args.parent_agent = 'FixtureParent'
    monkeypatch.setenv('AGENTSTACK_CHILD_SANDBOX', 'off')
    monkeypatch.setenv('AGENTSTACK_CLAUDE_JSON', str(tmp_path / 'no-settings.json'))
    monkeypatch.setattr(harness_child.child_tools, 'native_codex_config', lambda: {})
    monkeypatch.setattr(harness_child, 'personal_skill_home', lambda _: (None, 'fixture'))
    directory = harness_child.prepare(args)
    source = directory / 'input.json'
    saved = harness_child.read(source)
    assert saved['dsh_approval_mode'] == (mode or 'danger-full-access')
    first = harness_child.read(directory / 'launch.json')
    child_resume._atomic_json(directory / 'native-session.json', {
        'harness': 'dsh', 'native_session_id': 'fixture-session', 'created_at': '2026-10-19T00:00:00Z',
    })
    state_file = Path(args.runtime_dir) / 'child-agents' / (args.agent_name + '.json')
    child_resume._atomic_json(state_file, {**harness_child.read(state_file),
        'resume_in_progress_at': 'fixture', 'parent_agent': args.parent_agent})
    if mode is None:
        saved.pop('dsh_approval_mode')
        saved['child_sandbox'] = False
        child_resume._atomic_json(source, saved)
    monkeypatch.setenv('AGENTSTACK_CHILD_SANDBOX', 'on')
    assert harness_child.prepare_resume(args.runtime_dir, args.agent_name) == directory
    resumed = harness_child.read(directory / 'launch.json')
    expected_pin = mode if mode == 'danger-full-access' else DEFAULT
    assert first['env']['DSH_PERMISSION_MODE'] == (expected_pin if mode else 'danger-full-access')
    assert resumed['env']['DSH_PERMISSION_MODE'] == expected_pin
    assert resumed['argv'][-2:] == ['--resume', 'fixture-session']
    rows = harness_child.read(Path(resumed['config_dir']) / 'native.patch.json')
    ids = {row['id'] for patch in rows for row in patch.get('insert', [])}
    assert ('auto-review' in ids) == (mode == 'auto-review')
    restored = harness_child.read(source)
    assert restored['dsh_approval_mode'] == (mode or DEFAULT)
    child_resume._atomic_json(source, {**restored, 'dsh_approval_mode': None})
    with pytest.raises(child_resume.ResumeStateError, match='saved dsh approval mode'):
        harness_child.prepare_resume(args.runtime_dir, args.agent_name)
    assert harness_child.read(directory / 'launch.json') == resumed


@pytest.mark.parametrize(('configured', 'requested', 'expected'), [
    (None, None, 'danger-full-access'),
    ('', None, 'danger-full-access'),
    ('auto-review', None, 'auto-review'),
    ('danger-full-access', None, 'danger-full-access'),
    ('never', None, DEFAULT),
    ('danger-full-access', 'auto-review', 'auto-review'),
])
def test_machine_dsh_default_applies_to_prepare(
        tmp_path, monkeypatch, dsh_runtime, configured, requested, expected):
    args = staged(tmp_path)
    args.manifest = str(dsh_runtime.manifest)
    args.mcp_config = dsh_runtime.doc['mcp_config']
    args.model = dsh_runtime.doc['model']
    args.parent_agent = 'FixtureParent'
    args.dsh_approval_mode = requested
    monkeypatch.setenv('AGENTSTACK_CHILD_SANDBOX', 'off')
    monkeypatch.setenv('AGENTSTACK_CLAUDE_JSON', str(tmp_path / 'no-settings.json'))
    monkeypatch.setattr(harness_child.child_tools, 'native_codex_config', lambda: {})
    monkeypatch.setattr(harness_child, 'personal_skill_home', lambda _: (None, 'fixture'))
    if configured is None:
        monkeypatch.delenv('AGENTSTACK_DSH_APPROVAL_MODE', raising=False)
    else:
        monkeypatch.setenv('AGENTSTACK_DSH_APPROVAL_MODE', configured)
    directory = harness_child.prepare(args)
    assert harness_child.read(directory / 'input.json')['dsh_approval_mode'] == expected


def test_fresh_dsh_reuses_the_managed_approval_choice(tmp_path, monkeypatch, dsh_runtime):
    monkeypatch.syspath_prepend(str(ROOT / 'packages/agentstack_mail/src'))
    from agentstack_mail import fresh_harness, fresh_proxy

    async def owner(_):
        return {'agent_name': 'FixtureChild'}

    monkeypatch.setattr(fresh_proxy, 'verified_owner', owner)
    monkeypatch.setenv('AGENTSTACK_CLAUDE_JSON', str(tmp_path / 'no-settings.json'))
    selection = dict(manifest_file=str(dsh_runtime.manifest.resolve()), backend_id='strata',
                     dsh_approval_mode='auto-review')
    runner, _, pins = fresh_harness.selection(ROOT, 'dsh', dsh_runtime.doc['model'], selection)
    settings = {'model': dsh_runtime.doc['model'], 'spec': {'selection': selection, 'pins': pins}, 'runner': runner}
    client = SimpleNamespace(path=tmp_path / 'context.json')
    for index, session_id in enumerate((None, 'fixture-session')):
        run = tmp_path / ('run-' + str(index))
        run.mkdir()
        plan = fresh_harness.plan(client, ROOT, 'dsh', settings, run, tmp_path, '', session_id, child=True)
        assert plan['env']['DSH_PERMISSION_MODE'] == DEFAULT
        rows = harness_child.read(Path(plan['config_dir']) / 'native.patch.json')
        assert any(item['id'] == 'auto-review' for row in rows for item in row.get('insert', []))
        if session_id:
            assert plan['argv'][-2:] == ['--resume', session_id]
    with pytest.raises(fresh_harness.B1Error, match='FRESH_HARNESS_CONFIGURE_REQUIRED'):
        fresh_harness.selection(ROOT, 'dsh', dsh_runtime.doc['model'], dict(selection, dsh_approval_mode=True))


def test_fresh_dsh_plan_uses_the_machine_default(tmp_path, monkeypatch, dsh_runtime):
    monkeypatch.syspath_prepend(str(ROOT / 'packages/agentstack_mail/src'))
    from agentstack_mail import fresh_harness, fresh_proxy

    async def owner(_):
        return {'agent_name': 'FixtureChild'}

    monkeypatch.setattr(fresh_proxy, 'verified_owner', owner)
    monkeypatch.setenv('AGENTSTACK_CLAUDE_JSON', str(tmp_path / 'no-settings.json'))
    monkeypatch.setenv('AGENTSTACK_DSH_APPROVAL_MODE', 'danger-full-access')
    selection = dict(manifest_file=str(dsh_runtime.manifest.resolve()), backend_id='strata')
    runner, _, pins = fresh_harness.selection(ROOT, 'dsh', dsh_runtime.doc['model'], selection)
    settings = {'model': dsh_runtime.doc['model'], 'spec': {'selection': selection, 'pins': pins}, 'runner': runner}
    client = SimpleNamespace(path=tmp_path / 'context.json')
    run = tmp_path / 'run'
    run.mkdir()
    plan = fresh_harness.plan(client, ROOT, 'dsh', settings, run, tmp_path, '', None, child=True)
    assert plan['env']['DSH_PERMISSION_MODE'] == 'danger-full-access'
    assert harness_child.read(run / 'managed/input.json')['fresh_child'] is True
    resumed = tmp_path / 'resumed'
    resumed.mkdir()
    legacy = fresh_harness.plan(client, ROOT, 'dsh', settings, resumed, tmp_path, '', 'fixture-session', child=True)
    assert legacy['env']['DSH_PERMISSION_MODE'] == 'workspace-write'


def test_fresh_spawn_rejects_missing_reviewer_before_registration(tmp_path, monkeypatch, dsh_runtime):
    monkeypatch.syspath_prepend(str(ROOT / 'packages/agentstack_mail/src'))
    from dashboard import fresh_backend

    async def roster():
        return {'agents': []}

    async def prepare(*args, **kwargs):
        pytest.fail('invalid reviewer configuration reached registration')

    monkeypatch.setattr(fresh_backend, 'prepare', prepare)
    monkeypatch.setenv('AGENTSTACK_MANAGED_SPAWN_CONFIG', str(dsh_runtime.manifest))
    backend = object.__new__(fresh_backend.Backend)
    backend.client = SimpleNamespace()
    backend.root = ROOT
    backend.roster = roster
    model = dsh_runtime.doc['model']
    spec = server.SpawnLaunchSpec('strata', 'dsh', model, 'unused')
    payload = dict(standalone=True, name='FixtureChild', task='Fixture', dir=str(tmp_path),
                   provider='strata', model=model, harness='dsh', dsh_approval_mode='auto-review')
    dsh_runtime.reviewer.unlink()
    with pytest.raises(fresh_backend.B1Error, match='FRESH_HARNESS_CONFIGURE_REQUIRED'):
        asyncio.run(backend.spawn(payload, spec, [tmp_path]))


def test_approval_control_preserves_the_dashboard_theme_inventory():
    result = subprocess.run([sys.executable, str(ROOT / 'scripts/dashboard_theme_manifest.py'), '--check'],
                            cwd=ROOT, text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr
