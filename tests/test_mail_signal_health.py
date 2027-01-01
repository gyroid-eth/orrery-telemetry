"""Reproduce #226 with an isolated HOME and a private tmux server."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import threading
import time
import uuid
import tempfile
import socket as socket_module
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from dashboard import server
from _installed_client_payload import copy_client_library
from _tmux_prompt_editor import editor_command, wait_for_prompt

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('parent,mail_status,desktop_status', [
    ('', None, 'desktop'),
    ('FixtureParent', 'sent', 'desktop'),
    ('FixtureParent', 'failed', 'desktop_unavailable'),
    ('FixtureParent', 'delivery_unknown', 'desktop_unavailable'),
    ('FixtureParent', 'failed', 'desktop_unknown'),
])
def test_verified_stuck_draft_uses_live_pane_and_retries_definite_failure(
    tmp_path, monkeypatch, parent, mail_status, desktop_status,
):
    now = int(time.time())
    agents = tmp_path / 'agents'
    recipient = agents / 'FixtureChild'
    recipient.mkdir(parents=True)
    pending = recipient / '3.signal'
    pending.write_text('{}')
    state_path = tmp_path / 'notify-state.json'
    signal, = server.mail_signals.inventory([str(agents)])
    entry = dict(agent='FixtureChild', msg_key='3', last_result='submit_failed',
                 last_attempt_epoch=now-5, editor_handoff_epoch=now-190,
                 owned_draft=dict(since=now-180, signal=signal.identity, pane_owner='100:200'))
    key = 'FixtureChild:3'

    def save():
        state_path.write_text(json.dumps({key: entry}))

    def stuck():
        server._MAIL_HEALTH_CACHE.update(ts=0., data=None)
        return server.mail_watcher_health()['stuck_recipients']

    alerts = []
    results = iter([mail_status, 'sent'])
    session = dict(server_pid='100', pane_pid=200, created=1, session_id='$1')
    monkeypatch.setattr(server, 'NOTIFY_STATE_FILE', str(state_path))
    monkeypatch.setattr(server, '_signal_agent_dirs', lambda: [str(agents)])
    monkeypatch.setattr(server, '_MAIL_HEALTH_CACHE', {'ts': 0., 'data': None})
    monkeypatch.setattr(server, '_launchctl_job_running', lambda _: False)
    monkeypatch.setattr(server, '_systemd_user_unit_running', lambda _: False)
    monkeypatch.setattr(server, '_pidfile_process_running', lambda *_: (True, 100))
    monkeypatch.setattr(server.mail_signals, 'session_names', lambda: {'FixtureChild'})
    monkeypatch.setattr(server, 'tmux_state', lambda: {'FixtureChild': session})
    monkeypatch.setattr(server, '_stall_parent', lambda *_: parent)
    monkeypatch.setattr(server, '_resume_registration', lambda *_:
                        dict(agent_id=37, project_key='fixture', program='claude-code'))
    monkeypatch.setattr(server, '_child_observation_mail', lambda row, *a, **kw:
                        alerts.append(row['parent']) or next(results))
    monkeypatch.setattr(server, '_notify_stuck_mail_operator', lambda name:
                        alerts.append('desktop') or desktop_status)
    monkeypatch.setattr(server, '_sticker_rpc', lambda *a, **kw:
                        ('app_offline', False) if parent else ('shown', True))
    monkeypatch.setattr(server.time, 'time', lambda: now)
    entry['owned_draft']['since'] += 1
    save()
    assert stuck() == []
    server._scan_stuck_mail_drafts()
    assert not alerts

    entry['owned_draft']['since'] -= 1
    save()
    assert stuck() == ['FixtureChild']
    session['pane_pid'] = 201
    assert stuck() == []
    server._scan_stuck_mail_drafts()
    assert not alerts
    session['pane_pid'] = 200
    server._scan_stuck_mail_drafts()
    expected = ([parent] if parent else []) + ([] if mail_status == 'sent' else ['desktop'])
    now += 59
    server._scan_stuck_mail_drafts()
    assert alerts == expected
    now += 1
    server._scan_stuck_mail_drafts()
    if mail_status == 'failed' and desktop_status == 'desktop_unavailable':
        expected.append(parent)
    assert alerts == expected
    assert server.mail_signals.read_notification_state(state_path)[key]['owned_draft']['alert_claimed']

    entry['owned_draft']['observation_ttl'] = 360
    entry['last_attempt_epoch'] = now-150
    save()
    assert stuck() == ['FixtureChild']
    entry['last_attempt_epoch'] = now-361
    save()
    assert stuck() == []
    entry['last_attempt_epoch'] = now
    entry['last_result'] = 'success'
    save()
    assert stuck() == []
    entry['last_result'] = 'submit_failed'
    save()
    pending.write_text('a replacement signal')
    assert stuck() == []
    server._scan_stuck_mail_drafts()
    assert alerts == expected


@pytest.fixture
def retired_signals(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    home.mkdir()
    runtime = home / '.agentstack/runtime'
    signals = home / '.agentstack/mail/signals'
    agents = signals / 'projects/probe/agents'
    retired = agents / 'RetiredRecipient'
    retired.mkdir(parents=True)
    tmux = shutil.which('tmux')
    if tmux is None:
        pytest.skip('tmux is required')
    private_tmux = tempfile.TemporaryDirectory(prefix='r2mh-',dir='/private/tmp' if Path('/private/tmp').is_dir() else None)
    monkeypatch.setenv('TMUX_TMPDIR',str(Path(private_tmux.name).resolve()))
    monkeypatch.delenv('TMUX',raising=False)
    monkeypatch.delenv('TMUX_PANE',raising=False)
    commands = tmp_path / 'bin'
    commands.mkdir()
    wrapper = commands / 'tmux'
    wrapper.write_text('#!/bin/sh\nexec ' + shlex.quote(tmux) + ' "$@"\n')
    wrapper.chmod(0o755)
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.setenv('PATH', str(commands) + ':' + os.environ['PATH'])
    monkeypatch.setenv('AGENTSTACK_RUNTIME_DIR', str(runtime))
    monkeypatch.setenv('AGENTSTACK_SIGNALS_DIR', str(signals))
    monkeypatch.setenv('AGENTSTACK_PERSISTENT_DELIVER', str(tmp_path / 'no-headless-helper'))
    source = (ROOT / 'hooks/watch_agent_mail_signals.sh').read_text()
    # Execute the real delivery functions once; no service/lock or watch loop.
    source = source[:source.index('watch_backend=""')]
    source = source.replace('\nacquire_lock\n', '\n# fixture: no service lock\n')
    install_root = home / '.agentstack'
    copy_client_library(install_root)
    runner = install_root / 'hooks/watch-once.sh'
    runner.parent.mkdir(parents=True, exist_ok=True)
    runner.write_text(source + '\nprocess_existing_signals\nwait\n')
    def call(*args):
        return subprocess.run([str(wrapper), *args], capture_output=True, text=True, timeout=10, check=True)
    def write_signal(number, recipient=retired, old=False):
        recipient.mkdir(parents=True, exist_ok=True)
        path = recipient / f'{number}.signal'
        path.write_text(json.dumps({'message': {'id': number, 'from': 'FixtureSender', 'subject': 'fixture'}}))
        if old:
            stamp = time.time() - 2 * 86400
            os.utime(path, (stamp, stamp))
        return path
    try:
        call('new-session', '-d', '-s', 'Control', 'sleep 300')
        pane = call('new-session', '-d', '-P', '-F', '#{pane_id}', '-s', 'RetiredRecipient',
                    editor_command(tmp_path/'watcher-submissions.jsonl')).stdout.strip()
        wait_for_prompt([str(wrapper)], pane)
        write_signal(1)
        completed = subprocess.run(['/bin/bash', str(runner)], capture_output=True, text=True, timeout=45)
        assert completed.returncode == 0, completed.stderr
        state = json.loads((runtime / 'notify-state.json').read_text())
        assert state['RetiredRecipient:1']['last_result'] == 'success'
        assert not (retired / '1.signal').exists()
        call('kill-session', '-t', '=RetiredRecipient')
        for number in range(2, 53):
            write_signal(number, old=True)
        completed = subprocess.run(['/bin/bash', str(runner)], capture_output=True, text=True, timeout=60)
        assert completed.returncode == 0, completed.stderr
        state = json.loads((runtime / 'notify-state.json').read_text())
        assert all(state[f'RetiredRecipient:{n}']['last_result'] == 'session_not_found' for n in range(2, 53))
        assert not list(retired.glob('*.signal'))
        # Inventory/doctor still diagnose leftovers from an older watcher.
        for number in range(2, 53):
            write_signal(number, old=True)
        assert len(list(retired.glob('*.signal'))) == 51
        monkeypatch.setattr(server, '_signal_agent_dirs', lambda: [str(agents)])
        monkeypatch.setattr(server, 'NOTIFY_STATE_FILE', str(runtime / 'notify-state.json'))
        monkeypatch.setattr(server, 'RUNTIME_DIR', str(runtime))
        monkeypatch.setattr(server, '_launchctl_job_running', lambda label: False)
        monkeypatch.setattr(server, '_systemd_user_unit_running', lambda label: False)
        monkeypatch.setattr(server, '_pidfile_process_running', lambda *a: (True, 1234))
        monkeypatch.setattr(server, '_MAIL_HEALTH_CACHE', {'ts': 0., 'data': None})
        yield home, runtime, signals, agents, write_signal
    finally:
        subprocess.run([str(wrapper), 'kill-server'], capture_output=True, timeout=10)
        private_tmux.cleanup()


def test_retired_signal_backlog_does_not_make_healthy_delivery_red(retired_signals):
    health = server.mail_watcher_health()
    assert health['watcher_running'] is True
    assert health['status'] == 'green'
    assert health['signal_count'] == 51
    assert health['actionable_signal_count'] == 0
    assert health['orphan_signal_count'] == 51


def test_doctor_warns_about_orphans_without_failing(retired_signals):
    health = server.mail_watcher_health()
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(health).encode())
        def log_message(self, *args):
            pass
    http = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=http.serve_forever, daemon=True)
    thread.start()
    source = (ROOT / 'scripts/doctor.sh').read_text()
    start = source.index('report_mail_watcher_health() {')
    end = source.index('\nreport_dashboard_service()', start)
    try:
        command = 'set -euo pipefail\nstatus=0\nINSTALL_DIR="$HOME/.agentstack"\n' + source[start:end] + '\nreport_mail_watcher_health "$1" "$2"\nexit "$status"\n'
        result = subprocess.run(['/bin/bash', '-c', command, 'doctor-fixture', shutil.which('python3'), str(http.server_port)], capture_output=True, text=True, timeout=10)
        assert result.returncode == 0, result.stderr
        assert 'warn:' in result.stderr
        assert '51' in result.stderr
        assert '--prune' in result.stderr
        assert 'mail_signals.py' in result.stderr
    finally:
        http.shutdown()
        http.server_close()
        thread.join(timeout=10)


@pytest.mark.parametrize('recipient,old,headless', [('Control', True, False), ('RecentRecipient', False, False), ('HeadlessRecipient', True, True)])
def test_real_backlogs_still_turn_red(tmp_path, monkeypatch, recipient, old, headless):
    from dashboard import mail_signals
    agents = tmp_path / 'agents'
    folder = agents / recipient
    folder.mkdir(parents=True)
    runtime = tmp_path / 'runtime'
    if headless:
        (runtime / 'persistent').mkdir(parents=True)
        (runtime / 'persistent' / f'{recipient}.json').write_text('{}')
    for number in range(51):
        path = folder / f'{number}.signal'
        path.write_text('{}')
        if old:
            stamp = time.time() - 2 * 86400
            os.utime(path, (stamp, stamp))
    monkeypatch.setattr(mail_signals, 'session_names', lambda: {'Control'})
    monkeypatch.setattr(server, '_signal_agent_dirs', lambda: [str(agents)])
    monkeypatch.setattr(server, 'RUNTIME_DIR', str(runtime))
    monkeypatch.setattr(server, 'NOTIFY_STATE_FILE', str(tmp_path / 'absent-state'))
    monkeypatch.setattr(server, '_launchctl_job_running', lambda label: False)
    monkeypatch.setattr(server, '_systemd_user_unit_running', lambda label: False)
    monkeypatch.setattr(server, '_pidfile_process_running', lambda *a: (True, 1234))
    monkeypatch.setattr(server, '_MAIL_HEALTH_CACHE', {'ts': 0., 'data': None})
    health = server.mail_watcher_health()
    assert health['status'] == 'red'
    assert health['actionable_signal_count'] == 51


def test_unknown_sessions_retain_all_backlog(tmp_path, monkeypatch):
    from dashboard import mail_signals
    folder = tmp_path / 'agents/Absent'
    folder.mkdir(parents=True)
    path = folder / '1.signal'
    path.write_text('{}')
    stamp = time.time() - 2 * 86400
    os.utime(path, (stamp, stamp))
    monkeypatch.setattr(mail_signals, 'session_names', lambda: None)
    counts = mail_signals.counts([str(folder.parent)], str(tmp_path / 'runtime'), time.time())
    assert counts['signal_sessions_known'] is False
    assert counts['actionable_signal_count'] == 1
    with pytest.raises(ValueError, match='cannot confirm'):
        mail_signals.prune(tmp_path / 'signals', tmp_path / 'runtime', apply=True)
    assert path.exists()


def test_an_open_editor_blocks_mail_health_even_after_other_deliveries(tmp_path, monkeypatch):
    agents = tmp_path / 'agents'
    agents.mkdir()
    state_path = tmp_path / 'notify-state.json'
    now = int(time.time())
    entries = {}
    live = set()

    def signal(agent, key, *, file_key=None, old=True, online=True):
        attempt = now - 8
        if online:
            live.add(agent)
        if file_key is None:
            path = agents / (agent + '.signal')
        else:
            directory = agents / agent
            directory.mkdir(exist_ok=True)
            path = directory / (file_key + '.signal')
        path.write_text('{}')
        stamp = attempt - 60 if old else now
        os.utime(path, (stamp, stamp))
        entries[f'{agent}:{key}'] = {
            'agent': agent, 'msg_key': key, 'last_result': 'submit_deferred',
            'last_attempt_epoch': attempt, 'editor_blocked_since_epoch': now - 185,
        }
        return path

    pending = signal('PendingAgent', '10', file_key='10')
    signal('PendingAgent', '11', file_key='11').unlink()
    legacy = signal('LegacyAgent', '12')
    signal('ReplacedLegacy', '13', old=False)
    signal('DifferentSignal', '14', file_key='15')
    signal('EndedSession', '16', file_key='16', online=False)
    signal('RecentWait', '17', file_key='17')
    entries['RecentWait:17']['editor_blocked_since_epoch'] = now - 30
    entries['OtherAgent:18'] = {'last_result': 'success', 'last_attempt_epoch': now - 2,
                               'last_success_epoch': now - 2}
    state_path.write_text(json.dumps(entries))

    monkeypatch.setattr(server.mail_signals, 'session_names', lambda: live)
    monkeypatch.setattr(server, '_signal_agent_dirs', lambda: [str(agents)])
    monkeypatch.setattr(server, 'RUNTIME_DIR', str(tmp_path))
    monkeypatch.setattr(server, 'NOTIFY_STATE_FILE', str(state_path))
    monkeypatch.setattr(server, '_launchctl_job_running', lambda label: False)
    monkeypatch.setattr(server, '_systemd_user_unit_running', lambda label: False)
    monkeypatch.setattr(server, '_pidfile_process_running', lambda *a: (True, 1234))
    monkeypatch.setattr(server, '_MAIL_HEALTH_CACHE', {'ts': 0., 'data': None})
    health = server.mail_watcher_health()
    assert health['blocked_recipients'] == ['LegacyAgent', 'PendingAgent']
    assert health['status'] == 'yellow'

    pending.unlink()
    legacy.unlink()
    server._MAIL_HEALTH_CACHE.update(ts=0., data=None)
    health = server.mail_watcher_health()
    assert health['blocked_recipients'] == [] and health['status'] == 'green'


def test_codex_app_bridge_stopped_reports_separately_without_tmux_session(monkeypatch, tmp_path):
    now = int(time.time())
    agents = tmp_path / 'agents'
    agent_dir = agents / 'CodexAppAgent'
    agent_dir.mkdir(parents=True)
    sig = agent_dir / '42.signal'
    sig.write_text('{}')
    os.utime(sig, (now - 10, now - 10))
    state_path = tmp_path / 'state.json'
    base_entry = {
        'agent': 'CodexAppAgent', 'msg_key': '42',
        'last_result': 'codex_app_bridge_stopped',
        'last_attempt_epoch': now - 10,
        'wait_reason': 'codex_app_bridge_stopped',
    }
    state_path.write_text(json.dumps({'CodexAppAgent:42': base_entry}))

    # Codex App has no tmux session.
    monkeypatch.setattr(server.mail_signals, 'session_names', lambda: set())
    monkeypatch.setattr(server, '_signal_agent_dirs', lambda: [str(agents)])
    monkeypatch.setattr(server, 'RUNTIME_DIR', str(tmp_path))
    monkeypatch.setattr(server, 'NOTIFY_STATE_FILE', str(state_path))
    monkeypatch.setattr(server, '_launchctl_job_running', lambda label: False)
    monkeypatch.setattr(server, '_systemd_user_unit_running', lambda label: False)
    monkeypatch.setattr(server, '_pidfile_process_running', lambda *a: (True, 1234))
    monkeypatch.setattr(server, '_mail_read', lambda _signal: None)
    monkeypatch.setattr(server, '_MAIL_HEALTH_CACHE', {'ts': 0., 'data': None})

    health = server.mail_watcher_health()
    assert health['codex_app_stopped_recipients'] == ['CodexAppAgent']
    assert health['blocked_recipients'] == []
    assert health['stalled_recipients'] == []
    assert health['status'] == 'yellow'

    # Already read in Mail clears the warning.
    monkeypatch.setattr(server, '_mail_read', lambda _signal: 'read')
    server._MAIL_HEALTH_CACHE.update(ts=0., data=None)
    assert server.mail_watcher_health()['codex_app_stopped_recipients'] == []

    # Terminal (Bridge restarted) or removed signal (delivered) clears the warning.
    monkeypatch.setattr(server, '_mail_read', lambda _signal: None)
    state_path.write_text(json.dumps({'CodexAppAgent:42': {**base_entry, 'last_result': 'codex_app_bridge', 'terminal': True}}))
    server._MAIL_HEALTH_CACHE.update(ts=0., data=None)
    assert server.mail_watcher_health()['codex_app_stopped_recipients'] == []

    state_path.write_text(json.dumps({'CodexAppAgent:42': base_entry}))
    sig.unlink()
    server._MAIL_HEALTH_CACHE.update(ts=0., data=None)
    health = server.mail_watcher_health()
    assert health['codex_app_stopped_recipients'] == [] and health['status'] == 'green'

    # UI wording never mentions terminal input for Codex App bridge stop.
    html = (Path(__file__).resolve().parents[1] / 'dashboard/index.html').read_text(encoding='utf-8')
    assert 'codex_app_stopped_recipients' in html
    assert 'Codex app bridge is not running for ' in html


def test_codex_app_active_writer_and_dead_letter_surface_in_mail_health(monkeypatch, tmp_path):
    now = int(time.time())
    agents = tmp_path / 'agents'
    agents.mkdir()
    state_path = tmp_path / 'state.json'
    state_path.write_text('{}')
    monkeypatch.setattr(server.mail_signals, 'session_names', lambda: set())
    monkeypatch.setattr(server, '_signal_agent_dirs', lambda: [str(agents)])
    monkeypatch.setattr(server, 'RUNTIME_DIR', str(tmp_path))
    monkeypatch.setattr(server, 'NOTIFY_STATE_FILE', str(state_path))
    monkeypatch.setattr(server, '_launchctl_job_running', lambda label: False)
    monkeypatch.setattr(server, '_systemd_user_unit_running', lambda label: False)
    monkeypatch.setattr(server, '_pidfile_process_running', lambda *a: (True, 1234))
    monkeypatch.setattr(server, '_mail_read', lambda _signal: None)
    monkeypatch.setattr(server, '_MAIL_HEALTH_CACHE', {'ts': 0., 'data': None})

    waiting_rec = {
        'state': 'waiting', 'last_seen_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now - 10)),
        'delivery': {'wake_status': 'wake_failed', 'last_error': 'thread_active_writer', 'dead_letter_count': 0},
    }
    dead_rec = {
        'state': 'waiting', 'last_seen_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now - 10)),
        'delivery': {'wake_status': 'dead_letter', 'last_error': 'resume_failed', 'dead_letter_count': 1},
    }
    old_dead_rec = {
        'state': 'dormant', 'last_seen_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now - 150 * 86400)),
        'delivery': {'wake_status': 'dead_letter', 'last_error': 'resume_failed', 'dead_letter_count': 1},
    }
    cleared_rec = {
        'state': 'waiting', 'last_seen_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now - 10)),
        'delivery': {'wake_status': 'idle', 'last_error': None, 'dead_letter_count': 1},
    }
    monkeypatch.setattr(server, '_codex_app_runtimes', lambda: {
        'OpenApp': waiting_rec, 'DeadApp': dead_rec, 'OldApp': old_dead_rec, 'ClearedApp': cleared_rec,
    })

    assert server._codex_app_live(waiting_rec)['live'] == 'Codex App · waiting (app open)'
    health = server.mail_watcher_health()
    assert health['codex_app_waiting_recipients'] == ['OpenApp']
    assert health['codex_app_dead_letter_recipients'] == ['DeadApp']
    assert health['status'] == 'yellow'

    html = (Path(__file__).resolve().parents[1] / 'dashboard/index.html').read_text(encoding='utf-8')
    assert 'codex_app_waiting_recipients' in html
    assert 'codex_app_dead_letter_recipients' in html
    assert 'Open in the Codex app. Mail is shown with the next message there: ' in html
    assert 'Codex app wake stopped (dead letter) for ' in html
    assert "(blocked.length||codexWaiting.length)?'mail delayed'" in html


@pytest.mark.parametrize('failure', ['timeout', 'missing-tool', 'permission'])
def test_session_measurement_failures_are_not_absence(monkeypatch, failure):
    from dashboard import mail_signals
    def fail(*args, **kwargs):
        if failure == 'timeout':
            raise subprocess.TimeoutExpired('tmux', 3)
        if failure == 'missing-tool':
            raise FileNotFoundError('tmux')
        return subprocess.CompletedProcess(args[0], 1, '', 'permission denied')
    # A tool failure is distinct from the positively absent default socket.
    # Own a short-lived fixture socket; never borrow the runner's/live server.
    with tempfile.TemporaryDirectory(prefix='r2mf-',dir='/private/tmp' if Path('/private/tmp').is_dir() else None) as name:
        base=Path(name).resolve()
        parent=base/('tmux-'+str(os.getuid()));parent.mkdir(mode=0o700)
        with socket_module.socket(socket_module.AF_UNIX) as stream:
            stream.bind(str(parent/'default'));(parent/'default').chmod(0o600)
            monkeypatch.setenv('TMUX_TMPDIR',str(base))
            monkeypatch.delenv('TMUX',raising=False)
            monkeypatch.delenv('TMUX_PANE',raising=False)
            monkeypatch.setattr(mail_signals.subprocess, 'run', fail)
            assert mail_signals.session_names() is None


def test_prune_is_opt_in_and_rechecks_sessions_and_signal_identity(tmp_path, monkeypatch):
    from dashboard import mail_signals
    signals = tmp_path / 'signals'
    agents = signals / 'projects/probe/agents'
    folder = agents / 'Absent'
    folder.mkdir(parents=True)
    old = time.time() - 2 * 86400
    def make(path):
        path.write_text('{}')
        os.utime(path, (old, old))
        return path
    target = make(folder / '1.signal')
    legacy = make(agents / 'Legacy.signal')
    live = agents / 'Alive'
    live.mkdir()
    make(live / '2.signal')
    recent = folder / '3.signal'
    recent.write_text('{}')
    outside = tmp_path / 'untouched.signal'
    make(outside)
    (folder / 'linked.signal').symlink_to(outside)
    state = tmp_path / 'runtime/notify-state.json'
    state.parent.mkdir()
    state.write_text('do not change')
    monkeypatch.setattr(mail_signals, 'session_names', lambda: {'Alive'})
    assert mail_signals.prune(signals, state.parent) == 2
    assert target.exists() and legacy.exists()
    assert mail_signals.prune(signals, state.parent, apply=True) == 2
    assert not target.exists() and not legacy.exists()
    assert (live / '2.signal').exists() and recent.exists()
    assert outside.read_text() == '{}'
    assert state.read_text() == 'do not change'
    make(target)
    answers = iter([{'Alive'}, {'Alive', 'Absent'}])
    monkeypatch.setattr(mail_signals, 'session_names', lambda: next(answers))
    assert mail_signals.prune(signals, state.parent, apply=True) == 0
    assert target.exists()
    # Refresh between inventory and the unlink recheck: preserve new content.
    def refresh():
        target.write_text('new signal')
        return {'Alive'}
    monkeypatch.setattr(mail_signals, 'session_names', refresh)
    assert mail_signals.prune(signals, state.parent, apply=True) == 0
    assert target.read_text() == 'new signal'


def test_prune_cannot_follow_symlinked_signal_ancestors(tmp_path, monkeypatch):
    from dashboard import mail_signals
    outside = tmp_path / 'outside'
    folder = outside / 'agents/Absent'
    folder.mkdir(parents=True)
    target = folder / '1.signal'
    target.write_text('{}')
    old = time.time() - 2 * 86400
    os.utime(target, (old, old))
    projects = tmp_path / 'signals/projects'
    projects.mkdir(parents=True)
    (projects / 'probe').symlink_to(outside, target_is_directory=True)
    monkeypatch.setattr(mail_signals, 'session_names', lambda: set())
    assert mail_signals.prune(projects.parent, tmp_path / 'runtime', apply=True) == 0
    assert target.exists()
    (tmp_path / 'alias').symlink_to(projects.parent, target_is_directory=True)
    with pytest.raises(ValueError, match='symlink'):
        mail_signals.prune(tmp_path / 'alias', tmp_path / 'runtime', apply=True)


@pytest.mark.parametrize('diagnostic', ['no server running on /tmp/fixture-socket', 'no sessions', 'error connecting to /tmp/fixture-socket (No such file or directory)'])
def test_known_absent_server_means_no_sessions(monkeypatch, diagnostic):
    from dashboard import mail_signals
    # Exercise the shared consumer rather than duplicating its classification
    # in an HTTP/dashboard double.
    with tempfile.TemporaryDirectory(prefix='absent-health-', dir='/private/tmp' if Path('/private/tmp').is_dir() else None) as name:
        base = Path(name).resolve()
        parent = base / ('tmux-' + str(os.getuid()))
        parent.mkdir(mode=0o700)
        with socket_module.socket(socket_module.AF_UNIX) as stream:
            stream.bind(str(parent / 'default'))
            (parent / 'default').chmod(0o600)
            monkeypatch.setenv('TMUX_TMPDIR', str(base))
            monkeypatch.delenv('TMUX', raising=False)
            monkeypatch.delenv('TMUX_PANE', raising=False)
            monkeypatch.setattr(mail_signals.subprocess, 'run', lambda argv, **kw:
                                subprocess.CompletedProcess(argv, 1, '', diagnostic))
            assert mail_signals.session_names() == set()


def test_legacy_signals_and_exact_session_names(tmp_path, monkeypatch):
    from dashboard import mail_signals
    agents = tmp_path / 'agents'
    agents.mkdir()
    path = agents / 'Recipient.signal'
    path.write_text('{}')
    old = time.time() - 2 * 86400
    os.utime(path, (old, old))
    monkeypatch.setattr(mail_signals, 'session_names', lambda: {'RecipientLonger'})
    assert mail_signals.counts([str(agents)], str(tmp_path / 'runtime'), time.time())['orphan_signal_count'] == 1
    monkeypatch.setattr(mail_signals, 'session_names', lambda: {'Recipient'})
    assert mail_signals.counts([str(agents)], str(tmp_path / 'runtime'), time.time())['actionable_signal_count'] == 1


def test_refresh_during_session_recheck_preserves_signal(tmp_path, monkeypatch):
    from dashboard import mail_signals
    signals = tmp_path / 'signals'
    folder = signals / 'projects/probe/agents/Absent'
    folder.mkdir(parents=True)
    path = folder / '1.signal'
    path.write_text('{}')
    old = time.time() - 2 * 86400
    os.utime(path, (old, old))
    calls = 0
    def sessions():
        nonlocal calls
        calls += 1
        if calls == 2:
            path.write_text('refreshed during tmux probe')
        return set()
    monkeypatch.setattr(mail_signals, 'session_names', sessions)
    assert mail_signals.prune(signals, tmp_path / 'runtime', apply=True) == 0
    assert path.read_text() == 'refreshed during tmux probe'


def test_cleanup_cli_uses_installed_environment_and_defaults_to_preview(tmp_path):
    import sys
    home = tmp_path / 'home'
    helper = home / '.agentstack/dashboard/mail_signals.py'
    helper.parent.mkdir(parents=True)
    shutil.copyfile(ROOT / 'dashboard/mail_signals.py', helper)
    copy_client_library(home / '.agentstack')
    signals = home / 'configured-signals'
    folder = signals / 'projects/probe/agents/Absent'
    folder.mkdir(parents=True)
    path = folder / '1.signal'
    path.write_text('{}')
    old = time.time() - 2 * 86400
    os.utime(path, (old, old))
    commands = tmp_path / 'commands'
    commands.mkdir()
    tmux = commands / 'tmux'
    tmux.write_text('#!/bin/sh\necho "no server running on fixture" >&2\nexit 1\n')
    tmux.chmod(0o755)
    private_tmux = home / 'private-tmux'; private_tmux.mkdir(mode=0o700)
    env = {'HOME': str(home), 'PATH': str(commands) + ':' + os.environ['PATH'],
           'TMUX_TMPDIR': str(private_tmux),
           'AGENTSTACK_SIGNALS_DIR': '~/configured-signals', 'AGENTSTACK_RUNTIME_DIR': '~/runtime'}
    preview = subprocess.run([sys.executable, str(helper)], env=env, capture_output=True, text=True, timeout=10)
    assert preview.returncode == 0, preview.stderr
    assert '1 signals eligible' in preview.stdout
    assert path.exists()
    applied = subprocess.run([sys.executable, str(helper), '--prune'], env=env, capture_output=True, text=True, timeout=10)
    assert applied.returncode == 0, applied.stderr
    assert '1 signals removed' in applied.stdout
    assert not path.exists()


def test_repeated_unconfirmed_drafts_are_reported_and_told_once(tmp_path, monkeypatch):
    now = int(time.time())
    agents = tmp_path / 'agents'
    pending = agents / 'FixtureChild' / '7.signal'
    pending.parent.mkdir(parents=True)
    pending.write_text('{}')
    state_path = tmp_path / 'notify-state.json'
    entry = {
        'agent': 'FixtureChild', 'msg_key': '7', 'last_result': 'submit_failed',
        'last_attempt_epoch': now - 5, 'editor_blocked_since_epoch': now - 90,
        'wait_count': 3, 'wait_reason': 'input_not_found',
    }
    state_path.write_text(json.dumps({'FixtureChild:7': entry}))
    session = dict(server_pid='100', pane_pid=200, created=1, session_id='$1')
    monkeypatch.setattr(server, 'NOTIFY_STATE_FILE', str(state_path))
    monkeypatch.setattr(server, '_signal_agent_dirs', lambda: [str(agents)])
    monkeypatch.setattr(server, '_MAIL_HEALTH_CACHE', {'ts': 0., 'data': None})
    monkeypatch.setattr(server, '_launchctl_job_running', lambda _: False)
    monkeypatch.setattr(server, '_systemd_user_unit_running', lambda _: False)
    monkeypatch.setattr(server, '_pidfile_process_running', lambda *_: (True, 100))
    monkeypatch.setattr(server.mail_signals, 'session_names', lambda: {'FixtureChild'})
    monkeypatch.setattr(server, 'tmux_state', lambda: {'FixtureChild': session})
    monkeypatch.setattr(server, '_stall_parent', lambda *_: 'FixtureParent')
    monkeypatch.setattr(server, '_resume_registration', lambda *_:
                        dict(agent_id=37, project_key='fixture', program='claude-code'))
    alerts = []
    monkeypatch.setattr(server, '_child_observation_mail', lambda row, subject, body, **kw:
                        alerts.append(subject) or 'sent')
    health = server.mail_watcher_health()
    assert health['stalled_recipients'] == ['FixtureChild']
    assert health['status'] == 'yellow'
    # One message per unresolved episode, even as the watcher keeps retrying.
    server._scan_stuck_mail_drafts()
    server._scan_stuck_mail_drafts()
    assert len(alerts) == 1
    assert alerts[0].startswith('FixtureChild')
    assert server.mail_signals.read_notification_state(state_path)['FixtureChild:7']['stalled_alert_since'] == now - 90
    # A subsequent retry of the same episode does not repeat the message.
    stored = server.mail_signals.read_notification_state(state_path)
    stored['FixtureChild:7'].update(wait_count=4, last_attempt_epoch=now)
    state_path.write_text(json.dumps(stored))
    server._scan_stuck_mail_drafts()
    assert len(alerts) == 1
    # A successful delivery ends the episode.
    stored['FixtureChild:7'].update(last_result='success', wait_count=0)
    state_path.write_text(json.dumps(stored))
    assert list(server.mail_signals.stalled_attempts(
        server.mail_signals.inventory([str(agents)]),
        server.mail_signals.read_notification_state(state_path), now + 1)) == []


def _stalled_fixture(tmp_path, monkeypatch, entries, *, read='unread'):
    now = int(time.time())
    agents = tmp_path / 'agents'
    session = dict(server_pid='100', pane_pid=200, created=1, session_id='$1')
    state = {}
    for key, (msg, since, reason) in entries.items():
        folder = agents / 'FixtureChild'
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f'{msg}.signal').write_text('{}')
        state[key] = {
            'agent': 'FixtureChild', 'msg_key': str(msg), 'last_result': 'submit_failed',
            'last_attempt_epoch': now - 5, 'editor_blocked_since_epoch': now - since,
            'wait_count': 3, 'wait_reason': reason,
        }
    state_path = tmp_path / 'notify-state.json'
    state_path.write_text(json.dumps(state))
    monkeypatch.setattr(server, 'NOTIFY_STATE_FILE', str(state_path))
    monkeypatch.setattr(server, '_signal_agent_dirs', lambda: [str(agents)])
    monkeypatch.setattr(server, '_MAIL_HEALTH_CACHE', {'ts': 0., 'data': None})
    monkeypatch.setattr(server, '_launchctl_job_running', lambda _: False)
    monkeypatch.setattr(server, '_systemd_user_unit_running', lambda _: False)
    monkeypatch.setattr(server, '_pidfile_process_running', lambda *_: (True, 100))
    monkeypatch.setattr(server.mail_signals, 'session_names', lambda: {'FixtureChild'})
    monkeypatch.setattr(server, 'tmux_state', lambda: {'FixtureChild': session})
    monkeypatch.setattr(server, '_stall_parent', lambda *_: 'FixtureParent')
    monkeypatch.setattr(server, '_resume_registration', lambda *_:
                        dict(agent_id=37, project_key='fixture', program='claude-code'))
    monkeypatch.setattr(server, '_mail_read', lambda signal: read)
    alerts = []
    monkeypatch.setattr(server, '_child_observation_mail', lambda row, subject, body, **kw:
                        alerts.append((subject, body)) or 'sent')
    return now, state_path, alerts


def test_a_read_notification_does_not_produce_a_stalled_notice(tmp_path, monkeypatch):
    _now, _state, alerts = _stalled_fixture(
        tmp_path, monkeypatch, {'FixtureChild:7': (7, 90, 'prior_delivery_unconfirmed')},
        read='read')
    server._scan_stuck_mail_drafts()
    assert alerts == []
    assert server.mail_watcher_health()['stalled_recipients'] == []


def test_two_unconfirmed_notifications_for_one_recipient_notify_once(tmp_path, monkeypatch):
    now, state_path, alerts = _stalled_fixture(tmp_path, monkeypatch, {
        'FixtureChild:7': (7, 90, 'prior_delivery_unconfirmed'),
        'FixtureChild:8': (8, 30, 'prior_delivery_unconfirmed'),
    })
    monkeypatch.setattr(server.time, 'time', lambda: now)
    server._scan_stuck_mail_drafts()
    server._scan_stuck_mail_drafts()
    assert len(alerts) == 1
    subject, body = alerts[0]
    assert subject.startswith('FixtureChild') and '届いたか確かめられません' in subject
    assert '入力欄に残' not in subject and '未送信' not in subject
    assert '入力欄は空です' in body
    state = server.mail_signals.read_notification_state(state_path)
    assert state['FixtureChild:7']['stalled_alert_since'] == now - 90
    assert state['FixtureChild:8']['stalled_alert_since'] == now - 90
    # Resolving one of the two must not restart the episode for the other.
    state['FixtureChild:7'].update(last_result='success', wait_count=0)
    state_path.write_text(json.dumps(state))
    server._scan_stuck_mail_drafts()
    assert len(alerts) == 1
    # A new failure after everything cleared is a new episode.
    state['FixtureChild:8'].update(last_result='success', wait_count=0, last_success_epoch=now)
    (agents := state_path.parent / 'agents' / 'FixtureChild')
    (agents / '9.signal').write_text('{}')
    state['FixtureChild:9'] = {
        'agent': 'FixtureChild', 'msg_key': '9', 'last_result': 'submit_failed',
        'last_attempt_epoch': now, 'editor_blocked_since_epoch': now,
        'wait_count': 3, 'wait_reason': 'prior_delivery_unconfirmed',
    }
    state_path.write_text(json.dumps(state))
    now_later = now + 1
    monkeypatch.setattr(server.time, 'time', lambda: now_later)
    server._MAIL_HEALTH_CACHE.update(ts=0., data=None)
    server._scan_stuck_mail_drafts()
    assert len(alerts) == 2


@pytest.mark.parametrize('ended', ['signal_gone', 'read'])
def test_a_finished_notification_does_not_silence_the_next_stall(tmp_path, monkeypatch, ended):
    """The recipient fetched the old Mail itself, so the watcher never recorded success."""
    now, state_path, alerts = _stalled_fixture(tmp_path, monkeypatch, {
        'FixtureChild:7': (7, 86400, 'input_not_found'),
        'FixtureChild:8': (8, 90, 'input_not_found'),
    })
    state = json.loads(state_path.read_text())
    state['FixtureChild:7'].update(last_attempt_epoch=now - 86000, stalled_alert_since=now - 86400)
    state_path.write_text(json.dumps(state))
    if ended == 'signal_gone':
        (tmp_path / 'agents/FixtureChild/7.signal').unlink()
    else:
        monkeypatch.setattr(server, '_mail_read', lambda signal: 'read' if signal.message_key == '7' else 'unread')
    server._scan_stuck_mail_drafts()
    server._scan_stuck_mail_drafts()
    assert len(alerts) == 1


@pytest.mark.parametrize('parent', ['FixtureParent', ''])
def test_a_later_notification_joins_the_reported_stall(tmp_path, monkeypatch, parent):
    """Reading only the first Mail must not report the same stop again."""
    now, state_path, alerts = _stalled_fixture(
        tmp_path, monkeypatch, {'FixtureChild:7': (7, 90, 'editor_not_empty')})
    if not parent:
        monkeypatch.setattr(server, '_stall_parent', lambda *_: '')
        monkeypatch.setattr(server, '_notify_stuck_mail_operator', lambda name: 'desktop_unavailable')
        monkeypatch.setattr(server, '_sticker_rpc', lambda *a, **fields: alerts.append(fields) or ('shown', True))
    server._scan_stuck_mail_drafts()
    assert len(alerts) == 1
    state = json.loads(state_path.read_text())
    state['FixtureChild:8'] = dict(state['FixtureChild:7'], msg_key='8', editor_blocked_since_epoch=now - 60)
    del state['FixtureChild:8']['stalled_alert_since']
    state_path.write_text(json.dumps(state))
    (tmp_path / 'agents/FixtureChild/8.signal').write_text('{}')
    server._scan_stuck_mail_drafts()
    (tmp_path / 'agents/FixtureChild/7.signal').unlink()
    server._scan_stuck_mail_drafts()
    assert len(alerts) == 1


@pytest.mark.parametrize('desktop', ['desktop_unavailable', 'desktop', 'desktop_unknown'])
def test_parentless_stall_shows_one_sticker_retries_it_and_closes_it(tmp_path, monkeypatch, caplog, desktop):
    """Even a successful desktop notification can disappear while the operator sleeps."""
    now, state_path, mails = _stalled_fixture(
        tmp_path, monkeypatch, {'FixtureChild:7': (7, 90, 'editor_not_empty')})
    monkeypatch.setattr(server, '_stall_parent', lambda *_: '')
    monkeypatch.setattr(server, '_project_key', lambda: 'fixture')
    notifications = []
    monkeypatch.setattr(server, '_notify_stuck_mail_operator', lambda name: notifications.append(name) or desktop)
    calls, answers = [], ['sender_unavailable', 'app_offline', 'shown']
    closing = iter(['unconfirmed', 'closed'])

    def rpc(project, name, request, timeout, **fields):
        assert (project, name) == ('fixture', 'FixtureChild')
        calls.append((request, fields))
        return (next(closing) if fields.get('close') else answers.pop(0)), True

    monkeypatch.setattr(server, '_sticker_rpc', rpc)

    def scan(at, **changes):
        stored = server.mail_signals.read_notification_state(state_path)
        stored['FixtureChild:7'].update(last_attempt_epoch=at, **changes)
        state_path.write_text(json.dumps(stored))
        monkeypatch.setattr(server.time, 'time', lambda: at)
        server._scan_stuck_mail_drafts()

    # Not shown yet: try again after a minute, always as the same sticker.
    for at, count in ((now, 1), (now + 59, 1), (now + 60, 2), (now + 119, 2), (now + 120, 3),
                      (now + 200, 3), (now + 900, 3)):
        scan(at)
        assert len(calls) == count, at - now
    assert len({request for request, _ in calls}) == 1 and not mails
    if desktop != 'desktop_unavailable':
        assert notifications == ['FixtureChild']
    fields = calls[0][1]
    assert 'FixtureChild' in fields['question'] and len(fields['question']) <= 120
    assert '入力欄' in fields['detail'] and len(fields['detail']) <= 240
    assert f'FixtureChild: parent_unverified/{desktop}/shown' in caplog.text

    # Delivered again: close it, repeating a close whose result was lost.
    scan(now + 910, last_result='success', last_success_epoch=now + 910)
    scan(now + 920)
    scan(now + 930)
    assert [f.get('close') for _, f in calls[3:]] == [True, True]
    assert calls[-1][0] == calls[0][0]

    # The next stop is a new notice.
    answers.append('shown')
    scan(now + 1200, last_result='submit_deferred', editor_blocked_since_epoch=now + 1100,
         stalled_alert_since=None, wait_count=3)
    assert len(calls) == 6 and calls[-1][0] != calls[0][0]


def test_reading_the_inbox_does_not_close_the_stuck_sticker_at_once(tmp_path, monkeypatch):
    """fetch_inbox empties the queue while the draft may still be in the editor."""
    now, _state, _mails = _stalled_fixture(
        tmp_path, monkeypatch, {'FixtureChild:7': (7, 90, 'editor_not_empty')})
    monkeypatch.setattr(server, '_stall_parent', lambda *_: '')
    monkeypatch.setattr(server, '_notify_stuck_mail_operator', lambda name: 'desktop_unavailable')
    closes = []
    monkeypatch.setattr(server, '_sticker_rpc', lambda *a, **fields:
                        (closes.append(1) or 'closed', True) if fields.get('close') else ('shown', True))
    server._scan_stuck_mail_drafts()
    for signal in tmp_path.rglob('*.signal'):
        signal.unlink()
    ttl = server.mail_signals.STALLED_OBSERVATION_TTL
    for at, count in ((now + 10, 0), (now + ttl, 0), (now + ttl + 1, 1)):
        monkeypatch.setattr(server.time, 'time', lambda: at)
        server._scan_stuck_mail_drafts()
        assert len(closes) == count


def _sticker_fixture(tmp_path, monkeypatch):
    now, state_path, _mails = _stalled_fixture(
        tmp_path, monkeypatch, {'FixtureChild:7': (7, 90, 'editor_not_empty')})
    monkeypatch.setattr(server, '_stall_parent', lambda *_: '')
    monkeypatch.setattr(server, '_notify_stuck_mail_operator', lambda name: 'desktop_unavailable')
    monkeypatch.setattr(server.time, 'time', lambda: now)
    calls = []
    monkeypatch.setattr(server, '_sticker_rpc', lambda project, name, request, timeout, **fields:
                        calls.append((request, bool(fields.get('close'))))
                        or ('closed' if fields.get('close') else 'shown', True))
    return now, state_path, calls


def test_one_failed_tmux_read_does_not_close_the_stuck_sticker(tmp_path, monkeypatch):
    now, _state, calls = _sticker_fixture(tmp_path, monkeypatch)
    server._scan_stuck_mail_drafts()
    sessions = server.tmux_state
    monkeypatch.setattr(server, 'tmux_state', lambda: {})  # Also what a failed read returns.
    server._scan_stuck_mail_drafts()
    monkeypatch.setattr(server, 'tmux_state', sessions)
    server._scan_stuck_mail_drafts()
    assert [closed for _, closed in calls] == [False]
    # A session that really ended closes its sticker after the usual wait.
    monkeypatch.setattr(server, 'tmux_state', lambda: {})
    monkeypatch.setattr(server.time, 'time', lambda: now + server.mail_signals.STALLED_OBSERVATION_TTL + 1)
    server._scan_stuck_mail_drafts()
    assert [closed for _, closed in calls] == [False, True]


@pytest.mark.parametrize('delivered', [False, True])
def test_a_dashboard_stopped_while_sending_finishes_the_notice_later(tmp_path, monkeypatch, delivered):
    now, state_path, calls = _sticker_fixture(tmp_path, monkeypatch)
    show = server._sticker_rpc

    def stopped(*args, **fields):
        show(*args, **fields)
        raise SystemExit  # Shown, but the result was never written down.

    monkeypatch.setattr(server, '_sticker_rpc', stopped)
    with pytest.raises(SystemExit):
        server._scan_stuck_mail_drafts()
    monkeypatch.setattr(server, '_sticker_rpc', show)
    if delivered:
        state = json.loads(state_path.read_text())
        state['FixtureChild:7'].update(last_result='success', wait_count=0, last_success_epoch=now)
        state_path.write_text(json.dumps(state))
    monkeypatch.setattr(server.time, 'time', lambda: now + 60)
    server._scan_stuck_mail_drafts()
    assert [closed for _, closed in calls] == [False, delivered]
    assert calls[0][0] == calls[1][0]


def test_a_closed_notice_leaves_the_idle_scan_cheap(tmp_path, monkeypatch):
    now, state_path, alerts = _stalled_fixture(
        tmp_path, monkeypatch, {'FixtureChild:7': (7, 90, 'editor_not_empty')})
    server._scan_stuck_mail_drafts()
    assert len(alerts) == 1
    state = json.loads(state_path.read_text())
    state['FixtureChild:7'].update(last_result='success', wait_count=0, last_success_epoch=now)
    state_path.write_text(json.dumps(state))
    inventory, scans = server.mail_signals.inventory, []
    monkeypatch.setattr(server.mail_signals, 'inventory', lambda *a: scans.append(1) or inventory(*a))
    server._scan_stuck_mail_drafts()  # Closes the notice.
    assert len(scans) == 1
    server._scan_stuck_mail_drafts()
    assert len(scans) == 1


def test_busy_editor_does_not_imply_a_pasted_notice(tmp_path, monkeypatch):
    _, _, alerts = _stalled_fixture(
        tmp_path, monkeypatch, {'FixtureChild:7': (7, 90, 'editor_not_empty')})
    server._scan_stuck_mail_drafts()
    (subject, body), = alerts
    assert '残' not in subject + body
    assert '選択画面' in body and 'Approaching rate limits' in body and 'Esc' in body


def test_a_visible_draft_keeps_the_draft_wording(tmp_path, monkeypatch):
    _now, _state, alerts = _stalled_fixture(
        tmp_path, monkeypatch, {'FixtureChild:7': (7, 90, 'draft_not_confirmed')})
    server._scan_stuck_mail_drafts()
    assert len(alerts) == 1
    subject, body = alerts[0]
    assert '未送信' in subject and '入力欄は空です' not in body
    assert '入力欄に残ったまま' in body


def test_a_notice_that_does_not_fit_is_reported_once_with_fit_wording(tmp_path, monkeypatch):
    _now, _state, alerts = _stalled_fixture(
        tmp_path, monkeypatch, {'FixtureChild:7': (7, 90, 'notice_will_not_fit')})
    server._scan_stuck_mail_drafts()
    server._scan_stuck_mail_drafts()
    assert len(alerts) == 1
    subject, body = alerts[0]
    assert '収まらず' in subject and '未送信' not in subject
    assert 'notice_will_not_fit' in body and '入力欄に収まらず' in body
    assert '入力欄は空です' not in body


def test_input_not_found_reports_truthful_no_input_wording_once(tmp_path, monkeypatch):
    monkeypatch.setattr(server, '_human_wait_screen_state', {})
    now, state_path, alerts = _stalled_fixture(
        tmp_path, monkeypatch, {'FixtureChild:7': (7, 90, 'input_not_found')})
    # High wait_count must not leak as a noisy retry count; show stop start time instead.
    stored = server.mail_signals.read_notification_state(state_path)
    stored['FixtureChild:7']['wait_count'] = 5483
    state_path.write_text(json.dumps(stored))
    server._scan_stuck_mail_drafts()
    server._scan_stuck_mail_drafts()
    assert len(alerts) == 1
    subject, body = alerts[0]
    assert '入力欄が開かず' in subject and '未送信' not in subject
    assert 'input_not_found' in body and '入力欄が見つからない' in body
    assert '入力欄は空です' not in body
    assert '停止開始:' in body and '5483' not in body and '回。' not in body
    expected_since = server.datetime.fromtimestamp(now - 90).astimezone().isoformat(timespec='seconds')
    assert expected_since in body


def test_recognized_human_wait_defers_no_input_and_never_silences_unknown_screens(tmp_path, monkeypatch):
    from dashboard import human_wait

    monkeypatch.setattr(server, '_human_wait_screen_state', {})
    now, state_path, alerts = _stalled_fixture(
        tmp_path, monkeypatch, {'FixtureChild:7': (7, 73, 'input_not_found')})
    gen = '1:$1:200:100'
    approval = human_wait.Screen('approval', ('tab to amend · esc to cancel',))

    # 1. While human_wait recognizes the screen, no_input stays silent (no 73s alert, no claim).
    server._record_human_wait_screens([dict(name='FixtureChild', parent='FixtureParent',
                                            generation=gen, human_wait=approval)], now=now)
    server._scan_stuck_mail_drafts()
    assert alerts == []
    assert 'stalled_alert_since' not in server.mail_signals.read_notification_state(state_path)['FixtureChild:7']

    # 2. If the approval clears (Esc/Yes) before the watcher's next retry, stale pre-clear
    # input_not_found attempts must not trigger a spurious alert.
    server._record_human_wait_screens([dict(name='FixtureChild', parent='FixtureParent',
                                            generation=gen, human_wait='clear')], now=now + 10)
    server._scan_stuck_mail_drafts()
    assert alerts == []

    # 3. If the child is actually stuck on an unrecognized screen (human_wait=None) and the
    # watcher fails again after clear, no_input fires so neither detector is silent.
    stored = server.mail_signals.read_notification_state(state_path)
    stored['FixtureChild:7'].update(last_attempt_epoch=now + 15, wait_count=4)
    state_path.write_text(json.dumps(stored))
    monkeypatch.setattr(server.time, 'time', lambda: now + 20)
    server._record_human_wait_screens([dict(name='FixtureChild', parent='FixtureParent',
                                            generation=gen, human_wait=None)], now=now + 20)
    server._scan_stuck_mail_drafts()
    assert len(alerts) == 1
    assert '入力欄が開かず' in alerts[0][0]


def test_recognized_human_wait_never_suppresses_draft_or_new_generation(tmp_path, monkeypatch):
    from dashboard import human_wait

    monkeypatch.setattr(server, '_human_wait_screen_state', {})
    now, _state_path, alerts = _stalled_fixture(
        tmp_path, monkeypatch, {'FixtureChild:7': (7, 90, 'draft_not_confirmed')})
    approval = human_wait.Screen('approval', ('tab to amend · esc to cancel',))
    server._record_human_wait_screens([dict(name='FixtureChild', parent='FixtureParent',
                                            generation='1:$1:200:100', human_wait=approval)], now=now)
    server._scan_stuck_mail_drafts()
    assert len(alerts) == 1 and '未送信' in alerts[0][0]

    # Generation mismatch must never suppress no_input either.
    monkeypatch.setattr(server, '_human_wait_screen_state', {})
    now2, _state_path2, alerts2 = _stalled_fixture(
        tmp_path / 'gen', monkeypatch, {'FixtureChild:7': (7, 90, 'input_not_found')})
    server._record_human_wait_screens([dict(name='FixtureChild', parent='FixtureParent',
                                            generation='999:$9:200:100', human_wait=approval)], now=now2)
    server._scan_stuck_mail_drafts()
    assert len(alerts2) == 1 and '入力欄が開かず' in alerts2[0][0]


def test_parentless_recognized_confirmation_defers_no_input_but_quota_and_unknown_do_not(tmp_path, monkeypatch):
    from dashboard import human_wait
    monkeypatch.setattr(server, '_sticker_rpc', lambda *a, **kw: ('shown', True))

    monkeypatch.setattr(server, '_human_wait_screen_state', {})
    now, state_path, _alerts = _stalled_fixture(
        tmp_path, monkeypatch, {'FixtureChild:7': (7, 73, 'input_not_found')})
    monkeypatch.setattr(server, '_stall_parent', lambda *_: '')
    desktop = []
    monkeypatch.setattr(server, '_notify_stuck_mail_operator', lambda name: desktop.append(name) or 'desktop')
    gen = '1:$1:200:100'
    approval = human_wait.Screen('approval', ('tab to amend · esc to cancel',))
    quota = human_wait.Screen('quota_limit', ('Antigravity CLI quota limit reached',))

    # Parentless approval is handled by the sticker path -> defer no_input desktop notice.
    server._record_human_wait_screens([dict(name='FixtureChild', parent='',
                                            generation=gen, human_wait=approval)], now=now)
    server._scan_stuck_mail_drafts()
    assert desktop == []
    assert 'stalled_alert_since' not in server.mail_signals.read_notification_state(state_path)['FixtureChild:7']

    # Parentless quota_limit does NOT open a sticker -> once a new attempt fails, no_input fires.
    stored = server.mail_signals.read_notification_state(state_path)
    stored['FixtureChild:7'].update(last_attempt_epoch=now + 15, wait_count=4)
    state_path.write_text(json.dumps(stored))
    monkeypatch.setattr(server.time, 'time', lambda: now + 20)
    server._record_human_wait_screens([dict(name='FixtureChild', parent='',
                                            generation=gen, human_wait=quota)], now=now + 10)
    server._scan_stuck_mail_drafts()
    assert desktop == ['FixtureChild']

    # Unrecognized screen (None) from the start on a parentless agent also fires no_input.
    monkeypatch.setattr(server, '_human_wait_screen_state', {})
    now2, _state_path2, _alerts2 = _stalled_fixture(
        tmp_path / 'unknown', monkeypatch, {'FixtureChild:7': (7, 90, 'input_not_found')})
    monkeypatch.setattr(server, '_stall_parent', lambda *_: '')
    desktop2 = []
    monkeypatch.setattr(server, '_notify_stuck_mail_operator', lambda name: desktop2.append(name) or 'desktop')
    server._record_human_wait_screens([dict(name='FixtureChild', parent='',
                                            generation=gen, human_wait=None)], now=now2)
    server._scan_stuck_mail_drafts()
    assert desktop2 == ['FixtureChild']
