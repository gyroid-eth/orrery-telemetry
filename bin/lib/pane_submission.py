"""Telemetry pane submission, notice receipts and editor policies."""
from __future__ import annotations

import hashlib
import importlib.util
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, replace
from functools import partial


def _load_core():
    # runpy does not add this directory to sys.path. Key the module by its
    # physical path so an installed copy and a checkout cannot shadow each other.
    path = Path(__file__).resolve().with_name('pane_submission_core.py')
    if not path.is_file():
        raise ImportError(f'Missing pane submission core at {path}')
    name = '_orrery_pane_submission_core_' + hashlib.sha256(os.fsencode(path)).hexdigest()
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f'Cannot load pane submission core from {path}')
    module = importlib.util.module_from_spec(spec)
    # Dataclasses resolve postponed annotations through the defining module.
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException as exc:
        sys.modules.pop(name, None)
        if isinstance(exc, FileNotFoundError) and not path.is_file():
            raise ImportError(f'Missing pane submission core at {path}') from exc
        raise
    return module


_core = _load_core()

# Keep the existing runpy namespace for installed callers.
category = _core.category
east_asian_width = _core.east_asian_width
MCP_PREPARING = _core.MCP_PREPARING
MCP_PREPARATION_WAIT = _core.MCP_PREPARATION_WAIT
KEY_REFUSED = _core.KEY_REFUSED
POLL = _core.POLL
TIMEOUT = _core.TIMEOUT
REDRAW_GRACE = _core.REDRAW_GRACE
SLASH_MENU_WAIT = _core.SLASH_MENU_WAIT
SLASH_MAX_STEPS = _core.SLASH_MAX_STEPS
SUBMISSION_CLEAR_GRACE = _core.SUBMISSION_CLEAR_GRACE
SHELLS = _core.SHELLS
CONTROL_BYTES = _core.CONTROL_BYTES
MULTILINE_CONTROLS = _core.MULTILINE_CONTROLS
EDITOR_EXECUTABLES = _core.EDITOR_EXECUTABLES
PROMPT = _core.PROMPT
BORDER = _core.BORDER
CLAUDE_NAMED_BORDER = _core.CLAUDE_NAMED_BORDER
CLAUDE_SCROLLED_BORDER = _core.CLAUDE_SCROLLED_BORDER
SGR = _core.SGR
OSC8 = _core.OSC8
DIM = _core.DIM
CLAUDE_QUEUE_HINT = _core.CLAUDE_QUEUE_HINT
CLAUDE_SUGGESTION = _core.CLAUDE_SUGGESTION
CLAUDE_ARGUMENT_HINT = _core.CLAUDE_ARGUMENT_HINT
COLLAPSED = _core.COLLAPSED
HERMES_PASTE = _core.HERMES_PASTE
HERMES_HINT = _core.HERMES_HINT
HERMES_STATUS = _core.HERMES_STATUS
HERMES_FLAT_STATUS = _core.HERMES_FLAT_STATUS
HERMES_MENU_TOP = _core.HERMES_MENU_TOP
HERMES_MENU_BOTTOM = _core.HERMES_MENU_BOTTOM
HERMES_BOX_ROW = _core.HERMES_BOX_ROW
HERMES_EDITOR_ROWS = _core.HERMES_EDITOR_ROWS
ITALIC_CHANGE = _core.ITALIC_CHANGE
HERMES_TOOL_PROGRESS = _core.HERMES_TOOL_PROGRESS
HERMES_GHOST = _core.HERMES_GHOST
HERMES_MENU_STYLING = _core.HERMES_MENU_STYLING
PASTING = _core.PASTING
AGY_MODE = _core.AGY_MODE
AGY_MODE_ONLY = _core.AGY_MODE_ONLY
AGY_MODEL_FOOTER = _core.AGY_MODEL_FOOTER
AGY_SCROLL_TEXT = _core.AGY_SCROLL_TEXT
AGY_SCROLL_MARKER = _core.AGY_SCROLL_MARKER
AGY_PASTE = _core.AGY_PASTE
AGY_PLACEHOLDER = _core.AGY_PLACEHOLDER
DSH_PLACEHOLDER = _core.DSH_PLACEHOLDER
DSH_COMPACT_WELCOME_PROMPT = _core.DSH_COMPACT_WELCOME_PROMPT
DSH_PASTE = _core.DSH_PASTE
DSH_PASTE_STYLE = _core.DSH_PASTE_STYLE
SLASH_NAME = _core.SLASH_NAME
CODEX_SKILL_NAME = _core.CODEX_SKILL_NAME
CODEX_SKILL_TOKEN = _core.CODEX_SKILL_TOKEN
CODEX_SKILL_ROW = _core.CODEX_SKILL_ROW
CODEX_INSERT_HINTS = _core.CODEX_INSERT_HINTS
SENSITIVE_SLASH_COMMANDS = _core.SENSITIVE_SLASH_COMMANDS
SLASH_OPTION = _core.SLASH_OPTION
CLAUDE_SLASH_SELECTION = _core.CLAUDE_SLASH_SELECTION
CODEX_SLASH_SELECTION = _core.CODEX_SLASH_SELECTION
SLASH_CONTINUATION = _core.SLASH_CONTINUATION
REVERSE_VIDEO = _core.REVERSE_VIDEO
CODEX_PICKER_BACKGROUND = _core.CODEX_PICKER_BACKGROUND
DSH_COMMAND_MENU = _core.DSH_COMMAND_MENU
DSH_COMMAND_ROW = _core.DSH_COMMAND_ROW
HERMES_BOX_COMMAND = _core.HERMES_BOX_COMMAND
AGY_COMMAND_ROW = _core.AGY_COMMAND_ROW
AGY_COMMAND_HELP = _core.AGY_COMMAND_HELP
AGY_COMMAND_MORE = _core.AGY_COMMAND_MORE
AGY_WORKING = _core.AGY_WORKING
CODEX_PASTE = _core.CODEX_PASTE
CODEX_PASTE_STYLE = _core.CODEX_PASTE_STYLE
CODEX_QUEUE_HINT = _core.CODEX_QUEUE_HINT
CODEX_CONTEXT_FOOTER = _core.CODEX_CONTEXT_FOOTER
CODEX_EFFORT_FOOTER = _core.CODEX_EFFORT_FOOTER
CODEX_SCROLL_ARROW = _core.CODEX_SCROLL_ARROW
SlashMenu = _core.SlashMenu
_candidate_menu = _core._candidate_menu
_slash_selection = _core._slash_selection
_codex_slash_menu = _core._codex_slash_menu
_codex_skill_menu = _core._codex_skill_menu
_hermes_top_menu = _core._hermes_top_menu
_slash_view = _core._slash_view
_hermes_compact_hint = _core._hermes_compact_hint
_row_width = _core._row_width
_box_edge = _core._box_edge
bare_slash = _core.bare_slash
_bare_codex_skill = _core._bare_codex_skill
_sensitive_slash_prefix = _core._sensitive_slash_prefix
accepted_after_enter = _core.accepted_after_enter
completion_problem = _core.completion_problem
mismatched_command = _core.mismatched_command
visible_cells = _core.visible_cells
_dsh_preview_matches = _core._dsh_preview_matches
try_lock = _core.try_lock
screen_command = _core.screen_command

KEY_STATE = ('#{pane_output_generation}:#{pid}:#{pane_id}:#{pane_pid}:#{cursor_y}:#{cursor_x}'
             ':#{pane_width}:#{pane_height}:#{pane_in_mode}:#{pane_dead}:#{alternate_on}')
KEY_STATE_VALUE = re.compile(r'[0-9]*:[0-9]+:%[0-9]+(?::[0-9]+){6}:[01]:[01]')
METADATA = ('#{socket_path}\t#{pid}\t#{pane_id}\t#{pane_pid}\t#{cursor_y}\t#{pane_in_mode}'
            '\t#{cursor_x}\t#{bracket_paste_flag}\t#{pane_current_command}'
            '\t#{' + MCP_PREPARING + '}\t#{pane_width}\t#{pane_height}\t' + KEY_STATE)
DRAFT_PROBE_TIMEOUT = 2.0
WATCHER_CLEAR_GRACE = .75
CLAUDE_NOTICE_RENDER_GRACE = 7.0
CLAUDE_COMPACTING = re.compile(r'[✢✳✶✻✽·] +Compacting conversation…'
                               r'(?: \([0-9]+[hms](?: [0-9]+[ms])*\))?')
