"""Chromium phone-viewport and relay tests for remote Mobile Reader & portrait fallback."""
from __future__ import annotations

from contextlib import contextmanager
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import socket
import struct
import threading
import time
import urllib.request
from urllib.parse import parse_qs, urlsplit
import zlib

import pytest

from dashboard import mobile_history, mobile_relay as relay
from dashboard.mobile_projection import SnapshotStore
from test_dashboard_help_map import _WebSocket
from test_mobile_multitouch_and_frame_repel import _cdp_endpoint

ROOT = Path(__file__).resolve().parents[1]


def _make_png(width: int = 4, height: int = 4, rgba: tuple[int, int, int, int] = (200, 160, 80, 255)) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    row = b"\x00" + bytes(rgba) * width
    idat = zlib.compress(row * height)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


REMOTE_PNG = _make_png(4, 4, (80, 180, 220, 255))
LOCAL_PNG = _make_png(6, 6, (220, 170, 70, 255))


@contextmanager
def _serving(server: ThreadingHTTPServer):
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        worker.join(3)
        assert not worker.is_alive()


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


@contextmanager
def _serve_remote_mobile_fixture(session=None):
    assets = relay.static_assets(ROOT / "dashboard")
    css = re.search(
        r'<style id="agentstack-dashboard-styles">(.*?)</style>',
        (ROOT / "dashboard" / "index.html").read_text(encoding="utf-8"),
        re.S,
    )[1].encode("utf-8")
    now = int(time.time())
    source = {"status": "available", "observed_at": now, "age_seconds": 0}
    local_agent = {
        "name": "LocalAlpha",
        "provider": "anthropic",
        "model": "claude-4",
        "running": True,
        "state": "run",
        "act_state": "work",
        "retired": False,
        "ctx_used": 25,
        "last_active": now,
        "mail_instance_id": "a" * 32,
        "mail_agent_id": 1,
    }
    # Include a shadow peer-mail row in local snapshot.agents to ensure
    # shadow rows do not hijack remote peer resolution.
    shadow_agent = {
        "name": "CalmGauss@beta",
        "provider": "",
        "model": "",
        "running": False,
        "state": "gone",
        "act_state": "idle",
        "retired": False,
        "last_active": now - 60,
    }
    snapshot = {
        "schema": 1,
        "window": "day",
        "observed_at": now,
        "period": {"seconds": 86400, "activity_unknown": 0},
        "sources": {"agents": source, "graph": source, "mail": source},
        "agents": [local_agent, shadow_agent],
        "graph": {
            "nodes": [local_agent, shadow_agent],
            "edges": [{"source": "LocalAlpha", "target": "CalmGauss@beta", "kind": "to", "count": 2}],
            "spawn": [],
            "degraded": False,
            "unrepresented_edges": 0,
        },
        "timeline": {
            "scope": "0" * 32,
            "mail": [],
            "states": [],
            "events_truncated": False,
            "edges_truncated": False,
            "states_truncated": False,
            "next_cursor": None,
        },
    }
    peer_snapshot = {
        "configured": True,
        "machines": [
            {
                "id": "m-alpha",
                "name": "alpha",
                "slug": "alpha",
                "glyph": "◆",
                "glyph_id": "diamond",
                "color": "#f2b65a",
                "tone_token": "local",
                "isLocal": True,
                "shareable": True,
                "state": "connected",
            },
            {
                "id": "m-beta",
                "name": "beta",
                "slug": "beta",
                "glyph": "▲",
                "glyph_id": "triangle",
                "color": "#68b6d6",
                "tone_token": "peer-a",
                "isLocal": False,
                "shareable": True,
                "state": "connected",
            },
        ],
        "agents": [
            {
                "name": "CalmGauss",
                "qualified_name": "CalmGauss@beta",
                "machine_id": "m-beta",
                "machine_slug": "beta",
                "isLocal": False,
                "shareable": True,
                "running": True,
                "act_state": "work",
                "work_disp": "12s",
                "presence_observed": True,
                "directory_stale": False,
                "provider": "anthropic",
                "model": "claude-4",
            },
            {
                "name": "IdleEuler",
                "qualified_name": "IdleEuler@beta",
                "machine_id": "m-beta",
                "machine_slug": "beta",
                "isLocal": False,
                "shareable": True,
                "running": True,
                "act_state": "wait",
                "presence_observed": True,
                "directory_stale": False,
                "provider": "openai",
                "model": "gpt-5",
            },
        ],
        "messages": [],
    }
    remote_events = [
        dict(id="notes", kind="text", role="user", ts="2026-01-01T08:59:00Z",
             text='Note 1: File: "/peer/notes.md" | Quote: "引用" | Instruction: "見直して"'),
        {
            "id": "rem1",
            "kind": "text",
            "role": "user",
            "text": "Inspect the remote dataset checksum.",
            "ts": "2026-01-01T09:00:00Z",
        },
        {
            "id": "rem2",
            "kind": "text",
            "role": "assistant",
            "text": "Remote dataset checksum verified on peer.",
            "ts": "2026-01-01T09:00:15Z",
        },
    ]
    if session:
        from dashboard.mobile_projection import project_agent
        details = dict(program="claude", effort="low", efforts=["low", "high"],
                       effort_live=True, computer_use="off", browser_use=False)
        local_agent.update(project_agent({**local_agent, **details}))
        peer_snapshot["agents"][0].update(details, mail_instance_id="e" * 32, mail_agent_id=9)
        relay._project_peer_profiles(peer_snapshot)
        # A local namesake must never satisfy a peer request.
        snapshot["agents"].append(dict(local_agent, name="CalmGauss", mail_agent_id=11))
    state = {
        "peer_portrait_mode": "404",  # "404" or "200"
        "local_portrait_agents": {"CalmGauss", "LocalAlpha"},
        "requests": [],
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def _send(self, data, mime: str = "application/json", status: int = 200):
            if not isinstance(data, bytes):
                data = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", mime)
            path = urlsplit(self.path).path
            self.send_header("Content-Security-Policy", {"/": relay.SHELL_CSP, "/reader-pane": relay.PANE_CSP}.get(path, relay.CSP))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            parsed = urlsplit(self.path)
            path = parsed.path
            query = parse_qs(parsed.query, keep_blank_values=True)
            state["requests"].append(("GET", self.path))

            if path == "/view/demo":
                return self._send({"version": 1, "supported": True, "on": False, "words": [], "identity": None})
            if path == "/view/history":
                return self._send({"enabled": True, "page_events": 40})
            if path == "/view/terminal":
                return self._send(
                    {
                        "contract": "orrery-mobile-pane-v1",
                        "api": 31,
                        "supported": "legacy-managed-pane",
                        "enabled": True,
                        "ack": "tmux-command-accepted",
                        "epoch": "b" * 32,
                        "steer": True, "session_controls": bool(session),
                    }
                )
            if path == "/view/snapshot":
                return self._send(snapshot)
            if path == "/view/peer-snapshot":
                return self._send(peer_snapshot)
            if path == "/view/quotas":
                return self._send({}, status=503)
            if path == "/view/conversation":
                nm = query.get("name", [""])[0]
                if nm == "LocalAlpha":
                    return self._send(
                        {
                            "ok": True,
                            "agent": "LocalAlpha",
                            "provider": "claude",
                            "events": [],
                            "older": None,
                            "omitted": False,
                            "limited": False,
                            "tail_only": False,
                        }
                    )
                return self._send({"ok": False, "error": "agent_unavailable"}, status=404)
            if path == "/view/portrait":
                nm = query.get("name", [""])[0]
                if nm in state["local_portrait_agents"]:
                    return self._send(LOCAL_PNG, "image/png", status=200)
                return self._send({"ok": False, "error": "portrait_unavailable"}, status=404)

            if path.startswith("/view/peer-relay/beta/"):
                sub = path[len("/view/peer-relay/beta"):]
                if sub == "/view/history":
                    return self._send({"enabled": True, "page_events": 40})
                if sub == "/view/terminal":
                    return self._send(
                        {
                            "contract": "orrery-mobile-pane-v1",
                            "api": 31,
                            "supported": "legacy-managed-pane",
                            "enabled": True,
                            "ack": "tmux-command-accepted",
                            "epoch": "c" * 32,
                            "steer": True, "session_controls": bool(session),
                        }
                    )
                if sub == "/view/conversation":
                    nm = query.get("name", [""])[0]
                    if nm in {"CalmGauss", "IdleEuler"}:
                        return self._send(
                            {
                                "ok": True,
                                "agent": nm,
                                "provider": "claude",
                                "events": remote_events if nm == "CalmGauss" else [],
                                "older": None,
                                "omitted": False,
                                "limited": False,
                                "tail_only": False,
                            }
                        )
                    return self._send({"ok": False, "error": "agent_unavailable"}, status=404)
                if sub == "/view/portrait":
                    nm = query.get("name", [""])[0]
                    if state["peer_portrait_mode"] == "200" and nm == "CalmGauss":
                        return self._send(REMOTE_PNG, "image/png", status=200)
                    return self._send({"ok": False, "error": "portrait_unavailable"}, status=404)
                return self._send({"ok": False, "error": "not_found"}, status=404)

            if path == "/network.css":
                return self._send(css, "text/css")
            if path in assets:
                asset_path, mime = assets[path]
                return self._send(asset_path.read_bytes(), mime)
            return self._send(b"", "text/plain", status=404)

        def do_POST(self):
            state["requests"].append(("POST", self.path))
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length)) if length else {}
            if self.path.startswith("/view/peer-relay/beta/view/terminal/"):
                op = self.path.rsplit("/", 1)[-1]
                nm = payload.get("name", "CalmGauss")
                target = {
                    "name": nm,
                    "pane_label": "Main",
                    "choice": "d" * 64,
                    "revision": "f" * 64,
                    "mail_instance_id": "e" * 32,
                    "mail_agent_id": 9,
                }
                if op == "session" and session:
                    return self._send(session(payload, peer_snapshot))
                if op == "targets":
                    return self._send({"contract": "orrery-mobile-pane-v1", "epoch": "c" * 32, "targets": [target], "truncated": False})
                if op == "preview":
                    return self._send(
                        {
                            "contract": "orrery-mobile-pane-v1",
                            "epoch": "c" * 32,
                            "target": target,
                            "text": "remote pane output ok",
                            "truncated": False,
                            "controls_removed": False,
                            "observed_at": now,
                            "max_lines": 200,
                            "max_bytes": 16384,
                        }
                    )
            return self._send({"ok": False, "error": "not_found"}, status=404)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    with _serving(server) as port:
        yield f"http://127.0.0.1:{port}", state


