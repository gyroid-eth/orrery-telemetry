"""Exercise the managed Steer proof without starting the provider."""
from concurrent.futures import ThreadPoolExecutor
import errno
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from threading import Event, get_ident
import time
from types import SimpleNamespace

import pytest

from hooks import gemini_interactive as agy


@pytest.fixture
def proof_pane():
    tmux = shutil.which('tmux')
    if tmux is None:
        pytest.skip('tmux is unavailable')
    with tempfile.TemporaryDirectory(prefix='orrery-proof-', dir='/tmp') as path:
        label = Path(path).name
        env = {'PATH': os.defpath, 'LC_CTYPE': 'C.UTF-8', 'SHELL': '/bin/sh'}

        def command(*args):
            return subprocess.check_output([tmux, '-L', label, '-f', '/dev/null', *args],
                                           env=env, text=True, timeout=3).strip()

        command('new-session', '-d', '-s', 'Fixture', 'sleep 10')
        try:
            target = command('display-message', '-p', '#{socket_path}')
            pane = command('list-panes', '-t', '=Fixture', '-F', '#{pane_id}')
            identity, owner = command('display-message', '-p', '-t', pane,
                                      f'{agy.TMUX_FORMAT}\t{agy.TMUX_PANE_OWNER_FORMAT}').split('\t')
            server = identity.rsplit('|', 1)[1]
            yield command, dict(PATH=os.environ.get('PATH', os.defpath), TMUX=f'{target},{server},0', TMUX_PANE=pane,
                                AGENTSTACK_GEMINI_TMUX_IDENTITY=identity, AGENTSTACK_GEMINI_TMUX_PANE_OWNER=owner)
        finally:
            command('kill-server')


def set_proof(command, pane):
    process = command('display-message', '-p', '-t', pane, '#{pane_pid}')
    expiry = time.time_ns() // 1_000_000 + 5000
    proof = f'v1:{process}:queue:defaults:0:{expiry}'
    command('set-option', '-p', '-t', pane, agy.AGY_STEER_STATE, proof)
    return proof


@pytest.mark.parametrize('activity', ['working', 'idle', 'reviewing', 'error'])
def test_status_withdraws_unverified_proof_only_in_its_session(tmp_path, monkeypatch, proof_pane, activity):
    command, env = proof_pane
    pane = env['TMUX_PANE']
    command('new-session', '-d', '-s', 'Unrelated', 'sleep 10')
    other = command('list-panes', '-t', '=Unrelated', '-F', '#{pane_id}')
    set_proof(command, pane)
    unrelated_proof = set_proof(command, other)
    agy._withdraw_steer_proof(dict(env, TMUX_PANE=other))
    assert command('show-options', '-pqv', '-t', other, agy.AGY_STEER_STATE) == unrelated_proof

    for key in ('TMUX', 'TMUX_PANE', 'AGENTSTACK_GEMINI_TMUX_IDENTITY', 'AGENTSTACK_GEMINI_TMUX_PANE_OWNER'):
        monkeypatch.setenv(key, env[key])
    monkeypatch.setenv('AGENTSTACK_AGY_HISTORY_LAUNCH', 'fixture')
    monkeypatch.setattr(agy, '_status_path', lambda *_: tmp_path / 'status.json')
    agy.status(tmp_path, 'Fixture', {'product': 'antigravity', 'agent_state': activity})
    assert command('show-options', '-pqv', '-t', pane, agy.AGY_STEER_STATE) == ''
    assert command('show-options', '-pqv', '-t', other, agy.AGY_STEER_STATE) == unrelated_proof


