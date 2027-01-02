"""Private Git repos, dashboard and mobile relay on ephemeral loopback ports."""
import http.client
import json
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from pathlib import Path
import re
import subprocess

import pytest

from _dashboard_http_fixture import dashboard_http_fixture
from dashboard import mobile_relay, server, worktrees
from mobile_reader_browser import phone  # noqa: F401
from test_dashboard_help_map import demo_page  # noqa: F401
from test_mobile_relay import serving, Store, request
from test_unpushed_work import git, repository, commit, world, request_card  # noqa: F401


@pytest.fixture
def repos(world, monkeypatch):
    monkeypatch.setattr(server, "RUNTIME_DIR", world[0].parent / "runtime")
    monkeypatch.setattr(worktrees, "_counts", {})
    monkeypatch.setattr(worktrees, "_details", {})
    root, _, _ = world
    main = repository(root)
    other = repository(root, "other")
    feature = root / "one branch"
    git(main, "worktree", "add", "-qb", "feat/test", str(feature))
    git(main, "worktree", "add", "--detach", str(root / "detached"))
    git(main, "worktree", "add", "-qb", "private", str(root.parent / "outside"))
    commit(feature, "same")
    commit(feature, "unique")
    commit(main, "base")
    commit(main, "same")
    (feature / "sub").mkdir()
    sessions = {name: dict(cwd=str(path), created=6, session_id="$1", server_pid="52", pane_pid=82) for name, path in
                [("One", feature / "sub"), ("Two", feature), ("Three", other), ("Old", main)]}
    tree = ({82: "zsh", 95: "codex"}, {82: [95]})
    births = {82: "pane start", 95: "provider start"}
    fields = server._action_launch_fields(sessions["One"], "codex", tree)
    revision = server._action_launch_revision(fields, births)
    agents = [dict(name=n, created=5 if n == "Old" else 6, running=True, surface="tmux",
                   program="codex", session_action_revision=revision,
                   act_state="ask" if n == "One" else "work", mail_linked=True) for n in sessions]
    monkeypatch.setattr(server, "_roster_response_body", lambda *a: json.dumps(dict(agents=agents)).encode())
    monkeypatch.setattr(server, "tmux_state", lambda: sessions)
    monkeypatch.setattr(server, "_process_tree_snapshot", lambda *, fresh: tree if fresh else None)
    monkeypatch.setattr(server, "_action_process_births", lambda pids, **opts: births)
    return root, main, feature


def test_read_only(repos, request_card, monkeypatch):
    root, main, feature = repos
    commands = []
    run = subprocess.run

    def record(argv, **kwargs):
        commands.append(argv)
        assert "fetch" not in argv
        assert kwargs["timeout"] <= 2
        return run(argv, **kwargs)

    def read(suffix="/inventory"):
        return request_card("/api/worktrees" + suffix, opt_in=False, headers=[(worktrees.HEADER, "1")])

    with monkeypatch.context() as local:
        local.setattr(subprocess, "run", record)
        code, cache, body = read()
        assert code == 200 and "no-store" in cache
        assert str(root).encode() not in body and b"outside" not in body
        data = json.loads(body)
        assert len(data["repos"]) == 2 and not data["partial"]
        trees = next(repo["trees"] for repo in data["repos"] if repo["name"] == "launch")
        assert len(trees) == 3
        assert trees[0]["not_on_base"] and [a["name"] for a in trees[0]["agents"]] == ["One","Two"]
        assert trees[0]["agents"][0]["harness_kind"] == "codex"
        assert trees[0]["agents"][0]["provider"] == "openai"
        assert trees[0]["agents"][0]["program"] == "codex"
        assert (trees[0]["ahead"], trees[0]["behind"]) == (2, 2)
        assert not any(t["agents"] for t in trees[1:])
        assert read()[2] == body
        assert sum("worktree" in cmd for cmd in commands) == 2
        assert sum(any(arg.startswith("--no-merged=") for arg in cmd) for cmd in commands) == 2
        assert not any("status" in cmd for cmd in commands)
        assert not any("cherry" in cmd for cmd in commands)
        assert not any("--first-parent" in cmd for cmd in commands)
        walks = [cmd for cmd in commands if "--left-right" in cmd]
        assert len(walks) == 2  # feature and detached, no repeat for warm list or main
        uid = trees[0]["id"]
        assert re.fullmatch("[a-f0-9]{32}", uid)
        path = "/detail?id=" + uid
        detail = json.loads(read(path)[2])
        assert detail.pop("agents") == trees[0]["agents"]
        for field in ("id","title","short","merge","revision","title_changed","has_pr","no_pr","source"):
            assert detail.pop(field) == trees[0][field]
        assert detail == dict(ahead=2, behind=2, equivalent=1, distinct=1, dirty=False, unpushed=2)
        assert read(path)[0] == 200
        detached = next(t for t in trees if t["branch"] is None)
        merged = json.loads(read("/detail?id=" + detached["id"])[2])
        assert merged["merge"] == "Merged" and "equivalent" not in merged and "distinct" not in merged
        assert sum("cherry" in cmd for cmd in commands) == 1
        assert [cmd for cmd in commands if "--left-right" in cmd] == walks
        assert any("status" in cmd for cmd in commands)
    commit(feature, "changed")
    assert read(path)[0] == 404
    assert read("/detail?id=" + str(main))[0] == 400
    assert read("?path=/tmp")[0] == 400
    assert request_card("/api/worktrees")[0] == 403
    assert request_card("/api/worktrees", headers=[(worktrees.HEADER,"1"),("Origin","https://other.invalid")])[0] == 403


@pytest.mark.parametrize("change", ["branch", "provider", "unknown", "cwd"])
def test_revalidate_occupied_folder(repos, request_card, monkeypatch, change):
    _, main, feature = repos

    def read(suffix=""):
        code, _, body = request_card("/api/worktrees" + suffix, headers=[(worktrees.HEADER, "1")])
        return code, json.loads(body)

    def active():
        return [t for r in read()[1]["repos"] for t in r["trees"] if t["branch"] == "feat/test"]

    tree, = active()
    assert len(tree["agents"]) == 2 and tree["agents"][0]["revision"]
    detail = "/detail?id=" + tree["id"]
    if change == "branch":
        git(feature, "switch", "-qc", "different")
        assert read(detail)[0] == 404
    else:
        if change == "cwd":
            for current in server.tmux_state().values():
                current["cwd"] = str(main)
        else:
            births = {82: "pane start", 95: "replacement"} if change == "provider" else {}
            monkeypatch.setattr(server, "_action_process_births", lambda pids, **opts: births)
        code, result = read(detail)
        assert code == 200 and result["agents"] == []
    assert not any(t["agents"] for t in active())


