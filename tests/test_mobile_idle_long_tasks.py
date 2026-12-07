"""An idle phone page must not build long tasks or redraw unchanged Mail rows."""
import time

from mobile_reader_browser import phone


def agents(count=20, remote=False):
    rows = []
    for i in range(count):
        name = f'Agent{i:02d}' + ('R' if remote else '')
        rows.append(dict(
            name=name, displayName=name, provider='openai', model='gpt-fixture',
            program='codex', running=True, state='run',
            act_state='work' if i % 3 else 'wait', ctx_used=(i * 7) % 100,
            role='Reviewer', machineId='m-b' if remote else 'm-a',
            machineName='node-b' if remote else 'node-a',
            machineSlug='node-b' if remote else 'node-a',
            isRemote=remote, last_active=time.time() - i * 60,
        ))
    return rows


def mail_events(count=48, start=None):
    start = int(time.time()) if start is None else start
    return [dict(key=f'{i:032x}', source=f'Agent{i % 20:02d}', target=f'Agent{(i + 3) % 20:02d}',
                 kind='to' if i % 2 else 'cc', count=1, event_at=start - i * 37) for i in range(count)]


def state_events(count=12):
    now = int(time.time())
    return [dict(name=f'Agent{i % 20:02d}', to='work' if i % 2 else 'wait',
                 observed_at=now - i * 53) for i in range(count)]


def peer_snapshot(count=8, machines=False):
    return dict(
        configured=True, version=1,
        machines=([dict(id='m-a', name='node-a', slug='node-a', tone_token='local', isLocal=True, shareable=True),
                   dict(id='m-b', name='node-b', slug='node-b', tone_token='peer-a', isLocal=False, shareable=True)]
                  if machines else []),
        agents=[dict(name=a['name'], qualified_name=a['name'] + '@node-b', machine_id='m-b',
                     machine_slug='node-b', isLocal=False, shareable=True, running=True, state='run',
                     act_state=a['act_state'], provider='anthropic', program='claude-code',
                     ctx_used=a['ctx_used']) for a in agents(count, remote=True)],
        messages=[],
    )


def load(js, state, *, mail=48, states=12, peer_count=0, machines=False):
    rows = agents()
    state['snapshot']['agents'] = rows
    state['snapshot']['graph'].update(
        nodes=rows,
        edges=[dict(source=rows[i]['name'], target=rows[(i + 1) % len(rows)]['name'], kind='to', count=1)
               for i in range(len(rows))],
        spawn=[])
    state['snapshot']['timeline'].update(
        scope='a' * 32, mail=mail_events(mail), states=state_events(states),
        events_truncated=False, edges_truncated=False, states_truncated=False)
    state['peer_snapshot'] = peer_snapshot(peer_count, machines)
    js("window.testNetwork=null;const original=OrreryMobileNetwork.prototype.update;"
       "OrreryMobileNetwork.prototype.update=function(...args){testNetwork=this;return original.apply(this,args)};")
    js("OrreryMobileAgents.refresh()")


def long_tasks(client, js, action, settle=0.7):
    js("longTasks.length=0")
    js(action)
    js(f"new Promise(r=>setTimeout(r,{int(settle * 1000)}))")
    return js("longTasks.slice()")


def install(js, client):
    js("""window.longTasks=[];
      new PerformanceObserver(list=>{for(const e of list.getEntries())longTasks.push(Math.round(e.duration));})
        .observe({type:'longtask'});""")
    client.call('Emulation.setCPUThrottlingRate', rate=4)


