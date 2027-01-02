"""Phone home on the synthetic mobile relay."""
import pytest

from mobile_reader_browser import phone
from test_mobile_graph_updates import graph


def start(js, wait):
    js("OrreryMobileTerminal.close();window.q=s=>document.querySelector(s);"
       "window.tap=s=>q(s).click();window.panel=q('#orbit-controls')")
    wait("q('#home-tabs').offsetHeight>=44")


@pytest.mark.parametrize('case', ['idle', 'draft', 'terminal', 'other', 'peer', 'notify', 'history-first'])
def test_reader_late_capability(phone, case):
    client, js, wait, state = phone
    start(js, wait)
    wait("!history.state?.orreryEntry")
    endpoint = 'terminal' if case == 'history-first' else 'history'
    client.call('Page.addScriptToEvaluateOnNewDocument', source=f"""
        window.q=s=>document.querySelector(s);
        const originalFetch=window.fetch;
        window.fetch=async(url,...args)=>{{
          if(url==='/view/{endpoint}'&&!window.release)
            await new Promise(resolve=>window.release=resolve);
          return originalFetch(url,...args);
        }};""")
    client.call('Page.reload', ignoreCache=True)
    wait("!!window.release && window.OrreryMobileTerminal?.available()")
    state['get_calls'].clear()  # Discard the fixture's pre-reload Reader.
    if case == 'notify':
        js("location.hash='notify=SampleAgent'")
    else:
        js("OrreryMobileTerminal.open('SampleAgent')")
    if case == 'history-first':
        wait("!!q('[data-id=question]')")
    elif case != 'notify':
        wait("q('#terminal-text')?.disabled===false")
        if case == 'draft':
            js("q('#terminal-text').focus()")
            client.call('Input.insertText', text='Keep this draft')
        if case == 'terminal':
            js("q('#terminal-output').dispatchEvent(new WheelEvent('wheel',{bubbles:true}))")
        if case == 'other':
            state['targets'] = [dict(name='OtherAgent', pane_label='Other', choice='other', revision='other')]
            js("OrreryMobileTerminal.open('OtherAgent')")
        if case == 'peer':
            state['reader_peer'] = 'beta'
            js("""OrreryMobileProfile.target=()=>({agent:{name:'SampleAgent'},isRemote:true,
                baseName:'SampleAgent',machine:{slug:'beta'},relayPrefix:'/view/peer-relay/beta'});
                OrreryMobileTerminal.open('SampleAgent@beta')""")
    js("release()")
    wait("q('body>header>span').textContent==='History · Terminal'")
    if case in ('draft', 'terminal'):
        assert js("q('[data-tab=terminal]')?.ariaPressed==='true'")
        js("q('.reader-more').click();q('[data-tab=conversation]').click()")
    wait("!!q('[data-id=question]')")
    if case == 'peer':
        calls = [url for url in state['get_calls'] if '/view/conversation?' in url]
        assert calls and all(url.startswith('/view/peer-relay/beta/') for url in calls)
    wait("q('#terminal-text')?.disabled===false")
    assert js("q('#terminal-text')?.value") == ('Keep this draft' if case == 'draft' else '')
    assert js("q('.conversation-list').ariaLabel") == 'Conversation record for ' + (
        'OtherAgent' if case == 'other' else 'SampleAgent')
    assert js("history.state?.orreryConversation===true")
    js("history.back()")
    wait("!q('#terminal-sheet').open")


@pytest.mark.parametrize('endpoint', ['history', 'terminal'])
@pytest.mark.parametrize('failure', ['offline', '503', 'html', 'disabled', '401', '403', '404'])
def test_reader_rechecks_failed_capability(phone, endpoint, failure):
    client, js, wait, state = phone
    start(js, wait)
    wait("!history.state?.orreryEntry")
    if failure == 'disabled':
        if endpoint == 'history':
            state['history_enabled'] = False
        else:
            state['read_only'] = True
    client.call('Page.addScriptToEvaluateOnNewDocument', source=f"""
        window.q=s=>document.querySelector(s);
        document.addEventListener('orrery-mobile-input-ready',()=>window.checked=true);
        const originalFetch=window.fetch;
        window.attempts=0;
        window.fetch=async(url,...args)=>{{
          if(url==='/view/{endpoint}'&&++attempts===1){{
            const failure='{failure}';
            if(failure==='offline')throw new TypeError('offline');
            if(failure==='html')return new Response('<html>');
            if(failure!=='disabled')return new Response('',{{status:Number(failure)}});
          }}
          return originalFetch(url,...args);
        }};""")
    client.call('Page.reload', ignoreCache=True)
    wait("window.checked===true")
    assert js("attempts") == 1
    retry = failure in ('offline', '503', 'html')
    for _ in range(2):
        js("OrreryMobileTerminal.open('SampleAgent')")
        if retry or endpoint == 'terminal':
            wait("!!q('[data-id=question]')")
        if retry or endpoint == 'history':
            wait("q('#terminal-text')?.disabled===false")
        if not retry:
            assert js("attempts") == 1
        js("OrreryMobileTerminal.close()")
        wait("!history.state?.orreryEntry")
    if retry and endpoint == 'history':
        assert js("attempts") == 2


@pytest.mark.parametrize('case', ['both-failed', 'read-only', 'disabled'])
def test_reader_recovers_before_startup_when_no_entry_is_available(phone, case):
    client, js, wait, state = phone
    start(js, wait)
    wait("!history.state?.orreryEntry")
    snapshot = state['snapshot']
    snapshot['timeline']['states'] = [dict(name='SampleAgent', to='wait', observed_at=snapshot['observed_at'])]
    state['read_only'] = case != 'both-failed'
    state['history_enabled'] = case != 'disabled'
    client.call('Page.addScriptToEvaluateOnNewDocument', source=f"""
        window.q=s=>document.querySelector(s);
        window.counts={{'/view/history':0,'/view/terminal':0}};
        document.addEventListener('orrery-mobile-input-ready',()=>window.readyCounts={{...counts}});
        const originalFetch=window.fetch;
        window.fetch=async(url,...args)=>{{
          if(Object.hasOwn(counts,url)&&++counts[url]===1&&
             ('{case}'==='both-failed'||('{case}'==='read-only'&&url==='/view/history')))
            return new Response('',{{status:503}});
          return originalFetch(url,...args);
        }};""")
    client.call('Page.reload', ignoreCache=True)
    wait("!!window.readyCounts")
    assert js("readyCounts") == {'/view/history': 1 if case == 'disabled' else 2,
                                 '/view/terminal': 2 if case == 'both-failed' else 1}
    wait("!!q('#events .terminal-entry')")
    js("q('[data-view=activity]').click()")
    if case == 'disabled':
        assert js("q('#events .terminal-entry').disabled && !OrreryMobileTerminal.available()")
        return
    wait("q('#events .terminal-entry:enabled')?.offsetHeight>0")
    js("q('#events .terminal-entry').click()")
    wait("!!q('[data-id=question]')")
    assert js("OrreryMobileTerminal.inputAvailable()") == (case == 'both-failed')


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
    assert js("[...document.querySelectorAll('#home-menu [data-home]')].filter(b=>b.offsetWidth).map(b=>b.firstChild.textContent.trim())")==[
        '+ New agent', 'Find agent', 'Split view', 'Machine resources', 'Computer', 'Settings']
    js("tap('[data-home=settings]')")
    js("tap('[data-page=display]');window.was=document.documentElement.dataset.colorTheme;tap('[data-choice=light]')")
    wait("document.documentElement.dataset.colorTheme!==was")
    assert js("q('[data-choice=light]').offsetWidth && !q('[data-home=settings]').offsetWidth")
    js("tap('[data-choice=dark]');tap('#home-shade')")
    assert js("q('#home-menu').hidden")


@pytest.mark.parametrize("phone", [(320, 700), (1112, 834)], indirect=True)
def test_home_settings_back_and_dismiss(phone):
    client, js, wait, _ = phone
    js("OrreryMobileTerminal.close();window.q=s=>document.querySelector(s);window.tap=s=>q(s).click()")
    wait("q('#home-more').offsetWidth && !history.state?.orreryLayer")
    js("tap('#home-more');tap('[data-home=settings] .home-menu-plate')")
    wait("history.state?.orreryLayer===2 && document.activeElement===q('#home-settings-back')")
    assert js("q('#home-menu').scrollWidth===q('#home-menu').clientWidth")
    js("window.backButton=q('#home-settings-back');backButton.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true}))")
    assert js("getComputedStyle(backButton).outlineStyle==='none'")
    js("backButton.dispatchEvent(new KeyboardEvent('keydown',{key:'Tab',bubbles:true}))")
    assert js("getComputedStyle(backButton).outlineStyle==='solid'")
    js("tap('[data-page=pen]');tap('[data-home=sound]')")
    wait("history.state?.orreryLayer===3")
    assert js("q('[data-home=sound]').ariaChecked==='false' && q('[data-home=sound]').offsetWidth>0")
    js('history.back()')
    wait("history.state?.orreryLayer===2&&document.activeElement===q('[data-page=pen]')")
    for back in ("history.back()", "tap('#home-settings-back')"):
        js(back)
        wait("history.state?.orreryLayer===1 && document.activeElement===q('[data-home=settings]')")
        client.call('Input.dispatchKeyEvent', type='keyDown', key='Enter', text='\r')
        client.call('Input.dispatchKeyEvent', type='keyUp', key='Enter')
        wait("history.state?.orreryLayer===2 && document.activeElement===q('#home-settings-back')")
    js("tap('#home-shade')")
    wait("!history.state?.orreryLayer && document.activeElement===q('#home-more')")
    js("tap('#home-more')")
    wait("q('[data-home=settings]').offsetWidth && !q('[data-home=sound]').offsetWidth")
    js("tap('[data-home=settings]');Promise.all(q('#home-menu').getAnimations().map(a=>a.finished))")
    x, y = js("(()=>{const r=q('#home-menu .home-handle').getBoundingClientRect();return [r.x+r.width/2,r.y+16]})()")
    for event, dy in [('touchStart', 0), ('touchMove', 50), ('touchEnd', None)]:
        client.call('Input.dispatchTouchEvent', type=event, touchPoints=[] if dy is None else [dict(x=x,y=y+dy)])
    wait("q('#home-menu').hidden && !history.state?.orreryLayer && document.activeElement===q('#home-more')")


