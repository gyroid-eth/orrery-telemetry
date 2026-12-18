"""Isolated tests for the dot MCP tool provider and recipient references."""
from __future__ import annotations

import contextlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import socket
import threading
import time
from unittest import mock

import pytest

from orrery_chatgpt_mcp import dot_tools
from orrery_chatgpt_mcp.dot_binding import load_binding, load_connection, read_dashboard, write_binding_profile
from orrery_chatgpt_mcp.dot_tools import create_provider
from orrery_chatgpt_mcp.model import Dashboard, DashboardError, ToolError
from orrery_chatgpt_mcp.server import Config
from dot_test_support import (
    INSTANCE,
    PROJECT,
    FakeDashboard,
    RecordingBroker,
    StubRuntime,
    connection_profile,
    make_message,
    private_dir,
)


def _provider(tmp_path, *, enable_send=False, peer_snapshot="default", broker=None):
    root = private_dir(tmp_path / "root")
    connection = connection_profile(root)
    connection_path = root / "connection.json"
    profile = {
        "name": "DotCommander",
        "agent_id": 7,
        "project_key": PROJECT,
        "connection": str(connection_path),
        "lock_path": str(root / "binding.lock"),
    }
    profile_path = root / "binding.json"
    write_binding_profile(profile_path, **profile)
    loaded = load_binding(profile_path)
    connection = load_connection(connection_path)
    runtime = StubRuntime(loaded, connection)
    if peer_snapshot == "default":
        peer_snapshot = {
            "configured": True,
            "machines": [
                {"peer_id": "local", "name": "local", "isLocal": True,
                 "connection": {"state": "connected", "auth_state": "verified",
                                "directory_stale": False, "directory_synced_at": 111}},
                {"peer_id": "peer-a", "name": "peer-a", "isLocal": False,
                 "connection": {"state": "connected", "auth_state": "verified",
                                "directory_stale": False, "directory_synced_at": 456}},
            ],
            "agents": [
                {"peer_id": "local", "name": "QuietBohr", "isLocal": True, "agent_id": 5},
                {"peer_id": "peer-a", "name": "AmberLake", "agent_id": 9, "isLocal": False,
                 "program": "claude-code", "model": "m3", "running": True, "act_state": "wait",
                 "role": "helper", "last_active": 200},
            ],
        }
    roster = {
        "history_days": 30,
        "scope_mode": "project",
        "project_key": PROJECT,
        "agents": [
            {"name": "QuietBohr", "running": True, "category": "agent",
             "project_key": PROJECT, "harness_kind": "codex", "model": "m2",
             "act_state": "wait", "role": "worker", "last_active": 123, "mail_agent_id": 5},
        ],
    }
    dashboard = FakeDashboard(roster=roster, peer_snapshot=peer_snapshot)
    patcher = mock.patch.object(
        dot_tools.DotRuntime, "open", classmethod(lambda cls, path, **kwargs: runtime))
    patcher.start()
    try:
        provider = create_provider(
            {"binding_path": str(profile_path), "state_dir": str(private_dir(tmp_path / "state"))},
            dashboard, enable_send=enable_send, event_broker=broker)
    finally:
        patcher.stop()
    return provider, runtime, dashboard


def test_list_agents_integrates_local_and_peer_rows_with_recipient_refs(tmp_path):
    provider, runtime, dashboard = _provider(tmp_path)
    try:
        result = provider.invoke("orrery_list_agents", {})
        assert result["count"] == 2
        by_name = {row["name"]: row for row in result["agents"]}
        local = by_name["QuietBohr"]
        assert local["machine"] == "local"
        assert local["harness_kind"] == "codex"
        assert local["recipient_ref"]["machine"] == "local"
        assert local["recipient_ref"]["expected_agent_id"] == 5
        assert type(local["recipient_ref"]["synced_at"]) is int
        remote = by_name["AmberLake"]
        assert remote["machine"] == "peer-a"
        assert remote["stall_reason_code"] is None
        assert remote["recipient_ref"] == {
            "machine": "peer-a", "name": "AmberLake",
            "expected_agent_id": 9, "synced_at": 456,
        }
        peer_machine = next(m for m in result["machines"] if m["machine"] == "peer-a")
        assert peer_machine["connection"] == {
            "state": "connected", "auth_state": "verified",
            "directory_stale": False, "directory_synced_at": 456,
        }
        assert result["peer_error"] is None
        filtered = provider.invoke("orrery_list_agents", {"machine": "peer-a", "running_only": True})
        assert [row["name"] for row in filtered["agents"]] == ["AmberLake"]
        assert len(runtime.verify_calls) == 3
        assert "/api/agents?days=30" in dashboard.calls
        assert "/api/peer-snapshot" in dashboard.calls
    finally:
        provider.close()


