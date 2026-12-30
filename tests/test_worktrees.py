"""Private Git repos, dashboard and mobile relay on ephemeral loopback ports."""
import json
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
        walks = [cmd for cmd in commands if "--left-right" in cmd]
        assert len(walks) == 2  # feature and detached, no repeat for warm list or main
        uid = trees[0]["id"]
        assert re.fullmatch("[a-f0-9]{32}", uid)
        path = "/detail?id=" + uid
        detail = json.loads(read(path)[2])
        assert detail.pop("agents") == trees[0]["agents"]
        assert detail == dict(ahead=2, behind=2, equivalent=1, distinct=1, dirty=False, unpushed=2)
        assert read(path)[0] == 200
        detached = next(t for t in trees if t["branch"] is None)
        assert json.loads(read("/detail?id=" + detached["id"])[2])["equivalent"] is None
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


def test_idle_checkouts_before_new_empty_branches(repos, request_card, monkeypatch):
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
    rows = worktree_api(request_card)["repos"][0]["trees"]
    assert all(t["agents"] for t in rows[:13])
    assert rows[13]["branch"] == "feat/test" and rows[13]["not_on_base"]
    assert all(t["ahead"] == t["behind"] == 0 for t in rows[:12])
    assert "ahead" not in rows[12]
    agents[:] = agents[:2]
    rows = worktree_api(request_card)["repos"][0]["trees"]
    assert {t["branch"] for t in rows[:2]} == {None, "old-0"}
    assert all(t["agents"] and t["ahead"] == t["behind"] == 0 for t in rows[:2])


def test_progress_budget(repos, request_card, monkeypatch):
    root, main, _ = repos
    for i in range(8):
        git(main, "worktree", "add", "-qb", f"topic-{i}", str(root / f"topic-{i}"))

    def listing():
        code, _, data = request_card("/api/worktrees", headers=[(worktrees.HEADER, "1")])
        assert code == 200
        return next(r["trees"] for r in json.loads(data)["repos"] if r["name"] == "launch")

    assert ["ahead" in t for t in listing()] == [True]*6 + [False]*5
    clock = worktrees.time.monotonic
    elapsed = 0

    def slow(*args):
        nonlocal elapsed
        elapsed += .31
        raise TimeoutError

    monkeypatch.setattr(worktrees, "_progress", slow)
    monkeypatch.setattr(worktrees, "time", type("Clock", (), {"monotonic": lambda: clock()+elapsed}))
    assert all("ahead" not in t for t in listing())
    assert elapsed == .31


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
    assert js("inside('.wt-face').offsetWidth===34 && inside('.wt-face > .badge').getBoundingClientRect().width===14")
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
    size(1280, 900)
    open_page("view=net")
    js("""window.OrreryDemoWorktrees.list=()=>({repos:[{name:'Example',id:'abc',base:'main',
        trees:Array.from({length:15},(_,i)=>({id:String(i),head:'abc',branch:'branch-'+i,
          agents:i<7?[{name:'Idle'+i,state:'wait',harness_kind:'codex'}]:[]}))}]});
        document.querySelector('.wt-switch button:last-child').click()""")
    assert js("document.querySelectorAll('.wt-graph .wt-face').length") == 7
    assert js("document.querySelector('.wt-graph > svg').height.baseVal.value") == 32 + 7*52
    assert js("document.querySelector('.wt-more').textContent") == "+ 8 more"


