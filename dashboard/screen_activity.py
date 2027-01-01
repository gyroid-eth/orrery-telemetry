"""Whether an agent's terminal screen shows work, a wait or a question.

Pure functions: they read captured text and use no files, processes, locks or caches.
"""

from __future__ import annotations

import re

try:
    from dashboard.terminal_state import (
        _ASK_CODEX_RE, _ASK_Q_RE, _CTX_CODEX_LEFT_RE, _CTX_CODEX_USED_RE, _CTX_RE, _QUESTION_RE,
        _WORK_CLAUDE_TASK_RE, _WORK_CODEX_RE, _CODEX_DISPLAY_SHORTCUT_RE, _CODEX_WEEKLY_CONTINUATION_RE,
        CODEX_PROMPT_ROWS,
        _codex_empty_prompt, CODEX_STATUS_MODEL_RE as _CODEX_MODEL_FOOTER_RE, CodexFooter,
        codex_composer_footer, codex_composer_frame, codex_inline_weekly_valid, current_modal_activity,
        pane_fenced_rows as _pane_fenced_rows,
    )
except ModuleNotFoundError:  # direct `python dashboard/server.py`
    from terminal_state import (
        _ASK_CODEX_RE, _ASK_Q_RE, _CTX_CODEX_LEFT_RE, _CTX_CODEX_USED_RE, _CTX_RE, _QUESTION_RE,
        _WORK_CLAUDE_TASK_RE, _WORK_CODEX_RE, _CODEX_DISPLAY_SHORTCUT_RE, _CODEX_WEEKLY_CONTINUATION_RE,
        CODEX_PROMPT_ROWS,
        _codex_empty_prompt, CODEX_STATUS_MODEL_RE as _CODEX_MODEL_FOOTER_RE, CodexFooter,
        codex_composer_footer, codex_composer_frame, codex_inline_weekly_valid, current_modal_activity,
        pane_fenced_rows as _pane_fenced_rows,
    )

_CODEX_USAGE_WINDOW = r"(?:5h|daily|weekly|monthly|annual|(?:secondary )?usage)"
_CODEX_USAGE_PERCENT = r"(?:100|[1-9]?\d|<1)%"
# Codex falls back to a shorter notice when the composer has less space.
_CODEX_USAGE_WARNING_RE = re.compile(
    rf" *⚠ {_CODEX_USAGE_WINDOW}(?:"
    rf" limit: (?:only )?{_CODEX_USAGE_PERCENT} left"
    r"(?: · resets at (?:(?:[01]\d|2[0-3]):[0-5]\d|(?:[1-9]|1[0-2]):[0-5]\d [AP]M)"
    r"(?: on (?:[1-9]|[12]\d|3[01]) (?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec))?)?"
    r"(?: · /status)?"
    rf"| {_CODEX_USAGE_PERCENT} left)")
_NUMBERED_OPTION_RE = re.compile(r"\d+[.)](?:\s|$)")
_STATUSLINE_HINT_RE = re.compile(
    r"ctx:\s*\d+%\s*used|Context\s+\d+%\s*(?:left|used)"
    # Codex footer before any context is used: "gpt-5.6-terra medium · ~/dir"
    r"|" + _CODEX_MODEL_FOOTER_RE.pattern +
    # Claude's /model or /status line: "Model: Default (Opus 5 with 1M context)"
    r"|^\s*Model:\s",
    re.IGNORECASE)
# 狭いペインでは Claude の statusline が "ctx: 36% u…" で切れる。"used" まで
# 読めないので ctx_used には使わないが、入力欄の chrome であることは変わり
# ない。これを見落とすと composer 自体が確定せず、直上のスピナーが current
# block の末尾に来ないため work が wait に化ける。
_CLIPPED_CTX_STATUS_RE = re.compile(
    r"ctx:\s*\d+%\s*(?:u(?:s(?:e(?:d)?)?)?\s*)?[.…]{1,3}\s*$",
    re.IGNORECASE)
_AGY_MODEL_EFFORT = r"low|medium|high|xhigh|max"
_AGY_MODEL_ID = r"gemini[- ](?:\d+(?:\.\d+)?|[a-z][a-z0-9]{0,30})(?:[- ][a-z][a-z0-9]{0,30}){0,4}"
_AGY_QUEUE_HINT = "Press up to edit queued messages"
_AGY_MODEL_FOOTER = re.compile(
    rf"(?:(?:\? for shortcuts|esc to (?:cancel|interrupt)|{_AGY_QUEUE_HINT})\s{{2,}})?"
    r"(?:(?P<mode>auto|plan|accept[- ]edits)\s+·\s+)?"
    rf"(?P<model>{_AGY_MODEL_ID})(?: \((?P<label_effort>{_AGY_MODEL_EFFORT})\))?"
    rf"(?:\s+·\s+(?P<effort>{_AGY_MODEL_EFFORT}))?"
    r"(?:\s+·\s+[1-9]\d* task\(s\)(?:\s+·\s+/tasks)?)?", re.IGNORECASE)
