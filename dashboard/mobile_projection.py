"""Explicit, bounded view-only projections; no filesystem or provider readers."""
from __future__ import annotations

import hashlib
import math
import json
import re
import sys
import threading
import time
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from typing import Callable

if __package__:
    from .agent_process import UNKNOWN_REASONS
    from .agent_card import AGY_BROWSER_UNRECORDED, AGY_LAUNCH_UNRECORDED, BROWSER_MODES
    from .decode_rate import is_fresh as decode_is_fresh
else:
    from agent_process import UNKNOWN_REASONS
    from agent_card import AGY_BROWSER_UNRECORDED, AGY_LAUNCH_UNRECORDED, BROWSER_MODES
    from decode_rate import is_fresh as decode_is_fresh

WINDOWS = {'all': None, 'day': 86400, '15m': 900,
           **{'m'+str(n): n*60 for n in range(15, 43201, 15)}}
NAME = re.compile(r'[A-Za-z][A-Za-z0-9_-]{0,95}\Z')
MODEL = re.compile(r'[A-Za-z0-9_.:+-]+(?:/[A-Za-z0-9_.:+-]+)?\Z')
EVENT_KEY = re.compile(r'[a-f0-9]{32}\Z')
MAIL_MESSAGE_ID = re.compile(r'[1-9][0-9]{0,17}\Z')
MAIL_INSTANCE_UUID = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z')


def normalize_mail_instance_id(value):
    """Normalize a 32-char lowercase hex or 36-char hyphenated lowercase UUID to 32-char lowercase hex."""
    if not isinstance(value, str):
        return None
    if EVENT_KEY.fullmatch(value):
        return value
    if MAIL_INSTANCE_UUID.fullmatch(value):
        return value.replace('-', '')
    return None
# The desktop card's harness labels are keyed by harness kind, so the phone
# carries that kind and not a program name. Nothing else may cross.
HARNESS_ALIASES = {'claude': 'claude', 'claude-code': 'claude',
                   'codex': 'codex', 'codex-cli': 'codex',
                   'antigravity': 'antigravity', 'dsh': 'dsh', 'hermes': 'hermes'}
# Same bound the card applies to a recorded per-turn effort.
EFFORT = re.compile(r'[a-z][a-z0-9_-]{0,31}\Z')
# The five pips the header draws are a squash of the model's own ladder:
# 1+round(index*4/(n-1)), the same rule the desktop's spawn pips use.
def pips(index, count):
    if count <= 0:
        return None
    return 5 if count == 1 else 1 + int(index * 4 / (count - 1) + .5)


# Codex models carry six steps (or fewer) from the catalog; every other harness
# uses the levels the desktop offers it (Claude's come from claude_models).
CODEX_STANDARD = ('low', 'medium', 'high', 'xhigh', 'max', 'ultra')
GEMINI_FALLBACK_EFFORTS = ('low', 'medium', 'high', 'xhigh')
try:
    if __package__:
        from . import codex_models as _CODEX_MODELS
    else:
        import codex_models as _CODEX_MODELS
    _CODEX_POLICY = _CODEX_MODELS.BUNDLED_EFFORTS
except Exception:  # pragma: no cover - the catalog is optional at import time
    _CODEX_MODELS = None
    _CODEX_POLICY = {}
try:
    if __package__:
        from . import claude_models as _CLAUDE_MODELS
    else:
        import claude_models as _CLAUDE_MODELS
except Exception:  # pragma: no cover
    _CLAUDE_MODELS = None


def _gemini_runtime_module():
    mod = sys.modules.get('_orrery_provider_dashboard_gemini')
    if mod is not None:
        return mod
    try:
        if __package__:
            from . import gemini_provider_runtime as mod
        else:
            import gemini_provider_runtime as mod
        return mod
    except Exception:  # pragma: no cover - optional provider extension
        return None


class _CodexCatalogCache:
    """Lazy, per-snapshot memo for codex_models.resolve_catalog()."""

    def __init__(self):
        self._lock = threading.Lock()
        self._loaded = False
        self._catalog = None

    def get(self):
        if _CODEX_MODELS is None:
            return None
        with self._lock:
            if not self._loaded:
                try:
                    self._catalog = _CODEX_MODELS.resolve_catalog(launcher=_CODEX_MODELS.LauncherPolicy())
                except Exception:
                    self._catalog = None
                self._loaded = True
            return self._catalog


def effort_levels(harness, model, efforts=None, *, codex_catalog=None):
    """The detents this harness and model actually offer, low to high.

    A model-level declared list wins over the harness ladder: local servers
    reject levels the harness would otherwise offer.
    """
    if isinstance(efforts, list) and efforts:
        return tuple(efforts)
    if harness == 'codex':
        if _CODEX_MODELS is not None:
            try:
                catalog = (codex_catalog.get() if isinstance(codex_catalog, _CodexCatalogCache)
                           else codex_catalog if codex_catalog is not None
                           else _CODEX_MODELS.resolve_catalog(launcher=_CODEX_MODELS.LauncherPolicy()))
                if catalog is not None:
                    policy = catalog.efforts.get(model or '')
                    if policy and policy.supported:
                        return tuple(policy.supported)
            except Exception:
                pass
        policy = _CODEX_POLICY.get(model or '')
        return tuple(policy.supported) if policy else CODEX_STANDARD
    if harness == 'claude' and _CLAUDE_MODELS is not None:
        levels, _default = _CLAUDE_MODELS.effort_policy(model or '')
        return tuple(levels) or tuple(_CLAUDE_MODELS.EFFORT_LEVELS)
    if harness == 'antigravity':
        gemini_mod = _gemini_runtime_module()
        if gemini_mod is not None and hasattr(gemini_mod, 'model_efforts_for'):
            try:
                return tuple(gemini_mod.model_efforts_for(model or None))
            except Exception:
                pass
        return GEMINI_FALLBACK_EFFORTS
    if _CLAUDE_MODELS is not None:
        # dsh and Hermes show the same low..max footer.
        return tuple(_CLAUDE_MODELS.EFFORT_LEVELS)
    return ('low', 'medium', 'high', 'xhigh', 'max')


def effort_scale(harness, model, effort, efforts=None, *, codex_catalog=None):
    """The stop the recorded effort sits on, and how many stops there are."""
    ladder = effort_levels(harness, model, efforts, codex_catalog=codex_catalog)
    if effort == 'default' or (effort == 'none' and effort not in ladder):
        # A recorded default is not one of the detents: no stop, no fill.
        return None, len(ladder)
    if effort not in ladder:
        return None, len(ladder)
    return ladder.index(effort), len(ladder)


def effort_step(harness, model, effort, efforts=None, *, codex_catalog=None):
    """The pips the header lights for this effort, 0 to 5."""
    if effort in ('none', 'default'):
        return 0
    index, count = effort_scale(harness, model, effort, efforts, codex_catalog=codex_catalog)
    return None if index is None else pips(index, count)


# The model name the desktop card shows; a display label, never a path.
DISPLAY = re.compile(r'[A-Za-z0-9][A-Za-z0-9 ._:+-]{0,39}\Z')
STATES = {'run', 'idle', 'finished', 'gone', 'retired', 'unknown'}
ACTS = {'work', 'wait', 'ask', 'question', 'stalled'}
PHASE_ELAPSED = re.compile(
    r'(?:[0-9]{1,4}h(?: [0-9]{1,3}m)?(?: [0-9]{1,2}s)?|[0-9]{1,3}m(?: [0-9]{1,2}s)?|[0-9]{1,2}s)')


