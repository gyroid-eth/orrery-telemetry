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

    def bounded(place, deadline, tips):
        counts.append(len(tips))
        return real(place, deadline, tips)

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
    assert js("!!q('.wd-edge') && !!q('.wd-point') && !q('.wh-row')")
    assert js("q('.wd-body').innerText.includes('Merged')")
    js("const row=q('.wd-status.wd-dirty').closest('button');row.focus()")
    if js("innerWidth>700"):
        client.call("Input.dispatchKeyEvent", type="keyDown", key="ArrowDown", code="ArrowDown")
        js("row.blur();row.focus()")
        wait("!!q('.wd-hover') && !!q('.wd-lit')")
        js("row.dispatchEvent(new PointerEvent('pointerenter',{pointerType:'mouse',clientX:1439,clientY:899}))")
        wait("!!q('.wd-hover')")
        assert js("q('.wd-hover').getBoundingClientRect().right<=innerWidth")
        js("row.blur();row.focus();row.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}))")
        assert js("!q('.wd-hover')")
    js("row.click()")
    wait("!!q('.wd-card:not(.wd-hover)')")
    assert js("q('.wd-card').innerText.includes('feat/test') && !!q('.wd-lit')")
    assert js("q('.wt-view').scrollWidth<=q('.wt-view').clientWidth")
    js("document.documentElement.dataset.demo='pending'")
    wait("!q('.wt-view').innerHTML.includes('feat/test')")
    assert js("!q('.wd-faces img') && !q('.wt-view').innerHTML.includes('launch')")
    js("q('.wt-switch button:first-child').click();window.count=calls.length")
    js("document.dispatchEvent(new Event('visibilitychange'))")
    js("new Promise(done=>setTimeout(done,350))")
    assert js("!q('.wd-row') && calls.length===count && !errors.length")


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
      const graph={page:id,base:'main',root:'base',dag:[point('base',[])]};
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
    return js, wait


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
    js("q('.wt-search').value='Task';q('.wt-search').dispatchEvent(new Event('input'))")
    wait("displayed().includes('StockA')")
    assert not js("/LocalB|PeerB|Unknown|StockB/.test(displayed())")
    js("chooseRepo('')")
    wait("['LocalB','PeerB','Unknown','StockB'].every(x=>displayed().includes(x))")


def test_demo_overflow_never_writes_search(phone):
    js, wait = setup_graph(phone, """
      for(let i=0;i<10;i++)graph.dag.push(point('child'+i,['base'],{refs:['PrivateBranch'+i]}));
    """)
    js("document.documentElement.dataset.demo='pending'")
    wait("!q('.wt-view').innerHTML.includes('Private')")
    js("all('.wt-more').find(e=>e.innerText.includes('more branches')).click()")
    assert js("q('.wt-search').value")==''
    assert js("!q('.wt-view').innerHTML.includes('Private')")


def test_reachability_per_machine(phone):
    js, _ = setup_graph(phone, """
      graph.dag.push(point('side',['base','second']),point('second',[]),
                     point('open',['base','second'],{state:'OPEN',pr:51}));
      remote.repos=[{id:'other',repoKey:key,name:'Sample',machines:['other'],graphs:{other:id}}];
      peer={page:id,base:'main',root:'ahead',dag:[point('ahead',['base']),point('base',[])]};
    """)
    assert js("row('Private side').innerText.includes('Off main')")
    assert js("row('Private open').innerText.includes('PR #51 open')")
    assert js("!row('Private ahead').innerText.includes('Off main')")
    js("row('Private ahead').click()")
    assert js("q('.wd-card').innerText.includes('other') && q('.wd-card').innerText.includes('main')")


def test_gap_defers_off_label(phone):
    js, _ = setup_graph(phone, """
      graph.dag=[point('base',['missing']),point('old',['older'])];
    """)
    assert js("row('Private old').innerText.includes('Incomplete') && !row('Private old').innerText.includes('Off')")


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
    js("q('.wt-search').value='Unloaded';q('.wt-search').dispatchEvent(new Event('input'))")
    wait("q('.wt-history').innerText.includes('Unloaded branch')")
    assert js("calls.some(u=>u.endsWith('/inventory'))")
