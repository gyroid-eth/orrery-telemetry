"""Exercise the actual shared reader scripts in the phone shell."""
import json
import os
import time
from pathlib import Path

import pytest

from mobile_reader_browser import phone
from test_mobile_show_files_browser import shown


def open_file(tab, name, prior=False, legacy=False, old_picker=False, **preview):
    client, js, wait, state = tab
    bridge = os.getenv('VISUAL_BRIDGE')
    if not bridge:
        pytest.skip('set VISUAL_BRIDGE to the cockpit bridge directory')
    shown(state)
    state['events'][-1]['id'] = 'question'
    state['events'][1]['files'] = [dict(label=name, kind='file', ref='b'*32)]
    state.update(images=True, files=True, file_preview=dict(ok=True, label=name,
                 document_path='/work/'+name, **preview),
                 visual_assets={'/view/visual/'+p.name:p.read_bytes() for p in
                                Path(bridge).glob('conversation_*.js')})
    if old_picker:
        state['visual_assets']['/view/visual/conversation_video_region.js'] += b"""
          ;(()=>{const tools=OrreryImageRegionNote,mount=tools.mount;
            tools.mount=options=>{const picker=mount(options);delete picker.canResume;delete picker.selectRange;return picker;};
          })()"""
    identity = state['live_identity'] = dict(mail_instance_id='12345678-1234-1234-1234-123456789abc', mail_agent_id=42)
    client.call('Emulation.setTouchEmulationEnabled', enabled=True)
    js("window.q=s=>document.querySelector(s);OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent',"+json.dumps(identity)+")")
    wait("q('#terminal-image-add')?.disabled===false&&!!q('.conversation-chip.previewable')")
    if legacy:
        # Older relays can serve the video picker without the pen module.
        state['visual_assets'].pop('/view/visual/conversation_ink.js',None)
        js("OrreryMobileTerminal.pinKey=()=>''")
    if prior:
        js("""localStorage.setItem(OrreryMobileTerminal.pinKey(),JSON.stringify({notes:[
          {id:'previous',storagePath:'other',path:'other.md',text:'Previous',comment:'Keep',attachments:[]}]}))""")
    js("window.beginPreview=performance.now();q('.conversation-chip.previewable').click()")


def tap(tab, selector):
    client, js, _, _ = tab
    js("new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve(true))))")
    x,y = js("(()=>{const r=q('"+selector+"').getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2]})()")
    assert js(f"q('{selector}').contains(document.elementFromPoint({x},{y}))"), selector
    client.call('Input.dispatchTouchEvent',type='touchStart',touchPoints=[dict(x=x,y=y,id=1)])
    time.sleep(.08)
    client.call('Input.dispatchTouchEvent',type='touchEnd',touchPoints=[])


def select_box(tab, selector, start):
    client, js, wait, _ = tab
    js("new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve(true))))")
    x,y,w,h = js("(()=>{const r=q('"+selector+"').getBoundingClientRect();return [r.x,r.y,r.width,r.height]})()")
    for event,f in [('touchStart',start),*(('touchMove',start+i*.025) for i in range(1,9)),('touchEnd',None)]:
        client.call('Input.dispatchTouchEvent',type=event,touchPoints=[dict(x=x+w*f,y=y+h*f)] if f else [])
        time.sleep(.03)
    wait("document.activeElement?.classList.contains('doc-comment-input')")
    tap(tab,'.doc-comment-input')


def draw(tab, selector, start=.4, pending=False):
    client, js, wait, _ = tab
    select_box(tab, selector, start)
    client.call('Input.insertText',text='Later detail' if pending else 'Check detail')
    keyboard = not pending and js("!!q('.video-comment')")
    if keyboard:
        # The floating pen must not intercept Save when the keyboard moves it up.
        js("Object.defineProperty(visualViewport,'height',{value:460,configurable:true});visualViewport.dispatchEvent(new Event('resize'))")
        wait("""(()=>{const button=q('.video-comment .is-primary'),r=button.getBoundingClientRect();
             return r.bottom<=460&&button.contains(document.elementFromPoint(r.x+22,r.y+22))})()""")
    tap(tab,'.conversation-video-play' if pending else '.doc-comment-popover [title=Save]')
    if keyboard:
        js("delete visualViewport.height;visualViewport.dispatchEvent(new Event('resize'))")
    wait("q('.doc-comment-popover').hidden||!!q('.video-comment:not([data-editing])')")


