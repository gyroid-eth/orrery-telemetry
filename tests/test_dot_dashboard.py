"""OpenAI dots as one agent across roster, graph, decks and mobile."""
from __future__ import annotations

from contextlib import contextmanager
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time

import pytest

import dashboard.server as server
from dashboard import mobile_projection, mobile_relay
from test_network_node import HARNESS, LOCAL_MAKERS_JS

ROOT = Path(__file__).resolve().parents[1]


def _fixture_png():
    import struct
    import zlib

    def chunk(kind, data):
        return (
            struct.pack(">I", len(data)) + kind + data
            + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(b"\0\xff\xc0\x40"))
        + chunk(b"IEND", b"")
    )


def _manifest_path(runtime, name="DotBot"):
    return Path(runtime) / "persistent" / f"{name}.json"


def _write_manifest(path, *, name="DotBot", agent_id=1, project="/fixture/project",
                    server_instance_id="mail-instance-fixture", pid=0, **overrides):
    path.parent.mkdir(parents=True, exist_ok=True)
    value = {
        "kind": "orrery-persistent-runtime-v1",
        "interaction": "event-sink",
        "bridge_contract": "orrery-event-sink-v1",
        "name": name,
        "agent_id": agent_id,
        "project_key": project,
        "server_instance_id": server_instance_id,
        "pid": pid,
        "program": "orrery-dot",
    }
    value.update(overrides)
    path.write_text(json.dumps(value))
    path.chmod(0o600)


def _write_db(path):
    with sqlite3.connect(path) as connection:
        connection.executescript(
            """
            CREATE TABLE projects (id INTEGER PRIMARY KEY, human_key TEXT);
            CREATE TABLE mail_instances (id INTEGER PRIMARY KEY, instance_id TEXT);
            CREATE TABLE agents (
                id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT, model TEXT,
                program TEXT, task_description TEXT, last_active_ts TEXT,
                inception_ts TEXT, retired_at TEXT
            );
            INSERT INTO projects VALUES (1, '/fixture/project');
            INSERT INTO mail_instances VALUES (1, 'mail-instance-fixture');
            INSERT INTO agents VALUES (
                1, 1, 'DotBot', 'deterministic', 'orrery-dot', 'dot',
                datetime('now'), datetime('now'), NULL
            );
            """
        )


@pytest.fixture
def dot_runtime(tmp_path, monkeypatch):
    database = tmp_path / "mail.sqlite3"
    _write_db(database)
    runtime = tmp_path / "runtime"
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    monkeypatch.setattr(server, "DB_PATH", str(database))
    monkeypatch.setattr(server, "RUNTIME_DIR", str(runtime))
    monkeypatch.setattr(server, "PERSISTENT_PROFILES_DIR", str(profiles))
    monkeypatch.setattr(server, "PROJECT_KEY", "/fixture/project")
    monkeypatch.setattr(server, "VAULT", "")
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", None)
    monkeypatch.setattr(server, "tmux_state", lambda: {})
    monkeypatch.setattr(server, "_display_tmux_state", lambda: {})
    monkeypatch.setattr(server, "agentmail_state", lambda: ({}, {}))
    monkeypatch.setattr(server, "codex_apps", {}, raising=False)
    monkeypatch.setattr(server, "_codex_app_runtimes", lambda: {})
    monkeypatch.setattr(server, "_deliverables_index", lambda: {})
    monkeypatch.setattr(server, "_retired_names", lambda _key: set())
    monkeypatch.setattr(server, "_name_substitutions", lambda: {})
    monkeypatch.setattr(server, "_observe_activity", lambda *_args, **_kwargs: 0)
    monkeypatch.setattr(server, "_prune_observed", lambda _names: None)
    return runtime, database