CLAUDE_COMPACT_TIP = re.compile(r'\s+⎿\s+Tip:')
CLAUDE_EFFORT = re.compile(r'\s+● \S+ · /effort')
CLAUDE_EXPAND_PASTE = re.compile(r'paste again to expand(?:[ \t]{2,}● \S+ · /effort)?')
# Claude's composer grows into the transcript, but its visible text is bounded
# by the pane and by the rows below the current prompt. Six rows is the height
# a real 2.1.332 capture showed; the cap leaves the status and transcript room.
CLAUDE_NOTICE_MIN_ROWS = 6
CLAUDE_NOTICE_MAX_ROWS = 14
# A single-line bracketed paste this long renders as [Pasted text #N].
CLAUDE_FOLDED_PASTE_CHARS = 2001
# Codex puts free text here: "Working", a reasoning heading, "Reconnecting... 3/5",
# an MCP server list. Only the elapsed time and the interrupt hint are fixed.
CODEX_WORKING = re.compile(
    r'^[•◦] (?P<label>\S.{0,159}?) \((?:\d+h )?(?:\d+m )?\d+s • esc to interrupt(?:\)(?: · .*)?)?…?$')
CODEX_DIM_CLOCK = re.compile(r'\x1b\[(?:\d+;)*2m\((?:\d+h )?(?:\d+m )?\d+s • ')
NOTICE_HEAD = re.compile(r'^ORRERY Mail notification: message (?:#(?P<id>[1-9][0-9]*) )?from ')
NOTICE_PREFIX = 'ORRERY Mail notification: message from '  # older captures
NOTICE_COMPLETE = '. Body (complete; no inbox fetch needed): '
NOTICE_PREVIEW = '. Body preview: '
NOTICE_PREVIEW_HINT = 'Call the ORRERY Mail fetch_inbox tool to read the rest.'
NOTICE_FETCH_HINT = 'Please call the ORRERY Mail fetch_inbox tool to read it.'
LEGACY_NOTICE_PREVIEW_HINT = 'Fetch inbox to read the rest.'
LEGACY_NOTICE_FETCH_HINT = 'Please call fetch_inbox to read it.'
NOTICE_PREVIEW_END = ' ... ' + NOTICE_PREVIEW_HINT
NOTICE_FETCH = '. ' + NOTICE_FETCH_HINT
NOTICE_TRAILER = re.compile(
    r'\s*(?:\.{3}\s+)?(?:(?:'
    + '|'.join(map(re.escape, (NOTICE_PREVIEW_HINT, LEGACY_NOTICE_PREVIEW_HINT)))
    + r')|(?:\.\s+)?(?:'
    + '|'.join(map(re.escape, (NOTICE_FETCH_HINT, LEGACY_NOTICE_FETCH_HINT)))
    + r'))$'
)
NOTICE_BODY = re.compile('|'.join(map(re.escape, (NOTICE_COMPLETE, NOTICE_PREVIEW))))


@dataclass(frozen=True)
class Frame(_core.FrameProperties):
    socket: Path
    server: int
    pane: str
    process: int
    draft: str | None
    waiting: bool
    selected: bool = False
    hermes: bool = False
    dsh: bool = False
    bracketed: bool | None = None
    foreground_command: str = ''
    slash_picker: bool = False
    selected_command: str | None = None
    scrolled: bool = False
    dsh_clipped: bool = False
    hermes_busy: bool = False
    editor: str | None = None
    running: bool = False
    slash_view: tuple[str, str] | None = None
    redrawing: bool = False
    draft_continues: bool = False
    wrapped_editor: bool = False
    paste_chars: int | None = None
    codex_queue_hint: bool = False
    paste_lines: int | None = None
    dsh_paste_preview: str | None = None
    command_ends_at_cursor: bool = False
    mcp_preparing: bool = False
    compacting: bool = False
    claude_paste: str | None = None
    claude_notice_size: tuple[int, int] | None = None
    claude_bottom_visible: bool = False
    claude_viewport: tuple[int, int] | None = None
    pane_width: int = 0
    bottom_clipped: bool = False
    command_menu: SlashMenu | None = None
    key_state: str | None = None
    command_after_separator: bool = False
    claude_colorless_queue_hint: bool = False
    recovery_shell: bool = False


def needs_wrapped_editor(view, text):
    return (text is not None and view is not None and view.bracketed is None
            and view.foreground_command in SHELLS and view.editor in EDITOR_EXECUTABLES
            and CONTROL_BYTES.search(text) is not None and not MULTILINE_CONTROLS.search(text))


def _process_columns(*args):
    try:
        result = subprocess.run(['ps', *args], capture_output=True, text=True, errors='replace',
                                timeout=.5, check=True)
    except (OSError, subprocess.SubprocessError):
        return ''
    return result.stdout


def _process_argv(pid):
    try:
        if sys.platform == 'linux':
            with open(f'/proc/{pid}/cmdline', 'rb') as source:
                data = source.read(16384)
            return [os.fsdecode(part) for part in data[:-1].split(b'\0')] if data.endswith(b'\0') else []
        lexer = shlex.shlex(_process_columns('-ww', '-p', str(pid), '-o', 'args='), posix=True)
    except OSError:
        return []
    lexer.whitespace_split = True
    lexer.commenters = ''
    # Only the launcher and its entry point identify the pane editor. ps
    # does not quote arbitrary prompt text at the end of the original argv.
    prefix = []
    try:
        for _ in range(3):
            value = next(lexer, None)
            if value is None:
                break
            prefix.append(value)
    except ValueError:
        pass
    return prefix


def _image_for_match(pid, path):
    # Linux appends this marker to /proc/PID/exe. Don't trust a literal
    # filename ending in it, or change the raw path used for revalidation.
    if sys.platform == 'linux' and path.endswith(' (deleted)'):
        try:
            if os.stat(f'/proc/{pid}/exe').st_nlink == 0:
                return path.removesuffix(' (deleted)')
        except OSError:
            pass
    return path


def _editor_process(editor, pid, executable):
    if executable in EDITOR_EXECUTABLES[editor]:
        return True
    if editor == 'codex' and re.fullmatch(r'codex-(?:aarch64|x86_64)-[\w-]+', executable):
        return True
    if editor == 'agy' and sys.platform == 'linux':
        try:
            if _image_for_match(pid, os.readlink(f'/proc/{pid}/exe')).endswith('/agy'):
                return True
        except OSError:
            pass
    node = executable in {'node', 'nodejs', 'mainthread', 'node-mainthread'}
    python = re.fullmatch(r'python(?:\d+(?:\.\d+)*)?', executable)
    claude_version = editor == 'claude' and re.fullmatch(r'\d+\.\d+\.\d+', executable)
    if not (node or claude_version or editor == 'agy' or editor == 'hermes' and python):
        return False
    if claude_version:
        if sys.platform == 'linux':
            return _image_for_match(pid, _claude_image(pid)).endswith('/claude/versions/' + executable)
        argv = _process_argv(pid)
        return bool(argv and argv[0].endswith('/claude/versions/' + executable))
    argv = _process_argv(pid)
    if editor == 'agy':
        if argv and argv[0].endswith('/agy'):
            return True
        if not node:
            return False
    if len(argv) < 2:
        return False
    script = argv[1]
    if python:
        return (argv[1:3] == ['-m', 'hermes_cli.main']
                or script.endswith(('/bin/hermes', '/hermes_cli/main.py')))
    return script.endswith({
        'agy': ('/node_modules/@google/gemini-cli/dist/index.js', '/bin/gemini'),
        'claude': ('/node_modules/@anthropic-ai/claude-code/cli.js', '/bin/claude'),
        'codex': ('/node_modules/@openai/codex/bin/codex.js', '/bin/codex'),
        'dsh': ('/node_modules/@deepseek-ai/dsh/lib/bin.js', '/bin/dsh'),
        'hermes': (),
    }[editor])


def _editor_has_terminal_input(pid, terminal):
    if sys.platform != 'linux':
        return True
    # A background child of a noninteractive shell can share its group, but
    # Bash normally redirects that child's stdin away from the pane.
    try:
        stdin = os.stat(f'/proc/{pid}/fd/0')
        tty = os.stat('/dev/' + terminal)
    except OSError:
        return False
    return stat.S_ISCHR(stdin.st_mode) and stdin.st_rdev == tty.st_rdev


