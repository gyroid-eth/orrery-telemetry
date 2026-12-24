"""Real phone page: answer a sticker by choosing, on the same sheet as the reply field."""
import json
from pathlib import Path
import re
import subprocess
import time

import pytest

from mobile_reader_browser import phone  # noqa: F401
from test_sticker_attach_browser import IMAGE, attached, choose, uploads
from test_sticker_swipe_browser import CARD, Deck

ROOT = Path(__file__).resolve().parents[1]
ONE = 'Tests passed on all three apps. Pick one: Merge | Wait'
ANY = 'Everything below is tested. Pick any: Sticker choices | Phone swipe | Voice call fix | New docs'
LONG = ('今はすぐに切れます。 Pick one: 切らずに待って、マイクが戻ったらそのまま続ける。30 秒戻らない時だけ切る | 切る前に音で知らせて、続けるかを聞く'
        ' | すぐに切って、理由を画面に残す | Keep the call and show a small banner at the top | averyveryverylongwordwithoutanyspaceatall')


def option(n):
    return f'.sticker-choice:nth-child({n})'


def last(deck):
    return deck.js('window.sent.at(-1)?.text')


def test_only_the_written_form_becomes_choices():
    source = (ROOT / 'dashboard/mobile/stickers.js').read_text(encoding='utf-8')
    parser = re.search(r'^function choices\(.*?^}', source, re.S | re.M)[0]
    cases = json.loads((ROOT / 'tests/fixtures/sticker_choices.json').read_text(encoding='utf-8'))
    run = subprocess.run(['node', '-e', parser + ';console.log(JSON.stringify(JSON.parse(process.argv[1]).map(c=>choices(c.detail))))',
                          json.dumps(cases)], capture_output=True, text=True, check=True)
    for case, got in zip(cases, json.loads(run.stdout), strict=True):
        want = None if case['list'] is None else {key: case[key] for key in ('many', 'list', 'before')}
        assert got == want, case['detail']


def test_one_tap_answers_once_with_the_chosen_words(phone):  # noqa: F811
    deck = Deck(phone, detail=ONE, wait_ms=400)
    deck.tap(option(1))  # Too soon after the sticker appeared.
    assert deck.js('window.sent.length') == 0
    deck.rest()
    assert not deck.js(f"!!{CARD}.querySelector('.sticker-ok')")
    assert deck.js(CARD + ".querySelector('p').textContent") == 'Tests passed on all three apps.'
    deck.shot('one')
    x, y = deck.at(option(1))
    for _ in range(4):
        deck.touch('touchStart', x, y)
        deck.touch('touchEnd')
    deck.wait('window.sent.length===1')
    assert deck.js(f"{CARD}.querySelector('.is-chosen span').textContent") == 'Merge'
    deck.shot('one-sending')
    deck.wait("%s.querySelector('h3').textContent==='Question 2?'" % CARD)
    assert deck.js('window.sent.length') == 1 and last(deck) == 'Merge'
    deck.rest()
    assert deck.js(f"!!{CARD}.querySelector('.sticker-ok')") and not deck.js(f"!!{CARD}.querySelector('.sticker-choice')")


def test_a_tap_meant_for_the_field_does_not_choose_the_last_answer(phone):  # noqa: F811
    deck = Deck(phone, detail=ONE)
    deck.rest()
    x, _ = deck.at(option(2))
    bottom = deck.js(f"{CARD}.querySelector('{option(2)}').getBoundingClientRect().bottom")
    deck.touch('touchStart', x, bottom - 6)
    deck.touch('touchEnd')
    deck.wait("document.activeElement.matches('.sticker-field input')")
    assert deck.js('window.sent.length') == 0
    deck.touch('touchStart', x, bottom - 14)
    deck.touch('touchEnd')
    deck.wait('window.sent.length===1')
    assert last(deck) == 'Wait'


def test_a_swipe_that_starts_on_a_choice_does_not_answer(phone):  # noqa: F811
    deck = Deck(phone, detail=ONE)
    deck.rest()
    deck.swipe(-150, start=option(1))
    deck.rest()
    assert deck.question() == 'Question 2?' and deck.js('window.sent.length') == 0


def test_a_finger_that_moves_or_starts_elsewhere_does_not_answer(phone):  # noqa: F811
    deck = Deck(phone, detail=ONE)
    deck.rest()
    x, y = deck.at(option(1))
    for start, end in (((x, y), (x, y + 12)), (deck.at('h3'), (x, y))):  # Slid within the choice; came down on the question.
        deck.touch('touchStart', *start)
        deck.touch('touchMove', *end)
        deck.touch('touchEnd')
        time.sleep(.1)
    deck.touch('touchStart', x, y)
    deck.touch('touchMove', x + 40, y)
    deck.js(f"{CARD}.querySelector('{option(1)}').click()")  # A key must not act in mid-swipe.
    assert deck.js('window.sent.length') == 0
    deck.touch('touchEnd')


