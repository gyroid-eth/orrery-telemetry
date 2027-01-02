"""Sent note cards in the real Reader, using only fixture file references."""
from contextlib import contextmanager
import base64
import io
import json
import os

import pytest
from PIL import Image, ImageDraw
from mobile_reader_browser import cdp_reader, serve_reader


def pasted_wire(case):
    intro = ('Read the handwritten marks and numbered comments. List the edits by number before revising. '
             'Highlights may be for emphasis only. Ask about unclear marks.')
    marker = " [image: '/fixture/.orrery-input-images/"+'a'*32+".png']"
    point = '; point x,y=1,2' if case == 'point' else ''
    area = ('File: "Image 1" | Heading: "Image area" | Quote: "Image area: pixels x0,y0,x1,y1=0,0,64,64 '
            'of 64x64'+point+'; oriented top-left; SHA-256 '+'a'*64+'; crop: '+'b'*32+'.png." | Instruction: "Check here"')
    ink = 'File: "Image 1" | Heading: "Ink · 1" | Quote: "Annotated page 1 · '+'c'*32+'.png" | Instruction: "'+intro+'"'
    notes = [area, ink] if case in ('both','summary') else [ink] if case=='ink' else [area]
    originals = 2 if case=='two' else 1
    count = originals+len(notes)
    wire = ('Overall: "First words" | ' if case=='summary' else '')+'Overall attachments: '+', '.join(
        '"Shot.png ('+str(i)*32+'.png)"' for i in range(originals))
    wire += ''.join(f' | Note {i}: '+note for i,note in enumerate(notes,1))+marker*count
    if case=='legacy':
        wire = marker.strip()+' Note 1: File: "Image 1" | Heading: "Image area" | Quote: "2913, 1651, 2914, 1652" | Instruction: "Check here"'+marker
    if case in ('missing','partial','partial-pair','document','file'):
        wire,count=pasted_wire('both' if case=='partial-pair' else 'ink')
        if case=='partial-pair':
            wire=wire.replace('; oriented top-left','; point x,y=32,32; oriented top-left')
        if case=='document':
            wire=wire.replace('Note 1:', 'Note 1: File: "plan.md" | Quote: "Keep this note" | Note 2:')
        if case=='file':
            wire=wire.replace('Overall attachments: ', 'Overall attachments: "Readme (readme.txt)", ').replace('"Image 1"', '"Image 2"')
            wire=wire.replace(marker," [file: '/fixture/readme.txt']"+marker,1)
        if case.startswith('partial'):
            count-=1
        if case=='missing':
            count=0
    return wire, count


def test_legacy_caption_without_last_marker():
    url = os.getenv('ORRERY_CDP_URL')
    if not url:
        pytest.skip('needs test browser')
    wire,_=pasted_wire('legacy')
    event=dict(id='question',kind='text',role='user',text=wire,input_display_text=wire.rsplit(' [image:',1)[0],
               ts='2026-01-01T08:47:00Z',shown=True,files=[dict(kind='image',label='Crop',ref='a'*32)])
    with serve_reader(dict(events=[event],block_quota=True)) as (origin,state), contextmanager(cdp_reader)(url,origin,(390,844),state) as (_,js,wait,_):
        wait("!!document.querySelector('.sent-notes')")
        assert js("document.querySelector('.sent-notes').innerText").splitlines()==['1','Check here','Original']
        assert not js("document.querySelector('.conversation-thumbnail').offsetWidth")


@pytest.mark.parametrize('case', ['area','ink','both','summary','two','point','legacy',
                                  'missing','partial','partial-pair','document','file'])
