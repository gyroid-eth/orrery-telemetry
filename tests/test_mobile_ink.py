"""Freehand and loop annotations use the normal phone pin review and delivery."""
import base64
import io
import json
import math
import os
import time
from pathlib import Path

from PIL import Image
import pytest

from mobile_reader_browser import cdp_reader, serve_reader, phone
from test_mobile_pdf_viewer_browser import make_text_pdf
from test_mobile_show_files_browser import shown


def test_wheel_sound_setting_and_reading(phone):
    _, js, wait, _ = phone
    js("""OrreryMobileTerminal.close();window.openSettings=()=>{
          document.querySelector('#home-more').click();document.querySelector('[data-home=settings]').click();document.querySelector('[data-page=pen]').click();
        };
        window.soundButton=document.querySelector('[data-home=sound]');
        window.soundValue=()=>[soundButton.querySelector('small').textContent,localStorage.getItem('orrery.pen.sound')];
        openSettings()""")
    wait("soundButton.offsetWidth>0")
    assert js("soundValue()")==['On',None]
    js("""window.addEventListener('storage',e=>{if(e.key==='orrery.pen.sound')window.penValue=e.newValue});
        soundButton.click();document.querySelector('#home-shade').click();openSettings()""")
    assert js("window.penValue")=='0'
    assert js("soundValue()")==['Off','0']
    js("""window.getStored=Storage.prototype.getItem;
        Storage.prototype.getItem=function(key){
          if(key==='orrery.pen.sound')throw new Error('unavailable');
          return getStored.call(this,key);
        };
        document.querySelector('#home-shade').click();openSettings()""")
    assert js("soundButton.disabled")
    js("Storage.prototype.getItem=getStored;document.querySelector('#home-shade').click();openSettings()")
    assert js("!soundButton.disabled && soundValue()[0]==='Off'")
    js("soundButton.click()")
    assert js("soundValue()")==['On','1']
    js("document.querySelector('#home-shade').click();OrreryMobileTerminal.open('SampleAgent')")
    wait("!!document.querySelector('[data-id=question] .conversation-text')")
    js("""
        getSelection().selectAllChildren(document.querySelector('[data-id=question] .conversation-text'))""")
    wait("!!document.querySelector('.read-selection')")
    js("""window.OrreryPdfSpeech={
        SPEEDS:[1],textViewer:b=>b,
        makePlayer:()=>({newRun(){},listen(fn){this.update=fn},stop(){},
            complete(){this.ended=true;this.update()},state(){return {ended:this.ended}}}),
        read:()=>new Promise(resolve=>window.finishReading=status=>resolve({status}))
    };document.querySelector('.read-selection').click()""")
    wait("!!window.OrreryReading")
    assert js("readerAudioBusy()")
    js("finishReading('done')")
    wait("document.querySelector('.read-bar')?.textContent.includes('Reading finished.')")
    assert not js("readerAudioBusy()")
    js("document.querySelector('.read-bar > button').click()")
    wait("!!window.OrreryReading")
    assert js("readerAudioBusy()")
    js("finishReading('failed')")
    wait("document.querySelector('.read-bar')?.textContent.includes('Reading stopped.')")
    assert not js("readerAudioBusy()")
    js("""document.querySelector('[title="Stop reading"]').click()""")
    assert not js("readerAudioBusy()")


def settled(wait):
    wait("""(()=>{const w=document.querySelector('.conversation-ink:not([hidden]) .ink-wheel');
        return !!w && w.closest('.conversation-ink').clientWidth>200
            && !w.classList.contains('pw-glide') && !w.getAnimations({subtree:true}).length})()""")


def take(js, wait, tap, tool=None):
    """Open the pen wheel, pick a tool and fold the wheel out of the way."""
    settled(wait)
    if js("document.querySelector('.ink-wheel').classList.contains('pw-shut')"):
        tap('[data-ink=bead]')
        settled(wait)
    held = "document.querySelector('.ink-wheel .pw-tool[aria-pressed=true]').dataset.ink"
    if tool and js(held) != tool:
        tap(f'[data-ink={tool}]')
        settled(wait)
    tap(f'[data-ink={js(held)}]')
    settled(wait)


