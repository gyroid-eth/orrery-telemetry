from __future__ import annotations

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import threading
import urllib.request

import pytest

from agentstack_codex_app.agent_mail_client import AgentMailClient, AgentMailError, HttpJsonRpcTransport


class FakeTransport:
    def __init__(self, response):
        self.response = response
        self.payloads = []

    def __call__(self, payload):
        self.payloads.append(payload)
        return self.response


@pytest.mark.parametrize("allow_redirects", [True, False])
def test_http_transport_reaches_local_mail_with_http_proxy(monkeypatch, allow_redirects):
    proxy = "http://127.0.0.1:1"
    monkeypatch.setenv("HTTP_PROXY", proxy)
    monkeypatch.setenv("http_proxy", proxy)
    monkeypatch.setenv("NO_PROXY", "")
    monkeypatch.setenv("no_proxy", "")
    monkeypatch.setattr(urllib.request, "_opener", None)
    received = []

    class MailHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            received.append((self.headers.get("Authorization"), json.loads(body)))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"result":{}}')

        def log_message(self, *_args):
            pass

    with HTTPServer(("127.0.0.1", 0), MailHandler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            transport = HttpJsonRpcTransport(
                f"http://127.0.0.1:{server.server_port}/api/",
                bearer_token="test-token", timeout=2, allow_redirects=allow_redirects,
            )
            payload = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
            assert transport(payload) == {"result": {}}
        finally:
            server.shutdown()
            thread.join(timeout=2)
    assert received == [("Bearer test-token", payload)]


def test_fetch_inbox_accepts_signed_64_bit_maximum_and_rejects_larger_ids():
    transport = FakeTransport({"result": {"structuredContent": {"result": []}}})
    client = AgentMailClient(transport)
    scope = {"project_key": "/workspace/example", "agent_name": "CalmNoether"}
    maximum = 2**63 - 1
    assert client.fetch_inbox(**scope, since_id=maximum) == []
    assert transport.payloads[0]["params"]["arguments"]["since_id"] == maximum
    for since_id in (2**63, 10**30):
        with pytest.raises(AgentMailError, match="since_id must be an integer between"):
            client.fetch_inbox(**scope, since_id=since_id)
    assert len(transport.payloads) == 1


def test_fetch_inbox_rejects_invalid_upper_bounds_before_transport():
    transport = FakeTransport({"result": {"structuredContent": {"result": []}}})
    client = AgentMailClient(transport)
    for invalid in (-1, True, 1.0, "1", 2**63):
        with pytest.raises(AgentMailError, match="before_id"):
            client.fetch_inbox(project_key="/workspace/example", agent_name="CalmNoether", before_id=invalid)
    assert transport.payloads == []


NAME_SCOPED_TOOLS = (
    "fetch_inbox",
    "whois",
    "acknowledge_message",
    "file_reservation_paths",
    "renew_file_reservations",
    "release_file_reservations",
)


class SchemaTransport:
    """Advertise a selected token contract and record the resulting calls."""

    def __init__(self, token_tools=()) -> None:
        self.token_tools = frozenset(token_tools)
        self.payloads = []

    def __call__(self, payload):
        self.payloads.append(payload)
        if payload["method"] == "tools/list":
            return {
                "result": {
                    "tools": [
                        {
                            "name": tool,
                            "inputSchema": {
                                "properties": (
                                    {"registration_token": {}}
                                    if tool in self.token_tools
                                    else {}
                                )
                            },
                        }
                        for tool in NAME_SCOPED_TOOLS
                    ]
                }
            }
        tool = payload["params"]["name"]
        if tool == "fetch_inbox":
            result = {"result": []}
        elif tool == "whois":
            result = {"name": "CalmNoether"}
        else:
            result = {"ok": True}
        return {"result": {"structuredContent": result}}


def _exercise_name_scoped_tools(client, owner_token):
    assert client.fetch_inbox(
        project_key="/workspace/example",
        agent_name="CalmNoether",
        registration_token=owner_token,
    ) == []
    client.whois(
        project_key="/workspace/example",
        agent_name="CalmNoether",
        registration_token=owner_token,
    )
    client.acknowledge_message(
        project_key="/workspace/example",
        agent_name="CalmNoether",
        message_id=7,
        registration_token=owner_token,
    )
    client.reserve_files(
        project_key="/workspace/example",
        agent_name="CalmNoether",
        paths=["src/*.py"],
        registration_token=owner_token,
    )
    client.renew_reservations(
        project_key="/workspace/example",
        agent_name="CalmNoether",
        registration_token=owner_token,
    )
    client.release_reservations(
        project_key="/workspace/example",
        agent_name="CalmNoether",
        registration_token=owner_token,
    )


def test_register_agent_uses_injected_transport_and_caller_owner_token():
    transport = FakeTransport(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "result": {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps({"name": "Calm-Noether"}),
                    }
                ]
            },
        }
    )
    client = AgentMailClient(transport)
    registration = client.register_agent(
        project_key="/workspace/example",
        model="gpt-example",
        registration_token="owner-secret",
    )

    assert registration.agent_name == "Calm-Noether"
    assert registration.registration_token == "owner-secret"
    call = transport.payloads[0]
    assert call["method"] == "tools/call"
    assert call["params"]["name"] == "register_agent"
    assert call["params"]["arguments"]["program"] == "codex-app"
    assert call["params"]["arguments"]["registration_token"] == "owner-secret"
    assert "name" not in call["params"]["arguments"]


