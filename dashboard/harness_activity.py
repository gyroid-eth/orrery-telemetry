"""Observe native activity from the current pane footer, without I/O.

Pinned formats: dsh-tui 0.16.1 ApprovalPanel/AskUserQuestionPanel/StatusLine;
Hermes d923a5eb cli_tui_mixin, Ink composer and bundled catalogs. These are display
observations, not authenticated events. Missing evidence stays unknown.
"""
import re

try:
    from .harness_context import hermes_ink_footer, parse_context
    from .question_screen import parse_question
except ImportError:  # executable dashboard/server.py
    from harness_context import hermes_ink_footer, parse_context
    from question_screen import parse_question

_ANSI = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)')
_EDGES = ' \t\xa0\u3000│┃╭╮╰╯┌┐└┘─━┏┓┗┛'
_DSH_APPROVAL = re.compile(r'(?:Awaiting approval · .+|⏳ 等待审批 · .+)')
_DSH_APPROVAL_DIVIDER = re.compile(r' {4}─{8,} ' + _DSH_APPROVAL.pattern + r' ─{8,}\s*')
_DSH_APPROVAL_OPTION = re.compile(r'(❯\s*)?([1-9]\d*)\. (\S.*)')
# With capture-pane -e -J, tmux can emit the previous row's reset before the indent.
_DSH_STYLE_PREFIX = r'^(?: *\x1b\[[0-9;]*m)*? *'
_DSH_FOREGROUND = re.compile(_DSH_STYLE_PREFIX + r'\x1b\[(3[0-7]|9[0-7]|38;5;\d+|38;2;\d+;\d+;\d+)m')
_DSH_FOCUSED_OPTION = re.compile(_DSH_STYLE_PREFIX + r'\x1b\[1m')
_DSH_APPROVAL_PROCEED = {'Allow this operation?', '要允许这次操作吗？'}
_DSH_ALLOW_ONCE = {'Yes, allow once', '允许（仅本次）'}
_DSH_DECLINE = {'No', '拒绝'}
_DSH_QUESTION = re.compile(r'(?:[▸▾]\s*)?📋 (?:Question \d+/\d+.*|提问 · 第 \d+/\d+ 题.*)')
_DSH_CONFIRM = re.compile(
    r'↑/↓(?:/Tab)? (?:select · Enter confirm · (?:on No, type a reason · )?Esc reject'
    r'|选择 · Enter 确认 · (?:选中拒绝后可输入理由 · )?Esc 拒绝)')
_DSH_ANSWER = re.compile(r'(?:Type answer|输入回答|↑/↓ (?:select|选择)) · .*Enter (?:submit|提交) · .*Esc (?:cancel|previous question|中断|上一题).*')
_DSH_FOLDED = re.compile(r'(?:⏸\s+)?(?:Waiting for your answer|正在等你回答) — .+ (?:to expand|展开)')
_DSH_OPERATION_START = re.compile(
    r'(?:↑/↓(?:/Tab)? (?:select|选择) ·|(?:Type answer|输入回答) ·'
    r'|(?:⏸\s+)?(?:Waiting for your answer|正在等你回答) —)')
_HERMES_APPROVAL = re.compile(r'⚠\ufe0f?\s+(?:Dangerous Command|危険なコマンド)')
_HERMES_QUESTION = re.compile(r'.+(?: needs your input| が入力を求めています)')
_COUNTDOWN = r'(?:\s+\(\d+s\))?'
_HERMES_CONFIRM = re.compile(
    r'(?:↑/↓ to select, Enter to confirm|↑/↓ で選択、Enter で確定)' + _COUNTDOWN)
_HERMES_ANSWER = re.compile(
    r'(?:type your answer and press Enter|↑/↓ to select, Enter to lock, Tab next question'
    r'|回答を入力して Enter を押してください|↑/↓ で選択、Enter で確定、Tab で次の質問)' + _COUNTDOWN)
