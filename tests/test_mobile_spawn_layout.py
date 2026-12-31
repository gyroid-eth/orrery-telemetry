"""Isolated mobile and iPad layout checks for the New agent launch sheet."""
from contextlib import contextmanager
import os

import pytest

from dashboard.mobile_spawn import MobileSpawn
from mobile_reader_browser import serve_reader, wait_until
from test_mobile_spawn import local_catalog


VIEWPORT = """(() => {
  const sizes = {
    width: window.innerWidth, height: window.innerHeight,
    offsetLeft: 0, offsetTop: 0, pageLeft: 0, pageTop: 0,
  };
  const viewport = window.visualViewport;
  for (const key of Object.keys(sizes)) {
    Object.defineProperty(viewport, key, {configurable: true, get: () => sizes[key]});
  }
  window.__setVisualViewport = (values, event = 'resize') => {
    Object.assign(sizes, values);
    viewport.dispatchEvent(new Event(event));
  };
})()"""

SNAPSHOT = {
    'configured': True, 'version': 1, 'agents': [], 'messages': [],
    'machines': [
        {'id': 'peer-alpha', 'name': 'Alpha', 'slug': 'alpha', 'isLocal': True, 'shareable': True,
         'glyph': '◆', 'glyph_id': 'diamond', 'color': '#f2b65a',
         'connection': {'state': 'connected', 'label': 'Connected'}},
        {'id': 'peer-beta', 'name': 'Beta', 'slug': 'beta', 'isLocal': False, 'shareable': True,
         'glyph': '▲', 'glyph_id': 'triangle', 'color': '#68b6d6',
         'connection': {'state': 'connected', 'label': 'Connected'}},
        {'id': 'peer-gamma', 'name': 'Gamma', 'slug': 'gamma', 'isLocal': False, 'shareable': True,
         'glyph': '⚙', 'glyph_id': 'emoji', 'emoji': '⚙', 'color': '#b48ef0',
         'connection': {'state': 'offline', 'label': 'Offline'}},
    ],
}

CASES = [
    pytest.param((390, 844), 'dark', False, id='phone-dark'),
    pytest.param((390, 844), 'light', False, id='phone-light'),
    pytest.param((390, 844), 'dark', True, id='phone-dark-keyboard'),
    pytest.param((390, 844), 'light', True, id='phone-light-keyboard'),
    pytest.param((1180, 820), 'dark', False, id='ipad-dark'),
]


@pytest.fixture(scope='module')
def browser():
    playwright = pytest.importorskip('playwright.sync_api')
    with playwright.sync_playwright() as runtime:
        options = {
            'headless': True,
            'args': ['--use-mock-keychain', '--password-store=basic'],
        }
        binary = os.environ.get('ORRERY_TEST_BROWSER_BIN')
        if binary:
            options['executable_path'] = binary
        instance = runtime.chromium.launch(**options)
        try:
            yield instance
        finally:
            instance.close()


@contextmanager
def spawn_page(browser, size, theme):
    width, height = size
    with serve_reader() as (origin, state):
        state['spawn_catalog'] = MobileSpawn(local_catalog, None, None).catalog('fixture', configurable=True)
        state['peer_snapshot'] = SNAPSHOT
        context = browser.new_context(
            viewport={'width': width, 'height': height},
            is_mobile=width < 740,
            has_touch=width < 740,
        )
        page = context.new_page()
        page.add_init_script(VIEWPORT)
        if theme == 'light':
            page.add_init_script(
                "try { localStorage.setItem('orrery.mobile.theme.v1', 'light'); } catch (_) {}")
        try:
            page.goto(origin)
            wait_until(page, "typeof OrreryMobileTerminal !== 'undefined' && "
                             "document.querySelector('#mobile-new-agent')")
            page.evaluate("OrreryMobileTerminal.close(); document.querySelector('#mobile-new-agent').click()")
            wait_until(page, "document.querySelector('#spawn-sheet')?.open && "
                             "!document.querySelector('#spawn-editor').hidden")
            wait_until(page, "document.querySelectorAll('#spawn-machines .spawn-machine').length === 3")
            wait_until(page, "document.documentElement.dataset.colorTheme === " + repr(theme))
            yield page, state
        finally:
            context.close()


def settle(page):
    page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")


