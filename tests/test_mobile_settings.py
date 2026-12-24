"""Phone access from Settings: the settings file, the launchd job, and the
default that phone access reads conversation history and previews.

launchd and Tailscale are fakes on a temporary HOME; nothing here touches the
real launchd domain, the live reader port or a real Tailscale.
"""
from __future__ import annotations

import ast
import contextlib
import datetime as dt
import errno
import json
import os
from pathlib import Path
import plistlib
import shlex
import socket
import stat
import subprocess
import sys
import threading

import pytest

from dashboard import mobile_relay as relay
from dashboard import mobile_settings as ms
from scripts.lib import mobile_relay_restart as refresh

REPO = Path(__file__).resolve().parents[1]
OWNER = 'owner@example.test'
ORIGIN = 'https://computer.example.ts.net:9443'

FAKE_LAUNCHCTL = r'''#!/usr/bin/env python3
import json, os, sys
state = os.environ['FAKE_LAUNCHD_STATE']
log = os.environ['FAKE_LAUNCHD_LOG']
with open(log, 'a') as f:
    f.write(json.dumps(sys.argv[1:]) + '\n')
loaded = os.path.exists(state)
cmd = sys.argv[1]
if cmd == 'print':
    if loaded:
        print('    path = ' + open(state).read())
        print('    state = ' + os.environ.get('FAKE_LAUNCHD_JOB_STATUS', 'running'))
    sys.exit(0 if loaded else 113)
if cmd == 'kickstart':
    assert loaded and sys.argv[2] == '-k'
    sys.exit(5 if os.environ.get('FAKE_LAUNCHD_FAIL_RESTART') else 0)
if cmd == 'bootstrap':
    if os.environ.get('FAKE_LAUNCHD_FAIL_BOOTSTRAP'):
        if os.environ['FAKE_LAUNCHD_FAIL_BOOTSTRAP'] == 'loaded':
            open(state, 'w').write(sys.argv[3])
        sys.exit(5)
    if loaded:
        sys.exit(37)
    open(state, 'w').write(sys.argv[3])
    sys.exit(0)
if cmd == 'bootout':
    if os.environ.get('FAKE_LAUNCHD_STUCK'):
        sys.exit(0)
    if loaded:
        os.unlink(state)
    sys.exit(0 if loaded else 3)
sys.exit(0)
'''

FAKE_TAILSCALE = r'''#!/usr/bin/env python3
import json, os, sys
data = json.load(open(os.environ['FAKE_TAILSCALE_DATA']))
if sys.argv[1:] == ['status', '--json']:
    print(json.dumps(data['status']))
elif sys.argv[1:] == ['serve', 'status', '--json']:
    print(json.dumps(data['serve']))
else:
    sys.exit(9)
'''


def write_exec(path: Path, text: str) -> Path:
    path.write_text(text)
    path.chmod(0o755)
    return path


def free_port() -> int:
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


@contextlib.contextmanager
def holding(port):
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind(('127.0.0.1', port))
    s.listen(8)
    stop = threading.Event()

    def accept():
        s.settimeout(0.1)
        while not stop.is_set():
            try:
                c, _ = s.accept()
                c.close()
            except OSError:
                pass
    t = threading.Thread(target=accept, daemon=True)
    t.start()
    try:
        yield
    finally:
        stop.set()
        t.join()
        s.close()


SERVE_OK = lambda port: {
    'TCP': {'9443': {'HTTPS': True}},
    'Web': {'computer.example.ts.net:9443': {'Handlers': {'/': {'Proxy': f'http://127.0.0.1:{port}'}}}},
}
STATUS = {'BackendState': 'Running',
          'Self': {'DNSName': 'computer.example.ts.net.', 'UserID': 42},
          'User': {'42': {'LoginName': OWNER}}}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(ms.mobile_systemd, 'uses_systemd', lambda: False)
    home = tmp_path / 'home'
    (home / '.agentstack').mkdir(parents=True)
    tools = tmp_path / 'tools'
    tools.mkdir()
    state = tmp_path / 'launchd-state'
    log = tmp_path / 'launchd.log'
    log.write_text('')
    data = tmp_path / 'tailscale.json'
    port = free_port()
    data.write_text(json.dumps({'status': STATUS, 'serve': SERVE_OK(port)}))
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('AGENTSTACK_HOME', str(home / '.agentstack'))
    monkeypatch.setenv('AGENTSTACK_LAUNCHCTL', str(write_exec(tools / 'launchctl', FAKE_LAUNCHCTL)))
    monkeypatch.setenv('AGENTSTACK_TAILSCALE', str(write_exec(tools / 'tailscale', FAKE_TAILSCALE)))
    monkeypatch.setenv('FAKE_LAUNCHD_STATE', str(state))
    monkeypatch.setenv('FAKE_LAUNCHD_LOG', str(log))
    monkeypatch.setenv('FAKE_TAILSCALE_DATA', str(data))
    monkeypatch.setattr(ms, 'START_WAIT', 0.0)
    ms.save({**ms.DEFAULTS, 'listen_port': port})

    class Env:
        pass
    e = Env()
    e.home, e.state, e.port, e.data, e.tools = home, state, port, data, tools
    e.log = log
    e.calls = lambda: [json.loads(line)[0] for line in log.read_text().splitlines()]
    return e


