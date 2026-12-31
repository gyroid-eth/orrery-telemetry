"""Real Chromium tests for PC 8770 NETWORK cloud pills, bot portraits, and #g-work/#g-wait counts."""
from __future__ import annotations

import contextlib
import json
import os
import pwd
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from _chromium_startup import chromium_tabs
from test_dashboard_help_map import _WebSocket

ROOT = Path(__file__).resolve().parents[1]
DASHBOARD = ROOT / "dashboard"
SKIP_PORTS = {8765, 8770, 8781, 8791}


def _valid_png(rgba: tuple[int, int, int, int] = (242, 182, 90, 255)) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack("!I", len(data)) + tag + data + struct.pack("!I", crc)

    ihdr = struct.pack("!IIBBBBB", 1, 1, 8, 6, 0, 0, 0)
    raw = b"\x00" + bytes(rgba)
    idat = zlib.compress(raw)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b"")


def _free_port() -> int:
    for _ in range(100):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        if port not in SKIP_PORTS:
            return port
    raise RuntimeError("No free loopback port available")


def _find_chromium() -> tuple[str | None, str | None]:
    explicit = os.environ.get("ORRERY_TEST_BROWSER_BIN")
    if explicit and Path(explicit).is_file():
        return explicit, None
    pw_home = None
    try:
        pw_home = pwd.getpwuid(os.getuid()).pw_dir
    except KeyError:
        pw_home = None
    for candidate_home in [os.environ.get("HOME"), pw_home]:
        if not candidate_home:
            continue
        cache_dir = Path(candidate_home) / ".cache" / "ms-playwright"
        if cache_dir.is_dir():
            for chrome in sorted(cache_dir.glob("chromium-*/chrome-linux*/chrome")):
                if chrome.is_file() and os.access(chrome, os.X_OK):
                    return str(chrome), candidate_home
            for shell in sorted(cache_dir.glob("chromium_headless_shell-*/chrome-linux*/chrome-headless-shell")):
                if shell.is_file() and os.access(shell, os.X_OK):
                    return str(shell), candidate_home
    preferred = ("google-chrome", "chromium") if sys.platform == "linux" else ("chromium", "google-chrome")
    for name in (*preferred, "chromium-browser"):
        found = shutil.which(name)
        if found:
            return found, pw_home
    return None, None


def _mime_for(path: Path) -> str:
    return {
        ".html": "text/html; charset=utf-8",
        ".js": "application/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".svg": "image/svg+xml",
        ".png": "image/png",
        ".json": "application/json; charset=utf-8",
    }.get(path.suffix.lower(), "application/octet-stream")


