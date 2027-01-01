"""Opt-in, owner-bound Web Push. No optional imports or writes while disabled.

The observer reads the same bounded roster/history adapters as the phone. It
never reads Mail storage or terminal files, and never treats process exit as
turn completion. Network publication is injectable for offline tests.
"""
from __future__ import annotations

import base64
import fcntl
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
PEER_INTERVAL = 30  # How often to ask about the agents on the other computers.
MACHINE = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z')
NAME = re.compile(r'[A-Za-z][A-Za-z0-9_-]{0,95}\Z')
ENDPOINT = re.compile(r'https://fcm\.googleapis\.com/(?:fcm/send|wp)/[A-Za-z0-9_:-]{16,1024}\Z')


class PushError(ValueError):
    """Fixed public code; never contains subscription, keys, paths or text."""
    def __init__(self, code, *, status=409):
        super().__init__(code)
        self.status = status


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


try:
    from dashboard.mobile_projection import normalize_mail_instance_id
except ModuleNotFoundError:
    from mobile_projection import normalize_mail_instance_id


def valid_recipient(value):
    if not isinstance(value, str):
        return False
    name, sep, slug = value.partition('@')
    return bool(NAME.fullmatch(name) and (not sep or MACHINE.fullmatch(slug)))


def peer_identity(machine, row):
    instance = normalize_mail_instance_id(machine.get('mail_instance_id'))
    number = str(row.get('id'))
    if instance and re.fullmatch(r'[1-9][0-9]{0,17}', number):
        return digest([instance, int(number)])
    return None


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
    if value['python']!=str(expected):
        raise PushError('runtime_invalid')
    # Gone, for example with the Python it was built on. Phone access goes on without notifications.
    return str(expected) if os.access(expected,os.X_OK) else None


def preparing(root):
    """True while mobile_push_install puts the parts in place."""
    try:
        with open(Path(root)/'deps/mobile-push/.lock') as lock:
            fcntl.flock(lock,fcntl.LOCK_SH|fcntl.LOCK_NB)
    except FileNotFoundError:return False
    except OSError:return True
    return False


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
                           headers={'Urgency': 'high'},  # A phone at rest gets others only after they expire.
                           requests_session=SafeTransport())
        return response.status_code
    except WebPushException as exc:
        return exc.response.status_code if exc.response is not None else 503


