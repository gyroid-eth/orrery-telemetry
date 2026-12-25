"""POST /api/agent-role carries the optional task override.

The peer snapshot advertises the capability on live rows so an older peer
(without the field) does not grow a Task editor in a newer cockpit.
"""
from __future__ import annotations

import json
import threading
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import ANY

import pytest

import dashboard.server as server


@pytest.fixture
def role_env(monkeypatch, tmp_path):
    path = tmp_path / "runtime" / "annotations.json"
    monkeypatch.setattr(server, "ANNOT_PATH", str(path))
    monkeypatch.setattr(server, "LEGACY_ANNOT_PATH", str(tmp_path / "legacy.json"))
    monkeypatch.setattr(server, "_ANNOT_CACHE", {"path": "", "version": None, "data": {}})
    monkeypatch.setattr(server, "lookup_agent", lambda name: {
        "name": name, "category": "agent", "program": "claude-code"})
    return path


def test_task_with_role_is_saved_and_returned(role_env):
    status, result = server._update_agent_role(
        {"name": "BuilderFixture", "role": "builder", "task": "  Review fixtures  "})
    assert status == 200 and result["ok"] is True
    assert result["annot"] == {
        "name": "BuilderFixture", "role": "builder", "group": "",
        "task": "Review fixtures", "role_updated_at": ANY}
    assert server._annotations()["BuilderFixture"] == {
        "role": "builder", "group": "", "task": "Review fixtures", "role_updated_at": ANY}


def test_task_omitted_only_changes_the_role_and_keeps_the_task(role_env):
    server._write_annotation("BuilderFixture", role="builder", task="Keep me")
    status, result = server._update_agent_role(
        {"name": "BuilderFixture", "role": "reviewer"})
    assert status == 200
    assert result["annot"]["role"] == "reviewer"
    assert result["annot"]["task"] == "Keep me"
    assert server._annotations()["BuilderFixture"]["task"] == "Keep me"


def test_old_role_only_request_shape_is_accepted(role_env):
    status, result = server._update_agent_role(
        {"name": "BuilderFixture", "role": "reviewer"})
    assert status == 200 and result["ok"] is True
    # The response always carries the task slot; empty means no override.
    assert result["annot"]["task"] == ""
    assert "task" not in server._annotations()["BuilderFixture"]


def test_empty_task_clears_the_override_without_removing_the_role(role_env):
    server._write_annotation("BuilderFixture", role="builder", task="Old task")
    status, result = server._update_agent_role(
        {"name": "BuilderFixture", "role": "builder", "task": ""})
    assert status == 200 and result["annot"]["task"] == ""
    assert server._annotations()["BuilderFixture"] == {"role": "builder", "group": "", "role_updated_at": ANY}


def test_unknown_field_is_still_rejected(role_env):
    status, result = server._update_agent_role(
        {"name": "BuilderFixture", "role": "builder", "group": "fixtures"})
    assert status == 400 and result["ok"] is False


def test_http_agent_role_accepts_task(role_env):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        request = urllib.request.Request(
            f"http://127.0.0.1:{httpd.server_port}/api/agent-role",
            data=json.dumps({"name": "BuilderFixture", "role": "builder",
                             "task": "HTTP task"}).encode(),
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(request) as response:
            result = json.load(response)
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2)
    assert result["ok"] is True
    assert result["annot"]["task"] == "HTTP task"


def test_local_peer_row_advertises_the_task_capability():
    machine = {"id": "peer-node-local", "mail_instance_id": "peer-node-local",
               "peer_id": "node-local", "name": "node-local", "slug": "node-local",
               "glyph": "●", "glyph_id": "circle", "emoji": None, "color": "#fff",
               "tone_token": "local", "pattern_id": "solid"}
    row = server._format_peer_snapshot_agent(
        {"name": "LocalFixture", "category": "agent", "program": "claude-code",
         "running": True},
        machine, is_local=True, directory_stale=False)
    assert row["agent_role_task"] is True


def test_peer_snapshot_preserves_only_a_newer_peer_capability():
    machine = {"id": "peer-node-b", "mail_instance_id": "peer-node-b", "peer_id": "node-b",
               "name": "node-b", "slug": "node-b", "glyph": "●", "glyph_id": "circle",
               "emoji": None, "color": "#fff", "tone_token": "peer-a", "pattern_id": "solid"}
    new = server._format_peer_snapshot_agent(
        {"name": "RemoteNew", "category": "agent", "program": "claude-code",
         "running": True, "agent_role_task": True},
        machine, is_local=False, directory_stale=False)
    old = server._format_peer_snapshot_agent(
        {"name": "RemoteOld", "category": "agent", "program": "claude-code",
         "running": True},
        machine, is_local=False, directory_stale=False)
    assert new["agent_role_task"] is True
    assert "agent_role_task" not in old
