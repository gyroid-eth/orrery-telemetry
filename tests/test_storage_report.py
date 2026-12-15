"""Read-only storage reports must preserve uncertainty and working state."""
import importlib.util
import json
from pathlib import Path
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("storage_report", ROOT / "scripts/storage-report.py")
reporter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reporter)


@pytest.fixture(autouse=True)
def isolated_git_config(tmp_path_factory, monkeypatch):
    """Keep host Git settings out of the fixtures.

    The reporter skips git status when any external filter is configured, so a
    host-wide one (Git LFS on a CI runner) changes what these tests see.
    """
    home = tmp_path_factory.mktemp("git-home")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    real_run = subprocess.run

    def run(args, **kwargs):
        # reporter.command drops GIT_* variables, so restore this one per call.
        if kwargs.get("env") is not None:
            kwargs["env"] = {**kwargs["env"], "GIT_CONFIG_NOSYSTEM": "1"}
        return real_run(args, **kwargs)

    monkeypatch.setattr(subprocess, "run", run)


def git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True, text=True).stdout


def test_report_preserves_dirty_locked_worktree_and_index(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init")
    git(repo, "config", "user.name", "Storage fixture")
    git(repo, "config", "user.email", "storage@example.invalid")
    (repo / "tracked").write_text("before\n")
    git(repo, "add", "tracked")
    git(repo, "commit", "-m", "fixture")
    linked = tmp_path / "linked tree"
    git(repo, "worktree", "add", "--detach", str(linked))
    git(repo, "worktree", "lock", "--reason", "running build", str(linked))
    (linked / "tracked").write_text("after\n")
    (linked / "untracked").write_text("keep\n")
    (linked / "src").mkdir()
    index = Path(git(linked, "rev-parse", "--path-format=absolute", "--git-path", "index").strip())
    before = (index.read_bytes(), index.stat().st_mtime_ns)
    report = reporter.worktrees(repo, [{"name": "FixtureAgent", "running": True, "cwd": str(linked / "src")}])
    row = next(row for row in report["worktrees"] if row["path"] == str(linked))
    assert row["allocated_bytes"] > 0
    assert row["git_worktree"]["locked"] == "running build"
    assert "detached" in row["git_worktree"]
    assert row["git_status"] is not None, row.get("git_status_reason")
    assert " M tracked" in row["git_status"]
    assert "?? untracked" in row["git_status"]
    assert row["running_agents"]["matches"] == [{"name": "FixtureAgent", "cwd": str(linked / "src")}]
    assert (index.read_bytes(), index.stat().st_mtime_ns) == before
    assert (linked / "untracked").read_text() == "keep\n"


def test_missing_worktree_retains_prunable_reason(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init")
    git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "--allow-empty", "-m", "fixture")
    linked = tmp_path / "gone"
    git(repo, "worktree", "add", "--detach", str(linked))
    (linked / ".git").unlink()
    linked.rmdir()
    report = reporter.worktrees(repo, None)
    row = next(row for row in report["worktrees"] if row["path"] == str(linked))
    assert "prunable" in row["git_worktree"]
    assert row["allocated_bytes"] is None
    assert row["git_status"] is None
    assert row["git_status_reason"] == "worktree_unavailable"
    assert row["running_agents"] == {"status": "unknown", "matches": []}
    assert str(linked) in git(repo, "worktree", "list")


def test_archive_configuration_is_data_not_shell(tmp_path):
    marker = tmp_path / "must-not-exist"
    env_file = tmp_path / "service.env"
    archive = tmp_path / "archive with spaces # and = signs"
    env_file.write_text(f"UNRELATED=$(touch {marker})\nAGENTSTACK_MAIL_STORAGE_ROOT={archive}\n")
    (tmp_path / "install-state.json").write_text(json.dumps({"agent_mail": {"service_env": str(env_file)}}))
    assert reporter.configured_archive(tmp_path) == archive
    assert not marker.exists()
    env_file.write_text("AGENTSTACK_MAIL_STORAGE_ROOT=$HOME/archive\n")
    assert reporter.configured_archive(tmp_path) is None


def test_unreadable_measurement_is_unknown_not_zero(tmp_path, monkeypatch):
    def unavailable(*args, **kwargs):
        raise subprocess.TimeoutExpired("du", 1)
    monkeypatch.setattr(reporter, "command", unavailable)
    assert reporter.size(tmp_path)["allocated_bytes"] is None
    assert reporter.worktrees(tmp_path, [])["reason"] == "worktree_list_unavailable"
    assert reporter.created_at(tmp_path) is None or isinstance(reporter.created_at(tmp_path), str)


def test_candidate_symlink_not_followed_and_creation_not_ctime(tmp_path, monkeypatch):
    candidates = tmp_path / "mail-service" / "candidates"
    candidates.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "payload").write_bytes(b"x" * 4096)
    (candidates / "linked").symlink_to(outside, target_is_directory=True)
    rows = reporter.candidates(tmp_path)["entries"]
    assert rows[0]["allocated_bytes"] is None
    assert rows[0]["reason"] == "symlink_not_followed"
    assert rows[0]["created_at"] is None
    monkeypatch.setattr(reporter, "command", lambda *args, **kwargs: "0\n")
    class NoBirthtime:
        st_ctime = 1234567890
    monkeypatch.setattr(Path, "stat", lambda *args, **kwargs: NoBirthtime())
    assert reporter.created_at(outside) is None


