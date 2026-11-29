"""The Mail watcher's delivery cache must stay finite without losing mail.

``notify-state.json`` records one row per (agent, message) delivery attempt.
Rows are what stop the watcher injecting the same notification twice, so a row
may only be dropped once no signal file can deliver that message again. These
tests lift the real ``state_mark_result`` function out of the watcher and run
it against a temporary runtime, exactly as the delivery workers do.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import threading
import time

import pytest

ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / 'hooks' / 'watch_agent_mail_signals.sh').read_text(encoding='utf-8')


def function(name: str) -> str:
    match = re.search(rf'^{name}\(\) \{{\n.*?^\}}\n', SOURCE, re.MULTILINE | re.DOTALL)
    assert match, f'{name}() not found in the watcher'
    return match.group()


def state_mark_result(root: Path, agent='Fresh', key='1', *, retention=604800,
                      maximum=20000, signals_dir: Path | None = None) -> subprocess.CompletedProcess:
    script = 'set -euo pipefail\n' + function('state_mark_result') + f'''
STATE_FILE={shlex.quote(str(root / 'runtime/notify-state.json'))}
STATE_DIR={shlex.quote(str(root / 'runtime'))}
SIGNALS_DIR={shlex.quote(str(signals_dir or root / 'signals'))}
SCAN_INTERVAL=30
RETRY_COOLDOWN=30
NOTIFY_STATE_RETENTION={int(retention)}
NOTIFY_STATE_MAX_ENTRIES={int(maximum)}
state_mark_result {shlex.quote(agent)} {shlex.quote(key)} success watcher
'''
    return subprocess.run(['/bin/bash', '-c', script], capture_output=True, text=True, timeout=30)


def row(agent: str, key: str, attempt: int, result: str = 'success') -> dict:
    return {'agent': agent, 'msg_key': key, 'last_result': result,
            'last_attempt_epoch': attempt, 'last_attempt_ts': 'fixture', 'source': 'watcher'}


def write_state(root: Path, data: dict) -> None:
    runtime = root / 'runtime'
    runtime.mkdir(parents=True, exist_ok=True)
    (runtime / 'notify-state.json').write_text(json.dumps(data), encoding='utf-8')


def read_state(root: Path) -> dict:
    return json.loads((root / 'runtime/notify-state.json').read_text(encoding='utf-8'))


def signal_payload(agent: str, key: str | None, *, metadata: bool = True) -> dict:
    """The two shapes ``emit_notification_signal`` actually writes.

    With metadata, ``message.id`` is the key. With
    ``AGENTSTACK_MAIL_NOTIFICATIONS_INCLUDE_METADATA=false`` the producer
    writes no ``message`` object at all, while the file name is still the
    message id; the watcher then keys it from the file identity.
    """
    payload = {'timestamp': '2026-11-29T00:00:00+00:00',
               'project': 'fixture', 'agent': agent}
    if metadata:
        payload['message'] = {
            'id': key, 'from': 'FixtureSender', 'subject': 'fixture',
            'importance': 'normal',
        }
    return payload


def write_signal(root: Path, agent: str, key: str | None = None, *,
                 metadata: bool = True) -> Path:
    agents = root / 'signals/projects/fixture/agents'
    if key is None:
        agents.mkdir(parents=True, exist_ok=True)
        path = agents / f'{agent}.signal'
    else:
        path = agents / agent / f'{key}.signal'
        path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(signal_payload(agent, key, metadata=metadata), indent=2),
                    encoding='utf-8')
    return path


def watcher_key(path: Path) -> str:
    """Return the key the real reader hands to the delivery code."""
    script = function('read_signal_meta') + f'\nread_signal_meta {shlex.quote(str(path))}\n'
    result = subprocess.run(['/bin/bash', '-c', script], cwd=ROOT,
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()[9]


@pytest.fixture
def cache_root(tmp_path: Path) -> Path:
    root = tmp_path / 'cache'
    root.mkdir()
    # A real install always has a signals tree; its presence is what lets the
    # watcher prove that a missing signal means "nothing can deliver this".
    (root / 'signals').mkdir()
    return root


def test_spent_rows_are_pruned_but_rows_with_a_live_signal_are_kept(cache_root):
    write_signal(cache_root, 'Keep', '9')
    write_signal(cache_root, 'Legacy')
    old = int(time.time()) - 30 * 86400
    recent = int(time.time()) - 60
    write_state(cache_root, {
        'Keep:9': row('Keep', '9', old),
        'Legacy:4': row('Legacy', '4', old),
        'Gone:1': row('Gone', '1', old),
        'Absent:2': row('Absent', '2', old, 'session_not_found') | {'terminal': True},
        'Recent:3': row('Recent', '3', recent),
        'OldFailure:5': row('OldFailure', '5', old, 'submit_failed'),
        'Malformed': {'last_result': 'success', 'last_attempt_epoch': old},
    })

    result = state_mark_result(cache_root)
    assert result.returncode == 0, result.stderr
    state = read_state(cache_root)

    # A signal can still deliver Keep:9 and every Legacy row (legacy single-file
    # layout), so those rows must survive even though they are old.
    assert {'Keep:9', 'Legacy:4'} <= set(state)
    assert 'Recent:3' in state
    assert 'Malformed' in state
    assert not {'Gone:1', 'Absent:2', 'OldFailure:5'} & set(state)
    assert state['Fresh:1']['last_result'] == 'success'


def test_the_retention_window_is_honoured(cache_root):
    recent = int(time.time()) - 100
    write_state(cache_root, {
        'Within:1': row('Within', '1', recent),
        'Outside:2': row('Outside', '2', recent - 200),
    })
    assert state_mark_result(cache_root, 'Fresh', '1', retention=150).returncode == 0
    state = read_state(cache_root)
    assert 'Within:1' in state
    assert 'Outside:2' not in state


def test_a_row_with_a_live_signal_still_blocks_redelivery(cache_root):
    signal = write_signal(cache_root, 'Keep', '9')
    old = int(time.time()) - 30 * 86400
    write_state(cache_root, {'Keep:9': row('Keep', '9', old)})

    assert state_mark_result(cache_root, 'Other', '2').returncode == 0
    assert 'Keep:9' in read_state(cache_root)

    script = ('set -euo pipefail\n' + function('state_should_attempt')
              + f'STATE_FILE={shlex.quote(str(cache_root / "runtime/notify-state.json"))}\n'
              + 'state_should_attempt Keep 9\n')
    result = subprocess.run(['/bin/bash', '-c', script], capture_output=True, text=True, timeout=10)
    assert result.returncode == 1, 'a live signal was made eligible for a second notification'
    assert signal.exists()


def test_an_unknown_signal_layout_keeps_rows_instead_of_guessing(cache_root):
    odd = cache_root / 'signals/odd/9.signal'
    odd.parent.mkdir(parents=True)
    odd.write_text('{}', encoding='utf-8')
    old = int(time.time()) - 30 * 86400
    write_state(cache_root, {'Gone:1': row('Gone', '1', old)})

    assert state_mark_result(cache_root).returncode == 0
    # Absence cannot be proven while a layout the watcher does not understand
    # contains signals, so the row is retained.
    assert 'Gone:1' in read_state(cache_root)


def test_the_cap_evicts_the_oldest_spent_rows_but_never_live_ones(cache_root):
    # All spent rows are younger than the retention window, so only the cap
    # can remove them.
    base = int(time.time()) - 10_000
    state = {}
    for number in range(5):
        write_signal(cache_root, f'Live{number}', '1')
        state[f'Live{number}:1'] = row(f'Live{number}', '1', base)
    for number in range(20):
        state[f'Dead{number}:1'] = row(f'Dead{number}', '1', base + number)
    write_state(cache_root, state)

    assert state_mark_result(cache_root, maximum=10).returncode == 0
    kept = read_state(cache_root)
    assert len(kept) == 10
    assert all(f'Live{number}:1' in kept for number in range(5))
    assert 'Fresh:1' in kept
    # With five live rows and the new row, four spent rows fit: the newest.
    assert {f'Dead{number}:1' for number in range(16, 20)} <= set(kept)
    assert not {f'Dead{number}:1' for number in range(0, 16)} & set(kept)


def test_the_cap_never_drops_a_row_whose_signal_still_exists(cache_root):
    old = int(time.time()) - 30 * 86400
    state = {}
    for number in range(5):
        write_signal(cache_root, f'Live{number}', '1')
        state[f'Live{number}:1'] = row(f'Live{number}', '1', old)
    write_state(cache_root, state)

    assert state_mark_result(cache_root, maximum=2).returncode == 0
    kept = read_state(cache_root)
    assert len(kept) == 6, 'the cap must not trade a live notification for a number'
    assert all(f'Live{number}:1' in kept for number in range(5))


def test_readers_never_observe_a_half_written_state(cache_root):
    old = int(time.time()) - 30 * 86400
    write_state(cache_root, {f'Dead{number}:1': row(f'Dead{number}', '1', old)
                             for number in range(200)})
    path = cache_root / 'runtime/notify-state.json'
    errors = []
    stop = threading.Event()

    def read_forever():
        while not stop.is_set():
            try:
                json.loads(path.read_text(encoding='utf-8'))
            except FileNotFoundError:
                pass
            except Exception as error:  # noqa: BLE001 - recorded for the assertion
                errors.append(repr(error))

    reader = threading.Thread(target=read_forever)
    reader.start()
    try:
        for number in range(15):
            result = state_mark_result(cache_root, 'Fresh', str(number), maximum=50)
            assert result.returncode == 0, result.stderr
    finally:
        stop.set()
        reader.join(timeout=5)
    assert not errors
    assert not list((cache_root / 'runtime').glob('notify-state.json.tmp'))
    assert len(read_state(cache_root)) <= 50


needs_file_permissions = pytest.mark.skipif(
    os.name == 'nt' or (hasattr(os, 'geteuid') and os.geteuid() == 0),
    reason='this host does not enforce the permission bits under test')


def test_metadata_disabled_signal_keeps_the_key_the_watcher_uses(cache_root):
    """Regression: a signal without ``message`` has an mtime-... key.

    The Mail producer writes the project/agent envelope and no message object
    when AGENTSTACK_MAIL_NOTIFICATIONS_INCLUDE_METADATA=false, but still names
    the file after the message id. Pruning must use the reader's key, not the
    file name, or an old success row disappears while the signal is still
    pending.
    """
    signal = write_signal(cache_root, 'Probe', '4242', metadata=False)
    key = watcher_key(signal)
    assert key.startswith('mtime-'), key
    old = int(time.time()) - 30 * 86400
    write_state(cache_root, {f'Probe:{key}': row('Probe', key, old)})

    assert state_mark_result(cache_root, 'Other', '1').returncode == 0
    assert f'Probe:{key}' in read_state(cache_root)

    script = ('set -euo pipefail\n' + function('state_should_attempt')
              + f'STATE_FILE={shlex.quote(str(cache_root / "runtime/notify-state.json"))}\n'
              + f'state_should_attempt Probe {shlex.quote(key)}\n')
    result = subprocess.run(['/bin/bash', '-c', script], capture_output=True, text=True, timeout=10)
    assert result.returncode == 1, 'the metadata-disabled signal became eligible again'


def test_the_real_producer_generates_the_metadata_disabled_shape(cache_root):
    """Use storage.py itself, not a hand-copied payload, for the regression."""
    storage = pytest.importorskip('agentstack_mail.storage')
    import asyncio
    import types

    settings = types.SimpleNamespace(notifications=types.SimpleNamespace(
        enabled=True, include_metadata=False,
        signals_dir=str(cache_root / 'signals'), debounce_ms=0))
    emitted = asyncio.run(storage.emit_notification_signal(
        settings, 'fixture', 'Probe',
        {'id': 4242, 'from': 'FixtureSender', 'subject': 'fixture',
         'importance': 'normal'}))
    assert emitted is True
    signal = cache_root / 'signals/projects/fixture/agents/Probe/4242.signal'
    assert 'message' not in json.loads(signal.read_text(encoding='utf-8'))

    key = watcher_key(signal)
    assert key.startswith('mtime-'), key
    old = int(time.time()) - 30 * 86400
    write_state(cache_root, {f'Probe:{key}': row('Probe', key, old)})
    assert state_mark_result(cache_root, 'Other', '1').returncode == 0
    assert f'Probe:{key}' in read_state(cache_root)


def test_delivery_uses_the_shared_key_for_a_metadata_disabled_signal(cache_root):
    signal = write_signal(cache_root, 'Probe', '4242', metadata=False)
    key = watcher_key(signal)
    calls = cache_root / 'delivery-key'
    script = ('set -euo pipefail\n' + function('read_signal_meta')
              + function('handle_signal_file')
              + f'state_should_attempt() {{ printf "%s" "$2" > {shlex.quote(str(calls))}; return 1; }}\n'
              + f'handle_signal_file {shlex.quote(str(signal))}\n')
    result = subprocess.run(['/bin/bash', '-c', script], cwd=ROOT,
                            capture_output=True, text=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert calls.read_text(encoding='utf-8') == key


def test_metadata_disabled_key_is_not_evicted_by_the_cap(cache_root):
    signal = write_signal(cache_root, 'Probe', '4242', metadata=False)
    key = watcher_key(signal)
    base = int(time.time()) - 10_000
    state = {f'Probe:{key}': row('Probe', key, base)}
    for number in range(10):
        state[f'Dead{number}:1'] = row(f'Dead{number}', '1', base + number + 1)
    write_state(cache_root, state)

    assert state_mark_result(cache_root, maximum=5).returncode == 0
    kept = read_state(cache_root)
    assert f'Probe:{key}' in kept
    assert len(kept) == 5
    assert {f'Dead{number}:1' for number in range(7, 10)} <= set(kept)


def test_an_invalid_signal_skips_pruning_but_saves_the_result(cache_root):
    broken = cache_root / 'signals/projects/fixture/agents/Probe/4242.signal'
    broken.parent.mkdir(parents=True)
    broken.write_text('{not json', encoding='utf-8')
    old = int(time.time()) - 30 * 86400
    write_state(cache_root, {'Gone:1': row('Gone', '1', old)})

    result = state_mark_result(cache_root)
    assert result.returncode == 0, result.stderr
    state = read_state(cache_root)
    assert state['Fresh:1']['last_result'] == 'success'
    assert 'Gone:1' in state, 'an undecidable signal must disable pruning'


@needs_file_permissions
def test_a_blocked_signal_tree_skips_pruning_but_saves_the_result(cache_root):
    blocked = cache_root / 'blocked'
    (blocked / 'signals').mkdir(parents=True)
    old = int(time.time()) - 30 * 86400
    write_state(cache_root, {'Gone:1': row('Gone', '1', old)})
    blocked.chmod(0)
    try:
        result = state_mark_result(cache_root, signals_dir=blocked / 'signals')
    finally:
        blocked.chmod(0o700)
    assert result.returncode == 0, result.stderr
    state = read_state(cache_root)
    assert state['Fresh:1']['last_result'] == 'success'
    assert 'Gone:1' in state


@needs_file_permissions
def test_an_unreadable_signal_skips_pruning_but_saves_the_result(cache_root):
    signal = write_signal(cache_root, 'Probe', '4242')
    old = int(time.time()) - 30 * 86400
    write_state(cache_root, {'Gone:1': row('Gone', '1', old)})
    signal.chmod(0)
    try:
        result = state_mark_result(cache_root)
    finally:
        signal.chmod(0o600)
    assert result.returncode == 0, result.stderr
    state = read_state(cache_root)
    assert state['Fresh:1']['last_result'] == 'success'
    assert 'Gone:1' in state


def test_mail_health_reports_an_oversized_state(tmp_path, monkeypatch):
    from dashboard import server

    state_path = tmp_path / 'notify-state.json'
    state_path.write_text(json.dumps({f'Agent{number}:1': row(f'Agent{number}', '1', int(time.time()))
                                      for number in range(5)}), encoding='utf-8')
    monkeypatch.setattr(server.mail_signals, 'NOTIFICATION_STATE_MAX_ENTRIES', 2)
    monkeypatch.setattr(server, 'NOTIFY_STATE_FILE', str(state_path))
    monkeypatch.setattr(server, '_signal_agent_dirs', lambda: [])
    monkeypatch.setattr(server, '_launchctl_job_running', lambda label: False)
    monkeypatch.setattr(server, '_systemd_user_unit_running', lambda label: False)
    monkeypatch.setattr(server, '_pidfile_process_running', lambda *args: (True, 1234))
    monkeypatch.setattr(server, '_MAIL_HEALTH_CACHE', {'ts': 0.0, 'data': None})

    health = server.mail_watcher_health()
    assert health['notification_state_entries'] == 5
    assert health['notification_state_limit'] == 2
    assert health['notification_state_over_limit'] is True
    assert health['notification_state_bytes'] > 0
    assert health['status'] == 'yellow'


def test_a_normal_state_is_not_reported_as_oversized(tmp_path):
    from dashboard import mail_signals

    path = tmp_path / 'notify-state.json'
    path.write_text(json.dumps({'A:1': row('A', '1', int(time.time()))}), encoding='utf-8')
    stats = mail_signals.notification_state_stats(path, maximum=2)
    assert stats['notification_state_entries'] == 1
    assert stats['notification_state_over_limit'] is False