def freeze_video(phone, legacy=False, old_picker=False, scene=False, *, speed=1):
    _, js, wait, state = phone
    # Two red/green frames at known positions, no audio or external material.
    import base64
    js('window.rangeScene='+json.dumps(scene))
    record=lambda:base64.b64decode(js("""(async()=>{
      const c=document.createElement('canvas');c.width=320;c.height=180;
      const ctx=c.getContext('2d'),stream=c.captureStream(30);
      const recorder=new MediaRecorder(stream,{mimeType:'video/webm'});
      const data=new Promise(resolve=>recorder.ondataavailable=e=>resolve(e.data));
      recorder.start();
      const start=performance.now();
      while(performance.now()-start<2000){
        ctx.fillStyle=performance.now()-start<700?'red':'green';ctx.fillRect(0,0,320,180);
        if(window.rangeScene){
          ctx.fillStyle='#11243b';ctx.fillRect(0,0,320,180);
          ctx.fillStyle='#ffcb83';ctx.beginPath();ctx.arc(236,52,30,0,Math.PI*2);ctx.fill();
          ctx.fillStyle='#246c7c';ctx.beginPath();ctx.moveTo(0,105);ctx.bezierCurveTo(80,65,200,135,320,90);
          ctx.lineTo(320,180);ctx.lineTo(0,180);ctx.fill();
          const x=40+(performance.now()-start)/10;
          ctx.fillStyle='#ff814e';ctx.fillRect(x,115,32,6);
          ctx.fillStyle='white';ctx.beginPath();ctx.moveTo(x+16,80);ctx.lineTo(x+16,111);ctx.lineTo(x,111);ctx.fill();
        }
        await new Promise(r=>setTimeout(r,35));
      }
      recorder.stop();stream.getTracks().forEach(t=>t.stop());
      // The recorder can start late under load. A truncated WebM can still
      // exceed 1 KB and may report infinite duration until the end is read.
      const blob=await data,v=document.createElement('video');
      v.muted=true;v.playbackRate=8;v.src=URL.createObjectURL(blob);
      try{
        const length=await new Promise(resolve=>{
          v.onended=()=>resolve(v.currentTime);
          v.onerror=()=>resolve(0);
          v.play().catch(()=>resolve(0));
        });
        if(length<1.8)return '';
        return btoa(String.fromCharCode(...new Uint8Array(await blob.arrayBuffer())))
      }finally{URL.revokeObjectURL(v.src)}
    })()"""))
    state['silent_video']=next(filter(None,(record() for _ in range(3))),None)
    assert state['silent_video'],'the browser recorded less than 1.8 s'
    open_file(phone,'sample.webm',legacy=legacy,prior=not legacy,old_picker=old_picker,kind='video',mime='video/webm',media_ref='a'*32)
    wait("q('video')?.readyState>=2&&!!q('.conversation-preview-add-video-note')")
    assert js("q('video').preload==='metadata'&&new URL(q('video').src).hash==='#t=0.001'")
    assert js("q('video').paused&&q('video').muted&&!q('video').played.length&&q('video').currentTime<.01")
    if not scene:
        # readyState can be ready just before the first frame can be drawn.
        wait("""(()=>{const ctx=document.createElement('canvas').getContext('2d');
            ctx.drawImage(q('video'),0,0,1,1);return ctx.getImageData(0,0,1,1).data[0]>200})()""")
        if os.getenv('FIRST_SHOT'):
            print('WebM bytes',len(state['silent_video']))
            Path(os.environ['FIRST_SHOT']).write_bytes(base64.b64decode(phone[0].call('Page.captureScreenshot',format='png')['data']))
    js(f"q('video').playbackRate={speed};q('video').play()")
    wait("q('video').currentTime>.08")
    tap(phone,'.conversation-preview-add-video-note')
    wait("!!q('.doc-region-layer.is-active')")


