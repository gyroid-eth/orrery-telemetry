"""Opt-in, owner-bound Web Push. No optional imports or writes while disabled.

The observer reads the same bounded roster/history adapters as the phone. It
never reads Mail storage or terminal files, and never treats process exit as
turn completion. Network publication is injectable for offline tests.
"""
from __future__ import annotations

import base64
from collections import OrderedDict
import hashlib
import http.client
import importlib.metadata
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import ssl
import stat
import tempfile
import threading
import time
from types import SimpleNamespace
from urllib.parse import urlsplit

VERSION = '2.5.0'
MAX_JSON = 16384
MAX_DEVICES, MAX_AGENTS, MAX_PENDING, MAX_SENT = 8, 128, 64, 512
INTERVAL, MAX_AGE, MAX_ATTEMPTS = 5, 120, 3
ROSTER_CACHE_TTL = 20.0
NAME = re.compile(r'[A-Za-z][A-Za-z0-9_-]{0,95}\Z')
ENDPOINT = re.compile(r'https://fcm\.googleapis\.com/(?:fcm/send|wp)/[A-Za-z0-9_:-]{16,1024}\Z')


class PushError(ValueError):
    """Fixed public code; never contains subscription, keys, paths or text."""
    def __init__(self, code, *, status=409):
        super().__init__(code)
        self.status = status


class ObservedRoster:
    """Projected roster paired with its transport-assigned observation sequence."""
    __slots__ = ('agents', 'seq')

    def __init__(self, agents, seq):
        self.agents = agents
        self.seq = seq


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


try:
    from dashboard.mobile_projection import normalize_mail_instance_id
except ModuleNotFoundError:
    from mobile_projection import normalize_mail_instance_id


def identity(agent):
    if isinstance(agent.get('_push_id'), str) and re.fullmatch(r'[a-f0-9]{64}', agent['_push_id']):
        return agent['_push_id']
    instance = normalize_mail_instance_id(agent.get('mail_instance_id'))
    number = agent.get('mail_agent_id')
    if instance is not None and type(number) is int and number > 0:
        return digest([instance, number])
    return None


def _unique_identities(agents):
    counts = {}
    for agent in agents:
        key = identity(agent)
        if key:
            counts[key] = counts.get(key, 0) + 1
    return {key for key, count in counts.items() if count == 1}


def project_roster(raw):
    try:
        from dashboard.mobile_projection import project_agents
    except ModuleNotFoundError:
        from mobile_projection import project_agents
    projected = project_agents(raw)
    scoped = isinstance(raw, dict) and (
        raw.get('scope_mode') == 'instance' or 'mail_instance_id' in raw
    )
    for source, agent in zip(raw['agents'], projected):
        # Legacy Mail reserves names permanently; its roster has no I/A.
        # Keep choices by that canonical name, but reset observations whenever
        # the tmux creation generation changes. Fresh and instance-scoped
        # rosters use their actual I/A; rows without a valid Mail identity
        # remain safely unsubscribed rather than breaking the roster.
        if (identity(agent) is None and not scoped
                and 'mail_instance_id' not in source and 'mail_agent_id' not in source):
            scope = source.get('project_key')
            agent['_push_id'] = digest(['legacy', scope if isinstance(scope, str) else None, agent['name']])
        agent['_generation'] = source.get('created')
    return projected


def dependency_ready():
    try:
        return importlib.metadata.version('pywebpush') == VERSION
    except importlib.metadata.PackageNotFoundError:
        return False


def runtime_python(root):
    """Only the exact installer-owned optional environment; no arbitrary path."""
    root=Path(root)
    path=root/'mobile-push-runtime.json'
    try:info=path.lstat()
    except FileNotFoundError:return None
    if (not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid()
            or info.st_mode&0o077 or info.st_size>4096):
        raise PushError('runtime_unsafe')
    try:value=json.loads(path.read_bytes())
    except (OSError,ValueError):raise PushError('runtime_invalid') from None
    if (not isinstance(value,dict) or set(value)!={'version','python','candidate'} or value['version']!=1
            or not isinstance(value['candidate'],str) or not re.fullmatch(r'[a-f0-9]{20}',value['candidate'])):
        raise PushError('runtime_invalid')
    expected=root/'deps/mobile-push'/value['candidate']/'bin/python'
    if value['python']!=str(expected) or not os.access(expected,os.X_OK):
        raise PushError('runtime_invalid')
    return str(expected)


