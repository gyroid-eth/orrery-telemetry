"""Metadata changes preserve graph geometry and unaffected portrait nodes."""
import base64
import json
import os
from pathlib import Path

import pytest

from dashboard.mobile_projection import SnapshotStore
from mobile_reader_browser import fail_snapshot_fetch, phone
from test_mobile_projection import inputs


def graph(js,wait,state,count=3):
    sample=state['snapshot']['agents'][0]
    agents=[dict(sample,name='Agent'+str(i),ctx_used=30) for i in range(count)]
    state['snapshot']['agents']=agents
    state['snapshot']['graph'].update(nodes=agents,edges=[],spawn=[])
    js("OrreryMobileTerminal.close();window.testNetwork=null;const original=OrreryMobileNetwork.prototype.update;OrreryMobileNetwork.prototype.update=function(...args){testNetwork=this;return original.apply(this,args)};document.dispatchEvent(new Event('visibilitychange'))")
    wait('testNetwork?.agents.length==='+str(count),12)
    js("testNetwork.mode='all';testNetwork.renderKey='';testNetwork.update(testNetwork.snapshot);testNetwork.pause();testNetwork.hot=0;[...testNetwork.map.values()].forEach((g,i)=>{g.x=80+i*80;g.y=70+i%2*100});OrreryNetworkCore.paint(testNetwork.map,testNetwork.elements,testNetwork.params.NSIZE);window.savedNodes=new Map([...testNetwork.elements.node].map(([name,entry])=>[name,entry.grp]));window.savedPositions=[...testNetwork.map].map(([name,g])=>[name,g.x,g.y]);testNetwork.view={vx:11,vy:22,k:1.3};testNetwork.userView=true;testNetwork.applyView();window.savedView=document.querySelector('#gsvg').getAttribute('viewBox')")


def test_context_refresh_preserves_positions_unaffected_nodes_and_zoom(phone):
    _,js,wait,state=phone
    graph(js,wait,state)
    js("window.changed=structuredClone(testNetwork.snapshot);changed.agents[0].ctx_used=41;testNetwork.update(changed)")
    assert js("testNetwork.elements.node.get('Agent1').grp===savedNodes.get('Agent1')")
    assert js("testNetwork.elements.node.get('Agent2').grp===savedNodes.get('Agent2')")
    assert js("testNetwork.elements.node.get('Agent0').grp.querySelector('.ctx-arc').dataset.remaining")=='59'
    assert js("JSON.stringify([...testNetwork.map].map(([name,g])=>[name,g.x,g.y]))===JSON.stringify(savedPositions)")
    assert js("document.querySelector('#gsvg').getAttribute('viewBox')===savedView")
    assert js('testNetwork.raf===0&&testNetwork.hot===0')
    js('testNetwork.update(changed)')
    assert js('testNetwork.raf===0&&testNetwork.hot===0')


def test_question_refresh_stays_in_front_without_restarting_layout(phone):
    client,js,wait,state=phone
    graph(js,wait,state)
    js("window.changed=structuredClone(testNetwork.snapshot);changed.agents[0].act_state='question';testNetwork.update(changed)")
    assert js("[...document.querySelectorAll('#gsvg>.node')].at(-1).dataset.name")=='Agent0'
    assert js("testNetwork.elements.node.get('Agent1').grp===savedNodes.get('Agent1')")
    assert js("testNetwork.elements.node.get('Agent0').grp.querySelector('.qbub')!==null")
    assert js('testNetwork.raf===0&&testNetwork.hot===0')
    assert js("JSON.stringify([...testNetwork.map].map(([name,g])=>[name,g.x,g.y]))===JSON.stringify(savedPositions)")
    folder=os.environ.get('MOBILE_GRAPH_CAPTURE_DIR')
    if folder:
        js('new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))')
        path=Path(folder);path.mkdir(parents=True,exist_ok=True)
        (path/'graph-metadata.png').write_bytes(base64.b64decode(client.call('Page.captureScreenshot',format='png')['data']))


def test_the_node_and_the_menus_show_act_disp(phone):
    """A waiting row that Telemetry shows as working (#1352)."""
    _,js,wait,state=phone
    graph(js,wait,state)
    state['snapshot']['agents'][0].update(act_state='wait',act_disp='work')
    state['snapshot']['agents'][1].update(act_state='wait')
    js("OrreryMobileAgents.refresh()")
    wait("testNetwork.elements.node.get('Agent1').grp.classList.contains('act-wait')",12)
    menu="[...document.querySelectorAll('#graph-%s-agents .graph-status-agent')].map(row=>row.dataset.name).sort()"
    assert [js(menu%state) for state in ('working','waiting')]==[['Agent0','Agent2'],['Agent1']]
    assert js("testNetwork.elements.node.get('Agent0').grp.classList.contains('act-work')")


