"""Isolated tests for dot MCP Events, SSRF defence, pause and retries.

No production Dashboard, Mail, tunnel, agent or port is touched.
"""
from __future__ import annotations

import base64
import contextlib
import http.client
import ipaddress
import json
import socket
import sqlite3
import stat
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from orrery_chatgpt_mcp import dot_server
from orrery_chatgpt_mcp import dot_events
from orrery_chatgpt_mcp.dot_events import (
    EVENT_NAME,
    DotEventBroker,
    EventError,
    set_pause,
    subscription_id,
)
from orrery_chatgpt_mcp.dot_server import DotGateway, handler as dot_handler
from orrery_chatgpt_mcp.dot_webhook import (
    WebhookClient,
    WebhookError,
    WebhookPausedError,
    WebhookSecretError,
    decode_secret,
    parse_callback_url,
    verify_signature,
)
from orrery_chatgpt_mcp.model import ToolError
from orrery_chatgpt_mcp.server import Config, Server, pair, read_secret

INSTANCE = "0123456789abcdef0123456789abcdef"
INSTANCE_VERSION = {
    "name": "orrery-telemetry",
    "version": "test",
    "api": 81,
    "scope_mode": "instance",
    "mail_instance_id": INSTANCE,
}
INSTANCE_AGENTS = {
    "scope_mode": "instance",
    "history_days": 30,
    "mail_instance_id": INSTANCE,
    "agents": [],
}
CALLBACK_URL = "https://callback.test/hook"
SECRET_A = "whsec_" + base64.b64encode(bytes(range(24))).decode("ascii")
SECRET_B = "whsec_" + base64.b64encode(bytes(range(100, 124))).decode("ascii")
SECRET_C = "whsec_" + base64.b64encode(bytes(range(160, 184))).decode("ascii")


class FakeDashboard:
    def __init__(self, version=None, agents=None):
        self.version = dict(version or INSTANCE_VERSION)
        self.agents = dict(agents or INSTANCE_AGENTS)
        self.calls = []

    def read(self, route):
        self.calls.append(route)
        if route == "/api/version":
            return self.version
        if route == "/api/agents?days=30":
            return self.agents
        raise AssertionError("unexpected call " + route)


class FakeClock:
    def __init__(self, now=1_700_000_000.0):
        self.now = float(now)

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += float(seconds)


def address_info(ip):
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    return [(family, socket.SOCK_STREAM, 6, "", (ip, 443))]


class PassthroughSSL:
    def __init__(self, seen):
        self.seen = seen

    def wrap_socket(self, sock, server_hostname=None):
        self.seen.append(server_hostname)
        return sock


class StubCallback:
    def __init__(self):
        self.requests = []
        self.lock = threading.Lock()
        self.cond = threading.Condition(self.lock)
        self.responder = self._default_responder
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._make_handler())
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    @staticmethod
    def _default_responder(request):
        try:
            body = json.loads(request["body"].decode("utf-8"))
        except Exception:
            body = {}
        if isinstance(body, dict) and body.get("type") == "verification":
            return 200, json.dumps({"challenge": body.get("challenge", "")}).encode(), {}
        return 200, b'{"ok":true}', {}

    def _make_handler(self):
        stub = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length)
                request = {
                    "method": "POST",
                    "path": self.path,
                    "headers": {key.lower(): value for key, value in self.headers.items()},
                    "body": body,
                }
                with stub.cond:
                    stub.requests.append(request)
                    stub.cond.notify_all()
                responder = stub.responder
                try:
                    status, payload, extra = responder(request)
                except Exception:
                    status, payload, extra = 500, b'{"error":"stub"}', {}
                if isinstance(payload, dict):
                    payload = json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                for name, value in extra.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(payload)

        return Handler

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(3)

    def wait_for(self, predicate, count=1, timeout=5.0):
        deadline = time.monotonic() + timeout
        with self.cond:
            while sum(1 for item in self.requests if predicate(item)) < count:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self.cond.wait(timeout=remaining)
            return True

    def event_requests(self):
        result = []
        for item in self.requests:
            try:
                body = json.loads(item["body"].decode("utf-8"))
            except Exception:
                body = None
            if not (isinstance(body, dict) and body.get("type") == "verification"):
                result.append(item)
        return result

    def verification_requests(self):
        result = []
        for item in self.requests:
            try:
                body = json.loads(item["body"].decode("utf-8"))
            except Exception:
                body = None
            if isinstance(body, dict) and body.get("type") == "verification":
                result.append(item)
        return result

    def wait_for_event_requests(self, count, timeout=5.0):
        deadline = time.monotonic() + timeout
        while len(self.event_requests()) < count:
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.005)
        return True


class StubTransport:
    def __init__(self, stub):
        self.stub = stub
        self.pinned = []
        self.server_names = []
        self.resolve_override = None
        self.client = WebhookClient(
            timeout=2.0,
            resolver=self._resolver,
            ssl_context=PassthroughSSL(self.server_names),
            connect=self._connect,
        )

    def _resolver(self, host, port, **kwargs):
        if self.resolve_override is not None:
            return self.resolve_override(host, port)
        try:
            ipaddress.ip_address(host)
            ip = host
        except ValueError:
            ip = "93.184.216.34"
        return address_info(ip)

    def _connect(self, address, timeout):
        self.pinned.append(address)
        return socket.create_connection(("127.0.0.1", self.stub.port), timeout)


@pytest.fixture
def stub_callback():
    stub = StubCallback()
    try:
        yield stub
    finally:
        stub.close()


def make_config(tmp_path, port=8792):
    return Config("legacy", "http://127.0.0.1:1", port, tmp_path / "state")


def pair_instance(config):
    with fake_dashboard_http() as dashboard_port:
        pair(Config(config.mode, f"http://127.0.0.1:{dashboard_port}", config.port, config.state_dir))


def subscribe_params(url=CALLBACK_URL, secret=SECRET_A, arguments=None, ttl_ms=None):
    params = {
        "name": EVENT_NAME,
        "arguments": arguments or {},
        "delivery": {"mode": "webhook", "url": url, "secret": secret},
    }
    if ttl_ms is not None:
        params["ttlMs"] = ttl_ms
    return params


def event_responder(status, payload=b'{"error":"stub"}', headers=None):
    def responder(request):
        try:
            body = json.loads(request["body"].decode("utf-8"))
        except Exception:
            body = {}
        if isinstance(body, dict) and body.get("type") == "verification":
            return 200, {"challenge": body["challenge"]}, {}
        return status, payload, headers or {}

    return responder


def mail_payload(message_id=1, **overrides):
    payload = {
        "message_id": message_id,
        "from": "sender-a",
        "machine": "machine-a",
        "subject": f"Subject {message_id}",
        "thread_id": None,
        "importance": "normal",
        "preview": f"Preview {message_id}",
        "truncated": False,
        "received_at": "2026-12-15T03:00:00Z",
    }
    payload.update(overrides)
    return payload


