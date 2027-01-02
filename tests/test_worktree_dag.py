"""Graph protocol, synthetic local repositories and isolated Chromium."""
import json

import pytest

from dashboard import worktrees as wt, worktree_peers as peers, worktree_dag as dag, server
from mobile_reader_browser import phone  # noqa: F401
from test_unpushed_work import world, request_card, git, commit  # noqa: F401
from test_worktrees import repos  # noqa: F401


def catalog(request, suffix=""):
    code, _, body = request("/api/worktrees"+suffix, headers=[(wt.HEADER, "1")])
    assert code == 200
    return json.loads(body)


def sample(repos, request_card):
    _, main, feature = repos
    git(main, "remote", "remove", "origin")
    git(feature, "branch", "checkpoint")
    commit(feature, "stack")
    git(main, "merge", "--no-ff", "feat/test", "-m", "Integrate the work")
    commit(feature, "later")
    (feature/"change").write_text("body never sent")
    r = next(r for r in catalog(request_card)["repos"] if r["name"] == "launch")
    return r, catalog(request_card, "/history?repo="+r["id"]+"&page="+r["dag"])


def test_local_graph(repos, request_card, monkeypatch):
    _, main, feature = repos
    probes = []
    real = wt.work._uncommitted

    def probe(git):
        probes.append(True)
        return real(git)

    monkeypatch.setattr(wt.work, "_uncommitted", probe)
    r, page = sample(repos, request_card)
    assert not r["history_available"] and page["base"] == "main"
    assert len(probes) <= dag.PROBES
    nodes = {p["oid"]: p for p in page["dag"]}
    assert nodes[page["root"]]["parents"] == git(main, "show", "-s", "--format=%P", "HEAD").decode().split()
    head = git(feature, "rev-parse", "HEAD").decode().strip()
    assert nodes[head]["checkouts"][0]["dirty"] is True
    assert any("checkpoint" in n.get("refs", []) for n in nodes.values())
    assert not any(t["branch"] == "private" for n in nodes.values() for t in n.get("checkouts", []))
    assert "body never sent" not in json.dumps(page)
    assert dag.resolve(((main,), None), False, r["id"], r["dag"]) is None
    assert dag.resolve(wt._scope([repos[0]], None), True, r["id"], r["dag"]) is None


def test_peer_graph(repos, request_card):
    r, page = sample(repos, request_card)
    page["dag"][0].update(title="/private/path", remote="https://invalid.example", patch="test")
    wire = peers.project(page)
    assert wire == peers.project(wire)
    assert not any(word in json.dumps(wire) for word in ["/private/", "invalid.example", "patch", "revision"])
    cfg = {"peers": {"fixture": {"mail_only": False}}}
    listing = peers.project(dict(repos=[r], unassigned=[]))

    def relay(cfg, peer, method, path, *args, **kwargs):
        return 200, "application/json", json.dumps(wire if "?" in path else listing).encode()

    def read(suffix):
        code, result = peers.collect(peers.PEERS+suffix, lambda: cfg, (), server._with_peer_relay_deadline, relay)
        assert code == 200
        return result

    group = read("")["repos"][0]
    result = read("?repo="+group["id"]+"&page="+group["graphs"]["fixture"])
    for original, projected in zip(wire["dag"], result["dag"]):
        if "inspect" in original:
            assert projected["inspect"] != original["inspect"]
            original["inspect"] = projected["inspect"]
    assert result["machine"] == "fixture" and result["dag"] == wire["dag"]


def test_limited_tips_dirty_rotation_parallel_octopus(repos, request_card, monkeypatch):
    root, main, _ = repos
    git(main, "remote", "remove", "origin")
    parent = git(main, "rev-parse", "HEAD").decode().strip()
    for i in range(26):
        oid = git(main, "commit-tree", "HEAD^{tree}", "-p", parent, "-m", f"Work {i}").decode().strip()
        git(main, "branch", f"side-{i}", oid)
        if i < 5:
            git(main, "worktree", "add", str(root/f"work-{i}"), f"side-{i}")
    git(main, "merge", "--no-ff", "side-0", "side-1", "-m", "Local merge")
    real = dag._log
    counts = []

    def bounded(place, deadline, tips, *args):
        counts.append(len(tips))
        return real(place, deadline, tips, *args)

    monkeypatch.setattr(dag, "_log", bounded)
    monkeypatch.setattr(wt.prs, "snapshots", lambda *_: pytest.fail("unexpected GitHub refresh"))
    r = next(r for r in catalog(request_card)["repos"] if r["name"] == "launch")
    url = "/history?repo="+r["id"]+"&page="
    first = catalog(request_card, url+r["dag"])
    second = catalog(request_card, url+first["more"])
    assert counts[0] == 20 and 0 < counts[1] <= 20
    assert len(next(n for n in first["dag"] if n["oid"] == first["root"])["parents"]) == 3
    assert any(t["dirty"] is None for n in first["dag"] for t in n.get("checkouts", []))
    assert len({n["oid"] for n in first["dag"] + second["dag"]}) >= 27


def test_unborn_head_and_distinct_tracking_tips(repos, request_card):
    root, main, _ = repos
    git(root, "init", "-q", "-b", "trunk", "empty")
    def read():
        r = next(r for r in catalog(request_card)["repos"] if r["name"] == "launch")
        return catalog(request_card, "/history?repo="+r["id"]+"&page="+r["dag"])
    page = read()
    heads = {ref:n["oid"] for n in page["dag"] for ref in n.get("refs", [])}
    assert heads["origin/main"] == page["root"] != heads["main"]
    empty = root/"empty"
    (empty/"first").write_text("draft")
    def agents():
        return []
    def query(suffix):
        return wt.read("/api/worktrees"+suffix, [root], agents, history=lambda _: [str(empty)])[1]
    r, = query("")["repos"]
    graph = query("/history?repo="+r["id"]+"&page="+r["dag"])
    point, = graph["dag"]
    assert not graph["root"] and point["title"] == "First changes" and not point["parents"]


@pytest.mark.parametrize("phone", [(390,844),(1440,900)], indirect=True)
def test_graph_view(phone, repos, request_card):
    client, js, wait, _ = phone
    repo, page = sample(repos, request_card)
    js("""OrreryMobileTerminal.close();OrreryMobileGraph.show();
    const q=s=>document.querySelector(s), origFetch=window.fetch, calls=[], errors=[];
    window.addEventListener('error',e=>errors.push(e.message));
    const graph="""+json.dumps(page)+""",repo="""+json.dumps(repo)+""";
    window.fetch=async (url,opts)=>{
      if(!url.startsWith('/view/worktrees'))return origFetch(url,opts);
      calls.push(url);
      if(url.includes('history?'))return Response.json(graph);
      return Response.json({v:2,revision:'v',repos:url.endsWith('/peers')?[]:[repo],activities:[]});
    };
    q('.wt-switch button:last-child').click()""")
    wait("!!q('.wd-dirty')")
    assert js("q('.wd-group').textContent") == "Needs you"
    assert js("q('.wd-status.wd-dirty').innerText.includes('Local')")
    assert js("!!q('.wd-edge') && !!q('.wd-point') && !q('.wh-row')")
    assert js("!q('.wd-body').innerText.includes('Merged') && !!q('.wd-place')")
    js("const row=q('.wd-status.wd-dirty').closest('.wd-row').querySelector('.wd-select');row.focus()")
    if js("innerWidth>700"):
        client.call("Input.dispatchKeyEvent", type="keyDown", key="ArrowDown", code="ArrowDown")
        js("row.blur();row.focus()")
        wait("!!q('.wd-hover') && !!q('.wd-lit')")
        js("row.parentElement.dispatchEvent(new PointerEvent('pointerenter',{pointerType:'mouse',clientX:1439,clientY:899}))")
        wait("!!q('.wd-hover')")
        assert js("q('.wd-hover').getBoundingClientRect().right<=innerWidth")
        js("row.blur();row.focus();row.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}))")
        assert js("!q('.wd-hover')")
    js("row.click()")
    wait("!!q('.wd-card:not(.wd-hover)')")
    assert js("q('.wd-card').innerText.includes('feat/test') && !!q('.wd-lit')")
    assert js("q('.wt-view').scrollWidth<=q('.wt-view').clientWidth")
    js("q('.wd-close').click()")
    assert js("q('.wt-view').scrollWidth<=q('.wt-view').clientWidth")
    assert js("!errors.length")


def test_old_dirty_head_keeps_connecting_parents(repos, request_card, monkeypatch):
    _, main, feature = repos
    git(main, "remote", "remove", "origin")
    git(main, "merge", "--no-ff", "feat/test", "-m", "Integrate")
    commit(main, "advance")
    (feature/"dirty").write_text("pending")
    original = dag._log

    def aged(*args):
        points = original(*args)
        for point in points:
            point["at"] = 1
        return points

    monkeypatch.setattr(dag, "_log", aged)
    repo = next(r for r in catalog(request_card)["repos"] if r["name"] == "launch")
    page = catalog(request_card, "/history?repo="+repo["id"]+"&page="+repo["dag"])
    points = {n["oid"]:n for n in page["dag"]}
    old = git(feature, "rev-parse", "HEAD").decode().strip()
    assert points[old]["checkouts"][0]["dirty"]
    assert old in points[points[page["root"]]["parents"][0]]["parents"]


def test_many_checkouts_keep_dirty_and_active_first(repos, request_card, monkeypatch):
    original = dag._catalog

    def many(*args):
        boxes = original(*args)
        for oid, entries in boxes.items():
            if entries:
                rows = [dict(entries[0], id=wt._id(i), dirty=False, agents=[]) for i in range(35)]
                rows[-1]["dirty"] = True
                rows[-2]["agents"] = [dict(name="Working", state="work")]
                boxes[oid] = rows
        return boxes

    monkeypatch.setattr(dag, "_catalog", many)
    r = next(r for r in catalog(request_card)["repos"] if r["name"] == "launch")
    page = catalog(request_card, "/history?repo="+r["id"]+"&page="+r["dag"])
    for data in (page, peers.project(page)):
        n = next(n for n in data["dag"] if n.get("checkouts"))
        assert len(n["checkouts"]) == 32 and n["moreCheckouts"] == 3
        assert n["checkouts"][0]["dirty"] and n["checkouts"][1]["agents"]


def setup_graph(phone, script):
    _, js, wait, _ = phone
    js("""OrreryMobileTerminal.close();OrreryMobileGraph.show();
      const q=s=>document.querySelector(s), all=s=>[...document.querySelectorAll(s)];
      const original=window.fetch, now=Math.floor(Date.now()/1000), id='a'.repeat(32), key='f'.repeat(64);
      const point=(k,parents,extra={})=>({oid:k,parents,title:'Private '+k,at:now,...extra});
      const graph={shallow:false,page:id,base:'main',root:'base',dag:[point('base',[])]};
      const repo={id,repoKey:key,name:'Private repo',dag:id,trees:[]};
      const local={v:2,can_edit:true,revision:'1',repos:[repo]};
      const remote={v:2,revision:'1',repos:[],activities:[]}, calls=[];
      let peer,saved,inventory;
      const row=title=>all('.wd-row').find(r=>r.querySelector('.wd-label').textContent===title);
      """+script+"""
      window.fetch=async (url,opts)=>{
        if(!url.startsWith('/view/worktrees'))return original(url,opts);
        calls.push(url);
        if(url.endsWith('/title')){saved=JSON.parse(opts.body);return Response.json({...saved,revision:'changed'});}
        if(url.endsWith('/inventory'))return Response.json(inventory||{repos:[{name:'Sample',trees:[
          {id:'extra',title:'Unloaded branch',agents:[]}]}]});
        if(url.includes('history?'))return Response.json(graph);
        if(url.includes('peers?'))return Response.json(peer);
        if(url.endsWith('/peers'))return Response.json(remote);
        return Response.json(local);
      };
      q('.wt-switch button:last-child').click()""")
    wait("!!q('.wd-row') && !q('.wh-header').innerText.includes('Syncing')")
    # Initial ResizeObserver and graph completion both schedule a redraw.
    # Finish those frames before retaining any controls for a real click.
    js("new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(()=>done(true))))")
    return js, wait


@pytest.mark.parametrize("phone", [(390,844),(1060,844),(280,844)], indirect=True)
def test_hidden_parent_links_and_navigation(phone):
    js, wait = setup_graph(phone, """
      if(innerWidth===280)document.documentElement.classList.add('wt-rail');
      graph.dag=[
        point('menu',['middle'],{at:now-1}),
        point('rings',['middle'],{at:now-2,checkouts:[{id,agents:[{name:'River',state:'work'}]}]}),
        point('middle',['base'],{at:now-50}),
        point('base',['old','feature'],{pr:42,title:'Release',at:now-60}),
        point('feature',['old'],{at:now-70}),
        point('old',[],{at:now-80})];
      for(let i=0;i<8;i++)graph.dag.push(point('extra'+i,['base'],{at:now-10-i}));
    """)
    if js("innerWidth===1060"):
        js("q('.wt-view').style.cssText='width:1000px!important;max-width:none!important'")
        wait("!q('.wt-view').classList.contains('wt-small')")
    assert js("!row('Private middle') && !!row('Private rings')")
    assert js("""(()=>{
      const pos=r=>r.offsetTop+r.offsetHeight/2;
      const a=pos(row('Private rings')), b=pos(row('Release'));
      return all('.wd-edge').some(e=>{
        const y=e.getPointAtLength(0).y, z=e.getPointAtLength(e.getTotalLength()).y;
        return Math.min(y,z)===a && Math.max(y,z)===b;
      });
    })()""")
    js("row('Private rings').click()")
    assert js("all('.wd-origin').map(e=>e.textContent)") == ['From · Private middle ›','Earlier · Release ›']
    js("q('.wd-origin').click()")
    wait("row('Private middle')?.querySelector('.wd-select').ariaExpanded==='true'")
    js("q('.wd-origin').click()")
    assert js("all('.wd-origin').map(e=>e.textContent)") == ['From · Private old ›','Merged in · Private feature ›']
    js("all('.wd-origin')[1].click()")
    wait("row('Private feature')?.querySelector('.wd-select').ariaExpanded==='true'")


def test_dirty_link_skips_folded_day_without_following_merge_side(phone):
    js, _ = setup_graph(phone, """
      graph.dag=[point('base',[],{at:now-172800}),
        point('side',[],{at:now-172801}),
        point('head',['base','side'],{pr:7,at:now-86400,checkouts:[
          {id,dirty:true,branch:'Draft',agents:[]} ]})];
    """)
    js("q('.wd-unassigned').click();all('.wd-fold')[1].click()")
    assert js("all('.wd-edge').length===1 && q('.wd-edge').getAttribute('stroke-dasharray')==='3 3'")
    js("q('.wd-row').click()")
    assert js("all('.wd-origin').map(e=>e.textContent)") == ['Based on · Private head ›','Earlier · Private base ›']
    js("q('.wd-origin').click()")
    assert js("row('Private head').querySelector('.wd-select').ariaExpanded==='true'")


def test_hidden_dirty_head_and_unloaded_parent(phone):
    js, _ = setup_graph(phone, """
      graph.shallow=true;
      graph.dag=[point('base',['missing']),point('head',['base'],{checkouts:[
        {id,dirty:true,branch:'Draft',agents:[]} ]})];
      remote.repos=[{...repo,repoKey:'b'.repeat(64),graphs:{peer:id}}];
      peer={...graph,root:'missing',dag:[point('missing',[])]};
    """)
    js("q('.wt-search-toggle').click();q('.wt-search').value='Uncommitted';q('.wt-search').dispatchEvent(new Event('input'))")
    assert js("!q('.wd-edge') && !!q('.wd-point.wd-dirty')")
    js("row('Draft').click()")
    assert js("q('.wd-origin').textContent==='Based on · Private head ›'")
    js("q('.wd-origin').click()")
    assert js("!!q('.wd-edge[stroke-dasharray=\"3 3\"]')")
    js("q('.wd-origin').click()")
    assert js("!q('.wd-origin') && q('.wd-drawer').innerText.includes('From · missing')")


@pytest.mark.parametrize("phone", [(280,844),(1440,900),(393,844),(820,1180)], indirect=True)
def test_uncommitted_ring_and_missing_parent(phone):
    js, wait = setup_graph(phone, """
      if(innerWidth===280)document.documentElement.classList.add('wt-rail');
      graph.dag=[
        point('topic',['base'],{title:'Notifications',refs:['notifications'],checkouts:[{id,branch:'notifications',title:'Notifications',dirty:true,agents:[]}]}),
        point('base',['start','side'],{title:'Search',pr:42,at:now-180}),
        point('side',['start'],{title:'Search',at:now-300}),
        point('start',[],{title:'List',at:now-600}),
        point('other',['outside'],{title:'History',refs:['history'],at:now-900})];
    """)
    if js("innerWidth===1440"):
        js("q('.wt-view').style.cssText='width:1000px!important;max-width:none!important'")
        wait("!q('.wt-view').classList.contains('wt-small')")
    js("q('.wd-unassigned').click()")
    assert js("q('.wd-group').textContent==='Uncommitted'")
    assert js("all('.wd-point').map(g=>[...g.children].map(e=>Number(e.getAttribute('r'))))") == [
        [5.5], [4], [5, 2.3], [3], [4]]
    assert js("all('.wd-edge[stroke-dasharray=\"3 3\"]').length===1")
    assert js("all('.wd-edge').length===4")
    assert js("""all('.wd-point circle').every(c=>{
      const r=c.getBoundingClientRect();
      return r.width>0 && Math.abs(r.width-r.height)<=0.5;
    })""")
    assert js("q('.wd-edge').getScreenCTM().a===q('.wd-edge').getScreenCTM().d")


@pytest.mark.parametrize("phone", [(320, 720), (360, 800), (390, 844)], indirect=True)
def test_phone_timeline_search_stays_with_heading(phone):
    js, wait = setup_graph(phone, """
      const later=window.setTimeout;
      let retried=false;
      window.setTimeout=(fn,ms,...args)=>{
        if(ms===2000&&!retried){retried=true;return later(fn,0,...args);}
        return later(fn,ms,...args);
      };
      repo.name='sample-dashboard'.repeat(3);
      remote.status={one:'unavailable',two:'unavailable'};""")
    wait("retried && q('.wh-actions small').innerText && !q('.wh-header').innerText.includes('Syncing')")
    js("""window.aligned=()=>{
      const rect=s=>q(s).getBoundingClientRect(), h=rect('.wh-header h3'), b=rect('.wt-search-toggle');
      return b.width===44 && b.height===44 && Math.abs(h.top+h.height/2-b.top-22)<1 &&
        Math.abs(b.right-rect('.wh-header').right)<1 && rect('.wh-filter').width>=44 &&
        rect('.wh-pill-dot').width>0 && q('.wh-header').scrollWidth<=q('.wh-header').clientWidth;
    }""")
    assert js("aligned()")
    assert js("q('.wh-actions small').innerText") == 'one unavailable · two unavailable'
    js("q('.wh-actions small').textContent='one unavailable · Syncing…'")
    assert js("aligned()")
    js("q('.wh-filter').selectedIndex=1;q('.wh-filter').dispatchEvent(new Event('change'))")
    wait("q('.wh-filter').selectedIndex===1")
    js("q('.wh-actions small').textContent+=' · Syncing…'")
    assert js("aligned()")
    js("q('.wt-search-toggle').click()")
    wait("q('.wt-search').offsetWidth>0")