@contextmanager
def _dot_process(runtime, manifest, *, launch_manifest=None, env_manifest=None):
    target = launch_manifest or manifest
    environment = dict(
        os.environ,
        ORRERY_DOT_RUNTIME_MANIFEST=str(env_manifest or target),
    )
    program = "import sys; print('ready', flush=True); sys.stdin.read()"
    wrapper = (
        f"import os, sys; os.execv(sys.executable, "
        f"[sys.executable, '-c', {program!r}])"
    )
    process = subprocess.Popen(
        [sys.executable, "-c", wrapper],
        env=environment,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert process.stdout.readline().strip() == "ready"
        _write_manifest(target, pid=process.pid)
        yield process
    finally:
        try:
            process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate(timeout=5)


def _deck_row(name="DotBot"):
    return next(row for row in server.build_agents(history_days=None) if row["name"] == name)


def test_live_dot_is_promoted_in_roster_and_stays_in_graph_outside_window(dot_runtime, monkeypatch):
    runtime, _ = dot_runtime
    manifest = _manifest_path(runtime)
    node = {"name": "DotBot", "program": "orrery-dot", "model": "deterministic",
            "last_active": 1, "_mail_agent_id": 1, "retired": False}
    monkeypatch.setattr(server, "_raw_graph",
                        lambda **_kw: {"nodes": [node], "edges": [], "spawn": []})
    with _dot_process(runtime, manifest):
        deck = _deck_row()
        assert deck["category"] == "agent"
        assert deck["running"] is True
        assert deck["terminal"] is False
        assert deck["provider"] == "dot"
        assert deck["observation"]["state"] == "observed"
        assert deck["effort_unavailable"] == "unsupported"
        assert deck["resume_capability"] == "unsupported_provider"
        assert deck["permission_resume_supported"] is False
        assert "NO TERMINAL" not in json.dumps(deck)
        assert "EVENT-SINK" not in json.dumps(deck)

        net = next(row for row in server.graph_payload(1, False)["nodes"]
                   if row["name"] == "DotBot")
        assert net["present"] is True
        assert net["running"] is True
        assert net["attached"] is False
        assert net["state"] == "run"
        assert net["terminal"] is False
        assert net["provider"] == "dot"
        assert net["resume_capability"] == "unsupported_provider"


def test_stopped_and_invalid_dot_manifests_fail_closed(dot_runtime):
    runtime, _ = dot_runtime
    manifest = _manifest_path(runtime)
    with _dot_process(runtime, manifest) as process:
        assert _deck_row()["running"] is True
    stopped = _deck_row()
    assert (stopped["category"], stopped["running"]) == ("gone", False)
    assert "terminal" not in stopped

    bad_cases = [
        {"mode": 0o644},
        {"kind": "orrery-persistent-agent-v1"},
        {"interaction": "headless"},
        {"bridge_contract": "wrong"},
        {"name": "OtherBot"},
        {"agent_id": 2},
        {"project_key": "/other/project"},
        {"server_instance_id": "wrong-instance"},
        {"pid": 2**31 - 1},
    ]
    with _dot_process(runtime, manifest) as process:
        for case in bad_cases:
            case = dict(case)
            mode = case.pop("mode", 0o600)
            _write_manifest(manifest, **{"pid": process.pid, **case})
            manifest.chmod(mode)
            row = _deck_row()
            assert (row["category"], row["running"]) == ("gone", False), case
        _write_manifest(manifest, pid=process.pid)
        assert _deck_row()["running"] is True


def test_dot_manifest_rejects_symlink_hardlink_wrong_owner_and_env(dot_runtime, monkeypatch):
    runtime, _ = dot_runtime
    manifest = _manifest_path(runtime)
    real_uid = os.getuid()
    with _dot_process(runtime, manifest) as process:
        duplicate = manifest.with_name("DotBot-copy.json")
        os.link(manifest, duplicate)
        row = _deck_row()
        assert (row["category"], row["running"]) == ("gone", False)
        duplicate.unlink()
        # A symlink at the exact path is not followed.
        target = manifest.with_name("target.json")
        manifest.rename(target)
        manifest.symlink_to(target)
        assert _deck_row()["running"] is False
        manifest.unlink()
        target.rename(manifest)
        assert _deck_row()["running"] is True
        with monkeypatch.context() as mp:
            mp.setattr(server.os, "getuid", lambda: real_uid + 1)
            row = _deck_row()
            assert (row["category"], row["running"]) == ("gone", False)
        assert _deck_row()["running"] is True

    mismatch = _manifest_path(runtime)
    other = runtime / "other.json"
    with _dot_process(runtime, mismatch, env_manifest=other):
        row = _deck_row()
        assert (row["category"], row["running"]) == ("gone", False)


def test_dot_scan_skips_db_when_only_normal_bridge_manifest_exists(dot_runtime, monkeypatch):
    runtime, _ = dot_runtime
    manifest = _manifest_path(runtime, "BridgeBot")
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps({
        "kind": "orrery-persistent-runtime-v1",
        "pid": os.getpid(),
        "profile_path": "/fixture/profiles/BridgeBot.json",
        "name": "BridgeBot",
        "agent_id": 1,
        "project_key": "/fixture/project",
        "server_instance_id": "mail-instance-fixture",
        "interaction": "headless",
    }))
    manifest.chmod(0o600)
    calls = []

    def probe_db():
        calls.append(1)
        raise AssertionError("dot DB query ran without a dot candidate")

    monkeypatch.setattr(server, "_db", probe_db)
    assert server._verified_persistent_bridges({}) == {}
    assert calls == []