@contextlib.contextmanager
def _serve_pc_dashboard(state: dict):
    png = _valid_png()
    portrait_requests: list[str] = []
    lock = threading.Lock()
    state["portrait_requests"] = portrait_requests

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def _send(self, code: int, body: bytes, ctype: str):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, obj: dict | list, status: int = 200):
            self._send(status, json.dumps(obj).encode("utf-8"), "application/json; charset=utf-8")

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path

            if path in ("/", "/index.html", "/network", "/network/"):
                self._send(200, (DASHBOARD / "index.html").read_bytes(), "text/html; charset=utf-8")
                return

            if path == "/api/agents":
                status = int(state.get("agents_status", 200))
                if status != 200:
                    self._json({"ok": False, "error": "busy"}, status=status)
                else:
                    self._json({"agents": state.get("agents", []), "observed_at": int(time.time())})
                return

            if path == "/api/graph":
                self._json(state.get("graph", {"nodes": [], "edges": [], "spawn": [], "total": 0}))
                return

            if path == "/api/peer-snapshot":
                self._json(state.get("peer_snapshot", {"configured": False, "machines": [], "agents": []}))
                return

            if path == "/api/custom-portraits":
                self._json(state.get("custom_portraits", {}))
                return

            if path == "/api/quotas":
                self._json({"providers": {}})
                return

            if path == "/api/mail-watcher-health":
                self._json({"status": "ok", "watcher_running": True})
                return

            if path == "/api/wsl-anchor":
                self._json({"ok": True})
                return

            if path == "/portrait":
                with lock:
                    portrait_requests.append(self.path)
                q = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
                nm = (q.get("name") or [""])[0]
                allowed_local = state.get("local_portraits", set())
                if nm in allowed_local:
                    self._send(200, png, "image/png")
                else:
                    self._send(404, b"no portrait", "text/plain")
                return

            if path.startswith("/api/peer-relay/"):
                with lock:
                    portrait_requests.append(self.path)
                rest = path[len("/api/peer-relay/"):]
                peer_slug, _, sub = rest.partition("/")
                if "/" + sub == "/view/portrait":
                    q = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
                    nm = (q.get("name") or [""])[0]
                    allowed_relay = state.get("relay_portraits", set())
                    if (peer_slug, nm) in allowed_relay:
                        self._send(200, png, "image/png")
                    else:
                        self._json({"ok": False, "error": "portrait_unavailable"}, status=404)
                    return

            rel_path = path[len("/network/"):] if path.startswith("/network/") else path.lstrip("/")
            if rel_path and ".." not in rel_path:
                candidate = (DASHBOARD / rel_path).resolve()
                if candidate.is_file() and candidate.is_relative_to(DASHBOARD.resolve()):
                    self._send(200, candidate.read_bytes(), _mime_for(candidate))
                    return

            self._send(404, b"not found", "text/plain")

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@contextlib.contextmanager
def _chromium_page(url: str, width: int = 1280, height: int = 720):
    chrome, real_home = _find_chromium()
    if not chrome:
        pytest.skip("Chromium is unavailable")
    def _make_cmd(cdp_port: int, profile: str) -> list[str]:
        cmd = [
            chrome,
            "--headless=new",
            "--remote-debugging-address=127.0.0.1",
            f"--remote-debugging-port={cdp_port}",
            f"--user-data-dir={profile}",
            "--use-mock-keychain",
            "--password-store=basic",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-sync",
            "--disable-background-networking",
            "--disable-component-update",
            "--disable-default-apps",
            "--disable-extensions",
            "--disable-dev-shm-usage",
            "about:blank",
        ]
        if os.geteuid() == 0:
            cmd.append("--no-sandbox")
        return cmd

    env = dict(os.environ)
    if real_home:
        env["HOME"] = real_home
    client = None
    old_timeout = socket.getdefaulttimeout()
    socket.setdefaulttimeout(20)
    try:
        with chromium_tabs(_make_cmd, _free_port, prefix="orrery-pc-net-test-", env=env) as tabs:
            page = next(t for t in tabs if t["type"] == "page")
            client = _WebSocket(page["webSocketDebuggerUrl"])
            client.call("Page.enable")
            client.call("Runtime.enable")
            client.call("Network.enable")
            client.call("Network.setCacheDisabled", cacheDisabled=True)
            client.call(
                "Emulation.setDeviceMetricsOverride",
                width=width,
                height=height,
                deviceScaleFactor=1,
                mobile=False,
            )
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

            yield js, wait, client
    finally:
        if client is not None:
            client.close()
        socket.setdefaulttimeout(old_timeout)


def _two_machine_fixture(local_slug: str, remote_slug: str, *, use_emoji: bool = False):
    local_style = (
        {"glyph": "🚀", "glyph_id": "emoji", "emoji": "🚀", "color": "#f2b65a", "tone_token": "local"}
        if use_emoji
        else {"glyph": "◆", "glyph_id": "diamond", "emoji": None, "color": "#f2b65a", "tone_token": "local"}
    )
    remote_style = (
        {"glyph": "🍎", "glyph_id": "emoji", "emoji": "🍎", "color": "#68b6d6", "tone_token": "peer-a"}
        if use_emoji
        else {"glyph": "▲", "glyph_id": "triangle", "emoji": None, "color": "#68b6d6", "tone_token": "peer-a"}
    )
    local_id = f"peer-{local_slug}"
    remote_id = f"peer-{remote_slug}"

    local_nodes = [
        {"name": f"LocalLead{i}", "running": True, "state": "run", "act_state": "work" if i == 0 else "wait", "retired": False}
        for i in range(6)
    ]
    local_edges = [
        {"source": "LocalLead0", "target": f"LocalLead{i}", "count": 2}
        for i in range(1, 6)
    ] + [{"source": "LocalLead0", "target": f"PeerWorker0@{remote_slug}", "count": 3}]

    remote_agents = [
        {
            "name": f"PeerWorker{i}",
            "qualified_name": f"PeerWorker{i}@{remote_slug}",
            "machine_id": remote_id,
            "machine_slug": remote_slug,
            "isLocal": False,
            "shareable": True,
            "running": True,
            "act_state": "work" if i < 2 else "wait",
        }
        for i in range(4)
    ]

    peer_snapshot = {
        "configured": True,
        "machines": [
            {"id": local_id, "name": local_slug, "slug": local_slug, "isLocal": True, "shareable": True, **local_style},
            {"id": remote_id, "name": remote_slug, "slug": remote_slug, "isLocal": False, "shareable": True, **remote_style},
        ],
        "agents": remote_agents,
        "messages": [],
    }
    return {
        "agents": [{"category": "agent", **n} for n in local_nodes],
        "graph": {"nodes": local_nodes, "edges": local_edges, "spawn": [], "total": len(local_nodes)},
        "peer_snapshot": peer_snapshot,
    }


