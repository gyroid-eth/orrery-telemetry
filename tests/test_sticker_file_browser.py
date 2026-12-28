"""Real phone page: read a sticker's file above its reply field."""
import base64
import json
import os
import time
from pathlib import Path

import pytest

from mobile_reader_browser import phone  # noqa: F401
from test_mobile_preview import image, png

LONG = 'release_plan_with_one_very_long_name_that_has_no_spaces_at_all_' + '日本語の長い名前' * 5 + '.md'
NOTE = '# Release plan\n\n' + '\n\n'.join(f'Paragraph {i} of the sample plan.' for i in range(40))


def open_deck(js, wait, label, preview, file=None, detail='Three steps.', peer='', second=False):
    row = dict(key='a'*32, revision=2, created=1797900000, name='SampleAgent', color='gold',
               question='Can I start the build with this plan?', detail=detail,
               origin_instance='f'*32, file=file or dict(label=label, ref='b'*32))
    page = dict(origin_instance='f'*32, revision=2, count=1, items=[row], before=None, writable=True)
    if second:
        page.update(count=2, items=[row, dict(row, key='d'*32, revision=1, file=None)])
    js("""(()=>{
      const request=window.fetch.bind(window),answer=v=>new Response(JSON.stringify(v),{headers:{'Content-Type':'application/json'}});
      const peer=%s;
      window.reads=0;window.sent=[];
      window.fetch=async(url,...rest)=>{
        if(url==='/view/stickers/reply'){window.sent.push(JSON.parse(rest[0].body));return answer({status:200});}
        if(peer&&url==='/view/stickers')return answer({revision:1,count:0,items:[]});
        if(String(url).endsWith('/view/stickers'))return answer(%s);
        if(String(url).includes('preview?name=SampleAgent&ref=%s')){
          window.lastPreview=String(url);window.reads++;
          const data=%s;if(data)return answer(Array.isArray(data)?data[window.reads-1]:data);
        }
        return request(url,...rest);
      };
      document.documentElement.dataset.demoSync='ready';
      OrreryStickers.observe({revision:2,count:1,origin_instance:'%s'},peer);
    })()""" % (json.dumps(peer), json.dumps(page), 'b'*32, json.dumps(preview), 'f'*32))
    js("document.querySelector('[title=\"Open stickers\"]').click()")
    wait("!!document.querySelector('.sticker-field')&&document.querySelector('.sticker-deck').getAnimations().every(a=>a.playState!=='running')")


def tap_file(client, js, selector='.sticker-file-toggle'):
    x,y = js("(()=>{const r=document.querySelector("+json.dumps(selector)+").getBoundingClientRect();return [r.x+r.width/2,r.y+r.height/2]})()")
    client.call('Input.dispatchTouchEvent',type='touchStart',touchPoints=[dict(x=x,y=y,id=1)])
    client.call('Input.dispatchTouchEvent',type='touchEnd',touchPoints=[])


def test_html_file_returns_to_choices_and_reply(phone):
    client, js, wait, state = phone
    if not os.environ.get('VISUAL_BRIDGE'):
        pytest.skip('paired desktop scripts required')
    client.call('Emulation.setTouchEmulationEnabled', enabled=True)
    state['visual_assets']={'/view/conversation/html.js':(Path(os.environ['VISUAL_BRIDGE'])/'conversation_html.js').read_bytes()}
    state['file_preview']=dict(ok=True,kind='html',text='<h1>Plan</h1>')
    open_deck(js, wait, 'plan.html', None, detail='Pick any: Build | Test')
    time.sleep(.5)  # The deck ignores choices during its first 450 ms.
    tap_file(client, js, '.sticker-choice')
    wait("!!document.querySelector('.sticker-choice.is-chosen')")
    js("(()=>{const i=document.querySelector('.sticker-field input');i.value='Keep';i.oninput()})()")
    tap_file(client, js)
    ready = """document.querySelector('.sticker-file iframe')?.contentDocument?.querySelector('iframe')
        ?.contentDocument?.querySelector('iframe[sandbox="allow-scripts"]')?.srcdoc.includes('<h1>Plan</h1>')"""
    wait(ready)
    # Redrawing the deck detaches and reattaches the document frame.
    js("document.querySelector('[aria-label=Next]').click()")
    wait(ready)
    wait("!document.querySelector('.sticker-loose')&&document.querySelector('.sticker-card').getAnimations().every(a=>a.playState!=='running')")
    tap_file(client, js)
    wait("!document.querySelector('.sticker-file')")
    assert js("document.querySelector('.sticker-field input').value==='Keep'&&!!document.querySelector('.sticker-choice.is-chosen')")