def test_register_agent_accepts_structured_content():
    client = AgentMailClient(
        FakeTransport(
            {
                "result": {
                    "structuredContent": {
                        "name": "Quiet-Curie",
                        "registration_token": "owner-secret",
                    }
                }
            }
        )
    )
    result = client.register_agent(
        project_key="/workspace/example",
        model="gpt-example",
        registration_token="owner-secret",
        agent_name="Quiet-Curie",
    )
    assert result.agent_name == "Quiet-Curie"
    assert client.transport.payloads[0]["params"]["arguments"]["name"] == (
        "Quiet-Curie"
    )


def test_register_agent_rejects_conflicting_returned_token():
    client = AgentMailClient(
        FakeTransport(
            {
                "result": {
                    "structuredContent": {
                        "name": "Quiet-Curie",
                        "registration_token": "different-secret",
                    }
                }
            }
        )
    )
    with pytest.raises(AgentMailError, match="conflicting"):
        client.register_agent(
            project_key="/workspace/example",
            model="gpt-example",
            registration_token="owner-secret",
        )


def test_p2_methods_use_only_explicit_agent_mail_tools():
    responses = [
        {"result": {"structuredContent": {"result": [{"id": 7}]}}},
        {"result": {"structuredContent": {"count": 1}}},
        {"result": {"structuredContent": {"message_id": 7}}},
        {"result": {"structuredContent": {"granted": [], "conflicts": []}}},
        {"result": {"structuredContent": {"renewed": 1}}},
        {"result": {"structuredContent": {"released": 1}}},
    ]

    class SequenceTransport:
        def __init__(self):
            self.payloads = []

        def __call__(self, payload):
            self.payloads.append(payload)
            return responses[len(self.payloads) - 1]

    transport = SequenceTransport()
    client = AgentMailClient(transport)
    assert client.fetch_inbox(
        project_key="/workspace/example",
        agent_name="Calm-Noether",
        since_id=0,
    ) == [{"id": 7}]
    assert transport.payloads[0]["params"]["arguments"]["since_id"] == 0
    client.send_message(
        project_key="/workspace/example",
        agent_name="Calm-Noether",
        registration_token="owner-secret",
        to=["Quiet-Curie"],
        subject="Result",
        body_md="Done",
    )
    client.acknowledge_message(
        project_key="/workspace/example",
        agent_name="Calm-Noether",
        message_id=7,
    )
    client.reserve_files(
        project_key="/workspace/example",
        agent_name="Calm-Noether",
        paths=["src/*.py"],
    )
    client.renew_reservations(
        project_key="/workspace/example",
        agent_name="Calm-Noether",
        file_reservation_ids=[11],
    )
    client.release_reservations(
        project_key="/workspace/example",
        agent_name="Calm-Noether",
        file_reservation_ids=[11],
    )

    assert [call["params"]["name"] for call in transport.payloads] == [
        "fetch_inbox",
        "send_message",
        "acknowledge_message",
        "file_reservation_paths",
        "renew_file_reservations",
        "release_file_reservations",
    ]
    send_args = transport.payloads[1]["params"]["arguments"]
    assert send_args["sender_token"] == "owner-secret"


