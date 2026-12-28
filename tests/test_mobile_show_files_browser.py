"""実ブラウザの会話内画像、既存chip、拡大、遅い応答の破棄を確認する。"""
import base64
import json
import io
import os
from pathlib import Path
import time

import pytest

from mobile_reader_browser import ROOT, phone  # noqa: F401
from test_mobile_preview import image, png
from test_mobile_show_files import (
    EXAMPLE1_FILES, projected_example1_history, projected_example2_history,
    projected_show_files_history,
)


def shown(state):
    from PIL import Image, ImageDraw
    chart=Image.new('RGBA',(640,320),'#f0eee7')
    draw=ImageDraw.Draw(chart)
    for x in range(40,610,80):draw.line((x,25,x,280),fill='#d1cbbf')
    for y in range(40,281,60):draw.line((40,y,610,y),fill='#d1cbbf')
    for x,h,label in [(110,80,'512'),(280,160,'4K'),(450,230,'16K')]:
        draw.rectangle((x,280-h,x+65,280),fill='#6a8899')
        draw.text((x+15,290),label,fill='#263038')
    data=io.BytesIO();chart.save(data,format='PNG')
    state['file_preview']=image(data.getvalue(),width=640,height=320)
    state['events']=[
        dict(id='before',kind='text',role='assistant',text='比較の画像を表示します。',ts='2026-01-01T08:45:00Z'),
        dict(id='shown',kind='tool',role='assistant',text='mcp__orrery_mail__show_files',shown=True,ts='2026-01-01T08:45:30Z',files=[
            dict(label='chart.png',kind='image',ref='b'*32),dict(label='notes.md',kind='file',ref='c'*32)]),
        dict(id='after',kind='text',role='assistant',text='画像をタップすると拡大します。',ts='2026-01-01T08:46:00Z')]


@pytest.mark.parametrize('phone', [(820, 1180)], indirect=True)
@pytest.mark.parametrize('changed', [False, True])
def test_expired_image_outside_latest_page(phone, changed):
    client, js, wait, state = phone
    shown(state)
    old = state['events'][1]
    old.update(id='312:0:0', step=dict(id='1'*32, phase='call', tool=old['text']))
    state['provider'] = 'claude'
    js('OrreryMobileTerminal.open("SampleAgent")')
    wait("document.querySelector('.conversation-thumbnail-image')?.naturalWidth===320", 8)
    new = dict(old, files=[dict(old['files'][0], ref='d'*32), old['files'][1]])
    if changed:
        new['step'] = dict(old['step'], id='2'*32)
    state.update(events=[dict(state['events'][-1], id=str(i)) for i in range(40)],
                 older='a'*32, conversation_pages={'a'*32: dict(events=[new], older=None)},
                 previews={'b'*32: dict(ok=False, error='preview_expired'), 'd'*32: state['file_preview']})
    x, y = js("""(()=>{const r=document.querySelector('.conversation-thumbnail').getBoundingClientRect();
                return [r.x+r.width/2,r.y+r.height/2]})()""")
    client.call('Emulation.setTouchEmulationEnabled', enabled=True)
    client.call('Input.dispatchTouchEvent', type='touchStart', touchPoints=[dict(x=x, y=y, id=1)])
    client.call('Input.dispatchTouchEvent', type='touchEnd', touchPoints=[])
    if changed:
        wait("document.querySelector('.conversation-preview-status')?.textContent.includes('expired')")
    else:
        wait("document.querySelector('.conversation-preview-image')?.naturalWidth===640")
    assert any('page='+'a'*32 in url for url in state['get_calls'])
    assert any('ref='+'d'*32 in url for url in state['get_calls']) is not changed