def test_repo_filter_scopes_activity_and_inventory(phone):
    js, wait = setup_graph(phone, """
      const work=name=>({title:'Task '+name,agents:[{name,state:'work'}]});
      repo.trees=[work('LocalA')];
      local.repos.push({...repo,id:'b',repoKey:'other',name:'Second',trees:[work('LocalB')]});
      local.unassigned=[{name:'Unknown',state:'work',role:'Task unknown'}];
      // Deliberately collide the local and peer ID namespaces.
      remote.repos=local.repos.map((r,i)=>({...r,id:i?id:'b',machines:['peer'],graphs:{peer:id}}));
      remote.activities=remote.repos.map((r,i)=>({...work(i?'PeerB':'PeerA'),machine:'peer',repo:r.id}));
      peer=graph;
      inventory={repos:local.repos.map((r,i)=>({...r,trees:[
        {id:'inv'+i,title:i?'Task StockB':'Task StockA',agents:[]}]}))};
      const displayed=()=>q('.wd-extra')?.innerText||'';
      const chooseRepo=v=>{const s=q('.wh-filter');s.value=v;s.dispatchEvent(new Event('change'));};
    """)
    wait("['LocalB','PeerB','Unknown'].every(x=>displayed().includes(x))")
    js("chooseRepo('0')")
    assert js("['LocalA','PeerA'].every(x=>displayed().includes(x))")
    assert not js("/LocalB|PeerB|Unknown/.test(displayed())")
    js("q('.wt-search-toggle').click();q('.wt-search').value='Task';q('.wt-search').dispatchEvent(new Event('input'))")
    wait("displayed().includes('StockA')")
    assert not js("/LocalB|PeerB|Unknown|StockB/.test(displayed())")
    js("chooseRepo('')")
    wait("['LocalB','PeerB','Unknown','StockB'].every(x=>displayed().includes(x))")


@pytest.mark.parametrize("phone", [(393,844),(820,1180),(1440,900)], indirect=True)
def test_combined_overflow_keeps_staffed_branches(phone):
    js, _ = setup_graph(phone, """
      for(let i=0;i<24;i++){
        const branch='topic/'+i,agents=i<8?[{name:'Worker'+i,state:'work',role:'Task '+i}]:[];
        graph.dag.push(point('tip'+i,['base'],{refs:[branch],
          checkouts:[{id:'tree'+i,branch,agents,dirty:true}]}));
      }
    """)
    assert js("all('.wd-point.wd-dirty').length===8 && all('.wd-unassigned').length===1")
    assert js("all('.wt-more').filter(b=>b.textContent.includes('more branches')).length===1")
    assert js("all('.wd-row').filter(r=>!r.querySelector('.wd-dirty') && /^Private tip[0-7]$/.test(r.querySelector('.wd-label').textContent)).length") == 8
    js("const before=all('.wd-row').length,hidden=parseInt(q('.wd-unassigned').textContent);q('.wd-unassigned').click()")
    assert js("hidden>16 && all('.wd-row').length===before+hidden && all('.wd-point.wd-dirty').length===24")
    js("q('.wd-unassigned').click()")
    assert js("all('.wd-row').length===before")


def test_demo_overflow_never_writes_search(phone):
    js, wait = setup_graph(phone, """
      for(let i=0;i<10;i++)graph.dag.push(point('child'+i,['base'],{refs:['PrivateBranch'+i]}));
    """)
    js("all('.wt-more').find(e=>e.innerText.includes('more branches')).click()")
    assert js("q('.wt-search').value")==''


def test_reachability_per_machine(phone):
    js, _ = setup_graph(phone, """
      graph.dag.push(point('side',['base','second']),point('second',[]),
                     point('open',['base','second'],{state:'OPEN',pr:51}));
      remote.repos=[{id:'other',repoKey:key,name:'Sample',machines:['other'],graphs:{other:id}}];
      peer={page:id,base:'main',root:'ahead',dag:[point('ahead',['base']),point('base',[])]};
    """)
    assert js("!row('Private side').innerText.includes('Off main')")
    assert js("row('Private open').innerText.includes('#51 open')")
    assert js("!row('Private ahead').innerText.includes('Off main')")
    js("row('Private ahead').click()")
    js("q('.wd-git summary').click()")
    assert js("q('.wd-card').innerText.includes('other') && q('.wd-card').innerText.includes('main')")


def test_gap_defers_off_label(phone):
    js, _ = setup_graph(phone, """
      graph.dag=[point('base',['missing']),point('old',['older'])];
    """)
    assert js("!row('Private old').innerText.includes('Incomplete')")
    js("row('Private old').click()")
    assert js("q('.wd-card').innerText.includes('Incomplete')")


@pytest.mark.parametrize("stale", [False, True])
def test_graph_local_portrait_requires_fresh_roster(phone, stale):
    js, _ = setup_graph(phone, """
      graph.dag[0].actors=[{name:'SampleAgent',id:'sample',kind:'reserved',observed:now}];
    """ + ("OrreryMobileIdentity.roster=()=>null;" if stale else ""))
    assert js("!!row('Private base').querySelector('.wt-face.face')") is not stale


def test_uncertain_folded_tip_keeps_first_title_without_inheriting_people(phone):
    js, _ = setup_graph(phone, """
      graph.shallow=true;
      graph.dag.push(point('first',['base'],{actors:[
        {name:'SampleAgent',id:'sample',kind:'reserved',observed:now}]}),
        point('last',['first']));
    """)
    assert js("!row('Private last') && !!row('Private first').querySelector('.wd-unknown')")


def test_graph_job_titles_and_distinct_commits(phone):
    js, _ = setup_graph(phone, """
      graph.dag[0].checkouts=[
        {id:'a',branch:'exp/Sample',dirty:true,agents:[{name:'Sample',role:'Review'}]},
        {id:'b',branch:'exp/Old',dirty:true,agents:[]},
        {id:'c',branch:'exp/custom',dirty:true,agents:[{name:'Sample',role:'Review'}]},
        {id:'e',branch:'exp/Blank',dirty:true,agents:[{name:'Blank'}]}];
      graph.dag.push(point('11111111a',['base'],{title:'Shared'}),
        point('22222222b',['base'],{title:'Shared'}),
        point('middle',['base'],{checkouts:[{id:'d',branch:'topic',agents:[]}]}),
        point('tip',['middle']));
    """)
    assert js("!!row('Review') && !row('exp/custom') && !row('exp/Old')")
    js("q('.wd-unassigned').click()")
    assert js("all('.wd-row').some(r=>r.querySelector('.wd-label')?.textContent==='Private base' && !r.querySelector('.wd-who') && !r.innerText.includes('Now') && !r.querySelector('.wd-when'))")
    assert js("!!row('Untitled work')")
    assert js("!!row('Private tip') && !!row('Private middle')")
    assert js("all('.wd-sha').map(e=>e.textContent).sort().join()") == "11111111,22222222"


@pytest.mark.parametrize("phone", [(393,844),(820,1180),(1440,900),(280,844)], indirect=True)
def test_grouped_jobs_and_unassigned_branches(phone):
    js, wait = setup_graph(phone, """
      const job=(name,state,role,task)=>({id:name,dirty:true,branch:'exp/'+name,
        agents:state?[{name,state,role,task}]:[]});
      const jobs=[job('First','work','Build'),job('Second','wait','Check'),
        job('Third','ask','Initial','Review'),{...job('Fourth','work','Initial','Plan'),manual:true,title:'Chosen'}];
      graph.dag[0].title='Common subject';
      graph.dag[0].checkouts=jobs;
      graph.dag.push(point('own',['base'],{title:'Own subject',refs:['exp/Fifth'],
        checkouts:[job('Fifth','work','Fallback')]}));
      remote.repos=[{...repo,graphs:{other:id}}];
      peer={...graph,dag:[point('base',[],{checkouts:[job('Sixth','question','Reply'),
        ...Array.from({length:14},(_,i)=>job('Past'+i)),{...job('Custom'),branch:'study/preview'}]})]};
      repo.trees=[{...job('Seventh','work','Packaging'),title:'Common subject',source:'commit'}];
      if(innerWidth===280)document.documentElement.classList.add('wt-rail');
    """)
    if js("innerWidth===1440"):
        js("q('.wt-view').style.cssText='width:1000px!important;max-width:none!important'")
        wait("!q('.wt-view').classList.contains('wt-small')")
    assert js("all('.wd-group').map(e=>e.textContent)") == ['Needs you','Working','Idle']
    assert js("all('.wd-label').slice(0,6).map(e=>e.textContent).sort()") == [
        'Build','Check','Chosen','Own subject','Reply','Review']
    assert js("q('.wt-current .wt-pick').textContent") == 'Packaging'
    assert js("q('.wd-unassigned').textContent==='15 more branches' && !row('study/preview')")
    assert js("!q('.wd-body').innerText.includes('exp/') && !q('.wd-body').innerText.includes('Uncommitted')")
    js("q('.wd-unassigned').click()")
    assert js("all('.wd-point.wd-dirty').length===21 && !!row('study/preview')")
    js("q('.wd-unassigned').click();row('Check').click()")
    assert js("q('.wd-drawer').innerText.includes('Uncommitted') && q('.wd-git').textContent.includes('exp/Second') && !all('.wd-drawer > .wd-meta').some(e=>e.textContent.includes('exp/'))")


def test_state_refresh_does_not_replace_pressed_row(phone):
    js, wait = setup_graph(phone, """
      let tick;
      const later=window.setTimeout;
      window.setTimeout=(fn,ms,...args)=>{
        if(ms===30000&&String(fn).includes('refresh(signal')){tick=fn;return 0;}
        return later(fn,ms,...args);
      };
      const agent={name:'Sample',role:'Review',state:'work'};
      graph.dag[0].checkouts=[{id,branch:'exp/Sample',agents:[agent],dirty:true}];
    """)
    wait("!!tick && !!row('Review')")
    js("""const held=row('Review');
      held.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,isPrimary:true}));
      agent.state='wait';local.revision='2';
      const run=tick;tick=null;void run()""")
    wait("!!tick")
    js("new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(()=>done(true))))")
    assert js("held.isConnected && q('.wd-group').textContent==='Working'")
    js("window.dispatchEvent(new PointerEvent('pointerup'));held.click()")
    wait("q('.wd-group')?.textContent==='Idle' && q('.wd-drawer')?.innerText.includes('Review')")


def test_checkout_titles_keep_their_owner(phone):
    js, wait = setup_graph(phone, """
      repo.trees=graph.dag[0].checkouts=['alpha','beta'].map((id,i)=>({
        id,branch:'branch-'+id,revision:'rev-'+id,agents:[],dirty:false,title:i?'Beta title':''}));
    """)
    js("row('Beta title').click()")
    assert js("all('.wd-card .wt-title').length")==2
    js("all('.wd-card .wt-title').find(e=>e.innerText.includes('Beta title')).click()")
    assert js("q('.wt-input').value")=='Beta title'
    js("q('.wt-input').value='Revised';all('.wd-card button').find(e=>e.textContent==='Save').click()")
    wait("!!saved")
    assert js("saved.id==='beta' && saved.revision==='rev-beta'")


def test_activity_search_and_day_fold(phone):
    js, wait = setup_graph(phone, """
      local.unassigned=[{name:'WorkingOne',state:'work',role:'Unplaced work'}];
      remote.repos=[{id:'legacy',name:'Older',machines:['old']}];
      remote.activities=[{repo:'legacy',machine:'old',title:'Older task',agents:[{name:'WorkingTwo',state:'work'}]}];
    """)
    wait("['WorkingOne','WorkingTwo'].every(n=>q('.wt-history').innerText.includes(n))")
    js("q('.wd-date button').click()")
    assert js("!q('.wd-row')")
    js("q('.wd-date button').click()")
    assert js("!!q('.wd-row')")
    js("q('.wt-search-toggle').click();q('.wt-search').value='Unloaded';q('.wt-search').dispatchEvent(new Event('input'))")
    wait("q('.wt-history').innerText.includes('Unloaded branch')")
    assert js("calls.some(u=>u.endsWith('/inventory'))")


def test_shared_inventory_follows_refs_and_scope(repos, monkeypatch):
    root, main, feature = repos
    import time
    real = wt.work._git_reader
    calls = []

    def count(place, deadline):
        git_read = real(place, deadline)
        def read(*args):
            if args[:2] == ("worktree", "list"):
                calls.append(place)
            return git_read(*args)
        return read

    monkeypatch.setattr(wt.work, "_git_reader", count)
    scope = wt._scope([root], None)
    place, common = wt._locate(main, scope[0])
    src = dag.Source(scope, False, common, place, {}, None, {})
    def read(source):
        end = time.monotonic()+5
        return dag.inventory(source, source.scope[0], end, wt._git_stamp(common, place, end))

    wt._inventory(place, common, time.monotonic()+5, scope)
    refs, checkouts = read(src)
    refs.clear()
    checkouts.clear()
    assert read(src)[1] and len(calls) == 1
    read(dag.replace(src, export=True))
    assert len(calls) == 2
    assert all(t.folder != feature for t, _, _ in read(dag.replace(src, scope=((main,), None)))[1])
    assert len(calls) == 3
    git(main, "branch", "nested/test")
    assert "refs/heads/nested/test" in read(src)[0]
    git(main, "pack-refs", "--all")
    git(main, "branch", "-D", "nested/test")
    assert "refs/heads/nested/test" not in read(src)[0]
    commit(feature, "next")
    sha = git(feature, "rev-parse", "HEAD").decode().strip()
    assert read(src)[0]["refs/heads/feat/test"][0] == sha
    git(feature, "checkout", "--detach")
    assert any(t.folder == feature and branch is None for t, branch, _ in read(src)[1])


def test_small_first_page_reaches_all_parents(repos, request_card, monkeypatch):
    _, main, feature = repos
    monkeypatch.setattr(dag, "FIRST_POINTS", 2)
    for index in range(4):
        commit(main, f"advance-{index}")
    r = next(r for r in catalog(request_card)["repos"] if r["name"] == "launch")
    url = "/history?repo="+r["id"]+"&page="
    first = catalog(request_card, url+r["dag"])
    assert len(first["dag"]) == 2 and first["older"]
    found = {n["oid"] for n in first["dag"]}
    todo = [first["older"]]
    seen = set()
    while todo:
        token = todo.pop()
        assert token not in seen and len(seen) < 20
        seen.add(token)
        page = catalog(request_card, url+token)
        found.update(n["oid"] for n in page["dag"])
        todo.extend(page[k] for k in ("older","more") if page[k])
    assert set(git(main, "rev-list", "HEAD").decode().splitlines()) <= found


@pytest.mark.parametrize("phone", [(390,844),(820,1180),(1440,872),(280,680)], indirect=True)
def test_history_scroll_across_refresh(phone):
    js, wait = setup_graph(phone, """
      const commits=start=>Array.from({length:75},(_,i)=>{
        const k=start+i;
        return point('c'+k,['c'+(k+1)],{at:now-k});
      });
      Object.assign(graph,{root:'c0',dag:commits(0),older:'p1'});
    """)
    js("""q('.wt-switch button:first-child').click();
      const ok=window.fetch,later=window.setTimeout;
      let tick,release,headReady,requestCount=0;
      window.setTimeout=(fn,ms,...args)=>{
        if(ms===30000&&String(fn).includes('refresh(signal')){tick=fn;return 0;}
        return later(fn,ms,...args);
      };
      window.fetch=async (url,opts)=>{
        const u=url.replace('/api/worktrees','/view/worktrees');
        if(u.includes('history?')){
          requestCount++;
          if(u.endsWith('page=new'))await new Promise(done=>{headReady=done});
          if(u.endsWith('page=p1'))return Response.json({...graph,page:'p1',dag:commits(75),older:'p2'});
          if(u.endsWith('page=p2'))return Response.json({...graph,page:'p2',dag:commits(150),older:null});
        }
        if(u.includes('peers?'))return new Promise(done=>{
          release=()=>done(Response.json({page:'peer',root:'extra',base:'main',
            dag:[point('extra',['c0'],{at:now+2})]}));
        });
        return ok(u,opts);
      };
      const host=document.body.appendChild(document.createElement('div'));
      const view=OrreryWorktrees.mount({host,toolbar:host.appendChild(document.createElement('nav')),
          phone:[390,820].includes(innerWidth),rail:innerWidth===280,change:()=>{}});
      const pane=host.querySelector('.wt-view');
      pane.style.cssText='position:fixed;inset:0;height:100vh;overflow:auto;z-index:9999';
      const more=label=>[...pane.querySelectorAll('.wt-more')].find(b=>b.textContent===label);
      const count=()=>pane.querySelectorAll('.wd-row').length;
      view.switchTo(true)""")
    wait("count()===75 && !!tick")
    js("more('Load earlier').click()")
    wait("count()===100")
    js("more('Show more').click();more('Load earlier').click()")
    wait("count()===200")
    js("""const rowY=()=>row('Private c160')?.getBoundingClientRect().top;
      pane.scrollTop+=rowY()-pane.clientHeight/2;
      const y=rowY(),before=count();
      local.revision='2';repo.dag=graph.page='new';
      graph.root='new';graph.dag=[point('new',['c0'],{at:now+1}),...commits(0).slice(0,74)];
      remote.revision='2';remote.repos=[{...repo,id:'peer',graphs:{Other:'peer'},machines:['Other']}];
      const run=tick;tick=null;void run()
    """)
    wait("!!headReady && !!release && q('.wh-header').textContent.includes('Syncing')")
    snapshot = "[count(),rowY()??null]"
    loading = js(snapshot)
    js("headReady()")
    wait("!!row('Private new')")
    middle = js(snapshot)
    js("release()")
    wait("!!tick && !!row('Private extra')")
    after = js(snapshot)
    before, y = js("[before,y]")
    for size, pos in (loading, middle, after):
        assert size >= before and pos is not None and abs(pos-y) <= 2, (before, y, loading, middle, after)
    assert js("requestCount") == 4


def test_graph_immediate_reopen_and_late_response(phone):
    js, wait = setup_graph(phone, "")
    js("""const closeTrees=()=>q('.wt-switch button:first-child').click();
      const openTrees=()=>q('.wt-switch button:last-child').click();
      const previousFetch=window.fetch, pending=[];
      window.fetch=(url,opts)=>url.includes('worktrees/history?')
        ?new Promise(resolve=>pending.push({resolve,signal:opts.signal})):previousFetch(url,opts);
      closeTrees();openTrees();window.instant=!!q('.wd-row')""")
    assert js("instant")
    wait("pending.length===1")
    js("closeTrees();openTrees()")
    wait("pending.length===2")
    assert js("pending[0].signal.aborted")
    js("""const finish=(i,title)=>pending[i].resolve(Response.json({...graph,
        dag:[point('base',[],{title})]}));finish(1,'Fresh')""")
    wait("q('.wd-body').textContent.includes('Fresh')")
    js("finish(0,'Late');new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))")
    assert js("q('.wd-body').textContent.includes('Fresh')&&!q('.wd-body').textContent.includes('Late')")


