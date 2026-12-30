"""Real touch input on the phone dashboard."""
import os
import time

import pytest

from mobile_reader_browser import phone  # noqa: F401


def page(phone):
    client, js, wait, state = phone
    js('OrreryMobileTerminal.close()')
    wait("!document.querySelector('#terminal-sheet').open && !history.state?.orreryEntry")
    data = state['snapshot']
    data['agents'][0]['act_state'] = 'ask'
    data['timeline']['mail'] = [
        dict(key=f'{i:032x}', source='SampleAgent', target='Peer', kind='to', event_at=time.time()-60*i)
        for i in range(32)]
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("document.querySelectorAll('.activity-mail').length === 32")
    client.call('Emulation.setTouchEmulationEnabled', enabled=True)
    js("""window.main=document.querySelector('#mobile-main');
          window.handle=main.querySelector('.workspace-home-divider');
          window.topY=()=>handle.getBoundingClientRect().top;
          window.settled=view=>main.dataset.mobileView===view&&!main.classList.contains('view-sliding')""")

    def touch(kind, y=0, *, at=None):
        client.call('Input.dispatchTouchEvent', type='touch'+kind,
                    **({} if at is None else {'timestamp': at}),
                    touchPoints=[] if kind in ('End', 'Cancel') else [dict(id=1, x=180, y=y)])
    return touch


def test_activity_slide(phone):
    client, js, wait, _ = phone
    touch = page(phone)
    height = js("document.querySelector('#net').offsetHeight")
    js("handle.addEventListener('pointermove', e=>window.deliveredY=e.clientY)")
    y = js('topY()+12')
    touch('Start', y)
    for distance in (25, 85, 180, 310, 380):
        touch('Move', y-distance)
        wait(f"Math.abs(window.deliveredY-{y-distance})<1")
        assert abs(js('topY()+12') - (y-distance)) < 2
        assert js("document.querySelector('#net').offsetHeight") == height
    touch('End')
    wait("settled('activity')")
    assert js("document.querySelector('.attention-row').offsetHeight>0")
    touch('Start', 610)
    touch('Move', 510)
    touch('Move', 365)
    touch('End')
    wait("document.querySelector('#activity').scrollTop>0 && settled('activity')")
    js("history.back()")
    wait("settled('graph')")
    assert abs(js('topY()+12')-y) < 2


def test_graph_pan_and_pinch_do_not_pull_the_bar(phone):
    client, js, wait, _ = phone
    touch = page(phone)
    js("window.box=()=>document.querySelector('#gsvg').viewBox.baseVal")
    touch('Start', 255)
    touch('Move', 215)
    origin = js('box().y')
    touch('Move', 280)
    touch('End')
    wait(f"box().y!=={origin}")
    width = js('box().width')
    for event, x in [('touchStart', 65), ('touchMove', 105), ('touchMove', 135)]:
        client.call('Input.dispatchTouchEvent', type=event, touchPoints=[
            dict(id=1, x=195-x, y=285), dict(id=2, x=195+x, y=285)])
    touch('End')
    wait(f"box().width<{width} && settled('graph')")


def test_flick_reverse_and_tap(phone):
    client, js, wait, _ = phone
    touch = page(phone)
    y = js('topY()+45')  # the bell bar
    touch('Start', y)
    touch('Move', y-15)
    touch('End')
    wait("settled('graph')")
    start = time.time()
    touch('Start', y, at=start)
    touch('Move', y-40, at=start+.02)
    touch('Move', y-120, at=start+.05)
    touch('End', at=start+.2)
    wait("settled('activity')")
    y = js('topY()+12')
    touch('Start', y)
    touch('Move', y+420)
    touch('Move', y+240)
    touch('Move', y+180)
    touch('End')
    wait("settled('activity')")
    touch('Start', y)
    touch('End')
    wait("settled('graph')")
    # Catch the moving sheet with a second touch, then pull it back down.
    y = js('topY()+12')
    touch('Start', y)
    touch('Move', y-550)
    touch('End')
    wait("main.dataset.mobileView==='activity' && main.classList.contains('view-sliding')")
    y = js('topY()+14')
    touch('Start', y)
    touch('Move', y+150)
    touch('Move', y+340)
    touch('End')
    wait("settled('graph')")