def test_edges_roster_and_repeated_scope_selection_still_rebuild(phone):
    _,js,wait,state=phone
    graph(js,wait,state)
    js("window.changed=structuredClone(testNetwork.snapshot);changed.graph.edges=[{source:'Agent0',target:'Agent1',kind:'to',count:3}];testNetwork.update(changed);testNetwork.pause()")
    assert js("testNetwork.edges.length===1&&document.querySelector('#gsvg .edge-count').textContent==='3'")
    assert js("testNetwork.elements.node.get('Agent1').grp!==savedNodes.get('Agent1')")
    js("document.querySelector('[data-mode=all]').click();testNetwork.pause()")
    assert js('testNetwork.map.size')==3
    js("changed=structuredClone(testNetwork.snapshot);changed.agents.pop();changed.graph.nodes=changed.agents;testNetwork.update(changed);testNetwork.pause()")
    assert js('testNetwork.map.size')==2


def test_focus_keeps_period_mail_lineage_and_retired_peers_within_two_hops(phone):
    _,js,wait,state=phone
    graph(js,wait,state,9)
    js("document.querySelector('#graph-past').click()")
    js("""window.changed=structuredClone(testNetwork.snapshot);
      changed.window='m360';
      Object.assign(changed.agents[7],{running:false,state:'retired',retired:true});
      changed.graph.edges=changed.agents.slice(1,7).map((a,i)=>({source:'Agent0',target:a.name,kind:'to',count:10-i}));
      changed.graph.edges.push({source:'Agent7',target:'Agent6',kind:'cc',count:1});
      changed.graph.spawn=[{source:'Agent7',target:'Agent8'}];
      testNetwork.mode='focus';testNetwork.selected='Agent0';testNetwork.renderKey='';testNetwork.update(changed);testNetwork.pause();
      window.priorHot=testNetwork.hot;window.priorNode=testNetwork.elements.node.get('Agent7').grp;
      window.priorEdge=testNetwork.elements.edge.find(edge=>edge.s==='Agent7').ln;
      window.priorBadge=testNetwork.elements.badge.find(edge=>edge.s==='Agent7').tx;""")
    assert js("[...testNetwork.map.keys()].sort()")==[f'Agent{i}' for i in range(8)]
    assert js("priorNode.classList.contains('retired')")
    js("changed=structuredClone(changed);changed.graph.edges.at(-1).count=100;changed.graph.edges.reverse();testNetwork.update(changed)")
    assert js("""testNetwork.raf===0&&testNetwork.hot===priorHot&&
       testNetwork.elements.node.get('Agent7').grp===priorNode&&
       testNetwork.elements.edge.find(edge=>edge.s==='Agent7').ln===priorEdge&&
       priorEdge.getAttribute('stroke-width')==='3.60'&&priorBadge.textContent==='100'""")
    js("changed=structuredClone(changed);changed.window='15m';changed.graph.edges.shift();testNetwork.update(changed);testNetwork.pause()")
    assert js("!testNetwork.map.has('Agent7')&&!testNetwork.map.has('Agent8')")


@pytest.mark.parametrize("mode", ["all", "focus"])
def test_working_ring_is_visible_with_the_selection_ring(phone, mode):
    client, js, wait, state = phone
    client.call('Emulation.setEmulatedMedia', features=[dict(name='prefers-reduced-motion', value='no-preference')])
    graph(js, wait, state)
    js(f"""(() => {{
      const snapshot=structuredClone(testNetwork.snapshot);
      snapshot.agents[0].act_state=snapshot.agents[1].act_state='work';
      snapshot.graph.edges=[{{source:'Agent0',target:'Agent1',kind:'to',count:1}}];
      testNetwork.mode={mode!r};
      testNetwork.update(snapshot);testNetwork.pause();
    }})()""")
    rings = "['Agent0','Agent1'].map(name => getComputedStyle(testNetwork.elements.node.get(name).grp.querySelector('.motion-ring')))"
    assert js(f"{rings}.map(style => [style.opacity, style.animationName, style.animationDuration,"
              "style.getPropertyValue('--decode-spin')])") == [
        ['0.9', 'motion-spin', '2.8s', '2.8s'], ['0.9', 'motion-spin', '2.8s', '2.8s'],
    ]
    assert js("document.querySelector('#gsvg .node[data-decode-active]')===null")
    wait("Number(getComputedStyle(document.querySelector('#gsvg .selnode .ring')).opacity)>0")
    client.call('Emulation.setEmulatedMedia', features=[dict(name='prefers-reduced-motion', value='reduce')])
    assert js(f"{rings}.map(style => [style.opacity, style.animationName])") == [
        ['0.9', 'none'], ['0.9', 'none'],
    ]