PERMISSION_UNKNOWN_REASONS = {
    'process': UNKNOWN_REASONS,
    'launch': frozenset({AGY_BROWSER_UNRECORDED, AGY_LAUNCH_UNRECORDED}),
}


def png_image(data):
    """Static PNG envelope check; actual decode may still fail to initials."""
    return (isinstance(data,bytes) and 33<=len(data)<=512*1024 and
            data[:8]==b'\x89PNG\r\n\x1a\n' and data[8:12]==b'\0\0\0\r' and
            data[12:16]==b'IHDR' and
            1<=int.from_bytes(data[16:20],'big')<=1024 and
            1<=int.from_bytes(data[20:24],'big')<=1024)


def number(value, *, minimum=0, maximum=10**12):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if minimum <= value <= maximum and math.isfinite(value) else None


def name(value):
    if not isinstance(value, str) or not NAME.fullmatch(value):
        raise ValueError('invalid_public_name')
    return value


_SHADOW_MACHINE = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,95}\Z')


def _is_peer_shadow_name(value):
    """Return True only for well-formed Name@machine peer-mail shadow identifiers."""
    if not isinstance(value, str) or value.count('@') != 1:
        return False
    agent_part, machine_part = value.split('@', 1)
    return bool(NAME.fullmatch(agent_part) and _SHADOW_MACHINE.fullmatch(machine_part))


def _is_peer_shadow_agent(row):
    if row.get('program') == 'peer-mail':
        raw_name = row.get('name')
        return isinstance(raw_name, str) and (NAME.fullmatch(raw_name) is not None or _is_peer_shadow_name(raw_name))
    return _is_peer_shadow_name(row.get('name'))


def _has_shadow_endpoint(row):
    return _is_peer_shadow_name(row.get('source')) or _is_peer_shadow_name(row.get('target'))


def endpoint(value, *, shadow=False):
    """A public local name, or one well-formed peer-mail name for a shadow read."""
    if shadow and _is_peer_shadow_name(value):
        return value
    return name(value)


def rows(raw, field, limit):
    if not isinstance(raw, dict) or raw.get('error') or not isinstance(raw.get(field), list):
        raise ValueError('upstream_schema')
    value = raw[field]
    if len(value) > limit or any(not isinstance(x, dict) for x in value):
        raise ValueError('upstream_bounds')
    return value


def provider_fields(row):
    provider = str(row.get('provider') or '').lower()
    aliases = {'claude': 'anthropic', 'claude-code': 'anthropic', 'codex': 'openai',
               'codex-cli': 'openai', 'dsh': 'deepseek', 'gemini': 'google',
               'orrery-dot': 'dot', 'orrery-muse': 'muse', 'orrery-chatgpt': 'chatgpt'}
    provider = aliases.get(provider, provider)
    locality = 'local' if row.get('locality') == 'local' or provider in {'strata', 'local'} else None
    if locality:
        provider = 'local'
    if provider not in {'anthropic', 'openai', 'deepseek', 'google', 'local', 'opencode-go', 'dot', 'muse', 'chatgpt'}:
        program = aliases.get(str(row.get('program') or '').lower(), '')
        provider = program if program in {'anthropic', 'openai', 'google', 'dot', 'muse', 'chatgpt'} else ''
    model = row.get('model_raw') or row.get('model') or ''
    if not isinstance(model, str) or len(model) > 120 or not MODEL.fullmatch(model):
        model = ''
    return provider, model, locality


def project_agent(row, *, retain_decode_at=False, codex_catalog=None):
    retired = row.get('retired') is True or row.get('category') == 'retired'
    running = False if retired else row.get('running') if type(row.get('running')) is bool else None
    state = ('retired' if retired else row.get('state') if row.get('state') in STATES
             else row.get('category') if row.get('category') in STATES
             else 'run' if running is True else 'gone' if running is False else 'unknown')
    # A stopped runtime cannot retain an old working/approval projection.
    act = row.get('act_state') if running is True and row.get('act_state') in ACTS else ''
    shown = row.get('act_disp') if running is True and row.get('act_disp') in ACTS else act
    if state == 'run' and running is not True:
        state = 'gone' if running is False else 'unknown'
    provider, model, locality = provider_fields(row)
    result = {'name': name(row.get('name')), 'provider': provider, 'model': model,
            'locality': locality, 'running': running, 'retired': retired,
            'state': state, 'act_state': act, **({'act_disp': shown} if shown != act else {}),
            **({'usage_limit': True} if act in {'stalled', 'ask'} and row.get('stall_reason_code') == 'usage_limit' else {}),
            'ctx_used': number(row.get('ctx_used'), maximum=100) if running is True else None,
            # HTTP observation time does not prove a context sampling time.
            'context_sampled_at': None, 'last_active': number(row.get('last_active'))}
    if row.get('program') in ('orrery-dot', 'orrery-muse', 'orrery-chatgpt') and row.get('terminal') is not True:
        result['mail_only'] = True
    if row.get('terminal') is False and row.get('lifecycle') == 'persistent':
        result['terminal'] = False
    # Harness and effort are the model facts the desktop card already shows.
    # A harness outside the known kinds, or an effort the card would reject,
    # is dropped rather than replaced: a harness without effort shows none.
    harness = HARNESS_ALIASES.get(str(row.get('harness_kind') or row.get('program') or '').lower(), '')
    if harness:
        result['harness'] = harness
    declared = row.get('efforts')
    declared = ([level for level in declared if isinstance(level, str) and EFFORT.fullmatch(level)]
                if isinstance(declared, list) else [])
    if declared:
        result['efforts'] = declared
        result['effort_count'] = len(declared)
    effort = row.get('effort')
    if isinstance(effort, str) and EFFORT.fullmatch(effort):
        result['effort'] = effort
        # The phone draws the same scale as the desktop, so the mapping stays
        # here instead of a second table in the browser.
        index, count = effort_scale(harness, result.get('model') or '', effort, declared,
                                    codex_catalog=codex_catalog)
        step = 0 if effort in ('none', 'default') else (None if index is None else pips(index, count))
        if step is not None:
            result['effort_step'] = step
        if count:
            result['effort_count'] = count
        if index is not None:
            result['effort_index'] = index
    if running is True and row.get('access_mode') == 'full' and row.get('resume_mode') != 'conversation_only':
        result['access_mode'] = 'full'
    if running is True and row.get('effort_live') is True:
        result['effort_live'] = True
    if running is True and row.get('speed_live') is True:
        result['speed_live'] = True
        if row.get('speed') in ('fast', 'standard'):
            result['speed'] = row['speed']
    if running is True and row.get('effort_unavailable') in ('unsupported', 'unreported'):
        result['effort_unavailable'] = row['effort_unavailable']
    # `model` above is the raw identifier. The name the desktop shows is a
    # second, bounded string; without it the phone falls back to the raw id.
    display = row.get('model_display') or row.get('model')
    if isinstance(display, str) and DISPLAY.fullmatch(display) and display:
        result['model_display'] = display
    annotation = row.get('annot')
    role = annotation.get('role') if isinstance(annotation, dict) else None
    # Only the operator's short display role crosses this boundary, never
    # task/group metadata or the remaining annotation dictionary.
    if isinstance(role, str) and role.strip() and not any(ord(c) < 32 or ord(c) == 127 for c in role):
        result['role'] = role.strip()[:40]
    # Only status and fixed reasons cross this boundary. Inactive rows do
    # not show a running process's permission.
    if running is True:
        if row.get('computer_use') in ('off', 'view', 'control'):
            result['computer_use'] = row['computer_use']
        if type(row.get('browser_use')) is bool:
            result['browser_use'] = row['browser_use']
        # Browser use reads the same place the desktop card reads: the mode on
        # its permission control, else the recorded launch mode, else a plain
        # off. The phone then says Temporary Chrome / My Chrome as it does.
        mode = None
        controls = row.get('permission_controls')
        browser = controls.get('browser_use') if isinstance(controls, dict) else None
        if isinstance(browser, dict) and browser.get('mode') in BROWSER_MODES:
            mode = browser['mode']
        if mode is None and row.get('browser_use') is False:
            mode = 'off'
        if mode is None and row.get('browser_mode') in BROWSER_MODES:
            mode = row['browser_mode']
        if mode:
            result['browser_mode'] = mode
        if 'computer_use' in result and row.get('computer_use_source') in ('launch', 'relay'):
            result['computer_use_source'] = row['computer_use_source']
        if 'browser_use' in result and row.get('browser_use_source') == 'launch':
            result['browser_use_source'] = 'launch'
        permission_source = row.get('permission_source')
        reason_allowlist = PERMISSION_UNKNOWN_REASONS.get(permission_source) if isinstance(permission_source, str) else None
        if reason_allowlist:
            for key in ('computer_use', 'browser_use'):
                reason_key = key + '_reason'
                reason = row.get(reason_key)
                if key not in result and isinstance(reason, str) and reason in reason_allowlist:
                    result[reason_key] = reason
    duration = row.get('work_disp')
    if (act == 'work' and isinstance(duration, str)
            and re.fullmatch(r'[0-9]{1,6}(?:s|m[0-9]{2}s|h[0-9]{2}m)', duration)):
        result['work_disp'] = duration
    if running is True and row.get('reader_phase') == 'compacting':
        result['reader_phase'] = 'compacting'
        elapsed = row.get('reader_phase_elapsed')
        if isinstance(elapsed, str) and PHASE_ELAPSED.fullmatch(elapsed):
            result['reader_phase_elapsed'] = elapsed
    # Decode speed is a live working signal: a stopped row cannot retain the
    # last ring speed, and only bounded numbers cross this boundary.
    if running is True:
        decode_tps = number(row.get('decode_tps'), minimum=0.1, maximum=5000.0)
        if decode_tps is not None:
            result['decode_tps'] = decode_tps
            if retain_decode_at:
                result['decode_at'] = number(row.get('decode_at'))
            decode_avg_tps = number(row.get('decode_avg_tps'), minimum=0.1, maximum=5000.0)
            if decode_avg_tps is not None:
                result['decode_avg_tps'] = decode_avg_tps
            result['decode_active'] = row.get('decode_active') is True
            if row.get('decode_estimated') is True:
                result['decode_estimated'] = True
    if 'mail_instance_id' in row or 'mail_agent_id' in row:
        instance = normalize_mail_instance_id(row.get('mail_instance_id'))
        agent = row.get('mail_agent_id')
        if instance is not None and type(agent) is int and agent > 0:
            result.update(mail_instance_id=instance, mail_agent_id=agent)
    return result


