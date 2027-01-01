"""Real Git with a synthetic pane and no live services."""
import os
import signal
import time
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from dashboard import worktree_git_ops as ops

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def harness(tmp_path, monkeypatch):
    base = tmp_path.resolve()
    runtime = base / "runtime"
    runtime.mkdir(mode=0o700)
    shim = base / "bin/git-shim"
    shim.mkdir(parents=True)
    shutil.copy(ROOT / "bin/git-shim/git", shim)
    (shim / ".python").symlink_to(sys.executable)
    helper = base / "dashboard"
    helper.mkdir()
    for mod in (ops, ops.actors):
        shutil.copy(mod.__file__, helper)
    pane = shim.parent / "tmux"
    pane.write_text(f"#!/bin/sh\necho 'Example 123 $1 456 {os.getpid()}'\n")
    pane.chmod(0o700)
    allowed = base / "allowed"
    allowed.mkdir()
    repo = allowed / "repo"
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "AGENTSTACK_"))}
    env.update(PATH=f"{shim}:{shim.parent}:{env['PATH']}", HOME=str(base),
               AGENT_NAME="Example", TMUX_PANE="%1", AGENTSTACK_PROJECT_KEY="test",
               AGENTSTACK_RUNTIME_DIR=str(runtime), GIT_CONFIG_NOSYSTEM="1",
               GIT_AUTHOR_NAME="Writer", GIT_AUTHOR_EMAIL="writer@example.org",
               GIT_COMMITTER_NAME="Operator", GIT_COMMITTER_EMAIL="operator@example.org")

    def run(*args, cwd=repo, ok=True, **extra):
        proc = subprocess.run(["git", *args], env={**env, **extra}, cwd=cwd,
                              capture_output=True, timeout=15)
        assert (proc.returncode == 0) == ok, proc.stderr
        return proc.stdout.decode().strip()

    run.env = env
    run("init", "-b", "main", str(repo), cwd=base)
    monkeypatch.setattr(ops, "_snapshot", None)
    ops.publish(runtime, {"Example": ("test", 1, (123, "$1", "456", os.getpid()),
                "", "codex", "model", "", "", None)}, lambda: [allowed], lambda: allowed)
    return run, repo, runtime


def test_commit_merge_worktree_and_private_storage(harness):
    git, repo, runtime = harness
    git("commit", "--allow-empty", "-m", "secret-message", "--trailer", "Test: unchanged")
    assert git("log", "-1", "--format=%an %B") == "Writer secret-message\n\nTest: unchanged"
    feature = repo.parent / "topic"
    git("worktree", "add", "-b", "topic", str(feature))
    git("-C", str(feature), "commit", "--allow-empty", "-m", "more")
    git("merge", "--no-ff", "topic", "-m", "merge")
    path = runtime / ops.OPS
    rows = ops.read(runtime, repo / ".git")
    assert sorted(r["kind"] for r in rows) == ["committed", "committed", "merged"]
    assert next(r for r in rows if r["kind"] == "merged")["head_sha"] == git("rev-parse", "HEAD")
    assert path.stat().st_mode & 0o777 == 0o600
    assert not any(x in path.read_text() for x in (str(repo), "secret-message", "unchanged", "topic"))
    ops.save(runtime, rows)
    assert len(ops.read(runtime, repo / ".git")) == 3
    git("commit", "-m", "empty", ok=False)
    git("commit", "--allow-empty", "-m", "unknown", AGENT_NAME="Other")
    assert len(ops.read(runtime, repo / ".git")) == 3