@pytest.mark.parametrize("phone", [(390, 844), (1180, 820)], indirect=True)
def test_home_menu_option_b_icons_and_layout(phone):
    _, js, wait, _ = phone
    js("OrreryMobileTerminal.close();window.q=s=>document.querySelector(s);"
       "window.tap=s=>q(s).click();window.panel=q('#orbit-controls')")
    wait("q('#home-more').offsetWidth>0 && q('#home-menu').hidden")
    js("tap('#home-more')")
    wait("!q('#home-menu').hidden && q('#home-menu').offsetHeight>0")
    js("Promise.all(q('#home-menu').getAnimations().map(a=>a.finished))")
    for theme in ('dark', 'light'):
        js(f"document.documentElement.dataset.colorTheme='{theme}'")
        wait("getComputedStyle(q('#home-menu .home-menu-plate')).backgroundColor===" +
             ("'rgba(244, 200, 117, 0.1)'" if theme == 'dark' else "'rgb(244, 236, 224)'"))
        data = js("""(()=>{
          const rect=e=>e.getBoundingClientRect();
          const textLeft=b=>{const r=document.createRange();r.selectNodeContents(b.firstChild);
            return r.getBoundingClientRect().left};
          const sheet=q('#home-menu'),newRow=q('[data-home=new]');
          const rows=['find','split','resources','computer','settings'].map(key=>{
            const b=q('#home-menu [data-home='+key+']'),plate=b.querySelector('.home-menu-plate'),
              svg=b.querySelector('svg'),small=b.querySelector('small');
            const range=document.createRange();range.selectNodeContents(b.firstChild);
            const smallRange=document.createRange();
            if(small)smallRange.selectNodeContents(small);
            const shape=svg.querySelector('circle,path,rect');
            return {key,left:rect(plate).left,width:rect(plate).width,height:rect(plate).height,
              radius:getComputedStyle(plate).borderRadius,bg:getComputedStyle(plate).backgroundColor,
              svgHidden:svg.getAttribute('aria-hidden'),plateHidden:plate.getAttribute('aria-hidden'),
              stroke:getComputedStyle(svg).strokeWidth,shapeStroke:shape?getComputedStyle(shape).strokeWidth:null,
              ink:getComputedStyle(svg).stroke,rowHeight:rect(b).height,
              rowOverflow:b.scrollWidth-b.clientWidth,whiteSpace:getComputedStyle(b).whiteSpace,
              lines:range.getClientRects().length,
              smallLines:small?smallRange.getClientRects().length:1,
              chevron:getComputedStyle(b,'::after').content};
          });
          return {axis:rect(newRow).left,newText:textLeft(newRow),
            sheetLeft:rect(sheet).left,sheetOverflow:sheet.scrollWidth-sheet.clientWidth,
            docOverflow:document.documentElement.scrollWidth-innerWidth,rows};
        })()""")
        assert [row['key'] for row in data['rows']] == ['find', 'split', 'resources', 'computer', 'settings']
        assert abs(data['axis'] - (data['sheetLeft'] + 18)) <= .5
        assert abs(data['newText'] - data['axis']) <= .5
        assert data['sheetOverflow'] <= 0 and data['docOverflow'] <= 0
        for row in data['rows']:
            assert abs(row['left'] - data['axis']) <= .5, row
            assert (row['width'], row['height'], row['radius']) == (26, 26, '50%'), row
            assert row['svgHidden'] == 'true' and row['plateHidden'] == 'true', row
            assert row['stroke'] == '1.5px' and row['shapeStroke'] == '1.5px', row
            assert row['rowHeight'] >= 44, row
            assert row['rowOverflow'] <= 0 and row['whiteSpace'] == 'nowrap', row
            assert row['lines'] == 1 and row['smallLines'] == 1, row
            assert row['chevron'] == '"›"', row
        if theme == 'dark':
            assert all(row['bg'] == 'rgba(244, 200, 117, 0.1)' and row['ink'] == 'rgb(230, 198, 141)'
                       for row in data['rows']), data['rows']
        else:
            assert all(row['bg'] == 'rgb(244, 236, 224)' and row['ink'] == 'rgb(107, 86, 58)'
                       for row in data['rows']), data['rows']
    js("q('[data-home=find] .home-menu-plate').click()")
    wait("!q('#graph-search').hidden")
    js("q('#agent-search').dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}))")
    wait("q('#graph-search').hidden")


def test_entry_time_rosters_and_inline_drag(phone):
    client, js, wait, state = phone
    graph(js, wait, state, 3)
    start(js, wait)
    js("tap('#entry-time')")
    assert js("panel.hidden && q('#entry-range').offsetHeight>=44")
    js("tap('#entry-done')")
    for key,title in (('work','Working'),('wait','Waiting')):
        js(f"tap('#entry-{key}')")
        assert js(f"!panel.hidden && !q('#orbit-detail').hidden && q('#orbit-detail strong').textContent==='{title}'")
        assert js("!q('#orbit-back').hidden && q('#orbit-back').textContent==='‹ Back'")
        js("tap('#orbit-back')")
        wait("panel.hidden")
    js("tap('#entry-open')")
    assert js("!panel.hidden && !q('#orbit-main').hidden && q('#orbit-back').hidden")
    assert js("!q('#orbit-usage') && !q('#orbit-work') && !q('#orbit-wait')")
    js("tap('#orbit-done');tap('#entry-time')")
    wait("q('#entry-range').offsetHeight>=44")
    x, y, width = js("""(()=>{
        const r=q('#entry-range').getBoundingClientRect();
        return [r.left,r.top+22,r.width]
    })()""")
    assert js("""[...q('#orbit-inline').querySelectorAll('small,input')].every(e=>
        e.getBoundingClientRect().bottom+8<=q('#home-tabs').getBoundingClientRect().top)""")
    js("window.was=q('#entry-range').value;testNetwork.userView=false")
    for event, pos in [('mousePressed',.57),('mouseMoved',.75),('mouseReleased',.75)]:
        client.call('Input.dispatchMouseEvent',type=event,x=x+pos*width,y=y,button='left',
                    buttons=int(event!='mouseReleased'),clickCount=1)
    wait("q('#entry-range').value!==was && q('#time-window').value===q('#entry-range').value")
    assert js("!testNetwork.userView && panel.hidden")
    js("tap('#entry-done')")
    assert js("panel.hidden && !q('#orbit-sentence').hidden")


def test_phone_reader_one_line_and_alerts(phone):
    _, js, wait, _ = phone
    js("window.q=s=>document.querySelector(s)")
    assert js("""(()=>{
        const bar=q('.reader-bar').getBoundingClientRect();
        const top=Math.max(bar.bottom,q('.conversation-list').getBoundingClientRect().top);
        const bottom=Math.min(q('.reader-input-bar').getBoundingClientRect().top,
                              q('.conversation-list').getBoundingClientRect().bottom);
        return bar.height===48 && bottom-top>=innerHeight*.85 && !q('#usage-strip').offsetWidth;
    })()""")
    js("q('.reader-name h2').click()")
    wait("!!q('.reader-detail[data-open]')")
    js("q('.reader-detail-close').click();q('.reader-more').click()")
    assert js("q('.reader-bar .workspace-add-agent').offsetWidth>0 && q('#home-menu').hidden")
    assert js("q('#reader-tools').innerText.split('\\n')")==['Find in conversation','Terminal','Notifications']
    js("""q('#reader-tools').hidePopover();q('.reader-state').dataset.state='ask';
        q('.terminal-message').textContent='Connection lost'""")
    assert js("q('.reader-state').offsetWidth>=10 && q('.terminal-message').getBoundingClientRect().top>=48")
    js("q('[data-tab=terminal]').click()")
    wait("!!q('[data-tab=terminal][aria-pressed=true]')")
    js("q('.reader-more').click()")
    assert js("q('#reader-tools').innerText.split('\\n')")==['Conversation','Terminal','Notifications']


@pytest.mark.parametrize('phone', [(1180, 820)], indirect=True)
def test_tablet_reader_keeps_settings(phone):
    _, js, wait, _ = phone
    js("document.querySelector('.reader-more').click()")
    wait("document.querySelector('#reader-tools .usage-card')?.offsetWidth")
    labels = js("document.querySelector('#reader-tools').innerText.split('\\n')")
    assert {'Usage', 'Machine resources', 'Theme', 'Pen wheel sound'} <= set(labels)


@pytest.mark.parametrize('phone', [(393, 844), (820, 1180)], indirect=True)
def test_focus_network_depth(phone):
    client, js, wait, state = phone
    graph(js, wait, state, 5)
    chain = ['Agent0', 'Agent1', 'Agent2', 'Agent3', 'Agent4']
    edges = [dict(source=chain[i], target=chain[i + 1], count=1, ts=1) for i in range(3)]
    js(f"""window.q=s=>document.querySelector(s);window.tap=s=>q(s).click();window.panel=q('#orbit-controls');
      window.setupDepth=()=>{{
        const snap=structuredClone(testNetwork.snapshot);
        snap.graph.edges={edges!r};
        testNetwork.selected='Agent0';testNetwork.mode='focus';testNetwork.layoutKey='';
        testNetwork.update(snap);
      }};
      setupDepth();""")
    opener = '#home-orbit' if js("innerWidth<700") else '#entry-open'
    wait(f"q({opener!r})?.offsetWidth>0")
    js(f"tap({opener!r})")
    wait("!panel.hidden")
    # Default is 2 hops: Agent0, Agent1, Agent2 (3 nodes).
    assert js("q('#orbit-depth') && !q('#orbit-depth').hidden")
    assert js("q('#orbit-depth [data-depth=\"2\"]').getAttribute('aria-pressed')==='true'")
    assert js("testNetwork.map.size") == 3
    # Keep user zoom/pan when changing depth.
    js("testNetwork.userView=true;testNetwork.view={vx:42,vy:-17,k:1.25};tap('#orbit-depth [data-depth=\"1\"]')")
    wait("testNetwork.map.size===2")
    assert js("testNetwork.selected==='Agent0'&&testNetwork.view.vx===42&&testNetwork.view.vy===-17&&testNetwork.view.k===1.25")
    js("tap('#orbit-depth [data-depth=\"3\"]')")
    wait("testNetwork.map.size===4")
    assert js("!testNetwork.map.has('Agent4')&&testNetwork.map.has('Agent3')")
    assert js("q('#orbit-depth [data-depth=\"3\"]').getAttribute('aria-pressed')==='true'")
    assert js("panel.scrollHeight<=panel.clientHeight+1")
    # All active hides/disables depth controls.
    js("tap('#orbit-all')")
    assert js("testNetwork.mode==='all'&&testNetwork.map.size===5")
    assert js("q('#orbit-depth').hidden&&[...q('#orbit-depth').querySelectorAll('button')].every(b=>b.disabled)")
    # Persists across reload.
    client.call('Page.reload', ignoreCache=True)
    wait("window.OrreryMobileTerminal?.available()")
    graph(js, wait, state, 5)
    js("window.q=s=>document.querySelector(s);window.tap=s=>q(s).click();window.panel=q('#orbit-controls');")
    js(f"""const snap=structuredClone(testNetwork.snapshot);snap.graph.edges={edges!r};
      testNetwork.selected='Agent0';testNetwork.mode='focus';testNetwork.layoutKey='';testNetwork.update(snap);""")
    wait(f"q({opener!r})?.offsetWidth>0")
    js(f"tap({opener!r})")
    wait("!panel.hidden")
    assert js("testNetwork.depth===3&&testNetwork.map.size===4")
    assert js("q('#orbit-depth [data-depth=\"3\"]').getAttribute('aria-pressed')==='true'")


def assert_badges_closest_to_own_face(js, vor_mul=1):
    assert js(f"""(()=>{{
      const badges=all('.focus-name-badges foreignObject').filter(b=>b.style.visibility!=='hidden'&&b.dataset.name!=='Agent0');
      const faces=[...testNetwork.dragActiveSet].map(n=>{{
        const ring=q('#gsvg .node[data-name="'+n+'"] .ring')||q('#gsvg .node[data-name="'+n+'"]');
        const r=ring.getBoundingClientRect();
        return [n,r.left+r.width/2,r.top+r.height/2];
      }});
      return badges.length>0 && badges.every(b=>{{
        const pill=b.querySelector('.drag-badge').getBoundingClientRect();
        const cx=pill.left+pill.width/2,cy=pill.top+pill.height/2;
        const own=faces.find(([n])=>n===b.dataset.name);
        const ownD2=(cx-own[1])**2+(cy-own[2])**2;
        return faces.every(([n,fx,fy])=>n===b.dataset.name||(cx-fx)**2+(cy-fy)**2>ownD2*{vor_mul});
      }});
    }})()""")


