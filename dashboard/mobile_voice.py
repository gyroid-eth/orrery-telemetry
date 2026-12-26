"""Authenticated duplex voice for the Reader, using the loopback cockpit only.

The relay runs on the dashboard's stdlib Python. Negotiate without extensions,
let the gateway handle WebSocket control frames, and only pass complete Reader
messages upstream. The cockpit ticket never goes to the browser.
"""
import base64
import hashlib
import http.client
import json
import os
import re
import socket
import sys
import threading
from contextlib import closing, suppress
from datetime import datetime, timezone
from urllib.parse import urlsplit

WS_GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'
COMMANDS = {b'finish', b'barge_in', b'playback', b'playback_end', b'reply', b'tts:on', b'tts:off',
            b'tts:next', b'mark:1', b'language:auto', b'language:ja', b'language:en'}
OPTIONAL_INSTALL_COMMANDS = {b'install', b'skip_install'}
LANGUAGE_QUERY = re.compile(r'language=(?:auto|ja|en)')


def valid_upgrade(headers):
    def single(name):
        values = headers.get_all(name, [])
        return values[0] if len(values) == 1 else ''

    key = single('Sec-WebSocket-Key')
    return (single('Upgrade').lower() == 'websocket'
            and 'upgrade' in {v.strip().lower() for v in single('Connection').split(',')}
            and single('Sec-WebSocket-Version') == '13'
            and not headers.get_all('Sec-WebSocket-Protocol')
            and bool(re.fullmatch(r'[A-Za-z0-9+/]{21}[AQgw]==', key)))


def ticket(port, origin):
    with closing(http.client.HTTPConnection('127.0.0.1', port, timeout=5)) as conn:
        conn.request('POST', '/voice/session', body=b'{}',
                     headers={'Origin': origin, 'Content-Type': 'application/json'})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError('voice unavailable')
        data = json.loads(response.read(1025))
        key = data.get('ticket') if isinstance(data, dict) else None
        if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_-]{43}', key):
            raise ValueError('invalid ticket')
        return key.encode('ascii')


def unmask(data, mask):
    return bytes(b ^ mask[i % 4] for i, b in enumerate(data))


# The English voice, and maybe a scientist's for Japanese.
SAY = re.compile(rb'tts:say:Preston(?:\+[A-Za-z]{2,32})?:')
SILENT_SECONDS = 320
# The cockpit sends nothing while nobody speaks, not even a ping while the microphone
# is heard. It ends an unused session itself after 30 minutes.
COCKPIT_SILENT_SECONDS = 1860
# Only fixed categories and a bounded, rounded worklet level may be logged.
PLAYBACK_EVENTS = {b'playback_failed', b'tts_failed', b'session_closed', b'session_error',
                   b'mode_change', b'confirmation_timeout', b'clip_timeout', b'context_interrupted', b'generation_mismatch'}
# Why a reply was not read, or was read again. These also happen between playbacks.
REPLY_EVENTS = {b'reader_changed', b'reply_unverified', b'reply_boundary', b'reply_undated', b'prompt_missing',
                b'prompt_ambiguous', b'reply_timeout', b'reply_skipped', b'reply_resumed', b'talk_limit',
                b'unread_hidden', b'unread_closed', b'history_gap',
                b'paused_hidden', b'paused_connection', b'resumed', b'resume_blocked', b'send_unconfirmed',
                b'language_noted', b'speech_unclear', b'mic_muted', b'mic_back', b'device_changed',
                b'paused_microphone', b'paused_target', b'paused_unplugged',
                # Why the phone ended a session that nobody ended.
                b'closed_mute', b'closed_ended', b'closed_hidden', b'closed_page', b'closed_target', b'closed_recipient', b'closed_pane', b'closed_reader',
                b'closed_cockpit', b'closed_connection', b'closed_receive', b'closed_startup', b'closed_idle'}


def chosen_voices(raw):
    """Only the voice choices in the cockpit's preferences. Everything else stays there."""
    prefs = json.loads(raw).get('prefs')
    prefs = prefs if isinstance(prefs, dict) else {}
    try:
        own = json.loads(prefs.get('oc-voice-own') or '[]')
    except (TypeError, ValueError):
        own = []
    own = [row for row in own if isinstance(row, list) and len(row) == 2
           and isinstance(row[0], str) and 1 <= len(row[0]) <= 128
           and isinstance(row[1], str) and re.fullmatch('[A-Za-z]{2,32}', row[1])] if isinstance(own, list) else []
    return {'off': prefs.get('oc-voice-scientists') == 'off', 'own': own[-200:]}


