"""Option A Worktrees search: folded header toggle and expanded inset."""
from contextlib import contextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import threading

import pytest

ROOT = Path(__file__).resolve().parent.parent
DASHBOARD = ROOT / "dashboard"

FIXTURE = r"""
const now = Math.floor(Date.now()/1000);
const aId = 'a'.repeat(32), bId = 'b'.repeat(32);
const point = (oid, parents, extra = {}) => ({oid, parents, title: '', at: now, ...extra});
const graphFor = repoId => repoId === aId ? {
  shallow: false, page: aId, base: 'main', root: 'base', dag: [
    point('base', [], {checkouts: [{id: 't-main', branch: 'main', title: '', revision: 'r0', agents: [], dirty: false}]}),
    point('tidy', ['base'], {checkouts: [{id: 't-tidy', branch: 'chore/tidy-history', title: '', revision: 'r1', agents: [], dirty: false}]}),
    point('timeline', ['base'], {checkouts: [{id: 't-timeline', branch: 'fix/timeline-gutter', title: '', revision: 'r2', agents: [], dirty: false}]}),
    point('search', ['timeline'], {refs: ['feat/worktree-search'], state: 'OPEN', pr: 482,
      checkouts: [{id: 't-search', branch: 'feat/worktree-search', title: '', revision: 'r3', agents: [], dirty: false}]})
  ]
} : {
  shallow: false, page: bId, base: 'main', root: 'b-base', dag: [
    point('b-base', [], {checkouts: [{id: 'b-main', branch: 'main', title: '', revision: 'r0', agents: [], dirty: false}]}),
    point('b-pane', ['b-base'], {checkouts: [{id: 'b-pane', branch: 'feat/reader-pane', title: '', revision: 'r1', agents: [], dirty: false}]})
  ]
};
const local = {v: 2, can_edit: true, revision: 'rev-1', repos: [
  {id: aId, repoKey: '1'.repeat(64), name: 'orrery-telemetry', dag: aId, trees: []},
  {id: bId, repoKey: '2'.repeat(64), name: 'orrery', dag: bId, trees: []}
]};
const remote = {v: 2, revision: 'peer-1', repos: [], activities: [], status: {}};
const original = window.fetch.bind(window);
window.fetch = async (url, opts) => {
  const u = String(url);
  if (u.startsWith('/api/custom-portraits')) return Response.json({});
  if (u.startsWith('/api/worktrees')) {
    if (u.endsWith('/revision')) return Response.json({v: 2, revision: 'rev-1'});
    if (u.endsWith('/peers')) return Response.json(remote);
    if (u.includes('/history?')) {
      const repo = new URL(u, location.href).searchParams.get('repo');
      return Response.json(graphFor(repo));
    }
    if (u.includes('/inventory')) return Response.json({repos: []});
    if (u.includes('/detail')) return Response.json({agents: []});
    return Response.json(local);
  }
  return original(url, opts);
};
"""

METRICS = r"""() => {
  const q = s => document.querySelector(s);
  const rect = el => {
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return {left: r.left, top: r.top, right: r.right, bottom: r.bottom, width: r.width, height: r.height};
  };
  const header = q('.wh-header'), toggle = q('.wt-search-toggle'), filter = q('.wh-filter');
  const wrap = q('.wh-filter-wrap'), chevron = q('.wh-chevron'), find = q('.wt-find');
  const input = q('.wt-search'), clear = q('.wt-search-clear'), heading = q('.wh-header h3');
  const view = q('.wt-view'), ctx = document.createElement('canvas').getContext('2d');
  ctx.font = getComputedStyle(filter).font;
  const textWidth = ctx.measureText(filter.options[filter.selectedIndex].textContent).width;
  const pills = [...document.querySelectorAll('.wh-pill')];
  return {
    header: rect(header), heading: rect(heading), toggle: rect(toggle), filter: rect(filter),
    wrap: rect(wrap), chevron: rect(chevron), find: rect(find), input: rect(input), clear: rect(clear),
    findHidden: find.hidden || getComputedStyle(find).display === 'none',
    inputHidden: input.getClientRects().length === 0,
    ariaExpanded: toggle.getAttribute('aria-expanded'),
    ariaLabel: toggle.getAttribute('aria-label'),
    controls: toggle.getAttribute('aria-controls'), findId: find.id,
    selectValue: filter.selectedOptions[0].textContent, textWidth,
    pillCount: pills.length, visiblePills: pills.filter(p => p.getClientRects().length).length,
    focusedSearch: document.activeElement === input,
    focusedToggle: document.activeElement === toggle,
    theme: document.documentElement.dataset.colorTheme,
    colorScheme: getComputedStyle(view).colorScheme,
    viewOverflow: view.scrollWidth - view.clientWidth,
    pageOverflow: document.documentElement.scrollWidth - innerWidth
  };
}"""


class _Quiet(SimpleHTTPRequestHandler):
    def log_message(self, _format, *_args):
        return


@pytest.fixture(scope="module")
def origin():
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(_Quiet, directory=str(DASHBOARD)))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _browser_executable():
    exe = os.environ.get("ORRERY_TEST_BROWSER_BIN") or shutil.which("chromium") or shutil.which("google-chrome")
    if exe:
        return exe
    home = Path.home()
    for cache in (home / ".cache/ms-playwright", home / "Library/Caches/ms-playwright"):
        for pattern in ("chromium-*/chrome-linux*/chrome", "chromium_headless_shell-*/chrome-headless-shell-*/chrome-headless-shell"):
            matches = sorted(cache.glob(pattern))
            if matches:
                return str(matches[-1])
    return None


