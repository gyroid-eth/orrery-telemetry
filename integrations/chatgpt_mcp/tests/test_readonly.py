"""Isolated tests: no production Dashboard, Mail, tunnel or agents are touched."""
from __future__ import annotations

import contextlib
from copy import deepcopy
from dataclasses import replace
import http.client
import json
import os
import socket
import stat
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from orrery_chatgpt_mcp.model import Dashboard, DashboardError, SUPPORTED_APIS, ToolError, invoke, snapshot
from orrery_chatgpt_mcp import server
from orrery_chatgpt_mcp.server import Config, ConfigurationError, Gateway, Server, handler, pair, read_secret


INSTANCE = "0123456789abcdef0123456789abcdef"
PROJECT = "/fixture/selected"
LEGACY = {"name": "orrery-telemetry", "version": "test", "api": 39}
LEGACY_INSTANCE = {
    "name": "orrery-telemetry", "version": "test", "api": 39,
    "scope_mode": "instance", "mail_instance_id": INSTANCE,
}
FRESH = {
    "name": "orrery-telemetry", "version": "test", "api": 39, "runtime_mode": "fresh",
    "mail_instance_id": INSTANCE, "capabilities": {
        "roster": True, "mail": True, "spawn": True, "terminal": True
    },
}
AGENTS_INSTANCE = {
    "scope_mode": "instance", "history_days": 30.0,
    "mail_instance_id": INSTANCE, "agents": [
        {"mail_instance_id": INSTANCE, "mail_agent_id": 7, "name": "QuietBohr",
         "category": "agent", "program": "claude-code", "provider": "claude", "model": "opus",
         "running": True, "state": "active",
         "observation": {"state": "observed", "age_ms": 125, "reason": None},
         "cmd": "do not expose", "token": "do not expose", "transcript_path": "/private"},
        {"mail_instance_id": INSTANCE, "mail_agent_id": 8, "name": "LivelyCurie",
         "category": "agent", "program": "codex", "running": False, "state": "unknown",
         "observation": {"state": "unknown", "age_ms": None, "reason": "unobserved"}},
        {"mail_instance_id": INSTANCE, "mail_agent_id": 9, "name": "BrightTesla",
         "category": "agent", "program": "claude-code", "running": False, "state": "finished",
         "observation": {"state": "observed", "age_ms": 43, "reason": None}},
    ],
}
AGENTS_LEGACY = {"history_days": 30.0, "project_key": PROJECT, "agents": [
    {"name": "QuietBohr", "running": True, "category": "agent",
     "task": "private task", "cmd": "private command", "project_key": PROJECT},
    {"name": "OtherUI", "running": False, "category": "not_agent", "project_key": None},
]}


class FakeDashboard:
    def __init__(self, version=None, agents=None):
        self.version = LEGACY_INSTANCE.copy() if version is None else version
        self.agents = AGENTS_INSTANCE.copy() if agents is None else agents
        self.calls = []

    def read(self, route):
        self.calls.append(route)
        if route == "/api/version":
            return self.version
        if route == "/api/agents?days=30":
            return self.agents
        raise AssertionError("unexpected call " + route)


@pytest.mark.parametrize("api", [39, 55, 56, 57])
def test_instance_identity_and_unknown_agents_survive_projection(api):
    dashboard = FakeDashboard(version={**LEGACY_INSTANCE, "api": api})
    data = snapshot(dashboard, "legacy")
    assert data.api == api
    assert dashboard.calls == ["/api/version", "/api/agents?days=30"]
    assert data.instance == INSTANCE
    assert data.capabilities["roster"] is None
    assert data.capabilities["worktree"] is None
    assert data.agents[0]["mail_agent_id"] == 7
    assert data.agents[1]["running"] is None  # Not observed is not proven stopped.
    assert data.agents[1]["observation"]["reason"] == "unobserved"
    assert "cmd" not in data.agents[0]
    assert "token" not in data.agents[0]
    assert "transcript_path" not in data.agents[0]
    assert "task" not in data.agents[0]