class _OptionalInstallGate:
    """Allow one `install` or `skip_install` only after an unfragmented optional install event."""

    def __init__(self):
        self._lock = threading.Lock()
        self._allowed = False
        self._buf = bytearray()
        self._skip = 0
        self.closing = False  # The cockpit said goodbye.

    def consume(self):
        with self._lock:
            if not self._allowed:
                return False
            self._allowed = False
            return True

    def observe(self, chunk):
        # Parse complete, unfragmented server->client frames only. Fragmented,
        # oversized (>8192), or masked frames fail closed (never grant install).
        if self._skip < 0:
            return
        view = memoryview(chunk)
        pos = 0
        while pos < len(view):
            if self._skip:
                take = min(self._skip, len(view) - pos)
                self._skip -= take
                pos += take
                continue
            self._buf.extend(view[pos:])
            pos = len(view)
            while len(self._buf) >= 2:
                b0, b1 = self._buf[0], self._buf[1]
                if b1 & 0x80:
                    self._skip = -1
                    self._buf.clear()
                    return
                fin = bool(b0 & 0x80)
                opcode = b0 & 0x0F
                length = b1 & 0x7F
                head = 2
                if length == 126:
                    if len(self._buf) < 4:
                        break
                    length = int.from_bytes(self._buf[2:4], 'big')
                    head = 4
                elif length == 127:
                    if len(self._buf) < 10:
                        break
                    length = int.from_bytes(self._buf[2:10], 'big')
                    head = 10
                if len(self._buf) < head + length:
                    if head + length > 8192:
                        self._skip = head + length - len(self._buf)
                        self._buf.clear()
                    break
                payload = bytes(self._buf[head:head + length])
                del self._buf[:head + length]
                if fin and opcode == 1:
                    self._handle_text(payload)
                self.closing |= opcode == 8

    def _handle_text(self, payload):
        try:
            event = json.loads(payload)
        except (ValueError, UnicodeDecodeError):
            return
        if not isinstance(event, dict):
            return
        if event.get('install') and event.get('optional') is True:
            with self._lock:
                self._allowed = True
        elif 'install' in event or 'ready' in event or 'error' in event or 'restart_cpu' in event:
            with self._lock:
                self._allowed = False


def log(words):
    at = datetime.now(timezone.utc).isoformat(timespec='milliseconds')
    print('[reader voice] ' + words + ' at=' + at, file=sys.stderr, flush=True)


def upload(reader, upstream, gate=None):
    active = False
    reported = set()

    def report(reason):
        nonlocal active
        event, _, peak = reason.partition(b':')
        if reason == b'playback':
            active = True
            reported.clear()
        elif active or event in REPLY_EVENTS:
            if event not in reported:
                reported.add(event)
                suffix = ' peak_rms=' + peak.decode('ascii') if peak else ''
                log(event.decode('ascii') + suffix)
            if event not in REPLY_EVENTS and event not in {b'echo_resume', b'generation_mismatch', b'context_interrupted',
                             b'confirmation_timeout', b'clip_timeout'}:
                active = False

    try:
        _upload(reader, upstream, report, gate)
    finally:
        report(b'disconnected')


def _upload(reader, upstream, report, gate=None):
    while True:
        header = reader.read(2)
        if len(header) != 2 or not header[1] & 128:
            return
        kind, length = header[0], header[1] & 127
        if kind not in (129, 130, 136, 137, 138) or length == 127:
            return
        if length == 126:
            if kind >= 136:
                return
            extended = reader.read(2)
            length = int.from_bytes(extended, 'big')
            if not 126 <= length <= 8192:
                return
            header += extended
        if kind == 130 and length != 641:
            return
        body = reader.read(4 + length)
        if len(body) != length + 4:
            return
        if kind == 129:
            command = unmask(body[4:], body[:4])
            if command.startswith(b'diag:'):
                reason = command[5:]
                if reason not in PLAYBACK_EVENTS | REPLY_EVENTS and not re.fullmatch(
                        rb'(barge_in|echo_resume)(?::(?:0\.[0-9]{4}|1\.0000))?', reason):
                    return
                report(reason)
                continue  # Local diagnostics never reach the cockpit.
            if command in {b'playback', b'playback_end', b'barge_in'}:
                report(b'manual_interrupt' if command == b'barge_in' else command)
            if command in OPTIONAL_INSTALL_COMMANDS:
                if gate is None or not gate.consume():
                    return
            elif command not in COMMANDS and not SAY.match(command):
                return  # In particular, no unprompted model installs from the phone.
        upstream.sendall(header + body)
        if kind == 136:
            return