_HERMES_BUSY = re.compile(r'☤(?:\s+❯)?(?:\s.*)?')
_HERMES_IDLE = re.compile(r'(?:[\w.-]+\s+)?❯(?:\s.*)?')
# Kaomoji, emoji, and ASCII styles show a glyph plus a verb. The Braille
# style can omit the verb, so its glyph alone is also a valid ticker.
_HERMES_INK_TICKER = re.compile(r'(?:[^A-Za-z0-9\s].* +\S.*(?:…|\.\.\.)|[⠁-⣿])')
_HERMES_INK_ELAPSED = re.compile(
    r'(?:([0-9]{1,4})h(?: +|$))?(?:([0-9]{1,2})m(?: +|$))?(?:([0-9]{1,2})s)?')
_HERMES_APPROVAL_PROMPT = re.compile(r'⚠\ufe0f?(?:\s+❯)?(?:\s.*)?')
_HERMES_QUESTION_PROMPT = re.compile(r'[?✎](?:\s+❯)?(?:\s.*)?')
_DSH_DURATION = r'(?:\d+h(?: \d+m)?(?: \d+s)?|\d+m(?: \d+s)?|\d+s)'
_DSH_TOKEN_NUMBER = r'\d+(?:\.\d+)?[kKmMbB]?'
_DSH_TOKEN_PART = (r'[↑↓]\s*(?:↑ ' + _DSH_TOKEN_NUMBER + r' · )?↓ '
                   + _DSH_TOKEN_NUMBER + r' tokens')
_DSH_CLASSIC_BUSY = re.compile(
    r'[·•●]\s+[^\n()]+…\s+\(' + _DSH_DURATION
    + r'(?: · ' + _DSH_TOKEN_PART + r')?'
    + r'(?: · (?:thinking|thought for \d+s))?\)')
_DSH_METRICS = re.compile(
    r'(?:\d+(?:\.\d+)?[kKmM]?/\d+(?:\.\d+)?[kKmM]? \d+(?:\.\d+)?%'
    r'|·(?:\s+·)*'
    r'|sys\s+\S+\s+pr\s+\S+\s+ast\s+\S+\s+th\s+\S+\s+tl\s+\S+\s+free\s+\S+)')
_DSH_CONTEXT_LABEL = (
    r'ctx\s+(?:\d+(?:\.\d+)?%\s+\(\d+(?:\.\d+)?[kKmM]?\s*/\s*\d+(?:\.\d+)?[kKmM]?\)'
    r'|\d+(?:\.\d+)?[kKmM]?/\d+(?:\.\d+)?[kKmM]?\s+\(\d+(?:\.\d+)?%\))'
)
# A footer line must be the whole status: bare ctx, a status line separated by
# '·', or a cache row. A sentence that merely contains "ctx ..." is prose.
_DSH_CONTEXT_STATUS = re.compile(
    rf'(?:{_DSH_CONTEXT_LABEL}|[^\n:]*?·[^\n:]*?{_DSH_CONTEXT_LABEL}'
    rf'|[^\n:]*?\bcache\b[^\n:]*?{_DSH_CONTEXT_LABEL})\s*$')


def _dsh_approval_top(lines, raw_lines):
    rows = [(line, raw) for line, raw in zip(lines, raw_lines) if line.strip()]
    for index, (title, raw_title) in enumerate(rows[1:], 1):
        divider_style = _DSH_FOREGROUND.match(raw_title)
        if not (_DSH_APPROVAL_DIVIDER.fullmatch(title)
                and divider_style
                and _DSH_CLASSIC_BUSY.fullmatch(rows[index - 1][0].strip())):
            continue
        body = rows[index + 1:]
        if not all(line.startswith('    ') and not _dsh_status_line(line.strip()) for line, _ in body):
            continue
        # ApprovalPanel renders warnings and the optional title at four
        # spaces, then command rows at six, in a distinct foreground style.
        start = next((i for i, (line, _) in enumerate(body) if not re.match(r' {4}\S', line)), len(body))
        command = body[start:start + 8]
        if len(command) != 8 or not all(line.startswith('      ') for line, _ in command):
            continue
        styles = [_DSH_FOREGROUND.match(raw) for _, raw in command]
        if all(style and style[1] != divider_style[1] for style in styles):
            return True
    return False


