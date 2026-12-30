"""Isolated Mail grants and local Git metadata only."""
import asyncio
import json
import os
from datetime import timedelta

import pytest
from fastmcp import Client

from agentstack_mail import app, worktree_actors as actors
from agentstack_mail.config import clear_settings_cache, get_settings
from test_reservation_glob_conflict import OTHER_AGENT_NAME, _add_agent
from test_reservation_liveness import _seed, isolated_runtime as isolated_runtime


def checkout(root, name="demo"):
    git = root / ".git"
    (git / "refs/heads").mkdir(parents=True)
    (git / "HEAD").write_text(f"ref: refs/heads/{name}\n")
    (git / "refs/heads" / name).write_text("a" * 40)
    return git


def test_grant_and_release(tmp_path, isolated_runtime, monkeypatch):
    root = tmp_path / "repo"
    git = checkout(root)
    store = tmp_path / actors.FILE
    assert not get_settings().actor_runtime
    monkeypatch.setenv("AGENTSTACK_MAIL_ACTOR_RUNTIME", str(tmp_path))
    monkeypatch.setenv("AGENTSTACK_MAIL_ACTOR_ROOTS", str(root))
    monkeypatch.setenv("AGENTSTACK_MAIL_ARCHIVE_COMMIT_ASYNC", "false")
    clear_settings_cache()

    async def exercise():
        pid, _ = await _seed(root, "held", idle_for=timedelta())
        await _add_agent(pid, OTHER_AGENT_NAME)
        args = dict(project_key=str(root), agent_name=OTHER_AGENT_NAME)
        async with Client(app.build_mcp_server()) as client:
            async def grant(*paths):
                return (await client.call_tool("file_reservation_paths", dict(args, paths=list(paths)))).data
            assert not (await grant("held"))["granted"]
            assert not store.exists()
            got = await grant("held", "secret", "another", "secret")
            assert len(got["granted"]) == 3 and len(got["conflicts"]) == 1
            assert len(actors._load(store)) == 1
            assert "secret" not in store.read_text() and str(root) not in store.read_text()
            (git / "refs/heads/demo").write_text("b" * 40)
            result = await client.call_tool("release_file_reservations", dict(args, paths=["secret"]))
            assert result.data["released"] == 1
            assert actors._load(store)[0]["end_sha"] == "b" * 40
            assert (await grant("another"))["granted"]
            assert len(actors._load(store)) == 2
            with monkeypatch.context() as mp:
                async def archive_failure(*args):
                    raise OSError("archive unavailable")
                mp.setattr(app, "write_file_reservation_records", archive_failure)
                (git / "refs/heads/demo").write_text("c" * 40)
                failed = await client.call_tool("file_reservation_paths", dict(args, paths=["fourth"]),
                                                raise_on_error=False)
                assert failed.is_error
                assert len(actors._load(store)) == 2

            def fail(*args):
                raise OSError
            monkeypatch.setattr(actors, "reservations", fail)
            assert (await grant("third"))["granted"]
    asyncio.run(exercise())


def test_boundaries_and_refs(tmp_path):
    root = tmp_path / "project"
    git = checkout(root)
    def locate(raw, project=root):
        return actors._locate(str(raw), str(project), (root,), None, {})
    assert locate("future")["head_sha"] == "a" * 40
    assert not locate("future", "virtual")
    assert not locate("missing/future")
    assert not locate("sub/../future")
    assert not locate("*.py")
    outside = tmp_path / "other"
    checkout(outside)
    (root / "link").symlink_to(outside)
    assert not locate("link/file")
    assert not locate(outside / "file")
    nested = root / "nested"
    nested.mkdir()
    (nested / ".git").write_text("invalid")
    assert not locate("nested/file")
    (git / "refs/heads/demo").unlink()
    (git / "packed-refs").write_text("c" * 40 + " refs/heads/demo2\n")
    assert locate("future")["head_sha"] is None
    (git / "packed-refs").write_text("d" * 64 + " refs/heads/demo\n")
    assert locate("future")["head_sha"] == "d" * 64
    (git / "packed-refs").write_bytes(b"x" * ((2 << 20) + 1))
    assert locate("future")["head_sha"] is None
    (git / "HEAD").write_text("d" * 40)
    assert locate("future")["branch"] is None
    (git / "HEAD").unlink()
    (git / "HEAD").symlink_to(outside / ".git/HEAD")
    assert not locate("future")


def test_release_cannot_cross_branches_or_actors(tmp_path):
    git = checkout(tmp_path)
    def record(rid, aid=1, release=True):
        actors.reservations(tmp_path, (tmp_path,), None, str(tmp_path), aid, "TestOne",
                            "codex", "bad model", [(rid, "future")], release)
    record(1, release=False)
    record(2)
    record(1, aid=2)
    (git / "HEAD").write_text("b" * 40)
    record(1)
    row, = actors._load(tmp_path / actors.FILE)
    assert "end_sha" not in row and not row["model"]


