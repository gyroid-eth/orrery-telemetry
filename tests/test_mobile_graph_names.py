"""Mobile labels share zoom rules without changing identity or desktop styling."""
import json
import os

import pytest

from mobile_reader_browser import ROOT, phone
from test_mobile_graph_updates import graph


def named_graph(js,wait,state,scope='all',selected_running=True):
    graph(js,wait,state)
    changed=state['snapshot']
    for i,agent in enumerate(changed['agents']):agent['role']=['Coordinator','Review','Build'][i]
    if not selected_running:
        js("document.querySelector('#graph-past').click()")
    changed['agents'][0].update(running=selected_running,state='run' if selected_running else 'finished')
    changed['graph']['edges']=[dict(source='Agent0',target='Agent'+str(i),kind='to',count=2) for i in [1,2]]
    # Run the real adapter's rebuild/metadata path in either display mode.
    # Showing exited agents resets auto-fit. Treat explicit zooms as a pinch.
    js("testNetwork.selected='Agent0';testNetwork.mode="+json.dumps(scope)+";testNetwork.renderKey='';testNetwork.update("+json.dumps(changed)+");testNetwork.pause();testNetwork.userView=true;testNetwork.view.k=1;testNetwork.applyView()")


@pytest.mark.parametrize('scope',['focus','all'])
@pytest.mark.parametrize('selected_running',[True,False])
def test_overview_keeps_the_focus_name_below_the_75_percent_boundary(phone,scope,selected_running):
    _,js,wait,state=phone
    named_graph(js,wait,state,scope,selected_running)
    for zoom,visible in [(1,True),(.749,False),(.75,True),(1.5,True)]:
        js('testNetwork.view.k='+str(zoom)+';testNetwork.applyView()')
        assert js("[...document.querySelectorAll('#gsvg .node-labels-layer>.node')].filter(n=>getComputedStyle(n.querySelector('text:not([class])')).display!=='none').map(n=>n.dataset.labelFor).sort()")==(
            ['Agent0','Agent1','Agent2'] if visible else [])
        assert js("[...document.querySelectorAll('.focus-name-badges foreignObject')].map(label=>label.dataset.name)")==(
            ['Agent0'] if scope=='focus' and not visible else [])
        assert js("[...document.querySelectorAll('#gsvg>.node .annot-lab,#gsvg>.node .annot-pill')].map(n=>getComputedStyle(n).display!=='none')")==[visible]*6
    assert js("getComputedStyle(document.querySelector('#gsvg .selnode>text:not([class])')).fontSize")==('11px' if selected_running else '10.5px')
    assert js("[...document.querySelectorAll('#gsvg .node:not(.selnode)>text:not([class])')].map(n=>getComputedStyle(n).fontSize)")==['10px']*2
    assert js("[...document.querySelectorAll('#gsvg>.node')].every(n=>Number(document.querySelector('#gsvg .node-labels-layer [data-label-for=\"'+n.dataset.name+'\"] text:not([class])').getAttribute('y'))<Number(n.querySelector('.annot-lab').getAttribute('y')))")
    js("testNetwork.select('Agent1');testNetwork.pause();testNetwork.view.k=1;testNetwork.applyView()")
    assert js("getComputedStyle(document.querySelector('#gsvg .selnode>text:not([class])')).fontSize")=='11px'
    assert js("getComputedStyle(testNetwork.elements.node.get('Agent0').lbl.querySelector('text:not([class])')).fontSize")=='10px'