def request_http(port, secret, payload, *, path=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        raw = json.dumps(payload).encode("utf-8")
        base = {"Content-Type": "application/json", "Accept": "application/json"}
        base.update(headers or {})
        conn.request("POST", path or "/mcp/" + secret, body=raw, headers=base)
        response = conn.getresponse()
        body = response.read()
        return response.status, json.loads(body) if body else None
    finally:
        conn.close()


@contextlib.contextmanager
def dot_http_server(config, *, dashboard=None, broker=None, tool_provider=None):
    gateway = DotGateway(
        config,
        dashboard=dashboard or FakeDashboard(),
        broker=broker,
        tool_provider=tool_provider,
    )
    service = Server(("127.0.0.1", 0), dot_handler(gateway))
    address = service.server_address[1]
    gateway.config = Config(
        config.mode,
        config.dashboard_url,
        address,
        config.state_dir,
        config.project_key,
    )
    gateway.hosts = {f"127.0.0.1:{address}", f"localhost:{address}"}
    gateway.start()
    thread = threading.Thread(target=service.serve_forever, daemon=True)
    thread.start()
    try:
        yield address, read_secret(config), gateway
    finally:
        service.shutdown()
        thread.join(3)
        gateway.close()


def test_initialize_and_events_list_over_http(tmp_path):
    config = make_config(tmp_path)
    pair_instance(config)
    with dot_http_server(config) as (port, secret, gateway):
        code, answer = request_http(
            port,
            secret,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": "2025-11-25"},
            },
        )
        assert code == 200
        result = answer["result"]
        assert result["protocolVersion"] == "2025-11-25"
        assert result["capabilities"] == {
            "tools": {"listChanged": False},
            "events": {},
        }
        code, answer = request_http(
            port, secret, {"jsonrpc": "2.0", "id": 2, "method": "events/list"}
        )
        assert code == 200
        events = answer["result"]["events"]
        assert [event["name"] for event in events] == [EVENT_NAME]
        event = events[0]
        assert event["delivery"] == ["webhook"]
        assert event["inputSchema"]["additionalProperties"] is False
        assert set(event["inputSchema"]["properties"]) == {
            "machine",
            "sender",
            "min_importance",
        }
        assert event["inputSchema"]["properties"]["min_importance"]["enum"] == [
            "low",
            "normal",
            "high",
            "urgent",
        ]
        payload_props = event["payloadSchema"]["properties"]
        assert set(payload_props) == {
            "message_id",
            "from",
            "machine",
            "subject",
            "thread_id",
            "importance",
            "preview",
            "truncated",
            "received_at",
        }
        assert payload_props["preview"]["maxLength"] == 0
        assert "null" in payload_props["thread_id"]["type"]
        assert event["payloadSchema"]["additionalProperties"] is False
        code, answer = request_http(
            port, secret, {"jsonrpc": "2.0", "id": 3, "method": "tools/list"}
        )
        assert code == 200
        assert [tool["name"] for tool in answer["result"]["tools"]] == [
            "orrery_status",
            "orrery_list_agents",
            "orrery_get_agent",
        ]
        code, answer = request_http(
            port,
            secret,
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "orrery_status", "arguments": {}},
            },
        )
        assert code == 200
        structured = answer["result"]["structuredContent"]
        assert structured["adapter"]["read_only"] is True
        assert structured["events"]["subscription_state"] == "none"
        assert structured["paused"] is False
        code, _ = request_http(
            port, secret, {"jsonrpc": "2.0", "id": 5, "method": "tools/list"}, path="/mcp/wrong"
        )
        assert code == 404
        code, _ = request_http(
            port,
            secret,
            {"jsonrpc": "2.0", "id": 6, "method": "tools/list"},
            headers={"Origin": "https://evil.test"},
        )
        assert code == 403
        code, _ = request_http(
            port,
            secret,
            {"jsonrpc": "2.0", "id": 7, "method": "tools/list"},
            headers={"Host": "evil.test"},
        )
        assert code == 403


def test_subscribe_challenge_identity_errors_and_restart(tmp_path, stub_callback):
    transport = StubTransport(stub_callback)
    broker = DotEventBroker(tmp_path / "state", webhook_client=transport.client)
    first_id = None
    try:
        result = broker.subscribe(subscribe_params())
        first_id = result["id"]
        assert first_id.startswith("sub_")
        assert result["cursor"] is None
        assert result["truncated"] is False
        assert result["refreshBefore"].endswith("Z")
        expected_id = subscription_id(
            "local",
            CALLBACK_URL,
            EVENT_NAME,
            json.dumps({}, sort_keys=True, separators=(",", ":")),
        )
        assert first_id == expected_id
        assert len(stub_callback.verification_requests()) == 1
        challenge_request = stub_callback.verification_requests()[0]
        headers = challenge_request["headers"]
        challenge_body = json.loads(challenge_request["body"].decode("utf-8"))
        assert verify_signature(
            headers["webhook-id"],
            int(headers["webhook-timestamp"]),
            challenge_request["body"],
            SECRET_A,
            headers["webhook-signature"],
        )
        assert headers["x-mcp-subscription-id"] == first_id
        assert challenge_body["type"] == "verification"

        # Same identity is idempotent; the verification challenge is cached.
        again = broker.subscribe(subscribe_params())
        assert again["id"] == first_id
        assert len(stub_callback.verification_requests()) == 1

        # Canonical JSON ordering yields the same subscription identity.
        reordered = broker.subscribe(
            subscribe_params(
                arguments={"min_importance": "low", "sender": "sender-a"}
            )
        )
        reordered_again = broker.subscribe(
            subscribe_params(
                arguments={"sender": "sender-a", "min_importance": "low"}
            )
        )
        assert reordered["id"] == reordered_again["id"]

        # Deterministic IDs differ when arguments differ.
        other = broker.subscribe(
            subscribe_params(arguments={"machine": "machine-b"})
        )
        assert other["id"] != first_id

        # Challenge mismatch is rejected with JSON-RPC -32015 + reason.
        def mismatch(request):
            body = json.loads(request["body"].decode("utf-8"))
            return 200, {"challenge": "wrong-" + body["challenge"]}, {}

        stub_callback.responder = mismatch
        with pytest.raises(EventError) as exc:
            broker.subscribe(subscribe_params(secret=SECRET_B))
        assert exc.value.code == -32015
        assert exc.value.reason == "challenge_mismatch"
        stub_callback.responder = StubCallback._default_responder

        # A second broker instance restores subscriptions from SQLite.
        transport2 = StubTransport(stub_callback)
        broker2 = DotEventBroker(tmp_path / "state", webhook_client=transport2.client)
        try:
            status = broker2.status()
            assert status["subscriptions"]["active"] == 3
            assert status["subscription_state"] == "active"
            broker2.subscribe(subscribe_params())
            broker2.start()
            event_id = "evt_mail_restart_1"
            broker2.enqueue_mail_event(
                mail_payload(101), event_id=event_id
            )
            assert broker2.wait_for_event(event_id, timeout=5.0)
            result = broker2.event_result(event_id)
            assert result["delivered"] is True
            assert result["http_status"] == 200
        finally:
            broker2.close()
    finally:
        broker.close()


def test_challenge_mismatch_through_jsonrpc(tmp_path, stub_callback):
    config = make_config(tmp_path)
    pair_instance(config)
    transport = StubTransport(stub_callback)
    broker = DotEventBroker(config.state_dir, webhook_client=transport.client)
    stub_callback.responder = lambda request: (200, {"challenge": "nope"}, {})
    try:
        gateway = DotGateway(config, dashboard=FakeDashboard(), broker=broker)
        try:
            code, response = gateway.rpc(
                {
                    "jsonrpc": "2.0",
                    "id": 9,
                    "method": "events/subscribe",
                    "params": subscribe_params(),
                }
            )
            assert code == 200
            assert response["error"]["code"] == -32015
            assert response["error"]["data"]["reason"] == "challenge_mismatch"
        finally:
            gateway.close()
    finally:
        broker.close()


def test_ssrf_url_validation_and_resolution(stub_callback):
    transport = StubTransport(stub_callback)
    rejected = [
        "http://callback.test/hook",
        f"https://127.0.0.1/hook",
        "https://10.0.0.1/hook",
        "https://169.254.169.254/hook",
        "https://[::1]/hook",
        "https://224.0.0.1/hook",
        "https://[ff0e::1]/hook",
        "https://[64:ff9b::127.0.0.1]/hook",
        "https://[64:ff9b:1::1]/hook",
        "https://100.64.0.1/hook",
        "https://[::ffff:127.0.0.1]/hook",
        "https://[2002:7f00:1::]/hook",
        "https://[2002:0808:0808::1]/hook",
        "https://[2001:0000:4136:e378:8000:63bf:3fff:fdd2]/hook",
        "https://[2606:4700:4700::1111%1]/hook",
        "https://callback.test:8443/hook",
        "https://user:pass@callback.test/hook",
        "https://callback.test/hook#fragment",
        "https://callback.test/hook\nX: y",
        "https://callback.test/" + "a" * 4100,
    ]
    for url in rejected:
        with pytest.raises(WebhookError):
            transport.client.validate_url(url)
    for ip in (
        "10.0.0.5",
        "224.0.0.1",
        "ff0e::1",
        "64:ff9b::127.0.0.1",
        "fe80::1%lo0",
        "100.64.0.1",
    ):
        transport.resolve_override = lambda host, port, value=ip: address_info(value)
        with pytest.raises(WebhookError) as exc:
            transport.client.validate_url(CALLBACK_URL)
        assert exc.value.reason == "non_public_address"
    transport.resolve_override = lambda host, port: [
        (
            socket.AF_INET6,
            socket.SOCK_STREAM,
            6,
            "",
            ("2606:4700:4700::1111", 443, 0, 1),
        )
    ]
    with pytest.raises(WebhookError) as exc:
        transport.client.validate_url(CALLBACK_URL)
    assert exc.value.reason == "non_public_address"
    transport.resolve_override = lambda host, port: (
        address_info("93.184.216.34") + address_info("192.168.1.5")
    )
    with pytest.raises(WebhookError) as exc:
        transport.client.validate_url(CALLBACK_URL)
    assert exc.value.reason == "non_public_address"
    transport.resolve_override = None
    target = transport.client.validate_url(CALLBACK_URL)
    assert target.addresses == ("93.184.216.34",)
    assert target.host == "callback.test"
    assert target.port == 443


