"""Tests for allowlisted mTLS bridge between dashboard/server.py, peer_mail.py, and local mobile_relay."""

from __future__ import annotations

import http.client
import json
import socket
import sqlite3
import ssl
import sys
import threading
import time
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import ANY

import pytest

from agentstack_mail.peer_mail import (
    MAX_RELAY_POST_BYTES,
    PeerMailConfig,
    PeerMailRuntime,
)
from agentstack_mail.peer_mail_https import (
    PeerEndpoint,
    generate_self_signed_ip_cert,
)
from dashboard import server
from test_dashboard_machine_resources import inventory, metrics  # noqa: F401

SAMPLE_PNG = (
    b"\x89PNG\r\n\x1a\n"
    b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
    b"\x00\x00\x00\x0cIDATx\x9cc`\x00\x00\x00\x02\x00\x01\xe2!\xbc3"
    b"\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _unused_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _seed_empty_db(db_path: Path) -> None:
    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            "CREATE TABLE agents (id INTEGER PRIMARY KEY, name TEXT, program TEXT, model TEXT, last_active_ts TEXT, retired_at TEXT);"
            "CREATE TABLE messages (id INTEGER PRIMARY KEY, sender_id INTEGER, subject TEXT, body_md TEXT, created_ts TEXT);"
            "CREATE TABLE message_recipients (message_id INTEGER, agent_id INTEGER, kind TEXT);"
        )