def test_peer_directory_failure_keeps_local_agents_available(tmp_path):
    provider, runtime, _ = _provider(tmp_path, peer_snapshot=RuntimeError("offline"))
    try:
        result = provider.invoke("orrery_list_agents", {})
        assert [row["name"] for row in result["agents"]] == ["QuietBohr"]
        assert result["peer_error"]["code"] == "peer_snapshot_unavailable"
        assert result["peer_configured"] is False
    finally:
        provider.close()


def test_send_is_opt_in_and_direct_call_is_unknown_when_disabled(tmp_path):
    provider, runtime, _ = _provider(tmp_path, enable_send=False)
    try:
        names = [tool["name"] for tool in provider.definitions()]
        assert names == ["orrery_status", "orrery_list_agents", "orrery_read_inbox"]
        with pytest.raises(ToolError) as exc:
            provider.invoke("orrery_send_message", {
                "agent": "AmberLake", "subject": "s", "body": "b", "idempotency_key": "k"})
        assert exc.value.code == "unknown_tool"
        status = provider.invoke("orrery_status", {})
        assert status["send_enabled"] is False
        extra = provider.status_extra()
        for key in ("binding", "send_enabled", "send_budget", "window_overflow",
                    "gap_count", "quarantined_count", "last_persisted_message_id",
                    "ack_pending_count"):
            assert key in extra
    finally:
        provider.close()


def test_enabled_send_uses_guarded_store_and_rechecks_recipient(tmp_path):
    provider, runtime, _ = _provider(tmp_path, enable_send=True)
    try:
        names = [tool["name"] for tool in provider.definitions()]
        assert names[-1] == "orrery_send_message"
        runtime.whois_rows["AmberLake"] = {
            "id": 7, "name": "AmberLake", "project_id": 1, "program": "fixture", "retired_at": None}
        result = provider.invoke("orrery_send_message", {
            "recipient_ref": {"machine": "local", "name": "AmberLake",
                              "expected_agent_id": 7, "synced_at": 123},
            "subject": "task", "body": "body", "idempotency_key": "key-1"})
        assert result["status"] == "accepted"
        assert runtime.sent[0]["to"] == ["AmberLake"]
        runtime.whois_rows["AmberLake"] = {
            "id": 8, "name": "AmberLake", "project_id": 1, "program": "fixture", "retired_at": None}
        with pytest.raises(ToolError) as exc:
            provider.invoke("orrery_send_message", {
                "recipient_ref": {"machine": "local", "name": "AmberLake",
                                  "expected_agent_id": 7, "synced_at": 123},
                "subject": "task", "body": "body", "idempotency_key": "key-2"})
        assert exc.value.code == "recipient_changed"
        assert len(runtime.sent) == 1
    finally:
        provider.close()


def test_read_inbox_and_event_broker_through_provider(tmp_path):
    broker = RecordingBroker()
    provider, runtime, _ = _provider(tmp_path, enable_send=False, broker=broker)
    try:
        runtime.inbox = [make_message(1, "AmberLake"), make_message(2, "QuietBohr")]
        result = provider.invoke("orrery_read_inbox", {"limit": 1})
        assert [m["message_id"] for m in result["messages"]] == [1]
        assert result["has_more"] is True and result["next_since_id"] == 1
        assert result["untrusted_data"] is True
        assert broker.events == []
        assert runtime.ack_calls == []
        second = provider.invoke("orrery_read_inbox", {"since_id": 1})
        assert [m["message_id"] for m in second["messages"]] == [2]
        assert broker.events == []
        extra = provider.status_extra()
        assert extra["last_persisted_message_id"] == 2
        assert extra["ack_pending_count"] == 2
        assert extra["window_overflow"] is False and extra["gap_count"] == 0
        provider.store.sync_inbox()
        assert len(broker.events) == 2
        assert sorted(runtime.ack_calls) == [1, 2]
        with pytest.raises(ToolError) as exc:
            provider.invoke("orrery_read_inbox", {"limit": 51})
        assert exc.value.code == "invalid_arguments"
    finally:
        provider.close()
        assert runtime.closed is True