def _dsh_status_line(row):
    return (row in {'esc to interrupt', 'esc 中断'}
            or _DSH_METRICS.fullmatch(row) is not None
            or parse_context(row, 'dsh')['ctx_used'] is not None)


def _dsh_panel_footer(row):
    """A whole status-footer row, never a context-like substring in prose."""
    return (row in {'esc to interrupt', 'esc 中断'}
            or _DSH_METRICS.fullmatch(row) is not None
            or _DSH_CONTEXT_STATUS.fullmatch(row) is not None)


def _dsh_clipped_approval_panel(lines):
    """Recognize an approval panel whose lower rows are clipped.

    A short pane can end before the prompt, the numbered choices and the
    selection footer. The divider header in the current screen followed only
    by indented panel body (or a status footer) is enough evidence. Unindented
    output or a composer below the header means the panel is in the transcript.
    """
    rows = [(index, line.rstrip()) for index, line in enumerate(lines)
            if line.strip()]
    for position, (_, row) in enumerate(rows):
        if not _DSH_APPROVAL_DIVIDER.fullmatch(row):
            continue
        body = rows[position + 1:]
        if not body:
            continue
        body_rows = 0
        valid = True
        for _, candidate in body:
            if _dsh_panel_footer(candidate.strip()):
                continue
            # A four-space indented job result ("job stdout: build complete")
            # can look like body until the composer returns; that one-capture
            # false ask is accepted because the next capture shows the composer.
            # Panel body: command rows are six spaces, warnings, prefaces and
            # choices are four.
            if not candidate.startswith('    '):
                valid = False
                break
            body_rows += 1
        if valid and body_rows:
            return True
    return False


def _dsh_approval_menu(rows, raw_rows):
    for count in (2, 3, 4):
        if len(rows) <= count or rows[-count - 1] not in _DSH_APPROVAL_PROCEED:
            continue
        options = [_DSH_APPROVAL_OPTION.fullmatch(row) for row in rows[-count:]]
        if (all(options) and sum(bool(option[1]) for option in options) == 1
                and [int(option[2]) for option in options] == list(range(1, count + 1))):
            labels = {option[3] for option in options}
            # Ink highlights the selected row. A plain copy of the choice
            # labels and arrows is ambiguous when the title is offscreen.
            return bool(labels & _DSH_ALLOW_ONCE and labels & _DSH_DECLINE
                        and any(option[1] and _DSH_FOCUSED_OPTION.match(raw)
                                and _DSH_FOREGROUND.match(raw)
                                for option, raw in zip(options, raw_rows[-count:])))
    return False


def _dsh_extended_input(lines):
    """Observe the current composer plus bounded StatusLine hover metrics.

    Native Chat gates WorkingSpinner on channel.working. Only its adjacent
    classic form is recognized here; absent spinner is not evidence of idle.
    A recognized composer suppresses stale modal examples even when unknown.
    """
    rows = [line.strip() for line in lines if line.strip()]
    interrupts = ('esc to interrupt', 'esc 中断')
    shortcuts = ('? for shortcuts', '? 查看快捷键')
    for index in reversed(range(max(0, len(rows) - 10), len(rows) - 2)):
        top, prompt, bottom = rows[index:index + 3]
        if not (re.fullmatch(r'╭─{8,}╮', top)
                and bottom == '╰' + top[1:-1] + '╯'
                and re.fullmatch(r'⌸\s+❯.*\s+⛶', prompt)):
            continue
        tail = rows[index + 3:]
        if not 1 <= len(tail) <= 6:
            return False, None
        contexts = [parse_context(row, 'dsh')['ctx_used'] is not None for row in tail]
        if not any(contexts) or not all(
            context or _DSH_METRICS.fullmatch(row) or row in interrupts + shortcuts
            for row, context in zip(tail, contexts)
        ):
            return False, None
        if tail[-1] in interrupts:
            return True, 'work'
        if tail[-1] in shortcuts:
            return True, 'wait'
        if index and _DSH_CLASSIC_BUSY.fullmatch(rows[index - 1]):
            return True, 'work'
        return True, None
    return False, None


