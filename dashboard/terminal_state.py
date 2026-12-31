"""Pure terminal evidence shared by observation and explicit compact admission."""
import re
from itertools import islice
from typing import NamedTuple, Optional
import unicodedata

if __package__:
    from .question_screen import agy_status, parse_agy_question, parse_codex_question
else:
    from pathlib import Path
    from runpy import run_path

    # The watcher loads this module by path in both the checkout and bin/lib.
    questions = run_path(str(Path(__file__).resolve().with_name('question_screen.py')))
    agy_status = questions['agy_status']
    parse_agy_question = questions['parse_agy_question']
    parse_codex_question = questions['parse_codex_question']

_CTX_RE = re.compile(r"ctx:\s*(\d+)%\s*used")
_CTX_CODEX_LEFT_RE = re.compile(r"Context\s+(\d+)%\s*left", re.IGNORECASE)
_CTX_CODEX_USED_RE = re.compile(r"Context\s+(\d+)%\s*used", re.IGNORECASE)
# Native Codex 0.163.0 displays a model/effort row, optionally followed by cwd.
# Match complete rows; an unfamiliar effort or continuation is not evidence.
_CODEX_MODEL_FOOTER_RE = re.compile(
    r"gpt-\S+\s+(?:default|low|medium|high|xhigh|max|ultra|persistent)(?:\s+·\s+\S[^\n]*)?",
    re.IGNORECASE)
_CODEX_WARNING_FOOTER_RE = re.compile(r"⚠\s+\d+\s+warnings?\s+·\s+f2 to view")
_CODEX_SHORTCUT_FOOTER_RE = re.compile(
    r"\? for shortcuts(?:\s+⚠\s+\d+\s+warnings?\s+·\s+f2 to view)?")
_CODEX_CARD_MODEL = r"gpt-[a-z0-9]+(?:[._-][a-z0-9]+)*"
_CODEX_CARD_EFFORT = r"default|none|minimal|low|medium|high|xhigh|max|ultra|persistent"
_CODEX_CARD_MODEL_RE = re.compile(
    rf"(?P<model>{_CODEX_CARD_MODEL}(?: [a-z0-9][a-z0-9_-]*)?)"
    rf"\s+(?P<effort>{_CODEX_CARD_EFFORT})(?P<fast> fast)?"
    r"(?:\s+[·•]\s+\S[^\n]*)?", re.IGNORECASE)
_CODEX_CARD_MODEL_ONLY_RE = re.compile(
    rf"(?P<model>{_CODEX_CARD_MODEL})(?:\s+[·•]\s+Context\s+\d+%\s+(?:left|used))?",
    re.IGNORECASE)
CODEX_STATUS_MODEL_RE = re.compile(
    rf"^\s*(?P<model>{_CODEX_CARD_MODEL}(?: [a-z0-9][a-z0-9_-]*)?)"
    rf"\s+(?P<effort>{_CODEX_CARD_EFFORT})(?P<fast> fast)?\s+[·•]",
    re.IGNORECASE)
CODEX_PROMPT_ROWS = 45
_CODEX_WEEKLY = r"weekly[ \t]+(?:100|[1-9]?[0-9])%[ \t]+left"
_CODEX_WEEKLY_FIELD_RE = re.compile(_CODEX_WEEKLY)
_CODEX_INLINE_WEEKLY_RE = re.compile(r"·\s*(weekly\b[^·]*)")
_CODEX_WRAPPED_WEEKLY_RE = re.compile(rf"(?:(?:~?[/\\]|[A-Za-z]:[/\\])[^·]+ · )?{_CODEX_WEEKLY}")
# A narrow pane can wrap inside the workspace field, so the row that finishes
# the path also carries the weekly limit ("20261210/portrait · weekly 9% left").
_CODEX_WRAPPED_PATH_WEEKLY_RE = re.compile(rf"[^\s·][^·]* · {_CODEX_WEEKLY}")
_CODEX_WEEKLY_CONTINUATION_RE = re.compile(rf"·\s*{_CODEX_WEEKLY}")
_CODEX_CONTEXT_FIELD = r"Context (?:100|[1-9]?\d)% (?:left|used)"
_CODEX_CWD_FIELD = r"(?:~|(?:~?[/\\]|[A-Za-z]:[/\\])[^·]*)"
_CODEX_COMPLETE_FIELDS_RE = re.compile(
    rf" (?:{_CODEX_CONTEXT_FIELD}|(?:{_CODEX_CONTEXT_FIELD} · )?{_CODEX_CWD_FIELD}"
    rf"(?: · (?:{_CODEX_WEEKLY}|(?!weekly\b)\S.*))?)")
_CODEX_TASK_FIELDS_RE = re.compile(
    rf" (?:{_CODEX_CONTEXT_FIELD} · )?{_CODEX_CWD_FIELD} ·(?: (?!weekly\b)\S.*)?")
_CODEX_WEEKLY_FRAGMENT_RE = re.compile(r"\bweekly(?:[ \t]+\d+%|$)")
# When words intervene after "weekly", only a quota-shaped ending without a
# task-label colon counts as a fragment.
_CODEX_WRAPPED_WEEKLY_FRAGMENT_RE = re.compile(
    r"weekly\b(?:[ \t]*(?:[+-]?[0-9.]+)?%|[ \t]+[+-]?[0-9.]+[ \t]+left\b"
    r"|[ \t]+left$|[^:]*%[ \t]+left$|$)")
_CODEX_STARTUP_ROW = "  Waiting for startup  · esc cancel"
_CODEX_WARNING_COUNT = r"⚠ \d+ warnings? · f2 to view"
# Codex 0.179 shows the persistent state before the warning count: with the turn
# clock during work, where newer builds leave the ∞ column blank.
_CODEX_PERSISTENT_STATE = (
    r"(?:(?:∞ )?Persistent \((?:\d+h )?(?:[0-5]?\dm )?[0-5]?\ds\)|∞ Persistent|∞ Sleeping)"
    rf"(?: · (?:{_CODEX_WARNING_COUNT}|⚠ \d+ · f2))?")
_CODEX_DISPLAY_SHORTCUT_RE = re.compile(
    r"(?:(?:← for agents(?: · \? for shortcuts)?|\? for shortcuts)"
    rf"(?: +(?:{_CODEX_PERSISTENT_STATE}|{_CODEX_WARNING_COUNT}))?|{_CODEX_WARNING_COUNT})")
_NUMBERED_OPTION_RE = re.compile(r"\d+[.)](?:\s|$)")
_PANE_CODE_FENCE_RE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")
_WORK_RE = re.compile(
    r"esc to interrupt"
    r"|·\s*[↑↓]?\s*[\d.]+k?\s*tokens"
    r"|\(\s*\d+m\s+\d+s\s*·"
)
_WORK_CLAUDE_TASK_RE = re.compile(
    r"(?m)"
    r"^[ \t\xa0]*[✢✳✶✻✽✺·][ \t\xa0]+"
    # A completion timestamp can precede a separate tip with an ellipsis.
    r"(?![^\n]*\bfor[ \t\xa0]+(?:\d+h[ \t\xa0]*)?(?:\d+m[ \t\xa0]*)?\d+s"
    r"(?:[ \t\xa0]+·[ \t\xa0]+done\b[^\n]*)?[ \t\xa0]*$)"
    r"\S(?:[^\n]*\S[^\n]*\n){0,2}[^\n]*…"
    r"|^[ \t\xa0]*[✢✳✶✻✽✺][ \t\xa0]*$")
