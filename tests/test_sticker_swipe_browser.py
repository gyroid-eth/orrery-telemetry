"""Real phone page: swipe between stickers, and answer OK with one deliberate tap."""
import base64
import json
import os
from pathlib import Path
import time

import pytest

from mobile_reader_browser import phone  # noqa: F401

CARD = "document.querySelector('section.sticker-card:not(.sticker-loose)')"
QUESTION = CARD + ".querySelector('h3').textContent"
STILL = "document.querySelector('.sticker-deck').getAnimations({subtree:true}).every(a=>a.playState!=='running')&&!document.querySelector('.sticker-loose')"


class Deck:
    def __init__(self, phone, count=3, detail='', answer=200, wait_ms=0):  # noqa: F811
        self.client, self.js, self.wait, _ = phone
        self.client.call('Emulation.setTouchEmulationEnabled', enabled=True)
        rows = [dict(key=str(n)*32, revision=9-n, created=1797900000-n, name='SampleAgent', color=color, detail=detail if n == 1 else '',
                     question=f'Question {n}?', origin_instance='f'*32) for n, color in zip(range(1, count+1), ['gold', 'blue', 'mint'])]
        rows[0]['file'] = dict(label='plan.md', ref='b'*32)
        self.js("""(()=>{
          const request=window.fetch.bind(window),reply=(v,status=200)=>new Response(JSON.stringify(v),{status,headers:{'Content-Type':'application/json'}});
          window.rows=%s;window.revision=9;window.sent=[];window.answer=%d;
          window.fetch=async(url,...rest)=>{
            if(url==='/view/stickers/reply'){const body=JSON.parse(rest[0].body);window.sent.push(body);
              await new Promise(r=>setTimeout(r,%d));
              if(!window.answer)throw Error('lost');
              window.rows=window.rows.filter(r=>r.key!==body.key);window.revision++;return reply({status:window.answer},window.answer);}
            if(String(url).includes('preview?name=SampleAgent'))return reply({ok:true,kind:'text',label:'plan.md',truncated:false,notice:'',
              text:'| '+'wide column | '.repeat(12)+'\\n|'+'---|'.repeat(12)+'\\n| '+'value | '.repeat(12)});
            if(String(url).startsWith('/view/stickers'))return reply({origin_instance:'f'.repeat(32),revision:window.revision,
              count:window.rows.length,items:window.rows,before:null,writable:true});
            return request(url,...rest);
          };
          document.documentElement.dataset.demoSync='ready';
          window.tell=()=>OrreryStickers.observe({revision:window.revision,count:window.rows.length,origin_instance:'f'.repeat(32)});
          window.tell();
        })()""" % (json.dumps(rows), answer, wait_ms))
        self.js("document.querySelector('[title=\"Open stickers\"]').click()")
        self.wait("!!document.querySelector('.sticker-field')")

    def rest(self):
        time.sleep(.5)  # OK listens only after its sticker has been on screen for a moment.
        self.wait(STILL)

    def at(self, selector):
        return self.js("(()=>{const b=%s.querySelector(%s).getBoundingClientRect();return [b.x+b.width/2,b.y+b.height/2]})()" % (CARD, json.dumps(selector)))

    def touch(self, kind, x=0, y=0, at=None):
        self.client.call('Input.dispatchTouchEvent', type=kind, timestamp=at or time.time(), touchPoints=[] if kind == 'touchEnd' else [dict(x=x, y=y, id=1)])

    def tap(self, selector):
        self.touch('touchStart', *self.at(selector))
        self.touch('touchEnd')

    def swipe(self, dx, dy=0, start='h3', steps=8, hold=0, end=True, every=.014):
        x, y = self.at(start) if isinstance(start, str) else start
        began = time.time()  # A real finger keeps its own time, however slowly the page answers.
        self.touch('touchStart', x, y, began)
        for step in range(1, steps + 1):
            time.sleep(max(0, began + step*every - time.time()))
            self.touch('touchMove', x + dx*step/steps, y + dy*step/steps, began + step*every)
        time.sleep(hold)
        if end:
            self.touch('touchEnd', at=began + steps*every + .014 + hold)

    def question(self):
        return self.js(QUESTION)

    def place(self):
        return self.js("document.querySelector('.sticker-rail small').textContent")

    def write(self, text):
        self.js("(()=>{const i=%s.querySelector('input');i.value=%s;i.oninput()})()" % (CARD, json.dumps(text)))

    def shot(self, name):
        folder = os.environ.get('ORRERY_SHOT_DIR')
        if folder:
            (Path(folder) / f'{name}.png').write_bytes(base64.b64decode(self.client.call('Page.captureScreenshot', format='png')['data']))