def test_activity_refresh_waits_for_pan_but_snapshot_does_not(phone):
    _, js, wait, state = phone
    graph(js, wait, state)
    snapshot = state['snapshot']
    snapshot['timeline']['states'] = [dict(name='Agent0', to='wait', observed_at=snapshot['observed_at'])]
    js("""testNetwork.moveView({...testNetwork.view,vx:20},true);
          window.dispatchEvent(new Event('online'))""")
    wait("testNetwork.snapshot.timeline.states.length===1")
    assert js("!!testNetwork.preview && !document.querySelector('#events .status-line')")
    js("testNetwork.cancelPointers()")
    wait("!!document.querySelector('#events .status-line .terminal-entry')")


def test_preview_positions_approval_without_forcing_layout(phone):
    _, js, wait, state = phone
    graph(js, wait, state)
    set_decode(js, act_state='ask')
    wait("!!document.querySelector('.state-ask')")
    assert js("""(async()=>{
        const n=testNetwork,group=n.elements.node.get('Agent0').grp;
        n.ios=true;
        const ctm=SVGGraphicsElement.prototype.getCTM,style=window.getComputedStyle;
        let reads=0;
        SVGGraphicsElement.prototype.getCTM=function(){reads++;return ctm.call(this)};
        window.getComputedStyle=(...args)=>{if(args[0].closest?.('.act-ask'))reads++;return style(...args)};
        try{
            for(const k of [1.32,.4,1.5]){
                n.moveView({vx:10,vy:20,k},true);
                await new Promise(requestAnimationFrame);
                const m=group.getScreenCTM();
                const anchor=n.net.querySelector('.state-ask').parentNode.getBoundingClientRect();
                if(Math.hypot(m.e-anchor.x,m.f-anchor.y)>1)return 'misplaced';
            }
            return reads;
        }finally{
            SVGGraphicsElement.prototype.getCTM=ctm;window.getComputedStyle=style;n.applyView();
        }
    })()""") == 0
    set_decode(js, act_state='wait')
    wait("!document.querySelector('.state-ask')")


def test_ios_split_preview_covers_the_panel_within_fullscreen_budget(phone):
    client, js, wait, state = phone
    client.call('Emulation.setDeviceMetricsOverride', width=1112, height=834, deviceScaleFactor=2, mobile=True)
    graph(js, wait, state)
    js("testNetwork.ios=true;OrreryMobileTerminal.open('Agent0')")
    wait("!!document.querySelector('[data-id=question]')")
    wait("testNetwork.dimensions().w<innerWidth*.7")
    assert js("""(()=>{
        const n=testNetwork,{w,h}=n.dimensions();
        n.view={...n.view,k:1};n.applyView();
        const start=n.view,box=n.svg.getAttribute('viewBox');
        for(const [dx,dy,k] of [[.4,0,1],[.95,.8,1],[-.95,-.9,1],[0,0,.3]]){
            const next={vx:start.vx-dx*w/k,vy:start.vy-dy*h/k,k};
            n.moveView(next,true);
            if(!n.preview||dx===.4&&n.svg.getAttribute('viewBox')!==box)return false;
            const clip=getComputedStyle(n.svg).clipPath.match(/-?[.0-9]+/g).map(Number);
            const mx=-clip[1]/100,my=-clip[0]/100;
            if(w*(1+2*mx)*h*(1+2*my)>innerWidth*1.4*h*1.4)return false;
            const m=new DOMMatrix(getComputedStyle(n.svg).transform);
            if(m.e>w*mx*m.a||m.f>h*my*m.d||m.e+w*(1+mx)*m.a<w||m.f+h*(1+my)*m.d<h)return false;
        }
        const before=n.elements.node.get('Agent1').grp.getScreenCTM();
        n.applyView();
        const after=n.elements.node.get('Agent1').grp.getScreenCTM();
        return !n.preview&&!n.svg.style.transform&&Math.hypot(before.e-after.e,before.f-after.f)<1;
    })()""")


