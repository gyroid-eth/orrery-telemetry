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
  getAttribute(k) { return this.attrs[k] ?? null; }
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
console.log(JSON.stringify({layers: svgT.querySelectorAll('.peer-clouds-layer').length, afterDefs: svgT.children[0].tag === 'defs' && svgT.children[1].attrs.class === 'peer-clouds-layer', clouds: svgT.querySelectorAll('.peer-cloud').length, labels: elsT.clouds.map(cl => cl.labelText), names: elsT.clouds.map(cl => cl.text.textContent), shapes: elsT.clouds.map(cl => cl.shape && cl.shape.attrs['data-glyph-id']), veilCx: elsT.clouds.map(cl => cl.veil.attrs.cx), plainLayers: svgP.querySelectorAll('.peer-clouds-layer').length, plainClouds: elsP.clouds.length, fitK: c.fit(tagged, {w: 1000, h: 600}).k}));""")
    assert got["layers"] == 1 and got["afterDefs"] is True and got["clouds"] == 2 and got["labels"] == ["node-a", "node-b"]
    assert got["names"] == ["node-a", "node-b"] and got["shapes"] == [None, None]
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
    assert "machineColor" in m.group(0) and "machineEmoji" in m.group(0) and "machineGlyphId" in m.group(0)
    graph_css = (ROOT / "dashboard/network_graph.css").read_text(encoding="utf-8")
    assert 'href="network_graph.css"' in html and "tone-peer-d" in graph_css and "remote-node" in graph_css
    mob = (ROOT / "dashboard/mobile/network_view.js").read_text(encoding="utf-8")
    assert "/view/peer-snapshot" in mob and "mergePeerSnapshot(" in mob
    assert "machineColor" in mob and "machineEmoji" in mob and "machineGlyphId" in mob
    mob_html = (ROOT / "dashboard/mobile/index.html").read_text(encoding="utf-8")
    assert "peer-machines-legend" in mob_html
    for js_file in ("dashboard/network_core.js", "dashboard/network_node.js", "dashboard/mobile/network_view.js"):
        subprocess.run([node, "--check", str(ROOT / js_file)], check=True, capture_output=True, text=True, timeout=15)
    for idx, src in enumerate(b for a, b in re.findall(r"<script([^>]*)>(.*?)</script>", html, re.S) if "src=" not in a and "application/json" not in a and b.strip()):
        p = tmp_path / f"inline_{idx}.js"; p.write_text(src, encoding="utf-8")
        subprocess.run([node, "--check", str(p)], check=True, capture_output=True, text=True, timeout=15)


def test_merge_peer_snapshot_propagates_style_and_renders_emoji_vs_shapes() -> None:
    got = _node("""
