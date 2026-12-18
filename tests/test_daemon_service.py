"""One native Mail process, temp HOME/DB/socket/port, synthetic identities only."""

import json
import os
from pathlib import Path
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "integrations/codex_app/src"))
sys.path.insert(0, str(ROOT / "packages/agentstack_mail/src"))
from agentstack_codex_app import daemon_runtime
from agentstack_codex_app.daemon_runtime import (
    DaemonRuntime,
    DaemonError,
    KIND,
    create_identity,
    finalize_creation,
)
from agentstack_codex_app.agent_mail_client import (
    AgentMailClient,
    HttpJsonRpcTransport,
    AgentMailError,
    AgentNotFoundError,
    _decode_tool_response,
)
from agentstack_codex_app.mcp_server import AgentStackProxy
from agentstack_codex_app.delivery import DeliveryManager, DeliveryScope
from agentstack_codex_app.identity_store import IdentityStore, build_binding
from agentstack_codex_app.snapshot import SnapshotStore
from agentstack_codex_app.wake import WakeCoordinator
from agentstack_mail import enrollment_cli as enroll


def write(path, value):
    path.write_text(json.dumps(value))
    path.chmod(0o600)
    return path


@pytest.fixture
def native(tmp_path):
    tmp_path.chmod(0o700)
    # Keep the management socket below the Unix path-length limit, including
    # when TMPDIR points at a long per-user directory on macOS.
    scratch = tempfile.TemporaryDirectory(prefix="daemon-", dir="/tmp")
    control = Path(scratch.name) / "m.sock"
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    assert port not in {8765, 8770, 8791, 9250, 18765}
    env = {
        "HOME": str(tmp_path),
        "PATH": "/usr/bin:/bin",
        "LANG": "en_US.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": str(ROOT / "packages/agentstack_mail/src"),
        "AGENTSTACK_MAIL_ENV_FILE": str(tmp_path / "missing.env"),
        "AGENTSTACK_MAIL_DATABASE_URL": "sqlite+aiosqlite:///"
        + str(tmp_path / "mail.sqlite"),
        "AGENTSTACK_MAIL_STORAGE_ROOT": str(tmp_path / "archive"),
        "AGENTSTACK_MAIL_NOTIFICATIONS_SIGNALS_DIR": str(tmp_path / "signals"),
        "AGENTSTACK_MAIL_MANAGEMENT_SOCKET": str(control),
        "AGENTSTACK_MAIL_HTTP_HOST": "127.0.0.1",
        "AGENTSTACK_MAIL_HTTP_PORT": str(port),
        "AGENTSTACK_MAIL_HTTP_PATH": "/api/",
        "AGENTSTACK_MAIL_AGENT_NAME_ENFORCEMENT_MODE": "passthrough",
        "AGENTSTACK_MAIL_NOTIFICATIONS_ENABLED": "false",
        "AGENTSTACK_MAIL_LOG_LEVEL": "WARNING",
        "AGENTSTACK_MAIL_HTTP_REQUEST_LOG_ENABLED": "false",
    }
    log = open(tmp_path / "mail.log", "w")
    proc = subprocess.Popen(
        [sys.executable, "-m", "agentstack_mail.cli"],
        env=env,
        cwd=tmp_path,
        stdout=log,
        stderr=log,
        start_new_session=True,
    )
    url = f"http://127.0.0.1:{port}/api/"
    # The short timeout is only for polling startup; calls made by the tests
    # use the client's default, as the other native Mail tests do.
    probe_client = AgentMailClient(
        HttpJsonRpcTransport(url, timeout=1, allow_redirects=False)
    )
    client = AgentMailClient(HttpJsonRpcTransport(url, allow_redirects=False))
    try:
        deadline = time.monotonic() + 30
        while True:
            assert proc.poll() is None, "isolated Mail process exited"
            try:
                health = probe_client._call_tool_object("health_check", {})
                if control.exists():
                    break
            except AgentMailError:
                pass
            assert time.monotonic() < deadline, "isolated Mail startup deadline"
            time.sleep(0.1)
        instance = health["server_instance_id"]
        connection = {
            "kind": "orrery-mail-connection-v1",
            "expected_server_instance_id": instance,
            "mcp_url": url,
            "management_socket": str(control),
            "runtime_dir": str(tmp_path),
            "http_bearer_mode": "disabled",
        }
        conn = write(tmp_path / "connection.json", connection)
        project = str(tmp_path / "project")
        client._call_tool_object("ensure_project", {"human_key": project})
        peer_token = "synthetic-peer-owner-token-0000000000000000"
        peer = client._call_tool_object(
            "register_agent",
            {
                "project_key": project,
                "name": "ExamplePeer",
                "program": "fixture-peer",
                "model": "deterministic",
                "registration_token": peer_token,
            },
        )
        second_token = "synthetic-second-owner-token-00000000000000"
        second = client._call_tool_object(
            "register_agent",
            {
                "project_key": project,
                "name": "ExampleSecondPeer",
                "program": "fixture-peer",
                "model": "deterministic",
                "registration_token": second_token,
            },
        )
        receipt = create_identity(
            conn,
            project_key=project,
            name="BlueLake",
            journal_path=tmp_path / "creation.json",
        )
        profile = {
            "kind": KIND,
            "name": "BlueLake",
            "agent_id": receipt["agent_id"],
            "project_key": project,
            "connection": str(conn),
            "peers": [
                {"name": "ExamplePeer", "id": peer["id"]},
                {"name": "ExampleSecondPeer", "id": second["id"]},
            ],
            "pause_path": str(tmp_path / "paused.json"),
            "lock_path": str(tmp_path / "daemon.lock"),
        }
        path = write(tmp_path / "daemon.json", profile)
        yield {
            "path": path,
            "profile": profile,
            "connection": connection,
            "client": client,
            "peer_token": peer_token,
            "second_token": second_token,
            "receipt": receipt,
            "root": tmp_path,
            "control": control,
        }
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=15)
        log.close()
        scratch.cleanup()
        with socket.socket() as probe:
            assert probe.connect_ex(("127.0.0.1", port)) != 0