def test_am_and_conflict(harness):
    git, repo, runtime = harness
    git("commit", "--allow-empty", "-m", "start")
    git("switch", "-c", "topic")
    (repo / "file").write_text("first\n")
    git("add", "file")
    git("commit", "-m", "first")
    patch = repo.parent / "change.patch"
    patch.write_text(git("format-patch", "-1", "--stdout") + "\n")
    git("switch", "main")
    git("am", str(patch))
    applied = [r["head_sha"] for r in ops.read(runtime, repo / ".git") if r["kind"] == "applied"]
    assert applied == [git("rev-parse", "HEAD")]
    (repo / "file").write_text("left")
    git("commit", "-am", "left")
    git("switch", "topic")
    (repo / "file").write_text("right")
    git("commit", "-am", "right")
    before = (runtime / ops.OPS).read_bytes()
    git("merge", "main", ok=False)
    assert (runtime / ops.OPS).read_bytes() == before


def test_denied_and_redirected_checkout(harness):
    git, repo, runtime = harness
    outside = runtime.parent / "outside"
    git("init", str(outside))
    link = repo.parent / "alias"
    link.symlink_to(outside)
    git("-C", str(link), "commit", "--allow-empty", "-m", "outside")
    git("commit", "--allow-empty", "-m", "unverified", TMUX_PANE="")
    assert not (runtime / ops.OPS).exists()


def test_launch_routes():
    for path in [*ROOT.glob("bin/agent-start*"), *ROOT.glob("hooks/spawn*.sh"),
                 ROOT / "scripts/install.sh", ROOT / "bin/git-shim/git"]:
        subprocess.run(["bash", "-n", path], check=True)
        assert "git-shim" in path.read_text() or path.name == "git"
    child = (ROOT / "hooks/spawn_child.sh").read_text()
    assert 'export PATH=$git_shim_path:' in child and '$command" || return' in child
    assert child.count('"$CHILD_WORKSPACE_PRELUDE"') >= 3
    assert "dsh:?*|hermes:?*" in child
    install = (ROOT / "scripts/install.sh").read_text()
    assert 'install -m 755 "$REPO_ROOT/bin/git-shim/git"' in install
    assert '"$BIN_DIR/git-shim/.python"' in install


def test_cherry_pick_revert_rebase_and_explicit_paths(harness):
    git, repo, runtime = harness
    git("--git-dir", str(repo / ".git"), "--work-tree", str(repo),
        "commit", "--allow-empty", "-m", "start")
    git("switch", "-c", "topic")
    (repo / "a").write_text("first")
    git("add", "a")
    git("commit", "-m", "topic")
    git("switch", "main")
    git("cherry-pick", "topic")
    git("revert", "--no-edit", "HEAD")
    git("switch", "topic")
    git("commit", "--allow-empty", "-m", "next")
    git("rebase", "main")
    assert {r["kind"] for r in ops.read(runtime, repo / ".git")} == {
        "committed", "picked", "reverted", "rebased"}


def test_uncertain_git_update_is_not_attributed(harness):
    git, repo, runtime = harness
    git("commit", "--allow-empty", "-m", "start")
    row, = ops.read(runtime, repo / ".git")
    old = row["head_sha"]
    ops.record(runtime, row, row, dict(row, head_sha="a"*40), "commit", [(old, "b"*40, "commit")])
    assert ops.read(runtime, repo / ".git") == [row]


def test_binding_scope_refresh_expiry_and_no_role(harness, monkeypatch):
    git, repo, runtime = harness
    roster = {"Example": ("test", 1, (123, "$1", "456", os.getpid()),
                          "", "codex", "model", "", "", None)}
    path = runtime / ops.BINDINGS
    original, = ops.actors._load(path)
    ops.publish(runtime, roster, lambda: [runtime], lambda: runtime)
    changed, = ops.actors._load(path)
    assert changed["scope"] != original["scope"]
    git("commit", "--allow-empty", "-m", "scope")
    assert not (runtime / ops.OPS).exists()
    ops.publish(runtime, roster, lambda: [repo.parent], lambda: repo.parent)
    original["published_at"] -= ops.TTL
    ops.actors._save(path, [original])
    git("commit", "--allow-empty", "-m", "expired")
    assert not (runtime / ops.OPS).exists()
    with monkeypatch.context() as clock:
        clock.setattr(ops.time, "time", lambda: original["published_at"] + ops.TTL / 4)
        # Clock rollback must not pin a future publication.
        ops.publish(runtime, roster, lambda: [repo.parent], lambda: repo.parent)
    ops.publish(runtime, roster, lambda: [repo.parent], lambda: repo.parent)
    git("commit", "--allow-empty", "-m", "fresh")
    record, = ops.actors._load(runtime / ops.OPS)
    assert "role" not in record and "role" not in ops.actors._load(path)[0]
    ops.actors._save(runtime / ops.OPS, [dict(record, role="private text")])
    ops.save(runtime, [record])
    assert "private text" not in (runtime / ops.OPS).read_text()