@pytest.mark.parametrize("path", ["/?view=net", "/network/?view=net&embed=1"])
def test_network_node_under_stationary_mouse_waits_for_motion(path):
    with _serve_pc_dashboard(_two_machine_fixture("alpha", "beta")) as origin:
        with _chromium_page(origin + path) as (js, wait, client):
            wait("document.querySelector('#gsvg .ring') && simRAF===0")
            point = js("""(() => {
              const ring=document.querySelector('#gsvg .ring'), r=ring.getBoundingClientRect();
              window.nodeUnderMouse=ring.parentNode;
              nodeUnderMouse.style.translate='0 -2000px';
              nodeUnderMouse.addEventListener('mouseenter',()=>window.nodeEntered=true);
              return {x:Math.round(r.left+r.width/2),y:Math.round(r.top+r.height/2)};
            })()""")
            client.call("Input.dispatchMouseEvent", type="mouseMoved", **point)
            assert js("!window.nodeEntered && !gtip.classList.contains('on')")
            js("nodeUnderMouse.style.translate=''")
            wait("window.nodeEntered && nodeUnderMouse.matches(':hover')", timeout=2)
            assert js("!gtip.classList.contains('on') && !document.getElementById('net').matches('.focus')")
            point["x"] += 1
            client.call("Input.dispatchMouseEvent", type="mouseMoved", **point)
            assert js("gtip.classList.contains('on') && document.getElementById('net').matches('.focus')")
            client.call("Input.dispatchMouseEvent", type="mouseMoved", x=8, y=8)
            assert js("!gtip.classList.contains('on')")
            client.call("Input.dispatchMouseEvent", type="mouseMoved", **point)
            assert js("gtip.classList.contains('on')")
            left = js("gtip.style.left")
            point["x"] += 1
            client.call("Input.dispatchMouseEvent", type="mouseMoved", **point)
            assert js("gtip.style.left") != left


