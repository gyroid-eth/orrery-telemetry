"""The original graph opens a verified Reader and supports name/role search."""
import base64
import json
import os
import time
from pathlib import Path

import pytest

from mobile_reader_browser import phone
from test_mobile_graph_updates import graph


@pytest.mark.parametrize(('mail','spawn'),[(True,False),(True,True),(False,True)],
                         ids=['mail-only','mail-over-parent','parent-only'])
def test_mail_edges_open_from_real_touch_even_over_a_parent_line(phone,mail,spawn):
    client,js,wait,state=phone
    graph(js,wait,state,2)
    event=dict(key='a'*32,source='Agent0',target='Agent1',kind='to',event_at=time.time())
    state['mail']=event
    state['snapshot']['graph'].update(
        edges=[dict(source='Agent0',target='Agent1',kind='to',count=1)] if mail else [],
        spawn=[dict(source='Agent0',target='Agent1',local=True)] if spawn else [],
    )
    js('testNetwork.update('+json.dumps(state['snapshot'])+');testNetwork.pause();testNetwork.hot=0;'
       '[...testNetwork.map.values()].forEach((node,i)=>{node.x=175+i*210;node.y=220});'
       'OrreryNetworkCore.paint(testNetwork.map,testNetwork.elements,testNetwork.params.NSIZE);testNetwork.fit()')
    point=js("""(() => {
        const edge=document.querySelector('#gsvg .edge-hit');
        const midpoint=attr=>(Number(edge.getAttribute(attr+'1'))+Number(edge.getAttribute(attr+'2')))/2;
        const p=new DOMPoint(midpoint('x'),midpoint('y')).matrixTransform(edge.getScreenCTM());
        return {x:p.x,y:p.y};
    })()""")
    client.call('Emulation.setTouchEmulationEnabled',enabled=True)
    client.call('Input.dispatchTouchEvent',type='touchStart',touchPoints=[dict(point,id=1)])
    client.call('Input.dispatchTouchEvent',type='touchEnd',touchPoints=[])
    if mail:
        wait("document.querySelector('#pair-sheet').open&&document.querySelector('#pair-events .mail-route')!==null")
        assert js("document.querySelector('#pair-title').textContent")=='Agent0 ↔ Agent1'
        assert [url for url in state['get_calls'] if url.startswith('/view/mail?')]==[
            '/view/mail?window=day&a=Agent0&b=Agent1&direction=both']
    else:
        assert js("!document.querySelector('#pair-sheet').open&&!document.querySelector('#terminal-sheet').open")
        assert not any(url.startswith('/view/mail?') for url in state['get_calls'])


def test_pair_older_response_preserves_shared_message_sheet(phone):
    _, js, wait, state = phone
    graph(js, wait, state, 2)
    event = dict(key='a'*32, source='Agent0', target='Agent1', kind='to', event_at=time.time())
    state.update(mail=event, mail_next='c'*32)
    js("""window.q=s=>document.querySelector(s);
          const originalFetch=window.fetch;
          window.fetch=async (url,opts)=>{
            const response=await originalFetch(url,opts);
            if(String(url).startsWith('/view/mail?') && String(url).includes('cursor='))
              await new Promise(resolve=>window.releaseOlder=resolve);
            return response;
          };
          testNetwork.onMailPair('Agent0','Agent1')""")
    wait("!!q('#pair-events .mail-toggle') && !q('#pair-older').disabled")
    older = dict(event, key='b'*32, event_at=event['event_at']-60)
    state.update(mail_page=[older], mail_next=None)
    js("q('#pair-older').click()")
    wait("!!window.releaseOlder")
    js("q('#pair-events .mail-toggle').click()")
    wait("q('#message-body').textContent.includes('Fixture message body')")
    state.update(mail=older, message_body='Older message body')
    js("releaseOlder()")
    wait("!q('#pair-newer').disabled")
    js("q('#pair-events .mail-toggle').click()")
    assert js("!!q('#pair-events #message-sheet[open]')")
    wait("q('#message-body').textContent.includes('Older message body')")


