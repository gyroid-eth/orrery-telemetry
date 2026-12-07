"""Tests for multi-machine Soft Nebula clouds, shared peer merge, and remote agent rendering."""
from __future__ import annotations
import json, re, shutil, subprocess
from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parents[1]


def _node(code: str) -> dict:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is unavailable")
    return json.loads(subprocess.run([node, "-e", code], cwd=ROOT, capture_output=True, text=True, check=True, timeout=15).stdout)


def test_step_separates_two_machines_and_settles_with_centroid_forces() -> None:
    got = _node("""
const c = require('./dashboard/network_core.js');
const map = new Map([
  ['LocalA', {x: 420, y: 280, vx: 0, vy: 0, machineId: 'peer-a', machineTone: 'local', isRemote: false}],
  ['LocalB', {x: 450, y: 310, vx: 0, vy: 0, machineId: 'peer-a', machineTone: 'local', isRemote: false}],
  ['RemoteA@node-b', {x: 550, y: 280, vx: 0, vy: 0, machineId: 'peer-b', machineTone: 'peer-a', isRemote: true}],
  ['RemoteB@node-b', {x: 580, y: 310, vx: 0, vy: 0, machineId: 'peer-b', machineTone: 'peer-a', isRemote: true}],
]);
let lastMove = 99;
for (let i = 0; i < 150; i++) lastMove = c.step(map, [{source: 'LocalA', target: 'RemoteA@node-b', count: 2}], [], {w: 1000, h: 600}, c.defaults, i > 120 ? .7 : i > 90 ? .9 : 1);
console.log(JSON.stringify({lastMove, localAvg: (map.get('LocalA').x + map.get('LocalB').x) / 2, remoteAvg: (map.get('RemoteA@node-b').x + map.get('RemoteB@node-b').x) / 2}));""")
    assert got["remoteAvg"] - got["localAvg"] > 220 and got["lastMove"] < 0.45


def test_merge_peer_snapshot_replaces_shadow_and_merges_edges_and_spawn() -> None:
    got = _node("""
const c = require('./dashboard/network_core.js');
const nodes = [{name: 'LocalA', state: 'run', running: true}, {name: 'CobaltNoether@node-b', state: 'gone', running: false}];
const edges = [{source: 'CobaltNoether@node-b', target: 'LocalA', count: 3}];
const snap = {configured: true,
  machines: [{id: 'm-a', name: 'node-a', slug: 'node-a', glyph: '◆', tone_token: 'local', isLocal: true, shareable: true},
             {id: 'm-b', name: 'node-b', slug: 'node-b', glyph: '▲', tone_token: 'peer-a', isLocal: false, shareable: true}],
  agents: [{name: 'CobaltNoether', qualified_name: 'CobaltNoether@node-b', machine_id: 'm-b', machine_slug: 'node-b', isLocal: false, shareable: true, running: true, provider: 'anthropic', program: 'claude-code', act_state: 'work'},
           {name: 'SwiftBoltzmann', qualified_name: 'SwiftBoltzmann@node-b', machine_id: 'm-b', machine_slug: 'node-b', isLocal: false, shareable: true, running: true, program: 'antigravity', parent_agent: 'CobaltNoether'}],
  messages: [{delivery_state: 'delivered', shareable: true, sender_party: {name: 'CobaltNoether', machine_id: 'm-b', isLocal: false}, recipients: [{name: 'LocalA', machine_id: 'm-a', isLocal: true}]},
             {delivery_state: 'delivered', shareable: true, sender_party: {name: 'LocalA', machine_id: 'm-a', isLocal: true}, recipients: [{name: 'SwiftBoltzmann', machine_id: 'm-b', isLocal: false}]}]};
const m = c.mergePeerSnapshot(nodes, edges, [], snap), off = c.mergePeerSnapshot(nodes, edges, [], {configured: false});
const byKey = Object.fromEntries(m.nodes.map(n => [n.name, n]));
console.log(JSON.stringify({active: m.active, offActive: off.active, keys: m.nodes.map(n => n.name), shadow: byKey['CobaltNoether@node-b'], local: byKey['LocalA'], edges: m.edges, spawn: m.spawn}));""")
    assert got["active"] is True and got["offActive"] is False and got["keys"] == ["LocalA", "CobaltNoether@node-b", "SwiftBoltzmann@node-b"]
    assert got["shadow"]["displayName"] == "CobaltNoether" and got["shadow"]["running"] is True and got["shadow"]["provider"] == "anthropic" and got["local"]["machineId"] == "m-a" and got["local"]["isRemote"] is False
    assert got["edges"] == [{"source": "CobaltNoether@node-b", "target": "LocalA", "count": 3}, {"source": "LocalA", "target": "SwiftBoltzmann@node-b", "count": 1}] and got["spawn"] == [{"source": "CobaltNoether@node-b", "target": "SwiftBoltzmann@node-b", "count": 1}]