@pytest.mark.parametrize('phone', [(390, 844), (320, 640)], indirect=True)
def test_swiping_goes_on_and_back_and_stops_at_the_ends(phone):  # noqa: F811
    deck = Deck(phone, detail='A longer explanation. ' * 12)
    deck.swipe(-150, end=False)
    # The sticker is under the finger, and the next one shows beneath it.
    # Chrome draws a fast finger a little ahead of its last report.
    deck.wait("parseFloat(getComputedStyle(%s).translate)<-130" % CARD)
    assert deck.js("parseFloat(getComputedStyle(%s).translate)" % CARD) > -175
    deck.shot(f'phone-swipe-{deck.js("innerWidth")}')  # A move still on its way would arrive at half its place.
    assert deck.js("document.querySelector('.sticker-loose h3').textContent") == 'Question 2?'
    assert deck.js("document.querySelector('.sticker-deck').scrollLeft") == 0
    deck.touch('touchEnd')
    assert deck.question() == 'Question 2?'  # At once, while the old one is still leaving.
    deck.swipe(-150)
    deck.wait("%s.querySelector('h3').textContent==='Question 3?'" % CARD)
    assert deck.place() == '3 / 3'
    deck.rest()
    deck.swipe(-200, end=False)
    assert -48 <= deck.js("parseFloat(getComputedStyle(%s).translate)" % CARD) < -20
    deck.touch('touchEnd')
    deck.rest()
    assert deck.question() == 'Question 3?'
    deck.swipe(150)
    deck.swipe(150)
    assert deck.question() == 'Question 1?' and deck.place() == '1 / 3'
    deck.rest()
    assert deck.js("(()=>{const d=document.querySelector('.sticker-deck'),b=d.getBoundingClientRect();return b.bottom===innerHeight&&!d.firstChild.style.marginTop&&d.scrollWidth<=d.clientWidth})()")


def test_a_small_slow_or_vertical_move_changes_nothing(phone):  # noqa: F811
    deck = Deck(phone, detail='A longer explanation. ' * 21)
    for dx, dy, hold in [(-60, 0, .15), (-8, 0, 0), (-40, -160, 0), (-120, 0, 0)]:
        deck.swipe(dx, dy, hold=hold, end=dx != -120)
        if dx == -120:  # Out, then back again.
            x, y = deck.at('h3')
            for back in range(6):
                deck.touch('touchMove', x + back*18, y)
                time.sleep(.016)
            deck.touch('touchEnd')
        deck.rest()
        assert deck.question() == 'Question 1?', (dx, dy)
    assert deck.js('window.sent.length') == 0


def test_a_flick_and_a_swipe_over_ok_never_press_it(phone):  # noqa: F811
    deck = Deck(phone)
    deck.rest()
    deck.swipe(70, start='.sticker-ok', steps=4)  # Stays at the first sticker.
    deck.swipe(12, start='.sticker-ok', steps=3)  # Lifted while still over OK.
    deck.swipe(0, -30, start='.sticker-ok')
    deck.rest()
    deck.swipe(-70, start='[title="Send reply"]', steps=4)
    assert deck.question() == 'Question 2?'
    deck.tap('.sticker-ok')  # The next OK came up beneath the finger.
    time.sleep(.2)
    assert deck.js('window.sent.length') == 0
    deck.rest()
    deck.tap('.sticker-ok')
    deck.wait('window.sent.length===1')
    assert deck.js('window.sent[0].text') == 'OK' and deck.js('window.sent[0].key') == '2'*32
    assert deck.js("Object.keys(window.sent[0]).sort().join()") == 'key,operation_id,origin_instance,revision,text'


def test_ok_opened_with_a_double_tap_is_not_pressed(phone):  # noqa: F811
    deck = Deck(phone)
    deck.tap('.sticker-ok')
    time.sleep(.2)
    assert deck.js('window.sent.length') == 0


def test_two_taps_send_once_and_the_next_sticker_waits(phone):  # noqa: F811
    deck = Deck(phone, wait_ms=150)
    deck.rest()
    x, y = deck.at('.sticker-ok')
    began = time.time()
    for n in range(5):
        deck.touch('touchStart', x, y, began + n*.08)
        deck.touch('touchEnd', at=began + n*.08 + .03)
    deck.wait(QUESTION + "==='Question 2?'")
    deck.rest()
    assert deck.js('window.sent.map(s=>s.key[0]).join()') == '1'
    assert deck.js("document.querySelector('.sticker-notice').textContent") == 'Reply sent'