def test_fictional_worktrees_never_fetch():
    subprocess.run(["node", "-e", """
      const fs = require('node:fs'), vm = require('node:vm'), assert = require('node:assert/strict');
      const w = {location:{search:'?demo=1'},URLSearchParams,Response,
        fetch(){throw Error('unexpected network request')}};
      w.window = w;
      const script = fs.readFileSync('demo_api.js','utf8'), original = w.fetch;
      vm.runInNewContext(script,w);
      assert.equal(w.fetch, original);
      assert.ok(w.OrreryDemoWorktrees.list().repos.length);
      for (const file of fs.readdirSync('.').filter(f=>/^story_.*[.]js$/.test(f)))
        vm.runInNewContext(fs.readFileSync(file,'utf8'),w);
      vm.runInNewContext(script,w);
      (async () => {
        const list = await (await w.fetch('/api/worktrees')).json();
        const row = list.repos[0].trees[0];
        assert.ok(list.repos[0].history_available);
        const history = await (await w.fetch('/api/worktrees/history?repo='+list.repos[0].id)).json();
        assert.ok(history.events.length);
        const detail = await (await w.fetch('/api/worktrees/detail?id='+row.id)).json();
        assert.equal(detail.ahead,3);
        assert.equal(row.ahead,detail.ahead);
        assert.equal(row.behind,detail.behind);
        assert.ok(row.agents[0].harness_kind);
      })().catch(e=>{console.error(e);process.exitCode=1});
    """], cwd=Path(__file__).resolve().parents[1]/"dashboard/demo", check=True)


