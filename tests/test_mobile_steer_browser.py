"""Exercise the touch composer against an isolated reader."""
import os
from pathlib import Path

import pytest

from mobile_reader_browser import phone, serve_reader, wait_until  # noqa: F401
from test_mobile_ios_reader import webkit  # noqa: F401
from test_mobile_multiple_images import select as select_images
from test_mobile_reference_reply import draft as fill, setup, stage


TOGGLE = "document.querySelector('.terminal-options-toggle')"
MENU = "document.querySelector('#terminal-send-menu')"
QUEUE = f"{MENU}.querySelector('button:first-child')"
CURRENT = f"{MENU}.querySelector('button:nth-child(2)')"
# The menu appears with the draft; the actions wait for the pane's first preview.
READY = f"{TOGGLE}?.hidden === false && !document.querySelector('#terminal-review').disabled"


@pytest.mark.parametrize('support,harness', [(True, 'codex'), (False, 'codex'), (True, 'claude')])
def test_mobile_promotes_only_the_verified_native_queue_tail(webkit, support, harness):
    with serve_reader(dict(steer=True, native_queue=support)) as (url, state):
        state['snapshot']['agents'][0]['harness'] = harness
        context = webkit.new_context(viewport={'width': 390, 'height': 844}, is_mobile=True, has_touch=True)
        context.set_default_timeout(8000)
        try:
            page = context.new_page()
            page.goto(url)
            wait_until(page, 'OrreryMobileTerminal?.inputAvailable()')
            page.evaluate("OrreryMobileTerminal.open('SampleAgent')")
            promote = page.get_by_role('button', name='Send queued message to the current turn')
            active = support and harness == 'codex'
            for draft in ('First follow-up', 'Latest follow-up') if active else ('First follow-up',):
                page.locator('#terminal-text').fill(draft)
                page.locator('#terminal-review').tap()
                page.locator('.reader-receipt.accepted').wait_for()
                assert page.locator('.conversation-pending').last.inner_text().find(draft) >= 0
                if active:
                    promote.wait_for()
                    assert promote.count() == 1
                    bubble = page.locator('.conversation-pending').filter(has=promote)
                    assert draft in bubble.inner_text()
            if not active:
                assert not promote.is_visible()
                assert sum(op == 'commit' for op, _ in state['calls']) == 1
                assert not any(op == 'queue' and body.get('action') == 'promote' for op, body in state['calls'])
                return
            # WebKit derives the width from float edges, so 44px can read 43.99998.
            assert round(promote.bounding_box()['width'], 3) >= 44
            promote.tap()
            page.get_by_text('Sent to the current turn', exact=True).wait_for()
            promote.wait_for(state='hidden')
            actions = [(body['action'], body.get('text')) for op, body in state['calls'] if op == 'queue']
            assert [(action, text) for action, text in actions if action in ('queue', 'promote')] == [
                ('queue', 'First follow-up'), ('queue', 'Latest follow-up'), ('promote', 'Latest follow-up'),
            ]
            assert not any(op == 'commit' for op, _ in state['calls'])
        finally:
            context.close()


@pytest.mark.parametrize('phone', [dict(steer=True, native_queue=True, native_queue_outcome='refused',
                                      queue_error='editor-not-empty')], indirect=True)
@pytest.mark.parametrize('harness', ['codex', 'dsh', 'antigravity'])
def test_mobile_queue_refusal_explains_draft_and_keeps_text(phone, harness):
    _, js, wait, state = phone
    state['snapshot']['agents'][0]['harness'] = harness
    js('OrreryMobileAgents.refresh()')
    fill(js, 'Queue once.')
    wait(READY)
    js("document.querySelector('#terminal-review').click()")
    assert js("!document.querySelector('.terminal-confirm')")
    wait("document.querySelector('.reader-receipt.refused')?.textContent.includes('already contains a draft')")
    assert js("document.querySelector('#terminal-text').value") == 'Queue once.'
    assert [op for op, body in state['calls'] if op == 'commit' or
            op == 'queue' and body['action'] == 'queue'] == ['queue']