def test_several_answers_wait_for_the_arrow_and_survive_a_swipe(phone):  # noqa: F811
    deck = Deck(phone, detail=ANY)
    deck.rest()
    assert deck.js(CARD + ".querySelector('.sticker-field [title^=Send]').disabled")
    for n in (3, 2, 1, 2):
        deck.tap(option(n))
    deck.write('docs can wait')
    deck.swipe(-150)
    deck.rest()
    deck.swipe(150)
    deck.rest()
    checked = f"Array.from({CARD}.querySelectorAll('.sticker-choice'),e=>e.getAttribute('aria-checked'))"
    assert deck.js(checked) == ['true', 'false', 'true', 'false']
    assert deck.js(CARD + ".querySelector('.sticker-field [title^=Send]').title") == 'Send 2 choices'
    assert deck.js(CARD + ".querySelector('.sticker-picks').textContent") == '2' and deck.js('window.sent.length') == 0
    deck.shot('any')
    deck.tap('.sticker-field [title^=Send]')
    deck.wait('window.sent.length===1')
    assert last(deck) == 'Sticker choices\nVoice call fix\n\ndocs can wait'


def test_a_written_note_goes_with_the_choice_and_text_alone_still_works(phone):  # noqa: F811
    deck = Deck(phone, detail=ONE)
    deck.rest()
    deck.write('after 18:00 please')
    assert not deck.js(CARD + ".querySelector('.sticker-also').hidden")
    deck.shot('note')
    deck.tap(option(1))
    deck.wait('window.sent.length===1')
    assert last(deck) == 'Merge\n\nafter 18:00 please'


def test_text_alone_still_answers(phone):  # noqa: F811
    deck = Deck(phone, detail=ONE)
    deck.rest()
    deck.write('neither')
    deck.tap('.sticker-field [title^=Send]')
    deck.wait('window.sent.length===1')
    assert last(deck) == 'neither'


@pytest.mark.parametrize('status', [0, 409])
def test_a_choice_that_may_not_have_arrived_is_kept_whole(phone, status):  # noqa: F811
    deck = Deck(phone, count=1, detail=ANY, answer=status)
    deck.rest()
    deck.tap(option(1))
    deck.tap(option(4))
    deck.write('soon')
    deck.tap('.sticker-field [title^=Send]')
    deck.wait('window.sent.length===1&&!!document.querySelector(`.sticker-field [title^=Send]:not(:disabled),[title="Copy reply"]`)')
    if status:
        assert deck.js("document.querySelector('.sticker-field output').textContent") == 'Sticker choices\nNew docs\n\nsoon'
        return
    assert deck.js("document.querySelector('.sticker-notice').textContent") == 'Unconfirmed · Retry'
    assert deck.js(f"Array.from({CARD}.querySelectorAll('.sticker-choice')).every(e=>e.disabled)")
    assert deck.js(CARD + ".querySelector('input').value") == 'soon' and deck.js(CARD + ".querySelector('input').readOnly")
    deck.shot('any-unconfirmed')
    deck.js('window.answer=200')
    deck.tap('.sticker-field [title^=Send]')
    deck.wait("!document.querySelector('.sticker-deck').open")
    assert deck.js('window.sent.length===2&&JSON.stringify(window.sent[0])===JSON.stringify(window.sent[1])')


@pytest.mark.parametrize('phone', [(390, 844), (320, 640)], indirect=True)
def test_long_choices_are_whole_and_easy_to_press(phone):  # noqa: F811
    deck = Deck(phone, detail=LONG)
    deck.rest()
    boxes = deck.js(f"""Array.from({CARD}.querySelectorAll('.sticker-choice'),e=>{{const s=e.firstChild,b=e.getBoundingClientRect(),f={CARD}.querySelector('.sticker-answer').getBoundingClientRect();
      return [b.height,s.scrollWidth<=e.clientWidth&&s.getBoundingClientRect().right<=e.lastChild.getBoundingClientRect().left,b.left>=f.left&&b.right<=f.right,b.height-10>=38]}})""")
    assert len(boxes) == 5 and all(height >= 48 and whole and inside and tall for height, whole, inside, tall in boxes)
    assert deck.js("(()=>{const d=document.querySelector('.sticker-deck');return d.scrollWidth<=d.clientWidth})()")
    deck.shot(f'long-{deck.js("innerWidth")}')