def turn_on(**extra):
    return ms.apply({'access': True, 'owner_login': OWNER, 'public_origin': ORIGIN, **extra})


# --- the default: phone access reads history and previews -------------------

BASE = ['--owner-login', OWNER, '--public-origin', ORIGIN]


def config_from(argv, monkeypatch):
    seen = {}
    monkeypatch.setattr(relay, 'serve', lambda config, **options: seen.setdefault('config', config) and 0)
    assert relay.main(argv) == 0
    return seen['config']


def test_reviewed_reader_has_history_on_without_a_separate_flag(monkeypatch):
    config = config_from(['--enable', '--phone-policy-reviewed', *BASE], monkeypatch)
    assert config.history_enabled is True and config.input_enabled is False


def test_disable_history_keeps_history_and_previews_off(monkeypatch):
    config = config_from(['--enable', '--phone-policy-reviewed', '--disable-history', *BASE], monkeypatch)
    assert config.history_enabled is False
    with pytest.raises(SystemExit):
        relay.main(['--enable', '--phone-policy-reviewed', '--enable-history', '--disable-history', *BASE])


def test_reader_without_policy_review_still_starts_and_says_why_history_is_off(monkeypatch, capsys):
    config = config_from(['--enable', *BASE], monkeypatch)
    assert config.history_enabled is False
    server = relay.make_server(config, store=object(), test_port=0)
    try:
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        import http.client
        con = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
        con.request('GET', '/view/history', headers={
            'Host': 'computer.example.ts.net:9443', 'Tailscale-User-Login': OWNER})
        body = json.loads(con.getresponse().read())
        con.close()
    finally:
        server.shutdown()
        server.server_close()
    assert body['enabled'] is False and body['reason'] == 'policy_not_reviewed'
    assert relay.main(['--check', *BASE]) == 0
    assert 'off until --phone-policy-reviewed' in capsys.readouterr().out


def test_hand_started_reader_says_at_start_that_history_is_now_on(monkeypatch, capsys):
    # Before this change, --phone-policy-reviewed without --enable-history
    # kept history off; a restart after updating turns it on, and says so.
    config_from(['--enable', '--phone-policy-reviewed', *BASE], monkeypatch)
    out = capsys.readouterr().out
    assert 'history and file/image previews are on' in out and '--disable-history to keep' in out
    for flags in (['--enable-history'], ['--disable-history']):
        config_from(['--enable', '--phone-policy-reviewed', *flags, *BASE], monkeypatch)
        assert '--disable-history to keep' not in capsys.readouterr().out


def test_check_reports_history_on(capsys):
    assert relay.main(['--check', '--phone-policy-reviewed', *BASE]) == 0
    assert 'conversation history and previews are on' in capsys.readouterr().out


# --- relay --config ------------------------------------------------------------

def test_config_file_starts_the_reader_with_both_switches(env, monkeypatch):
    ms.save({**ms.load(), 'access': True, 'owner_login': OWNER, 'public_origin': ORIGIN,
             'policy_reviewed_at': '2026-11-05T01:02:03Z'})
    config = config_from(['--config', str(ms.settings_path())], monkeypatch)
    assert (config.owner_login, config.public_origin, config.listen_port) == (OWNER, ORIGIN, env.port)
    assert config.history_enabled is True and config.input_enabled is True and config.phone_policy_reviewed is True


def test_config_file_without_review_reads_but_neither_shows_history_nor_sends(env, monkeypatch):
    ms.save({**ms.load(), 'access': True, 'owner_login': OWNER, 'public_origin': ORIGIN})
    config = config_from(['--config', str(ms.settings_path())], monkeypatch)
    assert config.history_enabled is False and config.input_enabled is False


def test_custom_settings_file_keeps_session_controls_outside_the_managed_policy(env, monkeypatch, tmp_path):
    path = tmp_path / 'custom.json'
    ms.save({**ms.load(), 'access': True, 'owner_login': OWNER, 'public_origin': ORIGIN,
             'policy_reviewed_at': '2026-11-05T01:02:03Z'}, path)
    seen = {}
    monkeypatch.setattr(relay, 'serve', lambda config, **options: seen.update(options) or 0)
    assert relay.main(['--config', str(path)]) == 0
    assert seen['can_send']() is True and seen['session_controls'] is False


def test_config_file_with_access_off_starts_nothing(env, monkeypatch, capsys):
    monkeypatch.setattr(relay, 'serve', lambda config: pytest.fail('must not listen'))
    assert relay.main(['--config', str(ms.settings_path())]) == 0
    assert 'Phone access is off' in capsys.readouterr().out


@pytest.mark.parametrize('extra', [['--enable'], ['--listen-port', '9999'], ['--enable-terminal']])
def test_config_takes_no_other_option(env, extra):
    with pytest.raises(SystemExit):
        relay.main(['--config', str(ms.settings_path()), *extra])


