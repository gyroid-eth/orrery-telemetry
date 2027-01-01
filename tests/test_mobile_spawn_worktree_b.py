"""Option B mobile worktree picker: direct, create and join paths in isolation."""
from contextlib import contextmanager
import os
from pathlib import Path
import time

import pytest

from dashboard.mobile_spawn import MobileSpawn
from mobile_reader_browser import serve_reader, wait_until
from test_mobile_spawn import local_catalog


ROOT = Path(__file__).resolve().parents[1]
REPO_PATH = '/workspace/orrery-telemetry'
REPO_NAME = 'orrery-telemetry'
ACTOR = dict(name='FixtureAgent', revision='r1', provider='codex')
MAIN = dict(path=REPO_PATH, index=0, people=[], branch='main', sha='d'*40,
            title='Main', merged=False, updated=497000)
ACTIVE = dict(path='/workspace/feature', index=2, people=[ACTOR], branch='feature',
              sha='a'*40, title='Active work', merged=False, updated=499000)
FREE = dict(path='/workspace/fix-timeline', index=3, people=[], branch='fix/timeline',
            sha='c'*40, title='Fix timeline', merged=False, updated=498000)
GIT_ROOT = dict(index=0, path=REPO_PATH, label=REPO_NAME)
GIT_LISTING = dict(roots=[GIT_ROOT], breadcrumbs=[GIT_ROOT], directories=[], truncated=False,
                   choices=[MAIN, ACTIVE, FREE], source=REPO_PATH, repo='b'*32,
                   create=True, tip='d'*40, base='main', now=500000)
VAULT_ROOT = dict(index=0, path='/workspace/vault', label='vault')
VAULT_LISTING = dict(roots=[VAULT_ROOT], breadcrumbs=[VAULT_ROOT], directories=[],
                     truncated=False)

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

FETCH_HOLD_INIT = """(() => {
  const original = window.fetch.bind(window);
  const hold = window.__fetchHold = {peer: __PEER__, catalog: false, peerQueue: [], catalogQueue: []};
  window.fetch = (url, options) => {
    const target = String(url);
    const method = String(options?.method || 'GET').toUpperCase();
    const defer = queue => new Promise((resolve, reject) => {
      queue.push(() => original(url, options).then(resolve, reject));
    });
    if (target === '/view/peer-snapshot' && hold.peer) return defer(hold.peerQueue);
    if (target === '/view/spawn' && method === 'GET' && hold.catalog) return defer(hold.catalogQueue);
    return original(url, options);
  };
})()"""

SURFACES = [
    pytest.param((390, 844), 'dark', id='phone-dark'),
    pytest.param((390, 844), 'light', id='phone-light'),
    pytest.param((1180, 820), 'dark', id='ipad-dark'),
]

COMPACT_CASES = [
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
        options = {'headless': True, 'args': ['--use-mock-keychain', '--password-store=basic']}
        binary = os.environ.get('ORRERY_TEST_BROWSER_BIN')
        if binary:
            options['executable_path'] = binary
        instance = runtime.chromium.launch(**options)
        try:
            yield instance
        finally:
            instance.close()


def long_choices():
    actor = dict(name='FixtureAgent', revision='r1', provider='codex')
    choices = []
    for i in range(32):
        if i < 3:
            title = f'Fictional task {i:02d} wrapping title'
            branch = f'fictional/branch-{i:02d}-with-long-name'
        else:
            title = f'Fictional task {i:02d} title that wraps onto two lines'
            branch = f'fictional-branch-{i:02d}-that-wraps-onto-two-lines'
        choices.append(dict(
            path=f'/workspace/fictional-long-{i:02d}', index=20 + i,
            people=[actor] if i < 3 else [], branch=branch, sha=f'{i + 1:040x}',
            title=title, merged=False, updated=499000 - i))
    return choices


def configure(state, *, non_git=False, create=True, create_reason=None, choices=None):
    root = VAULT_ROOT if non_git else GIT_ROOT
    source = dict(local_catalog(), worktree_picker=True, dirs=[dict(path=root['path'], label=root['label'])])
    state['spawn_catalog'] = dict(
        MobileSpawn(lambda: source, None, None).catalog('fixture', configurable=True),
        folder_picker=True)
    if non_git:
        state['spawn_dirs'] = {0: VAULT_LISTING}
    else:
        listing = dict(GIT_LISTING, create=create)
        if create_reason is not None:
            listing['create_reason'] = create_reason
        if choices is not None:
            listing['choices'] = choices
        state['spawn_dirs'] = {
            0: listing,
            2: dict(listing, breadcrumbs=[GIT_ROOT, ACTIVE], source=ACTIVE['path']),
            3: dict(listing, breadcrumbs=[GIT_ROOT, FREE], source=FREE['path']),
        }
    state['visual_assets'] = {'/spawn_worktrees.js': (ROOT / 'dashboard/spawn_worktrees.js').read_bytes()}
    state['spawn_receipt'] = dict(state='ready', name='FixtureCurie')
    state['peer_snapshot'] = SNAPSHOT


def set_listing_create(state, create, reason=None):
    listing = state['spawn_dirs'][0]
    listing['create'] = create
    if reason is None:
        listing.pop('create_reason', None)
    else:
        listing['create_reason'] = reason


def wait_calls(state, needle, timeout=5):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if any(needle in call for call in state['get_calls']):
            return
        time.sleep(.02)
    raise AssertionError('missing GET containing ' + needle)


@contextmanager
def spawn_page(browser, size, theme, *, non_git=False, mock_viewport=True,
               wait_machines=True, hold_peer=False, create=True, create_reason=None,
               choices=None):
    width, height = size
    with serve_reader() as (origin, state):
        configure(state, non_git=non_git, create=create, create_reason=create_reason,
                  choices=choices)
        context = browser.new_context(
            viewport={'width': width, 'height': height},
            is_mobile=width < 740,
            has_touch=width < 740,
        )
        page = context.new_page()
        if mock_viewport:
            page.add_init_script(VIEWPORT)
        if hold_peer:
            page.add_init_script(FETCH_HOLD_INIT.replace('__PEER__', 'true'))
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
            wait_until(page, "document.documentElement.dataset.colorTheme === " + repr(theme))
            if wait_machines:
                wait_until(page, "document.querySelectorAll('#spawn-machines .spawn-machine').length === 3")
            yield page, state
        finally:
            context.close()


def settle(page):
    page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")


def fill_task(page):
    page.locator('#spawn-task').fill('Review the worktree selection.')


def chip_text(page):
    return ' '.join(page.locator('#spawn-folder-name').inner_text().split())


def commit_label(page):
    return ' '.join(page.locator('#spawn-folder-use').inner_text().split())


def reopen_sheet(page):
    page.locator('#spawn-close').click()
    wait_until(page, "!document.getElementById('spawn-sheet').open")
    page.evaluate("document.querySelector('#mobile-new-agent').click()")
    wait_until(page, "document.getElementById('spawn-sheet').open && "
                     "!document.getElementById('spawn-editor').hidden && "
                     "!document.getElementById('spawn-worktree-toggle').hidden")
    page.wait_for_timeout(250)


def delay_tree_fetches(page):
    page.evaluate("""() => {
      const original = window.fetch.bind(window);
      window.__heldTreeFetches = [];
      window.fetch = (url, options) => {
        if (String(url).includes('worktrees=1')) return new Promise((resolve, reject) => {
          window.__heldTreeFetches.push(() => original(url, options).then(resolve, reject));
        });
        return original(url, options);
      };
    }""")


def release_tree_fetches(page):
    page.evaluate("""() => {
      const queued = window.__heldTreeFetches.splice(0);
      for (const run of queued) run();
    }""")


def release_fetch_queue(page, key):
    page.evaluate("key => { const queued = window.__fetchHold[key + 'Queue'].splice(0); "
                  "for (const run of queued) run(); }", key)


def open_picker(page, *, git=True):
    page.locator('#spawn-folder-chip').click()
    wait_until(page, "document.getElementById('spawn-folder-chip').getAttribute('aria-expanded')==='true' "
                     "&& !document.getElementById('spawn-folder-picker').inert")
    if git:
        wait_until(page, "!document.getElementById('spawn-worktree-panel').hidden && "
                         "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact')")


def commit_picker(page):
    page.locator('#spawn-folder-use').click()
    wait_until(page, "document.getElementById('spawn-folder-picker').inert && "
                     "document.getElementById('spawn-folder-chip').getAttribute('aria-expanded')==='false'")


def launch_and_read(page, state):
    page.locator('#spawn-review-button').click()
    wait_until(page, "document.getElementById('spawn-notice').textContent.includes('is ready')")
    posted = [body for operation, body in state['calls'] if operation == 'spawn']
    assert len(posted) == 1
    return posted[0]


@pytest.mark.parametrize('size, theme', SURFACES)
def test_non_git_folder_launches_plain_direct_dir_without_toggle(browser, size, theme):
    with spawn_page(browser, size, theme, non_git=True) as (page, state):
        wait_calls(state, 'worktrees=1')
        settle(page)
        assert page.locator('#spawn-worktree-toggle').is_hidden()
        assert chip_text(page) == 'vault'
        open_picker(page, git=False)
        assert page.locator('#spawn-worktree-panel').is_hidden()
        assert page.locator('#spawn-worktree-panel .launch-trees').count() == 0
        page.locator('#spawn-folder-chip').click()
        wait_until(page, "document.getElementById('spawn-folder-picker').inert")
        fill_task(page)
        posted = launch_and_read(page, state)
        assert posted['directory'] == 0
        assert 'checkout' not in posted


@pytest.mark.parametrize('size, theme', SURFACES)
def test_git_repo_direct_dir_launches_from_picker(browser, size, theme):
    with spawn_page(browser, size, theme) as (page, state):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        assert chip_text(page) == REPO_NAME + ' direct'
        open_picker(page)
        direct = page.locator('#spawn-worktree-panel .tree-direct')
        assert 'Use this directory' in direct.inner_text()
        direct.click()
        assert 'Use this directory' in page.locator('#spawn-folder-use').inner_text()
        assert page.locator('#spawn-review-button').is_hidden()
        commit_picker(page)
        assert chip_text(page) == REPO_NAME + ' direct'
        fill_task(page)
        posted = launch_and_read(page, state)
        assert posted['directory'] == 0
        assert 'checkout' not in posted


@pytest.mark.parametrize('size, theme', SURFACES)
def test_git_repo_new_worktree_payload(browser, size, theme):
    with spawn_page(browser, size, theme) as (page, state):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        page.locator('#spawn-worktree-new').click()
        wait_until(page, "document.getElementById('spawn-folder-chip').getAttribute('aria-expanded')==='true' "
                         "&& !document.getElementById('spawn-folder-picker').inert && "
                         "!document.getElementById('spawn-worktree-panel').hidden && "
                         "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact')")
        assert page.locator('#spawn-worktree-new').get_attribute('aria-pressed') == 'true'
        create = page.locator('#spawn-worktree-panel .tree-create-button')
        assert create.inner_text().startswith('New from main')
        create.click()
        assert 'Create worktree' in page.locator('#spawn-folder-use').inner_text()
        assert page.locator('#spawn-review-button').is_hidden()
        commit_picker(page)
        assert chip_text(page) == REPO_NAME + ' main · New worktree'
        fill_task(page)
        posted = launch_and_read(page, state)
        assert posted['directory'] == 0
        assert posted['checkout'] == dict(repo='b'*32, mode='create', sha='d'*40,
                                          branch='main', owners=[])


@pytest.mark.parametrize('size, theme', SURFACES)
def test_git_repo_join_in_use_worktree_requires_confirmation(browser, size, theme):
    with spawn_page(browser, size, theme) as (page, state):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        page.locator('#spawn-worktree-join').click()
        wait_until(page, "document.getElementById('spawn-folder-chip').getAttribute('aria-expanded')==='true' "
                         "&& !document.getElementById('spawn-folder-picker').inert && "
                         "!document.getElementById('spawn-worktree-panel').hidden && "
                         "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact')")
        assert page.locator('#spawn-worktree-join').get_attribute('aria-pressed') == 'true'
        active = page.locator('#spawn-worktree-panel .tree-row').filter(has_text='Active work')
        assert active.count() == 1
        text = ' '.join(active.inner_text().split())
        assert 'In use' in text and 'FixtureAgent' in text and 'Join' in text
        free = page.locator('#spawn-worktree-panel .tree-row').filter(has_text='Fix timeline')
        assert 'In use' not in free.inner_text() and 'Use' in free.inner_text()
        active.click()
        wait_until(page, "document.getElementById('spawn-folder-use').textContent.includes('Join')")
        # The row selection alone is not a launch confirmation: the commit
        # button must be pressed, and Launch stays hidden while the picker is open.
        assert page.locator('#spawn-folder-picker').evaluate('el => !el.inert')
        assert page.locator('#spawn-review-button').is_hidden()
        assert len([1 for operation, _ in state['calls'] if operation == 'spawn']) == 0
        commit_picker(page)
        assert chip_text(page) == REPO_NAME + ' feature · Join'
        fill_task(page)
        posted = launch_and_read(page, state)
        assert posted['directory'] == 2
        assert posted['checkout'] == dict(repo='b'*32, mode='use', sha='a'*40,
                                          branch='feature', owners=['FixtureAgent:r1'])


def test_base_change_after_picking_new_worktree_updates_launch_payload(browser):
    with spawn_page(browser, (390, 844), 'dark') as (page, state):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        page.locator('#spawn-worktree-new').click()
        wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                         "!document.getElementById('spawn-worktree-panel').hidden")
        create = page.locator('#spawn-worktree-panel .tree-create-button')
        create.click()
        page.locator('#spawn-tree-base').select_option(label='feature · aaaaaaaa')
        assert create.inner_text().startswith('New from feature')
        assert create.get_attribute('aria-pressed') == 'true'
        assert commit_label(page) == 'Create worktree'
        commit_picker(page)
        assert chip_text(page) == REPO_NAME + ' feature · New worktree'
        fill_task(page)
        posted = launch_and_read(page, state)
        assert posted['directory'] == 2
        assert posted['checkout'] == dict(repo='b'*32, mode='create', sha='a'*40,
                                          branch='feature', owners=[])


