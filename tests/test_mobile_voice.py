"""Reader voice across a real loopback relay. No device, models or live peers."""
import base64
from contextlib import contextmanager, suppress
import hashlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
from pathlib import Path
import re
import shutil
import socket
import subprocess
import threading
import time
from types import SimpleNamespace
import wave

import pytest

from dashboard import mobile_relay as relay
from test_mobile_relay import Store, serving

HOST = 'reader.example.ts.net'
OWNER = 'reader@example.test'
HEADERS = {'Host': HOST, 'Origin': 'https://' + HOST, 'Tailscale-User-Login': OWNER,
           'Upgrade': 'websocket', 'Connection': 'Upgrade', 'Sec-WebSocket-Version': '13',
           'Sec-WebSocket-Key': 'dGhlIHNhbXBsZSBub25jZQ=='}


def frame(stream):
    header = stream.read(2)
    if not header:
        return None
    kind, size = header
    assert size & 128
    size &= 127
    if size == 126:
        size = int.from_bytes(stream.read(2), 'big')
    mask = stream.read(4)
    data = bytes(b ^ mask[i % 4] for i, b in enumerate(stream.read(size)))
    return data.decode() if kind == 129 else data


class Gateway(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *_):
        pass

    def respond(self, body, mime):
        self.send_response(200)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        assert self.path == '/voice/session'
        assert self.headers.get_all('Content-Type') == ['application/json']
        assert self.rfile.read(int(self.headers['Content-Length'])) == b'{}'
        assert self.headers['Origin'] == 'http://' + self.headers['Host']
        assert 'Tailscale-User-Login' not in self.headers
        self.respond(json.dumps({'ticket': 'a' * 43}).encode(), 'application/json')

    def send(self, event):
        binary = isinstance(event, bytes)
        body = event if binary else json.dumps(event).encode()
        assert len(body) < 126
        self.wfile.write(bytes([130 if binary else 129, len(body)]) + body)

    def do_GET(self):
        if self.path == '/voice_worklet.js':
            self.respond(b'// capture', 'text/javascript')
            return
        if self.path.split('?', 1)[0] != '/voice/ws':
            self.send_error(404)
            return
        assert self.headers['Origin'] == 'http://' + self.headers['Host']
        key = self.headers['Sec-WebSocket-Key'] + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'
        self.send_response(101)
        self.send_header('Upgrade', 'websocket')
        self.send_header('Connection', 'Upgrade')
        self.send_header('Sec-WebSocket-Accept', base64.b64encode(hashlib.sha1(key.encode()).digest()).decode())
        self.end_headers()
        self.close_connection = True
        self.connection.settimeout(6)
        assert frame(self.rfile) == 'a' * 43
        self.send({'ready': True})
        generation = 0
        while (value := frame(self.rfile)) is not None:
            self.server.frames.append(value)
            if isinstance(value, bytes):
                if len(value) != 641:
                    break
                assert value[0] == 1
                self.send({'generation': generation, 'text': 'Check offline mode'})
            elif value == 'tts:on':
                self.send({'tts': 'ready'})
            elif value in ('playback', 'playback_end', 'barge_in'):
                generation += 1
            elif value.startswith('tts:say:') or value == 'tts:next':
                if value == 'tts:next':
                    if self.server.frames.count(value) == 3:
                        self.send({'tts': 'end', 'generation': generation})
                        continue
                else:
                    assert value == 'tts:say:Preston:Offline mode works.'
                audio = io.BytesIO()
                with wave.open(audio, 'wb') as stream:
                    stream.setparams((1, 2, 16000, 0, 'NONE', ''))
                    stream.writeframes(bytes(16))
                self.send(generation.to_bytes(4, 'big') + audio.getvalue())


def reader(port, enabled=True):
    config = relay.Config(OWNER, 'https://' + HOST, cockpit_port=port,
                          input_enabled=enabled, phone_policy_reviewed=True, history_enabled=True)
    return relay.make_server(config, store=Store(), test_port=0)


@pytest.mark.parametrize('command', [b'install', b'skip_install', b'tts:install', b'unknown', b'tts:say:Other:hello', b'tts:say:Preston+:hello', b'tts:say:Preston+Pl4nck:hello', b'tts:say:Preston+Planck+Curie:hello', b'language:fr'])
def test_no_model_management_from_phone(command):
    from dashboard.mobile_voice import upload
    # A masked installation request must never reach the cockpit.
    payload = bytes([129, 128 + len(command)]) + bytes(4) + command
    upload(io.BytesIO(payload), None)