def test_unsafe_or_unknown_settings_file_is_refused(env, monkeypatch):
    path = ms.settings_path()
    monkeypatch.setattr(relay, 'serve', lambda config: pytest.fail('must not listen'))
    path.chmod(0o644)
    with pytest.raises(SystemExit):
        relay.main(['--config', str(path)])
    path.chmod(0o600)
    path.write_text(json.dumps({**ms.DEFAULTS, 'access': True, 'owner_login': OWNER, 'public_origin': ORIGIN,
                                'history': False}))
    with pytest.raises(ms.SettingsError, match='settings_invalid'):
        ms.load(path)
    with pytest.raises(SystemExit):
        relay.main(['--config', str(path)])
    path.write_text(json.dumps({**ms.DEFAULTS, 'access': 1}))
    with pytest.raises(ms.SettingsError):
        ms.load(path)


# --- apply: settings file and launchd job -----------------------------------

@pytest.mark.parametrize('operation', ['fchmod', 'write'])
def test_failed_save_closes_temporary_file_and_keeps_settings(env, monkeypatch, operation):
    path = ms.settings_path()
    before = path.read_bytes()
    error = OSError('save failed')
    failed_fd = None

    def fail(fd, value):
        nonlocal failed_fd
        failed_fd = fd
        raise error

    with monkeypatch.context() as patch:
        patch.setattr(os, operation, fail)
        with pytest.raises(OSError) as caught:
            ms.save({'send': False})
    assert caught.value is error
    try:
        os.fstat(failed_fd)
    except OSError as exc:
        assert exc.errno == errno.EBADF
    else:
        os.close(failed_fd)
        pytest.fail('temporary descriptor still open')
    assert not list(path.parent.glob('.mobile.*'))
    assert path.read_bytes() == before


def test_turning_on_writes_a_private_file_and_a_job_that_runs_the_reader_with_it(env):
    result = turn_on()
    path = ms.settings_path()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    saved = json.loads(path.read_text())
    assert saved['access'] is True and saved['owner_login'] == OWNER and saved['send'] is True
    job = plistlib.loads(ms.plist_path().read_bytes())
    assert job['Label'] == 'org.agentstack.mobile-relay'
    assert job['ProgramArguments'][1:] == [str(ms.relay_script()), '--config', str(path)]
    assert job['KeepAlive'] == {'SuccessfulExit': False}
    assert 'bootstrap' in env.calls() and env.state.exists()
    assert result['relay']['job'] == 'loaded'


def test_disabling_only_send_keeps_the_job_connected(env, monkeypatch):
    turn_on()
    policy = {}
    ms.apply({'policy_reviewed': True})
    monkeypatch.setattr(relay, 'serve', lambda config, **options: policy.update(options) or 0)
    assert relay.main(['--config', str(ms.settings_path())]) == 0
    assert policy['can_send']() is True
    before = len(env.calls())
    ms.apply({'send': False})
    calls = env.calls()[before:]
    assert 'bootout' not in calls and 'bootstrap' not in calls
    assert policy['can_send']() is False
    ms.apply({'send': True})
    calls = env.calls()[before:]
    assert calls.index('bootout') < calls.index('bootstrap')


def test_turning_off_stops_the_job_and_removes_its_plist(env):
    turn_on()
    result = ms.apply({'access': False})
    assert not env.state.exists() and not ms.plist_path().exists()
    assert json.loads(ms.settings_path().read_text())['access'] is False
    assert result['relay']['job'] == 'absent'


def test_another_reader_on_the_port_is_refused_before_anything_is_written(env):
    before = ms.settings_path().read_bytes()
    with holding(env.port):
        with pytest.raises(ms.SettingsError, match='port_in_use'):
            turn_on()
    assert ms.settings_path().read_bytes() == before
    assert not ms.plist_path().exists() and 'bootstrap' not in env.calls()


def test_hand_started_reader_is_shown_and_settings_change_nothing_until_it_stops(env):
    # A reader started by hand (not by this job) holds the port: status says
    # so, and neither turning access on nor off writes or touches launchd.
    before = ms.settings_path().read_bytes()
    with holding(env.port):
        relay_state = ms.status()['relay']
        assert relay_state['manual'] is True and relay_state['listening'] is True
        for change in ({'access': False}, {'access': True, 'owner_login': OWNER, 'public_origin': ORIGIN}):
            with pytest.raises(ms.SettingsError, match='port_in_use'):
                ms.apply(change)
    assert ms.settings_path().read_bytes() == before
    assert not ms.plist_path().exists() and not {'bootstrap', 'bootout'} & set(env.calls())
    assert ms.status()['relay']['manual'] is False


def test_own_running_job_on_the_port_is_not_mistaken_for_another_reader(env):
    turn_on()
    with holding(env.port):
        ms.apply({'policy_reviewed': True})
    assert env.calls().count('bootstrap') == 2


@pytest.mark.parametrize('change', [
    {'access': True, 'owner_login': '', 'public_origin': ORIGIN},
    {'access': True, 'owner_login': OWNER, 'public_origin': 'https://example.com'},
    {'access': True, 'owner_login': OWNER, 'public_origin': 'http://computer.example.ts.net:9443'},
])
def test_invalid_identity_is_refused_before_anything_is_written(env, change):
    before = ms.settings_path().read_bytes()
    with pytest.raises(ms.SettingsError, match='identity_invalid'):
        ms.apply(change)
    assert ms.settings_path().read_bytes() == before and env.calls() == []


def test_too_old_python_is_refused_before_anything_is_written(env, monkeypatch):
    before = ms.settings_path().read_bytes()
    monkeypatch.setattr(ms, 'MIN_PYTHON', (99, 0))
    with pytest.raises(ms.SettingsError, match='python_too_old'):
        turn_on()
    assert ms.settings_path().read_bytes() == before and env.calls() == []


