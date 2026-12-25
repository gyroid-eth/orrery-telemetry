"""Real two-component test: ended-agent sticker PDF/video across cockpit + mobile relay + peer-relay."""
from __future__ import annotations

import asyncio
import http.client
import json
import os
from pathlib import Path
import sys
import threading

import pytest


def test_ended_sticker_pdf_and_video_real_cockpit_and_relay(tmp_path):
    cockpit_root = Path(os.environ.get('ORRERY_COCKPIT_ROOT') or Path(__file__).resolve().parents[1] / '_c')
    cockpit_bridge = cockpit_root / 'bridge'
    if not (cockpit_bridge / 'orrery_backend.py').is_file():
        pytest.skip('cockpit bridge not available (set ORRERY_COCKPIT_ROOT)')
    pytest.importorskip('aiohttp')
    from aiohttp import web

    if str(cockpit_bridge) not in sys.path:
        sys.path.insert(0, str(cockpit_bridge))
    import orrery_backend as backend
    from conversation_preview import MAX_PDF, ReferenceStore
    from dashboard import mobile_history as mh, mobile_relay as mr

    pdf_path = tmp_path / 'ended-e2e.pdf'
    pdf_bytes = b'%PDF-1.4\n%\xe2\xe3\xcf\xd3\n' + b'A' * 2048 + b'\n%%EOF\n'
    pdf_path.write_bytes(pdf_bytes)
    video_path = tmp_path / 'ended-e2e.mp4'
    video_bytes = b'\x00\x00\x00\x18ftypmp42' + b'B' * 128
    video_path.write_bytes(video_bytes)
    huge_pdf_path = tmp_path / 'ended-huge.pdf'
    huge_pdf_path.write_bytes(b'%PDF-1.4\n' + b'0' * (MAX_PDF - 8))

    store = ReferenceStore(workspace_roots=[tmp_path])

    async def no_live_row(request, name):
        raise backend.HistoryUnavailable('agent_unavailable')

    orig_bound = backend.conversation_bound_row
    backend.conversation_bound_row = no_live_row
    app = web.Application(middlewares=[backend.own_page_only, backend.json_writes_only])
    app[backend.CONVERSATION_REFERENCES_KEY] = store
    app.router.add_post('/telemetry/conversation/path-image', backend.preview_clicked_path)
    app.router.add_get('/telemetry/conversation/markdown-media', backend.preview_markdown_media)

    cockpit_ready = threading.Event()
    cockpit_stop = threading.Event()
    cockpit_port = [0]

    def run_cockpit():
        async def main():
            runner = web.AppRunner(app)
            await runner.setup()
            site = web.TCPSite(runner, '127.0.0.1', 0)
            await site.start()
            cockpit_port[0] = site._server.sockets[0].getsockname()[1]
            cockpit_ready.set()
            while not cockpit_stop.is_set():
                await asyncio.sleep(0.05)
            await runner.cleanup()
        asyncio.run(main())

    t = threading.Thread(target=run_cockpit, daemon=True)
    t.start()
    assert cockpit_ready.wait(5)

    try:
        ledger = {'kp': str(pdf_path), 'kv': str(video_path), 'kh': str(huge_pdf_path)}
        history = mh.HistoryClient(cockpit_port[0])
        history.sticker_file = ledger.get

        class FakeStore:
            def known_agent(self, w, n):
                return n == 'EndedAgent'

            def snapshot(self, w):
                return {}

        cfg = mr.Config('owner@example.test', 'https://viewer.example.ts.net:9443',
                        cockpit_port=cockpit_port[0], history_enabled=True, phone_policy_reviewed=True)
        relay = mr.make_server(cfg, store=FakeStore(), history_client=history, test_port=0)
        relay.ensure_known_name = lambda n: n == 'EndedAgent'

        # Route /view/peer-relay/lab/... through the same relay handler (matching peer PC & Mac cockpit).
        def peer_relay_call(method, machine, target, req_headers=None, body=None, timeout=None):
            con = http.client.HTTPConnection('127.0.0.1', relay.server_address[1], timeout=5)
            hdrs = {'Host': 'viewer.example.ts.net:9443', 'Tailscale-User-Login': 'owner@example.test'}
            if req_headers:
                hdrs.update(req_headers)
            con.request(method, target, body=body, headers=hdrs)
            resp = con.getresponse()
            raw = resp.read()
            extra = [(k, v) for k, v in resp.getheaders()
                     if k.lower() in ('accept-ranges', 'content-range', 'content-disposition')]
            ct = resp.getheader('Content-Type', 'application/octet-stream')
            cl = resp.getheader('Content-Length')
            con.close()
            return resp.status, ct, raw, extra, cl

        relay.mobile_upstream.peer_relay = peer_relay_call
        rt = threading.Thread(target=relay.serve_forever, daemon=True)
        rt.start()
        try:
            def rget(path, extra_headers=None):
                con = http.client.HTTPConnection('127.0.0.1', relay.server_address[1], timeout=5)
                hdrs = {'Host': 'viewer.example.ts.net:9443', 'Tailscale-User-Login': 'owner@example.test'}
                if extra_headers:
                    hdrs.update(extra_headers)
                con.request('GET', path, headers=hdrs)
                resp = con.getresponse()
                data = resp.read()
                con.close()
                return resp.status, resp.getheader('Content-Type'), data

            for prefix in ('', '/view/peer-relay/lab'):
                for key, expected_kind, expected_mime, expected_bytes in (
                    ('kp', 'pdf', 'application/pdf', pdf_bytes),
                    ('kv', 'video', 'video/mp4', video_bytes),
                ):
                    ref = history.sticker_ref('EndedAgent', key)
                    st, _, body = rget(f'{prefix}/view/conversation/preview?name=EndedAgent&ref={ref}')
                    assert st == 200, (prefix, key, body)
                    meta = json.loads(body)
                    assert meta['ok'] is True and meta['kind'] == expected_kind and meta['mime'] == expected_mime
                    media_url = f"{prefix}/view/conversation/document-media?name=EndedAgent&ref={meta['media_ref']}"
                    st, ct, raw = rget(media_url)
                    assert st == 200 and ct.startswith(expected_mime) and raw == expected_bytes
                    st, ct, raw = rget(media_url, {'Range': 'bytes=0-15'})
                    assert st == 206 and ct.startswith(expected_mime) and raw == expected_bytes[:16]

                    # Closing the sticker revokes BOTH plain GET and continuation Range immediately.
                    saved = ledger.pop(key)
                    st, _, _ = rget(media_url)
                    assert st == 410
                    st, _, _ = rget(media_url, {'Range': 'bytes=16-31'})
                    assert st == 410
                    ledger[key] = saved

                # >16 MiB PDF stays denied through the full stack.
                huge_ref = history.sticker_ref('EndedAgent', 'kh')
                st, _, body = rget(f'{prefix}/view/conversation/preview?name=EndedAgent&ref={huge_ref}')
                assert json.loads(body) == {'ok': False, 'error': 'preview_too_large'}
        finally:
            relay.shutdown()
            relay.server_close()
            rt.join(timeout=2)
    finally:
        backend.conversation_bound_row = orig_bound
        cockpit_stop.set()
        t.join(timeout=3)