def _wrapped_editor_pid(view):
    # WSL can report the shell as the foreground group leader even while its
    # agent is reading. Require that editor in this pane's live foreground group.
    processes = {}
    children = {}
    for line in _process_columns('-axo', 'pid=,ppid=,pgid=,tpgid=,tty=,stat=,comm=').splitlines():
        parts = line.split(None, 6)
        if len(parts) != 7:
            continue
        try:
            pid, parent, group, foreground = map(int, parts[:4])
        except ValueError:
            continue
        tty, state, command = parts[4:]
        processes[pid] = (group, foreground, tty, state, Path(command).name.lower())
        children.setdefault(parent, []).append(pid)
    if view.process not in processes:
        return None
    _, foreground, tty, _, _ = processes[view.process]
    if foreground <= 0 or tty == '?':
        return None
    pending = children.get(view.process, [])[:]
    seen = {view.process}
    while pending:
        pid = pending.pop()
        if pid in seen:
            continue
        seen.add(pid)
        pending.extend(children.get(pid, ()))
        group, active, terminal, state, executable = processes[pid]
        if (group == foreground == active and terminal == tty and state[0] not in 'TtXZ'
                and _editor_process(view.editor, pid, executable)
                and _editor_has_terminal_input(pid, tty)):
            return pid
    return None


def confirm_wrapped_editor(view):
    return replace(view, wrapped_editor=True) if _wrapped_editor_pid(view) else view


def _claude_image(pid):
    try:
        if sys.platform == 'linux':
            return os.readlink(f'/proc/{pid}/exe')
        if sys.platform == 'darwin':
            import ctypes
            image = ctypes.create_string_buffer(4096)
            if ctypes.CDLL(None).proc_pidpath(pid, image, len(image)) > 0:
                return os.fsdecode(image.value)
    except (AttributeError, OSError):
        pass
    return ''


def _claude_fold_target(view):
    # 2.1.332 can hide the lower rule after a large paste. Choose a preview
    # *before* touching that editor: a clipped draft is unsafe to replace.
    # Only opt in from the first verified native version. The installed
    # symlink may point at a newer build than the one running in this pane.
    if not view.claude_bottom_visible or not view.claude_viewport:
        return None
    width, height = view.claude_viewport
    if width < 39 or height < 9 or view.bracketed is not True:
        return None
    pid = view.process
    image = _claude_image(pid)
    if Path(image).name in SHELLS:
        pid = _wrapped_editor_pid(view)
        image = _claude_image(pid) if pid else ''
    version = re.search(r'/claude/versions/(\d+)\.(\d+)\.(\d+)$', _image_for_match(pid, image))
    if version and tuple(map(int, version.groups())) >= (2, 1, 346):
        return pid, image, view.claude_viewport
    return None


def _hermes_clipped_draft(lines, plain, cursor):
    """Read the last composer when the caret row was clipped out of its frame.

    A wide character that does not fit at the right edge wraps early, leaving
    a blank cell, but prompt_toolkit counts rows by cell width.  The composer's
    height can therefore be one row short of the rendered content.  When the
    draft reaches the eight-row cap, the caret row falls below the widget and
    prompt_toolkit reports no position at all (0,0).  Locate the composer from
    its status bar and rule instead of from the caret.
    """
    top = None
    for index in range(len(plain) - 1, 0, -1):
        if (BORDER.fullmatch(plain[index].strip())
                and HERMES_STATUS.match(plain[index - 1].strip())):
            top = index
            break
    if top is None:
        return None
    width = len(plain[top].strip())
    if width < 8:
        return None
    rows = []
    end = len(plain)
    for index in range(top + 1, len(plain)):
        stripped = plain[index].strip()
        if BORDER.fullmatch(stripped):
            end = index
            break
        if len(rows) >= HERMES_EDITOR_ROWS or len(plain[index].rstrip()) > width:
            return None
        rows.append(stripped)
    # The composer is the final block: only blanks may follow a lower rule.
    if any(row.strip() for row in plain[end + 1:]):
        return None
    if not any(rows):
        return None
    if top < cursor < end:
        # The caret is inside the composer; the regular scan or the scrolled
        # reader owns this frame.
        return None
    prompt_visible = bool(PROMPT.match(rows[0]))
    if prompt_visible:
        prefix, glyph, first = PROMPT.match(rows[0]).groups()
        if glyph != '❯' or prefix.strip():
            return None
        rows[0] = first
    draft = '\n'.join(rows).strip()
    if not draft:
        return None
    return draft, _hermes_running(lines, plain, top + 1), not prompt_visible, width


def _claude_compacting(above, footer):
    # A collapsed paste can replace the interrupt hint while compaction
    # continues above the composer.
    if not any(CLAUDE_EXPAND_PASTE.fullmatch(row) or 'esc to interrupt' in row.split(' · ') for row in footer):
        return False
    rows = [row for row in above if row.strip() and not CLAUDE_EFFORT.fullmatch(row)]
    for index in range(len(rows) - 1, -1, -1):
        if CLAUDE_COMPACT_TIP.match(rows[index]) and all(row.startswith('    ') for row in rows[index+1:]):
            rows = rows[:index]
            break
    return bool(rows and CLAUDE_COMPACTING.fullmatch(rows[-1].strip()))


def frame(metadata, lines, pane):
    fields = metadata.split('\t')
    state = fields.pop() if len(fields) == 13 else None
    if state is not None and not KEY_STATE_VALUE.fullmatch(state):
        state = None  # Keep the legacy frame readable when tmux omits proof fields.
    size = None
    # Legacy captures can omit the MCP preparation field before the viewport size.
    if len(fields) in (11, 12):
        width, height = fields[-2:]
        del fields[-2:]
        size = (0, 0)
        if width.isdigit() and height.isdigit() and int(width) > 0 and int(height) == len(lines):
            size = int(width), int(height)
    preparing = len(fields) == 10 and fields.pop() == '1'
    view = _frame(fields, lines, pane, size=size)
    return replace(view, mcp_preparing=preparing, key_state=state) if view is not None else None


def _codex_running(lines, plain):
    """Codex draws the elapsed time dim. An answer that quotes such a row does not."""
    for line, row in zip(lines, plain):
        match = CODEX_WORKING.match(row.rstrip())
        if match and (CODEX_DIM_CLOCK.search(line)
                      or '\x1b' not in line and match['label'] in ('Working', 'Compacting context')):
            return True
    return False


class _TelemetryParser(_core.ScreenParser):
    colorless_scroll = True

    def __init__(self, size):
        super().__init__(Frame, normalize_agy_spinner=False)
        self.size = size

    def redrawing_frame(self, unavailable):
        return Frame(*unavailable.identity, None, False, redrawing=True)

    def clipped_frame(self, unavailable, lines, plain, cursor, slash_view):
        if clipped := _hermes_clipped_draft(lines, plain, cursor):
            draft, busy, top_clipped, width = clipped
            return replace(unavailable, draft=draft, hermes=True, scrolled=top_clipped, editor='hermes',
                           hermes_busy=busy, running=busy, slash_view=slash_view,
                           pane_width=width, bottom_clipped=True)
        return None

    def scrolled_claude_fields(self, plain, start, tail, cursor, column):
        return dict(draft_continues='↓' in tail[0] or column < _row_width(plain[cursor]),
                    compacting=_claude_compacting(plain[:start], tail[1:]))

    def dsh_paste_card(self, lines, plain, start, cursor, column, prefix, draft):
        # Narrow dsh wraps the two labels in separate columns. The
        # logical caret can share the second row of the rendered card.
        caret_on_card = (cursor == start+2 and column == len(prefix)+2
                         and bool(plain[cursor].strip()) and not plain[cursor+1].strip())
        if (cursor > start+1 and (caret_on_card or not plain[cursor].strip())
                and DSH_PASTE_STYLE.search(lines[start+1])):
            end = cursor+1 if caret_on_card else cursor
            card = '\n'.join(row.rstrip() for row in plain[start+1:end]).lstrip()
            return DSH_PASTE.fullmatch(card)
        return None

    def frame_fields(self, composer):
        editor, start = composer.editor, composer.start
        lines, plain, tail = composer.lines, composer.plain, composer.tail
        draft, framed = composer.draft, composer.framed
        compacting = (editor == 'claude' and framed
                      and _claude_compacting(plain[:start-1], tail[1:]))
        claude_paste = (draft if editor == 'claude' and framed and composer.cursor == start
                        and composer.column == _row_width(plain[start]) and COLLAPSED.fullmatch(draft)
                        and any(CLAUDE_EXPAND_PASTE.fullmatch(row) for row in tail[1:]) else None)
        running = (
            composer.flat_busy
            or (composer.hermes_busy and self._hermes_running(lines, plain, start))
            or (editor == 'claude' and any(' · esc to interrupt' in row for row in tail[1:]))
            or (editor == 'codex' and _codex_running(lines[max(0,start-16):start], plain[max(0,start-16):start]))
            or (editor == 'dsh' and 'esc to interrupt' in tail[1:])
            or (editor == 'agy' and _core.agy_running(composer.above, tail, menu=composer.menu))
        )
        size = self.size
        return dict(
            running=running or compacting, compacting=compacting,
            recovery_shell=composer.prompt[2] == '!',
            claude_notice_size=(size[0], _claude_notice_rows(size[1], start))
            if size is not None and editor == 'claude' else None,
            claude_bottom_visible=framed and editor == 'claude',
            claude_viewport=size if editor == 'claude' else None,
            claude_paste=claude_paste,
            dsh_paste_preview=composer.dsh_paste['preview'] if composer.dsh_paste else None,
            claude_colorless_queue_hint=composer.colorless_queue_hint)


