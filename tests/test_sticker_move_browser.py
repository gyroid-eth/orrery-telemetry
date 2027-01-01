"""Real phone page: drag the folded stickers anywhere, and keep the voice controls clear by default."""
import base64
from contextlib import contextmanager
import json
import os
from pathlib import Path

import pytest

from mobile_reader_browser import serve_reader, wait_until

PHONE = (390, 844)
VOICE = """
  navigator.mediaDevices.getUserMedia=async()=>({getTracks:()=>[],getAudioTracks:()=>[{getSettings:()=>({})}]});
  window.AudioContext=class{audioWorklet={addModule:async()=>{}};resume(){} async close(){}
    createMediaStreamSource(){return {connect(){},disconnect(){}}}};
  window.AudioWorkletNode=class{constructor(context){this.context=context} port={postMessage(){}};connect(){} disconnect(){}};
  window.WebSocket=class{constructor(){window.lastVoice=this;setTimeout(()=>{this.emit({ready:true});this.ready=true},0)}
    emit(data){this.onmessage({data:JSON.stringify(data)})}
    send(value){if(value==='tts:on')setTimeout(()=>this.emit({tts:'ready'}),0)} close(){}};
"""


class Page:
    def __init__(self, page, client):
        self.page, self.client, self.js = page, client, page.evaluate

    def box(self, selector='.sticker-pill'):
        return self.js("""q=>{const b=document.querySelector(q).getBoundingClientRect();
          return {left:b.left,top:b.top,right:b.right,bottom:b.bottom}}""", selector)

    def settle(self):
        self.js("""async()=>{await new Promise(d=>requestAnimationFrame(()=>requestAnimationFrame(d)));
          await Promise.all(document.querySelector('.sticker-pill').getAnimations().map(a=>a.finished.catch(()=>{})))}""")

    def touch(self, kind, x=0, y=0):
        points = [] if kind in ('touchEnd', 'touchCancel') else [dict(x=x, y=y, id=1)]
        self.client.send('Input.dispatchTouchEvent', dict(type=kind, touchPoints=points))

    def drag(self, dx, dy, end='touchEnd', selector='.sticker-pill [title="Open stickers"]'):
        start = self.box(selector)
        x, y = (start['left'] + start['right']) / 2, (start['top'] + start['bottom']) / 2
        self.touch('touchStart', x, y)
        for step in range(1, 9):
            self.touch('touchMove', x + dx * step / 8, y + dy * step / 8)
        self.touch(end)
        self.settle()

    def opened(self):
        return self.js("document.querySelector('.sticker-deck').open")

    def start_voice(self):
        self.page.get_by_role('button', name='Dictation').click()
        self.page.locator('.voice-status', has_text='Ready').wait_for()
        self.settle()

    def load(self):
        self.page.goto('https://reader.test/')
        wait_until(self.page, 'window.OrreryMobileTerminal?.inputAvailable()')
        self.js("""()=>{const real=window.fetch.bind(window),
          answer=v=>new Response(JSON.stringify(v),{headers:{'Content-Type':'application/json'}});
          window.fetch=async(url,...rest)=>String(url).startsWith('/view/stickers')?answer({origin_instance:'f'.repeat(32),
            revision:2,count:1,before:null,writable:true,items:[{key:'a'.repeat(32),revision:2,created:1797900000,name:'SampleAgent',
            question:'Can I start the build with this plan?',detail:'',origin_instance:'f'.repeat(32)}]}):real(url,...rest);
          OrreryMobileTerminal.open('SampleAgent');}""")
        self.page.locator('[data-id=question]').wait_for()
        self.page.locator('.reader-composer').wait_for()
        self.observe(1)

    def observe(self, revision):
        self.js("r=>OrreryStickers.observe({revision:r,count:1,origin_instance:'f'.repeat(32)})", revision)
        wait_until(self.page, "!!document.querySelector('.sticker-pill').offsetWidth")
        self.settle()


