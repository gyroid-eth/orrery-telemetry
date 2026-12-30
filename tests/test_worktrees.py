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

    def read(suffix=""):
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
    path = "/api/worktrees" + ("/detail?id=" + uid if uid else "")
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
        code, _, data = request_card("/api/worktrees", headers=[(worktrees.HEADER, "1")])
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


def test_missing_progress_and_pr_evidence(demo_page):
    _, js, _, open_page = demo_page
    open_page("view=net")
    # Complete PR lookup with no matching PR. Only the first tip is in base history.
    rows = [dict(worktrees.prs.classify(({}, True), "a"*40, ancestor)[0],
                 id=job, branch=job, title=job, agents=[dict(name=job, state="wait")])
            for job, ancestor in (("Guide", True), ("Search", False))]
    assert all(row["no_pr"] for row in rows)
    js("const jobs="+json.dumps(rows)+""";
      const field=s=>document.querySelector('.wt-'+s);
      OrreryDemoWorktrees.list=()=>({repos:[{name:'Example',id:'r',base:'main',trees:jobs}]});
      OrreryDemoWorktrees.detail=q=>jobs.find(t=>t.id===q.get('id'));
      document.querySelector('.wt-switch button:last-child').click()""")
    assert js("field('meta').textContent.includes('Merged') && !field('proof').textContent")
    assert js("document.querySelectorAll('.wt-lane').length===1")
    js("field('lane').click()")
    assert js("field('meta').textContent.includes('Merge unknown')")
    assert js("field('proof').textContent") == "No PR found."
    assert js("field('lane').getAttribute('aria-pressed')==='true' && !/undefined|NaN/.test(field('view').outerHTML)")
    js("field('pick').click()")
    assert js("field('title').textContent==='Guide' && !field('proof').textContent")


def test_active_on_base_and_stale_patch_evidence(demo_page):
    _, js, _, open_page = demo_page
    open_page("view=net")
    js("""const job={id:'main',title:'Current',branch:'main',is_base:true,merge:'Merged',dirty:null,
        agents:[{name:'Example',state:'work'}]}, q=s=>document.querySelector(s);
      OrreryDemoWorktrees.list=()=>({repos:[{name:'Sample',id:'r',base:'main',trees:[job]}],
        unassigned:[{name:'Unknown',role:'Reading',state:'work'}]});
      OrreryDemoWorktrees.detail=()=>({...job,dirty:true,equivalent:0,distinct:5});
      q('.wt-switch button:last-child').click()""")
    assert js("q('.wt-lane').title==='Current' && q('.wt-proof').textContent==='Earlier version merged. Local edits.'")
    assert js("q('.wt-view').textContent.includes('Reading') && !q('.wt-meta').textContent.includes('Merged')")


@pytest.mark.parametrize("reader", [False, True])
def test_phone_reader(repos, reader):
    with serving(dashboard_http_fixture(server)) as upstream:
        cfg = mobile_relay.Config("owner@example.test","https://viewer.example.ts.net:9443",
                                  upstream_port=upstream, history_enabled=reader, phone_policy_reviewed=True)
        with serving(mobile_relay.make_server(cfg, store=Store(), test_port=0)) as port:
            url = "/view/worktrees"
            assert request(port,url,headers={})[0] == 403
            code, headers, body = request(port,url)
            if not reader:
                assert code == 403
                return
            assert code == 200 and headers["Cache-Control"] == "no-store"
            assert str(repos[0]).encode() not in body
            uid = json.loads(body)["repos"][0]["trees"][0]["id"]
            assert request(port,url+"/detail?id="+uid)[0] == 200
            assert request(port,url+"/detail?id=/tmp")[0] == 400