def test_a_draft_survives_swiping_and_turns_ok_off(phone):  # noqa: F811
    deck = Deck(phone)
    deck.write('Half written')
    assert deck.js(CARD + ".querySelector('.sticker-ok').disabled")
    deck.swipe(-150)
    assert not deck.js(CARD + ".querySelector('.sticker-ok').disabled")
    deck.rest()
    deck.swipe(150)
    deck.rest()
    assert deck.js(CARD + ".querySelector('input').value") == 'Half written'
    deck.tap('.sticker-ok')
    time.sleep(.2)
    assert deck.js('window.sent.length') == 0


@pytest.mark.parametrize('status, says', [(409, 'Closed · Not sent'), (0, None)])
def test_an_ok_that_may_not_have_arrived_stays(phone, status, says):  # noqa: F811
    deck = Deck(phone, count=1, answer=status)
    deck.rest()
    deck.tap('.sticker-ok')
    deck.wait('window.sent.length===1&&!!document.querySelector(`[title="Send reply"]:not(:disabled),[title="Copy reply"]`)')
    assert deck.js("document.querySelector('.sticker-deck').open")
    if says:
        assert deck.js("document.querySelector('.sticker-unsent').textContent") == says
        assert deck.js("document.querySelector('.sticker-field output').textContent") == 'OK'
    else:
        assert deck.js("document.querySelector('.sticker-notice').textContent") == 'Unconfirmed · Retry'
        assert deck.js(CARD + ".querySelector('input').readOnly") and deck.js(CARD + ".querySelector('.sticker-ok').disabled")
        deck.js("window.answer=200")
        deck.tap('[title="Send reply"]')
        deck.wait("!document.querySelector('.sticker-deck').open")
        assert deck.js('window.sent[0].operation_id===window.sent[1].operation_id')


def test_the_last_ok_closes_the_stickers(phone):  # noqa: F811
    deck = Deck(phone, count=1)
    deck.rest()
    deck.tap('.sticker-ok')
    deck.wait("!document.querySelector('.sticker-deck').open")
    assert deck.js('window.sent.length') == 1


def test_a_wide_file_scrolls_and_selected_text_stays(phone):  # noqa: F811
    deck = Deck(phone)
    deck.rest()
    deck.tap('.sticker-file-toggle')
    deck.wait("!!document.querySelector('.sticker-file table')")
    deck.rest()
    deck.swipe(-150, start='.sticker-file table')
    deck.rest()
    assert deck.question() == 'Question 1?'
    deck.swipe(-150)
    deck.rest()
    assert deck.question() == 'Question 2?' and not deck.js("!!document.querySelector('.sticker-file')")
    deck.js("getSelection().selectAllChildren(%s.querySelector('h3'))" % CARD)
    deck.swipe(-150)
    assert deck.question() == 'Question 2?'


def test_news_does_not_take_the_sticker_from_the_finger(phone):  # noqa: F811
    deck = Deck(phone)
    deck.swipe(-150, end=False)
    deck.js("(()=>{const old=window.rows;window.rows=[old[0],old[2]];window.revision++;window.tell();document.querySelector('.sticker-deck').dispatchEvent(new Event('x'))})()")
    time.sleep(.2)
    deck.touch('touchEnd')
    deck.rest()
    assert deck.question() != 'Question 1?'


def test_reduced_motion_only_fades(phone):  # noqa: F811
    deck = Deck(phone)
    deck.client.call('Emulation.setEmulatedMedia', features=[dict(name='prefers-reduced-motion', value='reduce')])
    deck.swipe(-150)
    assert deck.question() == 'Question 2?' and not deck.js("!!document.querySelector('.sticker-loose')")
    assert deck.js("document.querySelector('.sticker-deck').getAnimations({subtree:true}).every(a=>a.effect.getTiming().duration<=120)")


def press_while_the_first_is_sent(deck):
    """Answer the first sticker, move on, and rest a finger on the second one's OK while it cannot be pressed."""
    deck.rest()
    deck.tap('.sticker-ok')
    deck.wait('window.sent.length===1')
    deck.swipe(-150)
    deck.rest()
    # Sending the first answer no longer locks the second. Composition still does.
    assert not deck.js(CARD + ".querySelector('.sticker-ok').disabled")
    deck.js(CARD + ".querySelector('input').oncompositionstart()")
    assert deck.js(CARD + ".querySelector('.sticker-ok').disabled")
    deck.touch('touchStart', *deck.at('.sticker-ok'))
    deck.js(CARD + ".querySelector('input').oncompositionend()")
    deck.wait("!%s.querySelector('.sticker-ok').disabled" % CARD)
    time.sleep(.1)
    deck.touch('touchEnd')
    time.sleep(.3)