@pytest.mark.parametrize('change', [{'history': False}, {'access': 'yes'}, {'policy_reviewed': 1},
                                    {'listen_port': 8781}, []])
def test_unknown_or_mistyped_change_is_refused(env, change):
    with pytest.raises(ms.SettingsError):
        ms.apply(change)


def test_policy_review_is_a_dated_statement_and_gates_history_and_sending(env):
    result = turn_on()
    assert result['effective'] == {'read': True, 'history': False, 'send': False}
    when = dt.datetime(2026, 11, 5, 1, 2, 3, tzinfo=dt.timezone.utc)
    result = ms.apply({'policy_reviewed': True}, now=when)
    assert result['settings']['policy_reviewed_at'] == '2026-11-05T01:02:03Z'
    assert result['effective'] == {'read': True, 'history': True, 'send': True}
    result = ms.apply({'send': False})
    assert result['effective']['send'] is False and result['effective']['history'] is True


def test_changing_owner_or_address_asks_for_the_review_again(env):
    turn_on(policy_reviewed=True)
    result = ms.apply({'owner_login': 'other@example.test'})
    assert result['settings']['policy_reviewed_at'] is None
    assert result['effective'] == {'read': True, 'history': False, 'send': False}
    ms.apply({'policy_reviewed': True})
    result = ms.apply({'public_origin': 'https://other.example.ts.net:9443'})
    assert result['settings']['policy_reviewed_at'] is None
    ms.apply({'policy_reviewed': True})
    result = ms.apply({'owner_login': 'other@example.test', 'send': False})
    assert result['settings']['policy_reviewed_at'] is not None


def test_failed_launchd_start_leaves_phone_access_off_with_no_job(env, monkeypatch):
    monkeypatch.setenv('FAKE_LAUNCHD_FAIL_BOOTSTRAP', '1')
    with pytest.raises(ms.SettingsError, match='launchd_failed'):
        turn_on(policy_reviewed=True)
    saved = ms.load()
    assert saved['access'] is False and not ms.plist_path().exists()
    # the rest of what was asked is kept, so trying again needs no retyping
    assert saved['owner_login'] == OWNER and saved['policy_reviewed_at'] is not None


def test_failed_start_whose_job_will_not_stop_still_leaves_access_off(env, monkeypatch):
    # bootstrap fails but leaves the job loaded, and bootout does not take:
    # nothing should be left that launchd would start at the next login.
    monkeypatch.setenv('FAKE_LAUNCHD_FAIL_BOOTSTRAP', 'loaded')
    monkeypatch.setenv('FAKE_LAUNCHD_STUCK', '1')
    monkeypatch.setattr(ms.time, 'sleep', lambda s: None)
    with pytest.raises(ms.SettingsError, match='launchd_failed'):
        turn_on(policy_reviewed=True)
    assert ms.load()['access'] is False and not ms.plist_path().exists()


def test_old_job_that_does_not_stop_changes_nothing(env, monkeypatch):
    turn_on()
    before = ms.settings_path().read_bytes()
    monkeypatch.setenv('FAKE_LAUNCHD_STUCK', '1')
    monkeypatch.setattr(ms.time, 'sleep', lambda s: None)
    for change in ({'policy_reviewed': True}, {'access': False}):
        with pytest.raises(ms.SettingsError, match='job_stuck'):
            ms.apply(change)
        assert ms.settings_path().read_bytes() == before and ms.plist_path().exists()


def test_status_says_when_the_jobs_python_is_gone(env):
    turn_on()
    assert ms.status()['relay']['python_missing'] is False
    job = plistlib.loads(ms.plist_path().read_bytes())
    job['ProgramArguments'][0] = str(env.home / 'gone' / 'python3')
    ms.plist_path().write_bytes(plistlib.dumps(job))
    assert ms.status()['relay']['python_missing'] is True
    turn_on()
    assert ms.status()['relay']['python_missing'] is False


# --- status: read-only Tailscale ----------------------------------------------

def test_status_fills_owner_and_address_from_tailscale(env):
    result = ms.status()
    assert result['suggest'] == {'owner_login': OWNER, 'public_origin': ORIGIN}
    assert result['tailscale']['serve'] == 'ok' and result['tailscale']['funnel'] is False
    assert result['tailscale']['signed_in'] is True


def test_status_reports_missing_serve_and_funnel(env):
    env.data.write_text(json.dumps({'status': STATUS, 'serve': {}}))
    assert ms.status()['tailscale']['serve'] == 'missing'
    serve = SERVE_OK(env.port)
    serve['AllowFunnel'] = {'computer.example.ts.net:9443': True}
    env.data.write_text(json.dumps({'status': STATUS, 'serve': serve}))
    tailscale = ms.status()['tailscale']
    assert tailscale['serve'] == 'ok' and tailscale['funnel'] is True
    other = SERVE_OK(env.port + 1)
    env.data.write_text(json.dumps({'status': STATUS, 'serve': other}))
    assert ms.status()['tailscale']['serve'] == 'other'


