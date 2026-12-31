"""Real phone page: Back closes only the sheet in front, never what is behind it."""
from contextlib import contextmanager
from itertools import product
import json

import pytest

from mobile_reader_browser import phone  # noqa: F401
from test_sticker_move_browser import open_page

OPEN = """()=>[...document.querySelectorAll('dialog[open]')].map(d=>d.id||d.className)"""
ZOOM = """async()=>{const i=new Image();i.src='data:image/svg+xml,'+encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="40" height="40"/>');
  await i.decode();document.querySelector('.sticker-deck').append(i);
  OrreryMobileConversation.zoomImage(i,new AbortController().signal,document.body);i.click()}"""


class Back:
    def __init__(self, view):
        self.view = view
        view.until = self.until
        # Chromium skips entries added without a touch, so Back itself must add none.
        view.js("""()=>{window.pushes=0;const push=history.pushState;history.pushState=function(...a){window.pushes++;return push.apply(this,a)};
          window.posts=[];const real=window.fetch;
          window.fetch=(url,...rest)=>{if(rest[0]?.method==='POST')window.posts.push(String(url));return real(url,...rest)}}""")

    def until(self, expression):
        # Ask from here: the page's own policy blocks a check it would have to repeat itself.
        for _ in range(120):
            if self.view.js(expression):
                return
            self.view.page.wait_for_timeout(50)
        raise AssertionError(expression)

    def shows(self, *names):
        self.until('location.host==="reader.test"&&JSON.stringify((' + OPEN + ')())===' + json.dumps(json.dumps(list(names), separators=(',', ':'))))

    def press(self):
        self.view.page.evaluate('()=>{setTimeout(()=>history.back(),0)}')

    def deck(self):
        self.view.js("document.querySelector('.sticker-pill [title=\"Open stickers\"]').click()")
        self.view.page.locator('.sticker-field').wait_for()

    def depth(self):
        """How many Backs stay inside the page: the first entry is about:blank, the second the roster."""
        return self.view.client.send('Page.getNavigationHistory')['currentIndex'] - 1

    def enters(self, count):
        for _ in range(120):
            if self.depth() == count:
                return
            self.view.page.wait_for_timeout(20)
        raise AssertionError((self.depth(), count))

    def rests(self, names, shown, why=None):
        """The named layers show with one entry each, and still do once a stray history step had time to land."""
        for _ in range(120):
            if self.depth() == len(names) and shown() == names:
                break
            self.view.page.wait_for_timeout(20)
        self.view.page.wait_for_timeout(100)
        assert (self.view.page.url, self.depth(), shown()) == ('https://reader.test/', len(names), names), why

    def left(self):
        """Nothing is left over: the next Back leaves the page."""
        self.rests([], lambda: [])

    def open(self, name):
        if name == 'attach':  # Usable only after the server has said attachments are allowed.
            self.until("(add=>!!add&&!add.hidden&&!add.disabled)(document.querySelector('#terminal-image-add'))")
        self.view.js(LAYERS[name][0])
        self.until(LAYERS[name][1])

    def to_roster(self):
        if not self.view.js("document.querySelector('#terminal-sheet').open"):
            return
        self.view.page.locator('.terminal-close').click()
        self.view.until("history.state===null&&!document.querySelector('#terminal-sheet').open")


KEPT = []


def drop():
    while KEPT:
        KEPT.pop()[0].__exit__(None, None, None)


@pytest.fixture(scope='module', autouse=True)
def close_the_kept_page():
    yield
    drop()


@contextmanager
def page(alone=False):
    """The Reader over the roster. Loading takes seconds, so tests share one page until one of them
    fails; `alone` is for a test that leaves the page different."""
    if alone:
        drop()
    if not KEPT:
        opened = open_page()
        KEPT.append((opened, Back(opened.__enter__())))
    back = KEPT[0][1]
    try:
        if not back.view.js("document.querySelector('#terminal-sheet').open"):
            back.open('reader')
            back.view.page.locator('[data-id=question]').wait_for()
        yield back
    except BaseException:
        alone = True
        raise
    finally:
        if alone:
            drop()


def test_back_closes_the_sticker_then_the_conversation():
    with page(alone=True) as back:
        back.view.start_voice()
        back.deck()
        back.press()
        back.shows('terminal-sheet')
        assert back.view.js("document.querySelector('.voice-status').textContent").strip() == 'Ready'
        # Still unanswered: nothing was sent, and it opens again.
        assert not [url for url in back.view.js('window.posts') if 'stickers' in url]
        back.deck()
        back.press()
        back.shows('terminal-sheet')
        back.press()
        back.shows()
        back.left()
        back.press()
        back.view.page.wait_for_url('about:blank')


