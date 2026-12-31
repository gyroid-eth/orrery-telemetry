"""Tests for multi-machine physics parameters, intra-cloud spacing, and PC/Mobile settings."""
from __future__ import annotations

import contextlib
import glob
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import pwd
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import pytest

from dashboard import mobile_relay as relay
from _chromium_startup import chromium_tabs
from test_dashboard_help_map import _WebSocket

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
  getAttribute(k) {{ return this.attrs[k] ?? null; }}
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
  getAttribute(k) { return this.attrs[k] ?? null; }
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
global.ResizeObserver = class { observe() {} };
global.MutationObserver = class { observe() {} };
document.documentElement = {dataset: {demoSync: 'ready'}};
document.body = new El('body');
El.prototype.contains = function(node) { for (; node; node = node.parent) if (node === this) return true; return false; };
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


def test_mobile_settings_retries_a_pending_peer_request_only_on_failure() -> None:
    got = _node("""
global.window = {OrreryNetworkCore: require('./dashboard/network_core.js')};
global.ResizeObserver = class { observe() {} };
require('./dashboard/mobile/network_view.js');
const twoMachines = {configured: true, machines: [{id: 'a'}, {id: 'b'}]};
const response = status => ({status, ok: status === 200, json: async () => twoMachines});

async function scenario(force, first, second) {
  const view = Object.create(window.OrreryMobileNetwork.prototype);
  view.map = new Map();
  let visible = false;
  view.syncControls = () => { visible = view.isMultiMachine(); };
  const requests = [];
  global.fetch = () => new Promise(resolve => requests.push(resolve));
  view.pollPeerSnapshot();
  // Reopening settings forces a refresh. Ordinary polls must not queue one.
  view.pollPeerSnapshot(force);
  view.pollPeerSnapshot(force);
  const pending = requests.length;
  requests[0](response(first));
  await new Promise(setImmediate);
  requests[1]?.(response(second));
  await new Promise(setImmediate);
  return {pending, total: requests.length, visible};
}
(async () => console.log(JSON.stringify({
  recovered: await scenario(true, 503, 200),
  failedAgain: await scenario(true, 503, 503),
  succeeded: await scenario(true, 200),
  ordinary: await scenario(false, 503),
})))();
""")
    assert got["recovered"] == {"pending": 1, "total": 2, "visible": True}
    assert got["failedAgain"] == {"pending": 1, "total": 2, "visible": False}
    assert got["succeeded"] == {"pending": 1, "total": 1, "visible": True}
    assert got["ordinary"] == {"pending": 1, "total": 1, "visible": False}


def test_remote_restore_advances_only_one_peer_poll_on_busy() -> None:
    got = _node("""
global.window = {OrreryNetworkCore: require('./dashboard/network_core.js')};
global.ResizeObserver = class { observe() {} };
require('./dashboard/mobile/network_view.js');
let now = 10000;
Date.now = () => now;
async function run(remote, statuses) {
  window.OrreryMobileTerminal = {restoringPeer: () => remote};
  const view = Object.create(window.OrreryMobileNetwork.prototype);
  view.syncControls = () => {};
  const calls = [];
  let count = 0;
  global.fetch = async () => {
    const status = statuses[count++] ?? 503;
    return {status, ok:status === 200, json:async () => ({configured:true})};
  };
  for (let i=0;i<4;i++) {
    view.pollPeerSnapshot();
    await new Promise(setImmediate);
    calls.push(count);
    now += 13000;
  }
  return calls;
}
(async () => console.log(JSON.stringify({
  local:await run(false, []), down:await run(true, []),
  recovered:await run(true, [503,200]), healthy:await run(true, [200,200,200,200])
})))();
""")
    assert got["local"] == got["healthy"] == [1, 2, 3, 4]
    assert got["down"] == got["recovered"] == [2, 2, 3, 4]


def _find_chrome() -> str | None:
    configured = os.environ.get("AGENTSTACK_CHROME")
    if configured:
        return configured
    homes = [Path.home()]
    try:
        pw_home = Path(pwd.getpwuid(os.getuid()).pw_dir)
        if pw_home not in homes:
            homes.append(pw_home)
    except KeyError:
        pass
    candidates: list[str | None] = []
    for home in homes:
        for cache_root in (home / "Library/Caches/ms-playwright", home / ".cache/ms-playwright"):
            candidates.extend(
                sorted(
                    glob.glob(str(cache_root / "chromium_headless_shell-*" / "chrome-headless-shell-*" / "chrome-headless-shell")),
                    reverse=True,
                )
            )
            candidates.extend(
                sorted(
                    glob.glob(str(cache_root / "chromium-*" / "chrome-*" / "chrome")),
                    reverse=True,
                )
            )
    candidates.extend(
        [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            shutil.which("chromium"),
            shutil.which("chromium-browser"),
            shutil.which("google-chrome"),
        ]
    )
    return next((str(c) for c in candidates if c and Path(c).is_file()), None)


def _free_port() -> int:
    with contextlib.closing(socket.socket()) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextlib.contextmanager