def _hermes_ink_activity(lines):
    footer = hermes_ink_footer(lines)
    if not footer:
        return None
    composer, status = footer
    phase = status['phase']
    if not composer['interrupt']:
        return ('wait', None, composer[0]) if phase == 'ready' else None
    ticker, separator, elapsed = phase.rpartition(' · ')
    if not _HERMES_INK_TICKER.fullmatch(ticker.rstrip() if separator else phase):
        return None
    duration = _HERMES_INK_ELAPSED.fullmatch(elapsed) if elapsed else None
    if duration:
        hours, minutes, seconds = duration.groups()
        return 'work', (int(hours or 0), int(minutes or 0), int(seconds or 0)), composer[0]
    return 'work', None, composer[0]


def _hermes_classic_prompt(lines):
    rows = [line.strip() for line in lines if line.strip()]
    rule = re.compile(r'─{8,}')
    if len(rows) >= 3 and rule.fullmatch(rows[-1]):
        # A draft of several rows keeps the state icon on its first row.
        top = next((i for i in range(len(rows) - 3, -1, -1) if rows[i] == rows[-1]), None)
        return None if top is None else rows[top + 1]
    # Below 64 columns Hermes draws no lower rule (_use_minimal_tui_chrome).
    if (len(rows) >= 3 and rows[-3].startswith('☤ ') and rule.fullmatch(rows[-2])
            and len(rows[-2]) < 64):
        return rows[-1]
    return None


def _hermes_prompt(lines):
    """Current composer used by the fresh launch readiness check."""
    ink = _hermes_ink_activity(lines)
    return ink[2] if ink else _hermes_classic_prompt(lines)


def _input_activity(lines, program):
    """Recognize complete current input chrome, never arbitrary transcript text.

    Hermes cli_tui_mixin:272–346,2143–2161: state icon replaces profile
    prompt; rules surround the input. dsh PromptInput:59,3810–3841 and
    StatusLine:370–376: same input box, extra interrupt hint only while busy.
    """
    rows = [line.strip() for line in lines if line.strip()]
    if program == 'hermes':
        prompt = _hermes_classic_prompt(lines)
        if prompt is not None and _HERMES_BUSY.fullmatch(prompt):
            return 'work'
        if prompt is not None and _HERMES_IDLE.fullmatch(prompt):
            return 'wait'
    interrupt = program == 'dsh' and rows and rows[-1] in ('esc to interrupt', 'esc 中断')
    if interrupt:
        rows = rows[:-1]
    if program == 'dsh':
        # A wrapped status row leaves only its separators on the next row. While
        # it works, dsh always ends with the interrupt hint, a hovered field or
        # the selection hint (StatusLine trailer), so separators mean neither.
        while rows and re.fullmatch(r'·(?:\s+·)*', rows[-1]):
            rows.pop()
    if program == 'dsh' and rows and parse_context(rows[-1], 'dsh')['ctx_used'] is not None:
        # Footer has a context status and optionally the compact occupancy bar.
        for bottom in range(len(rows) - 2, max(1, len(rows) - 4), -1):
            if not re.fullmatch(r'╰─{8,}╯', rows[bottom]):
                continue
            # A draft of several rows keeps the prompt on its first row.
            border = '╭' + rows[bottom][1:-1] + '╮'
            top = next((i for i in range(bottom - 2, -1, -1) if rows[i] == border), None)
            if top is not None and re.fullmatch(r'⌸\s+❯.*\s+⛶', rows[top + 1]):
                return 'work' if interrupt else 'wait'
    return None


