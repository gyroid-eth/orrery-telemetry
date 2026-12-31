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
                  moves=(), after=None, generation='10', race=None, verified_view=None,
                  before_verified_capture=None, prepare_mcp=False, discard_unsubmitted=False,
                  initial_capture=None):
    stage = before if initial_capture is None else initial_capture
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
            if verifying and before_verified_capture is not None:
                snapshot = before_verified_capture(snapshot)
            observed_generation = snapshot.get('generation', generation)
            output = capture_reply(args, fixture_metadata(snapshot), snapshot['lines'], generation=observed_generation,
                                   changed=race == 'capture' and verifying, preparing=prepare_mcp)
            if stage is initial_capture:
                stage = before
        elif args[0] == 'load-buffer':
            assert input == text
        elif args[0] == 'paste-buffer':
            stage = view
        elif args[0] in ('if-shell', 'send-keys'):
            if args[0] == 'if-shell':
                assert admitted and protocol['KEY_STATE'] in args[4]
                assert args[6] == f'display-message -p {protocol["KEY_REFUSED"]}'
            key = effect_key(args)
            attempted.append(key)
            if race == 'dispatch' or race == 'repaint' and len(attempted) < 3:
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
    result = protocol['submit'](command, admit, '%1', text, on_wait=reasons.append, prepare_mcp=prepare_mcp,
                                discard_unsubmitted=discard_unsubmitted)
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


@pytest.mark.parametrize(('harness', 'generation'), [
    (harness, generation)
    for harness in PICKERS
    for generation in (None, '', 'invalid')
    if (harness, generation) != ('agy', '')
])
def test_watchers_refuse_unverifiable_picker_input(protocol, monkeypatch, harness, generation):
    fixture = PICKERS[harness]
    name = 'log-navigation' if harness == 'agy' else 'log'
    case = next(item for item in fixture['cases'] if item['case'] == name)
    result, keys, attempted, reasons = submit_picker(
        protocol, monkeypatch, fixture['before'], case['view'], case['text'], generation=generation)
    assert (result, keys, attempted, reasons) == ('unknown', [], [], ['completion_generation_unavailable'])


def agy_completed_slash(snapshot, text, *, separator=True):
    draft = '> ' + text + (' ' if separator else '')
    return {
        'meta': [*snapshot['meta'][:2], str(len(draft)), *snapshot['meta'][3:]],
        'lines': [snapshot['lines'][0], draft, snapshot['lines'][2], '? for shortcuts    plan'],
    }


@pytest.mark.parametrize('direction', ['Down', 'Up', None])
@pytest.mark.parametrize('wrapped', [False, True])
def test_legacy_tmux_agy_completes_exact_candidate_before_enter(protocol, monkeypatch, direction, wrapped):
    fixture = PICKERS['agy']
    case = next(item for item in fixture['cases'] if item['case'] == 'log-navigation')
    selected = case['moves'][0]
    start = case['view']
    if direction == 'Up':
        lines = list(start['lines'])
        lines[3] = selected['lines'][3]
        lines[5] = lines[5].replace('  /changelog', '> /changelog', 1)
        start = dict(start, lines=lines)
    elif direction is None:
        start = selected
    if wrapped:
        start, selected = [
            dict(snapshot, lines=[*snapshot['lines'][:5], '                セッション履歴を記録します',
                                  *snapshot['lines'][5:]])
            for snapshot in (start, selected)
        ]
    completed = agy_completed_slash(selected, case['text'])
    metadata, lines = protocol['capture_text'](
        capture_reply([], fixture_metadata(selected), selected['lines'], generation=''))
    view = protocol['frame'](metadata, lines.splitlines(), '%1')
    assert protocol['picker_key'](view, case['text']) == 'Tab'
    assert not protocol['ready'](view, case['text'])
    assert protocol['observed_key_command'](
        '%1', view, 'C-m', picker_before=view, picker_text=case['text']) is None

    expected = [*([direction] if direction else []), 'Tab', 'C-m']
    result, keys, attempted, reasons = submit_picker(
        protocol, monkeypatch, fixture['before'], start, case['text'],
        moves=[*([selected] if direction else []), completed], generation='')
    assert (result, keys, attempted, reasons) == ('accepted', expected, expected, [])


@pytest.mark.parametrize('effect,reason', [
    ('wrong-command', 'completion_mismatch'),
    ('no-separator', 'completion_mismatch'),
    ('menu-still-open', 'completion_mismatch'),
    ('no-key-state', 'completion_generation_unavailable'),
])
def test_legacy_tmux_agy_refuses_enter_after_unverified_tab(protocol, monkeypatch, effect, reason):
    fixture = PICKERS['agy']
    case = next(item for item in fixture['cases'] if item['case'] == 'log-navigation')
    selected = case['moves'][0]
    if effect == 'menu-still-open':
        completed = selected
    else:
        completed = agy_completed_slash(
            selected, '/logout' if effect == 'wrong-command' else case['text'],
            separator=effect != 'no-separator')
        if effect == 'no-key-state':
            completed['generation'] = None
    result, keys, attempted, reasons = submit_picker(
        protocol, monkeypatch, fixture['before'], case['view'], case['text'],
        moves=[selected, completed], generation='')
    assert (result, keys, attempted, reasons) == ('unknown', ['Down', 'Tab'], ['Down', 'Tab'], [reason])