@pytest.mark.parametrize('theme',['dark','light'])
def test_shown_image_is_outside_folded_tools_and_opens_existing_preview(phone,theme):
    client,js,wait,state=phone
    shown(state)
    js('OrreryMobileTerminal.open("SampleAgent")')
    wait("document.querySelector('.conversation-thumbnail-image')?.naturalWidth===320",8)
    assert js("document.querySelector('[data-id=shown]').hidden")
    assert js("document.querySelector('[data-shown-for=shown]').hidden===false")
    assert js("document.querySelector('[data-id=shown] .conversation-files')===null")
    assert js("document.querySelectorAll('.conversation-list .conversation-chip').length") == 1
    assert js("document.querySelector('[data-shown-for=shown]').innerText.includes('notes.md')")
    assert js("document.querySelector('[data-shown-for=shown] .conversation-chip').tagName")== 'BUTTON'
    js("document.querySelector('[data-shown-for=shown] .conversation-chip').click()")
    wait("document.querySelector('.conversation-preview-image')?.naturalWidth===640")
    js("document.querySelector('.conversation-preview-close').click()")
    assert any('thumbnail=1' in path for path in state['get_calls'])
    js((ROOT/'dashboard/theme_core.js').read_text())
    js((ROOT/'dashboard/theme_controller.js').read_text())
    js("AgentStackColorTheme.apply({preference:"+json.dumps(theme)+",resolved:"+json.dumps(theme)+"})")
    out=os.environ.get('ORRERY_SHOW_FILES_SCREENSHOTS')
    if out:
        Path(out).mkdir(parents=True,exist_ok=True)
        Path(out,f'{theme}-inline.png').write_bytes(base64.b64decode(client.call('Page.captureScreenshot',format='png')['data']))
    js("document.querySelector('.conversation-thumbnail').focus()")
    if theme=='light':
        client.call('Input.dispatchKeyEvent',type='keyDown',key='Enter',code='Enter',windowsVirtualKeyCode=13)
        client.call('Input.dispatchKeyEvent',type='char',text='\r',unmodifiedText='\r',key='Enter',windowsVirtualKeyCode=13)
        client.call('Input.dispatchKeyEvent',type='keyUp',key='Enter',code='Enter',windowsVirtualKeyCode=13)
    else:js("document.querySelector('.conversation-thumbnail').click()")
    wait("document.querySelector('.conversation-preview-image')?.naturalWidth===640")
    if out:Path(out,f'{theme}-expanded.png').write_bytes(base64.b64decode(client.call('Page.captureScreenshot',format='png')['data']))
    assert any('/view/conversation/preview?' in p and 'thumbnail' not in p for p in state['get_calls'])
    if theme=='light':
        client.call('Input.dispatchKeyEvent',type='keyDown',key='Escape',code='Escape',windowsVirtualKeyCode=27)
        client.call('Input.dispatchKeyEvent',type='keyUp',key='Escape',code='Escape',windowsVirtualKeyCode=27)
    else:js("document.querySelector('.conversation-preview-close').click()")
    wait("document.querySelector('.conversation-preview')===null")
    assert js("document.activeElement.classList.contains('conversation-thumbnail')")
    before=len([p for p in state['get_calls'] if 'thumbnail=1' in p])
    time.sleep(5.2)
    assert len([p for p in state['get_calls'] if 'thumbnail=1' in p])==before
    js("document.querySelector('.conversation-tool-group').click()")
    assert js("document.querySelector('[data-id=shown]').hidden===false")


def test_thumbnail_background_retry_and_close_ignore_late_response(phone):
    client,js,wait,state=phone
    shown(state)
    js("window.realFetch=fetch;window.thumbReleases=[];window.fetch=async(...a)=>{const r=await realFetch(...a);if(String(a[0]).includes('thumbnail=1'))await new Promise(resolve=>thumbReleases.push(resolve));return r};OrreryMobileTerminal.open('SampleAgent')")
    wait('thumbReleases.length===1',8)
    js("window.isHidden=true;Object.defineProperty(document,'hidden',{configurable:true,get:()=>isHidden});document.dispatchEvent(new Event('visibilitychange'));isHidden=false;document.dispatchEvent(new Event('visibilitychange'));thumbReleases[0]()")
    wait('thumbReleases.length===2')
    js("window.oldImage=document.querySelector('.conversation-thumbnail-image');OrreryMobileTerminal.close();thumbReleases.forEach(f=>f())")
    wait("document.querySelector('.conversation-thumbnail-image')===null")
    assert js("oldImage.getAttribute('src')")==''


def test_ordinary_paths_and_ungranted_images_do_not_auto_load(phone):
    client,js,wait,state=phone
    state['events']=[dict(id='plain',kind='text',role='assistant',text='/private/example/not-shown.png',ts=''),
        dict(id='read',kind='tool',role='assistant',text='Read',ts='',files=[dict(label='read.png',kind='image',ref='b'*32)]),
        dict(id='ungranted',kind='tool',role='assistant',text='mcp__orrery_mail__show_files',shown=True,ts='',files=[dict(label='unavailable.png',kind='image')])]
    js("OrreryMobileTerminal.open('SampleAgent')")
    wait("document.querySelector('[data-id=plain]')!==null")
    assert js("document.querySelector('.conversation-thumbnail')===null")
    assert js("document.querySelector('.conversation-path-preview')===null")
    assert not any('thumbnail=1' in p for p in state['get_calls'])


