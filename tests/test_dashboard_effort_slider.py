"""The panel's effort slider: what it calls a level nobody has observed."""
from __future__ import annotations

import json
from pathlib import Path
import re
import subprocess

INDEX = Path(__file__).resolve().parents[1] / "dashboard" / "index.html"

ELEMENTS = r"""
function makeEl(id){
  const classes=new Set();
  return {id,value:'',checked:false,disabled:false,hidden:false,textContent:'',
    style:{},dataset:{},children:[],_html:'',listeners:{},attrs:{},
    classList:{toggle(c,on){if(on===undefined?!classes.has(c):on)classes.add(c);else classes.delete(c);},
      add(c){classes.add(c)},remove(c){classes.delete(c)},contains(c){return classes.has(c)}},
    setAttribute(k,v){this.attrs[k]=v;},
    addEventListener(type,callback){this.listeners[type]=callback;},
    dispatchEvent(event){this.listeners[event.type]?.(event);},focus(){},
    append(...children){this.children.push(...children);},
    replaceChildren(...children){this.children=[...children];this._html='';},
    get innerHTML(){return this._html},
    set innerHTML(v){this._html=v;this.children=[];},
    querySelectorAll(selector){
      const found=[],match=el=>selector.startsWith('.')?el.className?.split(' ').includes(selector.slice(1)):
        selector.startsWith('[data-')?Object.hasOwn(el.dataset,selector.slice(6,-1)):el.id===selector;
      const visit=el=>{for(const child of el.children){if(match(child))found.push(child);visit(child);}};
      visit(this);return found;
    },
    querySelector(selector){return this.querySelectorAll(selector)[0]||null;}};
}
const document={createElement:makeEl,createElementNS:(_namespace,tag)=>makeEl(tag)};
const window=globalThis,out={};
"""


def run_slider(scenario):
    slider = re.search(r"^window\.EffortSlider=\{\n.*?^\};", INDEX.read_text(encoding="utf-8"), re.M | re.S)
    script = ELEMENTS + slider.group(0) + scenario + "\nprocess.stdout.write(JSON.stringify(out));"
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def test_effort_slider_distinguishes_unobserved_live_values_from_defaults():
    result = run_slider("""
const host=makeEl('effort'),levels=['low','high','xhigh'];
function label(){
  return [host.querySelector('.effort-value').textContent,
          host.querySelector('.effort-range').attrs['aria-valuetext']];
}
out.labels=[{}, {value:null}, {value:''}, {value:'  '}, {value:'default'},
            {value:'xhigh'}, {live:false,value:null}].map(options=>{
  EffortSlider.mount(host,{levels,live:true,...options});
  return label();
});
out.commits=[];
EffortSlider.mount(host,{levels,live:true,onCommit:value=>out.commits.push(value)});
const input=host.querySelector('.effort-range');
input.value=1;
input.dispatchEvent({type:'input'});
out.selected=label();
input.dispatchEvent({type:'change'});
""")
    expected = ["Not observed"] * 4 + ["Default", "X-high", "Default"]
    assert result["labels"] == [[label, label] for label in expected]
    assert result["selected"] == ["High", "High"]
    assert result["commits"] == ["high"]