@pytest.mark.parametrize('command', [b'language:auto', b'language:ja', b'language:en'])
def test_language_commands_forwarded(command):
    from dashboard.mobile_voice import upload

    sent = []

    class Upstream:
        def sendall(self, data):
            sent.append(data)

    payload = bytes([129, 128 + len(command)]) + bytes(4) + command
    upload(io.BytesIO(payload), Upstream())
    assert sent == [payload]


def test_voice_sensitivity_selection_and_persistence():
    if not shutil.which('node') or subprocess.call(['node', '-e', 'process.exit(typeof WebSocket==="function"?0:1)']):
        pytest.skip('Node with WebSocket required')
    with ThreadingHTTPServer(('127.0.0.1', 0), Gateway) as gateway, serving(gateway) as upstream:
        gateway.frames = []
        with serving(reader(upstream)) as port:
            result = subprocess.run(
                ['node', str(Path(__file__).with_name('mobile_voice.mjs')), str(port), 'sensitivity'],
                capture_output=True, text=True, timeout=15, check=True)
        assert 'sensitivity ok' in result.stdout


def test_voice_language_selection_and_persistence():
    if not shutil.which('node') or subprocess.call(['node', '-e', 'process.exit(typeof WebSocket==="function"?0:1)']):
        pytest.skip('Node with WebSocket required')
    with ThreadingHTTPServer(('127.0.0.1', 0), Gateway) as gateway, serving(gateway) as upstream:
        gateway.frames = []
        with serving(reader(upstream)) as port:
            result = subprocess.run(
                ['node', str(Path(__file__).with_name('mobile_voice.mjs')), str(port), 'language'],
                capture_output=True, text=True, timeout=15, check=True)
        assert 'language ok' in result.stdout
        assert [f for f in gateway.frames if isinstance(f, str)] == [
            'language:ja',
            'language:en',
            'language:auto',
            'language:auto',
            'language:ja',
            'language:ja',
            'language:ja',
            'language:ja',
            'language:auto',
            'language:en',
        ]
        assert all(f == b'' for f in gateway.frames if isinstance(f, bytes))


def _server_text(event, fin=True):
    body = json.dumps(event).encode()
    assert len(body) < 126
    return bytes([(0x80 if fin else 0x00) | 1, len(body)]) + body


def _client_text(command):
    return bytes([129, 128 + len(command)]) + bytes(4) + command


def test_optional_install_gate_allows_only_once():
    from dashboard.mobile_voice import _OptionalInstallGate, upload

    for command in (b'install', b'skip_install'):
        gate = _OptionalInstallGate()
        sent = []

        class Upstream:
            def sendall(self, data):
                sent.append(data)

        # Unprompted, mandatory, fragmented, or superseded by ready: all blocked.
        upload(io.BytesIO(_client_text(command)), Upstream(), gate)
        assert sent == []
        gate.observe(_server_text({'install': '1.6 GB'}))
        upload(io.BytesIO(_client_text(command)), Upstream(), gate)
        assert sent == []
        gate.observe(_server_text({'install': '350 MB', 'optional': True}, fin=False))
        upload(io.BytesIO(_client_text(command)), Upstream(), gate)
        assert sent == []
        gate.observe(_server_text({'install': '350 MB', 'optional': True}))
        gate.observe(_server_text({'ready': 'MLX'}))
        upload(io.BytesIO(_client_text(command)), Upstream(), gate)
        assert sent == []
        # Skip an oversized binary frame (>8192) then accept one optional install event.
        big_len = 9000
        gate.observe(bytes([130, 126]) + big_len.to_bytes(2, 'big') + bytes(4000))
        gate.observe(bytes(5000) + _server_text({'install': '350 MB', 'optional': True}))
        # First command passes; second is immediately rejected.
        upload(io.BytesIO(_client_text(command) + _client_text(command)), Upstream(), gate)
        assert sent == [_client_text(command)]