@pytest.mark.parametrize("errors", [[503], [503, 503], [403]])
def test_list_keeps_rows_and_retries_on_transient_errors(phone, errors):
    js, wait = setup_graph(phone, """
      const later=window.setTimeout;
      let poll, pollMs=0, resume, attempts=0;
      window.setTimeout=(fn,ms,...args)=>{
        if(String(fn).includes('refresh(signal')){poll=fn;pollMs=ms;return 0;}
        if(ms===2000&&attempts){resume=fn;return 0;}
        return later(fn,ms,...args);
      };
    """)
    js(f"const errors={errors}")
    js("""const ok=window.fetch;
      window.fetch=async (url,opts)=>{
        if(['/view/worktrees','/view/worktrees/revision'].includes(url)){
          const status=errors[attempts++];
          if(status)return new Response(null,{status});
        }
        return ok(url,opts);
      };
      row('Private base').click();const paper=q('.wd-drawer');
      if(errors.length===1)graph.dag[0].title='Recovered';
      const run=poll;poll=null;pollMs=0;void run()""")
    if errors[0] == 503:
        wait("!!resume")
        assert js("attempts===1 && paper.isConnected && !!row('Private base')")
        js("resume()")
    wait("!!poll")
    if errors == [503]:
        wait("!!row('Recovered')")
        assert js("paper.isConnected && attempts===2 && pollMs===30000 && !q('.wh-actions small').innerText.includes('unavailable')")
    elif errors == [503, 503]:
        wait("paper.isConnected && !!row('Private base') && q('.wh-actions small').innerText.includes('unavailable')")
        assert js("attempts===2 && pollMs>0 && pollMs<30000")
        js("graph.dag[0].title='Recovered';const next=poll;poll=null;pollMs=0;void next()")
        wait("!!row('Recovered') && !!poll")
        assert js("paper.isConnected && attempts===3 && pollMs===30000 && !q('.wh-actions small').innerText.includes('unavailable')")
    else:
        wait("!q('.wd-row') && q('.wt-view').innerText.includes('Worktrees unavailable')")
        assert js("attempts===1 && pollMs===30000")


@pytest.mark.parametrize("statuses", [
    ["unavailable", ""],
    ["unavailable", "unavailable"],
    ["offline"],
])
def test_peer_unavailable_keeps_and_retries_with_backoff(phone, statuses):
    _, js, wait, _ = phone
    js(f"const statuses={statuses}")
    js("""OrreryMobileTerminal.close();OrreryMobileGraph.show();
      const q=s=>document.querySelector(s), all=s=>[...document.querySelectorAll(s)];
      const original=window.fetch, now=Math.floor(Date.now()/1000), id='a'.repeat(32), key='f'.repeat(64);
      const point=(k,parents,extra={})=>({oid:k,parents,title:'Private '+k,at:now,...extra});
      const graph={shallow:false,page:id,base:'main',root:'base',dag:[point('base',[])]};
      const local={v:2,can_edit:true,revision:'1',repos:[{id,repoKey:key,name:'Private repo',dag:id,trees:[]}]};
      const peerRepo={id:'b'.repeat(32),repoKey:'e'.repeat(64),name:'Peer repo',
        machines:['peer'],graphs:{peer:'b'.repeat(32)}};
      const peerGraph={shallow:false,page:'b'.repeat(32),base:'main',root:'pbase',
        dag:[point('pbase',[],{title:'Peer commit'})]};
      const row=title=>all('.wd-row').find(r=>r.querySelector('.wd-label').textContent===title);
      const later=window.setTimeout;
      let poll, pollMs=0, resume, attempts=0;
      window.setTimeout=(fn,ms,...args)=>{
        if(String(fn).includes('refresh(signal')){poll=fn;pollMs=ms;return 0;}
        if(ms===2000&&attempts){resume=fn;return 0;}
        return later(fn,ms,...args);
      };
      window.fetch=async (url,opts)=>{
        if(!url.startsWith('/view/worktrees'))return original(url,opts);
        if(url.includes('history?'))return Response.json(graph);
        if(url.startsWith('/view/worktrees/peers?'))return Response.json(peerGraph);
        if(url==='/view/worktrees/peers'){
          const state=statuses[attempts++];
          if(state)return Response.json({v:2,revision:'u'+attempts,repos:[],activities:[],
            status:{peer:state}});
          return Response.json({v:2,revision:'ok',repos:[peerRepo],activities:[],status:{}});
        }
        return Response.json(local);
      };
      q('.wt-switch button:last-child').click()""")
    wait("!!row('Private base')")
    if statuses[0] == "unavailable":
        wait("!!resume")
        assert js("attempts===1 && !poll && !q('.wh-actions small').innerText.includes('unavailable')")
        js("resume()")
    wait("!!poll")
    if statuses == ["unavailable", ""]:
        wait("!!row('Peer commit')")
        assert js("attempts===2 && pollMs===30000 && !q('.wh-actions small').innerText.includes('unavailable')")
    elif statuses == ["unavailable", "unavailable"]:
        wait("q('.wh-actions small').innerText.includes('peer unavailable')")
        assert js("attempts===2 && pollMs>0 && pollMs<30000")
        js("const next=poll;poll=null;pollMs=0;void next()")
        wait("!!row('Peer commit') && !!poll")
        assert js("attempts===3 && pollMs===30000 && !q('.wh-actions small').innerText.includes('unavailable')")
    else:
        wait("q('.wh-actions small').innerText.includes('peer offline')")
        assert js("attempts===1 && pollMs===30000")


def test_peer_unavailable_on_refresh_keeps_previous_rows(phone):
    js, wait = setup_graph(phone, """
      const later=window.setTimeout;
      let poll, resume, attempts=0;
      window.setTimeout=(fn,ms,...args)=>{
        if(ms===30000&&String(fn).includes('refresh(signal')){poll=fn;return 0;}
        if(ms===2000&&attempts){resume=fn;return 0;}
        return later(fn,ms,...args);
      };
      const peerRepo={id:'b'.repeat(32),repoKey:'e'.repeat(64),name:'Peer repo',
        machines:['peer'],graphs:{peer:'b'.repeat(32)}};
      remote.repos=[peerRepo];
      peer={shallow:false,page:'b'.repeat(32),base:'main',root:'pbase',
        dag:[point('pbase',[],{title:'Peer commit'})]};
    """)
    wait("!!row('Peer commit')")
    js("""const ok=window.fetch;
      window.fetch=async (url,opts)=>{
        if(url==='/view/worktrees/peers/revision')
          return Response.json({v:2,revision:'changed',status:{peer:'unavailable'}});
        if(url==='/view/worktrees/peers'){
          attempts++;
          if(attempts===1)return Response.json({v:2,revision:'u1',repos:[],activities:[],
            status:{peer:'unavailable'}});
          return Response.json({v:2,revision:'ok',repos:remote.repos,activities:[],status:{}});
        }
        return ok(url,opts);
      };
      const run=poll;poll=null;void run()""")
    wait("!!resume")
    assert js("attempts===1 && !!row('Peer commit') && !q('.wh-actions small').innerText.includes('unavailable')")
    js("resume()")
    wait("!!poll")
    assert js("attempts===2 && !!row('Peer commit') && !q('.wh-actions small').innerText.includes('unavailable')")


def test_reopen_expires_without_a_background_timer(phone):
    js, wait = setup_graph(phone, "")
    js("""q('.wt-switch button:first-child').click();
      const realNow=Date.now;
      Date.now=()=>realNow()+301000;
      q('.wt-switch button:last-child').click();
      window.stale=!!q('.wd-row');Date.now=realNow""")
    assert not js("stale")
    wait("!!q('.wd-row')")


def test_graph_pool_bounds_and_aborts(phone):
    js, wait = setup_graph(phone, "")
    js("""q('.wt-switch button:first-child').click();
      const pending=[],previousFetch=window.fetch;
      local.repos=Array.from({length:6},(_,i)=>({...repo,id:String(i),repoKey:String(i)}));
      window.fetch=(url,opts)=>url.includes('worktrees/history?')
        ?new Promise(resolve=>pending.push({resolve,signal:opts.signal})):previousFetch(url,opts);
      q('.wt-switch button:last-child').click()""")
    wait("pending.length===3")
    js("pending[2].resolve(Response.json(graph))")
    wait("pending.length===4")
    js("""q('.wt-switch button:first-child').click();
      pending.forEach(p=>p.resolve(Response.json(graph)));new Promise(resolve=>setTimeout(resolve,50))""")
    assert js("pending.length===4&&pending.every(p=>p.signal.aborted)&&!q('.wd-row')")

def test_parent_detail_outside_page(repos, request_card, monkeypatch):
    repo, page = sample(repos, request_card)
    merge = next(n for n in page["dag"] if len(n["parents"]) == 2)
    rows = [dict(actor=name, agent=name, kind=kind, program="codex", model="", provider="",
                 locality="", branch="", first_ts=1, last_ts=merge["at"], head_sha=merge["parents"][1])
            for name, kind in (("One", "reserved"), ("Two", "reserved"), ("Three", "visited"))]
    monkeypatch.setattr(dag.history, "_observations", lambda *_: (None, None, rows))
    url = "/history?repo="+repo["id"]+"&page="+merge["inspect"]
    detail = catalog(request_card, url)["dag"][0]
    assert [p["kind"] for p in detail["actors"]] == ["reserved", "reserved", "visited"]
    assert detail["parents"] == merge["parents"]
    monkeypatch.setattr(dag.history, "_git", lambda *_: "true")
    shallow = catalog(request_card, url)["dag"][0]
    assert shallow["limitation"] == "shallow" and not shallow["actors"]


@pytest.mark.parametrize("born,linked", [(40, True), (60, False)])
def test_checkout_visit_binding_without_reader(born, linked):
    oid = 'b'*40
    actor = "private-actor"
    launch = ('SampleAgent', 'launch', actor, born)
    src = dag.Source((), False, None, None, {}, None, {}, launches=(launch,))
    agent = dict(name='SampleAgent', revision='launch', state='work')
    boxes = {oid: [dict(id='a'*32, dirty=False, agents=[agent])]}
    rows = [dict(actor=actor, agent=agent['name'], kind='visited', program='codex',
                 provider='', model='', locality='', first_ts=50, last_ts=70, head_sha=oid)]
    node = dict(oid=oid, parents=[], at=50, title='Sample', checkouts=boxes[oid])
    dag._actors([node], rows, src, {}, boxes)
    assert (agent.get('actorId') == node['actors'][0]['id']) is linked
    assert 'reader' not in agent


def test_unbound_checkout_matches_visit_without_grant(repos, request_card, monkeypatch):
    roster = json.loads(server._roster_response_body())
    roster['agents'][0].update(project_key=server._project_key(), mail_agent_id=71)
    monkeypatch.setattr(server, '_roster_response_body', lambda *a: json.dumps(roster).encode())
    oid = git(repos[2], 'rev-parse', 'HEAD').decode().strip()
    actor = server._actor_module()._digest(server._project_key(), 71)
    visit = dict(actor=actor, agent='One', kind='visited', program='codex', model='', provider='',
                 locality='', branch='feat/test', first_ts=7, last_ts=8, head_sha=oid)
    monkeypatch.setattr(dag.history, '_observations', lambda *_: (None, None, [visit]))
    repo = next(r for r in catalog(request_card)['repos'] if r['name'] == 'launch')
    page = catalog(request_card, '/history?repo='+repo['id']+'&page='+repo['dag'])
    point = next(n for n in page['dag'] if n['oid'] == oid)
    agent = next(a for t in point['checkouts'] for a in t['agents'] if a['name'] == 'One')
    assert agent['actorId'] == point['actors'][0]['id']
    assert 'reader' not in agent and actor not in json.dumps(page)


@pytest.mark.parametrize("phone", [(393,844),(820,1180),(1440,900)], indirect=True)
def test_checkout_visit_has_one_card_per_launch_and_machine(phone):
    js, wait = setup_graph(phone, """
      const agent={name:'SampleAgent',revision:'live',state:'work',actorId:'same',role:'Writing'};
      const visit={id:'same',name:agent.name,kind:'visited',observed:now};
      graph.dag[0].checkouts=[{id,agents:[agent]}];
      graph.dag[0].actors=[visit,{...visit,id:'prior'}];
      remote.repos=[{...repo,graphs:{other:id}}];
      peer={...graph,dag:[point('base',[],{actors:[visit]})]};
    """)
    if js("innerWidth===1440"):
        js("""q('.wt-switch button:first-child').click();
          const mobileFetch=window.fetch,host=document.body.appendChild(document.createElement('div'));
          window.fetch=(u,o)=>mobileFetch(u.replace('/api/worktrees','/view/worktrees'),o);
          const view=OrreryWorktrees.mount({host,toolbar:host.appendChild(document.createElement('nav')),
            rail:true,change:()=>{},jump:()=>{}});
          view.roster([agent],1);view.switchTo(true)""")
        wait("!!q('.wd-row') && !q('.wh-header').innerText.includes('Syncing')")
    js("q('.wd-select').click()")
    assert js("all('.wd-record').length") == 1
    assert js("all('.wd-record .wd-talk,.wd-record button.wd-person').length") == 1
    assert js("q('.wd-records').textContent.includes('Writing') && !q('.wd-records').textContent.includes('other')")
    assert js("q('.wd-drawer').textContent.includes('Present in checkout')")
    assert js("!q('.wd-record').textContent.includes('Visited only')")


def test_reader_rechecks_same_name(monkeypatch):
    owner = ("digest", "Example", 55, "session", 12, "revision", "local")
    monkeypatch.setattr(server, "_worktree_agents", lambda: [dict(name="Example")])
    monkeypatch.setattr(server, "_worktree_owner", lambda _: owner)
    bound = dict(mail_agent_id=12, history_binding="bound", history_session_id="session",
                 transcript_path="test.jsonl", program="codex")
    monkeypatch.setattr(server, "history_binding_row", lambda _: bound)
    monkeypatch.setattr(server, "_tail_events", lambda *_: ([dict(role="user", kind="text", text="ok")], False))
    assert server._worktree_reader(owner)[0] == 200
    for field in ("mail_agent_id", "history_session_id"):
        monkeypatch.setattr(server, "history_binding_row", lambda _: dict(bound, **{field: "other"}))
        assert server._worktree_reader(owner) == (409, {})


@pytest.mark.parametrize("phone", [(390,844),(820,1180),(1440,872)], indirect=True)
def test_open_drawer_survives_refresh(phone):
    js, wait = setup_graph(phone, """
      repo.trees=graph.dag[0].checkouts=[{id,branch:'topic',revision:'rev',agents:[],dirty:false,title:'Sample'}];
      graph.dag[0].actors=Array.from({length:12},(_,i)=>({name:'Sample'+i,id:String(i),kind:'reserved'}));
      graph.dag.push(point('other',[]));
    """)
    js("""q('.wt-switch button:first-child').click();
      const host=document.body.appendChild(document.createElement('div'));
      const view=OrreryWorktrees.mount({host,toolbar:host.appendChild(document.createElement('nav')),
        phone:true,change:()=>{}});
      host.querySelector('.wt-view').style.cssText='position:fixed;inset:0;z-index:9999';
      view.switchTo(true)""")
    wait("!!row('Sample') && !q('.wh-header').innerText.includes('Syncing')")
    js("""row('Sample').click();
      const paper=q('.wd-drawer'), git=q('.wd-git'), summary=git.querySelector('summary');
      git.open=true;summary.focus();paper.scrollTop=50;
      const offset=paper.scrollTop, person=q('.wd-record')""")
    wait("paper.getAnimations().length===0")
    assert js("""(()=>{
      for(let i=0;i<6;i++)view.roster([],i);
      const first=q('.wd-row');
      view.roster([],5);
      if(q('.wd-row')!==first)return false;
      view.render();
      return offset>0 && paper===q('.wd-drawer') && paper.scrollTop===offset &&
        git.open && summary===document.activeElement && person===q('.wd-record') &&
        !paper.getAnimations().length;
    })()""")
    js("""q('.wd-drawer .wt-title').click();
      const input=q('.wt-input');input.value='Keep this draft';view.roster([],7);view.render()""")
    assert js("input===document.activeElement && input.value==='Keep this draft'")
    js("view.cancelEdit();q('.wd-close').click();row('Sample').click()")
    assert js("!paper.isConnected && !q('.wd-drawer').classList.contains('wd-out')")
    js("row('Private other').click()")
    assert js("!paper.isConnected && q('.wd-drawer').textContent.includes('Private other')")


@pytest.mark.parametrize("phone", [(393, 844), (820, 1180), (1440, 900)], indirect=True)
def test_visited_only_hidden_in_list_and_detail(phone):
    js, wait = setup_graph(phone, """
      const live={name:'CheckedOut',revision:'live',state:'work',actorId:'live-visit',role:'Editing'};
      graph.dag[0].actors=[
        {id:'author',name:'Author',kind:'reserved',observed:now},
        {id:'ghost',name:'GhostVisitor',kind:'visited',observed:now},
      ];
      graph.dag.push(
        point('visit-only',[],{title:'Only visited',actors:[
          {id:'ghost2',name:'GhostOnly',kind:'visited',observed:now}
        ]}),
        point('mixed-live',[],{title:'Live checkout visit',
          checkouts:[{id:'tree-live',agents:[live]}],
          actors:[{id:'live-visit',name:'CheckedOut',kind:'visited',observed:now}]
        })
      );
    """)
    # List row with only visited-only actor shows empty circle, no face, no "Visited only".
    assert js("""(()=>{
      const r=row('Only visited');
      return !!r && !!r.querySelector('.wd-unknown') && !r.querySelector('.wt-face,.wd-who') &&
        !r.innerText.includes('Visited only') && !r.innerText.includes('GhostOnly') && !r.title;
    })()""")
    # Detail drawer for visited-only row shows existing "No agent record".
    js("row('Only visited').click()")
    assert js("q('.wd-records').textContent==='No agent record'")
    # Detail drawer with author + visited-only hides the visited-only person.
    js("q('.wd-close').click();row('Private base').click()")
    assert js("all('.wd-record strong').map(e=>e.textContent).join()==='Author'")
    assert js("!q('.wd-drawer').innerText.includes('Visited only') && !q('.wd-drawer').innerText.includes('GhostVisitor')")
    # Agent present in checkout with only a visited observation stays visible in both list and detail.
    js("q('.wd-close').click();row('Live checkout visit').click()")
    assert js("all('.wd-record strong').map(e=>e.textContent).join()==='CheckedOut' && q('.wd-drawer').innerText.includes('Present in checkout')")
    assert js("!!row('Live checkout visit').querySelector('.wt-face') && !row('Live checkout visit').querySelector('.wd-unknown')")
    # Search must not match visited-only people.
    js("q('.wd-close').click();q('.wt-search-toggle').click();q('.wt-search').value='GhostOnly';q('.wt-search').dispatchEvent(new Event('input'))")
    assert js("!row('Only visited')")


def test_contributor_drawer(phone):
    js, wait = setup_graph(phone, """
      graph.dag[0].actors=["One","Two","Three"].map((name,i)=>({id:name,name,
        role:"Private role",kind:i===2?"visited":"reserved"}));
      graph.older="older";graph.more="more";
      graph.dag.push(point("visit",[],{actors:[graph.dag[0].actors[2]]}),point("none",[]));
    """)
    assert js("row('Private base').title") == "One · Local, Two · Local"
    assert js("(()=>{const r=row('Private visit');return !!r.querySelector('.wd-unknown')&&!r.querySelector('.wt-face,.wd-who')&&!r.innerText.includes('Visited only')})()")
    assert js("""(()=>{
      const empty=row('Private none'), mark=empty.querySelector('.wd-unknown');
      const box=e=>e.getBoundingClientRect(), rect=box(mark), slot=box(empty.querySelector('.wd-faces'));
      return !mark.textContent && !empty.querySelector('.wd-who,.wt-reader') &&
        !empty.innerText.includes('No record') && empty.querySelector('.wd-when') &&
        rect.width===10 && Math.abs(rect.x+rect.width/2-slot.x-slot.width/2)<1 &&
        Math.abs(rect.y+rect.height/2-box(empty).y-box(empty).height/2)<1;
    })()""")
    js("row('Private none').click()")
    assert js("q('.wd-records').textContent==='No agent record'")
    js("q('.wd-close').click()")
    assert js("all('.wt-more').filter(b=>b.textContent==='Load earlier').length===1")
    assert js("!q('.wd-row .wt-reader')")
    js("row('Private base').click()")
    assert js("all('.wd-record').length===2 && !q('.wd-git').open")
    assert js("!q('.wd-talk')")


