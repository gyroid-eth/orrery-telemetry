"""Multiple phone selections produce one input."""
import base64
import io
import json
import os
from pathlib import Path

import pytest

from mobile_reader_browser import phone
from test_mobile_reference_reply import draft, setup, stage


def start(js, wait, state):
    state['images'] = True
    state['image_paths'] = ['/workspace/.orrery-input-images/'+format(i, '032x')+'.png' for i in range(1, 21)]
    js("""OrreryMobileTerminal.close();
    window.attachmentURLs=[];window.revokedURLs=[];
    window.originalCreateURL=URL.createObjectURL.bind(URL);window.originalRevokeURL=URL.revokeObjectURL.bind(URL);
    URL.createObjectURL=value=>{const url=originalCreateURL(value);attachmentURLs.push(url);return url};
    URL.revokeObjectURL=url=>{revokedURLs.push(url);originalRevokeURL(url)};
    OrreryMobileTerminal.open('SampleAgent')""")
    wait("document.querySelector('#terminal-image-add')?.hidden===false")
    assert js("document.querySelector('#terminal-image-file').multiple")
    js("document.querySelector('#terminal-text').value='Compare these';document.querySelector('#terminal-text').dispatchEvent(new Event('input'))")


def select(js, count, invalid=False):
    from PIL import Image, ImageDraw

    images = []
    for i in range(count):
        image = Image.new('RGB', (240, 120), ['#c66b48', '#4f8292', '#697e52'][i % 3])
        ImageDraw.Draw(image).text((90, 50), 'Image '+str(i+1), fill='white')
        out = io.BytesIO()
        image.save(out, 'PNG')
        images.append(base64.b64encode(out.getvalue()).decode())
    js("""(()=>{
      const files=new DataTransfer(),images=DATA;
      images.forEach((data,index)=>files.items.add(new File([Uint8Array.from(atob(data),c=>c.charCodeAt(0))],'image-'+index+'.png',{type:'image/png'})));
      if(INVALID)files.items.add(new File(['invalid'],'unsupported.heic',{type:'image/heic'}));
      const input=document.querySelector('#terminal-image-file');input.files=files.files;input.dispatchEvent(new Event('change'));
    })()""".replace('DATA', json.dumps(images)).replace('INVALID', json.dumps(invalid)))


def uploads(state):
    return [body for op, body in state['calls'] if op == 'image' and body.get('image') is not None]


def capture(client, theme, step):
    folder = os.environ.get('MOBILE_MULTI_IMAGE_CAPTURE_DIR')
    if folder:
        path = Path(folder)
        path.mkdir(parents=True, exist_ok=True)
        if os.environ.get('CDP_PDF_ON_TIMEOUT'):
            result=client.call('Page.printToPDF',paperWidth=390/96,paperHeight=844/96,
                               marginTop=0,marginRight=0,marginBottom=0,marginLeft=0,printBackground=True)
            suffix='.pdf'
        else:
            result=client.call('Page.captureScreenshot',format='png')
            suffix='.png'
        (path/(theme+'-'+step+suffix)).write_bytes(base64.b64decode(result['data']))


@pytest.mark.parametrize('phone', [dict(provider='antigravity', native_queue=True, steer=True,
                                       images=True, block_quota=True)], indirect=True)
