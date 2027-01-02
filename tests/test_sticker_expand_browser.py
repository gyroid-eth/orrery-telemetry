"""Real paired relays and a signed sticker lookup, with an isolated phone terminal."""
import base64
import io
import json
import os
import shutil
from pathlib import Path
import sqlite3
import subprocess
import threading
import time

import pytest

from mobile_reader_browser import phone
from dashboard import server, mobile_relay as relay
from test_sticker_file import make_ledger, add
from test_mobile_history import Store, serving
from test_mobile_measure import plate
import test_peer_relay_bridge as peers


@pytest.mark.parametrize('phone', [{'block_quota': True}], indirect=True)
def test_expanded_video_notes_above_keyboard(phone, tmp_path):
    from test_sticker_file_browser import open_deck, tap_file
    bridge = os.getenv('VISUAL_BRIDGE')
    if not bridge or not shutil.which('ffmpeg'):
        pytest.skip('VISUAL_BRIDGE and ffmpeg required')
    client, js, wait, state = phone
    clip = tmp_path/'sample.webm'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=320x180:rate=10:duration=6',
                    '-c:v', 'libvpx', '-threads', '1', '-deadline', 'realtime', str(clip)], check=True)
    identity = dict(mail_instance_id='c'*32, mail_agent_id=1)
    state.update(live_identity=identity, images=True, files=True, silent_video=clip.read_bytes(),
                 file_preview=dict(ok=True, document_path='/work/sample.webm', ref='e'*32, **identity),
                 visual_assets={'/view/visual/'+p.name:p.read_bytes() for p in Path(bridge).glob('conversation_*.js')})
    client.call('Emulation.setTouchEmulationEnabled', enabled=True)
    open_deck(js, wait, clip.name, dict(ok=True, label=clip.name, expand='d'*32, kind='video',
                                        mime='video/webm', media_ref='a'*32))
    tap_file(client, js)
    wait("document.querySelector('.sticker-file video')?.readyState>=2")
    tap_file(client, js, '.sticker-expand')
    js("""window.q=s=>document.querySelector('.sticker-preview iframe')?.contentDocument?.querySelector(s)""")
    wait("q('.conversation-video-range')?.offsetWidth && q('video').readyState>=2 && !!q('.doc-comment-popover')")
    wait("!document.querySelector('.sticker-preview').getAnimations().length")

    def gesture(selector, *fractions):
        x, y, width = js("(()=>{const r=q("+repr(selector)+").getBoundingClientRect();return [r.x,r.y+r.height/2,r.width]})()")
        for i, fraction in enumerate(fractions or [.5]):
            client.call('Input.dispatchTouchEvent', type='touchMove' if i else 'touchStart',
                        touchPoints=[dict(id=1,x=x+fraction*width,y=y)])
        client.call('Input.dispatchTouchEvent', type='touchEnd', touchPoints=[])

    gesture('.conversation-preview-add-video-note')
    wait("q('.doc-region-layer.is-active')?.offsetWidth")
    gesture('.conversation-video-from')
    wait("q('video').offsetWidth>0")
    gesture('.conversation-video-range', .6)
    wait("!q('.conversation-video-to').disabled")
    gesture('.conversation-video-to')
    wait("q('.conversation-video-end').offsetWidth>0")
    before=js("q('.conversation-video-end').title")
    gesture('.conversation-preview-add-video-note')
    wait("q('.doc-region-layer.is-active')?.offsetWidth")
    x,y=js("""(()=>{const r=q('.conversation-video-end').getBoundingClientRect();return [r.x+22,r.y+22]})()""")
    client.call('Input.dispatchTouchEvent',type='touchStart',touchPoints=[dict(x=x,y=y,id=1)])
    wait("q('.conversation-video-bubble').textContent.includes('0.1s')")
    client.call('Input.dispatchTouchEvent',type='touchMove',touchPoints=[dict(x=x-60,y=y,id=1)])
    client.call('Input.dispatchTouchEvent',type='touchEnd',touchPoints=[])
    wait("q('.doc-region-layer.is-active')?.offsetWidth&&!q('.conversation-preview-add-video-note').disabled")
    after=js("q('.conversation-video-end').title")
    end=float(after.split()[-1][:-1])
    assert float(before.split()[-1][:-1])-end==pytest.approx(.5)
    assert end-.01 < js("q('video').currentTime") < end
    gesture('.conversation-preview-add-video-note')
    wait("q('video').offsetWidth>0")
    gesture('.doc-comment-input')
    wait("q('.doc-comment-input').ownerDocument.activeElement===q('.doc-comment-input')")
    js("""Object.defineProperty(visualViewport,'height',{value:460,configurable:true});
          visualViewport.dispatchEvent(new Event('resize'))""")
    wait("q('.doc-comment-popover').getBoundingClientRect().bottom<=460 && q('.doc-comment-input').offsetWidth")
    js("delete visualViewport.height;visualViewport.dispatchEvent(new Event('resize'))")
    wait("q('.doc-comment-popover').getBoundingClientRect().bottom>460")
    gesture('.doc-comment-close-x')
    wait("!q('.video-comment[data-editing]')")
    # No presented frame: never attach the wrong frame or leave controls inert.
    js("q('video').requestVideoFrameCallback=()=>0;q('video').currentTime=5")
    wait("!q('video').seeking && q('video').readyState>=2")
    # Drain the callback registered before the stub was installed.
    js("new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve(true))))")
    gesture('.conversation-preview-add-video-note')
    wait("q('.pin-warning[role=status]')?.textContent.includes('Frame unavailable')")
    assert js("!q('.conversation-video-tools').inert && !q('.conversation-preview-add-video-note').disabled")


