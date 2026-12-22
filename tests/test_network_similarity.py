"""Only synthetic local and shareable peer records enter these tests."""
import json
import subprocess
from pathlib import Path
from unittest.mock import patch

from dashboard import network_similarity as ns


def row(name, task="入力方法"):
    return dict(name=name, task=task, running=True)


def test_delta_only_and_empty():
    cache = ns.Similarity()
    nodes = [row("A"), row("B"), row("C", "描画"), row("D", "")]
    with patch.object(ns, "cosine", wraps=ns.cosine) as cosine:
        first = cache.project(nodes)
        assert first["eligible"] == ["A", "B", "C"]
        assert first["pairs"] == [("A", "B", 1.)]
        assert cosine.call_count == 3
        nodes[1]["ctx_used"] = 55
        assert cache.project(nodes[::-1]) is first
        assert cosine.call_count == 3
        nodes[0]["annot"] = {"task": "描画"}
        assert cache.project(nodes)["pairs"] == [("A", "C", 1.)]
        assert cosine.call_count == 5
        nodes[0]["running"] = False
        assert cache.project(nodes)["pairs"] == []
        assert cosine.call_count == 5


def test_peers_scope_expiry_and_short_answer(monkeypatch):
    cache = ns.Similarity()
    data = json.dumps({"nodes": [row("A"), row("A@east")]}).encode()
    base = dict(row("A"), isLocal=False, qualified_name="A@east", shareable=True)
    cache.observe({"agents": [base, dict(base, qualified_name="A@west", shareable=False),
                              dict(base, qualified_name="A@old", stale=True)]})
    result = cache.answer(data)
    assert cache.answer(data) is result
    assert json.loads(result)["similarity"]["eligible"] == ["A", "A@east"]
    assert json.loads(cache.answer(data, "A"))["matches"] == [["A@east", 1.]]
    monkeypatch.setattr(ns.time, "monotonic", lambda: cache.peers[0] + 31)
    assert json.loads(cache.answer(data))["similarity"]["eligible"] == ["A"]


def test_drag_and_springs():
    subprocess.run(["node", "-e", r"""
const assert=require('node:assert/strict'),core=require('./dashboard/network_core.js');
const w=core.workSimilarity();
const data=s=>({eligible:['a','b','c','d'],pairs:[['a','b',s],['a','c',.094],['a','d',.001]]});
assert.ok(w.update(data(.096)));
assert.equal(w.update(data(.09601)),false);
const u={x:0,y:0,vx:0,vy:0},v={...u,x:300};
const map=new Map([['a',u],['b',v]]);
w.pull(map,0);assert.equal(u.vx,0);
w.pull(map,1);assert.ok(u.vx>0);assert.equal(u.vx,-v.vx);
u.fixed=true;const speed=u.vx;w.pull(map,1);assert.equal(u.vx,speed);
let measures=0,observer;
const svg={viewBox:{baseVal:{x:0,y:0,width:800,height:500}}};
global.MutationObserver=class{
 constructor(fn){this.fn=fn}
 observe(){observer=this}
 disconnect(){observer=null}
};
function el(){return {style:{opacity:''},children:[],ownerSVGElement:svg,
 setAttribute(key,value){if(key!=='style')this[key]=value},querySelector(){return null},
 getBBox(){measures++;return {width:160,y:18,height:14}},
 appendChild(child){child.parent=this;this.children.push(child)},
 remove(){this.parent.children=this.parent.children.filter(x=>x!==this)},
 querySelectorAll(){return [this.face]}}}
global.document={createElementNS:el};
const node=new Map(['a','b','c','d','e'].map(k=>[k,{grp:{...el(),face:el()},lbl:el()}]));
const positions=new Map([...node.keys()].map((id,i)=>[id,{x:100+130*i,y:100}]));
const els={positions,node,nodeScale:1};
w.highlight(els,'a',false,.10);
assert.equal(measures,0);
assert.ok([...node.values()].every(o=>!o.grp.children.length));
w.highlight(els,'a',true,.10);
const score=node.get('b').grp.children[0];
assert.equal(score.textContent,'0.10');
assert.equal(score.children.length,0);
assert.equal(score.transform,'translate(0 -33)');
const reads=measures;
svg.viewBox.baseVal.y=74;
observer.fn();
assert.equal(score.transform,'translate(-42 -16)');
svg.viewBox.baseVal.y=0;
positions.get('e').x=260;positions.get('e').y=40;
els.positionScores();
assert.equal(score.transform,'translate(-42 -16)');
positions.get('e').x=700;
els.positionScores();
assert.equal(score.transform,'translate(0 -33)');
assert.equal(measures,reads);
assert.equal(node.get('c').grp.children.length,0);
assert.equal(node.get('e').grp.style.opacity,'');
assert.ok(node.get('b').grp.face.style.opacity>node.get('c').grp.face.style.opacity);
node.get('b').grp.querySelector=selector=>selector.includes('.qbub')?{}:null;
w.highlight(els,'a',true,0);
assert.equal(node.get('b').grp.children[0].transform,'translate(-16 -33)');
assert.equal(node.get('d').grp.children.length,0);
w.clear();
assert.equal(observer,null);assert.equal(els.positionScores,undefined);
assert.ok([...node.values()].every(o=>!o.grp.children.length&&o.grp.face.style.opacity===''));
"""], cwd=Path(__file__).resolve().parents[1], check=True)