@pytest.mark.parametrize('case', ['kanaria-skip', 'kanaria-install', 'kanaria-mandatory'])
def test_kanaria_install_and_skip_round_trip(case):
    if not shutil.which('node') or subprocess.call(['node', '-e', 'process.exit(typeof WebSocket==="function"?0:1)']):
        pytest.skip('Node with WebSocket required')

    class KanariaGateway(Gateway):
        def do_GET(self):
            if self.path == '/voice_worklet.js':
                self.respond(b'// capture', 'text/javascript')
                return
            assert self.path == '/voice/ws?language=ja', self.path
            self.server.paths.append(self.path)
            key = self.headers['Sec-WebSocket-Key'] + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'
            self.send_response(101)
            self.send_header('Upgrade', 'websocket')
            self.send_header('Connection', 'Upgrade')
            self.send_header('Sec-WebSocket-Accept', base64.b64encode(hashlib.sha1(key.encode()).digest()).decode())
            self.end_headers()
            self.close_connection = True
            self.connection.settimeout(6)
            assert frame(self.rfile) == 'a' * 43
            if case == 'kanaria-mandatory':
                self.send({'install': '1.6 GB'})
                return
            self.send({'install': '350 MB', 'optional': True})
            while (value := frame(self.rfile)) is not None:
                self.server.frames.append(value)
                if value == 'language:ja':
                    continue
                if value == 'skip_install':
                    self.send({'progress': 'Japanese model skipped · using Whisper'})
                elif value == 'install':
                    self.send({'progress': 'Downloading Kanaria'})
                    self.send({'progress': 'Japanese model unavailable (RuntimeError) · using Whisper'})
                else:
                    return
                self.send({'ready': 'CPU-Light'})
                break
            while (nxt := frame(self.rfile)) is not None:
                self.server.frames.append(nxt)

    with ThreadingHTTPServer(('127.0.0.1', 0), KanariaGateway) as gateway, serving(gateway) as upstream:
        gateway.frames = []
        gateway.paths = []
        with serving(reader(upstream)) as port:
            result = subprocess.run(
                ['node', str(Path(__file__).with_name('mobile_voice.mjs')), str(port), case],
                capture_output=True, text=True, timeout=15, check=True)
        assert case + ' ok' in result.stdout
        assert gateway.paths == ['/voice/ws?language=ja']
        texts = [f for f in gateway.frames if isinstance(f, str)]
        if case == 'kanaria-skip':
            assert texts == ['language:ja', 'skip_install']
        elif case == 'kanaria-install':
            assert texts == ['language:ja', 'install']
        else:
            assert texts == []


def test_only_authenticated_reader_can_upgrade():
    with ThreadingHTTPServer(('127.0.0.1', 0), Gateway) as gateway, serving(gateway) as upstream:
        for enabled in [True, False]:
            with serving(reader(upstream, enabled)) as port:
                conn = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
                conn.request('GET', '/', headers={'Host': HOST, 'Tailscale-User-Login': OWNER})
                page = conn.getresponse()
                assert page.status == 200
                assert ('microphone=(self)' in page.getheader('Permissions-Policy')) == enabled
                assert ('wss://' + HOST + '/view/voice/ws' in page.getheader('Content-Security-Policy')) == enabled
                page.read()
                conn.close()
                for changes in [{'Origin': None}, {'Origin': 'https://other.example'},
                                {'Tailscale-User-Login': 'other'}, {'Host': 'other.example'},
                                {'Sec-WebSocket-Key': 'bad'}, {'Upgrade': 'h2c'},
                                {'Sec-Fetch-Site': 'cross-site'}, {'Connection': 'close'}, {}]:
                    if enabled and not changes:
                        continue
                    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
                    headers = {k: v for k, v in {**HEADERS, **changes}.items() if v}
                    conn.request('GET', '/view/voice/ws', headers=headers)
                    assert conn.getresponse().status in (400, 403, 404)
                    conn.close()
                conn = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
                conn.request('GET', '/view/voice/worklet.js', headers={'Host': HOST, 'Tailscale-User-Login': OWNER})
                result = conn.getresponse()
                assert result.status == (200 if enabled else 404)
                if enabled:
                    assert result.read() == b'// capture'
                conn.close()
                for bad_path in ['/view/voice/ws?language=fr', '/view/voice/ws?language=ja&x=1',
                                 '/view/voice/worklet.js?language=ja']:
                    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
                    conn.request('GET', bad_path, headers=HEADERS)
                    assert conn.getresponse().status in (400, 403, 404)
                    conn.close()


