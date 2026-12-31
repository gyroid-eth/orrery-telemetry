"""The mobile floating sticker redesign keeps its glass pill and rounded-square badge inside every viewport."""
from contextlib import contextmanager
import os
import re

import pytest

from mobile_reader_browser import serve_reader, wait_until

PHONE = (390, 844)
NARROW = (360, 740)
TABLET = (1180, 820)
LONG_JA = ('次のリリースでモバイルの付箋デザイン案Aを採用する場合、ライトテーマとダークテーマの両方で'
           '質問文が省略されずに表示されるかを、狭い画面とタブレットのそれぞれで確認してください。')


class Page:
    def __init__(self, page, client):
        self.page, self.client, self.js = page, client, page.evaluate

    def box(self, selector='.sticker-pill'):
        return self.js("""q=>{const b=document.querySelector(q).getBoundingClientRect();
          return {left:b.left,top:b.top,right:b.right,bottom:b.bottom,width:b.width,height:b.height}}""", selector)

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

    def observe(self, revision, question, count=1):
        self.js("""({revision,question,count})=>{window.__stickerRevision=revision;
          window.__stickerQuestion=question;window.__stickerCount=count;
          OrreryStickers.observe({revision,count,origin_instance:'f'.repeat(32)});}""",
                dict(revision=revision, question=question, count=count))

    def expand(self, question=LONG_JA, revision=2, count=1):
        self.observe(revision, question, count)
        self.page.locator('.sticker-pill .sticker-summary').wait_for()
        wait_until(self.page, "document.querySelector('.sticker-pill .sticker-summary').textContent.length>0")
        self.settle()