@pytest.mark.parametrize('phone',[{'block_quota':True}],indirect=True)
@pytest.mark.parametrize('model',[False,True])
def test_scene_ink(phone,model):
    import base64
    import math
    from test_mobile_ink import take
    client,js,wait,state=phone
    client.call('Emulation.setDeviceMetricsOverride',width=390,height=844,deviceScaleFactor=1,mobile=True)
    if model:
        from test_mobile_measure import plate
        open_file(phone,'plate.obj',kind='mesh',format='obj',mesh_version='b'*64,
                  data=base64.b64encode(plate()).decode())
        wait("!!q('.mesh-hole')")
        tap(phone,'.conversation-preview-add-mesh-note')
        js("""window.viewState=()=>{
          const gl=q('.mesh-view canvas').getContext('webgl2'),program=gl.getParameter(gl.CURRENT_PROGRAM);
          return ['view','scale','pan'].map(name=>Array.from(gl.getUniform(program,gl.getUniformLocation(program,name))));
        }""")
        before=js("viewState()")
    else:
        freeze_video(phone)
    state['image_paths']=['/workspace/.orrery-input-images/'+c*32+'.png' for c in 'ab']
    for i in range(2):
        if i:
            if model:
                # Pinching out of ink mode must cancel the unfinished mark.
                for event,d in [('Start',22),('Move',32),('Move',45),('End',0)]:
                    client.call('Input.dispatchTouchEvent',type='touch'+event,
                                touchPoints=[dict(id=k+1,x=x+w*.45+d*(k+.25),y=y+h*.5) for k in (-1,1)] if d else [])
                wait("!q('.mesh-sketch')")
                js("new Promise(resolve=>setTimeout(resolve,350))")
                after=js("viewState()")
                assert before[0]==after[0] and before[1]!=after[1] and before[2]!=after[2]
                tap(phone,'.mesh-slice')
                wait("q('.mesh-section-view').getAttribute('aria-busy')==='false'")
            else:
                tap(phone,'.conversation-video-range')
                wait("q('video').currentTime>.8&&!q('.conversation-preview-add-video-note').disabled")
                assert js("q('.conversation-ink-layer.drawing')?.offsetWidth>0&&!q('.conversation-ink-layer button')")
                tap(phone,'.conversation-video-pins button')
                wait("!!q('.conversation-ink-layer button')&&q('video').currentTime<.7")
                tap(phone,'.conversation-video-play')
                wait("q('video').currentTime>1.1")
                tap(phone,'.conversation-preview-add-video-note')
        take(js,wait,lambda selector:tap(phone,selector),'Loop')
        wait("!!q('.conversation-ink-layer.drawing')?.offsetWidth")
        assert not js("!!q('.conversation-ink-layer button')")
        x,y,w,h=js("(()=>{const r=q('.conversation-ink-layer').getBoundingClientRect();return [r.x,r.y,r.width,r.height]})()")
        cx,cy=(.5,.68 if i else .48) if model else (.73,.29)
        for j in range(34):
            angle=math.tau*j/32
            client.call('Input.dispatchTouchEvent',type='touchStart' if not j else 'touchEnd' if j==33 else 'touchMove',
                        touchPoints=[] if j==33 else [dict(x=x+w*(cx+.14*math.cos(angle)),y=y+h*cy+w*.14*math.sin(angle))])
        wait("document.activeElement?.classList.contains('doc-comment-input')")
        client.call('Input.insertText',text=('Check bore ' if model else 'Change color ')+str(i))
        js("q('.doc-comment-close-x').click()")
        wait("!!q('.conversation-ink-layer button')")
        # A real finger lifts and moves to the header before the next tap.
        js("new Promise(resolve=>setTimeout(resolve,350))")
    tap(phone,'.conversation-preview-close')
    wait("!!q('.pin-line')")
    wait("document.querySelectorAll('.pin-preview').length===2")
    wait("Array.from(document.querySelectorAll('.pin-preview img')).filter(i=>i.naturalWidth).length===2")
    hint=js("q('.pin-preview').closest('.pin-group').querySelector('.pin-text').placeholder")
    assert 'Check bore 0' in hint if model else hint.startswith('0:')
    tap(phone,'.pin-preview')
    wait("!!q('.conversation-ink-layer button')")
    tap(phone,'.conversation-ink-layer button')
    wait("document.activeElement.value==="+json.dumps('Check bore 0' if model else 'Change color 0'))
    js("q('.doc-comment-close-x').click()")
    for kind,u in [('Start',.35),('Move',.45),('Move',.55),('End',0)]:
        client.call('Input.dispatchTouchEvent',type='touch'+kind,
                    touchPoints=[dict(x=x+w*u,y=y+h*.72)] if u else [])
    js("q('.conversation-preview-close').click()")
    wait("!q('.conversation-preview-add-mesh-note')&&!q('.conversation-preview-add-video-note')")
    wait("!!q('.pin-line')")
    # Wait out the same post-stroke tap suppression as the first close above.
    js("new Promise(resolve=>setTimeout(resolve,350))")
    tap(phone,'#terminal-review')
    wait("!!q('.reader-receipt.accepted')")
    assert state['draft'].count('Check bore' if model else 'Change color')==2
    if model:
        assert state['draft'].count('3D view')==2 and '3D view ·' not in state['draft']
        assert 'Slice Z = 2, zoom 1, pan (0, 0). Solid view from (' in state['draft']
    else:
        import re
        times=re.findall(r'Video frame at ([0-9.]+) s',state['draft'])
        assert len(times)==2 and float(times[0])<.7<float(times[1])
        assert state['draft'].index('Change color 0')<state['draft'].index('Change color 1')
    images=[payload['image'] for op,payload in state['calls'] if op=='image' and payload.get('image')]
    assert len(images)==2 and images[0]!=images[1]
    if not model:
        import io
        from PIL import Image
        for i,data in enumerate(images):
            with Image.open(io.BytesIO(base64.b64decode(data))) as sent:
                red,green,*_=sent.getpixel((5,5))
                assert red>green if not i else green>red