def test_reader_voice_matrix():
    if not shutil.which('node') or subprocess.call(['node', '-e', 'process.exit(typeof WebSocket==="function"?0:1)']):
        pytest.skip('Node with WebSocket required')
    with ThreadingHTTPServer(('127.0.0.1', 0), Gateway) as gateway, serving(gateway) as upstream:
        gateway.frames = []
        with serving(reader(upstream)) as port:
            subprocess.run(['node', str(Path(__file__).with_name('mobile_voice.mjs')), str(port)],
                           timeout=45, check=True)
        assert gateway.frames.count('barge_in') >= 20
        assert gateway.frames.count('tts:say:Preston:Offline mode works.') == 20


def test_scientist_voice_passes_the_relay():
    from dashboard.mobile_voice import upload

    def masked(data):
        return bytes([129, 128 + len(data)]) + bytes(4) + data

    sent = []

    class Upstream:
        def sendall(self, data):
            sent.append(data)

    said = [masked(b'tts:say:Preston+Planck:hello'), masked(b'tts:say:Preston:hello')]
    upload(io.BytesIO(b''.join(said)), Upstream())
    assert sent == said


def test_voice_choices_are_all_that_leaves_the_preferences():
    prefs = {'oc-voice-own': json.dumps([['MistyPlanck', 'Curie'], ['Bad', '../x'], ['x' * 200, 'Curie'], 'row']),
             'oc-voice-scientists': 'off', 'oc-secret': 'private'}

    class Cockpit(Gateway):
        body = json.dumps({'rev': 1, 'prefs': prefs}).encode()

        def do_GET(self):
            assert self.path == '/telemetry/prefs'
            self.respond(self.body, 'application/json')

    def ask(port, path='/view/voice/voices', **changes):
        conn = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
        conn.request('GET', path, headers={'Host': HOST, 'Tailscale-User-Login': OWNER, **changes})
        response = conn.getresponse()
        body = response.read()
        conn.close()
        return response.status, json.loads(body) if response.status == 200 else None

    with ThreadingHTTPServer(('127.0.0.1', 0), Cockpit) as cockpit, serving(cockpit) as upstream:
        with serving(reader(upstream)) as port:
            assert ask(port) == (200, {'off': True, 'own': [['MistyPlanck', 'Curie']]})
            assert ask(port, '/view/voice/voices?all=1')[0] == 400
            assert ask(port, **{'Tailscale-User-Login': 'other'})[0] == 403
            for body, expected in [(b'{"rev":0,"prefs":{}}', (200, {'off': False, 'own': []})),
                                   (b'{"prefs":{"oc-voice-own":"not json"}}', (200, {'off': False, 'own': []})),
                                   (b'[]', (503, None))]:
                Cockpit.body = body
                assert ask(port) == expected
        with serving(reader(upstream, enabled=False)) as port:
            assert ask(port)[0] == 404


def test_converse_voice_tag_display():
    if not shutil.which('node') or subprocess.call(['node', '-e', 'process.exit(typeof WebSocket==="function"?0:1)']):
        pytest.skip('Node with WebSocket required')
    result = subprocess.run(
        ['node', str(Path(__file__).with_name('mobile_voice.mjs')), '0', 'voice-tag'],
        capture_output=True, text=True, timeout=10, check=True)
    assert 'voice-tag ok' in result.stdout


def test_converse_voice_tag_turns():
    if not shutil.which('node') or subprocess.call(['node', '-e', 'process.exit(typeof WebSocket==="function"?0:1)']):
        pytest.skip('Node with WebSocket required')
    with ThreadingHTTPServer(('127.0.0.1', 0), Gateway) as gateway, serving(gateway) as upstream:
        gateway.frames = []
        with serving(reader(upstream)) as port:
            result = subprocess.run(
                ['node', str(Path(__file__).with_name('mobile_voice.mjs')), str(port), 'voice-turns'],
                capture_output=True, text=True, timeout=15, check=True)
        assert 'voice-turns ok' in result.stdout


@pytest.mark.parametrize('case', ['first-unknown', 'preview', 'history', 'revision', 'provider', 'recipient', 'turn-end', 'question', 'approval'])
def test_converse_recovery(case):
    if not shutil.which('node') or subprocess.call(['node', '-e', 'process.exit(typeof WebSocket==="function"?0:1)']):
        pytest.skip('Node with WebSocket required')
    with ThreadingHTTPServer(('127.0.0.1', 0), Gateway) as gateway, serving(gateway) as upstream:
        gateway.frames = []
        with serving(reader(upstream)) as port:
            subprocess.run(['node', str(Path(__file__).with_name('mobile_voice.mjs')), str(port), case],
                           timeout=10, check=True)