@pytest.mark.parametrize(
    "local_slug,remote_slug,use_emoji,path_suffix,viewport",
    [
        ("alpha", "beta", False, "/?view=net", (1280, 720)),
        ("beta", "alpha", False, "/?view=net", (1280, 720)),
        ("alpha", "beta", True, "/network/?view=net&embed=1", (760, 380)),
        ("beta", "alpha", True, "/network/?view=net&embed=1", (760, 380)),
    ],
)
def test_chromium_both_machine_cloud_pills_visible_inside_viewport(
    local_slug: str,
    remote_slug: str,
    use_emoji: bool,
    path_suffix: str,
    viewport: tuple[int, int],
) -> None:
    state = _two_machine_fixture(local_slug, remote_slug, use_emoji=use_emoji)
    with _serve_pc_dashboard(state) as origin:
        with _chromium_page(origin + path_suffix, width=viewport[0], height=viewport[1]) as (js, wait, _):
            wait(
                "typeof window.OrreryNetworkCore !== 'undefined' "
                "&& document.querySelectorAll('#gsvg .peer-cloud').length === 2 "
                "&& typeof simRAF !== 'undefined' && simRAF === 0",
                timeout=15.0,
            )
            info = js(
                """(() => {
                  const svg = document.getElementById('gsvg');
                  const svgR = svg.getBoundingClientRect();
                  const tool = document.querySelector('#net .nettool');
                  const toolR = tool ? tool.getBoundingClientRect() : null;
                  const clouds = [...svg.querySelectorAll('.peer-cloud')].map(c => {
                    const label = c.querySelector('.peer-cloud-label');
                    const pill = c.querySelector('.peer-cloud-pill');
                    const text = c.querySelector('.peer-cloud-text');
                    const r = (pill || label).getBoundingClientRect();
                    return {
                      machineId: c.dataset.machineId,
                      text: text ? text.textContent.trim() : '',
                      rect: {left: r.left, right: r.right, top: r.top, bottom: r.bottom, width: r.width, height: r.height},
                    };
                  });
                  return {
                    svgRect: {left: svgR.left, right: svgR.right, top: svgR.top, bottom: svgR.bottom},
                    toolRect: toolR ? {left: toolR.left, right: toolR.right, top: toolR.top, bottom: toolR.bottom} : null,
                    clouds,
                  };
                })()"""
            )

    svg_rect = info["svgRect"]
    tool_rect = info["toolRect"]
    by_id = {c["machineId"]: c for c in info["clouds"]}
    assert set(by_id) == {f"peer-{local_slug}", f"peer-{remote_slug}"}
    for machine_id, expected_name in [(f"peer-{local_slug}", local_slug), (f"peer-{remote_slug}", remote_slug)]:
        cloud = by_id[machine_id]
        r = cloud["rect"]
        assert cloud["text"] == expected_name
        assert r["width"] > 10 and r["height"] > 10
        assert r["left"] >= svg_rect["left"] - 0.5
        assert r["right"] <= svg_rect["right"] + 0.5
        assert r["top"] >= svg_rect["top"] - 0.5
        assert r["bottom"] <= svg_rect["bottom"] + 0.5
        if tool_rect:
            overlaps_tool = not (
                r["right"] <= tool_rect["left"]
                or r["left"] >= tool_rect["right"]
                or r["bottom"] <= tool_rect["top"]
                or r["top"] >= tool_rect["bottom"]
            )
            assert not overlaps_tool, (machine_id, r, tool_rect)