def test_verification_ssrf_and_redirect_rejected(tmp_path, stub_callback):
    transport = StubTransport(stub_callback)
    broker = DotEventBroker(tmp_path / "state", webhook_client=transport.client)
    try:
        # Verification-time SSRF: resolution returns a private address.
        transport.resolve_override = lambda host, port: address_info("10.0.0.9")
        with pytest.raises(EventError) as exc:
            broker.subscribe(subscribe_params())
        assert exc.value.code == -32015
        assert exc.value.reason == "non_public_address"
        assert stub_callback.requests == []
        transport.resolve_override = None

        # Literal private URL is rejected before any network call.
        with pytest.raises(EventError) as exc:
            broker.subscribe(subscribe_params(url="https://127.0.0.1/hook"))
        assert exc.value.code == -32015
        assert stub_callback.requests == []

        # Redirect responses are not followed during verification.
        stub_callback.responder = lambda request: (
            302,
            b"",
            {"Location": "https://elsewhere.test/next"},
        )
        with pytest.raises(EventError) as exc:
            broker.subscribe(subscribe_params())
        assert exc.value.code == -32015
        assert exc.value.reason == "redirect_not_allowed"
        assert len(stub_callback.requests) == 1
        stub_callback.responder = StubCallback._default_responder

        # Successful verification and delivery pin the validated IP and keep
        # the original hostname for TLS verification.
        broker.subscribe(subscribe_params())
        transport.pinned.clear()
        transport.server_names.clear()
        event_id = "evt_mail_pinned"
        broker.enqueue_mail_event(mail_payload(1), event_id=event_id)
        broker.start()
        assert broker.wait_for_event(event_id, timeout=5.0)
        assert broker.event_result(event_id)["delivered"] is True
        assert transport.pinned[-1] == ("93.184.216.34", 443)
        assert transport.server_names[-1] == "callback.test"
    finally:
        broker.close()


def test_delivery_time_ssrf_and_redirect_rejected(tmp_path, stub_callback):
    transport = StubTransport(stub_callback)
    broker = DotEventBroker(tmp_path / "state", webhook_client=transport.client)
    try:
        broker.subscribe(subscribe_params())
        broker.start()
        # DNS rebinding between verification and delivery: all delivery checks
        # re-resolve and reject private answers before any TCP connection.
        transport.resolve_override = lambda host, port: address_info("127.0.0.1")
        event_id = "evt_mail_delivery_ssrf"
        broker.enqueue_mail_event(mail_payload(2), event_id=event_id)
        assert broker.wait_for_event(event_id, timeout=5.0)
        result = broker.event_result(event_id)
        assert result["delivered"] is False
        assert result["deliveries"][0]["attempts"] == 1
        assert result["deliveries"][0]["last_error"] == "non_public_address"
        assert len(stub_callback.event_requests()) == 0
        status = broker.status()
        assert status["last_event_error"] == "non_public_address"
        dumped = json.dumps(status)
        assert CALLBACK_URL not in dumped
        assert SECRET_A not in dumped

        transport.resolve_override = None
        stub_callback.responder = lambda request: (
            302,
            b"",
            {"Location": "https://elsewhere.test/event"},
        )
        event_id2 = "evt_mail_delivery_redirect"
        broker.enqueue_mail_event(mail_payload(3), event_id=event_id2)
        assert broker.wait_for_event(event_id2, timeout=5.0)
        result = broker.event_result(event_id2)
        assert result["delivered"] is False
        assert len(result["deliveries"]) == 1
        assert result["deliveries"][0]["attempts"] == 1
        assert result["deliveries"][0]["last_error"] == "redirect_not_allowed"
        assert len(stub_callback.event_requests()) == 1
    finally:
        broker.close()


def test_standard_webhooks_signature_and_payload_shape(tmp_path, stub_callback):
    transport = StubTransport(stub_callback)
    broker = DotEventBroker(tmp_path / "state", webhook_client=transport.client)
    try:
        sub = broker.subscribe(subscribe_params())
        broker.start()
        long_preview = "SECRET_BODY_DO_NOT_LEAK_12345" + "p" * 1200
        event_id = broker.enqueue_mail_event(
            mail_payload(7, preview=long_preview, truncated=False)
        )["event_id"]
        assert event_id == "evt_mail_7"
        assert broker.wait_for_event(event_id, timeout=5.0)
        assert broker.event_result(event_id)["delivered"] is True
        request_item = stub_callback.event_requests()[0]
        headers = request_item["headers"]
        body = request_item["body"]
        assert headers["content-type"] == "application/json"
        assert headers["x-mcp-subscription-id"] == sub["id"]
        assert headers["webhook-id"] == event_id
        timestamp = int(headers["webhook-timestamp"])
        assert timestamp > 0
        assert verify_signature(
            headers["webhook-id"],
            timestamp,
            body,
            SECRET_A,
            headers["webhook-signature"],
        )
        assert not verify_signature(
            headers["webhook-id"],
            timestamp,
            body,
            SECRET_B,
            headers["webhook-signature"],
        )
        envelope = json.loads(body.decode("utf-8"))
        assert envelope["eventId"] == event_id
        assert envelope["name"] == EVENT_NAME
        assert envelope["cursor"] is None
        assert set(envelope["data"]) == {
            "message_id",
            "from",
            "machine",
            "subject",
            "thread_id",
            "importance",
            "preview",
            "truncated",
            "received_at",
        }
        assert b"SECRET_BODY_DO_NOT_LEAK_12345" not in body
        assert envelope["data"] == mail_payload(7, preview="", truncated=True)
        assert envelope["data"]["truncated"] is True
        assert len(body) <= 64 * 1024
        # Notifications are pure data; no instruction payload is injected.
        assert "instruction" not in json.dumps(envelope["data"]).lower()
        # Duplicate event IDs are ignored idempotently.
        duplicate = broker.enqueue_mail_event(mail_payload(7))
        assert duplicate["queued"] is False
        assert duplicate["duplicate"] is True
    finally:
        broker.close()


def test_key_rotation_dual_signature_for_120_seconds(tmp_path, stub_callback):
    clock = FakeClock()
    transport = StubTransport(stub_callback)
    broker = DotEventBroker(
        tmp_path / "state", clock=clock, webhook_client=transport.client
    )
    try:
        sub = broker.subscribe(subscribe_params(secret=SECRET_A))
        clock.advance(10)
        rotated = broker.subscribe(subscribe_params(secret=SECRET_B))
        assert rotated["id"] == sub["id"]
        broker.start()
        broker.enqueue_mail_event(mail_payload(11))
        assert broker.wait_for_event("evt_mail_11", timeout=5.0)
        first = stub_callback.event_requests()[0]
        headers = first["headers"]
        timestamp = int(headers["webhook-timestamp"])
        signature_header = headers["webhook-signature"]
        assert len(signature_header.split()) == 2
        assert verify_signature(
            headers["webhook-id"], timestamp, first["body"], SECRET_B, signature_header
        )
        assert verify_signature(
            headers["webhook-id"], timestamp, first["body"], SECRET_A, signature_header
        )
        assert not verify_signature(
            headers["webhook-id"], timestamp, first["body"], SECRET_C, signature_header
        )
        # After the 120 second rotation window only the new key is used.
        clock.advance(121)
        broker.enqueue_mail_event(mail_payload(12))
        assert broker.wait_for_event("evt_mail_12", timeout=5.0)
        second = stub_callback.event_requests()[1]
        headers2 = second["headers"]
        assert len(headers2["webhook-signature"].split()) == 1
        assert verify_signature(
            headers2["webhook-id"],
            int(headers2["webhook-timestamp"]),
            second["body"],
            SECRET_B,
            headers2["webhook-signature"],
        )
        assert not verify_signature(
            headers2["webhook-id"],
            int(headers2["webhook-timestamp"]),
            second["body"],
            SECRET_A,
            headers2["webhook-signature"],
        )
    finally:
        broker.close()


