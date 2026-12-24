"""The phone Reader shows an answer to a sticker as its question and the answer, not as the sent text."""
from contextlib import contextmanager
import os

import pytest

from mobile_reader_browser import serve_reader, wait_until

LONG = 'Should the nightly build move to the larger runner, which costs more, or stay where it is? ' * 3
FILE = dict(kind='image', label='screen.png', ref='a' * 32)
PNG = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=='


def said(key, text, **more):
    return dict(id=key, kind='text', role='user', text=text, ts='2026-01-01T08:45:00Z', **more)


@contextmanager
def reader(events, **state):
    cdp = os.environ.get('ORRERY_CDP_URL')
    if not cdp:
        pytest.skip('ORRERY_CDP_URL is required for the real phone page')
    playwright = pytest.importorskip('playwright.sync_api')
    preview = dict(ok=True, kind='image', data=PNG, mime='image/png', width=1, height=1, notice='')
    with serve_reader(dict(events=events, file_preview=preview, **state)) as (origin, _), playwright.sync_playwright() as pw:
        context = pw.chromium.connect_over_cdp(cdp).new_context(viewport=dict(width=390, height=844), is_mobile=True, has_touch=True)

        def local(route):
            url = route.request.url
            if not url.startswith('https://reader.test/'):
                return route.abort()
            route.fulfill(response=route.fetch(url=url.replace('https://reader.test', origin)))

        try:
            context.route('**/*', local)
            page = context.new_page()
            page.goto('https://reader.test/')
            wait_until(page, 'window.OrreryMobileTerminal?.inputAvailable()')
            page.evaluate("OrreryMobileTerminal.open('SampleAgent')")
            page.locator('[data-id=' + events[-1]['id'] + ']').wait_for()
            yield page
        finally:
            context.close()


def seen(page, selector):
    return page.evaluate("""selector=>{const row=document.querySelector(selector),ask=row.querySelector('.conversation-sticker-question'),
      words=ask.querySelector('span'),text=row.querySelector('.conversation-text'),box=text?.getBoundingClientRect();
      return {question:words.textContent,cut:words.scrollWidth>words.clientWidth,open:ask.getAttribute('aria-expanded'),
        name:ask.getAttribute('aria-label'),title:ask.title,answer:text?text.textContent:null,strong:!!text&&getComputedStyle(text).fontWeight==='600',
        inside:!text||text.scrollWidth<=text.clientWidth&&box.left>=0&&box.right<=innerWidth&&box.height>0,
        literal:row.textContent.includes('[Sticker]')}}""", selector)


@pytest.mark.parametrize('provider', ['Claude', 'Codex', 'Antigravity', 'dsh', 'Hermes'])
def test_the_answer_is_always_in_view(provider):
    lines = '1. 先にログを確認してください。\n2. 問題がなければ build を分けてください。'
    with reader([said('short', '[Sticker] Start the build?\n\nYes'), said('long', '[Sticker] ' + LONG.strip() + '\r\n\r\nStay'),
                 said('lines', '[Sticker] 次の作業は?\n\n' + lines)], provider=provider) as page:
        short, long, many = (seen(page, f'[data-id={key}]') for key in ('short', 'long', 'lines'))
        assert short == dict(question='Start the build?', cut=False, open='false', name='Sticker question: Start the build?',
                             title='Sticker question', answer='Yes', strong=True, inside=True, literal=False)
        assert (long['question'], long['cut'], long['answer'], long['inside']) == (LONG.strip(), True, 'Stay', True)
        assert (many['answer'], many['strong'], many['inside']) == (lines, False, True)
        # A tap opens the whole question, and another closes it. The answer stays.
        for opened in (True, False):
            page.locator('[data-id=long] .conversation-sticker-question').tap()
            now = seen(page, '[data-id=long]')
            assert (now['cut'], now['open'], now['answer']) == (not opened, str(opened).lower(), 'Stay')


