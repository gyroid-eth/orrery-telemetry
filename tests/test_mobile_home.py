"""Phone home on the synthetic mobile relay."""
import pytest

from mobile_reader_browser import phone
from test_mobile_graph_updates import graph


def start(js, wait):
    js("OrreryMobileTerminal.close();window.q=s=>document.querySelector(s);"
       "window.tap=s=>q(s).click();window.panel=q('#orbit-controls')")
    wait("q('#home-tabs').offsetHeight===56")


def test_dock_and_more(phone):
    _, js, wait, _ = phone
    start(js, wait)
    assert js("q('#home-notice').hidden")
    js("tap('#home-trees');tap('#home-trees')")
    assert js("!q('.wt-view').hidden&&panel.hidden")
    js("tap('#home-activity')")
    assert js("!q('#activity').hidden")
    js("tap('#home-orbit');tap('#home-more')")
    assert js("q('.wt-view').hidden&&panel.hidden")
    assert js("[...document.querySelectorAll('#home-menu [data-home]')].map(b=>b.firstChild.textContent.trim())")==[
        '+ New agent', 'Find agent', 'Split view', 'Machine resources', 'Computer', 'Theme', 'Usage & Info']
    js("window.was=document.documentElement.dataset.colorTheme;tap('[data-home=theme]')")
    wait("document.documentElement.dataset.colorTheme!==was")
    assert js("!q('#home-menu').hidden")
    js("tap('[data-home=theme]');tap('#home-shade')")
    assert js("q('#home-menu').hidden")


def test_orbit_controls(phone):
    client, js, wait, state = phone
    graph(js, wait, state, 3)
    start(js, wait)
    js("testNetwork.userView=false;testNetwork.fit();tap('#home-orbit')")
    wait("panel.offsetHeight===321")
    assert js("q('#orbit-adjust').getBoundingClientRect().bottom<=panel.getBoundingClientRect().bottom")
    js("tap('#orbit-all');tap('#orbit-adjust')")
    assert js("!panel.hidden&&testNetwork.mode==='all'")
    js("let width=q('#orbit-detail input');width.value=1.2;width.dispatchEvent(new Event('input'))")
    assert js("testNetwork.params.LWMUL===1.2&&!panel.hidden")
    js("tap('#orbit-back');tap('#orbit-focus')")
    wait("testNetwork.mode==='focus'&&q('#gsvg .node')")
    wait("""(()=>{const r=q('#gsvg .node .ring').getBoundingClientRect();
        return !!document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)?.closest('.node')})()""")
    js("tap('#orbit-done')")
    assert js("panel.hidden")
    client.call('Emulation.setTouchEmulationEnabled', enabled=True)
    for action,y in [('touchStart',795),('touchMove',744),('touchEnd',None)]:
        client.call('Input.dispatchTouchEvent',type=action,touchPoints=[dict(x=72,y=y,id=1)] if y else [])
    wait("!panel.hidden")
    js("q('#orbit-range').value=0;q('#orbit-range').dispatchEvent(new Event('input'))")
    wait("performance.getEntriesByType('resource').some(r=>r.name.includes('/view/snapshot?')&&r.name.includes('m15'))")
    assert js("!panel.hidden&&q('#time-window').value==='0'")


@pytest.mark.parametrize('phone',[{'agent_fields':{'act_state':'question'}}],indirect=True)
def test_home_attention(phone):
    _, js, wait, state = phone
    start(js, wait)
    wait("!q('#home-notice').hidden")
    assert js("q('#home-notice').innerText.includes('Needs an answer')")
    js("tap('#home-notice button')")
    wait("!q('#activity').hidden&&q('#home-notice').hidden")
    assert not state.get('sent')


def test_all_active_fits_above_panel_without_resetting_manual_view(phone):
    _, js, wait, state = phone
    state['snapshot']['agents'][0]['act_state'] = 'wait'
    graph(js, wait, state, 21)
    start(js, wait)
    js("tap('#home-orbit');tap('#orbit-all')")
    wait("testNetwork.map.size===21&&testNetwork.raf===0", 20)
    js("""window.fits=bottom=>{
        const name=q('.focus-name-badges span').getBoundingClientRect();
        return name.width>30&&name.height>12&&name.bottom<=bottom&&
          [...document.querySelectorAll('#gsvg .node .ring')].every(e=>{
            const r=e.getBoundingClientRect();
            return r.left>=8&&r.right<=382&&r.top>=60&&r.bottom<=bottom&&
              (r.right<name.left||r.left>name.right||r.bottom<name.top||r.top>name.bottom);
          });
    }""")
    assert js("fits(panel.getBoundingClientRect().top)")
    js("tap('#orbit-done')")
    assert js("fits(q('#home-tabs').getBoundingClientRect().top)")
    diameter = js("2*testNetwork.params.NSIZE*testNetwork.view.k")
    print('All active diameter', diameter)
    assert 30 <= diameter <= 34
    js("testNetwork.zoom(1.1);window.view=JSON.stringify(testNetwork.view);tap('#home-orbit')")
    assert js("JSON.stringify(testNetwork.view)===view")
    wait("testNetwork.labelBottom<=panel.getBoundingClientRect().top-8")
    js("tap('#orbit-back')")
    assert js("panel.hidden&&JSON.stringify(testNetwork.view)===view")
    wait("testNetwork.labelBottom===null")
    state['snapshot']['agents'][0]['act_state'] = 'question'
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("!q('#home-notice').hidden&&testNetwork.labelBottom===q('#home-notice').getBoundingClientRect().top-8")
    assert js("JSON.stringify(testNetwork.view)===view")
    state['snapshot']['agents'][0]['act_state'] = 'wait'
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("q('#home-notice').hidden&&testNetwork.labelBottom===null")
    assert js("JSON.stringify(testNetwork.view)===view")