def test_retry_five_times_same_event_and_body_fresh_timestamp(tmp_path, stub_callback):
    clock = FakeClock()
    transport = StubTransport(stub_callback)
    broker = DotEventBroker(
        tmp_path / "state",
        clock=clock,
        webhook_client=transport.client,
        retry_delays=(0.01, 0.02, 0.04, 0.08),
        jitter=0.0,
    )
    stub_callback.responder = event_responder(503, b'{"error":"busy"}')
    try:
        broker.subscribe(subscribe_params())
        broker.start()
        event_id = "evt_mail_retry"
        broker.enqueue_mail_event(mail_payload(21), event_id=event_id)
        assert broker.wait_for_event(event_id, timeout=5.0)
        result = broker.event_result(event_id)
        delivery = result["deliveries"][0]
        assert delivery["attempts"] == 5
        assert delivery["status"] == "failed"
        assert delivery["http_status"] == 503
        assert delivery["last_error"] == "http_503"
        requests = stub_callback.event_requests()
        assert len(requests) == 5
        assert {item["body"] for item in requests} == {requests[0]["body"]}
        assert json.loads(requests[0]["body"])["eventId"] == event_id
        for item in requests:
            headers = item["headers"]
            assert headers["webhook-id"] == event_id
            assert verify_signature(
                headers["webhook-id"],
                int(headers["webhook-timestamp"]),
                item["body"],
                SECRET_A,
                headers["webhook-signature"],
            )
        timestamps = [int(item["headers"]["webhook-timestamp"]) for item in requests]
        signatures = [item["headers"]["webhook-signature"] for item in requests]
        assert timestamps == sorted(timestamps)
        assert len(set(timestamps)) == 5
        assert len(set(signatures)) == 5
        assert broker.status()["last_event_error"] == "http_503"
    finally:
        broker.close()


def test_410_deletes_subscription_and_stops_immediately(tmp_path, stub_callback):
    transport = StubTransport(stub_callback)
    broker = DotEventBroker(tmp_path / "state", webhook_client=transport.client)
    stub_callback.responder = event_responder(410, b'{"error":"gone"}')
    try:
        broker.subscribe(subscribe_params())
        broker.start()
        event_id = "evt_mail_410"
        broker.enqueue_mail_event(mail_payload(31), event_id=event_id)
        assert broker.wait_for_event(event_id, timeout=5.0)
        result = broker.event_result(event_id)
        assert result["delivered"] is False
        assert result["deliveries"][0]["attempts"] == 1
        assert result["deliveries"][0]["status"] == "cancelled"
        assert result["deliveries"][0]["last_error"] == "subscription_gone"
        assert len(stub_callback.event_requests()) == 1
        assert broker.status()["subscriptions"]["total"] == 0
        assert broker.status()["subscription_state"] == "none"
    finally:
        broker.close()


def test_413_is_not_retried(tmp_path, stub_callback):
    transport = StubTransport(stub_callback)
    broker = DotEventBroker(
        tmp_path / "state",
        webhook_client=transport.client,
        retry_delays=(0.01, 0.02, 0.04, 0.08),
        jitter=0.0,
    )
    stub_callback.responder = event_responder(413, b'{"error":"too_large"}')
    try:
        broker.subscribe(subscribe_params())
        broker.start()
        event_id = "evt_mail_413"
        broker.enqueue_mail_event(mail_payload(32), event_id=event_id)
        assert broker.wait_for_event(event_id, timeout=5.0)
        result = broker.event_result(event_id)
        assert result["delivered"] is False
        assert result["deliveries"][0]["attempts"] == 1
        assert result["deliveries"][0]["status"] == "failed"
        assert result["deliveries"][0]["http_status"] == 413
        assert len(stub_callback.event_requests()) == 1
        assert broker.status()["subscription_state"] == "active"
        assert broker.status()["subscriptions"]["total"] == 1
    finally:
        broker.close()


def test_unsubscribe_cancels_waiting_retry_but_keeps_tools(tmp_path, stub_callback):
    config = make_config(tmp_path)
    transport = StubTransport(stub_callback)
    broker = DotEventBroker(
        config.state_dir,
        webhook_client=transport.client,
        retry_delays=(5.0, 5.0, 5.0, 5.0),
        jitter=0.0,
    )
    stub_callback.responder = event_responder(500, b'{"error":"boom"}')
    try:
        broker.subscribe(subscribe_params())
        broker.start()
        event_id = "evt_mail_unsubscribe"
        broker.enqueue_mail_event(mail_payload(41), event_id=event_id)
        assert stub_callback.wait_for_event_requests(1, timeout=5.0)
        started = time.monotonic()
        assert broker.unsubscribe(subscribe_params()) == {}
        assert broker.wait_for_event(event_id, timeout=1.0)
        elapsed = time.monotonic() - started
        assert elapsed < 1.0
        result = broker.event_result(event_id)
        assert result["deliveries"][0]["attempts"] == 1
        assert result["deliveries"][0]["status"] == "cancelled"
        assert result["deliveries"][0]["last_error"] == "subscription_removed"
        assert not stub_callback.wait_for_event_requests(2, timeout=0.3)
        assert broker.status()["subscription_state"] == "none"

        gateway = DotGateway(config, dashboard=FakeDashboard(), broker=broker)
        try:
            code, answer = gateway.rpc(
                {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
            )
            assert code == 200
            assert [tool["name"] for tool in answer["result"]["tools"]] == [
                "orrery_status",
                "orrery_list_agents",
                "orrery_get_agent",
            ]
            code, answer = gateway.rpc(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": "orrery_status", "arguments": {}},
                }
            )
            assert code == 200
            assert answer["result"]["isError"] is False
            assert answer["result"]["structuredContent"]["events"][
                "subscription_state"
            ] == "none"
        finally:
            gateway.close()
    finally:
        broker.close()


def test_expiry_cancels_waiting_retry_and_marks_expired(tmp_path, stub_callback):
    transport = StubTransport(stub_callback)
    broker = DotEventBroker(
        tmp_path / "state",
        webhook_client=transport.client,
        retry_delays=(5.0, 5.0, 5.0, 5.0),
        jitter=0.0,
    )
    stub_callback.responder = event_responder(500, b'{"error":"boom"}')
    try:
        broker.subscribe(subscribe_params(ttl_ms=400))
        broker.start()
        started = time.monotonic()
        event_id = "evt_mail_expiry"
        broker.enqueue_mail_event(mail_payload(51), event_id=event_id)
        assert broker.wait_for_event(event_id, timeout=3.0)
        elapsed = time.monotonic() - started
        assert elapsed < 2.0
        result = broker.event_result(event_id)
        assert result["deliveries"][0]["attempts"] == 1
        assert result["deliveries"][0]["status"] == "cancelled"
        assert result["deliveries"][0]["last_error"] == "subscription_expired"
        assert len(stub_callback.event_requests()) == 1
        assert broker.status()["subscription_state"] == "expired"
    finally:
        broker.close()