def parse_activity(text, program):
    """Return work/question/ask/wait or None; absence never implies idle or death.

    dsh uses its title and operation footer, with separate evidence for
    clipped approval panels. Hermes pairs
    its current modal prompt with the operation footer, even if a long command
    pushes the title offscreen. The footer must be near the bottom.
    Native turns remain working while awaiting a modal. A visible ordinary
    composer contradicts a modal: dsh hides it; Hermes changes its prompt icon.
    """
    return observe_activity(text, program)[0]


def observe_activity(text, program):
    """Return activity and the displayed turn duration as (hours, minutes, seconds)."""
    if program not in ('dsh', 'hermes') or not isinstance(text, str):
        return None, None
    raw_lines = text.replace('\r', '').splitlines()[-45:]
    lines = [_ANSI.sub('', line) for line in raw_lines]
    if program == 'hermes' and (ink := _hermes_ink_activity(lines)):
        activity, elapsed, _ = ink
        return activity, elapsed
    return _classic_activity(text, program, raw_lines, lines), None


def _classic_activity(text, program, raw_lines, lines):
    if parse_question(text, program):
        return 'question'
    rows = [row.strip(_EDGES) for row in lines]
    raw_rows = [raw for row, raw in zip(rows, raw_lines) if row]
    rows = [row for row in rows if row]
    if not rows:
        return None
    current_input = _input_activity(lines, program)
    if current_input is not None:
        # Panel-like text above an ordinary current input is transcript output.
        return current_input
    if program == 'dsh':
        observed_input, activity = _dsh_extended_input(lines)
        if observed_input:
            return activity
    footer = rows[-6:]
    titles = rows[-36:]

    def operations(hint):
        # Text widgets can wrap their operation hints at word boundaries.
        for index in range(len(footer)):
            for end in range(index + 1, len(footer) + 1):
                if hint.fullmatch(' '.join(footer[index:end])):
                    yield index, end

    def modal(title, hint):
        # Require the title before the matching operation, not a later quoted
        # title after an old footer. Wide/long panels outside this window are unknown.
        return any(any(title.fullmatch(previous)
                   for previous in titles[:len(titles) - len(footer) + index])
                   for index, _ in operations(hint))

    if program == 'dsh':
        if _dsh_clipped_approval_panel(lines):
            return 'ask'
        if modal(_DSH_APPROVAL, _DSH_CONFIRM):
            return 'ask'
        for index, end in operations(_DSH_CONFIRM):
            menu_end = len(rows) - len(footer) + index
            if (all(_dsh_status_line(row) for row in footer[end:])
                    and _dsh_approval_menu(rows[:menu_end], raw_rows[:menu_end])):
                return 'ask'
        if _dsh_approval_top(lines, raw_lines):
            return 'ask'
        if modal(_DSH_QUESTION, _DSH_ANSWER) or modal(_DSH_QUESTION, _DSH_FOLDED):
            return 'question'
        if any(_DSH_APPROVAL.fullmatch(row) or _DSH_QUESTION.fullmatch(row) for row in titles):
            return None
        if any(_DSH_OPERATION_START.match(row) for row in footer):
            return None
        if rows[-1] in ('esc to interrupt', 'esc 中断'):
            return 'work'
    else:
        prompt = _hermes_classic_prompt(lines) or ''
        if _HERMES_APPROVAL_PROMPT.fullmatch(prompt) and next(operations(_HERMES_CONFIRM), None) is not None:
            return 'ask'
        if _HERMES_QUESTION_PROMPT.fullmatch(prompt) and next(operations(_HERMES_ANSWER), None) is not None:
            return 'question'
        if any(_HERMES_APPROVAL.fullmatch(row) or _HERMES_QUESTION.fullmatch(row) for row in titles):
            return None
    return None