@pytest.mark.parametrize('pinch',[False,True])
def test_moving_graph_paints_the_working_rings_inline_then_releases_them(phone,pinch):
    client,js,wait,state=phone
    client.call('Emulation.setTouchEmulationEnabled',enabled=True,maxTouchPoints=5)
    named_graph(js,wait,state)
    x,y=js("""(()=>{
      const n=testNetwork,box=n.svg.getBoundingClientRect();
      n.view={vx:0,vy:0,k:1};n.applyView();
      window.ring=n.svg.querySelector('.act-work .motion-ring');
      window.spin=ring.getAnimations().find(a=>a.animationName==='motion-spin');
      window.inlineRing=()=>getComputedStyle(ring).willChange==='contents';
      return [box.x+box.width/2,box.y+box.height*.65];
    })()""")
    wait("!inlineRing()")  # Let the fixture's zoom settle before the gesture.
    assert js("!!spin")
    for phase,d in [('Start',35),('Move',60),('Move',75)]:
        points=[dict(x=x-d,y=y,id=1)]
        if pinch:
            points.append(dict(x=x+d,y=y,id=2))
        client.call('Input.dispatchTouchEvent',type='touch'+phase,touchPoints=points)
    wait('inlineRing()')
    assert js("ring.getAnimations().includes(spin)&&spin.playState==='running'")
    assert js("testNetwork.view.k>1" if pinch else "testNetwork.view.vx>0")
    client.call('Input.dispatchTouchEvent',type='touchCancel' if pinch else 'touchEnd',touchPoints=[])
    wait('!inlineRing()')
    assert js("ring.getAnimations().includes(spin)&&spin.playState==='running'")


def test_touch_highlights_edges_and_portraits_without_fading(phone):
    client,js,wait,state=phone
    client.call('Emulation.setTouchEmulationEnabled',enabled=True,maxTouchPoints=2)
    named_graph(js,wait,state)
    point=js("""(()=>{
      const n=testNetwork,g=n.map.get('Agent0'),{w,h}=n.dimensions();
      OrreryNetworkCore.paint(n.map,n.elements,n.params.NSIZE);
      n.view={vx:g.x-w/2,vy:g.y-h/2,k:1};n.applyView();
      const m=n.elements.node.get('Agent0').grp.getScreenCTM();
      return {x:m.e,y:m.f,id:1};
    })()""")
    client.call('Input.dispatchTouchEvent',type='touchStart',touchPoints=[point])
    try:
        wait("testNetwork.highlighted==='Agent0'")
        for selector in ['.edge.hl','.node.hl circle','.node.hl .portrait-shade','.node-labels-layer .node text']:
            assert js(f"""(()=>{{
              const els=[...document.querySelectorAll('#gsvg {selector}')];
              return els.length>0&&els.every(el=>getComputedStyle(el).transitionDuration==='0s');
            }})()"""),selector
    finally:
        client.call('Input.dispatchTouchEvent',type='touchCancel',touchPoints=[])


def test_overview_retains_the_selected_peer_name(phone):
    _,js,wait,state=phone
    named_graph(js,wait,state,'focus')
    js("testNetwork.view.k=.45;testNetwork.applyView();testNetwork.highlightLinks('Agent1')")
    # The selected label can move below or beside a face near the top edge.
    assert js("""[...document.querySelectorAll('.focus-name-badges foreignObject')].map(label=>[
      label.dataset.name,getComputedStyle(label.querySelector('span')).backgroundColor!=='rgba(0, 0, 0, 0)',
    ])""")==[['Agent0',True],['Agent1',True]]
    assert js("""(()=>{
      const selected=document.querySelector('.focus-name-badges [data-name=Agent0] span');
      const box=selected.getBoundingClientRect();
      return getComputedStyle(selected).visibility==='visible'&&box.top>=60&&
        [...document.querySelectorAll('#gsvg .node .ring')].every(e=>{
          const face=e.getBoundingClientRect();
          return face.bottom<box.top||face.top>box.bottom||face.right<box.left||face.left>box.right;
        });
    })()""")