def click_face(client, js, selector):
    x, y = js("""(() => {
      const b=q('%s'),r=b.getBoundingClientRect(),x=r.left+r.width/2,y=r.top+r.height/2;
      if(!b.contains(document.elementFromPoint(x,y)))throw Error('face obscured');
      return [x,y];
    })()""" % selector)
    for action in ("mousePressed", "mouseReleased"):
        client.call("Input.dispatchMouseEvent", type=action, x=x, y=y, button="left", clickCount=1)


@pytest.mark.parametrize("phone", [(393,844),(820,1180)], indirect=True)
@pytest.mark.parametrize("restarted", [False, True])
@pytest.mark.parametrize("history", [False, True])
def test_reader_while_writing_uses_launch_not_git_detail(phone, restarted, history):
    js, wait = setup_graph(phone, """
      const agent={name:'SampleAgent',revision:'a'.repeat(64),state:'work',role:'Writing'};
      const live=OrreryMobileIdentity.roster().find(a=>a.name===agent.name);
      live.launch_revision=agent.revision;
      const tree={id,branch:'exp/SampleAgent',dirty:true,agents:[agent]};
      repo.trees=[tree];
    """ + ("""
      graph.dag[0].actors=[{name:agent.name,id:'past',kind:'reserved',observed:now}];
    """ if history else "graph.dag[0].checkouts=[tree];"))
    js("""q('.wd-select').click();
      let details=0;
      const read=window.fetch;
      window.fetch=async (u,o)=>{if(u.includes('/detail?')){details++;return new Response(null,{status:503})}
        return read(u,o)};""")
    wait("!!q('.wd-record .wt-reader')")
    js("local.revision='changed';" + ("live.launch_revision='b'.repeat(64);" if restarted else "") +
       "q('.wd-record .wt-reader').click()")
    if restarted:
        wait("q('.wd-record').innerText.includes('Agent unavailable')")
        assert js("!q('#terminal-sheet').open")
    else:
        wait("q('#terminal-sheet').open")
    assert js("details===0")


@pytest.mark.parametrize("phone", [(393,844),(820,1180)], indirect=True)
@pytest.mark.parametrize("back", ["button", "history", "cancel"])
def test_reader_returns_to_selected_checkout(phone, back):
    js, wait = setup_graph(phone, """
      const person={name:'SampleAgent',state:'work',revision:'a'.repeat(64),role:'Writing'};
      OrreryMobileIdentity.roster()[0].launch_revision=person.revision;
      graph.root='c0';
      graph.dag=Array.from({length:85},(_,i)=>point('c'+i,['c'+(i+1)],{at:now-i,
        checkouts:i===39?[{id,branch:'topic',dirty:false,agents:[person]}]:[]}));
      const pane=q('.wt-view'),target=()=>row('Private c39');
    """)
    js("target().scrollIntoView({block:'center'});target().click()")
    wait("!!q('.wd-talk') && !q('.wd-drawer').getAnimations().length")
    js("""const pos=()=>target().getBoundingClientRect().top,y=pos(),topBefore=pane.scrollTop;
      const previous=window.fetch;let release;
      window.fetch=async(u,o)=>{
        if(u.includes('history?'))await new Promise(r=>{release=r});
        return previous(u,o);
      };
      q('.wd-talk').click()""")
    wait("q('#terminal-sheet').open && !!q('#terminal-sheet [data-id=question]')")
    js("""local.revision='next';repo.dag=graph.page='next';
      graph.root='added';graph.dag.unshift(point('added',['c0'],{at:now+1}))""")
    js({"button":"q('#terminal-sheet .terminal-close').click()", "history":"history.back()",
        "cancel":"q('#terminal-sheet').requestClose()"}[back])
    wait("!q('#terminal-sheet').open && !!release")
    assert js("topBefore>0 && Math.abs(pos()-y)<=1 && !!q('.wd-drawer')")
    js("release()")
    wait("!!row('Private added') && !q('.wh-header').innerText.includes('Syncing')")
    assert js("Math.abs(pos()-y)<=1 && target().querySelector('.wd-select').ariaExpanded==='true' && !!q('.wd-talk')")


@pytest.mark.parametrize("phone", [(390,844),(1440,900)], indirect=True)
def test_live_reader_face(phone):
    client = phone[0]
    js, wait = setup_graph(phone, """
      const agent={name:'SampleAgent',revision:'first',state:'work',program:'codex',role:'Review'};
      const tree={id,title:'Review changes',branch:'main',agents:[agent]};
      graph.dag[0].checkouts=[tree];
      repo.trees=[{...tree,id:'other',agents:[{...agent,name:'Second'}]}];
    """)
    js("""const readTrees=window.fetch;
      let detail=[agent];
      window.fetch=(url,opts)=>url.includes('/detail?')?Promise.resolve(Response.json({agents:detail})):readTrees(url,opts);
    """)
    click_face(client, js, ".wd-row .wt-reader")
    wait("q('#terminal-sheet').open")
    assert js("!q('.wd-drawer')")
    js("OrreryMobileTerminal.close()")
    wait("!!q('.wd-select')")
    js("q('.wd-select').click()")
    wait("!!q('.wd-drawer .wt-reader')")
    wait("q('.wd-drawer')?.getAnimations().length===0 && !q('.wh-header').innerText.includes('Syncing')")
    js("detail=[{...agent,revision:'second'}]")
    click_face(client, js, ".wd-drawer .wt-reader")
    wait("q('.wd-record').innerText.includes('Agent unavailable')")
    assert js("!q('#terminal-sheet').open")
    js("detail=[agent]")
    click_face(client, js, ".wd-drawer .wt-reader")
    wait("q('#terminal-sheet').open")


@pytest.mark.parametrize("phone", [(390,844),(1440,900)], indirect=True)
def test_embedded_reader_generation_and_peer(phone):
    client = phone[0]
    js, wait = setup_graph(phone, """
      const person={name:'SampleAgent',state:'wait',program:'codex',role:'Review',reservation:1};
      const second={...person,name:'Second',state:'work'};
      remote.activities=[{id,repo:id,title:'Review changes',machine:'peer',agents:[person,second]}];
      remote.repos=[{...repo,graphs:{peer:id}}];
      peer={...graph,dag:[point('peer',[],{checkouts:[{id,agents:[person]}]})]};
      peer.dag[0].actors=[{name:person.name,id:'history',kind:'reserved',observed:now}];
    """)
    js("""q('.wt-switch button').click();
      const host=document.createElement('div'),toolbar=document.createElement('div'),out=[];
      host.style='position:fixed;inset:0;z-index:9999;background:var(--bg)';
      document.body.prepend(host);host.append(toolbar);
      const view=OrreryWorktrees.mount({host,toolbar,phone:true,change:()=>{},
        jump:(name,_,machine,version)=>out.push([name,machine,version])});
      view.roster([person,second].map(a=>({...a,machine:'peer'})),42);view.switchTo(true)""")
    wait("!!q('.wd-row .wt-reader') && !q('.wh-header').innerText.includes('Syncing')")
    click_face(client, js, ".wt-current .wt-reader")
    wait("out.length===1")
    js("row('Private peer').click()")
    wait("!!q('.wd-drawer .wt-reader')")
    assert js("all('.wd-record').length===1 && q('.wd-record').innerText.includes('Reserved now') && !q('.wd-record').innerText.includes('Reservation recorded') && q('.wd-git').textContent.includes('Reservation recorded')")
    wait("q('.wd-drawer')?.getAnimations().length===0 && !q('.wh-header').innerText.includes('Syncing')")
    click_face(client, js, ".wd-drawer .wt-reader")
    wait("out.length===2")
    assert js("out") == [["Second","peer",42],["SampleAgent","peer",42]]
    js("q('.wd-talk').click()")
    wait("out.length===3")
    assert js("out[2]") == ["SampleAgent", "peer", 42]
    js("remote.revision='2';q('.wd-talk').click()")
    wait("out.length===4")
    js("view.roster([{...person,machine:'peer'}],43);q('.wd-talk').click()")
    # The notice must survive the resize caused by the shorter roster.
    js("new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(()=>requestAnimationFrame(()=>done(true)))))")
    wait("q('.wd-record').innerText.includes('Agent unavailable')")
    js("remote.revision='1';remote.activities=[];q('.wd-record .wt-reader').click()")
    wait("!q('.wd-record .wt-reader').disabled")
    assert js("out.length===4")
    js("view.dispose()")


@pytest.mark.parametrize("phone", [(390,844),(1440,900)], indirect=True)
def test_drawer_close_without_reduced_motion(phone):
    client = phone[0]
    client.call('Emulation.setEmulatedMedia', features=[dict(name='prefers-reduced-motion', value='no-preference')])
    js, wait = setup_graph(phone, "")
    if js("innerWidth>1000"):
        js("q('.wt-view').style.cssText='position:fixed!important;inset:0!important;width:1000px!important;max-width:none!important'")
        wait("!q('.wt-view').classList.contains('wt-small')")
    assert js("matchMedia('(prefers-reduced-motion:no-preference)').matches")
    for suppress in (False, True):
        js("row('Private base').click()")
        wait("q('.wd-drawer')?.getAnimations().length===0")
        if js("innerWidth===390"):
            assert js("q('#home-tabs').offsetHeight>0 && "
                      "q('.wd-drawer').getBoundingClientRect().bottom<=q('#home-tabs').getBoundingClientRect().top")
        if suppress:
            js("q('.wd-drawer').addEventListener('animationend',e=>e.stopImmediatePropagation(),true)")
        click_face(client, js, ".wd-close")
        wait("!q('.wd-drawer')")
        assert js("new Promise(resolve=>setTimeout(()=>resolve(!q('.wd-hover')),400))")


@pytest.mark.parametrize("phone", [(393,844),(820,1180)], indirect=True)
@pytest.mark.parametrize("remote", [False, True])
@pytest.mark.parametrize("kind", ["now", "commit", "merge"])
@pytest.mark.parametrize("running", [True, False])
def test_mobile_row_conversation(phone, remote, kind, running):
    from test_mobile_graph_no_redraw import peer_snapshot
    client, js, wait, state = phone
    name = 'SampleAgent' if running else 'PastAgent'
    if remote and running:
        snap = peer_snapshot()
        agent = snap['agents'][0]
        agent.update(peer_id='peer', presence_observed=True, created=123, agent_id='7')
        snap['machines'][1].update(connection=dict(state='connected'))
        state.update(peer_snapshot=snap, reader_peer='node-b')
        name = agent['name']
        js("location.reload()")
        wait("window.OrreryMobileGraph?.agents().some(a=>a.isRemote)")
    setup_graph(phone, "const [name,isPeer,kind,running]=" + json.dumps([name,remote,kind,running]) + """;
      const person={name,state:'work',revision:'one',role:'Review'},
        actor={id:'past',name,kind:'reserved',observed:now,reader:isPeer?null:'archive'},
        tree={id,agents:running?[person]:[],branch:'exp/'+name,dirty:true};
      if(kind==='now')graph.dag[0].checkouts=[tree];
      else if(kind==='commit')graph.dag[0].actors=[actor];
      else graph.dag=[point('base',['main','side'],{pr:42}),point('main',[]),
        point('side',['main'],{actors:[actor]})];
      if(isPeer){
        local.repos=[];
        remote.repos=[{...repo,graphs:{PEER:id}}];
        remote.activities=running?[{...tree,repo:id,title:tree.branch,machine:'PEER'}]:[];
        peer=graph;
      }else if(running){
        if(kind==='now')repo.trees=[tree];
        else local.unassigned=[person];
      }
    """)
    js("""const workRequest=window.fetch;
      window.fetch=(u,o)=>u.includes('page=archive')?
        Promise.resolve(Response.json({messages:[{role:'user',text:'Stored message'}]})):
        u.includes('/worktrees/detail?')?Promise.resolve(Response.json(tree)):workRequest(u,o);
      if(kind==='now'&&!running)q('.wd-unassigned').click();
      const target=q('.wd-row');""")
    if not running:
        assert js("!target.querySelector('.wt-reader')")
        js("target.click()")
        if remote or kind=='now':
            assert js("!q('.wd-talk')")
        else:
            js("q('.wd-talk').click()")
            wait("q('.wd-log')?.innerText.includes('Stored message')")
        return
    if kind == 'commit':
        # The row may still be visible after a same-name restart.
        if remote:
            state['peer_snapshot'] = {**snap, 'agents': [{**agent, 'created': 456}]}
        else:
            js("local.unassigned=[{...person,revision:'two'}]")
        js("target.querySelector('.wt-reader').click()")
        wait("!target.querySelector('.wt-reader').disabled")
        assert js("!q('#terminal-sheet').open")
        if remote:
            state['peer_snapshot'] = snap
        else:
            js("local.unassigned=[person]")
    if kind == 'merge':
        js("target.click()")
        wait("!!q('.wd-talk')")
        js("q('.wd-talk').click()")
    else:
        js("target.querySelector('.wt-reader').click()")
    wait("q('#terminal-sheet').open && !!q('#terminal-sheet [data-id=question]')")
    if remote:
        assert any('/peer-relay/node-b/view/conversation' in url for url in state['get_calls'])


def test_mobile_peer_reader_uses_qualified_target(phone):
    from test_mobile_graph_no_redraw import peer_snapshot
    client, js, wait, state = phone
    snap = peer_snapshot()
    agent = snap['agents'][0]
    agent.update(peer_id='peer', presence_observed=True, created=123, agent_id='7')
    snap['machines'][1].update(connection=dict(state='connected'))
    state['peer_snapshot'] = snap
    js("location.reload()")
    wait("window.OrreryMobileGraph?.agents().some(a=>a.isRemote)")
    setup_graph(phone, """
      const person={name:""" + json.dumps(agent['name']) + """,state:'wait',program:'codex'};
      remote.activities=[{id,repo:id,title:'Review',machine:'PEER',agents:[person]}];
      remote.repos=[{...repo,graphs:{PEER:id}}];
      peer={...graph,dag:[point('peer',[],{checkouts:[{id,agents:[person]}]})]};
    """)
    wait("!!q('.wd-row .wt-reader')")
    js("remote.revision='2'")
    for bad in [dict(agent_id='8'), dict(created=456), dict(stale=True), dict(running=False)]:
        state['peer_snapshot'] = {**snap, 'agents': [{**agent, **bad}]}
        js("q('.wd-row .wt-reader').click()")
        wait("!q('.wd-row .wt-reader').disabled")
        assert js("!q('#terminal-sheet').open")
    state['peer_snapshot'] = snap
    state['get_calls'].clear()
    click_face(client, js, ".wd-row .wt-reader")
    wait("q('#terminal-sheet').open")
    wait("performance.getEntriesByType('resource').some(e=>e.name.includes('/peer-relay/node-b/view/'))")
    assert any('/peer-relay/node-b/view/' in url for url in state['get_calls'])


@pytest.mark.parametrize("phone", [(393,844),(300,800),(820,1180)], indirect=True)
def test_branch_faces(phone):
    js, wait = setup_graph(phone, """
      const rail=innerWidth===300;
      if(rail)document.documentElement.classList.add('wt-rail');
      const later=window.setTimeout;
      let tick;
      window.setTimeout=(fn,ms,...args)=>{
        if(ms===30000&&String(fn).includes('refresh(signal')){tick=fn;return 0;}
        return later(fn,ms,...args);
      };
      const actors=['MintCurie','SkyEuler','RoseFermi','TinyBell','GrayBohr','GoldGauss']
        .map((name,i)=>({id:name,name,kind:'reserved',state:i===1?'work':i===3?'ask':'wait',harness_kind:'codex'}));
      graph.dag=[1,2,4,6].map(i=>point('p'+i,['base'],{refs:['topic'+i],actors:actors.slice(0,i)}))
        .concat(point('base',['a','b'],{pr:42,actors:[...actors,{...actors[0],id:'other'}]}),point('a',[]),point('b',[]));
    """)
    js("""const pane=q('.wt-view');
      pane.style.cssText='position:fixed;inset:0;width:100vw!important;max-width:none!important';
      const item=i=>row('Private p'+i), width=()=>item(1).querySelector('.wd-label').offsetWidth""")
    wait("item(6) && pane.classList.contains('wt-small')===(innerWidth<730)")
    assert js("""[2,4,6].every(i=>{
      const r=item(i),who=r.querySelector('.wd-who'),count=Math.min(i,rail?3:innerWidth===393?5:4);
      return r.offsetHeight===(rail?40:44)&&r.querySelector('.wd-label').offsetWidth===width()&&
        r.querySelectorAll('.wt-face').length===count&&!who.querySelector('button')&&
        who.getAttribute('aria-label')===r.title&&r.title.split(', ').length===i&&
        r.title.startsWith(i===2?'SkyEuler':'TinyBell · Local, SkyEuler')&&
        who.textContent===(i>count?'+'+(i-count):innerWidth===820&&i===2?'SkyEuler':'');
    })""")
    assert js("""row('Private base').title.split(', ').length===6 &&
      row('Private base').querySelector('.wd-status').textContent.includes('#42')""")
    js("const pics=item(6).querySelector('.wd-others'),run=tick;tick=null;local.revision='2';void run()")
    wait("!!tick")
    js("new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(()=>done(true))))")
    assert js("item(6).querySelector('.wd-others')===pics")
    js("pics.click()")
    wait("!!q('.wd-drawer')")


MERGED_BRANCH = """
  const actor=(name,kind='reserved',observed=now)=>({name,id:name,kind,observed,program:'codex'});
  graph.dag=[
    point('base',['trunk','tip','extra'],{actors:[],pr:42,title:'Improve navigation'}),
    point('trunk',['root','shared'],{actors:[actor('Trunk')],pr:41,title:'Previous change'}),
    point('shared',['root'],{actors:[actor('AlreadyMerged')]}),
    point('root',[]),
    point('tip',['middle'],{actors:[actor('BlueNewton'),actor('Late','reserved',now+1)]}),
    point('extra',['middle'],{actors:[actor('Visitor','visited')]}),
    point('topic',['hidden'],{refs:['topic'],title:'Update examples'}),
    point('hidden',['root'],{actors:[actor('Writer')]})
  ];
  remote.repos=[{id:'other',repoKey:key,name:'Sample',machines:['other'],graphs:{other:id}}];
  peer={page:id,base:'main',root:'trunk',dag:[
    point('middle',['shared'],{actors:[actor('GreenEuler')]}),
    point('trunk',['root','shared'])
  ]};
  const mergeRow=()=>row('Improve navigation');
"""