@pytest.fixture
def paired(tmp_path, monkeypatch, request):
    bridge = os.getenv('VISUAL_BRIDGE')
    python = os.getenv('COCKPIT_PYTHON')
    if not bridge or not python:
        pytest.skip('VISUAL_BRIDGE and COCKPIT_PYTHON required')
    path = tmp_path/'fixture.db'
    monkeypatch.setenv('AGENTSTACK_HOME', str(tmp_path/'stack'))
    monkeypatch.setattr(server, 'DB_PATH', str(path))
    actor = make_ledger(path)
    actor.name = 'SampleAgent'
    with sqlite3.connect(path) as db:
        db.execute("UPDATE agents SET name=?", (actor.name,))
        db.execute("UPDATE mail_instances SET instance_id=?", ('c'*32,))
    from dashboard import mobile_stickers
    from test_mobile_preview import png
    now = [100]
    monkeypatch.setattr(mobile_stickers, '_clock', lambda: now[0], raising=False)
    model = tmp_path/getattr(request, 'param', 'plate.obj')
    model.write_bytes(png(640,560) if model.suffix=='.png' else plate())
    add(path, actor, model)
    from _dashboard_http_fixture import dashboard_http_fixture
    with serving(dashboard_http_fixture(server)) as dash:
        process = subprocess.Popen([python, '-B', '-c', """
import asyncio, sys
from aiohttp import web, ClientSession
import orrery_backend as backend
import conversation_preview as preview
async def start():
    backend.DASHBOARD_URL='http://127.0.0.1:'+sys.argv[1]
    async with ClientSession() as session:
        app=web.Application()
        app[backend.HTTP_SESSION_KEY]=session
        app[backend.CONVERSATION_REFERENCES_KEY]=preview.ReferenceStore()
        app.router.add_post('/telemetry/conversation/path-image',backend.preview_clicked_path)
        async def recipient(request, name):
            assert name=='SampleAgent'
            return {}
        backend.phone_document_row=recipient
        app.router.add_post('/telemetry/conversation/image-region',backend.preview_image_region)
        runner=web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner,'127.0.0.1',0).start()
        print(runner.addresses[0][1],flush=True)
        await asyncio.to_thread(sys.stdin.read)
        await runner.cleanup()
asyncio.run(start())
""", str(dash)], cwd=bridge, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
            env={**os.environ, 'PYTHONPATH':bridge})
        try:
            cockpit = int(process.stdout.readline())
            def remote(**opts):
                config = relay.Config(opts['expected_login'], opts['expected_origin'], upstream_port=dash,
                                      input_enabled=True, history_enabled=True, phone_policy_reviewed=True, cockpit_port=cockpit)
                remote = relay.make_server(config, test_port=0)
                remote.mobile_store = Store([actor.name])
                threading.Thread(target=remote.serve_forever, daemon=True).start()
                return remote, []
            monkeypatch.setattr(peers, '_start_mock_mobile_relay', remote)
            stack = peers._make_bridge_stack(tmp_path, monkeypatch)
            try:
                config = relay.Config('owner@example.test','https://phone.example.ts.net',
                                      upstream_port=stack['dash_httpd'].server_port, cockpit_port=cockpit,
                                      input_enabled=True, history_enabled=True, phone_policy_reviewed=True)
                with serving(relay.make_server(config, test_port=0)) as port:
                    def fetch(url, payload=None):
                        if url.endswith('/stickers/reply'):
                            with sqlite3.connect(path) as db:
                                assert db.execute("UPDATE sticker_requests SET state='replied',revision=revision+1 WHERE handle=?",
                                                  (payload['key'],)).rowcount == 1
                            now[0] += 901
                            return 200, dict(status=200)
                        if payload:
                            status, _, body = peers._http_req(port, 'POST', url, body=json.dumps(payload).encode(), headers={
                                'Host':'phone.example.ts.net','Tailscale-User-Login':config.owner_login,'Origin':config.public_origin})
                            return status, body
                        if url == '/view/stickers':
                            return 200, dict(status=200, items=[], count=0, revision=0)
                        status, _, body = peers._http_req(port, 'GET', url, headers={
                            'Host':'phone.example.ts.net','Tailscale-User-Login':config.owner_login})
                        return status, body
                    fetch.image = model.suffix=='.png'
                    yield fetch
            finally:
                peers._teardown_bridge_stack(stack)
        finally:
            process.communicate(timeout=10)