@pytest.mark.parametrize('phone', [(393, 844), (820, 1180)], indirect=True)
def test_drag_shows_grabbed_and_direct_neighbor_names_with_roles(phone):
    client, js, wait, state = phone
    graph(js, wait, state, 6)
    js("""window.q=s=>document.querySelector(s);window.all=s=>[...document.querySelectorAll(s)];
      const snap=structuredClone(testNetwork.snapshot);
      const roles={Agent0:'Coordinator',Agent1:'Researcher',Agent2:'',Agent3:'Tester',Agent4:'Reviewer',Agent5:'Unrelated'};
      for(const a of snap.agents)a.role=roles[a.name];
      snap.graph.edges=[
        {source:'Agent0',target:'Agent1',count:1,ts:1},
        {source:'Agent0',target:'Agent2',count:1,ts:1},
        {source:'Agent0',target:'Agent3',count:1,ts:1},
        {source:'Agent0',target:'Agent4',count:1,ts:1},
      ];
      testNetwork.selected='Agent0';testNetwork.mode='focus';testNetwork.layoutKey='';
      testNetwork.update(snap);testNetwork.pause();testNetwork.hot=0;
      const coords={Agent0:[196,320],Agent1:[110,200],Agent2:[285,200],Agent3:[110,440],Agent4:[285,440],Agent5:[360,600]};
      for(const [n,[x,y]] of Object.entries(coords)){const g=testNetwork.map.get(n);if(g){g.x=x;g.y=y;}}
      testNetwork.view={vx:0,vy:0,k:1};testNetwork.userView=true;testNetwork.applyView();
      OrreryNetworkCore.paint(testNetwork.map,testNetwork.elements,testNetwork.params.NSIZE);
      window.grab=()=>{
        const el=q('#gsvg .node[data-name="Agent0"]'),r=el.getBoundingClientRect();
        const x=r.left+r.width/2,y=r.top+r.height/2;
        el.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,button:0,pointerId:7,pointerType:'touch',clientX:x,clientY:y}));
        for(let step=1;step<=4;step++)
          q('#gsvg').dispatchEvent(new PointerEvent('pointermove',{bubbles:true,pointerId:7,pointerType:'touch',clientX:x+step*10,clientY:y+step*8}));
        return {x:x+40,y:y+32};
      };
      window.release=pt=>q('#gsvg').dispatchEvent(new PointerEvent('pointerup',{bubbles:true,pointerId:7,pointerType:'touch',clientX:pt.x,clientY:pt.y}));
    """)
    pt = js("grab()")
    # Grabbed badge stays visible and shows role; all 4 direct neighbors show names + roles (Agent2 name-only).
    assert js("""(()=>{
      const badges=all('.focus-name-badges foreignObject');
      const byName=Object.fromEntries(badges.map(b=>[b.dataset.name,b]));
      const vis=n=>byName[n]&&byName[n].style.visibility!=='hidden';
      return vis('Agent0') && byName.Agent0.textContent.includes('Coordinator') &&
        vis('Agent1') && byName.Agent1.textContent.includes('Researcher') &&
        vis('Agent2') && !byName.Agent2.querySelector('.drag-badge-role') &&
        vis('Agent3') && byName.Agent3.textContent.includes('Tester') &&
        vis('Agent4') && byName.Agent4.textContent.includes('Reviewer') &&
        !byName.Agent5;
    })()""")
    # Every visible neighbor badge must be strictly closer to its own highlighted portrait than any other.
    assert_badges_closest_to_own_face(js)
    js(f"release({pt!r})")
    # After release, drag role badges disappear and idle view returns.
    assert js("!q('.focus-name-badges .drag-badge') && !q('#net').classList.contains('drag-names')")


def test_drag_badges_stay_closest_to_own_face_when_crowded(phone):
    client, js, wait, state = phone
    graph(js, wait, state, 30)
    js("""window.q=s=>document.querySelector(s);window.all=s=>[...document.querySelectorAll(s)];
      const snap=structuredClone(testNetwork.snapshot);
      const roles=['Coordinator','Researcher','','Tester','Reviewer','Builder','Planner','Verifier'];
      for(let i=0;i<30;i++)snap.agents[i].role=roles[i%roles.length];
      const edges=[];
      for(let i=1;i<=20;i++)edges.push({source:'Agent0',target:'Agent'+i,count:1,ts:1});
      snap.graph.edges=edges;
      testNetwork.selected='Agent0';testNetwork.mode='all';testNetwork.layoutKey='';
      testNetwork.update(snap);testNetwork.pause();testNetwork.hot=0;
      const cx=196,cy=360,sx=155,sy=235;
      testNetwork.map.forEach((g,n)=>{
        if(n==='Agent0'){g.x=cx;g.y=cy;return;}
        const i=Number(n.slice(5)),ang=i*2.3999632297,rad=0.34+0.64*Math.sqrt(i/29);
        g.x=Math.round(cx+Math.cos(ang)*sx*rad);g.y=Math.round(cy+Math.sin(ang)*sy*rad);
      });
      testNetwork.view={vx:0,vy:0,k:1};testNetwork.userView=true;testNetwork.applyView();
      OrreryNetworkCore.paint(testNetwork.map,testNetwork.elements,testNetwork.params.NSIZE);
      const el=q('#gsvg .node[data-name="Agent0"]'),r=el.getBoundingClientRect();
      const x=r.left+r.width/2,y=r.top+r.height/2;
      el.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,button:0,pointerId:1,pointerType:'touch',clientX:x,clientY:y}));
      q('#gsvg').dispatchEvent(new PointerEvent('pointermove',{bubbles:true,pointerId:1,pointerType:'touch',clientX:x+10,clientY:y+8}));
    """)
    assert_badges_closest_to_own_face(js, vor_mul=0.64)
    js("new Promise(r=>setTimeout(r,400))")
    assert_badges_closest_to_own_face(js)
    assert js("(()=>{const shown=all('.focus-name-badges foreignObject').filter(b=>b.style.visibility!=='hidden'&&b.dataset.name!=='Agent0').length;const more=q('.drag-badge-more');return shown===20?more.hidden:more.textContent==='+'+(20-shown)})()")


def test_drag_names_fills_cap_past_offscreen_and_blocked_neighbors(phone):
    _, js, wait, state = phone
    graph(js, wait, state, 11)
    js("""window.q=s=>document.querySelector(s);window.all=s=>[...document.querySelectorAll(s)];
      const snap=structuredClone(testNetwork.snapshot);
      for(let i=0;i<=10;i++){snap.agents[i].role='Builder';snap.agents[i].act_state=i<=2?'ask':'work';}
      snap.graph.edges=[];
      for(let i=1;i<=10;i++)snap.graph.edges.push({source:'Agent0',target:'Agent'+i,count:1,ts:1});
      testNetwork.params.DRAG_NAMES=5;testNetwork.params.DRAG_ROLES=30;
      testNetwork.selected='Agent0';testNetwork.mode='all';testNetwork.layoutKey='';
      testNetwork.update(snap);testNetwork.pause();testNetwork.hot=0;
      const coords={
        Agent0:[196,360],
        Agent1:[-220,200],Agent2:[920,200],
        Agent3:[80,140],Agent4:[300,140],Agent5:[80,290],Agent6:[300,290],
        Agent7:[80,450],Agent8:[300,450],Agent9:[110,590],Agent10:[280,590],
      };
      for(const [n,[x,y]] of Object.entries(coords)){const g=testNetwork.map.get(n);if(g){g.x=x;g.y=y;}}
      testNetwork.view={vx:0,vy:0,k:1};testNetwork.userView=true;testNetwork.applyView();
      OrreryNetworkCore.paint(testNetwork.map,testNetwork.elements,testNetwork.params.NSIZE);
      const el=q('#gsvg .node[data-name="Agent0"]'),r=el.getBoundingClientRect();
      const x=r.left+r.width/2,y=r.top+r.height/2;
      el.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,button:0,pointerId:1,pointerType:'touch',clientX:x,clientY:y}));
      q('#gsvg').dispatchEvent(new PointerEvent('pointermove',{bubbles:true,pointerId:1,pointerType:'touch',clientX:x+10,clientY:y+8}));
    """)
    assert js("""(()=>{
      const vis=all('.focus-name-badges foreignObject').filter(b=>b.style.visibility!=='hidden'&&b.dataset.name!=='Agent0').map(b=>b.dataset.name);
      return vis.length===5 && !vis.includes('Agent1') && !vis.includes('Agent2') && q('.drag-badge-more').textContent==='+5';
    })()""")
    assert_badges_closest_to_own_face(js)


@pytest.mark.parametrize('phone', [(393, 844), (820, 1180)], indirect=True)
def test_drag_labels_stay_steady_while_dragging(phone):
    _, js, wait, state = phone
    width = js('innerWidth')
    graph(js, wait, state, 40)
    res = js(f"""(async () => {{
      window.q=s=>document.querySelector(s);window.all=s=>[...document.querySelectorAll(s)];
      const snap=structuredClone(testNetwork.snapshot);
      const roles=['Coordinator','Researcher','','Tester','Reviewer','Builder','Planner','Verifier'];
      const states=['ask','work','work','wait','idle'];
      for(let i=0;i<40;i++){{
        snap.agents[i].role=roles[i%roles.length];
        snap.agents[i].act_state=states[i%states.length];
        if(i>=16&&i<28){{snap.agents[i].machineSlug='node-b';snap.agents[i].machineName='node-b';}}
        else if(i>=28){{snap.agents[i].machineSlug='node-c';snap.agents[i].machineName='node-c';}}
      }}
      const edges=[];
      for(let i=1;i<=25;i++)edges.push({{source:'Agent0',target:'Agent'+i,count:1+(26-i),ts:1}});
      for(let i=1;i<15;i++)edges.push({{source:'Agent'+i,target:'Agent'+(i+1),count:1,ts:1}});
      for(let i=16;i<27;i++)edges.push({{source:'Agent'+i,target:'Agent'+(i+1),count:1,ts:1}});
      for(let i=28;i<39;i++)edges.push({{source:'Agent'+i,target:'Agent'+(i+1),count:1,ts:1}});
      snap.graph.edges=edges;
      delete testNetwork.params.DRAG_NAMES;testNetwork.params.DRAG_ROLES=30;
      testNetwork.selected='Agent0';testNetwork.mode='all';testNetwork.layoutKey='';
      // Clear graph() helper's horizontal line so physics runs a realistic 2D layout.
      testNetwork.map.clear();testNetwork.userView=false;testNetwork.update(snap);
      await new Promise(r=>setTimeout(r,900));
      const el=q('#gsvg .node[data-name="Agent0"]'),r0=el.getBoundingClientRect();
      const sx=r0.left+r0.width/2,sy=r0.top+r0.height/2,svg=q('#gsvg');
      el.dispatchEvent(new PointerEvent('pointerdown',{{bubbles:true,button:0,pointerId:1,pointerType:'touch',clientX:sx,clientY:sy}}));
      let prev=null,prevPos=null,init=null,min=999,fin=0,swaps=0,jumps=0,badMove=0,step=0;
      const dis=new Map();
      const tStart=performance.now(),dur=2000;
      while(performance.now()-tStart<dur){{
        const t=(performance.now()-tStart)/dur;
        const cx=sx+Math.sin(t*Math.PI*2)*({42 if width < 600 else 75});
        const cy=sy+Math.cos(t*Math.PI*2)*({36 if width < 600 else 60});
        svg.dispatchEvent(new PointerEvent('pointermove',{{bubbles:true,pointerId:1,pointerType:'touch',clientX:cx,clientY:cy}}));
        await new Promise(r=>requestAnimationFrame(r));
        step++;if(step<=2)continue;
        const badges=all('.focus-name-badges foreignObject').filter(b=>b.style.visibility!=='hidden'&&b.dataset.name!=='Agent0');
        const cur=new Set(badges.map(b=>b.dataset.name));
        if(init===null)init=cur.size;min=Math.min(min,cur.size);fin=cur.size;
        if(prev){{
          let ch=false;
          for(const n of prev)if(!cur.has(n)){{dis.set(n,(dis.get(n)||0)+1);ch=true;}}
          for(const n of cur)if(!prev.has(n))ch=true;
          if(ch)swaps++;
        }}
        const faces=[...testNetwork.dragActiveSet].map(n=>{{
          const ring=q('#gsvg .node[data-name="'+n+'"] .ring')||q('#gsvg .node[data-name="'+n+'"]');
          const rr=ring.getBoundingClientRect();return [n,rr.left+rr.width/2,rr.top+rr.height/2];
        }});
        const faceMap=new Map(faces.map(([n,fx,fy])=>[n,[fx,fy]]));
        const curPos=new Map();
        for(const b of badges){{
          const pr=b.querySelector('.drag-badge').getBoundingClientRect();
          const bx=pr.left+pr.width/2,by=pr.top+pr.height/2,own=faceMap.get(b.dataset.name);
          if(!own)continue;
          const ox=bx-own[0],oy=by-own[1];curPos.set(b.dataset.name,[ox,oy]);
          const ownD2=ox*ox+oy*oy;
          for(const [n,fx,fy] of faces)if(n!==b.dataset.name&&(bx-fx)**2+(by-fy)**2<=ownD2*0.62){{badMove++;break;}}
        }}
        if(prevPos)for(const [n,[ox,oy]] of curPos){{const p=prevPos.get(n);if(p&&Math.hypot(ox-p[0],oy-p[1])>14)jumps++;}}
        prev=cur;prevPos=curPos;
      }}
      await new Promise(r=>setTimeout(r,450));
      const sBadges=all('.focus-name-badges foreignObject').filter(b=>b.style.visibility!=='hidden'&&b.dataset.name!=='Agent0');
      const sFaces=[...testNetwork.dragActiveSet].map(n=>{{
        const ring=q('#gsvg .node[data-name="'+n+'"] .ring')||q('#gsvg .node[data-name="'+n+'"]');
        const rr=ring.getBoundingClientRect();return [n,rr.left+rr.width/2,rr.top+rr.height/2];
      }});
      const sMap=new Map(sFaces.map(([n,fx,fy])=>[n,[fx,fy]]));
      let badSettled=0;
      for(const b of sBadges){{
        const pr=b.querySelector('.drag-badge').getBoundingClientRect();
        const bx=pr.left+pr.width/2,by=pr.top+pr.height/2,own=sMap.get(b.dataset.name);
        if(!own)continue;
        const ownD2=(bx-own[0])**2+(by-own[1])**2;
        for(const [n,fx,fy] of sFaces)if(n!==b.dataset.name&&(bx-fx)**2+(by-fy)**2<=ownD2){{badSettled++;break;}}
      }}
      svg.dispatchEvent(new PointerEvent('pointerup',{{bubbles:true,pointerId:1,pointerType:'touch'}}));
      return {{init,min,fin,settled:sBadges.length,swaps,jumps,maxDis:Math.max(0,...dis.values()),badMove,badSettled}};
    }})()""")
    assert res['init'] >= 10, res
    assert res['min'] >= int(res['init'] * (0.45 if width < 600 else 0.65)), res
    assert res['maxDis'] <= 1, res
    assert res['badMove'] == 0, res
    assert res['badSettled'] == 0, res