def test_remote_send_always_uses_peer_only_address(tmp_path):
    provider, runtime, _ = _provider(tmp_path, enable_send=True)
    try:
        result = provider.invoke("orrery_send_message", {
            "recipient_ref": {"machine": "peer-a", "name": "AmberLake",
                              "expected_agent_id": 9, "synced_at": 456},
            "subject": "task", "body": "body", "idempotency_key": "peer-key"})
        assert result["status"] == "accepted"
        assert result["identity_guarantee"] == "precheck_only"
        assert runtime.sent[-1]["to"] == ["@AmberLake@peer-a"]
        assert runtime.sent[-1]["to"][0].count("@") == 2
    finally:
        provider.close()


def test_unconfigured_legacy_binding_falls_back_or_fails_closed_for_send(tmp_path):
    state = private_dir(tmp_path / "state")
    legacy = Config("legacy", "http://127.0.0.1:1", 8792, state)
    dashboard = FakeDashboard()
    provider = create_provider(legacy, dashboard)
    assert provider.read_only is True
    assert [tool["name"] for tool in provider.definitions()] == [
        "orrery_status", "orrery_list_agents", "orrery_get_agent"]
    provider.close()
    with pytest.raises(ToolError) as exc:
        create_provider(legacy, dashboard, enable_send=True)
    assert exc.value.code == "dot_configuration_invalid"
    fresh = Config("fresh", "http://127.0.0.1:1", 8792, state)
    fresh_provider = create_provider(fresh, dashboard)
    assert fresh_provider.read_only is True
    fresh_provider.close()


def test_list_agents_excludes_retired_and_orders_running_then_last_active(tmp_path):
    provider, runtime, dashboard = _provider(tmp_path)
    try:
        dashboard.roster = {
            "history_days": 30,
            "scope_mode": "project",
            "project_key": PROJECT,
            "agents": [
                {"name": "OldRetired", "category": "retired", "project_key": PROJECT,
                 "running": False, "last_active": 999},
                {"name": "FlagRetired", "category": "agent", "retired": True,
                 "project_key": PROJECT, "running": True, "last_active": 998},
                {"name": "AtRetired", "category": "agent", "retired_at": "2026-01-01",
                 "project_key": PROJECT, "running": True, "last_active": 997},
                {"name": "IdleOld", "category": "agent", "project_key": PROJECT,
                 "running": False, "last_active": 900},
                {"name": "RunNew", "category": "agent", "project_key": PROJECT,
                 "running": True, "last_active": 100},
                {"name": "RunOld", "category": "agent", "project_key": PROJECT,
                 "running": True, "last_active": 500},
            ],
        }
        dashboard.peer_snapshot = {
            "configured": True,
            "machines": [
                {"peer_id": "peer-a", "name": "peer-a", "isLocal": False,
                 "connection": {"state": "connected", "auth_state": "verified",
                                "directory_stale": False, "directory_synced_at": 456}},
            ],
            "agents": [
                {"peer_id": "peer-a", "name": "RemoteActive", "agent_id": 9, "isLocal": False,
                 "running": True, "act_state": "wait", "last_active": 50},
                {"peer_id": "peer-a", "name": "RemoteRetired", "agent_id": 10, "isLocal": False,
                 "running": True, "category": "retired", "last_active": 999},
                {"peer_id": "peer-a", "name": "RemoteRetiredFlag", "agent_id": 11, "isLocal": False,
                 "running": True, "retired": True, "last_active": 998},
            ],
        }
        result = provider.invoke("orrery_list_agents", {})
        assert result["count"] == result["total"] == 3
        result = provider.invoke("orrery_list_agents", {"running_only": False})
        assert [row["name"] for row in result["agents"]] == [
            "RunOld", "RunNew", "RemoteActive", "IdleOld"]
        by_name = {row["name"]: row for row in result["agents"]}
        assert by_name["RunOld"]["category"] == "agent"
        assert by_name["RemoteActive"]["category"] is None
    finally:
        provider.close()


