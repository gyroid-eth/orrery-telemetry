"""Real Chromium browser tests for live loading stage and elapsed seconds across Telemetry surfaces."""
from __future__ import annotations

import contextlib
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import urllib.request

import pytest

from dashboard import global_page, mobile_relay as relay, server as dashboard
from test_dashboard_help_map import _WebSocket
from test_multimachine_physics_controls import _find_chrome, _free_port

ROOT = Path(__file__).resolve().parents[1]
DASHBOARD_DIR = ROOT / "dashboard"


def _serve_static_asset(handler: BaseHTTPRequestHandler, path: str) -> bool:
    asset_map = {
        "/network_core.js": (DASHBOARD_DIR / "network_core.js", "text/javascript; charset=utf-8"),
        "/network_node.js": (DASHBOARD_DIR / "network_node.js", "text/javascript; charset=utf-8"),
        "/network_graph.css": (DASHBOARD_DIR / "network_graph.css", "text/css; charset=utf-8"),
        "/local_model_makers.js": (DASHBOARD_DIR / "local_model_makers.js", "text/javascript; charset=utf-8"),
        "/theme_core.js": (DASHBOARD_DIR / "theme_core.js", "text/javascript; charset=utf-8"),
        "/theme_controller.js": (DASHBOARD_DIR / "theme_controller.js", "text/javascript; charset=utf-8"),
        "/theme_light.css": (DASHBOARD_DIR / "theme_light.css", "text/css; charset=utf-8"),
        "/tour_cue.js": (DASHBOARD_DIR / "tour_cue.js", "text/javascript; charset=utf-8"),
        "/tour_cue.css": (DASHBOARD_DIR / "tour_cue.css", "text/css; charset=utf-8"),
        "/help_map.js": (DASHBOARD_DIR / "help_map.js", "text/javascript; charset=utf-8"),
        "/help_map.css": (DASHBOARD_DIR / "help_map.css", "text/css; charset=utf-8"),
        "/conversation_markdown.js": (DASHBOARD_DIR / "mobile" / "conversation_markdown.js", "text/javascript; charset=utf-8"),
        "/mail_flow.js": (DASHBOARD_DIR / "mail_flow.js", "text/javascript; charset=utf-8"),
        "/mail_flow.css": (DASHBOARD_DIR / "mail_flow.css", "text/css; charset=utf-8"),
        "/mail_markdown.css": (DASHBOARD_DIR / "mail_markdown.css", "text/css; charset=utf-8"),
        "/operator_session.js": (DASHBOARD_DIR / "operator_session.js", "text/javascript; charset=utf-8"),
        "/mail_controller.js": (DASHBOARD_DIR / "mail_controller.js", "text/javascript; charset=utf-8"),
        "/operation_controller.js": (DASHBOARD_DIR / "operation_controller.js", "text/javascript; charset=utf-8"),
        "/runtime_node.js": (DASHBOARD_DIR / "runtime_node.js", "text/javascript; charset=utf-8"),
        "/global_ui.js": (DASHBOARD_DIR / "global_ui.js", "text/javascript; charset=utf-8"),
        "/global_ui.css": (DASHBOARD_DIR / "global_ui.css", "text/css; charset=utf-8"),
    }
    if path.startswith("/network/"):
        path = "/" + path[len("/network/"):]
    entry = asset_map.get(path)
    if entry:
        file_path, mime = entry
        data = file_path.read_bytes()
        handler.send_response(200)
        handler.send_header("Content-Type", mime)
        handler.send_header("Content-Length", str(len(data)))
        handler.end_headers()
        handler.wfile.write(data)
        return True
    if path.startswith("/assets/") and path.endswith(".svg"):
        candidate = (DASHBOARD_DIR / "assets" / Path(path).name)
        if candidate.is_file():
            data = candidate.read_bytes()
            handler.send_response(200)
            handler.send_header("Content-Type", "image/svg+xml")
            handler.send_header("Content-Length", str(len(data)))
            handler.end_headers()
            handler.wfile.write(data)
            return True
    if path.startswith("/api/portrait"):
        handler.send_response(204)
        handler.end_headers()
        return True
    return False