def test_pause_stops_http_and_outbound_then_resume(tmp_path, stub_callback):
    config = make_config(tmp_path)
    pair_instance(config)
    transport = StubTransport(stub_callback)
    broker = DotEventBroker(
        config.state_dir,
        webhook_client=transport.client,
        retry_delays=(5.0, 5.0, 5.0, 5.0),
        jitter=0.0,
    )
    event_calls = {"count": 0}

    def responder(request):
        try:
            body = json.loads(request["body"].decode("utf-8"))
        except Exception:
            body = {}
        if isinstance(body, dict) and body.get("type") == "verification":
            return 200, {"challenge": body["challenge"]}, {}
        event_calls["count"] += 1
        if event_calls["count"] == 1:
            return 500, {"error": "retry-me"}, {}
        return 200, {"ok": True}, {}

    stub_callback.responder = responder
    try:
        broker.subscribe(subscribe_params())
        broker.start()
        with dot_http_server(config, broker=broker) as (port, secret, gateway):
            event_id = "evt_mail_pause"
            broker.enqueue_mail_event(mail_payload(61), event_id=event_id)
            assert stub_callback.wait_for_event_requests(1, timeout=5.0)
            set_pause(config.state_dir, True)
            assert broker.is_paused() is True
            code, answer = request_http(
                port,
                secret,
                {"jsonrpc": "2.0", "id": 1, "method": "initialize"},
            )
            assert code == 503
            assert answer == {"error": "dot_paused"}
            health = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            try:
                health.request("GET", "/healthz", headers={"Host": f"127.0.0.1:{port}"})
                response = health.getresponse()
                health_body = json.loads(response.read())
                assert response.status == 200
                assert health_body["paused"] is True
            finally:
                health.close()
            # New events are queued while paused, and no outbound request runs.
            event_id2 = "evt_mail_paused_new"
            broker.enqueue_mail_event(mail_payload(62), event_id=event_id2)
            assert not stub_callback.wait_for_event_requests(2, timeout=0.4)
            assert broker.event_result(event_id)["processed"] is False
            assert broker.event_result(event_id2)["processed"] is False
            set_pause(config.state_dir, False)
            assert broker.is_paused() is False
            assert broker.wait_for_event(event_id, timeout=3.0)
            assert broker.wait_for_event(event_id2, timeout=3.0)
            assert broker.event_result(event_id)["delivered"] is True
            assert broker.event_result(event_id2)["delivered"] is True
            assert len(stub_callback.event_requests()) == 3
            code, answer = request_http(
                port,
                secret,
                {"jsonrpc": "2.0", "id": 2, "method": "initialize"},
            )
            assert code == 200
            assert answer["result"]["capabilities"]["events"] == {}
    finally:
        broker.close()


def test_cli_pause_and_resume_files(tmp_path, monkeypatch, capsys):
    config = make_config(tmp_path)
    monkeypatch.setenv("ORRERY_MCP_MODE", "legacy")
    monkeypatch.setenv("ORRERY_MCP_STATE_DIR", str(config.state_dir))
    assert dot_server.main(["pause"]) == 0
    assert json.loads(capsys.readouterr().out.strip()) == {"paused": True}
    pause_file = config.state_dir / "paused.json"
    assert pause_file.exists()
    assert stat.S_IMODE(pause_file.stat().st_mode) == 0o600
    assert dot_events.pause_state(config.state_dir) is True
    assert dot_server.main(["resume"]) == 0
    assert json.loads(capsys.readouterr().out.strip()) == {"paused": False}
    assert not pause_file.exists()
    assert dot_events.pause_state(config.state_dir) is False


def test_total_rate_limit_across_subscriptions(tmp_path, stub_callback):
    clock = FakeClock()
    transport = StubTransport(stub_callback)
    broker = DotEventBroker(
        tmp_path / "state",
        clock=clock,
        webhook_client=transport.client,
    )
    try:
        for minimum in ("low", "normal", "high"):
            broker.subscribe(
                subscribe_params(arguments={"min_importance": minimum})
            )
        assert broker.status()["subscriptions"]["active"] == 3
        broker.start()
        for index in range(1, 11):
            broker.enqueue_mail_event(
                mail_payload(index, importance="urgent"),
                event_id=f"evt_mail_rate_{index}",
            )
        assert broker.wait_for_event("evt_mail_rate_10", timeout=8.0)
        requests = stub_callback.event_requests()
        assert len(requests) == 20
        status = broker.status()
        assert status["last_event_error"] == "rate_limited"
        assert status["delivered_deliveries"] == 20
        assert status["pending_events"] == 0
        # Advance inside the same minute: the rolling window still blocks.
        clock.advance(31)
        event_id = "evt_mail_rate_after"
        broker.enqueue_mail_event(
            mail_payload(99, importance="urgent"), event_id=event_id
        )
        assert broker.wait_for_event(event_id, timeout=5.0)
        assert broker.event_result(event_id)["delivered"] is False
        assert len(stub_callback.event_requests()) == 20
        # After the window elapses a new delivery is allowed again.
        clock.advance(31)
        event_id2 = "evt_mail_rate_resume"
        broker.enqueue_mail_event(
            mail_payload(100, importance="urgent"), event_id=event_id2
        )
        assert broker.wait_for_event(event_id2, timeout=5.0)
        assert broker.event_result(event_id2)["delivered"] is True
        assert len(stub_callback.event_requests()) == 23
    finally:
        broker.close()


def test_filters_apply_before_delivery(tmp_path, stub_callback):
    transport = StubTransport(stub_callback)
    broker = DotEventBroker(tmp_path / "state", webhook_client=transport.client)
    try:
        broker.subscribe(
            subscribe_params(
                arguments={
                    "machine": "machine-a",
                    "sender": "sender-a",
                    "min_importance": "high",
                }
            )
        )
        broker.start()
        low_id = "evt_mail_filter_low"
        broker.enqueue_mail_event(
            mail_payload(71, importance="low"), event_id=low_id
        )
        assert broker.wait_for_event(low_id, timeout=5.0)
        assert len(stub_callback.event_requests()) == 0
        high_id = "evt_mail_filter_high"
        broker.enqueue_mail_event(
            mail_payload(72, importance="high"), event_id=high_id
        )
        assert broker.wait_for_event(high_id, timeout=5.0)
        assert broker.event_result(high_id)["delivered"] is True
        wrong_machine = "evt_mail_filter_machine"
        broker.enqueue_mail_event(
            mail_payload(73, importance="urgent", machine="machine-b"),
            event_id=wrong_machine,
        )
        assert broker.wait_for_event(wrong_machine, timeout=5.0)
        assert len(stub_callback.event_requests()) == 1
    finally:
        broker.close()


def test_pluggable_tool_provider_contract(tmp_path):
    config = make_config(tmp_path)
    closed = {"provider": False}

    class Provider:
        read_only = False

        def definitions(self):
            return [
                {
                    "name": "orrery_status",
                    "description": "fake status",
                    "inputSchema": {"type": "object", "properties": {}},
                }
            ]

        def invoke(self, name, args):
            if name == "orrery_status":
                return {"binding": "fake", "args": args}
            raise ToolError("unknown_tool", "missing tool")

        def status_extra(self):
            return {"binding": "fake"}

        def close(self):
            closed["provider"] = True

    broker = DotEventBroker(config.state_dir)
    gateway = DotGateway(
        config,
        dashboard=FakeDashboard(),
        broker=broker,
        tool_provider=Provider(),
    )
    try:
        code, answer = gateway.rpc(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        )
        assert code == 200
        assert [tool["name"] for tool in answer["result"]["tools"]] == [
            "orrery_status"
        ]
        code, answer = gateway.rpc(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "orrery_status", "arguments": {"x": 1}},
            }
        )
        assert code == 200
        body = answer["result"]["structuredContent"]
        assert body["binding"] == "fake"
        assert body["args"] == {"x": 1}
        assert body["paused"] is False
        assert body["events"]["subscription_state"] == "none"
        code, answer = gateway.rpc(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "missing", "arguments": {}},
            }
        )
        assert code == 200
        assert answer["result"]["isError"] is True
        assert answer["result"]["structuredContent"]["error"]["code"] == "unknown_tool"
    finally:
        gateway.close()
    assert closed["provider"] is True


def test_default_provider_falls_back_to_read_only_tools(tmp_path):
    config = make_config(tmp_path)
    broker = DotEventBroker(config.state_dir)
    gateway = DotGateway(config, dashboard=FakeDashboard(), broker=broker)
    try:
        code, answer = gateway.rpc(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        )
        assert code == 200
        assert [tool["name"] for tool in answer["result"]["tools"]] == [
            "orrery_status",
            "orrery_list_agents",
            "orrery_get_agent",
        ]
        assert gateway.read_only is True
    finally:
        gateway.close()