_WORK_CODEX_RE = re.compile(
    r"(?m)^\s*[•▌●]\s*(?:Working|Thinking)\b[^\n]*\(\s*\d+\s*s\b")
_ASK_Q_RE = re.compile(r"Do you want to .+\?|Would you like to proceed")
_ASK_OPT_RE = re.compile(r"(?m)^\s*[❯>›]?\s*1\.\s")
_ASK_YN_RE = re.compile(r"\?\s*[\[(]y/n[\])]", re.IGNORECASE)
_CODEX_APPROVAL_TITLE = "Would you like to run the following command?"
_CODEX_APPROVAL_FOOTER = "Press enter to confirm or esc to cancel"
_ASK_CODEX_RE = re.compile(_CODEX_APPROVAL_FOOTER.replace(" ", r"\s+"), re.IGNORECASE)
_CODEX_APPROVAL_TITLE_RE = re.compile(
    r"(?m)^" + re.escape(_CODEX_APPROVAL_TITLE).replace(r"\ ", r"[ \n]") + "$")
_CODEX_LEGACY_MENU_RE = re.compile(
    r"Would you like to run (?:the following|this) command\?\n(?:› )?(?:1\. )?Yes\n(?:› )?(?:2\. )?No")
_CODEX_OTHER_APPROVAL_RE = re.compile(
    (r"^(?:Would you like to (?:make the following edits|grant these permissions|send input to .+(?:\n.+)?)\?"
     r"|Do you want to approve network access to .+(?:\n.+)?\?|.+(?:\n.+)? needs your approval\.)$")
    .replace(" ", r"[ \n]"), re.MULTILINE)
_QUESTION_RE = re.compile(r"Enter to select.{0,80}Esc to cancel")
_CLAUDE_APPROVAL_SCROLL_RE = re.compile(r"[↑↓] [1-9]\d* more lines?")
_CLAUDE_CHROME_CHOICE_RE = re.compile(
    r"(?:^| )(?P<no>❯ )?(?:1\. )?No, keep browser tools off "
    r"(?P<yes>❯ )?(?:2\. )?Yes, use my browser "
    r"Enter to confirm · Esc to keep browser tools off$"
)
_AGY_COMMAND_APPROVAL_CONTROLS = "↑/↓ Navigate · tab Amend · ctrl+g edit/expand command"
AGY_MCP_APPROVAL_CONTROLS = "↑/↓ Navigate · tab Amend"
AGY_FILE_APPROVAL_CONTROLS = "↑/↓ Navigate"
AGY_URL_APPROVAL_TITLE = "Allow access to this URL?"
AGY_FILE_APPROVAL_TITLE = "Allow access to this file?"
# A narrow pane clips the trailing effort, e.g. "accept-edits · Gemini 4 Neon (Medium".
_AGY_MCP_STATUS_KEY = re.compile(
    r"(?:auto|plan|accept-edits)·[^·]+·(?:low|medium|high|xhigh|max)")
_AGY_MCP_STATUS_CLIPPED = re.compile(r"(?:auto|plan|accept-edits) · \S.*")
_AGY_COMMAND_STATUS_CLIPPED = re.compile(
    r"(?:esc to cancel(?: {2,}\S.*)?|(?:auto|plan|accept-edits) · \S.*)")
_AGY_APPROVAL_OPTION_BREAK_RE = re.compile(r"\n(?=>? ?[1-9]\d*\. )")
_AGY_COMMAND_ALWAYS_RE = re.compile(
    r"[1-9]\d*\. Yes, and always allow(?: in this conversation)? "
    r"for commands that start with '.+'(?: \(Persist to settings\.json\))?"
)

_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_STALL_WORK = re.compile(r"(?im)^\s*[•▌●]\s*(?:Working|Thinking)\b[^\n]*\([^\n]*(?:\d+\s*s|esc to interrupt)")

def normalize(text):
    return _ANSI.sub('', text).replace('\r','').replace('\xa0',' ')


def pane_fenced_rows(lines):
    fenced_rows = set()
    fence = ""
    opening = 0
    explicit_opening = False
    for index, line in enumerate(lines):
        marker = _PANE_CODE_FENCE_RE.fullmatch(line)
        if not marker or (marker[1][0] == "`" and "`" in marker[2]):
            continue
        delimiter, info = marker[1], marker[2].strip()
        if fence and delimiter.startswith(fence) and not info:
            fenced_rows.update(range(opening, index + 1))
            fence = ""
        elif not fence or (info and not explicit_opening):
            opening, fence, explicit_opening = index, delimiter, bool(info)
    # In a clipped pane an untagged delimiter may close an unseen opener.
    if fence and explicit_opening:
        fenced_rows.update(range(opening, len(lines)))
    return fenced_rows

_COMPACT_DURATION = re.compile(r'(?:[0-9]{1,4}h(?: [0-9]{1,3}m)?(?: [0-9]{1,2}s)?|[0-9]{1,3}m(?: [0-9]{1,2}s)?|[0-9]{1,2}s)')
_CLAUDE_COMPACT = re.compile(r'[✢✳✶✻✽·]\s+Compacting conversation… \(([^()]+)\)')
_CODEX_COMPACT = re.compile(r'[•▌●]\s+Compacting context\s*\(([0-9hms ]+)\s*[•·]\s*esc to interrupt\)')
_DSH_COMPACT = re.compile(
    r'\S{1,10}\s+(?:Summarizing earlier turns…|正在压缩会话…) · '
    r'(?:(?:reading context…|读取上下文…|↓ [\d.]+[kmb]? tokens) · )?'
    r'([^·]+?)(?: · (?:Esc cancels|Esc 取消))?')
_DSH_COMPACT_BUSY = re.compile(r'\S{1,10}\s+.+…\s*\((?:compacting|压缩中) · ([\dhms ]+)(?: · [^()]*)?\)')
_DSH_COMPACT_TOTAL = re.compile(r'\S{1,10}\s+.+(?:total |总)([\dhms ]+).* · (?:compacting|压缩中)')
_HERMES_COMPACT = re.compile(r'─\s+.+?\s+compacting…\s*·\s*([^│]+?)\s*│\s*\S.*')
_HERMES_COMPRESS = re.compile(
    r'─\s+(?:⠋ compressing \d+ messages \(~[\d,]+ tok\)|'
    r'🗜️ Compacting context — (?:still )?summarizing earlier conversation).*\s│\s+\S.*')
_COMPACT_RULE = re.compile(r'[─━═]{8,}(?: +[^─━═\s].*? +[─━═]+)?')


def _claude_compaction(lines):
    for input_at in range(len(lines) - 1, 0, -1):
        if re.match(r'\s*❯(?:\s|$)', lines[input_at]) and _COMPACT_RULE.fullmatch(lines[input_at - 1].strip()):
            break
    else:
        return None
    lower = next((i for i in range(input_at + 1, len(lines))
                  if _COMPACT_RULE.fullmatch(lines[i].strip())), None)
    if lower is None or not re.search(r'(?:^|·)\s*esc to interrupt\s*(?:·|$)', ' '.join(lines[lower + 1:]).strip()):
        return None
    block = [row for row in lines[:input_at - 1]
             if row.strip() and not re.fullmatch(r'\s+● \S+ · /effort', row)]
    for i in range(len(block) - 1, -1, -1):
        if re.match(r'\s+⎿\s+Tip:', block[i]) and all(re.match(r' {4,}\S', row) for row in block[i+1:]):
            block = block[:i]
            break
    return _CLAUDE_COMPACT.fullmatch(block[-1]) if block else None