@pytest.mark.parametrize('demo', [False, True])
def test_standalone_image_path_opens_existing_preview_on_tap(phone, demo):
    _, js, wait, state = phone
    path = '/fixtures/Fixture Key/図 (draft).PNG'
    ref = 'a' * 32
    state['file_preview'] = image()
    state['events'] = [
        dict(id='figure', kind='text', role='assistant', ts='',
             text=f'Here is the figure.\n{path}\n\nSee {path}\n\n`{path}`\n\n[Link]({path})',
             markdown_images=[dict(target=path, ref=ref)]),
        dict(id='plain', kind='text', role='assistant', ts='', text=path),
        dict(id='user', kind='text', role='user', ts='', text=path,
             markdown_images=[dict(target=path, ref=ref)]),
    ]
    if demo:
        if not os.environ.get('ORRERY_DEMO_BRIDGE_ROOT'):
            pytest.skip('paired Demo scripts required')
        state['demo'] = dict(version=1, supported=True, on=True, words=['Fixture Key', 'draft'],
                             identity=dict(users=['fixture-user'], hosts=['fixture-host']))
        js('OrreryMobileDemo.refresh()')
        wait("Boolean(OrreryDemo?.on)")
    js("OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent')")
    wait("document.querySelector('.conversation-path-preview')!==null")
    button = "document.querySelector('.conversation-path-preview')"
    assert js("document.querySelectorAll('.conversation-path-preview').length") == 1
    assert js(f"{button}.closest('[data-id]').dataset.id") == 'figure'
    if demo:
        wait(f"!{button}.textContent.includes('Fixture Key')&&!{button}.getAttribute('aria-label').includes('draft')")
    else:
        assert js(f"{button}.textContent") == path
    assert not any('/preview?' in p for p in state['get_calls'])
    js(f"{button}.focus();{button}.click()")
    wait("document.querySelector('.conversation-preview-image')?.naturalWidth===3")
    assert [p for p in state['get_calls'] if '/preview?' in p] == [
        '/view/conversation/preview?name=SampleAgent&ref='+ref]
    if demo:
        wait("!document.querySelector('.conversation-preview-image').alt.includes('draft')")
    js("document.querySelector('.conversation-preview-close').click()")
    assert js(f"document.activeElement==={button}")