def _quarantine_duplicate_mail_ids(projected_rows):
    counts = {}
    for row in projected_rows:
        if 'mail_instance_id' in row:
            pair = (row['mail_instance_id'], row['mail_agent_id'])
            counts[pair] = counts.get(pair, 0) + 1
    duplicated = {pair for pair, count in counts.items() if count > 1}
    quarantined = set()
    if duplicated:
        for index, row in enumerate(projected_rows):
            if 'mail_instance_id' in row and (row['mail_instance_id'], row['mail_agent_id']) in duplicated:
                row.pop('mail_instance_id', None)
                row.pop('mail_agent_id', None)
                quarantined.add(index)
    return quarantined


def project_agents(raw, *, retain_decode_at=False, codex_catalog=None):
    if codex_catalog is None:
        codex_catalog = _CodexCatalogCache()
    raw_rows = rows(raw, 'agents', 5000)
    raw_has_instance = raw.get('mail_instance_id') is not None
    raw_instance = normalize_mail_instance_id(raw.get('mail_instance_id')) if raw_has_instance else None
    result = []
    mail_tagged = set()
    for index, row in enumerate(raw_rows):
        if 'mail_instance_id' in row or 'mail_agent_id' in row:
            mail_tagged.add(index)
        projected = project_agent(row, retain_decode_at=retain_decode_at, codex_catalog=codex_catalog)
        launch = row.get('session_action_revision')
        if projected['running'] and isinstance(launch, str) and re.fullmatch('[0-9a-f]{64}', launch):
            projected['launch_revision'] = launch
        if 'mail_instance_id' in projected and raw_has_instance:
            if raw_instance is None or projected['mail_instance_id'] != raw_instance:
                projected.pop('mail_instance_id', None)
                projected.pop('mail_agent_id', None)
        result.append(projected)
    quarantined = _quarantine_duplicate_mail_ids(result)
    seen_legacy_names = set()
    for index, item in enumerate(result):
        if 'mail_instance_id' not in item and index not in quarantined and index not in mail_tagged:
            if item['name'] in seen_legacy_names:
                raise ValueError('duplicate_public_name')
            seen_legacy_names.add(item['name'])
    return result


def delivery_identity(row, instance=None, *, optional=False):
    """Fresh endpoints require a complete I/A tuple; instance-scoped name endpoints omit it."""
    expected = normalize_mail_instance_id(instance) if instance is not None else None
    if instance is not None and expected is None:
        raise ValueError('invalid_mail_identity')
    has_fields = any(k in row for k in ('mail_instance_id', 'source_agent_id', 'target_agent_id'))
    if not has_fields and (expected is None or optional):
        return {}
    value = normalize_mail_instance_id(row.get('mail_instance_id'))
    if (value is None or
            expected is not None and value != expected or
            any(type(row.get(k)) is not int or row[k] <= 0 for k in ('source_agent_id', 'target_agent_id'))):
        raise ValueError('invalid_mail_identity')
    return {'mail_instance_id': value, 'source_agent_id': row['source_agent_id'], 'target_agent_id': row['target_agent_id']}


def project_graph(raw, *, retain_decode_at=False, codex_catalog=None):
    if codex_catalog is None:
        codex_catalog = _CodexCatalogCache()
    node_rows = rows(raw, 'nodes', 5000)
    instance_scoped = raw.get('scope_mode') == 'instance'
    raw_has_instance = instance_scoped or raw.get('mail_instance_id') is not None
    instance = normalize_mail_instance_id(raw.get('mail_instance_id')) if raw_has_instance else None
    if raw_has_instance and instance is None:
        raise ValueError('invalid_mail_identity')
    nodes = []
    for x in node_rows:
        if _is_peer_shadow_agent(x):
            continue
        node = project_agent(x, retain_decode_at=retain_decode_at, codex_catalog=codex_catalog)
        if instance is not None and 'mail_instance_id' in node and node['mail_instance_id'] != instance:
            node.pop('mail_instance_id', None)
            node.pop('mail_agent_id', None)
        nodes.append(node)
    _quarantine_duplicate_mail_ids(nodes)
    spawn = []
    for row in rows(raw, 'spawn', 10000):
        if _has_shadow_endpoint(row):
            continue
        spawn.append({'source': name(row.get('source')), 'target': name(row.get('target')),
                      **delivery_identity(row, instance, optional=instance_scoped)})
    return {'nodes': nodes, 'spawn': spawn, 'degraded': raw.get('degraded') is True,
            **({'mail_instance_id': instance} if instance is not None else {})}