def test_video_old_picker(phone):
    _, js, wait, _ = phone
    freeze_video(phone, old_picker=True)
    assert js("!q('.conversation-video-play')&&!q('.conversation-video-tools')")
    tap(phone,'.conversation-preview-add-video-note')
    wait("q('video').offsetWidth>0&&q('video').paused")


def test_video_resume_during_attachments(phone):
    _, js, wait, state = phone
    freeze_video(phone, legacy=True)
    select_box(phone,'.doc-region-layer',.4)
    state['image_paths']=['/workspace/.orrery-input-images/'+c*32+'.png' for c in 'ab']
    js("""(async()=>{
      const dt=new DataTransfer(),png=await new Promise(r=>document.createElement('canvas').toBlob(r));
      for(const name of ['first.png','second.png'])dt.items.add(new File([png],name,{type:'image/png'}));
      const click=HTMLInputElement.prototype.click,read=FileReader.prototype.readAsDataURL;
      HTMLInputElement.prototype.click=function(){
        HTMLInputElement.prototype.click=click;
        Object.defineProperty(document,'hidden',{configurable:true,value:true});
        this.files=dt.files;this.dispatchEvent(new Event('change'));
      };
      FileReader.prototype.readAsDataURL=function(file){
        if(file.name==='second.png')window.finishSecond=()=>read.call(this,file);
        else read.call(this,file);
      };
    })()""")
    tap(phone,'.doc-comment-popover [title^=Attach]')
    pending = "Array.from(document.querySelectorAll('.doc-comment-popover .upload-name'),e=>e.textContent)"
    wait("document.hidden && " + pending + ".length===2")
    resume='.conversation-video-play'
    tap(phone,resume)
    assert js("q('video').paused&&!q('.doc-comment-popover').hidden")
    assert js(pending) == ['first.png','second.png']
    js("delete document.hidden;OrreryMobileTerminal.flushAttachmentSelection()")
    wait("!!window.finishSecond")
    tap(phone,resume)
    assert js("q('video').paused&&!q('.doc-comment-popover').hidden")
    assert js("q('.doc-comment-popover .doc-comment-att').textContent") == 'first.png'
    assert js(pending) == ['second.png']
    js("finishSecond()")
    wait("document.querySelectorAll('.doc-comment-popover .doc-comment-att').length===2")
    tap(phone,resume)
    wait("!q('video').paused")
    tap(phone,'.conversation-video-pins button')
    wait("!q('.doc-comment-popover').hidden")
    assert js("Array.from(document.querySelectorAll('.doc-comment-popover .doc-comment-att'),e=>e.textContent)")==['first.png','second.png']


