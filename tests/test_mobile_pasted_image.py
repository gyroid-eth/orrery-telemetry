"""Private mobile paste rooms, independent of the terminal upload route."""
from contextlib import closing
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import time

import pytest

from dashboard import mobile_history as history, mobile_relay as relay
from mobile_reader_browser import phone, hold_image_response
from test_mobile_multiple_images import select, uploads
from test_mobile_relay import Store, serving

BASE = dict(name='SampleAgent', key='a'*48, device='b'*48)
JOIN = dict(BASE, action='join', client='c'*48, target=dict(pasted=1, mail_instance_id='d'*32, mail_agent_id=5))
ROOM = 'e'*64
OK = dict(ok=True, pasted=1, room=ROOM, seq=0, items=[])


@pytest.fixture
def channel():
    calls = []
    reply = [200, OK]

    class Adapter(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            calls.append((self.path, self.headers, json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
            status, obj = reply
            data = json.dumps(obj).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                # Oversized replies are rejected before reading the body.
                assert len(data) > 1000000

    store = Store()
    row = dict(name=BASE['name'], running=True)
    store.known_name = lambda name: name == row['name']
    store.published_record = lambda _: (dict(agents=[row]),)
    config = relay.Config('owner@example.test', 'https://viewer.example.ts.net:9443',
                          input_enabled=True, history_enabled=True, phone_policy_reviewed=True)
    with serving(ThreadingHTTPServer(('127.0.0.1', 0), Adapter)) as upstream:
        server = relay.make_server(config, store=store, test_port=0, history_client=history.HistoryClient(upstream))
        with serving(server) as port:
            def post(body=JOIN, route='ink', origin=config.public_origin, size=None):
                headers = {'Host':'viewer.example.ts.net:9443','Tailscale-User-Login':config.owner_login,
                           'Content-Type':'application/json','Accept':'application/json','Cookie':'dummy',
                           'Sec-Fetch-Site':'same-origin','Origin':origin}
                with closing(HTTPConnection('127.0.0.1', port, timeout=5)) as con:
                    if size is not None:
                        headers['Content-Length'] = str(size)
                    con.request('POST', '/view/conversation/'+route, None if size else json.dumps(body).encode(), headers)
                    response = con.getresponse()
                    assert response.getheader('Cache-Control') == 'no-store'
                    return response.status, json.loads(response.read())
            yield post, calls, reply, row, server


def test_local_only(channel):
    post, calls, reply, row, server = channel
    assert post() == (200, OK)
    reply[:] = 200, dict(ok=True, id='f'*48, rev=1, reason='removed')
    assert post(dict(BASE, action='remove', room=ROOM, id='f'*48, rev=0, confirmed=False), 'pasted-image')[0] == 200
    for (url, headers, body), route in zip(calls, ('ink','pasted-image'), strict=True):
        assert url == '/telemetry/conversation/'+route+'?mobile=1'
        assert headers['Host'].startswith('127.0.0.1:')
        assert headers['Accept'] == headers['Content-Type'] == 'application/json'
        assert not any(k in headers for k in ['Origin','Cookie','Tailscale-User-Login','Sec-Fetch-Site'])
        assert body['name'] == BASE['name']
        assert not relay._parse_peer_relay_request('POST', '/view/peer-relay/other/view/conversation/'+route)
    assert post(origin='https://other.example.test')[0] == 403
    assert post(dict(JOIN, name='Example@peer'))[0] == 400
    assert post(dict(JOIN, extra=None))[0] == 400
    assert post(dict(JOIN, target=dict(JOIN['target'], mail_agent_id=True)))[0] == 400
    row['running'] = False
    assert post()[0] == 403
    row['running'] = True
    server.mobile_can_send = lambda: False
    assert post()[0] == 403
    assert len(calls) == 2


@pytest.mark.parametrize('status,body,expected', [
    (404, {}, 'unsupported'), (405, {}, 'unsupported'), (400, {'ok':False}, 'unsupported'),
    (200, {'ok':True}, 'unsupported'), (200, dict(OK, private='raw'), 'unavailable'),
    (409, dict(ok=False,error='busy',detail='private'), 'busy'),
    (410, dict(ok=False,error='removed'), 'removed'), (422, dict(ok=False,error='image_invalid'), 'image_invalid'),
    (413, dict(ok=False,error='room_limit'), 'room_limit'), (403, dict(ok=False,error='forbidden'), 'forbidden'),
    (302, {}, 'unavailable'), (400, dict(ok=False,error='raw'), 'unavailable'),
])
def test_errors(channel, status, body, expected):
    post, _, reply, *_ = channel
    reply[:] = status, body
    assert post() == (dict(unsupported=501,unavailable=503).get(expected,status), dict(ok=False,error=expected))


def test_size_boundaries(channel):
    post, calls, reply, *_ = channel
    large = dict(BASE, action='put', room=ROOM, rev=0, id='f'*48, sha256='0'*64,
                 mime='image/png', data='AAAA'*200000)
    assert post(size=550001)[0] == 403
    assert post(route='pasted-image',size=14000001)[0] == 403
    reply[:] = 413, dict(ok=False,error='image_limit')
    assert post(large,'pasted-image')[0] == 413
    assert len(calls) == 1
    reply[:] = 200, dict(ok=True,events=['x'*1000000])
    assert post(dict(BASE,action='wait',room=ROOM))[0] == 503


# Keep terminal uploads on the fixture HTTP server. Only the other device and
# the shared room are simulated. The Reader, files, preview and pen are real.
ROOM_SCRIPT = """
window.roomCalls=[];window.shared=[];window.events=[];window.seq=0;
window.enqueue=(op,m)=>{events.push(JSON.stringify(['paste',++seq,op,m]));wake?.()};
window.wake=null;
const previousFetch=window.fetch;
window.fetch=async(url,options)=>{
 if(!['/view/conversation/ink','/view/conversation/pasted-image'].includes(url))return previousFetch(url,options);
 const body=JSON.parse(options.body);
 roomCalls.push(body);
 const ok=data=>Response.json({ok:true,...data});
 switch(body.action){
 case 'join':return ok({pasted:1,seq,room:'e'.repeat(64),items:shared});
 case 'wait':
  if(!events.length)await new Promise((resolve,reject)=>{
   window.wake=resolve;
   options.signal.addEventListener('abort',()=>reject(Error('abort')),{once:true});
  });
  return ok({events:events.splice(0)});
 case 'leave':return ok({});
 case 'get':return ok({item:shared.find(a=>a.id===body.id),data:window.original});
 case 'put':{
  const {id,sha256,mime,data}=body;
  window.original=data;
  if(window.rejectPut)return Response.json({ok:false,error:'room_limit'},{status:413});
  const item={id,sha256,mime,rev:1,bytes:atob(data).length,width:240,height:120,
    expires:Math.floor(Date.now()/1000)+86400,state:'ready',notes:[]};
  if(window.delayPut)await new Promise(r=>window.finishPut=r);
  if(window.cancelled===id)return Response.json({ok:false,error:'removed'},{status:410});
  shared.push(item);
  if(window.lostPut)return Response.json({ok:false,error:'forbidden'},{status:403});
  return ok({item});
 }
 case 'push':{
  if(window.delayPush)await new Promise(r=>window.finishPush=r);
  const item=shared.find(m=>m.id===body.delta.id);
  item.rev++;item.notes=body.delta.notes;
  if(window.lostPush)await new Promise((_,reject)=>options.signal.addEventListener('abort',()=>reject(Error('abort'))));
  return ok({item});
 }
 case 'remove':
  if(window.failedRemove)return Response.json({ok:false,error:'unavailable'},{status:503});
  window.cancelled=body.id;shared=shared.filter(a=>a.id!==body.id);return ok({id:body.id,rev:body.rev+1,reason:'removed'});
 case 'claim':
  if(window.busyClaim)return Response.json({ok:false,error:'busy'},{status:409});
  return ok({taken:'f'.repeat(48)});
 }
};
void 0
"""


@pytest.fixture
def room(phone, request):
    client, js, wait, state = phone
    if hasattr(request, 'param'):
        state['targets'] = [request.param.copy()]
    js(ROOM_SCRIPT)
    state['visual_assets'] = {}
    if os.getenv('VISUAL_BRIDGE'):
        state['visual_assets']['/view/visual/conversation_ink.js'] = (
            Path(os.environ['VISUAL_BRIDGE'])/'conversation_ink.js').read_bytes()
    state['images'] = True
    js("""OrreryMobileTerminal.close();
        OrreryMobileTerminal.open('SampleAgent',{mail_instance_id:'d'.repeat(32),mail_agent_id:5})""")
    wait("document.querySelector('#terminal-image-add')?.hidden===false")
    wait("roomCalls.some(b=>b.action==='wait')")
    return phone


@pytest.mark.parametrize("remote", [False, True])
def test_attachment_updates_preserve_ime(room, remote):
    client, js, wait, _ = room
    if remote:
        select(js, 1)
        wait("shared.length===1 && !!document.querySelector('.reader-image-thumb')")
    else:
        hold_image_response(js)
    js("""window.field=document.querySelector('#terminal-text');
        window.composing=false;
        field.addEventListener('compositionstart',()=>composing=true);
        field.addEventListener('compositionend',()=>composing=false);
        field.focus();
        window.bytes=()=>parseInt(document.querySelector('.reader-input-count').textContent);
        window.sendButton=document.querySelector('#terminal-review')""")
    client.call('Input.imeSetComposition', text='変換中', selectionStart=1, selectionEnd=2)
    stable = """document.querySelector('#terminal-text')===field && document.activeElement===field &&
        composing && field.value==='変換中' && field.selectionStart===1 && field.selectionEnd===2"""
    assert js(stable), js("[field.isConnected,document.activeElement.id,composing,field.value,field.selectionStart,field.selectionEnd]")
    if remote:
        js("enqueue('drop',{id:shared[0].id,rev:2,reason:'sent'})")
        wait("!document.querySelector('.reader-image-thumb')")
        assert js("document.querySelector('#terminal-text')===field")
        assert js(stable)
    else:
        select(js, 2)
        wait("!!window.releaseImage")
        assert js("document.querySelector('#terminal-text')===field")
        assert js(stable)
        assert js("sendButton.classList.contains('upload-held') && bytes()===9")
        js("releaseImage()")
        wait("shared.length===2 && document.querySelectorAll('.reader-image-thumb').length===2")
        assert js(stable)
        assert js("!sendButton.disabled && !sendButton.classList.contains('upload-held')")
        total = js("bytes()")
        js("document.querySelector('.reader-image-remove').click()")
        wait("document.querySelectorAll('.reader-image-thumb').length===1")
        assert js(stable)
        assert 9 < js("bytes()") < total
        js("document.querySelector('.reader-image-remove').click()")
        wait("!document.querySelector('.reader-image-thumb')")
        select(js, 0, invalid=True)
        wait("document.querySelector('.terminal-message').textContent.includes('JPEG')")
        assert js(stable)
    assert js("bytes()===9 && !sendButton.disabled && !document.querySelector('.reader-images')")
    client.call('Input.insertText', text='確定')
    assert js("!composing && field.value==='確定'")


@pytest.mark.parametrize('room', [dict(choice='initial', name='SampleAgent', pane_label='Window 0 · pane 0',
                                      revision='a'*64, mail_instance_id='d'*32, mail_agent_id=5)], indirect=True)
@pytest.mark.parametrize('change', ['expired', 'relay', 'cockpit', 'notes', 'remove', 'pane', 'registration', 'agent'])
def test_paste_reconnect(room, change):
    _, js, wait, state = room
    assert paste(js)
    wait("shared.length===1 && !!document.querySelector('#terminal-review:enabled')")
    if change == 'notes':
        js("""const item=shared[0];item.rev++;
            item.notes=[{id:'1'.repeat(48),box:[100,100,500,500],comment:'First',lines:[]}];
            enqueue('set',item)""")
        wait("roomCalls.filter(b=>b.action==='wait').length>=2")
        js("document.querySelector('.reader-image-thumb').click()")
        wait("!!document.querySelector('.doc-comment-badge:not(:disabled)')")
        js("""document.querySelector('.doc-comment-badge').click();window.lostPush=true;
            const edit=document.querySelector('.doc-comment-edit');
            edit.value='Keep this note';edit.dispatchEvent(new Event('input'))""")
        wait("shared[0].notes[0].comment==='Keep this note'")
    js("""const field=document.querySelector('#terminal-text');
        field.value='Keep this draft';field.dispatchEvent(new Event('input',{bubbles:true}));
        window.hiddenTab=flag=>{
          Object.defineProperty(document,'hidden',{configurable:true,value:flag});
          document.dispatchEvent(new Event('visibilitychange'));
        };hiddenTab(true)""")
    wait("roomCalls.at(-1).action==='leave'")
    target = dict(state['targets'][0], choice='renewed')
    if change == 'expired':
        js("const clock=Date.now;Date.now=()=>clock()+31000")
    if change == 'cockpit':
        state['terminal_epoch'] = 'new-epoch'
        target['revision'] = 'a'*32+'b'*32
    if change == 'pane':
        target['revision'] = 'b'*64
    if change == 'registration':
        target['mail_agent_id'] = 6
    if change == 'agent':
        target['name'] = 'OtherAgent'
    state.update(targets=[target], prepared_target=target, reject_stale_terminal=True)
    js("hiddenTab(false)")
    wait("!!document.querySelector('#terminal-review:enabled,.reader-pane-recovery') || document.querySelector('.terminal-message')?.textContent")
    if change in ('pane','registration','agent'):
        js("document.querySelector('#terminal-review')?.click()")
        time.sleep(.2)
        assert not any(op in ('prepare','commit') for op,_ in state['calls'])
        assert not js("roomCalls.some(b=>b.action==='claim')")
        return
    wait("document.querySelector('#terminal-review:enabled') && roomCalls.filter(b=>b.action==='join').length>=2")
    if change == 'remove':
        js("document.querySelector('.reader-image-remove').click()")
        wait("!shared.length && !document.querySelector('.reader-image-thumb')")
        return
    if change == 'notes':
        js("OrreryMobileConversation.closePreview()")
    js("document.querySelector('#terminal-review').click()")
    wait("roomCalls.some(b=>b.action==='claim') || document.body.innerText.includes('Nothing sent')")
    assert js("roomCalls.filter(b=>b.action==='claim').length") == 1
    wait("!document.querySelector('.reader-image-thumb')")
    assert 'Keep this draft' in state['draft']
    if change == 'notes':
        assert state['draft'].count('Keep this note') == 1
        assert js("roomCalls.filter(b=>b.action==='push').length") == 1
    assert [p['choice'] for op,p in state['calls'] if op=='prepare'] == ['renewed']
    assert [p['inkTicket'] for op,p in state['calls'] if op=='commit'] == ['f'*48]


def test_remove_from_draft_after_shared_delete_failure(room):
    _, js, wait, state = room
    assert paste(js)
    wait("shared.length===1")
    js("""window.failedRemove=true;window.confirm=()=>true;
        document.querySelector('.reader-image-remove').click()""")
    wait("!document.querySelector('.reader-image-thumb')")
    js("enqueue('set',shared[0])")
    wait("roomCalls.filter(b=>b.action==='wait').length>=2")
    assert js("shared.length===1 && !document.querySelector('.reader-image-thumb')")
    assert not any(op=='commit' for op,_ in state['calls'])


def test_wait_visibility_delete_and_receive(room):
    _, js, wait, state = room
    select(js, 1)
    wait("shared.length===1")
    assert len(uploads(state)) == 1
    js("""window.other={...shared[0],id:'9'.repeat(48),notes:[
        {id:'8'.repeat(48),box:[500,500,3000,4000],comment:'Check this',lines:[]}]};
        shared.push(other);enqueue('set',other)""")
    wait("document.querySelectorAll('.reader-image-thumb').length===2")
    assert len(uploads(state)) == 1
    js("""window.confirms=0;window.confirm=()=>{confirms++;return false};
        document.querySelectorAll('.reader-image-remove')[1].click()""")
    assert js("confirms===1&&!roomCalls.some(b=>b.action==='remove')")
    js("window.confirm=()=>true;document.querySelectorAll('.reader-image-remove')[1].click()")
    wait("shared.length===1&&roomCalls.some(b=>b.action==='remove'&&b.confirmed&&b.rev===1)")
    js("""Object.defineProperty(document,'hidden',{configurable:true,value:true});
        document.dispatchEvent(new Event('visibilitychange'))""")
    wait("roomCalls.at(-1).action==='leave'")
    calls = js("roomCalls.length")
    time.sleep(.4)
    assert js('roomCalls.length') == calls
    js("delete document.hidden;document.dispatchEvent(new Event('visibilitychange'))")
    wait("roomCalls.at(-1).action==='wait'")
    js("document.documentElement.dataset.demo='on'")
    time.sleep(.2)
    assert js("!!document.querySelector('.reader-image-thumb')&&getComputedStyle(document.querySelector('.reader-image-thumb')).visibility==='visible'")
    assert js("roomCalls.at(-1).action==='wait'")


@pytest.mark.parametrize('busy', [False, True])
def test_send_waits_for_original_and_claims_even_without_marks(room, busy):
    _, js, wait, state = room
    js("window.delayPut=true;window.busyClaim="+json.dumps(busy))
    select(js, 1)
    wait("!!window.finishPut")
    js("document.querySelector('#terminal-review').click()")
    assert not js("roomCalls.some(b=>b.action==='claim')")
    js("finishPut()")
    wait("roomCalls.some(b=>b.action==='claim')")
    assert js("roomCalls.filter(b=>b.action==='claim').map(b=>[b.pastes,b.ids])") == [
        [[dict(id=js('shared[0].id'),rev=1)],[]]]
    if busy:
        wait("document.querySelector('.reader-image-thumb')&&!document.querySelector('#terminal-review').disabled")
        assert not any(op=='commit' for op,_ in state['calls'])
    else:
        wait("!document.querySelector('.reader-image-thumb')")
        assert [b.get('inkTicket') for op,b in state['calls'] if op=='commit'] == ['f'*48]


def test_device_only_banner_and_no_remote_traffic(phone):
    _, js, wait, _ = phone
    js("""OrreryMobileTerminal.close();void import('/pasted_image_sync.js')""")
    wait("!!window.OrreryPastedImageSync")
    js(ROOM_SCRIPT)
    assert js("""(()=>{
      let list=[],s=OrreryPastedImageSync.create({remote:()=>true,list:()=>list,identity:()=>null,refresh(){}});
      const a={file:new File(['a'],'item.png')},img=new Image();
      list.push(a);s.add(a);s.sync();s.decorate(a,img);s.stop();
      return [s.label(a.paste),img.getAttribute('aria-label'),roomCalls.length];
    })()""") == ['This device only · remote conversation',
                 'Open image for notes · This device only · remote conversation', 0]


def paste(js, count=1, text='', uri=''):
    return js("""(()=>{
      const data=new DataTransfer(),canvas=document.createElement('canvas');
      canvas.width=240;canvas.height=120;
      const bytes=Uint8Array.from(atob(canvas.toDataURL().split(',')[1]),c=>c.charCodeAt(0));
      if(URI)data.setData('text/uri-list',URI);
      if(TEXT)data.setData('text/plain',TEXT);
      for(let i=0;i<COUNT;i++)data.items.add(new File([bytes],i+'.png',{type:'image/png'}));
      const event=new ClipboardEvent('paste',{clipboardData:data,bubbles:true,cancelable:true});
      document.querySelector('#terminal-text').dispatchEvent(event);
      return event.defaultPrevented;
    })()""".replace('COUNT',str(count)).replace('URI',json.dumps(uri)).replace('TEXT',json.dumps(text)))


def test_clipboard_text_and_mixed_selection(room):
    _, js, wait, state = room
    assert not paste(js, 0, 'Plain text')
    js("""const field=document.querySelector('#terminal-text');field.value='A..B';
        field.dispatchEvent(new Event('input'));field.setSelectionRange(1,3)""")
    assert paste(js, 1, '説明')
    wait("shared.length===1")
    assert js("document.querySelector('#terminal-text').value") == 'A説明B'
    js("document.querySelector('#terminal-review').click()")
    wait("!document.querySelector('.reader-image-thumb')")
    assert len(uploads(state)) == 1
    assert state['draft'].count('A説明B') == 1


@pytest.mark.parametrize('text,uri,disabled,expected', [
    ('Before\r\nfile:///example.png\r\nAfter', 'file:///example.png', False, 'Before\nAfter'),
    ('file:///example.png', '', False, ''),
    ('Keep this', '', True, 'Keep this'),
])
def test_clipboard_mixed_text_independent_of_image(room, text, uri, disabled, expected):
    _, js, wait, state = room
    if disabled:
        js("document.querySelector('#terminal-image-file').disabled=true")
    assert paste(js, 1, text, uri)
    if disabled:
        time.sleep(.2)
    else:
        wait("shared.length===1")
    assert js("document.querySelector('#terminal-text').value") == expected
    assert len(uploads(state)) == (0 if disabled else 1)


def test_clipboard_guards_and_peer(room):
    from test_mobile_direct_reply import remote_reader
    _, js, wait, state = room
    assert paste(js, 11)
    wait("document.querySelector('#terminal-sheet').innerText.includes('Attach up to 10')")
    js("document.querySelector('#terminal-text').disabled=true")
    paste(js)
    js("document.querySelector('#terminal-text').disabled=false;document.documentElement.dataset.demo='on'")
    paste(js)
    wait("shared.length===1")
    assert len(uploads(state)) == 1
    assert js("getComputedStyle(document.querySelector('.reader-image-thumb')).visibility==='visible'")
    js("document.querySelector('.reader-image-remove').click()")
    wait("shared.length===0&&!document.querySelector('.reader-image-thumb')")
    assert js("roomCalls.filter(b=>b.action==='put').length") == 1
    js("delete document.documentElement.dataset.demo")
    remote_reader(js, wait, state)
    wait("document.querySelector('#terminal-image-add')?.hidden===false")
    assert paste(js)
    wait("document.querySelector('.reader-attachment-label')?.innerText.includes('This device only · remote conversation')")
    assert len(uploads(state)) == 2
    assert js("roomCalls.filter(b=>b.action==='put').length") == 1


@pytest.mark.parametrize('clipboard,remote', [(False, False), (True, False), (True, True)])
def test_mobile_edit_shared_original_and_send(room, clipboard, remote):
    if not os.getenv('VISUAL_BRIDGE'):
        pytest.skip('VISUAL_BRIDGE required for pen')
    from test_mobile_ink import take
    client, js, wait, state = room
    if remote:
        from test_mobile_direct_reply import remote_reader
        remote_reader(js, wait, state)
        wait("document.querySelector('#terminal-image-add')?.hidden===false")
    if clipboard:
        assert paste(js)
    else:
        select(js, 1)
    wait("document.querySelector('.reader-attachment-label')?.innerText.includes('remote conversation')"
         if remote else "shared.length===1")
    js("document.querySelector('.reader-image-thumb').click()")
    wait("document.querySelector('.conversation-preview-frame')?.offsetWidth")
    js("document.querySelector('.conversation-preview-frame').click()")
    wait("document.querySelector('.doc-region-layer.is-active')?.offsetWidth")
    js("""(()=>{
      const layer=document.querySelector('.doc-region-layer'),r=layer.getBoundingClientRect();
      for(const [type,n] of [['pointerdown',.2],['pointermove',.4],['pointerup',.6]])
        layer.dispatchEvent(new PointerEvent(type,{pointerId:7,clientX:r.x+r.width*n,clientY:r.y+r.height*n}));
      const field=document.querySelector('.doc-comment-input');
      field.value='Verify this';field.dispatchEvent(new Event('input'));
      document.querySelector('.doc-comment-pop-bar .is-primary').click();
    })()""")
    if not remote:
        wait("shared[0].notes.some(n=>n.comment==='Verify this')")
    take(js,wait,lambda selector: js("document.querySelector("+json.dumps(selector)+").click()"))
    wait("document.querySelector('.conversation-ink-layer.drawing')?.offsetWidth")
    rect = js("document.querySelector('.conversation-ink-layer.drawing').getBoundingClientRect().toJSON()")
    for i, event in enumerate(['mousePressed','mouseMoved','mouseMoved','mouseReleased']):
        client.call('Input.dispatchMouseEvent',type=event,button='left',buttons=0 if i==3 else 1,
                    x=rect['x']+rect['width']*(.4+i*.08),y=rect['y']+rect['height']*.4,clickCount=1)
    if not remote:
        wait("shared[0].notes.some(n=>n.lines.length)")
        history._notes(js("shared[0].notes"))
    js("OrreryMobileConversation.closePreview()")
    wait("document.querySelector('.reader-image-thumb')?.src.startsWith('data:')")
    assert len(uploads(state)) == 1
    js("document.querySelector('#terminal-review').click()")
    if not remote:
        wait("roomCalls.some(b=>b.action==='claim')")
    wait("!document.querySelector('.reader-image-thumb')")
    assert len(uploads(state)) == 3
    assert 'Verify this' in state['draft']
    if remote:
        assert not js("roomCalls.some(b=>['put','push','claim'].includes(b.action))")
        assert 'Annotated page 1' in state['draft']
    assert [b.get('inkTicket') for op,b in state['calls'] if op=='commit'] == [None if remote else 'f'*48]


def test_shared_numbered_loop_keeps_stroke_and_comment(room, monkeypatch):
    if not os.getenv('VISUAL_BRIDGE'):
        pytest.skip('VISUAL_BRIDGE required for pen')
    import base64
    import io
    import math
    from PIL import Image
    from test_mobile_ink import take

    client, js, wait, state = room
    select(js, 1)
    wait("shared.length===1")
    js("document.querySelector('.reader-image-thumb').click()")
    wait("document.querySelector('.conversation-preview-frame')?.offsetWidth")
    js("document.querySelector('.conversation-preview-frame').click()")
    take(js, wait, lambda sel: js("document.querySelector("+json.dumps(sel)+").click()"), 'Loop')
    wait("document.querySelector('.conversation-ink-layer.drawing')?.offsetWidth")
    r = js("document.querySelector('.conversation-ink-layer.drawing').getBoundingClientRect().toJSON()")
    for i in range(34):
        t = min(i, 32)*math.pi/16
        client.call('Input.dispatchMouseEvent', type='mousePressed' if not i else 'mouseReleased' if i==33 else 'mouseMoved',
                    button='left', buttons=int(i!=33), clickCount=1,
                    x=r['x']+r['width']*(.5+.15*math.cos(t)), y=r['y']+r['height']*(.5+.25*math.sin(t)))
    wait("document.activeElement?.classList.contains('doc-comment-input')")
    wait("shared[0].notes.length>0")
    before = js("shared[0].notes")
    client.call('Input.insertText', text='Check the ring')
    wait("shared[0].notes.some(n=>n.comment==='Check the ring')")
    notes = js("shared[0].notes")
    history._notes(notes)
    point, ink = notes
    assert point['id'] == before[0]['id']
    assert point['comment'] == 'Check the ring'
    assert ink['lines'] == before[1]['lines'] and len(ink['lines']) == 1
    assert ink['lines'][0][0] != point['id']
    def has_stroke(data):
        image = Image.open(io.BytesIO(base64.b64decode(data))).convert('RGB')
        pixels = image.get_flattened_data() if hasattr(image, 'get_flattened_data') else image.getdata()
        return (212,45,67) in pixels

    # A paired checkout can also consume the same room snapshot in the real PC composer.
    bridge = Path(os.environ['VISUAL_BRIDGE'])
    if (bridge/'tests/test_pasted_share_browser.py').is_file():
        monkeypatch.syspath_prepend(str(bridge/'tests'))
        from test_pasted_share_browser import cockpit, setup
        with closing(cockpit.__wrapped__(None)) as browser:
            pc, ready, _ = setup(next(browser))
            pc("window.item="+json.dumps(js("shared[0]"))+";__imgPayload.data="+json.dumps(js("original"))+
               ";emit(['paste',1,'set',item])")
            ready("pinDeck.reader.notes.length===2")
            pc("""window.wire=[];requestComposerInput=async(t,r)=>{
                wire.push(r.data);return {status:'accepted'}
            };void sendPrompt({fromSendButton:true})""")
            ready("wire.length===1")
            assert pc("JSON.stringify(wire).includes('Check the ring')")
            desktop=pc("wire[0]")
            assert 'Note 1: File: "Image 1"' in desktop and 'Note 2: File: "Image 1"' in desktop, desktop
            assert 'point x,y=' in desktop and '#1 Check the ring' in desktop
            assert 'Read the handwritten marks and numbered comments.' in desktop
            assert 'Annotated page 1 · ' in desktop
            assert any(has_stroke(data) for data in pc("__img.uploads.map(x=>x.data)"))

    js("OrreryMobileConversation.closePreview()")
    js("document.querySelector('#terminal-review').click()")
    wait("!document.querySelector('.reader-image-thumb')")
    assert 'Check the ring' in state['draft']
    wire=state['draft']
    assert wire.startswith('Overall') and wire.count('Note 1:')==1 and 'Note 2:' in wire
    assert 'point x,y=' in wire and '#1 Check the ring' in wire
    assert 'Read the handwritten marks and numbered comments.' in wire and 'Annotated page 1 · ' in wire
    assert len(uploads(state)) == 3
    assert has_stroke(uploads(state)[-1]['image'])
    assert Image.open(io.BytesIO(base64.b64decode(uploads(state)[-2]['image']))).size==(128,120)


def test_cancel_pending_put_and_capacity_fallback(room):
    _, js, wait, state = room
    js("window.delayPut=true")
    select(js, 1)
    wait("!!window.finishPut")
    js("document.querySelector('.reader-image-remove').click()")
    wait("roomCalls.some(b=>b.action==='remove'&&b.rev===0&&!b.confirmed)")
    js("finishPut();window.delayPut=false;window.rejectPut=true")
    wait("!document.querySelector('.reader-image-thumb')")
    select(js, 1)
    wait("document.querySelector('.reader-attachment-label')?.innerText.includes('This device only · room limit')")
    js("document.querySelector('#terminal-review').click()")
    wait("!document.querySelector('.reader-image-thumb')")
    assert js("!shared.length&&!roomCalls.some(b=>b.action==='claim')")
    assert [b.get('inkTicket') for op,b in state['calls'] if op=='commit'] == [None]


@pytest.mark.parametrize('box,expected,size', [
    ([2000,2000,6000,6000], '48,24,144,72', (96,48)),
    ([5000,5000,5001,5001], '56,0,184,120', (128,120)),
    ([9999,0,10000,1], '112,0,240,120', (128,120)),
])
@pytest.mark.skipif(not os.getenv('VISUAL_BRIDGE'), reason='VISUAL_BRIDGE required for thumbnails')
def test_pasted_pixels(room, box, expected, size):
    import base64
    import io
    from PIL import Image
    _, js, wait, state = room
    select(js, 1)
    wait("shared.length===1")
    js("window.entry=shared[0];entry.rev++;entry.notes=[{id:'8'.repeat(48),box:"+
       json.dumps(box)+",comment:'Update',lines:[]}];enqueue('set',entry)")
    wait("document.querySelector('.reader-image-thumb')?.src.startsWith('data:')")
    js("document.querySelector('#terminal-review').click()")
    wait("!document.querySelector('.reader-image-thumb')")
    crop = Image.open(io.BytesIO(base64.b64decode(uploads(state)[-1]['image'])))
    wire = state['draft']
    assert crop.size == size, (crop.size, wire)
    assert 'pixels x0,y0,x1,y1='+expected+' of 240x120' in wire and '; crop: ' in wire, wire
    assert ('point x,y=' in wire) == (box[2]-box[0] == 1)


@pytest.mark.skipif(not os.getenv('VISUAL_BRIDGE'), reason='VISUAL_BRIDGE required for pen')
@pytest.mark.parametrize('phone,count,summary', [((390,844),1,False),((393,852),1,True),((820,1180),2,True)], indirect=['phone'])
def test_pasted_line_receipt(room,count,summary):
    import base64
    import io
    import struct
    from PIL import Image
    _,js,wait,state=room
    state['image_paths']=['/workspace/.orrery-input-images/'+key*32+'.png' for key in 'abc']
    select(js,count)
    wait(f"shared.length==={count}")
    line=base64.b64encode(struct.pack('<ffff',30,40,300,200)).decode()
    stroke=['f'*48,1,dict(type=0,color='#ff6040',w=5,alpha=100),line]
    note=dict(id='e'*48,box=[0,0,10000,10000],comment='',lines=[stroke])
    js("window.entry=shared[0];entry.rev++;entry.notes="+json.dumps([note])+";enqueue('set',entry)")
    wait("document.querySelector('.reader-image-thumb')?.src.startsWith('data:')")
    if summary:
        js("""const field=document.querySelector('#terminal-text');field.value='First words';
              field.dispatchEvent(new Event('input'))""")
    js("document.querySelector('#terminal-review').click()")
    wait("!document.querySelector('.reader-image-thumb')")
    wire=state['draft']
    assert wire.count('[image:')==count+1 and wire.index('Note 1:')<wire.index('[image:')
    assert wire.startswith('Overall: "First words" | Overall attachments:' if summary else 'Overall attachments:')
    assert 'Annotated page 1 · ' in wire and 'Read the handwritten marks and numbered comments.' in wire
    assert len(uploads(state))==count+1
    assert Image.open(io.BytesIO(base64.b64decode(uploads(state)[-1]['image']))).size==(240,120)
    wait("!!document.querySelector('.conversation-pending[data-state=accepted]')")
    assert ' | Note 1: ' in wire and ' | Instruction: ' in wire and '\n' not in wire
    assert js("document.querySelector('.conversation-pending .sent-notes details div').textContent") == wire
    js("window.previousRow=document.querySelector('[data-id=question]')")
    state['provider'] = 'claude'
    state['events'].append(history.project_event(dict(id='compact', kind='system', role='system',
        text='Context compacted', ts='2027-01-02T02:31:31.903Z')))
    js("OrreryMobileConversation.refresh()")
    wait("!!document.querySelector('[data-id=compact]')")
    state['events'].extend([
        history.project_event(dict(id='inkreceipt', kind='text', role='user', queue_attachment=True,
            text=wire, ts='2027-01-02T02:31:15.697Z')),
        dict(id='answer', kind='text', role='assistant', text='Done', ts='2027-01-02T02:31:37.775Z')])
    js("OrreryMobileConversation.refresh()")
    wait("!!document.querySelector('[data-id=answer]')")
    assert js("previousRow.isConnected && !document.querySelector('.conversation-pending')")


@pytest.mark.skipif(not os.getenv('VISUAL_BRIDGE'), reason='VISUAL_BRIDGE required for ink')
def test_long_document_and_paste_share_one_text_attachment(room):
    import base64
    _,js,wait,state=room
    state['live_identity']=dict(mail_instance_id='d'*32,mail_agent_id=5)
    state.update(files=True,image_paths=['/workspace/.orrery-input-images/'+c*32+'.png' for c in 'abc'])
    select(js,1)
    wait("shared.length===1")
    js("""window.entry=shared[0];entry.rev++;
        entry.notes=[{id:'8'.repeat(48),box:[0,0,5000,5000],comment:'Check paste',lines:[]}];
        enqueue('set',entry)""")
    wait("document.querySelector('.reader-image-thumb')?.src.startsWith('data:')")
    js("""localStorage[OrreryMobileTerminal.pinKey()]=JSON.stringify({notes:[{
        id:'memo',path:'plan.md',storagePath:'plan.md',heading:'Ink · Markdown',text:'Annotated page 1',
        comment:'Long document '+ 'x'.repeat(4500),attachments:[],ink:{shot:{png:original},items:[]}}]});
        OrreryMobileConversation.refreshPins(true)""")
    wait("!!document.querySelector('.pin-card:not([hidden])')")
    js("document.querySelector('#terminal-review').click()")
    wait("roomCalls.some(b=>b.action==='claim')")
    files=[b['file'] for op,b in state['calls'] if op=='file' and b.get('file')]
    assert len(files)==1 and files[0]['format']=='txt'
    body=base64.b64decode(files[0]['data']).decode()
    assert 'Long document' in body and 'Check paste' in body and 'Note 2:' in body
    assert state['draft'].startswith("Document notes: [file:") and state['draft'].count('[image:')==3
    wait("!!document.querySelector('.conversation-pending')")
    shown=js("document.querySelector('.conversation-pending').innerText")
    assert not any(token in shown for token in ('[file:', '[image:', 'Note 1:', 'Document notes:'))
    assert 'Long document' in shown and 'Check paste' in shown
    assert js("document.querySelector('.conversation-pending .sent-notes details div').textContent")==state['draft']


def test_remote_edits_replace_thumbnail_then_drop(room):
    _, js, wait, state = room
    select(js, 1)
    wait("shared.length===1")
    js("""window.entry=shared[0];
       entry.rev++;entry.notes=[{id:'8'.repeat(48),box:[0,0,5000,5000],comment:'Update',lines:[]}];
       enqueue('set',entry)""")
    if os.getenv('VISUAL_BRIDGE'):
        wait("document.querySelector('.reader-image-thumb')?.src.startsWith('data:')")
    js("entry.rev++;entry.notes=[];enqueue('set',entry)")
    wait("document.querySelector('.reader-image-thumb')?.src.startsWith('blob:')")
    js("""const field=document.querySelector('#terminal-text');field.value='Local draft';
        field.dispatchEvent(new Event('input'));
        enqueue('drop',{id:entry.id,rev:4,reason:'sent'})""")
    wait("!document.querySelector('.reader-image-thumb')")
    assert js("document.querySelector('#terminal-text').value") == 'Local draft'
    assert not js("JSON.stringify(roomCalls).includes('Local draft')")
    assert len(uploads(state)) == 1

@pytest.mark.parametrize('conflict,drop', [(False,None),(True,None),(True,'sent'),(True,'removed'),(True,'dirty')])
def test_stale_notes_controls_cannot_overwrite_new_revision(room, conflict, drop):
    _, js, wait, state = room
    js("window.conflict="+json.dumps(conflict))
    select(js, 1)
    wait("shared.length===1")
    js("""window.entry=shared[0];entry.rev++;
       entry.notes=[{id:'1'.repeat(48),box:[100,100,500,500],comment:'First',lines:[]}];
       enqueue('set',entry)""")
    wait("roomCalls.filter(b=>b.action==='wait').length>=2")
    js("document.querySelector('.reader-image-thumb').click()")
    wait("!!document.querySelector('.doc-comment-badge:not(:disabled)')")
    js("""document.querySelector('.doc-comment-badge').click();
       window.oldDelete=document.querySelector('.doc-comment-card button');
       window.oldField=document.querySelector('.doc-comment-edit');
       oldField.focus();oldField.value='Composition in progress';
       oldField.setSelectionRange(3,9);
       if(window.conflict)entry.notes[0].comment='Remote rewrite';
       entry.notes.push({...entry.notes[0],id:'2'.repeat(48),comment:'Added remotely'});
       entry.rev++;enqueue('set',entry)""")
    wait("document.querySelector('.doc-comment-badge span')?.textContent==='2'")
    js("""oldField.value='Late event';oldField.dispatchEvent(new Event('input'));oldDelete.click()""")
    expected = 'Remote rewrite' if conflict else 'Composition in progress'
    if not conflict:
        wait("shared[0].notes[0].comment==='Composition in progress'")
        assert js("[document.activeElement.selectionStart,document.activeElement.selectionEnd]") == [3,9]
    assert js("shared[0].notes.map(n=>n.comment)") == [expected,'Added remotely']
    dirty = drop == 'dirty'
    if dirty:
        drop = 'removed'
        js("""window.delayPush=true;
            const second=document.querySelectorAll('.doc-comment-edit')[1];
            second.value='Pending edit';second.dispatchEvent(new Event('input'))""")
        wait("!!window.finishPush")
    js("document.querySelector('.doc-comment-sheet-actions button').click()")
    wait("!document.querySelector('.doc-comment-sheet')")
    if drop:
        js("enqueue('drop',{id:entry.id,rev:4,reason:"+json.dumps(drop)+"})")
        wait("!document.querySelector('.reader-image-thumb')")
        if dirty:
            js("finishPush()")
        drafts = ['Composition in progress'] + (['Pending edit'] if dirty else [])
        assert js("Array.from(document.querySelectorAll('.paste-recovery textarea'),e=>e.value)") == drafts
        js("Object.defineProperty(navigator,'clipboard',{value:{writeText:async text=>window.copied=text}});void 0")
        for value in drafts:
            js("document.querySelector('.paste-recovery button').click()")
            wait("window.copied==="+json.dumps(value))
            js("document.querySelector('.paste-recovery button:last-child').click()")
        wait("!document.querySelector('.paste-recovery')")
        js("document.querySelector('#terminal-review').click()")
        assert js("roomCalls.filter(b=>b.action==='put').length===1")
        assert js("roomCalls.filter(b=>b.action==='push').length") == int(dirty)
        assert not js("roomCalls.some(b=>['claim','remove'].includes(b.action))")
        assert not any(op in ('prepare','commit') for op,_ in state['calls'])
        return
    if conflict:
        js("document.querySelector('#terminal-review').click()")
        time.sleep(.25)
        assert not any(op in ('prepare','commit') for op,_ in state['calls'])
        assert not js("roomCalls.some(b=>['push','claim'].includes(b.action))")
    js("document.querySelector('.reader-image-thumb').click()")
    wait("!!document.querySelector('.doc-comment-badge:not(:disabled)')")
    js("document.querySelector('.doc-comment-badge').click()")
    assert js("Array.from(document.querySelectorAll('.doc-comment-edit'),e=>e.value)") == [
        expected,'Added remotely']
    if conflict:
        assert js("document.querySelector('.doc-comment-conflict textarea').value") == 'Composition in progress'
        js("document.querySelector('.doc-comment-conflict button').click()")
        wait("shared[0].notes[0].comment==='Composition in progress'")
        assert js("shared[0].notes[1].comment") == 'Added remotely'


def test_forbidden_after_put_requires_snapshot_and_claim(room):
    _, js, wait, state = room
    js("window.lostPut=true")
    select(js, 1)
    wait("shared.length===1&&!!document.querySelector('#terminal-review:enabled')")
    js("document.querySelector('#terminal-review').click()")
    time.sleep(.25)
    assert not any(op in ('prepare','commit') for op,_ in state['calls'])
    assert js("!!document.querySelector('.reader-image-thumb')")
    wait("roomCalls.filter(b=>b.action==='join').length>=2&&roomCalls.at(-1).action==='wait'")
    js("document.querySelector('#terminal-review').click()")
    wait("!document.querySelector('.reader-image-thumb')")
    assert js("roomCalls.filter(b=>b.action==='claim').map(b=>b.pastes)") == [
        [dict(id=js('shared[0].id'),rev=1)]]
    assert [b.get('inkTicket') for op,b in state['calls'] if op=='commit'] == ['f'*48]


@pytest.mark.parametrize("summary", ["", "Check the image"])
def test_remote_image_notes_prepare_without_shared_room(room, summary):
    _, js, wait, _ = room
    result = js("""(async()=>{
      const canvas=document.createElement('canvas');
      canvas.width=240;canvas.height=120;
      const file=new File([await new Promise(done=>canvas.toBlob(done))],'sample.png',{type:'image/png'});
      const marker='[image: /workspace/.orrery-input-images/'+ 'a'.repeat(32)+'.png]';
      const a={file,marker,kind:'image'},img=new Image(),summary=""" + json.dumps(summary) + """;
      let ready;
      const opened=new Promise(resolve=>ready=resolve);
      const sync=OrreryPastedImageSync.create({remote:()=>true,list:()=>[a],identity:()=>null,
        refresh(){},preview:(paste,data)=>ready([paste,data]),warn:()=>ready([])});
      try{
        sync.add(a);await sync.decorate(a,img);img.click();
        const [paste,data]=await opened;
        paste.save([{box:[0,0,5000,5000],comment:'Area'},
          {box:[0,0,10000,10000],comment:'Pen',ink:{items:[
            {line:[[12,10],[130,90]],page:1,pen:{type:0,w:5,color:'#ff6040',alpha:100}},
            {point:[380,190],note:'Point'}]}}]);
        const bundle=summary?{summary,notes:[{path:'plan.md',comment:'Document pin'}]}:null;
        let count=0;
        const prepared=await sync.prepare(marker,async()=>{count++;return marker},[],0,bundle);
        await prepared.claim();
        return [a.paste.local,data.image_version,prepared.formatted.body,count];
      }finally{sync.stop();}
    })()""")
    reason, digest, body, count = result
    assert reason == "remote conversation" and count == 3
    assert body.count("SHA-256 " + digest) == 2 and "point x,y=120,60" in body
    assert "Annotated page 1" in body and "Point" in body and "Area" in body
    assert ("Document pin" in body) == bool(summary) and summary in body
    assert not js("roomCalls.some(b=>['put','push','claim'].includes(b.action))")