def test_private_state_rejects_links_and_loose_permissions(tmp_path):
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    outside = tmp_path / "outside.sqlite3"
    outside.write_bytes(b"")
    outside.chmod(0o600)
    (state / "dot-events.sqlite3").symlink_to(outside)
    with pytest.raises(ValueError):
        DotEventBroker(state)
    (state / "dot-events.sqlite3").unlink()
    real = state / "dot-events.sqlite3"
    real.write_bytes(b"")
    real.chmod(0o600)
    link = tmp_path / "hardlink.sqlite3"
    link.hardlink_to(real)
    with pytest.raises(ValueError):
        DotEventBroker(state)
    real.unlink()
    link.unlink()
    state.chmod(0o755)
    with pytest.raises(ValueError):
        DotEventBroker(state)
    state.chmod(0o700)
    target = tmp_path / "target.json"
    target.write_text("{}")
    target.chmod(0o600)
    pause_link = state / "paused.json"
    pause_link.symlink_to(target)
    with pytest.raises(ValueError):
        set_pause(state, True)
    with pytest.raises(ValueError):
        set_pause(state, False)
    assert pause_link.is_symlink()
    pause_link.unlink()
    set_pause(state, True)
    (state / "paused.json").chmod(0o644)
    with pytest.raises(ValueError):
        set_pause(state, False)


def test_webhook_allow_send_checks_resolution_connect_and_sendall(
    tmp_path, stub_callback
):
    transport = StubTransport(stub_callback)
    body = b'{"ok":true}'
    paused = {"value": False}

    def resolver_pauses(host, port, **kwargs):
        paused["value"] = True
        return address_info("93.184.216.34")

    transport.resolve_override = resolver_pauses
    with pytest.raises(WebhookPausedError):
        transport.client.post(
            CALLBACK_URL,
            "evt_allow_1",
            123,
            body,
            SECRET_A,
            "sub_x",
            allow_send=lambda: not paused["value"],
        )
    assert transport.pinned == []
    assert stub_callback.requests == []

    # First address connection fails, then pause stops fallback to the next IP.
    transport.resolve_override = None
    transport.client.resolver = lambda host, port, **kwargs: (
        address_info("93.184.216.34") + address_info("1.1.1.1")
    )
    attempts = {"count": 0}
    state = {"paused": False}

    def connect_once(address, timeout):
        attempts["count"] += 1
        state["paused"] = True
        raise ConnectionError("first address refused")

    transport.client.connect = connect_once
    with pytest.raises(WebhookPausedError):
        transport.client.post(
            CALLBACK_URL,
            "evt_allow_2",
            123,
            body,
            SECRET_A,
            "sub_x",
            allow_send=lambda: not state["paused"],
        )
    assert attempts["count"] == 1

    # Pause after TLS setup but before sendall prevents any socket write.
    transport.client.resolver = lambda host, port, **kwargs: address_info(
        "93.184.216.34"
    )
    transport.client.connect = lambda address, timeout: socket.create_connection(
        ("127.0.0.1", stub_callback.port), timeout
    )

    class PauseOnWrap:
        def wrap_socket(self, sock, server_hostname=None):
            state["paused"] = True
            return sock

    transport.client.ssl_context = PauseOnWrap()
    state["paused"] = False
    before = len(stub_callback.requests)
    with pytest.raises(WebhookPausedError):
        transport.client.post(
            CALLBACK_URL,
            "evt_allow_3",
            123,
            body,
            SECRET_A,
            "sub_x",
            allow_send=lambda: not state["paused"],
        )
    assert len(stub_callback.requests) == before


def test_broker_pause_during_resolution_aborts_before_connect(
    tmp_path, stub_callback
):
    state = tmp_path / "state"
    transport = StubTransport(stub_callback)
    broker = DotEventBroker(state, webhook_client=transport.client)
    try:
        broker.subscribe(subscribe_params())
        broker.start()

        def resolver_pauses(host, port, **kwargs):
            set_pause(state, True)
            return address_info("93.184.216.34")

        transport.resolve_override = resolver_pauses
        transport.pinned.clear()
        event_id = "evt_mail_pause_resolve"
        broker.enqueue_mail_event(mail_payload(83), event_id=event_id)
        deadline = time.monotonic() + 2.0
        while not dot_events.pause_state(state) and time.monotonic() < deadline:
            time.sleep(0.005)
        assert dot_events.pause_state(state)
        time.sleep(0.05)
        assert transport.pinned == []
        assert stub_callback.event_requests() == []
        assert broker.event_result(event_id)["processed"] is False
        transport.resolve_override = None
        set_pause(state, False)
        assert broker.wait_for_event(event_id, timeout=3.0)
        assert broker.event_result(event_id)["delivered"] is True
        assert len(stub_callback.event_requests()) == 1
    finally:
        broker.close()


def test_delivery_allow_send_rechecks_subscription_and_expiry(
    tmp_path, stub_callback
):
    state = tmp_path / "state"
    clock = FakeClock()
    transport = StubTransport(stub_callback)
    broker = DotEventBroker(state, clock=clock, webhook_client=transport.client)
    try:
        broker.subscribe(subscribe_params())
        broker.start()
        transport.pinned.clear()

        def unsubscribes(host, port, **kwargs):
            broker.unsubscribe(subscribe_params())
            return address_info("93.184.216.34")

        transport.resolve_override = unsubscribes
        event_id = "evt_mail_unsubscribe_dns"
        broker.enqueue_mail_event(mail_payload(91), event_id=event_id)
        assert broker.wait_for_event(event_id, timeout=3.0)
        result = broker.event_result(event_id)
        assert result["deliveries"][0]["status"] == "cancelled"
        assert result["deliveries"][0]["last_error"] == "subscription_removed"
        assert stub_callback.event_requests() == []
        assert transport.pinned == []
        assert broker.status()["subscription_state"] == "none"

        transport.resolve_override = None
        broker.subscribe(subscribe_params(ttl_ms=1000))
        transport.pinned.clear()

        def expires(host, port, **kwargs):
            clock.advance(2.0)
            return address_info("93.184.216.34")

        transport.resolve_override = expires
        event_id2 = "evt_mail_expire_dns"
        broker.enqueue_mail_event(mail_payload(92), event_id=event_id2)
        assert broker.wait_for_event(event_id2, timeout=3.0)
        result2 = broker.event_result(event_id2)
        assert result2["deliveries"][0]["status"] == "cancelled"
        assert result2["deliveries"][0]["last_error"] == "subscription_expired"
        assert stub_callback.event_requests() == []
        assert transport.pinned == []
    finally:
        broker.close()


def test_send_allowed_rechecks_after_guard(tmp_path, stub_callback):
    state = tmp_path / "state"
    transport = StubTransport(stub_callback)
    mode = {"action": None}

    def guard(sub):
        if mode["action"] == "pause":
            set_pause(state, True)
        elif mode["action"] == "unsubscribe":
            broker.unsubscribe(subscribe_params())
        return True

    broker = DotEventBroker(
        state, webhook_client=transport.client, delivery_guard=guard
    )
    try:
        result = broker.subscribe(subscribe_params())
        sub_id = result["id"]
        assert broker._send_allowed(sub_id, mail_payload(89)) is True
        mode["action"] = "pause"
        assert broker._send_allowed(sub_id, mail_payload(89)) is False
        set_pause(state, False)
        mode["action"] = "unsubscribe"
        assert broker._send_allowed(sub_id, mail_payload(89)) is False
    finally:
        broker.close()


def test_http_pause_after_body_read_rejects_before_rpc(
    tmp_path, monkeypatch, stub_callback
):
    config = make_config(tmp_path)
    pair_instance(config)
    dashboard = FakeDashboard()
    with dot_http_server(config, dashboard=dashboard) as (port, secret, gateway):
        real_loads = json.loads
        triggered = {"done": False}

        def pausing_loads(data):
            parsed = real_loads(data)
            if not triggered["done"]:
                triggered["done"] = True
                set_pause(config.state_dir, True)
            return parsed

        monkeypatch.setattr(dot_server.json, "loads", pausing_loads)
        code, answer = request_http(
            port,
            secret,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "orrery_status", "arguments": {}},
            },
        )
        assert code == 503
        assert answer == {"error": "dot_paused"}
        assert triggered["done"] is True
        assert dashboard.calls == []
        set_pause(config.state_dir, False)