@pytest.mark.parametrize('case', ['accepted', 'refused', 'queued', 'unknown', 'unsupported', 'expired', 'dictation', 'draft', 'null'])
def test_converse_while_working(case):
    if not shutil.which('node') or subprocess.call(['node', '-e', 'process.exit(typeof WebSocket==="function"?0:1)']):
        pytest.skip('Node with WebSocket required')
    with ThreadingHTTPServer(('127.0.0.1', 0), Gateway) as gateway, serving(gateway) as upstream:
        gateway.frames = []
        with serving(reader(upstream)) as port:
            subprocess.run(['node', str(Path(__file__).with_name('mobile_voice.mjs')), str(port), 'steer-' + case],
                           timeout=10, check=True)
        assert gateway.frames.count('tts:say:Preston:Offline mode works.') == {'refused': 2, 'expired': 0, 'dictation': 0}.get(case, 1)


@pytest.mark.parametrize('case,harness', [
    *((case, 'codex') for case in ['text', 'image', 'both', 'words', 'removed', 'choosing', 'nearby', 'failed', 'uploading',
                                   'meanwhile', 'queued', 'refused', 'unknown', 'hidden', 'question']),
    *((case, harness) for case in ['both', 'words', 'failed'] for harness in ['claude', 'antigravity', 'dsh', 'hermes'])])
def test_converse_goes_on_after_a_message_sent_by_hand(case, harness):
    if not shutil.which('node') or subprocess.call(['node', '-e', 'process.exit(typeof WebSocket==="function"?0:1)']):
        pytest.skip('Node with WebSocket required')
    with ThreadingHTTPServer(('127.0.0.1', 0), Gateway) as gateway, serving(gateway) as upstream:
        gateway.frames = []
        with serving(reader(upstream)) as port:
            result = subprocess.run(['node', str(Path(__file__).with_name('mobile_voice.mjs')), str(port), 'hand-' + case, harness],
                                    capture_output=True, text=True, timeout=40)
        assert result.returncode == 0, result.stdout + result.stderr


def test_converse_mode_starts_without_confirmation():
    _run_converse('converse', 'codex')


@pytest.mark.parametrize('harness', ['claude', 'codex', 'dsh', 'hermes', 'antigravity'])
def test_notification_keeps_converse_and_draft_only_for_current_recipient(harness):
    _run_converse('notify', harness)


def test_local_notification_does_not_keep_remote_call_with_same_name():
    _run_converse('notify-peer', 'codex')


@pytest.mark.parametrize('scenario', ['moved', 'moved-other'])
def test_a_call_waits_for_a_model_switch_and_goes_on_only_with_the_same_agent(scenario):
    _run_converse(scenario, 'codex')


def _run_converse(scenario, harness):
    if not shutil.which('node') or subprocess.call(['node', '-e', 'process.exit(typeof WebSocket==="function"?0:1)']):
        pytest.skip('Node with WebSocket required')
    with ThreadingHTTPServer(('127.0.0.1', 0), Gateway) as gateway, serving(gateway) as upstream:
        gateway.frames = []
        with serving(reader(upstream)) as port:
            result = subprocess.run(
                ['node', str(Path(__file__).with_name('mobile_voice.mjs')), str(port), scenario, harness],
                capture_output=True, text=True, timeout=15)
        assert result.returncode == 0, result.stdout + result.stderr
        assert 'converse ok' in result.stdout
        assert 'tts:on' in gateway.frames


@pytest.mark.parametrize('event,expected', [
    (b'diag:playback_failed', 'playback_failed'),
    (b'diag:generation_mismatch', 'generation_mismatch'),
    (b'diag:context_interrupted', 'context_interrupted'),
    (b'diag:barge_in:1.1000', 'disconnected'),
    (b'diag:private text', 'disconnected'),
    (b'diag:echo_resume:0.1234\nprivate', 'disconnected'),
    (b'', 'disconnected'),
])
def test_playback_log_is_local_and_bounded(event, expected, capsys):
    from dashboard.mobile_voice import upload

    def masked(data):
        return bytes([129, 128 + len(data)]) + bytes(4) + data

    class Upstream:
        def sendall(self, data):
            assert data == masked(b'playback')

    upload(io.BytesIO(masked(b'playback') + (masked(event) if event else b'')), Upstream())
    lines = capsys.readouterr().err.splitlines()
    stamp = r' at=\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}\+00:00'
    assert re.fullmatch(re.escape('[reader voice] ' + expected) + stamp, lines[0])
    assert all(re.fullmatch(r'\[reader voice\] (' + expected + '|disconnected)' + stamp, line) for line in lines)