def test_list_defaults_to_all_not_only_running():
    result = invoke("orrery_list_agents", {}, FakeDashboard(), "legacy")
    assert result["total"] == 3
    assert result["count"] == 3
    assert any(a["running"] is None for a in result["agents"])
    running = invoke("orrery_list_agents", {"running_only": True}, FakeDashboard(), "legacy")
    assert [a["name"] for a in running["agents"]] == ["QuietBohr"]
    with pytest.raises(ToolError) as exc:
        invoke("orrery_list_agents", {"running_only": "true"}, FakeDashboard(), "legacy")
    assert exc.value.code == "invalid_arguments"


def test_get_by_exact_mail_identity_and_stale_name_rejected():
    got = invoke("orrery_get_agent", {"mail_instance_id": INSTANCE, "mail_agent_id": 8}, FakeDashboard(), "legacy")
    assert got["agent"]["name"] == "LivelyCurie"
    with pytest.raises(ToolError) as exc:
        invoke("orrery_get_agent",
               {"name": "QuietBohr", "mail_instance_id": INSTANCE, "mail_agent_id": 8},
               FakeDashboard(), "legacy")
    assert exc.value.code == "not_found_or_ambiguous"
    with pytest.raises(ToolError):
        invoke("orrery_get_agent", {"mail_agent_id": 8}, FakeDashboard(), "legacy")


def test_status_reports_mode_and_unknown_coverage():
    status = invoke("orrery_status", {}, FakeDashboard(), "legacy")
    assert status["dashboard"]["runtime_mode"] == "legacy"
    assert status["dashboard"]["mail_instance_id"] == INSTANCE
    assert status["observations"]["unknown_running"] == 1
    assert status["adapter"]["spawn_enabled_on_server"] is False
    assert status["adapter"]["message_enabled_on_server"] is False


@pytest.mark.parametrize("version,mode,roster", [
    (LEGACY, "fresh", AGENTS_INSTANCE),
    (LEGACY_INSTANCE, "fresh", AGENTS_INSTANCE),
    (FRESH, "legacy", AGENTS_INSTANCE),
    (FRESH, "fresh", AGENTS_INSTANCE),
    ({"name": "orrery-telemetry", "api": 34, "runtime_mode": "global"}, "legacy", AGENTS_LEGACY),
    ({"name": "orrery-telemetry", "api": 34, "runtime_mode": "global"}, "fresh", AGENTS_INSTANCE),
    (LEGACY, "legacy", AGENTS_INSTANCE),
])
def test_unrecognized_or_mismatched_mode_fails_closed(version, mode, roster):
    with pytest.raises(DashboardError):
        snapshot(FakeDashboard(version, roster), mode, project_key=PROJECT if mode == "legacy" else None)


@pytest.mark.parametrize("changes", [
    {"mail_agent_id": None},
    {"mail_agent_id": 0},
    {"mail_instance_id": "different"},
    {"observation": None},
    {"observation": {"state": "bad"}},
])
def test_invalid_instance_agent_identity_or_observation_fails_closed(changes):
    rows = [dict(AGENTS_INSTANCE["agents"][0], **changes)]
    with pytest.raises(DashboardError):
        snapshot(FakeDashboard(agents={**AGENTS_INSTANCE, "agents": rows}), "legacy")


@pytest.mark.parametrize("scope_fields", [{}, {"scope_mode": "project"}])
def test_legacy_requires_explicit_project_and_does_not_invent_mail_ids(scope_fields):
    version = {**LEGACY, **scope_fields}
    roster = {**AGENTS_LEGACY, **scope_fields}
    data = snapshot(FakeDashboard(version, roster), "legacy", project_key=PROJECT)
    assert len(data.agents) == 1
    assert data.instance is None
    assert data.agents[0]["mail_agent_id"] is None
    assert data.capabilities["mail"] is None
    assert data.agents[0]["running"] is True
    with pytest.raises(DashboardError):
        snapshot(FakeDashboard(LEGACY, AGENTS_LEGACY), "global")
    backend = FakeDashboard(version, roster)
    with pytest.raises(DashboardError, match="requires one explicit ORRERY_MCP_PROJECT_KEY"):
        snapshot(backend, "legacy")
    assert backend.calls == ["/api/version"]


