"""Launch admission on private Git repositories; no agent processes."""
from urllib.parse import urlsplit
from pathlib import Path
import shutil
import subprocess

import pytest

from dashboard import server, mobile_relay, worktrees
from dashboard.mobile_spawn import MobileSpawn, SpawnError
from test_mobile_spawn import CATALOG, payload
from test_unpushed_work import git, repository, commit


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    root = tmp_path.resolve() / "allowed"
    root.mkdir()
    monkeypatch.setenv("AGENTSTACK_SPAWN_ROOTS", str(root))
    monkeypatch.setenv("AGENTSTACK_WORKTREE_ROOT", str(root / "managed"))
    monkeypatch.setattr(server, "RUNTIME_DIR", root)
    agents = []
    monkeypatch.setattr(server, "_worktree_agents", lambda: agents)
    repo = repository(root)
    other = root / "other"
    git(repo, "worktree", "add", "-qb", "topic", str(other))
    git(repo, "worktree", "add", "-qb", "private", str(root.parent / "private"))
    commit(other, "feature")
    return repo, other, agents


def test_inventory_and_recheck(checkout, monkeypatch):
    repo, other, agents = checkout
    sub = repo / "nested"
    sub.mkdir()
    monkeypatch.setattr(worktrees.prs, "snapshots", lambda *_: pytest.fail("No PR refresh"))
    assert not server._spawn_worktrees(str(repo.parent)).get("choices")
    data = server._spawn_worktrees(str(sub))
    assert {r["path"] for r in data["choices"]} == {str(repo), str(other)}
    monkeypatch.setattr(worktrees, "_scan", lambda *_: pytest.fail("Duplicate scan"))
    assert server._spawn_worktrees(str(repo))["repo"] == data["repo"]
    row = next(r for r in data["choices"] if r["branch"] == "topic")
    choice = dict(mode="use", repo=data["repo"], branch="topic", sha=row["sha"], owners=[])
    def check():
        return server._verify_checkout(str(other), choice)
    commit(other, "next")
    assert check() is None
    agents.append(dict(name="TestAgent", session_action_revision="one", cwd=str(other), program="codex"))
    agents[0]["grants"] = [(str(repo), "main", None)]
    assert check()["owners"] == ["TestAgent"]
    agents[0]["grants"].append((str(other), "topic", None))
    assert check()["owners"] == ["TestAgent"]
    choice["owners"] = ["TestAgent:one"]
    assert check() is None
    git(other, "checkout", "-qb", "replacement")
    assert check()["error_code"] == "checkout_changed"
    shutil.rmtree(other)
    assert check()["error_code"] == "checkout_changed"


def test_remote_creation_bound_to_offer_and_receipt(checkout, monkeypatch):
    repo, other, _ = checkout
    sent = []
    def launch(options):
        request, error = server._spawn_request(options)
        assert not error
        assert server._verify_checkout(options["dir"], options["checkout"]) is None
        sent.append(request)
        return dict(ok=True, child_name="TestAgent")
    source = dict(CATALOG, worktree_picker=True, dirs=[dict(path=str(repo), label="Main")])
    service = MobileSpawn(lambda: source, launch, None, directories=lambda p,m:
                          server.spawn_directory_suggestions(p, mode=m), search=server.spawn_directory_search)
    catalog = service.catalog("peer", configurable=True)
    url = "/view/spawn/dirs?catalog=" + catalog["catalog"] + "&directory=0&worktrees=1"
    token, index, query, trees = mobile_relay.Handler._spawn_folder_query(urlsplit(url))
    data = service.folders("peer", token, index, query=query, trees=trees)
    assert data["create"] and data["base"] == "main"
    choice = dict(mode="create", repo=data["repo"], branch="main", sha=data["tip"], owners=[])
    value = dict(payload(catalog), checkout=choice, access_mode="full")
    for invalid in [dict(value, checkout=dict(choice,sha="a"*40)), dict(value,worktree=True),
                    dict(value, directory=234), dict(value,checkout=dict(choice,sha="HEAD"))]:
        with pytest.raises(SpawnError):
            service.launch("peer", invalid)
    with pytest.raises(SpawnError):
        service.launch("peer", dict(payload(catalog),checkout=choice), parent="TestParent",parent_id=3)
    commit(repo, "later")
    for _ in range(2):
        assert service.launch("peer", value)["state"] == "ready"
    request, = sent
    assert request["worktree"] and request["worktree_base"] == data["tip"] and request["full_access"]
    managed = repo.parent / "managed"
    assert not managed.exists()
    (repo / "unsaved").write_text("local")
    script = (Path(__file__).parents[1] / "hooks/spawn_child.sh").read_text()
    helper = script.split("maybe_create_worktree() {", 1)[1].split("\n}", 1)[0]
    subprocess.run(["bash", "-ec", "agentstack_record_spawn_phase() { :; }\n"
                    "maybe_create_worktree() {" + helper + "\n}\n"
                    "USE_WORKTREE=true; WORKTREE_BASE=$1; WORKTREE_BASE_REV=$2; "
                    'maybe_create_worktree TestAgent "$3"', "test", str(managed),
                    request["worktree_base"], str(repo)], check=True)
    created = managed / "TestAgent"
    assert git(created, "rev-parse", "HEAD").decode().strip() == data["tip"]
    assert git(created, "branch", "--show-current").decode().strip() == "exp/TestAgent"
    assert not (created / "unsaved").exists()
    assert server._verify_checkout(str(repo),dict(choice,sha="c"*40))["error_code"] == "checkout_changed"
    monkeypatch.setenv("AGENTSTACK_WORKTREE_ROOT", str(repo.parent.parent / "outside"))
    assert not server._spawn_worktrees(str(repo))["create"]
    assert server._verify_checkout(str(repo),choice)["error_code"] == "checkout_changed"


def test_loopback_picker(checkout):
    from _dashboard_http_fixture import dashboard_http_fixture
    from test_mobile_relay import serving

    repo, other, _ = checkout
    with serving(dashboard_http_fixture(server)) as port:
        data = mobile_relay.Upstream(port).spawn_directories(str(repo), "worktrees")
    assert {row["path"] for row in data["choices"]} == {str(repo), str(other)}
    choice = dict(mode="use", repo=data["repo"], branch="main", sha=data["tip"], owners=[])
    repo.rename(repo.with_name("previous"))
    repository(repo.parent)
    assert server._verify_checkout(str(repo), choice)["error_code"] == "checkout_changed"



@pytest.mark.parametrize("flags", [{}, {"worktree_picker": True, "runtime_mode": "fresh"}])
def test_unsupported_destination(flags, checkout):
    repo, _, _ = checkout
    source = dict(CATALOG, dirs=[dict(path=str(repo), label="Main")], **flags)

    def directories(path, mode):
        assert mode != "worktrees"
        return server.spawn_directory_suggestions(path, mode=mode)

    service = MobileSpawn(lambda: source, None, None, directories=directories,
                          search=server.spawn_directory_search)
    catalog = service.catalog("peer", configurable=True)
    assert not catalog.get("worktree_picker")
    assert service.folders("peer", catalog["catalog"], 0, trees=True) == {}
