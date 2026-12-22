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
function el(){return {style:{opacity:''},children:[],setAttribute(){},
 appendChild(child){child.parent=this;this.children.push(child)},
 remove(){this.parent.children=this.parent.children.filter(x=>x!==this)},
 querySelectorAll(){return [this.face]}}}
global.document={createElementNS:el};
const node=new Map(['a','b','c','d','e'].map(k=>[k,{grp:{...el(),face:el()},lbl:el()}]));
w.highlight({node},'a',false,.10);
assert.ok([...node.values()].every(o=>!o.grp.children.length));
w.highlight({node},'a',true,.10);
assert.equal(node.get('b').grp.children[0].children[1].textContent,'0.10');
assert.equal(node.get('c').grp.children.length,0);
assert.equal(node.get('e').grp.style.opacity,'');
assert.ok(node.get('b').grp.face.style.opacity>node.get('c').grp.face.style.opacity);
w.highlight({node},'a',true,0);
assert.equal(node.get('d').grp.children.length,0);
w.clear();
assert.ok([...node.values()].every(o=>!o.grp.children.length&&o.grp.face.style.opacity===''));
"""], cwd=Path(__file__).resolve().parents[1], check=True)
