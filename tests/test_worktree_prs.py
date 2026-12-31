"""Synthetic refs, clock and GitHub CLI. No external requests."""
import json
import subprocess
from types import SimpleNamespace

import pytest

from dashboard import worktree_prs as prs, worktrees as wt


@pytest.mark.parametrize("branch,title,expected", [
    (None, "", "Earlier version"),
    ("exp/a", "feat: Antigravity の表示", "Antigravity"),
    ("fix/codex-homes-usage", "", "Codex homes usage"),
    ("proto/worktrees-view-b", "", "Worktrees view"),
    ("default-pen-audio", "", "Default pen audio"),
    ("section-upright", "", "Section upright"),
    ("verify/combined-20260101", "", "Combined work"),
    ("voice-manual-send", "", "Voice manual send"),
    (None, "マシン資源と起動", "マシン資源"),
    ("lineage-full-screen", "", "Lineage full screen"),
    (None, "master", "master"),
    ("exp/b", "Android の表示", "Android"),
    ("exp/c", "ChatGPT の表示", "ChatGPT"),
    ("exp/d", "Claude の表示", "Claude"),
    ("full-access-spawn", "", "Full access"),
    ("proto/worktrees-view-b", "", "Worktrees view"),
    ("snap-wheel", "", "Snap wheel"),
    ("mail-notice-doubled", "", "Mail"),
    ("combined_20260101", "", "Combined work"),
    ("voice-end-notice", "", "Voice end notice"),
])
def test_index(branch, title, expected):
    row = dict(branch=branch, is_base=title == "master", id="id")
    meta = dict(key="k", head="f"*40, base="master", ancestor=False, latest="", first=title)
    snapshot = ({"f"*40: [("OPEN", title)]}, True) if branch == "exp/d" else None
    assert wt._fields(row, meta, {}, snapshot)["short"] == expected
    fields = wt._fields(row, meta, {"k":dict(title="通知の二重貼り防止", head=meta["head"])}, snapshot)
    assert fields["short"] == "通知の二重貼り…"


def test_github_only():
    for prefix in ("https://github.com/", "git@github.com:", "ssh://git@github.com/"):
        assert prs.repository(prefix+"Owner/Repo.git") == "github.com/owner/repo"
    for url in ("https://user@github.com/a/b", "https://github.com.invalid/a/b",
                "https://github.com/a/..", "git@github.com:a/b/c", "file:///a/b", "https://github.com/a/b?"):
        assert prs.repository(url) is None


def test_responses(monkeypatch):
    sha = "a"*40
    item = dict(baseRefName="main", headRefOid=sha, title="A change", state="OPEN", number=42)
    rows = [item]

    def run(args, **kw):
        assert args == ["gh","pr","list","--repo","github.com/a/b","--base","main","--state","all",
                        "--limit","1000","--json","title,state,baseRefName,headRefOid,number"]
        assert kw["timeout"] == 15 and kw["stdin"] == subprocess.DEVNULL
        return SimpleNamespace(stdout=json.dumps(rows).encode())

    monkeypatch.setattr(subprocess, "run", run)
    read = lambda: prs._fetch("github.com/a/b", "main")
    data = read()
    assert data[0][sha][0][2] == 42
    assert prs.classify(data, sha, True)[0]["merge"] == "Merged"
    assert prs.classify(data, sha, False)[0]["merge"] == "Open"
    assert prs.classify(data, "b"*40, False)[0]["no_pr"]
    assert prs.classify(data, sha[:10], False)[0]["merge"] == "Merge unknown"
    rows[0]["state"] = "CLOSED"
    assert prs.classify(read(), sha, False)[0]["merge"] == "Closed"
    rows.append(dict(item, state="OPEN"))
    assert prs.classify(read(), sha, False) == (dict(merge="Merge unknown",has_pr=True,no_pr=False), "")
    rows.append(dict(item, state="MERGED"))
    assert prs.classify(read(), sha, False)[0]["merge"] == "Merged"
    rows[:] = [item]*1000
    assert not prs.classify(read(), "b"*40, False)[0]["no_pr"]
    rows[0]["baseRefName"] = "other"
    with pytest.raises(ValueError):
        read()


@pytest.mark.parametrize("failure", [FileNotFoundError(), subprocess.CalledProcessError(1,"gh"),
                                     subprocess.TimeoutExpired("gh",15)])
def test_async_slots(monkeypatch, failure):
    tasks = []
    now = [1]
    old, new, bad = [("scope","dir",name,"main") for name in ("old","new","bad")]
    monkeypatch.setattr(prs, "_slots", {})
    monkeypatch.setattr(prs, "_pool", SimpleNamespace(submit=lambda *args: tasks.append(args)))
    monkeypatch.setattr(prs, "time", SimpleNamespace(monotonic=lambda: now[0]))

    def fetch(name, base):
        if name == "bad":
            raise failure
        if name == "old":
            prs.snapshots([new,bad])
        return {}, True

    monkeypatch.setattr(prs, "_fetch", fetch)
    for _ in range(3):
        assert prs.snapshots([old]) == {old:None}
    assert len(tasks) == 1
    for fn, key, slot in tasks:
        fn(key, slot)
    assert len(tasks) == 3 and prs.lookup(old) is None
    assert prs.snapshots([new,bad]) == {new:({},True),bad:None}
    assert not prs.classify(prs.lookup(bad), "a"*40, False)[0]["no_pr"]
    now[0] += 900
    assert prs.lookup(new) is None
    assert prs.snapshots([new,bad]) == {new:None,bad:None}
    assert len(tasks) == 5
