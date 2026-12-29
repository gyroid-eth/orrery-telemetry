"""Selection evidence for the terminal submission used by the Mail watcher."""

import hashlib
import itertools
import json
import os
import runpy
import subprocess
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_pane_submission_pickers import FIXTURE_SOCKET, capture_reply, effect_key

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("start, expected", [("idle", "accepted"), ("draft", "refused")])
def test_watcher_replays_a_wrapped_hermes_rule(monkeypatch, tmp_path, start, expected):
    # Cropped ANSI rows from an isolated Hermes 0.22.2 capture after tmux
    # reflowed a 110-column rule into 64 and 46 columns.
    fixtures = json.loads(
        (Path(__file__).with_name("fixtures") / "hermes-wrapped-rule.json").read_text(encoding="utf-8")
    )
    submission = runpy.run_path(str(ROOT / "bin/lib/pane_submission.py"))
    submit = submission["submit"]
    scope = submit.__globals__
    monkeypatch.setitem(scope, "try_lock",
                        lambda _: os.open(tmp_path / "pane.lock", os.O_RDWR | os.O_CREAT, 0o600))
    ticks = itertools.count()
    monkeypatch.setitem(scope, "time", SimpleNamespace(
        monotonic=lambda: next(ticks) * .05, sleep=lambda _: None))
    text = "Fixture prompt 1A"
    screen = fixtures[start]
    effects = []
    reasons = []

    def metadata():
        return "\t".join([str(FIXTURE_SOCKET), "100", "%1", "200", *screen["meta"]])

    def command(*args, input=None):
        nonlocal screen
        operation = args[0]
        if operation == "display-message":
            capture = capture_reply(args, metadata(), screen["lines"], width=64)
            return subprocess.CompletedProcess(args, 0, capture, "")
        if operation == "load-buffer":
            assert input == text
        elif operation == "paste-buffer":
            screen = fixtures["echo"]
        elif operation == "send-keys":
            assert args[-1] == "C-m"
            screen = fixtures["idle"]
        else:
            assert operation == "delete-buffer"
        effects.append(operation)
        return subprocess.CompletedProcess(args, 0, "", "")

    view = submission["frame"](metadata(), screen["lines"], "%1")
    assert view.editor == "hermes"
    assert view.draft == ("" if start == "idle" else "Existing Hermes draft")
    assert view.empty is (start == "idle")
    assert submit(command, lambda: True, "%1", text, on_wait=reasons.append) == expected
    if expected == "accepted":
        assert effects == ["load-buffer", "paste-buffer", "send-keys", "delete-buffer"]
        assert not reasons
    else:
        assert not effects
        assert reasons == ["editor_not_empty"]


@pytest.mark.parametrize(('row', 'scrollbar'), [
    pytest.param(None, '', id='no-scrollbar'),
    pytest.param(1, '━━', id='menu-top-thumb'),
    pytest.param(2, ' ▾', id='selected-row-arrow'),
    pytest.param(3, '─', id='menu-bottom-track'),
    pytest.param(4, '━━', id='editor-top-thumb'),
    pytest.param(6, ' ▴', id='editor-bottom-arrow'),
])
def test_dsh_exit_picker_with_a_right_edge_scrollbar(row, scrollbar):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    width = 74
    top = '  ╭' + '─' * width + '╮'
    bottom = '  ╰' + '─' * width + '╯'
    command = '  ⌸ ❯ /exit'
    screen = [
        '  Example conversation text',
        '  ╭' + '─ commands · 1 items '.ljust(width, '─') + '╮',
        '  │' + ' ❯ exit     Close the example session'.ljust(width) + '│',
        bottom,
        top,
        command.ljust(width + 3) + '⛶',
        bottom,
    ]
    if row is not None:
        screen[row] += f'\x1b[38;5;145m{scrollbar}\x1b[39m'
    metadata = f'/tmp/fixture.sock\t100\t%1\t200\t5\t0\t{len(command)}\t1\tnode'
    view = submission['frame'](metadata, screen, '%1')
    assert view.editor == 'dsh'
    assert view.draft == view.selected_command == '/exit'
    assert view.command_ends_at_cursor and not view.draft_continues
    assert submission['completion_problem'](view, '/exit', operator=True) is None


def test_dsh_exit_picker_ignores_stale_text_outside_the_box():
    """The real refusal frame has one leftover character after the menu's ╮."""
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    fixture = Path(__file__).with_name('fixtures') / 'dsh-exit-menu-outside-text.ansi'
    meta_line, _, body = fixture.read_text(encoding='utf-8').partition('\n')
    meta = json.loads(meta_line)
    lines = body.splitlines()
    metadata = (f"/private/tmp/tmux-501/default\t1138\t{meta['pane']}\t19281\t{meta['cursor_y']}"
                f"\t0\t{meta['cursor_x']}\t1\tdsh")
    view = submission['frame'](metadata, lines, meta['pane'])
    assert view.editor == 'dsh' and view.draft == '/exit'
    assert view.selected_command == '/exit'
    assert submission['completion_problem'](view, '/exit', operator=True) is None

    # Only the stale text outside the border is ignored. A damaged row inside
    # the box still leaves the command unverified.
    damaged = [line.replace('❯ exit', '❯ exi') for line in lines]
    view = submission['frame'](metadata, damaged, meta['pane'])
    assert view.editor == 'dsh' and view.draft == '/exit'
    assert view.selected_command == '/exi'
    assert submission['completion_problem'](view, '/exit', operator=True) == 'completion-mismatch'


@pytest.mark.parametrize('race, attempts, accepted', [
    ('none', 1, True), ('repaint', 2, True), ('resize', 2, True),
    ('changed-choice', 1, False), ('always', None, False), ('unknown', 1, False),
])
def test_dsh_exit_enter_is_sent_only_with_current_picker_generation(tmp_path, monkeypatch, race, attempts, accepted):
    """The first attempt pastes /exit, confirms the boxed picker, and sends Enter."""
    runtime = runpy.run_path(str(ROOT / 'bin/lib/runtime_tmux.py'))
    submission = runtime['module_api']('pane_submission')
    fixture = Path(__file__).with_name('fixtures') / 'dsh-exit-menu-outside-text.ansi'
    meta_line, _, body = fixture.read_text(encoding='utf-8').partition('\n')
    meta = json.loads(meta_line)
    pane = meta['pane']
    with_picker = body.splitlines()
    empty = (Path(__file__).with_name('fixtures') / 'dsh-exit-after-refusal.txt').read_text(
        encoding='utf-8').splitlines()
    picker_metadata = (f"{FIXTURE_SOCKET}\t1138\t{pane}\t19281\t{meta['cursor_y']}"
                       f"\t0\t{meta['cursor_x']}\t1\tdsh")
    empty_metadata = (f"{FIXTURE_SOCKET}\t1138\t{pane}\t19281\t18"
                      f"\t0\t6\t1\tdsh")
    state = {'pasted': False, 'entered': False}
    keys = []

    def command(*args, **kwargs):
        if args[0] == 'display-message':
            assert not state['entered'], 'Exit must not wait for the editor to clear after Enter'
            if state['pasted']:
                metadata, screen = picker_metadata, with_picker
            else:
                metadata, screen = empty_metadata, empty
            resized = keys and race in ('resize', 'always', 'changed-choice')
            if resized and race == 'changed-choice':
                screen = [line.replace('❯ exit', '❯ exi') for line in screen]
            reply = capture_reply(args, metadata, screen, width=121 if resized else 120)
            return subprocess.CompletedProcess(args, 0, reply, '')
        if args[0] == 'paste-buffer':
            assert not state['pasted']
            state['pasted'] = True
        elif args[0] == 'if-shell' and effect_key(args) == 'C-m':
            keys.append(args[4])
            if race == 'unknown':
                return subprocess.CompletedProcess(args, 1, '', '')
            if race != 'none' and (len(keys) == 1 or race == 'always'):
                return subprocess.CompletedProcess(args, 0, submission['KEY_REFUSED'] + '\n', '')
            state['entered'] = True
        return subprocess.CompletedProcess(args, 0, '', '')

    lock = tmp_path / 'pane.lock'
    monkeypatch.setitem(submission['submit'].__globals__, 'try_lock',
                        lambda _view: os.open(lock, os.O_RDWR | os.O_CREAT, 0o600))
    reasons = []
    error, interrupted = runtime['submit_terminal_exit'](
        command, lambda: True, pane, on_refusal=lambda reason, frame: reasons.append((reason, frame)))
    assert not interrupted and state['pasted']
    assert len(keys) == attempts if attempts else len(keys) > 2
    if race == 'resize':
        assert keys[0] != keys[1]
    assert state['entered'] is accepted
    if not accepted:
        assert error == runtime['EXIT_COMMAND_UNCONFIRMED']
        (reason, captured), = reasons
        assert reason == ('enter_failed' if race == 'unknown' else 'screen_changed_before_key')
        if race in ('changed-choice', 'always'):
            assert captured['width'] == 121
            return
        assert captured['ansi'].splitlines() == with_picker
        assert captured['width'] == 120 and captured['cursor_y'] == int(meta['cursor_y'])
    else:
        assert error is None and reasons == []


@pytest.mark.parametrize(("prompt", "footer"), [
    ("> ", "? for shortcuts    Gemini 3.8 Flash · low"),
    ("> Auto mode: edits & safe commands auto-approved (shift+tab to cycle)", "auto · Gemini 3.8 Flash · low"),
])
def test_early_antigravity_footer_and_mcp_menu_are_recognized(prompt, footer):
    submission = runpy.run_path(str(ROOT / "bin/lib/pane_submission.py"))
    metadata = "/tmp/fixture.sock\t100\t%1\t200\t1\t0\t2\t1\tagy"
    border = "─" * 80
    blank = submission["frame"](metadata,
        [border, prompt, border, footer], "%1")
    assert blank.editor == "agy" and blank.empty
    menu = submission["frame"](metadata, [border, "> ", border, "MCP Servers",
        ">  ✓ orrery-mail  Tools: send_message", "Keyboard: ↑/↓ Navigate  enter Actions  esc Exit",
        "Gemini 3.8 Flash · low"], "%1")
    assert menu.slash_view == ("agy", "/mcp")


@pytest.mark.parametrize("matches", [True, False])
def test_watcher_samples_the_last_frame_only_when_draft_confirmation_fails(monkeypatch, tmp_path, matches):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    submit = submission['submit']
    monkeypatch.setitem(submit.__globals__, 'try_lock',
                        lambda view: os.open(tmp_path / 'pane.lock', os.O_RDWR | os.O_CREAT, 0o600))
    now = itertools.count()
    monkeypatch.setitem(submit.__globals__, 'time', SimpleNamespace(
        monotonic=lambda: next(now) * .03, sleep=lambda _: None))
    notice = 'ORRERY Mail notification: message from Fixture [normal]: Ready.'
    border = '─' * 80
    draft = ''
    observed, samples, reasons = [], [], []

    def command(*args, input=None):
        nonlocal draft
        output = ''
        if args[0] == 'display-message':
            lines = [f'Viewport {len(observed)}', '✻ Bug report drafted: fixture',
                     'clear text to review, send, or dismiss',
                     ' ' * 38 + '✘ Auto-update failed · Run claude doctor',
                     border, f'❯ {draft}', border, '1 feedback draft']
            metadata = f'/tmp/fixture.sock\t100\t%1\t200\t5\t0\t{len(draft) + 2}\t1\tclaude'
            observed.append((metadata, lines))
            output = '\n'.join([metadata, *lines, ''])
        elif args[0] == 'paste-buffer':
            draft = notice if matches else 'Different text left in the editor'
        elif args[0] == 'send-keys':
            assert matches and args[-1] == 'C-m'
            draft = ''
        return subprocess.CompletedProcess(args, 0, output, '')

    status = submit(command, lambda: True, '%1', notice, on_wait=reasons.append,
                    on_draft_failure=lambda metadata, lines: samples.append((metadata, lines)))
    assert status == ('accepted' if matches else 'unknown')
    assert reasons == ([] if matches else ['draft_not_confirmed'])
    assert samples == ([] if matches else observed[-1:])


@pytest.mark.parametrize('layout', ['feature-box', 'no-feedback', 'room-for-full'])
@pytest.mark.parametrize('legacy_metadata', [False, True])
def test_claude_pastes_only_the_notice_that_fits_the_viewport(monkeypatch, tmp_path, layout, legacy_metadata):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    submit = submission['submit']
    lock = tmp_path / 'pane.lock'
    monkeypatch.setitem(submit.__globals__, 'try_lock',
                        lambda _view: os.open(lock, os.O_RDWR | os.O_CREAT, 0o600))
    clock = itertools.count()
    monkeypatch.setitem(submit.__globals__, 'time', SimpleNamespace(
        monotonic=lambda: next(clock) * .05, sleep=lambda _: None))
    fixture = Path(__file__).with_name('fixtures') / 'claude-2.1.332-feature-feedback-preview-frame.txt'
    captured = [''] * 12 + fixture.read_text(encoding='utf-8').splitlines()
    start = next(i for i, row in enumerate(captured) if row.startswith('❯'))
    visible = ' '.join([captured[start][2:], *(row.strip() for row in captured[start + 1:])])
    notice = visible + ' and the remaining fixture notice has a final section.' * 3
    rule = captured[start - 1]
    above = captured[:start]
    if layout == 'no-feedback':
        above = [''] * (start - 1) + [rule]
    height = 52 if layout == 'room-for-full' else len(captured)
    draft = ''
    buffer = ''
    hide_lower = False
    actions = []

    def metadata(cursor):
        preparing = '' if legacy_metadata else '\t0'
        return f'/tmp/fixture.sock\t100\t%1\t200\t{cursor}\t0\t35\t1\tclaude{preparing}\t99\t{height}'

    # The captured viewport contains a prefix and no lower rule. A matching
    # prefix cannot prove the rest of the input or its ownership.
    excerpt = submission['frame'](metadata(len(captured) - 1), captured, '%1')
    assert excerpt.editor == 'claude'
    assert not submission['same_notice'](excerpt, notice)

    def tmux(*args, input=None):
        nonlocal buffer, draft
        action = args[0]
        stdout = ''
        if action == 'display-message':
            if draft == notice and height == len(captured):
                rows, cursor = above + captured[start:], len(captured) - 1
            else:
                body = textwrap.wrap(draft, width=80) or ['']
                rows = [*above, '❯\xa0' + body[0], *('  ' + line for line in body[1:]), rule]
                cursor = len(rows) - 2
                if hide_lower:
                    rows = [''] * (height - cursor - 1) + rows[:-1]
                    cursor = height - 1
                else:
                    rows.extend([''] * (height - len(rows)))
            stdout = '\n'.join([metadata(cursor), *rows, ''])
        elif action == 'load-buffer':
            buffer = input
        elif action == 'paste-buffer':
            draft = buffer
            actions.append(('paste', draft))
        elif action == 'send-keys':
            actions.append(('key', args[-1]))
            draft = ''
        return subprocess.CompletedProcess(args, 0, stdout, '')

    def attempt(text, admit=lambda: True):
        return submit(tmux, admit, '%1', text, claim_handoff=lambda **_: True)

    assert attempt(notice) == 'accepted'
    assert len(actions) == 2 and actions[-1] == ('key', 'C-m')
    pasted = actions[0][1]
    if layout == 'room-for-full':
        assert pasted == notice
        return
    assert 'Body preview: ' in pasted and pasted.endswith(submission['NOTICE_PREVIEW_END'])
    assert len(pasted) < len(notice)

    # Retain the receipt from a paste whose last admission check was interrupted.
    actions.clear()
    assert attempt(notice, admit=lambda: not draft) == 'unknown'
    assert actions == [('paste', pasted)]

    # The same preview from a different original notice cannot use our receipt.
    actions.clear()
    assert attempt(notice + ' Another notice.') == 'refused'
    assert not actions

    hide_lower = True
    assert attempt(notice) == 'refused'
    assert not actions
    hide_lower = False

    # After a resize, recover the exact payload already written. Never paste
    # the now-fitting full text into the editor or trim the preview again.
    height = 52
    assert attempt(notice) == 'accepted'
    assert actions == [('key', 'C-m')]


