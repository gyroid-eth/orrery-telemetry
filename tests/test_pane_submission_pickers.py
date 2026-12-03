"""Replay measured picker frames through the watcher's synchronous transport."""

import json
import os
import runpy
import shlex
import subprocess
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_SOCKET = Path(os.sep) / 'fixture' / 'pane.sock'
PICKERS = json.loads(
    (Path(__file__).with_name('fixtures') / 'pane_skill_invocations.json').read_text(encoding='utf-8')
)


def capture_reply(args, metadata, lines, *, generation='10', width=120, changed=False, preparing=False):
    if generation is not None:
        _, server, pane, process, y, mode, x, *_ = metadata.split('\t')
        state = f'{generation}:{server}:{pane}:{process}:{y}:{x}:{width}:{len(lines)}:{mode}:0:0'
        metadata += f'\t{int(preparing)}\t{width}\t{len(lines)}\t{state}'
    else:
        state = None
    rows = [metadata, *lines]
    if args.count(';') == 2:
        rows.append(metadata.removesuffix(state) + '999' + state if changed and state else metadata)
    return '\n'.join([*rows, ''])


def effect_key(args):
    return shlex.split(args[5])[-1] if args[0] == 'if-shell' else args[-1]


@pytest.fixture
def protocol():
    return runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))


def fixture_metadata(snapshot):
    return '\t'.join([str(FIXTURE_SOCKET), '100', '%1', '200', *snapshot['meta']])


def skill_move(protocol, snapshot, harness, selected):
    """Redraw the measured menu with one adjacent row highlighted."""
    meta, lines = list(snapshot['meta']), list(snapshot['lines'])
    caret = int(meta[0])
    if harness == 'hermes':
        for index in range(caret - 1):
            line = lines[index].replace('\x1b[48;5;60m', '').replace('\x1b[49m', '')
            if protocol['SGR'].sub('', line).lstrip().startswith('║  ' + selected + ' '):
                line = line.replace(selected, '\x1b[48;5;60m' + selected, 1)
            lines[index] = line
        preview = selected + (' ' if selected == '/log' else '')
        lines[caret] = ' ❯ ' + preview
        meta[2] = str(3 + len(preview))
    else:
        for index in range(caret - 2):
            line = protocol['SGR'].sub('', lines[index])
            if row := protocol['DSH_COMMAND_ROW'].match(line):
                marker = '❯ ' if '/' + row[2] == selected else '  '
                lines[index] = line[:row.start(2) - 2] + marker + line[row.start(2):]
    return {'meta': meta, 'lines': lines}


def picker_cases():
    for harness, fixture in PICKERS.items():
        for case in fixture['cases']:
            yield pytest.param(harness, case, id=f'{harness}-{case["case"]}')


def submit_picker(protocol, monkeypatch, before, view, text, *,
                  moves=(), after=None, generation='10', race=None, verified_view=None, prepare_mcp=False):
    stage = before
    after = before if after is None else after
    moves = iter(moves)
    admitted, keys, attempted, reasons = [], [], [], []
    elapsed = 0.0

    def admit():
        admitted.append(True)
        return True

    def advance(seconds):
        nonlocal elapsed
        elapsed += seconds

    def command(*args, input=None):
        nonlocal stage
        output = ''
        if args[0] == 'display-message':
            verifying = args.count(';') == 2
            snapshot = verified_view if verifying and verified_view is not None and stage is view else stage
            observed_generation = snapshot.get('generation', generation)
            output = capture_reply(args, fixture_metadata(snapshot), snapshot['lines'], generation=observed_generation,
                                   changed=race == 'capture' and verifying, preparing=prepare_mcp)
        elif args[0] == 'load-buffer':
            assert input == text
        elif args[0] == 'paste-buffer':
            stage = view
        elif args[0] == 'if-shell':
            assert admitted and protocol['KEY_STATE'] in args[4]
            assert args[6] == f'display-message -p {protocol["KEY_REFUSED"]}'
            key = effect_key(args)
            attempted.append(key)
            if race == 'dispatch':
                output = protocol['KEY_REFUSED'] + '\n'
            else:
                keys.append(key)
                stage = next(moves, after)
        else:
            assert args[0] == 'delete-buffer', args
        return subprocess.CompletedProcess(args, 0, output, '')

    scope = protocol['submit'].__globals__
    monkeypatch.setitem(scope, 'try_lock', lambda _: os.open(os.devnull, os.O_RDONLY))
    monkeypatch.setitem(scope, 'time', SimpleNamespace(monotonic=lambda: elapsed, sleep=advance))
    result = protocol['submit'](command, admit, '%1', text, on_wait=reasons.append, prepare_mcp=prepare_mcp)
    return result, keys, attempted, reasons