def test_chromium_phone_remote_reader_conversation_and_portrait_fallback(tmp_path: Path) -> None:
    with _cdp_endpoint(tmp_path) as cdp:
        with _serve_remote_mobile_fixture() as (origin, state):
            tab = client = None
            old_timeout = socket.getdefaulttimeout()
            socket.setdefaulttimeout(30)
            try:
                tab = json.load(
                    urllib.request.urlopen(urllib.request.Request(cdp + "/json/new?about:blank", method="PUT"))
                )
                client = _WebSocket(tab["webSocketDebuggerUrl"])
                for method in ("Page.enable", "Runtime.enable", "Network.enable"):
                    client.call(method)
                client.call("Network.setCacheDisabled", cacheDisabled=True)
                client.call("Emulation.setFocusEmulationEnabled", enabled=True)
                client.call(
                    "Emulation.setDeviceMetricsOverride",
                    width=412,
                    height=860,
                    deviceScaleFactor=2,
                    mobile=True,
                )
                client.call("Page.navigate", url=origin + "/")

                def js(expr: str):
                    res = client.call(
                        "Runtime.evaluate",
                        expression=expr,
                        returnByValue=True,
                        awaitPromise=True,
                    )
                    assert not res.get("exceptionDetails"), res
                    return res.get("result", {}).get("value")

                def wait(expr: str, timeout: float = 10.0) -> None:
                    deadline = time.monotonic() + timeout
                    while time.monotonic() < deadline:
                        if js(expr):
                            return
                        time.sleep(0.03)
                    raise AssertionError(f"Timed out waiting for: {expr}")

                # Wait until multi-machine popover buttons (including CalmGauss@beta) render.
                wait(
                    "Boolean(document.querySelector('#graph-working-agents .graph-status-agent[data-name=\"CalmGauss@beta\"]'))"
                )

                # Case A: peer-relay portrait returns 404, local portrait returns 200 image/png.
                # Open CalmGauss@beta directly in Terminal tab first, then switch to Reader tab
                # (book icon), mirroring the exact user workflow.
                js(
                    "OrreryMobileTerminal.open('CalmGauss@beta', null, 'terminal');"
                )
                wait("document.querySelector('#terminal-sheet')?.open === true && document.querySelector('#terminal-output')?.textContent.includes('remote pane output ok')")

                # Switch to the Reader (Conversation) tab via the book icon button.
                js("document.querySelector('.reader-icon[aria-label=\"Conversation\"]')?.click()")
                wait("document.querySelector('#conversation .conversation-bubble') !== null")
                wait(
                    "(() => { const img = document.querySelector('.reader-person img'); return Boolean(img && img.complete && img.naturalWidth > 0); })()"
                )

                reader_a = js(
                    """(() => {
                        const conv = document.querySelector('#conversation');
                        const img = document.querySelector('.reader-person img');
                        const activity = document.querySelector('.conversation-activity');
                        const dot = document.querySelector('.reader-state');
                        return {
                            text: conv ? conv.textContent : '',
                            card: conv?.querySelector('.sent-notes')?.innerText,
                            status: document.querySelector('.conversation-status')?.textContent || '',
                            activityText: activity ? activity.textContent : '',
                            dotState: dot ? dot.dataset.state : '',
                            dotTitle: dot ? dot.title : '',
                            imgSrc: img ? img.getAttribute('src') : null,
                            imgComplete: Boolean(img && img.complete),
                            naturalWidth: img ? img.naturalWidth : 0,
                            naturalHeight: img ? img.naturalHeight : 0,
                            fallbackFlag: img ? img.dataset.portraitFallback : null,
                        };
                    })()"""
                )
                assert "見直して" in reader_a["card"] and "/peer/" not in reader_a["card"]
                assert "Inspect the remote dataset checksum." in reader_a["text"]
                assert "Remote dataset checksum verified on peer." in reader_a["text"]
                assert "This agent is not in the current record list." not in reader_a["text"]
                assert "This agent is not in the current record list." not in reader_a["status"]
                assert "Activity observation unavailable" not in reader_a["text"]
                assert "Activity observation unavailable" not in reader_a["activityText"]
                assert reader_a["dotState"] == "work"
                assert reader_a["imgSrc"] == "/view/portrait?window=day&name=CalmGauss"
                assert reader_a["imgComplete"] is True
                assert reader_a["naturalWidth"] == 6 and reader_a["naturalHeight"] == 6
                assert reader_a["fallbackFlag"] == "1"

                # Also verify local /view/conversation was NOT called for CalmGauss.
                conv_calls = [p for m, p in state["requests"] if "/view/conversation" in p]
                assert all(p.startswith("/view/peer-relay/beta/view/conversation?name=CalmGauss") for p in conv_calls), conv_calls

                # Verify Network graph SVG remote node also uses peer-relay then local fallback.
                js("OrreryMobileTerminal.close()")
                wait("!document.querySelector('#terminal-sheet')?.open")
                js("document.querySelector('[data-mode=\"all\"]')?.click()")
                wait(
                    "(() => { const img = document.querySelector('#gsvg .node[data-name=\"CalmGauss@beta\"] .pimg'); return Boolean(img && img.getAttribute('href') === '/view/portrait?window=day&name=CalmGauss' && img.dataset.portraitFallback === '1'); })()"
                )

                # Test Case B: peer-relay returns 200 image/png directly (4x4 REMOTE_PNG).
                state["peer_portrait_mode"] = "200"
                state["requests"].clear()

                js("document.querySelector('#graph-working-agents .graph-status-agent[data-name=\"CalmGauss@beta\"]')?.click()")
                wait("document.querySelector('#conversation .conversation-bubble') !== null")
                wait(
                    "(() => { const img = document.querySelector('.reader-person img'); return Boolean(img && img.complete && img.naturalWidth > 0); })()"
                )

                reader_b = js(
                    """(() => {
                        const img = document.querySelector('.reader-person img');
                        return {
                            imgSrc: img ? img.getAttribute('src') : null,
                            naturalWidth: img ? img.naturalWidth : 0,
                            naturalHeight: img ? img.naturalHeight : 0,
                            fallbackFlag: img ? img.dataset.portraitFallback || null : null,
                        };
                    })()"""
                )
                assert reader_b["imgSrc"] == "/view/peer-relay/beta/view/portrait?window=day&name=CalmGauss"
                assert reader_b["naturalWidth"] == 4 and reader_b["naturalHeight"] == 4
                assert reader_b["fallbackFlag"] is None
                # Local /view/portrait must NOT have been requested for CalmGauss when peer-relay succeeded.
                local_calm = [p for _, p in state["requests"] if p == "/view/portrait?window=day&name=CalmGauss"]
                assert local_calm == []

                # Case C: both peer-relay portrait (404) and local portrait (404) -> clean initials fallback, no loop.
                js("OrreryMobileTerminal.close()")
                wait("!document.querySelector('#terminal-sheet')?.open")
                state["peer_portrait_mode"] = "404"
                state["requests"].clear()

                js("document.querySelector('#graph-waiting-agents .graph-status-agent[data-name=\"IdleEuler@beta\"]')?.click()")
                wait("document.querySelector('#terminal-sheet')?.open === true")
                # Choosing the pane rebuilds the header. The loading header can
                # already have exhausted both portraits before that happens.
                wait("document.querySelector('#terminal-title')?.textContent === 'IdleEuler' && "
                     "document.querySelector('.reader-summary')?.dataset.agent === 'IdleEuler@beta' && "
                     "document.querySelector('#terminal-text')?.disabled === false && "
                     "document.querySelector('.reader-person img') === null")

                reader_c = js(
                    """(() => {
                        const img = document.querySelector('.reader-person img');
                        const initials = document.querySelector('.reader-person .reader-initials');
                        const conv = document.querySelector('#conversation');
                        return {
                            hasImg: Boolean(img),
                            initials: initials ? initials.textContent : '',
                            convText: conv ? conv.textContent : '',
                            status: document.querySelector('.conversation-status')?.textContent || '',
                        };
                    })()"""
                )
                assert reader_c["hasImg"] is False
                assert reader_c["initials"] == "Id"
                assert "This agent is not in the current record list." not in reader_c["convText"]
                assert "Activity observation unavailable" not in reader_c["convText"]
                peer_euler = [p for _, p in state["requests"] if p == "/view/peer-relay/beta/view/portrait?window=day&name=IdleEuler"]
                local_euler = [p for _, p in state["requests"] if p == "/view/portrait?window=day&name=IdleEuler"]
                # Guard ensures one-shot fallback without looping.
                assert len(peer_euler) >= 1 and len(local_euler) >= 1
                assert len(local_euler) <= 3  # header + popover/card, never looping
            finally:
                socket.setdefaulttimeout(old_timeout)
                if client is not None:
                    try:
                        client.close()
                    except Exception:
                        pass
                if tab is not None:
                    try:
                        urllib.request.urlopen(cdp + "/json/close/" + tab["id"], timeout=2).read()
                    except Exception:
                        pass