def _isolated_mobile_relay(peer_snap_fn):
    class UpstreamHandler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def _json(self, data: dict, status: int = 200) -> None:
            body = json.dumps(data).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            now = int(time.time())
            if self.path == "/api/agents":
                return self._json(
                    {
                        "agents": [
                            {
                                "name": "Alpha",
                                "running": True,
                                "state": "run",
                                "act_state": "work",
                                "retired": False,
                                "provider": "openai",
                                "model": "gpt-5",
                                "last_active": now,
                            }
                        ],
                        "observed_at": now,
                    }
                )
            if self.path.startswith("/api/graph"):
                return self._json(
                    {
                        "nodes": [
                            {
                                "name": "Alpha",
                                "running": True,
                                "state": "run",
                                "act_state": "work",
                                "retired": False,
                            }
                        ],
                        "edges": [],
                        "spawn": [],
                        "observed_at": now,
                    }
                )
            if self.path.startswith("/api/mobile-mail"):
                return self._json({"events": [], "edges": [], "observed_at": now})
            if self.path == "/api/peer-snapshot":
                status, payload = peer_snap_fn()
                return self._json(payload, status=status)
            if self.path == "/api/quotas":
                return self._json({"providers": {}, "observed_at": now})
            if self.path == "/telemetry/demo":
                return self._json({"version": 1, "on": False, "words": [], "identity": None})
            self.send_response(404)
            self.end_headers()

    upstream = ThreadingHTTPServer(("127.0.0.1", 0), UpstreamHandler)
    upstream_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
    upstream_thread.start()

    public_host = "viewer.example.ts.net:9443"
    owner_login = "owner@example.test"
    cfg = relay.Config(
        owner_login,
        f"https://{public_host}",
        listen_port=_free_port(),
        upstream_port=upstream.server_address[1],
        cockpit_port=upstream.server_address[1],
    )
    relay_srv = relay.make_server(cfg, test_port=0)
    relay_thread = threading.Thread(target=relay_srv.serve_forever, daemon=True)
    relay_thread.start()

    class ProxyHandler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def _forward(self):
            length = int(self.headers.get("Content-Length") or "0")
            body = self.rfile.read(length) if length else None
            con = http.client.HTTPConnection("127.0.0.1", relay_srv.server_address[1], timeout=10)
            try:
                hdrs = {"Host": public_host, "Tailscale-User-Login": owner_login}
                if self.command == "POST":
                    hdrs["Origin"] = f"https://{public_host}"
                for k in ("Content-Type", "Content-Length", "Accept"):
                    if self.headers.get(k):
                        hdrs[k] = self.headers.get(k)
                con.request(self.command, self.path, body=body, headers=hdrs)
                resp = con.getresponse()
                data = resp.read()
                self.send_response(resp.status)
                for k, v in resp.getheaders():
                    if k.lower() in ("transfer-encoding", "connection"):
                        continue
                    self.send_header(k, v)
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(data)
            finally:
                con.close()

        do_GET = _forward
        do_HEAD = _forward
        do_POST = _forward

    proxy = ThreadingHTTPServer(("127.0.0.1", 0), ProxyHandler)
    proxy_thread = threading.Thread(target=proxy.serve_forever, daemon=True)
    proxy_thread.start()
    try:
        yield f"http://127.0.0.1:{proxy.server_address[1]}"
    finally:
        proxy.shutdown()
        proxy.server_close()
        proxy_thread.join(timeout=2)
        relay_srv.shutdown()
        relay_srv.server_close()
        relay_thread.join(timeout=2)
        upstream.shutdown()
        upstream.server_close()
        upstream_thread.join(timeout=2)