def test_withdrawal_does_not_follow_another_pane_in_the_same_session(proof_pane):
    command, env = proof_pane
    sibling = command('split-window', '-d', '-P', '-F', '#{pane_id}', '-t', env['TMUX_PANE'], 'sleep 10')
    assert command('display-message', '-p', '-t', sibling, agy.TMUX_FORMAT) == env['AGENTSTACK_GEMINI_TMUX_IDENTITY']
    sibling_proof = set_proof(command, sibling)
    agy._withdraw_steer_proof(dict(env, TMUX_PANE=sibling))
    assert command('show-options', '-pqv', '-t', sibling, agy.AGY_STEER_STATE) == sibling_proof


def test_withdrawal_does_not_follow_a_respawned_process(proof_pane):
    command, env = proof_pane
    pane = env['TMUX_PANE']
    command('respawn-pane', '-k', '-t', pane, 'sleep 10')
    new_owner = command('display-message', '-p', '-t', pane, agy.TMUX_PANE_OWNER_FORMAT)
    assert new_owner.startswith(pane + '|') and new_owner != env['AGENTSTACK_GEMINI_TMUX_PANE_OWNER']
    assert command('display-message', '-p', '-t', pane, agy.TMUX_FORMAT) == env['AGENTSTACK_GEMINI_TMUX_IDENTITY']
    new_proof = set_proof(command, pane)
    agy._withdraw_steer_proof(env)
    agy._set_steer_proof(env, new_proof.replace(':queue:', ':send-immediately:'))
    assert command('show-options', '-pqv', '-t', pane, agy.AGY_STEER_STATE) == new_proof
    agy._withdraw_steer_proof(dict(env, AGENTSTACK_GEMINI_TMUX_PANE_OWNER=new_owner))
    assert command('show-options', '-pqv', '-t', pane, agy.AGY_STEER_STATE) == ''


@pytest.mark.parametrize('owner', [None, '%0|0', '%0|'])
def test_withdrawal_requires_a_valid_launch_owner(proof_pane, owner):
    command, env = proof_pane
    pane = env['TMUX_PANE']
    if owner is None:
        env.pop('AGENTSTACK_GEMINI_TMUX_PANE_OWNER')
    else:
        env['AGENTSTACK_GEMINI_TMUX_PANE_OWNER'] = owner
    proof = set_proof(command, pane)
    agy._withdraw_steer_proof(env)
    assert command('show-options', '-pqv', '-t', pane, agy.AGY_STEER_STATE) == proof


@pytest.fixture
def prepared_steer(tmp_path, proof_pane):
    command, env = proof_pane
    settings = tmp_path / '.gemini/antigravity-cli/settings.json'
    settings.parent.mkdir(parents=True)
    env['AGENTSTACK_GEMINI_STEER_READY'] = str(tmp_path / 'status-ready')
    return command, env, settings


@pytest.mark.parametrize('raw', [None, '{}', '{"queuedMessages":"queue"}',
                                 '{"queuedMessages":"send-immediately"}'])