class PushService:
    def __init__(self, root, owner, origin, roster, history, demo, *, enabled=False,
                 sender=publish, ready=dependency_ready, clock=time.time, live_roster=None):
        self.preparing = lambda: False
        self.root, self.owner, self.origin = Path(root), owner, origin
        self.roster, self.history, self.demo = roster, history, demo
        self.stickers = None
        self.sticker_summary = None
        self.sticker_pending = None
        self.sticker_origin = None
        self.sticker_revision = None
        self.live_roster = live_roster
        self.peers = None          # () -> who waits on the other computers
        self.peer_stickers = None  # (machine) -> its unanswered stickers
        self.peer_seen = {}        # machine -> {'agents': {name: state}, 'stickers': (origin, revision)}
        self.peer_generation = 0
        self.peer_pending = OrderedDict()
        self.model_results = lambda: ()
        self.model_jobs = OrderedDict()  # (machine, receipt) -> deadline, in memory only
        self.peer_due = 0
        self.peer_answered = float('-inf')  # When this phone last answered an agent on another computer.
        self.peer_thread = None
        self.enabled, self.sender, self.ready, self.clock = enabled, sender, ready, clock
        self.lock = threading.RLock()
        self.observer_lock = threading.Lock()
        self.devices, self.sent = {}, OrderedDict()
        self.previous, self.pending = {}, OrderedDict()
        self.stop = threading.Event()
        self.thread = None
        self.error = False
        self.last_tick = None
        self._demo_failed = False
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
                    or any(not re.fullmatch(r'[a-f0-9]{64}', k) or not valid_recipient(v) for k,v in device['agents'].items())):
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
        return {'available':available, 'reason': '' if available else 'push_preparing' if self.preparing() else 'push_unavailable'}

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

    def _resolve_agent(self, name):
        if not valid_recipient(name):
            raise PushError('agent_unavailable')
        try:
            if '@' in name:
                base, slug = name.split('@')
                machines = self.peers()['machines'] if self.peers else []
                keys = [peer_identity(m, a) for m in machines if m['fresh'] and m['slug'] == slug
                        for a in m['agents'] if a['name'] == base]
                if len(keys) != 1 or not keys[0]:
                    raise PushError('agent_unavailable')
                return keys[0], set(keys)
            roster = self.roster()
        except TimeoutError:
            raise PushError('roster_timeout', status=503) from None
        except PushError:
            raise
        except (OSError, ValueError):
            raise PushError('roster_unavailable', status=503) from None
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
        if operation == 'status':
            if not valid_recipient(value['agent']):
                raise PushError('agent_unavailable')
            sub = subscription(value['subscription'])
            with self.lock:
                device = self.devices.get(digest(sub['endpoint']))
                if device is not None and device['subscription'] != sub:
                    raise PushError('subscription_invalid')
                if device is None or value['agent'] not in device['agents'].values():
                    return {'enabled':device is not None,'reply_needed':device['reply_needed'] if device else True,
                            'finished':False,'previews':device['previews'] if device else False}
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
                self._remove_device(device_id)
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
                if not self._wants_peers():self._reset_peers()
                self._save()
            return {'enabled':device is not None,'reply_needed':device['reply_needed'] if device else True,
                    'finished':key in device['agents'] if device else False,
                    'previews':device['previews'] if device else False}

    def _latest(self, name, *, require_tail=False, closed=None):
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
        except (OSError, ValueError, KeyError, TypeError) as exc:
            if closed is not None and getattr(exc, 'closed', False):
                closed.add(name)
            return None, ''

    def _event(self, agent, kind, event_id, body, expected, machine=''):
        key, now = identity(agent), self.clock()
        stamp = digest([key,kind,event_id])
        queue = self.peer_pending if machine or kind == 'sticker' else self.pending
        for did, device in self.devices.items():
            if kind != 'model' and not (device['reply_needed'] if kind in {'reply','sticker'} else
                    device['agents'].get(key) == agent['name'] + ('@' + machine if machine else '')):
                continue
            token = digest([did,stamp])
            if token in self.sent:
                continue
            queue[(did,key,kind)] = {'device':did,'agent':key,'expected':expected,
                'token':token,'name':agent['name'],'machine':machine,'body':body,'created':now,'due':now,'attempts':0}
            while len(queue) > MAX_PENDING:
                queue.popitem(last=False)

    def _remove_device(self, device_id):
        self.devices.pop(device_id, None)
        if not self.devices:
            self.model_jobs.clear()
        for queue in (self.pending, self.peer_pending):
            for slot in list(queue):
                if slot[0] == device_id:
                    del queue[slot]
        if not self._wants_peers():
            self._reset_peers()

    def track_model(self, machine, ticket):
        # Only the phone relay sees the admission response for a phone request.
        # A desktop-only job can appear on the roster but must never ring here.
        if not isinstance(ticket, str) or not re.fullmatch('[0-9a-f]{32}', ticket):
            return
        with self.lock:
            if self.devices:
                self.model_jobs[machine.lower(), ticket] = self.clock() + 390
                while len(self.model_jobs) > MAX_PENDING:
                    self.model_jobs.popitem(last=False)

    def _model_result(self, key, message):
        del self.model_jobs[key]
        # No model, host, user, or free-form upstream text on the lock screen.
        if message not in ('Loaded · verified', 'Unloaded · verified',
                           'Not enough memory to load the model.', 'Server is processing a request.',
                           'Activity or impact changed. Review again.', 'Model failed to load. Check server logs.',
                           'Server configuration changed. Review again.', 'Timed out. Server may still be busy.'):
            message = 'Result unconfirmed. Check server status.'
        self._event({'name': '', '_push_id': digest(['model', *key])}, 'model', key, message, None)

    def _observe_models(self, machine, rows):
        if not self.model_jobs:
            return
        for row in rows:
            if not isinstance(row, dict) or row.get('phase') not in ('done', 'error'):
                continue
            ticket = row.get('ticket')
            if isinstance(ticket, str) and (machine, ticket) in self.model_jobs:
                self._model_result((machine, ticket), row.get('message'))

    def _wants_peers(self):
        return self.peers and (any(machine for machine, _ in self.model_jobs) or
            any(d['reply_needed'] or any('@' in n for n in d['agents'].values()) for d in self.devices.values()))

    def _reset_peers(self):
        self.peer_generation += 1
        self.peer_seen.clear()
        self.peer_pending.clear()
        self.peer_due = 0

    def _reset(self):
        with self.lock:
            self.sticker_revision = None
            self._reset_peers()
            self.previous.clear()
            # A model receipt is final. Unlike agent activity it needs no fresh roster.
            for slot in list(self.pending):
                if slot[2] != 'model':
                    del self.pending[slot]
            self.last_tick=None

    def _fresh(self, observed):
        if 0 <= self.clock()-observed <= 30:
            return True
        # A blocking adapter or send may span sleep, even within one tick.
        # Discard its snapshot; only the next fresh observation is a baseline.
        self._reset()
        return False

    def _sticker_tick(self, observed):
        if not self.stickers:
            return
        page = (self.sticker_summary or self.stickers)()
        if not page or page.get("status") != 200:
            return
        identity = page.get("origin_instance")
        previous, revision = self.sticker_revision, page["revision"]
        if previous is None or identity != self.sticker_origin:
            self.sticker_origin = identity
            self.sticker_revision = revision
            return
        if previous >= revision:
            return
        with self.lock:
            devices = [k for k, d in self.devices.items() if d["reply_needed"]]
        if not devices or not any(item["revision"] > previous for item in page["items"]):
            self.sticker_revision = revision
            return
        if self.sticker_summary:
            page = self.stickers()
            if (not page or page.get("status") != 200 or page.get("origin_instance") != identity
                    or page.get("revision", -1) < revision):
                return
        for row in page["items"]:
            if row["revision"] <= previous:
                continue
            for key in devices:
                # Handles are random per request on the originating Mail instance.
                event = digest(["sticker", identity, row["key"], key])
                if not self._fresh(observed) or self.stop.is_set():
                    return
                with self.lock:
                    if event in self.sent:
                        continue
                current = self.sticker_pending(row["key"]) if self.sticker_pending else None
                if not current or current.get("status") != 200 or type(current.get("pending")) is not bool:
                    return
                if not current["pending"]:
                    break
                demo = self._demo_state()
                with self.lock:
                    device = self.devices.get(key)
                    if (not device or not device["reply_needed"] or event in self.sent
                            or self.error or self.stop.is_set() or not self._fresh(observed)):
                        continue
                    payload = dict(kind="sticker", title="ORRERY", body="Reply needed", tag=event[:32])
                    if demo and device["previews"] and not demo["on"]:
                        payload["body"] = preview(row["question"]) or payload["body"]
                    sub = dict(device["subscription"])
                try:
                    self._read('vapid.pem')
                    code = self.sender(sub, payload, self.root/"vapid.pem", "mailto:"+self.owner)
                except (OSError, ValueError):
                    continue
                with self.lock:
                    if code in (200, 201, 202):
                        self.sent[event] = None
                        while len(self.sent) > MAX_SENT:
                            self.sent.popitem(last=False)
                        self._save()
                    elif code in (404, 410):
                        self._remove_device(key)
                        self._save()

        self.sticker_revision = revision

    def tick(self):
        # Never hold the settings lock while adapters/DNS/TLS wait. A slow
        # provider must not prevent the phone from turning notifications off.
        with self.observer_lock:
            observed = self.clock()
            if not self.devices or not self.capability()['available']:
                self._reset();return
            if self.last_tick is None or not 0<=observed-self.last_tick<=30:
                self._reset()
            self.last_tick=observed
            self._demo_failed=False
            try:
                agents = (self.live_roster or self.roster)()
            except (OSError,ValueError,TypeError):
                self._reset();return
            if not self._fresh(observed):return
            try:
                self._sticker_tick(observed)
            except (OSError, ValueError, TypeError, KeyError, RuntimeError):
                # Notification delivery is best effort. Keep ordinary alerts independent.
                pass
            with self.lock:
                self._observe_models('', self.model_results())
                for key, deadline in list(self.model_jobs.items()):
                    if self.clock() >= deadline:
                        self._model_result(key, None)
            latest={};reads=[];closed=set()
            agents_slice = agents[:5000]
            unique = _unique_identities(agents_slice)
            with self.lock:devices=[{**d,'agents':dict(d['agents'])} for d in self.devices.values()]
            for agent in agents_slice:
                if self.stop.is_set():return
                key,act=identity(agent),agent.get('act_state')
                if not key or key not in unique:continue
                old=self.previous.get(key)
                watched=any(key in d['agents'] or d['reply_needed'] and d['previews'] for d in devices)
                want_preview=any(d['reply_needed'] and d['previews'] for d in devices)
                if ((old is None and watched and act=='work')
                        or old and watched and act=='work' and (act!=old['act'] or old.get('baseline_pending'))
                        or old and watched and act=='wait' and old['armed']
                        or old and want_preview and act=='question' and old['count']<=2):
                    # All history uses share the same least-recently-read queue.
                    reads.append(((old or {}).get('history_attempted',0),agent))
            for _,agent in sorted(reads,key=lambda item:item[0])[:8]:
                if self.stop.is_set():return
                if closed or self.clock()-observed>10:break
                latest[agent['name']]=self._latest(agent['name'],require_tail=agent['act_state']!='work',closed=closed)
                if identity(agent) in self.previous:
                    self.previous[identity(agent)]['history_attempted']=self.clock()
                if not self._fresh(observed):return
            if not self._fresh(observed):return
            with self.lock:self._observe(agents_slice,latest,unique=unique,closed=closed)
            current={identity(a):a.get('act_state') for a in agents_slice if a.get('running') is True and identity(a) in unique}
            self._send_pending(current, observed, self.pending)
            with self.lock:
                self._peer_tick(observed)

    def _peer_tick(self, observed):
        # Snapshot only the sticker cursors. Neither network call holds the settings lock.
        if not self._wants_peers():
            self._reset_peers()
            return
        due = observed >= self.peer_due or observed-self.peer_answered < PEER_INTERVAL
        if due and not (self.peer_thread and self.peer_thread.is_alive()):
            self.peer_due = observed + PEER_INTERVAL
            cursors = {slug: state['stickers'] for slug, state in self.peer_seen.items()}
            self.peer_thread = threading.Thread(target=self._read_peers, name='mobile-push-peers',
                args=(observed, self.peer_generation, cursors), daemon=True)
            self.peer_thread.start()

    def _read_peers(self, observed, generation, cursors):
        try:
            machines = self.peers()['machines']
            for machine in machines:
                old, new = cursors.get(machine['slug']), machine.get('stickers')
                if (self.peer_stickers and machine['fresh'] and old and new and new['count']
                        and new.get('origin_instance') == old[0] and new['revision'] > old[1]):
                    machine['sticker_page'] = self.peer_stickers(machine['slug'])
        except Exception:
            return
        with self.lock:
            if self.stop.is_set() or generation != self.peer_generation or not 0 <= self.clock()-observed <= PEER_INTERVAL:
                return
            current = {}
            for machine in machines:
                try:
                    if self._observe_peer(machine):
                        self.peer_due = observed
                    if machine['fresh']:
                        self._observe_models(machine['slug'], machine.get('model_results', ()))
                        for a in self.peer_seen[machine['slug']]['agents'].values():
                            current[a['key']] = a['act']
                except (KeyError, TypeError, ValueError):
                    continue
        self._send_pending(current, observed, self.peer_pending)

    def _observe_peer(self, machine):
        """True when an agent has just begun to wait."""
        slug, began = machine['slug'], False
        if not machine['fresh'] or not MACHINE.fullmatch(slug):
            if slug in self.peer_seen:
                self.peer_seen[slug].pop('observed', None)
            return False  # Not seen is not "answered": the same question must not ring again later.
        seen = self.peer_seen.get(slug)
        first = seen is None
        if first:
            seen = self.peer_seen[slug] = {'agents': {}, 'stickers': None}
        last = seen.get('observed')
        seen['observed'] = self.clock()
        continuous = last is not None and 0 <= seen['observed'] - last <= PEER_INTERVAL + 10
        before, now = seen['agents'], {}
        for row in machine['agents'][:5000]:
            name, act, created = row['name'], row['act_state'], row.get('created')
            if not isinstance(name, str) or not NAME.fullmatch(name):
                continue
            old = before.get(name)
            if act == 'unknown':  # Not read this time.
                if old and old['act'] in ('ask', 'question'):
                    now[name] = old
                continue
            # The same identity, and so the same tag, as in that computer's own notification.
            verified = peer_identity(machine, row)
            key = verified or digest(['peer', slug, name])
            same = old and old['key'] == verified and created == old['created']
            # As on this computer, a single idle frame may be a temporary pause.
            # Require a second fresh idle observation from the same launch.
            finishing = (act == 'wait' and continuous and same and old['act'] == 'work'
                         and any(d['agents'].get(key) == name + '@' + slug for d in self.devices.values()))
            if old and old['act'] == act and old['created'] == created and (not verified or old['key'] == verified):
                now[name] = old
                cycle = old.pop('finishing', None)
                if cycle and continuous and same:
                    self._event({'name': name, '_push_id': key}, 'finished', cycle, '', act, machine=slug)
                if act in ('ask', 'question') and not old['told']:
                    old.update(told=True, key=key)
                    self._event({'name': name, '_push_id': key}, 'reply', [act, old['since']], '', act, machine=slug)
                continue
            # What already waited when this began to look is not news.
            now[name] = {'key': key, 'act': act, 'created': created, 'told': first, 'since': str(self.clock())}
            if finishing:
                now[name]['finishing'] = old['since']
                began = True
            began |= act in ('ask', 'question') and not first
        seen['agents'] = now  # An agent missing from a fresh answer has ended.
        self._observe_peer_stickers(machine, seen)
        return began

    def _observe_peer_stickers(self, machine, seen):
        now = machine.get('stickers')
        if not now or not now.get('origin_instance'):
            return
        origin, revision, old = now['origin_instance'], now['revision'], seen['stickers']
        if old and old[0] == origin and revision > old[1] and now['count']:
            page = machine.get('sticker_page')
            if not page or page.get('origin_instance') != origin or page['revision'] < revision:
                return  # Asked again next time.
            for row in page['items']:
                if row['revision'] > old[1]:
                    self._event({'name': '', '_push_id': digest(['sticker', origin, row['key']])},
                                'sticker', [origin, row['key']], '', None)
            revision = page['revision']
        seen['stickers'] = (origin, revision)

    def _observe(self,agents,latest,*,unique=None,closed=()):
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
                # Arm already-working agents with the current reply as baseline
                # so notifications turned on mid-task, restarts, and gaps do not
                # lose the finish event without notifying on stale backlog.
                armed = act == 'work'
                baseline = latest.get(agent['name'],(None,''))[0] if armed else None
                entry = {'act':act,'count':2,'armed':armed,'baseline':baseline,
                         'baseline_pending':armed and baseline is None,
                         'cycle':str(self.clock()) if armed else 'initial',
                         'generation':agent.get('_generation')}
                if armed and agent['name'] in latest:
                    entry['history_attempted']=self.clock()
                self.previous[key] = entry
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
                if closed:
                    self._event(agent,'finished',old['cycle'],'',act)
                    old['armed'] = False
                    continue
                event_id, body = latest.get(agent['name'],(None,''))
                if old['baseline'] is not None and event_id and event_id!='-' and event_id != old['baseline']:
                    self._event(agent,'finished',event_id,body,act)
                    old['armed'] = False
                elif old['baseline'] is None or self.clock()>old['until']:
                    old['armed'] = False
        self.previous = {k:v for k,v in self.previous.items() if k in current}

    def _send_pending(self,current,observed,queue):
        # A stalled peer publisher must not reset local observations.
        fresh = self._fresh if queue is self.pending else lambda start: 0 <= self.clock()-start <= PEER_INTERVAL
        budget=4
        with self.lock:pending=list(queue.items())
        for slot,event in pending:
            if not fresh(observed):return
            now=self.clock()
            if event['attempts']>=MAX_ATTEMPTS or now-event['created']>MAX_AGE:
                with self.lock:queue.pop(slot,None)
                continue
            if event['due']>now or not budget or self.stop.is_set():continue
            try:
                demo = None if slot[2]=='model' else self._demo_state()
                self._read('vapid.pem')
                if not fresh(observed):return
                with self.lock:
                    now=self.clock()
                    device=self.devices.get(event['device'])
                    if (self.error or queue.get(slot) is not event or not device
                            or current.get(event['agent'])!=event['expected']
                            or now-event['created']>MAX_AGE or event['attempts']>=MAX_ATTEMPTS):
                        queue.pop(slot,None);continue
                    allowed=device['reply_needed'] if slot[2] in {'reply','sticker'} else event['agent'] in device['agents']
                    if not allowed and slot[2]!='model':queue.pop(slot,None);continue
                    fallback='Approval requested' if event['expected']=='ask' else 'Question' if slot[2]=='reply' else 'Work finished' if event['machine'] else ''
                    # Unknown Demo still shows the agent name; only message previews are hidden.
                    machine = event['machine']
                    if machine and (demo is None or demo['on']):
                        machine = '*' * len(machine)
                    name=event['name']+('@'+machine if machine else '')
                    name=name if demo is None else demo_name(name,demo)
                    payload={'title':name+(' — Reply needed' if slot[2]=='reply' else ' — Work finished'),
                             'body':event['body'] if demo is not None and not demo['on'] and device['previews'] and event['body'] else fallback,
                             'tag':digest([event['agent'],slot[2]])[:32],'agent':event['name']}
                    if payload['body']!=fallback and slot[2]=='reply':
                        payload['approval']=event['expected']=='ask'
                    if event['machine']:
                        # Older clients ignore machine and would open a local namesake.
                        # Their sticker deck is the only safe non-agent destination.
                        payload.update(machine=event['machine'], kind='sticker')
                    if slot[2]=='model':
                        payload=dict(kind='model',title='Machine resources',body=event['body'],tag=payload['tag'])
                    if slot[2]=='sticker':
                        payload=dict(kind='sticker',title='ORRERY',body='Reply needed',tag=payload['tag'])
                    sub=dict(device['subscription'])
                if not fresh(observed):return
                code=self.sender(sub,payload,self.root/'vapid.pem','mailto:'+self.owner)
            except (OSError,ValueError):code=503
            budget-=1
            with self.lock:
                if queue.get(slot) is event:
                    event['attempts']+=1
                    if code in (200,201,202):
                        if slot[2]=='model':
                            queue.pop(slot,None)
                            continue
                        self.sent[event['token']]=None
                        while len(self.sent)>MAX_SENT:self.sent.popitem(last=False)
                        self._save();queue.pop(slot,None)
                    elif code in (404,410):
                        self._remove_device(event['device']);self._save()
                    elif code==429 or code>=500:event['due']=self.clock()+5*3**event['attempts']
                    else:queue.pop(slot,None)
            if not fresh(observed):return

    def _demo_state(self):
        if self._demo_failed:
            return None
        try:
            value=self.demo()
        except (OSError,ValueError,TypeError):
            value=None
        state=value if isinstance(value,dict) and value.get('supported') is True and type(value.get('on')) is bool else None
        if state is None:
            self._demo_failed=True
        return state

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
        if self.peer_thread:self.peer_thread.join(5)