@contextlib.contextmanager
def _desktop_fixture_server(*, agents_delay: float = 0.0, graph_delay: float = 0.0, agents_mode: str = "ok", graph_mode: str = "ok"):
    state = {"agents_calls": 0, "graph_calls": 0}
    lock = threading.Lock()
    raw_html = (DASHBOARD_DIR / "index.html").read_bytes()
    rendered_html = dashboard._render_dashboard_index(raw_html)
    global_html = global_page.render(rendered_html)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def _json(self, payload: dict, status: int = 200) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _html(self, body: bytes) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                return self._html(rendered_html)
            if path in ("/network/", "/network/index.html"):
                if "global=1" in self.path:
                    return self._html(global_html)
                return self._html(rendered_html)
            if _serve_static_asset(self, path):
                return
            now = int(time.time())
            if path == "/api/agents":
                with lock:
                    state["agents_calls"] += 1
                    call_num = state["agents_calls"]
                if agents_mode == "fail":
                    return self._json({"ok": False, "error": "backend_down"}, status=500)
                if agents_mode == "503_then_ok" and call_num == 1:
                    return self._json({"error": "busy"}, status=503)
                if agents_delay > 0 and call_num == 1:
                    time.sleep(agents_delay)
                if "limit=" in self.path:
                    return self._json({
                        "ok": True,
                        "data": {
                            "items": [
                                {
                                    "agent_id": 1,
                                    "name": "Alpha",
                                    "program": "codex",
                                    "model": "gpt-5",
                                    "task_description": "Synthetic global task",
                                }
                            ],
                            "next_before_agent_id": None,
                        },
                    })
                return self._json({
                    "agents": [
                        {
                            "name": "Alpha",
                            "category": "agent",
                            "running": True,
                            "state": "run",
                            "act_state": "work",
                            "retired": False,
                            "provider": "openai",
                            "model": "gpt-5",
                            "task": "Synthetic desktop task",
                            "live": "working",
                            "work_secs": 12,
                            "work_disp": "12s",
                            "last_disp": "now",
                        }
                    ],
                    "observed_at": now,
                })
            if path == "/api/runtime-observations":
                return self._json({"ok": True, "items": [{"agent_id": 1, "running": True, "act_state": "work"}]})
            if path == "/api/version":
                return self._json({"ok": True, "runtime_mode": "global", "capabilities": {"global_dashboard_ui": 1}})
            if path == "/api/graph":
                with lock:
                    state["graph_calls"] += 1
                    call_num = state["graph_calls"]
                if graph_mode == "fail":
                    return self._json({"ok": False, "error": "graph_down"}, status=500)
                if graph_delay > 0 and call_num == 1:
                    time.sleep(graph_delay)
                if "view_as_agent_id=" in self.path:
                    return self._json({"ok": True, "data": {"items": [], "next_cursor": None}})
                return self._json({
                    "nodes": [
                        {
                            "name": "Alpha",
                            "running": True,
                            "present": True,
                            "state": "run",
                            "act_state": "work",
                            "retired": False,
                            "provider": "openai",
                            "model": "gpt-5",
                            "last_active": now,
                        }
                    ],
                    "edges": [],
                    "spawn": [],
                    "shown": 1,
                    "total": 1,
                    "observed_at": now,
                })
            if path == "/api/peer-snapshot":
                return self._json({"configured": False, "machines": [], "agents": []})
            if path == "/api/mail-watcher-health":
                return self._json({
                    "ok": True,
                    "watcher_running": True,
                    "status": "green",
                    "data": {
                        "server_ready": True,
                        "signal": {"status": "ok", "pending_count": 0, "oldest_pending_age_seconds": None},
                    },
                })
            if path == "/api/quotas":
                return self._json({"providers": {}, "observed_at": now})
            if path == "/api/messages-since":
                return self._json({"messages": [], "latest_ts": now})
            if path == "/api/custom-portraits":
                return self._json({"portraits": {}})
            if path in ("/api/wsl-anchor", "/api/demo-state", "/telemetry/demo"):
                return self._json({"version": 1, "on": False, "words": [], "identity": None})
            self.send_response(404)
            self.end_headers()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}", state
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=2)


