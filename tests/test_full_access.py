"""Only an explicit standalone New agent request can select Full access."""
import json
import os
import sys
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from dashboard import server
from hooks import child_resume
from test_claude_resume_mail import NAME, SID, resume
from test_codex_resume_flags import policy_env
from test_codex_session_binding import binding_env
from dashboard.mobile_spawn import MobileSpawn, SpawnError
from test_dsh_approval_mode import dsh_catalog, dsh_runtime
from test_gemini_interactive import agy, managed
from test_mobile_spawn import CATALOG, payload
from test_spawn_child_harness import fixture as shell_fixture
from test_spawn_dry_run import preview_env, spawn_http
from test_switch_provider import closed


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
    assert '--full-access' in result['argv']
    if harness == 'dsh':
        assert result['argv'][result['argv'].index('--dsh-approval-mode') + 1] == 'danger-full-access'
        body['dsh_approval_mode'] = 'workspace-write'
    else:
        assert result['launcher_env']['AGENTSTACK_HERMES_PERMISSION'] == 'danger-full-access'
        body['hermes_permission'] = 'workspace-write'
    assert spawn_http(body)[0] == 400


def test_mobile_fast_requires_an_offer():
    calls = []
    provider = dict(CATALOG['providers'][0], model_speeds={'fixture-model': ['fast', 'standard']},
                    model_speed_defaults={'fixture-model': 'standard'})
    store = MobileSpawn(lambda: dict(CATALOG, providers=[provider]),
                        lambda opts: calls.append(opts) or {'ok': True, 'child_name': 'FixtureAgent'}, lambda _: {})
    catalog = store.catalog('fixture', configurable=True)
    assert catalog['models'][0]['fast_default'] == 'standard'
    store.launch('fixture', dict(payload(catalog), speed='fast', access_mode='full'))
    assert calls[0]['speed'] == 'fast' and calls[0]['access_mode'] == 'full'
    provider.pop('model_speeds')
    catalog = store.catalog('fixture', configurable=True)
    with pytest.raises(SpawnError):
        store.launch('fixture', dict(payload(catalog), speed='fast', receipt='e' * 32))
    assert len(calls) == 1


def test_mobile_access_only_for_live_runtime():
    from dashboard.mobile_projection import project_agent
    row = dict(name='FixtureAgent', running=True, access_mode='full')
    assert project_agent(row)['access_mode'] == 'full'
    for change in (dict(running=False), dict(retired=True), dict(resume_mode='conversation_only')):
        assert 'access_mode' not in project_agent({**row, **change})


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
    result, keys, notes = _watch(tmp_path, [TRUST])
    assert 'STATUS=3 VERIFIED=false' in result.stdout and not keys
    assert 'question=folder_trust' in notes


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