const c = require('./dashboard/network_core.js');
class StyleMap {
  constructor() { this.map = {}; }
  setProperty(k, v) { this.map[k] = String(v); }
  getPropertyValue(k) { return this.map[k] || ''; }
}
class El {
  constructor(tag, attrs = {}) {
    this.tag = this.tagName = tag; this.attrs = {...attrs};
    this.children = []; this.dataset = {}; this.textContent = '';
    this.style = new StyleMap();
  }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  removeAttribute(k) { delete this.attrs[k]; }
  getAttribute(k) { return this.attrs[k] ?? null; }
  addEventListener() {}
  appendChild(e) { if (e.parent) e.parent.children = e.parent.children.filter(x => x !== e); this.children.push(e); e.parent = this; return e; }
  insertBefore(e, ref) { const i = this.children.indexOf(ref); if (i < 0) return this.appendChild(e); this.children.splice(i, 0, e); e.parent = this; return e; }
  get firstChild() { return this.children[0] || null; }
  get nextSibling() { return this.parent ? this.parent.children[this.parent.children.indexOf(this) + 1] || null : null; }
  remove() { if (this.parent) this.parent.children = this.parent.children.filter(x => x !== this); }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  querySelectorAll(sel) {
    const parts = sel.split(',').map(s => s.trim()), out = [];
    const match = (el, p) => p === 'defs' ? el.tag === 'defs' : p.startsWith('.') ? String(el.attrs.class || '').split(/\\s+/).includes(p.slice(1)) : p === '[data-peer-cloud-def="1"]' ? el.attrs['data-peer-cloud-def'] === '1' : false;
    (function walk(el) { for (const ch of el.children) { if (parts.some(p => match(ch, p))) out.push(ch); walk(ch); } })(this);
    return out;
  }
}
global.document = {createElementNS: (_, t) => new El(t)};
const nodes = [
  {name: 'LocalLead', state: 'run', running: true},
  {name: 'RemoteShadow@node-b', state: 'gone', running: false},
];
const snap = {
  configured: true,
  machines: [
    {id: 'm-a', name: 'node-a', slug: 'node-a', glyph: '🚀', glyph_id: 'emoji', emoji: '🚀', color: '#f2b65a', tone_token: 'peer-b', isLocal: true, shareable: true},
    {id: 'm-b', name: 'node-b', slug: 'node-b', glyph: '🍎', glyph_id: 'emoji', emoji: '🍎', color: '#112233', tone_token: 'peer-d', isLocal: false, shareable: true},
    {id: 'm-c', name: 'node-c', slug: 'node-c', glyph: '⬢', glyph_id: 'hexagon', emoji: null, color: '#e87f9a', tone_token: 'peer-d', isLocal: false, shareable: true},
    {id: 'm-d', name: 'node-d', slug: 'node-d', glyph: '■', tone_token: 'peer-c', isLocal: false, shareable: true},
  ],
  agents: [
    {name: 'RemoteShadow', qualified_name: 'RemoteShadow@node-b', machine_id: 'm-b', machine_slug: 'node-b', isLocal: false, shareable: true, running: true},
    {name: 'HexWorker', qualified_name: 'HexWorker@node-c', machine_id: 'm-c', machine_slug: 'node-c', isLocal: false, shareable: true, running: true},
    {name: 'LegacyWorker', qualified_name: 'LegacyWorker@node-d', machine_id: 'm-d', machine_slug: 'node-d', isLocal: false, shareable: true, running: true},
  ],
  messages: [],
};
const merged = c.mergePeerSnapshot(nodes, [], [], snap);
const gmap = new Map(merged.nodes.map((n, idx) => [n.name, {...n, x: 150 + idx * 180, y: 300}]));
const machines = c.collectMachines(gmap);
const svg = new El('svg');
c.createDefs(svg);
const els = c.buildElements(svg, gmap, [], [], {widthMultiplier: 1, render: n => new El('g', {class: 'node', name: n})});
c.paint(gmap, els, 13);
const defs = svg.querySelector('defs');
const gradColors = {};
for (const d of defs.children) {
  if (d.tag === 'radialGradient' && d.attrs.id && d.attrs.id.startsWith('peer-cloud-')) {
    gradColors[d.attrs.id] = d.children[0].attrs['stop-color'];
  }
}
console.log(JSON.stringify({
  mergedNodes: Object.fromEntries(merged.nodes.map(n => [n.name, {
    glyph: n.machineGlyph, glyph_id: n.machineGlyphId, emoji: n.machineEmoji,
    color: n.machineColor, tone: n.machineTone,
  }])),
  machines: machines.map(m => ({id: m.id, glyph: m.glyph, glyph_id: m.glyph_id, emoji: m.emoji, color: m.color, tone_token: m.tone_token})),
  clouds: els.clouds.map(cl => ({
    id: cl.machineId,
    glyph_id: cl.glyph_id,
    color: cl.color,
    tone: cl.tone,
    cloudRgb: cl.grp.style.getPropertyValue('--cloud-rgb'),
    cloudInk: cl.grp.style.getPropertyValue('--cloud-ink'),
    pillStroke: cl.pill.attrs.stroke,
    textFill: cl.text.attrs.fill,
    textContent: cl.text.textContent,
    hasEmojiEl: Boolean(cl.emojiEl),
    emojiText: cl.emojiEl ? cl.emojiEl.textContent : null,
    emojiFont: cl.emojiEl ? cl.emojiEl.attrs.style : null,
    shapeTag: cl.shape ? cl.shape.tag : null,
    shapeGlyphId: cl.shape ? cl.shape.attrs['data-glyph-id'] : null,
    shapeFill: cl.shape ? cl.shape.attrs.fill : null,
    shapePoints: cl.shape ? cl.shape.attrs.points || null : null,
    veilBoxShadow: cl.veil.style.getPropertyValue('box-shadow'),
    coreBoxShadow: cl.core.style.getPropertyValue('box-shadow'),
  })),
  gradColors,
}));""")
    assert got["mergedNodes"]["LocalLead"] == {"glyph": "🚀", "glyph_id": "emoji", "emoji": "🚀", "color": "#f2b65a", "tone": "peer-b"}
    assert got["mergedNodes"]["RemoteShadow@node-b"] == {"glyph": "🍎", "glyph_id": "emoji", "emoji": "🍎", "color": "#112233", "tone": "peer-d"}
    assert got["mergedNodes"]["HexWorker@node-c"] == {"glyph": "⬢", "glyph_id": "hexagon", "emoji": None, "color": "#e87f9a", "tone": "peer-d"}
    assert got["mergedNodes"]["LegacyWorker@node-d"] == {"glyph": "■", "glyph_id": "square", "emoji": None, "color": "#63c98a", "tone": "peer-c"}

    by_cloud = {cl["id"]: cl for cl in got["clouds"]}
    # Custom color #f2b65a overrides tone_token 'peer-b'
    ca = by_cloud["m-a"]
    assert ca["glyph_id"] == "emoji" and ca["hasEmojiEl"] is True and ca["emojiText"] == "🚀"
    assert "Emoji" in (ca["emojiFont"] or "") and ca["shapeTag"] is None
    assert ca["color"] == "#f2b65a" and ca["cloudRgb"] == "242, 182, 90" and ca["pillStroke"] == "#f2b65a" and ca["textFill"] == "#f2b65a"

    # Remote custom emoji + custom hex color #112233
    cb = by_cloud["m-b"]
    assert cb["glyph_id"] == "emoji" and cb["hasEmojiEl"] is True and cb["emojiText"] == "🍎" and cb["shapeTag"] is None
    assert cb["cloudRgb"] == "17, 34, 51" and cb["pillStroke"] == "#112233" and cb["textFill"] == "#112233"

    # Automatic shape styles keep their color but draw no shape glyph.
    cc = by_cloud["m-c"]
    assert cc["glyph_id"] == "hexagon" and cc["hasEmojiEl"] is False and cc["shapeTag"] is None
    assert cc["shapeGlyphId"] is None and cc["shapeFill"] is None
    assert cc["cloudRgb"] == "232, 127, 154" and cc["pillStroke"] == "#e87f9a"

    # Older snapshot fallback uses tone_token palette (#63c98a) and no shape.
    cd = by_cloud["m-d"]
    assert cd["glyph_id"] == "square" and cd["shapeTag"] is None and cd["shapeGlyphId"] is None
    assert cd["color"] == "#63c98a" and cd["pillStroke"] == "#63c98a"

    # Zero-shadow Soft Nebula clouds and gradient stop colors match machine.color
    for cl in got["clouds"]:
        assert cl["veilBoxShadow"] == "" and cl["coreBoxShadow"] == ""
    assert got["gradColors"]["peer-cloud-veil-0"] == "rgb(242, 182, 90)"
    assert got["gradColors"]["peer-cloud-core-0"] == "rgb(242, 182, 90)"
    assert got["gradColors"]["peer-cloud-veil-1"] == "rgb(17, 34, 51)"
    assert got["gradColors"]["peer-cloud-veil-2"] == "rgb(232, 127, 154)"


def test_network_node_remote_rings_and_badges_prefer_machine_color() -> None:
    src = (
        (ROOT / "dashboard/network_core.js").read_text()
        + "\n"
        + (ROOT / "dashboard/local_model_makers.js").read_text()
        + "\n"
        + (ROOT / "dashboard/network_node.js").read_text()
    )
    got = _node(f"""