def test_network_overlay(demo_page):
    _, js, _, open_page = demo_page
    open_page("embed=1&view=worktrees")
    assert js("!!document.querySelector('body>header').offsetHeight && document.querySelector('.wt-view').hidden")
    js("""const frame=document.createElement('iframe'), events=[];
       frame.width=900;frame.height=640;
       window.addEventListener('message', e=>{
         if(e.source===frame.contentWindow && e.origin===location.origin)events.push(e.data.type);
       });
       const inside=sel=>frame.contentDocument.querySelector(sel);
       const send=data=>new Promise(resolve=>{
         frame.contentWindow.addEventListener('message',()=>resolve(true),{once:true});
         frame.contentWindow.postMessage(data,location.origin);
       });
       const load=view=>new Promise(resolve=>{
         frame.onload=()=>resolve(true);
         frame.src='index.html?embed=1&view='+view;
         document.body.append(frame);
       });
       load('worktrees')""")
    assert js("!!inside('.wt-pick') && !inside('.wt-view').hidden && !inside('body>header').offsetHeight")
    assert js("inside('#net').offsetHeight===frame.contentWindow.innerHeight")
    assert js("inside('.wt-face').offsetWidth===34 && inside('.wt-face > .badge').getBoundingClientRect().width===15")
    js("send({type:'orrery-color-theme',version:1,preference:'light',resolved:'light'})")
    assert js("inside('html').dataset.colorTheme==='light'")
    assert js("['agentstack-theme-axis-ready','orrery-color-theme-ready'].every(t=>events.includes(t))")
    js("""const wrong={type:'net-resume',view:'net'};
       for(const [source,origin] of [[window,'https://other.invalid'],[frame.contentWindow,location.origin]])
         frame.contentWindow.dispatchEvent(new MessageEvent('message',{data:wrong,source,origin}))""")
    assert js("!inside('.wt-view').hidden")
    js("send({type:'net-pause'})")
    assert js("!inside('.wt-pick')")
    assert js("inside('#net').dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true,cancelable:true}))")
    js("send({type:'net-resume',view:'net'})")
    assert js("inside('.wt-view').hidden && !!inside('body>header').offsetHeight && !inside('body.net-paused')")
    js("""inside('#edrawer').classList.add('on');
       inside('#net').dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true,cancelable:true}))""")
    assert js("!inside('#edrawer').classList.contains('on')")
    js("send({type:'net-resume',view:'worktrees'})")
    assert js("!inside('.wt-view').hidden && !inside('body>header').offsetHeight && !!inside('body.net-paused')")
    js("""const search=inside('.wt-search');search.focus();search.value='test';
       const escape=opts=>search.dispatchEvent(new KeyboardEvent('keydown',{bubbles:true,cancelable:true,...opts}))""")
    assert js("frame.contentDocument.activeElement===search")
    assert js("escape({key:'Escape',isComposing:true})")
    assert js("escape({key:'Escape',keyCode:229})")
    assert js("!escape({key:'Escape'}) && !escape({keyCode:27}) && search.value==='test'")
    # A round trip on the same channel drains both close messages.
    js("""new Promise(resolve=>{
       const done=e=>{
         if(e.source===frame.contentWindow&&e.data.type==='orrery-color-theme-result'){
           removeEventListener('message',done);resolve(true);
         }
       };
       addEventListener('message',done);
       send({type:'orrery-color-theme',version:1,preference:'dark',resolved:'dark'});
    })""")
    assert js("!inside('html').hasAttribute('data-color-theme')")
    assert js("events.filter(t=>t==='orrery-network-close').length") == 2
    js("load('net')")
    assert js("inside('.wt-view').hidden && !!inside('body>header').offsetHeight")


def test_desktop_idle_faces(demo_page):
    _, js, size, open_page = demo_page
    size(1440, 900)
    open_page("view=net")
    js("""window.OrreryDemoWorktrees.list=()=>({repos:[{name:'Example',id:'abc',base:'main',
        trees:Array.from({length:15},(_,i)=>({id:String(i),head:'abc',branch:'branch-'+i,
          title:'Job '+i+'!',short:'Job',merge:i===1||i===12?'Merged':'Open',
          agents:i<12?[{name:'Idle'+i,state:'wait',harness_kind:['codex','claude','dsh','agy','hermes'][i%5]}]:[]}))}]});
        document.querySelector('.wt-switch button:last-child').click()""")
    assert js("document.querySelectorAll('.wt-graph .wt-face').length") == 3
    assert js("document.querySelector('.wt-more').textContent") == "Show all 12"
    assert js("document.querySelectorAll('.wt-graph > svg > circle').length") == 4
    js("document.querySelector('.wt-more').click()")
    assert js("document.querySelectorAll('.wt-section:first-of-type .wt-pick').length") == 11
    assert js("document.querySelectorAll('.wt-graph .wt-face').length") == 4
    assert js("Array.from(document.querySelectorAll('.wt-section h4'),n=>n.textContent)") == ["With agents · 12","Merged · 1"]
    assert js("document.querySelector('.wt-section:last-child').textContent.includes('Other worktrees · 2')")
    js("document.querySelector('.wt-section:last-child button').click()")
    assert js("document.querySelectorAll('.wt-section:last-child .wt-pick').length") == 2
    js("const field=document.querySelector('.wt-search');field.value='Idle1 ';field.dispatchEvent(new Event('input'))")
    assert js("document.querySelector('.wt-repo h3 small').textContent") == "3"
    js("field.value='Job 0'; field.dispatchEvent(new Event('input'))")
    assert js("document.querySelectorAll('.wt-lane').length===1")
    js("field.value='Job 1!';field.dispatchEvent(new Event('input'))")
    assert js("!document.querySelector('.wt-graph') && !!document.querySelector('.wt-detail')")
    js("field.value='Job 12';field.dispatchEvent(new Event('input'))")
    assert js("!document.querySelector('.wt-graph') && !document.querySelector('.wt-agent')")