_parser = _TelemetryParser(None)
SLASH_PICKERS = _parser.slash_pickers
_claude_slash_menu = _parser._claude_slash_menu
_dsh_slash_menu = _parser._dsh_slash_menu
_hermes_status_before_rule = _parser._hermes_status_before_rule
_hermes_slash_menu = _parser._hermes_slash_menu
_hermes_scrolled_draft = _parser._hermes_scrolled_draft


def _agy_slash_menu(lines, plain, start, cursor):
    return _core._agy_slash_menu(lines, plain, start, cursor, normalize_agy_spinner=False)


def _hermes_running(lines, plain, start):
    return _parser._hermes_running(lines, plain, start)


def _frame(fields, lines, pane, *, size=None):
    parser = _parser if size is None else _TelemetryParser(size)
    return parser.parse(fields, lines, pane)


def _now():
    return time.monotonic()


class SubmissionConfirmation(_core.SubmissionConfirmation):
    def __init__(self, before, text):
        super().__init__(before, text, clock=_now)


def _navigation_menu(view):
    return _core._navigation_menu(view, allow_running_agy_nav=False)


def slash_navigation_key(view, text, *, operator=False, navigating=False):
    return _core.slash_navigation_key(view, text, operator=operator, navigating=navigating,
                                      allow_running_agy_nav=False)


def slash_navigation_matches(before, after, key=None):
    return _core.slash_navigation_matches(before, after, key, allow_running_agy_nav=False)


def _agy_legacy_key_state(view):
    return view.editor == 'agy' and view.key_state is not None and not view.has_output_generation


def _agy_legacy_picker_key(view, text, *, operator=False):
    if view is None or text is None or not _agy_legacy_key_state(view):
        return None
    command = bare_slash(text)
    menu = _navigation_menu(view)
    if (command is None or command != view.draft or menu is None or not menu.complete
            or len(menu.candidates) < 2 or menu.candidates.count(command) != 1
            or not view.selected or view.redrawing or view.bottom_clipped
            or not view.allows_paste(text, operator=operator)):
        return None
    if view.selected_command == command:
        return 'Tab'
    return slash_navigation_key(view, text, operator=operator)


def _agy_tab_completed(view):
    return (_agy_legacy_key_state(view) and view.command_after_separator
            and not (view.selected or view.waiting or view.scrolled or view.draft_continues
                     or view.running or view.redrawing or view.bottom_clipped or view.mcp_preparing))


def _picker_effect_guarded(before, after):
    if before.has_output_generation:
        return after.has_output_generation
    return _agy_legacy_key_state(before) and _agy_legacy_key_state(after)


def picker_key(view, text, *, operator=False, navigating=False):
    return _core.picker_key(view, text, operator=operator, navigating=navigating,
                            legacy_picker_key=_agy_legacy_picker_key, allow_running_agy_nav=False)


def picker_effect_matches(before, after, key=None):
    return _core.picker_effect_matches(before, after, key, agy_guarded=lambda view: view.editor == 'agy',
                                       agy_completed=_agy_tab_completed, allow_running_agy_nav=False)


def _picker_free_draft(observed, text, *, operator):
    return _core._picker_free_draft(observed, text, operator=operator)


def selected_exit_picker(observed, text):
    """The visible Antigravity picker selects exactly /exit, with nothing else open."""
    if (text != '/exit' or observed is None or observed.editor != 'agy'
            or observed.waiting or observed.running or observed.scrolled
            or observed.redrawing or observed.draft_continues
            or observed.mcp_preparing or observed.bottom_clipped):
        return False
    menu = observed.command_menu
    return (observed.selected and observed.draft == '/exit'
            and observed.selected_command == '/exit'
            and menu is not None and menu.present and menu.selected_index is not None
            and menu.candidates.count('/exit') == 1)


class SlashMenuWait(_core.SlashMenuWait):
    def __init__(self, text, *, operator=False):
        super().__init__(text, operator=operator, clock=_now)

    def ready(self, observed, *, picker_completed=False):
        return super().ready(observed, check_ready=partial(ready, picker_completed=picker_completed))


def _matches_paste_summary(view, text):
    return _core._matches_paste_summary(view, text, dsh_preview_check=True)


def _legacy_ready(observed, text, command, *, operator, picker_completed):
    if _agy_legacy_picker_key(observed, text, operator=operator) is not None:
        return False
    if picker_completed and command is not None and command != '/' and _agy_tab_completed(observed):
        return command == observed.draft
    return None


def _clipped_matches(observed, text, shown, expected, *, operator):
    return same_notice(observed, text, allow_clipped=True)


def ready(observed, text, *, operator=False, picker_completed=False):
    return _core.ready(observed, text, operator=operator, clipped_matches=_clipped_matches,
                       legacy_ready=partial(_legacy_ready, picker_completed=picker_completed),
                       dsh_preview_check=True)


def metadata_command(pane):
    return _core.metadata_command(pane, METADATA)


def _single_slash(view, text):
    menu = view.command_menu
    return (view.key_state is not None and menu is not None
            and menu.complete and menu.candidates == (text,) and menu.selected_index == 0
            and text == view.draft == view.selected_command and SLASH_NAME.fullmatch(text) is not None
            and view.command_ends_at_cursor and view.allows_paste(text)
            and not (view.waiting or view.running or view.redrawing or view.scrolled or view.compacting
                     or view.dsh_clipped or view.bottom_clipped or view.draft_continues))


def _stable_single_slash(before, view, text):
    return before == view and _single_slash(view, text)


def _resized_exit_picker(before, view):
    # KEY_STATE fields 6 and 7 are the pane width and height.
    return (view.editor == before.editor and view.selected and not view.mcp_preparing
            and not view.codex_queue_hint and _single_slash(view, '/exit')
            and view.key_state.split(':')[6:8] != before.key_state.split(':')[6:8])


def _stable_exit_selection(before, view, text):
    """An unchanged picker selects /exit, but without output generation the
    legacy key state (cursor, size, mode) cannot prove which row is active.
    Only a single visible candidate makes the selection certain.
    """
    menu = view.command_menu
    return (before == view and view.key_state is not None
            and selected_exit_picker(view, text)
            and menu is not None and menu.candidates == ('/exit',)
            and menu.complete and view.allows_paste(text))


def observed_key_command(pane, view, key, *, repeat=1, picker_before=None, picker_text=None):
    """Build a key command only when tmux can guard the observed effect."""
    def legacy_allowed(view, key):
        if key == 'BSpace':
            return False
        if key in ('Up', 'Down') or view.selected and key == 'Tab':
            # Antigravity can move and complete the picker without submitting.
            return repeat == 1 and _agy_legacy_picker_key(view, picker_text) == key
        if view.selected and key == 'C-m':
            # Older tmux can confirm one fully visible, stable slash option.
            return repeat == 1 and (_stable_single_slash(picker_before, view, picker_text)
                                    or _stable_exit_selection(picker_before, view, picker_text))
        return True

    return _core.observed_key_command(pane, view, key, key_state=KEY_STATE, repeat=repeat,
                                      legacy_allowed=legacy_allowed)