@pytest.mark.parametrize('phone',[(393,852),(820,1180)],indirect=True)
def test_crowded_selected_name_tracks_portrait_during_zoom_and_pan(phone):
    _,js,wait,state=phone
    named_graph(js,wait,state,'focus')
    wait("""(()=>{const n=testNetwork,r=n.svg.getBoundingClientRect(),{w,h}=n.dimensions();
        return w===r.width&&h===r.height&&h>0})()""")
    assert js("""(()=>{
      const n=testNetwork,p=n.map.get(n.selected),svg=n.svg.getBoundingClientRect();
      // Block all four nearby candidates but leave the distant screen edges free.
      if(n.phoneBounds)n.phoneBounds.labels=[[p.x,p.y,300,200]];
      for(let i=0;i<=20;i++){
        const k=.3+i*.02,x=svg.width/2+(20-svg.width/2)*i/20,y=svg.height/2;
        n.view={k,vx:p.x-x/k,vy:p.y-y/k};
        n.applyView();
        const text=n.focusNames.get(n.selected).querySelector('span'),b=text.getBoundingClientRect();
        if(getComputedStyle(text).visibility!=='visible'||b.left<svg.left+3||b.right>svg.right-3||
           Math.abs(b.left+b.width/2-svg.left-x)>(n.phoneBounds?b.width/2:62)||
           Math.abs(b.bottom-(svg.top+y-n.portraitRadius()*k-(n.phoneBounds?12:4)))>3)
          return [i,x,y,b.left,b.bottom,svg.left,svg.top,svg.width,svg.height,n.phoneBounds?.top];
      }
      return true;
    })()""") is True


def test_mobile_name_rule_does_not_change_desktop_node_styles(phone):
    _,js,wait,state=phone
    named_graph(js,wait,state)
    js("document.body.classList.remove('mobile');window.mobileStyle=document.querySelector('link[href=\"/mobile.css\"]');mobileStyle.disabled=true;window.desktopStyle=()=>[...document.querySelectorAll('#gsvg .node-labels-layer>.node')].map(n=>{const s=getComputedStyle(n.querySelector('text:not([class])'));return[s.display,s.fontFamily,s.fontSize,s.fontWeight,s.fill]});window.desktopBefore=desktopStyle()")
    js('mobileStyle.disabled=false')
    assert js('desktopStyle()')==js('desktopBefore')
    assert js("desktopStyle().map(s=>s[2])")==['11px']*3


def test_large_all_view_uses_the_same_mobile_zoom_boundary(phone):
    _,js,wait,state=phone
    graph(js,wait,state,301)
    js("const changed=structuredClone(testNetwork.snapshot);changed.agents.forEach(a=>a.role='Review');testNetwork.update(changed);testNetwork.pause();testNetwork.view.k=.75;testNetwork.applyView()")
    assert js("document.querySelector('#net').classList.contains('dense')")
    assert js("[...document.querySelectorAll('#gsvg .node-labels-layer .node>text:not([class])')].filter(n=>getComputedStyle(n).display!=='none').length")==301
    assert js("[...document.querySelectorAll('#gsvg>.node>.annot-lab')].filter(n=>getComputedStyle(n).display!=='none').length")==301
    js('testNetwork.view.k=.749;testNetwork.applyView()')
    assert js("[...document.querySelectorAll('#gsvg .node-labels-layer .node>text:not([class]),#gsvg>.node>.annot-lab,#gsvg>.node>.annot-pill')].every(n=>getComputedStyle(n).display==='none')")


def test_role_pills_measure_each_final_label_once_without_replacing_text_nodes(phone):
    _,js,wait,state=phone
    graph(js,wait,state,42)
    assert js("""(()=>{
      const n=testNetwork,d=structuredClone(n.snapshot);
      d.agents.forEach((a,i)=>a.role=i+' 日本語と英語の長い役割を確認する Test');
      n.update(d);n.pause();n.view.k=1;n.applyView();
      const labels=[...n.svg.querySelectorAll('text.annot-lab')];
      let reads=0;
      const nodes=labels.map(label=>{
        const measure=label.getBBox.bind(label);
        label.getBBox=()=>{reads++;return measure()};
        return label.firstChild;
      });
      n.fitRolePills();
      n.fitRolePills();
      return labels.length===42&&reads===42&&labels.every((label,i)=>{
        const rect=label.previousElementSibling,box=label.getBBox();
        return label.firstChild===nodes[i]&&label.textContent.endsWith('…')&&
          +rect.getAttribute('width')===box.width+10&&+rect.getAttribute('x')===box.x-5;
      });
    })()""")


