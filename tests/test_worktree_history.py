"""History uses only local synthetic repositories and ephemeral dashboard fixtures."""
import base64
import json
import os
import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from agentstack_mail import worktree_actors as actors
from dashboard import mobile_relay, server, worktree_history as history, worktrees as wt
from mobile_reader_browser import phone  # noqa: F401
from _dashboard_http_fixture import dashboard_http_fixture
from test_dashboard_help_map import demo_page  # noqa: F401
from test_mobile_relay import serving, Store, request
from test_unpushed_work import git, world, request_card  # noqa: F401
from test_worktrees import repos  # noqa: F401

API = "/api/worktrees/history?repo="
HEADERS = [(wt.HEADER, "1")]


def listing(request_card):
    code, _, body = request_card("/api/worktrees", headers=HEADERS)
    assert code == 200
    repo = next(r for r in json.loads(body)["repos"] if r["name"] == "launch")
    assert repo["history_available"]
    return repo["id"]


def read(request_card, path, code=200):
    status, cache, raw = request_card(path, headers=HEADERS)
    assert (status, "no-store" in cache) == (code, True)
    return json.loads(raw)


def test_scope_tokens_and_tracking(repos, request_card, monkeypatch):
    root, main, _ = repos
    path = API + listing(request_card)
    assert request_card(path)[0] == 403
    for suffix in ("&page=", "&ref=head", "&entry="+"A"*32, "&repo="+"a"*32, "&before=%2F"):
        read(request_card, path+suffix, 400)
    read(request_card, API+"0"*32, 404)
    monkeypatch.setattr(wt, "_list", lambda *args: pytest.fail("Focus scan"))
    monkeypatch.setattr(server, "_worktree_agents", lambda: pytest.fail("roster"))
    first = read(request_card, path)
    assert [e["kind"] for e in first["events"]] == ["root"]  # local-only commits absent
    assert first["next"] is None
    read(request_card, path+"&entry="+first["page"], 409)
    read(request_card, path+"&before="+first["page"], 409)
    with monkeypatch.context() as m:
        m.setattr(server, "_spawn_roots", lambda: [])
        read(request_card, path, 403)
    history._snapshots[first["repo"]].touched -= 301
    read(request_card, path+"&page="+first["page"], 409)
    with monkeypatch.context() as m:
        issued, source = wt._history_sources[first["repo"]]
        m.setitem(wt._history_sources, first["repo"], (issued-301, source))
        read(request_card, path, 409)
    page = read(request_card, path)
    git(main, "update-ref", "refs/remotes/origin/main", "HEAD")
    read(request_card, path+"&page="+page["page"], 409)


def test_cursor_calendar_and_same_seconds(repos, request_card):
    _, repo, _ = repos
    today = datetime.now().replace(hour=12)
    for i in range(45):
        ts = int((today-timedelta(days=30 if i<3 else 13 if i==3 else 0)).timestamp())
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                        "commit", "-qm", f"Item {i}", "--allow-empty"],
                       check=True, env=dict(os.environ, GIT_COMMITTER_DATE=f"@{ts} +0000"))
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    path = API + listing(request_card)
    a = read(request_card, path)
    b = read(request_card, path+"&before="+a["next"])
    c = read(request_card, path+"&before="+b["next"])
    assert [len(p["events"]) for p in (a,b,c)] == [40, 1, 1]
    d = read(request_card, path+"&before="+c["next"])
    all_rows = (a["events"]+b["events"]+c["events"]+d["events"])[:45]
    assert all(x["parentKey"] == y["eventKey"] for x,y in zip(all_rows, all_rows[1:]))
    assert [r["title"] for r in all_rows] == [f"Item {i}" for i in reversed(range(45))]
    assert all(r["kind"] == "single" for r in all_rows)
    assert len({r["id"] for r in all_rows}) == 45