def test_native_binding_notification_ack_send_restart_and_duplicate_lock(native):
    x = native
    runtime = DaemonRuntime.open(x["path"])
    try:
        status = runtime.call("runtime_status", {})
        assert status["instance"] == x["receipt"]["server_instance_id"]
        inspected = enroll._request(
            x["control"],
            {
                "version": 1,
                "action": "inspect",
                "project_key": x["profile"]["project_key"],
                "agent_id": status["agent_id"],
                "expected_name": "BlueLake",
            },
        )
        assert inspected["server_instance_id"] == status["instance"]
        with pytest.raises(BlockingIOError):
            DaemonRuntime.open(x["path"])
        mid = x["client"].send_message(
            project_key=x["profile"]["project_key"],
            agent_name="ExamplePeer",
            registration_token=x["peer_token"],
            to=["BlueLake"],
            subject="synthetic",
            body_md="synthetic",
        )
        assert runtime.wait_for_notification(1) is True
        messages = runtime.call("fetch_inbox", {"limit": 1000, "include_bodies": True})
        assert len(messages) == 1 and messages[0]["body_md"] == "synthetic"
        runtime.call("acknowledge_message", {"message_id": messages[0]["id"]})
        result = runtime.call(
            "send_message",
            {
                "to": ["ExamplePeer"],
                "subject": "synthetic reply",
                "body_md": "synthetic reply",
                "thread_id": str(uuid.uuid4()),
            },
        )
        assert result["deliveries"][0]["payload"]["id"] > messages[0]["id"]
    finally:
        runtime.close()
    reopened = DaemonRuntime.open(x["path"])
    try:
        assert reopened.call("runtime_status", {}) == status
        marker = Path(x["profile"]["pause_path"])
        marker.write_text("{}")
        with pytest.raises(DaemonError, match="paused"):
            reopened.wait_for_notification(1)
        marker.unlink()
    finally:
        reopened.close()


def test_native_close_cancels_wait_and_cli_receipt_redacts_credentials(native):
    x = native
    env = {
        "HOME": str(x["root"]),
        "PATH": "/usr/bin:/bin",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "bin/agentstack-daemon"),
            "inspect",
            "--profile",
            str(x["path"]),
        ],
        env=env,
        cwd=x["root"],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["agent_id"] == x["receipt"]["agent_id"]
    assert x["peer_token"] not in result.stdout + result.stderr
    assert "credential" not in result.stdout
    runtime = DaemonRuntime.open(x["path"])
    finished = []
    thread = threading.Thread(
        target=lambda: finished.append(runtime.wait_for_notification(60))
    )
    thread.start()
    time.sleep(0.2)
    start = time.monotonic()
    runtime.close()
    thread.join(5)
    assert not thread.is_alive() and finished == [False]
    assert time.monotonic() - start < 5