_AGY_CONTROL_HINTS = {"? for shortcuts", "esc to cancel", "esc to interrupt"}
_AGY_MENU_CONTINUATION_RE = re.compile(
    r"(?:[2-9]|[1-9]\d+)[.)](?:\s.*)?|esc to cancel|enter to (?:select|confirm|submit)"
    r"|↑/↓ Navigate(?: · (?:tab Amend(?: · ctrl\+g edit/expand command)?"
    r"|enter Select(?: · tab Complete)?))?"
    r"|↑/↓ Navigate(?: · ← Back)?(?: · → Next)?(?: · space Toggle)?"
    r" · enter (?:Select|Submit(?: All)?|Write-in) · esc (?:Skip|Later)(?: · ctrl\+r .+)?",
    re.IGNORECASE)
_AGY_RULE = re.compile(r"[─━]{8,}")
_AGY_PROMPT = re.compile(r">(?:[ \t]+(.*))?")
# agy lists its timers under the input box and, after some seconds, a running command too.
_AGY_TASK = re.compile(r" *● \[(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d\] \S.* running")
# agy draws two spaces after the spinner glyph and names the current step: a
# fixed label, the running tool, or the model's thought title cut at the pane
# width. After the first second it appends the elapsed time. The cockpit bridge
# reads the same row with AGY_SPINNER.
_AGY_WORK = re.compile(
    r"[⠁-⣿]\s+\S.*(?:\.{3}|…)(?: (?:\d+h )?(?:\d+m )?\d+s)?")
# Rows agy shows under the spinner: a tip during a turn with pending artifacts,
# and a message that waits for the turn.
_AGY_UNDER_WORK = re.compile(r"└ Tip: \S.*|▸ \S.* \(alt\+m to send immediately\)")
_CLAUDE_WARNING_START = re.compile(r"( {2,})⚠️?[ \t]+(\S.*)")
_CLAUDE_CHILD_TASK = re.compile(
    r"  ◯ \S.* (?:\d+h )?(?:\d+m )?\d+s(?: · [↑↓] [\d.,]+[kKmM]? tokens)?")
_CLAUDE_WRAPPED_PROGRESS = re.compile(
    r"\((?:running [^()·]{1,80} · )?(?:(\d+)h )?(?:(\d+)m )?(\d+)s"
    r"(?: · (?:[↑↓] [\d.,]+[kKmM]? tokens|thinking|thought for \d+s))*\)")
_CLAUDE_UPDATE_NOTICE = re.compile(
    r" *✔ Update installed · (?:/restart to apply|Restart to update|Restart to u…)")
# Codex's timed interrupt hint, optionally followed by its exact
# background-terminal summary (same wording as provider_stalls).
_CODEX_INTERRUPT_END_RE = re.compile(
    r"esc to interrupt\)"
    r"(?: · Running hooks)?"
    r"(?: · (?:1 background terminal|(?:[2-9]|[1-9][0-9]+) background terminals)"
    r" running · /ps to view · /stop to close)?$")
# Codex alternates between • and ◦ in terminals without true color.
_CODEX_WORK_GLYPHS = "•▌●◦"
_CODEX_BACKGROUND_WAIT_LABEL = "Waiting for background terminal"
_CODEX_BACKGROUND_WAIT_PREFIX_RE = re.compile(
    rf"[{_CODEX_WORK_GLYPHS}]\s+{_CODEX_BACKGROUND_WAIT_LABEL}\b")
_CODEX_WORK_CLOCK = r"(?:(\d{1,16})h )?(?:([0-5]?\d)m )?([0-5]?\d)s"
_CODEX_NATIVE_WORK_RE = re.compile(
    rf"[{_CODEX_WORK_GLYPHS}] (?:Working|Thinking|Compacting context|{_CODEX_BACKGROUND_WAIT_LABEL}|"
    r"Starting MCP servers(?: \(\d+/\d+\): .+)?) "
    rf"\({_CODEX_WORK_CLOCK} • " + _CODEX_INTERRUPT_END_RE.pattern)
_CODEX_STEER_BLOCK_RE = re.compile(
    r"• Messages to be submitted (?:after next tool call "
    r"\(press [^()]{1,40} to interrupt and send immediately\)|at end of turn) ↳ .+")
_CODEX_BARE_WORK_RE = re.compile(rf"[{_CODEX_WORK_GLYPHS}] (?:Working|Thinking) \(\d+ ?s\)")
_CODEX_BARE_BACKGROUND_WAIT_RE = re.compile(
    rf"[{_CODEX_WORK_GLYPHS}] {_CODEX_BACKGROUND_WAIT_LABEL} \({_CODEX_WORK_CLOCK}\)")