def test_slow_pull_and_short_flick(phone):
    _, js, wait, _ = phone
    touch = page(phone)
    start = time.time()
    y = js('topY()+12')
    touch('Start', y, at=start)
    touch('Move', y-60, at=start+.3)
    touch('Move', y-120, at=start+.6)
    touch('End', at=start+.9)
    wait("settled('activity')")
    y = js('topY()+12')
    start = time.time()
    touch('Start', y, at=start)
    touch('Move', y+55, at=start+.04)
    touch('End', at=start+.05)
    wait("settled('graph')")


@pytest.mark.parametrize('interrupt', ['lost', 'blur', 'released'])
def test_interrupted_drag_resumes_updates(phone, interrupt):
    _, js, wait, state = phone
    touch = page(phone)
    js("handle.addEventListener('pointermove',e=>window.captured=e.pointerId)")
    y = js('topY()+12')
    touch('Start', y)
    touch('Move', y-100)
    wait("window.captured && main.classList.contains('view-sliding')")
    state['snapshot']['agents'][0]['act_state'] = 'work'
    js("OrreryMobileAgents.refresh()")
    assert js("document.querySelector('#attention-count b').textContent") == '1'
    if interrupt == 'lost':
        js("handle.releasePointerCapture(captured)")
        touch('Move', y-210)
    elif interrupt == 'released':
        js("handle.dispatchEvent(new PointerEvent('pointermove',{pointerId:captured,buttons:0}))")
    else:
        js("window.dispatchEvent(new Event('blur'))")
    wait("settled('graph') && document.querySelector('#attention-count b').textContent==='0'")
    touch('End')


def test_button_wobble_and_tablet_filters(phone):
    client, js, wait, _ = phone
    touch = page(phone)
    js("""window.center=selector=>{
        const r=document.querySelector(selector).getBoundingClientRect();
        return {id:1,x:r.x+r.width/2,y:r.y+r.height/2};
    }""")
    point = js("center('[data-view=activity]')")
    client.call('Input.dispatchTouchEvent', type='touchStart', touchPoints=[point])
    client.call('Input.dispatchTouchEvent', type='touchMove', touchPoints=[dict(point,y=point['y']+7)])
    touch('End')
    wait("settled('activity')")
    y = js("topY()+45")
    touch('Start', y)
    touch('Move', y+220)
    touch('End')
    wait("settled('graph')")
    client.call('Emulation.setDeviceMetricsOverride', width=820, height=1180, deviceScaleFactor=2, mobile=True)
    wait("!!document.querySelector('.sidebar-head .activity-head')")
    js("new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))")
    point = js("center('.sidebar-head [data-kind=mail]')")
    client.call('Input.dispatchTouchEvent', type='touchStart', touchPoints=[point])
    touch('End')
    wait("document.querySelector('[data-kind=mail]').getAttribute('aria-pressed')==='true'")


def test_activity_to_workspace_leaves_no_back_layer(phone):
    _, js, wait, state = phone
    state['workspace'] = True
    page(phone)
    js("handle.click()")
    wait("settled('activity') && history.state?.orreryLayer===1")
    js("""document.querySelector('[aria-label="Open agent workspace"]').click()""")
    wait("!!document.querySelector('.workspace-roster [data-agent=SampleAgent]')")
    js("""document.querySelector('.workspace-roster [data-agent=SampleAgent]').click();
          document.querySelector('.workspace-picker .workspace-commit').click()""")
    assert js("main.classList.contains('workspace-active') && settled('graph')")
    wait("!history.state?.orreryLayer && !OrreryMobileMenus().length")


