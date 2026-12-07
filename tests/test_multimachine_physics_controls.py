"""Tests for multi-machine physics parameters, intra-cloud spacing, and PC/Mobile settings."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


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


def test_js_syntax_for_core_and_mobile_network_view() -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is unavailable")
    subprocess.run(
        [node, "--check", "dashboard/network_core.js", "dashboard/mobile/network_view.js"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )


def test_network_core_exposes_five_multimachine_parameters_and_formatters() -> None:
    got = _node("""
const c = require('./dashboard/network_core.js');
const bindings = Object.fromEntries(
  Object.keys(c.defaults).map(k => [k, {get: () => c.defaults[k], set() {}}])
);
const tuned = c.tuning(bindings);
const formatted = Object.fromEntries(
  Object.keys(c.parameters).map(k => [k, tuned[k].fmt(c.defaults[k])])
);
console.log(JSON.stringify({
  defaults: c.defaults,
  parameters: c.parameters,
  formatted,
  tunedMulti: Object.fromEntries(Object.keys(tuned).map(k => [k, tuned[k].multiMachine])),
}));
""")
    expected_defaults = {
        "MGAP": 72,
        "MREPEL": 0.008,
        "MCOHESION": 0.14,
        "XLEN": 1.6,
        "XSPRING": 0.25,
    }
    for key, val in expected_defaults.items():
        assert got["defaults"][key] == val
        param = got["parameters"][key]
        assert param["multiMachine"] is True
        assert param["apply"] == "force"
        assert got["tunedMulti"][key] is True

    assert got["formatted"]["MGAP"] == "72"
    assert got["formatted"]["MREPEL"] == "0.008"
    assert got["formatted"]["MCOHESION"] == "0.14"
    assert got["formatted"]["XLEN"] == "×1.6"
    assert got["formatted"]["XSPRING"] == "0.25"

    for base_key in ("NSIZE", "L", "LWMUL", "KR", "GR", "KS"):
        assert got["parameters"][base_key].get("multiMachine") is not True
        assert got["tunedMulti"][base_key] is False


def test_multimachine_parameters_measurably_affect_forces_and_separation() -> None:
    got = _node("""
const c = require('./dashboard/network_core.js');

function makeGraph() {
  const map = new Map([
    ['LocalA', {x: 420, y: 280, vx: 0, vy: 0, machineId: 'peer-a', machineTone: 'local', isRemote: false}],
    ['LocalB', {x: 450, y: 310, vx: 0, vy: 0, machineId: 'peer-a', machineTone: 'local', isRemote: false}],
    ['RemoteA@host-b', {x: 550, y: 280, vx: 0, vy: 0, machineId: 'peer-b', machineTone: 'peer-a', isRemote: true}],
    ['RemoteB@host-b', {x: 580, y: 310, vx: 0, vy: 0, machineId: 'peer-b', machineTone: 'peer-a', isRemote: true}],
  ]);
  const edges = [{source: 'LocalA', target: 'RemoteA@host-b', count: 2}];
  return {map, edges};
}

function runSteps(override, steps = 150) {
  const {map, edges} = makeGraph();
  const params = {...c.defaults, ...override};
  let lastMove = 99;
  for (let i = 0; i < steps; i++) {
    const cool = i > 120 ? 0.7 : i > 90 ? 0.9 : 1;
    lastMove = c.step(map, edges, [], {w: 1000, h: 600}, params, cool);
  }
  const nodes = [...map.values()];
  const finite = nodes.every(n => Number.isFinite(n.x) && Number.isFinite(n.y) && Number.isFinite(n.vx) && Number.isFinite(n.vy)) && Number.isFinite(lastMove);
  const localCx = (map.get('LocalA').x + map.get('LocalB').x) / 2;
  const remoteCx = (map.get('RemoteA@host-b').x + map.get('RemoteB@host-b').x) / 2;
  const crossDist = Math.hypot(
    map.get('RemoteA@host-b').x - map.get('LocalA').x,
    map.get('RemoteA@host-b').y - map.get('LocalA').y
  );
  const intraSpread = Math.hypot(
    map.get('LocalB').x - map.get('LocalA').x,
    map.get('LocalB').y - map.get('LocalA').y
  );
  return {finite, lastMove, centroidSep: remoteCx - localCx, crossDist, intraSpread};
}