def test_join_chip_keeps_original_repo_name_when_source_is_the_viewed_worktree(browser):
    with spawn_page(browser, (390, 844), 'dark') as (page, state):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        assert chip_text(page) == REPO_NAME + ' direct'
        page.locator('#spawn-worktree-join').click()
        wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                         "!document.getElementById('spawn-worktree-panel').hidden")
        page.locator('#spawn-worktree-panel .tree-row').filter(has_text='Active work').click()
        commit_picker(page)
        wait_calls(state, 'directory=2&worktrees=1')
        page.wait_for_timeout(250)
        settle(page)
        assert chip_text(page) == REPO_NAME + ' feature · Join'


def test_new_worktree_toggle_without_row_picks_default_create(browser):
    with spawn_page(browser, (390, 844), 'dark') as (page, state):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        page.locator('#spawn-worktree-new').click()
        wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                         "!document.getElementById('spawn-worktree-panel').hidden")
        assert page.locator('#spawn-worktree-new').get_attribute('aria-pressed') == 'true'
        assert page.locator('#spawn-worktree-join').get_attribute('aria-pressed') == 'false'
        assert page.locator('#spawn-worktree-panel .tree-direct').get_attribute('aria-pressed') == 'false'
        assert commit_label(page) == 'Create worktree'
        assert page.locator('#spawn-folder-use').is_enabled()
        commit_picker(page)
        assert chip_text(page) == REPO_NAME + ' main · New worktree'
        fill_task(page)
        posted = launch_and_read(page, state)
        assert posted['directory'] == 0
        assert posted['checkout'] == dict(repo='b'*32, mode='create', sha='d'*40,
                                          branch='main', owners=[])


def test_join_toggle_without_row_blocks_direct_commit_until_a_worktree_is_chosen(browser):
    with spawn_page(browser, (390, 844), 'dark') as (page, state):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        page.locator('#spawn-worktree-join').click()
        wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                         "!document.getElementById('spawn-worktree-panel').hidden")
        assert page.locator('#spawn-worktree-join').get_attribute('aria-pressed') == 'true'
        assert page.locator('#spawn-worktree-new').get_attribute('aria-pressed') == 'false'
        assert page.locator('#spawn-worktree-panel .tree-direct').get_attribute('aria-pressed') == 'false'
        assert commit_label(page) == 'Choose a worktree'
        assert page.locator('#spawn-folder-use').is_disabled()
        active = page.locator('#spawn-worktree-panel .tree-row').filter(has_text='Active work')
        active.click()
        wait_until(page, "document.getElementById('spawn-folder-use').textContent.includes('Join') && "
                         "!document.getElementById('spawn-folder-use').disabled")
        assert page.locator('#spawn-worktree-join').get_attribute('aria-pressed') == 'true'
        assert page.locator('#spawn-worktree-panel .tree-direct').get_attribute('aria-pressed') == 'false'
        assert commit_label(page) == 'Join'
        commit_picker(page)
        assert chip_text(page) == REPO_NAME + ' feature · Join'
        fill_task(page)
        posted = launch_and_read(page, state)
        assert posted['directory'] == 2
        assert posted['checkout'] == dict(repo='b'*32, mode='use', sha='a'*40,
                                          branch='feature', owners=['FixtureAgent:r1'])


@pytest.mark.parametrize('mode', ['create', 'join'])
def test_reopening_after_commit_keeps_highlight_commit_label_and_payload_in_sync(browser, mode):
    with spawn_page(browser, (390, 844), 'dark') as (page, state):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        if mode == 'create':
            page.locator('#spawn-worktree-new').click()
            wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                             "!document.getElementById('spawn-worktree-panel').hidden")
            expected_label = 'Create worktree'
            expected_chip = REPO_NAME + ' main · New worktree'
            expected_checkout = dict(repo='b'*32, mode='create', sha='d'*40,
                                     branch='main', owners=[])
            expected_directory = 0
        else:
            page.locator('#spawn-worktree-join').click()
            wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                             "!document.getElementById('spawn-worktree-panel').hidden")
            page.locator('#spawn-worktree-panel .tree-row').filter(has_text='Active work').click()
            expected_label = 'Join'
            expected_chip = REPO_NAME + ' feature · Join'
            expected_checkout = dict(repo='b'*32, mode='use', sha='a'*40,
                                     branch='feature', owners=['FixtureAgent:r1'])
            expected_directory = 2
        commit_picker(page)
        assert chip_text(page) == expected_chip
        open_picker(page)
        assert page.locator('#spawn-worktree-new').get_attribute('aria-pressed') == ('true' if mode == 'create' else 'false')
        assert page.locator('#spawn-worktree-join').get_attribute('aria-pressed') == ('true' if mode == 'join' else 'false')
        assert page.locator('#spawn-worktree-panel .tree-direct').get_attribute('aria-pressed') == 'false'
        assert commit_label(page) == expected_label
        assert page.locator('#spawn-folder-use').is_enabled()
        commit_picker(page)
        assert chip_text(page) == expected_chip
        fill_task(page)
        posted = launch_and_read(page, state)
        assert posted['directory'] == expected_directory
        assert posted['checkout'] == expected_checkout


@pytest.mark.parametrize('size, theme', SURFACES)
def test_git_repo_launch_direct_without_opening_picker(browser, size, theme):
    with spawn_page(browser, size, theme) as (page, state):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        assert page.locator('#spawn-worktree-new').get_attribute('aria-pressed') == 'false'
        assert page.locator('#spawn-worktree-join').get_attribute('aria-pressed') == 'false'
        assert chip_text(page) == REPO_NAME + ' direct'
        fill_task(page)
        posted = launch_and_read(page, state)
        assert posted['directory'] == 0
        assert 'checkout' not in posted