def test_status_never_changes_tailscale(env):
    log = env.tools / 'tailscale.log'
    write_exec(env.tools / 'tailscale', FAKE_TAILSCALE.replace(
        "data = json.load", f"open({str(log)!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\ndata = json.load"))
    ms.status()
    turn_on()
    assert set(log.read_text().splitlines()) == {'status --json', 'serve status --json'}


def test_status_says_whether_settings_were_ever_saved(env):
    assert ms.status()['saved'] is True
    ms.settings_path().unlink()
    assert ms.status()['saved'] is False and ms.status()['settings']['access'] is False


def test_status_without_tailscale_says_so(env, monkeypatch):
    monkeypatch.setenv('AGENTSTACK_TAILSCALE', '')
    result = ms.status()
    assert result['tailscale']['found'] is False and result['suggest'] == {'owner_login': '', 'public_origin': ''}


# --- the installed command ----------------------------------------------------

MOBILE_COMMAND = REPO / 'bin/agentstack-mobile'


@pytest.fixture
def legacy_python(env, monkeypatch):
    for variable in ('AGENTSTACK_PYTHON', 'ORRERY_PYTHON', 'AGENTSTACK_MOBILE_REEXEC'):
        monkeypatch.delenv(variable, raising=False)
    if sys.platform == 'darwin':
        # Framework Python resolves bare aliases to the base executable.
        # Keep each candidate's own path observable in the generated plist.
        (env.tools / 'pyvenv.cfg').write_text(f"home = {Path(sys.base_prefix) / 'bin'}\n")
    path = env.tools / 'legacy-python'
    bootstrap = f'''
import runpy, sys
sys.executable = {str(path)!r}
sys.version_info = (3, 9, 25)
if sys.argv[1:4] == ['-I', '-S', '-c']:
    exec(sys.argv[4])
else:
    sys.argv = sys.argv[1:]
    runpy.run_path(sys.argv[0], run_name='__main__')
'''
    return write_exec(path, f'#!/bin/sh\nexec {shlex.quote(sys.executable)} -c {shlex.quote(bootstrap)} "$@"\n')


def apply_from(legacy_python, command=MOBILE_COMMAND):
    child_env = os.environ.copy()
    if sys.platform == 'linux':
        # execv starts a fresh interpreter, losing env's launchd monkeypatch.
        # Keep the real candidate selection, interpreter path and plist writer.
        hooks = legacy_python.parent / 'launchd-fixture'
        hooks.mkdir(exist_ok=True)
        (hooks / 'sitecustomize.py').write_text(
            'from dashboard import mobile_systemd\n'
            'mobile_systemd.uses_systemd = lambda: False\n'
        )
        child_env['PYTHONPATH'] = os.pathsep.join((str(hooks), str(REPO)))
    return subprocess.run(
        [str(legacy_python), str(command), 'apply'],
        env=child_env,
        input=json.dumps({'access': True, 'owner_login': OWNER, 'public_origin': ORIGIN}),
        capture_output=True, text=True, timeout=15,
    )


@pytest.mark.parametrize('source', ['environment', 'installed', 'script_root', 'orrery'])
def test_cli_reexec_writes_plist_with_selected_python(env, legacy_python, monkeypatch, source):
    direct = env.tools / 'direct-python'
    installed = env.tools / "installed user's Python"
    fallback = env.tools / 'fallback-python'
    for path in (direct, installed, fallback):
        path.symlink_to(sys.executable)

    root = env.home / '.agentstack'
    command = MOBILE_COMMAND
    if source == 'script_root':
        monkeypatch.delenv('AGENTSTACK_HOME')
        (root / 'bin').mkdir()
        command = write_exec(root / 'bin/agentstack-mobile', MOBILE_COMMAND.read_text())
        (root / 'dashboard').symlink_to(REPO / 'dashboard', target_is_directory=True)

    if source == 'installed':
        old_alias = env.tools / 'old-alias'
        old_alias.symlink_to(legacy_python)
        monkeypatch.setenv('AGENTSTACK_PYTHON', str(old_alias))
    elif source == 'environment':
        monkeypatch.setenv('AGENTSTACK_PYTHON', str(direct))
    elif source == 'orrery':
        monkeypatch.setenv('AGENTSTACK_PYTHON', str(env.tools / 'missing-python'))
        installed.unlink()
        write_exec(installed, legacy_python.read_text())
    monkeypatch.setenv('ORRERY_PYTHON', str(fallback))

    marker = env.tools / 'shell-ran'
    unrelated = shlex.quote(f'first line\nexport AGENTSTACK_PYTHON={direct}\nlast line')
    (root / 'env.sh').write_text(
        f'export UNRELATED={unrelated}\n'
        f'export OTHER="$(touch {shlex.quote(str(marker))})"\n'
        f'export AGENTSTACK_PYTHON={shlex.quote(str(installed))}\n',
    )
    expected = {'environment': direct, 'installed': installed, 'script_root': installed, 'orrery': fallback}[source]

    # The fake job already owns the port, so replacing it can report ready immediately.
    env.state.write_text(str(ms.plist_path()))
    with holding(env.port):
        done = apply_from(legacy_python, command)
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert json.loads(done.stdout)['settings']['access'] is True
    job = plistlib.loads(ms.plist_path().read_bytes())
    assert job['ProgramArguments'][0] == str(expected)
    assert not marker.exists()