def capture_text(output, *, verify=False):
    metadata, separator, screen = output.partition('\n')
    if not separator:
        return None
    if verify:
        screen, newline, current = screen.removesuffix('\n').rpartition('\n')
        if not newline or current != metadata:
            return None
        screen += newline
    return metadata, screen


def capture(command, pane, *, on_frame=None, verify=False):
    meta = metadata_command(pane)
    trailer = [';', *meta] if verify else []
    result = command(*meta, ';', *screen_command(pane), *trailer)
    captured = capture_text(result.stdout or '', verify=verify) if not result.returncode else None
    if captured is None:
        return None
    metadata, screen = captured
    lines = screen.splitlines()
    if on_frame is not None:
        on_frame(metadata, lines)
    return frame(metadata,lines,pane)


def notice_prefix(text):
    """The header a notification starts with, with its optional message id."""
    match = NOTICE_HEAD.match(text)
    return match.group(0) if match else ''


def _notice_paste_digest(view, text, *, original=None):
    if view.editor in ('agy', 'claude', 'codex', 'dsh', 'hermes') and NOTICE_HEAD.match(text):
        # Keep existing receipts distinct by editor.
        provider = '' if view.editor == 'codex' else f'{view.editor}\0'
        if original is not None and original != text:
            # Distinct notifications can have the same visible preview.
            text = f'{original}\0{text}'
        return hashlib.sha256(f'{provider}{view.process}\0{text}'.encode()).digest()
    return b''