_CODEX_TRUNCATED_WORK_RE = re.compile(
    rf"^[{_CODEX_WORK_GLYPHS}]\s+(?:Working|Thinking|{_CODEX_BACKGROUND_WAIT_LABEL})(?: \(([^\n]*))?…$")
_CODEX_ELAPSED_PREFIX_RE = re.compile(
    r"\s*(?:(\d+)\s*h\s*)?(?:(\d+)\s*m\s*)?(?:(\d+)\s*s\s*)?(\d*)\s*")
_LAST_T_RE = re.compile(
    r"\b(?:for|in)\s+(?:(\d+)\s*h\s*)?(?:(\d+)\s*m\s*)?(\d+)\s*s\b",
    re.IGNORECASE)


def _is_activity_glyph(ch: str) -> bool:
    """Claude Code のスピナー/アクティビティ先頭グリフか判定。

    Braille スピナー(U+2800–U+28FF)・ダ​ーバ​ッツの星(U+2700–U+27BF)・
    中黒(·)・ブレット(•)・アスタリスク演算子(∗) を広めにカバーする。
    """
    if not ch:
        return False
    o = ord(ch)
    return (
        0x2800 <= o <= 0x28FF  # Braille spinner frames
        or 0x2700 <= o <= 0x27BF  # ✳ ✶ ✻ ✽ など dingbats
        or ch in "·•∗*✢◐◓◑◒"
    )


def _dur(h: int, m: int, s: int) -> tuple[int, str]:
    """(h,m,s) → (総秒, 表示)。表示は最大2桁単位でコンパクトに。"""
    secs = h * 3600 + m * 60 + s
    if h:
        disp = f"{h}h{m:02d}m"
    elif m:
        disp = f"{m}m{s:02d}s"
    else:
        disp = f"{s}s"
    return secs, disp


def _codex_truncated_work(candidate: str) -> tuple[int | None, str | None] | None:
    """Read an ellipsized status prefix, only after current-block admission."""
    label = _CODEX_TRUNCATED_WORK_RE.fullmatch(candidate)
    if label is None:
        return None
    if label.group(1) is None:
        return None, None
    elapsed, separator, hint = label.group(1).partition('•')
    # Real elapsed labels are short. Bound regex work before optional units
    # can redistribute whitespace, and before converting any captured digits.
    if len(elapsed) > 64:
        return None
    timer = _CODEX_ELAPSED_PREFIX_RE.fullmatch(elapsed.strip())
    if timer is None:
        return None
    h, m, s, incomplete = timer.groups()
    if separator:
        if incomplete or not any(value is not None for value in (h, m, s)):
            return None
        hint = hint.lstrip()
        interrupt = 'esc to interrupt)'
        if not interrupt.startswith(hint):
            if not hint.startswith(interrupt):
                return None
            suffix = hint[len(interrupt):]
            if not ' · '.startswith(suffix):
                background = re.fullmatch(r' · ([1-9]\d*)(?: (.*))?', suffix)
                if background is None:
                    return None
                plural = '' if background.group(1) == '1' else 's'
                expected = f'background terminal{plural} running · /ps to view · /stop to close'
                if not expected.startswith(background.group(2) or ''):
                    return None
    if not any(value is not None for value in (h, m, s)):
        return None, None
    seconds, display = _dur(int(h or 0), int(m or 0), int(s or 0))
    if s is None:
        # A clipped digit has no known unit. Never invent the missing seconds.
        display = (f'{int(h)}h' if h is not None else '')
        if m is not None:
            display += f'{int(m):02d}m' if h is not None else f'{int(m)}m'
    return seconds, display


def _notice_rows(rows, fenced_rows, start, pattern, *, limit, marker="⚠", wrapped_only=False):
    """Identify complete native diagnostics with adjacent indented continuations."""
    matched = set()
    for index in range(start, len(rows)):
        joined = rows[index].rstrip()
        if index in fenced_rows or not joined.lstrip().startswith(marker):
            continue
        end = index if not wrapped_only and pattern.fullmatch(joined) else None
        for continuation in range(index + 1, min(index + limit, len(rows))):
            row = rows[continuation].rstrip()
            if continuation in fenced_rows or not row.startswith((" ", "\t")):
                break
            joined += " " + row.lstrip()
            if pattern.fullmatch(joined):
                end = continuation
        if end is not None:
            matched.update(range(index, end + 1))
    return matched


def _activity_boundary(value):
    """Visible prompts, replies and controls interrupt a decoration or draft."""
    return (value.startswith(("⏺", "❯", "›", "»", ">", "```", "~~~", "Hooks need review",
                              "Run this command?", "Allow calling this tool?", "Allow access to this URL?"))
            or value.lower().startswith(("esc to ", "enter to ", "↑/↓"))
            or _NUMBERED_OPTION_RE.match(value) or _ASK_Q_RE.match(value)
            or _QUESTION_RE.search(value) or _ASK_CODEX_RE.match(value))