def dials_take_a_finger(client, js, wait, tap):
    """The arc and the bead of each dial sit next to the tools of the wheel."""
    settled(wait)
    tap('[data-ink=bead]')
    settled(wait)
    middle = "(()=>{const r=document.querySelector('.ink-wheel').getBoundingClientRect();return [r.x,r.y]})()"
    held = "document.querySelector('.pw-tool[aria-pressed=true]').dataset.ink"
    home, tool = js(middle), js(held)
    for dial, centre, top in (('width', -60, 30), ('opacity', 60, 100), ('smoothing', 180, 100)):
        def touch(*angles):
            for i, a in enumerate(angles):  # as wide as a finger, so Chrome looks for a button around it
                client.call('Input.dispatchTouchEvent', type='touchMove' if i else 'touchStart', touchPoints=[dict(
                    x=home[0]+57*math.sin(math.radians(centre+a)), y=home[1]-57*math.cos(math.radians(centre+a)), radiusX=14, radiusY=14)])
            client.call('Input.dispatchTouchEvent', type='touchEnd', touchPoints=[])
            settled(wait)
            return js(f"+document.querySelector('[data-ink={dial}]').getAttribute('aria-valuenow')")
        few, some, many = touch(-40), touch(0), touch(40)
        assert few < some < many, dial
        assert abs(touch(*range(40, -41, -5)) - few) <= (1 if dial == 'width' else 5), dial
        assert touch(*range(-40, 61, 5)) == top, dial
        assert js(held) == tool and js(middle) == home