def _claude_notice_rows(height, start):
    """Rows a Claude notice may use, not just the ones below the caret.

    The prompt row is part of the notice.  An empty composer often leaves only
    two or three rows below it, but the composer grows into the transcript;
    using only those rows shrank a 400-character Japanese notice to a
    24-character preview.  Keep the measured minimum, cap the growth, and
    still use the larger current space when the pane already has it.

    A short window is the exception: Claude Code draws about a quarter of the
    window as composer rows.  When that quarter is no larger than the measured
    minimum, it is the ceiling even if the prompt sits high and leaves more
    rows below it; otherwise the estimate would accept a notice the composer
    cannot show.
    """
    current = max(0, height - start)
    room = min(CLAUDE_NOTICE_MIN_ROWS, max(0, height - 4))
    share = max(1, height // 4)
    if share <= CLAUDE_NOTICE_MIN_ROWS <= height - 4:
        current = min(current, share)
        room = min(room, share)
    return min(CLAUDE_NOTICE_MAX_ROWS, max(current, room))


def _notice_body_marker(text):
    marker = NOTICE_BODY.search(text)
    if marker is not None and marker[0] == NOTICE_PREVIEW:
        complete = next((match for match in NOTICE_BODY.finditer(text, marker.end())
                         if match[0] == NOTICE_COMPLETE), None)
        # A preview can open with a quote of the complete body marker.
        if complete is not None and (
                not text.endswith((' ' + NOTICE_PREVIEW_HINT, ' ' + LEGACY_NOTICE_PREVIEW_HINT))
                or text[marker.end():complete.start()].strip()):
            return complete
    return marker


def _legacy_notice_text(text):
    if not NOTICE_HEAD.match(text):
        return text
    if text.endswith(NOTICE_FETCH):
        return text.removesuffix(NOTICE_FETCH_HINT) + LEGACY_NOTICE_FETCH_HINT
    if NOTICE_PREVIEW in text and text.endswith(' ' + NOTICE_PREVIEW_HINT):
        return text.removesuffix(NOTICE_PREVIEW_HINT) + LEGACY_NOTICE_PREVIEW_HINT
    return text


def _claude_notice_variants(text, *, resuming=False):
    base = notice_prefix(text)
    if not base:
        return ()
    marker = _notice_body_marker(text)
    fetch_trailer = next((trailer for trailer in (NOTICE_FETCH, '. ' + LEGACY_NOTICE_FETCH_HINT)
                          if text.endswith(trailer)), '')
    if fetch_trailer and (marker is None or marker[0] == NOTICE_PREVIEW):
        head, body = text.removesuffix(fetch_trailer), ''
    elif marker is not None and (marker[0] == NOTICE_COMPLETE or
                                 text.endswith((NOTICE_PREVIEW_HINT, LEGACY_NOTICE_PREVIEW_HINT))):
        head, body = text[:marker.start()], text[marker.end():]
        if marker[0] == NOTICE_PREVIEW:
            body = NOTICE_TRAILER.sub('', body)
        fetch_trailer = NOTICE_FETCH
    else:
        return ()
    # Fixed cuts let a retry reconstruct the exact transmitted text after a
    # resize. The pane receipt binds that text to the full original notice.
    # Keep a useful amount of the body; a 24-character fragment is not.  The
    # 24 cut stays available only for receipts written by an older release.
    previews = [head + NOTICE_PREVIEW + body[:cut].rstrip() + NOTICE_PREVIEW_END
                for cut in (480, 240, 120, 60) if cut < len(body)]
    # The fetch hint is the shortest useful shape. A long Japanese subject can
    # still overflow a narrow composer, so offer deterministic truncations of
    # that subject as well; the first that fits is transmitted and recorded.
    rest = head[len(base):]
    sender_part, separator, subject = rest.partition(']: ')
    if separator:
        prefix = f'{base}{sender_part}]'
    else:
        sender_part, separator, subject = rest.partition(': ')
        prefix = f'{base}{sender_part}'
    fetch = [head + fetch_trailer]
    if separator:
        fetch.extend(f'{prefix}: {subject[:cut].rstrip()}…{fetch_trailer}'
                     for cut in (80, 60, 40, 30, 20, 12, 8, 4) if cut < len(subject))
        fetch.append(prefix + fetch_trailer)
        sender = rest.split(' [', 1)[0].split(': ', 1)[0].strip()
        if sender:
            # Last resort: keep the sender and the inbox hint, drop the
            # importance tag and subject so a 55-column editor still fits.
            fetch.append(f'{base}{sender}{fetch_trailer}')
    variants = [text, *previews, *fetch]
    if resuming and 24 < len(body):
        # Only an existing receipt can name this older, shorter shape.
        variants.append(head + NOTICE_PREVIEW + body[:24].rstrip() + NOTICE_PREVIEW_END)
    if resuming:
        variants.extend(map(_legacy_notice_text, tuple(variants)))
    return tuple(dict.fromkeys(variants))


def _claude_notice_fits(view, text):
    width, available = view.claude_notice_size
    width -= 4  # Prompt and continuation indent, with room at the right edge.
    if width <= 0 or available <= 0 or not view.claude_bottom_visible:
        return False
    rows, used = 1, 0
    for word in text.replace('\t', ' ' * 8).split(' '):
        cells = _row_width(word)
        if used and used + 1 + cells > width:
            rows, used = rows + 1, 0
        elif used:
            used += 1
        if cells:
            wrapped, col = divmod(used + cells - 1, width)
            rows, used = rows + wrapped, col + 1
    return rows <= available


def _same_clipped_prefix(view, text):
    """Verify a visible slice that starts inside the text and is cut at its end.

    The composer can draw every row but the caret's own row, so the visible
    draft is a contiguous slice of the notice.  Accept it only when that slice
    ends exactly where the next character would not fit, and the withheld tail
    is no more than one row: anything longer means we are not looking at the
    end of this notice.
    """
    width = view.pane_width
    rows = [line.strip() for line in view.draft.splitlines()]
    rows = [line for line in rows if line]
    if not width or not rows:
        return False
    # Only count the matched portion before the trailer, even when the
    # captured row shows just a prefix of that trailer.
    content_end = len(NOTICE_TRAILER.sub('', text.rstrip()))
    # The visible slice sits at the end of the notice. Repeated Japanese
    # phrases make the same row appear many times, so try the last
    # occurrences first instead of the first few.
    starts = []
    position = text.rfind(rows[0])
    while position >= 0 and len(starts) < 64:
        starts.append(position)
        position = text.rfind(rows[0], 0, position)
    for start in starts:
        cursor = start
        for index, row in enumerate(rows):
            if index:
                while cursor < len(text) and text[cursor] in ' \t':
                    cursor += 1
            if not text.startswith(row, cursor):
                break
            cursor += len(row)
        else:
            remaining = text[cursor:]
            if not remaining or _row_width(remaining) > width:
                continue
            # The withheld content starts a new row because the next glyph
            # does not fit after the last visible row.
            if _row_width(rows[-1]) + _row_width(remaining[0]) <= width:
                continue
            if visible_cells(text[start:min(cursor, content_end)]) < 24:
                continue
            return True
    return False


def same_notice(view, text, *, allow_clipped=False):
    """Compare a draft, optionally with its scrolled or clipped edges."""
    if (view.editor not in ('claude','codex','dsh','hermes','agy')
            or view.waiting or view.selected or not view.draft
            or view.draft_continues
            or not NOTICE_HEAD.match(text)):
        return False
    if view.scrolled or view.dsh_clipped or view.bottom_clipped:
        if not allow_clipped:
            return False
        if not view.bottom_clipped:
            remaining=text.rstrip()
            for line in reversed(view.draft.splitlines()):
                line=line.strip()
                if not remaining.endswith(line):
                    return False
                remaining=remaining.removesuffix(line).rstrip()
            # The generic inbox hint is shared by many unrelated notifications.
            content_end=len(NOTICE_TRAILER.sub('',text.rstrip()))
            return bool(remaining and visible_cells(text[len(remaining):content_end])>=24)
        # The whole notice can be visible when only the empty caret row was
        # clipped below the composer. A narrow pane hits this far more often
        # because the trailing cursor space wraps a short draft onto a row
        # that the height estimate did not allocate.
        whole=text.rstrip()
        for line in view.draft.splitlines():
            line=line.strip()
            if not whole.startswith(line):
                break
            whole=whole[len(line):].lstrip()
        else:
            if not whole:
                return True
        remaining=text.rstrip()
        for line in reversed(view.draft.splitlines()):
            line=line.strip()
            if not remaining.endswith(line):
                break
            remaining=remaining.removesuffix(line).rstrip()
        else:
            content_end=len(NOTICE_TRAILER.sub('',text.rstrip()))
            if remaining and visible_cells(text[len(remaining):content_end])>=24:
                return True
        return _same_clipped_prefix(view, text)
    remaining=text
    for line in view.draft.splitlines():
        line=line.strip()
        if not remaining.startswith(line):
            return False
        remaining=remaining[len(line):].lstrip()
    return not remaining


def _discard_unsubmitted_slash(command, admit, pane, before, text):
    """Remove an owned slash draft whose full text and caret are still visible."""
    if not SLASH_NAME.fullmatch(text) or not admit():
        return
    view = capture(command, pane, verify=True)
    if (view is None or view.identity != before.identity or view.editor != before.editor
            or view.draft != text or not view.command_ends_at_cursor or view.waiting
            or view.redrawing or view.running or view.scrolled or view.draft_continues
            or not view.allows_paste(text) or not admit()):
        return
    keys = observed_key_command(pane, view, 'BSpace', repeat=len(text))
    if keys is None:
        return
    result = command(*keys)
    if result.returncode or (result.stdout or '').strip() == KEY_REFUSED:
        return
    deadline = time.monotonic() + SUBMISSION_CLEAR_GRACE
    while time.monotonic() < deadline:
        view = capture(command, pane)
        if view is None or view.identity != before.identity or view.empty:
            return
        time.sleep(POLL)


def submit(command,admit,pane,text,*,deadline=None,on_wait=None,claim_handoff=None,discard_unsubmitted=False,
           prepare_mcp=False,on_owned_draft=None,on_trace=None,on_draft_failure=None,retry_pending=False,
           enter_handoff=None,message_read=None,before_submit_key=None,require_idle=False,recovery_target=None):
    """Watcher path. Refused means a prompt was never pasted."""
    timeout = DRAFT_PROBE_TIMEOUT if retry_pending else TIMEOUT
    end = time.monotonic() + timeout if deadline is None else deadline
    fd=None
    pasted=False
    draft_frame = None

    def remember_frame(metadata, lines):
        nonlocal draft_frame
        draft_frame = (metadata, lines)

    def defer(status, reason, *, owned=None):
        if on_wait is not None:
            on_wait(reason)
        if owned is not None and on_owned_draft is not None:
            on_owned_draft(owned)
        return status

    def trace(stage, result):
        if on_trace is not None:
            on_trace(stage, result)

    # A read receipt ends the delivery even when an earlier attempt could not
    # confirm the editor: the recipient already consumed this Mail.
    try:
        delivery = message_read() if message_read is not None else None
    except (OSError, ValueError):
        delivery = None
    if delivery == 'read':
        trace('confirm', 'read')
        return 'accepted'

    def capture_input(*, verify=False):
        options = {'verify': True} if verify else {}
        if on_draft_failure is not None:
            options['on_frame'] = remember_frame
        view = capture(command, pane, **options)
        return confirm_wrapped_editor(view) if needs_wrapped_editor(view, text) else view

    def capture_draft(identity):
        view = capture_input()
        if view is None or view.identity != identity or not view.redrawing:
            return view
        redraw_deadline = min(end, time.monotonic() + REDRAW_GRACE)
        while time.monotonic() < redraw_deadline:
            time.sleep(POLL)
            view = capture_input()
            if view is not None and view.identity != identity:
                return view
            if view is not None and not view.redrawing:
                return capture_input() if admit() else None
        return view

    try:
        current=capture(command,pane)
        if current is None:
            return defer('refused', 'input_not_found')
        fd=try_lock(current)
        if fd is None:
            return defer('refused', 'pane_locked')
        if not admit():
            return defer('refused', 'pane_changed')
        before=capture_draft(current.identity)
        if not before or before.identity!=current.identity:
            return defer('refused', 'pane_changed')
        if before.mcp_preparing and not (prepare_mcp and text == '/mcp'):
            return defer('refused', 'antigravity_mcp_preparing')
        if before.compacting and before.empty:
            return defer('refused', 'editor_compacting')
        if before.draft is None:
            return defer('refused', 'input_not_found')
        if before.waiting:
            return defer('refused', 'editor_waiting')
        if require_idle and (before.running or before.codex_queue_hint):
            return defer('refused', 'agent_working')
        if require_idle and not before.empty:
            return defer('refused', 'editor_not_empty')
        resuming=not before.empty
        resume_exit = resuming and selected_exit_picker(before, text)
        if (not resuming and text in {'/mcp', '/exit'} and not before.has_output_generation
                and (before.key_state is None or before.editor not in {'agy', 'dsh'})):
            # These commands need picker proof. Refuse before pasting when the
            # terminal cannot provide the guarded key state or the full menu.
            return defer('refused', 'completion_generation_unavailable')

        def stored_digest():
            try:
                return os.pread(fd, hashlib.sha256().digest_size, 0)
            except OSError:
                # A fixture lock may be a pipe or /dev/null; it cannot own a
                # receipt, so no clipped draft can be claimed from it.
                return b''

        original = text
        # Codex can position the cursor inside a cluster of spacing marks
        # (e.g. বাং) in tmux, overwriting part of the draft. Use the watcher's
        # fetch form before pasting; never tolerate stray cells on readback.
        codex_fetch = False
        if (before.editor == 'codex' and claim_handoff is not None
                and NOTICE_HEAD.match(text) and any(category(c) == 'Mc' for c in text)):
            header, separator, _ = text.partition(']: ')
            if separator and not any(category(c) == 'Mc' for c in header):
                text = header + ']' + NOTICE_FETCH
                codex_fetch = True
        variants = (_claude_notice_variants(text, resuming=resuming)
                    if before.editor == 'claude' and claim_handoff is not None else ())
        if resuming and not codex_fetch and NOTICE_HEAD.match(original):
            legacy = _legacy_notice_text(original)
            if (variants or legacy != original) and (stored := stored_digest()):
                originals = dict.fromkeys((original, legacy))
                candidates = dict.fromkeys((original, legacy, *variants))
                for source in originals:
                    matching = next((candidate for candidate in candidates if
                                     _notice_paste_digest(before, candidate, original=source) == stored), None)
                    if matching is not None:
                        original, text = source, matching
                        break
        digest = _notice_paste_digest(before, text, original=original)
        sized_notice = bool(variants and before.claude_notice_size is not None)

        def visible_draft_end(view):
            return not sized_notice or view.claude_bottom_visible

        def claude_receipt(view):
            if digest and view.claude_paste:
                marker = COLLAPSED.fullmatch(view.claude_paste)
                if marker and int(marker[1] or 0) == text.count('\n'):
                    return digest + view.claude_paste.encode()
            return b''

        def same_draft(view):
            if view.editor != before.editor or view.waiting or view.selected:
                return False
            if codex_fetch:
                # Different originals can share this header. Require our
                # receipt on retries and a fully visible, unchanged draft.
                return (not resuming or stored_digest() == digest) and same_notice(view, text)
            if view.scrolled or view.dsh_clipped or view.bottom_clipped:
                # A clipped draft hides part of its text. Claim it only when
                # this pane's lock records that we pasted this exact notice:
                # a matching visible tail could also be a human's own draft.
                return (bool(digest) and visible_draft_end(view)
                        and same_notice(view, text, allow_clipped=True)
                        and stored_digest() == digest)
            if not visible_draft_end(view):
                return False
            if same_notice(view,text):
                return True
            if receipt := claude_receipt(view):
                return os.pread(fd, len(receipt)+1, 0) == receipt
            # The capsule exposes only a count. A retry also needs the
            # digest saved under this pane's lock before our own paste.
            return (bool(digest) and view.editor == before.editor and _matches_paste_summary(view, text)
                    and os.pread(fd, len(digest)+1, 0) == digest)

        if enter_handoff is not None and enter_handoff.enter_attempted():
            # A prior process may have sent the key even if it was unable to
            # record the outcome. A later empty screen cannot distinguish a
            # completed submission from someone clearing the draft.
            trace('confirm', 'empty_unconfirmed' if before.empty else 'occupied')
            return defer('unknown', 'prior_delivery_unconfirmed' if before.empty else 'enter_not_confirmed',
                         owned=before if same_draft(before) else None)
        if retry_pending and before.empty:
            if before.editor == 'codex' or delivery != 'unread':
                # A queued Codex paste can still be waiting for its first
                # redraw. An unread message and an empty frame do not prove
                # the bytes were discarded, so wait for the owned draft.
                return defer('unknown', 'prior_delivery_unconfirmed')
            # The Mail is still unread and no draft is visible: a fresh paste
            # cannot deliver it twice. Clear the handoff's old failure marker
            # so the claim below accepts this one new attempt.
            if enter_handoff is not None and hasattr(enter_handoff, 'rearm'):
                if not enter_handoff.rearm():
                    return defer('unknown', 'prior_delivery_unconfirmed')

        fold_target = None
        if not resuming and sized_notice and not _claude_notice_fits(before, text):
            marker = _notice_body_marker(text)
            if marker and marker[0] == NOTICE_COMPLETE:
                fold_target = _claude_fold_target(before)
            if not fold_target:
                text = next((candidate for candidate in variants[1:]
                             if _claude_notice_fits(before, candidate)), None)
            if text is None:
                return defer('refused', 'notice_will_not_fit')
            digest = _notice_paste_digest(before, text, original=original)

        if resuming and not (same_draft(before) or resume_exit):
            return defer('refused', 'editor_not_empty')
        if not before.allows_paste(text):
            return defer('refused', 'paste_unavailable')
        if resuming and claim_handoff is not None and not claim_handoff(resuming=True):
            return defer('refused', 'pane_changed')
        if resuming:
            trace('paste', 'already_present')
        if before.compacting:
            return defer('unknown', 'editor_compacting', owned=before)
        name=None if resuming else 'orrery-submit-'+uuid.uuid4().hex
        pasted=resuming
        submit_key_attempted=False
        receipt = None
        accepted = False
        guarded_input = bare_slash(text) is not None or _bare_codex_skill(text) is not None
        saw_output_generation = current.has_output_generation or before.has_output_generation
        lost_output_generation = False

        def output_generation_lost(view):
            nonlocal saw_output_generation, lost_output_generation
            if view.has_output_generation:
                saw_output_generation = True
            elif saw_output_generation and (guarded_input or view.selected):
                lost_output_generation = True
            return lost_output_generation

        if output_generation_lost(before):
            return defer('unknown' if resuming else 'refused', 'completion_generation_unavailable')

        try:
            if name is not None:
                # Pad only the wire paste. Retry receipts still identify the
                # original notice even after a resize or process restart.
                payload = text.ljust(CLAUDE_FOLDED_PASTE_CHARS) if fold_target else text
                if command('load-buffer','-b',name,'-',input=payload).returncode:
                    return defer('refused', 'load_buffer_failed')
                if time.monotonic()>=end:
                    return defer('refused', 'submission_deadline')
                if not admit():
                    return defer('refused', 'pane_changed')
                current=capture_draft(before.identity)
                if not current or current.identity!=before.identity:
                    return defer('refused', 'pane_changed')
                if current.mcp_preparing and not (prepare_mcp and text == '/mcp'):
                    return defer('refused', 'antigravity_mcp_preparing')
                if current.compacting:
                    return defer('refused', 'editor_compacting')
                if not current.empty or not current.allows_paste(text):
                    return defer('refused', 'editor_changed')
                if output_generation_lost(current):
                    return defer('refused', 'completion_generation_unavailable')
                if fold_target:
                    if _claude_fold_target(current) != fold_target:
                        return defer('refused', 'notice_layout_changed')
                elif sized_notice and (current.claude_notice_size is None or not _claude_notice_fits(current, text)):
                    return defer('refused', 'notice_layout_changed')
                if claim_handoff is not None:
                    claim_codex = getattr(enter_handoff, 'claim_codex', None)
                    claimed = (claim_codex(current, text)
                               if current.editor == 'codex' and claim_codex is not None
                               else claim_handoff(resuming=False))
                    if not claimed:
                        return defer('unknown', 'prior_delivery_unconfirmed')
                if digest:
                    try:
                        os.ftruncate(fd, 0)
                        os.pwrite(fd, digest, 0)
                    except OSError:
                        # The receipt is advisory; never fail a paste on it.
                        pass
                pasted=True  # A timeout after the command starts cannot prove absence.
                trace('paste', 'attempted')
                if command('paste-buffer','-r','-p','-d','-b',name,'-t',pane).returncode:
                    trace('paste', 'failed')
                    return defer('unknown', 'paste_failed')
                trace('paste', 'written')
                if recovery_target:
                    receipt = _core.DraftReceipt.start(before, recovery_target, text,
                                                       notice=getattr(enter_handoff, 'key', None))
                if digest and hasattr(enter_handoff, 'pasted_here'):
                    enter_handoff.pasted_here = True
                if claim_handoff is not None and deadline is None:
                    # Give Claude a full deadline to draw the pasted input.
                    # Target admission and paste setup can be slow under load.
                    render_grace = CLAUDE_NOTICE_RENDER_GRACE if before.editor == 'claude' and digest else TIMEOUT
                    end = time.monotonic() + render_grace
            previous=None
            problem=None
            latest=None
            draft_frame=None
            navigated = None
            refused_exit = None
            menu_wait = SlashMenuWait(text)

            def remember_claude_paste(view):
                # Record the native capsule ID while this paste is being
                # observed. A different capsule can have the same line count.
                if not resuming and (receipt := claude_receipt(view)):
                    if os.pread(fd, len(digest)+1, 0) == digest:
                        os.pwrite(fd, receipt[len(digest):], len(digest))

            def confirmed_draft(view):
                # Hermes can echo the paste without its status row and rules.
                if (digest and view.editor != before.editor
                        and not (before.hermes and view.editor is None
                                 and view.foreground_command == before.foreground_command)):
                    return False
                picker_completed = navigated is not None and _agy_tab_completed(navigated)
                exit_picker = selected_exit_picker(view, text)
                return (not view.compacting and visible_draft_end(view)
                        and (not resuming or same_draft(view) or exit_picker)
                        and (exit_picker or menu_wait.ready(view, picker_completed=picker_completed)))

            def incomplete(reason, view):
                owned = view and view.identity == before.identity and (
                    same_draft(view) or selected_exit_picker(view, text))
                return defer('unknown', reason, owned=view if owned else None)

            while time.monotonic()<end:
                view=capture_input()
                if view is None and deadline is not None:  # A busy PC can miss a frame. The caller chose how long to look.
                    time.sleep(POLL)
                    continue
                if not view or view.identity!=before.identity:return defer('unknown', 'pane_changed')
                if output_generation_lost(view):
                    return defer('unknown', 'completion_generation_unavailable')
                latest=view
                if receipt:
                    receipt.observe(view, text)
                remember_claude_paste(view)
                if navigated is not None:
                    if not _picker_effect_guarded(navigated, view):
                        return defer('unknown', 'completion_generation_unavailable')
                    if not picker_effect_matches(navigated, view):
                        return defer('unknown', 'completion_mismatch')
                if refused_exit is not None:
                    # The first Enter provably did not run. Keep the same lock
                    # and require a resized, intact single-choice picker on
                    # every frame. Never navigate or paste again on this path.
                    if not _resized_exit_picker(refused_exit, view):
                        return incomplete('screen_changed_before_key', view)
                problem=completion_problem(view,text)
                selection_key = picker_key(view, text, navigating=navigated is not None)
                if refused_exit is not None and (selection_key or problem):
                    return incomplete('screen_changed_before_key', view)
                choice = ((view.editor, view.draft, view.selected_command)
                          if confirmed_draft(view) or problem == 'completion-mismatch' or selection_key else None)
                if choice is not None and choice==previous:
                    if not admit():
                        return defer('unknown', 'pane_changed')
                    if time.monotonic()>=end:
                        return defer('unknown', 'submission_deadline')
                    prior_view = view
                    view=capture_input(verify=guarded_input or view.selected)
                    if not view or view.identity!=before.identity:
                        return defer('unknown', 'pane_changed')
                    if output_generation_lost(view):
                        return defer('unknown', 'completion_generation_unavailable')
                    latest=view
                    remember_claude_paste(view)
                    if navigated is not None:
                        if not _picker_effect_guarded(navigated, view):
                            return defer('unknown', 'completion_generation_unavailable')
                        if not picker_effect_matches(navigated, view):
                            return defer('unknown', 'completion_mismatch')
                    if refused_exit is not None and prior_view != view:
                        return incomplete('screen_changed_before_key', view)
                    confirmed = confirmed_draft(view)
                    if (view.editor, view.draft, view.selected_command) == choice:
                        if selection_key or mismatched_command(view, text):
                            key = picker_key(view, text, navigating=navigated is not None)
                            if (key is None or key != selection_key or view.editor != before.editor
                                    or key != 'C-m' and not slash_navigation_matches(prior_view, view)):
                                return defer('unknown', 'completion_mismatch')
                            if time.monotonic() >= end:
                                return defer('unknown', 'submission_deadline')
                            args = observed_key_command(pane, view, key, picker_text=text)
                            if args is None:
                                return defer('unknown', 'completion_generation_unavailable')
                            result = command(*args)
                            if result.returncode:
                                return defer('unknown', 'completion_navigation_failed')
                            if (result.stdout or '').strip() == KEY_REFUSED:
                                return defer('unknown', 'screen_changed_before_key')
                            time.sleep(POLL)
                            if time.monotonic() >= end:
                                return defer('unknown', 'submission_deadline')
                            if not admit():
                                return defer('unknown', 'pane_changed')
                            navigated = capture_input(verify=True)
                            if navigated is None or navigated.identity != before.identity:
                                return defer('unknown', 'pane_changed')
                            if output_generation_lost(navigated):
                                return defer('unknown', 'completion_generation_unavailable')
                            if not _picker_effect_guarded(view, navigated):
                                return defer('unknown', 'completion_generation_unavailable')
                            if not picker_effect_matches(view, navigated, key):
                                return defer('unknown', 'completion_mismatch')
                            previous = None
                            continue
                        if confirmed and time.monotonic()<end:
                            key = 'Tab' if view.codex_queue_hint else 'C-m'
                            args = (observed_key_command(pane, view, key, picker_before=prior_view, picker_text=text)
                                    if guarded_input or view.selected
                                    else ['send-keys', '-t', pane, key])
                            if args is None:
                                return defer('unknown', 'completion_generation_unavailable')
                            if enter_handoff is not None and not enter_handoff.mark_enter_attempted():
                                return incomplete('prior_delivery_unconfirmed', view)
                            if before_submit_key is not None and not before_submit_key():
                                return incomplete('submit_key_refused', view)
                            if receipt:
                                receipt.last = None
                            submit_key_attempted=True
                            trace('submit', f'{key}:attempted')
                            result = command(*args)
                            if result.returncode:
                                trace('submit', f'{key}:failed')
                                check = capture_input()
                                if receipt:
                                    receipt.last = check
                                return incomplete('enter_failed', check)
                            if (result.stdout or '').strip() == KEY_REFUSED:
                                trace('submit', f'{key}:failed')
                                if (discard_unsubmitted and text == '/exit' and not resuming
                                        and refused_exit is None and key == 'C-m' and navigated is None
                                        and view.selected and not view.mcp_preparing
                                        and _stable_single_slash(prior_view, view, text)):
                                    refused_exit = view
                                    previous = None
                                    time.sleep(POLL)
                                    continue
                                return incomplete('screen_changed_before_key', view)
                            trace('submit', f'{key}:sent')
                            # Exit reports delivery of Enter. A terminating editor
                            # may never render another frame, let alone clear.
                            if discard_unsubmitted and text == '/exit' and key == 'C-m':
                                return 'sent'
                            entered_from = view
                            break
                previous=choice
                time.sleep(POLL)
            else:
                if latest and latest.compacting and same_draft(latest):
                    return incomplete('editor_compacting', latest)
                reason = 'completion_unverified' if problem=='completion-unverified' else 'draft_not_confirmed'
                if reason == 'draft_not_confirmed' and on_draft_failure is not None and draft_frame is not None:
                    on_draft_failure(*draft_frame)
                return incomplete(reason, latest)
            if (before.hermes and entered_from.editor is None
                    and entered_from.foreground_command == before.foreground_command):
                # Hermes can redraw the verified echo without its status
                # or rules. Confirm the clear in the admitted Hermes editor.
                entered_from = replace(entered_from, editor=before.editor)
            confirmation = SubmissionConfirmation(entered_from, text)
            if claim_handoff is not None and deadline is None:
                end = max(end, time.monotonic() + WATCHER_CLEAR_GRACE)
            trace('confirm', 'checking')
            checked_draft = None
            saw_clear = False
            while time.monotonic()<end:
                view=capture(command,pane)
                if receipt:
                    receipt.last = view
                if view is None and deadline is not None:
                    time.sleep(POLL)
                    continue
                if not view or view.identity!=before.identity:
                    trace('confirm', 'unavailable')
                    return defer('unknown', 'pane_changed')
                # Unstyled queue text can be a user's draft. Treat it as clear
                # here only after Enter replaced our verified Claude notice.
                if (digest and entered_from.editor == 'claude' and view.claude_colorless_queue_hint
                        and view.draft != entered_from.draft):
                    view = replace(view, draft='')
                latest=view
                checked_draft = view.draft
                if confirmation.accepted(view):
                    accepted = True
                    trace('confirm', 'empty_stable' if view.empty else 'accepted')
                    if digest:
                        try:
                            os.ftruncate(fd, 0)
                        except OSError:
                            pass
                    return 'accepted'
                saw_clear = saw_clear or confirmation.clear_since is not None
                time.sleep(POLL)
            trace('confirm', 'empty_unconfirmed' if saw_clear else 'occupied' if checked_draft else 'unavailable')
            return incomplete('enter_not_confirmed', latest)
        finally:
            if receipt:
                receipt.finish(submit_key_attempted, accepted)
            if hasattr(enter_handoff, 'pasted_here'):
                enter_handoff.pasted_here = False
            if name is not None:
                if discard_unsubmitted and pasted and not (submit_key_attempted or lost_output_generation):
                    try:
                        _discard_unsubmitted_slash(command, admit, pane, before, text)
                    except (OSError, RuntimeError, subprocess.TimeoutExpired):
                        pass
                try:command('delete-buffer','-b',name)
                except (OSError,RuntimeError,subprocess.TimeoutExpired):pass
    except (OSError,RuntimeError,subprocess.TimeoutExpired):
        return defer('unknown' if pasted else 'refused', 'terminal_unavailable')
    finally:
        if fd is not None:os.close(fd)