@pytest.mark.parametrize('mode', ['slow-echo', 'pending-match', 'pending-empty', 'pending-foreign'])
def test_watcher_gives_a_slow_paste_its_own_deadline_and_never_repastes_on_retry(monkeypatch, tmp_path, mode):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    submit = submission['submit']
    monkeypatch.setitem(submit.__globals__, 'try_lock',
                        lambda view: os.open(tmp_path / 'pane.lock', os.O_RDWR | os.O_CREAT, 0o600))
    now = 0.0

    def sleep(seconds):
        nonlocal now
        now += seconds

    monkeypatch.setitem(submit.__globals__, 'time', SimpleNamespace(monotonic=lambda: now, sleep=sleep))
    notice = 'ORRERY Mail notification: message from Fixture [normal]: Ready.'
    border = '─' * 80
    draft = {'pending-match': notice, 'pending-foreign': 'A human draft'}.get(mode, '')
    echo_at = None
    effects, reasons = [], []

    def command(*args, input=None):
        nonlocal draft, echo_at
        operation = args[0]
        output = ''
        if operation == 'display-message':
            if echo_at is not None and now >= echo_at:
                draft, echo_at = notice, None
            metadata = f'/tmp/fixture.sock\t100\t%1\t200\t1\t0\t{len(draft) + 2}\t1\tclaude'
            output = '\n'.join([metadata, border, f'❯ {draft}', border, ''])
        elif operation == 'load-buffer':
            sleep(4.25)
        elif operation == 'paste-buffer':
            effects.append('paste')
            echo_at = now + 1.5
        elif operation == 'send-keys':
            effects.append(args[-1])
            draft = ''
        return subprocess.CompletedProcess(args, 0, output, '')

    status = submit(command, lambda: True, '%1', notice, on_wait=reasons.append,
                    claim_handoff=lambda *, resuming: True, retry_pending=mode.startswith('pending'))
    expect = {
        'slow-echo': ('accepted', [], ['paste', 'C-m']),
        'pending-match': ('accepted', [], ['C-m']),
        'pending-empty': ('unknown', ['prior_delivery_unconfirmed'], []),
        'pending-foreign': ('refused', ['editor_not_empty'], []),
    }
    assert (status, reasons, effects) == expect[mode]


@pytest.mark.parametrize(('editor', 'body_length'), [
    ('agy', 111), ('claude', 111), ('codex', 111), ('dsh', 111), ('hermes', 111),
    ('hermes', 264), ('hermes', 2000),
])
@pytest.mark.parametrize('interleaving', [
    'left-in-editor', 'manual-enter', 'cleared', 'changed-draft', 'changed-inner-space',
])
def test_watcher_restarts_after_pasting_a_wrapped_notice(monkeypatch, tmp_path, editor, interleaving, body_length):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    submit = submission['submit']
    monkeypatch.setitem(submit.__globals__, 'try_lock',
                        lambda view: os.open(tmp_path / 'pane.lock', os.O_RDWR | os.O_CREAT, 0o600))
    now = itertools.count()
    monkeypatch.setitem(submit.__globals__, 'time', SimpleNamespace(
        monotonic=lambda: next(now) * .1, sleep=lambda seconds: None))
    body = ('Several words wrapped in the editor. ' * 60)[:body_length]
    text = ('ORRERY Mail notification: message from FixtureSender [normal]: Ready. '
            'Body preview: ' + body +
            'Fetch inbox to read the rest.')
    draft = ''
    effects = []

    class WatcherStopped(BaseException):
        pass

    border = '─' * 80
    layouts = {
        'agy': ([border], '> ', [border, 'Gemini 4 Argon · high']),
        'claude': ([border], '❯ ', [border]),
        'codex': ([], '› ', ['', '  GPT-6.2-Sol high · Context 32% left']),
        'dsh': ([border], '│ ❯ ', [border]),
        'hermes': ([' ☤ fixture-model │ 2K/20K', border], '❯ ', [border]),
    }
    before, prompt, after = layouts[editor]

    def command(*args, input=None):
        nonlocal draft
        operation = args[0]
        output = ''
        if operation == 'display-message':
            body = textwrap.wrap(draft, 70) or ['']
            lines = [*before, prompt+body[0], *body[1:], *after]
            position = len(before)+len(body)-1
            column = len(body[-1]) + (len(prompt) if len(body)==1 else 0)
            metadata = f'/tmp/fixture.sock\t100\t%1\t200\t{position}\t0\t{column}\t1\tzsh'
            assert submission['frame'](metadata, lines, '%1').editor == editor
            output = '\n'.join([metadata,*lines,''])
        elif operation == 'load-buffer':
            assert input == text
            effects.append('load')
        elif operation == 'paste-buffer':
            effects.append('paste')
            draft = text
            if effects.count('paste') == 1:
                raise WatcherStopped
        elif operation == 'send-keys':
            assert args[-1] == 'C-m' and draft == text
            effects.append('enter')
            draft = ''
        else:
            assert operation == 'delete-buffer'
        return subprocess.CompletedProcess(args, 0, output, '')

    with pytest.raises(WatcherStopped):
        submit(command, lambda: True, '%1', text)
    if interleaving in ('manual-enter', 'cleared'):
        draft = ''
        if interleaving == 'manual-enter':
            effects.append('manual enter')
    elif interleaving == 'changed-draft':
        draft += ' Another draft line.'
    elif interleaving == 'changed-inner-space':
        draft = draft.replace('message from', 'messagefrom')
    reasons = []
    outcome = submit(command, lambda: True, '%1', text, on_wait=reasons.append)
    expected = ['load', 'paste']
    if interleaving == 'left-in-editor':
        assert outcome == 'accepted'
        expected.append('enter')
    elif interleaving in ('manual-enter', 'cleared'):
        assert outcome == 'accepted'
        if interleaving == 'manual-enter':
            expected.append('manual enter')
        expected.extend(('load', 'paste', 'enter'))
    else:
        assert outcome == 'refused' and reasons == ['editor_not_empty']
    assert effects == expected


@pytest.mark.parametrize('terminator', ['\x1b\\', '\x07'])
def test_watcher_compares_link_labels_without_osc8_targets(terminator):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    metadata = '/tmp/fixture.sock\t100\t%1\t200\t1\t0\t16\t1\tzsh'
    start = f'\x1b]8;id=1;https://example.test/docs{terminator}'
    end = f'\x1b]8;;{terminator}'
    prefix = 'ORRERY Mail notification: message from FixtureSender [normal]: Docs.'
    lines = [f'› {prefix} {start}https://example.{end}',
             f'  {start}\x1b[32mtest/docs\x1b[0m{end}', '  Context 100% left']
    view = submission['frame'](metadata, lines, '%1')
    text = prefix + ' https://example.test/docs'
    assert view.draft == prefix + ' https://example.\n  test/docs'
    assert submission['ready'](view, text)
    assert submission['same_notice'](view, text)
    assert not submission['same_notice'](view, text.replace('/docs', '/other'))


@pytest.mark.parametrize('flags', [{'editor': None}, {'scrolled': True}, {'dsh_clipped': True}])
def test_watcher_does_not_resume_a_draft_it_cannot_fully_identify(flags):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    text = 'ORRERY Mail notification: message from FixtureSender [normal]: Ready.'
    view = submission['Frame'](Path('/tmp/fixture.sock'), 100, '%1', 200, text, False,
                               **({'editor': 'dsh'} | flags))
    assert not submission['same_notice'](view, text)


def test_watcher_does_not_resume_when_draft_has_rows_below_the_cursor():
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    metadata = '/tmp/fixture.sock\t100\t%1\t200\t0\t0\t20\t1\tzsh'
    text = 'ORRERY Mail notification: message from FixtureSender [normal]: Ready.'
    lines = [f'› {text}', '  A separate draft line below the cursor.', '  Context 100% left']
    view = submission['frame'](metadata, lines, '%1')
    assert view.draft == text and view.draft_continues
    assert not submission['same_notice'](view, text)


@pytest.mark.parametrize('width', [56, 100])
def test_watcher_confirms_a_wrapped_hermes_paste_card(width):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    notice = 'ORRERY Mail notification: message from FixtureSender [normal]: ' + 'あ' * 2000
    card = '❯ [Pasted text #1: 1 lines → /private/tmp/fixture-hermes-home/pastes/paste_1_140243.txt]'
    rows = ['☤ fixture · -- · 4s', '─' * width]
    rows.extend(card[offset:offset + width] for offset in range(0, len(card), width))
    cursor_row = len(rows) - 1
    cursor_col = len(rows[-1])
    metadata = f'/tmp/fixture.sock\t100\t%1\t200\t{cursor_row}\t0\t{cursor_col}\t1\tzsh'
    view = submission['frame'](metadata, rows, '%1')
    assert view.hermes
    assert submission['ready'](view, notice)
    assert not submission['ready'](view, notice + '\nA second line')


@pytest.mark.parametrize('editor', ['agy', 'claude', 'codex', 'dsh', 'hermes'])
def test_native_paste_summary_for_each_editor(editor):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    text = 'ORRERY Mail notification: message from Fixture [normal]: ' + '試🧪e\u0301 ⏎ ' * 260
    if editor in ('claude', 'dsh', 'hermes'):
        text += '\nSecond fixture line\nThird fixture line'
    border = '─' * 80
    layouts = {
        'agy': ([border], f'> [Pasted text #1 {len(text)} chars]', [border, 'plan · Gemini 4 Neon · high']),
        'claude': ([border], '❯ [Pasted text #1 +2 lines]', [border]),
        'codex': ([], f'› \x1b[38;5;6m[Pasted Content {len(text)} chars]\x1b[39m', ['Context 90% left']),
        'dsh': ([border], f'⌸ ❯ ▸ 3 lines・{len(text.encode("utf-16-le")) // 2} chars・'
                'ORRERY Mail notification…・hover to peek', [border]),
        'hermes': (['☤ fixture · -- · 4s', border],
                   '❯ [Pasted text #1: 3 lines → /tmp/fixture/pastes/paste_1_140243.txt]', [border]),
    }
    before, row, after = layouts[editor]
    column = len(submission['SGR'].sub('', row))
    metadata = f'/tmp/fixture.sock\t100\t%1\t200\t{len(before)}\t0\t{column}\t1\t{editor}'
    view = submission['frame'](metadata, [*before, row, *after], '%1')
    assert view.editor == editor and submission['ready'](view, text)
    if editor != 'claude':
        assert not submission['ready'](view, text + '\n🧪')


def test_agy_native_line_paste_summary_does_not_count_a_trailing_lf_twice():
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    text = '\n'.join(f'Fixture line {i}' for i in range(1, 17))
    border = '─' * 80

    def view(count):
        row = f'> [Pasted text #2 +{count} lines]'
        metadata = f'/tmp/fixture.sock\t100\t%1\t200\t1\t0\t{len(row)}\t1\tagy'
        observed = submission['frame'](metadata, [border, row, border, 'plan · Gemini 4 Neon · high'], '%1')
        assert observed.editor == 'agy' and observed.draft == row[2:]
        return observed

    assert submission['ready'](view(16), text)
    assert submission['ready'](view(16), text + '\n')
    assert not submission['ready'](view(15), text + '\n')
    assert not submission['ready'](view(17), text + '\n')


def test_watcher_confirms_a_long_dsh_notice_from_its_visible_end():
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    body = ('Several words wrapped in the dsh editor. ' * 60)[:2000]
    text = ('ORRERY Mail notification: message from FixtureSender [normal]: Ready. '
            'Body (complete; no inbox fetch needed): ' + body)
    visible = textwrap.wrap(text, 52)[-5:]
    border = '─' * 56
    rows = [border, '⌸ ❯ ' + visible[0], *visible[1:], border]
    metadata = '/tmp/fixture.sock\t100\t%1\t200\t5\t0\t46\t1\tdsh'
    view = submission['frame'](metadata, rows, '%1')
    assert view.dsh_clipped and len(view.draft) < len(text)
    assert submission['ready'](view, text)
    assert not submission['ready'](view, text + ' Different ending.')


@pytest.mark.parametrize(('visible_chars', 'accepted'), [(11, False), (20, True)])
def test_watcher_confirms_a_wide_character_suffix_in_dsh_welcome(visible_chars, accepted):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    body = ('日本語の通知本文と折り返しを確かめます。' * 100)[:2000]
    notice = 'ORRERY Mail notification: message from FixtureSender [normal]: ' + body
    border = '─' * 56
    rows = [border, '│ ❯ ' + body[-visible_chars:] + '  │', border]
    cursor_col = 4 + 2 * visible_chars
    metadata = f'/tmp/fixture.sock\t100\t%1\t200\t1\t0\t{cursor_col}\t1\tdsh'
    view = submission['frame'](metadata, rows, '%1')
    assert view.dsh_clipped
    assert submission['ready'](view, notice) is accepted
    assert not submission['ready'](view, notice + ' Different ending.')


@pytest.mark.parametrize(('case', 'layout'), [
    (case, layout)
    for case in ('fresh', 'retry', 'no-receipt', 'other-receipt', 'typed',
                 'wrong-lines', 'wrong-size', 'extra-draft')
    for layout in ('single-row', 'wrapped', 'preview')
] + [('wrong-preview', 'preview')])
def test_watcher_checks_dsh_paste_card_and_its_receipt(monkeypatch, tmp_path, case, layout):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    submit = submission['submit']
    frames = submit.__globals__
    lock = tmp_path / 'pane.lock'
    monkeypatch.setitem(frames, 'try_lock', lambda view: os.open(lock, os.O_CREAT | os.O_RDWR, 0o600))
    ticks = itertools.count()
    monkeypatch.setitem(frames, 'time', SimpleNamespace(
        monotonic=lambda: next(ticks) * .01, sleep=lambda _: None))
    text = 'ORRERY Mail notification: message from Tester [normal]: ' + '日本語🧪' * 200
    chars = len(text.encode('utf-16-le')) // 2 - (case == 'wrong-size')
    lines = 2 if case == 'wrong-lines' else 1
    top = '  ╭' + '─' * 40 + '╮'
    bottom = '  ╰' + '─' * 40 + '╯'
    editor = '  ⌸ ❯ ' + ' ' * 36 + '⛶'
    color, reset = ('', '') if case == 'typed' else ('\x1b[38;5;145m', '\x1b[39m')
    if layout == 'wrapped':
        pill_rows = [
            f'      {color}▸ {lines} lines・{chars} {reset} {color}・hover to {reset}',
            f'      {color}chars{reset}           {color}peek{reset}',
        ]
    elif layout == 'preview':
        preview = 'Different preview' if case == 'wrong-preview' else 'ORRERY Mail notification: me'
        pill_rows = [f'      {color}▸ {lines} lines・{chars} chars・{reset}'
                     f'{preview}{color}・hover to peek{reset}']
    else:
        pill_rows = [f'      {color}▸ {lines} lines・{chars} chars・hover to peek{reset}']
    if case == 'extra-draft':
        pill_rows[-1] += ' unrelated draft'
    idle = [top, editor, bottom]
    pending = [top, editor, *pill_rows, '', bottom]
    pending_cursor = len(pending) - (3 if layout == 'wrapped' else 2)
    screen = idle if case == 'fresh' else pending
    effects = []

    def tmux(*args, input=None):
        nonlocal screen
        operation = args[0]
        if operation == 'display-message':
            cursor = 1 if screen is idle else pending_cursor
            meta = f'/tmp/fixture.sock\t100\t%1\t200\t{cursor}\t0\t6\t1\tdsh'
            return subprocess.CompletedProcess(args, 0, '\n'.join([meta, *screen, '']), '')
        effects.append(operation)
        if operation == 'load-buffer':
            assert input == text
        if operation == 'paste-buffer':
            screen = pending
        if operation == 'send-keys':
            assert args[-1] == 'C-m'
            screen = idle
        return subprocess.CompletedProcess(args, 0, '', '')

    if case not in ('fresh', 'no-receipt'):
        meta = f'/tmp/fixture.sock\t100\t%1\t200\t{pending_cursor}\t0\t6\t1\tdsh'
        view = submission['frame'](meta, pending, '%1')
        receipt_text = text.replace('Tester', 'Sample') if case == 'other-receipt' else text
        lock.write_bytes(submission['_notice_paste_digest'](view, receipt_text))

    reasons = []
    result = submit(tmux, lambda: True, '%1', text, on_wait=reasons.append)
    if case == 'fresh':
        assert result == 'accepted' and effects == ['load-buffer', 'paste-buffer', 'send-keys', 'delete-buffer']
    elif case == 'retry':
        assert result == 'accepted' and effects == ['send-keys']
    else:
        assert result == 'refused' and not effects and reasons == ['editor_not_empty']