@pytest.mark.parametrize('legacy',[False,True])
def test_video_frame(phone,legacy):
    import base64
    _, js, wait, state = phone
    # Leave time for the two animation frames and touch dispatch before red ends at 0.7 s.
    freeze_video(phone,legacy,speed=.25)
    if legacy:
        wait("q('.conversation-preview .reader-toast')?.textContent==='Pen unavailable.'")
        assert not js("q('.conversation-preview-status').textContent")
    draw(phone,'.doc-region-layer')
    wait("!!q('.conversation-video-pins button')")
    assert js("q('.conversation-video-pins button').textContent")==js("q('.doc-comment-tag').textContent")==('1' if legacy else '2')
    state['image_paths']=['/workspace/.orrery-input-images/'+c*32+'.png' for c in 'ab']
    before=js("q('video').currentTime")
    tap(phone,'.conversation-video-play')
    wait("!q('video').paused&&q('video').currentTime>"+str(before+.08))
    wait("q('video').currentTime>1.1")
    tap(phone,'.conversation-preview-add-video-note')
    wait("!!q('.doc-region-layer.is-active')")
    draw(phone,'.doc-region-layer',start=.6,pending=True)
    wait("document.querySelectorAll('.conversation-video-pins button').length===2")
    wait("!q('video').paused")
    tap(phone,'.conversation-video-pins button')
    wait("!!q('.doc-region-layer.is-active')&&!q('.doc-comment-popover').hidden")
    if legacy:
        js("q('.doc-comment-badge').click();q('.doc-comment-sheet-actions button').click()")
        wait("!!q('.reader-reference-card')&&!q('#terminal-review').disabled")
        assert not any(op in ('prepare','commit') for op,_ in state['calls'])
    else:
        js("q('.conversation-preview-close').click()")
        wait("!!q('.pin-line')")
        wait("document.querySelectorAll('.pin-preview img').length===2")
    js("q('#terminal-review').click()")
    wait("!!q('.reader-receipt.accepted')")
    assert 'Video frame at ' in state['draft'] and 'Check detail' in state['draft']
    assert 'Later detail' in state['draft']
    assert 'Frame: ' in state['draft'] and '/work/sample.webm' in state['draft']
    import io, re
    from PIL import Image
    image, second = [payload['image'] for op,payload in state['calls'] if op=='image' and payload.get('image')]
    sent = Image.open(io.BytesIO(base64.b64decode(image)))
    assert sent.width==320 and sent.height>180
    red,green,*_ = sent.getpixel((5,5))
    later=Image.open(io.BytesIO(base64.b64decode(second)))
    r,g,*_=later.getpixel((5,5))
    assert g>r and float(re.findall(r'Video frame at ([0-9.]+)',state['draft'])[1])>.7
    boxes=re.findall(r'x0,y0,x1,y1=([0-9,]+) px',state['draft'])
    for box,expected in zip(boxes,[(128,72,192,108),(192,108,256,144)],strict=True):
        assert tuple(map(int,box.split(',')))==pytest.approx(expected,abs=2)
    assert red>green and float(re.search(r'Video frame at ([0-9.]+)',state['draft'])[1])<.7


