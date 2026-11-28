"""Exercise the in-place guard with real Mail on a fixture-only endpoint."""

from contextlib import closing
import json
import sqlite3
import subprocess
import sys

import pytest

from test_reservation_conflict_http import ROOT, call, clean_env, mail  # noqa: F401


def run_hook(hook, payload, env, cwd):
    return subprocess.run(hook, input=json.dumps(payload), text=True,
                          capture_output=True, env=env, cwd=cwd, timeout=15)


def write_state(path, data):
    path.write_text(json.dumps(data))
    path.chmod(0o600)


@pytest.fixture
def protection(mail, tmp_path):
    # Only the fixture DB is switched. The outer Mail fixture is shared by
    # this test module on each worker, so undo the marker after every case.
    project = tmp_path.resolve() / "project"
    project.mkdir()
    call(mail, "ensure_project", human_key=str(project))
    call(mail, "register_agent", project_key=str(project), name="EditorAlpha",
         program="codex", model="fixture")
    with closing(sqlite3.connect(mail["db"])) as conn, conn:
        baseline = conn.execute("SELECT id FROM projects WHERE human_key = ?", (str(project),)).fetchone()[0]
        assert conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0] == 1
        conn.execute("CREATE TABLE namespace_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        conn.execute("INSERT INTO namespace_metadata VALUES ('scope_mode', 'instance')")
    install = tmp_path / "install"
    descriptor = install / "connections/local.json"
    descriptor.parent.mkdir(parents=True)
    write_state(descriptor, {"scope_mode": "instance", "canonical_project_key": str(project),
                             "expected_server_instance_id": call(mail, "health_check")["server_instance_id"]})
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
    return pre, [*pre, "--post"], {**base, "tool_name": "apply_patch", "tool_input": {"command": patch}}


@pytest.mark.parametrize("kind", ["claude", "codex"])
def test_file_scope_states_and_checked_post_lease(protection, kind):
    mail, project, ledger, descriptor, env = protection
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
    ledger.write_text("broken after the edit was admitted")
    assert run_hook(post, {**event, "error": "write failed"}, env, project).returncode == 0
    with closing(sqlite3.connect(mail["db"])) as conn:
        assert conn.execute("SELECT COUNT(*) FROM file_reservations WHERE released_ts IS NULL").fetchone() == (2,)
    assert run_hook(post, {**event, "error": ""}, env, project).returncode == 0
    with closing(sqlite3.connect(mail["db"])) as conn:
        active = conn.execute("SELECT id FROM file_reservations WHERE released_ts IS NULL").fetchall()
    assert active == [(granted[1]["id"],)]

    write_state(descriptor, {"scope_mode": "project"})
    legacy = run_hook(pre, event, env, project)
    assert "PROTECTED_ROOTS_STATE_INVALID" not in legacy.stderr
    assert legacy.returncode == 2, legacy.stderr
