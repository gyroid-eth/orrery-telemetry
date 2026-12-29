"""Codex edit reservations against isolated homes and a fake Mail endpoint."""
from __future__ import annotations

import json
import os
from pathlib import Path
import runpy
import shlex
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

ROOT = Path(__file__).resolve().parents[1]
ADAPTER = ROOT / 'hooks/check-codex-file-reservation.py'
RUNNER = ROOT / 'integrations/codex_app/plugin/scripts/run-reservation-guard.sh'
SHELL_RUNNER = RUNNER.with_name('run-shell-reservation-guard.sh')


@pytest.fixture
def sandbox(tmp_path):
    home, project, runtime = (tmp_path / name for name in ('home', 'project', 'runtime'))
    for directory in (home, project, runtime):
        directory.mkdir()
    env = {'HOME': str(home), 'PATH': os.environ['PATH'], 'LANG': 'C.UTF-8',
           'CODEX_HOME': str(home / '.codex'), 'AGENTSTACK_HOME': str(ROOT),
           'PYTHONDONTWRITEBYTECODE': '1',
           'AGENTSTACK_LABEL_PREFIX': 'org.agentstack.test.codex-reservation',
           'AGENTSTACK_RUNTIME_DIR': str(runtime), 'AGENTSTACK_PROJECT_KEY': str(project),
           'AGENTSTACK_PROTECTED_ROOTS': str(project), 'AGENT_NAME': 'EditorAlpha',
           'AGENTSTACK_MAIL_HTTP_BEARER_MODE': 'disabled', 'AGENTSTACK_PYTHON': sys.executable,
           'FILE_RESERVATION_RETRY_DELAY_SECONDS': '0'}
    return project, env


class Mail:
    def __init__(self, owned=(), foreign=(), *, rejected=False):
        self.owned, self.foreign, self.rejected = set(owned), list(foreign), rejected
        self.requests = []
        parent = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args): pass
            def do_POST(self):
                request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                parent.requests.append(request)
                assert request['method'] == 'tools/call'
                assert request['params']['name'] == 'renew_file_reservations'
                args = request['params']['arguments']
                assert 'registration_token' not in args
                count = int(any(path in parent.owned for path in args['paths']))
                result = {'structuredContent': {'renewed': count, 'conflict_check': {
                    'version': 1, 'project_key': args['project_key'], 'paths': args['paths'],
                    'conflicts': parent.foreign}}}
                if parent.rejected: result['isError'] = True
                body = json.dumps({'jsonrpc': '2.0', 'id': request['id'], 'result': result}).encode()
                self.send_response(200); self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body))); self.end_headers()
                self.wfile.write(body)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    def __enter__(self):
        self.thread.start(); return self
    def __exit__(self, *args):
        self.server.shutdown(); self.server.server_close(); self.thread.join(timeout=2)
    @property
    def url(self): return f'http://127.0.0.1:{self.server.server_port}/mcp'


def patch(*paths):
    return '*** Begin Patch\n' + ''.join(f'*** Add File: {p}\n+new\n' for p in paths) + '*** End Patch'


def run(sandbox, command, mail, *, runner=False, shell=False, changes=None, payload_changes=None):
    project, env = sandbox
    if shell:
        env = dict(env, AGENTSTACK_PROTECTION_CONTEXT='workspace-v1')
    env = dict(env, AGENTSTACK_MCP_URL=mail.url, **(changes or {}))
    payload = {'hook_event_name': 'PreToolUse', 'session_id': 'fixture-session',
               'cwd': str(project), 'tool_name': 'Bash' if shell else 'apply_patch', 'tool_use_id': 'call-1',
               'tool_input': {'command': command}}
    payload.update(payload_changes or {})
    invocation = ['/bin/bash', str(SHELL_RUNNER if shell else RUNNER)] if runner or shell else [sys.executable, str(ADAPTER)]
    return subprocess.run(invocation,
                          input=json.dumps(payload), capture_output=True, text=True,
                          env=env, cwd=project.parent, timeout=30)


def test_unreserved_patch_is_refused(sandbox):
    with Mail() as mail:
        result = run(sandbox, patch('note.md'), mail)
    assert result.returncode == 2 and 'FILE RESERVATION REQUIRED' in result.stderr
    renews = [r for r in mail.requests if r['method'] == 'tools/call']
    assert len(renews) == 2  # retain the shared guard's definitive-zero retry


def test_foreign_exclusive_reason_names_owner(sandbox):
    foreign = [{'agent': 'EditorBeta', 'path_pattern': 'docs/**'}]
    with Mail(foreign=foreign) as mail:
        result = run(sandbox, patch('docs/note.md'), mail)
    assert result.returncode == 2 and 'EditorBeta' in result.stderr


def test_own_reservation_passes_through_plugin_runner(sandbox):
    with Mail(owned=['note.md']) as mail:
        result = run(sandbox, patch('note.md'), mail, runner=True)
    assert result.returncode == 0, result.stderr
    assert mail.requests[0]['params']['arguments']['agent_name'] == 'EditorAlpha'
    assert not (sandbox[0] / 'note.md').exists()  # a hook only decides, never writes


