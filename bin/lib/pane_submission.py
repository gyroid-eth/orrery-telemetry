"""Pane input protocol shared with ORRERY Telemetry's pane_submission.py.

Use the live tmux socket's inode and pane ID, independently of the client,
working directory, or provider. The lock can retain a digest of our pending
notice when the editor shows only its length, without storing its text.
"""
from __future__ import annotations

import hashlib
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
from unicodedata import category, east_asian_width


MCP_PREPARING = '@orrery-agy-mcp-preparing'
MCP_PREPARATION_WAIT = 24.0
KEY_STATE = ('#{pane_output_generation}:#{pid}:#{pane_id}:#{pane_pid}:#{cursor_y}:#{cursor_x}'
             ':#{pane_width}:#{pane_height}:#{pane_in_mode}:#{pane_dead}:#{alternate_on}')
KEY_STATE_VALUE = re.compile(r'[0-9]*:[0-9]+:%[0-9]+(?::[0-9]+){6}:[01]:[01]')
KEY_REFUSED = 'orrery-pane-key-state-changed'
METADATA = ('#{socket_path}\t#{pid}\t#{pane_id}\t#{pane_pid}\t#{cursor_y}\t#{pane_in_mode}'
            '\t#{cursor_x}\t#{bracket_paste_flag}\t#{pane_current_command}'
            '\t#{' + MCP_PREPARING + '}\t#{pane_width}\t#{pane_height}\t' + KEY_STATE)
POLL = .06
TIMEOUT = 5.0
DRAFT_PROBE_TIMEOUT = 2.0
WATCHER_CLEAR_GRACE = .75
CLAUDE_NOTICE_RENDER_GRACE = 7.0
REDRAW_GRACE = 1.0
SLASH_MENU_WAIT = .30
SLASH_MAX_STEPS = 3
SUBMISSION_CLEAR_GRACE = .25
SHELLS = frozenset({
    'ash', 'bash', 'busybox', 'cmd', 'csh', 'dash', 'elvish', 'fish', 'hush',
    'ksh', 'ksh93', 'mksh', 'nu', 'nushell', 'pdksh', 'powershell', 'pwsh',
    'sh', 'tcsh', 'xonsh', 'yash', 'zsh',
})
CONTROL_BYTES = re.compile(r'[\x00-\x1f\x7f-\x9f]')
MULTILINE_CONTROLS = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]')
EDITOR_EXECUTABLES = {
    'agy': {'agy', 'gemini'},
    'claude': {'claude'},
    'codex': {'codex'},
    'dsh': {'dsh'},
    'hermes': {'hermes'},
}
PROMPT = re.compile(r'^(\s*(?:(?:[⌸│☤]|[\w.-]+)\s+)?)([❯›»>⌘☤])(?:[ \u00a0]+|$)(.*)')
BORDER = re.compile(r'^[╭╰]?[─━]{8,}[╮╯]?$')
CLAUDE_NAMED_BORDER = re.compile(r'^[─━]{8,}[ \t]+\S(?:.*\S)?[ \t]+[─━]+$')
CLAUDE_SCROLLED_BORDER = re.compile(
    r'^[─━]{2,}[ \t]+[↑↓][ \t]+\d+[ \t]+more(?:[ \t]+[─━]+(?:[ \t]+\S(?:.*\S)?[ \t]+[─━]+)?)?$')
SGR = re.compile(r'\x1b\[[0-9;:]*m')
OSC8 = re.compile(r'\x1b\]8;[^;\x1b\x07]*;[^\x1b\x07]*(?:\x1b\\|\x07)')
DIM = re.compile(r'\x1b\[(?:[0-9]+;)*2(?:;[0-9]+)*m')
CLAUDE_QUEUE_HINT = 'Press up to edit queued messages'
CLAUDE_COMPACTING = re.compile(r'[✢✳✶✻✽·] +Compacting conversation…'
                               r'(?: \([0-9]+[hms](?: [0-9]+[ms])*\))?')
CLAUDE_COMPACT_TIP = re.compile(r'\s+⎿\s+Tip:')
CLAUDE_EFFORT = re.compile(r'\s+● \S+ · /effort')
CLAUDE_EXPAND_PASTE = re.compile(r'paste again to expand(?:[ \t]{2,}● \S+ · /effort)?')
CLAUDE_SUGGESTION = re.compile(r'^[  ]*\x1b\[(?:[0-9]+;)*2(?:;[0-9]+)*m[^\x1b]+(?:\x1b\[(?:0|22)?m[  ]*)?$')
CLAUDE_ARGUMENT_HINT = re.compile(r'\x1b\[(?:38;5;246|(?:0;)?2)m[^\x1b]+'
                                  r'(?:\x1b\[(?:0|22|39)?m)?[ \t]*$')
COLLAPSED = re.compile(r'\[Pasted text #\d+(?: \+(\d+) lines?)?\]')
HERMES_PASTE = re.compile(r'\[Pastedtext#(\d+):(\d+)lines→/.+/pastes/paste_\1_\d{6}\.txt\]')
HERMES_HINT = re.compile(r'^(?:msg=[\w-]+ · /queue · /bg · /steer · Ctrl\+C cancel|cli\.tui\.placeholder_busy)$')
HERMES_STATUS = re.compile(r'^(?:[^│]+ │ )?☤ \S')
HERMES_FLAT_STATUS = re.compile(r'^─ (ready|working|busy) │ [^│]+ │ [^│]+ │ voice (?:on|off)(?: │ .*?)?\s+─ \S')
HERMES_MENU_TOP = re.compile(r'^ *╔═{8,}╗┃?$')
HERMES_MENU_BOTTOM = re.compile(r'^ *╚═{8,}╝┃?$')
HERMES_BOX_ROW = re.compile(r'^ *║(.*)║┃?$')
HERMES_EDITOR_ROWS = 8
# Claude's composer grows into the transcript, but its visible text is bounded
# by the pane and by the rows below the current prompt. Six rows is the height
# a real 2.1.332 capture showed; the cap leaves the status and transcript room.
CLAUDE_NOTICE_MIN_ROWS = 6
CLAUDE_NOTICE_MAX_ROWS = 14
# A single-line bracketed paste this long renders as [Pasted text #N].
CLAUDE_FOLDED_PASTE_CHARS = 2001
ITALIC_CHANGE = re.compile(r'\x1b\[(0|3|23)m')
HERMES_TOOL_PROGRESS = re.compile(
    r'^  [^ \t┊│].* {2}\(\s*(?:\d+\.\ds|\d+m[0-5]\ds|cli\.shared\.duration_(?:s|ms_compact))'
    r'(?: · ↓ \d+(?:\.\d+)?[kM]? tok)?\)$')
HERMES_GHOST = re.compile(r'\x1b\[38;5;241m[^\x1b]+\x1b\[39m[ \t]*$')
HERMES_MENU_STYLING = re.compile(r'\x1b\[(?:[0-9]+;)*48;[25];[0-9;]+m')
PASTING = re.compile(r'^\s*(?:Pasting(?:…|\.\.\.)|Waiting for startup\b)', re.I)
AGY_MODE = re.compile(
    r'^(?:(?:\? for shortcuts|esc to cancel)\s{2,})?(?:auto|plan|accept[- ]edits)\s+·\s+', re.I)