class StyleMap {{
  constructor() {{ this.map = {{}}; }}
  setProperty(k, v) {{ this.map[k] = String(v); }}
  getPropertyValue(k) {{ return this.map[k] || ''; }}
}}
class El {{
  constructor(tag) {{ this.tag = tag; this.attrs = {{}}; this.children = []; this.textContent = ''; this.dataset = {{}}; this.style = new StyleMap(); this.classList = {{add: x => this.attrs.class += ' ' + x}}; }}
  setAttribute(k, v) {{ this.attrs[k] = String(v); }}
  appendChild(x) {{ this.children.push(x); return x; }}
  insertBefore(x, b) {{ this.children.splice(this.children.indexOf(b), 0, x); }}
  querySelectorAll() {{ return []; }}
  addEventListener() {{}}
}}
global.document = {{
  createElementNS: (_, t) => new El(t),
  createElement: t => new El(t),
}};
global.window = {{}};
Date.now = () => 0;
{src}
const api = window.OrreryNetworkNode, core = window.OrreryNetworkCore;
const find = (el, pred) => pred(el) ? el : el.children.map(ch => find(ch, pred)).find(Boolean) || null;
const loc = api.render('LocalLead', {{state: 'run', running: true, actState: 'work', role: 'none', isRemote: false, machineColor: '#112233'}});
const remCustom = api.render('RemoteA@node-b', {{displayName: 'RemoteA', state: 'run', running: true, actState: 'work', role: 'none', isRemote: true, machineTone: 'peer-b', machineColor: '#f2b65a'}});
const remPeerD = api.render('RemoteB@node-c', {{displayName: 'RemoteB', state: 'run', running: true, actState: 'work', role: 'none', isRemote: true, machineTone: 'peer-d'}});
const badgeEmoji = core.machineBadgeHtml({{name: 'node-b', glyph: '🍎', glyph_id: 'emoji', emoji: '🍎', color: '#f2b65a', tone_token: 'peer-b'}}, false);
const badgeHex = core.machineBadgeHtml({{name: 'node-c', glyph: '⬢', glyph_id: 'hexagon', color: '#e87f9a', tone_token: 'peer-d'}}, false);
console.log(JSON.stringify({{
  locClass: loc.attrs.class,
  locRingStroke: find(loc, e => e.attrs.class === 'ring').attrs.stroke || null,
  locMotionStroke: find(loc, e => e.attrs.class === 'motion-ring').attrs.stroke || null,
  remClass: remCustom.attrs.class,
  remMachineColor: remCustom.attrs['data-machine-color'],
  remRing: find(remCustom, e => e.attrs.class === 'ring').attrs,
  remMotion: find(remCustom, e => e.attrs.class === 'motion-ring').attrs,
  peerDRing: find(remPeerD, e => e.attrs.class === 'ring').attrs,
  badgeEmoji,
  badgeHex,
}}));""")
    assert "remote-node" not in got["locClass"]
    assert got["locRingStroke"] is None and got["locMotionStroke"] is None
    assert "remote-node" in got["remClass"] and got["remMachineColor"] == "#f2b65a"
    assert got["remRing"]["stroke"] == "#f2b65a" and got["remRing"]["stroke-opacity"] == "0.55"
    assert got["remMotion"]["stroke"] == "#f2b65a"
    assert got["peerDRing"]["stroke"] == "#e87f9a" and got["peerDRing"]["stroke-opacity"] == "0.55"
    assert "machine-badge-emoji" in got["badgeEmoji"] and "<svg" not in got["badgeEmoji"] and "#f2b65a" in got["badgeEmoji"]
    assert "machine-badge-shape" not in got["badgeHex"] and "<svg" not in got["badgeHex"] and "<polygon" not in got["badgeHex"]
    assert "node-c" in got["badgeHex"] and "#e87f9a" in got["badgeHex"]


def test_mobile_focus_24h_preserves_local_and_remote_clouds_and_intra_edges(tmp_path: Path) -> None:
    """Reproduce Mobile Focus + 24h + peer-snapshot with SQLite peer-mail shadow rows."""
    import sqlite3
    import time
    from dashboard import graph_data
    from dashboard.mobile_projection import SnapshotStore

    now = int(time.time())
    us = now * 1_000_000
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    try:
        con.executescript("""
            CREATE TABLE projects(id INTEGER PRIMARY KEY, human_key TEXT);
            CREATE TABLE agents(
                id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT, program TEXT,
                model TEXT, task_description TEXT, retired_at TEXT,
                last_active_ts INTEGER, inception_ts INTEGER
            );
            CREATE TABLE messages(
                id INTEGER PRIMARY KEY, project_id INTEGER, sender_id INTEGER,
                created_ts INTEGER, importance TEXT, subject TEXT, body_md TEXT
            );
            CREATE TABLE message_recipients(
                message_id INTEGER, agent_id INTEGER, kind TEXT,
                read_ts INTEGER, ack_ts INTEGER, PRIMARY KEY(message_id, agent_id)
            );
            INSERT INTO projects VALUES(1, '/tmp/project');
        """)
        con.executemany(
            "INSERT INTO agents VALUES(?,1,?,?,?,'',NULL,?,?)",
            [
                (1, "Alpha", "claude-code", "claude-opus", us, us - 100_000_000),
                (2, "Beta", "antigravity", "gemini", us, us - 50_000_000),
                (3, "Gamma", "claude-code", "claude-sonnet", us, us - 50_000_000),
                (4, "RemoteOne@host-b", "peer-mail", "none", us, us - 80_000_000),
            ],
        )
        con.executemany(
            "INSERT INTO messages VALUES(?,1,?,?,'normal','sub','body')",
            [(1, 1, us - 10_000_000), (2, 1, us - 10_000_000), (3, 1, us - 5_000_000)],
        )
        con.executemany(
            "INSERT INTO message_recipients VALUES(?,?,'to',NULL,NULL)",
            [(1, 2), (2, 3), (3, 4)],
        )
        old_key, old_id = graph_data.PROJECT_HUMAN_KEY, graph_data.PROJECT_ID
        graph_data.PROJECT_HUMAN_KEY, graph_data.PROJECT_ID = "", 1
        try:
            raw_graph = graph_data.build_graph(connection=con)
            raw_mail = graph_data.mobile_mail_metadata(con, 1, "day", now=now)
        finally:
            graph_data.PROJECT_HUMAN_KEY, graph_data.PROJECT_ID = old_key, old_id
    finally:
        con.close()

    raw_agents = {
        "agents": [
            {"name": "Alpha", "running": True, "state": "run", "act_state": "work", "last_active": now},
            {"name": "Beta", "running": True, "state": "run", "act_state": "wait", "last_active": now},
            {"name": "Gamma", "running": True, "state": "run", "act_state": "wait", "last_active": now},
        ]
    }
    store = SnapshotStore(
        lambda key: {"agents": raw_agents, "graph": raw_graph, "mail:day": raw_mail}[key],
        clock=lambda: now,
    )
    snapshot = store.snapshot("day")
    assert snapshot["sources"]["graph"]["status"] == "available"
    assert snapshot["sources"]["mail"]["status"] == "available"
    assert {(e["source"], e["target"]) for e in snapshot["graph"]["edges"]} == {
        ("Alpha", "Beta"),
        ("Alpha", "Gamma"),
    }

    snap_json = json.dumps(snapshot)
    got = _node(f"""