@pytest.mark.parametrize("phone", [(390,844),(1440,900)], indirect=True)
def test_merge_list_actors_across_machines(phone):
    js, wait = setup_graph(phone, MERGED_BRANCH)
    wait("mergeRow()?.title.includes('GreenEuler')")
    assert js("!mergeRow().querySelector('.wd-unknown') && !q('.wd-drawer')")
    wide = js("innerWidth>1000")
    if wide:
        # The tablet rail stays narrow even on a large viewport. Exercise
        # the shared desktop presentation at its actual list breakpoint.
        js("q('.wt-view').style.cssText='width:1000px!important;max-width:none!important'")
        wait("!q('.wt-view').classList.contains('wt-small')")
    assert js("mergeRow().querySelectorAll('.wt-face').length") == 2
    assert js("mergeRow().title") == "BlueNewton · Local, GreenEuler · other"
    assert js("row('Update examples').innerText.includes('Writer')")
    assert js("calls.filter(u=>u.includes('page=')).length") == 2
    js("mergeRow().click()")
    assert js("all('.wd-record strong').map(e=>e.textContent).sort()") == ['BlueNewton','GreenEuler']
    assert js("!q('.wd-records').innerText.includes('Observed on') && q('.wd-git').textContent.includes('Observed on merged branch')")
    js("q('.wd-close').click();q('.wt-search-toggle').click();q('.wt-search').value='GreenEuler';q('.wt-search').dispatchEvent(new Event('input'))")
    assert js("!!mergeRow() && !!q('.wd-row .wt-face')")


def test_merge_list_missing_parent_inspects_only_on_open(phone):
    js, wait = setup_graph(phone, """
      const direct={name:'Direct',id:'one',kind:'reserved'};
      graph.dag=[point('base',['first','missing'],{inspect:'check',actors:[direct]}),point('first',[])];
    """)
    js("""const originalFetch=fetch;let inspected=0;
      window.fetch=(url,opts)=>{
        if(!url.endsWith('page=check'))return originalFetch(url,opts);
        inspected++;
        return Promise.resolve(Response.json({page:'check',dag:[{...graph.dag[0],
          actors:[direct,{name:'Beyond',id:'two',kind:'reserved'}]}]}));
      }""")
    assert js("calls.every(u=>!u.includes('page=check')) && !q('.wt-view').innerText.includes('Beyond')")
    js("row('Private base').click()")
    wait("q('.wd-records')?.innerText.includes('Beyond')")
    assert js("inspected===1 && all('.wd-record').length===2 && !q('.wd-git').textContent.includes('Direct · Observed on merged')")


def test_merge_list_side_merge_preserves_direct_evidence(phone):
    js, _ = setup_graph(phone, """
      const actor=(name,kind='reserved')=>({name,id:name,kind,observed:now});
      graph.dag.push(
        point('side',['left','right'],{actors:[actor('Direct')],title:'Side merge'}),
        point('left',['fork']),
        point('right',['fork'],{actors:[actor('Direct'),actor('Guest','visited'),actor('Author')]}),
        point('fork',['base'],{actors:[actor('Shared')]}));
    """)
    assert js("row('Side merge').title") == "Direct · Local, Author · Local"
    js("row('Side merge').click()")
    assert js("all('.wd-record strong').map(e=>e.textContent).sort()") == ['Author','Direct']
    assert js("!all('.wd-git .wd-meta').some(e=>e.textContent.startsWith('Direct')&&e.textContent.includes('Observed on merged branch'))")


def test_merge_list_missing_first_parent_cannot_claim_peer_ancestor(phone):
    js, wait = setup_graph(phone, """
      // The omitted X can connect F to S. Another machine seeing S does
      // not prove that S was introduced by the second parent.
      graph.dag=[point('base',['F','T'],{pr:42,inspect:'verify'}),point('F',['X']),point('T',['S'])];
      remote.repos=[{id:'other',repoKey:key,name:'Sample',machines:['other'],graphs:{other:id}}];
      peer={page:id,base:'main',root:'S',dag:[point('S',[],{refs:['earlier'],actors:[
        {id:'shared',name:'Earlier',kind:'reserved',observed:now-1}]})]};
    """)
    wait("q('.wt-history').innerText.includes('Earlier')")
    assert js("!!row('Private base').querySelector('.wd-unknown') && !calls.some(u=>u.endsWith('page=verify'))")
    js("row('Private base').click()")
    wait("calls.some(u=>u.endsWith('page=verify'))")
    assert js("!q('.wd-records').innerText.includes('Earlier')")


@pytest.mark.parametrize('end', ['F', 'missing', 'root'])
def test_merge_list_partial_main_requires_closed_branch(phone, end):
    js, _ = setup_graph(phone, """
      const end=""" + json.dumps(end) + """;
      graph.dag=[point('base',['F','T'],{pr:42}),point('T',[end],{actors:[
        {id:'one',name:'Included',kind:'reserved',observed:now}]}),point('F',['missing'])];
      if(end==='root')graph.dag.push(point('root',[]));
    """)
    assert js("row('Private base').innerText.includes('Included')") == (end == 'F')


def test_merge_list_only_propagates_dated_actor_evidence(phone):
    js, _ = setup_graph(phone, """
      const live={name:'Newcomer',state:'work',revision:'current',reservation:1};
      const owner={...live,name:'Original',actorId:'original'};
      const actors=[{name:'Original',id:'original',kind:'reserved',observed:now-1},
        {name:'Unknown',id:'unknown',kind:'reserved'},
        {name:'Invalid',id:'invalid',kind:'reserved',observed:String(now-1)}];
      graph.dag=[point('base',['F','T'],{pr:42}),point('F',[]),point('T',['F'],{
        checkouts:[{id,agents:[live,owner]}],actors}),point('topic',['folded'],{refs:['topic'],pr:43}),
        point('folded',['F'],{actors})];
    """)
    assert js("row('Private T').querySelectorAll('.wt-reader').length>0")
    assert js("row('Private base').querySelector('.wd-who').textContent") == 'Original'
    assert js("!row('Private base').querySelector('.wt-reader')")
    js("row('Private base').click()")
    assert js("all('.wd-record strong').map(e=>e.textContent)") == ['Original']
    assert js("!q('.wd-record .wt-reader') && !q('.wd-record').innerText.includes('Reserved now')")
    assert js("!q('.wd-talk') && !q('#terminal-sheet').open")
    assert js("row('Private topic').querySelector('.wd-who').textContent") == 'Original'


def test_shallow_boundary_invalidates_cached_walk_without_changing_peer_wire(repos, request_card):
    repo, page = sample(repos, request_card)
    assert page["shallow"] is False
    path = "/history?repo="+repo["id"]+"&page="+repo["dag"]
    boundary = repos[1] / ".git" / "shallow"
    boundary.write_bytes(git(repos[1], "rev-parse", "HEAD^"))
    shallow = catalog(request_card, path)
    assert shallow["shallow"] is True
    src = dag.resolve(wt._scope([repos[0]], None), False, repo["id"], repo["dag"])
    code, exported = dag.read(dag.replace(src, export=True), repo["dag"], {}, None,
                              dag.time.monotonic() + 5)
    assert code == 200 and "shallow" not in exported
    wire = peers.project(exported)
    assert "shallow" not in wire and peers.project(wire) == wire
    assert "shallow" not in peers.project(shallow)
    boundary.unlink()
    assert catalog(request_card, path)["shallow"] is False


@pytest.mark.parametrize("reverse", [False, True])
def test_merge_list_disputed_parent_is_not_a_root(phone, reverse):
    js, wait = setup_graph(phone, """
      const short=point('F',[]),long=point('F',['X']);
      const parents=""" + ("[long,short]" if reverse else "[short,long]") + """;
      graph.dag=[point('base',['F','T'],{pr:42,inspect:'verify'}),parents[0]];
      remote.repos=[{id:'other',repoKey:key,name:'Sample',machines:['other'],graphs:{other:id}}];
      peer={page:id,base:'main',root:'F',dag:[parents[1],point('T',['S']),
        point('S',[],{refs:['earlier'],actors:[{id:'shared',name:'Earlier',kind:'reserved',observed:now-1}]})]};
    """)
    wait("q('.wt-history').innerText.includes('Earlier')")
    assert js("!!row('Private base').querySelector('.wd-unknown') && !calls.some(u=>u.endsWith('page=verify'))")
    js("row('Private base').click()")
    wait("calls.some(u=>u.endsWith('page=verify'))")
    assert js("!q('.wd-records').innerText.includes('Earlier')")


@pytest.mark.parametrize("shallow", [True, False])
def test_merge_list_shallow_and_later_observations(phone, shallow):
    js, _ = setup_graph(phone, """
      graph.shallow=""" + json.dumps(shallow) + """;
      graph.dag=[point('base',['F','T'],{pr:42}),point('T',['F'],{actors:[
        {id:'one',name:'Author',kind:'reserved',observed:now,observations:[
          {at:now,kind:'reserved',branch:'Original'},{at:now+1,kind:'visited',branch:'Later'}]}]}),
        point('F',[])];
    """)
    assert js("!!row('Private base').querySelector('.wd-unknown')") == shallow
    js("row('Private base').click()")
    assert js("q('.wd-git').textContent.includes('Original')") != shallow
    assert js("!q('.wd-drawer').textContent.includes('Later')")


@pytest.mark.parametrize("boundary", ["first", "side", "closed"])
def test_peer_merge_without_shallow_flag(phone, boundary):
    js, _ = setup_graph(phone, """
      delete repo.dag;
      remote.repos=[{id:'other',repoKey:key,name:'Sample',machines:['other'],graphs:{other:id}}];
      const end=""" + json.dumps(boundary) + """;
      peer={page:id,base:'main',root:'M',dag:[
        point('M',['F','T'],{pr:42,inspect:'verify'}),point('T',['S']),
        point('S',end==='side'?[]:['F'],{actors:[
          {id:'one',name:'BranchActor',kind:'reserved',observed:now-1}]}),
        point('F',end==='first'?[]:['missing'])]};
    """)
    assert js("row('Private M').innerText.includes('BranchActor')") == (boundary == "closed")
    assert js("!calls.some(u=>u.endsWith('page=verify'))")


def test_released_task_requires_exact_transition(repos, request_card, monkeypatch):
    from dashboard import worktree_git_ops as ops
    repo, page = sample(repos, request_card)
    head = git(repos[2], "rev-parse", "HEAD").decode().strip()
    tip = next(n for n in page["dag"] if n["oid"] == head)
    loc = dict(head_sha=tip["parents"][0], branch="feat/test", place="one")
    row = ops.actors._row(loc, "test", 1, "Writer", "reserved", tip["at"], "codex", "model")
    row.update(task="表示を直す", end_sha=tip["oid"])
    monkeypatch.setattr(dag.history, "_observations", lambda *_: (None, None, [row]))
    result = catalog(request_card, "/history?repo="+repo["id"]+"&page="+repo["dag"])
    assert [(n["title"], n["task"]) for n in result["dag"] if n.get("task")] == [("private subject", "表示を直す")]
    earlier = dict(row, task="最初の題", first_ts=tip["at"]-1)
    assert dag._reservation_task(tip, [row, earlier], []) == "最初の題"
    for change in (dict(head_sha="missing"), dict(end_sha=None), dict(branch=None),
                   dict(first_ts=tip["at"]+1), dict(last_ts=tip["at"]-1)):
        assert not dag._reservation_task(tip, [dict(row, **change)], [])
    for change in (dict(actor="other"), dict(place="other"), dict(branch="other"), dict(task="別件")):
        assert not dag._reservation_task(tip, [row, dict(row, **change)], [])
    assert not dag._reservation_task(tip, [row], [dict(row, actor="other")])
    assert not dag._reservation_task(dict(tip, parents=[row["head_sha"], "other"]), [row], [])


def test_direct_operations_are_local_only(repos, request_card, monkeypatch):
    from dashboard import worktree_git_ops as ops
    repo, page = sample(repos, request_card)
    src = dag.resolve(wt._scope([repos[0]], None), False, repo["id"], repo["dag"])
    row = ops.actors._row(dict(head_sha=page["root"], branch=None), "test", 1,
                          "Integrator", "merged", 123, "codex", "model")
    monkeypatch.setattr(ops, "read", lambda *_: [row])
    local = catalog(request_card, "/history?repo="+repo["id"]+"&page="+repo["dag"])
    assert next(n for n in local["dag"] if n["oid"] == page["root"])["actors"][0]["kind"] == "merged"
    code, exported = dag.read(dag.replace(src, export=True), repo["dag"], {}, server.RUNTIME_DIR,
                              dag.time.monotonic() + 5)
    assert code == 200 and "Integrator" not in json.dumps(exported)
    wire = peers.project(exported)
    assert peers.project(wire) == wire


def test_opens_origin_links_and_git_details(phone):
    js, wait = setup_graph(phone, """
      graph.dag=[point('tip',['mid'],{task:'Sensitive task',checkouts:[{id,dirty:true,agents:[]}]}),
                 point('mid',['base'],{title:'Sensitive title'}),point('base',['deadbeef1234'])];
    """)
    js("q('.wd-unassigned').click()")
    wait("!!q('.wd-status.wd-dirty')")
    js("q('.wd-status.wd-dirty').click()")
    assert js("q('.wd-origin').textContent") == 'Based on · Sensitive task ›'
    js("q('.wd-origin').click()")
    assert js("all('.wd-origin').map(e=>e.textContent)") == ['From · Sensitive title ›','Earlier · Private base ›']
    js("q('.wd-origin').click()")
    assert js("q('.wd-origin').textContent") == 'From · Private base ›'
    js("q('.wd-origin').click()")
    assert js("q('.wd-drawer').innerText.includes('From · deadbeef') && !!q('.wd-git')")


def test_operation_labels(phone):
    js, wait = setup_graph(phone, """
      const person=(name,kind)=>({name,id:name,kind,observed:now,observations:[{kind,at:now}]});
      graph.dag=[point('base',['F','T'],{pr:42,actors:[person('Integrator','merged')]}),
                 point('T',['F'],{actors:[person('Contributor','committed')]}),point('F',[])];
    """)
    js("row('Private base').click()")
    assert js("all('.wd-record').some(e=>e.innerText.includes('Integrator')&&e.innerText.includes('Merged'))")
    assert js("all('.wd-record').some(e=>e.innerText.includes('Contributor')&&e.innerText.includes('Committed'))")


@pytest.mark.parametrize("phone", [(390, 844)], indirect=True)
def test_task_subject_and_evidence_in_details(phone):
    js, wait = setup_graph(phone, """
      const obs={kind:'reserved',at:now,branch:'topic'};
      const box={machine:'local',agents:[]};
      graph.dag=[point('base',['prev'],{task:'題を表示',title:'Original subject',
        actors:[{id:'one',name:'Writer',kind:'reserved',observed:now,observations:[obs,obs]}],
        checkouts:[box,box]}), point('prev',[],{title:'Older change'})];
    """)
    assert js("getComputedStyle(row('題を表示').querySelector('.wd-label')).fontSize") == '13.5px'
    assert js("getComputedStyle(row('Older change').querySelector('.wd-label')).fontSize") == '12.5px'
    js("row('題を表示').click()")
    wait("!!q('.wd-drawer')")
    assert js("q('.wd-drawer').innerText.includes('Original subject')")
    assert js("q('.wd-drawer').innerText.split('Detached').length===2")
    assert js("!q('.wd-record').innerText.includes('Reservation recorded')")
    assert js("q('.wd-git').textContent.split('Reservation recorded').length===2")


@pytest.mark.parametrize("phone", [(390, 844), (1180, 820)], indirect=True)
def test_task_labels_and_reply(phone):
    js, wait = setup_graph(phone, """
      let opened=0;
      OrreryStickers.tasks=()=>({count:2,name:'River',question:'どちらにしますか？',
                                 open:()=>opened++,list:()=>opened+=2});
      graph.dag=[point('base',['middle'],{task:'作業の題'}),
                 point('middle',[],{task:'記録',checkouts:[{manual:true,title:'手動',agents:[]} ]})];
    """)
    assert js("row('作業の題') && !!row('手動')")
    assert js("q('.wt-turn').innerText.includes('どちらにしますか？')")
    assert js("q('.wt-turn > button').click();q('.wt-requests').click();opened") == 3
    js("OrreryStickers.tasks=()=>({count:0});dispatchEvent(new Event('orrery-sticker-count'))")
    wait("!q('.wt-turn')")


@pytest.mark.parametrize("phone", [(390, 844)], indirect=True)
def test_questions_preserve_other_activity_and_rows(phone):
    js, wait = setup_graph(phone, """
      let pending=1;
      OrreryStickers.tasks=()=>({count:pending,open:()=>{}});
      local.unassigned=[{name:'LocalOne',state:'work',role:'Local job'}];
      remote.activities=[{machine:'other',id:'peer',title:'Remote job',
        agents:[{name:'PeerTwo',state:'work',role:'Remote job'}]}];
      graph.dag=Array.from({length:40},(_,i)=>point(i?String(i):'base',i<39?[String(i+1)]:[]));
    """)
    wait("q('.wt-turn') && ['LocalOne','PeerTwo'].every(s=>q('.wd-extra').innerText.includes(s))")
    assert js("""all('.wd-extra .wt-current').every(r=>
      r.getBoundingClientRect().height===44 && r.querySelector('.wt-face') &&
      getComputedStyle(r.querySelector('.wt-pick')).fontSize==='13.5px' &&
      r.querySelector('.wt-state').innerText && r.querySelector('.wt-who').innerText)""")
    js("""q('.wt-search-toggle').click();
          const field=q('.wt-search'),held=all('.wd-row')[10],pane=q('.wt-view');
          field.focus();pane.scrollTop=300;
          const y=held.getBoundingClientRect().top;
          pending=0;dispatchEvent(new Event('orrery-sticker-count'))""")
    wait("!q('.wt-turn')")
    js("new Promise(done=>requestAnimationFrame(()=>requestAnimationFrame(()=>done(true))))")
    assert js("held.isConnected && document.activeElement===field && Math.abs(held.getBoundingClientRect().top-y)<1")
    js("pending=1;dispatchEvent(new Event('orrery-sticker-count'))")
    assert js("!!q('.wt-turn') && held.isConnected && Math.abs(held.getBoundingClientRect().top-y)<1")


@pytest.mark.parametrize('machine', ['', 'peer'])
def test_desktop_commit_actor_opens_current_roster_generation(phone, machine):
    _, js, wait, _ = phone
    setup_graph(phone, """graph.dag[0].actors=[
      {name:'River',id:'one',kind:'committed',observed:now,reader:'archive'}];""")
    if machine:
        js("remote.repos=[{...repo,graphs:{peer:id}}];peer=graph;local.repos=[]")
    js("""q('.wt-switch button:first-child').click();
      const mobileFetch=window.fetch,host=document.body.appendChild(document.createElement('div')),opened=[];
      window.fetch=(u,o)=>mobileFetch(u.replace('/api/worktrees','/view/worktrees'),o);
      const view=OrreryWorktrees.mount({host,toolbar:host.appendChild(document.createElement('nav')),
        rail:true,change:()=>{},jump:(name,el,m,v)=>opened.push([name,m,v])});
      host.querySelector('.wt-view').style.cssText='position:fixed;inset:0;width:300px;height:520px';
      const agent={name:'River',machine:'MACHINE',state:'work',role:'Review'};
      view.roster([agent],7);view.switchTo(true)""".replace('MACHINE', machine))
    wait("!!host.querySelector('.wd-select')")
    js("host.querySelector('.wd-select').click()")
    wait("!!host.querySelector('button.wd-person')")
    assert js("""const go=host.querySelector('button.wd-person');
      go.querySelector('.wt-face').click();go.innerText.includes('Working')""")
    assert js("opened") == [['River', machine, 7]]
    js("view.roster([{...agent,machine:'other'}],8);go.click()")
    assert js("opened.length===1")
    if machine:
        assert js("!!host.querySelector('div.wd-person')")
    else:
        assert js("host.querySelector('.wd-person').title.startsWith('Read conversation')")
    js("view.dispose()")