def test_roles_use_the_existing_renderer_and_update_without_relayout(phone):
    client,js,wait,state=phone
    graph(js,wait,state)
    js("window.changed=structuredClone(testNetwork.snapshot);changed.agents[0].role='Coordinator';changed.agents[1].role='Review';testNetwork.update(changed)")
    assert js("testNetwork.elements.node.get('Agent0').grp.querySelector('.annot-lab').textContent")=='Coordinator'
    assert js("testNetwork.elements.node.get('Agent2').grp===savedNodes.get('Agent2')")
    assert js('testNetwork.raf===0&&testNetwork.hot===0')
    assert js("document.querySelector('.mobile-brand img').getAttribute('src')")=='/assets/orbit.svg'
    assert 'Fraunces' in js("getComputedStyle(document.querySelector('.mobile-brand strong')).fontFamily")
    assert 'IBM Plex Mono' in js('getComputedStyle(document.body).fontFamily')
    assert js("document.querySelector('.selected-agent')===null&&document.querySelector('#terminal-graph-entry')===null&&document.querySelector('#graph-panel>.legend')===null")
    assert js('document.documentElement.scrollWidth<=innerWidth')
    capture(client,'graph-with-roles')


def test_all_node_tap_opens_reader_and_returns_to_focus(phone):
    client,js,wait,state=phone
    graph(js,wait,state)
    # Restore SampleAgent so the fixture's selectable pane matches the tap.
    js("testNetwork.snapshot.agents[0].name='SampleAgent';testNetwork.update(testNetwork.snapshot);testNetwork.pause();testNetwork.fit()")
    js('new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))')
    wait("testNetwork.elements.node.get('SampleAgent').grp.querySelector('.pimg')===null")
    point=js("(()=>{const m=testNetwork.elements.node.get('SampleAgent').grp.getScreenCTM();return{x:m.e,y:m.f}})()")
    client.call('Input.dispatchTouchEvent',type='touchStart',touchPoints=[dict(point,id=1)])
    client.call('Input.dispatchTouchEvent',type='touchEnd',touchPoints=[])
    wait("document.querySelector('#terminal-sheet').open&&document.querySelector('[data-id=result]')!==null")
    assert [body for op,body in state['calls'] if op=='targets'][-1]['name']=='SampleAgent'
    js('OrreryMobileTerminal.close()')
    assert js("testNetwork.mode==='focus'&&testNetwork.selected==='SampleAgent'&&!testNetwork.userView")
    assert not any(op in {'prepare','commit'} for op,_ in state['calls'])


def graph_stops(wait,also='true'):
    # The layout may run for 150 frames. A shared, busy browser can draw fewer
    # than the 25 a second that would fit the usual 6 seconds.
    wait(also+'&&testNetwork.raf===0',timeout=20)


def focus_graph(js,wait,state):
    graph(js,wait,state,8)
    js("document.querySelector('#graph-past').click()")
    agents=state['snapshot']['agents']
    agents[0]['role']='Coordinator'
    agents[1].update(name='SampleAgent',role='Review')
    agents[6].update(state='finished',running=False,act_state=None)
    agents[7].update(state='retired',running=False,retired=True,act_state=None)
    edges=[dict(source='Agent0',target=a['name'],kind='to',count=100 if i==1 else 80-i*10)
           for i,a in enumerate(agents[1:7],1)]
    edges.extend(dict(source='SampleAgent',target=a['name'],kind='to',count=200 if i==7 else 110-i*10)
                 for i,a in enumerate(agents[2:],2))
    state['snapshot']['graph']['edges']=edges
    js('testNetwork.update('+json.dumps(state['snapshot'])+');testNetwork.selected="Agent0";document.querySelector("[data-mode=focus]").click()')
    graph_stops(wait)


def node_point(js,wait,name):
    # Let the compositor catch up after a layout/fit and the failed PNG's
    # initials fallback; these are actual touch inputs, not DOM clicks.
    js('new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))')
    wait("testNetwork.elements.node.get("+json.dumps(name)+").grp.querySelector('.pimg')===null")
    return js('(()=>{const m=testNetwork.elements.node.get('+json.dumps(name)+').grp.getScreenCTM();return{x:m.e,y:m.f}})()')