@pytest.mark.parametrize('how', ['direct', 'join'])
def test_create_unavailable_disables_new_worktree_but_keeps_join_and_direct(browser, how):
    reason = 'Worktree folder is not writable.'
    with spawn_page(browser, (390, 844), 'dark', create=False, create_reason=reason) as (page, state):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        new_button = page.locator('#spawn-worktree-new')
        join_button = page.locator('#spawn-worktree-join')
        assert new_button.is_disabled()
        assert join_button.is_enabled()
        reason_note = page.locator('#spawn-worktree-create-reason')
        assert reason_note.is_visible()
        assert reason_note.inner_text().strip() == reason
        page.evaluate("document.getElementById('spawn-worktree-new').click()")
        page.wait_for_timeout(150)
        assert page.locator('#spawn-folder-picker').evaluate('el => el.inert') is True
        if how == 'direct':
            open_picker(page)
            assert page.locator('#spawn-worktree-panel .tree-create-button').count() == 0
            page.locator('#spawn-worktree-panel .tree-direct').click()
            wait_until(page, "document.getElementById('spawn-folder-use').textContent.includes('Use this directory')")
        else:
            join_button.click()
            wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                             "!document.getElementById('spawn-worktree-panel').hidden")
            page.locator('#spawn-worktree-panel .tree-row').filter(has_text='Active work').click()
            wait_until(page, "document.getElementById('spawn-folder-use').textContent.includes('Join')")
        commit_picker(page)
        fill_task(page)
        posted = launch_and_read(page, state)
        if how == 'direct':
            assert posted['directory'] == 0 and 'checkout' not in posted
        else:
            assert posted['directory'] == 2
            assert posted['checkout']['mode'] == 'use'
            assert posted['checkout']['owners'] == ['FixtureAgent:r1']


def test_create_unavailable_without_server_reason_shows_short_fallback(browser):
    with spawn_page(browser, (390, 844), 'dark', create=False) as (page, _):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        assert page.locator('#spawn-worktree-new').is_disabled()
        note = page.locator('#spawn-worktree-create-reason')
        assert note.is_visible()
        text = note.inner_text().strip()
        assert text and '\n' not in text


NOTE = dict(index=5, path=REPO_PATH + '/notes', label='notes')


def configure_non_git_subfolder(state):
    for key, listing in list(state['spawn_dirs'].items()):
        state['spawn_dirs'][key] = dict(listing, directories=[NOTE])
    state['spawn_dirs'][5] = dict(
        roots=[GIT_ROOT], breadcrumbs=[GIT_ROOT, NOTE], directories=[], truncated=False)


@pytest.mark.parametrize('start', ['direct', 'new-pressed', 'join-pressed', 'new-committed', 'join-committed'])
def test_moving_to_a_non_git_folder_from_the_picker_keeps_direct_commit_usable(browser, start):
    with spawn_page(browser, (390, 844), 'dark') as (page, state):
        configure_non_git_subfolder(state)
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        if start == 'direct':
            page.locator('#spawn-folder-chip').click()
        else:
            selector = '#spawn-worktree-new' if start.startswith('new') else '#spawn-worktree-join'
            page.locator(selector).click()
        wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                         "!document.getElementById('spawn-worktree-panel').hidden")
        if start.endswith('committed'):
            if start.startswith('join'):
                page.locator('#spawn-worktree-panel .tree-row').filter(has_text='Active work').click()
            elif page.locator('#spawn-folder-use').is_disabled() or \
                    'Create' not in page.locator('#spawn-folder-use').inner_text():
                page.locator('#spawn-worktree-panel .tree-create-button').click()
            commit_picker(page)
            page.wait_for_timeout(250)
            page.locator('#spawn-folder-chip').click()
            wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                             "!document.getElementById('spawn-worktree-panel').hidden")
        page.locator('#spawn-folder-list [data-folder-index="5"]').click()
        wait_until(page, "document.getElementById('spawn-folder-picker').querySelector('[aria-current=location]')"
                         "?.textContent === 'notes'")
        page.wait_for_timeout(500)
        use = page.locator('#spawn-folder-use')
        assert 'Use this folder' in use.inner_text()
        assert use.is_enabled()
        assert page.locator('#spawn-worktree-panel').is_hidden()
        assert page.locator('#spawn-worktree-panel .tree-direct').count() == 0
        commit_picker(page)
        fill_task(page)
        posted = launch_and_read(page, state)
        assert posted['directory'] == 5
        assert 'checkout' not in posted


def test_worktree_fetch_failure_keeps_the_folder_directly_usable(browser):
    with spawn_page(browser, (390, 844), 'dark') as (page, state):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        page.route('**/view/spawn/dirs*', lambda route: route.fulfill(
            status=503, content_type='application/json', body='{"error":"folder_unavailable"}')
            if 'worktrees=1' in route.request.url else route.continue_())
        page.locator('#spawn-worktree-new').click()
        wait_until(page, "!document.getElementById('spawn-folder-picker').inert && "
                         "document.getElementById('spawn-worktree-panel').hidden")
        wait_until(page, "document.getElementById('spawn-folder-use').textContent.includes('Use this folder')")
        use = page.locator('#spawn-folder-use')
        assert use.is_enabled()
        commit_picker(page)
        fill_task(page)
        posted = launch_and_read(page, state)
        assert posted['directory'] == 0
        assert 'checkout' not in posted


CLIP_SIZES = [(390, 844), (390, 480), (1180, 820)]


@pytest.mark.parametrize('size', CLIP_SIZES)
@pytest.mark.parametrize('how', ['new', 'direct'])
def test_picker_commit_button_is_fully_visible_when_it_opens(browser, size, how):
    with spawn_page(browser, size, 'dark', mock_viewport=False) as (page, _):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        assert page.evaluate('window.innerHeight') == size[1]
        assert abs(page.evaluate('window.visualViewport.height') - size[1]) <= 1
        page.locator('#spawn-worktree-new' if how == 'new' else '#spawn-folder-chip').click()
        wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                         "!document.getElementById('spawn-worktree-panel').hidden")
        page.wait_for_timeout(500)
        measured = page.evaluate("""() => {
          const box = id => {
            const r = document.getElementById(id).getBoundingClientRect();
            return {left:r.left,top:r.top,right:r.right,bottom:r.bottom,width:r.width,height:r.height};
          };
          const button = document.getElementById('spawn-folder-use');
          const inner = document.querySelector('#spawn-folder-picker .spawn-folder-inner');
          return {
            button: box('spawn-folder-use'), sheet: box('spawn-sheet'), close: box('spawn-close'),
            task: box('spawn-task'), picker: box('spawn-folder-picker'),
            enabled: !button.disabled, label: button.textContent.trim(),
            innerScrollable: getComputedStyle(inner).overflowY === 'auto' &&
              inner.scrollHeight >= inner.clientHeight,
          };
        }""")
        button, sheet = measured['button'], measured['sheet']
        assert measured['enabled'] is True
        if how == 'new':
            assert 'Create worktree' in measured['label']
        else:
            assert 'Use this directory' in measured['label']
        assert button['height'] >= 44
        assert button['top'] >= sheet['top'] and button['bottom'] <= sheet['bottom'] - .5
        assert not intersects(button, measured['close'])
        assert not intersects(button, measured['task'])
        assert button['top'] >= measured['picker']['bottom'] - .5
        assert measured['picker']['top'] >= measured['task']['bottom'] - .5
        assert measured['innerScrollable'] is True


LONG_CASES = [
    pytest.param((390, 780), 'dark', False, id='phone-dark-780'),
    pytest.param((390, 780), 'light', False, id='phone-light-780'),
    pytest.param((390, 480), 'dark', True, id='phone-dark-keyboard'),
    pytest.param((1180, 820), 'dark', False, id='ipad-dark'),
]


def mock_visual_viewport(page):
    page.evaluate("""() => {
      const vv = window.visualViewport;
      let height = vv.height;
      Object.defineProperty(vv, 'height', {configurable:true, get:() => height});
      Object.defineProperty(vv, 'offsetTop', {configurable:true, get: () => 0});
      window.__setKeyboardHeight = value => {
        height = value;
        vv.dispatchEvent(new Event('resize'));
      };
      window.__scrollVisualViewport = () => vv.dispatchEvent(new Event('scroll'));
      window.__resizeVisualViewport = () => vv.dispatchEvent(new Event('resize'));
    }""")


@pytest.mark.parametrize('size, theme, keyboard', LONG_CASES)
def test_long_worktree_rows_do_not_overlap_and_join_shows_first_row(browser, size, theme, keyboard):
    with spawn_page(browser, size, theme, choices=long_choices(), mock_viewport=False) as (page, _):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        page.locator('#spawn-worktree-join').click()
        wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                         "!document.getElementById('spawn-worktree-panel').hidden")
        page.wait_for_timeout(500)
        measured = page.evaluate("""() => {
          const rect = el => {
            const r = el.getBoundingClientRect();
            return {left:r.left, top:r.top, right:r.right, bottom:r.bottom,
                    width:r.width, height:r.height};
          };
          const list = document.querySelector('#spawn-worktree-panel .tree-list');
          const inner = document.querySelector('#spawn-folder-picker .spawn-folder-inner');
          const search = document.querySelector('#spawn-worktree-panel .tree-search');
          const create = document.querySelector('#spawn-worktree-panel .tree-create');
          const direct = document.querySelector('#spawn-worktree-panel .tree-direct');
          const rows = [...list.querySelectorAll('.tree-row')];
          const boxes = rows.map(row => {
            const texts = [];
            const walker = document.createTreeWalker(row, NodeFilter.SHOW_TEXT);
            let text;
            while ((text = walker.nextNode())) {
              if (!text.textContent.trim()) continue;
              const range = document.createRange();
              range.selectNodeContents(text);
              for (const box of range.getClientRects()) {
                if (box.width > 0 && box.height > 0) {
                  texts.push({top:box.top, bottom:box.bottom, left:box.left, right:box.right});
                }
              }
            }
            return {row:rect(row), textTop:Math.min(...texts.map(b=>b.top)),
                    textBottom:Math.max(...texts.map(b=>b.bottom))};
          });
          return {
            count: rows.length, scrollTop: list.scrollTop,
            list: rect(list), inner: rect(inner), search: rect(search),
            sheet: rect(document.getElementById('spawn-sheet')),
            searchHidden: search.hidden, createHidden: create ? create.hidden : true,
            direct: direct ? rect(direct) : null,
            directVisible: !!direct && !direct.hidden && direct.getBoundingClientRect().width > 0,
            rows: boxes,
          };
        }""")
        assert measured['count'] >= 30
        assert measured['scrollTop'] == 0
        assert measured['searchHidden'] is False
        assert measured['createHidden'] is True
        assert measured['directVisible'] is True
        rows = measured['rows']
        assert sum(1 for row in rows if row['row']['height'] > 48) >= 30
        for previous, current in zip(rows, rows[1:]):
            assert previous['textBottom'] <= current['textTop'] + .5, (previous, current)
        first = rows[0]
        assert first['row']['height'] > 48
        assert first['textTop'] >= measured['list']['top'] - .5
        assert first['textTop'] >= measured['search']['bottom'] - .5
        assert first['row']['top'] >= measured['inner']['top'] - .5
        assert first['row']['bottom'] <= measured['inner']['bottom'] + .5
        assert first['row']['top'] >= 0
        assert first['row']['bottom'] <= measured['sheet']['bottom'] + .5
        assert measured['search']['top'] >= measured['inner']['top'] - .5
        assert measured['search']['bottom'] <= measured['inner']['bottom'] + .5
        if not keyboard:
            assert measured['direct']['top'] >= measured['inner']['top'] - .5
            assert measured['direct']['bottom'] <= measured['inner']['bottom'] + .5


