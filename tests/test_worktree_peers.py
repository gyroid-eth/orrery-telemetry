"""Synthetic Git, Mail and loopback endpoints only."""
from datetime import datetime, timezone
import json
import sqlite3
from pathlib import Path, PureWindowsPath
import time

import pytest

from agentstack_mail import peer_mail, worktree_actors
from dashboard import server, worktrees as wt, worktree_peers as peers, worktree_prs as prs, worktree_history
from test_unpushed_work import world, request_card, git, commit  # noqa: F401
from test_worktrees import repos, worktree_api  # noqa: F401
from test_peer_mail import peer_dashboards, _start_pair  # noqa: F401
from test_peer_mail_only import _request, _set
from test_mobile_relay import serving
from mobile_reader_browser import phone  # noqa: F401
from _dashboard_http_fixture import dashboard_http_fixture
from contextlib import contextmanager

RID = "1"*32
KEY = "f"*64
TIP = "a"*64


def test_lightweight_catalog(repos, request_card, monkeypatch):
    _, main, feature = repos
    def reject(*args):
        pytest.fail("inventory or PR refresh on active path")
    monkeypatch.setattr(wt, "_scan", reject)
    monkeypatch.setattr(prs, "snapshots", reject)
    def read(suffix=""):
        status, cache, raw = request_card("/api/worktrees"+suffix,headers=[(wt.HEADER,"1")])
        assert status == 200 and "no-store" in cache and len(raw) < 50*1024
        if not suffix:
            print("catalog bytes",len(raw))
        return json.loads(raw)
    listing = read()
    assert listing["v"] == 2 and all(t["agents"] for r in listing["repos"] for t in r["trees"])
    assert read("/revision") == dict(v=2,revision=listing["revision"])
    commit(feature,"advance")
    assert read("/revision")["revision"] != listing["revision"]
    assert peers.local_path(peers.EXPORT+"/revision") == "/api/worktrees/revision"
    for suffix in ("/revision?", "/inventory", "/revision?repo="+RID):
        assert not peer_mail.validate_relay_target("GET",peers.EXPORT+suffix)