const fs = require('fs');
class StyleMap {{
  constructor() {{ this.map = {{}}; }}
  setProperty(k, v) {{ this.map[k] = String(v); }}
  removeProperty(k) {{ delete this.map[k]; }}
  getPropertyValue(k) {{ return this.map[k] || ''; }}
}}
class ClassList {{
  constructor(el) {{ this.el = el; }}
  _set() {{ return new Set(String(this.el.attrs.class || '').split(/\\s+/).filter(Boolean)); }}
  _save(s) {{ this.el.attrs.class = [...s].join(' '); }}
  add(...xs) {{ const s = this._set(); xs.forEach(x => s.add(x)); this._save(s); }}
  remove(...xs) {{ const s = this._set(); xs.forEach(x => s.delete(x)); this._save(s); }}
  toggle(x, f) {{ const s = this._set(); const on = f === undefined ? !s.has(x) : Boolean(f); if (on) s.add(x); else s.delete(x); this._save(s); return on; }}
  contains(x) {{ return this._set().has(x); }}
}}
class El {{
  constructor(tag, attrs = {{}}) {{
    this.tag = this.tagName = tag; this.attrs = {{...attrs}};
    this.children = []; this.dataset = {{}}; this.textContent = ''; this.value = '';
    this.style = new StyleMap(); this.classList = new ClassList(this);
  }}
  get className() {{ return this.attrs.class || ''; }}
  set className(v) {{ this.attrs.class = String(v); }}
  setAttribute(k, v) {{ this.attrs[k] = String(v); }}
  removeAttribute(k) {{ delete this.attrs[k]; }}
  getAttribute(k) {{ return this.attrs[k] ?? null; }}
  addEventListener() {{}}
  prepend(x) {{ this.children.unshift(x); x.parent = this; }}
  appendChild(e) {{ if (e.parent) e.parent.children = e.parent.children.filter(x => x !== e); this.children.push(e); e.parent = this; return e; }}
  append(...xs) {{ for (const x of xs) if (x && typeof x === 'object') this.appendChild(x); }}
  insertBefore(e, ref) {{ const i = this.children.indexOf(ref); if (i < 0) return this.appendChild(e); this.children.splice(i, 0, e); e.parent = this; return e; }}
  replaceWith(e) {{ if (this.parent) {{ const i = this.parent.children.indexOf(this); if (i >= 0) this.parent.children[i] = e; e.parent = this.parent; }} }}
  replaceChildren(...xs) {{ this.children = []; this.append(...xs); }}
  get firstChild() {{ return this.children[0] || null; }}
  get nextSibling() {{ return this.parent ? this.parent.children[this.parent.children.indexOf(this) + 1] || null : null; }}
  remove() {{ if (this.parent) this.parent.children = this.parent.children.filter(x => x !== this); }}
  querySelector(sel) {{ return this.querySelectorAll(sel)[0] || null; }}
  querySelectorAll(sel) {{
    const parts = sel.split(',').map(s => s.trim()), out = [];
    const match = (el, p) => p === el.tag ? true
      : p.startsWith('.') ? String(el.attrs.class || '').split(/\\s+/).includes(p.slice(1))
      : p === '[data-peer-cloud-def="1"]' ? el.attrs['data-peer-cloud-def'] === '1' : false;
    (function walk(el) {{ for (const ch of el.children) {{ if (parts.some(p => match(ch, p))) out.push(ch); walk(ch); }} }})(this);
    return out;
  }}
  getBoundingClientRect() {{ return {{width: 390, height: 600, left: 0, top: 0}}; }}
}}
const byId = new Map(['gsvg','net','netinfo','zoom-label','agent-search','agent-results','search-clear','nctl-rows','nc-reset','peer-machines-legend','graph-panel'].map(id => [id, new El(id === 'gsvg' ? 'svg' : 'div', {{id}})]));
// Exercise the visible graph; the stubbed RAF never runs physics.
byId.get('graph-panel').hidden = false;
global.document = {{
  getElementById: id => byId.get(id) || new El('div'),
  querySelector: () => new El('button'),
  querySelectorAll: () => [],
  createElementNS: (_, t) => new El(t),
  createElement: t => new El(t),
  hidden: false, activeElement: null, contains: () => false,
}};
const core = require('./dashboard/network_core.js');
global.window = {{
  addEventListener(){{}},
  OrreryNetworkCore: core,
  OrreryMobileComets: {{MailComets: class {{ update(){{}} raise(){{}} placeCaptions(){{}} pause(){{}} }}}},
  OrreryNetworkNode: {{render(n){{ return new El('g', {{class: 'node', name: n}}); }}}},
}};
global.matchMedia = () => ({{matches: false}});
global.localStorage = {{getItem: () => null, setItem(){{}}}};
global.performance = {{now: () => 0}};
global.requestAnimationFrame = () => 1;
global.ResizeObserver = class {{ observe() {{}} }};
global.MutationObserver = class {{ observe() {{}} }};
document.documentElement = {{dataset: {{demoSync: 'ready'}}}};
document.body = new El('body');
El.prototype.contains = function(node) {{ for (; node; node = node.parent) if (node === this) return true; return false; }};
eval(fs.readFileSync('./dashboard/mobile/network_view.js', 'utf8'));

