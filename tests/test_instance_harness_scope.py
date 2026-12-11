"""Exercise the in-place guard with real Mail on a fixture-only endpoint."""

from contextlib import closing
import json
import sqlite3
import subprocess
import sys
import time
from types import SimpleNamespace
import unicodedata

import pytest

from test_reservation_conflict_http import ROOT, call, clean_env, mail  # noqa: F401


def run_hook(hook, payload, env, cwd):
    return subprocess.run(hook, input=json.dumps(payload), text=True,
                          capture_output=True, env=env, cwd=cwd, timeout=15)


def write_state(path, data):
    path.write_text(json.dumps(data))
    path.chmod(0o600)


@pytest.fixture
def protection(mail, tmp_path, request):
    # Only the fixture DB is switched. The outer Mail fixture is shared by
    # this test module on each worker, so undo the marker after every case.
    instance = getattr(request, "param", True)
    project = tmp_path.resolve() / "project"
    project.mkdir()
    call(mail, "ensure_project", human_key=str(project))
    call(mail, "register_agent", project_key=str(project), name="EditorAlpha",
         program="codex", model="fixture")
    with closing(sqlite3.connect(mail["db"])) as conn, conn:
        baseline = conn.execute("SELECT id FROM projects WHERE human_key = ?", (str(project),)).fetchone()[0]
        assert conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 1
        if instance:
            conn.execute("CREATE TABLE namespace_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            conn.execute("INSERT INTO namespace_metadata VALUES ('scope_mode', 'instance')")
    install = tmp_path / "install"
    descriptor = install / "connections/local.json"
    descriptor.parent.mkdir(parents=True)
    scope = {"scope_mode": "project"}
    if instance:
        scope = {"scope_mode": "instance", "canonical_project_key": str(project),
                 "expected_server_instance_id": call(mail, "health_check")["server_instance_id"]}
    write_state(descriptor, scope)
    ledger = install / "protected-roots.json"
    env = clean_env()
    env.update(HOME=str(install.parent), AGENTSTACK_HOME=str(install),
               AGENTSTACK_RUNTIME_DIR=str(install / "runtime"), AGENTSTACK_PYTHON=sys.executable,
               AGENTSTACK_LABEL_PREFIX="org.agentstack.test.instance-scope",
               AGENTSTACK_PROJECT_KEY=str(project), AGENTSTACK_PROTECTED_ROOTS=str(project),
               AGENT_NAME="EditorAlpha", AGENTSTACK_MCP_URL=mail["url"],
               AGENTSTACK_MAIL_HTTP_BEARER_MODE="disabled", AGENTSTACK_MAIL_OUTAGE_POLICY="block",
               FILE_RESERVATION_RETRY_DELAY_SECONDS="0", AGENTSTACK_RELEASE_GRACE_SECONDS="0")
    try:
        yield mail, project, ledger, descriptor, env
    finally:
        with closing(sqlite3.connect(mail["db"])) as conn, conn:
            if instance:
                conn.execute("DROP TABLE namespace_metadata")
            for table in ("file_reservations", "agents"):
                conn.execute(f"DELETE FROM {table} WHERE project_id = ?", (baseline,))
            conn.execute("DELETE FROM projects WHERE id = ?", (baseline,))


def edit_case(kind, project):
    base = {"session_id": "instance-fixture", "cwd": str(project), "tool_use_id": "edit-1"}
    if kind == "claude":
        pre = ["bash", str(ROOT / "hooks/check-file-reservation.sh")]
        post = ["bash", str(ROOT / "hooks/release-file-reservation.sh")]
        return pre, post, {**base, "tool_name": "Write", "tool_input": {"file_path": "note.txt"}}
    pre = [sys.executable, str(ROOT / "hooks/check-codex-file-reservation.py")]
    patch = "*** Begin Patch\n*** Add File: note.txt\n+text\n*** End Patch"
    return pre, None, {**base, "tool_name": "apply_patch", "tool_input": {"command": patch}}


@pytest.mark.parametrize("kind", ["claude", "codex"])
def test_file_scope_states_and_checked_post_lease(protection, kind):
    mail, project, ledger, _, env = protection
    pre, post, event = edit_case(kind, project)
    for data in (None, {"schema_version": 1, "state": "migrating", "roots": []},
                 {"schema_version": 20, "state": "active", "roots": []}):
        if data is not None:
            write_state(ledger, data)
        blocked = run_hook(pre, event, env, project)
        assert blocked.returncode == 2 and "PROTECTED_ROOTS_STATE_INVALID" in blocked.stderr

    write_state(ledger, {"schema_version": 1, "state": "active", "roots": []})
    assert run_hook(pre, event, env, project).returncode == 0
    write_state(ledger, {"schema_version": 1, "state": "active",
                         "roots": [{"path": str(project), "shared_id": None}]})
    denied = run_hook(pre, event, env, project)
    assert denied.returncode == 2, denied.stderr
    paths = [str(project / "note.txt"), str(project / "other.txt")]
    granted = call(mail, "file_reservation_paths", agent_name="EditorAlpha", paths=paths)["granted"]
    allowed = run_hook(pre, event, env, project)
    assert allowed.returncode == 0, allowed.stderr
    if post is None:
        return  # The already-approved Codex plugin only invokes PreToolUse.
    ledger.write_text("broken after the edit was admitted")
    assert run_hook(post, {**event, "error": "write failed"}, env, project).returncode == 0
    with closing(sqlite3.connect(mail["db"])) as conn:
        assert conn.execute("SELECT COUNT(*) FROM file_reservations WHERE released_ts IS NULL").fetchone() == (2,)
    assert run_hook(post, {**event, "error": ""}, env, project).returncode == 0
    with closing(sqlite3.connect(mail["db"])) as conn:
        active = conn.execute("SELECT id FROM file_reservations WHERE released_ts IS NULL").fetchall()
    assert active == [(granted[1]["id"],)]


@pytest.mark.skipif(sys.platform != "darwin", reason="requires macOS Unicode-equivalent filenames")
def test_instance_edit_keeps_reservation_when_filename_changes_from_nfc_to_nfd(protection):
    mail, project, ledger, _, env = protection
    write_state(ledger, {"schema_version": 1, "state": "active",
                         "roots": [{"path": str(project), "shared_id": None}]})
    nfc = project / "ガイド.md"
    nfd = project / unicodedata.normalize("NFD", nfc.name)
    assert nfc != nfd
    owner = {"agent_name": "EditorAlpha"}
    lease, = call(mail, "file_reservation_paths", **owner, paths=[str(nfc)])["granted"]
    pre, post, event = edit_case("claude", project)
    event.update(tool_name="Edit", tool_input={"file_path": str(nfc)})
    nfc.write_text("fixture")
    first = run_hook(pre, event, env, project)
    assert first.returncode == 0, first.stderr

    temporary = nfc.rename(project / "sync-stage")
    temporary.rename(nfd)
    assert nfd.name in {entry.name for entry in project.iterdir()}
    assert nfc.samefile(nfd)
    event["tool_input"]["file_path"] = str(nfd)
    allowed = run_hook(pre, event, env, project)
    assert allowed.returncode == 0, allowed.stderr

    renewed = call(mail, "renew_file_reservations", **owner, paths=[str(nfd)])
    assert renewed["renewed"] == 1
    assert renewed["conflict_check"]["paths"] == [str(nfd)]
    reused, = call(mail, "file_reservation_paths", **owner, paths=[str(nfd)])["granted"]
    assert reused["id"] == lease["id"]
    call(mail, "register_agent", name="EditorBeta", program="codex", model="fixture")
    conflict = call(mail, "file_reservation_paths", agent_name="EditorBeta", paths=[str(nfd)])
    assert not conflict["granted"] and conflict["conflicts"][0]["holders"][0]["agent"] == "EditorAlpha"
    nfd.write_text("edited through the NFD spelling")
    assert nfc.read_text() == "edited through the NFD spelling"
    assert run_hook(post, {**event, "error": ""}, env, project).returncode == 0
    assert call(mail, "renew_file_reservations", **owner, file_reservation_ids=[lease["id"]])["renewed"] == 0
    acquired, = call(mail, "file_reservation_paths", **owner, paths=[str(nfd)])["granted"]
    assert acquired["path_pattern"] == str(nfc)
    with closing(sqlite3.connect(mail["db"])) as conn, conn:
        conn.execute("UPDATE file_reservations SET path_pattern=? WHERE id=?", (str(nfd), acquired["id"]))
    old = call(mail, "renew_file_reservations", **owner, paths=[str(nfc)])
    assert [row["id"] for row in old["file_reservations"]] == [acquired["id"]]
    assert run_hook(pre, event, env, project).returncode == 0


def test_instance_comparison_keeps_unicode_distinct_on_byte_distinguishing_filesystem(tmp_path, monkeypatch):
    from agentstack_mail import app, reservation_paths

    monkeypatch.setattr(reservation_paths, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(reservation_paths, "unicode_rule_at", lambda _: "exact")
    nfc = str(tmp_path / "ガイド.md")
    nfd = unicodedata.normalize("NFD", nfc)
    assert reservation_paths.instance_path_key(nfd) == nfd
    assert not app._reservation_paths_overlap(nfc, nfd, instance=True)


def test_instance_hfs_keeps_supplementary_spellings_distinct(tmp_path, monkeypatch):
    from agentstack_mail import app, reservation_paths

    monkeypatch.setattr(reservation_paths, "sys", SimpleNamespace(platform="darwin"))
    monkeypatch.setattr(reservation_paths, "unicode_rule_at", lambda _: "hfs")
    original = str(tmp_path / "\U0001D15E.txt")
    decomposed = str(tmp_path / "\U0001D157\U0001D165.txt")
    assert unicodedata.normalize("NFC", original) == decomposed
    assert not app._reservation_paths_overlap(original, decomposed, instance=True)


@pytest.mark.skipif(sys.platform != "darwin", reason="requires macOS Unicode-equivalent filenames")
def test_instance_delayed_release_survives_moved_unicode_parent(protection):
    mail, project, ledger, _, env = protection
    write_state(ledger, {"schema_version": 1, "state": "active",
                         "roots": [{"path": str(project), "shared_id": None}]})
    parent = project / unicodedata.normalize("NFD", "ガイド")
    parent.mkdir()
    target = parent / "note.txt"
    target.write_text("fixture")
    owner = {"agent_name": "EditorAlpha"}
    lease, = call(mail, "file_reservation_paths", **owner, paths=[str(target)])["granted"]
    assert lease["path_pattern"] == unicodedata.normalize("NFC", str(target))
    assert lease["path_pattern"] != str(target)
    with closing(sqlite3.connect(mail["db"])) as conn, conn:
        conn.execute("UPDATE file_reservations SET path_pattern=? WHERE id=?", (str(target), lease["id"]))

    pre, post, event = edit_case("claude", project)
    event.update(tool_name="Edit", tool_input={"file_path": str(target)})
    allowed = run_hook(pre, event, env, project)
    assert allowed.returncode == 0, allowed.stderr
    env["AGENTSTACK_RELEASE_GRACE_SECONDS"] = "2"
    assert run_hook(post, {**event, "error": ""}, env, project).returncode == 0
    state_dir = ledger.parent / "runtime/file_release_debounce"
    state_file, = state_dir.iterdir()
    parent.rename(project / "moved")
    deadline = time.monotonic() + 10
    while state_file.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not state_file.exists(), "delayed release worker did not finish"
    with closing(sqlite3.connect(mail["db"])) as conn:
        released, = conn.execute("SELECT released_ts FROM file_reservations WHERE id=?", (lease["id"],)).fetchone()
    assert released is not None


def test_instance_zero_release_is_recorded(protection):
    mail, project, ledger, _, env = protection
    write_state(ledger, {"schema_version": 1, "state": "active",
                         "roots": [{"path": str(project), "shared_id": None}]})
    owner = {"agent_name": "EditorAlpha"}
    lease, = call(mail, "file_reservation_paths", **owner, paths=[str(project / "note.txt")])["granted"]
    pre, post, event = edit_case("claude", project)
    allowed = run_hook(pre, event, env, project)
    assert allowed.returncode == 0, allowed.stderr
    assert call(mail, "release_file_reservations", **owner, file_reservation_ids=[lease["id"]])["released"] == 1
    assert run_hook(post, {**event, "error": ""}, env, project).returncode == 0
    log = ledger.parent / "runtime/release-failures.log"
    assert log.exists() and "expected 1, got 0" in log.read_text()


def test_instance_release_reaches_local_mail_with_http_proxy(protection):
    mail, project, ledger, _, env = protection
    write_state(ledger, {"schema_version": 1, "state": "active",
                         "roots": [{"path": str(project), "shared_id": None}]})
    lease, = call(mail, "file_reservation_paths", agent_name="EditorAlpha",
                  paths=[str(project / "note.txt")])["granted"]
    pre, post, event = edit_case("claude", project)
    checked = run_hook(pre, event, env, project)
    assert checked.returncode == 0, checked.stderr

    proxy = "http://127.0.0.1:1"
    released = run_hook(post, {**event, "error": ""}, {
        **env, "HTTP_PROXY": proxy, "http_proxy": proxy, "NO_PROXY": "", "no_proxy": "",
    }, project)
    assert released.returncode == 0, released.stderr
    with closing(sqlite3.connect(mail["db"])) as conn:
        released_at, = conn.execute(
            "SELECT released_ts FROM file_reservations WHERE id = ?", (lease["id"],)
        ).fetchone()
    assert released_at is not None


@pytest.mark.parametrize("protection", [False], indirect=True)
def test_project_protection_ignores_a_broken_ledger_with_real_mail(protection):
    mail, project, ledger, _, env = protection
    ledger.write_text("invalid ledger")
    ledger.chmod(0o600)
    pre, _, event = edit_case("claude", project)
    call(mail, "file_reservation_paths", agent_name="EditorAlpha", project_key=str(project), paths=["note.txt"])
    allowed = run_hook(pre, event, env, project)
    assert allowed.returncode == 0, allowed.stderr
    missing = run_hook(pre, {**event, "tool_input": {"file_path": "missing.txt"}}, env, project)
    assert missing.returncode == 2 and "has no reservation" in missing.stderr
    assert "PROTECTED_ROOTS_STATE_INVALID" not in missing.stderr


def test_unmanaged_antigravity_checks_ledger_before_registration_or_mail(protection):
    _, project, ledger, _, env = protection
    env.pop("AGENT_NAME")
    env["AGENTSTACK_UNMANAGED_POLICY"] = "block"
    hook = [sys.executable, str(ROOT / "hooks/gemini_interactive.py"), "user-guard"]
    event = {"conversationId": "unmanaged-fixture", "stepIdx": 1, "cwd": str(project),
             "toolCall": {"name": "write_file", "args": {"Path": "note.txt"}}}

    def decision(payload, environment=env):
        result = run_hook(hook, payload, environment, project)
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)["decision"]

    active = {"schema_version": 1, "state": "active", "roots": []}
    write_state(ledger, active)
    assert decision(event) == "allow"
    other = project / "protected"
    other.mkdir()
    write_state(ledger, {**active, "roots": [{"path": str(other), "shared_id": None}]})
    assert decision(event) == "allow"
    outage = {**env, "AGENTSTACK_MCP_URL": "http://127.0.0.1:1/mcp"}
    assert decision(event, outage) == "allow"
    protected = {**event, "toolCall": {"name": "write_file", "args": {"Path": "protected/note.txt"}}}
    assert decision(protected) == "deny"
    assert decision(protected, outage) == "deny"


@pytest.mark.parametrize("protection", [False, True], ids=["project", "instance"], indirect=True)
@pytest.mark.parametrize("kind", ["codex", "claude"])
def test_expired_owned_reservation_cannot_be_renewed_or_authorize_edit(protection, kind):
    service, project, ledger, _, env = protection
    write_state(ledger, {"schema_version": 1, "state": "active",
                         "roots": [{"path": str(project), "shared_id": None}]})
    instance = call(service, "health_check")["scope_mode"] == "instance"
    scope = {} if instance else {"project_key": str(project)}
    paths = [str(project / "note.txt") if instance else "note.txt"]
    owner = dict(scope, agent_name="EditorAlpha")
    lease, = call(service, "file_reservation_paths", **owner, paths=paths, ttl_seconds=900)["granted"]

    pre, _, event = edit_case(kind, project)
    renewed = call(service, "renew_file_reservations", **owner, file_reservation_ids=[lease["id"]])
    assert renewed["renewed"] == 1
    assert renewed["file_reservations"][0]["new_expires_ts"] > renewed["file_reservations"][0]["old_expires_ts"]
    assert run_hook(pre, event, env, project).returncode == 0

    expired = "2000-01-01 00:00:00.000000"
    with closing(sqlite3.connect(service["db"])) as conn, conn:
        conn.execute("UPDATE file_reservations SET expires_ts=? WHERE id=?", (expired, lease["id"]))
        conn.execute("UPDATE agents SET last_active_ts=? WHERE name='EditorAlpha'", (expired,))

    result = run_hook(pre, event, env, project)
    assert result.returncode == 2 and "has no reservation" in result.stderr, result.stderr
    for selector in ({"paths": paths}, {"file_reservation_ids": [lease["id"]]}, {}):
        result = call(service, "renew_file_reservations", **owner, **selector)
        assert result["renewed"] == 0 and result["file_reservations"] == []
        assert result["conflict_check"]["paths"] == selector.get("paths", [])
    with closing(sqlite3.connect(service["db"])) as conn:
        assert conn.execute("SELECT expires_ts, released_ts FROM file_reservations WHERE id=?",
                            (lease["id"],)).fetchone() == (expired, None)
        assert conn.execute("SELECT last_active_ts FROM agents WHERE name='EditorAlpha'").fetchone() == (expired,)