def project_mail(raw, window, *, skip_shadow=True):
    if not isinstance(raw, dict) or raw.get('status') != 'available' or raw.get('window') != window:
        raise ValueError('mail_unavailable')
    if any(type(raw.get(k)) is not bool for k in ('events_truncated','edges_truncated','degraded')):
        raise ValueError('mail_quality')
    instance_scoped = raw.get('scope_mode') == 'instance'
    raw_has_instance = instance_scoped or raw.get('mail_instance_id') is not None
    instance = normalize_mail_instance_id(raw.get('mail_instance_id')) if raw_has_instance else None
    if raw_has_instance and instance is None:
        raise ValueError('invalid_mail_identity')
    edges = []
    for row in rows(raw, 'edges', 10000):
        count = number(row.get('count'), minimum=1)
        ts = number(row.get('last_ts'))
        if row.get('kind') not in {'to', 'cc'} or count is None or ts is None or int(count) != count:
            raise ValueError('mail_schema')
        if skip_shadow and _has_shadow_endpoint(row):
            continue
        edges.append({'source': endpoint(row.get('source'), shadow=not skip_shadow), 'target': endpoint(row.get('target'), shadow=not skip_shadow),
                      'count': int(count), 'last_ts': ts, 'kind': row['kind'],
                      **delivery_identity(row, instance, optional=instance_scoped)})
    events = {}
    for row in rows(raw, 'events', 200):
        key = row.get('key')
        ts = number(row.get('event_at'))
        if not isinstance(key, str) or not EVENT_KEY.fullmatch(key) or ts is None or row.get('kind') not in {'to','cc'} or row.get('count') != 1:
            raise ValueError('mail_event_schema')
        if skip_shadow and _has_shadow_endpoint(row):
            continue
        event = {'key': key, 'source': endpoint(row.get('source'), shadow=not skip_shadow), 'target': endpoint(row.get('target'), shadow=not skip_shadow),
                 'kind': row['kind'], 'count': 1, 'event_at': ts,
                 **delivery_identity(row, instance, optional=instance_scoped)}
        if key in events and events[key] != event:
            raise ValueError('conflicting_mail_event')
        events[key] = event
    scope=raw.get('scope');cursor=raw.get('next_cursor')
    if not isinstance(scope,str) or not EVENT_KEY.fullmatch(scope) or (cursor is not None and (not isinstance(cursor,str) or not EVENT_KEY.fullmatch(cursor))):
        raise ValueError('mail_scope')
    return {'edges': edges, 'events': list(events.values()), 'scope':scope,'next_cursor':cursor,
            **({'mail_instance_id': instance} if instance is not None else {}),
            'events_truncated': raw.get('events_truncated') is True,
            'edges_truncated': raw.get('edges_truncated') is True,
            'degraded': raw.get('degraded') is True}