def test_api_68_legacy_project_tools_exclude_display_only_child_records():
    registered = {"name": "RegisteredChild", "project_key": PROJECT, "category": "gone",
                  "program": "codex-cli", "running": False,
                  "resume_capability": "legacy_state_incomplete"}
    display_only = [dict(registered, name=name, program="", mail_linked=False, display_only=True)
                    for name in ("LocalChildRecord", "1LocalChildRecord")]
    backend = FakeDashboard({**LEGACY, "api": 68, "scope_mode": "project"},
                            {**AGENTS_LEGACY, "scope_mode": "project", "agents": [*display_only, registered]})

    status = invoke("orrery_status", {}, backend, "legacy", project_key=PROJECT)
    assert status["dashboard"]["api"] == 68
    assert status["observations"]["registered"] == 1
    listed = invoke("orrery_list_agents", {}, backend, "legacy", project_key=PROJECT)
    assert listed["total"] == listed["count"] == 1
    assert [agent["name"] for agent in listed["agents"]] == ["RegisteredChild"]
    got = invoke("orrery_get_agent", {"name": "RegisteredChild"}, backend, "legacy", project_key=PROJECT)
    assert got["agent"] == listed["agents"][0]
    with pytest.raises(ToolError) as exc:
        invoke("orrery_get_agent", {"name": "LocalChildRecord"}, backend, "legacy", project_key=PROJECT)
    assert exc.value.code == "not_found_or_ambiguous"


@pytest.mark.parametrize("instance", [INSTANCE, "a0b1c2d3-1234-4567-abcd-123456789abc"])
def test_legacy_instance_checks_scope_id_and_uniqueness(instance):
    version = {**LEGACY, "scope_mode": "instance", "mail_instance_id": instance}
    registered = dict(AGENTS_INSTANCE["agents"][0], mail_instance_id=instance, category="agent")
    roster = {"scope_mode": "instance", "history_days": 30, "mail_instance_id": instance,
              "agents": [registered]}
    assert snapshot(FakeDashboard(version, roster), "legacy").agents[0]["mail_agent_id"] == 7
    for invalid in ({**roster, "mail_instance_id": "wrong"}, {**roster, "scope_mode": "project"},
                    {**roster, "agents": [registered, dict(registered, name="SecondAgent")]},
                    {**roster, "agents": [dict(registered, mail_agent_id=None)]}):
        with pytest.raises(DashboardError):
            snapshot(FakeDashboard(version, invalid), "legacy")
    with pytest.raises(DashboardError, match="unsetting ORRERY_MCP_PROJECT_KEY"):
        snapshot(FakeDashboard(version, roster), "legacy", project_key=PROJECT)
    assert Config.from_env({"ORRERY_MCP_MODE": "legacy"}).project_key is None


def test_unknown_tool_raises_before_any_dashboard_read():
    stub = FakeDashboard()
    with pytest.raises(ToolError) as exc:
        invoke("orrery_message_commit", {}, stub, "legacy")
    assert exc.value.code == "unknown_tool"
    assert stub.calls == []