def test_keyboard_and_demo_answer_too(phone):  # noqa: F811
    deck = Deck(phone, detail=ONE)
    deck.js("document.documentElement.dataset.demo='on'")
    deck.rest()
    deck.js(f"{CARD}.querySelector('{option(2)}').click()")  # Keyboards and screen readers click without a pointer.
    deck.wait('window.sent.length===1')
    assert last(deck) == 'Wait'


def test_a_screen_reader_can_press_a_choice(phone):  # noqa: F811
    deck = Deck(phone, detail=ONE)
    click = "%s.querySelector('%s').dispatchEvent(new MouseEvent('click',{detail:1,bubbles:true,cancelable:true,clientY:%d}))"
    deck.rest()
    x, y = deck.at(option(2))
    deck.swipe(0, 12, start=(x, y - 6), steps=4)  # A slip leaves nothing behind.
    time.sleep(1.1)
    assert deck.js('window.sent.length') == 0
    deck.js(click % (CARD, option(2), y))
    deck.wait('window.sent.length===1')
    assert last(deck) == 'Wait'


@pytest.mark.parametrize('detail,words', [(ONE, 'Merge'), (ANY, 'Sticker choices\nVoice call fix')])
def test_an_image_goes_with_the_chosen_words(phone, detail, words):  # noqa: F811
    phone[3].update(images=True, files=True)
    deck = Deck(phone, detail=detail, count=1, answer=0)
    deck.rest()
    choose(deck, 'photo', 'layout.png')
    attached(deck, 1)
    if detail == ONE:
        assert not deck.js(CARD + ".querySelector('.sticker-also').hidden")
        deck.shot('one-image')
        deck.tap(option(1))
    else:
        deck.write('like this')
        deck.tap(option(1))
        deck.tap(option(3))
        deck.shot('any-image')
        deck.tap('.sticker-field [title^=Send]')
        words += '\n\nlike this'
    deck.wait("document.querySelector('.sticker-notice')?.textContent==='Unconfirmed · Retry'")
    assert deck.js(CARD + ".querySelector('.sticker-choice').disabled")
    deck.js('window.answer=200')
    deck.tap('.sticker-field [title^=Send]')
    deck.wait("!document.querySelector('.sticker-deck').open")
    assert deck.js('window.sent[0].text') == f'{words}\n\n{IMAGE}'  # The words keep their own lines.
    assert deck.js('window.sent.length===2&&JSON.stringify(window.sent[0])===JSON.stringify(window.sent[1])')
    assert uploads(phone) == ['image']


def test_a_reply_that_is_too_long_keeps_the_note_and_the_choices(phone):  # noqa: F811
    phone[3].update(images=True, files=True)
    deck = Deck(phone, detail=ONE)
    deck.rest()
    choose(deck, 'photo', 'layout.png')
    attached(deck, 1)
    note = 'x' * deck.js(CARD + ".querySelector('.sticker-field input').maxLength")
    deck.js("(()=>{const i=%s.querySelector('.sticker-field input');i.value='%s';i.dispatchEvent(new Event('input'))})()" % (CARD, note))
    for _ in range(2):
        deck.tap(option(1))
        deck.wait("document.querySelector('.sticker-notice')?.textContent.startsWith('Too long')")
        assert deck.js('window.sent.length') == 0
        assert deck.js(CARD + ".querySelector('.sticker-field input').value") == note
        assert not deck.js(f"!!{CARD}.querySelector('.is-chosen,.sticker-choice:disabled')")


def test_a_tap_soon_after_a_swipe_answers_once(phone):  # noqa: F811
    deck = Deck(phone, detail=ONE)
    deck.rest()

    def back(gap):
        deck.swipe(-150)
        deck.rest()
        deck.swipe(150)
        time.sleep(gap)
    back(.1)
    deck.tap(option(1))  # Too soon, with or without Chrome's click.
    time.sleep(.3)
    assert deck.js('window.sent.length') == 0
    back(.5)
    x, _ = deck.at(option(2))
    bottom = deck.js(f"{CARD}.querySelector('{option(2)}').getBoundingClientRect().bottom")
    deck.touch('touchStart', x, bottom - 6)
    deck.touch('touchEnd')
    deck.wait("document.activeElement.matches('.sticker-field input')")  # Still the field's.
    time.sleep(.2)
    assert deck.js('window.sent.length') == 0
    deck.js('document.activeElement.blur()')
    back(.5)
    deck.tap(option(2))
    deck.wait('window.sent.length===1')
    time.sleep(.3)
    assert deck.js('window.sent.length') == 1 and last(deck) == 'Wait'