def tunnel(handler, upstream, stream):
    done = threading.Event()
    gate = _OptionalInstallGate()
    closed_by = []  # Whoever ends it first. Only these fixed words are logged.

    def shutdown(who):
        closed_by.append(who)
        done.set()
        for sock in (handler.connection, upstream):
            with suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)

    def monitor():
        # Capture pauses during inference and playback. Revocation must not
        # depend on either socket becoming readable or writable again.
        try:
            while not done.wait(1):
                if not handler.server.mobile_can_send():
                    break
        finally:
            if not done.is_set():
                shutdown('settings')

    def pump():
        who = 'phone'
        try:
            upload(handler.rfile, upstream, gate)
        except TimeoutError:
            who = 'phone_silent'
        except BrokenPipeError:
            who = 'cockpit'  # Only a write finds a broken pipe.
        except OSError:
            pass
        finally:
            # The phone also answers a close from the cockpit.
            shutdown('cockpit' if gate.closing else who)

    handler.connection.settimeout(SILENT_SECONDS)
    upstream.settimeout(COCKPIT_SILENT_SECONDS)
    sender = threading.Thread(target=pump, daemon=True)
    monitor_thread = threading.Thread(target=monitor, daemon=True)
    monitor_thread.start()
    sender.start()
    who = 'cockpit'
    try:
        while data := stream.read1(65536):
            gate.observe(data)
            who = 'phone'
            handler.wfile.write(data)
            who = 'cockpit'
    except TimeoutError:
        who += '_silent'
        raise
    finally:
        shutdown(who)
        sender.join(1)
        monitor_thread.join(1)
        log('closed_by=' + closed_by[0])


def connect(handler):
    handler.close_connection = True
    port = handler.server.mobile_config.cockpit_port
    host = f'127.0.0.1:{port}'
    origin = 'http://' + host
    key = handler.headers['Sec-WebSocket-Key']
    accept = base64.b64encode(hashlib.sha1((key + WS_GUID).encode('ascii')).digest()).decode('ascii')
    started = False
    query = urlsplit(handler.path).query
    suffix = '?' + query if LANGUAGE_QUERY.fullmatch(query) else ''
    try:
        token = ticket(port, origin)
        with socket.create_connection(('127.0.0.1', port), timeout=5) as upstream:
            upstream.sendall((f'GET /voice/ws{suffix} HTTP/1.1\r\nHost: {host}\r\nOrigin: {origin}\r\n'
                              'Upgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Version: 13\r\n'
                              f'Sec-WebSocket-Key: {key}\r\n\r\n').encode('ascii'))
            with http.client.HTTPResponse(upstream) as response:
                response.begin()
                if (response.status != 101 or response.getheader('Sec-WebSocket-Accept') != accept
                        or response.getheader('Upgrade', '').lower() != 'websocket'
                        or response.getheader('Sec-WebSocket-Extensions')):
                    raise ValueError('voice upgrade rejected')
                if not handler.server.mobile_can_send():
                    handler._send(404, {'error': 'not_found'})
                    return
                mask = os.urandom(4)
                upstream.sendall(bytes([129, 128 + len(token)]) + mask + unmask(token, mask))
                started = True
                handler.wfile.write(('HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n'
                                     f'Connection: Upgrade\r\nSec-WebSocket-Accept: {accept}\r\n\r\n').encode('ascii'))
                tunnel(handler, upstream, response.fp)
    except (OSError, ValueError, http.client.HTTPException):
        if not started:
            handler._send(503, {'error': 'voice_unavailable'})
