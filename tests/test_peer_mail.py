"""Comprehensive test suite for generic all-agents mTLS Peer Mail."""

from __future__ import annotations

import json
import os
import re
import socket
import sqlite3
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from cryptography import x509
from cryptography.x509.oid import ExtendedKeyUsageOID

REPO_ROOT = Path(__file__).resolve().parents[1]
MAIL_SRC = REPO_ROOT / "packages" / "agentstack_mail" / "src"
CODEX_SRC = REPO_ROOT / "integrations" / "codex_app" / "src"
for _p in (str(MAIL_SRC), str(CODEX_SRC), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from agentstack_codex_app.agent_mail_client import AgentMailClient, HttpJsonRpcTransport
from agentstack_codex_app.delivery import DeliveryManager
from agentstack_codex_app.identity_store import IdentityStore, build_binding
from agentstack_codex_app.mcp_server import AgentStackProxy
from agentstack_codex_app.snapshot import SnapshotStore, runtime_record
from agentstack_codex_app.wake import WakeCoordinator, WakePolicy
from agentstack_mail import cli as mail_cli
from agentstack_mail import peer_mail_cli
from agentstack_mail.peer_mail import (
    PeerDeliveryStore,
    PeerMailRuntime,
    discover_default_peer_config,
    load_peer_mail_config,
    parse_peer_address,
)
from agentstack_mail.peer_mail_https import (
    PeerEndpoint,
    PeerMailDeliveryError,
    PeerMailHttpsClient,
    PeerMailHttpsServer,
    cert_sha256_fingerprint,
    generate_self_signed_ip_cert,
    validate_explicit_bind_ip,
)

HARNESS_SCRIPT = REPO_ROOT / "scripts" / "peer-mail-isolated-pair.sh"


def _free_ports(count: int) -> list[int]:
    socks: list[socket.socket] = []
    ports: list[int] = []
    try:
        for _ in range(count):
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.bind(("127.0.0.1", 0))
            ports.append(int(s.getsockname()[1]))
            socks.append(s)
    finally:
        for s in socks:
            s.close()
    return ports


def _mcp_call(mcp_port: int, tool_name: str, arguments: dict[str, Any]) -> tuple[bool, Any]:
    url = f"http://127.0.0.1:{mcp_port}/mcp"
    body = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments},
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if "error" in data:
        return False, data["error"]
    result = data.get("result") or {}
    structured = result.get("structuredContent")
    if isinstance(structured, dict) and set(structured.keys()) == {"result"}:
        structured = structured["result"]
    if structured is None:
        for item in result.get("content") or []:
            if isinstance(item, dict) and item.get("type") == "text":
                try:
                    structured = json.loads(item["text"])
                except Exception:
                    structured = {"text": item["text"]}
                break
    return not bool(result.get("isError")), (structured if structured is not None else result)


def _read_log_tail(log_path: Path | None, *, max_chars: int = 2000) -> str:
    if log_path is None:
        return ""
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    tail = text[-max_chars:].strip()
    if not tail:
        return ""
    return f"\n--- server log tail ({log_path.name}) ---\n{tail}"


def _port_in_use_log(log_path: Path | None, port: int) -> bool:
    if log_path is None:
        return False
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return f"('127.0.0.1', {port})" in text and "address already in use" in text.lower()


def _wait_liveness(
    port: int,
    proc: subprocess.Popen[str],
    *,
    log_path: Path | None = None,
    deadline: float | None = None,
    timeout: float = 90.0,
) -> None:
    deadline = deadline if deadline is not None else (time.monotonic() + timeout)
    url = f"http://127.0.0.1:{port}/health/liveness"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    while True:
        if proc.poll() is not None:
            tail = _read_log_tail(log_path)
            raise RuntimeError(f"server on port {port} exited early with rc={proc.returncode}{tail}")
        try:
            with opener.open(url, timeout=1.0) as resp:
                if resp.status in (200, 204):
                    return
        except Exception:
            pass
        if time.monotonic() >= deadline:
            break
        time.sleep(0.1)
    tail = _read_log_tail(log_path)
    raise RuntimeError(f"timed out waiting for server liveness on port {port}{tail}")


@dataclass
class _NodeHandle:
    label: str
    root: Path
    db_path: Path
    log_path: Path
    signals_dir: Path
    cert_path: Path
    key_path: Path
    cert_sha256: str
    mcp_port: int
    https_port: int
    project_key: str
    proc: subprocess.Popen[str]
    roster: list[dict[str, Any]]

    @property
    def mcp_url(self) -> str:
        return f"http://127.0.0.1:{self.mcp_port}/mcp"

    def call(self, tool_name: str, arguments: dict[str, Any]) -> Any:
        ok, payload = _mcp_call(self.mcp_port, tool_name, arguments)
        assert ok, f"MCP tool {tool_name} failed on {self.label}: {payload!r}"
        return payload

    def call_raw(self, tool_name: str, arguments: dict[str, Any]) -> tuple[bool, Any]:
        return _mcp_call(self.mcp_port, tool_name, arguments)

    def signals_for(self, agent_name: str) -> list[Path]:
        return sorted(self.signals_dir.rglob(f"agents/{agent_name}/*.signal"))

    def register(self, name: str, *, program: str = "claude-code", project_key: str | None = None) -> dict[str, Any]:
        pk = project_key or self.project_key
        token = uuid.uuid4().hex
        self.call("ensure_project", {"human_key": pk})
        res = self.call(
            "register_agent",
            {
                "project_key": pk,
                "name": name,
                "program": program,
                "model": "test-model",
                "registration_token": token,
            },
        )
        return {**res, "registration_token": token}


def _start_mail_node(
    node_root: Path,
    *,
    label: str,
    mcp_port: int,
    https_port: int,
    project_key: str,
    cert_path: Path,
    key_path: Path,
    cert_sha256: str,
    dashboard_url: str,
    roster: list[dict[str, Any]],
    deadline: float | None = None,
) -> _NodeHandle:
    home_dir = node_root / "home"
    signals_dir = node_root / "signals"
    archive_dir = node_root / "archive"
    home_dir.mkdir(parents=True, exist_ok=True)
    signals_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    db_path = node_root / "storage.sqlite3"
    log_path = node_root / "server.log"

    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(home_dir),
        "PYTHONDONTWRITEBYTECODE": "1",
        "TMPDIR": str(node_root),
        "PYTHONPATH": f"{REPO_ROOT}:{MAIL_SRC}",
        "AGENTSTACK_MAIL_ENV_FILE": str(node_root / "missing.env"),
        "AGENTSTACK_MAIL_DATABASE_URL": f"sqlite+aiosqlite:///{db_path}",
        "AGENTSTACK_MAIL_STORAGE_ROOT": str(archive_dir),
        "AGENTSTACK_MAIL_NOTIFICATIONS_ENABLED": "true",
        "AGENTSTACK_MAIL_NOTIFICATIONS_SIGNALS_DIR": str(signals_dir),
        "AGENTSTACK_MAIL_AGENT_NAME_ENFORCEMENT_MODE": "passthrough",
        "AGENTSTACK_MAIL_MANAGED_LIVENESS": "1",
        "AGENTSTACK_DASHBOARD_URL": dashboard_url,
        "AGENTSTACK_LABEL_PREFIX": "org.agentstack.test.peermail",
    }
    current_port = mcp_port
    for attempt in range(2):
        if dashboard_url == f"http://127.0.0.1:{mcp_port}":
            env["AGENTSTACK_DASHBOARD_URL"] = f"http://127.0.0.1:{current_port}"
        with open(log_path, "w", encoding="utf-8") as log_f:
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "agentstack_mail.cli",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(current_port),
                ],
                env=env,
                stdout=log_f,
                stderr=subprocess.STDOUT,
                text=True,
            )
        try:
            _wait_liveness(current_port, proc, log_path=log_path, deadline=deadline)
        except RuntimeError:
            if proc.poll() is not None and attempt == 0 and _port_in_use_log(log_path, current_port):
                (current_port,) = _free_ports(1)
                continue
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
            raise
        return _NodeHandle(
            label=label,
            root=node_root,
            db_path=db_path,
            log_path=log_path,
            signals_dir=signals_dir,
            cert_path=cert_path,
            key_path=key_path,
            cert_sha256=cert_sha256,
            mcp_port=current_port,
            https_port=https_port,
            project_key=project_key,
            proc=proc,
            roster=roster,
        )
    raise AssertionError("unreachable")


@pytest.fixture(scope="module")
def peer_dashboards():
    from test_peer_roster_api import _mock_http

    rosters = ([], [])
    dashboards = tuple(_mock_http({"agents": roster}) for roster in rosters)
    try:
        yield tuple((f"http://127.0.0.1:{httpd.server_port}", roster)
                    for httpd, roster in zip(dashboards, rosters))
    finally:
        for httpd in dashboards:
            httpd.shutdown()
            httpd.server_close()


@pytest.fixture(scope="module")
def mtls_pair(tmp_path_factory: pytest.TempPathFactory, peer_dashboards) -> tuple[_NodeHandle, _NodeHandle]:
    yield from _start_pair(tmp_path_factory, peer_dashboards)


@pytest.fixture
def spawn_pair(tmp_path_factory, peer_dashboards):
    # Each direction needs a fresh roster, independent of the preceding launch.
    yield from _start_pair(tmp_path_factory, peer_dashboards)