def test_legacy_tmux_agy_rechecks_completed_draft_before_enter(protocol, monkeypatch):
    fixture = PICKERS['agy']
    case = next(item for item in fixture['cases'] if item['case'] == 'log-navigation')
    selected = case['moves'][0]
    completed = agy_completed_slash(selected, case['text'])
    saw_completion = False

    def redraw_before_enter(snapshot):
        nonlocal saw_completion
        if snapshot is completed:
            if saw_completion:
                return agy_completed_slash(selected, '/logout')
            saw_completion = True
        return snapshot

    result, keys, attempted, reasons = submit_picker(
        protocol, monkeypatch, fixture['before'], case['view'], case['text'],
        moves=[selected, completed], generation='', before_verified_capture=redraw_before_enter)
    assert saw_completion
    assert (result, keys, attempted, reasons) == (
        'unknown', ['Down', 'Tab'], ['Down', 'Tab'], ['completion_mismatch'],
    )


@pytest.mark.parametrize('selected', [False, True])
def test_legacy_tmux_agy_refuses_keys_for_incomplete_multi_candidate_picker(protocol, monkeypatch, selected):
    fixture = PICKERS['agy']
    case = next(item for item in fixture['cases'] if item['case'] == 'log-navigation')
    snapshot = case['moves'][0] if selected else case['view']
    clipped = dict(snapshot, lines=[*snapshot['lines'][:6], '  ↓ 1 more', *snapshot['lines'][6:]])
    result, keys, attempted, reasons = submit_picker(
        protocol, monkeypatch, fixture['before'], clipped, case['text'], generation='')
    assert (result, keys, attempted, reasons) == ('unknown', [], [], ['completion_generation_unavailable'])


def test_legacy_tmux_agy_does_not_enter_slash_prefix_without_observing_completion(protocol, monkeypatch):
    fixture = PICKERS['agy']
    case = next(item for item in fixture['cases'] if item['case'] == 'log-navigation')
    result, keys, attempted, reasons = submit_picker(
        protocol, monkeypatch, fixture['before'], agy_completed_slash(case['view'], case['text']),
        case['text'], generation='')
    assert (result, keys, attempted, reasons) == ('unknown', [], [], ['completion_unverified'])


def agy_single_slash(text):
    fixture = PICKERS['agy']
    picker = next(case['view'] for case in fixture['cases'] if case['case'] == 'delegate')
    return {
        'meta': [*picker['meta'][:2], str(len('> ' + text)), *picker['meta'][3:]],
        'lines': [*(line.replace('/delegate', text) for line in picker['lines'][:-1]),
                  'accept-edits · Fixture Model (High) · high'],
    }


@pytest.mark.parametrize('text', ['/mcp', '/exit'])
@pytest.mark.parametrize('race', [None, 'repaint', 'dispatch'])
@pytest.mark.parametrize('lower', [False, True])
def test_legacy_tmux_confirms_the_stable_single_slash_picker(protocol, monkeypatch, text, race, lower):
    before = PICKERS['agy']['before']
    after = before if text == '/exit' else {
        'meta': before['meta'],
        'lines': ['MCP Servers', '✓ fixture-server  Tools: fixture_tool',
                  'Keyboard: ↑/↓ Navigate  enter Actions  esc Exit', 'auto'],
    }
    view = agy_single_slash(text)
    if lower:
        view['lines'] = [line.lower() if '↑/↓' in line else line for line in view['lines']]
        if text == '/mcp':
            after['lines'][-2] = after['lines'][-2].lower()
    result, keys, attempted, reasons = submit_picker(
        protocol, monkeypatch, before, view, text, after=after,
        generation='', race=race, prepare_mcp=text == '/mcp')
    assert set(attempted) == {'C-m'}
    if race == 'dispatch':
        assert (result, keys, reasons) == ('unknown', [], ['screen_changed_before_key'])
    else:
        assert (result, keys, reasons) == ('accepted', ['C-m'], [])
        assert len(attempted) == (3 if race else 1)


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
    assert (result, keys, reasons) == ('unknown', [], [reason])
    assert set(observed) == set(attempted)  # Only the same unsent key was tried again.