def test_desktop_live_person_combines_controls_not_evidence(phone):
    _, js, wait, _ = phone
    setup_graph(phone, """graph.dag[0].actors=[
      {name:'River',id:'one',kind:'committed',observed:now,reader:'archive1'},
      {name:'River',id:'two',kind:'reserved',observed:now,reader:'archive2'}];""")
    js("""q('.wt-switch button:first-child').click();
      const mobileFetch=window.fetch,host=document.body.appendChild(document.createElement('div'));
      window.fetch=(u,o)=>mobileFetch(u.replace('/api/worktrees','/view/worktrees'),o);
      const view=OrreryWorktrees.mount({host,toolbar:host.appendChild(document.createElement('nav')),
        portrait:()=>document.createElement('i'),rail:true,change:()=>{},jump:()=>{}});
      host.querySelector('.wt-view').style.cssText='position:fixed;inset:0;width:300px;height:520px';
      view.roster([{name:'River',machine:'',state:'work',role:'Review'}],1);view.switchTo(true)""")
    wait("!!host.querySelector('.wd-select')")
    assert js("!!host.querySelector('.wd-row i.wt-face')")
    js("host.querySelector('.wd-select').click()")
    wait("!!host.querySelector('button.wd-person')")
    assert js("""const git=host.querySelector('.wd-git');git.open=true;
      host.querySelectorAll('.wd-record').length===1 && git.innerText.includes('Committed') &&
      git.innerText.includes('Reservation recorded')""")
    js("view.roster([],2)")
    assert js("!host.querySelector('.wd-row i.wt-face')")
    assert js("host.querySelectorAll('button.wd-person[title^=\"Read conversation\"]').length") == 2
    js("view.dispose()")


def test_desktop_archived_person_reads_full_width(phone):
    _, js, wait, _ = phone
    setup_graph(phone, """graph.dag[0].actors=[
      {name:'River',id:'one',kind:'reserved',reader:'archive'},
      {name:'Hill',id:'two',kind:'reserved'}];""")
    js("""q('.wt-switch button:first-child').click();
      const mobileFetch=window.fetch,host=document.body.appendChild(document.createElement('div'));
      let reads=0;
      window.fetch=(u,o)=>u.endsWith('page=archive')?(reads++,Promise.resolve(Response.json({
        messages:[{role:'user',text:'Sample history'}]}))):mobileFetch(u.replace('/api/worktrees','/view/worktrees'),o);
      const view=OrreryWorktrees.mount({host,toolbar:host.appendChild(document.createElement('nav')),
        rail:true,change:()=>{}});
      host.querySelector('.wt-view').style.cssText='position:fixed;inset:0;width:300px;height:520px';
      view.switchTo(true)""")
    wait("!!host.querySelector('.wd-select')")
    js("""host.querySelector('.wd-select').click();
      const people=host.querySelector('.wd-records'),read=people.querySelector('button.wd-person');
      read.click()""")
    wait("read.ariaExpanded==='true'")
    assert js("""const log=people.querySelector('.wd-log');
      read.title.startsWith('Read conversation · River') && people.querySelectorAll('button').length===1 &&
      log.innerText.includes('Sample history') && log.offsetWidth===people.clientWidth &&
      read.offsetWidth<log.offsetWidth""")
    js("read.click()")
    wait("read.ariaExpanded==='false' && !log.offsetWidth")
    js("read.click()")
    wait("log.open && reads===1")
    js("view.dispose()")


@pytest.mark.parametrize('demo', [False, True])
def test_desktop_detail_origin_and_people(phone, demo):
    setup_graph(phone, """const person={name:'River',state:'ask',waiting:1,revision:'current'};
      repo.trees=graph.dag[0].checkouts=[{id,branch:'topic',revision:'rev',agents:[person],title:'Sample'}];
      graph.dag[0].parents=['first','second'];
      graph.dag.push(point('first',[]),point('second',[]));""")
    _, js, wait, _ = phone
    js("""q('.wt-switch button:first-child').click();
      const mobileFetch=window.fetch;
      window.fetch=(u,o)=>u.includes('/detail?')?Promise.resolve(Response.json({agents:[person]})):
        mobileFetch(u.replace('/api/worktrees','/view/worktrees'),o);
      const host=document.body.appendChild(document.createElement('div')),opened=[];
      const view=OrreryWorktrees.mount({host,toolbar:host.appendChild(document.createElement('nav')),
        rail:true,change:()=>{},jump:name=>opened.push(name)});
      host.querySelector('.wt-view').style.cssText='position:fixed;inset:0;width:300px;height:520px'""")
    if demo:
        js("window.OrreryDemo={on:true,mask:()=>'(hidden)'};document.documentElement.dataset.demo='on'")
    js("view.roster([person],1);view.switchTo(true)")
    wait("!!host.querySelector('.wd-select')")
    js("host.querySelector('.wd-select').click()")
    wait("!!host.querySelector('.wd-desktop button.wd-person')")
    assert js("""const paper=host.querySelector('.wd-drawer');
      paper.querySelectorAll('.wd-origin').length===2 && !paper.querySelector('.wd-talk')""")
    assert js("""paper.querySelector('.wd-git').textContent.includes('Present in checkout') &&
      paper.querySelector('.wd-origin').nextSibling.nextSibling.matches('.wt-title')""")
    for i, cls in enumerate(('.wt-face', 'strong'), 1):
        js(f"paper.querySelector('.wd-person {cls}').click()")
        wait(f"opened.length==={i}")
    assert js("opened") == ['River', 'River']
    js("view.render();view.dispose()")


def test_demo_regular_activity_keeps_face(phone):
    _, js, wait, _ = phone
    setup_graph(phone, """local.unassigned=[{name:'River',state:'work',revision:'current'}];""")
    js("""q('.wt-switch button:first-child').click();
      delete repo.dag;
      window.OrreryDemo={on:true,mask:()=>'(hidden)'};
      document.documentElement.dataset.demo='on';
      q('.wt-switch button:last-child').click()""")
    wait("!!q('.wt-current .wt-face.wt-work') && !!q('.wt-current .wt-reader')")


def test_mail_rail_restores_repo_and_scroll(phone):
    _, js, wait, _ = phone
    setup_graph(phone, """local.unassigned=[{name:'River',state:'ask',waiting:1,revision:'current',role:'Review'}];
      graph.dag=Array.from({length:40},(_,i)=>
      point(i?String(i):'base',i<39?[String(i+1)]:[]));""")
    js("""q('.wt-switch button:first-child').click();
      const mobileFetch=window.fetch;
      window.fetch=(u,o)=>mobileFetch(u.replace('/api/worktrees','/view/worktrees'),o);
      const host=document.body.appendChild(document.createElement('div'));
      let paused=false,opened='';
      const view=OrreryWorktrees.mount({host,toolbar:host.appendChild(document.createElement('nav')),
        rail:true,visible:()=>!paused,change:()=>{},jump:name=>{opened=name}});
      const railPane=host.querySelector('.wt-view');
      railPane.style.cssText='position:fixed;inset:0;width:280px;height:420px;overflow:auto';
      view.switchTo(true)""")
    wait("railPane.querySelectorAll('.wd-row').length>=30")
    assert js("""!railPane.querySelector('.wt-turns') &&
      !railPane.querySelector('.wt-current,.wd-extra') && !railPane.innerText.includes('River')""")
    assert js("""const filter=railPane.querySelector('.wh-filter');
      filter.selectedIndex=1;filter.dispatchEvent(new Event('change'));
      railPane.scrollTop=240;const y=railPane.scrollTop;
      paused=true;view.sync();view.sync();y>0&&!view.editing""")
    js("paused=false;view.sync()")
    wait("railPane.querySelector('.wh-filter')?.selectedIndex===1 && railPane.scrollTop===y")
    js("""inventory={repos:[{id,name:'Sample',trees:[{id:'extra',title:'Unloaded branch',agents:[]}]}]};
      railPane.querySelector('.wt-search-toggle').click();
      const field=railPane.querySelector('.wt-search');
      field.value='Unloaded';field.dispatchEvent(new Event('input'))""")
    wait("railPane.querySelector('.wd-extra .wt-pick')?.innerText.includes('Unloaded branch')")
    js("view.dispose()")


def _place_id(git_dir):
    from agentstack_mail import worktree_actors as actors
    st = git_dir.stat()
    return actors._digest(str(git_dir), st.st_dev, st.st_ino, getattr(st, "st_birthtime", None))


