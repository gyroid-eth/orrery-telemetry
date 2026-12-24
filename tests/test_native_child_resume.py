"""Native resume reads only the exact child's callback and retained identity."""
import http.client
import json
import os
from contextlib import closing
from pathlib import Path
import shlex
import subprocess
import sys

import pytest

from hooks import child_resume as resume
from dashboard import server
from hooks import harness_child as native
from _dashboard_http_fixture import dashboard_http_fixture, install_offline_quotas
from test_mobile_relay import serving


pytestmark = pytest.mark.usefixtures('isolated_native_mcp_sources')


def child(tmp_path, name, harness='dsh', native_id='session-one'):
    runtime = tmp_path / 'runtime'
    directory = runtime / 'child-agents' / (name + '.harness') / ('a' * 32)
    state = dict(schema_version=1, launch_origin='child', provider=harness,
                 agent_name=name, agent_id=73 if name == 'FirstAgent' else 74,
                 project_key='/fixture/project', program=harness,
                 registration_token='fixture-token-' + name,
                 harness=harness, harness_backend='strata', harness_state_dir=str(directory),
                 retired_at='2026-10-19T00:00:00Z', resume_expires_at='2099-01-01T00:00:00Z')
    document = dict(agent_name=name, program=harness, backend_id='strata',
                    model='fixture-model', project_key=state['project_key'],
                    cwd=str(tmp_path), state_dir=str(directory), runtime_dir=str(runtime))
    event = dict(harness=harness, native_session_id=native_id,
                 created_at='2026-10-19T00:00:00Z', agent_name=name)
    for path, value in [(directory / 'native-session.json', event),
                        (directory / 'input.json', document),
                        (runtime / 'child-agents' / (name + '.json'), state)]:
        resume._atomic_json(path, value)
    resume._atomic_bytes(runtime / ('agent_token_' + name), state['registration_token'].encode())
    return runtime, state, document, event


@pytest.mark.parametrize('harness', ['dsh', 'hermes'])
def test_running_native_card_without_screen_is_off(tmp_path, monkeypatch, harness):
    name = 'FirstAgent'
    runtime, state, document, event = child(tmp_path, name, harness)
    document.update(tools={'base': 'default', 'tools': {'browser_mode': 'off'}},
                    mcp_selection={'servers': {}, 'inherit': True})
    resume._atomic_json(Path(state['harness_state_dir']) / 'input.json', document)
    monkeypatch.setattr(server, 'RUNTIME_DIR', str(runtime))
    monkeypatch.setattr(server, '_child_resume_module', lambda: resume)
    row = dict(name=name, program=harness, running=True, history_binding='bound',
               history_session_id=event['native_session_id'], transcript_path=str(tmp_path / 'fixture.jsonl'))
    card = server._agent_card_fields(row, {}, {}, state, ())
    assert card['computer_use'] == 'off'
    assert card['computer_use_source'] == 'launch'


@pytest.mark.parametrize('harness', ['dsh', 'hermes'])
def test_two_children_resume_only_their_own_id(tmp_path, harness):
    runtime, first, _, _ = child(tmp_path, 'FirstAgent', harness, 'first-native-id')
    _, second, _, _ = child(tmp_path, 'SecondAgent', harness, 'second-native-id')
    for state, expected in [(first, 'first-native-id'), (second, 'second-native-id')]:
        retained = resume.inspect_retained(runtime, state['agent_name'],
            agent_id=state['agent_id'], project_key=state['project_key'], program=harness)
        assert resume.native_resume_input(runtime, retained)['resume_session_id'] == expected


@pytest.mark.parametrize('mismatch', ['directory', 'event_name', 'event_harness',
                                      'input_backend', 'input_name', 'input_project', 'unsafe_id'])
def test_foreign_or_invalid_native_binding_is_rejected(tmp_path, mismatch):
    runtime, state, document, event = child(tmp_path, 'FirstAgent')
    _, other, _, _ = child(tmp_path, 'SecondAgent')
    directory = resume.Path(state['harness_state_dir'])
    if mismatch == 'directory':
        state['harness_state_dir'] = other['harness_state_dir']
    elif mismatch == 'event_name':
        event['agent_name'] = 'SecondAgent'
    elif mismatch == 'event_harness':
        event['harness'] = 'hermes'
    elif mismatch == 'input_backend':
        document['backend_id'] = 'deepseek'
    elif mismatch == 'input_name':
        document['agent_name'] = 'SecondAgent'
    elif mismatch == 'input_project':
        document['project_key'] = '/fixture/foreign-project'
    else:
        event['native_session_id'] = '../latest'
    resume._atomic_json(directory / 'native-session.json', event)
    resume._atomic_json(directory / 'input.json', document)
    with pytest.raises(resume.ResumeStateError) as caught:
        resume.native_resume_input(runtime, state)
    assert caught.value.code == 'identity_mismatch'


def test_missing_callback_does_not_fall_back_to_latest(tmp_path):
    runtime, state, _, _ = child(tmp_path, 'FirstAgent')
    directory = resume.Path(state['harness_state_dir'])
    (directory / 'native-session.json').unlink()
    (directory / 'last-used.json').write_text(json.dumps({'session_id': 'foreign-latest'}))
    with pytest.raises(resume.ResumeStateError) as caught:
        resume.native_resume_input(runtime, state)
    assert caught.value.code == 'no_history'


def test_expired_native_identity_cannot_be_reactivated(tmp_path):
    runtime, state, _, _ = child(tmp_path, 'FirstAgent', 'hermes')
    state['resume_expires_at'] = '2026-01-01T00:00:00Z'
    resume._atomic_json(runtime / 'child-agents/FirstAgent.json', state)
    with pytest.raises(resume.ResumeStateError) as caught:
        resume.inspect_retained(runtime, 'FirstAgent', agent_id=73,
                                project_key=state['project_key'], program='hermes')
    assert caught.value.code == 'retention_expired'


@pytest.mark.parametrize('harness', ['dsh', 'hermes'])
@pytest.mark.parametrize('launch_ok,parent', [(True, None), (True, 'FixtureParent'),
                                              (True, 'FixtureParent@peer-b'), (False, None)])