def test_visual_viewport_keyboard_join_keeps_first_row_visible(browser):
    with spawn_page(browser, (390, 780), 'dark', choices=long_choices(),
                    mock_viewport=False) as (page, _):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        page.locator('#spawn-worktree-join').click()
        wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                         "!document.getElementById('spawn-worktree-panel').hidden")
        page.wait_for_timeout(500)
        page.evaluate("""() => {
          const vv = window.visualViewport;
          let height = vv.height;
          Object.defineProperty(vv, 'height', {configurable:true, get:() => height});
          Object.defineProperty(vv, 'offsetTop', {configurable:true, get: () => 0});
          window.__setKeyboardHeight = value => {
            height = value;
            vv.dispatchEvent(new Event('resize'));
          };
        }""")
        page.evaluate("window.__setKeyboardHeight(480)")
        wait_until(page, "document.getElementById('spawn-sheet').hasAttribute('data-picker-compact') && "
                         "Math.abs(window.visualViewport.height - 480) <= .5")
        page.wait_for_timeout(400)
        measured = page.evaluate("""() => {
          const rect = el => {
            const r = el.getBoundingClientRect();
            return {left:r.left, top:r.top, right:r.right, bottom:r.bottom,
                    width:r.width, height:r.height};
          };
          const panel = document.querySelector('#spawn-worktree-panel');
          const inner = panel.closest('.spawn-folder-inner');
          return {inner:rect(inner), first:rect(panel.querySelector('.tree-row')),
                  search:rect(panel.querySelector('.tree-search')),
                  sheet:rect(document.getElementById('spawn-sheet'))};
        }""")
        assert measured['first']['top'] >= measured['inner']['top'] - .5
        assert measured['first']['bottom'] <= measured['inner']['bottom'] + .5
        assert measured['first']['top'] >= 0
        assert measured['first']['bottom'] <= 480 + .5
        assert measured['sheet']['bottom'] <= 480 + .5
        assert measured['search']['top'] >= measured['inner']['top'] - .5
        assert measured['search']['bottom'] <= measured['inner']['bottom'] + .5


def test_manual_join_scroll_survives_viewport_events_and_transitionend(browser):
    with spawn_page(browser, (390, 780), 'dark', choices=long_choices(),
                    mock_viewport=False) as (page, _):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        page.locator('#spawn-worktree-join').click()
        wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                         "!document.getElementById('spawn-worktree-panel').hidden")
        page.wait_for_timeout(500)
        mock_visual_viewport(page)
        page.evaluate("window.__setKeyboardHeight(480)")
        wait_until(page, "document.getElementById('spawn-sheet').hasAttribute('data-picker-compact') && "
                         "Math.abs(window.visualViewport.height - 480) <= .5")
        page.wait_for_timeout(450)
        manual = page.evaluate("""() => {
          const inner = document.querySelector('.spawn-folder-inner');
          const direct = document.querySelector('#spawn-worktree-panel .tree-direct');
          const bounds = inner.getBoundingClientRect();
          const button = direct.getBoundingClientRect();
          inner.scrollTop = Math.max(0, inner.scrollTop + button.top - bounds.top - 2);
          inner.dispatchEvent(new Event('scroll'));
          return inner.scrollTop;
        }""")
        page.wait_for_timeout(120)
        position = page.evaluate("""() => {
          const inner = document.querySelector('.spawn-folder-inner');
          const direct = document.querySelector('#spawn-worktree-panel .tree-direct');
          const bounds = inner.getBoundingClientRect();
          const button = direct.getBoundingClientRect();
          return {scrollTop:inner.scrollTop, directTop:button.top, innerTop:bounds.top};
        }""")
        assert position['scrollTop'] == manual
        assert position['directTop'] >= position['innerTop'] - .5

        page.evaluate("window.__scrollVisualViewport()")
        page.wait_for_timeout(120)
        assert page.evaluate("document.querySelector('.spawn-folder-inner').scrollTop") == manual
        page.evaluate("window.__resizeVisualViewport()")
        page.wait_for_timeout(120)
        assert page.evaluate("document.querySelector('.spawn-folder-inner').scrollTop") == manual
        page.evaluate("window.dispatchEvent(new Event('resize'))")
        page.wait_for_timeout(120)
        assert page.evaluate("document.querySelector('.spawn-folder-inner').scrollTop") == manual
        page.evaluate("""() => {
          document.getElementById('spawn-folder-picker').dispatchEvent(new TransitionEvent(
            'transitionend', {propertyName:'grid-template-rows', bubbles:true}));
        }""")
        page.wait_for_timeout(120)
        assert page.evaluate("document.querySelector('.spawn-folder-inner').scrollTop") == manual


def test_manual_scroll_survives_join_fallback_reveal_timer(browser):
    with spawn_page(browser, (390, 480), 'dark', choices=long_choices(),
                    mock_viewport=False) as (page, _):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        page.emulate_media(reduced_motion='reduce')
        page.locator('#spawn-worktree-join').click()
        wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                         "!document.getElementById('spawn-worktree-panel').hidden")
        manual = page.evaluate("""() => {
          const inner = document.querySelector('.spawn-folder-inner');
          inner.scrollTop = 25;
          inner.dispatchEvent(new Event('scroll'));
          return inner.scrollTop;
        }""")
        page.wait_for_timeout(450)
        assert page.evaluate("document.querySelector('.spawn-folder-inner').scrollTop") == manual


def test_programmatic_reveal_scroll_does_not_count_as_manual(browser):
    with spawn_page(browser, (390, 780), 'dark', choices=long_choices(),
                    mock_viewport=False) as (page, _):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        page.locator('#spawn-worktree-join').click()
        wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                         "!document.getElementById('spawn-worktree-panel').hidden")
        page.wait_for_timeout(500)
        mock_visual_viewport(page)
        page.evaluate("window.__setKeyboardHeight(480)")
        wait_until(page, "document.getElementById('spawn-sheet').hasAttribute('data-picker-compact') && "
                         "Math.abs(window.visualViewport.height - 480) <= .5")
        page.wait_for_timeout(400)
        keyboard = page.evaluate("""() => {
          const panel = document.querySelector('#spawn-worktree-panel');
          const inner = panel.closest('.spawn-folder-inner');
          const first = panel.querySelector('.tree-row').getBoundingClientRect();
          const bounds = inner.getBoundingClientRect();
          return {scrollTop:inner.scrollTop, firstTop:first.top, firstBottom:first.bottom,
                  innerTop:bounds.top, innerBottom:bounds.bottom};
        }""")
        assert keyboard['firstTop'] >= keyboard['innerTop'] - .5
        assert keyboard['firstBottom'] <= keyboard['innerBottom'] + .5
        page.evaluate("window.__setKeyboardHeight(780)")
        page.wait_for_timeout(400)
        restored = page.evaluate("""() => {
          const panel = document.querySelector('#spawn-worktree-panel');
          const inner = panel.closest('.spawn-folder-inner');
          const direct = panel.querySelector('.tree-direct').getBoundingClientRect();
          const bounds = inner.getBoundingClientRect();
          return {scrollTop:inner.scrollTop, directTop:direct.top, innerTop:bounds.top};
        }""")
        assert restored['scrollTop'] != keyboard['scrollTop']
        assert restored['directTop'] >= restored['innerTop'] - .5


@pytest.mark.parametrize('size, theme, keyboard', LONG_CASES)
def test_new_worktree_shows_base_branch_immediately_and_direct_keeps_layout(
        browser, size, theme, keyboard):
    with spawn_page(browser, size, theme, choices=long_choices(), mock_viewport=False) as (page, _):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        page.locator('#spawn-worktree-new').click()
        wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                         "!document.getElementById('spawn-worktree-panel').hidden")
        page.wait_for_timeout(500)
        measured = page.evaluate("""() => {
          const rect = el => {
            const r = el.getBoundingClientRect();
            return {left:r.left, top:r.top, right:r.right, bottom:r.bottom,
                    width:r.width, height:r.height};
          };
          const inner = document.querySelector('#spawn-folder-picker .spawn-folder-inner');
          const search = document.querySelector('#spawn-worktree-panel .tree-search');
          const list = document.querySelector('#spawn-worktree-panel .tree-list');
          const create = document.querySelector('#spawn-worktree-panel .tree-create');
          const label = create ? create.querySelector('label') : null;
          const select = document.getElementById('spawn-tree-base');
          const direct = document.querySelector('#spawn-worktree-panel .tree-direct');
          return {
            inner: rect(inner), sheet: rect(document.getElementById('spawn-sheet')),
            select: rect(select), label: rect(label), direct: rect(direct),
            options: select.options.length,
            searchHidden: search.hidden, listHidden: list.hidden,
            createHidden: create ? create.hidden : true,
          };
        }""")
        inner, sheet = measured['inner'], measured['sheet']
        assert measured['options'] >= 30
        assert measured['searchHidden'] is True and measured['listHidden'] is True
        assert measured['createHidden'] is False
        for key in ('label', 'select'):
            box = measured[key]
            assert box['top'] >= inner['top'] - .5 and box['bottom'] <= inner['bottom'] + .5, (key, box, inner)
            assert box['left'] >= inner['left'] - .5 and box['right'] <= inner['right'] + .5, (key, box, inner)
            assert box['top'] >= sheet['top'] - .5 and box['bottom'] <= sheet['bottom'] - .5, (key, box, sheet)
        assert measured['direct']['width'] > 0
        assert measured['direct']['top'] >= inner['top'] - .5
        assert measured['direct']['bottom'] <= inner['bottom'] + .5
        page.locator('#spawn-worktree-panel .tree-direct').click()
        page.wait_for_timeout(250)
        after = page.evaluate("""() => {
          const search = document.querySelector('#spawn-worktree-panel .tree-search');
          const list = document.querySelector('#spawn-worktree-panel .tree-list');
          const create = document.querySelector('#spawn-worktree-panel .tree-create');
          const direct = document.querySelector('#spawn-worktree-panel .tree-direct');
          return {searchHidden: search.hidden, listHidden: list.hidden,
                  createHidden: create.hidden,
                  directPressed: direct.getAttribute('aria-pressed')};
        }""")
        assert after['searchHidden'] is True and after['listHidden'] is True
        assert after['createHidden'] is False
        assert after['directPressed'] == 'true'


