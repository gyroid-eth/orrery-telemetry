"""Tests for unified cross-machine badge and color contract."""

from __future__ import annotations

import ast
import http.client
import json
import os
import socket
import sqlite3
import stat
import subprocess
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
    compute_machine_order_indices,
    default_machine_style,
    default_machine_style_for_index,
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
        "created_at": 1700000200,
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
                "created_at": 1700000100,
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
            assert ma["color"] == "#445566" and ma["tone_token"] == default_machine_style_for_index(0)["tone_token"]
            assert mb["glyph"] == "🍎" and mb["glyph_id"] == "emoji" and mb["emoji"] == "🍎"
            assert mb["color"] == "#112233" and mb["tone_token"] == default_machine_style_for_index(1)["tone_token"]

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
        assert data == {"configured": False, "machine": None, "style": None, "auto_style": None, "peer_colors": {}}
        st, err = _http_json(httpd.server_port, "POST", "/api/peer-style", {"emoji": "🍎"})
        assert st == 404 and err["ok"] is False

        # Configure peer-mail.json with 0600 permissions, created_at, and extra keys
        cfg_path = tmp_path / "peer-mail.json"
        cfg_path.write_text(json.dumps({
            "enabled": True,
            "self_label": "host-alpha",
            "created_at": 1700000123,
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
        auto = default_machine_style("host-alpha", order_index=0)

        # Initial GET /api/peer-style
        st, data = _http_json(httpd.server_port, "GET", "/api/peer-style")
        assert st == 200
        assert data["configured"] is True
        assert data["machine"] == "host-alpha"
        assert data["style"] == auto
        assert data["auto_style"] == auto
        assert rt.collect_local_roster()["machine_style"] == auto
        assert rt.collect_local_roster()["machine_created_at"] == 1700000123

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

        # Verify file mode 0600, preserved keys, and preserved created_at
        assert stat.S_IMODE(cfg_path.stat().st_mode) == 0o600
        saved_json = json.loads(cfg_path.read_text(encoding="utf-8"))
        assert saved_json["preserved_note"] == "keep-this-value"
        assert saved_json["created_at"] == 1700000123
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
        assert cleared_json["created_at"] == 1700000123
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


def test_peer_color_override_is_local_and_survives_clear(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loc_cert = generate_self_signed_ip_cert(tmp_path / "loc.crt", tmp_path / "loc.key", bind_ip="127.0.0.1")
    peer_cert = generate_self_signed_ip_cert(tmp_path / "peer.crt", tmp_path / "peer.key", bind_ip="127.0.0.1")
    db_path = tmp_path / "local.sqlite3"
    _seed_db(db_path, [(1, "LocalLead", "codex", "gpt-5", "2026-12-07T00:00:00Z", None)])
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", None)
    monkeypatch.setattr(server, "DB_PATH", str(db_path))
    monkeypatch.setattr(server, "build_agents", lambda *a, **kw: [
        {"mail_agent_id": 1, "name": "LocalLead", "category": "agent", "program": "codex", "running": True, "act_state": "work"}
    ])
    server.invalidate_display_reuse()
    server._PEER_SNAPSHOT_CACHE.clear()
    server._PEER_LAST_LIVE_ROSTER.clear()

    cfg_path = tmp_path / "peer-mail.json"
    own_style = {"emoji": "🚀", "color": "#445566"}
    cfg_path.write_text(json.dumps({
        "enabled": True, "self_label": "host-a", "created_at": 1700000100,
        "bind_ip": "127.0.0.1", "https_port": _unused_port(),
        "tls_cert_path": loc_cert["cert_path"], "tls_key_path": loc_cert["key_path"],
        "machine_style": own_style,
        "peers": {"host-b": {"base_url": "https://127.0.0.1:9", "ca_cert_path": peer_cert["cert_path"]}},
    }), encoding="utf-8")
    os.chmod(cfg_path, 0o600)
    monkeypatch.setenv("AGENTSTACK_MAIL_PEER_CONFIG", str(cfg_path))
    monkeypatch.setenv("AGENTSTACK_DASHBOARD_URL", f"http://127.0.0.1:{_unused_port()}")

    peer_auto = server._default_machine_style("host-b", order_index=1)

    def fake_peer_roster(_cfg, _peer, _now):
        return {
            "state": "connected", "conn_label": "Connected", "directory_stale": False,
            "synced_at": 1700000400, "auth": "verified", "retry_at": None,
            "agents": [], "peer_edges": [], "local_edges": [],
            "raw_style": None, "machine_style": peer_auto, "machine_created_at": 1700000200,
        }

    monkeypatch.setattr(server, "_fetch_peer_roster", fake_peer_roster)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        st, data = _http_json(httpd.server_port, "GET", "/api/peer-style")
        assert st == 200 and data["peer_colors"] == {}

        for bad_payload in (
            {"peer": "host-b", "color": "#fff"},
            {"peer": "host-b", "color": "blue"},
            {"peer": "unknown-peer", "color": "#aabbcc"},
            {"peer": "host-b"},
            {"peer": "host-b", "emoji": "🍎"},
        ):
            st, err = _http_json(httpd.server_port, "POST", "/api/peer-style", bad_payload)
            assert st == 400 and err["ok"] is False and err.get("error"), bad_payload

        st, res = _http_json(httpd.server_port, "POST", "/api/peer-style", {"peer": "host-b", "color": "#AABBCC"})
        assert st == 200 and res["peer"] == "host-b" and res["color"] == "#aabbcc"
        saved = json.loads(cfg_path.read_text(encoding="utf-8"))
        assert stat.S_IMODE(cfg_path.stat().st_mode) == 0o600
        assert saved["peer_colors"] == {"host-b": "#aabbcc"}
        assert saved["machine_style"] == own_style

        st, data = _http_json(httpd.server_port, "GET", "/api/peer-style")
        assert st == 200 and data["peer_colors"] == {"host-b": "#aabbcc"}

        by_machine = {m["peer_id"]: m for m in server._peer_snapshot_payload()["machines"]}
        assert by_machine["host-b"]["color"] == "#aabbcc"
        assert by_machine["host-b"]["color_override"] is True
        assert by_machine["host-b"]["glyph"] == peer_auto["glyph"]
        assert "color_override" not in by_machine["host-a"]

        # What this machine advertises to peers never carries the override.
        rt = PeerMailRuntime(load_peer_mail_config(cfg_path), db_path=db_path)
        roster = rt.collect_local_roster()
        assert "peer_colors" not in roster
        assert "#aabbcc" not in json.dumps(roster)
        assert roster["machine_style"]["color"] == "#445566"

        st, res = _http_json(httpd.server_port, "POST", "/api/peer-style", {"peer": "host-b", "color": None})
        assert st == 200 and res["color"] is None
        cleared = json.loads(cfg_path.read_text(encoding="utf-8"))
        assert "peer_colors" not in cleared
        assert cleared["machine_style"] == own_style

        st, data = _http_json(httpd.server_port, "GET", "/api/peer-style")
        assert st == 200 and data["peer_colors"] == {}
        by_machine = {m["peer_id"]: m for m in server._peer_snapshot_payload()["machines"]}
        assert by_machine["host-b"]["color"] == peer_auto["color"]
        assert "color_override" not in by_machine["host-b"]
    finally:
        httpd.shutdown(); httpd.server_close()


def test_peer_color_save_preserves_legacy_created_at(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cert = generate_self_signed_ip_cert(tmp_path / "local.crt", tmp_path / "local.key", bind_ip="127.0.0.1")
    cfg_path = tmp_path / "peer-mail.json"
    cfg_path.write_text(json.dumps({
        "enabled": True, "self_label": "host-a", "bind_ip": "127.0.0.1", "https_port": 0,
        "tls_cert_path": cert["cert_path"], "tls_key_path": cert["key_path"],
        "peers": {"host-b": {"base_url": "https://127.0.0.1:9", "ca_cert_path": cert["cert_path"]}},
    }), encoding="utf-8")
    os.chmod(cfg_path, 0o600)
    created_at = 1_700_000_100
    os.utime(cfg_path, (created_at, created_at))
    monkeypatch.setenv("AGENTSTACK_MAIL_PEER_CONFIG", str(cfg_path))
    monkeypatch.setattr(server, "_PEER_SNAPSHOT_CACHE", {})
    runtime = PeerMailRuntime(load_peer_mail_config(cfg_path), db_path=tmp_path / "fixture.sqlite3")
    assert server._load_peer_snapshot_config()["created_at"] == runtime._current_machine_meta()[1] == created_at

    status, _ = server._update_peer_machine_style({"peer": "host-b", "color": "#aabbcc"})

    assert status == 200
    assert int(cfg_path.stat().st_mtime) > created_at + 100
    updated = server._load_peer_snapshot_config()["created_at"]
    assert server._compute_machine_order_indices({"host-a": updated, "host-b": created_at + 100}) == {
        "host-a": 0, "host-b": 1,
    }
    assert runtime._current_machine_meta()[1] == created_at
    assert json.loads(cfg_path.read_text(encoding="utf-8"))["created_at"] == created_at


def test_order_palette_helpers_tie_breaking_and_config_created_at(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected_colors = ("#f2b65a", "#68b6d6", "#b48ef0", "#63c98a", "#e87f9a")
    for idx in range(7):
        s_pm = default_machine_style_for_index(idx)
        s_srv = server._default_machine_style_for_index(idx)
        assert s_pm == s_srv
        assert s_pm["color"] == expected_colors[idx % 5]
        assert default_machine_style("ignored", order_index=idx) == s_pm

    # Tie-breaking sorts deterministically by lowercase label
    assert compute_machine_order_indices({"Gamma": 100, "alpha": 100, "Beta": 100}) == {
        "alpha": 0,
        "Beta": 1,
        "Gamma": 2,
    }
    assert server._compute_machine_order_indices({"Gamma": 100, "alpha": 100, "Beta": 100}) == {
        "alpha": 0,
        "Beta": 1,
        "Gamma": 2,
    }
    # Incomplete timestamps yield empty map (never tentatively assign partial indices)
    assert compute_machine_order_indices({"host-a": 100, "host-b": None}) == {}
    assert server._compute_machine_order_indices({"host-a": 100, "host-b": None}) == {}

    # load_peer_mail_config falls back to st_mtime read-only without mutating the file
    cert = generate_self_signed_ip_cert(tmp_path / "c.crt", tmp_path / "c.key", bind_ip="127.0.0.1")
    cfg_path = tmp_path / "peer-mail.json"
    raw_cfg = {
        "enabled": True,
        "self_label": "host-a",
        "bind_ip": "127.0.0.1",
        "https_port": 0,
        "tls_cert_path": cert["cert_path"],
        "tls_key_path": cert["key_path"],
        "peers": {},
    }
    raw_text = json.dumps(raw_cfg)
    cfg_path.write_text(raw_text, encoding="utf-8")
    os.utime(cfg_path, (1700000444, 1700000444))
    loaded = load_peer_mail_config(cfg_path)
    assert loaded.created_at == 1700000444
    assert cfg_path.read_text(encoding="utf-8") == raw_text

    # Runtime reloads created_at on file change without restart
    db_path = tmp_path / "a.sqlite3"
    _seed_db(db_path, [(1, "Alpha", "codex", "gpt-5", "2026-12-07T00:00:00Z", None)])
    monkeypatch.setenv("AGENTSTACK_DASHBOARD_URL", f"http://127.0.0.1:{_unused_port()}")
    rt = PeerMailRuntime(loaded, db_path=db_path)
    assert rt.collect_local_roster()["machine_created_at"] == 1700000444

    raw_cfg["created_at"] = 1700000111
    cfg_path.write_text(json.dumps(raw_cfg), encoding="utf-8")
    assert rt.collect_local_roster()["machine_created_at"] == 1700000111


def test_learned_peer_created_at_survives_restart_with_peer_offline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(server, "_PEER_SNAPSHOT_CACHE", {})
    monkeypatch.setattr(server, "_PEER_LAST_LIVE_ROSTER", {})

    peers = {
        "air": {"label": "air", "base_url": "https://air.example:8765", "cert_sha256": "a" * 64},
        "win": {"label": "win", "base_url": "https://win.example:8765", "cert_sha256": "b" * 64},
    }
    cfg = {
        "self_label": "mac",
        "peers": peers,
        "created_at": 1_700_000_100,
        "config_path": str(tmp_path / "peer-mail.json"),
        "raw_machine_style": None,
    }
    learned = {"air": 1_700_000_200, "win": 1_700_000_300}
    state = {"offline": False}

    def fake_peer_agents(_cfg, peer, _timeout, _answering):
        if state["offline"]:
            raise ConnectionError("peer unreachable")
        return {"agents": [], "machine_created_at": learned[peer["label"]]}

    monkeypatch.setattr(server, "_mtls_get_peer_agents", fake_peer_agents)

    def snapshot_created_at() -> tuple[dict, dict]:
        results = {lbl: server._fetch_peer_roster(cfg, peers[lbl], 1_700_000_400) for lbl in peers}
        created = {cfg["self_label"]: cfg["created_at"]}
        created.update({lbl: results[lbl]["machine_created_at"] for lbl in peers})
        return created, results

    def auto_styles(order: dict) -> dict:
        return {lbl: server._default_machine_style(lbl, order_index=idx) for lbl, idx in order.items()}

    created_before, first = snapshot_created_at()
    order_before = server._compute_machine_order_indices(created_before)
    assert order_before == {"mac": 0, "air": 1, "win": 2}
    auto_before = auto_styles(order_before)
    assert first["air"]["machine_created_at"] == 1_700_000_200

    state_path = tmp_path / "runtime" / "peer-created-at.json"
    stored = json.loads(state_path.read_text(encoding="utf-8"))
    assert stored["peers"]["air"]["machine_created_at"] == 1_700_000_200
    assert stored["peers"]["air"]["cert_sha256"] == "a" * 64

    # Simulate a dashboard restart while every peer is unreachable.
    server._PEER_SNAPSHOT_CACHE.clear()
    server._PEER_LAST_LIVE_ROSTER.clear()
    state["offline"] = True
    created_after, after = snapshot_created_at()
    assert after["air"]["state"] == "offline"
    order_after = server._compute_machine_order_indices(created_after)
    assert order_after == order_before
    assert auto_styles(order_after) == auto_before
    _local_style, local_auto = server._resolve_local_peer_style_state(cfg)
    assert local_auto == auto_before["mac"]

    # A changed certificate is a different peer: the old learned time must not be reused.
    server._PEER_SNAPSHOT_CACHE.clear()
    server._PEER_LAST_LIVE_ROSTER.clear()
    peers["air"]["cert_sha256"] = "c" * 64
    created_changed, changed = snapshot_created_at()
    assert changed["air"]["machine_created_at"] is None
    assert changed["win"]["machine_created_at"] == 1_700_000_300
    assert server._compute_machine_order_indices(created_changed) == {}
    kept = json.loads(state_path.read_text(encoding="utf-8"))
    assert kept["peers"]["air"]["cert_sha256"] == "a" * 64


def test_persisted_peer_created_at_requires_both_pins(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))
    pins = {"base_url": "https://127.0.0.1:9", "cert_sha256": "a" * 64}
    peer = {"label": "host-b", **pins}
    created_at = 1_700_000_100
    state = tmp_path / "peer-created-at.json"

    def write_record(record):
        state.write_text(json.dumps({"peers": {"host-b": {"machine_created_at": created_at, **record}}}),
                         encoding="utf-8")

    write_record(pins)
    assert server._persisted_peer_created_at(peer) == created_at
    for pin in pins:
        incomplete = pins.copy()
        del incomplete[pin]
        write_record(incomplete)
        assert server._persisted_peer_created_at(peer) is None, f"missing {pin}"
        write_record({**pins, pin: None})
        assert server._persisted_peer_created_at(peer) is None, f"null {pin}"


def test_set_peer_meta_persists_only_when_created_at_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(server, "_PEER_SNAPSHOT_CACHE", {})
    monkeypatch.setattr(server, "_PEER_LAST_LIVE_ROSTER", {})

    peer = {"label": "air", "base_url": "https://air.example:8765", "cert_sha256": "a" * 64}
    calls = {"remember": 0, "write": 0}
    real_remember = server._remember_peer_created_at
    real_write = server._write_private_json

    def counted_remember(p, created_at):
        calls["remember"] += 1
        return real_remember(p, created_at)

    def counted_write(target, payload):
        calls["write"] += 1
        return real_write(target, payload)

    monkeypatch.setattr(server, "_remember_peer_created_at", counted_remember)
    monkeypatch.setattr(server, "_write_private_json", counted_write)

    server._set_peer_meta(peer, created_at=1_700_000_200)
    state_path = tmp_path / "runtime" / "peer-created-at.json"
    first_bytes = state_path.read_bytes()
    assert calls == {"remember": 1, "write": 1}

    # A snapshot that learns the same value again must not touch the file.
    server._set_peer_meta(peer, created_at=1_700_000_200)
    assert calls == {"remember": 1, "write": 1}
    assert state_path.read_bytes() == first_bytes

    # A genuinely new value is still persisted.
    server._set_peer_meta(peer, created_at=1_700_000_300)
    assert calls == {"remember": 2, "write": 2}
    stored = json.loads(state_path.read_text(encoding="utf-8"))
    assert stored["peers"]["air"]["machine_created_at"] == 1_700_000_300


@pytest.mark.parametrize("machine_count", [2, 3])
def test_connection_order_symmetry_across_all_machine_perspectives(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    machine_count: int,
) -> None:
    # Reverse alphabetical labels vs join order so name/sha256 would NOT match created_at order
    specs = [
        ("host-z", 1700000100, 0),
        ("host-m", 1700000200, 1),
        ("host-a", 1700000300, 2),
    ][:machine_count]

    certs = {
        lbl: generate_self_signed_ip_cert(
            tmp_path / f"{lbl}.crt",
            tmp_path / f"{lbl}.key",
            bind_ip="127.0.0.1",
            common_name=f"peer-{lbl}",
        )
        for lbl, _, _ in specs
    }
    dbs = {}
    dashboards = {}
    runtimes = {}
    cfg_paths = {}

    monkeypatch.setattr(server, "_INSTANCE_SCOPE", None)
    monkeypatch.setattr(server, "build_agents", lambda *a, **kw: [
        {"mail_agent_id": 1, "name": "Lead", "category": "agent", "program": "codex", "running": True, "act_state": "work"}
    ])

    try:
        for lbl, created_at, _ in specs:
            db_path = tmp_path / f"{lbl}.sqlite3"
            _seed_db(db_path, [(1, f"Agent_{lbl}", "codex", "gpt-5", "2026-12-07T00:00:00Z", None)])
            dbs[lbl] = db_path
            dash = _mock_dashboard_agents({"agents": [
                {"mail_agent_id": 1, "name": f"Agent_{lbl}", "category": "agent", "program": "codex", "running": True, "act_state": "work"}
            ]})
            dashboards[lbl] = dash

        # Start each machine's PeerMailRuntime with placeholder peer URLs for its roster endpoint
        for lbl, created_at, _ in specs:
            cfg_p = tmp_path / f"rt-{lbl}.json"
            peers_dict = {
                other_lbl: {
                    "base_url": f"https://127.0.0.1:{_unused_port()}",
                    "ca_cert_path": certs[other_lbl]["cert_path"],
                }
                for other_lbl, _, _ in specs
                if other_lbl != lbl
            }
            cfg_p.write_text(json.dumps({
                "enabled": True,
                "self_label": lbl,
                "created_at": created_at,
                "bind_ip": "127.0.0.1",
                "https_port": 0,
                "tls_cert_path": certs[lbl]["cert_path"],
                "tls_key_path": certs[lbl]["key_path"],
                "peers": peers_dict,
            }), encoding="utf-8")
            monkeypatch.setenv("AGENTSTACK_DASHBOARD_URL", f"http://127.0.0.1:{dashboards[lbl].server_port}")
            rt = PeerMailRuntime(load_peer_mail_config(cfg_p), db_path=dbs[lbl])
            rt.start()
            # Pre-warm dashboard agents cache for this runtime while env points at its mock dashboard
            rt.collect_local_roster()
            runtimes[lbl] = rt

        # Write each machine's dashboard peer-mail.json pointing to the live PeerMailRuntime ports
        for lbl, created_at, _ in specs:
            cfg_p = tmp_path / f"dash-{lbl}.json"
            peers_dict = {
                other_lbl: {
                    "base_url": f"https://127.0.0.1:{runtimes[other_lbl].bound_port}",
                    "ca_cert_path": certs[other_lbl]["cert_path"],
                }
                for other_lbl, _, _ in specs
                if other_lbl != lbl
            }
            cfg_p.write_text(json.dumps({
                "enabled": True,
                "self_label": lbl,
                "created_at": created_at,
                "bind_ip": "127.0.0.1",
                "https_port": runtimes[lbl].bound_port,
                "tls_cert_path": certs[lbl]["cert_path"],
                "tls_key_path": certs[lbl]["key_path"],
                "peers": peers_dict,
            }), encoding="utf-8")
            cfg_paths[lbl] = cfg_p

        expected_by_label = {lbl: default_machine_style_for_index(slot) for lbl, _, slot in specs}

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            for viewer_lbl, _, _ in specs:
                server.invalidate_display_reuse()
                server._PEER_SNAPSHOT_CACHE.clear()
                server._PEER_LAST_LIVE_ROSTER.clear()
                monkeypatch.setattr(server, "DB_PATH", str(dbs[viewer_lbl]))
                monkeypatch.setenv("AGENTSTACK_MAIL_PEER_CONFIG", str(cfg_paths[viewer_lbl]))

                snap = server._peer_snapshot_payload()
                by_m = {m["peer_id"]: m for m in snap["machines"]}
                for target_lbl, _, _ in specs:
                    exp = expected_by_label[target_lbl]
                    assert by_m[target_lbl]["glyph"] == exp["glyph"]
                    assert by_m[target_lbl]["glyph_id"] == exp["glyph_id"]
                    assert by_m[target_lbl]["color"] == exp["color"]
                    assert by_m[target_lbl]["tone_token"] == exp["tone_token"]
                    assert by_m[target_lbl]["pattern_id"] == exp["pattern_id"]
                    assert by_m[target_lbl]["custom_style"] is False

                st, style_resp = _http_json(httpd.server_port, "GET", "/api/peer-style")
                assert st == 200
                assert style_resp["auto_style"] == expected_by_label[viewer_lbl]
                assert style_resp["style"] == expected_by_label[viewer_lbl]
        finally:
            httpd.shutdown(); httpd.server_close()
    finally:
        for rt in runtimes.values():
            rt.stop()
        for dash in dashboards.values():
            dash.shutdown(); dash.server_close()


def test_pending_peer_stability_and_custom_override_with_order_palette(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ca, cb, cc = (
        generate_self_signed_ip_cert(
            tmp_path / f"{n}.crt",
            tmp_path / f"{n}.key",
            bind_ip="127.0.0.1",
            common_name=f"peer-{n}",
        )
        for n in ("a", "b", "c")
    )
    local_db = tmp_path / "a.sqlite3"
    _seed_db(local_db, [(1, "LocalLead", "codex", "gpt-5", "2026-12-07T00:00:00Z", None)])
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", None)
    monkeypatch.setattr(server, "DB_PATH", str(local_db))
    monkeypatch.setattr(server, "build_agents", lambda *a, **kw: [
        {"mail_agent_id": 1, "name": "LocalLead", "category": "agent", "program": "codex", "running": True, "act_state": "work"}
    ])

    peer_b_state: dict[str, Any] = {
        "created_at": 1700000050,  # Earlier than host-a (1700000100)!
        "custom_style": None,
    }
    peer_c_state: dict[str, Any] = {"online": False, "created_at": 1700000010}

    def _on_agents_b(_p: str) -> tuple[int, dict[str, Any]]:
        style = peer_b_state["custom_style"] or default_machine_style("host-b")
        return 200, {
            "machine_label": "host-b",
            "observed_at": 1765000000,
            "machine_created_at": peer_b_state["created_at"],
            "machine_style": style,
            "roster_observed": True,
            "roster_stale": False,
            "agents": [{"id": "2", "name": "BetaBot", "category": "agent", "program": "codex", "running": True, "act_state": "wait"}],
            "peer_edges": [],
            "local_edges": [],
        }

    def _on_agents_c(_p: str) -> tuple[int, dict[str, Any]]:
        if not peer_c_state["online"]:
            return 503, {"error": "starting"}
        return 200, {
            "machine_label": "host-c",
            "observed_at": 1765000000,
            "machine_created_at": peer_c_state["created_at"],
            "machine_style": default_machine_style("host-c"),
            "roster_observed": True,
            "roster_stale": False,
            "agents": [{"id": "3", "name": "GammaBot", "category": "agent", "program": "codex", "running": True, "act_state": "wait"}],
            "peer_edges": [],
            "local_edges": [],
        }

    srv_b = PeerMailHttpsServer(
        bind_ip="127.0.0.1", port=0, cert_path=cb["cert_path"], key_path=cb["key_path"],
        peers=[PeerEndpoint("host-a", f"https://127.0.0.1:{_unused_port()}", ca["cert_path"], ca["cert_sha256"])],
        on_deliver=lambda _p, _b: (200, {"ok": True}),
        on_agents=_on_agents_b,
    )
    srv_c = PeerMailHttpsServer(
        bind_ip="127.0.0.1", port=0, cert_path=cc["cert_path"], key_path=cc["key_path"],
        peers=[PeerEndpoint("host-a", f"https://127.0.0.1:{_unused_port()}", ca["cert_path"], ca["cert_sha256"])],
        on_deliver=lambda _p, _b: (200, {"ok": True}),
        on_agents=_on_agents_c,
    )

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        with srv_b, srv_c:
            cfg_path = tmp_path / "peer-mail.json"
            # Phase 1: Cold start with host-b online (earlier created_at=50) and host-c pending (offline)
            cfg_path.write_text(json.dumps({
                "enabled": True,
                "self_label": "host-a",
                "created_at": 1700000100,
                "bind_ip": "127.0.0.1",
                "https_port": _unused_port(),
                "tls_cert_path": ca["cert_path"],
                "tls_key_path": ca["key_path"],
                "peers": {
                    "host-b": {"base_url": f"https://127.0.0.1:{srv_b.bound_port}", "ca_cert_path": cb["cert_path"]},
                    "host-c": {"base_url": f"https://127.0.0.1:{srv_c.bound_port}", "ca_cert_path": cc["cert_path"]},
                },
            }), encoding="utf-8")
            monkeypatch.setenv("AGENTSTACK_MAIL_PEER_CONFIG", str(cfg_path))
            server.invalidate_display_reuse()
            server._PEER_SNAPSHOT_CACHE.clear()
            server._PEER_LAST_LIVE_ROSTER.clear()

            snap_pending = server._peer_snapshot_payload()
            m_pending = {m["peer_id"]: m for m in snap_pending["machines"]}
            # Must NOT tentatively assign host-b slot 0 or host-a slot 1 while host-c is still pending
            assert m_pending["host-a"]["color"] == server._default_machine_style("host-a")["color"]
            assert m_pending["host-b"]["color"] == server._default_machine_style("host-b")["color"]
            st, style_pending = _http_json(httpd.server_port, "GET", "/api/peer-style")
            assert st == 200 and style_pending["auto_style"] == server._default_machine_style("host-a")

            # Phase 2: host-c arrives (created_at=10 -> slot 0), host-b (50 -> slot 1), host-a (100 -> slot 2)
            peer_c_state["online"] = True
            server._PEER_SNAPSHOT_CACHE.clear()
            snap_all = server._peer_snapshot_payload()
            m_all = {m["peer_id"]: m for m in snap_all["machines"]}
            assert m_all["host-c"]["color"] == default_machine_style_for_index(0)["color"]
            assert m_all["host-b"]["color"] == default_machine_style_for_index(1)["color"]
            assert m_all["host-a"]["color"] == default_machine_style_for_index(2)["color"]

            # Phase 3: Add a 4th pending offline peer host-d -> existing machines retain cached auto slots without flicker
            cfg_path.write_text(json.dumps({
                "enabled": True,
                "self_label": "host-a",
                "created_at": 1700000100,
                "bind_ip": "127.0.0.1",
                "https_port": _unused_port(),
                "tls_cert_path": ca["cert_path"],
                "tls_key_path": ca["key_path"],
                "peers": {
                    "host-b": {"base_url": f"https://127.0.0.1:{srv_b.bound_port}", "ca_cert_path": cb["cert_path"]},
                    "host-c": {"base_url": f"https://127.0.0.1:{srv_c.bound_port}", "ca_cert_path": cc["cert_path"]},
                    "host-d": {"base_url": f"https://127.0.0.1:{_unused_port()}", "ca_cert_path": cc["cert_path"], "cert_sha256": cc["cert_sha256"]},
                },
            }), encoding="utf-8")
            server._PEER_SNAPSHOT_CACHE.clear()
            snap_retained = server._peer_snapshot_payload()
            m_ret = {m["peer_id"]: m for m in snap_retained["machines"]}
            assert m_ret["host-c"]["color"] == default_machine_style_for_index(0)["color"]
            assert m_ret["host-b"]["color"] == default_machine_style_for_index(1)["color"]
            assert m_ret["host-a"]["color"] == default_machine_style_for_index(2)["color"]
            st, style_ret = _http_json(httpd.server_port, "GET", "/api/peer-style")
            assert st == 200 and style_ret["auto_style"] == default_machine_style_for_index(2)

            # Phase 4: Custom emoji/color on host-b overrides order-based default while preserving slot-1 tone_token
            peer_b_state["custom_style"] = {"emoji": "🦉", "color": "#224466", "custom": True}
            server._PEER_SNAPSHOT_CACHE.clear()
            snap_custom = server._peer_snapshot_payload()
            mb_cust = {m["peer_id"]: m for m in snap_custom["machines"]}["host-b"]
            assert mb_cust["glyph"] == "🦉" and mb_cust["emoji"] == "🦉" and mb_cust["color"] == "#224466"
            assert mb_cust["tone_token"] == default_machine_style_for_index(1)["tone_token"]
            assert mb_cust["custom_style"] is True
    finally:
        httpd.shutdown(); httpd.server_close()


def test_install_sh_writes_created_at_once_and_preserves_existing(tmp_path: Path) -> None:
    install_src = (Path(__file__).resolve().parents[1] / "scripts" / "install.sh").read_text(encoding="utf-8")
    fn_block = "ensure_peer_mail_created_at_file() {" + install_src.split("ensure_peer_mail_created_at_file() {", 1)[1].split("\nmain() {", 1)[0]

    cfg_path = tmp_path / "peer-mail.json"
    cfg_path.write_text(json.dumps({"enabled": True, "self_label": "host-a"}), encoding="utf-8")
    os.chmod(cfg_path, 0o600)

    def _run(dry_run: str) -> subprocess.CompletedProcess[str]:
        script = f"""set -euo pipefail
PYTHON_BIN={json.dumps(sys.executable)}
DRY_RUN={dry_run}
MAIL_DB={json.dumps(str(tmp_path / "storage.sqlite3"))}
plan() {{ printf 'PLAN:%s\\n' "$*"; }}
{fn_block}
ensure_peer_mail_created_at
"""
        return subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True)

    # Dry run does not modify file
    dry = _run("true")
    assert "PLAN:record created_at timestamp" in dry.stdout
    assert "created_at" not in json.loads(cfg_path.read_text(encoding="utf-8"))

    # First real run writes integer created_at and preserves 0600 mode
    _run("false")
    first_data = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert type(first_data["created_at"]) is int and first_data["created_at"] > 0
    assert stat.S_IMODE(cfg_path.stat().st_mode) == 0o600

    # Existing created_at is preserved untouched on subsequent runs
    first_data["created_at"] = 1600000123
    cfg_path.write_text(json.dumps(first_data), encoding="utf-8")
    _run("false")
    second_data = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert second_data["created_at"] == 1600000123


def test_dashboard_server_remains_strictly_stdlib_only() -> None:
    server_path = Path(__file__).resolve().parents[1] / "dashboard" / "server.py"
    tree = ast.parse(server_path.read_text(encoding="utf-8"), filename=str(server_path))
    forbidden_top_level = {"agentstack_mail", "cryptography"}
    forbidden_anywhere = {"cryptography", "agentstack_mail.peer_mail", "agentstack_mail.peer_mail_https"}
    found: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".", 1)[0] in forbidden_top_level:
                    found.append(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module.split(".", 1)[0] in forbidden_top_level:
                found.append(node.module)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if any(alias.name == f or alias.name.startswith(f + ".") for f in forbidden_anywhere):
                    found.append(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            if any(node.module == f or node.module.startswith(f + ".") for f in forbidden_anywhere):
                found.append(node.module)
    assert found == []