def test_native_dashboard_dispatch_and_failed_startup_rollback(tmp_path, monkeypatch, harness, launch_ok, parent):
    runtime, state, _, _ = child(tmp_path, 'FirstAgent', harness, 'owned-session')
    if parent:
        resume._atomic_json(runtime / 'child-agents/FirstAgent.json', dict(state, parent_agent=parent))
    registration = {key: state[key] for key in ('agent_name', 'agent_id', 'project_key', 'program')}
    monkeypatch.setattr(server, 'RUNTIME_DIR', str(runtime))
    monkeypatch.setattr(server, '_child_resume_module', lambda: resume)
    monkeypatch.setattr(server, '_agent_program', lambda _: harness)
    monkeypatch.setattr(server, '_resume_registration', lambda *a: registration)
    monkeypatch.setattr(server, '_native_resume_launcher_ready', lambda: True)
    def prepare_resume(root, name, *, child_sandbox):
        assert (root, name, child_sandbox) == (runtime, 'FirstAgent', 'on')
    monkeypatch.setattr(server, '_child_sandbox_mode', lambda: 'on')
    monkeypatch.setattr(server._standard_catalog_module().thin_launcher(), 'prepare_resume', prepare_resume)
    monkeypatch.setattr(server, '_register_claude_resume', lambda *a, **k: True)
    mail, launches = [], []
    monkeypatch.setattr(server, '_set_claude_mail_retired', lambda *a, **k: mail.append(k['retired']))
    def launch(argv, **kwargs):
        launches.append((argv, kwargs))
        return {'ok': launch_ok, 'adapter': 'detached'}
    monkeypatch.setattr(server, '_launch_claude_resume_tmux', launch)
    assert server._resume_capability('FirstAgent', harness, category='retired', open_terminal=False) == 'ready'
    answer = server.do_resume('FirstAgent', open_terminal=False, replace_husk=True)
    assert answer['ok'] is launch_ok
    argv, options = launches[0]
    assert argv[-1].endswith('--resume-native FirstAgent')
    assert [s for s in argv if s.startswith('PARENT_AGENT=')] == ([f'PARENT_AGENT={parent}'] if parent else [])
    assert options['replace_husk'] is True and options['open_terminal'] is False
    assert mail == ([False] if launch_ok else [False, True])
    current = resume._load_state(runtime / 'child-agents/FirstAgent.json')
    assert ('resume_in_progress_at' in current) is launch_ok


@pytest.mark.parametrize('harness', ['dsh', 'hermes'])
@pytest.mark.parametrize('ego', [False, True], ids=['no-ego', 'ego'])
def test_dashboard_only_native_resume_with_legacy_hooks(tmp_path, monkeypatch, harness, ego):
    runtime, state, document, _ = child(tmp_path, 'FirstAgent', harness)
    if ego:
        document['tools'] = {'base': 'default', 'tools': {'browser_mode': 'ego', 'browser_profile': 'Profile 5'}}
        resume._atomic_json(Path(document['state_dir']) / 'input.json', document)

    dashboard = tmp_path / 'install' / 'dashboard'
    hooks = dashboard.parent / 'hooks'
    dashboard.mkdir(parents=True)
    hooks.mkdir()
    (hooks / 'harness_child.py').write_text('''
def prepare_resume(runtime_dir, name, project_key=None):
    assert project_key is None
    (runtime_dir / 'prepared').write_text(name)
''')
    launcher = hooks / 'spawn_child.sh'
    launcher.write_text('''#!/bin/bash
NATIVE_RESUME_CONTRACT=1
[[ "$1" == --resume-native && "$2" == FirstAgent ]] || exit 6
[[ -z "${AGENTSTACK_EGO_SHIM_DIR+x}${WSL_INTEROP+x}" ]] || exit 7
if command -v ego-browser; then exit 8; fi
printf 'native resumed\\n'
''')
    shim = tmp_path / 'inherited shim'
    shim.mkdir()
    (shim / 'ego-browser').write_text('#!/bin/sh\nexit 9\n')
    (shim / 'ego-browser').chmod(0o700)
    alias = tmp_path / 'alias'
    alias.symlink_to(shim, target_is_directory=True)
    path = os.pathsep.join((str(shim), f'{shim}/.', f'{shim}//', str(shim), str(alias), os.defpath))
    env = {'PATH': path, 'HOME': str(tmp_path), 'AGENTSTACK_EGO_SHIM_DIR': str(shim),
           'WSL_INTEROP': '/run/WSL/fixture'}
    mail = []
    launched = []

    def launch(argv, **_):
        result = subprocess.run(['/bin/bash', '-c', argv[-1]], env=env, capture_output=True, text=True, timeout=5)
        launched.append(result)
        return {'ok': result.returncode == 0, 'adapter': 'detached'}

    monkeypatch.setattr(server._standard_catalog_module(), '__file__', str(dashboard / 'managed_catalog.py'))
    monkeypatch.setattr(server, 'HOOKS_DIR', str(hooks))
    monkeypatch.setattr(server, 'SPAWN_SCRIPT', str(launcher))
    monkeypatch.setattr(server, 'RUNTIME_DIR', str(runtime))
    monkeypatch.setattr(server, '_child_resume_module', lambda: resume)
    monkeypatch.setattr(server, '_child_tools_module', lambda: object())
    monkeypatch.setattr(server, '_is_wsl', lambda: True)
    monkeypatch.setattr(server, '_agent_program', lambda _: harness)
    monkeypatch.setattr(server, '_resume_registration', lambda *a: state)
    monkeypatch.setattr(server, '_has_session', lambda _: False)
    monkeypatch.setattr(server, '_register_claude_resume', lambda *a: mail.append('authenticate') or True)
    monkeypatch.setattr(server, '_set_claude_mail_retired', lambda *a, **k: mail.append(k['retired']))
    monkeypatch.setattr(server, '_launch_claude_resume_tmux', launch)

    install_offline_quotas(server, monkeypatch=monkeypatch)
    with serving(dashboard_http_fixture(server)) as port:
        with closing(http.client.HTTPConnection('127.0.0.1', port, timeout=5)) as connection:
            connection.request('POST', '/api/jump', json.dumps({'session': 'FirstAgent', 'open': False}),
                               {'Content-Type': 'application/json'})
            response = connection.getresponse()
            status, answer = response.status, json.load(response)

    if ego:
        assert status == 400 and not answer['ok']
        assert 'Update the installed hooks' in answer['error']
        assert not mail and not launched and not (runtime / 'prepared').exists()
        assert resume._load_state(runtime / 'child-agents/FirstAgent.json') == state
    else:
        assert status == 200 and answer['action'] == 'resumed', answer
        assert mail == ['authenticate', False]
        assert (runtime / 'prepared').read_text() == 'FirstAgent'
        assert launched[0].stdout == 'native resumed\n'


