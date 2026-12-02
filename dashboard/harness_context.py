"""Read native context status from an already captured pane, without I/O.

Only the active footer is observed. Missing/hidden/truncated status is unknown;
model names and cumulative billed tokens never supply a context estimate.
"""
from decimal import Decimal
import re

_ANSI = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)')
_COUNT = r'\d+(?:\.\d+)?[kKmM]?'
_PAIR = rf'(?P<used>{_COUNT})\s*/\s*(?P<window>{_COUNT})'
_DSH = re.compile(
    rf'\bctx\s+(?:(?P<pct>\d+(?:\.\d+)?)%\s+\({_PAIR}\)'
    rf'|(?P<used2>{_COUNT})/(?P<window2>{_COUNT})\s+\((?P<pct2>\d+(?:\.\d+)?)%\))')
_HERMES = re.compile(rf'☤\s+.+?\s+[·│]\s+(?P<estimated>~?){_PAIR}(?:\s+pinned)?\s+[·│]\s+(?:\[[█░]*\]\s+)?~?(?P<pct>\d+)%')
_HERMES_INK_PROMPT = re.compile(
    r'(?:[a-z0-9][a-z0-9_-]{0,63} +)?❯(?P<interrupt> +Ctrl\+C to interrupt(?:…|\.\.\.))?')
_HERMES_INK_STATUS = re.compile(
    r'─ +(?:(?:🔋|⚡) [0-9]{1,3}% +│ +)?(?P<phase>[^│]+?) +│ +(?P<details>[^\s│─].*)')
_HERMES_INK_CONTEXT = re.compile(
    rf'[^│─━]+│\s*~?{_PAIR}\s*│\s*\[[█░]+\]'
    r'(?:\s*~?(?P<pct>[0-9]{1,3})%)?(?=\s*(?:[│─━]|$))')
_DSH_EFFORT = re.compile(
    r'^[a-zA-Z0-9][a-zA-Z0-9._/-]*…?'
    r'(?:\s+·\s+| {2,})(none|minimal|low|medium|high|xhigh|max|ultra|default)'
    r'(?:\s+·\s+| {2,})cach(?:e\b|…)')
_MODEL_ID = r'[a-zA-Z0-9][a-zA-Z0-9._/-]{0,127}'
_DSH_MODEL_STATUS = re.compile(
    rf'(?P<model>{_MODEL_ID})\s+·\s+(?:none|minimal|low|medium|high|xhigh|max|ultra|default|standard)'
    r'\s+·\s+(?:cache\b[^\n]*|Workspace (?:read/write|read-only))')
_DSH_OCCUPANCY = re.compile(rf'{_COUNT}/{_COUNT} \d+(?:\.\d+)?%')
_HERMES_MODEL_LABEL = rf'{_MODEL_ID}(?: {_MODEL_ID}){{0,3}}'
_HERMES_MODEL_STATUS = re.compile(
    rf'☤\s+(?P<model>{_HERMES_MODEL_LABEL})\s+│\s+'
    rf'(?:~?{_COUNT}\s*/\s*{_COUNT}(?:\s+pinned)?|cli\.status_bar\.ctx_unknown)\s+│\s+\S.*')
_HERMES_FLAT_MODEL_STATUS = re.compile(
    rf'─+ (?:ready|working|busy) │ (?P<model>{_HERMES_MODEL_LABEL}) │ [^│]+ │ '
    r'voice (?:on|off)(?: │ .*?)?\s+─+ \S.*')