def test_bundle(repos, request_card):
    root, repo, _ = repos
    runtime = Path(server.RUNTIME_DIR)
    runtime.mkdir(mode=0o700, exist_ok=True)
    runtime.chmod(0o700)
    names = ["TestBell", "TestBohr", "TestWatt", "TestKepler", "TestFabre"]
    programs = ["codex", "claude", "dsh", "hermes", "antigravity"]
    git(repo, "switch", "-qc", "bundle")
    for i, name in enumerate(names):
        branch = f"feat/job-{i}"
        folder = root / str(i)
        git(repo, "worktree", "add", "-qb", branch, str(folder), "main")
        args = (runtime, (root,), None, "fixture", i+1, name, programs[i], "", [(i+1, str(folder/"file"))])
        actors.reservations(*args)
        git(folder, "commit", "-qm", f"Change {i}", "--allow-empty")
        actors.reservations(*args, release=True)
        git(repo, "merge", "--no-ff", "-qm", f"Merge branch '{branch}'", branch)
        git(repo, "worktree", "remove", str(folder))
    git(repo, "switch", "-q", "main")
    git(repo, "merge", "--no-ff", "-qm", "Merge pull request #20 from example/bundle",
        "-m", "Notebook improvements\n\nprivate body", "bundle")
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    path = API + listing(request_card)
    page = read(request_card, path)
    assert page["events"][0]["title"] == "Notebook improvements"
    assert "private body" not in json.dumps(page)
    details = read(request_card, path+"&page="+page["page"])
    first = details["events"][0]
    assert first["base_event"] == page["events"][1]["id"]
    assert first["bundle_count"] == 5 and [a["name"] for a in first["actors"]] == names
    assert [a["harness_kind"] for a in first["actors"]] == programs
    entry = path+"&entry="+first["id"]
    children = read(request_card, entry)["children"]
    assert [[a["name"] for a in r["actors"]] for r in children] == [[n] for n in names]
    assert not any(k in json.dumps(details) for k in ("head_sha", "shared", str(root), "fixture"))
    store = runtime / actors.FILE
    actors._save(store, actors._load(store)[:4])
    assert sum(bool(r["actors"]) for r in read(request_card, entry)["children"]) == 4
    store.unlink()
    assert not read(request_card, entry)["actors"]


def test_mobile(repos, request_card, monkeypatch):
    with serving(dashboard_http_fixture(server)) as upstream:
        for enabled in (False, True):
            cfg = mobile_relay.Config("owner@example.test", "https://viewer.example.ts.net:9443",
                                      upstream_port=upstream, history_enabled=enabled, phone_policy_reviewed=True)
            with serving(mobile_relay.make_server(cfg, store=Store(), test_port=0)) as port:
                path = "/view/worktrees/history?repo="+listing(request_card)
                peer_path = "/view/worktrees/peers"
                assert request(port, peer_path, headers={})[0] == 403
                assert request(port, peer_path)[0] == (200 if enabled else 403)
                assert request(port, peer_path+"?repo=bad")[0] == (400 if enabled else 403)
                assert request(port, "/view/worktrees/export")[0] != 200
                assert request(port, path, headers={})[0] == 403
                if not enabled:
                    assert request(port, path)[0] == 403
                    continue
                assert request(port, path)[0] == 200
                assert request(port, path+"&page=no")[0] == 400
                assert request(port, path+"&page="+"0"*32)[0] == 409
                monkeypatch.setattr(history, "_MAX_RAW", 4)
                assert request(port, path)[0::2] == (503, b"{}")


def test_unknown_fork_and_bounded_git(repos):
    root, repo, _ = repos
    place, common = wt._locate(repo, (root,))
    snap = history.Snapshot((((root,), None), common, place, "main", "a"*40, "example"))
    assert not snap.fork(lambda *_: "a"*40+"\n"+"b"*40, [])
    with pytest.raises(TimeoutError):
        history._git(place, time.monotonic()-1, "status")


@pytest.mark.parametrize("owner,authors,shown", [("outside", ["outside"], True),
                                                ("outside", ["outside", "other"], False),
                                                ("example", ["example"], False)])