def test_switching_new_join_clears_search_focus_and_restores_full_list(browser):
    with spawn_page(browser, (390, 780), 'dark', choices=long_choices(),
                    mock_viewport=False) as (page, _):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        page.locator('#spawn-worktree-join').click()
        wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                         "!document.getElementById('spawn-worktree-panel').hidden")
        page.wait_for_timeout(500)
        search = page.locator('#spawn-worktree-panel .tree-search input')
        search.fill('task 00')
        wait_until(page, "document.querySelectorAll('#spawn-worktree-panel .tree-row').length === 1")
        search.focus()
        page.locator('#spawn-worktree-new').click()
        page.wait_for_timeout(350)
        state = page.evaluate("""() => {
          const panel = document.querySelector('#spawn-worktree-panel');
          const search = panel.querySelector('.tree-search');
          const input = search.querySelector('input');
          const create = panel.querySelector('.tree-create');
          const active = document.activeElement;
          return {
            value: input.value, searchHidden: search.hidden,
            createHidden: create.hidden,
            activeVisible: !!active && (!active.closest || !active.closest('[hidden]')),
            activeIsSearch: active === input,
          };
        }""")
        assert state['value'] == ''
        assert state['searchHidden'] is True
        assert state['createHidden'] is False
        assert state['activeVisible'] is True and state['activeIsSearch'] is False
        page.locator('#spawn-worktree-join').click()
        page.wait_for_timeout(350)
        state = page.evaluate("""() => {
          const panel = document.querySelector('#spawn-worktree-panel');
          const search = panel.querySelector('.tree-search');
          const input = search.querySelector('input');
          const create = panel.querySelector('.tree-create');
          const active = document.activeElement;
          return {
            value: input.value, searchHidden: search.hidden,
            createHidden: create.hidden,
            rows: panel.querySelectorAll('.tree-row').length,
            activeVisible: !!active && (!active.closest || !active.closest('[hidden]')),
          };
        }""")
        assert state['value'] == ''
        assert state['searchHidden'] is False
        assert state['createHidden'] is True
        assert state['rows'] == 32
        assert state['activeVisible'] is True
        page.evaluate("document.documentElement.dataset.demo='on'")
        page.wait_for_timeout(350)
        demo = page.evaluate("""() => {
          const panel = document.querySelector('#spawn-worktree-panel');
          return {searchHidden: panel.querySelector('.tree-search').hidden,
                  createHidden: panel.querySelector('.tree-create').hidden,
                  rows: panel.querySelectorAll('.tree-row').length};
        }""")
        assert demo == dict(searchHidden=False, createHidden=True, rows=32)
        page.evaluate("document.documentElement.dataset.demo='off'")


def test_keyboard_height_search_result_is_fully_visible_and_clickable(browser):
    with spawn_page(browser, (390, 844), 'dark', mock_viewport=False) as (page, state):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        page.locator('#spawn-task').fill('Keep this working sentence')
        page.locator('#spawn-worktree-join').click()
        wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                         "!document.getElementById('spawn-worktree-panel').hidden")
        page.wait_for_timeout(500)
        page.set_viewport_size({'width': 390, 'height': 480})
        wait_until(page, "window.innerHeight===480 && Math.abs(window.visualViewport.height-480)<=1")
        page.wait_for_timeout(400)
        page.locator('#spawn-worktree-panel input[type=search]').fill('feature')
        page.wait_for_timeout(300)
        assert page.locator('#spawn-task').input_value() == 'Keep this working sentence'
        measured = page.evaluate("""() => {
          const rect = el => {
            const r = el.getBoundingClientRect();
            return {left:r.left,top:r.top,right:r.right,bottom:r.bottom,width:r.width,height:r.height};
          };
          const pane = document.querySelector('#spawn-folder-picker .spawn-folder-inner');
          const search = document.querySelector('#spawn-worktree-panel input[type=search]');
          const row = document.querySelector('#spawn-worktree-panel .tree-row');
          const button = document.getElementById('spawn-folder-use');
          return {
            pane: rect(pane), search: rect(search), row: rect(row), button: rect(button),
            sheet: rect(document.getElementById('spawn-sheet')),
            rowText: row?.innerText || '', buttonLabel: button.textContent.trim(),
            buttonEnabled: !button.disabled,
          };
        }""")
        pane, search, row, button, sheet = (measured['pane'], measured['search'],
                                             measured['row'], measured['button'], measured['sheet'])
        assert 'Active work' in measured['rowText']
        assert row['height'] >= 44
        assert row['top'] >= pane['top'] - .5 and row['bottom'] <= pane['bottom'] + .5
        assert row['top'] >= search['top'] - .5
        assert search['top'] >= pane['top'] - .5 and search['bottom'] <= pane['bottom'] + .5
        assert button['height'] >= 44
        assert button['top'] >= sheet['top'] and button['bottom'] <= sheet['bottom'] - .5
        page.locator('#spawn-worktree-panel .tree-row').filter(has_text='Active work').click()
        wait_until(page, "document.getElementById('spawn-folder-use').textContent.includes('Join') && "
                         "!document.getElementById('spawn-folder-use').disabled")
        commit_picker(page)
        assert page.locator('#spawn-task').input_value() == 'Keep this working sentence'
        posted = launch_and_read(page, state)
        assert posted['task'] == 'Keep this working sentence'
        assert posted['checkout'] == dict(repo='b'*32, mode='use', sha='a'*40,
                                          branch='feature', owners=['FixtureAgent:r1'])


@pytest.mark.parametrize('mode', ['new', 'join'])
def test_switching_back_to_direct_after_choosing_a_worktree_launches_without_checkout(browser, mode):
    with spawn_page(browser, (390, 844), 'dark') as (page, state):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        if mode == 'new':
            page.locator('#spawn-worktree-new').click()
            wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                             "!document.getElementById('spawn-worktree-panel').hidden")
            page.locator('#spawn-worktree-panel .tree-create-button').click()
            assert commit_label(page) == 'Create worktree'
        else:
            page.locator('#spawn-worktree-join').click()
            wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                             "!document.getElementById('spawn-worktree-panel').hidden")
            page.locator('#spawn-worktree-panel .tree-row').filter(has_text='Active work').click()
            assert commit_label(page) == 'Join'
        page.locator('#spawn-worktree-panel .tree-direct').click()
        wait_until(page, "document.getElementById('spawn-folder-use').textContent.includes('Use this directory')")
        assert page.locator('#spawn-worktree-panel .tree-direct').get_attribute('aria-pressed') == 'true'
        assert page.locator('#spawn-worktree-new').get_attribute('aria-pressed') == 'false'
        assert page.locator('#spawn-worktree-join').get_attribute('aria-pressed') == 'false'
        commit_picker(page)
        assert chip_text(page) == REPO_NAME + ' direct'
        fill_task(page)
        posted = launch_and_read(page, state)
        assert posted['directory'] == 0
        assert 'checkout' not in posted


RESELECT_NOTE = "(() => { const n = document.getElementById('spawn-worktree-note'); " \
                "return !!n && !n.hidden && n.textContent.includes('worktree'); })()"


def test_reopening_after_closing_with_new_worktree_blocks_launch_until_reselected(browser):
    with spawn_page(browser, (390, 844), 'dark') as (page, state):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        page.locator('#spawn-worktree-new').click()
        wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                         "!document.getElementById('spawn-worktree-panel').hidden")
        commit_picker(page)
        page.locator('#spawn-task').fill('Keep this task through reopen')
        assert chip_text(page) == REPO_NAME + ' main · New worktree'
        reopen_sheet(page)
        assert page.locator('#spawn-worktree-note').count() == 1
        wait_until(page, RESELECT_NOTE)
        assert page.locator('#spawn-review-button').is_disabled()
        assert page.locator('#spawn-task').input_value() == 'Keep this task through reopen'
        assert chip_text(page) == REPO_NAME + ' direct'
        assert len([1 for operation, _ in state['calls'] if operation == 'spawn']) == 0


@pytest.mark.parametrize('choice', ['direct', 'new', 'join'])
def test_choosing_direct_new_or_join_clears_reselect_prompt_and_launches(browser, choice):
    with spawn_page(browser, (390, 844), 'dark') as (page, state):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        page.locator('#spawn-worktree-new').click()
        wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                         "!document.getElementById('spawn-worktree-panel').hidden")
        commit_picker(page)
        reopen_sheet(page)
        wait_until(page, RESELECT_NOTE)
        open_picker(page)
        if choice == 'direct':
            page.locator('#spawn-worktree-panel .tree-direct').click()
        elif choice == 'new':
            page.locator('#spawn-worktree-new').click()
        else:
            page.locator('#spawn-worktree-join').click()
            page.locator('#spawn-worktree-panel .tree-row').filter(has_text='Active work').click()
        commit_picker(page)
        wait_until(page, "document.getElementById('spawn-worktree-note').hidden")
        fill_task(page)
        assert page.locator('#spawn-review-button').is_enabled()
        posted = launch_and_read(page, state)
        if choice == 'direct':
            assert posted['directory'] == 0 and 'checkout' not in posted
        elif choice == 'new':
            assert posted['checkout']['mode'] == 'create'
            assert posted['checkout']['branch'] == 'main'
        else:
            assert posted['checkout']['mode'] == 'use'
            assert posted['checkout']['branch'] == 'feature'
            assert posted['checkout']['owners'] == ['FixtureAgent:r1']