AGY_MODE_ONLY = re.compile(r'^(?:(?:\? for shortcuts|esc to cancel)\s{2,})?(?:auto|plan|accept[- ]edits)$', re.I)
AGY_MODEL_FOOTER = re.compile(
    r'^(?:(?:\? for shortcuts|esc to cancel)\s{2,})?[^·\n]+\s+·\s+(?:low|medium|high|xhigh|max)$',
    re.I)
AGY_SCROLL_TEXT = r'↑ [1-9]\d* more lines?'
AGY_SCROLL_MARKER = re.compile(
    rf'(?:{SGR.pattern}|[ \t])*\x1b\[90m{AGY_SCROLL_TEXT}(?:{SGR.pattern})*[ \t]*')
AGY_PASTE = re.compile(r'\[Pasted\s+text\s+#[1-9]\d*\s+([1-9][0-9]{0,8})\s+chars\]')
AGY_PLACEHOLDER = {
    'Auto mode: edits & safe commands auto-approved (shift+tab to cycle)',
    'Accept-edits mode: file edits auto-approved (shift+tab to cycle)',
    'Plan mode: research & plan only (shift+tab to cycle)',
    'Best-of-N mode: parallel arms, /model to pick models (shift+tab to cycle)',
}
DSH_PLACEHOLDER = 'Say something, or type / for commands…'
DSH_COMPACT_WELCOME_PROMPT = re.compile(r'^(\s*│ )(❯)(\S.*)$')
DSH_PASTE = re.compile(
    r'▸ ([1-9][0-9]{0,8}) lines?・([1-9][0-9]{0,8})'
    r'(?: chars?・(?:(?P<preview>.+?)・)?hover to peek| *・hover to\n +chars? +peek)')
DSH_PASTE_STYLE = re.compile(r'\x1b\[38;5;145m(?=▸ )')
SLASH_NAME = re.compile(r'/[\w.:-]+')
CODEX_SKILL_NAME = r'[A-Za-z0-9_-]+(?::[A-Za-z0-9_-]+)*'
CODEX_SKILL_TOKEN = re.compile(r'\$' + CODEX_SKILL_NAME)
CODEX_SKILL_ROW = re.compile(r'^(?:([›»]) | {2})(' + CODEX_SKILL_NAME + r')[ \t]{2,}\[Skill\](?:[ \t]|$)')
CODEX_INSERT_HINTS = ('enter/tab insert · esc close', 'enter insert · esc close')
SENSITIVE_SLASH_COMMANDS = ('/login', '/logout', '/clear', '/exit', '/quit', '/new')
SLASH_OPTION = re.compile(r'^[ \t]{2,}' + SLASH_NAME.pattern + r'(?=[ \t]|$)')
CLAUDE_SLASH_SELECTION = re.compile(r'^[ \t]+❯[ \t]+(' + SLASH_NAME.pattern + r')(?=[ \t]|$)')
CODEX_SLASH_SELECTION = re.compile(r'^[›»][ \t]+(' + SLASH_NAME.pattern + r')(?=[ \t]|$)')
SLASH_CONTINUATION = re.compile(r'^[ \t]{8,}[^ \t/❯]')
REVERSE_VIDEO = re.compile(r'\x1b\[(?:[0-9]+;)*7(?:;[0-9]+)*m')
CODEX_PICKER_BACKGROUND = re.compile(r'\x1b\[48;2;(?:[0-9]{1,3};){2}[0-9]{1,3}m\Z')
DSH_COMMAND_MENU = re.compile(r'^\s*╭─ commands · (\d+) items? ─+╮$')
DSH_COMMAND_ROW = re.compile(r'^ *│ (?:(❯) | {2})([\w.:-]+)(?=[ \t]|│|$)')
HERMES_BOX_COMMAND = re.compile(r'^ {2}(' + SLASH_NAME.pattern + r')(?=[ \t]|$)')
AGY_COMMAND_ROW = re.compile(r'^([> ]) (' + SLASH_NAME.pattern + r')(?=[ \t]|$)')
AGY_COMMAND_HELP = '↑/↓ Navigate · enter Select · tab Complete'
AGY_COMMAND_MORE = re.compile(r'[↑↓] [1-9]\d* more')
AGY_WORKING = re.compile(r'^[\u2800-\u28ff]\s+Working(?:…|\.\.\.)$')
CODEX_WORKING = re.compile(r'^• (?:Working|Compacting context) \(.*\besc to interrupt\b')
CODEX_PASTE = re.compile(r'\[PastedContent([1-9][0-9]{0,8})chars\]')
CODEX_PASTE_STYLE = re.compile(r'\x1b\[(?:36|38;5;6)m(?=\[Pasted)')
CODEX_QUEUE_HINT = 'tab to queue message'
CODEX_CONTEXT_FOOTER = re.compile(r'(?:Context (?:100|[1-9]?\d)% (?:left|used)|(?:100|[1-9]?\d)% context left)')
CODEX_EFFORT_FOOTER = re.compile(
    r'[^·\n]+\s+(?:default|none|minimal|low|medium|high|xhigh|max|ultra)(?:\s+·(?:\s+.*)?)?', re.I)
# Codex marks the viewport edge with a dim arrow, even flush against the text.
CODEX_SCROLL_ARROW = re.compile(rf'{DIM.pattern}([↑↓])(?:{SGR.pattern})*[ \t]*$')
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
class SlashMenu:
    present: bool
    selected_command: str | None = None
    candidates: tuple[str, ...] = ()
    selected_index: int | None = None
    screen: tuple[str, ...] = ()
    inserts_skill: bool = False
    complete: bool = False


def _candidate_menu(candidates, selected, screen, *, inserts_skill=False, complete=False):
    index = selected[0] if len(selected) == 1 else None
    return SlashMenu(True, candidates[index] if index is not None else None,
                     tuple(candidates), index, tuple(screen), inserts_skill, bool(screen) and complete)


@dataclass(frozen=True)
class Frame:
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

    @property
    def identity(self):
        return self.socket, self.server, self.pane, self.process

    @property
    def has_output_generation(self):
        return bool(self.key_state and not self.key_state.startswith(':'))

    @property
    def empty(self):
        return self.draft == '' and not self.waiting and not self.selected

    def allows_paste(self, text, *, operator=False):
        if self.hermes_busy and not operator and not SLASH_NAME.fullmatch(text):
            # Hermes dispatches slash commands locally. Other input can
            # interrupt a running turn, depending on its busy input mode.
            return False
        if self.bracketed is not None:
            return self.bracketed
        # Before tmux 3.7, paste-buffer -p can see the mode but formats
        # cannot. Preserve TUI paste on those releases. In a shell, LF and
        # other control characters may be acted on before the draft is visible.
        return bool(self.foreground_command) and (
            self.foreground_command not in SHELLS
            or not CONTROL_BYTES.search(text)
            or self.wrapped_editor and not MULTILINE_CONTROLS.search(text))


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