def test_markdown_images_use_event_refs_in_reader_and_mail(phone):
    _, js, wait, state = phone
    local = '/private/tmp/plot.png'
    home = '~/reports/図 1.JPEG'
    missing = '/private/tmp/missing.png'
    remote = 'https://fixture.invalid/remote (draft).png'
    expired = '/private/tmp/expired.png'
    raw_html = '<img src="https://fixture.invalid/raw.png">'
    state['events'] = [
        dict(id='markdown', kind='text', role='assistant', ts='',
             text=f'![Chart]({local})\n\n![Missing]({missing})\n\n![Expired]({expired})\n\n![Online](<{remote}>)\n\n{raw_html}',
             markdown_images=[dict(target=local, ref='a'*32), dict(target=expired, ref='c'*32)]),
        dict(id='markdown-mail', kind='mail', role='assistant', ts='',
             mail=[dict(direction='received', subject='With chart', sender='Vega', recipients=['SampleAgent'],
                        coverage='complete', body=f'![図](<{home}>)')],
             markdown_images=[dict(target=home, ref='b'*32)]),
    ]
    state['file_preview'] = image()
    # Exercise the existing fallback when the shared Chrome does not schedule
    # IntersectionObserver frames. Viewport deferral is tested independently.
    js("""window.IntersectionObserver=undefined;window.lastFetch=window.fetch;window.expireExpanded=false;
          window.fetch=async (...args)=>{
            const url=new URL(args[0],location.href);
            if(url.searchParams.get('ref')==='c'.repeat(32)&&!url.searchParams.has('thumbnail')&&expireExpanded)
              return new Response(JSON.stringify({ok:false,error:'preview_expired'}),{status:410});
            return lastFetch(...args);
          };
          OrreryMobileTerminal.close();""")
    wait("!document.querySelector('#terminal-sheet').open")
    js("OrreryMobileTerminal.open('SampleAgent')")
    wait("document.querySelector('[data-id=markdown] .conversation-markdown-image img')?.naturalWidth===3")
    assert js("document.querySelector('[data-id=markdown] .conversation-markdown-image').getAttribute('aria-label')") == 'Open image: Chart'
    assert js("document.querySelector('[data-id=markdown] .conversation-markdown-image .conversation-thumbnail-status').hidden")
    assert js("Array.from(document.querySelectorAll('[data-id=markdown] .markdown-image')).map(e=>e.textContent)") == [
        f'Missing ({missing})', f'Online · {remote}']
    link = "document.querySelector('[data-id=markdown] a.markdown-image')"
    assert js(f"[{link}.href,{link}.rel,{link}.referrerPolicy]") == [
        remote.replace(' ', '%20'), 'noopener noreferrer', 'no-referrer']
    assert js("document.querySelector('[data-id=markdown] .conversation-text').textContent.includes(" + json.dumps(raw_html) + ")")
    assert js("document.querySelector('[data-id=markdown] img[src^=https]')===null")
    assert js("performance.getEntriesByType('resource').every(e=>!e.name.startsWith('https://fixture.invalid/'))")
    assert not any('ref=' + 'b'*32 in p for p in state['get_calls'])

    js("document.querySelector('[data-id=markdown] .conversation-markdown-image').click()")
    wait("document.querySelector('.conversation-preview-image')?.naturalWidth===3")
    js("document.querySelector('.conversation-preview-close').click()")

    wait("Array.from(document.querySelectorAll('[data-id=markdown] .conversation-markdown-image img')).every(img=>img.naturalWidth===3)")
    js("expireExpanded=true; document.querySelectorAll('[data-id=markdown] .conversation-markdown-image')[1].click()")
    wait("document.querySelector('.conversation-preview-status')?.textContent.includes('expired')")
    assert js("document.querySelectorAll('[data-id=markdown] .conversation-markdown-image')[1].textContent").startswith(f'Expired ({expired})')
    assert js("document.querySelectorAll('[data-id=markdown] .conversation-markdown-image img')[1].hidden")
    js("document.querySelector('.conversation-preview-close').click()")

    js("document.querySelector('[data-id=markdown-mail] .conversation-mail-toggle').click()")
    wait("document.querySelector('[data-id=markdown-mail] .conversation-markdown-image img')?.naturalWidth===3")
    assert js("document.querySelector('[data-id=markdown-mail] .conversation-markdown-image img').alt") == '図'
    preview_paths = [p for p in state['get_calls'] if p.startswith('/view/conversation/preview?')]
    assert any('ref=' + 'a'*32 in p and 'thumbnail=1' not in p for p in preview_paths)
    assert any('ref=' + 'b'*32 in p and 'thumbnail=1' in p for p in preview_paths)
    assert all('path=' not in p for p in preview_paths)


def test_offscreen_thumbnail_waits_until_the_reader_scrolls_to_it(phone):
    client,js,wait,state=phone
    shown(state)
    state['events']=state['events'][1:2]+[
        dict(id='text'+str(i),kind='text',role='assistant',text='続きの記録です。\n'*3,ts='') for i in range(30)]
    js("OrreryMobileTerminal.open('SampleAgent')")
    wait("document.querySelector('[data-id=text29]')!==null")
    assert not any('thumbnail=1' in p for p in state['get_calls'])
    js("document.querySelector('.conversation-list').scrollTop=0")
    wait("document.querySelector('.conversation-thumbnail-image')?.naturalWidth===320")