@pytest.mark.parametrize('phone', [dict(steer=True, native_queue=True, native_queue_outcome='unknown')], indirect=True)
def test_mobile_queue_unknown_leaves_no_commit_to_retry(phone):
    _, js, wait, state = phone
    state['snapshot']['agents'][0]['harness'] = 'codex'
    js('OrreryMobileAgents.refresh()')
    fill(js, 'Queue once.')
    wait(READY)
    # With no attachment menu the idle mic must remain accessible.
    assert js("!!document.querySelector('.reader-input-row .voice-mic button').offsetWidth")
    js("const send = document.querySelector('#terminal-review'); send.click(); send.click()")
    wait("document.querySelector('.reader-receipt.unknown') !== null")
    assert js("!document.querySelector('.reader-receipt button, .conversation-queue-promote')")
    assert [body['text'] for op, body in state['calls'] if op == 'queue' and body['action'] == 'queue'] == ['Queue once.']
    assert not any(op in ('commit', 'status') for op, _ in state['calls'])


@pytest.mark.parametrize('phone', [dict(steer=True, images=True, commit_state='unknown',
                                      receipt_state='unknown')], indirect=True)
@pytest.mark.parametrize('outcome', ['accepted', 'refused'])
def test_expanded_steer_checks_before_restoring(phone, outcome):
    _, js, wait, state = setup(phone)
    state['snapshot']['agents'][0]['harness'] = 'codex'
    js('OrreryMobileAgents.refresh()')
    wait("document.querySelector('#terminal-image-file:enabled') !== null")
    select_images(js, 1)
    wait("!!document.querySelector('.reader-image-remove')")
    fill(js, 'Check this')
    wait(READY)
    js("window.urls=0;const orig=URL.createObjectURL;URL.createObjectURL=(...a)=>{urls++;return orig(...a)}")
    js(f"{TOGGLE}.click();{CURRENT}.click()")
    wait("!!document.querySelector('.reader-receipt.unknown')")
    check = "document.querySelector('.reader-receipt button').click()"
    initial = js('urls')
    js("window.firstCheck=document.querySelector('.reader-receipt');"+check)
    wait("!firstCheck.isConnected && !!document.querySelector('#terminal-text:read-only') && !document.querySelector('.reader-image-remove')")
    assert js('urls') == initial
    wait("!!document.querySelector('.reader-receipt.unknown button:enabled')")
    state['receipt_state'] = outcome
    js(check)
    wait(f"!!document.querySelector('.reader-receipt.{outcome}')")
    assert js("document.querySelector('#terminal-text').value") == ('Check this' if outcome=='refused' else '')
    assert js("!!document.querySelector('.reader-image-remove')") == (outcome=='refused')
    assert sum(op=='commit' for op,_ in state['calls']) == 1


@pytest.mark.parametrize('phone', [dict(steer=True, commit_state='refused',
                                      commit_error='steer-unavailable')], indirect=True)
def test_old_peer_queue_not_dispatched(phone):
    _, js, wait, state = phone
    state['snapshot']['agents'][0]['harness'] = 'codex'
    js('OrreryMobileAgents.refresh()')
    fill(js, 'Keep me')
    wait(READY)
    js(f"{TOGGLE}.click();{CURRENT}.click()")
    wait("!!document.querySelector('.reader-receipt.refused')")
    assert [b['action'] for op,b in state['calls'] if op=='queue'] == ['capability']
    assert js("document.querySelector('#terminal-text').value") == 'Keep me'


def assert_steer_disabled(js, reason, *, queue_enabled):
    assert js(f"!{TOGGLE}.hidden && !{MENU}.hidden")
    assert js(f"!{QUEUE}.disabled") is queue_enabled
    assert js(f"""(() => {{
        const action = {CURRENT}, reason = document.getElementById(action.getAttribute('aria-describedby'));
        return action.disabled && reason?.getClientRects().length && action.title === reason.textContent
            ? reason.textContent : '';
    }})()""") == reason
    js(f"{CURRENT}.click()")
    assert js(f"!{MENU}.hidden")


@pytest.mark.parametrize('phone', [dict(steer=True, native_queue=True, commit_state='refused',
                                      commit_error='steer-unavailable')], indirect=True)