def test_chromium_local_and_remote_bot_portraits_and_404_fallback() -> None:
    nodes = [
        {"name": "AlphaBot", "running": True, "state": "run", "act_state": "work", "retired": False},
        {"name": "BetaBot@beta", "running": True, "state": "run", "act_state": "wait", "retired": False},
        {"name": "CalmGauss@beta", "running": True, "state": "run", "act_state": "wait", "retired": False},
        {"name": "PhantomBot@beta", "running": True, "state": "run", "act_state": "wait", "retired": False},
    ]
    peer_snapshot = {
        "configured": True,
        "machines": [
            {"id": "peer-alpha", "name": "alpha", "slug": "alpha", "glyph": "◆", "glyph_id": "diamond", "color": "#f2b65a", "tone_token": "local", "isLocal": True, "shareable": True},
            {"id": "peer-beta", "name": "beta", "slug": "beta", "glyph": "▲", "glyph_id": "triangle", "color": "#68b6d6", "tone_token": "peer-a", "isLocal": False, "shareable": True},
        ],
        "agents": [
            {"name": "BetaBot", "qualified_name": "BetaBot@beta", "machine_id": "peer-beta", "machine_slug": "beta", "isLocal": False, "shareable": True, "running": True, "act_state": "wait"},
            {"name": "CalmGauss", "qualified_name": "CalmGauss@beta", "machine_id": "peer-beta", "machine_slug": "beta", "isLocal": False, "shareable": True, "running": True, "act_state": "wait"},
            {"name": "PhantomBot", "qualified_name": "PhantomBot@beta", "machine_id": "peer-beta", "machine_slug": "beta", "isLocal": False, "shareable": True, "running": True, "act_state": "wait"},
        ],
        "messages": [],
    }
    state = {
        "agents": [{"category": "agent", **n} for n in nodes[:1]],
        "graph": {
            "nodes": nodes,
            "edges": [{"source": "AlphaBot", "target": "BetaBot@beta", "count": 1}],
            "spawn": [],
            "total": len(nodes),
        },
        "peer_snapshot": peer_snapshot,
        "local_portraits": {"AlphaBot", "CalmGauss"},
        "relay_portraits": {("beta", "BetaBot")},
    }

    with _serve_pc_dashboard(state) as origin:
        with _chromium_page(origin + "/?view=net", width=1280, height=720) as (js, wait, _):
            wait(
                "typeof gEls !== 'undefined' && gEls.node && gEls.node.size === 4 "
                "&& gEls.node.get('CalmGauss@beta')?.grp.querySelector('.pimg')?.getAttribute('href') === '/portrait?name=CalmGauss&hi=1' "
                "&& gEls.node.get('PhantomBot@beta')?.grp.querySelector('.pimg')?.style.display === 'none'",
                timeout=12.0,
            )
            # Allow any potential extra error retries to settle so a retry loop would be caught.
            time.sleep(0.25)
            dom = js(
                """(() => {
                  const out = {};
                  for (const [name, entry] of gEls.node.entries()) {
                    const img = entry.grp.querySelector('.pimg');
                    const dot = entry.grp.querySelector('.dot');
                    const imgR = img ? img.getBoundingClientRect() : null;
                    const dotR = dot ? dot.getBoundingClientRect() : null;
                    out[name] = {
                      hasImg: Boolean(img),
                      href: img ? img.getAttribute('href') : null,
                      hidden: img ? Boolean(img.hidden) : null,
                      display: img ? getComputedStyle(img).display : null,
                      imgWidth: imgR ? imgR.width : 0,
                      imgHeight: imgR ? imgR.height : 0,
                      dotDisplay: dot ? getComputedStyle(dot).display : null,
                      dotWidth: dotR ? dotR.width : 0,
                    };
                  }
                  return out;
                })()"""
            )

    reqs = state["portrait_requests"]
    assert dom["AlphaBot"]["hasImg"] is True
    assert dom["AlphaBot"]["href"] == "/portrait?name=AlphaBot&hi=1"
    assert dom["AlphaBot"]["hidden"] is False and dom["AlphaBot"]["display"] != "none"
    assert dom["AlphaBot"]["imgWidth"] > 0 and dom["AlphaBot"]["imgHeight"] > 0

    assert dom["BetaBot@beta"]["hasImg"] is True
    assert dom["BetaBot@beta"]["href"] == "/api/peer-relay/beta/view/portrait?name=BetaBot"
    assert dom["BetaBot@beta"]["hidden"] is False and dom["BetaBot@beta"]["display"] != "none"
    assert dom["BetaBot@beta"]["imgWidth"] > 0 and dom["BetaBot@beta"]["imgHeight"] > 0

    assert dom["CalmGauss@beta"]["hasImg"] is True
    assert dom["CalmGauss@beta"]["href"] == "/portrait?name=CalmGauss&hi=1"
    assert dom["CalmGauss@beta"]["hidden"] is False and dom["CalmGauss@beta"]["display"] != "none"
    assert dom["CalmGauss@beta"]["imgWidth"] > 0 and dom["CalmGauss@beta"]["imgHeight"] > 0

    assert dom["PhantomBot@beta"]["hasImg"] is True
    assert dom["PhantomBot@beta"]["hidden"] is True and dom["PhantomBot@beta"]["display"] == "none"
    assert dom["PhantomBot@beta"]["imgWidth"] == 0
    assert dom["PhantomBot@beta"]["dotDisplay"] != "none" and dom["PhantomBot@beta"]["dotWidth"] > 0

    # Strict query hygiene on peer-relay requests and one-shot guard (no loop).
    beta_reqs = [r for r in reqs if "/api/peer-relay/beta/view/portrait" in r]
    assert all(r.startswith("/api/peer-relay/beta/view/portrait?name=") and "&" not in r for r in beta_reqs), beta_reqs
    assert reqs.count("/api/peer-relay/beta/view/portrait?name=PhantomBot") == 1
    assert reqs.count("/portrait?name=PhantomBot&hi=1") == 1
    assert not any(r == "/portrait?name=PhantomBot" for r in reqs)