def test_reply_message_forwards_defaults_and_optional_recipients():
    transport = FakeTransport({"result": {"structuredContent": {"id": 9, "reply_to": 7}}})
    client = AgentMailClient(transport)

    assert client.reply_message(
        project_key="/workspace/example",
        agent_name="Calm-Noether",
        message_id=7,
        body_md="Acknowledged",
    ) == {"id": 9, "reply_to": 7}
    assert transport.payloads[0]["params"] == {
        "name": "reply_message",
        "arguments": {
            "project_key": "/workspace/example",
            "sender_name": "Calm-Noether",
            "message_id": 7,
            "body_md": "Acknowledged",
            "subject_prefix": "Re:",
        },
    }

    client.reply_message(
        project_key="/workspace/example",
        agent_name="Calm-Noether",
        message_id=7,
        body_md="Looping peer",
        to=["PeerAgent@peer-host"],
        cc=["Quiet-Curie"],
        bcc=["Silent-Euler"],
        subject_prefix="RE:",
    )
    assert transport.payloads[1]["params"]["arguments"] == {
        "project_key": "/workspace/example",
        "sender_name": "Calm-Noether",
        "message_id": 7,
        "body_md": "Looping peer",
        "subject_prefix": "RE:",
        "to": ["PeerAgent@peer-host"],
        "cc": ["Quiet-Curie"],
        "bcc": ["Silent-Euler"],
    }


def test_retire_agent_uses_bridge_owner_token():
    transport = FakeTransport(
        {
            "result": {
                "structuredContent": {
                    "status": "retired",
                    "agent_name": "CalmNoether",
                    "project_key": "/workspace/example",
                }
            }
        }
    )
    client = AgentMailClient(transport)

    result = client.retire_agent(
        project_key="/workspace/example",
        agent_name="CalmNoether",
        registration_token="owner-secret",
    )

    assert result["status"] == "retired"
    call = transport.payloads[0]
    assert call["params"]["name"] == "retire_agent"
    assert call["params"]["arguments"] == {
        "project_key": "/workspace/example",
        "agent_name": "CalmNoether",
        "registration_token": "owner-secret",
    }


def test_whois_reads_profile_without_commit_history():
    transport = FakeTransport(
        {
            "result": {
                "structuredContent": {
                    "name": "CalmNoether",
                    "program": "codex-app",
                    "retired_at": "2026-07-16T12:00:00Z",
                }
            }
        }
    )
    client = AgentMailClient(transport)

    profile = client.whois(
        project_key="/workspace/example",
        agent_name="CalmNoether",
    )

    assert profile["retired_at"] == "2026-07-16T12:00:00Z"
    call = transport.payloads[0]
    assert call["params"]["name"] == "whois"
    assert call["params"]["arguments"] == {
        "project_key": "/workspace/example",
        "agent_name": "CalmNoether",
        "include_recent_commits": False,
    }


@pytest.mark.parametrize(
    ("advertised_tools", "expects_token"),
    [
        pytest.param(NAME_SCOPED_TOOLS, True, id="pinned-token-schema"),
        pytest.param((), False, id="legacy-tokenless-schema"),
    ],
)
def test_name_scoped_tools_follow_the_advertised_owner_token_schema(
    advertised_tools, expects_token
):
    owner_token = "owner-secret-that-must-not-escape"
    transport = SchemaTransport(advertised_tools)
    _exercise_name_scoped_tools(AgentMailClient(transport), owner_token)

    calls = [
        payload for payload in transport.payloads
        if payload["method"] == "tools/call"
    ]
    assert [payload["params"]["name"] for payload in calls] == list(
        NAME_SCOPED_TOOLS
    )
    assert sum(
        payload["method"] == "tools/list" for payload in transport.payloads
    ) == 1
    for payload in calls:
        arguments = payload["params"]["arguments"]
        if expects_token:
            assert arguments["registration_token"] == owner_token
        else:
            assert "registration_token" not in arguments


def test_each_name_scoped_tool_uses_its_own_advertised_schema():
    owner_token = "owner-secret-that-must-not-escape"
    transport = SchemaTransport({"fetch_inbox"})
    _exercise_name_scoped_tools(AgentMailClient(transport), owner_token)

    calls = {
        payload["params"]["name"]: payload["params"]["arguments"]
        for payload in transport.payloads
        if payload["method"] == "tools/call"
    }
    assert calls["fetch_inbox"]["registration_token"] == owner_token
    for tool in set(NAME_SCOPED_TOOLS) - {"fetch_inbox"}:
        assert "registration_token" not in calls[tool]