@pytest.mark.parametrize("values", [
    {},
    {"ORRERY_MCP_MODE": "global"},
    {"ORRERY_MCP_MODE": "fresh"},
    {"ORRERY_MCP_MODE": "legacy", "ORRERY_MCP_ENABLE_MESSAGE": "1"},
    {"ORRERY_MCP_MODE": "legacy", "ORRERY_MCP_ENABLE_SPAWN": "1"},
    {"ORRERY_MCP_MODE": "legacy", "ORRERY_MCP_AUTH": "oauth"},
    {"ORRERY_MCP_MODE": "legacy", "ORRERY_MCP_DASHBOARD_URL": "https://example.com"},
    {"ORRERY_MCP_MODE": "legacy", "ORRERY_MCP_DASHBOARD_URL": "http://localhost:8770"},
    {"ORRERY_MCP_MODE": "legacy", "ORRERY_MCP_PORT": "0"},
])
def test_invalid_configuration_refused(values):
    with pytest.raises(ConfigurationError):
        Config.from_env(values)


def test_default_separate_from_cockpit_and_override_wins():
    assert Config.from_env({"ORRERY_MCP_MODE": "legacy"}).port == 8792
    assert Config.from_env({"ORRERY_MCP_MODE": "legacy", "ORRERY_MCP_PORT": "8791"}).port == 8791


def test_serve_guides_operator_when_port_is_occupied(tmp_path, monkeypatch, capsys):
    config_dir = tmp_path / "state"
    monkeypatch.setenv("ORRERY_MCP_MODE", "legacy")
    monkeypatch.setenv("ORRERY_MCP_STATE_DIR", str(config_dir))
    monkeypatch.setenv("ORRERY_MCP_PROJECT_KEY", PROJECT)
    monkeypatch.setattr(server, "snapshot", lambda *args, **kwargs: None)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        monkeypatch.setenv("ORRERY_MCP_PORT", str(port))
        pair(Config.from_env())
        assert server.main(["serve"]) == 2
    err = capsys.readouterr().err
    assert f"port {port} is already in use" in err
    assert "Set ORRERY_MCP_PORT to a free loopback port" in err


def test_pair_private_file_and_explicit_rotation(tmp_path):
    config = Config("legacy", "http://127.0.0.1:8770", 8791, tmp_path / "state", PROJECT)
    pair(config)
    token = read_secret(config)
    assert len(token) == 43
    assert stat.S_IMODE((config.state_dir / "pairing.json").stat().st_mode) == 0o600
    with pytest.raises(ConfigurationError):
        pair(config)
    pair(config, rotate=True)
    assert read_secret(config) != token
    gateway = Gateway(config, FakeDashboard())
    assert gateway.path_allowed("/mcp/" + read_secret(config))
    assert not gateway.path_allowed("/mcp/" + token)


def test_legacy_pair_without_a_key_requires_instance_before_creating_or_rotating(tmp_path, monkeypatch, capsys):
    state = tmp_path / "state"
    monkeypatch.setenv("ORRERY_MCP_MODE", "legacy")
    monkeypatch.setenv("ORRERY_MCP_STATE_DIR", str(state))
    monkeypatch.delenv("ORRERY_MCP_PROJECT_KEY", raising=False)
    with fake_http_server({"/api/version": {**LEGACY, "scope_mode": "project"}}) as backend:
        monkeypatch.setenv("ORRERY_MCP_DASHBOARD_URL", f"http://127.0.0.1:{backend}")
        assert server.main(["pair"]) == 2
        assert not state.exists()
        monkeypatch.setenv("ORRERY_MCP_PROJECT_KEY", PROJECT)
        assert server.main(["pair"]) == 0
        file = state / "pairing.json"
        original = file.read_bytes()
        monkeypatch.delenv("ORRERY_MCP_PROJECT_KEY")
        assert server.main(["pair", "--rotate"]) == 2
        assert "requires one explicit ORRERY_MCP_PROJECT_KEY" in capsys.readouterr().err
        assert file.read_bytes() == original

    instance = {"scope_mode": "instance", "mail_instance_id": INSTANCE}
    with fake_http_server({"/api/version": {**LEGACY, **instance},
                           "/api/agents?days=30": {**instance, "history_days": 30, "agents": []}}) as backend:
        monkeypatch.setenv("ORRERY_MCP_DASHBOARD_URL", f"http://127.0.0.1:{backend}")
        assert server.main(["pair", "--rotate"]) == 0
        assert file.read_bytes() != original