def shrink_visual_viewport(page, height=520):
    page.evaluate("height => window.__setVisualViewport({height, offsetTop: 0}, 'resize')", height)
    settle(page)


def snapshots(page):
    return page.evaluate("""() => {
        const box = id => {
            const r = document.getElementById(id).getBoundingClientRect();
            return {left: r.left, top: r.top, right: r.right, bottom: r.bottom,
                    width: r.width, height: r.height};
        };
        const viewport = window.visualViewport;
        const boxes = {
            close: box('spawn-close'), task: box('spawn-task'), mic: box('spawn-mic'),
            trigger: box('rail-machine'), menu: box('spawn-machines'),
            sheet: box('spawn-sheet'),
        };
        return {
            boxes,
            viewport: {
                left: viewport?.offsetLeft ?? 0, top: viewport?.offsetTop ?? 0,
                width: viewport?.width ?? innerWidth, height: viewport?.height ?? innerHeight,
            },
            open: document.getElementById('spawn-machines').matches(':popover-open'),
            taskFocused: document.activeElement?.id === 'spawn-task',
            taskOutline: getComputedStyle(document.getElementById('spawn-task')).outlineStyle,
            menuVisibility: getComputedStyle(document.getElementById('spawn-machines')).visibility,
        };
    }""")


def intersects(first, second):
    return (first['left'] < second['right'] - .5 and first['right'] > second['left'] + .5
            and first['top'] < second['bottom'] - .5 and first['bottom'] > second['top'] + .5)


def assert_popover_anchored(snapshot):
    boxes, viewport = snapshot['boxes'], snapshot['viewport']
    anchor, menu = boxes['trigger'], boxes['menu']
    margin = 8
    left_edge, top_edge = viewport['left'], viewport['top']
    right_edge = left_edge + viewport['width']
    bottom_edge = top_edge + viewport['height']
    expected_left = max(left_edge + margin,
                        min(anchor['left'] + (anchor['width'] - menu['width']) / 2,
                            right_edge - margin - menu['width']))
    assert snapshot['open'] is True
    assert snapshot['menuVisibility'] != 'hidden'
    assert menu['left'] == pytest.approx(expected_left, abs=1)
    assert menu['left'] >= left_edge + margin - .5
    assert menu['right'] <= right_edge - margin + .5
    assert menu['top'] >= top_edge + margin - .5
    assert menu['bottom'] <= bottom_edge - margin + .5
    assert not (abs(menu['left']) < 1 and abs(menu['top']) < 1)
    assert 0 <= anchor['top'] - menu['bottom'] <= 12
    assert menu['left'] < anchor['right'] and menu['right'] > anchor['left']


@pytest.mark.parametrize('size, theme, keyboard', CASES)
def test_spawn_close_sits_clear_of_task_and_mic(browser, size, theme, keyboard):
    with spawn_page(browser, size, theme) as (page, _):
        page.locator('#spawn-task').focus()
        if keyboard:
            shrink_visual_viewport(page)
        settle(page)
        snapshot = snapshots(page)
        boxes = snapshot['boxes']
        close, task, mic, sheet = boxes['close'], boxes['task'], boxes['mic'], boxes['sheet']
        assert snapshot['taskFocused'] is True
        assert snapshot['taskOutline'] == 'solid'
        assert close['width'] >= 44 and close['height'] >= 44
        assert not intersects(close, task)
        assert not intersects(close, mic)
        assert close['bottom'] <= task['top'] - 1
        assert close['bottom'] <= mic['top'] - 1
        assert close['left'] >= sheet['left'] and close['right'] <= sheet['right']
        assert close['top'] >= sheet['top'] and close['bottom'] <= sheet['bottom']


@pytest.mark.parametrize('size, theme, keyboard', CASES)
def test_machine_popover_anchors_above_the_rail_button(browser, size, theme, keyboard):
    with spawn_page(browser, size, theme) as (page, _):
        if keyboard:
            shrink_visual_viewport(page)
        page.locator('#rail-machine').click()
        wait_until(page, "document.getElementById('spawn-machines').matches(':popover-open')")
        settle(page)
        before = snapshots(page)
        assert_popover_anchored(before)
        if keyboard:
            shrink_visual_viewport(page, 420)
            settle(page)
            after = snapshots(page)
            assert_popover_anchored(after)
            assert after['boxes']['menu']['top'] != before['boxes']['menu']['top']