def test_back_closes_the_voice_settings_and_the_call_goes_on():
    with page(alone=True) as back:
        title = back.view.page.get_by_title
        # The agent works, so Stop has the phone's place. Go there from Dictation.
        back.view.start_voice()
        title('Call', exact=True).click()
        back.view.page.wait_for_timeout(600)
        opened = "!!document.querySelector('.voice-dock .voice-languages')"
        for close in (back.press, title('Voice details').click):
            title('Voice details').click()
            back.until(opened)
            back.enters(2)
            close()
            back.until('!' + opened)
            back.enters(1)
            back.shows('terminal-sheet')
            assert title('End call').is_visible()
        # The settings close with the call, and leave no entry behind.
        title('Voice details').click()
        back.enters(2)
        title('End call').click()
        back.until("!document.querySelector('.voice-row')")
        back.enters(1)
        back.press()
        back.shows()
        back.left()


def test_back_closes_an_enlarged_image_before_its_sticker():
    with page() as back:
        back.deck()
        back.view.js(ZOOM)
        back.shows('terminal-sheet', 'sticker-deck', 'conversation-image-zoom')
        for rest in (('terminal-sheet', 'sticker-deck'), ('terminal-sheet',), ()):
            back.press()
            back.shows(*rest)


def test_back_closes_notifications_and_keeps_the_conversation():
    with page() as back:
        back.view.js("document.body.append(OrreryMobilePush.button('SampleAgent'));document.body.lastChild.click()")
        back.shows('terminal-sheet', 'push-sheet')
        back.press()
        back.shows('terminal-sheet')


@pytest.mark.parametrize('sheets', [['#period-sheet'], ['#usage-sheet'], ['#message-sheet'], ['#pair-sheet'],
                                    ['#spawn-sheet', '#spawn-settings']])
def test_back_over_the_roster_closes_one_sheet_at_a_time(sheets):
    with page() as back:
        back.to_roster()
        for sheet in sheets:
            back.view.js('q=>document.querySelector(q).showModal()', sheet)
        back.shows(*[sheet[1:] for sheet in sheets])
        for count in reversed(range(len(sheets))):
            back.press()
            back.shows(*[sheet[1:] for sheet in sheets[:count]])
        back.left()


def test_closing_with_the_button_leaves_no_extra_back():
    with page() as back:
        back.to_roster()
        back.deck()
        assert back.view.js('history.state?.orreryLayer')
        back.view.page.get_by_role('button', name='Back to Reader').click()
        back.view.until('history.state===null')
        back.shows()
        back.left()


def test_message_stays_on_refusal_but_closes_on_reader_switch():
    with page(alone=True) as back:
        back.open('message')
        back.view.js("""async()=>{
          Object.defineProperty(document,'hidden',{value:true,configurable:true});
          try { await OrreryMobileTerminal.open('OtherAgent'); } finally { delete document.hidden; }
        }""")
        back.shows('message-sheet', 'terminal-sheet')
        assert back.view.js("OrreryMobileTerminal.current()") == 'SampleAgent'
        back.view.js("OrreryMobileTerminal.open('OtherAgent')")
        back.shows('terminal-sheet')
        assert back.view.js("OrreryMobileTerminal.current()") == 'OtherAgent'
        back.enters(1)
        back.press()
        back.shows()
        back.left()


def test_a_reader_opened_from_a_roster_sticker_goes_back_to_the_roster():
    with page() as back:
        back.to_roster()
        back.deck()
        back.view.page.get_by_role('button', name='Open sender Reader').click()
        back.shows('terminal-sheet')
        back.press()
        back.shows()
        back.left()


@pytest.mark.parametrize('source', ['message', 'pair message', 'search', 'usage', 'period', 'agents', 'settings'])
def test_reader_replaces_roster_layers(source):
    with page() as back:
        back.to_roster()
        for depth, layer in enumerate(source.split(), 1):
            back.open(layer)
            back.enters(depth)
        back.open('reader')
        back.shows('terminal-sheet')
        assert not any(back.view.js(LAYERS[layer][1]) for layer in source.split())
        back.deck()
        back.press()
        back.shows('terminal-sheet')
        back.press()
        back.shows()
        back.left()


def dialog(name, close):
    return f"document.querySelector('{name}').showModal()", f"document.querySelector('{name}').open", close


