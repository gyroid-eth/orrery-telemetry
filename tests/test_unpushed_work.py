"""A local card asks about one agent's reserved worktrees, only when opened."""
from __future__ import annotations

from datetime import datetime
import http.client
import json
import os
import sqlite3
import subprocess
import threading

import pytest

from _dashboard_http_fixture import dashboard_http_fixture
from dashboard import mobile_relay, server


ROUTE = "/api/unpushed-work"
TARGET = ROUTE + "?name=CopperFixture"
HEADER = "X-Orrery-Unpushed-Work"


def git(directory, *args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TEMPLATE_DIR="")
    return subprocess.run(
        ["git", "-C", str(directory), "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
         *args], env=env, capture_output=True, check=True).stdout


def commit(repo, name):
    (repo / name).write_text(name)
    git(repo, "add", name)
    git(repo, "commit", "-qm", "private subject")


def repository(root, name="launch"):
    git(root, "init", "-q", "-b", "main", name)
    repo = root / name
    commit(repo, "tracked")
    # Model a last fetch with local refs only. No server or network is involved.
    git(repo, "remote", "add", "origin", "fixture-remote")
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    return repo


@pytest.fixture
def world(tmp_path, monkeypatch):
    home = tmp_path.resolve()
    root = home / "allowed"
    root.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "config"))
    monkeypatch.setenv("AGENTSTACK_SPAWN_ROOTS", str(root))
    monkeypatch.delenv("AGENTSTACK_DASHBOARD_ALLOWED_ORIGINS", raising=False)
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", None)
    monkeypatch.setattr(server, "DB_PATH", str(home / "fixture.db"))
    monkeypatch.setattr(server, "PROJECT_KEY", "/fixture")
    db = sqlite3.connect(server.DB_PATH, isolation_level=None)
    db.executescript("""
        CREATE TABLE projects (id INTEGER PRIMARY KEY, human_key TEXT);
        CREATE TABLE agents (id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT, program TEXT);
        CREATE TABLE file_reservations (id INTEGER PRIMARY KEY, project_id INTEGER,
                                        agent_id INTEGER, path_pattern TEXT, released_ts TEXT);
        INSERT INTO projects VALUES (1, '/fixture');
        INSERT INTO agents VALUES (1, 1, 'CopperFixture', 'codex'), (2, 1, 'OtherFixture', 'claude'),
                                  (3, 1, 'RemoteFixture', 'peer-mail');
    """)

    def reserve(*paths, agent=1, project=1, released="2026-01-01"):
        db.executemany("INSERT INTO file_reservations VALUES (NULL, ?, ?, ?, ?)",
                       [(project, agent, str(path), released) for path in paths])

    try:
        yield root, reserve, db
    finally:
        db.close()


@pytest.fixture
def request_card(world):
    httpd = dashboard_http_fixture(server)
    worker = threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True)
    worker.start()

    def request(path=TARGET, *, opt_in=True, headers=()):
        connection = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=10)
        try:
            connection.putrequest("GET", path)
            if opt_in:
                connection.putheader(HEADER, "1")
            for key, value in headers:
                connection.putheader(key, value)
            connection.endheaders()
            response = connection.getresponse()
            return response.status, response.getheader("Cache-Control"), response.read()
        finally:
            connection.close()

    try:
        yield request
    finally:
        httpd.shutdown()
        httpd.server_close()
        worker.join(timeout=5)
        assert not worker.is_alive()


def read(request):
    status, cache, body = request()
    assert status == 200, (status, body)
    assert cache == "no-store"
    data = json.loads(body)
    assert data["ok"] is True and data["name"] == "CopperFixture"
    assert datetime.fromisoformat(data["checked_at"]).tzinfo is not None
    return data


def test_released_worktree_not_the_clean_launch_folder(world, request_card):
    root, reserve, _ = world
    launch = repository(root)
    work = root / "topic"
    git(launch, "worktree", "add", "-qb", "topic", str(work))
    commit(work, "one")
    commit(work, "two")
    (work / "draft").write_text("private draft")
    reserve(work / "one", work / "two", work / "**")
    reserve(work / "other", agent=2, released=None)
    assert git(launch, "status", "--porcelain") == b""
    assert git(launch, "rev-list", "--count", "HEAD", "--not", "--remotes") == b"0\n"
    data = read(request_card)
    assert data["known"] is True and data["more"] == 0
    [row] = data["places"]
    assert (row["folder"], row["state"], row["unpushed"]) == ("topic", "git", 2)
    assert row["uncommitted"] is True and row["shared_with"] == ["OtherFixture"]
    for private in ("/", "private", "fixture-remote", "tracked", "draft", "one", "two"):
        assert private not in json.dumps(data)


