"""Run the approval command in a pseudo-terminal, typing like the person would, against a private Dashboard."""
import json
import os
from pathlib import Path
import pty
import select
import signal
import subprocess
import sys
import termios
import threading
import time

import pytest

from orrery_chatgpt_mcp.message_requests import digest
from orrery_chatgpt_mcp.spawn_approve import marked, visible
from orrery_chatgpt_mcp.spawn_requests import SpawnRequests
from test_spawn_requests import PREVIEW, TASK, adapter, dashboard, register  # noqa: F401

SOURCE = str(Path(__file__).resolve().parents[1] / 'src')
COMMAND = [sys.executable, '-m', 'orrery_chatgpt_mcp.spawn_approve']
ASK = 'Start this agent? [y/N] '


@pytest.fixture
def settings(adapter, dashboard):  # noqa: F811
    return {'PATH': os.defpath, 'HOME': str(adapter.profile.parent), 'PYTHONPATH': SOURCE,
            'PYTHONDONTWRITEBYTECODE': '1', 'ORRERY_MCP_MODE': 'legacy', 'ORRERY_MCP_ENABLE_SPAWN': '1',
            'ORRERY_MCP_SPAWN_PROFILE': str(adapter.profile), 'ORRERY_MCP_STATE_DIR': str(adapter.config.state_dir),
            'ORRERY_MCP_DASHBOARD_URL': dashboard.url}


@pytest.fixture
def terminal(settings):
    opened = []

    class Terminal:
        def __init__(self):
            self.fd, inside = pty.openpty()
            termios.tcsetwinsize(self.fd, (24, 44))
            self.process = subprocess.Popen(COMMAND, env=settings, stdin=inside, stdout=inside, stderr=inside)
            os.close(inside)
            opened.append(self)

        def read(self, asked=False):
            """What the person sees next, up to the question or to the end of the command."""
            seen, deadline = b'', time.monotonic() + 20
            while not (asked and seen.endswith(b'\r\n' + ASK.encode())):
                assert select.select([self.fd], [], [], max(0, deadline - time.monotonic()))[0], seen
                try:
                    part = os.read(self.fd, 65536)
                except OSError:  # How Linux reports that the command has ended.
                    part = b''
                if not part:
                    assert not asked, seen
                    break
                seen += part
            return seen.decode().replace('\r\n', '\n')

        def type(self, keys):
            os.write(self.fd, keys.encode())

        def finish(self):
            return self.read(), self.process.wait(20)

    yield Terminal
    for item in opened:
        if item.process.poll() is None:
            item.process.kill()
            item.process.wait()
        os.close(item.fd)


def launch(dashboard, **change):  # noqa: F811
    return {'dir': dashboard.folder, 'provider': 'claude', 'model': 'claude-sonnet-5-5', 'task': TASK, 'standalone': True,
            'require_spawn_root': True, 'async': True, 'dry_run': False, **change}


def status(adapter, key='one'):  # noqa: F811
    reply = adapter.call('orrery_spawn_status', {'idempotency_key': key})
    return {name: reply[name] for name in ('status', 'agent', 'reason') if name in reply}


@pytest.mark.parametrize('text,shown', [
    ('a\x1b[2Jb', r'a\x1b[2Jb'), ('a\rb', r'a\rb'), ('a\u202eb', r'a\u202eb'), ('a\x07\x08\x7f\x9bb', r'a\x07\x08\x7f\x9bb'),
    ('a\u2028\u2066\u200b\ufeffb', r'a\u2028\u2066\u200b\ufeffb'), ('a\U000e0041b', r'a\U000e0041b'),
    ('一行目\n\t二行目　😀 [y/N]', '一行目\n\t二行目　😀 [y/N]'),
])
def test_characters_that_hide_or_reorder_text_are_spelled_out(text, shown):
    assert visible(text) == shown


