"""Private Git repos, dashboard and mobile relay on ephemeral loopback ports."""
import json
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
    sessions = {name: dict(cwd=str(path), created=6) for name, path in
                [("One", feature / "sub"), ("Two", feature), ("Three", other), ("Old", main)]}
    agents = [dict(name=n, created=5 if n == "Old" else 6, running=True, surface="tmux",
                   act_state="ask" if n == "One" else "work", mail_linked=True) for n in sessions]
    monkeypatch.setattr(server, "_roster_response_body", lambda *a: json.dumps(dict(agents=agents)).encode())
    monkeypatch.setattr(server, "_cached_display_tmux_state", lambda: sessions)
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


def test_priority():
    rows = [dict(id=i, agents=[dict(state=state)] if state else [], updated=i, not_on_base=outside)
            for i,(state,outside) in enumerate([("work",False),("ask",False),(None,True),(None,False),(None,False)])]
    assert [t["id"] for t in sorted(rows, key=worktrees._priority)] == [1,0,2,4,3]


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
          agents:[{name:'PrivateAgent'+i,state:'work'}]}));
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
    js("document.documentElement.dataset.demo='on'")
    wait("!document.querySelector('.wt-view').outerHTML.match(/Private|secret/)")
    assert js("!!document.querySelector('.wt-agent')")
    js("document.querySelector('.wt-switch button').click()")
    assert js("document.querySelector('.wt-view').hidden && lastSignal.aborted")