def test_tracking_tip_ahead_of_local_default(repos, request_card):
    _, main, feature = repos
    git(main, "branch", "-m", "master")
    git(main, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/master")
    git(feature, "merge", "-q", "--no-edit", "master")
    git(main, "update-ref", "refs/remotes/origin/master", "feat/test")

    def read(suffix=""):
        code, _, body = request_card("/api/worktrees" + suffix, headers=[(worktrees.HEADER, "1")])
        assert code == 200
        return json.loads(body)

    repo = next(r for r in read()["repos"] if r["name"] == "launch")
    assert repo["base"] == "origin/master"
    tree = next(t for t in repo["trees"] if t["branch"] == "feat/test")
    assert tree["merge"] == "Merged" and tree["is_base"]
    assert tree["not_on_base"] is False
    detail = read("/detail?id=" + tree["id"])
    assert detail["ahead"] == detail["behind"] == 0


def worktree_api(request_card, uid=None, expected=200):
    path = "/api/worktrees" + ("/detail?id=" + uid if uid else "/inventory")
    code, _, body = request_card(path, headers=[(worktrees.HEADER, "1")])
    assert code == expected
    return json.loads(body)


@pytest.mark.parametrize("diverged", [False, True])
def test_default_branch_history(repos, request_card, diverged):
    _, main, feature = repos
    git(main, "branch", "-m", "master")
    git(main, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/master")
    git(main, "update-ref", "refs/remotes/origin/master", "master")
    if diverged:
        git(main, "reset", "--hard", "master~2")
    commit(main, "local")
    repo = next(r for r in worktree_api(request_card)["repos"] if r["name"] == "launch")
    assert next(t for t in repo["trees"] if t["branch"]=="master")["merge"] == "Merge unknown"
    assert repo["base"] == ("origin/master" if diverged else "master")
    tree = next(t for t in repo["trees"] if t["branch"] == "feat/test")
    assert (tree["ahead"], tree["behind"]) == (2, 2 if diverged else 3)
    detail = worktree_api(request_card, tree["id"])
    assert (detail["equivalent"], detail["distinct"]) == (1, 1)


@pytest.mark.parametrize("nested", [False, True])
def test_managed_checkouts(repos, world, request_card, monkeypatch, nested):
    root, main, _ = repos
    managed = (root if nested else root.parent) / "managed"
    managed.mkdir()
    monkeypatch.setenv("AGENTSTACK_WORKTREE_ROOT", str(managed))
    target = managed / "child"
    git(main, "worktree", "add", "-qb", "managed-topic", str(target))
    foreign = repository(managed, "unrelated")
    git(foreign, "worktree", "add", "-qb", "unrelated-topic", str(managed / "second"))
    server.tmux_state()["Two"]["cwd"] = str(target)
    server.tmux_state()["Three"]["cwd"] = str(managed / "second")
    world[1](foreign / "tracked")
    data = worktree_api(request_card)
    assert str(root.parent) not in json.dumps(data) and "unrelated" not in json.dumps(data)
    tree, = [t for r in data["repos"] for t in r["trees"] if t["branch"] == "managed-topic"]
    assert [a["name"] for a in tree["agents"]] == ["Two"]
    assert worktree_api(request_card, tree["id"])["agents"] == tree["agents"]
    if not nested:
        monkeypatch.setenv("AGENTSTACK_WORKTREE_ROOT", str(root / "missing"))
        worktree_api(request_card, tree["id"], 404)
        monkeypatch.setenv("AGENTSTACK_WORKTREE_ROOT", str(managed))
    escaped = root.parent / "escaped"
    target.rename(escaped)
    target.symlink_to(escaped, target_is_directory=True)
    worktree_api(request_card, tree["id"], 404)
    monkeypatch.setattr(worktrees, "_cache", {})
    assert "managed-topic" not in json.dumps(worktree_api(request_card))


def test_stopped_repositories(repos, world, request_card, monkeypatch):
    root, main, _ = repos
    server.tmux_state().clear()
    monkeypatch.setattr(server, "_roster_response_body", lambda *a: b'{"agents":[]}')
    index = root.parent / "index"
    index.mkdir()
    monkeypatch.setattr(server, "SESSION_INDEX_DIR", str(index))
    (index / "1.json").write_text(json.dumps(dict(agent_id=1, agent_name="CopperFixture",
                                                project_key="/fixture", cwd=str(main))))
    (index / "2.json").write_text(json.dumps(dict(agent_id=2, agent_name="OtherFixture",
                                                project_key="/elsewhere", cwd=str(repository(root, "wrong")))))
    reserve = world[1]
    reserve(root / "other" / "*.txt", repository(root.parent, "outside-history") / "tracked")
    reserve(repository(root, "peer") / "tracked", agent=3)
    reserve(repository(root, "mismatch") / "tracked", project=2)
    data = worktree_api(request_card)
    assert {r["name"] for r in data["repos"]} == {"launch", "other"}
    for repo in data["repos"]:
        assert not any(t["agents"] for t in repo["trees"])
        assert worktree_api(request_card, repo["trees"][0]["id"])["agents"] == []
    monkeypatch.setattr(server, "PROJECT_KEY", str(main))
    assert [r["name"] for r in worktree_api(request_card)["repos"]] == ["launch"]


def test_priority():
    rows = [dict(id=i, agents=[dict(state=state)] if state else [], updated=i, not_on_base=outside)
            for i,(state,outside) in enumerate([("work",False),("ask",False),("wait",True),
                                                (None,True),(None,False),("question",False)])]
    assert [t["id"] for t in sorted(rows, key=worktrees._priority)] == [5,1,0,2,3,4]
    rows.extend([dict(rows[3], id=6, updated=6), dict(rows[3], id=7, updated=7)])
    heads = {r["id"]: (None,None,"a"*39 + ("b" if r["id"] in (5,6,7) else "c")) for r in rows}
    assert [t["id"] for t in worktrees._ordered(rows, heads)] == [5,1,0,2,7,3,6,4]


@pytest.fixture
def idle_checkouts(repos, monkeypatch):
    root, main, feature = repos
    git(main, "checkout", "--detach", "main")
    occupied = [main]
    for i in range(12):
        folder = root / f"old-{i}"
        git(main, "worktree", "add", "-qb", folder.name, str(folder), "main")
        occupied.append(folder)
    commit(feature, "newer")
    agents = [dict(name=f"Idle{i}", cwd=str(folder), program="codex", act_state="wait",
                   session_action_revision="rev") for i, folder in enumerate(occupied)]
    monkeypatch.setattr(server, "_worktree_agents", lambda: agents)
    return agents


def test_idle_checkouts_before_new_empty_branches(idle_checkouts, request_card):
    rows = worktree_api(request_card)["repos"][0]["trees"]
    assert all(t["agents"] for t in rows[:13])
    assert rows[13]["branch"] == "feat/test" and rows[13]["not_on_base"]
    idle_checkouts[:] = idle_checkouts[:2]
    rows = worktree_api(request_card)["repos"][0]["trees"]
    assert {t["branch"] for t in rows[:2]} == {None, "old-0"}
    assert all(t["agents"] for t in rows[:2])


@pytest.fixture
def progress_clock(monkeypatch):
    # Keep real Git reads and subprocess timeouts, but control the shared scan budget.
    clock = SimpleNamespace(now=worktrees.time.monotonic())
    clock.monotonic = lambda: clock.now
    monkeypatch.setattr(worktrees, "time", clock)
    monkeypatch.setattr(worktrees.work, "time", clock)
    return clock


def test_occupied_progress_limit(idle_checkouts, request_card, progress_clock):
    rows = worktree_api(request_card)["repos"][0]["trees"]
    assert all(t["ahead"] == t["behind"] == 0 for t in rows[:12])
    assert all("ahead" not in t and "behind" not in t for t in rows[12:])
    idle_checkouts[:] = idle_checkouts[:2]
    rows = worktree_api(request_card)["repos"][0]["trees"]
    assert all(t["ahead"] == t["behind"] == 0 for t in rows[:2])


@pytest.mark.parametrize("completed", [0, 1])
def test_progress_budget(repos, request_card, monkeypatch, progress_clock, completed):
    root, main, _ = repos
    for i in range(8):
        git(main, "worktree", "add", "-qb", f"topic-{i}", str(root / f"topic-{i}"))

    def listing():
        code, _, data = request_card("/api/worktrees/inventory", headers=[(worktrees.HEADER, "1")])
        assert code == 200
        return next(r["trees"] for r in json.loads(data)["repos"] if r["name"] == "launch")

    assert ["ahead" in t for t in listing()] == [True]*6 + [False]*5
    calls = []

    def slow(*args):
        calls.append(args)
        if len(calls) <= completed:
            progress_clock.now += .29
            return 2, 2
        progress_clock.now += .02 if completed else .31
        raise TimeoutError

    monkeypatch.setattr(worktrees, "_progress", slow)
    rows = listing()
    assert all(t["ahead"] == t["behind"] == 2 for t in rows[:completed])
    assert all("ahead" not in t and "behind" not in t for t in rows[completed:])
    assert len(calls) == completed + 1


def mock_phone_catalog(js):
    # Active rows now belong to the phone/tablet view only.
    js("""window.fetch=async (url,opts)=>Response.json(url.endsWith('/title') ?
      OrreryDemoWorktrees.save(JSON.parse(opts.body)) : url.endsWith('/peers') ?
      {v:2,repos:[],activities:[]} : url.includes('/detail?') ?
      OrreryDemoWorktrees.detail(new URL(url,location.href).searchParams) : OrreryDemoWorktrees.list())""")


def test_missing_progress_and_pr_evidence(demo_page):
    _, js, _, open_page = demo_page
    open_worktrees(demo_page)
    mock_phone_catalog(js)
    # Complete PR lookup with no matching PR. Only the first tip is in base history.
    rows = [dict(worktrees.prs.classify(({}, True), "a"*40, ancestor)[0],
                 id=job, branch=job, title=job, agents=[dict(name=job, state="wait")])
            for job, ancestor in (("Guide", True), ("Search", False))]
    assert all(row["no_pr"] for row in rows)
    js("const jobs="+json.dumps(rows)+""";
      const field=s=>document.querySelector('.wt-'+s);
      OrreryDemoWorktrees.list=()=>({v:2,repos:[{name:'Example',id:'r',base:'main',trees:jobs}]});
      OrreryDemoWorktrees.detail=q=>jobs.find(t=>t.id===q.get('id'));
      const panel=OrreryWorktrees.mount({host:document.body,toolbar:document.body,phone:true,change:()=>{},avatarKey:()=>null});
      document.querySelector('#net').remove();panel.switchTo(true);new Promise(r=>setTimeout(()=>{field('pick').click();r(true)},80))""")
    assert js("field('meta').textContent.includes('Merged') && !field('proof').textContent")
    assert js("document.querySelectorAll('.wt-pick').length===2")
    js("document.querySelectorAll('.wt-pick')[1].click()")
    assert js("field('meta').textContent.includes('Merge unknown')")
    assert js("field('proof').textContent") == "No PR found."
    assert js("!/undefined|NaN/.test(field('view').outerHTML)")
    js("field('pick').click()")
    assert js("field('title').textContent==='Guide' && !field('proof').textContent")


def test_active_on_base_and_stale_patch_evidence(demo_page):
    _, js, _, open_page = demo_page
    open_worktrees(demo_page)
    mock_phone_catalog(js)
    js("""const job={id:'main',title:'Current',branch:'main',is_base:true,merge:'Merged',dirty:null,
        agents:[{name:'Example',state:'work'}]}, q=s=>document.querySelector(s);
      OrreryDemoWorktrees.list=()=>({v:2,repos:[{name:'Sample',id:'r',base:'main',trees:[job]}],
        unassigned:[{name:'Unknown',role:'Reading',state:'work'}]});
      OrreryDemoWorktrees.detail=()=>({...job,dirty:true,equivalent:0,distinct:5});
      const panel=OrreryWorktrees.mount({host:document.body,toolbar:document.body,phone:true,change:()=>{},avatarKey:()=>null});
      document.querySelector('#net').remove();panel.switchTo(true);new Promise(r=>setTimeout(()=>{q('.wt-pick').click();r(true)},80))""")
    assert js("q('.wt-pick').textContent==='Current' && q('.wt-proof').textContent==='Earlier version merged. Local edits.'")
    assert js("q('.wt-view').textContent.includes('Reading') && !q('.wt-meta').textContent.includes('Merged')")


@pytest.mark.parametrize("reader", [False, True])
def test_phone_reader(repos, reader, monkeypatch):
    monkeypatch.setattr(server, "_load_peer_snapshot_config", lambda: {"peers": {}})
    with serving(dashboard_http_fixture(server)) as upstream:
        cfg = mobile_relay.Config("owner@example.test","https://viewer.example.ts.net:9443",
                                  upstream_port=upstream, history_enabled=reader, phone_policy_reviewed=True)
        with serving(mobile_relay.make_server(cfg, store=Store(), test_port=0)) as port:
            url = "/view/worktrees"
            assert request(port,url,headers={})[0] == 403
            code, headers, body = request(port,url)
            for suffix in ("/inventory", "/revision", "/peers/revision"):
                assert request(port, url+suffix)[0] == (200 if reader else 403)
                assert request(port, url+suffix+"?bad=1")[0] == (400 if reader else 403)
            if not reader:
                assert code == 403
                return
            assert code == 200 and headers["Cache-Control"] == "no-store"
            assert str(repos[0]).encode() not in body
            uid = json.loads(body)["repos"][0]["trees"][0]["id"]
            assert request(port,url+"/detail?id="+uid)[0] == 200
            assert request(port,url+"/detail?id=/tmp")[0] == 400


def test_worktree_document(request_card):
    code, _, page = request_card("/worktrees.html", opt_in=False)
    assert code == 200 and b"worktrees.js" in page and b"network_core" not in page
    assert request_card("/?embed=1&view=worktrees", opt_in=False)[2] == page
    assert b"worktrees.js" not in request_card("/?embed=1&view=net", opt_in=False)[2]


def open_worktrees(demo_page):
    import time
    client, js, _, open_page = demo_page
    open_page("view=net")
    assert js("!window.OrreryWorktrees && !document.querySelector('.wt-view')")
    url = js("document.querySelector('#net .nettool a[href*=worktrees]').href")
    client.call("Page.navigate",url=url)
    for _ in range(150):
        if js("!!document.querySelector('.wh-count')"):
            return
        time.sleep(.04)
    pytest.fail(js("document.body.innerText"))


def test_network_overlay(demo_page):
    _, js, _, open_page = demo_page
    open_page("view=net")
    js("""const f=document.createElement('iframe'), events=[];
      window.addEventListener('message',e=>{if(e.source===f.contentWindow)events.push(e.data.type)});
      const doc=()=>f.contentDocument, inside=s=>doc().querySelector(s);
      new Promise(ok=>{f.onload=()=>setTimeout(ok,120);f.src='worktrees.html?embed=1';document.body.append(f)})""")
    assert js("events.includes('orrery-worktrees-ready') && !inside('body>header') && !inside('.wt-current') && !!inside('.wh-header')")
    assert js("!f.contentWindow.netTick && !inside('[src*=network_core]')")
    js("""const frameEscape=opts=>inside('input').dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true,...opts}));
      inside('input').focus();frameEscape({isComposing:true});frameEscape({keyCode:229});frameEscape({});
      new Promise(r=>setTimeout(r,60))""")
    assert js("events.filter(t=>t==='orrery-network-close').length") == 1
    js("f.contentWindow.disposeWorktrees();f.contentWindow.disposeWorktrees()")
    assert js("!inside('.wt-view')")


@pytest.mark.parametrize('dims',[(390,844),(1440,900)])
def test_active_limits_and_roster(demo_page,dims):
    _, js, size, _ = demo_page
    size(*dims)
    open_worktrees(demo_page)
    mock_phone_catalog(js)
    js("""const host=document.createElement('div'),bar=document.createElement('div');
      document.body.append(host,bar);
      const panel=OrreryWorktrees.mount({host,toolbar:bar,phone:true,change:()=>{},avatarKey:()=>null});
      const people=Array.from({length:7},(_,i)=>({name:'TestBell'+i,machine:'',state:'wait',role:'Job'+i}));
      OrreryDemoWorktrees.list=()=>({v:2,repos:[{id:'demo',name:'Project',trees:people.slice(0,6)
        .map(a=>({id:a.name,title:a.role,agents:[a]}))}]});
      panel.switchTo(true);panel.roster(people,1);
      const count=()=>host.querySelectorAll('.wt-current').length;
      new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r(true))))""")
    assert js("count()") == (3 if dims[0]==390 else 4)
    js("""const visibleNames=()=>[...host.querySelectorAll('.wt-current .wt-who')].map(e=>e.textContent);
      people[6].state='work';panel.roster(people,2)""")
    assert js("visibleNames()[0]") == "TestBell6"
    assert js("count()") == (3 if dims[0]==390 else 4)
    js("""people.slice(0,4).forEach(p=>p.state='work');
      people[4].state='question';panel.roster(people,3)""")
    assert js("visibleNames()") == ["TestBell"+str(i) for i in (4,0,1,2,3,6)]
    assert js("[...host.querySelectorAll('.wt-state')].map(e=>e.textContent)") == ["Needs you"] + ["Working"]*5
    js("host.querySelector('.wt-more').click()")
    assert js("count()") == 7
    assert js("visibleNames().at(-1)") == "TestBell5"
    js("people[6].state='wait';panel.roster(people,4)")
    assert js("count()") == 6
    js("panel.dispose()")


@pytest.mark.parametrize("phone", [(390,844),(1024,768)], indirect=True)
def test_large_graph(phone):
    _, js, wait, _ = phone
    js("""OrreryMobileTerminal.close(); OrreryMobileGraph.show();
      const orig=window.fetch, calls=[], q=s=>document.querySelector(s);
      const timers=[],delay=window.setTimeout;
      window.setTimeout=(fn,ms,...args)=>ms===30000?timers.push(fn):delay(fn,ms,...args);
      let revision='first';
      window.fetch=async(url,opts)=>{
        if(!url.startsWith('/view/worktrees'))return orig(url,opts);
        calls.push(url);
        if(url.endsWith('/revision'))return Response.json({v:2,revision:url.includes('peers')?'peer':revision});
        if(url.endsWith('/peers'))return Response.json({v:2,revision:'peer',repos:[],activities:[],status:{Desk:'unsupported'}});
        if(url.includes('/detail'))return Response.json({id:'0',revision:'r',ahead:9,behind:3,equivalent:7,distinct:1,dirty:true});
        const trees=Array.from({length:url.endsWith('/inventory')?616:4},(_,i)=>({id:String(i),
          title:'PrivateTitle'+i,branch:'PrivateBranch'+i+'x'.repeat(100),revision:'r',merge:'Merge unknown',
          agents:i>=4?[]:[{name:'PrivateAgent'+i,state:['ask','work','wait'][i%3],harness_kind:'codex'}]}));
        return Response.json({v:2,revision,repos:[{name:'PrivateRepo',id:'abc',trees}]});
      };
      const type=text=>{const toggle=q('.wt-search-toggle');
        if(toggle.getAttribute('aria-expanded')!=='true')toggle.click();
        q('.wt-search').value=text;q('.wt-search').dispatchEvent(new Event('input'))};
      q('.wt-switch button:last-child').click()""")
    wait("!!q('.wt-pick') && !!timers.length")
    assert js("q('.wt-view').textContent.includes('Desk needs update')")
    js("timers.shift()()")
    assert js("calls.length===4 && calls.slice(-2).every(u=>u.endsWith('/revision'))")
    js("revision='next';timers.shift()()")
    assert js("calls.length===7 && calls.at(-1)==='/view/worktrees'")
    js("q('.wt-pick').click()")
    wait("q('.wt-proof')?.textContent.includes('Checked 8 of 9 commits.')")
    js("type('Private');type('Title615')")
    wait("q('.wt-pick')?.textContent.includes('PrivateTitle615')")
    js("type('Title614')")
    assert js("calls.filter(u=>u.endsWith('/inventory')).length===1 && !calls.join().includes('Private')")
    assert js("q('.wt-view').scrollWidth<=q('.wt-view').clientWidth")
    js("q('.wt-switch button').click()")
    assert js("q('.wt-view').hidden")


def title_request(row, title):
    return json.dumps(dict(id=row["id"], revision=row["revision"], title=title)).encode()


def post(port, payload, path="/api/worktrees/title", **headers):
    con = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        con.request("POST", path, payload, {"Content-Type":"application/json", **headers})
        res = con.getresponse()
        return res.status, res.getheader("Cache-Control"), res.read()
    finally:
        con.close()


def test_phone_title_permissions(repos, request_card):
    row = worktree_api(request_card)["repos"][0]["trees"][0]
    raw = title_request(row, "Mobile")
    headers = {"Host":"viewer.example.ts.net:9443", "Tailscale-User-Login":"owner@example.test",
               "Origin":"https://viewer.example.ts.net:9443"}
    with serving(dashboard_http_fixture(server)) as upstream:
        cfg = mobile_relay.Config("owner@example.test", headers["Origin"], history_enabled=True,
                                  upstream_port=upstream, phone_policy_reviewed=True)
        enabled = False
        with serving(mobile_relay.make_server(cfg, store=Store(), test_port=0, can_send=lambda: enabled)) as port:
            target = "/view/worktrees/title"
            assert not json.loads(request(port,"/view/worktrees")[2])["can_edit"]
            assert post(port, raw, target, **headers)[0] == 403
            enabled = True
            assert json.loads(request(port,"/view/worktrees")[2])["can_edit"]
            assert post(port, raw, target)[0] == 403
            assert post(port, raw, "/view/peer/test/worktrees/title", **headers)[0] != 200
            def choose(action, **fields):
                code, _, body = post(port, json.dumps(dict(repos=action, **fields)), target, **headers)
                assert code == 200, (code, body)
                return json.loads(body)
            repository(repos[0], "added")
            item = choose("folders", query="added")["folders"][0]
            choose("add", key=item["key"], folder=item["folder"])
            choose("hide", key=item["key"])
            assert any(r.get("hidden") for r in choose("list")["rows"])
            choose("restore", key=item["key"])
            assert "added" in [r["name"] for r in json.loads(request(port, "/view/worktrees")[2])["repos"]]
            code, cache, body = post(port, raw, target, **headers)
            assert code == 200 and "no-store" in cache and json.loads(body)["title"] == "Mobile"
            assert post(port, raw, target, **headers)[0] == 409


def test_phone_translate_permissions(repos, request_card, monkeypatch):
    from dashboard import worktree_translation as wt
    route = wt.Route('local', 'fixture-model')
    monkeypatch.setattr(server, '_title_routes', lambda *args, **kwargs: [route])
    monkeypatch.setattr(wt, '_request', lambda route, lang, titles: ['訳した題'] * len(titles))
    row = worktree_api(request_card)["repos"][0]["trees"][0]
    server.RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    headers = {"Host":"viewer.example.ts.net:9443", "Tailscale-User-Login":"owner@example.test",
               "Origin":"https://viewer.example.ts.net:9443"}
    with serving(dashboard_http_fixture(server)) as upstream:
        cfg = mobile_relay.Config("owner@example.test", headers["Origin"], history_enabled=True,
                                  upstream_port=upstream, phone_policy_reviewed=True)
        enabled = False
        with serving(mobile_relay.make_server(cfg, store=Store(), test_port=0, can_send=lambda: enabled)) as port:
            def translate(fields):
                code, _, body = post(port, json.dumps(fields).encode(), "/view/worktrees/translate", **headers)
                return code, json.loads(body) if body else {}
            assert translate({"op": "state"}) == (200, {"version": 1, "selected": ""})
            assert translate({"op": "select", "id": route.key})[0] == 403
            assert post(port, title_request(row, "Mobile"), "/view/worktrees/title", **headers)[0] == 403
            enabled = True
            assert translate({"op": "select", "id": route.key}) == (200, {"selected": route.key})
            enabled = False
            assert translate({"op": "batch", "id": route.key, "translate": "ja",
                              "rows": [["id", "Plan review"]]}) == (200, ["訳した題"])


def test_edit_contract(repos, request_card, monkeypatch):
    row = worktree_api(request_card)["repos"][0]["trees"][0]
    raw = title_request(row, "  New title  ")
    with serving(dashboard_http_fixture(server)) as port:
        headers = {worktrees.HEADER:"1"}
        assert post(port, raw)[0] == 403
        assert post(port, raw, Origin="https://other.invalid", **headers)[0] == 403
        assert post(port, raw, "/api/worktrees/title?x=1", **headers)[0] != 200
        for bad in (raw[:-1]+b',"title":"a"}', raw[:-1]+b',"path":"a"}', b"x"*4097, b"\xff",
                    *(title_request(row, t) for t in (None, "\n", "\u202e", "\ud800", "a"*161))):
            assert post(port, bad, **headers)[0] == 400
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: post(port, raw, **headers), range(2)))
        assert sorted(r[0] for r in results) == [200,409]
        assert all("no-store" in r[1] for r in results)
        path = server.RUNTIME_DIR / "worktree-titles.json"
        assert path.stat().st_mode & 0o777 == 0o600 and str(repos[0]) not in path.read_text()
        data = worktree_api(request_card,row["id"])
        assert data["title"] == "New title" and data["auto_title"] == row["title"]
        monkeypatch.setattr(worktrees,"_key",b"reset")
        monkeypatch.setattr(worktrees,"_cache",{})
        saved = next(t for r in worktree_api(request_card)["repos"] for t in r["trees"] if t["source"]=="manual")
        assert saved["id"] != row["id"]
        assert post(port, raw, **headers)[0] == 404
        assert post(port,title_request(saved,""), **headers)[0] == 200
        assert worktree_api(request_card,saved["id"])["title"] == row["title"]
        monkeypatch.setenv("AGENTSTACK_SPAWN_ROOTS",str(repos[2]))
        assert post(port,title_request(saved,"Forbidden"), **headers)[0] == 404