@pytest.mark.parametrize("phone", [(390,844)], indirect=True)
def test_phone_idle_faces(phone):
    _, js, wait, _ = phone
    js("""OrreryMobileTerminal.close(); OrreryMobileGraph.show();
      const originalFetch=window.fetch;
      window.fetch=(url,opts)=>{
        if(url.startsWith('/view/worktrees/detail'))return Promise.resolve(Response.json({}));
        if(url!=='/view/worktrees')return originalFetch(url,opts);
        const trees=Array.from({length:15},(_,i)=>({id:String(i),head:'abc',branch:i?'branch-'+i:null,
          updated:i,ahead:2,behind:1,related:false,agents:i<4?[{name:'Idle'+i,state:'wait',harness_kind:'codex'}]:[]}));
        return Promise.resolve(Response.json({repos:[{name:'Example',id:'abc',base:'main',trees}]}));
      };
      document.querySelector('.wt-switch button:last-child').click()""")
    wait("!!document.querySelector('.wt-pick')")
    assert js("document.querySelectorAll('.wt-graph .wt-face').length") == 2
    assert js("!document.querySelector('.wt-view').textContent.includes('Detached')")
    assert js("document.querySelector('.wt-more').textContent") == "Show all 4"
    assert js("!document.querySelector('button.wt-title') && document.querySelector('.wt-title').textContent==='Untitled'")
    js("document.querySelector('.wt-more').click()")
    assert js("document.querySelectorAll('.wt-pick').length") == 3
    assert js("document.querySelectorAll('.wt-lane').length") == 3
    assert js("[...document.querySelectorAll('.wt-view,.wt-graph,.wt-pick')].every(e=>e.scrollWidth<=e.clientWidth)")