@pytest.mark.parametrize('theme',['dark','light'])
@pytest.mark.parametrize('pointer',['touch','mouse'])
def test_focus_peer_tap_changes_center_then_center_tap_opens_reader(phone,theme,pointer):
    client,js,wait,state=phone
    focus_graph(js,wait,state)
    if theme=='light':
        js((Path(__file__).resolve().parents[1]/'dashboard/theme_core.js').read_text())
        js("document.documentElement.dataset.colorTheme='light';Object.entries(AgentStackColorThemeCore.deriveWarmPaperLightTheme().cssVariables).forEach(([k,v])=>document.documentElement.style.setProperty(k,v))")
    assert 'Focus: tap a peer to focus' in js("document.querySelector('#gsvg').getAttribute('aria-label')")
    assert js("testNetwork.elements.node.get('Agent6').grp.classList.contains('finished')")
    assert js("testNetwork.elements.node.get('Agent7').grp.classList.contains('retired')")
    assert js("getComputedStyle(testNetwork.elements.node.get('Agent6').grp).opacity") == '0.55'
    assert js("getComputedStyle(testNetwork.elements.node.get('Agent7').grp).opacity") == '0.55'
    assert js("getComputedStyle(testNetwork.elements.node.get('Agent0').grp).opacity") != '0.55'
    assert js("testNetwork.map.size")==8
    assert js("testNetwork.elements.node.get('Agent0').grp.getAttribute('aria-label')")=='Open Reader for Agent0 · Coordinator'
    assert js("testNetwork.elements.node.get('SampleAgent').grp.getAttribute('aria-label')")=='Focus on SampleAgent · Review'
    capture(client,'focus-'+theme+'-'+pointer+'-before')
    calls=len(state['calls'])
    # Pointer activation must also clear any prior keyboard focus in the graph.
    js("testNetwork.elements.node.get('Agent0').grp.focus()")
    point=node_point(js,wait,'SampleAgent')
    if pointer=='touch':
        client.call('Input.dispatchTouchEvent',type='touchStart',touchPoints=[dict(point,id=1)])
        client.call('Input.dispatchTouchEvent',type='touchEnd',touchPoints=[])
    else:
        client.call('Input.dispatchMouseEvent',type='mousePressed',button='left',clickCount=1,**point)
        client.call('Input.dispatchMouseEvent',type='mouseReleased',button='left',clickCount=1,**point)
    graph_stops(wait,"testNetwork.selected==='SampleAgent'")
    js('new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))')
    assert js("!document.querySelector('#gsvg').contains(document.activeElement)")
    assert js("document.querySelector('#gsvg :focus')===null")
    assert js("testNetwork.mode==='focus'&&!document.querySelector('#terminal-sheet').open&&!testNetwork.userView")
    assert js("[...testNetwork.map.keys()].sort()")==['Agent0','Agent2','Agent3','Agent4','Agent5','Agent6','Agent7','SampleAgent']
    assert len(state['calls'])==calls
    assert js("document.querySelector('#gsvg .selnode').dataset.name")=='SampleAgent'
    assert js("testNetwork.elements.node.get('SampleAgent').grp.getAttribute('aria-label')")=='Open Reader for SampleAgent · Review'
    assert js("testNetwork.elements.node.get('Agent0').grp.getAttribute('aria-label')")=='Focus on Agent0 · Coordinator'
    assert js("""(()=>{
      const v=testNetwork.fitPhone();
      if(!v || v.k*2*testNetwork.params.NSIZE>33.01)return false;
      return ['vx','vy','k'].every(key=>Math.abs(v[key]-testNetwork.view[key])<.001);
    })()""")
    capture(client,'focus-'+theme+'-'+pointer+'-after')
    point=node_point(js,wait,'SampleAgent')
    client.call('Input.dispatchTouchEvent',type='touchStart',touchPoints=[dict(point,id=1)])
    client.call('Input.dispatchTouchEvent',type='touchEnd',touchPoints=[])
    wait("document.querySelector('#terminal-sheet').open&&document.querySelector('[data-id=result]')!==null")
    assert [body for op,body in state['calls'] if op=='targets'][-1]['name']=='SampleAgent'
    capture(client,'focus-'+theme+'-'+pointer+'-center-reader')
    assert not any(op in {'prepare','commit'} for op,_ in state['calls'])