def test_android_touch_rebase_keeps_preview_layer_and_covers_viewport(phone):
    client, js, wait, state = phone
    client.call('Emulation.setDeviceMetricsOverride', width=412, height=915, deviceScaleFactor=2, mobile=True)
    graph(js, wait, state)
    assert js("""(()=>{
        const n=testNetwork,svg=n.svg,net=n.net;
        if(n.ios)return 'unexpected-ios';
        const r=svg.getBoundingClientRect(),cx=r.left+r.width/2,cy=r.top+r.height/2;
        const {w,h}=n.dimensions(),baseView={...n.view};
        const fire=(type,id,x,y)=>svg.dispatchEvent(new PointerEvent(type,{
            bubbles:true,cancelable:true,pointerId:id,pointerType:'touch',button:0,clientX:x,clientY:y
        }));
        const origApply=n.applyView.bind(n);
        let midTeardowns=0,rebases=0,cornerMissing=0,active=false;
        n.applyView=function(rebase=false){
            if(active&&this.preview&&!rebase)midTeardowns++;
            if(active&&this.preview&&rebase)rebases++;
            return origApply(rebase);
        };
        const checkFrame=()=>{
            if(!n.preview||!net.classList.contains('graph-preview')||!svg.style.transform)return false;
            const clip=getComputedStyle(svg).clipPath.match(/-?[.0-9]+/g).map(Number);
            const my=-clip[0]/100,mx=-(clip[1]??clip[0])/100;
            const m=new DOMMatrix(getComputedStyle(svg).transform);
            if(m.e-w*mx*m.a>0.5||m.f-h*my*m.d>0.5||m.e+w*(1+mx)*m.a<w-0.5||m.f+h*(1+my)*m.d<h-0.5)
                cornerMissing++;
            return true;
        };
        const finish=(fn)=>{
            const before=n.elements.node.get('Agent1').grp.getScreenCTM();
            active=false;fn();
            const after=n.elements.node.get('Agent1').grp.getScreenCTM();
            if(n.preview||svg.style.transform||net.classList.contains('graph-preview')||
               Math.hypot(before.e-after.e,before.f-after.f)>=1)throw Error('bad-finish');
        };
        const steps=12;
        for(let cycle=0;cycle<3;cycle++){
            n.view={...baseView,k:0.45};n.applyView();
            active=true;
            fire('pointerdown',1,cx-25,cy);fire('pointerdown',2,cx+25,cy);
            for(let i=1;i<=steps;i++){
                const s=25+225*i/steps;
                fire('pointermove',1,cx-s,cy);fire('pointermove',2,cx+s,cy);
                if(!checkFrame())throw Error('lost-preview-in-'+cycle+'-'+i);
            }
            finish(()=>{fire('pointerup',2,cx+250,cy);fire('pointerup',1,cx-250,cy);});

            active=true;
            fire('pointerdown',3,cx-180,cy);fire('pointerdown',4,cx+180,cy);
            for(let i=1;i<=steps;i++){
                const s=180-168*i/steps;
                fire('pointermove',3,cx-s,cy);fire('pointermove',4,cx+s,cy);
                if(!checkFrame())throw Error('lost-preview-out-'+cycle+'-'+i);
            }
            finish(()=>{fire('pointerup',4,cx+12,cy);fire('pointerup',3,cx-12,cy);});

            n.view={...baseView,k:3.0};n.applyView();
            active=true;
            fire('pointerdown',5,cx,cy);
            for(let i=1;i<=steps;i++){
                fire('pointermove',5,cx-i*35,cy-i*45);
                if(!checkFrame())throw Error('lost-preview-pan-'+cycle+'-'+i);
            }
            finish(()=>{fire('pointerup',5,cx-steps*35,cy-steps*45);});
        }
        if(midTeardowns!==0||rebases===0||cornerMissing!==0)
            return {midTeardowns,rebases,cornerMissing};
        return 'ok';
    })()""") == 'ok'


def test_ios_clouds_share_the_desktop_raster_under_an_open_reader(phone):
    from test_mobile_graph_no_redraw import peer_snapshot
    client, js, wait, state = phone
    state['peer_snapshot'] = peer_snapshot()
    client.call('Page.addScriptToEvaluateOnNewDocument', source="""
        const supports=CSS.supports.bind(CSS);
        CSS.supports=(k,v)=>k==='-webkit-touch-callout'||supports(k,v);
        let Network;
        Object.defineProperty(window,'OrreryMobileNetwork',{get:()=>Network,
          set:v=>Network=class extends v{constructor(...a){super(...a);window.testNetwork=this}}});
    """)
    client.call('Page.reload', ignoreCache=True)
    wait("window.testNetwork?.agents.length===3")
    js("""testNetwork.mode='all';testNetwork.update(testNetwork.snapshot);
          OrreryMobileTerminal.open('SampleAgent')""")
    wait("!!document.querySelector('[data-id=question]')")
    wait("document.querySelectorAll('.peer-cloud image:not([display])').length===4")
    assert js("""(()=>{
        const n=testNetwork,images=[...n.svg.querySelectorAll('.peer-cloud image')];
        n.moveView({...n.view,vx:n.view.vx+12},true);n.applyView();
        return images.every(i=>i.isConnected&&i.previousElementSibling.getAttribute('display')==='none');
    })()""")