const snapshot = {snap_json};
const peerSnap = {{
  configured: true,
  machines: [
    {{id: 'peer-a', name: 'host-a', slug: 'host-a', glyph: '◆', tone_token: 'local', isLocal: true, shareable: true}},
    {{id: 'peer-b', name: 'host-b', slug: 'host-b', glyph: '▲', tone_token: 'peer-a', isLocal: false, shareable: true}},
  ],
  agents: [
    {{name: 'Alpha', qualified_name: 'Alpha@host-a', machine_id: 'peer-a', machine_slug: 'host-a', isLocal: true, shareable: true, running: true}},
    {{name: 'Beta', qualified_name: 'Beta@host-a', machine_id: 'peer-a', machine_slug: 'host-a', isLocal: true, shareable: true, running: true}},
    {{name: 'Gamma', qualified_name: 'Gamma@host-a', machine_id: 'peer-a', machine_slug: 'host-a', isLocal: true, shareable: true, running: true}},
    {{name: 'RemoteOne', qualified_name: 'RemoteOne@host-b', machine_id: 'peer-b', machine_slug: 'host-b', isLocal: false, shareable: true, running: true}},
    {{name: 'RemoteTwo', qualified_name: 'RemoteTwo@host-b', machine_id: 'peer-b', machine_slug: 'host-b', isLocal: false, shareable: true, running: true, parent_agent: 'RemoteOne'}},
  ],
  messages: [
    {{delivery_state: 'delivered', shareable: true, sender_party: {{name: 'Alpha', machine_id: 'peer-a', isLocal: true}}, recipients: [{{name: 'RemoteOne', machine_id: 'peer-b', isLocal: false}}]}},
  ],
}};
const merged = core.mergePeerSnapshot(snapshot.agents, snapshot.graph.edges, snapshot.graph.spawn, peerSnap);
const nv = new window.OrreryMobileNetwork();
nv.peerSnap = peerSnap;
nv.peerFetchedAt = Date.now();
nv.update(snapshot);
console.log(JSON.stringify({{
  mode: nv.mode,
  selected: nv.selected,
  mergedNodes: merged.nodes.map(n => n.name),
  mergedEdges: merged.edges.map(e => [e.source, e.target]),
  mergedSpawn: merged.spawn.map(e => [e.source, e.target]),
  visibleNodes: [...nv.map.keys()],
  visibleEdges: nv.edges.map(e => [e.source, e.target]),
  visibleSpawn: nv.spawn.map(e => [e.source, e.target]),
  clouds: nv.elements.clouds.map(c => ({{id: c.machineId, isLocal: c.isLocal}})),
}}));""")

    assert got["mode"] == "focus" and got["selected"] == "Alpha"
    assert set(got["mergedNodes"]) == {"Alpha", "Beta", "Gamma", "RemoteOne@host-b", "RemoteTwo@host-b"}
    assert set(got["visibleNodes"]) == {"Alpha", "Beta", "Gamma", "RemoteOne@host-b", "RemoteTwo@host-b"}
    assert set(map(tuple, got["visibleEdges"])) == {
        ("Alpha", "Beta"),
        ("Alpha", "Gamma"),
        ("Alpha", "RemoteOne@host-b"),
    }
    assert set(map(tuple, got["visibleSpawn"])) == {("RemoteOne@host-b", "RemoteTwo@host-b")}
    assert {(c["id"], c["isLocal"]) for c in got["clouds"]} == {("peer-a", True), ("peer-b", False)}


def test_pc_edge_drawer_relays_only_a_same_other_machine_pair() -> None:
    got = _node("""