def _codex_compaction(lines):
    for i in range(len(lines) - 1, -1, -1):
        if re.match(r'\s*›(?:\s|$)', lines[i]):
            break
    else:
        return None
    if not any(pattern.match(row.strip()) for row in lines[i+1:] for pattern in (
        _CODEX_MODEL_FOOTER_RE, _CODEX_SHORTCUT_FOOTER_RE, _CTX_CODEX_LEFT_RE, _CTX_CODEX_USED_RE,
    )):
        return None
    block = [row.strip() for row in lines[max(0, i - 5):i] if row.strip()]
    if block and block[-1] == 'Making room to continue.':
        block.pop()
    for width in range(1, min(3, len(block)) + 1):
        match = _CODEX_COMPACT.fullmatch(' '.join(block[-width:]))
        if match:
            return match
    return None


def _dsh_compaction(rows):
    for i in range(len(rows) - 3, max(0, len(rows) - 10), -1):
        if (re.fullmatch(r'╭─{8,}.*╮', rows[i])
                and re.match(r'(?:⌸\s+)?❯(?:\s|$)', rows[i+1])
                and re.fullmatch(r'╰─{8,}╯', rows[i+2])):
            status = rows[i-1]
            return (_DSH_COMPACT.fullmatch(status) or _DSH_COMPACT_BUSY.fullmatch(status)
                    or _DSH_COMPACT_TOTAL.fullmatch(status))
    return None


_AGY_COMPACT = re.compile(
    r'^[\u2801-\u28ff]\s+Compacting conversation…\s+\(((?:\d{1,4}h\s*)?(?:\d{1,3}m\s*)?\d{1,2}s)\s*·\s*esc to cancel\)$'
)
_AGY_COMPACT_DONE = re.compile(r'^[─━]+\s*Conversation compacted\s*[─━]+$')
_AGY_COMPACT_PROGRAMS = frozenset({'agy', 'antigravity', 'antigravity-cli', 'antigravity-agent'})


def _agy_compaction(lines):
    end = len(lines)
    while end and not lines[end - 1].strip():
        end -= 1
    for raw in reversed(lines[max(0, end - 12):end]):
        row = raw.strip()
        if (_AGY_COMPACT_DONE.fullmatch(row)
                or row.startswith(('Compaction cancelled.', 'Compaction failed'))):
            return None
        match = _AGY_COMPACT.fullmatch(row)
        if match:
            return match
    return None


def reader_compaction(text, programs):
    """Current compact widget, matching the cockpit's reader_activity.js.

    Only recognized current composer chrome counts. Return the harness and
    the observed duration (empty for an untimed Hermes /compress notice).
    """
    if len(text) > 65536:
        return None
    lines = [row.rstrip() for row in normalize(text).rstrip().split('\n')[-40:]]
    for program in programs:
        if program == 'claude':
            match = _claude_compaction(lines)
        elif program == 'codex':
            match = _codex_compaction(lines)
        elif program == 'dsh':
            match = _dsh_compaction([row.strip() for row in lines if row.strip()])
        elif program in _AGY_COMPACT_PROGRAMS:
            match = _agy_compaction(lines)
        elif program == 'hermes':
            rows = [row.strip() for row in lines if row.strip()]
            for i in range(len(rows) - 1, -1, -1):
                if re.match(r'(?:\S+\s+)?❯(?:\s|$)', rows[i]):
                    break
            else:
                continue
            for status in (*rows[max(0, i-1):i], *rows[i+1:i+2]):
                match = _HERMES_COMPACT.fullmatch(status)
                if match and _COMPACT_DURATION.fullmatch(match[1]):
                    return program, match[1]
                if _HERMES_COMPRESS.fullmatch(status):
                    return program, ''
            continue
        else:
            continue
        if match:
            elapsed = ' '.join(match[1].split())
            if program in {'dsh', *_AGY_COMPACT_PROGRAMS}:
                elapsed = re.sub(r'([hm])(?=[0-9])', r'\1 ', elapsed)
            if _COMPACT_DURATION.fullmatch(elapsed):
                return program, elapsed
    return None


def context_used(text):
    for pattern, left in ((_CTX_RE,False),(_CTX_CODEX_LEFT_RE,True),(_CTX_CODEX_USED_RE,False)):
        match=pattern.search(text)
        if match:
            value=int(match.group(1))
            return (100-value if left else value) if 0<=value<=100 else None
    return None

def claude_question_footer(rows):
    """Return the fixed native footer of a Claude question modal, allowing a 2-row wrap."""
    # Claude 2.1.35x can end in a named rule. Only return fixed controls,
    # never the title, write-in text, editor name or agent name.
    end = len(rows)
    if end and re.fullmatch(r"─{8,}(?: .+ ─+)?", rows[-1]):
        end -= 1
    if end and rows[end - 1].endswith("esc to cancel"):
        footer = rows[end - 1]
        start = next((i for i in range(end - 2, 0, -1)
                      if rows[i].startswith("Ask ") and re.fullmatch(r"─{8,}", rows[i - 1])), end)
        menu = rows[start:end - 1]
        focus = [r for r in menu if r.startswith("❯ ")]
        if (len(focus) == 1 and re.fullmatch(r"❯ +(?:[1-9]\. .+|Next|Submit)", focus[0])
                and any(re.fullmatch(r"(?:❯ )?2\. .+", r) for r in menu)
                and end - 1 not in pane_fenced_rows(rows)):
            if re.fullmatch(r"(?:↑/↓ to navigate · )?(?:←/→ to switch · )?"
                            r"(?:enter to select|space to toggle|enter to confirm) · esc to cancel", footer):
                return footer
            if footer.startswith("enter to confirm · ctrl+g to edit in "):
                return "enter to confirm · esc to cancel"
    for start in range(len(rows) - 1, -1, -1):
        for end in range(start + 1, min(len(rows), start + 2) + 1):
            footer = " ".join(rows[start:end])
            if (_QUESTION_RE.fullmatch(footer)
                    and all(re.fullmatch(r"[❯>›]?\s*\d+\.\s+.+", option)
                            for option in rows[end:])):
                return footer
    return None


def claude_chrome_question(current):
    """Recognize the current one-time Chrome choice, including wrapped rows."""
    tail = " ".join(" ".join(current[-16:]).split())
    match = _CLAUDE_CHROME_CHOICE_RE.search(tail)
    return bool(match and bool(match["no"]) != bool(match["yes"]))


def _agy_choice_key(text):
    """Compare product choices after removing every wrap, including mid-word ones."""
    return "".join(text.split())


def _agy_status_current(status, *, command=False):
    """Recognize a complete or narrow-pane-clipped Antigravity status footer."""
    if not status:
        return False
    row = agy_status(status[-1])
    if row != status[-1]:
        # With the count, "esc to cancel" stands under every menu, with or without the mode and model.
        status = [*status[:-1], row.removeprefix("esc to cancel").lstrip()]
        if status == [""]:
            return True
    key = _agy_choice_key("".join(status))
    if command and key.startswith("esctocancel"):
        key = key[len("esctocancel"):]
    if key and _AGY_MCP_STATUS_KEY.fullmatch(key):
        return True
    if len(status) == 1:
        if _AGY_MCP_STATUS_CLIPPED.fullmatch(status[0]):
            return True
        if command and _AGY_COMMAND_STATUS_CLIPPED.fullmatch(status[0]):
            return True
    return False