@pytest.mark.parametrize('form', [
    'printf value > {path}', 'printf value >>{path}', 'printf value 2>|{path}',
    'printf value &>>{path}', 'exec 4<>{path}', 'printf value >&{path}',
    'printf value | tee -a -- {path} 2>&1',
    'time -p tee -- {path}',
    'if true; then tee {path}; fi',
    "sed -n -i '' -e 's/old/new/p' {path}",
    "sed -E -ni '' -e 's/old/new/p' {path}",
    "sed --in-place -e 's/old/new/p' {path}",
    "sed -i 's/old/new/p' {path}",
])
@pytest.mark.parametrize('owned', [True, False])
def test_managed_shell_checks_direct_write(sandbox, form, owned):
    path = sandbox[0] / 'draft [one].md'
    with Mail(owned=[str(path)] if owned else []) as mail:
        result = run(sandbox, form.format(path=shlex.quote(str(path))), mail, shell=True)
    assert result.returncode == (0 if owned else 2), result.stderr
    assert not path.exists()
    if not owned:
        assert 'FILE RESERVATION REQUIRED' in result.stderr and str(path) in result.stderr
    assert {checked for request in mail.requests for checked in request['params']['arguments']['paths']} == {str(path)}


def test_managed_shell_cannot_renew_around_foreign_exclusive(sandbox):
    path = sandbox[0] / 'draft.md'
    with Mail(owned=[str(path)], foreign=[{'agent': 'EditorBeta', 'path_pattern': str(path)}]) as mail:
        result = run(sandbox, f'printf value > {shlex.quote(str(path))}', mail, shell=True)
    assert result.returncode == 2 and 'EditorBeta' in result.stderr


@pytest.mark.parametrize('format_command,missing', [
    ('printf value > {first} 2> {second}', 'second.md'),
    ('printf value | tee {first} {second}', 'second.md'),
    ('sed -i.bak -e s/old/new/ {first}', 'first.md.bak'),
    ('sed -i .bak /old/p {first}', 'first.md.bak'),
])
def test_managed_shell_checks_every_destination(sandbox, format_command, missing):
    first, second = (sandbox[0] / name for name in ('first.md', 'second.md'))
    command = format_command.format(first=shlex.quote(str(first)), second=shlex.quote(str(second)))
    with Mail(owned=[str(first)]) as mail:
        result = run(sandbox, command, mail, shell=True)
    assert result.returncode == 2 and missing in result.stderr


def test_managed_in_place_sed_allows_owned_backup(sandbox):
    path = sandbox[0] / 'draft.md'
    with Mail(owned=[str(path), str(path) + '.bak']) as mail:
        result = run(sandbox, f'sed -i .bak /old/p {shlex.quote(str(path))}', mail, shell=True)
    assert result.returncode == 0, result.stderr


def test_managed_in_place_sed_refuses_ambiguous_backup(sandbox):
    path = sandbox[0] / 'draft.md'
    with Mail(owned=[str(path)]) as mail:
        result = run(sandbox, f'sed -i -e s/old/new/ {shlex.quote(str(path))}', mail, shell=True)
    assert result.returncode == 2 and 'ambiguous sed -i' in result.stderr
    assert not mail.requests


@pytest.mark.parametrize('command', [
    "rg 'a > b' draft.md 2>&1",
    "sed -ne 's/old/new/p' draft.md < input",
    "cat <<'EOF'\ntee draft.md > untouched.md\nEOF\nwc -c < draft.md",
    "cat <<-EOF\n\t> ignored.md\n\tEOF\nrg -n text draft.md",
    "command -v tee; printf '%s' 'tee' | tee >/dev/null",
    "printf '%s' a > /dev/stdout; [[ a > b ]]; (( 3 > 2 ))",
    "if [[ a > b ]]; then rg text draft.md; fi",
])
def test_managed_shell_reads_need_no_reservation(sandbox, command):
    with Mail() as mail:
        result = run(sandbox, command, mail, shell=True)
    assert result.returncode == 0, result.stderr
    assert not mail.requests


@pytest.mark.parametrize('command', [
    'printf value > draft.md',
    'printf value > "$OUTPUT"',
    'printf value > /somewhere/draft-*.md',
    'printf value > "/somewhere/\\\\$OUTPUT"',
    'printf value | tee draft.md',
])
def test_managed_shell_does_not_guess_dynamic_or_relative_path(sandbox, command):
    with Mail() as mail:
        result = run(sandbox, command, mail, shell=True, payload_changes={
            'tool_input': {'command': command, 'workdir': str(sandbox[0].parent)},
        })
    assert result.returncode == 2 and 'shell write target' in result.stderr
    assert not mail.requests


