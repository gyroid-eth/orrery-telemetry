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
          window.q=s=>document.querySelector(s);
          window.settled=view=>main.dataset.mobileView===view&&
            q(view==='graph'?'#home-orbit':'#home-activity').ariaPressed==='true'""")

    def touch(kind, y=0, *, at=None):
        client.call('Input.dispatchTouchEvent', type='touch'+kind,
                    **({} if at is None else {'timestamp': at}),
                    touchPoints=[] if kind in ('End', 'Cancel') else [dict(id=1, x=180, y=y)])
    return touch


@pytest.mark.parametrize('phone', [(360,800), (390,844), (820,640)], indirect=True)
def test_inline_activity_refresh_and_grouping(phone):
    client, js, wait, state = phone
    page(phone)
    timeline = state['snapshot']['timeline']
    timeline['states'] = [dict(name=name, to=to, observed_at=time.time()-i)
                          for i,(name,to) in enumerate([('Peer','work'),('SampleAgent','ask'),('Peer','wait')])]
    state['mail'] = timeline['mail'][0]
    state['mail_page'] = [dict(e, subject='Status update', excerpt='First line') for e in timeline['mail']]
    js("OrreryMobileAgents.refresh();if(innerWidth<740)q('#home-activity').click()")
    wait("!!q('.mail-excerpt') && !!q('.state-count')")
    assert js("q('.status-line .name').textContent==='SampleAgent'")
    js("q('.state-count').click()")
    assert js("q('.state-history').childElementCount===2 && !q('.state-history').hidden")
    js("q('[data-kind=state]').click()")
    assert js("document.querySelectorAll('.status-line').length===3")
    js("q('[data-kind=mail]').click();q('#activity').scrollTop=18;window.startY=q('.mail-route').getBoundingClientRect().top;q('.mail-toggle').click()")
    wait("q('#message-body').textContent.includes('Fixture message body')")
    assert js("q('.mail-route').getBoundingClientRect().top===startY && !q('#message-sheet').matches(':modal')")
    assert js("innerWidth<740 || !!q('#net').offsetHeight")
    js("window.kept=q('#message-body').firstChild;window.row=q('.expanded')")
    timeline['mail'].insert(0,dict(state['mail'],key='f'*32,event_at=time.time()+10))
    js('OrreryMobileAgents.refresh()')
    wait("document.querySelectorAll('.activity-mail').length===33")
    assert js("q('.expanded')===row && q('#message-body').firstChild===kept && Math.abs(row.getBoundingClientRect().top-startY)<1")
    js("row.click()")
    assert js("!q('#message-sheet').open")
    assert len([url for url in state['get_calls'] if url.startswith('/view/message?') and 'mode=subject' not in url]) == 1


@pytest.mark.parametrize('phone', [(360,800)], indirect=True)
def test_all_limits_people_without_hiding_reviews_or_mail(phone):
    _, js, wait, state = phone
    page(phone)
    snap = state['snapshot']
    names = ['Person'+str(i) for i in range(25)]
    changes = snap['timeline']['states'] = [
        dict(name=name, observed_at=time.time()-i, to='work') for i,name in enumerate(names)]
    changes[-2]['to'], changes[-1]['to'] = 'ask', 'question'
    snap['agents'] = [dict(snap['agents'][0],name=e['name'],act_state=e['to']) for e in changes]
    state['mail_page'] = [dict(e,subject='Long subject '*5,excerpt='First line') for e in snap['timeline']['mail']]
    js("q('#home-activity').click();window.polling=OrreryMobileAgents.refresh()")
    wait("!!q('.more-states') && !!q('.mail-title')")
    assert js("[...document.querySelectorAll('.status-line .name')].map(n=>n.textContent)") == names[-2:]+names[:1]
    assert js("q('.more-states').textContent.startsWith('+22') && document.querySelectorAll('.activity-mail')[2].getBoundingClientRect().bottom<=q('#activity').getBoundingClientRect().bottom")
    assert js("!q('#attention').offsetHeight")
    js("q('[data-kind=mail]').click()")
    assert js("q('#attention .activity-person').offsetWidth>0 && !q('#attention .icon-button') && document.querySelectorAll('.activity-mail')[3].getBoundingClientRect().bottom<=q('#activity').getBoundingClientRect().bottom")
    js("q('[data-kind=all]').click();q('.more-states').click()")
    changes[0]['to']='wait'
    js("window.polling=OrreryMobileAgents.refresh()")
    wait("q('.status-line:not(.review) .event-state').textContent==='Now waiting'")
    assert js("document.querySelectorAll('.status-line').length===25 && q('.more-states').ariaExpanded==='true'")
    js("q('.more-states').click()")
    changes[0]['to']=changes[1]['to']='ask'
    js("window.polling=OrreryMobileAgents.refresh()")
    wait("document.querySelectorAll('.status-line.review').length===4")
    js("q('[data-kind=state]').click()")
    assert js("document.querySelectorAll('.status-line').length===25 && !q('.more-states') && q('#attention').offsetHeight")
    # One request predates the period and the other changed since the last observation.
    changes.pop()
    changes[-1]['to']='question'
    js("q('[data-kind=all]').click();window.polling=OrreryMobileAgents.refresh()")
    wait("document.querySelectorAll('#attention .attention-row:not([hidden])').length===2")
    js("q('#attention .event-state').click()")
    assert js("q('#agent-filter').textContent.startsWith('Person23') && q('#attention').offsetHeight>0")


def test_legacy_preview_rejection_is_cached(phone):
    _, js, wait, state = phone
    page(phone)
    state.update(legacy_mail=True,mail=state['snapshot']['timeline']['mail'][0])
    js("q('#home-activity').click()")
    wait("settled('activity') && !!q('.mail-compact')")
    js("OrreryMobileAgents.refresh()")
    js("OrreryMobileAgents.refresh()")
    js("q('.mail-compact').click()")
    wait("q('#message-body').textContent.includes('Fixture message body')")
    assert len([url for url in state['get_calls'] if 'preview=1' in url])==1


def test_activity_tabs_and_scroll(phone):
    client, js, wait, state = phone
    touch = page(phone)

    def tap(selector):
        x, y = js(f"""(()=>{{const r=q('{selector}').getBoundingClientRect();
            return [r.x+r.width/2,r.y+r.height/2]}})()""")
        client.call('Input.dispatchTouchEvent', type='touchStart', touchPoints=[dict(id=1, x=x, y=y)])
        touch('End')

    tap('#home-activity')
    wait("settled('activity')")
    # Re-apply the same viewport override after navigation so Chromium 149 on
    # macOS routes touch scroll gestures to overflow containers.
    width, height, scale = js("[innerWidth, innerHeight, devicePixelRatio]")
    client.call('Emulation.setDeviceMetricsOverride', width=width, height=height, deviceScaleFactor=scale, mobile=True)
    start = time.time()
    touch('Start', 610, at=start)
    touch('Move', 510, at=start+.3)
    touch('Move', 365, at=start+.6)
    touch('End', at=start+1)
    wait("q('#activity').scrollTop>0 && settled('activity')")
    js("q('#activity').scrollTop=180")
    wait("q('#activity').scrollTop===180")
    tap('#home-orbit')
    wait("settled('graph')")
    state['snapshot']['agents'][0]['act_state'] = 'work'
    js("OrreryMobileAgents.refresh()")
    tap('#home-activity')
    wait("settled('activity')")
    wait("q('#attention-count b').textContent==='0'")
    assert js("q('#activity').scrollTop") == 180
    js("history.back()")
    wait("settled('graph')")


def test_graph_pan_and_pinch_stay_in_orbit(phone):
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


def test_button_wobble_and_tablet_filters(phone):
    client, js, wait, _ = phone
    touch = page(phone)
    js("""window.center=selector=>{
        const r=document.querySelector(selector).getBoundingClientRect();
        return {id:1,x:r.x+r.width/2,y:r.y+r.height/2};
    }""")
    point = js("center('#home-activity')")
    client.call('Input.dispatchTouchEvent', type='touchStart', touchPoints=[point])
    client.call('Input.dispatchTouchEvent', type='touchMove', touchPoints=[dict(point,y=point['y']+7)])
    touch('End')
    wait("settled('activity')")
    js("q('#home-orbit').click()")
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
    js("q('#home-activity').click()")
    wait("settled('activity') && history.state?.orreryLayer===1")
    js("""q('#home-more').click();q('[data-home=split]').click()""")
    wait("!!document.querySelector('.workspace-roster [data-agent=SampleAgent]')")
    js("""document.querySelector('.workspace-roster [data-agent=SampleAgent]').click();
          document.querySelector('.workspace-picker .workspace-commit').click()""")
    assert js("main.classList.contains('workspace-active') && settled('graph')")
    wait("!history.state?.orreryLayer && !OrreryMobileMenus().length")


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
        controls = js("""['#home-orbit','#home-trees','#home-activity','#home-more'].map(
          s=>{const r=document.querySelector(s).getBoundingClientRect();return [r.left,r.top,r.right,r.bottom]})""")
        for i, (left, top, right, bottom) in enumerate(controls):
            assert 0 <= left < right <= width and 0 <= top < bottom <= height
            for x, y, end, base in controls[:i]:
                assert right <= x or end <= left or bottom <= y or base <= top, controls
        js("q('#home-activity').click()")
        wait("settled('activity')")
        assert js("""document.querySelector('#activity').clientHeight >=
            document.querySelector('.activity-head').offsetHeight + document.querySelector('.activity-mail').offsetHeight""")
        assert js("document.querySelector('#attention').scrollHeight>document.querySelector('#attention').clientHeight")
        js("history.back()")
        wait("settled('graph')")


def test_keyboard_and_landscape_reduced_motion(phone):
    client, js, wait, _ = phone
    page(phone)
    client.call('Emulation.setDeviceMetricsOverride', width=844, height=390, deviceScaleFactor=2, mobile=True)
    wait("innerHeight===390")
    client.call('Emulation.setEmulatedMedia', features=[dict(name='prefers-reduced-motion', value='reduce')])
    for tab, view in [('activity', 'activity'), ('orbit', 'graph')]:
        js(f"q('#home-{tab}').focus()")
        client.call('Input.dispatchKeyEvent', type='keyDown', key='Enter', text='\r')
        client.call('Input.dispatchKeyEvent', type='keyUp', key='Enter')
        assert js(f"settled('{view}')")


def test_activity_back_under_reader(phone):
    _, js, wait, _ = phone
    page(phone)
    js("q('#home-activity').click()")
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
    page(phone)
    event = state['snapshot']['timeline']['mail'][0]
    state.update(mail=event, mail_page=[dict(event,subject='SampleAgent status',excerpt='From SampleAgent')],message_body='Hello SampleAgent')
    js("q('#home-activity').click();OrreryMobileAgents.refresh()")
    wait("settled('activity') && !!q('.mail-title')")
    js("q('.mail-toggle').click();window.openMail=q('.expanded')")
    wait("q('#message-body').innerText.includes('Hello SampleAgent')")
    state['demo'] = dict(version=1, supported=True, on=True, words=['SampleAgent'],
                         identity=dict(users=['fixture'], hosts=['sample-host']))
    js('OrreryMobileDemo.refresh()')
    wait("window.OrreryDemo?.on && document.documentElement.dataset.demoSync==='ready'")
    assert js("q('.expanded')===openMail && q('#message-body').innerText.includes('Hello ***********')")
    assert js("Array.from(openMail.querySelectorAll('.name'),n=>n.textContent)") == ['***********','Peer']
    assert js("!document.querySelector('.mobile-sidebar').innerText.includes('SampleAgent')")