// Single-step force response check for MREPEL when clouds overlap
function singleStepRepel(mrepel) {
  const {map, edges} = makeGraph();
  c.step(map, edges, [], {w: 1000, h: 600}, {...c.defaults, MREPEL: mrepel}, 1);
  return {
    localX: map.get('LocalA').x,
    remoteX: map.get('RemoteA@host-b').x,
    finite: Number.isFinite(map.get('LocalA').x) && Number.isFinite(map.get('RemoteA@host-b').x),
  };
}

// Caller passing only {L, KR, GR, KS} falls back to defaults cleanly
const fallbackMap = makeGraph();
const fallbackMove = c.step(fallbackMap.map, fallbackMap.edges, [], {w: 1000, h: 600}, {L: 110, KR: 2600, GR: 0.012, KS: 0.012}, 1);

console.log(JSON.stringify({
  mgapLow: runSteps({MGAP: 20}),
  mgapHigh: runSteps({MGAP: 200}),
  xlenLow: runSteps({XLEN: 0.8, XSPRING: 0.9}),
  xlenHigh: runSteps({XLEN: 3.2, XSPRING: 0.9}),
  xspringLow: runSteps({XLEN: 0.8, XSPRING: 0.05}),
  xspringHigh: runSteps({XLEN: 0.8, XSPRING: 1.0}),
  cohesionLow: runSteps({MCOHESION: 0.0}),
  cohesionHigh: runSteps({MCOHESION: 0.5}),
  repelLow: singleStepRepel(0.001),
  repelHigh: singleStepRepel(0.025),
  fallbackMove,
}));
""")
    for key in (
        "mgapLow", "mgapHigh", "xlenLow", "xlenHigh",
        "xspringLow", "xspringHigh", "cohesionLow", "cohesionHigh",
    ):
        assert got[key]["finite"] is True
        assert got[key]["lastMove"] < 0.45

    assert got["mgapHigh"]["centroidSep"] - got["mgapLow"]["centroidSep"] > 80.0
    assert got["xlenHigh"]["crossDist"] > got["xlenLow"]["crossDist"] + 40.0
    assert got["xspringHigh"]["crossDist"] < got["xspringLow"]["crossDist"] - 15.0
    assert got["cohesionHigh"]["intraSpread"] < got["cohesionLow"]["intraSpread"] - 5.0
    assert got["repelLow"]["finite"] and got["repelHigh"]["finite"]
    assert (got["repelHigh"]["remoteX"] - got["repelHigh"]["localX"]) > (
        got["repelLow"]["remoteX"] - got["repelLow"]["localX"]
    )
    assert isinstance(got["fallbackMove"], (int, float)) and got["fallbackMove"] > 0


def test_default_multimachine_six_sibling_cluster_avoids_label_overlaps() -> None:
    got = _node("""
const c = require('./dashboard/network_core.js');
const map = new Map();
map.set('HubLead', {x: 300, y: 300, vx: 0, vy: 0, machineId: 'm-a', machineTone: 'local', isRemote: false});
const spawn = [], edges = [];
for (let i = 0; i < 6; i++) {
  const name = 'WorkerNode' + (i + 1) + 'Agent';
  const th = i * 2.3999632297, r = 35 + Math.sqrt(i + 1) * 17;
  map.set(name, {x: 300 + Math.cos(th) * r, y: 300 + Math.sin(th) * r, vx: 0, vy: 0, machineId: 'm-a', machineTone: 'local', isRemote: false});
  spawn.push({source: 'HubLead', target: name, count: 1});
  if (i < 2) edges.push({source: name, target: 'RemoteHub@host-b', count: 2});
}
map.set('RemoteHub@host-b', {x: 700, y: 300, vx: 0, vy: 0, machineId: 'm-b', machineTone: 'peer-a', isRemote: true});
edges.push({source: 'HubLead', target: 'RemoteHub@host-b', count: 2});