def test_bare_backtick_and_markdown_paths_open_the_existing_preview(phone, tmp_path):
    _, js, wait, state = phone
    note = tmp_path / '資料 (draft).md'
    note.write_text('# Notes\n\nBody\n')
    picture = tmp_path / '図 1.PNG'
    picture.write_bytes(png(640, 320))
    home = '~/notes/図.md'
    home_target = '/home/fixture/notes/図.md'
    state['path_files'] = [str(note), home, str(picture)]
    state['path_targets'] = {home: home_target}
    state['path_previews'] = {
        str(note): dict(ok=True, kind='text', mime='text/plain', text='# Notes\n\nBody\n',
                        label=note.name, truncated=False, document='c' * 32,
                        document_path=str(note)),
        home_target: dict(ok=True, kind='text', mime='text/plain', text='# Home note\n',
                          label='図.md', truncated=False, document='d' * 32, document_path=home_target),
        str(picture): image(png(640, 320), width=640, height=320, label=picture.name),
    }
    state['events'] = [dict(id='paths', kind='text', role='assistant', ts='',
                            text=f'本文 {note} と `{home}`。\n\n[資料](<{note}>)\n\n{picture}')]
    js("OrreryMobileTerminal.open('SampleAgent')")
    wait("document.querySelectorAll('[data-id=paths] a[data-local-path]').length>=4", 8)
    assert js("Array.from(document.querySelectorAll('[data-id=paths] a[data-local-path]'))"
              ".map(a=>a.dataset.localPath)") == [str(note), home_target, str(note), str(picture)]
    assert any(call.get('texts') and str(note) in call['texts'][0] for call in state.get('path_calls', []))
    js("Array.from(document.querySelectorAll('[data-id=paths] a[data-local-path]'))"
       ".find(a=>a.textContent==='資料').click()")
    wait("document.querySelector('.conversation-preview-markdown h1')?.textContent==='Notes'")
    js("document.querySelector('.conversation-preview-close').click()")
    js("Array.from(document.querySelectorAll('[data-id=paths] a[data-local-path]'))"
       ".find(a=>a.dataset.localPath.endsWith('.PNG')).click()")
    wait("document.querySelector('.conversation-preview-image')?.naturalWidth===640")
    assert js("document.querySelector('.conversation-preview').getAttribute('aria-label')") == 'Preview of 図 1.PNG'


def test_long_inline_code_path_with_japanese_punctuation_opens_the_file(phone, tmp_path):
    _, js, wait, state = phone
    folder = tmp_path
    for name in ('長い資料、その一 と ノート', '続きの、資料 その二 と メモ'):
        folder = folder / (name + 'あ' * 60)
    folder.mkdir(parents=True)
    note = folder / '最終 (draft).md'
    note.write_text('# Notes\n\nBody\n')
    path = str(note)
    assert len(path) > 150 and '、' in path and ' ' in path
    state['path_files'] = [path]
    state['path_previews'] = {
        path: dict(ok=True, kind='text', mime='text/plain', text='# Notes\n\nBody\n',
                   label=note.name, truncated=False, document='e' * 32, document_path=path),
    }
    state['events'] = [dict(id='code', kind='text', role='assistant', ts='', text=f'`{path}`')]
    js("OrreryMobileTerminal.open('SampleAgent')")
    wait("document.querySelector('[data-id=code] a[data-local-path]')!==null", 8)
    link = "document.querySelector('[data-id=code] a[data-local-path]')"
    assert js(f"{link}.dataset.localPath") == path
    assert js(f"{link}.closest('code')!==null") is True
    assert js(f"{link}.textContent") == path
    js(f"{link}.click()")
    wait("document.querySelector('.conversation-preview-markdown h1')?.textContent==='Notes'")
    assert [call['path'] for call in state['path_calls'] if 'path' in call] == [path]


def test_demo_masks_code_paths_but_opens_the_original(phone, tmp_path):
    if not os.environ.get('ORRERY_DEMO_BRIDGE_ROOT'):
        pytest.skip('paired Demo scripts required')
    _, js, wait, state = phone
    note = tmp_path / '資料 (draft).md'
    note.write_text('# Notes\n\nBody\n')
    masked = '/home/fixture/21_Coding Projects/shot.md'
    state['path_files'] = [str(note), masked]
    state['path_previews'] = {
        str(note): dict(ok=True, kind='text', mime='text/plain', text='# Notes\n\nBody\n',
                        label=note.name, truncated=False),
        masked: dict(ok=True, kind='text', mime='text/plain', text='# Home note\n',
                     label='shot.md', truncated=False),
    }
    state['events'] = [dict(id='paths', kind='text', role='assistant', ts='',
                            text=f'本文 `{note}` と `{masked}`、`/compact`。')]
    state['demo'] = dict(version=1, supported=True, on=True, words=[],
                         identity=dict(users=['fixture'], hosts=['fixture-host']))
    js('OrreryMobileDemo.refresh()')
    wait("Boolean(OrreryDemo?.on)")
    js("OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent')")
    wait("document.querySelectorAll('[data-id=paths] a[data-local-path]').length===2", 8)
    assert js("Array.from(document.querySelectorAll('[data-id=paths] a[data-local-path]'))"
              ".map(a=>a.dataset.localPath)") == [str(note), masked]
    assert js("Array.from(document.querySelectorAll('[data-id=paths] a[data-local-path]'))"
              ".every(a=>a.closest('code')!==null)") is True
    shown = js("Array.from(document.querySelectorAll('[data-id=paths] a[data-local-path]'))"
               ".find(a=>a.dataset.localPath===" + json.dumps(masked) + ").textContent")
    assert 'fixture' not in shown and '*' in shown, shown
    assert js("Array.from(document.querySelectorAll('[data-id=paths] code'))"
              ".some(c=>c.textContent==='/compact')") is True
    texts = state['path_calls'][-1]['texts']
    assert masked in texts and not any('*' in text for text in texts), texts
    js("Array.from(document.querySelectorAll('[data-id=paths] a[data-local-path]'))"
       ".find(a=>a.dataset.localPath===" + json.dumps(masked) + ").click()")
    wait("document.querySelector('.conversation-preview-markdown h1')?.textContent==='Home note'")
    assert [call['path'] for call in state['path_calls'] if 'path' in call] == [masked]