def test_ios_graph_composites_working_ring(phone):
    client,js,wait,state=phone
    client.call('Emulation.setEmulatedMedia', features=[dict(name='prefers-reduced-motion',value='no-preference')])
    graph(js,wait,state)
    js("""const supports=CSS.supports.bind(CSS);
        CSS.supports=(k,v)=>k==='-webkit-touch-callout'||supports(k,v);
        window.work=()=>document.querySelector('.ring-layer .work-ring')""")
    set_decode(js,act_state='wait')
    set_decode(js,64)
    assert js("!!work()")
    assert js("""(async()=>{
      const source=document.querySelector('#gsvg .act-work .motion-ring');
      for(const k of [1,1.25,1.5,1.25,1]){
        testNetwork.view.k=k;testNetwork.applyView();
        await new Promise(requestAnimationFrame);
        const a=source.getBoundingClientRect(),b=work().getBoundingClientRect();
        if(Math.abs(a.x+a.width/2-b.x-b.width/2)>1||Math.abs(a.y+a.height/2-b.y-b.height/2)>1||
           source.getAnimations().length||getComputedStyle(source).visibility!=='hidden'||
           getComputedStyle(work()).visibility!=='visible')return false;
      }
      return work().getAnimations()[0].effect.getTiming().duration===1870;
    })()""")
    js("document.querySelector('.sticker-deck').showModal()")
    wait("work().getAnimations()[0].playState==='paused'")
    js("work().getAnimations()[0].currentTime=935")
    set_decode(js,4)
    assert js("work().getAnimations()[0].currentTime") == pytest.approx(2300,abs=1)
    js("document.querySelector('.sticker-deck').close()")
    wait("work().getAnimations()[0].playState==='running'")
    client.call('Emulation.setEmulatedMedia', features=[dict(name='prefers-reduced-motion',value='reduce')])
    assert js("!work().getAnimations().length")


def test_working_ring_pauses_under_reader_and_stickers(phone):
    _,js,wait,state=phone
    graph(js,wait,state)
    for selector in ['#terminal-sheet','.sticker-deck']:
        set_decode(js,64)
        js(f"document.querySelector('{selector}').showModal()")
        for fresh in [False,True]:
            if fresh:
                set_decode(js,act_state='wait')
                set_decode(js)  # No measured speed yet. Synchronizing must not restart a covered ring.
            js("""window.rotor=testNetwork.elements.node.get('Agent0').grp.querySelector('.motion-ring');
                  window.rotation=rotor.getAnimations().find(a=>a.animationName==='motion-spin')""")
            assert js("rotor instanceof HTMLElement&&rotor.querySelector('circle').getAttribute('pathLength')==='100'")
            wait("rotation.playState==='paused'&&!rotation.pending")
            paused=js("rotation.currentTime")
            js("new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r(1))))")
            assert js("rotation.currentTime")==paused
        js(f"document.querySelector('{selector}').close()")
        wait(f"rotation.playState==='running'&&rotation.currentTime>{paused}")


def test_working_ring_preserves_phase_when_the_phone_graph_updates(phone):
    client, js, wait, state = phone
    client.call('Emulation.setEmulatedMedia', features=[dict(name='prefers-reduced-motion', value='no-preference')])
    graph(js, wait, state)
    drift = js("""(async () => {
      const snapshot=structuredClone(testNetwork.snapshot);
      snapshot.agents[1].act_state='work';
      testNetwork.update(snapshot);
      const frame=() => new Promise(resolve=>requestAnimationFrame(resolve));
      const sample=() => {
        const ring=testNetwork.elements.node.get('Agent1').grp.querySelector('.motion-ring');
        return [ring.getAnimations()[0].effect.getComputedTiming().progress, document.timeline.currentTime];
      };
      const drift=[];
      for (const change of [
        () => { snapshot.agents[1].ctx_used=31; },
        () => { snapshot.agents[2].act_state='question'; },
        () => { snapshot.graph.edges.push({source:'Agent0',target:'Agent1',kind:'to',count:1}); },
      ]) {
        await new Promise(resolve=>setTimeout(resolve,375));
        const [before,start]=sample();
        change();
        testNetwork.update(snapshot);testNetwork.pause();
        await frame();await frame();
        const [after,end]=sample();
        const difference=after-before-(end-start)/2800;
        drift.push(Math.abs(difference-Math.round(difference)));
      }
      return drift;
    })()""")
    assert max(drift) < .07, drift


def decode_sample(js, name='Agent0'):
    return js(f"""(() => {{
      const node=testNetwork.elements.node.get({name!r}).grp;
      const ring=node.querySelector('.motion-ring');
      const style=getComputedStyle(ring);
      return {{duration:parseFloat(style.animationDuration),width:parseFloat(style.strokeWidth),
        filter:style.filter,opacity:style.opacity,animation:style.animationName,
        measured:node.hasAttribute('data-decode-active'),
        spin:node.style.getPropertyValue('--decode-spin'),
        glow:node.style.getPropertyValue('--decode-ring-glow'),
        weight:node.style.getPropertyValue('--decode-ring-weight')}};
    }})()""")


