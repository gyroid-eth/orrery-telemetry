"""Repeated snapshots must not rebuild unchanged mini-map nodes or flash portraits."""
from mobile_reader_browser import phone

FLUSH = "new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)))"
NAMES = ['AlphaFeynman', 'BetaTuring', 'GammaCurie', 'DeltaBohr', 'EpsilonGauss', 'ZetaNoether']
REMOTE = ['RemoteFeynman', 'RemoteTuring']


def local_agents(count=6):
    return [dict(name=NAMES[i], provider='openai', model='gpt-fixture', running=True,
                 state='run', act_state='work', ctx_used=20 + i, role='Reviewer',
                 machineId='m-a', machineName='node-a', machineSlug='node-a',
                 isRemote=False, displayName=NAMES[i])
            for i in range(count)]


def peer_snapshot():
    return dict(
        configured=True, version=1,
        machines=[dict(id='m-a', name='node-a', slug='node-a', tone_token='local', isLocal=True, shareable=True),
                  dict(id='m-b', name='node-b', slug='node-b', tone_token='peer-a', isLocal=False, shareable=True)],
        agents=[dict(name=name, qualified_name=name + '@node-b', machine_id='m-b', machine_slug='node-b',
                     isLocal=False, shareable=True, running=True, state='run', act_state='work',
                     provider='anthropic', program='claude-code', ctx_used=30 + i)
                for i, name in enumerate(REMOTE)],
        messages=[],
    )


def test_repeated_snapshots_keep_node_elements_and_never_add_a_portrait_image(phone):
    client, js, wait, state = phone
    agents = local_agents()
    edges = [dict(source=agents[0]['name'], target=a['name'], kind='to', count=1) for a in agents[1:]]
    spawn = [dict(source=agents[0]['name'], target=a['name']) for a in agents[1:4]]
    state['snapshot']['agents'] = agents
    state['snapshot']['graph'].update(nodes=agents, edges=edges, spawn=spawn)
    state['peer_snapshot'] = peer_snapshot()
    js("OrreryMobileTerminal.close();window.testNetwork=null;const original=OrreryMobileNetwork.prototype.update;"
       "OrreryMobileNetwork.prototype.update=function(...args){testNetwork=this;return original.apply(this,args)};"
       "document.dispatchEvent(new Event('visibilitychange'))")
    # Peer agents join on the next snapshot, 13 seconds after the last one.
    wait('testNetwork?.agents.length===8', 20)
    js("testNetwork.mode='all';testNetwork.layoutKey='';testNetwork.renderKey='';testNetwork.update(testNetwork.snapshot);"
       "testNetwork.pause();testNetwork.hot=0;"
       "[...testNetwork.map.values()].forEach((g,i)=>{g.x=80+(i%5)*90;g.y=70+Math.floor(i/5)*130});"
       "OrreryNetworkCore.paint(testNetwork.map,testNetwork.elements,testNetwork.params.NSIZE);")
    js(FLUSH)
    js("""window.addedPortraits=0;window.longTasks=[];
      new MutationObserver(records=>{for(const r of records){for(const n of r.addedNodes){
        if(n.nodeType!==1)continue;
        if(n.matches&&n.matches('image.pimg'))addedPortraits++;
        else if(n.querySelectorAll)addedPortraits+=n.querySelectorAll('image.pimg').length;}}})
        .observe(document.getElementById('gsvg'),{childList:true,subtree:true});
      new PerformanceObserver(list=>{for(const e of list.getEntries())longTasks.push(e.duration);})
        .observe({type:'longtask'});
      window.savedNodes=new Map([...testNetwork.elements.node].map(([name,entry])=>[name,entry.grp]));""")
    js("new Promise(r=>setTimeout(r,60))")
    js("longTasks.length=0")
    result = js("""(async () => {
      const waitFrame=()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));
      const changed=[];
      for(let n=0;n<8;n++){
        const snap=structuredClone(testNetwork.snapshot);
        snap.agents.forEach((agent,i)=>{agent.ctx_used=(agent.ctx_used+7)%100;});
        const remote=testNetwork.peerSnap?.agents?.[0];
        if(remote)remote.ctx_used=((remote.ctx_used||0)+11)%100;
        snap.graph.spawn=[...snap.graph.spawn].reverse();
        testNetwork.update(snap);testNetwork.pause();
        await waitFrame();
        changed.push([...testNetwork.elements.node].filter(([name,entry])=>entry.grp!==savedNodes.get(name)).map(([name])=>name));
      }
      return {changed, addedPortraits, longTasks:longTasks.slice(),
        values:[...testNetwork.elements.node].map(([name,entry])=>[name,entry.grp.querySelector('.ctx-arc')?.dataset.remaining])};
    })()""")
    assert result['changed'] == [[]] * 8, result['changed']
    assert result['addedPortraits'] == 0, result['addedPortraits']
    assert result['longTasks'] == [], result['longTasks']
    assert js("[...document.querySelectorAll('#gsvg image.pimg')]"
              ".every(img=>getComputedStyle(img).visibility==='hidden')")

    # A real state change is still reflected, and the element survives.
    js("window.savedNode=testNetwork.elements.node.get('AlphaFeynman').grp;"
       "window.changed=structuredClone(testNetwork.snapshot);window.changed.agents[0].act_state='question';"
       "testNetwork.update(window.changed);testNetwork.pause();")
    assert js("testNetwork.elements.node.get('AlphaFeynman').grp===savedNode")
    assert js("testNetwork.elements.node.get('AlphaFeynman').grp.querySelector('.qbub')!==null")
    assert js("testNetwork.elements.node.get('BetaTuring').grp===savedNodes.get('BetaTuring')")