@pytest.mark.parametrize('version', ['1.5.21', '1.5.22', '1.5.27', '1.5.28', '1.5.29', '1.5.32', '1.6.0'])
def test_live_proof_renews_and_is_removed_on_exit(prepared_steer, monkeypatch, raw, version):
    command, env, settings = prepared_steer
    if raw is not None:
        settings.write_text(raw)
    expected = 'send-immediately' if raw and 'send-immediately' in raw else 'queue'
    launch = agy._steer_settings(settings.parents[2], env)
    assert launch[-1] == expected
    # agy may atomically replace settings with normalized, explicit defaults.
    normalized = settings.with_name('normalized.json')
    normalized.write_text(json.dumps({'queuedMessages': expected, 'editorMode': 'default'}))
    normalized.replace(settings)
    pane = env['TMUX_PANE']
    pid = int(command('display-message', '-p', '-t', pane, '#{pane_pid}'))
    monkeypatch.setattr(agy.os, 'tcgetpgrp', lambda _: os.getpgid(pid))
    live = {'product': 'antigravity', 'version': version, 'agent_state': 'working'}
    elapsed = 0
    start = 1_796_280_000_000
    monkeypatch.setattr(agy, 'time', SimpleNamespace(monotonic_ns=lambda: elapsed * 1_000_000_000,
                        time_ns=lambda: (start + elapsed * 1000) * 1_000_000))
    agy._observe_steer_status(env, live)
    proofs = []

    def wait(*, timeout):
        nonlocal elapsed
        proof = command('show-options', '-pqv', '-t', pane, agy.AGY_STEER_STATE)
        match = re.fullmatch(r'v1:(\d{1,10}):(queue|send-immediately):defaults:0:(\d{13})', proof)
        assert match and int(match[1]) == pid and match[2] == expected
        # With no new observation at t=3, renewal cannot extend past t=5.
        expected_expiry = start + (11_000 if elapsed == 6 else 5000)
        assert int(match[3]) == expected_expiry
        proofs.append(proof)
        if elapsed == 6:
            return 23
        elapsed += 3
        if elapsed == 6:
            agy._observe_steer_status(env, live)
        raise subprocess.TimeoutExpired('agy', timeout)

    assert agy._wait_for_agy(SimpleNamespace(pid=pid, poll=lambda: None, wait=wait), env, launch) == 23
    assert len(proofs) == 3 and proofs[0] == proofs[1] != proofs[2]
    assert command('show-options', '-pqv', '-t', pane, agy.AGY_STEER_STATE) == ''


@pytest.mark.parametrize('raw', ['[]', '{', '{"unrecognized":NaN}', '{"queuedMessages":null}',
                                 '{"queuedMessages":"later"}',
                                 '{"queuedMessages":"queue","queuedMessages":"send-immediately"}',
                                 '{"QueuedMessages":"send-immediately"}', '{"editorMode":"vim"}'])
def test_ambiguous_or_unsupported_settings_cannot_publish(prepared_steer, raw):
    command, env, settings = prepared_steer
    settings.write_text(raw)
    assert agy._steer_settings(settings.parents[2], env) is None
    assert command('show-options', '-pqv', '-t', env['TMUX_PANE'], agy.AGY_STEER_STATE) == ''


@pytest.mark.parametrize('kind', ['custom', 'unreadable', 'symlink'])
def test_unprovable_keybindings_or_settings_cannot_publish(prepared_steer, monkeypatch, kind):
    _, env, settings = prepared_steer
    target = settings.with_name('keybindings.json') if kind == 'custom' else settings
    if kind == 'symlink':
        target.symlink_to(settings.with_name('missing.json'))
    else:
        target.write_text('{}')
    with monkeypatch.context() as patch:
        if kind == 'unreadable':
            def refuse(*_args):
                raise PermissionError('fixture settings are unreadable')
            patch.setattr(agy.os, 'open', refuse)
        assert agy._steer_settings(settings.parents[2], env) is None


@pytest.mark.parametrize('change', ['settings', 'settings-restored', 'invalid-json', 'vim', 'bindings',
                                   'foreground', 'exit'])
def test_invalidated_live_proof_is_withdrawn(prepared_steer, monkeypatch, change):
    command, env, settings = prepared_steer
    settings.write_text('{}')
    launch = agy._steer_settings(settings.parents[2], env)
    pane = env['TMUX_PANE']
    pid = int(command('display-message', '-p', '-t', pane, '#{pane_pid}'))
    group = os.getpgid(pid)
    foreground = group
    monkeypatch.setattr(agy.os, 'tcgetpgrp', lambda _: foreground)
    agy._observe_steer_status(env, {'product': 'antigravity', 'version': '1.5.22',
                                    'agent_state': 'tool_use', 'pending_input_count': 0})
    waits = 0

    def current():
        return command('show-options', '-pqv', '-t', pane, agy.AGY_STEER_STATE)

    def wait(timeout=None):
        nonlocal waits, foreground
        waits += 1
        if waits == 1:
            assert current().startswith(f'v1:{pid}:queue:defaults:0:')
            if change.startswith('settings'):
                settings.write_text('{"queuedMessages":"send-immediately"}')
            elif change == 'invalid-json':
                settings.write_text('{')
            elif change == 'vim':
                settings.write_text('{"editorMode":"vim"}')
            elif change == 'bindings':
                settings.with_name('keybindings.json').touch()
            elif change == 'foreground':
                foreground = group + 1
            raise subprocess.TimeoutExpired('agy', timeout)
        assert not current()
        if change == 'settings-restored':
            assert timeout is None  # The supervisor has stopped issuing proofs for this launch.
            settings.write_text('{}')
        return 0

    def poll():
        return 0 if waits and change == 'exit' else None

    assert agy._wait_for_agy(SimpleNamespace(pid=pid, poll=poll, wait=wait), env, launch) == 0
    assert waits == 2 and not current()