class SnapshotStore:
    """Single-flight bounded snapshots, retaining failed observations as stale.

    fetch takes an internal route key, never a user URL, and supports
    overlapping reads of different keys. This layer has no knowledge of
    credentials, Mail file paths, panes, or provider helpers.
    """
    def __init__(self, fetch: Callable, *, clock=time.time, refresh_seconds=10, stale_while_revalidate=False):
        self.fetch, self.clock, self.refresh_seconds = fetch, clock, refresh_seconds
        self._swr = bool(stale_while_revalidate)
        self._lock = threading.Lock()
        self._publish_lock = threading.Lock()
        self._parts = {}
        self._previous = {}
        self._states = deque(maxlen=200)
        self._state_seq = 0
        self._state_instance = None
        self._publish_seq = 0
        self._published = OrderedDict()
        self._published_records = OrderedDict()

    def _refresh_due(self, key, now):
        part = self._parts.get(key, {})
        attempted = part.get('attempted')
        if key != 'agents' and attempted is not None:
            agents_part = self._parts.get('agents', {})
            active_instance = agents_part.get('instance')
            agents_observed = agents_part.get('observed')
            if (active_instance is not None
                    and agents_observed is not None and attempted <= agents_observed
                    and part.get('instance') != active_instance):
                return True
        return part.get('retry_on_poll', False) or attempted is None or now - attempted >= self.refresh_seconds

    @staticmethod
    def _unexpected_source_error(error: BaseException | None) -> BaseException | None:
        return None if isinstance(error, (OSError, ValueError, TypeError)) else error

    def _refresh(self, key, projector, now, *, read=None) -> BaseException | None:
        """Record the source outcome and retain its exception until publication."""
        if not self._refresh_due(key, now):
            return
        # Replace this part so a failed composition can restore its prior value.
        part = {'observed': None, 'value': None, 'error': None,
                **self._parts.get(key, {}), 'attempted': now}
        part.pop('retry_on_poll', None)
        self._parts[key] = part
        try:
            raw = self.fetch(key) if read is None else read()
            value = projector(raw)
        except BaseException as exc:
            part['error'] = 'upstream_unavailable'
            if part.get('observed') is None:
                part['retry_on_poll'] = True
            return exc
        raw_instance = normalize_mail_instance_id(raw.get('mail_instance_id')) if isinstance(raw, dict) else None
        instance_scoped = isinstance(raw, dict) and raw.get('scope_mode') == 'instance'
        if key == 'agents':
            row_instances = {a['mail_instance_id'] for a in value if 'mail_instance_id' in a}
            effective_instance = raw_instance or (next(iter(row_instances)) if len(row_instances) == 1 else None)
            part.update(value=value, observed=now, error=None, instance=effective_instance,
                        instance_scoped=instance_scoped)
            current_instances = set(row_instances)
            if raw_instance is not None:
                current_instances.add(raw_instance)
            if self._state_instance is not None:
                if current_instances and current_instances != {self._state_instance}:
                    self._states.clear(); self._state_seq = 0; self._previous = {}
                    self._state_instance = effective_instance
                elif not current_instances and not instance_scoped and value:
                    self._states.clear(); self._state_seq = 0; self._previous = {}
                    self._state_instance = None
            elif current_instances:
                if self._previous or self._states:
                    self._states.clear(); self._state_seq = 0; self._previous = {}
                self._state_instance = effective_instance
            next_states = {}
            for agent in value:
                state = agent['act_state'] or agent['state']
                if state == 'unknown':
                    continue
                agent_key = (agent['mail_instance_id'], agent['mail_agent_id']) if 'mail_instance_id' in agent else agent['name']
                next_states[agent_key] = state
                old = self._previous.get(agent_key)
                if old is not None and old != state:
                    self._state_seq += 1
                    event = {'key': 'state-' + str(self._state_seq),
                             'name': agent['name'], 'from': old, 'to': state,
                             'observed_at': now, 'event_at': None}
                    if 'mail_instance_id' in agent:
                        event.update(mail_instance_id=agent['mail_instance_id'], mail_agent_id=agent['mail_agent_id'])
                    self._states.appendleft(event)
            self._previous = next_states
        else:
            part.update(value=value, observed=now, error=None,
                        instance=value.get('mail_instance_id') if isinstance(value, dict) else raw_instance,
                        instance_scoped=instance_scoped)

    def _compose_instance(self):
        agents_part = self._parts.get('agents', {})
        agents = agents_part.get('value') or []
        instance = agents_part.get('instance')
        instance_scoped = bool(agents_part.get('instance_scoped'))
        fresh = not instance_scoped and (instance is not None or any('mail_instance_id' in a for a in agents))
        if fresh:
            instance = instance or next((a['mail_instance_id'] for a in agents if 'mail_instance_id' in a), None)
            return instance if instance is not None else ''
        if instance_scoped:
            return instance if instance is not None else ''
        return None

    def _publish(self, window, now, *, shared, completed):
        # Shared observations affect every cached roster and its source metadata.
        # Replace the cache together so concurrent readers see coherent snapshots.
        published = self._published.copy()
        records = self._published_records.copy()
        if completed:
            published.setdefault(window, None)
            published.move_to_end(window)
            records.setdefault(window, None)
            records.move_to_end(window)
        evicted = published.popitem(last=False)[0] if len(published) > 4 else None
        if evicted is not None:
            records.pop(evicted, None)
        current_instance = self._compose_instance()
        next_seq = self._publish_seq
        for cached_window in published:
            if shared or cached_window == window:
                composed = self._compose(cached_window, now)
                next_seq += 1
                published[cached_window] = composed
                records[cached_window] = (composed, current_instance, next_seq)
        with self._publish_lock:
            self._publish_seq = next_seq
            self._published = published
            self._published_records = records
        if evicted is not None:
            self._parts.pop('mail:' + evicted, None)

    def _discard_unpublished_sources(self, prior_parts):
        # Successful source reads only become observations once they compose.
        # Keep the failed attempt time and allow a new read on the next poll.
        for key, part in self._parts.items():
            prior = prior_parts.get(key)
            if part is not prior and part['error'] is None:
                self._parts[key] = {'observed': None, 'value': None, **(prior or {}), 'attempted': part['attempted'],
                                    'error': 'upstream_unavailable', 'retry_on_poll': True}

    def _publish_failed_sources(self):
        # Keep the previous payload and its sample times when composition fails.
        published = self._published.copy()
        records = self._published_records.copy()
        next_seq = self._publish_seq
        for window, snapshot in self._published.items():
            sources = snapshot['sources'].copy()
            for name, source in sources.items():
                key = 'mail:' + window if name == 'mail' else name
                error = self._parts.get(key, {}).get('error')
                if error is not None:
                    status = 'stale' if source['observed_at'] is not None else 'unavailable'
                    sources[name] = {**source, 'status': status, 'error': error}
            updated = {**snapshot, 'sources': sources}
            published[window] = updated
            prior_record = records.get(window)
            prior_inst = prior_record[1] if prior_record is not None else None
            next_seq += 1
            records[window] = (updated, prior_inst, next_seq)
        with self._publish_lock:
            self._publish_seq = next_seq
            self._published = published
            self._published_records = records

    def _source(self, key, now):
        part = self._parts.get(key, {})
        stamp = part.get('observed')
        stale = stamp is not None and (bool(part.get('error')) or now - stamp > 30)
        status = 'unavailable' if stamp is None else 'stale' if stale else 'available'
        return {'status': status, 'observed_at': stamp,
                'age_seconds': None if stamp is None else max(0, int(now - stamp)),
                'error': part.get('error')}

    def known_name(self,nm):
        """A name in any published roster; never a path or provider lookup."""
        with self._publish_lock:
            records = list(self._published_records.values())
        return any(any(a['name']==nm for a in r[0]['agents']) for r in records)

    def known_agent(self,window,nm):
        record=self.published_record(window)
        return bool(record and any(a['name']==nm for a in record[0]['agents']))

    def published_record(self, window):
        """Return the atomic (payload, mail_instance, generation) record for window, or None."""
        with self._publish_lock:
            return self._published_records.get(window)

    def mail_instance(self, window):
        record = self.published_record(window)
        if record is None:
            return False, None
        return True, record[1]

    def _client_snapshot(self, snapshot):
        result = deepcopy(snapshot)
        now = self.clock()
        # Retained rosters keep their original sample time through failed polls.
        # Apply the same expiry to composed and concurrently served snapshots.
        for agent in result['agents']:
            at = agent.pop('decode_at', None)
            if 'decode_tps' in agent and not decode_is_fresh(at, now):
                for field in ('decode_tps', 'decode_avg_tps', 'decode_active', 'decode_estimated'):
                    agent.pop(field, None)
        return result

    def _cached_refreshing(self, record, now):
        cached, mail_inst, generation = record
        result = self._client_snapshot(cached)
        result['refreshing'] = True
        for source in result['sources'].values():
            stamp = source['observed_at']
            source['age_seconds'] = None if stamp is None else max(0, int(now - stamp))
            if stamp is not None and now - stamp > 30:
                source['status'] = 'stale'
        return (result, mail_inst, generation)

    def _background_refresh(self, window):
        try:
            self._refresh_and_publish_locked(window)
        except Exception:
            pass
        finally:
            if window not in self._published:
                self._parts.pop('mail:' + window, None)
            self._lock.release()

    def _refresh_and_publish_locked(self, window, *, codex_catalog=None):
        if codex_catalog is None:
            codex_catalog = _CodexCatalogCache()
        now = self.clock()
        # The roster read overlaps graph and Mail. Only this thread updates
        # the store and publishes the coherent result.
        agents_due = self._refresh_due('agents', now)
        shared = agents_due or self._refresh_due('graph', now)
        prior_parts = self._parts.copy()
        prior_states = (self._previous, self._states.copy(), self._state_seq, self._state_instance) if agents_due else None
        roster_error = None
        with ThreadPoolExecutor(max_workers=1) as worker:
            agents = worker.submit(self.fetch, 'agents') if agents_due else None
            graph_error = self._refresh('graph', lambda raw: project_graph(raw, retain_decode_at=True, codex_catalog=codex_catalog), now)
            foreground_error = self._unexpected_source_error(graph_error)
            if foreground_error is None:
                mail_error = self._refresh('mail:' + window, lambda raw: project_mail(raw, window), now)
                foreground_error = self._unexpected_source_error(mail_error)
            if agents is not None:
                roster_error = self._refresh('agents', lambda raw: project_agents(raw, retain_decode_at=True, codex_catalog=codex_catalog),
                                             now, read=agents.result)
        error = (foreground_error if foreground_error is not None
                 else self._unexpected_source_error(roster_error))
        try:
            self._publish(window, self.clock(), shared=shared, completed=error is None)
        except BaseException:
            self._discard_unpublished_sources(prior_parts)
            if prior_states is not None:
                self._previous, self._states, self._state_seq, self._state_instance = prior_states
            self._publish_failed_sources()
            raise
        finally:
            if foreground_error is not None and roster_error is not None:
                raise foreground_error from roster_error
            if error is not None:
                raise error

    def snapshot_with_meta(self, window='day', *, wait=False):
        if window not in WINDOWS:
            raise ValueError('invalid_window')
        if self._swr and not wait:
            record = self.published_record(window)
            if record is not None:
                now = self.clock()
                due = (self._refresh_due('agents', now)
                       or self._refresh_due('graph', now)
                       or self._refresh_due('mail:' + window, now))
                if due or self._lock.locked():
                    if due and self._lock.acquire(blocking=False):
                        try:
                            threading.Thread(target=self._background_refresh, args=(window,), daemon=True).start()
                        except BaseException:
                            self._lock.release()
                            raise
                    return self._cached_refreshing(record, now)
                return (self._client_snapshot(record[0]), record[1], record[2])
        # Concurrent browser polls share the prior snapshot rather than create
        # a queue of repeated expensive agents/graph observations.
        acquired = self._lock.acquire(blocking=wait)
        if not acquired:
            now = self.clock()
            # Only published immutable values are visible to concurrent readers.
            # In particular do not iterate a state deque another refresh writes.
            record = self.published_record(window)
            if record is None:
                return ({'schema':1, 'observed_at':now, 'window':window, 'refreshing':True,
                         'period':{'seconds':WINDOWS[window],'activity_unknown':None},
                         'sources':{k:{'status':'unavailable','observed_at':None,'age_seconds':None,'error':None} for k in ('agents','graph','mail')},
                         'agents':[], 'graph':{'edges':[],'spawn':[],'degraded':False,'unrepresented_edges':0},
                         'timeline':{'mail':[],'states':[],'events_truncated':None,'edges_truncated':None,'states_truncated':False},
                         'quota':{'status':'unavailable'}}, _UNSET, None)
            return self._cached_refreshing(record, now)
        try:
            self._refresh_and_publish_locked(window)
            record = self.published_record(window)
            return (self._client_snapshot(record[0]), record[1], record[2])
        finally:
            # An aborted new window does not enter the published LRU.
            if window not in self._published:
                self._parts.pop('mail:' + window, None)
            self._lock.release()

    def snapshot(self, window='day', *, wait=False):
        return self.snapshot_with_meta(window, wait=wait)[0]

    def states_for(self, window='day'):
        """Observe agent transitions when due and return recent state changes for `window`."""
        if window not in WINDOWS:
            raise ValueError('unknown_window')
        if self._lock.acquire(blocking=False):
            try:
                now = self.clock()
                if self._refresh_due('agents', now):
                    err = self._refresh('agents', lambda raw: project_agents(raw, retain_decode_at=True), now)
                    unexpected = self._unexpected_source_error(err)
                    if unexpected is not None:
                        raise unexpected
                lower = None if WINDOWS[window] is None else now - WINDOWS[window]
                states = [dict(s) for s in self._states if lower is None or s['observed_at'] >= lower]
                return states, self._state_seq > self._states.maxlen
            finally:
                self._lock.release()
        with self._publish_lock:
            record = self._published_records.get(window)
            if record is not None:
                tl = record[0].get('timeline') or {}
                return [dict(s) for s in (tl.get('states') or ())], bool(tl.get('states_truncated'))
        return [], False

    def _compose(self, window, now):
        graph_part = self._parts.get('graph', {})
        mail_part = self._parts.get('mail:' + window, {})
        graph = graph_part.get('value') or {'nodes': [], 'spawn': [], 'degraded': False}
        mail = mail_part.get('value')
        roster,activity={},{}
        # Both sources obey one wall-clock cutoff. State fields prefer agents,
        # but an absent/older timestamp cannot erase the graph observation.
        # Running alone is not recent activity; HTTP time is not activity time.
        agents_part = self._parts.get('agents', {})
        agents_available = agents_part.get('value') is not None
        agents = agents_part.get('value') or []
        instance = agents_part.get('instance')
        instance_scoped = bool(agents_part.get('instance_scoped'))
        fresh = not instance_scoped and (instance is not None or any('mail_instance_id' in a for a in agents))
        if fresh:
            instance = instance or next((a['mail_instance_id'] for a in agents if 'mail_instance_id' in a), None)
        graph_part_scoped = (bool(graph_part.get('instance_scoped'))
                             or graph_part.get('instance') is not None
                             or graph.get('mail_instance_id') is not None)
        mail_part_scoped = (mail is not None and (bool(mail_part.get('instance_scoped'))
                            or mail_part.get('instance') is not None
                            or mail.get('mail_instance_id') is not None))
        graph_mismatch = False
        mail_mismatch = False
        if fresh:
            if graph.get('mail_instance_id') != instance:
                graph = {'nodes': [], 'spawn': [], 'degraded': True}
                graph_mismatch = True
            if mail is not None and mail.get('mail_instance_id') != instance:
                mail = None
                mail_mismatch = True
        elif instance_scoped:
            if not (agents_available and instance is not None and graph_part.get('value') is not None
                    and graph.get('mail_instance_id') == instance):
                graph = {'nodes': [], 'spawn': [], 'degraded': True}
                graph_mismatch = True
            if not (agents_available and instance is not None and mail is not None
                    and mail.get('mail_instance_id') == instance):
                mail = None
                mail_mismatch = True
        else:
            if graph_part_scoped:
                graph = {'nodes': [], 'spawn': [], 'degraded': True}
                graph_mismatch = True
            if mail_part_scoped:
                mail = None
                mail_mismatch = True
        from_graph = set()
        if not fresh:
            for a in graph['nodes']:
                key = (a['mail_instance_id'], a['mail_agent_id']) if 'mail_instance_id' in a else a['name']
                roster[key] = dict(a)
                if isinstance(key, str):
                    from_graph.add(key)
                stamp = a['last_active']
                if stamp is not None and stamp <= now:
                    activity[key] = max(activity.get(key, stamp), stamp)
        for a in agents:
            key = (a['mail_instance_id'], a['mail_agent_id']) if 'mail_instance_id' in a else a['name']
            if a['name'] in from_graph:
                from_graph.discard(a['name'])
                if key != a['name']:
                    roster.pop(a['name'], None)
                    prior = activity.pop(a['name'], None)
                    if prior is not None:
                        activity[key] = max(activity.get(key, prior), prior)
            roster[key] = dict(a)
            stamp = a['last_active']
            if stamp is not None and stamp <= now:
                activity[key] = max(activity.get(key, stamp), stamp)
        if mail is not None:
            mail_keys_by_name = {}
            if not fresh:
                for k, a in roster.items():
                    if isinstance(k, tuple):
                        mail_keys_by_name.setdefault(a['name'], []).append(k)
            for edge in mail['edges']:
                stamp = edge['last_ts']
                if stamp <= now:
                    for endpoint in ('source', 'target'):
                        if fresh:
                            targets = ((instance, edge[endpoint + '_agent_id']),)
                        else:
                            ename = edge[endpoint]
                            targets = tuple(mail_keys_by_name.get(ename) or (ename,))
                        for nm in targets:
                            activity[nm] = max(activity.get(nm, stamp), stamp)
        unknown=sum(nm not in activity for nm in roster)
        lower=None if WINDOWS[window] is None else now-WINDOWS[window]
        roster={nm:{**a,'last_active':activity.get(nm)} for nm,a in roster.items()
                if lower is None or nm in activity and activity[nm]>=lower}
        names = {a['name'] for a in roster.values()}
        represented=lambda e: all((instance,e[k+'_agent_id']) in roster for k in ('source','target')) if fresh else e['source'] in names and e['target'] in names
        edges = [] if mail is None else [e for e in mail['edges'] if represented(e)]
        spawn = [e for e in graph['spawn'] if represented(e)]
        sources = {key: self._source(key if key != 'mail' else 'mail:' + window, now)
                   for key in ('agents','graph','mail')}
        if fresh:
            for key, mismatched in (('graph', graph_mismatch), ('mail', mail_mismatch or mail is None)):
                if not mismatched:
                    continue
                sources[key] = {'status': 'unavailable', 'observed_at': None, 'age_seconds': None,
                                'error': 'fresh_instance_mismatch'}
        else:
            if graph_mismatch:
                sources['graph'] = {'status': 'unavailable', 'observed_at': None, 'age_seconds': None,
                                    'error': graph_part.get('error') or 'fresh_instance_mismatch'}
            if mail_mismatch:
                sources['mail'] = {'status': 'unavailable', 'observed_at': None, 'age_seconds': None,
                                   'error': mail_part.get('error') or 'fresh_instance_mismatch'}
        payload = {'schema': 1, 'observed_at': now, 'window': window, 'sources': sources,
                   'period':{'seconds':WINDOWS[window],'activity_unknown':unknown},
                   'agents': list(roster.values()),
                   'graph': {'edges': edges, 'spawn': spawn,
                             'unrepresented_edges': 0 if mail is None else len(mail['edges']) - len(edges),
                             'degraded': graph['degraded'] or (bool(mail['degraded']) if mail else False)},
                   'timeline': {'mail': [] if mail is None else mail['events'],
                                'scope':None if mail is None else mail['scope'],
                                'next_cursor':None if mail is None else mail['next_cursor'],
                                'states': [s for s in self._states
                                           if (((s['mail_instance_id'], s['mail_agent_id']) in roster)
                                               if 'mail_instance_id' in s else (s['name'] in roster))
                                           and (lower is None or s['observed_at']>=lower)],
                                'states_truncated': self._state_seq > self._states.maxlen,
                                'events_truncated': None if mail is None else mail['events_truncated'],
                                'edges_truncated': None if mail is None else mail['edges_truncated']},
                   'quota': {'status': 'unavailable'}}
        return deepcopy(payload)


