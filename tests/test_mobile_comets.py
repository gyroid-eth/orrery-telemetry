"""The phone replays new deliveries and presents the cockpit's graph effects."""
import json
import os
import time
from pathlib import Path
import subprocess

import pytest

from mobile_reader_browser import phone
from test_mobile_graph_updates import graph

ROOT = Path(__file__).resolve().parents[1]


def node(code):
    prefix = """
const {Deliveries}=require('./dashboard/mobile/mail_comets.js');
const event=(key,event_at=101,kind='to')=>({key,event_at,source:'Alpha',target:'Beta',kind});
const snapshot=(mail=[],observed_at=101,window='day',scope='fixture',status='available')=>
  ({window,sources:{mail:{status,observed_at}},timeline:{scope,mail}});
const keys=events=>events.map(event=>event.key);
"""
    result = subprocess.run(['node', '-e', prefix + code], cwd=ROOT, capture_output=True,
                            text=True, check=True, timeout=10)
    return json.loads(result.stdout)


def test_new_delivery_on_same_second_and_count_expiry_do_not_hide_new_mail():
    assert node("""
const d=new Deliveries(),old=event('old',99),to=event('to',100),cc=event('cc',100,'cc');
const first=d.observe(snapshot([old],100.9),true);
const changes=d.observe(snapshot([cc,to,old],102),true);
const replay=d.observe(snapshot([old],100.9),true);
const repeat=d.observe(snapshot([cc,to,old],102),true);
const later=d.observe(snapshot([event('later',102),cc],103),true);
console.log(JSON.stringify([first,keys(changes),replay,repeat,keys(later)]));
""") == [[], ['cc', 'to'], [], [], ['later']]


def test_peer_messages_feed_the_same_delivery_queue():
    assert node("""
const d=new Deliveries();
const machines=[{id:'m-local',slug:'local',name:'Local'},{id:'m-b',slug:'host-b',name:'host-b'}];
const agents=[
 {name:'LocalAgent',isLocal:true,qualified_name:'LocalAgent@local'},
 {name:'RemoteAlpha',isLocal:false,machine_id:'m-b',qualified_name:'RemoteAlpha@host-b'},
 {name:'RemoteBeta',isLocal:false,machine_id:'m-b',qualified_name:'RemoteBeta@host-b'}];
const snap=messages=>({configured:true,machines,agents,messages});
const message=(id,subject='hello',at=100)=>({id,delivery_state:'delivered',shareable:true,subject,created_ts:at,
 sender_party:{name:'RemoteAlpha',machine_id:'m-b',isLocal:false},
 recipients:[{name:'RemoteBeta',machine_id:'m-b',isLocal:false}]});
const first=d.observePeers(snap([message('p1')]),true,[]);
const next=d.observePeers(snap([message('p1'),message('p2','two',101)]),true,[]);
const repeat=d.observePeers(snap([message('p1'),message('p2','two',101)]),true,[]);
const duplicate=d.observePeers(snap([message('p1'),message('p2','two',101),message('p3','local echo',102)]),true,
 [{source:'RemoteAlpha@host-b',target:'RemoteBeta@host-b',event_at:102}]);
const hidden=d.observePeers(snap([message('p4')]),false,[]);
console.log(JSON.stringify([first,next,repeat,duplicate,hidden]));
""") == [[], [dict(key='peer:p2',source='RemoteAlpha@host-b',target='RemoteBeta@host-b',kind='to',
                 event_at=101,count=1,subject='two',_peer=True)], [], [], []]


def test_peer_message_parties_fall_back_to_qualified_machine_names():
    assert node("""
const d=new Deliveries();
const machines=[{id:'m-local',slug:'local',name:'Local'},{id:'m-b',slug:'host-b',name:'host-b'}];
const snap=messages=>({configured:true,machines,agents:[],messages});
const message={id:'p1',delivery_state:'delivered',shareable:true,subject:'hello',created_ts:100,
 sender_party:{name:'RemoteAlpha',machine_id:'m-b',isLocal:false},
 recipients:[{name:'LocalAgent',machine_id:'m-local',isLocal:true}]};
d.observePeers(snap([message]),true,[]);
const next=d.observePeers(snap([message,{...message,id:'p2',created_ts:101}]),true,[]);
console.log(JSON.stringify(next));
""") == [dict(key='peer:p2',source='RemoteAlpha@host-b',target='LocalAgent',kind='to',
             event_at=101,count=1,subject='hello',_peer=True)]