@pytest.mark.parametrize('override', [{'pending_input_count': 1}, {'pending_input_count': False},
                                     {'tool_confirmation_pending': True}, {'agent_state': 'idle'},
                                     {'version': '1.3.6'}, {'product': 'unknown'}, {'vim': {}}])
def test_status_changes_withdraw_proof_and_clear_live_observation(prepared_steer, override):
    command, env, _ = prepared_steer
    pane = env['TMUX_PANE']
    live = {'product': 'antigravity', 'version': '1.5.22', 'agent_state': 'working'}
    agy._observe_steer_status(env, live)
    ready = Path(env['AGENTSTACK_GEMINI_STEER_READY'])
    assert ready.is_file()
    set_proof(command, pane)
    agy._observe_steer_status(env, {**live, **override})
    assert ready.read_text().startswith('0:')
    marker = 'v1:unsupported-version:1.3.6' if override == {'version': '1.3.6'} else ''
    assert command('show-options', '-pqv', '-t', pane, agy.AGY_STEER_STATE) == marker


@pytest.mark.parametrize('version', ['1.5.20', '1.7.0', '2.0', '10.1.2.3'])
def test_unsupported_version_names_the_refusal_without_a_proof(prepared_steer, monkeypatch, version):
    command, env, settings = prepared_steer
    launch = agy._steer_settings(settings.parents[2], env)
    pane = env['TMUX_PANE']
    pid = int(command('display-message', '-p', '-t', pane, '#{pane_pid}'))
    monkeypatch.setattr(agy.os, 'tcgetpgrp', lambda _: os.getpgid(pid))
    marker = f'v1:unsupported-version:{version}'
    agy._observe_steer_status(env, {'product': 'antigravity', 'version': version, 'agent_state': 'working'})
    assert Path(env['AGENTSTACK_GEMINI_STEER_READY']).read_text().startswith('0:')
    waits = 0

    def wait(*, timeout=None):
        nonlocal waits
        waits += 1
        # The supervisor neither replaces the marker with a proof nor clears it.
        assert command('show-options', '-pqv', '-t', pane, agy.AGY_STEER_STATE) == marker
        if waits == 1:
            raise subprocess.TimeoutExpired('agy', timeout)
        return 0

    assert agy._wait_for_agy(SimpleNamespace(pid=pid, poll=lambda: None, wait=wait), env, launch) == 0
    assert waits == 2
    assert command('show-options', '-pqv', '-t', pane, agy.AGY_STEER_STATE) == ''


@pytest.mark.parametrize('payload', [
    {'product': 'antigravity', 'version': '1.5.29 ; kill-server'},
    {'product': 'antigravity', 'version': '1.5.29-rc.1'},
    {'product': 'antigravity', 'version': '١.٥.٢٩'},
    {'product': 'antigravity', 'version': ''},
    {'product': 'antigravity', 'version': 1.6},
    {'product': 'antigravity'},
    {'product': 'unknown', 'version': '1.5.29'},
])
def test_unsupported_marker_publishes_only_a_plain_antigravity_version(prepared_steer, payload):
    command, env, _ = prepared_steer
    pane = env['TMUX_PANE']
    set_proof(command, pane)
    agy._observe_steer_status(env, {**payload, 'agent_state': 'working'})
    assert command('show-options', '-pqv', '-t', pane, agy.AGY_STEER_STATE) == ''
    assert command('list-sessions', '-F', '#{session_name}') == 'Fixture'