@pytest.mark.parametrize('width',[390,820])
def test_pasted_cards(case,width):
    url = os.getenv('ORRERY_CDP_URL')
    if not url:
        pytest.skip('needs test browser')
    wire,count=pasted_wire(case)
    files=[dict(kind='image',label='Upload.png',ref=str(i)*32) for i in range(count)]
    event=dict(id='question',kind='text',role='user',text=wire,ts='2026-01-01T08:47:00Z',files=files,shown=True)
    preview=dict(ok=True,kind='image',data=crop(),mime='image/png',width=64,height=64)
    with serve_reader(dict(events=[event],file_preview=preview,block_quota=True)) as (origin,state), contextmanager(cdp_reader)(url,origin,(width,915),state) as (_,js,wait,_):
        wait("!!document.querySelector('.sent-notes')")
        text = js("document.querySelector('.sent-notes').parentElement.innerText")
        assert not any(k in text for k in ('Note 1:', '[image:', 'pixels ', '/fixture/', 'Annotated page', '2913,', 'Read the handwritten')), text
        assert 'Shot.png' not in text
        if case=='document':
            assert 'Keep this note' in text
        if case in ('missing','partial','partial-pair'):
            assert 'Annotated image' in text
            assert not js("document.querySelector('.sent-crop')")
            return
        assert 'Annotated image' not in text
        assert case not in ('area','point','both','summary','two','legacy') or 'Check here' in text
        if case=='summary':
            assert text.index('First words') < text.index('Check here')
        assert js("document.querySelectorAll('.sent-notes details img').length")==1
        assert js("document.querySelectorAll('.sent-crop').length")==count-(2 if case=='two' else 1)
        assert not js("document.querySelector('.conversation-chip.image')")
        assert js("document.querySelectorAll('.conversation-shown-files .conversation-thumbnail').length")==int(case=='two')


@pytest.mark.parametrize('count', [3, 4, 20])
def test_sent_notes_disclosure(count):
    names = ['field-notes-'*9+'guide.md', 'tides.md']
    raw = ' | '.join(f'Note {n}: File: "/work/{names[int(n>1)]}" | Quote: "Section {n}" | Instruction: "Review paragraph {n}."'
                     for n in range(1, count+1))
    url = os.getenv('ORRERY_CDP_URL')
    if not url:
        pytest.skip('needs test browser')
    event = dict(id='question', kind='text', role='user', text=raw, ts='2026-01-01T08:47:00Z')
    with serve_reader(dict(events=[event], block_quota=True)) as (origin,state), contextmanager(cdp_reader)(url,origin,(374,915),state) as (client,js,wait,_):
        wait("!!document.querySelector('.sent-notes')")
        js("""window.cards=()=>[...document.querySelectorAll('.sent-notes b')].filter(b=>b.getClientRects().length).length;
              window.more=()=>document.querySelector('.sent-notes button[aria-expanded]')""")
        assert js('cards()') == 3
        assert js("""(()=>{
              const box=document.querySelector('.sent-notes'),title=box.querySelector('small'),toggle=box.querySelector('summary');
              const rect=toggle.getBoundingClientRect(),name=title.getBoundingClientRect();
              return toggle.title==='Original'&&toggle.getAttribute('aria-label')==='Original'&&
                toggle.textContent==='Original'&&rect.height>=44&&rect.left>=name.right&&
                rect.right<=box.getBoundingClientRect().right+1&&Math.abs(name.top+name.height/2-rect.top-rect.height/2)<6;
            })()""")
        js("document.querySelector('.sent-notes summary').click()")
        wait("!!document.querySelector('.sent-notes details[open]')")
        assert js("document.querySelector('.sent-notes details div').textContent") == raw
        def capture(mode):
            if out := os.getenv('NOTES_SCREENSHOTS'):
                js("document.fonts.ready")
                shot = client.call('Page.captureScreenshot',format='png')
                with open(f'{out}/phone-{count}-{mode}.png','wb') as f:
                    f.write(base64.b64decode(shot['data']))
        capture('closed')
        if count == 3:
            assert js('more()===null')
            return
        assert js('more().textContent') == f'+{count-3} more'
        js('more().focus()')
        client.call('Input.dispatchKeyEvent',type='keyDown',key='Enter',windowsVirtualKeyCode=13,text='\r')
        client.call('Input.dispatchKeyEvent',type='keyUp',key='Enter',windowsVirtualKeyCode=13)
        wait("more().getAttribute('aria-expanded')==='true'")
        assert js('cards()') == count
        assert js('more().textContent') == 'Show less'
        capture('open')
        state['events'].append(dict(event,id='answer',role='assistant',text='Done.'))
        js('OrreryMobileConversation.refresh()')
        wait("!!document.querySelector('[data-id=answer]')")
        assert js("document.querySelector('.sent-notes details').open")
        assert js('cards()') == count
        js('more().click()')
        assert js('cards()') == 3
        assert js("more().getAttribute('aria-expanded')") == 'false'