def test_native_missing_id_is_unavailable_before_mail_or_tmux(tmp_path, monkeypatch):
    runtime, state, _, _ = child(tmp_path, 'FirstAgent')
    (resume.Path(state['harness_state_dir']) / 'native-session.json').unlink()
    monkeypatch.setattr(server, 'RUNTIME_DIR', str(runtime))
    monkeypatch.setattr(server, '_child_resume_module', lambda: resume)
    monkeypatch.setattr(server, '_resume_registration', lambda *a: state)
    monkeypatch.setattr(server, '_register_claude_resume', lambda *a: pytest.fail('Mail called'))
    monkeypatch.setattr(server, '_launch_claude_resume_tmux', lambda *a, **k: pytest.fail('tmux called'))
    assert server._resume_capability('FirstAgent', 'dsh', category='retired', open_terminal=False) == 'no_history'
    assert server._do_resume_native('FirstAgent', 'dsh')['resume_capability'] == 'no_history'


@pytest.mark.parametrize(('harness', 'interrupt'), [('dsh', 'Escape'), ('hermes', 'C-c')])
def test_guarded_native_exit_waits_for_idle_before_submitting_exit(monkeypatch, harness, interrupt):
    from _exit_terminal import ExitTerminal

    name = 'FirstAgent'
    fixtures = Path(__file__).with_name('fixtures') / 'native_activity'
    work = (fixtures / f'{harness}-work.txt').read_text()
    if harness == 'hermes':
        work = work.replace('cli.tui.placeholder_busy', '\x1b[3mcli.tui.placeholder_busy\x1b[23m')
    row = next(i for i, line in enumerate(work.splitlines()) if '❯' in line)
    cursor = work.splitlines()[row].index('❯') + 2
    terminal = ExitTerminal(monkeypatch, server, name, editor=harness, screen=(work, row, cursor))
    monkeypatch.setattr(server, 'lookup_agent', lambda *a, **kw: {
        'category': 'agent', 'program': harness, 'attached': False})
    sessions = {name: {'session_id': '$41', 'created': 17, 'server_pid': 19}}
    result = server._do_exit(name, sessions=sessions, verified_program=harness)
    assert result['actions'] == ['interrupted', 'exit-sent'], result
    assert terminal.mutations == [
        ('send-keys', '-t', '%41', interrupt), ('paste', '/exit'), ('send-keys', '-t', '%41', 'C-m')]


def test_permission_exit_leaves_hermes_approval_for_the_operator(monkeypatch):
    from _exit_terminal import ExitTerminal

    name = 'FirstAgent'
    approval = (Path(__file__).with_name('fixtures') / 'native_activity/hermes-approval-real-footer.txt').read_text()
    row = next(i for i, line in enumerate(approval.splitlines()) if line.startswith('⚠'))
    terminal = ExitTerminal(monkeypatch, server, name, editor='hermes', screen=(approval, row, 4))
    monkeypatch.setattr(server, 'lookup_agent', lambda *a, **kw: {'category': 'agent', 'program': 'hermes'})
    sessions = {name: {'session_id': '$41', 'created': 17, 'server_pid': 19}}
    result = server._do_exit(name, sessions=sessions, verified_program='hermes')
    assert not result['ok']
    assert 'An approval or question is waiting' in result['error']
    assert not terminal.mutations


def test_hermes_permission_resume_confirms_loaded_id_in_its_new_terminal(monkeypatch):
    idle = (Path(__file__).with_name('fixtures') / 'native_activity/hermes-idle.txt').read_text()
    name, sid, identity = 'FirstAgent', 'owned-session', '$41|17|19'
    calls = []

    def history(*args, **kwargs):
        calls.append(kwargs)
        return {'history_binding': 'bound', 'history_session_id': sid}

    monkeypatch.setattr(server, '_hermes_history_binding', history)
    monkeypatch.setattr(server, '_tmux', lambda args: (
        '↻ セッションを再開しました owned-session\n' + idle if args[0] == 'capture-pane' else f'{name}|{identity}'))
    assert server._await_native_permission_resume(name, 'hermes', sid, identity, 'generation')
    assert calls == [{'session_created': 17, 'tools_generation': 'generation'}]