def test_cli_keeps_existing_error_when_no_candidate_is_usable(env, legacy_python, monkeypatch):
    candidate = env.tools / 'not-python'
    write_exec(candidate, '#!/bin/sh\nexit 0\n')
    monkeypatch.setenv('AGENTSTACK_PYTHON', str(candidate))
    before = ms.settings_path().read_bytes()
    done = apply_from(legacy_python)
    assert done.returncode == 2, done.stderr
    assert json.loads(done.stdout) == {'ok': False, 'error': 'python_too_old'}
    assert ms.settings_path().read_bytes() == before and env.calls() == []


def test_cli_probe_does_not_recurse_into_the_helper(env, legacy_python, monkeypatch):
    calls = shlex.quote(str(env.tools / 'probe-calls'))
    candidate = write_exec(env.tools / 'self-invoking-python', f'''#!/bin/sh
printf '%s\\n' "${{AGENTSTACK_MOBILE_REEXEC:-missing}}" >> {calls}
[ "$(wc -l < {calls})" -eq 1 ] || exit 1
exec {shlex.quote(str(legacy_python))} {shlex.quote(str(MOBILE_COMMAND))} "$@"
''')
    monkeypatch.setenv('AGENTSTACK_PYTHON', str(candidate))
    done = apply_from(legacy_python)
    assert done.returncode == 2, done.stderr
    assert json.loads(done.stdout) == {'ok': False, 'error': 'python_too_old'}
    assert (env.tools / 'probe-calls').read_text().splitlines() == ['1']


def test_cli_reexec_guard_when_candidate_starts_an_old_python(env, legacy_python, monkeypatch):
    calls = env.tools / 'candidate-calls'
    candidate = write_exec(env.tools / 'misreporting-python', f'''#!/bin/sh
if [ "$1" = '-I' ]; then
    exec {shlex.quote(sys.executable)} "$@"
fi
echo called >> {shlex.quote(str(calls))}
exec {shlex.quote(str(legacy_python))} "$@"
''')
    monkeypatch.setenv('AGENTSTACK_PYTHON', str(candidate))
    done = apply_from(legacy_python)
    assert done.returncode == 2, done.stderr
    assert json.loads(done.stdout) == {'ok': False, 'error': 'python_too_old'}
    assert calls.read_text().splitlines() == ['called']
    assert env.calls() == []


def test_cli_tries_next_python_if_exec_fails(env, legacy_python, monkeypatch):
    candidate = write_exec(env.tools / 'vanishing-python', f'''#!/bin/sh
rm "$0"
exec {shlex.quote(sys.executable)} "$@"
''')
    fallback = env.tools / 'fallback-python'
    fallback.symlink_to(sys.executable)
    monkeypatch.setenv('AGENTSTACK_PYTHON', str(candidate))
    monkeypatch.setenv('ORRERY_PYTHON', str(fallback))
    env.state.write_text(str(ms.plist_path()))
    with holding(env.port):
        done = apply_from(legacy_python)
    assert done.returncode == 0, (done.stdout, done.stderr)
    assert not candidate.exists()
    assert plistlib.loads(ms.plist_path().read_bytes())['ProgramArguments'][0] == str(fallback)


def test_cli_parses_as_python_39():
    ast.parse(MOBILE_COMMAND.read_text(), filename=str(MOBILE_COMMAND), feature_version=(3, 9))


def test_command_prints_json_and_fixed_error_codes(env):
    run = lambda *a, stdin='': subprocess.run([sys.executable, str(MOBILE_COMMAND), *a],
                                              input=stdin, capture_output=True, text=True, env=os.environ, timeout=30)
    done = run('status')
    assert done.returncode == 0 and json.loads(done.stdout)['settings']['access'] is False
    done = run('apply', stdin='{"access": true, "owner_login": "", "public_origin": "x"}')
    assert done.returncode == 2 and json.loads(done.stdout) == {'ok': False, 'error': 'identity_invalid'}
    done = run('apply', stdin='not json')
    assert json.loads(done.stdout) == {'ok': False, 'error': 'change_invalid'}


@pytest.mark.parametrize('dry_run', [False, True])
def test_installer_refreshes_an_existing_launchd_relay(env, monkeypatch, capsys, dry_run):
    monkeypatch.setattr(refresh.sys, 'platform', 'darwin')
    monkeypatch.setattr(ms, 'relay_script', lambda: ms.home() / 'dashboard/mobile_relay.py')
    turn_on(policy_reviewed=True)
    config = ms.settings_path().read_bytes()
    plist = ms.plist_path().read_bytes()
    env.log.write_text('')
    refresh.restart(ms.home(), dry_run=dry_run)
    target = f'{ms.domain()}/{ms.LABEL}'
    calls = [json.loads(line) for line in env.log.read_text().splitlines()]
    assert calls == ([] if dry_run else [['print', target], ['kickstart', '-k', target]])
    assert ('DRY-RUN would restart' if dry_run else 'Restarted the mobile relay') in capsys.readouterr().out
    assert ms.settings_path().read_bytes() == config
    assert ms.plist_path().read_bytes() == plist