def _agy_controls_index(rows, controls, *, clipped=False, command=False):
    """Return where a current, possibly wrapped or clipped, controls footer starts.

    Only status rows may follow it, so an old menu with newer output below is
    not treated as the current screen. ``clipped`` accepts a pane that cuts the
    controls line instead of wrapping it.
    """
    control_key = _agy_choice_key(controls).casefold()
    for start in range(max(0, len(rows) - 8), len(rows)):
        for end in range(start + 1, min(len(rows), start + 3) + 1):
            joined = _agy_choice_key("".join(rows[start:end])).casefold()
            if (joined != control_key
                    and not (clipped and len(joined) >= 20 and control_key.startswith(joined))):
                continue
            if _agy_status_current(rows[end:], command=command):
                return start
    return None


def agy_url_approval(rows):
    """Match Antigravity's current browser consent menu, including wrapped choices."""
    controls = _agy_controls_index(rows, AGY_MCP_APPROVAL_CONTROLS)
    if controls is None:
        return False
    menu = rows[:controls]
    index = next((i for i in range(len(menu) - 1, 1, -1)
                  if menu[i] == AGY_URL_APPROVAL_TITLE), None)
    if index is None:
        return False
    border = index - 1
    while border >= 0 and not re.fullmatch(r"─{8,}", menu[border]):
        border -= 1
    if border < 1 or menu[border - 1] != "Browser action":
        return False
    host = _agy_choice_key("".join(menu[border + 1:index]))
    if not re.fullmatch(r"[^\s']+", host):
        return False
    options = _AGY_APPROVAL_OPTION_BREAK_RE.split("\n".join(menu[index + 1:]))
    choices = [_agy_choice_key(option.removeprefix("> ")) for option in options]
    expected = [
        "1. Yes, allow access",
        f"2. Yes, and always allow access to '{host}' in this conversation",
        f"3. Yes, and always allow access to '{host}' (Persist to settings.json)",
        "4. No, deny access",
        f"5. No, and always deny access to '{host}' in this conversation",
        f"6. No, and always deny access to '{host}' (Persist to settings.json)",
    ]
    return (sum(option.startswith("> ") for option in options) == 1
            and choices == [_agy_choice_key(choice) for choice in expected])


def agy_mcp_approval(rows):
    """Match Antigravity's current MCP consent menu, including wrapped choices."""
    controls = _agy_controls_index(rows, AGY_MCP_APPROVAL_CONTROLS)
    if controls is None:
        return False
    menu = rows[:controls]
    index = next((i for i in range(len(menu) - 1, 0, -1)
                  if menu[i] == "Allow calling this tool?"), None)
    if index is None:
        return False
    border = index - 1
    while border >= 0 and not re.fullmatch(r"─{8,}", menu[border]):
        border -= 1
    if border < 0:
        return False
    tool = _agy_choice_key("".join(menu[border + 1:index]))
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", tool):
        return False
    options = _AGY_APPROVAL_OPTION_BREAK_RE.split("\n".join(menu[index + 1:]))
    choices = [_agy_choice_key(option.removeprefix("> ")) for option in options]
    expected = [
        "1. Yes, allow tool call",
        f"2. Yes, and always allow tool '{tool}' in this conversation",
        f"3. Yes, and always allow tool '{tool}' (Persist to settings.json)",
        "4. No, deny tool call",
        f"5. No, and always deny tool '{tool}' in this conversation",
        f"6. No, and always deny tool '{tool}' (Persist to settings.json)",
    ]
    return (sum(option.startswith("> ") for option in options) == 1
            and choices == [_agy_choice_key(choice) for choice in expected])


def agy_file_approval(rows):
    """Match Antigravity's current file access consent menu, including wraps."""
    controls = _agy_controls_index(rows, AGY_FILE_APPROVAL_CONTROLS)
    if controls is None:
        controls = _agy_controls_index(rows, AGY_MCP_APPROVAL_CONTROLS)
    if controls is None:
        return False
    menu = rows[:controls]
    index = next((i for i in range(len(menu) - 1, 1, -1)
                  if menu[i] == AGY_FILE_APPROVAL_TITLE), None)
    if index is None:
        return False
    border = index - 1
    while border >= 0 and not re.fullmatch(r"─{8,}", menu[border]):
        border -= 1
    if border < 1 or menu[border - 1] != "File access":
        return False
    if not any(row.strip() for row in menu[border + 1:index]):
        return False
    options = _AGY_APPROVAL_OPTION_BREAK_RE.split("\n".join(menu[index + 1:]))
    choices = [_agy_choice_key(option.removeprefix("> ")) for option in options]
    if sum(option.startswith("> ") for option in options) != 1 or len(choices) < 2:
        return False
    return (choices[0] == _agy_choice_key("1. Yes, allow access")
            and choices[-1] == _agy_choice_key(f"{len(choices)}. No, deny access")
            and all(re.fullmatch(rf"{num}\.(?:Yes|No),.+", choice)
                    for num, choice in enumerate(choices[1:-1], 2)))


def agy_command_approval(rows):
    """Match Antigravity's current command consent menu, including clipped footers."""
    controls = _agy_controls_index(
        rows, _AGY_COMMAND_APPROVAL_CONTROLS, clipped=True, command=True)
    if controls is None:
        return False
    menu = rows[:controls]
    index = next((i for i in range(len(menu) - 1, -1, -1)
                  if menu[i] == "Run this command?"), None)
    if index is None:
        return False
    options = _AGY_APPROVAL_OPTION_BREAK_RE.split("\n".join(menu[index + 1:]))
    # The persistent allowances wrap at narrower terminal widths.
    choices = [" ".join(option.removeprefix(">").split()) for option in options]
    return (len(choices) >= 2 and choices[0] == "1. Yes, run command"
            and re.fullmatch(r"[1-9]\d*\. No, cancel", choices[-1])
            and any(option.startswith("> ") for option in options)
            and all(_AGY_COMMAND_ALWAYS_RE.fullmatch(choice) for choice in choices[1:-1]))


def current_modal_activity(current):
    """Classify a modal that ends the current screen, excluding any composer."""
    screen = '\n'.join(current[-96:])
    if parse_codex_question(screen) or parse_agy_question(screen):
        return 'question'
    if claude_chrome_question(current):
        return 'ask'
    # Claude wraps the permission modal before tmux captures it. Its heading
    # can be above the 16-line window, while the menu must end the capture.
    permission = " ".join(" ".join(current[-32:]).split()).replace("❯ ", "")
    # The menu lists only the permissions still missing, so after one is
    # granted it shrinks to that setting and "Try again".
    if ("Computer use needs macOS permissions " in permission
            and " Open System Settings → " in permission
            and permission.casefold().endswith(" try again enter to confirm · esc to cancel")):
        return "ask"

    # These footer controls must still be current. Looking at the last control
    # rather than reversing work/ask priority also preserves new work after an
    # answered modal that remains in the scrollback.
    rows = [row.strip() for row in current[-40:] if row.strip()]
    if (agy_url_approval(rows) or agy_mcp_approval(rows)
            or agy_command_approval(rows) or agy_file_approval(rows)):
        return "ask"
    if approval_menu(current):
        return "ask"
    # A long Ask panel may have its title above the usual 16-row footer.
    question_rows = rows
    rows = [row.strip() for row in current[-16:] if row.strip()]
    if not rows:
        return None
    # Codex hook trust has its own footer, not the normal command-approval one.
    # Require the complete current menu transcribed from the reviewed screen;
    # the title or a prose explanation of hook trust is not an approval UI.
    hook = rows[-7:]
    if (len(hook) == 7 and hook[0] == "Hooks need review"
            and re.fullmatch(r"[1-9]\d* hooks? (?:is|are) new or changed\.", hook[1])
            and hook[2] == "Hooks can run outside the sandbox after you trust them."
            and [re.sub(r"^[›❯>]\s*", "", row) for row in hook[3:6]] == [
                "1. Review hooks", "2. Trust all and continue",
                "3. Continue without trusting (hooks won't run)"]
            and any(re.match(r"[›❯>]\s*[123]\.", row) for row in hook[3:6])
            and hook[6] == "enter confirm · esc skip"):
        return "ask"
    if claude_question_footer(question_rows if any(r.startswith("Ask ") for r in question_rows) else rows):
        return "question"
    # A bare footer keeps its old meaning for the display, unless it closes a
    # command approval whose menu is incomplete (approval_menu said no above).
    if _ASK_YN_RE.search(rows[-1]) or (
            _ASK_CODEX_RE.fullmatch(rows[-1]) and "Yes, proceed (y)" not in "\n".join(rows[:-1])):
        return "ask"
    for index, row in enumerate(rows[:-1]):
        options = rows[index + 1:]
        if (_ASK_Q_RE.match(row) and any(_ASK_OPT_RE.match(option) for option in options)
                and all(re.fullmatch(r"[❯>›]?\s*\d+\.\s+.+", option) for option in options)):
            return "ask"
    return None