def _editor_process(editor, pid, executable):
    if executable in EDITOR_EXECUTABLES[editor]:
        return True
    if editor == 'codex' and re.fullmatch(r'codex-(?:aarch64|x86_64)-[\w-]+', executable):
        return True
    if editor == 'agy' and sys.platform == 'linux':
        try:
            if os.readlink(f'/proc/{pid}/exe').endswith('/agy'):
                return True
        except OSError:
            pass
    node = executable in {'node', 'nodejs', 'mainthread'}
    python = re.fullmatch(r'python(?:\d+(?:\.\d+)*)?', executable)
    claude_version = editor == 'claude' and re.fullmatch(r'\d+\.\d+\.\d+', executable)
    if not (node or claude_version or editor == 'agy' or editor == 'hermes' and python):
        return False
    if claude_version:
        if sys.platform == 'linux':
            try:
                return os.readlink(f'/proc/{pid}/exe').endswith('/claude/versions/' + executable)
            except OSError:
                return False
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
    version = re.search(r'/claude/versions/(\d+)\.(\d+)\.(\d+)$', image)
    if version and tuple(map(int, version.groups())) >= (2, 1, 346):
        return pid, image, view.claude_viewport
    return None


def _slash_selection(lines, plain, start, *, codex):
    """Read the picker directly above the editor and identify its active row."""
    selection = CODEX_SLASH_SELECTION if codex else CLAUDE_SLASH_SELECTION
    # Codex separates the inline picker from the editor with a blank row.
    # Claude uses the top border and can show options below the selected row.
    # In a narrow pane Claude wraps a long description onto indented rows
    # that carry no command name; they belong to the option above them.
    present = False
    for index in range(start - 2, max(-1, start - 24), -1):
        row = plain[index]
        match = selection.match(row)
        if match:
            highlight = lines[index][:lines[index].index(match[0][0])]
            # Codex can draw the active row with an RGB background instead
            # of reverse video. In both cases the style precedes its marker.
            if not codex or REVERSE_VIDEO.search(highlight) or CODEX_PICKER_BACKGROUND.search(highlight):
                return SlashMenu(True, match[1])
            return SlashMenu(True)
        if SLASH_OPTION.match(row):
            present = True
        elif codex or not SLASH_CONTINUATION.match(row):
            break
    return SlashMenu(present)


def _box_edge(row):
    """A box border through its closing corner.

    tmux can leave one character of the previous frame beyond the right edge
    of a redrawn box. That character is outside the box, so it is not box
    content; the row inside the borders is still checked unchanged.
    """
    row = row.strip()
    corner = min((index for index in (row.find('╮'), row.find('╯')) if index >= 0),
                 default=-1)
    return row[:corner + 1] if corner >= 0 else row


def _claude_slash_menu(lines, plain, start, cursor):
    border = _box_edge(plain[start - 1]) if start else ''
    if start < 2 or not (BORDER.fullmatch(border) or CLAUDE_NAMED_BORDER.fullmatch(border)):
        return SlashMenu(False)
    return _slash_selection(lines, plain, start, codex=False)


def _codex_slash_menu(lines, plain, start, cursor):
    if start < 2 or plain[start - 1].strip():
        return SlashMenu(False)
    return _slash_selection(lines, plain, start, codex=True)


def _codex_skill_menu(lines, plain, start):
    floor = max(0, start - 24)
    hint = next((i for i in range(start - 1, floor - 1, -1) if plain[i].strip()), None)
    if hint is None:
        return SlashMenu(False)
    if plain[hint].strip().lower() not in CODEX_INSERT_HINTS:
        return SlashMenu(True, inserts_skill=True) if CODEX_SKILL_ROW.match(plain[hint]) else SlashMenu(False)
    candidates, selected = [], []
    for index in range(hint - 1, floor - 1, -1):
        if not plain[index].strip():
            if candidates:
                break
            continue
        match = CODEX_SKILL_ROW.match(plain[index])
        if not match:
            break
        if match[1]:
            highlight = lines[index].split(match[1], 1)[0]
            if not (REVERSE_VIDEO.search(highlight) or CODEX_PICKER_BACKGROUND.search(highlight)):
                return SlashMenu(True, inserts_skill=True)
            selected.append(len(candidates))
        candidates.append('$' + match[2])
    return _candidate_menu(candidates, selected, (), inserts_skill=True)


def _dsh_slash_menu(lines, plain, start, cursor):
    # The command box ends immediately above the editor's top border.
    if start < 3 or not BORDER.fullmatch(_box_edge(plain[start - 2])):
        return SlashMenu(start >= 2 and bool(DSH_COMMAND_ROW.match(plain[start - 2])))
    floor = max(0, start - 24)
    saw_option = False
    for header in range(start - 3, floor - 1, -1):
        row = plain[header]
        if match := DSH_COMMAND_MENU.fullmatch(_box_edge(row)):
            break
        if not row.strip().startswith('│'):
            return SlashMenu(saw_option)
        saw_option = saw_option or bool(DSH_COMMAND_ROW.match(row))
    else:
        return SlashMenu(saw_option)
    candidates, selected = [], []
    screen = [row.rstrip() for row in plain]
    for index in range(header + 1, start - 2):
        option = DSH_COMMAND_ROW.match(plain[index])
        if option is None:
            return SlashMenu(True)
        if option[1]:
            selected.append(len(candidates))
        candidates.append('/' + option[2])
        screen[index] = option[2] + ' ' + plain[index][option.end():].strip()
    # A clipped list still proves its highlighted row, but moving within it
    # would require tracking the viewport and positions that are off screen.
    # Scroll indicators sit outside the border matched by _box_edge().
    header_suffix = plain[header].partition('╮')[2]
    return _candidate_menu(candidates, selected, screen if len(candidates) == int(match[1]) else (),
                           complete=not any(marker in header_suffix for marker in '▴▾'))


def _hermes_status_before_rule(plain, start):
    # tmux can wrap the old full-width rule when a Cockpit client resizes
    # the pane. Its last fragment can be shorter than a complete rule.
    status = start - 1
    while status >= 0:
        row = _box_edge(plain[status])
        if not (BORDER.fullmatch(row) or row and not row.strip('─')):
            break
        status -= 1
    if (0 <= status < start - 1 and BORDER.fullmatch(_box_edge(plain[status+1]))
            and HERMES_STATUS.match(plain[status].strip())):
        return status
    return None


def _hermes_top_menu(lines, plain, start, draft_start):
    if not start:
        return SlashMenu(False)
    previous = plain[start - 1].rstrip()
    if not HERMES_MENU_BOTTOM.fullmatch(previous):
        option = HERMES_BOX_ROW.fullmatch(previous)
        return SlashMenu(bool(option and HERMES_BOX_COMMAND.match(option[1])))
    for header in range(start - 2, max(-1, start - 24), -1):
        if HERMES_MENU_TOP.fullmatch(plain[header].rstrip()):
            break
        if not HERMES_BOX_ROW.fullmatch(plain[header].rstrip()):
            return SlashMenu(True)
    else:
        return SlashMenu(True)
    candidates, selected = [], []
    screen = [row.rstrip().removesuffix('┃') for row in plain]
    # Prompt Toolkit previews the selected completion in the buffer as the
    # highlight moves. The caller verifies that change separately.
    screen[start] = plain[start][:draft_start]
    for index in range(header + 1, start - 1):
        body = HERMES_BOX_ROW.fullmatch(plain[index].rstrip())[1]
        if match := HERMES_BOX_COMMAND.match(body):
            highlight = lines[index].split(match[1], 1)[0]
            if HERMES_MENU_STYLING.search(highlight):
                selected.append(len(candidates))
            candidates.append(match[1])
        elif not body.startswith('    '):
            return SlashMenu(True)
    return _candidate_menu(candidates, selected, screen)


