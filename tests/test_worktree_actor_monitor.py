"""Offline actor evidence, monitor hot path and installer render contracts."""
import importlib
import json
import multiprocessing
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

from agentstack_mail import worktree_actors as actors
from dashboard import server

ROOT = Path(__file__).resolve().parents[1]
PROGRAMS = ("claude-code", "codex-cli", "antigravity", "dsh", "hermes")
MODELS = ("sonnet", "gpt", "gemini", "deepseek", "gpt")
NAMES = ("TestBohr", "TestBell", "TestWatt", "TestKepler", "TestFabre")


def monitor(monkeypatch, root, paths):
    sessions, agents, pending = {}, {}, {}
    index = SimpleNamespace(usable=True, project_by_name={}, by_name={})
    for i, (name, cwd) in enumerate(zip(NAMES, paths)):
        sessions[name] = dict(cwd=str(cwd), pane_pid=i+1, created=7, session_id=str(i))
        agents[name] = dict(program=PROGRAMS[i], model_raw=MODELS[i], mail_agent_id=i+1)
        pending[name] = (PROGRAMS[i], "", True, dict(agent_id=i+1, project_key="fixture"))
        index.project_by_name[name] = "fixture"
        index.by_name[name] = i+1
    monkeypatch.setenv("AGENTSTACK_RUNTIME_DIR", str(root))
    monkeypatch.setenv("AGENTSTACK_SPAWN_ROOTS", str(root))
    monkeypatch.setattr(server, "RUNTIME_DIR", str(root))
    monkeypatch.setattr(server, "_project_key", lambda: "fixture")
    monkeypatch.setattr(server._REGISTRATION_BATCH, "index", index, raising=False)
    monkeypatch.setattr(server, "_actor_visits", None)
    return sessions, agents, pending


def test_bundle_survives_retirement_and_restart(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    managed = tmp_path / "managed"
    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), "-c", "user.name=Fixture",
                                        "-c", "user.email=test@example.invalid", *args], text=True).strip()
    git("init", "-q", "-b", "main")
    git("commit", "-qm", "base", "--allow-empty")
    base = git("rev-parse", "HEAD")
    paths = [managed / str(i) for i in range(5)]
    branches = ["feat/ink-unified-draft-pr", "fix/ink-comment-voice", "fix/mobile-pin-draft-reconcile",
                "fix/mobile-attachment-mic", "fix/mobile-sticker-pill-voice"]
    for path, branch in zip(paths, branches):
        git("worktree", "add", "-q", "-b", branch, str(path), base)
    args = monitor(monkeypatch, tmp_path, paths)
    server._observe_worktrees(*args)
    for i, path in enumerate(paths):
        def reserve(release):
            actors.reservations(tmp_path, (repo,), managed, "fixture", i+1, NAMES[i],
                                PROGRAMS[i], MODELS[i], [(i+1, str(path / "file"))], release)
        reserve(False)
        git("-C", str(path), "commit", "-qm", "work", "--allow-empty")
        reserve(True)
    git("switch", "-qc", "bundle")
    merges = []
    for path, branch in zip(paths, branches):
        git("merge", "-q", "--no-ff", "-m", "part", branch)
        p1, p2 = git("rev-parse", "HEAD^1", "HEAD^2").splitlines()
        merges.append(dict(branch=branch, previous=0, merged=int(git("show", "-s", "--format=%ct")),
                           unique=set(git("rev-list", p1 + ".." + p2).splitlines()), base=base))
    git("switch", "-q", "main")
    git("merge", "-q", "--no-ff", "-m", "outer", "bundle")
    server._observe_worktrees({}, {}, {})
    for path in paths:
        git("worktree", "remove", str(path))
    importlib.reload(actors)
    rows = actors._load(tmp_path / actors.FILE)
    assert len(rows) == 10
    assert {r["actor"] for r in rows if r["kind"] == "visited"} == {
        r["actor"] for r in rows if r["kind"] == "reserved"}
    key = actors.repo_key(repo / ".git")
    hits = actors.match_bundle(rows, key, merges)
    assert [[r["agent"] for r in group] for group in hits] == [[name] for name in NAMES]
    assert all(group[0]["kind"] == "reserved" for group in hits)
    script = """
    global.window={OrreryLocalModelMakers:{},AGENTSTACK_DSH_ENABLED:true};
    require('./dashboard/network_node.js');
    const n=window.OrreryNetworkNode;
    console.log(JSON.stringify(JSON.parse(process.argv[1]).map(([r])=>[n.scientistOf(r.agent),n.providerKeyFor(r)])))
    """
    badges = json.loads(subprocess.check_output(["node", "-e", script, json.dumps(hits)], cwd=ROOT))
    assert badges == [[name[4:], badge] for name, badge in
                      zip(NAMES, ["anthropic", "openai", "google", "deepseek", "openai"])]
    missing = [r for r in rows if r["agent"] != NAMES[2]]
    assert list(map(bool, actors.match_bundle(missing, key, merges))) == [True, True, False, True, True]
    row = hits[0][0].copy()
    del row["end_sha"]
    assert actors.match_history([row], key, **merges[0]) == [row]
    assert not actors.match_history([row], key, **merges[1])
    assert not actors.match_history([row], "another", **merges[0])
    assert not actors.match_history([row], key, **dict(merges[0], previous=row["last_ts"]))
    assert not actors.match_history([row, dict(row, place="other")], key, **merges[0])