@pytest.mark.parametrize(
    "path_suffix,agents_status",
    [
        ("/", 200),
        ("/?view=net", 200),
        ("/network/?view=net&embed=1", 200),
        ("/network/?view=net&embed=1", 503),
    ],
)
def test_chromium_top_bar_work_and_wait_counts_match_multimachine_summary(
    path_suffix: str,
    agents_status: int,
) -> None:
    # Local: 1 working + 3 waiting (+ 1 retired ignored); Remote: 3 working + 6 waiting -> 4 working, 9 waiting.
    local_agents = [
        {"name": "LocalWork0", "category": "agent", "running": True, "state": "run", "act_state": "work", "retired": False},
        {"name": "LocalWait0", "category": "agent", "running": True, "state": "run", "act_state": "wait", "retired": False},
        {"name": "LocalWait1", "category": "agent", "running": True, "state": "run", "act_state": "wait", "retired": False},
        {"name": "LocalWait2", "category": "agent", "running": True, "state": "run", "act_state": "wait", "retired": False},
        {"name": "LocalRetired", "category": "retired", "running": False, "state": "gone", "act_state": "", "retired": True},
    ]
    remote_agents = [
        {
            "name": f"RemoteWork{i}",
            "qualified_name": f"RemoteWork{i}@beta",
            "machine_id": "peer-beta",
            "machine_slug": "beta",
            "isLocal": False,
            "shareable": True,
            "running": True,
            "act_state": "work",
        }
        for i in range(3)
    ] + [
        {
            "name": f"RemoteWait{i}",
            "qualified_name": f"RemoteWait{i}@beta",
            "machine_id": "peer-beta",
            "machine_slug": "beta",
            "isLocal": False,
            "shareable": True,
            "running": True,
            "act_state": "wait",
        }
        for i in range(6)
    ]
    peer_snapshot = {
        "configured": True,
        "machines": [
            {"id": "peer-alpha", "name": "alpha", "slug": "alpha", "glyph": "◆", "glyph_id": "diamond", "color": "#f2b65a", "tone_token": "local", "isLocal": True, "shareable": True},
            {"id": "peer-beta", "name": "beta", "slug": "beta", "glyph": "▲", "glyph_id": "triangle", "color": "#68b6d6", "tone_token": "peer-a", "isLocal": False, "shareable": True},
        ],
        "agents": remote_agents,
        "messages": [],
    }
    state = {
        "agents_status": agents_status,
        "agents": local_agents,
        "graph": {
            "nodes": [a for a in local_agents if not a["retired"]],
            "edges": [{"source": "LocalWork0", "target": "LocalWait0", "count": 1}],
            "spawn": [],
            "total": 4,
        },
        "peer_snapshot": peer_snapshot,
    }

    with _serve_pc_dashboard(state) as origin:
        with _chromium_page(origin + path_suffix, width=1280, height=720) as (js, wait, _):
            wait(
                "typeof window.OrreryNetworkCore !== 'undefined' "
                "&& document.getElementById('g-work')?.textContent === '4' "
                "&& document.getElementById('g-wait')?.textContent === '9'",
                timeout=12.0,
            )
            got = js(
                "({work: document.getElementById('g-work').textContent, "
                "wait: document.getElementById('g-wait').textContent, "
                "view: document.body.dataset.view})"
            )

    assert got["work"] == "4"
    assert got["wait"] == "9"


