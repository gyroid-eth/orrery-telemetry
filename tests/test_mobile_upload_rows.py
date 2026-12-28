"""Phone attachment rows, including the sticker's independent pane lease."""
import asyncio
import json
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import mobile_reader_browser as reader
from mobile_reader_browser import phone, hold_image_response
from test_mobile_multiple_images import start, select, uploads
from test_mobile_preview import png
from test_sticker_attach_browser import start as open_sticker


@pytest.mark.parametrize('phone', [(374, 812)], indirect=True)
@pytest.mark.parametrize('action', ['cancel', 'hide'])
def test_unfinished_rows_hold_send_and_keep_the_draft(phone, action):
    _, js, wait, state = phone
    start(js, wait, state)
    hold_image_response(js)
    select(js, 2)
    wait("!!window.releaseImage")
    assert js("document.querySelectorAll('.upload-row').length") == 2
    js("document.querySelector('#terminal-review').click()")
    assert js("document.querySelector('.upload-note').textContent") == 'Wait for upload'
    if action == 'cancel':
        js("document.querySelector('.upload-row .reader-image-remove').click()")
        js('releaseImage()')
        wait("!!document.querySelector('.reader-image-thumb')")
    else:
        js("""Object.defineProperty(document,'hidden',{configurable:true,value:true});
            document.dispatchEvent(new Event('visibilitychange'));
            delete document.hidden;document.dispatchEvent(new Event('visibilitychange'))""")
        wait("document.querySelectorAll('.upload-retry').length===2")
        assert not js("!!document.querySelector('.reader-image-thumb')")
        js("releaseImage()")
    assert js("document.querySelector('#terminal-text').value") == 'Compare these'
    assert len(uploads(state)) == (2 if action == 'cancel' else 1)
    assert not any(op in ('prepare','commit') for op, _ in state['calls'])


def test_sender_reader_keeps_incomplete_selection(phone):
    _, js, wait, state = phone
    start(js, wait, state)
    state.update(image_error='image_folder_full', image_error_at=2)
    select(js, 2)
    wait("!!document.querySelector('.upload-retry')")
    deck = open_sticker(phone, count=1)
    js("rows[0].key='2'.repeat(32);rows[0].name='OtherAgent';rows[0].revision=++revision;tell()")
    wait("document.querySelector('.sticker-card').innerText.includes('OtherAgent')")
    deck.tap('[title="Open sender Reader"]')
    assert js("OrreryMobileTerminal.current()") == 'SampleAgent'
    assert js("document.querySelector('#terminal-text').value") == 'Compare these'
    assert js("!!document.querySelector('.reader-image-thumb') && !!document.querySelector('.upload-retry')")


@pytest.fixture
def sticker_target(monkeypatch, tmp_path):
    bridge_dir = os.environ.get('ORRERY_DEMO_BRIDGE_ROOT')
    if not bridge_dir:
        pytest.skip('paired cockpit required')
    monkeypatch.syspath_prepend(bridge_dir)
    import mobile_input as mobile

    state = SimpleNamespace(enabled=False, saved=[], previews=0, generation=1)

    async def capture(*args, **kwargs):
        return SimpleNamespace(lines=['ready'])

    bridge = SimpleNamespace(_closed=False, master_fd=99, _incarnation=1, capture_mobile_preview=capture,
                             panes={'%3': SimpleNamespace(height=24,window_index=0,pane_index=0)},
                             config=SimpleNamespace(session='SampleAgent'))

    async def lookup(name):
        return bridge

    async def workspace(row):
        return tmp_path

    def read(bridge, pane, deadline):
        return dict(session=bridge.config.session,pane_id=pane,incarnation=bridge._incarnation,
                    height=24,process=state.generation)

    coordinator = mobile.InputCoordinator(SimpleNamespace(read=read), lookup, enabled=True, image_workspace=workspace)
    base_server = reader.ThreadingHTTPServer

    def server(address, fixture):
        class Handler(fixture):
            def do_GET(self):
                if state.enabled and self.path == '/view/terminal':
                    return self.send(dict(contract=mobile.CONTRACT, epoch=coordinator.epoch))
                return super().do_GET()

            def do_POST(self):
                if not state.enabled or not self.path.startswith('/view/terminal/'):
                    return super().do_POST()
                op = self.path.rsplit('/',1)[1]
                data = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                label = data.pop('label', None)
                data.update(contract=mobile.CONTRACT,owner='fixture@example.invalid',reader_epoch='a'*32)
                try:
                    response = asyncio.run(coordinator.request(op,data,attachment_label=label))
                except mobile.InputRefused:
                    return self.send(dict(error='input_unavailable'),status=403)
                if op == 'preview':
                    state.previews += 1
                if 'path' in response:
                    state.saved.append(response['path'])
                self.send(response)
        return base_server(address, Handler)

    monkeypatch.setattr(reader, 'ThreadingHTTPServer', server)
    return state