def test_reopen_only_for_managed_pre_observer_launch(proof_pane, monkeypatch):
    command, env = proof_pane
    env['AGENTSTACK_AGY_HISTORY_LAUNCH'] = 'fixture'
    monkeypatch.setattr(agy, '_steer_settings', lambda *_: True)
    for marker, expected in [(False, 'v1:reopen'), (True, '')]:
        if marker:
            env['AGENTSTACK_AGY_STEER_LAUNCH'] = '1'
        agy._observe_steer_status(env, dict(product='antigravity', version='1.6.6', agent_state='working'))
        assert command('show-options', '-pqv', '-t', env['TMUX_PANE'], agy.AGY_STEER_STATE) == expected


def test_unsupported_marker_is_withdrawn_without_an_observation(proof_pane):
    command, env = proof_pane
    pane = env['TMUX_PANE']
    agy._set_steer_proof(env, 'v1:unsupported-version:1.7.0')
    agy._observe_steer_status(env, {'product': 'antigravity', 'version': '1.7.0', 'agent_state': 'working'})
    assert command('show-options', '-pqv', '-t', pane, agy.AGY_STEER_STATE) == ''


@pytest.mark.parametrize(('helper', 'faults'), [
    pytest.param('_read_steer_observation', 1, id='read'),
    pytest.param('_write_steer_observation', 2, id='write-and-revoke'),
    pytest.param('_steer_observation', 1, id='open'),
])
def test_status_eio_withdraws_proof_and_prevents_renewal(prepared_steer, monkeypatch, helper, faults):
    command, env, settings = prepared_steer
    launch = agy._steer_settings(settings.parents[2], env)
    pane = env['TMUX_PANE']
    pid = int(command('display-message', '-p', '-t', pane, '#{pane_pid}'))
    monkeypatch.setattr(agy.os, 'tcgetpgrp', lambda _: os.getpgid(pid))
    now = 1_000_000_000
    monkeypatch.setattr(agy, 'time', SimpleNamespace(monotonic_ns=lambda: now, time_ns=time.time_ns))
    live = {'product': 'antigravity', 'version': '1.5.22', 'agent_state': 'working'}
    agy._observe_steer_status(env, live)
    original = getattr(agy, helper)

    def with_eio(*args):
        nonlocal faults
        if faults:
            faults -= 1
            raise OSError(errno.EIO, 'fixture observation I/O failed')
        return original(*args)

    def wait(*, timeout):
        nonlocal now
        proof = command('show-options', '-pqv', '-t', pane, agy.AGY_STEER_STATE)
        if not faults:
            assert not proof
            return 0
        assert proof.startswith(f'v1:{pid}:queue:defaults:0:')
        monkeypatch.setattr(agy, helper, with_eio)
        agy._observe_steer_status(env, {**live, 'pending_input_count': 1})
        assert not faults
        assert not command('show-options', '-pqv', '-t', pane, agy.AGY_STEER_STATE)
        # The next tick can renew the original proof if the old evidence survived.
        now += 3_000_000_000
        raise subprocess.TimeoutExpired('agy', timeout)

    assert agy._wait_for_agy(SimpleNamespace(pid=pid, poll=lambda: None, wait=wait), env, launch) == 0