@pytest.mark.parametrize('outcome', ['accepted','unknown','drafted'])
def test_mobile_steer_queues_once_and_promotes(phone, outcome):
    _, js, wait, state = phone
    state['snapshot']['agents'][0]['harness'] = 'codex'
    js('OrreryMobileAgents.refresh()')
    if outcome != 'accepted':
        state['promote_outcome'] = outcome
    fill(js, 'Check the second example too.')
    wait(READY)
    js(f"{TOGGLE}.click(); {CURRENT}.click()")
    wait("document.querySelector('.conversation-queue-promote:not([hidden])') !== null")
    assert js("document.querySelector('.reader-receipt').textContent.includes('Queued for after this turn')")
    js("document.querySelector('.conversation-queue-promote').click()")
    expected = 'Sent to the current turn' if outcome=='accepted' else 'Could not confirm. Check the terminal.'
    wait(f"document.querySelector('.conversation-pending').textContent.includes('{expected}')")
    assert [body['action'] for op, body in state['calls'] if op == 'queue' and
            body['action'] in ('queue','promote')] == ['queue','promote']


@pytest.mark.parametrize('phone', [
    dict(steer=True, native_queue=True, commit_state='refused', commit_error='steer-unavailable', harness='claude'),
    dict(steer=True, native_queue=True, commit_state='refused', commit_error='steer-turn-ended', harness='hermes'),
], indirect=True)
def test_mobile_claude_queue_and_finished_hermes_turn(phone):
    _, js, wait, state = phone
    state['snapshot']['agents'][0]['harness'] = state['harness']
    js('OrreryMobileAgents.refresh()')
    fill(js, 'Send once.')
    wait(READY)
    js(f"{TOGGLE}.click(); {CURRENT}.click()")
    wait("!!document.querySelector('.reader-receipt.accepted')")
    notice = js("document.querySelector('.reader-receipt').textContent")
    assert ("Couldn't interrupt · Queued" in notice) == (state['harness'] == 'claude')
    assert 'after this turn' not in notice
    assert [body['text'] for op, body in state['calls'] if op == 'queue' and body['action'] == 'queue'] == ['Send once.']


@pytest.mark.parametrize('phone', [
    dict(steer=True, native_queue=True, commit_state='refused', commit_error='steer-unavailable', harness='hermes'),
    dict(steer=True, native_queue=True, commit_state='refused', commit_error='steer-state-changed'),
    dict(steer=True, native_queue=True, commit_state='unknown', commit_error='steer-unavailable'),
    dict(steer=True, native_queue=True, commit_state='refused', commit_error='steer-unavailable',
         native_queue_outcome='unknown'),
], indirect=True)
def test_mobile_no_second_attempt_after_uncertain_input(phone):
    _, js, wait, state = phone
    state['snapshot']['agents'][0]['harness'] = state.get('harness', 'codex')
    js('OrreryMobileAgents.refresh()')
    fill(js, 'Do not repeat.')
    wait(READY)
    js(f"{TOGGLE}.click(); {CURRENT}.click()")
    wait("!!document.querySelector('.reader-receipt.refused,.reader-receipt.unknown')")
    attempts = [body for op, body in state['calls'] if op == 'queue' and body['action'] == 'queue']
    assert len(attempts) == int(state.get('native_queue_outcome') == 'unknown')
    if attempts:
        assert not js("!!document.querySelector('.reader-receipt button')")


@pytest.mark.parametrize('phone', [dict(steer=True, commit_state='refused')], indirect=True)
@pytest.mark.parametrize('harness', ['antigravity', 'agy'])
def test_mobile_antigravity_steer_preserves_the_submitted_draft(phone, harness):
    _, js, wait, state = phone
    state['snapshot']['agents'][0]['harness'] = harness
    js('OrreryMobileAgents.refresh()')
    original = '  Check the timeout path.  '
    fill(js, original)
    wait(READY)
    js(f"{TOGGLE}.click()")
    assert js(f"!{MENU}.hidden && !{CURRENT}.disabled")
    js(f"const send={CURRENT};send.click();send.click()")
    wait("!!document.querySelector('.reader-receipt.refused')")
    assert state['draft'] == original
    assert [(body.get('mode'), body['text']) for op, body in state['calls'] if op == 'prepare'] == [
        ('steer', original),
    ]
    wait("document.querySelector('.reader-receipt.refused') !== null")
    assert sum(op == 'commit' for op, _ in state['calls']) == 1
    assert js("document.querySelector('#terminal-text').value") == original

    js(f"{TOGGLE}.click(); {QUEUE}.click()")
    wait("!!document.querySelector('.reader-receipt.refused')")
    assert state['draft'] == original
    assert [(body.get('mode'), body['text']) for op, body in state['calls'] if op == 'prepare'][-1] == (
        None, original,
    )