def test_build_elements_and_paint_clouds_only_when_machine_tagged() -> None:
    got = _node("""
const c = require('./dashboard/network_core.js');
class El {
  constructor(tag, attrs = {}) { this.tag = this.tagName = tag; this.attrs = {...attrs}; this.children = []; this.dataset = {}; this.textContent = ''; }
  setAttribute(k, v) { this.attrs[k] = String(v); } removeAttribute(k) { delete this.attrs[k]; } addEventListener() {}
  appendChild(e) { if (e.parent) e.parent.children = e.parent.children.filter(x => x !== e); this.children.push(e); e.parent = this; return e; }
  insertBefore(e, ref) { const i = this.children.indexOf(ref); if (i < 0) return this.appendChild(e); this.children.splice(i, 0, e); e.parent = this; return e; }
  get firstChild() { return this.children[0] || null; } get nextSibling() { return this.parent ? this.parent.children[this.parent.children.indexOf(this) + 1] || null : null; }
  remove() { if (this.parent) this.parent.children = this.parent.children.filter(x => x !== this); } querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  querySelectorAll(sel) {
    const parts = sel.split(',').map(s => s.trim()), out = [];
    const match = (el, p) => p === 'defs' ? el.tag === 'defs' : p.startsWith('.') ? String(el.attrs.class || '').split(/\\s+/).includes(p.slice(1)) : p === '[data-peer-cloud-def="1"]' ? el.attrs['data-peer-cloud-def'] === '1' : false;
    (function walk(el) { for (const ch of el.children) { if (parts.some(p => match(ch, p))) out.push(ch); walk(ch); } })(this);
    return out;
  }
}
global.document = {createElementNS: (_, t) => new El(t)};
const render = (n) => new El('g', {class: 'node', name: n}), svgT = new El('svg'), svgP = new El('svg');
c.createDefs(svgT); c.createDefs(svgP);
const tagged = new Map([['A', {x: 200, y: 300, state: 'run', machineId: 'm-a', machineName: 'node-a', machineGlyph: '◆', machineTone: 'local', isRemote: false}], ['B@node-b', {x: 700, y: 300, state: 'run', machineId: 'm-b', machineName: 'node-b', machineGlyph: '▲', machineTone: 'peer-a', isRemote: true}]]);
const elsT = c.buildElements(svgT, tagged, [], [], {widthMultiplier: 1, render}); c.paint(tagged, elsT, 13);
const plain = new Map([['A', {x: 200, y: 300, state: 'run'}]]);
const elsP = c.buildElements(svgP, plain, [], [], {widthMultiplier: 1, render}); c.paint(plain, elsP, 13);
console.log(JSON.stringify({layers: svgT.querySelectorAll('.peer-clouds-layer').length, afterDefs: svgT.children[0].tag === 'defs' && svgT.children[1].attrs.class === 'peer-clouds-layer', clouds: svgT.querySelectorAll('.peer-cloud').length, labels: elsT.clouds.map(cl => cl.text.textContent), veilCx: elsT.clouds.map(cl => cl.veil.attrs.cx), plainLayers: svgP.querySelectorAll('.peer-clouds-layer').length, plainClouds: elsP.clouds.length, fitK: c.fit(tagged, {w: 1000, h: 600}).k}));""")
    assert got["layers"] == 1 and got["afterDefs"] is True and got["clouds"] == 2 and got["labels"] == ["◆ node-a", "▲ node-b"]
    assert got["veilCx"] == ["200.0", "700.0"] and got["plainLayers"] == 0 and got["plainClouds"] == 0 and 0.3 <= got["fitK"] <= 2.0