# For each layer: how to open it, whether it shows, and its own close button.
LAYERS = {
    'reader': ("OrreryMobileTerminal.open('SampleAgent')", "document.querySelector('#terminal-sheet').open", '.terminal-close'),
    'deck': ("document.querySelector('.sticker-pill [title=\"Open stickers\"]').click()",
             "!!document.querySelector('.sticker-deck[open] .sticker-field')", '.sticker-deck [title="Back to Reader"]'),
    'zoom': (ZOOM, "!!document.querySelector('.conversation-image-zoom[open]')",
             '.conversation-image-zoom .conversation-preview-close'),
    'push': ("document.body.append(OrreryMobilePush.button('SampleAgent'));document.body.lastChild.click()",
             "!!document.querySelector('.push-sheet[open]')", '.push-head button'),
    'attach': ("document.querySelector('#terminal-image-add').click()",
               "!!document.querySelector('.reader-attachment-sources:not([hidden])')", '#terminal-image-add'),
    'period': dialog('#period-sheet', '#period-close'), 'usage': dialog('#usage-sheet', '#usage-close'),
    'pair': dialog('#pair-sheet', '#pair-close'), 'message': dialog('#message-sheet', '#message-close'),
    'spawn': dialog('#spawn-sheet', '#spawn-close'), 'model': dialog('#spawn-settings', '#spawn-settings-close'),
    'settings': ("document.querySelector('#settings-btn').click()", "!document.querySelector('#settings').hidden", '#settings-close'),
    'agents': ("document.querySelector('.graph-status details').open=true",
               "document.querySelector('.graph-status details').open", '.graph-status details summary'),
    'search': ("document.querySelector('#graph-search-toggle').click()",
               "!document.querySelector('#graph-search').hidden", '#graph-search-toggle'),
    'graph': ("Object.defineProperty(document,'fullscreenEnabled',{configurable:true,value:false});"
              "document.querySelector('#graph-fullscreen').click()",
              "document.documentElement.classList.contains('graph-fullscreen')", '#graph-fullscreen'),
}
STACKS = ['reader deck', 'reader deck zoom', 'reader push', 'reader attach', 'deck', 'deck zoom', 'period', 'usage', 'pair',
          'message', 'spawn', 'spawn model', 'settings',
          'agents', 'search', 'search graph', 'graph deck', 'graph reader', 'graph reader deck']


@pytest.mark.parametrize('stack', STACKS)
def test_each_stack_closes_from_the_front_with_back_or_its_button(stack):
    names = stack.split()
    with page() as back:
        back.to_roster()
        view = back.view
        shown = lambda: [name for name in names if view.js(LAYERS[name][1])]  # noqa: E731
        for ways in product(['back', 'button'], repeat=len(names)):
            for count, name in enumerate(names, 1):
                back.open(name)
                back.enters(count)
            for count, way in zip(reversed(range(len(names))), ways):
                pushes = view.js('window.pushes')
                if way == 'back':
                    back.press()
                else:
                    view.js('q=>document.querySelector(q).click()', LAYERS[names[count]][2])
                back.rests(names[:count], shown, (ways, names[count]))
                assert way == 'button' or view.js('window.pushes') == pushes, (ways, names[count])


@pytest.mark.parametrize('stack', ['deck', 'message', 'reader deck', 'reader push', 'reader', 'message reader'])
def test_a_sheet_the_browser_closes_itself_leaves_no_extra_back(stack):
    """Chrome may close a dialog without a history step; Escape takes the same built-in route."""
    names = stack.split()
    with page() as back:
        back.to_roster()
        if stack == 'message reader':
            back.open('message')
            back.enters(1)
            names = ['reader']
        for count, name in enumerate(names, 1):
            back.open(name)
            back.enters(count)
        for count in reversed(range(len(names))):
            back.view.page.keyboard.press('Escape')
            back.rests(names[:count], lambda: [name for name in names if back.view.js(LAYERS[name][1])])
        assert back.view.js('history.state') is None


def test_the_system_ending_full_screen_leaves_no_extra_back():
    with page(alone=True) as back:
        back.to_roster()
        back.view.js("document.querySelector('#graph-fullscreen').click()")
        back.view.until("document.documentElement.dataset.graphDisplay==='native'")
        back.deck()
        back.view.js('document.exitFullscreen()')
        back.shows()
        back.view.until('!' + LAYERS['graph'][1] + '&&history.state===null')
        back.left()


