"""Tests for mobile multi-touch simultaneous node dragging and viewport FRAME repel."""
from __future__ import annotations

import json
import os
import pwd
import re
import shutil
import socket
import subprocess
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path

import pytest

from _chromium_startup import chromium_tabs
from mobile_reader_browser import serve_reader
from test_dashboard_help_map import _WebSocket

ROOT = Path(__file__).resolve().parents[1]
SKIP_PORTS = {8765, 8770, 8791}


def _node(code: str) -> dict:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is unavailable")
    res = subprocess.run(
        [node, "-e", code],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )
    return json.loads(res.stdout)


def _free_port() -> int:
    for _ in range(100):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        if port not in SKIP_PORTS:
            return port
    raise RuntimeError("No free loopback port available")


def _find_chromium_binary() -> tuple[str | None, str | None]:
    explicit = os.environ.get("ORRERY_TEST_BROWSER_BIN")
    if explicit and Path(explicit).is_file():
        return explicit, None
    pw_home = None
    try:
        pw_home = pwd.getpwuid(os.getuid()).pw_dir
    except KeyError:
        pw_home = None
    for candidate_home in [os.environ.get("HOME"), pw_home]:
        if not candidate_home:
            continue
        cache_dir = Path(candidate_home) / ".cache" / "ms-playwright"
        if cache_dir.is_dir():
            for chrome in sorted(cache_dir.glob("chromium-*/chrome-linux*/chrome")):
                if chrome.is_file() and os.access(chrome, os.X_OK):
                    return str(chrome), candidate_home
            for shell in sorted(cache_dir.glob("chromium_headless_shell-*/chrome-linux*/chrome-headless-shell")):
                if shell.is_file() and os.access(shell, os.X_OK):
                    return str(shell), candidate_home
    for name in ("google-chrome", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            return found, pw_home
    return None, None


@contextmanager
def _cdp_endpoint(tmp_path: Path):
    external = os.environ.get("ORRERY_CDP_URL")
    if external:
        yield external
        return
    binary, real_home = _find_chromium_binary()
    if not binary:
        pytest.skip("Headless Chromium is unavailable")
    def _make_cmd(port: int, profile: str) -> list[str]:
        cmd = [
            binary,
            "--headless=new",
            "--remote-debugging-address=127.0.0.1",
            f"--remote-debugging-port={port}",
            f"--user-data-dir={profile}",
            "--use-mock-keychain",
            "--password-store=basic",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-sync",
            "--disable-background-networking",
            "--disable-component-update",
            "--disable-default-apps",
            "--disable-extensions",
            "--disable-dev-shm-usage",
        ]
        if os.geteuid() == 0:
            cmd.append("--no-sandbox")
        return cmd

    env = dict(os.environ)
    if real_home:
        env["HOME"] = real_home
    try:
        cm = chromium_tabs(_make_cmd, _free_port, prefix="orrery-multitouch-", env=env)
        tabs = cm.__enter__()
    except RuntimeError as exc:
        pytest.skip(str(exc))
    try:
        ws_url = next(t["webSocketDebuggerUrl"] for t in tabs if t.get("webSocketDebuggerUrl"))
        port = re.search(r":(\d+)/", ws_url).group(1)
        yield f"http://127.0.0.1:{port}"
    finally:
        cm.__exit__(None, None, None)


def test_frame_parameter_defaults_and_surface_wiring() -> None:
    got = _node("""
const fs = require('fs');
const core = require('./dashboard/network_core.js');
const bindings = Object.fromEntries(
  Object.keys(core.defaults).map(k => [k, {get: () => core.defaults[k], set() {}}])
);
const tuned = core.tuning(bindings);

// Mobile wiring check with default localStorage (empty) vs overridden localStorage
function bootMobile(initialStore = {}) {
  const store = new Map(Object.entries(initialStore));
  class ClassList {
    constructor() { this.s = new Set(); }
    add(...xs) { xs.forEach(x => this.s.add(x)); }
    remove(...xs) { xs.forEach(x => this.s.delete(x)); }
    toggle(x, f) { const on = f === undefined ? !this.s.has(x) : Boolean(f); if (on) this.s.add(x); else this.s.delete(x); }
    contains(x) { return this.s.has(x); }
  }
  class El {
    constructor(tag, attrs = {}) {
      this.tag = this.tagName = tag; this.attrs = {...attrs};
      this.children = []; this.dataset = {}; this.textContent = ''; this.value = '';
      this.hidden = false; this.listeners = {};
      this.style = {setProperty(){}, removeProperty(){}, getPropertyValue(){ return ''; }};
      this.classList = new ClassList();
    }
    get className() { return this.attrs.class || ''; }
    set className(v) { this.attrs.class = String(v); }
    setAttribute(k, v) { this.attrs[k] = String(v); }
    removeAttribute(k) { delete this.attrs[k]; }
    addEventListener(ev, fn) { (this.listeners[ev] ||= []).push(fn); }
    prepend(x) { this.children.unshift(x); x.parent = this; }
    appendChild(e) { if (e.parent) e.parent.children = e.parent.children.filter(x => x !== e); this.children.push(e); e.parent = this; return e; }
    append(...xs) { for (const x of xs) if (x && typeof x === 'object') this.appendChild(x); }
    insertBefore(e, ref) { const i = this.children.indexOf(ref); if (i < 0) return this.appendChild(e); this.children.splice(i, 0, e); e.parent = this; return e; }
    replaceChildren(...xs) { this.children = []; this.append(...xs); }
    get firstChild() { return this.children[0] || null; }
    get nextSibling() { return this.parent ? this.parent.children[this.parent.children.indexOf(this) + 1] || null : null; }
    remove() { if (this.parent) this.parent.children = this.parent.children.filter(x => x !== this); }
    querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
    querySelectorAll(sel) {
      const out = [];
      (function walk(el) { for (const ch of el.children) { if (sel === ch.tag) out.push(ch); else if (sel.startsWith('.') && (ch.classList.contains(sel.slice(1)) || String(ch.attrs.class || '').split(/\\s+/).includes(sel.slice(1)))) out.push(ch); walk(ch); } })(this);
      return out;
    }
    getBoundingClientRect() { return {width: 390, height: 680, left: 0, top: 0}; }
  }
  const byId = new Map(['gsvg','net','netinfo','zoom-label','agent-search','agent-results','search-clear','nctl-rows','nc-reset','peer-machines-legend','graph-panel'].map(id => [id, new El(id === 'gsvg' ? 'svg' : 'div', {id})]));
  byId.get('graph-panel').hidden = false;
  global.document = {
    getElementById: id => byId.get(id) || new El('div'),
    querySelector: () => new El('button'),
    querySelectorAll: () => [],
    createElementNS: (_, t) => new El(t),
    createElement: t => new El(t),
    hidden: false, activeElement: null, contains: () => false,
  };
  global.window = {
    addEventListener(){},
    OrreryNetworkCore: core,
    OrreryMobileComets: {MailComets: class { update(){} raise(){} placeCaptions(){} pause(){} }},
    OrreryNetworkNode: {render(n){ return new El('g', {class: 'node', name: n}); }},
  };
  global.matchMedia = () => ({matches: false});
  global.localStorage = {getItem: k => store.get(k) ?? null, setItem: (k, v) => store.set(k, v)};
  global.performance = {now: () => 0};
  global.requestAnimationFrame = () => 1;
  global.ResizeObserver = class { observe() {} };
  global.MutationObserver = class { observe() {} };
  document.documentElement = {dataset: {demoSync: 'ready'}};
  document.body = new El('body');
  eval(fs.readFileSync('./dashboard/mobile/network_view.js', 'utf8'));
  const nv = new window.OrreryMobileNetwork();
  const rows = byId.get('nctl-rows').children;
  const frameRow = rows.find(r => r.dataset.p === 'FRAME');
  const initialFrame = nv.params.FRAME;
  const frameValText = frameRow?.querySelector('.val')?.textContent;
  const frameHidden = frameRow?.hidden;
  const frameMulti = frameRow?.dataset.multimachine ?? null;
  const worldPortrait = nv.world(6);
  // Slide to 0.90 then Reset -> restores mobileDefault (0.35)
  const inp = frameRow.querySelector('input');
  inp.value = '0.9';
  inp.listeners.input[0]();
  const afterSlide = nv.params.FRAME;
  byId.get('nc-reset').onclick();
  const afterReset = nv.params.FRAME;
  return {initialFrame, frameValText, frameHidden, frameMulti, worldPortrait, afterSlide, afterReset};
}

const mobDefault = bootMobile();
const mobOverride = bootMobile({'orrery.mobile.network': JSON.stringify({FRAME: 0.85})});

console.log(JSON.stringify({
  defaultFrame: core.defaults.FRAME,
  paramFrame: core.parameters.FRAME,
  fmtZero: tuned.FRAME.fmt(0),
  fmtMobile: tuned.FRAME.fmt(core.parameters.FRAME.mobileDefault),
  tunedMulti: tuned.FRAME.multiMachine,
  mobDefault,
  mobOverrideInitial: mobOverride.initialFrame,
}));
""")
    assert got["defaultFrame"] == 0.25 and got["defaultFrame"] > 0
    assert got["paramFrame"] == {
        "label": "Frame repel",
        "min": 0,
        "max": 1.5,
        "step": 0.05,
        "apply": "force",
        "mobileDefault": 0.35,
    }
    assert got["fmtZero"] == "0.00"
    assert got["fmtMobile"] == "0.35"
    assert got["tunedMulti"] is False
    assert got["mobDefault"]["initialFrame"] == 0.35
    assert got["mobDefault"]["frameValText"] == "0.35"
    assert got["mobDefault"]["frameHidden"] is False
    assert got["mobDefault"]["frameMulti"] is None
    assert got["mobDefault"]["worldPortrait"]["w"] < got["mobDefault"]["worldPortrait"]["h"]
    assert got["mobDefault"]["afterSlide"] == 0.9
    assert got["mobDefault"]["afterReset"] == 0.35
    assert got["mobOverrideInitial"] == 0.85

    html = (ROOT / "dashboard/index.html").read_text(encoding="utf-8")
    assert 'data-p="FRAME"' in html
    assert "FRAME:{get:()=>FRAME,set:v=>FRAME=v}" in html
    assert "{L,KR,GR,KS,FRAME,MGAP,MREPEL,MCOHESION,XLEN,XSPRING}" in html
    assert re.search(r"localStorage\.setItem\('agentdash\.netparams',\s*JSON\.stringify\(\{[^}]*\bFRAME\b", html)


def test_frame_repel_portrait_aspect_ratio_and_out_of_frame_return() -> None:
    got = _node("""
const c = require('./dashboard/network_core.js');
const w = 412, h = 860;

function makeHorizontalCluster() {
  const map = new Map();
  const edges = [];
  for (let i = 0; i < 8; i++) {
    map.set('N' + i, {x: 80 + i * 36, y: 420 + (i % 2) * 20 - 10, vx: 0, vy: 0});
  }
  for (let i = 1; i < 8; i++) edges.push({source: 'N0', target: 'N' + i, count: 2});
  edges.push({source: 'N1', target: 'N2', count: 1}, {source: 'N3', target: 'N4', count: 1}, {source: 'N5', target: 'N6', count: 1});
  return {map, edges};
}

function settle(frameVal) {
  const {map, edges} = makeHorizontalCluster();
  const params = {...c.defaults, FRAME: frameVal};
  let lastMove = 99;
  for (let i = 0; i < 150; i++) {
    const cool = i > 120 ? 0.7 : i > 90 ? 0.9 : 1;
    lastMove = c.step(map, edges, [], {w, h}, params, cool);
  }
  const nodes = [...map.values()];
  const xs = nodes.map(n => n.x), ys = nodes.map(n => n.y);
  const bw = Math.max(...xs) - Math.min(...xs);
  const bh = Math.max(...ys) - Math.min(...ys);
  const finite = nodes.every(n => Number.isFinite(n.x) && Number.isFinite(n.y) && Number.isFinite(n.vx) && Number.isFinite(n.vy)) && Number.isFinite(lastMove);
  return {bw, bh, aspect: bh / (bw || 1), lastMove, finite};
}

// Out-of-frame smooth return
const outMap = new Map([
  ['LeftOut', {x: -40, y: 430, vx: 0, vy: 0}],
  ['RightOut', {x: w + 60, y: 430, vx: 0, vy: 0}],
  ['TopOut', {x: 206, y: -50, vx: 0, vy: 0}],
  ['BotOut', {x: 206, y: h + 50, vx: 0, vy: 0}],
]);
const returnTrace = [];
for (let i = 0; i < 80; i++) {
  const cool = i > 60 ? 0.7 : 1;
  c.step(outMap, [], [], {w, h}, {...c.defaults, FRAME: 0.35}, cool);
  returnTrace.push({
    step: i + 1,
    lx: outMap.get('LeftOut').x,
    rx: outMap.get('RightOut').x,
    ty: outMap.get('TopOut').y,
    by: outMap.get('BotOut').y,
    finite: [...outMap.values()].every(n => Number.isFinite(n.x) && Number.isFinite(n.y) && Number.isFinite(n.vx) && Number.isFinite(n.vy)),
  });
}

// Zero-frame parity check
const mDefault = makeHorizontalCluster();
const mZero = makeHorizontalCluster();
c.step(mDefault.map, mDefault.edges, [], {w, h}, {L: 110, KR: 2600, GR: 0.012, KS: 0.012}, 1);
c.step(mZero.map, mZero.edges, [], {w, h}, {L: 110, KR: 2600, GR: 0.012, KS: 0.012, FRAME: 0}, 1);
const zeroParity = JSON.stringify([...mDefault.map.values()]) === JSON.stringify([...mZero.map.values()]);

// Compact mini-graph (325x200) and landscape (1200x760) frame check using defaults.FRAME
function settleInBox(bwFrame, bhFrame, frameVal) {
  const map = new Map();
  const edges = [];
  for (let i = 0; i < 8; i++) {
    map.set('N' + i, {x: bwFrame * 0.15 + (i / 7) * bwFrame * 0.7, y: bhFrame * 0.45 + (i % 2) * 16 - 8, vx: 0, vy: 0});
  }
  for (let i = 1; i < 8; i++) edges.push({source: 'N0', target: 'N' + i, count: 2});
  edges.push({source: 'N1', target: 'N2', count: 1}, {source: 'N3', target: 'N4', count: 1});
  const params = {...c.defaults, FRAME: frameVal};
  let lastMove = 99;
  for (let i = 0; i < 150; i++) {
    const cool = i > 120 ? 0.7 : i > 90 ? 0.9 : 1;
    lastMove = c.step(map, edges, [], {w: bwFrame, h: bhFrame}, params, cool);
  }
  const nodes = [...map.values()];
  const xs = nodes.map(n => n.x), ys = nodes.map(n => n.y);
  const minX = Math.min(...xs), maxX = Math.max(...xs), minY = Math.min(...ys), maxY = Math.max(...ys);
  return {
    bw: maxX - minX,
    bh: maxY - minY,
    minX, maxX, minY, maxY,
    lastMove,
    finite: nodes.every(n => Number.isFinite(n.x) && Number.isFinite(n.y)) && Number.isFinite(lastMove),
  };
}

console.log(JSON.stringify({
  f0: settle(0),
  f05: settle(0.5),
  miniDefault: settleInBox(325, 200, c.defaults.FRAME),
  landscapeDefault: settleInBox(1200, 760, c.defaults.FRAME),
  viewportRatio: h / w,
  firstStep: returnTrace[0],
  finalStep: returnTrace[returnTrace.length - 1],
  allFinite: returnTrace.every(t => t.finite),
  monotonicLeft: returnTrace.slice(0, 10).every((t, i, a) => i === 0 || t.lx > a[i - 1].lx),
  monotonicRight: returnTrace.slice(0, 10).every((t, i, a) => i === 0 || t.rx < a[i - 1].rx),
  zeroParity,
}));
""")
    assert got["f0"]["finite"] and got["f05"]["finite"]
    assert got["f05"]["lastMove"] < 0.45
    assert got["f05"]["aspect"] > got["f0"]["aspect"] * 1.5
    assert abs(got["f05"]["aspect"] - got["viewportRatio"]) < abs(got["f0"]["aspect"] - got["viewportRatio"])

    # Compact Telemetry mini-graph (325x200) stays within frame without collapsing
    mini = got["miniDefault"]
    assert mini["finite"] is True and mini["lastMove"] < 0.45
    assert 0 < mini["minX"] and mini["maxX"] < 325
    assert 0 < mini["minY"] and mini["maxY"] < 200
    assert mini["bw"] >= 80 and mini["bh"] >= 60

    # Landscape PC frame (1200x760) stays within frame without collapsing
    land = got["landscapeDefault"]
    assert land["finite"] is True and land["lastMove"] < 0.45
    assert 0 < land["minX"] and land["maxX"] < 1200
    assert 0 < land["minY"] and land["maxY"] < 760
    assert land["bw"] >= 150 and land["bh"] >= 100

    assert got["allFinite"] is True
    # Smooth return: step 1 moves inward gradually rather than snapping immediately to padX
    assert -40 < got["firstStep"]["lx"] < 0
    assert 412 < got["firstStep"]["rx"] < 412 + 60
    assert got["monotonicLeft"] is True
    assert got["monotonicRight"] is True
    assert 0 <= got["finalStep"]["lx"] <= 412
    assert 0 <= got["finalStep"]["rx"] <= 412
    assert 0 <= got["finalStep"]["ty"] <= 860
    assert 0 <= got["finalStep"]["by"] <= 860
    assert got["zeroParity"] is True


@pytest.mark.parametrize("ios", [False,True])
def test_mobile_multitouch_simultaneous_node_drag_and_background_pinch(tmp_path: Path, ios: bool) -> None:
    with _cdp_endpoint(tmp_path) as cdp:
        with serve_reader() as (origin, state):
            sample = state["snapshot"]["agents"][0]
            agents = [dict(sample, name=f"Agent{i}", ctx_used=30) for i in range(3)]
            if ios:
                agents[0].update(act_state="ask",act_disp="ask",running=True,state="run")
            state["snapshot"]["agents"] = agents
            state["snapshot"]["graph"].update(nodes=agents, edges=[], spawn=[])
            tab = client = None
            old_timeout = socket.getdefaulttimeout()
            socket.setdefaulttimeout(30)
            try:
                tab = json.load(
                    urllib.request.urlopen(
                        urllib.request.Request(cdp + "/json/new?about:blank", method="PUT")
                    )
                )
                client = _WebSocket(tab["webSocketDebuggerUrl"])
                for method in ("Page.enable", "Runtime.enable", "Network.enable"):
                    client.call(method)
                client.call("Network.setCacheDisabled", cacheDisabled=True)
                client.call("Emulation.setFocusEmulationEnabled", enabled=True)
                client.call(
                    "Emulation.setDeviceMetricsOverride",
                    width=390,
                    height=844,
                    deviceScaleFactor=2,
                    mobile=True,
                )
                if ios:
                    client.call("Page.addScriptToEvaluateOnNewDocument", source="""
                      const originalSupports=CSS.supports.bind(CSS);
                      CSS.supports=(k,v)=>k==='-webkit-touch-callout'||originalSupports(k,v);
                    """)
                client.call("Page.navigate", url=origin + "/")

                def js(expr: str):
                    res = client.call(
                        "Runtime.evaluate",
                        expression=expr,
                        returnByValue=True,
                        awaitPromise=True,
                    )
                    assert not res.get("exceptionDetails"), res
                    return res.get("result", {}).get("value")

                def wait(expr: str, timeout: float = 10.0) -> None:
                    deadline = time.monotonic() + timeout
                    while time.monotonic() < deadline:
                        if js(expr):
                            return
                        time.sleep(0.03)
                    raise AssertionError(f"Timed out waiting for: {expr}")

                wait("typeof OrreryMobileNetwork!=='undefined'")
                js(
                    "window.testNetwork=null;"
                    "const orig=OrreryMobileNetwork.prototype.update;"
                    "OrreryMobileNetwork.prototype.update=function(...a){testNetwork=this;return orig.apply(this,a);};"
                    "document.dispatchEvent(new Event('visibilitychange'));"
                )
                wait("testNetwork && testNetwork.agents.length === 3", timeout=12.0)

                # Switch to all mode, pause sim, place 3 nodes with clear separation, and set identity view
                js("""(() => {
                  testNetwork.mode = 'all';
                  testNetwork.renderKey = '';
                  testNetwork.update(testNetwork.snapshot);
                  testNetwork.pause();
                  testNetwork.hot = 0;
                  testNetwork.map.get('Agent0').x = 110; testNetwork.map.get('Agent0').y = 260;
                  testNetwork.map.get('Agent1').x = 270; testNetwork.map.get('Agent1').y = 260;
                  testNetwork.map.get('Agent2').x = 190; testNetwork.map.get('Agent2').y = 440;
                  OrreryNetworkCore.paint(testNetwork.map, testNetwork.elements, testNetwork.params.NSIZE);
                  testNetwork.view = {vx: 0, vy: 0, k: 1};
                  testNetwork.userView = true;
                  testNetwork.applyView();
                })()""")

                # 1. Simultaneous 2-finger drag on Agent0 (pointerId 1 -> right/up) and Agent1 (pointerId 2 -> left/down)
                drag_res = js("""(() => {
                  const svg = document.getElementById('gsvg');
                  const pt = name => {
                    const m = testNetwork.elements.node.get(name).grp.getScreenCTM();
                    return {x: m.e, y: m.f};
                  };
                  const fire = (target, type, id, x, y) => {
                    target.dispatchEvent(new PointerEvent(type, {
                      bubbles: true, cancelable: true,
                      pointerId: id, pointerType: 'touch', button: 0,
                      clientX: x, clientY: y,
                    }));
                  };
                  const elA = testNetwork.elements.node.get('Agent0').grp;
                  const elB = testNetwork.elements.node.get('Agent1').grp;
                  const pA = pt('Agent0'), pB = pt('Agent1');
                  const beforeA = {x: testNetwork.map.get('Agent0').x, y: testNetwork.map.get('Agent0').y};
                  const beforeB = {x: testNetwork.map.get('Agent1').x, y: testNetwork.map.get('Agent1').y};
                  const beforeC = {x: testNetwork.map.get('Agent2').x, y: testNetwork.map.get('Agent2').y};
                  const beforeView = {...testNetwork.view};

                  const button = document.getElementById('settings-btn');
                  const gone = button.parentNode.appendChild(document.createElement('button'));
                  fire(gone,'pointerdown',5,10,10);
                  gone.remove();
                  elA.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,pointerType:'touch',
                    pointerId:6,isPrimary:true,clientX:pA.x,clientY:pA.y}));
                  if (!testNetwork.draggedNodes.has(6) || testNetwork.bgPointers.size)
                    throw Error('removed control left a stale touch');
                  fire(svg,'pointercancel',6,pA.x,pA.y);
                  const allowed = (...targets) => button.dispatchEvent(Object.assign(
                    new Event('touchmove',{bubbles:true,cancelable:true}),
                    {touches:targets.map(target=>({target}))}));
                  if (!allowed(button) || !allowed(button,document.body) || allowed(button,elA))
                    throw Error('wrong scope for browser zoom');
                  const home = document.getElementById('home-more');
                  for (const pinch of [false,true]) {
                    const boxes=new MutationObserver(()=>{});
                    boxes.observe(svg,{attributeFilter:['viewBox']});
                    fire(svg,'pointerdown',7,pA.x,pA.y);
                    if (pinch) fire(svg,'pointerdown',8,pB.x,pB.y);
                    for (const dx of [12,24,36])
                      fire(svg,'pointermove',pinch?8:7,(pinch?pB:pA).x+dx,pA.y+dx/2);
                    const preview=pt('Agent1');
                    if (CSS.supports('-webkit-touch-callout','none')) {
                      if (boxes.takeRecords().length || !svg.style.transform)
                        throw Error('viewBox changed during touch');
                    } else if (!boxes.takeRecords().length || svg.style.transform) {
                      throw Error('expected direct viewBox update on Android');
                    }
                    if (pinch) fire(svg,'pointerup',8,pB.x+36,pB.y+18);
                    fire(svg,'pointerup',7,pA.x,pA.y);
                    const end=pt('Agent1');
                    const expected=CSS.supports('-webkit-touch-callout','none')?1:0;
                    if (boxes.takeRecords().length!==expected || svg.style.transform ||
                        Math.hypot(end.x-preview.x,end.y-preview.y)>1)
                      throw Error('unexpected viewBox commit or jump');
                    boxes.disconnect();
                    testNetwork.view={...beforeView};testNetwork.applyView();
                  }
                  if (CSS.supports('-webkit-touch-callout','none')) {
                    const box=svg.getAttribute('viewBox');
                    fire(elA,'pointerdown',7,pA.x,pA.y);
                    fire(svg,'pointerdown',8,pB.x,pB.y);
                    fire(svg,'pointermove',8,pB.x+50,pB.y);
                    if (!svg.style.transform || svg.getAttribute('viewBox')!==box)
                      throw Error('expected a composited pinch preview');
                    const preview=pt(elB.dataset.name);
                    const glyph=testNetwork.net.querySelector('.state-layer:not(.ring-layer)');
                    if (!glyph || glyph.style.transform!==svg.style.transform)
                      throw Error('status glyph missed preview: '+!!glyph);
                    fire(svg,'pointercancel',8,pB.x+50,pB.y);
                    fire(svg,'pointerup',7,pA.x,pA.y);
                    if (glyph.style.transform || svg.style.transform || svg.getAttribute('viewBox')===box ||
                        Math.abs(pt(elB.dataset.name).x-preview.x)>1)
                      throw Error('preview jumped or remained after cancel');
                    testNetwork.view={...beforeView};testNetwork.applyView();
                    for (const finish of [()=>window.dispatchEvent(new Event('resize')),
                                         ()=>testNetwork.cancelPointers()]) {
                      fire(svg,'pointerdown',7,pA.x,pA.y);
                      fire(svg,'pointermove',7,pA.x+15,pA.y);
                      if (!svg.style.transform) throw Error('missing pan preview');
                      finish();
                      if (svg.style.transform) throw Error('stale pan preview');
                      fire(svg,'pointerup',7,pA.x+15,pA.y);
                      testNetwork.view={...beforeView};testNetwork.applyView();
                    }
                  }
                  if (allowed(home,elA)) throw Error('home overlay zoom');
                  for (const [a,b] of [[elA,svg],[svg,elA],[elA,elB],[button,elA],[svg,button],[home,svg]]) {
                    fire(a, 'pointerdown', 7, pA.x, pA.y);
                    fire(b, 'pointerdown', 8, pB.x, pB.y);
                    fire(svg, 'pointermove', 8, pB.x + (pB.x-pA.x), pB.y);
                    const zoom = {...testNetwork.view};
                    fire(svg, 'pointerup', 8, pB.x, pB.y);
                    fire(svg, 'pointermove', 7, pA.x+30, pA.y);
                    fire(svg, 'pointerup', 7, pA.x+30, pA.y);
                    if (Math.abs(zoom.k-2)>.02 || JSON.stringify(zoom)!==JSON.stringify(testNetwork.view)
                        || [...testNetwork.map.values()].some(g=>g.fixed)
                        || testNetwork.map.get(elA.dataset.name).x!==beforeA.x
                        || testNetwork.map.get(elB.dataset.name).x!==beforeB.x)
                      throw Error('pinch failed: '+a.tagName+' / '+b.tagName+' '+JSON.stringify(zoom));
                    testNetwork.view={...beforeView}; testNetwork.applyView();
                  }
                  fire(elA, 'pointerdown', 1, pA.x, pA.y);
                  // Establish the first drag before grabbing a second node.
                  fire(svg, 'pointermove', 1, pA.x + 8, pA.y);
                  fire(elB, 'pointerdown', 2, pB.x, pB.y);
                  const downState = {
                    dragSize: testNetwork.draggedNodes.size,
                    bgSize: testNetwork.bgPointers.size,
                    fixedA: testNetwork.map.get('Agent0').fixed,
                    fixedB: testNetwork.map.get('Agent1').fixed,
                  };

                  // Move A right/up (+60, -50) and B left/down (-55, +65)
                  fire(svg, 'pointermove', 1, pA.x + 60, pA.y - 50);
                  fire(svg, 'pointermove', 2, pB.x - 55, pB.y + 65);
                  const midA = {x: testNetwork.map.get('Agent0').x, y: testNetwork.map.get('Agent0').y};
                  const midB = {x: testNetwork.map.get('Agent1').x, y: testNetwork.map.get('Agent1').y};
                  const midC = {x: testNetwork.map.get('Agent2').x, y: testNetwork.map.get('Agent2').y};
                  const midView = {...testNetwork.view};

                  // Release finger 1 ONLY; finger 2 keeps dragging B
                  fire(svg, 'pointerup', 1, pA.x + 60, pA.y - 50);
                  const afterRelease1 = {
                    dragSize: testNetwork.draggedNodes.size,
                    fixedA: testNetwork.map.get('Agent0').fixed,
                    fixedB: testNetwork.map.get('Agent1').fixed,
                  };
                  fire(svg, 'pointermove', 2, pB.x - 75, pB.y + 85);
                  const afterMoveB = {x: testNetwork.map.get('Agent1').x, y: testNetwork.map.get('Agent1').y};
                  fire(svg, 'pointerup', 2, pB.x - 75, pB.y + 85);

                  // Pause sim before next phase
                  testNetwork.pause();
                  testNetwork.hot = 0;
                  return {
                    beforeA, beforeB, beforeC, beforeView,
                    downState, midA, midB, midC, midView,
                    afterRelease1, afterMoveB,
                    endDragSize: testNetwork.draggedNodes.size,
                    endFixedB: testNetwork.map.get('Agent1').fixed,
                  };
                })()""")

                assert drag_res["downState"] == {
                    "dragSize": 2, "bgSize": 0, "fixedA": True, "fixedB": True,
                }
                assert drag_res["midA"]["x"] - drag_res["beforeA"]["x"] == pytest.approx(60, abs=1.5)
                assert drag_res["midA"]["y"] - drag_res["beforeA"]["y"] == pytest.approx(-50, abs=1.5)
                assert drag_res["midB"]["x"] - drag_res["beforeB"]["x"] == pytest.approx(-55, abs=1.5)
                assert drag_res["midB"]["y"] - drag_res["beforeB"]["y"] == pytest.approx(65, abs=1.5)
                assert drag_res["midC"] == drag_res["beforeC"]
                assert drag_res["midView"] == drag_res["beforeView"]
                assert drag_res["afterRelease1"] == {"dragSize": 1, "fixedA": False, "fixedB": True}
                assert drag_res["afterMoveB"]["x"] - drag_res["midB"]["x"] == pytest.approx(-20, abs=1.5)
                assert drag_res["afterMoveB"]["y"] - drag_res["midB"]["y"] == pytest.approx(20, abs=1.5)
                assert drag_res["endDragSize"] == 0 and drag_res["endFixedB"] is False

                # 2. Background pointer must NOT hijack an active node drag
                bg_no_hijack = js("""(() => {
                  const svg = document.getElementById('gsvg');
                  const m = testNetwork.elements.node.get('Agent0').grp.getScreenCTM();
                  const elA = testNetwork.elements.node.get('Agent0').grp;
                  const fire = (target, type, id, x, y) => target.dispatchEvent(new PointerEvent(type, {
                    bubbles: true, cancelable: true, pointerId: id, pointerType: 'touch', button: 0, clientX: x, clientY: y
                  }));
                  const startAx = testNetwork.map.get('Agent0').x;
                  const startVx = testNetwork.view.vx;
                  fire(elA, 'pointerdown', 3, m.e, m.f);
                  fire(svg, 'pointermove', 3, m.e + 25, m.f);
                  fire(svg, 'pointerdown', 4, 20, 20);
                  fire(svg, 'pointermove', 4, 50, 50);
                  const vxAfterBgPan = testNetwork.view.vx;
                  fire(svg, 'pointermove', 3, m.e + 85, m.f);
                  const endAx = testNetwork.map.get('Agent0').x;
                  const held = testNetwork.draggedNodes.has(3);
                  fire(svg, 'pointerup', 3, m.e + 85, m.f);
                  fire(svg, 'pointerup', 4, 50, 50);
                  testNetwork.pause(); testNetwork.hot = 0;
                  return {dx: endAx - startAx, dvx: vxAfterBgPan - startVx, held};
                })()""")
                assert bg_no_hijack["held"] is True
                assert bg_no_hijack["dvx"] == pytest.approx(-30, abs=1.5)
                assert bg_no_hijack["dx"] == pytest.approx(55, abs=1.5)

                # 3. 2 background pointers (pointerId 10 & 11) still pinch-zoom cleanly
                pinch_res = js("""(() => {
                  const svg = document.getElementById('gsvg');
                  const r = svg.getBoundingClientRect();
                  const cx = r.left + r.width / 2, cy = r.top + r.height / 2;
                  testNetwork.view = {vx: 0, vy: 0, k: 1};
                  testNetwork.applyView();
                  const nodesBefore = [...testNetwork.map.entries()].map(([n, g]) => [n, g.x, g.y]);
                  const fire = (type, id, x, y) => svg.dispatchEvent(new PointerEvent(type, {
                    bubbles: true, cancelable: true, pointerId: id, pointerType: 'touch', button: 0, clientX: x, clientY: y
                  }));
                  fire('pointerdown', 10, cx - 45, cy);
                  fire('pointerdown', 11, cx + 45, cy);
                  fire('pointermove', 10, cx - 90, cy);
                  fire('pointermove', 11, cx + 90, cy);
                  const kAfter = testNetwork.view.k;
                  fire('pointerup', 10, cx - 90, cy);
                  fire('pointerup', 11, cx + 90, cy);
                  const nodesAfter = [...testNetwork.map.entries()].map(([n, g]) => [n, g.x, g.y]);
                  return {kAfter, nodesSame: JSON.stringify(nodesBefore) === JSON.stringify(nodesAfter), bgLeft: testNetwork.bgPointers.size};
                })()""")
                assert pinch_res["kAfter"] == pytest.approx(2.0, abs=0.05)
                assert pinch_res["nodesSame"] is True
                assert pinch_res["bgLeft"] == 0

                # 4. Single-finger tap on a node without exceeding drag threshold still opens Reader
                js("""(() => {
                  const elA = testNetwork.elements.node.get('Agent0').grp;
                  const m = elA.getScreenCTM();
                  elA.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true, cancelable: true, pointerId: 20, pointerType: 'touch', button: 0, clientX: m.e, clientY: m.f}));
                  elA.dispatchEvent(new PointerEvent('pointerup', {bubbles: true, cancelable: true, pointerId: 20, pointerType: 'touch', button: 0, clientX: m.e, clientY: m.f}));
                })()""")
                wait("document.querySelector('#terminal-sheet').open === true", timeout=6.0)
                js("OrreryMobileTerminal.close()")
            finally:
                if client:
                    client.close()
                if tab:
                    urllib.request.urlopen(cdp + "/json/close/" + tab["id"]).close()
                socket.setdefaulttimeout(old_timeout)


def test_frame_orientation_swap_portrait_and_landscape() -> None:
    got = _node("""
const c = require('./dashboard/network_core.js');
const map = new Map();
const edges = [];
for (let i = 0; i < 8; i++) {
  map.set('N' + i, {x: 120 + i * 30, y: 200 + (i % 2) * 20 - 10, vx: 0, vy: 0});
}
for (let i = 1; i < 8; i++) edges.push({source: 'N0', target: 'N' + i, count: 2});
edges.push({source: 'N1', target: 'N2', count: 1}, {source: 'N3', target: 'N4', count: 1}, {source: 'N5', target: 'N6', count: 1});

function runDims(w, h) {
  const params = {...c.defaults, FRAME: 0.35};
  let lastMove = 99;
  for (let i = 0; i < 150; i++) {
    const cool = i > 120 ? 0.7 : i > 90 ? 0.9 : 1;
    lastMove = c.step(map, edges, [], {w, h}, params, cool);
  }
  const nodes = [...map.values()];
  const xs = nodes.map(n => n.x), ys = nodes.map(n => n.y);
  const bw = Math.max(...xs) - Math.min(...xs), bh = Math.max(...ys) - Math.min(...ys);
  return {
    w, h, bw, bh,
    aspect: bh / (bw || 1),
    lastMove,
    inBounds: Math.min(...xs) >= 0 && Math.max(...xs) <= w && Math.min(...ys) >= 0 && Math.max(...ys) <= h,
  };
}

const portrait1 = runDims(412, 860);
const landscape = runDims(860, 412);
const portrait2 = runDims(412, 860);
console.log(JSON.stringify({portrait1, landscape, portrait2}));
""")
    assert got["portrait1"]["inBounds"] and got["landscape"]["inBounds"] and got["portrait2"]["inBounds"]
    assert got["portrait1"]["lastMove"] < 0.45
    assert got["landscape"]["lastMove"] < 0.45
    assert got["portrait2"]["lastMove"] < 0.45
    assert got["portrait1"]["aspect"] > 1.0
    assert got["landscape"]["aspect"] < 1.0
    assert got["portrait2"]["aspect"] > 1.0
    assert got["portrait1"]["aspect"] > got["landscape"]["aspect"] * 1.5


def test_mobile_frame_zoom_pan_invariance_and_orientation_swap(tmp_path: Path) -> None:
    with _cdp_endpoint(tmp_path) as cdp:
        with serve_reader() as (origin, state):
            sample = state["snapshot"]["agents"][0]
            agents = [dict(sample, name=f"Agent{i}", ctx_used=30) for i in range(6)]
            edges = [dict(source="Agent0", target=f"Agent{i}", kind="to", count=2) for i in range(1, 6)]
            state["snapshot"]["agents"] = agents
            state["snapshot"]["graph"].update(nodes=agents, edges=edges, spawn=[])
            tab = client = None
            old_timeout = socket.getdefaulttimeout()
            socket.setdefaulttimeout(30)
            try:
                tab = json.load(
                    urllib.request.urlopen(
                        urllib.request.Request(cdp + "/json/new?about:blank", method="PUT")
                    )
                )
                client = _WebSocket(tab["webSocketDebuggerUrl"])
                for method in ("Page.enable", "Runtime.enable", "Network.enable"):
                    client.call(method)
                client.call("Network.setCacheDisabled", cacheDisabled=True)
                client.call("Emulation.setFocusEmulationEnabled", enabled=True)
                client.call(
                    "Emulation.setDeviceMetricsOverride",
                    width=390,
                    height=844,
                    deviceScaleFactor=2,
                    mobile=True,
                )
                client.call("Page.navigate", url=origin + "/")

                def js(expr: str):
                    res = client.call(
                        "Runtime.evaluate",
                        expression=expr,
                        returnByValue=True,
                        awaitPromise=True,
                    )
                    assert not res.get("exceptionDetails"), res
                    return res.get("result", {}).get("value")

                def wait(expr: str, timeout: float = 10.0) -> None:
                    deadline = time.monotonic() + timeout
                    while time.monotonic() < deadline:
                        if js(expr):
                            return
                        time.sleep(0.03)
                    raise AssertionError(f"Timed out waiting for: {expr}")

                wait("typeof OrreryMobileNetwork!=='undefined'")
                js(
                    "window.testNetwork=null;"
                    "const orig=OrreryMobileNetwork.prototype.update;"
                    "OrreryMobileNetwork.prototype.update=function(...a){testNetwork=this;return orig.apply(this,a);};"
                    "document.dispatchEvent(new Event('visibilitychange'));"
                )
                wait("testNetwork && testNetwork.agents.length === 6", timeout=12.0)
                js("testNetwork.mode='all';testNetwork.renderKey='';testNetwork.update(testNetwork.snapshot);")
                wait("testNetwork.raf === 0", timeout=12.0)

                # Zoom in and pan sharply: world() and step() forces must be bit-for-bit invariant
                zoom_pan_res = js("""(() => {
                  const frameBefore = testNetwork.world();
                  const refMap = new Map([...testNetwork.map].map(([k, g]) => [k, {...g}]));
                  for (let i = 0; i < 20; i++) {
                    OrreryNetworkCore.step(refMap, testNetwork.edges, testNetwork.spawn, frameBefore, testNetwork.params, 0.7);
                  }
                  testNetwork.zoom(2.4);
                  testNetwork.view.vx += 180;
                  testNetwork.view.vy -= 120;
                  testNetwork.applyView();
                  const frameAfter = testNetwork.world();
                  const ranOnZoomPan = testNetwork.raf !== 0;
                  for (let i = 0; i < 20; i++) {
                    OrreryNetworkCore.step(testNetwork.map, testNetwork.edges, testNetwork.spawn, frameAfter, testNetwork.params, 0.7);
                  }
                  let maxDrift = 0;
                  for (const [k, g] of testNetwork.map) {
                    const r = refMap.get(k);
                    maxDrift = Math.max(maxDrift, Math.hypot(g.x - r.x, g.y - r.y));
                  }
                  return {
                    frameSame: frameBefore.w === frameAfter.w && frameBefore.h === frameAfter.h,
                    portraitFrame: frameBefore.w < frameBefore.h,
                    ranOnZoomPan,
                    maxDrift,
                    frameParam: testNetwork.params.FRAME,
                  };
                })()""")
                assert zoom_pan_res["frameParam"] == 0.35
                assert zoom_pan_res["portraitFrame"] is True
                assert zoom_pan_res["frameSame"] is True
                assert zoom_pan_res["ranOnZoomPan"] is False
                assert zoom_pan_res["maxDrift"] == 0.0

                # Rotate viewport to landscape (844x390): container resize swaps frame bounds & wakes sim
                client.call(
                    "Emulation.setDeviceMetricsOverride",
                    width=844,
                    height=390,
                    deviceScaleFactor=2,
                    mobile=True,
                )
                js("window.dispatchEvent(new Event('resize'));")
                wait("testNetwork.world().w > testNetwork.world().h && testNetwork.raf === 0", timeout=12.0)
                rot_res = js("""(() => {
                  const w = testNetwork.world();
                  const nodes = [...testNetwork.map.values()];
                  return {
                    w: w.w, h: w.h,
                    inBounds: nodes.every(g => g.x >= 0 && g.x <= w.w && g.y >= 0 && g.y <= w.h),
                  };
                })()""")
                assert rot_res["w"] > rot_res["h"]
                assert rot_res["inBounds"] is True
            finally:
                if client:
                    client.close()
                if tab:
                    urllib.request.urlopen(cdp + "/json/close/" + tab["id"]).close()
                socket.setdefaulttimeout(old_timeout)
