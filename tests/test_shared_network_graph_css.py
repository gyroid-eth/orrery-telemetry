"""Tests for the shared dashboard/network_graph.css stylesheet and HTTP wiring."""
from __future__ import annotations

from contextlib import contextmanager
import http.client
import json
from pathlib import Path
import re
import shutil
import subprocess
import threading
import urllib.parse

import pytest

from _dashboard_http_fixture import dashboard_http_fixture, install_offline_quotas
from dashboard import mobile_relay as relay
from dashboard import server as dashboard


ROOT = Path(__file__).resolve().parents[1]
CSS_PATH = ROOT / "dashboard" / "network_graph.css"
PC_HTML = ROOT / "dashboard" / "index.html"
MOBILE_HTML = ROOT / "dashboard" / "mobile" / "index.html"
MOBILE_ORIGIN = "https://viewer.example.ts.net:9443"
MOBILE_HEADERS = {
    "Host": "viewer.example.ts.net:9443",
    "Tailscale-User-Login": "owner@example.test",
    "Origin": MOBILE_ORIGIN,
}


@contextmanager
def _serve(httpd):
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield httpd.server_address[1]
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)
        assert not thread.is_alive()


def _http_request(port: int, path: str, *, method: str = "GET", headers: dict[str, str] | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        conn.request(method, path, headers=headers or {})
        resp = conn.getresponse()
        body = resp.read()
        return resp.status, dict(resp.getheaders()), body
    finally:
        conn.close()


class _NullStore:
    def snapshot(self, _window: str):
        return {"schema": 1, "sources": {"agents": {"status": "available"}}, "agents": []}


def test_dashboard_and_mobile_link_shared_network_graph_css():
    pc_html = PC_HTML.read_text(encoding="utf-8")
    mobile_html = MOBILE_HTML.read_text(encoding="utf-8")

    assert '<link rel="stylesheet" href="network_graph.css">' in pc_html
    assert 'href="/network_graph.css"' not in pc_html
    assert '<link rel="stylesheet" href="/network_graph.css">' in mobile_html

    net_pos = mobile_html.index('<link rel="stylesheet" href="/network.css">')
    graph_pos = mobile_html.index('<link rel="stylesheet" href="/network_graph.css">')
    mobile_pos = mobile_html.index('<link rel="stylesheet" href="/mobile.css">')
    assert net_pos < graph_pos < mobile_pos

    style_match = re.search(
        r'<style id="agentstack-dashboard-styles">(.*?)</style>',
        pc_html,
        re.DOTALL,
    )
    assert style_match is not None
    inline_css = style_match.group(1)
    for extracted_marker in (
        ".peer-clouds-layer",
        ".node .ctx-arc",
        ".node .motion-ring",
        ".node .annot-pill",
        ".node.remote-node",
    ):
        assert extracted_marker not in inline_css


def test_network_graph_css_scopes_selectors_and_contains_shared_visual_rules():
    css = CSS_PATH.read_text(encoding="utf-8")
    scope = ":is(#net, .miniorrery.telemetry-physics)"
    assert scope in css

    stripped = re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)
    # Strip @keyframes bodies so only rule selectors are checked for scoping.
    no_keyframes = re.sub(r"@keyframes\s+[\w-]+\s*\{(?:[^{}]*\{[^{}]*\})*[^}]*\}", "", stripped)
    no_media_wrap = re.sub(r"@media\s*\([^)]*\)\s*\{", "", no_keyframes)
    selectors = re.findall(r"(?:^|\})([^{}]+)\{", no_media_wrap)
    assert selectors

    def _split_top_level_commas(text: str) -> list[str]:
        parts: list[str] = []
        depth = 0
        start = 0
        for idx, ch in enumerate(text):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth = max(0, depth - 1)
            elif ch == "," and depth == 0:
                parts.append(text[start:idx])
                start = idx + 1
        parts.append(text[start:])
        return parts

    for group in selectors:
        for sel in _split_top_level_commas(group):
            s = sel.strip()
            if s:
                assert scope in s, f"Unscoped selector in network_graph.css: {s}"

    # Node typography and role pills
    assert "var(--serif, 'Fraunces', Georgia, serif)" in css
    assert "var(--mono, 'IBM Plex Mono', monospace)" in css
    assert "var(--bg, #0d0f12)" in css
    assert "var(--ink, #ece5d6)" in css
    assert "var(--amber, #f2b65a)" in css
    label = css.split(scope + " .node text {", 1)[1].split("}", 1)[0]
    assert "stroke: none;" in label and "paint-order" not in label
    for selector in (".edge-count", ".node :is(.askbub .bx, .qbub .bq)", ".node[data-label-for] > text ~ text"):
        rule = css.split(scope + " " + selector + " {", 1)[1].split("}", 1)[0]
        assert "paint-order: stroke;" in rule and "stroke-width:" in rule
    for token in (".name", ".nlab", ".nlab-subst", ".annot-pill", ".annot-lab"):
        assert token in css

    # Edges and translucent arrowheads
    for token in (".edge", ".edge.spawn", ".edge-hit", ".edge-count", "#mk-c", "#mk-s", ".arrow"):
        assert token in css

    # Soft Nebula clouds (tone tokens, custom color, light theme)
    for token in (
        ".peer-cloud",
        ".peer-cloud-veil",
        ".peer-cloud-core",
        ".peer-cloud-pill",
        ".peer-cloud-shape",
        ".peer-cloud-emoji",
        ".peer-cloud-label",
        ".tone-local",
        ".tone-peer-a",
        ".tone-peer-b",
        ".tone-peer-c",
        ".tone-peer-d",
        '[data-custom-color="1"]',
        'html[data-color-theme="light"]',
    ):
        assert token in css

    # Remote node rings (0.55 static / 1.0 working + glow, selected .selnode amber)
    assert ".remote-node" in css
    assert '[data-peer-remote="1"]' in css
    assert "stroke-opacity: .55" in css
    assert "drop-shadow(" in css
    assert ".selnode" in css