def test_agent_mail_tool_errors_never_echo_credential_values():
    owner_token = "owner-secret-that-must-not-escape"
    error_response = {
        "result": {
            "isError": True,
            "content": [
                {
                    "type": "text",
                    "text": f"unrelated failure input_value={owner_token!r}",
                }
            ],
        }
    }

    class ToolErrorTransport(SchemaTransport):
        def __call__(self, payload):
            if payload["method"] == "tools/list":
                return super().__call__(payload)
            self.payloads.append(payload)
            return error_response

    transport = ToolErrorTransport({"fetch_inbox"})
    client = AgentMailClient(transport)

    with pytest.raises(AgentMailError) as failure:
        client.fetch_inbox(
            project_key="/workspace/example",
            agent_name="CalmNoether",
            registration_token=owner_token,
        )

    assert len(transport.payloads) == 2
    assert transport.payloads[0]["method"] == "tools/list"
    assert transport.payloads[1]["method"] == "tools/call"
    assert owner_token not in str(failure.value)


def _health(instance="first", **overrides):
    value = {
        "status": "ok",
        "scope_mode": "instance",
        "server_instance_id": instance,
        "capabilities": {"single_scope_v1": True},
    }
    value.update(overrides)
    return {"result": {"structuredContent": value}}


def test_active_instance_id_is_reused_for_a_bounded_window(monkeypatch):
    import agentstack_codex_app.agent_mail_client as client_module

    clock = [1000.0]
    monkeypatch.setattr(client_module.time, "monotonic", lambda: clock[0])

    class HealthTransport:
        def __init__(self):
            self.payloads = []
            self.value = _health()

        def __call__(self, payload):
            self.payloads.append(payload)
            assert payload["params"]["name"] == "health_check"
            return self.value

    transport = HealthTransport()
    client = AgentMailClient(transport)
    for _ in range(100):
        assert client.active_instance_id() == "first"
    assert len(transport.payloads) == 1

    clock[0] += client_module.INSTANCE_CACHE_SECONDS + 0.01
    transport.value = _health("second")
    assert client.active_instance_id() == "second"
    assert len(transport.payloads) == 2
    assert client.active_instance_id() == "second"
    assert len(transport.payloads) == 2

    client.forget_active_instance()
    assert client.active_instance_id() == "second"
    assert len(transport.payloads) == 3


def test_active_instance_id_caches_only_a_successful_scope_check(monkeypatch):
    import agentstack_codex_app.agent_mail_client as client_module

    clock = [1000.0]
    monkeypatch.setattr(client_module.time, "monotonic", lambda: clock[0])

    class SequenceTransport:
        def __init__(self):
            self.payloads = []
            self.values = [_health(scope_mode="project"), _health()]

        def __call__(self, payload):
            self.payloads.append(payload)
            return self.values.pop(0)

    transport = SequenceTransport()
    client = AgentMailClient(transport)
    with pytest.raises(AgentMailError, match="not in active instance scope"):
        client.active_instance_id()
    assert client.active_instance_id() == "first"
    assert client.active_instance_id() == "first"
    assert len(transport.payloads) == 2


def test_http_transport_retries_connection_refused_until_mail_returns(monkeypatch):
    import http.server
    import socket
    import threading
    import agentstack_codex_app.agent_mail_client as client_module

    sleeps = []
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    server_holder = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            self.rfile.read(length)
            body = json.dumps({"result": {"ok": True}}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    def start_on_second_retry(delay):
        sleeps.append(delay)
        if len(sleeps) == 2:
            srv = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            server_holder.append(srv)

    monkeypatch.setattr(client_module.time, "sleep", start_on_second_retry)
    transport = HttpJsonRpcTransport(
        f"http://127.0.0.1:{port}/mcp", timeout=2.0, retry_connection_refused=True
    )
    try:
        reply = transport({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "send_message"}})
        assert reply == {"result": {"ok": True}}
        assert len(sleeps) == 2
    finally:
        for srv in server_holder:
            srv.shutdown()
            srv.server_close()


def test_http_transport_reports_connection_refused_after_retries(monkeypatch):
    import socket
    import agentstack_codex_app.agent_mail_client as client_module

    sleeps = []
    monkeypatch.setattr(client_module.time, "sleep", lambda s: sleeps.append(s))
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    transport = HttpJsonRpcTransport(
        f"http://127.0.0.1:{port}/mcp", timeout=2.0, retry_connection_refused=True
    )
    with pytest.raises(AgentMailError, match="not sent"):
        transport({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "send_message"}})
    assert len(sleeps) == len(client_module._RETRY_DELAYS)


