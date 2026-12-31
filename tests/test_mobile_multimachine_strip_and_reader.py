"""Tests for multi-machine working/waiting counts, mobile peer-relay proxy, and remote Reader wiring."""
from __future__ import annotations

from contextlib import contextmanager
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading

import pytest

from dashboard import mobile_projection as projection
from dashboard import mobile_relay as relay
from dashboard.mobile_input import CONTRACT

ROOT = Path(__file__).resolve().parents[1]
SAMPLE_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15c4\x00\x00\x00\rIDATx\x9cc`\x00\x02\x00"
    b"\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _node(code: str) -> dict:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is unavailable")
    res = subprocess.run(
        [node, "-e", code],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=20,
    )
    if res.returncode:
        raise AssertionError(res.stderr[-3000:])
    return json.loads(res.stdout)


@contextmanager
def _serving(server):
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        worker.join(3)
        assert not worker.is_alive()


class _Store:
    def snapshot(self, _window):
        return {"schema": 1, "sources": {"agents": {"status": "available"}}, "agents": []}

    def known_name(self, _name):
        return False

    def known_agent(self, _window, _name):
        return False


def _mobile_req(port: int, path: str, *, method: str = "GET", body: bytes | None = None, headers: dict | None = None):
    req_headers = {
        "Host": "viewer.example.ts.net:9443",
        "Tailscale-User-Login": "owner@example.test",
    }
    if method == "POST":
        req_headers["Origin"] = "https://viewer.example.ts.net:9443"
        req_headers["Content-Type"] = "application/json"
    if headers:
        req_headers.update(headers)
    con = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        con.request(method, path, body=body, headers=req_headers)
        resp = con.getresponse()
        raw = resp.read()
        hdrs = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, hdrs, raw
    finally:
        con.close()


# ---------------------------------------------------------------------------
# 1. Shared summarizeAgentCounts unit tests
# ---------------------------------------------------------------------------


def test_summarize_agent_counts_single_and_multi_machine_dedup_and_order() -> None:
    got = _node(
        """
const c = require('./dashboard/network_core.js');
const local = [
  {name: 'LocalAlpha', running: true, act_state: 'work'},
  {name: 'localalpha', running: false, act_state: 'wait'},
  {name: 'LocalBeta', running: true, act_state: 'wait'},
  {name: 'LocalAsk', running: true, act_state: 'ask'},
  {name: 'LocalQuestion', state: 'run', act_state: 'question'},
  {name: 'LocalStopped', running: false, act_state: 'work'},
  {name: 'LocalWorkingFlag', running: true, working: true, act_state: 'wait'},
  {name: 'LocalRunWork', state: 'run', act_state: 'work'},
  {name: 'LocalRetired', running: true, retired: true, act_state: 'work'},
  {name: 'ShadowRemote@host-b', running: true, act_state: 'work'},
];
const singleUnconf = c.summarizeAgentCounts(local, null);
const singleOneMachine = c.summarizeAgentCounts(local, {
  configured: true,
  machines: [{id: 'm-a', name: 'host-a', slug: 'host-a', glyph: '◆', tone_token: 'local', isLocal: true}],
  agents: [],
});
const multiSnap = {
  configured: true,
  machines: [
    {id: 'm-b', name: 'host-b', slug: 'host-b', glyph: '🚀', glyph_id: 'emoji', emoji: '🚀', color: '#68b6d6', tone_token: 'peer-a', isLocal: false, shareable: true},
    {id: 'm-a', name: 'host-a', slug: 'host-a', glyph: '◆', glyph_id: 'diamond', color: '#f2b65a', tone_token: 'local', isLocal: true, shareable: true},
    {id: 'm-c', name: 'host-c', slug: 'host-c', glyph: '●', glyph_id: 'circle', color: '#b48ef0', tone_token: 'peer-b', isLocal: false, shareable: true},
  ],
  agents: [
    {name: 'LocalDuplicateFromSnap', machine_id: 'm-a', isLocal: true, shareable: true, running: true, act_state: 'work'},
    {name: 'RemoteOne', qualified_name: 'RemoteOne@host-b', machine_id: 'm-b', machine_slug: 'host-b', isLocal: false, shareable: true, running: true, act_state: 'work'},
    {name: 'RemoteTwo', qualified_name: 'RemoteTwo@host-b', machine_id: 'm-b', machine_slug: 'host-b', isLocal: false, shareable: true, running: true, act_state: 'question'},
    {name: 'RemoteHidden', qualified_name: 'RemoteHidden@host-b', machine_id: 'm-b', machine_slug: 'host-b', isLocal: false, shareable: false, running: true, act_state: 'work'},
    {name: 'RemoteDead', qualified_name: 'RemoteDead@host-c', machine_id: 'm-c', machine_slug: 'host-c', isLocal: false, shareable: true, running: false, act_state: 'work'},
    {name: 'RemoteThree', qualified_name: 'RemoteThree@host-c', machine_id: 'm-c', machine_slug: 'host-c', isLocal: false, shareable: true, running: true, act_state: 'idle'},
  ],
};
const multi = c.summarizeAgentCounts(local, multiSnap);
console.log(JSON.stringify({singleUnconf, singleOneMachine, multi}));
"""
    )

    s0 = got["singleUnconf"]
    # LocalAlpha, LocalWorkingFlag, LocalRunWork, plus ShadowRemote@host-b when no remote machine configured -> 4 work, 3 wait
    assert s0["multiMachine"] is False
    assert s0["totalWorking"] == 4
    assert s0["totalWaiting"] == 3
    assert len(s0["groups"]) == 1

    s1 = got["singleOneMachine"]
    assert s1["multiMachine"] is False
    assert s1["groups"][0]["machineId"] == "m-a"
    assert s1["groups"][0]["machineName"] == "host-a"

    m = got["multi"]
    assert m["multiMachine"] is True
    # Local: 3 work (LocalAlpha, LocalWorkingFlag, LocalRunWork; ShadowRemote@host-b excluded as shadow), 3 wait (LocalBeta, LocalAsk, LocalQuestion)
    # host-b: 1 work (RemoteOne), 1 wait (RemoteTwo)
    # host-c: 0 work, 1 wait (RemoteThree)
    assert m["totalWorking"] == 4
    assert m["totalWaiting"] == 5
    # Order: local first, then remotes in snapshot order (host-b, host-c)
    assert [g["machineName"] for g in m["groups"]] == ["host-a", "host-b", "host-c"]
    assert [(g["isLocal"], g["working"], g["waiting"]) for g in m["groups"]] == [
        (True, 3, 3),
        (False, 1, 1),
        (False, 0, 1),
    ]
    assert m["groups"][1]["emoji"] == "🚀" and m["groups"][1]["color"] == "#68b6d6"
    assert [a["name"] for a in m["groups"][1]["agents"]] == ["RemoteOne@host-b", "RemoteTwo@host-b"]
    assert [a["displayName"] for a in m["groups"][1]["agents"]] == ["RemoteOne", "RemoteTwo"]


def test_busy_counts_keep_phone_totals_without_selectable_agents():
    got, expired = _node("""
const core = require('./dashboard/network_core.js');
const snap = {configured:true, machines:[{isLocal:true}, {id:'peer', isLocal:false,
  connection:{state:'connected', directory_stale:true, last_counts:{working:1, waiting:2, need:1}}}]};
const busy = core.summarizeAgentCounts([],snap);
delete snap.machines[1].connection.last_counts;
console.log(JSON.stringify([busy, core.summarizeAgentCounts([],snap)]));
""")
    assert (got["totalWorking"], got["totalWaiting"]) == (1, 2)
    assert (expired["totalWorking"], expired["totalWaiting"]) == (0, 0)
    assert got["groups"][1]["agents"] == []


def test_summarize_agent_counts_dedup_prefers_live_entry() -> None:
    got = _node(
        """
const c = require('./dashboard/network_core.js');
const res = c.summarizeAgentCounts([
  {name: 'WorkerA', running: false, act_state: 'wait'},
  {name: 'workera', running: true, act_state: 'work'},
], null);
console.log(JSON.stringify(res));
"""
    )
    assert got["totalWorking"] == 1
    assert got["totalWaiting"] == 0
    assert [a["name"] for a in got["groups"][0]["agents"]] == ["workera"]


# ---------------------------------------------------------------------------
# 2. mobile_relay.py /view/peer-relay/<machine>/<tail> proxy tests
# ---------------------------------------------------------------------------


def test_mobile_peer_relay_forwards_allowlisted_routes_and_preserves_binary_range_and_headers() -> None:
    recorded = []

    class UpstreamMock(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def _handle(self, method: str):
            length = int(self.headers.get("Content-Length") or "0")
            body = self.rfile.read(length) if length else b""
            recorded.append((method, self.path, {k.lower(): v for k, v in self.headers.items()}, body))
            if self.path == "/api/peer-relay/host-b/view/portrait?name=RemoteWorker&window=day":
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(SAMPLE_PNG)))
                self.end_headers()
                if method != "HEAD":
                    self.wfile.write(SAMPLE_PNG)
                return
            if self.path == "/api/peer-relay/host-b/view/conversation/document-media?name=RemoteWorker&ref=" + "a" * 32:
                self.send_response(206)
                self.send_header("Content-Type", "application/pdf")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Range", "bytes 0-3/10")
                self.send_header("ETag", '"media"')
                self.send_header("Content-Length", "4")
                self.end_headers()
                if method != "HEAD":
                    self.wfile.write(b"%PDF")
                return
            if self.path == "/api/peer-relay/host-b/reader-pane":
                html = b"<!doctype html><title>Pane</title>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                if method != "HEAD":
                    self.wfile.write(html)
                return
            resp = json.dumps({
                "ok": True,
                "contract": CONTRACT,
                "path": self.path,
                "steer": self.headers.get("X-Orrery-Steer"),
                "mobile_steer": self.headers.get("X-ORRERY-Mobile-Steer"),
                "mobile_instance_identity": self.headers.get("X-ORRERY-Mobile-Instance-Identity"),
                "echo": json.loads(body.decode("utf-8")) if body else None,
            }).encode("utf-8")
            self.send_response(202 if self.path.endswith('/model-control') else 200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            if method != "HEAD":
                self.wfile.write(resp)

        def do_GET(self):
            self._handle("GET")

        def do_HEAD(self):
            self._handle("HEAD")

        def do_POST(self):
            self._handle("POST")

    with _serving(ThreadingHTTPServer(("127.0.0.1", 0), UpstreamMock)) as upstream_port:
        cfg = relay.Config(
            "owner@example.test",
            "https://viewer.example.ts.net:9443",
            upstream_port=upstream_port,
            input_enabled=True,
            phone_policy_reviewed=True,
            history_enabled=True,
        )
        with _serving(relay.make_server(cfg, store=_Store(), test_port=0)) as port:
            for prefix, via in [("/view", ""), ("/view/peer-relay/host-b/api", "/api/peer-relay/host-b")]:
                inventory = prefix + "/model-inventory"
                control = prefix + "/model-control"
                token = {"token": "a"*64}
                assert _mobile_req(port, inventory)[0] == 200
                assert recorded[-1][1] == via + "/api/model-inventory"
                st, _, raw = _mobile_req(port, control, method="POST", body=json.dumps(token).encode())
                assert st == 202 and json.loads(raw)["echo"] == token
                assert recorded[-1][1] == via + "/api/model-control"
                before = len(recorded)
                for headers in ({"Origin":"https://other.example"}, {"Tailscale-User-Login":"other@example.test"},
                                {"Sec-Fetch-Site":"cross-site"}):
                    assert _mobile_req(port, inventory, headers=headers)[0] == 403
                    assert _mobile_req(port, control, method="POST", body=b"{}", headers=headers)[0] == 403
                assert _mobile_req(port, control, method="POST", body=b"{}")[0] == 400
                assert _mobile_req(port, inventory+"?x=1")[0] >= 400
                assert len(recorded) == before
            recorded.clear()
            # Binary GET & HEAD portrait
            st, hdrs, raw = _mobile_req(port, "/view/peer-relay/host-b/view/portrait?name=RemoteWorker&window=day")
            assert st == 200 and hdrs["content-type"] == "image/png" and raw == SAMPLE_PNG
            st, hdrs, raw = _mobile_req(port, "/view/peer-relay/host-b/view/portrait?name=RemoteWorker&window=day", method="HEAD")
            assert st == 200 and hdrs["content-type"] == "image/png" and int(hdrs["content-length"]) == len(SAMPLE_PNG) and raw == b""

            # Binary Range forwarding on document-media
            st, hdrs, raw = _mobile_req(
                port,
                f"/view/peer-relay/host-b/view/conversation/document-media?name=RemoteWorker&ref={'a' * 32}",
                headers={"Range": "bytes=0-3", "If-Range": '"media"'},
            )
            assert st == 206 and hdrs["content-type"] == "application/pdf"
            assert hdrs["etag"] == recorded[-1][2]["if-range"] == '"media"'
            assert hdrs["accept-ranges"] == "bytes" and hdrs["content-range"] == "bytes 0-3/10"
            assert raw == b"%PDF" and "frame-ancestors 'self'" in hdrs["content-security-policy"]

            # reader-pane preserves pane CSP framing
            st, hdrs, raw = _mobile_req(port, "/view/peer-relay/host-b/reader-pane")
            assert st == 200 and "text/html" in hdrs["content-type"] and "frame-ancestors 'self'" in hdrs["content-security-policy"]

            # A paired peer name is percent-encoded in the query; the mail
            # handler, not the transport guard, now validates those two names.
            st, _hdrs, _raw = _mobile_req(port, "/view/mail?window=day&a=RemoteBeta%40host-b&b=LocalAlpha&direction=forward")
            assert st != 403
            st, _hdrs, _raw = _mobile_req(port, "/view/mail?window=day&shadow=1")
            assert st != 403
            assert any(path == "/api/mobile-mail-page?window=day&shadow=1"
                       for _m, path, _h, _b in recorded)

            # The PC drawer's edge thread is relayed to one other machine's
            # dashboard; only two short names and a bounded limit are accepted.
            st, hdrs, raw = _mobile_req(port, "/api/edge-messages?a=RemoteBeta&b=RemoteGamma&limit=80")
            assert st == 200 and json.loads(raw.decode("utf-8"))["ok"] is True
            assert any(path == "/api/edge-messages?a=RemoteBeta&b=RemoteGamma&limit=80"
                       for _method, path, _h, _b in recorded)
            for bad in ("/api/edge-messages?a=RemoteBeta&b=RemoteGamma&limit=999",
                        "/api/edge-messages?a=Remote-Beta!&b=RemoteGamma&limit=80"):
                st, _hdrs, raw = _mobile_req(port, bad)
                assert st == 400 and json.loads(raw.decode("utf-8"))["error"] == "invalid_edge_query"

            # GET history, Mail pair reads & conversation routes + terminal capability with steer header
            for tail in (
                "/view/history",
                "/view/mail?window=day&a=RemoteBeta&b=RemoteGamma&direction=both",
                f"/view/message?window=day&event={'a' * 32}",
                "/view/conversation?name=RemoteWorker",
                f"/view/conversation/preview?name=RemoteWorker&ref={'b' * 32}",
                f"/view/conversation/diff?name=RemoteWorker&ref={'b' * 32}",
                f"/view/conversation/detail?name=RemoteWorker&ref={'b' * 32}",
                "/view/terminal",
            ):
                hdr_in = {"X-ORRERY-Mobile-Steer": "1", "X-ORRERY-Mobile-Instance-Identity": "1"} if tail == "/view/terminal" else None
                st, _, raw = _mobile_req(port, f"/view/peer-relay/host-b{tail}", headers=hdr_in)
                assert st == 200
                data = json.loads(raw.decode("utf-8"))
                assert data["path"] == f"/api/peer-relay/host-b{tail}"
                if tail == "/view/terminal":
                    assert data["mobile_steer"] == "1"
                    assert data["mobile_instance_identity"] == "1"

            # Invalid or disallowed-path X-ORRERY-Mobile-Instance-Identity header on peer-relay fails closed before upstream.
            for method, tail, hdrs in (
                ("GET", "/view/terminal", {"X-ORRERY-Mobile-Instance-Identity": "0"}),
                ("GET", "/view/terminal", {"X-ORRERY-Mobile-Instance-Identity": " 1 "}),
                ("GET", "/view/history", {"X-ORRERY-Mobile-Instance-Identity": "1"}),
                ("POST", "/view/terminal/session", {"X-ORRERY-Mobile-Instance-Identity": "1"}),
                ("POST", "/view/terminal/steer", {"X-ORRERY-Mobile-Instance-Identity": "1"}),
            ):
                body = json.dumps({"ok": True}).encode("utf-8") if method == "POST" else None
                st, _, _ = _mobile_req(port, f"/view/peer-relay/host-b{tail}", method=method, body=body, headers=hdrs)
                assert st == 400, f"mobile_relay peer-relay should reject {method} {tail} with {hdrs}"

            # POST allowlisted terminal & document routes including steer/attachments
            for tail, extra in (
                ("/view/conversation/document", {}),
                ("/view/terminal/targets", {"X-ORRERY-Mobile-Instance-Identity": "1"}),
                ("/view/terminal/preview", {}),
                ("/view/terminal/prepare", {"X-ORRERY-Mobile-Steer": "1"}),
                ("/view/terminal/commit", {"X-ORRERY-Mobile-Steer": "1"}),
                ("/view/terminal/cancel", {}),
                ("/view/terminal/status", {}),
                ("/view/terminal/image", {}),
                ("/view/terminal/file", {}),
                ("/view/terminal/keys", {}),
                ("/view/terminal/interrupt", {}),
                ("/view/terminal/steer", {"X-Orrery-Steer": "1", "X-ORRERY-Mobile-Steer": "1"}),
                ("/view/terminal/approve", {}),
                ("/view/terminal/answer", {}),
                ("/view/terminal/escape", {}),
                ("/view/terminal/session", {}),
            ):
                st, _, raw = _mobile_req(
                    port,
                    f"/view/peer-relay/host-b{tail}",
                    method="POST",
                    body=json.dumps({"ok": True}).encode("utf-8"),
                    headers=extra,
                )
                assert st == 200, f"{tail} failed with {st}"
                data = json.loads(raw.decode("utf-8"))
                assert data["path"] == f"/api/peer-relay/host-b{tail}"
                if "X-Orrery-Steer" in extra:
                    assert data["steer"] == "1"
                    assert data["mobile_steer"] == "1"
                if "X-ORRERY-Mobile-Instance-Identity" in extra:
                    assert data["mobile_instance_identity"] == "1"

            # Origin / owner headers were stripped before hitting loopback server.py
            for _, _, hdrs_sent, _ in recorded:
                assert "origin" not in hdrs_sent
                assert "tailscale-user-login" not in hdrs_sent


def test_mobile_peer_relay_fail_closed_admission_traversal_disallowed_and_gates() -> None:
    upstream_calls = []

    class UpstreamMock(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def _record(self, method):
            upstream_calls.append((method, self.path))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"ok":true}')

        def do_GET(self):
            self._record("GET")

        def do_POST(self):
            self._record("POST")

    with _serving(ThreadingHTTPServer(("127.0.0.1", 0), UpstreamMock)) as upstream_port:
        # 1. Full features enabled: verify traversal, disallowed routes, and origin checks
        cfg = relay.Config(
            "owner@example.test",
            "https://viewer.example.ts.net:9443",
            upstream_port=upstream_port,
            input_enabled=True,
            phone_policy_reviewed=True,
            history_enabled=True,
        )
        with _serving(relay.make_server(cfg, store=_Store(), test_port=0)) as port:
            # Origin / owner admission checks (403)
            assert _mobile_req(port, "/view/peer-relay/host-b/view/history", headers={"Host": "evil.example.ts.net"})[0] == 403
            assert _mobile_req(port, "/view/peer-relay/host-b/view/history", headers={"Tailscale-User-Login": "attacker@example.test"})[0] == 403
            assert _mobile_req(
                port,
                "/view/peer-relay/host-b/view/terminal/targets",
                method="POST",
                body=b"{}",
                headers={"Origin": "https://evil.example.ts.net:9443"},
            )[0] == 403

            # Disallowed / traversal routes fail closed with 404
            bad_routes = [
                ("GET", "/view/peer-relay/host-b/../secret", None),
                ("GET", "/view/peer-relay/host-b/%2e%2e/secret", None),
                ("GET", "/view/peer-relay/host-b/view//history", None),
                ("GET", "/view/peer-relay/host-b/view\\history", None),
                ("GET", "/view/peer-relay/bad..host/view/history", None),
                ("GET", "/view/peer-relay/-bad/view/history", None),
                ("GET", "/view/peer-relay/host-b/view/push", None),
                ("POST", "/view/peer-relay/host-b/view/push/save", b"{}"),
                ("GET", "/view/peer-relay/host-b/view/terminal/session", None),
                ("GET", "/view/peer-relay/host-b/api/agents", None),
                ("POST", "/view/peer-relay/host-b/api/spawn", b"{}"),
                ("GET", "/view/peer-relay/host-b/view/terminal/commit", None),
                ("POST", "/view/peer-relay/host-b/view/history", b"{}"),
                ("POST", "/view/peer-relay/host-b/view/terminal/preview?extra=1", b"{}"),
            ]
            for method, path, body in bad_routes:
                st, _, _ = _mobile_req(port, path, method=method, body=body)
                assert st == 404, f"expected 404 for {method} {path}, got {st}"

            # Oversized POST (> 12 MiB) returns 413 without hitting upstream
            st, _, _ = _mobile_req(
                port,
                "/view/peer-relay/host-b/view/terminal/file",
                method="POST",
                body=b"",
                headers={"Content-Length": str(relay.PEER_RELAY_MAX_POST_BYTES + 1)},
            )
            assert st == 413
            assert upstream_calls == []

        # 2. Gate checks: can_send() False + history_enabled False
        gated_cfg = relay.Config(
            "owner@example.test",
            "https://viewer.example.ts.net:9443",
            upstream_port=upstream_port,
            input_enabled=False,
            phone_policy_reviewed=False,
            history_enabled=False,
        )
        with _serving(relay.make_server(gated_cfg, store=_Store(), can_send=lambda: False, test_port=0)) as port:
            st, _, raw = _mobile_req(port, "/view/peer-relay/host-b/view/terminal")
            assert st == 200 and json.loads(raw.decode("utf-8")) == {"contract": CONTRACT, "enabled": False}
            st, _, _ = _mobile_req(port, "/view/peer-relay/host-b/view/terminal/commit", method="POST", body=b"{}")
            assert st == 405
            st, _, _ = _mobile_req(port, "/view/peer-relay/host-b/view/spawn", method="POST", body=b"{}")
            assert st == 405
            st, _, raw = _mobile_req(port, "/view/peer-relay/host-b/view/history")
            assert st == 200 and json.loads(raw.decode("utf-8"))["enabled"] is False
            st, _, _ = _mobile_req(port, "/view/peer-relay/host-b/view/conversation?name=RemoteWorker")
            assert st == 404
            st, _, _ = _mobile_req(port, "/view/peer-relay/host-b/view/conversation/document", method="POST", body=b"{}")
            assert st == 405
            assert upstream_calls == []

        # 3. Upstream down -> 503 peer_relay_unavailable
        down_cfg = relay.Config(
            "owner@example.test",
            "https://viewer.example.ts.net:9443",
            upstream_port=upstream_port,
            input_enabled=True,
            phone_policy_reviewed=True,
            history_enabled=True,
        )
    # UpstreamMock is now shut down
    with _serving(relay.make_server(down_cfg, store=_Store(), test_port=0)) as port:
        st, _, raw = _mobile_req(port, "/view/peer-relay/host-b/view/conversation?name=RemoteWorker")
        assert st == 503 and json.loads(raw.decode("utf-8")) == {"ok": False, "error": "peer_relay_unavailable"}


def test_peer_relay_route_parity() -> None:
    from agentstack_mail import peer_mail
    from dashboard import server

    # Desktop management routes are not exposed through the phone.
    desktop_get = {"/api/machine-resources"}
    desktop_post = {"/api/machine-resources/browsers/close",
                    "/api/agent-role"}
    for phone, dashboard, mail, desktop in (
        (relay.PEER_RELAY_ALLOWED_GET_PATHS, server._PEER_RELAY_ALLOWED_GET_PATHS,
         peer_mail.RELAY_ALLOWED_GET_PATHS, desktop_get),
        (relay.PEER_RELAY_ALLOWED_POST_PATHS, server._PEER_RELAY_ALLOWED_POST_PATHS,
         peer_mail.RELAY_ALLOWED_POST_PATHS, desktop_post),
    ):
        assert phone.isdisjoint(desktop)
        assert phone | desktop == dashboard
        assert dashboard == mail


@pytest.mark.parametrize("operation", ["image-region", "path"])
def test_phone_image_region_reaches_peer_relay(tmp_path, monkeypatch, operation):
    from test_peer_relay_bridge import _make_bridge_stack, _teardown_bridge_stack

    stack = _make_bridge_stack(tmp_path, monkeypatch)
    try:
        cfg = relay.Config("owner@example.test", "https://viewer.example.ts.net:9443",
                           upstream_port=stack["dash_httpd"].server_port, history_enabled=True,
                           phone_policy_reviewed=True)
        path = "/view/conversation/" + operation
        payload = dict(name="RemoteWorker", path="/work/chart.png")
        if operation == "image-region":
            payload = dict(name="RemoteWorker", ref="a"*32, image_version="b"*64, box=[0, 0, 500, 500])
        with _serving(relay.make_server(cfg, store=_Store(), test_port=0)) as port:
            status, _, raw = _mobile_req(port, "/view/peer-relay/node-b"+path, method="POST",
                                         body=json.dumps(payload).encode())
        assert status == 200, raw
        assert json.loads(raw)["echo"] == payload
        received = stack["recorded"][-1]
        assert (received["method"], received["path"]) == ("POST", path)
    finally:
        _teardown_bridge_stack(stack)


def test_peer_relay_read_allowlists_include_mail_and_edge_routes_only() -> None:
    from dashboard import mobile_relay, server
    package_src = ROOT / "packages" / "agentstack_mail" / "src"
    if str(package_src) not in sys.path:
        sys.path.insert(0, str(package_src))
    from agentstack_mail import peer_mail

    routes = {"/api/edge-messages", "/view/mail", "/view/message"}
    get_sets = (
        mobile_relay.PEER_RELAY_ALLOWED_GET_PATHS,
        server._PEER_RELAY_ALLOWED_GET_PATHS,
        peer_mail.RELAY_ALLOWED_GET_PATHS,
    )
    post_sets = (
        mobile_relay.PEER_RELAY_ALLOWED_POST_PATHS,
        server._PEER_RELAY_ALLOWED_POST_PATHS,
        peer_mail.RELAY_ALLOWED_POST_PATHS,
    )
    for paths in get_sets:
        assert routes <= paths
    for paths in post_sets:
        assert not routes & paths


# ---------------------------------------------------------------------------
# 3. Mobile UI wiring tests (count strip, grouped headers, remote Reader)
# ---------------------------------------------------------------------------


def test_peer_relay_allows_scoped_session_controls_for_remote_exit() -> None:
    """A peer may view and exit its own session through the scoped ticket path.

    The desktop loader posts /view/terminal/session to the peer relay. Every
    proxy layer must pass that one allowlisted tail through; the mobile input
    contract still decides whether the session can be exited.
    """
    from dashboard import mobile_relay, server
    package_src = ROOT / "packages" / "agentstack_mail" / "src"
    if str(package_src) not in sys.path:
        sys.path.insert(0, str(package_src))
    from agentstack_mail import peer_mail

    for paths in (
        mobile_relay.PEER_RELAY_ALLOWED_POST_PATHS,
        server._PEER_RELAY_ALLOWED_POST_PATHS,
        peer_mail.RELAY_ALLOWED_POST_PATHS,
    ):
        assert "/view/terminal/session" in paths


def test_mobile_ui_count_strip_grouped_headers_and_remote_reader_wiring() -> None:
    got = _node(
        """
const fs = require('node:fs');
const vm = require('node:vm');

class ClassList {
  constructor(el) { this.el = el; this.set = new Set(); }
  _sync() { this.el.className = [...this.set].join(' '); }
  add(...xs) { xs.forEach(x => x && this.set.add(x)); this._sync(); }
  remove(...xs) { xs.forEach(x => this.set.delete(x)); this._sync(); }
  toggle(x, f) { const on = f === undefined ? !this.set.has(x) : Boolean(f); if (on) this.set.add(x); else this.set.delete(x); this._sync(); return on; }
  contains(x) { return this.set.has(x); }
}

class El {
  constructor(tag) {
    this.tagName = String(tag).toUpperCase();
    this.tag = this.tagName.toLowerCase();
    this.attrs = {};
    this.transform = {baseVal: {numberOfItems: 0}};
    this.children = [];
    this.parent = null;
    this.dataset = {};
    this.listeners = {};
    this._text = '';
    this._id = '';
    this._hidden = false;
    this.open = false;
    this.disabled = false;
    this.value = '';
    this.title = '';
    this.tabIndex = 0;
    this.clientWidth = 360;
    this.clientHeight = 400;
    this.scrollHeight = 400;
    this.scrollTop = 0;
    this._className = '';
    this.classList = new ClassList(this);
    this.style = {
      map: {},
      setProperty: (k, v) => { this.style.map[k] = String(v); },
      getPropertyValue: k => this.style.map[k] || '',
      removeProperty: k => { delete this.style.map[k]; },
    };
  }
  set className(v) {
    this._className = String(v || '');
    this.classList.set = new Set(this._className.split(/\\s+/).filter(Boolean));
  }
  get className() { return this._className; }
  set id(v) { this._id = String(v); this.attrs.id = this._id; }
  get id() { return this._id; }
  set hidden(v) { this._hidden = Boolean(v); if (this._hidden) this.attrs.hidden = ''; else delete this.attrs.hidden; }
  get hidden() { return this._hidden; }
  set textContent(v) { this._text = String(v == null ? '' : v); if (this.children.length) this.children = []; }
  get textContent() { return this.children.length ? this.children.map(c => c.textContent).join('') : this._text; }
  set innerHTML(_) {}
  get isConnected() { return true; }
  get firstChild() { return this.children[0] || null; }
  get firstElementChild() { return this.children[0] || null; }
  get lastElementChild() { return this.children[this.children.length - 1] || null; }
  get nextSibling() { return this.parent ? this.parent.children[this.parent.children.indexOf(this) + 1] || null : null; }
  get parentElement() { return this.parent; }
  get parentNode() { return this.parent; }
  setAttribute(k, v) {
    this.attrs[k] = String(v);
    if (k === 'id') this._id = String(v);
    if (k === 'class') this.className = v;
  }
  getAttribute(k) { return Object.hasOwn(this.attrs, k) ? this.attrs[k] : null; }
  hasAttribute(k) { return Object.hasOwn(this.attrs, k); }
  removeAttribute(k) { delete this.attrs[k]; }
  toggleAttribute(k, force) { const on = force === undefined ? !this.hasAttribute(k) : Boolean(force); if (on) this.setAttribute(k, ''); else this.removeAttribute(k); return on; }
  appendChild(e) {
    if (e.parent) e.parent.children = e.parent.children.filter(x => x !== e);
    this.children.push(e); e.parent = this; return e;
  }
  append(...xs) { xs.forEach(x => { if (typeof x === 'string') { const t = new El('span'); t.textContent = x; this.appendChild(t); } else if (x) this.appendChild(x); }); }
  prepend(...xs) { xs.slice().reverse().forEach(x => { if (x) this.insertBefore(x, this.children[0] || null); }); }
  before(e) { this.parent.insertBefore(e, this); }
  after(...xs) {
    if (!this.parent) return;
    const i = this.parent.children.indexOf(this);
    xs.forEach((x, n) => { x.parent = this.parent; this.parent.children.splice(i + 1 + n, 0, x); });
  }
  insertBefore(e, ref) {
    if (e.parent) e.parent.children = e.parent.children.filter(x => x !== e);
    const i = this.children.indexOf(ref);
    if (i < 0) return this.appendChild(e);
    this.children.splice(i, 0, e); e.parent = this; return e;
  }
  replaceChildren(...xs) { this.children.forEach(c => { c.parent = null; }); this.children = []; this.append(...xs); }
  replaceWith(e) { if (this.parent) { const i = this.parent.children.indexOf(this); if (i >= 0) { this.parent.children[i] = e; e.parent = this.parent; this.parent = null; } } }
  remove() { if (this.parent) { this.parent.children = this.parent.children.filter(x => x !== this); this.parent = null; } }
  cloneNode(deep = false) {
    const copy = new El(this.tag);
    copy.attrs = {...this.attrs}; copy.dataset = {...this.dataset};
    copy._className = this._className; copy.classList.set = new Set(this.classList.set);
    copy._text = this._text; copy._id = this._id; copy._hidden = this._hidden;
    if (deep) this.children.forEach(c => copy.appendChild(c.cloneNode(true)));
    return copy;
  }
  addEventListener(t, fn) { (this.listeners[t] ||= []).push(fn); }
  removeEventListener() {}
  dispatchEvent(ev) { (this.listeners[ev.type] || []).forEach(fn => fn(ev)); }
  focus() {}
  blur() {}
  click() { if (this.onclick) this.onclick({ stopPropagation() {}, preventDefault() {}, currentTarget: this, target: this }); }
  setSelectionRange() {}
  showModal() { this.open = true; this.setAttribute('open', ''); }
  close() { this.open = false; this.removeAttribute('open'); }
  getBoundingClientRect() { return {left: 0, top: 0, right: 360, bottom: 500, width: 360, height: 500}; }
  contains(el) { if (el === this) return true; return this.children.some(c => c.contains(el)); }
  scrollIntoView() {}
  setPointerCapture() {}
  hasPointerCapture() { return false; }
  matches(sel) { return sel.split(',').some(s=>this._match(s)); }
  _matchSimple(sel) {
    sel = sel.trim();
    if (!sel) return false;
    if (sel.startsWith('#')) return this._id === sel.slice(1);
    if (sel.startsWith('.')) return this.classList.contains(sel.slice(1).split('[')[0]);
    const eq = /^\\[([a-z0-9-]+)=["']?([^"'\\]]+)["']?\\]$/i.exec(sel);
    if (eq) {
      const attr = eq[1];
      if (attr.startsWith('data-')) {
        const camel = attr.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
        return this.dataset[camel] === eq[2] || this.attrs[attr] === eq[2];
      }
      return this.attrs[attr] === eq[2];
    }
    if (sel === '[data-agent-status]') return this.dataset.agentStatus !== undefined;
    if (sel === '[data-mode]') return this.dataset.mode !== undefined;
    if (sel === '[data-view]') return this.dataset.view !== undefined;
    if (sel === '[data-kind]') return this.dataset.kind !== undefined;
    if (sel === '[data-period]') return this.dataset.period !== undefined;
    if (sel === '[data-name]') return this.dataset.name !== undefined;
    return this.tag === sel;
  }
  _match(sel) {
    const chain = sel.trim().split(/\\s+/);
    if (!this._matchSimple(chain[chain.length - 1])) return false;
    let cur = this.parent;
    for (let i = chain.length - 2; i >= 0; i--) {
      while (cur && !cur._matchSimple(chain[i])) cur = cur.parent;
      if (!cur) return false;
      cur = cur.parent;
    }
    return true;
  }
  querySelectorAll(sel) {
    const parts = sel.split(',').map(s => s.trim()), out = [];
    const walk = el => { for (const c of el.children) { if (parts.some(p => c._match(p))) out.push(c); walk(c); } };
    walk(this);
    return out;
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  closest(sel) { let cur = this; while (cur) { if (cur._match(sel)) return cur; cur = cur.parent; } return null; }
}

const root = new El('body');
const makeId = (tag, id, cls = '') => { const e = new El(tag); if (id) e.id = id; if (cls) e.className = cls; root.append(e); return e; };
const header = makeId('header', '');
header.append(makeId('span', ''));
makeId('main', 'mobile-main');
const home = makeId('div', 'phone-home');
for (const id of ['home-notice','orbit-entry','orbit-sentence','entry-time','entry-work','entry-wait',
 'entry-open','orbit-inline','entry-range','entry-done','home-tabs','home-orbit','home-trees',
 'home-activity','home-more','home-shade','home-menu','orbit-controls','orbit-detail','orbit-back',
 'orbit-done','orbit-main','orbit-history','orbit-range','orbit-value','orbit-usage','orbit-focus',
 'orbit-all','orbit-work','orbit-wait','orbit-adjust']) {
  const el = new El('div'); el.id = id; home.append(el);
  if (id === 'orbit-inline') el.append(new El('label'),new El('output'));
  if (id.endsWith('-work') || id.endsWith('-wait')) el.append(new El('b'));
  if (['home-menu','orbit-controls','orbit-detail'].includes(id)) el.hidden = true;
}
for (const key of ['info','theme','computer']) {
  const button = new El('button'); button.dataset.home = key;
  button.append(new El('span'),new El('small')); home.append(button);
}
makeId('div','','graph-period').append(new El('span'));
const graphPanel = makeId('section', 'graph-panel');
const net = makeId('div', 'net');
const gsvg = makeId('svg', 'gsvg');
const graphStatus = makeId('div', '', 'graph-status');
const summary = makeId('div', 'summary');
const countLabel = makeId('span', 'graph-count-label');
const mkStatusGroup = (status, countId, listId) => {
  const det = new El('details'); det.className = 'graph-agent-count'; det.dataset.agentStatus = status;
  const sum = new El('summary'); sum.className = 'graph-count ' + status;
  const b = new El('b'); b.id = countId; sum.append(b);
  const menu = new El('div'); menu.id = listId; menu.className = 'graph-status-agents';
  det.append(sum, menu);
  return det;
};
const workGroup = mkStatusGroup('work', 'working-count', 'graph-working-agents');
const waitGroup = mkStatusGroup('wait', 'waiting-count', 'graph-waiting-agents');
summary.append(countLabel, workGroup, waitGroup);
const obsNotice = makeId('details', 'observation-notice');
const obsSum = new El('summary'); obsNotice.append(obsSum);
['health', 'snapshot-period-note', 'netinfo', 'peer-machines-legend', 'zoom-label', 'observed'].forEach(id => obsNotice.append(makeId('p', '', '').id ? null : (() => { const x = new El('div'); x.id = id; return x; })()));
graphStatus.append(summary, obsNotice);
net.append(gsvg, graphStatus);
graphPanel.append(net);
['graph-search-toggle', 'graph-search', 'agent-search', 'search-clear', 'agent-results', 'graph-reader-status',
 'graph-fullscreen', 'settings-btn', 'settings', 'settings-close', 'nctl-rows', 'nc-reset',
 'time-window', 'period-sheet', 'period-close', 'period-label', 'all-history',
 'attention', 'attention-count', 'activity', 'events', 'mail-older', 'mail-newer', 'mail-page-label', 'mail-page-error', 'mail-cache-note', 'agent-filter',
 'timeline-note', 'snapshot-note', 'activity-notes', 'health-label', 'activity-health',
 'pair-sheet', 'pair-close', 'pair-directions', 'pair-events', 'pair-status', 'pair-newer', 'pair-older', 'pair-page-label', 'pair-title', 'pair-period',
 'message-sheet', 'message-close', 'message-route', 'message-status', 'message-subject', 'message-body', 'message-title',
 'terminal-sheet'].forEach(id => {
   const el = makeId(id.endsWith('-sheet') ? 'dialog' : 'div', id);
   if (id === 'attention-count') el.append(new El('b'), (() => { const s = new El('span'); s.className = 'sr-only'; return s; })());
   if (id === 'observation-notice' || id === 'activity-notes') el.append(new El('summary'));
   if (id === 'graph-fullscreen') { const u = new El('use'); el.append(u); }
 });
const pairDirections = root.querySelector('#pair-directions');
['both', 'forward', 'reverse'].forEach(direction => {
  const button = new El('button'); button.dataset.direction = direction;
  button.setAttribute('aria-pressed', direction === 'both' ? 'true' : 'false');
  pairDirections.append(button);
});
const sidebarHead = makeId('div', '', 'sidebar-head');
makeId('aside', '', 'mobile-sidebar').append(sidebarHead);
const activityHead = makeId('div', '', 'activity-head');
root.querySelector('#activity').append(activityHead);
['focus', 'all'].forEach(m => { const b = new El('button'); b.dataset.mode = m; root.append(b); });
['activity', 'graph'].forEach(v => { const b = new El('button'); b.dataset.view = v; root.append(b); });
['all', 'mail', 'state'].forEach(k => { const b = new El('button'); b.dataset.kind = k; root.append(b); });
const pb = new El('button'); pb.dataset.period = ''; pb.append(new El('span')); root.append(pb);

let peerSnapPayload = {
  configured: true,
  machines: [
    {id: 'm-a', name: 'host-a', slug: 'host-a', glyph: '◆', glyph_id: 'diamond', color: '#f2b65a', tone_token: 'local', isLocal: true, shareable: true},
    {id: 'm-b', name: 'host-b', slug: 'host-b', glyph: '🚀', glyph_id: 'emoji', emoji: '🚀', color: '#68b6d6', tone_token: 'peer-a', isLocal: false, shareable: true},
  ],
  agents: [
    {name: 'RemoteBeta', qualified_name: 'RemoteBeta@host-b', machine_id: 'm-b', machine_slug: 'host-b', isLocal: false, shareable: true, running: true, act_state: 'work', provider: 'anthropic', model: 'claude-4'},
    {name: 'RemoteGamma', qualified_name: 'RemoteGamma@host-b', machine_id: 'm-b', machine_slug: 'host-b', isLocal: false, shareable: true, running: true, act_state: 'wait', provider: 'openai'},
  ],
  messages: [],
};
let localSnapPayload = {
  schema: 1,
  window: 'day',
  observed_at: 1700000000,
  period: {seconds: 86400, activity_unknown: 0},
  sources: {
    agents: {status: 'available', observed_at: 1700000000, age_seconds: 1},
    graph: {status: 'available', observed_at: 1700000000, age_seconds: 1},
    mail: {status: 'available', observed_at: 1700000000, age_seconds: 1},
  },
  agents: [
    {name: 'LocalAlpha', running: true, act_state: 'work', state: 'run', provider: 'anthropic', mail_instance_id: 'a'.repeat(32), mail_agent_id: 1},
    {name: 'LocalWaiter', running: true, act_state: 'ask', state: 'run', provider: 'google', mail_instance_id: 'a'.repeat(32), mail_agent_id: 2},
  ],
  graph: {edges: [
    {source: 'RemoteBeta@host-b', target: 'RemoteGamma@host-b', kind: 'to', count: 2},
    {source: 'LocalAlpha', target: 'RemoteBeta@host-b', kind: 'to', count: 1},
  ], spawn: [], degraded: false, unrepresented_edges: 0},
  timeline: {scope: 'day', mail: [], states: [
    {key: 'state-1', name: 'LocalAlpha', from: 'work', to: 'wait', observed_at: 1700000250, event_at: null, mail_instance_id: 'a'.repeat(32), mail_agent_id: 1},
    {key: 'state-2', name: 'LocalWaiter', from: 'wait', to: 'finished', observed_at: 1700000050, event_at: null, mail_instance_id: 'a'.repeat(32), mail_agent_id: 2},
  ], edges_truncated: false, events_truncated: false, states_truncated: false, next_cursor: null},
};

let peerOffline = false;
let shadowNext = null;
let nowMs = 100000;
const remoteMailEvent = {key: 'a'.repeat(32), source: 'RemoteBeta', target: 'RemoteGamma', kind: 'to', event_at: 1700000000};
const localMailEvent = {key: 'b'.repeat(32), source: 'RemoteBeta@host-b', target: 'LocalAlpha', kind: 'to', event_at: 1700000200};
const mixedRemoteEvent = {key: 'c'.repeat(32), source: 'LocalAlpha@host-a', target: 'RemoteBeta', kind: 'to', event_at: 1700000100};
const activityLocalEvent = {key: 'd'.repeat(32), source: 'RemoteBeta@host-b', target: 'LocalAlpha', kind: 'to', event_at: 1700000300};
const activityRemoteEvent = {key: 'e'.repeat(32), source: 'LocalAlpha@host-a', target: 'RemoteBeta', kind: 'to', event_at: 1700000200};
const activityRemoteInternal = {key: 'f'.repeat(32), source: 'RemoteBeta', target: 'RemoteGamma', kind: 'to', event_at: 1700000100};
const activityRemoteStates = [
  {key: 'state-1', name: 'RemoteBeta', from: 'wait', to: 'work', observed_at: 1700000350, event_at: null},
  {key: 'state-2', name: 'RemoteGamma', from: 'work', to: 'finished', observed_at: 1700000150, event_at: null},
];
const fetchedUrls = [];
const sandbox = {
  window: null,
  globalThis: null,
  Date: class extends Date { static now() { return nowMs; } },
  document: {
    hidden: false,
    body: root,
    documentElement: new El('html'),
    activeElement: null,
    querySelector: s => root.querySelector(s),
    querySelectorAll: s => root.querySelectorAll(s),
    getElementById: id => root.querySelector('#' + id),
    createElement: t => new El(t),
    createElementNS: (_, t) => new El(t),
    addEventListener: () => {},
    dispatchEvent: () => {},
  },
  location: {pathname: '/', search: '', hash: '', href: 'https://viewer.example.ts.net/'},
  history: {state: null, scrollRestoration: 'auto', pushState: () => {}, replaceState: () => {}, back: () => {}},
  navigator: {},
  innerWidth: 390,
  innerHeight: 844,
  scrollX: 0,
  scrollY: 0,
  scrollTo: () => {},
  matchMedia: () => ({matches: false, addEventListener: () => {}}),
  ResizeObserver: class { observe() {} disconnect() {} },
  MutationObserver: class { observe() {} disconnect() {} },
  AbortController: AbortController,
  TextEncoder: TextEncoder,
  addEventListener: () => {},
  removeEventListener: () => {},
  localStorage: {getItem: () => null, setItem: () => {}},
  sessionStorage: {getItem: () => null, setItem: () => {}, removeItem: () => {}},
  getComputedStyle: () => ({overflowX: 'visible', lineHeight: '20', paddingTop: '0', paddingBottom: '0', scrollPaddingTop: '0'}),
  structuredClone: v => JSON.parse(JSON.stringify(v)),
  Event: class { constructor(t) { this.type = t; } },
  queueMicrotask,
  URLSearchParams: URLSearchParams,
  performance: {now: () => 1000},
  requestAnimationFrame: () => 0,
  cancelAnimationFrame: () => {},
  setTimeout: (fn, ms) => { return 0; },
  clearTimeout: () => {},
  setInterval: () => 0,
  clearInterval: () => {},
  fetch: async (url, opts) => {
    fetchedUrls.push({url, method: (opts && opts.method) || 'GET', body: opts && opts.body ? JSON.parse(opts.body) : null});
    const okJson = (obj, status = 200) => ({ok: status >= 200 && status < 300, status, json: async () => obj, text: async () => JSON.stringify(obj)});
    if (url.startsWith('/view/snapshot')) return okJson(localSnapPayload);
    if (url.includes('shadow=1')) {
      if (url.startsWith('/view/peer-relay/') && peerOffline) return okJson({ok: false, error: 'peer_relay_unavailable'}, 503);
      if (url.startsWith('/view/mail?')) {
        return okJson({window: 'day', events: [activityLocalEvent], next_cursor: shadowNext});
      }
      const hasCursor = new URL(url, 'https://x').searchParams.has('cursor');
      return okJson({
        window: 'day',
        events: [activityRemoteEvent, activityRemoteInternal],
        next_cursor: shadowNext,
        ...(hasCursor ? {} : {states: activityRemoteStates, states_truncated: false}),
      });
    }
    if (url.startsWith('/view/mail?') && url.includes('a=RemoteBeta%40host-b')) {
      return okJson({window: 'day', direction: 'forward', events: [localMailEvent], next_cursor: null});
    }
    if (url.startsWith('/view/message?')) {
      return okJson({event: localMailEvent, subject: 'Local subject', body: 'Local body',
                     subject_truncated: false, body_truncated: false});
    }
    if (url === '/view/peer-snapshot') return okJson(peerSnapPayload);
    if (url === '/view/history') return okJson({enabled: true, page_events: 40});
    if (url === '/view/terminal') return okJson({contract: 'orrery-mobile-pane-v1', api: 31, supported: 'legacy-managed-pane', enabled: true, ack: 'tmux-command-accepted', epoch: 'b'.repeat(32), steer: true});
    if (url.startsWith('/view/peer-relay/host-b/')) {
      if (peerOffline) return okJson({ok: false, error: 'peer_relay_unavailable'}, 503);
      if (url === '/view/peer-relay/host-b/view/terminal') {
        return okJson({contract: 'orrery-mobile-pane-v1', api: 31, supported: 'legacy-managed-pane', enabled: true, ack: 'tmux-command-accepted', epoch: 'c'.repeat(32), steer: true});
      }
      if (url === '/view/peer-relay/host-b/view/terminal/targets') {
        return okJson({contract: 'orrery-mobile-pane-v1', epoch: 'c'.repeat(32), targets: [{name: 'RemoteBeta', pane_label: 'Main', choice: 'd'.repeat(64), mail_instance_id: 'e'.repeat(32), mail_agent_id: 9}], truncated: false});
      }
      if (url === '/view/peer-relay/host-b/view/terminal/preview') {
        return okJson({contract: 'orrery-mobile-pane-v1', epoch: 'c'.repeat(32), target: {name: 'RemoteBeta', pane_label: 'Main', choice: 'd'.repeat(64), revision: 'f'.repeat(64), mail_instance_id: 'e'.repeat(32), mail_agent_id: 9}, text: 'remote pane ok', truncated: false, controls_removed: false, observed_at: 1700000000, max_lines: 200, max_bytes: 16384});
      }
      if (url.startsWith('/view/peer-relay/host-b/view/conversation?')) {
        return okJson({ok: true, agent: 'RemoteBeta', provider: 'claude', events: [], older: null, omitted: false, limited: false, tail_only: false});
      }
      if (url.startsWith('/view/peer-relay/host-b/view/mail?')) {
        const mixed = new URL(url, 'https://x').searchParams.get('a') === 'LocalAlpha@host-a';
        return okJson({window: 'day', direction: mixed ? 'forward' : 'both',
                       events: [mixed ? mixedRemoteEvent : remoteMailEvent], next_cursor: null});
      }
      if (url.startsWith('/view/peer-relay/host-b/view/message?')) {
        const mixed = new URL(url, 'https://x').searchParams.get('event') === 'c'.repeat(32);
        return okJson({event: mixed ? mixedRemoteEvent : remoteMailEvent, subject: 'Remote subject', body: 'Remote body',
                       subject_truncated: false, body_truncated: false});
      }
      return okJson({ok: true});
    }
    return okJson({ok: false}, 404);
  },
  console,
  Object, Array, Map, Set, String, Number, Boolean, Math, JSON, Error, RegExp, Promise, WeakMap,
};
sandbox.document.documentElement.dataset.demoSync = 'ready';
sandbox.window = sandbox;
sandbox.globalThis = sandbox;
sandbox.window.OrreryMobileComets = { MailComets: class { update() {} raise() {} placeCaptions() {} pause() {} } };
sandbox.window.OrreryMobileSteps = { mount: () => ({ sync: () => new Set(), activity: () => false, needsSync: () => false, closeDetails: () => {}, reset: () => {} }) };

vm.createContext(sandbox);
for (const file of [
  'dashboard/network_core.js',
  'dashboard/local_model_makers.js',
  'dashboard/network_node.js',
  'dashboard/mobile/network_view.js',
  'dashboard/mobile/conversation_steps.js',
  'dashboard/mobile/conversation.js',
  'dashboard/mobile/mobile.js',
]) {
  vm.runInContext(fs.readFileSync(file, 'utf8'), sandbox, {filename: file});
}

(async () => {
  for (let i = 0; i < 15; i++) await Promise.resolve();
  const multiCounts = {
    working: root.querySelector('#working-count').textContent,
    waiting: root.querySelector('#waiting-count').textContent,
    workHeaders: root.querySelectorAll('#graph-working-agents .graph-status-machine').map(h => ({
      text: h.textContent,
      name: h.querySelector('.machine-badge-name')?.textContent,
      color: h.querySelector('.machine-badge')?.style.getPropertyValue('--machine-color'),
      emoji: h.querySelector('.machine-badge-emoji')?.textContent || null,
      glyphId: h.querySelector('.machine-badge')?.dataset.glyphId || null,
      count: h.querySelector('.graph-status-machine-count')?.textContent,
    })),
    waitHeaders: root.querySelectorAll('#graph-waiting-agents .graph-status-machine').map(h => ({
      name: h.querySelector('.machine-badge-name')?.textContent,
      color: h.querySelector('.machine-badge')?.style.getPropertyValue('--machine-color'),
      count: h.querySelector('.graph-status-machine-count')?.textContent,
    })),
    workButtons: root.querySelectorAll('#graph-working-agents .graph-status-agent').map(b => b.dataset.name),
    waitButtons: root.querySelectorAll('#graph-waiting-agents .graph-status-agent').map(b => b.dataset.name),
  };

  const urlsBeforeActivity = fetchedUrls.length;
  root.querySelectorAll('[data-view]').find(b => b.dataset.view === 'activity').click();
  for (let i = 0; i < 30; i++) await Promise.resolve();
  const activityFetches = fetchedUrls.slice(urlsBeforeActivity).map(x => x.url);
  const allEventArticles = root.querySelectorAll('#events .event');
  const orderedKinds = allEventArticles.map(art => {
    const mailBtn = art.querySelector('.mail-route');
    if (mailBtn) return {kind: 'mail', event: mailBtn.dataset.event};
    const st = art.querySelector('.status-line');
    return {
      kind: 'state',
      name: st?.querySelector('.name')?.textContent || '',
      agentName: sandbox.OrreryPeople.target(st) || '',
      color: st?.querySelector('.name')?.style.getPropertyValue('color') || '',
      nameTitle: st?.querySelector('.name')?.title || '',
      nameAria: st?.querySelector('.name')?.getAttribute('aria-label') || '',
      rowTitle: st?.title || '',
      status: st?.querySelector('.event-state')?.title || '',
    };
  });
  // State-only filter includes both machines' state changes in descending time order
  root.querySelectorAll('[data-kind]').find(b => b.dataset.kind === 'state').click();
  const stateFilterNames = root.querySelectorAll('#events .status-line .name').map(n => n.textContent);
  root.querySelectorAll('[data-kind]').find(b => b.dataset.kind === 'all').click();
  const activity = {
    rows: root.querySelectorAll('#events .mail-route').length,
    stateRows: root.querySelectorAll('#events .status-line').length,
    totalEvents: allEventArticles.length,
    orderedKinds,
    stateFilterNames,
    activityFetches,
    labels: root.querySelectorAll('#events .mail-route').map(r => r.textContent),
    colors: root.querySelectorAll('#events .mail-route .person .name').map(n => n.style.getPropertyValue('color')),
    titles: root.querySelectorAll('#events .mail-route .person').map(p => [p.title, p.getAttribute('aria-label')]),
    routeTitles: root.querySelectorAll('#events .mail-route').map(r => r.title),
    pageLabel: root.querySelector('#mail-page-label').textContent,
    localUrl: fetchedUrls.map(x => x.url).filter(u => u.startsWith('/view/mail?') && u.includes('shadow=1')).at(-1),
    remoteUrl: fetchedUrls.map(x => x.url).filter(u => u.startsWith('/view/peer-relay/host-b/view/mail?') && u.includes('shadow=1')).at(-1),
  };

  // A row merged from the other machine keeps its relay for the body request.
  root.querySelectorAll('#events .mail-route')[1].click();
  for (let i = 0; i < 30; i++) await Promise.resolve();
  const activityMessage = {
    open: root.querySelector('#message-sheet').open,
    url: fetchedUrls.map(x => x.url).filter(u => u.includes('/view/message?')).at(-1),
  };
  root.querySelector('#message-close').click();
  for (let i = 0; i < 10; i++) await Promise.resolve();

  // Click RemoteBeta in the working popover
  const remoteBtn = root.querySelectorAll('#graph-working-agents .graph-status-agent').find(b => b.dataset.name === 'RemoteBeta@host-b');
  remoteBtn.click();
  for (let i = 0; i < 20; i++) await Promise.resolve();
  const sheet = root.querySelector('#terminal-sheet');
  const readerHeader = {
    open: sheet.open,
    title: sheet.querySelector('#terminal-title')?.textContent,
    badge: sheet.querySelector('.reader-machine-badge')?.textContent,
    badgeColor: sheet.querySelector('.reader-machine-badge')?.style.getPropertyValue('--machine-color'),
    portraitSrc: sheet.querySelector('.reader-person img')?.src,
  };
  sandbox.window.OrreryMobileTerminal.close();
  for (let i = 0; i < 10; i++) await Promise.resolve();

  // Also test clicking a remote node in Network map ('all' mode -> activateNode -> onOpen)
  const allModeBtn = root.querySelectorAll('[data-mode]').find(b => b.dataset.mode === 'all');
  allModeBtn.click();
  const remoteNodeEl = root.querySelectorAll('#gsvg .node').find(n => n.dataset.name === 'RemoteGamma@host-b');
  if (remoteNodeEl) {
    // Trigger NetworkView node activation via search result or keyboard Enter on the SVG node
    remoteNodeEl.dispatchEvent({type: 'keydown', key: 'Enter', preventDefault: () => {}});
  }
  for (let i = 0; i < 20; i++) await Promise.resolve();
  const mapClickReader = {
    open: sheet.open,
    title: sheet.querySelector('#terminal-title')?.textContent,
    badge: sheet.querySelector('.reader-machine-badge')?.textContent,
  };
  sandbox.window.OrreryMobileTerminal.close();
  for (let i = 0; i < 10; i++) await Promise.resolve();

  const clickEdge = (s, t) => {
    const edge = root.querySelectorAll('#gsvg .edge-hit').find(e => e.dataset.s === s && e.dataset.t === t);
    edge.dispatchEvent({type: 'click', currentTarget: edge, preventDefault: () => {}, stopPropagation: () => {}});
  };

  // Two agents on the same other machine: the pair asks that machine's reader
  // with unqualified names, and a row opens the body through the same relay.
  clickEdge('RemoteBeta@host-b', 'RemoteGamma@host-b');
  for (let i = 0; i < 30; i++) await Promise.resolve();
  const remotePair = {
    open: root.querySelector('#pair-sheet').open,
    title: root.querySelector('#pair-title').textContent,
    rows: root.querySelectorAll('#pair-events .mail-route').length,
    url: fetchedUrls.map(x => x.url).filter(u => u.startsWith('/view/peer-relay/host-b/view/mail?')).at(-1),
  };
  root.querySelector('#pair-events .mail-route').click();
  for (let i = 0; i < 30; i++) await Promise.resolve();
  const remotePairMessage = {
    open: root.querySelector('#message-sheet').open,
    subject: root.querySelector('#message-subject').textContent,
    body: root.querySelector('#message-body').textContent,
    url: fetchedUrls.map(x => x.url).filter(u => u.startsWith('/view/peer-relay/host-b/view/message?')).at(-1),
  };
  root.querySelector('#message-close').click();
  root.querySelector('#pair-close').click();
  for (let i = 0; i < 10; i++) await Promise.resolve();

  // One local and one remote agent: each machine stores only what it
  // received, so the sheet asks both readers and merges their rows in time
  // order. Each row keeps the reader it came from for the body request.
  clickEdge('LocalAlpha', 'RemoteBeta@host-b');
  for (let i = 0; i < 30; i++) await Promise.resolve();
  const mixedPair = {
    open: root.querySelector('#pair-sheet').open,
    title: root.querySelector('#pair-title').textContent,
    rows: root.querySelectorAll('#pair-events .mail-route').length,
    status: root.querySelector('#pair-status').textContent,
    localUrl: fetchedUrls.map(x => x.url).filter(u => u.startsWith('/view/mail?')).at(-1),
    remoteUrl: fetchedUrls.map(x => x.url).filter(u => u.startsWith('/view/peer-relay/host-b/view/mail?')).at(-1),
    labels: root.querySelectorAll('#pair-events .mail-route').map(r => r.textContent),
  };
  root.querySelectorAll('#pair-events .mail-route')[1].click();
  for (let i = 0; i < 30; i++) await Promise.resolve();
  const mixedPairMessage = {
    open: root.querySelector('#message-sheet').open,
    route: root.querySelector('#message-route').textContent,
    subject: root.querySelector('#message-subject').textContent,
    body: root.querySelector('#message-body').textContent,
    url: fetchedUrls.map(x => x.url).filter(u => u.startsWith('/view/peer-relay/host-b/view/message?') || u.startsWith('/view/message?')).at(-1),
  };
  root.querySelector('#message-close').click();
  root.querySelector('#pair-close').click();
  for (let i = 0; i < 10; i++) await Promise.resolve();

  // Older stays open while the period is unchanged: a periodic latest refresh
  // must not rebuild the list, and Newer restores the previous page.
  nowMs += 10000;
  shadowNext = 'page-1';
  const activityTab = root.querySelectorAll('[data-view]').find(b => b.dataset.view === 'activity');
  activityTab.click();
  for (let i = 0; i < 30; i++) await Promise.resolve();
  root.querySelector('#mail-older').click();
  for (let i = 0; i < 30; i++) await Promise.resolve();
  const olderLabel = root.querySelector('#mail-page-label').textContent;
  const olderStateRows = root.querySelectorAll('#events .status-line').length;
  const olderNewerEnabled = !root.querySelector('#mail-newer').disabled;
  nowMs += 10000;
  activityTab.click();
  for (let i = 0; i < 30; i++) await Promise.resolve();
  const latestWhileOlder = root.querySelector('#mail-page-label').textContent;
  root.querySelector('#mail-newer').click();
  for (let i = 0; i < 30; i++) await Promise.resolve();
  const backToLatest = root.querySelector('#mail-page-label').textContent;
  const backToLatestStateRows = root.querySelectorAll('#events .status-line').length;
  const shadowReads = fetchedUrls.filter(x => x.url.includes('shadow=1')).length;
  nowMs += 10000;
  activityTab.click();
  for (let i = 0; i < 30; i++) await Promise.resolve();
  const mailPaging = {olderLabel, olderStateRows, olderNewerEnabled, latestWhileOlder, backToLatest, backToLatestStateRows,
    refreshedAfterNewer: fetchedUrls.filter(x => x.url.includes('shadow=1')).length > shadowReads};

  // Offline peer (503) omits remote Mail and state changes while retaining local ones
  nowMs += 10000;
  peerOffline = true;
  await sandbox.window.OrreryMobileAgents.refresh();
  for (let i = 0; i < 20; i++) await Promise.resolve();
  const activityOffline = {
    note: root.querySelector('#events .empty')?.textContent || '',
    rows: root.querySelectorAll('#events .mail-route').length,
    stateRows: root.querySelectorAll('#events .status-line').length,
    stateNames: root.querySelectorAll('#events .status-line .name').map(n => n.textContent),
  };
  remoteBtn.click();
  for (let i = 0; i < 20; i++) await Promise.resolve();
  const offlineMsg = sheet.querySelector('.terminal-message')?.textContent || '';
  const offlineConvStatus = sheet.querySelector('.conversation-status')?.textContent || '';
  sandbox.window.OrreryMobileTerminal.close();
  for (let i = 0; i < 10; i++) await Promise.resolve();

  // Single-machine mode keeps flat list without machine headers
  nowMs += 10000;
  peerSnapPayload = {configured: false, machines: [], agents: [], messages: []};
  sandbox.window.OrreryMobileAgents.refresh();
  for (let i = 0; i < 20; i++) await Promise.resolve();
  // Confirm local agent Reader still opens cleanly after offline peer
  const localBtn = root.querySelectorAll('#graph-working-agents .graph-status-agent').find(b => b.dataset.name === 'LocalAlpha');
  localBtn.click();
  for (let i = 0; i < 20; i++) await Promise.resolve();
  const localAfterOffline = {
    open: sheet.open,
    title: sheet.querySelector('#terminal-title')?.textContent,
    hasBadge: Boolean(sheet.querySelector('.reader-machine-badge')),
  };
  sandbox.window.OrreryMobileTerminal.close();
  for (let i = 0; i < 10; i++) await Promise.resolve();
  const singleCounts = {
    working: root.querySelector('#working-count').textContent,
    waiting: root.querySelector('#waiting-count').textContent,
    workHeaders: root.querySelectorAll('#graph-working-agents .graph-status-machine').length,
    waitHeaders: root.querySelectorAll('#graph-waiting-agents .graph-status-machine').length,
    workButtons: root.querySelectorAll('#graph-working-agents .graph-status-agent').map(b => b.dataset.name),
    waitButtons: root.querySelectorAll('#graph-waiting-agents .graph-status-agent').map(b => b.dataset.name),
  };

  console.log(JSON.stringify({multiCounts, activity, activityMessage, activityOffline, readerHeader, mapClickReader, remotePair, remotePairMessage, mixedPair, mixedPairMessage, offlineMsg, offlineConvStatus, localAfterOffline, singleCounts, mailPaging, fetchedUrls}));
})();
"""
    )

    mc = got["multiCounts"]
    assert mc["working"] == "2" and mc["waiting"] == "2"
    assert mc["workHeaders"] == [
        {"text": "host-a1", "name": "host-a", "color": "#f2b65a", "emoji": None, "glyphId": "diamond", "count": "1"},
        {"text": "🚀host-b1", "name": "host-b", "color": "#68b6d6", "emoji": "🚀", "glyphId": "emoji", "count": "1"},
    ]
    assert mc["waitHeaders"] == [
        {"name": "host-a", "color": "#f2b65a", "count": "1"},
        {"name": "host-b", "color": "#68b6d6", "count": "1"},
    ]
    assert mc["workButtons"] == ["LocalAlpha", "RemoteBeta@host-b"]
    assert mc["waitButtons"] == ["LocalWaiter", "RemoteGamma@host-b"]

    act = got["activity"]
    assert act["rows"] == 3 and act["stateRows"] == 4 and act["totalEvents"] == 7
    assert act["pageLabel"] == "Latest activity · all machines"
    assert act["localUrl"] == "/view/mail?window=day&shadow=1"
    assert act["remoteUrl"] == "/view/peer-relay/host-b/view/mail?window=day&shadow=1"
    # Piggybacks on the existing /view/mail?shadow=1 requests with zero extra state polling.
    assert sorted(act["activityFetches"]) == [
        "/view/mail?window=day&shadow=1",
        "/view/peer-relay/host-b/view/mail?window=day&shadow=1",
    ]
    # All 7 events (2 machines' state changes + Mail) are interleaved in strict time order.
    assert act["orderedKinds"] == [
        {
            "kind": "state",
            "name": "RemoteBeta",
            "agentName": "RemoteBeta@host-b",
            "color": "#68b6d6",
            "nameTitle": "RemoteBeta · host-b",
            "nameAria": "RemoteBeta (host-b)",
            "rowTitle": "RemoteBeta · host-b · Started working",
            "status": "Started working",
        },
        {"kind": "mail", "event": "d" * 32},
        {
            "kind": "state",
            "name": "LocalAlpha",
            "agentName": "LocalAlpha",
            "color": "#f2b65a",
            "nameTitle": "LocalAlpha · host-a",
            "nameAria": "LocalAlpha (host-a)",
            "rowTitle": "LocalAlpha · host-a · Now waiting",
            "status": "Now waiting",
        },
        {"kind": "mail", "event": "e" * 32},
        {
            "kind": "state",
            "name": "RemoteGamma",
            "agentName": "RemoteGamma@host-b",
            "color": "#68b6d6",
            "nameTitle": "RemoteGamma · host-b",
            "nameAria": "RemoteGamma (host-b)",
            "rowTitle": "RemoteGamma · host-b · Finished",
            "status": "Finished",
        },
        {"kind": "mail", "event": "f" * 32},
        {
            "kind": "state",
            "name": "LocalWaiter",
            "agentName": "LocalWaiter",
            "color": "#f2b65a",
            "nameTitle": "LocalWaiter · host-a",
            "nameAria": "LocalWaiter (host-a)",
            "rowTitle": "LocalWaiter · host-a · Finished",
            "status": "Finished",
        },
    ]
    assert act["stateFilterNames"] == ["RemoteBeta", "LocalAlpha", "RemoteGamma", "LocalWaiter"]
    assert "RemoteBeta" in act["labels"][0] and "LocalAlpha" in act["labels"][0]
    assert "@" not in act["labels"][0]
    assert "LocalAlpha" in act["labels"][1] and "RemoteBeta" in act["labels"][1]
    assert "@" not in act["labels"][1]
    assert "RemoteBeta" in act["labels"][2] and "RemoteGamma" in act["labels"][2]
    assert act["colors"] == ["#68b6d6", "#f2b65a", "#f2b65a", "#68b6d6", "#68b6d6", "#68b6d6"]
    assert act["titles"][0] == ["RemoteBeta · host-b", "RemoteBeta (host-b)"]
    assert act["titles"][1] == ["LocalAlpha · host-a", "LocalAlpha (host-a)"]
    assert act["titles"][2] == ["LocalAlpha · host-a", "LocalAlpha (host-a)"]
    assert act["titles"][3] == ["RemoteBeta · host-b", "RemoteBeta (host-b)"]
    assert act["titles"][4] == ["RemoteBeta · host-b", "RemoteBeta (host-b)"]
    assert act["titles"][5] == ["RemoteGamma · host-b", "RemoteGamma (host-b)"]
    assert all("host-b" in t for t in act["routeTitles"][:1])
    am = got["activityMessage"]
    assert am["open"] is True
    assert am["url"] == "/view/peer-relay/host-b/view/message?window=day&event=" + "e" * 32
    off = got["activityOffline"]
    assert off["rows"] == 1
    assert off["stateRows"] == 2
    assert off["stateNames"] == ["LocalAlpha", "LocalWaiter"]
    assert "Other machine unavailable" in off["note"] and "host-b" in off["note"]

    rh = got["readerHeader"]
    assert rh["open"] is True
    assert rh["title"] == "RemoteBeta"
    assert "host-b" in rh["badge"] and rh["badgeColor"] == "#68b6d6"
    assert rh["portraitSrc"] == "/view/peer-relay/host-b/view/portrait?window=day&name=RemoteBeta"

    mc_reader = got["mapClickReader"]
    assert mc_reader["open"] is True
    assert mc_reader["title"] == "RemoteGamma"
    assert "host-b" in mc_reader["badge"]

    urls = [u["url"] for u in got["fetchedUrls"]]
    assert "/view/peer-relay/host-b/view/conversation?name=RemoteBeta" in urls
    assert "/view/peer-relay/host-b/view/conversation?name=RemoteGamma" in urls
    assert "/view/peer-relay/host-b/view/terminal" in urls
    assert "/view/peer-relay/host-b/view/terminal/targets" in urls
    assert "/view/peer-relay/host-b/view/terminal/preview" in urls

    rp = got["remotePair"]
    assert rp["open"] is True and rp["rows"] == 1
    assert rp["title"] == "RemoteBeta@host-b ↔ RemoteGamma@host-b"
    assert rp["url"] == (
        "/view/peer-relay/host-b/view/mail?window=day&a=RemoteBeta&b=RemoteGamma&direction=both"
    )
    rpm = got["remotePairMessage"]
    assert rpm["open"] is True
    assert rpm["subject"] == "Remote subject" and rpm["body"] == "Remote body"
    assert rpm["url"] == (
        "/view/peer-relay/host-b/view/message?window=day&event=" + "a" * 32
    )
    mp = got["mixedPair"]
    assert mp["open"] is True and mp["rows"] == 2
    assert mp["title"] == "LocalAlpha ↔ RemoteBeta@host-b"
    assert mp["status"] == "End of matching Mail metadata."
    assert mp["localUrl"] == (
        "/view/mail?window=day&a=RemoteBeta%40host-b&b=LocalAlpha&direction=forward"
    )
    assert mp["remoteUrl"] == (
        "/view/peer-relay/host-b/view/mail?window=day&a=LocalAlpha%40host-a&b=RemoteBeta&direction=forward"
    )
    assert "RemoteBeta@host-b" in mp["labels"][0] and "LocalAlpha" in mp["labels"][0]
    assert mp["labels"][1].startswith("LocalAlphaRemoteBeta@host-b")
    mpm = got["mixedPairMessage"]
    assert mpm["open"] is True
    assert mpm["route"].startswith("LocalAlpha → RemoteBeta@host-b")
    assert mpm["subject"] == "Remote subject" and mpm["body"] == "Remote body"
    assert mpm["url"] == (
        "/view/peer-relay/host-b/view/message?window=day&event=" + "c" * 32
    )

    assert "offline or unreachable" in got["offlineMsg"].lower()
    assert "offline or unreachable" in got["offlineConvStatus"].lower()

    assert got["localAfterOffline"] == {"open": True, "title": "LocalAlpha", "hasBadge": False}

    sc = got["singleCounts"]
    assert sc["working"] == "1" and sc["waiting"] == "1"
    assert sc["workHeaders"] == 0 and sc["waitHeaders"] == 0
    assert sc["workButtons"] == ["LocalAlpha"]
    assert sc["waitButtons"] == ["LocalWaiter"]

    pg = got["mailPaging"]
    assert pg["olderLabel"] == "Older Mail · all machines"
    assert pg["olderStateRows"] == 0
    assert pg["olderNewerEnabled"] is True
    assert pg["latestWhileOlder"] == "Older Mail · all machines"
    assert pg["backToLatest"] == "Latest activity · all machines"
    assert pg["backToLatestStateRows"] == 4
    assert pg["refreshedAfterNewer"] is True


def test_mobile_css_resets_machine_badge_svg_inside_net_popover() -> None:
    css = (ROOT / "dashboard" / "mobile" / "mobile.css").read_text(encoding="utf-8")
    match = re.search(
        r"#net\s+\.machine-badge\s+svg\s*,\s*#net\s+\.graph-status-machine\s+svg\s*\{([^}]*)\}",
        css,
    )
    assert match is not None, "Expected #net .machine-badge svg, #net .graph-status-machine svg reset rule"
    body = match.group(1)
    assert re.search(r"position\s*:\s*static\b", body)
    assert re.search(r"inset\s*:\s*auto\b", body)
    w_match = re.search(r"width\s*:\s*(\d+(?:\.\d+)?)px\b", body)
    h_match = re.search(r"height\s*:\s*(\d+(?:\.\d+)?)px\b", body)
    assert w_match and float(w_match.group(1)) <= 14
    assert h_match and float(h_match.group(1)) <= 14


def test_mixed_pair_forward_follows_which_end_is_local() -> None:
    got = _node(r"""
const fs = require('fs');
const src = fs.readFileSync('dashboard/mobile/mobile.js', 'utf8');
const fn = src.match(/function mixedSources\(context\)\{[\s\S]*?\n\}/)[0];
eval(fn);
const mixed = {localName: 'LocalAlpha', remoteBase: 'RemoteBeta', localShadow: 'LocalAlpha@host-a',
  remoteQualified: 'RemoteBeta@host-b', remotePrefix: '/view/peer-relay/host-b', remoteFirst: true};
console.log(JSON.stringify({
  forward: mixedSources({mixed, direction: 'forward'}),
  reverse: mixedSources({mixed, direction: 'reverse'}),
}));
""")
    assert got["forward"] == [
        {"key": "local", "prefix": "", "a": "RemoteBeta@host-b", "b": "LocalAlpha"}
    ]
    assert got["reverse"] == [
        {"key": "remote", "prefix": "/view/peer-relay/host-b", "a": "LocalAlpha@host-a", "b": "RemoteBeta"}
    ]


def test_mobile_relay_mail_shadow_piggybacks_observed_states() -> None:
    clock = [1700000100.0]
    roster_calls = [0]
    roster_state = [
        [
            {"name": "RemoteBeta", "running": True, "act_state": "work", "state": "run"},
            {"name": "RemoteGamma", "running": True, "act_state": "work", "state": "run"},
        ]
    ]

    def fetch(key: str):
        if key == "agents":
            roster_calls[0] += 1
            return {"agents": list(roster_state[0])}
        raise AssertionError(f"unexpected fetch key: {key}")

    class _MailStore:
        def close(self):
            return None

        def page(self, window, cursor=None, *, pair=None, direction="both", include_shadow=False, **_kw):
            return {
                "window": window,
                "events": [
                    {
                        "key": "e" * 32,
                        "source": "RemoteBeta",
                        "target": "RemoteGamma",
                        "kind": "to",
                        "event_at": 1700000050,
                    }
                ],
                "scope": "day",
                "next_cursor": "c" * 32 if cursor is None else None,
                "pair": list(pair) if pair else None,
                "direction": direction,
            }

    store = projection.SnapshotStore(fetch, refresh_seconds=10, clock=lambda: clock[0])
    cfg = relay.Config("owner@example.test", "https://viewer.example.ts.net:9443")
    with _serving(relay.make_server(cfg, store=store, mail_store=_MailStore(), test_port=0)) as port:
        # First shadow=1 poll seeds the baseline states without emitting transitions yet.
        status, _, raw = _mobile_req(port, "/view/mail?window=day&shadow=1")
        assert status == 200
        first = json.loads(raw)
        assert first["states"] == []
        assert first["states_truncated"] is False
        assert roster_calls[0] == 1

        # Within refresh_seconds, a repeat poll reuses cached observations (no extra agents fetch).
        clock[0] += 3.0
        status, _, raw = _mobile_req(port, "/view/mail?window=day&shadow=1")
        assert status == 200
        assert roster_calls[0] == 1

        # After refresh_seconds, transitions (work->wait and work->finished) are observed and piggybacked.
        clock[0] += 10.0
        roster_state[0] = [
            {"name": "RemoteBeta", "running": True, "act_state": "wait", "state": "run"},
            {"name": "RemoteGamma", "running": False, "act_state": "finished", "state": "finished"},
        ]
        status, _, raw = _mobile_req(port, "/view/mail?window=day&shadow=1")
        assert status == 200
        second = json.loads(raw)
        assert roster_calls[0] == 2
        assert len(second["events"]) == 1
        assert [(s["name"], s["from"], s["to"], s["observed_at"]) for s in second["states"]] == [
            ("RemoteGamma", "work", "finished", 1700000113.0),
            ("RemoteBeta", "work", "wait", 1700000113.0),
        ]

        # Non-shadow or paged cursor requests keep the Mail-only payload shape.
        status, _, raw = _mobile_req(port, f"/view/mail?window=day&cursor={'c' * 32}")
        assert status == 200 and "states" not in json.loads(raw)
        status, _, raw = _mobile_req(port, f"/view/mail?window=day&cursor={'c' * 32}&shadow=1")
        assert status == 200 and "states" not in json.loads(raw)


def test_model_routes_read_only_and_roster(monkeypatch):
    from dashboard import server
    cfg = relay.Config("owner@example.test", "https://viewer.example.ts.net:9443")
    reader = relay.make_server(cfg, store=_Store(), test_port=0)
    data = dict(model_inventory=True, model_results=[
        dict(ticket="c"*32, phase="done", message="Loaded · verified", extra="hidden")])
    assert "extra" not in server._model_summary(data)["model_results"][0]
    assert server._model_summary({"model_results": []}) == {}
    raw = json.dumps(dict(inventory=[dict(models=[dict(review=dict(token="a"*64))])])).encode()
    monkeypatch.setattr(reader.mobile_upstream, "models", lambda payload: (200, raw))
    monkeypatch.setattr(reader.mobile_upstream, "peer_relay", lambda *a, **kw: (200, "application/json", raw))
    monkeypatch.setattr(reader.mobile_upstream, "_read", lambda *a, **kw: json.dumps(data).encode())
    assert reader.mobile_upstream("agents")=={}
    with _serving(reader) as port:
        status, _, body = _mobile_req(port, "/view/snapshot?window=day")
        assert status==200 and json.loads(body)["model_inventory"]
        assert _mobile_req(port, "/machine-resources.js")[0]==200
        for prefix in ["/view", "/view/peer-relay/host-b/api"]:
            status, _, body = _mobile_req(port, prefix+"/model-inventory")
            assert status==200 and b"token" not in body
            assert _mobile_req(port, prefix+"/model-control",method="POST",body=b"{}")[0]==403