@pytest.mark.parametrize('phone', [dict(steer=True)], indirect=True)
def test_mobile_steer_explains_invalid_drafts_and_stale_observations(phone):
    _, js, wait, state = phone
    agent = state['snapshot']['agents'][0]
    agent['harness'] = 'codex'
    js('OrreryMobileAgents.refresh()')
    fill(js, 'Open the options.')
    wait(READY)
    js(f"{TOGGLE}.click()")
    for text, reason, queue_enabled in (
        ('First line\u2028Second line', 'Remove unsupported control or formatting characters.', True),
        ('First line\u2029Second line', 'Remove unsupported control or formatting characters.', True),
        ('First line\u0085Second line', 'Remove unsupported control or formatting characters.', True),
        (' /status ', 'Send commands using Queue.', True),
        (' !pwd ', 'Send commands using Queue.', True),
        (' $skill ', 'Send commands using Queue.', True),
        (' > quote ', 'Send commands using Queue.', True),
        ('format\u200bting', 'Remove unsupported control or formatting characters.', True),
        ('é' * 2049, 'Shorten the message to 4096 bytes or fewer.', False),
    ):
        fill(js, text)
        assert_steer_disabled(js, reason, queue_enabled=queue_enabled)
    fill(js, 'Keep this draft.')
    assert js(f"!{CURRENT}.disabled")

    source = state['snapshot']['sources']['agents']
    source['status'] = 'stale'
    js('OrreryMobileAgents.refresh()')
    wait(f"{CURRENT}.disabled")
    assert_steer_disabled(js, 'Agent status is stale. Wait for a fresh update.', queue_enabled=True)
    source['status'] = 'available'
    js('OrreryMobileAgents.refresh()')
    wait(f"!{CURRENT}.disabled")
    assert not any(op in {'prepare', 'commit'} for op, _ in state['calls'])

    js("const orig=fetch;window.fetch=async(...a)=>{const r=await orig(...a);if(a[0].endsWith('/prepare'))await new Promise(ok=>window.release=ok);return r}")
    js(f"{CURRENT}.click()")
    wait("!!window.release")
    source['status'] = 'stale'
    js('OrreryMobileAgents.refresh()')
    wait("OrreryMobileAgent.forName('SampleAgent').stale")
    js('release()')
    wait(READY)
    assert js("document.querySelector('#terminal-text').value") == 'Keep this draft.'
    assert not any(op == 'commit' for op, _ in state['calls'])
    source['status'] = 'available'
    agent['act_state'] = 'idle'
    js('OrreryMobileAgents.refresh()')
    wait(f"{TOGGLE}.hidden")
    agent.update(act_state='work', harness='unknown')
    js('OrreryMobileAgents.refresh()')
    wait("OrreryMobileAgent.forName('SampleAgent').harness === 'unknown'")
    assert js(f"{TOGGLE}.hidden")


@pytest.mark.parametrize('phone', [dict(steer=True, images=True, commit_state='refused',
                                      commit_error='steer-unavailable')], indirect=True)
@pytest.mark.parametrize('draft', ['', 'Read\n\n  資料'])
def test_mobile_steer_preserves_attachment_on_refusal(phone, draft):
    client, js, wait, state = setup(phone)
    state['snapshot']['agents'][0]['harness'] = 'antigravity'
    js('OrreryMobileAgents.refresh()')
    wait("document.querySelector('#terminal-image-file:enabled') !== null")
    select_images(js, 1)
    wait("document.querySelector('.reader-image-remove') !== null")
    if draft:
        fill(js, draft)
    wait(READY)
    js(f"{TOGGLE}.click();{CURRENT}.click()")
    wait("!!document.querySelector('.reader-receipt.refused')")
    assert state['steer_version'] == '2'
    assert state['draft'].startswith((draft+' ' if draft else '')+'[image:')
    assert js("document.querySelector('#terminal-text').value") == draft
    assert js("!!document.querySelector('.reader-image-remove')")
    assert [op for op, _ in state['calls'] if op in ('commit','queue')] == ['commit']


