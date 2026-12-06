"""Comprehensive tests for Peer-Mail v1 additive ingest, wire contract, common tools, and wake queue."""

from __future__ import annotations

import asyncio
import base64
import concurrent.futures
import json
import sqlite3
import sys
import threading
import uuid
from contextlib import closing
from pathlib import Path
from typing import Any, Mapping

import pytest
from fastmcp import Client

ROOT = Path(__file__).resolve().parents[1]
for _src in (
    ROOT / "packages" / "agentstack_mail" / "src",
    ROOT / "integrations" / "codex_app" / "src",
):
    if str(_src) not in sys.path:
        sys.path.insert(0, str(_src))

from agentstack_codex_app.agent_mail_client import AgentMailClient, AgentMailError
from agentstack_codex_app.identity_store import IdentityStore, build_binding
from agentstack_codex_app.mcp_server import (
    PEER_MAIL_CAPABILITY,
    AgentStackProxy,
    ProxyError,
    StdioMcpServer,
    TOOL_DEFINITIONS,
    _dispatch,
)
from agentstack_codex_app.snapshot import SnapshotStore
from agentstack_mail import app as mail_app
from agentstack_mail import config as mail_config
from agentstack_mail import db as mail_db
from agentstack_mail import peer_mail_store as peer_store_mod
from agentstack_mail.contract import PUBLISHED_TOOLS
from agentstack_mail.peer_mail_service import (
    MAIL_CAPABILITY_PEER_V1,
    InMemoryPeerTransport,
    PeerMailService,
    PeerMailServiceError,
    WireHttpResponse,
)
from agentstack_mail.peer_mail_store import (
    ERROR_INVALID_PEER_CURSOR,
    ERROR_PEER_MAIL_UNSUPPORTED,
    ERROR_REMOTE_MESSAGE_NOT_FOUND,
    REMOTE_MESSAGE_NOT_FOUND_MESSAGE,
    PeerMailStore,
    PeerMailStoreError,
    PreflightError,
    prepare_isolated_peer_mail_db,
    verify_peer_mail_preflight,
    verify_peer_mail_runtime_gate,
)
from agentstack_mail.peer_mail_wire import (
    DOMAIN_REQUEST,
    ERROR_ADDRESS_UNCONFIRMED,
    ERROR_IDEMPOTENCY_CONFLICT,
    ERROR_INVALID_REQUEST,
    ERROR_NOT_AUTHORIZED,
    ERROR_NOT_OBSERVED,
    ERROR_PUSH_EXPIRED,
    ERROR_QUERY_EXPIRED,
    ERROR_REPLY_CONTEXT_MISMATCH,
    HEADER_META,
    HEADER_SIGNATURE,
    PATH_ADDRESS_CONFIRM,
    PATH_PUSH,
    PATH_RECEIPT,
    WireFormatError,
    canonical_json_bytes,
    compute_signature,
    decode_meta_header,
    encode_meta_header,
    envelope_digest,
    parse_canonical_json,
    sign_request,
    sign_response,
    verify_request,
    verify_response,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _payload(result: Any) -> Any:
    if getattr(result, "structured_content", None) is not None:
        data = result.structured_content
        if isinstance(data, dict) and set(data) == {"result"}:
            return data["result"]
        return data
    for part in getattr(result, "content", []) or []:
        text = getattr(part, "text", None)
        if isinstance(text, str):
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                return text
    return None


def _error_text(result: Any) -> str:
    parts = [getattr(p, "text", str(p)) for p in (getattr(result, "content", None) or [])]
    return " ".join(parts)


def _configure_env(monkeypatch: pytest.MonkeyPatch, base: Path, *, db_file: Path) -> None:
    monkeypatch.setenv("AGENTSTACK_MAIL_ENV_FILE", str(base / "missing.env"))
    monkeypatch.setenv("AGENTSTACK_MAIL_DATABASE_URL", f"sqlite+aiosqlite:///{db_file}")
    monkeypatch.setenv("AGENTSTACK_MAIL_STORAGE_ROOT", str(base / "archive"))
    monkeypatch.setenv("AGENTSTACK_MAIL_NOTIFICATIONS_ENABLED", "false")
    monkeypatch.setenv("AGENTSTACK_MAIL_NOTIFICATIONS_SIGNALS_DIR", str(base / "signals"))
    monkeypatch.setenv("AGENTSTACK_MAIL_AGENT_NAME_ENFORCEMENT_MODE", "passthrough")
    monkeypatch.setenv("AGENTSTACK_MAIL_ARCHIVE_COMMIT_ASYNC", "false")
    monkeypatch.setenv("AGENTSTACK_MAIL_COMPACT_SEND_RESULT", "false")
    mail_db.reset_database_state()
    mail_config.clear_settings_cache()


def _set_instance_scope(db_file: Path, *, instance_id: str) -> None:
    with closing(sqlite3.connect(db_file)) as conn, conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS namespace_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        conn.execute("DELETE FROM namespace_metadata")
        conn.executemany(
            "INSERT INTO namespace_metadata (key, value) VALUES (?, ?)",
            [
                ("scope_mode", "instance"),
                ("legacy_project_keys_json", "[]"),
                ("legacy_agent_ids_json", "{}"),
            ],
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS mail_instances (
                id INTEGER PRIMARY KEY,
                instance_id TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute("DELETE FROM mail_instances")
        conn.execute(
            "INSERT INTO mail_instances (id, instance_id, created_at) VALUES (1, ?, '2026-01-01 00:00:00')",
            (instance_id,),
        )


def _create_isolated_instance_db(
    monkeypatch: pytest.MonkeyPatch,
    root: Path,
    *,
    instance_id: str,
    agents: list[tuple[str, str, str | None]],
    prepare_peer_db: bool = True,
) -> tuple[Path, str, dict[str, dict[str, Any]]]:
    """Create a real Mail DB with projects, agents, and optional peer-mail DB preparation."""
    root.mkdir(parents=True, exist_ok=True)
    db_file = root / "mail.sqlite3"
    project_key = str(root / "workspace")
    _configure_env(monkeypatch, root, db_file=db_file)
    registered: dict[str, dict[str, Any]] = {}

    async def _seed() -> None:
        async with Client(mail_app.build_mcp_server()) as client:
            await client.call_tool("ensure_project", {"human_key": project_key})
            for name, policy, token in agents:
                reg_args: dict[str, Any] = {
                    "project_key": project_key,
                    "name": name,
                    "program": "fixture-cli",
                    "model": "fixture-model",
                }
                if token is not None:
                    reg_args["registration_token"] = token
                profile = _payload(await client.call_tool("register_agent", reg_args))
                await client.call_tool(
                    "set_contact_policy",
                    {
                        "project_key": project_key,
                        "agent_name": name,
                        "policy": policy,
                    },
                )
                registered[name] = {**profile, "token": profile.get("registration_token") or token}

    asyncio.run(_seed())
    mail_db.reset_database_state()
    _set_instance_scope(db_file, instance_id=instance_id)
    if prepare_peer_db:
        prepare_isolated_peer_mail_db(db_file, remote_scope_mode="instance")
    return db_file, project_key, registered


def _wire_bidirectional_pair(
    store_a: PeerMailStore,
    store_b: PeerMailStore,
    *,
    peer_id: str = "peer-ab",
    inst_a: str = "inst-a",
    inst_b: str = "inst-b",
    label_a: str = "machine-a",
    label_b: str = "machine-b",
    key_id: str = "K1",
    key_ab: bytes | None = None,
    key_ba: bytes | None = None,
    now: int = 1_765_000_000,
) -> tuple[PeerMailService, PeerMailService, InMemoryPeerTransport, list[int]]:
    now_box = [now]
    key1 = key_ab or bytes(range(32))
    key2 = key_ba or bytes(range(32, 64))
    expires = now + 86_400 * 7

    store_a.register_peer_link(
        peer_id=peer_id,
        direction="a_to_b",
        local_instance_id=inst_a,
        remote_instance_id=inst_b,
        remote_label=label_b,
        role="outbound",
        key_id=key_id,
        key=key1,
        remote_principal=f"principal:{inst_b}",
        expires_at=expires,
        remote_scope_mode="instance",
        now=now,
    )
    store_b.register_peer_link(
        peer_id=peer_id,
        direction="a_to_b",
        local_instance_id=inst_b,
        remote_instance_id=inst_a,
        remote_label=label_a,
        role="inbound",
        key_id=key_id,
        key=key1,
        remote_principal=f"principal:{inst_a}",
        expires_at=expires,
        remote_scope_mode="instance",
        now=now,
    )
    store_b.register_peer_link(
        peer_id=peer_id,
        direction="b_to_a",
        local_instance_id=inst_b,
        remote_instance_id=inst_a,
        remote_label=label_a,
        role="outbound",
        key_id=key_id,
        key=key2,
        remote_principal=f"principal:{inst_a}",
        expires_at=expires,
        remote_scope_mode="instance",
        now=now,
    )
    store_a.register_peer_link(
        peer_id=peer_id,
        direction="b_to_a",
        local_instance_id=inst_a,
        remote_instance_id=inst_b,
        remote_label=label_b,
        role="inbound",
        key_id=key_id,
        key=key2,
        remote_principal=f"principal:{inst_b}",
        expires_at=expires,
        remote_scope_mode="instance",
        now=now,
    )

    transport = InMemoryPeerTransport()
    svc_a = PeerMailService(
        store_a,
        transport=transport,
        clock=lambda: now_box[0],
        local_principal=f"principal:{inst_a}",
    )
    svc_b = PeerMailService(
        store_b,
        transport=transport,
        clock=lambda: now_box[0],
        local_principal=f"principal:{inst_b}",
    )
    transport.register(inst_b, svc_b, caller_principal_seen_by_target=f"principal:{inst_a}")
    transport.register(inst_a, svc_a, caller_principal_seen_by_target=f"principal:{inst_b}")
    return svc_a, svc_b, transport, now_box


class _FastMcpJsonRpcTransport:
    """Synchronous JSON-RPC transport bridging AgentMailClient/AgentStackProxy to a real FastMCP server."""

    def __init__(self, server: Any) -> None:
        self._server = server

    def __call__(self, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        method = payload.get("method")
        req_id = payload.get("id")

        async def _run() -> dict[str, Any]:
            async with Client(self._server) as client:
                if method == "tools/list":
                    tools = await client.list_tools()
                    return {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "result": {
                            "tools": [
                                tool.model_dump(mode="json", by_alias=True, exclude_none=True)
                                for tool in tools
                            ]
                        },
                    }
                if method == "tools/call":
                    params = payload["params"]
                    res = await client.call_tool(
                        params["name"],
                        params.get("arguments", {}),
                        raise_on_error=False,
                    )
                    content = [
                        {"type": "text", "text": getattr(part, "text", str(part))}
                        for part in (res.content or [])
                    ]
                    out: dict[str, Any] = {
                        "content": content,
                        "isError": bool(res.is_error),
                    }
                    if res.structured_content is not None:
                        out["structuredContent"] = res.structured_content
                    return {"jsonrpc": "2.0", "id": req_id, "result": out}
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"unsupported method {method}"},
                }

        return asyncio.run(_run())


# ---------------------------------------------------------------------------
# 1. Wire Contract, 7 Fixed Test Vectors, Deep Nesting / RecursionError & Nonce Burn
# ---------------------------------------------------------------------------


def test_fixed_test_vectors_match_bit_for_bit() -> None:
    key = bytes(range(32))
    confirmation_id = "11111111-1111-4111-8111-111111111111"
    delivery_id = "22222222-2222-4222-8222-222222222222"
    thread_id = "33333333-3333-4333-8333-333333333333"

    ac_req_meta = {
        "v": 1,
        "peer_id": "P",
        "direction": "a_to_b",
        "source_instance_id": "A",
        "target_instance_id": "B",
        "key_id": "K",
        "time": 1765000000,
        "nonce": "01" * 16,
        "method": "POST",
        "path": PATH_ADDRESS_CONFIRM,
    }
    ac_req_body = {"v": 1, "source_agent_id": "1", "target_name": "Beta", "kind": "to"}
    ac_req = sign_request(key, ac_req_meta, ac_req_body)
    assert ac_req.signature == "f97266a51e6cd4fc69bd95d643e721b7c0113bb53c502966b471193f6aafb503"

    ac_res_body = {
        **ac_req_body,
        "confirmation_id": confirmation_id,
        "target_agent_id": "2",
        "issued_at": 1765000000,
        "expires_at": 1765003600,
    }
    ac_res = sign_response(key, ac_req.meta, ac_req.body_bytes, 200, ac_res_body)
    assert ac_res.signature == "90a8163846032f7dc4ba6fb088009c0a1b5d208cfdfcaca73f1bb99bca38c8f1"

    push_req_meta = {
        "v": 1,
        "peer_id": "P",
        "direction": "a_to_b",
        "source_instance_id": "A",
        "target_instance_id": "B",
        "key_id": "K",
        "time": 1765000020,
        "nonce": "02" * 16,
        "method": "POST",
        "path": PATH_PUSH,
    }
    push_req_body = {
        "v": 1,
        "peer_id": "P",
        "direction": "a_to_b",
        "source_instance_id": "A",
        "target_instance_id": "B",
        "remote_delivery_id": delivery_id,
        "source_agent_id": "1",
        "source_name": "Alpha",
        "target_agent_id": "2",
        "target_name": "Beta",
        "kind": "to",
        "confirmation_id": confirmation_id,
        "origin_instance_id": "A",
        "origin_thread_id": thread_id,
        "reply_to": None,
        "subject": "件名",
        "body_md": "一行目\n二行目",
        "created_at": 1765000010,
        "expires_at": 1765003600,
        "importance": "normal",
        "ack_required": False,
        "topic": None,
    }
    digest = envelope_digest(push_req_body)
    assert digest == "5621f240e93f6bac39c5a5e354f325deb38f4fcb2ba68b7b73b4b69ab612d391"

    push_req = sign_request(key, push_req_meta, push_req_body)
    assert push_req.signature == "fe3c98cf6fa5522b1a64155de7944b17db30167af57355220dd1f89933d432db"

    receipt_body = {
        "v": 1,
        "peer_id": "P",
        "direction": "a_to_b",
        "source_instance_id": "A",
        "remote_delivery_id": delivery_id,
        "target_instance_id": "B",
        "target_agent_id": "2",
        "envelope_digest": digest,
        "delivered_at": 1765000020,
        "expires_at": 1765003600,
    }
    push_res = sign_response(key, push_req.meta, push_req.body_bytes, 200, receipt_body)
    assert push_res.signature == "262425b6261ba06b7036b01348d864a93c8cac1e50b3de1fc580b71e3e81cfe6"

    rcpt_req_meta = {
        "v": 1,
        "peer_id": "P",
        "direction": "a_to_b",
        "source_instance_id": "A",
        "target_instance_id": "B",
        "key_id": "K",
        "time": 1765003610,
        "nonce": "03" * 16,
        "method": "POST",
        "path": PATH_RECEIPT,
    }
    rcpt_req_body = {
        "v": 1,
        "remote_delivery_id": delivery_id,
        "target_agent_id": "2",
        "envelope_digest": digest,
    }
    rcpt_req = sign_request(key, rcpt_req_meta, rcpt_req_body)
    assert rcpt_req.signature == "7445bb5bfc2240254199dd48baaf410a26646d16228c8724b144ecc11a0466f1"

    rcpt_res = sign_response(key, rcpt_req.meta, rcpt_req.body_bytes, 200, receipt_body)
    assert rcpt_res.signature == "d1f239f327ffda34037417d3cb265a7364dbfd9b6a090c51363c36f4f253d011"

    for req_msg, res_msg, now_ts in (
        (ac_req, ac_res, 1765000000),
        (push_req, push_res, 1765000020),
        (rcpt_req, rcpt_res, 1765003610),
    ):
        verified_req = verify_request(
            key,
            req_msg.headers,
            req_msg.body_bytes,
            expected_path=req_msg.meta["path"],
            now=now_ts,
        )
        assert verified_req.body == req_msg.body
        verified_res = verify_response(
            key,
            req_msg.meta,
            req_msg.body_bytes,
            200,
            res_msg.headers,
            res_msg.body_bytes,
        )
        assert verified_res.body == res_msg.body


def test_canonical_json_unhashable_deep_nesting_and_authenticated_invalid_body_burns_nonce(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    key = bytes(range(32))
    deep_nested = (b"[" * 2000) + (b"]" * 2000)
    for bad in (
        b'\xef\xbb\xbf{"a":1}',
        b'{"a":1}\n',
        b'{"a": 1}',
        b'{"b":1,"a":2}',
        b'{"a":1,"a":2}',
        b'{"a":1.5}',
        b'{"a":"\\u000a"}',
        b'{"a":"\\u001F"}',
        b'{"a":"\\u3042"}',
        b"\xff\xfe",
        deep_nested,
    ):
        with pytest.raises(WireFormatError):
            parse_canonical_json(bad)

    encoded = canonical_json_bytes({"s": "\b\f\n\r\t\x00\x1f"})
    assert encoded == rb'{"s":"\b\f\n\r\t\u0000\u001f"}'
    assert parse_canonical_json(encoded) == {"s": "\b\f\n\r\t\x00\x1f"}

    good_meta = encode_meta_header({"a": 1})
    assert decode_meta_header(good_meta)[0] == {"a": 1}
    with pytest.raises(WireFormatError):
        decode_meta_header(good_meta + "=")

    db_a, _, _ = _create_isolated_instance_db(
        monkeypatch, tmp_path / "wire-a", instance_id="inst-a", agents=[("Alpha", "open", "tok-a")]
    )
    db_b, _, _ = _create_isolated_instance_db(
        monkeypatch, tmp_path / "wire-b", instance_id="inst-b", agents=[("Beta", "open", "tok-b")]
    )
    store_a = PeerMailStore(db_a, local_instance_id="inst-a")
    store_b = PeerMailStore(db_b, local_instance_id="inst-b")
    _svc_a, svc_b, _tr, now_box = _wire_bidirectional_pair(store_a, store_b)
    now = now_box[0]

    # Pre-auth unhashable meta field (direction=[]) -> unsigned 403
    bad_meta_b64 = encode_meta_header(
        {
            "v": 1,
            "peer_id": "peer-ab",
            "direction": [],
            "source_instance_id": "inst-a",
            "target_instance_id": "inst-b",
            "key_id": "K1",
            "time": now,
            "nonce": "f1" * 16,
            "method": "POST",
            "path": PATH_ADDRESS_CONFIRM,
        }
    )
    resp_pre = svc_b.handle_wire_request(
        method="POST",
        path=PATH_ADDRESS_CONFIRM,
        headers={HEADER_META: bad_meta_b64, HEADER_SIGNATURE: "0" * 64},
        body_bytes=b"{}",
        remote_principal="principal:inst-a",
        now=now,
    )
    assert resp_pre.status == 403 and resp_pre.signed is False

    # Pre-auth deeply nested JSON in Peer-Mail-Meta -> unsigned 403 (never uncaught RecursionError!)
    deep_meta_b64 = base64.urlsafe_b64encode(deep_nested).decode("ascii").rstrip("=")
    resp_deep_pre = svc_b.handle_wire_request(
        method="POST",
        path=PATH_ADDRESS_CONFIRM,
        headers={HEADER_META: deep_meta_b64, HEADER_SIGNATURE: "0" * 64},
        body_bytes=b"{}",
        remote_principal="principal:inst-a",
        now=now,
    )
    assert resp_deep_pre.status == 403 and resp_deep_pre.signed is False

    # Authenticated request with unhashable body field AND with deeply nested body ->
    # signed 400 INVALID_REQUEST + durable nonce burn (replay -> signed 403 NOT_AUTHORIZED)!
    for nonce_hex, bad_body_bytes in (
        ("f2" * 16, canonical_json_bytes({"v": 1, "source_agent_id": "1", "target_name": "Beta", "kind": {}})),
        ("f3" * 16, deep_nested),
    ):
        valid_meta = {
            "v": 1,
            "peer_id": "peer-ab",
            "direction": "a_to_b",
            "source_instance_id": "inst-a",
            "target_instance_id": "inst-b",
            "key_id": "K1",
            "time": now,
            "nonce": nonce_hex,
            "method": "POST",
            "path": PATH_ADDRESS_CONFIRM,
        }
        meta_bytes = canonical_json_bytes(valid_meta)
        sig = compute_signature(key, DOMAIN_REQUEST, meta_bytes, bad_body_bytes)
        headers = {HEADER_META: encode_meta_header(valid_meta), HEADER_SIGNATURE: sig}

        first_bad = svc_b.handle_wire_request(
            method="POST",
            path=PATH_ADDRESS_CONFIRM,
            headers=headers,
            body_bytes=bad_body_bytes,
            remote_principal="principal:inst-a",
            now=now,
        )
        assert first_bad.status == 400
        assert first_bad.signed is True
        assert first_bad.body == {"v": 1, "code": ERROR_INVALID_REQUEST}
        verify_response(key, valid_meta, bad_body_bytes, 400, first_bad.headers, first_bad.body_bytes)

        replay_bad = svc_b.handle_wire_request(
            method="POST",
            path=PATH_ADDRESS_CONFIRM,
            headers=headers,
            body_bytes=bad_body_bytes,
            remote_principal="principal:inst-a",
            now=now + 1,
        )
        assert replay_bad.status == 403
        assert replay_bad.signed is True
        assert replay_bad.body == {"v": 1, "code": ERROR_NOT_AUTHORIZED}


# ---------------------------------------------------------------------------
# 2. Default-Off Zero Regression, Scope/Table/Trigger Activation Gates & Preflight
# ---------------------------------------------------------------------------


def test_default_off_zero_regression_activation_gates_and_local_whois_strictness(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = tmp_path / "default-off"
    db_file = root / "mail.sqlite3"
    project_key = str(root / "workspace")
    _configure_env(monkeypatch, root, db_file=db_file)

    server = mail_app.build_mcp_server()

    async def _exercise_local() -> None:
        async with Client(server) as client:
            tools = await client.list_tools()
            assert {t.name for t in tools} == PUBLISHED_TOOLS
            health = _payload(await client.call_tool("health_check", {}))
            assert health["scope_mode"] == "project"
            assert "peer_mail_v1" not in health["capabilities"]
            assert "mail_capability" not in health

            await client.call_tool("ensure_project", {"human_key": project_key})
            await client.call_tool(
                "register_agent",
                {"project_key": project_key, "name": "Alpha", "program": "cli", "model": "m", "registration_token": "tok-a"},
            )
            await client.call_tool(
                "register_agent",
                {"project_key": project_key, "name": "Beta", "program": "cli", "model": "m", "registration_token": "tok-b"},
            )
            await client.call_tool(
                "send_message",
                {
                    "project_key": project_key,
                    "sender_name": "Alpha",
                    "sender_token": "tok-a",
                    "to": ["Beta"],
                    "subject": "Local Hello",
                    "body_md": "Local body",
                },
            )
            inbox = _payload(
                await client.call_tool(
                    "fetch_inbox",
                    {"project_key": project_key, "agent_name": "Beta", "since_id": 0, "include_bodies": True},
                )
            )
            assert isinstance(inbox, list) and len(inbox) == 1
            assert inbox[0]["id"] == 1
            assert inbox[0]["subject"] == "Local Hello"
            assert "scope" not in inbox[0]

    asyncio.run(_exercise_local())

    # Bound proxy even with peer_mail_enabled=True MUST probe health_check and refuse to expose peer_mail_v1 on project scope!
    identities = IdentityStore(tmp_path / "proxy-id")
    binding = build_binding(session_id="sess-proj", agent_id=None, agent_name="Beta", project_key=project_key)
    identities.save(binding)
    identities.store_owner_token(binding["external_id"], "tok-b")
    health_calls: list[str] = []
    inner_transport = _FastMcpJsonRpcTransport(server)

    def _recording_transport(payload: Mapping[str, Any]) -> Mapping[str, Any]:
        if payload.get("method") == "tools/call":
            health_calls.append(str(payload["params"]["name"]))
        return inner_transport(payload)

    proxy_requested = AgentStackProxy(
        identities,
        SnapshotStore(tmp_path / "snap.json"),
        AgentMailClient(_recording_transport),
        peer_mail_enabled=True,
    )
    stdio = StdioMcpServer(proxy_requested)
    listed = stdio.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert "health_check" in health_calls
    names = {t["name"] for t in listed["result"]["tools"]}
    assert names == {t["name"] for t in TOOL_DEFINITIONS}
    assert "reply_message" not in names
    status = proxy_requested.bootstrap("sess-proj")
    assert "mail_capability" not in status
    mail_db.reset_database_state()

    # Project scope MUST be rejected everywhere with health_check.scope_mode guidance!
    with pytest.raises(PreflightError, match=r"instance.*health_check\.scope_mode"):
        prepare_isolated_peer_mail_db(db_file)
    with pytest.raises(PreflightError, match=r"instance.*health_check\.scope_mode"):
        verify_peer_mail_preflight(db_file)
    store_proj = PeerMailStore(db_file, local_instance_id="inst-proj")
    with pytest.raises(PreflightError, match=r"instance.*health_check\.scope_mode"):
        mail_app.build_mcp_server(peer_mail_service=PeerMailService(store_proj))
    with pytest.raises(PreflightError, match=r"instance.*health_check\.scope_mode"):
        store_proj.register_peer_link(
            peer_id="p1",
            direction="a_to_b",
            local_instance_id="inst-proj",
            remote_instance_id="inst-b",
            remote_label="peer-b",
            role="outbound",
            key_id="K1",
            key=bytes(range(32)),
            remote_principal="principal:inst-b",
            expires_at=1_765_086_400,
            remote_scope_mode="instance",
            now=1_765_000_000,
        )

    # Even when local DB is instance scope:
    # (a) remote_scope_mode='project' or omitted MUST be rejected!
    # (b) synthetic DB with AUTOINCREMENT but missing peer tables/triggers MUST be rejected by verify_ready & build_mcp_server!
    synth_db = tmp_path / "synth-unprepared.sqlite3"
    with closing(sqlite3.connect(synth_db)) as conn, conn:
        conn.execute("CREATE TABLE projects (id INTEGER PRIMARY KEY AUTOINCREMENT, slug TEXT NOT NULL, human_key TEXT NOT NULL)")
        conn.execute(
            "CREATE TABLE agents (id INTEGER PRIMARY KEY AUTOINCREMENT, project_id INTEGER NOT NULL REFERENCES projects(id), "
            "name TEXT NOT NULL, retired_at TEXT, UNIQUE (project_id, name))"
        )
    _set_instance_scope(synth_db, instance_id="inst-synth")
    with pytest.raises(PreflightError, match=r"additive tables are not prepared"):
        verify_peer_mail_runtime_gate(synth_db)
    store_synth = PeerMailStore(synth_db, local_instance_id="inst-synth")
    with pytest.raises(PreflightError, match=r"additive tables are not prepared"):
        mail_app.build_mcp_server(peer_mail_service=PeerMailService(store_synth))

    # Prepared instance DB STILL requires explicit remote_scope_mode='instance' on register_peer_link!
    db_inst, _, _ = _create_isolated_instance_db(
        monkeypatch, tmp_path / "inst-only", instance_id="inst-only", agents=[("Alpha", "open", "tok-a")]
    )
    store_inst = PeerMailStore(db_inst, local_instance_id="inst-only")
    for bad_remote_scope in (None, "project"):
        with pytest.raises(PreflightError, match=r"remote.*health_check\.scope_mode"):
            store_inst.register_peer_link(
                peer_id="p-bad",
                direction="a_to_b",
                local_instance_id="inst-only",
                remote_instance_id="inst-b",
                remote_label="peer-b",
                role="outbound",
                key_id="K1",
                key=bytes(range(32)),
                remote_principal="principal:inst-b",
                expires_at=1_765_086_400,
                remote_scope_mode=bad_remote_scope,
                now=1_765_000_000,
            )

    # Default-off local AgentMailClient.whois MUST NOT accept mismatched 'name' even if 'address' matches!
    def _spoofed_local_whois(payload: Mapping[str, Any]) -> Mapping[str, Any]:
        if payload["method"] == "tools/list":
            return {"jsonrpc": "2.0", "id": payload["id"], "result": {"tools": []}}
        return {
            "jsonrpc": "2.0",
            "id": payload["id"],
            "result": {
                "isError": False,
                "structuredContent": {"name": "WrongName", "address": "ExpectedLocal"},
            },
        }

    local_client = AgentMailClient(_spoofed_local_whois)
    with pytest.raises(AgentMailError, match="mismatched agent identity"):
        local_client.whois(project_key="/workspace/p", agent_name="ExpectedLocal")


# ---------------------------------------------------------------------------
# 3. DB Rebuild Fidelity (CHECK, Triggers, View INSTEAD OF Trigger, Sequence, Atomic Rollback)
#    + Permanent Retirement Block + Fixed Routes + Auth Version
# ---------------------------------------------------------------------------


def test_db_rebuild_preserves_check_triggers_views_sequence_atomic_rollback_and_retirement_guards(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db_file, project_key, agents = _create_isolated_instance_db(
        monkeypatch,
        tmp_path / "node-prep",
        instance_id="inst-prep",
        agents=[("Alpha", "open", "tok-a"), ("Beta", "open", "tok-b")],
        prepare_peer_db=False,
    )
    # Add CHECK constraint on agents, an other-table trigger referencing agents,
    # a VIEW with an INSTEAD OF trigger, and an elevated sqlite_sequence row!
    with closing(sqlite3.connect(db_file)) as conn, conn:
        conn.execute("PRAGMA foreign_keys = OFF")
        orig_ddl = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'agents'"
        ).fetchone()[0]
        checked_ddl = orig_ddl.rstrip().rstrip(")") + ", CHECK (length(name) > 0))"
        conn.execute("ALTER TABLE agents RENAME TO agents_orig_tmp")
        conn.execute(checked_ddl)
        conn.execute("INSERT INTO agents SELECT * FROM agents_orig_tmp")
        conn.execute("DROP TABLE agents_orig_tmp")
        conn.execute("CREATE TABLE audit_agent_touches (id INTEGER PRIMARY KEY AUTOINCREMENT, note TEXT NOT NULL)")
        conn.execute(
            """
            CREATE TRIGGER trg_other_table_checks_agents
            AFTER INSERT ON audit_agent_touches
            BEGIN
                SELECT CASE
                    WHEN (SELECT COUNT(*) FROM agents) = 0 THEN RAISE(ABORT, 'agents empty')
                END;
            END
            """
        )
        conn.execute("CREATE VIEW agent_names_view AS SELECT id, name, contact_policy FROM agents")
        conn.execute(
            """
            CREATE TRIGGER trg_view_instead_of_insert
            INSTEAD OF INSERT ON agent_names_view
            BEGIN
                INSERT INTO audit_agent_touches (note) VALUES (NEW.name);
            END
            """
        )
        # Seed sqlite_sequence with an existing ceiling above MAX(agents.id)
        conn.execute("INSERT INTO sqlite_sequence (name, seq) VALUES ('agents', 42)")
        conn.execute("PRAGMA foreign_keys = ON")

    with pytest.raises(PreflightError, match="AUTOINCREMENT"):
        verify_peer_mail_preflight(db_file, remote_scope_mode="instance")

    # Simulate a pre-commit comparison mismatch -> MUST roll back cleanly leaving DB untouched!
    original_snapshot = peer_store_mod._snapshot_db_for_agents_rebuild
    calls = {"count": 0}

    def _tampered_second_snapshot(conn: sqlite3.Connection) -> dict[str, Any]:
        calls["count"] += 1
        snap = original_snapshot(conn)
        if calls["count"] == 2:
            snap["checks"] = ["BROKEN_CHECK"]
        return snap

    monkeypatch.setattr(peer_store_mod, "_snapshot_db_for_agents_rebuild", _tampered_second_snapshot)
    with pytest.raises(PreflightError, match="CHECK"):
        prepare_isolated_peer_mail_db(db_file, remote_scope_mode="instance")
    monkeypatch.setattr(peer_store_mod, "_snapshot_db_for_agents_rebuild", original_snapshot)

    # Verify rollback left original DB intact (still no AUTOINCREMENT, view & triggers untouched)
    with closing(sqlite3.connect(db_file)) as conn:
        ddl_after_rb = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='agents'").fetchone()[0]
        assert "AUTOINCREMENT" not in ddl_after_rb.upper()
        assert [r[0] for r in conn.execute("SELECT name FROM agent_names_view ORDER BY id").fetchall()] == ["Alpha", "Beta"]

    # Real preparation MUST succeed and preserve CHECK, triggers, view INSTEAD OF trigger, and sequence >= 42!
    report = prepare_isolated_peer_mail_db(db_file, remote_scope_mode="instance")
    assert report.ok is True
    assert report.views_preserved is True
    assert report.constraints_preserved is True
    assert report.sequence_ceiling_ok is True
    assert report.normal_entrypoint_guards_ok is True

    with closing(sqlite3.connect(db_file)) as conn:
        conn.execute("PRAGMA foreign_keys = ON")
        assert [r[0] for r in conn.execute("SELECT name FROM agent_names_view ORDER BY id").fetchall()] == ["Alpha", "Beta"]
        seq_row = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'agents'").fetchone()
        assert seq_row is not None and int(seq_row[0]) >= 42

        # View INSTEAD OF trigger and other-table trigger still work!
        conn.execute("INSERT INTO agent_names_view (id, name, contact_policy) VALUES (999, 'Ping', 'open')")
        assert conn.execute("SELECT COUNT(*) FROM audit_agent_touches WHERE note = 'Ping'").fetchone()[0] == 1

        # Preserved CHECK constraint still rejects empty name!
        proj_id = conn.execute("SELECT id FROM projects LIMIT 1").fetchone()[0]
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO agents (project_id, name, program, model, task_description, inception_ts, last_active_ts, attachments_policy, contact_policy, credential_generation) "
                "VALUES (?, '', 'cli', 'm', '', '2026-01-01 00:00:00', '2026-01-01 00:00:00', 'auto', 'open', 0)",
                (proj_id,),
            )

        # Installed peer triggers forbid agents.id UPDATE, agents DELETE, and projects DELETE!
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE agents SET id = 9999 WHERE name = 'Alpha'")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM agents WHERE name = 'Alpha'")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM projects WHERE id = ?", (proj_id,))

    # Register peer pair, refuse overwriting ACTIVE (peer_id, direction), rotate key, revoke, refuse reactivating!
    store = PeerMailStore(db_file, local_instance_id="inst-prep")
    now = 1_765_000_000
    link1 = store.register_peer_link(
        peer_id="pair-v",
        direction="a_to_b",
        local_instance_id="inst-prep",
        remote_instance_id="inst-other",
        remote_label="peer-other",
        role="inbound",
        key_id="K1",
        key=bytes(range(32)),
        remote_principal="principal:inst-other",
        expires_at=now + 86_400,
        remote_scope_mode="instance",
        now=now,
    )
    assert link1["auth_version"] == 1

    # Re-registering an ALREADY ACTIVE (peer_id, direction) MUST fail!
    with pytest.raises(PeerMailStoreError) as dup_link:
        store.register_peer_link(
            peer_id="pair-v",
            direction="a_to_b",
            local_instance_id="inst-prep",
            remote_instance_id="inst-other",
            remote_label="peer-other",
            role="inbound",
            key_id="K1B",
            key=bytes(range(1, 33)),
            remote_principal="principal:inst-other",
            expires_at=now + 86_400,
            remote_scope_mode="instance",
            now=now + 1,
        )
    assert dup_link.value.code == ERROR_NOT_AUTHORIZED

    link2 = store.rotate_peer_key(
        peer_id="pair-v", direction="a_to_b", new_key_id="K2", new_key=bytes(range(32, 64)), now=now + 1
    )
    assert link2["auth_version"] == 2
    store.revoke_peer_link(peer_id="pair-v", direction="a_to_b", now=now + 2)
    link3 = store.get_peer_link("pair-v", "a_to_b")
    assert link3 is not None and link3["status"] == "revoked" and link3["auth_version"] == 3

    with pytest.raises(PeerMailStoreError) as react_exc:
        store.register_peer_link(
            peer_id="pair-v",
            direction="a_to_b",
            local_instance_id="inst-prep",
            remote_instance_id="inst-other",
            remote_label="peer-other",
            role="inbound",
            key_id="K3",
            key=bytes(range(64, 96)),
            remote_principal="principal:inst-other",
            expires_at=now + 86_400,
            remote_scope_mode="instance",
            now=now + 3,
        )
    assert react_exc.value.code == ERROR_NOT_AUTHORIZED

    # Permanent old-pair block on retire — even AFTER unretire, old-pair grant/wake/outbox/attempted-send stay blocked!
    store.register_peer_link(
        peer_id="pair-retire",
        direction="a_to_b",
        local_instance_id="inst-prep",
        remote_instance_id="inst-other",
        remote_label="peer-other",
        role="inbound",
        key_id="K1",
        key=bytes(range(32)),
        remote_principal="principal:inst-other",
        expires_at=now + 86_400,
        remote_scope_mode="instance",
        now=now,
    )
    store.register_peer_link(
        peer_id="pair-retire",
        direction="b_to_a",
        local_instance_id="inst-prep",
        remote_instance_id="inst-other",
        remote_label="peer-other",
        role="outbound",
        key_id="K1",
        key=bytes(range(32)),
        remote_principal="principal:inst-other",
        expires_at=now + 86_400,
        remote_scope_mode="instance",
        now=now,
    )
    beta_id = int(agents["Beta"]["id"])
    store.set_inbound_grant(peer_id="pair-retire", direction="a_to_b", target_agent_id=beta_id, receive_status="approved", now=now)
    queued_out = store.enqueue_outbox_message(
        request_uuid=str(uuid.uuid4()),
        peer_id="pair-retire",
        direction="b_to_a",
        source_agent_id=beta_id,
        target_agent_id="9",
        target_name="RemotePeer",
        confirmation_id=str(uuid.uuid4()),
        confirmation_expires_at=now + 3600,
        origin_instance_id="inst-prep",
        origin_thread_id=str(uuid.uuid4()),
        reply_to=None,
        subject="Queued before retire",
        body_md="Body",
        now=now,
    )
    attempted_out = store.enqueue_outbox_message(
        request_uuid=str(uuid.uuid4()),
        peer_id="pair-retire",
        direction="b_to_a",
        source_agent_id=beta_id,
        target_agent_id="9",
        target_name="RemotePeer",
        confirmation_id=str(uuid.uuid4()),
        confirmation_expires_at=now + 3600,
        origin_instance_id="inst-prep",
        origin_thread_id=str(uuid.uuid4()),
        reply_to=None,
        subject="Attempted before retire",
        body_md="Body",
        now=now,
    )
    store.begin_delivery_attempt(int(attempted_out["id"]), now=now + 1)

    async def _retire_and_unretire() -> None:
        async with Client(mail_app.build_mcp_server()) as client:
            await client.call_tool("retire_agent", {"project_key": project_key, "agent_name": "Beta"})
            with closing(sqlite3.connect(db_file)) as conn:
                proj_id = conn.execute("SELECT id FROM projects LIMIT 1").fetchone()[0]
                with pytest.raises(sqlite3.IntegrityError):
                    conn.execute(
                        "INSERT INTO agents (project_id, name, program, model, task_description, inception_ts, last_active_ts, attachments_policy, contact_policy, credential_generation) "
                        "VALUES (?, 'Beta', 'cli', 'm', '', '2026-01-01 00:00:00', '2026-01-01 00:00:00', 'auto', 'open', 0)",
                        (proj_id,),
                    )
            await client.call_tool("unretire_agent", {"project_key": project_key, "agent_name": "Beta"})
            profile = _payload(await client.call_tool("whois", {"project_key": project_key, "agent_name": "Beta"}))
            assert profile["id"] == beta_id

    asyncio.run(_retire_and_unretire())
    mail_db.reset_database_state()

    assert store.get_outbox_message(int(queued_out["id"]))["status"] == "Failed"
    with pytest.raises(PeerMailStoreError) as exc_g:
        store.set_inbound_grant(peer_id="pair-retire", direction="a_to_b", target_agent_id=beta_id, receive_status="approved", now=now + 10)
    assert exc_g.value.code == ERROR_NOT_AUTHORIZED
    with pytest.raises(PeerMailStoreError) as exc_retry:
        store.begin_delivery_attempt(int(attempted_out["id"]), now=now + 10)
    assert exc_retry.value.code == ERROR_NOT_AUTHORIZED
    with pytest.raises(PeerMailStoreError) as exc_new:
        store.enqueue_outbox_message(
            request_uuid=str(uuid.uuid4()),
            peer_id="pair-retire",
            direction="b_to_a",
            source_agent_id=beta_id,
            target_agent_id="9",
            target_name="RemotePeer",
            confirmation_id=str(uuid.uuid4()),
            confirmation_expires_at=now + 3600,
            origin_instance_id="inst-prep",
            origin_thread_id=str(uuid.uuid4()),
            reply_to=None,
            subject="New send on old pair after unretire",
            body_md="Blocked",
            now=now + 10,
        )
    assert exc_new.value.code == ERROR_NOT_AUTHORIZED


# ---------------------------------------------------------------------------
# 4. Pair-Bound Wake Approval, Revocation, Strict Deadlines, Post-Lock Clock & Key-Rotation Race
# ---------------------------------------------------------------------------


def test_wake_approval_strict_deadlines_post_lock_clock_and_commit_point_key_rotation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db_a, _, agents_a = _create_isolated_instance_db(
        monkeypatch,
        tmp_path / "node-a",
        instance_id="inst-a",
        agents=[("Alpha", "open", "tok-a"), ("AlphaTwo", "open", "tok-a2")],
    )
    db_b, _, agents_b = _create_isolated_instance_db(
        monkeypatch,
        tmp_path / "node-b",
        instance_id="inst-b",
        agents=[
            ("Beta", "open", "tok-b"),
            ("BetaAuto", "auto", "tok-ba"),
            ("BetaContacts", "contacts_only", "tok-bc"),
            ("BetaBlocked", "block_all", "tok-bb"),
            ("BetaUnapproved", "open", "tok-bu"),
            ("BetaDenied", "open", "tok-bd"),
        ],
    )
    store_a = PeerMailStore(db_a, local_instance_id="inst-a")
    store_b = PeerMailStore(db_b, local_instance_id="inst-b", query_grace_seconds=600)
    svc_a, svc_b, _tr, now_box = _wire_bidirectional_pair(store_a, store_b)
    now = now_box[0]

    for name in ("Beta", "BetaAuto", "BetaContacts", "BetaBlocked"):
        store_b.set_inbound_grant(peer_id="peer-ab", direction="a_to_b", target_agent_id=int(agents_b[name]["id"]), receive_status="approved", now=now)
    store_b.set_inbound_grant(peer_id="peer-ab", direction="a_to_b", target_agent_id=int(agents_b["BetaDenied"]["id"]), receive_status="denied", now=now)

    # Policy/grant matrix -> 0 new ingest
    for forbidden in ("BetaAuto", "BetaContacts", "BetaBlocked", "BetaUnapproved", "BetaDenied"):
        with pytest.raises(PeerMailServiceError) as exc:
            svc_a.send_remote_message(
                sender_agent_id=int(agents_a["Alpha"]["id"]),
                to=[f"@{forbidden}@machine-b"],
                subject="No",
                body_md="No",
                request_uuid=str(uuid.uuid4()),
                now=now,
            )
        assert exc.value.code == ERROR_NOT_AUTHORIZED
    assert store_b.table_counts()["peer_remote_messages"] == 0

    # Approve wake ONLY for (Alpha -> Beta), NOT (AlphaTwo -> Beta)
    store_b.set_wake_approval(
        peer_id="peer-ab",
        direction="a_to_b",
        source_agent_id=str(agents_a["Alpha"]["id"]),
        target_agent_id=int(agents_b["Beta"]["id"]),
        approved=True,
        now=now,
    )

    svc_a.send_remote_message(
        sender_agent_id=int(agents_a["AlphaTwo"]["id"]),
        to=["@Beta@machine-b"],
        subject="From AlphaTwo",
        body_md="No wake expected",
        request_uuid=str(uuid.uuid4()),
        now=now + 1,
    )
    assert store_b.table_counts()["peer_remote_messages"] == 1
    assert store_b.table_counts()["peer_human_notifications"] == 1
    assert store_b.table_counts()["peer_wake_queue"] == 0

    sent_alpha = svc_a.send_remote_message(
        sender_agent_id=int(agents_a["Alpha"]["id"]),
        to=["@Beta@machine-b"],
        subject="From Alpha",
        body_md="Wake expected",
        request_uuid=str(uuid.uuid4()),
        now=now + 2,
    )
    assert store_b.table_counts()["peer_remote_messages"] == 2
    assert store_b.table_counts()["peer_wake_queue"] == 1
    pending_wakes = store_b.list_wake_queue(target_agent_id=int(agents_b["Beta"]["id"]), status="pending")
    assert len(pending_wakes) == 1
    assert pending_wakes[0]["source_agent_id"] == str(agents_a["Alpha"]["id"])

    # Revoking wake approval immediately revokes pending wake queue entries
    store_b.set_wake_approval(
        peer_id="peer-ab",
        direction="a_to_b",
        source_agent_id=str(agents_a["Alpha"]["id"]),
        target_agent_id=int(agents_b["Beta"]["id"]),
        approved=False,
        now=now + 3,
    )
    assert store_b.list_wake_queue(target_agent_id=int(agents_b["Beta"]["id"]), status="pending") == []
    assert len(store_b.list_wake_queue(target_agent_id=int(agents_b["Beta"]["id"]), status="revoked")) == 1

    # Receipt persists DB-issued opaque object remote_message_ref even after body_md is cleared
    did = sent_alpha["remote_delivery_id"]
    stored_rcpt = store_b.get_stored_receipt_record(source_instance_id="inst-a", remote_delivery_id=did)
    beta_inbox = svc_b.fetch_remote_inbox(target_agent_id=int(agents_b["Beta"]["id"]))
    assert stored_rcpt is not None
    assert stored_rcpt["remote_message_ref"] == beta_inbox["items"][1]["peer_message_ref"]
    assert isinstance(stored_rcpt["remote_message_ref"], dict)
    assert stored_rcpt["remote_message_ref"]["v"] == 1
    with closing(sqlite3.connect(db_b)) as conn, conn:
        conn.execute("UPDATE peer_remote_messages SET body_md = '' WHERE id = 2")

    # Strict deadline boundaries (now == T -> 410 PUSH_EXPIRED, receipt at T -> 200, receipt at Q -> 410 QUERY_EXPIRED)
    outbox_row = store_a.get_outbox_message(int(sent_alpha["payload"]["outbox_id"]))
    assert outbox_row is not None
    T = int(outbox_row["expires_at"])
    Q = T + 600
    key = bytes(range(32))

    push_at_T = sign_request(
        key,
        {
            "v": 1, "peer_id": "peer-ab", "direction": "a_to_b", "source_instance_id": "inst-a",
            "target_instance_id": "inst-b", "key_id": "K1", "time": T, "nonce": "a1" * 16, "method": "POST", "path": PATH_PUSH,
        },
        outbox_row["envelope"],
    )
    resp_push_T = svc_b.handle_wire_request(
        method="POST", path=PATH_PUSH, headers=push_at_T.headers, body_bytes=push_at_T.body_bytes, remote_principal="principal:inst-a", now=T
    )
    assert resp_push_T.status == 410 and resp_push_T.body == {"v": 1, "code": ERROR_PUSH_EXPIRED}

    rcpt_at_T = sign_request(
        key,
        {
            "v": 1, "peer_id": "peer-ab", "direction": "a_to_b", "source_instance_id": "inst-a",
            "target_instance_id": "inst-b", "key_id": "K1", "time": T, "nonce": "a2" * 16, "method": "POST", "path": PATH_RECEIPT,
        },
        {"v": 1, "remote_delivery_id": did, "target_agent_id": str(agents_b["Beta"]["id"]), "envelope_digest": outbox_row["envelope_digest"]},
    )
    resp_rcpt_T = svc_b.handle_wire_request(
        method="POST", path=PATH_RECEIPT, headers=rcpt_at_T.headers, body_bytes=rcpt_at_T.body_bytes, remote_principal="principal:inst-a", now=T
    )
    assert resp_rcpt_T.status == 200 and resp_rcpt_T.body["envelope_digest"] == outbox_row["envelope_digest"]

    rcpt_at_Q = sign_request(
        key,
        {
            "v": 1, "peer_id": "peer-ab", "direction": "a_to_b", "source_instance_id": "inst-a",
            "target_instance_id": "inst-b", "key_id": "K1", "time": Q, "nonce": "a3" * 16, "method": "POST", "path": PATH_RECEIPT,
        },
        {"v": 1, "remote_delivery_id": did, "target_agent_id": str(agents_b["Beta"]["id"]), "envelope_digest": outbox_row["envelope_digest"]},
    )
    resp_rcpt_Q = svc_b.handle_wire_request(
        method="POST", path=PATH_RECEIPT, headers=rcpt_at_Q.headers, body_bytes=rcpt_at_Q.body_bytes, remote_principal="principal:inst-a", now=Q
    )
    assert resp_rcpt_Q.status == 410 and resp_rcpt_Q.body == {"v": 1, "code": ERROR_QUERY_EXPIRED}

    # Post-lock clock check on /push: pre-auth runs at T - 1, clock jumps to T right before BEGIN IMMEDIATE -> 410 PUSH_EXPIRED!
    now_box[0] = T - 1
    push_before_T = sign_request(
        key,
        {
            "v": 1, "peer_id": "peer-ab", "direction": "a_to_b", "source_instance_id": "inst-a",
            "target_instance_id": "inst-b", "key_id": "K1", "time": T - 1, "nonce": "a4" * 16, "method": "POST", "path": PATH_PUSH,
        },
        outbox_row["envelope"],
    )
    svc_b.before_ingest_commit = lambda: now_box.__setitem__(0, T)
    resp_post_lock_push = svc_b.handle_wire_request(
        method="POST", path=PATH_PUSH, headers=push_before_T.headers, body_bytes=push_before_T.body_bytes, remote_principal="principal:inst-a"
    )
    svc_b.before_ingest_commit = None
    assert resp_post_lock_push.status == 410 and resp_post_lock_push.body == {"v": 1, "code": ERROR_PUSH_EXPIRED}

    # Post-lock clock check on /receipt: pre-auth runs at Q - 1, clock jumps to Q right before BEGIN IMMEDIATE -> 410 QUERY_EXPIRED!
    now_box[0] = Q - 1
    rcpt_before_Q = sign_request(
        key,
        {
            "v": 1, "peer_id": "peer-ab", "direction": "a_to_b", "source_instance_id": "inst-a",
            "target_instance_id": "inst-b", "key_id": "K1", "time": Q - 1, "nonce": "a5" * 16, "method": "POST", "path": PATH_RECEIPT,
        },
        {"v": 1, "remote_delivery_id": did, "target_agent_id": str(agents_b["Beta"]["id"]), "envelope_digest": outbox_row["envelope_digest"]},
    )
    svc_b.before_receipt_commit = lambda: now_box.__setitem__(0, Q)
    resp_post_lock_rcpt = svc_b.handle_wire_request(
        method="POST", path=PATH_RECEIPT, headers=rcpt_before_Q.headers, body_bytes=rcpt_before_Q.body_bytes, remote_principal="principal:inst-a"
    )
    svc_b.before_receipt_commit = None
    assert resp_post_lock_rcpt.status == 410 and resp_post_lock_rcpt.body == {"v": 1, "code": ERROR_QUERY_EXPIRED}

    # Post-lock clock check on begin_delivery_attempt: clock jumps to expires_at right before BEGIN IMMEDIATE -> 410 PUSH_EXPIRED!
    now_box[0] = now
    q_exp = store_a.enqueue_outbox_message(
        request_uuid=str(uuid.uuid4()),
        peer_id="peer-ab",
        direction="a_to_b",
        source_agent_id=int(agents_a["Alpha"]["id"]),
        target_agent_id=str(agents_b["Beta"]["id"]),
        target_name="Beta",
        confirmation_id=str(uuid.uuid4()),
        confirmation_expires_at=now + 100,
        origin_instance_id="inst-a",
        origin_thread_id=str(uuid.uuid4()),
        reply_to=None,
        subject="Boundary",
        body_md="Boundary",
        clock=lambda: now_box[0],
    )
    with pytest.raises(PeerMailStoreError) as exp_attempt:
        store_a.begin_delivery_attempt(
            int(q_exp["id"]),
            clock=lambda: now_box[0],
            before_commit_point=lambda: now_box.__setitem__(0, now + 100),
        )
    assert exp_attempt.value.code == ERROR_PUSH_EXPIRED and exp_attempt.value.status == 410

    # Commit-point key rotation race: key rotates between pre-auth HMAC verify and BEGIN IMMEDIATE -> 403 NOT_AUTHORIZED!
    now_box[0] = now + 50
    push_before_rot = sign_request(
        key,
        {
            "v": 1, "peer_id": "peer-ab", "direction": "a_to_b", "source_instance_id": "inst-a",
            "target_instance_id": "inst-b", "key_id": "K1", "time": now + 50, "nonce": "a6" * 16, "method": "POST", "path": PATH_PUSH,
        },
        {**outbox_row["envelope"], "remote_delivery_id": str(uuid.uuid4()), "origin_thread_id": str(uuid.uuid4())},
    )
    msgs_before_rot = store_b.table_counts()["peer_remote_messages"]
    svc_b.before_ingest_commit = lambda: store_b.rotate_peer_key(
        peer_id="peer-ab", direction="a_to_b", new_key_id="K2", new_key=bytes(range(64, 96)), now=now + 50
    )
    resp_rot = svc_b.handle_wire_request(
        method="POST", path=PATH_PUSH, headers=push_before_rot.headers, body_bytes=push_before_rot.body_bytes, remote_principal="principal:inst-a"
    )
    svc_b.before_ingest_commit = None
    assert resp_rot.status == 403 and resp_rot.body == {"v": 1, "code": ERROR_NOT_AUTHORIZED}
    assert store_b.table_counts()["peer_remote_messages"] == msgs_before_rot


# ---------------------------------------------------------------------------
# 5. Required UUID request_uuid, Per-Sender Scope & Post-Ref-Expiry Idempotent Retry
# ---------------------------------------------------------------------------


def test_request_uuid_required_per_sender_post_expiry_retry_and_payload_conflict(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db_a, _, agents_a = _create_isolated_instance_db(
        monkeypatch,
        tmp_path / "req-a",
        instance_id="inst-a",
        agents=[("Alpha", "open", "tok-a"), ("AlphaTwo", "open", "tok-a2")],
    )
    db_b, _, agents_b = _create_isolated_instance_db(
        monkeypatch,
        tmp_path / "req-b",
        instance_id="inst-b",
        agents=[("Beta", "open", "tok-b")],
    )
    store_a = PeerMailStore(db_a, local_instance_id="inst-a")
    store_b = PeerMailStore(db_b, local_instance_id="inst-b")
    svc_a, svc_b, transport, now_box = _wire_bidirectional_pair(store_a, store_b)
    now = now_box[0]
    store_b.set_inbound_grant(peer_id="peer-ab", direction="a_to_b", target_agent_id=int(agents_b["Beta"]["id"]), receive_status="approved", now=now)

    # Omitted or non-UUID request_uuid MUST be rejected (never auto-generated!)
    for bad_uuid in (None, "", "not-a-uuid", "11111111111141118111111111111111"):
        with pytest.raises(PeerMailStoreError) as exc_bad:
            svc_a.send_remote_message(
                sender_agent_id=int(agents_a["Alpha"]["id"]),
                to=["@Beta@machine-b"],
                subject="Bad UUID",
                body_md="Body",
                request_uuid=bad_uuid,
                now=now,
            )
        assert exc_bad.value.code == ERROR_INVALID_REQUEST

    # Issue opaque peer_recipient_ref, send with shared_uuid -> Delivered
    who = svc_a.remote_whois(caller_agent_id=int(agents_a["Alpha"]["id"]), address="@Beta@machine-b", now=now)
    rcpt_ref = who["peer_recipient_ref"]
    assert isinstance(rcpt_ref, dict) and set(rcpt_ref) == {"v", "ref"} and rcpt_ref["v"] == 1

    shared_uuid = str(uuid.uuid4())
    r1 = svc_a.send_remote_message(
        sender_agent_id=int(agents_a["Alpha"]["id"]),
        peer_recipient_ref=rcpt_ref,
        subject="Hello",
        body_md="Body 1",
        importance="high",
        ack_required=True,
        topic="ops",
        request_uuid=shared_uuid,
        now=now,
    )
    assert r1["status"] == "Delivered"

    # Sender 2 can independently use the EXACT SAME request_uuid
    r2 = svc_a.send_remote_message(
        sender_agent_id=int(agents_a["AlphaTwo"]["id"]),
        to=["@Beta@machine-b"],
        subject="Different sender same uuid",
        body_md="Body 2",
        request_uuid=shared_uuid,
        now=now + 1,
    )
    assert r2["status"] == "Delivered"
    assert r2["remote_delivery_id"] != r1["remote_delivery_id"]

    # Advance time PAST peer_recipient_ref AND confirmation expiry + break address-confirm!
    # Retrying already-confirmed shared_uuid MUST STILL return saved Delivered result (NOT ADDRESS_UNCONFIRMED)!
    expired_ts = int(who["expires_at"]) + 600
    svc_a.clear_confirmation_cache()
    transport.fail_address_confirm = True
    retry_after_expiry = svc_a.send_remote_message(
        sender_agent_id=int(agents_a["Alpha"]["id"]),
        peer_recipient_ref=rcpt_ref,
        subject="Hello",
        body_md="Body 1",
        importance="high",
        ack_required=True,
        topic="ops",
        request_uuid=shared_uuid,
        now=expired_ts,
    )
    assert retry_after_expiry["remote_delivery_id"] == r1["remote_delivery_id"]
    assert retry_after_expiry["status"] == "Delivered"

    # Brand-new request_uuid with the SAME expired peer_recipient_ref MUST fail with ADDRESS_UNCONFIRMED!
    with pytest.raises(PeerMailStoreError) as exc_exp:
        svc_a.send_remote_message(
            sender_agent_id=int(agents_a["Alpha"]["id"]),
            peer_recipient_ref=rcpt_ref,
            subject="Hello",
            body_md="Body 1",
            request_uuid=str(uuid.uuid4()),
            now=expired_ts,
        )
    assert exc_exp.value.code == ERROR_ADDRESS_UNCONFIRMED

    # Varying ANY field on same (sender, request_uuid) -> 409 IDEMPOTENCY_CONFLICT!
    for overrides in (
        {"importance": "normal"},
        {"ack_required": False},
        {"topic": "other"},
        {"subject": "Changed"},
        {"body_md": "Changed"},
    ):
        kwargs = {
            "sender_agent_id": int(agents_a["Alpha"]["id"]),
            "peer_recipient_ref": rcpt_ref,
            "subject": "Hello",
            "body_md": "Body 1",
            "importance": "high",
            "ack_required": True,
            "topic": "ops",
            "request_uuid": shared_uuid,
            "now": expired_ts,
            **overrides,
        }
        with pytest.raises(PeerMailStoreError) as exc:
            svc_a.send_remote_message(**kwargs)
        assert exc.value.code == ERROR_IDEMPOTENCY_CONFLICT

    # Reply also rejects omitted request_uuid!
    beta_ref = svc_b.fetch_remote_inbox(target_agent_id=int(agents_b["Beta"]["id"]))["items"][0]["peer_message_ref"]
    with pytest.raises(PeerMailStoreError) as exc_rep_uuid:
        svc_b.reply_remote_message(
            sender_agent_id=int(agents_b["Beta"]["id"]),
            peer_message_ref=beta_ref,
            body_md="No uuid",
            request_uuid=None,
            now=now + 5,
        )
    assert exc_rep_uuid.value.code == ERROR_INVALID_REQUEST


# ---------------------------------------------------------------------------
# 6. Concurrent Duplicate Push, Receipt 404, Reply Context, Race & Display Snapshot
# ---------------------------------------------------------------------------


def test_concurrent_push_receipt_404_reply_context_and_revocation_race(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db_a, _, agents_a = _create_isolated_instance_db(
        monkeypatch,
        tmp_path / "node-a",
        instance_id="inst-a",
        agents=[("Alpha", "open", "tok-a"), ("AlphaTwo", "open", "tok-a2")],
    )
    db_b, _, agents_b = _create_isolated_instance_db(
        monkeypatch,
        tmp_path / "node-b",
        instance_id="inst-b",
        agents=[("Beta", "open", "tok-b"), ("Gamma", "open", "tok-g")],
    )
    store_a = PeerMailStore(db_a, local_instance_id="inst-a")
    store_b = PeerMailStore(db_b, local_instance_id="inst-b")
    svc_a, svc_b, _tr, now_box = _wire_bidirectional_pair(store_a, store_b)
    now = now_box[0]

    for name in ("Beta", "Gamma"):
        store_b.set_inbound_grant(peer_id="peer-ab", direction="a_to_b", target_agent_id=int(agents_b[name]["id"]), receive_status="approved", now=now)
    for name in ("Alpha", "AlphaTwo"):
        store_a.set_inbound_grant(peer_id="peer-ab", direction="b_to_a", target_agent_id=int(agents_a[name]["id"]), receive_status="approved", now=now)

    key_ab = bytes(range(32))
    key_ba = bytes(range(32, 64))
    link_ab = store_a.get_outbound_link_by_label("machine-b")
    assert link_ab is not None
    conf_beta = svc_a.confirm_remote_address(link=link_ab, source_agent_id=int(agents_a["Alpha"]["id"]), target_name="Beta", now=now)
    conf_gamma = svc_a.confirm_remote_address(link=link_ab, source_agent_id=int(agents_a["Alpha"]["id"]), target_name="Gamma", now=now)

    delivery_id = str(uuid.uuid4())
    orig_tid = str(uuid.uuid4())
    envelope = {
        "v": 1,
        "peer_id": "peer-ab",
        "direction": "a_to_b",
        "source_instance_id": "inst-a",
        "target_instance_id": "inst-b",
        "remote_delivery_id": delivery_id,
        "source_agent_id": str(agents_a["Alpha"]["id"]),
        "source_name": "Alpha",
        "target_agent_id": str(agents_b["Beta"]["id"]),
        "target_name": "Beta",
        "kind": "to",
        "confirmation_id": conf_beta["confirmation_id"],
        "origin_instance_id": "inst-a",
        "origin_thread_id": orig_tid,
        "reply_to": None,
        "subject": "Concurrent",
        "body_md": "Payload",
        "created_at": now,
        "expires_at": now + 3600,
        "importance": "normal",
        "ack_required": False,
        "topic": None,
    }
    digest = envelope_digest(envelope)

    def _push_once(nonce_hex: str) -> WireHttpResponse:
        req = sign_request(
            key_ab,
            {
                "v": 1, "peer_id": "peer-ab", "direction": "a_to_b", "source_instance_id": "inst-a",
                "target_instance_id": "inst-b", "key_id": "K1", "time": now + 5, "nonce": nonce_hex, "method": "POST", "path": PATH_PUSH,
            },
            envelope,
        )
        return svc_b.handle_wire_request(
            method="POST", path=PATH_PUSH, headers=req.headers, body_bytes=req.body_bytes, remote_principal="principal:inst-a", now=now + 5
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_push_once, [f"{i:032x}" for i in range(1, 5)]))
    assert all(r.status == 200 for r in results)
    assert len({json.dumps(r.body, sort_keys=True) for r in results}) == 1
    assert store_b.table_counts()["peer_remote_messages"] == 1

    # Push conflict -> 409 IDEMPOTENCY_CONFLICT
    for bad_env, nonce in (
        ({**envelope, "body_md": "Altered"}, "c1" * 16),
        ({**envelope, "target_agent_id": str(agents_b["Gamma"]["id"]), "target_name": "Gamma", "confirmation_id": conf_gamma["confirmation_id"]}, "c2" * 16),
    ):
        req = sign_request(
            key_ab,
            {
                "v": 1, "peer_id": "peer-ab", "direction": "a_to_b", "source_instance_id": "inst-a",
                "target_instance_id": "inst-b", "key_id": "K1", "time": now + 6, "nonce": nonce, "method": "POST", "path": PATH_PUSH,
            },
            bad_env,
        )
        r = svc_b.handle_wire_request(method="POST", path=PATH_PUSH, headers=req.headers, body_bytes=req.body_bytes, remote_principal="principal:inst-a", now=now + 6)
        assert r.status == 409 and r.body == {"v": 1, "code": ERROR_IDEMPOTENCY_CONFLICT}

    # Receipt query mismatch -> 404 NOT_OBSERVED, 0 ledger writes
    counts_before = store_b.table_counts()
    for tid_val, dig_val, nonce in (
        (str(agents_b["Gamma"]["id"]), digest, "c3" * 16),
        (str(agents_b["Beta"]["id"]), "0" * 64, "c4" * 16),
    ):
        req = sign_request(
            key_ab,
            {
                "v": 1, "peer_id": "peer-ab", "direction": "a_to_b", "source_instance_id": "inst-a",
                "target_instance_id": "inst-b", "key_id": "K1", "time": now + 7, "nonce": nonce, "method": "POST", "path": PATH_RECEIPT,
            },
            {"v": 1, "remote_delivery_id": delivery_id, "target_agent_id": tid_val, "envelope_digest": dig_val},
        )
        r = svc_b.handle_wire_request(method="POST", path=PATH_RECEIPT, headers=req.headers, body_bytes=req.body_bytes, remote_principal="principal:inst-a", now=now + 7)
        assert r.status == 404 and r.body == {"v": 1, "code": ERROR_NOT_OBSERVED}
    assert store_b.table_counts() == counts_before

    # reply_to == null mismatches -> 409 REPLY_CONTEXT_MISMATCH
    for bad_env, nonce in (
        ({**envelope, "remote_delivery_id": str(uuid.uuid4()), "origin_instance_id": "inst-other", "origin_thread_id": str(uuid.uuid4())}, "c5" * 16),
        ({**envelope, "remote_delivery_id": str(uuid.uuid4()), "origin_instance_id": "inst-b", "origin_thread_id": str(uuid.uuid4())}, "c6" * 16),
        ({**envelope, "remote_delivery_id": str(uuid.uuid4()), "origin_thread_id": orig_tid}, "c7" * 16),
    ):
        req = sign_request(
            key_ab,
            {
                "v": 1, "peer_id": "peer-ab", "direction": "a_to_b", "source_instance_id": "inst-a",
                "target_instance_id": "inst-b", "key_id": "K1", "time": now + 8, "nonce": nonce, "method": "POST", "path": PATH_PUSH,
            },
            bad_env,
        )
        r = svc_b.handle_wire_request(method="POST", path=PATH_PUSH, headers=req.headers, body_bytes=req.body_bytes, remote_principal="principal:inst-a", now=now + 8)
        assert r.status == 409 and r.body == {"v": 1, "code": ERROR_REPLY_CONTEXT_MISMATCH}

    # reply_to != null mismatches -> 409 REPLY_CONTEXT_MISMATCH
    sent_valid = svc_a.send_remote_message(
        sender_agent_id=int(agents_a["Alpha"]["id"]),
        to=["@Beta@machine-b"],
        subject="S",
        body_md="B",
        request_uuid=str(uuid.uuid4()),
        now=now + 9,
    )
    link_ba = store_b.get_outbound_link_by_label("machine-a")
    assert link_ba is not None
    conf_alpha = svc_b.confirm_remote_address(link=link_ba, source_agent_id=int(agents_b["Beta"]["id"]), target_name="Alpha", now=now + 10)
    conf_alpha2 = svc_b.confirm_remote_address(link=link_ba, source_agent_id=int(agents_b["Beta"]["id"]), target_name="AlphaTwo", now=now + 10)
    base_reply = {
        "v": 1,
        "peer_id": "peer-ab",
        "direction": "b_to_a",
        "source_instance_id": "inst-b",
        "target_instance_id": "inst-a",
        "source_agent_id": str(agents_b["Beta"]["id"]),
        "source_name": "Beta",
        "target_agent_id": str(agents_a["Alpha"]["id"]),
        "target_name": "Alpha",
        "kind": "to",
        "confirmation_id": conf_alpha["confirmation_id"],
        "origin_instance_id": "inst-a",
        "origin_thread_id": sent_valid["thread_key"]["origin_thread_id"],
        "reply_to": {"source_instance_id": "inst-a", "remote_delivery_id": sent_valid["remote_delivery_id"]},
        "subject": "Re: S",
        "body_md": "Reply",
        "created_at": now + 10,
        "expires_at": now + 3600,
        "importance": "normal",
        "ack_required": False,
        "topic": None,
    }
    for bad_reply, nonce in (
        ({**base_reply, "remote_delivery_id": str(uuid.uuid4()), "reply_to": {"source_instance_id": "inst-a", "remote_delivery_id": str(uuid.uuid4())}}, "d1" * 16),
        ({**base_reply, "remote_delivery_id": str(uuid.uuid4()), "target_agent_id": str(agents_a["AlphaTwo"]["id"]), "target_name": "AlphaTwo", "confirmation_id": conf_alpha2["confirmation_id"]}, "d2" * 16),
        ({**base_reply, "remote_delivery_id": str(uuid.uuid4()), "origin_thread_id": str(uuid.uuid4())}, "d3" * 16),
    ):
        req = sign_request(
            key_ba,
            {
                "v": 1, "peer_id": "peer-ab", "direction": "b_to_a", "source_instance_id": "inst-b",
                "target_instance_id": "inst-a", "key_id": "K1", "time": now + 11, "nonce": nonce, "method": "POST", "path": PATH_PUSH,
            },
            bad_reply,
        )
        r = svc_a.handle_wire_request(method="POST", path=PATH_PUSH, headers=req.headers, body_bytes=req.body_bytes, remote_principal="principal:inst-b", now=now + 11)
        assert r.status == 409 and r.body == {"v": 1, "code": ERROR_REPLY_CONTEXT_MISMATCH}

    # Display snapshot change on B does NOT break reverse reply
    beta_inbox = svc_b.fetch_remote_inbox(target_agent_id=int(agents_b["Beta"]["id"]))
    beta_ref = beta_inbox["items"][1]["peer_message_ref"]
    store_b.update_remote_author_display_snapshot(
        source_instance_id="inst-a", source_agent_id=str(agents_a["Alpha"]["id"]), display_name_snapshot="LocalAliasAlpha", now=now + 12
    )
    ok_reply = svc_b.reply_remote_message(
        sender_agent_id=int(agents_b["Beta"]["id"]),
        peer_message_ref=beta_ref,
        body_md="Reply ok",
        request_uuid=str(uuid.uuid4()),
        now=now + 13,
    )
    assert ok_reply["status"] == "Delivered"

    # address-confirm vs revocation race at single commit point -> 0 issued, 0 success!
    before_confs = store_b.table_counts()["address_confirmations"]
    svc_b.before_address_confirm_commit = lambda: store_b.revoke_peer_link(peer_id="peer-ab", direction="a_to_b", now=now + 20)
    race_req = sign_request(
        key_ab,
        {
            "v": 1, "peer_id": "peer-ab", "direction": "a_to_b", "source_instance_id": "inst-a",
            "target_instance_id": "inst-b", "key_id": "K1", "time": now + 20, "nonce": "e1" * 16, "method": "POST", "path": PATH_ADDRESS_CONFIRM,
        },
        {"v": 1, "source_agent_id": str(agents_a["Alpha"]["id"]), "target_name": "Beta", "kind": "to"},
    )
    race_resp = svc_b.handle_wire_request(
        method="POST", path=PATH_ADDRESS_CONFIRM, headers=race_req.headers, body_bytes=race_req.body_bytes, remote_principal="principal:inst-a", now=now + 20
    )
    assert race_resp.status == 403 and race_resp.signed is True and race_resp.body == {"v": 1, "code": ERROR_NOT_AUTHORIZED}
    assert store_b.table_counts()["address_confirmations"] == before_confs


# ---------------------------------------------------------------------------
# 7. Direct Server Unified Auth (caller_agent_name + sender_token), Capability Gate & Non-Disclosing Errors
# ---------------------------------------------------------------------------


def test_direct_server_unified_auth_and_capability_gate(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db_a, proj_a, agents_a = _create_isolated_instance_db(
        monkeypatch,
        tmp_path / "auth-a",
        instance_id="inst-a",
        agents=[("Alpha", "open", "tok-alpha"), ("AlphaTwo", "open", "tok-alpha2"), ("NoTokAgent", "open", None)],
    )
    db_b, proj_b, agents_b = _create_isolated_instance_db(
        monkeypatch,
        tmp_path / "auth-b",
        instance_id="inst-b",
        agents=[("Beta", "open", "tok-beta"), ("Gamma", "open", "tok-gamma")],
    )
    store_a = PeerMailStore(db_a, local_instance_id="inst-a")
    store_b = PeerMailStore(db_b, local_instance_id="inst-b")
    svc_a, svc_b, _tr, now_box = _wire_bidirectional_pair(store_a, store_b)
    now = now_box[0]
    store_b.set_inbound_grant(peer_id="peer-ab", direction="a_to_b", target_agent_id=int(agents_b["Beta"]["id"]), receive_status="approved", now=now)

    with closing(sqlite3.connect(db_a)) as conn, conn:
        conn.execute("UPDATE agents SET registration_token = NULL WHERE name = 'NoTokAgent'")

    svc_a.send_remote_message(
        sender_agent_id=int(agents_a["Alpha"]["id"]),
        to=["@Beta@machine-b"],
        subject="AuthSeed",
        body_md="Seed",
        request_uuid=str(uuid.uuid4()),
        now=now,
    )
    beta_inbox = svc_b.fetch_remote_inbox(target_agent_id=int(agents_b["Beta"]["id"]))
    beta_ref = beta_inbox["items"][0]["peer_message_ref"]
    beta_cursor = beta_inbox["next_peer_cursor"]

    _configure_env(monkeypatch, tmp_path / "auth-a", db_file=db_a)
    server_a = mail_app.build_mcp_server(peer_mail_service=svc_a)

    async def _check_a() -> None:
        async with Client(server_a) as client:
            # Omitting or wrong mail_capability on remote whois/send -> PEER_MAIL_UNSUPPORTED (NEVER local fallback!)
            for bad_cap in (None, "peer_mail_v2"):
                w_args: dict[str, Any] = {
                    "project_key": proj_a,
                    "agent_name": "@Beta@machine-b",
                    "caller_agent_name": "Alpha",
                    "sender_token": "tok-alpha",
                }
                s_args: dict[str, Any] = {
                    "project_key": proj_a,
                    "caller_agent_name": "Alpha",
                    "sender_token": "tok-alpha",
                    "to": ["@Beta@machine-b"],
                    "subject": "NoCap",
                    "body_md": "NoCap",
                    "request_uuid": str(uuid.uuid4()),
                }
                if bad_cap is not None:
                    w_args["mail_capability"] = bad_cap
                    s_args["mail_capability"] = bad_cap
                rw = await client.call_tool("whois", w_args, raise_on_error=False)
                rs = await client.call_tool("send_message", s_args, raise_on_error=False)
                assert rw.is_error and ERROR_PEER_MAIL_UNSUPPORTED in _error_text(rw)
                assert rs.is_error and ERROR_PEER_MAIL_UNSUPPORTED in _error_text(rs)

            # Missing or wrong sender_token on remote whois -> NOT_AUTHORIZED
            for tok in (None, "wrong-tok"):
                args: dict[str, Any] = {
                    "project_key": proj_a,
                    "agent_name": "@Beta@machine-b",
                    "caller_agent_name": "Alpha",
                    "mail_capability": MAIL_CAPABILITY_PEER_V1,
                }
                if tok is not None:
                    args["sender_token"] = tok
                res = await client.call_tool("whois", args, raise_on_error=False)
                assert res.is_error and "NOT_AUTHORIZED" in _error_text(res)

            # NULL-token agent on remote whois -> NOT_AUTHORIZED
            res_null = await client.call_tool(
                "whois",
                {
                    "project_key": proj_a,
                    "agent_name": "@Beta@machine-b",
                    "caller_agent_name": "NoTokAgent",
                    "sender_token": "any",
                    "mail_capability": MAIL_CAPABILITY_PEER_V1,
                },
                raise_on_error=False,
            )
            assert res_null.is_error and "NOT_AUTHORIZED" in _error_text(res_null)

            # Missing/wrong sender_token AND sender_name != caller_agent_name mismatch on send_message -> NOT_AUTHORIZED
            for tok in (None, "wrong-tok"):
                args = {
                    "project_key": proj_a,
                    "caller_agent_name": "Alpha",
                    "to": ["@Beta@machine-b"],
                    "subject": "S",
                    "body_md": "B",
                    "request_uuid": str(uuid.uuid4()),
                    "mail_capability": MAIL_CAPABILITY_PEER_V1,
                }
                if tok is not None:
                    args["sender_token"] = tok
                res = await client.call_tool("send_message", args, raise_on_error=False)
                assert res.is_error and "NOT_AUTHORIZED" in _error_text(res)

            res_mismatch = await client.call_tool(
                "send_message",
                {
                    "project_key": proj_a,
                    "caller_agent_name": "Alpha",
                    "sender_name": "AlphaTwo",
                    "sender_token": "tok-alpha",
                    "to": ["@Beta@machine-b"],
                    "subject": "Mismatch",
                    "body_md": "B",
                    "request_uuid": str(uuid.uuid4()),
                    "mail_capability": MAIL_CAPABILITY_PEER_V1,
                },
                raise_on_error=False,
            )
            assert res_mismatch.is_error and "NOT_AUTHORIZED" in _error_text(res_mismatch)

    asyncio.run(_check_a())

    _configure_env(monkeypatch, tmp_path / "auth-b", db_file=db_b)
    server_b = mail_app.build_mcp_server(peer_mail_service=svc_b)

    async def _check_b() -> None:
        async with Client(server_b) as client:
            # Missing mail_capability on remote fetch_inbox / reply_message -> PEER_MAIL_UNSUPPORTED
            rf_nocap = await client.call_tool(
                "fetch_inbox",
                {"project_key": proj_b, "caller_agent_name": "Beta", "sender_token": "tok-beta", "peer_cursor": beta_cursor},
                raise_on_error=False,
            )
            rr_nocap = await client.call_tool(
                "reply_message",
                {
                    "project_key": proj_b,
                    "caller_agent_name": "Beta",
                    "sender_token": "tok-beta",
                    "peer_message_ref": beta_ref,
                    "body_md": "NoCap",
                    "request_uuid": str(uuid.uuid4()),
                },
                raise_on_error=False,
            )
            assert rf_nocap.is_error and ERROR_PEER_MAIL_UNSUPPORTED in _error_text(rf_nocap)
            assert rr_nocap.is_error and ERROR_PEER_MAIL_UNSUPPORTED in _error_text(rr_nocap)

            # Missing or wrong sender_token AND agent_name != caller_agent_name on fetch_inbox -> NOT_AUTHORIZED
            for extra in ({"peer_cursor": beta_cursor}, {"peer_message_ref": beta_ref, "include_bodies": True}):
                for tok in (None, "wrong-tok"):
                    args: dict[str, Any] = {
                        "project_key": proj_b,
                        "caller_agent_name": "Beta",
                        "mail_capability": MAIL_CAPABILITY_PEER_V1,
                        **extra,
                    }
                    if tok is not None:
                        args["sender_token"] = tok
                    res = await client.call_tool("fetch_inbox", args, raise_on_error=False)
                    assert res.is_error and "NOT_AUTHORIZED" in _error_text(res)

            res_agent_mismatch = await client.call_tool(
                "fetch_inbox",
                {
                    "project_key": proj_b,
                    "caller_agent_name": "Beta",
                    "agent_name": "Gamma",
                    "sender_token": "tok-beta",
                    "mail_capability": MAIL_CAPABILITY_PEER_V1,
                },
                raise_on_error=False,
            )
            assert res_agent_mismatch.is_error and "NOT_AUTHORIZED" in _error_text(res_agent_mismatch)

            # Missing or wrong sender_token on remote reply_message -> NOT_AUTHORIZED
            for tok in (None, "wrong-tok"):
                args = {
                    "project_key": proj_b,
                    "caller_agent_name": "Beta",
                    "peer_message_ref": beta_ref,
                    "body_md": "No auth",
                    "request_uuid": str(uuid.uuid4()),
                    "mail_capability": MAIL_CAPABILITY_PEER_V1,
                }
                if tok is not None:
                    args["sender_token"] = tok
                res = await client.call_tool("reply_message", args, raise_on_error=False)
                assert res.is_error and "NOT_AUTHORIZED" in _error_text(res)

    asyncio.run(_check_b())


# ---------------------------------------------------------------------------
# 8. Common Tool Contract E2E on BOTH Direct Server and Bound Proxy
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("surface", ["direct", "proxy"])
def test_e2e_common_tool_contract_direct_and_bound_proxy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, surface: str
) -> None:
    db_a, proj_a, agents_a = _create_isolated_instance_db(
        monkeypatch,
        tmp_path / f"{surface}-a",
        instance_id="inst-a",
        agents=[("Alpha", "open", "tok-alpha")],
    )
    db_b, proj_b, agents_b = _create_isolated_instance_db(
        monkeypatch,
        tmp_path / f"{surface}-b",
        instance_id="inst-b",
        agents=[("Beta", "open", "tok-beta"), ("Gamma", "open", "tok-gamma")],
    )
    store_a = PeerMailStore(db_a, local_instance_id="inst-a")
    store_b = PeerMailStore(db_b, local_instance_id="inst-b")
    svc_a, svc_b, transport, now_box = _wire_bidirectional_pair(store_a, store_b)
    now = now_box[0]

    store_b.set_inbound_grant(
        peer_id="peer-ab",
        direction="a_to_b",
        target_agent_id=int(agents_b["Beta"]["id"]),
        receive_status="approved",
        wake_approved=True,
        wake_source_agent_id=str(agents_a["Alpha"]["id"]),
        now=now,
    )
    store_a.set_inbound_grant(
        peer_id="peer-ab",
        direction="b_to_a",
        target_agent_id=int(agents_a["Alpha"]["id"]),
        receive_status="approved",
        wake_approved=True,
        wake_source_agent_id=str(agents_b["Beta"]["id"]),
        now=now,
    )

    def _activate_node(root_dir: Path, db_file: Path, svc: PeerMailService) -> Any:
        _configure_env(monkeypatch, root_dir, db_file=db_file)
        return mail_app.build_mcp_server(peer_mail_service=svc)

    def _make_proxy(server: Any, *, name: str, proj: str, token: str, work: Path) -> tuple[AgentStackProxy, StdioMcpServer]:
        identities = IdentityStore(work / f"id-{name}")
        binding = build_binding(session_id=f"sess-{name}", agent_id=None, agent_name=name, project_key=proj)
        if identities.resolve(binding["external_id"]) is None:
            identities.save(binding)
            identities.store_owner_token(binding["external_id"], token)
        proxy = AgentStackProxy(
            identities,
            SnapshotStore(work / f"snap-{name}.json"),
            AgentMailClient(_FastMcpJsonRpcTransport(server)),
            peer_mail_enabled=True,
        )
        proxy.bootstrap(f"sess-{name}")
        return proxy, StdioMcpServer(proxy)

    def _call_node_raw(
        *,
        node_root: Path,
        db_file: Path,
        svc: PeerMailService,
        agent_name: str,
        proj: str,
        token: str,
        tool: str,
        args: dict[str, Any],
    ) -> tuple[bool, Any]:
        server = _activate_node(node_root, db_file, svc)
        if surface == "direct":
            full_args = dict(args)
            if tool == "whois":
                full_args.setdefault("project_key", proj)
                if "name" in full_args:
                    full_args["agent_name"] = full_args.pop("name")
                if full_args.get("mail_capability") == MAIL_CAPABILITY_PEER_V1:
                    full_args.setdefault("caller_agent_name", agent_name)
                    full_args.setdefault("sender_token", token)
            elif tool in {"send_message", "reply_message"}:
                full_args.setdefault("project_key", proj)
                if full_args.get("mail_capability") == MAIL_CAPABILITY_PEER_V1:
                    full_args.setdefault("caller_agent_name", agent_name)
                    full_args.setdefault("sender_token", token)
                else:
                    full_args.setdefault("sender_name", agent_name)
                    if tool == "send_message":
                        full_args.setdefault("sender_token", token)
            elif tool == "fetch_inbox":
                full_args.setdefault("project_key", proj)
                if full_args.get("mail_capability") == MAIL_CAPABILITY_PEER_V1:
                    full_args.setdefault("caller_agent_name", agent_name)
                    full_args.setdefault("sender_token", token)
                else:
                    full_args.setdefault("agent_name", agent_name)

            async def _invoke() -> tuple[bool, Any]:
                async with Client(server) as client:
                    res = await client.call_tool(tool, full_args, raise_on_error=False)
                    if res.is_error:
                        return True, _error_text(res)
                    return False, _payload(res)

            return asyncio.run(_invoke())
        else:
            proxy, _stdio = _make_proxy(server, name=agent_name, proj=proj, token=token, work=tmp_path / f"proxy-{surface}")
            try:
                return False, _dispatch(proxy, tool, args)
            except (ProxyError, AgentMailError, TypeError, ValueError) as exc:
                return True, str(exc)

    def _call_node(**kwargs: Any) -> Any:
        is_err, value = _call_node_raw(**kwargs)
        assert not is_err, f"Unexpected tool error: {value}"
        return value

    # 1) Verify published schemas carry object peer_recipient_ref / peer_message_ref, peer_cursor, mail_capability
    server_a = _activate_node(tmp_path / f"{surface}-a", db_a, svc_a)
    health_a = asyncio.run(_run_direct_tool(server_a, "health_check", {}))
    assert health_a["mail_capability"] == MAIL_CAPABILITY_PEER_V1
    assert health_a["capabilities"]["peer_mail_v1"] is True
    if surface == "proxy":
        proxy_a, stdio_a = _make_proxy(server_a, name="Alpha", proj=proj_a, token="tok-alpha", work=tmp_path / f"proxy-cap-{surface}")
        listed = stdio_a.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        by_name = {t["name"]: t["inputSchema"]["properties"] for t in listed["result"]["tools"]}
        assert "reply_message" in by_name
        assert {"peer_cursor", "peer_message_ref", "mail_capability"} <= set(by_name["fetch_inbox"])
        assert by_name["fetch_inbox"]["peer_message_ref"]["type"] == ["object", "null"]
        assert {"peer_recipient_ref", "request_uuid", "mail_capability"} <= set(by_name["send_message"])
        assert by_name["send_message"]["peer_recipient_ref"]["type"] == ["object", "null"]
        assert {"peer_message_ref", "request_uuid", "mail_capability"} <= set(by_name["reply_message"])
        assert by_name["reply_message"]["peer_message_ref"]["type"] == ["object", "null"]
        assert "mail_capability" in by_name["whois"]
        status_a = _dispatch(proxy_a, "runtime_status", {})
        assert status_a["mail_capability"] == PEER_MAIL_CAPABILITY

        # Bound proxy rejects caller_agent_name spoofing
        err_spoof, msg_spoof = _call_node_raw(
            node_root=tmp_path / f"{surface}-a",
            db_file=db_a,
            svc=svc_a,
            agent_name="Alpha",
            proj=proj_a,
            token="tok-alpha",
            tool="whois",
            args={"name": "@Beta@machine-b", "caller_agent_name": "OtherAgent", "mail_capability": MAIL_CAPABILITY_PEER_V1},
        )
        assert err_spoof and "identity" in msg_spoof.lower()

    # 2) Omitting mail_capability on remote ops MUST fail with PEER_MAIL_UNSUPPORTED (no local fallback!)
    for tool_name, bad_args in (
        ("whois", {"name": "@Beta@machine-b"}),
        ("whois", {"name": "Beta@machine-b"}),
        ("send_message", {"to": ["@Beta@machine-b"], "subject": "NoCap", "body_md": "B", "request_uuid": str(uuid.uuid4())}),
    ):
        is_err, err_msg = _call_node_raw(
            node_root=tmp_path / f"{surface}-a",
            db_file=db_a,
            svc=svc_a,
            agent_name="Alpha",
            proj=proj_a,
            token="tok-alpha",
            tool=tool_name,
            args=bad_args,
        )
        assert is_err and ERROR_PEER_MAIL_UNSUPPORTED in err_msg

    # 3) Strict send rejections (mixed/multi/cc/bcc/thread_id/missing request_uuid)
    for bad_args in (
        {"to": ["Alpha", "@Beta@machine-b"], "subject": "Mix", "body_md": "Bad", "request_uuid": str(uuid.uuid4()), "mail_capability": MAIL_CAPABILITY_PEER_V1},
        {"to": ["@Beta@machine-b", "@Gamma@machine-b"], "subject": "Multi", "body_md": "Bad", "request_uuid": str(uuid.uuid4()), "mail_capability": MAIL_CAPABILITY_PEER_V1},
        {"to": ["@Beta@machine-b"], "cc": ["@Gamma@machine-b"], "subject": "CC", "body_md": "Bad", "request_uuid": str(uuid.uuid4()), "mail_capability": MAIL_CAPABILITY_PEER_V1},
        {"to": ["@Beta@machine-b"], "bcc": ["@Gamma@machine-b"], "subject": "BCC", "body_md": "Bad", "request_uuid": str(uuid.uuid4()), "mail_capability": MAIL_CAPABILITY_PEER_V1},
        {"to": ["@Beta@machine-b"], "thread_id": "custom-thread", "subject": "Thread", "body_md": "Bad", "request_uuid": str(uuid.uuid4()), "mail_capability": MAIL_CAPABILITY_PEER_V1},
        {"to": ["@Beta@machine-b"], "subject": "NoUUID", "body_md": "Bad", "mail_capability": MAIL_CAPABILITY_PEER_V1},
        {"to": ["@Beta@machine-b"], "subject": "BadUUID", "body_md": "Bad", "request_uuid": "not-a-uuid", "mail_capability": MAIL_CAPABILITY_PEER_V1},
    ):
        is_err, _ = _call_node_raw(
            node_root=tmp_path / f"{surface}-a",
            db_file=db_a,
            svc=svc_a,
            agent_name="Alpha",
            proj=proj_a,
            token="tok-alpha",
            tool="send_message",
            args=bad_args,
        )
        assert is_err

    # 4) whois with '@Beta@machine-b' returns opaque object peer_recipient_ref {'v': 1, 'ref': '...'} without confirmation_id!
    who = _call_node(
        node_root=tmp_path / f"{surface}-a",
        db_file=db_a,
        svc=svc_a,
        agent_name="Alpha",
        proj=proj_a,
        token="tok-alpha",
        tool="whois",
        args={"name": "@Beta@machine-b", "mail_capability": MAIL_CAPABILITY_PEER_V1},
    )
    assert who["mail_capability"] == MAIL_CAPABILITY_PEER_V1
    assert who["scope"] == "remote"
    assert who["address"] == "@Beta@machine-b"
    assert "confirmation_id" not in who
    recipient_ref = who["peer_recipient_ref"]
    assert isinstance(recipient_ref, dict) and set(recipient_ref) == {"v", "ref"}
    assert recipient_ref["v"] == 1 and isinstance(recipient_ref["ref"], str) and len(recipient_ref["ref"]) >= 16

    # Reject string ref, fabricated ref, coerced v ("1"/True), and extra fields identically on direct & proxy!
    for bad_ref in (
        "pm1:rcpt:legacy",
        {"v": 1, "ref": "fabricated_unknown_token_1234"},
        {"v": "1", "ref": recipient_ref["ref"]},
        {"v": True, "ref": recipient_ref["ref"]},
        {"v": 1, "ref": recipient_ref["ref"], "extra": "forbidden"},
    ):
        is_err, _ = _call_node_raw(
            node_root=tmp_path / f"{surface}-a",
            db_file=db_a,
            svc=svc_a,
            agent_name="Alpha",
            proj=proj_a,
            token="tok-alpha",
            tool="send_message",
            args={
                "peer_recipient_ref": bad_ref,
                "subject": "BadRef",
                "body_md": "Bad",
                "request_uuid": str(uuid.uuid4()),
                "mail_capability": MAIL_CAPABILITY_PEER_V1,
            },
        )
        assert is_err, f"Expected bad peer_recipient_ref {bad_ref!r} to be rejected on {surface}"

    # 5) Send via opaque peer_recipient_ref + request_uuid with push drop -> Delivery unknown;
    # idempotent retry returns saved Delivery unknown WITHOUT re-pushing, then receipt query reconciles to Delivered!
    shared_req_uuid = str(uuid.uuid4())
    transport.drop_next_push_response = True
    is_drop_err, _ = _call_node_raw(
        node_root=tmp_path / f"{surface}-a",
        db_file=db_a,
        svc=svc_a,
        agent_name="Alpha",
        proj=proj_a,
        token="tok-alpha",
        tool="send_message",
        args={
            "peer_recipient_ref": recipient_ref,
            "subject": "Cross-Machine Hello",
            "body_md": "First remote message",
            "request_uuid": shared_req_uuid,
            "mail_capability": MAIL_CAPABILITY_PEER_V1,
        },
    )
    assert is_drop_err
    assert store_b.table_counts()["peer_remote_messages"] == 1
    pushes_before_retry = sum(1 for h in transport.history if h["path"] == PATH_PUSH)

    sent_unknown = _call_node(
        node_root=tmp_path / f"{surface}-a",
        db_file=db_a,
        svc=svc_a,
        agent_name="Alpha",
        proj=proj_a,
        token="tok-alpha",
        tool="send_message",
        args={
            "peer_recipient_ref": recipient_ref,
            "subject": "Cross-Machine Hello",
            "body_md": "First remote message",
            "request_uuid": shared_req_uuid,
            "mail_capability": MAIL_CAPABILITY_PEER_V1,
        },
    )
    assert sent_unknown["status"] == "Delivery unknown"
    assert sent_unknown["attempt_count"] == 1
    assert sent_unknown["request_uuid"] == shared_req_uuid
    assert sent_unknown["delivery_key"]["remote_delivery_id"] == sent_unknown["remote_delivery_id"]
    assert sum(1 for h in transport.history if h["path"] == PATH_PUSH) == pushes_before_retry

    # Reconcile via dedicated /receipt query -> Delivered; subsequent UUID retry returns saved Delivered!
    reconciled = svc_a.query_outbox_receipt(int(sent_unknown["payload"]["outbox_id"]), now=now + 1)
    assert reconciled["status"] == "Delivered"
    sent = _call_node(
        node_root=tmp_path / f"{surface}-a",
        db_file=db_a,
        svc=svc_a,
        agent_name="Alpha",
        proj=proj_a,
        token="tok-alpha",
        tool="send_message",
        args={
            "peer_recipient_ref": recipient_ref,
            "subject": "Cross-Machine Hello",
            "body_md": "First remote message",
            "request_uuid": shared_req_uuid,
            "mail_capability": MAIL_CAPABILITY_PEER_V1,
        },
    )
    assert sent["status"] == "Delivered"
    assert sent["request_uuid"] == shared_req_uuid
    assert sent["remote_delivery_id"] == sent_unknown["remote_delivery_id"]
    assert sent["mail_capability"] == MAIL_CAPABILITY_PEER_V1
    assert store_b.table_counts()["peer_remote_messages"] == 1

    # 6) Local message on B with SAME id=1 and SAME bare thread_id stays completely separate!
    remote_tid = sent["thread_key"]["origin_thread_id"]
    local_sent = _call_node(
        node_root=tmp_path / f"{surface}-b",
        db_file=db_b,
        svc=svc_b,
        agent_name="Gamma",
        proj=proj_b,
        token="tok-gamma",
        tool="send_message",
        args={"to": ["Beta"], "subject": "Local Row 1", "body_md": "Local body", "thread_id": remote_tid},
    )
    assert local_sent["count"] == 1

    local_inbox = _call_node(
        node_root=tmp_path / f"{surface}-b",
        db_file=db_b,
        svc=svc_b,
        agent_name="Beta",
        proj=proj_b,
        token="tok-beta",
        tool="fetch_inbox",
        args={"since_id": 0, "include_bodies": True},
    )
    assert isinstance(local_inbox, list) and len(local_inbox) == 1
    assert local_inbox[0]["id"] == 1 and local_inbox[0]["subject"] == "Local Row 1"

    # 7) Remote fetch_inbox contract checks:
    # - First page omits peer_cursor, returns signed opaque next_peer_cursor + opaque object peer_message_ref!
    # - limit 0 and 101 rejected!
    # - Mixing with since_id / since_ts / urgent_only=True / topic rejected!
    # - Tampered cursor and foreign-agent cursor rejected with INVALID_PEER_CURSOR!
    for bad_inbox_args in (
        {"mail_capability": MAIL_CAPABILITY_PEER_V1, "limit": 0},
        {"mail_capability": MAIL_CAPABILITY_PEER_V1, "limit": 101},
        {"mail_capability": MAIL_CAPABILITY_PEER_V1, "since_id": 0},
        {"mail_capability": MAIL_CAPABILITY_PEER_V1, "since_ts": "2026-01-01T00:00:00Z"},
        {"mail_capability": MAIL_CAPABILITY_PEER_V1, "urgent_only": True},
        {"mail_capability": MAIL_CAPABILITY_PEER_V1, "topic": "ops"},
    ):
        is_err, _ = _call_node_raw(
            node_root=tmp_path / f"{surface}-b",
            db_file=db_b,
            svc=svc_b,
            agent_name="Beta",
            proj=proj_b,
            token="tok-beta",
            tool="fetch_inbox",
            args=bad_inbox_args,
        )
        assert is_err

    remote_page = _call_node(
        node_root=tmp_path / f"{surface}-b",
        db_file=db_b,
        svc=svc_b,
        agent_name="Beta",
        proj=proj_b,
        token="tok-beta",
        tool="fetch_inbox",
        args={"include_bodies": False, "mail_capability": MAIL_CAPABILITY_PEER_V1},
    )
    assert remote_page["mail_capability"] == MAIL_CAPABILITY_PEER_V1
    assert len(remote_page["items"]) == 1
    beta_next_cursor = remote_page["next_peer_cursor"]
    assert isinstance(beta_next_cursor, str) and beta_next_cursor.startswith("pm1c.")
    msg_ref = remote_page["items"][0]["peer_message_ref"]
    assert isinstance(msg_ref, dict) and set(msg_ref) == {"v", "ref"} and msg_ref["v"] == 1
    assert "body_md" not in remote_page["items"][0]

    # Tampered cursor & foreign-principal cursor MUST fail with INVALID_PEER_CURSOR!
    err_tamper, msg_tamper = _call_node_raw(
        node_root=tmp_path / f"{surface}-b",
        db_file=db_b,
        svc=svc_b,
        agent_name="Beta",
        proj=proj_b,
        token="tok-beta",
        tool="fetch_inbox",
        args={"peer_cursor": beta_next_cursor[:-1] + ("0" if beta_next_cursor[-1] != "0" else "1"), "mail_capability": MAIL_CAPABILITY_PEER_V1},
    )
    assert err_tamper and ERROR_INVALID_PEER_CURSOR in msg_tamper

    err_foreign_cur, msg_foreign_cur = _call_node_raw(
        node_root=tmp_path / f"{surface}-b",
        db_file=db_b,
        svc=svc_b,
        agent_name="Gamma",
        proj=proj_b,
        token="tok-gamma",
        tool="fetch_inbox",
        args={"peer_cursor": beta_next_cursor, "mail_capability": MAIL_CAPABILITY_PEER_V1},
    )
    assert err_foreign_cur and ERROR_INVALID_PEER_CURSOR in msg_foreign_cur

    # Single-item read WITHOUT include_bodies=True OR with non-strict peer_message_ref MUST be rejected on both direct & proxy!
    for bad_single_args in (
        {"peer_message_ref": msg_ref, "mail_capability": MAIL_CAPABILITY_PEER_V1},
        {"peer_message_ref": msg_ref, "include_bodies": False, "mail_capability": MAIL_CAPABILITY_PEER_V1},
        {"peer_message_ref": {"v": "1", "ref": msg_ref["ref"]}, "include_bodies": True, "mail_capability": MAIL_CAPABILITY_PEER_V1},
        {"peer_message_ref": {"v": True, "ref": msg_ref["ref"]}, "include_bodies": True, "mail_capability": MAIL_CAPABILITY_PEER_V1},
        {"peer_message_ref": {"v": 1, "ref": msg_ref["ref"], "extra": 1}, "include_bodies": True, "mail_capability": MAIL_CAPABILITY_PEER_V1},
    ):
        is_err, _ = _call_node_raw(
            node_root=tmp_path / f"{surface}-b",
            db_file=db_b,
            svc=svc_b,
            agent_name="Beta",
            proj=proj_b,
            token="tok-beta",
            tool="fetch_inbox",
            args=bad_single_args,
        )
        assert is_err, f"Expected bad single-item args {bad_single_args!r} to be rejected on {surface}"

    # Single-item read WITH include_bodies=True succeeds for owner Beta!
    single_beta = _call_node(
        node_root=tmp_path / f"{surface}-b",
        db_file=db_b,
        svc=svc_b,
        agent_name="Beta",
        proj=proj_b,
        token="tok-beta",
        tool="fetch_inbox",
        args={"peer_message_ref": msg_ref, "include_bodies": True, "mail_capability": MAIL_CAPABILITY_PEER_V1},
    )
    assert single_beta["items"][0]["body_md"] == "First remote message"

    # Foreign-owner ref AND unknown ref MUST return EXACT IDENTICAL non-disclosing error code & message!
    err_foreign, msg_foreign = _call_node_raw(
        node_root=tmp_path / f"{surface}-b",
        db_file=db_b,
        svc=svc_b,
        agent_name="Gamma",
        proj=proj_b,
        token="tok-gamma",
        tool="fetch_inbox",
        args={"peer_message_ref": msg_ref, "include_bodies": True, "mail_capability": MAIL_CAPABILITY_PEER_V1},
    )
    err_unknown, msg_unknown = _call_node_raw(
        node_root=tmp_path / f"{surface}-b",
        db_file=db_b,
        svc=svc_b,
        agent_name="Gamma",
        proj=proj_b,
        token="tok-gamma",
        tool="fetch_inbox",
        args={
            "peer_message_ref": {"v": 1, "ref": "unknown_nonexistent_tok_9999"},
            "include_bodies": True,
            "mail_capability": MAIL_CAPABILITY_PEER_V1,
        },
    )
    assert err_foreign and err_unknown
    assert ERROR_REMOTE_MESSAGE_NOT_FOUND in msg_foreign
    assert REMOTE_MESSAGE_NOT_FOUND_MESSAGE in msg_foreign
    assert msg_foreign == msg_unknown

    # Wrong ref kind (using message ref as peer_recipient_ref) -> rejected!
    err_kind, _ = _call_node_raw(
        node_root=tmp_path / f"{surface}-b",
        db_file=db_b,
        svc=svc_b,
        agent_name="Beta",
        proj=proj_b,
        token="tok-beta",
        tool="send_message",
        args={
            "peer_recipient_ref": msg_ref,
            "subject": "WrongKind",
            "body_md": "B",
            "request_uuid": str(uuid.uuid4()),
            "mail_capability": MAIL_CAPABILITY_PEER_V1,
        },
    )
    assert err_kind

    # Non-strict peer_message_ref on reply_message MUST also be rejected on both direct & proxy!
    for bad_reply_ref in (
        {"v": "1", "ref": msg_ref["ref"]},
        {"v": True, "ref": msg_ref["ref"]},
        {"v": 1, "ref": msg_ref["ref"], "extra": "x"},
    ):
        err_bad_rep, _ = _call_node_raw(
            node_root=tmp_path / f"{surface}-b",
            db_file=db_b,
            svc=svc_b,
            agent_name="Beta",
            proj=proj_b,
            token="tok-beta",
            tool="reply_message",
            args={
                "peer_message_ref": bad_reply_ref,
                "body_md": "Bad ref reply",
                "request_uuid": str(uuid.uuid4()),
                "mail_capability": MAIL_CAPABILITY_PEER_V1,
            },
        )
        assert err_bad_rep, f"Expected bad reply ref {bad_reply_ref!r} to be rejected on {surface}"

    # Third-party Gamma cannot reply to Beta's remote message!
    err_gamma_reply, _ = _call_node_raw(
        node_root=tmp_path / f"{surface}-b",
        db_file=db_b,
        svc=svc_b,
        agent_name="Gamma",
        proj=proj_b,
        token="tok-gamma",
        tool="reply_message",
        args={
            "peer_message_ref": msg_ref,
            "body_md": "Forbidden third-party reply",
            "request_uuid": str(uuid.uuid4()),
            "mail_capability": MAIL_CAPABILITY_PEER_V1,
        },
    )
    assert err_gamma_reply

    # 8) Local reply (message_id=1) stays local; remote reply (peer_message_ref + request_uuid) returns to Alpha!
    local_reply = _call_node(
        node_root=tmp_path / f"{surface}-b",
        db_file=db_b,
        svc=svc_b,
        agent_name="Beta",
        proj=proj_b,
        token="tok-beta",
        tool="reply_message",
        args={"message_id": 1, "body_md": "Local reply"},
    )
    assert local_reply["count"] == 1
    assert store_a.table_counts()["peer_remote_messages"] == 0

    store_b.update_remote_author_display_snapshot(
        source_instance_id="inst-a",
        source_agent_id=str(agents_a["Alpha"]["id"]),
        display_name_snapshot="RenamedDisplayOnly",
        now=now + 5,
    )
    remote_reply = _call_node(
        node_root=tmp_path / f"{surface}-b",
        db_file=db_b,
        svc=svc_b,
        agent_name="Beta",
        proj=proj_b,
        token="tok-beta",
        tool="reply_message",
        args={
            "peer_message_ref": msg_ref,
            "body_md": "Remote reply back to Alpha",
            "request_uuid": str(uuid.uuid4()),
            "mail_capability": MAIL_CAPABILITY_PEER_V1,
        },
    )
    assert remote_reply["status"] == "Delivered"
    assert remote_reply["thread_key"] == sent["thread_key"]

    alpha_remote = _call_node(
        node_root=tmp_path / f"{surface}-a",
        db_file=db_a,
        svc=svc_a,
        agent_name="Alpha",
        proj=proj_a,
        token="tok-alpha",
        tool="fetch_inbox",
        args={"include_bodies": True, "mail_capability": MAIL_CAPABILITY_PEER_V1},
    )
    assert len(alpha_remote["items"]) == 1
    assert alpha_remote["items"][0]["body_md"] == "Remote reply back to Alpha"
    assert alpha_remote["items"][0]["thread_key"] == sent["thread_key"]


# ---------------------------------------------------------------------------
# 9. True Concurrent Page-Boundary Ingest During Cursor Pagination (P2-9)
# ---------------------------------------------------------------------------


def test_concurrent_page_boundary_ingest_has_zero_duplicates_skips_or_local_impact(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db_a, _, agents_a = _create_isolated_instance_db(
        monkeypatch,
        tmp_path / "conc-a",
        instance_id="inst-a",
        agents=[("Alpha", "open", "tok-a")],
    )
    db_b, proj_b, agents_b = _create_isolated_instance_db(
        monkeypatch,
        tmp_path / "conc-b",
        instance_id="inst-b",
        agents=[("Beta", "open", "tok-b"), ("Gamma", "open", "tok-g")],
    )
    store_a = PeerMailStore(db_a, local_instance_id="inst-a")
    store_b = PeerMailStore(db_b, local_instance_id="inst-b")
    svc_a, svc_b, _tr, now_box = _wire_bidirectional_pair(store_a, store_b)
    now = now_box[0]
    store_b.set_inbound_grant(peer_id="peer-ab", direction="a_to_b", target_agent_id=int(agents_b["Beta"]["id"]), receive_status="approved", now=now)

    # Seed 1 local message on B so we can confirm local since_id/count is completely unaffected.
    _configure_env(monkeypatch, tmp_path / "conc-b", db_file=db_b)
    server_b = mail_app.build_mcp_server(peer_mail_service=svc_b)

    async def _seed_local() -> None:
        async with Client(server_b) as client:
            await client.call_tool(
                "send_message",
                {
                    "project_key": proj_b,
                    "sender_name": "Gamma",
                    "sender_token": "tok-g",
                    "to": ["Beta"],
                    "subject": "Local Untouched",
                    "body_md": "Local body",
                },
            )

    asyncio.run(_seed_local())

    # Seed 3 initial remote messages (IDs 1, 2, 3)
    for idx in range(1, 4):
        svc_a.send_remote_message(
            sender_agent_id=int(agents_a["Alpha"]["id"]),
            to=["@Beta@machine-b"],
            subject=f"Seed-{idx}",
            body_md=f"Body-{idx}",
            request_uuid=str(uuid.uuid4()),
            now=now + idx,
        )

    # Intersect Page 1 read with a REAL concurrent ingest commit using two threads + barriers!
    read_fetched_ev = threading.Event()
    ingest_committed_ev = threading.Event()
    page1_result: dict[str, Any] = {}
    ingest_errors: list[BaseException] = []
    hook_fired = {"done": False}

    def _on_page_boundary() -> None:
        if not hook_fired["done"]:
            hook_fired["done"] = True
            read_fetched_ev.set()
            assert ingest_committed_ev.wait(timeout=5.0), "concurrent ingest thread timed out"

    store_b.on_list_remote_inbox_page = _on_page_boundary

    def _reader_thread() -> None:
        p1 = svc_b.fetch_remote_inbox(target_agent_id=int(agents_b["Beta"]["id"]), limit=2)
        p2 = svc_b.fetch_remote_inbox(
            target_agent_id=int(agents_b["Beta"]["id"]),
            peer_cursor=p1["next_peer_cursor"],
            limit=2,
        )
        p3 = svc_b.fetch_remote_inbox(
            target_agent_id=int(agents_b["Beta"]["id"]),
            peer_cursor=p2["next_peer_cursor"],
            limit=2,
        )
        page1_result["pages"] = (p1, p2, p3)

    def _writer_thread() -> None:
        try:
            assert read_fetched_ev.wait(timeout=5.0), "reader did not reach page boundary"
            svc_a.send_remote_message(
                sender_agent_id=int(agents_a["Alpha"]["id"]),
                to=["@Beta@machine-b"],
                subject="Concurrent-4",
                body_md="Body-4",
                request_uuid=str(uuid.uuid4()),
                now=now + 20,
            )
        except BaseException as exc:  # pragma: no cover - surfaced below
            ingest_errors.append(exc)
        finally:
            ingest_committed_ev.set()

    t_reader = threading.Thread(target=_reader_thread)
    t_writer = threading.Thread(target=_writer_thread)
    t_reader.start()
    t_writer.start()
    t_reader.join(timeout=10.0)
    t_writer.join(timeout=10.0)
    store_b.on_list_remote_inbox_page = None

    assert not ingest_errors, f"Concurrent writer failed: {ingest_errors!r}"
    p1, p2, p3 = page1_result["pages"]
    assert [m["id"] for m in p1["items"]] == [1, 2]
    all_ids = [m["id"] for m in (p1["items"] + p2["items"] + p3["items"])]
    assert all_ids == [1, 2, 3, 4]
    assert len(all_ids) == len(set(all_ids))  # 0 duplicates, 0 skips
    assert any(m["subject"] == "Concurrent-4" for m in p2["items"] + p3["items"])

    # Verify local fetch_inbox(since_id=0) still has exact 1 untouched local message!
    async def _check_local() -> list[dict[str, Any]]:
        async with Client(server_b) as client:
            return _payload(
                await client.call_tool(
                    "fetch_inbox",
                    {"project_key": proj_b, "agent_name": "Beta", "since_id": 0, "include_bodies": True},
                )
            )

    local_after = asyncio.run(_check_local())
    assert isinstance(local_after, list) and len(local_after) == 1
    assert local_after[0]["id"] == 1 and local_after[0]["subject"] == "Local Untouched"


# ---------------------------------------------------------------------------
# 10. Regression Tests: Fixed-Ref Direct Link, Raw-Args Digest Idempotency & Pre-Attempt Transport Check
# ---------------------------------------------------------------------------


def test_alias_rebind_fixed_ref_raw_args_digest_idempotency_and_unattempted_transport(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db_a, _, agents_a = _create_isolated_instance_db(
        monkeypatch,
        tmp_path / "reg-a",
        instance_id="inst-a",
        agents=[("Alpha", "open", "tok-a")],
    )
    db_b1, _, agents_b1 = _create_isolated_instance_db(
        monkeypatch,
        tmp_path / "reg-b1",
        instance_id="inst-b1",
        agents=[("Beta", "open", "tok-b1")],
    )
    db_b2, _, agents_b2 = _create_isolated_instance_db(
        monkeypatch,
        tmp_path / "reg-b2",
        instance_id="inst-b2",
        agents=[("Beta", "open", "tok-b2")],
    )
    store_a = PeerMailStore(db_a, local_instance_id="inst-a")
    store_b1 = PeerMailStore(db_b1, local_instance_id="inst-b1")
    store_b2 = PeerMailStore(db_b2, local_instance_id="inst-b2")

    now = 1_765_000_000
    svc_a, svc_b1, transport, now_box = _wire_bidirectional_pair(
        store_a,
        store_b1,
        peer_id="peer-1",
        inst_a="inst-a",
        inst_b="inst-b1",
        label_a="desk-a",
        label_b="desk-b",
        now=now,
    )
    store_b1.set_inbound_grant(
        peer_id="peer-1",
        direction="a_to_b",
        target_agent_id=int(agents_b1["Beta"]["id"]),
        receive_status="approved",
        now=now,
    )

    alpha_id = int(agents_a["Alpha"]["id"])

    # Obtain two distinct issued peer_recipient_ref tokens for peer-1 while alias 'desk-b' points to peer-1.
    who_1 = svc_a.remote_whois(caller_agent_id=alpha_id, address="Beta@desk-b", now=now)
    who_2 = svc_a.remote_whois(caller_agent_id=alpha_id, address="Beta@desk-b", now=now + 1)
    ref_1 = who_1["peer_recipient_ref"]
    ref_2 = who_2["peer_recipient_ref"]
    assert ref_1 != ref_2

    # Deliver (a) one message by explicit qualified alias 'Beta@desk-b' and (b) one message by ref_1.
    uuid_by_alias = str(uuid.uuid4())
    res_alias = svc_a.send_remote_message(
        sender_agent_id=alpha_id,
        to=["Beta@desk-b"],
        subject="ByAlias",
        body_md="Delivered via alias",
        request_uuid=uuid_by_alias,
        now=now + 2,
    )
    assert res_alias["status"] == "Delivered"
    assert res_alias["payload"]["peer_id"] == "peer-1"

    uuid_by_ref = str(uuid.uuid4())
    res_ref = svc_a.send_remote_message(
        sender_agent_id=alpha_id,
        peer_recipient_ref=ref_1,
        subject="ByRef",
        body_md="Delivered via ref_1",
        request_uuid=uuid_by_ref,
        now=now + 3,
    )
    assert res_ref["status"] == "Delivered"
    assert res_ref["payload"]["peer_id"] == "peer-1"
    assert store_b1.table_counts()["peer_remote_messages"] == 2

    # Now register a SECOND peer pair (peer-2 -> inst-b2) using the SAME alias 'desk-b' at a newer timestamp!
    expires = now + 86_400 * 7
    key_p2 = bytes(range(64, 96))
    store_a.register_peer_link(
        peer_id="peer-2",
        direction="a_to_b",
        local_instance_id="inst-a",
        remote_instance_id="inst-b2",
        remote_label="desk-b",
        role="outbound",
        key_id="K1",
        key=key_p2,
        remote_principal="principal:inst-b2",
        expires_at=expires,
        remote_scope_mode="instance",
        now=now + 10,
    )
    store_b2.register_peer_link(
        peer_id="peer-2",
        direction="a_to_b",
        local_instance_id="inst-b2",
        remote_instance_id="inst-a",
        remote_label="desk-a",
        role="inbound",
        key_id="K1",
        key=key_p2,
        remote_principal="principal:inst-a",
        expires_at=expires,
        remote_scope_mode="instance",
        now=now + 10,
    )
    store_b2.set_inbound_grant(
        peer_id="peer-2",
        direction="a_to_b",
        target_agent_id=int(agents_b2["Beta"]["id"]),
        receive_status="approved",
        now=now + 10,
    )
    svc_b2 = PeerMailService(store_b2, transport=transport, clock=lambda: now_box[0], local_principal="principal:inst-b2")
    transport.register("inst-b2", svc_b2, caller_principal_seen_by_target="principal:inst-a")

    # Confirm alias 'desk-b' now resolves to peer-2!
    current_label_link = store_a.get_outbound_link_by_label("desk-b")
    assert current_label_link is not None and current_label_link["peer_id"] == "peer-2"

    # Regression 1: Brand-new send with previously issued ref_1 (peer-1) MUST NOT re-resolve alias 'desk-b'
    # and MUST deliver cleanly to peer-1 (NOT ADDRESS_UNCONFIRMED and NOT peer-2)!
    res_fixed_route = svc_a.send_remote_message(
        sender_agent_id=alpha_id,
        peer_recipient_ref=ref_1,
        subject="FixedRouteAfterAliasRebind",
        body_md="Still goes to peer-1",
        request_uuid=str(uuid.uuid4()),
        now=now + 15,
    )
    assert res_fixed_route["status"] == "Delivered"
    assert res_fixed_route["payload"]["peer_id"] == "peer-1"
    assert store_b1.table_counts()["peer_remote_messages"] == 3
    assert store_b2.table_counts()["peer_remote_messages"] == 0

    # Regression 2(a): Retrying uuid_by_alias with exact same raw to=['Beta@desk-b'] after alias moved to peer-2
    # MUST return the saved peer-1 Delivered result (NEVER 409 IDEMPOTENCY_CONFLICT)!
    retry_alias = svc_a.send_remote_message(
        sender_agent_id=alpha_id,
        to=["Beta@desk-b"],
        subject="ByAlias",
        body_md="Delivered via alias",
        request_uuid=uuid_by_alias,
        now=now + 16,
    )
    assert retry_alias["status"] == "Delivered"
    assert retry_alias["remote_delivery_id"] == res_alias["remote_delivery_id"]
    assert retry_alias["payload"]["peer_id"] == "peer-1"

    # Regression 2(b): Substituting a DIFFERENTLY ISSUED peer_recipient_ref (ref_2, same recipient!) on uuid_by_ref
    # MUST fail with 409 IDEMPOTENCY_CONFLICT!
    with pytest.raises(PeerMailStoreError) as exc_swap_ref:
        svc_a.send_remote_message(
            sender_agent_id=alpha_id,
            peer_recipient_ref=ref_2,
            subject="ByRef",
            body_md="Delivered via ref_1",
            request_uuid=uuid_by_ref,
            now=now + 17,
        )
    assert exc_swap_ref.value.code == ERROR_IDEMPOTENCY_CONFLICT

    # Switching from peer_recipient_ref to explicit to=['Beta@desk-b'] on uuid_by_ref also conflicts!
    with pytest.raises(PeerMailStoreError) as exc_swap_mode:
        svc_a.send_remote_message(
            sender_agent_id=alpha_id,
            to=["Beta@desk-b"],
            subject="ByRef",
            body_md="Delivered via ref_1",
            request_uuid=uuid_by_ref,
            now=now + 18,
        )
    assert exc_swap_mode.value.code == ERROR_IDEMPOTENCY_CONFLICT

    # Regression 3(a): Detaching transport BEFORE send MUST return saved Queued + attempt_count == 0
    # without calling begin_delivery_attempt; after finalizing to Failed and restoring transport,
    # retrying the SAME request_uuid + identical args MUST return saved Failed (NEVER 409 INVALID_REQUEST)!
    svc_a.transport = None
    uuid_no_tr = str(uuid.uuid4())
    res_no_tr = svc_a.send_remote_message(
        sender_agent_id=alpha_id,
        peer_recipient_ref=ref_1,
        subject="NoTransport",
        body_md="Cannot start I/O",
        request_uuid=uuid_no_tr,
        now=now + 20,
    )
    assert res_no_tr["status"] == "Queued"
    assert res_no_tr["attempt_count"] == 0
    assert res_no_tr["delivery_key"] == {
        "source_instance_id": "inst-a",
        "remote_delivery_id": res_no_tr["remote_delivery_id"],
    }
    outbox_no_tr_id = int(res_no_tr["payload"]["outbox_id"])
    row_no_tr = store_a.get_outbox_message(outbox_no_tr_id)
    assert row_no_tr is not None
    assert row_no_tr["status"] == "Queued"
    assert int(row_no_tr["attempt_count"]) == 0
    assert row_no_tr["first_attempt_at"] is None
    finalized_no_tr = store_a.finalize_unattempted_outbox(
        outbox_no_tr_id,
        terminal_status="Failed",
        reason="transport unavailable",
        now=now + 21,
    )
    assert finalized_no_tr["status"] == "Failed"

    # Restore working transport and retry exact same request_uuid + args -> returns saved Failed, 0 wire calls!
    svc_a.transport = transport
    history_before_failed_retry = len(transport.history)
    retry_failed = svc_a.send_remote_message(
        sender_agent_id=alpha_id,
        peer_recipient_ref=ref_1,
        subject="NoTransport",
        body_md="Cannot start I/O",
        request_uuid=uuid_no_tr,
        now=now + 22,
    )
    assert retry_failed["status"] == "Failed"
    assert retry_failed["attempt_count"] == 0
    assert retry_failed["delivery_key"] == res_no_tr["delivery_key"]
    assert retry_failed["remote_delivery_id"] == res_no_tr["remote_delivery_id"]
    assert len(transport.history) == history_before_failed_retry

    # Regression 3(b): Transport present but remote instance unreachable (can_deliver == False)
    # MUST ALSO return saved Queued + attempt_count == 0 (NEVER raise 503!), allow finalization to Expired,
    # and return saved Expired on retry after transport recovery!
    svc_a.transport = InMemoryPeerTransport()
    unroutable_uuid = str(uuid.uuid4())
    res_unroute = svc_a.send_remote_message(
        sender_agent_id=alpha_id,
        peer_recipient_ref=ref_1,
        subject="Unroutable",
        body_md="No route registered",
        request_uuid=unroutable_uuid,
        now=now + 23,
    )
    assert res_unroute["status"] == "Queued"
    assert res_unroute["attempt_count"] == 0
    outbox_unroute_id = int(res_unroute["payload"]["outbox_id"])
    row_unroute = store_a.get_outbox_message(outbox_unroute_id)
    assert row_unroute is not None
    assert row_unroute["status"] == "Queued" and int(row_unroute["attempt_count"]) == 0 and row_unroute["first_attempt_at"] is None
    finalized_unroute = store_a.finalize_unattempted_outbox(
        outbox_unroute_id,
        terminal_status="Expired",
        reason="unroutable before attempt",
        now=now + 24,
    )
    assert finalized_unroute["status"] == "Expired"

    svc_a.transport = transport
    retry_expired = svc_a.send_remote_message(
        sender_agent_id=alpha_id,
        peer_recipient_ref=ref_1,
        subject="Unroutable",
        body_md="No route registered",
        request_uuid=unroutable_uuid,
        now=now + 25,
    )
    assert retry_expired["status"] == "Expired"
    assert retry_expired["attempt_count"] == 0
    assert retry_expired["delivery_key"] == res_unroute["delivery_key"]

    # Regression 4: Concurrent request_uuid race inside enqueue_outbox_message MUST dispatch using
    # the persisted outbox row's fixed route (peer-1), NOT the caller's pre-resolved alias link (peer-2)!
    race_uuid = str(uuid.uuid4())
    race_args_digest = peer_store_mod.compute_send_request_args_digest(
        to=["Beta@desk-b"],
        peer_recipient_ref=None,
        subject="ConcurrentRaceRoute",
        body_md="Must use persisted peer-1 route",
        importance="normal",
        ack_required=False,
        topic=None,
    )
    link_p1 = store_a.get_outbound_link_by_peer("peer-1", "a_to_b")
    assert link_p1 is not None
    conf_p1 = svc_a.confirm_remote_address(
        link=link_p1,
        source_agent_id=alpha_id,
        target_name="Beta",
        use_cache=False,
        now=now + 30,
    )
    b1_count_before = store_b1.table_counts()["peer_remote_messages"]
    b2_count_before = store_b2.table_counts()["peer_remote_messages"]

    def _inject_peer1_outbox_before_commit() -> None:
        # Simulate another concurrent caller winning the (alpha_id, race_uuid) insert on peer-1
        # right after this caller passed lookup_outbox_by_request_uuid and pre-resolved peer-2!
        store_a.enqueue_outbox_message(
            operation_kind="send",
            request_uuid=race_uuid,
            request_args_digest=race_args_digest,
            peer_id="peer-1",
            direction="a_to_b",
            source_agent_id=alpha_id,
            target_agent_id=str(conf_p1["target_agent_id"]),
            target_name="Beta",
            confirmation_id=str(conf_p1["confirmation_id"]),
            confirmation_expires_at=int(conf_p1["expires_at"]),
            origin_instance_id="inst-a",
            origin_thread_id=str(uuid.uuid4()),
            reply_to=None,
            subject="ConcurrentRaceRoute",
            body_md="Must use persisted peer-1 route",
            importance="normal",
            ack_required=False,
            topic=None,
            now=now + 30,
        )

    svc_a.before_outbox_enqueue_commit = _inject_peer1_outbox_before_commit
    try:
        # Alias 'desk-b' currently points to peer-2, so this call pre-resolves peer-2 before enqueue!
        race_result = svc_a.send_remote_message(
            sender_agent_id=alpha_id,
            to=["Beta@desk-b"],
            subject="ConcurrentRaceRoute",
            body_md="Must use persisted peer-1 route",
            request_uuid=race_uuid,
            now=now + 30,
        )
    finally:
        svc_a.before_outbox_enqueue_commit = None

    assert race_result["status"] == "Delivered"
    assert race_result["payload"]["peer_id"] == "peer-1"
    assert store_b1.table_counts()["peer_remote_messages"] == b1_count_before + 1
    assert store_b2.table_counts()["peer_remote_messages"] == b2_count_before

    # Regression 5(a): Pre-lock race where unattempted Failed finalization commits right before
    # claim_initial_delivery_attempt acquires BEGIN IMMEDIATE -> MUST return saved delivery_key + Failed,
    # attempt_count == 0, 0 wire calls, and NEVER raise 409 INVALID_REQUEST!
    svc_a.transport = None
    race_fail_uuid = str(uuid.uuid4())
    queued_for_fail = svc_a.send_remote_message(
        sender_agent_id=alpha_id,
        peer_recipient_ref=ref_1,
        subject="RaceBeforeAttemptFail",
        body_md="Will be finalized Failed before claim lock",
        request_uuid=race_fail_uuid,
        now=now + 40,
    )
    assert queued_for_fail["status"] == "Queued" and queued_for_fail["attempt_count"] == 0
    queued_fail_id = int(queued_for_fail["payload"]["outbox_id"])

    svc_a.transport = transport
    hist_before_fail_race = len(transport.history)
    svc_a.before_attempt_commit = lambda: store_a.finalize_unattempted_outbox(
        queued_fail_id,
        terminal_status="Failed",
        reason="concurrent unattempted failure",
        now=now + 41,
    )
    try:
        res_race_fail = svc_a.send_remote_message(
            sender_agent_id=alpha_id,
            peer_recipient_ref=ref_1,
            subject="RaceBeforeAttemptFail",
            body_md="Will be finalized Failed before claim lock",
            request_uuid=race_fail_uuid,
            now=now + 41,
        )
    finally:
        svc_a.before_attempt_commit = None

    assert res_race_fail["status"] == "Failed"
    assert res_race_fail["attempt_count"] == 0
    assert res_race_fail["delivery_key"] == queued_for_fail["delivery_key"]
    assert res_race_fail["remote_delivery_id"] == queued_for_fail["remote_delivery_id"]
    assert len(transport.history) == hist_before_fail_race

    # Regression 5(b): Pre-lock race where another caller claims the initial attempt (Delivery unknown,
    # attempt_count == 1) right before claim_initial_delivery_attempt acquires BEGIN IMMEDIATE ->
    # MUST NOT double-attempt (attempt_count stays 1, 0 wire calls) and returns saved Delivery unknown!
    svc_a.transport = None
    race_dup_uuid = str(uuid.uuid4())
    queued_for_dup = svc_a.send_remote_message(
        sender_agent_id=alpha_id,
        peer_recipient_ref=ref_1,
        subject="RaceBeforeAttemptDouble",
        body_md="Another thread claims initial attempt first",
        request_uuid=race_dup_uuid,
        now=now + 42,
    )
    assert queued_for_dup["status"] == "Queued" and queued_for_dup["attempt_count"] == 0
    queued_dup_id = int(queued_for_dup["payload"]["outbox_id"])

    svc_a.transport = transport
    hist_before_dup_race = len(transport.history)
    svc_a.before_attempt_commit = lambda: store_a.claim_initial_delivery_attempt(
        queued_dup_id,
        now=now + 43,
    )
    try:
        res_race_dup = svc_a.send_remote_message(
            sender_agent_id=alpha_id,
            peer_recipient_ref=ref_1,
            subject="RaceBeforeAttemptDouble",
            body_md="Another thread claims initial attempt first",
            request_uuid=race_dup_uuid,
            now=now + 43,
        )
    finally:
        svc_a.before_attempt_commit = None

    assert res_race_dup["status"] == "Delivery unknown"
    assert res_race_dup["attempt_count"] == 1
    assert res_race_dup["delivery_key"] == queued_for_dup["delivery_key"]
    assert res_race_dup["remote_delivery_id"] == queued_for_dup["remote_delivery_id"]
    assert len(transport.history) == hist_before_dup_race
    persisted_dup = store_a.get_outbox_message(queued_dup_id)
    assert persisted_dup is not None
    assert persisted_dup["status"] == "Delivery unknown" and int(persisted_dup["attempt_count"]) == 1


async def _run_direct_tool(server: Any, tool: str, args: dict[str, Any]) -> Any:
    async with Client(server) as client:
        return _payload(await client.call_tool(tool, args))