def test_managed_tee_does_not_skip_option_like_operand(sandbox):
    path = sandbox[0] / 'draft.md'
    with Mail(owned=[str(path)]) as mail:
        result = run(sandbox, f'tee {shlex.quote(str(path))} -a', mail, shell=True)
    assert result.returncode == 2 and 'absolute literal path' in result.stderr
    assert not mail.requests


def test_managed_shell_allows_writes_outside_protected_roots(sandbox):
    with Mail() as mail:
        result = run(sandbox, f'printf value > {shlex.quote(str(sandbox[0].parent / "outside.md"))}',
                     mail, shell=True)
    assert result.returncode == 0, result.stderr
    assert not mail.requests


def test_managed_shell_checks_symlink_target_for_redirect(sandbox):
    real = sandbox[0] / 'draft.md'
    alias = sandbox[0].parent / 'alias'
    alias.symlink_to(real)
    with Mail() as mail:
        result = run(sandbox, f'printf value > {shlex.quote(str(alias))}', mail, shell=True)
    assert result.returncode == 2 and str(real) in result.stderr


def test_managed_in_place_sed_checks_symlink_directory_entry(sandbox):
    project = sandbox[0]
    outside = project.parent / 'outside.md'
    outside.touch()
    alias = project / 'alias'
    alias.symlink_to(outside)
    with Mail() as mail:
        result = run(sandbox, f"sed -i '' -e s/old/new/ {shlex.quote(str(alias))}", mail, shell=True)
    assert result.returncode == 2 and str(alias) in result.stderr


def test_managed_shell_refuses_known_remote_write(sandbox):
    path = sandbox[0] / 'draft.md'
    with Mail(owned=[str(path)]) as mail:
        result = run(sandbox, f'printf value > {shlex.quote(str(path))}', mail, shell=True,
                     payload_changes={'tool_target_is_remote': True})
    assert result.returncode == 2 and 'remote shell write' in result.stderr
    assert not mail.requests


def test_unmanaged_shell_keeps_working(sandbox):
    with Mail() as mail:
        result = run(sandbox, 'printf value > draft.md', mail, shell=True,
                     changes={'AGENTSTACK_PROTECTION_CONTEXT': ''})
    assert result.returncode == 0 and not result.stdout
    assert not mail.requests


def test_older_core_has_actionable_shell_warning(sandbox):
    with Mail() as mail:
        result = run(sandbox, 'rg text draft.md', mail, shell=True,
                     changes={'AGENTSTACK_HOME': str(sandbox[0] / 'old-core'),
                              'AGENTSTACK_LABEL_PREFIX': 'org.agentstack.test.codex-reservation'})
    assert result.returncode == 0
    assert 'Refresh the core installation and plugin' in json.loads(result.stdout)['systemMessage']
    assert not mail.requests


def test_every_patch_file_requires_ownership(sandbox):
    with Mail(owned=['first.md']) as mail:
        result = run(sandbox, patch('first.md', 'second.md'), mail)
    assert result.returncode == 2 and 'second.md' in result.stderr


@pytest.mark.parametrize('owned', [('old.md',), ('new.md',)])
def test_move_requires_both_source_and_destination(sandbox, owned):
    command = '*** Begin Patch\n*** Update File: old.md\n*** Move to: new.md\n@@\n-old\n+new\n*** End Patch'
    with Mail(owned=owned) as mail:
        result = run(sandbox, command, mail)
    assert result.returncode == 2


@pytest.mark.parametrize('header', ['Add File', 'Update File', 'Delete File'])
def test_all_patch_operations_share_the_guard(sandbox, header):
    with Mail() as mail:
        result = run(sandbox, f'*** Begin Patch\n*** {header}: file.md\n*** End Patch', mail)
    assert result.returncode == 2 and 'file.md' in result.stderr


def test_payload_cwd_controls_relative_paths(sandbox):
    with Mail(owned=['note.md']) as mail:
        result = run(sandbox, patch('./note.md'), mail)
    assert result.returncode == 0, result.stderr
    paths = mail.requests[0]['params']['arguments']['paths']
    assert str(sandbox[0] / 'note.md') in paths


def test_outside_protected_root_is_noop(sandbox):
    with Mail() as mail:
        result = run(sandbox, patch(str(sandbox[0].parent / 'outside.md')), mail)
    assert result.returncode == 0 and mail.requests == []


def test_symlink_into_protected_root_is_checked(sandbox):
    project = sandbox[0]
    alias = project.parent / 'alias'; alias.symlink_to(project, target_is_directory=True)
    with Mail() as mail:
        result = run(sandbox, patch(str(alias / 'note.md')), mail)
    assert result.returncode == 2 and 'FILE RESERVATION REQUIRED' in result.stderr


@pytest.mark.parametrize('command', ['', 'not a patch', '*** Begin Patch\n*** Add File: \n*** End Patch'])
def test_invalid_patch_payload_fails_closed(sandbox, command):
    with Mail() as mail:
        result = run(sandbox, command, mail)
    assert result.returncode == 2 and mail.requests == []