@contextmanager
def tunnel(allowed=lambda: True):
    """The relay's two connections. Yields the phone's end and the cockpit's end."""
    from dashboard import mobile_voice
    phone, phone_side = socket.socketpair()
    cockpit, cockpit_side = socket.socketpair()
    handler = SimpleNamespace(connection=phone_side, rfile=phone_side.makefile('rb'),
                              wfile=phone_side.makefile('wb', buffering=0),
                              server=SimpleNamespace(mobile_can_send=allowed))

    def run():
        with suppress(OSError):
            mobile_voice.tunnel(handler, cockpit_side, cockpit_side.makefile('rb'))
        # The server closes the connection when its handler returns. A shutdown alone
        # does not always free a phone that waits in a send.
        for end in (handler.rfile, handler.wfile, phone_side):
            end.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        yield phone, cockpit, thread
    finally:
        for end in (phone, cockpit):
            end.close()
        thread.join(5)
        assert not thread.is_alive()


def closed_by(capsys):
    lines = [line for line in capsys.readouterr().err.splitlines() if 'closed_by' in line]
    assert len(lines) == 1
    return re.fullmatch(r'\[reader voice\] closed_by=([a-z_]+) at=\S+', lines[0])[1]


@pytest.mark.parametrize('who', ['phone', 'phone_gone', 'cockpit', 'cockpit_gone', 'settings', 'phone_silent'])
def test_log_says_who_closed_first(who, capsys, monkeypatch):
    from dashboard import mobile_voice
    monkeypatch.setattr(mobile_voice, 'SILENT_SECONDS', .6 if who == 'phone_silent' else 5)
    goodbye = bytes([136, 130]) + bytes(4) + b'\x03\xe8'
    with tunnel(lambda: who != 'settings') as (phone, cockpit, thread):
        if who == 'phone':
            phone.sendall(goodbye)
        elif who == 'phone_gone':
            phone.close()
        elif who == 'cockpit':
            # Its last words and the close can arrive together, and the phone answers.
            cockpit.sendall(bytes([129, 2]) + b'{}' + bytes([136, 2]) + b'\x03\xe8')
            assert len(phone.recv(100)) == 8
            phone.sendall(goodbye)
        elif who == 'cockpit_gone':
            sound = bytes([130, 254]) + (641).to_bytes(2, 'big') + bytes(645)
            cockpit.close()
            with suppress(OSError):
                while thread.is_alive():
                    phone.sendall(sound)
        elif who == 'phone_silent':
            deadline = time.monotonic() + 3
            while thread.is_alive() and time.monotonic() < deadline:
                with suppress(OSError):
                    cockpit.sendall(bytes([129, 2]) + b'{}')
                time.sleep(.05)
        thread.join(4)
        assert not thread.is_alive()
    assert closed_by(capsys) == who.removesuffix('_gone')


def test_a_long_quiet_wait_stays_connected(capsys, monkeypatch):
    from dashboard import mobile_voice
    assert mobile_voice.SILENT_SECONDS == 320 and mobile_voice.COCKPIT_SILENT_SECONDS > 1800
    monkeypatch.setattr(mobile_voice, 'SILENT_SECONDS', .5)
    monkeypatch.setattr(mobile_voice, 'COCKPIT_SILENT_SECONDS', 4)
    sound = bytes([130, 254]) + (641).to_bytes(2, 'big') + bytes(645)
    sent = cockpit_got = 0
    with tunnel() as (phone, cockpit, thread):
        # Only the microphone is heard, for three times the limit of the phone. Time it by
        # the clock: a short sleep can take several times longer on a busy machine.
        cockpit.settimeout(1)
        until = time.monotonic() + 3 * mobile_voice.SILENT_SECONDS
        while time.monotonic() < until:
            phone.sendall(sound)
            sent += len(sound)
            while cockpit_got < sent:
                data = cockpit.recv(65536)
                assert data, 'the voice ended while the microphone was heard'
                cockpit_got += len(data)
            time.sleep(.02)
        assert thread.is_alive() and cockpit_got == sent
        reply = bytes([129, 2]) + b'{}'
        cockpit.sendall(reply)
        phone.settimeout(1)
        assert phone.recv(100) == reply
        # A phone that is no longer heard still ends it.
        thread.join(2)
        assert not thread.is_alive()
    assert closed_by(capsys) == 'phone_silent'