def test_dot_exit_refuses_without_touching_tmux(dot_runtime, monkeypatch):
    runtime, _ = dot_runtime
    manifest = _manifest_path(runtime)

    def unexpected(*_args, **_kwargs):
        raise AssertionError("tmux touched")

    monkeypatch.setattr(server, "_has_session", unexpected)
    monkeypatch.setattr(server, "_tmux", unexpected)
    monkeypatch.setattr(server, "_tmux_run", unexpected)
    with _dot_process(runtime, manifest):
        row = _deck_row()
        assert (row["terminal"], row["provider"]) == (False, "dot")
        result = server.do_exit("DotBot")
    assert result["ok"] is False
    assert result["category"] == "gone"


def test_dot_assets_are_allowlisted_and_mobile_projection_keeps_dot():
    svg = (ROOT / "dashboard" / "assets" / "dot.svg").read_bytes()
    assert len(svg) < 500
    assert b'viewBox="0 0 16 16"' in svg
    assert b"#ece2cc" in svg
    assert b'aria-label="OpenAI dot"' in svg and b"<title>OpenAI dot</title>" in svg
    assert b"<text" not in svg
    assert server.THEME_ASSETS["/assets/dot.svg"][0].endswith("dashboard/assets/dot.svg")
    assert server.is_public_static("/assets/dot.svg") is True
    relay_assets = mobile_relay.static_assets(ROOT / "dashboard")
    assert Path(relay_assets["/assets/dot.svg"][0]).read_bytes() == svg

    for provider, program in (("dot", "orrery-dot"), ("", "orrery-dot")):
        projected = mobile_projection.project_agent({
            "name": "DotBot", "provider": provider, "program": program,
            "model": "deterministic", "running": True, "state": "run",
        })
        assert projected["provider"] == "dot"
        assert projected["state"] == "run"


