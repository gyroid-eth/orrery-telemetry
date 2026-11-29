"""The phone replays new deliveries and presents the cockpit's graph effects."""
import json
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


@pytest.mark.parametrize('reduced', [False, True], ids=['effects', 'reduced-motion'])
def test_phone_graph_animates_at_mobile_width_without_loading_body(phone, reduced):
    import os
    import time
    if not os.environ.get('ORRERY_GRAPH_EFFECTS_BRIDGE_ROOT'):
        pytest.skip('ORRERY_GRAPH_EFFECTS_BRIDGE_ROOT must point to the cockpit bridge')
    client, js, wait, state = phone
    graph(js, wait, state, 2)
    client.call('Emulation.setEmulatedMedia', features=[
        {'name': 'prefers-reduced-motion', 'value': 'reduce' if reduced else 'no-preference'},
    ])
    wait("matchMedia('(prefers-reduced-motion:reduce)').matches===" + json.dumps(reduced))
    stamp = time.time()
    event = dict(key='a'*32, source='Agent0', target='Agent1', kind='to',
                 event_at=int(stamp), count=1)
    state['graph_subject'] = dict(subject='Check <b>literal</b> output', importance='high')
    js("""window.flights=[];window.ripples=[];
      const nextFrame=requestAnimationFrame.bind(window);
      window.requestAnimationFrame=callback=>{
        if(callback.name==='animateFlight'){flights.push(callback);return 0;}
        if(callback.name==='animateRipple'){ripples.push(callback);return 0;}
        return nextFrame(callback);
      };
      window.advance=(queue,stamp)=>queue.splice(0).forEach(callback=>callback(stamp));
      window.baseline=structuredClone(testNetwork.snapshot);
      baseline.sources.mail.observed_at="""+str(stamp)+""";
      testNetwork.update(baseline);
      window.delivery=structuredClone(baseline);
      delivery.timeline.mail=["""+json.dumps(event)+"""];
      delivery.sources.mail.observed_at+=1;
      delivery.graph.edges=[{source:'Agent0',target:'Agent1',kind:'to',count:1}];
      testNetwork.update(delivery);""")
    assert js("innerWidth===390")
    if not reduced:
        wait("flights.length===1&&testNetwork.raf===0")
        assert js("document.querySelector('.orrery-comet-flight.important linearGradient')!==null")
        js("advance(flights,10000);advance(flights,10850)")
        at = js("""(() => {
          const hit=document.querySelector('.mail-comet').getBoundingClientRect();
          return {x:hit.x+hit.width/2,y:hit.y+hit.height/2};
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
        assert js("""(()=>{
          const flight=document.querySelector('.orrery-comet-flight').getScreenCTM();
          const hit=document.querySelector('.mail-comet').getBoundingClientRect();
          return Math.hypot(flight.e-hit.x-hit.width/2,flight.f-hit.y-hit.height/2)<1;
        })()""")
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
      const box=label.getBoundingClientRect(),graph=document.querySelector('#net').getBoundingClientRect();
      return box.left>=graph.left&&box.right<=graph.right&&!label.querySelector('b');
    })()""")
    assert js("document.querySelector('.mail-arrival').textContent") == state['graph_subject']['subject']
    assert [url for url in state['get_calls'] if url.startswith('/view/message?')] == [
        '/view/message?window=day&event=' + event['key'] + '&mode=subject']
    state['mail'] = event
    point = js("""(() => {
      const box=document.querySelector('.mail-arrival').getBoundingClientRect();
      return {x:box.x+box.width/2,y:box.y+box.height/2};
    })()""")
    client.call('Emulation.setTouchEmulationEnabled', enabled=True)
    client.call('Input.dispatchTouchEvent', type='touchStart', touchPoints=[dict(point,id=1)])
    client.call('Input.dispatchTouchEvent', type='touchEnd', touchPoints=[])
    wait("document.querySelector('#pair-sheet').open")
    assert js("document.querySelector('#pair-title').textContent") == 'Agent0 ↔ Agent1'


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
        assert page.index(b'/mail_graph_effects.js') < page.index(b'/mail_comets.js')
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