_APPROVAL_OPTION_RE = re.compile(r" {0,4}([❯›] )?([1-9])\. (\S.*)")
_CLAUDE_APPROVAL_HINTS = {"esc to cancel", "tab to amend", "ctrl+x r to report unwanted prompt"}


def _approval_options(rows, cursor):
    """Consume consecutive choices at the end of the screen, including wraps."""
    options = []
    while rows:
        row = rows.pop()
        if option := _APPROVAL_OPTION_RE.fullmatch(row):
            options.append(option)
            if option[2] == "1":
                break
        elif rows and row.startswith("     "):
            rows[-1] += " " + row.strip()
        else:
            return []
    if (len(options) >= 2 and [int(option[2]) for option in options] == list(range(len(options), 0, -1))
            and [option[1] for option in options if option[1]] == [cursor]):
        return [option[3] for option in reversed(options)]
    return []


def approval_menu(current):
    """Return the harness and any fixed lines safe to quote in a notification."""
    tail = (row.rstrip() for row in reversed(current) if row.strip())
    footer = next(tail, "").strip()
    if re.fullmatch(r"enter (?:to )?(?:confirm|continue) · esc (?:to )?(?:cancel|exit|close)", footer.casefold()):
        rows = [row.strip() for row in current[-40:] if row.strip()]
        options = rows[-3:-1]
        if (len(rows) >= 4 and sum(row.startswith("❯ ") for row in options) == 1
                and len(current) - 1 not in pane_fenced_rows(current)):
            labels = {re.sub(r"^(?:❯ )?(?:[12]\. )?", "", row) for row in options}
            if labels == {"No, exit", "Yes, I accept"} and any(
                    "WARNING: Claude Code running in Bypass Permissions mode" in row for row in rows[:-3]):
                return "claude", ("Bypass Permissions mode",)
    if footer.endswith("esc to cancel") and any("ctrl+g to edit in " in row for row in current[-32:]):
        panel = " ".join(" ".join(current[-32:]).split()).rpartition("Would you like to proceed? ")[2]
        if (panel.count("❯ ") == 1 and len(current) - 1 not in pane_fenced_rows(current)
                and re.fullmatch(r"(?:❯ )?[1-9]\. Yes, .+? (?:❯ )?[1-9]\. Yes, manually approve edits "
                                 r"(?:❯ )?[1-9]\. Tell Claude what to change shift\+tab to approve with this feedback "
                                 r"ctrl\+g to edit in .+ · esc to cancel", panel)):
            return "claude", ("Would you like to proceed?",)
    if _CODEX_APPROVAL_FOOTER.endswith(" " + footer):
        footer = f"{next(tail, '').strip()} {footer}"
    hints = [part.casefold() for part in footer.split(" · ")] if "esc to cancel" in footer.casefold() else []
    claude = "esc to cancel" in hints and len(hints) == len(set(hints)) and _CLAUDE_APPROVAL_HINTS.issuperset(hints)
    if not (claude or _ASK_CODEX_RE.fullmatch(footer)) or len(current) - 1 in pane_fenced_rows(current):
        return None
    rows = list(islice(tail, 95))[::-1]
    if not claude and (not rows or _CODEX_LEGACY_MENU_RE.fullmatch("\n".join(map(str.strip, rows[-3:])))):
        return "codex", ()
    if claude and rows and _CLAUDE_APPROVAL_SCROLL_RE.fullmatch(rows[-1].strip()):
        rows.pop()
    if not (choices := _approval_options(rows, "❯ " if claude else "› ")):
        return None
    if claude:
        if (choices[0] == "Yes" and choices[-1].partition(",")[0] == "No"
                and any(_ASK_Q_RE.match(" ".join(row.strip() for row in rows[-height:]))
                        for height in range(1, min(4, len(rows)) + 1))):
            return "claude", (footer,)
        return None
    headings = "\n".join(map(str.strip, rows))
    if not _CODEX_APPROVAL_TITLE_RE.search(headings):
        return ("codex", ()) if _CODEX_OTHER_APPROVAL_RE.search(headings) else None
    if (choices[0] == "Yes, proceed (y)"
            and choices[-1] == "No, and tell Codex what to do differently (esc)"
            and all(choice.startswith(("Yes, and don't ask again for ", "Yes, and allow these permissions ",
                                       "No, continue without running it")) for choice in choices[1:-1])):
        return "codex", (_CODEX_APPROVAL_TITLE, _CODEX_APPROVAL_FOOTER)
    return None


def activity(text):
    if parse_codex_question(text) or parse_agy_question(text):
        return 'question'
    # Compact admission refuses even incomplete recent controls. Keep that
    # conservative evidence separate from asserting a current displayed modal.
    if _WORK_RE.search(text) or _WORK_CODEX_RE.search(text) or _WORK_CLAUDE_TASK_RE.search('\n'.join(text.splitlines()[-25:])):
        return 'work'
    lines = text.splitlines()
    if modal := current_modal_activity(lines):
        return modal
    if _QUESTION_RE.search('\n'.join(lines[-12:])):
        return 'question'
    tail = '\n'.join(lines[-16:])
    if _ASK_CODEX_RE.search(tail) or (_ASK_Q_RE.search(tail) and _ASK_OPT_RE.search(tail)) or _ASK_YN_RE.search(tail):
        return 'ask'
    return 'wait'


def prompt_suffix(text,provider):
    glyph={'claude':'❯','codex':'›'}.get(provider)
    if glyph is None:return None
    rows=[line.strip()[1:].strip() for line in normalize(text).splitlines() if line.strip().startswith(glyph)]
    return rows[-1] if rows else None

def codex_footer_ready(rows):
    # Validate the entire nonblank tail, not independently skippable lines:
    # at most one model row, then at most one controls/context row.
    # Sparse legacy captures may omit either row. Repeated or reversed rows
    # can be multiline input resembling metadata and must remain ambiguous.
    tail=[line.strip() for line in rows if line.strip()]
    if tail and _CODEX_MODEL_FOOTER_RE.fullmatch(tail[0]):tail=tail[1:]
    if not tail:return True
    if len(tail)!=1:return False
    value=tail[0]
    return bool(_CODEX_SHORTCUT_FOOTER_RE.fullmatch(value)
                or _CODEX_WARNING_FOOTER_RE.fullmatch(value)
                or _CTX_RE.fullmatch(value) or _CTX_CODEX_LEFT_RE.fullmatch(value)
                or _CTX_CODEX_USED_RE.fullmatch(value))