def test_pair_refuses_insecure_file_permissions(tmp_path):
    config = Config("legacy", "http://127.0.0.1:8770", 8791, tmp_path / "state", PROJECT)
    pair(config)
    file = config.state_dir / "pairing.json"
    file.chmod(0o644)
    with pytest.raises(ConfigurationError):
        read_secret(config)


def test_large_roster_keeps_last_agent():
    rows = [dict(AGENTS_INSTANCE["agents"][0], mail_agent_id=i, task="x" * 1900)
            for i in range(1, 5001)]
    with fake_http_server({"/api/version": LEGACY_INSTANCE,
                           "/api/agents?days=30": dict(AGENTS_INSTANCE, agents=rows)}) as port:
        result = invoke("orrery_get_agent", {"mail_instance_id": INSTANCE, "mail_agent_id": 5000},
                        Dashboard(f"http://127.0.0.1:{port}"), "legacy")
        assert result["agent"]["mail_agent_id"] == 5000


def test_dashboard_client_get_only_and_redirect_rejected():
    with pytest.raises(DashboardError):
        Dashboard("http://localhost:8770")
    d = Dashboard("http://127.0.0.1:8770")
    with pytest.raises(DashboardError):
        d.read("/api/spawn")


@contextlib.contextmanager
def fake_http_server(payloads):
    class Api(BaseHTTPRequestHandler):
        def do_GET(self):
            payload = payloads.get(self.path)
            if payload is None:
                self.send_response(404)
                self.end_headers()
                return
            body = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            raise AssertionError("adapter must never POST to dashboard")

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Api) as service:
        thread = threading.Thread(target=service.serve_forever, daemon=True)
        thread.start()
        try:
            yield service.server_address[1]
        finally:
            service.shutdown()
            thread.join(3)


@contextlib.contextmanager
def mcp_http_server(config):
    gateway = Gateway(config)
    with Server(("127.0.0.1", 0), handler(gateway)) as service:
        # Test config uses a port before startup; make it the server's actual port.
        address = service.server_address[1]
        gateway.config = Config(config.mode, config.dashboard_url, address, config.state_dir, config.project_key)
        gateway.hosts = {f"127.0.0.1:{address}", f"localhost:{address}"}
        thread = threading.Thread(target=service.serve_forever, daemon=True)
        thread.start()
        try:
            yield address, read_secret(config)
        finally:
            service.shutdown()
            thread.join(3)