def test_counts_use_all_last_known_remote_refs_and_recheck_on_open(world, request_card):
    root, reserve, _ = world
    repo = repository(root)
    reserve(repo / "tracked", released=None)
    row = read(request_card)["places"][0]
    assert row["unpushed"] == 0 and row["uncommitted"] is False
    git(repo, "checkout", "-q", "--detach")
    commit(repo, "loose")
    assert read(request_card)["places"][0]["unpushed"] == 1
    git(repo, "remote", "add", "other", "second-fixture")
    git(repo, "update-ref", "refs/remotes/other/elsewhere", "HEAD")
    (repo / "tracked").write_text("changed")
    row = read(request_card)["places"][0]
    assert row["unpushed"] == 0 and row["uncommitted"] is True
    git(repo, "add", "tracked")
    assert read(request_card)["places"][0]["uncommitted"] is True


def test_no_comparison_is_unknown_even_when_status_is_known(world, request_card):
    root, reserve, _ = world
    git(root, "init", "-q", "-b", "main", "local")
    repo = root / "local"
    (repo / "tracked").write_text("new")
    reserve(repo / "tracked")
    row = read(request_card)["places"][0]
    assert row["unpushed"] is None and row["uncommitted"] is True
    commit(repo, "tracked")
    row = read(request_card)["places"][0]
    assert row["state"] == "no_remote" and row["unpushed"] is None and row["uncommitted"] is False
    git(repo, "remote", "add", "origin", "empty-fixture")
    row = read(request_card)["places"][0]
    assert row["state"] == "no_remote_refs" and row["unpushed"] is None


def test_recent_places_include_non_git_and_missing_folders(world, request_card):
    root, reserve, _ = world
    repo = repository(root)
    reserve(repo / "tracked")
    for number in range(5):
        folder = root / f"f{number}"
        folder.mkdir()
        reserve(folder / "entry")
    reserve(root / "gone" / "entry", root / "f2" / "later")
    data = read(request_card)
    assert data["more"] == 2
    assert [row["folder"] for row in data["places"]] == ["f2", "gone", "f4", "f3", "f1"]
    assert [row["state"] for row in data["places"]] == ["not_git", "missing", "not_git", "not_git", "not_git"]
    assert all(row["unpushed"] is None and row["uncommitted"] is None for row in data["places"])


def test_same_named_checkouts_and_other_reservers_stay_separate(world, request_card):
    root, reserve, db = world
    repo = repository(root)
    (root / "nested").mkdir()
    other = repository(root / "nested", "topic")
    work = root / "topic"
    git(repo, "worktree", "add", "-qb", "topic", str(work))
    reserve(work / "a", other / "b")
    db.execute("INSERT INTO projects VALUES (2, '/other')")
    db.execute("INSERT INTO agents VALUES (4, 2, 'ElsewhereFixture', 'codex')")
    reserve(work / "a", agent=4, project=2)
    reserve(work / "a", agent=3)
    reserve(other / "a", agent=2)
    for agent in range(5, 9):
        db.execute("INSERT INTO agents VALUES (?, 1, ?, 'codex')", (agent, f"Fixture{agent}"))
        reserve(work / "b", work / "c", agent=agent)
    rows = {row["repository"]: row for row in read(request_card)["places"]}
    assert rows["topic"]["shared_with"] == ["OtherFixture"]
    assert rows["launch"]["shared_with"] == ["Fixture8", "Fixture7", "Fixture6"]
    assert rows["launch"]["shared_more"] == 1


def test_unusable_reservations_never_fall_back_to_a_parent_or_launch(world, request_card, monkeypatch):
    root, reserve, _ = world
    outside = repository(root.parent, "allowed-other")
    (root / "link").symlink_to(outside, target_is_directory=True)
    nested = root / "nested"
    nested.mkdir()
    (nested / ".git").symlink_to(outside / ".git", target_is_directory=True)
    work = root / "linked"
    git(outside, "worktree", "add", "-qb", "linked", str(work))
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: calls.append(a))
    for path in (None, "src/relative", outside / "tracked", root / ".." / outside.name / "tracked",
                 root / "link/tracked", nested / "tracked", work / "tracked"):
        if path:
            reserve(path)
        data = read(request_card)
        assert data["known"] is False and data["places"] == []
    assert calls == []