class CodexFooter(NamedTuple):
    model: Optional[str]
    effort: Optional[str]
    extended: bool = False


def _codex_status(match, *, extended=False):
    footer = CodexFooter(match["model"], match["effort"].lower(), extended)
    return footer, "fast" if match["fast"] else "standard"


def codex_inline_weekly_valid(row):
    return all(_CODEX_WEEKLY_FIELD_RE.fullmatch(field.rstrip()) for field in _CODEX_INLINE_WEEKLY_RE.findall(row))


def _codex_task_continuation(row):
    value = row[2:]
    return (row.startswith("  ") and value and value[0].isalnum()
            and not _NUMBERED_OPTION_RE.match(value)
            and "·" not in value
            and not value.lower().startswith(("waiting for startup", "would you like to ", "hooks need review"))
            and not _CODEX_WEEKLY_FRAGMENT_RE.search(value.rstrip())
            and not (_ASK_Q_RE.match(value) or _QUESTION_RE.search(value) or _ASK_CODEX_RE.match(value)))


def _terminal_columns(row):
    return sum(2 if unicodedata.east_asian_width(char) in {"F", "W"} else 1
               for char in row if unicodedata.category(char) not in {"Cf", "Me", "Mn"})


def _plausible_task_wrap(rows, control_width):
    # Footer rows share a width. The next word must overflow the previous row.
    widths = [_terminal_columns(row.rstrip()) for row in rows]
    minimum_width = max(control_width, *widths)
    return all(width + 1 + _terminal_columns(row.split()[0]) > minimum_width
               for width, row in zip(widths[:-1], rows[1:]))


def _codex_wrapped_path_weekly(rows, first, control_width=0):
    """Read a path that wraps mid-field and finishes with the weekly limit.

    Only the two-row shape is accepted: the first row ends inside a path-shaped
    workspace and the next row closes it before the complete weekly field. The
    join must still satisfy the complete-field grammar and the same width
    plausibility as a wrapped task label.
    """
    if len(rows) != 2:
        return False
    continuation = rows[1].strip()
    if not _CODEX_WRAPPED_PATH_WEEKLY_RE.fullmatch(continuation):
        return False
    whole = first[1:] + " " + " ".join(row.strip() for row in rows[1:])
    if _CODEX_COMPLETE_FIELDS_RE.fullmatch(whole) is None:
        return False
    return _plausible_task_wrap(rows, control_width)


def _codex_wrapped_weekly(rows, first, control_width=0):
    # Keep the model row's separator and limit the join to the weekly field.
    # An arbitrary line before it must not become part of a workspace path.
    continued = " ".join(row.strip() for row in rows[1:])
    if continued.startswith("·"):
        return ((not first or _CODEX_COMPLETE_FIELDS_RE.fullmatch(first[1:]) is not None)
                and not _CODEX_INLINE_WEEKLY_RE.search(first)
                and _CODEX_WEEKLY_CONTINUATION_RE.fullmatch(continued) is not None)

    head, separator, partial = f" {first}".rpartition(" ·")
    fields = head[2:].rstrip()
    if (not separator or _CODEX_INLINE_WEEKLY_RE.search(head)
            or (fields and not _CODEX_COMPLETE_FIELDS_RE.fullmatch(fields))):
        return False
    if not partial.strip() and len(rows) <= 3:
        # Existing captures can also start the continuation with the cwd.
        return _CODEX_WRAPPED_WEEKLY_RE.fullmatch(continued) is not None
    if _CODEX_WEEKLY_FIELD_RE.fullmatch(f"{partial} {continued}".strip()):
        return True
    # The workspace itself can wrap before the weekly field starts.
    return _codex_wrapped_path_weekly(rows, first, control_width)


def _extended_codex_footer(rows, model, separated, startup, task_boundary, control_width):
    first = rows[0][model.end() - 1:].rstrip() if model else ""
    if (2 <= len(rows) <= 5 and (separated or not startup)
            and all(row.startswith("  ") for row in rows[1:])
            and _codex_wrapped_weekly(rows, first, control_width)):
        return True
    if not model or not codex_inline_weekly_valid(rows[0]):
        return False
    fields = first[1:]
    if len(rows) == 1:
        return separated and startup and _CODEX_COMPLETE_FIELDS_RE.fullmatch(fields) is not None
    return (separated and task_boundary and 2 <= len(rows) <= 3
            and _CODEX_TASK_FIELDS_RE.fullmatch(fields) is not None
            and not (fields.endswith(" ·") and _CODEX_WRAPPED_WEEKLY_FRAGMENT_RE.match(
                " ".join(row.strip() for row in rows[1:])))
            and all(_codex_task_continuation(row) for row in rows[1:])
            and _plausible_task_wrap(rows, control_width))


def _codex_empty_prompt(prompt):
    placeholder = "Ask Codex to do anything"
    return (prompt in (None, "", placeholder)
            or prompt.endswith("…") and placeholder.startswith(prompt[:-1]))


def _legacy_codex_status_fields(fields):
    if _CODEX_COMPLETE_FIELDS_RE.fullmatch(fields):
        return True
    if not fields.endswith("…"):
        return False
    clipped = fields[:-1].strip()
    if "Context".startswith(clipped):
        return True
    match = re.fullmatch(r"Context (?:100|[1-9]?\d)(?:% *(?P<word>[a-z]*))?", clipped)
    return bool(match and any(word.startswith(match["word"] or "") for word in ("left", "used")))


def codex_composer_footer(suffix, prompt, *, frame_width=0):
    """Validate the native footer after a current Codex prompt."""
    status = _codex_composer_status(suffix, prompt, frame_width=frame_width)
    return status[0] if status else None


def _codex_composer_status(suffix, prompt, *, frame_width=0):
    end = len(suffix)
    while end and not suffix[end - 1].strip():
        end -= 1
    if not end:
        return None
    framed = bool(frame_width)
    draft = not framed and not _codex_empty_prompt(prompt)
    if draft:
        start = next((i + 1 for i in range(end - 1, -1, -1) if not suffix[i].strip()), 0)
        if any(row.strip() and not row.startswith("  ") for row in suffix[:start]):
            return None
    else:
        start = next(i for i in range(end) if suffix[i].strip())
    rows = suffix[start:end]
    if not draft and len(rows) == 1 and not rows[0][0].isspace():
        # Older and clipped captures can omit the inset. Native status fields
        # can still identify the composer without proving model identity.
        model = CODEX_STATUS_MODEL_RE.match(rows[0])
        if (model and codex_inline_weekly_valid(rows[0])
                and _legacy_codex_status_fields(rows[0][model.end():].rstrip())):
            return CodexFooter(None, None), None
    if not re.match(r"  \S", rows[0]) or any(not row.strip() for row in rows):
        return None
    startup = shortcut = False
    control_width = frame_width
    while len(rows) > 1:
        control = rows[-1].rstrip()
        if control == _CODEX_STARTUP_ROW and not startup:
            startup = True
        elif _CODEX_DISPLAY_SHORTCUT_RE.fullmatch(control.strip()) and not shortcut:
            shortcut = True
        else:
            break
        control_width = max(control_width, _terminal_columns(control))
        rows.pop()
    model = CODEX_STATUS_MODEL_RE.match(rows[0])
    card_model = model or _CODEX_CARD_MODEL_RE.fullmatch(rows[0].strip())
    if (card_model and (start or not draft)
            and _extended_codex_footer(rows, model, framed or bool(start), startup,
                                       framed or startup or shortcut, control_width)):
        return _codex_status(card_model, extended=True)

    if startup or not codex_inline_weekly_valid(rows[0]) or len(rows) > (1 if shortcut or draft else 2):
        return None
    if len(rows) == 2:
        control = rows[1].strip()
        if not codex_footer_ready([control]) or _CODEX_MODEL_FOOTER_RE.fullmatch(control):
            return None
    if draft and not shortcut:
        # A model-shaped row inside a draft is text until a separate footer
        # supplies a complete native context or workspace field.
        if not (start and model and _CODEX_COMPLETE_FIELDS_RE.fullmatch(rows[0][model.end():].rstrip())):
            return None
    if match := _CODEX_CARD_MODEL_RE.fullmatch(rows[0].strip()):
        return _codex_status(match)
    if shortcut and (match := _CODEX_CARD_MODEL_ONLY_RE.fullmatch(rows[0].strip())):
        return CodexFooter(match["model"], None), None
    return None