def test_network_node_and_deck_render_dot_without_text_chip():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is unavailable")
    html = (ROOT / "dashboard" / "index.html").read_text(encoding="utf-8")
    script = HARNESS + LOCAL_MAKERS_JS + (ROOT / "dashboard" / "network_node.js").read_text() + """
const api=window.OrreryNetworkNode;
const rows=[
  {provider:'dot', model:'deterministic'},
  {program:'orrery-dot', model:'deterministic'},
];
const result=rows.map(g=>({
  key:api.providerKeyFor(g),
  tree:snapshot(api.render('DotBot',{...g,state:'run',running:true},{avatar:()=>null})),
}));
process.stdout.write(JSON.stringify(result));
"""
    rendered = subprocess.run([node, "-e", script], capture_output=True, text=True,
                              check=True, timeout=10)
    trees = json.loads(rendered.stdout)
    for row in trees:
        assert row["key"] == "dot"
        text = json.dumps(row["tree"])
        assert "/assets/dot.svg?v=0" in text
        assert '"data-provider": "dot"' in text
        assert '"title": "OpenAI dot"' in text
        assert '"aria-label": "OpenAI dot"' in text
        for forbidden in ("DOT · MCP", "NO TERMINAL", "EVENT-SINK"):
            assert forbidden not in text

    logo_map = re.search(r"^const USAGE_LOGO=.*?;", html, re.M).group(0)
    deck = re.search(r"^function deckProviderLogo\(.*?^}", html, re.M | re.S).group(0)
    deck_script = """
global.window={};
function providerKeyFor(a){return a.provider;}
function providerBadge(){return {outerHTML:''};}
function assetURL(p){return '/assets/'+p+'.svg';}
""" + logo_map + deck + """
process.stdout.write(JSON.stringify(deckProviderLogo({provider:'dot'},'on')));
"""
    result = subprocess.run([node, "-e", deck_script], capture_output=True, text=True,
                            check=True, timeout=10)
    badge = json.loads(result.stdout)
    assert "/assets/dot.svg" in badge and "OpenAI dot" in badge
    assert 'aria-label="OpenAI dot"' in badge
    for forbidden in ("DOT · MCP", "NO TERMINAL", "EVENT-SINK"):
        assert forbidden not in badge


def test_dot_portrait_overlay_serves_http_and_mobile(dot_runtime, monkeypatch, tmp_path):
    from _dashboard_http_fixture import dashboard_http_fixture

    overlay = tmp_path / "fictional-faces"
    overlay.mkdir()
    png = _fixture_png()
    (overlay / "DotBot.png").write_bytes(png)
    monkeypatch.setattr(server, "PORTRAIT_OVERLAY_DIR", str(overlay))
    monkeypatch.setattr(server, "CUSTOM_PORTRAITS_PATH", "")
    assert server._portrait_file("DotBot", False) == str(overlay / "DotBot.png")
    status, body, mime = server.mobile_portrait_payload("DotBot")
    assert (status, body, mime) == (200, png, "image/png")

    httpd = dashboard_http_fixture(server)
    worker = threading.Thread(target=httpd.serve_forever, daemon=True)
    worker.start()
    try:
        connection = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=3)
        try:
            connection.request("GET", "/portrait?name=DotBot")
            response = connection.getresponse()
            assert response.status == 200
            assert response.getheader("Content-Type") == "image/png"
            assert response.read() == png
        finally:
            connection.close()
    finally:
        httpd.shutdown()
        httpd.server_close()
        worker.join(3)
        assert not worker.is_alive()


def test_live_muse_is_promoted_in_roster_and_graph_as_muse(dot_runtime, monkeypatch):
    runtime, database = dot_runtime
    with sqlite3.connect(database) as connection:
        connection.execute(
            """
            INSERT INTO agents VALUES (
                2, 1, 'MuseBot', 'deterministic', 'orrery-muse', 'muse',
                datetime('now'), datetime('now'), NULL
            )
            """
        )
    manifest = _manifest_path(runtime, "MuseBot")
    node = {"name": "MuseBot", "program": "orrery-muse", "model": "deterministic",
            "last_active": 1, "_mail_agent_id": 2, "retired": False}
    monkeypatch.setattr(server, "_raw_graph",
                        lambda **_kw: {"nodes": [node], "edges": [], "spawn": []})
    with _dot_process(runtime, manifest) as process:
        _write_manifest(manifest, name="MuseBot", agent_id=2, pid=process.pid, program="orrery-muse")
        deck = _deck_row("MuseBot")
        assert deck["category"] == "agent"
        assert deck["running"] is True
        assert deck["terminal"] is False
        assert deck["provider"] == "muse"
        assert deck["observation"]["state"] == "observed"
        assert deck["effort_unavailable"] == "unsupported"
        assert deck["resume_capability"] == "unsupported_provider"
        assert deck["permission_resume_supported"] is False

        net = next(row for row in server.graph_payload(1, False)["nodes"]
                   if row["name"] == "MuseBot")
        assert net["present"] is True
        assert net["running"] is True
        assert net["attached"] is False
        assert net["state"] == "run"
        assert net["terminal"] is False
        assert net["provider"] == "muse"
        assert net["resume_capability"] == "unsupported_provider"


