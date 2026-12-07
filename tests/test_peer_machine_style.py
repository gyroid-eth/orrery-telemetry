"""Tests for unified cross-machine badge and color contract."""

from __future__ import annotations

import http.client
import json
import os
import socket
import sqlite3
import stat
import sys
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from agentstack_mail.peer_mail import (
    MACHINE_STYLE_PALETTE,
    PeerMailRuntime,
    default_machine_style,
    load_peer_mail_config,
    resolve_machine_style,
    validate_machine_style_color,
    validate_machine_style_emoji,
)
from agentstack_mail.peer_mail_https import (
    PeerEndpoint,
    PeerMailHttpsServer,
    generate_self_signed_ip_cert,
)
from dashboard import server


def _unused_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _seed_db(db_path: Path, agents: list[tuple[Any, ...]]) -> None:
    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            "CREATE TABLE agents (id INTEGER PRIMARY KEY, name TEXT, program TEXT, model TEXT, last_active_ts TEXT, retired_at TEXT);"
            "CREATE TABLE messages (id INTEGER PRIMARY KEY, sender_id INTEGER, subject TEXT, body_md TEXT, created_ts TEXT);"
            "CREATE TABLE message_recipients (message_id INTEGER, agent_id INTEGER, kind TEXT);"
        )
        conn.executemany("INSERT INTO agents VALUES (?, ?, ?, ?, ?, ?)", agents)