@pytest.mark.parametrize('last_with_generation', ['initial', 'before-verification'])
def test_picker_refuses_first_arrow_if_generation_disappears(protocol, monkeypatch, last_with_generation):
    fixture = PICKERS['agy']
    case = next(item for item in fixture['cases'] if item['case'] == 'log-navigation')
    before, view = fixture['before'], case['view']
    without_generation = dict(view, generation='')
    if last_with_generation == 'initial':
        view = without_generation
    else:
        before = dict(before, generation='')
    result, keys, attempted, reasons = submit_picker(
        protocol, monkeypatch, before, view, case['text'], verified_view=without_generation)
    assert (result, keys, attempted, reasons) == ('unknown', [], [], ['completion_generation_unavailable'])


@pytest.mark.parametrize('last_with_generation', ['initial', 'before-verification'])
@pytest.mark.parametrize('generation', ['', None], ids=['no-generation', 'no-key-state'])
def test_slash_without_picker_refuses_enter_if_generation_disappears(
        protocol, monkeypatch, last_with_generation, generation):
    fixture = PICKERS['agy']
    text = '/help'
    view = agy_completed_slash(fixture['before'], text, separator=False)
    before = fixture['before']
    if last_with_generation == 'initial':
        view = dict(view, generation='')
    else:
        before = dict(before, generation='')
    final = dict(view, generation=generation)
    metadata, lines = protocol['capture_text'](
        capture_reply([], fixture_metadata(final), final['lines'], generation=generation))
    observed = protocol['frame'](metadata, lines.splitlines(), '%1')
    assert not observed.selected and observed.draft == text
    assert not observed.has_output_generation
    assert (observed.key_state is None) == (generation is None)

    result, keys, attempted, reasons = submit_picker(
        protocol, monkeypatch, before, view, text, verified_view=final)
    assert (result, keys, attempted, reasons) == ('unknown', [], [], ['completion_generation_unavailable'])


def test_picker_refuses_enter_if_generation_disappears_after_a_move(protocol, monkeypatch):
    fixture = PICKERS['agy']
    case = next(item for item in fixture['cases'] if item['case'] == 'log-navigation')
    result, keys, attempted, reasons = submit_picker(
        protocol, monkeypatch, fixture['before'], case['view'], case['text'],
        moves=[dict(case['moves'][0], generation='')])
    assert (result, keys, attempted, reasons) == (
        'unknown', ['Down'], ['Down'], ['completion_generation_unavailable'],
    )


def test_slash_generation_loss_after_the_lock_capture_refuses_before_paste(protocol, monkeypatch):
    initial = PICKERS['agy']['before']
    before = dict(initial, generation=None)
    view = dict(agy_completed_slash(before, '/help', separator=False), generation=None)
    result, keys, attempted, reasons = submit_picker(
        protocol, monkeypatch, before, view, '/help', initial_capture=initial, discard_unsubmitted=True)
    assert (result, keys, attempted, reasons) == ('refused', [], [], ['completion_generation_unavailable'])


def test_slash_generation_loss_survives_a_temporary_change_to_the_draft(protocol, monkeypatch):
    before = dict(PICKERS['agy']['before'], generation='')
    view = agy_completed_slash(before, '/help', separator=False)
    changed = dict(agy_completed_slash(before, '/helper', separator=False), generation=None)

    def drop_generation(snapshot):
        if snapshot is view and 'generation' not in view:
            view['generation'] = None
            return changed
        return snapshot

    result, keys, attempted, reasons = submit_picker(
        protocol, monkeypatch, before, view, '/help', before_verified_capture=drop_generation)
    assert (result, keys, attempted, reasons) == ('unknown', [], [], ['completion_generation_unavailable'])


def test_generation_loss_blocks_slash_cleanup_even_if_generation_returns(protocol, monkeypatch):
    before = PICKERS['agy']['before']
    view = agy_single_slash('/exit')
    dropped = False

    def drop_generation_once(snapshot):
        nonlocal dropped
        if snapshot is view and not dropped:
            dropped = True
            return dict(view, generation='')
        return snapshot

    result, keys, attempted, reasons = submit_picker(
        protocol, monkeypatch, before, view, '/exit', before_verified_capture=drop_generation_once,
        discard_unsubmitted=True)
    assert dropped
    assert (result, keys, attempted, reasons) == ('unknown', [], [], ['completion_generation_unavailable'])


def test_generation_guard_still_allows_cleanup_of_a_mismatched_slash_candidate(protocol, monkeypatch):
    before = PICKERS['agy']['before']
    view = agy_single_slash('/exit')
    view['lines'][3] = view['lines'][3].replace('/exit', '/exit-other')
    result, keys, attempted, reasons = submit_picker(
        protocol, monkeypatch, before, view, '/exit', discard_unsubmitted=True)
    assert (result, keys, attempted, reasons) == ('unknown', ['BSpace'], ['BSpace'], ['completion_mismatch'])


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
