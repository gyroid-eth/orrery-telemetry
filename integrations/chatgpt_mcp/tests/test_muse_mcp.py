"""Focused tests for opt-in Meta Muse MCP extensions (Bearer, Host, events-off, program)."""
from __future__ import annotations

from contextlib import contextmanager
import http.client
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time

import pytest

from dot_test_support import (
    FakeMailClient,
    INSTANCE,
    PROJECT,
    StubRuntime,
    connection_profile,
    make_message,
    private_dir,
    private_json,
)
from orrery_chatgpt_mcp.dot_binding import (
    DotBindingError,
    binding_program,
    init_dot_identity,
    load_binding,
    write_binding_profile,
)
from orrery_chatgpt_mcp.dot_mail import DotMailStore, EXTERNAL_META
from orrery_chatgpt_mcp import dot_sink
from orrery_chatgpt_mcp.dot_events import set_pause
from orrery_chatgpt_mcp import dot_server
from orrery_chatgpt_mcp.dot_server import DotGateway, _ReadOnlyToolProvider, handler as dot_handler, main as dot_main
from orrery_chatgpt_mcp.dot_tools import _definitions
from orrery_chatgpt_mcp.server import Config, ConfigurationError, Server, pair, read_secret


class _FakeDashboard:
    def read(self, path: str) -> dict:
        if path == "/api/version":
            return {
                "name": "orrery-telemetry",
                "version": "0.1.0",
                "api": 82,
                "scope_mode": "project",
                "project_key": PROJECT,
                "mail_instance_id": INSTANCE,
            }
        if path == "/api/agents?days=30":
            return {
                "agents": [],
                "history_days": 30,
                "scope_mode": "project",
                "project_key": PROJECT,
            }
        raise AssertionError(f"unexpected dashboard path: {path}")


class _StubMuseProvider:
    read_only = True
    program = "orrery-muse"

    def definitions(self) -> list[dict]:
        return _definitions(False)

    def invoke(self, name: str, args: dict) -> dict:
        if name == "orrery_status":
            return {"ok": True, "binding": {"name": "MuseBot", "program": self.program}}
        raise AssertionError(f"unexpected tool call: {name}")

    def status_extra(self) -> dict:
        return {"read_only": True}

    def close(self) -> None:
        return None