let lastMove = 99;
for (let i = 0; i < 150; i++) {
  lastMove = c.step(map, edges, spawn, {w: 1000, h: 600}, c.defaults, i > 120 ? 0.7 : i > 90 ? 0.9 : 1);
}
const local = [...map.entries()].filter(([, g]) => g.machineId === 'm-a').map(([k, g]) => ({k, x: g.x, y: g.y}));
let minDist = Infinity, collisions = 0;
for (let i = 0; i < local.length; i++) {
  for (let j = i + 1; j < local.length; j++) {
    const dx = Math.abs(local[i].x - local[j].x);
    const dy = Math.abs(local[i].y - local[j].y);
    minDist = Math.min(minDist, Math.hypot(dx, dy));
    const portraitHit = dx < 36 && dy < 36;
    const labelHit = dx < 96 && dy < 16;
    const labelPortraitHit = dx < 60 && dy < 46;
    if (portraitHit || labelHit || labelPortraitHit) collisions++;
  }
}
console.log(JSON.stringify({lastMove, minDist, collisions}));
""")
    assert got["lastMove"] < 0.45
    assert got["minDist"] >= 72.0
    assert got["collisions"] == 0


def test_pc_and_mobile_wire_multimachine_settings_independently_and_hide_on_single_machine(tmp_path: Path) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is unavailable")

    html = (ROOT / "dashboard/index.html").read_text(encoding="utf-8")
    for idx, src in enumerate(
        b
        for a, b in re.findall(r"<script([^>]*)>(.*?)</script>", html, re.S)
        if "src=" not in a and "application/json" not in a and b.strip()
    ):
        p = tmp_path / f"pc_inline_{idx}.js"
        p.write_text(src, encoding="utf-8")
        subprocess.run([node, "--check", str(p)], check=True, capture_output=True, text=True, timeout=15)

    # PC markup and wiring checks
    assert ".st-row[hidden]{display:none}" in html
    for key in ("MGAP", "MREPEL", "MCOHESION", "XLEN", "XSPRING"):
        assert f'data-p="{key}" data-multimachine-param="1" hidden' in html
        assert f"{key}:{{get:()=>" in html
    assert "MGAP,MREPEL,MCOHESION,XLEN,XSPRING" in html
    assert "localStorage.setItem('agentdash.netparams'" in html

    # Execute PC control helpers with mocked DOM + storage to test persistence, reset, and hiding
    pc_helpers = re.search(
        r"const NETP_DEF=window\.OrreryNetworkCore\.defaults;.*?catch\(e\)\{\}\s*\}\)\(\);",
        html,
        re.S,
    )
    pc_ctl = re.search(
        r"const NC_CFG=window\.OrreryNetworkCore\.tuning\(.*?\ninitNetCtl\(\);",
        html,
        re.S,
    )
    assert pc_helpers is not None and pc_ctl is not None

    pc_got = _node(f"""
const fs = require('fs');
const core = require('./dashboard/network_core.js');
const store = new Map([['agentdash.netparams', JSON.stringify({{MGAP: 140, XLEN: 2.4}})]]);
class El {{
  constructor(tag, attrs = {{}}) {{
    this.tag = tag; this.attrs = {{...attrs}}; this.children = [];
    this.dataset = {{}}; this.hidden = false; this.value = ''; this.textContent = '';
    this.listeners = {{}}; this.style = {{setProperty(){{}}}};
    for (const [k, v] of Object.entries(attrs)) {{
      if (k.startsWith('data-')) {{
        const camel = k.slice(5).replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
        this.dataset[camel] = v;
      }}
    }}
    if ('hidden' in attrs) this.hidden = true;
  }}
  addEventListener(ev, fn) {{ (this.listeners[ev] ||= []).push(fn); }}
  querySelector(sel) {{ return this.children.find(c => sel === 'input' ? c.tag === 'input' : c.attrs.class === sel.slice(1)) || null; }}
  querySelectorAll(sel) {{
    if (sel === '.st-row') return this.children;
    if (sel === '.st-row[data-multimachine-param="1"]') return this.children.filter(c => c.dataset.multimachineParam === '1');
    return [];
  }}
}}
const nctlRows = new El('div', {{id: 'nctl-rows'}});
for (const [k, p] of Object.entries(core.parameters)) {{
  const attrs = {{class: 'st-row', 'data-p': k}};
  if (p.multiMachine) {{ attrs['data-multimachine-param'] = '1'; attrs.hidden = ''; }}
  const row = new El('div', attrs);
  const val = new El('span', {{class: 'val'}});
  const inp = new El('input', {{min: String(p.min), max: String(p.max), step: String(p.step)}});
  inp.min = String(p.min); inp.max = String(p.max); inp.step = String(p.step);
  row.children.push(val, inp);
  nctlRows.children.push(row);
}}
const resetBtn = new El('button', {{id: 'nc-reset'}});
global.window = {{OrreryNetworkCore: core}};
global.localStorage = {{getItem: k => store.get(k) ?? null, setItem: (k, v) => store.set(k, v)}};
global.location = {{search: ''}};
global.document = {{getElementById: id => id === 'nctl-rows' ? nctlRows : id === 'nc-reset' ? resetBtn : null}};
let gmap = new Map([['LocalA', {{x: 100, y: 100, machineId: 'm-a'}}]]);
let gedges = [], gspawn = [], netBooted = true, simHot = 0, runCount = 0, buildCount = 0;
function buildEls() {{ buildCount++; }}
function runSim() {{ runCount++; }}
function paint() {{}}
function notifyTourAction() {{}}
{pc_helpers.group(0)}
{pc_ctl.group(0)}