def test_a_finger_down_before_ok_could_be_pressed_sends_nothing(phone):  # noqa: F811
    deck = Deck(phone, wait_ms=1500)
    press_while_the_first_is_sent(deck)
    assert deck.question() == 'Question 2?'
    assert deck.js('window.sent.map(s=>s.key[0]).join()') == '1'
    deck.tap('.sticker-ok')  # A new touch works.
    deck.wait('window.sent.length===2')


def test_two_taps_on_the_list_open_a_sticker_without_answering(phone):  # noqa: F811
    deck = Deck(phone)
    deck.rest()
    deck.swipe(-150)
    deck.rest()
    ok = deck.at('.sticker-ok')
    deck.js("document.querySelector('[title=\"All stickers\"]').click()")
    time.sleep(.5)
    x, y = deck.js("(()=>{const b=document.querySelectorAll('.sticker-card')[1].getBoundingClientRect();return [b.x+45,b.y+b.height/2]})()")
    deck.touch('touchStart', x, y)
    deck.touch('touchEnd')
    deck.wait("!!document.querySelector('.sticker-ok')")
    deck.touch('touchStart', *ok)
    deck.touch('touchEnd')
    time.sleep(.3)
    assert deck.question() == 'Question 2?' and deck.js('window.sent.length') == 0
    deck.rest()
    deck.tap('.sticker-ok')
    deck.wait('window.sent.length===1')


@pytest.mark.parametrize('dx, dy', [(0, 12), (0, -12), (12, 0), (8, 8)])
def test_a_slip_on_ok_sends_nothing(phone, dx, dy):  # noqa: F811
    deck = Deck(phone)
    deck.rest()
    x, y = deck.at('.sticker-ok')
    deck.swipe(dx, dy, start=(x - dx/2, y - dy/2), steps=4)
    time.sleep(.3)
    assert deck.js('window.sent.length') == 0


def test_enter_answers_only_at_rest(phone):  # noqa: F811
    deck = Deck(phone)

    def enter():
        for kind in ('keyDown', 'keyUp'):
            deck.client.call('Input.dispatchKeyEvent', type=kind, key='Enter', code='Enter', windowsVirtualKeyCode=13, **({'text': '\r'} if kind == 'keyDown' else {}))
        time.sleep(.2)
    deck.rest()
    focus = CARD + ".querySelector('.sticker-ok').focus()"
    deck.js(focus)
    x, y = deck.at('h3')
    deck.swipe(-300, start=(350, y), end=False)
    enter()
    assert deck.js('window.sent.length') == 0
    deck.touch('touchEnd')
    deck.js(focus)
    enter()
    assert deck.js('window.sent.length') == 0
    deck.rest()
    deck.js(focus)
    enter()
    assert deck.js('window.sent.map(s=>s.key[0]).join()') == '2'


def test_a_lost_answer_is_told_on_its_own_sticker(phone):  # noqa: F811
    deck = Deck(phone, answer=0, wait_ms=900)
    deck.rest()
    deck.tap('.sticker-ok')
    deck.wait('window.sent.length===1')
    deck.swipe(-150)
    deck.wait("!%s.querySelector('.sticker-ok').disabled" % CARD)
    assert deck.question() == 'Question 2?' and not deck.js("!!document.querySelector('.sticker-deck>.sticker-notice')")
    deck.rest()
    deck.swipe(150)
    deck.rest()
    assert deck.js("document.querySelector('.sticker-deck>.sticker-notice').textContent") == 'Unconfirmed · Retry'
    deck.js("document.querySelector('[title=\"All stickers\"]').click()")
    assert deck.js("[...document.querySelectorAll('.sticker-card')].map(c=>c.textContent.includes('Unconfirmed'))") == [True, False, False]


def test_an_open_file_keeps_its_place(phone):  # noqa: F811
    deck = Deck(phone)
    deck.js("(()=>{const f=window.fetch;window.fetch=async(u,...r)=>String(u).includes('preview?name=')?new Response(JSON.stringify({ok:true,kind:'text',label:'plan.md',truncated:false,notice:'',text:'Line.\\n\\n'.repeat(200)}),{headers:{'Content-Type':'application/json'}}):f(u,...r)})()")
    deck.rest()
    deck.tap('.sticker-file-toggle')
    deck.wait("document.querySelector('.sticker-file')?.scrollHeight>1000")
    deck.js("document.querySelector('.sticker-file').scrollTop=340")
    deck.rest()
    deck.swipe(-150)
    deck.rest()
    deck.swipe(150)
    deck.rest()
    assert deck.js("document.querySelector('.sticker-file').scrollTop") == 340


