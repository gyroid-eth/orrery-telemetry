"""Regression cases for Reader voice and the paired cockpit's real HTTP middleware."""
import asyncio
import http.client
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading

import pytest

from test_mobile_relay import serving
from test_mobile_voice import Gateway, HEADERS, HOST, OWNER, reader


def test_cockpit_voice_round_trip(tmp_path, monkeypatch):
    """Run with ORRERY_VOICE_BRIDGE_ROOT pointing at the paired bridge and its requirements installed."""
    bridge = os.environ.get('ORRERY_VOICE_BRIDGE_ROOT')
    if not bridge:
        pytest.skip('ORRERY_VOICE_BRIDGE_ROOT must point to the cockpit bridge')
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.syspath_prepend(bridge)
    from aiohttp import ClientSession
    from aiohttp.test_utils import TestServer
    import orrery_backend
    import voice_tts

    async def run():
        app = orrery_backend.create_app(port=0)
        # Avoid unrelated tmux discovery and catalog refresh. Retain the
        # actual routes, HTTP middleware, ticket, websocket and turn detector.
        app.cleanup_ctx.remove(orrery_backend.app_resources)
        spawn = asyncio.create_subprocess_exec

        async def model(*args, **kwargs):
            if 'launch' in args:
                code = """
import sys,json
print(json.dumps(dict(ready='CPU-Light')))
for line in sys.stdin.buffer:
    gen, length, language, voiced = line.split()
    assert int(voiced) == 10
    assert sys.stdin.buffer.read(int(length)).startswith(b'x' * 640)
    print(json.dumps(dict(generation=int(gen), text='Read the result.')))
"""
            else:
                assert any(str(arg).endswith('voice_tts.py') for arg in args)
                code = """print('{"tts":"ready","snapshot":[]}')"""
            return await spawn(sys.executable, '-u', '-c', code, **kwargs)

        spoken = []

        async def synthesize(root, cwd, snapshot, sentence, speaker):
            assert speaker == 'Preston'
            spoken.append(sentence)
            return b'RIFFtestWAVE'

        monkeypatch.setattr(asyncio, 'create_subprocess_exec', model)
        monkeypatch.setattr(voice_tts, 'synthesize', synthesize)
        async with TestServer(app, host='127.0.0.1') as cockpit, ClientSession() as phone:
            origin = str(cockpit.make_url('/')).rstrip('/')
            async with phone.post(cockpit.make_url('/voice/session'), headers={'Origin': origin}) as bad:
                assert bad.status == 415
            headers = {'Host': HOST, 'Origin': 'https://' + HOST, 'Tailscale-User-Login': OWNER}
            with serving(reader(cockpit.port)) as port:
                async with phone.get(f'http://127.0.0.1:{port}/view/voice/worklet.js', headers=headers) as js:
                    assert js.status == 200 and 'voice-capture' in await js.text()
                async with phone.ws_connect(f'http://127.0.0.1:{port}/view/voice/ws', headers=headers) as ws:
                    assert 'ready' in await ws.receive_json()
                    await ws.send_str('tts:on')
                    assert (await ws.receive_json())['tts'] == 'ready'
                    for _ in range(10):
                        await ws.send_bytes(b'\x01' + b'x' * 640)
                    for _ in range(80):
                        await ws.send_bytes(bytes(641))
                    assert (await ws.receive_json())['text'] == 'Read the result.'
                    await ws.send_str('playback')
                    sentences = ['一つ目です。', '二つ目です。', '三つ目です。']
                    await ws.send_str('tts:say:Preston:' + '\n'.join(sentences))
                    for _ in sentences:
                        assert await ws.receive_bytes() == (1).to_bytes(4, 'big') + b'RIFFtestWAVE'
                        await ws.send_str('tts:next')
                    assert await ws.receive_json() == {'tts': 'end', 'generation': 1}
                    assert spoken == sentences

    asyncio.run(asyncio.wait_for(run(), 12))


def test_revoke_idle_voice():
    revoked, disconnected = threading.Event(), threading.Event()

    class Idle(Gateway):
        def do_GET(self):
            try:
                super().do_GET()
            finally:
                disconnected.set()

    with ThreadingHTTPServer(('127.0.0.1', 0), Idle) as gateway, serving(gateway) as upstream:
        gateway.frames = []
        server = reader(upstream)
        server.mobile_can_send = lambda: not revoked.is_set()
        with serving(server) as port:
            conn = http.client.HTTPConnection('127.0.0.1', port, timeout=4)
            try:
                conn.request('GET', '/view/voice/ws', headers=HEADERS)
                with conn.getresponse() as response:
                    assert response.status == 101
                    stream = response.fp
                    assert stream.read(1) == b'\x81'
                    assert json.loads(stream.read(stream.read(1)[0]))['ready']
                    revoked.set()
                    assert disconnected.wait(3), 'gateway still connected without uplink'
                    assert stream.read(1) == b''
                    assert not gateway.frames
            finally:
                conn.close()