def test_orbit_controls(phone):
    client, js, wait, state = phone
    graph(js, wait, state, 3)
    start(js, wait)
    js("testNetwork.userView=false;testNetwork.fit();tap('#home-orbit')")
    wait("!panel.hidden")
    assert js("panel.offsetHeight>200&&panel.offsetHeight<424&&panel.offsetHeight<=Math.round(innerHeight*.55)+1")
    assert js("panel.scrollHeight<=panel.clientHeight+1 && q('#orbit-adjust').getBoundingClientRect().bottom<=panel.getBoundingClientRect().bottom")
    js("tap('#orbit-all');tap('#orbit-adjust')")
    wait("panel.hidden&&!q('#settings').hidden")
    assert js("testNetwork.mode==='all'")
    assert js("[...q('#nctl-rows').children].filter(r=>!r.hidden).map(r=>r.querySelector('.lab').textContent)") == [
        'Node size', 'Link distance', 'Link width', 'Repel force', 'Center gravity', 'Link spring', 'Frame repel',
        'Drag names', 'Drag roles']
    js("let width=q('#net-LWMUL');width.value=1.2;width.dispatchEvent(new Event('input'))")
    assert js("testNetwork.params.LWMUL===1.2&&!q('#settings').hidden")
    js("tap('#settings-close')")
    wait("q('#settings').hidden")
    js("tap('#entry-open')")
    wait("!panel.hidden&&!q('#orbit-main').hidden")
    js("tap('#orbit-focus')")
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


@pytest.mark.parametrize('phone', [(390, 844), (1180, 820)], indirect=True)
def test_graph_parameters_opens_network_settings_directly_phone_and_tablet(phone):
    _, js, wait, state = phone
    graph(js, wait, state, 3)
    js("OrreryMobileTerminal.close();window.q=s=>document.querySelector(s);"
       "window.tap=s=>q(s).click();window.panel=q('#orbit-controls')")
    wait("q('#entry-open')?.offsetWidth>0")
    js("q('#entry-open').focus();tap('#entry-open')")
    wait("!panel.hidden&&!q('#orbit-main').hidden")
    js("tap('#orbit-adjust')")
    wait("panel.hidden&&!q('#settings').hidden")
    assert js("q('#settings-title').textContent") == 'Network settings'
    assert js("document.activeElement.id") == 'settings-close'
    assert js("q('#orbit-detail').hidden&&q('#orbit-detail').children.length===0")
    labels = ['Node size', 'Link distance', 'Link width', 'Repel force', 'Center gravity', 'Link spring', 'Frame repel',
              'Drag names', 'Drag roles']
    assert js("[...q('#nctl-rows').children].filter(r=>!r.hidden).map(r=>r.querySelector('.lab').textContent)") == labels
    assert js("[...q('#nctl-rows').querySelectorAll('input[type=range]')].filter(i=>!i.closest('.st-row').hidden).map(i=>i.getAttribute('aria-label'))") == labels
    js("document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}))")
    wait("q('#settings').hidden&&!history.state?.orreryLayer")
    assert js("document.activeElement.id") == 'entry-open'
    js("tap('#entry-open');tap('#orbit-adjust')")
    wait("!q('#settings').hidden&&history.state?.orreryLayer===1")
    js("history.back()")
    wait("q('#settings').hidden&&!history.state?.orreryLayer")
    assert js("document.activeElement.id") == 'entry-open'


@pytest.mark.parametrize('phone', [(393, 844), (820, 1180)], indirect=True)
def test_settings_agent_graph_and_drag_thresholds(phone):
    client, js, wait, state = phone
    width = js('innerWidth')
    expected_cap = 18 if width < 600 else 24
    graph(js, wait, state, 30)
    js("OrreryMobileTerminal.close();window.q=s=>document.querySelector(s);window.all=s=>[...document.querySelectorAll(s)];window.tap=s=>q(s).click()")
    wait("q('#home-more')?.offsetWidth>0")
    js("tap('#home-more')")
    wait("q('[data-home=settings]').offsetWidth>0")
    js("tap('[data-home=settings]')")
    wait("q('[data-page=graph]')?.offsetWidth>0 && q('[data-page=graph]').textContent.trim()==='Agent graph'")
    js("tap('[data-page=graph]')")
    wait("!q('#settings').hidden && history.state?.orreryLayer===3")
    assert js("q('#settings-title').textContent") == 'Network settings'
    assert js("Number(q('#net-DRAG_NAMES').value)") == expected_cap
    assert js("Number(q('#net-DRAG_ROLES').value)") == 30
    js("let a=q('#net-DRAG_NAMES');a.value=1;a.dispatchEvent(new Event('input'));let b=q('#net-DRAG_ROLES');b.value=0;b.dispatchEvent(new Event('input'))")
    assert js("JSON.parse(localStorage.getItem('orrery.mobile.network')).DRAG_NAMES===1 && JSON.parse(localStorage.getItem('orrery.mobile.network')).DRAG_ROLES===0")
    js("history.back()")
    wait("q('#settings').hidden && !q('#home-settings').hidden && history.state?.orreryLayer===2")
    assert js("document.activeElement===q('[data-page=graph]')")
    js("tap('[data-page=graph]');document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}))")
    wait("q('#settings').hidden && !q('#home-settings').hidden")
    js("tap('#home-settings-back');tap('#home-shade')")
    wait("q('#home-menu').hidden")
    client.call('Page.reload', ignoreCache=True)
    wait("window.OrreryMobileTerminal?.available()")
    graph(js, wait, state, 30)
    js("""window.q=s=>document.querySelector(s);window.all=s=>[...document.querySelectorAll(s)];window.tap=s=>q(s).click();
      const snap=structuredClone(testNetwork.snapshot);
      const roles=['Coordinator','Researcher','Tester','Reviewer','Builder','Planner','Verifier'];
      for(let i=0;i<30;i++)snap.agents[i].role=roles[i%roles.length];
      const edges=[];
      for(let i=1;i<=20;i++)edges.push({source:'Agent0',target:'Agent'+i,count:1,ts:1});
      snap.graph.edges=edges;
      testNetwork.selected='Agent0';testNetwork.mode='all';testNetwork.layoutKey='';
      testNetwork.update(snap);testNetwork.pause();testNetwork.hot=0;
      const cx=innerWidth/2,cy=Math.round(innerHeight*0.43),sx=innerWidth<600?155:290,sy=innerWidth<600?235:320;
      testNetwork.map.forEach((g,n)=>{
        if(n==='Agent0'){g.x=cx;g.y=cy;return;}
        const i=Number(n.slice(5)),ang=i*2.3999632297,rad=0.34+0.64*Math.sqrt(i/29);
        g.x=Math.round(cx+Math.cos(ang)*sx*rad);g.y=Math.round(cy+Math.sin(ang)*sy*rad);
      });
      testNetwork.view={vx:0,vy:0,k:1};testNetwork.userView=true;testNetwork.applyView();
      OrreryNetworkCore.paint(testNetwork.map,testNetwork.elements,testNetwork.params.NSIZE);
      const el=q('#gsvg .node[data-name="Agent0"]'),r=el.getBoundingClientRect();
      const x=r.left+r.width/2,y=r.top+r.height/2;
      el.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,button:0,pointerId:1,pointerType:'touch',clientX:x,clientY:y}));
      q('#gsvg').dispatchEvent(new PointerEvent('pointermove',{bubbles:true,pointerId:1,pointerType:'touch',clientX:x+10,clientY:y+8}));
    """)
    assert js("(()=>{const b=all('.focus-name-badges foreignObject').filter(e=>e.style.visibility!=='hidden'&&e.dataset.name!=='Agent0');return b.length===1 && !b[0].querySelector('.drag-badge-role') && q('.drag-badge-more').textContent==='+19';})()")
    js("let a=q('#net-DRAG_NAMES');a.value=30;a.dispatchEvent(new Event('input'));let b=q('#net-DRAG_ROLES');b.value=30;b.dispatchEvent(new Event('input'))")
    assert js("(()=>{const b=all('.focus-name-badges foreignObject').filter(e=>e.style.visibility!=='hidden'&&e.dataset.name!=='Agent0');return b.length>=10 && b.some(e=>!!e.querySelector('.drag-badge-role'));})()")
    js("tap('#nc-reset')")
    assert js(f"Number(q('#net-DRAG_NAMES').value)==={expected_cap} && Number(q('#net-DRAG_ROLES').value)===30")