def _css_rules(css_text: str) -> list[tuple[str, str]]:
    stripped = re.sub(r"/\*.*?\*/", "", css_text, flags=re.DOTALL)
    no_keyframes = re.sub(r"@keyframes\s+[\w-]+\s*\{(?:[^{}]*\{[^{}]*\})*[^}]*\}", "", stripped)
    no_media_wrap = re.sub(r"@media\s*\([^)]*\)\s*\{", "", no_keyframes)
    return [
        (sel.strip(), body.strip())
        for sel, body in re.findall(r"([^{}]+)\{([^{}]+)\}", no_media_wrap)
    ]


def test_remote_and_multi_machine_ctx_arc_and_no_purple_child_disc():
    css = CSS_PATH.read_text(encoding="utf-8")
    rules = _css_rules(css)

    ctx_arc_bodies = [body for sel, body in rules if sel.endswith(".node .ctx-arc") or ".ctx-arc:not(.ctx-low)" in sel]
    ctx_glow_bodies = [body for sel, body in rules if sel.endswith(".node .ctx-arc-glow") or ".ctx-arc-glow:not(.ctx-low)" in sel]
    assert ctx_arc_bodies and any("var(--machine-color, var(--amber, #f2b65a))" in b for b in ctx_arc_bodies)
    assert ctx_glow_bodies and any("var(--machine-color, var(--amber, #f2b65a))" in b for b in ctx_glow_bodies)

    remote_ctx_rules = [
        (sel, body) for sel, body in rules
        if (".remote-node" in sel or '[data-peer-remote="1"]' in sel)
        and (".ctx-arc" in sel or ".ctx-arc-glow" in sel)
        and ":not(.ctx-low)" in sel
    ]
    assert remote_ctx_rules and all("var(--machine-color," in body for _, body in remote_ctx_rules)

    low_rules = [(sel, body) for sel, body in rules if ".ctx-low" in sel and ":not(.ctx-low)" not in sel]
    assert low_rules and any("#ff6a5d" in body for _, body in low_rules)
    remote_low_rules = [
        (sel, body) for sel, body in low_rules
        if ".remote-node" in sel or '[data-peer-remote="1"]' in sel
    ]
    assert remote_low_rules and all("#ff6a5d" in body and "--machine-color" not in body for _, body in remote_low_rules)

    remote_prole_rules = [
        (sel, body) for sel, body in rules
        if (".remote-node" in sel or '[data-peer-remote="1"]' in sel) and ".prole" in sel and "stroke:" in body
    ]
    assert remote_prole_rules
    for _, body in remote_prole_rules:
        assert "var(--machine-color," in body
        assert "#9d7bff" not in body.lower()
        assert "#b48ef0" not in body.lower()
        assert "#b58be0" not in body.lower()
        assert "--ln-remote" not in body

    remote_dot_rules = [
        (sel, body) for sel, body in rules
        if (".remote-node" in sel or '[data-peer-remote="1"]' in sel) and ".dot" in sel and "fill:" in body
    ]
    assert remote_dot_rules
    for _, body in remote_dot_rules:
        assert "var(--machine-color," in body
        assert "#9d7bff" not in body.lower()
        assert "#b48ef0" not in body.lower()
        assert "--ln-remote" not in body