@pytest.mark.parametrize('phone', [(374,812)], indirect=True)
@pytest.mark.parametrize('count,changed', [(1,False),(2,False),(1,True)])
def test_sticker_saves_past_the_original_pane_lease(sticker_target, phone, count, changed):
    deck = open_sticker(phone, count=1)
    deck.js("OrreryMobileTerminal.close()")
    sticker_target.enabled = True
    deck.tap('[title=Attach]')
    deck.wait("!!document.querySelector('.sticker-parcel input[type=file]')")
    deck.client.call('Network.enable')
    deck.client.call('Network.emulateNetworkConditions', offline=False, latency=0,
                     downloadThroughput=-1, uploadThroughput=32000)
    before = time.monotonic()
    deck.js("""(()=>{
      const dt=new DataTransfer(),picker=document.querySelector('.sticker-parcel input[type=file]');
      for(let i=0;i<COUNT;i++)dt.items.add(new File([new Uint8Array(DATA),new Uint8Array(800000/COUNT)],'sample.png',{type:'image/png'}));
      picker.files=dt.files;picker.dispatchEvent(new Event('change'));
    })()""".replace('COUNT',str(count)).replace('DATA',json.dumps(list(png()))))
    deck.wait("!!document.querySelector('.sticker-parcel .upload-row')")
    deck.tap('[title="Send reply"]')
    assert not deck.js('window.sent.length')
    deck.wait("document.querySelector('.sticker-parcel progress')?.value>0",8)
    if changed:
        sticker_target.generation += 1
        deck.wait("!!document.querySelector('.sticker-parcel .upload-retry')",18)
        assert not sticker_target.saved
        assert not deck.js('window.sent.length')
        return
    deck.wait("!!document.querySelector('.upload-retry')||!document.querySelector('.upload-row')",65)
    assert deck.js("!document.querySelector('.upload-retry')"), deck.js("document.querySelector('.sticker-parcel').innerText")
    assert time.monotonic()-before > 30
    assert len(sticker_target.saved) == count
    assert all(Path(path).is_file() for path in sticker_target.saved)
    assert sticker_target.previews > count
    deck.tap('[title="Send reply"]')
    deck.wait('window.sent.length===1')
    assert deck.js('window.sent[0].text').count('[image:') == count


@pytest.mark.parametrize('phone', [(374,812)], indirect=True)
@pytest.mark.parametrize('action', ['cancel', 'retry'])
def test_comment_holds_pin_and_retries_without_reselecting(phone, action):
    from test_mobile_show_files_browser import shown
    client, js, wait, state = phone
    client.call('Emulation.setTouchEmulationEnabled', enabled=True)
    shown(state)
    identity = dict(mail_instance_id='12345678-1234-1234-1234-123456789abc', mail_agent_id=42)
    state.update(images=True,files=True,live_identity=identity,image_error='image_folder_full',image_error_at=1,
                 file_preview=dict(ok=True,kind='text',text='## Findings\n\nCompare the samples.',
                                   document_path='/work/notes.md',label='notes.md'))
    js("OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent',"+json.dumps(identity)+")")
    wait("document.querySelector('#terminal-image-add')?.disabled===false && !!document.querySelector('.conversation-chip')")
    js("document.querySelector('.conversation-chip').click()")
    wait("!!document.querySelector('.conversation-preview-markdown p')")
    js("getSelection().selectAllChildren(document.querySelector('.conversation-preview-markdown p'))")
    wait("document.querySelector('.doc-comment-trigger')?.hidden===false")
    js("document.querySelector('.doc-comment-trigger').click()")
    wait("document.activeElement?.classList.contains('doc-comment-input')")
    client.call('Input.insertText', text='Compare')
    js("""HTMLInputElement.prototype.click=function(){window.picker=this};
      document.querySelector('[title="Attach photo or file"]').click()""")
    wait('!!window.picker')
    js("""(()=>{const dt=new DataTransfer();dt.items.add(new File([new Uint8Array(DATA)],'Dune.png',{type:'image/png'}));
      picker.files=dt.files;picker.dispatchEvent(new Event('change'));})()""".replace('DATA',json.dumps(list(png()))))
    wait("!!document.querySelector('.upload-retry')")
    js("document.querySelector('.doc-comment-badge').click()")
    assert js("!!document.querySelector('.upload-retry') && !document.querySelector('.doc-comment-popover').hidden")
    js("document.querySelector('.doc-comment-act.is-primary').click()")
    assert js("!document.querySelector('.doc-comment-popover').hidden")
    assert not any(op=='commit' for op,_ in state['calls'])
    if action == 'cancel':
        js("document.querySelector('.upload-row .reader-image-remove').click()")
        assert js("!document.querySelector('.upload-row') && document.querySelector('.doc-comment-input').value==='Compare'")
        assert not js("OrreryMobileTerminal.attachmentBusy()")
        return
    js("document.querySelector('.upload-retry').click()")
    wait("!!document.querySelector('.doc-comment-att-thumb')")
    js("document.querySelector('.doc-comment-act.is-primary').click();document.querySelector('.conversation-preview-close').click()")
    wait("!!document.querySelector('.pin-card .doc-comment-att')")
    js("document.querySelector('#terminal-review').click()")
    wait("!!document.querySelector('.reader-receipt.accepted')")
    assert sum(op=='commit' for op,_ in state['calls']) == 1
    assert 'Compare' in state['draft'] and state['draft'].count('[image:') == 1


def test_sticker_retry_only_resends_the_failed_file(phone):
    from test_sticker_attach_browser import attached, choose
    phone[3].update(image_error='image_folder_full', image_error_at=2)
    deck = open_sticker(phone, count=1)
    deck.write('Compare')
    choose(deck, 'photo', 'first.png', 'next.png')
    deck.wait("!!document.querySelector('.sticker-parcel .upload-retry')")
    deck.tap('.upload-retry')
    attached(deck, 2)
    assert [item['label'] for item in uploads(phone[3])] == ['first.png','next.png','next.png']
    deck.tap('[title="Send reply"]')
    deck.wait('window.sent.length===1')
    assert deck.js('window.sent[0].text').startswith('Compare ')
