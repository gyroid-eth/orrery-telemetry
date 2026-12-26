"""Provider prompt recognition for the guarded tmux input protocol."""

from pathlib import Path
import runpy
from types import SimpleNamespace

import pytest


submission = runpy.run_path(str(Path(__file__).resolve().parents[1] / "bin/lib/pane_submission.py"))
frame = submission["frame"]
BORDER = "─" * 80
METADATA = "/unused/tmux.sock\t100\t%1\t200\t1\t0\t2\t1\tpython"


@pytest.mark.parametrize("effort", ["high", "persistent"])
@pytest.mark.parametrize("tail", [
    ["  gpt-6-luna {effort}"],
    ["  gpt-6-luna {effort} · ~/project", "  ∞ Sleeping"],
    ["  GPT-6 Luna {effort} · ~/project · Review the", "  changes", "  ← for agents"],
    ["  GPT-6 Luna {effort} · ~/project · Review the", "  changes",
     "  ← for agents · esc to interrupt"],
    ["  GPT-6 Luna {effort} · ~/project · Review the", "  changes",
     "  ← for agents · esc to interrupt   ⚠ 5 warnings · f2 to view"],
    ["  gpt-6-luna {effort} · ~/project · Review the", "  very long changes in",
     "  the repo", "  ← for agents      ∞ Persistent (16m 21s)"],
])
def test_codex_effort_without_context(effort, tail):
    lines = ["", "› ", "", *(row.format(effort=effort) for row in tail)]
    view = frame(METADATA.replace("python", "codex"), lines, "%1")
    assert view.editor == "codex" and view.empty


@pytest.mark.parametrize("effort", ["high", "persistent"])
@pytest.mark.parametrize("prompt", ["› draft", "› 1. Yes, proceed"])
def test_codex_effort_does_not_override_pending_input(effort, prompt):
    lines = ["", prompt, "", f"  gpt-6-luna {effort}"]
    view = frame(METADATA.replace("python", "codex"), lines, "%1")
    assert not view.empty


def test_updated_claude_still_requires_versions_directory(monkeypatch):
    monkeypatch.setattr(submission["sys"], "platform", "linux")
    image = "/opt/claude/versions/2.1.358 (deleted)"
    fake_os = SimpleNamespace(readlink=lambda _: image, stat=lambda _: SimpleNamespace(st_nlink=0))
    monkeypatch.setitem(submission["_editor_process"].__globals__, "os", fake_os)
    monkeypatch.setattr(submission["_core"], "os", fake_os)
    view = SimpleNamespace(process=200, claude_bottom_visible=True, claude_viewport=(80, 24), bracketed=True)
    assert submission["_editor_process"]("claude", 200, "2.1.358")
    assert submission["_claude_fold_target"](view) == (200, image, (80, 24))
    image = "/tmp/2.1.358 (deleted)"
    assert not submission["_editor_process"]("claude", 200, "2.1.358")
    assert submission["_claude_fold_target"](view) is None


@pytest.mark.parametrize(
    ("lines", "draft"),
    [
        ([BORDER, "> ", BORDER, "Gemini 4 Neon (Low) · low"], ""),
        ([BORDER, "> Keep this draft", BORDER, "Gemini 4 Neon (Low) · low"], "Keep this draft"),
        ([BORDER, "> ", BORDER, "Another model · low"], ""),
        ([BORDER, "> ", BORDER, "Gemini 4 Neon (Low) · launching"], None),
        (["", "> ", BORDER, "Gemini 4 Neon (Low) · low"], None),
    ],
)
def test_antigravity_model_only_footer_requires_the_framed_editor(lines, draft):
    assert frame(METADATA, lines, "%1").draft == draft