@pytest.mark.parametrize('fmt',['obj','stl'])
def test_mesh_touch(phone,fmt):
    import base64
    client, js, wait, state = phone
    client.call('Emulation.setDeviceMetricsOverride',width=393,height=873,deviceScaleFactor=2.75,mobile=True)
    js("WebGL2RenderingContext.prototype.readPixels=(...args)=>args[6].fill(0)")
    obj=b'v -5 -5 2\nv 5 -5 2\nv 5 5 2\nv -5 5 2\nf 1 2 3 4\n'
    if fmt=='stl':
        import struct
        n=80
        obj=b' '.ljust(80)+struct.pack('<I',2*n*n)+b''.join(
            struct.pack('<12fH',0,0,1,x,y,0,*mid,x+1,y+1,0,0)
            for x in range(n) for y in range(n) for mid in [(x+1,y,0),(x,y+1,0)])
    open_file(phone,'part.'+fmt,legacy=fmt=='obj',kind='mesh',format=fmt,mesh_version='b'*64,
              data=base64.b64encode(obj).decode())
    wait("!!q('.conversation-preview-add-mesh-note')")
    show_sticker(phone)
    assert_clear(phone)
    canvas='.conversation-preview-body canvas'
    js("""window.canvas=q('.conversation-preview-body canvas');
      const realFetch=window.fetch;
      window.fetch=(url,...args)=>String(url).includes('/conversation/preview') ?
        Promise.reject(TypeError('offline')) : realFetch(url,...args);
      window.restoreNetwork=()=>{window.fetch=realFetch};
      document.documentElement.dataset.demo='on'""")
    print(fmt,len(obj),'mesh opening ms',js("performance.now()-beginPreview"))
    x,y = js("(()=>{const r=canvas.getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2]})()")
    js("""window.stamps=[];const gl=canvas.getContext('webgl2');
    const draw=gl.drawArrays.bind(gl);gl.drawArrays=(...a)=>{stamps.push(performance.now());return draw(...a)}""")
    client.call('Input.dispatchTouchEvent',type='touchStart',touchPoints=[dict(x=x,y=y)])
    for i in range(22):
        client.call('Input.dispatchTouchEvent',type='touchMove',touchPoints=[dict(x=x+3*i,y=y)])
    client.call('Input.dispatchTouchEvent',type='touchEnd',touchPoints=[])
    print('rotation frames, ms', js("[stamps.length/2,stamps.at(-1)-stamps[0]]"))
    assert js('stamps.length>3')
    # Flick the model, then use a real first tap to open the tools.
    end=time.time()
    for i in range(3):
        client.call('Input.dispatchTouchEvent',type='touchMove' if i else 'touchStart',
                    timestamp=end-(3-i)*.010,touchPoints=[dict(x=x+90*(i-1),y=y)])
    client.call('Input.dispatchTouchEvent',type='touchEnd',timestamp=end,touchPoints=[])
    tap(phone,'.conversation-preview-add-mesh-note')
    def touch(event,*offsets):
        client.call('Input.dispatchTouchEvent',type='touch'+event,
                    touchPoints=[dict(id=i+1,x=x+dx,y=y+dy) for i,(dx,dy) in enumerate(offsets)])
    assert js("q('.conversation-preview-add-mesh-note').getAttribute('aria-pressed')==='true'&&!q('.conversation-mesh-mode').hidden")
    touch('Start',(0,0))
    touch('Start',(0,0),(40,0))
    touch('End')
    js("q('.conversation-mesh-mode').click()")
    touch('Start',(-30,-10))
    touch('Move',(-20,0))
    touch('Start',(-20,0),(20,0))
    touch('Move',(-30,10),(50,10))
    touch('End')
    js("new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r(true))))")
    assert not js("document.activeElement?.classList.contains('doc-comment-input')")
    draw(phone,canvas)
    wait("!!q('.mesh-pin')")
    js("q('.mesh-pin').click()")
    wait("!q('.doc-comment-popover').hidden")
    js("restoreNetwork();delete document.documentElement.dataset.demo")
    if fmt=='obj':
        js("q('.doc-comment-badge').click();q('.doc-comment-sheet-actions button').click()")
        wait("!!q('.reader-reference-card')&&!q('#terminal-review').disabled")
        assert not any(op in ('prepare','commit') for op,_ in state['calls'])
    else:
        js("q('.conversation-preview-close').click()")
        wait("!!q('.pin-line')")
        js("""const k=OrreryMobileTerminal.pinKey(),saved=JSON.parse(localStorage.getItem(k));
          saved.notes[0].source.ref='c'.repeat(32);localStorage.setItem(k,JSON.stringify(saved));
          q('.conversation-chip.previewable').click()""")
        camera=js("saved.notes[0].visual.camera")
        assert camera[2]==pytest.approx(2*.46/.44,abs=.05) and camera[3]>0 and camera[4]<0
        wait("!!q('.mesh-pin')")
        assert js("JSON.parse(localStorage.getItem(OrreryMobileTerminal.pinKey())).notes[0].source.ref")=='b'*32
        js("q('.conversation-preview-close').click()")
        wait("!!q('.pin-line')")
    js("q('#terminal-review').click()")
    wait("!!q('.reader-receipt.accepted')")
    assert all(s in state['draft'] for s in ('Model XYZ (','Eye direction','Frame: ','Check detail'))


def select_video_range(phone):
    client,js,wait,state=phone
    freeze_video(phone,scene=True)
    tap(phone,'.conversation-preview-add-video-note')
    wait("q('video').offsetWidth>0")
    duration=js("q('video').duration")
    for button,f in [('from',.25),('to',.75)]:
        js(f"q('video').currentTime={duration*f}")
        wait("!q('video').seeking")
        tap(phone,'.conversation-video-'+button)
    wait("q('.conversation-video-end').offsetWidth>0&&!q('video').seeking")
    return duration


def show_sticker(phone):
    _,js,wait=phone[:3]
    js("""window.q=s=>document.querySelector(s);
        OrreryStickers.observe({revision:1,count:1,origin_instance:'f'.repeat(32)})""")
    wait("q('.sticker-pill').offsetWidth>0&&!q('.sticker-pill').getAnimations().length")


