"""Exercise the touch composer against an isolated reader."""
import os
from pathlib import Path

import pytest

from mobile_reader_browser import phone, serve_reader  # noqa: F401
from test_mobile_ios_reader import webkit  # noqa: F401
from test_mobile_multiple_images import select as select_images
from test_mobile_reference_reply import draft as fill, setup, stage


TOGGLE = "document.querySelector('.terminal-options-toggle')"
MENU = "document.querySelector('#terminal-send-menu')"
QUEUE = f"{MENU}.querySelector('button:first-child')"
CURRENT = f"{MENU}.querySelector('button:nth-child(2)')"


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


@pytest.mark.parametrize('phone', [dict(steer=True, commit_state='refused')], indirect=True)
@pytest.mark.parametrize('harness', ['antigravity', 'agy'])
def test_mobile_antigravity_steer_trims_only_the_submitted_draft(phone, harness):
    _, js, wait, state = phone
    state['snapshot']['agents'][0]['harness'] = harness
    js('OrreryMobileAgents.refresh()')
    wait(f"{TOGGLE}?.hidden === false")
    js(f"{TOGGLE}.click()")
    assert_steer_disabled(js, 'Type a message first.', queue_enabled=False)

    original = '  Check the timeout path.  '
    fill(js, original)
    assert js(f"!{MENU}.hidden && !{CURRENT}.disabled")
    js(f"{CURRENT}.click()")
    wait("document.querySelector('.reader-review .terminal-exact') !== null")
    assert js("document.querySelector('.terminal-exact').textContent") == original.strip()
    assert [(body.get('mode'), body['text']) for op, body in state['calls'] if op == 'prepare'] == [
        ('steer', original.strip()),
    ]
    assert not any(op == 'commit' for op, _ in state['calls'])
    js("""const send = document.querySelector('.terminal-confirm'); send.click(); send.click()""")
    wait("document.querySelector('.reader-receipt.refused') !== null")
    assert sum(op == 'commit' for op, _ in state['calls']) == 1
    assert js("document.querySelector('#terminal-text').value") == original

    js(f"{TOGGLE}.click(); {QUEUE}.click()")
    wait("document.querySelector('.reader-review .terminal-exact') !== null")
    assert js("document.querySelector('.terminal-exact').textContent") == original
    assert [(body.get('mode'), body['text']) for op, body in state['calls'] if op == 'prepare'][-1] == (
        None, original,
    )


@pytest.mark.parametrize('phone', [dict(steer=True)], indirect=True)
def test_mobile_steer_explains_invalid_drafts_and_stale_observations(phone):
    _, js, wait, state = phone
    agent = state['snapshot']['agents'][0]
    agent['harness'] = 'codex'
    js('OrreryMobileAgents.refresh()')
    wait(f"{TOGGLE}?.hidden === false")
    js(f"{TOGGLE}.click()")
    for text, reason, queue_enabled in (
        ('  \t ', 'Type a message first.', False),
        ('First line\nSecond line', 'Use a single line for the current turn.', True),
        ('First line\r\nSecond line', 'Use a single line for the current turn.', True),
        ('First line\rSecond line', 'Use a single line for the current turn.', True),
        ('First line\u2028Second line', 'Use a single line for the current turn.', True),
        ('First line\u2029Second line', 'Use a single line for the current turn.', True),
        ('First line\u0085Second line', 'Use a single line for the current turn.', True),
        ('First line\n', 'Use a single line for the current turn.', True),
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

    js(f"{CURRENT}.click()")
    wait("document.querySelector('.terminal-confirm') !== null")
    source['status'] = 'stale'
    js('OrreryMobileAgents.refresh()')
    wait("OrreryMobileAgent.forName('SampleAgent').stale")
    js("document.querySelector('.terminal-confirm').click()")
    wait(f"{TOGGLE}?.hidden === false")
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


@pytest.mark.parametrize('phone', [dict(steer=True, images=True)], indirect=True)
def test_mobile_steer_explains_attachments_and_reference_replies(phone):
    client, js, wait, state = setup(phone)
    state['snapshot']['agents'][0]['harness'] = 'antigravity'
    js('OrreryMobileAgents.refresh()')
    wait(f"{TOGGLE}?.hidden === false && document.querySelector('#terminal-image-file:enabled') !== null")

    fill(js, 'Use this context.')
    select_images(js, 1)
    wait("document.querySelector('.reader-image-remove') !== null")
    js(f"{TOGGLE}.click()")
    assert_steer_disabled(js, 'Remove attachments to send to the current turn.', queue_enabled=True)
    js("document.querySelector('.reader-image-remove').click()")

    stage(client, js, wait)
    js(f"{TOGGLE}.click()")
    assert_steer_disabled(js, 'Remove the reference reply to send to the current turn.', queue_enabled=True)
    js(f"{QUEUE}.click()")
    wait("document.querySelector('.reader-review .terminal-exact') !== null")
    assert [(body.get('mode'), body['text'].endswith('Reply: Use this context.'))
            for op, body in state['calls'] if op == 'prepare'] == [(None, True)]


@pytest.mark.parametrize('theme', ['dark', 'light'])
def test_mobile_steer_reviews_once_and_keeps_a_refused_draft(webkit, theme):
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
            page.wait_for_function("OrreryMobileTerminal?.inputAvailable()")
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
            page.get_by_role('heading', name='Send to current turn?').wait_for()
            assert page.locator('.terminal-exact').inner_text() == draft
            assert [body['mode'] for op, body in state['calls'] if op == 'prepare'] == ['steer']
            page.get_by_role('button', name='Send once').tap()
            page.get_by_text('Input not sent', exact=True).wait_for()
            assert field.input_value() == draft
            assert sum(op == 'commit' for op, _ in state['calls']) == 1
            page.locator('#terminal-review').tap()
            page.get_by_role('button', name='Send once').wait_for()
            assert [body.get('mode') for op, body in state['calls'] if op == 'prepare'] == ['steer', None]
            page.get_by_role('button', name='Edit').tap()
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