@pytest.mark.parametrize("phone", [(390,844),(1024,768)], indirect=True)
def test_large_graph(phone):
    _, js, wait, _ = phone
    js("""OrreryMobileTerminal.close(); OrreryMobileGraph.show();
      const orig=window.fetch;window.detailReads=0;
      window.fetch=(url,opts)=>{
        if(!String(url).startsWith('/view/worktrees'))return orig(url,opts);
        window.lastSignal=opts.signal;
        const trees=Array.from({length:616},(_,i)=>({id:String(i).padStart(32,'0'),
          title:'PrivateTitle'+i,short:'Combined work',merge:'Merge unknown',folder:'PrivateFolder',head:'secret',branch:'PrivateBranch'+i+'x'.repeat(100),
          ahead:[9,0,null][i%3],behind:3,
          agents:[{name:'PrivateAgent'+i,role:'PrivateRole',state:['ask','work','wait'][i%3],harness_kind:'codex',revision:'first'}]}));
        trees[615].agents.push({name:'PrivateGuest',revision:'guest',state:'work',harness_kind:'hermes',provider:'google'},
          {name:'PrivateThird',revision:'third',state:'wait',harness_kind:'hermes'},
          {name:'PrivateFourth',revision:'fourth',state:'wait',harness_kind:'codex'});
        if(url.includes('/detail')){
          window.detailReads++;
          return Promise.resolve(Response.json({ahead:9,behind:3,equivalent:7,distinct:1,dirty:true,...window.counts,
            agents:[{name:'PrivateAgent615',revision:window.replacement?'second':'first'},...trees[615].agents.slice(1)]}));
        }
        return Promise.resolve(Response.json({repos:[{name:'PrivateRepo',id:'abc',base:'PrivateBase',trees}]}));
      };
      document.querySelector('.wt-switch button:last-child').click()""")
    wait("!!document.querySelector('.wt-pick')")
    backgrounds = []
    for mode in ('dark','light'):
        js("if (document.documentElement.dataset.colorTheme!=='"+mode+"')document.getElementById('mobile-theme').click()")
        backgrounds.append(js("getComputedStyle(document.querySelector('.wt-detail')).backgroundColor"))
        assert js("document.querySelector('.wt-view').scrollWidth<=document.querySelector('.wt-view').clientWidth")
    assert backgrounds[0] != backgrounds[1]
    n = 3 if js("document.querySelector('.wt-list').clientWidth") < 730 else 4
    assert js("document.querySelectorAll('.wt-lane').length") == n
    assert js("""[...document.querySelectorAll('.wt-lane')].every((btn,i)=>{
      const label=btn.querySelector('.wt-short'), face=btn.querySelector('.wt-face').getBoundingClientRect();
      const dots=document.querySelectorAll('.wt-graph>svg>g')[i].querySelectorAll('circle');
      return label.scrollWidth<=label.clientWidth &&
        Math.abs(label.getBoundingClientRect().left-dots[0].getBoundingClientRect().left-4.2)<1 &&
        Math.abs(face.left-dots[dots.length-1].getBoundingClientRect().left-4.2-28)<1;
    })""")
    assert js("Array.from(document.querySelectorAll('.wt-graph > svg[aria-hidden=true] g'),g=>g.querySelectorAll('circle').length)") == [4,3,2,2][:n]
    assert js("Array.from(document.querySelectorAll('.wt-section .wt-state'),s=>s.textContent).slice(0,3)") == ["Needs you","Working","Idle"]
    js("document.querySelector('.wt-more').click()")
    assert js("document.querySelectorAll('.wt-pick').length") == 615
    js("""const input=document.querySelector('.wt-search');
       input.value='PrivateAgent615';input.dispatchEvent(new Event('input'))""")
    wait("document.querySelector('.wt-detail')?.textContent.includes('Checked 8 of 9 commits.')")
    assert js("document.querySelectorAll('.wt-agent .wt-face').length===4 && document.querySelector('.wt-proof').textContent.includes('7 of 8 changes match PrivateBase.')")
    assert js("document.querySelector('.wt-agent .wt-work .provider-logo').dataset.provider") == "google"
    assert js("document.querySelector('.wt-agent .wt-face').offsetWidth") == (30 if n == 3 else 34)
    assert js("document.querySelector('.wt-agent .wt-face .badge').getBoundingClientRect().width") == (13 if n == 3 else 15)
    js("input.value='';input.dispatchEvent(new Event('input'))")
    assert js("document.querySelector('.wt-lane[aria-pressed=true]').title==='PrivateTitle615'")
    assert js("document.querySelectorAll('.wt-lane[aria-pressed=true] .wt-face').length") == (2 if n == 3 else 3)
    assert js("document.querySelector('.wt-extra').textContent") == ("+2" if n == 3 else "+1")
    js("input.value='PrivateAgent615';input.dispatchEvent(new Event('input'))")
    assert js("document.querySelector('.wt-view').scrollWidth<=document.querySelector('.wt-view').clientWidth")
    js("""window.OrreryDemo={on:true,mask:t=>t.replace(/Private|secret/g,'***')};
          document.documentElement.dataset.demo='on'""")
    # Portrait requests keep the local registration name, never a peer URL.
    wait("""(()=>{const copy=document.querySelector('.wt-view').cloneNode(true);
       for(const img of copy.querySelectorAll('.wt-face > img:not(.badge)')){
         if(!img.getAttribute('src').startsWith('/view/portrait?'))return false;
         img.removeAttribute('src');
       }
       return !/Private|secret/.test(copy.outerHTML);
    })()""")
    js("input.value='Agent615';input.dispatchEvent(new Event('input'))")
    assert js("document.querySelectorAll('.wt-pick').length") == 0
    js("document.documentElement.dataset.demo='off'")
    wait("document.querySelector('.wt-agent')?.textContent.includes('PrivateAgent615')")
    assert js("window.detailReads") == 2
    js("window.replacement=true;document.querySelector('.wt-agent').click()")
    wait("document.querySelector('.wt-note').textContent==='Agent unavailable'")
    assert js("window.detailReads") == 3
    assert js("!document.querySelector('#terminal-sheet').open")
    assert js("!!document.querySelector('.wt-agent')")
    js("document.querySelector('.wt-switch button').click()")
    assert js("document.querySelector('.wt-view').hidden && lastSignal.aborted")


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
            code, cache, body = post(port, raw, target, **headers)
            assert code == 200 and "no-store" in cache and json.loads(body)["title"] == "Mobile"
            assert post(port, raw, target, **headers)[0] == 409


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
    open_page("view=net")
    js("""const el=s=>document.querySelector('.wt-'+s);
      const oldTimer=window.setTimeout;
      window.setTimeout=(f,t,...args)=>t===16000?(window.updateView=f,0):oldTimer(f,t,...args);
      document.querySelector('.wt-switch button:last-child').click()""")
    backgrounds = []
    for mode in ('dark','light'):
        js("AgentStackColorTheme.apply({preference:'"+mode+"',resolved:'"+mode+"'})")
        backgrounds.append(js("getComputedStyle(el('detail')).backgroundColor"))
        assert js("el('view').scrollWidth<=el('view').clientWidth")
    assert backgrounds[0] != backgrounds[1]
    js("""el('title').click(); const input=el('input');
      input.value='<img src=x> New';input.setSelectionRange(2,5);
      const key=(key,opts)=>input.dispatchEvent(new KeyboardEvent('keydown',{key,bubbles:true,...opts}));
      key('Enter',{isComposing:true});key('Escape',{keyCode:229});updateView()""")
    assert js("input===el('input') && input.selectionStart===2 && input.selectionEnd===5")
    js("key('Enter',{})")
    assert js("el('title').textContent==='<img src=x> New' && !el('title img')")
    js("el('title').click();el('input').value='';el('input').dispatchEvent(new KeyboardEvent('keydown',{key:'Enter'}))")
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
        return Response.json({can_edit:true,repos:[{id:'r',name:'Atlas',trees:[row]}]});
      };
      window.OrreryDemo={on:true,mask:t=>t.replace(/Secret/g,'***')};
      document.documentElement.dataset.demo='on';
      document.querySelector('.wt-switch button:last-child').click()""")
    wait("q('title')?.textContent==='*** work'")
    js("q('title').click()")
    assert js("q('input').value==='' && !q('view').outerHTML.includes('Secret')")
    js("""const editor=q('input'), save=()=>editor.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter'}));
       save();editor.value='Revised';save();save()""")
    wait("q('hint')?.textContent.includes('Another title')")
    assert js("q('input')===editor && editor.value==='Revised' && submitted.length===1")
    js("save()")
    wait("q('title')?.textContent==='Revised'")
    assert js("submitted.length===2 && submitted[1].revision==='d'.repeat(32)")
    js("""const host=document.createElement('div'), toolbar=document.createElement('div');
      document.body.append(host,toolbar);
      const local=OrreryWorktrees.mount({host,toolbar,phone:true,change:()=>{},avatarKey:()=>null,jump:name=>sent.push(name)});
      local.switchTo(true)""")
    wait("!!host.querySelector('.wt-agent')")
    js("host.querySelector('.wt-agent').click()")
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
        if(url.endsWith('/peers')){peerReads++;return Response.json({v:1,repos:[],activities:[]});}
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
        return Response.json({can_edit:true,repos:[{id:'r',name:'Atlas',trees:[row]}]});
      };
      const hide=value=>{
        Object.defineProperty(document,'hidden',{configurable:true,value});
        document.dispatchEvent(new Event('visibilitychange'));
      };
      document.querySelector('.wt-switch button:last-child').click()""")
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
    client, js, size, open_page = demo_page
    size(*dims)
    open_page("view=net")
    js("""const panel=s=>document.querySelector('.wt-'+s), demo=OrreryDemoWorktrees;
      const list=demo.list(), repo=list.repos[0], agents=repo.trees.flatMap(t=>t.agents);
      const person=i=>({...agents[i%agents.length],state:i?'wait':'work'});
      repo.trees=[...Array(8)].map((_,i)=>({id:String(i),head:'abc',branch:'feat/sample-branch',
        title:['Support per-launch Full access for standalone New agent requests','Show local worktree activity and on-demand Git details alongside Orbit',
          'Route local phone ink through the admitted preview relay','Improve the opening view'][i] || 'Layout',
        short:['Full access','Worktrees view','Combined work'][i],merge:i<3?'Merge unknown':i<6?'Merged':'Closed',
        agents:i===0?[person(0),person(1)]:i<3?[person(i)]:[]}));
      demo.list=()=>list;
      demo.detail=()=>({ahead:9,behind:20,equivalent:9,distinct:0});
      document.querySelector('.wt-switch button:last-child').click()""")
    for mode in ('dark','light'):
        js("AgentStackColorTheme.apply({preference:'"+mode+"',resolved:'"+mode+"'})")
        assert js("panel('view').scrollWidth<=panel('view').clientWidth")
        assert js("[...document.querySelectorAll('.wt-short')].every(e=>e.scrollWidth<=e.clientWidth)")
    assert js("panel('stack').children.length===2")
    assert js("panel('proof').nextElementSibling.className==='wt-meta'")
    assert js("panel('merged').textContent==='✓ Merged'")
    assert js("panel('info').textContent==='Idle · Merge unknown'")
    if dims[0]==1440:
        assert js("panel('title').offsetHeight<30")
        assert js("panel('repo').lastElementChild.getBoundingClientRect().bottom<=panel('view').getBoundingClientRect().bottom")