const hiddenSingle = nctlRows.children.filter(r => r.dataset.multimachineParam === '1').every(r => r.hidden === true);
const loadedMgap = MGAP;
const loadedXlen = XLEN;

// Transition to multi-machine graph
gmap.set('RemoteA@host-b', {{x: 500, y: 100, machineId: 'm-b'}});
syncMultiMachineControls({{configured: true, machines: [{{id: 'm-a', shareable: true}}, {{id: 'm-b', shareable: true}}]}});
const visibleMulti = nctlRows.children.filter(r => r.dataset.multimachineParam === '1').every(r => r.hidden === false);

// Change MGAP slider -> wakes sim + persists
const mgapRow = nctlRows.children.find(r => r.dataset.p === 'MGAP');
const mgapInp = mgapRow.querySelector('input');
mgapInp.value = '192';
mgapInp.listeners.input[0]();
const afterInput = {{MGAP, simHot, runCount, saved: JSON.parse(store.get('agentdash.netparams')).MGAP}};

// Transition back to single-machine
gmap.delete('RemoteA@host-b');
syncMultiMachineControls({{configured: true, machines: [{{id: 'm-a', shareable: true}}]}});
const hiddenBackSingle = nctlRows.children.filter(r => r.dataset.multimachineParam === '1').every(r => r.hidden === true);

// Reset restores defaults
resetBtn.listeners.click[0]();
const afterReset = {{MGAP, XLEN, saved: JSON.parse(store.get('agentdash.netparams'))}};

console.log(JSON.stringify({{hiddenSingle, loadedMgap, loadedXlen, visibleMulti, afterInput, hiddenBackSingle, afterReset}}));
""")
    assert pc_got["hiddenSingle"] is True
    assert pc_got["loadedMgap"] == 140 and pc_got["loadedXlen"] == 2.4
    assert pc_got["visibleMulti"] is True
    assert pc_got["afterInput"]["MGAP"] == 192
    assert pc_got["afterInput"]["simHot"] >= 60 and pc_got["afterInput"]["runCount"] >= 1
    assert pc_got["afterInput"]["saved"] == 192
    assert pc_got["hiddenBackSingle"] is True
    assert pc_got["afterReset"]["MGAP"] == 72 and pc_got["afterReset"]["XLEN"] == 1.6
    assert pc_got["afterReset"]["saved"]["MGAP"] == 72

    # Mobile persistence, hiding, immediate re-sim, and reset checks
    mob_got = _node("""
const fs = require('fs');
const core = require('./dashboard/network_core.js');
const store = new Map([['orrery.mobile.network', JSON.stringify({MGAP: 160, XSPRING: 0.6})]]);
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
    const parts = sel.split(',').map(s => s.trim()), out = [];
    const match = (el, p) => p === el.tag ? true : p.startsWith('.') ? el.classList.contains(p.slice(1)) || String(el.attrs.class || '').split(/\\s+/).includes(p.slice(1)) : false;
    (function walk(el) { for (const ch of el.children) { if (parts.some(p => match(ch, p))) out.push(ch); walk(ch); } })(this);
    return out;
  }
  getBoundingClientRect() { return {width: 390, height: 600, left: 0, top: 0}; }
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
let rafCount = 0;
global.requestAnimationFrame = () => ++rafCount;
eval(fs.readFileSync('./dashboard/mobile/network_view.js', 'utf8'));