def crop():
    image = Image.new('RGB', (64, 64), '#b0d9e8')
    pen = ImageDraw.Draw(image)
    pen.rectangle((0, 40, 64, 64), '#247594')
    pen.polygon([(27, 6), (27, 37), (5, 37)], 'white')
    pen.polygon([(5, 39), (55, 39), (44, 47), (16, 47)], '#67352a')
    stream = io.BytesIO()
    image.save(stream, 'PNG')
    return base64.b64encode(stream.getvalue()).decode()


@pytest.mark.parametrize('case', ['pending','record','six','md','pdf','demo'])
def test_sent_notes(case):
    url = os.getenv('ORRERY_CDP_URL')
    if not url:
        pytest.skip('needs test browser')
    count = 6 if case == 'six' else 2
    area = 'Image area: pixels x0,y0,x1,y1=771,146,1039,504 of 1200x900; oriented top-left; SHA-256 '+'a'*64+'; crop: test.png.'
    doc = case in ('md','pdf')
    quote = '水平線の向こうには、島影が見えた。' if doc else area
    if case == 'pdf':
        quote = 'PDF area: physical page 2; rotated CropBox top-left; scale 10000; x0,y0,x1,y1=1,2,3,4; saved PDF SHA-256 '+'b'*64+'. PDF text wholly inside: '+quote
    files = [] if doc else [dict(kind='image',label=f'Crop{i}',ref=str(i)*32) for i in range(count)]
    raw = 'Document notes: "Agent@pc" | File: "/sample/boat.'+(case if doc else 'png')+'"'
    for i in range(count):
        note = '水平線の色を少し明るくしてください。' if count == 6 else 'あい'[i]
        raw += f' | Note {i+1}: Heading: "Scene" | Quote: "{quote}" | Instruction: "{note}"'
    raw += ' | Reply: てすと'
    wire = raw + ''.join(f" [image: '/example/{i}.png']" for i in range(len(files)))
    events = [dict(id='question',kind='text',role='assistant',text='Please review the draft.',ts='2026-01-01T08:46:00Z')]
    if case != 'pending':
        events.append(dict(id='notes',kind='text',role='user',text=wire,input_display_text=raw,
                           ts='2026-01-01T08:47:00Z',files=files,shown=bool(files)))
    data = crop()
    preview = dict(ok=True,kind='image',data=data,mime='image/png',width=64,height=64)
    with serve_reader(dict(events=events,file_preview=preview,block_quota=True)) as (origin,state), contextmanager(cdp_reader)(url,origin,(412,915),state) as (client,js,wait,_):
        if case == 'pending':
            js("""(()=>{const file=new File([Uint8Array.from(atob('%s'),c=>c.charCodeAt(0))],'crop.png',{type:'image/png'});
              OrreryMobileConversation.addPending(%s,null,{attachments:[1,2].map(()=>({kind:'image',label:'Crop',file}))})})()""" % (data,json.dumps(wire)))
        if case == 'md':
            js("document.querySelector('#mobile-theme').click()")

        wait("document.querySelectorAll('.sent-notes b').length==="+str(count))
        if case == 'six':
            js("document.querySelector('.sent-notes button[aria-expanded=false]').click()")
        if files:
            wait("document.querySelectorAll('.sent-crop img:not([hidden])').length==="+str(count))
        assert js("document.querySelector('.sent-notes details div').textContent")==wire
        assert 'SHA-256' not in js("document.querySelector('.sent-notes').innerText")
        if case == 'demo':
            if os.getenv('ORRERY_DEMO_BRIDGE_ROOT'):
                from test_mobile_demo_sync import ON
                state['demo'] = dict(ON, words=['boat','てすと'])
                js('OrreryMobileDemo.refresh()')
                wait("window.OrreryDemo?.on && document.querySelector('.sent-notes small').textContent==='****.png'")
                js("document.querySelector('.sent-notes summary').click()")
                wait("!!document.querySelector('.sent-notes details[open]')")
                visible = js("document.querySelector('.sent-notes').innerText")
                assert 'boat' not in visible and 'Copy' in visible
                assert 'てすと' not in visible and 'あ' in visible and 'い' in visible
            else:
                js("document.documentElement.dataset.demo='on'")
            # Demo masks chosen words only; the picture stays visible.
            assert js("getComputedStyle(document.querySelector('.sent-notes img')).opacity")== '1'
        js("document.fonts.ready")

        if case == 'pending':
            js("document.querySelector('.sent-notes summary').click()")
            width = js("document.querySelector('.sent-notes').getBoundingClientRect().width")
            state['events'].append(dict(id='arrived',kind='text',role='user',text=wire,input_display_text=raw,
                                        ts='2026-01-01T08:47:00Z',files=files,shown=True))
            js('OrreryMobileConversation.refresh()')
            wait("!!document.querySelector('[data-id=arrived] .sent-notes')&&!document.querySelector('.conversation-pending')")
            assert js("document.querySelector('.sent-notes').getBoundingClientRect().width")==width
            assert js("document.querySelector('.sent-notes details').open")
            wait("document.querySelectorAll('button.sent-crop img:not([hidden])').length===2")


