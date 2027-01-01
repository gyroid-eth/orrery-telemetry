"""Tests for mTLS peer roster endpoint (GET /v1/agents) and dashboard GET /api/peer-snapshot."""

from __future__ import annotations

import concurrent.futures, contextlib, http.client, json, socket, sqlite3, ssl, sys, threading, time, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agentstack_mail.peer_mail import (
    PeerMailConfig,
    PeerMailRuntime,
    collect_local_intra_edges,
    default_machine_style,
)
from agentstack_mail.peer_mail_https import (
    AGENTS_PATH, PeerEndpoint, PeerMailDeliveryError, PeerMailHttpsClient, PeerMailHttpsServer, generate_self_signed_ip_cert,
)
from dashboard import server


def _unused_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _seed_db(db_path: Path, agents: list[tuple[Any, ...]], msgs: list[tuple[Any, ...]] = ()) -> None:
    with sqlite3.connect(db_path) as conn:
        conn.executescript(
            "CREATE TABLE agents (id INTEGER PRIMARY KEY, name TEXT, program TEXT, model TEXT, last_active_ts TEXT, retired_at TEXT);"
            "CREATE TABLE messages (id INTEGER PRIMARY KEY, sender_id INTEGER, subject TEXT, body_md TEXT, created_ts TEXT);"
            "CREATE TABLE message_recipients (message_id INTEGER, agent_id INTEGER, kind TEXT);"
        )
        conn.executemany("INSERT INTO agents VALUES (?, ?, ?, ?, ?, ?)", agents)
        for mid, sid, rid, subj, body, ts in msgs:
            conn.execute("INSERT INTO messages VALUES (?, ?, ?, ?, ?)", (mid, sid, subj, body, ts))
            conn.execute("INSERT INTO message_recipients VALUES (?, ?, 'to')", (mid, rid))