@pytest.mark.parametrize('phone', [(360,780),(412,915),(987,540),(987,615),(844,390)], indirect=True)
def test_sticker_video(phone):
    import base64
    client,js,wait,_=phone
    select_video_range(phone)
    close=close_box(js)
    show_sticker(phone)
    assert close_box(js)==close
    js("q('.conversation-preview-body').scrollTop=99999")
    js("new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r(true))))")
    width=js("innerWidth")
    if os.getenv('STICKER_SHOT') and width in (360,987) and js('innerHeight')!=540:
        suffix='-portrait.png' if width==360 else '-landscape.png'
        Path(os.environ['STICKER_SHOT']+suffix).write_bytes(base64.b64decode(client.call('Page.captureScreenshot',format='png')['data']))
    assert_clear(phone)
    assert js("""['speed','start','end'].every(name=>{
      const el=q('.conversation-video-'+name),r=el.getBoundingClientRect();
      return el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))
    })""")
    if width==360:
        check_toolbar(js)
    js("OrreryStickers.observe({revision:2,count:0})")
    wait("q('.sticker-pill').hidden")
    assert close_box(js)==close
    js("OrreryStickers.observe({revision:3,count:1})")
    tap(phone,'.sticker-pill [title="Open stickers"]')
    wait("q('.sticker-deck').open")


def assert_clear(phone):
    js=phone[1]
    result=js("""(()=>{
      const p=q('.sticker-pill').getBoundingClientRect(),box=r=>[r.x,r.y,r.width,r.height].map(Math.round);
      const hits=[];
      for(const el of document.querySelectorAll('.conversation-preview :is(button,select,textarea),.reader-composer :is(button,textarea)')){
        if(el.closest('.sticker-pill'))continue;
        const r=el.getBoundingClientRect();
        if(!r.width||!r.height||getComputedStyle(el).visibility==='hidden')continue;
        const hit=document.elementFromPoint(r.x+r.width/2,r.y+r.height/2);
        if(r.left<p.right&&p.left<r.right&&r.top<p.bottom&&p.top<r.bottom||q('.sticker-pill').contains(hit))
          hits.push([el.title||el.className,box(r),hit?.className]);
      }
      const launch=q('.sticker-pill [title="Open stickers"]'),r=launch.getBoundingClientRect();
      return {pill:box(p),hits,opens:launch.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))}
    })()""")
    print(result)
    assert result['opens'] and not result['hits'],result


def close_box(js):
    box=js("""(()=>{const b=document.querySelector('.conversation-preview-close'),r=b.getBoundingClientRect();
      return [r.x,r.y,r.width,r.height,b.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))]})()""")
    assert box[-1],box
    return box[:4]


def check_toolbar(js):
    sizes=js("""(()=>{
      const head=q('.conversation-preview-head'),title=head.querySelector('strong');
      return [title.offsetWidth,title.scrollWidth,...[...head.querySelectorAll('button')].filter(b=>b.offsetWidth).map(b=>{
        const r=b.getBoundingClientRect();
        return [b.title,r.width,r.height,b.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))]
      })]
    })()""")
    width,needed,*buttons=sizes
    print('toolbar',sizes)
    assert width>=needed
    assert all(w>=44 and h>=44 and hit for _,w,h,hit in buttons),buttons


@pytest.mark.parametrize('kind,width',[('md',360),('md',412),('md',987),('pdf',360),('docx',360),('pptx',360)])
def test_sticker_documents(kind,width):
    from test_phone_read_aloud import document
    with document(kind,(width,780),False) as tab:
        _,js,wait=tab
        def toolbar():
            return js("""(()=>{
              const head=document.querySelector('.conversation-preview-head');
              return [head,...head.querySelectorAll('strong,button')].map(e=>{
                const r=e.getBoundingClientRect();return [r.x,r.y,r.width,r.height]
              })
            })()""")
        if kind=='md':
            assert js("document.querySelectorAll('.conversation-preview-head > button').length") == 6
            before=toolbar()
            wait("!!document.querySelector('.doc-comment-badge:enabled')")
            assert toolbar()==before
            close=close_box(js)
        show_sticker(tab)
        assert_clear(tab)
        if kind=='md':
            assert close_box(js)==close
            check_toolbar(js)
            js("OrreryStickers.observe({revision:2,count:0})")
            wait("q('.sticker-pill').hidden")
            assert toolbar()==before
            assert close_box(js)==close
            check_toolbar(js)
            js("""(()=>{
              const fetchOld=fetch,origin_instance='f'.repeat(32),revision=3;
              window.fetch=(url,...args)=>url==='/view/stickers'?Response.json({origin_instance,revision,count:1,
                items:[{key:'a'.repeat(32),origin_instance,revision,name:'SampleAgent',question:'Ready? '.repeat(25)}]}):fetchOld(url,...args);
              OrreryStickers.observe({origin_instance,revision,count:1})
            })()""")
            wait("!!q('.sticker-summary')")
            assert close_box(js)==close
            assert_clear(tab)
            check_toolbar(js)