def test_private_atomic_recovery(tmp_path, monkeypatch):
    checkout(tmp_path)
    path = tmp_path / actors.FILE
    def record():
        actors.reservations(tmp_path, (tmp_path,), None, str(tmp_path), 1, "Sample",
                            "codex", "", [(1, "future")])
    record()
    assert path.stat().st_mode & 0o777 == 0o600
    assert os.stat(str(path) + ".lock").st_mode & 0o777 == 0o600
    for content in ('{"v":2}', " " * (actors.LIMIT + 1)):
        path.write_text(content)
        record()
        assert path.read_text() == content
    path.write_text("{")
    with monkeypatch.context() as mp:
        mp.setattr(os, "replace", lambda *_: pytest.fail("unsafe overwrite"))
        path.chmod(0o644)
        record()
    path.chmod(0o600)
    with monkeypatch.context() as mp:
        def interrupted(*args):
            raise OSError
        mp.setattr(os, "replace", interrupted)
        record()
        assert path.read_text() == "{"
    record()
    row, = actors._load(path)
    path.write_text(json.dumps(dict(v=1, rows=[{}, row])))
    monkeypatch.setattr(actors.time, "time", lambda: row["last_ts"] + 30 * actors.DAY - 1)
    actors.purge(tmp_path)
    assert actors._load(path) == [row]
    monkeypatch.setattr(actors.time, "time", lambda: row["last_ts"] + 30 * actors.DAY)
    actors.purge(tmp_path)
    assert not path.exists()
    path.symlink_to(tmp_path / ".git/HEAD")
    record()
    assert path.is_symlink()


def test_one_batch_multiple_repositories_and_linked_boundaries(tmp_path):
    repo = tmp_path / "main"
    git = checkout(repo)
    nested = repo / "nested"
    checkout(nested)
    managed = tmp_path / "managed"
    linked = managed / "tree"
    linked.mkdir(parents=True)
    meta = git / "worktrees/tree"
    meta.mkdir(parents=True)
    (meta / "HEAD").write_text("ref: refs/heads/linked")
    (meta / "commondir").write_text("../..")
    (meta / "gitdir").write_text(str(linked / ".git"))
    (linked / ".git").write_text("gitdir: " + str(meta))
    checkout(managed / "other")
    paths = [repo, nested, linked, managed / "other"]
    actors.reservations(tmp_path, (repo,), managed, "virtual", 1, "Sample", "dsh", "",
                        [(i, str(p / "missing")) for i, p in enumerate(paths, 1)])
    rows = actors._load(tmp_path / actors.FILE)
    assert len(rows) == 3 and len({r["repo"] for r in rows}) == 2
    assert {r["branch"] for r in rows if r["repo"] == actors.repo_key(git)} == {"demo", "linked"}
    (meta / "gitdir").write_text(str(nested / ".git"))
    assert not actors._locate(str(linked), "virtual", (repo,), managed, {})


def test_same_id_after_branch_change_and_new_day(tmp_path, monkeypatch):
    git = checkout(tmp_path)
    clock = [actors.DAY]
    monkeypatch.setattr(actors.time, "time", lambda: clock[0])
    def issue():
        actors.reservations(tmp_path, (tmp_path,), None, str(tmp_path), 1, "Sample",
                            "codex", "", [(1, "file")])
    issue()
    clock[0] += 1
    issue()
    assert actors._load(tmp_path / actors.FILE)[0]["last_ts"] == actors.DAY
    (git / "HEAD").write_text("b" * 40)
    issue()
    clock[0] += actors.DAY
    issue()
    rows = actors._load(tmp_path / actors.FILE)
    assert len(rows) == 3
    assert actors.match_history(rows, rows[0]["repo"], None, actors.DAY, 2 * actors.DAY,
                                {"b" * 40}, single=True) == rows[1:2]


def test_detached_release_cannot_attribute_an_unrelated_checkout(tmp_path, monkeypatch):
    git = checkout(tmp_path)
    first, other = "a" * 40, "b" * 40
    args = (tmp_path, (tmp_path,), None, str(tmp_path), 1, "Sample", "codex", "", [(1, "file")])
    (git / "HEAD").write_text(first)
    monkeypatch.setattr(actors.time, "time", lambda: 100)
    actors.reservations(*args)
    original, = actors._load(tmp_path / actors.FILE)
    (git / "HEAD").write_text(other)
    monkeypatch.setattr(actors.time, "time", lambda: 101)
    actors.reservations(*args, release=True)
    row, = actors._load(tmp_path / actors.FILE)
    assert row == original
    assert actors.match_history([row], row["repo"], None, 0, 102, {first}, single=True) == [row]
    # Earlier recorders may have saved an unrelated end revision.
    for saved in (row, dict(row, end_sha=other)):
        assert not actors.match_history([saved], row["repo"], None, 0, 102, {other}, single=True)


def test_exact_visit_preserves_pre_edit_reservation(tmp_path):
    checkout(tmp_path)
    actors.reservations(tmp_path, (tmp_path,), None, str(tmp_path), 1, "Sample",
                        "codex", "", [(1, "file")])
    reserved, = actors._load(tmp_path / actors.FILE)
    visit = dict(reserved, actor="e" * 64, agent="Visitor", kind="visited", head_sha="b" * 40)
    def match(candidate):
        return actors.match_history([candidate, visit], reserved["repo"], "demo", 0,
                                    visit["last_ts"], {visit["head_sha"]}, base=reserved["head_sha"])

    assert match(reserved) == [reserved, visit]
    assert match(dict(reserved, place="f" * 64)) == [visit]