def test_local_nodes_do_not_color_rings_by_parent_child_role():
    """Connected local nodes share the calm machine-color ring instead of purple/green role rings."""
    rules = _css_rules(CSS_PATH.read_text(encoding="utf-8"))
    for sel, body in rules:
        if any(cls in sel for cls in (".sp-parent", ".sp-child", ".sp-both")) and (
            ".remote-node" not in sel and '[data-peer-remote="1"]' not in sel
        ):
            assert not any(tok in body for tok in ("--ln-local", "--ln-remote", "--ln-delegate", "#b58be0", "#5fb3a3", "#83b06a")), (
                f"role-colored rule remains: {sel} {{{body}}}"
            )
    prole_rules = [body for sel, body in rules if sel.endswith(" .node .prole")]
    assert prole_rules and any("var(--machine-color," in body for body in prole_rules)


def test_network_node_sets_machine_color_var_for_multi_machine_and_preserves_single_machine():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is unavailable")
    src = (
        (ROOT / "dashboard" / "network_core.js").read_text(encoding="utf-8")
        + "\n"
        + (ROOT / "dashboard" / "local_model_makers.js").read_text(encoding="utf-8")
        + "\n"
        + (ROOT / "dashboard" / "network_node.js").read_text(encoding="utf-8")
    )
    script = f"""
class StyleMap {{
  constructor() {{ this.map = {{}}; }}
  setProperty(k, v) {{ this.map[k] = String(v); }}
  getPropertyValue(k) {{ return this.map[k] || ''; }}
}}
class El {{
  constructor(tag) {{
    this.tag = tag; this.attrs = {{}}; this.children = []; this.textContent = '';
    this.dataset = {{}}; this.style = new StyleMap();
    this.classList = {{ add: x => this.attrs.class += ' ' + x }};
  }}
  setAttribute(k, v) {{ this.attrs[k] = String(v); }}
  appendChild(x) {{ this.children.push(x); return x; }}
  insertBefore(x, b) {{ this.children.splice(this.children.indexOf(b), 0, x); }}
  querySelectorAll() {{ return []; }}
  addEventListener() {{}}
}}
global.document = {{ createElementNS: (_, t) => new El(t) }};
global.window = {{}};
Date.now = () => 0;
{src}
const api = window.OrreryNetworkNode;
const find = (el, pred) => pred(el) ? el : el.children.map(ch => find(ch, pred)).find(Boolean) || null;
const single = api.render('Alpha', {{state: 'run', running: true, role: 'none', ctxUsed: 40}}, {{avatar: () => 'Curie'}});
const multiLocal = api.render('Beta', {{state: 'run', running: true, role: 'parent', ctxUsed: 40, isRemote: false, machineColor: '#63c98a'}}, {{avatar: () => 'Curie'}});
const remoteChild = api.render('Gamma@peer-two', {{displayName: 'Gamma', state: 'run', running: true, role: 'child', ctxUsed: 40, isRemote: true, machineTone: 'peer-b', machineColor: '#68b6d6'}}, {{avatar: () => 'Gauss'}});
console.log(JSON.stringify({{
  singleAttr: single.attrs['data-machine-color'] || null,
  singleVar: single.style.getPropertyValue('--machine-color') || null,
  multiLocalAttr: multiLocal.attrs['data-machine-color'] || null,
  multiLocalVar: multiLocal.style.getPropertyValue('--machine-color') || null,
  multiLocalRingStroke: find(multiLocal, e => e.attrs.class === 'ring').attrs.stroke || null,
  remoteClass: remoteChild.attrs.class,
  remoteAttr: remoteChild.attrs['data-machine-color'] || null,
  remoteVar: remoteChild.style.getPropertyValue('--machine-color') || null,
  remoteRingStroke: find(remoteChild, e => e.attrs.class === 'ring').attrs.stroke || null,
  remoteProleStroke: find(remoteChild, e => e.attrs.class === 'prole').attrs.stroke || null,
}}));
"""
    got = json.loads(subprocess.run([node, "-e", script], capture_output=True, text=True, check=True, timeout=10).stdout)
    assert got["singleAttr"] is None and got["singleVar"] is None
    assert got["multiLocalAttr"] == "#63c98a" and got["multiLocalVar"] == "#63c98a"
    assert got["multiLocalRingStroke"] is None
    assert "remote-node" in got["remoteClass"] and "sp-child" in got["remoteClass"]
    assert got["remoteAttr"] == "#68b6d6" and got["remoteVar"] == "#68b6d6"
    assert got["remoteRingStroke"] == "#68b6d6"
    assert got["remoteProleStroke"] is None