def subscription(value):
    if (not isinstance(value, dict) or set(value) - {'endpoint', 'expirationTime', 'keys'}
            or not isinstance(value.get('endpoint'), str) or not ENDPOINT.fullmatch(value['endpoint'])
            or not isinstance(value.get('keys'), dict) or set(value['keys']) != {'auth', 'p256dh'}):
        raise PushError('subscription_invalid')
    for name, length in (('p256dh', 65), ('auth', 16)):
        encoded = value['keys'][name]
        if not isinstance(encoded, str) or not re.fullmatch(r'[A-Za-z0-9_-]{20,100}={0,2}', encoded):
            raise PushError('subscription_invalid')
        try:
            raw = base64.urlsafe_b64decode(encoded + '=' * (-len(encoded) % 4))
        except ValueError:
            raise PushError('subscription_invalid') from None
        if len(raw) != length or name == 'p256dh' and raw[0] != 4:
            raise PushError('subscription_invalid')
    return {'endpoint': value['endpoint'], 'keys': dict(value['keys'])}


def preview(text):
    """Conservative plain-text preview, never code, images or sensitive lines."""
    if not isinstance(text, str):
        return ''
    text = text[:4096]
    if any(not (c.isprintable() or c.isspace()) for c in text):
        return ''
    sensitive = r'(?i)(token|secret|password|credential|bearer|api[ _-]?key|private.key|sk-[\w-]+)'
    path = r'(^|[\s\x22\x27(=])(?:/\S|~[/\\]|[A-Za-z]:[/\\])'
    if (re.search(sensitive, text) or re.search(path, text) or re.search(r'[A-Za-z0-9_+/=-]{24,}', text)
            or '`' in text or '/' in text or '\\' in text or '![' in text or '<' in text):
        return ''
    return re.sub(r'\s+', ' ', ''.join(c for c in text if c.isprintable() or c.isspace())).strip()[:600]


def demo_name(name, state):
    """Phone Demo's host/extra-word rules on canonical ASCII agent names.

    Agent names contain no home paths, prompts, ANSI or wide characters; the
    other display-mask rules cannot match them. Routing keeps the raw name.
    """
    if not state['on']:
        return name
    identity = state.get('identity') or {}
    spans, lower = [], name.lower()
    for values, host in [(identity.get('hosts', []), True), (state.get('words', []), False)]:
        words = {}
        for word in values:
            if isinstance(word, str) and len(word.strip()) >= 2:
                words.setdefault(word.strip().lower(), word.strip())
        for original in sorted(words.values(), key=len, reverse=True):
            word = original.lower()
            boundary = r'[A-Za-z0-9-]' if host else r'[A-Za-z0-9_]' if re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_ .'-]*", original) else None
            start = lower.find(word)
            while start >= 0:
                end = start + len(word)
                before, after = name[start-1:start] if start else '', name[end:end+1]
                if (not boundary or not (re.fullmatch(boundary, before) or re.fullmatch(boundary, after))) and not any(start < b and end > a for a, b in spans):
                    spans.append((start, end))
                start = lower.find(word, start+1)
    return ''.join('*' if any(a <= i < b for a, b in spans) else char for i, char in enumerate(name))


