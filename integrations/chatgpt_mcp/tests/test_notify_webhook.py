"""Tests for opt-in generic Bearer notify webhook sender (MuseKnock / push)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import tempfile
import threading
import time

import pytest

from dot_test_support import (
    INSTANCE,
    PROJECT,
    StubRuntime,
    connection_profile,
    make_message,
    private_dir,
)
from test_dot_events import StubCallback, StubTransport
from orrery_chatgpt_mcp.dot_binding import load_binding, write_binding_profile
from orrery_chatgpt_mcp.dot_events import set_pause
from orrery_chatgpt_mcp.dot_mail import DotMailStore
from orrery_chatgpt_mcp.dot_notify import NotifyWebhookConfig, NotifyWebhookSender
from orrery_chatgpt_mcp.dot_server import DotGateway, main as dot_main
from orrery_chatgpt_mcp.dot_sink import MARKER
from orrery_chatgpt_mcp.dot_webhook import WebhookClient
from orrery_chatgpt_mcp.server import Config, ConfigurationError, pair


class _FakeDashboard:
    def read(self, path: str) -> dict:
        if path == "/api/version":
            return {
                "name": "orrery-telemetry",
                "version": "0.1.0",
                "api": 84,
                "scope_mode": "project",
                "project_key": PROJECT,
                "mail_instance_id": INSTANCE,
            }
        if path == "/api/agents?days=30":
            return {
                "agents": [],
                "history_days": 30,
                "scope_mode": "project",
                "project_key": PROJECT,
            }
        raise AssertionError(f"unexpected dashboard path: {path}")


def _write_token_file(path: Path, text: str = "secret-notify-token-12345\n", mode: int = 0o600) -> Path:
    path.write_text(text, encoding="utf-8")
    path.chmod(mode)
    return path


def _event_payload(mid: int = 1, sender: str = "AmberLake", subject: str = "Hello", body: str = "SECRET_BODY_TEXT") -> dict:
    return {
        "message_id": mid,
        "from": sender,
        "machine": "local",
        "subject": subject,
        "thread_id": "thr-1",
        "importance": "high",
        "preview": "",
        "truncated": bool(body),
        "received_at": "2026-12-18T00:00:00Z",
    }


def _wait_until(predicate, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while not predicate():
        assert time.monotonic() < deadline
        time.sleep(0.01)


def test_notify_config_default_off_and_fail_closed_validation(tmp_path):
    assert NotifyWebhookConfig.from_env({}) is None

    token_file = _write_token_file(tmp_path / "notify.token")
    valid_url = "https://hooks.example.test/v1/hooks/custom"

    cfg = NotifyWebhookConfig.from_env({
        "ORRERY_MCP_NOTIFY_WEBHOOK_URL": valid_url,
        "ORRERY_MCP_NOTIFY_WEBHOOK_TOKEN_FILE": str(token_file),
    })
    assert cfg is not None
    assert cfg.url == valid_url
    assert cfg.token == "secret-notify-token-12345"
    assert valid_url not in repr(cfg)
    assert "secret-notify-token-12345" not in repr(cfg)

    # One-sided or empty configuration fails closed.
    for bad_env in (
        {"ORRERY_MCP_NOTIFY_WEBHOOK_URL": valid_url},
        {"ORRERY_MCP_NOTIFY_WEBHOOK_TOKEN_FILE": str(token_file)},
        {"ORRERY_MCP_NOTIFY_WEBHOOK_URL": "", "ORRERY_MCP_NOTIFY_WEBHOOK_TOKEN_FILE": str(token_file)},
        {"ORRERY_MCP_NOTIFY_WEBHOOK_URL": valid_url, "ORRERY_MCP_NOTIFY_WEBHOOK_TOKEN_FILE": ""},
        {"ORRERY_MCP_NOTIFY_WEBHOOK_URL": "", "ORRERY_MCP_NOTIFY_WEBHOOK_TOKEN_FILE": ""},
    ):
        with pytest.raises(ConfigurationError):
            NotifyWebhookConfig.from_env(bad_env)

    # Bad URLs (HTTP, non-443, userinfo, whitespace) fail closed without echoing URL.
    for bad_url in (
        "http://hooks.example.test/v1/hooks/custom",
        "https://hooks.example.test:8443/v1/hooks/custom",
        "https://user:pass@hooks.example.test/v1/hooks/custom",
        "https://hooks.example.test/has space",
    ):
        with pytest.raises(ConfigurationError) as exc:
            NotifyWebhookConfig.from_env({
                "ORRERY_MCP_NOTIFY_WEBHOOK_URL": bad_url,
                "ORRERY_MCP_NOTIFY_WEBHOOK_TOKEN_FILE": str(token_file),
            })
        assert bad_url not in str(exc.value)

    # Token file security checks: relative, missing, symlink, 0644, hardlink, invalid token contents.
    with pytest.raises(ConfigurationError):
        NotifyWebhookConfig.from_env({
            "ORRERY_MCP_NOTIFY_WEBHOOK_URL": valid_url,
            "ORRERY_MCP_NOTIFY_WEBHOOK_TOKEN_FILE": "relative.token",
        })
    with pytest.raises(ConfigurationError):
        NotifyWebhookConfig.from_env({
            "ORRERY_MCP_NOTIFY_WEBHOOK_URL": valid_url,
            "ORRERY_MCP_NOTIFY_WEBHOOK_TOKEN_FILE": str(tmp_path / "missing.token"),
        })

    sym = tmp_path / "sym.token"
    sym.symlink_to(token_file)
    with pytest.raises(ConfigurationError):
        NotifyWebhookConfig.from_env({
            "ORRERY_MCP_NOTIFY_WEBHOOK_URL": valid_url,
            "ORRERY_MCP_NOTIFY_WEBHOOK_TOKEN_FILE": str(sym),
        })

    for bad_mode in (0o644, 0o700, 0o400):
        bad_perm = _write_token_file(tmp_path / f"perm_{bad_mode:o}.token", mode=bad_mode)
        with pytest.raises(ConfigurationError):
            NotifyWebhookConfig.from_env({
                "ORRERY_MCP_NOTIFY_WEBHOOK_URL": valid_url,
                "ORRERY_MCP_NOTIFY_WEBHOOK_TOKEN_FILE": str(bad_perm),
            })

    linked_src = _write_token_file(tmp_path / "linked_src.token")
    os.link(linked_src, tmp_path / "linked_dst.token")
    with pytest.raises(ConfigurationError):
        NotifyWebhookConfig.from_env({
            "ORRERY_MCP_NOTIFY_WEBHOOK_URL": valid_url,
            "ORRERY_MCP_NOTIFY_WEBHOOK_TOKEN_FILE": str(linked_src),
        })

    for bad_token in ("", "\n", "has space", "line1\nline2", "bad\x00char", "nonascii-あ"):
        bad_file = _write_token_file(tmp_path / "bad.token", text=bad_token)
        with pytest.raises(ConfigurationError) as exc:
            NotifyWebhookConfig.from_env({
                "ORRERY_MCP_NOTIFY_WEBHOOK_URL": valid_url,
                "ORRERY_MCP_NOTIFY_WEBHOOK_TOKEN_FILE": str(bad_file),
            })
        assert bad_token.strip() == "" or bad_token not in str(exc.value)


def test_notify_webhook_requires_disable_events_and_cli_check_redacts_secrets(tmp_path, monkeypatch, capsys):
    state = private_dir(tmp_path / "state")
    token_file = _write_token_file(tmp_path / "notify.token", "tok-super-secret-xyz")
    url = "https://hooks.example.test/v1/hooks/custom"

    cfg = Config("legacy", "http://127.0.0.1:8770", 8794, state, PROJECT, auth_mode="bearer")
    pair(cfg)
    notify_cfg = NotifyWebhookConfig(url=url, token="tok-super-secret-xyz")

    with pytest.raises(ConfigurationError, match="ORRERY_MCP_DISABLE_EVENTS=1"):
        DotGateway(cfg, dashboard=_FakeDashboard(), events_enabled=True, notify_config=notify_cfg)

    monkeypatch.setenv("ORRERY_MCP_MODE", "legacy")
    monkeypatch.setenv("ORRERY_MCP_PROJECT_KEY", PROJECT)
    monkeypatch.setenv("ORRERY_MCP_STATE_DIR", str(state))
    monkeypatch.setenv("ORRERY_MCP_PORT", "8794")
    monkeypatch.setenv("ORRERY_MCP_AUTH", "bearer")
    monkeypatch.setenv("ORRERY_MCP_NOTIFY_WEBHOOK_URL", url)
    monkeypatch.setenv("ORRERY_MCP_NOTIFY_WEBHOOK_TOKEN_FILE", str(token_file))
    monkeypatch.setenv("ORRERY_MCP_DISABLE_EVENTS", "0")
    assert dot_main(["check"]) == 2
    assert "ORRERY_MCP_DISABLE_EVENTS=1" in capsys.readouterr().err

    monkeypatch.setenv("ORRERY_MCP_DISABLE_EVENTS", "1")
    from orrery_chatgpt_mcp import dot_server, model

    monkeypatch.setattr(
        dot_server,
        "snapshot",
        lambda *a, **kw: model.Snapshot(
            mode="legacy",
            version="0.1.0",
            api=84,
            instance=INSTANCE,
            capabilities={},
            agents=[],
            observation_truncated=False,
            scope={},
        ),
    )
    assert dot_main(["check"]) == 0
    out = capsys.readouterr().out
    parsed = json.loads(out)
    assert parsed["notify_webhook"] == {"configured": True, "delivery_ready": False}
    assert url not in out
    assert "tok-super-secret-xyz" not in out

    monkeypatch.setenv("ORRERY_DOT_RUNTIME_DIR", str(tmp_path / "rt"))
    missing_binding = tmp_path / "missing-binding.json"
    monkeypatch.setenv("ORRERY_DOT_BINDING_PATH", str(missing_binding))
    assert dot_main(["check"]) == 0
    assert json.loads(capsys.readouterr().out)["notify_webhook"] == {
        "configured": True,
        "delivery_ready": False,
    }

    missing_binding.write_text("{}", encoding="utf-8")
    assert dot_main(["check"]) == 0
    parsed_ready = json.loads(capsys.readouterr().out)
    assert parsed_ready["notify_webhook"] == {"configured": True, "delivery_ready": True}


def test_notify_webhook_delivery_headers_metadata_only_and_32kib_cap(tmp_path):
    state = private_dir(tmp_path / "state")
    callback = StubCallback()
    transport = StubTransport(callback)
    cfg = NotifyWebhookConfig(
        url="https://hooks.example.test/v1/hooks/custom",
        token="tok-headers-test-999",
    )
    sender = NotifyWebhookSender(
        state, cfg, webhook_client=transport.client, retry_delays=(0.01, 0.01)
    )
    sender.start()
    try:
        big_subject = "あ" * 15000
        payload = _event_payload(mid=77, sender="AmberLake", subject=big_subject, body="DO_NOT_LEAK_BODY")
        res1 = sender.enqueue_mail_event(payload, event_id="evt_mail_test_77")
        res2 = sender.enqueue_mail_event(payload, event_id="evt_mail_test_77")
        assert res1["queued"] is True
        assert res2 == {"event_id": "evt_mail_test_77", "queued": False, "duplicate": True}

        assert callback.wait_for_event_requests(1)
        req = callback.event_requests()[0]
        assert req["path"] == "/v1/hooks/custom"
        assert req["headers"]["authorization"] == "Bearer tok-headers-test-999"
        assert req["headers"]["x-event-type"] == "orrery-mail-received"
        assert re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", req["headers"]["x-event-type"])
        assert req["headers"]["idempotency-key"] == "evt_mail_test_77"
        assert req["headers"]["content-type"] == "application/json"
        assert len(req["body"]) <= 32 * 1024
        assert b"DO_NOT_LEAK_BODY" not in req["body"]
        body = json.loads(req["body"].decode("utf-8"))
        assert set(body) == {
            "event_id",
            "event",
            "message_id",
            "from",
            "machine",
            "subject",
            "thread_id",
            "importance",
            "received_at",
        }
        assert body["event_id"] == "evt_mail_test_77"
        assert body["event"] == "orrery.mail.received"
        assert body["message_id"] == 77
        assert body["from"] == "AmberLake"
        assert sender.status() == {"enabled": True, "last_error": None}
    finally:
        sender.close()
        callback.close()


def test_notify_webhook_ssrf_and_redirect_rejected(tmp_path):
    state = private_dir(tmp_path / "state")
    cfg = NotifyWebhookConfig(
        url="https://hooks.example.test/v1/hooks/custom",
        token="tok-ssrf-secret",
    )

    # SSRF non-public IP rejected before connecting.
    connected = []
    ssrf_client = WebhookClient(
        resolver=lambda host, port, type=None: [(2, 1, 6, "", ("10.0.0.1", 443))],
        connect=lambda *a, **kw: connected.append(a),
    )
    sender = NotifyWebhookSender(
        state, cfg, webhook_client=ssrf_client, retry_delays=(0.01,)
    )
    sender.start()
    try:
        sender.enqueue_mail_event(_event_payload(mid=10), event_id="evt_ssrf_10")
        _wait_until(lambda: sender.status()["last_error"] == "non_public_address")
        assert connected == []
        status_json = json.dumps(sender.status())
        assert "hooks.example.test" not in status_json
        assert "tok-ssrf-secret" not in status_json
    finally:
        sender.close()

    # 302 redirect rejected without retry.
    callback = StubCallback()
    callback.responder = lambda _req: (302, {"location": "https://other.example.test"}, {})
    transport = StubTransport(callback)
    sender2 = NotifyWebhookSender(
        state, cfg, webhook_client=transport.client, retry_delays=(0.01, 0.01)
    )
    sender2.start()
    try:
        sender2.enqueue_mail_event(_event_payload(mid=11), event_id="evt_redir_11")
        _wait_until(lambda: sender2.status()["last_error"] == "redirect_not_allowed")
        time.sleep(0.05)
        assert len(callback.event_requests()) == 1
    finally:
        sender2.close()
        callback.close()


@pytest.mark.parametrize("status_code", [400, 401, 403, 410, 413])
def test_notify_webhook_permanent_4xx_stops_without_retry(tmp_path, status_code):
    state = private_dir(tmp_path / "state")
    callback = StubCallback()
    callback.responder = lambda _req: (status_code, {"error": "rejected"}, {})
    transport = StubTransport(callback)
    cfg = NotifyWebhookConfig(
        url="https://hooks.example.test/v1/hooks/custom",
        token="tok-4xx",
    )
    sender = NotifyWebhookSender(
        state, cfg, webhook_client=transport.client, retry_delays=(0.01, 0.01, 0.01)
    )
    sender.start()
    try:
        sender.enqueue_mail_event(_event_payload(mid=20), event_id="evt_4xx_20")
        _wait_until(lambda: sender.status()["last_error"] == f"http_{status_code}")
        time.sleep(0.05)
        assert len(callback.event_requests()) == 1
    finally:
        sender.close()
        callback.close()


def test_notify_webhook_5xx_retries_with_identical_idempotency_key_and_body(tmp_path):
    state = private_dir(tmp_path / "state")
    callback = StubCallback()
    attempts = {"n": 0}

    def responder(_req):
        attempts["n"] += 1
        if attempts["n"] < 3:
            return 503, {"error": "busy"}, {}
        return 200, {"ok": True}, {}

    callback.responder = responder
    transport = StubTransport(callback)
    cfg = NotifyWebhookConfig(
        url="https://hooks.example.test/v1/hooks/custom",
        token="tok-5xx",
    )
    sender = NotifyWebhookSender(
        state, cfg, webhook_client=transport.client, retry_delays=(0.01, 0.01, 0.01)
    )
    sender.start()
    try:
        sender.enqueue_mail_event(_event_payload(mid=30), event_id="evt_5xx_30")
        assert callback.wait_for_event_requests(3)
        _wait_until(lambda: sender.status()["last_error"] is None)
        reqs = callback.event_requests()
        assert len(reqs) == 3
        assert all(r["headers"]["idempotency-key"] == "evt_5xx_30" for r in reqs)
        assert reqs[0]["body"] == reqs[1]["body"] == reqs[2]["body"]
    finally:
        sender.close()
        callback.close()


def test_notify_webhook_pause_blocks_before_attempt_and_during_retry(tmp_path):
    state = private_dir(tmp_path / "state")
    callback = StubCallback()
    transport = StubTransport(callback)
    cfg = NotifyWebhookConfig(
        url="https://hooks.example.test/v1/hooks/custom",
        token="tok-pause",
    )

    # Paused before attempt -> 0 requests sent.
    set_pause(state, True)
    sender = NotifyWebhookSender(
        state, cfg, webhook_client=transport.client, retry_delays=(0.01, 0.01)
    )
    sender.start()
    try:
        sender.enqueue_mail_event(_event_payload(mid=40), event_id="evt_pause_40")
        _wait_until(lambda: sender.status()["last_error"] == "dot_paused")
        time.sleep(0.05)
        assert callback.event_requests() == []
    finally:
        sender.close()

    # Pause triggered during first 500 response -> retry aborts immediately.
    set_pause(state, False)
    callback2 = StubCallback()

    def pause_on_first(_req):
        set_pause(state, True)
        return 500, {"error": "retry"}, {}

    callback2.responder = pause_on_first
    transport2 = StubTransport(callback2)
    sender2 = NotifyWebhookSender(
        state, cfg, webhook_client=transport2.client, retry_delays=(0.01, 0.01)
    )
    sender2.start()
    try:
        sender2.enqueue_mail_event(_event_payload(mid=41), event_id="evt_pause_41")
        _wait_until(lambda: sender2.status()["last_error"] == "dot_paused")
        time.sleep(0.05)
        assert len(callback2.event_requests()) == 1
    finally:
        sender2.close()
        callback.close()
        callback2.close()


def test_notify_webhook_rate_limit_20_per_minute(tmp_path):
    state = private_dir(tmp_path / "state")
    callback = StubCallback()
    transport = StubTransport(callback)
    cfg = NotifyWebhookConfig(
        url="https://hooks.example.test/v1/hooks/custom",
        token="tok-rate",
    )
    sender = NotifyWebhookSender(
        state,
        cfg,
        webhook_client=transport.client,
        retry_delays=(),
        clock=lambda: 1000.0,
    )
    sender.start()
    try:
        for i in range(1, 22):
            sender.enqueue_mail_event(_event_payload(mid=i), event_id=f"evt_rate_{i}")
        _wait_until(lambda: sender.status()["last_error"] == "rate_limited")
        assert len(callback.event_requests()) == 20
    finally:
        sender.close()
        callback.close()


def test_notify_webhook_end_to_end_with_event_sink_and_gateway(monkeypatch):
    with tempfile.TemporaryDirectory(dir=Path("/tmp").resolve()) as directory:
        root = Path(directory)
        monkeypatch.setenv("ORRERY_DOT_RUNTIME_DIR", directory)
        monkeypatch.setenv(MARKER, str(root / "persistent/MuseBot.json"))

        connection = connection_profile(root)
        conn_path = root / "connection.json"
        profile_dir = private_dir(root / "profile")
        profile_path = profile_dir / "dot-binding.json"
        profile = write_binding_profile(
            profile_path,
            name="MuseBot",
            agent_id=7,
            project_key=PROJECT,
            connection=str(conn_path),
            lock_path=str(profile_dir / "muse.lock"),
            scope_policy={"allowed_machines": ["local"], "allowed_recipients": ["AmberLake"]},
            program="orrery-muse",
        )
        runtime = StubRuntime(load_binding(profile_path), connection)
        runtime.profile_path = profile_path
        runtime.inbox = [
            make_message(1, "AmberLake", subject="Baseline Subject", body="BASELINE_BODY"),
        ]

        state = private_dir(root / "mcp-state")
        mcp_cfg = Config("legacy", "http://127.0.0.1:8770", 8794, state, PROJECT, auth_mode="bearer")
        pair(mcp_cfg)

        callback = StubCallback()
        transport = StubTransport(callback)
        notify_cfg = NotifyWebhookConfig(
            url="https://hooks.example.test/v1/hooks/custom",
            token="tok-e2e-secret-000",
        )
        sender = NotifyWebhookSender(
            state, notify_cfg, webhook_client=transport.client, retry_delays=(0.01,)
        )
        store = DotMailStore(
            private_dir(root / "dot-state"),
            profile,
            runtime,
            connection=connection,
            event_broker=sender,
        )

        class _StoreProvider:
            read_only = True
            program = "orrery-muse"

            def __init__(self, bound_store, bound_sender):
                self.store = bound_store
                bound_sender.delivery_guard = lambda ctx: (
                    ctx.get("event_data", {}).get("from") == "AmberLake"
                )

            def definitions(self):
                return []

            def invoke(self, name, _args):
                if name == "orrery_status":
                    return {"ok": True, "binding": {"name": "MuseBot"}}
                raise AssertionError(f"unexpected tool: {name}")

            def status_extra(self):
                return {"read_only": True}

            def close(self):
                self.store.close()

        gateway = DotGateway(
            mcp_cfg,
            dashboard=_FakeDashboard(),
            tool_provider=_StoreProvider(store, sender),
            events_enabled=False,
            notify_sender=sender,
        )
        try:
            gateway.start()
            assert gateway.sink is not None
            # Initial startup sync saves & ACKs baseline ID 1 without pushing to webhook.
            _wait_until(lambda: runtime.ack_calls == [1] and not gateway.sink._pending())
            assert callback.event_requests() == []

            # Post-startup arrivals: ID 2 (allowed) pushes; ID 3 (quarantined) does not.
            runtime.inbox = [
                make_message(2, "AmberLake", subject="Allowed Subject", body="TOP_SECRET_MAIL_BODY"),
                make_message(3, "Mallory", subject="Blocked Subject", body="BLOCKED_BODY"),
            ]
            gateway.sink._pending(3)
            with gateway.sink.condition:
                gateway.sink.generation += 1
                gateway.sink.condition.notify_all()
            assert callback.wait_for_event_requests(1)
            _wait_until(lambda: runtime.ack_calls == [1, 2, 3] and not gateway.sink._pending())
            time.sleep(0.05)
            reqs = callback.event_requests()
            assert len(reqs) == 1
            assert reqs[0]["headers"]["x-event-type"] == "orrery-mail-received"
            assert b"TOP_SECRET_MAIL_BODY" not in reqs[0]["body"]
            assert b"Mallory" not in reqs[0]["body"]
            body = json.loads(reqs[0]["body"].decode("utf-8"))
            assert body["event"] == "orrery.mail.received"
            assert body["message_id"] == 2
            assert body["subject"] == "Allowed Subject"

            code, rpc_body = gateway.rpc(
                {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "orrery_status"}}
            )
            assert code == 200
            status = rpc_body["result"]["structuredContent"]
            assert status["events"] == {"enabled": False}
            assert status["event_sink"] == {"enabled": True, "last_sync_error": None}
            assert status["notify_webhook"] == {
                "enabled": True,
                "delivery_ready": True,
                "last_error": None,
            }
            status_dump = json.dumps(status)
            assert "hooks.example.test" not in status_dump
            assert "tok-e2e-secret-000" not in status_dump
        finally:
            gateway.close()
            callback.close()


def test_pause_and_resume_succeed_even_when_notify_token_file_invalid_or_missing(tmp_path, monkeypatch):
    from orrery_chatgpt_mcp.dot_events import pause_state

    state = private_dir(tmp_path / "state")
    bad_perm = _write_token_file(tmp_path / "bad.token", "tok-abc", mode=0o644)
    monkeypatch.setenv("ORRERY_MCP_MODE", "legacy")
    monkeypatch.setenv("ORRERY_MCP_PROJECT_KEY", PROJECT)
    monkeypatch.setenv("ORRERY_MCP_STATE_DIR", str(state))
    monkeypatch.setenv("ORRERY_MCP_PORT", "8794")
    monkeypatch.setenv("ORRERY_MCP_AUTH", "bearer")
    monkeypatch.setenv("ORRERY_MCP_DISABLE_EVENTS", "1")
    monkeypatch.setenv("ORRERY_MCP_NOTIFY_WEBHOOK_URL", "https://hooks.example.test/v1/hooks/custom")

    # Missing token file still allows pause/resume.
    monkeypatch.setenv("ORRERY_MCP_NOTIFY_WEBHOOK_TOKEN_FILE", str(tmp_path / "deleted.token"))
    assert dot_main(["pause"]) == 0
    assert pause_state(state) is True

    # Invalid permissions (0644) still allow resume/pause.
    monkeypatch.setenv("ORRERY_MCP_NOTIFY_WEBHOOK_TOKEN_FILE", str(bad_perm))
    assert dot_main(["resume"]) == 0
    assert pause_state(state) is False


def test_notify_webhook_skips_historical_outbox_on_first_opt_in_and_url_change(tmp_path):
    conn_dir = private_dir(tmp_path / "conn")
    connection = connection_profile(conn_dir)
    conn_path = conn_dir / "connection.json"
    profile_dir = private_dir(tmp_path / "profile")
    profile_path = profile_dir / "dot-binding.json"
    profile = write_binding_profile(
        profile_path,
        name="MuseBot",
        agent_id=7,
        project_key=PROJECT,
        connection=str(conn_path),
        lock_path=str(profile_dir / "muse.lock"),
        scope_policy={"allowed_machines": ["local"], "allowed_recipients": ["AmberLake"]},
        program="orrery-muse",
    )
    dot_state = private_dir(tmp_path / "dot-state")
    mcp_state = private_dir(tmp_path / "mcp-state")

    # Phase 1: Events disabled, no notify webhook -> outbox_records accumulates 1, 2.
    rt1 = StubRuntime(load_binding(profile_path), connection)
    rt1.inbox = [make_message(1, "AmberLake"), make_message(2, "AmberLake")]
    s1 = DotMailStore(dot_state, profile, rt1, connection=connection, event_broker=None)
    s1.sync_inbox(ack=True, emit_events=False)
    s1.close()

    # Phase 2: First opt-in to URL A while ID 10 is already in Mail (unsynced locally) ->
    # IDs 1, 2 (outbox) and ID 10 (unsynced Mail) are saved/ACKed without pushing; ID 11 after startup pushes.
    cb_a = StubCallback()
    tr_a = StubTransport(cb_a)
    sender_a = NotifyWebhookSender(
        mcp_state,
        NotifyWebhookConfig(url="https://hooks-a.example.test/v1/hooks/custom", token="tok-a"),
        webhook_client=tr_a.client,
        retry_delays=(0.01,),
    )
    sender_a.start()
    rt2 = StubRuntime(load_binding(profile_path), connection)
    rt2.inbox = [make_message(10, "AmberLake")]
    s2 = DotMailStore(dot_state, profile, rt2, connection=connection, event_broker=sender_a)
    try:
        s2.sync_inbox(ack=True, emit_events=True)
        assert rt2.ack_calls == [10]
        assert s2.read_inbox(message_id=10)["messages"][0]["message_id"] == 10
        time.sleep(0.05)
        assert cb_a.event_requests() == []

        rt2.inbox = [make_message(11, "AmberLake")]
        s2.sync_inbox(ack=True, emit_events=True)
        assert cb_a.wait_for_event_requests(1)
        assert [json.loads(r["body"])["message_id"] for r in cb_a.event_requests()] == [11]

        # Phase 3: Manual read_inbox persists message 12 without dispatch; same URL A restart delivers 12.
        rt2.inbox = [make_message(12, "AmberLake")]
        s2.read_inbox()
    finally:
        s2.close()
        sender_a.close()

    cb_a2 = StubCallback()
    tr_a2 = StubTransport(cb_a2)
    sender_a2 = NotifyWebhookSender(
        mcp_state,
        NotifyWebhookConfig(url="https://hooks-a.example.test/v1/hooks/custom", token="tok-a"),
        webhook_client=tr_a2.client,
        retry_delays=(0.01,),
    )
    sender_a2.start()
    rt3 = StubRuntime(load_binding(profile_path), connection)
    s3 = DotMailStore(dot_state, profile, rt3, connection=connection, event_broker=sender_a2)
    try:
        s3.sync_inbox(ack=True, emit_events=True)
        assert cb_a2.wait_for_event_requests(1)
        assert [json.loads(r["body"])["message_id"] for r in cb_a2.event_requests()] == [12]
        # Add message 13 to outbox_records without dispatching yet.
        rt3.inbox = [make_message(13, "AmberLake")]
        s3.read_inbox()
    finally:
        s3.close()
        sender_a2.close()
        cb_a.close()
        cb_a2.close()

    # Phase 4: Change destination URL to URL B while ID 14 arrived in Mail while stopped ->
    # ID 13 (outbox) and ID 14 (unsynced Mail) are saved & ACKed without pushing to URL B; ID 15 pushes.
    cb_b = StubCallback()
    tr_b = StubTransport(cb_b)
    sender_b = NotifyWebhookSender(
        mcp_state,
        NotifyWebhookConfig(url="https://hooks-b.example.test/v1/hooks/custom", token="tok-b"),
        webhook_client=tr_b.client,
        retry_delays=(0.01,),
    )
    sender_b.start()
    rt4 = StubRuntime(load_binding(profile_path), connection)
    rt4.inbox = [make_message(14, "AmberLake")]
    s4 = DotMailStore(dot_state, profile, rt4, connection=connection, event_broker=sender_b)
    try:
        s4.sync_inbox(ack=True, emit_events=True)
        assert rt4.ack_calls == [13, 14]
        assert s4.read_inbox(message_id=14)["messages"][0]["message_id"] == 14
        time.sleep(0.05)
        assert cb_b.event_requests() == []

        rt4.inbox = [make_message(15, "AmberLake")]
        s4.sync_inbox(ack=True, emit_events=True)
        assert cb_b.wait_for_event_requests(1)
        time.sleep(0.05)
        assert [json.loads(r["body"])["message_id"] for r in cb_b.event_requests()] == [15]
    finally:
        s4.close()
        sender_b.close()
        cb_b.close()


def test_notify_webhook_bounded_queue_and_batch_dispatch_preserves_cursor(tmp_path, monkeypatch):
    conn_dir = private_dir(tmp_path / "conn")
    connection = connection_profile(conn_dir)
    conn_path = conn_dir / "connection.json"
    profile_dir = private_dir(tmp_path / "profile")
    profile_path = profile_dir / "dot-binding.json"
    profile = write_binding_profile(
        profile_path,
        name="MuseBot",
        agent_id=7,
        project_key=PROJECT,
        connection=str(conn_path),
        lock_path=str(profile_dir / "muse.lock"),
        scope_policy={"allowed_machines": ["local"], "allowed_recipients": ["AmberLake"]},
        program="orrery-muse",
    )
    state = private_dir(tmp_path / "mcp-state")
    callback = StubCallback()
    transport = StubTransport(callback)
    sender = NotifyWebhookSender(
        state,
        NotifyWebhookConfig(url="https://hooks.example.test/v1/hooks/custom", token="tok-q"),
        webhook_client=transport.client,
        retry_delays=(0.01,),
        max_queue=3,
    )
    monkeypatch.setattr(DotMailStore, "OUTBOX_BATCH_LIMIT", 2)

    rt = StubRuntime(load_binding(profile_path), connection)
    store = DotMailStore(private_dir(tmp_path / "dot-state"), profile, rt, connection=connection, event_broker=sender)
    try:
        # Complete initial empty startup sync to clear baseline before testing queue bounds.
        store.sync_inbox(ack=True, emit_events=True)
        rt.inbox = [make_message(i, "AmberLake", subject=f"S{i}") for i in range(1, 6)]
        # Queue is not started yet -> max_queue=3 accepts 1..3 and leaves 4..5 in outbox_records.
        store.sync_inbox(ack=True, emit_events=True)
        assert len(sender._queue) == 3
        assert sender._queue[0][2] == {"from": "AmberLake", "machine": "local"}
        with store.read_transaction() as db:
            assert store._meta_get(db, "outbox_last_enqueued_message_id") == "3"

        sender.start()
        assert callback.wait_for_event_requests(3)
        store.sync_inbox(ack=True, emit_events=True)
        assert callback.wait_for_event_requests(5)
        with store.read_transaction() as db:
            assert store._meta_get(db, "outbox_last_enqueued_message_id") == "5"
    finally:
        store.close()
        sender.close()
        callback.close()


def test_notify_webhook_retry_backoff_not_shortened_by_new_arrival(tmp_path):
    state = private_dir(tmp_path / "state")
    callback = StubCallback()
    timestamps = []
    attempts = {"evt1": 0}

    def responder(req):
        body = json.loads(req["body"].decode("utf-8"))
        timestamps.append((body["event_id"], time.monotonic()))
        if body["event_id"] == "evt_backoff_1":
            attempts["evt1"] += 1
            if attempts["evt1"] == 1:
                return 500, {"error": "retry"}, {}
        return 200, {"ok": True}, {}

    callback.responder = responder
    transport = StubTransport(callback)
    sender = NotifyWebhookSender(
        state,
        NotifyWebhookConfig(url="https://hooks.example.test/v1/hooks/custom", token="tok-backoff"),
        webhook_client=transport.client,
        retry_delays=(0.35,),
    )
    sender.start()
    try:
        sender.enqueue_mail_event(_event_payload(mid=1), event_id="evt_backoff_1")
        _wait_until(lambda: len(timestamps) >= 1)
        # Enqueue another item while evt_backoff_1 is sleeping its 0.35s backoff.
        sender.enqueue_mail_event(_event_payload(mid=2), event_id="evt_backoff_2")
        assert callback.wait_for_event_requests(3)
        evt1_times = [ts for eid, ts in timestamps if eid == "evt_backoff_1"]
        assert len(evt1_times) == 2
        assert evt1_times[1] - evt1_times[0] >= 0.30
    finally:
        sender.close()
        callback.close()


def test_webhook_client_does_not_double_post_across_multiple_ips_after_sendall():
    calls = {"connect": 0, "sendall": 0}

    class _FakeTLS:
        def settimeout(self, _timeout):
            return None

        def sendall(self, _data):
            calls["sendall"] += 1

        def makefile(self, *_args, **_kwargs):
            raise TimeoutError("timed out reading response")

        def close(self):
            return None

    class _FakeRaw:
        def settimeout(self, _timeout):
            return None

        def close(self):
            return None

    class _FakeSSL:
        def wrap_socket(self, _raw, server_hostname=None):
            return _FakeTLS()

    def connect(_addr, _timeout):
        calls["connect"] += 1
        return _FakeRaw()

    client = WebhookClient(
        resolver=lambda _host, _port, type=None: [
            (2, 1, 6, "", ("93.184.216.34", 443)),
            (2, 1, 6, "", ("93.184.216.35", 443)),
        ],
        ssl_context=_FakeSSL(),
        connect=connect,
    )
    from orrery_chatgpt_mcp.dot_webhook import WebhookError

    with pytest.raises(WebhookError, match="timeout"):
        client.post_headers(
            "https://hooks.example.test/v1/hooks/custom",
            {"Content-Type": "application/json"},
            b"{}",
        )
    assert calls == {"connect": 1, "sendall": 1}


def test_notify_webhook_delivery_guard_exception_fails_closed_without_crashing_worker(tmp_path):
    state = private_dir(tmp_path / "state")
    callback = StubCallback()
    transport = StubTransport(callback)
    sender = NotifyWebhookSender(
        state,
        NotifyWebhookConfig(url="https://hooks.example.test/v1/hooks/custom", token="tok-guard"),
        webhook_client=transport.client,
        retry_delays=(0.01,),
    )

    def guard(ctx):
        if ctx["event_data"]["from"] == "Boom":
            raise RuntimeError("guard error")
        return True

    sender.delivery_guard = guard
    sender.start()
    try:
        sender.enqueue_mail_event(_event_payload(mid=1, sender="Boom"), event_id="evt_boom_1")
        sender.enqueue_mail_event(_event_payload(mid=2, sender="Good"), event_id="evt_good_2")
        assert callback.wait_for_event_requests(1)
        _wait_until(lambda: sender.status()["last_error"] is None)
        reqs = callback.event_requests()
        assert len(reqs) == 1
        assert json.loads(reqs[0]["body"])["from"] == "Good"
    finally:
        sender.close()
        callback.close()


def test_notify_webhook_best_effort_drops_on_pause_rate_limit_and_restart(tmp_path):
    state = private_dir(tmp_path / "state")
    callback = StubCallback()
    transport = StubTransport(callback)
    cfg = NotifyWebhookConfig(
        url="https://hooks.example.test/v1/hooks/custom",
        token="tok-best-effort",
    )

    # 1. Enqueued during pause is dropped (best effort); after resume, new events deliver.
    set_pause(state, True)
    sender = NotifyWebhookSender(
        state, cfg, webhook_client=transport.client, retry_delays=(), clock=lambda: 2000.0
    )
    sender.start()
    try:
        sender.enqueue_mail_event(_event_payload(mid=1), event_id="evt_drop_pause")
        _wait_until(lambda: sender.status()["last_error"] == "dot_paused")
        assert callback.event_requests() == []

        set_pause(state, False)
        sender.enqueue_mail_event(_event_payload(mid=2), event_id="evt_after_resume")
        assert callback.wait_for_event_requests(1)
        assert [json.loads(r["body"])["message_id"] for r in callback.event_requests()] == [2]

        # 2. 21st attempt within the same 60s window is dropped (19 remaining slots -> 20 total).
        for mid in range(3, 23):
            sender.enqueue_mail_event(_event_payload(mid=mid), event_id=f"evt_cap_{mid}")
        _wait_until(lambda: sender.status()["last_error"] == "rate_limited")
        assert len(callback.event_requests()) == 20
    finally:
        sender.close()

    # 3. Stopping immediately after enqueueing into memory leaves no persistent webhook queue on restart.
    sender_stopped = NotifyWebhookSender(state, cfg, webhook_client=transport.client)
    sender_stopped.enqueue_mail_event(_event_payload(mid=99), event_id="evt_lost_on_stop")
    sender_stopped.close()

    restarted = NotifyWebhookSender(state, cfg, webhook_client=transport.client)
    restarted.start()
    try:
        time.sleep(0.05)
        assert len(callback.event_requests()) == 20
    finally:
        restarted.close()
        callback.close()