@pytest.mark.parametrize('key,code,keycode',[('Enter','Enter',13),(' ','Space',32)])
def test_focus_keyboard_keeps_focus_for_the_second_activation(phone,key,code,keycode):
    client,js,wait,state=phone
    focus_graph(js,wait,state)
    js("testNetwork.elements.node.get('SampleAgent').grp.focus()")
    for step in range(2):
        client.call('Input.dispatchKeyEvent',type='keyDown',key=key,code=code,windowsVirtualKeyCode=keycode)
        client.call('Input.dispatchKeyEvent',type='keyUp',key=key,code=code,windowsVirtualKeyCode=keycode)
        if step==0:
            assert js("testNetwork.selected==='SampleAgent'&&!document.querySelector('#terminal-sheet').open")
            assert js("document.activeElement===testNetwork.elements.node.get('SampleAgent').grp")
            assert js("document.activeElement.getAttribute('aria-label')")=='Open Reader for SampleAgent · Review'
    wait("document.querySelector('#terminal-sheet').open&&document.querySelector('[data-id=result]')!==null")


@pytest.mark.parametrize('gesture',['drag','cancel','pinch'])
def test_focus_gestures_do_not_change_center_or_open_reader(phone,gesture):
    client,js,wait,state=phone
    focus_graph(js,wait,state)
    point=node_point(js,wait,'SampleAgent')
    first=dict(point,id=1)
    client.call('Input.dispatchTouchEvent',type='touchStart',touchPoints=[first])
    if gesture=='drag':
        client.call('Input.dispatchTouchEvent',type='touchMove',touchPoints=[dict(first,x=point['x']+35,y=point['y']+20)])
    elif gesture=='pinch':
        second=dict(point,id=2,x=point['x']+20)
        client.call('Input.dispatchTouchEvent',type='touchStart',touchPoints=[first,second])
        client.call('Input.dispatchTouchEvent',type='touchMove',touchPoints=[dict(first,x=point['x']-15),dict(second,x=point['x']+35)])
    client.call('Input.dispatchTouchEvent',type='touchCancel' if gesture=='cancel' else 'touchEnd',touchPoints=[])
    assert js("testNetwork.selected==='Agent0'&&!document.querySelector('#terminal-sheet').open")


def test_search_matches_role_and_focus_is_separate_from_opening_reader(phone):
    client,js,wait,state=phone
    graph(js,wait,state,18)
    js("document.querySelector('#graph-search-toggle').click()")
    js("window.changed=structuredClone(testNetwork.snapshot);changed.agents.forEach(a=>a.role='Review');changed.agents[1].role='Coordinator';testNetwork.update(changed);testNetwork.pause();document.querySelector('#agent-search').value='coordin';document.querySelector('#agent-search').dispatchEvent(new Event('input'))")
    assert js("document.querySelectorAll('.agent-result-open').length")==1
    assert js("document.querySelector('.agent-result-open strong').textContent")=='Agent1'
    js("document.querySelector('.agent-result-focus').click();testNetwork.pause()")
    assert js("testNetwork.mode==='focus'&&testNetwork.selected==='Agent1'")
    assert js("document.querySelector('#agent-results').hidden&&!document.querySelector('#terminal-sheet').open")
    js("document.querySelector('#agent-search').value='review';document.querySelector('#agent-search').dispatchEvent(new Event('input'))")
    assert js("document.querySelectorAll('.agent-result-open').length")==17
    assert js("document.querySelector('.agent-search-note').textContent")=='17 matching agents'
    capture(client,'search-by-role')
    js("document.querySelector('#search-clear').click()")
    assert js("document.querySelector('#agent-results').hidden&&document.activeElement.id==='agent-search'")