def request(port, secret, payload, *, path=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        raw = json.dumps(payload).encode()
        base = {"Content-Type": "application/json", "Accept": "application/json"}
        base.update(headers or {})
        conn.request("POST", path or "/mcp/" + secret, body=raw, headers=base)
        res = conn.getresponse()
        body = res.read()
        return res.status, json.loads(body) if body else None
    finally:
        conn.close()


def test_http_protocol_read_only_and_unknown_commit(tmp_path):
    with fake_http_server({"/api/version": LEGACY_INSTANCE, "/api/agents?days=30": AGENTS_INSTANCE}) as backend:
        config = Config("legacy", f"http://127.0.0.1:{backend}", 8791, tmp_path / "state")
        pair(config)
        with mcp_http_server(config) as (port, secret):
            code, answer = request(port, secret, {"jsonrpc": "2.0", "id": 1,
                                                  "method": "initialize",
                                                  "params": {"protocolVersion": "2025-06-18"}})
            assert code == 200
            assert answer["result"]["protocolVersion"] == "2025-06-18"
            code, answer = request(port, secret, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
            assert code == 200
            assert [x["name"] for x in answer["result"]["tools"]] == [
                "orrery_status", "orrery_list_agents", "orrery_get_agent"
            ]
            assert all(x["annotations"]["readOnlyHint"] is True for x in answer["result"]["tools"])
            code, answer = request(port, secret, {"jsonrpc": "2.0", "id": 3,
                "method": "tools/call", "params": {"name": "orrery_status", "arguments": {}}})
            assert code == 200
            assert answer["result"]["structuredContent"]["dashboard"]["mail_instance_id"] == INSTANCE
            assert answer["result"]["structuredContent"]["adapter"]["message_enabled_on_server"] is False
            code, answer = request(port, secret, {"jsonrpc": "2.0", "id": 4,
                "method": "tools/call", "params": {"name": "orrery_message_commit", "arguments": {}}})
            assert code == 200
            assert answer["result"]["isError"] is True
            assert answer["result"]["structuredContent"]["error"]["code"] == "unknown_tool"
            code, answer = request(port, secret, {"jsonrpc": "2.0", "id": 5,
                "method": "tools/call", "params": {"name": "orrery_list_agents", "arguments": {}}})
            assert answer["result"]["structuredContent"]["count"] == 3
            assert code == 200
            code, _ = request(port, secret + "wrong", {"jsonrpc": "2.0", "id": 6,
                                                   "method": "tools/list"})
            assert code == 404
            code, _ = request(port, secret, {"jsonrpc": "2.0", "id": 7,
                                            "method": "tools/list"}, headers={"Origin": "https://evil.test"})
            assert code == 403


def test_http_legacy_mode_and_scope_mismatch(tmp_path):
    with fake_http_server({"/api/version": LEGACY, "/api/agents?days=30": AGENTS_LEGACY}) as backend:
        config = Config("legacy", f"http://127.0.0.1:{backend}", 8791, tmp_path / "state", PROJECT)
        pair(config)
        with mcp_http_server(config) as (port, secret):
            code, value = request(port, secret, {"jsonrpc": "2.0", "id": "status",
                "method": "tools/call", "params": {"name": "orrery_status", "arguments": {}}})
            assert code == 200
            assert value["result"]["structuredContent"]["dashboard"]["runtime_mode"] == "legacy"
            gateway = Gateway(Config("legacy", config.dashboard_url, port, config.state_dir))
            response = gateway.rpc({"jsonrpc": "2.0", "id": 5, "method": "tools/call",
                                    "params": {"name": "orrery_status"}})
            assert response[1]["result"]["structuredContent"]["error"]["code"] == "dashboard_unavailable"


@pytest.mark.parametrize("api", range(67, max(SUPPORTED_APIS["legacy"]) + 1))
def test_legacy_snapshot_accepts_recent_generations(api):
    assert {85, 86} <= SUPPORTED_APIS["legacy"]
    data = snapshot(FakeDashboard({**LEGACY, "api": api}, AGENTS_LEGACY), "legacy", project_key=PROJECT)
    assert data.scope["kind"] == "legacy_project"


@pytest.mark.parametrize("api", [999, max(SUPPORTED_APIS["legacy"]) + 1, 54, 51, 36, 34, 33, True, "39", None])
def test_unknown_legacy_generations_are_rejected_before_roster_read(api):
    backend = FakeDashboard({**LEGACY_INSTANCE, "api": api}, AGENTS_INSTANCE)
    with pytest.raises(DashboardError):
        snapshot(backend, "legacy")
    assert backend.calls == ["/api/version"]


@pytest.mark.parametrize("scope", ["project", "instance"])
@pytest.mark.parametrize("tool", ["orrery_status", "orrery_list_agents", "orrery_get_agent"])
def test_api38_annotations_and_tasks_never_extend_public_projection(scope, tool):
    version, roster = deepcopy((LEGACY, AGENTS_LEGACY) if scope == "project" else (LEGACY_INSTANCE, AGENTS_INSTANCE))
    for row in roster["agents"]:
        row.update(annot={"role": "private-marker-role", "emoji": "private-marker-emoji",
                          "group": "private-marker-group", "task": "private-marker-override"},
                   task="private-marker-registered-task", future_field="private-marker-future")
    backend = FakeDashboard(version, roster)
    args = {"name": "QuietBohr"} if tool == "orrery_get_agent" else {}
    result = invoke(tool, args, backend, "legacy", project_key=PROJECT if scope == "project" else None)
    assert "private-marker" not in json.dumps(result)
    agents = result.get("agents", [result["agent"]] if "agent" in result else [])
    for agent in agents:
        assert set(agent) == {"name", "mail_instance_id", "mail_agent_id", "provider", "program",
                              "model", "category", "running", "state", "retired", "observation", "last_active"}
        assert set(agent["observation"]) == {"state", "age_ms", "reason"}


@pytest.mark.parametrize("scope", ["project", "instance"])
def test_role_and_its_time_are_added_only_when_the_operator_enables_them(scope, tmp_path):
    version, roster = deepcopy((LEGACY, AGENTS_LEGACY) if scope == "project" else (LEGACY_INSTANCE, AGENTS_INSTANCE))
    roster["agents"][0].update(annot={"role": "API docs", "role_updated_at": 1797984000,
                                      "emoji": "private-marker-emoji", "group": "private-marker-group",
                                      "task": "private-marker-override"}, task="private-marker-task")
    config = Config("legacy", "http://127.0.0.1:8770", 8792, tmp_path, PROJECT if scope == "project" else None)

    def agent(config, tool, args):
        _, reply = Gateway(config, FakeDashboard(version, roster)).rpc({
            "jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}})
        assert "private-marker" not in json.dumps(reply)
        body = reply["result"]["structuredContent"]
        return body["agent"] if "agent" in body else body["agents"][0]

    for tool, args in (("orrery_list_agents", {}), ("orrery_get_agent", {"name": "QuietBohr"})):
        plain = agent(config, tool, args)
        assert not {"role", "role_updated_at"} & set(plain)
        assert agent(replace(config, enable_role=True), tool, args) == {
            **plain, "role": "API docs", "role_updated_at": 1797984000}
        with pytest.raises(ToolError, match="unexpected argument"):  # Only the operator can turn it on.
            invoke(tool, {**args, "enable_role": True}, FakeDashboard(version, roster), "legacy", project_key=config.project_key)


def shown(annot):
    row = {**AGENTS_LEGACY["agents"][0], "annot": annot}
    data = snapshot(FakeDashboard(LEGACY, {**AGENTS_LEGACY, "agents": [row]}), "legacy", project_key=PROJECT, enable_role=True)
    return data.agents[0]["role"], data.agents[0]["role_updated_at"]


@pytest.mark.parametrize("annot,expected", [
    ({"role": "API docs", "group": "", "role_updated_at": 0}, ("API docs", 0)),
    ({"role": "API docs", "group": ""}, ("API docs", None)),  # Written before the time was kept.
    ({"role": "API docs", "role_updated_at": "2026-12-25"}, ("API docs", None)),
    ({"role": "", "role_updated_at": 1797984000}, (None, None)),
    ({"task": "only a task"}, (None, None)), ({"role": 1}, (None, None)), (None, (None, None)),
])
def test_an_unknown_role_or_time_is_null(annot, expected):
    assert shown(annot) == expected


@pytest.mark.parametrize("path", [
    "/Users/fixture/secret", "/data/My Folder/secret", "~/secret", "~fixture/secret", "$HOME/secret", "${HOME}/secret",
    "C:\\Users\\secret", "c:/work/secret", "\\\\fixture\\secret", "file:///Users/secret", "../fixture/secret",
])
@pytest.mark.parametrize("before", ["", "Fix ", "場所は", "dir=", "(", "「"])
def test_a_local_path_in_a_role_is_hidden_with_everything_after_it(before, path):
    role, _ = shown({"role": f"{before}{path} b"})
    assert role.startswith(before) and role.endswith("[path]")
    assert "fixture" not in role and "secret" not in role


@pytest.mark.parametrize("home", ["/Users", "/home"])
def test_a_home_folder_is_hidden_even_right_after_a_word(home):
    assert shown({"role": f"see{home}/fixture/secret"})[0] == "see[path]"


def test_a_role_stays_within_40_characters_after_a_path_is_hidden():
    assert shown({"role": "x" * 36 + " /tm"})[0] == "x" * 36 + " [pa"


@pytest.mark.parametrize("role", ["PDF 担当", "UI/設計/監査", "監査/UI", "work / wait の表示", "docs/api.md", "3/5", "約~5分"])
def test_a_role_without_a_local_path_is_returned_as_written(role):
    assert shown({"role": role})[0] == role


@pytest.mark.parametrize("value,enabled", [(None, False), ("0", False), ("false", False), ("1", True), ("true", True)])
def test_the_role_setting_is_off_by_default(value, enabled):
    env = {"ORRERY_MCP_MODE": "legacy", **({} if value is None else {"ORRERY_MCP_ENABLE_ROLE": value})}
    assert Config.from_env(env).enable_role is enabled
    with pytest.raises(ConfigurationError, match="ORRERY_MCP_ENABLE_ROLE"):
        Config.from_env({**env, "ORRERY_MCP_ENABLE_ROLE": "yes"})


@pytest.mark.parametrize("name", ["A" * 65, "A" * 64 + "/escape", "A" * 64 + "\n"])
def test_long_instance_names_are_rejected_not_shortened(name):
    rows = [{**AGENTS_INSTANCE["agents"][0], "name": name}]
    with pytest.raises(DashboardError):
        snapshot(FakeDashboard(agents={**AGENTS_INSTANCE, "agents": rows}), "legacy")


@pytest.mark.parametrize('raw',['gpt-6.1-sol','gpt-7-nova-preview2'])
def test_model_projection_prefers_complete_raw_identifier_to_display(raw):
    roster=deepcopy(AGENTS_LEGACY)
    roster['agents'][0].update(model='GPT-'+raw[4:].title(),model_raw=raw)
    data=snapshot(FakeDashboard(LEGACY,roster),'legacy',project_key=PROJECT)
    assert data.agents[0]['model']==raw


@pytest.mark.parametrize("kind", ["split_headers", "trickle_body", "short_eof"])
def test_dashboard_read_rejects_slow_split_responses_and_short_eof(kind):
    stop = threading.Event()
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(16)
    port = listener.getsockname()[1]
    workers: list[threading.Thread] = []

    def handle_conn(conn: socket.socket) -> None:
        with conn:
            conn.settimeout(1.0)
            with contextlib.suppress(OSError, TimeoutError):
                conn.recv(4096)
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
                        b"Connection: close\r\nContent-Length: 200\r\n\r\n{\"name\":\"orrery\"}"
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
        dash = Dashboard(f"http://127.0.0.1:{port}", timeout=0.25 if kind != "short_eof" else 1.0)
        t0 = time.monotonic()
        with pytest.raises(DashboardError):
            dash.read("/api/version")
        if kind != "short_eof":
            assert time.monotonic() - t0 < 1.0
    finally:
        stop.set()
        with contextlib.suppress(OSError):
            listener.close()
        thread.join(timeout=2)
        for worker in workers:
            worker.join(timeout=2)


def test_dashboard_read_preserves_short_sub_100ms_timeout():
    stop = threading.Event()
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(4)
    port = listener.getsockname()[1]
    accepted = []

    def serve():
        listener.settimeout(0.05)
        while not stop.is_set():
            try:
                conn, _ = listener.accept()
                accepted.append(conn)
            except socket.timeout:
                continue
            except OSError:
                break

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        dash = Dashboard(f"http://127.0.0.1:{port}", timeout=0.03)
        t0 = time.monotonic()
        with pytest.raises(DashboardError):
            dash.read("/api/version")
        assert time.monotonic() - t0 < 0.09
    finally:
        stop.set()
        with contextlib.suppress(OSError):
            listener.close()
        thread.join(timeout=2)
        for conn in accepted:
            with contextlib.suppress(OSError):
                conn.close()
