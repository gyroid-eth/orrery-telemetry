"""Private Git repos, dashboard and mobile relay on ephemeral loopback ports."""
import json
from pathlib import Path
import re
import subprocess

import pytest

from _dashboard_http_fixture import dashboard_http_fixture
from dashboard import mobile_relay, server, worktrees
from mobile_reader_browser import phone  # noqa: F401
from test_mobile_relay import serving, Store, request
from test_unpushed_work import git, repository, commit, world, request_card  # noqa: F401


@pytest.fixture
def repos(world, monkeypatch):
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
        assert not any(t["agents"] for t in trees[1:])
        assert read()[2] == body
        assert sum("worktree" in cmd for cmd in commands) == 2
        assert sum(any(arg.startswith("--no-merged=") for arg in cmd) for cmd in commands) == 2
        assert not any("status" in cmd for cmd in commands)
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


def test_priority():
    rows = [dict(id=i, agents=[dict(state=state)] if state else [], updated=i, not_on_base=outside)
            for i,(state,outside) in enumerate([("work",False),("ask",False),("wait",True),
                                                (None,True),(None,False),("question",False)])]
    assert [t["id"] for t in sorted(rows, key=worktrees._priority)] == [5,1,0,3,2,4]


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


@pytest.mark.parametrize("phone", [(390,844),(1024,768)], indirect=True)
def test_large_graph(phone):
    _, js, wait, _ = phone
    js("""OrreryMobileTerminal.close(); OrreryMobileGraph.show();
      const orig=window.fetch;
      window.fetch=(url,opts)=>{
        if(!String(url).startsWith('/view/worktrees'))return orig(url,opts);
        window.lastSignal=opts.signal;
        const trees=Array.from({length:616},(_,i)=>({id:String(i).padStart(32,'0'),
          folder:'PrivateFolder',head:'secret',branch:'PrivateBranch'+i+'x'.repeat(100),
          agents:[{name:'PrivateAgent'+i,state:'work',revision:'first'}]}));
        if(url.includes('/detail'))return Promise.resolve(Response.json({
          agents:[{name:'PrivateAgent615',revision:window.replacement?'second':'first'}]}));
        return Promise.resolve(Response.json({repos:[{name:'PrivateRepo',id:'abc',base:'PrivateBase',trees}]}));
      };
      document.querySelector('.wt-switch button:last-child').click()""")
    wait("!!document.querySelector('.wt-pick')")
    n = 3 if js("document.querySelector('#graph-panel').clientWidth") < 520 else 6
    wait(f"document.querySelectorAll('.wt-pick').length==={n}")
    js("document.querySelector('.wt-more').click()")
    assert js("document.querySelectorAll('.wt-pick').length") == n + 20
    js("""const input=document.querySelector('.wt-search');
       input.value='PrivateAgent615';input.dispatchEvent(new Event('input'))""")
    assert js("document.querySelectorAll('.wt-pick').length") == 1
    js("""document.querySelector('.wt-pick').click();
       input.value='';input.dispatchEvent(new Event('input'))""")
    wait("document.querySelector('.wt-detail')?.textContent.includes('PrivateBranch615')")
    assert js("document.querySelectorAll('.wt-pick').length") == n + 1
    assert js("document.querySelector('.wt-view').scrollWidth<=document.querySelector('.wt-view').clientWidth")
    js("""window.OrreryDemo={on:true,mask:t=>t.replace(/Private|secret/g,'***')};
          document.documentElement.dataset.demo='on'""")
    wait("!document.querySelector('.wt-view').outerHTML.match(/Private|secret/)")
    js("input.value='Agent615';input.dispatchEvent(new Event('input'))")
    assert js("document.querySelectorAll('.wt-pick').length") == 1
    js("document.documentElement.dataset.demo='off'")
    wait("document.querySelector('.wt-agent')?.textContent.includes('PrivateAgent615')")
    js("window.replacement=true;document.querySelector('.wt-agent').click()")
    wait("document.querySelector('.wt-note').textContent==='Agent unavailable'")
    assert js("!document.querySelector('#terminal-sheet').open")
    assert js("!!document.querySelector('.wt-agent')")
    js("document.querySelector('.wt-switch button').click()")
    assert js("document.querySelector('.wt-view').hidden && lastSignal.aborted")