def parse_model(lines, program):
    """Read the attached status of a current dsh or Hermes composer."""
    rows = [_ANSI.sub('', line).strip() for line in lines]
    rows = [row for row in rows if row][-20:]
    if program == 'dsh':
        controls = {'esc to interrupt', 'esc 中断', '? for shortcuts', '? 查看快捷键'}
        while rows and (rows[-1] in controls or _DSH_OCCUPANCY.fullmatch(rows[-1])):
            rows.pop()
        status = _DSH_MODEL_STATUS.fullmatch(rows.pop()) if rows else None
        if not status:
            return None
        if rows and _DSH_OCCUPANCY.fullmatch(rows[-1]):
            rows.pop()
        if len(rows) < 3 or not re.fullmatch(r'╰─{8,}╯', rows[-1]):
            return None
        top = '╭' + rows[-1][1:-1] + '╮'
        for i in range(len(rows) - 3, -1, -1):
            if rows[i] == top:
                if re.match(r'(?:⌸|│)\s+❯(?:\s|$)', rows[i + 1]):
                    return status['model']
                break
    elif program == 'hermes':
        if len(rows) >= 2 and re.fullmatch(r'❯(?:\s.*)?', rows[-1]):
            if status := _HERMES_FLAT_MODEL_STATUS.fullmatch(rows[-2]):
                return status['model']
        if (len(rows) >= 4 and rows[-3] == rows[-1]
                and re.fullmatch(r'─{8,}', rows[-1])
                and re.fullmatch(r'(?:(?:☤|⚠️?|[?✎]|[\w.-]+)\s+)?❯(?:\s.*)?', rows[-2])):
            if status := _HERMES_MODEL_STATUS.fullmatch(rows[-4]):
                return status['model']
    return None


def window_tokens(label, *, allow_zero=False):
    """Expand a reported token count at the precision of the displayed label."""
    if not isinstance(label, str) or len(label) > 18 or not re.fullmatch(_COUNT, label):
        return None
    scale = {'K': 1000, 'M': 1000000}.get(label[-1].upper(), 1)
    value = Decimal(label[:-1] if scale != 1 else label) * scale
    return int(value) if (value > 0 or allow_zero) and value == int(value) else None


def hermes_ink_footer(lines):
    """Match the current Ink composer and its adjacent status in cleaned pane lines."""
    # Both Ink renderers share this layout when the status bar is above input.
    # tmux -J joins terminal soft wraps. Skip only trailing blank pane rows.
    tail = iter(reversed(lines))
    prompt = next((row.strip() for row in tail if row.strip()), '')
    composer = _HERMES_INK_PROMPT.fullmatch(prompt)
    status = _HERMES_INK_STATUS.fullmatch(next(tail, '').strip())
    if composer and status:
        return composer, status
    return None


def _hermes_ink_context(details):
    match = _HERMES_INK_CONTEXT.match(details)
    if not match:
        return None
    window = window_tokens(match['window'])
    used = window_tokens(match['used'], allow_zero=True)
    if not window or used is None or used * 100 > window * 999:
        return None
    percent = match['pct']
    if percent is None:
        percent = (used * 200 + window) // (window * 2)
    return {'ctx_used': int(percent), 'ctx_window': match['window'].upper()}


def dsh_effort(text):
    """Read an untruncated effort in the native footer after the composer."""
    lines = _ANSI.sub('', text).splitlines()[-12:]
    composer = next((i for i in range(len(lines) - 1, -1, -1)
                     if re.match(r'^\s*⌸\s+❯', lines[i])), None)
    if composer is None:
        return None
    for line in reversed(lines[composer + 1:]):
        if _DSH.search(line):
            match = _DSH_EFFORT.match(line.strip())
            return match[1] if match else None
    return None


def parse_context(text, program):
    """Return the existing ctx_used (percent) / ctx_window (display size).

    dsh-tui 0.16.1: ``ctx 19% (24k/128k)`` or its noncompact inverse.
    Hermes pinned source: ``☤ model ~24k/128K [bar] ~19% ...``.
    Hermes estimates stay estimates; this function does not infer activity,
    running state, model identity or exact token counts from rounded labels.
    """
    unknown = {'ctx_used': None, 'ctx_window': None}
    if program not in ('dsh', 'hermes') or not isinstance(text, str):
        return unknown
    lines = _ANSI.sub('', text).replace('\r', '').splitlines()
    if program == 'hermes' and (footer := hermes_ink_footer(lines[-45:])):
        composer, status = footer
        if composer['interrupt'] or status['phase'] != 'ready':
            return unknown
        return _hermes_ink_context(status['details']) or unknown
    # Classic status formats can appear above their input frames.
    for line in reversed(lines[-12:]):
        match = (_DSH.search(line) if program == 'dsh' else _HERMES.search(line))
        if not match:
            continue
        groups = match.groupdict()
        window = groups.get('window') or groups.get('window2')
        percent = float(groups.get('pct') or groups.get('pct2'))
        if float(window.rstrip('kKmM')) <= 0 or percent > 999:
            return unknown
        return {'ctx_used': int(percent + .5), 'ctx_window': window.upper()}
    return unknown