def _mock_http(payload: dict[str, Any]) -> ThreadingHTTPServer:
    class _H(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None: return
        def do_GET(self) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(200); self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd


def test_remote_session_identity_uses_only_explicit_mail_ids():
    import shutil
    import subprocess

    if not shutil.which("node"):
        pytest.skip("Node required to run the Reader identity selection")
    instance = "ab" * 16
    machine = dict(server._default_machine_style("beta"), id="peer-beta", slug="beta",
                   peer_id="beta", name="beta", mail_instance_id=instance)
    # /v1/agents also assigns id from legacy rows without a Mail binding.
    raw = dict(name="LiveWorker", program="codex", running=True, id="55")
    rows = [server._format_peer_snapshot_agent(dict(raw, **fields), machine, is_local=False,
                                               directory_stale=False)
            for fields in (dict(mail_instance_id=instance, mail_agent_id=55), {})]
    assert all(row["agent_id"] == "55" for row in rows)
    source = (Path(server.__file__).parent / "mobile/mobile.js").read_text()
    ref = next(line for line in source.splitlines() if line.startswith("const ref=value=>"))
    identity = source.split("function sessionIdentity()", 1)[1].split("\n}", 1)[0]
    script = f"""
      const selector=null, target=null, mailIdentity=()=>null, relayPrefix='/view/peer-relay/beta';
      const name='LiveWorker@beta';
      {ref}
      function sessionIdentity(){identity}
      }}
      console.log(JSON.stringify({json.dumps(rows)}.map(row=>{{
        globalThis.window={{OrreryMobileProfile:{{agent:()=>row}}}};
        return sessionIdentity();
      }})));
    """
    assert json.loads(subprocess.check_output(["node", "-e", script])) == [
        dict(mail_instance_id=instance, mail_agent_id=55), None]


@pytest.mark.parametrize("mode", ["dashboard", "cold_miss"])
@pytest.mark.parametrize("instance_id", ["ab" * 16, "12345678-9abc-4def-8123-456789abcdef"])
def test_mtls_get_agents_roster_and_authz(instance_id: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    ca, cb = (generate_self_signed_ip_cert(tmp_path / f"{n}.crt", tmp_path / f"{n}.key", bind_ip="127.0.0.1") for n in ("a", "b"))
    db_b = tmp_path / "node_b.sqlite3"
    _seed_db(db_b, [
        (11, "AlphaNode", "claude-code", "claude-sonnet", "2026-12-07T00:00:00Z", None),
        (12, "ShadowRelay", "peer-mail", "none", "2026-12-07T00:00:00Z", None),
        (13, "Ghost@node-a", "peer-mail", "none", "2026-12-07T00:00:00Z", None),
        (14, "RetiredNode", "codex", "gpt-5", "2026-12-07T00:00:00Z", "2026-12-06T00:00:00Z"),
    ], msgs=[
        (101, 13, 11, "Ping from A", "secret-body", "2026-12-07T00:00:00Z"),
        (102, 13, 14, "To retired", "ignored", "2026-12-07T00:00:00Z"),
    ])
    with sqlite3.connect(db_b) as conn:
        conn.execute("CREATE TABLE mail_instances (id INTEGER PRIMARY KEY, instance_id TEXT)")
        conn.execute("INSERT INTO mail_instances VALUES (1, ?)", (instance_id,))
    mock_dash = _mock_http({"agents": [
        {"mail_agent_id": 55, "name": "LiveWorker", "category": "agent", "program": "claude-code", "provider": "anthropic",
         "model": "claude-sonnet", "effort": "high", "running": True, "act_state": "work", "parent_agent": "RootLead",
         "ctx_used": 42000, "ctx_window": 200000, "work_disp": "1m 20s", "last_disp": "30s",
         "annot": {"role": "reviewer", "api_key": "leaked"}, "registration_token": "secret-tok", "env": {"X": "1"}},
        {"mail_agent_id": 59, "name": "ResidentBot", "category": "bot", "program": "helper-bot", "provider": "openai", "model": "gpt-5", "running": True, "act_state": "wait", "act_disp": "work"},
        {"mail_agent_id": 56, "name": "PeerShadow", "program": "peer-mail", "running": True},
        {"mail_agent_id": 57, "name": "Bad@node-a", "program": "codex", "running": True},
        {"mail_agent_id": 58, "name": "OldWorker", "category": "retired", "program": "codex", "retired": True, "running": False},
    ]}) if mode == "dashboard" else None
    monkeypatch.setenv("AGENTSTACK_DASHBOARD_URL", f"http://127.0.0.1:{mock_dash.server_port if mock_dash else _unused_port()}")
    cfg_b = PeerMailConfig(
        enabled=True, self_label="node-b", bind_ip="127.0.0.1", https_port=0,
        tls_cert_path=Path(cb["cert_path"]), tls_key_path=Path(cb["key_path"]),
        peers={"node-a": PeerEndpoint("node-a", f"https://127.0.0.1:{_unused_port()}", ca["cert_path"], ca["cert_sha256"])},
    )
    try:
        with PeerMailRuntime(cfg_b, db_path=db_b) as rt_b:
            ep_b = PeerEndpoint("node-b", f"https://127.0.0.1:{rt_b.bound_port}", cb["cert_path"], cb["cert_sha256"])
            client_a = PeerMailHttpsClient(cert_path=ca["cert_path"], key_path=ca["key_path"], peers=[ep_b])
            res = client_a.get_agents("node-b", timeout=3.0)
            assert res["machine_label"] == "node-b" and isinstance(res["observed_at"], int)
            assert res["machine_style"] == default_machine_style("node-b")
            assert res["peer_edges"] == [{"id": 101, "from_name": "Ghost", "from_machine": "node-a", "to_name": "AlphaNode", "subject": "Ping from A", "created_ts": 1796601600}]
            by_name = {a["name"]: a for a in res["agents"]}
            if mode == "dashboard":
                assert res["roster_observed"] is True and res["roster_stale"] is False
                assert res["mail_instance_id"] == instance_id
                assert rt_b.collect_local_roster()["mail_instance_id"] == instance_id
                assert rt_b._roster_instance_id({"mail_instance_id": "cd" * 16}) is None
                assert set(by_name) == {"LiveWorker", "ResidentBot"} and by_name["ResidentBot"]["category"] == "bot"
                assert (by_name["ResidentBot"]["act_state"], by_name["ResidentBot"]["act_disp"]) == ("wait", "work")
                w = by_name["LiveWorker"]
                assert w["mail_agent_id"] == 55
                assert w["id"] == "55" and w["running"] is True and w["act_state"] == "work" and w["presence_observed"] is True
                assert w["parent_agent"] == "RootLead" and w["ctx_used"] == 42000 and w["ctx_window"] == 200000 and w["work_disp"] == "1m 20s" and w["effort"] == "high"
                assert w["parent_party"] == {"name": "RootLead", "machine_id": "peer-node-b"}
                assert "parent_party" not in by_name["ResidentBot"]
                assert w["annot"] == {"role": "reviewer"} and "registration_token" not in w and "env" not in w
            else:
                assert res["agents"] == []
                assert res["roster_observed"] is False and res["roster_stale"] is True
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            ctx.load_verify_locations(cafile=cb["cert_path"]); ctx.load_cert_chain(certfile=ca["cert_path"], keyfile=ca["key_path"])
            conn = http.client.HTTPSConnection("127.0.0.1", rt_b.bound_port, timeout=3.0, context=ctx)
            conn.request("POST", AGENTS_PATH, body=b"{}", headers={"Content-Type": "application/json", "Content-Length": "2"})
            assert conn.getresponse().status == 405; conn.close()
            rt_b.server._peer_pins = [("0" * 64, "node-a")]
            with pytest.raises(PeerMailDeliveryError) as exc_info:
                client_a.get_agents("node-b", timeout=3.0)
            assert exc_info.value.status == 403 and exc_info.value.code == "NOT_AUTHORIZED"
    finally:
        if mock_dash is not None: mock_dash.shutdown(); mock_dash.server_close()


@pytest.mark.parametrize("with_program", [False, True])
def test_local_peer_edges_keep_the_same_order_and_filter_old_schemas(tmp_path: Path, with_program: bool) -> None:
    path = tmp_path / "fixture.sqlite3"
    with contextlib.closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE agents (id INTEGER PRIMARY KEY, name TEXT, retired_at TEXT);
            CREATE TABLE messages (id INTEGER PRIMARY KEY, sender_id INTEGER, subject TEXT, created_ts TEXT);
            CREATE TABLE message_recipients (message_id INTEGER, agent_id INTEGER);
            CREATE INDEX messages_sender_created ON messages(sender_id, created_ts DESC);
            CREATE INDEX recipients_message ON message_recipients(message_id);
            INSERT INTO agents VALUES (1,'Remote@Fixture',NULL), (2,'Local',NULL),
                (3,'Retired','2026-01-01'), (4,'Other@Elsewhere',NULL), (5,'SecondLocal',NULL),
                (6,'DirectoryOnly',NULL);
            INSERT INTO messages VALUES (1,1,'first','2026-05-01 00:00:00'),
                (2,1,'second','2026-05-01 00:00:00'), (3,4,'unknown peer','2026-05-01 00:00:01'),
                (4,2,'local only','2026-05-01 00:00:02'),
                (5,6,'no qualified sender','2026-05-01 00:00:03');
            INSERT INTO message_recipients VALUES (1,2),(2,5),(2,3),(2,2),(3,2),(4,2),(5,2);
        """)
        if with_program:
            db.execute("ALTER TABLE agents ADD COLUMN program TEXT")
            db.execute("UPDATE agents SET program='peer-mail' WHERE id=6")
    peers = server._collect_local_peer_edges(str(path), {"Fixture"})
    assert [(edge["id"], edge["from_name"], edge["to_name"]) for edge in peers] == [
        (2, "Remote", "Local"), (2, "Remote", "SecondLocal"), (1, "Remote", "Local")
    ]


@pytest.mark.parametrize("analyzed", [False, True])
def test_peer_edge_limit_breaks_recipient_ties_by_agent_id(tmp_path: Path, analyzed: bool) -> None:
    path = tmp_path / "fixture.sqlite3"
    with contextlib.closing(sqlite3.connect(path)) as db, db:
        db.executescript("""
            CREATE TABLE agents (id INTEGER PRIMARY KEY, name TEXT, program TEXT, retired_at TEXT);
            CREATE TABLE messages (id INTEGER PRIMARY KEY, sender_id INTEGER, subject TEXT, created_ts INTEGER);
            CREATE TABLE message_recipients (message_id INTEGER NOT NULL, agent_id INTEGER NOT NULL,
                PRIMARY KEY(message_id, agent_id));
            CREATE INDEX idx_messages_sender_created ON messages(sender_id, created_ts DESC);
            CREATE INDEX idx_messages_created_ts ON messages(created_ts);
            CREATE INDEX idx_message_recipients_agent_message ON message_recipients(agent_id,message_id);
            CREATE INDEX idx_message_recipients_agent ON message_recipients(agent_id);
            INSERT INTO agents VALUES (1,'Remote@Fixture','peer-mail',NULL), (2,'LocalA','codex',NULL),
                (3,'LocalB','codex',NULL), (4,'LocalSender','codex',NULL);
        """)
        db.executemany("INSERT INTO messages VALUES (?,4,'local',?)", ((i, i) for i in range(1, 1001)))
        db.executemany("INSERT INTO message_recipients VALUES (?,2)", ((i,) for i in range(1, 1001)))
        db.executemany("INSERT INTO messages VALUES (?,1,'peer',?)", ((i, i) for i in range(1001, 1051)))
        db.executemany("INSERT INTO message_recipients VALUES (?,3)", ((i,) for i in range(1001, 1051)))
        # Insert the smaller agent ID second, so rowid and the primary key disagree.
        db.execute("INSERT INTO message_recipients VALUES (1001,2)")
        if analyzed:
            db.execute("ANALYZE")
    for limit in (50, 51):
        edges = server._collect_local_peer_edges(str(path), {"Fixture"}, limit=limit)
        expected = [(i, "LocalB") for i in range(1050, 1001, -1)]
        expected.extend([(1001, "LocalA"), (1001, "LocalB")][:limit - 49])
        assert [(edge["id"], edge["to_name"]) for edge in edges] == expected


def test_dashboard_peer_snapshot_endpoint(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    local_db = tmp_path / "local.sqlite3"
    _seed_db(local_db, [
        (7, "LocalLead", "codex", "gpt-5", "2026-12-07T00:00:00Z", None),
        (70, "RemoteCoder@node-peer", "peer-mail", "none", "2026-12-07T00:00:00Z", None),
    ], msgs=[(201, 70, 7, "Inbound reply", "hidden-body", "2026-12-07T00:01:00Z")])
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", None); monkeypatch.setattr(server, "DB_PATH", str(local_db))
    monkeypatch.delenv("AGENTSTACK_MAIL_PEER_CONFIG", raising=False)
    monkeypatch.setattr(server, "build_agents", lambda *a, **kw: [
        {"mail_agent_id": 7, "name": "LocalLead", "category": "agent", "program": "codex", "provider": "openai",
         "model": "gpt-5", "effort": "high", "running": True, "act_state": "work", "parent_agent": "Root",
         "ctx_used": 12000, "ctx_window": 128000, "work_disp": "45s", "last_disp": "10s", "annot": {"role": "lead"}, "registration_token": "hidden"},
        {"mail_agent_id": 9, "name": "LocalBot", "category": "bot", "program": "helper", "running": True, "act_state": "wait"},
        {"mail_agent_id": 8, "name": "OldRetired", "category": "retired", "retired": True, "running": False},
    ])
    server.invalidate_display_reuse(); server._PEER_SNAPSHOT_CACHE.clear(); server._PEER_LAST_LIVE_ROSTER.clear()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    opener, url = urllib.request.build_opener(urllib.request.ProxyHandler({})), f"http://127.0.0.1:{httpd.server_port}/api/peer-snapshot"
    try:
        assert json.loads(opener.open(url, timeout=5.0).read()) == {"configured": False, "version": 1, "synthetic": False, "machines": [], "agents": [], "messages": []}
        cl, cr, co = (generate_self_signed_ip_cert(tmp_path / f"{n}.crt", tmp_path / f"{n}.key", bind_ip="127.0.0.1") for n in ("loc", "rem", "off"))
        remote_srv = PeerMailHttpsServer(
            bind_ip="127.0.0.1", port=0, cert_path=cr["cert_path"], key_path=cr["key_path"],
            peers=[PeerEndpoint("node-local", f"https://127.0.0.1:{_unused_port()}", cl["cert_path"], cl["cert_sha256"])],
            on_deliver=lambda _p, _b: (200, {"ok": True}),
            on_agents=lambda _p: (200, {"machine_label": "node-peer", "observed_at": 1765000000,
                                       "roster_observed": True, "roster_stale": False, "agents": [
                {"id": "99", "name": "RemoteCoder", "category": "bot", "program": "claude-code", "provider": "anthropic",
                 "model": "claude-sonnet", "effort": "medium", "running": True, "act_state": "wait", "presence_observed": True,
                 "parent_agent": "PeerLead", "ctx_used": 9000, "ctx_window": 200000, "work_disp": "2m", "last_disp": "5s", "role": "coder",
                 "agent_role_task": True, "secret_key": "nope"},
                {"id": "98", "name": "RemoteLegacy", "category": "agent", "program": "codex-cli",
                 "model": "gpt-5", "running": True, "act_state": "wait", "presence_observed": True},
            ], "peer_edges": [{"id": 301, "from_name": "LocalLead", "from_machine": "node-local", "to_name": "RemoteCoder", "subject": "Outbound task", "created_ts": 1796601700}]}),
        )
        with remote_srv:
            cfg_path = tmp_path / "peer-mail.json"
            cfg_path.write_text(json.dumps({
                "enabled": True, "self_label": "node-local", "bind_ip": "127.0.0.1", "https_port": _unused_port(),
                "tls_cert_path": cl["cert_path"], "tls_key_path": cl["key_path"],
                "peers": {
                    "node-peer": {"base_url": f"https://127.0.0.1:{remote_srv.bound_port}", "ca_cert_path": cr["cert_path"]},
                    "node-down": {"base_url": f"https://127.0.0.1:{_unused_port()}", "ca_cert_path": co["cert_path"], "cert_sha256": co["cert_sha256"]},
                },
            }), encoding="utf-8")
            monkeypatch.setenv("AGENTSTACK_MAIL_PEER_CONFIG", str(cfg_path))
            for mod in ("agentstack_mail", "agentstack_mail.peer_mail", "agentstack_mail.peer_mail_https", "cryptography"):
                monkeypatch.setitem(sys.modules, mod, None)
            snap = json.loads(opener.open(url, timeout=10.0).read())
            # This older mTLS server has a current roster and no recipient endpoint.
            parent, error = server._resolve_peer_spawn_parent("RemoteCoder", "node-peer")
            assert parent is None
            failure = server.spawn_failure.describe({"ok": False, "error": error})
            assert failure["code"] == "remote_parent_upgrade_required"
            assert "Update ORRERY Mail" in failure["text"]
        by_m, by_a, by_msg = {m["peer_id"]: m for m in snap["machines"]}, {a["name"]: a for a in snap["agents"]}, {m["subject"]: m for m in snap["messages"]}
        assert snap["configured"] is True and snap["version"] == 1 and snap["synthetic"] is False
        assert by_m["node-peer"]["mail_instance_id"] == by_m["node-peer"]["id"] == "peer-node-peer"
        assert by_a["RemoteCoder"]["mail_instance_id"] == "peer-node-peer"
        assert by_m["node-local"]["isLocal"] is True and by_m["node-peer"]["connection"]["state"] == "connected" and by_m["node-down"]["connection"]["state"] == "offline"
        for lbl in ("node-local", "node-peer", "node-down"):
            exp = server._default_machine_style(lbl)
            assert by_m[lbl]["glyph"] == exp["glyph"] and by_m[lbl]["glyph_id"] == exp["glyph_id"]
            assert by_m[lbl]["emoji"] is None and by_m[lbl]["color"] == exp["color"]
            assert by_m[lbl]["tone_token"] == exp["tone_token"] and by_m[lbl]["pattern_id"] == exp["pattern_id"]
        assert set(by_a) == {"LocalLead", "LocalBot", "RemoteCoder", "RemoteLegacy"} and by_a["LocalBot"]["category"] == "bot"
        # The live row advertises the role/task endpoint; a newer peer's flag
        # is passed through and an older peer's omission stays absent.
        assert by_a["LocalLead"]["agent_role_task"] is True
        assert by_a["RemoteCoder"]["agent_role_task"] is True
        assert "agent_role_task" not in by_a["RemoteLegacy"]
        assert by_a["LocalLead"]["machine_color"] == server._default_machine_style("node-local")["color"]
        assert by_a["RemoteCoder"]["machine_color"] == server._default_machine_style("node-peer")["color"]
        assert by_a["LocalLead"]["party_key"] == "v1:peer-node-local:7" and by_a["LocalLead"]["ctx_used"] == 12000 and "registration_token" not in by_a["LocalLead"]
        rc = by_a["RemoteCoder"]
        assert rc["party_key"] == "v1:peer-node-peer:99" and rc["parent_agent"] == "PeerLead" and rc["ctx_used"] == 9000 and "secret_key" not in rc
        assert rc["parent_party"] == {"name": "PeerLead", "machine_id": "peer-node-peer"}
        assert by_a["LocalLead"]["parent_party"] == {"name": "Root", "machine_id": "peer-node-local"}
        assert set(by_msg) == {"Inbound reply", "Outbound task"}
        inb = by_msg["Inbound reply"]
        assert inb["delivery_state"] == "delivered" and inb["shareable"] is True and inb["synthetic"] is False
        assert inb["sender_party"]["party_key"] == "v1:peer-node-peer:99" and inb["recipients"][0]["party_key"] == "v1:peer-node-local:7"
        assert by_msg["Outbound task"]["sender_party"]["party_key"] == "v1:peer-node-local:7" and by_msg["Outbound task"]["recipients"][0]["party_key"] == "v1:peer-node-peer:99"
    finally:
        httpd.shutdown(); httpd.server_close()


@pytest.mark.parametrize("recipient_id", [None, True, 8])
def test_peer_parent_requires_matching_registration_id(monkeypatch, recipient_id):
    monkeypatch.setattr(server, "_load_peer_snapshot_config", lambda: {"peers": {"peer-b": {"label": "peer-b"}}})
    monkeypatch.setattr(server, "_mtls_get_peer_agents", lambda *args: {
        "machine_label": "peer-b", "roster_observed": True, "roster_stale": False,
        "agents": [{"name": "Lead", "id": "7"}],
    })
    monkeypatch.setattr(server, "_mtls_get_peer_recipient", lambda *args: {"name": "Lead", "id": recipient_id})
    parent, error = server._resolve_peer_spawn_parent("Lead", "peer-b")
    assert parent is None and error


def _check_remote_parent(monkeypatch, rows, recipient):
    monkeypatch.setattr(server, "_load_peer_snapshot_config", lambda: {"peers": {"peer-b": {"label": "peer-b"}}})
    monkeypatch.setattr(server, "_mtls_get_peer_agents", lambda *args: {
        "machine_label": "peer-b", "roster_observed": True, "roster_stale": False, "agents": rows,
    })

    def lookup(*args):
        if isinstance(recipient, str):
            raise server._PeerSnapshotError(404, recipient, code=recipient)
        return recipient

    monkeypatch.setattr(server, "_mtls_get_peer_recipient", lookup)
    return server._resolve_peer_spawn_parent("Lead", "peer-b")


def test_peer_parent_row_without_a_number_takes_the_recipient_id(monkeypatch):
    parent, error = _check_remote_parent(monkeypatch, [{"name": "Lead", "id": "Lead"}], {"name": "Lead", "id": 7})
    assert error is None and parent == ("Lead@peer-b", 7)


@pytest.mark.parametrize("row", [
    {"name": "Lead", "id": "8"},
    {"name": "Lead", "id": "lead"},
    {"name": "Lead", "id": "Other"},
    {"name": "Lead"},
    {"name": "Lead", "id": "Lead", "mail_agent_id": 8},
    # Instance scope reports an unbound row with the field present and empty.
    {"name": "Lead", "id": "Lead", "mail_agent_id": None},
    {"name": "Lead", "id": "Lead", "mail_agent_id": ""},
    {"name": "Lead", "id": "Lead", "mail_agent_id": 0},
    {"name": "Lead", "id": "Lead", "mail_agent_id": "seven"},
])
def test_peer_parent_rejects_any_other_unmatched_row(monkeypatch, row):
    parent, error = _check_remote_parent(monkeypatch, [row], {"name": "Lead", "id": 7})
    assert parent is None and error


@pytest.mark.parametrize("rows, recipient", [
    ([], {"name": "Lead", "id": 7}),
    ([{"name": "Other", "id": "Other"}], {"name": "Lead", "id": 7}),
    ([{"name": "Lead", "id": "Lead", "retired": True}], {"name": "Lead", "id": 7}),
    ([{"name": "Lead", "id": "Lead", "category": "retired"}], {"name": "Lead", "id": 7}),
    ([{"name": "Lead", "id": "Lead", "program": "peer-mail"}], {"name": "Lead", "id": 7}),
    ([{"name": "Lead", "id": "Lead"}], "RECIPIENT_NOT_FOUND"),
    ([{"name": "Lead", "id": "Lead"}], "AMBIGUOUS_RECIPIENT"),
    ([{"name": "Lead", "id": "Lead"}], "AGENT_RETIRED"),
    ([{"name": "Lead", "id": "Lead"}], {"name": "lead", "id": 7}),
    ([{"name": "Lead", "id": "Lead"}], {"name": "Lead", "id": None}),
])
def test_peer_parent_without_a_number_keeps_the_other_refusals(monkeypatch, rows, recipient):
    parent, error = _check_remote_parent(monkeypatch, rows, recipient)
    assert parent is None and error


def test_switch_parent_uses_record_only_when_the_peer_cannot_be_reached(monkeypatch):
    peer = {"label": "node-b", "base_url": "https://127.0.0.1:9", "cert_sha256": "0" * 64,
            "ca_cert_path": "/fixture/ca"}
    cfg = {"peers": {"node-b": peer}, "tls_cert_path": "/fixture/tls", "tls_key_path": "/fixture/key"}
    monkeypatch.setattr(server, "_load_peer_snapshot_config", lambda: cfg)
    monkeypatch.setattr(server, "_PEER_SNAPSHOT_CACHE", {})
    seen = []

    def offline(_cfg, _peer, timeout, *_a, **_k):
        seen.append(timeout)
        raise TimeoutError("unreachable")
    monkeypatch.setattr(server, "_mtls_get_peer_agents", offline)
    assert server._resolve_peer_spawn_parent("Lead", "node-b", True) == (None, None)
    parent, error = server._resolve_peer_spawn_parent("Lead", "node-b")
    assert parent is None and "roster unavailable" in error
    assert seen[0] <= server._PEER_SNAPSHOT_TIMEOUT and seen[1] == server._PEER_OPERATION_TIMEOUT


def test_switch_parent_skips_a_peer_already_known_offline(monkeypatch):
    peer = {"label": "node-b", "base_url": "https://127.0.0.1:9", "cert_sha256": "0" * 64,
            "ca_cert_path": "/fixture/ca"}
    cfg = {"peers": {"node-b": peer}, "tls_cert_path": "/fixture/tls", "tls_key_path": "/fixture/key"}
    monkeypatch.setattr(server, "_load_peer_snapshot_config", lambda: cfg)
    key = server._peer_cache_key(cfg, peer)
    monkeypatch.setattr(server, "_PEER_SNAPSHOT_CACHE", {
        key: {"failed": True, "cooldown_until": time.monotonic() + 60},
    })
    monkeypatch.setattr(server, "_mtls_get_peer_agents",
                        lambda *_a, **_k: pytest.fail("waited for a peer already known offline"))
    assert server._resolve_peer_spawn_parent("Lead", "node-b", True) == (None, None)


@pytest.mark.parametrize("answer", ["http", "bad-roster", "missing", "retired"])
def test_switch_parent_keeps_a_reachable_peers_refusals(monkeypatch, answer):
    peer = {"label": "node-b", "base_url": "https://127.0.0.1:9", "cert_sha256": "0" * 64,
            "ca_cert_path": "/fixture/ca"}
    cfg = {"peers": {"node-b": peer}, "tls_cert_path": "/fixture/tls", "tls_key_path": "/fixture/key"}
    monkeypatch.setattr(server, "_load_peer_snapshot_config", lambda: cfg)
    monkeypatch.setattr(server, "_PEER_SNAPSHOT_CACHE", {})

    def agents(*_a, **_k):
        if answer == "http":
            raise server._PeerSnapshotError(500, "HTTP 500")
        return {"machine_label": "node-b", "roster_observed": True, "roster_stale": False,
                "agents": [] if answer == "missing" else [{"name": "Lead", "id": "Lead"}]}
    monkeypatch.setattr(server, "_mtls_get_peer_agents", agents)

    def recipient(*_a, **_k):
        if answer == "bad-roster":
            raise ValueError("invalid peer roster payload")
        raise server._PeerSnapshotError(404, answer, code="AGENT_RETIRED")
    monkeypatch.setattr(server, "_mtls_get_peer_recipient", recipient)
    parent, error = server._resolve_peer_spawn_parent("Lead", "node-b", True)
    assert parent is None and error


def test_switch_registration_keeps_the_pinned_parent_without_a_peer_binding(monkeypatch, tmp_path):
    from types import SimpleNamespace

    script = tmp_path / "launcher"
    script.write_text("#!/bin/sh\n")
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(server, "HERE", str(tmp_path))
    monkeypatch.setattr(server, "_project_key", lambda: "/p")
    monkeypatch.setattr(server, "_is_wsl", lambda: False)
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", None)
    monkeypatch.setattr(server, "_PEER_SNAPSHOT_CACHE", {})
    monkeypatch.setattr(server, "_load_peer_snapshot_config", lambda: {"peers": {"peer-b": {"label": "peer-b"}}})
    monkeypatch.setattr(server, "_mtls_get_peer_agents",
                        lambda *_a, **_k: (_ for _ in ()).throw(TimeoutError("offline")))
    monkeypatch.setattr(server, "_mtls_get_peer_recipient",
                        lambda *_a, **_k: pytest.fail("recipient lookup reached an offline peer"))
    calls = []

    def mcp(method, args):
        calls.append((method, args))
        if method == "register_agent":
            return {"ok": True, "data": {"id": 73, "name": "FirstAgent", "registration_token": "fixture-token"}}
        return {"ok": True, "data": {}}
    monkeypatch.setattr(server, "_mcp_call", mcp)
    monkeypatch.setattr(server, "_tmux_run", lambda *_a, **_k: SimpleNamespace(returncode=1, stdout="", stderr=""))
    monkeypatch.setattr(server, "_spawn_log_tail_and_reason", lambda *_a: ("", ""))
    monkeypatch.setattr(server, "_spawn_log_failure", lambda *_a: {})
    monkeypatch.setattr(server, "_archive_spawn_log", lambda *_a: None)
    monkeypatch.setattr(server.subprocess, "Popen",
                        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("fixture stop")))
    spec = server.SpawnLaunchSpec("claude", "claude-code", "next", str(script))
    result = server.spawn_with_launch_spec({
        "parent": "ParentAgent@peer-b", "name": "FirstAgent", "task": "go on", "dir": str(tmp_path),
        "provider": "claude", "model": "next", "switch": server._Switch("fixture-token", "old task"), "tools": {},
    }, spec)
    assert not result["ok"]
    registration, = [args for method, args in calls if method == "register_agent"]
    assert "peer_parent" not in registration
    assert registration["name"] == "FirstAgent" and registration["registration_token"] == "fixture-token"


def test_older_mail_cannot_silently_drop_remote_parent(monkeypatch):
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", None)
    monkeypatch.setattr(server, "_mcp_tool_parameters", lambda method: {"name", "registration_token"})
    monkeypatch.setattr(server, "_mcp_jsonrpc", lambda *args: pytest.fail("unsafe registration"))
    result = server._mcp_call("register_agent", {"name": "Child", "peer_parent": "Lead@peer-b#7"})
    assert not result["ok"] and "remote parent" in result["error"]


@pytest.mark.parametrize("roster_fields", [
    {"roster_observed": True, "roster_stale": True},
    {"roster_observed": False, "roster_stale": False},
    {"roster_observed": True, "roster_stale": False, "machine_label": "wrong-peer"},
    {"roster_observed": True},
    {"roster_stale": False},
])
def test_spawn_rejects_unverified_peer_roster(monkeypatch, roster_fields):
    peer = {"label": "node-b"}
    monkeypatch.setattr(server, "_load_peer_snapshot_config", lambda: {"peers": {"node-b": peer}})
    monkeypatch.setattr(server, "_mtls_get_peer_agents", lambda *args: {
        "machine_label": "node-b", "agents": [{"name": "RemoteLead"}], **roster_fields,
    })
    monkeypatch.setattr(server, "_mtls_get_peer_recipient", lambda *args:
                        pytest.fail("invalid roster reached the Mail recipient check"))
    parent, error = server._resolve_peer_spawn_parent("RemoteLead", "node-b")
    assert parent is None and "roster unavailable" in error


def test_roster_cold_start_never_dumps_sqlite_and_cache_survives_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ca, cb = (generate_self_signed_ip_cert(tmp_path / f"{n}.crt", tmp_path / f"{n}.key", bind_ip="127.0.0.1") for n in ("a", "b"))
    db_path = tmp_path / "bulk.sqlite3"
    _seed_db(db_path, [(i, f"HistNode{i:03d}", "codex", "gpt-5", f"2026-12-07T00:{i // 60:02d}:{i % 60:02d}Z", None) for i in range(1, 71)])
    cfg = PeerMailConfig(
        enabled=True, self_label="node-b", bind_ip="127.0.0.1", https_port=0,
        tls_cert_path=Path(cb["cert_path"]), tls_key_path=Path(cb["key_path"]),
        peers={"node-a": PeerEndpoint("node-a", f"https://127.0.0.1:{_unused_port()}", ca["cert_path"], ca["cert_sha256"])},
    )
    rt = PeerMailRuntime(cfg, db_path=db_path)
    monkeypatch.setattr(rt, "_DASHBOARD_ROSTER_TIMEOUT", 0.2)
    monkeypatch.setenv("AGENTSTACK_DASHBOARD_URL", f"http://127.0.0.1:{_unused_port()}")
    cold = rt.collect_local_roster()
    assert cold["agents"] == []
    assert cold["roster_observed"] is False
    assert cold["roster_stale"] is True

    mock_dash = _mock_http({"agents": [{"mail_agent_id": 1, "name": "LiveOnly", "program": "claude-code", "provider": "anthropic", "model": "claude-sonnet", "running": True, "act_state": "work"}]})
    try:
        monkeypatch.setenv("AGENTSTACK_DASHBOARD_URL", f"http://127.0.0.1:{mock_dash.server_port}")
        first = rt.collect_local_roster()
        assert [a["name"] for a in first["agents"]] == ["LiveOnly"]
        assert first["agents"][0]["presence_observed"] is True
        assert first["agents"][0]["agent_role_task"] is True
        assert first["roster_observed"] is True and first["roster_stale"] is False

        monkeypatch.setattr(rt, "_DASHBOARD_ROSTER_TTL", 0.0)
        monkeypatch.setenv("AGENTSTACK_DASHBOARD_URL", f"http://127.0.0.1:{_unused_port()}")
        second = rt.collect_local_roster()
        assert [a["name"] for a in second["agents"]] == ["LiveOnly"]
        assert second["agents"][0]["presence_observed"] is True
        assert second["roster_observed"] is True and second["roster_stale"] is True
    finally:
        mock_dash.shutdown(); mock_dash.server_close()


@pytest.mark.parametrize("instance_id", ["ab" * 16, "12345678-9abc-4def-8123-456789abcdef"])
def test_dashboard_peer_snapshot_retains_last_live_roster_on_unobserved_poll(instance_id: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    local_db = tmp_path / "local.sqlite3"
    _seed_db(local_db, [(7, "LocalLead", "codex", "gpt-5", "2026-12-07T00:00:00Z", None)])
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", None)
    monkeypatch.setattr(server, "DB_PATH", str(local_db))
    monkeypatch.setattr(server, "build_agents", lambda *a, **kw: [
        {"mail_agent_id": 7, "name": "LocalLead", "category": "agent", "program": "codex", "provider": "openai",
         "model": "gpt-5", "running": True, "act_state": "work"},
    ])
    server.invalidate_display_reuse()
    server._PEER_SNAPSHOT_CACHE.clear()
    server._PEER_LAST_LIVE_ROSTER.clear()

    cl, cr = (generate_self_signed_ip_cert(tmp_path / f"{n}.crt", tmp_path / f"{n}.key", bind_ip="127.0.0.1") for n in ("loc", "rem"))
    remote_state: dict[str, Any] = {
        "payload": {
            "machine_label": "node-peer",
            "mail_instance_id": instance_id,
            "observed_at": 1765000000,
            "roster_observed": True,
            "roster_stale": False,
            "agents": [
                {"id": "99", "name": "RemoteCoder", "mail_instance_id": "ef" * 16, "category": "agent", "program": "claude-code", "provider": "anthropic",
                 "model": "claude-sonnet", "running": True, "act_state": "work", "presence_observed": True},
            ],
            "peer_edges": [],
        }
    }
    remote_srv = PeerMailHttpsServer(
        bind_ip="127.0.0.1", port=0, cert_path=cr["cert_path"], key_path=cr["key_path"],
        peers=[PeerEndpoint("node-local", f"https://127.0.0.1:{_unused_port()}", cl["cert_path"], cl["cert_sha256"])],
        on_deliver=lambda _p, _b: (200, {"ok": True}),
        on_agents=lambda _p: (200, remote_state["payload"]),
    )
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    url = f"http://127.0.0.1:{httpd.server_port}/api/peer-snapshot"
    try:
        with remote_srv:
            cfg_path = tmp_path / "peer-mail.json"
            cfg_path.write_text(json.dumps({
                "enabled": True, "self_label": "node-local", "bind_ip": "127.0.0.1", "https_port": _unused_port(),
                "tls_cert_path": cl["cert_path"], "tls_key_path": cl["key_path"],
                "peers": {
                    "node-peer": {"base_url": f"https://127.0.0.1:{remote_srv.bound_port}", "ca_cert_path": cr["cert_path"]},
                },
            }), encoding="utf-8")
            monkeypatch.setenv("AGENTSTACK_MAIL_PEER_CONFIG", str(cfg_path))

            snap1 = json.loads(opener.open(url, timeout=10.0).read())
            m1 = {m["peer_id"]: m for m in snap1["machines"]}["node-peer"]
            a1 = {a["name"]: a for a in snap1["agents"]}
            assert m1["connection"]["state"] == "connected" and m1["connection"]["directory_stale"] is False
            assert "RemoteCoder" in a1 and a1["RemoteCoder"]["directory_stale"] is False

            assert m1["id"] == "peer-node-peer" and m1["mail_instance_id"] == instance_id
            agent = a1["RemoteCoder"]
            assert agent["machine_id"] == m1["id"]
            assert agent["mail_instance_id"] == agent["party"]["mail_instance_id"] == instance_id
            assert agent["party_key"] == f"v1:{instance_id}:99"
            cached = server._peer_snapshot_payload()
            assert next(m for m in cached["machines"] if not m["isLocal"])["mail_instance_id"] == instance_id
            with monkeypatch.context() as scope:
                scope.setattr(server, "_roster_scope", lambda: {"mail_instance_id": instance_id})
                collision = server._peer_snapshot_payload()
                machines = {m["peer_id"]: m for m in collision["machines"]}
                assert machines["node-local"]["id"] == "peer-node-local"
                assert machines["node-local"]["mail_instance_id"] == instance_id
                assert machines["node-peer"]["mail_instance_id"] == "peer-node-peer"
                identities = {a["name"]: a["mail_instance_id"] for a in collision["agents"]}
                assert identities["LocalLead"] == instance_id
                assert identities["RemoteCoder"] == "peer-node-peer"

            # Subsequent poll where remote peer's dashboard was unavailable on cold start
            server._PEER_SNAPSHOT_CACHE.clear()
            remote_state["payload"] = {
                "machine_label": "node-peer",
                "observed_at": 1765000010,
                "roster_observed": False,
                "roster_stale": True,
                "agents": [],
                "peer_edges": [],
            }
            snap2 = json.loads(opener.open(url, timeout=10.0).read())
            m2 = {m["peer_id"]: m for m in snap2["machines"]}["node-peer"]
            a2 = {a["name"]: a for a in snap2["agents"]}
            assert m2["connection"]["state"] == "connected" and m2["connection"]["directory_stale"] is True
            assert m2["mail_instance_id"] == "peer-node-peer"
            assert "RemoteCoder" in a2 and a2["RemoteCoder"]["directory_stale"] is True

            # Subsequent poll with roster_stale=True and empty agents also retains last live roster
            server._PEER_SNAPSHOT_CACHE.clear()
            remote_state["payload"] = {
                "machine_label": "node-peer",
                "observed_at": 1765000020,
                "roster_observed": True,
                "roster_stale": True,
                "agents": [],
                "peer_edges": [],
            }
            snap3 = json.loads(opener.open(url, timeout=10.0).read())
            m3 = {m["peer_id"]: m for m in snap3["machines"]}["node-peer"]
            a3 = {a["name"]: a for a in snap3["agents"]}
            assert m3["connection"]["directory_stale"] is True
            assert "RemoteCoder" in a3 and a3["RemoteCoder"]["directory_stale"] is True

            # Once remote recovers with fresh live roster, directory_stale clears and updates
            server._PEER_SNAPSHOT_CACHE.clear()
            remote_state["payload"] = {
                "machine_label": "node-peer",
                "observed_at": 1765000030,
                "roster_observed": True,
                "roster_stale": False,
                "agents": [
                    {"id": "100", "name": "RemoteFresh", "category": "agent", "program": "codex", "provider": "openai",
                     "model": "gpt-5", "running": True, "act_state": "wait", "presence_observed": True},
                ],
                "peer_edges": [],
            }
            snap4 = json.loads(opener.open(url, timeout=10.0).read())
            m4 = {m["peer_id"]: m for m in snap4["machines"]}["node-peer"]
            a4 = {a["name"]: a for a in snap4["agents"]}
            assert m4["connection"]["directory_stale"] is False
            assert "RemoteFresh" in a4 and "RemoteCoder" not in a4 and a4["RemoteFresh"]["directory_stale"] is False
    finally:
        httpd.shutdown(); httpd.server_close()


def test_collect_local_intra_edges_pair_coverage_filtering_and_no_bodies(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_path = tmp_path / "intra.sqlite3"
    agents = [
        (1, "Alpha", "codex", "gpt-5", "2026-12-07T00:00:00Z", None),
        (2, "Beta", "claude-code", "claude-sonnet", "2026-12-07T00:00:00Z", None),
        (3, "Gamma", "codex", "gpt-5", "2026-12-07T00:00:00Z", None),
        (4, "Delta", "antigravity", "gemini", "2026-12-07T00:00:00Z", None),
        (5, "RetiredAgent", "codex", "gpt-5", "2026-12-07T00:00:00Z", "2026-12-06T00:00:00Z"),
        (6, "ShadowPeer", "peer-mail", "none", "2026-12-07T00:00:00Z", None),
        (7, "Remote@host-b", "peer-mail", "none", "2026-12-07T00:00:00Z", None),
        (8, "OfflineLocal", "codex", "gpt-5", "2026-12-07T00:00:00Z", None),
    ]
    msgs: list[tuple[Any, ...]] = [
        # Older distinct pair Gamma -> Delta (must NOT be crowded out by chatty Alpha -> Beta)
        (1, 3, 4, "Quiet pair topic", "CONFIDENTIAL_BODY_1", "2026-12-07T00:01:00Z"),
        # Self-loop Alpha -> Alpha (excluded)
        (2, 1, 1, "Self note", "SELF_BODY", "2026-12-07T00:02:00Z"),
        # To retired agent (excluded)
        (3, 1, 5, "To retired", "RETIRED_BODY", "2026-12-07T00:03:00Z"),
        # From peer-mail program (excluded)
        (4, 6, 1, "From shadow", "SHADOW_BODY", "2026-12-07T00:04:00Z"),
        # From @ name (excluded)
        (5, 7, 1, "From remote", "REMOTE_BODY", "2026-12-07T00:05:00Z"),
        # To non-live agent not in live_agent_names (excluded)
        (6, 1, 8, "To offline", "OFFLINE_BODY", "2026-12-07T00:06:00Z"),
    ]
    # Chatty pair Alpha -> Beta sends 25 newer messages
    for idx in range(25):
        mid = 100 + idx
        msgs.append((mid, 1, 2, f"Chatty {idx}", f"SECRET_CHATTY_{idx}", f"2026-12-07T01:{idx:02d}:00Z"))
    _seed_db(db_path, agents, msgs)

    live_names = {"Alpha", "Beta", "Gamma", "Delta", "ShadowPeer", "Remote@host-b", "RetiredAgent"}
    edges = collect_local_intra_edges(db_path, "host-a", live_names, limit=5)
    assert len(edges) == 5
    pairs = {(e["from_name"], e["to_name"]) for e in edges}
    assert ("Gamma", "Delta") in pairs
    assert ("Alpha", "Beta") in pairs
    for edge in edges:
        assert set(edge) == {"id", "from_name", "from_machine", "to_name", "subject", "created_ts"}
        assert edge["from_machine"] == "host-a"
        assert "CONFIDENTIAL_BODY" not in json.dumps(edge)
        assert "SECRET_CHATTY" not in json.dumps(edge)

    # collect_local_roster includes local_edges when live, and [] when cold/unobserved
    ca, cb = (generate_self_signed_ip_cert(tmp_path / f"{n}.crt", tmp_path / f"{n}.key", bind_ip="127.0.0.1") for n in ("a", "b"))
    cfg = PeerMailConfig(
        enabled=True, self_label="host-a", bind_ip="127.0.0.1", https_port=0,
        tls_cert_path=Path(ca["cert_path"]), tls_key_path=Path(ca["key_path"]),
        peers={"host-b": PeerEndpoint("host-b", f"https://127.0.0.1:{_unused_port()}", cb["cert_path"], cb["cert_sha256"])},
    )
    rt = PeerMailRuntime(cfg, db_path=db_path)
    monkeypatch.setattr(rt, "_DASHBOARD_ROSTER_TIMEOUT", 0.2)
    monkeypatch.setenv("AGENTSTACK_DASHBOARD_URL", f"http://127.0.0.1:{_unused_port()}")
    cold = rt.collect_local_roster()
    assert cold["roster_observed"] is False
    assert cold["local_edges"] == []

    mock_dash = _mock_http({"agents": [
        {"mail_agent_id": 1, "name": "Alpha", "program": "codex", "running": True, "act_state": "work"},
        {"mail_agent_id": 2, "name": "Beta", "program": "claude-code", "running": True, "act_state": "wait"},
        {"mail_agent_id": 3, "name": "Gamma", "program": "codex", "running": True, "act_state": "work"},
        {"mail_agent_id": 4, "name": "Delta", "program": "antigravity", "running": True, "act_state": "wait"},
    ]})
    try:
        monkeypatch.setenv("AGENTSTACK_DASHBOARD_URL", f"http://127.0.0.1:{mock_dash.server_port}")
        rt._roster_cache = None
        live = rt.collect_local_roster()
        assert live["roster_observed"] is True
        live_pairs = {(e["from_name"], e["to_name"]) for e in live["local_edges"]}
        assert ("Gamma", "Delta") in live_pairs and ("Alpha", "Beta") in live_pairs
        assert "CONFIDENTIAL_BODY" not in json.dumps(live)
    finally:
        mock_dash.shutdown(); mock_dash.server_close()


def test_dashboard_peer_snapshot_remote_local_edges_anti_spoof_dedup_and_retention(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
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

    cl, cr = (generate_self_signed_ip_cert(tmp_path / f"{n}.crt", tmp_path / f"{n}.key", bind_ip="127.0.0.1") for n in ("loc", "rem"))
    remote_state: dict[str, Any] = {
        "mode": "live",
        "payload": {
            "machine_label": "host-b",
            "observed_at": 1765000000,
            "machine_created_at": 1700000200,
            "roster_observed": True,
            "roster_stale": False,
            "agents": [
                {"id": "10", "name": "SoloOne", "category": "agent", "program": "codex", "running": True, "act_state": "work", "presence_observed": True},
                {"id": "11", "name": "SoloTwo", "category": "agent", "program": "claude-code", "running": True, "act_state": "wait", "presence_observed": True},
            ],
            "peer_edges": [
                {"id": 500, "from_name": "LocalLead", "from_machine": "host-a", "to_name": "SoloOne", "subject": "Cross task", "created_ts": 1796601800},
            ],
            "local_edges": [
                # Valid explicit from_machine matching host-b
                {"id": 601, "from_name": "SoloOne", "from_machine": "host-b", "to_name": "SoloTwo", "subject": "Intra explicit", "created_ts": 1796601810},
                # Duplicate of 601 (must deduplicate cleanly)
                {"id": 601, "from_name": "SoloOne", "from_machine": "host-b", "to_name": "SoloTwo", "subject": "Intra explicit", "created_ts": 1796601810},
                # Valid omitted from_machine (defaults to host-b)
                {"id": 602, "from_name": "SoloTwo", "to_name": "SoloOne", "subject": "Intra defaulted", "created_ts": 1796601820},
                # Spoofed foreign from_machine (MUST be rejected!)
                {"id": 603, "from_name": "LocalLead", "from_machine": "host-a", "to_name": "SoloTwo", "subject": "Spoofed cross", "created_ts": 1796601830},
                # Self-loop (MUST be rejected!)
                {"id": 604, "from_name": "SoloOne", "from_machine": "host-b", "to_name": "SoloOne", "subject": "Self loop", "created_ts": 1796601840},
            ],
        },
    }

    def _on_agents(_p: str) -> tuple[int, dict[str, Any]]:
        if remote_state["mode"] == "down":
            return 500, {"error": "down"}
        return 200, remote_state["payload"]

    remote_srv = PeerMailHttpsServer(
        bind_ip="127.0.0.1", port=0, cert_path=cr["cert_path"], key_path=cr["key_path"],
        peers=[PeerEndpoint("host-a", f"https://127.0.0.1:{_unused_port()}", cl["cert_path"], cl["cert_sha256"])],
        on_deliver=lambda _p, _b: (200, {"ok": True}),
        on_agents=_on_agents,
    )
    with remote_srv:
        cfg_path = tmp_path / "peer-mail.json"
        cfg_path.write_text(json.dumps({
            "enabled": True, "self_label": "host-a", "created_at": 1700000100,
            "bind_ip": "127.0.0.1", "https_port": _unused_port(),
            "tls_cert_path": cl["cert_path"], "tls_key_path": cl["key_path"],
            "peers": {"host-b": {"base_url": f"https://127.0.0.1:{remote_srv.bound_port}", "ca_cert_path": cr["cert_path"]}},
        }), encoding="utf-8")
        monkeypatch.setenv("AGENTSTACK_MAIL_PEER_CONFIG", str(cfg_path))
        for mod in ("agentstack_mail", "agentstack_mail.peer_mail", "agentstack_mail.peer_mail_https", "cryptography"):
            monkeypatch.setitem(sys.modules, mod, None)

        snap1 = server._peer_snapshot_payload()
        subjects1 = [m["subject"] for m in snap1["messages"]]
        assert sorted(subjects1) == ["Cross task", "Intra defaulted", "Intra explicit"]
        by_subj = {m["subject"]: m for m in snap1["messages"]}
        assert by_subj["Intra explicit"]["sender_party"]["party_key"] == "v1:peer-host-b:10"
        assert by_subj["Intra explicit"]["recipients"][0]["party_key"] == "v1:peer-host-b:11"
        assert by_subj["Intra defaulted"]["sender_party"]["party_key"] == "v1:peer-host-b:11"
        assert by_subj["Intra defaulted"]["recipients"][0]["party_key"] == "v1:peer-host-b:10"

        # When roster_observed: false, retained last-live local_edges keep SoloOne <-> SoloTwo linked
        server._PEER_SNAPSHOT_CACHE.clear()
        remote_state["payload"] = {
            "machine_label": "host-b",
            "observed_at": 1765000010,
            "machine_created_at": 1700000200,
            "roster_observed": False,
            "roster_stale": True,
            "agents": [],
            "peer_edges": [],
            "local_edges": [],
        }
        snap2 = server._peer_snapshot_payload()
        assert sorted(m["subject"] for m in snap2["messages"]) == ["Intra defaulted", "Intra explicit"]

        # When temporarily offline (degraded), retained last-live local_edges still remain
        server._PEER_SNAPSHOT_CACHE.clear()
        remote_state["mode"] = "down"
        snap3 = server._peer_snapshot_payload()
        m3 = {m["peer_id"]: m for m in snap3["machines"]}["host-b"]
        assert m3["connection"]["state"] == "degraded"
        assert sorted(m["subject"] for m in snap3["messages"]) == ["Intra defaulted", "Intra explicit"]


@pytest.mark.parametrize("fields", [
    {"mail_instance_id": "12345678-9ABC-4DEF-8123-456789ABCDEF"},
    {"mail_instance_id": "AB" * 16}, {"mail_instance_id": "a" * 31},
    {"mail_instance_id": "a" * 32 + "\n"}, {"mail_instance_id": 123},
    {"machine_label": "other"}, {"roster_stale": True}, {"roster_observed": False},
])
def test_roster_identity_requires_fresh_matching_peer(monkeypatch, fields):
    peer = {"label": "sample", "base_url": "https://sample.invalid", "cert_sha256": "a" * 64}
    payload = {"machine_label": peer["label"], "mail_instance_id": "ac" * 16,
               "roster_observed": True, "roster_stale": False, "agents": [], **fields}
    monkeypatch.setattr(server, "_PEER_SNAPSHOT_CACHE", {})
    monkeypatch.setattr(server, "_mtls_get_peer_agents", lambda *args: payload)
    result = server._fetch_peer_roster({}, peer, 1)
    assert result["state"] == "connected"
    assert result.get("mail_instance_id") is None


@contextlib.contextmanager
def _blackhole_tcp_server():
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(16)
    port = srv.getsockname()[1]
    stop = threading.Event()
    conns: list[socket.socket] = []
    accept_count = {"n": 0}

    def accept_loop() -> None:
        srv.settimeout(0.05)
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
                accept_count["n"] += 1
                conns.append(conn)
            except socket.timeout:
                continue
            except OSError:
                break

    thread = threading.Thread(target=accept_loop, daemon=True)
    thread.start()
    try:
        yield port, accept_count
    finally:
        stop.set()
        with contextlib.suppress(OSError):
            srv.close()
        thread.join(timeout=2)
        for c in conns:
            with contextlib.suppress(OSError):
                c.close()


def test_peer_snapshot_blackhole_peer_fast_timeout_cooldown_and_isolation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    local_db = tmp_path / "local.sqlite3"
    _seed_db(local_db, [(1, "LocalLead", "codex", "gpt-5", "2026-12-18T00:00:00Z", None)])
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", None)
    monkeypatch.setattr(server, "DB_PATH", str(local_db))
    monkeypatch.setattr(server, "build_agents", lambda *a, **kw: [
        {"mail_agent_id": 1, "name": "LocalLead", "category": "agent", "program": "codex", "running": True, "act_state": "work"}
    ])
    server.invalidate_display_reuse()
    server._PEER_SNAPSHOT_CACHE.clear()
    server._PEER_LAST_LIVE_ROSTER.clear()

    cl, ca, cs = (generate_self_signed_ip_cert(tmp_path / f"{n}.crt", tmp_path / f"{n}.key", bind_ip="127.0.0.1") for n in ("loc", "awake", "sleep"))
    awake_srv = PeerMailHttpsServer(
        bind_ip="127.0.0.1", port=0, cert_path=ca["cert_path"], key_path=ca["key_path"],
        peers=[PeerEndpoint("node-local", f"https://127.0.0.1:{_unused_port()}", cl["cert_path"], cl["cert_sha256"])],
        on_deliver=lambda _p, _b: (200, {"ok": True}),
        on_agents=lambda _p: (200, {
            "machine_label": "peer-awake",
            "observed_at": 1765000000,
            "roster_observed": True,
            "roster_stale": False,
            "agents": [{"id": "10", "name": "AwakeWorker", "category": "agent", "program": "claude-code", "running": True, "act_state": "work", "presence_observed": True}],
            "peer_edges": [],
        }),
    )
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    url = f"http://127.0.0.1:{httpd.server_port}/api/peer-snapshot"
    try:
        with awake_srv, _blackhole_tcp_server() as (sleep_port, accept_count):
            cfg_path = tmp_path / "peer-mail.json"
            cfg_path.write_text(json.dumps({
                "enabled": True, "self_label": "node-local", "bind_ip": "127.0.0.1", "https_port": _unused_port(),
                "tls_cert_path": cl["cert_path"], "tls_key_path": cl["key_path"],
                "peers": {
                    "peer-awake": {"base_url": f"https://127.0.0.1:{awake_srv.bound_port}", "ca_cert_path": ca["cert_path"]},
                    "peer-sleep": {"base_url": f"https://127.0.0.1:{sleep_port}", "ca_cert_path": cs["cert_path"], "cert_sha256": cs["cert_sha256"]},
                },
            }), encoding="utf-8")
            monkeypatch.setenv("AGENTSTACK_MAIL_PEER_CONFIG", str(cfg_path))
            for mod in ("agentstack_mail", "agentstack_mail.peer_mail", "agentstack_mail.peer_mail_https", "cryptography"):
                monkeypatch.setitem(sys.modules, mod, None)

            t0 = time.monotonic()
            snap1 = json.loads(opener.open(url, timeout=5.0).read())
            dt1 = time.monotonic() - t0
            assert dt1 < 3.0
            assert accept_count["n"] == 1
            by_m1 = {m["peer_id"]: m for m in snap1["machines"]}
            assert by_m1["peer-awake"]["connection"]["state"] == "connected"
            assert by_m1["peer-awake"]["connection"]["stale"] is False
            assert by_m1["peer-sleep"]["connection"]["state"] == "offline"
            assert type(by_m1["peer-sleep"]["connection"]["offline_since"]) is int
            assert type(by_m1["peer-sleep"]["connection"]["next_retry_at"]) is int
            assert by_m1["peer-sleep"]["connection"]["last_seen_ts"] is None
            assert {a["name"] for a in snap1["agents"]} == {"LocalLead", "AwakeWorker"}

            # Second call within cooldown must not reconnect to the blackhole socket
            snap2 = json.loads(opener.open(url, timeout=5.0).read())
            assert accept_count["n"] == 1
            assert {a["name"] for a in snap2["agents"]} == {"LocalLead", "AwakeWorker"}
    finally:
        httpd.shutdown()
        httpd.server_close()


@pytest.mark.parametrize("failure", [TimeoutError(), ConnectionRefusedError(), ssl.SSLError(),
                                     server._PeerSnapshotError(403, "denied")])
def test_only_timeouts_reuse_recent_display_roster(monkeypatch, tmp_path, failure):
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(server, "_PEER_SNAPSHOT_CACHE", {})
    monkeypatch.setattr(server, "_PEER_LAST_LIVE_ROSTER", {})
    peer = {"label": "fixture", "base_url": "https://fixture.invalid", "cert_sha256": "a" * 64}
    calls = []
    now = [100.]
    monkeypatch.setattr(server.time, "monotonic", lambda: now[0])

    def fetch(*args):
        calls.append(now[0])
        if len(calls) > 1:
            raise failure
        return dict(machine_label="fixture", agents=[dict(name="Worker", running=True)],
                    roster_observed=True, roster_stale=False, mail_instance_id="ab" * 16)

    monkeypatch.setattr(server, "_mtls_get_peer_agents", fetch)
    first = server._fetch_peer_roster({}, peer)
    now[0] = 104.
    result = server._fetch_peer_roster({}, peer)
    if not isinstance(failure, TimeoutError):
        assert result["state"] == "degraded" and result["stale"]
        assert result["auth"] == ("verified" if isinstance(failure, ConnectionRefusedError) else "failed")
        return
    assert result == first
    for instant in (106.9, 107., 109.9):
        now[0] = instant
        assert server._fetch_peer_roster({}, peer) == first
    assert calls == [100., 104., 107.]
    assert server._deadline_fallback_roster({}, peer) == first
    now[0] = 110.
    assert server._deadline_fallback_roster({}, peer)["state"] == "degraded"
    assert server._fetch_peer_roster({}, peer)["stale"]
    assert calls[-1] == 110.


@pytest.fixture
def slow_peer(monkeypatch, tmp_path):
    """A peer whose replies take `delay` seconds on a false clock. The page asks every three
    seconds, also while a reply is awaited, through the same entrance."""
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(server, "_PEER_SNAPSHOT_CACHE", {})
    monkeypatch.setattr(server, "_PEER_LAST_LIVE_ROSTER", {})
    monkeypatch.setattr(server, "_PEER_SNAPSHOT_TIMEOUT", .01)  # What a second viewer waits, in real time.
    peer = {"label": "fixture", "base_url": "https://fixture.invalid", "cert_sha256": "a" * 64}
    env = SimpleNamespace(now=99, delay=0, asleep=False, seen=[], asked=[], peer=peer)
    monkeypatch.setattr(server.time, "monotonic", lambda: env.now)

    def page():
        result = server._fetch_peer_roster({}, peer)
        env.seen.append((env.now, result))
        return result

    def wait(seconds):
        for _ in range(seconds):
            env.now += 1
            if env.now % 3 == 0:
                page()

    def fetch(_cfg, _peer, timeout, answering):
        env.asked.append(env.now)
        if env.asleep:
            wait(2)
            raise TimeoutError
        answering()
        wait(min(env.delay, 8))
        if env.delay > 8:
            raise TimeoutError
        return dict(machine_label="fixture", agents=[dict(name="Worker", running=True)],
                    roster_observed=True, roster_stale=False, mail_instance_id="ab" * 16)

    monkeypatch.setattr(server, "_mtls_get_peer_agents", fetch)
    env.page, env.wait = page, wait
    page()
    env.asked.clear()
    env.seen.clear()
    return env


@pytest.mark.parametrize("delay", [2, 5])
def test_a_busy_peer_stays_connected_and_current(slow_peer, delay):
    slow_peer.delay = delay
    slow_peer.wait(120)
    assert {(r["state"], r["auth"], r["directory_stale"], len(r["agents"])) for _, r in slow_peer.seen} == {
        ("connected", "verified", False, 1)}
    assert min(b - a for a, b in zip(slow_peer.asked, slow_peer.asked[1:])) >= delay + server._PEER_SNAPSHOT_TTL


@pytest.mark.parametrize("age, stale_source", [(10, False), (44, False), (45, False), (12, True)])
def test_busy_counts_do_not_restore_recipient_identity(slow_peer, monkeypatch, age, stale_source):
    peer = slow_peer.peer
    cached = next(iter(server._PEER_SNAPSHOT_CACHE.values()))
    cached.update(directory_stale=stale_source, agents=[
        dict(name="Worker", running=True, act_state="work"), dict(name="Idle", running=True, act_state="wait"),
        dict(name="Review", running=True, act_state="question"), dict(name="Worker", running=True, act_state="work"),
        dict(name="Shown", running=True, act_state="wait", act_disp="work")])
    result = server._build_busy_roster(peer, cached, slow_peer.now + age)
    assert result["mail_instance_id"] is None
    monkeypatch.setattr(server, "_load_peer_snapshot_config", lambda: dict(
        self_label="local", peers={"fixture": peer}, config_path="fixture"))
    monkeypatch.setattr(server, "_fetch_peer_roster", lambda *_: result)
    monkeypatch.setattr(server, "_roster_scope", lambda: {})
    monkeypatch.setattr(server, "_roster_response_body", lambda *_: b'{}')
    monkeypatch.setattr(server, "DB_PATH", None)
    monkeypatch.setattr(server, "_resolve_mail_db", lambda: None)
    snap = server._peer_snapshot_payload()
    conn = snap["machines"][1]["connection"]
    assert conn["directory_stale"] and all(not a["running"] and not a["presence_observed"] for a in snap["agents"])
    assert len(snap["agents"]) == 4 and all(a["act_state"] == "unknown" for a in snap["agents"])
    totals = {"working": 2, "waiting": 2, "need": 1}
    assert conn.get("last_counts") == (totals if age < 45 and not stale_source else None)


def test_a_peer_without_replies_is_asked_rarely_and_not_connected_for_ever(slow_peer):
    start = slow_peer.now
    slow_peer.delay = 10
    slow_peer.wait(120)
    assert len(slow_peer.asked) <= 5  # It was four when every late reply counted as a lost peer.
    for at, result in slow_peer.seen:
        age = at - start
        assert result["directory_stale"] == (age >= server._PEER_TIMEOUT_GRACE)  # Too old to choose a recipient.
        assert (result["mail_instance_id"] is None if "mail_instance_id" in result else True) == result["directory_stale"]
        if age < server._PEER_BUSY_LIMIT:
            assert result["state"] == "connected"
        if age > server._PEER_BUSY_LIMIT + 8 + server._PEER_FAILURE_COOLDOWN_BASE:
            assert result["state"] == "degraded"


def test_a_peer_that_replies_again_is_back_with_the_next_request(slow_peer):
    slow_peer.delay = 10
    slow_peer.wait(12)
    assert len(slow_peer.asked) == 1
    slow_peer.delay = 0
    slow_peer.wait(int(server._PEER_FAILURE_COOLDOWN_BASE) + 3)
    assert slow_peer.asked[1] - slow_peer.asked[0] >= 8 + server._PEER_FAILURE_COOLDOWN_BASE
    last = slow_peer.seen[-1][1]
    assert last["state"] == "connected" and not last["stale"] and last["mail_instance_id"] == "ab" * 16


def test_busy_ends_with_the_request_that_saw_it(slow_peer):
    slow_peer.delay = 10
    slow_peer.wait(12)
    slow_peer.now += server._PEER_FAILURE_COOLDOWN_BASE
    # Nothing is being asked now, so nothing says that the peer is there.
    assert server._deadline_fallback_roster({}, slow_peer.peer)["state"] == "degraded"


@pytest.mark.parametrize("busy_first", [False, True])
def test_a_peer_that_is_gone_is_told_soon(slow_peer, busy_first):
    if busy_first:
        slow_peer.delay = 5
        slow_peer.wait(30)
    slow_peer.asleep = True
    slow_peer.wait(int(server._PEER_TIMEOUT_GRACE) + 9)
    last = slow_peer.seen[-1][1]
    assert last["state"] == "degraded" and last["retry_at"] and last["directory_stale"]


def test_only_the_reply_of_a_connected_peer_gets_the_longer_time(tmp_path, monkeypatch):
    cl, cp = (generate_self_signed_ip_cert(tmp_path / f"{n}.crt", tmp_path / f"{n}.key", bind_ip="127.0.0.1") for n in ("loc", "peer"))
    late = PeerMailHttpsServer(
        bind_ip="127.0.0.1", port=0, cert_path=cp["cert_path"], key_path=cp["key_path"],
        peers=[PeerEndpoint("node-local", "https://127.0.0.1:1", cl["cert_path"], cl["cert_sha256"])],
        on_deliver=lambda _p, _b: (200, {}), on_agents=lambda _p: (time.sleep(1.3), (200, {"agents": []}))[1])
    cfg = {"tls_cert_path": cl["cert_path"], "tls_key_path": cl["key_path"]}
    peer = {"label": "p", "ca_cert_path": cp["cert_path"], "cert_sha256": cp["cert_sha256"]}
    told = []
    with late, _blackhole_tcp_server() as (dead_port, _count):
        peer["base_url"] = f"https://127.0.0.1:{late.bound_port}"
        with pytest.raises(TimeoutError):
            server._mtls_get_peer_json(cfg, peer, 1.0, "/v1/agents")
        assert server._mtls_get_peer_agents(cfg, peer, 1.0, lambda: told.append(1))["agents"] == [] and told == [1]
        # Something else may accept the connection for a computer that sleeps. That is not an answer.
        with pytest.raises(TimeoutError):
            server._mtls_get_peer_agents(cfg, {**peer, "base_url": f"https://127.0.0.1:{dead_port}"}, .3, lambda: told.append(2))
        assert told == [1]


def test_peer_snapshot_stale_retention_backoff_recovery_and_singleflight(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path / "runtime"))
    monkeypatch.setattr(server, "_PEER_SNAPSHOT_CACHE", {})
    monkeypatch.setattr(server, "_PEER_LAST_LIVE_ROSTER", {})
    peer = {"label": "sleepy", "base_url": "https://sleepy.invalid:8765", "cert_sha256": "b" * 64}
    state: dict[str, Any] = {"down": False, "calls": 0, "delay": 0.0}

    def fake_get(_cfg, _peer, timeout, _answering):
        assert timeout == server._PEER_SNAPSHOT_TIMEOUT
        state["calls"] += 1
        if state["delay"] > 0:
            time.sleep(state["delay"])
        if state["down"]:
            raise TimeoutError("sleeping")
        return {
            "machine_label": "sleepy",
            "mail_instance_id": "cd" * 16,
            "roster_observed": True,
            "roster_stale": False,
            "agents": [{"id": "42", "name": "SleepWorker", "category": "agent", "program": "codex",
                        "running": True, "act_state": "work", "presence_observed": True}],
            "peer_edges": [],
        }

    monkeypatch.setattr(server, "_mtls_get_peer_agents", fake_get)

    # 1. Initial live observation
    res_live = server._fetch_peer_roster({}, peer, 1000)
    assert res_live["state"] == "connected"
    assert res_live["stale"] is False
    assert res_live["offline_since"] is None
    assert res_live["mail_instance_id"] == "cd" * 16
    assert state["calls"] == 1

    # 2. A sleeping peer beyond the timeout grace enters normal backoff.
    cache_key = server._peer_cache_key({}, peer)
    server._PEER_SNAPSHOT_CACHE[cache_key]["fetched_at"] -= server._PEER_TIMEOUT_GRACE
    state["down"] = True
    res_deg = server._fetch_peer_roster({}, peer, 1010)
    assert state["calls"] == 2
    assert res_deg["state"] == "degraded"
    assert res_deg["directory_stale"] is True
    assert res_deg["stale"] is True
    assert res_deg["offline_since"] == 1010
    assert res_deg["retry_at"] == 1010 + int(server._PEER_FAILURE_COOLDOWN_BASE)
    assert res_deg.get("mail_instance_id") is None

    # Formatted agent must not claim running=True or presence_observed=True when stale
    machine_obj = {
        "id": "peer-sleepy", "mail_instance_id": "peer-sleepy", "peer_id": "sleepy",
        "name": "sleepy", "slug": "sleepy", "glyph": "▲", "glyph_id": "triangle",
        "emoji": None, "color": "#68b6d6", "tone_token": "peer-a", "pattern_id": "dashed",
        "connection": {"last_seen_ts": res_deg["synced_at"], "offline_since": res_deg["offline_since"]},
    }
    fmt = server._format_peer_snapshot_agent(res_deg["agents"][0], machine_obj, is_local=False, directory_stale=True)
    assert fmt["running"] is False
    assert fmt["act_state"] == "unknown"
    assert fmt["presence_observed"] is False
    assert fmt["directory_stale"] is True
    assert fmt["stale"] is True
    assert fmt["last_seen_ts"] == res_deg["synced_at"]
    assert fmt["offline_since"] == 1010

    # 3. Subsequent call within cooldown must NOT hit _mtls_get_peer_agents
    res_cool = server._fetch_peer_roster({}, peer, 1012)
    assert state["calls"] == 2
    assert res_cool["state"] == "degraded"
    assert res_cool["offline_since"] == 1010

    # 4. Cooldown expires while still sleeping -> exponential backoff & preserves offline_since
    server._PEER_SNAPSHOT_CACHE[cache_key]["cooldown_until"] = time.monotonic() - 1.0
    res_back2 = server._fetch_peer_roster({}, peer, 1030)
    assert state["calls"] == 3
    assert res_back2["offline_since"] == 1010
    assert res_back2["retry_at"] == 1030 + int(server._PEER_FAILURE_COOLDOWN_BASE * 2)

    # 5. Cooldown expires after peer wakes up -> automatic recovery
    state["down"] = False
    server._PEER_SNAPSHOT_CACHE[cache_key]["cooldown_until"] = time.monotonic() - 1.0
    res_rec = server._fetch_peer_roster({}, peer, 1070)
    assert state["calls"] == 4
    assert res_rec["state"] == "connected"
    assert res_rec["stale"] is False
    assert res_rec["offline_since"] is None
    assert res_rec["mail_instance_id"] == "cd" * 16

    # 6. Single-flight coalesces concurrent cold fetches
    server._PEER_SNAPSHOT_CACHE.clear()
    state["calls"] = 0
    state["delay"] = 0.15
    with server.ThreadPoolExecutor(max_workers=3) as pool:
        futs = [pool.submit(server._fetch_peer_roster, {}, peer, 1080) for _ in range(3)]
        outs = [f.result(timeout=3.0) for f in futs]
    assert state["calls"] == 1
    assert all(o["state"] == "connected" and o["agents"][0]["name"] == "SleepWorker" for o in outs)
    assert outs[0]["agents"] is not outs[1]["agents"]


def test_peer_operation_timeout_remains_separate_from_snapshot_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    seen_timeouts: list[float] = []
    monkeypatch.setattr(server, "_load_peer_snapshot_config", lambda: {"peers": {"node-b": {"label": "node-b"}}})

    def fake_json(_cfg, _peer, timeout, path, _answering=None):
        seen_timeouts.append(timeout)
        if path == "/v1/agents":
            return {"machine_label": "node-b", "roster_observed": True, "roster_stale": False,
                    "agents": [{"name": "Lead", "id": "7"}]}
        return {"name": "Lead", "id": 7}

    monkeypatch.setattr(server, "_mtls_get_peer_json", fake_json)
    parent, err = server._resolve_peer_spawn_parent("Lead", "node-b")
    assert err is None and parent == ("Lead@node-b", 7)
    assert seen_timeouts == [server._PEER_OPERATION_TIMEOUT, server._PEER_OPERATION_TIMEOUT]
    assert server._PEER_OPERATION_TIMEOUT > server._PEER_SNAPSHOT_TIMEOUT


def test_prune_peer_cache_bounds_memory() -> None:
    cache: dict[str, int] = {}
    for i in range(server._PEER_CACHE_MAX_ENTRIES + 20):
        cache[f"k{i}"] = i
    server._prune_peer_cache(cache)
    assert len(cache) == server._PEER_CACHE_MAX_ENTRIES
    assert "k0" not in cache and f"k{server._PEER_CACHE_MAX_ENTRIES + 19}" in cache


def test_mtls_get_peer_json_enforces_deadline_across_will_close_and_rejects_short_eof(
    tmp_path: Path,
) -> None:
    cl, cp = (generate_self_signed_ip_cert(tmp_path / f"{n}.crt", tmp_path / f"{n}.key", bind_ip="127.0.0.1") for n in ("loc", "peer"))
    srv_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    srv_ctx.load_cert_chain(certfile=cp["cert_path"], keyfile=cp["key_path"])
    srv_ctx.load_verify_locations(cafile=cl["cert_path"])
    srv_ctx.verify_mode = ssl.CERT_REQUIRED

    mode: dict[str, str] = {"kind": "split_headers"}
    stop = threading.Event()
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(8)
    port = listener.getsockname()[1]

    def serve() -> None:
        listener.settimeout(0.05)
        while not stop.is_set():
            try:
                raw_sock, _ = listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                with srv_ctx.wrap_socket(raw_sock, server_side=True) as tls:
                    tls.settimeout(1.0)
                    with contextlib.suppress(OSError, TimeoutError):
                        tls.recv(4096)
                    kind = mode["kind"]
                    if kind == "split_headers":
                        tls.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n")
                        time.sleep(0.35)
                        with contextlib.suppress(OSError):
                            tls.sendall(b"Connection: close\r\nContent-Length: 2\r\n\r\n{}")
                    elif kind == "trickle_body":
                        tls.sendall(
                            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                            b"Connection: close\r\nContent-Length: 13\r\n\r\n{\"a\":"
                        )
                        for ch in (b"1", b",", b"\"b\"", b":", b"2", b"}"):
                            time.sleep(0.08)
                            with contextlib.suppress(OSError):
                                tls.sendall(ch)
                    elif kind == "short_eof":
                        # Valid JSON prefix, but shorter than declared Content-Length: 200
                        tls.sendall(
                            b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                            b"Connection: close\r\nContent-Length: 200\r\n\r\n{\"agents\":[]}"
                        )
            except OSError:
                pass

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    cfg = {"tls_cert_path": cl["cert_path"], "tls_key_path": cl["key_path"]}
    peer = {
        "label": "peer-slow",
        "base_url": f"https://127.0.0.1:{port}",
        "ca_cert_path": cp["cert_path"],
        "cert_sha256": cp["cert_sha256"],
    }
    try:
        mode["kind"] = "split_headers"
        t0 = time.monotonic()
        with pytest.raises((TimeoutError, OSError)):
            server._mtls_get_peer_json(cfg, peer, 0.25, "/v1/agents")
        assert time.monotonic() - t0 < 0.8

        mode["kind"] = "trickle_body"
        t0 = time.monotonic()
        with pytest.raises((TimeoutError, OSError)):
            server._mtls_get_peer_json(cfg, peer, 0.25, "/v1/agents")
        assert time.monotonic() - t0 < 0.8

        mode["kind"] = "short_eof"
        with pytest.raises((http.client.IncompleteRead, OSError)):
            server._mtls_get_peer_json(cfg, peer, 1.0, "/v1/agents")
    finally:
        stop.set()
        with contextlib.suppress(OSError):
            listener.close()
        thread.join(timeout=2)


def test_peer_snapshot_overall_deadline_caps_many_unresponsive_peers_and_invalidates_on_cert_change(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    local_db = tmp_path / "local.sqlite3"
    _seed_db(local_db, [(1, "LocalLead", "codex", "gpt-5", "2026-12-18T00:00:00Z", None)])
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", None)
    monkeypatch.setattr(server, "DB_PATH", str(local_db))
    monkeypatch.setattr(server, "build_agents", lambda *a, **kw: [
        {"mail_agent_id": 1, "name": "LocalLead", "category": "agent", "program": "codex", "running": True, "act_state": "work"}
    ])
    server.invalidate_display_reuse()
    server._PEER_SNAPSHOT_CACHE.clear()
    server._PEER_LAST_LIVE_ROSTER.clear()

    cl, ca, cs = (generate_self_signed_ip_cert(tmp_path / f"{n}.crt", tmp_path / f"{n}.key", bind_ip="127.0.0.1") for n in ("loc", "awake", "sleep"))
    cl_alt = generate_self_signed_ip_cert(tmp_path / "loc_alt.crt", tmp_path / "loc_alt.key", bind_ip="127.0.0.1")
    peers_cfg = {}
    for i in range(18):
        lbl = f"peer-sleep-{i:02d}"
        peers_cfg[lbl] = {"label": lbl, "base_url": f"https://sleep-{i}.invalid:1", "ca_cert_path": cs["cert_path"], "cert_sha256": cs["cert_sha256"]}
    # Place the healthy peer at the tail of sorted order (after 16+ unresponsive peers)
    peers_cfg["zzz-peer-awake"] = {"label": "zzz-peer-awake", "base_url": "https://awake.invalid:1", "ca_cert_path": ca["cert_path"], "cert_sha256": ca["cert_sha256"]}
    cfg = {
        "config_path": str(tmp_path / "peer-mail.json"),
        "self_label": "node-local",
        "tls_cert_path": cl["cert_path"],
        "tls_key_path": cl["key_path"],
        "raw_machine_style": None,
        "created_at": 1700000000,
        "peers": peers_cfg,
        "peer_colors": {},
    }
    monkeypatch.setattr(server, "_load_peer_snapshot_config", lambda: cfg)
    monkeypatch.setattr(server, "_PEER_SNAPSHOT_TIMEOUT", 0.5)
    monkeypatch.setattr(server, "_PEER_SNAPSHOT_OVERALL_TIMEOUT", 0.4)
    release = threading.Event()
    calls: list[str] = []
    submitted_futures: list[concurrent.futures.Future] = []
    real_executor_cls = server.ThreadPoolExecutor

    class RecordingExecutor(real_executor_cls):
        def submit(self, fn, /, *args, **kwargs):
            fut = super().submit(fn, *args, **kwargs)
            submitted_futures.append(fut)
            return fut

    monkeypatch.setattr(server, "ThreadPoolExecutor", RecordingExecutor)

    def fake_agents(_cfg, peer, timeout, _answering):
        calls.append(peer["label"])
        if peer["label"] == "zzz-peer-awake":
            return {
                "machine_label": "zzz-peer-awake",
                "roster_observed": True,
                "roster_stale": False,
                "agents": [{"id": "10", "name": "AwakeWorker", "category": "agent", "program": "codex", "running": True, "act_state": "work", "presence_observed": True}],
                "peer_edges": [],
            }
        release.wait(timeout=2.0)
        raise TimeoutError("slow sleep")

    monkeypatch.setattr(server, "_mtls_get_peer_agents", fake_agents)
    awake_key = server._peer_cache_key(cfg, peers_cfg["zzz-peer-awake"])
    try:
        # 1. Seed a fresh positive cache on zzz-peer-awake; a deadline cutoff must preserve it, not overwrite with negative cache
        snap_seed = server._fetch_peer_roster(cfg, peers_cfg["zzz-peer-awake"], None)
        assert snap_seed["state"] == "connected"
        assert not server._PEER_SNAPSHOT_CACHE[awake_key].get("failed")

        t0 = time.monotonic()
        snap_with_cache = server._peer_snapshot_payload()
        assert time.monotonic() - t0 < 1.0
        assert "AwakeWorker" in {a["name"] for a in snap_with_cache["agents"]}
        assert not server._PEER_SNAPSHOT_CACHE[awake_key].get("failed")

        # 2. With cold cache on zzz-peer-awake at the tail, deadline cutoff returns degraded/stale once WITHOUT negative caching
        server._PEER_SNAPSHOT_CACHE.pop(awake_key, None)
        t0 = time.monotonic()
        snap = server._peer_snapshot_payload()
        elapsed = time.monotonic() - t0
        assert elapsed < 1.0
        by_m = {m["peer_id"]: m for m in snap["machines"]}
        assert by_m["zzz-peer-awake"]["connection"]["state"] == "degraded"
        assert by_m["zzz-peer-awake"]["connection"]["stale"] is True
        assert awake_key not in server._PEER_SNAPSHOT_CACHE
        assert all(by_m[f"peer-sleep-{i:02d}"]["connection"]["state"] == "offline" for i in range(18))

        # Let sleeping peers finish and enter cooldown; zzz-peer-awake was never negative-cached so next call succeeds immediately
        release.set()
        pending_futs = [f for f in submitted_futures if not f.done()]
        if pending_futs:
            _, not_done_futs = concurrent.futures.wait(pending_futs, timeout=3.0)
            assert not not_done_futs
        assert all(f.done() for f in submitted_futures)
        assert awake_key not in server._PEER_SNAPSHOT_CACHE
        snap_recovered = server._peer_snapshot_payload()
        assert "AwakeWorker" in {a["name"] for a in snap_recovered["agents"]}
    finally:
        release.set()
        pending_futs = [f for f in submitted_futures if not f.done()]
        if pending_futs:
            concurrent.futures.wait(pending_futs, timeout=3.0)
        server._PEER_SNAPSHOT_CACHE.clear()
        server._PEER_LAST_LIVE_ROSTER.clear()

    # Updating local client cert invalidates failure cache even with identical peer pin
    probe_state = {"ok": False, "calls": 0}
    single_peer = peers_cfg["zzz-peer-awake"]

    def toggle_agents(cur_cfg, _peer, _timeout, _answering):
        probe_state["calls"] += 1
        if cur_cfg["tls_cert_path"] == cl["cert_path"]:
            raise PermissionError("old client cert rejected")
        return {
            "machine_label": "zzz-peer-awake", "roster_observed": True, "roster_stale": False,
            "agents": [], "peer_edges": [],
        }

    monkeypatch.setattr(server, "_mtls_get_peer_agents", toggle_agents)
    fail_res = server._fetch_peer_roster(cfg, single_peer)
    assert fail_res["state"] == "offline" and probe_state["calls"] == 1
    assert server._fetch_peer_roster(cfg, single_peer)["state"] == "offline"
    assert probe_state["calls"] == 1

    cfg_updated = {**cfg, "tls_cert_path": cl_alt["cert_path"], "tls_key_path": cl_alt["key_path"]}
    ok_res = server._fetch_peer_roster(cfg_updated, single_peer)
    assert ok_res["state"] == "connected" and probe_state["calls"] == 2


def test_single_peer_dns_stall_and_pre_tls_deadline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    local_db = tmp_path / "local.sqlite3"
    _seed_db(local_db, [(1, "LocalLead", "codex", "gpt-5", "2026-12-18T00:00:00Z", None)])
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", None)
    monkeypatch.setattr(server, "DB_PATH", str(local_db))
    monkeypatch.setattr(server, "build_agents", lambda *a, **kw: [
        {"mail_agent_id": 1, "name": "LocalLead", "category": "agent", "program": "codex", "running": True, "act_state": "work"}
    ])
    server.invalidate_display_reuse()
    server._PEER_SNAPSHOT_CACHE.clear()
    server._PEER_LAST_LIVE_ROSTER.clear()

    cl, cp = (generate_self_signed_ip_cert(tmp_path / f"{n}.crt", tmp_path / f"{n}.key", bind_ip="127.0.0.1") for n in ("loc", "peer"))
    cfg = {
        "config_path": str(tmp_path / "peer-mail.json"),
        "self_label": "node-local",
        "tls_cert_path": cl["cert_path"],
        "tls_key_path": cl["key_path"],
        "raw_machine_style": None,
        "created_at": 1700000000,
        "peers": {
            "peer-dns-stall": {
                "label": "peer-dns-stall",
                "base_url": "https://dns-stall.invalid:8765",
                "ca_cert_path": cp["cert_path"],
                "cert_sha256": cp["cert_sha256"],
            },
        },
        "peer_colors": {},
    }
    monkeypatch.setattr(server, "_load_peer_snapshot_config", lambda: cfg)
    monkeypatch.setattr(server, "_PEER_SNAPSHOT_TIMEOUT", 2.0)
    monkeypatch.setattr(server, "_PEER_SNAPSHOT_OVERALL_TIMEOUT", 0.35)

    dns_release = threading.Event()
    dns_futures: list[concurrent.futures.Future] = []
    real_executor_cls = server.ThreadPoolExecutor

    class RecordingDnsExecutor(real_executor_cls):
        def submit(self, fn, /, *args, **kwargs):
            fut = super().submit(fn, *args, **kwargs)
            dns_futures.append(fut)
            return fut

    monkeypatch.setattr(server, "ThreadPoolExecutor", RecordingDnsExecutor)

    def slow_getaddrinfo(*_args, **_kwargs):
        dns_release.wait(timeout=3.0)
        raise OSError("dns stalled")

    monkeypatch.setattr(server.socket, "getaddrinfo", slow_getaddrinfo)
    try:
        t0 = time.monotonic()
        snap = server._peer_snapshot_payload()
        elapsed = time.monotonic() - t0
        assert elapsed < 0.9
        by_m = {m["peer_id"]: m for m in snap["machines"]}
        assert by_m["peer-dns-stall"]["connection"]["state"] == "offline"
        assert [a["name"] for a in snap["agents"]] == ["LocalLead"]
        assert server._peer_cache_key(cfg, cfg["peers"]["peer-dns-stall"]) not in server._PEER_SNAPSHOT_CACHE
    finally:
        dns_release.set()
        pending_dns = [f for f in dns_futures if not f.done()]
        if pending_dns:
            concurrent.futures.wait(pending_dns, timeout=3.0)
        server._PEER_SNAPSHOT_CACHE.clear()
        server._PEER_LAST_LIVE_ROSTER.clear()

    # Deadline starts before TLS setup: slow load_cert_chain exhausts budget before connect()
    class SlowContext:
        minimum_version = None

        def load_cert_chain(self, **_kwargs):
            time.sleep(0.15)

    monkeypatch.setattr(server.ssl, "create_default_context", lambda **_kwargs: SlowContext())
    monkeypatch.setattr(
        server,
        "_DeadlineHTTPSConnection",
        lambda *_a, **_kw: pytest.fail("connect should not run after TLS setup exceeded deadline"),
    )
    with pytest.raises(TimeoutError):
        server._mtls_get_peer_json(cfg, cfg["peers"]["peer-dns-stall"], 0.1, "/v1/agents")
