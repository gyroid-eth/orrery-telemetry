"""Exercise the actual shared reader scripts in the phone shell."""
import json
import os
from pathlib import Path

import pytest

from mobile_reader_browser import phone
from test_mobile_show_files_browser import shown


def open_file(tab, name, prior=False, **preview):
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
    if prior:
        js("""localStorage.setItem(OrreryMobileTerminal.pinKey(),JSON.stringify({notes:[
          {id:'previous',storagePath:'other',path:'other.md',text:'Previous',comment:'Keep',attachments:[]}]}))""")
    js("q('.conversation-chip.previewable').click()")


def draw(tab, selector):
    client, js, wait, _ = tab
    x,y,w,h = js("(()=>{const r=q('"+selector+"').getBoundingClientRect();return [r.x,r.y,r.width,r.height]})()")
    for event,f in [('touchStart',.4),('touchMove',.6),('touchEnd',None)]:
        client.call('Input.dispatchTouchEvent',type=event,touchPoints=[dict(x=x+w*f,y=y+h*f)] if f else [])
    wait("document.activeElement?.classList.contains('doc-comment-input')")
    client.call('Input.insertText',text='Check detail')
    js("q('.doc-comment-popover [title=Save]').click()")


def test_video_frame(phone):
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
    open_file(phone,'sample.webm',prior=True,kind='video',mime='video/webm',media_ref='a'*32)
    wait("q('video')?.readyState>=2&&!!q('.conversation-preview-add-video-note')")
    js("q('video').play()")
    wait("q('video').currentTime>.08")
    js("q('.conversation-preview-add-video-note').click()")
    wait("!!q('.doc-region-layer.is-active')")
    draw(phone,'.doc-region-layer')
    wait("!!q('.conversation-video-pins button')")
    assert js("q('.conversation-video-pins button').textContent")==js("q('.doc-comment-tag').textContent")=='2'
    js("q('.conversation-preview-add-video-note').click();q('.conversation-video-pins button').click()")
    wait("!!q('.doc-region-layer.is-active')&&!q('.doc-comment-popover').hidden")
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