@pytest.mark.parametrize("source", ["connection", "machine", "row"])
def test_stale_peer_rows_only_in_history(tmp_path, source):
    provider, _, dashboard = _provider(tmp_path)
    try:
        snapshot = dashboard.peer_snapshot
        machine = snapshot["machines"][1]
        peer = snapshot["agents"][1]
        target = {"connection": machine["connection"], "machine": machine, "row": peer}[source]
        target["directory_stale"] = True
        snapshot["agents"].append(dict(peer, name="DotCommander", agent_id=None,
                                       harness_kind="", program="orrery-dot"))
        current = provider.invoke("orrery_list_agents", {})
        assert current["total"] == current["summary"]["agents"]["running"] == 1
        assert current["summary"]["bridges"]["total"] == 0
        history = provider.invoke("orrery_list_agents", {"running_only": False, "query": "peer-a"})
        assert history["total"] == 2
        assert {a["entity_kind"] for a in history["agents"]} == {"agent", "bridge"}
        assert all(a["running"] is None and not a["is_self"] for a in history["agents"])
        assert history["summary"]["agents"]["running"] == history["summary"]["bridges"]["running"] == 0
        assert peer["running"] is True
    finally:
        provider.close()


@pytest.mark.parametrize("agent_id", [7, None])
def test_ambiguous_project_identity_and_unknown_states(tmp_path, agent_id):
    provider, _, dashboard = _provider(tmp_path)
    try:
        template = dashboard.roster["agents"][0]
        dashboard.roster["agents"] = [
            dict(template, name="DotCommander", mail_agent_id=agent_id, act_state=state)
            for state in ("ask", "stalled")]
        result = provider.invoke("orrery_list_agents", {"machine": "local"})
        assert not any(a["is_self"] for a in result["agents"])
        assert result["summary"]["agents"] == dict(total=2, running=2, working=0, waiting=0, unknown=2)
    finally:
        provider.close()


def test_list_history_search_and_counts(tmp_path):
    provider, _, dashboard = _provider(tmp_path)
    try:
        for category in ("idle", "gone"):
            dashboard.roster["agents"].append(dict(
                name="Past" + category, category=category, project_key=PROJECT,
                running=False, role="Reviewer", act_state="wait"))
        invoke = provider.invoke
        assert invoke("orrery_list_agents", {"query": "past"})["total"] == 0
        result = invoke("orrery_list_agents", {"running_only": False, "query": " ReViE ", "limit": 1})
        assert result["total"] == 2 and result["count"] == 1
        assert result["summary"]["agents"] == dict(total=2, running=0, working=0, waiting=0, unknown=0)
        assert invoke("orrery_list_agents", {"query": "PEER-A"})["count"] == 1
        assert invoke("orrery_list_agents", {"query": "BOHR"})["count"] == 1
    finally:
        provider.close()


def test_list_bridge_identity_before_limit(tmp_path):
    provider, _, dashboard = _provider(tmp_path)
    try:
        rows = dashboard.roster["agents"]
        rows.extend([
            dict(rows[0], name="Renamed", mail_agent_id=7, provider="dot", act_state=None),
            dict(rows[0], name="DotCommander", mail_agent_id=None, act_state="work"),
            dict(rows[0], name="Other", mail_agent_id=8, act_state=None),
        ])
        dashboard.peer_snapshot["agents"][1].update(
            name="DotCommander", agent_id=7, program="orrery-dot")
        result = provider.invoke("orrery_list_agents", {})
        assert result["self_identity"] == dict(machine="local", name="DotCommander",
                                               agent_id=7, mail_instance_id=INSTANCE)
        assert [a["name"] for a in result["agents"] if a["is_self"]] == ["Renamed"]
        assert result["summary"]["agents"] == dict(total=3, running=3, working=1, waiting=1, unknown=1)
        assert result["summary"]["bridges"] == dict(total=2, running=2, self_present=True)
        limited = provider.invoke("orrery_list_agents", {"limit": 1})
        assert limited["summary"] == result["summary"]
        assert limited["agents"][0]["entity_kind"] == "bridge"
        assert not limited["agents"][0]["is_self"]
    finally:
        provider.close()


@pytest.mark.parametrize("scope, agent_id, expected", [
    ("project", None, True), ("project", 8, False), ("project", 0, False),
    ("instance", None, False), ("instance", 7, True),
])
def test_list_local_identity(tmp_path, scope, agent_id, expected):
    provider, runtime, dashboard = _provider(tmp_path)
    try:
        if scope == "instance":
            runtime.connection["scope_mode"] = scope
            runtime.version = {"mail_instance_id": INSTANCE}
            dashboard.roster.update(scope_mode=scope, mail_instance_id=INSTANCE)
        row = dashboard.roster["agents"][0]
        row.update(name="DotCommander", mail_agent_id=agent_id, provider="dot")
        result = provider.invoke("orrery_list_agents", {"machine": "local"})
        assert result["agents"][0]["is_self"] is expected
        if scope == "instance":
            row["mail_instance_id"] = "different"
            assert not provider.invoke("orrery_list_agents", {"machine": "local"})["agents"][0]["is_self"]
    finally:
        provider.close()