def set_decode(js, tps=None, *, active=True, act_state='work'):
    js(f"""(() => {{
      const snapshot=structuredClone(testNetwork.snapshot);
      const rate={json.dumps(tps)};
      for(const agent of snapshot.agents){{
        agent.act_state={act_state!r};agent.decode_active={'true' if active else 'false'};
        if(rate===null)delete agent.decode_tps;
        else agent.decode_tps=rate;
      }}
      testNetwork.update(snapshot);testNetwork.pause();
    }})()""")


def settle(js):
    js('new Promise(resolve=>setTimeout(resolve,420))')


def test_mobile_decode_ring_varies_spin_and_glow_at_a_fixed_stroke_width(phone):
    client,js,wait,state=phone
    client.call('Emulation.setEmulatedMedia',features=[dict(name='prefers-reduced-motion',value='no-preference')])
    graph(js,wait,state)
    for tps, spin, glow in [
        (1, '4.60s', '0.040'),
        (4, '4.60s', '0.040'),
        (10, '3.70s', '0.106'),
        (25, '2.79s', '0.172'),
        (50, '2.11s', '0.222'),
        (100, '1.43s', '0.272'),
        (200, '0.74s', '0.322'),
        (256, '0.50s', '0.340'),
        (512, '0.50s', '0.340'),
    ]:
        set_decode(js,tps)
        sample=decode_sample(js)
        assert sample['spin']==spin and sample['glow']==glow, (tps, sample)
        assert sample['duration']==pytest.approx(float(spin[:-1]))
        assert sample['width']==pytest.approx(1.6) and sample['weight']==''
        assert sample['animation']=='motion-spin' and sample['measured']


def test_decode_ring_rescales_current_time_when_duration_changes(phone):
    client,js,wait,state=phone
    client.call('Emulation.setEmulatedMedia',features=[dict(name='prefers-reduced-motion',value='no-preference')])
    graph(js,wait,state)
    samples=js("""(() => {
      const snapshot=structuredClone(testNetwork.snapshot);
      const agent=snapshot.agents[0];
      const update=()=>testNetwork.update(snapshot);
      agent.act_state='work';
      delete agent.decode_tps;
      update();
      const ring=testNetwork.elements.node.get('Agent0').grp.querySelector('.motion-ring');
      const animation=ring.getAnimations().find(a=>a.animationName==='motion-spin');
      animation.currentTime=6123;
      const sample=()=>[animation.currentTime,animation.effect.getTiming().duration,
        animation.effect.getComputedTiming().progress,ring.getAnimations().includes(animation)];
      const samples=[sample()];
      for(const rate of [4,200,0]){
        agent.decode_tps=rate;
        update();
        samples.push(sample());
      }
      return samples;
    })()""")
    initial_time, initial_duration, initial_phase, _ = samples[0]
    assert [sample[1] for sample in samples] == [2800, 4600, 740, 2800]
    for time, duration, phase, same_animation in samples[1:]:
        assert same_animation
        assert time == pytest.approx(initial_time * duration / initial_duration)
        assert phase == pytest.approx(initial_phase)


def test_sync_working_rings_preserves_custom_phase_during_a_restack(phone):
    client,js,wait,state=phone
    client.call('Emulation.setEmulatedMedia',features=[dict(name='prefers-reduced-motion',value='no-preference')])
    graph(js,wait,state)
    set_decode(js, 200)
    assert js("""(() => {
      const ring=name=>testNetwork.elements.node.get(name).grp.querySelector('.motion-ring');
      const spin=name=>ring(name).getAnimations().find(a=>a.animationName==='motion-spin');
      const snapshot=structuredClone(testNetwork.snapshot);
      snapshot.agents[1].act_state='wait';
      delete snapshot.agents[1].decode_tps;
      testNetwork.update(snapshot);
      const animation=spin('Agent0');
      animation.currentTime=123;
      const phase=animation.effect.getComputedTiming().progress;
      testNetwork.syncWorkingRings(testNetwork.captureWorkingRingPhases());
      const syncedTime=animation.currentTime;
      snapshot.agents[1].act_state='work';
      snapshot.agents[2].act_state='wait';
      testNetwork.update(snapshot);
      const after=spin('Agent0');
      return [syncedTime,after.currentTime,after.effect.getComputedTiming().progress===phase,
        spin('Agent1').startTime];
    })()""") == [123, 123, True, 0]