@pytest.mark.parametrize('harness', ['dsh', 'hermes'])
@pytest.mark.parametrize('parent', [None, 'FixtureParent'])
@pytest.mark.parametrize(('key', 'launch_ok'), [
    ('browser_mode', True), ('browser_mode', False), ('computer_use', True),
    ('approval_mode', True), ('approval_mode', False), ('ego', True),
    ('approval_mode', 'late'), ('approval_mode', 'late-restrict'), ('browser_mode', 'late'),
])
def test_permission_restart_keeps_native_conversation_and_parent(tmp_path, monkeypatch, harness, parent, key, launch_ok):
    name, session_id = 'FirstAgent', 'owned-session'
    runtime, state, document, _ = child(tmp_path, name, harness, session_id)
    directory = Path(state['harness_state_dir'])
    selection = {'base': 'default', 'tools': {'browser_mode': 'personal'}}
    expected = {'base': 'default', 'tools': {'browser_mode': 'off'}}
    if key == 'computer_use':
        monkeypatch.setattr(sys, 'platform', 'linux')
        # Preserve the synthetic browser without probing a real desktop socket.
        monkeypatch.setattr(server._child_tools_module(), '_windows_interop_environment',
                            lambda: {'WSL_INTEROP': 'fixture'})
        selection['tools']['screen'] = {'server': 'orrery-screen', 'access': 'read'}
        expected['tools'] = {'browser_mode': 'personal', 'screen_off': True}
    if parent:
        state['parent_agent'] = parent
    approval = key == 'approval_mode'
    late = isinstance(launch_ok, str)
    restrict = launch_ok == 'late-restrict'
    old, new = 'workspace-write', 'danger-full-access'
    if restrict:
        old, new = new, old
        if harness == 'dsh':
            document['dsh_approval_mode'] = old
    if approval:
        selection['tools']['browser_mode'] = 'off'
        expected = selection
    document.update(parent_agent=parent, tools=selection)
    resume._atomic_json(directory / 'input.json', document)
    state_path = runtime / 'child-agents' / (name + '.json')
    resume._atomic_json(state_path, {**state, 'retired_at': None, 'resume_expires_at': None})
    monkeypatch.setattr(server, 'RUNTIME_DIR', str(runtime))
    monkeypatch.setattr(server, '_child_resume_module', lambda: resume)
    monkeypatch.setattr(server, '_agent_program', lambda _: harness)
    monkeypatch.setattr(server, '_resume_registration', lambda *args: state)
    monkeypatch.setattr(server, '_native_resume_launcher_ready', lambda: True)
    monkeypatch.setattr(server, '_mcp_tool_parameters', lambda _: {'existing_agent_id'})
    monkeypatch.setattr(server, '_persistent_profiles', lambda: {})
    live = {'session_id': '$41', 'created': 17, 'server_pid': 19}
    monkeypatch.setattr(server, 'tmux_state', lambda: {name: live})
    monkeypatch.setattr(server, '_child_session_live', lambda *args: True)
    history = lambda *args, **kw: {'history_binding': 'bound', 'history_session_id': session_id}
    monkeypatch.setattr(server, f'_{harness}_history_binding', history)
    permission = {'history_session_id': session_id, key: 'off'}
    if key == 'ego':
        monkeypatch.setattr(sys, 'platform', 'darwin')
        monkeypatch.setattr(server, '_browser_prefs', lambda: {
            'public_profile': {'id': 'public-id'}, 'login_profiles': []})
        tools = server._child_tools_module()
        monkeypatch.setattr(tools, 'browser_profiles', lambda *, strict: [{'id': 'public-id'}])
        monkeypatch.setattr(tools, 'check_screen_relay', lambda *a, **kw: None)
        permission = dict(history_session_id=session_id, browser_mode='ego',
                          browser_auth='public', computer_use='control')
        expected['tools'] = dict(browser_mode='ego', browser_auth='public', browser_profile='public-id',
                                 screen={'server': 'orrery-screen', 'access': 'operate'})
    options = {}
    if approval:
        monkeypatch.setattr(server, '_expected_action_launch', lambda *a, **kw: True)
        permission.update(approval_mode=new, previous_approval=old)
        if not restrict:
            permission['confirmed'] = True
        options.update(open_terminal=False, expected_start='a' * 64)
    record = resume.tools_record_path(runtime, name)
    assert not server.do_jump(name, permission={**permission, 'history_session_id': 'different'},
                              check_only=True)['ok']
    checked = server.do_jump(name, permission=permission, check_only=True, **options)
    if approval and harness == 'hermes':
        assert not checked['ok'] and 'dsh' in checked['error']
        assert not record.exists()
        return
    assert checked.get('action') == 'validated', checked
    if approval:
        permission['review'] = checked['review']
        assert resume.native_approval(resume.native_resume_input(runtime, state)) == old
    assert not record.exists()
    monkeypatch.setattr(server, '_do_exit', lambda *a, **kw: {'ok': kw['verified_program'] == harness})
    assert server.do_exit(name, history_session_id=session_id)['ok']

    resume._atomic_json(state_path, state)
    monkeypatch.setattr(server, '_child_session_live', lambda *args: False)
    monkeypatch.setattr(server, '_resume_capability', lambda *args, **kw: 'ready')
    calls = []

    def resume_native(name, program, *, expected_history_session_id, **_):
        retained = resume._load_state(state_path)
        saved = resume.native_resume_input(runtime, retained)
        assert expected_history_session_id == saved['resume_session_id'] == session_id
        assert saved['parent_agent'] == retained.get('parent_agent') == parent
        assert saved['tools'] == selection
        changed = resume.native_tools_selection(runtime, retained, saved)
        assert changed == expected
        if approval:
            assert resume.native_approval(saved) == 'danger-full-access'
        calls.append(expected_history_session_id)
        return {'ok': launch_ok, 'action': 'resumed' if launch_ok else 'failed'}

    if late:
        identity = observed = '$41|17|19'
        pane = 'Starting...'
        monkeypatch.setattr(server, '_tmux', lambda args: pane if args[0] == 'capture-pane' else f'{name}|{observed}')
        monkeypatch.setattr(server._standard_catalog_module().thin_launcher(), 'prepare_resume', lambda *a, **kw: None)
        monkeypatch.setattr(server, '_register_claude_resume', lambda *a: False)
        monkeypatch.setattr(server, '_set_claude_mail_retired', lambda *a, **kw: None)

        def launch(*args, **kwargs):
            monkeypatch.setattr(server, '_child_session_live', lambda *a: True)
            return dict(ok=True, tmux_identity=identity)

        monkeypatch.setattr(server, '_launch_claude_resume_tmux', launch)
        wait = server._await_native_permission_resume
        monkeypatch.setattr(server, '_await_native_permission_resume', lambda *a, **kw: wait(*a, timeout=0.01, **kw))
    else:
        monkeypatch.setattr(server, '_do_resume_native', resume_native)
    if approval:
        options['expected_start'] = 'stopped'
    answer = server.do_jump(name, permission=permission, **(options or {'open_terminal': False}))
    if late:
        assert answer.get('resume_confirmation_pending'), answer
        journal = resume._tools_journal(state_path)
        assert json.loads(journal.read_text())['phase'] == 'ready'

        def refresh():
            row = dict(name=name, program=harness, running=True, transcript_path=str(directory / 'fixture.jsonl'), **history())
            return server._agent_card_fields(row, {}, {}, state, ())

        refresh()
        assert journal.exists()
        idle = Path(__file__).with_name('fixtures') / 'native_activity' / f'{harness}-idle.txt'
        pane = '↻ resumed owned-session\n' + idle.read_text()
        generation = resume._load_state(state_path)['tools_change_generation']
        pending = json.loads(journal.read_text())
        resume._atomic_json(journal, dict(pending, generation='0' * 32))
        refresh()
        assert journal.exists()
        resume._atomic_json(journal, pending)
        assert pending['generation'] == generation
        observed = '$42|17|19'
        refresh()
        assert journal.exists()
        observed = identity
        session_id = 'other-session'
        refresh()
        assert journal.exists()
        session_id = 'owned-session'
        card = refresh()
        assert not journal.exists()
        assert 'tools_change_generation' not in resume._load_state(state_path)
        if approval:
            assert card['approval_mode'] == new
        return
    if approval:
        saved = resume.native_resume_input(runtime, state)
        assert resume.native_approval(saved) == ('danger-full-access' if launch_ok else 'workspace-write'), answer
        assert not server.do_jump(name, permission=permission, **options)['ok']
    assert answer['ok'] is launch_ok
    assert calls == [session_id]
    assert record.exists() is launch_ok
    assert not resume._tools_journal(state_path).exists()
    if key == 'computer_use':
        row = {'name': name, 'program': harness, 'running': True, 'transcript_path': str(directory / 'fixture.jsonl'),
               **history()}
        assert server._agent_card_fields(row, {}, {}, state, ())['computer_use'] == 'off'