def test_the_first_line_of_the_answer_takes_its_own_touches():
    with reader([said('link', '[Sticker] Where is it?\n\nhttps://example.test/guide'), said('word', '[Sticker] Go on?\n\nYes')]) as page:
        # What a finger meets from the top of the words to their bottom.
        met = page.evaluate("""()=>['link','word'].map(key=>{const text=document.querySelector('[data-id='+key+'] .conversation-text'),
          range=document.createRange();range.selectNodeContents(text);const box=range.getBoundingClientRect();
          return [.05,.5,.95].map(part=>{const at=document.elementFromPoint(box.left+8,box.top+box.height*part);
            return text.contains(at)?at.closest('a')?'link':'text':at.className})})""")
        assert met == [['link'] * 3, ['text'] * 3]
        # The question is 44px high for a finger, and takes nothing from the answer above it.
        high = page.evaluate("""()=>['link','word'].map(key=>{const ask=document.querySelector('[data-id='+key+'] button'),box=ask.getBoundingClientRect();
          let count=0;for(let y=box.top-40;y<box.bottom+40;y++)if(ask.contains(document.elementFromPoint(box.left+60,y+.5)))count++;return count})""")
        assert all(44 <= value <= 45 for value in high), high  # Counted in whole pixels.
        # The question still opens, from its own line.
        page.locator('[data-id=link] .conversation-sticker-question span').tap()
        assert seen(page, '[data-id=link]')['open'] == 'true'


def test_files_stay_with_their_answer():
    path = './.orrery-input-files/' + 'b' * 32 + '.png'
    with reader([said('both', '[Sticker] Is it fine?\n\nLooks good\n' + path, input_display_text='[Sticker] Is it fine?\n\nLooks good',
                      files=[FILE], shown=True),
                 said('only', '[Sticker] A picture?\n\n' + path, input_display_text='[Sticker] A picture?', files=[FILE], shown=True)]) as page:
        assert seen(page, '[data-id=both]')['answer'] == 'Looks good'
        only = seen(page, '[data-id=only]')
        assert (only['question'], only['answer']) == ('A picture?', None)
        for key in ('both', 'only'):
            left = page.evaluate("""key=>{const row=document.querySelector('[data-id='+key+']'),shown=row.nextElementSibling;
              return [shown.dataset.shownFor,Math.round(shown.firstElementChild.getBoundingClientRect().left-
                row.querySelector('.conversation-sticker-question span').getBoundingClientRect().left)]}""", key)
            assert left == [key, 0]


def test_a_message_just_sent_has_the_same_form():
    with reader([said('old', 'Hello')]) as page:
        page.evaluate("""()=>{const c=OrreryMobileConversation;
          c.addPending('[Sticker] Go on?\\n\\nYes',null,null,Date.now());
          c.addPending('[Sticker] A picture?\\n\\n./x.png',null,{text:'[Sticker] A picture?\\n\\n',
            attachments:[{kind:'image',label:'x.png',file:new File([''],'x.png',{type:'image/png'})}]},Date.now())}""")
        first, second = '.conversation-pending', '.conversation-pending+.conversation-pending'
        assert (seen(page, first)['question'], seen(page, first)['answer']) == ('Go on?', 'Yes')
        assert (seen(page, second)['question'], seen(page, second)['answer']) == ('A picture?', None)
        assert page.locator(second + ' .conversation-thumbnail').is_visible()
        assert page.locator(first + ' .conversation-time').first.is_visible()


def test_other_text_stays_as_it_was_written():
    texts = ['[Sticker]', '[Sticker] just a note', '[Sticker] Line 1\nLine 2\n\nAnswer', '[Sticker] \n\nAnswer',
             '[Sticker] Question?\n\n   ', 'See [Sticker] Question?\n\nAnswer']
    events = [said(f'm{index}', text) for index, text in enumerate(texts)]
    events += [said('cut', '[Sticker] Question?\n\nAnswer', truncated=True), dict(said('agent', '[Sticker] Question?\n\nAnswer'), role='assistant')]
    with reader(events) as page:
        assert page.locator('.conversation-sticker-reply').count() == 0
        for event in events:
            assert '[Sticker]' in page.locator(f"[data-id={event['id']}] .conversation-text").text_content()


def test_demo_only_hides_the_words():
    if not os.environ.get('ORRERY_DEMO_BRIDGE_ROOT'):
        pytest.skip('ORRERY_DEMO_BRIDGE_ROOT is required for the real mask')
    demo = dict(version=1, supported=True, on=True, words=['Secretname'], identity=dict(users=['fixture'], hosts=['fixture-host']))
    with reader([said('one', '[Sticker] Show Secretname ' + LONG.strip() + '\n\nYes, Secretname')], demo=demo) as page:
        page.wait_for_timeout(300)
        row = page.locator('[data-id=one]')
        assert 'Secretname' not in row.evaluate('row=>row.outerHTML')
        assert 'Yes, ' in row.locator('.conversation-text').text_content()
        row.locator('.conversation-sticker-question').tap()
        assert seen(page, '[data-id=one]')['open'] == 'true'
        assert 'Secretname' not in row.evaluate('row=>row.outerHTML')