@pytest.mark.parametrize('phone', [dict(steer=True)], indirect=True)
def test_mobile_steer_reference_reply(phone):
    client, js, wait, state = setup(phone)
    state['snapshot']['agents'][0]['harness'] = 'codex'
    js('OrreryMobileAgents.refresh()')
    fill(js, 'Use this context.')
    wait(READY)
    stage(client, js, wait)
    js(f"{TOGGLE}.click();{CURRENT}.click()")
    wait("!!document.querySelector('.reader-receipt.accepted')")
    assert [(body.get('mode'), body['text'].endswith('Reply: Use this context.'))
            for op, body in state['calls'] if op == 'prepare'] == [('steer', True)]


@pytest.mark.parametrize('theme', ['dark', 'light'])
def test_mobile_steer_sends_once_and_keeps_a_refused_draft(webkit, theme):
    draft = 'Check the timeout path before releasing the next build.'
    with serve_reader(dict(steer=True, commit_state='refused')) as (origin, state):
        state['snapshot']['agents'][0]['harness'] = 'codex'
        context = webkit.new_context(viewport={'width': 390, 'height': 844}, is_mobile=True,
                                     has_touch=True, reduced_motion='reduce', color_scheme=theme)
        context.set_default_timeout(8000)
        try:
            context.route('**/view/quotas', lambda route: route.abort())
            page = context.new_page()
            if theme == 'light':
                page.add_init_script("localStorage.setItem('orrery.mobile.theme.v1','light')")
            page.goto(origin)
            assert page.locator('html').get_attribute('data-color-theme') == theme
            wait_until(page, "OrreryMobileTerminal?.inputAvailable()")
            page.evaluate("OrreryMobileTerminal.open('SampleAgent')")
            field = page.locator('#terminal-text')
            toggle = page.get_by_role('button', name='Send options')
            menu = page.locator('#terminal-send-menu')
            field.fill('/status')
            toggle.tap()
            assert page.get_by_role('button', name='Current turn').is_disabled()
            assert menu.get_by_text('Send commands using Queue.').is_visible()
            toggle.tap()
            field.fill(draft)
            toggle.tap()
            assert menu.is_visible()
            assert menu.evaluate('node => getComputedStyle(node).animationName') == 'none'
            field_box, menu_box, send_box = field.bounding_box(), menu.bounding_box(), toggle.bounding_box()
            assert field_box['height'] >= 66
            assert send_box['width'] >= 44 and send_box['height'] >= 44
            assert menu_box['y'] + menu_box['height'] <= field_box['y']
            assert menu.evaluate("node => { const b=node.getBoundingClientRect(); return node.contains(document.elementFromPoint(b.left+20,b.top+24)); }")
            assert menu.evaluate("""node => {
                const canvas=document.createElement('canvas').getContext('2d');
                const luminance=color=>{
                    canvas.fillStyle=color;canvas.fillRect(0,0,1,1);
                    const [r,g,b]=Array.from(canvas.getImageData(0,0,1,1).data).slice(0,3)
                        .map(value=>value/255).map(value=>value<=.04045?value/12.92:((value+.055)/1.055)**2.4);
                    return .2126*r+.7152*g+.0722*b;
                };
                return Array.from(node.querySelectorAll('button')).every(button=>{
                    const styles=getComputedStyle(button);
                    const a=luminance(styles.color),b=luminance(styles.backgroundColor);
                    return (Math.max(a,b)+.05)/(Math.min(a,b)+.05)>=4.5;
                });
            }""")
            if directory := os.environ.get('ORRERY_STEER_SCREENSHOTS'):
                page.screenshot(path=Path(directory) / f'mobile-send-options-{theme}.png')
            page.get_by_role('button', name='Current turn').tap()
            page.locator('.reader-receipt.refused').wait_for()
            assert state['draft'] == draft
            assert [body['mode'] for op, body in state['calls'] if op == 'prepare'] == ['steer']
            assert field.input_value() == draft
            assert sum(op == 'commit' for op, _ in state['calls']) == 1
            page.locator('#terminal-review').tap()
            page.locator('.reader-receipt.refused').wait_for()
            assert [body.get('mode') for op, body in state['calls'] if op == 'prepare'] == ['steer', None]
            state['snapshot']['agents'][0]['act_state'] = 'idle'
            page.evaluate('OrreryMobileAgents.refresh()')
            toggle.wait_for(state='hidden')
            assert field.input_value() == draft
        finally:
            context.close()


