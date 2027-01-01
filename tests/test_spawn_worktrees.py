"""Launch admission on private Git repositories; no agent processes."""
from urllib.parse import urlsplit
from pathlib import Path
import json
import os
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from dashboard import server, mobile_relay, worktrees
from dashboard.mobile_spawn import MobileSpawn, SpawnError
from test_mobile_spawn import CATALOG, payload
from test_unpushed_work import git, repository, commit


PC_MOUNT_JS = r"""
const fs = require('fs'), vm = require('vm');
class El {
  constructor(tag) {
    this.tagName = tag; this.children = []; this.attrs = new Map(); this.dataset = {};
    this.style = {}; this.className = ''; this.textContent = ''; this.hidden = false;
    this.value = ''; this.type = ''; this._selectedIndex = 0;
  }
  setAttribute(k, v) { this.attrs.set(k, String(v)); }
  getAttribute(k) { return this.attrs.has(k) ? this.attrs.get(k) : null; }
  append(...nodes) {
    for (const n of nodes) {
      if (n == null) continue;
      if (typeof n === 'object') n.parent = this;
      this.children.push(n);
    }
  }
  replaceChildren(...nodes) {
    this.children = nodes;
    for (const n of nodes) if (n && typeof n === 'object') n.parent = this;
    if (this.tagName === 'select') this._selectedIndex = nodes.length ? 0 : -1;
  }
  replaceWith(node) {
    const p = this.parent;
    if (!p) return;
    const i = p.children.indexOf(this);
    node.parent = p;
    p.children.splice(i, 1, node);
  }
  after(node) { this._after = node; node.parent = this.parent || null; }
  querySelectorAll(sel) {
    const out = [];
    const walk = n => {
      for (const c of n.children || []) {
        if (!c || typeof c !== 'object') continue;
        if (sel === '[aria-pressed]' && c.attrs && c.attrs.has('aria-pressed')) out.push(c);
        walk(c);
      }
    };
    walk(this);
    return out;
  }
  get options() { return this.children; }
  get selectedOptions() { return this._selectedIndex >= 0 ? [this.children[this._selectedIndex]] : []; }
  get selectedIndex() { return this._selectedIndex; }
  set selectedIndex(v) { this._selectedIndex = Number(v); }
}
class OptionEl {
  constructor(text, value) { this.textContent = text; this.value = String(value); this.tagName = 'option'; }
}
const document = {
  head: new El('head'),
  createElement: tag => new El(tag),
  createElementNS: (ns, tag) => new El(tag),
  createTextNode: text => ({textContent: text}),
};
const window = {};
const ctx = {document, window, Option: OptionEl, console};
vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), ctx, {filename: process.argv[1]});
const data = JSON.parse(fs.readFileSync(0, 'utf8'));
const after = new El('div');
ctx.window.OrrerySpawnWorktrees.mount(after, data, {
  machine: 'Fixture', portrait: () => '', select: () => {}, resize: () => {}, demo: () => false,
});
const texts = [];
const walk = n => {
  for (const c of n.children || []) {
    if (c instanceof El) {
      if (c.tagName === 'button') texts.push(c.textContent);
      walk(c);
    }
  }
};
walk(after._after);
process.stdout.write(JSON.stringify(texts));
"""


def pc_mount_buttons(data):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is unavailable")
    script = Path(__file__).resolve().parents[1] / "dashboard/spawn_worktrees.js"
    result = subprocess.run([node, "-e", PC_MOUNT_JS, str(script)],
                            input=json.dumps(data), capture_output=True, text=True, check=True)
    return json.loads(result.stdout)


def maybe_create_worktree(managed, base, repo, name="FixtureCurie"):
    script = (Path(__file__).parents[1] / "hooks/spawn_child.sh").read_text()
    helper = script.split("maybe_create_worktree() {", 1)[1].split("\n}", 1)[0]
    subprocess.run(["bash", "-ec", "agentstack_record_spawn_phase() { :; }\n"
                    "maybe_create_worktree() {" + helper + "\n}\n"
                    "USE_WORKTREE=true; WORKTREE_BASE=$1; WORKTREE_BASE_REV=$2; "
                    'maybe_create_worktree "$4" "$3"', "test", str(managed),
                    str(base), str(repo), name], check=True)


