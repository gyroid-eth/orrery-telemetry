"""Regression tests for Worktrees 503/peer retention, fast first open, and placePending retries."""
from __future__ import annotations

import concurrent.futures
import http.server
import json
import mimetypes
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

REPO_ROOT = Path(__file__).resolve().parents[1]
DASH = REPO_ROOT / "dashboard"
CHROME = (os.environ.get("ORRERY_TEST_BROWSER_BIN") or shutil.which("google-chrome") or shutil.which("chromium")
          or "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
for entry in (str(DASH), str(REPO_ROOT / "packages" / "agentstack_mail" / "src")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import worktrees as wt


def _free_port() -> int:
    while True:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            p = s.getsockname()[1]
        if p not in {8765, 8770, 8781, 8791}:
            return p


def _make_repos(root: Path) -> list[Path]:
    repos = []
    for i in range(2):
        r = root / f"repo-{i}"
        subprocess.run(["git", "init", "-q", "-b", "main", str(r)], check=True)
        for j in range(5):
            (r / f"f{j}.txt").write_text(f"{i}-{j}")
            subprocess.run(["git", "-C", str(r), "add", f"f{j}.txt"], check=True)
            subprocess.run(["git", "-C", str(r), "-c", "user.name=T", "-c", "user.email=t@e.i", "commit", "-qm", f"c{j}"], check=True)
        repos.append(r)
    return repos


def test_slow_roster_first_open_local_peer_and_history():
    """Under a 3s slow roster, local open, 1.5s peer export, and /history all succeed fast with 0 503s."""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td).resolve()
        rt = root / "rt"
        rt.mkdir(mode=0o700)
        repos = _make_repos(root)

        def slow_agents():
            time.sleep(3.0)
            return [{"name": "SampleCurie", "cwd": str(repos[0]), "session_action_revision": "rev-secret",
                     "program": "claude-code", "harness_kind": "claude", "act_state": "work",
                     "grants": [(str(repos[0]), "main", "a" * 40)]}]

        slow_agents.owner = lambda a: ("owner-token",)

        # Cold local + peer export simultaneously under a 3s slow roster share ONE flight!
        t0 = time.perf_counter()
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
            f_loc = ex.submit(wt.read, "/api/worktrees", (root,), slow_agents, history=lambda d: [str(r) for r in repos], runtime=rt)
            f_exp = ex.submit(wt.read, "/api/worktrees", (root,), slow_agents, history=lambda d: [str(r) for r in repos], runtime=rt, export=True)
            (c_local, listing), (c_export, exp) = f_loc.result(), f_exp.result()
        ms_first = (time.perf_counter() - t0) * 1000
        assert c_local == 200 and c_export == 200 and ms_first < 1500, (c_local, c_export, ms_first)
        assert listing.get("partial") is True and exp.get("partial") is True
        assert len(listing["repos"]) == 2 and len(exp["repos"]) == 2

        def has_working(payload):
            people = list(payload.get("unassigned", []))
            for r in payload.get("repos", []):
                for t in r.get("trees", []):
                    people.extend(t.get("agents", []))
            return any(a.get("state") == "work" for a in people)

        # Once the single shared background refresh completes (~3s), BOTH local and peer get Working!
        t_work = None
        while time.perf_counter() - t0 < 5.0:
            c_l2, l2 = wt.read("/api/worktrees", (root,), slow_agents, history=lambda d: [str(r) for r in repos], runtime=rt)
            c_e2, e2 = wt.read("/api/worktrees", (root,), slow_agents, history=lambda d: [str(r) for r in repos], runtime=rt, export=True)
            if c_l2 == 200 and not l2.get("partial") and has_working(l2) and c_e2 == 200 and not e2.get("partial") and has_working(e2):
                t_work = (time.perf_counter() - t0) * 1000
                break
            time.sleep(0.15)
        assert t_work is not None, "Both local and peer must show Working after shared roster finishes"

        # Stale fallback strips revision, grants, and stale live state (no fake Working).
        def slow_again():
            time.sleep(3.0)
            return []
        slow_again.owner = lambda a: ("owner-stale",)
        wt._roster_cache[(wt._scope((root,), None), id(slow_again))] = (
            time.monotonic() - 30, [
                {"name": "SampleCurie", "cwd": str(repos[0]), "session_action_revision": "rev-stale",
                 "program": "claude-code", "harness_kind": "claude", "act_state": "work", "act_disp": "work",
                 "grants": [(str(repos[0]), "main", "a" * 40)]}
            ], True
        )
        c_stale, stale_listing = wt.read("/api/worktrees", (root,), slow_again, history=lambda d: [str(r) for r in repos], runtime=rt)
        assert c_stale == 200 and stale_listing.get("partial") is True
        assert not has_working(stale_listing), "Stale roster must not assert live Working state"
        for person in stale_listing.get("unassigned", []):
            assert not person.get("revision"), "Stale roster must not expose session_action_revision"

        # Concurrent /api/worktrees + /history returns 200 with 0 503s.
        hpath = f"/api/worktrees/history?repo={listing['repos'][0]['id']}&page={listing['repos'][0]['dag']}"
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
            f_list = ex.submit(wt.read, "/api/worktrees", (root,), slow_agents, history=lambda d: [str(r) for r in repos], runtime=rt)
            f_hist = ex.submit(wt.read, hpath, (root,), slow_agents, history=lambda d: [str(r) for r in repos], runtime=rt)
            assert f_list.result()[0] == 200 and f_hist.result()[0] == 200
        print(f"BENCH first_both={ms_first:.1f}ms working_both={t_work:.1f}ms 503s=0")


def _run_chrome_scenarios():
    now = int(time.time())
    oid1, oid2, oid_mac, oid_wsl = "a" * 40, "b" * 40, "1" * 40, "2" * 40
    peer_ok = {"v": 2, "revision": "p1", "status": {"pro": "ok", "wsl": "ok"}, "activities": [],
               "repos": [{"id": "a" * 32, "name": "shared-repo", "repoKey": "k1", "machines": ["pro", "wsl"],
                          "graphs": {"pro": "b" * 32, "wsl": "c" * 32}}]}
    peer_pro_down = {"v": 2, "revision": "p2", "status": {"pro": "unavailable", "wsl": "ok"}, "activities": [],
                     "repos": [{"id": "a" * 32, "name": "shared-repo", "repoKey": "k1", "machines": ["wsl"],
                                "graphs": {"wsl": "c" * 32}}]}
    peer_pro_refused = {"v": 2, "revision": "p3", "status": {"pro": "refused", "wsl": "ok"}, "activities": [],
                        "repos": [{"id": "a" * 32, "name": "shared-repo", "repoKey": "k1", "machines": ["wsl"],
                                   "graphs": {"wsl": "c" * 32}}]}
    local_list = {"v": 2, "revision": "l1", "machine": "Mac", "unassigned": [], "partial": False,
                  "repos": [{"id": "1" * 32, "name": "demo-repo", "base": "main", "repoKey": "k1",
                             "tracking": "main", "tip": None, "trees": [], "history_available": False, "dag": "d" * 32}]}
    local_page = {"v": 2, "page": "d" * 32, "root": oid2, "base": "main", "older": None, "more": None, "shallow": False,
                  "dag": [{"oid": oid1, "parents": [oid2], "at": now - 60, "title": "Fix retry",
                           "actors": [{"id": "2" * 32, "name": "SampleCurie", "kind": "reserved", "program": "claude-code", "harness_kind": "claude"}]},
                          {"oid": oid2, "parents": [], "at": now - 120, "title": "Initial commit", "actors": []}]}
    graph_pro = {"v": 2, "page": "b" * 32, "root": oid_mac, "base": "main", "older": None, "more": None,
                 "dag": [{"oid": oid_mac, "parents": [], "at": now - 60, "title": "Mac work",
                          "actors": [{"id": "9" * 32, "name": "SampleCurie", "kind": "reserved", "program": "claude-code", "harness_kind": "claude"}]}]}
    graph_wsl = {"v": 2, "page": "c" * 32, "root": oid_wsl, "base": "main", "older": None, "more": None,
                 "dag": [{"oid": oid_wsl, "parents": [], "at": now - 30, "title": "WSL work",
                          "actors": [{"id": "8" * 32, "name": "SampleTuring", "kind": "reserved", "program": "codex-cli", "harness_kind": "codex"}]}]}
    state = {"mode": "local", "calls": 0}

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def send_json(self, code, obj):
            raw = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        def do_GET(self):
            p = self.path.split("?", 1)[0]
            if p == "/api/worktrees":
                state["calls"] += 1
                if state["mode"] == "init503" and state["calls"] <= 3:
                    return self.send_json(503, {})
                if state["mode"] == "peers":
                    return self.send_json(200, {"v": 2, "revision": "e1", "machine": "wsl", "repos": [], "unassigned": [], "partial": False})
                return self.send_json(200, local_list)
            if p == "/api/worktrees/revision":
                return self.send_json(200, {"v": 2, "revision": "e1" if state["mode"] == "peers" else "l1"})
            if p == "/api/worktrees/history":
                if state["mode"] == "pending":
                    state["calls"] += 1
                    return self.send_json(200, {**local_page, "placePending": state["calls"] <= 2})
                return self.send_json(200, local_page)
            if p == "/api/worktrees/peers":
                if "page=" in self.path:
                    return self.send_json(200, graph_pro if ("b" * 32) in self.path else graph_wsl)
                return self.send_json(200, peer_ok if state["mode"] == "peers" else {"v": 2, "revision": "p0", "repos": [], "activities": [], "status": {}})
            if p == "/api/worktrees/peers/revision":
                return self.send_json(200, {"v": 2, "revision": "p1" if state["mode"] == "peers" else "p0"})
            if p == "/api/custom-portraits":
                return self.send_json(200, {})
            rel = "worktrees.html" if p in ("/", "/worktrees.html") else p.lstrip("/")
            fp = (DASH / rel).resolve()
            if not fp.is_relative_to(DASH) or not fp.is_file():
                self.send_response(404); self.end_headers(); return
            raw = fp.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", mimetypes.guess_type(str(fp))[0] or "application/octet-stream")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    port, cdp = _free_port(), _free_port()
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    prof = Path(tempfile.mkdtemp(prefix="wt-keep-suite-"))
    chrome = subprocess.Popen([CHROME, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
                               f"--remote-debugging-port={cdp}", f"--user-data-dir={prof}", "about:blank"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", cdp), timeout=1):
                    break
            except OSError:
                time.sleep(0.1)

        def run_node(js: str) -> dict:
            return json.loads(subprocess.check_output(["node", "-e", js], text=True))

        # Helper to run a scenario in a fresh tab.
        common = """
const call = (ws, id, method, params={}) => new Promise((res, rej) => {
  const h = ev => { const m = JSON.parse(ev.data); if (m.id === id) { ws.removeEventListener("message", h); m.error ? rej(m.error) : res(m.result); } };
  ws.addEventListener("message", h); ws.send(JSON.stringify({id, method, params}));
});
const ev = async (ws, id, expr) => (await call(ws, id, "Runtime.evaluate", {expression: expr, returnByValue: true})).result.value;
"""
        # 1. Init 3x 503 -> recovers within 10s
        state.update(mode="init503", calls=0)
        r = run_node(common + f"""(async () => {{
  const tab = await fetch("http://127.0.0.1:{cdp}/json/new?about:blank", {{method:"PUT"}}).then(r=>r.json());
  const ws = new WebSocket(tab.webSocketDebuggerUrl); await new Promise(r=>ws.onopen=r); let id=1, t0=Date.now(), out;
  await call(ws,id++,"Emulation.setDeviceMetricsOverride",{{width:393,height:852,deviceScaleFactor:2,mobile:true}});
  await call(ws,id++,"Page.navigate",{{url:"http://127.0.0.1:{port}/worktrees.html"}});
  while (Date.now()-t0<12000) {{ await new Promise(r=>setTimeout(r,200)); out=await ev(ws,id++,"({{rows:document.querySelectorAll('.wd-row').length,faces:document.querySelectorAll('.wd-faces .wt-face').length}})"); if(out.rows===2&&out.faces===1) break; }}
  console.log(JSON.stringify({{ms:Date.now()-t0,...out}})); ws.close(); await fetch("http://127.0.0.1:{cdp}/json/close/"+tab.id).catch(()=>{{}});
}})();""")
        assert r["rows"] == 2 and r["faces"] == 1 and r["ms"] < 11000, r
        print("PASS: init_503_recovers", r)

        # 2. Refresh 503 keeps rows & shows unavailable; 403 clears; history 503 keeps rows
        for phase, exp_rows, exp_word in (("503", 2, "unavailable"), ("hist503", 2, "unavailable"), ("403", 0, "")):
            state.update(mode="local", calls=0)
            r = run_node(common + f"""(async () => {{
  const tab = await fetch("http://127.0.0.1:{cdp}/json/new?about:blank", {{method:"PUT"}}).then(r=>r.json());
  const ws = new WebSocket(tab.webSocketDebuggerUrl); await new Promise(r=>ws.onopen=r); let id=1;
  await call(ws,id++,"Page.enable");
  await call(ws,id++,"Page.addScriptToEvaluateOnNewDocument",{{source:`
    window.__rt=window.setTimeout; window.setTimeout=(f,ms,...a)=>window.__rt(f,ms>=1500?80:ms,...a); window.__ph='ok';
    const rf=window.fetch; window.fetch=async(u,o)=>{{const s=String(u);
      if(window.__ph==='503'&&s.includes('/api/worktrees')&&!s.includes('/peers'))return new Response('{{}}',{{status:503}});
      if(window.__ph==='hist503'&&s.includes('/api/worktrees/history'))return new Response('{{}}',{{status:503}});
      if(window.__ph==='403'&&s.includes('/api/worktrees')&&!s.includes('/peers'))return new Response('{{}}',{{status:403}});
      return rf(u,o);}};`}});
  await call(ws,id++,"Page.navigate",{{url:"http://127.0.0.1:{port}/worktrees.html"}});
  for(let i=0;i<40;i++){{await new Promise(r=>setTimeout(r,100)); if((await ev(ws,id++,"document.querySelectorAll('.wd-row').length"))===2) break;}}
  await ev(ws,id++,"window.__ph='{phase}'"); await new Promise(r=>setTimeout(r,500));
  const out=await ev(ws,id++,"({{rows:document.querySelectorAll('.wd-row').length,faces:document.querySelectorAll('.wd-faces .wt-face').length,head:document.querySelector('.wh-actions')?.innerText||''}})");
  console.log(JSON.stringify(out)); ws.close(); await fetch("http://127.0.0.1:{cdp}/json/close/"+tab.id).catch(()=>{{}});
}})();""")
            assert r["rows"] == exp_rows and (not exp_word or exp_word in r["head"].lower()), (phase, r)
            print(f"PASS: refresh_{phase}", r)

        # 3. Partial peer unavailable keeps Mac rows; refused clears Mac rows
        state.update(mode="peers", calls=0)
        r = run_node(common + f"""(async () => {{
  const pDown={json.dumps(peer_pro_down)}, pRef={json.dumps(peer_pro_refused)};
  const tab = await fetch("http://127.0.0.1:{cdp}/json/new?about:blank", {{method:"PUT"}}).then(r=>r.json());
  const ws = new WebSocket(tab.webSocketDebuggerUrl); await new Promise(r=>ws.onopen=r); let id=1;
  await call(ws,id++,"Page.enable");
  await call(ws,id++,"Page.addScriptToEvaluateOnNewDocument",{{source:`
    window.__rt=window.setTimeout; window.setTimeout=(f,ms,...a)=>window.__rt(f,ms>=1500?80:ms,...a); window.__pm='ok';
    const rf=window.fetch; window.fetch=async(u,o)=>{{const s=String(u);
      if(window.__pm!=='ok'&&s.endsWith('/api/worktrees/peers/revision'))return new Response(JSON.stringify({{v:2,revision:window.__pm==='down'?'p2':'p3'}}),{{status:200,headers:{{'Content-Type':'application/json'}}}});
      if(window.__pm==='down'&&s.endsWith('/api/worktrees/peers'))return new Response(JSON.stringify(${{JSON.stringify(pDown)}}),{{status:200,headers:{{'Content-Type':'application/json'}}}});
      if(window.__pm==='refused'&&s.endsWith('/api/worktrees/peers'))return new Response(JSON.stringify(${{JSON.stringify(pRef)}}),{{status:200,headers:{{'Content-Type':'application/json'}}}});
      return rf(u,o);}};`}});
  await call(ws,id++,"Page.navigate",{{url:"http://127.0.0.1:{port}/worktrees.html"}});
  for(let i=0;i<40;i++){{await new Promise(r=>setTimeout(r,100)); if((await ev(ws,id++,"document.querySelectorAll('.wd-row').length"))===2) break;}}
  await ev(ws,id++,"window.__pm='down'"); await new Promise(r=>setTimeout(r,400));
  const down=await ev(ws,id++,"({{rows:document.querySelectorAll('.wd-row').length,hasMac:document.body.innerText.includes('Mac work'),head:document.querySelector('.wh-actions')?.innerText||''}})");
  await ev(ws,id++,"window.__pm='refused'"); await new Promise(r=>setTimeout(r,400));
  const refused=await ev(ws,id++,"({{rows:document.querySelectorAll('.wd-row').length,hasMac:document.body.innerText.includes('Mac work')}})");
  console.log(JSON.stringify({{down,refused}})); ws.close(); await fetch("http://127.0.0.1:{cdp}/json/close/"+tab.id).catch(()=>{{}});
}})();""")
        assert r["down"]["rows"] == 2 and r["down"]["hasMac"] and "pro unavailable" in r["down"]["head"].lower(), r
        assert r["refused"]["rows"] == 1 and not r["refused"]["hasMac"], r
        print("PASS: partial_peer_down_keeps_and_refused_clears", r)

        # 4. placePending triggers early retry without failure text, and stops after pending clears
        state.update(mode="pending", calls=0)
        r = run_node(common + f"""(async () => {{
  const tab = await fetch("http://127.0.0.1:{cdp}/json/new?about:blank", {{method:"PUT"}}).then(r=>r.json());
  const ws = new WebSocket(tab.webSocketDebuggerUrl); await new Promise(r=>ws.onopen=r); let id=1;
  await call(ws,id++,"Page.enable");
  await call(ws,id++,"Page.addScriptToEvaluateOnNewDocument",{{source:`
    window.__rt=window.setTimeout; window.__delays=[];
    window.setTimeout=(f,ms,...a)=>{{window.__delays.push(ms); return window.__rt(f,ms>=1500?60:ms,...a);}};`}});
  await call(ws,id++,"Page.navigate",{{url:"http://127.0.0.1:{port}/worktrees.html"}});
  await new Promise(r=>setTimeout(r,600));
  const out=await ev(ws,id++,"({{head:document.querySelector('.wh-actions')?.innerText||'',delays:window.__delays.filter(x=>x>=1500)}})");
  console.log(JSON.stringify(out)); ws.close(); await fetch("http://127.0.0.1:{cdp}/json/close/"+tab.id).catch(()=>{{}});
}})();""")
        assert "unavailable" not in r["head"].lower(), r
        assert any(d < 10000 for d in r["delays"]) and state["calls"] >= 2, (r, state["calls"])
        print("PASS: place_pending_retries_early_no_error", r, "calls:", state["calls"])
    finally:
        chrome.terminate()
        try: chrome.wait(timeout=5)
        except Exception: chrome.kill()
        srv.shutdown()
        shutil.rmtree(prof, ignore_errors=True)


def test_roster_snapshot_already_done_future_no_deadlock():
    """Fast Future finishing before add_done_callback must not self-deadlock on _roster_lock."""
    class AlreadyDonePool:
        def submit(self, fn):
            f = concurrent.futures.Future()
            f.set_result(fn())
            return f

    orig = wt._roster_pool
    wt._roster_pool = AlreadyDonePool()
    finished = threading.Event()
    outcome = {}
    agents_fn = lambda: [{"name": "SampleCurie"}]

    def run():
        outcome["result"] = wt._roster_snapshot(((), None), agents_fn)
        finished.set()

    try:
        t = threading.Thread(target=run, daemon=True)
        t.start()
        assert finished.wait(timeout=2.0), "Deadlocked in _roster_snapshot"
        assert outcome["result"] == ([{"name": "SampleCurie"}], False)
        assert ((), None) not in {k[0] for k in wt._roster_flight}
    finally:
        wt._roster_pool = orig
    print("PASS: test_roster_snapshot_already_done_future_no_deadlock")


def test_chrome_retention_and_retries():
    _run_chrome_scenarios()


if __name__ == "__main__":
    test_roster_snapshot_already_done_future_no_deadlock()
    test_slow_roster_first_open_local_peer_and_history()
    test_chrome_retention_and_retries()