const fs = require('fs');
const html = fs.readFileSync('dashboard/index.html', 'utf8');
const src = html.match(/function edgeThreadTarget\\(a,b\\)\\{[\\s\\S]*?\\n\\}/)[0];
const lastPeerSnap = {configured: true, machines: [
  {id: 'm-a', name: 'node-a', slug: 'node-a', isLocal: true, shareable: true},
  {id: 'm-b', name: 'node-b', slug: 'node-b', isLocal: false, shareable: true},
]};
eval(src);
console.log(JSON.stringify({
  remotePair: edgeThreadTarget('Alpha@node-b', 'Beta@node-b'),
  mixed: edgeThreadTarget('LocalA', 'Beta@node-b'),
  local: edgeThreadTarget('LocalA', 'LocalB'),
  unknown: edgeThreadTarget('Alpha@node-z', 'Beta@node-z'),
}));""")
    assert got["remotePair"] == {"prefix": "/api/peer-relay/node-b", "a": "Alpha", "b": "Beta"}
    assert got["mixed"] == {"prefix": "", "a": "LocalA", "b": "Beta@node-b"}
    assert got["local"] == {"prefix": "", "a": "LocalA", "b": "LocalB"}
    assert got["unknown"] == {"prefix": "", "a": "Alpha@node-z", "b": "Beta@node-z"}


def test_quiet_cross_machine_children_use_visible_parent_party():
    got = _node("""