def install_spawn_stubs(monkeypatch):
    monkeypatch.setattr(server, "SPAWN_SCRIPT",
                        str(Path(__file__).resolve().parents[1] / "hooks/spawn_child.sh"))
    monkeypatch.setattr(server, "_project_key", lambda: "/fixture/project")
    monkeypatch.setattr(server, "_claude_catalog",
                        lambda: SimpleNamespace(error=None, source="fixture",
                                                models=["claude-sonnet-5"]))
    monkeypatch.setattr(server, "_claude_spawn_default_model", lambda: "claude-sonnet-5")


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
    outside = repo.parent.parent / "outside-managed"
    monkeypatch.setenv("AGENTSTACK_WORKTREE_ROOT", str(outside))
    assert server._spawn_worktrees(str(repo))["create"] is True
    assert server._verify_checkout(str(repo), choice) is None


def test_managed_root_outside_spawn_roots_creates_through_mobile_relay(tmp_path, monkeypatch):
    from _dashboard_http_fixture import dashboard_http_fixture
    from test_mobile_relay import serving

    base = tmp_path.resolve()
    allowed = base / "allowed"
    allowed.mkdir()
    repo = repository(allowed)
    managed = base / "managed"
    runtime = base / "runtime"
    runtime.mkdir()
    monkeypatch.setenv("AGENTSTACK_SPAWN_ROOTS", str(repo))
    monkeypatch.setenv("AGENTSTACK_WORKTREE_ROOT", str(managed))
    monkeypatch.setattr(server, "RUNTIME_DIR", str(runtime))
    agents = []
    monkeypatch.setattr(server, "_worktree_agents", lambda: agents)
    install_spawn_stubs(monkeypatch)
    source = {
        "providers": [{
            "id": "claude", "label": "Claude",
            "models": [{"id": "claude-sonnet-5", "default": True}],
            "harnesses": [{"id": "claude-code", "available": True, "default": True}],
        }],
        "dirs": [{"path": str(repo), "label": "Main"}],
        "worktree_picker": True,
    }
    with serving(dashboard_http_fixture(server)) as port:
        upstream = mobile_relay.Upstream(port)
        dry = []

        def launch(options):
            dry.append(upstream.spawn_agent({**options, "dry_run": True}))
            return {"ok": True, "child_name": "FixtureCurie"}

        service = MobileSpawn(lambda: source, launch, None,
                              directories=upstream.spawn_directories,
                              search=upstream.spawn_directory_search)
        catalog = service.catalog("peer", configurable=True)
        data = service.folders("peer", catalog["catalog"], 0, trees=True)
        assert data["create"] is True and data["base"] == "main"
        assert data.get("create_reason", "") == ""
        choice = dict(mode="create", repo=data["repo"], branch="main",
                      sha=data["tip"], owners=[])
        value = {
            "catalog": catalog["catalog"], "receipt": "b" * 32, "model": 0, "directory": 0,
            "harness": "claude-code", "task": "Check worktree", "role": "",
            "effort": None, "computer": False, "browser": False, "checkout": choice,
        }
        assert server._verify_checkout(str(repo), choice) is None
        assert service.launch("peer", value)["state"] == "ready"
        assert len(dry) == 1 and dry[0].get("ok") is True and dry[0].get("dry_run") is True
        assert dry[0].get("worktree") is True
        argv = dry[0]["argv"]
        assert "--worktree" in argv and "--worktree-base" in argv
        assert argv[argv.index("--worktree-base") + 1] == data["tip"]

        maybe_create_worktree(managed, data["tip"], repo)
        created = managed / "FixtureCurie"
        assert created.is_dir() and not created.is_relative_to(allowed)
        assert git(created, "rev-parse", "HEAD").decode().strip() == data["tip"]
        assert git(created, "branch", "--show-current").decode().strip() == "exp/FixtureCurie"

        listed = server._spawn_worktrees(str(repo))
        assert listed["create"] is True
        assert str(created) not in {row["path"] for row in listed["choices"]}
        assert server._spawn_worktrees(str(created)) == {}
        assert service.catalog("peer", configurable=True)["directories"][0]["path"] == str(repo)
        use_choice = dict(mode="use", repo=listed["repo"], branch="exp/FixtureCurie",
                          sha=data["tip"], owners=[])
        assert server._verify_checkout(str(created), use_choice)["error_code"] == "checkout_changed"
        blocked = upstream.spawn_agent({
            "provider": "claude", "model": "claude-sonnet-5", "task": "Try managed",
            "dir": str(created), "standalone": True, "headless": True, "dry_run": True,
        })
        assert blocked.get("ok") is False and blocked.get("error_code") == "launch_directory"