@pytest.mark.parametrize("args", [
    {"limit": x} for x in (0, 101, True, None, 1.5)
] + [{"query": x} for x in (None, 1, "a" * 129, "\n", "a\x7f", "\x85")])
def test_list_invalid_filters(tmp_path, args):
    provider, _, dashboard = _provider(tmp_path)
    try:
        with pytest.raises(ToolError) as error:
            provider.invoke("orrery_list_agents", args)
        assert error.value.code == "invalid_arguments"
        assert "/api/agents?days=30" not in dashboard.calls
    finally:
        provider.close()


def test_fresh_or_global_config_with_binding_or_send_rejected_before_backend(tmp_path):
    state = private_dir(tmp_path / "state")
    dashboard = FakeDashboard()
    fresh = Config("fresh", "http://127.0.0.1:1", 8792, state)
    with mock.patch.object(dot_tools.DotRuntime, "open",
                           side_effect=AssertionError("backend should not be reached")):
        with pytest.raises(ToolError) as exc:
            create_provider(fresh, dashboard, enable_send=True)
        assert exc.value.code == "unsupported_scope_mode"
        explicit = {"mode": "fresh", "binding_path": str(tmp_path / "binding.json"),
                    "state_dir": str(state)}
        with pytest.raises(ToolError) as exc:
            create_provider(explicit, dashboard)
        assert exc.value.code == "unsupported_scope_mode"
        with pytest.raises(ToolError) as exc:
            dot_tools.DotToolProvider(explicit, dashboard)
        assert exc.value.code == "unsupported_scope_mode"


def test_delivery_guard_revalidates_policy_and_stops_after_close(tmp_path):
    broker = RecordingBroker()
    provider, runtime, _ = _provider(tmp_path, enable_send=False, broker=broker)
    guard = broker.delivery_guard
    assert callable(guard)
    try:
        allowed_sub = {"event_data": {"machine": "local", "from": "AmberLake"}}
        assert guard(allowed_sub) is True
        from orrery_chatgpt_mcp.dot_binding import DotBindingError
        runtime.verify_error = DotBindingError(
            "credential_generation_changed", "credential generation changed")
        assert guard(allowed_sub) is False
        runtime.verify_error = None
        provider.runtime.profile["scope_policy"] = {
            "allowed_recipients": ["QuietBohr"], "allowed_machines": None}
        assert guard(allowed_sub) is False
        assert guard({"event_data": {"machine": "local", "from": "QuietBohr"}}) is True
    finally:
        provider.close()
    assert broker.delivery_guard({"event_data": {"machine": "local", "from": "QuietBohr"}}) is False
    assert broker.wake_calls >= 1


def test_verify_avoids_dashboard_and_health_round_trips_where_not_needed(tmp_path):
    provider, runtime, dashboard = _provider(tmp_path, enable_send=True)
    try:
        runtime.whois_rows["AmberLake"] = {
            "id": 7, "name": "AmberLake", "project_id": 1, "program": "fixture", "retired_at": None}
        runtime.inbox = [make_message(1, "AmberLake")]
        runtime.verify_calls.clear()
        runtime.verify_health_flags.clear()
        provider.invoke("orrery_read_inbox", {})
        assert runtime.verify_calls == [None]
        assert runtime.verify_health_flags == [True]
        provider.invoke("orrery_list_agents", {})
        assert runtime.verify_calls[-1] is dashboard
        assert runtime.verify_health_flags[-1] is False
        provider.invoke("orrery_status", {})
        assert runtime.verify_calls[-1] is dashboard
        assert runtime.verify_health_flags[-1] is True
        provider.invoke("orrery_send_message", {
            "recipient_ref": {"machine": "local", "name": "AmberLake",
                              "expected_agent_id": 7, "synced_at": 1},
            "subject": "task", "body": "body", "idempotency_key": "read-path-key"})
        assert runtime.verify_calls[-1] is dashboard
        assert runtime.verify_health_flags[-1] is True
        runtime.verify_calls.clear()
        runtime.verify_health_flags.clear()
        assert provider.store.event_broker is None
    finally:
        provider.close()