def test_versions(repos, request_card, monkeypatch):
    root, main, feature = repos

    def get(branch):
        worktrees._cache.clear()
        return next(t for r in worktree_api(request_card)["repos"] if r["name"]=="launch"
                    for t in r["trees"] if t["branch"] == branch)

    def save(row):
        return worktrees.save(title_request(row,"Manual"), [root], None, server.RUNTIME_DIR)[0]

    row = get(None)
    assert save(row) == 200
    git(root/"detached","checkout","--detach",git(main,"rev-parse","HEAD").decode().strip())
    assert save(row) == 409
    assert get(None)["source"] != "manual"
    row = get("feat/test")
    assert save(row) == 200
    row = get("feat/test")
    commit(feature,"another")
    assert save(row) == 409
    row = get("feat/test")
    assert row["title_changed"] and row["title"] == "Manual"
    git(feature,"checkout","-qb","replacement")
    assert save(row) == 409
    row = get("replacement")
    assert row["source"] != "manual"
    git(main,"worktree","remove","--force",str(feature))
    assert save(row) in (404,409)


def test_storage_failures(repos, request_card, monkeypatch):
    row = worktree_api(request_card)["repos"][0]["trees"][0]
    path = server.RUNTIME_DIR / "worktree-titles.json"
    path.parent.mkdir(exist_ok=True)

    def rejected():
        assert worktrees.save(title_request(row,"Manual"),[repos[0]],None,server.RUNTIME_DIR)[0] == 503

    for raw in (b"{",b'{"entries":[],"version":1}',b"x"*(4*1024*1024+1)):
        path.write_bytes(raw)
        rejected()
        assert not worktree_api(request_card)["can_edit"] and path.read_bytes() == raw
    path.unlink()
    path.symlink_to(path.with_suffix(".missing"))
    rejected()
    path.unlink()
    with monkeypatch.context() as local:
        local.setattr(worktrees, "_MAX_ENTRIES", 0)
        rejected()
    monkeypatch.setattr(worktrees.os,"replace",lambda *args: (_ for _ in ()).throw(OSError()))
    rejected()
    assert not path.exists() and not list(path.parent.glob("tmp*"))