def test_catalog_expired_edit_also_blocks_until_worktree_is_reselected(browser):
    with spawn_page(browser, (390, 844), 'dark') as (page, state):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        page.locator('#spawn-worktree-new').click()
        wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                         "!document.getElementById('spawn-worktree-panel').hidden")
        commit_picker(page)
        fill_task(page)
        calls = {'n': 0}

        def intercept(route):
            if route.request.method == 'POST' and route.request.url.endswith('/view/spawn') and calls['n'] == 0:
                calls['n'] += 1
                route.fulfill(status=400, content_type='application/json',
                              body='{"error":"catalog_expired"}')
            else:
                route.continue_()
        page.route('**/view/spawn', intercept)
        page.locator('#spawn-review-button').click()
        wait_until(page, "document.querySelector('#spawn-result').innerText.includes('Edit')")
        page.locator('#spawn-result button').first.click()
        wait_until(page, "!document.getElementById('spawn-editor').hidden")
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        wait_until(page, RESELECT_NOTE)
        assert page.locator('#spawn-review-button').is_disabled()
        open_picker(page)
        page.locator('#spawn-worktree-panel .tree-direct').click()
        commit_picker(page)
        wait_until(page, "document.getElementById('spawn-worktree-note').hidden")
        assert page.locator('#spawn-review-button').is_enabled()
        posted = launch_and_read(page, state)
        assert posted['directory'] == 0 and 'checkout' not in posted


def test_direct_only_user_gets_no_reselect_prompt_after_reopen(browser):
    with spawn_page(browser, (390, 844), 'dark') as (page, state):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        fill_task(page)
        reopen_sheet(page)
        assert page.locator('#spawn-worktree-note').is_hidden()
        assert page.locator('#spawn-review-button').is_enabled()
        posted = launch_and_read(page, state)
        assert posted['directory'] == 0 and 'checkout' not in posted


def test_reselect_prompt_is_shown_in_demo_mode(browser):
    with spawn_page(browser, (390, 844), 'dark') as (page, _):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        page.locator('#spawn-worktree-new').click()
        wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                         "!document.getElementById('spawn-worktree-panel').hidden")
        commit_picker(page)
        reopen_sheet(page)
        wait_until(page, RESELECT_NOTE)
        page.evaluate("document.documentElement.dataset.demo='on'")
        wait_until(page, RESELECT_NOTE)
        assert page.locator('#spawn-worktree-note').inner_text().strip() == 'Choose the worktree again to launch.'
        page.evaluate("document.documentElement.dataset.demo='off'")
        wait_until(page, RESELECT_NOTE)


def test_refetched_create_false_from_closed_new_keeps_browse_and_blocks_until_choice(browser):
    reason = 'Worktree folder is not writable.'
    with spawn_page(browser, (390, 844), 'dark', create=True) as (page, state):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        wait_calls(state, 'worktrees=1')
        set_listing_create(state, False, reason)
        page.locator('#spawn-worktree-new').click()
        wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                         "!document.getElementById('spawn-worktree-panel').hidden")
        wait_until(page, "document.getElementById('spawn-worktree-new').disabled && "
                         "!document.getElementById('spawn-worktree-create-reason').hidden")
        assert page.locator('#spawn-worktree-create-reason').inner_text().strip() == reason
        assert page.locator('#spawn-worktree-new').get_attribute('aria-pressed') == 'false'
        assert page.locator('#spawn-worktree-join').get_attribute('aria-pressed') == 'false'
        panel = page.evaluate("""() => {
          const p = document.querySelector('#spawn-worktree-panel');
          const inner = p.closest('.spawn-folder-inner').getBoundingClientRect();
          const search = p.querySelector('.tree-search').getBoundingClientRect();
          const list = p.querySelector('.tree-list').getBoundingClientRect();
          const direct = p.querySelector('.tree-direct').getBoundingClientRect();
          const use = document.getElementById('spawn-folder-use');
          return {
            search: [search.top, search.bottom], list: [list.top, list.bottom],
            direct: [direct.top, direct.bottom], inner: [inner.top, inner.bottom],
            createSections: p.querySelectorAll('.tree-create').length,
            baseSelects: p.querySelectorAll('#spawn-tree-base').length,
            useDisabled: use.disabled, useLabel: use.innerText.trim(),
          };
        }""")
        assert panel['search'][0] >= panel['inner'][0] - .5
        assert panel['search'][1] <= panel['inner'][1] + .5
        assert panel['list'][1] <= panel['inner'][1] + .5
        assert panel['direct'][0] >= panel['inner'][0] - .5
        assert panel['direct'][1] <= panel['inner'][1] + .5
        assert panel['createSections'] == 0 and panel['baseSelects'] == 0
        assert panel['useDisabled'] is True
        assert 'Create worktree' not in panel['useLabel']
        assert panel['useLabel'] == 'Choose a worktree'
        fill_task(page)
        assert len([1 for operation, _ in state['calls'] if operation == 'spawn']) == 0
        page.locator('#spawn-worktree-panel .tree-direct').click()
        wait_until(page, "!document.getElementById('spawn-folder-use').disabled && "
                         "document.getElementById('spawn-folder-use').textContent.includes('Use this directory')")
        commit_picker(page)
        assert chip_text(page) == REPO_NAME + ' direct'
        posted = launch_and_read(page, state)
        assert posted['directory'] == 0 and 'checkout' not in posted


def test_refetched_create_false_clears_stale_create_when_new_reopens_picker(browser):
    reason = 'Worktree folder is not writable.'
    with spawn_page(browser, (390, 844), 'dark', create=True) as (page, state):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        page.locator('#spawn-worktree-new').click()
        wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                         "!document.getElementById('spawn-worktree-panel').hidden")
        commit_picker(page)
        assert 'New worktree' in chip_text(page)
        fill_task(page)
        set_listing_create(state, False, reason)
        page.locator('#spawn-worktree-new').click()
        wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                         "!document.getElementById('spawn-worktree-panel').hidden")
        wait_until(page, "document.getElementById('spawn-worktree-new').disabled && "
                         "!document.getElementById('spawn-worktree-create-reason').hidden")
        wait_until(page, RESELECT_NOTE)
        assert page.locator('#spawn-worktree-create-reason').inner_text().strip() == reason
        assert page.locator('#spawn-worktree-new').get_attribute('aria-pressed') == 'false'
        assert chip_text(page) == REPO_NAME + ' direct'
        assert page.locator('#spawn-folder-use').is_disabled()
        assert 'Create worktree' not in commit_label(page)
        assert page.locator('#spawn-worktree-panel .tree-create').count() == 0
        assert page.locator('#spawn-worktree-panel .tree-search').is_visible()
        assert page.locator('#spawn-worktree-panel .tree-list').is_visible()
        assert page.locator('#spawn-worktree-panel .tree-direct').is_visible()
        assert len([1 for operation, _ in state['calls'] if operation == 'spawn']) == 0
        page.locator('#spawn-worktree-panel .tree-direct').click()
        wait_until(page, "!document.getElementById('spawn-folder-use').disabled && "
                         "document.getElementById('spawn-folder-use').textContent.includes('Use this directory')")
        commit_picker(page)
        wait_until(page, "document.getElementById('spawn-worktree-note').hidden")
        assert chip_text(page) == REPO_NAME + ' direct'
        posted = launch_and_read(page, state)
        assert posted['directory'] == 0 and 'checkout' not in posted


def test_refetched_create_false_after_new_then_reopen_sheet_blocks_stale_create(browser):
    reason = 'Worktree folder is not writable.'
    with spawn_page(browser, (390, 844), 'dark', create=True) as (page, state):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        page.locator('#spawn-worktree-new').click()
        wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                         "!document.getElementById('spawn-worktree-panel').hidden")
        commit_picker(page)
        fill_task(page)
        set_listing_create(state, False, reason)
        reopen_sheet(page)
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden && "
                         "document.getElementById('spawn-worktree-new').disabled && "
                         "!document.getElementById('spawn-worktree-create-reason').hidden")
        wait_until(page, RESELECT_NOTE)
        assert page.locator('#spawn-worktree-create-reason').inner_text().strip() == reason
        assert page.locator('#spawn-worktree-new').get_attribute('aria-pressed') == 'false'
        assert chip_text(page) == REPO_NAME + ' direct'
        assert page.locator('#spawn-review-button').is_disabled()
        open_picker(page)
        wait_until(page, "document.getElementById('spawn-worktree-new').disabled && "
                         "!document.getElementById('spawn-worktree-create-reason').hidden")
        assert page.locator('#spawn-worktree-panel .tree-search').is_visible()
        assert page.locator('#spawn-worktree-panel .tree-list').is_visible()
        assert page.locator('#spawn-worktree-panel .tree-direct').is_visible()
        assert page.locator('#spawn-worktree-panel .tree-create').count() == 0
        assert commit_label(page) == 'Use this directory'
        assert len([1 for operation, _ in state['calls'] if operation == 'spawn']) == 0
        page.locator('#spawn-worktree-panel .tree-direct').click()
        wait_until(page, "!document.getElementById('spawn-folder-use').disabled && "
                         "document.getElementById('spawn-folder-use').textContent.includes('Use this directory')")
        commit_picker(page)
        wait_until(page, "document.getElementById('spawn-worktree-note').hidden")
        posted = launch_and_read(page, state)
        assert posted['directory'] == 0 and 'checkout' not in posted


