"""Demo keeps the other machines' Mail flowing, and masks what it draws."""
import os
import time

import pytest

from mobile_reader_browser import phone

ON=dict(version=1,supported=True,on=True,words=['Orchid','RemoteAlpha','RemoteBeta','Fixture Remote','host-b'],
        identity=dict(users=['mira'],hosts=['mira-node']))

LOCAL=dict(id='m-local',slug='fixture-local',name='Fixture Local',peer_id='local-peer',
           isLocal=True,state='connected',color='#888888',shareable=True)
REMOTE=dict(id='m-b',slug='host-b',name='Fixture Remote',peer_id='remote-peer',
            isLocal=False,state='connected',color='#6699cc',shareable=True)


def party(name, machine, local=False):
    return dict(name=name,machine_id=machine,isLocal=local)


def peer_message(key, subject, at):
    return dict(id=key,delivery_state='delivered',resolution_state='resolved',shareable=True,
                synthetic=False,subject=subject,created_ts=at,delivered_at=at,
                sender_party=party('RemoteAlpha','m-b'),
                recipients=[party('RemoteBeta','m-b')])


@pytest.mark.parametrize('phone',[(800,900)],indirect=True)
def test_demo_fetches_peer_snapshot_and_mail_and_masks_its_output(phone):
    if not os.environ.get('ORRERY_DEMO_BRIDGE_ROOT') or not os.environ.get('ORRERY_GRAPH_EFFECTS_BRIDGE_ROOT'):
        pytest.skip('paired desktop demo and graph-effect scripts required')
    _client,js,wait,state=phone
    # The phone fixture opens the full-screen Reader, which pauses the graph.
    js("OrreryMobileTerminal.close()")
    wait("!document.querySelector('#terminal-sheet').open&&!document.querySelector('#graph-panel').hidden")
    now=int(time.time())
    state['demo']=ON
    state['peer_snapshot']=dict(configured=True,version=1,machines=[LOCAL,REMOTE],
        agents=[
            dict(name='SampleAgent',isLocal=True,machine_id='m-local',qualified_name='SampleAgent@fixture-local',
                 running=True,state='run',act_state='work',retired=False,ctx_used=30,shareable=True),
            dict(name='RemoteAlpha',isLocal=False,machine_id='m-b',qualified_name='RemoteAlpha@host-b',
                 running=True,state='run',act_state='work',retired=False,ctx_used=30,shareable=True),
            dict(name='RemoteBeta',isLocal=False,machine_id='m-b',qualified_name='RemoteBeta@host-b',
                 running=True,state='run',act_state='work',retired=False,ctx_used=30,shareable=True),
        ],
        messages=[peer_message('p1','Older peer note',now-60)])
    state['mail']=dict(key='a'*32,source='SampleAgent',target='SampleAgent',kind='to',event_at=now,count=1)

    wait("document.documentElement.dataset.demoSync==='ready'&&window.OrreryDemo?.known",timeout=20)
    js("window.testNetwork=null;const original=OrreryMobileNetwork.prototype.update;"
       "OrreryMobileNetwork.prototype.update=function(...args){window.testNetwork=this;return original.apply(this,args)};"
       "document.dispatchEvent(new Event('visibilitychange'))")
    wait("testNetwork?.agents.length===3&&testNetwork?.peerSnap?.configured===true",timeout=20)
    # The other machines' Mail must be requested with Demo on, not skipped.
    deadline=time.monotonic()+10
    while time.monotonic()<deadline and not any('/view/peer-relay/host-b/view/mail' in path for path in state['get_calls']):
        time.sleep(.05)
    assert any('/view/peer-snapshot' in path for path in state['get_calls'])
    assert any('/view/mail' in path for path in state['get_calls'])
    assert any('/view/peer-relay/host-b/view/mail' in path for path in state['get_calls'])

    js("testNetwork.pollPeerSnapshot=()=>{};testNetwork.mode='all';testNetwork.fit();"
       "window.flights=0;window.flightTimer=setInterval(()=>{if(document.querySelector('.orrery-comet-flight'))window.flights++},40)")
    js("""(() => {
        const original=window.setTimeout;
        window.setTimeout=(fn,delay,...args)=>delay===2000?original(fn,60000,...args):original(fn,delay,...args);
        const at=Math.floor(Date.now()/1000);
        const message={id:'p2',delivery_state:'delivered',resolution_state:'resolved',shareable:true,
            synthetic:false,subject:'Orchid from RemoteAlpha on host-b',created_ts:at,delivered_at:at,
            sender_party:{name:'RemoteAlpha',machine_id:'m-b',isLocal:false},
            recipients:[{name:'RemoteBeta',machine_id:'m-b',isLocal:false}]};
        testNetwork.peerSnap={...testNetwork.peerSnap,messages:[message,...testNetwork.peerSnap.messages]};
        testNetwork.update(testNetwork.snapshot);
    })()""")
    wait("window.flights>0",timeout=10)
    wait("document.querySelector('.mail-arrival')?.textContent.startsWith('******')",timeout=10)
    caption=js("document.querySelector('.mail-arrival').textContent")
    assert caption.startswith('****** from *********** on ******'), caption
    assert 'Orchid' not in caption and 'RemoteAlpha' not in caption and 'host-b' not in caption

    # Every new name on the graph goes through the same mask.
    wait("document.querySelector('#gsvg').textContent.includes('*')",timeout=10)
    graph=js("document.querySelector('#gsvg').textContent")
    assert 'RemoteAlpha' not in graph and 'RemoteBeta' not in graph and 'Fixture Remote' not in graph
    labels=js("""[...document.querySelectorAll('#gsvg [title],#gsvg [aria-label]')]
        .flatMap(node=>[node.getAttribute('title')||'',node.getAttribute('aria-label')||'']).join(' ')""")
    assert 'RemoteAlpha' not in labels and 'Fixture Remote' not in labels
    initials=js("[...document.querySelectorAll('#gsvg .portrait-initials')].map(node=>getComputedStyle(node).visibility)")
    assert initials and all(value=='visible' for value in initials), initials
    js("clearInterval(window.flightTimer)")
