"""Coverage for the generic dashboard deliverables index."""

from __future__ import annotations

import builtins
from concurrent.futures import ThreadPoolExecutor
import json
import os
import threading
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from types import SimpleNamespace

import pytest

import dashboard.server as server


def _write_log(directory, filename: str, agent: str) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / filename).write_text(
        f"---\nagent: {agent}\ntags: [claude]\n---\n\n## Goal\nTest output.\n",
        encoding="utf-8",
    )


def _reset_cache(monkeypatch) -> None:
    monkeypatch.setattr(
        server, "_DELIV_CACHE", {"ts": 0.0, "key": None, "map": None}
    )


def test_api_finds_project_logs_without_vault(monkeypatch, tmp_path):
    project = tmp_path / "project"
    log_name = "LOG_2026-08-01T0900 Generic Project.md"
    _write_log(project / "logs", log_name, "WiseFaraday")
    _write_log(project / "private-layout", "LOG_2026-08-01T0800 Hidden.md", "WiseFaraday")

    monkeypatch.setattr(server, "PROJECT_KEY", str(project))
    monkeypatch.setattr(server, "VAULT", "")
    monkeypatch.delenv("AGENTSTACK_DELIVERABLE_ROOTS", raising=False)
    _reset_cache(monkeypatch)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        query = urllib.parse.urlencode({"agent": "WiseFaraday"})
        with urllib.request.urlopen(
            f"http://127.0.0.1:{httpd.server_port}/api/deliverables?{query}"
        ) as response:
            payload = json.load(response)
    finally:
        httpd.shutdown()
        thread.join()

    assert payload["ok"] is True
    assert payload["vault"] == ""
    assert payload["items"] == [
        {
            "title": log_name[:-3],
            "rel": log_name,
            "vault": "",
            "mtime": int((project / "logs" / log_name).stat().st_mtime),
        }
    ]


def test_configured_roots_override_default_and_keep_vault_links(monkeypatch, tmp_path):
    project = tmp_path / "project"
    vault = tmp_path / "vault"
    shared = tmp_path / "shared logs"
    _write_log(project / "logs", "LOG_2026-08-01T0700 Default.md", "WiseFaraday")
    _write_log(vault / "team-logs", "LOG_2026-08-01T0800 Vault.md", "WiseFaraday")
    _write_log(shared, "LOG_2026-08-01T0900 Shared.md", "WiseFaraday")
    os.utime(vault / "team-logs" / "LOG_2026-08-01T0800 Vault.md", (100, 100))
    os.utime(shared / "LOG_2026-08-01T0900 Shared.md", (200, 200))

    monkeypatch.setattr(server, "PROJECT_KEY", str(project))
    monkeypatch.setattr(server, "VAULT", str(vault))
    monkeypatch.setenv(
        "AGENTSTACK_DELIVERABLE_ROOTS",
        os.pathsep.join((str(vault / "team-logs"), str(shared))),
    )
    _reset_cache(monkeypatch)

    items = server._deliverables_index()["WiseFaraday"]

    assert [item["title"] for item in items] == [
        "LOG_2026-08-01T0900 Shared",
        "LOG_2026-08-01T0800 Vault",
    ]
    by_title = {item["title"]: item for item in items}
    assert by_title["LOG_2026-08-01T0800 Vault"]["vault"] == "vault"
    assert by_title["LOG_2026-08-01T0800 Vault"]["rel"] == os.path.join(
        "team-logs", "LOG_2026-08-01T0800 Vault.md"
    )
    assert by_title["LOG_2026-08-01T0900 Shared"]["vault"] == ""
    assert by_title["LOG_2026-08-01T0900 Shared"]["rel"] == (
        "LOG_2026-08-01T0900 Shared.md"
    )


def test_refresh_reuses_unchanged_frontmatter_and_reconciles_changes(monkeypatch, tmp_path):
    root = tmp_path / "logs"
    _write_log(root, "LOG_A.md", "AgentA")
    _write_log(root, "LOG_B.md", "AgentB")
    _write_log(root, "LOG_C.md", "AgentC")
    monkeypatch.setenv("AGENTSTACK_DELIVERABLE_ROOTS", str(root))
    monkeypatch.setattr(server, "VAULT", "")
    _reset_cache(monkeypatch)
    import builtins
    reads = []
    def tracked_open(path, *args, **kwargs):
        reads.append(os.fspath(path))
        return builtins.open(path, *args, **kwargs)
    monkeypatch.setattr(server, "open", tracked_open, raising=False)
    assert set(server._deliverables_index()) == {"AgentA", "AgentB", "AgentC"}
    assert len(reads) == 3
    reads.clear()
    (root / "LOG_B.md").unlink()
    (root / "LOG_C.md").rename(root / "LOG_Renamed.md")
    _write_log(root, "LOG_A.md", "Changed")
    _write_log(root, "LOG_New.md", "New")
    server._DELIV_CACHE["ts"] = 0
    result = server._deliverables_index()
    assert set(result) == {"Changed", "AgentC", "New"}
    assert result["AgentC"][0]["rel"] == "LOG_Renamed.md"
    assert set(os.path.basename(p) for p in reads) <= {"LOG_A.md", "LOG_New.md", "LOG_Renamed.md"}
    assert {os.path.basename(p) for p in reads} >= {"LOG_A.md", "LOG_New.md"}
    reads.clear()
    server._DELIV_CACHE["ts"] = 0
    assert server._deliverables_index() == result
    assert reads == []