@pytest.mark.parametrize('phone', [dict(steer=True)], indirect=True)
def test_mobile_steer_menu_cannot_follow_a_pane_switch(phone):
    _, js, wait, state = phone
    state['snapshot']['agents'][0]['harness'] = 'claude'
    state['targets'] = [dict(choice=str(i), name='SampleAgent', pane_label=f'Pane {i}', revision=f'rev-{i}')
                        for i in range(2)]
    js("OrreryMobileAgents.refresh(); OrreryMobileTerminal.close();"
       "OrreryMobileTerminal.open('SampleAgent', null, 'terminal')")
    wait("document.querySelectorAll('.terminal-choices button').length === 2")
    js("document.querySelector('.terminal-choices button:first-child').click()")
    wait("document.querySelector('#terminal-text:enabled') !== null")
    fill(js, 'Check build output')
    wait(f"{TOGGLE}?.hidden === false && document.querySelector('#terminal-review:enabled') !== null")
    js(f"{TOGGLE}.click(); window.staleChoice = {CURRENT}")
    assert js("!staleChoice.disabled")

    js("""document.querySelector('[aria-label="Change pane for SampleAgent · Pane 0"]').click()""")
    wait("document.querySelectorAll('.terminal-choices button').length === 2")
    js("document.querySelector('.terminal-choices button:nth-child(2)').click()")
    wait("document.querySelector('#terminal-text:enabled') !== null")
    fill(js, 'Inspect the next pane')
    js('staleChoice.click()')
    assert js(f"{MENU}.hidden")
    assert not any(op in {'prepare', 'commit'} for op, _ in state['calls'])


