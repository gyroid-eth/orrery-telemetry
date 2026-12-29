"""Only an explicit standalone New agent request can select Full access."""
import json
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from dashboard import server
from dashboard.mobile_spawn import MobileSpawn, SpawnError
from test_dsh_approval_mode import dsh_catalog, dsh_runtime
from test_gemini_interactive import agy, managed
from test_mobile_spawn import CATALOG, payload
from test_spawn_child_harness import fixture as shell_fixture
from test_spawn_dry_run import preview_env, spawn_http


@pytest.mark.parametrize('fields', [
    {'parent': 'FixtureParent'}, {'parent': 'FixtureParent', 'standalone': False},
    {'parent_registration_id': 7}, {'standalone': False}, {'access_mode': None},
    {'access_mode': True}, {'access_mode': 'default'}, {'switch': {}},
    {'provider': 'gemini', 'parent': 'FixtureParent'},
    {'provider': 'codex', 'parent': 'FixtureParent'},
])
def test_refuse_before_launch(preview_env, spawn_http, fields):
    body = dict(standalone=True, task='Fixture', access_mode='full', dry_run=True)
    status, result = spawn_http({**body, **fields})
    assert status == 400 and result['error_code'] == 'invalid_access_mode'


@pytest.mark.parametrize('path', ['jump', 'switch'])
def test_no_access_override_on_reopen_or_switch(spawn_http, path):
    req = urllib.request.Request(spawn_http.url + '/api/' + path, data=b'{"access_mode":"full"}',
                                 headers={'Content-Type': 'application/json'})
    with pytest.raises(urllib.error.HTTPError) as exc:
        urllib.request.urlopen(req)
    assert exc.value.code == 400 and b'New agent' in exc.value.read()


@pytest.mark.parametrize('harness', ['dsh', 'hermes'])
def test_native_override(spawn_http, dsh_catalog, dsh_runtime, harness, monkeypatch):
    monkeypatch.setenv('AGENTSTACK_HERMES_PERMISSION', 'workspace-write')
    monkeypatch.setenv('AGENTSTACK_DSH_APPROVAL_MODE', 'workspace-write')
    body = dict(standalone=True, dir=str(dsh_catalog), task='Fixture', dry_run=True,
                provider='strata', model=dsh_runtime.doc['model'], harness=harness, access_mode='full')
    status, result = spawn_http(body)
    assert status == 200, result
    assert ('--full-access' in result['argv']) == (harness == 'hermes')
    if harness == 'dsh':
        assert result['argv'][result['argv'].index('--dsh-approval-mode') + 1] == 'danger-full-access'
        body['dsh_approval_mode'] = 'workspace-write'
    else:
        assert result['launcher_env']['AGENTSTACK_HERMES_PERMISSION'] == 'danger-full-access'
        body['hermes_permission'] = 'workspace-write'
    assert spawn_http(body)[0] == 400


def test_mobile_and_peer_admission():
    calls = []
    def launch(options):
        calls.append(options)
        return {'ok': True, 'child_name': 'FixtureAgent'}

    store = MobileSpawn(lambda: CATALOG, launch, lambda _: {})
    catalog = store.catalog('fixture', configurable=True)
    assert catalog['full_access']
    value = dict(payload(catalog), access_mode='full')
    with pytest.raises(SpawnError) as error:
        store.launch('fixture', value, parent='FixtureParent', parent_id=1)
    assert error.value.status == 400 and not calls
    assert store.launch('fixture', value)['consent_hint']
    assert calls[0]['access_mode'] == 'full' and calls[0]['standalone']
    with pytest.raises(SpawnError):
        store.launch('fixture', payload(catalog))
    store.launch('fixture', dict(payload(catalog), receipt='c' * 32))
    assert 'access_mode' not in calls[-1]
    old = store.catalog('fixture', configurable=False)
    assert not old['full_access']
    with pytest.raises(SpawnError) as error:
        store.launch('fixture', dict(payload(old, configurable=False), receipt='d' * 32, access_mode='full'))
    assert error.value.status == 400 and len(calls) == 2