def test_path_document_image_zoom_keeps_reader_and_source(phone):
    _, js, wait, state = phone
    path = '/fixture/Field.md'
    remote = js('location.origin') + '/icons/orbit-192.png'
    state['path_files'] = [path]
    state['path_previews'] = {path: dict(ok=True, kind='text', label='Field.md',
                                         text=f'![[Bay.png|120]]\n\n![Sky]({remote})',
                                         document='c' * 32)}
    state['events'] = [dict(id='paths', kind='text', role='assistant', ts='', text=path)]
    js("""window.originalFetch=window.fetch;
        window.fetch=(url,options)=>url==='/view/conversation/document'
          ?Promise.resolve(Response.json(""" + json.dumps(image(png(640, 320), width=640, height=320)) + """))
          :originalFetch(url,options);
        OrreryMobileTerminal.open('SampleAgent')""")
    wait("!!document.querySelector('a[data-local-path]')")
    js("document.querySelector('a[data-local-path]').click()")
    wait("document.querySelector('.conversation-preview-markdown img')?.naturalWidth===640")
    wait("document.querySelector('.conversation-markdown-remote-image')?.naturalWidth===192")
    js("document.querySelector('.conversation-preview-markdown img').click()")
    wait("document.querySelector('.conversation-image-zoom[open] img')?.width>300")
    js("document.querySelector('.conversation-image-zoom img').click()")
    wait("document.querySelector('.conversation-image-zoom img')?.width===640")
    js("document.querySelector('.conversation-image-zoom button').click()")
    wait("!document.querySelector('.conversation-image-zoom')")
    assert js("document.querySelector('.conversation-preview-markdown img').width") == 120

@pytest.mark.parametrize('provider', ['claude', 'codex', 'dsh', 'hermes', 'antigravity'])
def test_phone_shows_one_file_chip_for_one_recorded_show_files_call(phone, provider):
    _, js, wait, state = phone
    state['provider'] = provider
    state['events'] = projected_show_files_history(provider)
    js("OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent')")
    wait("document.querySelector('.conversation-shown-files .conversation-chip')!==null")
    chips = js("""(() => {
        const visible = node => {
            const r = node.getBoundingClientRect();
            return r.width > 0 && r.height > 0 && getComputedStyle(node).visibility !== 'hidden'
                && !node.closest('[hidden]');
        };
        return [...document.querySelectorAll('.conversation-list .conversation-chip')]
            .filter(visible).map(node => [node.textContent, node.tagName]);
    })()""")
    assert chips == [['File · report1.md', 'BUTTON']]
    js("document.querySelector('.conversation-shown-files .conversation-chip').click()")
    wait("document.querySelector('.conversation-preview')?.innerText.includes('File contents')")
    js("document.querySelector('.conversation-preview-close').click()")