def test_external_name(repos, owner, authors, shown):
    root, repo, _ = repos
    place, common = wt._locate(repo, (root,))
    snap = history.Snapshot((((root,), None), common, place, "main", "a"*40, "example"))
    row = dict(parents=["a"*40, "b"*40], owner=owner, branch="topic", sha="c"*40)
    def log(*args):
        return "\n".join("b"*40+"\0"+name for name in authors)
    assert snap.evidence(log, row, (None, None, []))[1] == ("@"+owner if shown else None)


@pytest.mark.parametrize("width,height", [(1440,900), (390,844)])
def test_history_layout(demo_page, width, height):
    client, js, size, open_page = demo_page
    size(width, height)
    open_page("view=net")
    js("""const q=s=>document.querySelector(s), all=s=>Array.from(document.querySelectorAll(s)),
      click=s=>q(s).click(), settle=()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r(true))));
      click('.wt-switch button:last-child')""")
    js("click('.wt-history-link');settle()")
    assert js("all('.wh-row').length") == 8
    for theme in ("light", "dark"):
        js("AgentStackColorTheme.apply({preference:'"+theme+"',resolved:'"+theme+"'});settle()")
        js("Promise.all(all('.wh-stack img').map(i=>i.decode().catch(()=>{}))).then(settle)")
        if os.environ.get("HISTORY_SHOTS"):
            out = Path(os.environ["HISTORY_SHOTS"]) / f"history-{width}-{theme}.png"
            out.write_bytes(base64.b64decode(client.call("Page.captureScreenshot", format="png")["data"]))
        assert js("q('.wt-view').scrollWidth<=q('.wt-view').clientWidth")
        assert js("all('.wh-title').map(el=>el.getBoundingClientRect().left-q('.wt-list').getBoundingClientRect().left)") == pytest.approx(
            [276 if width > 730 else 68]*8, abs=.9)
        assert js("all('.wh-group .wt-face').length") == 3
        assert js("q('.wh-rest').textContent") == "+2"
        assert js("all('.wh-group .badge').length") == 3
        assert js("q('.wh-stack .wt-face').getBoundingClientRect().left - q('.wt-list').getBoundingClientRect().left") == pytest.approx(
            178 if width > 730 else 68, abs=.9)
        assert js("all('.wh-lines path').some(p=>p.getAttribute('d').includes(' '+(innerWidth===390?4:68)+' '))")
        assert js("all('.wh-lines path').length") == 7
    js("click('.wh-count');settle()")
    assert js("all('.wh-child .wt-face').length") == 5
    assert js("q('.wh-lines [stroke-width=\\\"2.2\\\"]')!==null")
    assert js("q('.wh-active .wh-time').getBoundingClientRect().top<q('.wh-child').getBoundingClientRect().top")
    assert js("q('.wh-active').textContent.includes('Planned to edit files here')")
    js("""const field=q('.wt-search'); field.value='contrast';field.dispatchEvent(new Event('input'));settle()""")
    assert js("all('.wh-lines path').length") == 0
    js("field.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}))")
    assert js("field.value") == ""
    js("click('.wh-back')")
    assert js("!q('.wt-history') && document.activeElement===q('.wt-history-link')")
    js("""field.value='Guide';field.dispatchEvent(new Event('input'));
      window.OrreryDemoWorktrees.history=()=>new Promise(resolve=>window.deliver=resolve);
      click('.wt-history-link');click('.wh-back');deliver({repo:'0'.repeat(32),events:[]});settle()""")
    assert js("!q('.wh-header') && field.value==='Guide' && !!q('.wt-repo')")