def _claude_wrapped_progress(label):
    task, ellipsis, progress = label.partition("…")
    if ellipsis and _WORK_CLAUDE_TASK_RE.fullmatch(task + ellipsis):
        return _CLAUDE_WRAPPED_PROGRESS.fullmatch(progress.strip())
    return None


def _agy_runtime_activity(lines, fenced_rows):
    """Read an Antigravity status only at a complete current composer."""
    start = max(0, len(lines) - 20)
    rows = [(index, lines[index].rstrip())
            for index in range(start, len(lines)) if lines[index].strip()]
    if not rows:
        return None
    footer_index, footer = rows.pop()
    footer = footer.strip()
    # Messages wait only while a turn runs: stopping it puts them back into the draft.
    # A narrow pane shows the hint without the mode.
    queued = footer.casefold().startswith(_AGY_QUEUE_HINT.casefold())
    status = _AGY_MODEL_FOOTER.fullmatch(footer)
    if (not status or not status["mode"]) and footer.casefold() != _AGY_QUEUE_HINT.casefold():
        return None
    if rows and rows[-1][1].strip().casefold() in _AGY_CONTROL_HINTS:
        rows.pop()
    if not rows or not _AGY_RULE.fullmatch(rows[-1][1].strip()):
        return None
    _, lower_rule = rows.pop()
    tasks = _notice_rows(lines, fenced_rows, start, _AGY_TASK, limit=3, marker="●")
    if rows and rows[-1][0] in tasks:
        while rows and rows[-1][0] in tasks:
            rows.pop()
        if not rows or not _AGY_RULE.fullmatch(rows[-1][1].strip()):
            return None
        _, lower_rule = rows.pop()
    # Keep the border's column and start at the outermost eligible pair.
    for offset in range(1, len(rows)):
        upper_index, upper_rule = rows[offset - 1]
        prompt_index, row = rows[offset]
        if (upper_rule != lower_rule or prompt_index != upper_index + 1
                or upper_index in fenced_rows or prompt_index in fenced_rows):
            continue
        prompt = _AGY_PROMPT.fullmatch(row)
        if prompt is None:
            continue
        if _NUMBERED_OPTION_RE.match(prompt[1] or ""):
            # A past menu has a continuation before the next divider.
            if offset + 1 < len(rows):
                next_index, next_row = rows[offset + 1]
                next_row = next_row.strip()
                if next_index not in fenced_rows and (
                    _AGY_MENU_CONTINUATION_RE.fullmatch(next_row)
                    or (next_row.lower().startswith("esc to cancel  ")
                        and (approval_footer := _AGY_MODEL_FOOTER.fullmatch(next_row))
                        and approval_footer["mode"] and approval_footer["effort"])
                ):
                    continue
            return None
        break
    else:
        return None
    if any(index in fenced_rows for index in range(prompt_index, footer_index + 1)):
        return None
    for index, draft in rows[offset + 1:]:
        value = draft.strip()
        if quote := _AGY_PROMPT.fullmatch(value):
            value = quote[1] or ""
        if (_AGY_RULE.fullmatch(value) or index in tasks
                or _AGY_WORK.fullmatch(value) or _activity_boundary(value)):
            return None
    del rows[offset:]
    # A top border, a listed task, and agy's own rows can sit between the
    # spinner and prompt.
    for index, row in reversed(rows if queued else rows[-5:]):
        if index in fenced_rows:
            break
        if (_AGY_RULE.fullmatch(row.strip()) or index in tasks or _AGY_UNDER_WORK.fullmatch(row)
                or queued and row.startswith("▸ ")):
            continue
        if _AGY_WORK.fullmatch(row):
            return "work", row
        break
    return ("work" if queued else "wait"), ""