def _start_pair(tmp_path_factory, peer_dashboards):
    """Real 2-node mTLS ORRERY Mail pair booted via auto-discovered peer-mail.json."""
    root = tmp_path_factory.mktemp("peer_mail_pair")
    dir_a = root / "peer-a"
    dir_b = root / "peer-b"
    # Signal delivery rejects group-writable ancestors even under a private temp root.
    dir_a.mkdir(mode=0o700)
    dir_b.mkdir(mode=0o700)
    mcp_a, https_a, mcp_b, https_b = _free_ports(4)

    cert_a = generate_self_signed_ip_cert(dir_a / "peer.pem", dir_a / "peer.key", bind_ip="127.0.0.1", common_name="peer-a")
    cert_b = generate_self_signed_ip_cert(dir_b / "peer.pem", dir_b / "peer.key", bind_ip="127.0.0.1", common_name="peer-b")

    # Auto-discovered <db_dir>/peer-mail.json on both nodes (no --peer-mail-config flag needed!)
    (dir_a / "peer-mail.json").write_text(
        json.dumps(
            {
                "enabled": True,
                "self_label": "peer-a",
                "bind_ip": "127.0.0.1",
                "https_port": https_a,
                "tls_cert_path": cert_a["cert_path"],
                "tls_key_path": cert_a["key_path"],
                "peers": {
                    "peer-b": {
                        "base_url": f"https://127.0.0.1:{https_b}",
                        "ca_cert_path": cert_b["cert_path"],
                        "cert_sha256": cert_b["cert_sha256"],
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    (dir_b / "peer-mail.json").write_text(
        json.dumps(
            {
                "enabled": True,
                "self_label": "peer-b",
                "sticker_target": "peer-a",
                "bind_ip": "127.0.0.1",
                "https_port": https_b,
                "tls_cert_path": cert_b["cert_path"],
                "tls_key_path": cert_b["key_path"],
                "peers": {
                    "peer-a": {
                        "base_url": f"https://127.0.0.1:{https_a}",
                        "ca_cert_path": cert_a["cert_path"],
                        "cert_sha256": cert_a["cert_sha256"],
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    deadline = time.monotonic() + 90.0
    nodes: list[_NodeHandle] = []

    def start(index, side, directory, mcp, https, cert):
        node = _start_mail_node(
            directory,
            label=f"peer-{side}",
            mcp_port=mcp,
            https_port=https,
            project_key=f"/work/project-{side}",
            cert_path=Path(cert["cert_path"]),
            key_path=Path(cert["key_path"]),
            cert_sha256=cert["cert_sha256"],
            dashboard_url=peer_dashboards[index][0],
            roster=peer_dashboards[index][1],
            deadline=deadline,
        )
        # Track either success even if the other future raises first.
        nodes.append(node)
        return node

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            a = pool.submit(start, 0, "a", dir_a, mcp_a, https_a, cert_a)
            b = pool.submit(start, 1, "b", dir_b, mcp_b, https_b, cert_b)
            node_a, node_b = a.result(), b.result()
        yield node_a, node_b
    finally:
        for node in nodes:
            if node.proc.poll() is None:
                node.proc.terminate()
                try:
                    node.proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    node.proc.kill()
                    node.proc.wait(timeout=5)


# ---------------------------------------------------------------------------
# 1. All 4 Sender Types E2E Over Real mTLS 2-Server Pair
# ---------------------------------------------------------------------------


def test_peer_parent_survives_reopening_and_cannot_be_replaced(tmp_path):
    path = tmp_path / "mail.sqlite3"
    store = PeerDeliveryStore(path)
    store.pin_parent(8, "Lead@peer-a", 12)
    reopened = PeerDeliveryStore(path)
    reopened.pin_parent(8, "lead@peer-a", 12)
    with pytest.raises(ValueError):
        reopened.pin_parent(8, "Lead@peer-a", 13)
    assert reopened.parent_for(8) == ("lead@peer-a", 12)
    assert reopened.parent_for(9) is None


@pytest.mark.parametrize("partial", [False, True])
def test_configured_peer_spawn_lost_response(tmp_path, monkeypatch, partial):
    from agentstack_mail.peer_mail import PeerMailRuntime
    from http.server import BaseHTTPRequestHandler
    from test_mobile_spawn import serving

    received = []

    class Relay(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            if partial:
                self.send_response(200)
                self.send_header("Content-Length", "32")
                self.end_headers()
                self.wfile.write(b'{"state":')
            self.close_connection = True

    monkeypatch.setenv("HOME", str(tmp_path))
    settings = tmp_path / "mobile.json"
    monkeypatch.setenv("AGENTSTACK_MOBILE_CONFIG", str(settings))
    runtime = object.__new__(PeerMailRuntime)
    body = json.dumps(dict(sender=dict(name="Parent", id=1), launch={"receipt": "a"*32})).encode()
    args = ("peer", "POST", "/view/spawn", {"verified-child": "1"}, body)
    with serving(ThreadingHTTPServer(("127.0.0.1", 0), Relay)) as port:
        settings.write_text(json.dumps(dict(access=True, send=True, listen_port=port,
                                            owner_login="user@example.test", public_origin="https://example.test")))
        status, _, raw, _ = runtime._handle_relay(*args)
        assert status == 504 and json.loads(raw)["state"] == "unknown"
        assert "receipt" in json.loads(raw)["reason"]
    assert runtime._handle_relay(*args)[0] == 503
    assert len(received) == 1 and not list(tmp_path.glob(".orrery-spawn-*"))


def test_peer_spawn_dashboard_versions_and_lost_response(tmp_path, monkeypatch):
    from agentstack_mail.peer_mail import PeerMailRuntime
    from test_mobile_spawn import serving
    from http.server import BaseHTTPRequestHandler

    class OldDashboard(BaseHTTPRequestHandler):
        def do_POST(self):
            self.send_error(404)

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("AGENTSTACK_MOBILE_CONFIG", str(tmp_path / "missing.json"))
    runtime = object.__new__(PeerMailRuntime)
    with serving(ThreadingHTTPServer(("127.0.0.1", 0), OldDashboard)) as port:
        monkeypatch.setenv("AGENTSTACK_DASHBOARD_URL", f"http://127.0.0.1:{port}")
        status, _, raw, _ = runtime._handle_relay("peer", "GET", "/view/spawn", {}, None)
        assert status == 404 and "Update Telemetry" in json.loads(raw)["reason"]
    assert runtime._handle_relay("peer", "GET", "/view/spawn", {}, None)[0] == 503
    calls = []

    def lost(method, path, data):
        calls.append(path)
        next(tmp_path.glob(".orrery-peer-spawn-*")).unlink()
        return 503, "application/json", b'{}', []

    monkeypatch.setattr(runtime, "_relay_dashboard", lost)
    status, _, raw, _ = runtime._handle_relay("peer", "POST", "/view/spawn", {}, b'{}')
    assert status == 504 and json.loads(raw)["state"] == "unknown"
    assert calls == ["/api/peer-spawn"]


def test_paired_spawn_without_phone(tmp_path_factory, peer_dashboards, monkeypatch):
    from contextlib import contextmanager
    from dashboard import server
    from test_mobile_spawn import serving

    class Target(server.Handler):
        def do_GET(self):
            self._send(200, b'{"agents":[]}', "application/json")

    launches = []
    with serving(ThreadingHTTPServer(("127.0.0.1", 0), Target)) as port:
        url = f"http://127.0.0.1:{port}"
        with contextmanager(_start_pair)(tmp_path_factory, ((url, []), peer_dashboards[1])) as (target, src):
            home = target.root / "home"
            monkeypatch.setattr(server, "_peer_spawns", {})
            monkeypatch.setenv("HOME", str(home))
            monkeypatch.setenv("AGENTSTACK_MAIL_PEER_CONFIG", str(src.root / "peer-mail.json"))
            monkeypatch.setattr(server, "_spawn_roots", lambda: [str(home)])
            monkeypatch.setattr(server, "do_spawn_held", lambda opts:
                                launches.append(opts) or dict(ok=True, child_name="TestChild"))
            harnesses = ["claude-code", "codex-cli", "antigravity", "dsh", "hermes"]
            monkeypatch.setattr(server, "spawn_names_payload", lambda: dict(dirs=[str(home)], providers=[
                dict(id=provider, models=["test"], harnesses=[dict(id=h, available=True)],
                     capabilities={"standalone": True})
                for provider, h in zip(["claude", "codex", "gemini", "local", "local"], harnesses)]))
            parent = src.register("TestParent")
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

            def fetch(path, body=None):
                try:
                    response = opener.open(urllib.request.Request(path,
                        data=json.dumps(body).encode() if body is not None else None,
                        headers={"Content-Type": "application/json"}), timeout=10)
                except urllib.error.HTTPError as exc:
                    response = exc
                with response:
                    return response.code, json.load(response)

            with serving(ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)) as source_port:
                path = f"http://127.0.0.1:{source_port}/api/peer-relay/{target.label}/view/spawn"
                status, catalog = fetch(path)
                assert status == 200, catalog
                token = catalog["catalog"]
                assert fetch(path + "/dirs?catalog=" + token)[0] == 200
                assert fetch(path + "/dir-search?directory=0&q=test&catalog=" + token)[0] == 200
                assert fetch(url + "/api/peer-spawn", {})[0] == 403
                for index, harness in enumerate(harnesses):
                    choice = dict(catalog=token, receipt=uuid.uuid4().hex, model=index,
                                  directory=0, harness=harness, task="test", role="", computer=False, effort=None)
                    assert fetch(path, dict(choice, parent="Other"))[0] == 400
                    assert fetch(path, dict(choice, directory=100))[0] == 400
                    assert fetch(path, dict(choice, harness="missing"))[0] == 400
                    assert fetch(path, choice) == (200, dict(state="ready", name="TestChild"))
                    assert fetch(path, choice) == fetch(path + "/status?receipt=" + choice["receipt"]) == (
                        200, dict(state="ready", name="TestChild"))
                    assert launches[-1]["standalone"] and launches[-1]["require_spawn_root"]
                    choice["receipt"] = uuid.uuid4().hex
                    args = dict(project_key=src.project_key, sender_name="TestParent",
                                sender_token=parent["registration_token"], peer=target.label, launch=choice)
                    result = src.call("spawn_peer_child", args)
                    assert result["result"]["state"] == "ready", result
                    assert src.call("spawn_peer_child", args) == result
                    assert launches[-1]["parent"] == "TestParent@peer-b"
                    assert launches[-1]["parent_registration_id"] == parent["id"]
                    assert len(launches) == 2 * (index + 1)
                monkeypatch.setattr(server, "_spawn_roots", lambda: [])
                _, denied = fetch(path, dict(choice, receipt=uuid.uuid4().hex))
                assert denied["state"] == "failed" and denied["failure_reason"] == "launch_directory"
                settings = home / ".agentstack/mobile.json"
                settings.parent.mkdir(exist_ok=True)
                for content in ('{"access":false}', '{"access":true,"send":false}', '{'):
                    settings.write_text(content)
                    status, refusal = fetch(path)
                    assert status != 200 and "Phone access" in refusal["reason"]
                    assert src.call("spawn_peer_child", args)["result"] == refusal
                # Mail only refuses before any of the settings above, and says why on both routes.
                settings.unlink()
                config = json.loads((target.root / "peer-mail.json").read_text())
                config["peers"][src.label]["access"] = "mail"
                (target.root / "peer-mail.json").write_text(json.dumps(config))
                status, refusal = fetch(path)
                assert (status, refusal["error"]) == (403, "mail_only") and "Mail only" in refusal["reason"]
                assert src.call("spawn_peer_child", args) == {**result, "status": 403, "result": refusal}
                assert len(launches) == 10
                assert not list(home.glob(".orrery-peer-spawn-*"))


@pytest.mark.parametrize("parent_row_has_id", [True, False], ids=["instance-row", "project-row"])
@pytest.mark.parametrize("codex", [False, True], ids=["claude", "codex"])
def test_dashboard_spawns_for_remote_parent_and_reports_to_it(spawn_pair, tmp_path, monkeypatch, codex,
                                                               parent_row_has_id):
    from dashboard import server
    from test_spawn_child_embed_task import _executable, _fake_launch_env

    node_a, node_b = reversed(spawn_pair) if codex else spawn_pair
    harness = "codex-cli" if codex else "claude-code"
    provider = "codex" if codex else "claude"
    model = "gpt-5.5" if codex else "claude-sonnet-4-6"
    child, parent = ("CodeChild", "CodeParent") if codex else ("PeerSpawnChild", "PeerSpawnParent")
    qualified_parent = f"{parent}@{node_b.label}"
    node_a.register(parent)
    remote_parent = node_b.register(parent)
    ambiguous = node_b.register("PeerSpawnAmbiguous", project_key="/work/spawn-a")
    node_b.register("PeerSpawnAmbiguous", project_key="/work/spawn-b")
    node_b.roster.clear()
    node_b.roster.extend([
        {"name": parent, "program": "claude-code", "running": True,
         **({"mail_agent_id": remote_parent["id"]} if parent_row_has_id else {})},
        {"name": "PeerSpawnUnregistered", "program": "claude-code", "running": True},
        {"name": "PeerSpawnAmbiguous", "mail_agent_id": ambiguous["id"], "program": "claude-code", "running": True},
    ])
    env, workdir = _fake_launch_env(tmp_path, codex=codex)
    if codex:
        from test_spawn_child_embed_task import _enable_fake_codex_profile
        _enable_fake_codex_profile(tmp_path, env)
        env["FAKE_CODEX_START_RUNNING"] = "1"
    runner = tmp_path / "run-mcp.sh"
    _executable(runner, "#!/bin/bash\nexit 0\n")
    env.update(PROJECT_KEY=node_a.project_key, AGENTSTACK_PROJECT_KEY=node_a.project_key,
               AGENTSTACK_MCP_URL=node_a.mcp_url, AGENTSTACK_MCP_PROXY=str(runner),
               AGENTSTACK_CHILD_RESUME_HELPER=str(REPO_ROOT / "hooks" / "child_resume.py"))
    env.pop("PARENT_AGENT")
    for key, value in env.items():
        if value != os.environ.get(key):
            monkeypatch.setenv(key, value)
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", None)
    monkeypatch.setattr(server, "_is_wsl", lambda: False)
    monkeypatch.setattr(server, "RUNTIME_DIR", env["AGENTSTACK_RUNTIME_DIR"])
    monkeypatch.setattr(server, "HERE", str(tmp_path / "dashboard"))
    monkeypatch.setattr(server, "SPAWN_SCRIPT", str(REPO_ROOT / "hooks" / "spawn_child.sh"))
    monkeypatch.setattr(server, "MCP_HTTP_URL", node_a.mcp_url)
    monkeypatch.setattr(server, "MAIL_HTTP_BEARER_MODE", "disabled")
    monkeypatch.setattr(server, "PROJECT_KEY", node_a.project_key)
    monkeypatch.setattr(server, "DB_PATH", str(node_a.db_path))
    monkeypatch.setattr(server, "_spawn_name_status", lambda _: "available")
    monkeypatch.setenv("AGENTSTACK_MAIL_PEER_CONFIG", str(node_a.root / "peer-mail.json"))

    # Keep the test's generated credential in memory to exercise the real proxy.
    # Dashboard registration and sending still go to the real Mail service.
    mcp_call = server._mcp_call
    registered = {}

    def capture_registration(method, args, **kw):
        result = mcp_call(method, args, **kw)
        if method == "register_agent" and result["ok"]:
            registered.update(result["data"], owner=args["registration_token"])
        return result

    monkeypatch.setattr(server, "_mcp_call", capture_registration)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    base = f"http://127.0.0.1:{httpd.server_port}"
    task = "Confirm the requested behavior.\n検証メモ\n" + "full task line " * 20 + "end"

    def spawn(parent_address):
        request = urllib.request.Request(
            base + "/api/spawn", headers={"Content-Type": "application/json"},
            data=json.dumps({"parent": parent_address, "task": task, "name": child,
                             "dir": str(workdir)}).encode())
        try:
            response = opener.open(request, timeout=40)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            return response.code, json.load(response)

    try:
        for address, code in ((f"NoSuchParent@{node_b.label}", "remote_parent_missing"),
                              (f"{parent}@unknown", "remote_parent_peer"),
                              (f"PeerSpawnUnregistered@{node_b.label}", "remote_parent_missing"),
                              (f"PeerSpawnAmbiguous@{node_b.label}", "remote_parent_conflict")):
            status, result = spawn(address)
            assert status == 400 and result["failure"]["code"] == code, result
        assert not registered
        from agentstack_codex_app.mcp_server import _dispatch
        from dashboard import mobile_relay
        from test_mobile_spawn import Input, OWNER, ORIGIN, Store, serving, request

        monkeypatch.setenv("HOME", str(node_a.root / "home"))
        monkeypatch.setattr(server, "_spawn_roots", lambda: [str(workdir)])
        config = mobile_relay.Config(OWNER, ORIGIN, upstream_port=httpd.server_port,
                                     input_enabled=True, phone_policy_reviewed=True)
        reader = mobile_relay.make_server(config, store=Store(), input_client=Input(31), test_port=0)
        reader.mobile_spawn._fetch_catalog = lambda: {
            "providers": [{"id": provider, "models": [{"id": model}],
                           "harnesses": [{"id": harness, "available": True}]}],
            "dirs": [{"path": str(workdir)}],
        }
        finished = threading.Event()
        record = server._spawn_launch_record

        def observe(name, verdict):
            recorded = record(name, verdict)
            if not verdict.get("pending"):
                finished.set()
            return recorded

        monkeypatch.setattr(server, "_spawn_launch_record", observe)
        with serving(reader) as port:
            settings = Path.home() / ".agentstack/mobile.json"
            settings.parent.mkdir(exist_ok=True)
            settings.write_text(json.dumps(dict(owner_login=OWNER, public_origin=ORIGIN, listen_port=port)))
            # Use the sending dashboard for discovery, then restore the
            # destination's config before it verifies the peer roster.
            with monkeypatch.context() as source_env, serving(
                ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
            ) as source_port:
                source_env.setenv("AGENTSTACK_MAIL_PEER_CONFIG", str(node_b.root / "peer-mail.json"))
                path = f"http://127.0.0.1:{source_port}/api/peer-relay/{node_a.label}/view/spawn"
                with opener.open(path, timeout=10) as response:
                    catalog = json.load(response)
                # Ordinary relay callers cannot impersonate the trusted hop.
                forged = dict(catalog=catalog["catalog"], receipt=uuid.uuid4().hex, model=0,
                              directory=0, harness=harness, task=task, name=child,
                              role="", computer=False, effort=None)
                wire = {"sender": {"name": parent, "id": remote_parent["id"]}, "launch": forged}
                fake = urllib.request.Request(path, data=json.dumps(wire).encode(),
                                              headers={"Content-Type": "application/json",
                                                       "verified-child": "1"})
                with pytest.raises(urllib.error.HTTPError) as denied:
                    opener.open(fake, timeout=10)
                assert denied.value.code == 400
            task += "検証" * 10000
            launch = dict(forged, receipt=uuid.uuid4().hex, task=task)
            assert request(port, "POST", "/view/spawn", dict(launch, parent=qualified_parent))[0] == 400
            spoof = dict(ticket=uuid.uuid4().hex, parent=qualified_parent, parent_id=remote_parent["id"],
                         launch=launch)
            assert request(port, "POST", "/view/spawn", spoof)[0] == 400
            args = dict(peer=node_a.label, launch=launch)
            ok, _ = node_b.call_raw("spawn_peer_child", dict(args, project_key=node_b.project_key,
                                    sender_name=parent, sender_token="wrong"))
            assert not ok and not registered
            source = AgentStackProxy(IdentityStore(tmp_path / "source"),
                                     SnapshotStore(tmp_path / "source.json"),
                                     AgentMailClient(HttpJsonRpcTransport(node_b.mcp_url)))
            source.bind_direct(agent_name=parent, project_key=node_b.project_key,
                               owner_token=remote_parent["registration_token"])
            for extra in ({"parent": "Other"}, {"directory": 100}, {"harness": "hermes"}):
                denied = _dispatch(source, "spawn_peer_child", dict(args, launch=dict(launch, **extra)))
                assert denied["status"] == 400, denied
            assert not registered
            reader.mobile_can_send = lambda: False
            assert _dispatch(source, "spawn_peer_child", args)["status"] in (404, 405)
            reader.mobile_can_send = lambda: True
            _, refreshed = request(port, "GET", "/view/spawn")
            launch["catalog"] = refreshed["catalog"]
            result = _dispatch(source, "spawn_peer_child", args)
            assert result == {"status": 200, "result": {"state": "launching", "name": child}}, result
            assert finished.wait(60)
            assert _dispatch(source, "spawn_peer_child", args) == result
            assert request(port, "POST", "/view/spawn", dict(launch, task="retry"))[0] == 409
            assert not list(Path.home().glob(".orrery-spawn-*"))
        assert Path(env["FAKE_TMUX_LOG"]).exists(), (Path(server.HERE) / "logs/spawn.log").read_text()
        launches = Path(env["FAKE_TMUX_LOG"]).read_text()
        observed_parent = re.search(r"PARENT_AGENT=([A-Za-z0-9@_.-]+)", launches).group(1)
        assert observed_parent == qualified_parent and task in launches
        assert f"@{qualified_parent} に報告" in launches
        assert not list((Path(server.RUNTIME_DIR) / "spawn-tokens").glob("task-*"))

        proxy = AgentStackProxy(IdentityStore(tmp_path / "identities"),
                               SnapshotStore(tmp_path / "snapshot.json"),
                               AgentMailClient(HttpJsonRpcTransport(node_a.mcp_url)))
        binding = proxy.bind_direct(agent_name=child, project_key=node_a.project_key,
                                    owner_token=registered["owner"], parent_agent=observed_parent)
        assert proxy.send_message(binding["session_id"], to=[f"@{observed_parent}"],
                                  subject="Task finished", body_md="Completed")["count"] == 1

        session = {"created": 1, "session_id": "$1", "pane_pid": 17, "server_pid": "23"}
        monkeypatch.setattr(server, "tmux_state", lambda: {child: session})
        monkeypatch.setattr(server, "_tmux", lambda args: f"PARENT_AGENT={qualified_parent}\n")
        registration = {"agent_id": registered["id"], "project_key": node_a.project_key}
        monkeypatch.setattr(server, "_resume_registration", lambda name, programs:
                            registration if name == child else None)
        sample = dict(registration, name=child, parent=qualified_parent, program=registered["program"],
                      generation=server._human_wait_generation(session))
        assert server._child_observation_mail(sample, "Child needs input", "Approval required", human=True) == "sent"

        # A retired peer label can become a local project slug. The explicit
        # peer recipient must still fail when that peer has no route.
        local_project = node_a.call("ensure_project", {"human_key": "/work/removed-peer"})
        node_a.register(parent, project_key="/work/removed-peer")
        ok, error = node_a.call_raw("send_message", {
            "project_key": node_a.project_key, "sender_name": child, "sender_token": registered["owner"],
            "to": [f"@{parent}@{local_project['slug']}"], "subject": "Unroutable", "body_md": "Peer only",
        })
        assert not ok, error
        assert node_a.call("fetch_inbox", {"project_key": "/work/removed-peer", "agent_name": parent}) == []

        def inbox(node):
            return node.call("fetch_inbox", {"project_key": node.project_key, "agent_name": parent})

        subjects = {"Task finished", "Child needs input"}
        assert {m["subject"] for m in inbox(node_b) if m["from"] == f"{child}@{node_a.label}"} == subjects
        assert not subjects.intersection(m["subject"] for m in inbox(node_a))

        node_a.roster.append({"name": child, "mail_agent_id": registered["id"], "program": registered["program"],
                              "running": True, "parent_agent": observed_parent})
        parent_ref = {"name": parent, "machine_id": f"peer-{node_b.label}"}
        client_b = PeerMailHttpsClient(cert_path=node_b.cert_path, key_path=node_b.key_path, peers=[
            PeerEndpoint(node_a.label, f"https://127.0.0.1:{node_a.https_port}",
                         str(node_a.cert_path), node_a.cert_sha256),
        ])
        assert client_b.get_agents(node_a.label)["agents"][0]["parent_party"] == parent_ref
        for node in (node_a, node_b):
            monkeypatch.setattr(server, "DB_PATH", str(node.db_path))
            monkeypatch.setenv("AGENTSTACK_MAIL_PEER_CONFIG", str(node.root / "peer-mail.json"))
            monkeypatch.setattr(server, "build_agents", lambda *args, **kw: node.roster)
            server.invalidate_display_reuse()
            with opener.open(base + "/api/peer-snapshot", timeout=10) as response:
                rows = {agent["name"]: agent for agent in json.load(response)["agents"]}
            assert rows[child]["parent_party"] == parent_ref
            assert rows[parent]["machine_id"] == parent_ref["machine_id"]

        # The old address now resolves uniquely, but to a different project.
        node_b.call("retire_agent", {"project_key": node_b.project_key, "agent_name": parent,
                                      "registration_token": remote_parent["registration_token"]})
        replacement = "/work/replacement"
        other = node_b.register(parent, project_key=replacement)
        assert other["id"] != remote_parent["id"]
        for address in (observed_parent, observed_parent.lower()):
            ok, error = node_a.call_raw("send_message", {
                "project_key": node_a.project_key, "sender_name": child, "sender_token": registered["owner"],
                "to": [f"@{address}"], "subject": "Late report", "body_md": "Private result",
            })
            assert not ok and "PARENT_CHANGED" in json.dumps(error), error
        assert node_b.call("fetch_inbox", {"project_key": replacement, "agent_name": parent}) == []
    finally:
        httpd.shutdown()
        httpd.server_close()
        node_a.roster.clear()
        node_b.roster.clear()


def test_e2e_raw_claude_send_signal_and_reply(mtls_pair: tuple[_NodeHandle, _NodeHandle]) -> None:
    node_a, node_b = mtls_pair
    node_a.register("RawClaudeA", program="claude-code")
    node_b.register("RawClaudeB", program="claude-code")

    send_res = node_a.call(
        "send_message",
        {
            "project_key": node_a.project_key,
            "sender_name": "RawClaudeA",
            "to": ["RawClaudeB@peer-b"],
            "subject": "Raw Claude ping",
            "body_md": "Hello from direct MCP Claude",
        },
    )
    assert send_res["count"] == 1
    assert send_res["deliveries"][0]["project"] == "peer:peer-b"

    inbox_b = node_b.call(
        "fetch_inbox",
        {"project_key": node_b.project_key, "agent_name": "RawClaudeB", "include_bodies": True},
    )
    assert len(inbox_b) == 1
    msg_b = inbox_b[0]
    assert msg_b["from"] == "RawClaudeA@peer-a"
    assert msg_b["body_md"] == "Hello from direct MCP Claude"
    assert len(node_b.signals_for("RawClaudeB")) == 1

    reply_res = node_b.call(
        "reply_message",
        {
            "project_key": node_b.project_key,
            "sender_name": "RawClaudeB",
            "message_id": msg_b["id"],
            "body_md": "Reply from RawClaudeB",
        },
    )
    assert reply_res["count"] == 1
    assert reply_res["reply_to"] == msg_b["id"]

    inbox_a = node_a.call(
        "fetch_inbox",
        {"project_key": node_a.project_key, "agent_name": "RawClaudeA", "include_bodies": True},
    )
    assert len(inbox_a) == 1
    assert inbox_a[0]["from"] == "RawClaudeB@peer-b"
    assert inbox_a[0]["body_md"] == "Reply from RawClaudeB"
    assert len(node_a.signals_for("RawClaudeA")) == 1


@pytest.mark.parametrize("program", ["claude-code", "codex", "dsh", "hermes", "antigravity"])
def test_sticker_requires_active_owner_and_receiver_opt_in(mtls_pair, tmp_path, program, monkeypatch):
    from agentstack_codex_app.mcp_server import _dispatch, ProxyError
    _, source = mtls_pair
    name = "TestSticker" + program.replace("-", "")
    owner = source.register(name, program=program)
    args = dict(request_id="decision-1", question="Choose a draft?", detail="First draft",
                file="/work/draft.png", color="mint")
    ok, _ = source.call_raw("send_sticker", dict(args, project_key=source.project_key,
                                                 sender_name=name, sender_token="wrong"))
    assert not ok
    proxy = AgentStackProxy(IdentityStore(tmp_path / "source"), SnapshotStore(tmp_path / "source.json"),
                            AgentMailClient(HttpJsonRpcTransport(source.mcp_url)))
    proxy.bind_direct(agent_name=name, project_key=source.project_key, owner_token=owner["registration_token"])
    schema = next(t["inputSchema"] for t in proxy.tool_definitions() if t["name"] == "send_sticker")
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == {"request_id", "question"}
    assert schema["properties"].keys() == args.keys() | {"close"}
    raw = proxy.agent_mail.tool_schemas()["send_sticker"]["inputSchema"]["properties"]
    for key, prop in schema["properties"].items():
        assert prop == raw[key].get("anyOf", [raw[key]])[0]
    assert schema["properties"]["color"]["enum"] == ["coral", "blue", "gold", "mint"]
    assert _dispatch(proxy, "send_sticker", args) == {"status": "disabled", "stored": True}
    from dashboard import mobile_stickers, server
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", None)
    monkeypatch.setattr(server, "DB_PATH", str(source.db_path))
    monkeypatch.setattr(server, "MCP_HTTP_URL", source.mcp_url)
    monkeypatch.setattr(server, "MAIL_HTTP_BEARER_MODE", "disabled")
    monkeypatch.setattr(server, "_runtime_agent_token", lambda n: owner["registration_token"] if n == name else "")
    with server._db() as conn:
        conn.row_factory = sqlite3.Row
        item = next(r for r in mobile_stickers.page(conn)["items"] if r["name"] == name)
    request = dict(origin_instance=item["origin_instance"], key=item["key"], revision=item["revision"], operation_id=str(uuid.uuid4()), text="Second draft")
    for _ in range(2):
        assert mobile_stickers.resolve(server._db, "reply", request, server._deliver_sticker) == 200
    assert source.signals_for(name)
    inbox = source.call("fetch_inbox", dict(project_key=source.project_key, agent_name=name, include_bodies=True))
    assert [row["body_md"] for row in inbox if row["subject"] == "Sticker reply · decision-1"] == ["Second draft"]
    # The same proxy passes `close`. The reply above already resolved this one,
    # and a second sticker would hit the shared per-minute limit.
    closed = _dispatch(proxy, "send_sticker", dict(
        request_id="decision-1", question="Choose a draft?", close=True))
    assert closed == {"status": "closed", "state": "replied", "verified_sender": True}
    rejected = _dispatch(proxy, "send_sticker", dict(args, color="amber"))
    assert rejected == {"status": "invalid", "reason": "Expected color: coral, blue, gold, mint"}
    # Too long is refused before anything is stored, with the limit and the fix.
    with pytest.raises(Exception, match=r"detail takes up to 240 characters\. Shorten and send again") as caught:
        _dispatch(proxy, "send_sticker", dict(args, detail="Pick one: private | " + "d" * 240))
    assert "private" not in str(caught.value)
    if program == "codex":
        ok, error = source.call_raw("send_sticker", dict(
            args, project_key=source.project_key, sender_name=name,
            sender_token=owner["registration_token"], file="private-relative-path"))
        assert not ok and "private-relative-path" not in str(error)
        for field in ("question", "detail", "request_id", "file", "color"):
            prefix = "/" if field == "file" else "x"
            pasted = dict(args, **{field: prefix + owner["registration_token"]})
            assert _dispatch(proxy, "send_sticker", pasted) == {"status": "invalid"}
    with pytest.raises(ProxyError):
        _dispatch(proxy, "send_sticker", dict(args, sender_name="Another"))


def test_e2e_bound_proxy_claude_child_send_signal_and_reply(
    mtls_pair: tuple[_NodeHandle, _NodeHandle], tmp_path: Path
) -> None:
    node_a, node_b = mtls_pair
    reg_a = node_a.register("ChildClaudeA", program="claude-code")
    node_b.register("TargetBeta", program="claude-code")

    proxy_a = AgentStackProxy(
        IdentityStore(tmp_path / "id-child"),
        SnapshotStore(tmp_path / "snap-child.json"),
        AgentMailClient(HttpJsonRpcTransport(node_a.mcp_url)),
    )
    binding_a = proxy_a.bind_direct(
        agent_name="ChildClaudeA",
        project_key=node_a.project_key,
        owner_token=reg_a["registration_token"],
        program="claude-code",
    )

    res = proxy_a.send_message(
        binding_a["session_id"],
        to=["TargetBeta@peer-b"],
        subject="From bound Claude child",
        body_md="Proxy child payload",
        thread_id="thread-child-1",
    )
    assert res["count"] == 1

    inbox_b = node_b.call(
        "fetch_inbox",
        {"project_key": node_b.project_key, "agent_name": "TargetBeta", "include_bodies": True},
    )
    assert any(m["from"] == "ChildClaudeA@peer-a" and m["body_md"] == "Proxy child payload" for m in inbox_b)
    msg_b = next(m for m in inbox_b if m["from"] == "ChildClaudeA@peer-a")
    assert len(node_b.signals_for("TargetBeta")) >= 1

    node_b.call(
        "reply_message",
        {
            "project_key": node_b.project_key,
            "sender_name": "TargetBeta",
            "message_id": msg_b["id"],
            "body_md": "Reply back to bound child",
        },
    )
    inbox_a = proxy_a.fetch_inbox(binding_a["session_id"], include_bodies=True)
    assert len(inbox_a) == 1
    assert inbox_a[0]["from"] == "TargetBeta@peer-b"
    assert inbox_a[0]["body_md"] == "Reply back to bound child"
    assert len(node_a.signals_for("ChildClaudeA")) == 1


def test_e2e_codex_proxy_and_wake_coordinator_roundtrip(
    mtls_pair: tuple[_NodeHandle, _NodeHandle], tmp_path: Path
) -> None:
    node_a, node_b = mtls_pair
    reg_a = node_a.register("CodexSender", program="codex")
    reg_b = node_b.register("CodexReceiver", program="codex")

    # Configure Codex Bridge identity + snapshot + WakeCoordinator on node_b
    wall = datetime(2026, 6, 1, tzinfo=timezone.utc)
    mono = [0.0]
    identities_b = IdentityStore(tmp_path / "codex-b-id")
    binding_b = identities_b.save(
        build_binding(
            session_id="codex-sess-b",
            agent_id=None,
            agent_name="CodexReceiver",
            project_key=node_b.project_key,
            now=wall.isoformat(),
        )
    )
    identities_b.store_owner_token(binding_b["external_id"], reg_b["registration_token"])
    snapshots_b = SnapshotStore(tmp_path / "codex-b-snap.json")
    snapshots_b.upsert(
        runtime_record(
            binding_b,
            {"cwd": node_b.project_key, "model": "codex-test"},
            state="waiting",
            last_seen_at=wall.isoformat(),
        )
    )

    woke_calls: list[tuple[str, tuple[Any, ...]]] = []

    class _FakeProc:
        def poll(self) -> int | None:
            return 0

        def terminate(self) -> None:
            return None

        def wait(self, timeout: float | None = None) -> int:
            return 0

        def diagnostic_tail(self) -> str:
            return ""

    class _FakeAdapter:
        def start(self, session_id: str, messages: Any, *, cwd: str | None = None) -> _FakeProc:
            woke_calls.append((session_id, tuple(messages)))
            return _FakeProc()

    proj_b_slug = node_b.call("ensure_project", {"human_key": node_b.project_key})["slug"]
    coordinator = WakeCoordinator(
        DeliveryManager(tmp_path / "codex-b-delivery.sqlite3", clock=lambda: wall + timedelta(seconds=mono[0])),
        identities_b,
        snapshots_b,
        _FakeAdapter(),
        signals_dir=node_b.signals_dir,
        project_slug=lambda _: proj_b_slug,
        policy=WakePolicy(coalesce_seconds=0.0),
        monotonic=lambda: mono[0],
    )

    # Codex sender proxy on node_a sends to CodexReceiver@peer-b
    proxy_a = AgentStackProxy(
        IdentityStore(tmp_path / "codex-a-id"),
        SnapshotStore(tmp_path / "codex-a-snap.json"),
        AgentMailClient(HttpJsonRpcTransport(node_a.mcp_url)),
    )
    binding_a = proxy_a.bind_direct(
        agent_name="CodexSender",
        project_key=node_a.project_key,
        owner_token=reg_a["registration_token"],
        program="codex",
    )
    proxy_a.send_message(
        binding_a["session_id"],
        to=["@CodexReceiver@peer-b"],
        subject="Codex cross-host task",
        body_md="Please review the build",
        thread_id="codex-thread-1",
    )

    # Normal .signal wakes WakeCoordinator on node_b
    assert len(node_b.signals_for("CodexReceiver")) == 1
    coordinator.tick([binding_b])
    mono[0] += 1.0
    coordinator.tick([binding_b])
    assert len(woke_calls) == 1
    woke_sid, woke_msgs = woke_calls[0]
    assert woke_sid == "codex-sess-b"
    assert len(woke_msgs) == 1
    assert woke_msgs[0].sender == "CodexSender@peer-a"
    assert woke_msgs[0].subject == "Codex cross-host task"

    # Codex receiver reads via bound proxy and replies with normal send_message
    proxy_b = AgentStackProxy(
        identities_b,
        snapshots_b,
        AgentMailClient(HttpJsonRpcTransport(node_b.mcp_url)),
    )
    proxy_b.bootstrap("codex-sess-b")
    inbox_b = proxy_b.fetch_inbox("codex-sess-b", include_bodies=True)
    assert len(inbox_b) == 1
    assert inbox_b[0]["from"] == "CodexSender@peer-a"

    proxy_b.send_message(
        "codex-sess-b",
        to=[inbox_b[0]["from"]],
        subject="Re: Codex cross-host task",
        body_md="Build looks good",
        thread_id=inbox_b[0]["thread_id"],
    )
    inbox_a = proxy_a.fetch_inbox(binding_a["session_id"], include_bodies=True)
    assert len(inbox_a) == 1
    assert inbox_a[0]["from"] == "CodexReceiver@peer-b"
    assert inbox_a[0]["body_md"] == "Build looks good"
    assert len(node_a.signals_for("CodexSender")) == 1


def test_e2e_antigravity_gemini_proxy_send_and_reply_message(
    mtls_pair: tuple[_NodeHandle, _NodeHandle], tmp_path: Path
) -> None:
    node_a, node_b = mtls_pair
    reg_a = node_a.register("AntigravityAlpha", program="antigravity")
    reg_b = node_b.register("AntigravityBeta", program="antigravity")

    proxy_a = AgentStackProxy(
        IdentityStore(tmp_path / "agy-a-id"),
        SnapshotStore(tmp_path / "agy-a-snap.json"),
        AgentMailClient(HttpJsonRpcTransport(node_a.mcp_url)),
    )
    bind_a = proxy_a.bind_direct(
        agent_name="AntigravityAlpha",
        project_key=node_a.project_key,
        owner_token=reg_a["registration_token"],
        program="antigravity",
    )
    proxy_b = AgentStackProxy(
        IdentityStore(tmp_path / "agy-b-id"),
        SnapshotStore(tmp_path / "agy-b-snap.json"),
        AgentMailClient(HttpJsonRpcTransport(node_b.mcp_url)),
    )
    bind_b = proxy_b.bind_direct(
        agent_name="AntigravityBeta",
        project_key=node_b.project_key,
        owner_token=reg_b["registration_token"],
        program="antigravity",
    )

    proxy_a.send_message(
        bind_a["session_id"],
        to=["AntigravityBeta@peer-b"],
        subject="Antigravity check",
        body_md="Ping from AntigravityAlpha",
        thread_id="agy-thread-42",
    )
    assert len(node_b.signals_for("AntigravityBeta")) == 1

    inbox_b = proxy_b.fetch_inbox(bind_b["session_id"], include_bodies=True)
    assert len(inbox_b) == 1
    assert inbox_b[0]["from"] == "AntigravityAlpha@peer-a"
    assert inbox_b[0]["thread_id"] == "agy-thread-42"

    # Reply using send_message(to=["AntigravityAlpha@peer-a"], thread_id=...)
    proxy_b.send_message(
        bind_b["session_id"],
        to=["AntigravityAlpha@peer-a"],
        subject="Re: Antigravity check",
        body_md="Pong from AntigravityBeta",
        thread_id=inbox_b[0]["thread_id"],
    )
    assert len(node_a.signals_for("AntigravityAlpha")) == 1

    inbox_a = proxy_a.fetch_inbox(bind_a["session_id"], include_bodies=True)
    assert len(inbox_a) == 1
    assert inbox_a[0]["from"] == "AntigravityBeta@peer-b"
    assert inbox_a[0]["thread_id"] == "agy-thread-42"
    assert inbox_a[0]["body_md"] == "Pong from AntigravityBeta"

    # Reply back using bound proxy reply_message (defaulting `to` to original remote sender)
    reply_result = proxy_a.reply_message(
        bind_a["session_id"],
        message_id=inbox_a[0]["id"],
        body_md="Ack via bound proxy reply_message",
    )
    assert reply_result["reply_to"] == inbox_a[0]["id"]
    assert reply_result["thread_id"] == "agy-thread-42"
    assert len(node_b.signals_for("AntigravityBeta")) == 2

    inbox_b_after = proxy_b.fetch_inbox(
        bind_b["session_id"], include_bodies=True, since_id=inbox_b[0]["id"]
    )
    assert len(inbox_b_after) == 1
    assert inbox_b_after[0]["from"] == "AntigravityAlpha@peer-a"
    assert inbox_b_after[0]["thread_id"] == "agy-thread-42"
    assert inbox_b_after[0]["body_md"] == "Ack via bound proxy reply_message"


# ---------------------------------------------------------------------------
# 2. No Conflict with Local Qualified Project Recipient (Name@other-project)
# ---------------------------------------------------------------------------


def test_e2e_local_qualified_project_routing_untouched(
    mtls_pair: tuple[_NodeHandle, _NodeHandle],
) -> None:
    node_a, node_b = mtls_pair
    node_a.register("LocalAlice", program="claude-code", project_key=node_a.project_key)
    other_proj = node_a.call("ensure_project", {"human_key": "/work/other-proj"})
    other_slug = other_proj["slug"]
    node_a.register("LocalBob", program="claude-code", project_key="/work/other-proj")
    node_b.register("RemoteBob", program="claude-code")

    # Approve cross-project local contact between LocalAlice (project-a) and LocalBob (other-proj)
    node_a.call(
        "request_contact",
        {
            "project_key": node_a.project_key,
            "from_agent": "LocalAlice",
            "to_agent": "LocalBob",
            "to_project": "/work/other-proj",
        },
    )
    node_a.call(
        "respond_contact",
        {
            "project_key": "/work/other-proj",
            "to_agent": "LocalBob",
            "from_agent": "LocalAlice",
            "from_project": node_a.project_key,
            "accept": True,
        },
    )

    for address in (f"project:{other_slug}#LocalBob", "LocalBob@/work/other-proj"):
        result = node_a.call("send_message", dict(project_key=node_a.project_key, sender_name="LocalAlice",
                                                   to=[address], subject="Explicit", body_md="Test"))
        assert result["deliveries"][0]["project"] == "/work/other-proj"

    # Send simultaneously to local qualified project AND remote peer!
    res = node_a.call(
        "send_message",
        {
            "project_key": node_a.project_key,
            "sender_name": "LocalAlice",
            "to": [f"LocalBob@{other_slug}", "RemoteBob@peer-b"],
            "subject": "Split local and remote",
            "body_md": "One local project, one remote peer",
        },
    )
    assert res["count"] == 2
    projects = {d["project"] for d in res["deliveries"]}
    assert "/work/other-proj" in projects
    assert "peer:peer-b" in projects

    local_inbox = node_a.call(
        "fetch_inbox",
        {"project_key": "/work/other-proj", "agent_name": "LocalBob", "include_bodies": True},
    )
    assert any(m["subject"] == "Split local and remote" for m in local_inbox)

    remote_inbox = node_b.call(
        "fetch_inbox",
        {"project_key": node_b.project_key, "agent_name": "RemoteBob", "include_bodies": True},
    )
    assert any(m["subject"] == "Split local and remote" and m["from"] == "LocalAlice@peer-a" for m in remote_inbox)


# ---------------------------------------------------------------------------
# 3. Unreachable / Sleeping Peer & Remote Recipient Errors
# ---------------------------------------------------------------------------


def test_e2e_remote_recipient_not_found_and_retired(
    mtls_pair: tuple[_NodeHandle, _NodeHandle],
) -> None:
    node_a, node_b = mtls_pair
    node_a.register("ErrorProbeA", program="claude-code")
    reg_retired = node_b.register("RetiredTarget", program="claude-code")
    node_b.call(
        "retire_agent",
        {
            "project_key": node_b.project_key,
            "agent_name": "RetiredTarget",
            "registration_token": reg_retired["registration_token"],
        },
    )

    ok_missing, err_missing = node_a.call_raw(
        "send_message",
        {
            "project_key": node_a.project_key,
            "sender_name": "ErrorProbeA",
            "to": ["NoSuchAgent@peer-b"],
            "subject": "Missing test",
            "body_md": "Should 404",
        },
    )
    assert not ok_missing
    assert "RECIPIENT_NOT_FOUND" in json.dumps(err_missing)

    ok_retired, err_retired = node_a.call_raw(
        "send_message",
        {
            "project_key": node_a.project_key,
            "sender_name": "ErrorProbeA",
            "to": ["RetiredTarget@peer-b"],
            "subject": "Retired test",
            "body_md": "Should 410",
        },
    )
    assert not ok_retired
    assert "AGENT_RETIRED" in json.dumps(err_retired)


def test_unreachable_peer_fails_fast_with_sleep_message(tmp_path: Path) -> None:
    cert_a = generate_self_signed_ip_cert(tmp_path / "a.pem", tmp_path / "a.key", bind_ip="127.0.0.1")
    cert_b = generate_self_signed_ip_cert(tmp_path / "b.pem", tmp_path / "b.key", bind_ip="127.0.0.1")
    (unused_port,) = _free_ports(1)

    client = PeerMailHttpsClient(
        cert_path=cert_a["cert_path"],
        key_path=cert_a["key_path"],
        peers=[
            PeerEndpoint(
                label="peer-sleep",
                base_url=f"https://127.0.0.1:{unused_port}",
                ca_cert_path=cert_b["cert_path"],
                cert_sha256=cert_b["cert_sha256"],
            )
        ],
        timeout=1.0,
        retry_delay=0.05,
    )
    with pytest.raises(PeerMailDeliveryError) as exc_info:
        client.deliver(
            "peer-sleep",
            {
                "delivery_id": str(uuid.uuid4()),
                "sender_name": "Alpha",
                "recipient_name": "Beta",
                "subject": "Wake up?",
                "body_md": "Are you there?",
            },
        )
    assert exc_info.value.code == "PEER_UNREACHABLE"
    assert "may be asleep or disconnected; retry sending later" in str(exc_info.value)


@pytest.mark.parametrize("timeout", [10.0, 0.5], ids=["slow-receipt", "unconfirmed"])
def test_peer_delivery_waits_for_receipt(tmp_path: Path, timeout: float) -> None:
    sender_cert = generate_self_signed_ip_cert(tmp_path / "send.pem", tmp_path / "send.key", bind_ip="127.0.0.1")
    peer_cert = generate_self_signed_ip_cert(tmp_path / "peer.pem", tmp_path / "peer.key", bind_ip="127.0.0.1")
    received = []
    reply = threading.Event()

    def on_deliver(peer_label: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        received.append(payload["delivery_id"])
        reply.wait(timeout=2.5)
        return 200, {"status": "Delivered", "id": 1}

    with PeerMailHttpsServer(
        bind_ip="127.0.0.1",
        port=0,
        cert_path=peer_cert["cert_path"],
        key_path=peer_cert["key_path"],
        peers=[
            PeerEndpoint("sender", "https://127.0.0.1:19999", sender_cert["cert_path"], sender_cert["cert_sha256"])
        ],
        on_deliver=on_deliver,
    ) as server:
        client = PeerMailHttpsClient(
            cert_path=sender_cert["cert_path"],
            key_path=sender_cert["key_path"],
            peers=[PeerEndpoint("peer", server.base_url, peer_cert["cert_path"], peer_cert["cert_sha256"])],
            timeout=timeout,
            retry_delay=0,
        )
        payload = {"delivery_id": "test-delivery"}
        try:
            if timeout == 10.0:
                assert client.deliver("peer", payload) == {"status": "Delivered", "id": 1}
            else:
                with pytest.raises(PeerMailDeliveryError) as error:
                    client.deliver("peer", payload)
                assert error.value.code == "PEER_DELIVERY_UNCONFIRMED"
                assert "retry" not in str(error.value).lower()
        finally:
            reply.set()
    assert received == ["test-delivery"]


# ---------------------------------------------------------------------------
# 4. mTLS Security & Deduplication
# ---------------------------------------------------------------------------


def test_mtls_rejects_untrusted_client_and_wrong_server_pin_and_wildcard_bind(tmp_path: Path) -> None:
    for bad_ip in ("0.0.0.0", "::", "[::]", ""):
        with pytest.raises(ValueError):
            validate_explicit_bind_ip(bad_ip)

    cert_srv = generate_self_signed_ip_cert(tmp_path / "srv.pem", tmp_path / "srv.key", bind_ip="127.0.0.1")
    cert_trusted = generate_self_signed_ip_cert(tmp_path / "ok.pem", tmp_path / "ok.key", bind_ip="127.0.0.1")
    cert_rogue = generate_self_signed_ip_cert(tmp_path / "rogue.pem", tmp_path / "rogue.key", bind_ip="127.0.0.1")

    seen: list[tuple[str, dict[str, Any]]] = []

    def _on_deliver(peer_label: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        seen.append((peer_label, payload))
        return 200, {"status": "Delivered", "id": 1}

    trusted_ep = PeerEndpoint(
        label="trusted-peer",
        base_url="https://127.0.0.1:19999",
        ca_cert_path=cert_trusted["cert_path"],
        cert_sha256=cert_trusted["cert_sha256"],
    )
    with PeerMailHttpsServer(
        bind_ip="127.0.0.1",
        port=0,
        cert_path=cert_srv["cert_path"],
        key_path=cert_srv["key_path"],
        peers=[trusted_ep],
        on_deliver=_on_deliver,
    ) as srv:
        # 1. Untrusted client cert is rejected during mTLS handshake
        rogue_client = PeerMailHttpsClient(
            cert_path=cert_rogue["cert_path"],
            key_path=cert_rogue["key_path"],
            peers=[
                PeerEndpoint(
                    label="srv",
                    base_url=srv.base_url,
                    ca_cert_path=cert_srv["cert_path"],
                    cert_sha256=cert_srv["cert_sha256"],
                )
            ],
            retry_delay=0.0,
        )
        # The server may close during the write, before the client reads the
        # TLS alert. Wait for the real handler to finish before checking delivery.
        httpd = srv._httpd
        assert httpd is not None
        handle = httpd.process_request_thread
        finished = threading.Event()

        def handle_and_signal(request, address):
            handle(request, address)
            finished.set()

        with patch.object(httpd, "process_request_thread", side_effect=handle_and_signal) as handler:
            with pytest.raises(PeerMailDeliveryError) as rogue_exc:
                rogue_client.deliver("srv", {"delivery_id": "d1"})
            assert finished.wait(timeout=5)
            handler.assert_called_once()
        assert seen == []
        assert rogue_exc.value.code in {"NOT_AUTHORIZED", "PEER_DELIVERY_UNCONFIRMED"}
        assert rogue_exc.value.recoverable is False

        # 2. Wrong server cert SHA-256 pin is rejected with NOT_AUTHORIZED
        wrong_pin_client = PeerMailHttpsClient(
            cert_path=cert_trusted["cert_path"],
            key_path=cert_trusted["key_path"],
            peers=[
                PeerEndpoint(
                    label="srv",
                    base_url=srv.base_url,
                    ca_cert_path=cert_srv["cert_path"],
                    cert_sha256="0" * 64,
                )
            ],
            retry_delay=0.0,
        )
        with pytest.raises(PeerMailDeliveryError) as pin_exc:
            wrong_pin_client.deliver("srv", {"delivery_id": "d2"})
        assert pin_exc.value.code == "NOT_AUTHORIZED"
        assert seen == []

        # 3. Trusted client with matching pin succeeds and server resolves peer_label strictly by cert SHA-256
        ok_client = PeerMailHttpsClient(
            cert_path=cert_trusted["cert_path"],
            key_path=cert_trusted["key_path"],
            peers=[
                PeerEndpoint(
                    label="srv",
                    base_url=srv.base_url,
                    ca_cert_path=cert_srv["cert_path"],
                    cert_sha256=cert_srv["cert_sha256"],
                )
            ],
            retry_delay=0.0,
        )
        resp = ok_client.deliver("srv", {"delivery_id": "d3"})
        assert resp["status"] == "Delivered"
        assert len(seen) == 1 and seen[0][0] == "trusted-peer"


def test_handshake_cap_counts_only_unauthenticated_connections(tmp_path: Path) -> None:
    cert_srv = generate_self_signed_ip_cert(tmp_path / "srv.pem", tmp_path / "srv.key", bind_ip="127.0.0.1")
    cert_peer = generate_self_signed_ip_cert(tmp_path / "peer.pem", tmp_path / "peer.key", bind_ip="127.0.0.1")
    seen: list[str] = []

    def _on_deliver(peer_label: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        seen.append(str(payload.get("delivery_id")))
        return 200, {"status": "Delivered", "id": len(seen)}

    with PeerMailHttpsServer(
        bind_ip="127.0.0.1",
        port=0,
        cert_path=cert_srv["cert_path"],
        key_path=cert_srv["key_path"],
        peers=[PeerEndpoint(label="peer", base_url="https://127.0.0.1:19999",
                            ca_cert_path=cert_peer["cert_path"], cert_sha256=cert_peer["cert_sha256"])],
        on_deliver=_on_deliver,
        handshake_timeout=5.0,
        max_pending_handshakes=2,
    ) as srv:
        assert srv._httpd is not None
        slots = srv._httpd.handshake_slots

        def wait_free(count: int) -> None:
            deadline = time.monotonic() + 5.0
            while slots._value != count:  # type: ignore[attr-defined]
                assert time.monotonic() < deadline, f"free handshake slots stayed {slots._value}, expected {count}"  # type: ignore[attr-defined]
                time.sleep(0.01)

        client = PeerMailHttpsClient(
            cert_path=cert_peer["cert_path"],
            key_path=cert_peer["key_path"],
            peers=[PeerEndpoint(label="srv", base_url=srv.base_url,
                                ca_cert_path=cert_srv["cert_path"], cert_sha256=cert_srv["cert_sha256"])],
            retry_delay=0.0,
        )
        peer_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        peer_tls.load_verify_locations(cert_srv["cert_path"])
        peer_tls.load_cert_chain(cert_peer["cert_path"], cert_peer["key_path"])
        held: list[socket.socket] = []
        try:
            # A pinned peer gives its slot back once authenticated: many open
            # peer connections, more than the cap, leave room for the next one.
            for _ in range(5):
                raw = socket.create_connection(("127.0.0.1", srv.bound_port), timeout=5)
                held.append(peer_tls.wrap_socket(raw, server_hostname="127.0.0.1"))
                wait_free(2)
            assert client.deliver("srv", {"delivery_id": "past-open-peers"})["status"] == "Delivered"

            # Connections that never authenticate keep their slots. With both
            # taken, a newcomer is closed at once instead of waiting.
            held.extend(socket.create_connection(("127.0.0.1", srv.bound_port), timeout=5) for _ in range(2))
            wait_free(0)
            started = time.monotonic()
            with socket.create_connection(("127.0.0.1", srv.bound_port), timeout=5) as refused:
                try:
                    data = refused.recv(1)
                except ConnectionResetError:
                    data = b""
            assert data == b"" and time.monotonic() - started < 2.0

            for sock in held[-2:]:
                sock.close()
            wait_free(2)
            assert client.deliver("srv", {"delivery_id": "after-release"})["status"] == "Delivered"
        finally:
            for sock in held:
                sock.close()
    assert seen == ["past-open-peers", "after-release"]


def _peer_client(node_a: _NodeHandle, node_b: _NodeHandle) -> PeerMailHttpsClient:
    """node_a's own client certificate, pointed at node_b, for raw /v1/deliver calls."""
    return PeerMailHttpsClient(
        cert_path=node_a.cert_path,
        key_path=node_a.key_path,
        peers=[
            PeerEndpoint(
                label="peer-b",
                base_url=f"https://127.0.0.1:{node_b.https_port}",
                ca_cert_path=str(node_b.cert_path),
                cert_sha256=node_b.cert_sha256,
            )
        ],
    )


def test_remote_body_image_paths_are_not_read_on_the_receiver(
    mtls_pair: tuple[_NodeHandle, _NodeHandle], tmp_path: Path,
) -> None:
    from PIL import Image

    node_a, node_b = mtls_pair
    node_b.register("ImageTarget", program="claude-code")
    private = tmp_path / "private"
    private.mkdir()
    image = private / "secret.png"
    Image.new("RGB", (4, 4), (200, 10, 10)).save(image)
    not_image = private / "notes.txt"
    not_image.write_text("not an image", encoding="utf-8")

    client = _peer_client(node_a, node_b)
    # Before the fix the image was embedded from this computer's disk and the
    # text file failed the delivery, so the sender could probe paths.
    bodies = [f"see ![x]({image})", f"see ![x]({not_image})", f"see ![x]({private / 'missing.png'})"]
    for body in bodies:
        resp = client.deliver("peer-b", {
            "delivery_id": str(uuid.uuid4()),
            "sender_name": "ImageSender",
            "recipient_name": "ImageTarget",
            "subject": "image path",
            "body_md": body,
        })
        assert resp["status"] == "Delivered"

    inbox = node_b.call(
        "fetch_inbox",
        {"project_key": node_b.project_key, "agent_name": "ImageTarget", "include_bodies": True},
    )
    assert sorted(m["body_md"] for m in inbox) == sorted(bodies)
    assert all(not m.get("attachments") for m in inbox)


def test_remote_delivery_honours_recipient_contact_policy(mtls_pair: tuple[_NodeHandle, _NodeHandle]) -> None:
    node_a, node_b = mtls_pair
    for name in ("BlockedTarget", "ContactsTarget", "OpenGate"):
        node_b.register(name, program="claude-code")
    for name, policy in (("BlockedTarget", "block_all"), ("ContactsTarget", "contacts_only")):
        node_b.call("set_contact_policy", {"project_key": node_b.project_key, "agent_name": name, "policy": policy})
    client = _peer_client(node_a, node_b)

    def deliver(recipient: str) -> dict[str, Any]:
        return client.deliver("peer-b", {
            "delivery_id": str(uuid.uuid4()),
            "sender_name": "PolicySender",
            "recipient_name": recipient,
            "subject": "policy",
            "body_md": "hello",
        })

    with pytest.raises(PeerMailDeliveryError) as blocked:
        deliver("BlockedTarget")
    assert (blocked.value.code, blocked.value.status) == ("CONTACT_BLOCKED", 403)
    with pytest.raises(PeerMailDeliveryError) as required:
        deliver("ContactsTarget")
    assert (required.value.code, required.value.status) == ("CONTACT_REQUIRED", 403)

    # contacts_only admits the remote sender once its shadow identity holds an
    # approved link, as it would a local sender.
    assert deliver("OpenGate")["status"] == "Delivered"
    with sqlite3.connect(node_b.db_path) as conn:
        shadow_id, project_id, stamp = conn.execute(
            "SELECT id, project_id, inception_ts FROM agents WHERE name = 'PolicySender@peer-a'"
        ).fetchone()
        (target_id,) = conn.execute("SELECT id FROM agents WHERE name = 'ContactsTarget'").fetchone()
        conn.execute(
            "INSERT INTO agent_links (a_project_id, a_agent_id, b_project_id, b_agent_id, status, reason,"
            " created_ts, updated_ts) VALUES (?, ?, ?, ?, 'approved', 'test', ?, ?)",
            (project_id, shadow_id, project_id, target_id, stamp, stamp),
        )
    assert deliver("ContactsTarget")["status"] == "Delivered"

    def inbox(name: str) -> list[dict[str, Any]]:
        return node_b.call(
            "fetch_inbox", {"project_key": node_b.project_key, "agent_name": name, "include_bodies": True}
        )

    assert inbox("BlockedTarget") == []
    assert [m["from"] for m in inbox("ContactsTarget")] == ["PolicySender@peer-a"]


def test_duplicate_delivery_id_deduplicates_single_message_and_signal(
    mtls_pair: tuple[_NodeHandle, _NodeHandle],
) -> None:
    node_a, node_b = mtls_pair
    node_b.register("DedupTarget", program="claude-code")

    client = PeerMailHttpsClient(
        cert_path=node_a.cert_path,
        key_path=node_a.key_path,
        peers=[
            PeerEndpoint(
                label="peer-b",
                base_url=f"https://127.0.0.1:{node_b.https_port}",
                ca_cert_path=str(node_b.cert_path),
                cert_sha256=node_b.cert_sha256,
            )
        ],
    )
    dup_id = str(uuid.uuid4())
    payload = {
        "delivery_id": dup_id,
        "sender_name": "DedupSender",
        "recipient_name": "DedupTarget",
        "subject": "Exactly once",
        "body_md": "Retry payload",
    }
    first = client.deliver("peer-b", payload)
    second = client.deliver("peer-b", payload)
    assert first["id"] == second["id"]
    assert second.get("duplicate") is True

    inbox = node_b.call(
        "fetch_inbox",
        {"project_key": node_b.project_key, "agent_name": "DedupTarget", "include_bodies": True},
    )
    assert len(inbox) == 1
    assert len(node_b.signals_for("DedupTarget")) == 1


def test_e2e_remote_rejects_attachments_and_bcc_and_preserves_cc(
    mtls_pair: tuple[_NodeHandle, _NodeHandle], tmp_path: Path
) -> None:
    node_a, node_b = mtls_pair
    node_a.register("PolicySenderA", program="claude-code")
    node_a.register("PolicyLocalGuard", program="claude-code")
    node_b.register("PolicyRemoteB", program="claude-code")

    dummy_file = tmp_path / "note.txt"
    dummy_file.write_text("attachment", encoding="utf-8")

    # 1. Remote attachment_paths rejected BEFORE any local or remote write
    ok_att, err_att = node_a.call_raw(
        "send_message",
        {
            "project_key": node_a.project_key,
            "sender_name": "PolicySenderA",
            "to": ["PolicyLocalGuard", "PolicyRemoteB@peer-b"],
            "subject": "Has attachment",
            "body_md": "Must fail upfront",
            "attachment_paths": [str(dummy_file)],
        },
    )
    assert not ok_att
    assert "attachment_paths" in json.dumps(err_att)

    # 2. Remote bcc rejected BEFORE any local or remote write
    ok_bcc, err_bcc = node_a.call_raw(
        "send_message",
        {
            "project_key": node_a.project_key,
            "sender_name": "PolicySenderA",
            "to": ["PolicyLocalGuard"],
            "bcc": ["PolicyRemoteB@peer-b"],
            "subject": "Has remote bcc",
            "body_md": "Must fail upfront",
        },
    )
    assert not ok_bcc
    assert "bcc" in json.dumps(err_bcc)

    # Confirm zero writes happened to local or remote inbox
    assert node_a.call("fetch_inbox", {"project_key": node_a.project_key, "agent_name": "PolicyLocalGuard"}) == []
    assert node_b.call("fetch_inbox", {"project_key": node_b.project_key, "agent_name": "PolicyRemoteB"}) == []

    # 3. A failed recipient on the same peer does not prevent the CC delivery.
    cc_res = node_a.call(
        "send_message",
        {
            "project_key": node_a.project_key,
            "sender_name": "PolicySenderA",
            "to": ["PolicyLocalGuard"],
            "cc": ["NoPolicyRecipient@peer-b", "PolicyRemoteB@peer-b"],
            "subject": "CC preservation",
            "body_md": "Remote recipient is CC",
        },
    )
    assert cc_res["count"] == 2
    assert [(error["recipient"], error["error"]) for error in cc_res["errors"]] == [
        ("NoPolicyRecipient@peer-b", "RECIPIENT_NOT_FOUND"),
    ]
    inbox_b = node_b.call(
        "fetch_inbox",
        {"project_key": node_b.project_key, "agent_name": "PolicyRemoteB", "include_bodies": True},
    )
    assert len(inbox_b) == 1
    assert inbox_b[0]["kind"] == "cc"


def test_e2e_remote_wake_modes(mtls_pair: tuple[_NodeHandle, _NodeHandle]) -> None:
    node_a, node_b = mtls_pair
    node_a.register("WakeSenderA", program="claude-code")
    node_b.register("WakeToB", program="claude-code")
    node_b.register("WakeCcB", program="claude-code")

    base_args = {
        "project_key": node_a.project_key,
        "sender_name": "WakeSenderA",
        "to": ["WakeToB@peer-b"],
        "cc": ["WakeCcB@peer-b"],
        "body_md": "Cross-machine wake test",
    }

    # Default (wake omitted): wakes both 'to' and 'cc' peer recipients.
    res_default = node_a.call("send_message", {**base_args, "subject": "Default wake"})
    assert res_default["count"] == 2
    assert len(node_b.signals_for("WakeToB")) == 1
    assert len(node_b.signals_for("WakeCcB")) == 1

    # wake="to": wakes 'to' peer recipient only, not 'cc'.
    res_to = node_a.call("send_message", {**base_args, "subject": "Wake to", "wake": "to"})
    assert res_to["count"] == 2
    assert len(node_b.signals_for("WakeToB")) == 2
    assert len(node_b.signals_for("WakeCcB")) == 1

    # wake="none": suppresses signals on both 'to' and 'cc' while still delivering to inboxes.
    res_none = node_a.call("send_message", {**base_args, "subject": "Wake none", "wake": "none"})
    assert res_none["count"] == 2
    assert len(node_b.signals_for("WakeToB")) == 2
    assert len(node_b.signals_for("WakeCcB")) == 1
    assert len(node_b.call("fetch_inbox", {"project_key": node_b.project_key, "agent_name": "WakeToB"})) == 3
    assert len(node_b.call("fetch_inbox", {"project_key": node_b.project_key, "agent_name": "WakeCcB"})) == 3


def test_e2e_ambiguous_inbound_recipient_across_projects_returns_409(
    mtls_pair: tuple[_NodeHandle, _NodeHandle],
) -> None:
    node_a, node_b = mtls_pair
    node_a.register("AmbigSenderA", program="claude-code")
    node_b.register("SharedAgent", program="claude-code", project_key="/work/legacy-p1")
    node_b.register("SharedAgent", program="claude-code", project_key="/work/legacy-p2")

    ok, err = node_a.call_raw(
        "send_message",
        {
            "project_key": node_a.project_key,
            "sender_name": "AmbigSenderA",
            "to": ["SharedAgent@peer-b"],
            "subject": "Ambiguous target",
            "body_md": "Must fail 409",
        },
    )
    assert not ok
    assert "AMBIGUOUS_RECIPIENT" in json.dumps(err)


@pytest.mark.parametrize("self_collision", [False, True])
def test_peer_label_colliding_with_existing_project_slug(tmp_path: Path, self_collision: bool, caplog, monkeypatch) -> None:
    monkeypatch.setenv("AGENTSTACK_MAIL_AGENT_NAME_ENFORCEMENT_MODE", "passthrough")
    node_root = tmp_path / "collide-node"
    node_root.mkdir()
    db_path = node_root / "storage.sqlite3"
    (mcp_port, https_port, peer_port) = _free_ports(3)
    cert_a = generate_self_signed_ip_cert(node_root / "a.pem", node_root / "a.key", bind_ip="127.0.0.1")
    cert_b = generate_self_signed_ip_cert(node_root / "b.pem", node_root / "b.key", bind_ip="127.0.0.1")

    # Pre-seed DB with a local project whose slug is 'peer-collide'
    from agentstack_mail.app import build_mcp_server
    from agentstack_mail.config import clear_settings_cache
    from agentstack_mail.db import reset_database_state
    from fastmcp import Client
    import asyncio

    prev_env = {k: os.environ.get(k) for k in ("AGENTSTACK_MAIL_DATABASE_URL", "AGENTSTACK_MAIL_STORAGE_ROOT", "AGENTSTACK_MAIL_ENV_FILE", "AGENTSTACK_MAIL_NOTIFICATIONS_ENABLED")}
    try:
        os.environ["AGENTSTACK_MAIL_ENV_FILE"] = str(node_root / "missing.env")
        os.environ["AGENTSTACK_MAIL_DATABASE_URL"] = f"sqlite+aiosqlite:///{db_path}"
        os.environ["AGENTSTACK_MAIL_STORAGE_ROOT"] = str(node_root / "archive")
        os.environ["AGENTSTACK_MAIL_NOTIFICATIONS_ENABLED"] = "false"
        reset_database_state()
        clear_settings_cache()

        async def _seed_project() -> str:
            mcp = build_mcp_server()
            async with Client(mcp) as client:
                res = await client.call_tool("ensure_project", {"human_key": "/peer-collide"})
                data = res.structured_content
                if isinstance(data, dict) and "result" in data:
                    data = data["result"]
                return str(data["slug"])

        slug = asyncio.run(_seed_project())
        assert slug == "peer-collide"

        # Only a remote peer collision stops startup.
        cfg_path = node_root / "peer-mail.json"
        cfg_path.write_text(
            json.dumps(
                {
                    "enabled": True,
                    "self_label": slug.upper() if self_collision else "machine-a",
                    "bind_ip": "127.0.0.1",
                    "https_port": https_port,
                    "tls_cert_path": cert_a["cert_path"],
                    "tls_key_path": cert_a["key_path"],
                    "peers": {
                        ("machine-b" if self_collision else slug): {
                            "base_url": f"https://127.0.0.1:{peer_port}",
                            "ca_cert_path": cert_b["cert_path"],
                            "cert_sha256": cert_b["cert_sha256"],
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        runtime = PeerMailRuntime(load_peer_mail_config(cfg_path), db_path=db_path)

        async def _boot_colliding() -> None:
            mcp = build_mcp_server(peer_mail_runtime=runtime)
            async with Client(mcp) as client:
                assert self_collision and runtime.is_running
                local, other = "/local-project", "/peer-collide"
                for key in (local, other):
                    await client.call_tool("ensure_project", {"human_key": key})
                    await client.call_tool("register_agent", dict(project_key=key, name="SameName",
                                                                  program="codex", model="fixture"))
                await client.call_tool("register_agent", dict(project_key=local, name="TestSender",
                                                              program="codex", model="fixture"))
                contact = dict(from_agent="TestSender", to_agent="SameName")
                await client.call_tool("request_contact", dict(contact, project_key=local, to_project=other))
                await client.call_tool("respond_contact", dict(contact, project_key=other, from_project=local, accept=True))
                args = dict(project_key=local, sender_name="TestSender", subject="Test", body_md="Test")
                denied = await client.call_tool("send_message", dict(args, to=["SameName@peer-collide"]),
                                                raise_on_error=False)
                assert denied.is_error and "Ambiguous" in str(denied.content)
                assert "project:peer-collide#SameName" in str(denied.content)
                for address, expected in (("SameName", local), ("project:peer-collide#SameName", other)):
                    result = await client.call_tool("send_message", dict(args, to=[address]))
                    data = result.structured_content
                    assert data.get("result", data)["deliveries"][0]["project"] == expected

        if self_collision:
            asyncio.run(_boot_colliding())
            assert caplog.text.count("collides with a project slug") == 1
        else:
            with pytest.raises(RuntimeError, match="collides with existing local project slug"):
                asyncio.run(_boot_colliding())
        assert not runtime.is_running
    finally:
        reset_database_state()
        clear_settings_cache()
        for k, v in prev_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


@pytest.fixture
def partial_peer_network(tmp_path: Path):
    # Keep TCP open without answering TLS, as when a tunnel to a sleeping peer stalls.
    mcp_port, https_port = _free_ports(2)
    cert_a = generate_self_signed_ip_cert(tmp_path / "a.pem", tmp_path / "a.key", bind_ip="127.0.0.1")
    cert_b = generate_self_signed_ip_cert(tmp_path / "b.pem", tmp_path / "b.key", bind_ip="127.0.0.1")
    cert_down = generate_self_signed_ip_cert(tmp_path / "down.pem", tmp_path / "down.key", bind_ip="127.0.0.1")
    received: list[str] = []
    release_receipt = threading.Event()

    def on_deliver(peer_label: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        assert payload["delivery_id"]
        recipient = payload["recipient_name"]
        received.append(recipient)
        if recipient == "AwaitingReceipt":
            release_receipt.wait(timeout=8)
        return 200, {"status": "Delivered", "id": len(received)}

    healthy_peer = PeerMailHttpsServer(
        bind_ip="127.0.0.1",
        port=0,
        cert_path=cert_b["cert_path"],
        key_path=cert_b["key_path"],
        peers=[
            PeerEndpoint("host-a", f"https://127.0.0.1:{https_port}", cert_a["cert_path"], cert_a["cert_sha256"])
        ],
        on_deliver=on_deliver,
    )
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sleeping_peer, healthy_peer:
        sleeping_peer.bind(("127.0.0.1", 0))
        sleeping_peer.listen()
        sleeping_peer.settimeout(8)
        (tmp_path / "peer-mail.json").write_text(
            json.dumps(
                {
                    "enabled": True,
                    "self_label": "host-a",
                    "bind_ip": "127.0.0.1",
                    "https_port": https_port,
                    "tls_cert_path": cert_a["cert_path"],
                    "tls_key_path": cert_a["key_path"],
                    "timeout_seconds": 10.0,
                    "retry_delay_seconds": 1.0,
                    "peers": {
                        "peer-down": {
                            "base_url": f"https://127.0.0.1:{sleeping_peer.getsockname()[1]}",
                            "ca_cert_path": cert_down["cert_path"],
                            "cert_sha256": cert_down["cert_sha256"],
                        },
                        "peer-up": {
                            "base_url": healthy_peer.base_url,
                            "ca_cert_path": cert_b["cert_path"],
                            "cert_sha256": cert_b["cert_sha256"],
                        },
                    },
                }
            ),
            encoding="utf-8",
        )

        node = _start_mail_node(
            tmp_path,
            label="host-a",
            mcp_port=mcp_port,
            https_port=https_port,
            project_key="/work/partial-proj",
            cert_path=Path(cert_a["cert_path"]),
            key_path=Path(cert_a["key_path"]),
            cert_sha256=cert_a["cert_sha256"],
            dashboard_url=f"http://127.0.0.1:{mcp_port}",
            roster=[],
        )
        try:
            yield node, sleeping_peer, received
        finally:
            release_receipt.set()
            if node.proc.poll() is None:
                node.proc.terminate()
                try:
                    node.proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    node.proc.kill()
                    node.proc.wait(timeout=5)


def test_mixed_local_and_unreachable_peer_preserves_local_delivery(partial_peer_network) -> None:
    node, sleeping_peer, received = partial_peer_network
    sender = node.register("PartialSender")
    recipient = node.register("PartialLocalRcpt")
    # Use the Codex proxy's default 10-second HTTP transport timeout.
    client = AgentMailClient(HttpJsonRpcTransport(node.mcp_url))
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(
            client.send_message,
            project_key=node.project_key,
            agent_name=sender["name"],
            registration_token=sender["registration_token"],
            to=[
                recipient["name"], "Ghost@peer-down", "Other@peer-down",
                "Third@peer-down", "Available@peer-up",
            ],
            subject="Mixed partial",
            body_md="Keep local receipt",
        )
        connection, _ = sleeping_peer.accept()
        with connection:
            inbox = client.fetch_inbox(
                project_key=node.project_key,
                agent_name=recipient["name"],
                registration_token=recipient["registration_token"],
                include_bodies=True,
            )
            assert len(inbox) == 1
            assert inbox[0]["subject"] == "Mixed partial"
            assert inbox[0]["body_md"] == "Keep local receipt"
            result = pending.result()

    assert result["count"] == 2
    assert result["deliveries"][0]["project"] == node.project_key
    assert result["deliveries"][0]["payload"]["to"] == [recipient["name"]]
    assert result["deliveries"][1]["payload"]["to"] == ["Available@peer-up"]
    assert received == ["Available"]
    assert [(error["recipient"], error["error"]) for error in result["errors"]] == [
        ("Ghost@peer-down", "PEER_UNREACHABLE"),
        ("Other@peer-down", "PEER_UNREACHABLE"),
        ("Third@peer-down", "PEER_UNREACHABLE"),
    ]
    # The worker stops sending to this peer after the first recipient fails to connect.
    sleeping_peer.setblocking(False)
    retry, _ = sleeping_peer.accept()
    retry.close()
    with pytest.raises(BlockingIOError):
        sleeping_peer.accept()


@pytest.mark.parametrize("local_conflict", [False, True], ids=["keep-receipt", "zero-confirmed"])
def test_peer_deadline_reports_confirmed_unconfirmed_and_unsent(partial_peer_network, local_conflict: bool) -> None:
    node, _, received = partial_peer_network
    sender = node.register("DeadlineSender")
    recipients = ["Available@peer-up", "AwaitingReceipt@peer-up", "NeverSent@peer-up"]
    if local_conflict:
        local = node.register("BlockedLocal")
        paths = node.call(
            "file_reservation_paths",
            {
                "project_key": node.project_key,
                "agent_name": local["name"],
                "paths": [f"agents/{local['name']}/inbox/**"],
            },
        )
        assert len(paths["granted"]) == 1
        recipients[0] = local["name"]

    result = node.call(
        "send_message",
        {
            "project_key": node.project_key,
            "sender_name": sender["name"],
            "to": recipients,
            "subject": "Peer deadline",
            "body_md": "Keep confirmed receipts",
        },
    )
    if local_conflict:
        assert result["count"] == 0
        assert result["deliveries"] == []
        assert received == ["AwaitingReceipt"]
        assert {error["error"] for error in result["errors"]} == {
            "FILE_RESERVATION_CONFLICT", "PEER_DELIVERY_UNCONFIRMED", "PEER_DELIVERY_NOT_SENT",
        }
    else:
        assert result["count"] == 1
        assert result["deliveries"][0]["payload"]["to"] == ["Available@peer-up"]
        assert received == ["Available", "AwaitingReceipt"]

    remote_errors = [(error["recipient"], error["error"], error["recoverable"])
                     for error in result["errors"] if error["project"] == "peer:peer-up"]
    assert remote_errors == [
        ("AwaitingReceipt@peer-up", "PEER_DELIVERY_UNCONFIRMED", False),
        ("NeverSent@peer-up", "PEER_DELIVERY_NOT_SENT", True),
    ]


def test_mixed_reply_counts_only_confirmed_deliveries(partial_peer_network) -> None:
    node, _, received = partial_peer_network
    author = node.register("OriginalAuthor")
    replier = node.register("ReplyAuthor")
    original = node.call(
        "send_message",
        {
            "project_key": node.project_key,
            "sender_name": author["name"],
            "to": [replier["name"]],
            "subject": "Original message",
            "body_md": "Please reply",
            "thread_id": "reply-check",
        },
    )["deliveries"][0]["payload"]
    reservation = node.call(
        "file_reservation_paths",
        {
            "project_key": node.project_key,
            "agent_name": author["name"],
            "paths": [f"agents/{author['name']}/inbox/**"],
        },
    )
    assert len(reservation["granted"]) == 1

    reply = node.call(
        "reply_message",
        {
            "project_key": node.project_key,
            "message_id": original["id"],
            "sender_name": replier["name"],
            "to": [author["name"], "AwaitingReceipt@peer-up"],
            "body_md": "Mixed reply",
        },
    )
    assert received == ["AwaitingReceipt"]
    assert reply["reply_to"] == original["id"]
    assert reply["thread_id"] == original["thread_id"]
    assert reply["count"] == 0
    assert reply["deliveries"] == []
    assert {(error["project"], error["error"]) for error in reply["errors"]} == {
        (node.project_key, "FILE_RESERVATION_CONFLICT"),
        ("peer:peer-up", "PEER_DELIVERY_UNCONFIRMED"),
    }


# ---------------------------------------------------------------------------
# 5. Auto-Load, Default-OFF, Broadcast & Dashboard Isolation
# ---------------------------------------------------------------------------


def test_default_off_autoload_and_env_disable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    db_path = tmp_path / "storage.sqlite3"
    db_url = f"sqlite+aiosqlite:///{db_path}"
    peer_cfg_path = tmp_path / "peer-mail.json"

    # Absent -> default OFF
    monkeypatch.delenv("AGENTSTACK_MAIL_PEER_CONFIG", raising=False)
    assert discover_default_peer_config(db_url) is None
    assert mail_cli._resolve_peer_mail_config(None, database_url=db_url) is None

    # CLI init-tls produces ECDSA P-256 cert with BOTH serverAuth + clientAuth and 0600 key
    cert_path = tmp_path / "peer.pem"
    key_path = tmp_path / "peer.key"
    rc = peer_mail_cli.main(["init-tls", "--cert", str(cert_path), "--key", str(key_path), "--bind-ip", "127.0.0.1"])
    assert rc == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert cli_out["cert_sha256"] == cert_sha256_fingerprint(cert_path)
    assert (key_path.stat().st_mode & 0o777) == 0o600
    loaded_cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
    eku = loaded_cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    assert ExtendedKeyUsageOID.SERVER_AUTH in eku
    assert ExtendedKeyUsageOID.CLIENT_AUTH in eku

    # enabled: false -> stays OFF
    peer_cfg_path.write_text(
        json.dumps(
            {
                "enabled": False,
                "self_label": "machine-a",
                "bind_ip": "127.0.0.1",
                "https_port": 18766,
                "tls_cert_path": str(cert_path),
                "tls_key_path": str(key_path),
                "peers": {},
            }
        ),
        encoding="utf-8",
    )
    assert discover_default_peer_config(db_url) is None
    assert mail_cli._resolve_peer_mail_config(None, database_url=db_url) is None

    # enabled: true -> auto-loads
    peer_cfg_path.write_text(
        json.dumps(
            {
                "enabled": True,
                "self_label": "machine-a",
                "bind_ip": "127.0.0.1",
                "https_port": 18766,
                "tls_cert_path": str(cert_path),
                "tls_key_path": str(key_path),
                "peers": {},
            }
        ),
        encoding="utf-8",
    )
    assert discover_default_peer_config(db_url) == peer_cfg_path
    assert mail_cli._resolve_peer_mail_config(None, database_url=db_url) == str(peer_cfg_path)
    cfg = load_peer_mail_config(peer_cfg_path)
    assert cfg.self_label == "machine-a"

    # Explicit disable via AGENTSTACK_MAIL_PEER_CONFIG=off / false / 0
    for val in ("off", "OFF", "false", "0"):
        monkeypatch.setenv("AGENTSTACK_MAIL_PEER_CONFIG", val)
        assert mail_cli._resolve_peer_mail_config(None, database_url=db_url) is None

    # parse_peer_address only matches known_labels
    assert parse_peer_address("Beta@machine-b", {"machine-b"}) == ("Beta", "machine-b")
    assert parse_peer_address("@Beta@MACHINE-B", {"machine-b"}) == ("Beta", "machine-b")
    assert parse_peer_address("LocalBob@other-proj", {"machine-b"}) is None


def test_broadcast_skips_peer_mail_shadow_agents(mtls_pair: tuple[_NodeHandle, _NodeHandle]) -> None:
    node_a, node_b = mtls_pair
    node_a.register("BcastRemoteSender", program="claude-code")
    node_b.register("BcastLocalOne", program="claude-code")
    node_b.register("BcastLocalTwo", program="claude-code")

    # Create a shadow row BcastRemoteSender@peer-a on node_b by delivering a remote message
    node_a.call(
        "send_message",
        {
            "project_key": node_a.project_key,
            "sender_name": "BcastRemoteSender",
            "to": ["BcastLocalOne@peer-b"],
            "subject": "Seed shadow",
            "body_md": "Hello",
        },
    )

    bcast_res = node_b.call(
        "send_message",
        {
            "project_key": node_b.project_key,
            "sender_name": "BcastLocalOne",
            "to": [],
            "broadcast": True,
            "cc": ["BcastLocalOne@peer-b"],
            "subject": "Local broadcast",
            "body_md": "Local agents only",
        },
    )
    assert bcast_res["count"] == 1
    assert bcast_res["deliveries"][0]["payload"]["cc"] == ["BcastLocalOne"]
    recipients = bcast_res["deliveries"][0]["payload"]["to"]
    assert "BcastLocalTwo" in recipients
    assert not any("@peer-a" in r for r in recipients)


def test_dashboard_queries_exclude_peer_mail_shadow_agents(
    mtls_pair: tuple[_NodeHandle, _NodeHandle], monkeypatch: pytest.MonkeyPatch
) -> None:
    node_a, node_b = mtls_pair
    from dashboard import server as dash_server

    node_a.register("ShadowQueryA", program="claude-code")
    node_b.register("ShadowQueryB", program="claude-code")
    send_res = node_a.call(
        "send_message",
        {
            "project_key": node_a.project_key,
            "sender_name": "ShadowQueryA",
            "to": ["ShadowQueryB@peer-b"],
            "subject": "Shadow query seed",
            "body_md": "Seed peer-mail shadow row",
        },
    )
    assert send_res["count"] == 1

    monkeypatch.setattr(dash_server, "DB_PATH", str(node_b.db_path))
    monkeypatch.setattr(dash_server, "PROJECT_KEY", node_b.project_key)
    monkeypatch.setattr(dash_server, "tmux_state", lambda: {})
    monkeypatch.setattr(dash_server, "_codex_app_runtimes", lambda: {})
    monkeypatch.setattr(dash_server, "_INSTANCE_SCOPE", None)
    dash_server._HIST_CACHE.clear()

    with sqlite3.connect(str(node_b.db_path)) as con:
        con.row_factory = sqlite3.Row
        # Confirm shadow row actually exists in DB
        shadow_names = [
            r["name"]
            for r in con.execute("SELECT name FROM agents WHERE program = 'peer-mail'").fetchall()
        ]
        assert "ShadowQueryA@peer-a" in shadow_names
        regs = dash_server._mail_registrations(con)
        for sname in shadow_names:
            assert sname not in regs

    for sname in shadow_names:
        assert dash_server.lookup_agent(sname) is None

    agents = dash_server.build_agents(history_days=None, defer_history=True)
    agent_names = {a["name"] for a in agents}
    assert "ShadowQueryB" in agent_names
    for sname in shadow_names:
        assert sname not in agent_names

    # Telemetry / history still shows inbound mail sender "ShadowQueryA@peer-a" while alive_agents excludes shadow rows
    old_ts = (datetime.now(timezone.utc) - timedelta(hours=48)).isoformat()
    with sqlite3.connect(str(node_b.db_path)) as con, con:
        con.execute("UPDATE agents SET inception_ts = ? WHERE name = 'ShadowQueryB'", (old_ts,))
    hist = dash_server.agent_history_payload("ShadowQueryB", hours=24)
    assert hist["ok"] is True
    assert "ShadowQueryB" in hist["initial_state"]["alive_agents"]
    assert any(ev.get("sender") == "ShadowQueryA@peer-a" for ev in hist["events"])
    shadow_hist = dash_server.agent_history_payload("ShadowQueryA@peer-a", hours=24)
    assert shadow_hist["ok"] is False


# ---------------------------------------------------------------------------
# 6. Harness Script Guardrails & Opt-In Loopback E2E
# ---------------------------------------------------------------------------


def test_harness_script_syntax_and_guardrails(tmp_path: Path) -> None:
    # Bash syntax check
    syn = subprocess.run(["bash", "-n", str(HARNESS_SCRIPT)], capture_output=True, text=True)
    assert syn.returncode == 0, syn.stderr

    # Bash 3.2 empty-array expansion safety check
    script_text = HARNESS_SCRIPT.read_text(encoding="utf-8")
    assert not re.search(r'"\$\{[A-Za-z_][A-Za-z0-9_]*\[@\]\}"', script_text)

    fake_home = tmp_path / "fakehome"
    fake_home.mkdir()
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(fake_home),
        "AGENTSTACK_PYTHON": sys.executable,
        "AGENTSTACK_LABEL_PREFIX": "org.agentstack.test.peermail",
    }

    # Refuse live ~/.agentstack overlap
    r_live = subprocess.run(
        [
            "bash",
            str(HARNESS_SCRIPT),
            "init-pair",
            "--dir-a",
            str(fake_home / ".agentstack" / "pm-a"),
            "--dir-b",
            str(tmp_path / "pm-b"),
            "--https-port-a",
            "19101",
            "--mcp-port-a",
            "19102",
            "--https-port-b",
            "19103",
            "--mcp-port-b",
            "19104",
        ],
        env=env,
        capture_output=True,
        text=True,
    )
    assert r_live.returncode != 0
    assert ".agentstack" in r_live.stderr

    # Refuse repo root overlap
    r_repo = subprocess.run(
        [
            "bash",
            str(HARNESS_SCRIPT),
            "init-pair",
            "--dir-a",
            str(REPO_ROOT / "pm-should-fail"),
            "--dir-b",
            str(tmp_path / "pm-b2"),
            "--https-port-a",
            "19111",
            "--mcp-port-a",
            "19112",
            "--https-port-b",
            "19113",
            "--mcp-port-b",
            "19114",
        ],
        env=env,
        capture_output=True,
        text=True,
    )
    assert r_repo.returncode != 0
    assert "repository root" in r_repo.stderr

    # Refuse live ports 8765 / 8770 / 8791 / 18765 / 18766 / 18767 / 8781 / 9443
    for live_port in ("8765", "8770", "8791", "18765", "18766", "18767", "8781", "9443"):
        r_port = subprocess.run(
            [
                "bash",
                str(HARNESS_SCRIPT),
                "init-pair",
                "--dir-a",
                str(tmp_path / f"p-a-{live_port}"),
                "--dir-b",
                str(tmp_path / f"p-b-{live_port}"),
                "--https-port-a",
                live_port,
                "--mcp-port-a",
                "19122",
                "--https-port-b",
                "19123",
                "--mcp-port-b",
                "19124",
            ],
            env=env,
            capture_output=True,
            text=True,
        )
        assert r_port.returncode != 0
        assert "live service port" in r_port.stderr

    # Refuse wildcard bind IP
    r_wild = subprocess.run(
        [
            "bash",
            str(HARNESS_SCRIPT),
            "init-pair",
            "--dir-a",
            str(tmp_path / "w-a"),
            "--dir-b",
            str(tmp_path / "w-b"),
            "--bind-ip",
            "0.0.0.0",
            "--https-port-a",
            "19131",
            "--mcp-port-a",
            "19132",
            "--https-port-b",
            "19133",
            "--mcp-port-b",
            "19134",
        ],
        env=env,
        capture_output=True,
        text=True,
    )
    assert r_wild.returncode != 0
    assert "wildcard" in r_wild.stderr.lower()

    # Refuse unmarked directory cleanup
    unmarked = tmp_path / "unmarked-dir"
    unmarked.mkdir()
    r_clean = subprocess.run(
        ["bash", str(HARNESS_SCRIPT), "cleanup", "--state-dir", str(unmarked)],
        env=env,
        capture_output=True,
        text=True,
    )
    assert r_clean.returncode != 0
    assert "ownership marker" in r_clean.stderr
    assert unmarked.is_dir()


@pytest.mark.skipif(
    os.environ.get("ORRERY_RUN_PEER_MAIL_LOOPBACK_E2E") != "1",
    reason="opt-in 2-server subprocess loopback E2E (set ORRERY_RUN_PEER_MAIL_LOOPBACK_E2E=1)",
)
def test_isolated_pair_script_loopback_e2e(tmp_path: Path) -> None:
    fake_home = tmp_path / "loopback-home"
    fake_home.mkdir()
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(fake_home),
        "AGENTSTACK_PYTHON": sys.executable,
        "AGENTSTACK_LABEL_PREFIX": "org.agentstack.test.peermail",
    }
    res = subprocess.run(
        ["bash", str(HARNESS_SCRIPT), "self-test-loopback"],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    payload = json.loads(res.stdout)
    assert payload == {"ok": True, "self_test_loopback": "passed"}


@pytest.mark.parametrize("program", ["claude-code", "codex", "dsh", "hermes", "antigravity"])
def test_self_label_routes_local_cc_alongside_peer(mtls_pair, tmp_path, program):
    local, remote = mtls_pair
    tag = program.replace("-", "").title()
    sender = local.register("Sender" + tag, program=program)
    copy = local.register("Copy" + tag)["name"]
    target = remote.register("Target" + tag)["name"]
    proxy = AgentStackProxy(IdentityStore(tmp_path / "ids"), SnapshotStore(tmp_path / "snap.json"),
                            AgentMailClient(HttpJsonRpcTransport(local.mcp_url)))
    session = proxy.bind_direct(agent_name=sender["name"], project_key=local.project_key,
                                owner_token=sender["registration_token"], program=program)["session_id"]
    for direct in (True, False):
        args = dict(to=[target + "@peer-b"], cc=[copy + "@PEER-A"], subject=str(direct), body_md="Test")
        if direct:
            result = local.call("send_message", dict(args, project_key=local.project_key,
                                                      sender_name=sender["name"]))
        else:
            result = proxy.send_message(session, **args)
        assert result["count"] == 2 and "errors" not in result
        assert result["deliveries"][0]["payload"]["cc"] == [copy]
    for node, name in [(local, copy), (remote, target)]:
        inbox = node.call("fetch_inbox", dict(project_key=node.project_key, agent_name=name))
        assert sorted(m["subject"] for m in inbox) == ["False", "True"]


def test_self_label_bcc_reply_and_bad_addresses(mtls_pair):
    node, other = mtls_pair
    ok, error = node.call_raw("ensure_project", {"human_key": "/peer-a"})
    assert not ok and "collides with the local machine label" in str(error)
    sender = node.register("LabelSender")["name"]
    local = node.register("LabelLocal")["name"]
    blind = node.register("LabelBlind")["name"]
    remote = other.register("LabelRemote")["name"]
    args = dict(project_key=node.project_key, sender_name=sender, subject="Routing", body_md="Test")
    result = node.call("send_message", dict(args, to=["@" + local + "@peer-a"],
                                            bcc=[blind + "@peer-a"]))
    assert result["count"] == 1
    original = result["deliveries"][0]["payload"]
    assert original["to"] == [local]
    assert len(node.call("fetch_inbox", dict(project_key=node.project_key, agent_name=blind))) == 1
    reply = node.call("reply_message", dict(project_key=node.project_key, sender_name=local,
                       message_id=original["id"], body_md="Reply", to=[sender + "@peer-a"],
                       cc=[remote + "@peer-b"]))
    assert reply["count"] == 2
    for invalid in ("LabelLocal@wrong", "@LabelLocal@wrong"):
        ok, error = node.call_raw("send_message", dict(args, to=[remote + "@peer-b"], cc=[invalid]))
        assert not ok and "Machine labels: peer-a, peer-b" in str(error)
    assert len(other.call("fetch_inbox", dict(project_key=other.project_key, agent_name=remote))) == 1


def test_peer_only_send_and_reply_refresh_sender_activity(
    mtls_pair: tuple[_NodeHandle, _NodeHandle],
) -> None:
    a, b = mtls_pair
    sender = a.register("ActivitySender")["name"]
    recipient = b.register("ActivityRecipient")["name"]

    def activity(node: _NodeHandle, name: str) -> str:
        return node.call("whois", {
            "project_key": node.project_key, "agent_name": name, "include_recent_commits": False,
        })["last_active_ts"]

    before_send = activity(a, sender)
    a.call("send_message", {
        "project_key": a.project_key, "sender_name": sender, "to": [f"{recipient}@peer-b"],
        "subject": "activity", "body_md": "request",
    })
    inbox = b.call("fetch_inbox", {"project_key": b.project_key, "agent_name": recipient})
    before_reply = activity(b, recipient)
    b.call("reply_message", {
        "project_key": b.project_key, "sender_name": recipient,
        "message_id": inbox[0]["id"], "body_md": "reply",
    })
    assert (activity(a, sender) > before_send, activity(b, recipient) > before_reply) == (True, True)


def test_cross_machine_send_assigns_unique_thread_id_and_preserves_explicit_and_local(
    mtls_pair: tuple[_NodeHandle, _NodeHandle],
) -> None:
    node_a, node_b = mtls_pair
    sender_a = node_a.register("ThreadSenderA")["name"]
    local_a = node_a.register("ThreadLocalA")["name"]
    pad_a = node_a.register("ThreadPadA")["name"]
    remote_b = node_b.register("ThreadRemoteB")["name"]
    pad_b = node_b.register("ThreadPadB")["name"]
    # Offset message IDs so peer-b's auto-increment IDs collide with unrelated rows on peer-a.
    for i in range(6):
        node_a.call("send_message", {
            "project_key": node_a.project_key, "sender_name": sender_a,
            "to": [pad_a], "subject": f"pad-a-{i}", "body_md": "pad",
        })
    for i in range(2):
        node_b.call("send_message", {
            "project_key": node_b.project_key, "sender_name": remote_b,
            "to": [pad_b], "subject": f"pad-b-{i}", "body_md": "pad",
        })

    def _msg_by_subject(node: _NodeHandle, agent: str, subject: str) -> dict[str, Any]:
        inbox = node.call("fetch_inbox", {
            "project_key": node.project_key, "agent_name": agent, "include_bodies": True,
        })
        return next(m for m in inbox if m["subject"] == subject)

    tid_re = re.compile(r"^peer-[0-9a-f]{16}$")

    # 1. Pure-remote send without thread_id generates a peer-<hex> thread_id shared by reply.
    pure = node_a.call("send_message", {
        "project_key": node_a.project_key, "sender_name": sender_a,
        "to": [f"{remote_b}@peer-b"], "subject": "pure-auto", "body_md": "request",
    })
    pure_tid = pure["deliveries"][0]["payload"]["thread_id"]
    assert isinstance(pure_tid, str) and tid_re.fullmatch(pure_tid)
    recv_pure = _msg_by_subject(node_b, remote_b, "pure-auto")
    assert recv_pure["thread_id"] == pure_tid
    assert str(recv_pure["id"]) != pure_tid
    node_b.call("reply_message", {
        "project_key": node_b.project_key, "sender_name": remote_b,
        "message_id": recv_pure["id"], "body_md": "pure-reply",
    })
    reply_pure = _msg_by_subject(node_a, sender_a, "Re: pure-auto")
    assert reply_pure["thread_id"] == pure_tid

    # 2. Mixed local+remote send without thread_id assigns one shared peer-<hex> thread_id.
    mixed = node_a.call("send_message", {
        "project_key": node_a.project_key, "sender_name": sender_a,
        "to": [local_a, f"{remote_b}@peer-b"], "subject": "mixed-auto", "body_md": "request",
    })
    assert mixed["count"] == 2
    local_mixed_tid = mixed["deliveries"][0]["payload"]["thread_id"]
    remote_mixed_tid = mixed["deliveries"][1]["payload"]["thread_id"]
    assert isinstance(local_mixed_tid, str) and tid_re.fullmatch(local_mixed_tid)
    assert local_mixed_tid == remote_mixed_tid
    assert local_mixed_tid != pure_tid
    assert _msg_by_subject(node_a, local_a, "mixed-auto")["thread_id"] == local_mixed_tid
    recv_mixed = _msg_by_subject(node_b, remote_b, "mixed-auto")
    assert recv_mixed["thread_id"] == local_mixed_tid
    node_b.call("reply_message", {
        "project_key": node_b.project_key, "sender_name": remote_b,
        "message_id": recv_mixed["id"], "body_md": "mixed-reply",
    })
    assert _msg_by_subject(node_a, sender_a, "Re: mixed-auto")["thread_id"] == local_mixed_tid

    # 3. Explicit thread_id stays untouched for pure-remote and mixed sends.
    explicit_pure = node_a.call("send_message", {
        "project_key": node_a.project_key, "sender_name": sender_a,
        "to": [f"{remote_b}@peer-b"], "subject": "pure-explicit", "body_md": "req",
        "thread_id": "req-custom-77",
    })
    assert explicit_pure["deliveries"][0]["payload"]["thread_id"] == "req-custom-77"
    recv_exp_pure = _msg_by_subject(node_b, remote_b, "pure-explicit")
    assert recv_exp_pure["thread_id"] == "req-custom-77"
    node_b.call("reply_message", {
        "project_key": node_b.project_key, "sender_name": remote_b,
        "message_id": recv_exp_pure["id"], "body_md": "reply",
    })
    assert _msg_by_subject(node_a, sender_a, "Re: pure-explicit")["thread_id"] == "req-custom-77"

    explicit_mixed = node_a.call("send_message", {
        "project_key": node_a.project_key, "sender_name": sender_a,
        "to": [local_a, f"{remote_b}@peer-b"], "subject": "mixed-explicit", "body_md": "req",
        "thread_id": "req-mixed-88",
    })
    assert [d["payload"]["thread_id"] for d in explicit_mixed["deliveries"]] == [
        "req-mixed-88", "req-mixed-88",
    ]
    assert _msg_by_subject(node_a, local_a, "mixed-explicit")["thread_id"] == "req-mixed-88"
    assert _msg_by_subject(node_b, remote_b, "mixed-explicit")["thread_id"] == "req-mixed-88"

    # 4. Local-only send without thread_id stays None.
    local_only = node_a.call("send_message", {
        "project_key": node_a.project_key, "sender_name": sender_a,
        "to": [local_a], "subject": "local-only", "body_md": "local",
    })
    assert local_only["deliveries"][0]["payload"]["thread_id"] is None
    assert _msg_by_subject(node_a, local_a, "local-only")["thread_id"] is None

    # 5. Re-delivering the same delivery_id with a generated thread_id deduplicates cleanly.
    client = PeerMailHttpsClient(
        cert_path=node_a.cert_path,
        key_path=node_a.key_path,
        peers=[PeerEndpoint(
            label="peer-b",
            base_url=f"https://127.0.0.1:{node_b.https_port}",
            ca_cert_path=str(node_b.cert_path),
            cert_sha256=node_b.cert_sha256,
        )],
    )
    dup_id = str(uuid.uuid4())
    dup_payload = {
        "delivery_id": dup_id,
        "sender_name": sender_a,
        "recipient_name": remote_b,
        "subject": "dup-thread",
        "body_md": "once",
        "thread_id": pure_tid,
    }
    first = client.deliver("peer-b", dup_payload)
    second = client.deliver("peer-b", dup_payload)
    assert first["id"] == second["id"]
    assert second.get("duplicate") is True
    dup_matches = [
        m for m in node_b.call("fetch_inbox", {
            "project_key": node_b.project_key, "agent_name": remote_b,
        }) if m["subject"] == "dup-thread"
    ]
    assert len(dup_matches) == 1 and dup_matches[0]["thread_id"] == pure_tid


def test_multi_peer_send_shares_single_thread_id_and_handles_legacy_receiver(tmp_path: Path) -> None:
    mcp_port, https_port = _free_ports(2)
    cert_a = generate_self_signed_ip_cert(tmp_path / "a.pem", tmp_path / "a.key", bind_ip="127.0.0.1")
    cert_1 = generate_self_signed_ip_cert(tmp_path / "p1.pem", tmp_path / "p1.key", bind_ip="127.0.0.1")
    cert_2 = generate_self_signed_ip_cert(tmp_path / "p2.pem", tmp_path / "p2.key", bind_ip="127.0.0.1")
    seen: list[tuple[str, dict[str, Any]]] = []
    lock = threading.Lock()
    host_ep = [PeerEndpoint("host-a", f"https://127.0.0.1:{https_port}", cert_a["cert_path"], cert_a["cert_sha256"])]

    def _make_handler(label: str, *, echo_thread_id: bool):
        def on_deliver(_peer_label: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
            with lock:
                seen.append((label, dict(payload)))
                msg_id = len(seen)
            # Older receivers omit thread_id from the HTTP 200 delivery receipt.
            resp: dict[str, Any] = {"status": "Delivered", "id": msg_id}
            if echo_thread_id and "thread_id" in payload:
                resp["thread_id"] = payload["thread_id"]
            return 200, resp
        return on_deliver

    peer_one = PeerMailHttpsServer(
        bind_ip="127.0.0.1", port=0, cert_path=cert_1["cert_path"], key_path=cert_1["key_path"],
        peers=host_ep, on_deliver=_make_handler("peer-one", echo_thread_id=False),
    )
    peer_two = PeerMailHttpsServer(
        bind_ip="127.0.0.1", port=0, cert_path=cert_2["cert_path"], key_path=cert_2["key_path"],
        peers=host_ep, on_deliver=_make_handler("peer-two", echo_thread_id=True),
    )
    with peer_one, peer_two:
        (tmp_path / "peer-mail.json").write_text(json.dumps({
            "enabled": True, "self_label": "host-a", "bind_ip": "127.0.0.1", "https_port": https_port,
            "tls_cert_path": cert_a["cert_path"], "tls_key_path": cert_a["key_path"],
            "timeout_seconds": 10.0, "retry_delay_seconds": 0.0,
            "peers": {
                "peer-one": {"base_url": peer_one.base_url, "ca_cert_path": cert_1["cert_path"], "cert_sha256": cert_1["cert_sha256"]},
                "peer-two": {"base_url": peer_two.base_url, "ca_cert_path": cert_2["cert_path"], "cert_sha256": cert_2["cert_sha256"]},
            },
        }), encoding="utf-8")
        node = _start_mail_node(
            tmp_path, label="host-a", mcp_port=mcp_port, https_port=https_port,
            project_key="/work/multi-peer", cert_path=Path(cert_a["cert_path"]),
            key_path=Path(cert_a["key_path"]), cert_sha256=cert_a["cert_sha256"],
            dashboard_url=f"http://127.0.0.1:{mcp_port}", roster=[],
        )
        try:
            sender = node.register("MultiSender")["name"]
            local_rcpt = node.register("MultiLocal")["name"]
            tid_re = re.compile(r"^peer-[0-9a-f]{16}$")

            pure = node.call("send_message", {
                "project_key": node.project_key, "sender_name": sender,
                "to": ["Alpha@peer-one", "Beta@peer-two"], "subject": "multi-pure", "body_md": "hi",
            })
            assert pure["count"] == 2
            pure_tids = {d["payload"]["thread_id"] for d in pure["deliveries"]}
            assert len(pure_tids) == 1
            pure_tid = next(iter(pure_tids))
            assert isinstance(pure_tid, str) and tid_re.fullmatch(pure_tid)
            pure_seen = {label: p["thread_id"] for label, p in seen if p["subject"] == "multi-pure"}
            assert pure_seen == {"peer-one": pure_tid, "peer-two": pure_tid}

            mixed = node.call("send_message", {
                "project_key": node.project_key, "sender_name": sender,
                "to": [local_rcpt, "Alpha@peer-one", "Beta@peer-two"],
                "subject": "multi-mixed", "body_md": "hi",
            })
            assert mixed["count"] == 3
            mixed_tids = {d["payload"]["thread_id"] for d in mixed["deliveries"]}
            assert len(mixed_tids) == 1
            mixed_tid = next(iter(mixed_tids))
            assert isinstance(mixed_tid, str) and tid_re.fullmatch(mixed_tid) and mixed_tid != pure_tid
            mixed_seen = {label: p["thread_id"] for label, p in seen if p["subject"] == "multi-mixed"}
            assert mixed_seen == {"peer-one": mixed_tid, "peer-two": mixed_tid}
            local_inbox = node.call("fetch_inbox", {"project_key": node.project_key, "agent_name": local_rcpt})
            assert local_inbox[0]["thread_id"] == mixed_tid

            # Retry keeps the exact same delivery_id and thread_id across attempts.
            attempts: list[dict[str, Any]] = []
            client = PeerMailHttpsClient(
                cert_path=cert_a["cert_path"], key_path=cert_a["key_path"], retry_delay=0.0,
                peers=[PeerEndpoint("peer-two", peer_two.base_url, cert_2["cert_path"], cert_2["cert_sha256"])],
            )
            orig_request_once = client._request_once

            def flaky_once(endpoint, method, path, *, body_bytes=None, **kwargs):
                assert body_bytes is not None
                attempts.append(json.loads(body_bytes.decode("utf-8")))
                if len(attempts) == 1:
                    raise TimeoutError("simulated transient drop")
                return orig_request_once(endpoint, method, path, body_bytes=body_bytes, **kwargs)

            with patch.object(client, "_request_once", side_effect=flaky_once):
                resp = client.deliver("peer-two", {
                    "delivery_id": str(uuid.uuid4()), "sender_name": sender, "recipient_name": "Beta",
                    "subject": "retry-thread", "body_md": "retry", "thread_id": pure_tid,
                })
            assert resp["status"] == "Delivered" and resp["thread_id"] == pure_tid
            assert len(attempts) == 2
            assert attempts[0]["delivery_id"] == attempts[1]["delivery_id"]
            assert attempts[0]["thread_id"] == attempts[1]["thread_id"] == pure_tid
        finally:
            if node.proc.poll() is None:
                node.proc.terminate()
                try:
                    node.proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    node.proc.kill()
                    node.proc.wait(timeout=5)


def test_start_mail_node_retries_once_on_occupied_port_with_real_listener(tmp_path: Path) -> None:
    node_root = tmp_path / "retry-node"
    node_root.mkdir(mode=0o700)
    (https_port,) = _free_ports(1)
    cert = generate_self_signed_ip_cert(node_root / "a.pem", node_root / "a.key", bind_ip="127.0.0.1")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as squatter:
        squatter.bind(("127.0.0.1", 0))
        squatter.listen(1)
        occupied_port = int(squatter.getsockname()[1])
        node = _start_mail_node(
            node_root,
            label="retry-node",
            mcp_port=occupied_port,
            https_port=https_port,
            project_key="/work/retry-proj",
            cert_path=Path(cert["cert_path"]),
            key_path=Path(cert["key_path"]),
            cert_sha256=cert["cert_sha256"],
            dashboard_url=f"http://127.0.0.1:{occupied_port}",
            roster=[],
        )
        try:
            assert node.mcp_port != occupied_port
            assert node.proc.poll() is None
        finally:
            if node.proc.poll() is None:
                node.proc.terminate()
                try:
                    node.proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    node.proc.kill()
                    node.proc.wait(timeout=5)


def test_start_mail_node_does_not_retry_other_startup_failures(tmp_path: Path, monkeypatch) -> None:
    node_root = tmp_path / "fail-node"
    node_root.mkdir(mode=0o700)
    (mcp_port, https_port) = _free_ports(2)
    calls: list[list[str]] = []

    def fake_popen(args, **kwargs):
        calls.append(args)
        kwargs["stdout"].write("ERROR: fatal config error\n")
        kwargs["stdout"].flush()
        proc = MagicMock()
        proc.poll.return_value = 5
        proc.returncode = 5
        return proc

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    with pytest.raises(RuntimeError, match=r"exited early with rc=5[\s\S]*fatal config error"):
        _start_mail_node(
            node_root,
            label="fail-node",
            mcp_port=mcp_port,
            https_port=https_port,
            project_key="/work/fail-proj",
            cert_path=node_root / "missing.pem",
            key_path=node_root / "missing.key",
            cert_sha256="0" * 64,
            dashboard_url=f"http://127.0.0.1:{mcp_port}",
            roster=[],
        )
    assert len(calls) == 1