@pytest.mark.parametrize('initial_age', [0, 3600])
def test_stale_observation_cannot_issue_or_renew_proof(prepared_steer, monkeypatch, initial_age):
    command, env, settings = prepared_steer
    launch = agy._steer_settings(settings.parents[2], env)
    pane = env['TMUX_PANE']
    pid = int(command('display-message', '-p', '-t', pane, '#{pane_pid}'))
    monkeypatch.setattr(agy.os, 'tcgetpgrp', lambda _: os.getpgid(pid))
    now = 1_000_000_000
    monkeypatch.setattr(agy, 'time', SimpleNamespace(monotonic_ns=lambda: now, time_ns=time.time_ns))
    agy._observe_steer_status(env, {'product': 'antigravity', 'version': '1.5.22',
                                    'agent_state': 'working'})
    now += initial_age * 1_000_000_000
    expired = bool(initial_age)

    def wait(*, timeout):
        nonlocal now, expired
        proof = command('show-options', '-pqv', '-t', pane, agy.AGY_STEER_STATE)
        if expired:
            assert not proof
            return 0
        assert proof.startswith(f'v1:{pid}:queue:defaults:0:')
        now += agy.AGY_STEER_OBSERVATION_NS
        expired = True
        raise subprocess.TimeoutExpired('agy', timeout)

    assert agy._wait_for_agy(SimpleNamespace(pid=pid, poll=lambda: None, wait=wait), env, launch) == 0


def test_withdrawal_cannot_be_overtaken_by_in_flight_publication(prepared_steer, monkeypatch):
    command, env, settings = prepared_steer
    launch = agy._steer_settings(settings.parents[2], env)
    pane = env['TMUX_PANE']
    pid = int(command('display-message', '-p', '-t', pane, '#{pane_pid}'))
    monkeypatch.setattr(agy.os, 'tcgetpgrp', lambda _: os.getpgid(pid))
    live = {'product': 'antigravity', 'version': '1.5.22', 'agent_state': 'working'}
    agy._observe_steer_status(env, live)
    publishing = Event()
    revoking = Event()
    revoked = Event()
    effects = []
    revoker_id = None
    original_flock = fcntl.flock
    original_set = agy._set_steer_proof

    def flock(fd, operation):
        if get_ident() == revoker_id:
            with pytest.raises(BlockingIOError):
                original_flock(fd, operation | fcntl.LOCK_NB)
            revoking.set()
        original_flock(fd, operation)

    def set_proof(target, proof=None):
        if proof:
            publishing.set()
            assert revoking.wait(3)
        original_set(target, proof)
        effects.append('publish' if proof else 'withdraw')

    def revoke():
        nonlocal revoker_id
        revoker_id = get_ident()
        assert publishing.wait(3)
        agy._observe_steer_status(env, {**live, 'pending_input_count': 1})
        revoked.set()

    waits = 0

    def wait(*, timeout):
        nonlocal waits
        assert revoked.wait(3)
        assert not command('show-options', '-pqv', '-t', pane, agy.AGY_STEER_STATE)
        waits += 1
        if waits == 1:
            raise subprocess.TimeoutExpired('agy', timeout)
        return 0

    monkeypatch.setattr(fcntl, 'flock', flock)
    monkeypatch.setattr(agy, '_set_steer_proof', set_proof)
    with ThreadPoolExecutor(max_workers=2) as pool:
        withdrawal = pool.submit(revoke)
        publisher = pool.submit(agy._wait_for_agy, SimpleNamespace(pid=pid, poll=lambda: None, wait=wait),
                                env, launch)
        withdrawal.result(timeout=4)
        assert publisher.result(timeout=4) == 0
    assert effects[:2] == ['publish', 'withdraw'] and effects.count('publish') == 1