@contextlib.contextmanager
def _delayed_mobile_relay(*, snapshot_delay: float = 0.0, snapshot_fail: bool = False):
    class UpstreamHandler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def _json(self, payload: dict, status: int = 200) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            now = int(time.time())
            if self.path == "/api/agents":
                return self._json({
                    "agents": [
                        {
                            "name": "Alpha",
                            "running": True,
                            "state": "run",
                            "act_state": "work",
                            "retired": False,
                            "provider": "openai",
                            "model": "gpt-5",
                            "last_active": now,
                        }
                    ],
                    "observed_at": now,
                })
            if self.path.startswith("/api/graph"):
                return self._json({
                    "nodes": [
                        {
                            "name": "Alpha",
                            "running": True,
                            "state": "run",
                            "act_state": "work",
                            "retired": False,
                        }
                    ],
                    "edges": [],
                    "spawn": [],
                    "observed_at": now,
                })
            if self.path.startswith("/api/mobile-mail"):
                return self._json({"events": [], "edges": [], "observed_at": now})
            if self.path == "/api/peer-snapshot":
                return self._json({"configured": False, "machines": [], "agents": []})
            if self.path == "/api/quotas":
                return self._json({"providers": {}, "observed_at": now})
            if self.path == "/telemetry/demo":
                return self._json({"version": 1, "on": False, "words": [], "identity": None})
            self.send_response(404)
            self.end_headers()

    upstream = ThreadingHTTPServer(("127.0.0.1", 0), UpstreamHandler)
    up_thread = threading.Thread(target=upstream.serve_forever, daemon=True)
    up_thread.start()

    public_host = "viewer.example.ts.net:9443"
    owner_login = "owner@example.test"
    cfg = relay.Config(
        owner_login,
        f"https://{public_host}",
        listen_port=_free_port(),
        upstream_port=upstream.server_address[1],
        cockpit_port=upstream.server_address[1],
    )
    relay_srv = relay.make_server(cfg, test_port=0)
    relay_thread = threading.Thread(target=relay_srv.serve_forever, daemon=True)
    relay_thread.start()

    snap_calls = {"count": 0}
    snap_lock = threading.Lock()

    class ProxyHandler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def _forward(self):
            if self.path.startswith("/view/snapshot"):
                with snap_lock:
                    snap_calls["count"] += 1
                    first = snap_calls["count"] == 1
                if snapshot_fail:
                    body = b'{"error":"unavailable"}'
                    self.send_response(500)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if snapshot_delay > 0 and first:
                    time.sleep(snapshot_delay)
            length = int(self.headers.get("Content-Length") or "0")
            body = self.rfile.read(length) if length else None
            con = http.client.HTTPConnection("127.0.0.1", relay_srv.server_address[1], timeout=10)
            try:
                hdrs = {"Host": public_host, "Tailscale-User-Login": owner_login}
                if self.command == "POST":
                    hdrs["Origin"] = f"https://{public_host}"
                for k in ("Content-Type", "Content-Length", "Accept"):
                    if self.headers.get(k):
                        hdrs[k] = self.headers.get(k)
                con.request(self.command, self.path, body=body, headers=hdrs)
                resp = con.getresponse()
                data = resp.read()
                self.send_response(resp.status)
                for k, v in resp.getheaders():
                    if k.lower() in ("transfer-encoding", "connection"):
                        continue
                    self.send_header(k, v)
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(data)
            finally:
                con.close()

        do_GET = _forward
        do_HEAD = _forward
        do_POST = _forward

    proxy = ThreadingHTTPServer(("127.0.0.1", 0), ProxyHandler)
    proxy_thread = threading.Thread(target=proxy.serve_forever, daemon=True)
    proxy_thread.start()
    try:
        yield f"http://127.0.0.1:{proxy.server_address[1]}"
    finally:
        proxy.shutdown()
        proxy.server_close()
        proxy_thread.join(timeout=2)
        relay_srv.shutdown()
        relay_srv.server_close()
        relay_thread.join(timeout=2)
        upstream.shutdown()
        upstream.server_close()
        up_thread.join(timeout=2)


