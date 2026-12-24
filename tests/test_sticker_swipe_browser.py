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

    def touch(self, kind, x=0, y=0):
        self.client.call('Input.dispatchTouchEvent', type=kind, touchPoints=[] if kind == 'touchEnd' else [dict(x=x, y=y, id=1)])

    def tap(self, selector):
        self.touch('touchStart', *self.at(selector))
        self.touch('touchEnd')

    def swipe(self, dx, dy=0, start='h3', steps=8, hold=0, end=True):
        x, y = self.at(start) if isinstance(start, str) else start
        self.touch('touchStart', x, y)
        for step in range(1, steps + 1):
            self.touch('touchMove', x + dx*step/steps, y + dy*step/steps)
            time.sleep(.012)
        time.sleep(hold)
        if end:
            self.touch('touchEnd')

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
    deck.shot(f'phone-swipe-{deck.js("innerWidth")}')
    # The sticker is under the finger, and the next one shows beneath it.
    assert -152 < deck.js("parseFloat(getComputedStyle(%s).translate)" % CARD) < -130
    assert deck.js("document.querySelector('.sticker-loose h3').textContent") == 'Question 2?'
    assert deck.js("document.querySelector('.sticker-deck').scrollLeft") == 0
    deck.touch('touchEnd')
    assert deck.question() == 'Question 2?'  # At once, while the old one is still leaving.
    deck.swipe(-150)
    assert deck.question() == 'Question 3?' and deck.place() == '3 / 3'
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
    deck.swipe(-70, start='.sticker-send,.sticker-field button', steps=4)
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
    for _ in range(5):
        deck.touch('touchStart', x, y)
        deck.touch('touchEnd')
        time.sleep(.06)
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
    deck.wait('window.sent.length===1&&!!document.querySelector(".sticker-field button:not(:disabled)")')
    assert deck.js("document.querySelector('.sticker-deck').open")
    if says:
        assert deck.js("document.querySelector('.sticker-unsent').textContent") == says
        assert deck.js("document.querySelector('.sticker-field output').textContent") == 'OK'
    else:
        assert deck.js("document.querySelector('.sticker-notice').textContent") == 'Unconfirmed · Retry'
        assert deck.js(CARD + ".querySelector('input').readOnly") and deck.js(CARD + ".querySelector('.sticker-ok').disabled")
        deck.js("window.answer=200")
        deck.tap('.sticker-field button')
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