@pytest.mark.parametrize('case', ['off', 'absent', 'not_running', 'other_install', 'foreign_loaded', 'restart_failed'])
def test_refresh_only_restarts_a_running_job_owned_by_this_install(env, monkeypatch, case):
    monkeypatch.setattr(refresh.sys, 'platform', 'darwin')
    monkeypatch.setattr(ms, 'relay_script', lambda: ms.home() / 'dashboard/mobile_relay.py')
    turn_on()
    if case == 'off':
        ms.save({**ms.load(), 'access': False})
    elif case == 'absent':
        env.state.unlink()
    elif case == 'not_running':
        monkeypatch.setenv('FAKE_LAUNCHD_JOB_STATUS', 'not running')
    elif case == 'other_install':
        job = plistlib.loads(ms.plist_path().read_bytes())
        job['ProgramArguments'][1] = '/another/install/dashboard/mobile_relay.py'
        ms.plist_path().write_bytes(plistlib.dumps(job))
    elif case == 'foreign_loaded':
        env.state.write_text('/another/home/Library/LaunchAgents/org.agentstack.mobile-relay.plist')
    elif case == 'restart_failed':
        monkeypatch.setenv('FAKE_LAUNCHD_FAIL_RESTART', '1')
    config, plist = ms.settings_path().read_bytes(), ms.plist_path().read_bytes()
    env.log.write_text('')
    errors = {'foreign_loaded': 'launchd_job_conflict', 'restart_failed': 'launchd_restart_failed'}
    if case in errors:
        with pytest.raises(ms.SettingsError, match=errors[case]):
            refresh.restart(ms.home(), dry_run=False)
    else:
        refresh.restart(ms.home(), dry_run=False)
    assert ('kickstart' in env.calls()) == (case == 'restart_failed')
    assert ms.settings_path().read_bytes() == config
    assert ms.plist_path().read_bytes() == plist


def test_installer_places_the_command_and_refreshes_after_the_dashboard():
    install = (REPO / 'scripts/install.sh').read_text()
    assert 'cp "$REPO_ROOT/bin/agentstack-mobile" "$BIN_DIR/agentstack-mobile"' in install
    main = install.split('\nmain() {', 1)[1]
    assert main.index('start_service "$service_kind"') < main.index('\n  restart_mobile_relay\n')
    assert 'org.agentstack.mobile-relay' not in install
    assert 'org.agentstack.mobile-relay' in (REPO / 'scripts/uninstall.sh').read_text()


# --- phone notifications --------------------------------------------------------

@pytest.fixture
def parts(env, monkeypatch):
    """Notification parts that are ready without a network."""
    root = env.home / '.agentstack'

    def build(home=root, python=None, version='a' * 20):
        executable = Path(home) / 'deps/mobile-push' / version / 'bin/python'
        executable.parent.mkdir(parents=True, exist_ok=True)
        write_exec(executable, '#!/bin/sh\n')
        ms.push_pointer().write_text(json.dumps({'version': 1, 'python': str(executable), 'candidate': version}))
        ms.push_pointer().chmod(0o600)
        return str(executable)
    monkeypatch.setattr(ms.mobile_push_install, 'build', build)
    return build


def call(monkeypatch, capsys, command, change=None):
    raw = json.dumps(change or {}).encode()
    monkeypatch.setattr(ms.sys, 'stdin', type('In', (), {'buffer': __import__('io').BytesIO(raw)}))
    code = ms.main([command])
    capsys.readouterr()
    return code


def watch_fetch(monkeypatch, seen):
    real = subprocess.Popen
    monkeypatch.setattr(ms.subprocess, 'Popen', lambda argv, *args, **options:
                        seen(argv, options) if argv[-1] == 'notifications' else real(argv, *args, **options))


def test_only_phone_access_fetches_the_notification_parts(env, monkeypatch, capsys):
    started = []
    watch_fetch(monkeypatch, lambda *call: started.append(call))
    assert call(monkeypatch, capsys, 'status') == 0
    assert call(monkeypatch, capsys, 'apply', {'send': False}) == 0
    assert started == []
    assert call(monkeypatch, capsys, 'apply', {'access': True, 'owner_login': OWNER, 'public_origin': ORIGIN}) == 0
    [(argv, options)] = started
    assert argv == [sys.executable, str(Path(ms.__file__).resolve()), 'notifications']
    # The cockpit reads this command's output to its end, so the step must not hold it.
    assert options['start_new_session'] and options['stdin'] == subprocess.DEVNULL
    assert options['stdout'].name.endswith('logs/mobile-push.log') and options['stderr'] == subprocess.STDOUT
    assert call(monkeypatch, capsys, 'off') == 0 and len(started) == 1


def test_parts_that_are_here_are_not_fetched_again(env, parts, monkeypatch, capsys):
    parts(version=ms.mobile_push_install.current())
    watch_fetch(monkeypatch, lambda *call: pytest.fail('fetched'))
    assert call(monkeypatch, capsys, 'apply', {'access': True, 'owner_login': OWNER, 'public_origin': ORIGIN}) == 0


def test_the_reader_restarts_once_for_notifications(env, parts):
    turn_on(policy_reviewed=True)
    saved = ms.settings_path().read_bytes()
    with holding(env.port):
        ms.notifications()
        assert env.calls().count('bootstrap') == 2 and ms.job_python() == ms.push_python()
        ms.notifications()
        ms.select_push()
    assert env.calls().count('bootstrap') == 2 and ms.settings_path().read_bytes() == saved


