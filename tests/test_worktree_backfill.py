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


def _world(base: Path):
    now, day = int(time.time()), 86400
    root, rt = base.resolve() / "allowed", base.resolve() / "runtime"
    root.mkdir()
    rt.mkdir()
    alpha, beta = root / "repo-alpha", root / "repo-beta"
    for repo in (alpha, beta):
        _git(root, "init", "-q", "-b", "main", str(repo), ts=now - 10 * day)
        _commit(repo, {"README.md": "init\n"}, "Init", now - 10 * day)
    db_path = base.resolve() / "storage.sqlite3"
    db = sqlite3.connect(str(db_path), isolation_level=None)
    db.executescript(SCHEMA)
    db.execute("INSERT INTO projects VALUES (1, 'a', ?, ?, NULL)", (str(alpha), _iso(now - 12 * day)))
    for aid, name, prog, model, desc in (
        (1, "FictionalAlpha", "claude-code", "claude-opus-4-6", "Add parser cache"),
        (2, "FictionalBeta", "codex-cli", "gpt-5.3-codex", "Fix retry timeout"),
        (3, "FictionalGamma", "antigravity", "gemini-3", "Polish toolbar"),
        (4, "FictionalDelta", "dsh", "deepseek-v3", "Guard rate limit"),
        (5, "FictionalEpsilon", "hermes", "hermes-4", "Refine audio buffer"),
        (6, "FictionalSecret", "codex", "gpt-5.3-codex", "/Users/secret/key.pem"),
        (7, "FictionalPeer", "peer-mail", "remote", "Remote"),
    ):
        db.execute("INSERT INTO agents VALUES (?, 1, ?, ?, ?, ?, ?, ?, 'auto', 'auto', NULL, 0, NULL)",
                   (aid, name, prog, model, desc, _iso(now - 9 * day), _iso(now - 100)))

    def res(aid, pat, reason, start, end):
        db.execute("INSERT INTO file_reservations VALUES (NULL, 1, ?, ?, 1, ?, ?, ?, ?)",
                   (aid, pat, reason, _iso(start), _iso(end + 600), _iso(end)))

    expected = {}
    wt_a, t0 = root / "wt-a", now - 5 * day
    _git(alpha, "worktree", "add", "-q", "-b", "feat/a", str(wt_a), "main", ts=t0)
    res(1, str(wt_a / "src/a.py"), "Task: Add parser cache", t0 + 60, t0 + 1800)
    sha_a = _commit(wt_a, {"src/a.py": "1\n"}, "Add parser cache", t0 + 600)
    expected[sha_a] = ("FictionalAlpha", "Add parser cache")

    wt_b, t1 = root / "wt-b", now - 4 * day
    _git(alpha, "worktree", "add", "-q", "-b", "exp/FictionalBeta", str(wt_b), "main", ts=t1)
    res(2, str(wt_b / "src/b.py"), "Task: Fix retry timeout", t1 + 60, t1 + 900)
    expected[_commit(wt_b, {"src/b.py": "2\n"}, "Adjust timeout", t1 + 1020)] = ("FictionalBeta", "Fix retry timeout")

    t2 = now - 3 * day
    res(3, "shared/ui.js", "Task: Polish toolbar", t2, t2 + 3600)
    res(4, "shared/*.py", "Task: Guard rate limit", t2 + 120, t2 + 3600)
    expected[_commit(alpha, {"shared/ui.js": "1\n"}, "Toolbar", t2 + 600)] = ("FictionalGamma", "Polish toolbar")
    expected[_commit(alpha, {"shared/api.py": "1\n"}, "Rate limit", t2 + 900)] = ("FictionalDelta", "Guard rate limit")
    expected[_commit(alpha, {"shared/ui.js": "2\n", "shared/api.py": "2\n"}, "Joint", t2 + 1200)] = (None, "")

    wt_e, t3 = root / "wt-e", now - 2 * day
    _git(alpha, "worktree", "add", "-q", "-b", "feat/e", str(wt_e), "main", ts=t3)
    res(5, str(wt_e / "lib/e.py"), "editing", t3 + 60, t3 + 1800)
    expected[_commit(wt_e, {"lib/e.py": "1\n"}, "Buf", t3 + 600)] = ("FictionalEpsilon", "Refine audio buffer")

    wt_s, t4 = root / "wt-s", now - 2 * day + 3600
    _git(alpha, "worktree", "add", "-q", "-b", "feat/s", str(wt_s), "main", ts=t4)
    res(6, str(wt_s / "lib/s.py"), "Task: Fix sk-1234567890abcdef123456", t4 + 60, t4 + 1800)
    expected[_commit(wt_s, {"lib/s.py": "1\n"}, "Config", t4 + 600)] = ("FictionalSecret", "")

    wt_d, t5 = root / "wt-d", now - day - 3600
    _git(alpha, "worktree", "add", "-q", "-b", "feat/del", str(wt_d), "main", ts=t5)
    res(2, str(wt_d / "old.py"), "Task: Deleted", t5 + 60, t5 + 900)
    sha_del = _commit(wt_d, {"old.py": "1\n"}, "Old", t5 + 400)
    _git(alpha, "merge", "--no-ff", "-qm", "Merge branch 'feat/del'", "feat/del", ts=t5 + 1000)
    _git(alpha, "worktree", "remove", "--force", str(wt_d))
    expected[sha_del] = (None, "")

    expected[_commit(alpha, {"docs/n.md": "1\n"}, "Manual", now - 3600)] = (None, "")
    _git(alpha, "cherry-pick", sha_a, ts=t0 + 2400)
    expected[_git(alpha, "rev-parse", "HEAD", ts=t0 + 2400)] = ("FictionalAlpha", "Add parser cache")

    res(3, str(beta / "app/main.py"), "Task: Setup metrics", now - day, now - day + 1800)
    expected[_commit(beta, {"app/main.py": "1\n"}, "Metrics", now - day + 300)] = ("FictionalGamma", "Setup metrics")
    res(7, "**/*", "Task: Peer ignored", now - 7200, now - 1800)
    res(1, "**/*", "Task: Broad ignored", now - 7200, now - 1800)
    db.close()
    return root, rt, db_path, alpha, beta, expected, now