@pytest.mark.parametrize("reply", ["decline", "accept"])
def test_full_access_claude_keeps_task_in_argv_until_cli_exits(tmp_path, reply):
    source = (Path(__file__).parents[1] / "hooks/spawn_child.sh").read_text()
    function = source[source.index("claude_child_launch_command() {"):].split("\n}", 1)[0] + "\n}"
    task = tmp_path / "task"
    task.write_text("Keep this exact request\nincluding the second line.")
    cli = tmp_path / "fixture-cli"
    cli.write_text("""#!/bin/bash
[[ $* == *--dangerously-skip-permissions* ]] || exit 2
echo Waiting
read -r reply
[[ $reply == accept ]] || exit 1
printf '%s' "${!#}" > started
""")
    cli.chmod(0o700)
    (tmp_path / "cleanup-child-agent.sh").write_text("echo cleaned\n")
    env = dict(HOME=str(tmp_path), PATH=os.environ["PATH"], CHILD_SHELL="/bin/bash",
               CLAUDE_CHILD_BIN=str(cli), CLAUDE_CHILD_ARGV_PROMPT="true",
               CLAUDE_CHILD_PROMPT_FILE=str(task), AGENTSTACK_HOOKS_DIR=str(tmp_path),
               STANDALONE="true", FULL_ACCESS="true")
    command = subprocess.check_output(["bash", "-c", function + "\nclaude_child_launch_command"],
                                      env=env, text=True)
    with subprocess.Popen(["bash", "-c", command], cwd=tmp_path, env=env,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as child:
        assert child.stdout.readline() == "Waiting\n"
        assert not task.exists() and not (tmp_path / "started").exists()
        assert child.communicate(reply + "\n", timeout=5)[0] == "cleaned\n"
    if reply == "accept":
        assert (tmp_path / "started").read_text() == "Keep this exact request\nincluding the second line."
    else:
        assert not (tmp_path / "started").exists()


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
def test_antigravity_requires_standalone_for_bypass(managed, monkeypatch):
    _, cwd, state = managed
    plan = state['gemini_launch']
    monkeypatch.setenv('AGENTSTACK_GEMINI_STANDALONE_SANDBOX', 'on')
    argv = agy.command(plan, cwd, prompt='Fixture', full_access=True)
    assert '--dangerously-skip-permissions' in argv and '--sandbox' not in argv
    assert '--settings' in argv
    assert '--sandbox' in agy.command(plan, cwd, conversation='fixture')
    assert '--dangerously-skip-permissions' in agy.command(plan, cwd, conversation='fixture', full_access=True)
    with pytest.raises(ValueError):
        agy.command(dict(plan, standalone=False), cwd, conversation='fixture', full_access=True)


GENERATION = 'a' * 32


def mark_full(state):
    state.update(standalone=True, full_access=dict(generation=GENERATION, **{
        k: state[k] for k in ('agent_id', 'agent_name', 'program', 'project_key')}))


@pytest.mark.parametrize('program', ['claude-code', 'codex-cli', 'antigravity', 'dsh', 'hermes'])
def test_full_access_is_scoped_to_one_launch_and_conversation(tmp_path, program):
    state = dict(agent_id=7, agent_name='FixtureAgent', program=program, project_key='fixture',
                 launch_origin='child', codex_standalone=True, harness_backend='strata')
    mark_full(state)
    directory = tmp_path / 'child-agents'
    native = None
    proof = directory / f'full-access-{GENERATION}.sid'
    if program in ('dsh', 'hermes'):
        directory = directory / 'FixtureAgent.harness' / GENERATION
        proof = directory / 'full-access.sid'
        native = dict(state_dir=str(directory), backend_id='strata', resume_session_id=SID,
                      dsh_approval_mode='danger-full-access', hermes_permission='danger-full-access')

    def allowed(sid=SID, **changes):
        return child_resume.full_access_bound(tmp_path, {**state, **changes}, sid, native=native)

    assert not allowed()
    child_resume._atomic_bytes(proof, SID.encode())
    assert allowed()
    assert not allowed('other-session')
    assert not allowed(permission_adoption=SID)
    assert not allowed(resume_mode='conversation_only')
    for changes in (dict(parent_agent='FixtureParent'), dict(standalone=False), dict(agent_id=8),
                    dict(program='other'), dict(project_key='another'), dict(full_access=None),
                    dict(full_access=dict(state['full_access'], generation='b' * 32))):
        assert not allowed(**changes)
    proof.chmod(0o644)
    assert not allowed()


@pytest.mark.parametrize('managed', [True], indirect=True)
@pytest.mark.parametrize('change', [dict(permission_adoption=SID), dict(resume_mode='conversation_only')])
@pytest.mark.usefixtures('isolated_native_mcp_sources')
def test_restricted_resume_omits_cli_bypass(managed, tmp_path, monkeypatch, change):
    from test_native_child_resume import prepared_native, native
    runtime, cwd, state = managed
    mark_full(state)
    state.update(change)
    child_resume._atomic_bytes(runtime / 'child-agents' / f'full-access-{GENERATION}.sid', SID.encode())
    argv = agy.command(state['gemini_launch'], cwd, conversation=SID,
                       full_access=child_resume.full_access_bound(runtime, state, SID))
    assert '--dangerously-skip-permissions' not in argv

    runtime, _, folder, _ = prepared_native(tmp_path / 'native', monkeypatch, 'hermes')
    path = runtime / 'child-agents/FirstAgent.json'
    state = child_resume._load_state(path)
    mark_full(state)
    state.update(change)
    child_resume._atomic_json(path, state)
    source = native.read(folder / 'input.json')
    child_resume._atomic_json(folder / 'input.json', dict(source, hermes_permission='danger-full-access'))
    child_resume._atomic_bytes(folder / 'full-access.sid', b'owned-session')
    native.prepare_resume(runtime, 'FirstAgent')
    assert '--yolo' not in native.resume_command(runtime, 'FirstAgent')


@pytest.mark.parametrize('verified', [True, False])
def test_claude_reboot_after_initial_self_receipt(resume, monkeypatch, tmp_path, verified):
    from test_child_resume_after_reboot import _active_child, _boot
    runtime, registration, launches, _ = resume
    path = _active_child(runtime, registration)
    state = child_resume._load_state(path)
    mark_full(state)
    child_resume._atomic_json(path, state)
    os.utime(path, (1, 1))
    writer = Path(__file__).parents[1] / 'hooks/record-session-index.py'
    env = dict(os.environ, AGENT_NAME=NAME, AGENTSTACK_RUNTIME_DIR=str(runtime),
               AGENTSTACK_ACCESS_GENERATION=GENERATION, AGENTSTACK_REGISTERING_AGENT=NAME,
               AGENTSTACK_REGISTERING_SOURCE='env')
    for sid in (SID, 'other-session'):
        event = dict(session_id=sid, tool_input=dict(project_key=str(tmp_path)),
                     tool_response=dict(id=registration['agent_id'], name=NAME))
        subprocess.run([sys.executable, str(writer)], input=json.dumps(event), env=env, text=True, check=True)
    assert (path.parent / f'full-access-{GENERATION}.sid').read_text() == SID
    assert child_resume.recover_after_reboot(runtime, is_live=lambda _: False, retention_days=30, boot=_boot())
    monkeypatch.setattr(server, '_claude_history_binding', lambda _: dict(
        history_binding='bound' if verified else 'unbound', history_session_id=SID,
        transcript_path=str(tmp_path / f'{SID}.jsonl')))
    assert server.do_resume(NAME)['ok']
    assert ('--dangerously-skip-permissions' in launches[0][-1]) is verified
    assert '--strict-mcp-config' in launches[0][-1]


def test_codex_startup_receipt(binding_env, monkeypatch):
    import test_codex_session_binding as fixture
    directory = binding_env['runtime'] / 'child-agents'
    directory.mkdir(parents=True)
    monkeypatch.setenv('AGENT_NAME', fixture.AGENT)
    monkeypatch.setenv('AGENTSTACK_ACCESS_GENERATION', GENERATION)
    assert fixture._record(binding_env, *fixture._prepare_child(binding_env)) == 'bound'
    assert (directory / f'full-access-{GENERATION}.sid').read_text() == fixture.SESSION_ID


@pytest.mark.parametrize('verified', [True, False])
def test_codex_managed_resume(policy_env, monkeypatch, verified):
    import test_codex_resume_flags as fixture
    root, project = policy_env
    runtime = root / 'runtime'
    home, _, _ = fixture._seed_child_identity(runtime, project, state_updates=dict(codex_standalone=True))
    path = home.parent / f'{fixture.AGENT}.json'
    state = child_resume._load_state(path)
    mark_full(state)
    child_resume._atomic_json(path, state)
    child_resume._atomic_bytes(home.parent / f'full-access-{GENERATION}.sid', fixture.SESSION_ID.encode())
    monkeypatch.setattr(server, '_codex_history_binding', lambda _: dict(
        history_binding='bound' if verified else 'unconfirmed', history_session_id=fixture.SESSION_ID,
        transcript_path=str(root / 'rollout-session.jsonl')))
    result, launches = fixture._invoke_resume_entry(monkeypatch, root, project, runtime)
    assert result['ok'], result
    assert ('--sandbox danger-full-access --ask-for-approval never' in launches[0][-1]) is verified


@pytest.mark.usefixtures('isolated_native_mcp_sources')
@pytest.mark.parametrize('harness,mode', [('hermes', 'danger-full-access'), ('dsh', 'danger-full-access'),
                                          ('dsh', 'auto-review'), ('dsh', 'workspace-write')])
def test_native_restart_and_live_card(tmp_path, monkeypatch, harness, mode):
    from test_native_child_resume import prepared_native, native
    runtime, _, folder, _ = prepared_native(tmp_path, monkeypatch, harness)
    path = runtime / 'child-agents/FirstAgent.json'
    state = child_resume._load_state(path)
    mark_full(state)
    child_resume._atomic_json(path, state)
    source = native.read(folder / 'input.json')
    key = 'hermes_permission' if harness == 'hermes' else 'dsh_approval_mode'
    source[key] = mode
    child_resume._atomic_json(folder / 'input.json', source)
    child_resume._atomic_bytes(folder / 'full-access.sid', b'owned-session')
    native.prepare_resume(runtime, 'FirstAgent')
    command = native.resume_command(runtime, 'FirstAgent')
    assert ('--yolo' in command) == (harness == 'hermes')
    assert native.read(folder / 'input.json')[key] == mode
    monkeypatch.setattr(server, 'RUNTIME_DIR', str(runtime))
    monkeypatch.setattr(server, '_child_resume_module', lambda: child_resume)
    row = dict(name='FirstAgent', program=harness, running=True, history_binding='bound',
               history_session_id='owned-session', transcript_path=str(tmp_path / 'fixture.jsonl'))
    card = server._agent_card_fields(row, {}, {}, state, ())
    assert (card.get('access_mode') == 'full') == (mode == 'danger-full-access')
    for change in (dict(running=False), dict(history_binding='unbound'), dict(resume_mode='conversation_only')):
        assert 'access_mode' not in server._agent_card_fields({**row, **change}, {}, {}, state, ())


def test_antigravity_pins_only_the_first_top_level_status(tmp_path, monkeypatch):
    import test_gemini_interactive as fixture
    runtime, home, workspace, _ = fixture._agy_status_fixture(tmp_path, monkeypatch)
    (runtime / 'child-agents').mkdir(exist_ok=True)
    monkeypatch.setenv('AGENTSTACK_ACCESS_GENERATION', GENERATION)
    for sid in (fixture.SID, SID):
        transcript = home / '.gemini/antigravity-cli/brain' / sid / '.system_generated/logs/transcript.jsonl'
        transcript.parent.mkdir(parents=True)
        transcript.write_text('{}\n')
        agy.status(runtime, fixture.NAME, dict(agent_state='idle', conversation_id=sid,
                                               transcript_path=str(transcript), cwd=str(workspace)))
    assert (runtime / 'child-agents' / f'full-access-{GENERATION}.sid').read_text() == fixture.SID


def test_provider_switch_does_not_copy_access(closed):
    from test_switch_provider import NAME as agent
    closed.state.pop('parent_agent')
    closed.state.update(agent_name=agent, project_key='/p', program=closed.program, launch_origin='child')
    mark_full(closed.state)
    child_resume._atomic_json(closed.runtime / 'child-agents' / f'{agent}.json', closed.state)
    target = 'claude' if closed.program == 'codex-cli' else 'codex'
    result = closed.switch(target)
    assert result['ok'], result
    launch, = closed.spawned
    assert launch['standalone'] and not {'access_mode', 'full_access'} & launch.keys()


@pytest.mark.parametrize('managed', [True], indirect=True)
def test_antigravity_live_card_requires_bound_status(managed, monkeypatch):
    import test_gemini_interactive as fixture
    runtime, cwd, state = managed
    mark_full(state)
    directory = runtime / 'child-agents'
    child_resume._atomic_json(directory / f'{fixture.NAME}.json', state)
    child_resume._atomic_bytes(directory / f'full-access-{GENERATION}.sid', fixture.SID.encode())
    monkeypatch.setattr(server, 'RUNTIME_DIR', str(runtime))
    monkeypatch.setattr(server, '_child_resume_module', lambda: child_resume)
    monkeypatch.setattr(server, '_gemini_interactive_module', lambda _: vars(agy))
    row = dict(name=fixture.NAME, program='antigravity', running=True,
               history_binding='bound', history_session_id=fixture.SID)
    card = server._agent_card_fields(row, {}, {}, fixture.REGISTRATION, ())
    assert card.get('access_mode') == 'full', card
    row['history_session_id'] = SID
    assert 'access_mode' not in server._agent_card_fields(row, {}, {}, fixture.REGISTRATION, ())