def test_publication_rechecks_observation_after_unlocked_withdrawal(prepared_steer, monkeypatch):
    command, env, settings = prepared_steer
    launch = agy._steer_settings(settings.parents[2], env)
    pane = env['TMUX_PANE']
    pid = int(command('display-message', '-p', '-t', pane, '#{pane_pid}'))
    monkeypatch.setattr(agy.os, 'tcgetpgrp', lambda _: os.getpgid(pid))
    live = {'product': 'antigravity', 'version': '1.5.22', 'agent_state': 'working'}
    agy._observe_steer_status(env, live)
    set_proof(command, pane)

    observation = Path(env['AGENTSTACK_GEMINI_STEER_READY'])
    acquisition_paths = {observation, observation.with_name('steer.lock')}
    publishing = Event()
    revoked = Event()
    revoker_id = None
    open_errors = 0
    original_open = os.open
    original_set = agy._set_steer_proof

    def fault_open(path, *args, **kwargs):
        nonlocal open_errors
        if get_ident() == revoker_id and Path(path) in acquisition_paths:
            open_errors += 1
            raise OSError(errno.EIO, 'fixture observation acquisition failed')
        return original_open(path, *args, **kwargs)

    def pause_publication(target, proof=None):
        if proof:
            publishing.set()
            assert revoked.wait(3)
        original_set(target, proof)

    def revoke():
        nonlocal revoker_id
        revoker_id = get_ident()
        assert publishing.wait(3)
        agy._observe_steer_status(env, {**live, 'pending_input_count': 1})
        assert open_errors == 2
        assert not observation.exists()
        assert not command('show-options', '-pqv', '-t', pane, agy.AGY_STEER_STATE)
        revoked.set()

    def wait(*, timeout):
        # Inspect the actual option before the waiter's exit cleanup runs.
        assert revoked.is_set() and not observation.exists()
        assert not command('show-options', '-pqv', '-t', pane, agy.AGY_STEER_STATE)
        return 0

    monkeypatch.setattr(os, 'open', fault_open)
    monkeypatch.setattr(agy, '_set_steer_proof', pause_publication)
    with ThreadPoolExecutor(max_workers=2) as pool:
        withdrawal = pool.submit(revoke)
        publisher = pool.submit(agy._wait_for_agy, SimpleNamespace(pid=pid, poll=lambda: None, wait=wait),
                                env, launch)
        withdrawal.result(timeout=4)
        assert publisher.result(timeout=4) == 0


@pytest.mark.parametrize('failure', ['new-inode', 'changed-content', 'stat-eio'])
def test_publication_withdraws_if_post_check_fails(prepared_steer, monkeypatch, failure):
    command, env, settings = prepared_steer
    launch = agy._steer_settings(settings.parents[2], env)
    pane = env['TMUX_PANE']
    pid = int(command('display-message', '-p', '-t', pane, '#{pane_pid}'))
    monkeypatch.setattr(agy.os, 'tcgetpgrp', lambda _: os.getpgid(pid))
    agy._observe_steer_status(env, {'product': 'antigravity', 'version': '1.5.22',
                                    'agent_state': 'working'})
    observation = Path(env['AGENTSTACK_GEMINI_STEER_READY'])
    stat_fault = False
    original_stat = os.stat
    original_set = agy._set_steer_proof

    def fault_stat(path, *args, **kwargs):
        nonlocal stat_fault
        if stat_fault and os.fspath(path) == str(observation):
            stat_fault = False
            raise OSError(errno.EIO, 'fixture observation stat failed')
        return original_stat(path, *args, **kwargs)

    def change_observation(target, proof=None):
        nonlocal stat_fault
        original_set(target, proof)
        if not proof:
            return
        if failure == 'new-inode':
            replacement = observation.with_suffix('.new')
            replacement.write_bytes(observation.read_bytes())
            replacement.replace(observation)
        elif failure == 'changed-content':
            data = observation.read_bytes()
            observation.write_bytes(b'0' + data[1:])
        else:
            stat_fault = True

    def wait(*, timeout):
        assert not stat_fault
        assert not command('show-options', '-pqv', '-t', pane, agy.AGY_STEER_STATE)
        return 0

    monkeypatch.setattr(os, 'stat', fault_stat)
    monkeypatch.setattr(agy, '_set_steer_proof', change_observation)
    assert agy._wait_for_agy(SimpleNamespace(pid=pid, poll=lambda: None, wait=wait), env, launch) == 0