@contextlib.contextmanager
def _mobile_chromium_page(origin: str, width: int = 412, height: int = 860):
    chrome = _find_chrome()
    if not chrome:
        pytest.skip("Chromium is unavailable")
    client = None
    old_timeout = socket.getdefaulttimeout()
    socket.setdefaulttimeout(20)
    try:
        with chromium_tabs(
            lambda cdp_port, profile: [
                chrome,
                "--headless=new",
                "--no-sandbox",
                "--disable-gpu",
                "--use-mock-keychain",
                "--password-store=basic",
                f"--remote-debugging-port={cdp_port}",
                f"--user-data-dir={profile}",
                "about:blank",
            ],
            _free_port,
            prefix="orrery-mobile-physics-",
        ) as tabs:
            page = next(t for t in tabs if t["type"] == "page")
            client = _WebSocket(page["webSocketDebuggerUrl"])
            client.call("Page.enable")
            client.call("Runtime.enable")
            client.call("Network.enable")
            client.call("Network.setCacheDisabled", cacheDisabled=True)
            client.call("Emulation.setFocusEmulationEnabled", enabled=True)
            client.call("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=2, mobile=True)
            client.call("Page.navigate", url=origin + "/")

            def js(expr: str):
                res = client.call("Runtime.evaluate", expression=expr, returnByValue=True, awaitPromise=True)
                assert not res.get("exceptionDetails"), res
                return res.get("result", {}).get("value")

            def wait(expr: str, timeout: float = 10.0):
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    if js(expr):
                        return
                    time.sleep(0.05)
                raise AssertionError(f"Timed out waiting for: {expr}")

            wait("typeof window.OrreryMobileGraph !== 'undefined' && document.querySelectorAll('#gsvg .node').length >= 1", timeout=15.0)
            yield js, wait
    finally:
        if client is not None:
            client.close()
        socket.setdefaulttimeout(old_timeout)


def test_real_mobile_page_shows_multimachine_physics_rows_on_two_machines_and_hides_on_single() -> None:
    expected_labels = [
        ("MGAP", "Machine gap"),
        ("MREPEL", "Machine repel"),
        ("MCOHESION", "Cloud cohesion"),
        ("XLEN", "Cross link length"),
        ("XSPRING", "Cross link spring"),
    ]
    two_machine_snap = {
        "configured": True,
        "machines": [
            {"id": "m-a", "name": "host-a", "slug": "host-a", "glyph": "◆", "glyph_id": "diamond", "color": "#f2b65a", "tone_token": "local", "isLocal": True, "shareable": True},
            {"id": "m-b", "name": "host-b", "slug": "host-b", "glyph": "▲", "glyph_id": "triangle", "color": "#68b6d6", "tone_token": "peer-a", "isLocal": False, "shareable": True},
        ],
        "agents": [
            {"name": "RemoteA", "qualified_name": "RemoteA@host-b", "machine_id": "m-b", "machine_slug": "host-b", "isLocal": False, "shareable": True, "running": True, "act_state": "work"}
        ],
        "messages": [
            {"delivery_state": "delivered", "shareable": True, "sender_party": {"name": "Alpha", "machine_id": "m-a", "isLocal": True}, "recipients": [{"name": "RemoteA", "machine_id": "m-b", "isLocal": False}]}
        ],
    }

    # Case 1: 2-machine peer-snapshot -> all 5 multi-machine rows visible and non-zero height;
    # also test transient 503 recovery when opening Network settings.
    peer_calls = {"count": 0}

    def flaky_then_two_machines():
        peer_calls["count"] += 1
        if peer_calls["count"] == 1:
            return 503, {"error": "peer_snapshot_unavailable"}
        return 200, two_machine_snap

    with _isolated_mobile_relay(flaky_then_two_machines) as origin:
        with _mobile_chromium_page(origin, width=412, height=860) as (js, wait):
            # Opening Network settings after initial 503 triggers retry and shows all 5 rows
            js("document.getElementById('settings-btn').click()")
            wait(
                "document.getElementById('settings').hidden === false && "
                "['MGAP','MREPEL','MCOHESION','XLEN','XSPRING'].every(k => "
                "document.querySelector(`.st-row[data-p=\"${k}\"]`)?.hidden === false)"
            )
            multi_info = js("""(() => {
                const st = document.getElementById('settings');
                return {
                    settingsHidden: st.hidden,
                    drawerHeight: st.getBoundingClientRect().height,
                    rows: ['MGAP','MREPEL','MCOHESION','XLEN','XSPRING'].map(k => {
                        const r = document.querySelector(`.st-row[data-p="${k}"]`);
                        return {
                            key: k,
                            exists: Boolean(r),
                            label: r?.querySelector('.lab')?.textContent || '',
                            hidden: r?.hidden,
                            display: r ? getComputedStyle(r).display : '',
                            height: r ? r.getBoundingClientRect().height : 0,
                        };
                    }),
                };
            })()""")
            assert multi_info["settingsHidden"] is False
            assert multi_info["drawerHeight"] > 0
            for row, (exp_key, exp_label) in zip(multi_info["rows"], expected_labels):
                assert row["key"] == exp_key
                assert row["exists"] is True
                assert row["label"] == exp_label
                assert row["hidden"] is False
                assert row["display"] != "none"
                assert row["height"] > 0

    # Case 2: single-machine / unconfigured peer-snapshot -> all 5 multi-machine rows stay hidden
    single_machine_snap = {
        "configured": True,
        "machines": [
            {"id": "m-a", "name": "host-a", "slug": "host-a", "glyph": "◆", "glyph_id": "diamond", "color": "#f2b65a", "tone_token": "local", "isLocal": True, "shareable": True},
        ],
        "agents": [],
        "messages": [],
    }
    for snap in (single_machine_snap, {"configured": False, "machines": [], "agents": [], "messages": []}):
        with _isolated_mobile_relay(lambda s=snap: (200, s)) as origin:
            with _mobile_chromium_page(origin, width=412, height=860) as (js, wait):
                js("document.getElementById('settings-btn').click()")
                wait("document.getElementById('settings').hidden === false")
                single_info = js("""(() => ['MGAP','MREPEL','MCOHESION','XLEN','XSPRING'].map(k => {
                    const r = document.querySelector(`.st-row[data-p="${k}"]`);
                    return {
                        key: k,
                        exists: Boolean(r),
                        hidden: r?.hidden,
                        display: r ? getComputedStyle(r).display : '',
                        height: r ? r.getBoundingClientRect().height : -1,
                    };
                }))()""")
                for row in single_info:
                    assert row["exists"] is True
                    assert row["hidden"] is True
                    assert row["display"] == "none"
                    assert row["height"] == 0
