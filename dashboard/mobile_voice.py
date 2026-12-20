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
import threading
import time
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
        conn.request('POST', '/voice/session', body=b'', headers={'Origin': origin})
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


def upload(reader, upstream, allowed):
    # Managed send can read a settings file. Do not reopen it every 20 ms.
    check_at = 0
    while True:
        header = reader.read(2)
        if len(header) != 2 or not header[1] & 128:
            return
        if time.monotonic() >= check_at:
            if not allowed():
                return
            check_at = time.monotonic() + 1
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
            if command not in COMMANDS and not command.startswith(b'tts:say:Preston:'):
                return  # In particular, no model installs from the phone.
        upstream.sendall(header + body)
        if kind == 136:
            return


def tunnel(handler, upstream, stream):
    def pump():
        try:
            upload(handler.rfile, upstream, handler.server.mobile_can_send)
        except OSError:
            pass
        finally:
            with suppress(OSError):
                upstream.shutdown(socket.SHUT_RDWR)

    handler.connection.settimeout(320)
    upstream.settimeout(320)
    sender = threading.Thread(target=pump, daemon=True)
    sender.start()
    try:
        while data := stream.read1(65536):
            handler.wfile.write(data)
    finally:
        with suppress(OSError):
            handler.connection.shutdown(socket.SHUT_RDWR)
        sender.join(1)


def connect(handler):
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
            upstream.sendall((f'GET /voice/ws HTTP/1.1\r\nHost: {host}\r\nOrigin: {origin}\r\n'
                              'Upgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Version: 13\r\n'
                              f'Sec-WebSocket-Key: {key}\r\n\r\n').encode('ascii'))
            with http.client.HTTPResponse(upstream) as response:
                response.begin()
                if (response.status != 101 or response.getheader('Sec-WebSocket-Accept') != accept
                        or response.getheader('Upgrade', '').lower() != 'websocket'
                        or response.getheader('Sec-WebSocket-Extensions')):
                    raise ValueError('voice upgrade rejected')
                mask = os.urandom(4)
                upstream.sendall(bytes([129, 128 + len(token)]) + mask + unmask(token, mask))
                started = True
                handler.wfile.write(('HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n'
                                     f'Connection: Upgrade\r\nSec-WebSocket-Accept: {accept}\r\n\r\n').encode('ascii'))
                tunnel(handler, upstream, response.fp)
    except (OSError, ValueError, http.client.HTTPException):
        if not started:
            handler._send(503, {'error': 'voice_unavailable'})