def check_call_upload(page, origin, state, in_call):
    """Break the first HTTP body at the real relay, then retry in the same call."""
    import http.client
    import json
    import socket
    from contextlib import closing
    from urllib.request import urlopen

    from dashboard import mobile_relay as relay
    from test_mobile_relay import Store, serving

    class Terminal:
        def call(self, operation, payload):
            with urlopen(origin+'/view/terminal/'+operation, json.dumps(payload).encode(), timeout=3) as response:
                return json.load(response)

    config = relay.Config('owner@example.test', 'https://reader.example.ts.net',
                          input_enabled=True, phone_policy_reviewed=True)
    server = relay.make_server(config, store=Store(), input_client=Terminal(), test_port=0)
    statuses = []

    def forward(route):
        path = route.request.url.removeprefix('https://reader.test')
        data = route.request.post_data_buffer
        cut = not statuses
        headers = {'Host': 'reader.example.ts.net', 'Origin': config.public_origin,
                   'Tailscale-User-Login': 'owner@example.test', 'Content-Type': 'application/json',
                   'Content-Length': str(len(data))}
        with closing(http.client.HTTPConnection('127.0.0.1', port, timeout=3)) as conn:
            conn.request('POST', path, data[:len(data)//2] if cut else data, headers)
            if cut:
                conn.sock.shutdown(socket.SHUT_WR)
            response = conn.getresponse()
            statuses.append(response.status)
            route.fulfill(status=response.status, content_type='application/json', body=response.read())

    with serving(server) as port:
        page.route('**/view/terminal/{image,prepare,commit}', forward)
        page.locator('#terminal-text').fill('')
        select_images(page.evaluate, 1)
        page.locator('.upload-retry').wait_for()
        assert statuses == [400] and page.evaluate(in_call) == 1
        page.evaluate("window.callSocket.emit({generation:0,text:'Compare this'})")
        wait_until(page, "document.querySelector('#terminal-text').value==='Compare this'")
        assert page.locator('.upload-retry').is_visible()
        assert not any(op == 'commit' for op, _ in state['calls'])
        page.locator('.upload-retry').click()
        page.locator('.reader-image-thumb').wait_for()
        page.locator('#terminal-review').click()
        page.locator('.reader-receipt.accepted').wait_for()
        assert statuses == [400, 200, 200, 200]
        assert state['draft'].startswith('Compare this [image:') and state['draft'].count('[image:') == 1
        assert sum(op == 'commit' for op, _ in state['calls']) == 1
        assert page.evaluate(in_call) == 1 and not page.evaluate('window.callEnded')


@pytest.mark.parametrize('working,upload', [(True, False), (False, False), (False, True), (False, 'dictate'), (False, 'tablet')],
                         ids=['working', 'idle', 'upload', 'dictate', 'tablet'])
def test_reader_voice_composer(working, upload):
    """Exercise dictation and calls over a simulated secure origin."""
    cdp = os.environ.get('ORRERY_CDP_URL')
    if not cdp:
        pytest.skip('ORRERY_CDP_URL is required')
    playwright = pytest.importorskip('playwright.sync_api')
    with serve_reader(dict(steer=True, images=True)) as (origin, state), playwright.sync_playwright() as pw:
        state['snapshot']['agents'][0].update(harness='claude', act_state='work' if working else 'idle')
        browser = pw.chromium.connect_over_cdp(cdp)
        width = 834 if upload == 'tablet' else 390
        context = browser.new_context(viewport={'width': width, 'height': 844}, is_mobile=True, has_touch=True)
        context.set_default_timeout(5000)
        try:
            def local(route):
                url = route.request.url
                if '/view/quotas' in url or not url.startswith('https://reader.test/'):
                    return route.abort()
                route.fulfill(response=route.fetch(url=url.replace('https://reader.test', origin)))

            context.route('**/*', local)
            page = context.new_page()
            page.add_init_script("""
              navigator.mediaDevices.getUserMedia=async()=>({
                getTracks:()=>[],getAudioTracks:()=>[{getSettings:()=>({})}]
              });
              window.AudioContext=class{
                audioWorklet={addModule:async()=>{}};
                resume(){} async close(){} createMediaStreamSource(){return {connect(){},disconnect(){}}}
              };
              window.AudioWorkletNode=class{constructor(context){this.context=context} port={postMessage(m){window.capture=m}};connect(){} disconnect(){}};
              window.WebSocket=class{
                constructor(){window.callSocket=this;setTimeout(()=>this.emit({ready:true}),0)}
                emit(data){this.onmessage({data:JSON.stringify(data)})}
                send(value){if(value==='tts:on')setTimeout(()=>this.emit({tts:'ready'}),0)}
                close(){window.callEnded=true}
              };
            """)
            page.goto('https://reader.test/')
            wait_until(page, 'window.OrreryMobileTerminal?.inputAvailable()')
            page.evaluate("OrreryMobileTerminal.open('SampleAgent')")
            field = page.locator('#terminal-text')
            attach = page.locator('#terminal-image-add')
            attach.wait_for()
            page.locator('[data-id=question]').wait_for()
            row = page.locator('.reader-input-row')
            options = row.locator('.terminal-options-toggle')
            menu = page.locator('#terminal-send-menu')
            sources = page.locator('#reader-attachment-sources')
            wait_until(page, "document.querySelector('#terminal-image-add:enabled')")

            # The Android app asks this to keep a call on while the screen is off.
            in_call = """(()=>{const m=document.querySelector('.voice-mic button'),
              c=document.querySelector('.voice-modes [title=Converse]');
              return !m||m.title==='Start voice'||c?.getAttribute('aria-pressed')!=='true'?0:
                m.title==='Continue voice'?2:1})()"""

            if upload in ('dictate', 'tablet'):
                mic = row.get_by_title('Dictation', exact=True)
                select_images(page.evaluate, 1)
                page.locator('.reader-image-thumb').wait_for()
                assert mic.is_visible() and not field.input_value()
                field.fill('Check this')
                mic.click()
                wait_until(page, "window.capture?.mode==='listen'")
                assert not page.evaluate(in_call)
                page.evaluate("callSocket.emit({text:'detail',generation:capture.generation})")
                playwright.expect(field).to_have_value('Check this detail')
                assert page.locator('.reader-image-thumb').is_visible()
                return

            def check(draft, active=''):
                assert page.evaluate(in_call) == (active == 'Call')
                field.fill('Check audio' if draft else '')
                call = row.locator('.voice-mic [title=Call]')
                phone = not (draft or working or active)
                assert options.is_visible() == (working and draft)
                assert row.locator('#terminal-stop').is_visible() == (working and not draft)
                assert row.locator('#terminal-review').is_visible() == (draft or not working and bool(active))
                assert call.is_visible() == phone
                mic = row.locator('.voice-mic').get_by_title('End dictation' if active else 'Dictation', exact=True)
                mics = active != 'Call'
                assert mic.is_visible() == mics
                bounds = field.bounding_box()
                assert bounds['height'] == 44
                # The box, then 49 for each more button beside Attach and Send.
                expected = 352 if mics and draft else 254 - 49 * (mics + (working and draft))
                assert abs(bounds['width'] - expected) <= 1, (bounds['width'], expected, draft, active)
                if working and draft:
                    options.click()
                    assert menu.is_visible()
                    assert menu.get_by_text('Queue', exact=True).is_enabled()
                    assert menu.get_by_text('Current turn', exact=True).is_enabled()
                    options.click()

            check(False)
            check(True)
            assert attach.get_attribute('title') == attach.get_attribute('aria-label') == 'Attach or start call'
            attach.click()
            assert row.get_by_title('Dictation', exact=True).is_visible()
            sources.get_by_title('Call', exact=True).click()
            page.locator('.voice-status', has_text='Ready').wait_for()
            assert not sources.is_visible()
            check(False, 'Call')
            check(True, 'Call')
            if upload:
                check_call_upload(page, origin, state, in_call)
                return
            page.locator('.voice-dock').get_by_title('Dictation', exact=True).click()
            page.locator('.voice-mode', has_text='Dictation').wait_for()
            check(False, 'Dictation')
            check(True, 'Dictation')
            page.locator('.voice-dock').get_by_title('Call', exact=True).click()
            page.wait_for_timeout(600)
            page.get_by_title('End call').click()
            check(True)
            if not working:
                # The phone takes the place of Send. A second press there does not call.
                field.fill('')
                call = row.locator('.voice-mic [title=Call]')
                assert call.is_visible() and call.is_disabled()
                playwright.expect(call).to_be_enabled()
                # After a call the phone is back in its place at once, not at the next poll.
                place = call.bounding_box()['x']
                call.click()
                page.locator('.voice-status', has_text='Ready').wait_for()
                page.wait_for_timeout(600)
                assert page.evaluate('''()=>{document.querySelector('.voice-dock [title="End call"]').click();
                  return document.querySelector('.reader-input-row .voice-call').getBoundingClientRect().x}''') == place
                playwright.expect(call).to_be_enabled()
                # Send to a resting agent. Its work shows up later and Stop takes the
                # phone's place: a finger on its way to the phone must not stop that work.
                field.fill('Check audio')
                row.locator('#terminal-review').click()
                assert not page.locator('.terminal-confirm').count()
                call.wait_for()  # Hidden, but not disabled, while the message is on its way.
                playwright.expect(call).to_be_enabled()
                # The receipt leaves after a while and the row is built again: same phone, no new wait.
                page.evaluate('''()=>{window.dimmed=0;const look=()=>{
                  const phone=document.querySelector('.reader-input-row .voice-call');
                  if(!phone||phone.disabled)window.dimmed++;window.looking=requestAnimationFrame(look)};look();
                  window.oldRow=document.querySelector('.reader-input-row')}''')
                wait_until(page, '!window.oldRow.isConnected')
                page.wait_for_timeout(200)
                assert page.evaluate('cancelAnimationFrame(window.looking),window.dimmed') == 0
                box, stop = call.bounding_box(), row.locator('#terminal-stop')
                stops = lambda: sum(op == 'interrupt' for op, _ in state['calls'])  # noqa: E731
                press = lambda: page.touchscreen.tap(box['x'] + 22, box['y'] + 22)  # noqa: E731
                state['snapshot']['agents'][0]['act_state'] = 'work'
                page.evaluate('OrreryMobileAgents.refresh()')
                stop.wait_for()
                assert stop.bounding_box() == box
                press()
                press()
                page.wait_for_timeout(100)
                assert not stops() and stop.is_disabled()
                playwright.expect(stop).to_be_enabled()
                press()
                page.wait_for_timeout(300)
                assert stops() == 1
                state['snapshot']['agents'][0]['act_state'] = 'idle'
                page.evaluate('OrreryMobileAgents.refresh()')
                stop.wait_for(state='hidden')
                field.fill('Check audio')
            if working:
                options.click()
                field.fill('   ')
                assert not options.is_visible() and not menu.is_visible()
                assert menu.get_by_text('Queue', exact=True).is_disabled()
                assert menu.get_by_text('Current turn', exact=True).is_disabled()
        finally:
            context.close()
