"""Opt-in mobile conversation history on ephemeral loopback fixtures.

A synthetic cockpit stands in for the fixed conversation route. No real
cockpit, transcript, Tailscale, Mail database or production port is touched.
"""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import http.client
import json
from pathlib import Path
import shutil
import subprocess
import threading
from urllib.parse import parse_qs, urlsplit

import pytest

from dashboard import mobile_history as history
from dashboard import mobile_relay as relay

ROOT = Path(__file__).resolve().parents[1]


def reader_script():
    """The Reader's two scripts, in the order the page loads them."""
    return '\n'.join((ROOT / 'dashboard/mobile' / name).read_text()
                     for name in ('conversation_steps.js', 'conversation.js'))


OWNER = {'Host': 'viewer.example.ts.net:9443', 'Tailscale-User-Login': 'owner@example.test'}


@contextmanager
def serving(server):
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown(); server.server_close(); worker.join(3)


class Store:
    def __init__(self, names=('Vega', 'Atlas')):
        self.names = set(names)
    def snapshot(self, window):
        return {'schema': 1, 'sources': {'agents': {'status': 'available'}}, 'agents': []}
    def known_name(self, nm):
        return nm in self.names


class Recorder:
    def __init__(self):
        self.calls = []
    def page(self, name, token=None, *, details=False):
        self.calls.append((name, token))
        return {'ok': True, 'agent': name, 'provider': 'claude', 'events': [], 'older': None,
                'limited': False, 'tail_only': False}


def get(port, path, headers=OWNER):
    con = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
    try:
        con.request('GET', path, headers=headers)
        response = con.getresponse()
        return response.status, response.read()
    finally:
        con.close()


def reader(enabled=True, client=None, store=None, *, terminal=False):
    config = relay.Config('owner@example.test', 'https://viewer.example.ts.net:9443',
                          phone_policy_reviewed=enabled, history_enabled=enabled, input_enabled=terminal)
    return relay.make_server(config, store=store or Store(), history_client=client, test_port=0)


# --- opt-in gate -----------------------------------------------------------

def test_visual_script_allowlist(monkeypatch):
    calls = []
    def script(self,path,*args):
        calls.append(path)
        return b'/* viewer */'
    monkeypatch.setattr(relay.Upstream,'_read',script)
    server=reader(client=Recorder(),terminal=True)
    server.mobile_can_send=lambda:True
    with serving(server) as port:
        for part in ['mesh','mesh_worker','video_region']:
            path='/conversation_'+part+'.js'
            assert get(port,'/view/visual'+path)==(200,b'/* viewer */')
            assert calls[-1]==path
        assert get(port,'/view/visual/conversation_mesh.js?q=1')[0]==404
        assert get(port,'/view/visual/conversation.js')[0]==404
        assert get(port,'/view/visual/conversation_mesh.js',{})[0]==403
        assert len(calls)==3


def test_model_only_from_authorized_card():
    client = history.HistoryClient(1)
    raw = dict(ok=True,kind='mesh',format='obj',document_path='/work/sample.obj',
               mesh_version='a'*64,data='YWJj',label='sample.obj',private='omit')
    view = client._project_file('Sample',raw)
    assert view['data']=='YWJj' and 'private' not in view
    for options in [dict(documents=False),dict(sticker_key='abc')]:
        with pytest.raises(history.HistoryUnavailable):
            client._project_file('Sample',raw,**options)
    for change in [dict(format='html'),dict(mesh_version='x'),dict(data='!'),dict(document_path='')]:
        with pytest.raises(history.HistoryUnavailable):
            client._project_file('Sample',{**raw,**change})


def test_history_needs_the_policy_acknowledgement(monkeypatch):
    # Phone access turns history on by default once the policy is reviewed
    # (tests/test_mobile_settings.py); without the review it stays off.
    assert relay.Config('owner@example.test', 'https://viewer.example.ts.net').history_enabled is False
    with pytest.raises(ValueError):
        relay.Config('owner@example.test', 'https://viewer.example.ts.net', history_enabled=True)
    monkeypatch.setattr(relay, 'make_server', lambda *a, **k: pytest.fail('option check must not listen'))
    base = ['--owner-login', 'owner@example.test', '--public-origin', 'https://viewer.example.ts.net:9443']
    with pytest.raises(SystemExit):
        relay.main(['--enable', '--enable-history', *base])
    with pytest.raises(SystemExit):
        relay.main(['--enable-history', *base])
    assert relay.main(['--check', '--enable-history', '--phone-policy-reviewed', *base]) == 0


@pytest.mark.parametrize('path', ['/view/conversation', '/view/conversation?name=Vega',
                                  '/view/conversation?name=Vega&page=' + 'a' * 32])
def test_disabled_reader_has_no_conversation_route_and_never_calls_cockpit(path):
    client = Recorder()
    server = reader(enabled=False, client=client)
    assert server.mobile_config.history_enabled is False
    with serving(server) as port:
        assert get(port, path)[0] == 404
        status, body = get(port, '/view/history')
        assert status == 200 and json.loads(body)['enabled'] is False
    assert client.calls == []


def test_default_reader_builds_no_history_client():
    server = relay.make_server(relay.Config('owner@example.test', 'https://viewer.example.ts.net:9443'),
                               store=Store(), test_port=0)
    try:
        assert server.mobile_history is None
    finally:
        server.server_close()


# --- the phone supplies a name and an issued token only ------------------------

@pytest.mark.parametrize('query,status', [
    ('name=Vega&path=/tmp/x.jsonl', 400), ('name=/tmp/x.jsonl', 400), ('name=../Vega', 400),
    ('name=Vega&before=abc:0', 400), ('name=Vega&cursor=abc:0', 400), ('name=Vega&transcript_path=/x', 400),
    ('name=Vega&name=Atlas', 400), ('name=Vega&page=abc:0', 400), ('name=Vega&page=%2Ftmp', 403),
    ('', 400), ('name=Nobody', 404),
])
def test_paths_cursors_and_unknown_names_are_refused_before_cockpit(query, status):
    client = Recorder()
    with serving(reader(client=client)) as port:
        assert get(port, '/view/conversation?' + query)[0] == status
    assert client.calls == []


def test_conversation_route_requires_owner_and_outer_host():
    client = Recorder()
    with serving(reader(client=client)) as port:
        assert get(port, '/view/conversation?name=Vega', headers={'Host': 'viewer.example.ts.net:9443'})[0] == 403
        assert get(port, '/view/conversation?name=Vega', headers={**OWNER, 'Tailscale-User-Login': 'other@example.test'})[0] == 403
        assert get(port, '/view/conversation?name=Vega', headers={**OWNER, 'Origin': 'https://other.example.ts.net:9443'})[0] == 403
        assert get(port, '/view/conversation?name=Vega')[0] == 200
    assert client.calls == [('Vega', None)]


# --- fixed cockpit route and bounded projection -------------------------------

class Cockpit(BaseHTTPRequestHandler):
    requests = []
    reply = None
    post_reply = None
    def log_message(self, *a):
        pass
    def send_json(self, status, payload):
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)
    def do_GET(self):
        type(self).requests.append((self.path, dict(self.headers)))
        status, payload = type(self).reply(parse_qs(urlsplit(self.path).query))
        self.send_json(status, payload)
    def do_POST(self):
        type(self).requests.append((self.path, dict(self.headers)))
        payload = json.loads(self.rfile.read(int(self.headers.get('Content-Length', '0'))) or b'{}')
        status, value = ((type(self).post_reply(payload) if type(self).post_reply
                          else (404, {'ok': False, 'error': 'not_found'})))
        self.send_json(status, value)


@contextmanager
def cockpit(reply):
    Cockpit.requests = []
    Cockpit.reply = staticmethod(reply)
    Cockpit.post_reply = None
    server = ThreadingHTTPServer(('127.0.0.1', 0), Cockpit)
    with serving(server) as port:
        yield port


SECRET = '/Users/someone/private/session.jsonl'


def event(i, **extra):
    return {'id': str(i), 'kind': 'text', 'role': 'assistant' if i % 2 else 'user', 'text': 'line %d' % i,
            'ts': '2026-11-04T01:00:00Z', 'cursor_before': 'f:%d' % i, 'cursor_after': 'f:%d' % (i + 1),
            'transcript_path': SECRET, **extra}


def test_client_calls_one_fixed_route_and_projects_only_displayed_fields():
    raw = [event(1, diff='--- ' + SECRET, references=[{'id': 'ref-token', 'label': 'chart.png', 'kind': 'image', 'path': SECRET}]),
           {'id': '2', 'kind': 'tool_result', 'role': 'assistant', 'text': 'tool output'},
           {'id': '3', 'kind': 'tool', 'role': 'assistant', 'text': 'Read\nsecond line'},
           {'id': '4', 'kind': 'mail', 'role': 'user', 'text': 'Subject', 'mail': [
               {'direction': 'received', 'sender': 'Lead', 'recipients': [], 'subject': 'Subject', 'importance': 'high',
                'coverage': 'complete', 'body': 'x' * (40 * 1024), 'truncated': False, 'source': 'recorded', 'path': SECRET}]},
           {'id': '5', 'kind': 'text', 'role': 'system', 'text': 'hidden'}]
    with cockpit(lambda q: (200, {'ok': True, 'agent': q['agent'][0], 'provider': 'claude', 'events': raw,
                                  'before': 'f:1', 'after': 'f:9', 'has_older': True, 'has_newer': False,
                                  'transcript_path': SECRET})) as port:
        page = history.HistoryClient(port).page('Vega')
        path, headers = Cockpit.requests[0]
    assert urlsplit(path).path == '/telemetry/conversation'
    assert parse_qs(urlsplit(path).query) == {'agent': ['Vega'], 'limit': [str(history.PAGE_EVENTS)]}
    assert headers['Host'] == '127.0.0.1:%d' % port
    assert not {'Origin', 'Tailscale-User-Login', 'Cookie'} & set(headers)
    dumped = json.dumps(page)
    assert SECRET not in dumped and 'ref-token' not in dumped and 'cursor' not in dumped and 'f:1' not in dumped
    assert [e['id'] for e in page['events']] == ['1', '3', '4']
    assert set(page['events'][0]) == {'id', 'kind', 'role', 'text', 'ts', 'truncated', 'files'}
    assert page['events'][0]['files'] == [{'label': 'chart.png', 'kind': 'image'}]
    assert page['events'][1]['text'] == 'Readsecond line'
    mail = page['events'][2]['mail'][0]
    assert 'path' not in mail and 'source' not in mail
    assert len(mail['body'].encode()) == history.MAX_MAIL_BODY and mail['truncated'] is True
    assert isinstance(page['older'], str) and history.TOKEN.fullmatch(page['older'])