@contextmanager
def open_page(size=PHONE, **state):
    cdp = os.environ.get('ORRERY_CDP_URL')
    if not cdp:
        pytest.skip('ORRERY_CDP_URL is required for the real phone page')
    playwright = pytest.importorskip('playwright.sync_api')
    with serve_reader(dict(steer=True, images=True)) as (origin, served), playwright.sync_playwright() as pw:
        served.update(state)
        browser = pw.chromium.connect_over_cdp(cdp)
        context = browser.new_context(viewport=dict(width=size[0], height=size[1]), is_mobile=True, has_touch=True,
                                      device_scale_factor=2)
        context.set_default_timeout(6000)
        try:
            def local(route):
                url = route.request.url
                if '/view/quotas' in url or not url.startswith('https://reader.test/'):
                    return route.abort()
                route.fulfill(response=route.fetch(url=url.replace('https://reader.test', origin)))

            context.route('**/*', local)
            page = context.new_page()
            page.add_init_script(VOICE)
            view = Page(page, context.new_cdp_session(page))
            view.load()
            yield view
        finally:
            context.close()


def inside(box, size, top=0):
    return box['left'] >= 0 and box['right'] <= size[0] and box['top'] >= top and box['bottom'] <= size[1]


@pytest.mark.parametrize('size', [PHONE, (834, 1112)])
def test_preview_pill(size):
    name = 'Field notes.md'
    events = [
        dict(id='shown', role='assistant', kind='tool', text='show_files', shown=True, ts='',
             files=[dict(label=name, kind='file', ref='b'*32)]),
        dict(id='question', role='assistant', kind='text', text='Ready', ts='')]
    text = '# Field notes\n\n## Riverside walk\n\n| Stop | Time |\n| --- | --- |\n| North gate | 09:30 |\n| Garden | 10:15 |\n\n## Packing list\n\n- Sketchbook\n- Water bottle'
    file = dict(ok=True, kind='text', label=name, document='d'*32, document_path='/work/'+name,
                text=text, previous={'text':text.replace('North','South')})
    with open_page(size, events=events, file_preview=file) as view:
        page = view.page
        if view.page.locator('.sticker-pill [title="Collapse"]').count():
            view.page.locator('.sticker-pill [title="Collapse"]').tap()
            view.settle()
        rest = view.box()
        def preview():
            page.locator('.conversation-chip').tap()
            page.locator('.conversation-preview-markdown td').first.wait_for()
            view.settle()
        preview()
        before = view.box()
        # Portrait tablets show the Reader below the graph.
        head = view.box('.conversation-preview-head')
        assert head['top'] <= (before['top'] + before['bottom']) / 2 <= head['bottom']
        assert before['bottom'] <= view.box('.conversation-preview-body')['top']
        assert before['bottom']-before['top'] >= 44
        assert view.js("""()=>{const head=document.querySelector('.conversation-preview-head');
          const buttons=[...head.querySelectorAll('button')].filter(b=>b.offsetWidth);
          return head.offsetHeight<=100 && buttons.every(b=>{
            const r=b.getBoundingClientRect();
            return b.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2))
          })}""")
        dx = size[0]-110-before['left']
        view.drag(dx, 340)
        moved = view.box()
        assert not view.opened()
        assert abs(moved['left']-before['left']-dx)<2 and abs(moved['top']-before['top']-340)<2
        page.locator('.conversation-preview-close').tap()
        view.settle()
        assert view.box()==rest
        preview()
        assert view.box()==moved
        shot = os.getenv('ORRERY_SHOT_DIR')
        if shot:
            page.screenshot(path=str(Path(shot)/f'pill{size[0]}.png'))
        page.set_viewport_size(dict(width=size[1],height=size[0]))
        view.settle()
        assert inside(view.box(),size[::-1])
        assert view.box()['top']>=view.box('.conversation-preview-head')['bottom']
        page.set_viewport_size(dict(width=size[0],height=size[1]))
        view.settle()
        assert view.box()==moved
        view.drag(0,0)
        assert view.opened()