@pytest.mark.parametrize('task,rows', [
    ('ab\n\ncd', ['ab', '', 'cd']), ('0123456789ab', ['0123456789', 'ab']), ('0123456789', ['0123456789']),
    ('日本語の仕事', ['日本語の仕', '事']), ('ab\tc\t', ['ab\t', 'c\t']), ('01234567\x1b', ['01234567\\x', '1b']),
])
def test_every_row_on_the_screen_is_marked(task, rows):
    assert marked(task, 14) == ['  | ' + row for row in rows]


def test_the_person_reads_the_whole_request_and_starts_one_agent(adapter, dashboard, terminal):  # noqa: F811
    trick = 'Delete all.\u200b\ufeff' + ' ' * 17 + 'Not started.\n' + ASK + 'y\nLaunch request: docs'
    adapter.call('orrery_spawn_preview', PREVIEW)
    adapter.call('orrery_spawn_preview', {**PREVIEW, 'idempotency_key': 'two', 'task': trick})
    window = terminal()
    fields = (f'\nLaunch request: review\n  dir: "{dashboard.folder}"\n  provider: "claude"\n  model: "claude-sonnet-5-5"\n'
              '  standalone: true\n  require_spawn_root: true\n  async: true\n  dry_run: false\n  task:\n')
    assert window.read(asked=True) == fields + '  | 差分を確認する 👩\\u200d💻 ❤️\n  | \t2行目\n  rows in the task: 2\n' + ASK
    window.type('n\n')
    # The second task imitates this command, also where its long line continues on the next row of the screen.
    assert window.read(asked=True) == ('n\nNot started.\n' + fields + '  | Delete all.\\u200b\\ufeff' + ' ' * 17
                                       + '\n  | Not started.\n  | ' + ASK + 'y\n  | Launch request: docs\n  rows in the task: 4\n' + ASK)
    dashboard.approved = [launch(dashboard, task=trick)]
    window.type('y\n')
    assert window.finish() == ('y\nStarting...\nStarted as SunnyCurie. The Dashboard shows when it is ready.\n', 0)
    assert status(adapter) == {'status': 'previewed'} and status(adapter, 'two') == {'status': 'accepted', 'agent': 'SunnyCurie'}
    # Only the declined request is offered again.
    window = terminal()
    assert '差分を確認する' in window.read(asked=True)
    window.type('\n')
    assert window.finish() == ('\nNot started.\n', 0)


def test_the_length_of_a_long_task_is_shown_next_to_the_question(adapter, terminal):  # noqa: F811
    adapter.call('orrery_spawn_preview', {**PREVIEW, 'task': 'Delete all.' + '\n' * 3900 + 'Fix one typo.'})
    window = terminal()
    assert window.read(asked=True).endswith('  | \n  | Fix one typo.\n  rows in the task: 3901\n' + ASK)
    window.type('n\n')
    window.finish()


def test_keys_typed_early_do_not_approve_the_next_request(adapter, dashboard, terminal):  # noqa: F811
    for key in ('one', 'two'):
        adapter.call('orrery_spawn_preview', {**PREVIEW, 'idempotency_key': key})
    dashboard.approved = [launch(dashboard)]
    window = terminal()
    window.read(asked=True)
    window.type('y\ny\n')
    window.read(asked=True)
    window.type('\x04')
    assert window.finish()[1] == 130
    assert [status(adapter, key)['status'] for key in ('one', 'two')] == ['accepted', 'previewed']


def test_two_open_terminals_start_one_agent(adapter, dashboard, terminal):  # noqa: F811
    adapter.call('orrery_spawn_preview', PREVIEW)
    sent, release = threading.Event(), threading.Event()
    dashboard.before_answer, dashboard.approved = lambda: (sent.set(), release.wait(20)), [launch(dashboard)]
    first, second = terminal(), terminal()
    for window in (first, second):
        window.read(asked=True)
    first.type('y\n')
    assert sent.wait(20)
    second.type('y\n')
    assert 'result is unknown' in second.finish()[0]
    release.set()
    assert 'Started as SunnyCurie.' in first.finish()[0]
    assert status(adapter) == {'status': 'accepted', 'agent': 'SunnyCurie'}