def _mock_dashboard_agents(payload: dict[str, Any]) -> ThreadingHTTPServer:
    class _H(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


def _http_json(
    port: int,
    method: str,
    path: str,
    body: Any = None,
    *,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
    req_headers: dict[str, str] = {"Host": f"127.0.0.1:{port}"}
    payload_bytes: bytes | None = None
    if body is not None:
        if isinstance(body, (bytes, bytearray)):
            payload_bytes = bytes(body)
        else:
            payload_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req_headers["Content-Type"] = "application/json"
        req_headers["Content-Length"] = str(len(payload_bytes))
    if headers:
        req_headers.update(headers)
    try:
        conn.request(method, path, body=payload_bytes, headers=req_headers)
        resp = conn.getresponse()
        raw = resp.read()
        try:
            data = json.loads(raw.decode("utf-8")) if raw else {}
        except ValueError:
            data = {"raw": raw.decode("utf-8", errors="replace")}
        return int(resp.status), data
    finally:
        conn.close()


def test_deterministic_palette_parity_and_cross_machine_symmetry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected_palette = (
        ("◆", "diamond", "solid", "local", "#f2b65a"),
        ("▲", "triangle", "dashed", "peer-a", "#68b6d6"),
        ("●", "circle", "dotted", "peer-b", "#b48ef0"),
        ("■", "square", "double", "peer-c", "#63c98a"),
        ("⬢", "hexagon", "dashed", "peer-d", "#e87f9a"),
    )
    assert MACHINE_STYLE_PALETTE == expected_palette
    assert server._PEER_STYLE_PALETTE == expected_palette

    for label in ("host-a", "host-b", "peer-alpha", "peer-beta", "node-gamma", "  HOST-A  "):
        assert default_machine_style(label) == server._default_machine_style(label)
    assert default_machine_style("Host-A") == default_machine_style("  host-a ")

    # Cross-machine symmetry: host-a viewing (host-a, host-b) and host-b viewing (host-b, host-a)
    # must produce identical glyph, glyph_id, color, tone_token, pattern_id for each machine.
    ca, cb = (
        generate_self_signed_ip_cert(tmp_path / f"{n}.crt", tmp_path / f"{n}.key", bind_ip="127.0.0.1")
        for n in ("a", "b")
    )
    db_a, db_b = tmp_path / "a.sqlite3", tmp_path / "b.sqlite3"
    _seed_db(db_a, [(1, "WorkerAlpha", "codex", "gpt-5", "2026-12-07T00:00:00Z", None)])
    _seed_db(db_b, [(2, "WorkerBeta", "claude-code", "claude-sonnet", "2026-12-07T00:00:00Z", None)])

    dash_a = _mock_dashboard_agents({"agents": [
        {"mail_agent_id": 1, "name": "WorkerAlpha", "category": "agent", "program": "codex", "running": True, "act_state": "work"}
    ]})
    dash_b = _mock_dashboard_agents({"agents": [
        {"mail_agent_id": 2, "name": "WorkerBeta", "category": "agent", "program": "claude-code", "running": True, "act_state": "wait"}
    ]})

    srv_a = PeerMailHttpsServer(
        bind_ip="127.0.0.1", port=0, cert_path=ca["cert_path"], key_path=ca["key_path"],
        peers=[PeerEndpoint("host-b", f"https://127.0.0.1:{_unused_port()}", cb["cert_path"], cb["cert_sha256"])],
        on_deliver=lambda _p, _b: (200, {"ok": True}),
        on_agents=lambda _p: (200, {
            "machine_label": "host-a",
            "observed_at": 1765000000,
            "machine_style": default_machine_style("host-a"),
            "roster_observed": True,
            "roster_stale": False,
            "agents": [{"id": "1", "name": "WorkerAlpha", "category": "agent", "program": "codex", "running": True, "act_state": "work", "presence_observed": True}],
            "peer_edges": [],
        }),
    )
    srv_b = PeerMailHttpsServer(
        bind_ip="127.0.0.1", port=0, cert_path=cb["cert_path"], key_path=cb["key_path"],
        peers=[PeerEndpoint("host-a", f"https://127.0.0.1:{_unused_port()}", ca["cert_path"], ca["cert_sha256"])],
        on_deliver=lambda _p, _b: (200, {"ok": True}),
        on_agents=lambda _p: (200, {
            "machine_label": "host-b",
            "observed_at": 1765000000,
            "machine_style": default_machine_style("host-b"),
            "roster_observed": True,
            "roster_stale": False,
            "agents": [{"id": "2", "name": "WorkerBeta", "category": "agent", "program": "claude-code", "running": True, "act_state": "wait", "presence_observed": True}],
            "peer_edges": [],
        }),
    )

    monkeypatch.setattr(server, "_INSTANCE_SCOPE", None)
    monkeypatch.setattr(server, "build_agents", lambda *a, **kw: [])
    try:
        with srv_a, srv_b:
            cfg_a = tmp_path / "peer-a.json"
            cfg_a.write_text(json.dumps({
                "enabled": True, "self_label": "host-a", "bind_ip": "127.0.0.1", "https_port": srv_a.bound_port,
                "tls_cert_path": ca["cert_path"], "tls_key_path": ca["key_path"],
                "peers": {"host-b": {"base_url": f"https://127.0.0.1:{srv_b.bound_port}", "ca_cert_path": cb["cert_path"]}},
            }), encoding="utf-8")
            cfg_b = tmp_path / "peer-b.json"
            cfg_b.write_text(json.dumps({
                "enabled": True, "self_label": "host-b", "bind_ip": "127.0.0.1", "https_port": srv_b.bound_port,
                "tls_cert_path": cb["cert_path"], "tls_key_path": cb["key_path"],
                "peers": {"host-a": {"base_url": f"https://127.0.0.1:{srv_a.bound_port}", "ca_cert_path": ca["cert_path"]}},
            }), encoding="utf-8")

            server.invalidate_display_reuse()
            server._PEER_SNAPSHOT_CACHE.clear()
            server._PEER_LAST_LIVE_ROSTER.clear()
            monkeypatch.setattr(server, "DB_PATH", str(db_a))
            monkeypatch.setenv("AGENTSTACK_MAIL_PEER_CONFIG", str(cfg_a))
            snap_from_a = server._peer_snapshot_payload()

            server.invalidate_display_reuse()
            server._PEER_SNAPSHOT_CACHE.clear()
            server._PEER_LAST_LIVE_ROSTER.clear()
            monkeypatch.setattr(server, "DB_PATH", str(db_b))
            monkeypatch.setenv("AGENTSTACK_MAIL_PEER_CONFIG", str(cfg_b))
            snap_from_b = server._peer_snapshot_payload()
    finally:
        dash_a.shutdown(); dash_a.server_close()
        dash_b.shutdown(); dash_b.server_close()

    m_from_a = {m["peer_id"]: m for m in snap_from_a["machines"]}
    m_from_b = {m["peer_id"]: m for m in snap_from_b["machines"]}
    style_keys = ("glyph", "glyph_id", "emoji", "color", "tone_token", "pattern_id")
    for peer_id in ("host-a", "host-b"):
        assert {k: m_from_a[peer_id][k] for k in style_keys} == {k: m_from_b[peer_id][k] for k in style_keys}


def test_validation_rules_and_soft_fallback_on_invalid_config(tmp_path: Path) -> None:
    # Valid emoji variants (single, ZWJ sequence, variation selector, flag, 16-codepoint max)
    for ok_emoji in ("🍎", "👨‍💻", "🖥️", "🇯🇵", "A" * 16):
        val, err = validate_machine_style_emoji(ok_emoji)
        assert err is None and val == ok_emoji
        assert server._validate_machine_style_emoji(ok_emoji) == (ok_emoji, None)

    for ok_color, expected in (("#68B6D6", "#68b6d6"), ("#00ff99", "#00ff99")):
        assert validate_machine_style_color(ok_color) == (expected, None)
        assert server._validate_machine_style_color(ok_color) == (expected, None)

    # Invalid emojis rejected cleanly
    for bad_emoji in ("<script>", "a>b", "🍎\n", "🍎\r", "🍎\t", "\x00", "\x1b[31m", "🍎 🍊", "🍎" * 17, 123, ["🍎"]):
        val, err = validate_machine_style_emoji(bad_emoji)
        assert val is None and err is not None
        sval, serr = server._validate_machine_style_emoji(bad_emoji)
        assert sval is None and serr is not None

    # Invalid colors rejected cleanly
    for bad_color in ("#fff", "68b6d6", "red", "#gggggg", "#1234567", "#123456\n", "rgb(1,2,3)", 42):
        val, err = validate_machine_style_color(bad_color)
        assert val is None and err is not None
        sval, serr = server._validate_machine_style_color(bad_color)
        assert sval is None and serr is not None

    # Soft fallback in resolve_machine_style and load_peer_mail_config
    auto = default_machine_style("peer-alpha")
    assert resolve_machine_style("peer-alpha", {"emoji": "<bad>", "color": "not-hex"}) == auto
    assert resolve_machine_style("peer-alpha", "corrupt-not-dict") == auto

    cert = generate_self_signed_ip_cert(tmp_path / "a.crt", tmp_path / "a.key", bind_ip="127.0.0.1")
    cfg_path = tmp_path / "peer-mail.json"
    cfg_path.write_text(json.dumps({
        "enabled": True,
        "self_label": "peer-alpha",
        "bind_ip": "127.0.0.1",
        "https_port": 0,
        "tls_cert_path": cert["cert_path"],
        "tls_key_path": cert["key_path"],
        "peers": {},
        "machine_style": {"emoji": "<script>alert(1)</script>", "color": "invalid"},
    }), encoding="utf-8")
    loaded = load_peer_mail_config(cfg_path)
    assert loaded.machine_style == auto


def test_custom_style_propagated_over_mtls_with_stdlib_only_dashboard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ca, cb = (
        generate_self_signed_ip_cert(tmp_path / f"{n}.crt", tmp_path / f"{n}.key", bind_ip="127.0.0.1")
        for n in ("a", "b")
    )
    db_a, db_b = tmp_path / "a.sqlite3", tmp_path / "b.sqlite3"
    _seed_db(db_a, [(1, "LocalWorker", "codex", "gpt-5", "2026-12-07T00:00:00Z", None)])
    _seed_db(db_b, [(2, "RemoteWorker", "claude-code", "claude-sonnet", "2026-12-07T00:00:00Z", None)])

    dash_b = _mock_dashboard_agents({"agents": [
        {"mail_agent_id": 2, "name": "RemoteWorker", "category": "agent", "program": "claude-code",
         "provider": "anthropic", "model": "claude-sonnet", "running": True, "act_state": "work"}
    ]})
    monkeypatch.setenv("AGENTSTACK_DASHBOARD_URL", f"http://127.0.0.1:{dash_b.server_port}")

    cfg_b_path = tmp_path / "peer-b.json"
    cfg_b_path.write_text(json.dumps({
        "enabled": True,
        "self_label": "host-b",
        "bind_ip": "127.0.0.1",
        "https_port": 0,
        "tls_cert_path": cb["cert_path"],
        "tls_key_path": cb["key_path"],
        "machine_style": {"emoji": "🍎", "color": "#112233"},
        "peers": {
            "host-a": {"base_url": f"https://127.0.0.1:{_unused_port()}", "ca_cert_path": ca["cert_path"]},
        },
    }), encoding="utf-8")

    monkeypatch.setattr(server, "_INSTANCE_SCOPE", None)
    monkeypatch.setattr(server, "DB_PATH", str(db_a))
    monkeypatch.setattr(server, "build_agents", lambda *a, **kw: [
        {"mail_agent_id": 1, "name": "LocalWorker", "category": "agent", "program": "codex",
         "provider": "openai", "model": "gpt-5", "running": True, "act_state": "work"}
    ])
    server.invalidate_display_reuse()
    server._PEER_SNAPSHOT_CACHE.clear()
    server._PEER_LAST_LIVE_ROSTER.clear()

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        with PeerMailRuntime(load_peer_mail_config(cfg_b_path), db_path=db_b) as rt_b:
            cfg_a_path = tmp_path / "peer-a.json"
            cfg_a_path.write_text(json.dumps({
                "enabled": True,
                "self_label": "host-a",
                "bind_ip": "127.0.0.1",
                "https_port": _unused_port(),
                "tls_cert_path": ca["cert_path"],
                "tls_key_path": ca["key_path"],
                "machine_style": {"emoji": "🚀", "color": "#445566"},
                "peers": {
                    "host-b": {"base_url": f"https://127.0.0.1:{rt_b.bound_port}", "ca_cert_path": cb["cert_path"]},
                },
            }), encoding="utf-8")
            monkeypatch.setenv("AGENTSTACK_MAIL_PEER_CONFIG", str(cfg_a_path))

            # Enforce 100% stdlib dashboard path (block agentstack_mail & cryptography imports)
            for mod in ("agentstack_mail", "agentstack_mail.peer_mail", "agentstack_mail.peer_mail_https", "cryptography"):
                monkeypatch.setitem(sys.modules, mod, None)

            status, snap = _http_json(httpd.server_port, "GET", "/api/peer-snapshot")
            assert status == 200
            by_m = {m["peer_id"]: m for m in snap["machines"]}
            by_a = {a["name"]: a for a in snap["agents"]}

            ma, mb = by_m["host-a"], by_m["host-b"]
            assert ma["glyph"] == "🚀" and ma["glyph_id"] == "emoji" and ma["emoji"] == "🚀"
            assert ma["color"] == "#445566" and ma["tone_token"] == server._default_machine_style("host-a")["tone_token"]
            assert mb["glyph"] == "🍎" and mb["glyph_id"] == "emoji" and mb["emoji"] == "🍎"
            assert mb["color"] == "#112233" and mb["tone_token"] == server._default_machine_style("host-b")["tone_token"]

            assert by_a["LocalWorker"]["machine_glyph"] == "🚀"
            assert by_a["LocalWorker"]["machine_emoji"] == "🚀"
            assert by_a["LocalWorker"]["machine_color"] == "#445566"
            assert by_a["RemoteWorker"]["machine_glyph"] == "🍎"
            assert by_a["RemoteWorker"]["machine_emoji"] == "🍎"
            assert by_a["RemoteWorker"]["machine_color"] == "#112233"
    finally:
        httpd.shutdown(); httpd.server_close()
        dash_b.shutdown(); dash_b.server_close()


def test_older_peer_omitting_machine_style_and_stale_style_retention(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cl, c_old, c_new = (
        generate_self_signed_ip_cert(tmp_path / f"{n}.crt", tmp_path / f"{n}.key", bind_ip="127.0.0.1")
        for n in ("loc", "old", "new")
    )
    local_db = tmp_path / "local.sqlite3"
    _seed_db(local_db, [(1, "LocalLead", "codex", "gpt-5", "2026-12-07T00:00:00Z", None)])
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", None)
    monkeypatch.setattr(server, "DB_PATH", str(local_db))
    monkeypatch.setattr(server, "build_agents", lambda *a, **kw: [
        {"mail_agent_id": 1, "name": "LocalLead", "category": "agent", "program": "codex", "running": True, "act_state": "work"}
    ])
    server.invalidate_display_reuse()
    server._PEER_SNAPSHOT_CACHE.clear()
    server._PEER_LAST_LIVE_ROSTER.clear()

    # Older peer omits machine_style completely
    srv_old = PeerMailHttpsServer(
        bind_ip="127.0.0.1", port=0, cert_path=c_old["cert_path"], key_path=c_old["key_path"],
        peers=[PeerEndpoint("host-local", f"https://127.0.0.1:{_unused_port()}", cl["cert_path"], cl["cert_sha256"])],
        on_deliver=lambda _p, _b: (200, {"ok": True}),
        on_agents=lambda _p: (200, {
            "machine_label": "peer-legacy",
            "observed_at": 1765000000,
            "agents": [{"id": "10", "name": "LegacyBot", "category": "bot", "program": "codex", "running": True, "act_state": "wait"}],
            "peer_edges": [],
        }),
    )

    styled_state: dict[str, Any] = {
        "payload": {
            "machine_label": "peer-styled",
            "observed_at": 1765000000,
            "roster_observed": True,
            "roster_stale": False,
            "machine_style": {
                "glyph": "🦊", "glyph_id": "emoji", "emoji": "🦊",
                "color": "#abcdef", "tone_token": "peer-a", "pattern_id": "dashed", "custom": True,
            },
            "agents": [{"id": "20", "name": "StyledWorker", "category": "agent", "program": "claude-code", "running": True, "act_state": "work"}],
            "peer_edges": [],
        }
    }
    srv_new = PeerMailHttpsServer(
        bind_ip="127.0.0.1", port=0, cert_path=c_new["cert_path"], key_path=c_new["key_path"],
        peers=[PeerEndpoint("host-local", f"https://127.0.0.1:{_unused_port()}", cl["cert_path"], cl["cert_sha256"])],
        on_deliver=lambda _p, _b: (200, {"ok": True}),
        on_agents=lambda _p: (200, styled_state["payload"]),
    )

    with srv_old, srv_new:
        cfg_path = tmp_path / "peer-mail.json"
        cfg_path.write_text(json.dumps({
            "enabled": True, "self_label": "host-local", "bind_ip": "127.0.0.1", "https_port": _unused_port(),
            "tls_cert_path": cl["cert_path"], "tls_key_path": cl["key_path"],
            "peers": {
                "peer-legacy": {"base_url": f"https://127.0.0.1:{srv_old.bound_port}", "ca_cert_path": c_old["cert_path"]},
                "peer-styled": {"base_url": f"https://127.0.0.1:{srv_new.bound_port}", "ca_cert_path": c_new["cert_path"]},
            },
        }), encoding="utf-8")
        monkeypatch.setenv("AGENTSTACK_MAIL_PEER_CONFIG", str(cfg_path))

        snap1 = server._peer_snapshot_payload()
        m1 = {m["peer_id"]: m for m in snap1["machines"]}
        legacy_auto = server._default_machine_style("peer-legacy")
        assert m1["peer-legacy"]["glyph"] == legacy_auto["glyph"]
        assert m1["peer-legacy"]["glyph_id"] == legacy_auto["glyph_id"]
        assert m1["peer-legacy"]["emoji"] is None
        assert m1["peer-legacy"]["color"] == legacy_auto["color"]
        assert m1["peer-legacy"]["tone_token"] == legacy_auto["tone_token"]

        assert m1["peer-styled"]["glyph"] == "🦊"
        assert m1["peer-styled"]["emoji"] == "🦊"
        assert m1["peer-styled"]["color"] == "#abcdef"

        # Stale/unobserved poll omitting machine_style retains last known advertised style
        server._PEER_SNAPSHOT_CACHE.clear()
        styled_state["payload"] = {
            "machine_label": "peer-styled",
            "observed_at": 1765000010,
            "roster_observed": False,
            "roster_stale": True,
            "agents": [],
            "peer_edges": [],
        }
        snap2 = server._peer_snapshot_payload()
        m2 = {m["peer_id"]: m for m in snap2["machines"]}
        assert m2["peer-styled"]["connection"]["directory_stale"] is True
        assert m2["peer-styled"]["glyph"] == "🦊"
        assert m2["peer-styled"]["emoji"] == "🦊"
        assert m2["peer-styled"]["color"] == "#abcdef"

        # Corrupted/invalid advertised style falls back softly to deterministic default
        server._PEER_SNAPSHOT_CACHE.clear()
        styled_state["payload"] = {
            "machine_label": "peer-styled",
            "observed_at": 1765000020,
            "roster_observed": True,
            "roster_stale": False,
            "machine_style": {"emoji": "<img src=x>", "color": "javascript:alert(1)"},
            "agents": [{"id": "20", "name": "StyledWorker", "category": "agent", "program": "claude-code", "running": True, "act_state": "work"}],
            "peer_edges": [],
        }
        snap3 = server._peer_snapshot_payload()
        m3 = {m["peer_id"]: m for m in snap3["machines"]}
        styled_auto = server._default_machine_style("peer-styled")
        assert m3["peer-styled"]["glyph"] == styled_auto["glyph"]
        assert m3["peer-styled"]["emoji"] is None
        assert m3["peer-styled"]["color"] == styled_auto["color"]


def test_peer_style_endpoints_atomic_write_guards_and_live_reload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cert = generate_self_signed_ip_cert(tmp_path / "loc.crt", tmp_path / "loc.key", bind_ip="127.0.0.1")
    db_path = tmp_path / "local.sqlite3"
    _seed_db(db_path, [(1, "LocalLead", "codex", "gpt-5", "2026-12-07T00:00:00Z", None)])
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", None)
    monkeypatch.setattr(server, "DB_PATH", str(db_path))
    monkeypatch.delenv("AGENTSTACK_MAIL_PEER_CONFIG", raising=False)
    server.invalidate_display_reuse()
    server._PEER_SNAPSHOT_CACHE.clear()
    server._PEER_LAST_LIVE_ROSTER.clear()

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        # Unconfigured state
        st, data = _http_json(httpd.server_port, "GET", "/api/peer-style")
        assert st == 200
        assert data == {"configured": False, "machine": None, "style": None, "auto_style": None}
        st, err = _http_json(httpd.server_port, "POST", "/api/peer-style", {"emoji": "🍎"})
        assert st == 404 and err["ok"] is False

        # Configure peer-mail.json with 0600 permissions and extra keys
        cfg_path = tmp_path / "peer-mail.json"
        cfg_path.write_text(json.dumps({
            "enabled": True,
            "self_label": "host-alpha",
            "bind_ip": "127.0.0.1",
            "https_port": 0,
            "tls_cert_path": cert["cert_path"],
            "tls_key_path": cert["key_path"],
            "peers": {},
            "preserved_note": "keep-this-value",
        }), encoding="utf-8")
        os.chmod(cfg_path, 0o600)
        monkeypatch.setenv("AGENTSTACK_MAIL_PEER_CONFIG", str(cfg_path))
        monkeypatch.setenv("AGENTSTACK_DASHBOARD_URL", f"http://127.0.0.1:{_unused_port()}")

        rt = PeerMailRuntime(load_peer_mail_config(cfg_path), db_path=db_path)
        auto = default_machine_style("host-alpha")

        # Initial GET /api/peer-style
        st, data = _http_json(httpd.server_port, "GET", "/api/peer-style")
        assert st == 200
        assert data["configured"] is True
        assert data["machine"] == "host-alpha"
        assert data["style"] == auto
        assert data["auto_style"] == auto
        assert rt.collect_local_roster()["machine_style"] == auto

        # Populate snapshot cache to verify POST invalidates it
        server._PEER_SNAPSHOT_CACHE[("https://127.0.0.1:9", "0" * 64, "dummy")] = {"fetched_at": 1.0}

        # POST custom emoji + uppercase hex color (with same-origin headers)
        origin = f"http://127.0.0.1:{httpd.server_port}"
        st, res = _http_json(
            httpd.server_port,
            "POST",
            "/api/peer-style",
            {"emoji": "🍎", "color": "#68B6D6"},
            headers={"Origin": origin, "Sec-Fetch-Site": "same-origin"},
        )
        assert st == 200 and res["ok"] is True
        assert res["style"]["glyph"] == "🍎"
        assert res["style"]["glyph_id"] == "emoji"
        assert res["style"]["emoji"] == "🍎"
        assert res["style"]["color"] == "#68b6d6"
        assert res["style"]["tone_token"] == auto["tone_token"]
        assert res["style"]["custom"] is True
        assert res["auto_style"] == auto
        assert server._PEER_SNAPSHOT_CACHE == {}

        # Verify file mode 0600 and preserved keys
        assert stat.S_IMODE(cfg_path.stat().st_mode) == 0o600
        saved_json = json.loads(cfg_path.read_text(encoding="utf-8"))
        assert saved_json["preserved_note"] == "keep-this-value"
        assert saved_json["self_label"] == "host-alpha"
        assert saved_json["machine_style"] == {"emoji": "🍎", "color": "#68b6d6"}

        # Immediate reflection in PeerMailRuntime.collect_local_roster() without restart
        roster_after = rt.collect_local_roster()
        assert roster_after["machine_style"] == res["style"]

        # Partial update (emoji only preserves color)
        st, res2 = _http_json(httpd.server_port, "POST", "/api/peer-style", {"emoji": "👨‍💻"})
        assert st == 200 and res2["style"]["emoji"] == "👨‍💻" and res2["style"]["color"] == "#68b6d6"
        assert rt.collect_local_roster()["machine_style"]["glyph"] == "👨‍💻"

        # Clear back to auto
        st, res3 = _http_json(httpd.server_port, "POST", "/api/peer-style", {"emoji": "", "color": None})
        assert st == 200 and res3["ok"] is True
        assert res3["style"] == auto
        assert stat.S_IMODE(cfg_path.stat().st_mode) == 0o600
        cleared_json = json.loads(cfg_path.read_text(encoding="utf-8"))
        assert "machine_style" not in cleared_json
        assert cleared_json["preserved_note"] == "keep-this-value"
        assert rt.collect_local_roster()["machine_style"] == auto

        # Reject invalid inputs with 400
        for bad_payload in (
            {"color": "#fff"},
            {"color": "blue"},
            {"color": "#zzzzzz"},
            {"color": "#123456\n"},
            {"emoji": "<b>x</b>"},
            {"emoji": "🍎\n"},
            {"emoji": "🍎\x00"},
            {"emoji": "🍎 🍊"},
            {"emoji": "a" * 17},
            {"emoji": 123},
            {"color": 456},
        ):
            st, err = _http_json(httpd.server_port, "POST", "/api/peer-style", bad_payload)
            assert st == 400 and err["ok"] is False and err.get("error")

        # Security guards: cross-origin, wrong Content-Type, oversized body > 4 KiB
        st, _ = _http_json(
            httpd.server_port, "POST", "/api/peer-style", {"emoji": "🍎"},
            headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},
        )
        assert st == 403
        st, _ = _http_json(
            httpd.server_port, "POST", "/api/peer-style", {"emoji": "🍎"},
            headers={"Sec-Fetch-Site": "cross-site"},
        )
        assert st == 403
        st, _ = _http_json(
            httpd.server_port, "POST", "/api/peer-style", '{"emoji":"🍎"}'.encode("utf-8"),
            headers={"Content-Type": "text/plain"},
        )
        assert st == 415
        oversized = b'{"emoji":"' + (b"a" * 5000) + b'"}'
        st, _ = _http_json(httpd.server_port, "POST", "/api/peer-style", oversized)
        assert st == 413

        # Loopback-only guard rejects non-loopback client_address on both GET and POST
        monkeypatch.setattr(server, "_is_loopback_client", lambda _addr: False)
        st, err = _http_json(httpd.server_port, "GET", "/api/peer-style")
        assert st == 403 and err["error"] == "loopback_only"
        st, err = _http_json(httpd.server_port, "POST", "/api/peer-style", {"emoji": "🍎"})
        assert st == 403 and err["error"] == "loopback_only"
    finally:
        httpd.shutdown(); httpd.server_close()