@pytest.fixture(scope="module")
def browser():
    playwright = pytest.importorskip("playwright.sync_api")
    exe = _browser_executable()
    if not exe:
        pytest.skip("no Chromium executable available for Playwright")
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch(headless=True, executable_path=exe,
                                    args=["--use-mock-keychain", "--password-store=basic"])
        try:
            yield browser
        finally:
            browser.close()


@contextmanager
def open_worktrees(browser, origin, width, height, theme):
    context = browser.new_context(viewport={"width": width, "height": height},
                                  device_scale_factor=1, color_scheme=theme)
    context.add_init_script(
        "try{localStorage.setItem('agentdash.colorTheme'," + json.dumps(theme) + ")}catch{};\n" + FIXTURE)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    try:
        page.goto(origin + "/worktrees.html", wait_until="load")
        page.evaluate("theme => { document.documentElement.dataset.colorTheme = theme }", theme)
        page.wait_for_selector(".wd-row")
        page.wait_for_function(
            "() => !!document.querySelector('.wh-header') && "
            "!document.querySelector('.wh-header').innerText.includes('Syncing')")
        yield page, errors
    finally:
        context.close()


@pytest.mark.parametrize("width,height,theme", [
    (390, 844, "dark"), (390, 844, "light"), (1180, 820, "dark"),
    (1440, 900, "dark"), (1440, 900, "light"),
])
def test_folded_header_expanded_search_and_filtering(browser, origin, width, height, theme):
    with open_worktrees(browser, origin, width, height, theme) as (page, errors):
        folded = page.evaluate(METRICS)
        assert folded["theme"] == theme and folded["colorScheme"] == theme
        assert folded["ariaLabel"] == "Search worktrees"
        assert folded["ariaExpanded"] == "false"
        assert folded["controls"] == folded["findId"] and folded["findId"]
        assert folded["findHidden"] and folded["inputHidden"]
        assert folded["toggle"]["width"] >= 44 and folded["toggle"]["height"] >= 44
        assert folded["selectValue"] == "All repos"

        # One clean header row: heading, repository filter, and search icon share a line.
        centers = [folded[key]["top"] + folded[key]["height"] / 2 for key in ("heading", "filter", "toggle")]
        assert max(centers) - min(centers) <= 1.5
        assert folded["header"]["height"] <= 48
        assert abs(folded["toggle"]["right"] - folded["header"]["right"]) <= 1.5

        # The custom chevron sits tight against the selected text, not at the far end of the widest option.
        textRight = folded["filter"]["left"] + folded["textWidth"]
        assert 0 <= folded["chevron"]["left"] - textRight <= 14
        assert folded["filter"]["width"] - folded["textWidth"] <= 22
        assert abs(folded["chevron"]["left"] - (folded["wrap"]["right"] - 9)) <= 3

        assert folded["viewOverflow"] <= 1 and folded["pageOverflow"] <= 1
        assert folded["toggle"]["left"] >= 0 and folded["toggle"]["right"] <= width + 1
        assert folded["visiblePills"] == (1 if width == 390 else 2)

        initial_rows = page.locator(".wd-row").count()
        assert initial_rows >= 5

        toggle = page.locator(".wt-search-toggle")
        toggle.click()
        page.wait_for_function("() => !document.querySelector('.wt-find').hidden")
        expanded = page.evaluate(METRICS)
        assert expanded["ariaExpanded"] == "true"
        assert expanded["focusedSearch"]
        assert expanded["input"]["height"] >= 44
        assert expanded["clear"]["width"] >= 44 and expanded["clear"]["height"] >= 44
        assert expanded["find"]["top"] >= expanded["header"]["bottom"]
        assert expanded["find"]["top"] - expanded["header"]["bottom"] <= 20
        assert abs(expanded["find"]["left"] - expanded["header"]["left"]) <= 1.5
        assert abs(expanded["find"]["right"] - expanded["header"]["right"]) <= 1.5
        assert expanded["viewOverflow"] <= 1 and expanded["pageOverflow"] <= 1

        # Typing filters through the real input path; re-renders keep the input expanded and focused.
        search = page.locator(".wt-search")
        search.click()
        page.keyboard.type("timeline", delay=15)
        page.wait_for_function("() => document.querySelectorAll('.wd-row').length === 1")
        assert page.locator(".wt-find").is_visible()
        assert page.evaluate("() => document.activeElement === document.querySelector('.wt-search')")
        assert "timeline-gutter" in page.locator(".wd-row").first.inner_text()

        page.locator(".wt-search-clear").click()
        page.wait_for_function("() => document.querySelector('.wt-find').hidden")
        assert page.locator(".wd-row").count() == initial_rows
        assert page.evaluate("() => document.activeElement === document.querySelector('.wt-search-toggle')")
        assert toggle.get_attribute("aria-expanded") == "false"

        toggle.click()
        page.wait_for_function("() => !document.querySelector('.wt-find').hidden")
        search.fill("search")
        page.wait_for_function("() => document.querySelectorAll('.wd-row').length === 1")
        assert page.locator(".wt-find").is_visible()

        # Escape during IME composition must not cancel the search.
        page.evaluate("""() => {
          const input = document.querySelector('.wt-search');
          input.focus();
          input.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true, isComposing: true}));
          input.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true, keyCode: 229}));
        }""")
        assert page.input_value(".wt-search") == "search"
        assert page.locator(".wt-find").is_visible()
        assert toggle.get_attribute("aria-expanded") == "true"

        search.press("Escape")
        page.wait_for_function("() => document.querySelector('.wt-find').hidden")
        assert page.input_value(".wt-search") == ""
        assert page.locator(".wd-row").count() == initial_rows
        assert page.evaluate("() => document.activeElement === document.querySelector('.wt-search-toggle')")
        assert toggle.get_attribute("aria-expanded") == "false"
        assert not errors, errors