def test_external_worktree_needs_both_pointers(harness):
    git, repo, runtime = harness
    git("commit", "--allow-empty", "-m", "base")
    outside = runtime.parent / "external"
    git("worktree", "add", "-b", "external", str(outside))
    git("-C", str(outside), "commit", "--allow-empty", "-m", "allowed")
    records = ops.read(runtime, repo / ".git")
    assert git("-C", str(outside), "rev-parse", "HEAD") in {r["head_sha"] for r in records}
    fake = outside.with_name("fake")
    fake.mkdir()
    shutil.copy(outside / ".git", fake)
    git("-C", str(fake), "commit", "--allow-empty", "-m", "one-way")
    alias = outside.with_name("alias")
    alias.symlink_to(outside)
    git("-C", str(alias), "commit", "--allow-empty", "-m", "alias")
    git("init", str(fake.parent / "independent"))
    git("-C", str(fake.parent / "independent"), "commit", "--allow-empty", "-m", "unregistered")
    assert ops.read(runtime, repo / ".git") == records


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGHUP])
def test_forward_and_reap_without_retry(harness, sig):
    git, repo, runtime = harness
    binary = runtime.parent / "bin/git"
    binary.write_text(f"""#!/bin/bash
if [[ $1 != commit ]]; then exec "{shutil.which('git')}" "$@"; fi
trap 'exit 42' TERM HUP
echo $$ >> "$HOME/attempts"
for ((i=0;i<120;i++)); do sleep .05; done
exit 1
""")
    binary.chmod(0o700)
    attempts = runtime.parent / "attempts"
    with subprocess.Popen(["git", "commit"], cwd=repo, env=git.env) as proc:
        try:
            deadline = time.monotonic() + 5
            while not attempts.exists() and time.monotonic() < deadline:
                time.sleep(.02)
            proc.send_signal(sig)
            assert proc.wait(timeout=5) == 42
            pid, = attempts.read_text().splitlines()
            with pytest.raises(ProcessLookupError):
                os.kill(int(pid), 0)
        finally:
            if proc.poll() is None:
                proc.kill()


def test_broken_python_before_launch_runs_git_once(harness):
    git, repo, runtime = harness
    python = runtime.parent / "bin/git-shim/.python"
    python.unlink()
    python.write_text("#!/bin/sh\nexit 77\n")
    python.chmod(0o700)
    git("commit", "--allow-empty", "-m", "once")
    assert git("rev-list", "--count", "HEAD") == "1"
    assert not (runtime / ops.OPS).exists()


def test_reserved_goal(harness):
    git, repo, runtime = harness
    git("commit", "--allow-empty", "-m", "base")
    ops.actors.reservations(runtime, (repo.parent,), None, "test", 1, "Example", "codex",
                            "model", [(1, str(repo / "example.txt"))], reason="Task: 画像を表示する")
    git("commit", "--allow-empty", "-m", "Render image")
    assert any(r.get("task") == "画像を表示する" and r["head_sha"] == git("rev-parse", "HEAD")
               for r in ops.read(runtime, repo / ".git"))
    assert not ops.actors.task_title("private reason")
    assert not ops.actors.task_title("Task: /secret")