def test_http_transport_skips_retries_by_default_for_daemon_callers(monkeypatch):
    import socket
    import agentstack_codex_app.agent_mail_client as client_module

    sleeps = []
    monkeypatch.setattr(client_module.time, "sleep", lambda s: sleeps.append(s))
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    transport = HttpJsonRpcTransport(f"http://127.0.0.1:{port}/mcp", timeout=2.0)
    with pytest.raises(AgentMailError, match="not sent"):
        transport({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "send_message"}})
    assert sleeps == []


def _drain_http_request(conn) -> bool:
    """Read a full Content-Length POST request so close() sends FIN, not RST."""
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = conn.recv(65536)
        if not chunk:
            return False
        data += chunk
    head, body = data.split(b"\r\n\r\n", 1)
    length = next(
        int(line.split(b":", 1)[1].strip())
        for line in head.split(b"\r\n")
        if line.lower().startswith(b"content-length:")
    )
    while len(body) < length:
        chunk = conn.recv(65536)
        if not chunk:
            break
        body += chunk
    return len(body) == length


def test_http_transport_treats_incomplete_read_as_may_have_been_delivered(monkeypatch):
    import socket
    import threading
    import agentstack_codex_app.agent_mail_client as client_module

    sleeps = []
    monkeypatch.setattr(client_module.time, "sleep", lambda s: sleeps.append(s))
    seen = []
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    port = srv.getsockname()[1]

    def send_truncated():
        conn, _ = srv.accept()
        seen.append(_drain_http_request(conn))
        conn.sendall(
            b"HTTP/1.1 200 OK\r\n"
            b"Content-Type: application/json\r\n"
            b"Content-Length: 100\r\n"
            b"Connection: close\r\n\r\n"
            b'{"result":'
        )
        conn.shutdown(socket.SHUT_WR)
        conn.close()

    worker = threading.Thread(target=send_truncated, daemon=True)
    worker.start()
    try:
        transport = HttpJsonRpcTransport(
            f"http://127.0.0.1:{port}/mcp", timeout=2.0, retry_connection_refused=True
        )
        with pytest.raises(AgentMailError, match="may have been delivered"):
            transport({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "send_message"}})
        assert seen == [True]
        assert sleeps == []
    finally:
        srv.close()
        worker.join(timeout=2.0)


def test_mcp_server_enables_connection_refused_retries(monkeypatch, tmp_path):
    from types import SimpleNamespace
    import agentstack_codex_app.mcp_server as mcp_server

    seen = []
    cfg = SimpleNamespace(
        runtime_dir=tmp_path,
        endpoint="http://127.0.0.1:1/mcp",
        bearer_token=None,
        bootstrap_wait_seconds=0,
        is_direct=False,
    )
    monkeypatch.setattr(mcp_server.ProxyConfig, "from_env", staticmethod(lambda: cfg))
    monkeypatch.setattr(mcp_server, "IdentityStore", lambda path: object())
    monkeypatch.setattr(mcp_server, "SnapshotStore", lambda path: object())

    def spy_transport(*args, **kwargs):
        seen.append((args, kwargs))
        return object()

    monkeypatch.setattr(mcp_server, "HttpJsonRpcTransport", spy_transport)
    monkeypatch.setattr(mcp_server, "AgentMailClient", lambda transport: object())
    monkeypatch.setattr(mcp_server, "AgentStackProxy", lambda *a, **kw: object())
    monkeypatch.setattr(mcp_server, "StdioMcpServer", lambda proxy: SimpleNamespace(serve_forever=lambda: None))
    mcp_server.serve()
    assert len(seen) == 1
    assert seen[0][1].get("retry_connection_refused") is True


def test_http_transport_does_not_retry_when_reply_is_cut_after_send(monkeypatch):
    import socket
    import threading
    import agentstack_codex_app.agent_mail_client as client_module

    sleeps = []
    monkeypatch.setattr(client_module.time, "sleep", lambda s: sleeps.append(s))
    seen = []
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    port = srv.getsockname()[1]

    def accept_and_drop():
        conn, _ = srv.accept()
        seen.append(_drain_http_request(conn))
        conn.shutdown(socket.SHUT_WR)
        conn.close()

    worker = threading.Thread(target=accept_and_drop, daemon=True)
    worker.start()
    try:
        transport = HttpJsonRpcTransport(f"http://127.0.0.1:{port}/mcp", timeout=2.0)
        with pytest.raises(AgentMailError, match="may have been delivered"):
            transport({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "send_message"}})
        assert seen == [True]
        assert sleeps == []
    finally:
        srv.close()
        worker.join(timeout=2.0)