@pytest.mark.parametrize('editor,editor_text,selection,accepted', [
    ('claude', '/log', '/log', True),
    ('claude', '/log', '/login', False),
    ('claude', '/log', None, True),
    ('claude', '/log note', None, True),
    ('claude-wrapped', '/compact', '/compact', True),
    ('claude-wrapped', '/compact', '/compact-later', False),
    ('codex', '/compact', '/compact', True),
    ('codex', '/comp', '/compact', False),
    ('codex', '/compact', None, True),
    ('codex', 'A plain notice', None, True),
])
def test_watcher_submits_matching_or_picker_free_slash_draft(monkeypatch, editor, editor_text, selection, accepted):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    submit = submission['submit']
    paste = sent = False
    monkeypatch.setitem(submit.__globals__, 'try_lock', lambda view: os.open(os.devnull, os.O_RDONLY))

    def command(*args, input=None):
        nonlocal paste, sent
        screen = ''
        if args[0] == 'display-message':
            draft = editor_text if paste and not sent else ''
            active = paste and not sent and selection
            if editor.startswith('claude'):
                options = [f'  ❯ {selection}  selected', '    /other  unselected'] if active else []
                if active and editor == 'claude-wrapped':
                    # A narrow pane wraps long descriptions under their option.
                    options[1:1] = ['              description that wraps']
                    options.append('              another wrapped description')
                lines = [*options, '────────', f'❯ {draft}', '────────']
                cursor = len(options) + 1
            else:
                options = [f'\x1b[1;7m› {selection}  selected\x1b[0m', ''] if active else []
                lines = [*options, f'› {draft}', '  Context 100% left']
                cursor = len(options)
            command_name = 'claude' if editor.startswith('claude') else editor
            metadata = f'{FIXTURE_SOCKET}\t11\t%1\t12\t{cursor}\t0\t{len(draft)+2}\t1\t{command_name}'
            screen = capture_reply(args, metadata, lines)
        elif args[0] == 'load-buffer':
            assert input == editor_text
        elif args[0] == 'paste-buffer':
            paste = True
        elif args[0] in ('send-keys', 'if-shell'):
            assert not sent and effect_key(args) == 'C-m'
            sent = True
        else:
            assert args[0] == 'delete-buffer'
        return subprocess.CompletedProcess(args, 0, screen, '')

    now = itertools.count()
    monkeypatch.setitem(submit.__globals__, 'time', SimpleNamespace(
        monotonic=lambda: next(now) * .1, sleep=lambda seconds: None))
    result = submit(command, lambda: True, '%1', editor_text, deadline=12)
    assert paste and sent is accepted
    assert result == ('accepted' if accepted else 'unknown')


@pytest.mark.parametrize('styled,column,empty', [
    ('\x1b[39m❯\xa0\x1b[38;5;240mrun tests\x1b[39m', 2, True),
    ('\x1b[39m❯\xa0\x1b[38;5;240mrun tests\x1b[39m', 3, False),
    ('\x1b[39m❯\xa0\x1b[38;5;240m/rename\x1b[39m', 2, False),
    ('\x1b[39m❯\xa0run \x1b[38;5;240mtests\x1b[39m', 2, False),
    ('\x1b[39m❯\xa0\x1b[38;5;240mrun\x1b[39m tests', 2, False),
    ('\x1b[39m❯\xa0\x1b[38;5;63m/rename\x1b[39m \x1b[7m \x1b[0m\x1b[38;5;240m[name]\x1b[39m', 2, False),
    # Claude suggests a next prompt after a turn: dim text at the caret.
    ('\x1b[39m❯\xa0\x1b[2mrun the focused tests again\x1b[0m', 2, True),
    # A typed draft is never dim, wherever the caret is.
    ('\x1b[39m❯\xa0run the focused tests again', 2, False),
    ('\x1b[39m❯\xa0run the focused tests again', 29, False),
    # Typed text followed by a dim completion is still a draft.
    ('\x1b[39m❯\xa0run\x1b[2m the focused tests again\x1b[0m', 2, False),
])
def test_watcher_treats_claude_prompt_suggestion_as_empty(styled, column, empty):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    border = '─' * 24
    lines = [border, styled, border, '  fixture | Opus | ctx: 22% used']
    metadata = f'/tmp/fixture.sock\t100\t%1\t200\t1\t0\t{column}\t1\tclaude'
    assert submission['frame'](metadata, lines, '%1').empty is empty


@pytest.mark.parametrize('initial,protected', [
    ('Press up to edit queued messages', True),
    ('', False),
    ('\x1b[38;5;240mrun tests\x1b[39m', False),
    ('run tests', True),
])
def test_watcher_handles_claude_hints(monkeypatch, initial, protected):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    submit = submission['submit']
    monkeypatch.setitem(submit.__globals__, 'try_lock', lambda view: os.open(os.devnull, os.O_RDONLY))
    ticks = itertools.count()
    monkeypatch.setitem(submit.__globals__, 'time', SimpleNamespace(
        monotonic=lambda: next(ticks) * .01, sleep=lambda _: None))
    notice = 'ORRERY Mail notification: message from FixtureSender [normal]: Ready.'
    hint = 'Press up to edit queued messages'
    border = '─' * 80
    draft = initial
    effects = []
    phases = []
    waits = []

    def tmux(*args, input=None):
        nonlocal draft
        operation = args[0]
        if operation == 'display-message':
            column = len(draft) + 2 if draft == notice else 2
            metadata = f'{FIXTURE_SOCKET}\t100\t%1\t200\t2\t0\t{column}\t1\tclaude'
            rows = ['✻ Working…', border, f'❯ {draft}', border, '  esc to interrupt']
            return subprocess.CompletedProcess(args, 0, capture_reply(args, metadata, rows), '')
        effects.append(operation)
        if operation == 'load-buffer':
            assert input == notice
        elif operation == 'paste-buffer':
            draft = notice
        elif operation == 'send-keys':
            assert args[-1] == 'C-m'
            draft = hint
        return subprocess.CompletedProcess(args, 0, '', '')

    result = submit(tmux, lambda: True, '%1', notice, on_wait=waits.append,
                    on_trace=lambda *args: phases.append(args))
    assert draft == (initial if protected else hint)
    if protected:
        assert result == 'refused'
        assert not effects
        assert waits == ['editor_not_empty']
    else:
        assert result == 'accepted'
        assert not waits
        assert effects == ['load-buffer', 'paste-buffer', 'send-keys', 'delete-buffer']
        assert phases[-1] == ('confirm', 'empty_stable')


@pytest.mark.parametrize(('editor', 'busy', 'multiline'), [
    ('codex', False, False), ('codex', True, False), ('agy', False, False), ('agy', False, True),
])
def test_watcher_retries_its_own_folded_notice_after_a_transient_clear(
    monkeypatch, tmp_path, editor, busy, multiline,
):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    submit = submission['submit']
    lock = tmp_path / 'pane.lock'
    monkeypatch.setitem(submit.__globals__, 'try_lock',
                        lambda view: os.open(lock, os.O_RDWR | os.O_CREAT, 0o600))
    now = itertools.count()
    monkeypatch.setitem(submit.__globals__, 'time', SimpleNamespace(
        monotonic=lambda: next(now) * .03, sleep=lambda _: None))
    notice = 'ORRERY Mail notification: message from Fixture [normal]: ' + '日本語🧪' * 300
    if multiline:
        notice += '\nsecond line\nthird line'
    draft = {
        'codex': f'\x1b[38;5;6m[Pasted Content {len(notice)} chars]\x1b[39m',
        'agy': '[Pasted text #1 +3 lines]' if multiline else f'[Pasted text #1 {len(notice)} chars]',
    }[editor]
    idle = 'gpt-5.4 default · fixture'
    queue = '  \x1b[1mtab\x1b[0m to queue message          100% context left'
    screen = draft
    transient = False
    consume = False
    effects = []
    reasons = []

    def command(*args, input=None):
        nonlocal screen, transient
        operation = args[0]
        if operation == 'display-message':
            current = '' if transient else screen
            transient = False
            footer = queue if current and busy else idle
            if editor == 'agy':
                border = '─' * 80
                lines = [border, f'\x1b[94m>\x1b[39m {current}', border, 'plan · Gemini 4 Neon · high']
                row = 1
            else:
                lines = [f'\x1b[1m›\x1b[0m {current}', '', footer]
                row = 0
            column = 2 + len(submission['SGR'].sub('', current))
            meta = f'/tmp/fixture.sock\t100\t%1\t200\t{row}\t0\t{column}\t1\t{editor}'
            return subprocess.CompletedProcess(args, 0, '\n'.join([meta, *lines, '']), '')
        effects.append(operation if operation != 'send-keys' else args[-1])
        if operation == 'load-buffer':
            assert input == notice
        elif operation == 'paste-buffer':
            screen = draft
        elif operation == 'send-keys':
            if consume:
                screen = ''
            else:
                transient = True
        return subprocess.CompletedProcess(args, 0, '', '')

    # A pre-existing capsule, even with the exact length, has no owner receipt.
    assert submit(command, lambda: True, '%1', notice, on_wait=reasons.append) == 'refused'
    assert effects == [] and reasons == ['editor_not_empty']

    screen = ''
    key = 'Tab' if busy else 'C-m'
    assert submit(command, lambda: True, '%1', notice, on_wait=reasons.append) == 'unknown'
    assert effects == ['load-buffer', 'paste-buffer', key, 'delete-buffer']
    assert reasons[-1] == 'enter_not_confirmed' and screen == draft

    effects.clear()
    wrong_notice = notice.replace('Fixture', 'Another')
    assert len(wrong_notice) == len(notice)
    assert submit(command, lambda: True, '%1', wrong_notice, on_wait=reasons.append) == 'refused'
    assert effects == [] and reasons[-1] == 'editor_not_empty'

    consume = True
    assert submit(command, lambda: True, '%1', notice) == 'accepted'
    assert effects == [key] and screen == '' and not lock.read_bytes()


@pytest.mark.parametrize('editor', ['agy', 'claude', 'codex', 'dsh', 'hermes'])
def test_watcher_requires_a_stable_clear_after_the_submit_key(monkeypatch, tmp_path, editor):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    submit = submission['submit']
    scope = submit.__globals__
    monkeypatch.setitem(scope, 'try_lock',
                        lambda view: os.open(tmp_path / 'pane.lock', os.O_RDWR | os.O_CREAT, 0o600))
    ticks = itertools.count()
    monkeypatch.setitem(scope, 'time', SimpleNamespace(
        monotonic=lambda: next(ticks) * .05, sleep=lambda _: None))
    tail = 'A distinct notification ending for the redraw fixture.'
    notice = 'ORRERY Mail notification: message from Fixture [normal]: ' + tail
    identity = (Path('/tmp/fixture.sock'), 100, '%1', 200)
    frame = submission['Frame']
    empty = frame(*identity, '', False, editor=editor, bracketed=True)
    pending = frame(*identity, notice, False, editor=editor, bracketed=True)
    after_key = iter(())
    consumed = False
    keys = []
    reasons = []
    owned = []
    trace = []

    def capture(command, pane):
        return next(after_key, empty if consumed and keys else pending)

    def command(*args):
        nonlocal after_key
        assert args[0] == 'send-keys'
        keys.append(args[-1])
        after_key = iter([empty, pending] if not consumed else [empty])
        return subprocess.CompletedProcess(args, 0, '', '')

    monkeypatch.setitem(scope, 'capture', capture)
    assert submit(command, lambda: True, '%1', notice, on_wait=reasons.append,
                  on_owned_draft=owned.append, on_trace=lambda *event: trace.append(event)) == 'unknown'
    assert keys == ['C-m'] and reasons == ['enter_not_confirmed']
    assert owned == [pending]
    assert trace == [('paste', 'already_present'), ('submit', 'C-m:attempted'), ('submit', 'C-m:sent'),
                     ('confirm', 'checking'), ('confirm', 'empty_unconfirmed')]
    keys.clear()
    trace.clear()
    consumed = True
    assert submit(command, lambda: True, '%1', notice, on_trace=lambda *event: trace.append(event)) == 'accepted'
    assert keys == ['C-m']
    assert trace[-1] == ('confirm', 'empty_stable')


@pytest.mark.parametrize('transition', ['before-load', 'before-paste', 'after-paste'])
def test_watcher_waits_at_each_claude_compaction_boundary(monkeypatch, tmp_path, transition):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    submit = submission['submit']
    path = tmp_path / 'pane.lock'
    monkeypatch.setitem(submit.__globals__, 'try_lock', lambda _: os.open(path, os.O_RDWR | os.O_CREAT, 0o600))
    now = itertools.count()
    monkeypatch.setitem(submit.__globals__, 'time', SimpleNamespace(
        monotonic=lambda: next(now) * .05, sleep=lambda _: None))
    notice = 'ORRERY Mail notification: message from Fixture [normal]: Isolated summary.'
    rule = '─' * 80
    draft = ''
    active = transition == 'before-load'
    effects, waits, owned = [], [], []

    def tmux(*args, input=None):
        nonlocal draft, active
        action = args[0]
        if action == 'display-message':
            above = ['✽ Compacting conversation… (3s)', '  ⎿  Tip: Try this',
                     '      wrapped line', '', '     ● high · /effort'] if active else [
                         '✽ Compacting conversation… (3s)', 'Compacted while idle, before the prompt cache expired']
            footer = '⏸ manual mode on · esc to interrupt' if active else '⏸ manual mode on · ? for shortcuts'
            meta = f'/tmp/fixture.sock\t100\t%1\t200\t{len(above)+1}\t0\t{len(draft)+2}\t1\tclaude'
            screen = '\n'.join([meta, *above, rule, '❯\xa0' + draft, rule, footer, ''])
            return subprocess.CompletedProcess(args, 0, screen, '')
        effects.append(action)
        if action == 'load-buffer':
            assert input == notice
            active = transition == 'before-paste' and effects.count('load-buffer') == 1
        elif action == 'paste-buffer':
            draft = notice
            active = transition == 'after-paste'
        elif action == 'send-keys':
            assert args[-1] == 'C-m'
            draft = ''
        return subprocess.CompletedProcess(args, 0, '', '')

    result = submit(tmux, lambda: True, '%1', notice, on_wait=waits.append, on_owned_draft=owned.append)
    assert waits == ['editor_compacting']
    assert 'send-keys' not in effects
    if transition == 'after-paste':
        assert result == 'unknown' and len(owned) == 1
    else:
        assert result == 'refused' and not owned and 'paste-buffer' not in effects
    active = False
    if transition == 'after-paste':
        effects.clear()
        assert submit(tmux, lambda: True, '%1', notice) == 'accepted'
        assert effects == ['send-keys']