@pytest.mark.parametrize("phone", [(390,844)], indirect=True)
def test_phone_idle_faces(phone):
    _, js, wait, _ = phone
    js("""OrreryMobileTerminal.close(); OrreryMobileGraph.show();
      const originalFetch=window.fetch;
      window.fetch=(url,opts)=>{
        if(url!=='/view/worktrees')return originalFetch(url,opts);
        const trees=Array.from({length:15},(_,i)=>({id:String(i),head:'abc',branch:i?'branch-'+i:null,
          updated:i,agents:i<4?[{name:'Idle'+i,state:'wait',harness_kind:'codex'}]:[]}));
        return Promise.resolve(Response.json({repos:[{name:'Example',id:'abc',base:'main',trees}]}));
      };
      document.querySelector('.wt-switch button:last-child').click()""")
    wait("!!document.querySelector('.wt-pick')")
    assert js("document.querySelectorAll('.wt-graph .wt-face').length") == 4
    assert js("document.querySelector('.wt-pick').textContent.includes('Detached')")
    assert js("document.querySelector('.wt-graph > svg').height.baseVal.value") == 32 + 4*56
    assert js("document.querySelector('.wt-more').textContent") == "+ 11 more"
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
          folder:'PrivateFolder',head:'secret',branch:'PrivateBranch'+i+'x'.repeat(100),
          ahead:[9,0,null][i%3],behind:3,
          agents:[{name:'PrivateAgent'+i,state:['ask','work','wait'][i%3],harness_kind:'codex',revision:'first'}]}));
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
    n = 8 if js("document.querySelector('.wt-list').clientWidth") < 730 else 12
    wait(f"document.querySelectorAll('.wt-pick').length==={n}")
    assert js("document.querySelectorAll('.wt-graph > svg[aria-hidden=true] g:first-child circle').length") == (3 if n == 8 else 5)
    assert js("!!document.querySelector('.wt-graph g:nth-child(3) path[stroke-dasharray=\"4 4\"]')")
    assert js("Array.from(document.querySelectorAll('.wt-state'),s=>s.textContent).slice(0,3)") == ["Needs you","Working","Idle"]
    js("document.querySelector('.wt-more').click()")
    assert js("document.querySelectorAll('.wt-pick').length") == n + 20
    js("""const input=document.querySelector('.wt-search');
       input.value='PrivateAgent615';input.dispatchEvent(new Event('input'))""")
    assert js("document.querySelectorAll('.wt-pick').length") == 1
    js("""document.querySelector('.wt-pick').click();
       input.value='';input.dispatchEvent(new Event('input'))""")
    wait("document.querySelector('.wt-detail')?.textContent.includes('PrivateBranch615')")
    wait("document.querySelector('.wt-graph + .wt-detail strong')?.textContent.includes('Only 8 of 9 commits checked')")
    assert js("document.querySelectorAll('.wt-agent .wt-face').length===4 && !!document.querySelector('.wt-dirty')")
    assert js("document.querySelector('.wt-extra').textContent") == ("+2" if n == 8 else "+1")
    js("const picked=()=>document.querySelector('.wt-pick[aria-expanded=true]')")
    assert js("picked().querySelectorAll('.wt-face').length") == (2 if n == 8 else 3)
    assert js("picked().querySelector('.wt-face').offsetWidth") == (30 if n == 8 else 34)
    assert js("picked().querySelector('.wt-work .provider-logo').dataset.provider") == "google"
    assert js("picked().querySelector('.wt-face .badge').getBoundingClientRect().width") == (12 if n == 8 else 14)
    assert js("document.querySelector('.wt-agent .wt-face').offsetWidth===24")
    assert js("document.querySelector('.wt-agent .wt-face .badge').getBoundingClientRect().width===11")
    assert js("document.querySelectorAll('.wt-pick').length") == n + 1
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
    assert js("document.querySelectorAll('.wt-pick').length") == 1
    js("document.documentElement.dataset.demo='off'")
    wait("document.querySelector('.wt-agent')?.textContent.includes('PrivateAgent615')")
    assert js("window.detailReads") == 1
    js("window.replacement=true;document.querySelector('.wt-agent').click()")
    wait("document.querySelector('.wt-note').textContent==='Agent unavailable'")
    assert js("window.detailReads") == 2
    assert js("!document.querySelector('#terminal-sheet').open")
    assert js("!!document.querySelector('.wt-agent')")
    for ahead, behind, matched, unique, expected in [
        (0,0,None,None,"Same commit"), (0,1,None,None,"Already in PrivateBase"),
        (1,0,None,None,"1 new commit"), (3,0,None,None,"3 new commits"),
        (3,1,3,0,"All 3 changes have matches in PrivateBase"),
        (3,1,2,1,"1 change has no match in PrivateBase"),
        (3,1,0,2,"Only 2 of 3 commits checked"), (3,1,None,None,"Couldn't verify changes"),
    ]:
        js("document.querySelector('.wt-pick[aria-expanded=true]').click()")
        assert js("!document.querySelector('.wt-detail')")
        counts = dict(ahead=ahead, behind=behind, equivalent=matched, distinct=unique)
        js("window.counts=" + json.dumps(counts) + ";document.querySelector('.wt-pick').click()")
        wait("document.querySelector('.wt-detail strong').firstChild.textContent===" + json.dumps(expected))
    js("document.querySelector('.wt-switch button').click()")
    assert js("document.querySelector('.wt-view').hidden && lastSignal.aborted")