def test_project_and_instance_owners_are_checked_before_reading(world, request_card, monkeypatch):
    from bin.lib.instance_scope import InstanceScope

    root, reserve, db = world
    reserve(root / "file")
    assert request_card(ROUTE + "?name=RemoteFixture")[0] == 404
    assert request_card(ROUTE + "?name=MissingFixture")[0] == 404
    db.executescript("""
        CREATE TABLE mail_instances (id INTEGER PRIMARY KEY, instance_id TEXT);
        INSERT INTO mail_instances VALUES (1, 'fixture-id');
        CREATE TABLE namespace_metadata (key TEXT PRIMARY KEY, value TEXT);
        INSERT INTO namespace_metadata VALUES ('scope_mode', 'instance');
    """)
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", InstanceScope("/fixture", frozenset(), "fixture-id"))
    assert read(request_card)["known"] is True
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", InstanceScope("/fixture", frozenset(), "other-id"))
    assert request_card()[0] == 503
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", None)
    db.execute("INSERT INTO projects VALUES (2, '/other')")
    db.execute("INSERT INTO agents VALUES (4, 2, 'CopperFixture', 'codex')")
    assert request_card()[0] == 404


def test_only_explicit_local_card_requests_reach_mail(request_card, monkeypatch):
    def unexpected():
        pytest.fail("must reject before opening Mail")

    monkeypatch.setattr(server, "_db", unexpected)
    assert request_card(opt_in=False)[0] == 403
    for key, value in ((HEADER, "1"), ("Origin", "https://example.invalid"), ("Forwarded", "for=proxy"),
                       ("X-Forwarded-For", "192.0.2.1"), ("Referer", "https://example.invalid/"),
                       ("Sec-Fetch-Site", "cross-site")):
        assert request_card(headers=[(key, value)])[0] == 403
    for query in ("", "?name=", "?name=../foo", "?name=CopperFixture&name=", "?name=CopperFixture&path="):
        assert request_card(ROUTE + query)[0] == 400
    monkeypatch.setattr(server, "_is_loopback_client", lambda _: False)
    assert request_card()[0] == 403


def test_no_changes_to_the_ordinary_roster_or_peer_routes(world, request_card, monkeypatch):
    assert ROUTE not in server._PEER_RELAY_ALLOWED_GET_PATHS
    assert ROUTE not in mobile_relay.PEER_RELAY_ALLOWED_GET_PATHS
    calls = []
    monkeypatch.setattr(server, "build_agents", lambda *args, **kwargs: [{"name": "CopperFixture"}])
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: calls.append(a))
    server.invalidate_display_reuse()
    try:
        status, _, body = request_card("/api/agents", opt_in=False)
        assert status == 200 and b"unpushed" not in body and calls == []
    finally:
        server.invalidate_display_reuse()


def test_filter_is_not_executed_and_index_is_unchanged(world, request_card):
    root, reserve, _ = world
    repo = repository(root)
    reserve(repo / "tracked")
    git(repo, "config", "filter.fixture.clean", "touch filter-ran; cat")
    index = repo / ".git/index"
    os.utime(repo / "tracked", (1, 1))
    before = index.read_bytes()
    assert read(request_card)["places"][0]["uncommitted"] is False
    (repo / ".gitattributes").write_text("tracked filter=fixture\n")
    row = read(request_card)["places"][0]
    assert row["unpushed"] == 0 and row["uncommitted"] is None
    assert not (repo / "filter-ran").exists() and index.read_bytes() == before


@pytest.mark.parametrize("failure", ["rev-list", "status"])
def test_a_failed_check_does_not_invent_a_zero_or_discard_the_other_result(
        world, request_card, monkeypatch, failure):
    root, reserve, _ = world
    repo = repository(root)
    commit(repo, "loose")
    (repo / "draft").write_text("new")
    reserve(repo / "draft")
    run = subprocess.run

    def limited(command, **options):
        assert 0 < options["timeout"] <= 2
        assert "--no-optional-locks" in command and "core.fsmonitor=false" in command
        assert options["env"]["GIT_NO_LAZY_FETCH"] == "1"
        assert "GIT_DIR" not in options["env"]
        if failure in command:
            raise subprocess.TimeoutExpired(command, options["timeout"])
        return run(command, **options)

    monkeypatch.setenv("GIT_DIR", str(root / "not-a-checkout"))
    monkeypatch.setattr(subprocess, "run", limited)
    row = read(request_card)["places"][0]
    if failure == "status":
        assert row["unpushed"] == 1 and row["uncommitted"] is None
    else:
        assert row["unpushed"] is None and row["uncommitted"] is True


@pytest.mark.skipif(os.geteuid() == 0, reason="file modes do not restrict root")
@pytest.mark.parametrize("tracked", [False, True])
def test_a_folder_git_cannot_read_is_unknown_instead_of_clean(world, request_card, tracked):
    root, reserve, _ = world
    repo = repository(root)
    reserve(repo / "tracked")
    hidden = repo / "hidden"
    hidden.mkdir()
    if tracked:
        commit(repo, "hidden/note")
    (hidden / "note").write_text("draft")
    hidden.chmod(0)
    try:
        row = read(request_card)["places"][0]
    finally:
        hidden.chmod(0o700)
    assert row["unpushed"] == int(tracked) and row["uncommitted"] is None
    assert read(request_card)["places"][0]["uncommitted"] is True