@pytest.mark.parametrize('layout', ['standalone', 'beside-effort'])
@pytest.mark.parametrize('changed', [None, 'new-capsule', 'typed-marker', 'foreign-footer', 'compacting'])
def test_claude_retry_needs_the_same_native_paste_capsule(monkeypatch, tmp_path, changed, layout):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    submit = submission['submit']
    path = tmp_path / 'pane.lock'
    monkeypatch.setitem(submit.__globals__, 'try_lock', lambda _: os.open(path, os.O_RDWR | os.O_CREAT, 0o600))
    now = itertools.count()
    monkeypatch.setitem(submit.__globals__, 'time', SimpleNamespace(
        monotonic=lambda: next(now) * .05, sleep=lambda _: None))
    notice = 'ORRERY Mail notification: message from Fixture [normal]: ' + 'long text ' * 160
    rule = '─' * 104
    transcript = []
    paste_hint = '  paste again to expand'
    if layout == 'beside-effort':
        captured = (Path(__file__).with_name('fixtures') / 'claude-2.1.332-feedback-paste-frame.txt')
        rows = captured.read_text(encoding='utf-8').splitlines()
        prompt = next(i for i, line in enumerate(rows) if line.startswith('❯'))
        transcript, rule, paste_hint = rows[:prompt-1], rows[prompt-1], rows[prompt+2]
    draft = ''
    native = True
    consume = False
    actions = []

    def tmux(*args, input=None):
        nonlocal draft
        action = args[0]
        if action == 'display-message':
            above = transcript
            if draft and changed == 'compacting':
                above = ['✳ Compacting conversation… (3s)', '  ⎿  Tip: Try this']
            meta = f'/tmp/fixture.sock\t100\t%1\t200\t{len(above)+1}\t0\t{len(draft)+2}\t1\tclaude'
            footer = paste_hint if draft and native else ''
            if consume and changed == 'foreign-footer':
                footer = '  paste again to expand                   unrelated text'
            screen = '\n'.join([meta, *above, rule, '❯\xa0' + draft, rule, footer, ''])
            return subprocess.CompletedProcess(args, 0, screen, '')
        actions.append(action)
        if action == 'paste-buffer':
            draft = '[Pasted text #1]'
        elif action == 'send-keys' and consume:
            draft = ''
        return subprocess.CompletedProcess(args, 0, '', '')

    owned = []
    draft = '[Pasted text #1]'
    assert submit(tmux, lambda: True, '%1', notice, on_owned_draft=owned.append) == 'refused'
    assert not actions and not owned
    draft = ''
    assert submit(tmux, lambda: True, '%1', notice, on_owned_draft=owned.append) == 'unknown'
    assert len(owned) == 1 and owned[0].claude_paste == draft
    if changed == 'compacting':
        assert owned[0].compacting and 'send-keys' not in actions
        changed = None
    actions.clear()
    if changed == 'new-capsule':
        draft = '[Pasted text #2]'
    native = changed != 'typed-marker'
    consume = True
    result = submit(tmux, lambda: True, '%1', notice)
    if changed:
        assert result == 'refused' and actions == []
    else:
        assert result == 'accepted' and actions == ['send-keys'] and not path.read_bytes()


def test_claude_records_a_capsule_that_appears_after_the_initial_render_budget(monkeypatch, tmp_path):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    submit = submission['submit']
    path = tmp_path / 'pane.lock'
    monkeypatch.setitem(submit.__globals__, 'try_lock', lambda _: os.open(path, os.O_RDWR | os.O_CREAT, 0o600))
    now = 0.0

    def sleep(seconds):
        nonlocal now
        now += seconds

    monkeypatch.setitem(submit.__globals__, 'time', SimpleNamespace(monotonic=lambda: now, sleep=sleep))
    notice = 'ORRERY Mail notification: message from Fixture [normal]: ' + 'long text ' * 160
    capsule = '[Pasted text #1]'
    rule = '─' * 104
    appears_at = None
    actions = []

    def tmux(*args, input=None):
        nonlocal appears_at
        operation = args[0]
        screen = ''
        if operation == 'display-message':
            draft = capsule if appears_at is not None and now >= appears_at else ''
            meta = f'/tmp/fixture.sock\t100\t%1\t200\t1\t0\t{len(draft)+2}\t1\tclaude'
            footer = 'paste again to expand                   ● high · /effort' if draft else ''
            screen = '\n'.join([meta, rule, '❯ ' + draft, rule, footer, ''])
        elif operation == 'paste-buffer':
            actions.append('paste')
            appears_at = now + 5.20
        elif operation == 'send-keys':
            assert now >= appears_at
            assert path.read_bytes().endswith(capsule.encode())
            actions.append(args[-1])
            appears_at = None
        return subprocess.CompletedProcess(args, 0, screen, '')

    assert submit(tmux, lambda: True, '%1', notice, claim_handoff=lambda *, resuming: True) == 'accepted'
    assert actions == ['paste', 'C-m']


@pytest.mark.parametrize('editor', ['agy', 'claude', 'codex', 'dsh', 'hermes'])
def test_spacing_marks_in_mail_use_a_bound_fetch_hint_only_in_codex(monkeypatch, tmp_path, editor):
    api = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    submit = api['submit']
    scope = submit.__globals__
    lock = tmp_path / 'pane.lock'
    monkeypatch.setitem(scope, 'try_lock', lambda _: os.open(lock, os.O_RDWR | os.O_CREAT, 0o600))
    ticks = itertools.count()
    monkeypatch.setitem(scope, 'time', SimpleNamespace(
        monotonic=lambda: next(ticks) * .05, sleep=lambda _: None))
    head = 'ORRERY Mail notification: message #619 from Fixture [normal]'
    notice = head + ': Demo' + api['NOTICE_COMPLETE'] + 'বাংলা العربية'
    expected = head + api['NOTICE_FETCH'] if editor == 'codex' else notice
    draft = ''
    actions = []

    def capture(*args, **kwargs):
        return api['Frame'](Path('/tmp/fixture.sock'), 100, '%1', 200, draft, False,
                            editor=editor, bracketed=True)

    def command(*args, input=None):
        nonlocal draft
        if args[0] == 'load-buffer':
            assert input == expected
        elif args[0] == 'paste-buffer':
            actions.append('paste')
            draft = expected + ' human edit'
        elif args[0] == 'send-keys':
            actions.append(args[-1])
            draft = ''
        return subprocess.CompletedProcess(args, 0, '', '')

    def attempt(text=notice):
        return submit(command, lambda: True, '%1', text, claim_handoff=lambda **_: True)

    monkeypatch.setitem(scope, 'capture', capture)
    assert attempt() == 'unknown'
    assert attempt() == 'refused'
    assert draft == expected + ' human edit'
    draft = expected
    assert attempt(notice + ' changed') == 'refused'
    if editor == 'codex':
        receipt = lock.read_bytes()
        lock.write_bytes(b'')
        assert attempt() == 'refused'
        lock.write_bytes(receipt)
    assert actions == ['paste']
    assert attempt() == 'accepted'
    assert actions == ['paste', 'C-m']
    waits = []
    assert submit(command, lambda: True, '%1', notice, claim_handoff=lambda **_: True,
                  enter_handoff=SimpleNamespace(enter_attempted=lambda: True),
                  on_wait=waits.append) == 'unknown'
    assert waits == ['prior_delivery_unconfirmed']
    assert actions == ['paste', 'C-m']


@pytest.mark.parametrize('editor', ['agy', 'claude', 'codex', 'dsh', 'hermes'])
def test_retry_does_not_paste_again_after_an_operator_clears_the_owned_draft(
    monkeypatch, tmp_path, editor,
):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    submit = submission['submit']
    scope = submit.__globals__
    monkeypatch.setitem(scope, 'try_lock',
                        lambda view: os.open(tmp_path / 'pane.lock', os.O_RDWR | os.O_CREAT, 0o600))
    frames = itertools.count()
    monkeypatch.setitem(scope, 'time', SimpleNamespace(
        monotonic=lambda: next(frames) * .05, sleep=lambda _: None))
    adapter = runpy.run_path(str(ROOT / 'bin/lib/runtime_tmux_consumer.py'))
    handoff = adapter['_NotificationHandoff']
    monkeypatch.setenv('AGENTSTACK_RUNTIME_DIR', str(tmp_path))
    signal = tmp_path / '41428.signal'
    signal.write_text('{}')
    st = signal.stat()
    signal_id = f'{st.st_dev}:{st.st_ino}:{st.st_mtime_ns}:{st.st_size}'
    notice = 'ORRERY Mail notification: message from Fixture [normal]: Check the fixture scope.'
    identity = (Path('/tmp/fixture.sock'), 100, '%1', 200)
    frame = submission['Frame']
    draft = ''
    calls = []
    reasons = []

    def capture(command, pane):
        return frame(*identity, draft, False, editor=editor, bracketed=True)

    def command(*args, input=None):
        nonlocal draft
        calls.append(args[0])
        if args[0] == 'paste-buffer':
            assert (tmp_path / 'notify-state.json').is_file()
            draft = notice
        if args[0] == 'send-keys':
            persisted = (tmp_path / 'notify-state.json').read_text()
            assert '"editor_submit_attempted": true' in persisted
        return subprocess.CompletedProcess(args, 0, '', '')

    def attempt(key='Fixture:41428', *, retry_pending=False):
        current = handoff(str(signal), signal_id, key)
        return submit(command, current.current, '%1', notice, on_wait=reasons.append,
                      claim_handoff=current.claim, enter_handoff=current, retry_pending=retry_pending)

    monkeypatch.setitem(scope, 'capture', capture)
    assert attempt() == 'unknown'
    assert reasons[-1] == 'enter_not_confirmed'
    assert calls.count('paste-buffer') == calls.count('send-keys') == 1

    for fast in (True, False):
        calls.clear()
        # Both a short probe and a later scan can see the same stale draft.
        assert attempt(retry_pending=fast) == 'unknown'
        assert reasons[-1] == 'enter_not_confirmed'
        assert not calls

    calls.clear()
    draft = ''  # The operator submitted or cleared the draft between watcher runs.
    assert attempt() == 'unknown' and reasons[-1] == 'prior_delivery_unconfirmed'
    assert 'paste-buffer' not in calls and 'send-keys' not in calls

    calls.clear()
    assert attempt('Fixture:41429') == 'unknown' and reasons[-1] == 'enter_not_confirmed'
    assert 'paste-buffer' in calls  # Identical text with its own signal key remains deliverable.

    calls.clear()
    signal.unlink()  # A fetch or a read can consume this hint during delivery.
    assert attempt() == 'refused'
    assert not calls


def test_watcher_reads_the_end_of_a_scrolled_claude_draft():
    # A tall draft scrolls inside Claude's frame and hides the prompt glyph.
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    rows = ['\x1b[38;5;244m───\x1b[39m \x1b[2m↑ 3 more\x1b[0m \x1b[38;5;244m' + '─' * 20,
            '\x1b[39m  the middle of a long notification that wraps',
            '  and ends here. Fetch inbox to read the rest.',
            '\x1b[38;5;244m' + '─' * 24,
            '  fixture | Opus | ctx: 22% used']
    metadata = '/tmp/fixture.sock\t100\t%1\t200\t2\t0\t48\t1\tclaude'
    view = submission['frame'](metadata, rows, '%1')
    assert view.scrolled and not view.empty
    text = ('ORRERY Mail notification: the start is hidden above, then '
            'the middle of a long notification that wraps and ends here. '
            'Fetch inbox to read the rest.')
    assert submission['ready'](view, text)
    assert not submission['ready'](view, 'A different prompt that ends elsewhere.')


def test_codex_reads_the_terminal_scroll_marker_without_stripping_typed_arrows():
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    footer = ['', '  GPT-6.1-Sol default · ~']
    metadata = '/tmp/fixture.sock\t100\t%1\t200\t2\t0\t30\t1\tzsh'
    text = ('ORRERY Mail notification: message from FixtureSender [normal]: Ready. Body preview: '
            'Segment 5 has stable identifying text for this specific mail. Fetch inbox to read the rest.')
    rows = ['\x1b[1m›\x1b[0m Segment 5 has stable identifying text for this      \x1b[2m↑',
            '\x1b[0m  specific mail.', '  Fetch inbox to read the rest.', *footer]
    view = submission['frame'](metadata, rows, '%1')
    assert view.editor == 'codex' and view.scrolled and not view.draft_continues
    assert '↑' not in view.draft and submission['ready'](view, text)
    assert not submission['same_notice'](view, text)

    rows[0] = rows[0].replace('\x1b[2m↑', '↑')
    typed = submission['frame'](metadata, rows, '%1')
    assert not typed.scrolled and '↑' in typed.draft

    rows[0] = rows[0].replace('↑', '\x1b[2m↑')
    rows[2] += '\x1b[2m↓'
    partial = submission['frame'](metadata, rows, '%1')
    assert partial.scrolled and partial.draft_continues
    assert not submission['same_notice'](partial, text)
    assert not submission['ready'](partial, text)


def test_codex_checks_a_fresh_paste_with_one_space_before_scroll_arrow():
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    # Captured Codex layout with the mail body and local path replaced.
    # The right-edge scroll marker has only one space after the inline newline.
    rows = [
        '\x1b[1m›\x1b[0m\x1b[48;2;30;30;30m 選択モードに切り替えると、一覧に確認用の項目が並びます。 ⏎ \x1b[2m↑',
        '  - 一覧の表示を確認する ⏎ - 画像：/Users/',
        '  fixture/project/.orrery-',
        '  input-images/capture.png ⏎  ⏎ 左側の一覧は、mail-',
        '  arrival の修正の後でも表示されます。 ⏎ - 結果を報告する',
        '  ⏎ - 変更はローカルに保存する',
        '',
        '  GPT-6.2-Sol high · Context 80% left',
    ]
    metadata = '/tmp/fixture.sock\t100\t%1\t200\t5\t0\t16\t1\tzsh'
    notice = (
        'ORRERY Mail notification: message from FixtureSender [normal]: 一覧の確認。 '
        'Body (complete; no inbox fetch needed): '
        '選択モードに切り替えると、一覧に確認用の項目が並びます。 ⏎ '
        '- 一覧の表示を確認する ⏎ - 画像：/Users/fixture/project/.orrery-input-images/capture.png '
        '⏎  ⏎ 左側の一覧は、mail-arrival の修正の後でも表示されます。 ⏎ - 結果を報告する '
        '⏎ - 変更はローカルに保存する'
    )
    view = submission['frame'](metadata, rows, '%1')
    assert view.editor == 'codex' and view.scrolled and not view.draft_continues
    assert submission['ready'](view, notice)
    assert not submission['same_notice'](view, notice)
    assert not submission['ready'](view, notice.replace('capture.png', 'other.png'))


def test_codex_checks_a_fresh_paste_with_scroll_arrow_attached_to_text():
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    # Captured Codex layout with the body replaced. The arrow directly follows
    # the last visible character of the first row.
    rows = [
        '\x1b[1m›\x1b[0m\x1b[48;2;30;30;30m 操作を撮り直す. Body (complete; no inbox fetch\x1b[2m↑',
        '  needed): 試験では、画面の切り',
        '  替えと確認を順に撮ってください。 ⏎ - 動画はスマホでも読めるようにします。',
        '  ⏎ - 完了したら結果を報告してください。',
        '',
        '  GPT-6.2-Sol high · Context 80% left',
        '                                    ⚠ 2 warnings · f2 to view',
    ]
    metadata = '/tmp/fixture.sock\t100\t%1\t200\t3\t0\t40\t1\tzsh'
    notice = (
        'ORRERY Mail notification: message from FixtureSender [normal]: '
        '操作を撮り直す. Body (complete; no inbox fetch needed): 試験では、画面の切り'
        '替えと確認を順に撮ってください。 ⏎ - 動画はスマホでも読めるようにします。 '
        '⏎ - 完了したら結果を報告してください。'
    )
    view = submission['frame'](metadata, rows, '%1')
    assert view.scrolled and '↑' not in view.draft
    assert submission['ready'](view, notice)
    assert not submission['same_notice'](view, notice)
    assert not submission['ready'](view, notice.replace('スマホ', 'デスクトップ'))