def test_search_uses_raw_identity_and_drag_does_not_open_reader(phone):
    client,js,wait,state=phone
    graph(js,wait,state)
    # A spy at the Reader boundary checks the real graph/search adapter's
    # I/A argument independently of visible labels and target selection.
    js("window.opened=[];window.expectedIdentity={mail_instance_id:'a'.repeat(32),mail_agent_id:7};OrreryMobileIdentity.forName=name=>name==='Agent0'?expectedIdentity:null;OrreryMobileTerminal.open=(...args)=>opened.push(args.slice(0,2));document.querySelector('#agent-search').value='Agent0';document.querySelector('#agent-search').dispatchEvent(new Event('input'));document.querySelector('.agent-result-open strong').textContent='Masked';document.querySelector('.agent-result-open').click()")
    assert js('opened')==[['Agent0',dict(mail_instance_id='a'*32,mail_agent_id=7)]]
    js("document.querySelector('#search-clear').click();testNetwork.fit();window.opened=[]")
    js('new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))')
    point=js("(()=>{const m=testNetwork.elements.node.get('Agent0').grp.getScreenCTM();return{x:m.e,y:m.f}})()")
    client.call('Input.dispatchMouseEvent',type='mousePressed',button='left',clickCount=1,**point)
    client.call('Input.dispatchMouseEvent',type='mouseMoved',button='left',buttons=1,x=point['x']+35,y=point['y']+20)
    client.call('Input.dispatchMouseEvent',type='mouseReleased',button='left',clickCount=1,x=point['x']+35,y=point['y']+20)
    assert js('opened')==[]
    js("OrreryMobileTerminal.available=()=>false;testNetwork.elements.node.get('Agent0').grp.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}))")
    assert js("!document.querySelector('#graph-reader-status').hidden")
    assert js('opened')==[]


@pytest.mark.parametrize('phone', [(900, 800)], indirect=True)
def test_graph_tools_fold_into_one_goo_menu_and_outside_press_closes(phone):
    client,js,wait,state=phone
    graph(js,wait,state)
    # Tablet home hides the graph toolbar until the graph is expanded.
    js("Object.defineProperty(document,'fullscreenEnabled',{configurable:true,value:false});document.querySelector('#graph-fullscreen').click()")
    wait("document.documentElement.classList.contains('graph-fullscreen')")
    wait("document.querySelector('.graph-toolbar-actions.goo')!==null")
    wait("!document.querySelector('.goo-item[title=\"Select agents on the graph\"]').hidden")
    assert js("[...document.querySelectorAll('.goo-item')].map(b=>b.id||b.title)")==[
        'Select agents on the graph','graph-search-toggle','settings-btn','graph-fullscreen']
    assert js("getComputedStyle(document.querySelector('.goo-item')).visibility")=='hidden'
    assert js("document.querySelector('.graph-toolbar-actions').getBoundingClientRect().width")==44
    js("document.querySelector('.goo-trigger').click()")
    wait("document.querySelector('.graph-toolbar-actions').classList.contains('is-open')")
    assert js("[...document.querySelectorAll('.goo-item')].every(b=>getComputedStyle(b).visibility==='visible')")
    assert js("document.querySelector('.goo-trigger').getAttribute('aria-expanded')")=='true'
    client.call('Input.dispatchMouseEvent',type='mousePressed',button='left',clickCount=1,x=20,y=700)
    client.call('Input.dispatchMouseEvent',type='mouseReleased',button='left',clickCount=1,x=20,y=700)
    wait("!document.querySelector('.graph-toolbar-actions').classList.contains('is-open')")
    js("document.querySelector('.goo-trigger').click()")
    wait("document.querySelector('.graph-toolbar-actions').classList.contains('is-open')")
    js("document.querySelector('#graph-search-toggle').click()")
    wait("!document.querySelector('#graph-search').hidden")
    assert js("!document.querySelector('.graph-toolbar-actions').classList.contains('is-open')")
    assert js("document.activeElement.id")=='agent-search'
    js("document.querySelector('#graph-search-toggle').click()")
    wait("document.querySelector('#graph-search').hidden")


