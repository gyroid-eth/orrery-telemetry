"""Opt-in, read-only conversation history for the mobile reader.

No connection or process starts on import. The phone supplies only a canonical
agent name and, for older pages, an opaque token this reader issued. The phone
supplies no file path, transcript cursor or cockpit reference. The
reader calls one fixed loopback cockpit route, which resolves the dashboard's
bound record itself and rechecks it after reading; it prepares the displayed step detail. This
module keeps an explicit allow-list of event fields and bounds every page.

File and image previews follow the same rule. The relay replaces cockpit IDs
on tool events and Markdown images with its own opaque IDs. The fixed cockpit
preview route rechecks the bound record and applies the preview policy on every
read. The relay bounds the answer again: text keeps its start and images pass
only as a plain PNG (IHDR, PLTE, IDAT and IEND chunks) within side, pixel and byte limits.
"""
from __future__ import annotations

import base64
import hashlib
from collections import OrderedDict
from contextlib import contextmanager
import http.client
import io
import json
import math
from datetime import datetime
import os
import re
import secrets
import socket
import stat
import struct
import threading
import time
from urllib.parse import urlencode
import zlib

try:
    from dashboard.mobile_diagnostics import log_cockpit_read
except ModuleNotFoundError:
    from mobile_diagnostics import log_cockpit_read

NAME = re.compile(r'[A-Za-z][A-Za-z0-9_-]{0,95}\Z')
TOKEN = re.compile(r'[a-f0-9]{32}\Z')
RECORD = re.compile(r'record-[cxadh][0-9a-f]{8}(?:-[A-Za-z0-9_-]{1,80})?\Z')  # A recorded conversation, by dashboard/find_all.py.
# Cockpit cursors are opaque to the phone. They stay in this process.
UPSTREAM_CURSOR = re.compile(r'[A-Za-z0-9:_.-]{1,160}\Z')
FORWARD = '>'  # A page token for the messages after a cursor.
REASON_CODE = re.compile(r'[a-z0-9_]{1,64}\Z')
# Cockpit's own reference IDs (secrets.token_urlsafe(24)). They stay here.
COCKPIT_REF = re.compile(r'[A-Za-z0-9_-]{32}\Z')
MARKDOWN_IMAGE_TARGET = re.compile(r'(?:/(?!/)|~/)[^\x00-\x1f\x7f<>]*\.(?:png|jpe?g|gif|webp)\Z', re.IGNORECASE)
PAGE_EVENTS = 40
MAX_UPSTREAM_BYTES = 8 * 1024 * 1024
MAX_TEXT = 16 * 1024
MAX_MAIL_BODY = 16 * 1024
MAX_PAGE_BYTES = 512 * 1024
# What the relay actually sends (UTF-8, not \u escapes). The phone refuses
# more than 768 KiB, so this leaves headroom for the response envelope.
MAX_WIRE_BYTES = 640 * 1024
MAX_TOKENS = 2048
DOCUMENT_SECONDS = 600
# Cockpit's conversation route rechecks the roster and the binding, which
# takes several seconds when the computer is busy (2-8 s at load 12-14).
UPSTREAM_TIMEOUT = 15
MAX_REFS = 16384
MAX_DOCUMENT_REFS = 256
MAX_PREVIEW_TEXT = 32 * 1024
MAX_HTML_BYTES = 8 * 1024 * 1024
# Only HTML navigation can need six JSON escape bytes per input byte.
MAX_HTML_UPSTREAM = 6 * MAX_HTML_BYTES + 64 * 1024
# Cockpit limits Markdown to 128 * 1024 Unicode code points. Allow those bytes
# here so that relative links can reach headings after the text preview cap.
MAX_DOCUMENT_TEXT = 4 * 128 * 1024
MAX_PREVIEW_PNG = 4 * 1024 * 1024
MAX_PREVIEW_SIDE = 8192
MAX_PREVIEW_PIXELS = 8_000_000
MAX_ANIMATION_FRAMES = 300
MAX_ANIMATION_PIXELS = 16_000_000
# Base64 of the largest accepted PNG plus a small JSON envelope.
MAX_PREVIEW_UPSTREAM = MAX_PREVIEW_PNG * 4 // 3 + 64 * 1024
MAX_DIFF_LINES = 400
MAX_DIFF_BYTES = 64 * 1024
DIFF_ERRORS = frozenset({'diff_unavailable', 'diff_too_large', 'diff_changed'})
MAX_COMMAND_BYTES = 8 * 1024
MAX_COMMAND_OUTPUT = 64 * 1024
MAX_COMMAND_LINES = 400
# JSON can encode one control byte as six bytes. Allow for the response envelope.
MAX_DETAIL_UPSTREAM = (MAX_COMMAND_BYTES + MAX_COMMAND_OUTPUT) * 6 + 1024
DETAIL_ERRORS = frozenset({'detail_unavailable', 'detail_too_large', 'detail_changed'})
DOCUMENT_FILE_TYPES = {
    'pdf': {'application/pdf'},
    'video': {'video/mp4', 'video/quicktime', 'video/webm'},
}
DOCUMENT_RANGE = re.compile(r'bytes=(?:[0-9]{1,19}-[0-9]{0,19}|-[0-9]{1,19})\Z')
PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'
SHOW_FILES = re.compile(r'mcp__orrery[-_]mail__show_files\Z')
THUMBNAIL_SIDE = 320
ERRORS = frozenset({
    'agent_unavailable', 'provider_unavailable', 'dashboard_upgrade_required',
    'history_unconfirmed', 'history_stale', 'invalid_binding', 'history_unreadable',
    'history_changed', 'history_unavailable', 'dashboard_unavailable', 'claude_next_phase',
    'record_too_large', 'invalid_cursor', 'invalid_agent', 'history_slow',
    'office_pending', 'office_missing', 'office_failed', 'office_locked', 'office_timeout',
    'preview_unavailable', 'preview_too_large', 'preview_type_denied', 'preview_path_denied',
    'preview_changed', 'preview_permission_denied', 'preview_not_found', 'preview_text_too_large', 'preview_not_text',
    'preview_pixel_limit', 'sticker_closed', 'image_animated', 'invalid_query', 'invalid_reference', 'reference_expired',
}) | DIFF_ERRORS | DETAIL_ERRORS


class ReferenceExpired(LookupError):
    def __init__(self, status):
        super().__init__('reference_expired')
        self.status = status


def _origin(item):
    value = item.get('image_origin')
    return {'image_origin': value} if isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value) else {}


class HistoryUnavailable(ValueError):
    """A fixed public error code with an optional fixed-format reason code."""
    def __init__(self, code, reason_code='', *, closed=False):
        super().__init__(code if code in ERRORS else 'history_unavailable')
        self.code = str(self)
        self.reason_code = reason_code if isinstance(reason_code, str) and REASON_CODE.fullmatch(reason_code) else ''
        self.closed = closed