@pytest.mark.parametrize('program', ['claude-code', 'codex-cli', 'antigravity'])
def test_one_launch_only(program):
    spec = server.SpawnLaunchSpec('fixture', program, 'fixture', 'launch')
    for options in ({'access_mode': 'full'}, {}):
        request, error = server._spawn_request(dict(standalone=True, parent=None, task='Fixture', **options))
        assert not error
        argv = server._spawn_argv(request, spec, 'FixtureAgent', 'token')
        assert ('--full-access' in argv) == bool(options)


def test_codex_full_access_never_answers_worktree_trust(tmp_path, monkeypatch):
    from test_codex_initial_prompt_argv import TRUST, _watch
    monkeypatch.setenv('FULL_ACCESS', 'true')
    result, keys, _ = _watch(tmp_path, [TRUST])
    assert 'STATUS=4' in result.stdout and not keys


def test_machine_defaults_do_not_override_launch(monkeypatch):
    monkeypatch.setenv('AGENTSTACK_CODEX_SANDBOX', 'workspace-write')
    monkeypatch.setenv('AGENTSTACK_GEMINI_STANDALONE_SANDBOX', 'on')
    assert server._ego_launch_sandboxes(standalone=True, full_access=True) == {
        'codex': 'danger-full-access', 'antigravity': 'off', 'claude-code': 'off',
        'hermes': 'local', 'dsh': 'danger-full-access'}
    script = (Path(__file__).parents[1] / 'hooks/spawn_child.sh').read_text()
    commands = [script[script.index(name + '() {'):].split('\n}', 1)[0] + '\n}'
                for name in ('codex_permission_flags', 'claude_child_launch_command')]
    commands.extend(['STANDALONE=true', 'FULL_ACCESS=true', 'codex_permission_flags',
                     'claude_child_launch_command'])
    result = subprocess.check_output(['bash', '-c', '\n'.join(commands)], text=True)
    assert result.startswith('--sandbox danger-full-access --ask-for-approval never\n')
    assert '--dangerously-skip-permissions' in result and '--strict-mcp-config' in result
    assert '--sandbox workspace-write' in server._codex_child_launch_flags(standalone=True)


def test_hermes_full_launch_keeps_proxy_and_saves_only_terminal_policy(tmp_path):
    env, work, token = shell_fixture(tmp_path, harness='hermes')
    env.update(AGENTSTACK_HERMES_PERMISSION='danger-full-access', AGENTSTACK_CHILD_SANDBOX='on')
    script = Path(__file__).parents[1] / 'hooks/spawn_child.sh'
    result = subprocess.run(['/bin/bash', str(script), '--pre-registered', 'HarnessChild',
                             '--child-token-file', str(token), '--harness', 'hermes', '--backend', 'strata',
                             '--model', 'fixture-model', '--standalone', '--full-access', '', str(work)],
                            env=env, capture_output=True, text=True, timeout=25)
    assert result.returncode == 0, result.stderr
    state = json.loads((Path(env['AGENTSTACK_RUNTIME_DIR']) / 'child-agents/HarnessChild.json').read_text())
    directory = Path(state['harness_state_dir'])
    source = json.loads((directory / 'input.json').read_text())
    assert source['hermes_permission'] == 'danger-full-access' and not source['child_sandbox']
    assert 'orrery-mail' in json.loads(Path(source['mcp_config']).read_text())['mcpServers']
    assert '--yolo' in Path(env['FAKE_TMUX_LOG']).read_text()
    assert '--yolo' not in json.loads((directory / 'launch.json').read_text())['argv']


@pytest.mark.parametrize('managed', [True], indirect=True)
def test_antigravity_does_not_save_bypass(managed, monkeypatch):
    _, cwd, state = managed
    plan = state['gemini_launch']
    monkeypatch.setenv('AGENTSTACK_GEMINI_STANDALONE_SANDBOX', 'on')
    argv = agy.command(plan, cwd, prompt='Fixture', full_access=True)
    assert '--dangerously-skip-permissions' in argv and '--sandbox' not in argv
    assert '--settings' in argv
    assert '--sandbox' in agy.command(plan, cwd, conversation='fixture')
    with pytest.raises(ValueError):
        agy.command(plan, cwd, conversation='fixture', full_access=True)