def test_network_settings_keeps_graph_details_select_agents_and_fullscreen(phone):
    _, js, wait, state = phone
    graph(js, wait, state, 3)
    start(js, wait)
    wait("!!q('[aria-label=\"Select agents on the graph\"]')&&!q('[aria-label=\"Select agents on the graph\"]').hidden")
    js("q('#entry-open').focus();tap('#entry-open');tap('#orbit-adjust')")
    wait("!q('#settings').hidden")
    assert js("[...q('.st-actions').querySelectorAll('button')].map(b=>[b.textContent.trim(),b.hidden])") == [
        ['Graph details', False], ['Select agents', False], ['Full screen', False]]
    js("q('#settings-graph-details').click()")
    wait("!q('#settings-details').hidden")
    assert js("q('#settings-details').textContent.includes('Snapshot period:')")
    assert js("q('#settings-graph-details').getAttribute('aria-expanded')") == 'true'
    js("q('#settings-graph-details').click()")
    wait("q('#settings-details').hidden&&q('#settings-graph-details').getAttribute('aria-expanded')==='false'")
    js("q('#settings-select-agents').click()")
    wait("q('#settings').hidden&&q('#mobile-main').classList.contains('workspace-picking')")
    js("q('[aria-label=\"Cancel graph selection\"]').click()")
    wait("!q('#mobile-main').classList.contains('workspace-picking')")
    js("tap('#entry-open');tap('#orbit-adjust')")
    wait("!q('#settings').hidden")
    js("Object.defineProperty(document,'fullscreenEnabled',{configurable:true,value:false});q('#settings-fullscreen').click()")
    wait("q('#settings').hidden&&document.documentElement.classList.contains('graph-fullscreen')")


def test_orbit_sheet_is_compact_and_keeps_roster_and_usage_routes(phone):
    _, js, wait, state = phone
    state['usage'] = quotas()
    js("location.reload()")
    wait("document.querySelectorAll('.usage-compact').length===5")
    start(js, wait)
    js("tap('#home-orbit')")
    wait("!panel.hidden&&!q('#orbit-main').hidden")
    assert js("q('#orbit-usage')===null&&q('#orbit-work')===null&&q('#orbit-wait')===null&&q('#orbit-back').hidden")
    assert js("panel.offsetHeight>200&&panel.offsetHeight<424&&panel.offsetHeight<=Math.round(innerHeight*.55)+1")
    assert js("panel.scrollHeight<=panel.clientHeight+1")
    assert js("[...panel.querySelectorAll('button')].filter(b=>b.offsetWidth>0&&b.textContent.trim()==='Orbit').length===0")
    assert js("['#orbit-history','#orbit-range','#orbit-focus','#orbit-all','#orbit-adjust'].every(s=>q(s).getBoundingClientRect().bottom<=panel.getBoundingClientRect().bottom)")
    for key,title in (('work','Working'),('wait','Waiting')):
        js(f"tap('#orbit-done');tap('#entry-{key}')")
        wait(f"!panel.hidden&&!q('#orbit-detail').hidden&&q('#orbit-detail strong').textContent==='{title}'")
        assert js("!q('#orbit-back').hidden&&q('#orbit-back').textContent==='‹ Back'&&q('#orbit-main').hidden")
        js("tap('#orbit-back')")
        wait("panel.hidden")
    js("tap('#usage-strip')")
    wait("q('#usage-sheet').open&&q('#home-menu').hidden")
    assert js("q('#usage-title').textContent")=='Provider usage'
    js("tap('#usage-close')")
    wait("!q('#usage-sheet').open&&document.activeElement===q('#usage-strip')")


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
    assert js("fits(q('#orbit-entry').getBoundingClientRect().top)")
    diameter = js("2*testNetwork.params.NSIZE*testNetwork.view.k")
    print('All active diameter', diameter)
    assert 30 <= diameter <= 34
    js("testNetwork.zoom(1.1);window.view=JSON.stringify(testNetwork.view);tap('#home-orbit')")
    assert js("JSON.stringify(testNetwork.view)===view")
    wait("testNetwork.labelBottom<=panel.getBoundingClientRect().top-8")
    js("tap('#orbit-done')")
    assert js("panel.hidden&&JSON.stringify(testNetwork.view)===view")
    wait("testNetwork.labelBottom===q('#orbit-entry').getBoundingClientRect().top-8")
    state['snapshot']['agents'][0]['act_state'] = 'question'
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("!q('#home-notice').hidden&&testNetwork.labelBottom===q('#home-notice').getBoundingClientRect().top-8")
    assert js("JSON.stringify(testNetwork.view)===view")
    state['snapshot']['agents'][0]['act_state'] = 'wait'
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("q('#home-notice').hidden&&testNetwork.labelBottom===q('#orbit-entry').getBoundingClientRect().top-8")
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


def test_demo_keeps_computer_and_menu_labels(phone):
    _, js, wait, _ = phone
    start(js, wait)
    js("tap('#home-more');window.hostLabel=q('[data-home=computer] small')")
    assert js("hostLabel.textContent===location.hostname")
    js("document.documentElement.dataset.demo='on'")
    assert js("hostLabel.textContent===location.hostname")
    js("tap('[data-home=computer]')")
    assert js("q('.home-address').textContent===location.host")
    assert js("hostLabel.textContent===location.hostname")


@pytest.mark.parametrize('tab', ['orbit', 'activity', 'trees'])
@pytest.mark.parametrize('back', ["tap('#usage-close')", 'history.back()'])
def test_usage_strip_returns_to_home_tab(phone, tab, back):
    _, js, wait, _ = phone
    start(js, wait)
    if tab!='orbit':
        js(f"tap('#home-{tab}')")
    js("tap('#usage-strip')")
    wait("q('#usage-sheet').open && history.state?.orreryLayer>0")
    js(back)
    wait(f"!q('#usage-sheet').open && q('#home-{tab}').ariaPressed==='true' && panel.hidden && q('#home-menu').hidden")


@pytest.mark.parametrize('state_name', ['work', 'wait'])
def test_home_roster_refresh_same_count(phone, state_name):
    _, js, wait, state = phone
    state['snapshot']['agents'][0]['act_state'] = state_name
    graph(js, wait, state, 2)
    start(js, wait)
    js(f"tap('#entry-{state_name}')")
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


@pytest.mark.parametrize('phone', [(320, 720), (360, 800), (390, 867), (411, 880)], indirect=True)
def test_home_picker_and_selected_tab_clearance(phone):
    client, js, wait, state = phone
    state['usage'] = quotas()
    state['snapshot']['stickers'] = dict(revision=41,count=12,origin_instance='f'*32)
    js("location.reload()")
    wait("document.querySelectorAll('.usage-compact').length===5")
    start(js, wait)
    js("""window.rect=e=>e.getBoundingClientRect();
        window.pill=()=>q('.sticker-pill');
        window.hit=e=>e.contains(document.elementFromPoint(rect(e).left+rect(e).width/2,rect(e).top+rect(e).height/2))""")
    wait("pill()?.offsetWidth===52")
    assert js("""q('#home-tabs').querySelectorAll('svg[aria-hidden=true]').length===3 &&
        [...q('#home-tabs').children,q('#home-more')].every(b=>hit(b)&&rect(b).width>=44&&rect(b).height>=44)""")
    positions = js("[...q('#home-tabs').children].map(b=>rect(b).left)")
    for tab in ('trees', 'activity', 'orbit'):
        js(f"tap('#home-{tab}')")
        wait(f"q('#home-{tab}').getAttribute('aria-pressed')==='true'")
        gaps = js("""(()=>{
          const b=q('#home-tabs [aria-pressed=true]'), r=document.createRange();
          r.selectNodeContents(b.lastChild);
          const box=rect(b), text=rect(r);
          return [rect(b.firstChild).left-box.left,box.right-text.right]
        })()""")
        assert js("[...q('#home-tabs').children].map(b=>rect(b).left)") == positions
        assert min(gaps) >= 4 and abs(gaps[0]-gaps[1]) < 2, gaps
        if tab=='trees':
            wait("!!q('.wt-turn')")
            assert js("rect(q('#usage-strip')).right+8<=rect(pill()).left")
            assert js("""(()=>{
              const strip=q('#usage-readings'), extra=q('.usage-compact').cloneNode(true);
              strip.append(extra);
              const fits=rect(strip.firstElementChild).left>=rect(strip).left-.5 && hit(extra);
              extra.remove();
              return fits;
            })()""")
        assert js("hit(pill()) && [...document.querySelectorAll('#usage-strip .usage-mark')].every(hit)")
        assert js("""q('#usage-strip').offsetWidth && (pill().closest('.activity-head')
            ? rect(pill()).right+8<=rect(q('.activity-head nav')).left
            : rect(pill()).right===innerWidth-18 && (rect(pill()).top>=rect(q('#usage-strip')).bottom ||
              rect(pill()).left>=rect(q('#usage-strip')).right+8)) &&
            !localStorage.getItem('orrery.mobile.sticker-spot')""")
    js("tap('#home-more');tap('[data-home=split]')")
    wait("q('.workspace-picker').open")
    assert js("!q('#phone-home').getClientRects().length")
    js("tap('[aria-label=\"Close agent picker\"]')")
    wait("document.activeElement===q('#home-more') && q('#home-tabs').offsetHeight>=44")

    x, y = js("[rect(pill()).left+22,rect(pill()).top+22]")
    for kind, dx, dy in [('mousePressed', 0, 0), ('mouseMoved', -100, 200), ('mouseReleased', -100, 200)]:
        client.call('Input.dispatchMouseEvent', type=kind, x=x+dx, y=y+dy,
                    button='left', buttons=int(kind!='mouseReleased'), clickCount=1)
    wait("localStorage.getItem('orrery.mobile.sticker-spot') && !pill().classList.contains('auto-slot')")
    assert js("rect(pill()).top>180")


@pytest.mark.parametrize('phone', [(390, 844), (1112, 834)], indirect=True)
def test_reader_more_survives_late_terminal_targets(phone):
    client, js, wait, _ = phone
    js("OrreryMobileTerminal.close()")
    wait("!document.querySelector('#terminal-sheet').open")
    js("""window.q=s=>document.querySelector(s);
        const send=window.fetch;
        window.fetch=async (...args)=>{
            const response=await send(...args);
            if(String(args[0]).endsWith('/view/terminal/targets'))
                await new Promise(resolve=>window.finishTargets=resolve);
            return response;
        };
        window.opening=OrreryMobileTerminal.open('SampleAgent');void 0""")
    wait("!!window.finishTargets && !!q('[data-id=question]')")
    point = js("""(()=>{const r=q('.reader-more').getBoundingClientRect();
        return {x:r.x+r.width/2,y:r.y+r.height/2}})()""")
    client.call('Emulation.setTouchEmulationEnabled', enabled=True)
    client.call('Input.dispatchTouchEvent', type='touchStart', touchPoints=[point])
    client.call('Input.dispatchTouchEvent', type='touchEnd', touchPoints=[])
    wait("!!q('#reader-tools:popover-open .reader-push-bell')")
    # Lose the notification action while the menu is open. Keep only current actions.
    js("OrreryMobilePush.button=()=>null;finishTargets();opening")
    assert js("!q('#reader-tools .reader-push-bell')")
    assert js("!!q('#reader-tools:popover-open [data-tab=terminal]:enabled')")
    js("q('#reader-tools [data-tab=terminal]').click()")
    wait("!!q('#terminal-output') && !q('#reader-tools:popover-open')")


