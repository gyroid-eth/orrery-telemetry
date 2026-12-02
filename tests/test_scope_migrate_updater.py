"""Exercise updater admission from the installer with only fixture-owned state."""

from contextlib import closing
import json
import socket
import sqlite3
import subprocess

import pytest

from test_scope_migration_plan import ROOT, Stack, _snapshot, run, stack_env


def updater(stack, mode, *, home=None, **settings):
    result = subprocess.run(
        ["/bin/bash", str(ROOT / "scripts/install.sh"), "--scope-migration-preflight",
         "--install-dir", str(home or stack.home), "--mail", mode],
        env=stack_env(stack) | settings, capture_output=True, text=True, timeout=30,
    )
    return result.returncode, json.loads(result.stdout)


def test_updater_reuses_plan_and_blocks_mixed_live_and_retired_group(tmp_path):
    stack = Stack(tmp_path, projects=[
        {"slug": "one", "agents": [("Mixed", False), ("Retired", True), ("Other", True)]},
        {"slug": "two", "agents": [("Mixed", True), ("Retired", True), ("Other", True)]},
    ])
    try:
        before = _snapshot(stack)
        rc, preview, _ = run(stack, mode="auto")
        gated_rc, admission = updater(stack, "auto")
        assert (rc, gated_rc) == (2, 2)
        assert admission == preview
        assert admission["cutover"] == {"result": "blocked", "reason": "PLAN_BLOCKED", "exit_code": 2}
        groups = {row["name"]: row for row in admission["database"]["collisions"]["agent_names"]}
        assert groups["Mixed"]["live_agent_ids"] == [1]
        assert "renames" not in groups["Mixed"]
        assert groups["Retired"]["renames"] == {"2": "Retired__retired_p1", "5": "Retired__retired_p2"}
        assert groups["Other"]["renames"] == {"3": "Other__retired_p1", "6": "Other__retired_p2"}
        assert _snapshot(stack) == before

        # Simulate retirement by the original owning project inside the fixture.
        with closing(sqlite3.connect(stack.db)) as connection, connection:
            connection.execute("UPDATE agents SET retired_at=? WHERE id=1", ("2026-01-01T00:00:00Z",))
        before = _snapshot(stack)
        gated_rc, admission = updater(stack, "auto")
        assert gated_rc == 0
        assert admission["cutover"]["result"] == "ready"
        groups = {row["name"]: row for row in admission["database"]["collisions"]["agent_names"]}
        assert groups["Mixed"]["renames"] == {"1": "Mixed__retired_p1", "4": "Mixed__retired_p2"}
        assert _snapshot(stack) == before
    finally:
        stack.close()


@pytest.mark.parametrize(("mode", "scope", "expected"), [
    ("update", "project", (2, "blocked", "MAIL_AUTO_REQUIRED")),
    ("auto", "project", (0, "ready", "MANAGED_PROJECT_SCOPE")),
    ("keep", "instance", (0, "not-needed", "ALREADY_INSTANCE")),
])
def test_updater_reports_the_cutover_boundary_without_installing(tmp_path, mode, scope, expected):
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    stack = Stack(tmp_path, projects=[{"slug": "one", "agents": [("Example", False)]}],
                  scope_mode=scope, source_id=head, services="none")
    try:
        before = _snapshot(stack)
        code, plan = updater(stack, mode)
        admit = plan["cutover"]
        assert (code, admit["result"], admit["reason"]) == expected
        assert code == admit["exit_code"]
        assert plan["exit_code"] == 0
        assert _snapshot(stack) == before
    finally:
        stack.close()


def test_updater_ignores_parent_mail_settings(tmp_path, monkeypatch):
    stack = Stack(tmp_path, projects=[{"slug": "fixture-project"}])
    try:
        expected_code, expected_plan = updater(stack, "auto")
        assert expected_code == 0
        parent_db = tmp_path / "parent.sqlite3"
        parent_db.write_bytes(b"fixture for an unrelated caller")
        monkeypatch.setenv("AGENTSTACK_MAIL_DB", str(parent_db))
        monkeypatch.setenv("AGENTSTACK_RUNTIME_DIR", str(tmp_path / "foreign-runtime"))
        monkeypatch.setenv("AGENTSTACK_MCP_URL", f"http://127.0.0.1:{stack.port}/inherited")
        assert updater(stack, "auto") == (expected_code, expected_plan)
        assert not {"AGENTSTACK_MAIL_DB", "AGENTSTACK_RUNTIME_DIR", "AGENTSTACK_MCP_URL"} & stack_env(stack).keys()
        assert parent_db.read_bytes() == b"fixture for an unrelated caller"
    finally:
        stack.close()


def test_updater_refuses_a_changed_or_unreadable_mail_database(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one"}])
    try:
        stack.db.unlink()
        before = _snapshot(stack)
        code, plan = updater(stack, "auto")
        assert code == 3
        assert "MAIL_DB_MISSING" in {entry["code"] for entry in plan["reasons"]}
        assert plan["cutover"] == {"result": "unknown", "reason": "PLAN_UNKNOWN", "exit_code": 3}
        assert _snapshot(stack) == before
    finally:
        stack.close()


def test_updater_distinguishes_a_fresh_home_from_an_unmanaged_existing_database(tmp_path):
    stack = Stack(tmp_path, projects=[{"slug": "one"}])
    try:
        before = _snapshot(stack)
        fresh = tmp_path / "fresh"
        with socket.socket() as unused:
            unused.bind(("127.0.0.1", 0))
            endpoint = f"http://127.0.0.1:{unused.getsockname()[1]}/mcp"
            code, plan = updater(stack, "auto", home=fresh, AGENTSTACK_MCP_URL=endpoint)
            assert code == 0
            assert plan["cutover"]["reason"] == "FRESH_INSTALL"
            code, plan = updater(stack, "auto", home=fresh, AGENTSTACK_MCP_URL=endpoint,
                                 AGENTSTACK_MAIL_DB=str(stack.db))
            assert code == 3
            assert plan["cutover"]["reason"] == "EXISTING_MAIL_WITHOUT_INSTALL_RECORD"
        assert not fresh.exists()
        assert _snapshot(stack) == before
    finally:
        stack.close()