def codex_composer_frame(rows, index, fenced_rows):
    """Width of the matching native input borders around a prompt, and the row after the box."""
    top = rows[index - 1].rstrip() if index else ""
    if index and index - 1 not in fenced_rows and re.fullmatch(r"─{8,}", top):
        for end in range(index + 1, len(rows)):
            row = rows[end].rstrip()
            if row == top:
                return len(top), end + 1
            if row and not row.startswith("  "):  # A draft's own rows are indented.
                break
    return 0, index + 1


def codex_model_settings(text):
    """Read only the settings below a recognizable Codex composer."""
    rows = normalize(text).splitlines()
    fenced = pane_fenced_rows(rows)
    first = max(0, len(rows) - CODEX_PROMPT_ROWS)
    for index in range(len(rows) - 1, first - 1, -1):
        prompt = re.fullmatch(r"[›»](?:\s+(.*))?", rows[index].rstrip())
        if index not in fenced and prompt and not _NUMBERED_OPTION_RE.match(prompt[1] or ""):
            frame_width, below = codex_composer_frame(rows, index, fenced)
            status = _codex_composer_status(rows[below:], prompt[1], frame_width=frame_width)
            if status:
                return status
            break
    return CodexFooter(None, None), None


def codex_model_effort(text):
    footer, _ = codex_model_settings(text)
    return footer.model, footer.effort

def compact_readiness(text,provider):
    text=normalize(text)
    if provider not in ('claude','codex'):
        return dict(state='unknown',input_empty=None,context_used_percent=context_used(text))
    suffix=prompt_suffix(text,provider)
    # Only this observed native placeholder is known to mean no input.
    # Unknown prompts and Claude's unstyled suggestions remain pending input.
    if provider=='codex' and suffix=='Ask Codex to do anything':suffix=''
    rows=text.splitlines()
    glyph={'claude':'❯','codex':'›'}[provider]
    indices=[i for i,line in enumerate(rows) if line.strip().startswith(glyph)]
    ambiguous=False
    if suffix=='' and indices:
        tail=rows[indices[-1]+1:]
        if provider=='codex':ambiguous=not codex_footer_ready(tail)
        else:
            for line in tail:
                value=line.strip()
                if not value:continue
                if re.fullmatch(r'[─━]+.*',value):break
                if (_CTX_RE.search(value) or _CTX_CODEX_LEFT_RE.search(value) or _CTX_CODEX_USED_RE.search(value)
                        or re.match(r'gpt-\S+\s+(?:low|medium|high|xhigh|max|ultra)\b',value)
                        or value.startswith(('? for shortcuts','⏵','←','→','% context left'))):continue
                ambiguous=True;break
    state=activity(text)
    if 'Selected model is at capacity. Please try a different model.' in text or state in ('ask','question') or suffix is None or ambiguous:
        state='unknown'
    elif state=='wait':state='idle'
    return dict(state=state,input_empty=None if suffix is None or ambiguous else not bool(suffix),context_used_percent=context_used(text))

def codex_conversation_open(text):
    """A resumed Codex shows its conversation: the status row under its empty input names a model.

    While it still loads, that row has only key hints. A turn may already run,
    because waiting Mail is delivered at once.
    """
    text = normalize(text)
    rows = text.splitlines()
    fenced = pane_fenced_rows(rows)
    index = next((i for i in range(len(rows) - 1, -1, -1) if i not in fenced and re.match(r"[›»](?:\s|$)", rows[i])), None)
    if index is None or not _codex_empty_prompt(rows[index][1:].strip()) or activity(text) not in ("wait", "work"):
        return False
    below = [row for row in rows[index + 1:] if row.strip() and not re.fullmatch(r"─{8,}", row.strip())]
    return bool(below and CODEX_STATUS_MODEL_RE.match(below[0]))

def compact_refusal(readiness):
    if readiness['state']!='idle' or readiness['input_empty'] is None:return 'TMUX_TARGET_NOT_IDLE'
    if not readiness['input_empty']:return 'TMUX_TARGET_INPUT_NOT_EMPTY'
    return None


# Claude's own hint in its empty input row, as ``tmux capture-pane -e`` returns
# it: all dim, sometimes with the caret on its first letter. A draft is not dim.
_CLAUDE_DIM_HINT_RE = re.compile(
    r"(?:\s|\x1b\[[\d;]*m)*❯[ \xa0]*(?:\x1b\[(?:0;)?7m(?:\x1b\[39m)?[^\x1b])?"
    r"\x1b\[(?:0;)?2m(?:\x1b\[39m)?[^\x1b]+(?:\x1b\[0m\s*)?")


def claude_screen_without_queue_hint(text):
    """A capture with styles as a plain one, with Claude's own hint about queued
    messages read as the empty input row it stands in. A draft can have the same
    words, and without a running turn nothing may ever send the queue: both stay."""
    rows=text.splitlines()
    plain=[normalize(row) for row in rows]
    for i in reversed(range(len(rows))):
        if plain[i].strip().startswith('❯'):
            if (prompt_suffix(plain[i],'claude').startswith('Press up to edit queued messages')
                    and _CLAUDE_DIM_HINT_RE.fullmatch(rows[i]) and 'esc to interrupt' in '\n'.join(plain[i+1:])):
                plain[i]='❯'
            break
    return '\n'.join(plain)


def spawn_prompt_ready(text):
    """Released Claude startup policy; stricter compact policy is separate."""
    tail='\n'.join([line for line in normalize(text).splitlines() if line.strip()][-8:])
    if 'for shortcuts' in tail:return True
    suffix=prompt_suffix(tail,'claude')
    return suffix is not None and (not suffix or suffix.startswith('Try "'))


_AGY_QUOTA_HEADING_RE = re.compile(
    r"antigravity\s+cli\s+quota\s+limit\s+reached", re.IGNORECASE)
_AGY_QUOTA_BODY_RE = re.compile(
    r"quota\s+limit\s+reached(?:\s*\([^)\n]{1,64}\))?", re.IGNORECASE)