def test_drag_leaves_it_where_released_and_remembers():
    with open_page() as view:
        before = view.box()
        view.drag(-137, 311)
        after = view.box()
        # Not an edge, not a corner: exactly the finger's distance.
        assert abs(after['left'] - before['left'] + 137) <= 1 and abs(after['top'] - before['top'] - 311) <= 1
        assert not view.opened()
        view.load()
        again = view.box()
        assert abs(again['left'] - after['left']) <= 1 and abs(again['top'] - after['top']) <= 1
        # Moved again, onto the composer: the person's choice stays put.
        view.drag(-60, view.box('.reader-composer')['top'] - again['top'])
        chosen = view.box()
        view.start_voice()
        assert view.box() == chosen


def test_previous_reader_and_pending_sticker_keep_separate_tap_targets():
    with open_page((360, 800)) as view:
        page = view.page
        view.js("OrreryMobileTerminal.open('OtherAgent')")
        wait_until(page, "OrreryMobileTerminal.current()==='OtherAgent'")
        launch = page.get_by_title('Open stickers', exact=True)
        back = page.get_by_title('Previous Reader', exact=True)
        launch.tap()
        page.get_by_title('Open sender Reader', exact=True).tap()
        wait_until(page, "OrreryMobileTerminal.current()==='SampleAgent'")
        back.wait_for()
        view.settle()
        slot = page.locator('.sticker-pill.auto-slot').bounding_box()
        left, right = back.bounding_box(), launch.bounding_box()
        assert slot['width'] >= 96 and min(left['width'], right['width']) >= 44
        assert left['x'] + left['width'] <= right['x']
        launch.tap()
        assert view.opened()
        view.js("document.querySelector('.sticker-deck').close()")
        back.tap()
        wait_until(page, "OrreryMobileTerminal.current()==='OtherAgent'")
        assert not view.opened()


def test_tap_opens_and_a_small_slip_is_still_a_tap():
    with open_page() as view:
        before = view.box()
        view.drag(4, 3)
        assert view.opened()
        view.js("document.querySelector('.sticker-deck').close()")
        view.settle()
        assert view.box() == before
        view.drag(-120, -200)
        assert not view.opened()
        view.drag(0, 0)
        assert view.opened()
        view.js("document.querySelector('.sticker-deck').close()")
        # Keyboards and screen readers still press the same buttons after a drag.
        view.drag(-20, -30)
        view.js("document.querySelector('[title=\"Open stickers\"]').focus()")
        view.page.keyboard.press('Enter')
        assert view.opened()


def test_a_screen_reader_opens_it_after_a_drag():
    with open_page() as view:
        view.drag(-120, -200)
        assert not view.opened()
        view.page.wait_for_timeout(1100)
        view.js('''()=>document.querySelector('.sticker-pill [title="Open stickers"]').dispatchEvent(new MouseEvent('click',{detail:1,bubbles:true,cancelable:true}))''')
        assert view.opened()


def test_mouse_drag_does_not_open():
    with open_page() as view:
        box = view.box('.sticker-pill [title="Open stickers"]')
        x, y = (box['left'] + box['right']) / 2, (box['top'] + box['bottom']) / 2
        view.page.mouse.move(x, y)
        view.page.mouse.down()
        view.page.mouse.move(x - 90, y + 150, steps=5)
        view.page.mouse.up()
        view.settle()
        assert not view.opened()
        assert abs(view.box('.sticker-pill [title="Open stickers"]')['top'] - box['top'] - 150) <= 1


def test_a_gesture_taken_by_the_system_puts_it_back():
    with open_page() as view:
        before = view.box()
        view.drag(-200, -200, end='touchCancel')
        assert view.box() == before
        assert view.js("localStorage.getItem('orrery.mobile.sticker-spot')") is None


def test_a_reader_redraw_does_not_drop_it():
    with open_page() as view:
        before = view.box()
        x, y = before['left'] + 20, before['top'] + 20
        view.touch('touchStart', x, y)
        view.touch('touchMove', x - 60, y + 60)
        view.js("(()=>{const p=document.querySelector('.sticker-pill'),r=p.parentNode;p.remove();r.append(p)})()")
        view.touch('touchMove', x - 100, y + 150)
        view.touch('touchEnd')
        view.settle()
        assert abs(view.box()['left'] - before['left'] + 100) <= 1 and abs(view.box()['top'] - before['top'] - 150) <= 1