class SafeTransport:
    """pywebpush's session protocol, with pinned public IP + original TLS SNI.

    No requests proxy/environment, second DNS lookup, redirects or retry. Even
    allowed provider DNS must contain only global addresses. The socket talks
    only to a checked address; the certificate is checked for the fixed host.
    """
    def post(self, url, *, headers, data, timeout=None, **kwargs):
        if not ENDPOINT.fullmatch(url):
            raise PushError('destination_denied')
        parsed = urlsplit(url)
        addresses = socket.getaddrinfo(parsed.hostname, 443, type=socket.SOCK_STREAM)
        def public(address):
            ip=ipaddress.ip_address(address)
            return ip.is_global and not ip.is_multicast and not ip.is_reserved
        if not addresses or any(not public(row[4][0]) for row in addresses):
            raise PushError('destination_denied')
        address = addresses[0][4][0]
        class Pinned(http.client.HTTPSConnection):
            def connect(self):
                raw = socket.create_connection((address, 443), timeout=5)
                try:
                    self.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=parsed.hostname)
                except BaseException:
                    raw.close()
                    raise
        conn = Pinned(parsed.hostname, timeout=5)
        try:
            conn.request('POST', parsed.path, body=data, headers=headers)
            response = conn.getresponse()
            response.read(4096)  # Do not retain or log provider error prose.
            return SimpleNamespace(status_code=response.status, text='', reason='', headers={})
        finally:
            conn.close()


def publish(sub, payload, key_file, contact):
    """Only called for opted-in devices; cryptography/VAPID stay in pywebpush."""
    from pywebpush import webpush, WebPushException
    try:
        response = webpush(subscription(sub), json.dumps(payload, ensure_ascii=False),
                           vapid_private_key=str(key_file), vapid_claims={'sub': contact},
                           content_encoding='aes128gcm', ttl=MAX_AGE, timeout=5,
                           requests_session=SafeTransport())
        return response.status_code
    except WebPushException as exc:
        return exc.response.status_code if exc.response is not None else 503


