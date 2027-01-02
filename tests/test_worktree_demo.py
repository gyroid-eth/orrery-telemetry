"""Verify real shared demo_mode.js / demo_mask.js over Demo-free worktrees.js & spawn_worktrees.js."""
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading
import time
import urllib.request

import pytest

from test_dashboard_help_map import _WebSocket

ROOT = Path(__file__).resolve().parents[1]
_BRIDGE_ENV = os.environ.get("ORRERY_DEMO_BRIDGE_ROOT")
BRIDGE = Path(_BRIDGE_ENV) if _BRIDGE_ENV else None

USER = "sampleowner"
HOST = "cedarhost"
WORDS = [
    "RedProject", "VaultTitle", "HiddenBranch", "HiddenFolder",
    "MaskPerson", "MaskRole", "MaskBody", "MaskSpeaker", "MaskLimit",
    "SecretTitle",
]
MASKED_ATTRIBUTES = [
    "title", "aria-label", "aria-description", "alt", "placeholder",
    "data-tip", "data-tooltip", "data-title",
]


def _start_demo_server():
    dash = ROOT / "dashboard"
    files = {
        "/demo_mask.js": (BRIDGE / "demo_mask.js", "text/javascript; charset=utf-8"),
        "/demo_mode.js": (BRIDGE / "demo_mode.js", "text/javascript; charset=utf-8"),
        "/worktrees.js": (dash / "worktrees.js", "text/javascript; charset=utf-8"),
        "/worktrees.css": (dash / "worktrees.css", "text/css; charset=utf-8"),
        "/worktrees.html": (dash / "worktrees.html", "text/html; charset=utf-8"),
        "/spawn_worktrees.js": (dash / "spawn_worktrees.js", "text/javascript; charset=utf-8"),
        "/network_node.js": (dash / "network_node.js", "text/javascript; charset=utf-8"),
        "/local_model_makers.js": (dash / "local_model_makers.js", "text/javascript; charset=utf-8"),
        "/theme_light.css": (dash / "theme_light.css", "text/css; charset=utf-8"),
    }
    now = 1798848000
    repo_id = "a" * 32
    repo_key = "f" * 64
    active = {
        "actorId": "a1", "id": "a1", "name": "MaskPerson", "state": "work",
        "revision": "r1", "role": "MaskRole", "kind": "committed", "observed": now,
        "observations": [{"kind": "committed", "at": now, "branch": "HiddenBranch"}],
        "reader": "archive1",
    }
    tree = {
        "id": repo_id, "branch": "HiddenBranch", "revision": "t1",
        "title": "VaultTitle", "source": "manual", "auto_title": "SecretTitle",
        "agents": [active], "dirty": False,
    }
    repo = {
        "id": repo_id, "repoKey": repo_key, "name": "RedProject", "dag": repo_id,
        "can_edit": True, "trees": [tree],
    }
    graph = {
        "shallow": False, "page": repo_id, "base": "HiddenBranch", "root": "cafebabe5678",
        "dag": [
            {
                "oid": "cafebabe5678", "parents": ["first", "missing"], "at": now,
                "title": "VaultTitle", "task": "VaultTitle", "branch": "HiddenBranch",
                "inspect": "insp1", "checkouts": [tree], "actors": [active],
            },
            {
                "oid": "first", "parents": ["deadbeef1234"], "at": now - 60,
                "title": "SecretTitle", "branch": "HiddenBranch",
                "actors": [{"id": "old1", "name": "MaskPerson", "kind": "visited", "reader": "archive2"}],
            },
            {
                "oid": "deadbeef1234", "parents": [], "at": now - 120,
                "title": "Older VaultTitle", "branch": "HiddenBranch",
            },
        ],
    }
    peers = {
        "v": 2, "revision": "1",
        "repos": [{"id": "rpeer", "repoKey": repo_key, "name": "RedProject",
                   "machines": [HOST], "graphs": {HOST: repo_id}}],
        "activities": [{"id": "pt1", "machine": HOST, "repo": "rpeer", "title": "VaultTitle",
                        "agents": [{"name": "MaskPerson", "state": "work", "role": "MaskRole"}]}],
    }
    peer_graph = {
        "shallow": False, "page": repo_id, "base": "HiddenBranch", "root": "cafebabe5678",
        "dag": [
            {"oid": "cafebabe5678", "parents": ["first", "missing"], "at": now,
             "title": "VaultTitle", "branch": "HiddenBranch",
             "checkouts": [{"id": "pt1", "branch": "HiddenBranch", "dirty": False,
                            "agents": [{"name": "MaskPerson", "state": "work", "role": "MaskRole"}]}]},
            {"oid": "first", "parents": ["deadbeef1234"], "at": now - 60,
             "title": "SecretTitle", "branch": "HiddenBranch"},
            {"oid": "deadbeef1234", "parents": [], "at": now - 120,
             "title": "Older VaultTitle", "branch": "HiddenBranch"},
        ],
    }
    saved = []
    folder_queries = []
    host_html = """<!doctype html><html><head><meta charset="utf-8">
<link rel="stylesheet" href="/worktrees.css">
<script>
window.OrreryDemoBootstrap = {
  on: true,
  words: %WORDS%,
  identity: {users: [%USER%], hosts: [%HOST%]}
};
</script>
<script src="/demo_mask.js"></script>
<script src="/demo_mode.js"></script>
<script src="/local_model_makers.js"></script>
<script src="/network_node.js"></script>
<script src="/worktrees.js"></script>
<script src="/spawn_worktrees.js"></script>
</head><body><div id="host"></div><div id="spawn"></div><div id="frame-slot"></div></body></html>"""
    host_html = (host_html
                 .replace("%WORDS%", json.dumps(WORDS))
                 .replace("%USER%", json.dumps(USER))
                 .replace("%HOST%", json.dumps(HOST))).encode()

    mid_html = host_html.replace(b"on: true,", b"on: false,")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def _send(self, code, data, ctype="application/json; charset=utf-8"):
            if isinstance(data, (dict, list)):
                data = json.dumps(data).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/":
                return self._send(200, host_html, "text/html; charset=utf-8")
            if path == "/mid":
                return self._send(200, mid_html, "text/html; charset=utf-8")
            if path in files:
                fp, ct = files[path]
                return self._send(200, fp.read_bytes(), ct)
            if path in ("/api/worktrees", "/view/worktrees"):
                return self._send(200, {"v": 2, "can_edit": True, "revision": "1",
                                        "machine": HOST, "repos": [repo]})
            if path in ("/api/worktrees/peers", "/view/worktrees/peers"):
                return self._send(200, peer_graph if "page=" in self.path else peers)
            if path in ("/api/worktrees/history", "/view/worktrees/history"):
                if "page=insp1" in self.path:
                    return self._send(200, {
                        "page": "insp1",
                        "dag": [{**graph["dag"][0], "limitation": "MaskLimit detail",
                                 "actors": [active, {"id": "insp2", "name": "MaskPerson",
                                                     "kind": "reserved", "observed": now,
                                                     "observations": [{"kind": "reserved", "at": now,
                                                                       "branch": "HiddenBranch"}],
                                                     "reader": "archive1"}]}],
                    })
                if "page=archive" in self.path:
                    return self._send(200, {"messages": [{"role": "MaskSpeaker", "text": "MaskBody line"}]})
                return self._send(200, graph)
            if path in ("/api/worktrees/detail", "/view/worktrees/detail"):
                return self._send(200, {"id": repo_id, "revision": tree["revision"], "agents": [active]})
            if path == "/api/custom-portraits":
                return self._send(200, {})
            if path.startswith("/assets/") or "portrait" in path:
                # 1x1 PNG so <img> stays mounted (exposing any unmasked img.src attribute)
                png = bytes.fromhex(
                    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
                    "0000000a49444154789c63000100000500010d0a2db40000000049454e44ae426082"
                )
                return self._send(200, png, "image/png")
            if path.endswith("/revision"):
                return self._send(200, {"revision": "1"})
            return self._send(404, {})

        def do_POST(self):
            n = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(n) or b"{}")
            if body.get("repos") == "list":
                return self._send(200, {"machines": [], "rows": [
                    {"key": "a" * 32, "name": "RedProject", "id": repo_id, "hidden": False}]})
            if body.get("repos") == "folders":
                q = body.get("query", "")
                folder_queries.append(q)
                rows = [{"name": "HiddenFolder", "folder": "f1", "key": "b" * 32, "reason": "git"},
                        {"name": "PlainRepo", "folder": "f2", "key": "c" * 32, "reason": "git"}]
                return self._send(200, {"more": False, "folders": [
                    r for r in rows if not q or q.lower() in r["name"].lower()]})
            saved.append(body)
            tree["title"] = body.get("title", "")
            tree["revision"] = "t2"
            return self._send(200, tree)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}", saved, folder_queries