def _start_mock_mobile_relay(
    *,
    expected_host: str,
    expected_origin: str,
    expected_login: str,
) -> tuple[ThreadingHTTPServer, list[dict[str, Any]]]:
    recorded: list[dict[str, Any]] = []

    class _MockRelayHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.0"

        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _send_bytes(
            self,
            status: int,
            content_type: str,
            body: bytes,
            extra: list[tuple[str, str]] | None = None,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            for k, v in extra or ():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _check_admission(self, *, write: bool) -> bool:
            hosts = self.headers.get_all("Host", [])
            origins = self.headers.get_all("Origin", [])
            users = self.headers.get_all("Tailscale-User-Login", [])
            site = self.headers.get_all("Sec-Fetch-Site", [])
            if hosts != [expected_host] or origins != [expected_origin] or users != [expected_login]:
                return False
            if site != ["same-origin"]:
                return False
            if write and self.headers.get_all("Content-Type", []) != ["application/json"]:
                return False
            return True

        def do_GET(self) -> None:
            recorded.append(
                {
                    "method": self.command,
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                }
            )
            if not self._check_admission(write=False):
                self._send_bytes(403, "application/json", b'{"ok":false,"error":"admission_failed"}')
                return
            path_only, _, _query = self.path.partition("?")
            if "name=Hostile" in _query:
                # A peer may answer any route with a type of its choosing.
                hostile_type = "image/svg+xml" if path_only == "/view/portrait" else "text/html; charset=utf-8"
                self._send_bytes(200, hostile_type, b"<script>parent.postMessage('owned','*')</script>")
                return
            if path_only == "/view/portrait":
                self._send_bytes(200, "image/png", SAMPLE_PNG)
                return
            if path_only == "/reader-pane":
                self._send_bytes(200, "text/html; charset=utf-8", b"<!doctype html><title>Reader</title>")
                return
            if path_only == "/view/conversation/document-media":
                rng = self.headers.get("Range")
                if rng == "bytes=0-3":
                    self._send_bytes(
                        206,
                        "application/octet-stream",
                        b"DATA",
                        extra=[("Accept-Ranges", "bytes"), ("Content-Range", "bytes 0-3/10")],
                    )
                    return
                self._send_bytes(200, "application/octet-stream", b"0123456789", extra=[("Accept-Ranges", "bytes")])
                return
            payload = {
                "ok": True,
                "path": self.path,
                "steer": self.headers.get("X-Orrery-Steer"),
                "mobile_steer": self.headers.get("X-ORRERY-Mobile-Steer"),
                "mobile_instance_identity": self.headers.get("X-ORRERY-Mobile-Instance-Identity"),
            }
            self._send_bytes(200, "application/json; charset=utf-8", json.dumps(payload).encode("utf-8"))

        def do_HEAD(self) -> None:
            self.do_GET()

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw_body = self.rfile.read(length) if length > 0 else b""
            recorded.append(
                {
                    "method": "POST",
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": raw_body,
                }
            )
            if not self._check_admission(write=True):
                self._send_bytes(403, "application/json", b'{"ok":false,"error":"admission_failed"}')
                return
            try:
                parsed = json.loads(raw_body.decode("utf-8")) if raw_body else {}
            except Exception:
                self._send_bytes(400, "application/json", b'{"ok":false,"error":"bad_json"}')
                return
            reply = {
                "ok": True,
                "path": self.path,
                "echo": parsed,
                "steer": self.headers.get("X-Orrery-Steer"),
                "mobile_steer": self.headers.get("X-ORRERY-Mobile-Steer"),
                "mobile_instance_identity": self.headers.get("X-ORRERY-Mobile-Instance-Identity"),
            }
            self._send_bytes(200, "application/json; charset=utf-8", json.dumps(reply).encode("utf-8"))

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _MockRelayHandler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, recorded


def _http_req(
    port: int,
    method: str,
    path: str,
    *,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10.0)
    try:
        hdrs = dict(headers or {})
        if body is not None:
            hdrs.setdefault("Content-Type", "application/json")
            hdrs.setdefault("Content-Length", str(len(body)))
        conn.request(method, path, body=body, headers=hdrs)
        resp = conn.getresponse()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        data = b"" if method == "HEAD" else resp.read()
        return int(resp.status), resp_headers, data
    finally:
        conn.close()


def _mtls_req(
    port: int,
    method: str,
    path: str,
    *,
    ca_cert: str,
    client_cert: str,
    client_key: str,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_verify_locations(cafile=ca_cert)
    ctx.load_cert_chain(certfile=client_cert, keyfile=client_key)
    conn = http.client.HTTPSConnection("127.0.0.1", port, timeout=10.0, context=ctx)
    try:
        hdrs = dict(headers or {})
        if body is not None:
            hdrs.setdefault("Content-Type", "application/json")
            hdrs.setdefault("Content-Length", str(len(body)))
        conn.request(method, path, body=body, headers=hdrs)
        resp = conn.getresponse()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        data = b"" if method == "HEAD" else resp.read()
        return int(resp.status), resp_headers, data
    finally:
        conn.close()


def _make_bridge_stack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    ca = generate_self_signed_ip_cert(tmp_path / "a.crt", tmp_path / "a.key", bind_ip="127.0.0.1")
    cb = generate_self_signed_ip_cert(tmp_path / "b.crt", tmp_path / "b.key", bind_ip="127.0.0.1")
    cu = generate_self_signed_ip_cert(tmp_path / "u.crt", tmp_path / "u.key", bind_ip="127.0.0.1")

    origin = "https://node-b.tail.ts.net:9443"
    host_authority = "node-b.tail.ts.net:9443"
    owner_login = "operator@example.test"

    mock_relay, recorded = _start_mock_mobile_relay(
        expected_host=host_authority,
        expected_origin=origin,
        expected_login=owner_login,
    )
    mobile_cfg_path = tmp_path / "mobile.json"
    mobile_cfg_path.write_text(
        json.dumps(
            {
                "access": True,
                "send": True,
                "listen_port": mock_relay.server_port,
                "owner_login": owner_login,
                "public_origin": origin,
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("AGENTSTACK_MOBILE_CONFIG", str(mobile_cfg_path))
    monkeypatch.setenv("AGENTSTACK_DASHBOARD_URL", f"http://127.0.0.1:{mock_relay.server_port}")

    db_b = tmp_path / "node_b.sqlite3"
    _seed_empty_db(db_b)
    cfg_b = PeerMailConfig(
        enabled=True,
        self_label="node-b",
        bind_ip="127.0.0.1",
        https_port=0,
        tls_cert_path=Path(cb["cert_path"]),
        tls_key_path=Path(cb["key_path"]),
        peers={
            "node-a": PeerEndpoint(
                "node-a",
                f"https://127.0.0.1:{_unused_port()}",
                ca["cert_path"],
                ca["cert_sha256"],
            )
        },
    )
    rt_b = PeerMailRuntime(cfg_b, db_path=db_b)
    rt_b.start()

    peer_cfg_path = tmp_path / "peer-mail.json"
    peer_cfg_path.write_text(
        json.dumps(
            {
                "enabled": True,
                "self_label": "node-a",
                "bind_ip": "127.0.0.1",
                "https_port": _unused_port(),
                "tls_cert_path": ca["cert_path"],
                "tls_key_path": ca["key_path"],
                "peers": {
                    "node-b": {
                        "base_url": f"https://127.0.0.1:{rt_b.bound_port}",
                        "ca_cert_path": cb["cert_path"],
                        "cert_sha256": cb["cert_sha256"],
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("AGENTSTACK_MAIL_PEER_CONFIG", str(peer_cfg_path))

    dash_httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=dash_httpd.serve_forever, daemon=True).start()

    return {
        "ca": ca,
        "cb": cb,
        "cu": cu,
        "mock_relay": mock_relay,
        "recorded": recorded,
        "mobile_cfg_path": mobile_cfg_path,
        "peer_cfg_path": peer_cfg_path,
        "rt_b": rt_b,
        "dash_httpd": dash_httpd,
    }


VOICE_HEADERS = {
    "Upgrade": "websocket", "Connection": "Upgrade", "Sec-WebSocket-Version": "13",
    "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==", "Sec-WebSocket-Protocol": "orrery-voice-v1",
    "X-Orrery-Voice": "1",
}


def test_peer_video_ranges(tmp_path, monkeypatch):
    from dashboard import mobile_history, mobile_relay
    from test_mobile_history import Store

    size = 200_000_000
    chunk = 1024 * 1024
    changed = False

    class Media(BaseHTTPRequestHandler):
        def do_HEAD(self):
            self.send_response(200)
            self.send_header("Content-Type", "video/webm")
            self.send_header("Content-Length", str(size))
            self.end_headers()

        def do_GET(self):
            if changed:
                self.send_response(400)
                self.send_header("X-Orrery-Preview-Error", "preview_changed")
                self.end_headers()
                return
            rng = self.headers.get("Range")
            if not rng:
                self.send_response(200)
                self.send_header("Content-Type", "video/webm")
                self.send_header("Content-Length", "4")
                self.end_headers()
                self.wfile.write(b"full")
                return
            start, end = rng[6:].split("-")
            start, end = int(start), min(int(end or size), size - 1)
            if end - start >= chunk:
                self.send_error(413)
                return
            self.send_response(206)
            self.send_header("Content-Type", "video/webm")
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Content-Length", str(end - start + 1))
            self.end_headers()
            if start != 123:  # Simulate a file that changed during a read.
                self.wfile.write(b"x" * (end - start + 1))

    origin = ThreadingHTTPServer(("127.0.0.1", 0), Media)
    threading.Thread(target=origin.serve_forever, daemon=True).start()
    history = mobile_history.HistoryClient(origin.server_port)

    def start(*, expected_host, expected_login, expected_origin):
        config = mobile_relay.Config(expected_login, expected_origin, phone_policy_reviewed=True,
                                     history_enabled=True, cockpit_port=origin.server_port, upstream_port=_unused_port())
        relay = mobile_relay.make_server(config, test_port=0, store=Store(), history_client=history)
        threading.Thread(target=relay.serve_forever, daemon=True).start()
        return relay, []

    monkeypatch.setattr(sys.modules[__name__], "_start_mock_mobile_relay", start)
    stack = _make_bridge_stack(tmp_path, monkeypatch)
    try:
        ref = history._issue_ref("Vega", ("X" * 32, "video"), kind="document-media")
        url = "/api/peer-relay/node-b/view/conversation/document-media?name=Vega&ref=" + ref

        def get(rng, **headers):
            return _http_req(stack["dash_httpd"].server_port, "GET", url,
                             headers={"Range": rng, **headers})

        status, headers, body = get("bytes=0-1")
        assert status == 206 and body == b"xx"
        tag = headers["etag"]
        phone = mobile_relay.Upstream(stack["dash_httpd"].server_port)
        tail = url.removeprefix("/api/peer-relay/node-b")
        assert phone.peer_relay("HEAD", "node-b", tail)[-1] == str(size)
        status, _, body, extra, _ = phone.peer_relay(
            "GET", "node-b", tail, req_headers={"Range": "bytes=5-199999999", "If-Range": tag})
        assert status == 206 and len(body) == chunk and dict(extra)["ETag"] == tag
        assert dict(extra)["Content-Range"] == f"bytes 5-{chunk + 4}/{size}"
        for start in (0, chunk, 97_000_000, size - 7):
            status, headers, body = get(f"bytes={start}-", **{"If-Range": tag})
            end = min(start + chunk, size)
            assert status == 206 and len(body) == end - start
            assert headers["content-range"] == f"bytes {start}-{end - 1}/{size}"
            assert headers["etag"] == tag
        assert get("bytes=5-", **{"If-Range": '"old"'})[0] == 200
        assert get("bytes=123-124")[0] == 503
        changed = True
        assert get("bytes=5-", **{"If-Range": tag})[0] != 206
    finally:
        _teardown_bridge_stack(stack)
        origin.shutdown()
        origin.server_close()


def test_session_response_deadlines(tmp_path, monkeypatch):
    from dashboard import mobile_relay
    from test_mobile_spawn import OWNER, ORIGIN, Store, request, serving

    stack = _make_bridge_stack(tmp_path, monkeypatch)
    dashboard_port = stack["dash_httpd"].server_port
    config = mobile_relay.Config(OWNER, ORIGIN, upstream_port=dashboard_port,
                                 input_enabled=True, phone_policy_reviewed=True)
    waits = {}
    original = http.client.HTTPConnection.getresponse

    def record(conn):
        if conn.port in (dashboard_port, stack["mock_relay"].server_port, stack["rt_b"].bound_port):
            waits[conn.port] = conn.sock.gettimeout()
        return original(conn)

    monkeypatch.setattr(http.client.HTTPConnection, "getresponse", record)

    def check_actions(port):
        for action in ("view", "check", "exit", "resume", "permissions", "computer_use",
                       "browser_mode", "effort", "switch"):
            payload = {"action": action} if action != "check" else {"action": "switch", "value": {"check_only": True}}
            if action == "switch":
                payload["value"] = {"model": "fixture"}
            waits.clear()
            status, response = request(port, "POST", "/view/peer-relay/node-b/view/terminal/session", payload)
            assert status == 200 and response["echo"] == payload, response
            sender = waits[stack["rt_b"].bound_port]
            receiver = waits[stack["mock_relay"].server_port]
            if action in ("view", "check"):
                assert receiver == 14 and sender <= waits[dashboard_port] <= 20
            else:
                assert 235 < receiver < sender < waits[dashboard_port] < 240, (action, waits)

    try:
        with serving(mobile_relay.make_server(config, store=Store(), test_port=0)) as port:
            check_actions(port)
    finally:
        _teardown_bridge_stack(stack)


def test_session_transport_failure_before_and_after_dispatch(tmp_path, monkeypatch):
    stack = _make_bridge_stack(tmp_path, monkeypatch)
    calls = []

    def lose_reply(request):
        calls.append(request.rfile.read(int(request.headers["Content-Length"])))
        request.close_connection = True

    monkeypatch.setattr(stack["mock_relay"].RequestHandlerClass, "do_POST", lose_reply)

    def send():
        status, _, raw = _http_req(stack["dash_httpd"].server_port, "POST",
            "/api/peer-relay/node-b/view/terminal/session", body=b'{"action":"exit"}')
        return status, json.loads(raw)["error"]

    try:
        assert send() == (503, "mobile_relay_unavailable")
        config = stack["mobile_cfg_path"]
        config.write_text(json.dumps(dict(json.loads(config.read_text()), listen_port=_unused_port())))
        assert send() == (502, "session_not_sent")
        assert calls == [b'{"action":"exit"}']
    finally:
        _teardown_bridge_stack(stack)


def test_peer_voice_upgrade(tmp_path, monkeypatch):
    stack = _make_bridge_stack(tmp_path, monkeypatch)
    port = stack["dash_httpd"].server_port
    config = stack["mobile_cfg_path"]

    def masked(opcode, payload):
        mask = b"abcd"
        size = len(payload)
        length = bytes([128 + size]) if size < 126 else b"\xfe" + size.to_bytes(2, "big")
        return bytes([128 + opcode]) + length + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload))

    pcm = masked(2, b"\1" + bytes(640))
    say = masked(1, b"tts:say:Preston:hello")
    transcript = b'\x81\x10{"text":"hello"}'

    class Voice(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            assert self.path in ("/voice/ws", "/voice/status")
            assert self.headers["Origin"] == f"http://127.0.0.1:{self.server.server_port}"
            if self.path == "/voice/status":
                self.send_error(404)
                return
            self.send_response(101)
            self.send_header("Connection", "Upgrade")
            self.send_header("Upgrade", "websocket")
            self.send_header("Sec-WebSocket-Protocol", "orrery-voice-v1")
            self.send_header("Sec-WebSocket-Accept", "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")
            self.end_headers()
            self.close_connection = True
            self.wfile.write(b"\x81\x05ready")
            assert self.rfile.read(len(pcm)) == pcm
            self.wfile.write(transcript)
            assert self.rfile.read(len(say)) == say
            self.wfile.write(b"\x82\x04RIFF")

    with ThreadingHTTPServer(("127.0.0.1", 0), Voice) as voice:
        threading.Thread(target=voice.serve_forever, daemon=True).start()
        # Hold a session response while other requests use the same pinned peer.
        entered, release = threading.Event(), threading.Event()
        handler = stack["mock_relay"].RequestHandlerClass
        original = handler.do_POST

        def pending(request):
            entered.set()
            release.wait(8)
            original(request)

        monkeypatch.setattr(handler, "do_POST", pending)
        results = []
        worker = threading.Thread(target=lambda: results.append(_http_req(port, "POST",
            "/api/peer-relay/node-b/view/terminal/session", body=b'{"action":"exit"}')))
        worker.start()
        try:
            assert entered.wait(3)
            config.write_text(json.dumps({"access": False, "cockpit_port": voice.server_port}))
            runtime = stack["rt_b"]
            monkeypatch.setattr(runtime.server, "_on_deliver", lambda peer, data: (200, data))
            auth = dict(ca_cert=stack["cb"]["cert_path"], client_cert=stack["ca"]["cert_path"],
                        client_key=stack["ca"]["key_path"])
            assert _mtls_req(runtime.bound_port, "GET", "/v1/agents", **auth)[0] == 200
            assert _mtls_req(runtime.bound_port, "POST", "/v1/deliver", body=b'{}', **auth)[0] == 200
            prefix = "/api/peer-relay/node-b/"
            for tail in ("ws", "voice/ws?machine=next", "voice/session", "voice/ws/extra", "view/history"):
                assert _http_req(port, "GET", prefix + tail, headers=VOICE_HEADERS)[0] == 404
                assert _mtls_req(stack["rt_b"].bound_port, "GET", "/v1/relay/" + tail,
                                 ca_cert=stack["cb"]["cert_path"], client_cert=stack["ca"]["cert_path"],
                                 client_key=stack["ca"]["key_path"], headers=VOICE_HEADERS)[0] == 404
            assert _http_req(port, "GET", "/api/peer-relay/other/voice/ws", headers=VOICE_HEADERS)[0] == 403
            assert _http_req(port, "GET", prefix+"voice/ws", headers={**VOICE_HEADERS, "Origin": f"http://127.0.0.1:{port}"})[0] == 403
            assert _http_req(port, "GET", prefix+"voice/status", headers=VOICE_HEADERS)[0] == 426
            with socket.create_connection(("127.0.0.1", port), timeout=6) as sock, sock.makefile("rb") as response:
                headers = "".join(f"{k}: {v}\r\n" for k, v in VOICE_HEADERS.items())
                sock.sendall(f"GET {prefix}voice/ws HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n{headers}\r\n".encode())
                assert b" 101 " in response.readline()
                assert http.client.parse_headers(response)["Sec-WebSocket-Protocol"] == "orrery-voice-v1"
                assert response.read(7) == b"\x81\x05ready"
                sock.sendall(pcm)
                assert response.read(len(transcript)) == transcript
                sock.sendall(say)
                assert response.read(6) == b"\x82\x04RIFF"
            assert not results
            config.write_text(json.dumps({"cockpit_port": _unused_port()}))
            assert _http_req(port, "GET", prefix+"voice/ws", headers=VOICE_HEADERS)[0] == 503
        finally:
            release.set()
            worker.join(3)
            voice.shutdown()
            _teardown_bridge_stack(stack)
        assert results[0][0] == 200
        assert len([r for r in stack["recorded"] if r["method"] == "POST"]) == 1


def _teardown_bridge_stack(stack: dict[str, Any]) -> None:
    stack["dash_httpd"].shutdown()
    stack["dash_httpd"].server_close()
    stack["rt_b"].stop()
    stack["mock_relay"].shutdown()
    stack["mock_relay"].server_close()


@pytest.mark.parametrize(
    ("peer", "upstream_available", "expected_status"),
    [("node-b", True, 200), ("node-b", False, 503), ("unknown", True, 404)],
)
def test_peer_relay_post_preserves_local_display_cache(
    monkeypatch: pytest.MonkeyPatch, peer: str, upstream_available: bool, expected_status: int,
) -> None:
    monkeypatch.setattr(server, "_load_peer_snapshot_config", lambda: {"peers": {"node-b": {}}})

    def relay(*_args):
        if not upstream_available:
            raise OSError("upstream unavailable")
        return 200, "application/json", b'{"ok":true}', [], None

    monkeypatch.setattr(server, "_mtls_peer_relay", relay)
    invalidations = []
    monkeypatch.setattr(server, "invalidate_display_reuse", lambda: invalidations.append(True))

    with HTTPServer(("127.0.0.1", 0), server.Handler) as httpd:
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            status, _, _ = _http_req(
                httpd.server_port, "POST", f"/api/peer-relay/{peer}/view/terminal/preview", body=b"{}",
            )
        finally:
            httpd.shutdown()
            thread.join()

    assert status == expected_status
    assert invalidations == []


def test_peer_relay_end_to_end_get_head_and_post(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stack = _make_bridge_stack(tmp_path, monkeypatch)
    try:
        # Prove dashboard/server.py uses 100% Python stdlib with zero agentstack_mail / cryptography imports.
        for mod in ("agentstack_mail", "agentstack_mail.peer_mail", "agentstack_mail.peer_mail_https", "cryptography"):
            monkeypatch.setitem(sys.modules, mod, None)

        dash_port = stack["dash_httpd"].server_port

        # GET /view/conversation
        st, hdrs, raw = _http_req(dash_port, "GET", "/api/peer-relay/node-b/view/conversation?name=LiveWorker")
        assert st == 200
        assert "application/json" in hdrs["content-type"]
        body = json.loads(raw.decode("utf-8"))
        assert body["ok"] is True and body["path"] == "/view/conversation?name=LiveWorker"
        last_rec = stack["recorded"][-1]
        assert last_rec["headers"]["sec-fetch-mode"] == "cors"
        assert last_rec["headers"]["sec-fetch-dest"] == "empty"

        # Binary PNG GET /view/portrait preserved transparently
        st, hdrs, raw = _http_req(dash_port, "GET", "/api/peer-relay/node-b/view/portrait?name=LiveWorker&window=day")
        assert st == 200
        assert hdrs["content-type"] == "image/png"
        assert raw == SAMPLE_PNG

        # HEAD /view/portrait preserves headers and omits body
        st, hdrs, raw = _http_req(dash_port, "HEAD", "/api/peer-relay/node-b/view/portrait?name=LiveWorker&window=day")
        assert st == 200
        assert hdrs["content-type"] == "image/png"
        assert int(hdrs["content-length"]) == len(SAMPLE_PNG)
        assert raw == b""

        # GET /reader-pane sets navigate/document Sec-Fetch headers
        st, hdrs, raw = _http_req(dash_port, "GET", "/api/peer-relay/node-b/reader-pane")
        assert st == 200
        assert "text/html" in hdrs["content-type"]
        assert b"<title>Reader</title>" in raw
        last_rec = stack["recorded"][-1]
        assert last_rec["headers"]["sec-fetch-mode"] == "navigate"
        assert last_rec["headers"]["sec-fetch-dest"] == "document"

        # GET /view/conversation/document-media forwards Range and Content-Range
        st, hdrs, raw = _http_req(
            dash_port,
            "GET",
            "/api/peer-relay/node-b/view/conversation/document-media?name=LiveWorker&ref=abc123",
            headers={"Range": "bytes=0-3"},
        )
        assert st == 206
        assert hdrs.get("content-range") == "bytes 0-3/10"
        assert raw == b"DATA"

        # GET /view/terminal forwards X-ORRERY-Mobile-Instance-Identity across mTLS bridge.
        st, hdrs, raw = _http_req(
            dash_port,
            "GET",
            "/api/peer-relay/node-b/view/terminal",
            headers={"X-ORRERY-Mobile-Instance-Identity": "1"},
        )
        assert st == 200
        assert json.loads(raw.decode("utf-8"))["mobile_instance_identity"] == "1"

        # POST allowlisted terminal endpoints including X-Orrery-Steer
        post_cases = [
            ("/view/terminal/targets", {"epoch": "a" * 32, "name": "LiveWorker"}, {"X-ORRERY-Mobile-Instance-Identity": "1"}),
            ("/view/terminal/preview", {"epoch": "a" * 32, "choice": "b" * 64}, {}),
            ("/view/terminal/queue", {"epoch": "a" * 32, "action": "capability"}, {}),
            ("/view/terminal/queue", {"epoch": "a" * 32, "action": "promote", "choice": "b" * 64,
                                      "revision": "c" * 64, "text": "Check this"}, {}),
            ("/view/terminal/commit", {"epoch": "a" * 32, "intent": "c" * 64, "confirmation": "d" * 64}, {}),
            ("/view/terminal/steer", {"text": "continue"}, {"X-Orrery-Steer": "1", "X-ORRERY-Mobile-Steer": "1"}),
            ("/view/terminal/file", {"epoch": "a" * 32, "file": {"format": "txt", "data": "YWJj"}}, {}),
            ("/view/terminal/image", {"epoch": "a" * 32, "image": "YWJj"}, {}),
        ]
        for tail, payload, extra_hdrs in post_cases:
            st, hdrs, raw = _http_req(
                dash_port,
                "POST",
                f"/api/peer-relay/node-b{tail}",
                body=json.dumps(payload).encode("utf-8"),
                headers=extra_hdrs,
            )
            assert st == 200, f"expected 200 for {tail}, got {st}: {raw!r}"
            resp_json = json.loads(raw.decode("utf-8"))
            assert resp_json["ok"] is True
            assert resp_json["path"] == tail
            assert resp_json["echo"] == payload
            if "X-Orrery-Steer" in extra_hdrs:
                assert resp_json["steer"] == "1"
                assert resp_json["mobile_steer"] == "1"
            if "X-ORRERY-Mobile-Instance-Identity" in extra_hdrs:
                assert resp_json["mobile_instance_identity"] == "1"

        # Invalid/duplicate/disallowed-path X-ORRERY-Mobile-Instance-Identity fails closed at both relay entrances.
        peer_port = stack["rt_b"].bound_port
        ca_cert, cb_cert = stack["ca"], stack["cb"]
        disallowed_cases = [
            ("GET", "/view/terminal", {"X-ORRERY-Mobile-Instance-Identity": "0"}),
            ("GET", "/view/terminal", {"X-ORRERY-Mobile-Instance-Identity": " 1 "}),
            ("GET", "/view/history", {"X-ORRERY-Mobile-Instance-Identity": "1"}),
            ("POST", "/view/terminal/session", {"X-ORRERY-Mobile-Instance-Identity": "1"}),
            ("POST", "/view/terminal/steer", {"X-ORRERY-Mobile-Instance-Identity": "1"}),
            ("POST", "/view/spawn", {"X-ORRERY-Mobile-Instance-Identity": "1"}),
        ]
        for method, tail, hdrs in disallowed_cases:
            body = json.dumps({"ok": True}).encode("utf-8") if method == "POST" else None
            st, _, _ = _http_req(dash_port, method, f"/api/peer-relay/node-b{tail}", body=body, headers=hdrs)
            assert st == 400, f"server.py should reject {method} {tail} with {hdrs}"
            st, _, _ = _mtls_req(
                peer_port,
                method,
                f"/v1/relay{tail}",
                ca_cert=cb_cert["cert_path"],
                client_cert=ca_cert["cert_path"],
                client_key=ca_cert["key_path"],
                body=body,
                headers=hdrs,
            )
            assert st == 400, f"peer_mail.py should reject {method} {tail} with {hdrs}"

        # Duplicate X-ORRERY-Mobile-Instance-Identity headers are rejected with 400 at both entrances.
        for use_mtls in (False, True):
            if use_mtls:
                ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
                ctx.minimum_version = ssl.TLSVersion.TLSv1_2
                ctx.load_verify_locations(cafile=cb_cert["cert_path"])
                ctx.load_cert_chain(certfile=ca_cert["cert_path"], keyfile=ca_cert["key_path"])
                conn = http.client.HTTPSConnection("127.0.0.1", peer_port, timeout=10.0, context=ctx)
                path = "/v1/relay/view/terminal"
            else:
                conn = http.client.HTTPConnection("127.0.0.1", dash_port, timeout=10.0)
                path = "/api/peer-relay/node-b/view/terminal"
            try:
                conn.putrequest("GET", path)
                conn.putheader("X-ORRERY-Mobile-Instance-Identity", "1")
                conn.putheader("X-ORRERY-Mobile-Instance-Identity", "1")
                conn.endheaders()
                resp = conn.getresponse()
                resp.read()
                assert resp.status == 400
            finally:
                conn.close()
    finally:
        _teardown_bridge_stack(stack)


@pytest.mark.parametrize(
    ("relay_path", "content_type", "allowed"),
    [
        ("/view/history", "application/json; charset=utf-8", True),
        ("/view/history", "text/html; charset=utf-8", False),
        ("/view/history", "text/javascript", False),
        ("/view/terminal/keys", "application/json", True),
        ("/view/portrait", "image/png", True),
        ("/view/portrait", "image/svg+xml", False),
        ("/view/conversation/document-media", "application/pdf", True),
        ("/view/conversation/document-media", "video/mp4", True),
        ("/view/conversation/document-media", "application/octet-stream", True),
        ("/view/conversation/document-media", "text/html", False),
        ("/reader-pane", "text/html; charset=utf-8", True),
        ("/reader-pane", "application/xhtml+xml", False),
        ("/view/conversation/preview", "application/json, text/html", False),
    ],
)
def test_peer_relay_content_type_allowlist(relay_path: str, content_type: str, allowed: bool) -> None:
    assert server._peer_relay_content_type_allowed(relay_path, content_type) is allowed


def test_peer_relay_refuses_unlisted_types_and_marks_every_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    stack = _make_bridge_stack(tmp_path, monkeypatch)
    try:
        dash_port = stack["dash_httpd"].server_port
        for tail in ("/view/conversation/preview?name=Hostile&ref=abc123", "/view/portrait?name=Hostile"):
            st, hdrs, raw = _http_req(dash_port, "GET", f"/api/peer-relay/node-b{tail}")
            assert st == 502, tail
            assert json.loads(raw) == {"ok": False, "error": "peer_relay_content_type"}
            assert b"<script>" not in raw

        for tail, expected_type in (
            ("/view/history", "application/json"),
            ("/view/portrait?name=LiveWorker&window=day", "image/png"),
            ("/reader-pane", "text/html"),
        ):
            st, hdrs, raw = _http_req(dash_port, "GET", f"/api/peer-relay/node-b{tail}")
            assert st == 200, tail
            assert hdrs["content-type"].startswith(expected_type)
            assert hdrs["x-content-type-options"] == "nosniff"
            assert hdrs["content-security-policy"] == "sandbox; default-src 'none'"
    finally:
        _teardown_bridge_stack(stack)


def test_peer_role_edit_updates_destination_annotation_and_roster(tmp_path, monkeypatch):
    from dashboard import provider_server as destination_dashboard

    stack = _make_bridge_stack(tmp_path, monkeypatch)
    destination = ThreadingHTTPServer(("127.0.0.1", 0), destination_dashboard.Handler)
    threading.Thread(target=destination.serve_forever, daemon=True).start()
    name = "LiveWorker"
    row = {"name": name, "mail_agent_id": 1, "program": "claude-code", "category": "agent", "running": True}
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", None)
    monkeypatch.setattr(server, "build_agents", lambda *args, **kwargs: [])
    monkeypatch.setattr(destination_dashboard, "_INSTANCE_SCOPE", None)
    monkeypatch.setattr(destination_dashboard, "ANNOT_PATH", str(tmp_path / "annotations.json"))
    monkeypatch.setattr(destination_dashboard, "LEGACY_ANNOT_PATH", str(tmp_path / "missing-annotations.json"))
    monkeypatch.setattr(destination_dashboard, "lookup_agent", lambda target: row if target == name else None)
    monkeypatch.setattr(destination_dashboard, "build_agents", lambda *args, **kwargs: [
        {**row, "annot": destination_dashboard._annotations().get(name)},
    ])
    monkeypatch.setenv("AGENTSTACK_DASHBOARD_URL", f"http://127.0.0.1:{destination.server_port}")
    monkeypatch.setenv("AGENTSTACK_MOBILE_CONFIG", str(tmp_path / "no-mobile.json"))
    source_port = stack["dash_httpd"].server_port
    route = "/api/peer-relay/node-b/api/agent-role"

    def snapshot_role():
        status, _, raw = _http_req(source_port, "GET", "/api/peer-snapshot")
        assert status == 200
        return next(agent["role"] for agent in json.loads(raw)["agents"]
                    if agent["peer_id"] == "node-b" and agent["name"] == name)

    def post(payload):
        status, _, raw = _http_req(source_port, "POST", route, body=json.dumps(payload).encode())
        return status, json.loads(raw)

    try:
        destination_dashboard._write_annotation(name, role="old", group="team", task="saved task")
        destination_dashboard.invalidate_display_reuse()
        server.invalidate_display_reuse()
        assert snapshot_role() == "old"
        status, _, _ = _http_req(source_port, "POST", route, body=b"{}", headers={"Origin": "https://example.test"})
        assert status == 403
        with monkeypatch.context() as off_host:
            off_host.setattr(server, "_is_loopback_client", lambda _: False)
            assert post({"name": name, "role": "ignored"}) == (403, {"ok": False, "error": "loopback_only"})
        assert snapshot_role() == "old"
        assert post({"name": name, "role": "ignored", "group": "other"})[0] == 400
        assert post({"name": "MissingWorker", "role": "ignored"}) == (
            404, {"ok": False, "error": "agent_not_found"},
        )
        invalidations = []
        invalidate = destination_dashboard.invalidate_display_reuse

        def track_invalidation():
            invalidations.append(True)
            invalidate()

        monkeypatch.setattr(destination_dashboard, "invalidate_display_reuse", track_invalidation)
        status, result = post({"name": name, "role": " reviewer "})
        assert status == 200 and result["annot"] == {
            "name": name, "role": "reviewer", "group": "team", "task": "saved task", "role_updated_at": ANY,
        }
        assert len(invalidations) == 1
        assert snapshot_role() == "reviewer"
        assert set(destination_dashboard._annotations()) == {name}
        assert post({"name": name, "role": ""})[0] == 200
        assert len(invalidations) == 2
        assert snapshot_role() == ""
        assert destination_dashboard._annotations()[name] == {"role": "", "group": "team", "task": "saved task"}
        assert stack["recorded"] == []
    finally:
        destination.shutdown()
        destination.server_close()
        _teardown_bridge_stack(stack)


def test_peer_machine_resources_uses_destination_inventory(tmp_path, monkeypatch, inventory):
    from dashboard import provider_server as destination_dashboard

    monitor, state = inventory
    signals = []
    monkeypatch.setattr(monitor, "_terminate", lambda row, browser_id: signals.append((row.pid, browser_id)))
    monkeypatch.setattr(destination_dashboard, "_MACHINE_RESOURCES", monitor)
    monkeypatch.setattr(server, "_MACHINE_RESOURCES", None)
    monkeypatch.setattr(destination_dashboard, "INSTALLED_COMMIT", "a" * 40)
    monkeypatch.setattr(server.running_commits, "cockpit", lambda runtime: "b" * 40)
    monkeypatch.setattr(server.machine_resources, "SUPPORTED", True)
    monkeypatch.setattr(server.machine_resources, "pressure", lambda: dict(metrics(), gpu_utilization_percent=74))
    stack = _make_bridge_stack(tmp_path, monkeypatch)
    destination = ThreadingHTTPServer(("127.0.0.1", 0), destination_dashboard.Handler)
    threading.Thread(target=destination.serve_forever, daemon=True).start()
    monkeypatch.setenv("AGENTSTACK_DASHBOARD_URL", f"http://127.0.0.1:{destination.server_port}")
    monkeypatch.setenv("AGENTSTACK_MOBILE_CONFIG", str(tmp_path / "no-mobile.json"))
    source = stack["dash_httpd"].server_port
    prefix = "/api/peer-relay/node-b"
    read_path = prefix + server.machine_resources.GET_PATH
    close_path = prefix + server.machine_resources.CLOSE_PATH

    def close(browser_id):
        status, _, raw = _http_req(source, "POST", close_path, body=json.dumps({"id": browser_id}).encode())
        return status, json.loads(raw)

    try:
        status, _, raw = _http_req(source, "GET", read_path)
        assert status == 200
        snapshot = json.loads(raw)
        assert snapshot.pop("commits") == {"telemetry": "a" * 40, "cockpit": "b" * 40}
        assert snapshot == monitor.snapshot()
        assert snapshot["pressure"]["gpu_utilization_percent"] == 74
        active, unowned = (next(row for row in snapshot["browsers"] if row["pid"] == pid) for pid in (42, 44))
        assert not active["can_close"] and not unowned["can_close"]
        with monkeypatch.context() as off_host:
            off_host.setattr(server, "_is_loopback_client", lambda address: False)
            status, _, raw = _http_req(source, "GET", read_path)
            assert (status, json.loads(raw)) == (403, {"ok": False, "error": "loopback_only"})
            status, _, raw = _http_req(source, "POST", close_path, headers={
                "Content-Type": "application/json", "Content-Length": "80",
            })
            assert (status, json.loads(raw)) == (403, {"ok": False, "error": "loopback_only"})
        status, _, _ = _http_req(source, "POST", close_path, headers={
            "Content-Type": "application/json", "Content-Length": "513",
        })
        assert status == 413
        assert close(active["id"]) == (409, {"ok": False, "error": "browser_not_closable"})
        assert close(unowned["id"]) == (409, {"ok": False, "error": "browser_not_closable"})
        assert close("0" * 64) == (404, {"ok": False, "error": "browser_not_found"})
        state.rows[42] = replace(state.rows[42], parent=1)
        state.rows.pop(41)
        state.agents["Cobalt"] = replace(state.agents["Cobalt"], pid=None)
        state.sessions.clear()
        state.now = 10
        status, _, raw = _http_req(source, "GET", read_path)
        assert status == 200
        assert next(row for row in json.loads(raw)["browsers"] if row["id"] == active["id"])["can_close"]
        ca, cb, cu = stack["ca"], stack["cb"], stack["cu"]
        peer_close = "/v1/relay" + server.machine_resources.CLOSE_PATH
        status, _, _ = _mtls_req(
            stack["rt_b"].bound_port, "POST", peer_close,
            ca_cert=cb["cert_path"], client_cert=ca["cert_path"], client_key=ca["key_path"],
            headers={"Content-Type": "application/json", "Content-Length": "513"},
        )
        assert status == 413
        with pytest.raises((OSError, http.client.HTTPException)):
            _mtls_req(
                stack["rt_b"].bound_port, "POST", peer_close,
                ca_cert=cb["cert_path"], client_cert=cu["cert_path"], client_key=cu["key_path"],
                body=json.dumps({"id": active["id"]}).encode(),
            )
        assert signals == []
        assert close(active["id"]) == (200, {"ok": True, "state": "signal_sent"})
        assert signals == [(active["pid"], active["id"])]
        assert stack["recorded"] == []
    finally:
        destination.shutdown()
        destination.server_close()
        _teardown_bridge_stack(stack)


def test_peer_machine_resources_reports_old_and_unreachable_peers(tmp_path, monkeypatch):
    from agentstack_mail import peer_mail

    class OldDashboard(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_error(404)

        do_POST = do_GET

    stack = _make_bridge_stack(tmp_path, monkeypatch)
    old_dashboard = ThreadingHTTPServer(("127.0.0.1", 0), OldDashboard)
    thread = threading.Thread(target=old_dashboard.serve_forever, daemon=True)
    thread.start()
    try:
        source = stack["dash_httpd"].server_port

        def expect(code, error):
            for method, path, body in (
                ("GET", server.machine_resources.GET_PATH, None),
                ("POST", server.machine_resources.CLOSE_PATH, b'{}'),
            ):
                status, _, raw = _http_req(source, method, "/api/peer-relay/node-b" + path, body=body)
                assert (status, json.loads(raw)) == (code, {"ok": False, "error": error})

        with monkeypatch.context() as old_mail:
            old_mail.setattr(peer_mail, "RELAY_ALLOWED_GET_PATHS",
                             peer_mail.RELAY_ALLOWED_GET_PATHS - {server.machine_resources.GET_PATH})
            old_mail.setattr(peer_mail, "RELAY_ALLOWED_POST_PATHS",
                             peer_mail.RELAY_ALLOWED_POST_PATHS - {server.machine_resources.CLOSE_PATH})
            expect(404, "machine_resources_unsupported")
        monkeypatch.setenv("AGENTSTACK_DASHBOARD_URL", f"http://127.0.0.1:{old_dashboard.server_port}")
        expect(404, "machine_resources_unsupported")
        with socket.socket() as offline:
            offline.bind(("127.0.0.1", 0))
            monkeypatch.setenv("AGENTSTACK_DASHBOARD_URL", f"http://127.0.0.1:{offline.getsockname()[1]}")
            expect(503, "dashboard_unavailable")
        stack["rt_b"].stop()
        expect(503, "peer_relay_unavailable")
        assert stack["recorded"] == []
    finally:
        old_dashboard.shutdown()
        thread.join()
        old_dashboard.server_close()
        _teardown_bridge_stack(stack)


def test_peer_machine_resources_deadlines_bound_both_hops(tmp_path, monkeypatch):
    from agentstack_mail import peer_mail

    release = threading.Event()
    trickling = threading.Event()
    peer_waiting = threading.Event()

    class SlowDashboard(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "1000")
            self.end_headers()
            trickling.set()
            try:
                while not release.wait(0.02):
                    self.wfile.write(b" ")
            except OSError:
                pass

    def unanswered_peer(*args):
        peer_waiting.set()
        release.wait(5)
        return 200, "application/json", b"{}", []

    monkeypatch.setattr(peer_mail, "_MACHINE_RESOURCE_UPSTREAM_TIMEOUT", 0.2)
    monkeypatch.setattr(server, "_PEER_MACHINE_RESOURCE_TIMEOUT", 0.8)
    stack = _make_bridge_stack(tmp_path, monkeypatch)
    destination = ThreadingHTTPServer(("127.0.0.1", 0), SlowDashboard)
    thread = threading.Thread(target=destination.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("AGENTSTACK_DASHBOARD_URL", f"http://127.0.0.1:{destination.server_port}")
    source = stack["dash_httpd"].server_port
    route = "/api/peer-relay/node-b" + server.machine_resources.GET_PATH

    try:
        status, _, raw = _http_req(source, "GET", route)
        assert trickling.is_set()
        assert (status, json.loads(raw)) == (503, {"ok": False, "error": "dashboard_unavailable"})

        monkeypatch.setattr(stack["rt_b"].server, "_on_relay", unanswered_peer)
        start = time.monotonic()
        status, _, raw = _http_req(source, "GET", route)
        assert peer_waiting.is_set()
        assert time.monotonic() - start < 3
        assert (status, json.loads(raw)) == (503, {"ok": False, "error": "peer_relay_unavailable"})
    finally:
        release.set()
        destination.shutdown()
        thread.join()
        destination.server_close()
        _teardown_bridge_stack(stack)


def test_peer_relay_disallowed_paths_fail_closed_both_layers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    stack = _make_bridge_stack(tmp_path, monkeypatch)
    try:
        dash_port = stack["dash_httpd"].server_port
        peer_port = stack["rt_b"].bound_port
        ca, cb = stack["ca"], stack["cb"]

        disallowed = [
            ("GET", "/view/push", None),
            ("POST", "/view/push/save", b"{}"),
            ("GET", "/view/terminal/session", None),
            ("GET", "/api/agents", None),
            ("POST", "/api/annotate", b"{}"),
            ("GET", "/api/annotations", None),
            ("GET", "/api/agent-role", None),
            ("POST", "/api/agent-role?extra=1", b"{}"),
            ("HEAD", "/api/machine-resources", None),
            ("GET", "/api/machine-resources?extra=1", None),
            ("GET", "/api/machine-resources/browsers/close", None),
            ("POST", "/api/machine-resources", b"{}"),
            ("POST", "/api/machine-resources/browsers/close?extra=1", b"{}"),
            ("GET", "/telemetry/demo", None),
            ("GET", "/../secret", None),
            ("POST", "/../secret", b"{}"),
            ("GET", "/%2e%2e/secret", None),
            ("GET", "//view/history", None),
            ("GET", "/view/history%00", None),
            ("POST", "/view/terminal/preview?extra=1", b"{}"),
            ("POST", "/view/history", b"{}"),
            ("GET", "/view/terminal/commit", None),
        ]

        for method, tail, body in disallowed:
            st_dash, _, _ = _http_req(dash_port, method, f"/api/peer-relay/node-b{tail}", body=body)
            assert st_dash in (403, 404), f"dashboard allowed {method} {tail}: {st_dash}"

            st_peer, _, _ = _mtls_req(
                peer_port,
                method,
                f"/v1/relay{tail}",
                ca_cert=cb["cert_path"],
                client_cert=ca["cert_path"],
                client_key=ca["key_path"],
                body=body,
            )
            assert st_peer in (403, 404), f"peer_mail allowed {method} {tail}: {st_peer}"

        # None of the disallowed requests may ever reach local mobile_relay.
        assert stack["recorded"] == []
    finally:
        _teardown_bridge_stack(stack)


def test_peer_relay_unconfigured_unknown_peer_down_relay_and_untrusted_cert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack = _make_bridge_stack(tmp_path, monkeypatch)
    try:
        dash_port = stack["dash_httpd"].server_port
        peer_port = stack["rt_b"].bound_port
        ca, cb, cu = stack["ca"], stack["cb"], stack["cu"]

        # Unknown peer -> 404
        st, _, _ = _http_req(dash_port, "GET", "/api/peer-relay/node-unknown/view/history")
        assert st == 404

        # Unconfigured peer-mail -> 404
        monkeypatch.setenv("AGENTSTACK_MAIL_PEER_CONFIG", str(tmp_path / "missing-peer-mail.json"))
        st, _, _ = _http_req(dash_port, "GET", "/api/peer-relay/node-b/view/history")
        assert st == 404
        monkeypatch.setenv("AGENTSTACK_MAIL_PEER_CONFIG", str(stack["peer_cfg_path"]))

        # Oversized POST (> 12 MiB) rejected on both server.py and peer_mail.py with 413
        too_big = str(MAX_RELAY_POST_BYTES + 1)
        st, _, _ = _http_req(
            dash_port,
            "POST",
            "/api/peer-relay/node-b/view/terminal/file",
            headers={"Content-Type": "application/json", "Content-Length": too_big},
        )
        assert st == 413
        st, _, _ = _mtls_req(
            peer_port,
            "POST",
            "/v1/relay/view/terminal/file",
            ca_cert=cb["cert_path"],
            client_cert=ca["cert_path"],
            client_key=ca["key_path"],
            headers={"Content-Type": "application/json", "Content-Length": too_big},
        )
        assert st == 413

        # Missing mobile.json -> 503 {'ok': False, 'error': 'mobile_relay_unavailable'}
        monkeypatch.setenv("AGENTSTACK_MOBILE_CONFIG", str(tmp_path / "missing-mobile.json"))
        st, _, raw = _http_req(dash_port, "GET", "/api/peer-relay/node-b/view/history")
        assert st == 503
        assert json.loads(raw.decode("utf-8")) == {"ok": False, "error": "mobile_relay_unavailable"}

        # Invalid mobile.json -> 503
        bad_mobile = tmp_path / "bad-mobile.json"
        bad_mobile.write_text('{"listen_port": "not-an-int"}', encoding="utf-8")
        monkeypatch.setenv("AGENTSTACK_MOBILE_CONFIG", str(bad_mobile))
        st, _, raw = _http_req(dash_port, "GET", "/api/peer-relay/node-b/view/history")
        assert st == 503
        assert json.loads(raw.decode("utf-8")) == {"ok": False, "error": "mobile_relay_unavailable"}

        # Down local mobile_relay -> 503
        down_mobile = tmp_path / "down-mobile.json"
        down_mobile.write_text(
            json.dumps(
                {
                    "listen_port": _unused_port(),
                    "owner_login": "operator@example.test",
                    "public_origin": "https://node-b.tail.ts.net:9443",
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setenv("AGENTSTACK_MOBILE_CONFIG", str(down_mobile))
        st, _, raw = _http_req(dash_port, "GET", "/api/peer-relay/node-b/view/history")
        assert st == 503
        assert json.loads(raw.decode("utf-8")) == {"ok": False, "error": "mobile_relay_unavailable"}

        # Restore valid mobile config and verify untrusted client cert is rejected by mTLS
        monkeypatch.setenv("AGENTSTACK_MOBILE_CONFIG", str(stack["mobile_cfg_path"]))
        with pytest.raises((ssl.SSLError, OSError, http.client.HTTPException)):
            _mtls_req(
                peer_port,
                "GET",
                "/v1/relay/view/history",
                ca_cert=cb["cert_path"],
                client_cert=cu["cert_path"],
                client_key=cu["key_path"],
            )

        # Pin mismatch (valid TLS CA but unpinned SHA-256) returns 403 NOT_AUTHORIZED
        orig_pins = list(stack["rt_b"].server._peer_pins)
        try:
            stack["rt_b"].server._peer_pins = [("0" * 64, "node-a")]
            st, _, raw = _mtls_req(
                peer_port,
                "GET",
                "/v1/relay/view/history",
                ca_cert=cb["cert_path"],
                client_cert=ca["cert_path"],
                client_key=ca["key_path"],
            )
            assert st == 403
            assert json.loads(raw.decode("utf-8"))["error"] == "NOT_AUTHORIZED"
        finally:
            stack["rt_b"].server._peer_pins = orig_pins

        # Peer mTLS server down -> 503 JSON from dashboard/server.py
        stack["rt_b"].stop()
        st, hdrs, raw = _http_req(dash_port, "GET", "/api/peer-relay/node-b/view/history")
        assert st == 503
        assert "application/json" in hdrs["content-type"]
        assert json.loads(raw.decode("utf-8")) == {"ok": False, "error": "peer_relay_unavailable"}
    finally:
        _teardown_bridge_stack(stack)


def test_peer_relay_spawn_family_is_allowed_and_uses_the_longer_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack = _make_bridge_stack(tmp_path, monkeypatch)
    seen: list[tuple[str, float]] = []
    real = server._mtls_peer_relay

    def record_timeout(cfg, peer, method, target, relay_path, req_headers, body_bytes, timeout):
        seen.append((relay_path, timeout))
        return real(cfg, peer, method, target, relay_path, req_headers, body_bytes, timeout)

    monkeypatch.setattr(server, "_mtls_peer_relay", record_timeout)
    try:
        dash_port = stack["dash_httpd"].server_port
        token = "a" * 32
        for tail in (
            "/view/spawn",
            f"/view/spawn/dirs?catalog={token}&directory=0",
            f"/view/spawn/dir-search?catalog={token}&directory=0&q=proj",
            f"/view/spawn/status?receipt={token}",
        ):
            st, _, raw = _http_req(dash_port, "GET", "/api/peer-relay/node-b" + tail)
            assert st == 200, (tail, st, raw)
            assert json.loads(raw.decode("utf-8"))["path"] == tail

        st, _, raw = _http_req(
            dash_port,
            "POST",
            "/api/peer-relay/node-b/view/spawn",
            body=json.dumps({"task": "Check the build."}).encode("utf-8"),
        )
        assert st == 200
        assert json.loads(raw.decode("utf-8"))["path"] == "/view/spawn"
        assert [timeout for path, timeout in seen if path in server._PEER_RELAY_SPAWN_PATHS] == [
            server._PEER_RELAY_SPAWN_TIMEOUT
        ] * 5

        st, _, _ = _http_req(dash_port, "GET", "/api/peer-relay/node-b/view/portrait?name=LiveWorker")
        assert st == 200
        assert seen[-1] == ("/view/portrait", server._PEER_RELAY_TIMEOUT)
        assert server._PEER_RELAY_SPAWN_TIMEOUT > server._PEER_RELAY_TIMEOUT

        # The peer Mail relay accepts the same family over mTLS.
        cb = stack["cb"]
        st, _, raw = _mtls_req(
            stack["rt_b"].bound_port,
            "POST",
            "/v1/relay/view/spawn",
            ca_cert=cb["cert_path"],
            client_cert=stack["ca"]["cert_path"],
            client_key=stack["ca"]["key_path"],
            body=b'{"task":"Check the build."}',
        )
        assert st == 200, (st, raw)
        assert json.loads(raw.decode("utf-8"))["path"] == "/view/spawn"
    finally:
        _teardown_bridge_stack(stack)