def test_expanded_graph_fits_both_orientations_and_back_closes_reader_first(phone):
    client,js,wait,state=phone
    graph(js,wait,state)
    js("Object.defineProperty(document,'fullscreenEnabled',{configurable:true,value:false});document.querySelector('#graph-fullscreen').click()")
    wait("document.documentElement.classList.contains('graph-fullscreen')")
    for width,height in [(390,844),(844,390)]:
        client.call('Emulation.setDeviceMetricsOverride',width=width,height=height,deviceScaleFactor=2,mobile=True)
        js('new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))')
        assert js("""(() => {
            const net=document.querySelector('#net');
            const r=net.getBoundingClientRect(), b=net.querySelector('[data-mode=all]').getBoundingClientRect();
            return r.height>120&&r.x>=0&&r.y>=0&&r.right<=innerWidth&&r.bottom<=innerHeight
                &&b.bottom<=r.bottom&&b.right<=r.right;
        })()""")
    js("testNetwork.elements.node.get('Agent0').grp.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}))")
    wait("document.querySelector('#terminal-sheet').open")
    js('history.back()')
    wait("!document.querySelector('#terminal-sheet').open")
    assert js("document.documentElement.classList.contains('graph-fullscreen')")
    js('history.back()')
    wait("!document.documentElement.classList.contains('graph-fullscreen')")


@pytest.mark.parametrize('phone', [(360, 780)], indirect=True)
@pytest.mark.parametrize('peer', [False, True], ids=['local', 'peer'])
@pytest.mark.parametrize('chatgpt', [False, True])
def test_mail_only_node_opens_filtered_mail(phone, peer, chatgpt):
    from dashboard.mobile_projection import project_agent

    client, js, wait, state = phone
    name = 'Muse@Beta' if peer else 'Agent0'
    if not peer:
        state['snapshot']['agents'][0] = project_agent(dict(
            name='Agent0', program='orrery-chatgpt' if chatgpt else 'orrery-dot',
            running=True, terminal=False, lifecycle='persistent'))
    event = dict(key='a'*32, source=name, target='Reader', kind='to', event_at=time.time())
    state['mail_page'] = state['snapshot']['timeline']['mail'] = [
        event, dict(event, key='b'*32, source='Muse' if peer else 'Other')]
    graph(js, wait, state, 1)
    if peer:
        snap = dict(configured=True, machines=[
            dict(id='a', name='Alpha', slug='alpha', isLocal=True),
            dict(id='b', name='Beta', slug='beta', isLocal=False)],
            agents=[dict(name='Muse', qualified_name=name, machine_id='b', machine_slug='beta',
                         isLocal=False, program='orrery-chatgpt' if chatgpt else 'orrery-muse', running=True)], messages=[])
        state['peer_snapshot'] = snap
        state['peer_relay'] = {'beta': {'mail': [dict(event, key='c'*32, source='Muse')]}}
        js('testNetwork.peerSnap='+json.dumps(snap)+';testNetwork.update(testNetwork.snapshot)')
    js('testNetwork.pause();testNetwork.fit()')
    point = node_point(js, wait, name)
    state['get_calls'].clear()
    if peer:
        # Check every painted state, including the local rows before the peer replies.
        js("""window.activityFrames=[];
          requestAnimationFrame(function record(){
            if(window.stopRecording)return;
            if(!document.querySelector('#activity').hidden)
              activityFrames.push(!!document.querySelector('[data-event="'+'b'.repeat(32)+'"].activity-mail'));
            requestAnimationFrame(record);
          })""")
    client.call('Input.dispatchTouchEvent', type='touchStart', touchPoints=[dict(point, id=1)])
    client.call('Input.dispatchTouchEvent', type='touchEnd', touchPoints=[])
    wait("document.querySelector('#terminal-sheet').open || !document.querySelector('#activity').hidden")
    js('document.fonts.ready.then(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))))')
    capture(client, 'mail-only-'+('peer' if peer else 'local'))
    assert not js("document.querySelector('#terminal-sheet').open")
    assert js("document.querySelector('#agent-filter').textContent") == name+' ×'
    assert js("document.querySelector('[data-kind=mail]').getAttribute('aria-pressed')") == 'true'
    expected = [event['key']] + (['c'*32] if peer else [])
    wait("document.querySelectorAll('.activity-mail').length==="+str(len(expected)))
    assert sorted(js("Array.from(document.querySelectorAll('.activity-mail'),b=>b.dataset.event)")) == expected
    if peer:
        wait("activityFrames.length>0")
        js("window.stopRecording=true")
        assert not js("activityFrames.some(Boolean)")
        # The name can leave the selected period while its filter is still active.
        js("testNetwork.peerSnap.agents=[];testNetwork.update(testNetwork.snapshot)")
        tap_mail_target(client, js, wait, '[data-kind=all]')
        wait("document.querySelector('[data-kind=all]').getAttribute('aria-pressed')==='true'")
        assert js("!document.querySelector('#agent-filter').hidden")
        assert sorted(js("Array.from(document.querySelectorAll('.activity-mail'),b=>b.dataset.event)")) == expected
    assert not any('/conversation?' in url or '/terminal/' in url for url in state['get_calls'])