def test_mobile_relay_lazy_snapshot_warm_enables_peer_conversation_and_portrait(monkeypatch: pytest.MonkeyPatch) -> None:
    """When a peer relay has not served /view/snapshot yet, remote Reader & portrait still succeed."""
    now = 1_700_000_000.0
    inst = "11111111-1111-4111-8111-111111111111"
    upstream_data = {
        "agents": {
            "scope_mode": "instance",
            "mail_instance_id": inst,
            "agents": [
                {"name": "RemoteWorker", "running": True, "last_active": int(now) - 5, "mail_instance_id": inst, "mail_agent_id": 7}
            ],
        },
        "graph": {
            "scope_mode": "instance",
            "mail_instance_id": inst,
            "nodes": [{"name": "RemoteWorker", "last_active": int(now) - 5}],
            "edges": [],
            "spawn": [],
        },
        "mail:day": {
            "scope_mode": "instance",
            "mail_instance_id": inst,
            "window": "day",
            "events": [],
            "next_cursor": None,
        },
    }
    store = SnapshotStore(lambda key: upstream_data[key], clock=lambda: now)

    class History:
        def page(self, name, token=None, *, details=False):
            return {
                "ok": True,
                "agent": name,
                "provider": "claude",
                "events": [{"id": "m1", "kind": "text", "role": "assistant", "text": "Hello from peer", "ts": "2026-01-01T00:00:00Z"}],
                "older": None,
                "omitted": False,
                "limited": False,
                "tail_only": False,
            }

    monkeypatch.setattr(relay.Upstream, "portrait", lambda self, name: REMOTE_PNG if name == "RemoteWorker" else (_ for _ in ()).throw(ValueError("missing")))
    monkeypatch.setattr(relay.Upstream, "peer_snapshot", lambda self: {"agents": [{"name": "PeerScout", "isLocal": False, "shareable": True}]})

    config = relay.Config(
        "owner@example.test",
        "https://viewer.example.ts.net:9443",
        history_enabled=True,
        phone_policy_reviewed=True,
    )
    server = relay.make_server(config, store=store, history_client=History(), test_port=0)
    with _serving(server) as port:
        # Before any /view/snapshot call on this relay, conversation and portrait
        # for a live agent on this machine lazily warm SnapshotStore and succeed.
        st, _, raw = _mobile_req(port, "/view/conversation?name=RemoteWorker")
        assert st == 200
        body = json.loads(raw)
        assert body["ok"] is True and body["agent"] == "RemoteWorker" and body["events"][0]["text"] == "Hello from peer"

        st, hdrs, raw = _mobile_req(port, "/view/portrait?window=day&name=RemoteWorker")
        assert st == 200 and hdrs["content-type"] == "image/png" and raw == REMOTE_PNG

        # Unknown names remain strictly rejected (404).
        st, _, raw = _mobile_req(port, "/view/conversation?name=UnknownGhost")
        assert st == 404 and json.loads(raw) == {"ok": False, "error": "agent_unavailable"}

        st, _, raw = _mobile_req(port, "/view/portrait?window=day&name=UnknownGhost")
        assert st == 404 and json.loads(raw) == {"ok": False, "error": "portrait_unavailable"}

        # Peer-snapshot agents (for local portrait fallback) also work even before
        # a separate browser /view/peer-snapshot request.
        monkeypatch.setattr(relay.Upstream, "portrait", lambda self, name: LOCAL_PNG if name == "PeerScout" else REMOTE_PNG)
        st, hdrs, raw = _mobile_req(port, "/view/portrait?window=day&name=PeerScout")
        assert st == 200 and hdrs["content-type"] == "image/png" and raw == LOCAL_PNG