def test_antigravity_accept_edits_hint_is_empty_at_the_starting_caret():
    hint = "Accept-edits mode: file edits auto-approved (shift+tab to cycle)"
    lines = [BORDER, f"> {hint}", BORDER, "accept-edits · Gemini 3.8 Flash (Low) · low"]
    view = frame(METADATA, lines, "%1")
    assert view.editor == "agy" and view.empty

    caret_at_end = METADATA.replace("\t1\t0\t2\t", f"\t1\t0\t{len(lines[1])}\t")
    assert frame(caret_at_end, lines, "%1").draft == hint


@pytest.mark.parametrize(('prompt', 'footer_style', 'cursor', 'scrolled'), [
    ('↑ 3 more lines', '', 2, True),
    ('↑ 1 more line', '', 2, True),
    ('↑ 3 more lines', '', 1, False),
    ('↑ 3 more lines typed', '', 2, False),
    ('↑ 3 more lines', '\x1b[39m', 2, False),
    ('\x1b[31m↑ 3 more lines\x1b[0m', '', 2, False),
    ('\x1b[90m↑ 3 more lines\x1b[0m', '\x1b[39m', 2, True),
])
def test_antigravity_scroll_marker_requires_native_style_or_a_colorless_pane(
    prompt, footer_style, cursor, scrolled,
):
    continuation = ['  visible draft tail'] if cursor == 2 else []
    lines = [BORDER, f'> {prompt}', *continuation, BORDER, f'{footer_style}auto · Gemini · low']
    metadata = f'/unused/tmux.sock\t100\t%1\t200\t{cursor}\t0\t{len(lines[cursor])}\t1\tagy'
    view = frame(metadata, lines, '%1')
    assert view.editor == 'agy'
    assert view.scrolled is scrolled
    if scrolled:
        assert view.draft == 'visible draft tail'
    else:
        assert view.draft.startswith('↑ 3 more lines')


@pytest.mark.parametrize(('style', 'footer_style', 'suffix', 'column', 'empty', 'colorless_hint'), [
    ('', '', '', 2, False, True),
    ('\x1b[2m', '\x1b[39m', '', 2, True, False),
    ('\x1b[39m', '', '', 2, False, False),
    ('', '\x1b[39m', '', 2, False, False),
    ('', '', ' please', 2, False, False),
    ('', '', '', 34, False, False),
])
def test_claude_queue_hint_keeps_an_unstyled_draft_occupied(
    style, footer_style, suffix, column, empty, colorless_hint,
):
    hint = 'Press up to edit queued messages' + suffix
    lines = ['✻ Working…', BORDER, f'❯ {style}{hint}', BORDER, f'{footer_style}  esc to interrupt']
    metadata = f'/unused/tmux.sock\t100\t%1\t200\t2\t0\t{column}\t1\tclaude'
    view = frame(metadata, lines, '%1')
    assert view.editor == 'claude'
    assert view.empty is empty
    assert view.draft == ('' if empty else hint)
    assert view.claude_colorless_queue_hint is colorless_hint


HERMES_IDLE_HINT = "Ask anything, or type / for commands…"
HERMES_BUSY_HINT = "msg=interrupt · /queue · /bg · /steer · Ctrl+C cancel"