def test_phone_access_turned_off_meanwhile_stays_off(env, parts):
    turn_on()
    ms.apply({'access': False})
    ms.notifications()
    assert env.calls().count('bootstrap') == 1 and not ms.load()['access'] and not ms.plist_path().exists()


def test_turning_it_off_just_before_the_restart_stays_off(env, parts, monkeypatch):
    turn_on()
    real = ms._patiently
    turned_off = []

    def turn_off_first(change):
        if not turned_off:
            turned_off.append(ms.apply({'access': False}))
        return real(change)
    monkeypatch.setattr(ms, '_patiently', turn_off_first)
    ms.notifications()
    assert turned_off and not ms.load()['access'] and not ms.plist_path().exists()
    assert ms.push_python()  # Ready for the next time it is turned on.


@pytest.mark.parametrize('had', [False, True])
def test_a_reader_that_does_not_come_back_returns_to_what_worked(env, parts, had):
    old = parts() if had else sys.executable
    turn_on()
    parts_new = lambda home, python: parts(home, python, 'b' * 20)
    ms.mobile_push_install.build = parts_new  # Undone with the fixture's monkeypatch.
    ms.notifications()  # Nothing listens on the port.
    assert ms.load()['access'] and ms.job_python() == old
    assert ms.push_python() == (old if had else None)


def test_a_failed_fetch_leaves_the_reader_alone(env, monkeypatch, capsys):
    turn_on()
    before = env.log.read_text(), ms.plist_path().read_bytes(), ms.settings_path().read_bytes()

    def lost(*args, **options):
        raise subprocess.CalledProcessError(1, 'uv')
    monkeypatch.setattr(ms.mobile_push_install, 'build', lost)
    assert ms.main(['notifications']) == 2
    assert 'not ready' in capsys.readouterr().out
    assert before == (env.log.read_text(), ms.plist_path().read_bytes(), ms.settings_path().read_bytes())


def test_two_changes_take_turns(env, monkeypatch):
    held = threading.Event()

    def hold():
        with ms.mobile_systemd.locked(ms.home()):
            held.set()
            threading.Event().wait(.5)
    other = threading.Thread(target=hold)
    other.start()
    held.wait()
    assert ms._patiently({'send': False})['settings']['send'] is False
    other.join()


@pytest.mark.parametrize('selected', [True, False])
def test_an_update_restarts_the_reader_once(env, parts, monkeypatch, capfd, selected):
    install = env.home / '.agentstack'
    (install / 'dashboard').symlink_to(REPO / 'dashboard')
    turn_on()
    parts()
    if selected:
        ms.apply({})
    env.log.write_text('')
    monkeypatch.setattr(refresh, '_owned_plist', lambda *args: True)
    monkeypatch.setattr(refresh.sys, 'platform', 'darwin')
    ran = []
    monkeypatch.setattr(refresh.subprocess, 'run', lambda argv, **options: ran.append(argv) or subprocess.CompletedProcess(argv, 0))
    monkeypatch.setattr(ms, '_run', lambda argv, **options: (env.log.open('a').write(json.dumps(argv[1:]) + '\n'),
                        subprocess.CompletedProcess(argv, 0, f'    path = {ms.plist_path()}\n    state = running\n'.encode()))[1])
    refresh.restart(install, dry_run=False)
    assert ('kickstart' in env.calls()) is selected
    assert [argv[-1] for argv in ran] == ([] if selected else ['select-notifications'])


def test_tailscale_run_forces_cli_mode_on_macos_service_env(tmp_path, monkeypatch):
    app = tmp_path / 'Tailscale'
    app.write_text(
        f'#!{sys.executable}\n'
        'import json, os, sys\n'
        'if os.environ.get("TEST_KEEP_ENV") != "kept":\n'
        '    sys.exit(2)\n'
        'if not os.environ.get("TERM") and not os.environ.get("SHLVL") and os.environ.get("TAILSCALE_BE_CLI") != "1":\n'
        '    print("The Tailscale GUI failed to start: no display server")\n'
        '    sys.exit(0)\n'
        'print(json.dumps({"BackendState": "Running", "Self": {"TailscaleIPs": ["100.64.0.10"]}}))\n'
    )
    app.chmod(0o755)
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    link = bin_dir / 'tailscale'
    link.symlink_to(app)

    for key in ('TERM', 'SHLVL', 'TAILSCALE_BE_CLI', 'AGENTSTACK_TAILSCALE'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv('TEST_KEEP_ENV', 'kept')
    monkeypatch.setenv('PATH', str(bin_dir))
    monkeypatch.setattr(ms.mobile_systemd, 'is_wsl', lambda: False)

    monkeypatch.setattr(ms.sys, 'platform', 'darwin')
    assert ms.tailscale_bin() == str(link)
    data = ms._json([ms.tailscale_bin(), 'status', '--json'])
    assert data == {'BackendState': 'Running', 'Self': {'TailscaleIPs': ['100.64.0.10']}}

    # Linux behavior stays unchanged (does not inject TAILSCALE_BE_CLI).
    monkeypatch.setattr(ms.sys, 'platform', 'linux')
    raw = ms.tailscale_run([str(link), 'status', '--json'])
    assert raw is not None and raw.returncode == 0
    assert b'Tailscale GUI failed to start' in raw.stdout