def encode(payload):
    """The exact bytes the relay sends: compact UTF-8 JSON."""
    return json.dumps(payload, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')


def _text(value, limit):
    if not isinstance(value, str):
        return '', False
    # Lone surrogates cannot be sent as UTF-8; replace them instead of
    # failing the whole page.
    data = value.encode('utf-8', errors='replace')
    if len(data) <= limit:
        return data.decode('utf-8'), False
    return data[:limit].decode('utf-8', errors='ignore'), True


def _excerpt(value):
    # 240 visible characters + 256 on each side for masking + two ellipses.
    # Never expose a partial mask target by shortening an oversized response.
    text, cut = _text(value, 754 * 4)
    return '' if cut or len(text) > 754 else text


def _document_path(value):
    """An absolute path a client may be told about."""
    return (isinstance(value, str) and value.startswith('/') and len(value) <= 4096
            and not re.search(r'[\x00-\x1f\x7f]', value))


def _label(value, limit=160):
    text, _ = _text(value, limit)
    return ''.join(c for c in text if c >= ' ' and c != '\x7f')


_MAIL_PREVIEW_PREFIX = re.compile(r'^\s*Body preview:\s*')
_MAIL_PREVIEW_TRAILER = re.compile(
    r'\s*(?:(?:\.{3}|…)\s*)?(?:Call the ORRERY Mail fetch_inbox tool to read the rest\.|Fetch inbox to read the rest\.)\s*\Z'
)
_MAIL_FETCH_ONLY = re.compile(
    r'^\s*(?:Please call the ORRERY Mail fetch_inbox tool to read it\.|Please call fetch_inbox to read it\.)\s*\Z'
)


def project_mail(item, body_limit=MAX_MAIL_BODY):
    if not isinstance(item, dict) or item.get('direction') not in {'received', 'sent'}:
        return None
    body, cut = _text(item.get('body'), body_limit)
    recipients = item.get('recipients') if isinstance(item.get('recipients'), list) else []
    importance = item.get('importance') if item.get('importance') in {'low', 'normal', 'high', 'urgent'} else 'normal'
    coverage = item.get('coverage') if item.get('coverage') in {'complete', 'preview', 'unavailable', 'request'} else 'unavailable'
    truncated = cut or item.get('truncated') is True or item.get('body_truncated') is True
    if _MAIL_FETCH_ONLY.match(body):
        body = ''
        coverage = 'unavailable'
    else:
        preview_hit = False
        if _MAIL_PREVIEW_PREFIX.match(body):
            body = _MAIL_PREVIEW_PREFIX.sub('', body, count=1)
            preview_hit = True
        if _MAIL_PREVIEW_TRAILER.search(body):
            body = _MAIL_PREVIEW_TRAILER.sub('', body)
            preview_hit = True
        if preview_hit or (item.get('body_truncated') is True and coverage == 'complete'):
            coverage = 'preview'
    result = {'direction': item['direction'], 'sender': _label(item.get('sender')),
              'recipients': [_label(r) for r in recipients[:24] if isinstance(r, str) and r][:24],
              'subject': _label(item.get('subject'), 512), 'importance': importance, 'coverage': coverage,
              'body': body, 'truncated': truncated}
    # The cockpit reads the Mail id from the notification header (#949). Only
    # an exact positive integer the phone can hold without rounding is kept.
    message_id = item.get('message_id')
    if type(message_id) is int and 0 < message_id <= 2**53 - 1:
        result['message_id'] = message_id
    return result


def _step_time(value):
    if type(value) in (int, float):
        return value if 0 <= value < 1e15 and math.isfinite(value) else None
    if isinstance(value, str) and 1 <= len(value) <= 40:
        try:
            parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
            if parsed.tzinfo is not None:
                return value
        except ValueError:
            pass
    return None


def project_step(raw, boundary=False):
    """Already summarized cockpit metadata, never arguments, output or grants."""
    phases = {'start', 'end'} if boundary else {'call', 'result', 'complete'}
    if (not isinstance(raw, dict) or not isinstance(raw.get('id'), str)
            or not TOKEN.fullmatch(raw['id']) or not isinstance(raw.get('phase'), str)
            or raw['phase'] not in phases):
        return None
    value = {'id': raw['id'], 'phase': raw['phase']}
    if not boundary and raw['phase'] != 'result':
        tool = _label(raw.get('tool'))
        if not tool:
            return None
        value.update(tool=tool, detail=_label(raw.get('detail'), 240))
    if not boundary and raw['phase'] in {'result', 'complete'}:
        value['status'] = raw.get('status') if isinstance(raw.get('status'), str) and raw['status'] in {'done', 'failed', 'observed'} else 'observed'
    for key in ('started', 'ended'):
        time_value = _step_time(raw.get(key))
        if time_value is not None:
            value[key] = time_value
    if boundary:
        duration = raw.get('duration')
        if type(duration) in (int, float) and 0 <= duration < 1e15 and math.isfinite(duration):
            value['duration'] = duration
    elif isinstance(raw.get('turn'), str) and TOKEN.fullmatch(raw['turn']):
        value['turn'] = raw['turn']
    return value


def project_markdown_images(raw, bodies, issue):
    """Expose only literal targets already present in the projected body."""
    if issue is None or not isinstance(raw, list):
        return []
    projected, seen = [], set()
    for item in raw[:8]:
        if not isinstance(item, dict):
            continue
        target, ref = item.get('target'), item.get('id')
        if (not isinstance(target, str) or len(target) > 2000 or target in seen
                or not MARKDOWN_IMAGE_TARGET.fullmatch(target)
                or not isinstance(ref, str) or not COCKPIT_REF.fullmatch(ref)
                or not any(target in body for body in bodies)):
            continue
        seen.add(target)
        projected.append({'target': target, 'ref': issue(ref), **_origin(item)})
    return projected


def project_event(raw, text_limit=MAX_TEXT, mail_limit=MAX_MAIL_BODY, issue=None, issue_diff=None,
                  *, provider=None, issue_detail=None):
    """Only displayed fields. Diffs, command bodies, cockpit IDs, cursors and tool
    paths stay on the PC. ``issue`` turns a cockpit reference into this reader's
    own opaque ID; without it a file is a label only."""
    if not isinstance(raw, dict):
        return None
    kind, role = raw.get('kind'), raw.get('role')
    step = project_step(raw.get('step'))
    # Pair native results without ever relaying their output body.
    if kind == 'tool_result':
        if not step or step['phase'] != 'result' or role != 'assistant':
            return None
        kind = 'tool'
    # Generated notifications use the existing concise activity projection;
    # private task IDs, output paths and full system details are not forwarded.
    if kind == 'system' and role == 'system':
        kind, role = 'tool', 'assistant'
    if kind not in {'text', 'tool', 'mail'} or role not in {'user', 'assistant'}:
        return None
    event_id = raw.get('id')
    if not isinstance(event_id, str) or not 1 <= len(event_id) <= 160 or not event_id.isascii():
        return None
    text, cut = _text(raw.get('text'), 160 if kind == 'tool' else text_limit)
    if raw.get('kind') == 'tool_result':
        text, cut = '', False
    elif kind == 'tool':
        text = _label(text)
    result = {'id': event_id, 'kind': kind, 'role': role, 'text': text,
              'ts': _label(raw.get('ts'), 40), 'truncated': cut or raw.get('truncated') is True}
    if kind == 'text' and role == 'assistant' and raw.get('variant') == 'update':
        result['variant'] = 'update'
    if step and (kind == 'tool' or kind == 'mail' and role == 'assistant' and step['phase'] in ('call', 'complete')):
        result['step'] = step
        if (issue is not None and raw['kind'] == 'tool' and role == 'assistant'
                and step['phase'] in ('call', 'complete') and step.get('status') != 'failed'):
            image = raw['step'].get('image')
            if isinstance(image, dict) and image.get('kind') == 'image':
                label, ref = _label(image.get('label')), image.get('id')
                if label and '/' not in label and '\\' not in label and isinstance(ref, str) and COCKPIT_REF.fullmatch(ref):
                    step['image'] = {'kind': 'image', 'label': label, 'ref': issue(ref), **_origin(image)}
        if (raw['kind'] == 'tool' and role == 'assistant'
                and step['phase'] in ('call', 'complete')
                and step.get('status') != 'failed' and 'image' not in step
                and raw['step'].get('image_unavailable') is True):
            step['image_unavailable'] = True
        if issue_diff and role == 'assistant' and (raw['kind'], step['phase']) in {
            ('tool_result', 'result'), ('tool', 'complete'),
        } and (provider != 'dsh' or step['phase'] == 'result'):
            stat, ref = raw['step'].get('diff_stat'), raw['step'].get('diff_ref')
            if (step['status'] != 'failed' and isinstance(ref, str) and COCKPIT_REF.fullmatch(ref)
                    and isinstance(stat, dict) and type(stat.get('new_file')) is bool
                    and all(type(stat.get(k)) is int and 0 <= stat[k] < 2**53 for k in ('added', 'removed'))
                    and (not stat['new_file'] or stat['removed'] == 0)):
                step['diff_stat'] = {k: stat[k] for k in ('added', 'removed', 'new_file')}
                step['diff_ref'] = issue_diff(ref)
        detail_kind = raw['step'].get('detail_kind')
        native_detail = (detail_kind in ('command', 'tool')
                         and (raw['kind'], step['phase']) in {('tool', 'call'), ('tool', 'complete'),
                                                              ('tool_result', 'result'), ('mail', 'complete')})
        if role == 'assistant' and (native_detail or
            (provider, raw['kind'], step['phase']) == ('claude', 'tool_result', 'result')
            or ((provider, raw['kind'], step['phase']) == ('codex', 'tool', 'complete')
                and step['tool'] == 'Shell')
        ):
            exit_code = raw['step'].get('exit_code')
            if type(exit_code) is int and abs(exit_code) < 2**53:
                step['exit_code'] = exit_code
            ref = raw['step'].get('detail_ref')
            if issue_detail and isinstance(ref, str) and COCKPIT_REF.fullmatch(ref):
                step['detail_ref'] = issue_detail(ref)
                if native_detail:
                    step['detail_kind'] = detail_kind
    call_id = raw.get('tool_call_id')
    if raw.get('kind') == 'tool' and role == 'assistant' and isinstance(call_id, str) and TOKEN.fullmatch(call_id):
        result['tool_call_id'] = call_id
    turn = project_step(raw.get('step_turn'), boundary=True)
    if turn and raw.get('kind') == 'system':
        result['step_turn'] = turn
    elif raw.get('kind') == 'system' or (
            raw.get('step_boundary') is True and kind == 'text' and role == 'user'):
        # System notices are displayed as tools, so retain their boundary here.
        result['step_boundary'] = True
    if kind == 'text' and role == 'user' and (raw.get('queue_delivery') or raw.get('queue_attachment')):
        result['joined'] = True  # Claude took these words during a running turn.
    if raw.get('step_wrapper') is True and kind == 'tool':
        result['step_wrapper'] = True
    mail = [m for m in (project_mail(x, mail_limit) for x in (raw.get('mail') or [])[:8]) if m] if isinstance(raw.get('mail'), list) else []
    if kind == 'mail' and not mail:
        return None
    if mail:
        result['mail'] = mail
    image_bodies = [m['body'] for m in mail]
    if kind == 'text' and role == 'assistant':
        image_bodies.append(text)
    images = project_markdown_images(raw.get('markdown_images'), image_bodies, issue)
    if images:
        result['markdown_images'] = images
    failed_show_files = (kind == 'tool' and role == 'assistant' and isinstance(raw.get('text'), str)
                         and SHOW_FILES.fullmatch(raw['text']) and isinstance(step, dict)
                         and step.get('status') == 'failed')
    refs = raw.get('references') if isinstance(raw.get('references'), list) and not failed_show_files else []
    chips = []
    for r in refs[:8]:
        if not isinstance(r, dict) or not _label(r.get('label')):
            continue
        chip = {'label': _label(r.get('label')), 'kind': 'image' if r.get('kind') == 'image' else 'file'}
        if issue is not None and isinstance(r.get('id'), str) and COCKPIT_REF.fullmatch(r['id']):
            chip['ref'] = issue(r['id'])
            chip.update(_origin(r))
            # Only verified show_files PDF/Office references carry this cockpit pin key.
            # The call can be on another page. Keep its key out of the phone response.
            if (raw['kind'] == 'tool_result' and step['status'] == 'done' and chip['kind'] == 'file'
                    and isinstance(r.get('pdf_pin_key'), str) and re.fullmatch('[0-9a-f]{64}', r['pdf_pin_key'])):
                result['shown'] = True
            if chip['kind'] == 'file' and r.get('format') == 'html':
                chip['format'] = 'html'
            # Where a note is, so another computer can find its own copy.
            if chip['kind'] == 'file' and _document_path(r.get('file')) and r['file'].lower().endswith('.md'):
                chip['file'] = r['file']
        chips.append(chip)
    if chips:
        result['files'] = chips
        if kind == 'text' and role == 'user' and isinstance(raw.get('input_display_text'), str):
            result['input_display_text'], _ = _text(raw['input_display_text'], text_limit)
        if (raw.get('kind') == 'tool' and raw.get('role') == 'assistant' and isinstance(raw.get('text'), str) and SHOW_FILES.fullmatch(raw['text'])
                or raw.get('kind') == 'text' and raw.get('role') == 'user' and raw.get('input_images') is True):
            result['shown'] = True
    return result


# Smaller limits for a single message that is still too large for one page
# (for example text made of characters JSON must escape).
SHRINK_LIMITS = ((4096, 2048), (1024, 512), (256, 128))


def claude_pasted_text(text):
    """Match the cockpit's single, same-id native paste envelope rule."""
    match = re.fullmatch(r'\s*<pasted_content id="([A-Za-z0-9_-]{1,128})">(.*)</pasted_content id="\1">\s*',
                         text, re.DOTALL)
    if not match or re.search(r'</?pasted_content\b', match[2]):
        return text
    return re.sub(r'\A\r?\n|\r?\n\Z', '', match[2])


def project_page(raw, issue=None, issue_diff=None, *, issue_detail=None):
    """Newest displayable events within one bounded page.

    Returns (events, before, limited, omitted). When events are trimmed for
    count or size, ``before`` restarts at the oldest kept event's own cursor,
    so Show older returns the trimmed events instead of skipping them. Only if
    that cursor is unusable, or one event cannot fit at all, is ``omitted``
    true so the phone can mark the gap.
    """
    if not isinstance(raw, dict) or raw.get('ok') is not True or not isinstance(raw.get('events'), list):
        raise HistoryUnavailable('history_unavailable')
    items = raw['events'][-200:]
    provider = raw.get('provider')
    if provider == 'claude':
        items = [dict(x, text=claude_pasted_text(x['text'])) if isinstance(x, dict)
                 and x.get('kind') == 'text' and x.get('role') == 'user'
                 and isinstance(x.get('text'), str) else x for x in items]
    elif provider == 'antigravity':
        # These results have no call ID. Keep the same fixed label as Desktop
        # without relaying arguments, output, or a guessed success verdict.
        items = [dict(id=x.get('id'), ts=x.get('ts'), cursor_before=x.get('cursor_before'),
                      kind='tool', role='assistant', text='Tool result', step_wrapper=True)
                 if isinstance(x, dict) and x.get('kind') == 'tool_result'
                 and x.get('role') == 'assistant' else x for x in items]
    if provider not in ('claude', 'codex', 'dsh'):
        issue_diff = None
    projection = dict(issue=issue, issue_diff=issue_diff, provider=provider, issue_detail=issue_detail)
    failed_steps = {x['step']['id'] for x in items if isinstance(x, dict)
                    and isinstance(x.get('step'), dict) and x['step'].get('phase') == 'result'
                    and x['step'].get('status') == 'failed' and isinstance(x['step'].get('id'), str)
                    and TOKEN.fullmatch(x['step']['id'])}
    pairs = []
    for x in items:
        event = project_event(x, **projection)
        if not event:
            continue
        if (event.get('kind') == 'tool' and event.get('role') == 'assistant'
                and isinstance(event.get('text'), str) and SHOW_FILES.fullmatch(event['text'])
                and isinstance(x, dict) and isinstance(x.get('step'), dict)
                and x['step'].get('phase') == 'call' and x['step'].get('id') in failed_steps):
            event.pop('files', None)
            event.pop('shown', None)
        pairs.append((event, x))
    trimmed = len(raw['events']) > 200 or len(pairs) > PAGE_EVENTS
    pairs = pairs[-PAGE_EVENTS:]
    limited = raw.get('limited') is True or trimmed
    while len(pairs) > 1 and len(encode([e for e, _ in pairs])) > MAX_PAGE_BYTES:
        pairs.pop(0)
        trimmed = limited = True
    omitted, anchor = False, pairs[0][1] if pairs else None
    if pairs and len(encode([pairs[0][0]])) > MAX_PAGE_BYTES:
        limited = True
        for text_limit, mail_limit in SHRINK_LIMITS:
            small = project_event(anchor, text_limit, mail_limit, **projection)
            small['truncated'] = True
            if len(encode([small])) <= MAX_PAGE_BYTES:
                pairs = [(small, anchor)]
                break
        else:
            pairs, trimmed, omitted = [], True, True
    if trimmed:
        cursor = anchor.get('cursor_before') if isinstance(anchor, dict) else None
        if isinstance(cursor, str) and UPSTREAM_CURSOR.fullmatch(cursor):
            # Without a page, the cursor still steps past the unfit event.
            return [e for e, _ in pairs], cursor, limited, omitted
        return [e for e, _ in pairs], None, limited, True
    before = raw.get('before') if raw.get('has_older') is True else None
    if before is not None and (not isinstance(before, str) or not UPSTREAM_CURSOR.fullmatch(before)):
        before = None
    return [e for e, _ in pairs], before, limited, omitted


def project_diff(raw):
    """Validate the cockpit diff and carry only its display fields."""
    if (not isinstance(raw, dict) or raw.get('ok') is not True or not isinstance(raw.get('path'), str)
            or type(raw.get('new_file')) is not bool or type(raw.get('truncated')) is not bool
            or not isinstance(raw.get('hunks'), list) or len(raw['hunks']) > MAX_DIFF_LINES):
        raise HistoryUnavailable('diff_unavailable')
    hunks, count = [], 0
    for item in raw['hunks']:
        if (not isinstance(item, dict) or not isinstance(item.get('header'), str)
                or not isinstance(item.get('lines'), list)):
            raise HistoryUnavailable('diff_unavailable')
        lines = []
        count += len(item['lines'])
        if count > MAX_DIFF_LINES:
            raise HistoryUnavailable('diff_too_large')
        for line in item['lines']:
            if (not isinstance(line, dict) or line.get('op') not in (' ', '+', '-')
                    or not isinstance(line.get('text'), str)):
                raise HistoryUnavailable('diff_unavailable')
            lines.append({'op': line['op'], 'text': line['text']})
        hunks.append({'header': item['header'], 'lines': lines})
    result = {'ok': True, 'path': raw['path'], 'new_file': raw['new_file'],
              'hunks': hunks, 'truncated': raw['truncated']}
    if len(encode(result)) > MAX_DIFF_BYTES:
        raise HistoryUnavailable('diff_too_large')
    return result


def project_command(raw):
    """Validate the cockpit reply while preserving its prepared display text."""
    if (not isinstance(raw, dict) or raw.get('ok') is not True or raw.get('kind') not in ('command', 'tool')
            or type(raw.get('truncated')) is not bool or 'output' not in raw):
        raise HistoryUnavailable('detail_unavailable')
    tool = raw['kind'] == 'tool'
    field = 'input' if tool else 'command'
    inputs, output = raw.get(field), raw['output']
    if (not isinstance(inputs, str) or not (isinstance(output, str) or tool and output is None)
            or 'output_recorded' in raw and type(raw['output_recorded']) is not bool):
        raise HistoryUnavailable('detail_unavailable')
    exit_code = raw.get('exit_code')
    if not tool and exit_code is not None and (type(exit_code) is not int or not -2**31 <= exit_code < 2**31):
        raise HistoryUnavailable('detail_unavailable')
    if (len(inputs.encode('utf-8')) > MAX_COMMAND_BYTES or len((output or '').encode('utf-8')) > MAX_COMMAND_OUTPUT
            or (output or '').removesuffix('\n').count('\n') >= MAX_COMMAND_LINES):
        raise HistoryUnavailable('detail_too_large')
    result = {'ok': True, 'kind': raw['kind'], field: inputs, 'output': output, 'truncated': raw['truncated']}
    if not tool:
        result['exit_code'] = exit_code
        if raw.get('output_recorded') is False:
            result['output_recorded'] = False
    return result


def png_size(data):
    """Check the bridge's PNG/APNG chunk stream without decoding pixels."""
    if not isinstance(data, bytes) or data[:8] != PNG_SIGNATURE:
        raise HistoryUnavailable('preview_unavailable')
    at = 8
    width = height = frames = controls = sequence = 0
    previous = None
    has_data = False
    while at < len(data):
        if at + 12 > len(data):
            raise HistoryUnavailable('preview_unavailable')
        size = int.from_bytes(data[at:at + 4], 'big')
        end = at + 12 + size
        kind = data[at + 4:at + 8]
        if end > len(data) or zlib.crc32(data[at + 4:end - 4]) != int.from_bytes(data[end - 4:end], 'big'):
            raise HistoryUnavailable('preview_unavailable')
        if at == 8 and kind == b'IHDR' and size == 13:
            width, height = struct.unpack_from('>II', data, at + 8)
            if not width or not height:
                raise HistoryUnavailable('preview_unavailable')
        elif kind == b'PLTE' and previous == b'IHDR' and 0 < size <= 768 and size % 3 == 0:
            pass  # The bridge sends long animations with one shared palette.
        elif kind == b'acTL' and previous in (b'IHDR', b'PLTE') and size == 8:
            frames = struct.unpack_from('>I', data, at + 8)[0]
            if not frames:
                raise HistoryUnavailable('preview_unavailable')
            # Even a small delta frame may require a full composited canvas.
            if frames > MAX_ANIMATION_FRAMES or frames * width * height > MAX_ANIMATION_PIXELS:
                raise HistoryUnavailable('preview_too_large')
        elif kind == b'fcTL' and previous in (b'acTL', b'IDAT', b'fdAT') and frames and size == 26:
            if controls >= frames or (controls and not has_data):
                raise HistoryUnavailable('preview_unavailable')
            has_data = False
            seq, w, h, x, y, _, _, dispose, blend = struct.unpack_from('>IIIIIHHBB', data, at + 8)
            if (seq != sequence or not w or not h or x + w > width or y + h > height
                    or (not controls and (w, h) != (width, height)) or dispose > 2 or blend > 1):
                raise HistoryUnavailable('preview_unavailable')
            controls += 1
            sequence += 1
        elif kind == b'IDAT' and (previous in (b'IHDR', b'PLTE', b'IDAT') or (previous == b'fcTL' and controls == 1)):
            has_data |= size > 0
        elif kind == b'fdAT' and previous in (b'fcTL', b'fdAT') and controls > 1 and size >= 4:
            if struct.unpack_from('>I', data, at + 8)[0] != sequence:
                raise HistoryUnavailable('preview_unavailable')
            sequence += 1
            has_data |= size > 4
        elif (kind == b'IEND' and has_data and not size and end == len(data)
              and previous in (b'IDAT', b'fdAT') and controls == frames):
            return width, height
        else:
            raise HistoryUnavailable('preview_unavailable')
        previous = kind
        at = end
    raise HistoryUnavailable('preview_unavailable')


def _is_apng(decoded):
    if len(decoded) < 45:
        return False
    at = 45 + int.from_bytes(decoded[33:37], 'big') if decoded[37:41] == b'PLTE' else 33
    return decoded[at + 4:at + 8] == b'acTL'


def _image_path(value):
    return (isinstance(value, str) and 0 < len(value) <= 2000
            and value.startswith(('/', '~/')) and not re.search(r'[\x00-\x1f\x7f]', value))


def _decode_png_payload(raw, *, width_key='width', height_key='height'):
    """Validate strict ASCII base64 PNG bytes, CRC chunks, dimensions, and limits."""
    data = raw.get('data')
    if not isinstance(data, str) or not data.isascii():
        raise HistoryUnavailable('preview_unavailable')
    if len(data) > MAX_PREVIEW_PNG * 4 // 3 + 4:
        raise HistoryUnavailable('preview_too_large')
    try:
        decoded = base64.b64decode(data, validate=True)
    except ValueError:
        raise HistoryUnavailable('preview_unavailable') from None
    if len(decoded) > MAX_PREVIEW_PNG:
        raise HistoryUnavailable('preview_too_large')
    width, height = png_size(decoded)
    if (width, height) != (raw.get(width_key), raw.get(height_key)):
        raise HistoryUnavailable('preview_unavailable')
    if width > MAX_PREVIEW_SIDE or height > MAX_PREVIEW_SIDE:
        raise HistoryUnavailable('preview_too_large')
    if width * height > MAX_PREVIEW_PIXELS:
        raise HistoryUnavailable('preview_pixel_limit')
    return decoded, width, height, base64.b64encode(decoded).decode('ascii')


def project_preview(raw, *, text_limit=MAX_PREVIEW_TEXT):
    """A bounded text start or a checked PNG. No path, MIME passthrough or HTML."""
    if not isinstance(raw, dict) or raw.get('ok') is not True:
        raise HistoryUnavailable('preview_unavailable')
    label = _label(raw.get('label'))
    notice = _label(raw.get('notice'))
    if raw.get('kind') == 'text' and raw.get('mime', 'text/plain') == 'text/plain' and isinstance(raw.get('text'), str):
        body, cut = _text(raw['text'], text_limit)
        return {'ok': True, 'kind': 'text', 'label': label, 'text': body, 'truncated': cut, 'notice': notice}
    if raw.get('kind') != 'image' or raw.get('mime') != 'image/png':
        raise HistoryUnavailable('preview_type_denied')
    decoded, width, height, encoded = _decode_png_payload(raw)
    out = {'ok': True, 'kind': 'image', 'label': label, 'width': width, 'height': height,
           'data': encoded, 'notice': notice}
    version = raw.get('image_version')
    if isinstance(version, str) and re.fullmatch(r'[0-9a-f]{64}\Z', version):
        out['image_version'] = version
    orig_w, orig_h = raw.get('orig_width'), raw.get('orig_height')
    if type(orig_w) is int and type(orig_h) is int and 1 <= orig_w <= 16384 and 1 <= orig_h <= 16384:
        out['orig_width'], out['orig_height'] = orig_w, orig_h
    if raw.get('animated') is True or _is_apng(decoded):
        out['animated'] = True
    return out


def thumbnail_preview(preview, *, resize=True):
    """Shrink only an already checked PNG; the upstream reference still grants it."""
    if preview.get('kind') != 'image':
        raise HistoryUnavailable('preview_type_denied')
    if _is_apng(base64.b64decode(preview['data'][:1096])):
        raise HistoryUnavailable('preview_type_denied')
    if not resize:
        return preview
    try:
        from PIL import Image
    except ImportError:
        return preview
    try:
        with Image.open(io.BytesIO(base64.b64decode(preview['data']))) as source:
            source.thumbnail((THUMBNAIL_SIDE, THUMBNAIL_SIDE))
            # A fresh image drops even metadata synthesized by the decoder.
            clean = Image.new('RGBA', source.size)
            clean.paste(source.convert('RGBA'))
            output = io.BytesIO()
            clean.save(output, format='PNG')
            width, height = clean.size
        return project_preview(dict(preview, mime='image/png', width=width, height=height,
                                    data=base64.b64encode(output.getvalue()).decode('ascii')))
    except (OSError, ValueError, SyntaxError):
        raise HistoryUnavailable('preview_unavailable') from None


class HistoryClient:
    """Fixed loopback GET to cockpit; no redirects, proxy env or retries."""
    def __init__(self, port, *, clock=time.monotonic):
        if type(port) is not int or not 1 <= port <= 65535:
            raise ValueError('history_port')
        self.port, self.clock = port, clock
        # An open Reader keeps old rows for hours, so page tokens and row IDs
        # are bounded by count, not time: the least recently served go first.
        # An ID only names something; the relay admits the owner and cockpit
        # rechecks the agent, record and file on every read. The reverse index
        # means issuing never walks a whole table.
        self._tokens = OrderedDict()
        self._token_keys = {}
        self._refs = OrderedDict()
        self._ref_keys = {}
        # Documents and media have a separate bounded table and a fixed
        # lifetime. Only cockpit can authorize a new upstream grant.
        self._document_refs = OrderedDict()
        self._document_keys = {}
        self._document_labels = {}
        self._lock = threading.Lock()

    def page(self, name, token=None, *, details=False):
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise HistoryUnavailable('invalid_agent')
        before = None
        if token is not None:
            with self._lock:
                self._expire()
                entry = self._tokens.get(token) if isinstance(token, str) and TOKEN.fullmatch(token) else None
            if entry is None or entry[0] != name:
                raise LookupError('page_expired')
            before = entry[1]
        query = {'agent': name, 'limit': str(PAGE_EVENTS)}
        forward = before is not None and before.startswith(FORWARD)
        if before is not None:
            query['after' if forward else 'before'] = before.removeprefix(FORWARD)
        encoded_query = urlencode(query)
        status, raw = self._get('/telemetry/conversation?' + encoded_query)
        if status != 200:
            error = raw.get('error') if isinstance(raw, dict) else None
            raise HistoryUnavailable(error if isinstance(error, str) else 'history_unavailable',
                                     raw.get('reason_code', '') if isinstance(raw, dict) else '')
        events, older, limited, omitted = project_page(
            raw, lambda ref: self._issue_ref(name, ref),
            (lambda ref: self._issue_ref(name, ref, kind='diff')) if details else None,
            issue_detail=(lambda ref: self._issue_ref(name, ref, kind='detail')) if details else None)
        # Trade a few preview bytes for a stable handle. Never cache the full
        # reply or displace older rows from the bounded polling response.
        replies = {e['id']: e for e in events if e['kind'] == 'text' and e['role'] == 'assistant'
                   and e['truncated'] and e.get('variant') != 'update'}
        if replies:
            for row in raw['events'][-200:]:
                if not isinstance(row, dict) or not isinstance(row.get('id'), str):
                    continue
                event = replies.get(row['id'])
                if event and not row.get('truncated') and isinstance(row.get('text'), str):
                    digest = hashlib.sha256(row['text'].encode('utf-8', 'replace')).digest()
                    event['reply_ref'] = self._issue_ref(name, ('reply', encoded_query, row['id'], digest))
                    event['text'] = event['text'][:-48]
        issued = self._issue_token(name, older) if older is not None else None
        provider = raw.get('provider') if raw.get('provider') in {'codex', 'claude', 'dsh', 'hermes', 'antigravity'} else ''
        result = {'ok': True, 'agent': name, 'provider': provider, 'events': events,
                  'older': issued, 'limited': limited, 'omitted': omitted,
                  'tail_only': raw.get('mode') == 'fresh_tail'}
        if forward:
            after = raw.get('after') if raw.get('has_newer') is True else None
            result['newer'] = (self._issue_token(name, FORWARD + after)
                               if isinstance(after, str) and UPSTREAM_CURSOR.fullmatch(after) else None)
            # A page over the byte limit loses its first messages. Mark that place.
            result['omitted'] = omitted or older is not None and older != raw.get('before')
        # The page is at most MAX_PAGE_BYTES and the envelope a few hundred
        # bytes; refuse rather than trim if that ever stops holding.
        if len(encode(result)) > MAX_WIRE_BYTES:
            raise HistoryUnavailable('record_too_large')
        return result

    def find_all(self, words, next=None):
        """Search every recorded conversation of this computer. A hit names its record, never a path."""
        status, raw = self._get('/telemetry/conversation/find-all', body={'words': words, **({'next': next} if next else {})}, limit=MAX_PAGE_BYTES)
        if status != 200 or not isinstance(raw.get('hits'), list):
            error = raw.get('error') if isinstance(raw, dict) else None
            raise HistoryUnavailable(error if isinstance(error, str) else 'history_unavailable')
        hits = []
        for hit in raw['hits'][:100]:
            if (not isinstance(hit, dict) or not isinstance(hit.get('agent'), str) or not NAME.fullmatch(hit['agent'])
                    or hit.get('kind') not in ('user', 'agent', 'mail') or type(hit.get('ts')) not in (int, float)):
                continue
            record = hit.get('record')
            hits.append({'id': _label(hit.get('id'), 80), 'ts': hit['ts'], 'agent': hit['agent'], 'harness': _label(hit.get('harness'), 20),
                         'kind': hit['kind'], 'excerpt': _excerpt(hit.get('excerpt')), 'live': hit.get('live') is True,
                         'record': record if isinstance(record, str) and RECORD.fullmatch(record) else None})
        count = lambda key: raw[key] if type(raw.get(key)) is int else 0
        place = raw.get('next')
        return {'ok': True, 'hits': hits, 'next': place if isinstance(place, str) and len(place) <= 100 else None,
                'back': raw['back'] if type(raw.get('back')) in (int, float) else None, 'unnamed': count('unnamed'), 'unread': count('unread')}

    def find(self, name, words, page=None):
        """Search the bound record. Each hit has a page that ends with it and the page after it."""
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise HistoryUnavailable('invalid_agent')
        body = {'agent': name, 'words': words}
        if not isinstance(words, str) or not 1 <= len(words) <= 200:
            raise HistoryUnavailable('invalid_cursor')
        if page is not None:
            with self._lock:
                entry = self._tokens.get(page) if isinstance(page, str) and TOKEN.fullmatch(page) else None
            if entry is None or entry[0] != name:
                raise LookupError('page_expired')
            body['before'] = entry[1]
        status, raw = self._get('/telemetry/conversation/find', body=body, limit=MAX_WIRE_BYTES)
        if status != 200 or not isinstance(raw.get('hits'), list):
            error = raw.get('error') if isinstance(raw, dict) else None
            raise HistoryUnavailable(error if isinstance(error, str) else 'history_unavailable')
        hits = []
        for hit in raw['hits'][:200]:
            if (not isinstance(hit, dict) or not isinstance(hit.get('id'), str) or not hit['id'].isascii()
                    or not 1 <= len(hit['id']) <= 160 or hit.get('role') not in ('user', 'assistant')):
                continue
            item = {'id': hit['id'], 'role': hit['role'], 'ts': _label(hit.get('ts'), 40), 'excerpt': _excerpt(hit.get('excerpt'))}
            if hit.get('sender'):
                item['sender'] = _label(hit['sender'])
            if isinstance(hit.get('to'), list):
                item['to'] = [_label(to) for to in hit['to'][:24] if isinstance(to, str)]
            cursor = hit.get('cursor_after')
            if isinstance(cursor, str) and UPSTREAM_CURSOR.fullmatch(cursor):
                item.update(page=self._issue_token(name, cursor), next=self._issue_token(name, FORWARD + cursor))
            hits.append(item)
        before = raw.get('before')
        return {'ok': True, 'agent': name, 'hits': hits, 'read': raw['read'] if type(raw.get('read')) is int else 0,
                'before': self._issue_token(name, before) if isinstance(before, str) and UPSTREAM_CURSOR.fullmatch(before) else None,
                'since': _label(raw.get('since'), 40), 'limited': raw.get('limited') is True, 'blocked': raw.get('blocked') is True}

    def probe_paths(self, name, texts):
        """Link candidates from literal text; only existence is disclosed."""
        if (not isinstance(name, str) or not NAME.fullmatch(name)
                or not isinstance(texts, list) or not 1 <= len(texts) <= 32
                or any(not isinstance(text, str) or not 0 < len(text) <= 2000
                       or re.search(r'[\x00-\x1f\x7f]', text) for text in texts)
                or sum(map(len, texts)) > 32768):
            raise HistoryUnavailable('preview_path_denied')
        status, raw = self._get('/telemetry/conversation/path-probe', body={'texts': texts},
                                limit=256 * 1024)
        paths = (raw.get('paths') if status == 200 and isinstance(raw, dict)
                 and raw.get('ok') is True else None)
        if not isinstance(paths, list) or len(paths) != len(texts):
            raise HistoryUnavailable('preview_unavailable')
        result = []
        for text, item in zip(texts, paths):
            if item is None:
                result.append(None)
                continue
            shown, path = (item.get('shown'), item.get('path')) if isinstance(item, dict) else (None, None)
            if (not isinstance(shown, str) or not isinstance(path, str) or not shown
                    or not text.startswith(shown) or not path.startswith('/')
                    or len(shown) > 2000 or len(path) > 4096
                    or re.search(r'[\x00-\x1f\x7f]', shown + path)):
                raise HistoryUnavailable('preview_unavailable')
            result.append({'shown': shown, 'path': path})
        return {'ok': True, 'paths': result}

    def path(self, name, value, *, sticker_key=None, event=None):
        """Preview one literal local path through cockpit's clicked-path policy."""
        if (not isinstance(name, str) or not NAME.fullmatch(name)
                or not isinstance(value, str) or not 0 < len(value) <= 2000
                or not value.startswith(('/', '~/')) or re.search(r'[\x00-\x1f\x7f]', value)):
            raise HistoryUnavailable('preview_path_denied')
        route = '/telemetry/conversation/path-image'
        if event is not None:
            if not isinstance(event, str) or not 1 <= len(event) <= 160 or not event.isascii():
                raise HistoryUnavailable('invalid_query')
            status, raw = self._get(route + '?mobile=1', body={'name': name, 'path': value, 'event': event},
                                    limit=4096, too_large='preview_too_large')
            self._require_preview(status, raw)
            token = raw.get('ref')
            if not isinstance(token, str) or not COCKPIT_REF.fullmatch(token):
                raise HistoryUnavailable('preview_type_denied')
            return {'ok': True, 'ref': self._issue_ref(name, token)}
        limits = dict(limit=MAX_PREVIEW_UPSTREAM, too_large='preview_too_large')
        status, raw = self._get(route + '?mobile=1', body={'name': name, 'path': value}, **limits)
        # Only retry an unsupported query. Desktop grants cannot be used on mobile.
        if status != 400 or not isinstance(raw, dict) or raw.get('error') != 'invalid_query':
            self._require_preview(status, raw)
            if sticker_key is None and isinstance(raw, dict) and raw.get('kind') in ('pdf', 'video'):
                raise HistoryUnavailable('preview_type_denied')
            return self._project_file(name, raw, sticker_key=sticker_key)
        status, raw = self._get(route, body={'path': value}, **limits)
        self._require_preview(status, raw)
        if sticker_key is None and isinstance(raw, dict) and raw.get('kind') in ('pdf', 'video'):
            raise HistoryUnavailable('preview_type_denied')
        return self._project_file(name, raw, issue_document=False, sticker_key=sticker_key)

    def html_document(self, name, ref, image=None):
        """Read only a recorded HTML file or one of its cockpit-checked images."""
        token = self._resolve_ref(name, ref, 'preview')
        if not isinstance(token, str):
            raise HistoryUnavailable('preview_type_denied')
        body = {'ref': token}
        if image is not None:
            # Relay URLs reject percent escapes, including non-ASCII file names.
            try:
                if not 0 < len(image) <= 3200:
                    raise ValueError
                body['image'] = bytes.fromhex(image).decode()
            except ValueError:
                raise HistoryUnavailable('invalid_query') from None
        status, raw = self._get('/telemetry/conversation/html-document', body=body,
                                limit=MAX_HTML_UPSTREAM, too_large='preview_too_large')
        if status == 404 and image is None:
            # Validate the same grant and size with the published read-only API.
            self.preview(name, ref, html=True)
            return {'ok': False, 'error': 'html_update_required'}
        self._require_preview(status, raw)
        if image is not None:
            if not isinstance(raw.get('png'), str) or len(raw['png']) > 12 * 1024 * 1024:
                raise HistoryUnavailable('preview_type_denied')
            return {'ok': True, 'png': raw['png']}
        if (raw.get('kind') != 'html' or raw.get('mime') != 'text/html'
                or not isinstance(raw.get('text'), str) or not _document_path(raw.get('document_path'))):
            raise HistoryUnavailable('preview_type_denied')
        if len(raw['text'].encode()) > MAX_HTML_BYTES:
            raise HistoryUnavailable('preview_too_large')
        return {k: raw[k] for k in ('ok', 'kind', 'text', 'document_path')}

    def preview(self, name, ref, *, thumbnail=False, html=False):
        """One previewable file named by an ID this reader issued for ``name``."""
        cockpit_ref = self._resolve_ref(name, ref, 'preview')
        if isinstance(cockpit_ref, tuple):
            if html:
                raise HistoryUnavailable('preview_type_denied')
            if cockpit_ref[0] == 'reply':
                _, query, event_id, digest = cockpit_ref
                status, page = self._get('/telemetry/conversation?' + query)
                if status == 200 and isinstance(page, dict) and page.get('ok') is True and isinstance(page.get('events'), list):
                    for row in page['events'][-200:]:
                        if (isinstance(row, dict) and row.get('id') == event_id and row.get('kind') == 'text'
                                and row.get('role') == 'assistant' and not row.get('truncated')
                                and row.get('variant') != 'update' and isinstance(row.get('text'), str)):
                            text, cut = _text(row['text'], 256 * 1024)
                            if not cut and hashlib.sha256(text.encode()).digest() == digest:
                                return dict(ok=True, kind='reply', text=text)
                raise LookupError('preview_expired')
            if cockpit_ref[0] == 'expand':
                return self._sticker_grant(name, cockpit_ref)
            if cockpit_ref[0] == 'full':
                grant = self._sticker_grant(name, cockpit_ref)
                path = grant['document_path']
                preview = self._sticker_file(name, cockpit_ref[1], path)
                return dict(preview, document_path=path)
            key = cockpit_ref[1]
            value = self.sticker_file(key)
            preview = self._sticker_file(name, key, value)
            if getattr(self, 'sticker_sender', None) and _document_path(value):
                preview['expand'] = self._issue_ref(name, ('expand', key, value))
            return preview
        route = '/telemetry/conversation/preview?'
        query = {'ref': cockpit_ref, 'mobile': '1'}
        if thumbnail:
            query['thumbnail'] = '1'
        if html:
            query['html'] = '1'
        limit = MAX_HTML_UPSTREAM if html else MAX_PREVIEW_UPSTREAM
        status, raw = self._get(route + urlencode(query),
                                limit=limit, too_large='preview_too_large')
        legacy = status == 400 and isinstance(raw, dict) and raw.get('error') == 'invalid_query'
        if legacy and not html:
            # Older bridge versions only accept the reference here.
            status, raw = self._get(route + urlencode({'ref': cockpit_ref}),
                                    limit=MAX_PREVIEW_UPSTREAM, too_large='preview_too_large')
        self._require_preview(status, raw)
        if html:
            if raw.get('kind') != 'html' or raw.get('mime') != 'text/html' or not isinstance(raw.get('text'), str):
                raise HistoryUnavailable('preview_type_denied')
            body = raw['text'].encode('utf-8')
            if len(body) > MAX_HTML_BYTES:
                raise HistoryUnavailable('preview_too_large')
            return body
        preview = self._project_file(name, raw, documents=not thumbnail and not legacy)
        if thumbnail and preview.get('kind') in ('pdf', 'video'):
            raise HistoryUnavailable('preview_type_denied')
        return thumbnail_preview(preview, resize=legacy) if thumbnail else preview

    def sticker_ref(self, name, key):
        """Name one pending sticker's file without revealing its path in the deck."""
        return self._issue_ref(name, ('sticker', key))

    def _sticker_grant(self, name, ticket):
        _, key, path = ticket[:3]
        try:
            row = self.sticker_sender(key)
        except (OSError, ValueError, http.client.HTTPException):
            raise HistoryUnavailable('preview_unavailable') from None
        if row.get('status') != 200 or row.get('name') != name or row.get('file') != path:
            raise LookupError('preview_expired')
        proof = _origin(row)
        full = ('full', row.get('reopen', key), path, key, proof.get('image_origin'))
        return dict(ok=True, document_path=path, ref=self._issue_ref(name, full), **proof,
                    mail_agent_id=row['mail_agent_id'],
                    mail_instance_id=row['mail_instance_id'])

    def _sticker_file(self, name, key, value):
        """Read only the pending attachment or the exact file previously expanded."""
        if not value:
            raise LookupError('preview_expired')
        if not os.path.isfile(value):
            raise HistoryUnavailable('preview_not_found')
        if value.lower().endswith(('.html', '.htm')):
            # Only the ledger names the file. No directory, linked image or document grant.
            if not _document_path(value) or os.path.islink(value):
                raise HistoryUnavailable('preview_path_denied')
            try:
                with open(value, 'rb', opener=lambda p, flags: os.open(p, flags | getattr(os, 'O_NOFOLLOW', 0))) as stream:
                    info = os.fstat(stream.fileno())
                    # Match cockpit's open_file: regular files with a single link.
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                        raise HistoryUnavailable('preview_type_denied')
                    data = stream.read(MAX_HTML_BYTES + 1)
                if len(data) > MAX_HTML_BYTES:
                    raise HistoryUnavailable('preview_too_large')
                if re.search(rb'[\x00-\x08\x0b\x0c\x0e-\x1f]', data):
                    raise HistoryUnavailable('preview_not_text')
                if self.sticker_file(key) != value:
                    raise LookupError('preview_expired')
                return dict(ok=True, kind='html', text=data.decode('utf-8'))
            except UnicodeError:
                raise HistoryUnavailable('preview_not_text') from None
            except OSError:
                raise HistoryUnavailable('preview_unavailable') from None
        if value.lower().endswith(('.docx', '.pptx', '.xlsx', '.obj', '.stl')):
            # Cockpit forwards this exact read-only lookup to the dashboard.
            body = encode(dict(action='file', key=key))
            proof = self.sticker_proof('POST', '/api/mobile-stickers', body=body)
            status, raw = self._get('/telemetry/conversation/path-image?mobile=1',
                                    body=dict(sticker=key, proof=proof),
                                    limit=MAX_PREVIEW_UPSTREAM, too_large='preview_too_large')
            if status == 400 and isinstance(raw, dict) and raw.get('error') == 'invalid_query':
                raise HistoryUnavailable('preview_type_denied')
            self._require_preview(status, raw)
            if raw.get('kind') not in ('pdf', 'workbook', 'mesh'):
                raise HistoryUnavailable('preview_type_denied')
            if self.sticker_file(key) != value:
                raise LookupError('preview_expired')
            # Only the PDF issues a second reference. Keep it tied to this sticker.
            preview = self._project_file(name, raw, sticker_key=key if raw['kind']=='pdf' else None)
            preview.pop('document_path', None)
            return preview
        try:
            preview = self.path(name, value, sticker_key=key)
            # Note links and quotes need the path, which this view never sends.
            preview.pop('document', None)
            preview.pop('document_path', None)
            return preview
        except LookupError:
            # The sender's session ended. Read the file without its folder links.
            status, raw = self._get('/telemetry/conversation/path-image?mobile=1', body={'path': value},
                                    limit=MAX_PREVIEW_UPSTREAM, too_large='preview_too_large')
            if status == 400 and isinstance(raw, dict) and raw.get('error') == 'invalid_query':
                # Older cockpits require name with mobile=1; retry the legacy path.
                status, raw = self._get('/telemetry/conversation/path-image', body={'path': value},
                                        limit=MAX_PREVIEW_UPSTREAM, too_large='preview_too_large')
            self._require_preview(status, raw)
            return self._project_file(name, raw, documents=False, sticker_key=key)

    @staticmethod
    def _require_preview(status, raw):
        if status == 200 and isinstance(raw, dict) and raw.get('ok') is True:
            return
        error = raw.get('error') if isinstance(raw, dict) else None
        if error == 'reference_expired':
            raise LookupError('preview_expired')
        if error == 'record_too_large':
            raise HistoryUnavailable('preview_too_large')
        known = isinstance(error, str) and error in ERRORS and error != 'history_unavailable'
        raise HistoryUnavailable(error if known else 'preview_unavailable')

    def _project_file(self, name, raw, *, documents=True, issue_document=True, sticker_key=None):
        if raw.get('kind') == 'mesh':
            data = raw.get('data')
            if (not documents or sticker_key is not None or not _document_path(raw.get('document_path'))
                    or raw.get('format') not in ('stl','obj') or not isinstance(raw.get('mesh_version'),str)
                    or not re.fullmatch('[0-9a-f]{64}',raw['mesh_version']) or not isinstance(data,str)):
                raise HistoryUnavailable('preview_type_denied')
            if len(data)>MAX_PREVIEW_PNG*4//3+4:
                raise HistoryUnavailable('preview_too_large')
            try:
                length=len(base64.b64decode(data, validate=True))
            except ValueError:
                raise HistoryUnavailable('preview_type_denied') from None
            if length>MAX_PREVIEW_PNG:
                raise HistoryUnavailable('preview_too_large')
            return dict(ok=True,kind='mesh',format=raw['format'],mesh_version=raw['mesh_version'],
                        document_path=raw['document_path'],data=data,label=_label(raw.get('label')))
        if raw.get('kind') == 'workbook' and documents and not sticker_key:
            if not isinstance(raw.get('sheets'), list) or not _document_path(raw.get('document_path')):
                raise HistoryUnavailable('preview_type_denied')
            return {k:raw.get(k) for k in ('ok','kind','label','sheets','pending','document_path','version')}
        if raw.get('kind') in ('pdf', 'video'):
            kind, mime, token = raw['kind'], raw.get('mime'), raw.get('media')
            if mime not in DOCUMENT_FILE_TYPES[kind] or not isinstance(token, str) or not COCKPIT_REF.fullmatch(token):
                raise HistoryUnavailable('preview_type_denied')
            label = _label(raw.get('label'))
            target = (token, kind, sticker_key) if sticker_key is not None else (token, kind)
            ref = self._issue_ref(name, target, kind='document-media')
            with self._lock:
                self._document_labels[ref] = label
            preview = {'ok': True, 'kind': kind, 'label': label, 'mime': mime, 'media_ref': ref}
        else:
            token = raw.get('document')
            scoped = (documents and raw.get('kind') == 'text' and isinstance(token, str)
                      and COCKPIT_REF.fullmatch(token))
            preview = project_preview(raw, text_limit=MAX_DOCUMENT_TEXT if scoped else MAX_PREVIEW_TEXT)
            if scoped and issue_document:
                preview['document'] = self._issue_ref(name, token, kind='document')
        path = raw.get('document_path')
        if documents and sticker_key is None and _document_path(path):
            preview['document_path'] = path
        return preview

    def _document_request(self, token, request):
        status, raw = self._get('/telemetry/conversation/markdown-note?mobile=1',
                                body={'document': token, **request}, limit=MAX_PREVIEW_UPSTREAM,
                                too_large='preview_too_large')
        self._require_preview(status, raw)
        return raw

    def _document_links(self, token, links):
        # Older Cockpits accept Wiki strings only. Keep relative requests
        # separate so one unsupported group cannot disable the other.
        available = [False] * len(links)
        complete = False
        failure = None
        for kind in (str, dict):
            positions = [index for index, link in enumerate(links) if isinstance(link, kind)]
            if not positions:
                continue
            try:
                raw = self._document_request(token, {'links': [links[index] for index in positions]})
                found = raw.get('available')
                if (not isinstance(found, list) or len(found) != len(positions)
                        or any(type(value) is not bool for value in found)):
                    raise HistoryUnavailable('preview_unavailable')
            except (HistoryUnavailable, LookupError) as exc:
                failure = exc
                continue
            complete = True
            for index, value in zip(positions, found):
                available[index] = value
        if not complete:
            raise failure or HistoryUnavailable('preview_unavailable')
        return {'ok': True, 'available': available}

    def document(self, name, reference, request):
        token = self._resolve_ref(name, reference, 'document')
        if 'links' in request:
            return self._document_links(token, request['links'])
        raw = self._document_request(token, request)
        if 'media' in request and raw.get('kind') != request['media']:
            raise HistoryUnavailable('preview_type_denied')
        return self._project_file(name, raw)

    def pasted(self, body, image):
        _paste_request(body, image)
        route = 'pasted-image' if image else 'ink'
        try:
            status, value = self._get('/telemetry/conversation/' + route + '?mobile=1',
                                      body=body, limit=14000000 if image else 1000000)
            if not isinstance(value, dict):
                raise ValueError
            if status in (404, 405) or (body['action'] == 'join' and (
                    status == 400 and 'error' not in value or status == 200 and 'pasted' not in value)):
                return 501, {'ok': False, 'error': 'unsupported'}
            if status == 200:
                _paste_response(body, value)
                return status, value
            code = value.get('error')
            if value.get('ok') is False and code in _PASTE_ERRORS.get(status, ()):
                return status, {'ok': False, 'error': code}
        except (HistoryUnavailable, ValueError, TypeError, LookupError, RecursionError):
            pass
        return 503, {'ok': False, 'error': 'unavailable'}

    def ink(self, name, body):
        if body.get('action') == 'join':
            target = body['target']
            if set(target) == {'ref', 'version'}:
                target['ref'] = self._resolve_ref(name, target['ref'], 'preview')
                if not isinstance(target['ref'], str):
                    raise ValueError
            elif set(target) == {'media', 'version'}:
                token, kind, *extra = self._resolve_ref(name, target['media'], 'document-media')
                if kind != 'pdf' or extra:
                    raise ValueError
                target['media'] = token
            elif set(target) != {'path', 'version'} or not _image_path(target['path']):
                raise ValueError
        status, result = self._get('/telemetry/conversation/ink?mobile=1', body=body, limit=1000000)
        if status != 200 or result.get('ok') is not True:
            raise ValueError
        return result

    def _check_sticker_image(self, ticket):
        if len(ticket) != 5 or not ticket[4]:
            raise HistoryUnavailable('sticker_closed')
        try:
            row = self.sticker_image_check(ticket[3])
        except (AttributeError, OSError, ValueError, http.client.HTTPException):
            raise HistoryUnavailable('preview_unavailable') from None
        if row.get('status') != 200 or row.get('image_origin') != ticket[4]:
            raise HistoryUnavailable('sticker_closed')

    def image_region(self, name, payload):
        """Proxy an image-region verify or crop request with strict PNG/allow-list checks."""
        upstream = dict(payload)
        sticker = None
        expected = upstream.get('image_version')
        if not isinstance(expected, str) or not re.fullmatch(r'[0-9a-f]{64}\Z', expected):
            raise HistoryUnavailable('invalid_reference')
        if 'ref' in upstream:
            resolved = self._resolve_ref(name, upstream['ref'], 'preview', crop=True)
            if isinstance(resolved, tuple) and resolved[0] == 'full':
                sticker = resolved
                self._check_sticker_image(sticker)
                upstream['path'] = sticker[2]
                del upstream['ref']
            elif not isinstance(resolved, str) or not COCKPIT_REF.fullmatch(resolved):
                raise HistoryUnavailable('invalid_reference')
            else:
                upstream['ref'] = resolved
        if 'document' in upstream:
            upstream['document'] = self._resolve_ref(name, upstream['document'], 'document', crop=True)
        if 'path' in upstream:
            if not _image_path(upstream['path']):
                raise HistoryUnavailable('invalid_reference')
            upstream['name'] = name
        status, raw = self._get('/telemetry/conversation/image-region?mobile=1',
                                body=upstream, limit=MAX_PREVIEW_UPSTREAM, too_large='preview_too_large')
        if sticker:
            self._check_sticker_image(sticker)
        if status == 200 and isinstance(raw, dict) and raw.get('ok') is True:
            if upstream.get('box') is None:
                return {'ok': True}
            if raw.get('kind') != 'image-crop' or raw.get('mime') != 'image/png':
                raise HistoryUnavailable('preview_unavailable')
            if raw.get('image_version') != expected:
                raise HistoryUnavailable('preview_changed')
            _, cw, ch, encoded = _decode_png_payload(raw, width_key='crop_width', height_key='crop_height')
            pixels = raw.get('pixels')
            orig_w, orig_h = raw.get('orig_width'), raw.get('orig_height')
            if (not isinstance(pixels, list) or len(pixels) != 4
                    or type(orig_w) is not int or type(orig_h) is not int or orig_w <= 0 or orig_h <= 0
                    or any(type(v) is not int for v in pixels)):
                raise HistoryUnavailable('preview_unavailable')
            return {'ok': True, 'kind': 'image-crop', 'mime': 'image/png', 'data': encoded,
                    'crop_width': cw, 'crop_height': ch, 'pixels': list(pixels),
                    'orig_width': orig_w, 'orig_height': orig_h, 'image_version': expected}
        error = raw.get('error') if isinstance(raw, dict) else None
        if status in (400, 410) and isinstance(raw, dict) and raw.get('code') == 'reference_expired':
            raise ReferenceExpired(status)
        raise HistoryUnavailable(error if isinstance(error, str) and error in ERRORS else 'preview_unavailable')

    def document_media_label(self, name, ref):
        with self._lock:
            self._expire()
            entry = self._document_refs.get(ref) if isinstance(ref, str) and TOKEN.fullmatch(ref) else None
            if entry is None or entry[0] != name or entry[1][0] != 'document-media':
                return ''
            return self._document_labels.get(ref, '')

    def document_stream(self, name, ref, method, range_header, *, peer=False):
        resolved = self._resolve_ref(name, ref, 'document-media')
        token, kind = resolved[0], resolved[1]
        if len(resolved) > 2 and not self.sticker_file(resolved[2]):
            raise LookupError('preview_expired')
        path = '/telemetry/conversation/markdown-media?' + urlencode({'media': token})
        # The peer bridge buffers a complete answer. Native players normally
        # ask for bytes=0- and continue from the end of each short 206.
        if peer and method == 'GET' and kind == 'video' and range_header:
            match = re.fullmatch(r'bytes=([0-9]{1,19})-([0-9]{0,19})', range_header)
            if match:
                start, end = match.groups()
                last = int(start) + 1024 * 1024 - 1
                if not end or int(end) > last:
                    range_header = f'bytes={start}-{last}'
        return self._document_binary(path, kind, method, range_header)

    @contextmanager
    def _document_binary(self, path, kind, method, range_header):
        con = http.client.HTTPConnection('127.0.0.1', self.port, timeout=UPSTREAM_TIMEOUT)
        started = time.monotonic()
        reason = 'unavailable'
        headers_ready = False
        try:
            headers = {'Host': f'127.0.0.1:{self.port}', 'Connection': 'close'}
            if range_header:
                headers['Range'] = range_header
            con.request(method, path, headers=headers)
            response = con.getresponse()
            reason = f'http_{response.status}' if response.status >= 400 else 'invalid_response'
            mime = response.getheader('Content-Type', '').split(';')[0].strip().lower()
            if response.status == 400:
                error = response.getheader('X-Orrery-Preview-Error')
                self._require_preview(400, {'error': error})
            length = response.getheader('Content-Length', '')
            content_range = response.getheader('Content-Range', '')
            if (response.status not in (200, 206, 416) or not re.fullmatch(r'[0-9]{1,19}', length)
                    or response.getheader('Content-Encoding', 'identity').lower() != 'identity'):
                raise HistoryUnavailable('preview_unavailable')
            size = int(length)
            if response.status == 416:
                if size != 0 or not re.fullmatch(r'bytes \*/[0-9]{1,19}', content_range):
                    raise HistoryUnavailable('preview_unavailable')
                mime = 'application/octet-stream'
            else:
                if mime not in DOCUMENT_FILE_TYPES[kind]:
                    raise HistoryUnavailable('preview_type_denied')
                if response.status == 206:
                    match = re.fullmatch(r'bytes ([0-9]{1,19})-([0-9]{1,19})/([0-9]{1,19})', content_range)
                    if not match:
                        raise HistoryUnavailable('preview_unavailable')
                    start, end, total = map(int, match.groups())
                    if end < start or end >= total or size != end - start + 1:
                        raise HistoryUnavailable('preview_unavailable')
            # Measure availability of the response, independent of how long
            # the phone takes to consume a streamed file.
            log_cockpit_read(path, started)
            headers_ready = True
            yield response, mime, size
        except (OSError, http.client.HTTPException) as exc:
            reason = 'timeout' if isinstance(exc, TimeoutError) else 'connection'
            raise HistoryUnavailable('preview_unavailable') from None
        finally:
            con.close()
            if not headers_ready:
                log_cockpit_read(path, started, reason)

    def diff(self, name, ref):
        return self._step_detail(name, ref, 'diff', MAX_DIFF_BYTES, project_diff)

    def detail(self, name, ref):
        return self._step_detail(name, ref, 'detail', MAX_DETAIL_UPSTREAM, project_command)

    def _step_detail(self, name, ref, kind, limit, project):
        cockpit_ref = self._resolve_ref(name, ref, kind)
        status, raw = self._get(f'/telemetry/conversation/{kind}?' + urlencode({'ref': cockpit_ref, 'mobile': '1'}),
                                limit=limit, too_large=kind + '_too_large')
        if status == 200 and isinstance(raw, dict) and raw.get('ok') is True:
            return project(raw)
        error = raw.get('error') if isinstance(raw, dict) else None
        if error == 'reference_expired':
            raise LookupError(kind + '_expired')
        if error in ('record_too_large', kind + '_too_large'):
            raise HistoryUnavailable(kind + '_too_large')
        if error in ('history_changed', kind + '_changed', 'preview_changed'):
            raise HistoryUnavailable(kind + '_changed')
        raise HistoryUnavailable(kind + '_unavailable')

    def _resolve_ref(self, name, ref, kind, *, crop=False):
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise HistoryUnavailable('invalid_agent')
        documents = kind in {'document', 'document-media'}
        table = self._document_refs if documents else self._refs
        with self._lock:
            self._expire()
            entry = table.get(ref) if isinstance(ref, str) and TOKEN.fullmatch(ref) else None
            if crop and entry is None and isinstance(ref, str) and TOKEN.fullmatch(ref):
                raise ReferenceExpired(410)
            if entry is None or entry[0] != name or entry[1][0] != kind:
                if crop:
                    raise HistoryUnavailable('invalid_reference')
                raise LookupError(kind + '_expired')
        return entry[1][1]

    def _issue_ref(self, name, cockpit_ref, *, kind='preview'):
        """One phone ID per (agent, kind, cockpit reference), like page tokens."""
        if kind in {'document', 'document-media'}:
            return self._issue(self._document_refs, self._document_keys, MAX_DOCUMENT_REFS,
                               name, (kind, cockpit_ref), seconds=DOCUMENT_SECONDS)
        return self._issue(self._refs, self._ref_keys, MAX_REFS, name, (kind, cockpit_ref))

    def _issue_token(self, name, cursor):
        """One token per (agent, cursor). Polling the same latest page reuses
        it, so the table does not grow with every poll."""
        return self._issue(self._tokens, self._token_keys, MAX_TOKENS, name, cursor)

    def _issue(self, table, keys, limit, name, value, *, seconds=None):
        with self._lock:
            self._expire()
            expires = None if seconds is None else self.clock() + seconds
            issued = keys.get((name, value))
            if issued is not None and seconds is not None:
                return issued
            if issued is None:
                issued = secrets.token_hex(16)
                keys[(name, value)] = issued
            table[issued] = (name, value, expires)
            table.move_to_end(issued)
            while len(table) > limit:
                old, (owner, kept, _) = table.popitem(last=False)
                keys.pop((owner, kept), None)
                if table is self._document_refs:
                    self._document_labels.pop(old, None)
            return issued

    def _expire(self):
        """Documents and media only; they stay in expiry order."""
        now, table = self.clock(), self._document_refs
        while table:
            key = next(iter(table))
            owner, kept, expires = table[key]
            if expires > now:
                break
            del table[key]
            self._document_keys.pop((owner, kept), None)
            self._document_labels.pop(key, None)

    def _get(self, path, *, limit=MAX_UPSTREAM_BYTES, too_large='history_unavailable', body=None):
        con = http.client.HTTPConnection('127.0.0.1', self.port, timeout=UPSTREAM_TIMEOUT)
        timer = None
        started = time.monotonic()
        deadline = started + UPSTREAM_TIMEOUT
        reason = 'unavailable'
        # Running out of time is its own code: waiting and retrying fixes it.
        late = threading.Event()
        try:
            con.connect()
            sock = con.sock
            def expire():
                late.set()
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            timer = threading.Timer(max(.001, deadline - time.monotonic()), expire)
            timer.daemon = True
            timer.start()
            # Originless loopback request to the fixed cockpit route. No phone
            # header, owner login or cookie is forwarded.
            headers = {'Host': f'127.0.0.1:{self.port}', 'Accept': 'application/json', 'Connection': 'close'}
            if body is None:
                con.request('GET', path, headers=headers)
            else:
                headers['Content-Type'] = 'application/json'
                con.request('POST', path, body=encode(body), headers=headers)
            response = con.getresponse()
            reason = f'http_{response.status}' if response.status != 200 else 'invalid_response'
            if (path == '/telemetry/conversation/html-document' and response.status == 404
                    and response.getheader('Content-Type', '').split(';')[0] == 'text/plain'
                    and response.read(32) == b'404: Not Found'):
                reason = None
                return 404, {}
            pasted = path == '/telemetry/conversation/pasted-image?mobile=1' or (
                path == '/telemetry/conversation/ink?mobile=1' and
                ('room' in body or 'pasted' in body.get('target', {})))
            if pasted and response.status in (404, 405):
                return response.status, {}
            if pasted and (response.getheader('Transfer-Encoding') is not None
                           or response.getheader('Content-Encoding') is not None
                           or len(response.headers.get_all('Content-Type', [])) != 1
                           or not response.getheader('Content-Length')):
                raise HistoryUnavailable('history_unavailable')
            allowed = {200, *_PASTE_ERRORS} if pasted else {200, 400, 409, 410, 502}
            if (response.status not in allowed
                    or response.getheader('Content-Type', '').split(';')[0].strip().lower() != 'application/json'
                    or response.getheader('Content-Encoding', 'identity').lower() != 'identity'):
                raise HistoryUnavailable('history_unavailable')
            length = response.getheader('Content-Length')
            if length is not None and not length.isdigit():
                raise HistoryUnavailable('history_unavailable')
            if length is not None and int(length) > limit:
                raise HistoryUnavailable(too_large)
            data = response.read(limit + 1)
            if len(data) > limit:
                raise HistoryUnavailable(too_large)
            # A body cut short by the deadline is slow, not malformed.
            if late.is_set() or time.monotonic() >= deadline:
                raise HistoryUnavailable('history_slow')
            # read(amt) returns a short body without complaint; a cut answer
            # is refused even when what arrived happens to parse.
            if length is not None and len(data) != int(length):
                raise HistoryUnavailable('history_unavailable')
            value = _paste_json(data.decode('utf-8')) if pasted else json.loads(data)
            if response.status == 200:
                reason = None
            return response.status, value
        except HistoryUnavailable as exc:
            if exc.code == 'history_slow':
                reason = 'timeout'
            raise
        except (OSError, http.client.HTTPException, ValueError, UnicodeError) as exc:
            timed_out = late.is_set() or time.monotonic() >= deadline
            if timed_out or isinstance(exc, TimeoutError):
                reason = 'timeout'
            elif isinstance(exc, OSError):
                reason = 'connection_refused' if isinstance(exc, ConnectionRefusedError) else 'connection'
            elif isinstance(exc, http.client.HTTPException):
                reason = 'protocol'
            raise HistoryUnavailable('history_slow' if timed_out else 'history_unavailable', closed=reason == 'connection_refused') from None
        finally:
            if timer is not None:
                timer.cancel()
            con.close()
            # A quiet pen subscription intentionally spends 11 s waiting.
            if path != '/telemetry/conversation/ink?mobile=1' or body.get('action') != 'wait':
                log_cockpit_read(path, started, reason)

_PASTE_ERRORS = {
    400: ('invalid_request',), 403: ('forbidden',),
    409: ('version_conflict', 'busy', 'already_sent'), 410: ('expired', 'removed'),
    413: ('image_limit', 'room_limit', 'store_limit', 'notes_limit'),
    422: ('image_invalid',), 501: ('unsupported',), 503: ('unavailable',),
}


def _paste_json(data):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError
        return result
    return json.loads(data, object_pairs_hook=unique)


def _require(ok):
    if not ok:
        raise ValueError


def _hex(value, size=48):
    return isinstance(value, str) and len(value) == size and re.fullmatch('[0-9a-f]+', value)


def _integer(value, minimum=1, maximum=2**53 - 1):
    return type(value) is int and minimum <= value <= maximum


def _fields(obj, fields):
    _require(isinstance(obj, dict) and set(obj) == set(fields.split()))


def _revision(item, minimum=1):
    _require(_hex(item['id']) and _integer(item['rev'], minimum))


def _notes(notes):
    _require(isinstance(notes, list) and len(notes) <= 256)
    seen = set()
    for note in notes:
        _fields(note, 'id box comment lines')
        box, comment, lines = note['box'], note['comment'], note['lines']
        _require(_hex(note['id']) and note['id'] not in seen)
        seen.add(note['id'])
        _require(isinstance(box, list) and len(box) == 4 and all(_integer(v, 0, 10000) for v in box)
                 and box[0] < box[2] and box[1] < box[3])
        _require(isinstance(comment, str) and len(comment.encode()) <= 16384)
        _require(isinstance(lines, list) and (not lines or box == [0, 0, 10000, 10000]))
        for line in lines:
            _require(isinstance(line, list) and len(line) == 4)
            uid, page, pen, raw = line
            _require(_hex(uid) and uid not in seen and _integer(page, 1, 1))
            seen.add(uid)
            _require(isinstance(pen, dict) and set(pen) <= {'type','color','w','alpha','dark'}
                     and _integer(pen['type'], 0, 2) and isinstance(pen['color'], str)
                     and re.fullmatch('#[0-9a-fA-F]{6}', pen['color']) and type(pen.get('dark', False)) is bool)
            for field, low, high in [('w', 1, 30), ('alpha', 10, 100)]:
                _require(type(pen[field]) in (int, float) and low <= pen[field] <= high)
            _require(isinstance(raw, str) and 0 < len(raw) <= 480000)
            points = base64.b64decode(raw, validate=True)
            _require(base64.b64encode(points).decode() == raw and len(points) % 8 == 0 and all(0 <= x <= 760 and 0 <= y <= 1000000
                                                  for x, y in struct.iter_unpack('<ff', points)))


def _image_meta(m):
    _require(_hex(m['sha256'], 64) and m['mime'] in ('image/png', 'image/jpeg', 'image/webp'))


def _item(m):
    _fields(m, 'id rev sha256 mime bytes width height expires state notes')
    _revision(m)
    _image_meta(m)
    _require(all(_integer(m[k]) for k in ('bytes','width','height','expires'))
             and m['width'] * m['height'] <= 24000000 and m['bytes'] <= 10 * 1024**2
             and m['state'] in ('ready', 'busy', 'unknown'))
    _notes(m['notes'])


def _paste_request(body, image):
    action = body['action']
    extra = ({'put':'id rev sha256 mime data', 'get':'id rev', 'remove':'id rev confirmed'} if image else
             {'join':'client target', 'wait':'', 'push':'delta', 'leave':'', 'claim':'pastes ids'})
    _fields(body, 'action key device name ' + ('' if action == 'join' else 'room ') + extra[action])
    _require(_hex(body['key']) and _hex(body['device']) and NAME.fullmatch(body['name']))
    if action == 'join':
        target = body['target']
        _fields(target, 'pasted mail_instance_id mail_agent_id')
        _require(_hex(body['client']) and _integer(target['pasted'], 1, 1)
                 and _hex(target['mail_instance_id'], 32) and _integer(target['mail_agent_id']))
        return
    _require(_hex(body['room'], 64))
    if image:
        _revision(body, 1 if action == 'get' else 0)
        if action == 'put':
            _image_meta(body)
            _require(body['rev'] == 0 and isinstance(body['data'], str))
            _require(body['data'] and base64.b64encode(base64.b64decode(
                body['data'], validate=True)).decode() == body['data'])
        elif action == 'remove':
            _require(type(body['confirmed']) is bool)
    elif action == 'push':
        delta = body['delta']
        _fields(delta, 'id rev notes')
        _revision(delta)
        _notes(delta['notes'])
    elif action == 'claim':
        pastes, ids = body['pastes'], body['ids']
        _require(isinstance(pastes, list) and 1 <= len(pastes) <= 5 and isinstance(ids, list))
        for p in pastes:
            _fields(p, 'id rev')
            _revision(p)
        _require(len({p['id'] for p in pastes}) == len(pastes)
                 and len(ids) <= 4000 and all(_hex(i) for i in ids) and len(set(ids)) == len(ids))


def _paste_response(body, value):
    action = body['action']
    _fields(value, 'ok ' + {'put':'item', 'get':'item data', 'remove':'id rev reason',
                            'join':'pasted room seq items', 'wait':'events', 'push':'item',
                            'leave':'', 'claim':'taken'}[action])
    _require(value['ok'] is True)
    if action == 'join':
        items = value['items']
        _require(_integer(value['pasted'], 1, 1) and _hex(value['room'], 64) and _integer(value['seq'], 0)
                 and isinstance(items, list) and len(items) <= 5 and len(encode(items)) <= 480000)
        for item in items:
            _item(item)
        _require(len({m['id'] for m in items}) == len(items))
    elif action == 'wait':
        _require(isinstance(value['events'], list))
        for raw in value['events']:
            _require(isinstance(raw, str))
            event = _paste_json(raw)
            _require(isinstance(event, list) and len(event) == 4)
            tag, seq, kind, m = event
            _require(tag == 'paste' and _integer(seq))
            if kind == 'set':
                _item(m)
            else:
                _fields(m, 'id rev reason')
                _revision(m)
                _require(kind == 'drop' and m['reason'] in ('sent', 'removed', 'expired'))
    elif action in ('get','put','push'):
        m = value['item']
        _item(m)
        _require(m['id'] == body.get('delta', body)['id'])
        if action == 'get':
            _require(m['rev'] == body['rev'] and isinstance(value['data'], str)
                     and len(base64.b64decode(value['data'], validate=True)) == m['bytes'])
    elif action == 'remove':
        _revision(value)
        _require(value['id'] == body['id'] and value['reason'] == 'removed')
    elif action == 'claim':
        _require(_hex(value['taken']))