def test_reuse_across_peer_polls_and_response_shapes():
    cache = ns.Similarity()
    body = json.dumps({"nodes": [row("A"), dict(row("Test"), program="agentstack-selftest")]}).encode()
    cache.observe({"agents": []})
    short = cache.answer(body, only=True)
    full = cache.answer(body)
    assert set(json.loads(short)) == {"similarity"}
    assert json.loads(short)["similarity"]["eligible"] == ["A"]
    with patch.object(ns.json, "loads", side_effect=AssertionError("decoded a cached graph")):
        cache.observe({"agents": []})
        assert cache.answer(body) is full
        assert cache.answer(body, only=True) is short
        cache.observe({"agents": [dict(row("A"), isLocal=True)]})
        assert cache.answer(body, only=True) is short

    remote = dict(row("B"), isLocal=False, qualified_name="B@east", shareable=True)
    test = dict(remote, qualified_name="Test@east", program="agentstack-selftest")
    cache.observe({"agents": [remote, test]})
    visible = cache.answer(body, only=True)
    assert json.loads(visible)["similarity"]["eligible"] == ["A", "B@east"]
    assert json.loads(visible)["similarity"]["pairs"] == [["A", "B@east", 1.]]
    with patch.object(ns, "description", side_effect=AssertionError("eager peer computation")):
        cache.observe({"agents": [test, dict(remote, ctx_used=72)]})
    assert cache.answer(body, only=True) is visible
    cache.observe({"agents": [dict(remote, task="配色")]})
    assert json.loads(cache.answer(body, only=True))["similarity"]["pairs"] == []
    cache.observe({"agents": [dict(remote, shareable=False)]})
    assert json.loads(cache.answer(body, only=True))["similarity"]["eligible"] == ["A"]


def test_dashboard_drag_loads_only_similarity():
    html = (Path(__file__).resolve().parents[1] / "dashboard/index.html").read_text()
    start = html.index("function refreshNetWork()")
    subprocess.run(["node", "-e", html[start:html.index("\n}", start)+2] + r"""
const assert=require('node:assert/strict');
const gWin=1,netWork={refresh:load=>load()};
const fetch=async path=>{
  assert.equal(path,'/api/graph?days=1&similarity=only');
  return {ok:true,json:async()=>({similarity:{eligible:[],pairs:[]}})};
};
refreshNetWork().then(data=>assert.deepEqual(data,{eligible:[],pairs:[]}));
"""], check=True)
