"""The NETWORK page draws and clears an agent's "!" and "?" when only its state changes."""
import pytest

from test_dashboard_help_map import demo_page  # noqa: F401 - fixture

# The page's own poll, answered with one held graph in which only one agent's state differs.
HOLD = """(async()=>{const real=window.fetch;let held=null;window.state={};window.shown={};
  window.fetch=async(...a)=>{
    if(!String(a[0]?.url||a[0]).includes('/api/graph'))return real(...a);
    if(!held)held=await (await real(...a)).json();
    const graph=structuredClone(held);
    for(const node of graph.nodes)if(node.name in state)node.act_state=state[node.name];
    for(const node of graph.nodes)if(node.name in shown)node.act_disp=shown[node.name];
    return new Response(JSON.stringify(graph),{headers:{'Content-Type':'application/json'}});
  };
  await netTick();
  window.who=held.nodes.find(node=>node.running&&node.act_state==='work'&&!node.isRemote).name;
  await netTick();window.kept=gEls.node.get(who).grp;return who;})()"""
POLL = """(async()=>{state[who]=%r;await netTick();
  // The visible glyph is mounted after the frame that adds or removes the mark.
  await new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(done)));
  const node=gEls.node.get(who).grp,mark=node.querySelector('.askbub,.qbub');
  const glyphs=[...document.querySelectorAll('.state-layer .askbub,.state-layer .qbub')].map(e=>e.textContent);
  return {mark:mark?.getAttribute('class')||null,text:mark?.textContent||null,glyphs,same:node===kept};})()"""


@pytest.mark.parametrize("steps", [["ask", "work"], ["question", "wait"], ["ask", "question", "work"]])
def test_the_mark_follows_the_state_without_redrawing_the_agent(demo_page, steps):  # noqa: F811
    _client, evaluate, _size, open_page = demo_page
    open_page()
    assert evaluate(HOLD)
    others = evaluate(POLL % "work")["glyphs"]
    marks = {"ask": ("askbub", "!"), "question": ("qbub", "?")}
    for state in steps:
        seen = evaluate(POLL % state)
        name, text = marks.get(state, (None, None))
        assert (seen["mark"], seen["text"]) == (name, text), (state, seen)
        assert sorted(seen["glyphs"]) == sorted([*others, *([text] if text else [])]), (state, seen)
        assert seen["same"], state


def test_the_node_the_header_and_the_panel_show_act_disp(demo_page):  # noqa: F811
    """A waiting row that Telemetry shows as working (#1352)."""
    _client, evaluate, _size, open_page = demo_page
    open_page()
    assert evaluate(HOLD)
    look = """(async()=>{state[who]='wait';Object.assign(shown,%s);await netTick();
      const node=gEls.node.get(who).grp;
      renderPanelSummary(who,{act_state:'wait',ctx_used:10,act_disp:shown[who]},{});
      return {node:['act-work','act-wait'].filter(name=>node.classList.contains(name)),
        working:+document.getElementById('g-work').textContent,
        panel:document.getElementById('tm-summary').textContent.match(/working|waiting/)[0]};})()"""
    before = evaluate(look % "{}")
    assert (before["node"], before["panel"]) == (["act-wait"], "waiting")
    assert evaluate(look % "{[who]:'work'}") == {
        "node": ["act-work"], "working": before["working"] + 1, "panel": "working"}