def test_deliver_test_event_410_keeps_subscription_and_no_writes(
    tmp_path, stub_callback
):
    state = tmp_path / "state"
    transport = StubTransport(stub_callback)
    broker = DotEventBroker(state, webhook_client=transport.client)
    try:
        broker.subscribe(subscribe_params())
        stub_callback.responder = event_responder(410, b'{"error":"gone"}')
        event_id = "evt_test_410"
        result = broker.deliver_test_event(mail_payload(84), event_id=event_id)
        assert result["delivered"] is False
        assert result["processed"] is True
        assert len(result["deliveries"]) == 1
        assert result["deliveries"][0]["http_status"] == 410
        status = broker.status()
        assert status["subscriptions"] == {"total": 1, "active": 1}
        assert status["subscription_state"] == "active"
        assert status["last_event_error"] is None
        assert len(stub_callback.event_requests()) == 1
        db = sqlite3.connect(state / "dot-events.sqlite3")
        try:
            for table in ("events", "deliveries", "rate_log"):
                count = db.execute(
                    f"SELECT COUNT(*) FROM {table} WHERE event_id=?", (event_id,)
                ).fetchone()[0]
                assert count == 0
            meta = db.execute(
                "SELECT COUNT(*) FROM meta WHERE key='last_event_error'"
            ).fetchone()[0]
            assert meta == 0
        finally:
            db.close()
    finally:
        broker.close()


def test_deliver_test_event_200_preserves_existing_error(tmp_path, stub_callback):
    state = tmp_path / "state"
    transport = StubTransport(stub_callback)
    broker = DotEventBroker(
        state,
        webhook_client=transport.client,
        retry_delays=(0.01, 0.01, 0.01, 0.01),
        jitter=0.0,
        max_attempts=1,
    )
    try:
        broker.subscribe(subscribe_params())
        stub_callback.responder = event_responder(500, b'{"error":"boom"}')
        broker.start()
        broker.enqueue_mail_event(mail_payload(85), event_id="evt_mail_fail")
        assert broker.wait_for_event("evt_mail_fail", timeout=5.0)
        assert broker.status()["last_event_error"] == "http_500"
    finally:
        broker.close()
    broker2 = DotEventBroker(state, webhook_client=transport.client)
    try:
        stub_callback.responder = event_responder(200)
        before = broker2.status()["subscriptions"]
        event_id = "evt_test_ok"
        result = broker2.deliver_test_event(mail_payload(86), event_id=event_id)
        assert result["delivered"] is True
        assert result["http_status"] == 200
        status = broker2.status()
        assert status["last_event_error"] == "http_500"
        assert status["subscriptions"] == before == {"total": 1, "active": 1}
        db = sqlite3.connect(state / "dot-events.sqlite3")
        try:
            for table in ("events", "deliveries", "rate_log"):
                count = db.execute(
                    f"SELECT COUNT(*) FROM {table} WHERE event_id=?", (event_id,)
                ).fetchone()[0]
                assert count == 0
            meta = db.execute(
                "SELECT value FROM meta WHERE key='last_event_error'"
            ).fetchone()[0]
            assert meta == "http_500"
        finally:
            db.close()
    finally:
        broker2.close()


def test_wait_retry_rechecks_guard_and_passes_event_data(tmp_path, stub_callback):
    state = tmp_path / "state"
    transport = StubTransport(stub_callback)
    seen = []
    allowed = {"value": True}

    def guard(sub):
        seen.append(sub)
        return allowed["value"]

    broker = DotEventBroker(
        state,
        webhook_client=transport.client,
        delivery_guard=guard,
        retry_delays=(5.0, 5.0, 5.0, 5.0),
        jitter=0.0,
    )
    stub_callback.responder = event_responder(500, b'{"error":"boom"}')
    try:
        broker.subscribe(subscribe_params())
        broker.start()
        event_id = "evt_mail_guard"
        broker.enqueue_mail_event(mail_payload(87), event_id=event_id)
        assert stub_callback.wait_for_event_requests(1, timeout=5.0)
        assert seen
        assert seen[-1]["event_data"]["message_id"] == 87
        assert seen[-1]["event_data"]["machine"] == "machine-a"
        allowed["value"] = False
        started = time.monotonic()
        broker.wake()
        assert broker.wait_for_event(event_id, timeout=1.5)
        assert time.monotonic() - started < 1.0
        result = broker.event_result(event_id)
        assert result["deliveries"][0]["status"] == "failed"
        assert result["deliveries"][0]["last_error"] == "delivery_not_allowed"
        assert len(stub_callback.event_requests()) == 1
    finally:
        broker.close()


def test_start_refuses_second_broker_and_preserves_wake_port(
    tmp_path, stub_callback
):
    state = tmp_path / "state"
    transport = StubTransport(stub_callback)
    broker1 = DotEventBroker(state, webhook_client=transport.client)
    broker2 = DotEventBroker(state, webhook_client=transport.client)
    try:
        broker1.start()
        wake_path = state / "dot-wake.port"
        before = wake_path.read_bytes()
        before_inode = wake_path.stat().st_ino
        lock_path = state / "dot-events.lock"
        assert lock_path.exists()
        assert stat.S_IMODE(lock_path.stat().st_mode) == 0o600
        with pytest.raises(EventError) as exc:
            broker2.start()
        assert exc.value.reason == "already_running"
        assert wake_path.exists()
        assert wake_path.read_bytes() == before
        assert wake_path.stat().st_ino == before_inode
        assert broker1._thread is not None and broker1._thread.is_alive()
        assert broker2._thread is None
    finally:
        broker2.close()
        broker1.close()
    assert not (state / "dot-wake.port").exists()
    broker3 = DotEventBroker(state, webhook_client=transport.client)
    try:
        broker3.start()
        assert (state / "dot-wake.port").exists()
    finally:
        broker3.close()


def test_meta_accepted_and_paused_subscribe_blocks_challenge(tmp_path, stub_callback):
    transport = StubTransport(stub_callback)
    broker = DotEventBroker(tmp_path / "state", webhook_client=transport.client)
    try:
        with_meta = subscribe_params()
        with_meta["_meta"] = {"progressToken": "cursor-1"}
        result = broker.subscribe(with_meta)
        assert result["id"].startswith("sub_")
        assert len(stub_callback.verification_requests()) == 1
        before = len(stub_callback.verification_requests())
        set_pause(tmp_path / "state", True)
        paused_params = subscribe_params()
        paused_params["_meta"] = {"progressToken": "cursor-2"}
        with pytest.raises(EventError) as exc:
            broker.subscribe(paused_params)
        assert exc.value.code == -32015
        assert exc.value.reason == "dot_paused"
        assert len(stub_callback.verification_requests()) == before
        set_pause(tmp_path / "state", False)
        unsubscribe = {
            "name": EVENT_NAME,
            "arguments": {},
            "delivery": {"url": CALLBACK_URL},
            "_meta": {"progressToken": "cursor-3"},
        }
        assert broker.unsubscribe(unsubscribe) == {}
    finally:
        broker.close()


def test_wake_port_token_and_wrong_token_ignored(tmp_path, stub_callback):
    state = tmp_path / "state"
    transport = StubTransport(stub_callback)
    broker = DotEventBroker(state, webhook_client=transport.client)
    try:
        broker.subscribe(subscribe_params())
        broker.start()
        wake_path = state / "dot-wake.port"
        assert wake_path.exists()
        assert stat.S_IMODE(wake_path.stat().st_mode) == 0o600
        port_text, token = wake_path.read_text().strip().split()
        port = int(port_text)
        assert len(token) == 32
        assert all(char in "0123456789abcdef" for char in token)
        set_pause(state, True)
        event_id = "evt_mail_wake_token"
        broker.enqueue_mail_event(mail_payload(81), event_id=event_id)
        assert not broker.wait_for_event(event_id, timeout=0.2)
        # Remove the pause file without notifying, then send a wrong token.
        (state / "paused.json").unlink()
        wrong_token = "0" * 32 if token != "0" * 32 else "1" * 32
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as channel:
            channel.sendto(
                f"wake {wrong_token}".encode("ascii"), ("127.0.0.1", port)
            )
        assert not broker.wait_for_event(event_id, timeout=0.3)
        set_pause(state, False)
        assert broker.wait_for_event(event_id, timeout=3.0)
        assert broker.event_result(event_id)["delivered"] is True
    finally:
        broker.close()
    assert not (state / "dot-wake.port").exists()


