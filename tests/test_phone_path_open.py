
import os
from pathlib import Path

import pytest

from mobile_reader_browser import phone
from test_mobile_pdf_viewer_browser import ANDROID_UA, make_text_pdf
from test_mobile_preview import image, png
from test_phone_read_aloud import silent_webm, tap


@pytest.mark.parametrize('phone', [dict(block_quota=True)], indirect=True)
def test_fullwidth_filename_in_reader(phone):
    import base64
    client, js, wait, state = phone
    path = '/fixture/会の案内（12月）、最終版.md'
    state.update(path_files=[path, '/new.md'], events=[dict(id='body', kind='text', role='assistant', ts='',
                 text=f'資料は{path}、次に\n\n`{path}`。\n\n/旧.md、v1.2は/new.md\n\n/旧.md、v1.2は[新版](https://example.org/x)')],
                 path_previews={path:dict(ok=True, kind='text', text='# December', label='案内.md',
                                         document='d'*32, document_path=path)})
    js("OrreryMobileTerminal.open('SampleAgent')")
    wait("document.querySelector('.conversation-text') && !document.querySelector('[data-path-candidate]')")
    if output:=os.getenv('LINK_SHOT'):
        Path(output).write_bytes(base64.b64decode(client.call('Page.captureScreenshot',format='png')['data']))
    assert js("Array.from(document.querySelectorAll('.conversation-text a'),a=>a.textContent)") == [path]*2+['/new.md','新版']
    assert js("document.querySelector('.conversation-text a[href^=https]').href") == 'https://example.org/x'
    tap(client, js, 'a[data-local-path]')
    wait("document.querySelector('.conversation-preview h1')?.textContent==='December'")


def test_body_media_requires_recorded_card():
    from test_mobile_history import run
    run(r"""
      const label='report.pdf',ref='a'.repeat(32);
      reply=async()=>page(['a','b','c'].map(id=>({...ev(id),role:'assistant',
        files:[{label,ref:id.repeat(32),kind:'file'}]})));
      const root=C.mount('Vega');body.append(root);await settle();
      const box=root.querySelector('.conversation-text'),link=new El('a');
      link.closest=()=>link;box.append(link);
      const click=async path=>{
        link.dataset.localPath=path;
        box.listeners.click({target:link,preventDefault(){},stopPropagation(){}});
        await settle();return root.querySelector('.conversation-preview-status').textContent;
      };
      reply=async url=>({body:{ok:false,error:url.includes('/preview?')?'preview_not_found':'preview_type_denied'}});
      assert.match(await click('/fixture/report.pdf'),/no longer there/);
      const order=()=>fetches.filter(f=>f.url.includes('/preview?')).map(f=>f.url.slice(-1)).join('');
      assert.equal(order(),'cba');
      assert.ok(!fetches.some(f=>f.url.endsWith('/path')));
      fetches.length=0;
      let reopen;
      doc.querySelector=()=>true;
      context.OrreryMobileTerminal={pinKey:()=> 'key',hasPins:()=>true};
      context.OrreryMobileDocComments={renderCard:opts=>{reopen=opts.open;}};
      C.refreshPins();await settle();
      reply=async()=>({status:410,body:{}});
      reopen({id:'pin',source:{label,ref},path:'/fixture/report.pdf'});await settle();
      assert.equal(order(),'acb','expired pin first, then remaining cards newest first');
      assert.match(await click('/fixture/other.pdf'),/file card/);
      assert.ok(!fetches.some(f=>f.url.endsWith('/path')));
      reply=async()=>({body:{ok:false,error:'preview_path_denied'}});
      assert.match(await click('/outside/note.md'),/outside the agent/);
      reply=async()=>({body:{ok:false,error:'preview_unavailable'}});
      assert.match(await click('/fixture/missing.png'),/still exists/);
    """)


def test_preview_routes_allowed():
    from dashboard import mobile_relay, server
    from agentstack_mail.peer_mail import validate_relay_target
    for method, target in [('POST', 'path'), ('GET', 'preview'), ('GET', 'document-media')]:
        path = '/view/conversation/' + target
        if method == 'GET':
            path += '?name=SampleAgent&ref=' + 'a'*32
        for validate in (mobile_relay._validate_peer_relay_target, server._validate_peer_relay_target,
                         validate_relay_target):
            assert validate(method, path)
            assert not validate('POST', '/view/conversation/path?click=1')