def test_mobile_peer_relay_reader_allowlist_and_strict_rejection() -> None:
    """All read-only Mobile Reader routes forward safely through peer-relay; unsafe paths stay 404."""
    seen: list[tuple[str, str, str]] = []
    ref = "a" * 32

    class UpstreamMock(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            seen.append(("GET", self.path, self.headers.get("Range", "")))
            if self.path == "/api/peer-relay/beta/view/history":
                body = json.dumps({"enabled": True, "page_events": 40}).encode()
                ctype = "application/json"
            elif self.path.startswith("/api/peer-relay/beta/view/conversation/document-media"):
                body = b"MEDIA"
                ctype = "video/mp4"
            elif self.path.startswith("/api/peer-relay/beta/view/portrait"):
                body = REMOTE_PNG
                ctype = "image/png"
            else:
                body = json.dumps({"ok": True, "path": self.path}).encode()
                ctype = "application/json"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            seen.append(("POST", self.path, raw.decode("utf-8")))
            body = json.dumps({"ok": True, "kind": "markdown"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    class Store:
        def snapshot(self, _window):
            return {"schema": 1, "sources": {"agents": {"status": "available"}}, "agents": []}

        def known_name(self, _name):
            return False

        def known_agent(self, _window, _name):
            return False

    with _serving(ThreadingHTTPServer(("127.0.0.1", 0), UpstreamMock)) as upstream_port:
        cfg = relay.Config(
            "owner@example.test",
            "https://viewer.example.ts.net:9443",
            upstream_port=upstream_port,
            input_enabled=True,
            history_enabled=True,
            phone_policy_reviewed=True,
        )
        server = relay.make_server(cfg, store=Store(), test_port=0)
        with _serving(server) as port:
            for get_path in (
                "/view/peer-relay/beta/view/history",
                "/view/peer-relay/beta/view/conversation?name=CalmGauss",
                f"/view/peer-relay/beta/view/conversation/preview?name=CalmGauss&ref={ref}&thumbnail=1",
                f"/view/peer-relay/beta/view/conversation/diff?name=CalmGauss&ref={ref}",
                f"/view/peer-relay/beta/view/conversation/detail?name=CalmGauss&ref={ref}",
                f"/view/peer-relay/beta/view/conversation/document-media?name=CalmGauss&ref={ref}",
                "/view/peer-relay/beta/view/portrait?window=day&name=CalmGauss",
                "/view/peer-relay/beta/view/spawn",
                f"/view/peer-relay/beta/view/spawn/dirs?catalog={ref}&directory=0",
                f"/view/peer-relay/beta/view/spawn/dir-search?catalog={ref}&directory=0&q=proj",
                f"/view/peer-relay/beta/view/spawn/status?receipt={ref}",
            ):
                headers = {"Range": "bytes=0-4"} if "document-media" in get_path else None
                st, _, _ = _mobile_req(port, get_path, headers=headers)
                assert st == 200, get_path

            doc_body = json.dumps({"name": "CalmGauss", "document": ref, "target": "notes.md"}).encode()
            st, _, _ = _mobile_req(port, "/view/peer-relay/beta/view/conversation/document", method="POST", body=doc_body)
            assert st == 200
            spawn_body = json.dumps({"task": "Check the build."}).encode()
            st, _, _ = _mobile_req(port, "/view/peer-relay/beta/view/spawn", method="POST", body=spawn_body)
            assert st == 200

            for bad_method, bad_path in (
                ("GET", "/view/peer-relay/beta/api/agents"),
                ("GET", "/view/peer-relay/beta/view/conversation/../secrets"),
                ("GET", "/view/peer-relay/beta/view/conversation%2fpreview"),
                ("POST", "/view/peer-relay/beta/view/conversation?name=CalmGauss"),
            ):
                st, _, _ = _mobile_req(port, bad_path, method=bad_method, body=b"{}" if bad_method == "POST" else None)
                assert st == 404, (bad_method, bad_path)

    assert ("GET", f"/api/peer-relay/beta/view/conversation/document-media?name=CalmGauss&ref={ref}", "bytes=0-4") in seen
    assert ("POST", "/api/peer-relay/beta/view/conversation/document", doc_body.decode("utf-8")) in seen
    assert ("POST", "/api/peer-relay/beta/view/spawn", spawn_body.decode("utf-8")) in seen


@pytest.mark.parametrize("program", ["claude", "codex", "antigravity", "dsh", "hermes"])
def test_peer_reader_projection(program):
    row = dict(name="Example", isLocal=False, program=program, running=True,
               effort="low", efforts=["low", "high"], effort_live=True)
    relay._project_peer_profiles({"agents": [row]})
    assert row["harness"] == program
    assert row["effort_index"] == 0 and row["effort_count"] == 2
    assert row["effort_live"] is True


def test_peer_effort_click(tmp_path, monkeypatch):
    from test_peer_relay_bridge import _http_req, _make_bridge_stack, _teardown_bridge_stack

    stack = _make_bridge_stack(tmp_path, monkeypatch)
    calls = []

    def session(payload, snapshot):
        status, _, data = _http_req(stack["dash_httpd"].server_port, "POST",
                                    "/api/peer-relay/node-b/view/terminal/session",
                                    body=json.dumps(payload).encode())
        assert status == 200
        received = json.loads(data)["echo"]
        calls.append(received)
        if received["action"] == "effort":
            # Give the Reader the reply before the peer publishes its next roster.
            state["held_snapshot"] = snapshot
            return dict(contract="orrery-mobile-pane-v1", epoch="c" * 32, ok=True,
                        result="effort", value=received["value"], pending=True)
        return dict(contract="orrery-mobile-pane-v1", epoch="c" * 32, ok=True, ticket="test")

    try:
        with _cdp_endpoint(tmp_path) as cdp:
            with _serve_remote_mobile_fixture(session) as (origin, state):
                tab = client = None
                old_timeout = socket.getdefaulttimeout()
                socket.setdefaulttimeout(30)
                try:
                    tab = json.load(
                        urllib.request.urlopen(urllib.request.Request(cdp + "/json/new?about:blank", method="PUT"))
                    )
                    client = _WebSocket(tab["webSocketDebuggerUrl"])
                    for method in ("Page.enable", "Runtime.enable", "Network.enable"):
                        client.call(method)
                    client.call("Network.setCacheDisabled", cacheDisabled=True)
                    client.call("Network.setBlockedURLs", urls=["*/view/quotas*"])
                    client.call("Emulation.setFocusEmulationEnabled", enabled=True)
                    client.call(
                        "Emulation.setDeviceMetricsOverride",
                        width=412,
                        height=915,
                        deviceScaleFactor=1,
                        mobile=True,
                    )
                    client.call("Page.addScriptToEvaluateOnNewDocument", source="""
                      Object.defineProperty(window, 'OrreryMobileModelSwitch', {
                        set(api) {this.api = {create: hooks => {
                          window.switchHooks = hooks;
                          const picker=api.create(hooks);
                          return {...picker, moved(...args) {
                            picker.moved(...args);
                            window.followed = true;
                          }};
                        }}}, get(){return this.api}
                      });
                    """)
                    client.call("Page.navigate", url=origin + "/")

                    def js(expr: str):
                        res = client.call(
                            "Runtime.evaluate",
                            expression=expr,
                            returnByValue=True,
                            awaitPromise=True,
                        )
                        assert not res.get("exceptionDetails"), res
                        return res.get("result", {}).get("value")

                    def wait(expr: str, timeout: float = 10.0) -> None:
                        deadline = time.monotonic() + timeout
                        while time.monotonic() < deadline:
                            if js("Boolean(" + expr + ")"):
                                return
                            time.sleep(0.03)
                        raise AssertionError(f"Timed out waiting for: {expr}")

                    # Wait until multi-machine popover buttons (including CalmGauss@beta) render.
                    wait(
                        "Boolean(document.querySelector('#graph-working-agents .graph-status-agent[data-name=\"CalmGauss@beta\"]'))"
                    )


                    parts = '''(() => {
                      const root = document.querySelector('#terminal-sheet');
                      return ['.reader-harness','.reader-scrubber','.reader-effort-note',
                              '.reader-detail-chev','.reader-push-bell','[aria-label^="Add "]'].map(q=>root.querySelectorAll(q).length);
                    })()'''
                    js("OrreryMobileTerminal.open('LocalAlpha')")
                    wait("document.querySelector('.reader-harness')")
                    js("document.querySelector('.reader-summary').click()")
                    wait("document.querySelector('.reader-detail-chev')")
                    local = js(parts)
                    js("OrreryMobileTerminal.open('CalmGauss@beta')")
                    wait("document.querySelector('#terminal-output')?.textContent.includes('remote pane output ok') || OrreryMobileTerminal.current()==='CalmGauss@beta' && document.querySelector('.conversation-bubble')")
                    js("document.querySelector('.reader-summary').click()")
                    wait("document.querySelector('.reader-detail-chev')")
                    assert js(parts) == local == [1, 1, 1, 3, 1, 1]
                    js("new Promise(resolve=>setTimeout(resolve,400))")
                    point = js("(()=>{const r=document.querySelector('.reader-scrubber').getBoundingClientRect();return {x:r.right-2,y:r.top+r.height/2}})()")
                    client.call("Emulation.setTouchEmulationEnabled", enabled=True)
                    client.call("Input.dispatchTouchEvent", type="touchStart", touchPoints=[point])
                    client.call("Input.dispatchTouchEvent", type="touchEnd", touchPoints=[])
                    level = "document.querySelector('.reader-detail[data-open] .reader-effort .reader-detail-word')?.textContent"
                    wait("performance.getEntriesByType('resource').filter(r=>r.name.endsWith('/terminal/session')).length>=2")
                    for _ in range(40):
                        time.sleep(.5)
                        assert js(level) == 'high'
                        assert js("document.querySelector('.reader-scrubber').getAttribute('aria-valuenow')") == '2'
                    assert js("OrreryMobileProfile.agent('CalmGauss@beta').effort") == 'low'
                    snapshot = state["held_snapshot"]
                    snapshot["agents"][0]["effort"] = 'high'
                    relay._project_peer_profiles(snapshot)
                    wait("OrreryMobileProfile.agent('CalmGauss@beta').effort==='high'", 6)
                    wait(f"{level}==='high'")
                    assert js("OrreryMobileProfile.agent('LocalAlpha').effort") == "low"
                    assert calls[0]["name"] == "CalmGauss" and calls[0]["mail_agent_id"] == 9
                    assert calls[1]["action"] == "effort" and calls[1]["value"] == "high"
                    assert js("OrreryMobileProfile.agent('CalmGauss').mail_agent_id") == 11
                    # Exercise the real activity and switch-follow callbacks without launching a model.
                    js("""const original = OrreryMobileAgent.forName;
                        OrreryMobileAgent.forName = n => ({...original(n), harness:'dsh'});
                        const profile = OrreryMobileProfile.agent;
                        OrreryMobileProfile.agent = n => ({...profile(n), locality:'local'});
                        OrreryMobileConversation.refreshActivity()""")
                    js("switchHooks.landed(switchHooks.current(),true,{})")
                    wait("window.followed || "
                         "performance.getEntriesByType('resource').some(r=>r.name.includes('/view/agent-identity?name='))")
                    wrong = [url for _, url in state['requests']
                             if url.startswith(('/view/model-load?name=', '/view/agent-identity?name='))]
                    assert wrong == []
                    assert js("window.followed")
                    js("document.querySelector('#terminal-sheet [aria-label^=Add]').click()")
                    wait("document.querySelector('.workspace-agent-choice input[data-agent=\"CalmGauss@beta\"]')")
                finally:
                    socket.setdefaulttimeout(old_timeout)
                    if client is not None:
                        try:
                            client.close()
                        except Exception:
                            pass
                    if tab is not None:
                        try:
                            urllib.request.urlopen(cdp + "/json/close/" + tab["id"], timeout=2).read()
                        except Exception:
                            pass
    finally:
        _teardown_bridge_stack(stack)


@pytest.mark.parametrize('payload', [None, [], {'agents': None}, {'agents': 3}, {'agents': ['bad']}])
def test_invalid_peer_rosters_are_rejected(payload):
    with pytest.raises(ValueError):
        relay._project_peer_profiles(payload)


def test_invalid_peer_profiles_cannot_keep_raw_controls():
    row = dict(name='bad name', isLocal=False, harness='bad', effort_step=99, effort_live=True,
               efforts=['low'], computer_use='control', browser_mode='bad')
    huge = dict(row, name='Valid', running=True, efforts=['low'] * 5000)
    relay._project_peer_profiles({'agents': [row, huge]})
    assert not set(row).intersection({'harness', 'effort_step', 'effort_live', 'efforts', 'computer_use', 'browser_mode'})
    assert not huge.get('efforts') and not huge.get('effort_live')


def test_peer_catalog_is_loaded_once_per_snapshot(monkeypatch):
    from dashboard import mobile_projection as projection
    from types import SimpleNamespace

    calls = []
    def resolve(**kwargs):
        calls.append(kwargs)
        return SimpleNamespace(efforts={})

    monkeypatch.setattr(projection, '_CODEX_MODELS', SimpleNamespace(
        resolve_catalog=resolve, LauncherPolicy=lambda: None))
    agents = [dict(name=name, isLocal=False, program='codex', effort='low')
              for name in ('First', 'Second')]
    relay._project_peer_profiles({'agents': agents})
    assert len(calls) == 1