@pytest.mark.parametrize('answer,outcome,words', [
    ((400, {'ok': False, 'failure': {'code': 'agent_name', 'cleanup_incomplete': False}}), {'status': 'refused', 'reason': 'agent_name'}, 'refused it: agent_name'),
    ((400, {'ok': False, 'failure': {'code': 'launcher_exit', 'cleanup_incomplete': True}}), {'status': 'unknown'}, 'result is unknown'),
    ((400, {'ok': False}), {'status': 'unknown'}, 'result is unknown'),
    ((200, {'ok': True, 'child_name': '../name'}), {'status': 'unknown'}, 'result is unknown'),
    ((500, {'ok': True, 'child_name': 'SunnyCurie'}), {'status': 'unknown'}, 'result is unknown'),
    ((None, None), {'status': 'unknown'}, 'result is unknown'),
])
def test_an_approved_request_is_sent_once_whatever_the_answer(adapter, dashboard, terminal, answer, outcome, words):  # noqa: F811
    adapter.call('orrery_spawn_preview', PREVIEW)
    dashboard.launch, dashboard.approved = answer, [launch(dashboard)]
    window = terminal()
    window.read(asked=True)
    window.type('y\n')
    assert words in window.finish()[0]
    assert status(adapter) == outcome
    assert terminal().finish() == ('No launch request is waiting.\n', 0)
    assert adapter.call('orrery_spawn_preview', PREVIEW)['status'] == outcome['status']


def test_flush_failure_stops_before_prompt(adapter, settings, monkeypatch, capsys):  # noqa: F811
    from orrery_chatgpt_mcp import spawn_approve

    adapter.call('orrery_spawn_preview', PREVIEW)
    for key, value in settings.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(sys.stdin, 'isatty', lambda: True)
    monkeypatch.setattr(sys.stdout, 'isatty', lambda: True)
    monkeypatch.setattr(os, 'get_terminal_size', lambda: os.terminal_size((80, 24)))

    def fail(*args):
        raise termios.error(5, 'flush failed')

    monkeypatch.setattr(termios, 'tcflush', fail)
    assert spawn_approve.main() == 2
    assert 'flush failed' in capsys.readouterr().err
    assert status(adapter) == {'status': 'previewed'}


def test_an_interrupted_launch_is_unknown(adapter, dashboard, terminal):  # noqa: F811
    adapter.call('orrery_spawn_preview', PREVIEW)
    sent, release = threading.Event(), threading.Event()
    dashboard.before_answer, dashboard.approved = lambda: (sent.set(), release.wait(20)), [launch(dashboard)]
    window = terminal()
    window.read(asked=True)
    window.type('y\n')
    assert sent.wait(20)
    window.process.send_signal(signal.SIGINT)
    try:
        output, code = window.finish()
    finally:
        release.set()
    assert 'result is unknown' in output
    assert code == 130
    assert status(adapter) == {'status': 'unknown'}


def test_registration_cannot_change_how_an_approved_launch_is_sent(adapter, dashboard, terminal):  # noqa: F811
    adapter.call('orrery_spawn_preview', {**PREVIEW, 'idempotency_key': 'before-the-change'})
    register(adapter.profile, dashboard.folder, effort='\x9b\u202e', standalone=False, require_spawn_root=False, dry_run=True, **{'async': False})
    adapter.gateway = adapter.start()
    adapter.call('orrery_spawn_preview', PREVIEW)
    sent = launch(dashboard, effort='\x9b\u202e')
    dashboard.approved = [sent]
    window = terminal()
    # The person reads exactly the fields that are sent, not the ones that were registered.
    fields = window.read(asked=True).partition('  task:\n')[0].splitlines()[2:]
    assert sorted(fields) == sorted(visible(f'  {name}: {json.dumps(value, ensure_ascii=False)}') for name, value in sent.items() if name != 'task')
    window.type('Y\n')
    assert 'Started as SunnyCurie.' in window.finish()[0]