def test_mobile_reader_preserves_assistant_update_variant():
    raw = [event(1, text='確認を進めています。', variant='update', signature='PRIVATE_SIGNATURE'),
           event(2, variant='update'),
           event(3, variant='other'),
           event(4, role='assistant', kind='thinking', text='private reasoning')]
    events, *_ = history.project_page({'ok': True, 'provider': 'claude', 'events': raw})

    assert [(e['id'], e.get('variant')) for e in events] == [('1', 'update'), ('2', None), ('3', None)]
    assert (events[0]['kind'], events[0]['role'], events[0]['text']) == ('text', 'assistant', '確認を進めています。')
    assert 'PRIVATE_SIGNATURE' not in json.dumps(events)


def test_full_reply_is_lazy_scoped_and_checked_again():
    story = '夜の森で。' * 2000
    rows = [event(i, text=story) for i in range(36)]
    with cockpit(lambda q: (200, dict(ok=True, events=rows))) as port:
        client = history.HistoryClient(port)
        page = client.page('Vega')
        assert len(page['events']) == len(history.project_page(dict(ok=True, events=rows))[0])
        ref = page['events'][-1]['reply_ref']
        assert 'reply_ref' not in page['events'][-2]
        assert client.preview('Vega', ref)['text'] == story
        with pytest.raises(LookupError):
            client.preview('Other', ref)
        rows[-1]['text'] += '続き'
        with pytest.raises(LookupError):
            client.preview('Vega', ref)


def test_page_bounds_event_count_text_and_serialized_bytes():
    with cockpit(lambda q: (200, {'ok': True, 'events': [event(i) for i in range(300)], 'has_older': False})) as port:
        page = history.HistoryClient(port).page('Vega')
    assert len(page['events']) == history.PAGE_EVENTS and page['events'][-1]['id'] == '299' and page['limited'] is True
    # JSON escapes each é to six bytes, keeping this fixture under the upstream cap.
    raw = [event(i, text='é' * (30 * 1024)) for i in range(36)]
    with cockpit(lambda q: (200, {'ok': True, 'events': raw, 'has_older': False})) as port:
        page = history.HistoryClient(port).page('Vega')
    assert all(len(e['text'].encode()) <= history.MAX_TEXT and e['truncated'] for e in page['events'])
    assert len(json.dumps(page['events'], ensure_ascii=False).encode()) <= history.MAX_PAGE_BYTES
    assert page['events'][-1]['id'] == '35' and len(page['events']) < 36
    # The trimmed older events stay reachable through Show older.
    assert page['limited'] is True and page['older'] is not None and page['omitted'] is False


def test_issued_tokens_bind_the_agent_and_the_least_recent_goes_first(monkeypatch):
    monkeypatch.setattr(history, 'MAX_TOKENS', 2)
    with cockpit(lambda q: (200, {'ok': True, 'events': [event(1)], 'before': 'f:%s' % q.get('before', ['77'])[0].split(':')[-1],
                                  'has_older': True})) as port:
        client = history.HistoryClient(port)
        token = client.page('Vega')['older']
        with pytest.raises(LookupError):
            client.page('Atlas', token)
        client.page('Vega', token)
        assert parse_qs(urlsplit(Cockpit.requests[-1][0]).query)['before'] == ['f:77']
        for name in ('Atlas', 'Lyra'):
            client.page(name)
        assert len(client._tokens) == len(client._token_keys) == 2
        with pytest.raises(LookupError):
            client.page('Vega', token)


@pytest.mark.parametrize('provider', ['claude', 'codex', 'antigravity', 'dsh', 'hermes'])
def test_an_old_row_still_opens_after_an_hour_of_reading_the_latest_page(provider):
    refs = {kind: kind + '_' * (32 - len(kind)) for kind in ('preview', 'diff', 'detail')}
    result = dict(status='done', diff_ref=refs['diff'], diff_stat=dict(added=1, removed=0, new_file=False),
                  detail_ref=refs['detail'], detail_kind='command')
    call = event(1, kind='tool', text='Edit', references=[dict(id=refs['preview'], label='notes.txt', kind='file')],
                 step=dict(id='a' * 32, phase='complete', tool='Edit', **result))
    old = [call]
    if provider in ('claude', 'dsh'):  # These two record the result as a row of its own.
        call['step'] = dict(id='a' * 32, phase='call', tool='Edit')
        old.append(event(3, kind='tool_result', text='', step=dict(id='a' * 32, phase='result', **result)))
    answers = {
        'preview': dict(ok=True, kind='text', label='notes.txt', text='note', truncated=False, notice=''),
        'diff': dict(ok=True, path='notes.txt', new_file=False, truncated=False,
                     hunks=[dict(header='@@ -0,0 +1 @@', lines=[dict(op='+', text='note')])]),
        'detail': dict(ok=True, kind='command', command='true', output='', exit_code=0, truncated=False),
    }

    def answer(query):
        if 'ref' in query:
            return 200, answers[next(kind for kind, ref in refs.items() if ref == query['ref'][0])]
        page = dict(ok=True, provider=provider, has_older=True)
        return 200, (dict(page, events=old, before='f:1') if 'before' in query else
                     dict(page, events=[event(5)], before='f:9'))

    now = [0.0]
    with cockpit(answer) as port:
        client = history.HistoryClient(port, clock=lambda: now[0])
        page = client.page('Vega', client.page('Vega')['older'], details=True)
        step = page['events'][-1]['step']
        held = dict(preview=page['events'][0]['files'][0]['ref'], detail=step['detail_ref'])
        if provider not in ('antigravity', 'hermes'):  # The phone is not given diffs of these two.
            held['diff'] = step['diff_ref']
        for _ in range(12):
            now[0] += 300
            client.page('Vega')
        for kind, ref in held.items():
            assert getattr(client, kind)('Vega', ref)['ok'] is True, kind
            with pytest.raises(LookupError):
                getattr(client, kind)('Atlas', ref)
        assert client.page('Vega', page['older'])['events'], 'Show older keeps the place in the conversation'


def test_unbound_records_return_only_a_fixed_code_and_reason_code():
    with cockpit(lambda q: (400, {'ok': False, 'error': 'history_unconfirmed', 'reason': 'see ' + SECRET,
                                  'reason_code': 'binding_missing'})) as port:
        with pytest.raises(history.HistoryUnavailable) as caught:
            history.HistoryClient(port).page('Atlas')
    assert caught.value.code == 'history_unconfirmed' and caught.value.reason_code == 'binding_missing'
    with cockpit(lambda q: (400, {'ok': False, 'error': SECRET, 'reason_code': '../' + SECRET})) as port:
        with pytest.raises(history.HistoryUnavailable) as caught:
            history.HistoryClient(port).page('Atlas')
    assert caught.value.code == 'history_unavailable' and caught.value.reason_code == ''


def test_relay_end_to_end_reports_reason_without_path():
    def reply(q):
        if q['agent'] == ['Atlas']:
            return 400, {'ok': False, 'error': 'history_stale', 'reason': SECRET, 'reason_code': 'receipt_predates_session'}
        return 200, {'ok': True, 'events': [event(1)], 'has_older': False}
    with cockpit(reply) as cport:
        with serving(reader(client=history.HistoryClient(cport))) as port:
            status, body = get(port, '/view/conversation?name=Atlas')
            assert status == 200 and SECRET.encode() not in body
            assert json.loads(body) == {'ok': False, 'error': 'history_stale', 'reason_code': 'receipt_predates_session'}
            status, body = get(port, '/view/conversation?name=Vega')
            assert status == 200 and json.loads(body)['events'][0]['text'] == 'line 1'
            assert get(port, '/view/conversation?name=Vega&page=' + 'a' * 32)[0] == 410