def test_shared_mail_rejection_stays_closed(sandbox):
    with Mail(owned=['note.md'], rejected=True) as mail:
        result = run(sandbox, patch('note.md'), mail)
    assert result.returncode == 2 and 'rejected' in result.stderr.lower()


def test_missing_core_guard_is_visible_and_blocks(sandbox):
    with Mail() as mail:
        result = run(sandbox, patch('note.md'), mail, runner=True,
                     changes={'AGENTSTACK_HOME': str(sandbox[0] / 'missing-core'),
                              'AGENTSTACK_LABEL_PREFIX': 'org.agentstack.test.codex-reservation'})
    assert result.returncode == 2 and 'unavailable' in result.stderr.lower()


def test_own_lease_cannot_hide_foreign_exclusive(sandbox):
    foreign = [{'agent': 'EditorBeta', 'path_pattern': 'note.md'}]
    with Mail(owned=['note.md'], foreign=foreign) as mail:
        result = run(sandbox, patch('note.md'), mail)
    assert result.returncode == 2 and 'EditorBeta' in result.stderr


@pytest.mark.parametrize('row', [{'agent': 'EditorBeta'}, 'bad-row',
    dict(agent='EditorBeta', path_pattern='note.md', exclusive=True, released_ts=False,
         expires_ts='2999-01-01T00:00:00+00:00')])
def test_invalid_conflict_response_fails_closed(sandbox, row):
    with Mail(owned=['note.md'], foreign=[row]) as mail:
        result = run(sandbox, patch('note.md'), mail)
    assert result.returncode == 2 and 'conflict check rejected' in result.stderr


@pytest.mark.parametrize('policy,expected', [('block', 2), ('warn-open', 0)])
def test_shared_unmanaged_policy_is_preserved(sandbox, policy, expected):
    with Mail() as mail:
        result = run(sandbox, patch('note.md'), mail,
                     changes={'AGENT_NAME': '', 'AGENTSTACK_UNMANAGED_SESSION_POLICY': policy})
    assert result.returncode == expected, result.stderr
    assert mail.requests == []
    if expected == 0:
        assert 'without a file reservation' in json.loads(result.stdout)['systemMessage']


@pytest.mark.parametrize('policy,expected', [('block', 2), ('warn-open', 0)])
def test_identified_reservation_outage_follows_policy(sandbox, policy, expected):
    with Mail() as mail:
        url = mail.url
    class ClosedMail:
        pass
    closed = ClosedMail(); closed.url = url
    result = run(sandbox, patch('note.md'), closed,
                 changes={'AGENTSTACK_MAIL_OUTAGE_POLICY': policy})
    assert result.returncode == expected, result.stderr
    if expected == 0:
        assert 'systemMessage' in json.loads(result.stdout)