def test_history_retired_phone_faces(phone):
    _, js, wait, _ = phone
    js("""OrreryMobileTerminal.close(); OrreryMobileGraph.show();
      const q=s=>document.querySelector(s), all=s=>Array.from(document.querySelectorAll(s)),
        orig=window.fetch, id='1'.repeat(32), kinds=['codex','claude','dsh','hermes','antigravity'],
        people=['Bell','Bohr','Watt','Kepler','Fabre'].map((key,i)=>({
          name:'Test'+key,kind:'reserved',harness_kind:kinds[i],program:kinds[i]})),
        group={id,actors:people,summary_complete:true,bundle_count:5,fork_at:1,
          fork_clock:'12:00',fork_day:'2026-12-30',kind:'merge',title:'Bundle',day:'2026-12-30',clock:'13:00'};
      window.fetch=async (url,opts)=>{
        if(!url.startsWith('/view/worktrees'))return orig(url,opts);
        if(url.includes('&entry='))return Response.json({...group,children:people.map((a,i)=>({
          ...group,id:String(i+2).repeat(32),actors:[a],bundle_count:0}))});
        if(url.includes('history?'))return Response.json({page:id,repo:id,base:'main',events:[group]});
        return Response.json({repos:[{id,name:'Sample',history_available:true,trees:[{id,agents:[],title:'Example'}]}]});
      };
      const loaded=(s,n)=>all(s+' .wh-stack img:not(.badge)').filter(img=>
        img.naturalWidth && img.getAttribute('src').startsWith('/portraits/')).length===n;
      q('.wt-switch button:last-child').click()""")
    wait("!!q('.wt-history-link')")
    js("q('.wt-history-link').click()")
    wait("loaded('.wh-row',3)")
    assert js("q('.wh-rest').textContent") == "+2"
    js("q('.wh-count').click()")
    wait("loaded('.wh-child',5)")
    assert js("!!q('.wh-count + .wh-when') && q('.wh-when').nextElementSibling.textContent.startsWith('Time of')")
    for theme in ("light", "dark"):
        js("document.documentElement.dataset.colorTheme='"+theme+"'")
        assert js("""all('.wh-child .badge').length===5 && all('.wh-child .badge').every(b=>
          getComputedStyle(b).backgroundColor==='rgb(23, 25, 31)' && getComputedStyle(b).boxShadow.includes('1.5px')
          && (b.tagName==='IMG'?b.naturalWidth:getComputedStyle(b.querySelector('.provider-logo')).filter==='none'))""")


def test_history_phone_mask(phone):
    _, js, wait, _ = phone
    js("""OrreryMobileTerminal.close(); OrreryMobileGraph.show();
      const q=s=>document.querySelector(s), orig=window.fetch, calls=[];
      const secret='Private', id='1'.repeat(32);
      window.fetch=async (url,opts)=>{
        if(!url.startsWith('/view/worktrees'))return orig(url,opts);
        calls.push(url);
        if(url.includes('&page='))return Response.json({page:id,events:[{id,external:'@Private',summary_complete:true,
          actors:[{name:secret,kind:'visited',program:'codex'}]}]});
        if(url.includes('history?'))return Response.json({page:id,repo:id,base:'main',events:[{id,
          day:'2026-12-30',clock:'15:00',zone:'UTC',title:'Private work',kind:'single'}]});
        return Response.json({repos:[{id,name:secret,history_available:true,trees:[{id,merge:'Open',
          title:'Private work',agents:[]}]}]});
      };
      q('.wt-switch button:last-child').click()""")
    wait("!!q('.wt-history-link')")
    js("q('.wt-history-link').click()")
    wait("!!q('.wh-external')")
    js("""q('.wh-row').click();q('.wt-search').value=secret;
      document.documentElement.dataset.demo='pending'""")
    wait("!q('.wt-view').innerHTML.includes('Private') && !q('.wt-search').value")
    assert js("q('.wt-view').scrollWidth<=q('.wt-view').clientWidth")
    assert js("calls.filter(c=>c.includes('history?')).length") == 2


def test_partial_timeout_and_deleted_tracking(repos, request_card, monkeypatch):
    _, main, _ = repos
    path = API + listing(request_card)
    page = read(request_card, path)
    with monkeypatch.context() as m:
        def timeout(*args):
            raise TimeoutError
        m.setattr(history.Snapshot, "supplement", timeout)
        data = read(request_card, path+"&page="+page["page"])
        assert data["partial"] and not data["events"][0]["summary_complete"]
        read(request_card, path+"&entry="+page["events"][0]["id"], 503)
    git(main, "update-ref", "-d", "refs/remotes/origin/main")
    read(request_card, path, 409)