@pytest.mark.parametrize(
    ("prompt", "timer", "draft", "busy"),
    [
        (f"\x1b[38;5;230m❯ \x1b[3m\x1b[38;5;136m{HERMES_IDLE_HINT}\x1b[0m", "16m", "", False),
        (f"❯ {HERMES_IDLE_HINT}", "16m", HERMES_IDLE_HINT, False),
        ("❯ Keep this draft", "16m", "Keep this draft", False),
        (f"\x1b[3m☤ {HERMES_BUSY_HINT}\x1b[0m", "16m", "", True),
        (f"\x1b[3m☤ \x1b[38;5;136m{HERMES_BUSY_HINT}\x1b[0m", "⏱ 4s", "", True),
        ("☤ ❯ \x1b[3mcli.tui.placeholder_busy\x1b[0m", "⏱ 4s", "", True),
        (f"\x1b[3m☤ \x1b[23m{HERMES_BUSY_HINT}", "⏱ 4s", HERMES_BUSY_HINT, True),
    ],
)
def test_hermes_compact_composer_without_lower_rule(prompt, timer, draft, busy):
    status = f"\x1b[48;5;234m ☤ fixture-model · ~26% · {timer}\x1b[0m"
    column = 4 if "☤ ❯" in prompt else 2
    metadata = f"/unused/tmux.sock\t100\t%1\t200\t2\t0\t{column}\t1\tzsh"
    lines = [status, "─" * 56, prompt, ""]
    view = frame(metadata, lines, "%1")
    assert view.hermes and view.editor == "hermes"
    assert view.draft == draft
    assert view.empty is (draft == "")
    assert view.hermes_busy is busy
    assert view.running is (busy and timer.startswith("⏱"))
    assert view.allows_paste("ORRERY Mail notification: fixture") is not busy


def test_hermes_compact_hint_requires_an_adjacent_status_bar():
    metadata = "/unused/tmux.sock\t100\t%1\t200\t2\t0\t2\t1\tzsh"
    lines = ["Earlier output mentioned ☤ Hermes", "─" * 56, f"❯ \x1b[3m{HERMES_IDLE_HINT}\x1b[0m"]
    view = frame(metadata, lines, "%1")
    assert not view.hermes and view.draft == HERMES_IDLE_HINT


@pytest.mark.parametrize(('editor', 'rows', 'command', 'argv'), [
    ('claude', [BORDER, '❯ ', BORDER], '2.1.332', '/home/demo/.local/share/claude/versions/2.1.332'),
    ('codex', ['', '› '], 'codex-x86_64-un', ''),
    ('agy', [BORDER, '> ', BORDER, 'Gemini 4 Neon (Low) · low'], 'agy', ''),
    ('agy', [BORDER, '> ', BORDER, 'Gemini 4 Neon (Low) · low'], 'mainthread',
     'node /home/demo/node_modules/@google/gemini-cli/dist/index.js'),
    ('dsh', [BORDER, '⌸ ❯ ', BORDER], 'mainthread', 'node /home/demo/node_modules/@deepseek-ai/dsh/lib/bin.js'),
    ('dsh', [BORDER, '⌸ ❯ ', BORDER], 'node-mainthread', 'node /home/demo/node_modules/@deepseek-ai/dsh/lib/bin.js'),
    ('hermes', [BORDER, '❯ ', BORDER, ' ☤ fixture status'], 'python3', 'python3 -m hermes_cli.main'),
    ('dsh', [BORDER, '⌸ ❯ ', BORDER], 'node', "node /home/demo/node_modules/@deepseek-ai/dsh/lib/bin.js don't stop"),
    ('hermes', [BORDER, '❯ ', BORDER, ' ☤ fixture status'], 'python3',
     "python3 /home/demo/venv/bin/hermes don't stop"),
    ('claude', [BORDER, '❯ ', BORDER], 'node', "node /home/demo/bin/claude don't stop"),
    ('codex', ['', '› '], 'node', "node /home/demo/bin/codex don't stop"),
    ('agy', [BORDER, '> ', BORDER, 'Gemini 4 Neon (Low) · low'], 'node',
     "node /home/demo/bin/gemini don't stop"),
])
def test_unknown_paste_mode_requires_the_matching_editor_in_the_foreground_group(
    monkeypatch, editor, rows, command, argv,
):
    metadata = "/unused/tmux.sock\t100\t%1\t200\t1\t0\t2\t\tbash"
    view = frame(metadata, rows, '%1')
    assert view.empty and view.editor == editor
    paste = submission['confirm_wrapped_editor']
    processes = paste.__globals__
    editor_group = 200

    def ps(*args):
        if args[0] == '-ww':
            return argv + '\n'
        return (
            '200 100 200 200 pts/3 Ss bash\n'
            '201 200 200 200 pts/3 S bash\n'
            f'202 201 {editor_group} 200 pts/3 S+ {command}\n'
        )

    core = submission['_core']
    monkeypatch.setattr(core, 'process_columns', ps)
    monkeypatch.setattr(core, 'sys', SimpleNamespace(platform='darwin'))
    monkeypatch.setitem(processes, 'sys', SimpleNamespace(platform='darwin'))
    monkeypatch.setattr(core, 'editor_has_terminal_input', lambda pid, tty: True)
    text = 'First line\nSecond line'
    assert not view.allows_paste(text)
    assert paste(view).allows_paste(text)
    assert not paste(view).allows_paste('First line\nSecond line\x1b[A')
    editor_group = 202  # A background descendant does not own the foreground.
    assert not paste(view).allows_paste(text)


