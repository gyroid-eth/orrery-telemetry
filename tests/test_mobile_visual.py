"""Exercise the actual shared reader scripts in the phone shell."""
import json
import os
from pathlib import Path

import pytest

from mobile_reader_browser import phone
from test_mobile_show_files_browser import shown


def open_file(tab, name, prior=False, legacy=False, **preview):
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
    identity = state['live_identity'] = dict(mail_instance_id='12345678-1234-1234-1234-123456789abc', mail_agent_id=42)
    client.call('Emulation.setTouchEmulationEnabled', enabled=True)
    js("window.q=s=>document.querySelector(s);OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent',"+json.dumps(identity)+")")
    wait("q('#terminal-image-add')?.disabled===false&&!!q('.conversation-chip.previewable')")
    if legacy:
        js("OrreryMobileTerminal.pinKey=()=>''")
    if prior:
        js("""localStorage.setItem(OrreryMobileTerminal.pinKey(),JSON.stringify({notes:[
          {id:'previous',storagePath:'other',path:'other.md',text:'Previous',comment:'Keep',attachments:[]}]}))""")
    js("window.beginPreview=performance.now();q('.conversation-chip.previewable').click()")


def draw(tab, selector):
    client, js, wait, _ = tab
    x,y,w,h = js("(()=>{const r=q('"+selector+"').getBoundingClientRect();return [r.x,r.y,r.width,r.height]})()")
    for event,f in [('touchStart',.4),('touchMove',.6),('touchEnd',None)]:
        client.call('Input.dispatchTouchEvent',type=event,touchPoints=[dict(x=x+w*f,y=y+h*f)] if f else [])
    wait("document.activeElement?.classList.contains('doc-comment-input')")
    client.call('Input.insertText',text='Check detail')
    js("q('.doc-comment-popover [title=Save]').click()")


@pytest.mark.parametrize('legacy',[False,True])
def test_video_frame(phone,legacy):
    _, js, wait, state = phone
    # Two red/green frames at known positions, no audio or external material.
    import base64
    state['silent_video']=base64.b64decode(js("""(async()=>{
      const c=document.createElement('canvas');c.width=320;c.height=180;
      const ctx=c.getContext('2d'),stream=c.captureStream(30);
      const recorder=new MediaRecorder(stream,{mimeType:'video/webm'});
      const data=new Promise(resolve=>recorder.ondataavailable=e=>resolve(e.data));
      recorder.start();
      for(let i=0;i<40;i++){
        ctx.fillStyle=i<20?'red':'green';ctx.fillRect(0,0,320,180);
        await new Promise(r=>setTimeout(r,35));
      }
      recorder.stop();stream.getTracks().forEach(t=>t.stop());
      return btoa(String.fromCharCode(...new Uint8Array(await (await data).arrayBuffer())))
    })()"""))
    open_file(phone,'sample.webm',legacy=legacy,prior=not legacy,kind='video',mime='video/webm',media_ref='a'*32)
    wait("q('video')?.readyState>=2&&!!q('.conversation-preview-add-video-note')")
    js("q('video').play()")
    wait("q('video').currentTime>.08")
    js("q('.conversation-preview-add-video-note').click()")
    wait("!!q('.doc-region-layer.is-active')")
    draw(phone,'.doc-region-layer')
    wait("!!q('.conversation-video-pins button')")
    assert js("q('.conversation-video-pins button').textContent")==js("q('.doc-comment-tag').textContent")==('1' if legacy else '2')
    js("q('.conversation-preview-add-video-note').click();q('.conversation-video-pins button').click()")
    wait("!!q('.doc-region-layer.is-active')&&!q('.doc-comment-popover').hidden")
    if legacy:
        js("q('.doc-comment-badge').click();q('.doc-comment-sheet-actions button').click()")
        wait("!!q('.reader-reference-card')")
    else:
        js("q('.conversation-preview-close').click()")
        wait("!!q('.pin-line')")
    js("q('#terminal-review').click()")
    wait("!!q('.terminal-confirm')")
    assert 'Video frame at ' in state['draft'] and 'Check detail' in state['draft']
    assert 'Frame: ' in state['draft'] and '/work/sample.webm' in state['draft']
    import io, re
    from PIL import Image
    image, = [payload['image'] for op,payload in state['calls'] if op=='image' and payload.get('image')]
    sent = Image.open(io.BytesIO(base64.b64decode(image)))
    assert sent.width==320 and sent.height>180
    red,green,*_ = sent.getpixel((5,5))
    assert red>green and float(re.search(r'Video frame at ([0-9.]+)',state['draft'])[1])<.7
    js("q('.terminal-confirm').click()")
    wait("!!q('.reader-receipt.accepted')")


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
    js("q('.conversation-preview-add-mesh-note').click()")
    def touch(event,*offsets):
        client.call('Input.dispatchTouchEvent',type='touch'+event,
                    touchPoints=[dict(id=i+1,x=x+dx,y=y+dy) for i,(dx,dy) in enumerate(offsets)])
    assert js("canvas.parentNode.innerText.includes('Tap a surface')")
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
        wait("!!q('.reader-reference-card')")
    else:
        js("q('.conversation-preview-close').click()")
        wait("!!q('.pin-line')")
        js("""const k=OrreryMobileTerminal.pinKey(),saved=JSON.parse(localStorage.getItem(k));
          saved.notes[0].source.ref='c'.repeat(32);localStorage.setItem(k,JSON.stringify(saved));
          q('.conversation-chip.previewable').click()""")
        camera=js("saved.notes[0].visual.camera")
        assert camera[2]==pytest.approx(2,abs=.05) and camera[3]>0 and camera[4]<0
        wait("!!q('.mesh-pin')")
        assert js("JSON.parse(localStorage.getItem(OrreryMobileTerminal.pinKey())).notes[0].source.ref")=='b'*32
        js("q('.conversation-preview-close').click()")
        wait("!!q('.pin-line')")
    js("q('#terminal-review').click()")
    wait("!!q('.terminal-confirm')")
    assert all(s in state['draft'] for s in ('Model XYZ (','Eye direction','Frame: ','Check detail'))
    js("q('.terminal-confirm').click()")
    wait("!!q('.reader-receipt.accepted')")