def test_shallow_and_forged_subject(repos, request_card):
    _, main, _ = repos
    for number in (21, 22):
        git(main, "commit", "--allow-empty", "-qm", f"Merge pull request #{number} from outsider/sample",
            "-m", "Private note")
    git(main, "update-ref", "refs/remotes/origin/main", "HEAD")
    (main / ".git/shallow").write_bytes(git(main, "rev-parse", "HEAD~1"))
    path = API + listing(request_card)
    page = read(request_card, path)
    assert [e["kind"] for e in page["events"]] == ["single", "root"]
    assert "Private note" not in json.dumps(page)
    assert not page["next"]
    assert not read(request_card, path+"&page="+page["page"])["events"][0].get("external")


def test_eviction_and_distinct_people(monkeypatch):
    snap = history.Snapshot((None, None, None, "main", "a"*40, None))
    def log(_, start, limit):
        return [dict(sha=start, ts=100, title="Title", parents=[str(int(start)+1)])]
    monkeypatch.setattr(history, "_log", log)
    for i in range(9):
        snap.listing(None, str(i), "test")
    assert list(snap.pages) == list("12345678")
    visit = dict(actor="a", name="Example", agent="Example", program="codex", kind="visited",
                 provider="", model="", locality="")
    assert [r["kind"] for r in history._people([visit, dict(visit, kind="reserved")])] == ["reserved"]


def test_visit_only_and_multiple_generations(repos):
    root, repo, _ = repos
    place, common = wt._locate(repo, (root,))
    snap = history.Snapshot((((root,), None), common, place, "main", "a"*40, "example"))
    old, new = "b"*40, "c"*40
    snap.previous = {("example", "feature"): [(new, 20), (old, 10)]}
    row = dict(parents=["a"*40, "d"*40], owner=None, branch="feature", sha=new, ts=20)
    visit = dict(repo="sample", branch="feature", head_sha="d"*40, kind="visited", first_ts=13, last_ts=17)
    earlier = dict(visit, first_ts=5, last_ts=6)
    context = actors, "sample", [earlier, visit, dict(visit, repo="different")]
    assert snap.evidence(lambda *_: "d"*40, row, context)[0] == [visit]


@pytest.mark.parametrize("origin", ["example", None])
def test_pr_owner_limits_reservations(repos, origin):
    root, repo, _ = repos
    place, common = wt._locate(repo, (root,))
    snap = history.Snapshot((((root,), None), common, place, "main", "a"*40, origin))
    base, tip = "a"*40, "b"*40
    row = dict(parents=[base, tip], owner="outside", branch="task", sha="c"*40, ts=20)
    reserved = dict(repo="sample", branch="task", place="one", head_sha=base, kind="reserved",
                    first_ts=5, last_ts=6)
    def log(*args):
        if "--merges" in args:
            return (row["sha"]+"\00020\0Merge pull request #2 from outside/task\n"
                    +"d"*40+"\00010\0Merge pull request #1 from example/task")
        return tip+"\0outside"
    context = actors, "sample", [reserved]
    assert snap.evidence(log, row, context, base)[0] == []
    reserved["end_sha"] = tip
    assert snap.evidence(log, row, context, base)[0] == [reserved]


def test_expired_and_missing_evidence_do_not_survive_cache(repos):
    root, repo, _ = repos
    runtime = Path(server.RUNTIME_DIR)
    runtime.mkdir(mode=0o700, exist_ok=True)
    runtime.chmod(0o700)
    actors.reservations(runtime, (root,), None, "fixture", 1, "Sample", "codex", "",
                        [(1, str(repo/"item"))])
    common = repo / ".git"
    _, _, rows = history._observations(runtime, common)
    assert len(rows) == 1
    assert not history._observations(runtime, root/"other"/".git")[2]
    path = runtime / actors.FILE
    actors._save(path, [dict(rows[0], first_ts=1, last_ts=1)])
    assert not history._observations(runtime, common)[2]
    path.write_text("{")
    assert not history._observations(runtime, common)[2]
    assert path.read_text() == "{"