@pytest.mark.parametrize('queued', [True, False], ids=['queued', 'unmarked'])
def test_joined_image_receipts(phone, queued):
    client, js, wait, state = phone
    client.call('Emulation.setTouchEmulationEnabled', enabled=True)
    state['snapshot']['agents'][0].update(harness='antigravity', act_state='work' if queued else 'wait')
    js('OrreryMobileAgents.refresh()')
    wait("OrreryMobileAgent.forName('SampleAgent')?.harness==='antigravity'")

    def tap(selector):
        wait(f"document.querySelector('{selector}')?.disabled===false")
        point = js(f"""(()=>{{
          const el=document.querySelector('{selector}');
          el.scrollIntoView({{block:'nearest'}});
          const r=el.getBoundingClientRect();
          return {{x:r.x+r.width/2,y:r.y+r.height/2}};
        }})()""")
        client.call('Input.dispatchTouchEvent', type='touchStart', touchPoints=[point])
        client.call('Input.dispatchTouchEvent', type='touchEnd', touchPoints=[])

    first, caption = 'Count these tiles.', 'Which tile is blue?'
    for i, text in enumerate((first, caption), 1):
        draft(js, text)
        if i == 2:
            select(js, 1)
            wait("!!document.querySelector('.reader-image-thumb')")
        tap('#terminal-review')
        assert js("!document.querySelector('.reader-review')")
        wait(f"document.querySelectorAll('.conversation-pending[data-state=accepted]').length==={i}")
    second = caption + " [image: '/workspace/.orrery-input-images/" + 'a'*32 + ".png']"
    assert state['draft'] == second
    if not queued:
        assert js("Array.from(document.querySelectorAll('.conversation-pending .conversation-time'), el=>el.textContent)") == [
            'Sent to terminal', 'Sent to terminal']
    stamp = js('new Date().toISOString()')
    state['events'].extend([
        dict(id='joined', role='user', kind='text', text=first+'\n'+second, ts=stamp),
        dict(id='answer', role='assistant', kind='text', text='The second tile.', ts=stamp)])
    js('OrreryMobileConversation.refresh()')
    wait("!!document.querySelector('[data-id=answer]')", 10)
    if os.environ.get('MOBILE_MULTI_IMAGE_CAPTURE_DIR'):
        js("new Promise(resolve=>setTimeout(()=>resolve(true),900))")
        capture(client, 'joined', 'phone')
    assert js("document.querySelectorAll('.conversation-pending').length") == 0
    assert [body['text'] for op, body in state['calls'] if op == 'queue' and body['action'] == 'queue'] == ([first, second] if queued else [])
    assert sum(op == 'commit' for op, _ in state['calls']) == (0 if queued else 2)


@pytest.mark.parametrize('theme', ['dark', 'light'])
def test_multiple_selection_add_remove_and_one_confirmed_send(phone, theme):
    client, js, wait, state = phone
    if theme == 'light':
        js((Path(__file__).resolve().parents[1]/'dashboard/theme_core.js').read_text())
        js("document.documentElement.dataset.colorTheme='light';Object.entries(AgentStackColorThemeCore.deriveWarmPaperLightTheme().cssVariables).forEach(([k,v])=>document.documentElement.style.setProperty(k,v))")
    start(js, wait, state)
    select(js, 3)
    wait("document.querySelectorAll('.reader-image-thumb').length===3&&!document.querySelector('#terminal-image-add').disabled")
    assert len(uploads(state)) == 3
    assert not any(op in {'prepare', 'commit'} for op, _ in state['calls'])
    assert js("document.querySelector('.reader-images').getBoundingClientRect().height<=198")
    wait("[...document.querySelectorAll('.reader-image-thumb')].every(image=>image.naturalWidth===240)")
    js("new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))")
    capture(client, theme, 'three')
    select(js, 1)
    wait("document.querySelectorAll('.reader-image-thumb').length===4&&!document.querySelector('#terminal-image-add').disabled")
    js("document.querySelectorAll('.reader-image-remove')[1].click()")
    assert js("document.querySelectorAll('.reader-image-thumb').length") == 3
    assert js("document.querySelector('#terminal-text').value") == 'Compare these'
    assert js("revokedURLs.length") == 1
    paths = [state['image_paths'][i] for i in (0, 2, 3)]
    expected = 'Compare these '+ ' '.join("[image: '"+path+"']" for path in paths)
    assert js("document.querySelector('.reader-input-count').textContent") == str(len(expected.encode()))+' / 4096 bytes'
    js("window.sentDraftUrls=attachmentURLs.slice()")
    js("document.querySelector('#terminal-review').click()")
    wait("document.querySelector('.reader-receipt.accepted')!==null")
    assert state['draft'] == expected
    assert sum(op == 'commit' for op, _ in state['calls']) == 1
    assert js("sentDraftUrls.every(url=>revokedURLs.includes(url))")
    assert js("document.querySelectorAll('.reader-image-thumb').length") == 0
    wait("[...document.querySelectorAll('.conversation-pending img')].filter(img=>img.naturalWidth===240).length===3")
    assert not js("document.querySelector('.conversation-pending').textContent.includes('.orrery-input-images')")
    assert [upload['label'] for upload in uploads(state)] == ['image-0.png','image-1.png','image-2.png','image-0.png']
    capture(client,theme,'pending')
    state['events']=[dict(id='recorded-images',kind='text',role='user',text=expected,
                          input_display_text='Compare these',ts='2026-01-23T00:00:00Z')]
    wait("!!document.querySelector('[data-id=recorded-images]')&&!document.querySelector('.conversation-pending')",10)
    assert js("attachmentURLs.every(url=>revokedURLs.includes(url))")