def tap_mail_target(client, js, wait, selector):
    element = 'document.querySelector('+json.dumps(selector)+')'
    wait(element+'?.getBoundingClientRect().width>0')
    js('new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))')
    point = js('(()=>{const b='+element+'.getBoundingClientRect();return {x:b.x+b.width/2,y:b.y+b.height/2}})()')
    client.call('Input.dispatchTouchEvent', type='touchStart', touchPoints=[dict(point, id=1)])
    client.call('Input.dispatchTouchEvent', type='touchEnd', touchPoints=[])


@pytest.mark.parametrize('phone', [(1180,820), (820,1180), (390,844)], indirect=True)
@pytest.mark.parametrize('via_pair', [False, True])
def test_message_reader_replaces_mail_layers(phone, via_pair):
    client, js, wait, state = phone
    width = js('innerWidth')
    names = ['SampleAgent', 'OtherAgent']
    if via_pair:
        names.reverse()
    event = dict(key='c'*32, source=names[0], target=names[1], kind='to', event_at=time.time())
    state['mail'] = event
    state['snapshot']['timeline']['mail'] = [event]
    graph(js, wait, state, 2)
    client.call('Emulation.setTouchEmulationEnabled', enabled=True)
    if via_pair:
        js('testNetwork.onMailPair("OtherAgent","SampleAgent")')
        tap_mail_target(client, js, wait, '#pair-events .mail-toggle')
    else:
        if width == 390:
            tap_mail_target(client, js, wait, '#home-activity')
            wait("!!document.querySelector('#mobile-main[data-mobile-view=activity]')")
        tap_mail_target(client, js, wait, '#events .activity-mail .mail-toggle')
    wait("document.querySelector('#message-body').textContent.includes('Fixture message body')")
    side = 2 if via_pair else 1
    tap_mail_target(client, js, wait, f'.expanded .activity-person:nth-of-type({side})')
    wait("!!document.querySelector('#terminal-sheet[open] [data-id=question]')")
    assert js("""!document.querySelector('#message-sheet[open],#pair-sheet[open],.terminal-mail-people')
        && !document.querySelector('#pair-events').childElementCount
        && !document.querySelector('#message-body').textContent""")
    if via_pair and (shots := os.environ.get('ORRERY_SHOT_DIR')):
        Path(shots).mkdir(parents=True, exist_ok=True)
        name = {1180:'ipad-landscape', 820:'ipad-portrait', 390:'phone'}[width]
        shot = client.call('Page.captureScreenshot', format='png', captureBeyondViewport=False)
        (Path(shots)/(name+'.png')).write_bytes(base64.b64decode(shot['data']))
    js('history.back()')
    wait("!document.querySelector('#terminal-sheet[open]')")
    assert js("!document.querySelector('#message-sheet[open],#pair-sheet[open]')")