@pytest.mark.parametrize('error,guide', [('preview_unavailable', False), ('preview_too_large', False),
                                         ('preview_type_denied', True), ('preview_text_too_large', True)])
def test_sticker_preview_guidance(phone, error, guide):
    client, js, wait, _ = phone
    client.call('Emulation.setTouchEmulationEnabled', enabled=True)
    open_deck(js, wait, 'part.stl', dict(ok=False, error=error))
    tap_file(client, js)
    wait("document.querySelector('.sticker-file .sticker-notice')?.textContent!=='Loading…'&&!!document.querySelector('.sticker-file')")
    expected = 'Open this file in the conversation view.' if guide else js(f"OrreryMobileConversation.previewError('{error}')")
    assert js("document.querySelector('.sticker-file').textContent") == expected


@pytest.mark.parametrize('kind', ['workbook', 'mesh', 'pdf'])
def test_peer_sticker_document(phone, kind):
    client, js, wait, state = phone
    if not os.environ.get('VISUAL_BRIDGE'):
        pytest.skip('paired desktop scripts required')
    client.call('Emulation.setTouchEmulationEnabled', enabled=True)
    if kind == 'workbook':
        label = 'table.xlsx'
        value = dict(ok=True,kind=kind,version='v1',pending=False,
                     sheets=[dict(name=word,rows=[[[word,'','']]]) for word in ['Red','Blue']])
        selector = '.workbook td'
    elif kind == 'mesh':
        label = 'part.obj'
        state['visual_assets']={'/view/visual/'+p.name:p.read_bytes()
                                for p in Path(os.environ['VISUAL_BRIDGE']).glob('conversation_mesh*.js')}
        value = dict(ok=True,kind=kind,format='obj',mesh_version='a'*64,
                     data=base64.b64encode(b'v 0 0 0\nv 1 0 0\nv 1 1 0\nf 1 2 3\n').decode())
        selector = '.mesh-view canvas'
    else:
        label = 'slides.pptx'
        value = [dict(ok=False,error='office_pending'),
                 dict(ok=True,kind=kind,mime='application/pdf',media_ref='c'*32)]
        selector = '.conversation-markdown-embed-pdf'
    open_deck(js, wait, label, value, peer='remote')
    tap_file(client, js)
    if kind == 'mesh':
        wait("!!document.querySelector('.mesh-view canvas')||document.querySelector('.sticker-file')?.textContent==='WebGL 2 unavailable.'")
        if js("document.querySelector('.sticker-file').textContent==='WebGL 2 unavailable.'"):
            pytest.skip('WebGL 2 unavailable in this browser')
    wait(f"!!document.querySelector('.sticker-file {selector}')")
    assert js("lastPreview.startsWith('/view/peer-relay/remote/view/conversation/preview?')")
    if kind == 'workbook':
        tap_file(client, js, '.workbook nav button:last-child')
        wait("document.querySelector('.workbook td').textContent==='Blue'")
    elif kind == 'mesh':
        tap_file(client, js, '.mesh-view [aria-label="View from +X"]')
    else:
        assert js("reads===2")
    tap_file(client, js)
    wait("!document.querySelector('.sticker-file')")


def test_calculation_resumes_on_return(phone):
    client, js, wait, _ = phone
    if not os.environ.get('VISUAL_BRIDGE'):
        pytest.skip('paired desktop scripts required')
    client.call('Emulation.setTouchEmulationEnabled', enabled=True)
    values = [dict(ok=True, kind='workbook', version='v1', pending=not result,
                   sheets=[dict(name='Sum', rows=[[[result, '=2+3', '']]])]) for result in ('', '5')]
    open_deck(js, wait, 'sum.xlsx', values, second=True)
    tap_file(client, js)
    wait("document.querySelector('.workbook td')?.textContent==='…'")
    # Reading hides the navigation bar. Swipe across the question instead.
    y = js("document.querySelector('.sticker-card h3').getBoundingClientRect().top+10")
    for x in (300, 250, 190, 130, 70):
        client.call('Input.dispatchTouchEvent', type='touchStart' if x == 300 else 'touchMove',
                    touchPoints=[dict(x=x, y=y, id=1)])
    client.call('Input.dispatchTouchEvent', type='touchEnd', touchPoints=[])
    wait("!document.querySelector('.workbook')")
    time.sleep(1.5)
    assert js('window.reads') == 1
    tap_file(client, js, '.sticker-rail [aria-label=Previous]')
    wait("document.querySelector('.workbook td')?.textContent==='5'")