@contextlib.contextmanager
def _chromium_page(url: str, *, mobile: bool = False, init_script: str = ""):
    chrome = _find_chrome()
    if not chrome:
        pytest.skip("Chromium is unavailable")
    cdp_port = _free_port()
    profile = tempfile.mkdtemp(prefix="orrery-loading-status-")
    proc = subprocess.Popen(
        [
            chrome,
            "--headless=new",
            "--no-sandbox",
            "--single-process",
            "--disable-gpu",
            "--password-store=basic",
            f"--remote-debugging-port={cdp_port}",
            f"--user-data-dir={profile}",
            "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    client = None
    old_timeout = socket.getdefaulttimeout()
    socket.setdefaulttimeout(20)
    try:
        tabs = None
        for _ in range(80):
            try:
                tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{cdp_port}/json"))
                break
            except OSError:
                time.sleep(0.1)
        if not tabs:
            raise RuntimeError("Chromium CDP endpoint did not start")
        page = next(t for t in tabs if t["type"] == "page")
        client = _WebSocket(page["webSocketDebuggerUrl"])
        client.call("Page.enable")
        client.call("Runtime.enable")
        client.call("Network.enable")
        client.call("Network.setCacheDisabled", cacheDisabled=True)
        if mobile:
            client.call("Emulation.setDeviceMetricsOverride", width=412, height=860, deviceScaleFactor=2, mobile=True)
        else:
            client.call("Emulation.setDeviceMetricsOverride", width=1280, height=800, deviceScaleFactor=1, mobile=False)
        interval_tracker = """
        (() => {
          const active = new Map();
          const origSet = window.setInterval.bind(window);
          const origClear = window.clearInterval.bind(window);
          window.__orreryIntervals = active;
          window.setInterval = function(fn, ms, ...rest) {
            const id = origSet(fn, ms, ...rest);
            active.set(id, {ms, stack: String(fn).slice(0, 120)});
            return id;
          };
          window.clearInterval = function(id) {
            active.delete(id);
            return origClear(id);
          };
        })();
        """
        client.call("Page.addScriptToEvaluateOnNewDocument", source=interval_tracker + "\n" + init_script)
        client.call("Page.navigate", url=url)

        def js(expr: str):
            res = client.call("Runtime.evaluate", expression=expr, returnByValue=True, awaitPromise=True)
            assert not res.get("exceptionDetails"), res
            return res.get("result", {}).get("value")

        def wait(expr: str, timeout: float = 12.0):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if js(expr):
                    return
                time.sleep(0.05)
            raise AssertionError(f"Timed out waiting for: {expr}")

        yield js, wait
    finally:
        if client is not None:
            client.close()
        proc.terminate()
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.wait(timeout=3)
        if proc.poll() is None:
            proc.kill()
        socket.setdefaulttimeout(old_timeout)
        shutil.rmtree(profile, ignore_errors=True)


def _extract_seconds(text: str) -> int:
    match = re.search(r"(\d+)s\b", text or "")
    assert match, f"Expected elapsed seconds in {text!r}"
    return int(match.group(1))


def test_js_syntax_for_all_loading_surfaces() -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is unavailable")
    subprocess.run(
        [
            node,
            "--check",
            "dashboard/global_ui.js",
            "dashboard/mobile/mobile.js",
            "dashboard/mobile/network_view.js",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )


def test_direct_8770_deck_and_network_loading_stage_and_live_elapsed_seconds() -> None:
    # 1. Direct 8770 Deck view (/)
    with _desktop_fixture_server(agents_delay=2.4) as (origin, _):
        with _chromium_page(origin + "/") as (js, wait):
            wait("Boolean(document.querySelector('#deck-loading-stage'))", timeout=5.0)
            initial = js("({box: document.querySelector('#deck-loading')?.innerText || '', stage: document.querySelector('#deck-loading-stage')?.textContent || ''})")
            assert "ACQUIRING TELEMETRY" in initial["box"]
            assert "loading agents" in initial["stage"]
            initial_secs = _extract_seconds(initial["stage"])
            assert initial_secs in (0, 1)

            wait("(() => { const t = document.querySelector('#deck-loading-stage')?.textContent || ''; const m = t.match(/(\\d+)s\\b/); return m && Number(m[1]) >= 2; })()", timeout=5.0)
            mid = js("document.querySelector('#deck-loading-stage')?.textContent || ''")
            assert "loading agents" in mid
            assert _extract_seconds(mid) >= 2

            wait("document.querySelectorAll('#wrap .bay').length === 1", timeout=8.0)
            after = js("({loadingEl: Boolean(document.querySelector('#deck-loading')), bayCount: document.querySelectorAll('#wrap .bay').length, oneSecTimers: [...window.__orreryIntervals.values()].filter(v => v.ms === 1000).length})")
            assert after == {"loadingEl": False, "bayCount": 1, "oneSecTimers": 0}

    # 2. Direct 8770 Network view (/?view=net)
    with _desktop_fixture_server(graph_delay=2.4) as (origin, _):
        with _chromium_page(origin + "/?view=net") as (js, wait):
            wait("Boolean(document.querySelector('#net-loading-stage')) && getComputedStyle(document.querySelector('#net-loading')).display !== 'none'", timeout=5.0)
            initial = js("({box: document.querySelector('#net-loading')?.textContent || '', stage: document.querySelector('#net-loading-stage')?.textContent || '', info: document.querySelector('#netinfo')?.textContent || ''})")
            assert "ACQUIRING TELEMETRY" in initial["box"]
            assert "loading network graph" in initial["stage"]
            assert "ACQUIRING TELEMETRY" in initial["info"]
            assert _extract_seconds(initial["info"]) in (0, 1)

            wait("(() => { const t = document.querySelector('#netinfo')?.textContent || ''; const m = t.match(/(\\d+)s\\b/); return m && Number(m[1]) >= 2; })()", timeout=5.0)
            mid = js("({stage: document.querySelector('#net-loading-stage')?.textContent || '', info: document.querySelector('#netinfo')?.textContent || ''})")
            assert _extract_seconds(mid["stage"]) >= 2
            assert _extract_seconds(mid["info"]) >= 2

            wait("document.querySelectorAll('#gsvg .node:not([data-label-for])').length === 1", timeout=8.0)
            after = js("({hidden: document.querySelector('#net-loading').hidden, display: getComputedStyle(document.querySelector('#net-loading')).display, info: document.querySelector('#netinfo').textContent, oneSecTimers: [...window.__orreryIntervals.values()].filter(v => v.ms === 1000).length})")
            assert after["hidden"] is True
            assert after["display"] == "none"
            assert "1 nodes" in after["info"] and "ACQUIRING TELEMETRY" not in after["info"]
            assert after["oneSecTimers"] == 0


def test_direct_8770_503_busy_stage_and_signal_lost_error_handling() -> None:
    # 503 busy stage updates cleanly and clears when subsequent 200 arrives
    with _desktop_fixture_server(agents_mode="503_then_ok") as (origin, _):
        with _chromium_page(origin + "/") as (js, wait):
            wait("(document.querySelector('#deck-loading-stage')?.textContent || '').includes('503 busy')", timeout=5.0)
            busy_text = js("document.querySelector('#deck-loading-stage')?.textContent || ''")
            assert "retrying after 503 busy" in busy_text
            wait("document.querySelectorAll('#wrap .bay').length === 1", timeout=8.0)
            assert js("document.querySelector('#deck-loading') === null") is True

    # Failed fetch displays SIGNAL LOST and stops loading timer on Deck, Network, and Mobile
    with _desktop_fixture_server(agents_mode="fail") as (origin, _):
        with _chromium_page(origin + "/") as (js, wait):
            wait("(document.querySelector('#wrap')?.innerText || '').includes('SIGNAL LOST')", timeout=5.0)
            state = js("({text: document.querySelector('#wrap')?.innerText || '', oneSecTimers: [...window.__orreryIntervals.values()].filter(v => v.ms === 1000).length})")
            assert "SIGNAL LOST" in state["text"]
            assert state["oneSecTimers"] == 0

    with _desktop_fixture_server(graph_mode="fail") as (origin, _):
        with _chromium_page(origin + "/?view=net") as (js, wait):
            wait("(document.querySelector('#netinfo')?.textContent || '').includes('SIGNAL LOST')", timeout=5.0)
            state = js("({info: document.querySelector('#netinfo')?.textContent || '', box: document.querySelector('#net-loading')?.textContent || '', oneSecTimers: [...window.__orreryIntervals.values()].filter(v => v.ms === 1000).length})")
            assert "SIGNAL LOST" in state["info"]
            assert "SIGNAL LOST" in state["box"]
            assert state["oneSecTimers"] == 0

    with _delayed_mobile_relay(snapshot_fail=True) as origin:
        with _chromium_page(origin + "/", mobile=True) as (js, wait):
            wait("(document.querySelector('#net-loading')?.textContent || '').includes('SIGNAL LOST')", timeout=5.0)
            state = js("({net: document.querySelector('#net-loading')?.textContent || '', info: document.querySelector('#netinfo')?.textContent || '', oneSecTimers: [...window.__orreryIntervals.values()].filter(v => v.ms === 1000).length})")
            assert "SIGNAL LOST" in state["net"]
            assert "SIGNAL LOST" in state["info"]
            assert state["oneSecTimers"] == 0


def test_cockpit_embedded_network_and_global_network_loading_status() -> None:
    # 1. Cockpit-embedded /network/?view=net&embed=1
    with _desktop_fixture_server(graph_delay=2.4) as (origin, _):
        with _chromium_page(origin + "/network/?view=net&embed=1") as (js, wait):
            wait("Boolean(document.body) && document.body.classList.contains('embed') && document.body.dataset.view === 'net'", timeout=5.0)
            wait("(() => { const t = document.querySelector('#netinfo')?.textContent || ''; const m = t.match(/(\\d+)s\\b/); return t.includes('loading network graph') && m && Number(m[1]) >= 2; })()", timeout=6.0)
            wait("document.querySelectorAll('#gsvg .node:not([data-label-for])').length === 1", timeout=8.0)
            after = js("({hidden: document.querySelector('#net-loading').hidden, info: document.querySelector('#netinfo').textContent, oneSecTimers: [...window.__orreryIntervals.values()].filter(v => v.ms === 1000).length})")
            assert after["hidden"] is True
            assert "1 nodes" in after["info"] and "ACQUIRING TELEMETRY" not in after["info"]
            assert after["oneSecTimers"] == 0

    # 2. Global-mode /network/?global=1&view=net&view_as_agent_id=1 (rendered by dashboard/global_page.py)
    with _desktop_fixture_server(agents_delay=1.2, graph_delay=1.4) as (origin, _):
        seed_cap = "sessionStorage.setItem('orrery.operator-capability', 'synthetic-token');"
        with _chromium_page(origin + "/network/?global=1&view=net&view_as_agent_id=1", init_script=seed_cap) as (js, wait):
            wait("Boolean(document.querySelector('#net-loading-stage')) && getComputedStyle(document.querySelector('#net-loading')).display !== 'none'", timeout=5.0)
            initial = js("document.querySelector('#netinfo')?.textContent || ''")
            assert "ACQUIRING TELEMETRY" in initial
            wait("(document.querySelector('#netinfo')?.textContent || '').includes('loading network graph')", timeout=5.0)
            wait("(() => { const t = document.querySelector('#netinfo')?.textContent || ''; const m = t.match(/(\\d+)s\\b/); return t.includes('loading network graph') && m && Number(m[1]) >= 2; })()", timeout=6.0)
            wait("document.querySelectorAll('#gsvg .node:not([data-label-for])').length === 1", timeout=8.0)
            after = js("({hidden: document.querySelector('#net-loading').hidden, info: document.querySelector('#netinfo').textContent, oneSecTimers: [...window.__orreryIntervals.values()].filter(v => v.ms === 1000).length})")
            assert after["hidden"] is True
            assert "1 nodes · 0 visible links" in after["info"] and "ACQUIRING TELEMETRY" not in after["info"]
            assert after["oneSecTimers"] == 0


def test_mobile_telemetry_loading_stage_and_live_elapsed_seconds() -> None:
    with _delayed_mobile_relay(snapshot_delay=2.4) as origin:
        with _chromium_page(origin + "/", mobile=True) as (js, wait):
            wait("(document.querySelector('#net-loading')?.textContent || '').includes('loading snapshot')", timeout=5.0)
            initial = js("({net: document.querySelector('#net-loading')?.textContent || '', events: document.querySelector('#events-loading')?.textContent || '', info: document.querySelector('#netinfo')?.textContent || ''})")
            assert "ACQUIRING TELEMETRY" in initial["net"]
            assert "loading snapshot" in initial["net"]
            assert "ACQUIRING TELEMETRY" in initial["events"]
            assert _extract_seconds(initial["net"]) in (0, 1)

            wait("(() => { const t = document.querySelector('#net-loading')?.textContent || ''; const m = t.match(/(\\d+)s\\b/); return m && Number(m[1]) >= 2; })()", timeout=5.0)
            mid = js("({net: document.querySelector('#net-loading')?.textContent || '', events: document.querySelector('#events-loading')?.textContent || ''})")
            assert _extract_seconds(mid["net"]) >= 2
            assert _extract_seconds(mid["events"]) >= 2

            wait("document.querySelectorAll('#gsvg .node:not([data-label-for])').length === 1", timeout=8.0)
            after = js("({netHidden: document.querySelector('#net-loading').hidden, eventsLoading: Boolean(document.querySelector('#events-loading')), info: document.querySelector('#netinfo').textContent, oneSecTimers: [...window.__orreryIntervals.values()].filter(v => v.ms === 1000).length})")
            assert after["netHidden"] is True
            assert after["eventsLoading"] is False
            assert "agents" in after["info"] and "ACQUIRING TELEMETRY" not in after["info"]
            assert after["oneSecTimers"] == 0