@pytest.mark.parametrize("kind", ["relative", "dotdot", "symlink", "file", "syncthing", "obsidian", "unwritable"])
def test_creation_rejects_invalid_managed_roots(checkout, monkeypatch, kind):
    repo, _, _ = checkout
    base = repo.parent.parent
    if kind == "relative":
        value, expected = "relative-managed", "absolute"
    elif kind == "dotdot":
        value, expected = str(repo.parent / ".." / "managed-dots"), ".."
    elif kind == "symlink":
        target = base / "managed-target"
        target.mkdir()
        link = base / "managed-link"
        link.symlink_to(target, target_is_directory=True)
        value, expected = str(link), "symlink"
    elif kind == "file":
        target = base / "managed-file"
        target.write_text("not a folder")
        value, expected = str(target), "not a directory"
    elif kind == "syncthing":
        target = base / "Syncthing" / "worktrees"
        target.mkdir(parents=True)
        value, expected = str(target), "syncthing"
    elif kind == "obsidian":
        target = base / "Obsidian" / "worktrees"
        target.mkdir(parents=True)
        value, expected = str(target), "obsidian"
    else:
        target = base / "readonly-managed"
        target.mkdir()
        target.chmod(0o555)
        value, expected = str(target), "writable"
    monkeypatch.setenv("AGENTSTACK_WORKTREE_ROOT", value)
    try:
        data = server._spawn_worktrees(str(repo))
        assert data["create"] is False
        assert expected in data["create_reason"].lower()
        choice = dict(mode="create", repo=data["repo"], branch=data["base"],
                      sha=data["tip"], owners=[])
        assert server._verify_checkout(str(repo), choice)["error_code"] == "checkout_changed"
    finally:
        if kind == "unwritable":
            (base / "readonly-managed").chmod(0o755)


def test_creation_rejects_repo_outside_spawn_roots_and_managed_folder_use(checkout, monkeypatch):
    repo, _, _ = checkout
    base = repo.parent.parent
    outside = repository(base)
    data = server._spawn_worktrees(str(outside))
    assert data == {}
    assert server._verify_checkout(str(outside), dict(
        mode="create", repo="a" * 32, branch="main", sha="a" * 40, owners=[]))["error_code"] == "checkout_changed"

    managed = base / "managed-existing"
    managed.mkdir()
    linked = managed / "existing"
    git(repo, "worktree", "add", "-qb", "managed-topic", str(linked))
    monkeypatch.setenv("AGENTSTACK_WORKTREE_ROOT", str(managed))
    listed = server._spawn_worktrees(str(repo))
    assert listed["create"] is True
    assert str(linked) not in {row["path"] for row in listed["choices"]}
    assert server._spawn_worktrees(str(linked)) == {}
    choice = dict(mode="use", repo=listed["repo"], branch="managed-topic",
                  sha=git(linked, "rev-parse", "HEAD").decode().strip(), owners=[])
    assert server._verify_checkout(str(linked), choice)["error_code"] == "checkout_changed"