def test_delivery_guard_omits_dashboard_and_health_round_trips(tmp_path):
    broker = RecordingBroker()
    provider, runtime, _ = _provider(tmp_path, enable_send=False, broker=broker)
    try:
        runtime.verify_calls.clear()
        runtime.verify_health_flags.clear()
        guard = broker.delivery_guard
        assert guard({"event_data": {"machine": "local", "from": "AmberLake"}}) is True
        assert runtime.verify_calls == [None]
        assert runtime.verify_health_flags == [False]
    finally:
        provider.close()


def test_list_muse_bridge_identity_running_only_and_history_search(tmp_path):
    provider, runtime, dashboard = _provider(tmp_path)
    try:
        runtime.profile["program"] = "orrery-muse"
        rows = dashboard.roster["agents"]
        rows.extend([
            dict(
                rows[0],
                name="MuseBridge",
                mail_agent_id=7,
                provider="muse",
                harness_kind="orrery-muse",
                program="orrery-muse",
                act_state=None,
            ),
            dict(
                rows[0],
                name="MusePast",
                category="gone",
                mail_agent_id=None,
                provider="",
                harness_kind="",
                program="orrery-muse",
                running=False,
                role="Muse Liaison",
                act_state=None,
            ),
        ])
        dashboard.peer_snapshot["agents"][1].update(
            name="MusePeer", agent_id=12, provider="muse", program="orrery-muse"
        )

        current = provider.invoke("orrery_list_agents", {})
        assert current["summary"]["bridges"] == dict(total=2, running=2, self_present=True)
        assert current["summary"]["agents"] == dict(total=1, running=1, working=0, waiting=1, unknown=0)
        by_name = {(row["machine"], row["name"]): row for row in current["agents"]}
        assert ("local", "MusePast") not in by_name
        assert by_name[("local", "MuseBridge")]["entity_kind"] == "bridge"
        assert by_name[("local", "MuseBridge")]["is_self"] is True
        assert by_name[("peer-a", "MusePeer")]["entity_kind"] == "bridge"
        assert by_name[("peer-a", "MusePeer")]["is_self"] is False

        history = provider.invoke(
            "orrery_list_agents", {"running_only": False, "query": "liaison"}
        )
        assert history["total"] == 1
        assert history["agents"][0]["name"] == "MusePast"
        assert history["agents"][0]["entity_kind"] == "bridge"
        assert history["agents"][0]["is_self"] is False
        assert history["summary"]["bridges"] == dict(total=1, running=0, self_present=False)
    finally:
        provider.close()