def test_late_antigravity_resume_requires_matching_startup_generation(tmp_path, monkeypatch):
    name, sid, identity = 'FirstAgent', 'owned-session', '$41|17|19'
    runtime, state, _, _ = child(tmp_path, name, 'antigravity', sid)
    directory = runtime / 'child-agents'
    generation = resume.begin_tools_change(runtime, name, state, resume.tools_record_path(runtime, name),
                                           {'history_session_id': sid}, None)
    resume.defer_tools_confirmation(runtime, name, generation, sid, identity)
    monkeypatch.setattr(server, 'RUNTIME_DIR', str(runtime))
    monkeypatch.setattr(server, '_child_resume_module', lambda: resume)
    monkeypatch.setattr(server, '_tmux', lambda args: f'{name}|{identity}')
    monkeypatch.setattr(server.agy_history, 'binding', lambda *a: dict(history_binding='bound', history_session_id=sid))
    startup = directory / f'{name}.agy-status.startup'
    receipt = dict(tmux=f'{name}|{identity}', conversation=sid, ready=True)
    resume._atomic_json(startup, dict(receipt, generation='other'))
    assert not server._card_child_state(directory, name, state)
    resume._atomic_json(startup, dict(receipt, generation=generation))
    assert server._card_child_state(directory, name, state) == state
    assert not resume._tools_journal(directory / f'{name}.json').exists()


def prepared_native(tmp_path, monkeypatch, harness='dsh'):
    runtime, state, document, _ = child(tmp_path, 'FirstAgent', harness, 'owned-session')
    directory = Path(state['harness_state_dir'])
    profile_key = 'DSH_HOME' if harness == 'dsh' else 'HERMES_HOME'
    profile = str(tmp_path / 'owned-profile')
    document.update(env={}, tools={'base': 'default', 'tools': {}},
                    manifest_file=str(tmp_path / 'manifest.json'))
    resume._atomic_json(directory / 'input.json', document)
    resume._atomic_json(directory / 'launch.json', {
        'argv': ['/bin/true'], 'env': {profile_key: profile}, 'cwd': str(tmp_path)})
    (directory / 'native-exit.status').write_text('0\n')
    generator = tmp_path / 'generator.py'
    generator.write_text('''import argparse,json,sys,os
def child_home(document):
    assert document['native_profile_env'] == {PROFILE_KEY:PROFILE}
if __name__ == '__main__':
    p=argparse.ArgumentParser();p.add_argument('--input');p.add_argument('--out');a=p.parse_args()
    s=json.load(open(a.input))
    plan={'argv':[sys.executable,'-c','import sys; print(sys.argv[1])',s['resume_session_id']],
          'env':{PROFILE_KEY:PROFILE},'cwd':s['cwd']}
    with open(a.out,'w') as f:json.dump(plan,f)
    os.chmod(a.out,0o600)
'''.replace('PROFILE_KEY', repr(profile_key)).replace('PROFILE', repr(profile)))
    monkeypatch.setenv('AGENTSTACK_CLAUDE_JSON', str(tmp_path / 'no-settings.json'))
    monkeypatch.setenv('AGENTSTACK_MCP_URL', 'http://127.0.0.1:9/mcp')
    monkeypatch.setattr(native, 'selection', lambda *a: {'python': sys.executable})
    monkeypatch.setattr(native, 'config_generator', lambda *a: generator)
    resume.begin_resume(runtime, 'FirstAgent', agent_id=73,
                        project_key=state['project_key'], program=harness)
    return runtime, state, directory, generator


def resume_invocation_words(command):
    launch = command.split('; native_rc=$?', 1)[0]
    # The cd guard groups the launch in Bash. Its closing tokens are not argv.
    return shlex.split(launch.removesuffix('; }'))