def test_tap_face_and_empty_space_while_adjusting(phone):
    from test_mobile_graph_navigation import focus_graph, node_point
    client, js, wait, state = phone
    focus_graph(js, wait, state)
    start(js, wait)
    js("tap('#home-orbit')")
    client.call('Emulation.setTouchEmulationEnabled', enabled=True)

    def touch(point):
        client.call('Input.dispatchTouchEvent', type='touchStart', touchPoints=[dict(point, id=1)])
        client.call('Input.dispatchTouchEvent', type='touchEnd', touchPoints=[])

    point = node_point(js, wait, 'SampleAgent')
    assert point['y'] < js("panel.getBoundingClientRect().top")
    touch(point)
    wait("testNetwork.selected==='SampleAgent'&&!panel.hidden")
    touch(dict(x=4, y=81))
    wait("panel.hidden")


def test_demo_remasks_open_computer_and_menu(phone):
    _, js, wait, _ = phone
    start(js, wait)
    js("tap('#home-more');window.hostLabel=q('[data-home=computer] small')")
    assert js("hostLabel.textContent===location.hostname")
    js("document.documentElement.dataset.demo='on'")
    wait("hostLabel.textContent==='•••'")
    js("document.documentElement.dataset.demo='off'")
    wait("hostLabel.textContent===location.hostname")
    js("tap('[data-home=computer]')")
    assert js("q('.home-address').textContent===location.host")
    js("document.documentElement.dataset.demo='on'")
    wait("q('.home-address').textContent==='•••'&&hostLabel.textContent==='•••'")
    assert js("!q('#phone-home').textContent.includes(location.hostname)")


@pytest.mark.parametrize('tab', ['activity', 'trees'])
@pytest.mark.parametrize('back', ["tap('#orbit-back')", 'history.back()'])
def test_more_returns_through_parents(phone, tab, back):
    _, js, wait, _ = phone
    start(js, wait)
    js(f"tap('#home-{tab}');tap('#home-more');tap('[data-home=info]')")
    wait("q('#orbit-detail strong')?.textContent==='Usage & Info'")
    js("tap('#orbit-detail button:last-child')")
    wait("q('#orbit-detail strong')?.textContent==='Graph details'")
    js(back)
    wait("q('#orbit-detail strong')?.textContent==='Usage & Info'")
    js(back)
    wait("!q('#home-menu').hidden&&panel.hidden")
    js("tap('#home-shade')")
    wait(f"q('#home-{tab}').ariaPressed==='true'&&panel.hidden")


@pytest.mark.parametrize('state_name', ['work', 'wait'])
def test_home_roster_refresh_same_count(phone, state_name):
    _, js, wait, state = phone
    state['snapshot']['agents'][0]['act_state'] = state_name
    graph(js, wait, state, 2)
    start(js, wait)
    js(f"tap('#home-orbit');tap('#orbit-{state_name}')")
    wait("!!q('#orbit-detail [data-name=Agent1]')")
    state['snapshot']['agents'][1]['name'] = 'Replacement'
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("!!q('#orbit-detail [data-name=Replacement]')")
    assert js("!q('#orbit-detail [data-name=Agent1]')")
    state['snapshot']['agents'][1].update(running=False, state='gone', act_state=None)
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("!q('#orbit-detail [data-name=Replacement]')&&q('#orbit-detail button:last-child').textContent.endsWith(': 1')")
    js("tap('#orbit-detail button:last-child')")
    wait("!!q('#orbit-detail [data-name=Replacement]')")
    state['snapshot']['agents'][1]['name'] = 'OtherExited'
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("!!q('#orbit-detail [data-name=OtherExited]')")
    assert js("!q('#orbit-detail [data-name=Replacement]')")
    assert js("!panel.hidden")


def test_new_agent_top_edge_opens_form(phone):
    from dashboard.mobile_spawn import MobileSpawn
    from test_mobile_spawn import local_catalog

    client, js, wait, state = phone
    state['spawn_catalog'] = MobileSpawn(local_catalog, None, None).catalog('fixture', configurable=True)
    start(js, wait)
    wait("!q('#mobile-new-agent').hidden")
    js("tap('#home-more');Promise.all(q('#home-menu').getAnimations().map(a=>a.finished))")
    point = js("""(()=>{
        const handle=q('#home-menu .home-handle').getBoundingClientRect();
        const launch=q('[data-home=new]').getBoundingClientRect();
        return {gap:launch.top-handle.bottom,x:launch.left+launch.width/2,y:launch.top+2};
    })()""")
    assert point.pop('gap') >= 0
    for event in ['mousePressed','mouseReleased']:
        client.call('Input.dispatchMouseEvent', type=event, button='left', clickCount=1, **point)
    wait("q('#spawn-sheet').open&&!q('#spawn-editor').hidden")
    assert not state.get('spawn_requests')