def test_role_pills_fit_after_zoom_and_fonts_load(phone):
    _,js,wait,state=phone
    graph(js,wait,state)
    roles=['日本語の役割札','Build tests','Goo メニューを見た目そのまま軽くする']
    peer_role='スマホで途中の改行を送れるように調整する'
    for agent,role in zip(state['snapshot']['agents'],roles):
        agent['role']=role
    state['peer_snapshot']=dict(
        configured=True,
        machines=[dict(id='local',name='Local',slug='local',isLocal=True),
                  dict(id='remote',name='Remote',slug='remote',isLocal=False)],
        agents=[dict(name='PeerCurie',machine_id='remote',isLocal=False,running=True,role=peer_role)],
        messages=[],
    )
    js("""testNetwork.view.k=.5;testNetwork.applyView();testNetwork.pollPeerSnapshot(true);
      document.dispatchEvent(new Event('visibilitychange'))""")
    wait("testNetwork.map.get('Agent2')?.roleLabel==="+json.dumps(roles[2])
         +"&&testNetwork.map.has('PeerCurie@remote')",12)
    assert js("[...document.querySelectorAll('.annot-lab,.annot-pill')].every(el=>getComputedStyle(el).display==='none')")
    js('''window.rolePills=()=>Object.fromEntries([...testNetwork.elements.node].map(([name,{grp}])=>{
      const text=grp.querySelector('.annot-lab'),pill=grp.querySelector('.annot-pill');
      const label=text.getBBox(),frame=pill.getBBox();
      return [name,{text:text.textContent,aria:grp.getAttribute('aria-label'),width:frame.width,
        fits:label.width>0&&frame.x<label.x&&frame.x+frame.width>label.x+label.width}];
    }));testNetwork.zoom(2)''')
    wait("Object.values(rolePills()).every(pill=>pill.fits&&pill.width<=110.01)&&rolePills().Agent2.text.endsWith('…')")
    pills=js('rolePills()')
    assert [pills['Agent0']['text'],pills['Agent1']['text']]==roles[:2]
    for name in ('Agent2','PeerCurie@remote'):
        assert pills[name]['text'].endswith('…')
    assert pills['Agent2']['aria'].endswith(roles[2])
    assert pills['PeerCurie@remote']['aria'].endswith(peer_role)

    # The rectangles are not measured again for a zoom, and still hold their text.
    for zoom in (.75,.9,1,1.3,2,3,4):
        js('testNetwork.view.k='+str(zoom)+';testNetwork.applyView();new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))')
        assert js("Object.values(rolePills()).every(pill=>pill.fits&&pill.width<=110.01)"),(zoom,js('rolePills()'))

    # A narrower loaded font can make the original text fit again.
    js("""document.querySelector('#gsvg .node[data-name=Agent2] .annot-lab').style.fontSize='4px';
      document.fonts.dispatchEvent(new Event('loadingdone'))""")
    wait('rolePills().Agent2.text==='+json.dumps(roles[2])+'&&rolePills().Agent2.fits')

    js("testNetwork.activateNode('Agent2')")
    # The initial pane lookup replaces the reader bar when it completes.
    wait("!!document.querySelector('.reader-pane-recovery')")
    wait("document.querySelector('.reader-summary:not([hidden]) .reader-model')?.textContent==='Agent details'")
    js("document.querySelector('.reader-summary').click()")
    assert js("document.querySelector('.reader-detail-role').textContent")==roles[2]


def test_role_text_stays_above_its_pill_when_metadata_reuses_the_portrait(phone):
    _,js,wait,state=phone
    state['portrait']=(ROOT/'dashboard/portraits_64/Curie.png').read_bytes()
    named_graph(js,wait,state)
    js('''window.roleNode=testNetwork.elements.node.get('Agent0').grp;
      window.rolePortrait=roleNode.querySelector('.pimg');
      const changed=structuredClone(testNetwork.snapshot);
      changed.agents[0].role='Updated role after rendering';
      testNetwork.update(changed);
    ''')
    assert js("rolePortrait!==null&&roleNode.querySelector('.pimg')===rolePortrait")
    assert js("roleNode.querySelector('.annot-pill').nextElementSibling===roleNode.querySelector('.annot-lab')")
    wait("roleNode.querySelector('.annot-lab').textContent.endsWith('…')")