def _runtime_activity(text: str, *, unknown="wait") -> tuple[str | None, str]:
    """Read the current control block; historical controls never outrank it.

    An ordinary composer follows a live spinner too, so it is not by itself
    proof of waiting. Keep the adjacent work block, including wrapped Claude
    task labels, but not a spinner above a later reply or completed control.
    This is display observation only; compact admission uses terminal_state.
    """
    lines = text.splitlines()
    fenced_rows = _pane_fenced_rows(lines)
    if agy := _agy_runtime_activity(lines, fenced_rows):
        return agy

    def rule(line):
        # Newer Claude Code may label the input border with the session name
        # ("──── Name ─"); that label is still border, not reply content.
        return re.fullmatch(r"[─━]{8,}(?: +[^─━\s][^\n]*? +[─━]+)?", line.strip()) is not None

    def usage_footer(line):
        # Usage windows describe account limits, not context usage or model
        # telemetry. Recognize the whole footer only as composer chrome.
        percent = r"(?:100|[1-9]?\d)"
        return re.fullmatch(
            rf"\s*\[(?:Opus|Sonnet|Haiku)\s+\d+(?:\.\d+)?\]\s*\|\s*"
            rf"5h\s+{percent}%\s+left\s*\|\s*7d\s+{percent}%\s+left\s*",
            line, re.IGNORECASE) is not None

    def mode_footer(line):
        # Claude's built-in footer also identifies a composer when no custom
        # statusLine is configured. Only recognize the known mode labels.
        if line.strip() == "⏸ manual mode on · ? for shortcuts · ← for agents":
            return True
        return re.fullmatch(
            r"\s*⏵⏵\s+(?:auto mode|accept edits) on"
            r"(?:\s+\(shift\+tab to cycle\))?(?:\s+·\s+.*)?\s*",
            line) is not None

    def interrupt_control(line):
        # A narrow mode footer clips the hint ("esc to int…"). Only a whole
        # segment of a recognized mode footer is read, so prose mentioning the
        # hint does not count. "esc to" is the shortest prefix accepted.
        for segment in (part.strip() for part in line.split(" · ")):
            if segment == "esc to interrupt":
                return True
            body = segment.rstrip("…. ")
            if (segment.endswith(("…", "...")) and len(body) >= 6
                    and "esc to interrupt".startswith(body)):
                return True
        return False

    def clipped_status(line):
        return _CLIPPED_CTX_STATUS_RE.search(line) is not None

    def without_claude_task_list(rows):
        # Only a complete list at the end of the pane belongs to the mode
        # footer. Later output must still invalidate an old interrupt hint.
        main = next((i for i, row in enumerate(rows) if row.rstrip() == "  ⏺ main"), None)
        if main is None:
            return rows
        footer = next((row.rstrip() for row in reversed(rows[:main]) if row.strip()), "")
        tasks = [row.rstrip() for row in rows[main + 1:] if row.strip()]
        if (mode_footer(footer) and footer.endswith(" · ↓ to manage")
                and tasks and all(_CLAUDE_CHILD_TASK.fullmatch(row) for row in tasks)):
            return rows[:main]
        return rows

    def status_boundary(value):
        return (_activity_boundary(value) or value.startswith(("●", "•"))
                or (value and _is_activity_glyph(value[0])
                    and ("…" in value or _LAST_T_RE.search(value))))

    def chrome(line):
        row = line.strip()
        if row.startswith("⚠") or status_boundary(row):
            return False
        if _CODEX_MODEL_FOOTER_RE.match(row) and not codex_inline_weekly_valid(row):
            return False
        return (not row or rule(row) or bool(_STATUSLINE_HINT_RE.search(row))
                or clipped_status(row) or usage_footer(row) or mode_footer(row)
                or _CODEX_WEEKLY_CONTINUATION_RE.fullmatch(row) is not None
                or row.startswith(("? for shortcuts", "⏵", "←", "→")))

    def claude_footer(row):
        return usage_footer(row) or mode_footer(row) or any(
            _CTX_RE.fullmatch(field) or (field.startswith("ctx:") and clipped_status(field))
            for field in (part.strip() for part in row.split("|"))
        )

    def claude_warnings(start):
        # Accept a bounded block only between the lower rule and a real
        # footer. Every continuation belongs to an indented warning head.
        warning = set()
        indent = None
        for index in range(start, min(start + 9, len(lines))):
            row = lines[index]
            value = row.strip()
            if index in fenced_rows or status_boundary(value):
                break
            if not value:
                indent = None
                continue
            if head := _CLAUDE_WARNING_START.fullmatch(row.rstrip()):
                indent, value = head.groups()
                if status_boundary(value):
                    break
            elif value.startswith("⚠"):
                break
            elif claude_footer(row):
                return warning
            elif indent is None or not row.startswith(indent):
                break
            if (rule(value) or _is_activity_glyph(value[0])
                    or value.startswith(("●", "⏵", "⏸", "←", "→"))):
                break
            warning.add(index)
        return set()

    # Only a complete composer suffix can supersede old modal text. Numbered
    # choices use the same pointer, but are not an ordinary input prompt.
    def codex_activity_footer(index, prompt, warning=()):
        # Keep the paired frame as evidence of a real composer and pass its
        # width to the shared footer parser. Without it, a wrapped task label
        # immediately below the lower rule is rejected as an unseparated draft.
        frame_width, below = codex_composer_frame(lines, index, fenced_rows)
        rows = [row for i, row in enumerate(lines[below:], below) if i not in warning]
        # In a framed Codex composer the native shortcut footer alternates
        # between "? for shortcuts" and "esc to interrupt" during work.
        # Validate the whole footer using the shared parser, not a substring
        # in arbitrary output. This is display evidence, not compact readiness.
        interrupted = False
        end = next((i for i in range(len(rows) - 1, -1, -1) if rows[i].strip()), None)
        if frame_width and end is not None:
            # A draft replaces the agent shortcut. Narrow panes also shorten
            # the warning count. Normalize only the final framed control row.
            rows[end] = re.sub(r"^  tab to queue message · esc to interrupt(?= |$)",
                               "  ← for agents · esc to interrupt", rows[end])
            if rows[end].startswith("  ← for agents · esc to interrupt"):
                rows[end] = re.sub(r"(⚠ \d+) · f2 *$", r"\1 warnings · f2 to view", rows[end])
        if end is not None and rows[end].startswith("  ← for agents · esc to interrupt"):
            shortcut = rows[end].replace("esc to interrupt", "? for shortcuts", 1)
            interrupted = _CODEX_DISPLAY_SHORTCUT_RE.fullmatch(shortcut.strip()) is not None
            if interrupted:
                rows[end] = shortcut
        footer = codex_composer_footer(rows, prompt, frame_width=frame_width)
        if not footer and frame_width and end is not None and all(
                not row.strip() or row.startswith("  ") for row in rows):
            # The box itself is the evidence. The rows below it wrap at any
            # field and change with a draft, so they need not name a model.
            footer = CodexFooter(None, None, extended=True)
        return footer, bool(footer and interrupted)

    composer = None
    verified_codex = None
    codex_interrupt_footer = claude_interrupt_footer = False
    codex_warning_suffix = claude_warning_suffix = False
    for index in range(len(lines) - 1, max(-1, len(lines) - CODEX_PROMPT_ROWS - 1), -1):
        # Draft lines are indented, even when they quote a terminal prompt.
        prompt = re.fullmatch(r"[❯›»](?:\s+(.*))?", lines[index])
        if index in fenced_rows or prompt is None or _NUMBERED_OPTION_RE.match(prompt[1] or ""):
            continue
        suffix = lines[index + 1:]
        is_codex = lines[index].startswith(("›", "»"))
        if is_codex:
            verified_codex, codex_interrupt_footer = codex_activity_footer(index, prompt[1])
            if verified_codex is None:
                start = index + 1
                if not _codex_empty_prompt(prompt[1]):
                    # A draft's own warning-shaped lines are still draft.
                    # Only inspect rows beyond its original blank separator.
                    start = next((i + 1 for i in range(start, len(lines)) if not lines[i].strip()), len(lines))
                warning = _notice_rows(lines, fenced_rows, start, _CODEX_USAGE_WARNING_RE, limit=5)
                if warning:
                    verified_codex, codex_interrupt_footer = codex_activity_footer(index, prompt[1], warning)
                    codex_warning_suffix = verified_codex is not None
            if verified_codex:
                composer = index
                break
            # A model-shaped rejection cannot become an activity footer via
            # the looser context-only and control-only display rules below.
            if any(_CODEX_MODEL_FOOTER_RE.match(row) for row in suffix):
                continue
        after = index + 1
        boxed = not is_codex and index > 0 and index - 1 not in fenced_rows and rule(lines[index - 1])
        if boxed:
            # The other rows of a Claude draft are indented, up to the lower rule.
            end = next((i for i in range(after, len(lines)) if lines[i].strip() and not lines[i].startswith("  ")), after)
            if end < len(lines) and rule(lines[end]):
                after, suffix = end, lines[end:]
        if len(lines) - after > 15:
            continue
        if not any(_STATUSLINE_HINT_RE.search(row) or clipped_status(row)
                   or usage_footer(row) or mode_footer(row)
                   or row.strip().startswith("? for shortcuts") for row in suffix):
            continue
        warning = set()
        if boxed and suffix and rule(suffix[0]):
            warning = claude_warnings(after + 1)
            suffix = without_claude_task_list(suffix)
        if all(i in warning or chrome(row) for i, row in enumerate(suffix, after)):
            composer = index
            claude_warning_suffix = bool(warning)
            if not is_codex:
                footer = next((row.strip() for row in reversed(suffix) if row.strip()), "")
                claude_interrupt_footer = mode_footer(footer) and interrupt_control(footer)
            break
    extended_codex_footer = verified_codex is not None and verified_codex.extended
    codex_composer = (composer is not None and lines[composer].startswith(("›", "»"))
                      and (verified_codex is not None or any(
                          _CTX_CODEX_LEFT_RE.search(row) or _CTX_CODEX_USED_RE.search(row)
                          for row in lines[composer + 1:])))
    current = lines[:composer] if composer is not None else lines[:]
    while current and (not current[-1].strip() or (not extended_codex_footer and rule(current[-1]))):
        current.pop()
    if (codex_composer and composer > 0 and current
            and composer - 1 not in fenced_rows and rule(current[-1])):
        # The rule directly above a Codex prompt is the input box's top border,
        # so the work block is read from the rows above the box.
        current.pop()
        while current and not current[-1].strip():
            current.pop()
    claude_decorated = claude_warning_suffix
    if (composer is not None and composer > 0 and lines[composer].startswith("❯")
            and rule(lines[composer - 1]) and current
            and len(current) - 1 not in fenced_rows and _CLAUDE_UPDATE_NOTICE.fullmatch(current[-1])):
        claude_decorated = True
        current.pop()
        while current and not current[-1].strip():
            current.pop()

    # Only complete native queue chrome may expose the work block above it.
    queue_removed = False
    if (codex_composer and current and current[-1].rstrip() in (
            '    ⇧← edit last queued message', '    shift+← edit last queued message',
            '    ⇧← to answer', '    shift+← to answer')):
        start = len(current) - 2
        while start >= 0 and current[start].startswith('  '):
            start -= 1
        queued = current[start + 1:-1]

        def queue_item(row):
            return row.startswith('  ↳ ') and bool(row[4:].strip())

        edit_footer = current[-1].rstrip().endswith('edit last queued message')
        message_queue = (edit_footer and queued and queue_item(queued[0])
                         and all(queue_item(row) or (row.startswith('    ') and row.strip())
                                 for row in queued))
        # A deferred human question is also displayed in the native queue
        # while the current turn keeps running. Do not remove arbitrary prose.
        question_queue = (not edit_footer and len(queued) == 1
                          and re.fullmatch(r'  \? (?:1 question|[2-9][0-9]* questions|1[0-9]+ questions)',
                                           queued[0].rstrip()) is not None)
        if (start >= 0 and start not in fenced_rows
                and current[start].rstrip() == '• Queued follow-up inputs'
                and (message_queue or question_queue)):
            del current[start:]
            while current and not current[-1].strip():
                current.pop()
            queue_removed = True
    # Messages for the running turn wait in their own block above the queue.
    while codex_composer and current:
        start = next((i for i in range(len(current) - 1, -1, -1) if not current[i].startswith("  ")), -1)
        if start < 0 or start in fenced_rows or _CODEX_STEER_BLOCK_RE.fullmatch(
                " ".join(row.strip() for row in current[start:])) is None:
            break
        del current[start:]
        while current and not current[-1].strip():
            current.pop()
        queue_removed = True

    def timed_codex_work(row):
        # Preserve fixed native labels (including MCP initialization). A
        # generated label must be one complete status, not fragments of prose.
        if _CODEX_NATIVE_WORK_RE.fullmatch(row):
            return True
        match = re.fullmatch(
            rf"[{_CODEX_WORK_GLYPHS}] [^()\n·•]{{1,160}} (?P<control>\({_CODEX_WORK_CLOCK} • (?P<hint>esc to interrupt\).*))",
            row)
        if match is None:
            return False
        if _CODEX_INTERRUPT_END_RE.fullmatch(match["hint"]):
            return True
        # Clipped /ps hints require the verified current composer.
        return (verified_codex is not None
                and _codex_truncated_work(f"• Working {match['control']}") is not None)

    generic_scan_stop = max(-1, len(current) - 26)
    if codex_composer:
        # Background waits, extended footers, and wrapped warnings require a current native status block.
        scan_start = generic_scan_stop + 1
        wrapped_warning_rows = (_notice_rows(current, fenced_rows, scan_start, _CODEX_USAGE_WARNING_RE,
                                              limit=5, wrapped_only=True)
                                if verified_codex is not None else set())
        for index in range(len(current) - 1, scan_start - 1, -1):
            if index in fenced_rows:
                break
            row = current[index].rstrip()
            if not row or index in wrapped_warning_rows or _CODEX_USAGE_WARNING_RE.fullmatch(row):
                continue
            if extended_codex_footer and row.startswith("  └ Tip: "):
                continue
            if (codex_warning_suffix and row.startswith("  ") and index > scan_start
                    and index - 1 not in fenced_rows):
                glyph = current[index - 1].rstrip()
                if len(glyph) == 1 and glyph in _CODEX_WORK_GLYPHS:
                    row = f"{glyph} {row.lstrip()}"
            # A single detail row is part of the spinner directly above it.
            if row.startswith("  └ ") and index > scan_start and index - 1 not in fenced_rows:
                row = current[index - 1].rstrip()
            if verified_codex is not None and timed_codex_work(row):
                return "work", row
            if (extended_codex_footer or codex_warning_suffix or wrapped_warning_rows
                    or _CODEX_BACKGROUND_WAIT_PREFIX_RE.match(row)) and (
                _CODEX_NATIVE_WORK_RE.fullmatch(row)
                or _CODEX_BARE_WORK_RE.fullmatch(row)
                or _CODEX_BARE_BACKGROUND_WAIT_RE.fullmatch(row)
                or _codex_truncated_work(row) is not None
            ):
                return "work", row
            break
        if codex_interrupt_footer:
            return "work", ""
        if extended_codex_footer or codex_warning_suffix:
            return "wait", ""
        # The generic scan may only see work below the newest wrapped warning.
        generic_scan_stop = max(wrapped_warning_rows, default=generic_scan_stop)

    # The work marker must reach the end of this block, rather than merely
    # occur somewhere in the capture. A single exact interrupt hint remains a
    # supported minimal UI; prose mentioning that hint is not a control.
    def continuation(row):
        value = row.strip()
        if not value or (codex_composer and _CODEX_USAGE_WARNING_RE.fullmatch(row.rstrip())):
            return True
        return (row[:1].isspace()
                and value[0] not in _CODEX_WORK_GLYPHS
                and not value.startswith(("⏺", "❯", "›", "»", "```", "~~~", "Hooks need review"))
                and not (_ASK_Q_RE.match(value) or _QUESTION_RE.match(value) or _ASK_CODEX_RE.match(value))
                and not (_is_activity_glyph(value[0]) and _LAST_T_RE.search(value)))

    def claude_widget_tail(rows):
        rows = [row for row in rows if row.strip()]
        return (not rows or (len(rows) > 1 and rows[0].startswith("  ")
                            and rows[0].strip() == "Current tasks"
                            and all(row.startswith("    ") and not _activity_boundary(row.strip())
                                    for row in rows[1:])))

    # Retain the existing 25-line task-widget window. Only indented widget
    # continuations may follow a live work label; replies and later controls
    # end that block. The label itself still has at most two wrapped lines.
    for start in range(len(current) - 1, generic_scan_stop, -1):
        block = current[start:]
        # Background waits above a Codex composer were checked with the native block.
        if codex_composer and _CODEX_BACKGROUND_WAIT_PREFIX_RE.match(block[0]):
            continue
        if start in fenced_rows or not block[0].strip() or not all(continuation(row) for row in block[1:]):
            continue
        # Codex puts its work indicator at column zero. Indented copies may
        # appear in output immediately above a composer or queue.
        if block[0][0].isspace() and (
                queue_removed or (codex_composer and block[0].lstrip()[0] in _CODEX_WORK_GLYPHS)):
            continue
        for width in range(1, min(3, len(block)) + 1):
            label = block[:width]
            if any(not row.strip() for row in label):
                continue
            candidate = "\n".join(row.strip() for row in label)
            if claude_decorated:
                if not claude_widget_tail(block[width:]):
                    continue
                if any("…" in row for row in label[:-1]):
                    # A spinner can wrap its elapsed/token counters. Other
                    # prose following its completed label is a boundary.
                    joined = " ".join(row.strip() for row in label)
                    if not _claude_wrapped_progress(joined):
                        continue
                    candidate = joined
            if candidate == "esc to interrupt" and not claude_decorated:
                return "work", candidate
            codex_glyph = candidate[0] in _CODEX_WORK_GLYPHS
            if not (_is_activity_glyph(candidate[0]) or codex_glyph):
                continue
            # Codex uses the same timed interrupt UI for MCP initialization.
            # It may append the exact background-terminal summary after the
            # hint; nothing else may follow it.
            if codex_glyph and (width == 1 or queue_removed):
                if queue_removed:
                    # Match the entire wrapped status exposed by an admitted queue,
                    # not an exact-looking prefix followed by old output.
                    wrapped_detail = (1 < width == len(block) - 1
                                      and len(current) - 1 not in fenced_rows
                                      and block[-1].rstrip().startswith("  └ "))
                    if width != len(block) and not wrapped_detail:
                        continue
                    candidate = " ".join(row.strip() for row in label)
                if timed_codex_work(candidate):
                    return "work", candidate
                if codex_composer and (
                    _CODEX_BARE_WORK_RE.fullmatch(candidate)
                    or _codex_truncated_work(candidate) is not None
                ):
                    return "work", candidate
                if queue_removed:
                    continue
            if width > 1 and len(label[0].strip()) == 1:
                candidate = label[0].strip() + " " + " ".join(row.strip() for row in label[1:])
            match = _WORK_CODEX_RE.match(candidate) or _WORK_CLAUDE_TASK_RE.match(candidate)
            if match and "\n" not in candidate[match.end():].rstrip():
                return "work", "\n".join(label)
    if composer is not None:
        # Between spinner renders the interrupt control is the only evidence.
        # Prefer the main spinner above for timing, never a child task's clock.
        if claude_interrupt_footer:
            return "work", ""
        return "wait", ""

    return current_modal_activity(current) or unknown, ""