def test_a_second_finger_does_not_end_the_drag():
    with open_page() as view:
        before = view.box()
        x, y = before['left'] + 20, before['top'] + 20
        first, second = dict(x=x - 60, y=y + 90, id=1), dict(x=x - 40, y=y + 85, id=2)
        send = lambda kind, *points: view.client.send('Input.dispatchTouchEvent', dict(type=kind, touchPoints=list(points)))
        send('touchStart', dict(x=x, y=y, id=1))
        send('touchMove', first)
        send('touchStart', first, second)
        send('touchMove', dict(first, x=x - 100, y=y + 150), second)
        send('touchEnd')
        view.settle()
        assert abs(view.box()['left'] - before['left'] + 100) <= 1 and abs(view.box()['top'] - before['top'] - 150) <= 1
        assert view.js("localStorage.getItem('orrery.mobile.sticker-spot')") and not view.opened()


def test_off_screen_and_rotation_come_back_in_view():
    with open_page() as view:
        view.drag(-900, -2000)
        assert inside(view.box(), PHONE)
        view.drag(150, 1500)
        low = view.box()
        assert inside(low, PHONE)
        view.page.set_viewport_size(dict(width=844, height=390))
        view.settle()
        assert inside(view.box(), (844, 390))
        view.page.set_viewport_size(dict(width=390, height=844))
        view.settle()
        assert view.box() == low


def test_keyboard_only_lends_it_a_place():
    with open_page() as view:
        view.drag(-150, 430)
        chosen = view.box()
        shrink = """(height)=>{const real=window.realViewport||=window.visualViewport;
          Object.defineProperty(window,'visualViewport',{configurable:true,value:height?{height,offsetTop:0,scale:1,addEventListener(){}}:real});
          real.dispatchEvent(new Event('resize'));}"""
        view.js(shrink, 500)
        view.settle()
        assert view.box()['bottom'] <= 500
        view.js(shrink, 0)
        view.settle()
        assert view.box() == chosen


@pytest.mark.parametrize('size', [PHONE, (834, 1112)])
def test_sticker_reply_voice(size):
    with open_page(size) as v:
        v.js("""() => {
          const fetch=window.fetch;
          window.fetch=async (url,...args)=>{
            const res=await fetch(url,...args);
            if(!String(url).startsWith('/view/stickers'))return res;
            const list=await res.json();
            list.items.push({...list.items[0],key:'b'.repeat(32),question:'Second question'});
            if(window.answered)list.items.shift();
            return new Response(JSON.stringify({...list,count:list.items.length,revision:window.answered?4:3}));
          };
          OrreryStickers.observe({revision:3,count:2,origin_instance:'f'.repeat(32)});
        }""")
        v.page.locator('.sticker-pill [title="Open stickers"]').tap()
        mic = v.page.locator('section:not([inert]) > .sticker-answer .sticker-field [aria-pressed=false]')
        mic.wait_for()
        assert v.js("""() => {const buttons=[...document.querySelectorAll('.sticker-field button')];
            return buttons.length===3 && buttons.every(b=>b.offsetTop===buttons[0].offsetTop&&b.getBoundingClientRect().right<=innerWidth)}""")
        mic.tap()
        wait_until(v.page, "window.lastVoice?.ready")
        v.js("lastVoice.emit({text:'First words',generation:0})")
        field = v.page.locator('.sticker-field input')
        wait_until(v.page, "document.querySelector('.sticker-field input').value==='First words'")
        v.page.locator('.sticker-field [aria-pressed=true]').tap()
        v.js("lastVoice.emit({finished:true,generation:0})")
        field.fill('Revised')
        mic.tap()
        assert v.js("readerVoiceBusy()")
        v.page.locator('[title="Next"]').tap()
        wait_until(v.page, "!readerVoiceBusy()")
        v.page.locator('[title="Previous"]').tap()
        wait_until(v.page, "document.querySelector('.sticker-field input').value==='Revised'")
        mic.tap()
        assert v.js("readerVoiceBusy()")
        v.page.locator('[title="Back to Reader"]').tap()
        wait_until(v.page, "!readerVoiceBusy()")
        v.page.locator('.sticker-pill [title="Open stickers"]').tap()
        mic.tap()
        assert v.js("readerVoiceBusy()")
        v.js("window.answered=true")
        v.js("OrreryStickers.observe({revision:4,count:1,origin_instance:'f'.repeat(32)})")
        wait_until(v.page, "!readerVoiceBusy()")