def mail_events(raw):
    """Project the same fixed metadata event fields for a page and a snapshot."""
    window=raw.get('window')
    if window not in WINDOWS:raise ValueError('invalid_window')
    return project_mail({**raw,'edges':[],'events_truncated':False,
                         'edges_truncated':False,'degraded':False},window,skip_shadow=False)


def checked_content(raw, *, content=True):
    if not isinstance(raw,dict):raise ValueError('content_schema')
    for field in ('scope','fingerprint','revision'):
        if not isinstance(raw.get(field),str) or not EVENT_KEY.fullmatch(raw[field]):raise ValueError('content_identity')
    event=mail_events({'status':'available','window':'all','scope':raw['scope'],'events':[raw.get('event')]})['events'][0]
    result={k:raw[k] for k in ('scope','fingerprint','revision')};result['event']=event
    if content:
        if (not isinstance(raw.get('subject'),str) or len(raw['subject'])>512 or
                not isinstance(raw.get('body'),str) or len(raw['body'].encode())>65536 or
                any(type(raw.get(k)) is not bool for k in ('subject_truncated','body_truncated'))):raise ValueError('content_bounds')
        result.update({k:raw[k] for k in ('subject','body','subject_truncated','body_truncated')})
    return result


_UNSET = object()


class MailMessageMismatch(Exception):
    """The event is a current, valid delivery of a different Mail (#949)."""


