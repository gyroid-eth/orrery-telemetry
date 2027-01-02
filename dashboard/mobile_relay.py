#!/usr/bin/env python3
"""Opt-in mobile reader behind Tailscale Serve; never starts from normal install.

Started by hand with flags, or by the launchd job that ``agentstack-mobile``
(the cockpit's Settings panel) writes, with ``--config ~/.agentstack/mobile.json``.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
import gzip
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import socket
import select
import sys
import threading
import time
from urllib.parse import parse_qs, urlsplit, urlencode

try:
    from dashboard import legacy_http_admission as admission
    from dashboard.local_model_makers import LOCAL_MAKER_ASSETS
    from dashboard.mobile_diagnostics import log_cockpit_read
    from dashboard.mobile_projection import (_CodexCatalogCache, project_agent, rows, SnapshotStore, MobileMailStore, MailMessageMismatch, WINDOWS, NAME,
                                             EVENT_KEY, MAIL_MESSAGE_ID, normalize_mail_instance_id, png_image, endpoint)
    from dashboard import mobile_input
    from dashboard import mobile_history
    from dashboard import mobile_push, mobile_stickers
    from dashboard import mobile_spawn
    from dashboard import mobile_usage
except ModuleNotFoundError:
    import legacy_http_admission as admission
    from local_model_makers import LOCAL_MAKER_ASSETS
    from mobile_diagnostics import log_cockpit_read
    from mobile_projection import (_CodexCatalogCache, project_agent, rows, SnapshotStore, MobileMailStore, MailMessageMismatch, WINDOWS, NAME,
                                   EVENT_KEY, MAIL_MESSAGE_ID, normalize_mail_instance_id, png_image, endpoint)
    import mobile_input
    import mobile_history
    import mobile_push, mobile_stickers
    import mobile_spawn
    import mobile_usage

HERE = Path(__file__).resolve().parent
# Peer Mail replaces sender metadata with a qualified parent and one-use ticket.
MAX_CHILD_HANDOFF_BYTES = 128 * 1024 + 1024
MAX_UPSTREAM_BYTES = 4 * 1024 * 1024
UPSTREAM_TIMEOUT = 2
PORTRAIT_CACHE_CONTROL = "private, max-age=3600, stale-while-revalidate=604800"
IMMUTABLE_CACHE_CONTROL = "private, max-age=31536000, immutable"
STATIC_VERSION_RE = re.compile(r'v=([0-9a-f]{12})\Z')
_HTML_STATIC_URL_RE = re.compile(rb'((?:src|href)=["\'])(/[A-Za-z0-9_./-]+\.(?:js|css|svg))(["\'])')
# Leave room to compose and return the snapshot before the phone's 8s deadline.
AGENTS_TIMEOUT = 6
PUSH_AGENTS_TIMEOUT = 20
USAGE_TIMEOUT = 30
SPAWN_FOLDER_ROUTES = {'/view/spawn/dirs', '/view/spawn/dir-search'}
SPAWN_ROUTES = frozenset({'/view/spawn', '/view/spawn/dirs', '/view/spawn/dir-search', '/view/spawn/status'})
PEER_SNAPSHOT_ROUTE = '/view/peer-snapshot'
PEER_RELAY_PREFIX = '/view/peer-relay/'
PEER_RELAY_TIMEOUT = 20.0
ATTACHMENT_IDLE_TIMEOUT = 30.0
# A launch runs the same readiness checks as the desktop form. Keep the
# receipt path alive long enough for the answer; a dropped answer can still be
# recovered by asking /view/spawn/status with the same receipt.
PEER_RELAY_SPAWN_TIMEOUT = 100.0
PEER_RELAY_MAX_POST_BYTES = 12 * 1024 * 1024
PEER_RELAY_MAX_RESPONSE_BYTES = 16 * 1024 * 1024
PEER_LABEL_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z')
DOCUMENT_ERROR_HTML = (
    '<!doctype html><html lang="en"><head><meta charset="utf-8">'
    '<meta name="viewport" content="width=device-width,initial-scale=1">'
    '<title>ORRERY</title></head><body><p>{message}</p></body></html>'
)
DOCUMENT_DENIED_TEXT = 'This link cannot be opened here. Go back to ORRERY and tap the file again.'
DOCUMENT_EXPIRED_TEXT = 'This PDF link has expired. Go back to ORRERY and open the PDF again.'
DOCUMENT_FAILED_TEXT = 'This PDF could not be opened. Go back to ORRERY and open the PDF again.'


def _is_valid_document_media_query(query):
    if not query or '%' in query or '&' not in query:
        return False
    try:
        fields = parse_qs(query, keep_blank_values=True, strict_parsing=True, errors='strict', max_num_fields=2)
    except ValueError:
        return False
    return (set(fields) == {'name', 'ref'}
            and all(len(values) == 1 for values in fields.values())
            and NAME.fullmatch(fields['name'][0]) is not None
            and mobile_history.TOKEN.fullmatch(fields['ref'][0]) is not None)
PEER_RELAY_ALLOWED_GET_PATHS = frozenset({
    '/api/model-inventory',
    '/api/edge-messages',
    '/view/history',
    '/view/mail',
    '/view/stickers',
    '/view/message',
    '/view/conversation',
    '/view/conversation/preview',
    '/view/conversation/diff',
    '/view/conversation/detail',
    '/view/conversation/document-media',
    '/view/terminal',
    '/view/portrait',
    '/reader-pane',
    '/view/spawn',
    '/view/spawn/dirs',
    '/view/spawn/dir-search',
    '/view/spawn/status',
})
PEER_RELAY_ALLOWED_POST_PATHS = frozenset({
    '/api/model-control',
    '/view/conversation/document',
    '/view/conversation/image-region',
    '/view/conversation/path',
    '/view/conversation/find',
    '/view/find',
    '/view/terminal/targets',
    '/view/terminal/preview',
    '/view/terminal/prepare',
    '/view/terminal/commit',
    '/view/terminal/cancel',
    '/view/terminal/status',
    '/view/terminal/image',
    '/view/terminal/file',
    '/view/terminal/keys',
    '/view/terminal/interrupt',
    '/view/terminal/steer',
    '/view/terminal/queue',
    '/view/terminal/approve',
    '/view/terminal/answer',
    '/view/stickers/reply',
    '/view/stickers/dismiss',
    '/view/terminal/escape',
    '/view/terminal/session',
    '/view/spawn',
})
PEER_RELAY_HISTORY_GET_PATHS = frozenset({
    '/view/conversation',
    '/view/conversation/preview',
    '/view/conversation/diff',
    '/view/conversation/detail',
    '/view/conversation/document-media',
})


def _project_peer_profiles(payload):
    """Use the phone's roster vocabulary without changing desktop or peer APIs."""
    fields = ('harness', 'model_display', 'effort', 'efforts', 'effort_index',
              'effort_count', 'effort_step', 'effort_live', 'effort_unavailable',
              'speed_live', 'speed',
              'browser_mode', 'computer_use', 'browser_use', 'computer_use_reason',
              'browser_use_reason')
    catalog = _CodexCatalogCache()
    for row in rows(payload, 'agents', 5000):
        if row.get('isLocal') is not False:
            continue
        raw = row.copy()
        for key in fields:
            row.pop(key, None)
        # Never truncate an ordered ladder and send the wrong index to a peer.
        levels = raw.get('efforts')
        if isinstance(levels, list) and len(levels) > 32:
            raw.pop('efforts')
            raw.pop('effort_live', None)
        try:
            profile = project_agent(raw, codex_catalog=catalog)
        except (ValueError, TypeError):
            continue
        row.update((key, profile[key]) for key in fields if key in profile)


def _resolve_live_agent_identity(data, name):
    """Return a verified live Mail identity dict for name, or None when absent/ambiguous."""
    if not isinstance(data, dict) or data.get('scope_mode') != 'instance':
        raise ValueError('identity_scope_unavailable')
    top_inst = normalize_mail_instance_id(data.get('mail_instance_id'))
    agents = data.get('agents')
    retired = data.get('retired') or []
    if top_inst is None or not isinstance(agents, list) or not isinstance(retired, list):
        raise ValueError('identity_schema_invalid')
    if '@' in name or name in retired:
        return None
    matches = [a for a in agents if isinstance(a, dict) and a.get('name') == name]
    if len(matches) != 1:
        return None
    row = matches[0]
    if row.get('retired') or row.get('isRemote'):
        return None
    if 'mail_instance_id' in row:
        row_inst = normalize_mail_instance_id(row.get('mail_instance_id'))
        if row_inst is None or row_inst != top_inst:
            return None
    aid = row.get('mail_agent_id')
    if type(aid) is not int or aid <= 0:
        return None
    return {'name': name, 'mail_instance_id': top_inst, 'mail_agent_id': aid}


def _session_execution(body):
    # Timeout selection only. The destination still validates the entire request.
    try:
        data = mobile_input.decode_json(body)
    except mobile_input.InputUnavailable:
        return False
    action = data.get("action")
    if action == "switch":
        value = data.get("value")
        return isinstance(value, dict) and not value.get("check_only")
    return isinstance(action, str) and action != "view" and action in mobile_input.SESSION_ACTIONS


def _sanitize_peer_relay_header(raw, *, max_len=256):
    if not isinstance(raw, str):
        return None
    val = raw.strip()
    if not val or len(val) > max_len:
        return None
    if not all(0x20 <= ord(c) < 0x7F for c in val):
        return None
    return val


def _validate_peer_relay_target(method, raw_target):
    method_upper = method.upper() if isinstance(method, str) else ''
    if method_upper not in {'GET', 'HEAD', 'POST'}:
        return None
    if not isinstance(raw_target, str) or not raw_target.startswith('/'):
        return None
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in raw_target) or '#' in raw_target or '\\' in raw_target:
        return None
    lowered = raw_target.lower()
    if '//' in raw_target or '..' in raw_target or any(
        tok in lowered for tok in ('%2e', '%2f', '%5c', '%00', '%0d', '%0a')
    ):
        return None
    path, sep, query = raw_target.partition('?')
    if path == "/api/model-inventory" and (method_upper != "GET" or sep):
        return None
    if path == "/view/stickers" and (method_upper != "GET" or
            (sep and not re.fullmatch(r"before=[1-9][0-9]{0,17}", query))):
        return None
    if '%' in path:
        return None
    if method_upper in {'GET', 'HEAD'}:
        if path not in PEER_RELAY_ALLOWED_GET_PATHS:
            return None
        return path, (f'{path}?{query}' if sep else path)
    if sep or path not in PEER_RELAY_ALLOWED_POST_PATHS:
        return None
    return path, path


def _parse_peer_relay_request(method, raw_request_target):
    if not isinstance(raw_request_target, str) or not raw_request_target.startswith(PEER_RELAY_PREFIX):
        return None
    rest = raw_request_target[len(PEER_RELAY_PREFIX):]
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in rest) or '#' in rest or '\\' in rest:
        return None
    peer_label, sep, tail_rest = rest.partition('/')
    if not sep or not PEER_LABEL_RE.fullmatch(peer_label) or '..' in peer_label:
        return None
    validated = _validate_peer_relay_target(method, '/' + tail_rest)
    if validated is None:
        return None
    relay_path, target = validated
    return peer_label, relay_path, target
CSP = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
       "font-src 'self'; img-src 'self' data: blob:; connect-src 'self'; manifest-src 'self'; worker-src 'self'; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