def test_inferred_next_commit_and_twin_actors(repos, request_card, monkeypatch):
    import os
    from agentstack_mail import worktree_actors as actors
    from pathlib import Path
    root, main, feature = repos
    git(main, "remote", "remove", "origin")
    base_sha = git(feature, "rev-parse", "HEAD").decode().strip()
    feat_gitdir = Path(git(feature, "rev-parse", "--absolute-git-dir").decode().strip())
    # Create an isolated synthetic worktree commit with deterministic timestamps.
    t_res = int(dag.time.time()) - 400
    t_c1 = t_res + 30
    t_c2 = t_c1 + 60
    t_c3 = t_c2 + 60
    t_c4 = t_c3 + 60
    env = dict(os.environ, GIT_AUTHOR_NAME="Synth", GIT_AUTHOR_EMAIL="s@example.invalid",
               GIT_COMMITTER_NAME="Synth", GIT_COMMITTER_EMAIL="s@example.invalid")

    def timed_commit(folder, name, ts):
        (folder / name).write_text(name)
        git(folder, "add", name)
        import subprocess
        e = dict(env, GIT_AUTHOR_DATE=f"{ts} +0000", GIT_COMMITTER_DATE=f"{ts} +0000")
        subprocess.run(["git", "-C", str(folder), "commit", "-q", "-m", f"Change {name}"], env=e, check=True)
        return git(folder, "rev-parse", "HEAD").decode().strip()

    # Work commit by ActorOne (reserved at base_sha, released before commit)
    work_sha = timed_commit(feature, "work1", t_c1)
    # Cherry-pick work_sha onto main (different OID, same author date/name/subject)
    import subprocess
    subprocess.run(["git", "-C", str(main), "cherry-pick", work_sha],
                   env=dict(env, GIT_AUTHOR_DATE=f"{t_c1} +0000", GIT_COMMITTER_DATE=f"{t_c1+5} +0000"),
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
    twin_sha = git(main, "rev-parse", "HEAD").decode().strip()
    assert twin_sha != work_sha

    # Second commit in same worktree AFTER ActorOne's reservation ended (no new reservation)
    after_sha = timed_commit(feature, "after2", t_c2)

    # Third commit with TWO different actors reserving in the same window (ambiguous)
    ambig_sha = timed_commit(feature, "ambig3", t_c3)

    # Fourth commit representing a cleaned-up worktree whose end_sha is known
    end_sha = timed_commit(feature, "end4", t_c4)
    subprocess.run(["git", "-C", str(main), "cherry-pick", end_sha],
                   env=dict(env, GIT_AUTHOR_DATE=f"{t_c4} +0000", GIT_COMMITTER_DATE=f"{t_c4+5} +0000"),
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
    end_twin_sha = git(main, "rev-parse", "HEAD").decode().strip()

    place = _place_id(feat_gitdir)
    repo_key = actors.repo_key(main / ".git")
    def res_row(actor, name, head, first_ts, last_ts, *, end=None, row_place=place):
        loc = dict(repo=repo_key, place=row_place, branch="feat/test", head_sha=head)
        r = actors._row(loc, "fixture", actor, name, "reserved", first_ts, "codex", "")
        r["last_ts"] = last_ts
        if end:
            r["end_sha"] = end
        return r

    evidence = [
        res_row(1, "ActorOne", base_sha, t_res, t_c1 - 5),
        res_row(2, "ActorTwo", after_sha, t_c2 + 5, t_c3 - 5),
        res_row(3, "ActorThree", after_sha, t_c2 + 10, t_c3 - 2),
        # Simulate cleaned-up worktree (unknown place) with end_sha != head_sha
        res_row(4, "ActorFour", ambig_sha, t_c3 + 5, t_c4 - 5, end=end_sha, row_place="f"*64),
    ]
    # Also align logs/HEAD commit timestamps to t_c1..t_c4 (git writes real wall clock in logs/HEAD)
    head_log = feat_gitdir / "logs" / "HEAD"
    patched = []
    for line in head_log.read_text().splitlines():
        meta, sep, act = line.partition("\t")
        parts = meta.split()
        if parts[1] == base_sha:
            parts[-2] = str(t_res - 60)
        elif parts[1] == work_sha:
            parts[-2] = str(t_c1)
        elif parts[1] == after_sha:
            parts[-2] = str(t_c2)
        elif parts[1] == ambig_sha:
            parts[-2] = str(t_c3)
        elif parts[1] == end_sha:
            parts[-2] = str(t_c4)
        patched.append(" ".join(parts) + sep + act)
    head_log.write_text("\n".join(patched) + "\n")

    monkeypatch.setattr(dag.history, "_observations", lambda *_: (actors, repo_key, evidence))
    r = next(x for x in catalog(request_card)["repos"] if x["name"] == "launch")
    page = catalog(request_card, "/history?repo="+r["id"]+"&page="+r["dag"])
    nodes = {n["oid"]: n for n in page["dag"]}

    def names(oid):
        return [a["name"] for a in nodes[oid].get("actors", [])]

    assert names(work_sha) == ["ActorOne"]
    assert names(twin_sha) == ["ActorOne"]
    assert names(base_sha) == []
    assert names(after_sha) == ["ActorOne"]
    assert names(ambig_sha) == []
    assert names(end_twin_sha) == ["ActorFour"]

    # Peer export must agree on every node (including legacy export without git_actors).
    src = dag.resolve(wt._scope([root], None), False, r["id"], r["dag"])
    code, exported = dag.read(dag.replace(src, export=True), r["dag"], {}, server.RUNTIME_DIR, dag.time.monotonic() + 5)
    assert code == 200
    wire = peers.project(exported)
    assert peers.project(wire) == wire
    exp_nodes = {n["oid"]: n for n in wire["dag"]}
    for oid in (work_sha, twin_sha, base_sha, after_sha, ambig_sha, end_twin_sha):
        assert [a["name"] for a in exp_nodes[oid].get("actors", [])] == names(oid)


@pytest.mark.parametrize("phone", [(393, 844), (820, 1180), (1440, 900)], indirect=True)
def test_no_exp_titles_and_branch_faces(phone):
    js, wait = setup_graph(phone, """
      const peerNode = point('peerbase', ['root'], {title: 'Latest commit subject'});
      const emptyNode = point('emptynode', ['root'], {title: ''});
      const unbornNode = point('0'.repeat(40), [], {title: 'First changes'});
      graph.dag = [
        point('base', ['root'], {
          title: 'Main commit',
          actors: [{id: 'beta', name: 'BetaActor', kind: 'reserved', role: 'Fix layout', observed: now - 10}],
          checkouts: [
            {id: 'a', branch: 'exp/AlphaActor', dirty: true, agents: [{name: 'AlphaActor', state: 'work', role: 'Live task'}]},
            {id: 'b', branch: 'exp/BetaActor', dirty: true, agents: []},
            {id: 'c', branch: 'exp/TwoLead', dirty: true, agents: [
              {name: 'TwoLead', state: 'work', role: 'Pair work'},
              {name: 'TwoHelper', state: 'work', role: 'Helper'}]},
            {id: 'd', branch: '', dirty: true, agents: []}
          ]
        }),
        emptyNode,
        unbornNode,
        point('root', [], {title: 'Root commit'})
      ];
      emptyNode.checkouts = [{id: 'e', branch: 'exp/DeltaActor', dirty: true, agents: []}];
      unbornNode.checkouts = [{id: 'u', branch: '', dirty: true, agents: []}];
      remote.repos = [{...repo, id: 'remote', repoKey: 'b'.repeat(64), machines: ['wsl'], graphs: {wsl: id}}];
      peer = {
        page: id, base: 'main', root: 'peerbase',
        dag: [
          {...peerNode, checkouts: [{id: 'w', branch: 'exp/GammaActor', dirty: true, agents: []}]},
          point('root', [], {title: 'Peer root'})
        ]
      };
    """)
    if js("innerWidth===1440"):
        js("q('.wt-view').style.cssText='width:1000px!important;max-width:none!important'")
        wait("!q('.wt-view').classList.contains('wt-small')")
    js("if(q('.wd-unassigned'))q('.wd-unassigned').click()")
    wait("all('.wd-row').length>=6")
    # ZERO rows may show exp/ in their title!
    bad = js("all('.wd-label').map(e=>e.textContent).filter(t=>t.includes('exp/'))")
    assert bad == [], bad
    # Every exp/<Name> dirty row has a face and the agent's name!
    for name in ("AlphaActor", "BetaActor", "GammaActor", "DeltaActor", "TwoLead"):
        assert js(f"all('.wd-row').some(r=>r.querySelector('.wt-face') && (r.innerText.includes({json.dumps(name)}) || r.title.includes({json.dumps(name)})))"), name
    # BetaActor inherits role from matching node actor record!
    assert js("!!row('Fix layout')")
    # GammaActor (WSL, no agents, no node actors) falls back to commit subject!
    assert js("all('.wd-row').some(r=>r.querySelector('.wd-label').textContent==='Latest commit subject' && r.innerText.includes('GammaActor'))")
    # DeltaActor (no title, no commit subject) gets short English fallback, NOT First changes or exp/!
    assert js("all('.wd-row').some(r=>r.querySelector('.wd-label').textContent==='Uncommitted changes' && r.innerText.includes('DeltaActor'))")
    # Detached dirty checkout on a real commit shows commit subject, NOT First changes!
    assert js("all('.wd-row').filter(r=>r.querySelector('.wd-label').textContent==='First changes').length===1")
    # Open drawer on GammaActor and check Based on link has no exp/!
    js("all('.wd-row').find(r=>r.innerText.includes('GammaActor')).click()")
    wait("!!q('.wd-drawer')")
    assert js("all('.wd-origin').every(e=>!e.textContent.includes('exp/'))")


def test_review_fixes_inference_boundaries_and_twins(repos, request_card, monkeypatch):
    import os
    import subprocess
    from pathlib import Path
    from agentstack_mail import worktree_actors as actors
    root, main, feature = repos
    git(main, "remote", "remove", "origin")
    base_sha = git(feature, "rev-parse", "HEAD").decode().strip()
    feat_gitdir = Path(git(feature, "rev-parse", "--absolute-git-dir").decode().strip())
    main_gitdir = main / ".git"
    t0 = int(dag.time.time()) - 95000
    env = dict(os.environ, GIT_AUTHOR_NAME="Synth", GIT_AUTHOR_EMAIL="s@example.invalid",
               GIT_COMMITTER_NAME="Synth", GIT_COMMITTER_EMAIL="s@example.invalid")

    def timed_commit(folder, name, ts, msg=None):
        (folder / name).write_text(name)
        git(folder, "add", name)
        e = dict(env, GIT_AUTHOR_DATE=f"{ts} +0000", GIT_COMMITTER_DATE=f"{ts} +0000")
        subprocess.run(["git", "-C", str(folder), "commit", "-q", "-m", msg or f"Work {name}"], env=e, check=True)
        return git(folder, "rev-parse", "HEAD").decode().strip()

    def cherry(folder, oid, author_ts, committer_ts):
        subprocess.run(["git", "-C", str(folder), "cherry-pick", oid],
                       env=dict(env, GIT_AUTHOR_DATE=f"{author_ts} +0000", GIT_COMMITTER_DATE=f"{committer_ts} +0000"),
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        return git(folder, "rev-parse", "HEAD").decode().strip()

    # 1) Create a commit prior to reservation, cherry-pick it to main, reserve on it WITHOUT committing!
    pre_sha = timed_commit(feature, "pre", t0)
    pre_twin_sha = cherry(main, pre_sha, t0, t0 + 5)

    # 2) Chained 2 commits after one reservation (Fix 7): both c1 and c2 get ActorChain!
    t_res1 = t0 + 100
    t_c1 = t_res1 + 30
    t_c2 = t_c1 + 60
    c1_sha = timed_commit(feature, "chain1", t_c1)
    c2_sha = timed_commit(feature, "chain2", t_c2)
    # 3) Boundary (merge / pull / rebase / unknown) blocks chaining to c3 (Fix 2).
    t_c3 = t_c2 + 120
    c3_sha = timed_commit(feature, "after_boundary", t_c3)
    # 4) Reservation older than 24h must NOT match c4 (Fix 2).
    t_c4 = t_res1 + 86400 + 600
    c4_sha = timed_commit(feature, "too_late", t_c4)
    # 5) Shared checkout: ActorSecond reserves at c4_sha before c5 -> c5 gets ActorSecond (not StaleActor).
    t_c5 = t_c4 + 120
    c5_sha = timed_commit(feature, "shared_next", t_c5)
    # 6) Commit with committed op only (no reservation) propagates to twin (optional small fix).
    t_op = t_c5 + 60
    op_sha = timed_commit(feature, "op_only", t_op)
    git(main, "checkout", "-q", "-b", "side")
    op_twin_sha = cherry(main, op_sha, t_op, t_op + 5)
    git(main, "checkout", "-q", "main")
    # 7) Twin timestamp check in _inspect (Fix 6): merge `side` containing op_twin_sha at t_m < op_row.last_ts.
    t_m = t_op + 10
    git(main, "merge", "--no-ff", "--no-commit", "side")
    subprocess.run(["git", "-C", str(main), "commit", "-q", "-m", "Merge side"],
                   env=dict(env, GIT_AUTHOR_DATE=f"{t_m} +0000", GIT_COMMITTER_DATE=f"{t_m} +0000"), check=True)
    merge_sha = git(main, "rev-parse", "HEAD").decode().strip()

    place = _place_id(feat_gitdir)
    repo_key = actors.repo_key(main / ".git")

    def res_row(actor, name, head, first_ts, last_ts, *, end=None, row_place=place):
        loc = dict(repo=repo_key, place=row_place, branch="feat/test", head_sha=head)
        r = actors._row(loc, "fixture", actor, name, "reserved", first_ts, "codex", "")
        r["last_ts"] = last_ts
        if end:
            r["end_sha"] = end
        return r

    # Patch logs/HEAD timestamps and inject a "rebase:" boundary between c2 and c3
    head_log = feat_gitdir / "logs" / "HEAD"
    patched = []
    for line in head_log.read_text().splitlines():
        meta, sep, act = line.partition("\t")
        parts = meta.split()
        if parts[1] == base_sha:
            parts[-2] = str(t0 - 20)
        elif parts[1] == pre_sha:
            parts[-2] = str(t0)
        elif parts[1] == c1_sha:
            parts[-2] = str(t_c1)
        elif parts[1] == c2_sha:
            parts[-2] = str(t_c2)
        elif parts[1] == c3_sha:
            patched.append(f"{c2_sha} {c2_sha} Synth <s@example.invalid> {t_c2 + 30} +0000\trebase: finished")
            parts[-2] = str(t_c3)
        elif parts[1] == c4_sha:
            parts[-2] = str(t_c4)
        elif parts[1] == op_sha:
            patched.append(f"{c5_sha} {c5_sha} Synth <s@example.invalid> {t_c5 + 10} +0000\tcheckout: moving from feat/test to feat/test")
            parts[-2] = str(t_op)
        elif parts[1] == c5_sha:
            parts[-2] = str(t_c5)
        patched.append(" ".join(parts) + sep + act)
    head_log.write_text("\n".join(patched) + "\n")

    evidence = [
        # Reservation on pre_sha in another checkout that never progressed (must NOT spread to pre_twin_sha)
        res_row(10, "NoProgress", pre_sha, t_res1, t_res1 + 10, row_place="e" * 64),
        # Reservation for chain1 & chain2 (released before chain1)
        res_row(11, "ActorChain", pre_sha, t_res1, t_c1 - 5),
        # Reservation older than 24h before c4
        res_row(12, "StaleActor", c3_sha, t_c3 + 5, t_c3 + 10),
        # Shared checkout: ActorSecond reserves before c5
        res_row(13, "ActorSecond", c4_sha, t_c5 - 30, t_c5 - 5),
    ]
    op_row = actors._row(dict(repo=repo_key, place="0"*64, branch=None, head_sha=op_sha),
                         "fixture", 14, "OpActor", "committed", t_op, "codex", "")
    op_row["last_ts"] = t_op + 500  # released after merge_sha's t_m

    monkeypatch.setattr(dag.history, "_observations", lambda *_: (actors, repo_key, evidence))
    monkeypatch.setattr(dag, "_reflogs", dag.OrderedDict())
    monkeypatch.setattr(dag, "_commit_keys", dag.OrderedDict())
    from dashboard import worktree_git_ops as ops
    monkeypatch.setattr(ops, "read", lambda *_: [op_row])

    r = next(x for x in catalog(request_card)["repos"] if x["name"] == "launch")
    page = catalog(request_card, "/history?repo="+r["id"]+"&page="+r["dag"])
    nodes = {n["oid"]: n for n in page["dag"]}
    def names(oid):
        return [a["name"] for a in nodes[oid].get("actors", [])]

    assert names(pre_twin_sha) == []
    assert names(c1_sha) == ["ActorChain"]
    assert names(c2_sha) == ["ActorChain"]
    assert "ActorChain" not in names(c3_sha)
    assert names(c4_sha) == []
    assert names(c5_sha) == ["ActorSecond"]
    assert names(op_twin_sha) == ["OpActor"]

    # Fix 6: merge detail must also include OpActor on op_twin_sha (even though op_row.last_ts > t_m)
    src = dag.resolve(wt._scope([root], None), False, r["id"], r["dag"])
    # Fix 8: missing OID is cached as None so repeated _twin_keys does not call git log again.
    missing_oid = "d" * 40
    calls = []
    real_git = dag.history._git
    def count_git(*args):
        if "log" in args and missing_oid in args:
            calls.append(args)
        return real_git(*args)
    monkeypatch.setattr(dag.history, "_git", count_git)
    assert dag._twin_keys(src, dag.time.monotonic() + 5, [missing_oid]) == {}
    assert dag._twin_keys(src, dag.time.monotonic() + 5, [missing_oid]) == {}
    assert len(calls) == 1

    # Check _inspect directly (Fix 6)
    monkeypatch.setattr(dag.history, "_git", real_git)
    merge_node = nodes[merge_sha]
    detail = catalog(request_card, "/history?repo="+r["id"]+"&page="+merge_node["inspect"])["dag"][0]
    assert "OpActor" in [a["name"] for a in detail["actors"]]


@pytest.mark.parametrize("phone", [(393, 844), (1440, 900)], indirect=True)
def test_review_fixes_exp_and_owner_priority(phone):
    js, wait = setup_graph(phone, """
      graph.dag = [
        point('base', ['root'], {
          title: 'Main commit',
          actors: [{id: 'resB', name: 'BravoEuler', kind: 'reserved', role: 'Reserved job', observed: now - 10,
                    observations: [
                      {kind: 'reserved', at: now - 10, branch: 'exp/AlphaCurie'},
                      {kind: 'reserved', at: now - 11, branch: 'fix/foo'},
                      {kind: 'reserved', at: now - 12, branch: 'exp/custom'}]}],
          checkouts: [
            {id: 'a', branch: 'exp/AlphaCurie', dirty: true, agents: []},
            {id: 'b', branch: 'fix/foo', dirty: true, agents: []},
            {id: 'c', branch: 'exp/custom', dirty: true, agents: []}
          ]
        }),
        point('cleanexp', ['base'], {title: 'Clean branch commit', refs: ['exp/CleanNewton']}),
        point('root', [], {title: 'Root commit'})
      ];
      repo.trees = [
        {id: 'p1', source: 'role', branch: 'exp/RoleOnly', agents: [{name: 'RoleOnly', state: 'work', subject: 'exp/RoleOnly', role: 'Review PR'}]},
        {id: 'p2', source: 'commit', branch: 'topic', title: 'Topic title', agents: [{name: 'PrefRole', state: 'work', prefer_role: true, role: 'exp/PrefRole'}]}
      ];
      local.unassigned = repo.trees.flatMap(t => t.agents);
    """)
    if js("innerWidth===1440"):
        js("q('.wt-view').style.cssText='width:1000px!important;max-width:none!important'")
        wait("!q('.wt-view').classList.contains('wt-small')")
    js("if(q('.wd-unassigned'))q('.wd-unassigned').click()")
    wait("all('.wd-row').length>=4")
    # Fix 3: unique reserved actor BravoEuler wins on exp/AlphaCurie AND fix/foo AND exp/custom
    for label_text in ("Reserved job",):
        assert js(f"all('.wd-row').filter(r=>r.innerText.includes('BravoEuler') && r.querySelector('.wt-face')).length>=3")
    # Fix 5: clean exp/ branch must NOT render wd-ref with exp/
    assert js("all('.wd-ref').every(e=>!e.textContent.includes('exp/'))")
    # Fix 5: drawer 2nd line must NOT contain exp/, while Git details keeps branch fact
    js("all('.wd-row').find(r=>r.querySelector('.wd-label').textContent==='Reserved job').click()")
    wait("!!q('.wd-drawer')")
    assert js("all('.wd-drawer > .wd-meta').every(e=>!e.textContent.includes('exp/'))")
    assert js("q('.wd-git').textContent.includes('exp/')")
    # Fix 5: activityTitle must never emit exp/
    assert js("all('.wt-pick').every(e=>!e.textContent.includes('exp/'))")
    js("q('.wd-close').click()")
    # Fix 4: exp/custom with NO reserved actor and NOT a two-word ORRERY name must NOT invent a fake person!
    js("graph.dag[0].actors=[];local.revision='2';void 0")
    js("q('.wt-switch button:first-child').click();q('.wt-switch button:last-child').click()")
    wait("!!q('.wd-row')")
    js("if(q('.wd-unassigned'))q('.wd-unassigned').click()")
    assert js("!all('.wd-row').some(r=>r.querySelector('.wd-who')?.textContent==='custom')")
    assert js("all('.wd-label').every(e=>!e.textContent.includes('exp/'))")


@pytest.mark.parametrize("phone", [(393, 844), (1440, 900)], indirect=True)
def test_sibling_worktrees_do_not_share_reservation_face(phone):
    js, wait = setup_graph(phone, """
      graph.dag = [
        point('base', ['root'], {
          title: 'Shared base',
          actors: [{id: 'alice', name: 'AliceCurie', kind: 'reserved', role: 'Alice job', observed: now - 10,
                    observations: [{kind: 'reserved', at: now - 10, branch: 'exp/AliceCurie'}]}],
          checkouts: [
            {id: 'a', branch: 'exp/AliceCurie', dirty: true, agents: []},
            {id: 'b', branch: 'exp/BobNewton', dirty: true, agents: []},
            {id: 'c', branch: '', dirty: true, agents: []}
          ]
        }),
        point('solo', ['root'], {
          title: 'Solo detached base',
          actors: [{id: 'dana', name: 'DanaBohr', kind: 'reserved', role: 'Dana job', observed: now - 10,
                    observations: [{kind: 'reserved', at: now - 10, branch: null}]}],
          checkouts: [{id: 'd', branch: '', dirty: true, agents: []}]
        }),
        point('root', [], {title: 'Root'})
      ];
    """)
    if js("innerWidth===1440"):
        js("q('.wt-view').style.cssText='width:1000px!important;max-width:none!important'")
        wait("!q('.wt-view').classList.contains('wt-small')")
    js("if(q('.wd-unassigned'))q('.wd-unassigned').click()")
    wait("!q('.wh-header').innerText.includes('Syncing') && all('.wd-row').length>=5")
    # Alice's row = AliceCurie, Bob's row = BobNewton (NEVER AliceCurie)
    assert js("all('.wd-row').some(r=>r.querySelector('.wd-label')?.textContent==='Alice job' && r.querySelector('.wd-who')?.textContent==='AliceCurie')")
    assert js("all('.wd-row').some(r=>r.querySelector('.wd-who')?.textContent==='BobNewton' && !r.innerText.includes('AliceCurie'))")
    # Detached checkout sharing a commit with other checkouts must NOT inherit AliceCurie
    assert js("!all('.wd-row').some(r=>r.querySelector('.wd-status.wd-dirty') && r.querySelector('.wd-label')?.textContent==='Shared base' && r.querySelector('.wd-who')?.textContent==='AliceCurie')")
    # Solo detached checkout on a commit with 1 checkout on that machine DOES inherit DanaBohr
    assert js("all('.wd-row').some(r=>r.querySelector('.wd-label')?.textContent==='Dana job' && r.querySelector('.wd-who')?.textContent==='DanaBohr')")


@pytest.mark.parametrize("phone", [(393, 844), (1440, 900)], indirect=True)
def test_untitled_row_uses_sole_role_or_status_word(phone):
    js, wait = setup_graph(phone, """
      remote.repos = [{...repo, id: 'remote', repoKey: 'b'.repeat(64), machines: ['wsl'], graphs: {wsl: id}}];
      peer = {
        page: id, base: 'main', root: 'root',
        dag: [
          point('solehead', ['root'], {
            title: '',
            actors: [{id: 'v1', name: 'VioletCurie', kind: 'reserved', observed: now - 10}],
            checkouts: [{id: 's1', branch: 'exp/VioletCurie', dirty: true, agents: [
              {name: 'VioletCurie', state: 'work', role: '古いworktree安全掃除CLI'}]}]
          }),
          point('soleclean', ['root'], {
            title: '',
            checkouts: [{id: 's2', branch: 'exp/IndigoGauss', dirty: false, agents: [
              {name: 'IndigoGauss', state: 'work', role: '単独の役割'}]}]
          }),
          point('twohead', ['root'], {
            title: '',
            checkouts: [{id: 't1', branch: 'exp/TwoAlpha', dirty: true, agents: [
              {name: 'TwoAlpha', state: 'work', role: 'Alpha role'},
              {name: 'TwoBeta', state: 'work', role: 'Beta role'}]}]
          }),
          point('emptyhead', ['root'], {title: ''}),
          point('root', [], {title: 'Root'})
        ]
      };
    """)
    if js("innerWidth===1440"):
        js("q('.wt-view').style.cssText='width:1000px!important;max-width:none!important'")
        wait("!q('.wt-view').classList.contains('wt-small')")
    wait("!q('.wh-header').innerText.includes('Syncing') && all('.wd-row').length>=6")
    js("all('.wt-more').forEach(b=>{if(b.textContent.includes('more branches'))b.click()})")
    wait("all('.wd-row').length>=8")
    # ZERO rows may display bare 'Untitled'!
    assert js("all('.wd-label').every(e=>e.textContent!=='Untitled')")
    # Option B: dirty row keeps the role, commit head below avoids repeating the exact same title
    assert js("all('.wd-row').filter(r=>r.querySelector('.wd-label')?.textContent==='古いworktree安全掃除CLI').length===1")
    assert js("all('.wd-row').some(r=>!r.querySelector('.wd-status.wd-dirty') && r.querySelector('.wd-label')?.textContent==='Branch head' && r.innerText.includes('VioletCurie'))")
    # Clean sole-agent commit node (no dirty row above) STILL uses task -> role
    assert js("all('.wd-row').some(r=>!r.querySelector('.wd-status.wd-dirty') && r.querySelector('.wd-label')?.textContent==='単独の役割' && r.innerText.includes('IndigoGauss'))")
    # Two-agent commit node must NOT use either person's role; shows short status word
    assert js("all('.wd-row').some(r=>!r.querySelector('.wd-status.wd-dirty') && r.querySelector('.wd-label')?.textContent==='Branch head')")
    # No-agent, no-title node shows short status word, NOT 'Untitled'
    assert js("all('.wd-row').some(r=>r.querySelector('.wd-label')?.textContent==='Branch tip')")


def test_place_classification_end_to_end(repos, request_card, monkeypatch):
    root, main, feature = repos
    git(main, "remote", "set-url", "origin", "https://github.com/example/demo.git")
    git(main, "update-ref", "refs/remotes/origin/main", git(main, "rev-parse", "HEAD").decode().strip())
    gh_main = git(main, "rev-parse", "refs/remotes/origin/main").decode().strip()

    # Create all semantic commit cases:
    commit(feature, "pushed-no-pr")
    pushed_no_pr = git(feature, "rev-parse", "HEAD").decode().strip()
    git(main, "update-ref", "refs/remotes/origin/feat/pushed", pushed_no_pr)

    commit(feature, "extra-after-push")
    extra_after_push = git(feature, "rev-parse", "HEAD").decode().strip()

    git(main, "checkout", "-q", "-b", "feat/open-pr", gh_main)
    commit(main, "open-pr")
    open_pr_sha = git(main, "rev-parse", "HEAD").decode().strip()

    git(main, "checkout", "-q", "-b", "feat/squash", gh_main)
    commit(main, "squash-pr")
    squash_sha = git(main, "rev-parse", "HEAD").decode().strip()

    git(main, "checkout", "-q", "-b", "feat/bundle-only", gh_main)
    commit(main, "bundle-only")
    bundle_sha = git(main, "rev-parse", "HEAD").decode().strip()
    git(main, "remote", "add", "bundle", str(root / "local.bundle"))
    git(main, "update-ref", "refs/remotes/bundle/feat/bundle-only", bundle_sha)

    # Local-only merge into local main (NOT pushed to origin/main!)
    git(main, "checkout", "-q", "main")
    git(main, "merge", "--no-ff", "feat/bundle-only", "-m", "Local merge only")
    local_merge_sha = git(main, "rev-parse", "HEAD").decode().strip()

    checked_at = int(dag.time.time()) - 60
    # Snapshot with open PR (#84) and squash-merged PR (#83)
    snapshot = ({
        open_pr_sha: [("OPEN", "Open PR", 84)],
        squash_sha: [("MERGED", "Squashed PR", 83)],
    }, True)
    monkeypatch.setattr(wt.prs, "lookup", lambda *_: snapshot)
    monkeypatch.setattr(wt.prs, "objects_lookup", lambda key, oids: (
        "main", {extra_after_push: False, bundle_sha: False, local_merge_sha: False}, checked_at, frozenset()))
    monkeypatch.setattr(wt.prs, "snapshots", lambda keys: {k: snapshot for k in keys})
    dag._remotes.clear()
    dag._places.clear()

    r = next(x for x in catalog(request_card)["repos"] if x["name"] == "launch")
    page = catalog(request_card, "/history?repo=" + r["id"] + "&page=" + r["dag"])
    assert page["defaultBranch"] == "main" and page["placeCheckedAt"] == checked_at
    by_oid = {n["oid"]: n for n in page["dag"]}
    assert by_oid[gh_main]["place"] == "default"
    assert by_oid[squash_sha]["place"] == "default" and by_oid[squash_sha]["pr"] == 83
    assert by_oid[pushed_no_pr]["place"] == "pushed"
    assert by_oid[open_pr_sha]["place"] == "pushed" and by_oid[open_pr_sha]["pr"] == 84
    assert by_oid[extra_after_push]["place"] == "local"
    assert by_oid[bundle_sha]["place"] == "local"
    assert by_oid[local_merge_sha]["place"] == "local"

    # Peer export allowlist preserves place, defaultBranch, placeCheckedAt idempotently.
    wire = peers.project(page)
    assert peers.project(wire) == wire
    assert wire["defaultBranch"] == "main" and wire["placeCheckedAt"] == checked_at
    assert next(n for n in wire["dag"] if n["oid"] == squash_sha)["place"] == "default"

    # When GitHub probe has not checked an OID yet: unreached -> unknown, local refs -> default/pushed!
    monkeypatch.setattr(wt.prs, "objects_lookup", lambda key, oids: ("main", {}, 0, frozenset()))
    dag._places.clear()
    r = next(x for x in catalog(request_card)["repos"] if x["name"] == "launch")
    stale_page = catalog(request_card, "/history?repo=" + r["id"] + "&page=" + r["dag"])
    stale_by = {n["oid"]: n for n in stale_page["dag"]}
    assert stale_by[gh_main]["place"] == "default"
    assert stale_by[pushed_no_pr]["place"] == "pushed"
    assert stale_by[extra_after_push]["place"] == "unknown"
    assert stale_by[local_merge_sha]["place"] == "unknown"

    # Immediate local push (even when objects_lookup is empty!): pushed ref flips to pushed immediately!
    monkeypatch.setattr(wt.prs, "objects_lookup", lambda key, oids: (None, {}, 0, frozenset()))
    git(main, "update-ref", "refs/remotes/origin/feat/immediate", extra_after_push)
    dag._places.clear()
    r = next(x for x in catalog(request_card)["repos"] if x["name"] == "launch")
    imm_page = catalog(request_card, "/history?repo=" + r["id"] + "&page=" + r["dag"])
    imm_by = {n["oid"]: n for n in imm_page["dag"]}
    assert imm_by[extra_after_push]["place"] == "pushed"
    assert imm_by[local_merge_sha]["place"] == "unknown"

    # Repo NOT connected to GitHub -> ALL commits are local!
    git(main, "remote", "remove", "origin")
    git(main, "remote", "remove", "bundle")
    dag._remotes.clear()
    dag._places.clear()
    r = next(x for x in catalog(request_card)["repos"] if x["name"] == "launch")
    off_page = catalog(request_card, "/history?repo=" + r["id"] + "&page=" + r["dag"])
    assert all(n["place"] == "local" for n in off_page["dag"])


@pytest.mark.parametrize("phone", [(393, 844), (820, 1180), (1440, 900)], indirect=True)
def test_place_labels_and_icons(phone):
    js, wait = setup_graph(phone, """
      graph.root = 'm1';
      graph.defaultBranch = 'master';
      graph.placeCheckedAt = now - 120;
      graph.dag = [
        point('dirty', ['local1'], {title: 'Edit notice', checkouts: [
          {id: 'd1', branch: 'exp/SkyCurie', dirty: true, agents: [{name: 'SkyCurie', state: 'work', role: 'Edit notice'}]}]}),
        point('local1', ['pend1'], {title: 'Local only', place: 'local', refs: ['local-only']}),
        point('pend1', ['m1'], {title: 'Pending row', place: 'pending', refs: ['pend-only']}),
        point('openpr', ['m1'], {title: 'Open PR row', place: 'pushed', state: 'OPEN', pr: 84, refs: ['open-pr']}),
        point('pushed1', ['m1'], {title: 'Pushed row', place: 'pushed', refs: ['pushed-only']}),
        point('m1', ['m2'], {title: 'Merged PR row', place: 'default', state: 'MERGED', pr: 83}),
        point('m2', [], {title: 'Direct master', place: 'default'})
      ];
      remote.repos = [{...repo, id: 'remote', repoKey: 'b'.repeat(64), machines: ['wsl'], graphs: {wsl: id}}];
      peer = {
        page: id, base: 'master', root: 'm2',
        dag: [
          point('peerunk', ['m2'], {title: 'Legacy peer commit'}),
          point('peerpend', ['m2'], {title: 'Peer pending commit', place: 'pending'}),
          point('peerloc', ['m2'], {title: 'Peer local commit', place: 'local'}),
          point('m2', [], {title: 'Direct master', place: 'default'})
        ]
      };
    """)
    if js("innerWidth===1440"):
        js("q('.wt-view').style.cssText='width:1000px!important;max-width:none!important'")
        wait("!q('.wt-view').classList.contains('wt-small')")
    wait("!q('.wh-header').innerText.includes('Syncing') && all('.wd-row').length>=10")
    # Never show old 'Merged' word in status column
    assert js("all('.wd-status').every(e=>!e.textContent.includes('Merged'))")
    assert js("row('Edit notice').querySelector('.wd-place-local').innerText.includes('Working') && row('Edit notice').querySelector('.wd-place-local').innerText.includes('Local')")
    assert js("row('Open PR row').querySelector('.wd-place-pushed').innerText.includes('#84 open') && row('Open PR row').querySelector('.wd-place-pushed').innerText.includes('Pushed')")
    assert js("row('Pushed row').querySelector('.wd-place-pushed').innerText.includes('Pushed')")
    assert js("row('Merged PR row').querySelector('.wd-place-default').innerText.includes('#83') && row('Merged PR row').querySelector('.wd-place-default').innerText.includes('Master')")
    assert js("row('Direct master').querySelector('.wd-place-default').innerText.includes('Master')")
    assert js("row('Legacy peer commit').querySelector('.wd-place-unknown').innerText.includes('Unknown')")
    assert js("(()=>{const el=row('Pending row').querySelector('.wd-place-pending');return el&&!el.querySelector('.wd-place-icon')&&!el.querySelector('.wd-place-text')&&el.textContent.trim()===''&&el.getBoundingClientRect().width>=56})()")
    assert js("(()=>{const el=row('Peer pending commit').querySelector('.wd-place-pending');return el&&!el.querySelector('.wd-place-icon')&&!el.querySelector('.wd-place-text')&&el.textContent.trim()===''&&el.getBoundingClientRect().width>=56})()")
    assert js("row('Peer local commit').querySelector('.wd-place-local').title.includes('Only on wsl')")
    assert js("row('Merged PR row').querySelector('.wd-place-default').title.includes('Checked ')")
    assert js("row('Open PR row').querySelector('.wd-place-pushed').getAttribute('aria-label').includes('#84 open')")
    # No horizontal overflow on any viewport width
    assert js("q('.wt-view').scrollWidth <= q('.wt-view').clientWidth")


def test_place_non_github_squash_middle_closed_pr(repos, request_card, monkeypatch):
    root, main, feature = repos
    git(main, "remote", "set-url", "origin", "https://github.com/example/demo.git")
    git(main, "update-ref", "refs/remotes/origin/main", git(main, "rev-parse", "HEAD").decode().strip())
    gh_main = git(main, "rev-parse", "refs/remotes/origin/main").decode().strip()

    # Squash PR with 2 commits (middle + head), branch deleted after merge (not on origin/main)
    git(main, "checkout", "-q", "-b", "feat/squash-multi", gh_main)
    commit(main, "squash-mid")
    squash_mid = git(main, "rev-parse", "HEAD").decode().strip()
    commit(main, "squash-head")
    squash_head = git(main, "rev-parse", "HEAD").decode().strip()

    # Closed (unmerged) PR whose branch was deleted after closing
    git(main, "checkout", "-q", "-b", "feat/closed-pr", gh_main)
    commit(main, "closed-mid")
    closed_mid = git(main, "rev-parse", "HEAD").decode().strip()
    commit(main, "closed-head")
    closed_head = git(main, "rev-parse", "HEAD").decode().strip()

    git(main, "checkout", "-q", "main")
    commit(main, "still-local")
    still_local = git(main, "rev-parse", "HEAD").decode().strip()

    checked_at = int(dag.time.time()) - 30
    snapshot = ({
        squash_head: [("MERGED", "Squashed multi", 91)],
        closed_head: [("CLOSED", "Closed PR", 92)],
    }, True)
    monkeypatch.setattr(wt.prs, "lookup", lambda *_: snapshot)
    monkeypatch.setattr(wt.prs, "objects_lookup", lambda key, oids: (
        "main", {still_local: False}, checked_at, frozenset()))
    monkeypatch.setattr(wt.prs, "snapshots", lambda keys: {k: snapshot for k in keys})
    dag._remotes.clear()
    dag._places.clear()

    r = next(x for x in catalog(request_card)["repos"] if x["name"] == "launch")
    page = catalog(request_card, "/history?repo=" + r["id"] + "&page=" + r["dag"])
    by_oid = {n["oid"]: n for n in page["dag"]}
    # #2: squash PR's intermediate commit must be default (NOT local!)
    assert by_oid[squash_head]["place"] == "default"
    assert by_oid[squash_mid]["place"] == "default"
    # #3: closed PR's head AND intermediate commit must NOT be local!
    assert by_oid[closed_head]["place"] == "pushed"
    assert by_oid[closed_mid]["place"] == "pushed"
    # Unpushed commit stays local
    assert by_oid[still_local]["place"] == "local"

    # #1: Non-GitHub remote (GitLab): remote refs give default/pushed, unreached -> unknown (NOT local!)
    git(main, "remote", "set-url", "origin", "https://gitlab.example/group/demo.git")
    git(main, "update-ref", "refs/remotes/origin/feat/gl-pushed", closed_head)
    monkeypatch.setattr(wt.prs, "lookup", lambda *_: None)
    monkeypatch.setattr(wt.prs, "objects_lookup", lambda key, oids: (None, {}, 0, frozenset()))
    monkeypatch.setattr(wt.prs, "snapshots", lambda keys: {k: None for k in keys})
    dag._remotes.clear()
    dag._places.clear()

    r = next(x for x in catalog(request_card)["repos"] if x["name"] == "launch")
    gl_page = catalog(request_card, "/history?repo=" + r["id"] + "&page=" + r["dag"])
    gl_by = {n["oid"]: n for n in gl_page["dag"]}
    assert gl_page["placeHost"] == "remote"
    assert gl_by[gh_main]["place"] == "default"
    assert gl_by[closed_head]["place"] == "pushed"
    assert gl_by[still_local]["place"] == "unknown"


@pytest.mark.parametrize("phone", [(1440, 900)], indirect=True)
def test_single_pc_hides_machine_column(phone):
    js, wait = setup_graph(phone, """
      graph.defaultBranch = 'master';
      graph.dag = [point('m1', [], {title: 'Only local row', place: 'local'})];
    """)
    js("q('.wt-view').style.cssText='width:1000px!important;max-width:none!important'")
    wait("!q('.wt-view').classList.contains('wt-small')")
    # Only 1 PC -> must NOT show duplicate 'Local  Local' machine column!
    assert js("!q('.wd-machine')")
    assert js("row('Only local row').querySelector('.wd-place-local').innerText.includes('Local')")


def test_place_object_probe_and_ssh_alias(repos, request_card, monkeypatch):
    root, main, feature = repos
    git(main, "remote", "set-url", "origin", "https://github.com/example/demo.git")
    git(main, "update-ref", "refs/remotes/origin/main", git(main, "rev-parse", "HEAD").decode().strip())
    gh_main = git(main, "rev-parse", "refs/remotes/origin/main").decode().strip()

    commit(feature, "my-unpushed")
    my_unpushed = git(feature, "rev-parse", "HEAD").decode().strip()

    git(main, "checkout", "-q", "-b", "feat/peer-pushed", gh_main)
    commit(main, "peer-pushed")
    peer_pushed = git(main, "rev-parse", "HEAD").decode().strip()
    git(main, "checkout", "-q", "main")

    checked_at = int(dag.time.time()) - 20
    # Teammate pushed a branch we never fetched: gh default tip isn't local, yet
    # GraphQL object(oid:) knows exactly which commits exist on GitHub!
    monkeypatch.setattr(wt.prs, "lookup", lambda *_: ({}, True))
    monkeypatch.setattr(wt.prs, "snapshots", lambda keys: {k: ({}, True) for k in keys})
    monkeypatch.setattr(wt.prs, "objects_lookup", lambda key, oids: (
        "main", {my_unpushed: False, peer_pushed: True}, checked_at, frozenset()))
    dag._remotes.clear()
    dag._places.clear()

    r = next(x for x in catalog(request_card)["repos"] if x["name"] == "launch")
    page = catalog(request_card, "/history?repo=" + r["id"] + "&page=" + r["dag"])
    by_oid = {n["oid"]: n for n in page["dag"]}
    # 1) Unpushed commit is Local even when teammate's branch isn't fetched locally!
    assert by_oid[my_unpushed]["place"] == "local"
    # 2) Commit already pushed from another PC must NOT be called Local!
    assert by_oid[peer_pushed]["place"] == "pushed"
    assert by_oid[gh_main]["place"] == "default"

    # 3) SSH alias remote (git@github-work:owner/repo.git): NOT all Local, placeHost is 'remote'!
    git(main, "remote", "set-url", "origin", "git@github-work:example/demo.git")
    monkeypatch.setattr(wt.prs, "lookup", lambda *_: None)
    monkeypatch.setattr(wt.prs, "snapshots", lambda keys: {k: None for k in keys})
    monkeypatch.setattr(wt.prs, "objects_lookup", lambda key, oids: (None, {}, 0, frozenset()))
    dag._remotes.clear()
    dag._places.clear()

    r = next(x for x in catalog(request_card)["repos"] if x["name"] == "launch")
    ssh_page = catalog(request_card, "/history?repo=" + r["id"] + "&page=" + r["dag"])
    ssh_by = {n["oid"]: n for n in ssh_page["dag"]}
    assert ssh_page["placeHost"] == "remote"
    assert ssh_by[gh_main]["place"] == "default"
    assert ssh_by[my_unpushed]["place"] == "unknown"
    assert ssh_by[peer_pushed]["place"] == "unknown"
    wire = peers.project(ssh_page)
    assert peers.project(wire) == wire and wire["placeHost"] == "remote"


def test_place_older_than_walk_limit_is_unknown(repos, request_card, monkeypatch):
    root, main, _ = repos
    git(main, "remote", "set-url", "origin", "https://github.com/example/demo.git")
    old_master = git(main, "rev-parse", "HEAD").decode().strip()
    commit(main, "m2")
    commit(main, "m3")
    gh_main = git(main, "rev-parse", "HEAD").decode().strip()
    git(main, "update-ref", "refs/remotes/origin/main", gh_main)
    checked_at = int(dag.time.time()) - 10
    # Shrink _PLACE_WALK so old_master falls past the walk cap; GitHub says it exists -> must be 'unknown', NOT 'pushed'!
    monkeypatch.setattr(dag, "_PLACE_WALK", 2)
    monkeypatch.setattr(wt.prs, "lookup", lambda *_: ({}, True))
    monkeypatch.setattr(wt.prs, "snapshots", lambda keys: {k: ({}, True) for k in keys})
    real_lookup = wt.prs.objects_lookup
    monkeypatch.setattr(wt.prs, "objects_lookup", lambda key, oids: (
        "main", {old_master: True}, checked_at, frozenset()))
    dag._remotes.clear()
    dag._places.clear()

    r = next(x for x in catalog(request_card)["repos"] if x["name"] == "launch")
    page = catalog(request_card, "/history?repo=" + r["id"] + "&page=" + r["dag"])
    by_oid = {n["oid"]: n for n in page["dag"]}
    assert by_oid[gh_main]["place"] == "default"
    assert by_oid[old_master]["place"] == "unknown"

    # Also verify _load_objects caches failures for _TTL so gh isn't respawned every 30s.
    calls = []
    monkeypatch.setattr(wt.prs, "_fetch_objects", lambda repo, oids: (calls.append(oids), None)[1])
    key = ("fixture", "github.com/example/demo", "main")
    wt.prs._objects.clear()
    wt.prs._objects[key] = (None, {}, 0, {old_master})
    wt.prs._load_objects(key, [old_master])
    monkeypatch.setattr(wt.prs, "_pool", type("P", (), {"submit": lambda self, fn, *a: fn(*a)})())
    assert real_lookup(key, [old_master]) == (None, {}, 0, frozenset())
    assert len(calls) == 1


def test_place_pending_revision_and_multi_batch(repos, request_card, monkeypatch):
    root, main, _ = repos
    git(main, "remote", "set-url", "origin", "https://github.com/example/demo.git")
    base = git(main, "rev-parse", "HEAD").decode().strip()
    git(main, "update-ref", "refs/remotes/origin/main", base)
    commit(main, "unpushed")
    unpushed = git(main, "rev-parse", "HEAD").decode().strip()

    key = ("fixture", "github.com/example/demo", "main")
    wt.prs._objects.clear()
    wt.prs._objects_versions.clear()
    dag._remotes.clear()
    dag._places.clear()
    # One object for every lookup, so only the count of answers can change the revision.
    same = ({}, True)
    monkeypatch.setattr(wt.prs, "lookup", lambda *_: same)
    monkeypatch.setattr(wt.prs, "snapshots", lambda keys: {k: ({}, True) for k in keys})
    # Hold the background probe until we explicitly run it.
    queued = []
    monkeypatch.setattr(wt.prs, "_pool", type("P", (), {"submit": lambda self, fn, *a: queued.append((fn, a))})())
    monkeypatch.setattr(wt.prs, "_fetch_objects", lambda repo, oids: ("main", {o: False for o in oids}, int(dag.time.time())))

    listing = catalog(request_card)
    r = next(x for x in listing["repos"] if x["name"] == "launch")
    first = catalog(request_card, "/history?repo=" + r["id"] + "&page=" + r["dag"])
    assert first.get("placePending") is True
    assert next(n for n in first["dag"] if n["oid"] == unpushed)["place"] == "pending"

    # Run the queued probe: revision MUST change, place flips to 'local', placePending clears!
    assert len(queued) == 1
    assert catalog(request_card)["revision"] == listing["revision"]
    fn, args = queued.pop(0)
    fn(*args)
    assert catalog(request_card)["revision"] != listing["revision"]
    second = catalog(request_card, "/history?repo=" + r["id"] + "&page=" + r["dag"])
    assert not second.get("placePending")
    assert next(n for n in second["dag"] if n["oid"] == unpushed)["place"] == "local"

    # Peer export allowlist preserves 'pending' and placePending.
    wire = peers.project(first)
    assert peers.project(wire) == wire and wire.get("placePending") is True
    assert next(n for n in wire["dag"] if n["oid"] == unpushed)["place"] == "pending"

    # >100 OIDs (2 batches): after all queued batches finish, pending is empty (nothing left stuck).
    many = [f"{i:040x}" for i in range(1, 131)]
    wt.prs._objects.clear()
    wt.prs._objects_versions.clear()
    queued.clear()
    _, known, _, pending = wt.prs.objects_lookup(key, many)
    assert known == {} and pending == set(many)
    while queued:
        fn, args = queued.pop(0)
        fn(*args)
    _, known, _, pending = wt.prs.objects_lookup(key, many)
    assert pending == set() and len(known) == 130 and all(v is False for v in known.values())