def _hermes_slash_menu(lines, plain, start, cursor):
    """The compact menu sits directly below the composer without a rule."""
    first = cursor + 1
    lower_rule = first < len(plain) and BORDER.fullmatch(plain[first].strip())
    if lower_rule:
        first += 1
    elif _hermes_status_before_rule(plain, start) is None:
        return SlashMenu(False)
    if first >= len(lines) or not HERMES_MENU_STYLING.search(lines[first]):
        return SlashMenu(False)
    matches = []
    for row, styled in zip(plain[first:first + 12], lines[first:first + 12]):
        if not row.strip() or not HERMES_MENU_STYLING.search(styled):
            break
        matches.append(re.match(SLASH_NAME.pattern + r'(?=[ \t]|$)', row.strip()))
    if not lower_rule and (not matches or not matches[0]):
        return SlashMenu(False)
    # Native themes vary the highlight colors. A multi-row picker is
    # ambiguous without a proven highlight, so leave it in the terminal.
    return SlashMenu(True, matches[0][0] if len(matches) == 1 and matches[0] else None)


def _agy_slash_menu(lines, plain, start, cursor):
    first = cursor + 2  # The menu starts below the editor's lower rule.
    if first >= len(plain) or not BORDER.fullmatch(plain[first - 1].strip()):
        return SlashMenu(False)
    screen = [row.rstrip() for row in plain]
    stop = min(len(plain), cursor + 20)
    footer = next((index for index in range(first, stop)
                   if screen[index].strip() == AGY_COMMAND_HELP), None)
    if footer is None:
        # A cropped picker can still block literal input. Its rows cannot
        # authorize navigation without the native controls below them.
        return SlashMenu(any(AGY_COMMAND_ROW.match(row) for row in screen[first:stop]))
    if [row.strip() for row in screen[first:footer] if row.strip()] == ['No matches']:
        return SlashMenu(False)
    candidates = []
    selected = []
    complete = True
    for index in range(first, footer):
        row = screen[index]
        label = row.strip()
        if label == 'No matches':
            return SlashMenu(True)
        if match := AGY_COMMAND_ROW.match(row):
            if match[1] == '>':
                selected.append(len(candidates))
            candidates.append(match[2])
            # Highlighting may change the marker's styling and the row padding.
            screen[index] = ' '.join((match[2], row[match.end():].strip())).rstrip()
        elif AGY_COMMAND_MORE.fullmatch(label):
            complete = False
        elif label and not row.startswith('    '):
            # Options start at column two. Descriptions wrap farther right.
            return SlashMenu(True)
    return _candidate_menu(candidates, selected, screen if candidates else (), complete=complete)


SLASH_PICKERS = {
    'claude': _claude_slash_menu,
    'codex': _codex_slash_menu,
    'dsh': _dsh_slash_menu,
    'hermes': _hermes_slash_menu,
    'agy': _agy_slash_menu,
}

def _slash_view(lines):
    """Identify a command's native view by its title and controls together."""
    rows = [row.strip() for row in lines if row.strip()]
    if not rows:
        return None
    footer = rows[-1]
    if footer == '←/→ to switch · Esc to close' and any(
            re.fullmatch(r'Help\s+General\s+Commands\s+Custom commands', row) for row in rows):
        return 'claude', '/help'
    if footer.endswith('Enter to save · Esc to cancel') and 'Select model' in rows:
        return 'claude', '/model'
    if footer == '↓ to navigate · ↑ to switch tabs · Esc to go back' and any(
            row.startswith('│ ⌕ Search settings…') for row in rows):
        return 'claude', '/config'
    if footer == 'enter select · esc back' and 'Select Model and Effort' in rows:
        return 'codex', '/model'
    if AGY_MODE.match(footer) or AGY_MODEL_FOOTER.fullmatch(footer) or AGY_MODE_ONLY.fullmatch(footer):
        controls = ' '.join(' '.join(rows[-3:-1]).split())
        if controls.endswith('Keyboard: ↑/↓ Navigate ←/→ Switch View esc Close') and any(
                re.fullmatch(r'Antigravity CLI\s+general\s+commands\s+shortcuts', row) for row in rows):
            return 'agy', '/help'
        if controls.endswith('Keyboard: ↑/↓ Navigate ←/→ Effort enter Select esc Go Back') and 'Switch Model' in rows:
            return 'agy', '/model'
        if controls.endswith('Keyboard: ↑/↓ Navigate enter Actions esc Exit') and 'MCP Servers' in rows:
            return 'agy', '/mcp'
    for index, title in enumerate(rows):
        if title == 'Model' and index + 1 < len(rows) and rows[index+1].startswith(
                'Tab / Shift+Tab providers · ↑/↓ model · Enter select · Esc cancel'):
            return 'dsh', '/model'
        if title.startswith('╭─ cli.tui.picker_title_provider ─') and any(
                row.startswith('│ cli.tui.picker_current_hint') for row in rows[index+1:index+4]):
            return 'hermes', '/model'
    return None


def _hermes_compact_hint(styled, draft):
    # The busy prompt itself may be italic. Check the style at the first
    # character of the placeholder, after any reset between glyph and text.
    if not draft:
        return False
    prefix, found, _ = styled.partition(draft)
    changes = ITALIC_CHANGE.findall(prefix)
    return bool(found and changes and changes[-1] == '3')


def _hermes_running(lines, plain, start):
    index = _hermes_status_before_rule(plain, start)
    if index is None:
        index = start - 2
    if index < 0:
        return False
    if HERMES_STATUS.match(plain[index].strip()):
        if '│ ⏱ ' in plain[index] or '· ⏱ ' in plain[index]:
            return True
        index -= 1
    # Hermes puts the live hint directly above its status bar and optional spacer.
    if index >= 0 and not plain[index].strip():
        index -= 1
    return (index >= 0 and '\x1b[3m' in lines[index]
            and HERMES_TOOL_PROGRESS.fullmatch(plain[index].rstrip()) is not None)


def _row_width(row):
    return sum(2 if east_asian_width(c) in ('F', 'W') else 1
               for c in row.rstrip() if category(c) not in ('Mn', 'Me', 'Cf'))


def _hermes_scrolled_draft(lines, plain, cursor, column):
    # Hermes keeps eight composer rows after scrolling the prompt out. The
    # compact layout omits the lower rule, leaving the status and upper rule.
    top = cursor - HERMES_EDITOR_ROWS
    if top < 1 or (status := _hermes_status_before_rule(plain, top+1)) is None:
        return None
    below = [row.strip() for row in plain[cursor+1:] if row.strip()]
    if (below and (len(below) != 1 or not BORDER.fullmatch(below[0]))
            or PROMPT.match(plain[top+1].rstrip())):
        return None
    if not plain[cursor].strip():
        # Prompt Toolkit can leave the caret on a new visual row when the
        # draft ends exactly at the right edge of the preceding row.
        if column or _row_width(plain[cursor-1]) != len(_box_edge(plain[status+1])):
            return None
    draft = '\n'.join(row.strip() for row in plain[top+1:cursor+1]).strip()
    if draft:
        return draft, _hermes_running(lines, plain, top+1)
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