@pytest.mark.parametrize('editor', ['agy', 'claude', 'codex', 'dsh', 'hermes'])
def test_watcher_cannot_claim_or_send_a_scrolled_draft_with_a_matching_tail(monkeypatch, tmp_path, editor):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    submit = submission['submit']
    frames = submit.__globals__
    monkeypatch.setitem(frames, 'try_lock',
                        lambda view: os.open(tmp_path / 'pane.lock', os.O_RDWR | os.O_CREAT, 0o600))
    # A human can use the same closing text with a different hidden prefix.
    trailer = ' ... Fetch inbox to read the rest.'
    body = '日本語の通知本文と折り返しを確かめます。Fixture 41097 shows the right ending.'
    notice = ('ORRERY Mail notification: message from FixtureSender [normal]: Ready. Body preview: '
              + body + trailer)
    draft = '本語の通知本文と折り返しを確かめます。\nFixture 41097 shows the right ending.' + trailer
    frame = submission['Frame']
    identity = (Path('/tmp/fixture.sock'), 100, '%1', 200)
    pending = frame(*identity, draft, False, editor=editor, bracketed=True,
                    scrolled=editor != 'dsh', dsh_clipped=editor == 'dsh')
    operations = []
    reasons = []
    owned = []
    monkeypatch.setitem(frames, 'capture', lambda command, pane: pending)

    def command(*args):
        operations.append(args)
        return subprocess.CompletedProcess(args, 0, '', '')

    result = submit(command, lambda: True, '%1', notice, on_wait=reasons.append, on_owned_draft=owned.append,
                    claim_handoff=lambda *, resuming: resuming)
    assert result == 'refused' and not operations and not owned and reasons == ['editor_not_empty']


@pytest.mark.parametrize('case', [
    'fresh', 'colorless', 'retry', 'different', 'typed-marker', 'cursor-inside', 'more-below', 'no-agy-footer',
])
def test_watcher_submits_a_scrolled_agy_mail_notice(monkeypatch, tmp_path, case):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    submit = submission['submit']
    monkeypatch.setitem(submit.__globals__, 'try_lock',
                        lambda view: os.open(tmp_path / 'pane.lock', os.O_RDWR | os.O_CREAT, 0o600))
    ticks = itertools.count()
    monkeypatch.setitem(submit.__globals__, 'time', SimpleNamespace(
        monotonic=lambda: next(ticks) * .01, sleep=lambda _: None))
    border = '\x1b[90m' + '─' * 80
    footer = '\x1b[39mauto · Gemini 4 Neon (XHigh) · xhigh'
    if case == 'retry':
        footer = '\x1b[39m? for shortcuts  Gemini 4 Neon (XHigh) · xhigh'
    idle = [border, '\x1b[94m>\x1b[39m ', border, footer]
    marker = '\x1b[94m>\x1b[39m \x1b[90m↑ 7 more lines\x1b[39m'
    tail = [
        '  保存）、そのあと別の画面で開いて内容を確認します。',
        '  最後に識別用の印を記録します。',
    ]
    notice = ('ORRERY Mail notification: message from FixtureSender [normal]: 作業の確認。 '
              'Body (complete; no inbox fetch needed): 見本を作成（' + ' '.join(s.strip() for s in tail))
    column = 2 + sum(2 if ord(c) > 127 else 1 for c in tail[-1].strip())
    if case == 'different':
        tail[-1] = tail[-1].replace('印', '値')
    elif case == 'typed-marker':
        marker = '> ↑ 7 more lines'
    elif case == 'cursor-inside':
        column -= 2
    after = [border, footer]
    if case == 'more-below':
        after.insert(0, '  \x1b[90m↓ 2 more lines\x1b[39m')
    elif case == 'no-agy-footer':
        after[1] = 'Unrelated status'
    scrolled = [border, marker, *tail, *after]
    if case == 'colorless':
        idle = [submission['SGR'].sub('', row) for row in idle]
        scrolled = [submission['SGR'].sub('', row) for row in scrolled]
    screen = idle if case in ('fresh', 'colorless') else scrolled
    effects = []

    def tmux(*args, input=None):
        nonlocal screen
        operation = args[0]
        if operation == 'display-message':
            position = '1\t0\t2' if screen is idle else f'3\t0\t{column}'
            metadata = f'/tmp/fixture.sock\t100\t%1\t200\t{position}\t1\tagy'
            return subprocess.CompletedProcess(args, 0, '\n'.join([metadata, *screen, '']), '')
        effects.append(operation)
        if operation == 'load-buffer':
            assert input == notice
        elif operation == 'paste-buffer':
            screen = scrolled
        elif operation == 'send-keys':
            assert args[-1] == 'C-m'
            screen = idle
        return subprocess.CompletedProcess(args, 0, '', '')

    result = submit(tmux, lambda: True, '%1', notice)
    if case in ('fresh', 'colorless'):
        assert result == 'accepted' and effects == ['load-buffer', 'paste-buffer', 'send-keys', 'delete-buffer']
    else:
        assert result == 'refused' and not effects


@pytest.mark.parametrize('case', ['fresh', 'retry', 'different', 'cursor-inside'])
@pytest.mark.parametrize('compact', [False, True])
def test_watcher_submits_a_hermes_notice_with_its_prompt_scrolled_off(monkeypatch, case, compact):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    submit = submission['submit']
    monkeypatch.setitem(submit.__globals__, 'try_lock', lambda view: os.open(os.devnull, os.O_RDONLY))
    ticks = itertools.count()
    monkeypatch.setitem(submit.__globals__, 'time', SimpleNamespace(
        monotonic=lambda: next(ticks) * .01, sleep=lambda _: None))
    border = '─' * 80
    status = ' ☤ fixture-model │ ~18.6K/1M │ [░░░░░░░░░░] ~2% ─ Fetch canonical task'
    bottom = [] if compact else [border]
    idle = [status, border, '❯ ', *bottom]
    tail = [
        'ox fetch needed): This is a synthetic initial task.',
        'Report the price and arrival date of the blue bicycle.',
        'Add each result on its own row, keeping the file unchanged.',
        'Use the named inventory in the current fixture.',
        'If any details are missing, record what was unavailable.',
        'Finish by confirming the result to the fixture parent.',
        'The final comparison goes in the reply only.',
        'Unique marker: HERMES-FIXTURE-4917.',
    ]
    notice = ('ORRERY Mail notification: message from FixtureSender [normal]: Initial task. '
              'Body (complete; no inb' + ' '.join(tail))
    draft = tail[:]
    if case == 'different':
        draft[-1] = 'Unique marker: HERMES-FIXTURE-4918.'
    pending = [status, border, *draft, *bottom]
    screen = idle if case == 'fresh' else pending
    effects = []
    reasons = []

    def tmux(*args, input=None):
        nonlocal screen
        operation = args[0]
        if operation == 'display-message':
            row = len(screen) - 1 - len(bottom)
            column = (2 if screen is idle or case == 'cursor-inside' else len(draft[-1]))
            metadata = f'/tmp/fixture.sock\t100\t%1\t200\t{row}\t0\t{column}\t\tbash'
            return subprocess.CompletedProcess(args, 0, '\n'.join([metadata, *screen, '']), '')
        effects.append(operation)
        if operation == 'load-buffer':
            assert input == notice
        elif operation == 'paste-buffer':
            screen = pending
        elif operation == 'send-keys':
            assert args[-1] == 'C-m'
            screen = idle
        return subprocess.CompletedProcess(args, 0, '', '')

    result = submit(tmux, lambda: True, '%1', notice, on_wait=reasons.append)
    if case == 'fresh':
        assert result == 'accepted' and not reasons
        assert effects == ['load-buffer', 'paste-buffer', 'send-keys', 'delete-buffer']
    else:
        assert result == 'refused' and not effects
        assert reasons == ['editor_not_empty']