@pytest.mark.parametrize('change, duration, replaced, measured', [
    pytest.param("delete snapshot.agents[0].decode_tps; snapshot.agents[2].act_state='question';",
                 2800, False, False, id='fallback-and-restack'),
    pytest.param('Object.assign(snapshot.agents[0], {decode_tps:50, ctx_used:41});',
                 2110, False, True, id='speed-and-context-in-place'),
    pytest.param("snapshot.graph.edges.push({source:'Agent0',target:'Agent1',kind:'to',count:1});",
                 740, True, True, id='edge-rebuild'),
])
def test_decode_ring_preserves_phase_across_graph_mutation(phone, change, duration, replaced, measured):
    client, js, wait, state = phone
    client.call('Emulation.setEmulatedMedia', features=[dict(name='prefers-reduced-motion', value='no-preference')])
    graph(js, wait, state)
    set_decode(js, 200)
    result = js(f"""(() => {{
      const node=()=>testNetwork.elements.node.get('Agent0').grp;
      const spin=()=>node().querySelector('.motion-ring').getAnimations().find(a=>a.animationName==='motion-spin');
      const snapshot=structuredClone(testNetwork.snapshot);
      snapshot.agents.forEach((agent,index)=>Object.assign(agent,{{
        mail_instance_id:'1'.repeat(32),mail_agent_id:index+1}}));
      testNetwork.update(snapshot);
      const original=node(), before=spin();
      before.currentTime=1014;
      const phase=before.effect.getComputedTiming().progress;
      {change}
      testNetwork.update(snapshot);testNetwork.pause();
      const after=spin();
      return {{phase, afterPhase:after.effect.getComputedTiming().progress, time:after.currentTime,
        duration:after.effect.getTiming().duration, replaced:node()!==original,
        measured:node().hasAttribute('data-decode-active')}};
    }})()""")
    assert result['duration'] == duration
    assert result['replaced'] is replaced and result['measured'] is measured
    assert result['phase'] == pytest.approx(274 / 740)
    assert result['afterPhase'] == pytest.approx(result['phase'])
    assert result['time'] == pytest.approx(result['phase'] * duration)


def test_completed_decode_samples_update_working_rings_in_place(phone):
    client,js,wait,state=phone
    client.call('Emulation.setEmulatedMedia',features=[dict(name='prefers-reduced-motion',value='no-preference')])
    graph(js,wait,state)
    set_decode(js,16,active=False)
    assert decode_sample(js)['spin']=='3.23s'
    js("""window.decodeNodes=new Map([...testNetwork.elements.node].map(([name,entry])=>[name,entry.grp]));
      window.decodePositions=JSON.stringify([...testNetwork.map].map(([name,g])=>[name,g.x,g.y]));
      window.decodeView=document.querySelector('#gsvg').getAttribute('viewBox');""")
    set_decode(js,800,active=False)
    assert js("testNetwork.elements.node.get('Agent0').grp===decodeNodes.get('Agent0')")
    assert js("testNetwork.elements.node.get('Agent1').grp===decodeNodes.get('Agent1')")
    assert js("testNetwork.elements.node.get('Agent2').grp===decodeNodes.get('Agent2')")
    assert js("JSON.stringify([...testNetwork.map].map(([name,g])=>[name,g.x,g.y]))===decodePositions")
    assert js("document.querySelector('#gsvg').getAttribute('viewBox')===decodeView")
    assert js('testNetwork.raf===0&&testNetwork.hot===0')
    settle(js)
    sample=decode_sample(js)
    assert sample['duration']==pytest.approx(.50)
    assert sample['measured'] and sample['glow']=='0.340' and sample['filter']!='none'


def test_missing_or_invalid_decode_rate_returns_working_rings_to_defaults(phone):
    client,js,wait,state=phone
    client.call('Emulation.setEmulatedMedia',features=[dict(name='prefers-reduced-motion',value='no-preference')])
    graph(js,wait,state)
    set_decode(js,800,active=False)
    js("window.workingRing=testNetwork.elements.node.get('Agent0').grp")
    for tps in (0,-10,'120',float('nan'),float('inf'),None):
        set_decode(js,tps)
        cleared=decode_sample(js)
        assert not cleared['measured'] and cleared['spin']==cleared['glow']==''
        assert cleared['duration']==pytest.approx(2.8)
        set_decode(js,800,active=False)
    set_decode(js,active=False)
    settle(js)
    assert js("testNetwork.elements.node.get('Agent0').grp===workingRing")
    inactive=decode_sample(js)
    assert inactive['duration']==pytest.approx(2.8) and inactive['width']==pytest.approx(1.6)
    assert inactive['filter']=='none'
    set_decode(js,800,active=False)
    set_decode(js,800,active=False,act_state='wait')
    settle(js)
    waiting=decode_sample(js)
    assert not waiting['measured'] and waiting['spin']==waiting['glow']==''
    assert waiting['opacity']=='0' and waiting['animation']=='none'