def _frame(fields, lines, pane, *, size=None):
    if (len(fields)!=9 or fields[2]!=pane or not re.fullmatch(r'%[0-9]+',pane)
            or not all(fields[i].isdigit() for i in (1,3,4,5,6))
            or fields[7] not in ('', '0', '1')):
        return None
    path=Path(fields[0])
    if not path.is_absolute():
        return None
    server,process,cursor,mode,column=map(int,(fields[1],*fields[3:7]))
    if not server or not process:
        return None
    base=(path,server,pane,process)
    bracketed = fields[7] == '1' if fields[7] else None
    command = fields[8].rsplit('/', 1)[-1].lower().lstrip('-').removesuffix('.exe')
    unavailable = Frame(*base, None, False, bracketed=bracketed, foreground_command=command)
    if mode or cursor>=len(lines):
        return unavailable
    # tmux adds a link target to the styled capture, separate from its visible text.
    lines=[OSC8.sub('',line) for line in lines]
    plain=[SGR.sub('',line) for line in lines]
    colorless = lines == plain
    slash_view = _slash_view(plain)
    if bracketed is False:
        return replace(unavailable, slash_view=slash_view)
    if (cursor==0 and column==2 and plain[0].startswith('❯ ')
            and not any(row.strip() for row in plain[1:])
            and _hermes_compact_hint(lines[0], plain[0][2:].strip())):
        # During a Hermes resize the status and rules can disappear for a redraw.
        # Treat this as a reason to read again, without admitting input.
        return Frame(*base,None,False,redrawing=True)
    if scrolled_hermes := _hermes_scrolled_draft(lines, plain, cursor, column):
        draft, busy = scrolled_hermes
        return Frame(*base, draft, False, hermes=True, bracketed=bracketed,
                     foreground_command=command, scrolled=True, editor='hermes',
                     hermes_busy=busy, running=busy,
                     draft_continues=column < _row_width(plain[cursor]),
                     slash_view=slash_view)
    if clipped_hermes := _hermes_clipped_draft(lines, plain, cursor):
        draft, busy, top_clipped, width = clipped_hermes
        return Frame(*base, draft, False, hermes=True, bracketed=bracketed,
                     foreground_command=command, scrolled=top_clipped, editor='hermes',
                     hermes_busy=busy, running=busy, slash_view=slash_view,
                     pane_width=width, bottom_clipped=True)
    for start in range(cursor,-1,-1):
        line=plain[start].rstrip()
        if BORDER.fullmatch(line.strip()):
            break
        if CLAUDE_SCROLLED_BORDER.fullmatch(line.strip()):
            # A tall Claude draft scrolls inside its frame: the prompt glyph
            # and the first rows are hidden above this marker.
            tail=[row.strip() for row in plain[cursor+1:] if row.strip()]
            if start==cursor or '↑' not in line or not tail or not (
                    BORDER.fullmatch(tail[0]) or CLAUDE_SCROLLED_BORDER.fullmatch(tail[0])):
                break
            draft='\n'.join(row.strip() for row in plain[start+1:cursor+1]).strip()
            return Frame(*base, draft, False, bracketed=bracketed,
                         foreground_command=command, editor='claude', scrolled=True, slash_view=slash_view,
                         draft_continues='↓' in tail[0] or column < _row_width(plain[cursor]),
                         compacting=_claude_compacting(plain[:start], tail[1:]))
        match=PROMPT.match(line)
        if not match and '\x1b[38;5;145m' in lines[start].partition('❯')[2]:
            # The narrow dsh welcome screen can draw its hint flush against the glyph.
            match=DSH_COMPACT_WELCOME_PROMPT.match(line)
        if not match:
            continue
        prefix,glyph,first=match.groups()
        left=prefix.strip()
        dsh_prompt = glyph in ('❯', '⌘') and left in ('⌸', '│')
        top=plain[start-1].strip() if start>0 else ''
        hermes_menu = (_hermes_top_menu(lines, plain, start, match.start(3))
                       if glyph == '❯' and prefix == ' ' and cursor == start else SlashMenu(False))
        flat_status = HERMES_FLAT_STATUS.match(top) if glyph == '❯' and prefix == ' ' else None
        flat_hermes = hermes_menu.present or flat_status is not None
        flat_busy = flat_status is not None and flat_status[1] != 'ready'
        tail=[row.strip() for row in plain[cursor+1:] if row.strip()]
        bottom = tail[0] if tail else ''
        if dsh_prompt:
            top = _box_edge(top)
            bottom = _box_edge(bottom)
        hermes_top = ((glyph == '❯' and left not in ('⌸', '│') or glyph == '☤' and not left)
                      and _hermes_status_before_rule(plain, start) is not None)
        upper=bool(hermes_top or BORDER.fullmatch(top) or
                   (glyph=='❯' and not left and CLAUDE_NAMED_BORDER.fullmatch(top)))
        lower=bool(BORDER.fullmatch(bottom))
        framed=upper and lower
        # Narrow Hermes hides the lower rule. Its status bar still sits
        # directly above the top rule, and its busy glyph stands alone.
        compact_hermes = (not lower and hermes_top
                          and (not tail or _hermes_slash_menu(lines, plain, start, cursor).present))
        if glyph == '☤' and not compact_hermes:
            continue
        # The picker can be between the border and the status line. Offline
        # Antigravity can show the mode alone before it has loaded its model.
        agy = glyph == '>' and framed and any(
            AGY_MODE.match(row) or AGY_MODEL_FOOTER.fullmatch(row) or AGY_MODE_ONLY.fullmatch(row)
            for row in tail[1:20])
        boxed=dsh_prompt and upper and (glyph!='⌘' or framed)
        if glyph=='⌘' and not boxed:
            continue
        if (glyph=='>' and not agy) or (left and not boxed and not compact_hermes and (glyph!='❯' or not framed)):
            continue
        if prefix and not left and glyph=='❯' and not flat_hermes:
            # Claude indents its selected completion row above the editor.
            continue
        body=[first,*plain[start+1:cursor+1]]
        scrolled = False
        more_below = False
        if agy and not left and start < cursor and (
                AGY_SCROLL_MARKER.fullmatch(lines[start].partition('>')[2])
                or (colorless and re.fullmatch(AGY_SCROLL_TEXT, first))):
            # Antigravity draws the scroll indicator in place of the first row.
            body.pop(0)
            scrolled = True
            more_below = column < _row_width(plain[cursor])
        if glyph in ('›', '»'):
            top_arrow = CODEX_SCROLL_ARROW.search(lines[start])
            last_arrow = CODEX_SCROLL_ARROW.search(lines[cursor])
            if top_arrow:
                body[0] = body[0].removesuffix(top_arrow[1]).rstrip()
                scrolled = top_arrow[1] == '↑'
                more_below = top_arrow[1] == '↓'
            if last_arrow and last_arrow[1] == '↓':
                body[-1] = body[-1].rstrip().removesuffix('↓').rstrip()
                more_below = True
        if boxed:
            body=[part.rstrip().removesuffix('⛶').removesuffix('│').rstrip() for part in body]
        draft='\n'.join(body).strip()
        if agy and scrolled and not draft:
            return replace(unavailable, slash_view=slash_view)
        if boxed and start==cursor and column<=len(prefix)+2:
            placeholder=draft.removesuffix('…')
            if (placeholder and DSH_PLACEHOLDER.startswith(placeholder)
                    and '\x1b[38;5;145m' in lines[start].partition('❯')[2]):
                draft=''
        above=plain[max(0,start-7):start]
        around=[*above,*plain[cursor+1:cursor+9]]
        hermes = flat_hermes or compact_hermes or (glyph=='❯' and framed and not boxed and (
            hermes_top or bool(left) or any('☤' in row for row in around)))
        hermes_busy = flat_busy or hermes and (left=='☤' or glyph=='☤')
        waiting=any(PASTING.match(row) for row in around)
        if glyph=='❯' and framed and not boxed and not hermes and cursor==start and draft.startswith('/'):
            # Claude renders an argument hint one cell after the caret when
            # a space follows the command. Only strip that styled suffix.
            if hint := CLAUDE_ARGUMENT_HINT.search(lines[start]):
                visible = SGR.sub('', lines[start][:hint.start()])
                if len(visible) == column + 1 and visible.endswith('  '):
                    typed = PROMPT.fullmatch(visible.rstrip())
                    if typed and SLASH_NAME.fullmatch(typed[3]):
                        draft = typed[3]
        # Recognize native hints only at the starting caret. Style matters for
        # rotating Hermes suggestions and distinguishes Codex hints from drafts.
        claude_colorless_queue_hint = False
        if cursor==start and column<=len(prefix)+2:
            styled=lines[start]
            # A queued turn leaves an empty Claude editor that draws this
            # dim hint, with the caret possibly styling its first letter.
            # After a turn Claude can also suggest a next prompt, drawn
            # entirely dim; a typed draft is never dim.
            claude_editor = glyph == '❯' and framed and not boxed and not hermes
            claude_queue_text = draft == CLAUDE_QUEUE_HINT
            claude_hint=(claude_editor and
                         ('\x1b[3m' in styled or (claude_queue_text and DIM.search(styled))
                          or bool(CLAUDE_SUGGESTION.match(styled.partition('❯')[2]))))
            claude_colorless_queue_hint = (claude_editor and colorless and claude_queue_text
                                           and column == match.start(3))
            hermes_hint = hermes and (not hermes_busy or HERMES_HINT.fullmatch(draft)) and (
                _hermes_compact_hint(styled, draft) if compact_hermes else '\x1b[3m' in styled)
            flat_hermes_hint = (flat_hermes and column == 0 and re.fullmatch(r'Try "[^\n]*"', draft)
                                and HERMES_MENU_STYLING.search(styled.partition('❯')[2]))
            if (glyph in ('›', '»') and draft=='Ask Codex to do anything' and '\x1b[2m' in styled
                    or claude_hint or hermes_hint or flat_hermes_hint
                    or agy and draft in AGY_PLACEHOLDER):
                draft=''
        # A caret at the beginning of a multiline draft isn't an empty editor.
        # Check the lower edge or a recognized footer before accepting it.
        codex_queue_hint = glyph in ('›', '»') and bool(tail and tail[0].startswith(CODEX_QUEUE_HINT))
        footer=tail and (codex_queue_hint or tail[0].startswith(('? for shortcuts','← for agents','⏵','⏸')))
        if glyph in ('›', '»') and tail and not footer:
            footer = (any(CODEX_CONTEXT_FOOTER.fullmatch(part.strip()) for part in tail[0].split('·'))
                      or tail[0].startswith('% context left')
                      or (len(tail) > 1 and tail[1].startswith(('← for agents', '? for shortcuts'))))
            if not footer and CODEX_EFFORT_FOOTER.fullmatch(tail[0]):
                # With Context hidden the native status row is indented and
                # separated from the composer by an empty row.
                status = next(row for row in plain[cursor+1:] if row.strip())
                footer = command == 'codex' or (not plain[cursor+1].strip() and status.startswith('  '))
        if not draft and tail and not (lower or footer or waiting):
            return replace(unavailable, slash_view=slash_view)
        menu=(start>=2 and upper and bool(re.match(r'^[ \t]+❯[ \t]+\S',plain[start-2])))
        if glyph in ('›', '»'):
            previous_row=next((row.strip().lower() for row in reversed(above) if row.strip()), '')
            menu=previous_row.startswith(CODEX_INSERT_HINTS)
        editor = ('dsh' if boxed else 'hermes' if hermes else 'agy' if agy else
                  'codex' if glyph in ('›', '»') else 'claude' if upper or command=='claude' else None)
        compacting = (editor == 'claude' and framed
                      and _claude_compacting(plain[:start-1], tail[1:]))
        claude_paste = (draft if editor == 'claude' and framed and cursor == start
                        and column == _row_width(line) and COLLAPSED.fullmatch(draft)
                        and any(CLAUDE_EXPAND_PASTE.fullmatch(row) for row in tail[1:]) else None)
        sized_paste = None
        dsh_paste = None
        if editor == 'codex' and CODEX_PASTE_STYLE.search(lines[start]):
            sized_paste = CODEX_PASTE.fullmatch(''.join(draft.split()))
        elif editor == 'agy':
            sized_paste = AGY_PASTE.fullmatch(draft)
        elif editor == 'dsh' and framed and left == '⌸' and glyph == '❯' and first.strip() in ('', '⛶'):
            # Narrow dsh wraps the two labels in separate columns. The
            # logical caret can share the second row of the rendered card.
            caret_on_card = (cursor == start+2 and column == len(prefix)+2
                             and bool(plain[cursor].strip()) and not plain[cursor+1].strip())
            if (cursor > start+1 and (caret_on_card or not plain[cursor].strip())
                    and DSH_PASTE_STYLE.search(lines[start+1])):
                end = cursor+1 if caret_on_card else cursor
                card = '\n'.join(row.rstrip() for row in plain[start+1:end]).lstrip()
                dsh_paste = DSH_PASTE.fullmatch(card)
        paste_chars = int(sized_paste[1]) if sized_paste else None
        paste_lines = None
        if dsh_paste:
            paste_lines, paste_chars = map(int, dsh_paste.group(1, 2))
        command_menu = None
        if editor == 'codex' and draft.startswith('$'):
            command_menu = _codex_skill_menu(lines, plain, start)
        elif hermes_menu.present:
            command_menu = hermes_menu
        elif editor is not None and (draft.startswith('/') or hermes):
            command_menu = SLASH_PICKERS[editor](lines, plain, start, cursor)
        selected_command = command_menu.selected_command if command_menu else None
        if command_menu and command_menu.present:
            menu = True
            footer = footer or compact_hermes
        if hermes and draft.startswith('/') and start == cursor:
            clean = SGR.sub('', HERMES_GHOST.sub('', lines[start]))
            if len(clean) == column and (typed := PROMPT.match(clean)):
                draft = typed[3].strip()
        # The welcome editor shows a single horizontal slice, and the main
        # editor shows at most five rows. Both can hide the start of a paste.
        dsh_clipped = boxed and framed and glyph=='❯' and (
            (left=='│' and start==cursor and line.endswith('  │')) or
            (left=='⌸' and cursor-start==4))
        running = (
            flat_busy
            or (hermes_busy and _hermes_running(lines, plain, start))
            or (editor == 'claude' and any(' · esc to interrupt' in row for row in tail[1:]))
            or (editor == 'codex' and any(CODEX_WORKING.match(row.strip()) for row in plain[max(0,start-16):start]))
            or (editor == 'dsh' and 'esc to interrupt' in tail[1:])
            or (editor == 'agy' and (
                any(AGY_WORKING.fullmatch(row.strip()) for row in above[-3:])
                or (not menu and any(row.startswith('esc to cancel') and
                    (AGY_MODE.match(row) or AGY_MODE_ONLY.fullmatch(row)) for row in tail[1:]))))
        )
        command_end = None
        if (cursor == start
                and (SLASH_NAME.fullmatch(draft) or editor == 'codex' and CODEX_SKILL_TOKEN.fullmatch(draft))):
            command_end = _row_width(line[:match.start(3)] + draft)
        return Frame(*base, draft, waiting, menu or selected_command is not None,
                     bool(hermes), boxed, bracketed, command,
                     slash_picker=editor is not None, selected_command=selected_command,
                     dsh_clipped=dsh_clipped, hermes_busy=hermes_busy, editor=editor,
                     running=running or compacting, compacting=compacting,
                     claude_notice_size=(size[0], _claude_notice_rows(size[1], start))
                     if size is not None and editor == 'claude' else None,
                     claude_bottom_visible=framed and editor == 'claude',
                     claude_viewport=size if editor == 'claude' else None,
                     claude_paste=claude_paste, slash_view=slash_view, scrolled=scrolled,
                     draft_continues=more_below or bool(tail and not (lower or footer)),
                     paste_chars=paste_chars, codex_queue_hint=codex_queue_hint, paste_lines=paste_lines,
                     dsh_paste_preview=dsh_paste['preview'] if dsh_paste else None,
                     command_menu=command_menu,
                     command_ends_at_cursor=column == command_end,
                     command_after_separator=command_end is not None and column == command_end + 1,
                     claude_colorless_queue_hint=claude_colorless_queue_hint)
    return replace(unavailable, slash_view=slash_view)