@pytest.mark.parametrize('theme', ['dark', 'light'])
def test_attachment_only_reference_keeps_thread_until_the_record(phone, theme):
    client, js, wait, state = setup(phone, 'First quoted line.\n\nSecond | Reply: quoted line.')
    if theme == 'light':
        js((Path(__file__).resolve().parents[1]/'dashboard/theme_core.js').read_text())
        js("document.documentElement.dataset.colorTheme='light';Object.entries(AgentStackColorThemeCore.deriveWarmPaperLightTheme().cssVariables).forEach(([k,v])=>document.documentElement.style.setProperty(k,v))")
    start(js, wait, state)
    wait("document.querySelector('[data-id=reference]')!==null&&OrreryMobileTerminal.canReference()")
    stage(client, js, wait, all_text=True)
    draft(js, '')
    select(js, 1)
    wait("document.querySelectorAll('.reader-image-thumb').length===1&&!document.querySelector('#terminal-review').disabled")
    js("""window.releaseCommit=null;
      const fetchBeforeCommit=fetch;window.fetch=async(...args)=>{
        const result=await fetchBeforeCommit(...args);
        return String(args[0]).endsWith('/commit')?new Promise(resolve=>{releaseCommit=()=>resolve(result)}):result;
      }""")
    js("document.querySelector('#terminal-review').click()")
    wait("Boolean(releaseCommit&&document.querySelector('.conversation-pending .conversation-thumbnail-image')?.naturalWidth===240)")
    js("window.sendingRow=document.querySelector('.conversation-pending')")
    assert js("sendingRow.dataset.state") == 'sending'
    assert js("!!sendingRow.querySelector('.conversation-reply-reference')")
    assert js("!sendingRow.textContent.includes('Recorded message:')&&!sendingRow.textContent.includes('.orrery-input-')")
    capture(client, theme, 'reference-attachment')
    js("releaseCommit()")
    wait("sendingRow.dataset.state==='accepted'")
    assert js("sendingRow===document.querySelector('.conversation-pending')")
    sent = state['draft']
    assert '\n' not in sent and 'Second | Reply: quoted line.' in sent
    caption, marker = sent.rsplit(' | Reply:', 1)
    assert marker.startswith(" [image: '")
    state['events'].append(dict(id='reference-image', kind='text', role='user', text=sent,
                         input_display_text=caption+' | Reply:', ts='2026-01-23T00:00:00Z',
                         files=[dict(kind='image', label='Chart.png', ref='a'*32)], shown=True))
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("!!document.querySelector('[data-id=reference-image] .conversation-reply-reference')&&!sendingRow.isConnected")
    assert js("attachmentURLs.every(url=>revokedURLs.includes(url))")
    assert sum(op == 'commit' for op, _ in state['calls']) == 1


def test_limit_and_invalid_batch_preserve_existing_selection(phone):
    _, js, wait, state = phone
    start(js, wait, state)
    select(js, 1, invalid=True)
    wait("document.querySelector('.terminal-message').textContent.includes('JPEG')")
    assert not uploads(state)
    select(js, 10)
    wait("document.querySelectorAll('.reader-image-thumb').length===10")
    wait("document.querySelector('.terminal-message').textContent===''", 10)
    assert js("document.querySelector('#terminal-image-add').disabled")
    select(js, 1)
    wait("document.querySelector('.terminal-message').textContent.includes('10 images')")
    assert len(uploads(state)) == 10
    assert js("document.querySelectorAll('.reader-image-thumb').length") == 10
    js("document.querySelector('.reader-image-remove').click()")
    assert not js("document.querySelector('#terminal-image-add').disabled")
    assert js("document.querySelector('#terminal-text').value") == 'Compare these'
    assert not any(op in {'prepare', 'commit'} for op, _ in state['calls'])


