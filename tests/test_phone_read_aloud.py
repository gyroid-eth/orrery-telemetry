import base64
import http.client
import json
import os
import threading
from contextlib import contextmanager, closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from dashboard import mobile_relay as relay
from mobile_reader_browser import phone, cdp_reader
from test_mobile_relay import Store, serving


def test_voice_local_only():
    calls = []
    pending, cancelled = threading.Event(), threading.Event()

    class Cockpit(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != '/conversation_pdf_speech.js':
                return self.send_error(404)
            self.send_response(200)
            self.send_header('Content-Type','text/javascript')
            self.end_headers()
            self.wfile.write(b'window.OrreryPdfSpeech={};')

        def do_POST(self):
            calls.append((self.path, self.headers['Origin'], json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
            if calls[-1][-1]['text']=='busy':
                self.send_response(409)
                self.send_header('Content-Type','application/json')
                self.end_headers()
                self.wfile.write(b'{"error":"voice_in_use"}')
                return
            if calls[-1][-1]['text']=='cancel':
                self.connection.settimeout(4)
                pending.set()
                if self.connection.recv(1)==b'':
                    cancelled.set()
                return
            self.send_response(200)
            self.send_header('Content-Type', 'audio/wav' if self.path.endswith('say') else 'application/json')
            self.end_headers()
            self.wfile.write(b'fixture')

    with serving(ThreadingHTTPServer(('127.0.0.1', 0), Cockpit)) as cockpit:
        config = relay.Config('owner@example.test', 'https://viewer.example.ts.net:9443', input_enabled=True,
                              history_enabled=True, phone_policy_reviewed=True, cockpit_port=cockpit)
        with serving(relay.make_server(config, store=Store(), test_port=0)) as port:
            with closing(http.client.HTTPConnection('127.0.0.1', port, timeout=3)) as conn:
                conn.request('GET','/view/voice/player.js',headers={
                    'Host':'viewer.example.ts.net:9443','Tailscale-User-Login':config.owner_login})
                assert conn.getresponse().read()==b'window.OrreryPdfSpeech={};'

            def post(path, text='hello', user=config.owner_login):
                conn = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
                try:
                    conn.request('POST', '/voice/pdf/'+path, json.dumps(dict(text=text)),
                                 {'Host':'viewer.example.ts.net:9443', 'Tailscale-User-Login':user,
                                  'Origin':config.public_origin, 'Content-Type':'application/json'})
                    response = conn.getresponse()
                    return response.status, response.read()
                finally:
                    conn.close()
            assert post('say', user='other@example.test')[0] == 403
            assert post('say', 'a'*401)[0] == 400
            assert post('split') == (200,b'fixture')
            assert post('say') == (200,b'fixture')
            assert calls == [('/voice/pdf/'+op, f'http://127.0.0.1:{cockpit}', {'text':'hello'}) for op in ('split','say')]
            phone_conn = http.client.HTTPConnection('127.0.0.1', port, timeout=3)
            phone_conn.request('POST','/voice/pdf/say',json.dumps({'text':'cancel'}),
                               {'Host':'viewer.example.ts.net:9443','Tailscale-User-Login':config.owner_login,
                                'Origin':config.public_origin,'Content-Type':'application/json'})
            assert pending.wait(3)
            phone_conn.close()
            assert cancelled.wait(3)
            assert post('say','busy') == (409,b'{"error":"conversation_active"}')


def tap(client, js, selector):
    x, y = js(f"(()=>{{const r=document.querySelector('{selector}').getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2]}})()")
    for kind in ('mousePressed', 'mouseReleased'):
        client.call('Input.dispatchMouseEvent', type=kind, x=x, y=y, button='left', clickCount=1)


@pytest.mark.skipif(not os.getenv('VISUAL_BRIDGE'), reason='shared speech module required')
@pytest.mark.parametrize('phone', [(393,852),(820,1180)], indirect=True)
def test_read_whole_reply(phone):
    _,js,wait,state=phone
    js((Path(os.environ['VISUAL_BRIDGE'])/'conversation_pdf_speech.js').read_text())
    js("""window.spoken=[];
      window.OrreryPdfSpeech={...OrreryPdfSpeech,controls:null,
        makePlayer:()=>({newRun(){},listen(){},stop(){},state:()=>({})}),
        read:async({viewer,signal})=>{
          window.readSignal=signal;
          for(let i=1;i<=viewer.pageCount();i++)spoken.push(viewer.body(i).text);
          return new Promise(()=>{});
        }}""")
    story='夜の森で。'*2000
    state['file_preview']=dict(ok=True,kind='reply',text=story+'\n\n`/log` を送ります\n\n```js\nsecret()\n```\n\n[End](https://example.com)')
    state['events'].append(dict(id='story',kind='text',role='assistant',text=story[:100],ts='',truncated=True,reply_ref='a'*32))
    js("OrreryMobileConversation.refresh()")
    wait("!!document.querySelector('[data-id=story] .read-reply')")
    js("window.speak=document.querySelector('[data-id=story] .read-reply');window.idleColor=getComputedStyle(speak).color;speak.click()")
    wait("spoken.length>0")
    words=js("spoken.join('')")
    assert words.startswith(story) and words.endswith('End') and 'secret' not in words and 'https:' not in words
    assert '/log を送ります' in words
    assert js("idleColor===getComputedStyle(document.querySelector('.conversation-reply-actions')).color && idleColor!==getComputedStyle(speak.querySelector('path')).fill")
    assert js("speak.title")=='Stop reading'
    assert js("document.querySelector('.read-bar').getBoundingClientRect().bottom<=document.querySelector('.reader-input-bar').getBoundingClientRect().top")
    js("speak.click()")
    assert js("readSignal.aborted && speak.title==='Read reply'")
    js("speak.click()")
    wait("!readSignal.aborted")
    js("OrreryMobileTerminal.close()")
    assert js("!readSignal.aborted")
    js("OrreryMobileTerminal.open('SampleAgent')")
    wait("!!document.querySelector('.conversation>.read-bar')")
    assert js("!readSignal.aborted")
    js("readerPlayback.abort()")
    state['file_preview']=dict(ok=False,error='preview_expired')
    wait("!!document.querySelector('[data-id=story] .read-reply')")
    js("spoken.length=0;document.querySelector('[data-id=story] .read-reply').click()")
    wait("document.querySelector('.read-bar')?.textContent.includes('Full reply unavailable')")
    assert js("spoken.length")==0


@pytest.mark.parametrize('phone', [dict(block_quota=True)], indirect=True)
def test_read_selection(phone):
    client, js, wait, state = phone
    wait("""(()=>{const icon=document.querySelector('.conversation-table-copy svg path');
      return icon&&icon.getBoundingClientRect().width>0&&getComputedStyle(icon).visibility==='visible'})()""")
    client.call('Emulation.setDeviceMetricsOverride', width=360, height=800, deviceScaleFactor=2, mobile=True)
    js("""(()=>{
      const el=document.querySelector('[data-id=question] .conversation-text');
      el.innerHTML='<p>skip start</p><h2>Heading</h2><b>bold</b><ul><li>end skip</li></ul>';
      el.scrollIntoView();
      getSelection().setBaseAndExtent(el.firstChild.firstChild,5,el.querySelector('li').firstChild,3);
      window.spoken=[];
      window.OrreryPdfSpeech={SPEEDS:[1,2],makePlayer:()=>({newRun(){},listen(fn){this.update=fn},stop(){},complete(){this.update()},state:()=>({clip:{page:1,from:0}})}),
        textViewer:b=>b,read:async({viewer})=>{spoken.push(viewer[0].text);return {status:'done'}}};
    })()""")
    wait("!!document.querySelector('.read-selection')", 2)
    wait("""(()=>{const b=document.querySelector('.read-selection').getBoundingClientRect(),
            a=document.querySelector('.reader-selection-reference')?.getBoundingClientRect();
            return a&&Math.abs(b.top-a.top)<2&&b.left>=a.right&&b.left-a.right<=10})()""",2)
    assert js("spoken") == []
    # Let the resize and selection layout finish before pressing the moving button.
    js("new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(()=>done(true))))")
    tap(client, js, '.read-selection')
    wait('spoken.length')
    assert js("document.querySelector('.read-bar').offsetHeight===62 && CSS.highlights.has('reader-passage')")
    assert js("document.querySelector('.read-bar').getBoundingClientRect().bottom<=document.querySelector('.reader-input-bar').getBoundingClientRect().top")
    client.call('Emulation.setSafeAreaInsetsOverride',insets=dict(bottom=34))
    js("document.querySelector('.reader-fullscreen').removeAttribute('data-reader-viewport')")
    assert js("document.querySelector('.read-bar').getBoundingClientRect().bottom<=document.querySelector('.reader-input-bar').getBoundingClientRect().top")
    client.call('Emulation.setSafeAreaInsetsOverride',insets={})
    assert js("""(()=>{const bar=document.querySelector('.read-bar'),top=bar.getBoundingClientRect().top;
      const list=document.querySelector('.conversation-list'),before=list.scrollTop;
      list.scrollTop=before?0:100;
      return list.scrollTop!==before&&bar.getBoundingClientRect().top===top})()""")
    assert js("spoken[0].trim().split(/\\s+/)") == ['start','Heading','bold','end']
    js("document.dispatchEvent(new Event('reader-voice-start'))")
    wait("!document.querySelector('.read-bar')")
    js("""window.readerVoiceBusy=()=>true;
       const text=document.querySelector('[data-id=question] h2').firstChild;
       getSelection().setBaseAndExtent(text,0,text,text.length)""")
    wait("!!document.querySelector('.read-selection')")
    tap(client,js,'.read-selection')
    wait("document.querySelector('.read-bar')?.innerText.includes('Finish voice input')")
    assert js("spoken.length")==1




def test_reader_media_sources():
    for policy in (relay.SHELL_CSP,relay.PANE_CSP):
        assert [s.strip() for s in policy.split(';') if s.strip().startswith('media-src')] == ["media-src 'self' blob:"]


@pytest.mark.parametrize('phone',[dict(block_quota=True)],indirect=True)
@pytest.mark.parametrize('action',['pane','voice','pdf','failure','busy'])
def test_reading_lifetime(phone,action):
    client,js,wait,state=phone
    js("""window.speechFixture={SPEEDS:[1],textViewer:b=>b,read:async()=>({status:'done'}),
      makePlayer:()=>({newRun(){},listen(){},stop(){},complete(){},state:()=>({})})};
      window.OrreryPdfSpeech=speechFixture;
      window.selectIn=w=>{
        const node=w.document.querySelector('[data-id=question] .conversation-text');
        node.scrollIntoView();const r=w.document.createRange();r.selectNodeContents(node);
        const sel=w.getSelection();sel.removeAllRanges();sel.addRange(r)
      };
      selectIn(window)""")
    if action=='failure':
        js("speechFixture.textViewer=()=>{throw Error('unavailable')}")
    if action=='busy':
        js("speechFixture.read=async()=>({status:'conversation_active'})")
    wait("!!document.querySelector('.read-selection')")
    tap(client,js,'.read-selection')
    if action in ('failure','busy'):
        reason='unavailable' if action=='failure' else 'Finish Converse'
        wait(f"document.querySelector('.read-bar')?.textContent.includes('{reason}')")
        assert js("!CSS.highlights.has('reader-passage')")
        return
    wait("!!document.querySelector('.read-bar select')")
    if action=='pdf':
        client.call('Network.setUserAgentOverride',userAgent='Mozilla/5.0 (Linux; Android 15) Mobile')
        client.call('Emulation.setTouchEmulationEnabled',enabled=True)
        js("""document.querySelector('#terminal-sheet').append(OrreryMobileConversation.nativeDocumentMedia(
          {kind:'pdf',mime:'application/pdf',media_ref:'a'.repeat(32)},'Report',1,{host:document.querySelector('#terminal-sheet')}))""")
        js("document.querySelector('.conversation-pdf-link').click()")
        wait("!!document.querySelector('.conversation-pdf-viewer')")
    else:
        tap(client,js,'.reading-more')
        tap(client,js,'.read-bar [title="Stop reading"]')
        peer=dict(state['snapshot']['agents'][0],name='Peer',act_state='ask')
        state['snapshot']['agents'].append(peer)
        state['snapshot']['graph']['nodes'].append(peer)
        state['snapshot']['graph']['edges']=[dict(source='SampleAgent',target='Peer',kind='to',count=4)]
        first=dict(name='SampleAgent',choice='fixture-choice',pane_label='Pane',revision='fixture-revision')
        state.update(workspace=True,targets=[first,dict(first,name='Peer',choice='peer-choice')])
        js("document.dispatchEvent(new Event('visibilitychange'))")
        wait("!!document.querySelector('#gsvg [data-name=Peer]')")
        client.call('Emulation.setDeviceMetricsOverride',width=1024,height=768,deviceScaleFactor=1,mobile=True)
        js("""document.querySelector('#terminal-sheet [aria-label="Add SampleAgent to the workspace"]').click()""")
        wait("!!document.querySelector('.workspace-roster [data-agent=Peer]')")
        js("""document.querySelector('.workspace-roster [data-agent=Peer]').click();
          document.querySelector('.workspace-picker .workspace-commit').click();
          window.pane=name=>document.querySelector('.workspace-card[data-name='+name+'] iframe')?.contentWindow""")
        wait("['SampleAgent','Peer'].every(n=>pane(n)?.document.querySelector('[data-id=question] .conversation-text'))")
        wait("['SampleAgent','Peer'].every(n=>pane(n).document.querySelector('.workspace-compose-button')&&pane(n).OrreryMobileTerminal.canReference())")
        for name in ('SampleAgent','Peer'):
            if action=='voice' and name=='Peer':
                js("pane('Peer').document.dispatchEvent(new (pane('Peer').Event)('reader-voice-start'))")
                break
            js(f"window.currentPane=pane('{name}');currentPane.focus();currentPane.OrreryPdfSpeech=speechFixture;selectIn(currentPane)")
            wait("!!currentPane.document.querySelector('.read-selection')")
            x,y=js("""(()=>{const r=currentPane.document.querySelector('.read-selection').getBoundingClientRect();
              const a=currentPane.frameElement.getBoundingClientRect();
              return [a.x+r.x+r.width/2,a.y+r.y+r.height/2]})()""")
            for event in ('mousePressed','mouseReleased'):
                client.call('Input.dispatchMouseEvent',type=event,x=x,y=y,button='left',clickCount=1)
            wait("!!currentPane.document.querySelector('.read-bar select')")
        assert js("!pane('SampleAgent').document.querySelector('.read-bar')")
    assert js("!document.querySelector('.read-bar')")


def silent_webm(js):
    # Make a tiny silent clip in this browser's own codec, with no microphone.
    return base64.b64decode(js("""(async()=>{
        const c=document.createElement('canvas');c.width=c.height=32;
        const ctx=c.getContext('2d'),stream=c.captureStream(30);
        const recorder=new MediaRecorder(stream,{mimeType:'video/webm'});
        const data=new Promise(resolve=>recorder.ondataavailable=e=>resolve(e.data));
        // Prime the encoder before counting the eight animation frames.
        const started=new Promise(resolve=>recorder.onstart=resolve);
        recorder.start();
        ctx.fillRect(0,0,32,32);
        await started;
        for(let i=0;i<8;i++){
          ctx.fillRect(i*4,0,4,32);await new Promise(requestAnimationFrame);
        }
        recorder.stop();stream.getTracks().forEach(t=>t.stop());
        return btoa(String.fromCharCode(...new Uint8Array(await (await data).arrayBuffer())))
    })()"""))


@pytest.mark.parametrize('phone',[dict(block_quota=True)],indirect=True)
def test_video_requests_reach_both_routes(phone):
    _,js,wait,state=phone
    state['reader_peer']='remote-test'
    state['silent_video']=silent_webm(js)
    js("""window.blockedMedia=[];
        document.addEventListener('securitypolicyviolation',e=>blockedMedia.push(e.effectiveDirective));
        for(const prefix of ['', '/view/peer-relay/remote-test']){
          const el=OrreryMobileConversation.nativeDocumentMedia(
            {kind:'video',mime:'video/webm',media_ref:'a'.repeat(32)},'Movie',1,{prefix});
          document.body.append(el);el.play();
        }""")
    wait("Array.from(document.querySelectorAll('video')).filter(v=>v.videoWidth===32&&v.currentTime>0).length===2")
    assert 'media-src' not in js("blockedMedia")
    assert {'/view/conversation/document-media','/view/peer-relay/remote-test/view/conversation/document-media'} <= {
        path.partition('?')[0] for path in state['get_calls']}


@contextmanager
def document(kind, size, remote, pdf=None, *, media=None):
    from test_mobile_pdf_viewer_browser import _make_state, serve_pdf_reader, make_text_pdf, ANDROID_UA, IPAD_UA
    url = os.environ.get('ORRERY_CDP_URL')
    if not url:
        pytest.skip('requires CDP')
    state = _make_state(pdf or make_text_pdf(2), label='report.'+kind)
    if media is not None:
        media.update(state['media'])
        media['state']=state
        media['preview']=state['previews']['b'*32]
        media['preview']['document_path']='/work/report.'+kind
        state['media']['c'*32]=media['a'*32]
    state['block_quota'] = True
    if kind == 'md':
        state['previews']['b'*32].update(kind='text', text='# Reading notes\n\nFirst sentence.\n\nSecond sentence.',
                                          document_path='report.md', document='d'*32)
    state['events_by_agent']['SampleAgent'].append(
        dict(id='question', kind='text', role='user', text='Review', ts='2026-01-01T08:45:01Z'))
    with serve_pdf_reader(state) as origin, contextmanager(cdp_reader)(url, origin, size, state) as tab:
        client, js, wait, _ = tab
        client.call('Network.setUserAgentOverride', userAgent=IPAD_UA if size[0]==768 else ANDROID_UA)
        client.call('Emulation.setTouchEmulationEnabled', enabled=True)
        js("""window.spoken=[];window.readPaths=[];window.pauses=[];
          const originalFetch=window.fetch;
          window.fetch=(url,...options)=>{
            readPaths.push(String(url));
            if(options[0]?.method==='HEAD'&&String(url).includes('document-media'))return Promise.resolve(new Response());
            return originalFetch(String(url).replace('/view/peer-relay/remote-test',''),...options)
          };
          window.OrreryPdfSpeech={SPEEDS:[1,1.5,2],makePlayer:()=>{
            let paused=false,update;
            return {newRun(){},listen(fn){update=fn},setPaused(p){paused=p;pauses.push(p);update()},
             stop(){window.stopped=true},complete(){update()},state:()=>({clip:{page:1,from:0},paused})}},
            textViewer:b=>({blocks:b}),read:async({viewer})=>{
             spoken.push(viewer.blocks.map(b=>b.text));return {status:'done'}}};""")
        if remote:
            js("""(()=>{const old=document.querySelector('#conversation');
              const mounted=OrreryMobileConversation.mount('SampleAgent',{relayPrefix:'/view/peer-relay/remote-test',baseName:'SampleAgent'});
              if(old.isConnected)old.replaceWith(mounted);else document.querySelector('.conversation-mode').append(mounted);
            })()""")
        wait("!!document.querySelector('.conversation-chip')")
        if size[0] == 360:
            js("""OrreryMobileTerminal.pinKey=()=>'orrery.mobile.pins.v1:test';
              OrreryMobileTerminal.canReference=()=>true;
              localStorage.setItem(OrreryMobileTerminal.pinKey(),JSON.stringify({notes:[
                {id:'n1',kind:'text',storagePath:'report.md',path:'report.md',heading:'Review',
                 text:'Reading',offsets:{start:0,end:7},comment:'Check this',attachments:[]}]}))""")
        if size[0]==360:
            js("""const line=document.querySelector('[data-id=question] .conversation-text');
               getSelection().selectAllChildren(line)""")
            wait("!!document.querySelector('.read-selection')")
            tap(client,js,'.read-selection')
            wait("!!document.querySelector('.read-bar select')")
            js("spoken.length=0")
        tap(client, js, '.conversation-chip')
        wait("!!document.querySelector('.pdf-text-span')" if kind!='md' else "!!document.querySelector('.conversation-preview-markdown p')")
        if remote:
            assert js("readPaths.some(p=>p.startsWith('/view/peer-relay/remote-test/view/conversation/preview'))")
        if size[0]==360:
            assert js("window.stopped&&!document.querySelector('.read-bar')")
            js("window.stopped=false")
        yield client, js, wait


@pytest.mark.parametrize('kind,width,remote',[('md',360,False),('pdf',412,True),('pdf',844,False),('md',768,True),('docx',412,False),('pptx',412,True)])
def test_selected_document(kind,width,remote):
    with document(kind,(width,390 if width==844 else 850),remote) as (client, js, wait):
        js("""(()=>{const el=document.querySelector('.pdf-text-span,.conversation-preview-markdown p').firstChild;
          getSelection().setBaseAndExtent(el,1,el,6);window.expected=getSelection().toString().trim()})()""")
        wait("!!document.querySelector('.read-selection')")
        if kind=='md' and width==360:
            wait("""(()=>{
              const buttons=['.doc-comment-trigger','.document-quote-button','.read-selection']
                .map(s=>document.querySelector(s+':not([hidden])'));
              return buttons.every((el,i)=>{
                if(!el)return false;
                const r=el.getBoundingClientRect(), prev=buttons[i-1]?.getBoundingClientRect();
                return r.width>=44&&el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))
                  &&(!prev||Math.abs(prev.top-r.top)<2&&r.left>=prev.right&&r.left-prev.right<=6);
              });
            })()""",2)
        elif kind in ('pdf','docx','pptx'):
            wait("""(()=>{const b=document.querySelector('.read-selection').getBoundingClientRect();
                return [...document.querySelectorAll('.doc-comment-trigger:not([hidden])')].some(el=>{
                  const r=el.getBoundingClientRect();return Math.abs(r.top-b.top)<2&&Math.abs(b.left-r.right)<=6
                })})()""",2)
        assert js('spoken.length') == 0
        tap(client, js, '.read-selection')
        wait('spoken.length')
        assert js('spoken.length===1&&spoken[0].length===1&&spoken[0][0]===expected')
        assert js("getComputedStyle(document.querySelector('.reader-input-bar')).visibility==='hidden'")
        assert js("""[...document.querySelectorAll('.read-bar > button')].every(b=>{
          const r=b.getBoundingClientRect();
          return r.width>=44&&r.height>=44&&b.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))
        })""")
        if width in (360,412):
            assert js("""(()=>{const bar=document.querySelector('.read-bar'),top=bar.getBoundingClientRect().top;
              const box=document.querySelector('.pdf-viewer-scroll')||document.querySelector('.conversation-preview-body');
              const spacer=document.createElement('div');spacer.style.height='1200px';spacer.style.flex='none';
              box.append(spacer);box.scrollTop=100;
              const stable=box.scrollTop>0&&bar.offsetHeight===62&&bar.getBoundingClientRect().top===top;
              box.scrollTop=0;spacer.remove();return stable&&!bar.innerText.includes('Character')})()""")
            js("""document.documentElement.dataset.uiUpdate='1';
              const strip=document.createElement('div');strip.className='ui-update-bar';
              strip.innerHTML='<span>Update available</span><button class="ui-update-reload">Reload</button>';
              document.querySelector('#terminal-sheet').append(strip)""")
            assert js("document.querySelector('.ui-update-bar').getBoundingClientRect().bottom<=document.querySelector('.read-bar').getBoundingClientRect().top")
        js("Object.defineProperty(document,'hidden',{value:true,configurable:true});document.dispatchEvent(new Event('visibilitychange'))")
        assert js('!pauses.at(-1)')
        assert js("navigator.mediaSession.metadata.title===" + json.dumps("report."+kind))
        assert js("!OrreryReading.state.duration")
        js("navigator.mediaDevices.dispatchEvent(new Event('devicechange'))")
        assert js('pauses.at(-1)')
        if width==768:
            # Hold an unchanged response until the second foreground notification.
            js("""const beforeCheck=window.fetch;
              window.fetch=(url,...args)=>String(url).includes('conversation/preview')?
                new Promise(resolve=>window.finishCheck=()=>resolve(Response.json({ok:true,text:'# Reading notes\\n\\nFirst sentence.\\n\\nSecond sentence.'}))):
                beforeCheck(url,...args)""")
        js("delete document.hidden;document.dispatchEvent(new Event('visibilitychange'))")
        if width==768:
            wait("!!window.finishCheck")
        # The fixture has no terminal targets. Its error row moves the preview on resume.
        wait("!!document.querySelector('.terminal-message')?.textContent")
        tap(client,js,'.read-bar [title=Resume]')
        assert not js('pauses.at(-1)')
        js("navigator.mediaDevices.dispatchEvent(new Event('devicechange'))")
        assert js('pauses.at(-1)')
        if width in (360,412):
            wait("!!document.querySelector('.doc-comment-badge')")
            tap(client,js,'.doc-comment-badge')
            wait("!!document.querySelector('.doc-comment-sheet-backdrop')")
            if width==360:
                wait("!!document.querySelector('.doc-comment-card')")
            js('OrreryMobileConversation.dismissPreview()')
            wait("!document.querySelector('.doc-comment-sheet-backdrop')")
            if width==360:
                tap(client,js,'.doc-comment-tag')
                wait("!!document.querySelector('.doc-comment-popover:not([hidden])')")
                js('OrreryMobileConversation.dismissPreview()')
        if width==768:
            js("""const baseFetch=window.fetch;
              window.fetch=(url,...options)=>String(url).includes('conversation/preview')?
                Promise.resolve(Response.json({ok:true,kind:'text',document_path:'report.md',text:'Changed'})):baseFetch(url,...options);
              document.dispatchEvent(new Event('visibilitychange'));finishCheck()""")
            wait("document.querySelector('.conversation-preview-markdown').textContent.includes('Changed')")
            wait("document.querySelector('.conversation-preview-status').textContent.includes('file changed')")
        elif width==844:
            js("OrreryMobileTerminal.open('OtherAgent')")
        else:
            tap(client,js,'.conversation-preview-close')
        wait('window.stopped')


@pytest.mark.parametrize('same', [True, False])
def test_relay_restart_rechecks_shown_file(same):
    with document('docx',(412,915),False) as (client,js,wait):
        tap(client,js,'.conversation-preview-close')
        js("""(()=>{const prior=window.fetch;
          window.opened=[];
          window.fetch=async(url,opts)=>{
            const path=String(url);
            if(path.includes('conversation/preview?')){
              const ref=new URL(path,location.href).searchParams.get('ref');
              opened.push(ref);
              if(ref!=='c'.repeat(32))return new Response('{}',{status:410});
              return prior(path.replace(ref,'b'.repeat(32)),opts);
            }
            const res=await prior(url,opts);
            if(!path.includes('/view/conversation?'))return res;
            const page=await res.json(), event=page.events[0];
            event.files[0].ref='c'.repeat(32);
            if(!"""+json.dumps(same)+""")event.id='other';
            return Response.json(page);
          };
        })()""")
        tap(client,js,'.conversation-chip')
        if same:
            wait("!!document.querySelector('.pdf-text-span')")
            assert js("opened")==['b'*32,'c'*32]
        else:
            wait("document.querySelector('.conversation-preview-status')?.textContent.includes('expired')")
            assert js("opened")==['b'*32]


def test_pdf_selection_tracks_ink():
    from test_mobile_pdf_viewer_browser import make_text_pdf
    # Separate words by more than the gaps within a word on substitute fonts.
    pdf=make_text_pdf(1,title_prefix='O  Amount1234  O  Amount1234  O  ')
    with document('pdf', (412,915), False, pdf) as (_,js,wait):
        # Compare the selectable letter centres with ink on the actual PDF canvas.
        offsets=js("""(()=>{
          const canvas=document.querySelector('.pdf-page canvas'), scale=canvas.width/595;
          const image=canvas.getContext('2d').getImageData(0,Math.round(76*scale),canvas.width,Math.round(24*scale));
          const runs=[];
          for(let x=0;x<image.width;x++)for(let y=0;y<image.height;y++){
            if(image.data[4*(y*image.width+x)]>=80)continue;
            if(!runs.length||x-runs.at(-1)[1]>10*scale)runs.push([x,x]);
            runs.at(-1)[1]=x;break;
          }
          const rect=canvas.getBoundingClientRect(), node=document.querySelector('.pdf-text-span').firstChild;
          return [...node.data.matchAll(/O/g)].map(({index},i)=>{
            const r=new Range();r.setStart(node,index);r.setEnd(node,index+1);
            const box=r.getBoundingClientRect(), [a,b]=runs[2*i];
            const pixel=rect.width/image.width;
            return [box.x+box.width/2-rect.x-(a+b+1)/2*pixel,(b-a+1)*pixel];
          });
        })()""")
        # Each selection centre must lie within the painted letter, even with a substitute font.
        print('Selection offsets in CSS px',[(round(x,1),round(w,1)) for x,w in offsets])
        assert len(offsets)==3 and all(abs(x)<min(4,w/2) for x,w in offsets)


@pytest.mark.parametrize('kind,status', [(k,s) for k in ('pdf','docx','pptx') for s in (400,410)]+[('docx','restart')])
def test_pdf_saved_words(kind, status, monkeypatch):
    import test_mobile_pdf_viewer_browser as reader
    from test_mobile_pdf_viewer_browser import make_text_pdf
    bridge = os.getenv('ORRERY_GRAPH_EFFECTS_BRIDGE_ROOT')
    if not bridge:
        pytest.skip('needs the paired cockpit bridge')
    assets=reader.static_assets
    monkeypatch.setattr(reader, 'static_assets', lambda root: {**assets(root),
        '/view/conversation/document-changes.js': (Path(bridge)/'conversation_document_changes.js','text/javascript')})
    pages=120 if kind=='pdf' else 4
    media={}
    with document(kind, (412,915), False, make_text_pdf(pages, title_prefix='Amount 12'), media=media) as (client,js,wait):
        tap(client,js,'.pdf-viewer-zoom button[aria-label="Zoom in"]')
        js("""window.scrollPdf=()=>document.querySelector('.pdf-viewer-scroll');
          window.placePdf=()=>[scrollPdf().scrollLeft,scrollPdf().scrollTop,document.querySelector('.pdf-viewer').dataset.zoom];
          scrollPdf().scrollTo(29,820)""")
        wait("""document.querySelector('.pdf-viewer').dataset.page==='2' &&
          document.querySelector('.pdf-page[data-page="2"] .pdf-text-span')""")
        before=js("placePdf()")
        media['a'*32]['data']=make_text_pdf(pages,title_prefix='Amount 45')
        media['preview']['media_ref']='c'*32
        if status=='restart':
            state=media['state']
            state['previews']['d'*32]=state['previews'].pop('b'*32)
            state['events_by_agent']['SampleAgent'][0]['files'][0]['ref']='d'*32
            status=410
        js(f'window.headStatus={status}')
        js("""(()=>{const prior=window.fetch;
          window.oldViewer=document.querySelector('.pdf-viewer');
          window.fetch=(url,opts)=>opts?.method==='HEAD'&&String(url).includes('document-media')?
           Promise.resolve(new Response(null,{status:headStatus})):String(url).includes('conversation/preview?')&&!window.releasePreview?
           new Promise(resolve=>{window.releasePreview=()=>resolve(prior(url,opts))}):prior(url,opts);
          document.querySelector('.conversation-preview').look?.();
        })()""")
        wait("!!window.releasePreview")
        assert js("oldViewer.isConnected && oldViewer.getClientRects().length>0")
        js("releasePreview()")
        wait("""[...CSS.highlights.get('pdf-changed')||[]].some(r=>r.toString()==='45' &&
           r.startContainer.parentElement.closest('.pdf-page').dataset.page==='2')""")
        assert js('placePdf()') == before
        js("window.oldText=document.querySelector('.pdf-page[data-page=\\\"2\\\"] .pdf-text-span')")
        tap(client,js,'.pdf-viewer-zoom button[aria-label="Zoom in"]')
        wait("!oldText.isConnected")
        assert js("""CSS.highlights.get('pdf-changed').size<=12 &&
          [...CSS.highlights.get('pdf-changed')].every(r=>r.toString()==='45')""")
        tap(client,js,'.pdf-viewer-scroll')
        wait("!CSS.highlights.has('pdf-changed')")


@pytest.mark.parametrize('failure', ['different-path','missing-media'])
def test_pdf_expired_keeps_original(failure):
    media={}
    with document('docx', (412,915), False, media=media) as (_,js,wait):
        if failure=='different-path':
            media['preview']['document_path']='/other/report.docx'
        else:
            media['preview']['media_ref']='e'*32
        js("""(()=>{const prior=window.fetch;
          window.originalPage=document.querySelector('.pdf-viewer');
          window.fetch=(url,opts)=>opts?.method==='HEAD'?Promise.resolve(new Response(null,{status:410})):prior(url,opts);
          document.querySelector('.conversation-preview').look();
        })()""")
        wait("document.querySelector('.conversation-preview-status').textContent.includes('Could not refresh')")
        assert js("originalPage.isConnected && readPaths.filter(p=>p.includes('conversation/preview?')).length===2")


def test_late_comment_badge_keeps_read_button_under_finger(monkeypatch):
    ready = threading.Event()
    read = Path.read_bytes

    def delayed(path):
        if path.name == 'conversation_doc_comments.js':
            ready.wait(10)
        return read(path)

    monkeypatch.setattr(Path, 'read_bytes', delayed)
    with document('md',(412,850),False) as (client,js,wait):
        js("OrreryPdfSpeech.markdownBlocks=()=>[{text:'Test'}]")
        assert js("document.querySelector('.doc-comment-badge').disabled")
        x,y = js("""(()=>{const r=document.querySelector('.read-document').getBoundingClientRect();
          return [r.x+r.width/2,r.y+r.height/2]})()""")
        ready.set()
        wait("!document.querySelector('.doc-comment-badge').disabled")
        for kind in ('mousePressed','mouseReleased'):
            client.call('Input.dispatchMouseEvent',type=kind,x=x,y=y,button='left',clickCount=1)
        assert js("!!document.querySelector('.read-bar')")
        wait("spoken.length===1")


@pytest.mark.parametrize('pause_ms',[0,3000])
def test_hidden_reading_follows_progress_and_releases_controls(pause_ms):
    with document('md',(412,850),False) as (client,js,wait):
        js("""window.handlers={};
          navigator.mediaSession.setActionHandler=(key,fn)=>handlers[key]=fn;
          Object.assign(OrreryPdfSpeech,{
            markdownBlocks:()=>[],textViewer:()=>({mark:clip=>window.marked=clip?.page,pageCount:()=>window.pages}),
            controls:()=>({first:document.createElement('button'),voice:document.createElement('button'),
              scientist:'Curie',open(){return 'Curie'},update(){},close(){}}),
            makePlayer:()=>{
              const state={clip:{page:1},paused:false};
              return {newRun(){},step:n=>window.step=n,seekBy:n=>{window.seek=n;return true},
                listen(fn){window.advance=change=>{Object.assign(state,change);fn()}},
                setPaused:paused=>advance({paused}),complete(){advance({})},
                stop(){window.stopped=true},state:()=>state}
            },
            read:async()=>({status:'done'})
          })""")
        tap(client,js,'.read-document')
        wait("window.marked===1")
        assert js("OrreryReading.state.title==='report.md'")
        assert js("navigator.mediaSession.metadata.artist==='Curie'&&navigator.mediaSession.metadata.artwork.length===1")
        js("handlers.seekbackward();handlers.nexttrack()")
        assert js("seek===-10&&step===1")
        js("document.documentElement.dataset.demo='on'")
        assert js("navigator.mediaSession.metadata.title==='report.md' && OrreryReading.state.artist==='Curie'")
        assert js("navigator.mediaSession.metadata.artwork[0].src.endsWith('/Curie.png')")
        js("OrreryReading.actions.seekforward();handlers.previoustrack()")
        assert js("seek===10&&step===-1")
        tap(client,js,'.reading-more')
        for label,seconds in [('Back',-10),('Forward',10),('Back',-10)]:
            tap(client,js,f'.reading-actions [title="{label} 10 seconds"]')
            assert js(f"seek==={seconds}&&!!document.querySelector('.reading-actions:popover-open')")
        tap(client,js,'.reading-more')
        assert not js("!!document.querySelector('.reading-actions:popover-open')")
        js("document.documentElement.dataset.demo='off'")
        wait("navigator.mediaSession.metadata.title==='report.md'")
        js("""Object.defineProperty(document,'hidden',{value:true,configurable:true});
          document.dispatchEvent(new Event('visibilitychange'));window.pages=360;advance({clip:{page:2}})""")
        assert js("OrreryReading.state.title==='report.md'&&navigator.mediaSession.metadata.artist==='Curie · 2 / 360'")
        assert js("marked===1&&!!document.querySelector('.read-bar[data-reading]')")
        js("handlers.pause()")
        assert js("!document.querySelector('.read-bar[data-reading]')")
        js(f"""(()=>{{const now=Date.now;Date.now=()=>now()+{pause_ms};
          try{{handlers.play();delete document.hidden;document.dispatchEvent(new Event('visibilitychange'))}}
          finally{{Date.now=now}}}})()""")
        assert js("marked===2&&navigator.mediaSession.playbackState==='playing'")
        js("advance({ended:true,paused:true})")
        assert js("window.stopped&&!Object.values(handlers).some(Boolean)&&!window.OrreryReading&&!navigator.mediaSession.metadata")
        assert js("!document.querySelector('.read-bar[data-reading]')")
        # This fixture has no terminal targets. Its warning moves the bar on return.
        wait("!!document.querySelector('.terminal-message')?.textContent")
        tap(client,js,'.read-bar [title=Resume]')
        wait("window.marked===1")
        js("handlers.stop()")
        wait("!document.querySelector('.read-bar')")


def test_mobile_pdf_slider_keeps_scale_and_pause():
    with document('pdf',(412,850),False) as (client,js,wait):
        js("""Object.assign(OrreryPdfSpeech,{
          makePlayer(){
            const s={paused:false,time:0,rate:1};
            return {newRun({hold}={}){s.clip=null;s.paused=!!hold;window.tick?.({})},
              state:()=>s,listen(fn){window.tick=v=>{Object.assign(s,v);fn()}},
              setPaused:p=>tick({paused:p}),seekPage:()=>false,stop(){}}
          },
          read:async({start,viewer,timeline})=>{
            window.target=start;
            if(start.fraction!=null)return new Promise(()=>{});
            if(timeline)tick({clip:{page:1,part:{begin:0,end:.5,ink:100},duration:5}});
            return new Promise(()=>{});
          }
        })""")
        tap(client,js,'.read-document')
        wait('window.OrreryReading?.state?.duration>0')
        assert js("!OrreryReading.state.artist.includes('left')")
        js("""window.scale=OrreryReading.state.duration;
          tick({clip:{page:1,part:{begin:.5,end:1,ink:100},duration:20}})""")
        assert js("OrreryReading.state.duration===scale&&OrreryReading.motion.ms===scale/4")
        assert js("OrreryReading.state.artist.endsWith('min left')")
        js("document.documentElement.dataset.demo='on'")
        assert js("OrreryReading.state.title==='report.pdf'")
        js("OrreryReading.actions.pause();OrreryReading.seek(1)")
        assert js("target.page===2&&target.fraction===1&&OrreryReading.state.paused&&OrreryReading.motion.waiting")
        assert js("OrreryReading.state.artist.includes('Preparing p.')")
        js("OrreryReading.seek(0)")
        assert js("target.page===1&&target.fraction===0&&OrreryReading.motion.ms===0")


@pytest.mark.parametrize('failure,paused',[('empty',True),('failed',False),('speech_failed',False),('changed',False)])
def test_seek_failure_returns_once_unless_document_changed(failure,paused):
    with document('pdf',(412,850),False) as (client,js,wait):
        js("""window.starts=[];
          Object.assign(OrreryPdfSpeech,{
            makePlayer(){
              const s={paused:false};
              return {newRun({hold}={}){s.clip=null;s.paused=!!hold;window.tick?.({})},
                state:()=>s,listen(fn){window.tick=v=>{Object.assign(s,v);fn()}},
                setPaused:p=>tick({paused:p}),seekPage:()=>false,stop(){}}
            },
            read:async({start})=>{
              starts.push([start.page,start.at]);
              if(start.fraction!=null)return {status:window.failure};
              tick({clip:{page:1,from:42,part:{begin:.5,end:1,ink:84},duration:5}});
              return new Promise(()=>{});
            }
          })""")
        tap(client,js,'.read-document')
        wait('window.OrreryReading?.state?.duration>0')
        if paused:
            js("OrreryReading.actions.pause()")
        js(f"window.failure='{failure}';OrreryReading.seek(.8);OrreryReading.seek(1)")
        if failure=='changed':
            assert js("!window.OrreryReading&&starts.length===3")
        else:
            assert js("starts.at(-1)") == [1,42]
            assert js("OrreryReading.state.paused") is paused
            assert js("starts.length===4&&!OrreryReading.motion.waiting")


def test_pdf_figure_axis():
    from test_mobile_pdf_viewer_browser import _build_pdf
    stream = (b'BT /F1 12 Tf 50 780 Td (Introduction) Tj ET\n'
              b'BT /F1 12 Tf 1 0 0.2 1 50 750 Tm (Slanted text.) Tj ET\n'
              b'BT /F1 10 Tf 0 1 -1 0 50 610 Tm (Pressure) Tj ET\n'
              b'BT /F1 12 Tf 50 570 Td (Figure 1) Tj ET\n')
    pdf = _build_pdf([b'<< /Type /Catalog /Pages 2 0 R >>', b'<< /Type /Pages /Kids [4 0 R] /Count 1 >>',
        b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
        b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R >> >> /Contents 5 0 R >>',
        f'<< /Length {len(stream)} >>\nstream\n'.encode()+stream+b'endstream'])
    with document('pdf',(412,850),False,pdf) as (client,js,wait):
        js("""OrreryPdfSpeech.read=async({viewer})=>{
          const lines=await viewer.lines(1);
          spoken.push(lines.incomplete?[]:lines.map(line=>line.chars.join('')));
          return {status:'done'}
        }""")
        tap(client,js,'.read-document')
        wait('spoken.length')
        assert js('spoken[0]')==['Introduction','Slanted text.','Figure 1']


@pytest.mark.parametrize('kind,remote',[('md',False),('md',True),('pdf',False),('pdf',True)])
def test_whole_document(kind,remote):
    with document(kind,(412,850),remote) as (client,js,wait):
        if player := os.getenv('READ_PLAYER'):
            js(Path(player).read_text())
        else:
            js("""Object.assign(OrreryPdfSpeech,{
              markdownBlocks:doc=>Array.from(doc.querySelectorAll('h1,p'),n=>({text:n.textContent})),
              read:async({viewer})=>{
                if(viewer.blocks)spoken.push(...viewer.blocks.map(b=>b.text));
                else for(let p=1;p<=viewer.pageCount();p++)
                  spoken.push((await viewer.lines(p)).map(l=>l.chars.join('')).join(' '));
                return {status:'done'}
              }})""")
        js("""window.Audio=class extends EventTarget{
          play(){
            if(window.played&&!window.denied){
              window.denied=true;return Promise.reject(new DOMException('gesture required','NotAllowedError'))
            }
            window.played=this.src;window.playingAudio=this
          }pause(){}removeAttribute(){}
        };
        const request=window.fetch;
        window.fetch=async(url,opts)=>{
          if(url==='/voice/pdf/split'){
            const {text}=JSON.parse(opts.body);
            return Response.json({clips:[{text,spans:[[0,text.length]]}]})
          }
          if(url==='/voice/pdf/say'){
            spoken.push(JSON.parse(opts.body).text);
            const wav=new DataView(new ArrayBuffer(16044));
            wav.setUint32(8,0x57415645);wav.setUint16(22,1,true);wav.setUint32(24,8000,true);
            wav.setUint16(34,16,true);wav.setUint32(36,0x64617461);wav.setUint32(40,16000,true);
            return new Response(wav.buffer)
          }
          return request(url,opts)
        }""")
        assert '/read_aloud.js' not in js('readPaths')
        tap(client,js,'.read-document')
        wait('spoken.length>=2')
        if kind=='md':
            wait('spoken.length===3')
            assert js('spoken') == ['Reading notes','First sentence.','Second sentence.']
        else:
            assert '1' in js('spoken[0]') and '2' in js('spoken[1]')
        if player:
            wait("!!document.querySelector('.read-bar [title=Resume]')")
            wait("!!document.querySelector('.conversation-reading-block')")
            if kind=='md':
                assert js("!OrreryReading.state.duration")
            if kind=='pdf':
                assert js("!!document.querySelector('.conversation-preview-head .pdf-viewer-frame')")
                depth=js("history.state.orreryLayer")
                tap(client,js,'[title="PDF zoom"]')
                wait("!!document.querySelector('.pdf-viewer-zoom:popover-open')")
                wait(f"history.state.orreryLayer==={depth+1}")
                tap(client,js,'.pdf-viewer-zoom [title="Zoom in"]')
                assert js("Number(document.querySelector('.pdf-viewer').dataset.zoom)>1")
                js("history.back()")
                wait("!document.querySelector('.pdf-viewer-zoom:popover-open')")
                tap(client,js,'.pdf-viewer-frame')
                assert js("getComputedStyle(document.querySelector('.read-bar')).visibility==='hidden'")
                tap(client,js,'.pdf-viewer-frame')
            js('window.played=null')
            tap(client,js,'.read-bar [title=Resume]')
            assert js("window.played.startsWith('blob:')")
            if kind=='pdf' and player:
                tap(client,js,'.reading-more')
                switch='.reading-actions [role=switch]'
                js('window.beforeSwitch=playingAudio.src')
                for _ in range(2):
                    checked=js(f"document.querySelector('{switch}').checked")
                    tap(client,js,switch)
                    wait(f"document.querySelector('{switch}').checked!=={str(checked).lower()}")
                    assert js("playingAudio.src===beforeSwitch&&!OrreryReading.state.paused")
                tap(client,js,'.reading-more')
                wait(f"history.state.orreryLayer==={depth}")
            if kind=='md':
                assert js("!document.querySelector('.reading-margins')")
            depth=js("history.state.orreryLayer")
            tap(client,js,'[title="PDF zoom"]' if kind=='pdf' else '.reading-more')
            wait(f"history.state.orreryLayer==={depth+1}")
            js("for(let i=0;i<spoken.length;i++)playingAudio.dispatchEvent(new Event('ended'))")
            wait("!!document.querySelector('.read-bar [title=Resume]')")
            wait(f"history.state.orreryLayer==={depth}")
            js("spoken.length=0;window.played=null")
            tap(client,js,'.read-document')
            wait("spoken.length>0&&window.played?.startsWith('blob:')")
            assert js("document.querySelectorAll('.read-bar').length===1")
        if js("!!document.querySelector('.reading-more')"):
            tap(client,js,'.reading-more')
        tap(client,js,'.read-bar [title="Stop reading"]')
        wait("!document.querySelector('.read-bar')")
        assert js("!document.querySelector('.conversation-reading-block')")