class PushService:
    def __init__(self, root, owner, origin, roster, history, demo, *, enabled=False,
                 sender=publish, ready=dependency_ready, clock=time.time,
                 roster_ttl=ROSTER_CACHE_TTL):
        self.root, self.owner, self.origin = Path(root), owner, origin
        self.roster, self.history, self.demo = roster, history, demo
        self.enabled, self.sender, self.ready, self.clock = enabled, sender, ready, clock
        self._roster_ttl = float(roster_ttl)
        self.lock = threading.RLock()
        self.observer_lock = threading.Lock()
        self._roster_cond = threading.Condition(threading.RLock())
        self._roster_cache = None
        self._roster_cached_at = None
        self._roster_cached_seq = 0
        self._roster_seq = 0
        self._roster_flight = None
        self._on_roster_join = None
        self._before_waiter_consume = None
        self.devices, self.sent = {}, OrderedDict()
        self.previous, self.pending = {}, OrderedDict()
        self.stop = threading.Event()
        self.thread = None
        self.error = False
        self.last_tick = None
        if enabled:
            try:
                self._load()
                if self.devices:self._read('vapid.pem')
            except (OSError, ValueError, KeyError, TypeError):
                self.error = True

    def _directory(self, create=False):
        if create:
            self.root.mkdir(parents=True, mode=0o700, exist_ok=True)
        info = self.root.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise PushError('storage_unsafe')

    def _read(self, name):
        self._directory()
        fd = os.open(self.root / name, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or info.st_mode & 0o077 or info.st_size > 256*1024):
                raise PushError('storage_unsafe')
            return os.read(fd, 256*1024+1)
        finally:
            os.close(fd)

    def _write(self, name, data):
        self._directory(create=True)
        target = self.root / name
        if target.exists() or target.is_symlink():
            self._read(name)  # Reject unsafe old files before replacing them.
        fd, temporary = tempfile.mkstemp(prefix='.push-', dir=self.root)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, 'wb') as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, target)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)

    def _load(self):
        try:
            value = json.loads(self._read('subscriptions.json'))
        except FileNotFoundError:
            return
        if (set(value) != {'owner', 'devices', 'sent'} or value['owner'] != digest([self.owner,self.origin])
                or not isinstance(value['devices'], dict) or len(value['devices']) > MAX_DEVICES
                or not isinstance(value['sent'], list) or len(value['sent']) > MAX_SENT):
            raise PushError('storage_invalid')
        for key, device in value['devices'].items():
            sub = subscription(device['subscription'])
            if (key != digest(sub['endpoint']) or set(device) != {'subscription','reply_needed','previews','agents'}
                    or any(type(device[k]) is not bool for k in ('reply_needed','previews'))
                    or not isinstance(device['agents'],dict) or len(device['agents']) > MAX_AGENTS
                    or any(not re.fullmatch(r'[a-f0-9]{64}', k) or not NAME.fullmatch(v) for k,v in device['agents'].items())):
                raise PushError('storage_invalid')
        if any(not isinstance(k,str) or not re.fullmatch(r'[a-f0-9]{64}',k) for k in value['sent']):
            raise PushError('storage_invalid')
        self.devices = value['devices']
        self.sent = OrderedDict.fromkeys(value['sent'])

    def _save(self):
        try:
            self._write('subscriptions.json', json.dumps({'owner':digest([self.owner,self.origin]),
                        'devices':self.devices,'sent':list(self.sent)},separators=(',',':')).encode())
        except (OSError,ValueError):
            self.error = True
            raise PushError('storage_unavailable') from None

    def capability(self):
        available = (self.enabled and not self.error and self.ready()
                     and bool(re.fullmatch(r'[^@\s]+@[^@\s]+\.[^@\s]+',self.owner)))
        return {'available':available, 'reason': '' if available else 'push_unavailable'}

    def public_key(self):
        if not self.capability()['available']:
            raise PushError('push_unavailable')
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.hazmat.primitives import serialization as ser
        with self.lock:
            try:
                key = ser.load_pem_private_key(self._read('vapid.pem'),password=None)
                if not isinstance(key,ec.EllipticCurvePrivateKey) or not isinstance(key.curve,ec.SECP256R1):
                    raise PushError('key_invalid')
            except FileNotFoundError:
                if self.devices:raise PushError('key_unavailable') from None
                key = ec.generate_private_key(ec.SECP256R1())
                self._write('vapid.pem',key.private_bytes(ser.Encoding.PEM,ser.PrivateFormat.PKCS8,ser.NoEncryption()))
            raw = key.public_key().public_bytes(ser.Encoding.X962,ser.PublicFormat.UncompressedPoint)
            return base64.urlsafe_b64encode(raw).decode().rstrip('=')

    def _next_roster_seq_locked(self):
        self._roster_seq += 1
        return self._roster_seq

    def begin_roster_observation(self):
        with self._roster_cond:
            return self._next_roster_seq_locked()

    def _fresh_roster_locked(self):
        if self._roster_cache is None or self._roster_cached_at is None or self._roster_ttl <= 0:
            return None
        age = self.clock() - self._roster_cached_at
        if age < 0:
            self._roster_cache = None
            self._roster_cached_at = None
            return None
        if age <= self._roster_ttl:
            return [dict(a) for a in self._roster_cache]
        return None

    def _has_fresh_roster(self):
        with self._roster_cond:
            return self._fresh_roster_locked() is not None

    def note_roster(self, agents, observed_at=None, *, seq=None):
        if not isinstance(agents, list):
            return False
        sliced = agents[:5000]
        if any(not isinstance(a, dict) for a in sliced):
            return False
        stamp = self.clock() if observed_at is None else observed_at
        snapshot = [dict(a) for a in sliced]
        with self._roster_cond:
            if seq is None:
                seq = self._next_roster_seq_locked()
            elif seq > self._roster_seq:
                self._roster_seq = seq
            if seq <= self._roster_cached_seq:
                return False
            self._roster_cache = snapshot
            self._roster_cached_at = stamp
            self._roster_cached_seq = seq
            self._roster_cond.notify_all()
        return True

    def note_raw_roster(self, raw, observed_at=None, *, seq=None):
        if not self.enabled or self.error:
            return False
        try:
            projected = project_roster(raw)
        except (ValueError, TypeError, KeyError):
            return False
        return self.note_roster(projected, observed_at=observed_at, seq=seq)

    def _fetch_roster(self, *, allow_cached=True, observed=None):
        for _ in range(4):
            with self._roster_cond:
                if allow_cached:
                    cached = self._fresh_roster_locked()
                    if cached is not None:
                        return cached
                flight = self._roster_flight
                can_join = False
                if flight is not None:
                    if allow_cached:
                        can_join = True
                    else:
                        now = self.clock()
                        ref = now if observed is None else observed
                        flight_started = flight['started']
                        can_join = (
                            (0 <= ref - flight_started <= INTERVAL and 0 <= now - flight_started <= 30)
                            or (ref <= flight_started <= now and now - flight_started <= 30)
                        )
                if can_join:
                    if callable(self._on_roster_join):
                        self._on_roster_join()
                    while not flight['done']:
                        if allow_cached:
                            cached = self._fresh_roster_locked()
                            if cached is not None:
                                return cached
                        self._roster_cond.wait()
                    if callable(self._before_waiter_consume):
                        self._before_waiter_consume()
                    if flight['error'] is not None:
                        err = flight['error']
                        if isinstance(err, PushError):
                            raise PushError(str(err), status=err.status)
                        raise err
                    if flight['superseded'] or flight['seq'] < self._roster_cached_seq:
                        cached = self._fresh_roster_locked()
                        if cached is not None and (allow_cached or self._roster_cached_seq > flight['seq']):
                            return cached
                        continue
                    return [dict(a) for a in flight['result']]
                if flight is not None:
                    while not flight['done']:
                        self._roster_cond.wait()
                    continue
                started = self.clock()
                start_seq = self._next_roster_seq_locked()
                flight = {
                    'done': False,
                    'result': None,
                    'error': None,
                    'superseded': False,
                    'started': started,
                    'seq': start_seq,
                }
                self._roster_flight = flight

            result = None
            error = None
            obs_seq = start_seq
            try:
                raw_roster = self.roster()
                if isinstance(raw_roster, ObservedRoster):
                    if isinstance(raw_roster.seq, int) and raw_roster.seq > 0:
                        obs_seq = raw_roster.seq
                    raw_roster = raw_roster.agents
                if not isinstance(raw_roster, list):
                    raise TypeError('roster_invalid')
                sliced = raw_roster[:5000]
                if any(not isinstance(a, dict) for a in sliced):
                    raise TypeError('roster_invalid')
                result = [dict(a) for a in sliced]
            except TimeoutError:
                error = PushError('roster_timeout', status=503)
            except OSError:
                error = PushError('roster_unavailable', status=503)
            except PushError as exc:
                error = exc
            except (ValueError, TypeError):
                error = PushError('roster_unavailable', status=503)
            except BaseException as exc:
                error = exc
            finally:
                finished = self.clock() if error is None else None
                superseded = False
                newer_cached = None
                return_result = None
                with self._roster_cond:
                    if obs_seq > self._roster_seq:
                        self._roster_seq = obs_seq
                    if error is None:
                        elapsed = finished - started
                        if elapsed > 30 or (observed is not None and finished - observed > 30):
                            error = PushError('roster_timeout', status=503)
                        elif elapsed < 0 or (observed is not None and finished - observed < 0):
                            if self._roster_cached_at is not None and finished < self._roster_cached_at:
                                self._roster_cache = None
                                self._roster_cached_at = None
                            error = PushError('roster_unavailable', status=503)
                        elif obs_seq < self._roster_cached_seq:
                            superseded = True
                            newer_cached = self._fresh_roster_locked()
                        elif obs_seq > self._roster_cached_seq or self._roster_cache is None:
                            self._roster_cache = result
                            self._roster_cached_at = finished
                            self._roster_cached_seq = obs_seq
                    if error is None and superseded and newer_cached is not None:
                        flight['result'] = newer_cached
                        flight['seq'] = self._roster_cached_seq
                        flight['error'] = None
                        flight['superseded'] = False
                        return_result = [dict(a) for a in newer_cached]
                    elif error is None and superseded:
                        flight['result'] = None
                        flight['seq'] = obs_seq
                        flight['error'] = None
                        flight['superseded'] = True
                    else:
                        flight['result'] = result if error is None else None
                        flight['seq'] = obs_seq
                        flight['error'] = error
                        flight['superseded'] = False
                        if error is None:
                            return_result = [dict(a) for a in result]
                    flight['done'] = True
                    if self._roster_flight is flight:
                        self._roster_flight = None
                    self._roster_cond.notify_all()
            if error is not None:
                raise error
            if superseded and return_result is None:
                continue
            return return_result
        raise PushError('roster_unavailable', status=503)

    def _cached_roster(self):
        return self._fetch_roster(allow_cached=True)

    def _resolve_agent(self, name):
        if not isinstance(name,str) or not NAME.fullmatch(name):
            raise PushError('agent_unavailable')
        roster = self._cached_roster()
        unique = _unique_identities(roster)
        active = {k for a in roster if not a.get('retired') and (k := identity(a)) in unique}
        rows = [a for a in roster if a.get('name') == name and not a.get('retired')]
        if len(rows) != 1 or identity(rows[0]) not in unique:
            raise PushError('agent_unavailable')
        return identity(rows[0]), active

    def _agent(self, name):
        return self._resolve_agent(name)[0]

    def call(self, operation, value):
        if not self.capability()['available']:
            raise PushError('push_unavailable')
        fields = {'key':set(),'status':{'subscription','agent'},'remove':{'subscription'},
                  'save':{'subscription','agent','reply_needed','finished','previews'}}
        if operation not in fields or not isinstance(value,dict) or set(value) != fields[operation]:
            raise PushError('request_invalid')
        key, active_keys = self._resolve_agent(value['agent']) if operation in {'status','save'} else (None, set())
        with self.lock:
            if operation == 'key':
                return {'key':self.public_key()}
            sub = subscription(value['subscription'])
            device_id = digest(sub['endpoint'])
            device = self.devices.get(device_id)
            if device is not None and device['subscription'] != sub:
                raise PushError('subscription_invalid')
            if operation == 'remove':
                self.devices.pop(device_id,None)
                self.pending = OrderedDict((k,v) for k,v in self.pending.items() if v['device'] != device_id)
                self._save()
                return {'enabled':False}
            if operation == 'save':
                from cryptography.hazmat.primitives.asymmetric import ec
                try:
                    raw=base64.urlsafe_b64decode(sub['keys']['p256dh']+'='*(-len(sub['keys']['p256dh'])%4))
                    ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(),raw)
                except ValueError:
                    raise PushError('subscription_invalid') from None
                if any(type(value[k]) is not bool for k in ('reply_needed','finished','previews')):
                    raise PushError('request_invalid')
                if device is None and len(self.devices) >= MAX_DEVICES:
                    raise PushError('device_limit')
                self._read('vapid.pem')  # A subscription cannot outlive/miss its signing key.
                device = device or {'subscription':sub,'agents':{}}
                device.update(reply_needed=value['reply_needed'],previews=value['previews'])
                stale_same_name = [
                    k for k, nm in device['agents'].items()
                    if nm == value['agent'] and k != key and k not in active_keys
                ]
                for stale in stale_same_name:
                    device['agents'].pop(stale, None)
                if value['finished']:
                    if key not in device['agents'] and len(device['agents']) >= MAX_AGENTS:
                        raise PushError('agent_limit')
                    device['agents'][key] = value['agent']
                else:
                    device['agents'].pop(key,None)
                self.devices[device_id] = device
                self._save()
            return {'enabled':device is not None,'reply_needed':device['reply_needed'] if device else True,
                    'finished':key in device['agents'] if device else False,
                    'previews':device['previews'] if device else False}

    def _latest(self, name, *, require_tail=False):
        try:
            page = self.history(name)
            events = page['events']
            # A user message after the last answer is not a finished response.
            text = [e for e in events if e.get('kind') == 'text' and e.get('role') in {'user','assistant'}]
            if require_tail and (not text or text[-1].get('role') != 'assistant'):
                return None, ''
            answers=[e for e in text if e.get('role')=='assistant']
            if not answers:return '-', ''
            event = answers[-1]
            return event.get('id',''), preview(event.get('text',''))
        except (OSError, ValueError, KeyError, TypeError):
            return None, ''

    def _event(self, agent, kind, event_id, body, expected):
        key, now = identity(agent), self.clock()
        stamp = digest([key,kind,event_id])
        for did, device in self.devices.items():
            if not (device['reply_needed'] if kind == 'reply' else key in device['agents']):
                continue
            token = digest([did,stamp])
            if token in self.sent:
                continue
            self.pending[(did,key,kind)] = {'device':did,'agent':key,'expected':expected,
                'token':token,'name':agent['name'],'body':body,'created':now,'due':now,'attempts':0}
            while len(self.pending) > MAX_PENDING:
                self.pending.popitem(last=False)

    def _reset(self):
        with self.lock:
            self.previous.clear();self.pending.clear();self.last_tick=None

    def _fresh(self, observed):
        if 0 <= self.clock()-observed <= 30:
            return True
        # A blocking adapter or send may span sleep, even within one tick.
        # Discard its snapshot; only the next fresh observation is a baseline.
        self._reset()
        return False

    def tick(self):
        # Never hold the settings lock while adapters/DNS/TLS wait. A slow
        # provider must not prevent the phone from turning notifications off.
        with self.observer_lock:
            observed = self.clock()
            if not self.capability()['available']:
                self._reset();return
            if not self.devices:
                self._reset()
                if not self._has_fresh_roster():
                    try:
                        self._cached_roster()
                    except PushError:
                        pass
                return
            if self.last_tick is None or not 0<=observed-self.last_tick<=30:
                self._reset()
            self.last_tick=observed
            try:
                if self._demo_state() is None:
                    raise PushError('demo_unknown')
                if not self._fresh(observed):return
                agents_slice = self._fetch_roster(allow_cached=False, observed=observed)
            except (OSError,ValueError,TypeError):
                self._reset();return
            if not self._fresh(observed):return
            latest={};reads=[]
            unique = _unique_identities(agents_slice)
            with self.lock:devices=[{**d,'agents':dict(d['agents'])} for d in self.devices.values()]
            for agent in agents_slice:
                if self.stop.is_set():return
                key,act=identity(agent),agent.get('act_state')
                if not key or key not in unique:continue
                old=self.previous.get(key)
                watched=any(key in d['agents'] or d['reply_needed'] and d['previews'] for d in devices)
                want_preview=any(d['reply_needed'] and d['previews'] for d in devices)
                if (old and watched and act=='work' and (act!=old['act'] or old.get('baseline_pending'))
                        or old and watched and act=='wait' and old['armed']
                        or old and want_preview and act=='question' and old['count']<=2):
                    # All history uses share the same least-recently-read queue.
                    reads.append((old.get('history_attempted',0),agent))
            for _,agent in sorted(reads,key=lambda item:item[0])[:8]:
                if self.stop.is_set():return
                latest[agent['name']]=self._latest(agent['name'],require_tail=agent['act_state']!='work')
                self.previous[identity(agent)]['history_attempted']=self.clock()
                if not self._fresh(observed):return
            if not self._fresh(observed):return
            with self.lock:self._observe(agents_slice,latest,unique=unique)
            self._send_pending({identity(a):a.get('act_state') for a in agents_slice if a.get('running') is True and identity(a) in unique},observed)

    def _observe(self,agents,latest,*,unique=None):
        if unique is None:
            unique = _unique_identities(agents[:5000])
        current = {}
        for agent in agents[:5000]:
            key, act = identity(agent), agent.get('act_state')
            if not key or key not in unique or agent.get('running') is not True or act not in {'work','wait','ask','question'}:
                continue
            current[key] = act
            old = self.previous.get(key)
            if old is None or old.get('generation')!=agent.get('_generation'):
                self.previous[key] = {'act':act,'count':2,'armed':False,'baseline':None,'cycle':'initial','generation':agent.get('_generation')}
                continue
            if act != old['act']:
                if act == 'work':
                    old['armed'] = True
                    old['cycle'] = str(self.clock())
                    old['baseline'] = latest.get(agent['name'],(None,''))[0]
                    old['baseline_pending'] = old['baseline'] is None
                elif act=='wait' and old['armed']:
                    old['until']=self.clock()+MAX_AGE
                elif act in {'ask','question'}:
                    old['armed'] = False
                old.update(act=act,count=1)
            else:
                old['count'] += 1
                if act=='work' and old['armed'] and old.get('baseline_pending') and agent['name'] in latest:
                    old['baseline'] = latest[agent['name']][0]
                    old['baseline_pending'] = old['baseline'] is None
            if old['count'] != 2 and not (act=='wait' and old['armed'] and old['count']>=2):
                continue
            if act in {'ask','question'}:
                event_id, body = latest.get(agent['name'],(None,'')) if act=='question' else (None,'')
                if old['baseline'] is None or event_id==old['baseline']:body=''
                fresh_id=event_id if event_id and event_id!='-' and event_id!=old['baseline'] else old['cycle']
                self._event(agent,'reply',[act,fresh_id],body,act)
            elif act == 'wait' and old['armed']:
                event_id, body = latest.get(agent['name'],(None,''))
                if old['baseline'] is not None and event_id and event_id!='-' and event_id != old['baseline']:
                    self._event(agent,'finished',event_id,body,act)
                    old['armed'] = False
                elif old['baseline'] is None or self.clock()>old['until']:
                    old['armed'] = False
        self.previous = {k:v for k,v in self.previous.items() if k in current}

    def _send_pending(self,current,observed):
        budget=4
        with self.lock:pending=list(self.pending.items())
        for slot,event in pending:
            if not self._fresh(observed):return
            now=self.clock()
            if event['attempts']>=MAX_ATTEMPTS or now-event['created']>MAX_AGE:
                with self.lock:self.pending.pop(slot,None)
                continue
            if event['due']>now or not budget or self.stop.is_set():continue
            try:
                demo = self._demo_state()
                if demo is None:
                    self._reset();return
                self._read('vapid.pem')
                if not self._fresh(observed):return
                with self.lock:
                    now=self.clock()
                    device=self.devices.get(event['device'])
                    if (self.error or self.pending.get(slot) is not event or not device
                            or current.get(event['agent'])!=event['expected']
                            or now-event['created']>MAX_AGE or event['attempts']>=MAX_ATTEMPTS):
                        self.pending.pop(slot,None);continue
                    allowed=device['reply_needed'] if slot[2]=='reply' else event['agent'] in device['agents']
                    if not allowed:self.pending.pop(slot,None);continue
                    fallback='Approval requested' if event['expected']=='ask' else 'Question' if slot[2]=='reply' else ''
                    payload={'title':demo_name(event['name'],demo)+(' — Reply needed' if slot[2]=='reply' else ' — Work finished'),
                             'body':event['body'] if not demo['on'] and device['previews'] and event['body'] else fallback,
                             'tag':digest([event['agent'],slot[2]])[:32],'agent':event['name']}
                    sub=dict(device['subscription'])
                if not self._fresh(observed):return
                code=self.sender(sub,payload,self.root/'vapid.pem','mailto:'+self.owner)
            except (OSError,ValueError):code=503
            budget-=1
            with self.lock:
                if self.pending.get(slot) is event:
                    event['attempts']+=1
                    if code in (200,201,202):
                        self.sent[event['token']]=None
                        while len(self.sent)>MAX_SENT:self.sent.popitem(last=False)
                        self._save();self.pending.pop(slot,None)
                    elif code in (404,410):
                        self.devices.pop(event['device'],None);self._save();self.pending.pop(slot,None)
                    elif code==429 or code>=500:event['due']=self.clock()+5*3**event['attempts']
                    else:self.pending.pop(slot,None)
            if not self._fresh(observed):return

    def _demo_state(self):
        value=self.demo()
        return value if isinstance(value,dict) and value.get('supported') is True and type(value.get('on')) is bool else None

    def start(self):
        if not self.capability()['available'] or self.thread:
            return
        def run():
            while not self.stop.wait(INTERVAL):
                try:self.tick()
                except Exception:
                    # Never log provider exceptions or user content. Fail closed
                    # after a persistence/adapter bug rather than loop publication.
                    self.error = True
        self.thread = threading.Thread(target=run,name='mobile-push',daemon=True)
        self.thread.start()

    def close(self):
        self.stop.set()
        if self.thread:self.thread.join(20)