def test_pc_mount_shows_new_from_when_managed_root_is_outside_spawn_roots(checkout, monkeypatch):
    repo, _, _ = checkout
    monkeypatch.setenv("AGENTSTACK_WORKTREE_ROOT", str(repo.parent.parent / "outside-managed"))
    data = server._spawn_worktrees(str(repo))
    assert data["create"] is True
    texts = pc_mount_buttons(data)
    assert any(text.startswith("New from ") for text in texts), texts


def test_mobile_listing_passes_create_reason_when_creation_is_blocked(checkout, monkeypatch):
    repo, _, _ = checkout
    base = repo.parent.parent
    target = base / "managed-target"
    target.mkdir()
    link = base / "managed-link"
    link.symlink_to(target, target_is_directory=True)
    monkeypatch.setenv("AGENTSTACK_WORKTREE_ROOT", str(link))
    source = dict(CATALOG, worktree_picker=True, dirs=[dict(path=str(repo), label="Main")])
    service = MobileSpawn(lambda: source, None, None,
                          directories=lambda p, m: server.spawn_directory_suggestions(p, mode=m),
                          search=server.spawn_directory_search)
    catalog = service.catalog("peer", configurable=True)
    data = service.folders("peer", catalog["catalog"], 0, trees=True)
    assert data["create"] is False
    assert "symlink" in data["create_reason"].lower()


def launch_through_script(monkeypatch, tmp_path, repo, script_name, *,
                          checkout=True, on_register=None):
    runtime = tmp_path / "launch-runtime"
    runtime.mkdir(exist_ok=True)
    here = tmp_path / "launch-here"
    here.mkdir(exist_ok=True)
    monkeypatch.setattr(server, "RUNTIME_DIR", str(runtime))
    monkeypatch.setattr(server, "HERE", str(here))
    monkeypatch.setattr(server, "_project_key", lambda: "/fixture/project")
    monkeypatch.setattr(server, "_spawn_name_status", lambda _: "available")
    monkeypatch.setattr(server, "_tmux_run",
                        lambda *a, **k: SimpleNamespace(returncode=0, stdout="", stderr=""))
    monkeypatch.setattr(server.time, "sleep", lambda _: None)
    monkeypatch.setattr(server, "_spawn_launch_record", lambda *a, **k: None)
    monkeypatch.setattr(server, "_write_annotation", lambda *a, **k: {"ok": True})
    monkeypatch.setattr(server, "_record_name_substitution", lambda *a, **k: None)
    monkeypatch.setattr(server, "_failed_spawn_cleanup", lambda *a, **k: True)
    state = {"swapped": False}

    def mcp(method, args, timeout=15):
        if method == "register_agent":
            if on_register and not state["swapped"]:
                state["swapped"] = True
                on_register(runtime)
            return {"ok": True, "data": {
                "id": 73, "name": args["name"], "registration_token": "fixture-token"}}
        return {"ok": True, "data": {}}

    monkeypatch.setattr(server, "_mcp_call", mcp)
    launched = []
    real_popen = subprocess.Popen

    def popen(args, **kwargs):
        if isinstance(args, (list, tuple)) and os.path.basename(str(args[0])) in (
                "spawn_child.sh", "spawn_gemini_preregistered.sh"):
            launched.append((args, kwargs))
            return None
        return real_popen(args, **kwargs)

    monkeypatch.setattr(server.subprocess, "Popen", popen)
    data = server._spawn_worktrees(str(repo))
    is_gemini = script_name == "spawn_gemini_preregistered.sh"
    provider = "gemini" if is_gemini else "claude"
    program = "antigravity" if is_gemini else "claude-code"
    payload = {
        "standalone": True, "name": "Fixture-Curie", "task": "Check worktree",
        "dir": str(repo), "provider": provider, "model": "fixture-model",
    }
    if checkout:
        payload["checkout"] = dict(mode="create", repo=data["repo"], branch=data["base"],
                                   sha=data["tip"], owners=[])
    else:
        payload.update(worktree=True, worktree_base=data["tip"])
    spec = server.SpawnLaunchSpec(
        provider=provider, program=program, model="fixture-model",
        script=str(Path(__file__).resolve().parents[1] / "hooks" / script_name),
        task_mail=not is_gemini)
    result = server.spawn_with_launch_spec(payload, spec)
    return result, launched, runtime