def test_failure_in_second_preserves_siblings_and_blocks_partial_send(phone):
    _, js, wait, state = phone
    start(js, wait, state)
    state.update(image_error='image_folder_full', image_error_at=2)
    select(js, 3)
    wait("document.querySelector('.upload-note')?.textContent.includes('50 images') && document.querySelectorAll('.reader-image-thumb').length===2")
    assert len(uploads(state)) == 3
    js("document.querySelector('#terminal-review').click()")
    assert not any(op in {'prepare', 'commit'} for op, _ in state['calls'])
    assert js("document.querySelector('#terminal-text').value") == 'Compare these'
    js("document.querySelector('.upload-retry').click()")
    wait("document.querySelectorAll('.reader-image-thumb').length===3")
    assert [u['label'] for u in uploads(state)] == ['image-0.png','image-1.png','image-2.png','image-1.png']
    js("document.querySelector('#terminal-review').click()")
    wait("!!document.querySelector('.reader-receipt.accepted')")
    assert state['draft'].count('[image:') == 3
    assert sum(op=='commit' for op,_ in state['calls']) == 1


@pytest.mark.parametrize('change', ['close', 'agent'])
def test_second_upload_cannot_restore_attachments_after_target_change(phone, change):
    _, js, wait, state = phone
    start(js, wait, state)
    from mobile_reader_browser import hold_image_response
    hold_image_response(js, attempt=2)
    select(js, 3)
    wait("!!window.releaseImage")
    assert js("attachmentURLs.length") == 3
    if change == 'close':
        js("OrreryMobileTerminal.close()")
    else:
        state['targets'] = [dict(choice='fixture-choice', name='SampleAgent', pane_label='Window 0 · pane 0', revision='changed-revision', mail_instance_id='b'*32, mail_agent_id=8)]
        wait("document.querySelector('.terminal-message').textContent.includes('Pane changed')", 8)
    js("releaseImage();new Promise(resolve=>setTimeout(resolve,100))")
    assert len(uploads(state)) == 2
    # The finished image stays with the unsent draft; closing drops it.
    kept = int(change == 'agent')
    assert js("attachmentURLs.length") == 3 and js("revokedURLs.length") == 3 - kept
    assert js("document.querySelectorAll('.reader-image-thumb').length") == kept
    assert not any(op in {'prepare', 'commit'} for op, _ in state['calls'])


def test_upload_deadline_moves_only_with_bytes_and_ends_on_stall(phone):
    _, js, wait, state = phone
    start(js, wait, state)
    js("""(()=>{
      const schedule=window.setTimeout, cancel=window.clearTimeout;
      window.deadlines=new Map();
      window.setTimeout=(fn,ms,...args)=>{
        const id=schedule(fn,ms,...args);
        if(ms===30000)deadlines.set(id,fn);
        return id;
      };
      window.clearTimeout=id=>{deadlines.delete(id);cancel(id)};
      XMLHttpRequest.prototype.send=function(){window.pendingUpload=this;this.abort=()=>this.onabort()};
    })()""")
    select(js, 1)
    wait('!!window.pendingUpload')
    assert js("""(()=>{
      const id=()=>Array.from(deadlines.keys()).at(-1);
      const before=id();
      pendingUpload.upload.onprogress({loaded:10});
      const moved=id();
      pendingUpload.upload.onprogress({loaded:10});
      const ok=before!==undefined&&before!==moved&&!deadlines.has(before)&&id()===moved;
      deadlines.get(moved)();
      return ok;
    })()""")
    wait("document.querySelector('.upload-note')?.textContent.includes('Save unconfirmed')")
    assert not uploads(state)
    js("document.querySelector('.upload-row .reader-image-remove').click()")
    assert js("!document.querySelector('.reader-image')&&document.querySelector('#terminal-text').value==='Compare these'")