def test_unchecked_distinguishes_no_history_from_only_skipped_reservations(world, request_card):
    _, reserve, _ = world
    reserve("other/private", agent=2)
    empty = read(request_card)
    assert empty["unchecked"] is False
    reserve("private/relative")
    data = read(request_card)
    assert data["unchecked"] is True and data["known"] is False and data["places"] == []


def test_skipped_reservations_add_only_a_flag_to_a_clean_result(world, request_card):
    root, reserve, db = world
    repo = repository(root)
    reserve(repo / "tracked")
    clean = read(request_card)
    assert clean["unchecked"] is False and clean["places"][0]["unpushed"] == 0
    link = root / "private-link"
    link.symlink_to(repo, target_is_directory=True)
    for path in (root.parent / "outside", link / "tracked", repo / "tracked" / "unreachable"):
        reserve(path)
        data = read(request_card)
        assert data["unchecked"] is True
        assert data == {**clean, "unchecked": True, "checked_at": data["checked_at"]}
        db.execute("DELETE FROM file_reservations WHERE path_pattern = ?", (str(path),))


def _write_antigravity_agents(repo, *, include_gitignore=False):
    agents = repo / ".agents"
    rules = agents / "rules"
    rules.mkdir(parents=True, exist_ok=True)
    (agents / "mcp_config.json").write_text('{"mcpServers": {}}\n')
    (agents / "hooks.json").write_text("{}\n")
    (rules / "orrery-tool-refusals.md").write_text("fixture rule\n")
    if include_gitignore:
        (agents / ".gitignore").write_text(
            "/mcp_config.json\n/hooks.json\n/rules/orrery-tool-refusals.md\n/.gitignore\n"
        )
    return agents


@pytest.mark.parametrize("gitignore_content", [None, "", "/mcp_config.json\n/hooks.json\n/rules/orrery-tool-refusals.md\n/.gitignore\n"])
def test_only_untracked_antigravity_launcher_files_are_not_dirty(world, request_card, gitignore_content):
    root, reserve, _ = world
    repo = repository(root)
    reserve(repo / "tracked")
    agents = _write_antigravity_agents(repo, include_gitignore=gitignore_content is not None)
    if gitignore_content is not None:
        (agents / ".gitignore").write_text(gitignore_content)
    row = read(request_card)["places"][0]
    assert row["unpushed"] == 0 and row["uncommitted"] is False


@pytest.mark.parametrize("extra_rel", [
    ".agents/note.md",
    ".agents/rules/custom.md",
    ".agents/skills/mod/SKILL.md",
])
def test_user_file_inside_agents_stays_dirty(world, request_card, extra_rel):
    root, reserve, _ = world
    repo = repository(root)
    reserve(repo / "tracked")
    _write_antigravity_agents(repo)
    extra = repo / extra_rel
    extra.parent.mkdir(parents=True, exist_ok=True)
    extra.write_text("user content\n")
    assert read(request_card)["places"][0]["uncommitted"] is True


@pytest.mark.parametrize("tracked_rel,state,expected", [
    (".agents/mcp_config.json", "tracked_clean_with_others_untracked", False),
    (".agents/mcp_config.json", "modified", True),
    (".agents/hooks.json", "staged", True),
    (".agents/rules/orrery-tool-refusals.md", "deleted", True),
])
def test_tracked_antigravity_launcher_file_status(world, request_card, tracked_rel, state, expected):
    root, reserve, _ = world
    repo = repository(root)
    reserve(repo / "tracked")
    _write_antigravity_agents(repo)
    target = repo / tracked_rel
    if state == "staged":
        git(repo, "add", tracked_rel)
    else:
        git(repo, "add", tracked_rel)
        git(repo, "commit", "-qm", "track launcher file")
        if state == "modified":
            target.write_text('{"changed": true}\n')
        elif state == "deleted":
            target.unlink()
    assert read(request_card)["places"][0]["uncommitted"] is expected


@pytest.mark.parametrize("kind", ["untracked_other", "modified_tracked"])
def test_other_worktree_change_with_agents_stays_dirty(world, request_card, kind):
    root, reserve, _ = world
    repo = repository(root)
    reserve(repo / "tracked")
    _write_antigravity_agents(repo)
    if kind == "untracked_other":
        (repo / "draft.txt").write_text("work in progress\n")
    else:
        (repo / "tracked").write_text("edited\n")
    assert read(request_card)["places"][0]["uncommitted"] is True