_AGY_QUOTA_RESET_RE = re.compile(
    r"\bwait\s+until\s+quota\s+resets(?:\s+at)?\s+"
    r"("
    r"(?:(?:[A-Za-z]{3,9}\s+\d{1,2}(?:st|nd|rd|th)?,?(?:\s+\d{4})?\s+)|(?:today|tomorrow)\s+)?"
    r"\d{1,2}:\d{2}(?:\s?(?:AM|PM))?"
    r"(?:\s+(?-i:UTC|GMT|JST|KST|PST|PDT|MST|MDT|CST|CDT|EST|EDT|CET|CEST|BST|IST|AEST|AEDT))?"
    r"|\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:?\d{2})?"
    r")",
    re.IGNORECASE,
)
_AGY_QUOTA_CONTROLS_RE = re.compile(
    r"(?:keyboard:\s*)?↑/?↓\s+navigate\s+(?:[·•]\s+)?enter\s+(?:select|confirm)"
    r"(?:\s+(?:[·•]\s+)?esc\s+(?:close|cancel|exit|quit|back))?",
    re.IGNORECASE,
)
_AGY_QUOTA_BAD_PREFIX_RE = re.compile(r"^(?:[+❯›]|-(?!-)|@@\s|diff\s+--git\b)")
_AGY_QUOTA_DIVIDER_RE = re.compile(r"^[─━╭╮╰╯═]{8,}$")
_AGY_QUOTA_CURSOR_RE = re.compile(r"^>\s+\S")


def _strip_box(row):
    text = row.strip()
    if len(text) >= 2 and text[0] == "│" and text[-1] == "│":
        return text[1:-1].strip()
    return text


def _agy_quota_controls_start(indexed):
    """Return the index in ``indexed`` where the trailing controls line starts."""
    last = " ".join(indexed[-1][1].split()).replace(" • ", " · ")
    if not _AGY_QUOTA_BAD_PREFIX_RE.match(indexed[-1][1]) and _AGY_QUOTA_CONTROLS_RE.fullmatch(last):
        return len(indexed) - 1
    if len(indexed) >= 2 and not _AGY_QUOTA_BAD_PREFIX_RE.match(indexed[-2][1]):
        joined = " ".join(f"{indexed[-2][1]} {indexed[-1][1]}".split()).replace(" • ", " · ")
        if _AGY_QUOTA_CONTROLS_RE.fullmatch(joined):
            return len(indexed) - 2
    return None


def claude_limit_menu(text):
    """Whether Claude Code's own usage-limit menu ends the screen."""
    rows = [row.strip() for row in text.splitlines() if row.strip()][-10:]
    return ("What do you want to do?" in rows and rows[-1] == "enter to confirm · esc to cancel"
            and any(re.fullmatch(r"(?:❯ )?1\. Stop and wait for limit to reset", row) for row in rows))


# Codex opens these by itself. Its rows wrap at the width of the terminal.
_CODEX_LIMIT_HEADING_RE = re.compile(
    r"(?:Usage limit reached Request a limit increase from your owner to continue using codex\. Request increase\?"
    r"|You've reached your workspace credit limit Your workspace is out of credits\. "
    r"Ask your workspace owner to add more\. Notify owner\?"
    r"|Approaching rate limits Switch to \S+ for lower credit usage\?)$")


def codex_menu(text):
    """The rows above the keys of a numbered menu that Codex has open now, else []."""
    rows = [row.rstrip() for row in text.splitlines() if row.strip()]
    # Codex marks the chosen row like its input row. A copy in a message or a
    # draft is indented, or has the input row below it.
    chosen = next((row for row in reversed(rows) if row.startswith("›")), "")
    keys = rows.pop().strip() if rows else ""
    return rows if re.match(r"› [1-9]\d*\. \S", chosen) and re.fullmatch(r"(?:.+ · )?esc \w+", keys) else []


def codex_limit_menu(text):
    """Whether Codex has one of its own limit menus open."""
    rows = codex_menu(text)
    return bool(_approval_options(rows, "› ") and _CODEX_LIMIT_HEADING_RE.search(" ".join(" ".join(rows).split())))


def agy_quota_limit(text):
    """Detect Antigravity CLI's active quota-limit selection screen.

    Inspects only the trailing modal block below the input divider (ignoring
    scrollback, code fences, and the composer above it).  Requires the modal's
    own navigation/select controls, a quota-limit header at the top of that
    block, and selectable choices with a single ``>`` cursor.
    """
    if not isinstance(text, str) or not text:
        return None
    lines = normalize(text).splitlines()
    window_start = max(0, len(lines) - 45)
    indexed = [(i, _strip_box(lines[i])) for i in range(window_start, len(lines)) if lines[i].strip()]
    if not indexed:
        return None
    # Peel off at most one trailing Antigravity status footer line.
    if _agy_status_current([indexed[-1][1]]):
        indexed = indexed[:-1]
    if len(indexed) < 4:
        return None
    controls_at = _agy_quota_controls_start(indexed)
    if controls_at is None or controls_at == 0:
        return None
    # Walk upward only inside the trailing modal block, stopping at the divider
    # below any composer, at 2+ consecutive blank lines, or after 20 rows.
    first_controls_line = indexed[controls_at][0]
    body_entries = []
    blank_gap = 0
    cursor = first_controls_line - 1
    while cursor >= window_start and len(body_entries) < 20:
        raw = lines[cursor]
        if not raw.strip():
            blank_gap += 1
            if blank_gap >= 2:
                break
            cursor -= 1
            continue
        stripped = _strip_box(raw)
        if _AGY_QUOTA_DIVIDER_RE.fullmatch(stripped):
            break
        blank_gap = 0
        body_entries.append((cursor, stripped))
        cursor -= 1
    body_entries.reverse()
    if len(body_entries) < 3:
        return None
    modal_entries = [*body_entries, *indexed[controls_at:]]
    fenced = pane_fenced_rows(lines)
    if any(i in fenced for i, _ in modal_entries):
        return None
    for _, row in modal_entries:
        if _AGY_QUOTA_BAD_PREFIX_RE.match(row) or "esc to interrupt" in row.casefold():
            return None
    rows = [row for _, row in body_entries]
    # Check only the top of the modal block for the heading/body lines.
    top = rows[:3]
    heading_idx = next((i for i, row in enumerate(top) if _AGY_QUOTA_HEADING_RE.fullmatch(row)), None)
    body_idx = next((i for i, row in enumerate(top) if _AGY_QUOTA_BODY_RE.match(row)), None)
    if body_idx is None:
        return None
    # Option lines sit below the heading/body; allow a wrapped reset line.
    option_start = body_idx + 1
    if option_start < len(rows) and not _AGY_QUOTA_CURSOR_RE.match(rows[option_start]):
        if re.fullmatch(r"\d{1,2}:\d{2}(?:\s?(?:AM|PM))?(?:\s+[A-Z]{2,5})?", rows[option_start], re.I):
            option_start += 1
    option_rows = rows[option_start:]
    if len(option_rows) < 2 or sum(1 for row in option_rows if _AGY_QUOTA_CURSOR_RE.match(row)) != 1:
        return None
    modal_text = " ".join(rows)
    reset_match = _AGY_QUOTA_RESET_RE.search(modal_text)
    has_close_heading = heading_idx is not None and 0 <= body_idx - heading_idx <= 2
    if not has_close_heading and (body_idx != 0 or reset_match is None):
        return None
    reset = " ".join(reset_match.group(1).split())[:40] if reset_match else ""
    return {"reset": reset}


if __name__=='__main__':
    import sys
    if sys.argv[1:]==['spawn-ready']:
        raise SystemExit(0 if spawn_prompt_ready(sys.stdin.read()) else 1)
    if sys.argv[1:]==['claude-queue-hint']:
        print(claude_screen_without_queue_hint(sys.stdin.read()))
        raise SystemExit(0)
    if sys.argv[1:]==['claude-chrome-question']:
        raise SystemExit(0 if claude_chrome_question(normalize(sys.stdin.read()).splitlines()) else 1)
    raise SystemExit(2)