def test_unchanged_directories_skip_enumeration_but_find_in_place_edits(monkeypatch, tmp_path):
    root = tmp_path / "logs"
    child = root / "nested"
    _write_log(root, "LOG_A.md", "A")
    _write_log(child, "LOG_B.md", "B")
    for i in range(50):
        (child / f"unrelated-{i}.txt").write_text("not a deliverable")
    monkeypatch.setenv("AGENTSTACK_DELIVERABLE_ROOTS", str(root))
    monkeypatch.setattr(server, "VAULT", "")
    _reset_cache(monkeypatch)
    calls = []
    original = os.scandir

    def scan(path):
        calls.append(os.fspath(path))
        return original(path)

    monkeypatch.setattr(server.os, "scandir", scan)
    assert set(server._deliverables_index()) == {"A", "B"}
    assert set(calls) == {str(root.resolve()), str(child.resolve())}
    calls.clear()
    # Editing a file normally does not change the directory's mtime.
    (child / "LOG_B.md").write_text("---\nagent: Changed\n---\n")
    server._DELIV_CACHE["ts"] = 0
    assert set(server._deliverables_index()) == {"A", "Changed"}
    assert calls == []
    _write_log(child, "LOG_C.md", "C")
    server._DELIV_CACHE["ts"] = 0
    assert set(server._deliverables_index()) == {"A", "Changed", "C"}
    assert calls == [str(child.resolve())]
    calls.clear()
    # A new nested directory must be discovered even when the root is cached.
    _write_log(child / "new", "LOG_D.md", "D")
    server._DELIV_CACHE["ts"] = 0
    assert set(server._deliverables_index()) == {"A", "Changed", "C", "D"}
    assert set(calls) == {str(child.resolve()), str((child / "new").resolve())}
    calls.clear()
    server._DELIV_CACHE.update(ts=0, full_scan_ts=0)
    assert set(server._deliverables_index()) == {"A", "Changed", "C", "D"}
    assert set(calls) == {str(root.resolve()), str(child.resolve()), str((child / "new").resolve())}


def test_removed_or_symlinked_subtrees_do_not_remain_in_index(monkeypatch, tmp_path):
    root = tmp_path / "logs"
    child = root / "nested"
    outside = tmp_path / "external"
    _write_log(child, "LOG_A.md", "A")
    _write_log(outside, "LOG_Outside.md", "Outside")
    monkeypatch.setenv("AGENTSTACK_DELIVERABLE_ROOTS", str(root))
    monkeypatch.setattr(server, "VAULT", "")
    _reset_cache(monkeypatch)
    assert set(server._deliverables_index()) == {"A"}
    (child / "LOG_A.md").unlink()
    child.rmdir()
    child.symlink_to(outside, target_is_directory=True)
    server._DELIV_CACHE["ts"] = 0
    assert server._deliverables_index() == {}
    child.unlink()
    _write_log(child, "LOG_B.md", "B")
    server._DELIV_CACHE["ts"] = 0
    assert set(server._deliverables_index()) == {"B"}


def test_global_refresh_rechecks_symlink_targets_and_configured_roots(monkeypatch, tmp_path):
    root = tmp_path / "logs"
    other_root = tmp_path / "other"
    targets = root / "targets"
    _write_log(targets, "inside.md", "Inside")
    _write_log(other_root, "LOG_Outside.md", "Outside")
    link = root / "LOG_Link.md"
    link.symlink_to(targets / "inside.md")
    monkeypatch.setenv("AGENTSTACK_DELIVERABLE_ROOTS", str(root))
    monkeypatch.setattr(server, "GLOBAL_MODE", True)
    _reset_cache(monkeypatch)
    assert set(server._deliverables_index()) == {"Inside"}

    # The root listing is unchanged when a link's nested target is replaced.
    target = targets / "inside.md"
    target.unlink()
    target.symlink_to(other_root / "LOG_Outside.md")
    server._DELIV_CACHE["ts"] = 0
    assert server._deliverables_index() == {}

    monkeypatch.setenv("AGENTSTACK_DELIVERABLE_ROOTS", str(other_root))
    assert set(server._deliverables_index()) == {"Outside"}