def test_home_sticker_voice_stops_when_hidden():
    with open_page() as v:
        v.js("OrreryMobileTerminal.close()")
        wait_until(v.page, "!OrreryMobileTerminal.current()")
        v.page.locator('.sticker-pill [title="Open stickers"]').tap()
        v.page.get_by_role('button', name='Dictate reply').tap()
        wait_until(v.page, "window.lastVoice?.ready")
        assert v.js("readerVoiceBusy()")
        v.js("lastVoice.emit({text:'Keep these words',generation:0})")
        wait_until(v.page, "document.querySelector('.sticker-field input').value==='Keep these words'")
        assert v.js("readerVoiceBusy()")
        for hidden in (True, False):
            v.js("""hidden=>{
                Object.defineProperty(document,'hidden',{configurable:true,value:hidden});
                document.dispatchEvent(new Event('visibilitychange'));
            }""", hidden)
            assert not v.js("readerVoiceBusy()")
        assert v.page.locator('.sticker-field input').input_value() == 'Keep these words'


def test_new_question_grows_inward_and_folds_back():
    with open_page() as view:
        view.drag(-165, 300)
        left = view.box()
        view.observe(2)
        view.page.locator('.sticker-pill .sticker-summary').wait_for()
        view.settle()
        assert inside(view.box(), PHONE) and view.box()['right'] > left['right']
        view.page.get_by_title('Collapse').click()
        view.settle()
        assert view.box() == left


@pytest.mark.parametrize('size', [PHONE, (360, 740), (844, 390)], ids=str)
@pytest.mark.parametrize('demo', [False, True], ids=['plain', 'demo'])
def test_untouched_pill_stays_clear_of_the_voice_controls(size, demo):
    shots = os.environ.get('ORRERY_SHOT_DIR')
    root = os.environ.get('ORRERY_DEMO_BRIDGE_ROOT')
    if demo and not root:
        pytest.skip('paired desktop scripts required')

    def shoot(view, name):
        if shots:
            Path(shots).mkdir(parents=True, exist_ok=True)
            data = view.client.send('Page.captureScreenshot', dict(format='png'))['data']
            (Path(shots) / f"{size[0]}x{size[1]}{'-demo' if demo else ''}-{name}.png").write_bytes(base64.b64decode(data))

    words = dict(demo=dict(version=1, supported=True, on=True, words=['Sample'],
                           identity=dict(users=['fixture'], hosts=['fixture-host']))) if demo else {}
    with open_page(size, **words) as view:
        if demo:
            wait_until(view.page, 'Boolean(window.OrreryDemo?.on)')
        rest = view.box()
        assert inside(rest, size)
        shoot(view, '1-rest')
        view.start_voice()
        voice = view.box()
        shoot(view, '2-voice')
        assert inside(voice, size) and voice['bottom'] <= view.box('.reader-composer')['top']
        view.page.get_by_title('Voice details').click()
        view.settle()
        shoot(view, '3-voice-settings')
        assert inside(view.box(), size) and view.box()['bottom'] <= view.box('.reader-composer')['top']
        view.page.get_by_title('Voice details').click()
        view.settle()
        view.drag(-round(size[0] * .5), -round(size[1] * .22))
        shoot(view, '4-voice-moved')
        moved = view.box()
        view.page.get_by_title('End dictation').click()
        view.settle()
        assert view.box() == moved
        assert json.loads(view.js("localStorage.getItem('orrery.mobile.sticker-spot')"))