def test_single_pane_first_frame_and_unavailable(phone):
    _, js, wait, _ = phone
    js("""window.q=s=>document.querySelector(s);
      OrreryStickers.observe({revision:1,count:1,origin_instance:'f'.repeat(32)})""")
    wait("q('.reader-bar .sticker-pill')?.offsetWidth===52")
    assert js("""q('.sticker-pill').getBoundingClientRect().bottom<=
        q('.reader-bar').getBoundingClientRect().bottom""")
    js("""q('#terminal-sheet [aria-label="Add SampleAgent to the workspace"]').click()""")
    assert js("""(()=>{
      q('.workspace-picker .workspace-commit').click();
      const c=q('.workspace-card'), f=c.firstElementChild;
      return f.tagName==='IFRAME' && f.inert && c.getAttribute('aria-busy')==='true' &&
        c.querySelector('.workspace-loading strong').textContent==='SampleAgent' &&
        c.querySelector('.workspace-loading').offsetWidth>0 && f.title.includes('SampleAgent')
    })()""")
    js("""window.first=q('.workspace-card iframe');
        window.oldBinding=OrreryMobileWorkspace.viewFor(first);
        oldBinding.unavailable()""")
    wait("!!q('.workspace-unavailable') && !first.inert")
    js("q('.workspace-unavailable button').click();oldBinding.ready()")
    assert js("q('.workspace-card iframe')!==first && !!q('.workspace-loading')")
    wait("!q('.workspace-loading') && !!q('.workspace-card iframe').contentDocument.querySelector('.reader-bar')")
    assert js("q('#mobile-main').hasAttribute('data-single') && !q('.workspace-options').offsetWidth")
    js("window.child=q('.workspace-card iframe').contentDocument")
    wait("!!child.querySelector('[data-id=question]')")
    js("child.querySelector('.reader-more').click()")
    wait("child.querySelector('#reader-tools:popover-open')?.offsetWidth>0")
    assert js("child.querySelector('#reader-tools').innerText.split('\\n')")==[
        'Find in conversation','Terminal','Notifications','Graph and agent panes']
    js("child.querySelector('#reader-tools').hidePopover()")
    js("""window.paper=child.createElement('div');paper.className='conversation-preview';
       child.querySelector('.conversation').append(paper);paper.classList.add('inking')""")
    wait("getComputedStyle(q('.sticker-pill')).visibility==='hidden'")
    js("paper.remove()")
    wait("getComputedStyle(q('.sticker-pill')).visibility==='visible'")


@pytest.mark.parametrize('terminal_only', [True, False])
def test_workspace_parent_controls_without_reader_replacements(phone, terminal_only):
    client, js, wait, state = phone
    state['history_enabled'] = not terminal_only
    if not terminal_only:
        peer = dict(state['snapshot']['agents'][0], name='Peer')
        state['snapshot']['agents'].append(peer)
        state['snapshot']['graph']['nodes'].append(peer)
        state['workspace'] = True
        js("document.dispatchEvent(new Event('visibilitychange'))")
        client.call('Page.enable')
        client.call('Page.addScriptToEvaluateOnNewDocument', source="""
            delete HTMLElement.prototype.showPopover;
            const original=Document.prototype.querySelector;
            Document.prototype.querySelector=function(s) {
              if(s.includes(':popover-open')&&!s.includes(':is('))throw new SyntaxError(s);
              return original.call(this,s);
            };
        """)
    js("""window.q=s=>document.querySelector(s);
        q('#terminal-sheet [aria-label="Add SampleAgent to the workspace"]').click();
        q('.workspace-picker .workspace-commit').click()""")
    wait("!q('.workspace-loading') && !!q('.workspace-reader-frame')")
    if not terminal_only:
        assert js("!q('.workspace-reader-frame').contentWindow.HTMLElement.prototype.showPopover")
    for selector in ('[aria-label="Add agents"]','[aria-label="Graph and agent panes"]','.workspace-options'):
        assert js(f"q('{selector}').offsetWidth>0"), selector
    js("q('.workspace-options').click();q('.workspace-menu .usage-card').click()")
    wait("q('#usage-sheet').open")
    js("""q('#usage-close').click();q('[aria-label="Graph and agent panes"]').click()""")
    wait("q('#graph-panel').offsetHeight>0")
    js("""q('[aria-label="Add agents"]').click()""")
    wait("q('.workspace-picker').open")
    if not terminal_only:
        wait("!!q('.workspace-roster [data-agent=Peer]')")
        js("""q('.workspace-roster [data-agent=Peer]').click();
            q('.workspace-picker .workspace-commit').click();
            q('[aria-label="Agent panes only"]').click()""")
        wait("!q('.workspace-loading') && document.querySelectorAll('.workspace-reader-frame').length===2")
        js("q('.workspace-options').click();q('.workspace-menu .usage-card').click()")
        wait("q('#usage-sheet').open")


def test_demo_and_terminal_warning_clear_first_message(phone):
    _, js, wait, state = phone
    state['terminal_request'] = lambda operation, payload: dict(error='input_unavailable')
    js("document.documentElement.dataset.demo='on';window.q=s=>document.querySelector(s)")
    js("OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent')")
    wait("q('.terminal-message')?.textContent.length>0")
    assert js("""(()=>{
        const bar=q('.reader-bar'), demo=getComputedStyle(bar,'::after');
        const warning=q('.terminal-message').getBoundingClientRect();
        const first=q('.conversation-byline').getBoundingClientRect();
        return demo.content.includes('DEMO') && bar.offsetHeight===48 &&
            warning.top>=bar.getBoundingClientRect().bottom+22 && first.top>=warning.bottom;
    })()""")


def test_terminal_only_workspace_releases_loading_frame(phone):
    _, js, wait, state = phone
    state['history_enabled'] = False
    js("""window.q=s=>document.querySelector(s);
        q('#terminal-sheet [aria-label="Add SampleAgent to the workspace"]').click()""")
    assert js("""(()=>{
        q('.workspace-picker .workspace-commit').click();
        window.frameUnderTest=q('.workspace-card iframe');
        return frameUnderTest.inert && !!q('.workspace-loading')
    })()""")
    wait("""!frameUnderTest.inert && !q('.workspace-loading') &&
        frameUnderTest.contentDocument.querySelector('.terminal-identity')?.offsetHeight>0 &&
        frameUnderTest.contentDocument.querySelector('.terminal-output')?.textContent.includes('Generated terminal tail')""")


def test_two_panes_keep_header_inside_visual_viewport(phone):
    _, js, wait, state = phone
    state['snapshot']['agents'][0].update(model_display='Sample Model', harness='codex')
    peer = dict(state['snapshot']['agents'][0], name='Peer')
    state['snapshot']['agents'].append(peer)
    state['snapshot']['graph']['nodes'].append(peer)
    state['snapshot']['graph']['edges'] = [dict(source='SampleAgent', target='Peer', kind='to', count=4)]
    state['workspace'] = True
    js("""window.q=s=>document.querySelector(s);
        document.dispatchEvent(new Event('visibilitychange'))""")
    wait("!!q('#gsvg [data-name=Peer]')")
    js("""q('#terminal-sheet [aria-label="Add SampleAgent to the workspace"]').click()""")
    wait("!!q('.workspace-roster [data-agent=Peer]')")
    assert js("""(()=>{
        q('.workspace-roster [data-agent=Peer]').click();
        q('.workspace-picker .workspace-commit').click();
        return document.querySelectorAll('.workspace-card[aria-busy=true] .workspace-loading').length===2
    })()""")
    wait("!q('.workspace-loading') && document.querySelectorAll('.workspace-card').length===2")
    js("""window.framesForTest=[...document.querySelectorAll('.workspace-reader-frame')];
        window.tick=()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r(true))));
        window.vv=window.visualViewport;
        window.heightForTest=(h,y)=>{
          Object.defineProperty(vv,'offsetTop',{value:y,configurable:true});
          Object.defineProperty(vv,'height',{value:h,configurable:true});
          vv.dispatchEvent(new Event('resize'));
          return tick()
        };
        window.bounds=f=>{
          const doc=f.contentDocument, box=s=>doc.querySelector(s)?.getBoundingClientRect(),
            outer=f.getBoundingClientRect(), bar=box('.reader-bar'), input=box('.reader-input-bar'),
            send=box('.terminal-send-options')?.height ? box('.terminal-send-options') : box('.voice-mic'),
            title=box('h2'), model=box('.reader-summary');
          return [outer.top,outer.bottom,bar.top,bar.bottom,input.top,title.top,
             model.top,send.bottom,doc.documentElement.clientHeight,f.getAnimations().length,
             model.width>0 && (model.top>=title.bottom || model.left>=title.right),model.bottom]
        }""")
    for i in range(2):
        js(f"window.f=framesForTest[{i}];window.doc=f.contentDocument")
        wait("!!doc.querySelector('.workspace-compose-button')")
        js("doc.querySelector('.workspace-compose-button').click()")
        for height in (None, 844, 420, 305, 260, 190, 355, 844):
            offset = 37 if height == 305 else 0
            if height:
                js(f"heightForTest({height},{offset})")
            top, bottom, bar, end, entry, title, model, send, inner, motions, clear, model_end = js("bounds(f)")
            assert clear and model_end <= end, js("bounds(f)")
            assert top >= offset + 11 and bottom <= offset + (height or 844) - 11 and motions == 0, js("bounds(f)")
            assert min(bar, title, model) >= 0 and end <= entry + 1 and send <= inner + 1, js("bounds(f)")
        assert bottom-top >= 270
        js("doc.querySelector('.workspace-collapse-button').click()")
        wait("!f.hasAttribute('data-composer-overlay')")



def quotas():
    import time
    now=int(time.time())
    def provider(key,*amounts):
        return dict(provider=key,status='available',windows=[
            dict(window_seconds=secs, remaining_percent=n,status='available',
                 observed_at=now-30,resets_at=now+reset)
            for n,secs,reset in zip(amounts,([604800] if len(amounts)==1 else [18000,604800,None]),[15720,98600,907000])])
    return dict(server_time=now,fresh_seconds=300,providers=[
        provider('claude',99,3),provider('codex',60),provider('antigravity',95,33),
        provider('opencode-go',100,100,100),
        dict(provider='dsh',status='available',windows=[],balance_usd='3.68',
             balance_available=True,observed_at=now-30)])


@pytest.mark.parametrize("phone", [(390,867),(411,867)], indirect=True)
def test_usage_geometry_and_theme(phone):
    _,js,wait,state=phone
    state['usage']=quotas()
    js("location.reload()")
    wait("document.querySelectorAll('.usage-compact').length===5")
    start(js,wait)
    js("""window.box=e=>e.getBoundingClientRect();
        tap('#home-more')""")
    js("""window.sheetSpacing=(sheet,first)=>{
        const handle=q(sheet+' .home-handle'), rect=box(q(first));
        const y=box(handle).top+parseFloat(getComputedStyle(handle,'::before').top);
        return [Math.round(y-box(q(sheet)).top),Math.round(rect.top+rect.height/2-y-3)];
    }""")
    assert js("sheetSpacing('#home-menu','[data-home=new]')")==[14,43]
    js("tap('#home-shade');tap('#entry-open')")
    wait("!panel.hidden&&!q('#orbit-usage')")
    assert js("sheetSpacing('#orbit-controls','#orbit-done')")==[14,43]
    assert js("panel.offsetHeight<424&&panel.offsetHeight<=Math.round(innerHeight*.55)+1")
    js("tap('#orbit-done');tap('#usage-strip')")
    wait("q('#usage-sheet').open")
    assert js("""[...document.querySelectorAll('.usage-window-pct,.usage-balance b,.usage-provider-head>span')]
        .every(e=>Math.abs(box(e).right-innerWidth+28)<=1)""")
    assert js("Math.abs(box(q('.usage-bar-meter')).width-innerWidth+252)<=1")
    js("document.documentElement.dataset.colorTheme='light'")
    wait("getComputedStyle(q('#usage-sheet')).backgroundColor===getComputedStyle(panel).backgroundColor && getComputedStyle(panel).backgroundColor.includes('255, 249, 235')")