def test_muse_assets_mobile_projection_and_network_node_render():
    svg = (ROOT / "dashboard" / "assets" / "muse.svg").read_bytes()
    assert len(svg) < 500
    assert b'viewBox="0 0 16 16"' in svg
    assert b"#ece2cc" in svg
    assert b'aria-label="Meta Muse"' in svg and b"<title>Meta Muse</title>" in svg
    assert b"<text" not in svg
    assert server.THEME_ASSETS["/assets/muse.svg"][0].endswith("dashboard/assets/muse.svg")
    assert server.is_public_static("/assets/muse.svg") is True
    relay_assets = mobile_relay.static_assets(ROOT / "dashboard")
    assert Path(relay_assets["/assets/muse.svg"][0]).read_bytes() == svg

    for provider, program in (("muse", "orrery-muse"), ("", "orrery-muse")):
        projected = mobile_projection.project_agent({
            "name": "MuseBot", "provider": provider, "program": program,
            "model": "deterministic", "running": True, "state": "run",
        })
        assert projected["provider"] == "muse"
        assert projected["state"] == "run"

    node = shutil.which("node")
    if not node:
        pytest.skip("node is unavailable")
    html = (ROOT / "dashboard" / "index.html").read_text(encoding="utf-8")
    script = HARNESS + LOCAL_MAKERS_JS + (ROOT / "dashboard" / "network_node.js").read_text() + """
const api=window.OrreryNetworkNode;
const rows=[
  {provider:'muse', model:'deterministic'},
  {program:'orrery-muse', model:'deterministic'},
];
const result=rows.map(g=>({
  key:api.providerKeyFor(g),
  tree:snapshot(api.render('MuseBot',{...g,state:'run',running:true},{avatar:()=>null})),
}));
process.stdout.write(JSON.stringify(result));
"""
    rendered = subprocess.run([node, "-e", script], capture_output=True, text=True,
                              check=True, timeout=10)
    trees = json.loads(rendered.stdout)
    for row in trees:
        assert row["key"] == "muse"
        text = json.dumps(row["tree"])
        assert "/assets/muse.svg?v=0" in text
        assert '"data-provider": "muse"' in text
        assert '"title": "Meta Muse"' in text
        assert '"aria-label": "Meta Muse"' in text

    logo_map = re.search(r"^const USAGE_LOGO=.*?;", html, re.M).group(0)
    deck = re.search(r"^function deckProviderLogo\(.*?^}", html, re.M | re.S).group(0)
    deck_script = """
global.window={};
function providerKeyFor(a){return a.provider;}
function providerBadge(){return {outerHTML:''};}
function assetURL(p){return '/assets/'+p+'.svg';}
""" + logo_map + deck + """
process.stdout.write(JSON.stringify(deckProviderLogo({provider:'muse'},'on')));
"""
    result = subprocess.run([node, "-e", deck_script], capture_output=True, text=True,
                            check=True, timeout=10)
    badge = json.loads(result.stdout)
    assert "/assets/muse.svg" in badge and "Meta Muse" in badge
    assert 'aria-label="Meta Muse"' in badge