def bare_slash(text):
    value = text.strip()
    return value if value == '/' or SLASH_NAME.fullmatch(value) else None


def _bare_codex_skill(text):
    value = text.strip(' \t')
    return value if CODEX_SKILL_TOKEN.fullmatch(value) else None


def _sensitive_slash_prefix(command):
    return command is not None and any(value.startswith(command.casefold()) for value in SENSITIVE_SLASH_COMMANDS)


def accepted_after_enter(before, after, text):
    if after.identity != before.identity:
        return False
    if after.slash_view is None or after.slash_view == before.slash_view:
        return (after.empty and after.editor == before.editor
                and not (after.redrawing or after.scrolled or after.draft_continues))
    return after.slash_view == (before.editor, bare_slash(text))


class SubmissionConfirmation:
    """Wait for the same editor to stay empty after Enter or Tab."""

    def __init__(self, before, text):
        self.before = before
        self.text = text
        self.clear_since = None

    def accepted(self, after):
        if not accepted_after_enter(self.before, after, self.text):
            self.clear_since = None
            return False
        if after.slash_view is not None and after.slash_view != self.before.slash_view:
            return True
        now = time.monotonic()
        if self.clear_since is None:
            self.clear_since = now
        # Some TUIs briefly clear the composer during a redraw and then
        # repaint the same unsent draft.
        return now - self.clear_since >= SUBMISSION_CLEAR_GRACE