def test_edit_demo(demo_page):
    _, js, size, open_page = demo_page
    size(1440,900)
    open_worktrees(demo_page)
    mock_phone_catalog(js)
    js("""const el=s=>document.querySelector('.wt-'+s);
      const panel=OrreryWorktrees.mount({host:document.body,toolbar:document.body,phone:true,change:()=>{},avatarKey:()=>null});
      document.querySelector('#net').remove();panel.switchTo(true);new Promise(r=>setTimeout(()=>{el('pick').click();r(true)},80))""")
    backgrounds = []
    for mode in ('dark','light'):
        js("document.documentElement.dataset.colorTheme='"+mode+"'")
        backgrounds.append(js("getComputedStyle(el('detail')).backgroundColor"))
        assert js("el('view').scrollWidth<=el('view').clientWidth")
    assert backgrounds[0] != backgrounds[1]
    js("""el('title').click(); const input=el('input');
      input.value='<img src=x> New';input.setSelectionRange(2,5);
      const key=(key,opts)=>input.dispatchEvent(new KeyboardEvent('keydown',{key,bubbles:true,...opts}));
      key('Enter',{isComposing:true});key('Escape',{keyCode:229});window.dispatchEvent(new Event('resize'))""")
    assert js("input===el('input') && input.selectionStart===2 && input.selectionEnd===5")
    saved = ";new Promise(r=>setTimeout(()=>r(true),80))"
    js("key('Enter',{})"+saved)
    assert js("el('title').textContent==='<img src=x> New' && !el('title img')")
    js("el('title').click();el('input').value='';el('input').dispatchEvent(new KeyboardEvent('keydown',{key:'Enter'}))"+saved)
    assert js("el('title').textContent==='Search within a notebook'")
    js("el('title').click();el('input').dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}))")
    assert js("!el('input')")