def test_unknown_creation_is_finalized_only_for_the_same_numeric_row(native):
    x = native
    active = x["root"] / "agent_token_BlueLake"
    active.unlink()
    journal_path = x["root"] / "creation.json"
    journal = json.loads(journal_path.read_text())
    journal["outcome"] = "unknown"
    write(journal_path, journal)
    with pytest.raises(DaemonError, match="row-mismatch"):
        finalize_creation(
            x["profile"]["connection"],
            journal_path=journal_path,
            agent_id=x["profile"]["peers"][0]["id"],
        )
    assert not active.exists()
    for _ in range(2):
        receipt = finalize_creation(
            x["profile"]["connection"],
            journal_path=journal_path,
            agent_id=x["receipt"]["agent_id"],
        )
        assert receipt == x["receipt"]
    runtime = DaemonRuntime.open(x["path"])
    runtime.close()


@pytest.fixture
def native_peer_lookup(native, monkeypatch):
    # The daemon's two-second production deadline is for outages. The peer
    # contract tests wait for an actual reply from their private server under
    # the suite's test-wide deadline.

    def transport(*args, **kwargs):
        return HttpJsonRpcTransport(*args, **{**kwargs, "timeout": None})

    request = enroll._request

    def inspect(*args, **kwargs):
        return request(*args, **{**kwargs, "timeout": None})

    monkeypatch.setattr(daemon_runtime, "HttpJsonRpcTransport", transport)
    monkeypatch.setattr(enroll, "_request", inspect)
    return native


def test_native_missing_listed_peer_is_reported_as_that_peer_only(native_peer_lookup):
    x = native_peer_lookup
    profile = {**x["profile"], "peers": [*x["profile"]["peers"], {"name": "GoneLake", "id": 999}]}
    path = write(x["root"] / "missing-peer.json", profile)
    runtime = DaemonRuntime.open(path)
    try:
        with pytest.raises(DaemonError) as exc:
            runtime.call("whois", {"agent_name": "GoneLake"})
        assert str(exc.value) == "daemon-peer-missing"
        assert runtime.call("whois", {"agent_name": "ExamplePeer"})["name"] == "ExamplePeer"
    finally:
        runtime.close()


def test_native_not_found_contract_and_changed_text_is_an_outage(native_peer_lookup):
    """Pins Mail's not-found line, the only text the client reads as missing."""
    x = native_peer_lookup
    client = x["client"]
    with pytest.raises(AgentNotFoundError):
        client.whois(
            project_key=x["profile"]["project_key"],
            agent_name="GoneLake",
            registration_token=x["peer_token"],
        )
    # The public proxy whois keeps the same redacted Mail line as before the
    # type existed (name and "Did you mean" hint), only the type is new.
    raw = client._request_tool(
        "whois",
        {"project_key": x["profile"]["project_key"], "agent_name": "GoneLake", "include_recent_commits": False},
    )
    with pytest.raises(AgentMailError) as before:
        _decode_tool_response(raw)
    proxy = AgentStackProxy(None, None, client)
    proxy.bind_direct(
        agent_name="ExamplePeer",
        project_key=x["profile"]["project_key"],
        owner_token=x["peer_token"],
        program="fixture-peer",
    )
    with pytest.raises(AgentNotFoundError) as exc:
        proxy.whois(proxy.bound_session_id, name="GoneLake")
    assert str(exc.value) == str(before.value) and "GoneLake" in str(exc.value)
    # If Mail rewords that line, the same answer falls back to a plain error,
    # which the daemon treats as an outage, never as a missing peer.
    real = client.transport

    def reworded(payload):
        response = real(payload)
        for part in response.get("result", {}).get("content", []):
            part["text"] = part["text"].replace("not found", "is unknown")
        return response

    client.transport = reworded
    try:
        with pytest.raises(AgentMailError) as exc:
            client.whois(
                project_key=x["profile"]["project_key"],
                agent_name="GoneLake",
                registration_token=x["peer_token"],
            )
        assert not isinstance(exc.value, AgentNotFoundError)
    finally:
        client.transport = real
    profile = {**x["profile"], "peers": [*x["profile"]["peers"], {"name": "GoneLake", "id": 999}]}
    runtime = DaemonRuntime.open(write(x["root"] / "contract-peer.json", profile))
    try:
        guarded = runtime.client.transport

        def reworded_daemon(payload):
            response = guarded(payload)
            for part in response.get("result", {}).get("content", []):
                part["text"] = part["text"].replace("not found", "is unknown")
            return response

        runtime.client.transport = reworded_daemon
        with pytest.raises(DaemonError) as exc:
            runtime.call("whois", {"agent_name": "GoneLake"})
        assert str(exc.value) == "daemon-operation-failed"
    finally:
        runtime.close()