SHELL_CSP = CSP.replace("img-src 'self' data: blob:", "img-src 'self' data: blob: http: https:")
SHELL_CSP += "; frame-src 'self'; media-src 'self' blob:"
HTML_PREVIEW_ROUTE = '/view/conversation/html'
HTML_PREVIEW_CSP = ("sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; "
                    "style-src 'unsafe-inline'; img-src data: blob:; font-src data:; media-src data: blob:; "
                    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
PANE_CSP = SHELL_CSP.replace("frame-ancestors 'none'", "frame-ancestors 'self'")
# A fixed, empty host isolates the slide's inline scripts from the phone shell's script-src.
HTML_HOST_CSP = HTML_PREVIEW_CSP.removeprefix('sandbox allow-scripts; ').replace("frame-ancestors 'none'", "frame-ancestors 'self'")
HTML_HOST = b'<!doctype html><style>html,body{height:100%;margin:0}</style><body id="html-host">'


@dataclass(frozen=True)
class Config:
    owner_login: str
    public_origin: str
    listen_port: int = 8781
    upstream_port: int = 8770
    input_enabled: bool = False
    phone_policy_reviewed: bool = False
    cockpit_port: int = 8791
    history_enabled: bool = False
    push_enabled: bool = False

    def __post_init__(self):
        if (not self.owner_login or len(self.owner_login)>254 or
                not self.owner_login.isascii() or any(ord(x)<=32 or ord(x)>=127 for x in self.owner_login)):
            raise ValueError('owner login must be the exact ASCII Serve login')
        scheme, host, _ = admission.origin(self.public_origin)
        if scheme != 'https' or not host.endswith('.ts.net'):
            raise ValueError('public origin must be a fixed HTTPS .ts.net origin')
        if (type(self.listen_port) is not int or type(self.upstream_port) is not int or
                not 1 <= self.listen_port <= 65535 or not 1 <= self.upstream_port <= 65535 or
                self.listen_port == self.upstream_port):
            raise ValueError('valid separate relay/upstream ports are required')
        if (type(self.input_enabled) is not bool or type(self.phone_policy_reviewed) is not bool
                or self.input_enabled and not self.phone_policy_reviewed):
            raise ValueError('input requires explicit opt-in and --phone-policy-reviewed acknowledgement')
        if (type(self.history_enabled) is not bool
                or self.history_enabled and not self.phone_policy_reviewed):
            raise ValueError('history requires explicit opt-in and --phone-policy-reviewed acknowledgement')
        if (type(self.push_enabled) is not bool or self.push_enabled and not self.history_enabled):
            raise ValueError('push requires reviewed conversation history')
        if (type(self.cockpit_port) is not int or not 1<=self.cockpit_port<=65535
                or (self.input_enabled or self.history_enabled) and self.cockpit_port in {self.listen_port,self.upstream_port}):
            raise ValueError('valid separate cockpit adapter port is required')


GRAPH_EFFECTS_ASSETS = {
    '/mail_graph_effects.js': ('text/javascript', 'application/javascript'),
    '/mail_graph_effects.css': ('text/css',),
}


class Upstream:
    """Literal loopback plus a finite internal route set; no proxy/redirects."""
    def __init__(self, port, *, cockpit_reads=False):
        self.port = port
        self.cockpit_reads = cockpit_reads
        self.sticker_summary = None
        self.model_summary = {}
        self.sticker_bridge = None

    def __call__(self, key, *, timeout=None):
        if key in {'agents','agents:live'}:
            path = '/api/agents' if key == 'agents' else '/api/agents?scope=live'
            data = json.loads(self._read(path, 'application/json', MAX_UPSTREAM_BYTES,
                                        timeout=AGENTS_TIMEOUT if timeout is None else timeout))
            if isinstance(data, dict):
                self.sticker_summary = data.pop('stickers', None)
                self.model_summary = ({'model_inventory': True, 'model_results': data.pop('model_results', [])}
                                      if data.pop('model_inventory', False) is True else {})
            return data
        if key == 'graph':
            path = '/api/graph?all=1&reader=1'
        elif key.startswith('mail:') and key[5:] in WINDOWS:
            path = '/api/mobile-mail?window=' + key[5:]
        else:
            raise ValueError('internal_route')
        return json.loads(self._read(path,'application/json',MAX_UPSTREAM_BYTES))

    def portrait(self,name):
        if not isinstance(name,str) or not NAME.fullmatch(name):raise ValueError('invalid_name')
        data=self._read('/api/mobile-portrait?name='+name,'image/png',512*1024)
        if not png_image(data):raise ValueError('portrait_format')
        return data

    def message(self,window,key,mode,shadow=None):
        if window not in WINDOWS or not EVENT_KEY.fullmatch(key) or mode not in {'content','revision','subject'}:raise ValueError('message_query')
        query={'window':window,'event':key,'mode':mode}
        if shadow is not None:query['peer']=shadow
        return json.loads(self._read('/api/mobile-message?'+urlencode(query),'application/json',MAX_UPSTREAM_BYTES,expired=True))

    def edge_messages(self,a,b,limit):
        query={'a':a,'b':b,'limit':str(limit)}
        return json.loads(self._read('/api/edge-messages?'+urlencode(query),'application/json',MAX_UPSTREAM_BYTES,expired=True))

    def graph_effects_asset(self,path):
        return self._read(path,GRAPH_EFFECTS_ASSETS[path],128*1024,missing=True)

    def mail_page(self,window,cursor,*,pair=None,direction='both',include_shadow=False,preview=False):
        query={'window':window}
        if cursor is not None:query['cursor']=cursor
        if pair is not None:query.update(a=pair[0],b=pair[1],direction=direction)
        if include_shadow:query['shadow']='1'
        if preview:query['preview']='1'
        return json.loads(self._read('/api/mobile-mail-page?'+urlencode(query),'application/json',MAX_UPSTREAM_BYTES,expired=True))

    def cache_page(self,cursor):
        query='' if cursor is None else '?'+urlencode({'cursor':cursor})
        return json.loads(self._read('/api/mobile-cache-page'+query,'application/json',MAX_UPSTREAM_BYTES))

    def usage(self):
        # A cold quota read may wait for provider probes. Keep its deadline
        # independent of the Reader's roster, graph and Mail requests.
        data = self._read('/api/quotas', 'application/json', MAX_UPSTREAM_BYTES, timeout=USAGE_TIMEOUT)
        raw = mobile_input.decode_json(data, max_bytes=MAX_UPSTREAM_BYTES)
        return mobile_usage.project(raw, now=int(time.time()))

    def stickers(self, action, **fields):
        mobile_stickers.validate(action, fields)
        raw = self._read(mobile_stickers.PATH, 'application/json', 512*1024,
                         payload=dict(fields, action=action), timeout=10 if action=='reply' else 2,
                         statuses=(200,400,403,409,503))
        result = json.loads(raw)
        if not isinstance(result, dict) or result.get('status') not in (200,400,403,409,503):
            raise ValueError('sticker_response')
        return result

    def models(self, payload):
        path = '/api/model-control' if payload else '/api/model-inventory'
        return self._read(path, 'application/json', MAX_UPSTREAM_BYTES, payload=payload,
                          timeout=10, statuses=(202, 403, 409) if payload else (200,),
                          include_status=True)

    def peer_snapshot(self):
        data = self._read('/api/peer-snapshot', 'application/json', MAX_UPSTREAM_BYTES, timeout=9.0)
        return mobile_input.decode_json(data, max_bytes=MAX_UPSTREAM_BYTES)

    def peer_waiting(self):
        data = self._read('/api/peer-waiting', 'application/json', MAX_UPSTREAM_BYTES, timeout=5)
        return mobile_input.decode_json(data, max_bytes=MAX_UPSTREAM_BYTES)

    def peer_stickers(self, machine):
        status, _, body, *_ = self.peer_relay('GET', machine, '/view/stickers', timeout=5)
        return mobile_input.decode_json(body, max_bytes=512*1024) if status == 200 else None

    def peer_relay(self, method, machine, target, *, req_headers=None, body=None, timeout=None):
        timeout = PEER_RELAY_TIMEOUT if timeout is None else timeout
        con = http.client.HTTPConnection('127.0.0.1', self.port, timeout=timeout)
        timer = None
        started = time.monotonic()
        deadline = started + timeout
        reason = 'unavailable'
        expired_flag = threading.Event()
        upstream_path = f'/api/peer-relay/{machine}{target}'
        try:
            con.connect()
            sock = con.sock
            def expire():
                expired_flag.set()
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            timer = threading.Timer(max(0.001, deadline - time.monotonic()), expire)
            timer.daemon = True
            timer.start()
            headers = {'Host': f'127.0.0.1:{self.port}', 'Connection': 'close'}
            if target.partition('?')[0] in {'/view/stickers','/view/stickers/reply','/view/stickers/dismiss'}:
                if self.sticker_bridge:
                    headers['X-Orrery-Stickers']=self.sticker_bridge.header(
                        method, upstream_path, write=method=='POST', body=body or b'')
            payload = None
            if method == 'POST':
                payload = body if body is not None else b''
                headers['Content-Type'] = 'application/json'
                headers['Content-Length'] = str(len(payload))
            if isinstance(req_headers, dict):
                for key, value in req_headers.items():
                    clean = _sanitize_peer_relay_header(value)
                    if clean is not None:
                        headers[key] = clean
            con.request(method, upstream_path, body=payload, headers=headers)
            response = con.getresponse()
            status = int(response.status)
            if 300 <= status < 400:
                reason = 'redirect'
                raise ValueError('upstream_redirect')
            if response.getheader('Content-Encoding', 'identity').lower() != 'identity':
                reason = 'encoding'
                raise ValueError('upstream_encoding')
            ctype = _sanitize_peer_relay_header(response.getheader('Content-Type')) or 'application/octet-stream'
            extra_headers = []
            media = target.partition('?')[0] == '/view/conversation/document-media'
            for passthrough in ('Accept-Ranges', 'Content-Range', 'ETag') if media else ('Accept-Ranges', 'Content-Range'):
                pval = _sanitize_peer_relay_header(response.getheader(passthrough))
                if pval is not None:
                    extra_headers.append((passthrough, pval))
            length = response.getheader('Content-Length')
            head_len = None
            if method == 'HEAD':
                if length is not None:
                    # HEAD describes the entire video and carries no body.
                    limit = (512 * 1024 * 1024 if media
                             and ctype.startswith('video/') else PEER_RELAY_MAX_RESPONSE_BYTES)
                    if not length.isdigit() or int(length) > limit:
                        reason = 'size'
                        raise ValueError('upstream_size')
                    head_len = length
                raw = b''
            else:
                if length is not None and (not length.isdigit() or int(length) > PEER_RELAY_MAX_RESPONSE_BYTES):
                    reason = 'size'
                    raise ValueError('upstream_size')
                raw = response.read(PEER_RELAY_MAX_RESPONSE_BYTES + 1)
                if media and response.length:
                    raise ValueError('incomplete_media')
                if len(raw) > PEER_RELAY_MAX_RESPONSE_BYTES:
                    reason = 'size'
                    raise ValueError('upstream_size')
            if expired_flag.is_set() or time.monotonic() >= deadline:
                reason = 'timeout'
                raise TimeoutError('upstream_timeout')
            reason = None
            return status, ctype, raw, extra_headers, head_len
        except http.client.HTTPException as exc:
            if expired_flag.is_set() or time.monotonic() >= deadline:
                reason = 'timeout'
                raise TimeoutError('upstream_timeout') from exc
            reason = 'protocol'
            raise ValueError('upstream_protocol') from exc
        except OSError as exc:
            if expired_flag.is_set() or isinstance(exc, TimeoutError) or time.monotonic() >= deadline:
                reason = 'timeout'
                if not isinstance(exc, TimeoutError):
                    raise TimeoutError('upstream_timeout') from exc
            else:
                reason = 'connection_refused' if isinstance(exc, ConnectionRefusedError) else 'connection'
            raise
        finally:
            if timer is not None:
                timer.cancel()
            con.close()
            if self.cockpit_reads and payload is None:
                log_cockpit_read(upstream_path, started, reason)

    def spawn_catalog(self):
        return self._read('/telemetry/spawn-catalog','application/json',MAX_UPSTREAM_BYTES,timeout=23,
                          decode=lambda data: mobile_input.decode_json(data,max_bytes=MAX_UPSTREAM_BYTES))

    def model_load(self,name=None):
        query='?'+urlencode({'name':name}) if name else ''
        return mobile_input.decode_json(self._read('/api/model-load'+query,'application/json',65536),max_bytes=65536)

    def spawn_agent(self,payload):
        data=self._read('/api/spawn','application/json',65536,timeout=90,
                        payload={**payload, 'require_spawn_root': True},statuses=(200,202,400,403,409,422))
        return mobile_input.decode_json(data,max_bytes=65536)

    def spawn_status(self,name):
        if not NAME.fullmatch(name):raise ValueError('invalid_name')
        data=self._read('/api/spawn-status?name='+name,'application/json',65536)
        return mobile_input.decode_json(data,max_bytes=65536)

    def spawn_directories(self,path,mode):
        query = {'mode': mode}
        if path is not None:
            query['path'] = path
        if mode == 'worktrees':
            return self._spawn_folder_read('/api/spawn-worktrees', {'path': path})
        return self._spawn_folder_read('/api/fs/dirs', query)

    def spawn_directory_search(self,query,scope):
        return self._spawn_folder_read('/api/fs/dir-search', {'q': query, 'under': scope})

    def _spawn_folder_read(self,path,query):
        data = self._read(path+'?'+urlencode(query),'application/json',MAX_UPSTREAM_BYTES)
        return mobile_input.decode_json(data,max_bytes=MAX_UPSTREAM_BYTES)

    def _read(self,path,mime,limit,*,expired=False,missing=False,timeout=None,payload=None,statuses=(200,),decode=None,include_status=False):
        timeout = UPSTREAM_TIMEOUT if timeout is None else timeout
        con = http.client.HTTPConnection('127.0.0.1', self.port, timeout=timeout)
        timer = None
        started = time.monotonic()
        deadline = started + timeout
        reason = 'unavailable'
        expired_flag = threading.Event()
        try:
            con.connect()
            sock = con.sock
            def expire():
                expired_flag.set()
                try:sock.shutdown(socket.SHUT_RDWR)
                except OSError:pass
            timer = threading.Timer(max(0.001,deadline-time.monotonic()),expire)
            timer.daemon = True
            timer.start()
            types=(mime,) if isinstance(mime,str) else mime
            headers={'Host':f'127.0.0.1:{self.port}','Accept':', '.join(types),'Connection':'close'}
            if path.partition('?')[0] in ('/api/spawn-worktrees','/api/worktrees','/api/worktrees/detail','/api/worktrees/title','/api/worktrees/translate','/api/worktrees/history','/api/worktrees/peers','/api/worktrees/peers/revision','/api/worktrees/revision','/api/worktrees/inventory'):
                headers['X-Orrery-Worktrees']='1'
            # Keep the signed path and response schema. Older dashboards
            # ignore this hint and return the ordinary roster.
            if path == '/api/agents':
                headers['X-Orrery-Mobile-Roster']='1'
            if path.partition('?')[0] == '/api/mobile-cache-page':
                headers['X-Orrery-Mail-Batch']='512'
            if self.sticker_bridge and path in ('/api/agents','/api/agents?scope=live'):
                headers['X-Orrery-Stickers']=self.sticker_bridge.header('GET', path)
            body=None
            if payload is not None:
                headers['Content-Type']='application/json'
                body=json.dumps(payload,separators=(',',':'),ensure_ascii=False,allow_nan=False).encode()
                if self.sticker_bridge and path == mobile_stickers.PATH:
                    write = payload['action'] in ('reply','dismiss')
                    headers['X-Orrery-Stickers']=self.sticker_bridge.header('POST', path, write=write, body=body)
            con.request('GET' if body is None else 'POST',path,body=body,headers=headers)
            response = con.getresponse()
            reason = f'http_{response.status}' if response.status not in statuses else 'content_type'
            if expired and response.status==410:raise LookupError('upstream_event_or_cursor_expired')
            if missing and response.status==404:raise LookupError('upstream_unsupported')
            if response.status not in statuses or response.getheader('Content-Type','').split(';')[0].strip().lower() not in types:
                raise ValueError('upstream_unavailable')
            if response.getheader('Content-Encoding', 'identity').lower() != 'identity':
                reason = 'encoding'
                raise ValueError('upstream_encoding')
            reason = 'size'
            length = response.getheader('Content-Length')
            if length is not None and (not length.isdigit() or int(length)>limit):
                raise ValueError('upstream_size')
            data=response.read(limit+1)
            if expired_flag.is_set() or time.monotonic() >= deadline:
                reason = 'timeout'
                raise TimeoutError('upstream_timeout')
            if len(data)>limit:raise ValueError('upstream_size')
            reason = 'invalid_response'
            result = decode(data) if decode is not None else data
            reason = None
            return (response.status, result) if include_status else result
        except http.client.HTTPException as exc:
            if expired_flag.is_set() or time.monotonic() >= deadline:
                reason = 'timeout'
                raise TimeoutError('upstream_timeout') from exc
            reason = 'protocol'
            raise ValueError('upstream_protocol') from exc
        except OSError as exc:
            if expired_flag.is_set() or isinstance(exc, TimeoutError) or time.monotonic() >= deadline:
                reason = 'timeout'
                if not isinstance(exc, TimeoutError):
                    raise TimeoutError('upstream_timeout') from exc
            else:
                reason = 'connection_refused' if isinstance(exc, ConnectionRefusedError) else 'connection'
            raise
        except UnicodeError as exc:
            raise ValueError('upstream_protocol') from exc
        finally:
            if timer is not None:timer.cancel()
            con.close()
            if self.cockpit_reads and payload is None:
                log_cockpit_read(path, started, reason)


class DemoClient:
    """Only the desktop's Demo snapshot and its two maintained mask scripts."""
    ASSETS={'/demo-mask.js':'/demo_mask.js','/demo-mode.js':'/demo_mode.js'}

    def __init__(self,port):
        self.upstream=Upstream(port,cockpit_reads=True)

    def status(self):
        # Shared preference values are at most 16 Ki characters; allow their
        # UTF-8 expansion plus the finite user/host identity envelope.
        try:return self.upstream._read('/telemetry/demo','application/json',128*1024,missing=True,
                                       decode=self._decode_status)
        except LookupError:return {'version':1,'supported':False,'on':False,'words':[],'identity':None}
        except ConnectionRefusedError:return {'version':1,'supported':False,'on':False,'words':[],'identity':None}

    @staticmethod
    def _decode_status(raw):
        value=json.loads(raw)
        if (not isinstance(value,dict) or set(value)!={'version','on','words','identity'} or
                type(value['version']) is not int or value['version']!=1 or type(value['on']) is not bool or
                not isinstance(value['words'],list) or len(value['words'])>4096 or
                any(not isinstance(word,str) or not 2<=len(word)<=16384 for word in value['words'])):
            raise ValueError('demo_schema')
        identity=value['identity']
        if value['on']:
            if (not isinstance(identity,dict) or set(identity)!={'users','hosts'} or
                    any(not isinstance(identity[key],list) or len(identity[key])>16 or
                        any(not isinstance(name,str) or not 1<=len(name)<=254 for name in identity[key])
                        for key in ('users','hosts')) or not any(identity.values())):
                raise ValueError('demo_identity')
        elif identity is not None or value['words']:
            raise ValueError('demo_disabled_state')
        return dict(value,supported=True)

    def identity(self):
        def decode(raw):
            source=json.loads(raw)
            if not isinstance(source,dict):raise ValueError('demo_identity')
            identity={key:source.get(key) for key in ('users','hosts')}
            self._decode_status(json.dumps(dict(version=1,on=True,words=[],identity=identity)))
            return identity
        return self.upstream._read('/telemetry/identity','application/json',32768,decode=decode)

    def asset(self,path):
        if path not in self.ASSETS:raise ValueError('demo_asset')
        return self.upstream._read(self.ASSETS[path],('text/javascript','application/javascript'),128*1024)


def static_assets(root=HERE):
    """Fixed bundled files only; no file path, overlay or provider lookup."""
    fixed = {
        '/': (root/'mobile/index.html', 'text/html; charset=utf-8'),
        '/reader-pane': (root/'mobile/index.html', 'text/html; charset=utf-8'),
        '/manifest.webmanifest': (root/'mobile/manifest.webmanifest', 'application/manifest+json; charset=utf-8'),
        '/mobile.css': (root/'mobile/mobile.css', 'text/css; charset=utf-8'),
        '/stickers.js': (root/'mobile/stickers.js', 'text/javascript; charset=utf-8'),
        '/mobile.js': (root/'mobile/mobile.js', 'text/javascript; charset=utf-8'),
        '/reader_voice.js': (root/'mobile/reader_voice.js', 'text/javascript; charset=utf-8'),
        '/read_aloud.js': (root/'mobile/read_aloud.js', 'text/javascript; charset=utf-8'),
        '/reader_voice.css': (root/'mobile/reader_voice.css', 'text/css; charset=utf-8'),
        '/mobile-session-controls.js': (root/'mobile/session_controls.js', 'text/javascript; charset=utf-8'),
        '/mobile-session-controls.css': (root/'mobile/session_controls.css', 'text/css; charset=utf-8'),
        '/mobile-model-switch.js': (root/'mobile/model_switch.js', 'text/javascript; charset=utf-8'),
        '/mobile-usage.js': (root/'mobile/usage.js', 'text/javascript; charset=utf-8'),
        '/mobile-workspace.js': (root/'mobile/workspace.js', 'text/javascript; charset=utf-8'),
        '/mobile-workspace.css': (root/'mobile/workspace.css', 'text/css; charset=utf-8'),
        '/machine-resources.js': (root/'mobile/machine_resources.js', 'text/javascript; charset=utf-8'),
        '/model-load.js': (root/'mobile/model_load.js', 'text/javascript; charset=utf-8'),
        '/spawn_worktrees.js': (root/'spawn_worktrees.js', 'text/javascript; charset=utf-8'),
        '/mobile-spawn.js': (root/'mobile/spawn.js', 'text/javascript; charset=utf-8'),
        '/mobile-spawn-controls.js': (root/'mobile/spawn_controls.js', 'text/javascript; charset=utf-8'),
        '/mobile-spawn-controls.css': (root/'mobile/spawn_controls.css', 'text/css; charset=utf-8'),
        '/goo_menu.js': (root/'mobile/goo_menu.js', 'text/javascript; charset=utf-8'),
        '/goo_menu.css': (root/'mobile/goo_menu.css', 'text/css; charset=utf-8'),
        '/mobile-theme.js': (root/'mobile/theme.js', 'text/javascript; charset=utf-8'),
        '/theme_core.js': (root/'theme_core.js', 'text/javascript; charset=utf-8'),
        '/push.js': (root/'mobile/push.js', 'text/javascript; charset=utf-8'),
        '/push-sw.js': (root/'mobile/push-sw.js', 'text/javascript; charset=utf-8'),
        '/demo-sync.js': (root/'mobile/demo_sync.js', 'text/javascript; charset=utf-8'),
        '/network_view.js': (root/'mobile/network_view.js', 'text/javascript; charset=utf-8'),
        '/mail_comets.js': (root/'mobile/mail_comets.js', 'text/javascript; charset=utf-8'),
        '/conversation_markdown.js': (root/'mobile/conversation_markdown.js', 'text/javascript; charset=utf-8'),
        '/conversation_document_quote.js': (root/'mobile/conversation_document_quote.js', 'text/javascript; charset=utf-8'),
        '/conversation_visual.js': (root/'mobile/conversation_visual.js', 'text/javascript; charset=utf-8'),
        '/pasted_image_sync.js': (root/'mobile/pasted_image_sync.js', 'text/javascript; charset=utf-8'),
        '/conversation_doc_comments.js': (root/'mobile/conversation_doc_comments.js', 'text/javascript; charset=utf-8'),
        '/conversation_doc_comments.css': (root/'mobile/conversation_doc_comments.css', 'text/css; charset=utf-8'),
        '/html_view.js': (root/'mobile/html_view.js', 'text/javascript; charset=utf-8'),
        '/conversation_document.js': (root/'mobile/conversation_document.js', 'text/javascript; charset=utf-8'),
        '/conversation_steps.js': (root/'mobile/conversation_steps.js', 'text/javascript; charset=utf-8'),
        '/conversation_find.js': (root/'mobile/conversation_find.js', 'text/javascript; charset=utf-8'),
        '/conversation_find.css': (root/'mobile/conversation_find.css', 'text/css; charset=utf-8'),
        '/conversation.js': (root/'mobile/conversation.js', 'text/javascript; charset=utf-8'),
        '/pdf_viewer.js': (root/'mobile/pdf_viewer.js', 'text/javascript; charset=utf-8'),
        '/pdf_viewer.css': (root/'mobile/pdf_viewer.css', 'text/css; charset=utf-8'),
        '/reader_reply_motion.js': (root/'mobile/reader_reply_motion.js', 'text/javascript; charset=utf-8'),
        '/reader_reply_motion.css': (root/'mobile/reader_reply_motion.css', 'text/css; charset=utf-8'),
        '/reader_send_motion.js': (root/'mobile/reader_send_motion.js', 'text/javascript; charset=utf-8'),
        '/reader_send_motion.css': (root/'mobile/reader_send_motion.css', 'text/css; charset=utf-8'),
        '/network_core.js': (root/'network_core.js', 'text/javascript; charset=utf-8'),
        '/network_graph.css': (root/'network_graph.css', 'text/css; charset=utf-8'),
        '/worktree_translation.js': (root/'worktree_translation.js', 'text/javascript; charset=utf-8'),
        '/worktrees.js': (root/'worktrees.js', 'text/javascript; charset=utf-8'),
        '/worktrees.css': (root/'worktrees.css', 'text/css; charset=utf-8'),
        '/local_model_makers.js': (root/'local_model_makers.js', 'text/javascript; charset=utf-8'),
        '/network_node.js': (root/'network_node.js', 'text/javascript; charset=utf-8'),
    }
    for icon in ('orbit-192.png','orbit-512.png','orbit-maskable-512.png','apple-touch-icon.png','orbit-badge-96.png'):
        fixed['/icons/'+icon]=(root/'mobile/icons'/icon,'image/png')
    for font in ('fraunces-normal','fraunces-italic','ibm-plex-mono-400','ibm-plex-mono-500','ibm-plex-mono-600',
                 'ibm-plex-sans','ibm-plex-sans-jp-400'):
        fixed['/fonts/'+font+'.woff2']=(root/'mobile/fonts'/(font+'.woff2'),'font/woff2')
    for logo in ('orbit.svg','orbit-light.svg','anthropic.svg','openai.svg','google.svg','dot.svg','muse.svg','chatgpt.svg',
                 'opencode-go-dark.svg','opencode-go-light.svg',*LOCAL_MAKER_ASSETS):
        fixed['/assets/'+logo]=(root/'assets'/logo,'image/svg+xml')
    # Byte-identical canonical icon, bundled for the manual mobile reader even
    # when ordinary dashboard DeepSeek presentation is not opted in.
    fixed['/assets/dsh.svg']=(root/'mobile/assets/dsh.svg','image/svg+xml')
    fixed['/assets/hermes.png']=(root/'mobile/assets/hermes.png','image/png')
    fixed['/assets/deepseek.svg']=(root/'mobile/assets/deepseek.svg','image/svg+xml')
    # Names come from a fixed product-owned directory, never operator overlays.
    # The allowlist is fixed at server construction; traversal/query is rejected.
    for p in (root/'portraits_64').glob('*.png'):
        if re.fullmatch(r'[A-Za-z]+',p.stem) and not p.is_symlink():
            fixed['/portraits/'+p.name]=(p,'image/png')
    pdfjs_root = root/'mobile/vendor/pdfjs'
    for name in ('pdf.min.mjs', 'pdf.worker.min.mjs'):
        p = pdfjs_root/name
        if p.is_file() and not p.is_symlink():
            fixed['/vendor/pdfjs/'+name] = (p, 'text/javascript; charset=utf-8')
    for name in ('jbig2_nowasm_fallback.js', 'openjpeg_nowasm_fallback.js'):
        p = pdfjs_root/'wasm'/name
        if p.is_file() and not p.is_symlink():
            fixed['/vendor/pdfjs/wasm/'+name] = (p, 'text/javascript; charset=utf-8')
    cmaps_dir = pdfjs_root/'cmaps'
    if cmaps_dir.is_dir() and not cmaps_dir.is_symlink():
        for p in sorted(cmaps_dir.iterdir()):
            if re.fullmatch(r'[A-Za-z0-9_.-]+\.bcmap', p.name) and p.is_file() and not p.is_symlink():
                fixed['/vendor/pdfjs/cmaps/'+p.name] = (p, 'application/octet-stream')
    sfonts_dir = pdfjs_root/'standard_fonts'
    if sfonts_dir.is_dir() and not sfonts_dir.is_symlink():
        for p in sorted(sfonts_dir.iterdir()):
            if re.fullmatch(r'[A-Za-z0-9_.-]+\.(?:pfb|ttf)', p.name) and p.is_file() and not p.is_symlink():
                mime = 'font/ttf' if p.suffix == '.ttf' else 'application/octet-stream'
                fixed['/vendor/pdfjs/standard_fonts/'+p.name] = (p, mime)
    return fixed


STATIC_REVALIDATE_EXTENSIONS = ('.js', '.mjs', '.css', '.svg', '.woff2', '.bcmap', '.pfb', '.ttf')
COMPRESSIBLE_MIME_PREFIXES = ('text/', 'application/javascript', 'application/json', 'image/svg+xml', 'application/manifest+json')
GZIP_MIN_BYTES = 256


def _accepts_gzip(headers):
    if headers is None:
        return False
    for raw in headers.get_all('Accept-Encoding', []):
        for part in raw.split(','):
            name, _, params = part.partition(';')
            if name.strip().lower() not in ('gzip', 'x-gzip'):
                continue
            q = 1.0
            for param in params.split(';'):
                key, sep, val = param.partition('=')
                if sep and key.strip().lower() == 'q':
                    try:
                        q = float(val.strip())
                    except ValueError:
                        q = 0.0
            if q > 0:
                return True
    return False


def _etag_matches(header_value, etag):
    if not header_value or not etag:
        return False
    bare = etag[2:] if etag.startswith('W/') else etag
    for raw in header_value.split(','):
        token = raw.strip()
        if not token:
            continue
        if token == '*':
            return True
        if token.startswith('W/'):
            token = token[2:]
        if token == bare:
            return True
    return False


def _is_compressible_mime(mime):
    media = mime.split(';', 1)[0].strip().lower()
    return media.startswith(COMPRESSIBLE_MIME_PREFIXES)


def _is_revalidated_static_path(path):
    return not path.startswith('/portraits/') and path.endswith(STATIC_REVALIDATE_EXTENSIONS)


def _inject_ui_version(data: bytes, ui_version: str) -> bytes:
    """Embed the mobile UI bundle digest in the HTML shell."""
    if not ui_version or not re.fullmatch(r'[0-9a-f]{12}', ui_version):
        return data
    return data.replace(b'</head>', f'<meta name="orrery-ui-version" content="{ui_version}">'.encode('ascii') + b'</head>', 1)


def _version_html_assets(data: bytes, resolve_hash) -> bytes:
    """Append ?v=<sha256[:12]> to static asset URLs in HTML shells so reloads skip 304s safely."""
    def replace(match):
        path = match.group(2).decode('ascii')
        ver = resolve_hash(path)
        if not ver:
            return match.group(0)
        return match.group(1) + match.group(2) + b'?v=' + ver.encode('ascii') + match.group(3)
    return _HTML_STATIC_URL_RE.sub(replace, data)


def render_app_metadata(path: str, data: bytes, public_origin: str) -> bytes:
    """Use the configured Serve device label for install and browser titles."""
    if not public_origin or path not in {'/', '/reader-pane', '/manifest.webmanifest'}:
        return data
    _, host, _ = admission.origin(public_origin)
    computer = host.split('.', 1)[0]
    name = f'ORRERY · {computer}'
    if path == '/manifest.webmanifest':
        manifest = json.loads(data)
        manifest['name'] = name
        # Keep the end of long labels visible, including any device suffix.
        manifest['short_name'] = computer if len(computer) <= 12 else f'{computer[:7]}…{computer[-4:]}'
        return json.dumps(manifest, ensure_ascii=False).encode('utf-8')
    title = name.encode('utf-8')
    # admission.origin validates the DNS label, so the name is safe in
    # both element text and the quoted attribute.
    return data.replace(b'<title>ORRERY</title>', b'<title>' + title + b'</title>', 1).replace(
        b'name="apple-mobile-web-app-title" content="ORRERY"',
        b'name="apple-mobile-web-app-title" content="' + title + b'"', 1)


class Handler(BaseHTTPRequestHandler):
    server_version = 'ORRERY-mobile'
    sys_version = ''
    protocol_version = 'HTTP/1.0'

    def setup(self):
        super().setup()
        self.connection.settimeout(5)

    def log_message(self, *args):
        # Do not persist raw request paths, supplied logins or query strings.
        pass

    def send_error(self, code, message=None, explain=None):
        self.close_connection = True
        self._send(code, {'ok':False,'error':'request_rejected'})

    def _send(self, status, data, mime='application/json; charset=utf-8', *, utf8=False, page=None,
              cache_control='no-store', etag=None, allow_gzip=False, gzip_cache_key=None):
        if isinstance(data, dict):
            data = json.dumps(data, separators=(',', ':'), allow_nan=False, ensure_ascii=not utf8).encode()
        extra = []
        if etag is not None:
            extra.append(('ETag', etag))
            if allow_gzip:
                extra.append(('Vary', 'Accept-Encoding'))
            if status == 200 and self.command in {'GET', 'HEAD'} and _etag_matches(self.headers.get('If-None-Match'), etag):
                self._send_headers(304, 0, mime, page=page, extra=extra, cache_control=cache_control)
                return
        elif allow_gzip:
            extra.append(('Vary', 'Accept-Encoding'))
        payload = data
        if (allow_gzip and status == 200 and len(data) >= GZIP_MIN_BYTES
                and _is_compressible_mime(mime) and _accepts_gzip(self.headers)):
            compressed = None
            if gzip_cache_key is not None and hasattr(self.server, 'get_gzip_cached'):
                compressed = self.server.get_gzip_cached(gzip_cache_key, etag, data)
            else:
                compressed = gzip.compress(data, compresslevel=6)
            if len(compressed) < len(data):
                payload = compressed
                extra.append(('Content-Encoding', 'gzip'))
        self._send_headers(status, len(payload), mime, page=page, extra=extra, cache_control=cache_control)
        if self.command != 'HEAD':
            self.wfile.write(payload)

    def _send_headers(self, status, length, mime, *, page=None, extra=(), cache_control='no-store'):
        self.send_response(status)
        policy={'shell':SHELL_CSP,'pane':PANE_CSP,'html':HTML_PREVIEW_CSP,'html-host':HTML_HOST_CSP,
                'media':"default-src 'none'; frame-ancestors 'self'"}.get(page,CSP)
        mic = '()'
        config = self.server.mobile_config
        if page in {'shell', 'pane'} and config.input_enabled and config.history_enabled:
            mic = '(self)'
            # Explicitly pin WSS too for engines that distinguish HTTPS and WSS in 'self'.
            endpoint = 'wss://' + config.public_origin.split('://', 1)[1] + '/view/voice/ws'
            policy = policy.replace("connect-src 'self'", "connect-src 'self' " + endpoint)
        for key,value in [('Content-Type',mime),('Content-Length',str(length)),
                          ('Cache-Control',cache_control),('Content-Security-Policy',policy),
                          ('X-Content-Type-Options','nosniff'),('Referrer-Policy','no-referrer'),
                          ('X-Frame-Options','SAMEORIGIN' if page in {'pane','media','html-host'} else 'DENY'),
                          ('Permissions-Policy',f'camera=(), microphone={mic}, geolocation=()'), *extra]:
            self.send_header(key,value)
        self.end_headers()

    def _is_document_navigation(self):
        return (self.command in {'GET', 'HEAD'}
                and self.headers.get_all('Sec-Fetch-Mode', []) == ['navigate']
                and self.headers.get_all('Sec-Fetch-Dest', []) == ['document'])

    def _is_cross_site_document_navigation(self):
        return (self._is_document_navigation()
                and self.headers.get_all('Sec-Fetch-Site', []) == ['cross-site'])

    def _is_cross_site_pdf_target(self, target):
        if not self.server.mobile_config.history_enabled:
            return False
        if not (target == self.path and target.startswith('/') and not target.startswith('//')
                and '#' not in target and '\\' not in target):
            return False
        path, sep, query = target.partition('?')
        if not sep or '%' in path or '%' in query:
            return False
        if path == '/view/conversation/document-media':
            return _is_valid_document_media_query(query)
        if path.startswith(PEER_RELAY_PREFIX):
            parsed = _parse_peer_relay_request(self.command, target)
            if parsed is None or parsed[1] != '/view/conversation/document-media':
                return False
            inner_path, inner_sep, inner_query = parsed[2].partition('?')
            return (inner_path == '/view/conversation/document-media'
                    and inner_sep == '?' and _is_valid_document_media_query(inner_query))
        return False

    def _send_document_notice(self, status, message):
        body = DOCUMENT_ERROR_HTML.format(message=message).encode('utf-8')
        self._send(status, body, 'text/html; charset=utf-8')

    def _admitted(self,*,write=False):
        cfg=self.server.mobile_config
        hosts=self.headers.get_all('Host',[])
        users=self.headers.get_all('Tailscale-User-Login',[])
        origins=self.headers.get_all('Origin',[])
        try:
            expected=admission.origin(cfg.public_origin)
            if len(hosts)!=1:return False
            if len(users)!=1 or users[0]!=cfg.owner_login:return False
            if len(origins)>1:return False
            if write and len(origins)!=1:return False
            host,port=admission.authority(hosts[0])
            if (host,port if port is not None else 443)!=expected[1:]:return False
            if origins and admission.origin(origins[0])!=expected:return False
        except (ValueError,TypeError):
            return False
        if self.headers.get_all('Authority',[]):return False
        words = self.requestline.split()
        target = words[1] if len(words) == 3 else ''
        site=self.headers.get_all('Sec-Fetch-Site',[])
        mode=self.headers.get_all('Sec-Fetch-Mode',[])
        dest=self.headers.get_all('Sec-Fetch-Dest',[])
        if any(len(values)>1 for values in (site,mode,dest)):return False
        if (site[0] if site else '').lower() not in {'','none','same-origin'}:
            # Android home shortcuts and links handed from the Android app to the
            # system browser arrive as cross-site top-level document navigations.
            # Admit only the root shell or a GET/HEAD document-media navigation
            # with a strict name + 32-hex ref query (PDF is checked before streaming).
            if not (self.command in {'GET','HEAD'}
                    and site==['cross-site'] and mode==['navigate'] and dest==['document']
                    and (target==self.path=='/' or self._is_cross_site_pdf_target(target))):
                return False
        if self.headers.get_all('Upgrade') and not (
                self.command=='GET' and re.fullmatch(r'/view/voice/ws(?:[?]language=(?:auto|ja|en))?', self.path)):return False
        if any(self.headers.get_all(h,[]) for h in ('Transfer-Encoding','X-HTTP-Method-Override','X-Method-Override','X-HTTP-Method')):return False
        lengths=self.headers.get_all('Content-Length',[])
        if write:
            if self.path.startswith(PEER_RELAY_PREFIX):
                parsed_post= _parse_peer_relay_request('POST', self.path)
                if parsed_post is not None and parsed_post[1]=='/view/conversation/path':
                    limit=64*1024
                elif parsed_post is not None and parsed_post[1].startswith('/view/terminal/'):
                    operation=parsed_post[1].removeprefix('/view/terminal/')
                    limit=mobile_input.ATTACHMENT_JSON_LIMITS.get(operation,mobile_input.MAX_JSON_BYTES)
                else:
                    limit=mobile_input.MAX_JSON_BYTES
            else:
                operation=self.path.removeprefix('/view/terminal/')
                limit=(MAX_CHILD_HANDOFF_BYTES if self.path=='/view/spawn'
                       else 4096 if self.path=='/view/worktrees/title'
                       else 65536 if self.path=='/view/worktrees/translate'
                       else 14000000 if self.path=='/view/conversation/pasted-image'
                       else 550000 if self.path=='/view/conversation/ink'
                       else 256*1024 if self.path=='/voice/pdf/split'
                       else 3200 if self.path in {'/voice/pdf/say','/voice/pdf/voices'}
                       else 64*1024 if self.path in ('/view/conversation/path','/view/conversation/path?click=1')
                       else mobile_input.ATTACHMENT_JSON_LIMITS.get(operation,mobile_input.MAX_JSON_BYTES))
            if (len(lengths)!=1 or re.fullmatch(r'[0-9]{1,8}',lengths[0]) is None or not 0<int(lengths[0])<=limit
                    or self.headers.get_all('Content-Type',[])!=['application/json']
                    or any(self.headers.get_all(h,[]) for h in ('Content-Encoding','Expect'))):return False
        elif len(lengths)>1 or (lengths and lengths[0]!='0'):return False
        path, _, query = target.partition('?')
        if path.startswith(PEER_RELAY_PREFIX):
            if (target == self.path and target.startswith('/') and not target.startswith('//')
                    and '#' not in target):
                return True
            return False
        # The peer snapshot handler rejects all queries, including encoded ones.
        # /view/mail decodes and re-validates its two bounded pair names.
        encoded_query = self.command in {'GET', 'HEAD'} and (path in SPAWN_FOLDER_ROUTES or path in {PEER_SNAPSHOT_ROUTE, '/view/mail'})
        if (target == self.path and target.startswith('/') and not target.startswith('//')
                and '#' not in target and '\\' not in target and '%' not in path
                and (encoded_query or '%' not in query)):
            return True
        return False

    def do_GET(self):
        if not self._admitted():
            if self._is_document_navigation():
                self._send_document_notice(403, DOCUMENT_DENIED_TEXT)
            else:
                self._send(403,{'ok':False,'error':'request_denied'})
            return
        parts=urlsplit(self.path)
        if parts.path in ('/view/worktrees','/view/worktrees/detail','/view/worktrees/history','/view/worktrees/peers','/view/worktrees/peers/revision','/view/worktrees/revision','/view/worktrees/inventory'):
            config=self.server.mobile_config
            if not config.history_enabled:
                self._send(403,{});return
            history=self.path=='/view/worktrees/peers' or re.fullmatch(
                r'/view/worktrees/(?:history|peers)\?repo=[0-9a-f]{32}(?:&(?:before|page|entry)=[0-9a-f]{32})?',self.path)
            if not history and not re.fullmatch(r'/view/worktrees(?:/inventory|/revision|/peers/revision|/detail\?id=[0-9a-f]{32})?',self.path):
                self._send(400,{});return
            try:
                if history:
                    code,data=Upstream(config.upstream_port)._read('/api'+self.path[5:],'application/json',
                        512*1024,timeout=6,statuses=(200,400,403,404,409,503),include_status=True)
                    self._send(code,data if code==200 else {});return
                data=Upstream(config.upstream_port)._read('/api'+self.path[5:],'application/json',
                                                        MAX_UPSTREAM_BYTES,timeout=6)
                if self.path in ('/view/worktrees','/view/worktrees/inventory'):
                    data=json.loads(data)
                    data['can_edit']=bool(data.get('can_edit') and self.server.mobile_can_send())
            except (OSError,ValueError):
                self._send(503,{});return
            self._send(200,data);return
        if self.path=='/view/conversation/html-host' and self.server.mobile_config.history_enabled:
            self._send(200,HTML_HOST,'text/html; charset=utf-8',page='html-host');return
        scripts={'/view/conversation/html.js':'/conversation_html.js',
                 '/view/conversation/document-changes.js':'/conversation_document_changes.js',
                 '/view/conversation/workbook.js':'/conversation_workbook.js'}
        if parts.path in scripts and self.server.mobile_config.history_enabled:
            if parts.query:
                self._send(400, {'error':'invalid_query'});return
            try:
                data = Upstream(self.server.mobile_config.cockpit_port)._read(
                    scripts[parts.path], ('text/javascript','application/javascript'), 128 * 1024)
            except (OSError, ValueError):
                self._send(503, {'error':'unavailable'});return
            self._send(200, data, 'text/javascript; charset=utf-8');return
        if parts.path in {'/view/visual/conversation_ink.js','/view/visual/conversation_video_region.js','/view/visual/conversation_mesh.js',
                          '/view/visual/conversation_mesh_worker.js'}:
            config = self.server.mobile_config
            if (self.command != 'GET' or parts.query or not config.history_enabled or
                    (parts.path.endswith(('video_region.js','conversation_ink.js')) and (not config.input_enabled or not self.server.mobile_can_send()))):
                self._send(404, {'error':'not_found'});return
            try:
                data = Upstream(config.cockpit_port)._read('/'+parts.path.rsplit('/',1)[1],
                    ('text/javascript','application/javascript'), 128 * 1024)
            except (OSError, ValueError):
                self._send(503, {'error':'unavailable'});return
            self._send(200, data, 'text/javascript; charset=utf-8');return
        if parts.path in {'/view/voice/ws', '/view/voice/worklet.js', '/view/voice/voices','/view/voice/player.js','/view/voice/faces.js'}:
            config = self.server.mobile_config
            if (self.command != 'GET' or not config.input_enabled or not config.history_enabled
                    or not self.server.mobile_can_send()):
                self._send(404, {'error':'not_found'});return
            if parts.path.endswith('.js'):
                if parts.query:
                    self._send(400, {'error':'invalid_query'});return
                try:
                    asset={'player.js':'/conversation_pdf_speech.js','faces.js':'/voice_scientists.js',
                           'worklet.js':'/voice_worklet.js'}[parts.path.rsplit('/',1)[1]]
                    data = Upstream(config.cockpit_port)._read(asset,
                        ('text/javascript','application/javascript'), 128 * 1024)
                except (OSError, ValueError):
                    self._send(503, {'error':'voice_unavailable'});return
                self._send(200, data, 'text/javascript; charset=utf-8');return
            if __package__:
                from . import mobile_voice
            else:
                import mobile_voice
            if parts.path.endswith('/voices'):
                if parts.query:
                    self._send(400, {'error':'invalid_query'});return
                try:
                    voices = mobile_voice.chosen_voices(Upstream(config.cockpit_port)._read(
                        '/telemetry/prefs', 'application/json', 1024 * 1024))
                except (OSError, ValueError, AttributeError):
                    self._send(503, {'error':'voice_unavailable'});return
                self._send(200, voices);return
            if parts.query and not re.fullmatch(r'language=(?:auto|ja|en)', parts.query):
                self._send(400, {'error':'invalid_query'});return
            if not self.headers.get_all('Origin') or not mobile_voice.valid_upgrade(self.headers):
                self._send(403, {'error':'request_denied'});return
            mobile_voice.connect(self);return
        if self.path.startswith(PEER_RELAY_PREFIX):
            self._peer_relay_get();return
        parts=urlsplit(self.path)
        if parts.path == '/view/stickers':
            if self.command != 'GET' or not re.fullmatch(r'/view/stickers(?:[?]before=[1-9][0-9]{0,17})?', self.path):
                self._send(400, {'error':'invalid_query'})
                return
            self._stickers('list', before=int(parts.query.partition('=')[2] or 0))
            return
        if parts.path in SPAWN_FOLDER_ROUTES or parts.path in {'/view/spawn','/view/spawn/status'}:
            self._spawn_get(parts);return
        if self.path=='/view/push':
            self._send(200,self.server.mobile_push.capability());return
        if parts.path=='/api/edge-messages':
            # Peer-relayed PC drawer request: the mail server forwards the
            # owner-authenticated GET here, exactly like /view/mail.
            query=parse_qs(parts.query,keep_blank_values=True)
            a=query.get('a',[''])[0];b=query.get('b',[''])[0];limit=query.get('limit',['60'])[0]
            if (set(query)-{'a','b','limit'} or any(len(v)!=1 for v in query.values())
                    or not NAME.fullmatch(a) or not NAME.fullmatch(b)
                    or not limit.isdigit() or not 1<=int(limit)<=80):
                self._send(400,{'ok':False,'error':'invalid_edge_query'});return
            if self.command=='HEAD':self._send(200,b'');return
            try:self._send(200,self.server.mobile_upstream.edge_messages(a,b,int(limit)))
            except (OSError,ValueError,TypeError):self._send(503,{'ok':False,'error':'edge_unavailable'})
            return
        if self.path in {'/view/demo','/view/demo-identity'} or self.path in DemoClient.ASSETS:
            if self.command=='HEAD':self._send(200,b'');return
            try:
                if self.path=='/view/demo':
                    self._send(200,self.server.mobile_demo.status())
                elif self.path=='/view/demo-identity':self._send(200,self.server.mobile_demo.identity())
                else:self._send(200,self.server.mobile_demo.asset(self.path),'text/javascript; charset=utf-8')
            except (OSError,ValueError,TypeError):self._send(503,{'ok':False,'error':'demo_unavailable'})
            return
        if self.path=='/view/terminal':
            if self.command=='HEAD':self._send(200,b'');return
            steer=self.headers.get_all(mobile_input.STEER_HEADER,[])
            if steer and steer!=['1']:
                self._send(400,{'error':'input_request_invalid'});return
            instance_identity=self.headers.get_all(mobile_input.INSTANCE_IDENTITY_HEADER,[])
            if instance_identity and instance_identity!=['1']:
                self._send(400,{'error':'input_request_invalid'});return
            if not self.server.mobile_can_send():
                self._send(200,{'contract':mobile_input.CONTRACT,'enabled':False});return
            try:
                options={}
                if steer:options['steer']=True
                if instance_identity:options['instance_identity']=True
                capability=self.server.mobile_input.call('capability',**options)
                if not self.server.mobile_session_controls:
                    capability={key:value for key,value in capability.items() if key not in {'session_controls','session_resume','session_speed'}}
                if not instance_identity and 'instance_identity' in capability:
                    capability={key:value for key,value in capability.items() if key!='instance_identity'}
                self._send(200,capability)
            except Exception:self._send(503,{'error':'input_unavailable','enabled':False})
            return
        if self.path=='/view/history':
            if self.command=='HEAD':self._send(200,b'');return
            cfg=self.server.mobile_config
            body={'enabled':cfg.history_enabled,'page_events':mobile_history.PAGE_EVENTS}
            if not cfg.history_enabled:body['reason']='disabled' if cfg.phone_policy_reviewed else 'policy_not_reviewed'
            self._send(200,body);return
        if parts.path == '/view/quotas':
            if parts.query:
                self._send(400, {'error': 'invalid_usage_query'});return
            if self.command == 'HEAD':
                self._send(200, b'');return
            try:
                self._send(200, self.server.mobile_upstream.usage())
            except (OSError, ValueError):
                self._send(503, {'error': 'usage_unavailable'})
            return
        if self.path == '/view/model-inventory' and self.command == 'GET':
            self._models()
            return
        if parts.path=='/view/model-load':
            query=parse_qs(parts.query,keep_blank_values=True);name=query.get('name',[None])
            if set(query)-{'name'} or len(name)!=1 or name[0] is not None and not NAME.fullmatch(name[0]):
                self._send(400,{'error':'invalid_model_load_query'});return
            if self.command=='HEAD':self._send(200,b'');return
            try:self._send(200,self.server.mobile_upstream.model_load(name[0]))
            except (OSError,ValueError):self._send(503,{'error':'model_load_unavailable'})
            return
        if parts.path == PEER_SNAPSHOT_ROUTE:
            if '?' in self.path:
                self._send(400, {'error': 'invalid_peer_snapshot_query'});return
            if self.command == 'HEAD':
                self._send(200, b'');return
            try:
                payload = self.server.mobile_upstream.peer_snapshot()
                _project_peer_profiles(payload)
                body = json.dumps(payload, separators=(',', ':'), allow_nan=False).encode()
                self.server.record_peer_names(payload)
            except (OSError, ValueError):
                self._send(503, {'error': 'peer_snapshot_unavailable'})
            else:
                self._send(200, body, allow_gzip=True)
            return
        if parts.path=='/view/conversation' and self.server.mobile_config.history_enabled:
            # The phone selects an agent from the published roster and may
            # return an issued page token. It never supplies a path or cursor.
            query=parse_qs(parts.query,keep_blank_values=True)
            nm=query.get('name',[''])[0];token=query.get('page',[None])[0]
            if (set(query)-{'name','page'} or any(len(v)!=1 for v in query.values()) or not NAME.fullmatch(nm)
                    or token is not None and not mobile_history.TOKEN.fullmatch(token)):
                self._send(400,{'ok':False,'error':'invalid_history_query'});return
            if not self.server.known_conversation(nm):
                self._send(404,{'ok':False,'error':'agent_unavailable'});return
            if self.command=='HEAD':self._send(200,b'');return
            # UTF-8 on the wire: \u escapes would double a Japanese page.
            try:self._send(200,mobile_history.encode(self.server.mobile_history.page(nm,token,details=self.server.mobile_config.input_enabled)))
            except LookupError:self._send(410,{'ok':False,'error':'page_expired'})
            except mobile_history.HistoryUnavailable as exc:
                self._send(409 if exc.code=='history_changed' else 503 if exc.code in {'history_unavailable','dashboard_unavailable','history_slow'} else 200,
                           {'ok':False,'error':exc.code,'reason_code':exc.reason_code})
            except Exception:self._send(503,{'ok':False,'error':'history_unavailable','reason_code':''})
            return
        if parts.path=='/view/conversation/document-media' and self.server.mobile_config.history_enabled:
            self._document_media_get(parts)
            return
        if parts.path in {'/view/conversation/preview','/view/conversation/diff',
                          '/view/conversation/detail',HTML_PREVIEW_ROUTE} and self.server.mobile_config.history_enabled:
            # Only a roster name and an ID this relay issued on a history page.
            # The request never contains a cockpit reference or path.
            kind=parts.path.rsplit('/',1)[1]
            if kind in {'diff','detail'} and not self.server.mobile_config.input_enabled:
                self._send(403,{'ok':False,'error':kind+'_unavailable'});return
            allowed={'name','ref','thumbnail'} if kind=='preview' else {'name','ref'}
            query=parse_qs(parts.query,keep_blank_values=True)
            if kind=='preview' and query.get('html')==['1']:
                allowed={'name','ref','html','image'}
            nm=query.get('name',[''])[0];ref=query.get('ref',[''])[0]
            if (set(query)-allowed or not {'name','ref'}<=set(query)
                    or 'thumbnail' in query and query['thumbnail']!=['1']
                    or any(len(v)!=1 for v in query.values()) or not NAME.fullmatch(nm)
                    or not mobile_history.TOKEN.fullmatch(ref)):
                self._send(400,{'ok':False,'error':'invalid_'+kind+'_query'});return
            if not self.server.known_conversation(nm):
                self._send(404,{'ok':False,'error':'agent_unavailable'});return
            if self.command=='HEAD' and kind!='html':self._send(200,b'');return
            try:
                options={'thumbnail':True} if 'thumbnail' in query else {}
                client=self.server.mobile_history
                if kind=='html':
                    body=client.preview(nm,ref,html=True)
                    self._send(200,body,'text/html; charset=utf-8',page='html')
                    return
                if 'html' in query:
                    value=client.html_document(nm,ref,query.get('image',[None])[0])
                else:
                    value=getattr(client,kind)(nm,ref,**options)
                self._send(200,mobile_history.encode(value))
            except LookupError:self._send(410,{'ok':False,'error':kind+'_expired'})
            except mobile_history.HistoryUnavailable as exc:
                status = 503 if exc.code in {kind+'_unavailable','dashboard_unavailable','history_slow'} else 200
                self._send(400 if kind=='html' else status,{'ok':False,'error':exc.code})
            except Exception:self._send(503,{'ok':False,'error':kind+'_unavailable'})
            return
        if parts.path=='/view/snapshot':
            query=parse_qs(parts.query,keep_blank_values=True)
            if set(query)-{'window'} or len(query.get('window',[]))>1 or query.get('window',['day'])[0] not in WINDOWS:
                self._send(400,{'ok':False,'error':'invalid_window'});return
            if self.command=='HEAD':self._send(200,b'');return
            window=query.get('window',['day'])[0]
            if isinstance(self.server.mobile_store,SnapshotStore) and isinstance(self.server.mobile_mail,MobileMailStore):
                payload,expected_inst,generation=self.server.mobile_store.snapshot_with_meta(window)
                observed=self.server.mobile_mail.observe(
                    payload,expected_instance=expected_inst,generation=generation)
                if observed and payload.get('sources',{}).get('mail',{}).get('status')=='available':
                    self.server.mobile_mail.start_warm()
            else:
                payload=self.server.mobile_store.snapshot(window)
                self.server.mobile_mail.observe(payload)
                if payload.get('sources',{}).get('mail',{}).get('status')=='available':
                    self.server.mobile_mail.start_warm()
            payload['mail_cache']=self.server.mobile_mail.progress()
            if payload['sources'].get('agents', {}).get('status') == 'available':
                payload = {**payload, **getattr(self.server.mobile_upstream, 'model_summary', {})}
            stats = getattr(self.server.mobile_upstream, 'sticker_summary', None)
            if stats and payload['sources'].get('agents',{}).get('status') == 'available':
                payload['stickers']={k:v for k,v in stats.items() if k!='items'}  # Counts only. The deck reads the text.
            unavailable=all(x['status']=='unavailable' for x in payload['sources'].values())
            if not unavailable and hasattr(self.server, 'mobile_ui_version'):
                ui_version = self.server.mobile_ui_version
                if ui_version:
                    payload = {**payload, 'ui_version': ui_version}
            self._send(503 if unavailable else 200, payload, allow_gzip=True);return
        if parts.path=='/view/agent-identity':
            query=parse_qs(parts.query,keep_blank_values=True)
            nm=query.get('name',[''])[0]
            if set(query)!={'name'} or len(query.get('name',[]))!=1 or not NAME.fullmatch(nm):
                self._send(400,{'ok':False,'error':'invalid_agent_identity'});return
            if self.command=='HEAD':self._send(200,b'');return
            try:
                data=Upstream(self.server.mobile_config.upstream_port)('agents:live')
                identity=_resolve_live_agent_identity(data,nm)
            except (OSError,ValueError,TypeError,KeyError,http.client.HTTPException):
                self._send(503,{'ok':False,'error':'identity_unavailable'});return
            if identity is None:
                self._send(200,{'ok':True,'found':False});return
            self._send(200,{'ok':True,'found':True,**identity});return
        if parts.path in {'/view/message','/view/mail'}:
            query=parse_qs(parts.query,keep_blank_values=True)
            window=query.get('window',['day'])[0]
            allowed={'window','event','mode','message'} if parts.path=='/view/message' else {'window','cursor','a','b','direction','shadow','preview'}
            if set(query)-allowed or any(len(v)!=1 for v in query.values()) or window not in WINDOWS:
                self._send(400,{'error':'invalid_mail_query'});return
            key=query.get('event',[''])[0];cursor=query.get('cursor',[None])[0]
            pair=None;direction=query.get('direction',['both'])[0]
            shadow=query.get('shadow',[None])[0];mode=query.get('mode',['content'])[0]
            # The Mail id from the card's notification (#949): the body is
            # returned only when the event is that Mail.
            message_id=query.get('message',[None])[0]
            if shadow not in {None,'1'} or query.get('preview',['1'])!=['1']:self._send(400,{'error':'invalid_mail_query'});return
            if parts.path=='/view/message':
                valid=bool(EVENT_KEY.fullmatch(key)) and mode in {'content','subject'} and (
                    message_id is None or mode=='content' and bool(MAIL_MESSAGE_ID.fullmatch(message_id)))
            else:
                pair_fields=set(query)&{'a','b','direction'}
                if pair_fields:
                    pair=(query.get('a',[''])[0],query.get('b',[''])[0])
                valid=(shadow!='1' or not pair_fields) and (cursor is None or bool(EVENT_KEY.fullmatch(cursor))) and (
                    pair is not None and pair_fields=={'a','b','direction'} and all(endpoint(n,shadow=True) for n in pair) and
                    direction in {'both','forward','reverse'} and (pair[0]!=pair[1] or direction=='both') or
                    pair is None and (cursor is not None or shadow=='1' or 'preview' in query))
            if not valid:self._send(400,{'error':'invalid_mail_query'});return
            instance_check={}
            page_meta={'preview':True} if 'preview' in query else {}
            if isinstance(self.server.mobile_store,SnapshotStore) and isinstance(self.server.mobile_mail,MobileMailStore):
                record=self.server.mobile_store.published_record(window)
                if pair:
                    known=lambda n:'@' in n or any(a['name']==n for a in record[0]['agents'])
                    if record is None or not all(known(n) for n in pair):
                        self.server._maybe_warm_snapshot(window)
                        record=self.server.mobile_store.published_record(window)
                    if record is None or not all(known(n) for n in pair):
                        self._send(404,{'error':'pair_unavailable'});return
                if record is not None:
                    instance_check['expected_instance']=record[1]
                    page_meta['generation']=record[2]
            elif pair and not all('@' in n or self.server.mobile_store.known_agent(window,n) for n in pair):
                self._send(404,{'error':'pair_unavailable'});return
            if self.command=='HEAD':self._send(200,b'');return
            try:
                if mode=='subject':payload=self.server.mobile_mail.subject(window,key,**instance_check)
                elif parts.path=='/view/message':
                    claimed={} if message_id is None else {'message_id':int(message_id)}
                    payload=self.server.mobile_mail.message(window,key,**instance_check,**claimed)
                elif pair is None:payload=self.server.mobile_mail.page(window,cursor,include_shadow=shadow=='1',**instance_check,**page_meta)
                else:payload=self.server.mobile_mail.page(window,cursor,pair=pair,direction=direction,**instance_check,**page_meta)
                if 'expected_instance' in instance_check:
                    latest=self.server.mobile_store.published_record(window)
                    if latest is None or latest[1]!=instance_check['expected_instance']:
                        raise ValueError('mail_instance_mismatch')
                if parts.path=='/view/mail' and pair is None and cursor is None and shadow=='1' and hasattr(self.server.mobile_store,'states_for'):
                    try:
                        states,states_truncated=self.server.mobile_store.states_for(window)
                        payload={**payload,'states':states,'states_truncated':states_truncated}
                    except (OSError,ValueError,TypeError):
                        pass
                self._send(200,payload)
            except MailMessageMismatch:self._send(404,{'error':'mail_message_mismatch'})
            except LookupError:self._send(410,{'error':'mail_event_or_cursor_expired'})
            except (OSError,ValueError,TypeError):self._send(503,{'error':'mail_unavailable'})
            return
        if parts.path=='/view/portrait':
            query=parse_qs(parts.query,keep_blank_values=True)
            window=query.get('window',['day'])[0];nm=query.get('name',[''])[0]
            if set(query)-{'name','window'} or any(len(v)!=1 for v in query.values()) or window not in WINDOWS or not NAME.fullmatch(nm):
                self._send(400,{'ok':False,'error':'invalid_portrait'});return
            if not self.server.ensure_known_portrait(window,nm):
                if 'window' in query or not self.server.ensure_known_name(nm):
                    self._send(404,{'ok':False,'error':'portrait_unavailable'});return
            if self.command=='HEAD':self._send(200,b'','image/png');return
            try:
                data=Upstream(self.server.mobile_config.upstream_port).portrait(nm)
                self._send(200,data,'image/png',cache_control=PORTRAIT_CACHE_CONTROL)
            except (OSError,ValueError):self._send(503,{'ok':False,'error':'portrait_unavailable'})
            return
        requested_version=None
        if parts.query:
            if (_is_revalidated_static_path(parts.path)
                    and (parts.path=='/network.css' or parts.path in self.server.mobile_assets)):
                match=STATIC_VERSION_RE.fullmatch(parts.query)
                if match is None:
                    self._send(404,{'ok':False,'error':'not_found'});return
                requested_version=match.group(1)
            else:
                self._send(404,{'ok':False,'error':'not_found'});return
        if parts.path=='/network.css':
            # One maintained PC stylesheet. Only its authored style block,
            # never the full dashboard HTML/script/operation surface, is served.
            try:
                data,_,digest=self.server.static_asset_entry('/network.css')
                etag='"' + digest[:32] + '"'
                cc=IMMUTABLE_CACHE_CONTROL if requested_version==digest[:12] else 'no-cache'
                self._send(200, data, 'text/css; charset=utf-8', cache_control=cc,
                           etag=etag, allow_gzip=True, gzip_cache_key='/network.css')
            except (OSError,ValueError):self._send(503,{'ok':False,'error':'asset_unavailable'})
            return
        if parts.path=='/reader-pane' and parts.query:
            self._send(404,{'ok':False,'error':'not_found'});return
        if parts.path.startswith('/portraits/photo/'):
            # Only bundled stems. Never proxy a client-supplied agent or filesystem path.
            stem=parts.path.removeprefix('/portraits/photo/').removesuffix('.png')
            asset=self.server.mobile_assets.get('/portraits/'+stem+'.png')
            if not asset or not re.fullmatch('[A-Za-z]+',stem) or parts.path!='/portraits/photo/'+stem+'.png':
                self._send(404,{'error':'not_found'});return
            try:
                data=Upstream(self.server.mobile_config.cockpit_port)._read(
                    '/telemetry/portrait?v=4&name='+stem+'&hi=1','image/png',512*1024)
                if not png_image(data):raise ValueError('portrait_format')
                self._send(200,data,'image/png',cache_control=PORTRAIT_CACHE_CONTROL)
            except (OSError,ValueError):
                self._send(503,{'error':'portrait_unavailable'})
            return
        asset=self.server.mobile_assets.get(parts.path)
        graph_asset=GRAPH_EFFECTS_ASSETS.get(parts.path)
        if asset is None and graph_asset is None:
            self._send(404,{'ok':False,'error':'not_found'});return
        try:
            digest=None
            if graph_asset is not None:
                mime=graph_asset[0]+'; charset=utf-8'
                cockpit=Upstream(self.server.mobile_config.cockpit_port)
                data=b'' if self.command=='HEAD' else cockpit.graph_effects_asset(parts.path)
            elif _is_revalidated_static_path(parts.path):
                data,mime,digest=self.server.static_asset_entry(parts.path)
            else:
                file,mime=asset
                if file.is_symlink():raise OSError('asset_symlink')
                data=render_app_metadata(parts.path,file.read_bytes(),self.server.mobile_config.public_origin)
            page={'/':'shell','/reader-pane':'pane'}.get(parts.path)
            if page in {'shell','pane'}:
                data=_version_html_assets(data,self.server.static_asset_version)
                if hasattr(self.server, 'mobile_ui_version'):
                    data=_inject_ui_version(data,self.server.mobile_ui_version)
            if parts.path.startswith('/portraits/'):
                self._send(200,data,mime,page=page,cache_control=PORTRAIT_CACHE_CONTROL)
            elif _is_revalidated_static_path(parts.path) and (graph_asset is None or self.command != 'HEAD'):
                etag='"' + (digest if digest is not None else hashlib.sha256(data).hexdigest())[:32] + '"'
                cc=IMMUTABLE_CACHE_CONTROL if digest is not None and requested_version==digest[:12] else 'no-cache'
                self._send(200,data,mime,page=page,cache_control=cc,
                           etag=etag,allow_gzip=True,gzip_cache_key=parts.path)
            else:
                allow_gzip=parts.path in {'/','/reader-pane','/manifest.webmanifest'}
                self._send(200,data,mime,page=page,cache_control='no-store',
                           allow_gzip=allow_gzip,gzip_cache_key=parts.path if allow_gzip else None)
        except LookupError:self._send(404,{'ok':False,'error':'not_found'})
        except (OSError,ValueError):self._send(503,{'ok':False,'error':'asset_unavailable'})

    def do_HEAD(self):self.do_GET()

    def _project_stickers(self, page):
        return dict(page, writable=bool(self.server.mobile_can_send()) and page.get("writable", True) is True)

    def _sticker_page(self, action, **fields):
        try:
            if self.server.mobile_stickers:
                page = self.server.mobile_stickers(action, **fields)
                history = self.server.mobile_history
                for row in page.get('items', ()):
                    note = row.pop('note', None)
                    if row.get('file'):
                        row['file'] = dict(label=row['file'], ref=history.sticker_ref(row['name'], row['key'])
                                           if history else None, **({'note': note} if note else {}))
                return self._project_stickers(page)
        except (ValueError, OSError, TypeError, http.client.HTTPException):
            pass
        return {'status':503}

    def _stickers(self, action, **fields):
        result = self._sticker_page(action, **fields)
        self._send(result['status'], result)

    def _speech(self):
        self.close_connection=True
        config=self.server.mobile_config
        if not (self._admitted(write=True) and config.history_enabled and config.input_enabled
                and self.server.mobile_can_send()):
            self._send(403,{'error':'request_denied'})
            return
        split=self.path.endswith('/split')
        listing=self.path.endswith('/voices')
        port=config.cockpit_port
        con=http.client.HTTPConnection('127.0.0.1',port,timeout=60)
        try:
            data=self._request_json(256*1024 if split else 3200,5)
            if listing:
                if data != {}:raise ValueError()
            elif (not isinstance(data,dict) or not isinstance(data.get('text'),str)
                    or len(data['text'])>(32000 if split else 400)):
                raise ValueError()
            body=json.dumps(data,ensure_ascii=False,separators=(',',':')).encode()
        except (ValueError,OSError):
            self._send(400,{'error':'invalid_text'})
            return
        try:
            con.request('POST',self.path,body,{'Content-Type':'application/json',
                        'Origin':f'http://127.0.0.1:{port}','Sec-Fetch-Site':'same-origin'})
            # A closed phone request must close the cockpit request too. Its
            # handler cancels synthesis on disconnect or when Converse starts.
            ready,_,_=select.select([self.connection,con.sock],[],[],60)
            if self.connection in ready:return
            if not ready:raise TimeoutError()
            with con.getresponse() as response:
                mime=response.headers.get_content_type()
                expected='application/json' if split or listing or response.status!=200 else 'audio/wav'
                if mime!=expected or response.status not in (200,400,409,502):raise ValueError()
                limit=16*1024*1024 if mime=='audio/wav' else 2*1024*1024
                content=response.read(limit+1)
                if len(content)>limit:raise ValueError()
                # The desktop player retries voice_in_use while its own output
                # watcher pauses it. A phone does not watch the PC's speakers.
                if not split and response.status==409 and json.loads(content)=={'error':'voice_in_use'}:
                    self._send(409,{'error':'conversation_active'})
                    return
                self._send(response.status,content,mime)
        except (OSError,ValueError,http.client.HTTPException):
            self._send(503,{'error':'voice_unavailable'})
        finally:
            con.close()

    def _models(self, machine=None):
        write = self.command == 'POST'
        payload = None
        if write:
            self.close_connection = True
            if not self.server.mobile_can_send():
                self._send(403, {'error': 'request_denied'})
                return
            try:
                if int(self.headers['Content-Length']) > 512:
                    raise ValueError
                payload = self._request_json(512, 5)
                if (not isinstance(payload, dict) or set(payload) != {'token'}
                        or not isinstance(payload['token'], str) or not re.fullmatch('[0-9a-f]{64}', payload['token'])):
                    raise ValueError
            except (ValueError, OSError):
                self._send(400, {'error': 'invalid_request'})
                return
        upstream = self.server.mobile_upstream
        try:
            if machine:
                path = '/api/model-control' if write else '/api/model-inventory'
                status, mime, raw, *_ = upstream.peer_relay(
                    self.command, machine, path, body=json.dumps(payload).encode() if write else None, timeout=12)
                if mime.partition(';')[0] != 'application/json':
                    raise ValueError
            else:
                status, raw = upstream.models(payload)
            result = mobile_input.decode_json(raw, max_bytes=MAX_UPSTREAM_BYTES)
            if not write and not self.server.mobile_can_send():
                for host in result.get('inventory', []):
                    for model in host.get('models', []):
                        model.pop('review', None)
        except (ValueError, OSError, TypeError, AttributeError):
            self._send(503, {'error': 'model_unavailable'})
            return
        if write and status == 202 and self.server.mobile_config.push_enabled:
            self.server.mobile_push.track_model(machine or '', result.get('ticket'))
        self._send(status, result)

    def do_POST(self):
        if self.path in ('/view/worktrees/title','/view/worktrees/translate'):
            translating = self.path.endswith('/translate')
            self.close_connection=True
            config=self.server.mobile_config
            if (not config.history_enabled or not self._admitted(write=True)
                    or self.requestline.split()[1]!=self.path
                    or (not translating and not self.server.mobile_can_send())):
                self._send(403,{});return
            try:
                body=self._request_json(65536 if translating else 4096,5)
                json.dumps(body,ensure_ascii=False,allow_nan=False).encode()
            except (ValueError,RecursionError,OSError):
                self._send(400,{});return
            if (translating and not self.server.mobile_can_send()
                    and isinstance(body,dict) and body.get('op')=='select'):
                self._send(403,{});return
            try:
                status,data=Upstream(config.upstream_port)._read(self.path.replace('/view/', '/api/'),'application/json',
                    MAX_UPSTREAM_BYTES,timeout=55 if translating else 6,payload=body,statuses=(200,400,403,404,409,503),include_status=True)
            except (ValueError,OSError):
                self._send(503,{});return
            self._send(status,data);return
        if self.path == '/view/model-control':
            if not self._admitted(write=True):
                self.close_connection = True
                self._send(403, {'error': 'request_denied'})
                return
            self._models()
            return
        if self.path in {'/voice/pdf/split','/voice/pdf/say','/voice/pdf/voices'}:
            self._speech();return
        if self.path.startswith(PEER_RELAY_PREFIX):
            self._peer_relay_post();return
        if self.path=='/view/conversation/document' and self.server.mobile_config.history_enabled:
            self._document_post();return
        if self.path in {'/view/conversation/ink','/view/conversation/pasted-image'} and self.server.mobile_config.history_enabled:
            self.close_connection=True
            if not self._admitted(write=True) or not self.server.mobile_can_send():
                self._send(403, {'ok':False,'error':'forbidden'})
                return
            try:
                image=self.path.endswith('/pasted-image')
                payload=self._request_json(14000000 if image else 550000, 5)
                name=payload['name']
                if not isinstance(name,str) or not NAME.fullmatch(name):
                    raise ValueError
                if not self.server.ensure_known_name(name):
                    self._send(403, {'ok':False,'error':'forbidden'})
                    return
                if image or 'room' in payload or 'pastes' in payload or (
                        isinstance(payload.get('target'),dict) and 'pasted' in payload['target']):
                    if not self.server.active_paste_agent(name):
                        self._send(403, {'ok':False,'error':'forbidden'})
                        return
                    status,result=self.server.mobile_history.pasted(payload,image)
                    if not self.server.mobile_can_send() or not self.server.active_paste_agent(name):
                        status,result=403,{'ok':False,'error':'forbidden'}
                    self._send(status,result,utf8=True)
                    return
                result=self.server.mobile_history.ink(name,payload)
            except (ValueError, TypeError, LookupError, OSError, mobile_history.HistoryUnavailable):
                self._send(400, {'ok':False,'error':'invalid_request'})
                return
            self._send(200,result)
            return
        if self.path=='/view/conversation/image-region' and self.server.mobile_config.history_enabled:
            self._image_region_post();return
        if self.path in ('/view/conversation/path','/view/conversation/path?click=1') and self.server.mobile_config.history_enabled:
            self._path_post();return
        if self.path in {'/view/conversation/find','/view/find'} and self.server.mobile_config.history_enabled:
            self._find_post();return
        if self.path in {'/view/stickers/reply','/view/stickers/dismiss'}:
            self.close_connection=True
            if not self._admitted(write=True) or not self.server.mobile_can_send():
                self._send(403, {'error':'request_denied'})
                return
            action=self.path.rsplit('/',1)[1]
            try:
                value=self._request_json(mobile_stickers.MAX_BYTES, 5)
                mobile_stickers.validate(action, value)
            except (OSError, ValueError):
                self._send(400, {'error':'invalid_request'})
                return
            self._stickers(action, **value)
            return
        if self.path=='/view/spawn':
            self._spawn_post();return
        if self.path in {'/view/push/key','/view/push/status','/view/push/save','/view/push/remove'}:
            self._push_post();return
        operation=self.path.removeprefix('/view/terminal/')
        if (not self.server.mobile_can_send() or not self.path.startswith('/view/terminal/')
                or operation not in mobile_input.OPERATIONS
                or operation=='session' and not self.server.mobile_session_controls):
            self._no_method();return
        self.close_connection=True
        if not self._admitted(write=True):
            self._send(403,{'error':'input_request_denied'});return
        try:
            steer=self.headers.get_all(mobile_input.STEER_HEADER,[])
            if steer and not (steer==['1'] and operation in mobile_input.STEER_OPERATIONS
                              or steer==['2'] and operation in ('prepare','commit','queue')):
                raise ValueError('input_header_invalid')
            instance_identity=self.headers.get_all(mobile_input.INSTANCE_IDENTITY_HEADER,[])
            if instance_identity and (instance_identity!=['1'] or operation not in mobile_input.INSTANCE_IDENTITY_OPERATIONS):
                raise ValueError('input_header_invalid')
            timeout=None if operation in mobile_input.ATTACHMENT_JSON_LIMITS else 5
            payload=self._request_json(mobile_input.ATTACHMENT_JSON_LIMITS.get(operation,mobile_input.MAX_JSON_BYTES),timeout)
            sends = isinstance(payload, dict) and (operation == 'commit' or operation == 'queue' and payload.get('action') == 'queue')
            ink = payload.pop('inkTicket', None) if sends else None
            if ink is not None and (not isinstance(ink,str) or not re.fullmatch('[0-9a-f]{48}',ink)):raise ValueError
            if not mobile_input.request_fields(operation,payload,steer=2 if steer==['2'] else bool(steer),instance_identity=bool(instance_identity)):raise ValueError('input_json_invalid')
        except (ValueError,OSError):
            self._send(400,{'error':'input_request_invalid'});return
        started=time.monotonic()
        try:
            options={}
            if steer:options['steer']=2 if steer==['2'] else True
            if instance_identity:options['instance_identity']=True
            # Stamp on the destination relay, before dispatch. History can
            # already contain the prompt when the adapter returns.
            if sends:
                received_ms=time.time_ns()//1_000_000
                if ink:options['ink_ticket']=ink
            result=self.server.mobile_input.call(operation,payload,**options)
            if sends and result.get('state')=='accepted':
                result=dict(result,commit_received_ms=received_ms)
            self._send(200,result,utf8=operation in {'preview','session'})
        except Exception as error:
            # A lost response cannot establish whether a commit reached tmux.
            # The UI retains only the operation ID, offers status, and never
            # repeats the send automatically.
            if isinstance(error,mobile_input.InputUnavailable) and mobile_input.key_error(operation,str(error)):
                self._send(403,{'error':str(error),'state':'refused'});return
            reason=str(error) if isinstance(error,mobile_input.InputUnavailable) and mobile_input.attachment_error(operation,str(error)) else 'input_unavailable'
            if operation in ('preview','image','file'):
                code=(error.code or str(error)) if isinstance(error,mobile_input.InputUnavailable) else 'relay_error'
                if code not in ('input_choice_unavailable','input_epoch_changed','input_response_invalid','input_capacity',
                                'input_request_denied','input_target_changed','preview_busy','image_folder_full','file_folder_full','relay_error'):
                    code='upstream_denied' if getattr(error,'status',None)==403 else 'input_unavailable'
                key,now=(operation,code),time.monotonic()
                with self.server._input_log_lock:
                    if now>=self.server._input_log_after.get(key,0):
                        self.server._input_log_after[key]=now+60
                        log_cockpit_read(operation,started,code)
            self._send(503,{'error':reason,'state':'unknown' if operation in {'commit','queue'} else 'unavailable'})

    def _document_media_get(self, parts):
        doc_nav = self._is_document_navigation()
        cross_site = self._is_cross_site_document_navigation()
        query = parse_qs(parts.query, keep_blank_values=True)
        ranges = self.headers.get_all('Range', [])
        if (set(query) != {'name', 'ref'} or any(len(values) != 1 for values in query.values())
                or not NAME.fullmatch(query['name'][0]) or not mobile_history.TOKEN.fullmatch(query['ref'][0])
                or len(ranges) > 1 or ranges and not mobile_history.DOCUMENT_RANGE.fullmatch(ranges[0])):
            if doc_nav:
                self._send_document_notice(400, DOCUMENT_FAILED_TEXT)
            else:
                self._send(400, {'ok': False, 'error': 'invalid_document'})
            return
        name, reference = query['name'][0], query['ref'][0]
        if not self.server.known_conversation(name):
            if doc_nav:
                self._send_document_notice(404, DOCUMENT_FAILED_TEXT)
            else:
                self._send(404, {'ok': False, 'error': 'agent_unavailable'})
            return
        started = False
        try:
            options = {'peer': True} if self.headers.get('X-Orrery-Peer-Range') == '1' else {}
            with self.server.mobile_history.document_stream(
                    name, reference, self.command, ranges[0] if ranges else None, **options) as (source, mime, length):
                if cross_site and mime != 'application/pdf':
                    self._send_document_notice(403, DOCUMENT_DENIED_TEXT)
                    return
                headers = [('Accept-Ranges', 'bytes')]
                if mime == 'application/pdf' and source.status in (200, 206):
                    raw_label = self.server.mobile_history.document_media_label(name, reference)
                    if raw_label:
                        leaf = raw_label.replace('\\', '/').rsplit('/', 1)[-1]
                        clean = re.sub(r'[\x00-\x1f\x7f"\\;]+', '_', leaf).strip()[:120] or 'document.pdf'
                        if not clean.lower().endswith('.pdf'):
                            clean += '.pdf'
                        ascii_name = ''.join(ch if 0x20 <= ord(ch) <= 0x7e else '_' for ch in clean)
                        from urllib.parse import quote
                        headers.append(('Content-Disposition', f'inline; filename="{ascii_name}"; filename*=UTF-8\'\'{quote(clean, safe="")}'))
                if source.status in (206, 416):
                    headers.append(('Content-Range', source.getheader('Content-Range')))
                self._send_headers(source.status, length, mime, page='media', extra=headers)
                started = True
                if self.command != 'HEAD':
                    remaining = length
                    while remaining:
                        chunk = source.read(min(remaining, 256 * 1024))
                        if not chunk:
                            self.close_connection = True
                            break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
        except LookupError:
            if doc_nav:
                self._send_document_notice(410, DOCUMENT_EXPIRED_TEXT)
            else:
                self._send(410, {'ok': False, 'error': 'preview_expired'})
        except (OSError, mobile_history.HistoryUnavailable) as exc:
            if started:
                self.close_connection = True
            else:
                error = exc.code if isinstance(exc, mobile_history.HistoryUnavailable) else 'preview_unavailable'
                # HEAD has no error body. A temporarily unreachable computer is not a new edition.
                status = 503 if self.command == 'HEAD' and error == 'preview_unavailable' else 400
                if doc_nav:
                    self._send_document_notice(status, DOCUMENT_FAILED_TEXT)
                else:
                    self._send(status, {'ok': False, 'error': error})

    def _path_post(self):
        self.close_connection = True
        if not self._admitted(write=True):
            self._send(403, {'ok': False, 'error': 'request_denied'})
            return
        texts = value = event = None
        try:
            payload = self._request_json(64 * 1024, 5)
            name = payload.pop('name')
            if self.path.endswith('?click=1'):
                event = payload.pop('event')
                if not isinstance(event, str) or 'path' not in payload:
                    raise ValueError('invalid_path')
            if not isinstance(name, str) or not NAME.fullmatch(name) or len(payload) != 1:
                raise ValueError('invalid_path')
            if 'texts' in payload:
                texts = payload['texts']
            elif 'path' in payload:
                value = payload['path']
            else:
                raise ValueError('invalid_path')
        except (ValueError, TypeError, KeyError, AttributeError, OSError):
            self._send(400, {'ok': False, 'error': 'invalid_path'})
            return
        if not self.server.known_conversation(name):
            self._send(404, {'ok': False, 'error': 'agent_unavailable'})
            return
        try:
            client = self.server.mobile_history
            if event is not None:
                result = client.path(name, value, event=event)
            else:
                result = client.probe_paths(name, texts) if texts is not None else client.path(name, value)
            self._send(200, mobile_history.encode(result))
        except LookupError:
            self._send(410, {'ok': False, 'error': 'preview_expired'})
        except mobile_history.HistoryUnavailable as exc:
            self._send(400, {'ok': False, 'error': exc.code})
        except Exception:
            self._send(503, {'ok': False, 'error': 'preview_unavailable'})

    def _find_post(self):
        self.close_connection = True
        if not self._admitted(write=True):
            self._send(403, {'ok': False, 'error': 'request_denied'})
            return
        try:
            payload = self._request_json(mobile_input.MAX_JSON_BYTES, 5)
            everywhere = self.path == '/view/find'
            needed, extra = ({'words'}, 'next') if everywhere else ({'name', 'words'}, 'page')
            if (not isinstance(payload, dict) or not needed <= set(payload) <= needed | {extra}
                    or not isinstance(payload.get('name', ''), str)):
                raise ValueError('invalid_query')
        except (ValueError, TypeError, OSError):
            self._send(400, {'ok': False, 'error': 'invalid_query'})
            return
        if not everywhere and not self.server.known_conversation(payload['name']):
            self._send(404, {'ok': False, 'error': 'agent_unavailable'})
            return
        try:
            find = self.server.mobile_history.find_all if everywhere else self.server.mobile_history.find
            self._send(200, mobile_history.encode(find(**payload)))
        except LookupError:
            self._send(410, {'ok': False, 'error': 'page_expired'})
        except mobile_history.HistoryUnavailable as exc:
            self._send(400, {'ok': False, 'error': exc.code})

    def _document_post(self):
        self.close_connection = True
        if not self._admitted(write=True):
            self._send(403, {'ok': False, 'error': 'request_denied'})
            return
        try:
            payload = self._request_json(mobile_input.MAX_JSON_BYTES, 5)
            name, reference = payload.pop('name'), payload.pop('document')
            if not isinstance(name, str) or not NAME.fullmatch(name) or not isinstance(reference, str) or not mobile_history.TOKEN.fullmatch(reference):
                raise ValueError('invalid_document')
            if set(payload) == {'links'}:
                links = payload['links']
                if not isinstance(links, list) or not 1 <= len(links) <= 128:
                    raise ValueError('invalid_document')
                for link in links:
                    target = link['target'] if isinstance(link, dict) and set(link) == {'target'} else link
                    if not isinstance(target, str) or not 0 < len(target) <= 2000:
                        raise ValueError('invalid_document')
            elif set(payload) in ({'target'}, {'target', 'wiki'}, {'target', 'wiki', 'media'}):
                if not isinstance(payload['target'], str) or not 0 < len(payload['target']) <= 2000:
                    raise ValueError('invalid_document')
                if 'media' in payload:
                    if type(payload['wiki']) is not bool or payload['media'] not in ('image', 'pdf', 'video'):
                        raise ValueError('invalid_document')
                elif 'wiki' in payload and payload['wiki'] is not False:
                    raise ValueError('invalid_document')
            else:
                raise ValueError('invalid_document')
        except (ValueError, TypeError, KeyError, AttributeError, OSError):
            self._send(400, {'ok': False, 'error': 'invalid_document'})
            return
        if not self.server.known_conversation(name):
            self._send(404, {'ok': False, 'error': 'agent_unavailable'})
            return
        try:
            self._send(200, mobile_history.encode(self.server.mobile_history.document(name, reference, payload)))
        except LookupError:
            self._send(410, {'ok': False, 'error': 'preview_expired'})
        except mobile_history.HistoryUnavailable as exc:
            self._send(400, {'ok': False, 'error': exc.code})

    def _image_region_post(self):
        self.close_connection = True
        if not self._admitted(write=True):
            self._send(403, {'ok': False, 'error': 'request_denied'})
            return
        try:
            payload = self._request_json(mobile_input.MAX_JSON_BYTES, 5)
            name = payload.pop('name')
            image_version = payload.get('image_version')
            if (not isinstance(name, str) or not NAME.fullmatch(name)
                    or not isinstance(image_version, str)
                    or not re.fullmatch(r'[0-9a-f]{64}\Z', image_version)):
                raise ValueError('invalid_reference')
            box = payload.get('box')
            if box is not None:
                if (not isinstance(box, list) or len(box) != 4
                        or any(type(v) is not int or v < 0 or v > 10000 for v in box)
                        or box[2] <= box[0] or box[3] <= box[1]):
                    raise ValueError('invalid_reference')
            keys = set(payload) - {'image_version', 'box'}
            if keys == {'ref'}:
                if not isinstance(payload['ref'], str) or not mobile_history.TOKEN.fullmatch(payload['ref']):
                    raise ValueError('invalid_reference')
            elif keys == {'path'}:
                if not mobile_history._image_path(payload['path']):
                    raise ValueError('invalid_reference')
            elif keys == {'document', 'target', 'wiki'}:
                if (not isinstance(payload['document'], str) or not mobile_history.TOKEN.fullmatch(payload['document'])
                        or not isinstance(payload['target'], str) or not 0 < len(payload['target']) <= 2000
                        or type(payload['wiki']) is not bool):
                    raise ValueError('invalid_reference')
            else:
                raise ValueError('invalid_reference')
        except (ValueError, TypeError, KeyError, AttributeError, OSError):
            self._send(400, {'ok': False, 'error': 'invalid_reference'})
            return
        if not self.server.ensure_known_name(name):
            self._send(404, {'ok': False, 'error': 'agent_unavailable'})
            return
        try:
            self._send(200, mobile_history.encode(self.server.mobile_history.image_region(name, payload)))
        except mobile_history.ReferenceExpired as exc:
            self._send(exc.status, {'ok': False, 'error': 'reference_expired', 'code': 'reference_expired'})
        except mobile_history.HistoryUnavailable as exc:
            code = exc.code
            status = (503 if code in {'history_slow', 'history_unavailable'}
                      else 502 if code in {'preview_unavailable', 'dashboard_unavailable'}
                      else 400)
            self._send(status, {'ok': False, 'error': code})

    @contextmanager
    def _body_timeout(self, timeout):
        if timeout is None:
            # Attachment reads may take minutes. BufferedReader issues a new
            # socket read as bytes arrive, so only a gap expires this timeout.
            previous = self.connection.gettimeout()
            self.connection.settimeout(ATTACHMENT_IDLE_TIMEOUT)
            try:
                yield
            finally:
                self.connection.settimeout(previous)
            return
        def expire():
            try:self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:pass
        timer=threading.Timer(timeout,expire);timer.daemon=True;timer.start()
        try:
            yield
        finally:
            timer.cancel()

    def _request_json(self, limit, timeout, *, spawn=False):
        with self._body_timeout(timeout):
            size=int(self.headers['Content-Length']);data=self.rfile.read(size)
            if len(data)!=size:raise ValueError('input_json_invalid')
            value = mobile_input.decode_json(data,max_bytes=limit)
            if not spawn:
                return value
            if set(value) != {'ticket', 'parent', 'parent_id', 'launch'}:
                if size > mobile_input.MAX_JSON_BYTES:
                    raise ValueError('invalid_launch')
                return value, None, None
            # Only local Peer Mail holds a matching, short-lived handoff.
            # Hash the exact bytes, including the unpredictable ticket.
            path = Path.home() / ('.orrery-spawn-' + hashlib.sha256(data).hexdigest())
            path.unlink()  # Only one request can consume this exact ticket.
            parent = value['parent']
            if not isinstance(value['launch'], dict) or not isinstance(parent, str) or not parent:
                raise ValueError('invalid_launch')
            return value['launch'], parent, value['parent_id']

    @staticmethod
    def _spawn_folder_query(parts):
        invalid = mobile_spawn.SpawnError('invalid_folder_query', 400)
        raw = parts.query
        if len(raw) > 3200 or not raw.isascii() or re.search(r'%(?![a-fA-F0-9]{2})', raw):
            raise invalid
        try:
            fields = parse_qs(raw, keep_blank_values=True, strict_parsing=True, errors='strict', max_num_fields=3)
        except ValueError:
            raise invalid from None
        searching = parts.path == '/view/spawn/dir-search'
        trees = not searching and fields.get('worktrees') == ['1']
        if trees:
            if 'directory' not in fields:
                raise invalid
            del fields['worktrees']
        expected = {'catalog', 'directory', 'q'} if searching else {'catalog', 'directory'}
        if (set(fields) - expected or 'catalog' not in fields or searching and set(fields) != expected
                or any(len(values) != 1 for values in fields.values())):
            raise invalid
        token = fields['catalog'][0]
        index = fields.get('directory', [None])[0]
        query = fields.get('q', [None])[0]
        if (not mobile_spawn.RECEIPT.fullmatch(token)
                or index is not None and re.fullmatch(r'0|[1-9][0-9]{0,8}', index) is None
                or query is not None and (not 0 < len(query) <= 255 or not query.strip()
                    or query.strip() in {'.', '..'} or re.search(r'[/\\\x00-\x1f\x7f]', query))):
            raise invalid
        return token, int(index) if index is not None else None, query, trees

    def _spawn_get(self, parts):
        try:
            capability=self.server.mobile_spawn.capability()
            if parts.path=='/view/spawn':
                if parts.query:raise mobile_spawn.SpawnError('invalid_launch',400)
                if self.command=='HEAD':self._send(200,b'');return
                result=self.server.mobile_spawn.catalog(capability['epoch'],configurable=capability['api']==31)
            elif parts.path in SPAWN_FOLDER_ROUTES:
                token, index, query, trees = self._spawn_folder_query(parts)
                result = self.server.mobile_spawn.folders(capability['epoch'], token, index, query=query, trees=trees,
                                                          validate_only=self.command == 'HEAD')
            else:
                query=parse_qs(parts.query,keep_blank_values=True)
                if set(query)!={'receipt'} or len(query['receipt'])!=1:
                    raise mobile_spawn.SpawnError('invalid_launch',400)
                result=self.server.mobile_spawn.status(capability['epoch'],query['receipt'][0])
            self._send(200,result,utf8=True)
        except mobile_spawn.SpawnError as error:
            self._send(error.status,{'error':str(error)})
        except (OSError,ValueError):
            self._send(503,{'error':'folders_unavailable' if parts.path in SPAWN_FOLDER_ROUTES else 'launch_unavailable'})

    def _spawn_post(self):
        if not self.server.mobile_can_send():
            self.server.mobile_spawn.revoke()
            self._no_method();return
        self.close_connection=True
        if not self._admitted(write=True):
            self._send(403,{'error':'request_denied'});return
        try:payload,parent,parent_id=self._request_json(MAX_CHILD_HANDOFF_BYTES,5,spawn=True)
        except (OSError,ValueError):
            self._send(400,{'error':'invalid_launch'});return
        try:
            capability=self.server.mobile_spawn.capability()
            self._send(200,self.server.mobile_spawn.launch(capability['epoch'],payload,parent=parent,parent_id=parent_id))
        except mobile_spawn.SpawnError as error:
            # A refused choice names this machine's reason; the code stays for older clients.
            self._send(error.status,{'error':str(error),**({'reason':error.reason} if error.reason else {})})

    def _push_post(self):
        self.close_connection=True
        if not self._admitted(write=True):
            self._send(403,{'error':'request_denied'});return
        try:
            value=self._request_json(mobile_push.MAX_JSON,5)
        except (OSError,ValueError,TypeError):
            self._send(400,{'error':'request_invalid'});return
        self.connection.settimeout(PUSH_AGENTS_TIMEOUT+5)
        try:
            result=self.server.mobile_push.call(self.path.rsplit('/',1)[-1],value)
        except mobile_push.PushError as exc:
            self._send(exc.status,{'error':str(exc)});return
        except OSError:
            self._send(503,{'error':'push_unavailable'});return
        except (ValueError,TypeError):
            self._send(400,{'error':'request_invalid'});return
        self._send(200,result)

    def _peer_relay_headers(self, method, relay_path):
        req_headers = {}
        for hdr in ('X-Orrery-Steer', mobile_input.STEER_HEADER):
            vals = self.headers.get_all(hdr, [])
            if len(vals) > 1:
                self._send(400, {'ok': False, 'error': 'invalid_request'})
                return None
            if vals:
                clean = _sanitize_peer_relay_header(vals[0])
                if clean is None or (hdr == mobile_input.STEER_HEADER and clean not in ('1','2')):
                    self._send(400, {'ok': False, 'error': 'invalid_request'})
                    return None
                req_headers[hdr] = clean
        id_vals = self.headers.get_all(mobile_input.INSTANCE_IDENTITY_HEADER, [])
        if id_vals:
            allowed_op = (
                (method == 'GET' and relay_path == '/view/terminal')
                or (method == 'POST' and relay_path.startswith('/view/terminal/')
                    and relay_path.removeprefix('/view/terminal/') in mobile_input.INSTANCE_IDENTITY_OPERATIONS)
            )
            if id_vals != ['1'] or not allowed_op:
                self._send(400, {'ok': False, 'error': 'invalid_request'})
                return None
            req_headers[mobile_input.INSTANCE_IDENTITY_HEADER] = '1'
        if method in {'GET', 'HEAD'} and relay_path == '/view/conversation/document-media':
            ranges = self.headers.get_all('Range', [])
            if len(ranges) > 1 or (ranges and not mobile_history.DOCUMENT_RANGE.fullmatch(ranges[0])):
                self._send(400, {'ok': False, 'error': 'invalid_document'})
                return None
            if ranges:
                req_headers['Range'] = ranges[0]
                if 'If-Range' in self.headers:
                    req_headers['If-Range'] = self.headers['If-Range']
        return req_headers

    def _peer_relay_forward(self, method, machine, relay_path, target, body_bytes=None):
        req_headers = self._peer_relay_headers(method, relay_path)
        if req_headers is None:
            return
        timeout = PEER_RELAY_SPAWN_TIMEOUT if relay_path in SPAWN_ROUTES else None
        if relay_path == '/view/terminal/session' and body_bytes:
            try:
                if mobile_input.decode_json(body_bytes).get('action') == 'reconfigure':
                    self._send(403, {'ok':False, 'error':'Local sessions only'})
                    return
            except mobile_input.InputUnavailable:
                self._send(400, {'error':'input_request_invalid'})
                return
        if relay_path == '/view/terminal/session' and _session_execution(body_bytes):
            timeout = 239.0
        try:
            status, ctype, raw_resp, extra_headers, head_len = self.server.mobile_upstream.peer_relay(
                method, machine, target, req_headers=req_headers, body=body_bytes,
                timeout=timeout,
            )
        except (OSError, ValueError, TypeError, TimeoutError):
            if relay_path == '/view/conversation/document-media' and self._is_document_navigation():
                self._send_document_notice(503, DOCUMENT_FAILED_TEXT)
            else:
                self._send(503, {'ok': False, 'error': 'peer_relay_unavailable'})
            return
        if method == 'POST' and status == 200 and relay_path in {'/view/terminal/keys', '/view/terminal/commit'}:
            self.server.mobile_push.peer_answered = self.server.mobile_push.clock()
        if relay_path == '/view/stickers' and status == 200:
            try:
                page = self._project_stickers(mobile_input.decode_json(raw_resp,max_bytes=512*1024))
                raw_resp = json.dumps(page, separators=(',', ':')).encode()
                ctype = 'application/json'
            except (ValueError, TypeError, AttributeError, KeyError):
                self._send(503, {'error':'invalid_peer_stickers'})
                return
        if relay_path == '/view/conversation/document-media':
            mime = (ctype or '').split(';', 1)[0].strip().lower()
            if self._is_cross_site_document_navigation() and status in (200, 206) and mime != 'application/pdf':
                self._send_document_notice(403, DOCUMENT_DENIED_TEXT)
                return
            if self._is_document_navigation() and status in (400, 403, 404, 410, 503) and mime != 'text/html':
                message = (DOCUMENT_EXPIRED_TEXT if status == 410
                           else DOCUMENT_DENIED_TEXT if status == 403
                           else DOCUMENT_FAILED_TEXT)
                self._send_document_notice(status, message)
                return
        page = 'pane' if relay_path == '/reader-pane' else ('media' if relay_path == '/view/conversation/document-media' else None)
        length = int(head_len) if (method == 'HEAD' and head_len is not None) else len(raw_resp)
        if relay_path == '/view/conversation/document-media':
            try:
                self._send_headers(status, length, ctype, page=page, extra=extra_headers)
                if method != 'HEAD' and raw_resp:
                    self.wfile.write(raw_resp)
            except OSError:
                self.close_connection = True
            return
        self._send_headers(status, length, ctype, page=page, extra=extra_headers)
        if method != 'HEAD' and raw_resp:
            self.wfile.write(raw_resp)

    def _peer_relay_get(self):
        parsed = _parse_peer_relay_request(self.command, self.path)
        if parsed is None:
            self._send(404, {'ok': False, 'error': 'not_found'})
            return
        machine, relay_path, target = parsed
        cfg = self.server.mobile_config
        if relay_path == '/api/model-inventory':
            self._models(machine)
            return
        if relay_path == '/view/history':
            if not cfg.history_enabled:
                if self.command == 'HEAD':
                    self._send(200, b'')
                    return
                body = {'enabled': False, 'page_events': mobile_history.PAGE_EVENTS,
                        'reason': 'disabled' if cfg.phone_policy_reviewed else 'policy_not_reviewed'}
                self._send(200, body)
                return
        elif relay_path in PEER_RELAY_HISTORY_GET_PATHS:
            if not cfg.history_enabled:
                self._send(404, {'ok': False, 'error': 'not_found'})
                return
            if relay_path in {'/view/conversation/diff', '/view/conversation/detail'} and not cfg.input_enabled:
                kind = relay_path.rsplit('/', 1)[1]
                self._send(403, {'ok': False, 'error': kind + '_unavailable'})
                return
        elif relay_path == '/view/terminal' and not self.server.mobile_can_send():
            if self.command == 'HEAD':
                self._send(200, b'')
                return
            self._send(200, {'contract': mobile_input.CONTRACT, 'enabled': False})
            return
        self._peer_relay_forward(self.command, machine, relay_path, target)

    def _peer_relay_post(self):
        self.close_connection = True
        if not self._admitted(write=True):
            self._send(403, {'ok': False, 'error': 'request_denied'})
            return
        parsed = _parse_peer_relay_request('POST', self.path)
        if parsed is None:
            self._send(404, {'ok': False, 'error': 'not_found'})
            return
        machine, relay_path, target = parsed
        if relay_path == '/api/model-control':
            self._models(machine)
            return
        if relay_path in {'/view/conversation/document', '/view/conversation/image-region', '/view/conversation/path', '/view/conversation/find', '/view/find'}:
            if not self.server.mobile_config.history_enabled:
                self._no_method()
                return
        elif relay_path.startswith('/view/terminal/'):
            if not self.server.mobile_can_send():
                self._no_method()
                return
        elif relay_path in {'/view/spawn','/view/stickers/reply','/view/stickers/dismiss'}:
            if not self.server.mobile_can_send():
                self._no_method()
                return
        else:
            self._send(404, {'ok': False, 'error': 'not_found'})
            return
        try:
            size = int(self.headers['Content-Length'])
        except (KeyError, ValueError, TypeError):
            self._send(400, {'ok': False, 'error': 'invalid_content_length'})
            return
        if size > PEER_RELAY_MAX_POST_BYTES:
            self._send(413, {'ok': False, 'error': 'payload_too_large'})
            return
        attachment = relay_path in {'/view/terminal/file', '/view/terminal/image'}
        try:
            with self._body_timeout(None if attachment else 5):
                body_bytes = self.rfile.read(size)
            if len(body_bytes) != size:
                self._send(400, {'ok': False, 'error': 'truncated_request_body'})
                return
        except OSError:
            self._send(400, {'ok': False, 'error': 'invalid_request'})
            return
        self._peer_relay_forward('POST', machine, relay_path, target, body_bytes=body_bytes)

    def _no_method(self):
        self.close_connection=True
        self._send(405,{'ok':False,'error':'method_not_allowed'})

    do_PUT=do_PATCH=do_DELETE=do_OPTIONS=do_TRACE=do_CONNECT=_no_method


class ReaderServer(ThreadingHTTPServer):
    # Tailscale Serve opens one backend connection per parallel desktop asset request.
    request_queue_size = 128

    def __init__(self, server_address, handler_class, bind_and_activate=True):
        super().__init__(server_address, handler_class, bind_and_activate)
        self._peer_names_lock = threading.Lock()
        self._input_log_lock = threading.Lock()
        self._input_log_after = {}
        self._peer_names = set()
        self._warm_lock = threading.Lock()
        self._warmed_at = {}
        self._peer_warmed_at = 0.0
        self._gzip_lock = threading.Lock()
        self._gzip_cache = {}
        self._static_lock = threading.Lock()
        self._static_cache = {}
        self.mobile_ui_version = ''

    def handle_error(self, request, client_address):
        # Log client-side write disconnects in one line; keep full tracebacks elsewhere.
        _, exc, tb = sys.exc_info()
        if tb is not None and isinstance(exc, (BrokenPipeError, ConnectionResetError, ConnectionAbortedError)):
            while tb.tb_next is not None:
                tb = tb.tb_next
            code = tb.tb_frame.f_code
            if code.co_name == "write" and os.path.basename(code.co_filename) == "socketserver.py":
                print(f"[{type(self).__name__}] client disconnected: {type(exc).__name__}", file=sys.stderr, flush=True)
                return
        super().handle_error(request, client_address)

    def static_asset_entry(self, path):
        """Return (bytes, mime, sha256_hex) for a static asset, invalidated on stat change."""
        if path == '/network.css':
            file = self.mobile_root / 'index.html'
            mime = 'text/css; charset=utf-8'
        else:
            file, mime = self.mobile_assets[path]
        if file.is_symlink():
            raise OSError('asset_symlink')
        st = file.stat()
        key = (st.st_ino, st.st_mtime_ns, st.st_size)
        with self._static_lock:
            cached = self._static_cache.get(path)
            if cached is not None and cached[0] == key:
                return cached[1]
        if path == '/network.css':
            text = file.read_text()
            style = re.search(r'<style id="agentstack-dashboard-styles">(.*?)</style>', text, re.S)
            if style is None:
                raise ValueError('style_missing')
            data = style[1].encode()
        else:
            data = file.read_bytes()
        entry = (data, mime, hashlib.sha256(data).hexdigest())
        with self._static_lock:
            self._static_cache[path] = (key, entry)
        return entry

    def static_asset_version(self, path):
        if path != '/network.css' and path not in self.mobile_assets:
            return None
        try:
            return self.static_asset_entry(path)[2][:12]
        except (OSError, ValueError, KeyError):
            return None

    def load_mobile_assets(self, root):
        # Publish one version per relay, never a digest sampled mid-install.
        self.mobile_root = Path(root)
        self.mobile_assets = static_assets(self.mobile_root)
        self.mobile_ui_version = self._bundle_digest()

    def _bundle_digest(self):
        paths = sorted(p for p in self.mobile_assets if p == '/' or (not p.startswith('/portraits/') and p.endswith(('.js', '.mjs', '.css'))))
        if '/network.css' not in paths:
            paths.append('/network.css')
            paths.sort()
        h = hashlib.sha256()
        for path in paths:
            ver = self.static_asset_version(path)
            if not ver:
                return ''
            h.update(f'{path}\0{ver}\n'.encode('utf-8'))
        return h.hexdigest()[:12]

    def get_gzip_cached(self, key, etag, data):
        stamp = etag if etag is not None else hashlib.sha256(data).hexdigest()[:32]
        with self._gzip_lock:
            entry = self._gzip_cache.get(key)
            if entry is not None and entry[0] == stamp:
                return entry[1]
        compressed = gzip.compress(data, compresslevel=6)
        with self._gzip_lock:
            if len(self._gzip_cache) >= 128 and key not in self._gzip_cache:
                self._gzip_cache.pop(next(iter(self._gzip_cache)), None)
            self._gzip_cache[key] = (stamp, compressed)
        return compressed

    def _maybe_warm_snapshot(self, window='day'):
        """Fill an empty or stale window before rejecting a known live name.

        A peer relay whose browser has not polled /view/snapshot yet publishes
        no roster, so every Reader route answered 404 for real agents. Warm
        once, serialized, and let the store's own single-flight join callers.
        """
        if not isinstance(getattr(self, 'mobile_store', None), SnapshotStore):
            return
        with self._warm_lock:
            now = time.monotonic()
            has_record = self.mobile_store.published_record(window) is not None
            last = self._warmed_at.get(window, 0.0)
            if has_record and now - last < 5.0:
                return
            if not has_record and now - last < 1.0:
                return
            self._warmed_at[window] = now
            try:
                self.mobile_store.snapshot(window, wait=True)
            except Exception:
                pass

    def _maybe_warm_peer_names(self):
        upstream = getattr(self, 'mobile_upstream', None)
        if upstream is None:
            return False
        with self._warm_lock:
            now = time.monotonic()
            if now - self._peer_warmed_at < 5.0:
                return False
            self._peer_warmed_at = now
            try:
                self.record_peer_names(upstream.peer_snapshot())
                return True
            except Exception:
                return False

    def ensure_known_name(self, name):
        known_name = getattr(self.mobile_store, 'known_name', None)
        if callable(known_name) and known_name(name):
            return True
        if isinstance(self.mobile_store, SnapshotStore):
            self._maybe_warm_snapshot('day')
            return self.mobile_store.known_name(name)
        return False

    def active_paste_agent(self, name):
        # Historical names and peer snapshots never grant access to a draft.
        published = getattr(self.mobile_store, 'published_record', None)
        record = published('day') if published else None
        if not record:
            return False
        rows = [a for a in record[0]['agents'] if a.get('name') == name]
        return (len(rows) == 1 and rows[0].get('running') is True
                and not rows[0].get('retired') and not rows[0].get('isRemote'))

    def known_conversation(self, name):
        """An agent of the roster, or a recorded conversation that a search of all agents named."""
        return isinstance(name, str) and bool(mobile_history.RECORD.fullmatch(name)) or self.ensure_known_name(name)

    def ensure_known_portrait(self, window, name):
        if self.mobile_store.known_agent(window, name) or self.known_peer_agent(name):
            return True
        if isinstance(self.mobile_store, SnapshotStore):
            self._maybe_warm_snapshot(window)
            if self.mobile_store.known_agent(window, name) or self.known_peer_agent(name):
                return True
            if self._maybe_warm_peer_names():
                return self.mobile_store.known_agent(window, name) or self.known_peer_agent(name)
        return False

    def record_peer_names(self, payload):
        agents = payload.get('agents')
        if not isinstance(agents, list):
            raise ValueError('invalid_peer_snapshot')
        names = set()
        for agent in agents:
            if not isinstance(agent, dict) or agent.get('isLocal') is not False or agent.get('shareable') is False:
                continue
            name = agent.get('name')
            if isinstance(name, str) and NAME.fullmatch(name):
                names.add(name)
                if len(names) == 200:
                    break
        with self._peer_names_lock:
            self._peer_names = names

    def known_peer_agent(self, name):
        with self._peer_names_lock:
            return name in self._peer_names

    def server_close(self):
        if hasattr(self,'mobile_push'):self.mobile_push.close()
        if hasattr(self,'mobile_mail'):self.mobile_mail.close()
        bridge = getattr(getattr(self,'mobile_upstream',None),'sticker_bridge',None)
        if bridge:
            bridge.close()
        super().server_close()


def make_server(config:Config, *, store=None, mail_store=None, input_client=None, history_client=None, demo_client=None, push_service=None, root=HERE, test_port=None, can_send=None, session_controls=True, settings_path=None):
    # Tests can request an ephemeral loopback port; CLI has no bind-host option.
    server=ReaderServer(('127.0.0.1',config.listen_port if test_port is None else test_port),Handler)
    server.daemon_threads=True
    server.mobile_config=config
    server.mobile_can_send=can_send if can_send is not None else lambda: config.input_enabled
    server.mobile_session_controls=session_controls
    upstream=server.mobile_upstream=Upstream(config.upstream_port)
    if store is None:
        try:
            upstream.sticker_bridge = mobile_stickers.Bridge(config, settings_path)
        except (OSError, ValueError):
            # An unsafe or unavailable private directory disables stickers only.
            pass
    server.mobile_stickers=upstream.stickers if store is None and upstream.sticker_bridge else None
    server.mobile_store=store if store is not None else SnapshotStore(upstream, stale_while_revalidate=True)
    server.mobile_mail=mail_store if mail_store is not None else MobileMailStore(upstream)
    server.mobile_demo=demo_client if demo_client is not None else DemoClient(config.cockpit_port)
    server.load_mobile_assets(root)
    server.mobile_input=(input_client if input_client is not None else
                         mobile_input.InputClient(config.cockpit_port,config.owner_login,managed_send=can_send is not None)
                         if config.input_enabled else None)

    def spawn_capability():
        if server.mobile_input is not None and server.mobile_can_send():
            try:
                capability = server.mobile_input.call('capability')
            except (OSError, ValueError):
                raise mobile_spawn.SpawnError('launch_unavailable', 503) from None
            if capability.get('enabled') is True and capability.get('contract') == mobile_input.CONTRACT:
                return capability
        raise mobile_spawn.SpawnError('launch_disabled', 404)

    server.mobile_spawn=mobile_spawn.MobileSpawn(Upstream(config.cockpit_port,cockpit_reads=True).spawn_catalog,
                                                upstream.spawn_agent,upstream.spawn_status,
                                                directories=upstream.spawn_directories,
                                                search=upstream.spawn_directory_search,
                                                capability=spawn_capability)
    server.mobile_history=(history_client if history_client is not None else
                           mobile_history.HistoryClient(config.cockpit_port) if config.history_enabled else None)
    if server.mobile_history and server.mobile_stickers:
        server.mobile_history.sticker_file=lambda key:server.mobile_stickers('file',key=key).get('file')
        server.mobile_history.sticker_sender=lambda key:server.mobile_stickers('expand',key=key)
        server.mobile_history.sticker_image_check=lambda key:server.mobile_stickers('image-check',key=key)
        server.mobile_history.sticker_proof=upstream.sticker_bridge.header
    push_root=Path(os.environ.get('AGENTSTACK_HOME') or Path.home()/'.agentstack')/'runtime/mobile-push'
    server.mobile_push=push_service if push_service is not None else mobile_push.PushService(
        push_root,config.owner_login,config.public_origin,
        lambda:mobile_push.project_roster(upstream('agents',timeout=PUSH_AGENTS_TIMEOUT)),
        lambda name:server.mobile_history.page(name),server.mobile_demo.status,enabled=config.push_enabled,
        live_roster=lambda:mobile_push.project_roster(upstream('agents:live',timeout=PUSH_AGENTS_TIMEOUT)))
    if push_service is None:
        server.mobile_push.peers=upstream.peer_waiting
        server.mobile_push.model_results=lambda: upstream.model_summary.get('model_results', [])
        server.mobile_push.preparing=lambda:mobile_push.preparing(push_root.parents[1])
    if push_service is None and server.mobile_stickers:
        server.mobile_push.stickers=lambda:upstream.stickers('list')
        server.mobile_push.sticker_pending=lambda key:upstream.stickers('pending', key=key)
        server.mobile_push.peer_stickers=upstream.peer_stickers
        server.mobile_push.sticker_summary=lambda:upstream.sticker_summary
    server.mobile_push.start()
    return server


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--enable',action='store_true',help='explicitly start the opt-in loopback reader')
    parser.add_argument('--check',action='store_true',help='validate options without networking or starting a listener')
    parser.add_argument('--owner-login',default='')
    parser.add_argument('--public-origin',default='')
    parser.add_argument('--listen-port',type=int,default=8781)
    parser.add_argument('--upstream-port',type=int,default=8770)
    parser.add_argument('--enable-terminal',action='store_true',help='opt in to confirmed input; viewing alone does not enable it')
    parser.add_argument('--phone-policy-reviewed',action='store_true',
                        help='operator acknowledgement of the access policy; does not verify it or enforce a single phone')
    parser.add_argument('--enable-history',action='store_true',
                        help='kept for older launch commands; history is now on whenever --phone-policy-reviewed is given')
    parser.add_argument('--enable-push',action='store_true',help='opt in to the optional reviewed Web Push observer')
    parser.add_argument('--disable-history',action='store_true',
                        help='keep bound conversation history and file previews off')
    parser.add_argument('--config',default='',
                        help='read every option from a settings file written by agentstack-mobile; no other option is allowed')
    parser.add_argument('--cockpit-port',type=int,default=8791)
    args=parser.parse_args(argv)
    if args.config:
        if any(value!=parser.get_default(key) for key,value in vars(args).items() if key!='config'):
            parser.error('--config takes no other option')
        return run_from_settings(Path(args.config),parser)
    if args.enable_history and args.disable_history:parser.error('--enable-history and --disable-history conflict')
    if args.enable_terminal and not (args.enable or args.check):parser.error('--enable-terminal also requires --enable or --check')
    if args.enable_history and not (args.enable or args.check):parser.error('--enable-history also requires --enable or --check')
    if args.enable_push and not (args.enable or args.check):parser.error('--enable-push also requires --enable or --check')
    if not args.enable and not args.check:
        print('Mobile reader is off. No listener started.');return 0
    # Phone access reads everything, history and previews included, once the
    # operator has acknowledged the access policy; --disable-history opts out.
    history=args.enable_history or (args.phone_policy_reviewed and not args.disable_history)
    try:config=Config(args.owner_login,args.public_origin,args.listen_port,args.upstream_port,
                      args.enable_terminal,args.phone_policy_reviewed,args.cockpit_port,history,args.enable_push)
    except ValueError as exc:
        parser.error(str(exc))
    if args.check:
        print('Options valid; '+history_note(config)+' Device policy, Serve and phone access remain unverified. No listener started.');return 0
    if history and not args.enable_history:
        # Until this release, --phone-policy-reviewed alone left history off.
        # A reader restarted with the same command now shows it: say so.
        print('Conversation history and file/image previews are on: --phone-policy-reviewed now turns them on. '
              'Restart with --disable-history to keep them off.',flush=True)
    return serve(config)


def history_note(config):
    if config.history_enabled:return 'conversation history and previews are on.'
    if config.phone_policy_reviewed:return 'conversation history is off (--disable-history).'
    return 'conversation history is off until --phone-policy-reviewed is given.'


def run_from_settings(path,parser):
    try:
        from dashboard import mobile_settings
    except ModuleNotFoundError:
        import mobile_settings
    try:
        settings=mobile_settings.load(path)
        if not settings['access']:
            print('Phone access is off in the settings file. No listener started.');return 0
        config=mobile_settings.relay_config(settings)
    except ValueError as exc:
        parser.error('settings file: '+str(exc))
    def can_send():
        if not config.input_enabled:
            return False
        try:
            current = mobile_settings.load(path)
        except (OSError, ValueError):
            return False
        return (current['access'] and current['send'] and current['policy_reviewed_at'] is not None
                and current['owner_login'] == config.owner_login and current['public_origin'] == config.public_origin)
    return serve(config, can_send=can_send, settings_path=path,
                 session_controls=path.resolve()==mobile_settings.settings_path().resolve())


def serve(config, *, can_send=None, session_controls=True, settings_path=None):
    server=make_server(config, can_send=can_send, session_controls=session_controls, settings_path=settings_path)
    threading.Thread(target=server._maybe_warm_snapshot, args=('day',), daemon=True).start()
    print(f'Mobile reader listening on 127.0.0.1:{config.listen_port}; {history_note(config)} Serve and device policy are operator-managed.',flush=True)
    try:server.serve_forever()
    except KeyboardInterrupt:pass
    finally:server.server_close()
    return 0


if __name__=='__main__':raise SystemExit(main())