@pytest.mark.parametrize("script", ["spawn_child.sh", "spawn_gemini_preregistered.sh"])
@pytest.mark.parametrize("root_case", ["tilde", "tilde-double-slash", "no-home"])
def test_create_checkout_launches_with_the_inspected_worktree_root(
        checkout, monkeypatch, tmp_path, script, root_case):
    repo, _, _ = checkout
    base = repo.parent.parent
    if root_case in ("tilde", "tilde-double-slash"):
        home = base / "home"
        home.mkdir()
        monkeypatch.setenv("HOME", str(home))
        raw = "~/worktrees" if root_case == "tilde" else "~//worktrees"
        monkeypatch.setenv("AGENTSTACK_WORKTREE_ROOT", raw)
        expected = str(home / "worktrees")
    else:
        monkeypatch.delenv("AGENTSTACK_HOME", raising=False)
        monkeypatch.delenv("AGENTSTACK_WORKTREE_ROOT", raising=False)
        install = base / "install"
        (install / "hooks").mkdir(parents=True)
        monkeypatch.setattr(server, "HOOKS_DIR", str(install / "hooks"))
        expected = str(install / "worktrees")
    root, reason = server._worktree_creation_root()
    assert reason == "" and root == expected
    result, launched, _ = launch_through_script(monkeypatch, tmp_path, repo, script)
    assert result["ok"] is True
    assert len(launched) == 1
    args, kwargs = launched[0]
    assert args[0].endswith(script)
    assert kwargs["env"]["AGENTSTACK_WORKTREE_ROOT"] == expected


@pytest.mark.parametrize("script", ["spawn_child.sh", "spawn_gemini_preregistered.sh"])
def test_plain_worktree_launch_keeps_existing_worktree_root_env(
        checkout, monkeypatch, tmp_path, script):
    repo, _, _ = checkout
    base = repo.parent.parent
    home = base / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("AGENTSTACK_WORKTREE_ROOT", "~/worktrees")
    result, launched, _ = launch_through_script(
        monkeypatch, tmp_path, repo, script, checkout=False)
    assert result["ok"] is True
    assert len(launched) == 1
    _, kwargs = launched[0]
    assert kwargs["env"]["AGENTSTACK_WORKTREE_ROOT"] == "~/worktrees"


@pytest.mark.parametrize("script", ["spawn_child.sh", "spawn_gemini_preregistered.sh"])
def test_create_checkout_rechecks_root_before_launch_and_cleans_up(
        checkout, monkeypatch, tmp_path, script):
    repo, _, _ = checkout
    base = repo.parent.parent
    managed = base / "race-managed"
    managed.mkdir()
    target = base / "race-target"
    target.mkdir()
    monkeypatch.setenv("AGENTSTACK_WORKTREE_ROOT", str(managed))

    def swap(runtime):
        (runtime / "agent_token_Fixture-Curie").write_text("owner-token")
        managed.rmdir()
        managed.symlink_to(target, target_is_directory=True)

    result, launched, runtime = launch_through_script(
        monkeypatch, tmp_path, repo, script, on_register=swap)
    assert result["ok"] is False
    assert result.get("error_code") == "launch_directory"
    assert result.get("registration_retained") is True
    assert "symlink" in result["error"].lower()
    assert launched == []
    assert not list((runtime / "spawn-tokens").glob("*.token"))
    assert (runtime / "agent_token_Fixture-Curie").read_text() == "owner-token"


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