def test_mobile_network_view_remote_portrait_relay_and_one_shot_fallback() -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is unavailable")
    script = """
const fs = require('fs');
class StyleMap {
  constructor() { this.map = {}; }
  setProperty(k, v) { this.map[k] = String(v); }
  removeProperty(k) { delete this.map[k]; }
  getPropertyValue(k) { return this.map[k] || ''; }
}
class ClassList {
  constructor(el) { this.el = el; }
  _set() { return new Set(String(this.el.attrs.class || '').split(/\\s+/).filter(Boolean)); }
  _save(s) { this.el.attrs.class = [...s].join(' '); }
  add(...xs) { const s = this._set(); xs.forEach(x => s.add(x)); this._save(s); }
  remove(...xs) { const s = this._set(); xs.forEach(x => s.delete(x)); this._save(s); }
  toggle(x, f) { const s = this._set(); const on = f === undefined ? !s.has(x) : Boolean(f); if (on) s.add(x); else s.delete(x); this._save(s); return on; }
  contains(x) { return this._set().has(x); }
}
class El {
  constructor(tag, attrs = {}) {
    this.tag = this.tagName = tag; this.attrs = {...attrs};
    this.children = []; this.dataset = {}; this.textContent = ''; this.value = '';
    this.listeners = {}; this.style = new StyleMap(); this.classList = new ClassList(this);
  }
  get className() { return this.attrs.class || ''; }
  set className(v) { this.attrs.class = String(v); }
  setAttribute(k, v) {
    this.attrs[k] = String(v);
    if (k.startsWith('data-')) {
      const key = k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
      this.dataset[key] = String(v);
    }
  }
  getAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k) ? this.attrs[k] : null; }
  removeAttribute(k) {
    delete this.attrs[k];
    if (k.startsWith('data-')) {
      const key = k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase());
      delete this.dataset[key];
    }
  }
  addEventListener(ev, fn) { (this.listeners[ev] ||= []).push(fn); }
  trigger(ev) { for (const fn of (this.listeners[ev] || [])) fn(); }
  prepend(x) { this.children.unshift(x); x.parent = this; }
  appendChild(e) { if (e.parent) e.parent.children = e.parent.children.filter(x => x !== e); this.children.push(e); e.parent = this; return e; }
  append(...xs) { for (const x of xs) if (x && typeof x === 'object') this.appendChild(x); }
  insertBefore(e, ref) { const i = this.children.indexOf(ref); if (i < 0) return this.appendChild(e); this.children.splice(i, 0, e); e.parent = this; return e; }
  remove() { if (this.parent) this.parent.children = this.parent.children.filter(x => x !== this); }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  querySelectorAll(sel) {
    const parts = sel.split(',').map(s => s.trim()), out = [];
    const match = (el, p) => p.startsWith('.') ? String(el.attrs.class || '').split(/\\s+/).includes(p.slice(1)) : p === el.tag;
    (function walk(el) { for (const ch of el.children) { if (parts.some(p => match(ch, p))) out.push(ch); walk(ch); } })(this);
    return out;
  }
  getBoundingClientRect() { return {width: 390, height: 600, left: 0, top: 0}; }
}
const byId = new Map(['gsvg','net','netinfo','zoom-label','agent-search','agent-results','search-clear','nctl-rows','nc-reset','peer-machines-legend','graph-panel'].map(id => [id, new El(id === 'gsvg' ? 'svg' : 'div', {id})]));
global.document = {
  getElementById: id => byId.get(id) || new El('div'),
  querySelector: () => new El('button'),
  querySelectorAll: () => [],
  createElementNS: (_, t) => new El(t),
  createElement: t => new El(t),
  hidden: false, activeElement: null, contains: () => false,
};
global.location = {href: 'http://127.0.0.1:8781/'};
const core = require('./dashboard/network_core.js');
global.window = {
  addEventListener(){},
  OrreryNetworkCore: core,
  OrreryMobileComets: {MailComets: class { update(){} raise(){} placeCaptions(){} pause(){} }},
};
global.matchMedia = () => ({matches: false});
global.localStorage = {getItem: () => null, setItem(){}};
global.performance = {now: () => 0};
global.requestAnimationFrame = () => 1;
Date.now = () => 0;
eval(fs.readFileSync('./dashboard/local_model_makers.js', 'utf8'));
eval(fs.readFileSync('./dashboard/network_node.js', 'utf8'));
global.ResizeObserver = class { observe() {} };
global.MutationObserver = class { observe() {} };
document.documentElement = {dataset: {demoSync: 'ready'}};
document.body = new El('body');
eval(fs.readFileSync('./dashboard/mobile/network_view.js', 'utf8'));
const nv = new window.OrreryMobileNetwork();
const rem = nv.renderNode('BetaBot@beta', {displayName: 'BetaBot', isRemote: true, machineId: 'peer-beta', machineName: 'beta', machineSlug: 'beta', running: true, state: 'run'});
const img = rem.querySelector('.pimg');
const initialHref = img.getAttribute('href');
img.trigger('error');
const fallbackHref = img.getAttribute('href');
img.trigger('error');
const afterExhaustedImg = rem.querySelector('.pimg');
const initials = rem.querySelector('.portrait-initials');
const loc = nv.renderNode('AlphaBot', {displayName: 'AlphaBot', isRemote: false, running: true, state: 'run'});
const locHref = loc.querySelector('.pimg').getAttribute('href');
console.log(JSON.stringify({initialHref, fallbackHref, hasImgAfterExhausted: Boolean(afterExhaustedImg), initials: initials ? initials.textContent : null, locHref}));
"""
    res = subprocess.run([node, "-e", script], cwd=ROOT, capture_output=True, text=True, check=True, timeout=15)
    got = json.loads(res.stdout)
    assert got["initialHref"] == "/view/peer-relay/beta/view/portrait?name=BetaBot"
    assert got["fallbackHref"] == "/view/portrait?name=BetaBot"
    assert got["hasImgAfterExhausted"] is False
    assert got["initials"] == "Be"
    assert got["locHref"] == "/view/portrait?name=AlphaBot"