def test_resume_suite_ignores_unrelated_user_browser_settings(tmp_path):
    # A legitimate user configuration must not become an input to resume fixtures.
    home = tmp_path / 'user-home'
    codex = home / '.codex'
    codex.mkdir(parents=True)
    (codex / 'config.toml').write_text('[mcp_servers.chrome-devtools]\ncommand="npx"\n'
        'args=["chrome-devtools-mcp@latest"]\nenabled_tools=["list_pages"]\n')
    env = {key: value for key, value in os.environ.items()
           if not key.startswith('AGENTSTACK_') and key not in ('CODEX_HOME', 'CLAUDE_CONFIG_DIR')}
    root = Path(__file__).resolve().parents[1]
    env.update(HOME=str(home), PYTHONPATH=str(root / 'packages/agentstack_mail/src'),
               PYTHONDONTWRITEBYTECODE='1')
    result = subprocess.run([sys.executable, '-B', '-m', 'pytest', '-q', '-p', 'no:cacheprovider',
        '--tb=short', 'tests/test_native_child_resume.py::test_prepare_and_foreground_resume_keep_exact_id_and_profile'],
        cwd=root, env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize('harness', ['dsh', 'hermes'])
def test_prepare_and_foreground_resume_keep_exact_id_and_profile(tmp_path, monkeypatch, harness):
    runtime, state, directory, _ = prepared_native(tmp_path, monkeypatch, harness)
    assert native.prepare_resume(runtime, 'FirstAgent') == directory
    source = native.read(directory / 'input.json')
    assert source['mcp_base_config'] == str(directory / 'resume-mail.json')
    assert set(native.read(source['mcp_config'])['mcpServers']) == {'orrery-mail'}
    assert source['resume_session_id'] == 'owned-session'
    assert Path(source['prompt_file']).read_text() == ''
    assert not (directory / 'native-exit.status').exists()
    proxy = native.read(source['mcp_config'])['mcpServers']['orrery-mail']['env']
    assert proxy['AGENTSTACK_PROXY_PROGRAM'] == harness
    assert proxy['AGENTSTACK_PROXY_TOKEN_FILE'] == str(runtime / 'agent_token_FirstAgent')
    assert resume_invocation_words(native.resume_command(runtime, 'FirstAgent'))[-1] == 'owned-session'
    current = resume._load_state(runtime / 'child-agents/FirstAgent.json')
    assert current['retired_at'] is None and 'resume_in_progress_at' not in current
    assert current['harness_state_dir'] == str(directory)


@pytest.mark.parametrize('harness', ['dsh', 'hermes'])
def test_prepare_resume_inherits_explicit_fixture_browser(tmp_path, monkeypatch, harness):
    runtime, _, directory, _ = prepared_native(tmp_path, monkeypatch, harness)
    codex = tmp_path / 'codex'
    codex.mkdir()
    (codex / 'config.toml').write_text('[mcp_servers.chrome-devtools]\ncommand="npx"\n'
        'args=["chrome-devtools-mcp@latest","--autoConnect"]\n')
    assert native.prepare_resume(runtime, 'FirstAgent') == directory
    source = native.read(directory / 'input.json')
    assert source['resume_session_id'] == 'owned-session'
    assert source['native_profile_env'] == {
        'DSH_HOME' if harness == 'dsh' else 'HERMES_HOME': str(tmp_path / 'owned-profile')}
    assert set(native.read(source['mcp_config'])['mcpServers']) == {'orrery-mail', 'chrome-devtools'}


def test_foreground_refuses_unprepared_or_canceled_attempt(tmp_path, monkeypatch):
    runtime, state, directory, _ = prepared_native(tmp_path, monkeypatch)
    with pytest.raises(ValueError, match='native_resume_not_prepared'):
        native.resume_command(runtime, 'FirstAgent')
    native.prepare_resume(runtime, 'FirstAgent')
    resume.cancel_resume(runtime, 'FirstAgent', agent_id=73, project_key=state['project_key'])
    with pytest.raises(ValueError, match='native_resume_not_prepared'):
        native.resume_command(runtime, 'FirstAgent')


def test_changed_profile_cannot_be_adopted_on_a_second_attempt(tmp_path, monkeypatch):
    runtime, state, directory, generator = prepared_native(tmp_path, monkeypatch)
    text = generator.read_text().replace('owned-profile', 'foreign-profile')
    generator.write_text(text)
    for _ in range(2):
        with pytest.raises(ValueError, match='native_resume_profile_changed'):
            native.prepare_resume(runtime, 'FirstAgent')
    assert resume._load_state(runtime / 'child-agents/FirstAgent.json')['retired_at'] is not None


def test_generation_failure_preserves_husk_and_retained_identity(tmp_path, monkeypatch):
    runtime, state, _, _ = child(tmp_path, 'FirstAgent')
    monkeypatch.setattr(server, 'RUNTIME_DIR', str(runtime))
    monkeypatch.setattr(server, '_child_resume_module', lambda: resume)
    monkeypatch.setattr(server, '_resume_registration', lambda *a: state)
    monkeypatch.setattr(server, '_native_resume_launcher_ready', lambda: True)
    def fail(*args):
        raise ValueError('generator_unavailable')
    monkeypatch.setattr(server._standard_catalog_module().thin_launcher(), 'prepare_resume', fail)
    monkeypatch.setattr(server, '_register_claude_resume', lambda *a: pytest.fail('Mail called'))
    monkeypatch.setattr(server, '_launch_claude_resume_tmux', lambda *a, **k: pytest.fail('husk touched'))
    result = server._do_resume_native('FirstAgent', 'dsh', replace_husk=True)
    assert not result['ok']
    current = resume._load_state(runtime / 'child-agents/FirstAgent.json')
    assert current['retired_at'] == state['retired_at'] and 'resume_in_progress_at' not in current
    assert (runtime / 'agent_token_FirstAgent').read_text() == state['registration_token']


@pytest.mark.parametrize('harness', ['dsh', 'hermes'])
def test_prepared_resume_cli_in_isolated_minimal_environment(tmp_path, monkeypatch, harness):
    runtime, state, directory, _ = prepared_native(tmp_path, monkeypatch, harness)
    native.prepare_resume(runtime, 'FirstAgent')
    script = Path(native.__file__).resolve()
    result = subprocess.run([sys.executable, '-I', str(script), 'resume',
        '--runtime-dir', str(runtime), '--agent-name', 'FirstAgent',
        '--project-key', state['project_key']],
        env={'HOME': str(tmp_path), 'PATH': '/usr/bin:/bin'}, cwd='/',
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert resume_invocation_words(result.stdout)[-1] == 'owned-session'
    assert state['registration_token'] not in result.stdout + result.stderr
    current = resume._load_state(runtime / 'child-agents/FirstAgent.json')
    assert current['retired_at'] is None and 'resume_in_progress_at' not in current
    assert current['harness_state_dir'] == str(directory)


@pytest.mark.parametrize('changed_profile', [False, True, 'new_connection'])
def test_real_dsh_generator_round_trip_preserves_owned_native_session(tmp_path, monkeypatch, request, changed_profile):
    from test_dsh_thin_config import ThinTests
    from test_harness_child import staged
    fixture = ThinTests()
    fixture.setUp()
    request.addfinalizer(fixture.doCleanups)
    manifest = native.read(fixture.manifest)
    backend = 'strata-epyc' if changed_profile == 'new_connection' else 'strata'
    if backend != 'strata':
        manifest['backends'][backend] = {**manifest['backends']['strata'], 'kind': 'strata'}
        template = native.read(fixture.template)
        routes = native.read(template['backend_file'])
        routes['backends'][backend] = dict(routes['backends']['strata'])
        native.save(Path(template['backend_file']), routes)
    manifest['harnesses']['dsh']['python'] = sys.executable
    native.save(fixture.manifest, manifest)
    args = staged(tmp_path, 'dsh')
    args.manifest, args.model = str(fixture.manifest), 'a'
    args.backend = backend
    args.helper_model = 'b'
    mcp = native.read(args.mcp_config)
    mcp['mcpServers']['orrery-mail'].update(command='/fixture/proxy', args=[])
    native.save(args.mcp_config, mcp)
    monkeypatch.setenv('AGENTSTACK_CLAUDE_JSON', str(tmp_path / 'absent-settings.json'))
    monkeypatch.setenv('AGENTSTACK_MCP_URL', 'http://127.0.0.1:9/mcp')
    directory = native.prepare(args)
    first = native.read(directory / 'launch.json')
    instructions = (directory / 'instructions.md').read_bytes()
    old_copy = Path(first['env']['DSH_HOME']) / 'AGENTS.md'
    assert not old_copy.exists()
    old_copy.write_bytes(instructions)  # Profile left by an older launcher.
    runtime = Path(args.runtime_dir)
    resume.finish_registration(runtime, args.agent_name, generation=args.generation, rollback=False)
    resume._atomic_json(directory / 'native-session.json', {
        'harness': 'dsh', 'native_session_id': 'exact-owned-id',
        'created_at': '2026-10-19T00:00:00Z', 'agent_name': args.agent_name})
    assert resume.mark_retired(runtime, args.agent_name, retention_days=30)
    resume.begin_resume(runtime, args.agent_name, agent_id=7,
                        project_key=args.project_key, program='dsh')
    if changed_profile and changed_profile != 'new_connection':
        source = native.read(directory / 'input.json')
        source['native_profile_env'] = {'DSH_HOME': str(tmp_path / 'foreign-profile')}
        native.save(directory / 'input.json', source)
        original = (directory / 'dsh-config/native.patch.json').read_bytes()
        with pytest.raises(ValueError, match='native_resume_profile_changed'):
            native.prepare_resume(runtime, args.agent_name)
        assert (directory / 'dsh-config/native.patch.json').read_bytes() == original
        assert not (tmp_path / 'foreign-profile').exists()
        assert resume._load_state(runtime / 'child-agents' / (args.agent_name + '.json'))['retired_at']
        return
    assert native.prepare_resume(runtime, args.agent_name) == directory
    resumed = native.read(directory / 'launch.json')
    assert resumed['env']['DSH_HOME'] == first['env']['DSH_HOME']
    assert (directory / 'instructions.md').read_bytes() == instructions
    assert not old_copy.exists()
    assert resumed['argv'][-2:] == ['--resume', 'exact-owned-id']
    source = native.read(directory / 'input.json')
    assert source['backend_id'] == backend
    assert Path(source['prompt_file']).read_text() == ''
    blocks = native.read(directory / 'dsh-config/native.patch.json')
    guard = next(row for block in blocks for row in block.get('insert', []) if row['id'] == 'orrery-tools')
    assert guard['config']['instructions'].encode() == instructions
    proxy = next(row for block in blocks for row in block.get('insert', [])
                 if row['id'] == 'orrery-mcp-orrery-mail')
    assert proxy['config']['env']['AGENTSTACK_PROXY_PROGRAM'] == 'dsh'
    assert proxy['config']['env']['AGENTSTACK_PROXY_TOKEN_FILE'] == str(runtime / ('agent_token_' + args.agent_name))
    assert next(row for row in blocks if row.get('id') == 'tool-subagent')['config']['agentOptions']['model'] == 'b'
    command = native.resume_command(runtime, args.agent_name)
    assert resume_invocation_words(command)[-2:] == ['--resume', 'exact-owned-id']
    # The synthetic node is deliberately invalid: this test generates a plan,
    # never executes a runtime, provider plugin, credential helper or Mail RPC.


@pytest.mark.parametrize('changed_profile', [False, True, 'legacy', 'missing_home', 'missing_pin', 'missing_history', 'unknown_reason', 'new_connection', 'dynamic'])
def test_real_hermes_generator_round_trip_preserves_owned_native_session(tmp_path, monkeypatch, request, changed_profile):
    from shutil import copy2
    from unittest.mock import patch
    from test_hermes_thin_config import ThinConfig, config
    from test_harness_child import staged
    from test_managed_harness_install import CAFixture, fixture_stamp
    original_popen = subprocess.Popen
    fixture = ThinConfig()
    fixture.setUp()
    request.addfinalizer(fixture.doCleanups)
    # Synthetic CA inputs and runtime bytes must bind to the same private
    # product policy that the real static admission and generator will read.
    ca = CAFixture(None, fixture.base)
    request.addfinalizer(ca.stack.close)
    ca.source(fixture.source)
    ca.ca.apply(ca.repo, fixture.source)
    generation = Path(fixture.template_data['hermes_python']).parent.parent
    paths = ca.material(fixture.runtime, fixture.source, generation)
    stamp = fixture_stamp(fixture.source)
    fixture.template_data.update(ca_recipe=ca.ca.load(ca.repo)[2],
        ca_evidence=ca.ca.runtime_evidence(ca.repo, fixture.runtime, fixture.source,
            generation, ca.target, paths), **stamp)
    product = Path(native.__file__).resolve().parents[1]
    for relative in ('bin/lib/instruction_blocks.py', 'bin/lib/harness_instructions.md', 'codex/AGENTS.md'):
        destination = ca.repo / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        copy2(product / relative, destination)
    monkeypatch.setattr(native, 'ROOT', ca.repo)
    receipt = fixture.base / 'plain-receipt.json'
    fixture.save(receipt, {'variant': 'plain', 'thin_config_contract': 1,
        'harness': 'hermes', 'complete': True, 'details': fixture.template_data})
    fixture.save(fixture.template, {**fixture.template_data, 'generation_receipt': str(receipt)})
    manifest = {**fixture.manifest_data, 'enabled': True}
    backend = 'strata-epyc' if changed_profile == 'new_connection' else 'deepseek'
    if changed_profile == 'dynamic':
        backend = 'local-workstation'
    if backend != 'deepseek':
        manifest['backends'][backend] = {**manifest['backends']['deepseek'], 'kind': 'strata'}
        template = native.read(fixture.template)
        template['profiles'][backend] = dict(template['profiles']['strata'])
        fixture.save(fixture.template, template)
    manifest['harnesses']['hermes']['python'] = sys.executable
    fixture.save(fixture.manifest, manifest)
    args = staged(tmp_path, 'hermes')
    args.manifest, args.model, args.backend = str(fixture.manifest), 'fixture-main', backend
    args.helper_model = 'fixture-helper'
    model_checks = []
    if changed_profile == 'dynamic':
        manifest['backends'][backend] = {'kind': 'strata', 'model_source': 'server',
            'urls': ['https://one.invalid/v1', 'https://two.invalid/v1', 'https://three.invalid/v1']}
        fixture.save(fixture.manifest, manifest)
        args.model, args.helper_model, args.url_index = 'new-wire-id', 'same', 2
        args.url_key = native.native_server_models.url_key(manifest['backends'][backend]['urls'][2])
        monkeypatch.setattr(native.native_server_models, 'read_key', lambda *a: 'synthetic-key')
        def models(base, key, timeout):
            assert timeout == native.native_server_models.CHOSEN_HTTP_TIMEOUT
            model_checks.append(base)
            return [{'id': 'new-wire-id', 'available': True, 'meta': {'n_ctx': 131072}}]
        monkeypatch.setattr(native.native_server_models, 'fetch_models', models)
    mcp = native.read(args.mcp_config)
    mcp['mcpServers']['orrery-mail'].update(command='/fixture/proxy', args=[])
    native.save(args.mcp_config, mcp)
    monkeypatch.setenv('AGENTSTACK_CLAUDE_JSON', str(tmp_path / 'absent-settings.json'))
    monkeypatch.setenv('AGENTSTACK_MCP_URL', 'http://127.0.0.1:9/mcp')
    # Permit the product validation/generator subprocesses. The native Hermes
    # executable remains invalid synthetic text and is never invoked.
    with patch.object(subprocess, 'Popen', original_popen):
        directory = native.prepare(args)
        first = native.read(directory / 'launch.json')
        instructions = (directory / 'instructions.md').read_text()
        assert config.read(directory / 'overlay/config.yaml')['agent']['system_prompt'] == instructions
        memory = Path(first['env']['HERMES_HOME']) / 'memories/MEMORY.md'
        memory.parent.mkdir()
        memory.write_text('synthetic-memory-marker-distinct-from-conversation')
        (memory.parent.parent / 'state.db').write_bytes(b'synthetic history presence fixture')
        runtime = Path(args.runtime_dir)
        resume.finish_registration(runtime, args.agent_name, generation=args.generation, rollback=False)
        resume._atomic_json(directory / 'native-session.json', {
            'harness': 'hermes', 'native_session_id': 'exact-hermes-id',
            'created_at': '2026-10-19T00:00:00Z', 'agent_name': args.agent_name})
        assert resume.mark_retired(runtime, args.agent_name, retention_days=30)
        resume.begin_resume(runtime, args.agent_name, agent_id=7,
                            project_key=args.project_key, program='hermes')
        if changed_profile and changed_profile not in ('new_connection', 'dynamic'):
            source = native.read(directory / 'input.json')
            reason = 'native_resume_profile_changed'
            if changed_profile == 'legacy':
                shared = fixture.runtime / 'profiles/deepseek'
                fixture.save(shared / 'config.yaml', {'synthetic': 'unchanged'})
                source['native_profile_env'] = {'HERMES_HOME': str(shared)}
                reason = 'native_resume_legacy_profile'
            elif changed_profile == 'missing_home':
                import shutil
                shutil.rmtree(Path(first['env']['HERMES_HOME']))
                reason = 'native_resume_home_missing'
            elif changed_profile == 'missing_pin':
                source['native_profile_env'] = None
                reason = 'native_resume_profile_missing'
            elif changed_profile == 'missing_history':
                (memory.parent.parent / 'state.db').unlink()
                reason = 'native_resume_history_missing'
            elif changed_profile == 'unknown_reason':
                reason = 'native_resume_profile_changed-untrusted-private-text'
                def unknown_home(document):
                    raise ValueError(reason)
                monkeypatch.setattr(native.runpy, 'run_path', lambda _: {'child_home': unknown_home})
            else:
                source['native_profile_env'] = {'HERMES_HOME': str(tmp_path / 'foreign-profile')}
            native.save(directory / 'input.json', source)
            original = {str(p.relative_to(directory)): p.read_bytes() for p in directory.rglob('*') if p.is_file()}
            with pytest.raises(ValueError) as failure:
                native.prepare_resume(runtime, args.agent_name)
            if changed_profile == 'unknown_reason':
                assert not hasattr(failure.value, 'code')
            else:
                assert isinstance(failure.value, resume.ResumeStateError)
                assert failure.value.code == reason
            assert {str(p.relative_to(directory)): p.read_bytes() for p in directory.rglob('*') if p.is_file()} == original
            assert not (tmp_path / 'foreign-profile').exists()
            assert resume._load_state(runtime / 'child-agents' / (args.agent_name + '.json'))['retired_at']
            if changed_profile == 'legacy':
                assert native.read(shared / 'config.yaml') == {'synthetic': 'unchanged'}
            return
        assert native.prepare_resume(runtime, args.agent_name) == directory
        resumed = native.read(directory / 'launch.json')
        assert resumed['env']['HERMES_HOME'] == first['env']['HERMES_HOME']
        assert (directory / 'instructions.md').read_text() == instructions
        assert config.read(directory / 'overlay/config.yaml')['agent']['system_prompt'] == instructions
        assert memory.read_text() == 'synthetic-memory-marker-distinct-from-conversation'
        assert resumed['argv'][-2:] == ['--resume', 'exact-hermes-id']
        source = native.read(directory / 'input.json')
        assert source['backend_id'] == backend
        assert Path(source['prompt_file']).read_text() == ''
        overlay = config.read(directory / 'overlay/config.yaml')
        assert overlay['delegation']['model'] == ('new-wire-id' if changed_profile == 'dynamic' else 'fixture-helper')
        proxy = overlay['mcp_servers']['orrery-mail']['env']
        assert proxy['AGENTSTACK_PROXY_PROGRAM'] == 'hermes'
        assert proxy['AGENTSTACK_PROXY_TOKEN_FILE'] == str(runtime / ('agent_token_' + args.agent_name))
        command = native.resume_command(runtime, args.agent_name)
        if changed_profile == 'dynamic':
            assert model_checks == ['https://three.invalid/v1']
            final = native.read(directory / 'input.json')
            assert (final['backend_id'], final['url_index'], final['model']) == (backend, 2, 'new-wire-id')
        assert resume_invocation_words(command)[-2:] == ['--resume', 'exact-hermes-id']


@pytest.mark.parametrize('harness', ['dsh', 'hermes'])
@pytest.mark.parametrize('reason', [None, 'native_resume_profile_changed', 'native_resume_profile_missing',
                                  'native_resume_legacy_profile', 'native_resume_home_missing',
                                  'native_resume_history_missing'])
def test_jump_preserves_finished_native_husk_when_generation_fails(tmp_path, monkeypatch, harness, reason):
    runtime, state, _, _ = child(tmp_path, 'FirstAgent', harness)
    monkeypatch.setattr(server, 'RUNTIME_DIR', str(runtime))
    monkeypatch.setattr(server, '_agent_program', lambda _: harness)
    monkeypatch.setattr(server, '_has_session', lambda _: True)
    monkeypatch.setattr(server, 'lookup_agent', lambda _: {'category': 'finished'})
    monkeypatch.setattr(server, '_child_resume_module', lambda: resume)
    monkeypatch.setattr(server, '_resume_registration', lambda *a: state)
    monkeypatch.setattr(server, '_native_resume_launcher_ready', lambda: True)
    def fail(*args):
        if reason:
            raise resume.ResumeStateError(reason, 'Native resume HOME prerequisites are unavailable')
        raise ValueError('untrusted-private-exception-text')
    monkeypatch.setattr(server._standard_catalog_module().thin_launcher(), 'prepare_resume', fail)
    monkeypatch.setattr(server, '_tmux_run', lambda *a, **k: pytest.fail('husk changed before config generation'))
    monkeypatch.setattr(server, '_register_claude_resume', lambda *a: pytest.fail('Mail called'))
    result = server.do_jump('FirstAgent', open_terminal=False)
    assert not result['ok']
    assert result['resume_capability'] == (reason or 'config_unrestorable')
    assert 'untrusted-private-exception-text' not in json.dumps(result)
    current = resume._load_state(runtime / 'child-agents/FirstAgent.json')
    assert current['retired_at'] == state['retired_at'] and 'resume_in_progress_at' not in current
    assert (runtime / 'agent_token_FirstAgent').read_text() == state['registration_token']