def test_person_search_and_composition(phone):
    _,js,wait,state=phone
    graph(js,wait,state,3)
    start(js,wait)
    js("""window.people=testNetwork.agents;
        Object.assign(people[1],{role:'検索を確認する担当者'.repeat(8),model:'Nova',provider:'Acme',
            machineSlug:'wsl',isRemote:true});
        tap('#graph-search-toggle');
        window.find=(el,term)=>{el.value=term;el.dispatchEvent(new Event('input'))};
        window.field=q('#agent-search');""")
    for term in ('  AGENT1 ', '検索', 'nova', 'acme', 'WSL'):
        js(f"find(field,'{term}')")
        assert js("q('.agent-result-open strong').textContent")== 'Agent1'
    assert js("q('.person-row.agent-result-open .person-role').scrollWidth>q('.agent-result-open .person-role').clientWidth")
    for theme,expected in [('dark',['rgb(248, 241, 225)','rgb(216, 203, 180)']),
                           ('light',['rgb(48, 41, 30)','rgb(96, 84, 68)'])]:
        js(f"document.documentElement.dataset.colorTheme='{theme}'")
        wait("['strong','.person-role'].map(s=>getComputedStyle(q('.agent-result-open '+s)).color).join('|')===" + repr('|'.join(expected)))
    js("""field.dispatchEvent(new CompositionEvent('compositionstart'));find(field,'Agent0');testNetwork.search()""")
    assert js("q('.agent-result-open strong').textContent")== 'Agent1'
    js("field.dispatchEvent(new CompositionEvent('compositionend'))")
    assert js("q('.agent-result-open strong').textContent")== 'Agent0'
    assert js("!q('.agent-result-open .person-role')&&q('.agent-result-open').offsetHeight===48")
    js("document.documentElement.dataset.demo='on'")
    assert js("field.value==='Agent0' && q('.agent-result-open strong').textContent==='Agent0'")
    assert js("OrreryPeople.matches(people[1],'検索') && OrreryPeople.matches(people[1],'wsl')")


def test_peer_search_both_pickers(phone):
    from test_mobile_graph_no_redraw import peer_snapshot
    _,js,wait,state=phone
    peer=peer_snapshot()
    peer['agents'][0].update(role='翻訳担当',model='Nova',provider='Acme')
    state['peer_snapshot']=peer
    js("location.reload()")
    wait("window.OrreryMobileGraph?.agents().some(a=>a.isRemote)")
    start(js,wait)
    js("""tap('#graph-search-toggle');
        window.find=(field,term)=>{field.value=term;field.dispatchEvent(new Event('input'))};
        window.queries=['  remotefeynMAN ','翻訳','nova','ACME','node-b'];
        window.check=(input,rows)=>queries.map(term=>{
            find(q(input),term);
            return [...document.querySelectorAll(rows)].map(e=>e.textContent).sort();
        })""")
    expected=[['RemoteFeynman']]*4+[['RemoteFeynman','RemoteTuring']]
    assert js("check('#agent-search','.agent-result-open strong')")==expected
    js("tap('#graph-search-toggle');tap('#home-more');tap('[data-home=split]')")
    wait("q('.workspace-picker').open")
    assert js("check('.workspace-picker-search','.workspace-agent-choice strong')")==expected
    js("""window.field=q('.workspace-picker-search');
        field.dispatchEvent(new CompositionEvent('compositionstart'));find(field,'翻訳');
        OrreryMobileWorkspace.refresh()""")
    assert js("document.querySelectorAll('.workspace-agent-choice').length")==2
    js("field.dispatchEvent(new CompositionEvent('compositionend'))")
    assert js("q('.workspace-agent-choice input').dataset.agent")=='RemoteFeynman@node-b'
    js("document.documentElement.dataset.demoSync='failed'")
    assert js("field.value==='翻訳' && getComputedStyle(q('.workspace-roster')).visibility==='hidden'")


def test_legacy_entry_and_long_currency(phone):
    _,js,wait,state=phone
    state['usage']=quotas()
    state['usage']['providers'][-1]['balance_usd']='123456.78'
    js("localStorage.setItem('orrery.mobile.orbitTrial','2');location.reload()")
    wait("document.querySelectorAll('.usage-compact').length===5")
    start(js,wait)
    assert js("q('#orbit-inline').hidden && !q('#orbit-sentence').hidden && !localStorage.getItem('orrery.mobile.orbitTrial')")
    js("tap('#usage-strip')")
    wait("q('#usage-sheet').open && q('#usage-details').textContent.includes('123,456.78')")



@pytest.mark.parametrize('picker',[False,True])
def test_same_demo_sync_preserves_search_during_and_after_ime(phone,picker):
    _,js,wait,state=phone
    graph(js,wait,state,3)
    start(js,wait)
    if picker:
        js("tap('#home-more');tap('[data-home=split]')")
        wait("q('.workspace-picker').open")
    else:
        js("tap('#graph-search-toggle')")
    field='.workspace-picker-search' if picker else '#agent-search'
    rows='.workspace-agent-choice' if picker else '.agent-result-open'
    wait("document.documentElement.dataset.demoSync==='ready'")
    js(f"window.field=q('{field}');window.rows=()=>document.querySelectorAll('{rows}')")
    js("""window.readyAgain=()=>{document.documentElement.dataset.demoSync='ready'};
        field.focus();field.value='Agent1';field.dispatchEvent(new Event('input'));
        field.dispatchEvent(new CompositionEvent('compositionstart'));
        field.value='Agent2';readyAgain()""")
    js("OrreryMobileDemo.refresh()")
    js("field.dispatchEvent(new Event('input'));testNetwork.search();OrreryMobileWorkspace.refresh()")
    assert js("field.value==='Agent2' && rows().length===1 && rows()[0].textContent.includes('Agent1')")
    js("field.dispatchEvent(new CompositionEvent('compositionend'));readyAgain()")
    assert js("field.value==='Agent2' && rows().length===1 && rows()[0].textContent.includes('Agent2')")


def test_demo_keeps_roster_and_attention_targets(phone):
    from test_mobile_graph_no_redraw import peer_snapshot
    _,js,wait,state=phone
    state['snapshot']['agents'][0].update(act_state='question',role='Private role')
    state['peer_snapshot']=peer_snapshot()
    js("location.reload()")
    wait("window.OrreryMobileGraph?.agents().some(a=>a.isRemote)")
    start(js,wait)
    js("tap('#entry-wait')")
    wait("!!q('#attention .terminal-entry') && !!q('#orbit-detail .person-row')")
    js("document.documentElement.dataset.demo='on'")
    assert js("q('#attention .terminal-entry').ariaLabel.includes('SampleAgent')")
    assert js("q('#orbit-detail').textContent.includes('Private role')")
    def check_hidden(selector):
        for status in ('pending', 'failed'):
            js(f"document.documentElement.dataset.demoSync='{status}'")
            assert js(f"getComputedStyle(q('{selector}')).visibility==='hidden'")
        js("document.documentElement.dataset.demoSync='ready'")

    check_hidden('#attention .terminal-entry')
    check_hidden('#orbit-detail .person-row')
    js("tap('#orbit-back');tap('#home-more');tap('[data-home=split]')")
    wait("!!q('.workspace-agent-choice input')")
    check_hidden('.workspace-agent-choice [data-agent]')


@pytest.mark.parametrize('count',range(1,6))
def test_provider_ring_and_detail_pace_colors(phone,count):
    _,js,wait,state=phone
    data=quotas()
    data['providers']=data['providers'][:count]
    state['usage']=data
    js('location.reload()')
    wait(f"document.querySelectorAll('.usage-compact').length==={count}")
    start(js,wait)
    js("window.ringTiers=[...document.querySelectorAll('.usage-compact')].map(e=>e.dataset.usageTier);tap('#usage-strip')")
    wait("q('#usage-sheet').open")
    assert js("""[...document.querySelectorAll('.usage-provider')].every((p,i)=>{
        const row=p.querySelector('.is-binding');
        if(!row)return !!p.querySelector('.usage-balance');
        return row.dataset.usageTier===ringTiers[i]
          && getComputedStyle(row.querySelector('.usage-bar-fill')).backgroundColor===getComputedStyle(row.querySelector('.usage-window-pct')).color;
    })""")
    assert js("getComputedStyle(q('.is-binding .usage-window-pct')).color === 'rgb(255, 175, 134)'")
    if count>1:
        assert js("ringTiers[1]!==ringTiers[0]")


@pytest.mark.parametrize('word', ['node-b', 'RemoteFeynman'])
def test_partial_demo_mask_keeps_other_half_of_activity_target(phone, word):
    import os
    from test_mobile_demo_sync import ON, OFF
    if not os.environ.get('ORRERY_DEMO_BRIDGE_ROOT'):
        pytest.skip('paired desktop scripts required')
    _, js, wait, state = phone
    snap = state['snapshot']
    target = 'RemoteFeynman@node-b'
    snap['agents'][0].update(name=target, act_state='question')
    snap['timeline']['states'] = [dict(name=target, observed_at=snap['observed_at'], to='question')]
    snap['timeline']['mail'] = [dict(key='peer-mail', event_at=snap['observed_at'], kind='to',
                                   source=target, target='Peer', _from='RemoteFeynman', _fromMachine='node-b')]
    peer = dict(snap['agents'][0], name='Peer', act_state='work')
    snap['agents'].append(peer)
    snap['graph']['nodes'].append(peer)
    state['workspace'] = True
    start(js, wait)
    js("document.dispatchEvent(new Event('visibilitychange'))")
    visible = """['#attention','#events'].every(s=>q(s+' .terminal-entry')?.title.includes('RemoteFeynman@node-b'))"""
    wait(visible)
    js("""tap('#home-more');tap('[data-home=split]')""")
    wait("document.querySelectorAll('.workspace-agent-choice input').length===2")
    js("""document.querySelectorAll('.workspace-agent-choice input').forEach(el=>{if(!el.checked)el.click()});
          tap('.workspace-commit');
          window.childLabels=()=>Array.from(document.querySelectorAll('.workspace-card iframe'))
            .flatMap(f=>Array.from(f.contentDocument.querySelectorAll('.workspace-compose-button,.workspace-collapse-button'),
                                   b=>b.ariaLabel))""")
    restored = """q('#events .activity-mail').ariaLabel.includes('RemoteFeynman · node-b') &&
                  childLabels().filter(x=>x.endsWith(' for RemoteFeynman@node-b')).length===2"""
    wait(restored)
    state['demo'] = dict(ON, words=[word])
    js("OrreryMobileDemo.refresh()")
    wait("window.OrreryDemo?.on && document.documentElement.dataset.demoSync==='ready'")
    masked = target.replace(word, '*' * len(word))
    wait(f"""['#attention','#events'].every(s=>{{
        const button=q(s+' .terminal-entry');
        return button?.title.endsWith(' for {masked}') && button.ariaLabel===button.title;
    }})""")
    assert masked.replace('@', ' · ') in js("q('#events .activity-mail').ariaLabel")
    wait(f"childLabels().filter(x=>x.endsWith(' for {masked}')).length===2")
    assert js("childLabels().filter(x=>x.endsWith(' for Peer')).length===2")
    state['demo'] = OFF
    js("OrreryMobileDemo.refresh()")
    wait(visible)
    wait(restored)