SCAN_JS = r"""
window.__scanDemo = (root, targets, attrs) => {
  const doc = root.ownerDocument || document;
  const visibleLeaks = [];
  const attrLeaks = [];
  const otherAttrLeaks = [];
  const inputLeaks = [];
  const walker = doc.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  let node;
  while ((node = walker.nextNode())) {
    const p = node.parentElement;
    if (!p || ['SCRIPT','STYLE','NOSCRIPT'].includes(p.nodeName)) continue;
    const val = node.nodeValue || '';
    for (const w of targets) if (val.toLowerCase().includes(w.toLowerCase()))
      visibleLeaks.push([p.tagName + '.' + p.className, w, val.slice(0, 60)]);
  }
  for (const el of [root, ...root.querySelectorAll('*')]) {
    for (const attr of el.attributes) {
      const v = attr.value || '';
      for (const w of targets) if (v.toLowerCase().includes(w.toLowerCase())) {
        if (attrs.includes(attr.name)) attrLeaks.push([el.tagName + '.' + attr.name, w, v.slice(0, 60)]);
        else otherAttrLeaks.push([el.tagName + '.' + attr.name, w, v.slice(0, 60)]);
      }
    }
    if ((el.nodeName === 'INPUT' || el.nodeName === 'TEXTAREA') && el.value) {
      for (const w of targets) if (el.value.toLowerCase().includes(w.toLowerCase())) {
        const hasOverlay = !!el.__demoOverlay;
        if (!hasOverlay) inputLeaks.push([el.className, w, el.value.slice(0, 60)]);
      }
    }
  }
  return {visibleLeaks, attrLeaks, otherAttrLeaks, inputLeaks};
};
"""