@pytest.mark.parametrize('previous_width', [44, 46])
def test_hermes_scrolled_draft_caret_after_an_exact_width_row(previous_width):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    border = '─' * 46
    rows = ['☤ fixture · 16s', border, *['日本語'] * 6, '終' * (previous_width // 2), '']
    metadata = '/tmp/fixture.sock\t100\t%1\t200\t9\t0\t0\t1\thermes'
    observed = submission['frame'](metadata, rows, '%1')
    text = 'ORRERY Mail notification: message from Tester [normal]: ' + ''.join(rows[2:])
    assert submission['ready'](observed, text) is (previous_width == 46)


def test_expired_submit_after_load_still_deletes_its_buffer(monkeypatch):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    submit = submission['submit']
    monkeypatch.setitem(submit.__globals__, 'try_lock', lambda view: os.open(os.devnull, os.O_RDONLY))
    now = 0
    loaded = []
    deleted = []
    reasons = []

    def command(*args, input=None):
        nonlocal now
        screen = ''
        if args[0] == 'display-message':
            screen = '/tmp/fixture.sock\t100\t%1\t200\t0\t0\t2\t1\tclaude\n❯ '
        elif args[0] == 'load-buffer':
            loaded.append(args[2])
            now = 6
        else:
            assert args[0] == 'delete-buffer'
            deleted.append(args[2])
        return subprocess.CompletedProcess(args, 0, screen, '')

    monkeypatch.setitem(submit.__globals__, 'time', SimpleNamespace(monotonic=lambda: now))
    assert submit(command, lambda: True, '%1', 'Fixture notice', on_wait=reasons.append) == 'refused'
    assert reasons == ['submission_deadline']
    assert len(loaded) == 1 and loaded == deleted


def _wrapped_hermes_rows(text, width=64):
    """Rows prompt_toolkit draws for one line, including the caret's space."""
    from unicodedata import east_asian_width

    rows, current, column = [], [], 0
    for char in '❯ ' + text + ' ':
        cells = 2 if east_asian_width(char) in ('F', 'W') else 1
        if column + cells > width:
            rows.append(''.join(current))
            current, column = [], 0
        current.append(char)
        column += cells
    rows.append(''.join(current))
    return rows


@pytest.mark.parametrize('width,pieces', [(64, 24), (49, 3)])
def test_hermes_reads_a_wrapped_japanese_notice_whose_caret_row_is_clipped(width, pieces):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    notice = ('ORRERY Mail notification: message from ProOpus [normal]: 作業の確認。 '
              'Body (complete; no inbox fetch needed): '
              + '保存）、そのあと別の画面で開いて内容を確認します。' * pieces
              + ' 最後に識別用の印を記録します。')
    rows = _wrapped_hermes_rows(notice, width)
    # A wide character wraps one cell early, so the cell count undercounts the
    # rows. The composer height is that count, which leaves the caret row below
    # the widget: prompt_toolkit reports no position at all (0,0). Only the
    # rows above the caret are drawn.
    from unicodedata import east_asian_width
    cells = sum(2 if east_asian_width(c) in ('F', 'W') else 1 for c in '❯ ' + notice + ' ')
    height = min(8, max(1, -(-cells // width)))
    assert len(rows) > height
    visible = rows[-height - 1:-1]
    assert len(visible) == height
    screen = [' ☤ fixture · 2%', '─' * width, *visible, '─' * width]
    metadata = f'/tmp/fixture.sock\t100\t%1\t200\t0\t0\t0\t1\thermes'
    view = submission['frame'](metadata, screen, '%1')
    assert view is not None and view.hermes and view.bottom_clipped
    assert submission['ready'](view, notice)
    # The withheld row is part of the notice: a different ending is refused.
    assert not submission['ready'](view, notice.replace('記録します', '記録しました'))


def _clipped_hermes_fixture(submission, notice, *, width=64):
    rows = _wrapped_hermes_rows(notice, width)
    visible = rows[-9:-1]
    status = ' ☤ fixture · 2%'
    border = '─' * width
    pending = [status, border, *visible, border]
    idle = [status, border, '❯ ', border]
    return pending, idle


@pytest.mark.parametrize(('separator', 'hint_name', 'visible_body_cells'), [
    (' ... ', 'NOTICE_PREVIEW_HINT', 0),
    (' ... ', 'NOTICE_PREVIEW_HINT', 25),
    ('. ', 'NOTICE_FETCH_HINT', 23),
    ('. ', 'NOTICE_FETCH_HINT', 24),
])
def test_hermes_needs_identity_evidence_before_a_clipped_notice_trailer(
        separator, hint_name, visible_body_cells):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    width = 44
    head = 'ORRERY Mail notification: message #42 from Sender [normal]: Subject'
    if hint_name == 'NOTICE_PREVIEW_HINT':
        head += submission['NOTICE_PREVIEW']
    hint = submission[hint_name]
    hint_column = visible_body_cells + len(separator) if visible_body_cells else 0
    padding = (hint_column - 2 - len(head) - len(separator)) % width
    body = 'A' * (width + padding)
    notice = head + body + separator + hint
    other = notice.replace('#42', '#43').replace(body, 'B' * len(body))
    visible = _wrapped_hermes_rows(notice, width)[-2].strip()
    assert len(visible) - len(visible.lstrip('A')) == visible_body_cells
    assert hint[:12] in visible and hint not in visible
    screen = [' ☤ fixture · 2%', '─' * width, visible, '─' * width]
    metadata = f'{FIXTURE_SOCKET}\t100\t%1\t200\t0\t0\t0\t1\thermes'
    view = submission['frame'](metadata, screen, '%1')
    assert view is not None and view.hermes and view.bottom_clipped
    assert not submission['same_notice'](view, other, allow_clipped=True)
    assert not submission['ready'](view, other)
    assert submission['ready'](view, notice) is (visible_body_cells >= 24)


@pytest.mark.parametrize('owned', [True, False])
def test_watcher_recovers_only_its_own_clipped_hermes_draft(monkeypatch, tmp_path, owned):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    submit = submission['submit']
    lock = tmp_path / 'pane.lock'
    monkeypatch.setitem(submit.__globals__, 'try_lock', lambda view: os.open(lock, os.O_RDWR | os.O_CREAT, 0o600))
    ticks = itertools.count()
    monkeypatch.setitem(submit.__globals__, 'time', SimpleNamespace(
        monotonic=lambda: next(ticks) * .05, sleep=lambda _: None))
    notice = ('ORRERY Mail notification: message from FixtureSender [normal]: 作業の確認。 '
              'Body (complete; no inbox fetch needed): '
              + '保存）、そのあと別の画面で開いて内容を確認します。' * 24
              + ' 最後に識別用の印を記録します。')
    pending, idle = _clipped_hermes_fixture(submission, notice)
    screen = pending
    effects, reasons, owned_drafts = [], [], []

    empty = submission['frame']('/tmp/fixture.sock\t100\t%1\t200\t2\t0\t2\t1\thermes', idle, '%1')
    if owned:
        digest = submission['_notice_paste_digest'](empty, notice)
        assert digest
        lock.write_bytes(digest)

    def tmux(*args, input=None):
        nonlocal screen
        operation = args[0]
        if operation == 'display-message':
            # The clipped screen has no mapped caret; the idle composer does.
            row, column = (2, 2) if screen is idle else (0, 0)
            metadata = f'/tmp/fixture.sock\t100\t%1\t200\t{row}\t0\t{column}\t1\thermes'
            return subprocess.CompletedProcess(args, 0, '\n'.join([metadata, *screen, '']), '')
        effects.append(operation)
        if operation == 'send-keys':
            assert args[-1] == 'C-m'
            screen = idle
        return subprocess.CompletedProcess(args, 0, '', '')

    result = submit(tmux, lambda: True, '%1', notice, on_wait=reasons.append,
                    on_owned_draft=owned_drafts.append)
    if owned:
        assert result == 'accepted' and effects == ['send-keys']
        assert not reasons
    else:
        assert result == 'refused' and not effects
        assert reasons == ['editor_not_empty']


def test_watcher_submits_a_fresh_notice_whose_caret_row_is_clipped(monkeypatch, tmp_path):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    submit = submission['submit']
    monkeypatch.setitem(submit.__globals__, 'try_lock',
                        lambda view: os.open(tmp_path / 'pane.lock', os.O_RDWR | os.O_CREAT, 0o600))
    ticks = itertools.count()
    monkeypatch.setitem(submit.__globals__, 'time', SimpleNamespace(
        monotonic=lambda: next(ticks) * .05, sleep=lambda _: None))
    notice = ('ORRERY Mail notification: message from FixtureSender [normal]: 作業の確認。 '
              'Body (complete; no inbox fetch needed): '
              + '保存）、そのあと別の画面で開いて内容を確認します。' * 24
              + ' 最後に識別用の印を記録します。')
    pending, idle = _clipped_hermes_fixture(submission, notice)
    screen = idle
    effects, reasons = [], []

    def tmux(*args, input=None):
        nonlocal screen
        operation = args[0]
        if operation == 'display-message':
            row, column = (2, 2) if screen is idle else (0, 0)
            metadata = f'/tmp/fixture.sock\t100\t%1\t200\t{row}\t0\t{column}\t1\thermes'
            return subprocess.CompletedProcess(args, 0, '\n'.join([metadata, *screen, '']), '')
        effects.append(operation)
        if operation == 'load-buffer':
            assert input == notice
        elif operation == 'paste-buffer':
            screen = pending
        elif operation == 'send-keys':
            assert args[-1] == 'C-m'
            screen = idle
        return subprocess.CompletedProcess(args, 0, '', '')

    assert submit(tmux, lambda: True, '%1', notice, on_wait=reasons.append) == 'accepted'
    assert not reasons
    assert effects == ['load-buffer', 'paste-buffer', 'send-keys', 'delete-buffer']


NOTICE_FOR_RECEIPT = ('ORRERY Mail notification: message from FixtureSender [normal]: '
                      'A short receipt fixture. Body (complete; no inbox fetch needed): Do the thing.')


def _receipt_screen(submission, notice):
    status = ' ☤ fixture · 2%'
    border = '─' * 100
    idle = [status, border, '❯ ', border]
    pending = [status, border, '❯ ' + notice, border]
    return idle, pending


def test_watcher_stops_without_touching_the_pane_when_the_mail_was_read(monkeypatch):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    submit = submission['submit']
    calls, waits = [], []
    result = submit(lambda *args, **kwargs: calls.append(args),
                    lambda: True, '%1', NOTICE_FOR_RECEIPT,
                    on_wait=waits.append, message_read=lambda: 'read')
    assert result == 'accepted' and calls == [] and waits == []


@pytest.mark.parametrize('editor', ['claude', 'hermes', 'dsh', 'agy', 'codex'])
@pytest.mark.parametrize('extra', ['', 'x{}', '{}x'])
def test_unread_retry_waits_for_the_first_paste(monkeypatch, tmp_path, editor, extra):
    api = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    adapter = runpy.run_path(str(ROOT / 'bin/lib/runtime_tmux_consumer.py'))
    monkeypatch.setenv('AGENTSTACK_RUNTIME_DIR', str(tmp_path))
    path = tmp_path / '41.signal'
    path.write_text('{}')
    identity = adapter['_signal_identity'](path)
    submit = api['submit']
    scope = submit.__globals__
    ticks = itertools.count()
    monkeypatch.setitem(scope, 'time', SimpleNamespace(monotonic=lambda: next(ticks)*.05, sleep=lambda _: None))
    monkeypatch.setitem(scope, 'try_lock', lambda _: os.open(tmp_path/'lock', os.O_RDWR | os.O_CREAT, 0o600))
    draft = ''
    text = 'ORRERY Mail notification: message #41 from Sender [normal]: Test'
    effects, waits = [], []

    def command(*args, input=None):
        nonlocal draft
        if args[0] in ('paste-buffer', 'send-keys'):
            effects.append(args[0])
        if args[0] == 'send-keys':
            assert args[-1] == 'C-m'
            draft = ''
        return subprocess.CompletedProcess(args, 0, '', '')

    def attempt(retry=False):
        handoff = adapter['_NotificationHandoff'](path, identity, 'Fixture:41')
        return submit(command, handoff.current, '%1', text, on_wait=waits.append,
                      claim_handoff=handoff.claim, enter_handoff=handoff,
                      retry_pending=retry, message_read=lambda: 'unread')

    monkeypatch.setitem(scope, 'capture', lambda *a, **kw: api['Frame'](
        FIXTURE_SOCKET, 100, '%1', 200, draft, False, editor=editor, bracketed=True))
    assert attempt() == 'unknown' and waits == ['draft_not_confirmed']
    assert attempt(True) == 'unknown'
    assert effects == ['paste-buffer'] and waits[-1] == 'prior_delivery_unconfirmed'
    draft = extra.format(text) if extra else text
    if extra:
        assert attempt(True) == 'refused' and waits[-1] == 'editor_not_empty'
        assert effects == ['paste-buffer'] and draft == extra.format(text)
    else:
        assert attempt(True) == 'accepted' and effects == ['paste-buffer', 'send-keys']


@pytest.mark.parametrize('read', ['unread', None])
def test_watcher_repastes_an_unread_empty_editor_but_not_an_unknown_one(monkeypatch, tmp_path, read):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    submit = submission['submit']
    monkeypatch.setitem(submit.__globals__, 'try_lock',
                        lambda view: os.open(tmp_path / 'pane.lock', os.O_RDWR | os.O_CREAT, 0o600))
    ticks = itertools.count()
    monkeypatch.setitem(submit.__globals__, 'time', SimpleNamespace(
        monotonic=lambda: next(ticks) * .05, sleep=lambda _: None))
    idle, pending = _receipt_screen(submission, NOTICE_FOR_RECEIPT)
    screen = idle
    effects, waits = [], []

    class Handoff:
        def __init__(self):
            self.previous_paste = True
            self.rearmed = False
            self.claims = []

        def enter_attempted(self):
            return False

        def rearm(self):
            self.rearmed = True
            return True

        def claim(self, *, resuming):
            self.claims.append(resuming)
            return not resuming

        def mark_enter_attempted(self):
            return True

    handoff = Handoff()

    def command(*args, input=None):
        nonlocal screen
        if args[0] == 'display-message':
            row = 2
            column = 2 if screen is idle else 2 + len(NOTICE_FOR_RECEIPT)
            metadata = f'/tmp/fixture.sock\t100\t%1\t200\t{row}\t0\t{column}\t1\thermes'
            return subprocess.CompletedProcess(args, 0, '\n'.join([metadata, *screen, '']), '')
        effects.append(args[0])
        if args[0] == 'load-buffer':
            assert input == NOTICE_FOR_RECEIPT
        elif args[0] == 'paste-buffer':
            screen = pending
        elif args[0] == 'send-keys':
            assert args[-1] == 'C-m'
            screen = idle
        return subprocess.CompletedProcess(args, 0, '', '')

    result = submit(command, lambda: True, '%1', NOTICE_FOR_RECEIPT,
                    retry_pending=False, message_read=lambda: read,
                    claim_handoff=handoff.claim, enter_handoff=handoff,
                    on_wait=waits.append)
    if read == 'unread':
        assert result == 'accepted' and handoff.rearmed
        assert handoff.claims == [False]
        assert effects == ['load-buffer', 'paste-buffer', 'send-keys', 'delete-buffer']
    else:
        assert result == 'unknown' and not handoff.rearmed
        assert waits == ['prior_delivery_unconfirmed'] and effects == []


def test_hermes_reads_a_short_notice_whose_caret_row_is_clipped_at_64_columns():
    """The WSL 64-column shape: the whole notice is drawn, only the caret row is not."""
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    width = 64
    notice = ('ORRERY Mail notification: message from ProOpus [high]: 試験通知. '
              'Body (complete; no inbox fetch needed): 日本語の試験通知です')
    rows = _wrapped_hermes_rows(notice, width)
    # The trailing cursor space wraps onto a row the two-row composer cannot
    # draw; the two rows above it still contain every character of the notice.
    visible = [row.rstrip() for row in rows if row.strip()]
    assert len(visible) == 2 and ''.join(visible)[2:] == notice
    screen = [' ☤ fixture · 2%', '─' * width, *visible, '─' * width]
    metadata = f'/tmp/fixture.sock\t100\t%1\t200\t0\t0\t0\t1\thermes'
    view = submission['frame'](metadata, screen, '%1')
    assert view is not None and view.hermes and view.bottom_clipped
    assert submission['ready'](view, notice)
    assert not submission['ready'](view, notice + ' 違う')


def test_watcher_submits_a_short_notice_at_64_columns(monkeypatch, tmp_path):
    """The live WSL acceptance shape: 64 columns, short notice, clipped caret."""
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    submit = submission['submit']
    monkeypatch.setitem(submit.__globals__, 'try_lock',
                        lambda view: os.open(tmp_path / 'pane.lock', os.O_RDWR | os.O_CREAT, 0o600))
    ticks = itertools.count()
    monkeypatch.setitem(submit.__globals__, 'time', SimpleNamespace(
        monotonic=lambda: next(ticks) * .05, sleep=lambda _: None))
    width = 64
    notice = ('ORRERY Mail notification: message from ProOpus [high]: 試験通知. '
              'Body (complete; no inbox fetch needed): 日本語の試験通知です')
    visible = [row.rstrip() for row in _wrapped_hermes_rows(notice, width) if row.strip()]
    status = ' ☤ fixture · 2%'
    border = '─' * width
    idle = [status, border, '❯ ', border]
    pending = [status, border, *visible, border]
    screen = idle
    effects, reasons = [], []

    def tmux(*args, input=None):
        nonlocal screen
        operation = args[0]
        if operation == 'display-message':
            row, column = (2, 2) if screen is idle else (0, 0)
            metadata = f'/tmp/fixture.sock\t100\t%1\t200\t{row}\t0\t{column}\t1\thermes'
            return subprocess.CompletedProcess(args, 0, '\n'.join([metadata, *screen, '']), '')
        effects.append(operation)
        if operation == 'load-buffer':
            assert input == notice
        elif operation == 'paste-buffer':
            screen = pending
        elif operation == 'send-keys':
            assert args[-1] == 'C-m'
            screen = idle
        return subprocess.CompletedProcess(args, 0, '', '')

    assert submit(tmux, lambda: True, '%1', notice, on_wait=reasons.append) == 'accepted'
    assert not reasons
    assert effects == ['load-buffer', 'paste-buffer', 'send-keys', 'delete-buffer']


CLAUDE_LONG_NOTICE = (
    'ORRERY Mail notification: message from FixtureSender [high]: '
    + '長い日本語の件名です。' * 5
    + '. Body (complete; no inbox fetch needed): ' + '本文です。' * 100)


def _claude_size_frame(width, height, available, text=''):
    """A Claude composer that wraps its draft and moves the prompt upward.

    ``available`` places the empty prompt (the old estimate).  Once text is
    present the wrapped rows grow upward and the prompt moves with them, as
    the real composer does; a one-line screen would not exercise either.
    """
    from unicodedata import east_asian_width

    def cells(value):
        return sum(2 if east_asian_width(char) in ('F', 'W') else 1 for char in value)

    def wrap(value):
        lines, current, used = [], [], 0
        for char in value:
            width_cells = 2 if east_asian_width(char) in ('F', 'W') else 1
            if used + width_cells > width:
                lines.append(''.join(current))
                current, used = [], 0
            current.append(char)
            used += width_cells
        lines.append(''.join(current))
        return lines

    rows = [''] * height
    if not text:
        start = height - available - 1
        rows[start - 1] = '─' * width
        rows[start] = '❯ '
        rows[start + 1] = '─' * width
        cursor, column = start, 2
    else:
        body = wrap('❯ ' + text)
        start = max(1, height - 1 - len(body))
        rows[start - 1] = '─' * width
        for index, line in enumerate(body):
            if start + index < height - 1:
                rows[start + index] = line
        rows[height - 1] = '─' * width
        cursor = min(start + len(body) - 1, height - 2)
        column = cells(rows[cursor])
    metadata = (f'/tmp/fixture.sock\t100\t%1\t200\t{cursor}\t0\t{column}'
                f'\t1\tclaude\t{width}\t{height}')
    return metadata, rows


class _FitHandoff:
    def __init__(self):
        self.entered = False

    def claim(self, *, resuming):
        return True

    def enter_attempted(self):
        return self.entered

    def mark_enter_attempted(self):
        self.entered = True
        return True

    def rearm(self):
        return True


@pytest.mark.parametrize('width,height,available,fits,capped', [
    (55, 30, 3, True, True),
    (39, 6, 1, False, False),
    (120, 30, 20, True, False),
])
def test_claude_notice_falls_back_to_a_short_form_in_a_narrow_editor(
        monkeypatch, tmp_path, width, height, available, fits, capped):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    submit = submission['submit']
    monkeypatch.setitem(submit.__globals__, 'try_lock',
                        lambda view: os.open(tmp_path / 'pane.lock', os.O_RDWR | os.O_CREAT, 0o600))
    ticks = itertools.count()
    monkeypatch.setitem(submit.__globals__, 'time', SimpleNamespace(
        monotonic=lambda: next(ticks) * .05, sleep=lambda _: None))
    idle_meta, idle = _claude_size_frame(width, height, available)
    state = {'screen': idle, 'text': ''}
    pasted, effects, waits = [], [], []
    handoff = _FitHandoff()

    def command(*args, input=None):
        if args[0] == 'display-message':
            if state['screen'] is idle:
                metadata = idle_meta
            else:
                metadata, _ = _claude_size_frame(
                    width, height, available, state['text'])
            return subprocess.CompletedProcess(
                args, 0, '\n'.join([metadata, *state['screen'], '']), '')
        effects.append(args[0])
        if args[0] == 'load-buffer':
            pasted.append(input)
        elif args[0] == 'paste-buffer':
            state['text'] = pasted[-1]
            _, state['screen'] = _claude_size_frame(
                width, height, available, state['text'])
        elif args[0] == 'send-keys':
            assert args[-1] == 'C-m'
            state['screen'] = idle
        return subprocess.CompletedProcess(args, 0, '', '')

    result = submit(command, lambda: True, '%1', CLAUDE_LONG_NOTICE,
                    on_wait=waits.append, claim_handoff=handoff.claim,
                    enter_handoff=handoff)
    if not fits:
        assert result == 'refused' and waits == ['notice_will_not_fit'] and effects == []
        return
    assert result == 'accepted'
    assert pasted
    if capped:
        assert pasted[0] != CLAUDE_LONG_NOTICE
        assert len(pasted[0]) < len(CLAUDE_LONG_NOTICE)
        assert 'FixtureSender' in pasted[0]
        assert 'fetch_inbox' in pasted[0] or 'Body preview:' in pasted[0]
    else:
        assert pasted[0] == CLAUDE_LONG_NOTICE


CLAUDE_400 = (
    'ORRERY Mail notification: message #44060 from StarryGalileo [high]: '
    'YASAKANI の主力の進捗と次の確認事項について. '
    'Body (complete; no inbox fetch needed): '
    '***** の依頼で、YASAKANI の主力（' + '本文の続きです。' * 60)


def _submit_claude_at(monkeypatch, tmp_path, width, height, available, notice, *,
                      version=None, folded=False, change=None, clipped=False):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    submit = submission['submit']
    monkeypatch.setitem(submit.__globals__, 'try_lock',
                        lambda view: os.open(tmp_path / 'pane.lock', os.O_RDWR | os.O_CREAT, 0o600))
    images = {200: '/bin/bash', 201: f'/fixture/claude/versions/{version}' if version else ''}
    editor = 201
    monkeypatch.setitem(submit.__globals__, '_claude_image', images.get)
    monkeypatch.setitem(submit.__globals__, '_wrapped_editor_pid', lambda view: editor)
    ticks = itertools.count()
    monkeypatch.setitem(submit.__globals__, 'time', SimpleNamespace(
        monotonic=lambda: next(ticks) * .05, sleep=lambda _: None))
    draft = ''
    pasted, waits = [], []
    handoff = _FitHandoff()

    def command(*args, input=None):
        nonlocal editor, draft
        if args[0] == 'display-message':
            if not draft and pasted and change == 'resize':
                metadata, rows = _claude_size_frame(width, height - 1, available)
            else:
                metadata, rows = _claude_size_frame(width, height, available, draft)
            if clipped and draft:
                rows[-1] = '  unfinished draft'
            return subprocess.CompletedProcess(args, 0, '\n'.join([metadata, *rows, '']), '')
        if args[0] == 'load-buffer':
            pasted.append(input)
            if change == 'pid':
                editor = 202
                images[editor] = images[201]
            if change == 'version':
                images[editor] = '/fixture/claude/versions/2.1.332'
        elif args[0] == 'paste-buffer':
            assert not change
            if folded:
                assert len(pasted[-1]) >= 2001
                draft = '[Pasted text #1]'
            else:
                draft = pasted[-1]
        elif args[0] == 'send-keys':
            assert args[-1] == 'C-m' and not clipped
            draft = ''
        return subprocess.CompletedProcess(args, 0, '', '')

    result = submit(command, lambda: True, '%1', notice, on_wait=waits.append,
                    claim_handoff=handoff.claim, enter_handoff=handoff)
    return result, pasted, waits


FOLD_NOTICE = ('ORRERY Mail notification: message #1 from Sender [normal]: fixture. '
               'Body (complete; no inbox fetch needed): ' + '文' * 400)


def test_claude_does_not_submit_when_the_lower_rule_is_missing(monkeypatch, tmp_path):
    result, pasted, waits = _submit_claude_at(
        monkeypatch, tmp_path, 85, 32, 3, FOLD_NOTICE, version='2.1.346', folded=True, clipped=True)
    assert result == 'unknown' and waits == ['draft_not_confirmed']
    assert pasted == [FOLD_NOTICE.ljust(2001)]


@pytest.mark.parametrize('change', ['pid', 'version', 'resize'])
def test_claude_rechecks_fold_target_before_paste(monkeypatch, tmp_path, change):
    result, loaded, waits = _submit_claude_at(
        monkeypatch, tmp_path, 85, 32, 3, FOLD_NOTICE, version='2.1.346', change=change)
    assert result == 'refused' and waits == ['notice_layout_changed']
    assert len(loaded) == 1


def _format_notification(message):
    def line(value):
        return ' '.join(str(value or '').replace('\x1b', '').split())
    sender_row = message.get('sender')
    sender = sender_row.get('name') if isinstance(sender_row, dict) else None
    sender = sender or message.get('from') or message.get('sender_name') or message.get('sender_id')
    ident = message.get('id')
    number = int(ident) if isinstance(ident, (int, str)) and not isinstance(ident, bool) and str(ident).isdigit() else 0
    tag = f" #{number}" if number > 0 else ""
    text = f"ORRERY Mail notification: message{tag} from {line(sender)} [{line(message.get('importance', 'normal'))}]: {line(message.get('subject'))}."
    body = message.get('body_md')
    if isinstance(body, str) and len(body) <= 2000:
        return text + ' Body (complete; no inbox fetch needed): ' + line(body.replace('\r', ' ').replace('\n', ' ⏎ '))
    if isinstance(body, str):
        return text + ' Body preview: ' + line(body[:2000].replace('\r', ' ').replace('\n', ' ⏎ ')) + ' Call the ORRERY Mail fetch_inbox tool to read the rest.'
    return text + ' Please call the ORRERY Mail fetch_inbox tool to read it.'


@pytest.mark.parametrize('length', [400, 1000, 2000, 2001])
def test_claude_keeps_complete_mail_in_a_narrow_pane(monkeypatch, tmp_path, length):
    body = '文' * (length - 1) + '終'
    notice = _format_notification({'id': 42, 'from': 'Sender', 'subject': 'fixture', 'body_md': body})
    result, pasted, waits = _submit_claude_at(
        monkeypatch, tmp_path, 85, 32, 3, notice, version='2.1.346', folded=length <= 2000)
    assert result == 'accepted' and not waits
    [payload] = pasted
    if length <= 2000:
        assert payload == notice.ljust(2001) and notice.endswith(body)
        assert 'Body (complete;' in notice
    else:
        assert 'Body preview: ' in payload and 'fetch_inbox' in payload


@pytest.mark.parametrize('length', [400, 1000, 2000])
def test_claude_expanded_notice_keeps_its_exact_text_when_it_fits(monkeypatch, tmp_path, length):
    notice = ('ORRERY Mail notification: message #1 from Sender [normal]: fixture. '
              'Body (complete; no inbox fetch needed): ' + '文' * length)
    result, pasted, waits = _submit_claude_at(
        monkeypatch, tmp_path, 340, 40, 16, notice, version='2.1.346')
    assert result == 'accepted' and not waits and pasted == [notice]


@pytest.mark.parametrize('width,height', [(39, 9), (55, 12), (78, 20)])
def test_claude_short_window_requires_a_folded_paste(monkeypatch, tmp_path, width, height):
    result, pasted, waits = _submit_claude_at(
        monkeypatch, tmp_path, width, height, 3, FOLD_NOTICE, version='2.1.346', folded=True)
    assert result == 'accepted' and not waits and pasted == [FOLD_NOTICE.ljust(2001)]


@pytest.mark.parametrize('version', ['2.1.332', None])
def test_claude_chooses_preview_before_paste_on_older_or_unknown_builds(monkeypatch, tmp_path, version):
    notice = ('ORRERY Mail notification: message #1 from Sender [normal]: fixture. '
              'Body (complete; no inbox fetch needed): ' + '文' * 400)
    result, pasted, waits = _submit_claude_at(
        monkeypatch, tmp_path, 85, 32, 3, notice, version=version)
    assert result == 'accepted' and not waits
    [preview] = pasted
    assert 'Body preview: ' in preview and 'fetch_inbox' in preview


def test_claude_keeps_a_400_character_japanese_mail_long_at_85_columns(monkeypatch, tmp_path):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    # The empty 85x32 composer leaves only four rows below the prompt; the
    # composer can grow to six, so a 400-character Japanese Mail must keep a
    # long body preview instead of the 24-character fragment.
    assert submission['_claude_notice_rows'](32, 28) == 6
    result, pasted, waits = _submit_claude_at(
        monkeypatch, tmp_path, 85, 32, 3, CLAUDE_400)
    assert result == 'accepted' and not waits and pasted
    if pasted[0] != CLAUDE_400:
        assert 'Body preview: ' in pasted[0]
        body = pasted[0].split('Body preview: ', 1)[1].removesuffix(submission['NOTICE_PREVIEW_END'])
        assert len(body) >= 120
    # The same text is wrapped over several rows and the prompt moves up; a
    # one-line, fixed-prompt screen would not exercise the height estimate.
    _, pasted_screen = _claude_size_frame(85, 32, 3, pasted[0])
    prompt_row = next(i for i, row in enumerate(pasted_screen) if row.startswith('❯'))
    assert prompt_row < 28
    assert sum(1 for row in pasted_screen if row.strip() and '─' not in row) > 1
    # A short Mail is still delivered complete.
    short = ('ORRERY Mail notification: message #44061 from StarryGalileo [high]: '
             '短い確認. Body (complete; no inbox fetch needed): 問題ありません。')
    result, pasted, waits = _submit_claude_at(
        monkeypatch, tmp_path, 85, 32, 3, short)
    assert result == 'accepted' and not waits and pasted == [short]


@pytest.mark.parametrize(('height', 'start', 'rows'), [
    (20, 16, 5),
    (24, 20, 6),
    (32, 28, 6),
])
def test_claude_notice_rows_uses_the_composer_share_in_a_short_window(height, start, rows):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    assert submission['_claude_notice_rows'](height, start) == rows


@pytest.mark.parametrize(('height', 'rows'), [(20, 5), (24, 6)])
def test_claude_notice_rows_does_not_trust_a_high_prompt_in_a_short_window(height, rows):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    # The prompt sits near the top, so the rows below it are far more than the
    # composer can draw in a window this short.
    assert submission['_claude_notice_rows'](height, 2) == rows


def test_a_nine_row_window_keeps_the_space_below_the_prompt():
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    # The quarter rule only applies to the 10-27 row windows where the
    # composer's share is at most the measured minimum.  A 9-row window still
    # uses the rows below the prompt, as before.
    assert submission['_claude_notice_rows'](9, 6) == 5


def test_a_nine_row_window_accepts_the_shortest_fetch_notice(monkeypatch, tmp_path):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    head = 'ORRERY Mail notification: message #1 from Sender [high]: '
    notice = head + '件名' + submission['NOTICE_FETCH']

    result, pasted, waits = _submit_claude_at(monkeypatch, tmp_path, 39, 9, 2, notice)

    assert result == 'accepted' and not waits
    [short] = pasted
    assert short.endswith(submission['NOTICE_FETCH'])


def test_a_six_row_claude_notice_does_not_fit_a_20_row_window():
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    head = 'ORRERY Mail notification: message #1 from Sender [high]: '
    notice = head + '件名です。' + submission['NOTICE_COMPLETE'] + '本文です。' * 25

    def fits(rows):
        view = SimpleNamespace(claude_notice_size=(78, rows), claude_bottom_visible=True)
        return submission['_claude_notice_fits'](view, notice)

    assert submission['_claude_notice_rows'](20, 16) == 5
    assert not fits(5) and fits(6)
    assert not fits(submission['_claude_notice_rows'](20, 16))


def test_claude_shortens_a_six_row_notice_in_a_20_row_window(monkeypatch, tmp_path):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    head = 'ORRERY Mail notification: message #1 from Sender [high]: '
    notice = head + '件名です。' + submission['NOTICE_COMPLETE'] + '本文です。' * 25

    result, pasted, waits = _submit_claude_at(monkeypatch, tmp_path, 78, 20, 4, notice)

    assert result == 'accepted' and not waits
    [short] = pasted
    assert short != notice
    assert submission['_claude_notice_fits'](
        SimpleNamespace(claude_notice_size=(78, 5), claude_bottom_visible=True), short)


def test_claude_notice_rows_keeps_the_larger_space_in_a_tall_window():
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    # A tall window still uses the rows below a high prompt, up to the cap.
    assert submission['_claude_notice_rows'](30, 9) == submission['CLAUDE_NOTICE_MAX_ROWS']
    assert submission['_claude_notice_rows'](32, 2) == submission['CLAUDE_NOTICE_MAX_ROWS']


def test_claude_shortens_the_subject_of_a_bodyless_notice_to_fit(monkeypatch, tmp_path):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    head = 'ORRERY Mail notification: message #44060 from Sender [high]: '
    subject = '件' * 73
    notice = head + subject + submission['NOTICE_FETCH']

    result, pasted, waits = _submit_claude_at(monkeypatch, tmp_path, 55, 6, 2, notice)

    assert result == 'accepted' and not waits
    [short] = pasted
    assert short.startswith(head + '件')
    assert short.endswith('…' + submission['NOTICE_FETCH'])
    assert subject not in short


@pytest.mark.parametrize('hint_name', [None, 'NOTICE_PREVIEW_HINT', 'LEGACY_NOTICE_PREVIEW_HINT'])
def test_claude_keeps_a_literal_preview_marker_in_a_complete_notice_subject(monkeypatch, tmp_path, hint_name):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    subject = 'Parser. Body preview: fixture'
    body = '確認してください。' * 100
    if hint_name:
        body += ' ' + submission[hint_name]
    notice = _format_notification({'id':42, 'from':'Sender', 'importance':'high', 'subject':subject, 'body_md':body})
    head = 'ORRERY Mail notification: message #42 from Sender [high]: ' + subject
    assert notice == head + submission['NOTICE_COMPLETE'] + body

    original, *shortened = submission['_claude_notice_variants'](notice)
    assert original == notice and shortened
    assert all(submission['NOTICE_COMPLETE'] not in candidate for candidate in shortened)

    result, pasted, waits = _submit_claude_at(monkeypatch, tmp_path, 85, 32, 3, notice)

    assert result == 'accepted' and not waits
    [short] = pasted
    assert short.startswith(head + submission['NOTICE_PREVIEW'] + '確認')
    assert short.endswith(submission['NOTICE_PREVIEW_END'])


@pytest.mark.parametrize('editor', ['claude', 'codex', 'dsh', 'hermes', 'agy'])
@pytest.mark.parametrize('header', [
    'ORRERY Mail notification: message #44060 from Sender [high]: ',
    'ORRERY Mail notification: message from Sender [high]: ',
])
def test_notice_header_with_or_without_a_message_id_is_read_by_every_editor(editor, header):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    notice = header + 'Subject. Body (complete; no inbox fetch needed): Body.'
    view = submission['Frame'](Path('/tmp/fixture.sock'), 100, '%1', 200, notice, False,
                               editor=editor, bracketed=True)
    assert submission['same_notice'](view, notice)
    expected = ('ORRERY Mail notification: message #44060 from ' if '#44060' in header
                else 'ORRERY Mail notification: message from ')
    assert submission['notice_prefix'](notice) == expected


def test_claude_short_forms_keep_the_message_id_and_old_receipts_still_work():
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    notice = ('ORRERY Mail notification: message #44060 from Sender [high]: '
              + '長い件名です。' * 20
              + '. Body (complete; no inbox fetch needed): ' + '本文です。' * 100)
    variants = submission['_claude_notice_variants'](notice)
    assert variants[0] == notice
    assert all(variant.startswith('ORRERY Mail notification: message #44060 from ')
               for variant in variants)
    assert any(variant.startswith('ORRERY Mail notification: message #44060 from Sender. ')
               for variant in variants)

    def body_cut(variant):
        if 'Body preview: ' not in variant:
            return None
        return len(submission['NOTICE_TRAILER'].sub('', variant.split('Body preview: ', 1)[1]))

    assert 24 not in {body_cut(variant) for variant in variants}
    resumed = submission['_claude_notice_variants'](notice, resuming=True)
    oldest = [variant for variant in resumed if body_cut(variant) == 24]
    assert any(variant.endswith(submission['LEGACY_NOTICE_PREVIEW_HINT']) for variant in oldest)
    assert all(not variant.endswith((submission['LEGACY_NOTICE_PREVIEW_HINT'],
                                     submission['LEGACY_NOTICE_FETCH_HINT'])) for variant in variants)
    old = notice.replace('message #44060 from', 'message from')
    assert all(variant.startswith('ORRERY Mail notification: message from ')
               for variant in submission['_claude_notice_variants'](old))
    assert submission['_notice_paste_digest'](
        submission['Frame'](Path('/tmp/fixture.sock'), 100, '%1', 200, '', False,
                            editor='claude'), notice)


@pytest.mark.parametrize('hint_name', [
    'LEGACY_NOTICE_PREVIEW_HINT', 'LEGACY_NOTICE_FETCH_HINT', 'NOTICE_PREVIEW_HINT', 'NOTICE_FETCH_HINT',
])
def test_notice_hints_do_not_prove_clipped_draft_identity(hint_name):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    hint = submission[hint_name]
    unique = 'A specific notification with enough identifying content'
    notice = f'ORRERY Mail notification: message #12 from Sender. {unique} {hint}'
    frame = submission['Frame']

    def capture(draft):
        return frame(FIXTURE_SOCKET, 100, '%1', 200, draft, False,
                     editor='claude', bracketed=True, scrolled=True)

    assert submission['NOTICE_TRAILER'].sub('', notice).endswith(unique)
    assert not submission['same_notice'](capture(hint), notice, allow_clipped=True)
    assert submission['same_notice'](capture(f'{unique} {hint}'), notice, allow_clipped=True)


@pytest.mark.parametrize('shape', [
    'complete-to-24', 'watcher-preview', 'runtime-preview', 'runtime-preview-quoted-complete', 'fetch-only',
])
@pytest.mark.parametrize('receipt_matches', [True, False])
def test_notice_retry_can_verify_pre_upgrade_receipts(monkeypatch, tmp_path, shape, receipt_matches):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    submit = submission['submit']
    frame = submission['Frame']
    editor = 'codex' if shape == 'fetch-only' else 'claude'
    header = 'ORRERY Mail notification: message #12 from Sender [normal]: Subject'
    preview = header + '. Body preview: ' + 'The identifying content is more than 24 cells.'
    old_hint = submission['LEGACY_NOTICE_PREVIEW_HINT']
    new_hint = submission['NOTICE_PREVIEW_HINT']
    if shape == 'complete-to-24':
        body = 'Unique data for message number 12. ' * 20
        current_source = header + submission['NOTICE_COMPLETE'] + body
        old_source = current_source
        old_text = header + '. Body preview: ' + body[:24].rstrip() + ' ... ' + old_hint
    elif shape == 'fetch-only':
        old_source = old_text = header + '. ' + submission['LEGACY_NOTICE_FETCH_HINT']
        current_source = header + submission['NOTICE_FETCH']
    elif shape == 'runtime-preview-quoted-complete':
        body = submission['NOTICE_COMPLETE'].strip() + ' ' + '確認してください。' * 300
        current_source = _format_notification({'id':12, 'from':'Sender', 'subject':'Subject', 'body_md':body})
        assert current_source.startswith(header + submission['NOTICE_PREVIEW'] + submission['NOTICE_COMPLETE'])
        assert current_source.endswith(' ' + new_hint)
        old_source = old_text = current_source.removesuffix(new_hint) + old_hint
    else:
        separator = ' ... ' if shape == 'watcher-preview' else ' '
        old_source = old_text = preview + separator + old_hint
        current_source = preview + separator + new_hint

    pending = frame(FIXTURE_SOCKET, 100, '%1', 200, old_text, False, editor=editor, bracketed=True)
    empty = frame(FIXTURE_SOCKET, 100, '%1', 200, '', False, editor=editor, bracketed=True)
    lock = tmp_path / 'pane.lock'
    receipt_text = old_text if old_text == old_source else f'{old_source}\0{old_text}'
    provider = '' if editor == 'codex' else 'claude\0'
    receipt = hashlib.sha256(f'{provider}{pending.process}\0{receipt_text}'.encode()).digest()
    lock.write_bytes(receipt if receipt_matches else bytes(len(receipt)))

    keys = []
    waits = []
    clock = itertools.count()
    monkeypatch.setitem(submit.__globals__, 'try_lock', lambda _: os.open(lock, os.O_RDWR))
    monkeypatch.setitem(submit.__globals__, 'capture', lambda *_, **__: empty if keys else pending)
    monkeypatch.setitem(submit.__globals__, 'time', SimpleNamespace(
        monotonic=lambda: next(clock) * .05, sleep=lambda _: None))

    def command(*args):
        assert args == ('send-keys', '-t', '%1', 'C-m')
        keys.append(args[-1])
        return subprocess.CompletedProcess(args, 0, '', '')

    result = submit(command, lambda: True, '%1', current_source, on_wait=waits.append,
                    claim_handoff=lambda *, resuming: resuming)
    assert (result, keys, waits) == (('accepted', ['C-m'], []) if receipt_matches
                                    else ('refused', [], ['editor_not_empty']))
    if shape == 'runtime-preview-quoted-complete':
        for source in (current_source, old_source):
            _, *shortened = submission['_claude_notice_variants'](source)
            previews = [candidate for candidate in shortened if submission['NOTICE_PREVIEW'] in candidate]
            assert previews
            for candidate in previews:
                assert candidate.count(submission['NOTICE_PREVIEW']) == 1
                assert candidate.startswith(header + submission['NOTICE_PREVIEW'] + submission['NOTICE_COMPLETE'])


@pytest.mark.parametrize('delayed', ['paste', 'enter', 'choice'])
@pytest.mark.parametrize('output_generation', [None, '10', 'invalid'])
def test_codex_notice_waits_for_queued_input_without_replaying_it(monkeypatch, tmp_path, delayed, output_generation):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    adapter = runpy.run_path(str(ROOT / 'bin/lib/runtime_tmux_consumer.py'))
    submit = submission['submit']
    scope = submit.__globals__
    monkeypatch.setitem(scope, 'try_lock',
                        lambda view: os.open(tmp_path / 'pane.lock', os.O_RDWR | os.O_CREAT, 0o600))
    ticks = itertools.count()
    monkeypatch.setitem(scope, 'time', SimpleNamespace(
        monotonic=lambda: next(ticks) * .05, sleep=lambda _: None))
    monkeypatch.setenv('AGENTSTACK_RUNTIME_DIR', str(tmp_path))
    text = 'ORRERY Mail notification: message #747 from Fixture [normal]: ' + '長い通知です。' * 300
    capsule = f'\x1b[36m[Pasted Content {len(text)} chars]\x1b[39m'
    effects, waits = [], []
    draft = ''
    hold_key = delayed == 'enter'
    choosing = delayed == 'choice'

    def notice(message_id):
        path = tmp_path / f'{message_id}.signal'
        path.write_text('{}')
        info = path.stat()
        identity = f'{info.st_dev}:{info.st_ino}:{info.st_mtime_ns}:{info.st_size}'
        return adapter['_NotificationHandoff'](path, identity, f'Fixture:{message_id}')

    old = notice(747)
    later = notice(748)

    def command(*args, input=None):
        nonlocal draft
        op = args[0]
        if op == 'display-message':
            width = 2 + len(submission['SGR'].sub('', draft))
            metadata = f'{FIXTURE_SOCKET}\t100\t%1\t200\t0\t0\t{width}\t1\tcodex'
            rows = [f'› {draft}', '', '  ? for shortcuts']
            if choosing:
                rows = ['› 1. Switch', '     description', '  2. Stay', '  enter select · esc back']
            screen = capture_reply(args, metadata, rows, generation=output_generation)
            return subprocess.CompletedProcess(args, 0, screen, '')
        assert op != 'if-shell'  # A Mail notice keeps the existing submit and retry path.
        if op == 'paste-buffer':
            effects.append(op)
            if delayed != 'paste':
                draft = capsule
        if op == 'send-keys':
            effects.append(args[-1])
            if not hold_key:
                draft = ''
        return subprocess.CompletedProcess(args, 0, '', '')

    def attempt(handoff, body, *, retry=False, received='unread'):
        return submit(command, handoff.current, '%1', body, on_wait=waits.append,
                      claim_handoff=handoff.claim, enter_handoff=handoff,
                      retry_pending=retry, message_read=lambda: received)

    if choosing:
        for _ in range(2):
            assert attempt(old, text) == 'refused'
            assert not effects and old.current()
        choosing = False  # The operator dismissed the menu.
        assert attempt(old, text) == 'accepted'
    elif delayed == 'paste':
        assert attempt(old, text) == 'unknown'
        assert waits == ['draft_not_confirmed']
        assert attempt(old, text, retry=True) == 'unknown'
        assert waits[-1] == 'prior_delivery_unconfirmed'
        assert effects == ['paste-buffer']
        draft = capsule  # The original paste is now visible.
        assert attempt(old, text, retry=True) == 'accepted'
    else:
        assert attempt(old, text) == 'unknown'
        assert waits == ['enter_not_confirmed']
        assert attempt(old, text, retry=True) == 'unknown'
        assert waits[-1] == 'enter_not_confirmed'
        assert attempt(later, text.replace('#747', '#748')) == 'refused'
        assert waits[-1] == 'editor_not_empty'
        assert attempt(old, text, received='read') == 'accepted'
    assert effects == ['paste-buffer', 'C-m']


def test_codex_hidden_paste_cannot_be_counted_as_the_next_notice(monkeypatch, tmp_path):
    submission = runpy.run_path(str(ROOT / 'bin/lib/pane_submission.py'))
    adapter = runpy.run_path(str(ROOT / 'bin/lib/runtime_tmux_consumer.py'))
    submit = submission['submit']
    scope = submit.__globals__
    monkeypatch.setitem(scope, 'try_lock',
                        lambda view: os.open(tmp_path / 'pane.lock', os.O_RDWR | os.O_CREAT, 0o600))
    ticks = itertools.count()
    monkeypatch.setitem(scope, 'time', SimpleNamespace(
        monotonic=lambda: next(ticks) * .05, sleep=lambda _: None))
    monkeypatch.setenv('AGENTSTACK_RUNTIME_DIR', str(tmp_path))
    signals = tmp_path / 'agents' / 'Fixture'
    signals.mkdir(parents=True)
    notices = {}
    for key in (747, 748):
        signal = signals / f'{key}.signal'
        signal.write_text('{}')
        identity = adapter['_signal_identity'](signal)
        handoff = adapter['_NotificationHandoff'](signal, identity, f'Fixture:{key}')
        text = f'ORRERY Mail notification: message #{key} from Fixture [normal]: ' + 'x' * 300
        notices[key] = handoff, text

    active = 747
    draft = ''
    echo = False
    queued, accepted, effects = [], [], []

    def capsule(key):
        return f"\x1b[36m[Pasted Content {len(notices[key][1])} chars]\x1b[39m"

    def command(*args, input=None):
        nonlocal draft
        op = args[0]
        if op == 'display-message':
            width = 2 + len(submission['SGR'].sub('', draft))
            metadata = f'/tmp/fixture.sock\t100\t%1\t200\t0\t0\t{width}\t1\tcodex\t82\t24'
            return subprocess.CompletedProcess(args, 0, f'{metadata}\n› {draft}\n\n  ? for shortcuts\n', '')
        if op == 'paste-buffer':
            effects.append(('paste', active))
            queued.append(active)
            if echo:
                draft = capsule(queued[0])
        if op == 'send-keys':
            effects.append(('enter', active))
            accepted.append(queued.pop(0))
            draft = ''
        return subprocess.CompletedProcess(args, 0, '', '')

    def attempt(key, *, retry=False):
        nonlocal active
        active = key
        handoff, text = notices[key]
        return submit(command, handoff.current, '%1', text, claim_handoff=handoff.claim,
                      enter_handoff=handoff, retry_pending=retry, message_read=lambda: 'unread')

    assert attempt(747) == 'unknown'
    echo = True
    assert attempt(748) == 'unknown'
    assert effects == [('paste', 747)]
    state_path = tmp_path / 'notify-state.json'
    state = json.loads(state_path.read_text())
    state['Fixture:747']['codex_paste']['observed'] -= 121
    state_path.write_text(json.dumps(state))
    assert attempt(748) == 'unknown'  # Expired, but the equal-sized capsule is ambiguous.
    draft = capsule(747)
    assert attempt(747, retry=True) == 'accepted'
    state['Fixture:747']['last_result'] = 'success'
    state_path.write_text(json.dumps(state))
    assert attempt(748) == 'accepted'
    assert accepted == [747, 748]
    assert effects == [('paste', 747), ('enter', 747), ('paste', 748), ('enter', 748)]


_AGY_EXIT_BORDER = '─' * 80
_AGY_EXIT_FOOTER = 'auto · Gemini 4 Neon (High) · high'
_AGY_EXIT_EMPTY = [_AGY_EXIT_BORDER, '> ', _AGY_EXIT_BORDER, _AGY_EXIT_FOOTER]
_AGY_EXIT_MENU = [
    _AGY_EXIT_BORDER, '> /exit', _AGY_EXIT_BORDER,
    '> /exit  Exit the CLI',
    '  ↑/↓ Navigate · enter Select · tab Complete',
    _AGY_EXIT_FOOTER,
]
_AGY_EXIT_METADATA = f'{FIXTURE_SOCKET}\t1138\t%1\t19281\t1\t0\t{{col}}\t1\tagy'


def _agy_exit_terminal(monkeypatch, tmp_path, *, generation, col, after, before=None):
    """Drive the real exit submission against the reported Antigravity screen."""
    runtime = runpy.run_path(str(ROOT / 'bin/lib/runtime_tmux.py'))
    submission = runtime['module_api']('pane_submission')
    metadata = _AGY_EXIT_METADATA.format(col=col)
    state = {'pasted': False, 'entered': False}

    def command(*args, **kwargs):
        if args[0] == 'display-message' and len(args) > 4 and args[4] == submission['METADATA']:
            if state['entered']:
                lines, row, column = after, 0, 23
            elif state['pasted']:
                lines, row, column = _AGY_EXIT_MENU, 1, col
            elif before is not None:
                lines, row, column = before, 1, col
            else:
                lines, row, column = _AGY_EXIT_EMPTY, 1, 2
            return subprocess.CompletedProcess(
                args, 0, capture_reply(args, metadata, lines, generation=generation), '')
        if args[0] == 'paste-buffer':
            state['pasted'] = True
        elif args[0] == 'send-keys' and args[-1] == 'C-m':
            state['entered'] = True
        elif args[0] == 'if-shell' and effect_key(args) == 'C-m':
            state['entered'] = True
        return subprocess.CompletedProcess(args, 0, '', '')

    lock = tmp_path / 'pane.lock'
    monkeypatch.setitem(submission['submit'].__globals__, 'try_lock',
                        lambda _view: os.open(lock, os.O_RDWR | os.O_CREAT, 0o600))
    reasons = []
    error, interrupted = runtime['submit_terminal_exit'](
        command, lambda: True, '%1', on_refusal=lambda reason, _frame: reasons.append(reason))
    return error, interrupted, state, reasons


@pytest.mark.parametrize('generation', ['10', ''])
@pytest.mark.parametrize('col', [2, 7])
def test_agy_exit_picker_confirms_the_selected_exit_command(monkeypatch, tmp_path, generation, col):
    error, interrupted, state, reasons = _agy_exit_terminal(
        monkeypatch, tmp_path, generation=generation, col=col, after=_AGY_EXIT_EMPTY)
    assert error is None and not interrupted and reasons == []
    assert state['pasted'] and state['entered']


@pytest.mark.parametrize('generation', ['10', ''])
@pytest.mark.parametrize('col', [2, 7])
def test_agy_exit_picker_retry_confirms_an_existing_selection(monkeypatch, tmp_path, generation, col):
    error, interrupted, state, reasons = _agy_exit_terminal(
        monkeypatch, tmp_path, generation=generation, col=col, after=_AGY_EXIT_EMPTY,
        before=_AGY_EXIT_MENU)
    assert error is None and not interrupted and reasons == []
    assert not state['pasted'] and state['entered']


def test_agy_exit_picker_does_not_confirm_another_candidate(monkeypatch, tmp_path):
    menu = [
        _AGY_EXIT_BORDER, '> /exit', _AGY_EXIT_BORDER,
        '  /exit     Exit the CLI',
        '> /exitall  Exit without saving',
        '  ↑/↓ Navigate · enter Select · tab Complete',
        _AGY_EXIT_FOOTER,
    ]
    error, _interrupted, state, _reasons = _agy_exit_terminal(
        monkeypatch, tmp_path, generation='10', col=2, after=_AGY_EXIT_EMPTY, before=menu)
    assert error is not None
    assert not state['pasted'] and not state['entered']


def test_agy_exit_picker_without_generation_needs_a_single_candidate(monkeypatch, tmp_path):
    menu = [
        _AGY_EXIT_BORDER, '> /exit', _AGY_EXIT_BORDER,
        '> /exit     Exit the CLI',
        '  /exitall  Exit without saving',
        '  ↑/↓ Navigate · enter Select · tab Complete',
        _AGY_EXIT_FOOTER,
    ]
    error, _interrupted, state, _reasons = _agy_exit_terminal(
        monkeypatch, tmp_path, generation='', col=2, after=_AGY_EXIT_EMPTY, before=menu)
    assert error is not None
    assert not state['pasted'] and not state['entered']
