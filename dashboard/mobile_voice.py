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

WS_GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'
COMMANDS = {b'barge_in', b'playback', b'playback_end', b'reply', b'tts:on', b'tts:off',
            b'tts:next', b'language:auto', b'language:ja', b'language:en'}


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


# Only fixed categories and a bounded, rounded worklet level may be logged.
PLAYBACK_EVENTS = {b'playback_failed', b'tts_failed', b'session_closed', b'session_error',
                   b'mode_change', b'confirmation_timeout', b'clip_timeout', b'context_interrupted', b'generation_mismatch'}


def upload(reader, upstream):
    active = False
    reported = set()

    def report(reason):
        nonlocal active
        if reason == b'playback':
            active = True
            reported.clear()
        elif active:
            event, _, peak = reason.partition(b':')
            if event not in reported:
                reported.add(event)
                suffix = ' peak_rms=' + peak.decode('ascii') if peak else ''
                print('[reader voice] ' + event.decode('ascii') + suffix, file=sys.stderr, flush=True)
            if event not in {b'echo_resume', b'generation_mismatch', b'context_interrupted',
                             b'confirmation_timeout', b'clip_timeout'}:
                active = False

    try:
        _upload(reader, upstream, report)
    finally:
        report(b'disconnected')


def _upload(reader, upstream, report):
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
                if reason not in PLAYBACK_EVENTS and not re.fullmatch(
                        rb'(barge_in|echo_resume)(?::(?:0\.[0-9]{4}|1\.0000))?', reason):
                    return
                report(reason)
                continue  # Local diagnostics never reach the cockpit.
            if command in {b'playback', b'playback_end', b'barge_in'}:
                report(b'manual_interrupt' if command == b'barge_in' else command)
            if command not in COMMANDS and not command.startswith(b'tts:say:Preston:'):
                return  # In particular, no model installs from the phone.
        upstream.sendall(header + body)
        if kind == 136:
            return


def tunnel(handler, upstream, stream):
    done = threading.Event()

    def shutdown():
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
                shutdown()

    def pump():
        try:
            upload(handler.rfile, upstream)
        except OSError:
            pass
        finally:
            shutdown()

    handler.connection.settimeout(320)
    upstream.settimeout(320)
    sender = threading.Thread(target=pump, daemon=True)
    monitor_thread = threading.Thread(target=monitor, daemon=True)
    monitor_thread.start()
    sender.start()
    try:
        while data := stream.read1(65536):
            handler.wfile.write(data)
    finally:
        shutdown()
        sender.join(1)
        monitor_thread.join(1)


def connect(handler, machine=''):
    # Only the selected route changes. Both use a one-time cockpit ticket.
    path = f'/telemetry/peer-relay/{machine}/voice/ws' if machine else '/voice/ws'
    handler.close_connection = True
    port = handler.server.mobile_config.cockpit_port
    host = f'127.0.0.1:{port}'
    origin = 'http://' + host
    key = handler.headers['Sec-WebSocket-Key']
    accept = base64.b64encode(hashlib.sha1((key + WS_GUID).encode('ascii')).digest()).decode('ascii')
    started = False
    try:
        token = ticket(port, origin)
        with socket.create_connection(('127.0.0.1', port), timeout=5) as upstream:
            upstream.sendall((f'GET {path} HTTP/1.1\r\nHost: {host}\r\nOrigin: {origin}\r\n'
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