const c=require('./dashboard/network_core.js');
const machines=[{id:'m1',slug:'east',isLocal:true},{id:'m2',slug:'west',isLocal:false}];
const agent=(name,m,parent)=>({name,machine_id:m,isLocal:m==='m1',party_key:m+name,
  parent_agent:parent&&'Lead@'+(parent==='m1'?'east':'west'),
  parent_party:parent&&{name:'Lead',machine_id:parent}});
const agents=[agent('Lead','m1'),agent('Lead','m2'),agent('Quiet','m2','m1'),agent('Other','m1','m2')];
const snap={configured:true,synthetic:false,machines,agents,messages:[]};
const nodes=[{name:'Lead'},{name:'Other'},{name:'Local'}];
const spawn=[{source:'Lead',target:'Local',type:'spawn'}];
const merge=s=>c.mergePeerSnapshot(nodes,[],spawn,s).spawn;
console.log(JSON.stringify([merge(snap),merge(null),merge({...snap,agents:agents.slice(2)})]));
""")
    local = {"source": "Lead", "target": "Local", "type": "spawn"}
    assert got == [[local, {"source": "Lead", "target": "Quiet@west", "count": 1},
                    {"source": "Lead@west", "target": "Other", "count": 1}],
                   [local], [local, {"source": "Lead", "target": "Quiet@west", "count": 1}]]
