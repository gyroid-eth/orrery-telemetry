"""Exercise the touch composer against an isolated reader in WebKit."""
import os
from pathlib import Path

import pytest

from mobile_reader_browser import serve_reader
from test_mobile_ios_reader import webkit  # noqa: F401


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
            assert toggle.is_hidden()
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
            state['snapshot']['agents'][0]['harness'] = 'antigravity'
            page.evaluate('OrreryMobileAgents.refresh()')
            toggle.wait_for(state='hidden')
            assert field.input_value() == draft
        finally:
            context.close()


def test_mobile_steer_menu_cannot_follow_a_pane_switch(webkit):
    with serve_reader(dict(steer=True)) as (origin, state):
        state['snapshot']['agents'][0]['harness'] = 'claude'
        state['targets'] = [dict(choice=str(i), name='SampleAgent', pane_label=f'Pane {i}', revision=f'rev-{i}')
                            for i in range(2)]
        context = webkit.new_context(viewport={'width': 390, 'height': 844}, is_mobile=True, has_touch=True)
        context.set_default_timeout(8000)
        try:
            context.route('**/view/quotas', lambda route: route.abort())
            page = context.new_page()
            page.goto(origin)
            page.wait_for_function("OrreryMobileTerminal?.inputAvailable()")
            page.evaluate("OrreryMobileTerminal.open('SampleAgent',null,'terminal')")
            page.locator('.terminal-choices button').filter(has_text='Pane 0').tap()
            field = page.locator('#terminal-text')
            field.fill('Check build output')
            page.get_by_role('button', name='Send options').tap()
            page.evaluate("window.staleChoice=document.querySelector('#terminal-send-menu button:last-child')")
            page.get_by_role('button', name='Change pane for SampleAgent · Pane 0').tap()
            page.locator('.terminal-choices button').filter(has_text='Pane 1').tap()
            field.fill('Inspect the next pane')
            page.evaluate('staleChoice.click()')
            assert page.locator('#terminal-send-menu').is_hidden()
            assert not any(op in {'prepare', 'commit'} for op, _ in state['calls'])
        finally:
            context.close()