def test_list_agents_keeps_awake_peer_exposes_stale_metadata_and_blocks_stale_send(tmp_path):
    provider, runtime, dashboard = _provider(tmp_path, enable_send=True)
    try:
        dashboard.peer_snapshot = {
            "configured": True,
            "machines": [
                {"peer_id": "local", "name": "local", "isLocal": True,
                 "connection": {"state": "connected", "auth_state": "verified",
                                "directory_stale": False, "directory_synced_at": 111,
                                "stale": False, "last_seen_ts": 111, "offline_since": None}},
                {"peer_id": "peer-awake", "name": "peer-awake", "isLocal": False,
                 "connection": {"state": "connected", "auth_state": "verified",
                                "directory_stale": False, "directory_synced_at": 500,
                                "stale": False, "last_seen_ts": 500, "offline_since": None}},
                {"peer_id": "peer-sleep", "name": "peer-sleep", "isLocal": False,
                 "connection": {"state": "degraded", "auth_state": "verified",
                                "directory_stale": True, "directory_synced_at": 300,
                                "stale": True, "last_seen_ts": 300, "offline_since": 450,
                                "next_retry_at": 465}},
            ],
            "agents": [
                {"peer_id": "local", "name": "QuietBohr", "isLocal": True, "agent_id": 5},
                {"peer_id": "peer-awake", "name": "AwakeWorker", "agent_id": 9, "isLocal": False,
                 "program": "claude-code", "running": True, "act_state": "work",
                 "directory_stale": False, "stale": False, "last_seen_ts": 500, "offline_since": None},
                {"peer_id": "peer-sleep", "name": "SleepWorker", "agent_id": 11, "isLocal": False,
                 "program": "codex", "running": False, "act_state": "unknown",
                 "directory_stale": True, "stale": True, "last_seen_ts": 300, "offline_since": 450},
            ],
        }

        # running_only=True returns local + awake peer agents, and exposes degraded metadata on machines
        live = provider.invoke("orrery_list_agents", {})
        assert live["peer_error"] is None
        assert live["peer_configured"] is True
        assert {(a["machine"], a["name"]) for a in live["agents"]} == {
            ("local", "QuietBohr"), ("peer-awake", "AwakeWorker"),
        }
        sleep_machine = next(m for m in live["machines"] if m["peer_id"] == "peer-sleep")
        assert sleep_machine["connection"]["state"] == "degraded"
        assert sleep_machine["connection"]["stale"] is True
        assert sleep_machine["connection"]["last_seen_ts"] == 300
        assert sleep_machine["connection"]["offline_since"] == 450

        # running_only=False surfaces the sleeping peer's last-observed agent clearly marked stale
        all_rows = provider.invoke("orrery_list_agents", {"running_only": False})
        sleep_row = next(a for a in all_rows["agents"] if a["name"] == "SleepWorker")
        assert sleep_row["running"] is None
        assert sleep_row["act_state"] == "unknown"
        assert sleep_row["stale"] is True
        assert sleep_row["last_seen_ts"] == 300
        assert sleep_row["offline_since"] == 450

        # Sending to stale sleeping peer fails closed; sending to awake peer succeeds
        with pytest.raises(ToolError) as exc:
            provider.invoke("orrery_send_message", {
                "recipient_ref": sleep_row["recipient_ref"],
                "subject": "hi", "body": "wake up", "idempotency_key": "stale-send-1",
            })
        assert exc.value.code == "peer_unavailable_or_stale"

        awake_row = next(a for a in live["agents"] if a["name"] == "AwakeWorker")
        sent = provider.invoke("orrery_send_message", {
            "recipient_ref": awake_row["recipient_ref"],
            "subject": "hi", "body": "task", "idempotency_key": "awake-send-1",
        })
        assert sent["status"] == "accepted"
        assert runtime.sent[-1]["to"] == ["@AwakeWorker@peer-awake"]
    finally:
        provider.close()


def test_list_agents_bounds_slow_peer_snapshot_below_dashboard_default_timeout(tmp_path, monkeypatch):
    root = private_dir(tmp_path / "root")
    connection_path = root / "connection.json"
    connection_profile(root)
    profile_path = root / "binding.json"
    write_binding_profile(
        profile_path, name="DotCommander", agent_id=7, project_key=PROJECT,
        connection=str(connection_path), lock_path=str(root / "binding.lock"),
    )
    runtime = StubRuntime(load_binding(profile_path), load_connection(connection_path))
    release = threading.Event()

    class SlowSnapshotHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def do_GET(self):
            if self.path == "/api/version":
                body = json.dumps({"name": "orrery-telemetry", "api": 82, "scope_mode": "project"}).encode()
            elif self.path == "/api/agents?days=30":
                body = json.dumps({
                    "history_days": 30, "scope_mode": "project", "project_key": PROJECT,
                    "agents": [{"name": "QuietBohr", "running": True, "category": "agent",
                                "project_key": PROJECT, "mail_agent_id": 5}],
                }).encode()
            elif self.path == "/api/peer-snapshot":
                release.wait(timeout=5.0)
                body = json.dumps({"configured": True, "machines": [], "agents": []}).encode()
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except OSError:
                pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), SlowSnapshotHandler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.setattr(dot_tools, "_PEER_SNAPSHOT_READ_TIMEOUT", 0.3)
    try:
        with mock.patch.object(dot_tools.DotRuntime, "open", classmethod(lambda cls, path, **kw: runtime)):
            provider = create_provider(
                {"binding_path": str(profile_path), "state_dir": str(private_dir(tmp_path / "state"))},
                Dashboard(f"http://127.0.0.1:{httpd.server_port}", timeout=5.0),
            )
            try:
                t0 = time.monotonic()
                res = provider.invoke("orrery_list_agents", {})
                dt = time.monotonic() - t0
                assert dt < 1.5
                assert [a["name"] for a in res["agents"]] == ["QuietBohr"]
                assert res["peer_error"]["code"] == "peer_snapshot_unavailable"
            finally:
                provider.close()
    finally:
        release.set()
        httpd.shutdown()
        httpd.server_close()