def test_monitor_generation_and_idle_io(tmp_path, monkeypatch):
    git = tmp_path / ".git"
    git.mkdir()
    (git / "HEAD").write_text("a" * 40)
    sessions, agents, pending = monitor(monkeypatch, tmp_path, [tmp_path] * 5)
    agents[NAMES[1]]["mail_agent_id"] = 99
    agents[NAMES[2]]["retired"] = True
    server._REGISTRATION_BATCH.index.project_by_name[NAMES[3]] = None
    sessions[NAMES[4]]["cwd"] = ""
    def tick():
        server._observe_worktrees(sessions, agents, pending)
    tick()
    with monkeypatch.context() as m:
        def unexpected(*args, **kwargs):
            raise AssertionError("idle I/O")
        for obj, attr in ((os, "stat"), (os, "lstat"), (os, "open"), (actors.fcntl, "flock"),
                          (os, "replace"), (subprocess, "Popen")):
            m.setattr(obj, attr, unexpected)
        for _ in range(100):
            tick()
    sessions[NAMES[0]]["pane_pid"] += 1
    tick()
    rows = actors._load(tmp_path / actors.FILE)
    assert [r["agent"] for r in rows] == [NAMES[0]] * 2
    assert all(r["kind"] == "visited" for r in rows)


def _writer(root, aid):
    actors.reservations(root, (root,), None, str(root), aid, "TestBohr", "dsh", "", [(1, "file")])


def test_two_processes_and_limits(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git/HEAD").write_text("a"*40)
    children = [multiprocessing.get_context("spawn").Process(target=_writer, args=(tmp_path, i))
                for i in (1, 2)]
    for child in children:
        child.start()
    for child in children:
        child.join(15)
        assert child.exitcode == 0
    path = tmp_path / actors.FILE
    rows = actors._load(path)
    assert len({r["actor"] for r in rows}) == 2
    monkeypatch.setattr(actors, "ROWS", 2)
    actors._save(path, rows + [dict(rows[0], kind="visited")])
    assert all(r["kind"] == "reserved" for r in actors._load(path))
    monkeypatch.setattr(actors, "LIMIT", path.stat().st_size - 1)
    actors._save(path, rows)
    assert len(actors._load(path)) == 1


def test_scratch_has_no_observation_target(tmp_path):
    source = (ROOT / "scripts/install.sh").read_text()
    script = source.split("emit_native_mail_env() {", 1)[1].split("\nPY\n}", 1)[0] + "\nPY\n"
    assert "AGENTSTACK_MAIL_ACTOR_RUNTIME" in script
    for name, extra in (("scratch", []), ("unset", ["", "roots", "managed"]),
                        ("service", [str(tmp_path), "roots", "managed"])):
        target = tmp_path / name
        subprocess.run(["bash", "-c", script, "render", str(target), "localhost", "1", "/",
                        str(tmp_path), "", *extra], check=True, env={"PYTHON_BIN": sys.executable})
        values = dict(line.split("=", 1) for line in target.read_text().splitlines())
        keys = ("RUNTIME", "ROOTS", "WORKTREES")
        actors = {k: v for k, v in values.items() if k.startswith("AGENTSTACK_MAIL_ACTOR_")}
        expected = dict(zip(("AGENTSTACK_MAIL_ACTOR_" + key for key in keys), extra))
        assert actors == (expected if name == "service" else {})


def test_pending_before_screen_detection(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git/HEAD").write_text("f" * 40)
    sessions, agents, pending = monitor(monkeypatch, tmp_path, [tmp_path] * 5)
    monkeypatch.setattr(server, "_display_tmux_identity", lambda: True)
    monkeypatch.setattr(server, "_observe_display_tmux", lambda: (sessions, True))
    monkeypatch.setattr(server, "agentmail_state", lambda **kw: (agents, {}))
    monkeypatch.setattr(server, "_process_tree_snapshot", lambda: None)
    monkeypatch.setattr(server, "_read_pane_commands", lambda *args: None)
    monkeypatch.setattr(server, "_tmux_row_state", lambda name, *_: ("", "", name != NAMES[4]))
    monkeypatch.setattr(server, "_resume_registration", lambda name, _: pending[name][3])
    monkeypatch.setattr(server, "_runtime_observations", lambda *args, **kwargs: ({}, {}))
    monkeypatch.setattr(server, "_stall_parent", lambda *args: None)
    sessions[NAMES[1]]["mail_disabled"] = "1"
    assert server._provider_stall_samples() == []
    assert not (tmp_path / actors.FILE).exists()
    assert server._provider_stall_samples([]) == []
    assert {r["agent"] for r in actors._load(tmp_path / actors.FILE)} == {NAMES[i] for i in (0, 2, 3)}