def test_fullscreen_interrupts_settling(phone):
    _, js, wait, _ = phone
    page(phone)
    js("handle.click()")
    wait("settled('activity')")
    js("handle.click();document.querySelector('#graph-fullscreen').click()")
    assert js("document.documentElement.classList.contains('graph-fullscreen') && settled('graph')")


def test_landscape_attention_leaves_room_for_activity(phone):
    client, js, wait, state = phone
    page(phone)
    agents = state['snapshot']['agents']
    agents.extend(dict(agents[0], name=f'Example{i}') for i in range(9))
    js("OrreryMobileAgents.refresh()")
    wait("document.querySelector('#attention-count b').textContent==='10'")
    for width, height in [(844, 390), (740, 360), (640, 320)]:
        client.call('Emulation.setDeviceMetricsOverride', width=width, height=height,
                    deviceScaleFactor=2, mobile=True)
        wait(f"innerHeight==={height}")
        assert js("document.querySelector('#net').offsetHeight>=75")
        controls = js("""['.graph-status','.graph-footer-start','.wt-switch','.graph-toolbar-actions'].map(
          s=>{const r=document.querySelector(s).getBoundingClientRect();return [r.left,r.top,r.right,r.bottom]})""")
        for i, (left, top, right, bottom) in enumerate(controls):
            for x, y, end, base in controls[:i]:
                assert right <= x or end <= left or bottom <= y or base <= top, controls
        js("handle.click()")
        wait("settled('activity')")
        assert js("""document.querySelector('#activity').clientHeight >=
            document.querySelector('.activity-head').offsetHeight + document.querySelector('.activity-mail').offsetHeight""")
        assert js("document.querySelector('#attention').scrollHeight>document.querySelector('#attention').clientHeight")
        js("history.back()")
        wait("settled('graph')")


def test_keyboard_and_landscape_reduced_motion(phone):
    client, js, wait, _ = phone
    touch = page(phone)
    client.call('Emulation.setDeviceMetricsOverride', width=844, height=390, deviceScaleFactor=2, mobile=True)
    wait("innerHeight===390")
    client.call('Emulation.setEmulatedMedia', features=[dict(name='prefers-reduced-motion', value='reduce')])
    js("handle.focus();handle.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowUp'}))")
    assert js("settled('activity') && handle.getAttribute('aria-expanded')==='true'")
    y = js('topY()+12')
    touch('Start', y)
    touch('Move', y+140)
    assert js('topY()+12') == y
    touch('End')
    wait("settled('graph')")
    assert js("handle.getAttribute('aria-expanded')==='false'")


def test_activity_back_under_reader(phone):
    _, js, wait, _ = phone
    page(phone)
    js("document.querySelector('[data-view=activity]').click()")
    wait("settled('activity') && history.state?.orreryLayer===1")
    js("OrreryMobileTerminal.open('SampleAgent')")
    wait("document.querySelector('#terminal-sheet').open && !!history.state?.orreryEntry")
    js("history.back()")
    wait("!document.querySelector('#terminal-sheet').open && settled('activity')")
    js("history.back()")
    wait("settled('graph')")


def test_activity_demo(phone):
    if not os.environ.get('ORRERY_DEMO_BRIDGE_ROOT'):
        pytest.skip('paired desktop scripts required')
    _, js, wait, state = phone
    touch = page(phone)
    state['demo'] = dict(version=1, supported=True, on=True, words=['SampleAgent'],
                         identity=dict(users=['SampleAgent'], hosts=['sample-host']))
    js('OrreryMobileDemo.refresh()')
    wait("window.OrreryDemo?.on && document.documentElement.dataset.demoSync==='ready'")
    y = js('topY()+12')
    touch('Start', y)
    touch('Move', y-480)
    touch('End')
    wait("settled('activity')")
    assert js("!document.querySelector('.mobile-sidebar').innerText.includes('SampleAgent')")