def node_case(case):
    if not shutil.which('node') or subprocess.call(['node', '-e', 'process.exit(typeof WebSocket==="function"?0:1)']):
        pytest.skip('Node with WebSocket required')
    with ThreadingHTTPServer(('127.0.0.1', 0), Gateway) as gateway, serving(gateway) as upstream:
        gateway.frames = []
        with serving(reader(upstream)) as port:
            subprocess.run(['node', str(Path(__file__).with_name('mobile_voice.mjs')), str(port), case],
                           timeout=10, check=True)


@pytest.mark.parametrize('transition', ['fold', 'compact'])
def test_hidden_composer_stops_voice(transition):
    node_case(transition)


@pytest.mark.parametrize('mode', ['record', 'record-dictation'])
def test_reading_another_conversation_stops_voice(mode):
    node_case(mode)


def test_older_pages_never_supply_voice_reply():
    node_case('older')


def test_late_prepare_after_dictation():
    node_case('prepare')


def test_other_device_before_commit():
    node_case('race')


@pytest.mark.parametrize('case', ['empty', 'undated', 'no-clock', 'missing', 'no-zone'])
def test_manual_reply_playback(case):
    node_case(case)


@pytest.mark.parametrize('sent', ['commit', 'queue'])
def test_commit_clock_at_destination(sent):
    import time

    server = reader(1)
    observed = []

    def commit(operation, payload, **kwargs):
        observed.append(time.time_ns() // 1_000_000)
        assert operation == sent
        return {'state': 'accepted'}

    server.mobile_input.call = commit
    with serving(server) as port:
        conn = http.client.HTTPConnection('127.0.0.1', port, timeout=4)
        try:
            start = time.time_ns() // 1_000_000
            body = (dict(intent='b'*64, confirmation='c'*64) if sent == 'commit' else
                    dict(action='queue', text='Look at this', choice='b'*64, revision='c'*64))
            conn.request('POST', '/view/terminal/' + sent, json.dumps(dict(epoch='a'*32, **body)),
                         {'Host': HOST, 'Origin': 'https://' + HOST,
                          'Tailscale-User-Login': OWNER, 'Content-Type': 'application/json'})
            with conn.getresponse() as response:
                assert response.status == 200
                assert start <= json.loads(response.read())['commit_received_ms'] <= observed[0]
        finally:
            conn.close()


def test_revoke_during_ticket():
    issuing, revoked, upgraded = threading.Event(), threading.Event(), threading.Event()
    received = []

    class Delayed(Gateway):
        def do_POST(self):
            issuing.set()
            assert revoked.wait(3)
            super().do_POST()

        def do_GET(self):
            self.send_response(101)
            self.send_header('Upgrade', 'websocket')
            self.send_header('Connection', 'Upgrade')
            self.send_header('Sec-WebSocket-Accept', 's3pPLMBiTxaQ9kYGzzhZRbK+xOo=')
            self.end_headers()
            self.close_connection = True
            self.connection.settimeout(3)
            received.append(self.rfile.read(1))
            upgraded.set()

    with ThreadingHTTPServer(('127.0.0.1', 0), Delayed) as gateway, serving(gateway) as upstream:
        server = reader(upstream)
        server.mobile_can_send = lambda: not revoked.is_set()
        with serving(server) as port:
            conn = http.client.HTTPConnection('127.0.0.1', port, timeout=4)
            try:
                conn.request('GET', '/view/voice/ws', headers=HEADERS)
                assert issuing.wait(3)
                revoked.set()
                with conn.getresponse() as response:
                    assert response.status == 404
                    assert upgraded.wait(3)
                    assert received == [b'']
            finally:
                conn.close()


@pytest.mark.parametrize('case,reason', [('echo', 'echo_resume'), ('confirmed', 'barge_in')])
def test_second_clip_interruption(case, reason, capsys):
    node_case(case)
    lines = capsys.readouterr().err.splitlines()
    lines = [line.split(' at=')[0] for line in lines]
    assert f'[reader voice] {reason} peak_rms=0.0625' in lines
    assert not any('Offline' in line or 'Check' in line for line in lines)
    if case == 'echo':
        assert '[reader voice] playback_end' in lines