@contextmanager
def open_page(size=PHONE, theme='dark'):
    cdp = os.environ.get('ORRERY_CDP_URL')
    if not cdp:
        pytest.skip('ORRERY_CDP_URL is required for the real phone page')
    playwright = pytest.importorskip('playwright.sync_api')
    with serve_reader(dict(steer=True, images=True)) as (origin, _), playwright.sync_playwright() as pw:
        context = pw.chromium.connect_over_cdp(cdp).new_context(
            viewport=dict(width=size[0], height=size[1]), is_mobile=True, has_touch=True,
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
            page.goto('https://reader.test/')
            wait_until(page, 'window.OrreryMobileTerminal?.inputAvailable()')
            page.evaluate("""()=>{const real=window.fetch.bind(window),
                answer=v=>new Response(JSON.stringify(v),{headers:{'Content-Type':'application/json'}});
              window.__stickerQuestion='Start the build?';window.__stickerRevision=1;window.__stickerCount=1;
              window.__stickerFetches=0;
              window.fetch=async(url,...rest)=>{
                if(!String(url).startsWith('/view/stickers'))return real(url,...rest);
                window.__stickerFetches++;
                return answer({origin_instance:'f'.repeat(32),revision:window.__stickerRevision,
                  count:window.__stickerCount,before:null,writable:true,items:[{key:'a'.repeat(32),
                    revision:window.__stickerRevision,created:1797900000,name:'SampleAgent',
                    question:window.__stickerQuestion,detail:'',origin_instance:'f'.repeat(32)}]});
              };
              OrreryMobileTerminal.open('SampleAgent');}""")
            page.locator('[data-id=question]').wait_for()
            page.locator('.reader-composer').wait_for()
            page.evaluate("OrreryStickers.observe({revision:1,count:1,origin_instance:'f'.repeat(32)})")
            wait_until(page, "!!document.querySelector('.sticker-pill')&&document.querySelector('.sticker-pill').offsetWidth>0")
            if theme == 'light':
                page.evaluate("""()=>{document.documentElement.dataset.colorTheme='light';
                  Object.entries(AgentStackColorThemeCore.deriveWarmPaperLightTheme().cssVariables)
                    .forEach(([k,v])=>document.documentElement.style.setProperty(k,v));}""")
            view = Page(page, context.new_cdp_session(page))
            view.settle()
            yield view
        finally:
            context.close()


def inside(box, size):
    return box['left'] >= 0 and box['right'] <= size[0] and box['top'] >= 0 and box['bottom'] <= size[1]


def pill_details(view):
    return view.js("""()=>{const pill=document.querySelector('.sticker-pill'),
        summary=pill.querySelector('.sticker-summary'),collapse=pill.querySelector('[title="Collapse"]'),
        icon=pill.querySelector('[title="Open stickers"] svg'),count=pill.querySelector('.sticker-count'),
        css=getComputedStyle(pill),after=getComputedStyle(pill,'::after'),before=getComputedStyle(pill,'::before'),
        rect=e=>{if(!e)return null;const b=e.getBoundingClientRect();return {left:b.left,top:b.top,right:b.right,
          bottom:b.bottom,width:b.width,height:b.height}};
      return {pill:rect(pill),summary:rect(summary),collapse:rect(collapse),icon:rect(icon),count:rect(count),
        paddingLeft:parseFloat(css.paddingLeft),paddingRight:parseFloat(css.paddingRight),
        borderRadius:parseFloat(css.borderTopLeftRadius),width:pill.offsetWidth,height:pill.offsetHeight,
        maxWidth:css.maxWidth,overflow:css.overflow,backdrop:css.backdropFilter||css.webkitBackdropFilter,
        background:css.backgroundColor,border:css.borderTopWidth,
        summaryStyle:summary?{overflow:getComputedStyle(summary).overflow,textOverflow:getComputedStyle(summary).textOverflow,
          whiteSpace:getComputedStyle(summary).whiteSpace}:null,
        iconHidden:icon?icon.getAttribute('aria-hidden'):null,countText:count?count.textContent:null,
        countBackground:count?getComputedStyle(count).backgroundColor:null,
        countPosition:count?getComputedStyle(count).position:null,
        text:pill.textContent,afterContent:after.content,beforeContent:before.content,
        scrollWidth:pill.scrollWidth,clientWidth:pill.clientWidth,
        viewport:innerWidth,documentScroll:document.documentElement.scrollWidth}}""")


@pytest.mark.parametrize('size', [PHONE, NARROW], ids=['390', '360'])
@pytest.mark.parametrize('theme', ['dark', 'light'])
def test_long_japanese_question_fits_the_expanded_glass_pill(size, theme):
    with open_page(size, theme) as view:
        view.drag(-70, 120)
        assert view.js("!document.querySelector('.sticker-pill').classList.contains('auto-slot')")
        view.expand(LONG_JA)
        shown = pill_details(view)
        pill, summary, collapse = shown['pill'], shown['summary'], shown['collapse']
        assert shown['text'].count('└') == 0 and '└' not in shown['afterContent'] and '└' not in shown['beforeContent']
        assert shown['width'] <= size[0] - 20 and pill['right'] <= size[0] and pill['left'] >= 0
        assert shown['scrollWidth'] <= shown['clientWidth'] + 1
        assert shown['documentScroll'] <= shown['viewport']
        assert summary['left'] >= pill['left'] + shown['paddingLeft'] - 1
        assert summary['right'] <= collapse['left'] + .5
        assert summary['top'] >= pill['top'] and summary['bottom'] <= pill['bottom']
        assert shown['summaryStyle'] == dict(overflow='hidden', textOverflow='ellipsis', whiteSpace='nowrap')
        assert shown['borderRadius'] >= 22
        assert shown['iconHidden'] == 'true'
        assert shown['countText'] == '1' and shown['countText'].isdigit()
        assert float(shown['maxWidth'].removesuffix('px')) == size[0] - 24
        assert 'blur' in shown['backdrop'] and shown['background'] != 'rgba(0, 0, 0, 0)'
        # The count sits left of the question, and the collapse control is at the right end.
        assert shown['count']['right'] <= summary['left'] + 1
        assert collapse['right'] <= pill['right'] + 1


@pytest.mark.parametrize('size', [PHONE, NARROW], ids=['390', '360'])
@pytest.mark.parametrize('theme', ['dark', 'light'])
def test_collapsed_badge_is_a_frosted_rounded_square(size, theme):
    with open_page(size, theme) as view:
        view.drag(-70, 120)
        view.expand()
        view.page.get_by_title('Collapse').click()
        view.settle()
        shown = pill_details(view)
        pill, count = shown['pill'], shown['count']
        assert 44 <= shown['width'] <= 48 and 44 <= shown['height'] <= 48
        assert 12.5 <= shown['borderRadius'] <= 14.5 and shown['borderRadius'] != shown['width'] / 2
        assert inside(pill, size)
        assert shown['iconHidden'] == 'true' and shown['icon']['width'] > 0
        assert shown['countText'] == '1' and shown['count']['right'] > pill['left'] + pill['width'] / 2
        assert shown['count']['top'] < pill['top'] + pill['height'] / 2
        assert shown['countBackground'] != 'rgba(0, 0, 0, 0)'
        assert 'blur' in shown['backdrop']
        assert shown['text'].replace('1', '') == ''
        assert '└' not in shown['text'] and '└' not in shown['afterContent'] and '└' not in shown['beforeContent']
        # A new question expands the badge back into the pill and grows inward, still inside the screen.
        left = view.box()
        view.expand(LONG_JA, revision=3)
        expanded = pill_details(view)
        assert expanded['summary'] and expanded['width'] > shown['width']
        assert inside(expanded['pill'], size)
        assert left['right'] <= expanded['pill']['right'] + 1


def test_drag_snap_expand_collapse_auto_slot_avoid_draft_and_ink_hiding():
    with open_page() as view:
        # A new sticker waits in the dock slot (auto-slot) until the first drag.
        assert view.js("""()=>{const p=document.querySelector('.sticker-pill');
          return {auto:p.classList.contains('auto-slot'),width:p.offsetWidth,hidden:p.hidden}}""") == dict(
            auto=True, width=52, hidden=False)
        before = view.box()
        view.drag(-110, 180)
        after = view.box()
        assert not view.js("document.querySelector('.sticker-pill').classList.contains('auto-slot')")
        assert abs(after['left'] - before['left'] + 110) <= 2 and abs(after['top'] - before['top'] - 180) <= 2
        # Edge snapping keeps the badge on screen after an exaggerated drag.
        view.drag(-900, -2000)
        assert inside(view.box(), PHONE)
        # Expanding and folding returns to the same collapsed place.
        folded = view.box()
        view.expand(LONG_JA)
        assert view.js("document.querySelector('.sticker-pill').classList.contains('expanded')")
        view.page.get_by_title('Collapse').click()
        view.settle()
        assert view.box() == folded
        assert not view.js("document.querySelector('.sticker-pill').classList.contains('expanded')")
        # avoidDraft still parks the badge in the draft's gutter and restores it afterwards.
        view.js("""()=>{const card=document.createElement('div');
          card.innerHTML='<button style="position:fixed;left:10px;top:10px">draft</button>';
          window.__draftCard=card;document.body.append(card);OrreryStickers.avoidDraft(card);}""")
        view.settle()
        assert view.js("document.querySelector('.sticker-pill').classList.contains('beside-pins')")
        assert view.box()['width'] == 54
        view.js("OrreryStickers.avoidDraft(null);window.__draftCard.remove()")
        view.settle()
        assert not view.js("document.querySelector('.sticker-pill').classList.contains('beside-pins')")
        # Drawing ink hides the badge, and finishing the drawing shows it again.
        view.js("""()=>{const layer=document.createElement('div');
          layer.className='conversation-ink-layer drawing';window.__inkLayer=layer;document.body.append(layer)}""")
        assert view.js("getComputedStyle(document.querySelector('.sticker-pill')).visibility") == 'hidden'
        view.js("window.__inkLayer.remove()")
        assert view.js("getComputedStyle(document.querySelector('.sticker-pill')).visibility") == 'visible'
        # The collapsed badge still opens the deck on a tap, and the deck closes back to the badge.
        view.page.locator('.sticker-pill [title="Open stickers"]').tap()
        assert view.js("document.querySelector('.sticker-deck').open")
        view.js("document.querySelector('.sticker-deck').close()")
        view.settle()
        assert not view.js("document.querySelector('.sticker-deck').open")


def test_tablet_dark_long_japanese_question_stays_inside():
    with open_page(TABLET, 'dark') as view:
        view.drag(-100, 140)
        view.expand(LONG_JA)
        shown = pill_details(view)
        pill, summary, collapse = shown['pill'], shown['summary'], shown['collapse']
        assert shown['width'] <= TABLET[0] - 20 and inside(pill, TABLET)
        assert summary['left'] >= pill['left'] + shown['paddingLeft'] - 1
        assert summary['right'] <= collapse['left'] + .5
        assert shown['scrollWidth'] <= shown['clientWidth'] + 1
        assert 'blur' in shown['backdrop']
        assert shown['borderRadius'] >= 22


@pytest.mark.parametrize('size', [PHONE, TABLET], ids=['phone', 'tablet'])
def test_light_theme_glass_survives_without_phone_or_tablet_layout(size):
    with open_page(size, 'light') as view:
        view.drag(-70, 120)
        view.expand(LONG_JA)
        view.js("document.documentElement.classList.add('graph-fullscreen')")
        wait_until(view.page, "!document.body.classList.contains('phone-layout')&&"
                              "!document.body.classList.contains('tablet-layout')")
        view.settle()
        glass = view.js("""()=>{const p=document.querySelector('.sticker-pill'),s=getComputedStyle(p);
          return {background:s.backgroundColor,color:s.color,shadow:s.boxShadow,
            hasLayout:document.body.classList.contains('phone-layout')||document.body.classList.contains('tablet-layout'),
            expanded:p.classList.contains('expanded'),visible:s.visibility,
            radius:parseFloat(s.borderTopLeftRadius)}}""")
        assert not glass['hasLayout'] and glass['expanded'] and glass['visible'] == 'visible'
        assert glass['radius'] >= 22
        rgb = [float(n) for n in re.findall(r'[\d.]+', glass['background'])]
        assert len(rgb) >= 3 and rgb[0] >= 240 and rgb[1] >= 230 and rgb[2] >= 210, glass
        assert glass['shadow'] != 'none'