@pytest.mark.parametrize('scope',['focus','all'])
def test_demo_masks_each_name_without_changing_the_reader_target(phone,scope):
    if not os.environ.get('ORRERY_DEMO_BRIDGE_ROOT'):pytest.skip('paired desktop scripts required')
    _,js,wait,state=phone
    named_graph(js,wait,state,scope)
    state['demo']=dict(version=1,supported=True,on=True,words=['Agent0','Agent1','Agent2'],identity=dict(users=['viewer'],hosts=['viewer-host']))
    js('OrreryMobileDemo.refresh()')
    wait("[...document.querySelectorAll('#gsvg .node-labels-layer .node>text:not([class])')].every(n=>n.textContent==='******')")
    assert js("testNetwork.elements.node.get('Agent1').grp.getAttribute('aria-label').includes('Agent1')") is False
    # A metadata replacement must also be remasked, not just the initial nodes.
    js("const changed=structuredClone(testNetwork.snapshot);changed.agents[1].ctx_used=41;testNetwork.update(changed);testNetwork.pause()")
    wait("testNetwork.elements.node.get('Agent1').lbl.querySelector('text:not([class])').textContent==='******'")
    js("testNetwork.elements.node.get('Agent1').grp.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}))")
    if scope=='focus':
        assert js('testNetwork.selected')=='Agent1'
        js("testNetwork.elements.node.get('Agent1').grp.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}))")
    wait("document.querySelector('#terminal-sheet').open&&document.querySelector('[data-id=result]')!==null")
    assert any('/view/conversation?name=Agent1' in p for p in state['get_calls'])
    assert not any('name=%2A' in p for p in state['get_calls'])


def test_zoom_role_layer_and_spacing_restore_on_overview(phone):
    _,js,wait,state=phone
    graph(js,wait,state,2)
    assert js('''(()=>{
      const n=testNetwork,core=OrreryNetworkCore;
      n.view.k=.5;n.applyView();
      const [a,b]=n.map.values();
      Object.assign(a,{x:110,y:100,roleLabel:'日本語の担当者を確認'});
      Object.assign(b,{x:110,y:145,roleLabel:'Review'});
      n.drawElements();
      const o=n.elements.node.get('Agent0'),layer=n.elements.roles;
      const metrics=a._labelMetrics;
      if(a._labelHeight||!(layer.compareDocumentPosition(o.grp)&Node.DOCUMENT_POSITION_FOLLOWING))return false;
      n.view.k=1;n.applyView();n.fitRolePills();
      const [plate,text]=o.role.children;
      if(plate.href.baseVal!=='#'+o.grp.querySelector('.annot-pill').id||
         text.href.baseVal!=='#'+o.grp.querySelector('.annot-lab').id||
         getComputedStyle(plate).fillOpacity>=1||getComputedStyle(o.grp.querySelector('.annot-lab')).opacity!=='0')return false;
      if(b.y-a.y<69||a._labelWidth<90||o.role.getAttribute('transform')!==o.grp.getAttribute('transform'))return false;
      const y=a.y;
      n.view.k=1.2;n.applyView();n.fitRolePills();
      if(a.y!==y||metrics!==a._labelMetrics)return false;
      core.paint(n.map,n.elements,26);
      if(a._labelHeight!==140||a._labelMetrics!==metrics)return false;
      n.view.k=.5;n.applyView();
      return a.y===100&&b.y===145&&!a._labelHeight&&getComputedStyle(plate).display==='none';
    })()''')


def test_role_layer_follows_metadata_replacement(phone):
    _,js,wait,state=phone
    graph(js,wait,state)
    assert js('''(()=>{
      const n=testNetwork,d=structuredClone(n.snapshot);
      const change=role=>{d.agents[0].role=role;n.update(structuredClone(d));n.pause()};
      change('検証');
      const entry=n.elements.node.get('Agent0'),first=entry.role;
      change('実装');
      if(first.isConnected||!entry.role.isConnected||entry.roleSource.textContent!=='実装')return false;
      change('');
      return !entry.role&&n.elements.roles.childElementCount===0;
    })()''')