def test_a_silent_cockpit_does_not_hold_the_phone_forever(capsys, monkeypatch):
    from dashboard import mobile_voice
    monkeypatch.setattr(mobile_voice, 'COCKPIT_SILENT_SECONDS', .5)
    with tunnel() as (_, _, thread):
        thread.join(3)
        assert not thread.is_alive()
    assert closed_by(capsys) == 'cockpit_silent'


def test_unread_replies_are_logged_outside_playback(capsys):
    from dashboard.mobile_voice import PLAYBACK_EVENTS, REPLY_EVENTS, upload

    def masked(data):
        return bytes([129, 128 + len(data)]) + bytes(4) + data

    class Upstream:
        def sendall(self, _):
            raise AssertionError('Diagnostics must stay on this machine')

    upload(io.BytesIO(masked(b'diag:prompt_missing') + masked(b'diag:prompt_missing') + masked(b'diag:unread_hidden')
                      + masked(b'diag:some reply text')), Upstream())
    lines = capsys.readouterr().err.splitlines()
    assert [line.split(' at=')[0] for line in lines[:2]] == ['[reader voice] prompt_missing', '[reader voice] unread_hidden']
    assert 'reply text' not in ''.join(lines)
    # A name the relay does not know ends the voice, so it must know all that the phone sends.
    mobile = Path(__file__).resolve().parents[1] / 'dashboard/mobile'
    voice = (mobile / 'reader_voice.js').read_text()
    calls = re.findall(r"\b(?:diagnostic|pause)\(s,([^;\n]*)|\blose\(([^;\n]*)", voice)
    names = {name for call in calls for name in re.findall(r"'([a-z]+(?:_[a-z]+)+)'", ''.join(call))}
    names |= set(re.findall(r"\blost:'([a-z_]+)'", (mobile / 'conversation.js').read_text()))
    ends = set(re.findall(r"\bclose\('[^']+','([a-z]+)'\)", voice)) | {'startup', 'idle', 'connection', 'mute', 'ended', 'hidden', 'page'}
    ends |= set(re.findall(r"\bstop\((?:why=)?'([a-z]+)'\)", (mobile / 'mobile.js').read_text()))
    assert {'target', 'recipient', 'cockpit', 'receive', 'reader', 'pane'} <= ends
    names |= {'closed_' + why for why in ends}
    assert len(names) > 20 and 'mode_change' in names
    known = {name.decode() for name in PLAYBACK_EVENTS | REPLY_EVENTS}
    assert names - known - {'barge_in', 'echo_resume'} == set()


@pytest.mark.parametrize('case', ['single', 'together', 'apart', 'scrolled', 'burst', 'notice', 'offline', 'noise', 'echo', 'question',
                                  'talking', 'recognition', 'interrupt', 'reread', 'whole',
                                  'hidden', 'flicking', 'waiting', 'network', 'unsent', 'blocked', 'voices', 'stays_closed', 'long',
                                  'language', 'hearing', 'joined', 'by_hand',
                                  'steer_before_reply', 'steer_two_waiting', 'steer_three_in_a_row',
                                  'steer_merged_prompt', 'steer_merged_then_third', 'steer_cut_first_no_repeat',
                                  'steer_second_missing_times_out', 'steer_heard_first_keeps_second',
                                  'normal_before_reply', 'steer_guards', 'volume', 'call_row', 'own_clock', 'closed_why', 'microphone', 'lost_recipient', 'unplugged', 'notices'])
def test_converse_reads_every_reply(case):
    if not shutil.which('node'):
        pytest.skip('Node required')
    result = subprocess.run(['node', str(Path(__file__).with_name('mobile_converse.mjs')), case],
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize('case', ['east', 'west', 'offline', 'stale', 'replaced', 'restarted', 'other-id'])
def test_peer_notification_keeps_only_the_same_live_call(case):
    _run_converse('notify-' + case, 'codex')
