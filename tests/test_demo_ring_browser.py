"""The demo's narration ring lands on the agent (or control) each beat talks about."""
from __future__ import annotations

import json
import time

import pytest

from test_dashboard_help_map import demo_page  # noqa: F401  (fixture: the published demo bundle)

RING = """(()=>{const r=document.querySelector('#demo-ring').getBoundingClientRect();
  return r.width?{x:r.left+r.width/2,y:r.top+r.height/2,w:r.width}:null})()"""


@pytest.mark.parametrize("story", ["research", "bugreport"])
def test_every_beat_that_points_at_something_shows_its_ring(demo_page, story):  # noqa: F811
    client, js, _size, open_page = demo_page
    open_page(f"demo=1&story={story}")
    beats = js("AGENTSTACK_DEMO.beats().map(b=>({at:b.at,who:b.who||null,look:b.look||null}))")
    pointing = [b for b in beats if b["who"] or b["look"]]
    assert len(pointing) > 10
    # Hold the story on one beat at a time; the page keeps polling and moving.
    js("window.__at=0;AGENTSTACK_DEMO.phase=()=>__at;0")
    shown = js("""(async()=>{const out=[];
      for(const b of AGENTSTACK_DEMO.beats().filter(b=>b.who||b.look)){
        __at=b.at;TelemetryDemoTour.tick();
        await new Promise(r=>setTimeout(r,450));
        const r=document.querySelector('#demo-ring').getBoundingClientRect();
        out.push({at:b.at,who:b.who||null,w:r.width});
      }return out;})()""")
    named = {b["who"] for b in pointing if b["who"]}
    mounted = set(js("[...gEls.node.keys()]"))
    missing = [s for s in shown if not s["w"] and (not s["who"] or s["who"] in mounted)]
    assert named and not missing, missing


def test_the_ring_stays_on_a_moving_agent(demo_page):  # noqa: F811
    client, js, _size, open_page = demo_page
    open_page("demo=1&story=research")
    who = js("""(()=>{const names=new Set(gEls.node.keys());
      const b=AGENTSTACK_DEMO.beats().find(b=>names.has(b.who));
      AGENTSTACK_DEMO.phase=()=>b.at;TelemetryDemoTour.tick();return b.who})()""")
    halo = f"""(()=>{{const r=gEls.node.get({json.dumps(who)}).grp.querySelector('.node-halo').getBoundingClientRect();
      return {{x:r.left+r.width/2,y:r.top+r.height/2,w:r.width}}}})()"""
    for shift in (0, 60, -45):
        js(f"(()=>{{const g=gmap.get({json.dumps(who)});g.x+={shift};netPlaceNode({json.dumps(who)},gEls.node.get({json.dumps(who)}))}})()")
        time.sleep(.1)
        both = js(f"new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r([{RING},{halo}]))))")
        assert both[0], both
        assert abs(both[0]["x"] - both[1]["x"]) < 6 and abs(both[0]["y"] - both[1]["y"]) < 6, both