@contextmanager
def _running_gateway(
    tmp_path: Path,
    *,
    auth_mode: str = "bearer",
    allowed_hosts: tuple[str, ...] = (),
    events_enabled: bool = False,
    provider=None,
):
    state = tmp_path / "state"
    config = Config(
        "legacy",
        "http://127.0.0.1:8770",
        0,
        state,
        PROJECT,
        auth_mode=auth_mode,
        allowed_hosts=allowed_hosts,
    )
    pair(config)
    gateway = DotGateway(
        config,
        dashboard=_FakeDashboard(),
        tool_provider=provider if provider is not None else _StubMuseProvider(),
        events_enabled=events_enabled,
    )
    service = Server(("127.0.0.1", 0), dot_handler(gateway))
    port = service.server_address[1]
    gateway.config = Config(
        config.mode,
        config.dashboard_url,
        port,
        config.state_dir,
        config.project_key,
        auth_mode=auth_mode,
        allowed_hosts=allowed_hosts,
    )
    gateway.hosts = {f"127.0.0.1:{port}", f"localhost:{port}"} | set(allowed_hosts)
    gateway.start()
    thread = threading.Thread(target=service.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        yield port, state, read_secret(gateway.config)
    finally:
        service.shutdown()
        service.server_close()
        thread.join(timeout=5)
        gateway.close()


def _http_call(port: int, method: str, path: str, *, body: dict | None = None, headers: dict[str, str] | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        req_headers = dict(headers or {})
        raw = b""
        if body is not None:
            raw = json.dumps(body).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json")
            req_headers.setdefault("Accept", "application/json")
        if "Host" in req_headers:
            conn.putrequest(method, path, skip_host=True)
            conn.putheader("Host", req_headers.pop("Host"))
        else:
            conn.putrequest(method, path)
        if body is not None:
            conn.putheader("Content-Length", str(len(raw)))
        for key, value in req_headers.items():
            if isinstance(value, list):
                for item in value:
                    conn.putheader(key, item)
            else:
                conn.putheader(key, value)
        conn.endheaders(raw if body is not None else None)
        resp = conn.getresponse()
        data = resp.read()
        parsed = json.loads(data.decode("utf-8")) if data else None
        return resp.status, dict(resp.getheaders()), parsed
    finally:
        conn.close()


def test_config_from_env_preserves_dot_defaults_and_validates_opt_ins(tmp_path):
    base = {
        "ORRERY_MCP_MODE": "legacy",
        "ORRERY_MCP_PROJECT_KEY": PROJECT,
        "ORRERY_MCP_STATE_DIR": str(tmp_path / "state"),
    }
    default_cfg = Config.from_env(base, allowed_auth=("pairing", "bearer"), allow_extra_hosts=True)
    assert default_cfg.auth_mode == "pairing"
    assert default_cfg.allowed_hosts == ()

    # Read-only server.py default still rejects bearer and extra hosts.
    with pytest.raises(ConfigurationError):
        Config.from_env({**base, "ORRERY_MCP_AUTH": "bearer"})
    with pytest.raises(ConfigurationError):
        Config.from_env({**base, "ORRERY_MCP_ALLOWED_HOSTS": "tunnel.example.com"})

    muse_cfg = Config.from_env(
        {
            **base,
            "ORRERY_MCP_AUTH": "bearer",
            "ORRERY_MCP_ALLOWED_HOSTS": " Tunnel.Example.COM , second.example.com:443 , tunnel.example.com ",
        },
        allowed_auth=("pairing", "bearer"),
        allow_extra_hosts=True,
    )
    assert muse_cfg.auth_mode == "bearer"
    assert muse_cfg.allowed_hosts == ("tunnel.example.com", "second.example.com:443")

    for bad_hosts in ("*.example.com", "a,,b", "bad/path", "host with space", "bad?q=1"):
        with pytest.raises(ConfigurationError):
            Config.from_env(
                {**base, "ORRERY_MCP_ALLOWED_HOSTS": bad_hosts},
                allowed_auth=("pairing", "bearer"),
                allow_extra_hosts=True,
            )


def test_bearer_auth_fixed_mcp_path_and_external_host_allowlist(tmp_path):
    with _running_gateway(
        tmp_path,
        auth_mode="bearer",
        allowed_hosts=("tunnel.example.test",),
        events_enabled=False,
    ) as (port, state, secret):
        init_req = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}}

        # Secret path must not work in bearer mode.
        status, _, _ = _http_call(port, "POST", f"/mcp/{secret}", body=init_req)
        assert status == 404

        # Missing, wrong, wrong-scheme, and duplicate Authorization headers fail closed with 401.
        for bad_headers in (
            {},
            {"Authorization": "Bearer wrong-token"},
            {"Authorization": f"Basic {secret}"},
            {"Authorization": [f"Bearer {secret}", f"Bearer {secret}"]},
        ):
            status, hdrs, body = _http_call(port, "POST", "/mcp", body=init_req, headers=bad_headers)
            assert status == 401
            assert hdrs.get("WWW-Authenticate") == "Bearer"
            assert body == {"error": "unauthorized"}

        # GET /mcp checks bearer before 405.
        assert _http_call(port, "GET", "/mcp")[0] == 401
        status, hdrs, _ = _http_call(port, "GET", "/mcp", headers={"Authorization": f"Bearer {secret}"})
        assert status == 405
        assert hdrs.get("Allow") == "POST"

        # Explicit external Host works on /mcp with valid Bearer; unlisted Host fails 403.
        status, _, body = _http_call(
            port,
            "POST",
            "/mcp",
            body=init_req,
            headers={"Host": "tunnel.example.test", "Authorization": f"Bearer {secret}"},
        )
        assert status == 200
        result = body["result"]
        assert result["capabilities"] == {"tools": {"listChanged": False}}
        assert result["serverInfo"]["name"] == "orrery-muse-mcp"

        assert _http_call(
            port,
            "POST",
            "/mcp",
            body=init_req,
            headers={"Host": "unlisted.example.test", "Authorization": f"Bearer {secret}"},
        )[0] == 403

        # /healthz stays loopback-only even when external hosts are allowed for /mcp.
        assert _http_call(port, "GET", "/healthz")[0] == 200
        assert _http_call(port, "GET", "/healthz", headers={"Host": "tunnel.example.test"})[0] == 404

        # Tools omit noauth securitySchemes in bearer mode.
        status, _, body = _http_call(
            port,
            "POST",
            "/mcp",
            body={"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            headers={"Authorization": f"Bearer {secret}"},
        )
        assert status == 200
        tools = body["result"]["tools"]
        assert tools and all("securitySchemes" not in tool for tool in tools)

        # Events RPC methods are disabled and no events DB/lock files were created.
        for method in ("events/list", "events/subscribe", "events/unsubscribe"):
            status, _, body = _http_call(
                port,
                "POST",
                "/mcp",
                body={"jsonrpc": "2.0", "id": 3, "method": method, "params": {}},
                headers={"Authorization": f"Bearer {secret}"},
            )
            assert status == 200
            assert body["error"]["code"] == -32601
        assert not (state / "dot-events.sqlite3").exists()
        assert not (state / "dot-events.lock").exists()

        # Status reports events disabled, and local pause kill-switch still blocks POST /mcp.
        status, _, body = _http_call(
            port,
            "POST",
            "/mcp",
            body={"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "orrery_status", "arguments": {}}},
            headers={"Authorization": f"Bearer {secret}"},
        )
        assert status == 200
        structured = body["result"]["structuredContent"]
        assert structured["events"] == {"enabled": False}
        assert structured["paused"] is False

        set_pause(state, True)
        assert _http_call(
            port,
            "POST",
            "/mcp",
            body=init_req,
            headers={"Authorization": f"Bearer {secret}"},
        )[0] == 503
        set_pause(state, False)


def test_cli_pair_and_events_disabled_preflight(tmp_path, monkeypatch, capsys):
    state = tmp_path / "state"
    monkeypatch.setenv("ORRERY_MCP_MODE", "legacy")
    monkeypatch.setenv("ORRERY_MCP_PROJECT_KEY", PROJECT)
    monkeypatch.setenv("ORRERY_MCP_STATE_DIR", str(state))
    monkeypatch.setenv("ORRERY_MCP_PORT", "8794")
    monkeypatch.setenv("ORRERY_MCP_AUTH", "bearer")
    monkeypatch.setenv("ORRERY_MCP_DISABLE_EVENTS", "1")

    # --show-token refuses non-interactive stdout without writing pairing.json.
    monkeypatch.setattr(sys.stdout, "isatty", lambda: False)
    assert dot_main(["pair", "--show-token"]) == 2
    captured = capsys.readouterr()
    assert "--show-token requires an interactive terminal" in captured.err
    assert captured.out == ""
    assert not (state / "pairing.json").exists()

    assert dot_main(["pair", "--show-url"]) == 0
    out = capsys.readouterr().out
    secret = read_secret(Config("legacy", "http://127.0.0.1:8770", 8794, state, PROJECT, auth_mode="bearer"))
    assert "http://127.0.0.1:8794/mcp" in out
    assert secret not in out

    # --show-token works only when stdout is an interactive terminal.
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    assert dot_main(["pair", "--rotate", "--show-token"]) == 0
    rotated_secret = read_secret(Config("legacy", "http://127.0.0.1:8770", 8794, state, PROJECT, auth_mode="bearer"))
    assert rotated_secret != secret
    assert rotated_secret in capsys.readouterr().out

    assert dot_main(["emit-test-event"]) == 2
    assert "events are disabled" in capsys.readouterr().err

    monkeypatch.setenv("ORRERY_MCP_AUTH", "pairing")
    assert dot_main(["pair", "--rotate", "--show-token"]) == 2
    assert "--show-token requires ORRERY_MCP_AUTH=bearer" in capsys.readouterr().err


def test_tools_list_strips_noauth_for_fallback_provider_in_bearer_mode_only(tmp_path):
    bearer_state = tmp_path / "bearer-state"
    bearer_cfg = Config("legacy", "http://127.0.0.1:8770", 8794, bearer_state, PROJECT, auth_mode="bearer")
    pair(bearer_cfg)
    bearer_gw = DotGateway(bearer_cfg, dashboard=_FakeDashboard(), events_enabled=False)
    try:
        code, body = bearer_gw.rpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert code == 200
        tools = body["result"]["tools"]
        assert tools and all("securitySchemes" not in tool for tool in tools)
    finally:
        bearer_gw.close()

    pairing_state = tmp_path / "pairing-state"
    pairing_cfg = Config("legacy", "http://127.0.0.1:8770", 8793, pairing_state, PROJECT, auth_mode="pairing")
    pair(pairing_cfg)
    pairing_gw = DotGateway(pairing_cfg, dashboard=_FakeDashboard(), events_enabled=False)
    try:
        code, body = pairing_gw.rpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert code == 200
        tools = body["result"]["tools"]
        assert tools and all(tool.get("securitySchemes") == [{"type": "noauth"}] for tool in tools)
    finally:
        pairing_gw.close()


@pytest.mark.parametrize("kind,label", [("muse", "Meta Muse"), ("chatgpt", "ChatGPT")])
def test_binding_program_and_external_input_label(tmp_path, kind, label):
    program = "orrery-" + kind
    connection = connection_profile(tmp_path)
    connection_path = tmp_path / "connection.json"
    journal_dir = private_dir(tmp_path / "journal")
    client = FakeMailClient()

    receipt = init_dot_identity(
        connection_path,
        project_key=PROJECT,
        name="MuseBot",
        journal_path=journal_dir / "muse.json",
        program=program,
        client=client,
    )
    assert receipt["name"] == "MuseBot"
    assert client.register_calls[0]["program"] == program
    assert label in client.register_calls[0]["task_description"]

    with pytest.raises(DotBindingError) as exc:
        init_dot_identity(
            connection_path,
            project_key=PROJECT,
            name="BadBot",
            journal_path=journal_dir / "bad.json",
            program="orrery-unknown",
            client=client,
        )
    assert exc.value.code == "creation_arguments_invalid"

    profile_dir = private_dir(tmp_path / "profile")
    muse_profile_path = profile_dir / "muse-binding.json"
    muse_profile = write_binding_profile(
        muse_profile_path,
        name="MuseBot",
        agent_id=receipt["agent_id"],
        project_key=PROJECT,
        connection=str(connection_path),
        lock_path=str(profile_dir / "muse.lock"),
        scope_policy={"allowed_machines": ["local"], "allowed_recipients": ["TargetAgent"]},
        program=program,
    )
    loaded = load_binding(muse_profile_path)
    assert binding_program(loaded) == program

    runtime = StubRuntime(muse_profile, connection)
    store = DotMailStore(private_dir(tmp_path / "muse-state"), muse_profile, runtime, connection=connection)
    try:
        result = store.send_message(
            {
                "agent": "TargetAgent",
                "machine": "local",
                "subject": "hello",
                "body": "ping from muse",
                "idempotency_key": "muse-send-1",
            }
        )
        assert result["status"] == "accepted"
        assert runtime.sent[0]["body_md"].startswith(
            f"[via {kind} external input] Verify permissions and side effects before acting.\n"
        )
        runtime.inbox = [make_message(1, sender="TargetAgent")]
        assert store.read_inbox()["messages"][0]["message_id"] == 1
    finally:
        store.close()

    # Default dot profile without explicit program keeps the dot label unchanged.
    dot_profile = private_json(
        profile_dir / "dot-binding.json",
        {
            "kind": "orrery-dot-binding-v1",
            "name": "DotBot",
            "agent_id": 42,
            "project_key": PROJECT,
            "connection": str(connection_path),
            "lock_path": str(profile_dir / "dot.lock"),
            "scope_policy": {"allowed_machines": ["local"], "allowed_recipients": ["TargetAgent"]},
        },
    )
    dot_loaded = load_binding(dot_profile)
    assert binding_program(dot_loaded) == "orrery-dot"
    dot_runtime = StubRuntime(dot_loaded, connection)
    dot_store = DotMailStore(private_dir(tmp_path / "dot-state"), dot_loaded, dot_runtime, connection=connection)
    try:
        dot_store.send_message(
            {
                "agent": "TargetAgent",
                "machine": "local",
                "subject": "hello",
                "body": "ping from dot",
                "idempotency_key": "dot-send-1",
            }
        )
        assert dot_runtime.sent[0]["body_md"].startswith(EXTERNAL_META + "\n")
    finally:
        dot_store.close()


def test_events_disabled_with_dot_runtime_dir_does_not_retry_outbox(monkeypatch):
    monkeypatch.setattr(dot_sink, "RETRIES", (0.01,) * 4)
    with tempfile.TemporaryDirectory(dir=Path("/tmp").resolve()) as directory:
        root = Path(directory)
        monkeypatch.setenv("ORRERY_DOT_RUNTIME_DIR", directory)
        monkeypatch.setenv(dot_sink.MARKER, str(root / "persistent/MuseBot.json"))

        connection = connection_profile(root)
        conn_path = root / "connection.json"
        profile_dir = private_dir(root / "profile")
        profile_path = profile_dir / "dot-binding.json"
        profile = write_binding_profile(
            profile_path,
            name="MuseBot",
            agent_id=7,
            project_key=PROJECT,
            connection=str(conn_path),
            lock_path=str(profile_dir / "muse.lock"),
            scope_policy={"allowed_machines": ["local"], "allowed_recipients": ["AmberLake"]},
            program="orrery-muse",
        )
        runtime = StubRuntime(load_binding(profile_path), connection)
        runtime.profile_path = profile_path
        runtime.inbox = [make_message(1, "AmberLake")]
        store = DotMailStore(
            private_dir(root / "dot-state"),
            profile,
            runtime,
            connection=connection,
            event_broker=None,
        )

        class _StoreMuseProvider(_StubMuseProvider):
            def __init__(self, bound_store):
                self.store = bound_store

            def close(self) -> None:
                self.store.close()

        state = private_dir(root / "mcp-state")
        cfg = Config("legacy", "http://127.0.0.1:8770", 8794, state, PROJECT, auth_mode="bearer")
        pair(cfg)
        gateway = DotGateway(
            cfg,
            dashboard=_FakeDashboard(),
            tool_provider=_StoreMuseProvider(store),
            events_enabled=False,
        )
        try:
            gateway.start()
            assert gateway.sink is not None
            deadline = time.monotonic() + 5
            while not (runtime.ack_calls == [1] and not gateway.sink._pending()):
                assert time.monotonic() < deadline
                time.sleep(0.02)
            time.sleep(0.1)
            assert len(runtime.fetch_calls) == 1
            with sqlite3.connect(store.path) as db:
                assert db.execute("SELECT count(*) FROM outbox_records").fetchone()[0] == 1
                assert store._meta_get(db, "outbox_last_enqueued_message_id", "0") == "0"
            code, body = gateway.rpc(
                {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "orrery_status"}}
            )
            assert code == 200
            status = body["result"]["structuredContent"]
            assert status["events"] == {"enabled": False}
            assert status["event_sink"] == {"enabled": True, "last_sync_error": None}
        finally:
            gateway.close()


def test_default_provider_fails_closed_on_dot_tools_import_error(tmp_path, monkeypatch):
    import builtins

    real_import = builtins.__import__

    def fake_import(name, globals=None, locals=None, fromlist=(), level=0):
        if (name == "dot_tools" and level == 1) or name == "orrery_chatgpt_mcp.dot_tools":
            raise ImportError("simulated dot_tools import failure")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    monkeypatch.delenv("ORRERY_DOT_BINDING_PATH", raising=False)

    state = private_dir(tmp_path / "state")
    cfg = Config("legacy", "http://127.0.0.1:8770", 8794, state, PROJECT, auth_mode="bearer")
    dashboard = _FakeDashboard()

    # Unbound and read-only intentionally falls back to _ReadOnlyToolProvider.
    provider = dot_server._default_provider(cfg, dashboard, None, False)
    assert isinstance(provider, _ReadOnlyToolProvider)

    # Configured send must fail closed.
    with pytest.raises(ConfigurationError, match="dot_tools is required"):
        dot_server._default_provider(cfg, dashboard, None, True)

    # Configured binding env var must fail closed.
    monkeypatch.setenv("ORRERY_DOT_BINDING_PATH", str(tmp_path / "missing-binding.json"))
    with pytest.raises(ConfigurationError, match="dot_tools is required"):
        dot_server._default_provider(cfg, dashboard, None, False)
    monkeypatch.delenv("ORRERY_DOT_BINDING_PATH")

    # Present dot-binding.json in state_dir must fail closed.
    private_json(state / "dot-binding.json", {"kind": "orrery-dot-binding-v1"})
    with pytest.raises(ConfigurationError, match="dot_tools is required"):
        dot_server._default_provider(cfg, dashboard, None, False)