def test_period_stale_source_and_hidden_tab_rebaseline():
    assert node("""
const d=new Deliveries();
const samples=[
 [snapshot([event('old')]),true],
 [snapshot([event('day')],102,'all'),true],
 [snapshot([event('fresh')],103,'all','other'),true],
 [snapshot([event('stale')],104,'all','other','stale'),true],
 [snapshot([event('ready')],105,'all','other'),true],
 [snapshot([event('hidden')],106,'all','other'),false],
 [snapshot([event('return')],107,'all','other'),true],
 [snapshot([event('new',107)],108,'all','other'),true],
];
console.log(JSON.stringify(samples.map(([s,active])=>keys(d.observe(s,active)))));
""") == [[], [], [], [], [], [], [], ['new']]


def prepare_effects(phone, count, reduced=False):
    if not os.environ.get('ORRERY_GRAPH_EFFECTS_BRIDGE_ROOT'):
        pytest.skip('ORRERY_GRAPH_EFFECTS_BRIDGE_ROOT must point to the cockpit bridge')
    client, js, wait, state = phone
    graph(js, wait, state, count)
    client.call('Emulation.setEmulatedMedia', features=[
        {'name': 'prefers-reduced-motion', 'value': 'reduce' if reduced else 'no-preference'},
    ])
    wait("testNetwork.comets.effects&&matchMedia('(prefers-reduced-motion:reduce)').matches===" + json.dumps(reduced))
    state['graph_subject'] = dict(subject='Check <b>literal</b> output', importance='high')
    js("""window.flights=[];window.ripples=[];
      const nextFrame=requestAnimationFrame.bind(window);
      window.requestAnimationFrame=callback=>{
        if(callback.name==='animateFlight'){flights.push(callback);return 0;}
        if(callback.name==='animateRipple'){ripples.push(callback);return 0;}
        return nextFrame(callback);
      };
      window.advance=(queue,stamp)=>queue.splice(0).forEach(callback=>callback(stamp));""")
    return client, js, wait, state


def deliver(js, *recipients):
    stamp = time.time()
    events = [dict(key=f'{i:032x}', source='Agent0', target=recipient, kind='to',
                   event_at=int(stamp), count=1) for i,recipient in enumerate(recipients,1)]
    js("""window.baseline=structuredClone(testNetwork.snapshot);
      baseline.sources.mail.observed_at="""+str(stamp)+""";
      testNetwork.update(baseline);
      window.delivery=structuredClone(baseline);
      delivery.timeline.mail="""+json.dumps(events)+""";
      delivery.sources.mail.observed_at+=1;
      delivery.graph.edges=delivery.timeline.mail.map(({source,target,kind})=>({source,target,kind,count:1}));
      testNetwork.update(delivery);""")
    return events


@pytest.mark.parametrize('reduced', [False, True], ids=['effects', 'reduced-motion'])
def test_phone_graph_animates_at_mobile_width_without_loading_body(phone, reduced):
    client, js, wait, state = prepare_effects(phone, 2, reduced)
    event, = deliver(js, 'Agent1')
    assert js("innerWidth===390")
    if not reduced:
        wait("flights.length===1&&testNetwork.raf===0")
        assert js("document.querySelector('.orrery-comet-flight.important linearGradient')!==null")
        js("advance(flights,10000);advance(flights,10850)")
        at = js("""(() => {
          const flight=document.querySelector('.orrery-comet-flight').getScreenCTM();
          return {x:flight.e,y:flight.f};
        })()""")
        direction = -1 if at['x']>195 else 1
        second = dict(x=at['x']+direction*55,y=at['y'],id=2)
        initial_zoom = js('testNetwork.view.k')
        client.call('Emulation.setTouchEmulationEnabled', enabled=True)
        client.call('Input.dispatchTouchEvent', type='touchStart', touchPoints=[dict(at,id=1), second])
        client.call('Input.dispatchTouchEvent', type='touchMove', touchPoints=[dict(at,id=1),dict(second,x=second['x']+direction*30)])
        client.call('Input.dispatchTouchEvent', type='touchEnd', touchPoints=[])
        assert js('testNetwork.view.k')>initial_zoom
        assert js("!document.querySelector('#pair-sheet').open")
        js("advance(flights,10850)")
        js("advance(flights,11700);advance(ripples,11700)")
        assert js("""(()=>{
          const ring=document.querySelector('.orrery-comet-ripple');
          const at=new DOMPoint(ring.cx.baseVal.value,ring.cy.baseVal.value).matrixTransform(ring.getScreenCTM());
          const node=testNetwork.elements.node.get('Agent1').grp.getScreenCTM();
          return Math.hypot(at.x-node.e,at.y-node.f)<1;
        })()""")
        assert js("advance(ripples,12250);document.querySelector('.orrery-comet-ripple')===null")
    else:
        wait("document.querySelector('.mail-arrival')!==null")
        assert js("!flights.length&&!ripples.length&&!document.querySelector('.orrery-comet-flight')")
        assert js("getComputedStyle(document.querySelector('.orrery-arrival-subject')).animationName") == 'none'
    assert js("""(()=>{
      const label=document.querySelector('.mail-arrival');
      return label.tagName==='DIV'&&getComputedStyle(label).pointerEvents==='none'&&
        document.documentElement.scrollWidth<=innerWidth&&!label.querySelector('b');
    })()""")
    assert js("document.querySelector('.mail-arrival').textContent") == state['graph_subject']['subject']
    assert [url for url in state['get_calls'] if url.startswith('/view/message?')] == [
        '/view/message?window=day&event=' + event['key'] + '&mode=subject']