def completion_problem(observed, text, *, operator=False):
    command = bare_slash(text)
    menu = observed.command_menu if observed is not None else None
    if menu and menu.inserts_skill:
        command = _bare_codex_skill(text)
    if (command is None or observed is None or observed.waiting
            or not observed.allows_paste(text, operator=operator) or observed.draft != command):
        return None
    if menu and menu.candidates and menu.candidates.count(command) != 1:
        return 'completion-mismatch'
    if observed.selected_command is None:
        return 'completion-unverified'
    if command != observed.selected_command:
        return 'completion-mismatch'
    return None


def mismatched_command(observed, text, *, operator=False):
    return completion_problem(observed, text, operator=operator) == 'completion-mismatch'


def _navigation_menu(view):
    if (view is not None and (view.command_ends_at_cursor or view.editor == 'hermes' and view.command_after_separator)
            and not (view.waiting or view.running or view.scrolled or view.draft_continues or view.mcp_preparing)
            and view.command_menu and view.command_menu.screen and view.command_menu.selected_index is not None):
        return view.command_menu
    return None


def slash_navigation_key(view, text, *, operator=False, navigating=False):
    """Return one arrow toward a unique visible candidate in a verified menu."""
    menu = _navigation_menu(view)
    command = bare_slash(text)
    if (command is None or menu is None or not view.allows_paste(text, operator=operator)
            or menu.candidates.count(command) != 1):
        return None
    if command != view.draft and not (navigating and view.editor == 'hermes' and view.draft == view.selected_command):
        return None
    distance = menu.candidates.index(command) - menu.selected_index
    # Every verified move crosses one row toward the same target in the same
    # ordered list. The starting distance caps the total number of arrows.
    if 0 < abs(distance) <= SLASH_MAX_STEPS:
        return 'Down' if distance > 0 else 'Up'
    return None


def slash_navigation_matches(before, after, key=None):
    """Check the same screen and the exact selection change an arrow should make."""
    previous = _navigation_menu(before)
    current = _navigation_menu(after)
    return (previous is not None and current is not None
            and before.identity == after.identity and before.editor == after.editor
            and (before.draft == after.draft
                 or key is not None and after.editor == 'hermes' and after.draft == after.selected_command)
            and before.foreground_command == after.foreground_command
            and before.bracketed == after.bracketed
            and previous.screen == current.screen and previous.candidates == current.candidates
            and current.selected_index == previous.selected_index + {None: 0, 'Up': -1, 'Down': 1}[key])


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
    """Select or move within a picker; the submit key is decided separately."""
    if view is not None and view.command_menu and view.command_menu.inserts_skill:
        command = _bare_codex_skill(text)
        if (command is not None and command == view.draft == view.selected_command
                and (view.command_ends_at_cursor or view.command_after_separator)
                and completion_problem(view, text, operator=operator) is None
                and not (view.waiting or view.scrolled or view.draft_continues)
                and view.allows_paste(text, operator=operator)):
            return 'C-m'
        return None
    return (_agy_legacy_picker_key(view, text, operator=operator)
            or slash_navigation_key(view, text, operator=operator, navigating=navigating))


def picker_effect_matches(before, after, key=None):
    if before.editor == 'agy' and (key == 'Tab' or key is None and _agy_tab_completed(before)):
        return (after is not None and _agy_tab_completed(after)
                and before.identity == after.identity and before.draft == after.draft
                and before.foreground_command == after.foreground_command and before.bracketed == after.bracketed)
    if before.editor == 'codex':
        return (after is not None and before.identity == after.identity and after.editor == 'codex'
                and before.foreground_command == after.foreground_command and before.bracketed == after.bracketed
                and before.draft == after.draft and after.command_after_separator
                and not (after.selected or after.waiting or after.scrolled or after.draft_continues))
    return slash_navigation_matches(before, after, key)


def _picker_free_draft(observed, text, *, operator):
    return (observed is not None and observed.slash_picker and not observed.selected
            and not observed.waiting and not observed.scrolled and not observed.dsh_clipped
            and observed.allows_paste(text, operator=operator) and observed.draft == text
            and (SLASH_NAME.fullmatch(text) is not None or
                 observed.editor == 'codex' and CODEX_SKILL_TOKEN.fullmatch(text) is not None)
            and (observed.has_output_generation
                 or (text != '/mcp' and not _sensitive_slash_prefix(bare_slash(text)))))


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