def test_refetched_create_true_reenables_new_worktree(browser):
    reason = 'Worktree folder is not writable.'
    with spawn_page(browser, (390, 844), 'dark', create=False, create_reason=reason) as (page, state):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        wait_until(page, "document.getElementById('spawn-worktree-new').disabled && "
                         "!document.getElementById('spawn-worktree-create-reason').hidden")
        set_listing_create(state, True)
        open_picker(page)
        wait_until(page, "!document.getElementById('spawn-worktree-new').disabled && "
                         "document.getElementById('spawn-worktree-create-reason').hidden")
        assert page.locator('#spawn-worktree-create-reason').is_hidden()
        page.locator('#spawn-worktree-new').click()
        wait_until(page, "document.getElementById('spawn-worktree-new').getAttribute('aria-pressed') === 'true' && "
                         "!!document.getElementById('spawn-tree-base') && "
                         "document.querySelector('#spawn-worktree-panel .tree-search').hidden")
        assert page.locator('#spawn-folder-use').is_enabled()
        assert 'Create worktree' in commit_label(page)
        commit_picker(page)
        fill_task(page)
        posted = launch_and_read(page, state)
        assert posted['checkout']['mode'] == 'create'
        assert posted['checkout']['branch'] == 'main'


def test_refetch_pending_keeps_previous_create_state_until_response(browser):
    reason = 'Worktree folder is not writable.'
    with spawn_page(browser, (390, 844), 'dark', create=True) as (page, state):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        wait_calls(state, 'worktrees=1')
        delay_tree_fetches(page)
        set_listing_create(state, False, reason)
        page.locator('#spawn-worktree-new').click()
        wait_until(page, "window.__heldTreeFetches?.length === 1")
        page.wait_for_timeout(120)
        assert page.locator('#spawn-worktree-new').is_enabled()
        assert page.locator('#spawn-worktree-new').get_attribute('aria-pressed') == 'true'
        assert page.locator('#spawn-worktree-create-reason').is_hidden()
        release_tree_fetches(page)
        wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                         "!document.getElementById('spawn-worktree-panel').hidden && "
                         "document.getElementById('spawn-worktree-new').disabled && "
                         "!document.getElementById('spawn-worktree-create-reason').hidden")
        assert page.locator('#spawn-worktree-create-reason').inner_text().strip() == reason
        assert page.locator('#spawn-worktree-new').get_attribute('aria-pressed') == 'false'
        assert page.locator('#spawn-worktree-panel .tree-search').is_visible()
        assert page.locator('#spawn-worktree-panel .tree-list').is_visible()
        assert page.locator('#spawn-worktree-panel .tree-direct').is_visible()
        assert page.locator('#spawn-folder-use').is_disabled()
        assert 'Create worktree' not in commit_label(page)


@pytest.mark.parametrize('recovery', ['direct', 'join'])
def test_lost_create_selection_blocks_launch_until_explicit_reselection(browser, recovery):
    reason = 'Worktree folder is not writable.'
    with spawn_page(browser, (390, 780), 'dark', create=True) as (page, state):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        page.locator('#spawn-worktree-new').click()
        wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                         "!document.getElementById('spawn-worktree-panel').hidden")
        commit_picker(page)
        assert 'New worktree' in chip_text(page)
        fill_task(page)
        wait_until(page, "!document.getElementById('spawn-review-button').disabled")
        set_listing_create(state, False, reason)
        page.locator('#spawn-folder-chip').click()
        wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                         "!document.getElementById('spawn-worktree-panel').hidden && "
                         "document.getElementById('spawn-worktree-new').disabled && "
                         "!document.getElementById('spawn-worktree-create-reason').hidden")
        wait_until(page, RESELECT_NOTE)
        page.locator('#spawn-folder-chip').click()
        wait_until(page, "document.getElementById('spawn-folder-picker').inert")
        assert chip_text(page) == REPO_NAME + ' direct'
        wait_until(page, RESELECT_NOTE)
        assert page.locator('#spawn-worktree-note').inner_text().strip() == \
            'Choose the worktree again to launch.'
        wait_until(page, "document.getElementById('spawn-review-button').disabled")
        assert len([1 for operation, _ in state['calls'] if operation == 'spawn']) == 0
        page.evaluate("""() => {
          const button = document.getElementById('spawn-review-button');
          button.disabled = false;
          document.getElementById('spawn-editor').requestSubmit(button);
        }""")
        page.wait_for_timeout(300)
        assert len([1 for operation, _ in state['calls'] if operation == 'spawn']) == 0
        wait_until(page, RESELECT_NOTE)
        page.locator('#spawn-folder-chip').click()
        wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                         "!document.getElementById('spawn-worktree-panel').hidden")
        if recovery == 'direct':
            page.locator('#spawn-worktree-panel .tree-direct').click()
            wait_until(page, "!document.getElementById('spawn-folder-use').disabled && "
                             "document.getElementById('spawn-folder-use').textContent.includes('Use this directory')")
        else:
            page.locator('#spawn-worktree-panel .tree-row').filter(has_text='Active work').click()
            wait_until(page, "!document.getElementById('spawn-folder-use').disabled && "
                             "document.getElementById('spawn-folder-use').textContent.includes('Join')")
        commit_picker(page)
        wait_until(page, "document.getElementById('spawn-worktree-note').hidden")
        wait_until(page, "!document.getElementById('spawn-review-button').disabled")
        posted = launch_and_read(page, state)
        if recovery == 'direct':
            assert posted['directory'] == 0 and 'checkout' not in posted
        else:
            assert posted['directory'] == 2
            assert posted['checkout']['mode'] == 'use'
            assert posted['checkout']['branch'] == 'feature'
            assert posted['checkout']['owners'] == ['FixtureAgent:r1']


@pytest.mark.parametrize('mode', ['new', 'join'])
@pytest.mark.parametrize('machine_list', ['empty', 'present'])
def test_previous_ready_redraw_does_not_clear_reselect_after_peer_snapshot_arrives_first(browser, mode, machine_list):
    with spawn_page(browser, (390, 844), 'dark', wait_machines=False, hold_peer=True) as (page, state):
        if machine_list == 'empty':
            state['peer_snapshot'] = dict(configured=True, version=1, machines=[], agents=[], messages=[])
        # First launch succeeds while the peer snapshot is still delayed.
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        fill_task(page)
        page.locator('#spawn-review-button').click()
        wait_until(page, "document.getElementById('spawn-notice').textContent.includes('is ready')")
        page.locator('#spawn-result button:last-child').click()
        wait_until(page, "!document.getElementById('spawn-sheet').open")
        # Choose a worktree, then close without launching.
        page.evaluate("document.querySelector('#mobile-new-agent').click()")
        wait_until(page, "document.getElementById('spawn-sheet').open && "
                         "!document.getElementById('spawn-editor').hidden && "
                         "!document.getElementById('spawn-worktree-toggle').hidden")
        if mode == 'new':
            page.locator('#spawn-worktree-new').click()
            wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                             "!document.getElementById('spawn-worktree-panel').hidden")
            commit_picker(page)
        else:
            page.locator('#spawn-worktree-join').click()
            wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                             "!document.getElementById('spawn-worktree-panel').hidden")
            page.locator('#spawn-worktree-panel .tree-row').filter(has_text='Active work').click()
            commit_picker(page)
        page.locator('#spawn-task').fill('Keep this task after reopen')
        page.locator('#spawn-close').click()
        wait_until(page, "!document.getElementById('spawn-sheet').open")
        # Reopen: hold the catalog so the peer snapshot resolves first.
        page.evaluate("window.__fetchHold.catalog = true")
        page.evaluate("document.querySelector('#mobile-new-agent').click()")
        wait_until(page, "document.getElementById('spawn-sheet').open && "
                         "!document.getElementById('spawn-result').hidden && "
                         "document.getElementById('spawn-notice').textContent.includes('Loading launch options')")
        release_fetch_queue(page, 'peer')
        page.wait_for_timeout(300)
        assert 'Loading launch options' in page.locator('#spawn-notice').inner_text()
        release_fetch_queue(page, 'catalog')
        wait_until(page, "!document.getElementById('spawn-editor').hidden")
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        wait_until(page, RESELECT_NOTE)
        assert page.locator('#spawn-review-button').is_disabled()
        assert page.locator('#spawn-task').input_value() == 'Keep this task after reopen'


def test_result_redraws_machine_name_when_snapshot_arrives(browser):
    with spawn_page(browser, (390, 844), 'dark', wait_machines=False, hold_peer=True) as (page, _):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        fill_task(page)
        page.locator('#spawn-review-button').click()
        wait_until(page, "document.getElementById('spawn-notice').textContent.includes('is ready')")
        release_fetch_queue(page, 'peer')
        wait_until(page, "document.getElementById('spawn-notice').textContent === "
                         "'FixtureCurie is ready on Alpha.'")
        assert page.locator('#spawn-result button:last-child').inner_text() == 'Done'


def test_after_successful_launch_next_sheet_has_no_reselect_prompt_and_launches_direct(browser):
    with spawn_page(browser, (390, 844), 'dark') as (page, state):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        page.locator('#spawn-worktree-new').click()
        wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                         "!document.getElementById('spawn-worktree-panel').hidden")
        commit_picker(page)
        fill_task(page)
        page.locator('#spawn-review-button').click()
        wait_until(page, "document.getElementById('spawn-notice').textContent.includes('is ready')")
        page.locator('#spawn-result button:last-child').click()
        wait_until(page, "!document.getElementById('spawn-sheet').open")
        page.evaluate("document.querySelector('#mobile-new-agent').click()")
        wait_until(page, "document.getElementById('spawn-sheet').open && "
                         "!document.getElementById('spawn-editor').hidden && "
                         "!document.getElementById('spawn-worktree-toggle').hidden")
        assert page.locator('#spawn-worktree-note').is_hidden()
        assert chip_text(page) == REPO_NAME + ' direct'
        fill_task(page)
        assert page.locator('#spawn-review-button').is_enabled()
        page.locator('#spawn-review-button').click()
        wait_until(page, "document.getElementById('spawn-notice').textContent.includes('is ready')")
        posted = [body for operation, body in state['calls'] if operation == 'spawn']
        assert len(posted) == 2
        assert posted[-1]['directory'] == 0 and 'checkout' not in posted[-1]


