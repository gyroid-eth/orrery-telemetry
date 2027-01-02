"""Self-contained regression tests for read-only reservation backfill."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time

REPO_ROOT = Path(__file__).resolve().parents[1]
for entry in (str(REPO_ROOT / "dashboard"), str(REPO_ROOT / "packages" / "agentstack_mail" / "src")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from agentstack_mail import worktree_actors as actors
import worktree_backfill as bf
import worktree_dag as dag
import worktree_peers as peers
import worktrees as wt

SCHEMA = """
CREATE TABLE projects (id INTEGER PRIMARY KEY, slug TEXT UNIQUE, human_key TEXT, created_at TEXT, archived_at TEXT);
CREATE TABLE agents (
    id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT, program TEXT, model TEXT,
    task_description TEXT DEFAULT '', inception_ts TEXT, last_active_ts TEXT,
    attachments_policy TEXT DEFAULT 'auto', contact_policy TEXT DEFAULT 'auto',
    registration_token TEXT, credential_generation INTEGER DEFAULT 0, retired_at TEXT
);
CREATE TABLE file_reservations (
    id INTEGER PRIMARY KEY, project_id INTEGER, agent_id INTEGER, path_pattern TEXT,
    exclusive INTEGER DEFAULT 1, reason TEXT DEFAULT '', created_ts TEXT, expires_ts TEXT, released_ts TEXT
);
"""


def _iso(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")


def _git(directory: Path, *args: str, ts: int | None = None, author: str = "Operator") -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TEMPLATE_DIR="")
    if ts is not None:
        env["GIT_AUTHOR_DATE"] = env["GIT_COMMITTER_DATE"] = f"@{ts} +0000"
    return subprocess.run(
        ["git", "-C", str(directory), "-c", f"user.name={author}", "-c", "user.email=fixture@example.invalid", *args],
        env=env, capture_output=True, text=True, check=True,
    ).stdout.strip()


def _commit(directory: Path, files: dict[str, str], msg: str, ts: int, author: str = "Operator") -> str:
    for rel, body in files.items():
        p = directory / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(body, encoding="utf-8")
        _git(directory, "add", rel, ts=ts, author=author)
    _git(directory, "commit", "-qm", msg, ts=ts, author=author)
    return _git(directory, "rev-parse", "HEAD", ts=ts, author=author)


def _new_db(db_path: Path, project: str, now: int, agents: list[tuple]) -> sqlite3.Connection:
    db = sqlite3.connect(str(db_path), isolation_level=None)
    db.executescript(SCHEMA)
    db.execute("INSERT INTO projects VALUES (1, 'p', ?, ?, NULL)", (project, _iso(now - 12 * 86400)))
    for aid, name, prog, model, desc in agents:
        db.execute("INSERT INTO agents VALUES (?, 1, ?, ?, ?, ?, ?, ?, 'auto', 'auto', NULL, 0, NULL)",
                   (aid, name, prog, model, desc, _iso(now - 9 * 86400), _iso(now - 100)))
    return db


def _graph_via_worktrees_read(root: Path, rt: Path, repo: Path, bf_fn):
    """Exercise the real end-to-end worktrees.read catalog -> history path."""
    wt._cache.clear()
    wt._live.clear()
    dag._walks.clear()
    dag._reflogs.clear()
    dag._commit_keys.clear()
    code, listing = wt.read("/api/worktrees", (root,), lambda: [], history=lambda d: [str(repo)], runtime=rt, backfill=bf_fn)
    assert code == 200
    target = next(r for r in listing["repos"] if r["name"] == repo.name)
    code, page = wt.read(f"/api/worktrees/history?repo={target['id']}&page={target['dag']}",
                         (root,), lambda: [], history=lambda d: [str(repo)], runtime=rt, backfill=bf_fn)
    assert code == 200
    return {n["oid"]: n for n in page["dag"]}


def test_end_to_end_worktrees_read_no_keyerror():
    """Finding 1: matching worktree-actors.json + backfill task must not crash with KeyError."""
    with tempfile.TemporaryDirectory() as td:
        base = Path(td).resolve()
        root, rt, now = base / "allowed", base / "runtime", int(time.time())
        root.mkdir()
        rt.mkdir(mode=0o700)
        repo = root / "r"
        _git(root, "init", "-q", "-b", "main", str(repo), ts=now - 5000)
        sha0 = _commit(repo, {"README.md": "0\n"}, "Base", now - 5000)
        db_path = base / "s.sqlite3"
        db = _new_db(db_path, str(repo), now, [(1, "AgentA", "claude-code", "m", "")])
        db.execute("INSERT INTO file_reservations VALUES (1, 1, 1, 'a.py', 1, 'Task: Task A', ?, ?, ?)",
                   (_iso(now - 3000), _iso(now - 1000), _iso(now - 2000)))
        sha_a = _commit(repo, {"a.py": "1\n"}, "A commit", now - 2500)
        db.close()
        actors.reservations(rt, (root,), None, str(repo), 1, "AgentA", "claude-code", "m", [(1, str(repo / "a.py"))], reason="Task: Task A")
        p = rt / actors.FILE
        doc = json.loads(p.read_text())
        for row in doc["rows"]:
            row.update(branch="main", head_sha=sha0, end_sha=sha_a, first_ts=now - 3000, last_ts=now - 2000)
        p.write_text(json.dumps(doc))
        os.chmod(p, 0o600)
        bf_fn = lambda c, pl, r, d: bf.load(lambda: sqlite3.connect(f"file:{db_path}?mode=ro", uri=True), str(repo), c, pl, r, d, now=now)
        nodes = _graph_via_worktrees_read(root, rt, repo, bf_fn)
        assert [a["name"] for a in nodes[sha_a].get("actors", [])] == ["AgentA"]
        assert nodes[sha_a].get("task") == "Task A"
        assert not nodes[sha0].get("actors") and not nodes[sha0].get("task")


def test_no_chain_onto_next_person_or_parent_task():
    """Finding 2: confirmed backfill row must not chain onto next commit or label parent."""
    with tempfile.TemporaryDirectory() as td:
        base = Path(td).resolve()
        root, rt, now = base / "allowed", base / "runtime", int(time.time())
        root.mkdir()
        rt.mkdir(mode=0o700)
        repo = root / "r"
        _git(root, "init", "-q", "-b", "main", str(repo), ts=now - 5000)
        sha0 = _commit(repo, {"README.md": "0\n"}, "Base", now - 5000)
        db_path = base / "s.sqlite3"
        db = _new_db(db_path, str(repo), now, [(1, "AgentA", "claude-code", "m", "")])
        db.execute("INSERT INTO file_reservations VALUES (1, 1, 1, 'a.py', 1, 'Task: Task A', ?, ?, ?)",
                   (_iso(now - 3000), _iso(now - 1000), _iso(now - 2450)))
        sha_a = _commit(repo, {"a.py": "1\n"}, "A commit", now - 2500)
        sha_next = _commit(repo, {"other.py": "1\n"}, "Other commit", now - 2400)
        # Cherry-pick copy onto another branch must still inherit AgentA + Task A.
        _git(repo, "checkout", "-q", "-b", "copy", sha0, ts=now - 1800)
        _git(repo, "cherry-pick", sha_a, ts=now - 1700)
        sha_twin = _git(repo, "rev-parse", "HEAD", ts=now - 1700)
        db.close()
        bf_fn = lambda c, pl, r, d: bf.load(lambda: sqlite3.connect(f"file:{db_path}?mode=ro", uri=True), str(repo), c, pl, r, d, now=now)
        nodes = _graph_via_worktrees_read(root, rt, repo, bf_fn)
        assert not nodes[sha0].get("actors") and not nodes[sha0].get("task")
        assert [a["name"] for a in nodes[sha_a].get("actors", [])] == ["AgentA"]
        assert nodes[sha_a].get("task") == "Task A"
        assert not nodes[sha_next].get("actors") and not nodes[sha_next].get("task")
        assert [a["name"] for a in nodes[sha_twin].get("actors", [])] == ["AgentA"]
        assert nodes[sha_twin].get("task") == "Task A"


def test_post_release_requires_unique_changed_file_match():
    """Finding 3: post-release commits check changed files with no latest-release truncation."""
    with tempfile.TemporaryDirectory() as td:
        base = Path(td).resolve()
        root, rt, now = base / "allowed", base / "runtime", int(time.time())
        root.mkdir()
        rt.mkdir(mode=0o700)
        repo = root / "r"
        _git(root, "init", "-q", "-b", "main", str(repo), ts=now - 9000)
        _commit(repo, {"README.md": "0\n"}, "Base", now - 9000)
        db_path = base / "s.sqlite3"
        db = _new_db(db_path, str(repo), now, [
            (1, "AgentA", "claude-code", "m", ""),
            (2, "AgentB", "codex-cli", "m", ""),
        ])
        # A reserves a.py and releases first; B reserves b.py and releases later.
        db.execute("INSERT INTO file_reservations VALUES (1, 1, 1, 'a.py', 1, 'Task: A work', ?, ?, ?)",
                   (_iso(now - 5000), _iso(now - 3000), _iso(now - 4000)))
        db.execute("INSERT INTO file_reservations VALUES (2, 1, 2, 'b.py', 1, 'Task: B work', ?, ?, ?)",
                   (_iso(now - 4900), _iso(now - 3000), _iso(now - 3500)))
        sha_readme = _commit(repo, {"README.md": "1\n"}, "Human README", now - 3200)
        sha_a = _commit(repo, {"a.py": "1\n"}, "Commit a.py", now - 3100)
        sha_both = _commit(repo, {"a.py": "2\n", "b.py": "2\n"}, "Both files", now - 3050)
        db.close()
        bf_fn = lambda c, pl, r, d: bf.load(lambda: sqlite3.connect(f"file:{db_path}?mode=ro", uri=True), str(repo), c, pl, r, d, now=now)
        nodes = _graph_via_worktrees_read(root, rt, repo, bf_fn)
        assert not nodes[sha_readme].get("actors"), "README commit after release must stay empty"
        assert [a["name"] for a in nodes[sha_a].get("actors", [])] == ["AgentA"]
        assert nodes[sha_a].get("task") == "A work"
        assert not nodes[sha_both].get("actors"), "Commit touching both A and B files must stay empty"


def test_second_open_uses_stamp_cache_without_reading_rows():
    """Finding 4: unchanged 2nd open reads only the 1-row DB stamp and skips the 2,048-row scan."""
    with tempfile.TemporaryDirectory() as td:
        base = Path(td).resolve()
        root, now = base / "allowed", int(time.time())
        root.mkdir()
        repo = root / "r"
        _git(root, "init", "-q", "-b", "main", str(repo), ts=now - 9000)
        _commit(repo, {"a.py": "0\n"}, "Base", now - 9000)
        db_path = base / "s.sqlite3"
        db = _new_db(db_path, str(repo), now, [(1, "AgentA", "claude-code", "m", "")])
        for i in range(500):
            db.execute("INSERT INTO file_reservations VALUES (?, 1, 1, ?, 1, 'Task: f', ?, ?, ?)",
                       (i + 1, f"f{i}.py", _iso(now - 5000), _iso(now - 4000), _iso(now - 4500)))
        db.close()
        reads = []

        class Counting:
            def __init__(self, c): self._c = c
            def __enter__(self): return self
            def __exit__(self, *a): self._c.close()
            def set_progress_handler(self, *a): self._c.set_progress_handler(*a)
            def execute(self, sql, params=()):
                cur = self._c.execute(sql, params)
                class W:
                    def fetchone(s):
                        r = cur.fetchone(); reads.append(("one", 1 if r else 0)); return r
                    def fetchall(s):
                        rs = cur.fetchall(); reads.append(("all", len(rs))); return rs
                return W()

        place, common = wt._locate(repo, (root,))
        dbf = lambda: Counting(sqlite3.connect(f"file:{db_path}?mode=ro", uri=True))
        bf.load(dbf, str(repo), common, place, (root,), time.monotonic() + 5, now=now)
        first_reads = list(reads)
        reads.clear()
        bf.load(dbf, str(repo), common, place, (root,), time.monotonic() + 5, now=now)
        second_reads = list(reads)
        assert first_reads == [("one", 1), ("all", 500)]
        assert second_reads == [("one", 1)], f"Expected 1-row stamp only on 2nd open, got {second_reads}"


def test_peer_export_and_windows_backslash():
    with tempfile.TemporaryDirectory() as td:
        base = Path(td).resolve()
        root, rt, now = base / "allowed", base / "runtime", int(time.time())
        root.mkdir()
        rt.mkdir(mode=0o700)
        repo = root / "win"
        _git(root, "init", "-q", "-b", "main", str(repo), ts=now - 5000)
        _commit(repo, {"README.md": "1\n"}, "Init", now - 5000)
        db_path = base / "s.sqlite3"
        db = _new_db(db_path, str(repo), now, [(1, "WinAgent", "codex-cli", "gpt-5.3-codex", "Fallback desc")])
        db.execute("INSERT INTO file_reservations VALUES (1, 1, 1, 'src\\\\win.py', 1, 'editing', ?, ?, ?)",
                   (_iso(now - 3000), _iso(now - 2000), _iso(now - 100)))
        sha_in = _commit(repo, {"src/win.py": "1\n"}, "In", now - 2500)
        _git(repo, "checkout", "-q", "-b", "other", ts=now - 1500)
        sha_out = _commit(repo, {"src/win.py": "2\n"}, "Out", now - 1400)
        db.close()
        bf_fn = lambda c, pl, r, d: bf.load(lambda: sqlite3.connect(f"file:{db_path}?mode=ro", uri=True), str(repo), c, pl, r, d, now=now)
        place, common = wt._locate(repo, (root,))
        info = dict(id=wt._id(common), name="win", base="main", repoKey=None, tracking="main", tip=None)
        src = dag.Source(((root,), None), True, common, place, info, None, {})
        code, exp = dag.read(src, dag._grant(src), {}, rt, time.monotonic() + 5, git_actors=True, backfill=bf_fn)
        assert code == 200
        wire = peers.project(exp, tasks=True)
        assert "resolved" not in json.dumps(wire)
        rows = bf_fn(common, place, (root,), time.monotonic() + 5)
        matched = {r["head_sha"]: (r["agent"], r.get("task")) for r in rows}
        assert matched == {sha_in: ("WinAgent", "Fallback desc")} and sha_out not in matched


def test_timeout_partial_result_not_cached():
    """Partial/timed-out first open must not poison the cache for the next open."""
    with tempfile.TemporaryDirectory() as td:
        base = Path(td).resolve()
        root, now = base / "allowed", int(time.time())
        root.mkdir()
        repo = root / "r"
        _git(root, "init", "-q", "-b", "main", str(repo), ts=now - 5000)
        _commit(repo, {"README.md": "0\n"}, "Base", now - 5000)
        db_path = base / "s.sqlite3"
        db = _new_db(db_path, str(repo), now, [(1, "AgentA", "claude-code", "m", "")])
        db.execute("INSERT INTO file_reservations VALUES (1, 1, 1, 'a.py', 1, 'Task: Task A', ?, ?, ?)",
                   (_iso(now - 3000), _iso(now - 1000), _iso(now - 2000)))
        sha_a = _commit(repo, {"a.py": "1\n"}, "A commit", now - 2500)
        db.close()
        place, common = wt._locate(repo, (root,))
        dbf = lambda: sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        # First call hits deadline inside reservation loop -> returns [] without caching.
        bf._cache.clear()
        real_fetch, real_mono = bf._fetch_rows, bf.time.monotonic
        expired = [False]
        bf._fetch_rows = lambda f, p, d: (rows := real_fetch(f, p, d), expired.__setitem__(0, True))[0]
        bf.time.monotonic = lambda: 2000.0 if expired[0] else 1000.0
        try:
            first = bf.load(dbf, str(repo), common, place, (root,), 1005.0, now=now)
        finally:
            bf._fetch_rows, bf.time.monotonic = real_fetch, real_mono
        assert first == []
        # Second call with normal deadline must recompute and recover AgentA.
        second = bf.load(dbf, str(repo), common, place, (root,), time.monotonic() + 5, now=now)
        assert [(r["head_sha"], r["agent"], r.get("task")) for r in second] == [(sha_a, "AgentA", "Task A")]
        # Mutating returned dict must not mutate cache.
        second[0]["agent"] = "Mutated"
        third = bf.load(dbf, str(repo), common, place, (root,), time.monotonic() + 5, now=now)
        assert third[0]["agent"] == "AgentA"


def test_tidied_exp_merge_recovery_and_mixed_branch_rejection():
    """Deleted exp/<Name> merges recover unambiguous commits; mixed/foreign/early/feat stay empty."""
    with tempfile.TemporaryDirectory() as td:
        base = Path(td).resolve()
        root, rt, now = base / "allowed", base / "runtime", int(time.time())
        root.mkdir()
        rt.mkdir(mode=0o700)
        repo = root / "r"
        _git(root, "init", "-q", "-b", "main", str(repo), ts=now - 10 * 86400)
        _commit(repo, {"README.md": "0\n"}, "Base", now - 10 * 86400)
        db_path = base / "s.sqlite3"
        db = _new_db(db_path, str(repo), now, [
            (1, "SampleTuring", "codex-cli", "gpt-5.3-codex", "Remove legacy path"),
            (2, "SampleCurie", "claude-code", "claude-opus-4-6", "Parser cache"),
        ])
        db.close()

        # 1. Clean tidied-up exp/SampleTuring (worktree removed + branch deleted) -> recover!
        wt1 = root / "wt-clean"
        _git(repo, "worktree", "add", "-q", "-b", "exp/SampleTuring", str(wt1), "main", ts=now - 3600)
        sha_clean = _commit(wt1, {"old.py": "1\n"}, "Legacy cleanup", now - 3500, author="SampleTuring")
        _git(repo, "merge", "--no-ff", "-qm", "Merge branch 'exp/SampleTuring'", "exp/SampleTuring", ts=now - 3400)
        _git(repo, "worktree", "remove", "--force", str(wt1))
        _git(repo, "branch", "-D", "exp/SampleTuring")

        # 2. Mixed branch: SampleTuring + OtherPerson -> BOTH must stay empty!
        wt2 = root / "wt-mixed"
        _git(repo, "worktree", "add", "-q", "-b", "exp/SampleTuring", str(wt2), "main", ts=now - 3200)
        sha_mix_a = _commit(wt2, {"m1.py": "1\n"}, "Turing part", now - 3100, author="SampleTuring")
        sha_mix_b = _commit(wt2, {"m2.py": "1\n"}, "Other part", now - 3000, author="OtherPerson")
        _git(repo, "merge", "--no-ff", "-qm", "Merge branch 'exp/SampleTuring'", "exp/SampleTuring", ts=now - 2900)
        _git(repo, "worktree", "remove", "--force", str(wt2))
        _git(repo, "branch", "-D", "exp/SampleTuring")

        # 3. Foreign registered author on exp/SampleTuring -> must stay empty!
        wt3 = root / "wt-foreign"
        _git(repo, "worktree", "add", "-q", "-b", "exp/SampleTuring", str(wt3), "main", ts=now - 2700)
        sha_foreign = _commit(wt3, {"f.py": "1\n"}, "Curie commit", now - 2600, author="SampleCurie")
        _git(repo, "merge", "--no-ff", "-qm", "Merge branch 'exp/SampleTuring'", "exp/SampleTuring", ts=now - 2500)
        _git(repo, "worktree", "remove", "--force", str(wt3))
        _git(repo, "branch", "-D", "exp/SampleTuring")

        # 4. Non-exp branch (feat/other) -> must stay empty!
        wt4 = root / "wt-feat"
        _git(repo, "worktree", "add", "-q", "-b", "feat/other", str(wt4), "main", ts=now - 2300)
        sha_feat = _commit(wt4, {"x.py": "1\n"}, "Feat work", now - 2200, author="SampleTuring")
        _git(repo, "merge", "--no-ff", "-qm", "Merge branch 'feat/other'", "feat/other", ts=now - 2100)
        _git(repo, "worktree", "remove", "--force", str(wt4))
        _git(repo, "branch", "-D", "feat/other")

        dbf = lambda: sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        bf_fn = lambda c, pl, r, d: bf.load(dbf, str(repo), c, pl, r, d, now=now)
        bf_fn.exp_merges = lambda c, pl, ns, d: bf.exp_merges(dbf, str(repo), c, pl, ns, d)
        nodes = _graph_via_worktrees_read(root, rt, repo, bf_fn)
        assert [a["name"] for a in nodes[sha_clean].get("actors", [])] == ["SampleTuring"]
        assert nodes[sha_clean].get("task") == "Remove legacy path"
        for empty_sha in (sha_mix_a, sha_mix_b, sha_foreign, sha_feat):
            assert not nodes[empty_sha].get("actors"), f"{empty_sha[:8]} must stay empty"


if __name__ == "__main__":
    for fn in (
        test_end_to_end_worktrees_read_no_keyerror,
        test_no_chain_onto_next_person_or_parent_task,
        test_post_release_requires_unique_changed_file_match,
        test_second_open_uses_stamp_cache_without_reading_rows,
        test_peer_export_and_windows_backslash,
        test_timeout_partial_result_not_cached,
        test_tidied_exp_merge_recovery_and_mixed_branch_rejection,
    ):
        fn()
        print("PASS:", fn.__name__)