def test_emit_test_event_keeps_running_serve_wake_port(
    tmp_path, monkeypatch, capsys, stub_callback
):
    config = make_config(tmp_path)
    monkeypatch.setenv("ORRERY_MCP_MODE", "legacy")
    monkeypatch.setenv("ORRERY_MCP_STATE_DIR", str(config.state_dir))
    monkeypatch.setenv("ORRERY_MCP_PORT", str(config.port))
    pair_instance(config)
    capsys.readouterr()
    transport = StubTransport(stub_callback)
    running = DotEventBroker(config.state_dir, webhook_client=transport.client)
    try:
        sub = running.subscribe(subscribe_params())
        running.start()
        wake_path = config.state_dir / "dot-wake.port"
        before = wake_path.read_bytes()
        before_inode = wake_path.stat().st_ino
        monkeypatch.setattr(
            dot_events, "WebhookClient", lambda *args, **kwargs: transport.client
        )
        assert (
            dot_server.main(
                [
                    "emit-test-event",
                    "--sender",
                    "agent-one",
                    "--machine",
                    "machine-a",
                    "--subject",
                    "Spike",
                    "--body",
                    "hello",
                ]
            )
            == 0
        )
        emit_output = json.loads(capsys.readouterr().out.strip())
        assert emit_output["delivered"] is True
        assert wake_path.exists()
        assert wake_path.read_bytes() == before
        assert wake_path.stat().st_ino == before_inode
        assert running._thread is not None and running._thread.is_alive()
        assert len(stub_callback.event_requests()) == 1
        assert stub_callback.event_requests()[0]["headers"][
            "x-mcp-subscription-id"
        ] == sub["id"]
        db = sqlite3.connect(config.state_dir / "dot-events.sqlite3")
        try:
            event_count = db.execute(
                "SELECT COUNT(*) FROM events WHERE event_id=?",
                (emit_output["event_id"],),
            ).fetchone()[0]
            delivery_count = db.execute(
                "SELECT COUNT(*) FROM deliveries WHERE event_id=?",
                (emit_output["event_id"],),
            ).fetchone()[0]
        finally:
            db.close()
        assert event_count == 0
        assert delivery_count == 0
    finally:
        running.close()
    assert not wake_path.exists()


def test_wal_mode_and_nonblocking_read_transactions(tmp_path, stub_callback):
    state = tmp_path / "state"
    transport = StubTransport(stub_callback)
    broker = DotEventBroker(state, webhook_client=transport.client)
    try:
        with sqlite3.connect(state / "dot-events.sqlite3") as db:
            mode = db.execute("PRAGMA journal_mode").fetchone()[0]
            assert str(mode).lower() == "wal"
        with broker.read_transaction() as db:
            assert db.execute("PRAGMA synchronous").fetchone()[0] == 2
        writer = sqlite3.connect(
            state / "dot-events.sqlite3", timeout=0.2, isolation_level=None
        )
        try:
            writer.execute("BEGIN IMMEDIATE")
            assert broker.status()["subscription_state"] == "none"
            assert broker.event_result("evt_missing")["processed"] is False
            assert broker._has_pending_events() is False
            assert broker._all_delivered("evt_missing") is False
            assert broker._matching_subscriptions(mail_payload()) == []
            assert broker._load_subscription("sub_missing") is None
            writer.execute("ROLLBACK")
        finally:
            writer.close()
    finally:
        broker.close()


def test_secret_validation_rules():
    assert len(decode_secret(SECRET_A)) == 24
    with pytest.raises(WebhookSecretError):
        decode_secret("plain-secret")
    with pytest.raises(WebhookSecretError):
        decode_secret("whsec_" + base64.b64encode(b"short").decode())
    with pytest.raises(WebhookSecretError):
        decode_secret("whsec_" + base64.b64encode(b"x" * 65).decode())
    with pytest.raises(WebhookSecretError):
        decode_secret("whsec_not*base64!")
    assert parse_callback_url(CALLBACK_URL)[1] == "callback.test"


@contextlib.contextmanager
def fake_dashboard_http():
    class Api(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/api/version":
                payload = INSTANCE_VERSION
            elif self.path == "/api/agents?days=30":
                payload = INSTANCE_AGENTS
            else:
                self.send_response(404)
                self.end_headers()
                return
            body = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            return

    with ThreadingHTTPServer(("127.0.0.1", 0), Api) as service:
        service.daemon_threads = True
        thread = threading.Thread(target=service.serve_forever, daemon=True)
        thread.start()
        try:
            yield service.server_address[1]
        finally:
            service.shutdown()
            thread.join(3)


def test_cli_pair_check_and_emit_test_event(tmp_path, monkeypatch, capsys, stub_callback):
    config = make_config(tmp_path)
    monkeypatch.setenv("ORRERY_MCP_MODE", "legacy")
    monkeypatch.setenv("ORRERY_MCP_STATE_DIR", str(config.state_dir))
    monkeypatch.setenv("ORRERY_MCP_PORT", str(config.port))
    with fake_dashboard_http() as dashboard_port:
        monkeypatch.setenv(
            "ORRERY_MCP_DASHBOARD_URL", f"http://127.0.0.1:{dashboard_port}"
        )
        assert dot_server.main(["pair"]) == 0
        capsys.readouterr()
        secret = read_secret(config)
        assert dot_server.main(["check"]) == 0
        check_output = json.loads(capsys.readouterr().out.strip())
        assert check_output["dashboard"]["reachable"] is True
        assert check_output["mode"] == "legacy"
        assert check_output["events"]["subscription_state"] == "none"
        assert check_output["paused"] is False
        assert secret not in json.dumps(check_output)

    transport = StubTransport(stub_callback)
    broker = DotEventBroker(config.state_dir, webhook_client=transport.client)
    try:
        sub = broker.subscribe(subscribe_params())
    finally:
        broker.close()
    monkeypatch.setattr(
        dot_events, "WebhookClient", lambda *args, **kwargs: transport.client
    )
    assert (
        dot_server.main(
            [
                "emit-test-event",
                "--sender",
                "agent-one",
                "--machine",
                "machine-a",
                "--subject",
                "Spike",
                "--body",
                "SECRET_BODY_DO_NOT_LEAK_12345",
            ]
        )
        == 0
    )
    emit_output = json.loads(capsys.readouterr().out.strip())
    assert emit_output["delivered"] is True
    assert emit_output["http_status"] == 200
    assert emit_output["event_id"].startswith("evt_test_")
    assert not (config.state_dir / "dot-wake.port").exists()
    request_item = stub_callback.event_requests()[-1]
    envelope = json.loads(request_item["body"])
    assert req_id_matches(request_item)
    assert b"SECRET_BODY_DO_NOT_LEAK_12345" not in request_item["body"]
    assert envelope["data"]["preview"] == ""
    assert envelope["data"]["truncated"] is True
    assert request_item["headers"]["x-mcp-subscription-id"] == sub["id"]
    # The dummy event is cleaned from the local operational event store.
    db = sqlite3.connect(config.state_dir / "dot-events.sqlite3")
    try:
        count = db.execute(
            "SELECT COUNT(*) FROM events WHERE event_id=?",
            (emit_output["event_id"],),
        ).fetchone()[0]
        rate = db.execute(
            "SELECT COUNT(*) FROM rate_log WHERE event_id=?",
            (emit_output["event_id"],),
        ).fetchone()[0]
    finally:
        db.close()
    assert count == 0
    assert rate == 0


def req_id_matches(request_item):
    envelope = json.loads(request_item["body"].decode("utf-8"))
    return request_item["headers"]["webhook-id"] == envelope["eventId"]


def test_legacy_queued_webhook_is_redacted_before_signing(tmp_path, stub_callback):
    broker = DotEventBroker(tmp_path / "state", webhook_client=StubTransport(stub_callback).client)
    try:
        broker.subscribe(subscribe_params())
        data = mail_payload(81, preview="SECRET_BODY_DO_NOT_LEAK_12345", thread_id="thread-81")
        legacy = {"eventId": "evt_mail_81", "name": EVENT_NAME, "cursor": None,
                  "timestamp": data["received_at"], "data": data}
        with broker.transaction() as db:
            db.execute("INSERT INTO events(event_id, body, data_json, created_at) VALUES (?,?,?,?)",
                       (legacy["eventId"], json.dumps(legacy).encode(), json.dumps(data), time.time()))
        broker.start()
        assert broker.wait_for_event(legacy["eventId"], timeout=5)
        raw = stub_callback.event_requests()[0]["body"]
        assert b"SECRET_BODY_DO_NOT_LEAK_12345" not in raw
        assert json.loads(raw) == dict(legacy, data=dict(data, preview="", truncated=True))
    finally:
        broker.close()