@pytest.mark.parametrize('wait', ['await 0', 'await new Promise(done=>setTimeout(done,0))', 'await new Promise(done=>setTimeout(done,80))'])
def test_a_reader_opened_just_after_a_sheet_closes_has_its_own_back(wait):
    with page() as back:
        back.to_roster()
        back.deck()
        back.view.js("async()=>{document.querySelector('.sticker-deck').close();" + wait + ";OrreryMobileTerminal.open('SampleAgent')}")
        back.view.page.wait_for_timeout(200)
        back.shows('terminal-sheet')
        back.press()
        back.shows()
        back.left()


@pytest.mark.parametrize('reader', [True, False])
def test_a_tapped_sticker_notification_closes_nothing(reader):
    with page(alone=True) as back:
        if not reader:
            back.to_roster()
        below = ['terminal-sheet'] if reader else []
        back.view.js("()=>{location.hash='stickers'}")
        back.view.page.wait_for_timeout(300)
        back.shows(*below, 'sticker-deck')
        back.press()
        back.shows(*below)
        if reader:
            back.press()
            back.shows()
        back.left()


def test_a_tapped_agent_notification_replaces_message():
    with page(alone=True) as back:
        back.to_roster()
        back.view.js("document.querySelector('#message-sheet').showModal()")
        back.view.until('history.state?.orreryLayer')
        back.view.js("()=>{location.hash='notify=SampleAgent'}")
        back.shows('terminal-sheet')
        back.view.page.wait_for_timeout(200)
        back.press()
        back.shows()
        back.left()


def test_a_reader_over_an_old_entry_still_closes():
    with page(alone=True) as back:
        back.view.js('()=>{OrreryMobileTerminal.close(true)}')
        back.shows()
        back.view.js("()=>{location.hash='notify=SampleAgent'}")
        back.shows('terminal-sheet')
        back.view.page.wait_for_timeout(200)
        back.press()
        back.shows()


def test_a_reload_leaves_no_extra_back():
    with page(alone=True) as back:
        back.to_roster()
        back.deck()
        back.view.until('history.state?.orreryLayer')
        back.view.page.reload()
        back.view.until('window.OrreryMobileTerminal?.inputAvailable()&&history.state===null')
        back.left()


def open_side_by_side(phone):  # noqa: F811
    _, js, wait, state = phone
    peer = dict(state['snapshot']['agents'][0], name='Peer')
    state['snapshot']['agents'].append(peer)
    state['snapshot']['graph']['nodes'].append(peer)
    state['snapshot']['graph']['edges'] = [dict(source='SampleAgent', target='Peer', kind='to', count=4)]
    state.update(workspace=True, images=True, targets=[
        dict(name=name, choice=choice, pane_label='Window 0 · pane 0', revision='fixture-revision')
        for name, choice in [('SampleAgent', 'fixture-choice'), ('Peer', 'peer-choice')]])
    js("document.dispatchEvent(new Event('visibilitychange'))")
    wait("!!document.querySelector('#gsvg [data-name=Peer]')")
    js("document.querySelector('#terminal-sheet [aria-label=\"Add SampleAgent to the workspace\"]').click()")
    wait("document.querySelector('.workspace-picker').open")
    js("document.querySelector('.workspace-roster [data-agent=Peer]').click()")
    js("document.querySelector('.workspace-picker .workspace-commit').click()")
    js("window.paneDoc=name=>document.querySelector('.workspace-card[data-name='+name+'] iframe')?.contentDocument")
    wait("""['SampleAgent','Peer'].every(name=>paneDoc(name)?.querySelector('[data-id=question]')
        &&paneDoc(name).querySelector('#terminal-image-add')&&!paneDoc(name).querySelector('#terminal-image-add').disabled)""", timeout=12)


@pytest.mark.parametrize('phone', [(820, 1180)], indirect=True)
def test_readers_side_by_side_work_and_add_no_history(phone):  # noqa: F811
    _, js, wait, _ = phone
    open_side_by_side(phone)
    before = js('history.length')
    js("paneDoc('Peer').querySelector('#terminal-image-add').click()")
    wait("!paneDoc('Peer').querySelector('.reader-attachment-sources').hidden")
    assert js('history.length') == before
    assert js("document.querySelectorAll('.workspace-card iframe').length") == 2


def test_a_hidden_demo_check_does_not_hold_back():
    with page(alone=True) as back:
        back.view.js("""()=>{const box=document.createElement('dialog');box.className='mobile-demo-status';
          box.addEventListener('cancel',event=>event.preventDefault());document.body.append(box);box.showModal()}""")
        back.press()
        back.shows('mobile-demo-status')
        back.left()