@pytest.mark.parametrize("lose_reply", [True, False])
def test_phone_conflict_and_mask(phone, lose_reply):
    _, js, wait, _ = phone
    js("window.loseReply="+json.dumps(lose_reply))
    js("""OrreryMobileTerminal.close(); OrreryMobileGraph.show();
      const q=s=>document.querySelector('.wt-'+s);
      const original=window.fetch, submitted=[], sent=[];
      const row={id:'a'.repeat(32), title:'Secret work', revision:'b'.repeat(32), short:'Secret',
        branch:'task', merge:'Open',source:'manual',agents:[{name:'Example',revision:'generation',state:'work'}]};
      window.fetch=async (url,opts)=>{
        if(!url.startsWith('/view/worktrees'))return original(url,opts);
        if(url.endsWith('/title')){
          const v=JSON.parse(opts.body);submitted.push(v);
          if(submitted.length===1) {
            row.revision='d'.repeat(32);row.title='Another title';return new Response(null,{status:409});
          }
          row.title=v.title;row.revision='e'.repeat(32);
          if(window.loseReply) throw Error('Lost response');
          return Response.json(row);
        }
        if(url.includes('/detail'))return Response.json({revision:row.revision,agents:row.agents});
        if(url.endsWith('/peers'))return Response.json({v:2,repos:[],activities:[]});
        return Response.json({v:2,can_edit:true,repos:[{id:'r',name:'Atlas',trees:[row]}]});
      };
      window.OrreryDemo={on:true,mask:t=>t.replace(/Secret/g,'***')};
      document.documentElement.dataset.demo='on';
      document.querySelector('.wt-switch button:last-child').click()""")
    wait("!!q('pick')")
    js("q('pick').click()")
    wait("q('title')?.textContent==='Secret work'")
    js("q('title').click()")
    assert js("q('input').value==='Secret work'")
    js("""const editor=q('input'), save=()=>editor.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter'}));
       editor.value='Revised';save();save()""")
    wait("q('hint')?.textContent.includes('Another title')")
    assert js("q('input')===editor && editor.value==='Revised' && submitted.length===1")
    js("save()")
    wait("q('title')?.textContent==='Revised'")
    assert js("submitted.length===2 && submitted[1].revision==='d'.repeat(32)")
    js("""const host=document.createElement('div'), toolbar=document.createElement('div');
      document.body.append(host,toolbar);
      const local=OrreryWorktrees.mount({host,toolbar,phone:true,change:()=>{},avatarKey:()=>null,jump:name=>sent.push(name)});
      local.switchTo(true)""")
    wait("!!host.querySelector('.wt-pick')")
    js("host.querySelector('.wt-pick').click()")
    wait("!!host.querySelector('button.wt-agent,.wt-reader')")
    js("host.querySelector('button.wt-agent').click()")
    wait("sent.length===1")
    assert js("sent[0]") == "Example"


@pytest.mark.parametrize("orphan", [False, True])
def test_detached_relation(repos, request_card, monkeypatch, orphan):
    root, main, feature = repos
    if orphan:
        git(feature,"checkout","--orphan","independent")
        commit(feature,"root")
    git(feature,"checkout","--detach")
    run = subprocess.run
    walks = []

    def record(args, **opts):
        if "merge-base" in args and "--is-ancestor" not in args:
            walks.append(args)
        return run(args, **opts)

    monkeypatch.setattr(subprocess, "run", record)
    for _ in range(2):
        repo = next(r for r in worktree_api(request_card)["repos"] if r["name"]=="launch")
        tree = next(t for t in repo["trees"] if t["agents"])
        assert tree["branch"] is None and tree["related"] is not orphan
    assert len(walks) == 1


def test_editor_visibility(phone):
    _, js, wait, _ = phone
    js("""OrreryMobileTerminal.close(); OrreryMobileGraph.show();
      const q=s=>document.querySelector('.wt-'+s), original=window.fetch;
      const row={id:'a'.repeat(32),title:'Original',revision:'b'.repeat(32),short:'Job',
        branch:'task',merge:'Open',agents:[{name:'Example',state:'work'}]};
      window.writes=[];window.reads=0;window.peerReads=0;
      window.fetch=async (url,opts)=>{
        if(!url.startsWith('/view/worktrees'))return original(url,opts);
        if(url.endsWith('/peers')){peerReads++;return Response.json({v:2,repos:[],activities:[]});}
        if(url.includes('/detail'))return Response.json(row);
        if(url.endsWith('/title')){
          writes.push(JSON.parse(opts.body));
          if(writes.length===1){
            row.revision='c'.repeat(32);row.title='Another title';return new Response(null,{status:409});
          }
          row.title=writes[1].title;row.source='manual';row.revision='d'.repeat(32);
          return new Promise((resolve,reject)=>opts.signal.onabort=()=>reject(Error('Hidden')));
        }
        reads++;
        if(url.endsWith('/peers'))return Response.json({v:2,repos:[],activities:[]});
        return Response.json({v:2,can_edit:true,repos:[{id:'r',name:'Atlas',trees:[row]}]});
      };
      const hide=value=>{
        Object.defineProperty(document,'hidden',{configurable:true,value});
        document.dispatchEvent(new Event('visibilitychange'));
      };
      document.querySelector('.wt-switch button:last-child').click()""")
    wait("!!q('pick')")
    js("q('pick').click()")
    wait("!!q('title')")
    js("""q('title').click(); const field=q('input');
       field.value='Unsaved';field.setSelectionRange(1,4);hide(true);hide(false)""")
    assert js("field===q('input') && field.selectionEnd===4 && field.value==='Unsaved' && reads===1 && peerReads===1")
    js("""const write=()=>field.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter'}));write()""")
    wait("q('hint')?.textContent.includes('Another title')")
    js("hide(true);hide(false)")
    assert js("reads===2 && q('input')===field && q('hint').textContent.includes('Another title')")
    js("write();hide(true)")
    assert js("q('input')===field && reads===2 && peerReads===1 && writes[1].revision==='c'.repeat(32)")
    js("hide(false)")
    wait("q('title')?.textContent==='Unsaved'")
    assert js("reads===3 && writes.length===2")