def _check_real_demo_page(size):
    cdp = os.environ.get("ORRERY_CDP_URL")
    if not cdp:
        pytest.skip("ORRERY_CDP_URL is required")
    if not BRIDGE or not (BRIDGE / "demo_mode.js").is_file() or not (BRIDGE / "demo_mask.js").is_file():
        pytest.skip("ORRERY_DEMO_BRIDGE_ROOT is required")
    srv, origin, saved, folder_queries = _start_demo_server()
    req = urllib.request.Request(cdp + "/json/new?about:blank", method="PUT")
    with urllib.request.urlopen(req, timeout=5) as r:
        target = json.load(r)
    client = _WebSocket(target["webSocketDebuggerUrl"])
    try:
        for method in ("Page.enable", "Runtime.enable", "Network.enable"):
            client.call(method)
        client.call("Network.setCacheDisabled", cacheDisabled=True)
        client.call("Emulation.setFocusEmulationEnabled", enabled=True)
        width, height = size
        client.call("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=2, mobile=width < 700)
        client.call("Page.navigate", url=origin + "/")

        def js(expression):
            result = client.call("Runtime.evaluate", expression=expression, returnByValue=True, awaitPromise=True)
            assert not result.get("exceptionDetails"), result
            return result.get("result", {}).get("value")

        def wait(expression, timeout=8):
            end = time.monotonic() + timeout
            while time.monotonic() < end:
                if js(f"document.documentElement&&({expression})"):
                    return
                time.sleep(0.03)
            raise AssertionError(f"Timeout waiting for: {expression}")

        try:
            targets = [USER, HOST, *WORDS]
            wait("document.documentElement.dataset.demo === 'on'")
            js(SCAN_JS)
            js("""
              const host = document.getElementById('host');
              const bar = host.appendChild(document.createElement('nav'));
              window.__opened = [];
              window.__wt = OrreryWorktrees.mount({
                host, toolbar: bar, phone: innerWidth < 700, change: () => {},
                jump: (name, el, machine) => { window.__opened.push([name, machine]); return true; }
              });
              window.__wt.switchTo(true);
              const data = {
                repo: 'r1', create: true, source: '/home/sampleowner/RedProject',
                base: 'HiddenBranch', tip: 'b'.repeat(40), now: 1798848000,
                choices: [{
                  path: '/home/sampleowner/RedProject', index: 0, branch: 'HiddenBranch',
                  sha: 'cafebabe5678' + '0'.repeat(28), title: 'VaultTitle', merged: false,
                  updated: 1798848000, people: [{name: 'MaskPerson', revision: 'r1', provider: 'codex'}]
                }]
              };
              const sHost = document.getElementById('spawn');
              OrrerySpawnWorktrees.mountCompact(sHost, data, {
                machine: 'cedarhost', portrait: n => '/portrait?name=' + encodeURIComponent(n),
                select: () => {}, resize: () => {}
              });
            """)
            wait("!!document.querySelector('.wd-row')")
            # Open drawer + Git details + merge inspection + title edit
            js("document.querySelector('.wd-row .wd-select').click()")
            wait("!!document.querySelector('.wd-git')")
            wait("document.querySelector('.wd-records').getAttribute('aria-busy') !== 'true'")
            js("document.querySelector('.wd-git').open = true")
            # Open search & title edit input to verify mid-display Demo toggle preserves both
            js("document.querySelector('.wt-search-toggle').click(); const s = document.querySelector('.wt-search'); s.value = 'VaultTitle'; s.dispatchEvent(new Event('input'))")
            js("document.querySelector('.wd-drawer .wt-title').click()")
            wait("!!document.querySelector('.wt-input')")
            js("const t = document.querySelector('.wt-input'); t.value = 'Draft VaultTitle'; t.dispatchEvent(new Event('input'))")
            report_wt = js(
                f"window.__scanDemo(document.getElementById('host'), {json.dumps(targets)}, {json.dumps(MASKED_ATTRIBUTES)})"
            )
            assert report_wt["visibleLeaks"] == [], f"visible text leaks in worktrees.js: {report_wt['visibleLeaks']}"
            assert report_wt["attrLeaks"] == [], f"attr leaks in worktrees.js: {report_wt['attrLeaks']}"
            assert report_wt["inputLeaks"] == [], f"unmasked input leaks in worktrees.js: {report_wt['inputLeaks']}"
            # Mid-display Demo toggle off -> on preserves open drawer, search query, and unsaved title draft
            js("OrreryDemo.refresh({on: false})")
            wait("document.documentElement.dataset.demo === 'off'")
            assert js("document.getElementById('spawn').innerText.includes('VaultTitle')")
            assert js("!!document.querySelector('.wd-drawer') && document.querySelector('.wt-input').value === 'Draft VaultTitle' && document.querySelector('.wt-search').value === 'VaultTitle'")
            js(f"OrreryDemo.refresh({{on: true, identity: {{users: [{json.dumps(USER)}], hosts: [{json.dumps(HOST)}]}}, words: {json.dumps(WORDS)}}})")
            wait("document.documentElement.dataset.demo === 'on'")
            assert js("!!document.querySelector('.wd-drawer') && document.querySelector('.wt-input').value === 'Draft VaultTitle' && document.querySelector('.wt-search').value === 'VaultTitle'")
            report_toggle = js(
                f"window.__scanDemo(document.getElementById('host'), {json.dumps(targets)}, {json.dumps(MASKED_ATTRIBUTES)})"
            )
            assert report_toggle["visibleLeaks"] == [], report_toggle["visibleLeaks"]
            assert report_toggle["attrLeaks"] == [], report_toggle["attrLeaks"]
            assert report_toggle["inputLeaks"] == [], report_toggle["inputLeaks"]
            # Save works cleanly with real value intact
            js("document.querySelector('.wt-input').value = 'Clean title'; document.querySelector('.wt-input').dispatchEvent(new KeyboardEvent('keydown', {key:'Enter'}))")
            wait("!document.querySelector('.wt-input')")
            assert saved[-1]["title"] == "Clean title"
            # Folder search passes real query
            js("document.querySelector('.wh-filter').click()")
            wait("!!document.querySelector('.wr-add') && !document.querySelector('.wr-add').disabled")
            js("document.querySelector('.wr-add').click()")
            wait("!!document.querySelector('.wr-search input')")
            js("const si = document.querySelector('.wr-search input'); si.value = 'HiddenFolder'; si.oninput()")
            wait("!!document.querySelector('.wr-items .wr-row')")
            assert "HiddenFolder" in folder_queries
            report_menu = js(
                f"window.__scanDemo(document.querySelector('.wr-menu'), {json.dumps(targets)}, {json.dumps(MASKED_ATTRIBUTES)})"
            )
            assert report_menu["visibleLeaks"] == [], report_menu["visibleLeaks"]
            assert report_menu["attrLeaks"] == [], report_menu["attrLeaks"]
            # Check spawn_worktrees.js
            report_sp = js(
                f"window.__scanDemo(document.getElementById('spawn'), {json.dumps(targets)}, {json.dumps(MASKED_ATTRIBUTES)})"
            )
            assert report_sp["visibleLeaks"] == [], f"visible leaks in spawn_worktrees.js: {report_sp['visibleLeaks']}"
            assert report_sp["attrLeaks"] == [], f"attr leaks in spawn_worktrees.js: {report_sp['attrLeaks']}"
            # Check same-origin iframe attached with real OrreryDemo.attachFrame(frame)
            if size == (1440, 900):
                js("""
                  const frame = document.createElement('iframe');
                  frame.src = '/worktrees.html?embed=1';
                  document.getElementById('frame-slot').append(frame);
                  window.__detachFrame = OrreryDemo.attachFrame(frame);
                """)
                wait("!!document.querySelector('#frame-slot iframe').contentDocument?.querySelector('.wd-row')")
                wait("!document.querySelector('#frame-slot iframe').style.visibility")
                report_if = js(
                    f"window.__scanDemo(document.querySelector('#frame-slot iframe').contentDocument.documentElement, {json.dumps(targets)}, {json.dumps(MASKED_ATTRIBUTES)})"
                )
                assert report_if["visibleLeaks"] == [], f"iframe visible leaks: {report_if['visibleLeaks']}"
                assert report_if["attrLeaks"] == [], f"iframe attr leaks: {report_if['attrLeaks']}"
            # Also log any non-covered attributes (e.g. img.src) & raw hashes for honest reporting
            hash_check = js("({wtHash: document.getElementById('host').textContent.includes('deadbeef'), spHash: document.getElementById('spawn').textContent.includes('cafebabe'), spOther: window.__scanDemo(document.getElementById('spawn'), " + json.dumps(targets) + ", " + json.dumps(MASKED_ATTRIBUTES) + ").otherAttrLeaks, wtOther: window.__scanDemo(document.getElementById('host'), " + json.dumps(targets) + ", " + json.dumps(MASKED_ATTRIBUTES) + ").otherAttrLeaks})")
            print("SHARED_DEMO_GAPS", size, json.dumps(hash_check))
        finally:
            client.close()
            try:
                urllib.request.urlopen(cdp + "/json/close/" + target["id"], timeout=5).read()
            except Exception:
                pass
    finally:
        srv.shutdown()


@pytest.mark.parametrize("size", [(1440, 900), (1180, 820), (390, 844)])
def test_real_demo_mode_masks_worktrees_and_spawn(size):
    _check_real_demo_page(size)