@pytest.mark.parametrize('phone', [dict(block_quota=True)], indirect=True)
@pytest.mark.parametrize('remote', [False, True])
@pytest.mark.parametrize('ext', ['pdf', 'webm', 'md', 'png'])
def test_body_path(phone, remote, ext):
    client, js, wait, state = phone
    client.call('Network.setUserAgentOverride', userAgent=ANDROID_UA)
    label = 'report.' + ext
    path = '/fixture/' + label
    shown = '~/' + label if remote else path
    media = ext in ('pdf', 'webm')
    preview = dict(ok=True, label=label, document_path=path, media_ref='e'*32,
                   kind='pdf' if ext=='pdf' else 'video', mime='application/pdf' if ext=='pdf' else 'video/webm')
    if ext == 'pdf':
        state['pdf_bytes'] = make_text_pdf(1)
    elif ext == 'webm':
        state['silent_video'] = silent_webm(js)
        if bridge := os.getenv('VISUAL_BRIDGE'):
            script = Path(bridge) / 'conversation_video_region.js'
            state['visual_assets'] = {'/view/visual/'+script.name: script.read_bytes()}
    state.update(reader_peer='sample', path_files=[shown], path_targets={shown:path},
                 previews={'a'*32: dict(preview, document_path='/other/'+label, media_ref='f'*32),
                           'b'*32: preview},
                 events=[dict(id='body', kind='text', role='assistant', ts='', text=f'Read `{shown}` or `docs/{label}`',
                              files=[dict(kind='file', label=label, ref=r*32) for r in 'ab'] if media else [])],
                 path_previews={path: dict(ok=False, error='preview_type_denied') if media else
                                image(png(64, 32), width=64, height=32, label=label) if ext=='png' else
                                dict(ok=True, kind='text', text='# Test', label=label, document='d'*32,
                                     document_path=path)})
    js("OrreryMobileTerminal.open('SampleAgent')")
    prefix = '/view/peer-relay/sample' if remote else ''
    if remote:
        js("""const parent=document.querySelector('#conversation').parentNode;
            parent.append(OrreryMobileConversation.mount(
            'SampleAgent',{relayPrefix:'/view/peer-relay/sample',baseName:'SampleAgent'}))""")
    wait("!!document.querySelector('a[data-local-path]')")
    assert js("Array.from(document.querySelectorAll('a[data-local-path]'),a=>a.dataset.localPath)") == [path]
    assert js("document.querySelector('a[data-local-path]').textContent") == shown
    tap(client, js, 'a[data-local-path]')
    if ext == 'webm':
        wait("document.querySelector('.conversation-preview video')?.videoWidth===32")
        assert any(p.startswith(prefix+'/view/conversation/document-media?') and 'e'*32 in p for p in state['get_calls'])
        if state.get('visual_assets'):
            wait("!!document.querySelector('.conversation-preview-add-video-note')")
    if ext != 'webm' or state.get('visual_assets'):
        wait("document.querySelector('.conversation-preview-status')?.textContent==='' || "
             "document.querySelector('.conversation-preview-status')?.textContent.includes('cannot')")
        assert js("document.querySelector('.conversation-preview-status').textContent") == ''
    selector = {'pdf': '.pdf-text-span', 'webm': 'video', 'md': '.conversation-preview-markdown h1',
                'png': '.conversation-preview-image'}[ext]
    wait(f"!!document.querySelector('.conversation-preview {selector}')")
    assert prefix+'/view/conversation/path' in state['post_paths']
    if media:
        assert any(p.startswith(prefix+'/view/conversation/preview?') and 'b'*32 in p for p in state['get_calls'])
        assert not any('f'*32 in p for p in state['get_calls'])
    if ext in ('pdf', 'md'):
        wait("!!document.querySelector('.read-document')")
    if media:
        tap(client, js, '.conversation-preview-close')
        state['previews']['b'*32] = dict(preview, document_path='/other/'+label)
        tap(client, js, 'a[data-local-path]')
        wait("document.querySelector('.conversation-preview-status')?.textContent.includes('file card')")
        assert not js("document.querySelector('.conversation-preview video, .conversation-preview .pdf-viewer-pages')")
        if remote:
            assert not any('?click=1' in p for p in state['post_paths'])
            return
        tap(client, js, '.conversation-preview-close')
        state['clicked_ref'] = 'd'*32
        state['previews']['d'*32] = preview
        tap(client, js, 'a[data-local-path]')
        wait(f"!!document.querySelector('.conversation-preview {selector}')")
        assert state['clicks'] == [dict(name='SampleAgent', event='body', path=path)]


@pytest.mark.parametrize('phone', [dict(block_quota=True)], indirect=True)
def test_pdf_path_without_any_card(phone):
    client, js, wait, state = phone
    client.call('Network.setUserAgentOverride', userAgent=ANDROID_UA)
    path = '/fixture/only.pdf'
    state.update(path_files=[path], clicked_ref='d'*32, pdf_bytes=make_text_pdf(1),
                 events=[dict(id='42', kind='text', role='assistant', ts='', text=path)],
                 previews={'d'*32: dict(ok=True, label='only.pdf', document_path=path,
                                        media_ref='e'*32, kind='pdf', mime='application/pdf')})
    js("OrreryMobileTerminal.open('SampleAgent')")
    wait("!!document.querySelector('a[data-local-path]')")
    assert 'clicks' not in state
    tap(client, js, 'a[data-local-path]')
    wait("!!document.querySelector('.conversation-preview .pdf-text-span')")
    assert state['clicks'] == [dict(name='SampleAgent', event='42', path=path)]