@pytest.mark.parametrize("dims", [(1440,900),(390,844)])
def test_focus_fit(demo_page, dims):
    _, js, size, _ = demo_page
    size(*dims)
    open_worktrees(demo_page)
    assert js("!document.querySelector('.wt-current,.wt-repo h3')")
    assert js("document.querySelector('.wh-filter').selectedOptions[0].text==='All repos'")
    assert js("document.querySelector('.wt-view').scrollWidth<=innerWidth")
    assert js("document.querySelector('.wh-header').getBoundingClientRect().top<innerHeight")


def test_jump_returns_exact_roster_identity(demo_page):
    _, js, _, _ = demo_page
    open_worktrees(demo_page)
    # The standalone demo build deliberately disables real jumps. Exercise the
    # same shared component with a synthetic roster and no remote service.
    js("""const host=document.createElement('div'), bar=document.createElement('div'), output=[];
      document.body.append(host,bar);
      const oldFetch=window.fetch;
      window.fetch=async()=>Response.json({v:2,revision:'1',repos:[],activities:[]});
      const view=OrreryWorktrees.mount({host,toolbar:bar,phone:true,change:()=>{},avatarKey:()=>null,
        jump:(name,_,machine,generation)=>output.push([name,machine,generation])});
      const applyRoster=g=>view.roster(['','peer-a'].map(machine=>({name:'TestBell',machine,state:'work',role:'Review'})),g);
      view.switchTo(true);applyRoster(41);host.querySelectorAll('button.wt-who')[0].click();
      applyRoster(42);host.querySelectorAll('button.wt-who')[1].click();
      view.dispose();window.fetch=oldFetch""")
    assert js("output") == [["TestBell", "", 41], ["TestBell", "peer-a", 42]]


def test_active_title_priority_and_revision(repos, request_card, monkeypatch):
    root, main, feature = repos
    instruction = {"ts": 20, "subject": "#123 Review notes", "body": "Never project this", "sender": "Not a title"}
    agent = dict(name="TestBell", act_state="work", session_action_revision="r",
                 parent_agent="Lead", annot={"role_updated_at": 10}, role="Starting task", cwd=str(feature), instruction=instruction)
    monkeypatch.setattr(server, "_worktree_agents", lambda: [agent])
    monkeypatch.setattr(worktrees, "_cache", {})
    headers = {worktrees.HEADER: "1"}

    def read(suffix=""):
        status, _, body = request_card("/api/worktrees"+suffix, headers=list(headers.items()))
        assert status == 200 and b"Never project" not in body and b"Not a title" not in body
        return json.loads(body)

    def check(source, title):
        tree = next(t for r in read()["repos"] for t in r["trees"])
        assert (tree["source"], tree["title"]) == (source, title)
        return tree

    git(main, "remote", "set-url", "origin", "https://github.com/example/project.git")
    git(feature, "commit", "--allow-empty", "-m", "Follow-up")
    tree = check("commit", "private subject")
    assert tree["updated"] == int(git(feature, "log", "-1", "--format=%ct"))
    agent["annot"]["role_updated_at"] = tree["updated"] + 1
    assert check("commit", "private subject")["agents"][0]["prefer_role"]
    agent["annot"]["role_updated_at"] = 10
    head = git(feature, "rev-parse", "HEAD").decode().strip()
    snapshot = ({head: [("OPEN", "Pull request")]}, True)
    monkeypatch.setattr(worktrees.prs, "lookup", lambda key: snapshot)
    tree = check("pr", "Pull request")
    with serving(dashboard_http_fixture(server)) as port:
        assert post(port, title_request(tree, "Chosen title"), **headers)[0] == 200
    agent["annot"]["role_updated_at"] = tree["updated"] + 1
    assert "prefer_role" not in check("manual", "Chosen title")["agents"][0]
    agent["annot"]["role_updated_at"] = 10
    snapshot[0][head] = [("CLOSED", "Old job")]
    check("mail", "Review notes")
    agent["cwd"] = str(main)
    check("mail", "Review notes")
    revision = read()["revision"]
    instruction["subject"] = "New instruction"
    assert read("/revision")["revision"] != revision
    check("mail", "New instruction")
    agent["annot"]["role_updated_at"] = 21
    check("role", "Starting task")
    agent["annot"].clear()
    agent["parent_agent"] = ""
    check("role", "Starting task")
    agent["parent_agent"] = "Lead"
    for prefix in ("Re:", "了解", "完了", "受領", "共有", "公開可", "要修正"):
        instruction["subject"] = "#123 " + prefix + " Review notes"
        check("role", "Starting task")
    instruction["subject"] = " "
    check("role", "Starting task")
    agent["role"] = ""
    check("name", "TestBell")
    instruction["subject"] = "Outside"
    agent["cwd"] = str(root.parent/"outside")
    assert read()["unassigned"][0]["subject"] == "Outside"
    git(main, "switch", "-qc", "feat/new-topic")
    git(main, "update-ref", "-d", "refs/remotes/origin/main")
    git(main, "branch", "-D", "main")
    agent["cwd"] = str(main)
    check("branch", "New topic")


def test_repo_picker(repos, monkeypatch):
    root, main, _ = repos
    (root/"nested").mkdir()
    repository(root/"nested", "launch")
    before = repository(root, "project")
    (root/"escape").mkdir()
    (root/"escape"/".git").write_text("gitdir: "+str(root.parent/"outside"))
    monkeypatch.setattr(server, "_load_peer_snapshot_config", lambda: None)
    monkeypatch.setattr(server, "_worktree_history", lambda deadline: [])
    headers = {worktrees.HEADER: "1"}
    with serving(dashboard_http_fixture(server)) as port:
        def pick(action, **kw):
            status, _, raw = post(port, json.dumps(dict(repos=action, **kw)), **headers)
            assert status == 200, (status, raw)
            return json.loads(raw)

        def listing():
            con = http.client.HTTPConnection("127.0.0.1", port)
            try:
                con.request("GET", "/api/worktrees", headers=headers)
                return json.loads(con.getresponse().read())
            finally:
                con.close()

        assert post(port, '{"repos":"list"}')[0] == 403
        folders = {f["name"]:f for f in pick("folders")["folders"]}
        assert main.name in folders and not {"one branch", "detached"}.intersection(folders)
        assert pick("folders", query="detached")["folders"][0]["key"] == folders[main.name]["key"]
        assert folders["escape"]["reason"] == "outside" and str(root.parent) not in json.dumps(folders)
        assert folders["nested"]["reason"] == "folder"
        for name in ("project", "nested"):
            entry = folders[name] if name == "project" else pick("folders", folder=folders[name]["folder"])["folders"][0]
            added = pick("add", key=entry["key"], folder=entry["folder"])
            assert any(r["id"] == added["id"] for r in listing()["repos"])
        assert sum(r["name"] == "launch" for r in listing()["repos"]) == 2
        pick("hide", key=entry["key"])
        assert sum(r["name"] == "launch" for r in listing()["repos"]) == 1
        assert any(r.get("hidden") for r in pick("list")["rows"])
        pick("restore", key=entry["key"])
        assert sum(r["name"] == "launch" for r in listing()["repos"]) == 2
        for row in pick("list")["rows"]:
            pick("hide", key=row["key"])
        result = listing()
        assert not result["repos"] and result["unassigned"]
        assert all(r["hidden"] for r in pick("list")["rows"])
        pick("restore", key=folders["project"]["key"])
        assert [r["name"] for r in listing()["repos"]] == [before.name]