@pytest.mark.parametrize(('platform', 'exe', 'argv0', 'confirmed'), [
    ('linux', '/home/demo/.local/bin/agy', 'renamed-process', True),
    ('linux', None, '/home/demo/.local/bin/agy', True),
    ('darwin', None, '/Users/demo/.local/bin/agy', True),
    ('linux', '/home/demo/.local/bin/not-agy', '/home/demo/.local/bin/not-agy', False),
])
def test_native_agy_under_a_shell_requires_its_executable_or_argv0(
    monkeypatch, platform, exe, argv0, confirmed,
):
    metadata = '/unused/tmux.sock\t100\t%1\t200\t1\t0\t2\t\tbash'
    view = frame(metadata, [BORDER, '> ', BORDER, 'auto'], '%1')
    confirm = submission['confirm_wrapped_editor']
    scope = confirm.__globals__
    core = submission['_core']
    monkeypatch.setattr(core, 'sys', SimpleNamespace(platform=platform))
    monkeypatch.setitem(scope, 'sys', SimpleNamespace(platform=platform))
    monkeypatch.setattr(core, 'process_columns', lambda *args:
                        '200 100 200 200 pts/3 Ss bash\n202 200 200 200 pts/3 S+ launcher\n')
    monkeypatch.setattr(core, 'process_argv', lambda pid: [argv0, '--mode', 'auto', '/tmp/agy'])
    monkeypatch.setattr(core, 'editor_has_terminal_input', lambda pid, tty: (pid, tty) == (202, 'pts/3'))

    def readlink(path):
        assert path == '/proc/202/exe'
        if exe is None:
            raise FileNotFoundError(path)
        return exe

    monkeypatch.setattr(core, 'os', SimpleNamespace(readlink=readlink))
    assert view.editor == 'agy' and view.empty
    assert confirm(view).allows_paste('First line\nSecond line') is confirmed


@pytest.mark.parametrize(("highlight", "option", "expected"), [
    ("\x1b[1;7m", "/exit", "/exit"),
    ("\x1b[0;1m\x1b[38;2;0;0;46m\x1b[48;2;99;168;248m", "/exit", "/exit"),
    ("\x1b[0;1m\x1b[38;2;0;0;46m\x1b[48;2;99;168;248m", "/help", "/help"),
    ("\x1b[1m", "/exit", None),
    ("\x1b[48;2;99;168;248m\x1b[49m", "/exit", None),
])
def test_codex_completion_requires_active_row_highlight(highlight, option, expected):
    metadata = "/tmp/fixture.sock\t100\t%1\t200\t2\t0\t7\t1\tcodex"
    lines = [f"{highlight}› {option}  native command\x1b[0m", "",
             "\x1b[1m›\x1b[0m /exit", "", "  GPT-6.2-Sol high · Context 12% left"]
    view = frame(metadata, lines, "%1")
    assert view.draft == "/exit" and view.selected
    assert view.selected_command == expected
    assert submission["ready"](view, "/exit") is (expected == "/exit")