def test_recorded_ink_missing_image():
    url = os.getenv('ORRERY_CDP_URL')
    if not url:
        pytest.skip('needs test browser')
    intro = ('Read the handwritten marks and numbered comments. List the edits by number before revising. '
             'Highlights may be for emphasis only. Ask about unclear marks.')
    frame = 'Video frame at 12.000000 s, top-left x0,y0,x1,y1=0,0,640,360 px of 640x360.'
    words = '#1 Keep the heading.\nDo not crop.'
    similar = intro+' Keep this too.'
    rows = [('Video · 0:12.000',frame,similar),
            ('Slice Z = 2 · 3D view · +Z','Slice Z = 2, zoom 1, pan (0, 0). Solid view from (0, 0, 1), right (1, 0, 0).',intro+'\n'+words)]
    files = [dict(kind='image',label=f'Frame {c}',ref=c*32) for c in 'ab']
    wire = ' | '.join(f'Note {i}: File: "{name}" | Heading: "{h}" | Quote: "{q} Frame: {str(i)*32}.png." | Instruction: '+json.dumps(c)
                      for i,((h,q,c),name) in enumerate(zip(rows,['clip.mp4','part.obj']),1))
    event = dict(id='question',kind='text',role='user',text=wire,files=files,shown=True,ts='2026-01-01T08:47:00Z')
    with serve_reader(dict(events=[event],file_preview=dict(ok=False),block_quota=True)) as (origin,state), \
            contextmanager(cdp_reader)(url,origin,(390,844),state) as (_,js,wait,_):
        wait("document.querySelectorAll('.sent-crop').length===2")
        wait("document.querySelectorAll('.sent-crop .conversation-thumbnail-status')[1].textContent.includes('取得できません')")
        assert js("document.querySelector('.sent-notes details div').textContent")==wire
        assert js("document.querySelectorAll('[data-crop]')[1].lastChild.innerText")==words
        assert js("document.querySelector('[data-crop]').innerText").endswith(similar)
        assert js("[...document.querySelectorAll('.sent-crop')].map(b=>b.offsetWidth>150)")==[False,True]