@pytest.mark.parametrize('lifecycle_only', [False, True])
@pytest.mark.parametrize('state,phrase,lifecycle,expected', [
    ('untrusted', 'needs_review', 'untrusted', 'sessionStart (untrusted)'),
    ('missing', 'missing', 'trusted', 'All 1 discovered ORRERY Codex hooks are trusted'),
    ('trusted', 'enabled and its current hook definition is trusted', 'trusted',
     'All 2 discovered ORRERY Codex hooks are trusted'),
    ('trusted', 'enabled and its current hook definition is trusted', 'modified', 'sessionStart (modified)'),
    ('unknown', 'unknown', 'unknown', 'Codex lifecycle hook approval is unknown'),
])
def test_diagnostic_reports_guard_without_approving_it(sandbox, tmp_path, state, phrase, lifecycle, expected,
                                                    lifecycle_only):
    project, env = sandbox
    binary, log = tmp_path / 'codex-fixture', tmp_path / 'rpc.jsonl'
    binary.write_text('#!' + sys.executable + '\n' + '''import json,sys
from pathlib import Path
for line in sys.stdin:
    request=json.loads(line)
    with Path(LOG).open('a') as stream: stream.write(json.dumps(request)+'\\n')
    if 'id' not in request: continue
    result={}
    if request['method']=='hooks/list':
        hook={'key':'fixture','pluginId':'agentstack-codex-app@agentstack-local',
              'eventName':'preToolUse','matcher':'^apply_patch$','enabled':True,
              'trustStatus':STATE,'source':'plugin','isManaged':False,
              'sourcePath':SOURCE,'handlerType':'command',
              'command':'"$PLUGIN_ROOT/scripts/run-reservation-guard.sh"','async':False}
        lifecycle=dict(pluginId=hook['pluginId'],eventName='sessionStart',source='plugin',
                       enabled=LIFECYCLE=='trusted',trustStatus=LIFECYCLE)
        unrelated=dict(lifecycle,pluginId='other@local',eventName='stop',trustStatus='modified')
        hooks=[lifecycle,unrelated] if STATE=='missing' else [hook,lifecycle,unrelated]
        result={'data':[{'cwd':CWD,'hooks':hooks,'errors':['probe failed'] if STATE=='unknown' else []}]}
    print(json.dumps({'id':request['id'],'result':result}),flush=True)
'''.replace('LOG', repr(str(log))).replace('STATE', repr(state))
       .replace('LIFECYCLE', repr(lifecycle))
       .replace('SOURCE', repr(str(tmp_path / 'plugin/hooks/hooks.json'))).replace('CWD', repr(str(project))))
    binary.chmod(0o755)
    args = [sys.executable, str(ROOT / 'scripts/codex-reservation-status.py'),
            '--codex-binary', str(binary), '--codex-home', env['CODEX_HOME'], '--cwd', str(project)]
    args += ['--lifecycle-only'] if lifecycle_only else ['--plugin-id', 'agentstack-codex-app@agentstack-local']
    result = subprocess.run(args, env=env, capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert expected in result.stdout
    assert 'stop (modified)' not in result.stdout
    if lifecycle_only:
        assert 'reservation guard' not in result.stdout
    else:
        assert phrase in result.stdout
        shell_state = 'unknown' if state == 'unknown' else 'missing'
        assert f'Codex managed shell reservation guard is {shell_state}' in result.stdout
        if state != 'trusted':
            assert 'warn:' in result.stdout and '/hooks' in result.stdout and 'unguarded' in result.stdout
    calls = [json.loads(line)['method'] for line in log.read_text().splitlines()]
    assert calls == ['initialize', 'initialized', 'hooks/list']


def test_fixture_replaces_inherited_service_and_home_context(sandbox, monkeypatch, tmp_path):
    # Even an ambient context pointing at another reachable service must not be used.
    with Mail() as ambient, Mail(owned=['note.md']) as isolated:
        monkeypatch.setenv('HOME', str(tmp_path / 'unrelated-home'))
        monkeypatch.setenv('AGENTSTACK_RUNTIME_DIR', str(tmp_path / 'unrelated-runtime'))
        monkeypatch.setenv('AGENTSTACK_MCP_URL', ambient.url)
        result = run(sandbox, patch('note.md'), isolated)
    assert result.returncode == 0, result.stderr
    assert ambient.requests == [] and isolated.requests
    assert not (tmp_path / 'unrelated-home').exists()
    assert not (tmp_path / 'unrelated-runtime').exists()


def test_symlinked_protected_root_cannot_skip_guard(sandbox):
    project = sandbox[0]
    alias = project.parent / 'root-alias'; alias.symlink_to(project, target_is_directory=True)
    with Mail() as mail:
        result = run(sandbox, patch('note.md'), mail,
                     changes={'AGENTSTACK_PROTECTED_ROOTS': str(alias)})
    assert result.returncode == 2 and 'FILE RESERVATION REQUIRED' in result.stderr


@pytest.mark.parametrize('elapsed', [24.46, 25], ids=['during-check', 'between-checks'])
def test_timeout_explains_shared_limit_and_reservation_retry(tmp_path, monkeypatch, capsys, elapsed):
    from io import StringIO
    from types import SimpleNamespace

    main = runpy.run_path(str(ADAPTER))['main']
    ticks = iter([0, 0, elapsed])
    timeouts = []

    def check(guard, document, cwd, timeout):
        timeouts.append(timeout)
        if len(timeouts) == 1:
            return subprocess.CompletedProcess([], 0, '', '')
        raise subprocess.TimeoutExpired(['guard'], timeout)

    monkeypatch.setitem(main.__globals__, 'time', SimpleNamespace(monotonic=lambda: next(ticks)))
    monkeypatch.setitem(main.__globals__, 'run_shared_guard', check)
    payload = {'cwd': str(tmp_path), 'tool_name': 'apply_patch',
               'tool_input': {'command': patch('first', 'second', 'third')}}
    monkeypatch.setattr(sys, 'stdin', StringIO(json.dumps(payload)))
    assert main() == 2
    assert timeouts == pytest.approx([25, 25 - elapsed] if elapsed < 25 else [25])
    out, err = capsys.readouterr()
    assert not out and 'target 2 of 3' in err
    assert '25-second limit for the whole edit' in err
    assert 'renew or reacquire' in err and 'retry' in err
    assert 'If it times out again, split the edit into fewer files.' in err


def test_check_deadline_stops_owned_descendants_that_keep_output_open(tmp_path):
    import importlib.util
    import time
    spec = importlib.util.spec_from_file_location('codex_reservation_adapter', ADAPTER)
    adapter = importlib.util.module_from_spec(spec); spec.loader.exec_module(adapter)
    guard = tmp_path / 'slow-guard.sh'
    guard.write_text('sleep 30 &\nwait\n')
    started = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        adapter.run_shared_guard(guard, {}, str(tmp_path), .1)
    assert time.monotonic() - started < 3


def test_interpreter_launch_failure_still_blocks_with_inherited_errexit(sandbox):
    with Mail() as mail:
        result = run(sandbox, patch('note.md'), mail, runner=True,
                     changes={'AGENTSTACK_PYTHON': str(sandbox[0] / 'missing-python'),
                              'SHELLOPTS': 'errexit'})
    assert result.returncode == 2 and mail.requests == []


@pytest.mark.parametrize('command,owned', [
    ('*** Begin Patch\n*** Add File: owned.md\n+one\n  *** Add File: victim.md\n+two\n*** End Patch', ['owned.md']),
    ('*** Begin Patch\n*** Add File:  note.md\n+one\n*** End Patch', ['note.md']),
])
def test_r1_native_header_and_filename_cannot_hide_unowned_target(sandbox, command, owned):
    with Mail(owned=owned) as mail:
        result = run(sandbox, command, mail)
    assert result.returncode == 2, result.stdout + result.stderr


def test_r1_update_context_that_looks_like_header_is_not_a_target(sandbox):
    command = '*** Begin Patch\n*** Update File: owned.md\n@@\n *** Add File: context.md\n-old\n+new\n*** End Patch'
    with Mail(owned=['owned.md']) as mail:
        result = run(sandbox, command, mail)
    assert result.returncode == 0, result.stderr
    renews = [r['params']['arguments']['paths'] for r in mail.requests if r['method'] == 'tools/call']
    assert len(renews) == 1 and renews[0][0] == 'owned.md'


@pytest.mark.parametrize('operation', ['delete', 'move'])
@pytest.mark.parametrize('owned', [False, True])
def test_r1_outward_symlink_source_checks_entry(sandbox, operation, owned):
    project = sandbox[0]
    outside = project.parent / 'outside.md'; outside.write_text('old\n')
    (project / 'link.md').symlink_to(outside)
    if operation == 'delete':
        command = '*** Begin Patch\n*** Delete File: link.md\n*** End Patch'
        leases = ['link.md'] if owned else []
    else:
        command = '*** Begin Patch\n*** Update File: link.md\n*** Move to: moved.md\n@@\n-old\n+new\n*** End Patch'
        leases = ['link.md', 'moved.md'] if owned else ['moved.md']
    with Mail(owned=leases) as mail:
        result = run(sandbox, command, mail)
    assert result.returncode == (0 if owned else 2), result.stderr
    checked = [r['params']['arguments']['paths'][0] for r in mail.requests if r['method'] == 'tools/call']
    assert 'link.md' in checked


@pytest.mark.parametrize('selective', [False, True])
def test_r1_inner_python_failure_cannot_become_noop(sandbox, tmp_path, selective):
    fake = tmp_path / 'bin'; fake.mkdir()
    stub = fake / 'python3'
    stub.write_text('#!' + sys.executable + '\nimport os,sys\n'
                    + ("if '-c' in sys.argv and 'file_path' in sys.argv[-1]: sys.exit(42)\n" if selective else 'sys.exit(42)\n')
                    + 'os.execv(' + repr(sys.executable) + ', [' + repr(sys.executable) + '] + sys.argv[1:])\n')
    stub.chmod(0o755)
    with Mail() as mail:
        result = run(sandbox, patch('note.md'), mail,
                     changes={'AGENTSTACK_PYTHON': sys.executable,
                              'PATH': str(fake) + ':' + sandbox[1]['PATH']})
    assert result.returncode == 2, result.stdout + result.stderr


def _assert_r1_changelog_recorded(root):
    assert not (root / 'changelog.d/000267-codex-reservation-guard.md').exists()
    fragment = root / 'changelog.d/000269-codex-reservation-guard.md'
    heading = '### Codex の apply_patch に予約 guard を追加'
    release_api = runpy.run_path(str(ROOT / 'scripts/changelog-release.py'))
    if fragment.is_file():
        text = release_api['validate_fragment'](fragment)
        assert text.startswith(heading + '\n')
    else:
        # The canonical release consumes fragments. The note must survive in
        # an actual released section, rather than require its source forever.
        text = (root / 'CHANGELOG.md').read_text(encoding='utf-8')
        releases = release_api['validate_changelog'](text)
        assert releases
        assert any(level == 3 and title == heading[4:] and offset > releases[0][1]
                   for level, title, offset in release_api['markdown_headings'](text))


def test_r1_changelog_uses_pr_number():
    _assert_r1_changelog_recorded(ROOT)


def test_r1_changelog_accepts_canonical_release_consumption(tmp_path):
    fragments = tmp_path / 'changelog.d'
    fragments.mkdir()
    fragment = fragments / '000269-codex-reservation-guard.md'
    fragment.write_text('### Codex の apply_patch に予約 guard を追加\n\n予約を検査します。\n', encoding='utf-8')
    (tmp_path / 'CHANGELOG.md').write_text('# Changelog\n\n## 2026.10.06\n\n### Previous change\n\nEarlier.\n', encoding='utf-8')
    _assert_r1_changelog_recorded(tmp_path)
    release_api = runpy.run_path(str(ROOT / 'scripts/changelog-release.py'))
    assert release_api['release'](tmp_path, '2026.10.22') == 1
    assert not fragment.exists()
    _assert_r1_changelog_recorded(tmp_path)


def test_r1_changelog_missing_note_or_wrong_number_still_fails(tmp_path):
    fragments = tmp_path / 'changelog.d'
    fragments.mkdir()
    (tmp_path / 'CHANGELOG.md').write_text('# Changelog\n\n## 2026.10.22\n\n### Other change\n\nOther.\n', encoding='utf-8')
    with pytest.raises(AssertionError):
        _assert_r1_changelog_recorded(tmp_path)
    changelog = tmp_path / 'CHANGELOG.md'
    changelog.write_text(changelog.read_text(encoding='utf-8') +
                         '\n```markdown\n### Codex の apply_patch に予約 guard を追加\n```\n', encoding='utf-8')
    with pytest.raises(AssertionError):
        _assert_r1_changelog_recorded(tmp_path)
    (fragments / '000269-codex-reservation-guard.md').write_text(
        '### Codex の apply_patch に予約 guard を追加\n\n記録。\n', encoding='utf-8')
    _assert_r1_changelog_recorded(tmp_path)
    (fragments / '000267-codex-reservation-guard.md').write_text('wrong PR', encoding='utf-8')
    with pytest.raises(AssertionError):
        _assert_r1_changelog_recorded(tmp_path)


@pytest.mark.parametrize('status', [1, 3, 42])
def test_r1_shared_interpreter_failure_is_not_a_missing_path(sandbox, tmp_path, status):
    stub = tmp_path / 'broken-python'
    stub.write_text('#!/bin/sh\nexit ' + str(status) + '\n')
    stub.chmod(0o755)
    project, environment = sandbox
    result = subprocess.run(['/bin/bash', str(ROOT / 'hooks/check-file-reservation.sh')],
        input=json.dumps({'tool_input': {'file_path': str(project / 'note.md')}}),
        text=True, capture_output=True, cwd=project,
        env=dict(environment, AGENTSTACK_PYTHON=str(stub)), timeout=10)
    assert result.returncode == 2 and 'CONTEXT INVALID' in result.stderr


def test_r1_configured_python_handles_owned_patch_with_broken_path_decoder(sandbox, tmp_path):
    directory = tmp_path / 'bin'; directory.mkdir()
    stub = directory / 'python3'
    stub.write_text('#!' + sys.executable + '\nimport os,sys\n'
                    + "if '-c' in sys.argv and 'file_path' in sys.argv[-1]: sys.exit(42)\n"
                    + 'os.execv(' + repr(sys.executable) + ', [' + repr(sys.executable) + '] + sys.argv[1:])\n')
    stub.chmod(0o755)
    with Mail(owned=['note.md']) as mail:
        result = run(sandbox, patch('note.md'), mail,
                     changes={'PATH': str(directory) + ':' + sandbox[1]['PATH']})
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize('command,owned', [
    ('*** Begin Patch\n*** Add File: owned.md\n+one\n  *** Add File: victim.md\n+two\n*** End Patch', ['owned.md', 'victim.md']),
    ('*** Begin Patch\n*** Add File:  note.md\n+one\n*** End Patch', [' note.md']),
])
def test_r1_native_path_forms_pass_with_the_actual_reservations(sandbox, command, owned):
    with Mail(owned=owned) as mail:
        result = run(sandbox, command, mail)
    assert result.returncode == 0, result.stderr


# ACTIVE filtering and every pattern vector previously tested through fake
# resource rows now run against the real Mail HTTP server in
# test_reservation_conflict_http.py. The hook only validates its certificate.


@pytest.mark.parametrize('command', [
    """printf '%s' "$(printf '%s' '>')" """,
    """printf '%s' "$(printf '%s' "$(printf '%s' ">|<")")" """,
    r"""printf '%s' "$(printf '%s' \>)" """,
    "cat <<'EOF'\n$(printf '%s' '>' > /fixture/note.md)\nEOF\n",
    'cat <<E"O"F\n$(printf "%s" ">" > /fixture/note.md)\nEOF\n',
    'cat <<EOF\n\\$(printf "%s" ">" > /fixture/note.md)\nEOF\n',
    'cat <<EOF\nLiteral > /fixture/note.md\nEOF\n',
])
def test_shell_nested_quotes_and_literal_heredocs_do_not_require_reservations(sandbox, command):
    with Mail() as mail:
        result = run(sandbox, command, mail, shell=True)
    assert result.returncode == 0, result.stderr
    assert mail.requests == []


@pytest.mark.parametrize('form', [
    """printf '%s' "$(printf '%s' '>' > {path})" """,
    'cat <<EOF\n$(printf "%s" ">" > {path})\nEOF\n',
    """cat <<-EOF\n\t'$(printf '%s' '>' | tee {path})'\n\tEOF\n""",
    'cat <<EOF\n$\\\n(printf "%s" ">" > {path})\nEOF\n',
    'printf "%s" "$\\\n(printf value > {path})"',
    'cat <<EOF\n$(printf "%s" "$(printf x > {path})")\nEOF\n',
])
def test_shell_checks_targets_in_expanded_heredocs_and_nested_commands(sandbox, form):
    path = sandbox[0] / 'draft.md'
    command = form.format(path=shlex.quote(str(path)))
    with Mail() as mail:
        result = run(sandbox, command, mail, shell=True)
    assert result.returncode == 2 and 'FILE RESERVATION REQUIRED' in result.stderr, result.stderr
    assert {p for req in mail.requests for p in req['params']['arguments']['paths']} == {str(path)}
    assert not path.exists()


@pytest.mark.parametrize('owned_key', ['relative', 'absolute', None])
@pytest.mark.parametrize('shell', [False, True])
def test_legacy_project_root_matches_filesystem_case_alias(sandbox, owned_key, shell):
    project, _ = sandbox
    alias = project.with_name(project.name.upper())
    if not alias.exists() or not project.samefile(alias):
        pytest.skip('test volume distinguishes directory spelling')
    (project / 'nested').mkdir()
    target = alias / 'nested' / 'draft.md'
    command = f'printf value > {shlex.quote(str(target))}' if shell else patch(str(target))
    expected = {'relative': 'nested/draft.md', 'absolute': str(project / 'nested/draft.md')}
    with Mail(owned=[expected[owned_key]] if owned_key else []) as mail:
        result = run(sandbox, command, mail, payload_changes={'tool_name': 'Bash'} if shell else None)
    assert result.returncode == (0 if owned_key else 2), result.stderr
    assert {p for req in mail.requests for p in req['params']['arguments']['paths']} == set(expected.values())
    assert not target.exists()


@pytest.mark.parametrize('command', [
    """printf '%s' "$(case key in key) printf "%s > %s" left right ;; esac)" """,
    """printf '%s' "$(case key in (other|key) case value in value)
         printf "%s > %s" left right ; esac ;; esac)" """,
    """printf '%s' "$(case key in other) printf '%s' nope ;;&
         key) printf "%s > %s" left right ;; esac)" """,
    """cat <<EOF
$(case key in key) printf "%s > %s" left right ;; esac)
EOF
""",
])
def test_case_patterns_inside_substitutions_keep_their_own_parentheses(sandbox, command):
    with Mail() as mail:
        result = run(sandbox, command, mail, shell=True)
    assert result.returncode == 0, result.stderr
    assert mail.requests == []


@pytest.mark.parametrize('prefix', ['time', 'time -p', 'time --', '! time -p --', 'time -p !'])
def test_time_prefixed_case_substitution_keeps_quoted_text_literal(sandbox, prefix):
    command = f"""printf '%s' "$({prefix} case key in key) printf "%s > %s" left right ;; esac)" """
    with Mail() as mail:
        result = run(sandbox, command, mail, shell=True)
    assert result.returncode == 0, result.stderr
    assert mail.requests == []


@pytest.mark.parametrize('owned', [False, True])
@pytest.mark.parametrize('prefix', ['', '! time -p -- '])
def test_case_body_inside_substitution_is_still_checked(sandbox, owned, prefix):
    target = sandbox[0] / 'draft.md'
    command = f"""printf '%s' "$({prefix}case x in x) case y in y)
        printf "%s > %s" left right > {shlex.quote(str(target))} ;; esac ;; esac)" """
    with Mail(owned=[str(target)] if owned else []) as mail:
        result = run(sandbox, command, mail, shell=True)
    assert result.returncode == (0 if owned else 2), result.stderr
    assert {p for req in mail.requests for p in req['params']['arguments']['paths']} == {str(target)}
    assert not target.exists()


@pytest.mark.parametrize('existing_file', [False, True])
@pytest.mark.parametrize('owns_absolute', [False, True])
def test_project_keys_use_existing_directory_and_file_spelling(sandbox, existing_file, owns_absolute):
    project, _ = sandbox
    directory = project / 'Notes' / 'Deep'
    directory.mkdir(parents=True)
    alias = project / 'nOTES' / 'dEEP'
    if not alias.exists() or not alias.samefile(directory):
        pytest.skip('test volume distinguishes directory spelling')
    if existing_file:
        physical = directory / 'Draft.MD'
        physical.write_text('fixture')
        target = alias / 'dRAFT.md'
    else:
        physical = directory / 'NewFolder' / 'Draft.MD'
        target = alias / 'NewFolder' / 'Draft.MD'
    relative = str(physical.relative_to(project))
    key = str(physical) if owns_absolute else relative
    with Mail(owned=[key]) as mail:
        result = run(sandbox, patch(str(target)), mail)
    assert result.returncode == 0, result.stderr
    assert {p for req in mail.requests for p in req['params']['arguments']['paths']} == {relative, str(physical)}
    assert physical.exists() == existing_file