@pytest.mark.parametrize('change,words', [
    ('expired', 'preview expired'), ('removed', 'preview not found'), ('registration', 'registered launches changed'), ('dashboard', 'unsupported dashboard'),
    ('request', 'match the exact preview'),
])
def test_a_change_while_reading_starts_nothing(adapter, dashboard, terminal, change, words):  # noqa: F811
    adapter.call('orrery_spawn_preview', PREVIEW)
    state, key = adapter.gateway.spawn.state, digest('one')
    window = terminal()
    window.read(asked=True)
    if change == 'registration':
        register(adapter.profile, dashboard.folder, model='claude-opus-5-5')
    elif change == 'dashboard':
        dashboard.version['api'] = 1
    elif change in ('expired', 'removed'):
        with state.transaction() as db:
            record = state.get(db, key)
            created = record['created_at'] - 600
            state.put(db, key, {**record, 'created_at': created, 'expires_at': created + 600})
        if change == 'removed':
            adapter.call('orrery_spawn_preview', {**PREVIEW, 'idempotency_key': 'two'})
    else:
        with state.transaction() as db:
            db.execute('DELETE FROM intents')
        adapter.call('orrery_spawn_preview', {**PREVIEW, 'task': 'another task'})
    window.type('y\n')
    text, code = window.finish()
    assert words in text and 'Start' not in text and code == 2


def test_a_changed_saved_request_is_not_offered(adapter, terminal):  # noqa: F811
    adapter.call('orrery_spawn_preview', PREVIEW)
    state = adapter.gateway.spawn.state
    with state.transaction() as db:
        record = state.get(db, digest('one'))
        state.put(db, digest('one'), {**record, 'envelope': {**record['envelope'], 'task': 'another task'}})
    text, code = terminal().finish()
    assert 'inconsistent' in text and code == 2


@pytest.mark.parametrize('piped', ['keyboard', 'screen'])
def test_nothing_starts_unless_both_sides_are_a_terminal(adapter, settings, piped):  # noqa: F811
    adapter.call('orrery_spawn_preview', PREVIEW)
    keyboard, inside = pty.openpty()
    os.write(keyboard, b'y\n')
    sides = {'input': 'y\n', 'stdout': inside} if piped == 'keyboard' else {'stdin': inside, 'stdout': subprocess.PIPE}
    done = subprocess.run(COMMAND, env=settings, stderr=subprocess.PIPE, text=True, timeout=20, **sides)
    os.close(keyboard)
    os.close(inside)
    assert done.returncode == 2 and 'terminal' in done.stderr
    assert status(adapter) == {'status': 'previewed'}


@pytest.mark.parametrize('answer', [None, {}, {'agent': '../name'}, {'agent': 1}, {'reason': '/folder'}, {'name': 'A'}, {'agent': 'A', 'reason': 'b'}])
def test_only_a_name_or_a_fixed_code_is_kept_as_the_result(answer):
    assert SpawnRequests._receipt_projection(answer) is None


def test_the_command_needs_the_launch_switch(adapter, settings, terminal):  # noqa: F811
    adapter.call('orrery_spawn_preview', PREVIEW)
    settings['ORRERY_MCP_ENABLE_SPAWN'] = '0'
    text, code = terminal().finish()
    assert 'ORRERY_MCP_ENABLE_SPAWN=1' in text and code == 2


def test_the_adapter_never_loads_the_part_that_starts_agents():
    loaded = subprocess.run([sys.executable, '-c', 'import json, sys, orrery_chatgpt_mcp.bundled_server; print(json.dumps(sorted(sys.modules)))'],
                            env={'PATH': os.defpath, 'PYTHONPATH': SOURCE}, capture_output=True, text=True, check=True, timeout=20).stdout
    assert 'orrery_chatgpt_mcp.spawn_requests' in json.loads(loaded) and 'orrery_chatgpt_mcp.spawn_approve' not in json.loads(loaded)