def test_paired_transport(paired):
    prefix = '/view/peer-relay/node-b/view/'
    status, body = paired(prefix+'stickers')
    assert status == 200, body
    row = json.loads(body)['items'][0]
    preview = prefix+'conversation/preview?name=SampleAgent&ref='
    status, body = paired(preview+row['file']['ref'])
    assert status == 200 and json.loads(body).get('kind') == 'mesh', body[:200]
    status, body = paired(preview+json.loads(body)['expand'])
    assert status == 200 and json.loads(body)['mail_agent_id'] == 1, body
    status, body = paired(preview+json.loads(body)['ref'])
    assert status == 200 and json.loads(body)['document_path'].endswith('/plate.obj')


@pytest.mark.parametrize('phone', [{'block_quota':True}], indirect=True)
@pytest.mark.parametrize('paired,reply_first,width', [
    ('plate.obj', False, 390), ('plate.obj', True, 390), ('chart.png', True, 390),
    ('chart.png', False, 390), ('chart.png', False, 820),
], indirect=['paired'])
def test_paired_touch(phone, paired, reply_first, width):
    from PIL import Image
    from test_mobile_ink import take
    import math
    client, js, wait, state = phone
    bridge = Path(os.environ['VISUAL_BRIDGE'])
    identity = dict(mail_instance_id='c'*32, mail_agent_id=1)
    peer = dict(identity, name='SampleAgent', isLocal=False, machine_slug='node-b',
                shareable=True, presence_observed=True, act_state='idle')
    state.update(reader_peer='node-b', live_identity=identity, images=True, files=True,
                 sticker_transport=paired, peer_snapshot=dict(agents=[peer], machines=[], configured=True, version=1, messages=[]),
                 visual_assets={'/view/visual/'+p.name:p.read_bytes() for p in bridge.glob('conversation_*.js')})
    client.call('Emulation.setTouchEmulationEnabled', enabled=True)
    client.call('Emulation.setDeviceMetricsOverride',width=width,
                height=1180 if width==820 else 844,deviceScaleFactor=1,mobile=True)
    js("""window.remoteAgent=""" + json.dumps(peer) + """;
        window.query=s=>document.querySelector(s);
        const target=OrreryMobileProfile.target;
        OrreryMobileProfile.target=n=>n.endsWith('@node-b')?({agent:remoteAgent,isRemote:true,baseName:'SampleAgent',
          machine:{slug:'node-b',name:'Studio'},relayPrefix:'/view/peer-relay/node-b'}):target(n);
        OrreryMobileProfile.agent=()=>remoteAgent;
        const text=query('#terminal-text');text.value='Original Reader draft';text.dispatchEvent(new Event('input'));
        window.frameDoc=()=>query('.sticker-preview iframe')?.contentDocument;
        window.q=s=>frameDoc()?.querySelector(s);
        OrreryStickers.observe({revision:1,count:1},'node-b');
        query('[title="Open stickers"]').click()""")
    def check(expr):
        try:
            wait(expr, 12)
        except AssertionError:
            pytest.fail(str((expr,js("[query('.sticker-deck')?.innerText,query('.sticker-preview')?.innerText,frameDoc()?.body.innerText]"),
                             state['get_calls'][-12:],state.get('post_paths'))))
    def tap(selector, outer=False):
        find='query' if outer else 'q'
        check(f"{find}({selector!r})?.offsetWidth")
        x,y=js(f"(()=>{{const r={find}({selector!r}).getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2]}})()")
        client.call('Input.dispatchTouchEvent',type='touchStart',touchPoints=[dict(x=x,y=y,id=1)])
        client.call('Input.dispatchTouchEvent',type='touchEnd',touchPoints=[])
        time.sleep(.15)
    output=os.getenv('STICKER_SCREENSHOT')
    shots=[]
    def snap():
        if not output or reply_first:
            return
        time.sleep(.4)
        shots.append(Image.open(io.BytesIO(base64.b64decode(client.call('Page.captureScreenshot', format='png')['data']))))
        board=Image.new('RGB',(390*len(shots),844))
        for i,shot in enumerate(shots):
            board.paste(shot,(390*i,0))
        board.save(output,quality=94)
    check("query('.sticker-file-toggle')&&query('.sticker-deck').getAnimations().length===0")
    js("(()=>{const i=query('.sticker-field input');i.value='Reviewing the plate';i.oninput()})()")
    tap('.sticker-file-toggle',True)
    check("query('.sticker-file img')?.naturalWidth>0" if paired.image else "query('.sticker-file .mesh-view canvas')?.width>0")
    snap()
    tap('.sticker-expand',True)
    check("q('.conversation-preview-image')?.naturalWidth>0&&!!q('#terminal-text:enabled')" if paired.image
          else "q('.mesh-hole')?.offsetWidth&&q('#terminal-text:enabled')")
    snap()
    tap('.conversation-preview-frame' if paired.image else '.conversation-preview-add-mesh-note')
    take(lambda e:js(e.replace('document.querySelector','q')),lambda e:check(e.replace('document.querySelector','q')),tap,'Loop')
    check("q('.conversation-ink-layer.drawing')?.offsetWidth")
    x,y,w,h=js("(()=>{const r=q('.conversation-ink-layer').getBoundingClientRect();return [r.x,r.y,r.width,r.height]})()")
    for j in range(34):
        angle=math.tau*j/32
        client.call('Input.dispatchTouchEvent',type='touchStart' if not j else 'touchEnd' if j==33 else 'touchMove',
                    touchPoints=[] if j==33 else [dict(x=x+w*(.5+.17*math.cos(angle)),y=y+h*.48+w*.17*math.sin(angle))])
    check("frameDoc().activeElement?.classList.contains('doc-comment-input')")
    client.call('Input.insertText',text='Check bore')
    snap()
    js("q('.doc-comment-close-x').click()")
    check("!!q('.conversation-ink-layer button')")
    if width == 820:
        js("frameDoc().documentElement.dataset.colorTheme='light'")
    check("q('.sticker-return-draft')?.offsetHeight>=44")
    assert js("frameDoc().documentElement.scrollWidth<=frameDoc().documentElement.clientWidth")
    if reply_first:
        tap('.conversation-preview-close')
        check("!!q('.pin-line')&&!!q('#terminal-review:enabled')")
        tap('.terminal-close')
        check("!query('.sticker-preview')")
        js("query('[title=\"Send reply\"]').click()")
        check("!query('.sticker-deck[open]')")
        js("OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent@node-b',remoteAgent)")
        check("!!query('.pin-line')&&!!query('#terminal-review:enabled')")
        tap('#terminal-review',True)
        if paired.image:
            # After the separate sticker reply the crop grant is no longer live.
            check("query('.pin-card .doc-comment-status')?.textContent.includes('Sticker closed or changed')")
            assert not any(path.endswith('/commit') for path in state['post_paths'])
            assert 'Check bore' in js("localStorage.getItem(OrreryMobileTerminal.pinKey())")
            return
        check("!!query('.reader-receipt.accepted')")
        assert 'Check bore' in state['draft'], js("query('.pin-card .doc-comment-status')?.textContent")
        assert '/view/peer-relay/node-b/view/terminal/commit' in state['post_paths']
        return
    if paired.image:
        tap('.sticker-return-draft' if width == 820 else '.conversation-preview-close')
        check("!!q('.pin-line')&&!!q('#terminal-review:enabled')")
        tap('#terminal-review')
        check("!!q('.reader-receipt.accepted')")
        assert 'Check bore' in state['draft']
        assert '/view/peer-relay/node-b/view/terminal/commit' in state['post_paths']
        return
    tap('.doc-comment-badge')
    tap('.doc-comment-sheet-actions .is-primary')
    check("!!q('.pin-line')")
    # A model still needs a version check. A failed read must retain the pin.
    check("!!q('#terminal-review:enabled')")
    js("""window.savedRequest=frameDoc().defaultView.fetch;
        frameDoc().defaultView.fetch=(url,...args)=>String(url).includes('/conversation/preview?')
          ?Promise.resolve(new Response('{}',{status:410})):savedRequest(url,...args)""")
    tap('#terminal-review')
    check("q('.pin-card .doc-comment-status')?.textContent.includes('Model changed or unavailable')")
    assert not any(path.endswith('/commit') for path in state['post_paths'])
    js("frameDoc().defaultView.fetch=savedRequest")
    tap('#terminal-review')
    check("!!q('.reader-receipt.accepted')")
    assert 'Check bore' in state['draft']
    assert '/view/peer-relay/node-b/view/terminal/commit' in state['post_paths']
    js("query('#mobile-theme').click();history.back()")
    check("!query('.sticker-preview')&&!!query('.sticker-deck[open]')")
    snap()
    assert js("query('.sticker-field input').value") == 'Reviewing the plate'
    assert js("query('#terminal-text').value") == 'Original Reader draft'