def read(js, wait, ready):
    js("document.querySelector('.sticker-file-toggle').click()")
    wait(ready)
    js("(()=>{const i=document.querySelector('.sticker-field input');i.value='Yes';i.oninput()})()")


def boxes(js):
    return json.loads(js("""JSON.stringify(Object.fromEntries(['.sticker-deck','.sticker-file-toggle','.sticker-file','.sticker-field']
      .map(q=>{const e=document.querySelector(q),b=e.getBoundingClientRect();
        return [q.slice(9),{top:b.top,bottom:b.bottom,left:b.left,right:b.right,height:b.height,over:e.scrollWidth-e.clientWidth}];})))"""))


@pytest.mark.parametrize('phone', [(390, 844), (320, 640)], indirect=True)
def test_long_name_and_reply_stay_on_screen(phone):  # noqa: F811
    _, js, wait, _ = phone
    open_deck(js, wait, LONG, dict(ok=True, kind='text', label=LONG, text=NOTE, truncated=False, notice=''))
    width, height = js('innerWidth'), js('innerHeight')
    assert js("document.querySelector('.sticker-file-toggle').title") == 'Read ' + LONG
    read(js, wait, "!!document.querySelector('.sticker-file h1')")
    box = boxes(js)
    for part in box.values():
        assert part['left'] >= 0 and part['right'] <= width and part['bottom'] <= height
    assert box['deck']['over'] == 0 and box['file-toggle']['height'] <= 60
    assert box['file']['height'] >= 200 and box['field']['top'] >= box['file']['bottom']
    js("document.documentElement.dataset.demoSync='failed'")
    js("document.documentElement.dataset.demoSync='ready'")
    assert js("!!document.querySelector('.sticker-file h1')")
    assert js("document.querySelector('.sticker-field input').value") == 'Yes'


def test_image_opens_full_screen_and_returns_to_the_sticker(phone):  # noqa: F811
    _, js, wait, _ = phone
    value = dict(image(png(640, 320), width=640, height=320), ok=True, label='chart.png', notice='')
    open_deck(js, wait, 'chart.png', value)
    read(js, wait, "document.querySelector('.sticker-file img')?.naturalWidth===640")
    js("document.querySelector('.sticker-file img').click()")
    wait("document.querySelector('.conversation-image-zoom[open] img')?.width>300")
    assert js("document.querySelector('.conversation-image-zoom').getBoundingClientRect().width") == js('innerWidth')
    js("document.querySelector('.conversation-image-zoom img').click()")
    wait("document.querySelector('.conversation-image-zoom img')?.width===640")
    js("document.querySelector('.conversation-image-zoom button').click()")
    wait("!document.querySelector('.conversation-image-zoom')")
    assert js("document.querySelector('.sticker-deck').open&&!!document.querySelector('.sticker-file img')")
    assert js("document.querySelector('.sticker-field input').value") == 'Yes'
    assert js('window.reads') == 1


def test_another_sticker_keeps_the_open_file_and_the_draft(phone):  # noqa: F811
    _, js, wait, _ = phone
    open_deck(js, wait, 'plan.md', dict(ok=True, kind='text', label='plan.md', text=NOTE, truncated=False, notice=''))
    read(js, wait, "!!document.querySelector('.sticker-file h1')")
    js("document.querySelector('.sticker-file').scrollTop=120")
    js("document.querySelector('[title=Next]').click()")
    assert js("document.querySelector('.sticker-file').scrollTop") == 120
    assert js("document.querySelector('.sticker-field input').value") == 'Yes'
    assert js('window.reads') == 1
    js("document.querySelector('.sticker-file-toggle').click()")
    assert js("!document.querySelector('.sticker-file')")


