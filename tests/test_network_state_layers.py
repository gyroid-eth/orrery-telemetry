"""Working rings turn outside the live graph and track their agents on screen."""
import pytest

from test_dashboard_help_map import demo_page  # noqa: F401 - the published demo bundle


@pytest.fixture
def network(demo_page):  # noqa: F811
    client, js, _size, open_page = demo_page
    open_page("demo=1")
    # Stop polling and physics, but keep the page's animations and transitions.
    js("""(()=>{
      netTick=async()=>{};runSim=()=>{};cancelAnimationFrame(simRAF);simRAF=0;mailPulseStop();
      gmap.clear();gedges=[];gspawn=[];
      for(const [name,x,actState] of [['Alpha',300,'work'],['Beta',450,'work'],['Gamma',600,'wait']])
        gmap.set(name,{name,x,y:300,vx:0,vy:0,fixed:true,running:true,present:true,state:'run',
          actState,ctxUsed:30,role:'none',isRemote:name==='Beta',_nextSpeakTs:Infinity});
      const style=document.createElement('style');
      style.textContent='body>:not(#net):not(:has(#net)){display:none!important}';
      document.head.append(style);
      buildEls();Object.assign(gView,{vx:100,vy:150,k:1});viewUserAdjusted=true;fitPending=false;applyView();
    })()""")
    return client, js


# A rotated square's bounding box grows as it turns. Measure the circle's diameter
# from its own screen scale, and its centre from the actual box.
RINGS = """(async()=>{
  await new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)));
  const all=q=>[...document.querySelectorAll(q)],sources=all('#gsvg .motion-ring');
  const copies=all('.ring-layer .work-ring circle');
  const spins=el=>el.getAnimations().filter(a=>a.animationName==='motion-spin'&&a.playState==='running');
  const fades=[...sources,...copies].flatMap(el=>el.getAnimations()).filter(a=>a.effect.getTiming().iterations===1);
  await Promise.all(fades.map(a=>a.finished));
  const box=el=>{
    const r=el.getBoundingClientRect(),m=el.getScreenCTM();
    return [r.x+r.width/2,r.y+r.height/2,2*el.r.baseVal.value*Math.hypot(m.a,m.b)];
  };
  const visible=el=>getComputedStyle(el).visibility==='visible'&&+getComputedStyle(el).opacity>0
    &&el.getBoundingClientRect().width>0;
  return {
    svgSpins:sources.flatMap(spins).length,
    shown:sources.filter(visible).length,
    originals:Object.fromEntries([...gEls.node].filter(([,o])=>o.grp.classList.contains('act-work'))
      .map(([name,o])=>[name,box(o.grp.querySelector('.motion-ring'))])),
    copies:copies.map(el=>({at:box(el),visible:visible(el),
      periods:spins(el.closest('.work-ring')).map(a=>a.effect.getTiming().duration)}))
  };
})()"""


def together(js, *names, moving=True):
    seen = js(RINGS)
    assert seen["svgSpins"] == 0, seen
    assert seen["shown"] == 0, seen
    assert sorted(seen["originals"]) == sorted(names), seen
    assert len(seen["copies"]) == len(names), seen
    for copy in seen["copies"]:
        assert copy["visible"], seen
        assert copy["periods"] == ([1500] if moving else []), seen
    for at in seen["originals"].values():
        assert any(copy["at"] == pytest.approx(at, abs=1) for copy in seen["copies"]), seen
    return seen["originals"]


def test_rings_track_panning_dragging_and_zooming(network):
    client, js = network
    before = together(js, "Alpha", "Beta")
    for dx, dy in [(75, 60), (0, 0)]:  # drag the background, then Alpha itself
        x, y, _ = before["Alpha"]
        x, y = x + dx, y + dy
        client.call("Input.dispatchMouseEvent", type="mousePressed", x=x, y=y, button="left", buttons=1, clickCount=1)
        for step in (15, 40):
            client.call("Input.dispatchMouseEvent", type="mouseMoved", x=x+step, y=y+step, button="left", buttons=1)
            js("OrreryNetworkCore.paint(gmap,gEls,NSIZE,true)")  # normally done by physics
            now = together(js, "Alpha", "Beta")
        client.call("Input.dispatchMouseEvent", type="mouseReleased", x=x+40, y=y+40, button="left", clickCount=1)
        for name in before:
            shift = 40 if dx or name == "Alpha" else 0
            assert now[name][:2] == pytest.approx([v + shift for v in before[name][:2]], abs=1)
        before = now
    for delta in (-120, 120):
        x, y, _ = before["Beta"]
        client.call("Input.dispatchMouseEvent", type="mouseWheel", x=x, y=y, deltaX=0, deltaY=delta)
        now = together(js, "Alpha", "Beta")
        assert (now["Alpha"][2] - before["Alpha"][2]) * delta < 0
        before = now


def test_rings_follow_work_start_stop_and_removal(network):
    _, js = network
    together(js, "Alpha", "Beta")
    js("gmap.get('Alpha').actState='wait';netPatchNode('Alpha')")
    together(js, "Beta")
    # Starting in place fades from zero. The copy must reach the final opacity.
    js("gmap.get('Gamma').actState='work';netPatchNode('Gamma')")
    together(js, "Beta", "Gamma")
    assert js("[...document.querySelectorAll('.ring-layer circle')].map(e=>+getComputedStyle(e).opacity).sort()") == [0.9, 1]
    js("gmap.delete('Beta');buildEls()")
    together(js, "Gamma")
    js("gmap.clear();buildEls()")
    together(js)


@pytest.mark.parametrize("time_travel", [False, True])
def test_replay_uses_only_the_original_rings(network, time_travel):
    _, js = network
    together(js, "Alpha", "Beta")
    js(f"localStorage.setItem('agentdash.tt','{int(time_travel)}')")
    js("""(()=>{_rbPlay=()=>{};const now=Date.now()/1000;
      window.fetch=async()=>({ok:true,json:async()=>({ok:true,since_ts:now-60,now_ts:now,
        events:[{ts:now-30,kind:'mail_sent',agent:'Alpha',sender:'Alpha',recipient:'Beta'}],
        initial_state:{ts:now-60,alive_agents:['Alpha','Beta']}})})})()""")
    js("startReplay(['Alpha','Beta'])")
    assert js("document.body.classList.contains('replay-on')")
    replay = js(RINGS)
    assert not replay["copies"], replay
    assert replay["shown"] == 2, replay
    js("stopReplay()")
    together(js, "Alpha", "Beta")


def test_reduced_motion_stops_the_rings_without_hiding_them(network):
    client, js = network
    together(js, "Alpha", "Beta")
    for value in ("reduce", "no-preference"):
        client.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-reduced-motion", "value": value}])
        together(js, "Alpha", "Beta", moving=value == "no-preference")