def test_repeated_snapshot_and_one_new_mail_do_not_long_task(phone):
    client, js, wait, state = phone
    js("OrreryMobileTerminal.close()")
    load(js, state)
    wait("testNetwork?.agents.length===20&&document.querySelectorAll('#events article').length===60", 12)
    js("testNetwork.pause();new Promise(r=>setTimeout(r,1200))")
    install(js, client)
    js("window.savedRow=document.querySelector('#events article')")
    for _ in range(3):
        assert long_tasks(client, js, "OrreryMobileAgents.refresh()") == []
    assert js("document.querySelector('#events article')===savedRow")
    assert js("document.querySelectorAll('#events article').length") == 60

    # One new Mail event rebuilds only that row.
    js("window.savedRows=[...document.querySelectorAll('#events article')]")
    state['snapshot']['timeline']['mail'].insert(0, dict(
        key='f' * 32, source='Agent01', target='Agent04', kind='to', count=1,
        event_at=state['snapshot']['timeline']['mail'][0]['event_at'] + 120))
    assert long_tasks(client, js, "OrreryMobileAgents.refresh()") == []
    assert js("document.querySelectorAll('#events article').length") == 61
    assert js("document.querySelectorAll('#events article')[1]===savedRows[0]")
    assert js("savedRows.filter(row=>row.isConnected).length") == 60
    assert 'Agent01' in js("document.querySelector('#events article').textContent")

    # Context readings move every poll; they must repaint rings, not rows.
    for agent in state['snapshot']['agents']:
        agent['ctx_used'] = (agent['ctx_used'] + 5) % 100
    assert long_tasks(client, js, "OrreryMobileAgents.refresh()") == []
    assert js("document.querySelectorAll('#events article').length") == 61


def test_peer_refresh_updates_meters_without_rebuilding_the_menu(phone):
    client, js, wait, state = phone
    js("OrreryMobileTerminal.close()")
    load(js, state, mail=0, states=0, peer_count=8, machines=True)
    wait("testNetwork!==null", 12)
    js("testNetwork.pollPeerSnapshot(true)")
    wait("testNetwork?.agents.length===28&&document.querySelectorAll('.graph-status-agents .graph-status-agent').length>0", 12)
    js("testNetwork.pause();new Promise(r=>setTimeout(r,1200))")
    install(js, client)
    js("window.metersBefore=[...document.querySelectorAll('.graph-status-agents .agent-context-meter')]"
       ".map(m=>m.getAttribute('aria-valuenow')).join(',')")
    js("window.savedButton=document.querySelector('.graph-status-agents .graph-status-agent')")
    for agent in state['peer_snapshot']['agents']:
        agent['ctx_used'] = (agent['ctx_used'] + 9) % 100
    assert long_tasks(client, js, "testNetwork.pollPeerSnapshot(true)", 1.0) == []
    wait("[...document.querySelectorAll('.graph-status-agents .agent-context-meter')]"
         ".map(m=>m.getAttribute('aria-valuenow')).join(',')!==metersBefore", 5)
    assert js("document.querySelector('.graph-status-agents .graph-status-agent')===savedButton")


def test_mail_page_response_reuses_rows_without_long_tasks(phone):
    client, js, wait, state = phone
    js("OrreryMobileTerminal.close()")
    load(js, state, mail=0, states=0, peer_count=1, machines=True)
    state['mail_page'] = mail_events(40)
    wait("testNetwork!==null", 12)
    js("testNetwork.pollPeerSnapshot(true)")
    wait("testNetwork?.agents.length===21", 12)
    js("testNetwork.pause();document.querySelector('[data-view=activity]').click()")
    wait("document.querySelector('#activity').hidden===false&&document.querySelectorAll('#events article').length===40", 12)
    js("new Promise(r=>setTimeout(r,1200))")
    install(js, client)
    js("window.savedMailRow=document.querySelector('#events article')")
    # A second /view/mail response carries the same events; the re-opened view
    # bypasses the page's 9s refresh guard so the fetch really runs again.
    action = ("(()=>{const now=Date.now;Date.now=()=>now()+10000;"
              "document.querySelector('[data-view=activity]').click();Date.now=now;})()")
    assert long_tasks(client, js, action, 1.0) == []
    assert js("document.querySelectorAll('#events article').length") == 40
    assert js("document.querySelector('#events article')===savedMailRow")