def test_dashboard_server_serves_network_graph_css_and_refuses_symlinks(monkeypatch, tmp_path):
    install_offline_quotas(dashboard, monkeypatch=monkeypatch)
    httpd = dashboard_http_fixture(dashboard)
    expected = CSS_PATH.read_bytes()

    with _serve(httpd) as port:
        status, headers, body = _http_request(port, "/network_graph.css")
        assert status == 200
        assert headers.get("Content-Type") == "text/css; charset=utf-8"
        assert body == expected

        h_status, h_headers, h_body = _http_request(port, "/network_graph.css", method="HEAD")
        assert h_status == 200
        assert h_headers.get("Content-Type") == "text/css; charset=utf-8"
        assert h_body == b""

        target = tmp_path / "real.css"
        target.write_text("/* symlink target */", encoding="utf-8")
        link = tmp_path / "network_graph.css"
        link.symlink_to(target)
        monkeypatch.setitem(
            dashboard.THEME_ASSETS,
            "/network_graph.css",
            (str(link), "text/css; charset=utf-8"),
        )
        s_status, _, _ = _http_request(port, "/network_graph.css")
        assert s_status == 404
        sh_status, _, _ = _http_request(port, "/network_graph.css", method="HEAD")
        assert sh_status == 404


def test_mobile_relay_serves_network_graph_css_and_refuses_symlinks(tmp_path):
    cfg = relay.Config("owner@example.test", MOBILE_ORIGIN)
    expected = CSS_PATH.read_bytes()

    server = relay.make_server(cfg, store=_NullStore(), test_port=0)
    with _serve(server) as port:
        status, headers, body = _http_request(port, "/network_graph.css", headers=MOBILE_HEADERS)
        assert status == 200
        assert headers.get("Content-Type") == "text/css; charset=utf-8"
        assert body == expected

        h_status, h_headers, h_body = _http_request(
            port, "/network_graph.css", method="HEAD", headers=MOBILE_HEADERS
        )
        assert h_status == 200
        assert h_headers.get("Content-Type") == "text/css; charset=utf-8"
        assert h_body == b""

        net_status, net_headers, net_body = _http_request(port, "/network.css", headers=MOBILE_HEADERS)
        assert net_status == 200
        assert net_headers.get("Content-Type") == "text/css; charset=utf-8"
        assert b"--serif:" in net_body and b"--ln-local:" in net_body

    # Symlink refusal check
    (tmp_path / "mobile").mkdir()
    (tmp_path / "mobile/index.html").write_text("<!doctype html><title>ORRERY</title>", encoding="utf-8")
    (tmp_path / "portraits_64").mkdir()
    real_css = tmp_path / "outside.css"
    real_css.write_text("body{}", encoding="utf-8")
    (tmp_path / "network_graph.css").symlink_to(real_css)

    sym_server = relay.make_server(cfg, store=_NullStore(), root=tmp_path, test_port=0)
    with _serve(sym_server) as port:
        s_status, _, s_body = _http_request(port, "/network_graph.css", headers=MOBILE_HEADERS)
        assert s_status == 503
        assert b"asset_unavailable" in s_body
        sh_status, _, _ = _http_request(
            port, "/network_graph.css", method="HEAD", headers=MOBILE_HEADERS
        )
        assert sh_status == 503


def test_telemetry_embedding_resolves_relative_network_graph_css(monkeypatch):
    pc_html = PC_HTML.read_text(encoding="utf-8")
    assert '<link rel="stylesheet" href="network_graph.css">' in pc_html
    assert 'href="/network_graph.css"' not in pc_html

    for prefix in ("/telemetry/", "/network/"):
        resolved = urllib.parse.urljoin(f"http://127.0.0.1:8781{prefix}", "network_graph.css")
        assert resolved == f"http://127.0.0.1:8781{prefix}network_graph.css"
        assert urllib.parse.urlsplit(resolved).path == f"{prefix}network_graph.css"

    install_offline_quotas(dashboard, monkeypatch=monkeypatch)
    httpd = dashboard_http_fixture(dashboard)
    with _serve(httpd) as port:
        status, headers, body = _http_request(port, "/network_graph.css")
        assert status == 200
        assert (headers.get("Content-Type") or "").startswith("text/css")
        assert body == CSS_PATH.read_bytes()