@pytest.mark.parametrize('side', ['From', 'To'])
def test_mail_only_remote_detail_keeps_machine(phone, side):
    client, js, wait, state = phone
    graph(js, wait, state, 2)
    snap = dict(configured=True, machines=[
        dict(id='a', name='Alpha', slug='alpha', isLocal=True),
        dict(id='b', name='Beta', slug='beta', isLocal=False)],
        agents=[dict(name='Agent'+str(i), qualified_name='Agent'+str(i)+'@Beta', machine_id='b',
                     machine_slug='beta', isLocal=False, program=program, running=True)
                for i, program in enumerate(['orrery-dot','orrery-muse'])], messages=[])
    state['peer_snapshot'] = snap
    event = dict(key='c'*32, source='Agent0', target='Agent1', kind='to', event_at=time.time())
    state['peer_relay'] = {'beta': {'mail': [event]}}
    state['mail_page'] = [dict(event, key='d'*32)]
    js('testNetwork.peerSnap='+json.dumps(snap)+';testNetwork.update(testNetwork.snapshot)')
    client.call('Emulation.setTouchEmulationEnabled', enabled=True)
    tap_mail_target(client, js, wait, '#home-activity')
    wait("!!document.querySelector('#mobile-main[data-mobile-view=activity]')")
    tap_mail_target(client, js, wait, '[data-event="'+event['key']+'"] .mail-toggle')
    wait("document.querySelector('#message-subject').textContent==='Peer message'")
    idx = 0 if side=='From' else 1
    selector = '.expanded .activity-person:nth-of-type('+str(idx+1)+')'
    tap_mail_target(client, js, wait, selector)
    assert not js("document.querySelector('#terminal-sheet').open")
    assert not js("document.querySelector('#message-sheet').open")
    assert js("document.querySelector('#agent-filter').textContent.toLowerCase()")=='agent'+str(idx)+'@beta ×'
    assert js("Array.from(document.querySelectorAll('.activity-mail'),b=>b.dataset.event)")==[event['key']]


@pytest.mark.parametrize('route', ['roster', 'workspace', 'notification', 'search'])
def test_mail_only_entry_points(phone, route):
    client, js, wait, state = phone
    state['snapshot']['agents'][0].update(mail_only=True, provider='dot')
    graph(js, wait, state, 1)

    def tap(selector):
        tap_mail_target(client, js, wait, selector)

    if route == 'roster':
        tap('#entry-work')
        tap('#orbit-detail button')
    elif route == 'workspace':
        tap('#home-more')
        tap('[data-home=split]')
        wait("document.querySelector('.workspace-picker').open")
        capture(client, 'workspace-mail-picker')
        assert js("!document.querySelector('.workspace-agent-choice')")
        assert js("document.querySelector('.workspace-scopes button').getAttribute('aria-label')") == 'Live agents: 0'
        tap('[aria-label="Select from the graph"]')
        wait("document.querySelector('#mobile-main').classList.contains('workspace-picking')")
        js("testNetwork.userView=false;testNetwork.fit()")
        point = node_point(js, wait, 'Agent0')
        client.call('Input.dispatchTouchEvent', type='touchStart', touchPoints=[dict(point, id=1)])
        client.call('Input.dispatchTouchEvent', type='touchEnd', touchPoints=[])
    elif route == 'notification':
        js("location.hash='notify=Agent0'")
    else:
        tap('#home-more')
        tap('[data-home=find]')
        client.call('Input.insertText', text='Agent0')
        tap('.agent-result-open')
    wait("!document.querySelector('#activity').hidden && !document.querySelector('#agent-filter').hidden")
    assert js("document.querySelector('#agent-filter').textContent") == 'Agent0 ×'
    assert js("!document.querySelector('#terminal-sheet').open && !location.hash")


def test_ordinary_notification_stays_closed_without_terminal_or_history(phone):
    client, js, wait, state = phone
    js("OrreryMobileTerminal.close(true);sessionStorage.clear()")
    state.update(read_only=True, history_enabled=False)
    state['calls'].clear()
    state['get_calls'].clear()
    client.call('Page.addScriptToEvaluateOnNewDocument', source=(
        "document.addEventListener('orrery-mobile-input-ready',()=>window.inputChecked=true)"))
    client.call('Page.navigate', url=js('location.origin')+'/?cold=1#notify=SampleAgent')
    wait("window.inputChecked && OrreryMobileIdentity.roster()?.[0]?.name==='SampleAgent'")
    assert not js("OrreryMobileTerminal.available()")
    assert js("location.hash==='#notify=SampleAgent' && !document.querySelector('#terminal-sheet').open"
              " && document.querySelector('#activity').hidden")
    assert not any(op == 'targets' for op, _ in state['calls'])
    assert not any(url.startswith('/view/conversation?') for url in state['get_calls'])


def capture(client,name):
    folder=os.environ.get('MOBILE_GRAPH_CAPTURE_DIR')
    if folder:
        path=Path(folder);path.mkdir(parents=True,exist_ok=True)
        (path/(name+'.png')).write_bytes(base64.b64decode(client.call('Page.captureScreenshot',format='png')['data']))
