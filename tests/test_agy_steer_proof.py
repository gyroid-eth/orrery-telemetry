"""Exercise pane-local proof withdrawal without starting the provider."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

import pytest

from hooks import gemini_interactive as agy


@pytest.fixture
def proof_pane():
    tmux = shutil.which('tmux')
    if tmux is None:
        pytest.skip('tmux is unavailable')
    with tempfile.TemporaryDirectory(prefix='orrery-proof-', dir='/tmp') as path:
        target = Path(path).resolve() / 'fixture.sock'
        env = {'PATH': os.defpath, 'LC_CTYPE': 'C.UTF-8', 'SHELL': '/bin/sh'}

        def command(*args):
            return subprocess.check_output([tmux, '-S', str(target), '-f', '/dev/null', *args],
                                           env=env, text=True, timeout=3).strip()

        command('new-session', '-d', '-s', 'Fixture', 'sleep 10')
        try:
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
