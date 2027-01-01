"""Local, per-process restart reservations. No bearer or conversation text is stored."""
import hashlib
import json
import re
import secrets
import threading
import time

MODES = dict(access=('normal', 'auto-review', 'full'), browser_mode=('off', 'temporary', 'personal', 'ego'),
             computer_use=('off', 'view', 'control'))
STALE = 'The session changed or review expired. Review changes again.'


def controls(row, existing, available):
    reason = ''
    if not available:
        reason = 'Operator authorization unavailable'
    elif row.get('peer') or row.get('remote'):
        reason = 'Only available on this computer'
    elif (row.get('parent_state') != 'top' or row.get('permission_managed_launch')
          or row.get('history_binding') != 'bound' or not row.get('history_session_id')):
        reason = 'Requires a managed standalone conversation'
    elif row.get('act_state') in ('work','ask','question') or row.get('exit_after_turn') == 'booked':
        reason = 'Wait until the agent is idle'
    elif not row.get('permission_resume_supported'):
        reason = row.get('permission_resume_reason') or 'Resume unavailable'
    result = {}
    dsh = row.get('harness_kind') == 'dsh'
    for key, modes in MODES.items():
        item = existing.get('browser_use' if key == 'browser_mode' else key, {})
        value = item.get('mode' if key == 'browser_mode' else 'value')
        why = reason or item.get('change_reason') or ''
        if key == 'access':
            value = row.get('access_mode', 'normal')
            if dsh:
                value = {'danger-full-access':'full', 'workspace-write':'normal',
                         'auto-review':'auto-review'}.get(row.get('approval_mode'))
                if not row.get('running'):
                    why = why or 'Change access while running'
            else:
                modes = ('normal', 'full')
        elif not item.get('can_change'):
            why = why or 'Unavailable'
        if value not in modes:
            why = why or 'Current setting unavailable'
        options = [v for v in item.get('options', modes) if v in modes and v not in item.get('unavailable', {})]
        result[key] = dict(value=value, options=[] if why else options, can_change=not why, change_reason=why)
    return dict(enabled=not reason, reason=reason, controls=result)


def validate(body):
    if (set(body) != {'session','runtime_mode','open','expected_start','permission','check_only'}
            or body['runtime_mode'] != 'legacy' or body['open'] is not False
            or type(body['check_only']) is not bool):
        raise ValueError('Invalid restart request')
    p = body['permission']
    keys = {'history_session_id','reconfigure'}
    if not body['check_only']:
        keys.add('review')
        if 'operation' in p:
            keys.update(('operation','stop_proof'))
    if set(p) != keys or any(not isinstance(p[k], str) or not re.fullmatch('[A-Za-z0-9_-]{16,256}', p[k])
                              for k in keys - {'history_session_id','reconfigure'}):
        raise ValueError('Invalid review')
    changes = p['reconfigure']
    if (not isinstance(changes, dict) or not changes
            or changes.keys() - MODES.keys() - {'model','effort','personal_browser','browser_auth','browser_profile'}
            or any(not isinstance(v,str) or not v.strip() or len(v)>256
                   for k,v in changes.items() if k != 'personal_browser')
            or any(changes[k] not in MODES[k] for k in changes.keys() & MODES.keys())):
        raise ValueError('Invalid settings')
    return changes


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


class Reviews:
    def __init__(self):
        self.entries = {}
        self.lock = threading.Lock()

    def issue(self, binding, plan):
        now = time.monotonic()
        with self.lock:
            self.entries = {k:v for k,v in self.entries.items() if v['expires'] > now}
            if len(self.entries) >= 512:
                raise ValueError('Too many pending reviews')
            review = secrets.token_urlsafe()
            self.entries[review] = dict(binding=binding, expires=now+90, plan=plan, phase='review')
            return dict(ok=True, review=review, expires_in=90, **plan)

    def take(self, key, phase, **expected):
        with self.lock:
            entry = self.entries.get(key)
            if (not entry or entry['phase'] != phase or entry['expires'] <= time.monotonic()
                    or any(entry.get(k) != v for k,v in expected.items())):
                raise ValueError(STALE)
            return self.entries.pop(key)

    def advance(self, entry, phase, **extra):
        key = secrets.token_urlsafe()
        with self.lock:
            self.entries[key] = dict(entry, phase=phase, **extra)
        return key


reviews = Reviews()