@pytest.mark.parametrize('provider', ['claude', 'codex', 'dsh', 'hermes', 'antigravity'])
@pytest.mark.parametrize(('results', 'expected'), [
    ([True, False], ['File · report2.md']),
    ([True], []),
], ids=['failed-then-success', 'failed-only'])
def test_phone_shows_no_chip_for_failed_show_files_call(phone, provider, results, expected):
    _, js, wait, state = phone
    state['provider'] = provider
    state['events'] = projected_show_files_history(provider, results=results)
    js("OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent')")
    wait("document.querySelector('[data-id=reply]')!==null")
    if expected:
        wait("document.querySelector('.conversation-shown-files .conversation-chip')!==null")
    else:
        js("new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))")
    chips = js("""(() => {
        const visible = node => {
            const r = node.getBoundingClientRect();
            return r.width > 0 && r.height > 0 && getComputedStyle(node).visibility !== 'hidden'
                && !node.closest('[hidden]');
        };
        return [...document.querySelectorAll('.conversation-list .conversation-chip')]
            .filter(visible).map(node => node.textContent);
    })()""")
    assert chips == expected
    assert js("document.querySelectorAll('.conversation-shown-files').length") == len(expected)
    if expected:
        assert js("document.querySelectorAll('.conversation-shown-files .conversation-chip').length") == 1


def test_phone_dedupes_show_files_and_tool_calls_in_one_turn(phone):
    client, js, wait, state = phone
    state['provider'] = 'codex'
    state['events'] = projected_example1_history()
    js("OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent')")
    wait("document.querySelectorAll('.conversation-shown-files .conversation-chip').length===7"
         "&&document.querySelectorAll('.conversation-files').length===0")
    chips = js("""(() => {
        const visible = node => {
            const r = node.getBoundingClientRect();
            return r.width > 0 && r.height > 0 && getComputedStyle(node).visibility !== 'hidden'
                && !node.closest('[hidden]');
        };
        return [...document.querySelectorAll('.conversation-list .conversation-chip')]
            .filter(visible).map(node => [node.textContent, node.tagName]);
    })()""")
    assert chips == [['File · ' + name, 'BUTTON'] for name in EXAMPLE1_FILES]
    assert js("document.querySelectorAll('.conversation-shown-files').length") == 1
    assert js("document.querySelectorAll('.conversation-files').length") == 0
    out = os.environ.get('ORRERY_DUPLICATE_CHIP_SCREENSHOTS')
    if out:
        Path(out).mkdir(parents=True, exist_ok=True)
        js("document.querySelector('.conversation-list').scrollTop=0")
        js("new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))")
        shot = client.call('Page.captureScreenshot', format='png', captureBeyondViewport=False)
        (Path(out) / 'example1-codex-show-files.png').write_bytes(base64.b64decode(shot['data']))
    js("document.querySelector('.conversation-shown-files .conversation-chip').click()")
    wait("document.querySelector('.conversation-preview')?.innerText.includes('File contents')")
    js("document.querySelector('.conversation-preview-close').click()")


def test_phone_dedupes_repeated_tool_file_in_one_turn(phone):
    client, js, wait, state = phone
    state['provider'] = 'claude'
    state['events'] = projected_example2_history()
    js("OrreryMobileTerminal.close();OrreryMobileTerminal.open('SampleAgent')")
    wait("document.querySelector('.conversation-steps-toggle')!==null")
    js("document.querySelector('.conversation-steps-toggle').click()")
    wait("document.querySelector('.conversation-steps-toggle').getAttribute('aria-expanded')==='true'")
    wait("document.querySelectorAll('.conversation-list .conversation-chip').length===1")
    chips = js("""(() => {
        const visible = node => {
            const r = node.getBoundingClientRect();
            return r.width > 0 && r.height > 0 && getComputedStyle(node).visibility !== 'hidden'
                && !node.closest('[hidden]');
        };
        return [...document.querySelectorAll('.conversation-list .conversation-chip')]
            .filter(visible).map(node => [node.textContent, node.tagName]);
    })()""")
    assert chips == [['File · ORCH_spawn.md', 'BUTTON']]
    assert js("document.querySelectorAll('.conversation-files').length") == 1
    out = os.environ.get('ORRERY_DUPLICATE_CHIP_SCREENSHOTS')
    if out:
        Path(out).mkdir(parents=True, exist_ok=True)
        js("document.querySelector('.conversation-list').scrollTop=0")
        js("new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))")
        shot = client.call('Page.captureScreenshot', format='png', captureBeyondViewport=False)
        (Path(out) / 'example2-claude-read-edit.png').write_bytes(base64.b64decode(shot['data']))
    js("document.querySelector('.conversation-step-record:not([hidden]) .conversation-chip').click()")
    wait("document.querySelector('.conversation-preview')?.innerText.includes('File contents')")
    js("document.querySelector('.conversation-preview-close').click()")