@pytest.mark.parametrize("kind", ["split_headers", "trickle_body", "short_eof"])
def test_read_dashboard_and_dot_list_reject_split_delays_and_short_eof(tmp_path, monkeypatch, kind):
    stop = threading.Event()
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(16)
    port = listener.getsockname()[1]
    workers: list[threading.Thread] = []

    def handle_conn(conn: socket.socket) -> None:
        with conn:
            conn.settimeout(1.0)
            req = b""
            with contextlib.suppress(OSError, TimeoutError):
                req = conn.recv(4096)
            if b"GET /api/version " in req:
                body = json.dumps({"name": "orrery-telemetry", "api": 82, "scope_mode": "project"}).encode()
                with contextlib.suppress(OSError):
                    conn.sendall(
                        f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: {len(body)}\r\n\r\n".encode()
                        + body
                    )
                return
            if b"GET /api/agents?days=30 " in req:
                body = json.dumps({
                    "history_days": 30, "scope_mode": "project", "project_key": PROJECT,
                    "agents": [{"name": "QuietBohr", "running": True, "category": "agent",
                                "project_key": PROJECT, "mail_agent_id": 5}],
                }).encode()
                with contextlib.suppress(OSError):
                    conn.sendall(
                        f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: {len(body)}\r\n\r\n".encode()
                        + body
                    )
                return
            if kind == "split_headers":
                try:
                    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n")
                except OSError:
                    return
                if not stop.wait(1.2):
                    with contextlib.suppress(OSError):
                        conn.sendall(b"Connection: close\r\nContent-Length: 2\r\n\r\n{}")
            elif kind == "trickle_body":
                head = b'{"a":'
                parts = (
                    b"1", b",", b'"b"', b":", b"2", b",", b'"c"', b":",
                    b"3", b",", b'"d"', b":", b"4", b",", b'"e"', b":", b"5", b"}",
                )
                total_len = len(head) + sum(len(p) for p in parts)
                try:
                    conn.sendall(
                        f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                        f"Connection: close\r\nContent-Length: {total_len}\r\n\r\n".encode()
                        + head
                    )
                except OSError:
                    return
                for part in parts:
                    if stop.wait(0.08):
                        break
                    try:
                        conn.sendall(part)
                    except OSError:
                        break
            else:
                # Valid JSON prefix shorter than declared Content-Length: 200
                with contextlib.suppress(OSError):
                    conn.sendall(
                        b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                        b"Connection: close\r\nContent-Length: 200\r\n\r\n{\"configured\":true}"
                    )

    def serve():
        listener.settimeout(0.05)
        while not stop.is_set():
            try:
                conn, _ = listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            worker = threading.Thread(target=handle_conn, args=(conn,), daemon=True)
            worker.start()
            workers.append(worker)

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        dash_url = f"http://127.0.0.1:{port}"
        timeout = 0.25 if kind != "short_eof" else 1.0
        t0 = time.monotonic()
        with pytest.raises(DashboardError):
            read_dashboard(dash_url, "/api/peer-snapshot", timeout=timeout)
        if kind != "short_eof":
            assert time.monotonic() - t0 < 1.0

        root = private_dir(tmp_path / "root")
        connection_path = root / "connection.json"
        connection_profile(root)
        profile_path = root / "binding.json"
        write_binding_profile(
            profile_path, name="DotCommander", agent_id=7, project_key=PROJECT,
            connection=str(connection_path), lock_path=str(root / "binding.lock"),
        )
        runtime = StubRuntime(load_binding(profile_path), load_connection(connection_path))
        monkeypatch.setattr(dot_tools, "_PEER_SNAPSHOT_READ_TIMEOUT", 0.25 if kind != "short_eof" else 1.0)
        with mock.patch.object(dot_tools.DotRuntime, "open", classmethod(lambda cls, path, **kw: runtime)):
            provider = create_provider(
                {"binding_path": str(profile_path), "state_dir": str(private_dir(tmp_path / "state"))},
                Dashboard(dash_url, timeout=5.0),
            )
            try:
                t0 = time.monotonic()
                res = provider.invoke("orrery_list_agents", {})
                if kind != "short_eof":
                    assert time.monotonic() - t0 < 1.0
                assert [a["name"] for a in res["agents"]] == ["QuietBohr"]
                assert res["peer_error"]["code"] == "peer_snapshot_unavailable"
            finally:
                provider.close()
    finally:
        stop.set()
        with contextlib.suppress(OSError):
            listener.close()
        thread.join(timeout=2)
        for worker in workers:
            worker.join(timeout=2)