@pytest.mark.parametrize('edge', ['right', 'bottom'])
@pytest.mark.parametrize('reduced', [False, True], ids=['effects', 'reduced-motion'])
def test_arrival_caption_stays_in_view_after_panning_to_the_edge(phone, edge, reduced):
    _, js, wait, state = prepare_effects(phone, 2, reduced)
    state['graph_subject'] = dict(subject='Verify the complete release checklist', importance='normal')
    deliver(js, 'Agent1')
    js("cancelAnimationFrame(testNetwork.raf);testNetwork.raf=0;testNetwork.userView=true")
    if not reduced:
        wait("flights.length===1")
        js("advance(flights,10000);advance(flights,11700)")
    wait("document.querySelector('.mail-arrival')!==null")
    measured=js("""(edge=>{
      const net=testNetwork,node=net.map.get('Agent1'),{w,h}=net.dimensions();
      const x=edge==='right'?w-15:w/2,y=edge==='bottom'?h-15:h/2,k=1.3;
      net.view={k,vx:node.x-x/k,vy:node.y-y/k};
      net.applyView();
      const view=net.svg.getBoundingClientRect();
      const label=document.querySelector('.mail-arrival').closest('foreignObject');
      const box=label.getBoundingClientRect();
      return {
        visible:getComputedStyle(label).visibility==='visible',width:box.width,
        inside:box.left>=view.left&&box.right<=view.right&&box.top>=view.top&&box.bottom<=view.bottom,
        above:box.bottom<view.top+y,below:box.top>view.top+y,
      };
    })("""+json.dumps(edge)+""")""")
    assert measured['visible'] and abs(measured['width']-200)<.1
    assert measured['inside'], measured
    assert measured['above' if edge=='bottom' else 'below'], measured


def test_seventh_pair_in_the_same_poll_starts_after_a_slot_frees(phone):
    _, js, wait, state = prepare_effects(phone, 8)
    deliver(js, *(f'Agent{i}' for i in range(7,0,-1)))
    wait("flights.length===6&&testNetwork.comets.queue.length===1")
    assert len([url for url in state['get_calls'] if 'mode=subject' in url])==6
    js("advance(flights,10000);advance(flights,11700)")
    wait("flights.length===1&&testNetwork.comets.queue.length===0")
    js("advance(flights,11800);advance(flights,13500)")
    assert js("testNetwork.comets.captions.has('Agent7')")
    assert len([url for url in state['get_calls'] if 'mode=subject' in url])==7


def test_reader_shell_boots_with_shared_assets_pending_and_then_missing(phone):
    import threading
    client, js, wait, state = phone
    gate=threading.Event()
    state['graph_asset_gate']=gate
    state['get_calls'].clear()
    try:
        client.call('Page.reload',ignoreCache=True)
        wait("""document.readyState!=='loading'&&Boolean(window.OrreryMobileTerminal)&&
          document.querySelectorAll('#gsvg>.node').length===1&&
          document.querySelector('script[src="/mail_graph_effects.js"]')!==null&&
          document.querySelector('link[href="/mail_graph_effects.css"]')!==null""")
        assert not state.get('graph_asset_completed')
        assert not js("Boolean(window.OrreryMailGraphEffects)")
    finally:
        gate.set()
    wait("document.querySelectorAll('#gsvg>.node').length===1")
    assert not js("Boolean(document.querySelector('.orrery-comet-flight'))")