def test_repo_picker_multiple_roots(world, monkeypatch):
    root = world[0]
    vault = root.parent/"vault"
    outside = repository(root.parent, "outside")
    git(outside, "worktree", "add", "--detach", str(vault))
    repository(vault, "notes")
    repository(root, "video-kit")
    (root/"nested").mkdir()
    monkeypatch.setenv("AGENTSTACK_SPAWN_ROOTS", f"{vault}:{root}")
    monkeypatch.setattr(server, "RUNTIME_DIR", root.parent/"runtime")
    monkeypatch.setattr(server, "_load_peer_snapshot_config", lambda: None)
    monkeypatch.setattr(server, "_worktree_agents", lambda: [])
    monkeypatch.setattr(server, "_worktree_history", lambda deadline: [])
    with serving(dashboard_http_fixture(server)) as port:
        def pick(action, **fields):
            status, _, raw = post(port, json.dumps(dict(repos=action, **fields)), **{worktrees.HEADER:"1"})
            assert status == 200 and str(outside).encode() not in raw
            return json.loads(raw)
        rows = {r["name"]: r for r in pick("folders")["folders"]}
        assert rows["vault"]["reason"] == "outside" and not rows["vault"]["key"]
        assert rows["nested"]["reason"] == "folder" and rows["notes"]["key"]
        item, = pick("folders", query="VIDEO-kit")["folders"]
        assert item == rows["video-kit"]
        pick("add", key=item["key"], folder=item["folder"])
        assert [r["name"] for r in pick("list")["rows"]] == ["video-kit"]


def test_repo_picker_capacity(world, monkeypatch):
    root = world[0]
    monkeypatch.setattr(server, "RUNTIME_DIR", root.parent/"runtime")
    monkeypatch.setattr(server, "_load_peer_snapshot_config", lambda: None)
    monkeypatch.setattr(server, "_worktree_agents", lambda: [])
    paths = []
    monkeypatch.setattr(server, "_worktree_history", lambda deadline: paths)
    with serving(dashboard_http_fixture(server)) as port:
        def select(action, **fields):
            return post(port, json.dumps(dict(repos=action, **fields)), **{worktrees.HEADER:"1"})
        assert json.loads(select("list")[2])["rows"] == []
        paths.extend(str(repository(root, f"project-{i}")) for i in range(12))
        extra = repository(root, "extra")
        folder = worktrees._tag(root)+worktrees._tag(extra)
        key = worktrees._tag(extra/".git")
        assert select("add", folder=folder, key=key)[0] == 409
        first = json.loads(select("list")[2])["rows"][0]
        assert select("hide", key=first["key"])[0] == 200
        assert select("add", folder=folder, key=key)[0] == 200
        paths.insert(0, str(repository(root, "new-auto")))
        rows = json.loads(select("list")[2])["rows"]
        assert len([r for r in rows if not r.get("hidden")]) == 12
        assert any(r["key"] == key and r["manual"] for r in rows)
        assert select("restore", key=first["key"])[0] == 409
        assert select("list", machine="offline")[0] != 200


def test_repo_picker_phone_mask_and_back(phone):
    _, js, wait, _ = phone
    js("""OrreryMobileTerminal.close(); OrreryMobileGraph.show();
      const q=s=>document.querySelector(s), orig=window.fetch;
      const item={key:"a".repeat(32),id:"r",name:"Secret",folder:"b".repeat(32)};
      window.folderQueries=[];
      window.fetch=async (url,opts)=>{
        if(!url.startsWith('/view/worktrees'))return orig(url,opts);
        if(url.endsWith('/title')){
          const action=JSON.parse(opts.body).repos;
          if(action==='hide')item.hidden=true;
          if(action==='restore')item.hidden=false;
          if(action==='folders'){
            const {query,offset}=JSON.parse(opts.body);
            folderQueries.push(query);
            const extra={...item,name:'Extra',key:'c'.repeat(32)};
            const catalog=[item,...Array.from({length:47},(_,i)=>({...extra,name:'Folder '+i})),extra];
            const filtered=query?catalog.filter(f=>f.name.toLowerCase().includes(query.toLowerCase())):catalog;
            return Response.json({more:offset+48<filtered.length,folders:filtered.slice(offset,offset+48)});
          }
          return Response.json({rows:[item]});
        }
        return Response.json({v:2,can_edit:true,revision:"1",repos:[],activities:[]});
      };
      window.OrreryDemo={on:true,mask:t=>t.replace(/Secret/g,'***')};
      document.documentElement.dataset.demo='on';
      q('.wt-switch button:last-child').click()""")
    wait("!!q('.wh-filter[aria-haspopup]')")
    js("q('.wh-filter').click()")
    wait("!!q('.wr-menu button[title^=Hide]')")
    js("q('.wr-menu button[title^=Hide]').click()")
    wait("!!q('.wr-menu button[title^=Restore]')")
    js("q('.wr-notice button').click()")
    wait("!!q('.wr-menu button[title^=Hide]')")
    js("q('.wr-add').click()")
    wait("!!q('.wr-items button[title^=Add]')")
    js("q('.wr-search input').value='Secret';q('.wr-search input').oninput()")
    wait("q('.wr-items button[title^=Already]') && !q('.wr-items button[title^=Add]')")
    js("q('.wr-search input').value='Extra';q('.wr-search input').oninput()")
    wait("!!q('.wr-items button[title=\"Add Extra\"]')")
    assert js("folderQueries.includes('Secret') && folderQueries.includes('Extra') && !q('.wr-more')")
    js("q('.wr-search input').value='';q('.wr-search input').oninput()")
    wait("q('.wr-items .wr-more') && document.querySelectorAll('.wr-items .wr-row').length===48")
    assert js("!q('.wr-tabs') && q('.wr-items button[title^=Already]').disabled && !!q('.wr-search svg')")
    wait("Math.abs(q('.wr-menu').getBoundingClientRect().top-q('.wh-filter').getBoundingClientRect().bottom-6)<1")
    assert js("q('.wr-menu').scrollWidth<=innerWidth")
    js("history.back()")
    wait("!!q('.wr-add')")
    js("history.back()")
    wait("!q('.wr-menu')")