class SlashMenuWait:
    """Give the picker time to appear after the editor echoes a slash command."""

    def __init__(self, text, *, operator=False):
        self.text = text
        self.operator = operator
        self.missing_since = None
        self.seen_picker = False

    def ready(self, observed, *, picker_completed=False):
        if observed is not None and observed.selected and (
                bare_slash(self.text) is not None or observed.editor == 'codex' and _bare_codex_skill(self.text)):
            self.seen_picker = True
        if self.seen_picker or not _picker_free_draft(observed, self.text, operator=self.operator):
            self.missing_since = None
        else:
            now = time.monotonic()
            if self.missing_since is None:
                self.missing_since = now
            if now - self.missing_since >= SLASH_MENU_WAIT:
                return True
        return ready(observed, self.text, operator=self.operator, picker_completed=picker_completed)


def visible_cells(text):
    return sum(2 if east_asian_width(char) in ('F', 'W') else 1 for char in text if not char.isspace())


def _dsh_preview_matches(preview, text):
    preview = ' '.join(preview.split()).removesuffix('…').removesuffix('...').rstrip()
    return bool(preview) and ' '.join(text.split()).startswith(preview)


def _matches_paste_summary(view, text):
    if view.draft_continues:
        return False
    if view.paste_chars is not None:
        if view.editor == 'dsh':
            return (view.paste_lines == text.count('\n') + 1
                    and view.paste_chars == len(text.encode('utf-16-le')) // 2
                    and (view.dsh_paste_preview is None or _dsh_preview_matches(view.dsh_paste_preview, text)))
        return view.paste_chars == len(text)
    if view.editor == 'agy' and view.draft:
        # Antigravity reports lines for a paste containing newlines and
        # Unicode code points for a long single-line paste.
        marker = COLLAPSED.fullmatch(' '.join(view.draft.split()))
        lines = text.count('\n') + (not text.endswith('\n'))
        return bool(marker and marker[1] and int(marker[1]) == lines)
    return False


def ready(observed, text, *, operator=False, picker_completed=False):
    if (observed is None or observed.draft is None or observed.waiting
            or not observed.allows_paste(text, operator=operator)
            or _agy_legacy_picker_key(observed, text, operator=operator) is not None):
        return False
    command = bare_slash(text)
    if observed.editor == 'codex' and (skill := _bare_codex_skill(text)):
        return (not observed.selected and observed.draft == skill and observed.command_after_separator
                and not (observed.scrolled or observed.draft_continues))
    if picker_completed and command is not None and command != '/' and _agy_tab_completed(observed):
        return command == observed.draft
    if command is not None or observed.selected:
        return (command is not None and command != '/' and command == observed.draft == observed.selected_command
                and not mismatched_command(observed, text, operator=operator))
    shown = ''.join(observed.draft.split())
    expected = ''.join(text.split())
    if observed.scrolled or observed.bottom_clipped:
        if observed.hermes or observed.editor == 'agy' or observed.bottom_clipped:
            return same_notice(observed, text, allow_clipped=True)
        # Only the end of a tall draft is visible, so it must end the text.
        return not observed.draft_continues and len(shown)>=16 and expected.endswith(shown)
    if shown == expected:
        return True
    if _matches_paste_summary(observed, text):
        return True
    if observed.dsh_clipped and (operator or text.startswith('ORRERY Mail notification: ')):
        # Fullwidth and wide characters occupy two cells of the visible suffix.
        return visible_cells(shown) >= 24 and expected.endswith(shown)
    # Claude represents a pasted multiline or long prompt as this native
    # capsule. The caller required an empty editor before sending the paste.
    if observed.editor != 'agy' and COLLAPSED.fullmatch(observed.draft):
        return True
    if observed.hermes:
        # A narrow pane can wrap anywhere in the native paste card's path.
        marker=HERMES_PASTE.fullmatch(shown)
        return bool(marker and int(marker[2])==text.count('\n')+1)
    if observed.dsh:
        marker=DSH_PASTE.fullmatch(' '.join(observed.draft.split()))
        if marker and marker['preview'] is not None:
            return (_dsh_preview_matches(marker['preview'], text)
                    and int(marker[1])==text.count('\n')+1
                    and int(marker[2])==len(text.encode('utf-16-le'))//2)
    return False


def try_lock(observed):
    import fcntl
    path=observed.socket.resolve(strict=True)
    socket=path.lstat()
    directory=path.parent.lstat()
    if (not stat.S_ISSOCK(socket.st_mode) or socket.st_uid!=os.getuid()
            or not stat.S_ISDIR(directory.st_mode) or directory.st_uid!=os.getuid()
            or directory.st_mode&0o077):
        raise OSError('unsafe tmux input lock location')
    key=hashlib.sha256(f'{socket.st_dev}:{socket.st_ino}:{observed.server}:{observed.pane}'.encode()).hexdigest()
    lock=path.parent/('.orrery-input-'+key)
    fd=os.open(lock,os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
    try:
        info=os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or
                info.st_nlink!=1 or info.st_mode&0o077):
            raise OSError('unsafe tmux input lock')
        try:
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            return None
        return fd
    except BaseException:
        os.close(fd)
        raise


def metadata_command(pane):
    return ['display-message','-p','-t',pane,METADATA]


def screen_command(pane):
    return ['capture-pane','-e','-p','-t',pane]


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
    confirms_picker = view.selected and key in ('C-m', 'Tab')
    if not view.has_output_generation:
        if key == 'BSpace':
            return None
        if key in ('Up', 'Down') or confirms_picker and key == 'Tab':
            # Antigravity can move and complete the picker without submitting.
            if repeat != 1 or _agy_legacy_picker_key(view, picker_text) != key:
                return None
        elif confirms_picker and not (repeat == 1 and (
                _stable_single_slash(picker_before, view, picker_text)
                or _stable_exit_selection(picker_before, view, picker_text))):
            # Older tmux can confirm one fully visible, stable slash option.
            return None
    args = ['send-keys', '-t', pane, *([key] * repeat)]
    if view.key_state is None:
        return args
    # Format-mode if-shell checks the captured state inside the tmux server.
    # Literal input can still check the other fields on older tmux versions.
    return ['if-shell', '-F', '-t', pane, f'#{{==:{KEY_STATE},{view.key_state}}}',
            ' '.join(args), f'display-message -p {KEY_REFUSED}']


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
           enter_handoff=None,message_read=None,before_submit_key=None,require_idle=False):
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
        variants = (_claude_notice_variants(text, resuming=resuming)
                    if before.editor == 'claude' and claim_handoff is not None else ())
        if resuming and NOTICE_HEAD.match(original):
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
                if not view or view.identity!=before.identity:return defer('unknown', 'pane_changed')
                if output_generation_lost(view):
                    return defer('unknown', 'completion_generation_unavailable')
                latest=view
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
                            submit_key_attempted=True
                            trace('submit', f'{key}:attempted')
                            result = command(*args)
                            if result.returncode:
                                trace('submit', f'{key}:failed')
                                return incomplete('enter_failed', capture_input())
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