@pytest.mark.parametrize('harness,case', list(picker_cases()))
def test_look_up_and_submit_measured_picker_candidates(protocol, monkeypatch, harness, case):
    fixture = PICKERS[harness]
    before = case.get('before', fixture['before'])
    view = protocol['frame'](fixture_metadata(case['view']), case['view']['lines'], '%1')
    assert view.editor == harness and view.selected is case['picker']
    assert view.selected_command == case['selected']
    assert protocol['ready'](view, case['text']) is case['ready']

    selection_keys = case.get('keys', [])
    moves = case.get('moves', [])
    if selection_keys == ['C-m']:
        moves = [next(item['view'] for item in fixture['cases'] if item['case'] == case['case'] + '-chooser')]
    elif selection_keys and not moves:
        sequence = ('/debug', '/suggestions', '/log') if harness == 'hermes' else ('/logout', '/log')
        moves = [skill_move(protocol, case['view'], harness, selection) for selection in sequence]
    accepted = case.get('accepted', case['ready'])
    result, keys, _, reasons = submit_picker(protocol, monkeypatch, before, case['view'], case['text'],
                                            moves=moves, after=case.get('after'))
    assert keys == [*selection_keys, *(['C-m'] if accepted else [])]
    assert result == ('accepted' if accepted else 'unknown'), reasons


@pytest.mark.parametrize('harness', PICKERS)
@pytest.mark.parametrize('generation', [None, '', 'invalid'])
def test_watchers_refuse_missing_output_generation_in_every_picker(protocol, monkeypatch, harness, generation):
    fixture = PICKERS[harness]
    name = 'log-navigation' if harness == 'agy' else 'log'
    case = next(item for item in fixture['cases'] if item['case'] == name)
    result, keys, attempted, reasons = submit_picker(
        protocol, monkeypatch, fixture['before'], case['view'], case['text'], generation=generation)
    assert (result, keys, attempted, reasons) == ('unknown', [], [], ['completion_generation_unavailable'])


def agy_single_slash(text):
    fixture = PICKERS['agy']
    picker = next(case['view'] for case in fixture['cases'] if case['case'] == 'delegate')
    return {
        'meta': [*picker['meta'][:2], str(len('> ' + text)), *picker['meta'][3:]],
        'lines': [*(line.replace('/delegate', text) for line in picker['lines'][:-1]),
                  'accept-edits · Fixture Model (High) · high'],
    }


@pytest.mark.parametrize('text', ['/mcp', '/exit'])
@pytest.mark.parametrize('race', [None, 'dispatch'])
def test_legacy_tmux_confirms_the_stable_single_slash_picker(protocol, monkeypatch, text, race):
    before = PICKERS['agy']['before']
    after = before if text == '/exit' else {
        'meta': before['meta'],
        'lines': ['MCP Servers', '✓ fixture-server  Tools: fixture_tool',
                  'Keyboard: ↑/↓ Navigate  enter Actions  esc Exit', 'auto'],
    }
    result, keys, attempted, reasons = submit_picker(
        protocol, monkeypatch, before, agy_single_slash(text), text, after=after,
        generation='', race=race, prepare_mcp=text == '/mcp')
    assert attempted == ['C-m']
    if race:
        assert (result, keys, reasons) == ('unknown', [], ['screen_changed_before_key'])
    else:
        assert (result, keys, reasons) == ('accepted', ['C-m'], [])


@pytest.mark.parametrize('extra_row,changes_during_verification', [
    ('  /mcp-tools', False),
    ('  ↓ 1 more', False),
    ('  /mcp-tools', True),
], ids=['multiple', 'clipped', 'changed-menu'])
def test_legacy_tmux_refuses_ambiguous_single_slash_confirmation(
        protocol, monkeypatch, extra_row, changes_during_verification):
    view = agy_single_slash('/mcp')
    ambiguous = dict(view, lines=[*view['lines'][:4], extra_row, *view['lines'][5:]])
    result, keys, attempted, reasons = submit_picker(
        protocol, monkeypatch, PICKERS['agy']['before'],
        view if changes_during_verification else ambiguous, '/mcp',
        generation='', prepare_mcp=True, verified_view=ambiguous)
    assert (result, keys, attempted, reasons) == ('unknown', [], [], ['completion_generation_unavailable'])


@pytest.mark.parametrize('header_suffix,complete', [
    pytest.param('', True, id='plain'),
    pytest.param(' stale', True, id='stale-text'),
    pytest.param(' ▴', False, id='scroll-up'),
    pytest.param(' ▾', False, id='scroll-down'),
    pytest.param(' \x1b[38;5;145m▾\x1b[39m stale', False, id='styled-scroll-down'),
])
def test_legacy_tmux_dsh_requires_a_complete_picker(protocol, monkeypatch, header_suffix, complete):
    fixture = PICKERS['dsh']
    case = next(case for case in fixture['cases'] if case['case'] == 'delegate')
    snapshot = case['view']
    lines = [row + header_suffix if 'commands ·' in row else row for row in snapshot['lines']]
    picker = dict(snapshot, lines=lines)
    view = protocol['frame'](fixture_metadata(picker), lines, '%1')
    assert view.command_menu.candidates == (case['text'],)
    assert view.command_menu.complete is complete

    result, keys, attempted, reasons = submit_picker(
        protocol, monkeypatch, fixture['before'], picker, case['text'], generation='')
    if complete:
        assert (result, keys, attempted, reasons) == ('accepted', ['C-m'], ['C-m'], [])
    else:
        assert (result, keys, attempted, reasons) == ('unknown', [], [], ['completion_generation_unavailable'])