def test_wire_formats():
    url = os.getenv('ORRERY_CDP_URL')
    if not url:
        pytest.skip('needs test browser')
    note = 'Note 1: File: "a.md" | Quote: "引用"'
    good = ['Overall: "少し明るく"',note+' | Note 2: File: "b.pdf" | Quote: "page" | Instruction: "直して"',
            'Overall: "比較" | Overall attachments: "photo.png (abc.png)" | '+note+' | Attachments: "notes.txt" [image: \'/w/abc.png\']',
            'Document notes\r\nFile: "a"\r\n\r\nNote 1:\r\nQuote: "q"\r\nInstruction: "c"\r\n',
            note+' | Instruction: "<img src=x>"']
    bad = [note+' | Instruction: "未完',note+' | Instruction: "ok" | xxx','Document notes: "agent"',
           'Overall: "a" | ', 'Document notes (3) for "foo": [file: \'/test.txt\']']
    events = [dict(id='question' if i==0 else 'n'+str(i),kind='text',role='user',text=text,
                   ts='2026-01-01T08:46:00Z') for i,text in enumerate(good+bad)]
    with serve_reader(dict(events=events,block_quota=True)) as (origin,state), contextmanager(cdp_reader)(url,origin,(412,915),state) as (_,js,wait,_):
        wait("document.querySelectorAll('.sent-notes').length==="+str(len(good)))
        assert js("[...document.querySelectorAll('.sent-notes details div')].map(e=>e.textContent)")==good
        assert not js("document.querySelector('.sent-notes img')")


def test_sends_joined_behind_notes_show_below_the_cards():
    url = os.getenv('ORRERY_CDP_URL')
    if not url:
        pytest.skip('needs test browser')
    note = ('Document notes: "Agent@pc" | File: "/sample/page.md" | Note 1: Heading: "Two items" | '
            'Quote: "The first item" | Instruction: "Go on with both"')
    tails = {'\nAnd the helper is\nnot that': 'And the helper is\nnot that',
             ' | Reply: Thanks\nAnd the helper is': 'Thanks\nAnd the helper is',
             " [file: '/w/proof.txt']": '1The first itemGo on with both'}
    events = [dict(id='question' if i==0 else 'n'+str(i),kind='text',role='user',text=note+tail,
                   ts='2026-01-01T08:46:00Z') for i,tail in enumerate(tails)]
    with serve_reader(dict(events=events,block_quota=True)) as (origin,state), contextmanager(cdp_reader)(url,origin,(412,915),state) as (_,js,wait,_):
        wait("document.querySelectorAll('.conversation-bubble.user').length===3")
        assert js("""[...document.querySelectorAll('.conversation-bubble.user')].map(row=>{
              const details=row.querySelector('.sent-notes details');
              return details?[details.previousElementSibling.textContent,details.querySelector('div').textContent]:['raw',row.textContent];
            })""")==[[below,note+tail] for tail,below in tails.items()]


def test_format_pins_in_reader():
    url = os.getenv('ORRERY_CDP_URL')
    if not url:
        pytest.skip('needs test browser')
    with serve_reader(dict(block_quota=True)) as (origin,state), contextmanager(cdp_reader)(url,origin,(412,915),state) as (_,js,wait,_):
        wait('!!window.OrreryDocumentQuote?.formatPins')
        wires = js("""(()=>{
          const file={label:'photo (2).png',marker:"[image: '/w/abc.png']"};
          const note={path:'/work/a.md',text:'引用',around:'前後の言葉'};
          return [{summary:'全体だけ'},{notes:[note]},
              {summary:'比較',attachments:[file],notes:[{...note,comment:'直して',attachments:[file]}]}]
            .map(draft=>{
              const {body,markers}=OrreryDocumentQuote.formatPins(draft);
              const wire=[body,...markers].join(' ');
              OrreryMobileConversation.addPending(wire);
              return wire;
            });
        })()""")
        cards = js("[...document.querySelectorAll('.conversation-pending .sent-notes')].map(e=>e.innerText)")
        assert len(cards)==3 and '全体だけ' in cards[0] and '引用' in cards[1]
        assert 'Around:' in wires[1] and '前後の言葉' not in cards[1]
        assert cards[2].count('photo (2).png')==2 and 'abc.png' not in cards[2]
        assert js("[...document.querySelectorAll('.sent-notes details div')].map(e=>e.textContent)")==wires