def test_reduced_motion_keeps_the_decode_ring_static_but_visible(phone):
    client,js,wait,state=phone
    client.call('Emulation.setEmulatedMedia',features=[dict(name='prefers-reduced-motion',value='no-preference')])
    graph(js,wait,state)
    set_decode(js,800)
    client.call('Emulation.setEmulatedMedia',features=[dict(name='prefers-reduced-motion',value='reduce')])
    settle(js)
    reduced=decode_sample(js)
    assert reduced['animation']=='none' and reduced['filter']=='none'
    assert reduced['opacity']=='0.9'
    assert abs(reduced['width']-1.6)<1e-6 and reduced['weight']==''


def test_expired_stale_snapshot_restores_default_spin_and_glow(phone):
    client, js, wait, state = phone
    client.call('Emulation.setEmulatedMedia', features=[dict(name='prefers-reduced-motion', value='no-preference')])
    graph(js, wait, state, count=1)
    data = inputs()
    clock = [140.0]
    data['agents']['agents'][0].update(name='Agent0', decode_tps=800, decode_active=False, decode_at=100.0)

    def fetch(key):
        if clock[0] > 140 and key in {'agents', 'graph'}:
            raise OSError('roster unavailable')
        return data[key]

    store = SnapshotStore(fetch, clock=lambda: clock[0])
    js(f'testNetwork.update({json.dumps(store.snapshot())});testNetwork.pause()')
    settle(js)
    measured = decode_sample(js)
    assert measured['duration'] == pytest.approx(.50)
    assert measured['filter'] != 'none' and measured['glow']

    clock[0] = 801.0
    expired = store.snapshot()
    assert expired['sources']['agents']['status'] == 'stale'
    js(f'testNetwork.update({json.dumps(expired)});testNetwork.pause()')
    settle(js)
    fallback = decode_sample(js)
    assert fallback['duration'] == pytest.approx(2.8)
    assert fallback['animation'] == 'motion-spin' and fallback['filter'] == 'none'
    assert not fallback['measured'] and fallback['spin'] == fallback['glow'] == ''


@pytest.mark.parametrize('phone', [dict(block_quota=True)], indirect=True)
def test_snapshot_fetch_failure_restores_the_working_ring(phone):
    client, js, wait, state = phone
    client.call('Emulation.setEmulatedMedia', features=[dict(name='prefers-reduced-motion', value='no-preference')])
    state['snapshot']['agents'][0].update(decode_tps=400, decode_avg_tps=600,
                                         decode_active=False, decode_estimated=True)
    graph(js, wait, state, count=1)
    wait("testNetwork.map.has('Agent0') && testNetwork.agents[0]?.decode_tps===400")
    js("window.measuredNode=testNetwork.elements.node.get('Agent0').grp;"
       "window.measuredObservation=testNetwork.snapshot.observed_at")
    settle(js)
    measured = decode_sample(js)
    assert measured['duration'] == pytest.approx(.50) and measured['filter'] != 'none'

    fail_snapshot_fetch(js, wait, elapsed_seconds=701)
    assert js("testNetwork.snapshot.observed_at===measuredObservation")
    assert js("testNetwork.elements.node.get('Agent0').grp===measuredNode")
    assert js("testNetwork.agents[0].running && testNetwork.agents[0].act_state==='work'")
    assert js("Object.keys(testNetwork.agents[0]).filter(key=>key.startsWith('decode_'))") == []
    settle(js)
    fallback = decode_sample(js)
    assert fallback['duration'] == pytest.approx(2.8)
    assert fallback['animation'] == 'motion-spin' and fallback['filter'] == 'none'
    assert not fallback['measured'] and fallback['spin'] == fallback['glow'] == ''


def test_graph_exits_are_opt_in_and_keep_the_underlying_roster(phone):
    _, js, wait, state = phone
    graph(js, wait, state, 4)
    assert js("document.querySelector('#graph-past b').textContent") == '0'
    js("""window.changed=structuredClone(testNetwork.snapshot);
      for (const [i,state] of ['gone','retired','finished'].entries())
        Object.assign(changed.agents[i+1],{running:false,state,retired:state==='retired'});
      changed.graph.edges=[{source:'Agent0',target:'Agent1',kind:'to',count:1}];
      changed.graph.spawn=[{source:'Agent1',target:'Agent2'}];
      testNetwork.update(changed);
      window.pastButton=document.querySelector('#graph-past')""")
    assert js("[...testNetwork.map.keys()]") == ['Agent0']
    assert js("[pastButton.textContent.trim(),pastButton.getAttribute('aria-pressed'),testNetwork.edges.length]") == ['3', 'false', 0]
    js("pastButton.click();testNetwork.update(changed)")
    assert js("[testNetwork.map.size,testNetwork.edges.length,testNetwork.spawn.length]") == [4, 1, 1]
    js("testNetwork.selected='Agent2';pastButton.click()")
    assert js("[testNetwork.map.size,testNetwork.selected,changed.agents.length]") == [1, 'Agent0', 4]