def test_network_node_remote_display_name_portrait_and_provider_fallbacks() -> None:
    src = (ROOT / "dashboard/local_model_makers.js").read_text() + "\n" + (ROOT / "dashboard/network_node.js").read_text()
    got = _node(f"""
class El {{ constructor(tag) {{ this.tag = tag; this.attrs = {{}}; this.children = []; this.textContent = ''; this.classList = {{add: x => this.attrs.class += ' ' + x}}; }}
  setAttribute(k, v) {{ this.attrs[k] = String(v); }} appendChild(x) {{ this.children.push(x); return x; }}
  insertBefore(x, b) {{ this.children.splice(this.children.indexOf(b), 0, x); }} querySelectorAll() {{ return []; }} addEventListener() {{}} }}
global.document = {{createElementNS: (_, t) => new El(t)}}; global.window = {{}}; Date.now = () => 0;
{src}
const api = window.OrreryNetworkNode, find = (el, pred) => pred(el) ? el : el.children.map(ch => find(ch, pred)).find(Boolean) || null;
const nA = api.render('CobaltNoether@node-b', {{displayName: 'CobaltNoether', program: 'claude-code', running: true, state: 'run', role: 'none'}});
const nB = api.render('SwiftBoltzmann@node-a', {{displayName: 'SwiftBoltzmann', program: 'antigravity', running: true, state: 'run', role: 'none'}});
window.AGENTSTACK_DSH_ENABLED = true;
console.log(JSON.stringify({{
  sci: [api.scientistOf('CobaltNoether@node-b'), api.scientistOf('SwiftBoltzmann@node-a')],
  a: [find(nA, e => e.tag === 'text').textContent, find(nA, e => e.attrs.class === 'pimg').attrs.href, find(nA, e => e.attrs.class === 'provider-logo').attrs['data-provider']],
  b: [find(nB, e => e.tag === 'text').textContent, find(nB, e => e.attrs.class === 'pimg').attrs.href, find(nB, e => e.attrs.class === 'provider-logo').attrs['data-provider']],
  fb: [api.providerKeyFor({{program: 'codex-cli'}}), api.providerKeyFor({{model: 'gemini-3-pro'}}), api.providerKeyFor({{program: 'deepseek'}})],}}));""")
    assert got["sci"] == ["Noether", "Boltzmann"] and got["fb"] == ["openai", "google", "deepseek"]
    assert got["a"][0] == "CobaltNoether" and "name=Noether" in got["a"][1] and got["a"][2] == "anthropic"
    assert got["b"][0] == "SwiftBoltzmann" and "name=Boltzmann" in got["b"][1] and got["b"][2] == "google"


def test_desktop_and_mobile_wire_peer_snapshot_with_valid_js(tmp_path: Path) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is unavailable")
    html = (ROOT / "dashboard/index.html").read_text(encoding="utf-8")
    m = re.search(r"async function netTick\(\)\{.*?\n\}", html, re.S)
    assert m is not None and "/api/peer-snapshot" in m.group(0) and "mergePeerSnapshot(" in m.group(0)
    mob = (ROOT / "dashboard/mobile/network_view.js").read_text(encoding="utf-8")
    assert "/view/peer-snapshot" in mob and "mergePeerSnapshot(" in mob
    subprocess.run([node, "--check", str(ROOT / "dashboard/mobile/network_view.js")], check=True, capture_output=True, text=True, timeout=15)
    for idx, src in enumerate(b for a, b in re.findall(r"<script([^>]*)>(.*?)</script>", html, re.S) if "src=" not in a and "application/json" not in a and b.strip()):
        p = tmp_path / f"inline_{idx}.js"; p.write_text(src, encoding="utf-8")
        subprocess.run([node, "--check", str(p)], check=True, capture_output=True, text=True, timeout=15)