@pytest.mark.parametrize('kind,width', [
    ('image',374), ('refresh',820), ('slides',390), ('legacy',820), ('old-cockpit',390), ('html',390),
    *((kind,width) for kind in ('image','pdf','md') for width in (390,820,1180)),
])
def test_annotated_page(kind, width):
    cdp = os.getenv('ORRERY_CDP_URL')
    if not cdp or not os.getenv('VISUAL_BRIDGE'):
        pytest.skip('ORRERY_CDP_URL and VISUAL_BRIDGE required')
    with serve_reader() as (origin, state):
        shown(state)
        state['visual_assets']={'/view/visual/conversation_ink.js':(Path(os.environ['VISUAL_BRIDGE'])/'conversation_ink.js').read_bytes()}
        state['events'][-1]['id'] = 'question'
        identity = dict(mail_instance_id='12345678-1234-1234-1234-123456789abc', mail_agent_id=42)
        state.update(block_quota=True, images=True, files=True, live_identity=identity,
                     crop=dict(ok=True, kind='image-crop', image_version='a'*64,
                               orig_width=640, orig_height=320, data=state['file_preview']['data']))
        state['file_preview'].update(image_version='a'*64, orig_width=640, orig_height=320, document_path='/work/chart.png')
        document = kind in ('html','md')
        if document:
            label = 'sample.' + kind
            state['visual_assets']['/view/conversation/html.js'] = (Path(os.environ['VISUAL_BRIDGE'])/'conversation_html.js').read_bytes()
            state['events'][1]['files'] = [dict(label=label,kind='file',ref='b'*32,format=kind)]
            state['file_preview'] = dict(ok=True,kind='html' if kind=='html' else 'text',label=label,
                document_path='/work/'+label,text='<section><h1>Map</h1><p>Scale</p></section>' if kind=='html' else '# Map\n\nScale')
        elif kind != 'image':
            label='slides.pptx' if kind=='slides' else 'paper.pdf'
            state['pdf_bytes']=make_text_pdf(2)
            state['events'][1]['files']=[dict(label=label,kind='file',ref='b'*32)]
            state['file_preview']=dict(ok=True,kind='pdf',mime='application/pdf',media_ref='a'*32,
                                       label=label,document_path='/work/'+label)
        check_tools = kind in ('image','pdf','md') and width in (390,820,1180)
        if check_tools:
            # Exercise the real terminal, recipient checks and draft routing without a microphone.
            state['provider'] = {'image':('codex','claude'), 'pdf':('antigravity','dsh'),
                                 'md':('hermes','codex')}[kind][width == 820]
            voice = Path(__file__).parents[1] / 'dashboard/mobile/reader_voice.js'
            state['visual_assets']['/reader_voice.js'] = voice.read_bytes() + b"""
              const createVoice=OrreryReaderVoice.create;
              OrreryReaderVoice.create=reader=>{
                const voice=createVoice(reader),start=voice.startDictation;
                voice.startDictation=()=>{
                  if(!window.simulateSpeech)return start();
                  if(!reader.target()||!reader.ready())throw Error('Missing voice target');
                  reader.onDictationStatus('Ready');
                  window.speak=()=>{reader.draft('Spoken');reader.onDictationStatus('Finished');reader.onDictationEnd()};
                };
                return voice;
              };"""
        for client, js, wait, _ in cdp_reader(cdp, origin, (width, 1180 if width == 820 else 820 if width == 1180 else 844), state):
            client.call('Emulation.setTouchEmulationEnabled', enabled=True)
            client.call('Emulation.setUserAgentOverride',userAgent='Mozilla/5.0 (iPad) AppleWebKit/605.1.15')
            js("OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent',"+json.dumps(identity)+")")
            wait("document.querySelector('#terminal-image-add')?.disabled===false")

            def rect(selector):
                q='document.querySelector('+json.dumps(selector)+')'
                wait("!!"+q+"?.offsetWidth",12)
                js("new Promise(r=>setTimeout(r,120))")
                return js(q+".getBoundingClientRect().toJSON()")

            def gesture(points, interval=0):
                end=time.time()
                for i,(x,y) in enumerate(points):
                    client.call('Input.dispatchTouchEvent',type='touchStart' if i==0 else 'touchMove',
                                touchPoints=[dict(x=x,y=y)],
                                timestamp=end-(len(points)-i)*interval if interval else time.time())
                client.call('Input.dispatchTouchEvent',type='touchEnd',touchPoints=[],
                            timestamp=end if interval else time.time())

            def tap(selector):
                r=rect(selector)
                x,y=r['x']+r['width']/2,r['y']+r['height']/2
                assert js(f"!!document.elementFromPoint({x},{y})?.closest({json.dumps(selector)})"),selector
                gesture([(x,y)])

            if kind == 'legacy':
                js("OrreryMobileTerminal.pinKey=()=>''")
                js("const f=document.querySelector('#terminal-text');f.value='Keep this';f.dispatchEvent(new Event('input'))")
            tap('.conversation-thumbnail' if kind=='image' else '.conversation-chip')
            tap('.conversation-preview-frame:not(:disabled)' if kind=='image' or document else '.pdf-viewer-frame:not(:disabled)')
            if kind == 'image':
                dials_take_a_finger(client, js, wait, tap)
            take(js, wait, tap)
            r=rect('.conversation-ink-layer.drawing')
            x,y,w,h=r['x'],r['y'],r['width'],min(440,r['height'])
            # A 60 ms flick must not swallow the next tap, even on a slow renderer.
            gesture([(x+(.2+i*.072)*w,y+.38*h) for i in range(6)],interval=.010)
            if check_tools:
                tap('.doc-comment-badge')
                assert js('''(()=>{const b=document.querySelector('.doc-comment-sheet-backdrop');
                    const p=b.closest('.conversation-preview').getBoundingClientRect(),r=b.getBoundingClientRect();
                    return r.left>=p.left&&r.right<=p.right&&r.top>=p.top&&r.bottom<=p.bottom})()''')
                tap('.doc-comment-edit')
                assert js("""[...document.querySelectorAll('.doc-comment-sheet .doc-comment-ico')]
                    .filter(b=>b.offsetWidth).map(b=>b.title)""") == ['Dictation', 'Attach photo or file']
                js("document.documentElement.dataset.workspaceComposer='collapsed'")
                assert js("""[...document.querySelectorAll('.doc-comment-sheet-head h3,.doc-comment-sheet-head small')]
                    .every(e=>e.getBoundingClientRect().left>=12 && e.getBoundingClientRect().right<=innerWidth-12)""")
                tap('.doc-comment-sheet [title="Dictation"]')
                wait("document.querySelector('.doc-comment-sheet').innerText.includes('Microphone requires HTTPS')")
                js("window.simulateSpeech=true")
                tap('.doc-comment-sheet [title="Dictation"]')
                wait("typeof speak==='function'")
                js("speak()")
                assert js("JSON.parse(localStorage.getItem(OrreryMobileTerminal.pinKey())).notes[0].comment") == 'Spoken'
                js("const edit=document.querySelector('.doc-comment-edit');edit.value='';edit.dispatchEvent(new Event('input'))")
                js("delete document.documentElement.dataset.workspaceComposer")
                tap('.doc-comment-sheet [title="Close"]')
            if document:
                assert js("document.querySelector('.ink-still img').naturalWidth") > 0
            if kind != 'legacy':
                take(js, wait, tap, 'Loop')
                gesture([(x+w*(.5+.13*math.cos(t/5)),y+h*(.65+.14*math.sin(t/5))) for t in range(33)])
                wait("document.activeElement?.classList.contains('doc-comment-input')")
                if check_tools:
                    tap('.doc-comment-popover [title="Dictation"]')
                    wait("document.querySelector('.doc-comment-popover .doc-comment-voice-pill')?.offsetWidth>0")
                    assert js('''(()=>{
                      const pop=document.querySelector('.doc-comment-popover');
                      const p=pop.closest('.conversation-preview').getBoundingClientRect();
                      return [pop,...pop.querySelectorAll('.doc-comment-voice-pill,textarea,button:not([hidden])')].every(el=>{
                        const r=el.getBoundingClientRect();
                        return r.width>0&&r.height>0&&r.left>=p.left&&r.right<=p.right&&r.top>=p.top&&r.bottom<=p.bottom
                          &&el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));
                      });
                    })()''')
                    js("speak();document.querySelector('.doc-comment-input').select()")
                client.call('Input.insertText', text='Check dimensions')
                wait("!!document.querySelector('.conversation-ink-layer button')")
                if kind == 'pdf':
                    js("document.querySelector('.doc-comment-close-x').click()")
                    take(js, wait, tap, 'Loop')
                    gesture([(x+.2*w,y+.2*h),(x+.6*w,y+.2*h)])
                    js("document.querySelector('.conversation-ink-layer button').click()")
                    wait("document.activeElement?.classList.contains('doc-comment-input')")
                    js("document.activeElement.select()")
                    client.call('Input.insertText', text='Check dimensions!')
                    js("document.querySelector('.doc-comment-close-x').click()")
                    settled(wait)
                    tap('[data-ink=bead]')
                    settled(wait)
                    tap('[data-ink=Undo]')
                    assert js("""JSON.parse(localStorage.getItem(OrreryMobileTerminal.pinKey()))
                        .notes[0].ink.items.map(a=>a.note)""") == ['', 'Check dimensions!']
                # Let the mobile tap suppression interval after the drag expire.
                js("new Promise(resolve=>setTimeout(resolve,350))")
            if kind == 'legacy':
                js("new Promise(resolve=>setTimeout(resolve,350))")
                js("document.querySelector('.doc-comment-badge').click()")
                js("""const back=document.querySelector('.doc-comment-sheet .doc-comment-act.is-primary');
                    back.click();
                    const note=document.querySelector('.doc-comment-edit');
                    note.value='Latest change';note.dispatchEvent(new Event('input'))""")
                wait("!back.disabled && !!document.querySelector('.doc-comment-sheet > .doc-comment-status')?.textContent")
                assert not js("!!document.querySelector('.reader-reference-card')")
                assert not any(op in ('prepare','commit') for op,_ in state['calls'])
                js("document.querySelector('.doc-comment-sheet .doc-comment-act.is-primary').click()")
                wait("!!document.querySelector('.reader-reference-card') && !document.querySelector('#terminal-review').disabled")
                assert js("document.querySelector('#terminal-text').value") == 'Keep this'
                assert not any(op in ('prepare','commit') for op,_ in state['calls'])
                tap('#terminal-review')
                wait("!!document.querySelector('.reader-receipt.accepted')")
                assert sum(op=='commit' for op,_ in state['calls'])==1
                assert 'Keep this' in state['draft'] and 'Latest change' in state['draft']
                assert not js("document.body.innerText.includes('Reopen the annotated file.')")
            else:
                tap('.conversation-preview-close')
            if kind in ('refresh', 'slides'):
                # Another written page hasn't been touched since the media grant expired.
                js("""(()=>{const key=OrreryMobileTerminal.pinKey(),batch=JSON.parse(localStorage.getItem(key))
                    const second=structuredClone(batch.notes[0])
                    second.id+='-2';second.page=second.ink.page=2;second.heading='Ink · 2'
                    second.text='Annotated page 2';batch.notes.push(second)
                    localStorage.setItem(key,JSON.stringify(batch))})()""")
                state['file_preview']['media_ref']='c'*32
                tap('.conversation-chip')
                wait("!!document.querySelector('.conversation-ink-layer canvas')")
                tap('.conversation-preview-close')
                assert js("JSON.parse(localStorage.getItem(OrreryMobileTerminal.pinKey())).notes.map(n=>n.ink.media)") == ['c'*32]*2
                js("""(()=>{const orig=window.fetch;window.pdfRequests=[]
                    window.fetch=(input,...args)=>{
                      if(String(input).includes('document-media'))pdfRequests.push(String(input))
                      return orig(input,...args)}})()""")
            if kind == 'legacy':
                assert '.orrery-input-images/' in state['draft']
                assert any(op=='commit' for op,_ in state['calls'])
                return
            expected = 2 if kind in ('refresh', 'slides') else 1
            wait(f"document.querySelectorAll('.pin-line').length==={expected}")
            if kind == 'old-cockpit':
                js("window.OrreryInk={...window.OrreryInk,claim:undefined}")

                def set_uid(value):
                    js("""(()=>{const key=OrreryMobileTerminal.pinKey(),batch=JSON.parse(localStorage.getItem(key))
                        window.previousCard=document.querySelector('.pin-card')
                        batch.notes[0].ink.items[0].uid="""+value+"""
                        localStorage.setItem(key,JSON.stringify(batch))
                        window.dispatchEvent(new StorageEvent('storage',{key}))})()""")
                    wait("!previousCard.isConnected && !!document.querySelector('.pin-line')")

                set_uid("'a'.repeat(32)")
                tap('#terminal-review')
                wait("document.body.innerText.includes('Update Cockpit to send shared ink.')")
                assert not any(op in ('prepare','commit','queue') for op,_ in state['calls'])
                set_uid("undefined")  # The same local draft now follows the normal send assertions below.
            if document:
                saved="JSON.parse(localStorage.getItem(OrreryMobileTerminal.pinKey())).notes[0].ink.shot.png"
                wait("document.querySelector('.pin-preview img')?.naturalWidth>0")
                assert js("document.querySelector('.pin-text').placeholder")=='#1 Check dimensions'
                original=js(saved)
                js("document.querySelector('.pin-number').click()")
                wait("!!document.querySelector('.ink-still .conversation-ink-layer button')")
                js("""window.OrreryDemo={...window.OrreryDemo,on:true,project:text=>({text,ranges:[]})};
                    document.documentElement.dataset.demo='on'""")
                masked="getComputedStyle(document.querySelector('.ink-still img')).opacity==='0'"
                assert js("!document.querySelector('.ink-paper').hidden && "+masked)
                for selector in ('.pin-preview img','.pin-mini img'):
                    assert js(f"getComputedStyle(document.querySelector('{selector}')).opacity==='0'")
                tap('.conversation-preview-close')
                js("document.querySelector('.pin-number').click()")
                wait("!!document.querySelector('.conversation-ink:not([hidden])')")
                wait("!!document.querySelector('.ink-still .conversation-ink-layer button')")
                still="document.querySelector('.ink-still').getBoundingClientRect()"
                box=js(still+".toJSON()")
                cx,cy=box['x']+box['width']/2,box['y']+box['height']/2
                for event,dx in [('Start',[0]),('Start',[0,30]),('Move',[-20,50]),('End',[])]:
                    client.call('Input.dispatchTouchEvent',type='touch'+event,
                                touchPoints=[dict(x=cx+x,y=cy,id=i+1) for i,x in enumerate(dx)])
                wait(f"{still}.width>{box['width']}")
                assert js(masked)
                js("document.querySelector('.ink-still .conversation-ink-layer button').click()")
                wait("document.activeElement?.classList.contains('doc-comment-input')")
                assert js("document.activeElement.value")=='Check dimensions'
                js("document.activeElement.select()")
                client.call('Input.insertText', text='Check dimensions again')
                js("document.querySelector('.doc-comment-close-x').click()")
                js("OrreryDemo.on=false;document.documentElement.dataset.demo='off'")
                assert js("document.querySelector('.ink-still img').src.split(',')[1]") == original
                assert not js(masked)
                assert js(saved)==original
                tap('.conversation-preview-close')
            if kind == 'pdf':
                original = state['pdf_bytes']
                state['pdf_bytes'] = make_text_pdf(1)
                tap('#terminal-review')
                wait("document.body.innerText.includes('PDF changed.')", 12)
                assert not any(op == 'image' and p.get('image') for op,p in state['calls'])
                state['pdf_bytes'] = original
            tap('#terminal-review')
            wait("!!document.querySelector('.reader-receipt.accepted')",12)
            assert ('#1 Check dimensions again' if document else '#1 Check dimensions') in state['draft']
            assert '.orrery-input-images/' in state['draft']
            uploads=[p['image'] for op,p in state['calls'] if op=='image' and p.get('image')]
            assert len(uploads)==expected
            if expected==2:
                assert js("pdfRequests.length===1 && pdfRequests[0].includes('ref='+'c'.repeat(32))")
            img=Image.open(io.BytesIO(base64.b64decode(uploads[0]))).convert('RGB')
            assert (212,45,67) in (img.get_flattened_data() if hasattr(img,"get_flattened_data") else img.getdata())
            wait("!document.querySelector('.pin-card')")
            assert len([op for op,_ in state['calls'] if op=='commit'])==1
