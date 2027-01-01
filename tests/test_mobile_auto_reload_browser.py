"""Tests for lightweight mobile UI update detection, auto-reload, and update bar."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import socket
import threading
import time
import urllib.request
from urllib.parse import urlsplit

import pytest

from dashboard.mobile_relay import (
    CSP,
    PANE_CSP,
    ReaderServer,
    SHELL_CSP,
    _inject_ui_version,
    _version_html_assets,
    static_assets,
)
from test_dashboard_help_map import _WebSocket

ROOT = Path(__file__).resolve().parents[1]

ANDROID_NO_NAMES = (
    "(()=>{const set=Storage.prototype.setItem;"
    "Storage.prototype.setItem=function(...a){if(this!==window.sessionStorage)set.apply(this,a)}})()"
)


def _make_copy(tmp_path: Path) -> Path:
    copy = tmp_path / "dashboard"
    shutil.copytree(ROOT / "dashboard", copy)
    return copy


def _digest_bundle(copy: Path) -> str:
    assets = static_assets(copy)
    paths = sorted(
        p for p in assets
        if p == "/" or (not p.startswith("/portraits/") and p.endswith((".js", ".mjs", ".css")))
    )
    if "/network.css" not in paths:
        paths.append("/network.css")
        paths.sort()
    h = hashlib.sha256()
    for path in paths:
        if path == "/network.css":
            text = (copy / "index.html").read_text()
            m = re.search(r'<style id="agentstack-dashboard-styles">(.*?)</style>', text, re.S)
            assert m is not None
            data = m[1].encode()
        else:
            data = assets[path][0].read_bytes()
        h.update(f"{path}\0{hashlib.sha256(data).hexdigest()[:12]}\n".encode("utf-8"))
    return h.hexdigest()[:12]


def test_reader_server_ui_version_fixed_until_restart_and_fails_safe(tmp_path):
    copy = _make_copy(tmp_path)
    server = ReaderServer(("127.0.0.1", 0), BaseHTTPRequestHandler, bind_and_activate=False)
    server.load_mobile_assets(copy)
    v1 = server.mobile_ui_version
    assert re.fullmatch(r"[0-9a-f]{12}", v1)

    # Copying files into a running installation must not publish a partial version.
    pdf_js = copy / "mobile" / "pdf_viewer.js"
    pdf_js.write_bytes(pdf_js.read_bytes() + b"\n/* bump */\n")
    assert server.mobile_ui_version == v1

    server.load_mobile_assets(copy)
    v2 = server.mobile_ui_version
    assert re.fullmatch(r"[0-9a-f]{12}", v2) and v2 != v1

    # Missing code asset returns empty string instead of a partial hash.
    pdf_js.unlink()
    server.load_mobile_assets(copy)
    assert server.mobile_ui_version == ""

    # Meta injection guards invalid values.
    html = b"<html><head><title>ORRERY</title></head><body></body></html>"
    assert f'<meta name="orrery-ui-version" content="{v2}">'.encode() in _inject_ui_version(html, v2)
    assert _inject_ui_version(html, "") == html
    assert _inject_ui_version(html, "bad") == html


@contextmanager
def _serve_phone(tmp_path: Path):
    copy = _make_copy(tmp_path)
    mobile_js = copy / "mobile" / "mobile.js"
    orig_mobile_js = mobile_js.read_bytes()
    mobile_js.write_bytes(orig_mobile_js + b'\nwindow.__testBundleVersion="v1";\n')

    assets = static_assets(copy)
    now = int(time.time())
    origin_inst = "a" * 32
    agent = dict(
        name="SampleAgent",
        provider="openai",
        model="gpt-5.2",
        running=True,
        state="run",
        act_state="work",
        retired=False,
        ctx_used=25,
        last_active=now,
        mail_instance_id=origin_inst,
        mail_agent_id=1,
    )
    source = dict(status="available", observed_at=now, age_seconds=0)
    snapshot = dict(
        schema=1,
        window="day",
        observed_at=now,
        sources={k: source for k in ("agents", "graph", "mail")},
        agents=[agent],
        period=dict(seconds=86400, activity_unknown=0),
        graph=dict(nodes=[agent], edges=[], spawn=[], degraded=False, unrepresented_edges=0),
        timeline=dict(scope="0" * 32, mail=[], states=[], events_truncated=False, edges_truncated=False, states_truncated=False),
        stickers=dict(revision=1, count=1, origin_instance=origin_inst),
    )
    sticker_row = dict(
        key="b" * 32,
        revision=1,
        origin_instance=origin_inst,
        created=now - 120,
        name="SampleAgent",
        question="Review summary PDF?",
        detail="Check page 2.",
        color="gold",
        writable=True,
        file=dict(label="summary.pdf", ref="c" * 32),
    )
    events = [
        dict(id="step-1", kind="tool", role="assistant", text="Checked file", ts="2026-01-01T08:00:00Z", step_turn="t1"),
        dict(id="reply-1", kind="text", role="assistant", text="Ready for review.", ts="2026-01-01T08:00:05Z"),
    ]
    state = {
        "copy": copy,
        "html_requests": 0,
        "snapshot_requests": 0,
        "snapshot_ui_version_override": None,
        "html_ui_version_override": None,
        "demo": {"version": 1, "supported": False, "on": False, "words": [], "identity": None},
    }

    def ver_of(path: str) -> str:
        if path == "/network.css":
            text = (copy / "index.html").read_text()
            m = re.search(r'<style id="agentstack-dashboard-styles">(.*?)</style>', text, re.S)
            return hashlib.sha256(m[1].encode()).hexdigest()[:12] if m else ""
        return hashlib.sha256(assets[path][0].read_bytes()).hexdigest()[:12]

    def set_bundle(label: str) -> str:
        mobile_js.write_bytes(orig_mobile_js + f'\nwindow.__testBundleVersion="{label}";\n'.encode())
        return _digest_bundle(copy)

    state["set_bundle"] = set_bundle
    state["current_ui_version"] = lambda: _digest_bundle(copy)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def send(self, data, mime="application/json; charset=utf-8", status=200):
            if not isinstance(data, bytes):
                data = json.dumps(data, ensure_ascii=False).encode()
            path = urlsplit(self.path).path
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", {"/": SHELL_CSP, "/reader-pane": PANE_CSP}.get(path, CSP))
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            path = urlsplit(self.path).path
            if path in ("/", "/reader-pane"):
                state["html_requests"] += 1
                data = _version_html_assets((copy / "mobile" / "index.html").read_bytes(), ver_of)
                ver = state["html_ui_version_override"]
                if ver is None:
                    ver = _digest_bundle(copy)
                if ver is not False and ver:
                    data = _inject_ui_version(data, ver)
                return self.send(data, "text/html; charset=utf-8")
            if path == "/network.css":
                text = (copy / "index.html").read_text()
                m = re.search(r'<style id="agentstack-dashboard-styles">(.*?)</style>', text, re.S)
                return self.send(m[1].encode(), "text/css; charset=utf-8")
            if path == "/view/snapshot":
                state["snapshot_requests"] += 1
                payload = {
                    **snapshot,
                    "observed_at": time.time(),
                    "sources": {k: dict(status="available", observed_at=time.time(), age_seconds=0) for k in ("agents", "graph", "mail")},
                }
                override = state["snapshot_ui_version_override"]
                if override is None:
                    payload["ui_version"] = _digest_bundle(copy)
                elif override is not False:
                    payload["ui_version"] = override
                return self.send(payload)
            if path.startswith("/view/peer-relay/other/view/snapshot"):
                return self.send({**snapshot, "ui_version": "deadbeef1234"})
            if path == "/view/stickers":
                return self.send({"ok": True, "items": [sticker_row], "count": 1, "revision": 1, "before": None, "origin_instance": origin_inst, "writable": True})
            if path == "/view/demo":
                return self.send(state["demo"])
            if path == "/demo-mask.js":
                return self.send(b"window.OrreryDemoMask={};", "text/javascript; charset=utf-8")
            if path == "/demo-mode.js":
                return self.send(b"window.OrreryDemo={ready:Promise.resolve(),refresh(){}};", "text/javascript; charset=utf-8")
            if path == "/view/history":
                return self.send({"enabled": True})
            if path == "/view/conversation":
                return self.send({"ok": True, "agent": "SampleAgent", "events": events, "older": None, "provider": "openai", "limited": False, "tail_only": False})
            if path == "/view/terminal":
                return self.send({"contract": "orrery-mobile-pane-v1", "epoch": "e1", "api": 31, "supported": "legacy-managed-pane", "enabled": True, "ack": "tmux-command-accepted"})
            if path == "/view/agent-identity":
                return self.send({"ok": True, "found": True, "name": "SampleAgent", "mail_instance_id": origin_inst, "mail_agent_id": 1})
            if path in ("/view/quotas", "/view/usage"):
                return self.send({"ok": True, "providers": []})
            if path in assets:
                file, mime = assets[path]
                return self.send(file.read_bytes(), mime)
            return self.send({"ok": False, "error": "not_found"}, status=404)

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            if length:
                self.rfile.read(length)
            path = urlsplit(self.path).path
            if path == "/view/terminal/targets":
                return self.send({"contract": "orrery-mobile-pane-v1", "epoch": "e1", "targets": [{"choice": "c1", "name": "SampleAgent", "pane_label": "W0", "revision": "r1"}], "truncated": False})
            if path == "/view/terminal/preview":
                return self.send({"contract": "orrery-mobile-pane-v1", "epoch": "e1", "choice": "c1", "revision": "r1", "text": "ready", "lines": 1, "truncated": False, "approval": False})
            return self.send({"ok": False}, status=404)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", state
    finally:
        server.shutdown()
        server.server_close()


@contextmanager
def _open_tab(origin: str, *, path: str = "/", inject_no_names: bool = False):
    cdp = os.environ.get("ORRERY_CDP_URL")
    if not cdp:
        pytest.skip("ORRERY_CDP_URL is required for browser tests")
    tab = client = None
    old_timeout = socket.getdefaulttimeout()
    socket.setdefaulttimeout(30)
    try:
        tab = json.load(urllib.request.urlopen(urllib.request.Request(cdp + "/json/new?about:blank", method="PUT")))
        client = _WebSocket(tab["webSocketDebuggerUrl"])
        for method in ("Page.enable", "Runtime.enable", "Network.enable"):
            client.call(method)
        client.call("Network.setCacheDisabled", cacheDisabled=True)
        client.call("Emulation.setFocusEmulationEnabled", enabled=True)
        client.call("Emulation.setDeviceMetricsOverride", width=412, height=915, deviceScaleFactor=2, mobile=True)
        if inject_no_names:
            client.call("Page.addScriptToEvaluateOnNewDocument", source=ANDROID_NO_NAMES)
        client.call("Page.navigate", url=origin + path)

        def js(expression: str):
            result = client.call("Runtime.evaluate", expression=expression, returnByValue=True, awaitPromise=True)
            assert not result.get("exceptionDetails"), result
            return result.get("result", {}).get("value")

        def wait(expression: str, timeout: float = 8.0):
            end = time.monotonic() + timeout
            while time.monotonic() < end:
                try:
                    if js(f"document.documentElement&&({expression})"):
                        return
                except AssertionError:
                    pass
                time.sleep(0.05)
            raise AssertionError(f"Timed out waiting for: {expression}")

        yield client, js, wait
    finally:
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
        if tab is not None:
            try:
                urllib.request.urlopen(urllib.request.Request(cdp + "/json/close/" + tab["id"], method="PUT"))
            except Exception:
                pass
        socket.setdefaulttimeout(old_timeout)


def _trigger_return(js, wait, state):
    before = state["snapshot_requests"]
    t0 = time.monotonic()
    js("document.dispatchEvent(new Event('visibilitychange'))")
    deadline = t0 + 5.0
    while state["snapshot_requests"] < before + 1 and time.monotonic() < deadline:
        time.sleep(0.02)
    return t0


def _press(client, js, action):
    x, y = js(f"""(() => {{
        const button = document.querySelector('.ui-update-bar .ui-update-{action}');
        const r = button.getBoundingClientRect();
        const x = r.x + r.width/2, y = r.y + r.height/2;
        if (document.elementFromPoint(x, y) !== button) throw Error("Button obscured");
        return [x, y];
    }})()""")
    for event in ("mousePressed", "mouseReleased"):
        client.call("Input.dispatchMouseEvent", type=event, x=x, y=y, button="left", clickCount=1)


def test_list_return_auto_reloads_on_first_snapshot(tmp_path):
    with _serve_phone(tmp_path) as (origin, state):
        with _open_tab(origin) as (_, js, wait):
            wait("window.__testBundleVersion==='v1' && window.OrreryMobileIdentity?.roster()?.length===1")
            state["set_bundle"]("v2")
            t0 = _trigger_return(js, wait, state)
            wait("window.__testBundleVersion==='v2'", timeout=5)
            elapsed = time.monotonic() - t0
            assert elapsed < 3.0, f"expected fast auto-reload on first snapshot, took {elapsed:.2f}s"
            wait("window.name===''", timeout=5)


def test_stickers_entry_shows_bar_above_deck_and_reload_reopens_stickers(tmp_path):
    with _serve_phone(tmp_path, ) as (origin, state):
        with _open_tab(origin, inject_no_names=True) as (client, js, wait):
            wait("window.__testBundleVersion==='v1' && window.OrreryMobileIdentity?.roster()?.length===1")
            js("location.hash='#stickers';")
            wait("document.querySelector('dialog.sticker-deck[open]')!==null && document.querySelector('.sticker-card')!==null")
            state["set_bundle"]("v2")
            t0 = _trigger_return(js, wait, state)
            wait("document.querySelector('.ui-update-bar')!==null", timeout=5)
            elapsed = time.monotonic() - t0
            assert elapsed < 3.0
            assert js("window.__testBundleVersion") == "v1"
            assert js("document.querySelector('.ui-update-bar').matches(':popover-open')") is True
            assert js("document.querySelector('.ui-update-bar').textContent.includes('ORRERY was updated')") is True
            _press(client, js, "dismiss")
            wait("!document.querySelector('.ui-update-bar') && !!document.querySelector('dialog.sticker-deck[open]')")
            state["set_bundle"]("v3")
            _trigger_return(js, wait, state)
            wait("!!document.querySelector('.ui-update-bar')")
            _press(client, js, "reload")
            wait("window.__testBundleVersion==='v3'", timeout=6)
            wait("document.querySelector('dialog.sticker-deck[open]')!==null", timeout=6)


@pytest.mark.parametrize("overlay", ["", "conversation-pdf-viewer", "conversation-image-zoom"])
def test_notify_and_tool_step_conversation_show_bar_and_reload_reopens_agent(tmp_path, overlay):
    with _serve_phone(tmp_path) as (origin, state):
        with _open_tab(origin, inject_no_names=True) as (client, js, wait):
            wait("window.__testBundleVersion==='v1' && window.OrreryMobileIdentity?.roster()?.length===1")
            js("location.hash='#notify=SampleAgent';")
            wait("document.querySelector('#terminal-sheet[open]')!==null && document.querySelectorAll('#conversation [data-id]').length>=1")
            state["set_bundle"]("v2")
            t0 = _trigger_return(js, wait, state)
            wait("document.querySelector('.ui-update-bar')!==null", timeout=5)
            assert time.monotonic() - t0 < 3.0
            assert js("window.__testBundleVersion") == "v1"
            # Banner sits cleanly above .reader-bar with zero overlap.
            assert js("(() => { const bar = document.querySelector('.ui-update-bar').getBoundingClientRect(), head = document.querySelector('.reader-bar').getBoundingClientRect(); return bar.bottom <= head.top + 1; })()") is True
            if overlay:
                # Exercise the nested modal lifecycle independently of file rendering.
                js(f"""window.viewer = document.createElement('dialog');
                    viewer.className = '{overlay}';
                    document.querySelector('#terminal-sheet').append(viewer);
                    viewer.showModal()""")
                wait("viewer.querySelector('.ui-update-bar') !== null")
                js("viewer.close(); viewer.remove()")
                wait("document.querySelector('#terminal-sheet > .ui-update-bar') !== null")
                js("document.querySelector('#terminal-sheet').append(viewer); viewer.showModal()")
                wait("viewer.querySelector('.ui-update-bar') !== null")
            _press(client, js, "reload")
            wait("window.__testBundleVersion==='v2'", timeout=6)
            wait("document.querySelector('#terminal-sheet[open]')!==null && window.OrreryMobileTerminal.current()==='SampleAgent'", timeout=6)


def test_draft_and_background_workspace_card_show_bar_without_auto_reload(tmp_path):
    with _serve_phone(tmp_path) as (origin, state):
        with _open_tab(origin) as (client, js, wait):
            wait("window.__testBundleVersion==='v1' && window.OrreryMobileIdentity?.roster()?.length===1")
            # Draft in composer: never auto-reloads, keeps draft intact, and dismiss button hides bar.
            js("window.OrreryMobileTerminal.open('SampleAgent', window.OrreryMobileIdentity.forName('SampleAgent'), 'conversation')")
            wait("document.querySelector('#terminal-text')?.disabled===false")
            js("(() => { const el = document.querySelector('#terminal-text'); el.value = 'unsent draft'; el.dispatchEvent(new Event('input', {bubbles:true})); el.focus(); })()")
            state["set_bundle"]("v2")
            _trigger_return(js, wait, state)
            wait("document.querySelector('.ui-update-bar')!==null", timeout=5)
            assert js("window.__testBundleVersion") == "v1"
            assert js("document.querySelector('#terminal-text').value") == "unsent draft"
            assert js("document.querySelector('.ui-update-bar span').textContent") == "Unsent text will be lost"
            assert js("document.querySelector('.ui-update-bar .ui-update-reload').textContent") == "Reload anyway"
            _press(client, js, "dismiss")
            assert js("document.querySelector('.ui-update-bar')===null && !document.documentElement.dataset.uiUpdate") is True
            _trigger_return(js, wait, state)
            time.sleep(0.15)
            assert js("document.querySelector('.ui-update-bar')===null && window.__testBundleVersion==='v1'") is True

            assert js("document.querySelector('#terminal-text').value") == "unsent draft"
            state["set_bundle"]("v3")
            _trigger_return(js, wait, state)
            wait("document.querySelector('.ui-update-reload')?.textContent==='Reload anyway'")
            _press(client, js, "reload")
            wait("window.__testBundleVersion==='v3' && window.OrreryMobileTerminal?.current()==='SampleAgent'")

            # Close conversation and simulate a background workspace card (after Back to graph).
            state["set_bundle"]("v4")
            js("window.OrreryMobileTerminal.close(); const c = document.createElement('div'); c.className = 'workspace-card'; document.body.append(c);")
            wait("!document.querySelector('dialog[open]')")
            _trigger_return(js, wait, state)
            wait("document.querySelector('.ui-update-bar')!==null", timeout=5)
            assert js("window.__testBundleVersion") == "v3"
            _press(client, js, "dismiss")
            wait("!document.querySelector('.ui-update-bar')")


@pytest.mark.parametrize("case", ["message", "terminal", "popover"])
def test_update_bar_stays_above_new_layers(tmp_path, case):
    with _serve_phone(tmp_path) as (origin, state):
        with _open_tab(origin) as (client, js, wait):
            wait("window.__testBundleVersion==='v1' && window.OrreryMobileIdentity?.roster()?.length===1")
            if case == "terminal":
                js("location.hash='#stickers'")
                wait("!!document.querySelector('dialog.sticker-deck[open]')")
            elif case == "message":
                js("location.hash='#notify=SampleAgent'")
                wait("!!document.querySelector('#terminal-sheet[open]')")
            else:
                js("document.querySelector('#spawn-sheet').showModal()")
            state["set_bundle"]("v2")
            _trigger_return(js, wait, state)
            wait("!!document.querySelector('.ui-update-bar')")
            js("""window.raises=0;
                document.querySelector('.ui-update-bar').addEventListener('beforetoggle', () => raises++)""")
            if case == "popover":
                js("""window.menu=document.createElement('div');
                    menu.popover='manual';
                    menu.style.cssText='position:fixed;inset:0;width:100vw;height:100vh;margin:0';
                    document.querySelector('#spawn-sheet').append(menu);
                    menu.showPopover()""")
            else:
                js(f"document.querySelector('#{case}-sheet').showModal(); document.activeElement.blur()")
                assert js("document.activeElement===document.body")
            js("new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve(true))))")
            assert js("raises") <= 2
            _press(client, js, "dismiss")
            wait("!document.querySelector('.ui-update-bar')")


def test_tablet_workspace_update_bar(tmp_path):
    with _serve_phone(tmp_path) as (origin, state):
        with _open_tab(origin) as (client, js, wait):
            client.call("Emulation.setDeviceMetricsOverride", width=1180, height=820, deviceScaleFactor=2, mobile=True)
            wait("window.__testBundleVersion==='v1' && window.OrreryMobileIdentity?.roster()?.length===1")
            js("location.hash='#notify=SampleAgent'")
            wait("!!document.querySelector('#terminal-sheet[open] [aria-label^=\"Add SampleAgent\"]')")
            js("document.querySelector('#terminal-sheet [aria-label^=\"Add SampleAgent\"]').click()")
            wait("!!document.querySelector('.workspace-picker[open] .workspace-commit:enabled')")
            js("document.querySelector('.workspace-picker .workspace-commit').click()")
            wait("document.querySelector('.workspace-card iframe')?.contentWindow.__testBundleVersion==='v1'")
            state["set_bundle"]("v2")
            _trigger_return(js, wait, state)
            wait("!!document.querySelector('.ui-update-bar')")
            _press(client, js, "dismiss")
            wait("!document.querySelector('.ui-update-bar') && !!document.querySelector('.workspace-card iframe')")
            state["set_bundle"]("v3")
            _trigger_return(js, wait, state)
            wait("!!document.querySelector('.ui-update-bar')")
            _press(client, js, "reload")
            wait("window.__testBundleVersion==='v3'")


def test_stale_html_stops_after_one_reload_and_shows_bar(tmp_path):
    with _serve_phone(tmp_path) as (origin, state):
        with _open_tab(origin) as (client, js, wait):
            wait("window.__testBundleVersion==='v1' && window.OrreryMobileIdentity?.roster()?.length===1")
            state["html_ui_version_override"] = state["current_ui_version"]()
            state["snapshot_ui_version_override"] = "222222222222"
            before_html = state["html_requests"]
            _trigger_return(js, wait, state)
            wait("document.querySelector('.ui-update-bar')!==null", timeout=6)
            assert state["html_requests"] == before_html + 1
            _trigger_return(js, wait, state)
            time.sleep(0.3)
            assert state["html_requests"] == before_html + 1
            state["html_ui_version_override"] = None
            state["snapshot_ui_version_override"] = None
            state["set_bundle"]("v2")
            _press(client, js, "reload")
            wait("window.__testBundleVersion==='v2' && window.name===''")


def test_missing_version_peer_mismatch_and_reader_pane_do_nothing(tmp_path):
    with _serve_phone(tmp_path) as (origin, state):
        with _open_tab(origin) as (_, js, wait):
            wait("window.__testBundleVersion==='v1' && window.OrreryMobileIdentity?.roster()?.length===1")
            before_html = state["html_requests"]
            state["snapshot_ui_version_override"] = False
            _trigger_return(js, wait, state)
            time.sleep(0.2)
            assert state["html_requests"] == before_html
            assert js("document.querySelector('.ui-update-bar')") is None
            state["snapshot_ui_version_override"] = None
            assert js("fetch('/view/peer-relay/other/view/snapshot').then(r=>r.json()).then(d=>d.ui_version)") == "deadbeef1234"
            _trigger_return(js, wait, state)
            time.sleep(0.2)
            assert state["html_requests"] == before_html
            assert js("document.querySelector('.ui-update-bar')") is None

        with _open_tab(origin, path="/reader-pane") as (_, js, wait):
            wait("document.documentElement.dataset.readerPane===''")
            before_snaps = state["snapshot_requests"]
            state["set_bundle"]("v2")
            time.sleep(0.3)
            assert state["snapshot_requests"] == before_snaps


def test_closed_sticker_draft_and_background_model_switch_show_warning_bar(tmp_path):
    with _serve_phone(tmp_path) as (origin, state):
        # 1. Sticker draft typed then deck closed -> list return shows warning bar, never auto-reloads.
        with _open_tab(origin) as (_, js, wait):
            wait("window.__testBundleVersion==='v1' && window.OrreryMobileIdentity?.roster()?.length===1")
            js("location.hash='#stickers';")
            wait("document.querySelector('dialog.sticker-deck[open]')!==null && document.querySelector('.sticker-card')!==null")
            js("(() => { const el = document.querySelector('.sticker-deck textarea, .sticker-deck input[type=text]'); el.value = 'sticker draft'; el.dispatchEvent(new Event('input', {bubbles:true})); document.querySelector('dialog.sticker-deck').close(); })()")
            wait("!document.querySelector('dialog[open]') && window.OrreryStickers.pending()===true")
            state["set_bundle"]("v2")
            _trigger_return(js, wait, state)
            wait("document.querySelector('.ui-update-bar')!==null", timeout=5)
            assert js("window.__testBundleVersion") == "v1"
            assert js("document.querySelector('.ui-update-bar span').textContent") == "Unsent text will be lost"
            assert js("document.querySelector('.ui-update-bar .ui-update-reload').textContent") == "Reload anyway"

        # 2. Background pending model switch (conversation closed) -> list return shows warning bar.
        state["set_bundle"]("v1")
        with _open_tab(origin) as (_, js, wait):
            wait("window.__testBundleVersion==='v1' && window.OrreryMobileIdentity?.roster()?.length===1")
            js("window.OrreryMobileTerminal.switchPending = () => true;")
            state["set_bundle"]("v2")
            _trigger_return(js, wait, state)
            wait("document.querySelector('.ui-update-bar')!==null", timeout=5)
            assert js("window.__testBundleVersion") == "v1"
            assert js("document.querySelector('.ui-update-bar span').textContent") == "Unsent text will be lost"
            assert js("document.querySelector('.ui-update-bar .ui-update-reload').textContent") == "Reload anyway"


def test_demo_mode_on_still_auto_reloads(tmp_path):
    with _serve_phone(tmp_path) as (origin, state):
        state["demo"] = {"version": 1, "supported": True, "on": True, "words": ["Sample"], "identity": {"users": ["sample"], "hosts": ["sample-host"]}}
        with _open_tab(origin) as (_, js, wait):
            wait("window.__testBundleVersion==='v1' && document.documentElement.dataset.demoSync==='ready'")
            state["set_bundle"]("v2")
            _trigger_return(js, wait, state)
            wait("window.__testBundleVersion==='v2'", timeout=6)
            wait("document.documentElement.dataset.demoSync==='ready'", timeout=6)