def test_graph_assets_and_subject_are_served_through_the_existing_owner_gate():
    import http.client
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading
    from dashboard import mobile_relay as relay
    from dashboard.mobile_projection import MobileMailStore

    class Cockpit(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            asset = relay.GRAPH_EFFECTS_ASSETS.get(self.path)
            self.send_response(200 if asset else 404)
            if asset:
                self.send_header('Content-Type', asset[0])
            self.end_headers()
            self.wfile.write(self.path.encode())

    class Canonical:
        event = dict(key='a'*32, source='Alpha', target='Beta', kind='to', count=1, event_at=101)
        calls = []
        reply = dict(subject='Fixture subject', importance='urgent', body='Ignored by projection')

        def message(self, window, key, mode):
            self.calls.append((window, key, mode))
            return dict(scope='b'*32, event=self.event, **self.reply)

    cockpit = ThreadingHTTPServer(('127.0.0.1', 0), Cockpit)
    upstream = Canonical()
    mail = MobileMailStore(upstream, clock=lambda: 105)
    mail.observe(dict(window='day', sources=dict(mail=dict(status='available')),
                      timeline=dict(scope='b'*32, mail=[upstream.event])))
    server = relay.make_server(relay.Config('owner@example.test', 'https://viewer.example.ts.net:9443',
                                            cockpit_port=cockpit.server_port),
                               store=object(), mail_store=mail, test_port=0)
    workers = [threading.Thread(target=instance.serve_forever, daemon=True) for instance in (cockpit, server)]
    for worker in workers:
        worker.start()

    def get(path, owner=True):
        connection = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=3)
        try:
            headers = {'Host': 'viewer.example.ts.net:9443'}
            if owner:
                headers['Tailscale-User-Login'] = 'owner@example.test'
            connection.request('GET', path, headers=headers)
            response = connection.getresponse()
            return response.status, response.read()
        finally:
            connection.close()

    try:
        for path in relay.GRAPH_EFFECTS_ASSETS:
            assert get(path, False)[0] == 403
            assert get(path) == (200, path.encode())
            assert get(path + '?path=other')[0] == 404
        assert get('/mail_comets.js') == (200, (ROOT/'dashboard/mobile/mail_comets.js').read_bytes())
        page = get('/')[1]
        assert b'/mail_comets.js' in page
        assert b'/mail_graph_effects.js' not in page and b'/mail_graph_effects.css' not in page
        query = '/view/message?window=day&mode=subject&event='
        assert get(query+upstream.event['key'], False)[0] == 403
        assert get(query+'f'*32)[0] == 410
        assert upstream.calls == []
        status, payload = get(query+upstream.event['key'])
        assert status == 200 and json.loads(payload) == dict(subject='Fixture subject', importance='urgent')
        assert upstream.calls == [('day', upstream.event['key'], 'subject')]
        upstream.reply = dict(upstream.reply, subject='a'*161)
        assert get(query+upstream.event['key'])[0] == 503
        upstream.event = dict(upstream.event, target='Gamma')
        assert get(query+upstream.event['key'])[0] == 410
    finally:
        for instance in (server, cockpit):
            instance.shutdown()
            instance.server_close()
        for worker in workers:
            worker.join(3)
            assert not worker.is_alive()


def test_stationary_arrival_hides_role_and_restores_it_without_repaint(phone):
    _, js, _, _ = prepare_effects(phone, 2)
    assert js("""(()=>{
      const n=testNetwork, name='Agent1', node=n.map.get(name);
      node.roleLabel='担当者の役割';
      n.drawElements();
      const {grp,role,lbl}=n.elements.node.get(name);
      const layers=[grp,role,lbl];
      const synced=active=>layers.every(el=>el.classList.contains('has-mail-arrival')===active)
        && [...role.children].every(el=>getComputedStyle(el).visibility===(active?'hidden':'visible'));
      n.comets.arrivals.show(name,'Check delivery',1);
      const caption=n.comets.captions.get(name).shape;
      const start=synced(true)&&getComputedStyle(caption).visibility==='visible';
      const vx=n.view.vx;
      n.view.vx=node.x+1;n.comets.placeCaptions();
      const outside=synced(false)&&caption.getAttribute('visibility')==='hidden';
      n.view.vx=vx;n.comets.placeCaptions();
      const back=synced(true);
      OrreryNetworkCore.paint(n.map,n.elements,n.params.NSIZE);
      const during=synced(true);
      n.comets.arrivals.clear();
      return [start,outside,back,during,synced(false)&&!caption.isConnected];
    })()""")==[True]*5