def test_catalog_batches_occupied_branches(repos, monkeypatch):
    root, main, feature = repos
    git(main, "update-ref", "refs/remotes/origin/master", "HEAD")
    git(main, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/master")
    places = [wt._locate(str(path), (root,)) for path in (main, feature)]
    common = places[0][1]
    calls = []
    reader = wt.work._git_reader
    def counted(*args):
        run = reader(*args)
        def record(*cmd):
            calls.append(cmd)
            return run(*cmd)
        return record
    monkeypatch.setattr(wt.work, "_git_reader", counted)
    def scan(items):
        return wt._active(places[0][0], common, [(c, p) for p, c in items],
                          time.monotonic()+5, ((root,), None), set())[2]
    rows = scan(places)
    assert not any(cmd[0] in ("log", "merge-base") for cmd in calls)
    assert {row[3]["ancestor"] for row in rows.values()} == {True, False}
    assert rows == {key: row for item in places for key, row in scan([item]).items()}


def test_active_scan_rechecks_git_and_occupancy(repos, monkeypatch):
    root, main, feature = repos
    calls = []
    scan = wt._active
    def counted(*args):
        calls.append(1)
        return scan(*args)
    monkeypatch.setattr(wt, "_active", counted)
    people = [dict(name="First", cwd=str(feature), program="codex", act_state="work", session_action_revision="rev")]
    def listing(export=False):
        code, data = wt.read("/api/worktrees", [root], lambda: people, export=export)
        assert code == 200
        return data["repos"][0]["trees"][0]
    first = listing()
    people[0]["name"] = "Second"
    assert listing()["agents"][0]["name"] == "Second"
    assert len(calls) == 1
    listing(True)
    assert len(calls) == 2
    commit(feature, "next")
    assert listing()["head"] != first["head"]
    git(feature, "checkout", "-qb", "another")
    assert listing()["branch"] == "another"
    git(main, "pack-refs", "--all")
    listing()
    git(main, "worktree", "add", "-qb", "extra", str(root / "extra"))
    listing()
    assert len(calls) == 6


@pytest.mark.parametrize("suffix", ["", "/revision"])
def test_only_concurrent_matching_catalogs_share_results(monkeypatch, suffix):
    import threading
    from concurrent.futures import ThreadPoolExecutor

    entered, joined = threading.Event(), threading.Event()
    calls = []
    class Signal(wt.Future):
        def result(self, timeout=None):
            joined.set()
            return super().result(timeout)

    def read(path, roots, agents, **options):
        calls.append(options["export"])
        if len(calls) == 1:
            entered.set()
            assert joined.wait(3)
        return 200, dict(export=options["export"], rows=[])

    monkeypatch.setattr(wt, "Future", Signal)
    monkeypatch.setattr(wt, "_read", read)
    def request(export=False):
        return wt.read("/api/worktrees" + suffix, [], list, export=export)[1]

    with ThreadPoolExecutor(1) as pool:
        leader = pool.submit(request)
        assert entered.wait(3)
        assert request(True)["export"]
        follower = request()
        assert not follower["export"] and follower == leader.result()
        follower["rows"].append(1)
        assert not leader.result()["rows"]
    request()
    assert calls == [False, True, False]


@pytest.mark.parametrize("action", ["title", "hide", "add"])
def test_catalog_after_save_does_not_join_previous_read(repos, monkeypatch, action):
    root, main, feature = repos
    runtime = Path(server.RUNTIME_DIR)
    runtime.mkdir(exist_ok=True)
    def agents():
        return [dict(name="First", cwd=str(feature), program="codex", act_state="work",
                     session_action_revision="rev")]

    def fetch(suffix=""):
        code, data = wt.read("/api/worktrees" + suffix, [root], agents, runtime=runtime)
        assert code == 200
        return data

    if action != "title":
        folders = wt.browse(wt._scope([root], None), "", 0, "")["folders"]
        name = main.name if action == "hide" else "other"
        target = next(f for f in folders if f["name"] == name)
        listing = wt._list

        def during_scan(*args):
            # The picker writes after the old selection but before its stamp.
            monkeypatch.setattr(wt, "_list", listing)
            entry = dict(name=name, hidden=action == "hide", folder=target["folder"])
            wt._store(runtime / "worktree-repos.json", {"local": {target["key"]: entry}})
            return listing(*args)
        monkeypatch.setattr(wt, "_list", during_scan)

    read = wt._read
    def before_publish(*args, **kwargs):
        result = read(*args, **kwargs)
        monkeypatch.setattr(wt, "_read", read)
        if action == "title":
            # Title edits take the catalog lock, now released by the worker.
            row = result[1]["repos"][0]["trees"][0]
            body = dict(id=row["id"], revision=row["revision"], title="New title")
            assert wt.save(json.dumps(body).encode(), [root], None, runtime)[0] == 200
        current = fetch()
        assert current["revision"] == fetch("/revision")["revision"]
        if action == "title":
            assert current["repos"][0]["trees"][0]["title"] == "New title"
        else:
            assert {r["name"] for r in current["repos"]} == (set() if action == "hide" else {main.name, "other"})
        return result

    monkeypatch.setattr(wt, "_read", before_publish)
    old = fetch()
    assert old["revision"] != fetch("/revision")["revision"]


def test_origin_identity():
    urls = ["https://github.com/Team/Repo.git/", "git@github.com:team/repo", "ssh://git@github.com/team/Repo"]
    assert len({prs.repository_key(u) for u in urls}) == 1
    assert prs.repository_key(urls[0])
    other = "https://EXAMPLE.test/Org/Repo.git"
    assert prs.repository_key(other) == prs.repository_key("git@example.test:Org/Repo")
    assert prs.repository_key(other) != prs.repository_key(other.lower())
    assert prs.repository_key(other) != prs.repository_key(other.replace(".test", ".test:8042"))
    for url in ("local", "git@alias:a/b", other+"?x", other+"#tag", "https://a:b@example.test/a/b"):
        assert prs.repository_key(url) is None


def test_full_peer_loopback(repos, request_card, tmp_path_factory, peer_dashboards, monkeypatch):
    from dashboard import worktree_git_ops
    runtime = tmp_path_factory.mktemp("peer-operations").resolve()
    runtime.chmod(0o700)
    monkeypatch.setattr(server, "RUNTIME_DIR", str(runtime))
    main = repos[1]
    oid = git(main, "rev-parse", "HEAD").decode().strip()
    location = dict(repo=worktree_actors.repo_key(main / ".git"), place=KEY, branch=None, head_sha=oid)
    operation = worktree_actors._row(location, "/fixture", 71, "SampleCurie", "committed",
                                    int(time.time()), "codex", "PrivateModel")
    worktree_git_ops.save(runtime, [operation])
    roster = server._roster_response_body
    def with_question(*args):
        body = json.loads(roster(*args))
        body["agents"][0]["open_stickers"] = {"count": 2}
        return json.dumps(body).encode()
    monkeypatch.setattr(server, "_roster_response_body", with_question)
    with serving(dashboard_http_fixture(server)) as port:
        services = (peer_dashboards[0], (f"http://127.0.0.1:{port}", []))
        with contextmanager(_start_pair)(tmp_path_factory, services) as (src, dst):
            monkeypatch.setenv("AGENTSTACK_MAIL_PEER_CONFIG", str(src.root / "peer-mail.json"))
            def read(suffix):
                code, cache, raw = request_card(peers.PEERS+suffix, headers=[(wt.HEADER,"1")])
                assert code == 200 and "no-store" in cache
                return json.loads(raw)
            catalog = read("")
            assert read("/revision")["revision"] == catalog["revision"]
            assert not catalog["status"] and len(catalog["activities"]) == 2
            assert any(a.get("waiting") == 2 for t in catalog["activities"] for a in t["agents"])
            repo = next(r for r in catalog["repos"] if r["name"] == "launch")
            token, = repo["graphs"].values()
            page = read("?repo="+repo["id"]+"&page="+token)
            head = next(n for n in page["dag"] if n["oid"] == oid)
            actor, = head["actors"]
            assert actor["name"] == "SampleCurie" and actor["kind"] == "committed"
            assert actor["observations"][0]["kind"] == "committed"
            assert not any(word in json.dumps(page) for word in ("PrivateModel", "reader", "revision", operation["actor"]))
            # An older consumer asks for tasks but cannot validate Git operation kinds.
            export = "/v1/relay"+peers.EXPORT
            headers = {"X-Orrery-Worktree-Tasks": "1"}
            code, listing = _request(src, dst, "GET", export, headers=headers)
            assert code == 200
            old = next(r for r in listing["repos"] if r["name"] == "launch")
            code, legacy = _request(src, dst, "GET", export+"?repo="+old["id"]+"&page="+old["dag"], headers=headers)
            assert code == 200 and peers.project(legacy, tasks=True) == legacy
            assert not next(n for n in legacy["dag"] if n["oid"] == oid).get("actors")
            assert "actorId" not in json.dumps(legacy)
            path = "?repo="+catalog["repos"][0]["id"]
            events = read(path)
            assert read(path+"&page="+events["page"])["events"]
            assert read(path+"&entry="+events["events"][0]["id"])["summary_complete"]
            assert _request(src,dst,"GET","/v1/relay"+peers.EXPORT+"?repo="+RID+"&page="+RID)[0] == 409
            from test_worktrees import post, repository
            repository(repos[0], "extra")
            machine = catalog["repos"][0]["machines"][0]

            def pick(action, **kw):
                code, _, raw = post(port, json.dumps(dict(repos=action, machine=machine, **kw)), **{wt.HEADER:"1"})
                assert code == 200, (code, raw)
                return json.loads(raw)

            code, _, raw = post(port, '{"repos":"list"}', **{wt.HEADER:"1"})
            assert code == 200 and machine in json.loads(raw)["machines"]
            assert {r["id"] for r in pick("list")["rows"]} == {r["choices"][machine] for r in catalog["repos"]}
            extra = pick("folders", query="extra")["folders"][0]
            pick("add", folder=extra["folder"], key=extra["key"])
            current = read("")["repos"]
            assert "extra" in [r["name"] for r in current]
            assert {r["id"] for r in pick("list")["rows"]} == {r["choices"][machine] for r in current}
            pick("hide", key=extra["key"])
            assert "extra" not in [r["name"] for r in read("")["repos"]]
            pick("restore", key=extra["key"])
            assert "extra" in [r["name"] for r in read("")["repos"]]
            _set(dst,"mail")
            assert _request(src,dst,"GET","/v1/relay"+peers.EXPORT)[0] == 403


def test_live_grants(repos, world, request_card):
    root, repo, feature = repos
    db = world[2]
    db.executescript("""
        ALTER TABLE agents ADD COLUMN model TEXT;
        ALTER TABLE agents ADD COLUMN task_description TEXT;
        ALTER TABLE agents ADD COLUMN last_active_ts TEXT;
        ALTER TABLE agents ADD COLUMN inception_ts TEXT DEFAULT '2001-01-01';
        ALTER TABLE file_reservations ADD COLUMN created_ts TEXT;
        ALTER TABLE file_reservations ADD COLUMN expires_ts TEXT DEFAULT '2100-01-01';
        UPDATE agents SET name='One' WHERE id=1;
    """)
    runtime = Path(server.RUNTIME_DIR)
    runtime.mkdir(mode=0o700, exist_ok=True)
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    for i, path in enumerate([root/"other", repo, repo], 1):
        raw = str(path/"file")
        db.execute("INSERT INTO file_reservations(id,agent_id,project_id,path_pattern,created_ts) VALUES (?,1,1,?,?)",
                   (i,raw,now))
        worktree_actors.reservations(runtime,(root,),None,server.PROJECT_KEY,1,"One","codex","",[(i, raw)], reason="Task: 描画を確認")
    def locations():
        listing = worktree_api(request_card)
        return {r["name"]: (t["branch"],a.get("reservation")) for r in listing["repos"]
                for t in r["trees"] for a in t["agents"] if a["name"]=="One"}
    assert locations() == {"launch": ("main",1), "other": ("main",2)}
    assert any(a.get("task") == "描画を確認" for r in worktree_api(request_card)["repos"]
               for t in r["trees"] for a in t["agents"])
    commit(repo, "advance")
    assert locations()["launch"] == ("main",1)
    db.execute("UPDATE file_reservations SET released_ts=created_ts WHERE id>1")
    assert locations() == {"other": ("main",1)}
    db.execute("UPDATE file_reservations SET expires_ts='2001-01-01'")
    assert locations() == {"launch": ("feat/test",None)}
    db.execute("UPDATE file_reservations SET expires_ts='2100-01-01', agent_id=2")
    assert locations() == {"launch": ("feat/test",None)}
    db.execute("UPDATE file_reservations SET agent_id=1")
    git(root/"other", "switch", "-qc", "another")
    assert locations() == {"launch": ("feat/test",None)}


def test_outside_and_old(repos, request_card, monkeypatch):
    root, main, _ = repos
    agents = [dict(name=name, session_action_revision=name, role="Current", cwd=str(path), act_state="work")
              for name,path in (("First",main),("Second",root.parent/"outside"))]
    monkeypatch.setattr(server,"_worktree_agents",lambda:agents)
    git(main, "update-ref", "refs/remotes/origin/main", "HEAD")
    data = worktree_api(request_card)
    assert [a["name"] for a in data["unassigned"]] == ["Second"]
    assert str(root) not in json.dumps(data)
    row = data["repos"][0]["trees"][0]
    assert row["is_base"] and row["title"] == "Current" and row["agents"][0]["state"] == "work"


def test_squash_and_edits(repos, request_card, monkeypatch):
    _, _, feature = repos
    row = next(t for r in worktree_api(request_card)["repos"] for t in r["trees"] if t["branch"]=="feat/test")
    head = git(feature, "rev-parse", "HEAD").decode().strip()
    monkeypatch.setattr(prs, "lookup", lambda key: ({head:[("MERGED","Past")]},True))
    reader = wt.work._git_reader
    def checked(*args):
        git_read = reader(*args)
        def read(*argv):
            assert argv[0] != "cherry"
            return git_read(*argv)
        return read
    monkeypatch.setattr(wt.work,"_git_reader",checked)
    def detail():
        d = worktree_api(request_card,row["id"])
        assert d["merge"] == "Merged" and "equivalent" not in d and "distinct" not in d
        return d["dirty"]
    assert row["dirty"] is None and detail() is False
    (feature/"new").touch()
    assert detail() is True
    monkeypatch.setattr(wt.work,"_uncommitted",lambda git: None)
    assert detail() is None


def test_export_scope(repos, request_card, monkeypatch):
    root, main, _ = repos
    git(main,"remote","set-url","origin","https://github.com/sample/project.git")
    monkeypatch.setattr(prs,"snapshots",lambda *_: pytest.fail("remote PR update"))
    assert request_card(peers.EXPORT,headers=[(wt.HEADER,"1")])[0] == 403
    assert request_card(peers.EXPORT,headers=[(peers.HEADER,"1"),("Sec-Fetch-Site","same-origin")])[0] == 403
    assert server._validate_peer_relay_target("GET",peers.EXPORT) is None
    def read(suffix):
        code, cache, data = request_card(peers.EXPORT+suffix,headers=[(peers.HEADER,"1")])
        assert code == 200 and "no-store" in cache
        assert all(s not in data.decode() for s in [str(root),"cwd","session_action_revision","github.com","path_pattern"])
        value = json.loads(data)
        assert "revision" not in json.dumps({k:v for k,v in value.items() if k!="revision"})
        assert peers.project(value) == value
        return value
    result = read("")
    repo = next(r for r in result["repos"] if r["name"]=="launch")
    suffix = "?repo="+repo["id"]
    listing = read(suffix)
    assert listing["events"][0]["eventKey"] == repo["tip"]
    assert read(suffix+"&page="+listing["page"])["events"][0]["eventKey"] == repo["tip"]


def test_mail_grammar_and_headers(monkeypatch):
    runtime = object.__new__(peer_mail.PeerMailRuntime)
    captured = []
    monkeypatch.setattr(runtime,"_relay_dashboard",lambda *args: captured.append(args))
    for suffix in ("", "?repo="+RID, *("?repo="+RID+"&"+k+"="+RID for k in ("entry","page","before"))):
        target = peers.EXPORT+suffix
        runtime._handle_relay("sample","GET",target,{"Cookie":"x"},None)
        assert captured.pop() == ("GET",target,None)
        assert not peer_mail.validate_relay_target("HEAD",target)
        assert not peer_mail.validate_relay_target("POST",target)
    for bad in ("?", "?repo=0", "?repo="+"A"*32, "?repo="+RID+"&repo="+RID, "?peer=x", "?repo=%31"+RID[1:]):
        assert not peer_mail.validate_relay_target("GET",peers.EXPORT+bad)
        assert peers.local_path(peers.EXPORT+bad) is None
    assert not peer_mail.validate_relay_target("GET", peers.PEERS)


def test_subject_bound_to_current_recipient_and_project(tmp_path, monkeypatch):
    db = tmp_path / "fixture.sqlite3"
    with sqlite3.connect(db) as con:
        con.executescript("""
            CREATE TABLE projects(id INTEGER PRIMARY KEY, human_key TEXT);
            CREATE TABLE agents(id INTEGER PRIMARY KEY, project_id INT, name TEXT,
                program TEXT, model TEXT, task_description TEXT, last_active_ts TEXT);
            CREATE TABLE messages(id INTEGER PRIMARY KEY, sender_id INT, subject TEXT,
                created_ts TEXT, importance TEXT);
            CREATE TABLE message_recipients(message_id INT, agent_id INT);
            INSERT INTO projects VALUES (1,'current'), (2,'other');
            INSERT INTO agents VALUES
                (1,1,'Worker','codex','','','2026-01-02'),
                (2,2,'Worker','codex','','','2026-01-01');
            INSERT INTO messages VALUES (1,2,'Other task','2026-01-03','normal');
            INSERT INTO message_recipients VALUES (1,2);
        """)
    monkeypatch.setattr(server, "DB_PATH", str(db))
    monkeypatch.setattr(server, "_db", lambda: sqlite3.connect(db))
    monkeypatch.setattr(server, "_has_retired_at", lambda: False)
    monkeypatch.setattr(server, "_INSTRUCTION_MEMO", {})
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", object())

    def read(project):
        agents, mail = server.agentmail_state(instruction_names=["Worker"], instruction_project=project)
        return agents["Worker"]["mail_agent_id"], mail.get("Worker")

    assert read("current") == (1, None)
    assert read("other") == (1, None)
    # Change the winning registration without adding or deleting messages.
    with sqlite3.connect(db) as con:
        con.execute("UPDATE agents SET last_active_ts='2026-01-04' WHERE id=2")
    uid, instruction = read("other")
    assert uid == 2 and instruction["subject"] == "Other task"
    assert read("current") == (2, None)
    with sqlite3.connect(db) as con:
        con.execute("UPDATE agents SET last_active_ts='2026-01-05' WHERE id=1")
    uid, instruction = read("current")
    assert uid == 1 and instruction is None
    person = wt._person(dict(name="Worker", role="", act_state="work",
                             session_action_revision="r", instruction=instruction))
    idle = dict(person, name="Idle", state="wait", subject="Idle task")
    wire = peers.project(dict(repos=[], unassigned=[person, idle]))
    assert not person["subject"]
    assert [row["title"] for row in wire["activities"]] == ["Worker"]
    assert "Other task" not in json.dumps(wire) and "Idle task" not in json.dumps(wire)


def test_projection():
    windows = str(PureWindowsPath("C:/example"))
    for value in ("/private/example", "a '/root/file here'", windows, r"\\storage\item",
                  "https://example.test", "token=secret", "foo\nbar", "a/b"):
        assert peers._text(value) == ""
    assert peers._branch("topic/name") == "topic/name"
    assert not peers._branch("../escape")
    with pytest.raises(ValueError):
        peers.project(dict(page=RID,events=[{}]*41))


def test_fanout_and_references(monkeypatch):
    cfg = dict(peers={n:dict(mail_only=n=="mail") for n in ["first","second","third","mail"]})
    called = []
    def relay(cfg, peer, method, path, target, headers, body, timeout, **kwargs):
        assert (1.5 < timeout <= 3 if "?repo=" in path else timeout <= 1.5)
        expected = {"X-Orrery-Worktree-Tasks": "1"}
        if "&page=" in path:
            expected[peers.ACTORS] = "1"
        assert target == peers.EXPORT and headers == expected and not body
        name = next(k for k,v in cfg["peers"].items() if v is peer)
        called.append(name)
        assert name != "mail"
        uid = str(["first","second","third"].index(name)+2)*32
        tip = TIP if name != "third" else "d"*64
        if "page=" in path:
            assert path.endswith("&page="+uid)
            result = dict(page=uid,events=[dict(id=uid,eventKey=tip,actors=[
                dict(name="Sample",kind="visited",id=RID),dict(name="Sample",kind="reserved",id=RID)])])
        elif "repo=" in path:
            assert path.endswith("repo="+uid)
            result = dict(repo=uid,events=[dict(id=uid,eventKey=tip,kind="single",at=100,title="Task")],page=uid)
        else:
            result = dict(repos=[dict(id=uid,repoKey=KEY,tracking="main",name="Project",tip=tip,history_available=True)],
                          activities=[dict(id=uid,repo=uid,title="Task",agents=[dict(name="Sample",state="work")])])
        return 200,"application/json",json.dumps(peers.project(result)),[],None
    def read(suffix="", status=200):
        code,data = peers.collect(peers.PEERS+suffix,lambda:cfg,(),server._with_peer_relay_deadline,relay)
        assert code == status
        return data
    catalog = read()
    assert len(catalog["repos"]) == 1 and len(catalog["activities"]) == 3 and "mail" not in called
    suffix = "?repo="+catalog["repos"][0]["id"]
    listing = read(suffix)
    assert len(listing["events"]) == len(listing["tracks"]) == 2
    page = read(suffix+"&page="+listing["page"])
    assert [len(e["actors"]) for e in page["events"]] == [2,1]
    assert all(a["kind"]=="reserved" for a in page["events"][0]["actors"])
    read(suffix+"&entry="+listing["page"],409)
    cfg["peers"]["first"]["mail_only"] = True
    read(suffix,409)


@pytest.mark.parametrize("budget", [peers.LIMIT, 5000])
def test_shifted_pages_keep_every_actor(monkeypatch, budget):
    cfg = dict(peers={name:dict(mail_only=False, start=i) for i,name in enumerate(("newer","behind"))})
    def key(i):
        return f"{i:064x}"
    def fetch(cfg, name, suffix, *_):
        start = cfg["peers"][name]["start"]
        if not suffix:
            return dict(partial=False, activities=[], repos=[dict(id=RID, repoKey=KEY, tracking="main",
                        tip=key(start), history_available=True)])
        if "&" in suffix:
            start = int(suffix.rsplit("=",1)[1],16)
        rows = [dict(id=f"{i:032x}",eventKey=key(i),parentKey=key(i+1),title="Work "*20)
                for i in range(start,min(83,start+40))]
        if "&page=" in suffix:
            for row in rows:
                del row["title"], row["parentKey"]
                row.update(actors=[dict(id=RID,kind="visited",name="Test")])
        return dict(repo=RID,partial=False,events=rows,page=f"{start:032x}",
                    next=f"{start+40:032x}" if start+40<83 else None)
    monkeypatch.setattr(peers,"_fetch",fetch)
    monkeypatch.setattr(peers,"LIMIT",budget)
    def read(suffix):
        status, data = peers.collect(peers.PEERS+suffix,lambda:cfg,(),None,None)
        assert status == 200 and len(json.dumps(data)) <= budget
        return data
    path = "?repo="+read("")["repos"][0]["id"]
    seen, cursor = [], ""
    while True:
        page = read(path+cursor)
        keys = [r["eventKey"] for r in page["events"]]
        assert 0 < len(keys) <= 40 and page["tracks"][0]["keys"] == keys
        extra = read(path+"&page="+page["page"])
        assert extra["page"] == page["page"]
        assert [r["eventKey"] for r in extra["events"]] == keys
        for row in extra["events"]:
            assert len(row["actors"]) == (1 if row["eventKey"] == key(0) else 2)
        seen.extend(keys)
        assert len(seen) <= 83
        if not page["next"]:
            break
        cursor = "&before="+page["next"]
    assert seen == list(map(key,range(83)))


@pytest.mark.parametrize("limit",[peers.LIMIT,4000])
def test_alternate_beyond_first_page(monkeypatch,limit):
    monkeypatch.setattr(peers,"LIMIT",limit)
    answers, targets = {}, {}
    for name,start in (("first",1),("other",101)):
        rows = [dict(id=f"{i:032x}",eventKey=f"{i:064x}",parentKey=f"{i+1:064x}") for i in range(start,start+40)]
        targets[name] = RID, rows[0]["eventKey"], None
        answers[name] = dict(repo=RID,events=rows,partial=False,page=RID)
    first = peers._history("scope",RID,None,targets,answers)
    assert first["next"] and len(first["events"]) <= 40
    alt, = first["alternates"]
    assert alt["machine"] == "other" and list(peers._refs[alt["repo"]][4]) == ["other"]


def test_slow_and_unavailable():
    cfg = dict(peers={n:dict(mail_only=False,n=n) for n in ("ready","old","down","slow")})
    def relay(cfg, peer, *args, **kwargs):
        if peer["n"]=="slow":
            time.sleep(2)
        if peer["n"]=="down":
            raise ConnectionRefusedError
        return (404 if peer["n"]=="old" else 200),"application/json",json.dumps(
            peers.project(dict(repos=[],activities=[]))),[],None
    start = time.monotonic()
    status, result = peers.collect(peers.PEERS,lambda:cfg,(),server._with_peer_relay_deadline,relay)
    assert time.monotonic()-start < 1.95 and status == 200
    assert result["status"] == dict(old="unsupported",down="offline",slow="unavailable")


def test_long_history_gaps(monkeypatch):
    from datetime import timedelta
    today = datetime.now().replace(hour=10)
    rows = [dict(sha=f"{i:040x}",parents=[f"{i+1:040x}"] if i<119 else [],
                 ts=int((today-timedelta(days=i//4 if i<80 else 60+i//4)).timestamp()),title="Sample")
            for i in range(120)]
    monkeypatch.setattr(worktree_history,"_log",lambda git,start,n: rows[int(start,16):int(start,16)+n])
    snap = worktree_history.Snapshot((None,"repo",None,"main",rows[0]["sha"],None,KEY))
    page = snap.listing(None,rows[0]["sha"],RID)
    assert len(page["events"]) == 28
    seen = list(page["events"])
    while page["next"]:
        assert len(seen)<121
        code, page = snap.request(RID,"before",page["next"],None,time.monotonic()+1)
        assert code == 200
        seen.extend(page["events"])
    assert len(seen)==len({e["eventKey"] for e in seen})==120
    assert all(a["parentKey"]==b["eventKey"] for a,b in zip(seen,seen[1:]))


def test_peer_does_not_delay_local_or_expose_actions(phone):
    _, js, wait, _ = phone
    js("""OrreryMobileTerminal.close(); OrreryMobileGraph.show();
      const q=s=>document.querySelector(s), orig=window.fetch, calls=[];
      const repo={name:'Project',repoKey:'a'.repeat(64),tracking:'main',history_available:true};
      const event={id:'entry',eventKey:'b'.repeat(64),at:Math.floor(Date.now()/1000),title:'Change',kind:'single'};
      let finish;
      window.fetch=async (url,opts)=>{
        if(!url.startsWith('/view/worktrees'))return orig(url,opts);
        calls.push(url);
        if(url.endsWith('/peers'))return new Promise(resolve=>finish=()=>resolve(Response.json({
          v:2,repos:[{...repo,id:'remote'}],activities:[{repo:'remote',id:'checkout',machine:'Desk',
          title:'Remote job',agents:[{name:'TestBell',state:'work'}]}]})));
        if(url.includes('?repo=')){
          const remote=url.includes('repo=remote');
          if(url.includes('page='))return Response.json({page:'page',events:[{id:'entry',eventKey:event.eventKey,
            summary_complete:true,actors:[{id:remote?'b':'a',kind:'reserved',name:'TestBell',machine:remote?'Desk':''}]}]});
          return Response.json({page:'page',repo:remote?'remote':'local',base:'main',events:[event]});
        }
        if(url.includes('detail'))return Response.json({});
        return Response.json({v:2,repos:[{...repo,id:'local',trees:[{id:'a',title:'Local job',agents:[{name:'TestBell',state:'work'}]}]}]});
      };q('.wt-switch button:last-child').click()""")
    wait("q('.wt-current')?.textContent.includes('Local job')")
    js("finish()")
    wait("q('.wt-view').textContent.includes('Remote job')")
    assert js("document.querySelectorAll('.wt-current').length") == 2
    js("[...document.querySelectorAll('.wt-pick')].find(el=>el.textContent==='Remote job').click()")
    assert js("!q('.wt-detail button') && q('.wt-detail').textContent.includes('Desk')")
    wait("document.querySelectorAll('.wh-row .wt-face').length===2")
    assert js("document.querySelectorAll('.wh-row').length") == 1
    assert js("calls.filter(url=>url.includes('id=checkout')).length") == 0


@pytest.mark.parametrize("local", [True, False])
def test_late_catalog_and_newer_peer(phone, local):
    _, js, wait, _ = phone
    js("const available="+json.dumps(local)+""";
      OrreryMobileTerminal.close(); OrreryMobileGraph.show();
      const q=s=>document.querySelector(s), orig=window.fetch, calls=[];
      const repo={name:'Project',repoKey:'a'.repeat(64),tracking:'main'};
      const a={id:'a',eventKey:'A',at:Math.floor(Date.now()/1000),title:'Together',kind:'merge'};
      const b={...a,id:'b',eventKey:'B',parentKey:'A',title:'Newer'};
      const c={...a,id:'c',eventKey:'C',title:'Separate'};
      let finish;
      window.fetch=async (url,opts)=>{
        if(!url.startsWith('/view/worktrees'))return orig(url,opts);
        calls.push(url);
        if(url.endsWith('/peers'))return new Promise(resolve=>finish=()=>{
          if(!opts.signal.aborted)resolve(Response.json({v:2,activities:[],
            repos:[{...repo,id:'remote',history_available:true}]}));
        });
        if(url.includes('?repo=')){
          const remote=url.includes('repo=remote');
          if(url.includes('before='))return Response.json({repo:'remote',page:'q',events:[a],
            tracks:[{repo:'one',machine:'First',keys:['A']}]});
          if(url.includes('page=q'))return Response.json({page:'q',events:[{...a,bundle_count:1}]});
          if(url.includes('entry='))return Response.json({id:'a',eventKey:'A',summary_complete:true,
            children:[{...a,id:'child',eventKey:'child',title:'Inside',actors:remote?
              [{id:'actor',kind:'reserved',name:'TestBell',machine:'Desk'}]:[]}]});
          if(remote && available && url.includes('page='))return Response.json({page:'p',events:[b]});
          if(remote && available)return Response.json({page:'p',repo:'remote',next:'next',events:[b,c],tracks:[
            {repo:'one',machine:'First',keys:['B']},{repo:'two',machine:'Second',keys:['C']}]});
          if(url.includes('page='))return Response.json({page:'p',events:[{id:'a',eventKey:'A',
            bundle_count:1,summary_complete:true}]});
          return Response.json(remote?{page:'p',repo:'remote',events:[b,a,c],tracks:[
            {repo:'one',machine:'First',keys:['B','A']},{repo:'two',machine:'Second',keys:['C']}]}
            :{page:'p',repo:'local',events:[a]});
        }
        if(url.includes('detail'))return Response.json({});
        return Response.json({v:2,repos:[{...repo,history_available:available,id:'local',
          trees:[{id:'job',title:'Job',agents:[{name:'TestBell',state:'work'}]}]}]});
      };q('.wt-switch button:last-child').click()""")
    wait("!!q('.wt-current')")
    if not local:
        assert js("!q('.wt-history-link')")
        js("finish()")
    wait("!!q('.wh-count')")
    js("q('.wh-count').closest('button').click()")
    wait("!!q('.wh-child')")
    if local:
        js("finish()")
    wait("!!q('.wh-child .wt-face')")
    assert js("[...document.querySelectorAll('.wh-title')].map(el=>el.textContent)") == ['Newer','Together']
    assert js("q('.wh-child').textContent.includes('Inside')")
    assert js("q('.wt-history-link').textContent.includes('Separate history')")
    assert js("calls.some(url=>url.includes('repo=local'))") == local


def test_revision_probes_share_only_one_permission_scope():
    config = {"peers": {"test": {"mail_only": False}}}
    calls = []

    def relay(cfg, peer, method, path, *args, **kwargs):
        calls.append(path)
        return 200, "application/json", json.dumps({"v": 2, "revision": RID})

    def version():
        return peers.collect(peers.PEERS+"/revision", lambda: config, ("probe",),
                             server._with_peer_relay_deadline, relay)

    assert version() == version()
    assert calls == [peers.EXPORT+"/revision"]
    config["peers"]["test"]["mail_only"] = True
    assert version()[1]["status"] == {}
    assert len(calls) == 1


@pytest.mark.parametrize("remote", [False, True])
@pytest.mark.parametrize("case,second,subject,expected", [
    ("base", "", "", "TestWatt"), ("Merged", "Maps", "", "Maps"),
    ("Closed", "Maps", "Notebook", "Notebook"), ("ancestor", "Maps", "", "Maps"),
    ("newer", "Maps", "", "Maps"), ("equal", "Maps", "", "Previous job"),
    ("older", "Maps", "", "Previous job"),
])
def test_shared_checkout_uses_each_agents_own_role(phone, remote, case, second, subject, expected):
    open_branch = case in ("newer", "equal", "older")
    tree = dict(id=RID, is_base=case=="base", base_branch=False, merge=case if case in ("Merged","Closed") else "Unknown",
                not_on_base=case!="ancestor", updated=100, source="branch", title="Previous job", agents=[
                    dict(name="TestBell", state="work", role="Search" if open_branch else "Earlier",
                         subject="" if open_branch else "Search", role_updated_at=101),
                    dict(name="TestWatt", state="wait", role=second, subject=subject,
                         role_updated_at={"older":99,"equal":100}.get(case,101))])
    wt._activity_title(tree)
    repo = dict(id=RID, name="Project", trees=[tree], history_available=False)
    local = dict(v=2, revision=RID, repos=[] if remote else [repo])
    other = dict(v=2, revision=RID, repos=[], activities=[])
    if remote:
        wire = peers.project(dict(repos=[repo], unassigned=[]))
        assert peers.project(wire) == wire
        other.update(peers._catalog("fixture", {"Desk": wire}))
    _, js, wait, _ = phone
    js("const [local,other]="+json.dumps([local, other])+""";
      OrreryMobileTerminal.close(); OrreryMobileGraph.show();
      const orig=window.fetch, picks=()=>[...document.querySelectorAll('.wt-current .wt-pick')];
      window.fetch=async(url,opts)=>{
        if(!url.startsWith('/view/worktrees'))return orig(url,opts);
        if(url.includes('/detail'))return Response.json(local.repos[0].trees[0]);
        return Response.json(url.endsWith('/peers')?other:local);
      };
      document.querySelector('.wt-switch button:last-child').click()""")
    wait("picks().length===2")
    assert js("picks().map(p=>p.textContent)") == ["Search", expected]
    js("picks()[1].click()")
    assert js("document.querySelector('.wt-detail .wt-title').textContent") == expected
    js("""document.querySelector('.wt-search-toggle').click();
      const input=document.querySelector('.wt-search');
      input.value='Search';input.dispatchEvent(new Event('input'))""")
    assert js("picks().length") == 1


def test_alternate_only_history_link_opens(phone):
    _, js, wait, _ = phone
    js("""OrreryMobileTerminal.close(); OrreryMobileGraph.show();
      const orig=window.fetch, q=s=>document.querySelector(s), calls=[];
      window.fetch=async(url,opts)=>{
        if(!url.startsWith('/view/worktrees'))return orig(url,opts);
        calls.push(url);
        if(url.endsWith('/peers'))return Response.json({v:2,revision:'v',activities:[],
          repos:[{id:'group',name:'Project',history_available:true}]});
        if(!url.includes('?repo='))return Response.json({v:2,revision:'v',repos:[]});
        const alt=url.includes('repo=other'), key=alt?'C':'A';
        return Response.json({repo:alt?'other':'group',page:key,
          events:[{id:key,eventKey:key,at:Math.floor(Date.now()/1000),kind:'merge',title:alt?'Separate':'First'}],
          tracks:[{repo:key,machine:alt?'Second':'Main',keys:[key]}],
          alternates:alt?[]:[{repo:'other',machine:'Second'}]});
      };
      q('.wt-switch button:last-child').click()""")
    wait("q('.wt-history-link')?.textContent.includes('Second')")
    assert js("q('.wh-title').textContent") == "First"
    js("q('.wt-history-link').click()")
    wait("q('.wh-title')?.textContent==='Separate'")
    assert js("calls.includes('/view/worktrees/peers?repo=other')")



def test_serial_history_and_portrait_fallback(phone):
    _, js, wait, _ = phone
    js("""OrreryMobileTerminal.close(); OrreryMobileGraph.show();
      const q=s=>document.querySelector(s), orig=window.fetch, calls=[], images=[];
      const src=Object.getOwnPropertyDescriptor(HTMLImageElement.prototype,'src');
      Object.defineProperty(HTMLImageElement.prototype,'src',{...src,set(v){
        images.push(v);
        if(v.startsWith('/view/peer-relay/'))queueMicrotask(()=>this.dispatchEvent(new Event('error')));
        else src.set.call(this,v);
      }});
      let finish, busy=0, peak=0, aborted=0, hold=false;
      const stats=()=>['.wh-row','.wh-title'].map(s=>{
        const {x,y,height}=q(s).getBoundingClientRect();return [x,y,height]});
      window.fetch=async(url,opts)=>{
        if(!url.startsWith('/view/worktrees'))return orig(url,opts);
        if(url.endsWith('/peers'))return Response.json({v:2,revision:'v',
          activities:[{id:'job',repo:'one',title:'Example',machine:'Desk',
            agents:['TestPilot','TestBell'].map(name=>({name,state:'work'}))}],
          repos:['one','two'].map(id=>({id,name:id,history_available:true}))});
        if(!url.includes('?repo='))return Response.json({v:2,revision:'v',repos:[]});
        calls.push(url);peak=Math.max(peak,++busy);
        const params=new URL(url,location.href).searchParams, repo=params.get('repo');
        const page=params.get('page')||(params.has('before')?'old':'new');
        const key=repo+page, e={id:key,eventKey:key,at:Math.floor(Date.now()/1000)-(repo==='one'?0:10)
          -(page==='old'?100:0),title:key,kind:'merge',pr:123};
        if(params.has('page'))Object.assign(e,{external:'@example',
          actors:[{id:'past',name:'TestPilotPast',kind:'reserved',machine:'Desk'}]});
        await new Promise((resolve,reject)=>{
          if(hold)opts.signal.addEventListener('abort',()=>{aborted++;reject(Error())},{once:true});
          else if(params.has('page')&&!finish)finish=resolve;
          else setTimeout(resolve,25);
        });
        busy--;
        return Response.json({repo,page,events:[e],next:page==='new'?'more':null});
      };
      q('.wt-switch button:last-child').click()""")
    wait("!!finish && !!q('.wh-title') && !!q('.wh-sync') && !!q('.wt-current .initials')")
    assert js("images.includes('/view/peer-relay/Desk/view/portrait?name=TestPilot')")
    assert js("images.includes('/portraits/Bell.png')")
    assert js("q('.wt-current .initials').textContent") == "Te"
    before = js("stats()")
    js("finish()")
    wait("calls.length===8 && !q('.wh-sync') && !!q('.wh-external')")
    assert js("stats()") == before
    assert js("peak") == 1
    assert js("q('.wh-stack .initials').textContent") == "Te"
    assert not js("images.some(v=>v.includes('TestPilotPast'))")
    js("""q('.wt-switch button:first-child').click();hold=true;
      const host=document.createElement('div'),bar=document.createElement('div');
      document.body.append(host,bar);
      const view=OrreryWorktrees.mount({host,toolbar:bar,phone:true,change:()=>{}});
      view.switchTo(true)""")
    wait("calls.length===9")
    js("view.dispose();new Promise(r=>setTimeout(()=>r(true),80))")
    assert js("[aborted,calls.length]") == [1,9]


def test_picker_temporary_outage():
    for status, expected in [(503, "unavailable"), (404, "unsupported")]:
        assert peers._fetch({"peers":{"test":{}}}, "test", "?menu=", float("inf"),
                            lambda *_: (status, "", b""), None) == expected


def test_task_negotiation():
    page = dict(page=RID, base="main", root="a"*40, dag=[
        dict(oid="a"*40, parents=[], title="Original", task="目的", at=100)])
    assert "task" not in peers.project(page)["dag"][0]
    wire = peers.project(page, tasks=True)
    assert wire["dag"][0]["task"] == "目的"
    assert peers.project(wire, tasks=True) == wire
    current = dict(repos=[], unassigned=[dict(name="River", state="wait", waiting=2, revision=RID, role="")])
    assert not peers.project(current)["activities"]
    assert peers.project(current, tasks=True)["activities"][0]["agents"][0]["waiting"] == 2