def test_legacy_tmux_does_not_accept_mcp_without_a_picker(protocol, monkeypatch):
    view = agy_single_slash('/mcp')
    picker_free = dict(view, lines=[*view['lines'][:3], PICKERS['agy']['before']['lines'][-1]])
    result, keys, attempted, reasons = submit_picker(
        protocol, monkeypatch, PICKERS['agy']['before'], picker_free, '/mcp',
        generation='', prepare_mcp=True)
    assert (result, keys, attempted, reasons) == ('unknown', [], [], ['completion_unverified'])


@pytest.mark.parametrize('generation', [None, 'invalid'])
def test_slash_preflight_needs_the_rest_of_the_key_state(protocol, monkeypatch, generation):
    result, keys, attempted, reasons = submit_picker(
        protocol, monkeypatch, PICKERS['agy']['before'], agy_single_slash('/exit'), '/exit',
        generation=generation)
    assert (result, keys, attempted, reasons) == ('refused', [], [], ['completion_generation_unavailable'])


@pytest.mark.parametrize('key', ['Up', 'Down', 'BSpace', 'Tab'])
def test_legacy_tmux_never_uses_picker_confirmation_for_other_keys(protocol, key):
    picker = agy_single_slash('/exit')
    metadata, lines = protocol['capture_text'](
        capture_reply([], fixture_metadata(picker), picker['lines'], generation=''))
    view = protocol['frame'](metadata, lines.splitlines(), '%1')
    assert protocol['observed_key_command']('%1', view, key, picker_before=view, picker_text='/exit') is None


@pytest.mark.parametrize('harness', PICKERS)
@pytest.mark.parametrize('command', ['/login', '/logout', '/clear', '/exit', '/quit'])
def test_sensitive_selection_requires_an_exact_draft(protocol, harness, command):
    before = PICKERS[harness]['before']
    base = protocol['frame'](fixture_metadata(before), before['lines'], '%1')
    draft = command[:-1]
    view = replace(base, draft=draft, selected=True, selected_command=command, command_ends_at_cursor=True)
    assert protocol['completion_problem'](view, draft) == 'completion-mismatch'
    assert protocol['picker_key'](view, draft) is None
    assert not protocol['ready'](view, draft)
    for key in ('C-m', 'Tab', 'Up', 'Down'):
        assert protocol['observed_key_command']('%1', view, key) is None


@pytest.mark.parametrize('race,reason,attempted', [
    ('capture', 'pane_changed', []),
    ('dispatch', 'screen_changed_before_key', ['Down']),
])
def test_picker_refuses_when_the_generation_changes(protocol, monkeypatch, race, reason, attempted):
    fixture = PICKERS['agy']
    case = next(item for item in fixture['cases'] if item['case'] == 'log-navigation')
    result, keys, observed, reasons = submit_picker(
        protocol, monkeypatch, fixture['before'], case['view'], case['text'], race=race)
    assert (result, keys, observed, reasons) == ('unknown', [], attempted, [reason])


def test_picker_refuses_enter_if_generation_disappears_after_a_move(protocol, monkeypatch):
    fixture = PICKERS['agy']
    case = next(item for item in fixture['cases'] if item['case'] == 'log-navigation')
    result, keys, attempted, reasons = submit_picker(
        protocol, monkeypatch, fixture['before'], case['view'], case['text'],
        moves=[dict(case['moves'][0], generation='')])
    assert (result, keys, attempted, reasons) == (
        'unknown', ['Down'], ['Down'], ['completion_generation_unavailable'],
    )


def test_antigravity_navigates_to_the_exact_delegate_candidate(protocol, monkeypatch):
    fixture = PICKERS['agy']
    case = next(item for item in fixture['cases'] if item['case'] == 'log-navigation')

    def delegate_snapshot(snapshot):
        return dict(snapshot, meta=[*snapshot['meta'][:2], str(len('> /delegate')), *snapshot['meta'][3:]],
                    lines=[line.replace('/logout', '/delegate-history').replace('/log', '/delegate')
                           for line in snapshot['lines']])

    result, keys, attempted, reasons = submit_picker(
        protocol, monkeypatch, fixture['before'], delegate_snapshot(case['view']), '/delegate',
        moves=[delegate_snapshot(case['moves'][0])])
    assert (result, keys, attempted, reasons) == ('accepted', ['Down', 'C-m'], ['Down', 'C-m'], [])