def test_missing_agent_location_stays_incomplete_and_prefix_is_not_match(tmp_path):
    path = tmp_path / "tree"
    rows = [{"name": "Unknown", "running": True, "cwd": None},
            {"name": "Elsewhere", "running": True, "cwd": str(tmp_path / "tree-other")},
            {"name": "Ended", "running": False, "cwd": str(path)}]
    assert reporter.associations(path, rows) == {"status": "incomplete", "matches": []}


def test_dashboard_is_opt_in_local_and_never_redirected():
    assert reporter.agents(None) is None
    for url in ("https://example.invalid", "http://127.0.0.1@elsewhere.invalid", "http://localhost/path"):
        try:
            reporter.agents(url)
        except ValueError:
            pass
        else:
            raise AssertionError("nonlocal base URL accepted")
    assert reporter.NoRedirect().redirect_request(None, None, None, None, None, None) is None


def test_json_cli_keeps_unknown_without_install(tmp_path, capsys):
    assert reporter.main(["--repo", str(tmp_path), "--install-dir", str(tmp_path / "absent"), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["agent_observation"] == "unknown"
    assert report["mail_archive"]["allocated_bytes"] is None
    assert report["mail_archive"]["reason"] == "not_configured"
    assert report["deployment_candidates"]["reason"] == "candidate_list_unavailable"
    assert not (tmp_path / "absent").exists()


def test_external_filter_is_not_executed(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init")
    (repo / "tracked").write_text("before\n")
    git(repo, "add", "tracked")
    git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-m", "fixture")
    (repo / "tracked").write_text("after\n")
    (repo / ".gitattributes").write_text("tracked filter=fixture\n")
    git(repo, "config", "filter.fixture.clean", "touch filter-ran; cat")
    row = reporter.worktrees(repo, [])["worktrees"][0]
    assert row["git_status"] is None
    assert row["git_status_reason"] == "external_filter_configured"
    assert not (repo / "filter-ran").exists()


def test_dirty_submodule_is_not_recursively_inspected(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    git(source, "init")
    (source / "tracked").write_text("before\n")
    git(source, "add", "tracked")
    git(source, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-m", "fixture")
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init")
    git(repo, "-c", "protocol.file.allow=always", "submodule", "add", str(source), "child")
    git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-am", "fixture")
    child = repo / "child"
    (child / "tracked").write_text("after\n")
    (child / ".gitattributes").write_text("tracked filter=fixture\n")
    git(child, "config", "filter.fixture.clean", "touch filter-ran; cat")
    row = reporter.worktrees(repo, [])["worktrees"][0]
    assert row["git_status"] == [], row.get("git_status_reason")
    assert row["git_status_submodules"] == "not_inspected"
    assert not (child / "filter-ran").exists()


def test_degraded_agent_observation_is_unknown(monkeypatch):
    import io
    class Opener:
        def open(self, *args, **kwargs):
            return io.BytesIO(json.dumps(payload).encode())
    monkeypatch.setattr(reporter.urllib.request, "build_opener", lambda *args: Opener())
    for payload in ({"agents": [], "ok": False}, {"agents": [], "degraded": True}):
        assert reporter.agents("http://localhost:8770") is None


def test_nested_worktree_without_git_does_not_report_parent_status(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init")
    git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "--allow-empty", "-m", "fixture")
    linked = repo / "nested"
    git(repo, "worktree", "add", "--detach", str(linked))
    (linked / ".git").unlink()
    (linked / "untracked").write_text("keep")
    report = reporter.worktrees(repo, [])
    row = next(row for row in report["worktrees"] if row["path"] == str(linked))
    assert row["git_status"] is None
    assert row["git_status_reason"] == "worktree_unavailable"


def test_symlink_worktree_does_not_read_git_status(tmp_path, monkeypatch):
    target = tmp_path / "target"
    target.mkdir()
    (target / ".git").mkdir()
    link = tmp_path / "link"
    link.symlink_to(target, target_is_directory=True)
    def fake_git(path, *args):
        assert args == ("worktree", "list", "--porcelain", "-z")
        return f"worktree {link}\0HEAD fixture\0\0"
    monkeypatch.setattr(reporter, "git", fake_git)
    row = reporter.worktrees(target, [])["worktrees"][0]
    assert row["git_status"] is None
    assert row["git_status_reason"] == "worktree_unavailable"


def test_incomplete_dashboard_read_is_unknown(monkeypatch):
    from http.client import IncompleteRead

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self, size):
            raise IncompleteRead(b'{"agents": [')

    class Opener:
        def open(self, *args, **kwargs):
            return Response()

    monkeypatch.setattr(reporter.urllib.request, "build_opener", lambda *args: Opener())
    assert reporter.agents("http://localhost:8770") is None


def test_unreadable_locked_worktree_keeps_other_results(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init")
    git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
        "commit", "--allow-empty", "-m", "fixture")
    linked = repo / "nested"
    git(repo, "worktree", "add", "--detach", str(linked))
    git(repo, "worktree", "lock", str(linked))
    # Python 3.11/3.12 Path.exists may propagate PermissionError, while
    # newer Python versions can return False for inaccessible paths.
    original = Path.exists

    def exists(path):
        if path == linked / ".git":
            raise PermissionError("fixture: cannot inspect .git")
        return original(path)

    monkeypatch.setattr(Path, "exists", exists)
    report = reporter.worktrees(repo, [])
    result = {row["path"]: row for row in report["worktrees"]}
    assert report["reason"] is None
    assert set(result) == {str(repo), str(linked)}
    assert result[str(linked)]["git_status"] is None
    assert result[str(linked)]["git_status_reason"] == "worktree_unavailable"
    assert result[str(repo)]["git_status"] is not None, result[str(repo)].get("git_status_reason")