@pytest.mark.parametrize('direction', ['join-to-new', 'new-to-join'])
def test_toggle_pressed_before_worktree_listing_arrives_wins(browser, direction):
    with spawn_page(browser, (390, 844), 'dark') as (page, state):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        if direction == 'join-to-new':
            page.locator('#spawn-worktree-join').click()
            wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                             "!document.getElementById('spawn-worktree-panel').hidden")
            page.locator('#spawn-worktree-panel .tree-row').filter(has_text='Active work').click()
            commit_picker(page)
        else:
            page.locator('#spawn-worktree-new').click()
            wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                             "!document.getElementById('spawn-worktree-panel').hidden")
            commit_picker(page)
        delay_tree_fetches(page)
        page.locator('#spawn-folder-chip').click()
        wait_until(page, "!document.getElementById('spawn-folder-picker').inert && "
                         "window.__heldTreeFetches.length > 0")
        if direction == 'join-to-new':
            page.locator('#spawn-worktree-new').click()
            assert page.locator('#spawn-worktree-new').get_attribute('aria-pressed') == 'true'
        else:
            page.locator('#spawn-worktree-join').click()
            assert page.locator('#spawn-worktree-join').get_attribute('aria-pressed') == 'true'
        release_tree_fetches(page)
        wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                         "!document.getElementById('spawn-worktree-panel').hidden")
        page.wait_for_timeout(250)
        if direction == 'join-to-new':
            assert page.locator('#spawn-worktree-new').get_attribute('aria-pressed') == 'true'
            assert page.locator('#spawn-worktree-join').get_attribute('aria-pressed') == 'false'
            assert page.locator('#spawn-worktree-panel .tree-direct').get_attribute('aria-pressed') == 'false'
            assert commit_label(page) == 'Create worktree'
            commit_picker(page)
            fill_task(page)
            posted = launch_and_read(page, state)
            assert posted['checkout']['mode'] == 'create'
            assert posted['checkout']['branch'] == 'main'
        else:
            assert page.locator('#spawn-worktree-join').get_attribute('aria-pressed') == 'true'
            assert page.locator('#spawn-worktree-new').get_attribute('aria-pressed') == 'false'
            assert page.locator('#spawn-worktree-panel .tree-direct').get_attribute('aria-pressed') == 'false'
            assert commit_label(page) == 'Choose a worktree'
            assert page.locator('#spawn-folder-use').is_disabled()
            page.locator('#spawn-worktree-panel .tree-row').filter(has_text='Active work').click()
            wait_until(page, "document.getElementById('spawn-folder-use').textContent.includes('Join') && "
                             "!document.getElementById('spawn-folder-use').disabled")
            commit_picker(page)
            fill_task(page)
            posted = launch_and_read(page, state)
            assert posted['checkout']['mode'] == 'use'
            assert posted['checkout']['branch'] == 'feature'


def test_direct_after_join_uses_the_viewed_worktree_folder_name_and_shows_occupants(browser):
    with spawn_page(browser, (390, 844), 'dark') as (page, state):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        page.locator('#spawn-worktree-join').click()
        wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                         "!document.getElementById('spawn-worktree-panel').hidden")
        page.locator('#spawn-worktree-panel .tree-row').filter(has_text='Active work').click()
        commit_picker(page)
        open_picker(page)
        direct_row = page.locator('#spawn-worktree-panel .tree-direct')
        direct_text = ' '.join(direct_row.inner_text().split())
        assert 'Use this directory' in direct_text
        assert 'In use' in direct_text and 'FixtureAgent' in direct_text
        direct_row.click()
        wait_until(page, "document.getElementById('spawn-folder-use').textContent.includes('Use this directory')")
        commit_picker(page)
        assert chip_text(page) == 'feature direct'
        title = page.locator('#spawn-folder-chip').get_attribute('title')
        aria = page.locator('#spawn-folder-chip').get_attribute('aria-label')
        assert 'feature' in title and 'orrery-telemetry' not in title
        assert 'feature' in aria and 'orrery-telemetry' not in aria
        fill_task(page)
        posted = launch_and_read(page, state)
        assert posted['directory'] == 2
        assert 'checkout' not in posted


def test_direct_row_occupant_names_are_hidden_in_demo_mode(browser):
    with spawn_page(browser, (390, 844), 'dark') as (page, _):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        page.locator('#spawn-worktree-join').click()
        wait_until(page, "!!document.querySelector('#spawn-worktree-panel .launch-trees.compact') && "
                         "!document.getElementById('spawn-worktree-panel').hidden")
        page.locator('#spawn-worktree-panel .tree-row').filter(has_text='Active work').click()
        commit_picker(page)
        open_picker(page)
        direct_row = page.locator('#spawn-worktree-panel .tree-direct')
        assert 'FixtureAgent' in direct_row.inner_text()
        page.evaluate("document.documentElement.dataset.demo='on'")
        wait_until(page, "!document.querySelector('#spawn-worktree-panel .tree-direct').innerText.includes('FixtureAgent') && "
                         "!document.querySelector('#spawn-worktree-panel .tree-direct').innerText.includes('In use')")
        page.evaluate("document.documentElement.dataset.demo='off'")
        wait_until(page, "document.querySelector('#spawn-worktree-panel .tree-direct').innerText.includes('FixtureAgent')")


def test_git_picker_escape_closes_picker_before_sheet(browser):
    with spawn_page(browser, (390, 844), 'dark') as (page, _):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        open_picker(page)
        page.keyboard.press('Escape')
        wait_until(page, "document.getElementById('spawn-folder-picker').inert && "
                         "document.getElementById('spawn-folder-chip').getAttribute('aria-expanded')==='false'")
        assert page.locator('#spawn-sheet').evaluate('el => el.open') is True


def intersects(first, second):
    return (first['left'] < second['right'] - .5 and first['right'] > second['left'] + .5
            and first['top'] < second['bottom'] - .5 and first['bottom'] > second['top'] + .5)


def compact_snapshot(page):
    return page.evaluate("""() => {
        const box = id => {
            const el = document.getElementById(id);
            if (!el) return null;
            const r = el.getBoundingClientRect();
            return {left: r.left, top: r.top, right: r.right, bottom: r.bottom,
                    width: r.width, height: r.height,
                    hidden: el.hidden || getComputedStyle(el).display === 'none'};
        };
        const viewport = window.visualViewport;
        return {
            boxes: {
                close: box('spawn-close'), task: box('spawn-task'), mic: box('spawn-mic'),
                chip: box('spawn-folder-chip'), toggle: box('spawn-worktree-toggle'),
                rail: box('rail-machine'), menu: box('spawn-machines'),
                sheet: box('spawn-sheet'),
            },
            viewport: {left: viewport?.offsetLeft ?? 0, top: viewport?.offsetTop ?? 0,
                       width: viewport?.width ?? innerWidth, height: viewport?.height ?? innerHeight},
            open: document.getElementById('spawn-machines').matches(':popover-open'),
            menuVisibility: getComputedStyle(document.getElementById('spawn-machines')).visibility,
            taskFocused: document.activeElement?.id === 'spawn-task',
            toggleText: document.getElementById('spawn-worktree-toggle').innerText,
        };
    }""")


@pytest.mark.parametrize('size, theme, keyboard', COMPACT_CASES)
def test_compact_keyboard_fit_has_no_overlap_with_close_machines_or_task(browser, size, theme, keyboard):
    with spawn_page(browser, size, theme) as (page, _):
        wait_until(page, "!document.getElementById('spawn-worktree-toggle').hidden")
        page.locator('#spawn-task').focus()
        if keyboard:
            page.evaluate("window.__setVisualViewport({height: 520, offsetTop: 0}, 'resize')")
            settle(page)
        snapshot = compact_snapshot(page)
        boxes, viewport = snapshot['boxes'], snapshot['viewport']
        assert snapshot['taskFocused'] is True
        assert snapshot['toggleText'].replace('\\n', ' ').split() == ['New', 'worktree', 'Join']
        assert boxes['toggle']['hidden'] is False
        assert boxes['close']['width'] >= 44 and boxes['close']['height'] >= 44
        assert boxes['toggle']['height'] >= 44 and boxes['chip']['height'] >= 44
        # Composer controls stack cleanly under the fixed close row.
        assert boxes['close']['bottom'] <= boxes['chip']['top'] - .5
        assert boxes['close']['bottom'] <= boxes['toggle']['top'] - .5
        assert not intersects(boxes['close'], boxes['task'])
        assert not intersects(boxes['close'], boxes['mic'])
        assert not intersects(boxes['close'], boxes['chip'])
        assert not intersects(boxes['close'], boxes['toggle'])
        assert boxes['chip']['bottom'] <= boxes['toggle']['top'] + .5
        assert boxes['toggle']['bottom'] <= boxes['task']['top'] + .5
        assert not intersects(boxes['chip'], boxes['toggle'])
        assert not intersects(boxes['chip'], boxes['task'])
        assert not intersects(boxes['toggle'], boxes['task'])
        assert boxes['sheet']['left'] >= -1 and boxes['sheet']['right'] <= viewport['width'] + 1
        assert boxes['task']['bottom'] <= viewport['top'] + viewport['height'] + .5
        assert boxes['task']['top'] >= viewport['top'] - .5
        # The machine popover from the base layout still anchors above its rail
        # button and never covers the compact composer or its task.
        page.locator('#rail-machine').click()
        wait_until(page, "document.getElementById('spawn-machines').matches(':popover-open')")
        settle(page)
        popover = compact_snapshot(page)
        menu, rail = popover['boxes']['menu'], popover['boxes']['rail']
        assert popover['open'] is True and popover['menuVisibility'] != 'hidden'
        assert menu['left'] >= viewport['left'] + 7.5
        assert menu['right'] <= viewport['left'] + viewport['width'] - 7.5
        assert menu['top'] >= viewport['top'] + 7.5
        assert menu['bottom'] <= viewport['top'] + viewport['height'] - 7.5
        assert 0 <= rail['top'] - menu['bottom'] <= 12
        assert not intersects(menu, popover['boxes']['task'])
        assert not intersects(menu, popover['boxes']['toggle'])
        assert not intersects(menu, popover['boxes']['chip'])