def test_backfill_accuracy_safety_and_cache():
    with tempfile.TemporaryDirectory() as td:
        root, rt, db_path, alpha, beta, expected, now = _world(Path(td))
        mtime_before, size_before = db_path.stat().st_mtime_ns, db_path.stat().st_size
        db_factory = lambda: sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2)
        bf_fn = lambda c, p, r, d: bf.load(db_factory, str(alpha), c, p, r, d, now=now)
        nodes = {}
        for repo in (alpha, beta):
            place, common = wt._locate(repo, (root,))
            info = dict(id=wt._id(common), name=repo.name, base="main", repoKey=None, tracking="main", tip=None)
            src = dag.Source(((root,), None), False, common, place, info, None, {})
            code, page = dag.read(src, dag._grant(src), {}, rt, time.monotonic() + 5, backfill=bf_fn)
            assert code == 200
            for n in page["dag"]:
                nodes[n["oid"]] = n
        for oid, (agent, title) in expected.items():
            got = [a["name"] for a in nodes[oid].get("actors", [])]
            assert got == ([agent] if agent else []), (oid[:8], got, agent)
            assert nodes[oid].get("task", "") == title, (oid[:8], nodes[oid].get("task", ""), title)
        assert db_path.stat().st_mtime_ns == mtime_before and db_path.stat().st_size == size_before
        # Peer export accepts kind='reserved' and omits any local-only field.
        place, common = wt._locate(alpha, (root,))
        info = dict(id=wt._id(common), name="repo-alpha", base="main", repoKey=None, tracking="main", tip=None)
        src = dag.Source(((root,), None), True, common, place, info, None, {})
        code, exp = dag.read(src, dag._grant(src), {}, rt, time.monotonic() + 5, git_actors=True, backfill=bf_fn)
        assert code == 200
        wire = peers.project(exp, tasks=True)
        assert "authorInitials" not in json.dumps(wire)


def test_windows_backslash_late_expiry_and_boundary():
    with tempfile.TemporaryDirectory() as td:
        base = Path(td).resolve()
        root, now = base / "allowed", int(time.time())
        root.mkdir()
        repo = root / "win"
        _git(root, "init", "-q", "-b", "main", str(repo), ts=now - 5000)
        _commit(repo, {"README.md": "1\n"}, "Init", now - 5000)
        db_path = base / "s.sqlite3"
        db = sqlite3.connect(str(db_path), isolation_level=None)
        db.executescript(SCHEMA)
        db.execute("INSERT INTO projects VALUES (1, 'w', ?, ?, NULL)", (str(repo), _iso(now - 9000)))
        db.execute("INSERT INTO agents VALUES (1, 1, 'WinAgent', 'codex-cli', 'gpt-5.3-codex', '', ?, ?, 'auto', 'auto', NULL, 0, NULL)",
                   (_iso(now - 8000), _iso(now - 100)))
        db.execute("INSERT INTO file_reservations VALUES (1, 1, 1, 'src\\\\win.py', 1, 'Task: Win path', ?, ?, ?)",
                   (_iso(now - 3000), _iso(now - 2000), _iso(now - 100)))
        sha_in = _commit(repo, {"src/win.py": "1\n"}, "In", now - 2500)
        _git(repo, "checkout", "-q", "-b", "other", ts=now - 1500)
        sha_out = _commit(repo, {"src/win.py": "2\n"}, "Out", now - 1400)
        db.close()
        place, common = wt._locate(repo, (root,))
        rows, tasks, _ = bf.load(lambda: sqlite3.connect(f"file:{db_path}?mode=ro", uri=True), str(repo), common, place, (root,), time.monotonic() + 5, now=now)
        matched = {(r.get("end_sha") or r["head_sha"]): r["agent"] for r in rows}
        assert matched == {sha_in: "WinAgent"} and tasks == {sha_in: "Win path"} and sha_out not in matched


if __name__ == "__main__":
    test_backfill_accuracy_safety_and_cache()
    print("PASS: test_backfill_accuracy_safety_and_cache")
    test_windows_backslash_late_expiry_and_boundary()
    print("PASS: test_windows_backslash_late_expiry_and_boundary")