@pytest.mark.parametrize('tab', ['orbit', 'trees', 'activity'])
def test_more_actions_return_to_tab(phone, tab):
    from dashboard.mobile_spawn import MobileSpawn
    from test_mobile_spawn import local_catalog
    from test_mobile_models_browser import inventory
    _, js, wait, state = phone
    state['spawn_catalog'] = MobileSpawn(local_catalog, None, None).catalog('fixture', configurable=True)
    state['snapshot']['model_inventory'] = True
    state['inventory'] = inventory()
    start(js, wait)
    js("OrreryMobileAgents.refresh()")
    wait("!q('#model-open').hidden && !q('#mobile-new-agent').hidden")
    if tab != 'orbit':
        js(f"tap('#home-{tab}')")
    wait("!q('.workspace-home-divider') && q('.mobile-brand strong').offsetHeight===22")
    if tab == 'activity':
        assert js("q('#activity').getBoundingClientRect().top===52")
    actions = {
        'new': ('#spawn-sheet', "tap('#spawn-close')"),
        'split': ('.workspace-picker', "tap('[aria-label=\"Close agent picker\"]')"),
        'resources': ('#model-sheet', "tap('#model-close')"),
        'find': ('#graph-search', "q('#agent-search').dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}))"),
        'computer': ('.home-address', "tap('#orbit-done')"),
        'settings': ('#home-settings', "tap('#home-shade')"),
    }
    for action, (selector, close) in actions.items():
        for method in (close, 'history.back()'):
            js("tap('#home-more')")
            wait(f"q('[data-home={action}]').offsetWidth>0")
            js(f"tap('[data-home={action}]')")
            wait(f"q('{selector}')?.offsetWidth>0 && history.state?.orreryLayer>0")
            js(method)
            if action in ('computer', 'settings') and method == 'history.back()':
                wait("!q('#home-menu').hidden && panel.hidden")
                js(method)
            wait(f"!q('{selector}')?.offsetWidth && q('#home-{tab}').ariaPressed==='true' && q('#home-menu').hidden && panel.hidden && (history.state?.orreryLayer||0)==={int(tab=='activity')}")
    assert not state.get('spawn_requests')


def mail_sample(state):
    from test_mobile_graph_no_redraw import peer_snapshot
    snap = state['snapshot']
    agents = [dict(snap['agents'][0], name=name, program='codex-cli', provider='openai', act_state='work')
              for name in ('FoggyFranklin', 'SlateNewton')]
    snap['agents'] = snap['graph']['nodes'] = agents
    peer = state['peer_snapshot'] = peer_snapshot()
    peer['agents'][0].update(name='FoggyFranklin', qualified_name='FoggyFranklin@node-b')
    mail = dict(key='a'*32, source='FoggyFranklin', target='SlateNewton@node-a', kind='to', event_at=snap['observed_at'])
    state['peer_relay'] = {'node-b': {'mail': [mail]}}
    state['mail_page'] = snap['timeline']['mail'] = [dict(mail, key='b'*32, source='GitHub', target='Unknown')]


@pytest.mark.parametrize('phone', [(360, 800), (820, 1180)], indirect=True)
def test_activity_provider_identity_and_spacing(phone):
    _, js, wait, state = phone
    mail_sample(state)
    js('location.reload()')
    wait("window.OrreryMobileGraph?.agents().some(a=>a.isRemote)")
    js("OrreryMobileTerminal.close();window.q=s=>document.querySelector(s)")
    if js('innerWidth<740'):
        js("q('#home-activity').click()")
    js("q('[data-kind=mail]').click()")
    wait("!!q('.activity-mail[data-event^=a] .badge')")
    assert js("Array.from(document.querySelectorAll('.activity-mail .provider-logo'),e=>e.dataset.provider)") == ['anthropic','openai']
    assert js("""[...q('.activity-mail[data-event^=a]').querySelectorAll('.person')].every(p=>{
        const box=s=>p.querySelector(s).getBoundingClientRect(),name=p.querySelector('.name');
        return box('.face').width===(innerWidth<740?22:26) && box('.badge').width===(innerWidth<740?12:14)
          && box('.badge').right<=box('.name').left && name.scrollWidth<=name.clientWidth;
    })""")


@pytest.mark.parametrize('phone', [(360, 800)], indirect=True)
def test_phone_brand_and_graph_details(phone):
    _, js, wait, state = phone
    start(js, wait)
    js("document.documentElement.dataset.demo='on';OrreryStickers.observe({revision:41,count:12,origin_instance:'f'.repeat(32)})")
    wait("q('.sticker-pill').offsetWidth===52")
    for tab in ('trees', 'activity', 'orbit'):
        js(f"tap('#home-{tab}')")
        assert js("""(()=>{
          const box=s=>q(s).getBoundingClientRect(), label=box('.mobile-brand strong'), logo=box('.phone-saturn');
          return logo.top===14 && logo.height===28 && label.top>=logo.top && label.bottom<=logo.bottom &&
            label.left>logo.right && (box('.mobile-brand').right<box('.sticker-pill').left ||
              box('.mobile-brand').bottom<=box('.sticker-pill').top);
        })()""")
    js("""tap('#entry-open');tap('#orbit-adjust');
        const legend=q('#peer-machines-legend');legend.hidden=false;
        legend.replaceChildren(...['alpha','beta','gamma'].map(t=>Object.assign(document.createElement('span'),{textContent:t})));
        [...q('#settings').querySelectorAll('button')].find(b=>b.textContent==='Graph details').click()""")
    assert js("!q('#settings').hidden&&!q('#settings-details').hidden&&q('#settings-details').textContent.includes('alpha · beta · gamma')")


@pytest.mark.parametrize('phone', [(1024, 768)], indirect=True)
def test_ios_working_arc_stays_in_transformed_node(phone):
    _, js, wait, state = phone
    js("""const supports=CSS.supports.bind(CSS);
        CSS.supports=(...args)=>args[0]==='-webkit-touch-callout'||supports(...args)""")
    state['snapshot']['agents'][0]['act_state'] = 'work'
    graph(js, wait, state)
    assert js("""[...testNetwork.elements.node.values()].every(({grp})=>
        grp.hasAttribute('transform') && !!grp.querySelector('circle.motion-ring') && !grp.querySelector('.spin-slot'))""")


def test_sheet_close_icons(phone):
    _, js, wait, state = phone
    graph(js, wait, state, 3)
    start(js, wait)
    for name in ('message-close', 'pair-close', 'period-close', 'entry-done',
                 'orbit-done', 'settings-close'):
        assert js(f"""(() => {{
            const b = q('#{name}');
            return !!(b.title && b.getAttribute('aria-label') &&
                      b.querySelector('svg use[href="#icon-close"]'));
        }})()"""), name
    js("tap('#home-orbit')")
    wait("q('#orbit-done').offsetWidth === 44 && q('#orbit-done').offsetHeight === 44")
    js("tap('#orbit-done')")
    wait("!q('#orbit-done').offsetWidth")


def open_display(js, wait):
    js("tap('#home-more');tap('[data-home=settings]')")
    wait("q('[data-page=display] img')?.naturalWidth>0")
    js("tap('[data-page=display]')")


def test_photo_reply_does_not_move_theme_under_a_finger(phone):
    client, js, wait, _ = phone
    start(js, wait)
    client.call('Emulation.setTouchEmulationEnabled', enabled=True)
    js("""const src=Object.getOwnPropertyDescriptor(HTMLImageElement.prototype,'src');
        Object.defineProperty(HTMLImageElement.prototype,'src',{...src,set(v){
          if(v==='/portraits/photo/Curie.png'){
            window.sample=this;window.release=()=>src.set.call(this,v);
          }else src.set.call(this,v);
        }});
        tap('#home-more');tap('[data-home=settings]');tap('[data-page=display]');
        Promise.all(q('#home-menu').getAnimations().map(a=>a.finished)).then(()=>true)""")
    x, y = js("""(()=>{const r=q('[data-choice=light]').getBoundingClientRect();
        return [r.x+r.width/2,r.y+r.height/2]})()""")
    client.call('Input.dispatchTouchEvent', type='touchStart', touchPoints=[dict(x=x, y=y)])
    js("release()")
    wait("sample.naturalWidth>0")
    assert js(f"document.elementFromPoint({x},{y}).dataset.choice") == 'light'
    client.call('Input.dispatchTouchEvent', type='touchEnd', touchPoints=[])
    wait("document.documentElement.dataset.colorTheme==='light'")
    assert not js("!!q('[data-choice=photo]')")
    js("tap('#home-settings-back');tap('[data-page=display]')")
    assert js("!!q('[data-choice=photo]')")


@pytest.mark.parametrize('phone',[(320,700),(390,844),(411,867),(1180,820)],indirect=True)
def test_device_display_preferences(phone):
    _,js,wait,state=phone
    state['usage']=quotas()
    js("OrreryMobileTerminal.close();window.q=s=>document.querySelector(s);window.tap=s=>q(s).click()")
    wait("q('#home-more').offsetWidth && !history.state?.orreryLayer")
    open_display(js, wait)
    wait("history.state?.orreryLayer===3 && !!q('[data-choice=photo]')")
    js("""tap('[data-choice=auto]');tap('[aria-label="Increase text size"]');
        tap('[data-choice=photo]');tap('[data-page=rings]')""")
    wait("history.state?.orreryLayer===4")
    js("tap('#preferences [role=switch]');history.back()")
    wait("q('[data-page=rings]')===document.activeElement")
    assert js("q('#home-menu').scrollWidth===q('#home-menu').clientWidth")
    js("location.reload()")
    wait("document.querySelectorAll('#usage-readings .usage-compact').length===5")
    js("OrreryMobileTerminal.close();window.q=s=>document.querySelector(s);window.tap=s=>q(s).click()")
    wait("q('#home-more').offsetWidth && !history.state?.orreryLayer")
    assert js("OrreryMobileTheme.textSize()===110 && OrreryMobileTheme.mode==='auto'")
    assert js("!q('#usage-readings .usage-compact').offsetWidth && q('#usage-details').children.length===5")
    open_display(js, wait)
    wait("!!q('[data-choice=photo]')")
    assert js("q('[data-choice=photo]').ariaPressed==='true' && q('[data-page=rings] small').textContent==='4 of 5'")


def test_display_switches_existing_face_and_voice(phone):
    _,js,wait,_=phone
    start(js,wait)
    js("""window.pic=new Image();pic.src='/portraits/Curie.png';
        AGENTSTACK_DEMO.attachPortraitFallback(pic,'SampleCurie',()=>pic.remove());document.body.append(pic)""")
    open_display(js, wait)
    wait("!!q('[data-choice=photo]')")
    js("tap('[data-choice=photo]')")
    wait("pic.src.endsWith('/portraits/photo/Curie.png') && pic.naturalWidth>0")
    js("tap('[data-choice=pixel]');tap('#home-settings-back');tap('[data-page=voice]')")
    assert js("pic.src.endsWith('/portraits/Curie.png')")
    js("tap('[data-choice=ja]');tap('[data-choice=high]')")
    assert js("OrreryReaderVoice.preferences.currentLanguage()==='ja' && OrreryReaderVoice.preferences.currentSensitivity()==='high'")


def test_unchanged_values_follow_settings_immediately(phone):
    _,js,wait,state=phone
    state['usage']=quotas()
    js("location.reload()")
    wait("document.querySelectorAll('#usage-readings .usage-compact').length===5")
    start(js,wait)
    js("""tap('#home-more');tap('[data-home=settings]');tap('[data-page=display]');
        tap('[data-page=rings]');window.dial=()=>q('#usage-readings [data-provider=claude]');
        window.visible=()=>dial().offsetWidth>0;window.toggle=()=>tap('#preferences [aria-label=Claude]')""")
    assert js("""(()=>{const states=[visible()];toggle();states.push(visible());toggle();
        states.push(visible());return states})()""")==[True,False,True]