def counting_transport(transport):
    """Count JSON-RPC tool calls immediately above the real HTTP transport."""
    counts = {}
    lock = threading.Lock()

    def counted(payload):
        if payload.get("method") == "tools/call":
            name = payload["params"]["name"]
            with lock:
                counts[name] = counts.get(name, 0) + 1
        return transport(payload)

    return counted, counts


def test_native_repeated_calls_share_one_health_check(native, monkeypatch):
    """100 isolated-Mail calls: one health_check/proof before, one after."""
    runtime = DaemonRuntime.open(native["path"])
    try:
        counted, counts = counting_transport(runtime.client.transport)
        runtime.client.transport = counted
        calls = lambda: [
            runtime.call("fetch_inbox", {"limit": 1, "since_id": 0}) for _ in range(100)
        ]

        runtime._verify_interval = 0.0
        runtime._drop_proof()
        assert calls() == [[] for _ in range(100)]
        assert counts.get("health_check") == 100
        assert counts.get("whois") == 100

        counts.clear()
        # Keep the batch within one proof lifetime even on slow HTTP runs.
        monkeypatch.setattr(
            daemon_runtime, "time", SimpleNamespace(monotonic=lambda: 1000.0)
        )
        runtime._verify_interval = 5.0
        runtime._drop_proof()
        assert calls() == [[] for _ in range(100)]
        assert counts.get("health_check") == 1
        assert counts.get("whois") == 1
    finally:
        runtime.close()


def test_native_runtime_status_polling_does_not_touch_mail(native):
    runtime = DaemonRuntime.open(native["path"])
    try:
        counted, counts = counting_transport(runtime.client.transport)
        runtime.client.transport = counted
        for _ in range(100):
            status = runtime.call("runtime_status", {})
            assert status["agent_id"] == native["receipt"]["agent_id"]
        assert counts == {}
    finally:
        runtime.close()


def test_native_wake_ticks_for_six_sessions_keep_health_under_one_per_second(
    native, monkeypatch
):
    """The wake loop's per-binding scope checks must not be HTTP checks."""
    import agentstack_codex_app.agent_mail_client as client_module

    x = native
    project = x["profile"]["project_key"]
    instance = x["connection"]["expected_server_instance_id"]
    root = x["root"] / "wake-six"
    signals = root / "signals/projects/fixture/agents"
    signals.mkdir(parents=True)
    identities = IdentityStore(root / "identity")
    for index in range(6):
        identities.save(
            build_binding(
                session_id=f"wake-session-{index}",
                agent_id=None,
                agent_name=f"Agent-{index}",
                project_key=project,
            )
        )
    # The wake scope guard reads instance-scope Mail, and the native fixture is
    # otherwise project-scope. This isolated database is test-owned.
    with sqlite3.connect(x["root"] / "mail.sqlite") as connection:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS namespace_metadata "
            "(key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT OR REPLACE INTO namespace_metadata VALUES ('scope_mode', 'instance')"
        )
    assert x["client"].active_instance_id() == instance
    delivery = DeliveryManager(
        root / "delivery.sqlite3",
        scope=DeliveryScope(project, frozenset({project}), instance),
        mail_instance=x["client"].active_instance_id,
    )
    coordinator = WakeCoordinator(
        delivery,
        identities,
        SnapshotStore(root / "snapshot.json"),
        adapter=None,
        signals_dir=root / "signals",
        project_slug=lambda _: "fixture",
    )
    counted, counts = counting_transport(x["client"].transport)
    x["client"].transport = counted
    bindings = identities.list_bindings()
    assert len(bindings) == 6
    clock = [1000.0]
    monkeypatch.setattr(client_module.time, "monotonic", lambda: clock[0])

    # 20 ticks of 0.25 seconds are five seconds of the former 4 Hz wake loop.
    x["client"]._instance_cache_seconds = 0.0
    x["client"].forget_active_instance()
    for _ in range(20):
        clock[0] += 0.25
        coordinator.tick(bindings)
    assert counts["health_check"] == 240

    counts.clear()
    clock[0] += 0.01
    x["client"]._instance_cache_seconds = 5.0
    x["client"].forget_active_instance()
    for _ in range(20):
        clock[0] += 0.25
        coordinator.tick(bindings)
    assert counts["health_check"] == 1
    assert counts["health_check"] / 5.0 < 1.0