const nv = new window.OrreryMobileNetwork();
const rows = byId.get('nctl-rows').children;
const multiRows = rows.filter(r => r.dataset.multimachine === '1');
const initialHidden = multiRows.length === 5 && multiRows.every(r => r.hidden === true);
const loaded = {MGAP: nv.params.MGAP, XSPRING: nv.params.XSPRING};

const baseSnap = {
  agents: [{name: 'Alpha', running: true, state: 'run', act_state: 'work'}],
  graph: {edges: [], spawn: []},
  sources: {mail: {status: 'available'}, agents: {status: 'available', observed_at: 1}, graph: {status: 'available', observed_at: 1}},
  timeline: {edges_truncated: false},
};

// Single machine -> stays hidden
nv.peerFetchedAt = Date.now();
nv.peerSnap = {configured: true, machines: [{id: 'm-a', name: 'host-a', slug: 'host-a', isLocal: true, shareable: true}], agents: [], messages: []};
nv.update(baseSnap);
const hiddenOnOne = multiRows.every(r => r.hidden === true);

// Multi-machine -> becomes visible
nv.peerSnap = {
  configured: true,
  machines: [
    {id: 'm-a', name: 'host-a', slug: 'host-a', isLocal: true, shareable: true},
    {id: 'm-b', name: 'host-b', slug: 'host-b', isLocal: false, shareable: true},
  ],
  agents: [{name: 'RemoteA', qualified_name: 'RemoteA@host-b', machine_id: 'm-b', machine_slug: 'host-b', isLocal: false, shareable: true, running: true}],
  messages: [{delivery_state: 'delivered', shareable: true, sender_party: {name: 'Alpha', machine_id: 'm-a', isLocal: true}, recipients: [{name: 'RemoteA', machine_id: 'm-b', isLocal: false}]}],
};
nv.update(baseSnap);
const visibleOnTwo = multiRows.every(r => r.hidden === false);

// Slider change wakes sim + persists to Mobile key
nv.raf = 0; nv.hot = 0;
const rafBefore = rafCount;
const xlenRow = rows.find(r => r.dataset.p === 'XLEN');
const xlenInp = xlenRow.querySelector('input');
xlenInp.value = '2.7';
xlenInp.listeners.input[0]();
const afterSlide = {
  XLEN: nv.params.XLEN,
  hot: nv.hot,
  rafDelta: rafCount - rafBefore,
  saved: JSON.parse(store.get('orrery.mobile.network')).XLEN,
  pcUntouched: store.get('agentdash.netparams') ?? null,
};

// Reset restores defaults
byId.get('nc-reset').onclick();
const afterReset = {
  MGAP: nv.params.MGAP,
  XLEN: nv.params.XLEN,
  XSPRING: nv.params.XSPRING,
  saved: JSON.parse(store.get('orrery.mobile.network')),
};

// Back to single machine -> hides again
nv.peerSnap = null;
nv.update(baseSnap);
const hiddenAfterClear = multiRows.every(r => r.hidden === true);

console.log(JSON.stringify({initialHidden, loaded, hiddenOnOne, visibleOnTwo, afterSlide, afterReset, hiddenAfterClear}));
""")
    assert mob_got["initialHidden"] is True
    assert mob_got["loaded"] == {"MGAP": 160, "XSPRING": 0.6}
    assert mob_got["hiddenOnOne"] is True
    assert mob_got["visibleOnTwo"] is True
    assert mob_got["afterSlide"]["XLEN"] == 2.7
    assert mob_got["afterSlide"]["hot"] >= 80 and mob_got["afterSlide"]["rafDelta"] >= 1
    assert mob_got["afterSlide"]["saved"] == 2.7
    assert mob_got["afterSlide"]["pcUntouched"] is None
    assert mob_got["afterReset"]["MGAP"] == 72 and mob_got["afterReset"]["XLEN"] == 1.6 and mob_got["afterReset"]["XSPRING"] == 0.25
    assert mob_got["afterReset"]["saved"]["MGAP"] == 72
    assert mob_got["hiddenAfterClear"] is True