def mail_fingerprint(scope, message_id):
    # The same per-message digest graph_data.mobile_mail_detail returns. The
    # relay can confirm the Mail id a notification carried without any id
    # leaving the reader.
    return hashlib.sha256(f'{scope}:{message_id}'.encode()).hexdigest()[:32]


def _check_mail_instance(raw, expected_instance):
    if expected_instance is _UNSET:
        return
    if not isinstance(raw, dict):
        raise ValueError('mail_instance_mismatch')
    raw_scoped = raw.get('scope_mode') == 'instance' or raw.get('mail_instance_id') is not None
    raw_instance = normalize_mail_instance_id(raw.get('mail_instance_id'))
    if expected_instance == '':
        raise ValueError('mail_instance_mismatch')
    if expected_instance is not None:
        if raw_instance != expected_instance:
            raise ValueError('mail_instance_mismatch')
    elif raw_scoped:
        raise ValueError('mail_instance_mismatch')


class MobileMailStore:
    """Reader-memory-only bodies and issued metadata; neither authorizes a read.

    Every tap revalidates the current canonical delivery and content revision.
    Cache entries contain their own metadata and expire together. The issued
    key registry is only an additional disclosure bound, never an auth token.
    """
    def __init__(self,upstream,*,clock=time.time,capacity=2000,budget=32*1024*1024):
        self.upstream,self.clock,self.capacity,self.budget=upstream,clock,capacity,budget
        self._lock=threading.RLock();self._issued=OrderedDict();self._cache=OrderedDict()
        self._scope=None;self._instance=_UNSET;self._generation=0;self._bytes=0;self._status='idle';self._reason=None
        self._generations={};self._max_generation=0;self._scope_generation=0
        self._stop=threading.Event();self._thread=None;self._next_sweep=0;self._closed=False

    def _clear(self):
        self._issued.clear();self._cache.clear();self._bytes=0;self._generation+=1

    def _expire(self):
        now=self.clock()
        for key,value in list(self._issued.items()):
            if value[0]<=now:self._issued.pop(key,None)
        for key,(expiry,size,_) in list(self._cache.items()):
            if expiry<=now:self._cache.pop(key,None);self._bytes-=size

    def _register(self,scope,window,events,*,instance=_UNSET,generation=None,allow_same_scope=False):
        with self._lock:
            if self._closed:raise LookupError('reader_stopped')
            scope_changed=(
                self._scope!=scope
                or instance is not _UNSET and self._instance is not _UNSET and self._instance!=instance
            )
            if generation is not None:
                if allow_same_scope:
                    if generation<self._scope_generation:
                        return False
                    if scope_changed and (self._scope is not None or self._instance is not _UNSET) and generation<=self._max_generation:
                        return False
                else:
                    if generation<self._generations.get(window,0):
                        return False
                    if generation<self._max_generation and scope_changed and (self._scope is not None or self._instance is not _UNSET):
                        return False
            if scope_changed:
                self._clear();self._scope=scope;self._status='idle';self._next_sweep=0
                if generation is not None:
                    self._scope_generation=generation
            if instance is not _UNSET:
                self._instance=instance
            if generation is not None:
                self._generations[window]=max(self._generations.get(window,0),generation)
                self._max_generation=max(self._max_generation,generation)
            self._expire()
            for event in events:
                self._issued[(window,event['key'])]=(self.clock()+600,dict(event))
                self._issued.move_to_end((window,event['key']))
            while len(self._issued)>2000:self._issued.popitem(last=False)
            return True

    def observe(self,snapshot,*,expected_instance=_UNSET,generation=None):
        if expected_instance is not _UNSET:
            with self._lock:
                if (not self._closed
                        and (generation is None or generation>=self._max_generation)
                        and self._instance!=expected_instance):
                    self._clear();self._scope=None;self._instance=expected_instance
                    self._status='idle';self._next_sweep=0
                    if generation is not None:
                        self._scope_generation=generation
                        self._max_generation=max(self._max_generation,generation)
                        window=snapshot.get('window')
                        if window in WINDOWS:
                            self._generations[window]=max(self._generations.get(window,0),generation)
        if snapshot.get('sources',{}).get('mail',{}).get('status')!='available':return False
        timeline=snapshot.get('timeline',{})
        try:
            raw={'status':'available','window':snapshot['window'],'scope':timeline.get('scope'),
                 'next_cursor':timeline.get('next_cursor'),'events':timeline.get('mail')}
            value=mail_events(raw)
        except (ValueError,TypeError,KeyError):return False
        return self._register(value['scope'],snapshot['window'],value['events'],
                              instance=expected_instance,generation=generation)

    def page(self,window,cursor=None,*,pair=None,direction='both',expected_instance=_UNSET,generation=None,include_shadow=False,preview=False):
        with self._lock:
            expected=self._instance if expected_instance is _UNSET else expected_instance
        raw=self.upstream.mail_page(window,cursor,pair=pair,direction=direction,include_shadow=include_shadow,
                                    **({'preview':True} if preview else {}))
        _check_mail_instance(raw,expected)
        value=mail_events(raw)
        if raw.get('pair')!=(list(pair) if pair else None) or raw.get('direction')!=direction:raise ValueError('page_context')
        if not self._register(value['scope'],window,value['events'],
                              instance=expected,generation=generation,allow_same_scope=True):
            raise ValueError('mail_instance_mismatch')
        if preview:
            previews=raw.get('previews',{})
            for event in value['events']:
                snippet=previews.get(event['key']) if isinstance(previews,dict) else None
                if isinstance(snippet,(list,tuple)) and len(snippet)==2 and all(isinstance(s,str) for s in snippet):
                    event.update(subject=snippet[0][:160],excerpt=snippet[1][:120])
        return {'window':window,'events':value['events'],'scope':value['scope'],
                'next_cursor':value['next_cursor'],'pair':raw['pair'],'direction':direction}

    def _put(self,item,generation):
        # Count serialized content+metadata bytes, not Python RSS.
        encoded=len(json.dumps(item,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode())
        with self._lock:
            if self._closed or generation!=self._generation or item['scope']!=self._scope:return False
            self._expire();key=item['fingerprint']
            if key in self._cache:self._bytes-=self._cache.pop(key)[1]
            now=self.clock();expiry=min(now+86400,item['event']['event_at']+86400)
            if expiry<=now or encoded>self.budget:return False
            evicted=False
            while self._cache and (len(self._cache)>=self.capacity or self._bytes+encoded>self.budget):
                self._bytes-=self._cache.popitem(last=False)[1][1];evicted=True
            self._cache[key]=(expiry,encoded,deepcopy(item));self._bytes+=encoded
            return not evicted

    def _issued_event(self,window,key):
        with self._lock:
            self._expire();issued=self._issued.get((window,key))
            if self._closed or issued is None:raise LookupError('event_not_issued_or_expired')
            return dict(issued[1]),self._scope,self._generation,self._instance

    def subject(self,window,key,*,expected_instance=_UNSET):
        expected,scope,generation,stored_instance=self._issued_event(window,key)
        expected_inst=stored_instance if expected_instance is _UNSET else expected_instance
        raw=self.upstream.message(window,key,'subject')
        _check_mail_instance(raw,expected_inst)
        if not isinstance(raw,dict) or raw.get('scope')!=scope or raw.get('event')!=expected:
            raise LookupError('event_changed')
        subject=raw.get('subject')
        if not isinstance(subject,str) or len(subject)>160:raise ValueError('content_bounds')
        importance=raw.get('importance')
        with self._lock:
            if self._closed or self._generation!=generation:raise LookupError('reader_generation_changed')
        return {'subject':subject,'importance':importance if importance in ('high','urgent') else 'normal'}

    def message(self,window,key,*,expected_instance=_UNSET,message_id=None):
        if message_id is not None and (type(message_id) is not int or message_id<=0):raise ValueError('message_id')
        expected,scope,generation,stored_instance=self._issued_event(window,key)
        expected_inst=stored_instance if expected_instance is _UNSET else expected_instance
        shadow=next((n for n in (expected.get('source'),expected.get('target'))
                     if isinstance(n,str) and _is_peer_shadow_name(n)),None)
        def read_mode(mode):
            return (self.upstream.message(window,key,mode,shadow=shadow)
                    if shadow is not None else self.upstream.message(window,key,mode))
        try:
            rev_raw=read_mode('revision')
            _check_mail_instance(rev_raw,expected_inst)
            revision=checked_content(rev_raw,content=False)
            if revision['scope']!=scope:
                with self._lock:
                    if generation==self._generation:self._clear();self._scope=None
                raise LookupError('event_scope_changed')
            if revision['event']!=expected:raise LookupError('event_changed')
            # A different Mail is a valid read, not a stale one: it raises past
            # the handler below and leaves the cache intact.
            if message_id is not None and revision['fingerprint']!=mail_fingerprint(scope,message_id):
                raise MailMessageMismatch('different_mail')
            with self._lock:
                cached=self._cache.get(revision['fingerprint'])
                item=deepcopy(cached[2]) if cached and cached[2]['revision']==revision['revision'] else None
                if item is not None:self._cache.move_to_end(revision['fingerprint'])
            if item is None:
                content_raw=read_mode('content')
                _check_mail_instance(content_raw,expected_inst)
                item=checked_content(content_raw)
                if any(item[k]!=revision[k] for k in ('scope','event','fingerprint','revision')):raise LookupError('message_changed_during_read')
                # Older metadata events are valid on demand, outside the cache.
                if item['event']['event_at']>=self.clock()-86400:self._put(item,generation)
            else:item['event']=expected  # one cached message can have several to/cc rows
            with self._lock:
                if self._closed or generation!=self._generation:raise LookupError('reader_generation_changed')
            return {k:item[k] for k in ('event','subject','body','subject_truncated','body_truncated')}
        except (OSError,ValueError,LookupError,TypeError,KeyError):
            with self._lock:
                # A failed canonical check must never leave stale bodies usable.
                if generation==self._generation:
                    self._cache.clear();self._bytes=0;self._status='unavailable';self._reason='revalidation_failed'
            raise

    def progress(self):
        with self._lock:
            self._expire()
            return {'status':self._status,'messages':len(self._cache),'logical_bytes':self._bytes,
                    'max_messages':self.capacity,'max_logical_bytes':self.budget,'reason':self._reason}

    def start_warm(self):
        with self._lock:
            if (self._closed or self._scope is None or self.clock()<self._next_sweep or
                    self._thread is not None and self._thread.is_alive()):return
            self._status='warming';self._reason=None
            self._thread=threading.Thread(target=self._warm,args=(self._generation,self._scope,self._instance),daemon=True)
            self._thread.start()

    def _warm(self,generation,scope,expected_instance=_UNSET):
        start=time.monotonic();cursor=None;seen=set();complete=False;reason=None
        try:
            for _ in range(63):
                if self._stop.is_set() or time.monotonic()-start>=120:reason='time_limit';break
                with self._lock:
                    if generation!=self._generation:return
                raw=self.upstream.cache_page(cursor)
                if not isinstance(raw,dict):raise ValueError('cache_scope')
                _check_mail_instance(raw,expected_instance)
                if raw.get('scope')!=scope:
                    with self._lock:
                        if generation==self._generation:
                            self._clear();self._scope=None;self._status='unavailable';self._reason='scope_changed'
                    return
                batch=rows(raw,'items',min(512,2000-len(seen)))
                if type(raw.get('complete')) is not bool:raise ValueError('cache_schema')
                for row in batch:
                    item=checked_content(row)
                    if item['scope']!=scope or item['event']['event_at']>self.clock():raise ValueError('cache_identity')
                    if not self._put(item,generation):reason='capacity_or_expiry'
                    seen.add(item['fingerprint'])
                if len(seen)>2000:raise ValueError('cache_count')
                cursor=raw.get('next_cursor')
                if cursor is not None and (not isinstance(cursor,str) or not EVENT_KEY.fullmatch(cursor)):raise ValueError('cache_cursor')
                if raw.get('reason'):reason='upstream_partial'
                if raw['complete']:
                    if cursor is not None:raise ValueError('cache_cursor')
                    complete=True;break
                if cursor is None:reason=reason or 'upstream_partial';break
                if self._stop.wait(.025):return
            if not complete:reason=reason or 'page_or_time_limit'
            with self._lock:
                if generation!=self._generation or self._closed:return
                if complete:
                    for key in list(self._cache):
                        if key not in seen:self._bytes-=self._cache.pop(key)[1]
                self._status='ready' if complete and reason is None else 'partial';self._reason=reason
        except (OSError,ValueError,LookupError,TypeError,KeyError):
            with self._lock:
                if generation==self._generation:
                    self._cache.clear();self._bytes=0;self._status='unavailable';self._reason='upstream_unavailable'
        finally:
            with self._lock:self._next_sweep=self.clock()+60

    def close(self):
        with self._lock:self._closed=True;self._clear();self._scope=None;self._stop.set();thread=self._thread
        if thread is not None:thread.join(3)