@pytest.fixture
def refresh_index(monkeypatch):
    monkeypatch.setattr(server, "GLOBAL_MODE", False)
    monkeypatch.setattr(server, "VAULT", "")
    _reset_cache(monkeypatch)

    def refresh():
        server._DELIV_CACHE["ts"] = 0.0
        return server._deliverables_index()

    return refresh


def test_file_stat_error_keeps_readable_log_and_failed_open_retries(monkeypatch, tmp_path, refresh_index):
    first = tmp_path / "LOG_stat.md"
    second = tmp_path / "LOG_open.md"
    _write_log(tmp_path, first.name, "StatAgent")
    _write_log(tmp_path, second.name, "OpenAgent")
    monkeypatch.setenv("AGENTSTACK_DELIVERABLE_ROOTS", str(tmp_path))
    assert set(refresh_index()) == {"StatAgent", "OpenAgent"}
    _write_log(tmp_path, second.name, "OtherAgent")
    fail = True
    real_stat = os.stat
    opened = []

    def failing_stat(path, *args, **kwargs):
        if fail and path == str(first):
            raise OSError("fixture stat failure")
        return real_stat(path, *args, **kwargs)

    def failing_open(path, *args, **kwargs):
        opened.append(path)
        if fail and path == str(second):
            raise PermissionError("fixture open failure")
        return builtins.open(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", failing_stat)
    monkeypatch.setattr(server, "open", failing_open, raising=False)
    assert refresh_index() == {
        "StatAgent": [{"title": "LOG_stat", "rel": first.name, "vault": "", "mtime": 0}]
    }
    assert set(opened) == {str(first), str(second)}
    fail = False
    opened.clear()
    restored = refresh_index()
    assert set(restored) == {"StatAgent", "OtherAgent"}
    assert restored["StatAgent"][0]["mtime"] == int(real_stat(first).st_mtime)
    assert set(opened) == {str(first), str(second)}


def test_directory_post_stat_error_keeps_current_listing(monkeypatch, tmp_path, refresh_index):
    _write_log(tmp_path / "nested", "LOG_inside.md", "Inside")
    monkeypatch.setenv("AGENTSTACK_DELIVERABLE_ROOTS", str(tmp_path))
    original = os.stat
    checked = 0

    def failing_stat(path, *args, **kwargs):
        nonlocal checked
        if path == str(tmp_path) and kwargs.get("follow_symlinks") is False:
            checked += 1
            if checked == 2:
                raise OSError("fixture directory post-scan stat failure")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", failing_stat)
    expected = {"Inside": [{"title": "LOG_inside", "rel": os.path.join("nested", "LOG_inside.md"),
                            "vault": "", "mtime": int(original(tmp_path / "nested/LOG_inside.md").st_mtime)}]}
    assert refresh_index() == expected
    assert refresh_index() == expected


def test_refresh_rechecks_overlap_and_ties_after_root_order_changes(monkeypatch, tmp_path, refresh_index):
    parent = tmp_path / "a"
    nested = parent / "nested"
    second = tmp_path / "b"
    _write_log(nested, "LOG_1.md", "Agent")
    _write_log(second, "LOG_2.md", "Agent")
    for path in (nested / "LOG_1.md", second / "LOG_2.md"):
        os.utime(path, (100, 100))
    alias = parent / "LOG_alias.md"
    alias.symlink_to(nested / "LOG_1.md")
    monkeypatch.setenv("AGENTSTACK_DELIVERABLE_ROOTS", os.pathsep.join(map(str, (nested, parent, second))))
    assert [entry["rel"] for entry in refresh_index()["Agent"]] == ["LOG_1.md", "LOG_2.md"]
    monkeypatch.setenv("AGENTSTACK_DELIVERABLE_ROOTS", os.pathsep.join(map(str, (second, parent, nested))))
    assert [entry["rel"] for entry in server._deliverables_index()["Agent"]] == ["LOG_2.md", "LOG_alias.md"]


def test_concurrent_callers_share_slow_finished_refresh(monkeypatch, tmp_path, refresh_index):
    _write_log(tmp_path, "LOG_item.md", "Agent")
    monkeypatch.setenv("AGENTSTACK_DELIVERABLE_ROOTS", str(tmp_path))
    now = 1000.0
    monkeypatch.setattr(server, "time", SimpleNamespace(time=lambda: now))
    original = os.scandir
    entered = threading.Event()
    release = threading.Event()
    start = threading.Barrier(4)

    def controlled_scan(path):
        if path == str(tmp_path):
            entered.set()
            assert release.wait(5)
        return original(path)

    def read():
        start.wait(timeout=5)
        return server._deliverables_index()

    monkeypatch.setattr(os, "scandir", controlled_scan)
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(read) for _ in range(4)]
        try:
            assert entered.wait(5)
            now += 61
        finally:
            release.set()
        results = [future.result(timeout=5) for future in futures]
    assert all(result is results[0] for result in results)
    assert set(results[0]) == {"Agent"}