def test_cockpit_offline_or_wrong_type_is_unavailable():
    with pytest.raises(history.HistoryUnavailable):
        history.HistoryClient(1).page('Vega')
    class Html(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass
        def do_GET(self):
            self.send_response(200); self.send_header('Content-Type', 'text/html'); self.end_headers()
            self.wfile.write(b'<script>alert(1)</script>')
    with serving(ThreadingHTTPServer(('127.0.0.1', 0), Html)) as port:
        with pytest.raises(history.HistoryUnavailable):
            history.HistoryClient(port).page('Vega')


# --- phone module: inert text, clears on close -------------------------------

HARNESS = r'''
const vm=require('node:vm'),assert=require('node:assert/strict');
class El{
 constructor(tag){this.tagName=tag.toUpperCase();this.children=[];this.parent=null;this._text='';this.className='';this.dataset={};this.hidden=false;this.attrs={};this.listeners={};this.scrollTop=0;this.style={};
  this.classList={
   add:(...xs)=>{this.className=[this.className,...xs].filter(Boolean).join(' ');},
   remove:(...xs)=>{const drop=new Set(xs);this.className=this.className.split(' ').filter(c=>c&&!drop.has(c)).join(' ');},
   contains:token=>this.className.split(' ').includes(token),
   toggle:(token,force)=>{
    const classes=new Set(this.className.split(' ').filter(Boolean));
    const add=force??!classes.has(token);
    if(add)classes.add(token);else classes.delete(token);
    this.className=[...classes].join(' ');return add;
   },
  };
 }
 get isConnected(){let n=this;while(n.parent)n=n.parent;return n===body;}
 get parentElement(){return this.parent;}
 get childElementCount(){return this.children.length;}
 get textContent(){return this._text+this.children.map(c=>c.textContent).join('');}
 set textContent(v){this._text=String(v);this.children.forEach(c=>c.parent=null);this.children=[];}
 set innerHTML(v){throw Error('innerHTML must not be used');}
 get scrollHeight(){return 1000;} get clientHeight(){return 200;}
 appendChild(x){this.append(x);return x;}
 append(...xs){for(const value of xs){const x=typeof value==='string'?doc.createTextNode(value):value;x.parent?.children.splice(x.parent.children.indexOf(x),1);x.parent=this;this.children.push(x);}}
 insertBefore(x,ref){if(x===ref)return;if(!ref)return this.append(x);x.parent?.children.splice(x.parent.children.indexOf(x),1);x.parent=this;this.children.splice(this.children.indexOf(ref),0,x);}
 get nextElementSibling(){return this.parent?.children[this.parent.children.indexOf(this)+1]||null;}
 get nextSibling(){return this.parent?.children[this.parent.children.indexOf(this)+1]||null;}
 prepend(...xs){for(const x of xs.reverse())this.insertBefore(x,this.children[0]||null);}
 before(x){if(!this.parent)return;x.parent?.children.splice(x.parent.children.indexOf(x),1);x.parent=this.parent;this.parent.children.splice(this.parent.children.indexOf(this),0,x);}
 contains(x){return this===x||this.children.some(c=>c.contains(x));}
 focus(){doc.activeElement=this;}
 getBoundingClientRect(){return {top:0,width:0};}
 remove(){if(this.parent){this.parent.children.splice(this.parent.children.indexOf(this),1);this.parent=null;}}
 replaceChildren(...xs){this.children.forEach(c=>c.parent=null);this.children=[];this._text='';this.append(...xs);}
 setAttribute(k,v){this.attrs[k]=String(v);} getAttribute(k){return this.attrs[k]??null;} removeAttribute(k){delete this.attrs[k];} addEventListener(k,f){this.listeners[k]=f;}
 matches(sel){if(sel.startsWith('.'))return this.className.split(' ').includes(sel.slice(1));const m=/^\[data-id(?:="(.*)")?\]$/.exec(sel);if(m)return m[1]===undefined?'id' in this.dataset:this.dataset.id===m[1];return this.tagName===sel.toUpperCase();}
 querySelectorAll(sel){const scoped=sel.startsWith(':scope > ');const s=scoped?sel.slice(9):sel;const out=[];const walk=n=>{for(const c of n.children){if(c.matches(s))out.push(c);if(!scoped)walk(c);}};walk(this);return out;}
 querySelector(sel){return this.querySelectorAll(sel)[0]||null;}
 all(){return [this,...this.children.flatMap(c=>c.all())];}
}
const body=new El('body');const timers=new Map();let seq=0;const fetches=[];let docListeners={};
const doc={hidden:false,createTextNode:t=>{const n=new El('#text');n.textContent=t;return n;},createElement:t=>new El(t),createElementNS:(_ns,t)=>new El(t),addEventListener(k,f){docListeners[k]=f;}};
let reply=null;
const context={document:doc,console,TextEncoder,AbortController,URL,CSS:{escape:s=>s},Date,JSON,
 setTimeout(f,ms){timers.set(++seq,{f,ms});return seq;},clearTimeout(id){timers.delete(id);},
 addEventListener(){},
 fetch:async(url,opts)=>{fetches.push({url,opts});
  const aborted=new Promise((_,no)=>{if(context.honorAbort&&opts.signal)opts.signal.addEventListener('abort',()=>{const e=Error('aborted');e.name='AbortError';no(e);});});
  const v=await Promise.race([reply(url),aborted]);return {ok:true,status:v.status||200,text:async()=>JSON.stringify(v.body),json:async()=>v.body};}};
context.window=context;
vm.runInNewContext(MARKDOWN,context);
vm.runInNewContext(SOURCE,context);
const C=context.OrreryMobileConversation;
const settle=async()=>{for(let i=0;i<20;i++)await new Promise(r=>setImmediate(r));};
const ev=i=>({id:String(i),kind:'text',role:'user',text:'m'+i,ts:'',truncated:false});
const range=(a,b)=>Array.from({length:b-a},(_,i)=>ev(a+i));
const page=(events,older=null)=>({body:{ok:true,agent:'Vega',events,older,limited:false}});
const ids=root=>root.all().filter(e=>e.dataset.id!==undefined).map(e=>e.dataset.id);
const olderButton=root=>root.all().find(e=>e.className==='conversation-older');
const pollTimer=()=>{const e=[...timers.entries()].find(([,t])=>t.ms===5000);assert.ok(e,'poll scheduled');timers.delete(e[0]);return e[1].f;};
const tick=async()=>{await pollTimer()();await settle();};
(async()=>{BODY;console.log('ok');})().catch(e=>{console.error(e);process.exitCode=1;});
'''


def run(body):
    node = shutil.which('node')
    if not node:
        pytest.skip('node is unavailable')
    source = reader_script()
    script = HARNESS.replace('MARKDOWN', json.dumps((ROOT / 'dashboard/mobile/conversation_markdown.js').read_text())).replace('SOURCE', json.dumps(source)).replace('BODY', body)
    result = subprocess.run([node, '-'], input=script, text=True, capture_output=True, timeout=20)
    assert result.returncode == 0, result.stderr + result.stdout
    assert result.stdout.strip().endswith('ok')


def test_phone_groups_tool_runs_and_keeps_open_group_and_focus_on_poll():
    run(r'''
      const tool=(id,text,ts='2026-11-10T07:10:00Z')=>({id,kind:'tool',role:'assistant',text,ts});
      let rows=[tool('t1','Read'),tool('t2','Bash'),tool('t3','Read','2026-11-10T07:12:00Z')];
      reply=async()=>page(rows);
      const root=C.mount('Vega');body.append(root);await settle();
      const button=root.querySelector('.conversation-tool-group');assert.ok(button,'tool summary exists');
      assert.equal(button.querySelector('.conversation-tool-count').textContent,'3 tool calls');
      assert.equal(button.querySelector('.conversation-tool-names').textContent,'· Read ×2, Bash ×1');
      assert.ok(button.querySelector('.conversation-tool-times').textContent.includes('–'));
      assert.ok(button.title.includes('2026'));assert.equal(button.attrs['aria-label'],button.title);
      assert.equal(button.attrs['aria-expanded'],'false');
      assert.ok(root.querySelectorAll('.conversation-tool').every(row=>row.hidden));
      button.focus();button.onclick();
      assert.equal(button.attrs['aria-expanded'],'true');
      const original=root.querySelector('[data-id="t1"]');
      rows=[...rows,tool('t4','Read')];await tick();
      assert.equal(root.querySelector('.conversation-tool-group'),button,'keep the button node');
      assert.equal(root.querySelector('[data-id="t1"]'),original,'keep the row node');
      assert.equal(doc.activeElement,button,'keep keyboard focus');
      assert.equal(button.attrs['aria-expanded'],'true');
      assert.ok(root.querySelectorAll('.conversation-tool').every(row=>!row.hidden));
      assert.equal(button.querySelector('.conversation-tool-count').textContent,'4 tool calls');
      rows=[...rows,ev('break'),tool('t5','Edit')];await tick();
      const groups=root.querySelectorAll('.conversation-tool-group');assert.equal(groups.length,2);
      assert.equal(groups[1].querySelector('.conversation-tool-count').textContent,'1 tool call');
      assert.equal(groups[1].attrs['aria-expanded'],'false');
      C.unmount();assert.equal(root.children.length,0);
    ''')


def test_phone_keeps_mail_tool_rows_outside_groups_and_resolves_missing_recipient():
    run(r'''
      const mail=direction=>({direction,sender:'Lead',recipients:[],subject:'Recorded subject',importance:'normal',coverage:'complete',body:'Mail body'});
      reply=async()=>page([
        {id:'tool',kind:'tool',role:'assistant',text:'Read',ts:''},
        {id:'mail-tool',kind:'tool',role:'assistant',text:'send_message',ts:'',mail:[mail('received')]},
        {id:'received',kind:'mail',role:'assistant',text:'',ts:'',mail:[mail('received')]},
        {id:'sent',kind:'mail',role:'assistant',text:'',ts:'',mail:[mail('sent')]}]);
      const root=C.mount('Vega');body.append(root);await settle();
      const direct=root.querySelector('[data-id="received"]');
      assert.ok(direct.textContent.includes('Vega'),'received Mail uses the conversation owner');
      assert.ok(!direct.textContent.includes('unknown'));
      assert.equal(root.querySelectorAll('.conversation-tool-group').length,1);
      const received=root.querySelector('[data-id="mail-tool"]');assert.equal(received.hidden,false);
      assert.ok(received.textContent.includes('Vega'),'received Mail uses the conversation owner');
      assert.ok(!received.textContent.includes('unknown'));
      assert.ok(root.querySelector('[data-id="sent"]').textContent.includes('recorded recipient unavailable'));
      C.unmount();
    ''')


def test_phone_tool_group_survives_older_page_trim_and_reset():
    run(r'''
      const tool=i=>({id:'t'+i,kind:'tool',role:'assistant',text:'Read',ts:''});
      const token='a'.repeat(32);let rows=[tool(2),tool(3)];
      reply=async url=>url.includes('page=')?page([tool(1)]):page(rows,token);
      const root=C.mount('Vega');body.append(root);await settle();
      const button=root.querySelector('.conversation-tool-group');button.focus();button.onclick();
      const original=root.querySelector('[data-id="t2"]');
      await olderButton(root).onclick();await settle();
      assert.equal(root.querySelector('.conversation-tool-group'),button);
      assert.equal(button.attrs['aria-expanded'],'true');assert.equal(doc.activeElement,button);
      assert.equal(root.querySelector('[data-id="t2"]'),original);
      assert.equal(button.querySelector('.conversation-tool-count').textContent,'3 tool calls');
      reply=async()=>page(rows);
      for(let start=4;start<204;start+=40){rows=Array.from({length:40},(_,i)=>tool(start+i));await tick();}
      assert.equal(ids(root).length,200);assert.ok(!root.querySelector('[data-id="t1"]'));
      assert.equal(root.querySelector('.conversation-tool-group'),button);
      assert.equal(button.querySelector('.conversation-tool-count').textContent,'200 tool calls');
      assert.equal(button.attrs['aria-expanded'],'true');assert.equal(doc.activeElement,button);
      reply=async()=>({body:{ok:false,error:'history_changed'}});await tick();
      assert.equal(root.querySelectorAll('.conversation-tool-group').length,0);
      assert.equal(ids(root).length,0);C.unmount();
    ''')


def test_phone_tool_group_range_uses_earliest_and_latest_when_middle_arrives_late():
    run(r'''
      const tool=(id,minute)=>({id,kind:'tool',role:'assistant',text:'Read',ts:'2026-11-09T22:'+minute+':00Z'});
      const first=tool('t1','10'),middle=tool('t2','11'),last=tool('t3','12');let rows=[first,last];
      reply=async()=>page(rows);
      const root=C.mount('Vega');body.append(root);await settle();
      const button=root.querySelector('.conversation-tool-group');button.focus();button.onclick();
      rows=[first,middle,last];await tick();
      const time=ts=>new Date(ts).toLocaleTimeString('en-GB',{hour:'2-digit',minute:'2-digit'});
      assert.equal(button.querySelector('.conversation-tool-times').textContent,time(first.ts)+'–'+time(last.ts));
      assert.ok(button.title.includes(new Date(first.ts).toLocaleString()));
      assert.ok(button.title.includes(new Date(last.ts).toLocaleString()));
      assert.equal(button.attrs['aria-label'],button.title);
      assert.equal(button.attrs['aria-expanded'],'true');assert.equal(doc.activeElement,button);
      assert.deepEqual(ids(root),['t1','t3','t2'],'late arrival ordering remains unchanged');C.unmount();
    ''')


def test_conversation_source_has_no_html_sinks():
    import re
    source = re.sub(r'/\*.*?\*/', '', reader_script(), flags=re.S)
    # Native document media loads only through the fixed, same-origin route.
    # The relay-issued 32-hex reference and encoded agent name select the
    # already admitted document attachment. PDF adds only a numeric fragment.
    media = source.split('function nativeDocumentMedia(value,label,page,{prefix=source().prefix,targetName=source().key,signal,host,firstFrame=false}={}){', 1)[1].split('\nfunction ', 1)[0]
    assert "REF=/^[a-f0-9]{32}$/" in source
    assert "if(!REF.test(value.media_ref??''))return null;" in media
    assert "const url=prefix+'/view/conversation/document-media?name='+encodeURIComponent(targetName)+'&ref='+value.media_ref;" in media
    assert "if(value.kind==='video'&&/^video\\/(?:mp4|quicktime|webm)$/.test(value.mime))" in media
    assert "if(value.kind!=='pdf'||value.mime!=='application/pdf')return null;" in media
    assert "const safePage=/^[1-9]\\d{0,8}$/.test(page??'')?page:undefined;" in media
    assert "if(useInAppPdf()){" in media
    assert "open.type='button';" in media
    assert "openPdfViewer({url,label,page:safePage,host,signal});" in media
    assert "const destination=url+(safePage?'#page='+safePage:'');" in media
    assert "expand.target='_blank';expand.rel='noopener noreferrer';" in media
    for use in ("video.src=url+(firstFrame?'#t=0.001':'');", 'frame.src=destination;', 'expand.href=destination;'):
        assert use in media and source.count(use) == 1
        source = source.replace(use, '', 1)
    # The PDF viewer module and stylesheet are loaded lazily from fixed same-origin paths.
    assert "link.href='/pdf_viewer.css';" in source and source.count("link.href='/pdf_viewer.css';") == 1
    source = source.replace("link.href='/pdf_viewer.css';", '', 1)
    assert "import('/pdf_viewer.js')" in source and source.count("import('/pdf_viewer.js')") == 1
    # Document comments load lazily from fixed same-origin paths too.
    assert "link.href='/conversation_doc_comments.css';" in source and source.count("link.href='/conversation_doc_comments.css';") == 1
    source = source.replace("link.href='/conversation_doc_comments.css';", '', 1)
    assert "s.src='/conversation_doc_comments.js';" in source and source.count("s.src='/conversation_doc_comments.js';") == 1
    source = source.replace("s.src='/conversation_doc_comments.js';", '', 1)
    # Every caller of nativeDocumentMedia uses only the fixed/encoded prefix
    # and lets nativeDocumentMedia encode targetName itself.
    media_files = sorted(
        path.name for path in (ROOT / 'dashboard/mobile').glob('*.js')
        if 'nativeDocumentMedia' in path.read_text()
    )
    assert media_files == ['conversation.js', 'stickers.js'], media_files
    assert source.count('nativeDocumentMedia') == 4
    assert re.findall(r'nativeDocumentMedia\([^\n;]*\)', source) == [
        'nativeDocumentMedia(value,label,page,{prefix=source().prefix,targetName=source().key,signal,host,firstFrame=false}={})',
        'nativeDocumentMedia(value,embed.alt,embed.page,{signal})',
        "nativeDocumentMedia(v,label,heading?.startsWith('page=')?heading.slice(5):undefined,{firstFrame:true})",
    ]
    stickers = re.sub(r'/\*.*?\*/', '', (ROOT / 'dashboard/mobile/stickers.js').read_text(), flags=re.S)
    assert stickers.count('nativeDocumentMedia') == 1
    assert re.findall(r'nativeDocumentMedia\??\.\([^\n;]*\)', stickers) == [
        'nativeDocumentMedia?.(value,label,undefined,{prefix:r.source.prefix,targetName:r.name,signal,host:document.body})',
    ]
    pdf_viewer = re.sub(r'/\*.*?\*/', '', (ROOT / 'dashboard/mobile/pdf_viewer.js').read_text(), flags=re.S)
    assert "import('/vendor/pdfjs/pdf.min.mjs')" in pdf_viewer
    assert "mod.GlobalWorkerOptions.workerSrc = '/vendor/pdfjs/pdf.worker.min.mjs';" in pdf_viewer
    assert "enableXfa: false" in pdf_viewer
    assert "useWasm: false" in pdf_viewer
    assert "disableWorkerRendering: true" in pdf_viewer
    assert "parsed.protocol === 'http:' || parsed.protocol === 'https:'" in pdf_viewer
    assert "return parsed.href;" in pdf_viewer and "a.href = href;" in pdf_viewer and pdf_viewer.count('.href') == 2
    pdf_viewer_clean = pdf_viewer.replace('return parsed.href;', '', 1).replace('a.href = href;', '', 1)
    for sink in ('innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write', '.href', '.src',
                 'srcset', 'blob:', 'createObjectURL', 'iframe', 'localStorage', 'sessionStorage',
                 'indexedDB', 'eval(', 'Function('):
        assert sink not in pdf_viewer_clean, f'pdf_viewer.js: {sink}'
    assert re.findall(r'\bprefix:[^,};\n]*', stickers) == [
        "prefix:name?'/view/peer-relay/'+encodeURIComponent(name):''",
        'prefix:r.source.prefix',
    ]
    assert '.prefix=' not in stickers
    mobile = (ROOT / 'dashboard/mobile/mobile.js').read_text()
    assert re.findall(r'\brelayPrefix(?::|=(?!=))[^,};\n]*', mobile) == [
        "relayPrefix:'/view/peer-relay/'+encodeURIComponent(machineSlug)",
        "relayPrefix:''",
        "relayPrefix:remote?remote.relayPrefix:''",
        "relayPrefix=''",
        "relayPrefix=''",
        "relayPrefix=resolved?.isRemote?resolved.relayPrefix:''",
    ]
    assert re.findall(r'\brelayPrefix=[^,;\n]*', source) == [
        "relayPrefix=''",
        "relayPrefix=(typeof options?.relayPrefix==='string'&&options.relayPrefix)?options.relayPrefix:(useRemote?target.relayPrefix:'')",
        "relayPrefix=''",
    ]
    # Closing a document clears existing media elements by selecting them.
    source = source.replace("host.querySelectorAll('iframe,video')", '', 1)
    # Preview and thumbnails share the checked PNG source and cleanup. The
    # pending bubble also shows the image the person just picked, from an
    # object URL of that local File only.
    assert source.count('.src=') == 3 and "img.src=pngSource(v);" in source and "img.src='';" in source
    assert source.count("'data:image/png;base64,'+v.data") == 1
    assert source.count('const url=URL.createObjectURL(attachment.file)') == 1
    assert "img.src=url;" in source
    source = source.replace('img.src=pngSource(v);', '').replace("img.src='';", '')
    source = source.replace('const url=URL.createObjectURL(attachment.file)', '').replace('img.src=url;', '')
    # HTML joins the ordinary preview flow. Only the trusted empty host is framed.
    chip = source.split('function chip(x){', 1)[1].split('\nfunction ', 1)[0]
    assert "openPreview(x)" in chip and 'href' not in chip
    viewer = (ROOT / 'dashboard/mobile/html_view.js').read_text()
    assert "host.src='/view/conversation/html-host'" in viewer and viewer.count('.src=') == 1
    assert "import '/view/conversation/html.js'" in viewer and 'OrreryHtml.frame(' in viewer
    assert not any(sink in viewer for sink in ('srcdoc', 'innerHTML', 'document.write', 'allow-same-origin'))
    legacy = "link.href='/view/conversation/html?'+new URLSearchParams({name:source().key,ref:x.ref});"
    assert source.count(legacy) == 1 and "link.target='_blank';link.rel='noopener noreferrer'" in source
    source = source.replace(legacy, '')
    # Save's hidden download anchor uses an object URL for the shown bytes.
    assert source.count('.href') == 1 and source.count('createObjectURL') == 1
    assert 'a.href=saveUrl;' in source and 'saveUrl=URL.createObjectURL(blob());' in source
    source = source.replace('a.href=saveUrl;', '').replace('saveUrl=URL.createObjectURL(blob());', '')
    for sink in ('innerHTML', 'outerHTML', 'insertAdjacentHTML', 'document.write', '.href', '.src',
                 'srcset', 'blob:', 'createObjectURL', 'setAttribute(\'src', 'iframe',
                 'localStorage', 'sessionStorage', 'indexedDB', 'eval(', 'Function('):
        assert sink not in source, sink


def test_recorded_html_stays_text_and_tables_are_built_as_dom():
    run(r'''
      const evil='<img src=x onerror=alert(1)><script>alert(2)</script>';
      reply=async()=>({body:{ok:true,agent:'Vega',events:[
        {id:'1',kind:'text',role:'user',text:evil,ts:'2026-11-04T01:00:00Z',truncated:false},
        {id:'2',kind:'text',role:'assistant',text:'Results:\n| a | b |\n|---|---|\n| <b>1</b> | 2 |\n```\n<i>code</i>\n```',ts:'',truncated:false,files:[{label:'<svg onload=x>.png',kind:'image'}]},
        {id:'3',kind:'mail',role:'user',text:'s',ts:'',truncated:false,mail:[{direction:'received',sender:'Lead',recipients:[],subject:'<a href=x>s</a>',importance:'normal',coverage:'complete',body:evil,truncated:false}]}],
        older:null,limited:false}});
      const root=C.mount('Vega');body.append(root);await settle();
      const tags=new Set(root.all().map(e=>e.tagName));
      for(const bad of ['IMG','SCRIPT','A','IFRAME','B','I'])assert.ok(!tags.has(bad),bad);
      // Only the fixed table Copy and reply speaker icons. Recorded SVG stays literal.
      const icons=root.all().filter(e=>e.tagName==='SVG');assert.equal(icons.length,2);
      const [copy,speaker]=icons;assert.equal(copy.parent.tagName,'BUTTON');
      assert.equal(speaker.parent.className,'read-reply');
      assert.deepEqual(speaker.attrs,{viewBox:'0 0 24 24',class:'mobile-icon','aria-hidden':'true'});
      assert.equal(copy.parent.className,'cockpit-control conversation-table-copy');
      assert.deepEqual(copy.attrs,{viewBox:'0 0 16 16',width:'16',height:'16',fill:'none',stroke:'currentColor',
        'stroke-width':'1.4','stroke-linecap':'round','stroke-linejoin':'round','aria-hidden':'true'});
      assert.deepEqual(copy.children.map(e=>[e.tagName,e.attrs,e.children.length]),[
        ['PATH',{d:'M6 6h7v7H6z M10 6V3H3v7h3'},0],
      ]);
      assert.ok(root.textContent.includes(evil));
      assert.ok(root.textContent.includes('<svg onload=x>.png'));
      const table=root.all().find(e=>e.tagName==='TABLE');assert.ok(table);
      assert.deepEqual(table.all().filter(e=>e.tagName==='TD').map(e=>e.textContent),['<b>1</b>','2']);
      assert.equal(root.all().find(e=>e.tagName==='PRE'&&e.className==='markdown-code').textContent,'<i>code</i>\n');
      assert.ok(fetches.every(f=>f.url.startsWith('/view/conversation?name=Vega')&&!/path|cursor|before/.test(f.url)));
    ''')


def test_close_clears_dom_and_background_pauses_requests_without_unmounting():
    run(r'''
      reply=async()=>({body:{ok:true,agent:'Vega',events:[{id:'1',kind:'text',role:'assistant',text:'kept?',ts:'',truncated:false}],older:'a'.repeat(32),limited:false}});
      let root=C.mount('Vega');body.append(root);await settle();
      C.addPending('draft words');assert.ok(root.textContent.includes('draft words'));
      assert.ok([...timers.values()].some(t=>t.ms===5000));
      C.unmount();
      assert.equal(root.children.length,0);assert.equal(root.textContent,'');assert.equal(C.element(),null);
      assert.equal(timers.size,0);
      // A late response from before the close cannot restore content.
      let release;reply=()=>new Promise(r=>release=r);
      root=C.mount('Vega');body.append(root);await settle();C.unmount();
      release({body:{ok:true,agent:'Vega',events:[{id:'9',kind:'text',role:'user',text:'late',ts:'',truncated:false}],older:null,limited:false}});
      await settle();assert.ok(!root.textContent.includes('late'));assert.equal(timers.size,0);
      reply=async()=>({body:{ok:true,agent:'Vega',events:[{id:'1',kind:'text',role:'assistant',text:'again',ts:'',truncated:false}],older:null,limited:false}});
      root=C.mount('Vega');body.append(root);await settle();assert.ok(root.textContent.includes('again'));
      doc.hidden=true;docListeners.visibilitychange();
      assert.ok(root.textContent.includes('again'));assert.equal(C.element(),root);assert.equal(timers.size,0);
      doc.hidden=false;docListeners.visibilitychange();await settle();
      assert.ok(root.textContent.includes('again'));assert.ok([...timers.values()].some(t=>t.ms===5000));
      C.unmount();assert.equal(root.textContent,'');assert.equal(timers.size,0);
    ''')


def test_unbound_reason_is_shown_without_any_record():
    run(r'''
      reply=async()=>({body:{ok:false,error:'history_unconfirmed',reason_code:'binding_missing'}});
      const root=C.mount('Atlas');body.append(root);await settle();
      assert.ok(root.textContent.includes('not verified'));assert.ok(root.textContent.includes('(binding_missing)'));
      assert.equal(root.all().filter(e=>e.dataset.id!==undefined).length,0);
    ''')


@pytest.mark.parametrize('case', [
    'joined', 'early', 'three', 'two-images', 'duplicate-first', 'duplicate-last', 'ambiguous',
    'other-pane', 'other-path', 'gap', 'truncated', 'seen', 'old', 'refused', 'remote',
    'claude', 'codex', 'dsh', 'hermes',
])
def test_joined_image_receipts(case):
    run('const scenario='+json.dumps(case)+';'+r'''
      context.File=class {};
      const provider=['claude','codex','dsh','hermes'].includes(scenario)?scenario:'antigravity';
      const first='Count these tiles.', last='Look closer.';
      const markers=['a','b'].slice(0,scenario==='two-images'?2:1)
        .map(c=>"[image: '/work/.orrery-input-images/"+c.repeat(32)+".png']");
      const second='Which\none? '+markers.join(' '), now=Date.now();
      const tail=['three','duplicate-last'].includes(scenario);
      const record={...ev(2),text:[first, second, ...(tail?[last]:[])].join('\n'),
        ts:new Date(now-(scenario==='old'?60000:0)).toISOString(),truncated:scenario==='truncated'};
      if(scenario==='other-path')record.text=record.text.replace('aaaa','cccc');
      let events=scenario==='seen'?[record]:[];
      reply=async()=>({body:{...page(events).body,provider}});
      const root=C.mount('Vega',scenario==='remote'?{relayPrefix:'/view/peer-relay/other'}:{});
      body.append(root);await settle();
      const rows=()=>root.querySelectorAll('.conversation-pending').length;
      let at=now-5000;
      const submit=text=>C.beginPending(text,null,{choice:'pane'},true,at++);
      if(scenario==='duplicate-first')submit(first);
      submit(first);
      if(scenario==='gap')C.finishPending(C.beginPending('Cancelled',null,{choice:'pane'},false,at++),false);
      at=now-1000;
      const early=['early','refused'].includes(scenario);
      const image=C.beginPending(second,null,{choice:scenario==='other-pane'?'other':'pane',
        attachments:markers.map(marker=>({kind:'image',label:'Tile',marker}))},!early,at++);
      if(tail)submit(last);
      if(scenario==='duplicate-last')submit(last);
      if(scenario==='ambiguous'){
        submit(first+'\nWhich');
        C.beginPending('one? '+markers[0],null,{choice:'pane',
          attachments:[{kind:'image',label:'Tile',marker:markers[0]}]},true,at++);
      }
      const count=rows();
      events=[record,{...ev(3),role:'assistant',text:'Reply'}];
      await tick();
      if(early){assert.equal(rows(),2);C.finishPending(image,scenario==='early');}
      await tick();
      assert.equal(rows(),['joined','early','three','two-images'].includes(scenario)?0:scenario==='refused'?1:count);
      C.unmount();
    ''')


def test_pending_row_is_local_and_settles_when_the_record_has_it():
    run(r'''
      let events=[];
      reply=async()=>({body:{ok:true,agent:'Vega',events,older:null,limited:false}});
      const root=C.mount('Vega');body.append(root);await settle();
      C.addPending('update the changelog');
      assert.equal(root.all().filter(e=>e.className.includes('conversation-pending')).length,1);
      assert.ok(fetches.every(f=>!f.opts.method||f.opts.method==='GET'));
      events=[{id:'7',kind:'text',role:'user',text:'update the changelog',ts:'',truncated:false}];
      const poll=[...timers.entries()].find(([,t])=>t.ms===5000);timers.delete(poll[0]);await poll[1].f();await settle();
      assert.equal(root.all().filter(e=>e.className.includes('conversation-pending')).length,0);
      C.unmount();
    ''')


# --- sheet integration: tabs reuse the existing Terminal review/send path ------

def run_sheet(body, terminal=True):
    import importlib.util
    node = shutil.which('node')
    if not node:
        pytest.skip('node is unavailable')
    spec = importlib.util.spec_from_file_location('scroll_harness', ROOT / 'tests/test_mobile_terminal_scroll.py')
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    script = module.HARNESS
    source = (ROOT / 'dashboard/mobile/mobile.js').read_text()
    source = '/* Common, opt-in pane terminal.' + source.split('/* Common, opt-in pane terminal.', 1)[1]
    for old, new in [
        ("enabled:true,ack", "enabled:TERMINAL,ack"),
        ("vm.runInNewContext(SOURCE,context);", """let convRoot=null;const mounted=[],pend=[];let unmounts=0;
context.queueMicrotask=queueMicrotask;
doc.body.matches=selector=>selector.split(',').some(s=>
 s.startsWith('.')?doc.body.classList.contains(s.slice(1)):doc.body.hasAttribute(s.slice(1,-1)));
context.OrreryMobileConversation={enabled:async()=>true,mount(n){convRoot=new Element('div','conversation');convRoot.id='conversation';mounted.push(n);return convRoot;},
 element(){return convRoot;},unmount(){if(convRoot)unmounts++;convRoot=null;},
 beginPending(text,origin){const item={text,origin:{...origin},beforeCommit:!calls.some(c=>c.op==='commit')};pend.push(item);return item;},
 finishPending(item,accepted){item.accepted=accepted;},restore(){}};
vm.runInNewContext(SOURCE,context);"""),
        ("(async()=>{await settle();await open();BODY;context.OrreryMobileTerminal.close();console.log('ok');})()",
         "(async()=>{await settle();BODY;console.log('ok');})()"),
        ("setAttribute(key,value){this.attrs[key]=String(value);}",
         "setAttribute(key,value){this.attrs[key]=String(value);this[key]=value;}"),
        ("setProperty(key,value){this[key]=value;}",
         "setProperty(key,value){this[key]=value;},getPropertyValue(key){return this[key]||'';}"),
        ("document:doc,console", "history:{state:null,pushState(v){this.state=v;},back(){}},document:doc,console"),
        ("TERMINAL", "true" if terminal else "false"),
        ("BODY", body),
        ("SOURCE", json.dumps(source)),
    ]:
        assert script.count(old) == 1, old
        script = script.replace(old, new)
    result = subprocess.run([node, '-'], input=script, text=True, capture_output=True, timeout=20)
    assert result.returncode == 0, result.stderr + result.stdout
    assert result.stdout.strip() == 'ok'


def test_sheet_opens_on_conversation_and_sends_only_through_the_reviewed_terminal_path():
    run_sheet(r'''
      await context.OrreryMobileTerminal.open('ScrollFixture');await settle();
      assert.deepEqual(mounted,['ScrollFixture']);assert.ok(q('#conversation'));
      assert.equal(q('#terminal-output'),null,'conversation tab hides the terminal tail');
      assert.equal(q('#terminal-text').disabled,true,'no input before a pane is chosen');
      q('.reader-bar').children.find(b=>b['aria-label']==='Terminal').onclick();await settle();
      button('Pane 1ScrollFixture').onclick();await settle();
      assert.ok(q('#terminal-output'));
      q('.reader-bar').children.find(b=>b['aria-label']==='Conversation').onclick();await settle();
      assert.ok(q('#conversation'));assert.equal(q('#terminal-output'),null);
      q('#terminal-text').onfocus();
      const field=q('#terminal-text');field.value='synthetic line';field.oninput();
      await q('#terminal-review').onclick();await settle();
      assert.ok(calls.some(c=>c.op==='prepare'),'review uses the existing prepare step');
      assert.equal(q('.terminal-exact'),null,'a reply skips the manual confirmation');
      assert.deepEqual(calls.filter(c=>c.op==='commit').length,1);
      assert.deepEqual(pend,[{text:'synthetic line',origin:{top:0,right:viewWidth,width:viewWidth},
        beforeCommit:true,accepted:true,commitMs:undefined}]);
      context.OrreryMobileTerminal.close();assert.ok(unmounts>=1);assert.equal(q('#conversation'),null);
    ''')


def test_history_without_terminal_opt_in_is_read_only():
    run_sheet(r'''
      await context.OrreryMobileTerminal.open('ScrollFixture');await settle();
      assert.ok(q('#conversation'));
      assert.equal(q('#terminal-text'),null);assert.equal(button('Send'),undefined);
      assert.equal(button('Terminal'),undefined,'no Terminal tab without its own opt-in');
      assert.ok(!calls.some(c=>c.op&&c.op!=='terminal'),'no pane operation is requested: '+JSON.stringify(calls.map(c=>c.op)));
      context.OrreryMobileTerminal.close();
    ''', terminal=False)


# --- review fixes: wire size, token lifetime, request isolation, order ------

def phone_cap():
    import re
    source = reader_script()
    a, b = re.search(r'MAX_BYTES=(\d+)\*(\d+)', source).groups()
    return int(a) * int(b)


def test_japanese_page_fits_the_phone_cap_on_the_wire():
    # 40 long Japanese reports with emoji: about 480 KiB as UTF-8, twice that as \\u escapes.
    text = ('日本語の報告です。検証は済みました🙂' * 400)[:4000]
    raw = [event(i, text=text) for i in range(40)]
    with cockpit(lambda q: (200, {'ok': True, 'events': raw, 'has_older': False})) as cport:
        with serving(reader(client=history.HistoryClient(cport))) as port:
            status, body = get(port, '/view/conversation?name=Vega')
    page = json.loads(body.decode('utf-8'))
    assert status == 200 and len(page['events']) >= 30
    assert len(body) > 384 * 1024, 'fixture must be large enough to exercise the cap'
    assert len(body) <= phone_cap()
    assert page['events'][-1]['text'].startswith('日本語の報告です')


def test_lone_surrogates_from_cockpit_do_not_break_the_page():
    with cockpit(lambda q: (200, {'ok': True, 'events': [event(1, text='ok \ud800 end')], 'has_older': False})) as cport:
        with serving(reader(client=history.HistoryClient(cport))) as port:
            status, body = get(port, '/view/conversation?name=Vega')
    assert status == 200 and json.loads(body.decode('utf-8'))['events'][0]['text'].startswith('ok ')


def test_latest_page_reuses_one_token_and_keeps_it_alive_while_polled():
    now = [0.0]
    with cockpit(lambda q: (200, {'ok': True, 'events': [event(5)], 'before': 'f:5', 'has_older': True})) as port:
        client = history.HistoryClient(port, clock=lambda: now[0])
        token = client.page('Vega')['older']
        for _ in range(3):
            now[0] += 3600
            assert client.page('Vega')['older'] == token
        assert len(client._tokens) == 1
        client.page('Vega', token)
        assert parse_qs(urlsplit(Cockpit.requests[-1][0]).query)['before'] == ['f:5']


def test_upstream_total_deadline_stops_a_trickling_cockpit(monkeypatch):
    stop = threading.Event()
    class Trickle(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass
        def do_GET(self):
            self.send_response(200); self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', '200'); self.end_headers()
            try:
                for _ in range(200):
                    if stop.wait(.05):
                        return
                    self.wfile.write(b' '); self.wfile.flush()
            except OSError:
                pass
    monkeypatch.setattr(history, 'UPSTREAM_TIMEOUT', 1)
    import time
    with serving(ThreadingHTTPServer(('127.0.0.1', 0), Trickle)) as port:
        started = time.monotonic()
        try:
            with pytest.raises(history.HistoryUnavailable):
                history.HistoryClient(port).page('Vega')
            elapsed = time.monotonic() - started
        finally:
            stop.set()
    assert elapsed < 2.5, elapsed


def test_real_snapshot_store_knows_only_published_roster_names():
    import importlib.util
    spec = importlib.util.spec_from_file_location('projection_tests', ROOT / 'tests/test_mobile_projection.py')
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    from dashboard.mobile_projection import SnapshotStore
    data = module.inputs()
    store = SnapshotStore(lambda key: data[key], clock=lambda: 100.0)
    present = data['agents']['agents'][0]['name']
    assert not store.known_name(present), 'nothing is published before a snapshot'
    store.snapshot()
    assert store.known_name(present) and not store.known_name('NotInRoster')


def test_show_older_uses_the_latest_token_and_recovers_after_expiry():
    run(r'''
      const tok=c=>c.repeat(32);let latest=tok('a');const expired=new Set();
      reply=async url=>{const m=/&page=([a-f0-9]{32})/.exec(url);
        if(!m)return page(range(10,12),latest);
        if(expired.has(m[1]))return {status:410,body:{ok:false,error:'page_expired'}};
        return page(range(8,10));};
      let root=C.mount('Vega');body.append(root);await settle();
      assert.equal(olderButton(root).hidden,false);
      latest=tok('b');await tick();expired.add(tok('a'));
      await olderButton(root).onclick();await settle();
      assert.ok(fetches.at(-1).url.endsWith('&page='+tok('b')),fetches.at(-1).url);
      assert.deepEqual(ids(root),['8','9','10','11']);
      C.unmount();
      // A token that expired anyway brings back the latest page and its button.
      latest=tok('c');root=C.mount('Vega');body.append(root);await settle();
      expired.add(tok('c'));latest=tok('d');
      await olderButton(root).onclick();await settle();
      assert.ok(root.textContent.includes('expired'));
      assert.deepEqual(ids(root),['10','11']);
      assert.equal(olderButton(root).hidden,false);
      await olderButton(root).onclick();await settle();
      assert.deepEqual(ids(root),['8','9','10','11']);
      C.unmount();
    ''')


def test_poll_and_show_older_do_not_abort_each_other():
    run(r'''
      let hold=null;
      reply=url=>{if(hold&&hold.test(url))return new Promise(r=>reply.release=r);
        return Promise.resolve(url.endsWith('e'.repeat(32))?page(range(6,8)):url.includes('&page=')?page(range(8,10),'e'.repeat(32)):page(range(10,12),'a'.repeat(32)));};
      const root=C.mount('Vega');body.append(root);await settle();
      hold=/&page=/;const loading=olderButton(root).onclick();await settle();
      const olderFetch=fetches.at(-1);hold=null;await tick();
      assert.equal(olderFetch.opts.signal.aborted,false,'poll aborted Show older');
      reply.release(page(range(8,10),'e'.repeat(32)));await loading;await settle();
      assert.deepEqual(ids(root),['8','9','10','11']);
      hold=/name=Vega$/;const polling=pollTimer()();await settle();const pollFetch=fetches.at(-1);
      hold=null;await olderButton(root).onclick();await settle();
      assert.equal(pollFetch.opts.signal.aborted,false,'Show older aborted the poll');
      reply.release(page(range(10,13),'a'.repeat(32)));await polling;await settle();
      assert.ok(!root.textContent.includes('Retrying'));
      assert.deepEqual(ids(root),['6','7','8','9','10','11','12']);
      C.unmount();
    ''')


def test_older_pages_stay_in_order_and_the_cap_leaves_no_gap():
    run(r'''
      const tok=n=>n.toString(16).padStart(32,'0');
      reply=async url=>{const m=/&page=([a-f0-9]{32})/.exec(url);
        if(!m)return page(range(latestFrom,500+extra),tok(latestFrom));
        const end=parseInt(m[1],16);return page(range(end-40,end),tok(end-40));};
      let latestFrom=470,extra=0;
      const root=C.mount('Vega');body.append(root);await settle();
      for(let i=0;i<5;i++){await olderButton(root).onclick();await settle();}
      const expect=(a,b)=>range(a,b).map(e=>e.id);
      assert.deepEqual(ids(root),expect(300,500));
      assert.equal(olderButton(root).hidden,true,'no older page past the kept limit');
      extra=1;latestFrom=471;await tick();
      assert.deepEqual(ids(root),expect(301,501));
      C.unmount();
    ''')


def test_reopening_the_same_agent_ignores_the_previous_sheets_response():
    run(r'''
      const held=[];reply=()=>new Promise(r=>held.push(r));
      let root=C.mount('Vega');body.append(root);await settle();C.unmount();
      root=C.mount('Vega');body.append(root);await settle();
      held[0](page([{...ev(1),text:'stale'}]));await settle();
      assert.ok(!root.textContent.includes('stale'));
      held[1](page([{...ev(2),text:'fresh'}]));await settle();
      assert.ok(root.textContent.includes('fresh'));
      C.unmount();
    ''')


def test_review_from_the_conversation_tab_shows_only_the_target_and_text():
    run_sheet(r'''
      await context.OrreryMobileTerminal.open('ScrollFixture');await settle();
      q('.reader-bar').children.find(b=>b['aria-label']==='Terminal').onclick();await settle();
      button('Pane 1ScrollFixture').onclick();await settle();
      const tail=q('#terminal-output').textContent;assert.ok(tail.includes('line'));
      q('.reader-bar').children.find(b=>b['aria-label']==='Conversation').onclick();await settle();
      q('#terminal-text').onfocus();
      const field=q('#terminal-text');field.value='/synthetic line';field.oninput();
      await q('#terminal-review').onclick();await settle();
      assert.equal(q('#terminal-output'),null,'review omits the terminal tail');
      assert.equal(q('.terminal-observed'),null);
      assert.equal(q('.reader-input-target').textContent,'Pane 1 ⌄');
      assert.equal(q('.reader-input-target')['aria-label'],'Change pane for ScrollFixture · Pane 1');
      assert.equal(q('.terminal-exact'),null);
      assert.ok(!button('Send once'));
      context.OrreryMobileTerminal.close();
    ''')



# --- review r2: trimmed pages never skip messages ----------------------------

def paged_cockpit(total, text, cursors=True):
    """Cursor-honouring synthetic cockpit: cursor c:N means 'before event N'."""
    def reply(q):
        end = int(q['before'][0].split(':')[1]) if 'before' in q else total
        start = max(0, end - int(q['limit'][0]))
        events = [{'id': 'e%d' % i, 'kind': 'text', 'role': 'assistant', 'text': text, 'ts': '',
                   **({'cursor_before': 'c:%d' % i} if cursors else {})} for i in range(start, end)]
        return 200, {'ok': True, 'events': events, 'before': 'c:%d' % start, 'has_older': start > 0}
    return reply


def walk(client):
    pages, token = [], None
    while True:
        page = client.page('Vega', token)
        pages.append(page)
        token = page['older']
        if token is None:
            return pages


def test_size_trimmed_pages_continue_from_the_first_kept_message():
    with cockpit(paged_cockpit(200, 'あ' * 6000)) as port:
        pages = walk(history.HistoryClient(port))
    assert len(pages[0]['events']) < history.PAGE_EVENTS, 'fixture must trim the latest page'
    shown = [e['id'] for p in reversed(pages) for e in p['events']]
    assert shown == ['e%d' % i for i in range(200)]
    assert not any(p['omitted'] for p in pages)


def test_trimmed_page_without_cursors_reports_the_omission():
    with cockpit(paged_cockpit(200, 'あ' * 6000, cursors=False)) as port:
        page = history.HistoryClient(port).page('Vega')
    assert page['omitted'] is True and page['older'] is None


def test_one_oversized_message_is_shortened_not_dropped():
    bodies = [{'direction': 'received', 'sender': 'Lead', 'recipients': [], 'subject': 's', 'importance': 'normal',
               'coverage': 'complete', 'body': '\x01' * (16 * 1024)} for _ in range(8)]
    raw = [event(1, text='\x01' * (16 * 1024), mail=bodies, cursor_before='c:1')]
    with cockpit(lambda q: (200, {'ok': True, 'events': raw, 'has_older': False})) as port:
        page = history.HistoryClient(port).page('Vega')
    assert [e['id'] for e in page['events']] == ['1'] and page['events'][0]['truncated'] is True
    assert len(history.encode(page['events'])) <= history.MAX_PAGE_BYTES and page['omitted'] is False


def test_phone_marks_where_messages_are_omitted():
    run(r"""
      reply=async url=>url.includes('&page=')?{body:{...page(range(5,7)).body,omitted:true}}:page(range(10,12),'a'.repeat(32));
      const root=C.mount('Vega');body.append(root);await settle();
      assert.ok(!root.textContent.includes('omitted'));
      await olderButton(root).onclick();await settle();
      const kids=root.all().filter(e=>e.dataset.id!==undefined||e.className==='conversation-omitted').map(e=>e.dataset.id||'gap');
      assert.deepEqual(kids,['gap','5','6','10','11']);
      assert.ok(root.textContent.includes('Some messages are omitted here'));
      C.unmount();
    """)


def test_a_replaced_poll_is_not_counted_as_a_failure():
    run(r"""
      context.honorAbort=true;let hold=false;const tok=c=>c.repeat(32);
      reply=url=>{if(url.includes('&page='))return Promise.resolve({status:410,body:{ok:false,error:'page_expired'}});
        if(hold)return new Promise(()=>{});return Promise.resolve(page(range(10,12),tok('a')));};
      const root=C.mount('Vega');body.append(root);await settle();
      hold=true;const polling=pollTimer()();await settle();hold=false;
      await olderButton(root).onclick();await polling;await settle();
      assert.ok(!root.textContent.includes('Retrying'),root.textContent);
      assert.deepEqual([...timers.values()].map(t=>t.ms),[5000]);
      C.unmount();
    """)


def test_omitted_marker_survives_later_polls():
    run(r"""
      const kids=root=>root.all().filter(e=>e.dataset.id!==undefined||e.className==='conversation-omitted').map(e=>e.dataset.id||'gap');
      let first={...page(range(10,12)).body,omitted:true};
      reply=async url=>({body:first});
      let root=C.mount('Vega');body.append(root);await settle();
      assert.deepEqual(kids(root),['gap','10','11']);
      first={...page(range(10,13)).body,omitted:true};await tick();await tick();
      assert.deepEqual(kids(root),['gap','10','11','12'],'first-page marker kept after polls');
      C.unmount();
      reply=async url=>url.includes('&page=')?{body:{...page(range(5,7)).body,omitted:true}}:page(range(10,12),'a'.repeat(32));
      root=C.mount('Vega');body.append(root);await settle();
      await olderButton(root).onclick();await settle();await tick();
      assert.deepEqual(kids(root),['gap','5','6','10','11'],'Show older marker kept after a poll');
      C.unmount();
    """)


# --- slow cockpit under load ------------------------------------------------------

def slow_cockpit(seconds):
    stop = threading.Event()
    class Slow(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass
        def do_GET(self):
            if stop.wait(seconds):
                return
            data = json.dumps({'ok': True, 'events': [event(1)], 'has_older': False}).encode()
            try:
                self.send_response(200); self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(data))); self.end_headers(); self.wfile.write(data)
            except OSError:
                pass
    return stop, ThreadingHTTPServer(('127.0.0.1', 0), Slow)


def test_a_cockpit_that_takes_six_seconds_under_load_still_answers():
    stop, server = slow_cockpit(6)
    with serving(server) as port:
        try:
            page = history.HistoryClient(port).page('Vega')
        finally:
            stop.set()
    assert [e['id'] for e in page['events']] == ['1']


def test_running_out_of_time_is_its_own_code_on_the_wire(monkeypatch):
    monkeypatch.setattr(history, 'UPSTREAM_TIMEOUT', .5)
    stop, server = slow_cockpit(3)
    with serving(server) as port:
        try:
            with pytest.raises(history.HistoryUnavailable) as caught:
                history.HistoryClient(port).page('Vega')
            assert caught.value.code == 'history_slow'
            with serving(reader(client=history.HistoryClient(port))) as relay_port:
                status, body = get(relay_port, '/view/conversation?name=Vega')
        finally:
            stop.set()
    assert status == 503 and json.loads(body) == {'ok': False, 'error': 'history_slow', 'reason_code': ''}


def test_the_phone_waits_longer_than_the_relay():
    import re
    source = reader_script()
    # Either a literal per request or one named wait shared by both requests.
    named = re.search(r'\bWAIT=(\d+)', source)
    waits = [int(x) for x in re.findall(r'c\.abort\(\);\},(\d+)\)', source)]
    if named:
        assert 'c.abort();},WAIT)' in source
        waits.append(int(named.group(1)))
    assert waits and min(waits) > history.UPSTREAM_TIMEOUT * 1000 + 2000, (waits, history.UPSTREAM_TIMEOUT)


def test_phone_says_a_slow_record_is_worth_waiting_for_and_offers_retry():
    run(r'''
      let slow=true;
      reply=async()=>slow?{status:503,body:{ok:false,error:'history_slow',reason_code:''}}:page(range(1,3));
      const root=C.mount('Vega');body.append(root);await settle();
      assert.ok(root.textContent.includes('Taking longer than usual'),root.textContent);
      assert.ok(!root.textContent.includes('unavailable'),root.textContent);
      const retry=root.all().find(e=>e.tagName==='BUTTON'&&e.textContent==='Retry');assert.ok(retry&&!retry.hidden,'retry button');
      slow=false;const before=fetches.length;await retry.onclick();await settle();
      assert.equal(fetches.length,before+1,'retry asks at once');
      assert.deepEqual(ids(root),['1','2']);assert.ok(retry.hidden,'retry hides once it works');
      // Already shown messages stay while a later poll is slow.
      slow=true;await tick();
      assert.deepEqual(ids(root),['1','2']);assert.ok(root.textContent.includes('Taking longer than usual'));
      C.unmount();
    ''')


def test_phone_treats_its_own_wait_running_out_as_slow():
    run(r'''
      context.honorAbort=true;
      reply=()=>new Promise(()=>{});
      const root=C.mount('Vega');body.append(root);await settle();
      assert.ok(root.textContent.includes('Loading the record'),'loading stays while waiting');
      const wait=[...timers.entries()].find(([,t])=>t.ms>5000);assert.ok(wait,'request deadline');
      timers.delete(wait[0]);wait[1].f();await settle();
      assert.ok(root.textContent.includes('Taking longer than usual'),root.textContent);
      assert.ok(root.all().some(e=>e.tagName==='BUTTON'&&e.textContent==='Retry'&&!e.hidden));
      C.unmount();
    ''')


def test_generated_notification_is_a_short_activity_not_a_user_message():
    raw = dict(id='notification', kind='system', role='system', text='Background task completed · check',
               system_detail='Status: completed\nOutput: /fixture/private-output.txt', ts='')
    event = history.project_event(raw)
    assert event['kind'] == 'tool' and event['role'] == 'assistant'
    assert event['text'] == 'Background task completed · check'
    assert 'system_detail' not in event and '/fixture/' not in json.dumps(event)


# --- literal body paths reuse the cockpit's existing probe and click routes ---

def test_probe_paths_and_clicked_path_preview_use_existing_cockpit_routes():
    texts = ['/tmp/reader-path/report.md and', '/tmp/reader-path/absent.md']
    def post(payload):
        if 'texts' in payload:
            assert payload == {'texts': texts}
            return 200, {'ok': True, 'paths': [
                {'shown': '/tmp/reader-path/report.md', 'path': '/tmp/reader-path/report.md'}, None]}
        assert payload == {'name': 'Vega', 'path': '/tmp/reader-path/report.md'}
        return 200, {'ok': True, 'kind': 'text', 'mime': 'text/plain', 'text': '# Report',
                     'label': 'report.md', 'truncated': False, 'document': 'c' * 32,
                     'document_path': '/tmp/reader-path/report.md'}
    with cockpit(lambda q: (200, {'ok': True, 'events': [], 'has_older': False})) as port:
        Cockpit.post_reply = staticmethod(post)
        client = history.HistoryClient(port)
        assert client.probe_paths('Vega', texts) == {
            'ok': True, 'paths': [{'shown': '/tmp/reader-path/report.md',
                                   'path': '/tmp/reader-path/report.md'}, None]}
        preview = client.path('Vega', '/tmp/reader-path/report.md')
    assert [urlsplit(path).path for path, _ in Cockpit.requests] == [
        '/telemetry/conversation/path-probe', '/telemetry/conversation/path-image']
    assert urlsplit(Cockpit.requests[-1][0]).query == 'mobile=1'
    assert history.TOKEN.fullmatch(preview['document'])
    assert preview['document_path'] == '/tmp/reader-path/report.md'
    assert 'path' not in preview


def test_old_path_endpoint_keeps_text_and_drops_desktop_grant():
    def post(payload):
        if 'name' in payload:
            return 400, {'ok': False, 'error': 'invalid_query'}
        return 200, {'ok': True, 'kind': 'text', 'mime': 'text/plain', 'text': '# Report',
                     'label': 'report.md', 'document': 'c' * 32, 'document_path': '/fixture/report.MD'}

    with cockpit(lambda q: (200, {})) as port:
        Cockpit.post_reply = staticmethod(post)
        preview = history.HistoryClient(port).path('Vega', '/fixture/report.MD')
    assert preview['text'] == '# Report' and 'document' not in preview
    assert preview['document_path'] == '/fixture/report.MD'


def test_path_and_probe_inputs_are_refused_before_cockpit(monkeypatch):
    client = history.HistoryClient(1)
    monkeypatch.setattr(client, '_get', lambda *a, **k: pytest.fail('must not reach cockpit'))
    for value in ['relative.md', '', '/tmp/' + 'x' * 2000, '/tmp/bad\npath']:
        with pytest.raises(history.HistoryUnavailable):
            client.path('Vega', value)
    for texts in [[], ['x'] * 33, ['x' * 2001], ['bad\x00'], ['ok'] * 32 + ['extra']]:
        with pytest.raises(history.HistoryUnavailable):
            client.probe_paths('Vega', texts)


def test_relay_path_route_probes_and_previews_a_known_agent():
    def post(payload):
        if 'event' in payload:
            if payload['event'] == 'old':
                return 400, {'ok': False, 'error': 'invalid_query'}
            if payload['event'] == 'raw':
                return 200, {'ok': True, 'kind': 'pdf', 'media': 'c'*32}
            return 200, {'ok': True, 'ref': 'c'*32}
        if 'texts' in payload:
            return 200, {'ok': True, 'paths': [
                {'shown': '/tmp/reader-path/report.md', 'path': '/tmp/reader-path/report.md'}
                if len(payload['texts']) == 1 else None for _ in payload['texts']]}
        return 200, {'ok': True, 'kind': 'text', 'mime': 'text/plain', 'text': '# Report',
                     'label': 'report.md', 'truncated': False, 'document': 'c' * 32,
                     'document_path': '/tmp/reader-path/report.md'}
    with cockpit(lambda q: (200, {'ok': True, 'events': [], 'has_older': False})) as cport:
        Cockpit.post_reply = staticmethod(post)
        client = history.HistoryClient(cport)
        with serving(reader(client=client)) as port:
            headers = {**OWNER, 'Content-Type': 'application/json',
                       'Origin': 'https://' + OWNER['Host']}
            def request(payload, suffix='', **changes):
                con = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
                try:
                    con.request('POST', '/view/conversation/path'+suffix, body=history.encode(payload),
                                headers={**headers, **changes})
                    response = con.getresponse()
                    return response.status, json.loads(response.read())
                finally:
                    con.close()
            status, value = request({'name': 'Vega', 'texts': ['/tmp/reader-path/report.md']})
            assert status == 200 and value['paths'][0]['path'] == '/tmp/reader-path/report.md'
            status, value = request({'name': 'Vega', 'path': '/tmp/reader-path/report.md'})
            assert status == 200 and value['kind'] == 'text' and history.TOKEN.fullmatch(value['document'])
            assert request({'name': 'Atlas', 'path': '/tmp/reader-path/report.md'})[0] == 200
            assert request({'name': 'Nobody', 'path': '/tmp/reader-path/report.md'})[0] == 404
            assert request({'name': 'Vega', 'path': 'relative.md'})[0] == 400
            assert request({'name': 'Vega', 'path': '/tmp/x', 'extra': 1})[0] == 400
            assert request({'name': 'Vega', 'texts': []})[0] == 400
            status, value = request({'name': 'Vega', 'texts': ['/' + 'x' * 1000] * 20})
            assert status == 200 and value['paths'] == [None] * 20
            link = dict(name='Vega', path='/tmp/report.pdf', event='42')
            route = '?click=1'
            assert request(link)[0] == 400
            for change in [{'Origin':'https://other.invalid'}, {'Host':'other.invalid'},
                           {'Tailscale-User-Login':'other@example.test'}]:
                assert request(link, route, **change)[0] == 403
            assert request(dict(link, name='Nobody'), route)[0] == 404
            for event in ('old', 'raw', None, '', 'x'*161):
                assert request(dict(link, event=event), route)[0] == 400
            status, value = request(link, route)
            assert status == 200 and set(value) == {'ok','ref'} and value['ref'] != 'c'*32
            assert client._resolve_ref('Vega', value['ref'], 'preview') == 'c'*32
            with pytest.raises(LookupError):
                client._resolve_ref('Atlas', value['ref'], 'preview')


def test_phone_prefers_the_conversation_machine_and_opens_local_machine_names_locally():
    run(r'''
      const known=['Beta','Beta@host-b','Beta@host-a'];
      context.OrreryMobileProfile={forName:n=>known.includes(n)?{name:n}:null,target:()=>null,
        localMachine:()=>({slug:'host-a',name:'host-a'})};
      const mail={direction:'received',sender:'Beta',recipients:['Beta@host-a'],subject:'Peer',
        importance:'normal',coverage:'complete',body:'Body'};
      reply=async()=>({body:{ok:true,agent:'RemoteBeta',older:null,limited:false,
        events:[{id:'m1',kind:'mail',role:'assistant',text:'',ts:'',mail:[mail]}]}});
      const root=C.mount('RemoteBeta',{machineSlug:'host-b'});body.append(root);await settle();
      const names=root.querySelectorAll('.conversation-mail-peer')
        .map(b=>b.querySelector('.conversation-mail-mark').dataset.peerName);
      assert.deepEqual(names,['Beta@host-b','Beta']);
      C.unmount();
    ''')


@pytest.mark.parametrize('reference, sent', [
    ({'file': '/notes/日誌/plan #1.md'}, '/notes/日誌/plan #1.md'),
    ({}, None),
    ({'file': 'plan.md'}, None),
    ({'file': '/notes/a\nb.md'}, None),
    ({'file': '/notes/' + 'x' * 4096 + '.md'}, None),
    ({'file': '/notes/key.pem'}, None),
    ({'file': ['/notes/plan.md']}, None),
    ({'file': '/notes/plan.md', 'kind': 'image'}, None),
    ({'file': '/notes/plan.md', 'id': 'not-previewable'}, None),
])
def test_only_a_previewable_note_carries_its_location(reference, sent):
    raw = event(1, references=[{'id': 'r' * 32, 'label': 'plan.md', 'kind': 'file', **reference}])
    chip = history.project_event(raw, issue=lambda ref: 'a' * 32)['files'][0]
    assert chip.get('file') == sent
    assert set(chip) <= {'label', 'kind', 'ref', 'file'}