@pytest.mark.parametrize('phone',[(360,780)],indirect=True)
def test_sticker_before_markdown(phone):
    import base64
    client,js,wait,_=phone
    show_sticker(phone)
    open_file(phone,'report.md',kind='text',document='d'*32,
              text='# Reading notes\n\nFirst sentence.\n\nSecond sentence.')
    wait("!!document.querySelector('.doc-comment-badge:enabled')")
    assert js("document.querySelectorAll('.conversation-preview-head > button').length") == 6
    check_toolbar(js)
    assert_clear(phone)
    close=close_box(js)
    if os.getenv('STICKER_SHOT'):
        Path(os.environ['STICKER_SHOT']+'-md.png').write_bytes(base64.b64decode(client.call('Page.captureScreenshot',format='png')['data']))
    js("OrreryStickers.observe({revision:2,count:0})")
    assert close_box(js)==close


def test_sticker_composer(phone):
    client,js,wait,_=phone
    show_sticker(phone)
    wait("!!q('#terminal-text')&&!q('#terminal-text').disabled")
    height=js("q('.reader-composer').offsetHeight")
    for text in ['First line','More lines '*26,'Done']:
        js("q('#terminal-text').select()")
        client.call('Input.insertText',text=text)
        js("new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r(true))))")
        assert js("""['#terminal-text','#terminal-review'].every(s=>{
          const el=q(s),r=el.getBoundingClientRect();
          return el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))
        })""")
        assert_clear(phone)
        if len(text)>50:
            assert js("q('.reader-composer').offsetHeight")>height


@pytest.mark.parametrize('phone', [(374,810)], indirect=True)
def test_video_range_touch(phone):
    import base64
    import re
    client,js,wait,state=phone
    duration=select_video_range(phone)
    assert js("""['start','end','play','speed'].every(name=>{
        const r=q('.conversation-video-'+name).getBoundingClientRect();
        return r.width>=44&&r.height>=44;
    })""")
    labels=js("['start','end'].map(n=>q('.conversation-video-'+n).title.split(' ').pop())")
    assert all(re.fullmatch(r'\d+\.\ds',value) for value in labels)
    tap(phone,'.conversation-video-play')
    wait("!q('video').paused")
    wait("q('video').paused")
    assert abs(js("q('video').currentTime")-duration*.75)<.2
    tap(phone,'.conversation-video-start')
    wait("q('video').paused&&!q('video').seeking")
    if os.getenv('VIDEO_SHOT'):
        Path(os.environ['VIDEO_SHOT']).write_bytes(base64.b64decode(client.call('Page.captureScreenshot',format='png')['data']))
    wait("!!q('.doc-comment-popover:not([hidden])')")
    tap(phone,'.doc-comment-input')
    client.call('Input.insertText',text='Shorten this')
    tap(phone,'.doc-comment-popover .is-primary')
    wait("!!q('.conversation-video-pins button')")
    assert js("q('.conversation-video-pins button').textContent==='2'&&!!q('.conversation-video-pins button').title")
    assert js("q('.conversation-video-pins button').getAttribute('aria-label').includes('–')")
    x,y=js("(()=>{const r=q('.conversation-video-range').getBoundingClientRect();return [r.x+5,r.y+22]})()")
    client.call('Input.dispatchTouchEvent',type='touchStart',touchPoints=[dict(x=x,y=y)])
    client.call('Input.dispatchTouchEvent',type='touchEnd',touchPoints=[])
    wait("q('.conversation-video-from').offsetWidth>0")
    tap(phone,'.conversation-video-pins button')
    wait("q('.conversation-video-end').offsetWidth>0&&!!q('.video-comment[data-editing]')")
    assert js("q('.doc-comment-input').value")=='Shorten this'
    tap(phone,'.doc-comment-popover [title=Save]')
    tap(phone,'.conversation-preview-close')
    wait("!!q('.pin-line')")
    tap(phone,'#terminal-review')
    wait("!!q('.reader-receipt.accepted')")
    text=state['draft']
    span=re.search(r'Video range \[([0-9.]+), ([0-9.]+)\) s',text)
    assert span and list(span.groups())==[value[:-1] for value in labels]
    assert tuple(map(float,span.groups()))==pytest.approx((duration*.25,duration*.75),abs=.06)
    assert '/work/sample.webm' in text and 'Shorten this' in text
    assert not any(op=='image' and payload.get('image') is not None for op,payload in state['calls'])