def test_a_flick_counts_when_the_page_is_busy(phone):  # noqa: F811
    deck = Deck(phone)
    deck.rest()
    deck.swipe(-70, steps=1, every=.09)  # All that was reported of it.
    assert deck.question() == 'Question 2?'


def test_a_screen_reader_can_press_ok(phone):  # noqa: F811
    deck = Deck(phone)
    click = CARD + ".querySelector('.sticker-ok').dispatchEvent(new MouseEvent('click',{detail:1,bubbles:true,cancelable:true}))"
    sent = 'window.sent.map(s=>s.key[0]).join()'
    deck.rest()
    x, y = deck.at('.sticker-ok')
    deck.swipe(0, 12, start=(x, y - 6), steps=4)  # A slip leaves nothing behind.
    time.sleep(1.1)
    deck.js(click)
    deck.wait('window.sent.length===1')
    deck.wait(CARD + ".querySelector('h3').textContent==='Question 2?'")
    deck.js(click)  # The next sticker has only just come.
    time.sleep(.2)
    assert deck.js(sent) == '1'
    deck.rest()
    deck.swipe(-150)  # Neither does a swipe.
    time.sleep(1.2)
    deck.js(click)
    deck.wait('window.sent.length===2')
    assert deck.js(sent) == '1,3'


def test_a_slip_whose_click_comes_late_sends_nothing(phone):  # noqa: F811
    deck = Deck(phone)
    deck.rest()
    deck.js("window.clicks=0;addEventListener('click',()=>window.clicks++,true);addEventListener('pointerup',()=>{const end=performance.now()+1300;while(performance.now()<end);},true)")
    x, y = deck.at('.sticker-ok')
    deck.swipe(0, 12, start=(x, y - 6), steps=4)
    deck.wait('window.clicks===1')
    time.sleep(.2)
    assert deck.js('window.sent.length') == 0


def test_taps_soon_after_a_swipe_press_once(phone):  # noqa: F811
    deck = Deck(phone)
    deck.rest()
    for gap, place in ((.1, '3 / 3'), (.3, '1 / 3'), (.8, '3 / 3')):  # Chrome drops the click of the first two.
        deck.swipe(-150 if place == '3 / 3' else 150)
        time.sleep(gap)
        x, y = deck.js("(()=>{const b=document.querySelector('[title=%s]').getBoundingClientRect();return [b.x+b.width/2,b.y+b.height/2]})()" % ('Next' if place == '3 / 3' else 'Previous'))
        deck.touch('touchStart', x, y)
        deck.touch('touchEnd')
        time.sleep(.3)
        assert deck.place() == place
        deck.rest()
    deck.swipe(150)
    time.sleep(.1)
    deck.tap('.sticker-ok')  # Too soon for OK, with or without Chrome's click.
    time.sleep(.45)
    assert deck.js('window.sent.length') == 0
    x, y = deck.at('.sticker-ok')
    deck.swipe(0, 12, start=(x, y - 6), steps=4)
    time.sleep(.2)
    assert deck.js('window.sent.length') == 0
    deck.swipe(150)
    time.sleep(.5)
    deck.tap('.sticker-ok')
    deck.wait('window.sent.length===1')
    time.sleep(.3)
    assert deck.js('window.sent.map(s=>s.key[0]).join()') == '1'


def test_a_second_finger_on_ok_sends_nothing(phone):  # noqa: F811
    deck = Deck(phone)
    deck.rest()
    x, y = deck.at('h3')

    def fingers(kind, *points):
        deck.client.call('Input.dispatchTouchEvent', type=kind, touchPoints=list(points))
    fingers('touchStart', dict(x=x, y=y, id=1))
    for step in (15, 30, 45):
        fingers('touchMove', dict(x=x - step, y=y, id=1))
    time.sleep(.1)
    ok = dict(zip('xy', deck.at('.sticker-ok')), id=2)  # Where the first finger has moved it.
    fingers('touchStart', dict(x=x - 45, y=y, id=1), ok)
    assert deck.js("document.elementFromPoint(%s,%s).className" % (ok['x'], ok['y'])).startswith('sticker-action sticker-ok')
    time.sleep(.06)
    fingers('touchEnd', ok)  # Only the second one lifts.
    time.sleep(.3)
    fingers('touchEnd')
    time.sleep(.2)
    assert deck.js('window.sent.length') == 0 and deck.question() == 'Question 1?'
