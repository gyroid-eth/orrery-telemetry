"""WebKit Reader geometry with injected iOS Home Screen viewport measurements."""
import os

import pytest

from mobile_reader_browser import serve_reader, wait_until


PHONE = dict(width=402, height=874)
OPEN = dict(height=518, pageTop=42, offsetTop=42, innerHeight=874)
CLOSED = dict(height=874, pageTop=0, offsetTop=0, innerHeight=874)
VIEWPORT = """(standalone) => {
    if (standalone) Object.defineProperty(navigator, 'standalone', {value: true});
    const sizes = {height: 874, pageTop: 0, offsetTop: 0, innerHeight: 874};
    const viewport = window.visualViewport;
    for (const key of ['height', 'pageTop', 'offsetTop']) {
        Object.defineProperty(viewport, key, {configurable: true, get: () => sizes[key]});
    }
    Object.defineProperty(window, 'innerHeight', {get: () => sizes.innerHeight});
    window.setReaderViewport = (values, event) => {
        Object.assign(sizes, values);
        if (event) viewport.dispatchEvent(new Event(event));
    };
}"""


@pytest.fixture
def webkit():
    if not os.environ.get('ORRERY_TEST_WEBKIT'):
        pytest.skip('ORRERY_TEST_WEBKIT enables the optional Playwright WebKit checks')
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.webkit.launch()
        yield browser
        browser.close()


def open_reader(webkit, origin, *, size=PHONE, standalone=True, safe_area=34):
    context = webkit.new_context(viewport=size, is_mobile=size['width'] < 600, has_touch=size['width'] < 600)
    page = context.new_page()
    if standalone:
        page.add_init_script(f"({VIEWPORT})(true)")
    if safe_area:
        def with_safe_area(route):
            response = route.fetch()
            css = response.text().replace('env(safe-area-inset-bottom)', f'{safe_area}px')
            route.fulfill(response=response, body=css)

        page.route('**/mobile.css', with_safe_area)
    page.goto(origin)
    # Match the entry button: open() ignores calls before either check succeeds.
    wait_until(page, "window.OrreryMobileTerminal?.available()")
    page.evaluate("OrreryMobileTerminal.open('SampleAgent')")
    page.locator('[data-id=question]').wait_for()
    page.locator('#terminal-text:enabled').wait_for()
    return page


def sample_viewport(page, sizes, event='resize'):
    page.evaluate("([sizes, event]) => setReaderViewport(sizes, event)", [sizes, event])
    page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")


@pytest.mark.parametrize(('sizes', 'event'), [
    (OPEN, 'resize'),
    ({**OPEN, 'innerHeight': 560}, 'resize'),
    ({**OPEN, 'offsetTop': 110}, 'scroll'),
    ({**OPEN, 'pageTop': 110}, 'scroll'),
], ids=['home-inset', 'inner-height-shrinks', 'offset-top-lags', 'page-top-lags'])
def test_ios_reader_dock_reaches_keyboard_edge(webkit, sizes, event):
    with serve_reader() as (origin, _):
        page = open_reader(webkit, origin)
        try:
            page.locator('#terminal-text').focus()
            sample_viewport(page, sizes, event)
            dock = page.locator('.reader-input-bar').bounding_box()
            viewport_bottom = OPEN['pageTop'] + OPEN['height']
            assert dock['y'] + dock['height'] == pytest.approx(viewport_bottom, abs=1)
            assert page.locator('.conversation-list').evaluate(
                'node => node.getBoundingClientRect().bottom'
            ) <= viewport_bottom + 1
        finally:
            page.context.close()


@pytest.mark.parametrize('lagging', ['pageTop', 'offsetTop'])
def test_ios_reader_realigns_when_viewport_settles_without_an_event(webkit, lagging):
    with serve_reader() as (origin, _):
        page = open_reader(webkit, origin)
        try:
            page.locator('#terminal-text').focus()
            sample_viewport(page, OPEN)
            newer_top = 110
            reported = {**OPEN, 'pageTop': newer_top, 'offsetTop': newer_top, lagging: OPEN[lagging]}
            sample_viewport(page, reported, 'scroll')
            viewport_bottom = newer_top + reported['height']
            dock = page.locator('.reader-input-bar')
            room = dock.bounding_box()
            assert room['y'] + room['height'] == pytest.approx(OPEN['pageTop'] + OPEN['height'], abs=1)

            sample_viewport(page, {lagging: newer_top}, None)
            room = dock.bounding_box()
            assert room['y'] + room['height'] == pytest.approx(viewport_bottom, abs=1)
        finally:
            page.context.close()


def test_ios_reader_stops_resampling_until_the_next_viewport_event(webkit):
    with serve_reader() as (origin, _):
        page = open_reader(webkit, origin)
        try:
            page.locator('#terminal-text').focus()
            sample_viewport(page, OPEN)
            readings = page.evaluate("""async baseline => {
                const viewport = visualViewport;
                const {get} = Object.getOwnPropertyDescriptor(viewport, 'pageTop');
                let reads = 0;
                Object.defineProperty(viewport, 'pageTop', {get: () => { reads++; return get(); }});
                async function advance(count) {
                    for (let i = 0; i < count; i++) await new Promise(requestAnimationFrame);
                }
                setReaderViewport({...baseline, pageTop: 110}, 'scroll');
                await advance(35);
                const limit = reads;
                await advance(5);
                const stopped = reads;
                setReaderViewport({}, 'resize');
                await advance(3);
                return {limit, stopped, restarted: reads};
            }""", OPEN)
            assert readings['stopped'] == readings['limit'], readings
            assert readings['limit'] == 31  # The event's own read plus 30 frames.
            assert readings['restarted'] > readings['stopped'] + 1
        finally:
            page.context.close()


def test_ios_reader_latest_message_fits_above_dock_after_keyboard_closes(webkit):
    with serve_reader() as (origin, state):
        state['events'][0]['text'] += '\n\n' + ('Earlier message text. ' * 36 + '\n\n') * 5
        page = open_reader(webkit, origin)
        try:
            page.locator('#terminal-text').focus()
            sample_viewport(page, OPEN)
            # The native Done button may restore the viewport while the field stays focused.
            sample_viewport(page, CLOSED)
            page.locator('.conversation-list').evaluate('node => { node.scrollTop = node.scrollHeight; }')
            dock = page.locator('.reader-input-bar').bounding_box()
            last = page.locator('[data-id=question]').bounding_box()
            assert dock['y'] + dock['height'] == pytest.approx(PHONE['height'] - 12 - 34, abs=1)
            reserved = page.locator('.conversation-list').evaluate(
                'node => parseFloat(getComputedStyle(node).paddingBottom)'
            )
            assert reserved >= PHONE['height'] - dock['y']
            assert last['y'] + last['height'] <= dock['y'], (last, dock)
        finally:
            page.context.close()


@pytest.mark.parametrize('size', [dict(width=393, height=851), dict(width=1100, height=840)],
                         ids=['ordinary-phone', 'desktop'])
def test_other_readers_keep_their_dock_inset(webkit, size):
    with serve_reader() as (origin, _):
        page = open_reader(webkit, origin, size=size, standalone=False, safe_area=0)
        try:
            dock = page.locator('.reader-input-bar').bounding_box()
            assert dock['y'] + dock['height'] == pytest.approx(size['height'] - 12, abs=1)
        finally:
            page.context.close()
