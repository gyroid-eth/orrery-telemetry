"""Shared glyph DOM matches the legacy renderer for all observable states."""
import json
import os
import shutil
import subprocess
from pathlib import Path
import pytest
ROOT=Path(__file__).resolve().parents[1]
HARNESS="\nclass El {\n constructor(tag){this.tag=tag;this.attrs={};this.children=[];this.textContent='';this.classList={add:x=>this.attrs.class+=' '+x};}\n setAttribute(k,v){this.attrs[k]=String(v);}\n appendChild(x){this.children.push(x);return x;}\n insertBefore(x,before){this.children.splice(this.children.indexOf(before),0,x);}\n querySelectorAll(){return [];}\n addEventListener(){}\n}\nglobal.document={createElementNS:(ns,tag)=>new El(tag)};\nglobal.window={};Date.now=()=>0;\nconst cases=[\n {state:'run',running:true,role:'parent',actState:'work',ctxUsed:40,model:'codex'},\n {state:'run',running:true,role:'child',actState:'wait',ctxUsed:90,model:'claude'},\n {state:'run',running:true,role:'both',actState:'ask',provider:'google'},\n {state:'run',running:true,role:'none',actState:'question'},\n {state:'finished',role:'none'}, {state:'gone',role:'child'},\n {retired:true,role:'parent'}, {state:'unknown',role:'none'}, {state:'run',running:true,role:'none',requested_name:'Requested'}];\nfunction snapshot(e){return {tag:e.tag,attrs:e.attrs,text:e.textContent,children:e.children.map(snapshot)};}\n"
LOCAL_MAKERS_JS = (ROOT / 'dashboard/local_model_makers.js').read_text()


def test_shared_network_medallion_keeps_legacy_shape():
    node=shutil.which('node')
    if not node:pytest.skip('node is unavailable')
    script=HARNESS+LOCAL_MAKERS_JS+(ROOT/'dashboard/network_node.js').read_text()+"process.stdout.write(JSON.stringify(cases.map(g=>snapshot(window.OrreryNetworkNode.render('Alpha',g,{avatar:()=>null})))));"
    result=subprocess.run([node,'-e',script],capture_output=True,text=True,check=True,timeout=10)
    assert json.loads(result.stdout)==json.loads((ROOT/'tests/fixtures/network_node_legacy.json').read_text())
    html=(ROOT/'dashboard/index.html').read_text()
    assert 'window.OrreryNetworkNode.render(name,g,' in html


def test_open_code_badge_uses_the_provider_for_both_native_harnesses():
    node = shutil.which('node')
    if not node:
        pytest.skip('node is unavailable')
    script = HARNESS + LOCAL_MAKERS_JS + (ROOT / 'dashboard/network_node.js').read_text() + """
const api=window.OrreryNetworkNode;
const rows=[
  {name:'ProbeCurie',provider:'opencode-go',harness:'dsh',model:'deepseek-v4.1-flash'},
  {name:'ProbeNewton',provider:'opencode-go',harness:'hermes',model:'gpt-6-luna'},
];
process.stdout.write(JSON.stringify(rows.map(row=>{
  const provider = api.providerKeyFor(row);
  const logo = api.providerBadge(provider, 0, 0).children.find(el => el.tag === 'image');
  return [provider, logo.attrs.href, logo.attrs['data-provider']];
})));
"""
    result = subprocess.run([node, '-e', script], capture_output=True, text=True, check=True, timeout=10)
    assert json.loads(result.stdout) == [
        ['opencode-go', '/assets/opencode-go-dark.svg?v=0', 'opencode-go'],
        ['opencode-go', '/assets/opencode-go-dark.svg?v=0', 'opencode-go'],
    ]


def test_only_a_real_rename_keeps_the_amber_substitution_mark():
    """A hyphen/space/case difference is the same identity; amber means a rename."""
    node = shutil.which('node')
    if not node:
        pytest.skip('node is unavailable')
    script = HARNESS + LOCAL_MAKERS_JS + (ROOT / 'dashboard/network_node.js').read_text() + """
const labelClass=requested=>{
  const grp=window.OrreryNetworkNode.render('AaaBbb',{state:'run',running:true,requested_name:requested},{avatar:()=>null});
  return grp.children.find(child=>child.tag==='text').attrs.class||null;
};
process.stdout.write(JSON.stringify({
  hyphen:labelClass('Aaa-Bbb'),
  space:labelClass('aaa bbb'),
  same:labelClass('AaaBbb'),
  real:labelClass('OtherName'),
}));
"""
    result = subprocess.run([node, '-e', script], capture_output=True, text=True, check=True, timeout=10)
    assert json.loads(result.stdout) == {
        'hyphen': None,
        'space': None,
        'same': None,
        'real': 'nlab-subst',
    }


def test_a_declared_wait_is_written_below_the_name():
    node = shutil.which('node')
    if not node:
        pytest.skip('node is unavailable')
    script = HARNESS + LOCAL_MAKERS_JS + (ROOT / 'dashboard/network_node.js').read_text() + """
const label=(until,overdue,extra)=>{
  const g={state:'run',running:true,actState:'wait',declared_wait:{reason:'Fixture CI run',until,overdue},...extra};
  const texts=window.OrreryNetworkNode.render('Alpha',g,{avatar:()=>null}).children.filter(el=>el.tag==='text');
  return texts.slice(1).map(el=>[el.textContent,+el.attrs.y,el.attrs.style.split('fill:')[1]]);
};
process.stdout.write(JSON.stringify([
  label(52200,false),label(300,true),label(300,true,{mail_status:'unavailable'})]));
"""
    result = subprocess.run([node, '-e', script], capture_output=True, text=True, check=True, timeout=10,
                            env={**os.environ, 'TZ': 'UTC'})
    assert json.loads(result.stdout) == [
        [['WAIT UNTIL 14:30', 43, 'var(--ink-dim)']],
        [['WAIT OVERDUE 00:05', 43, 'var(--alert)']],
        [['MAIL UNAVAILABLE', 43, 'var(--ink-dim)']],
    ]