def test_demo_hides_only_the_chosen_words(phone):  # noqa: F811
    if not os.environ.get('ORRERY_DEMO_BRIDGE_ROOT'):
        pytest.skip('paired desktop scripts required')
    _, js, wait, state = phone
    demo = dict(version=1, supported=True, on=True, words=['Orchid', 'build'], identity=dict(users=['fixture'], hosts=['fixture-host']))
    state['demo'] = demo
    js('OrreryMobileDemo.refresh()')
    wait('Boolean(window.OrreryDemo?.on)')
    js("(()=>{window.leaks=0;const look=()=>{if(/Orchid|build/.test(document.body.innerText))leaks++;requestAnimationFrame(look)};look()})()")
    open_deck(js, wait, 'Orchid.md', dict(ok=True, kind='text', label='Orchid.md', text='# Orchid\n\nThe other words stay.', truncated=False, notice=''))
    read(js, wait, "!!document.querySelector('.sticker-file h1')")
    js("(()=>{const i=document.querySelector('.sticker-field input');i.value='Yes, Orchid';i.oninput()})()")
    js('new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)))')
    shown = js("document.querySelector('.sticker-card').innerText")
    assert 'Can I start the ***** with this plan?' in shown and 'The other words stay.' in shown and '******.md' in shown
    assert js('window.leaks') == 0
    # Another state keeps the open file and the draft.
    state['demo'] = dict(demo, on=False)
    js('OrreryMobileDemo.refresh()')
    wait("document.querySelector('.sticker-file h1')?.textContent==='Orchid'")
    assert js('window.reads') == 1
    state['demo'] = demo
    js('OrreryMobileDemo.refresh()')
    wait("document.querySelector('.sticker-file h1')?.textContent==='******'")
    js("document.querySelector('[title=\"Send reply\"]').click()")
    wait('window.sent.length===1')
    assert js('window.sent[0].text') == 'Yes, Orchid'


@pytest.mark.parametrize('phone', [(390, 844), (320, 640)], indirect=True)
@pytest.mark.parametrize('panned', [0, 300])
def test_keyboard_leaves_the_reply_and_part_of_the_file(phone, panned):  # noqa: F811
    """The keyboard covers 300 px; some browsers also pan the page behind it."""
    _, js, wait, _ = phone
    open_deck(js, wait, 'plan.md', dict(ok=True, kind='text', label='plan.md', text=NOTE, truncated=False, notice=''))
    read(js, wait, "!!document.querySelector('.sticker-file h1')")
    js("""(()=>{const real=window.visualViewport,height=innerHeight-300;
      Object.defineProperty(window,'visualViewport',{configurable:true,value:{height,offsetTop:%d,scale:1,addEventListener(){}}});
      real.dispatchEvent(new Event('resize'));})()""" % panned)
    visible = js('innerHeight') - 300
    box = boxes(js)
    assert box['field']['top'] >= panned and box['field']['bottom'] <= panned + visible
    assert box['file']['height'] >= 60 and box['file']['top'] >= panned
    assert box['field']['top'] >= box['file']['bottom']


@pytest.mark.parametrize('file', ['plan.md', 7, ['plan.md'], {'name': 'plan.md'}, dict(label='x'*321, ref='b'*32),
                                  dict(label='plan.md', ref='/example/plan.md')],
                         ids=['earlier-relay', 'number', 'list', 'unknown-fields', 'long-name', 'bad-ref'])
def test_unknown_file_shape_keeps_the_sticker_and_its_reply(phone, file):  # noqa: F811
    _, js, wait, _ = phone
    open_deck(js, wait, None, {}, file=file)
    assert js("document.querySelector('.sticker-card h3').textContent") == 'Can I start the build with this plan?'
    assert js("!document.querySelector('.sticker-file-toggle')&&!document.querySelector('.sticker-deck').textContent.includes('Stale')")
    js("(()=>{const i=document.querySelector('.sticker-field input');i.value='Yes';i.oninput()})()")
    js("document.querySelector('[title=\"Send reply\"]').click()")
    wait('window.sent.length===1')
    assert js('window.sent[0].text+window.sent[0].key') == 'Yes' + 'a'*32
