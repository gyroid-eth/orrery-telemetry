"""Focused tests for the optional wake parameter across legacy Mail, global S2b, and dashboard spawn."""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
import sys
from typing import Any
import uuid

from fastmcp import Client
import pytest

from agentstack_mail import app, config, db
from agentstack_mail.global_s2b import S2bRuntime
from agentstack_mail.global_s2b_contract import make_intent, resume_intent
from agentstack_mail.global_server import GlobalError
from agentstack_mail.namespace_store import changed

from test_global_server_s2b import owner, prepared_for, send


def _configure_legacy_runtime(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    signals_dir = tmp_path / "signals"
    monkeypatch.setenv("AGENTSTACK_MAIL_ENV_FILE", str(tmp_path / "missing.env"))
    monkeypatch.setenv(
        "AGENTSTACK_MAIL_DATABASE_URL",
        f"sqlite+aiosqlite:///{tmp_path / 'mail.sqlite3'}",
    )
    monkeypatch.setenv("AGENTSTACK_MAIL_STORAGE_ROOT", str(tmp_path / "archive"))
    monkeypatch.setenv("AGENTSTACK_MAIL_NOTIFICATIONS_ENABLED", "true")
    monkeypatch.setenv("AGENTSTACK_MAIL_NOTIFICATIONS_SIGNALS_DIR", str(signals_dir))
    monkeypatch.setenv("AGENTSTACK_MAIL_AGENT_NAME_ENFORCEMENT_MODE", "passthrough")
    monkeypatch.setenv("AGENTSTACK_MAIL_TOOLS_LOG_ENABLED", "false")
    db.reset_database_state()
    config.clear_settings_cache()
    return signals_dir


def _signal_recipients(signals_dir: Path) -> list[str]:
    if not signals_dir.exists():
        return []
    found: list[str] = []
    for path in sorted(signals_dir.rglob("*.signal")):
        posix = path.as_posix()
        if "/agents/" in posix:
            found.append(posix.split("/agents/", 1)[1].split("/", 1)[0])
    return sorted(found)


def _clear_signals(signals_dir: Path) -> None:
    if not signals_dir.exists():
        return
    for path in signals_dir.rglob("*.signal"):
        path.unlink()


def _result_text(result: Any) -> str:
    parts = [str(getattr(block, "text", block)) for block in getattr(result, "content", []) or []]
    if getattr(result, "structured_content", None) is not None:
        parts.append(repr(result.structured_content))
    return "\n".join(parts)


async def _setup_legacy_agents(client: Client, project: str) -> dict[str, str]:
    res = await client.call_tool("ensure_project", {"human_key": project}, raise_on_error=False)
    assert res.is_error is False, _result_text(res)
    tokens: dict[str, str] = {}
    for name in ("GreenCastle", "BlueLake", "RedStone", "GoldPine"):
        token = f"tok-{name}"
        tokens[name] = token
        res = await client.call_tool(
            "register_agent",
            {
                "project_key": project,
                "program": "test",
                "model": "test",
                "name": name,
                "registration_token": token,
            },
            raise_on_error=False,
        )
        assert res.is_error is False, _result_text(res)
        res = await client.call_tool(
            "set_contact_policy",
            {"project_key": project, "agent_name": name, "policy": "open"},
            raise_on_error=False,
        )
        assert res.is_error is False, _result_text(res)
    return tokens


_OMIT = object()


@pytest.mark.parametrize(
    "wake,expected_signals",
    [
        (_OMIT, ["BlueLake", "RedStone"]),
        (None, ["BlueLake", "RedStone"]),
        ("all", ["BlueLake", "GoldPine", "RedStone"]),
        ("to", ["BlueLake"]),
        ("none", []),
    ],
)
def test_legacy_send_and_reply_wake_modes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    wake: Any,
    expected_signals: list[str],
) -> None:
    signals_dir = _configure_legacy_runtime(monkeypatch, tmp_path)
    project = str(tmp_path / "project")

    async def run() -> None:
        async with Client(app.build_mcp_server()) as client:
            tokens = await _setup_legacy_agents(client, project)

            send_args: dict[str, Any] = {
                "project_key": project,
                "sender_name": "GreenCastle",
                "sender_token": tokens["GreenCastle"],
                "to": ["BlueLake"],
                "cc": ["RedStone"],
                "bcc": ["GoldPine"],
                "subject": f"Wake mode {'omitted' if wake is _OMIT else wake}",
                "body_md": "Testing wake delivery.",
            }
            if wake is not _OMIT:
                send_args["wake"] = wake

            sent = await client.call_tool("send_message", send_args, raise_on_error=False)
            assert sent.is_error is False, _result_text(sent)
            assert _signal_recipients(signals_dir) == expected_signals

            # All recipients receive the message in their inbox regardless of wake mode.
            for recipient, expected_kind in (
                ("BlueLake", "to"),
                ("RedStone", "cc"),
                ("GoldPine", "bcc"),
            ):
                inbox = await client.call_tool(
                    "fetch_inbox",
                    {
                        "project_key": project,
                        "agent_name": recipient,
                        "limit": 10,
                        "include_bodies": False,
                    },
                    raise_on_error=False,
                )
                assert inbox.is_error is False, _result_text(inbox)
                items = inbox.structured_content["result"]
                assert len(items) == 1
                assert items[0]["kind"] == expected_kind

            message_id = sent.structured_content["deliveries"][0]["payload"]["id"]
            _clear_signals(signals_dir)

            reply_args: dict[str, Any] = {
                "project_key": project,
                "message_id": message_id,
                "sender_name": "GreenCastle",
                "body_md": "Reply testing wake delivery.",
                "to": ["BlueLake"],
                "cc": ["RedStone"],
                "bcc": ["GoldPine"],
            }
            if wake is not _OMIT:
                reply_args["wake"] = wake

            replied = await client.call_tool("reply_message", reply_args, raise_on_error=False)
            assert replied.is_error is False, _result_text(replied)
            assert _signal_recipients(signals_dir) == expected_signals

            for recipient in ("BlueLake", "RedStone", "GoldPine"):
                inbox = await client.call_tool(
                    "fetch_inbox",
                    {
                        "project_key": project,
                        "agent_name": recipient,
                        "limit": 10,
                        "include_bodies": False,
                    },
                    raise_on_error=False,
                )
                assert inbox.is_error is False, _result_text(inbox)
                assert len(inbox.structured_content["result"]) == 2

    try:
        asyncio.run(run())
    finally:
        db.reset_database_state()
        config.clear_settings_cache()


def test_legacy_invalid_wake_raises_invalid_argument(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    signals_dir = _configure_legacy_runtime(monkeypatch, tmp_path)
    project = str(tmp_path / "project")

    with pytest.raises(app.ToolExecutionError) as exc_info:
        app._normalize_wake_mode("quiet")
    assert exc_info.value.error_type == "INVALID_ARGUMENT"
    assert exc_info.value.data == {"argument": "wake"}

    async def run() -> None:
        async with Client(app.build_mcp_server()) as client:
            tokens = await _setup_legacy_agents(client, project)
            bad_send = await client.call_tool(
                "send_message",
                {
                    "project_key": project,
                    "sender_name": "GreenCastle",
                    "sender_token": tokens["GreenCastle"],
                    "to": ["BlueLake"],
                    "subject": "Invalid wake",
                    "body_md": "Should fail.",
                    "wake": "quiet",
                },
                raise_on_error=False,
            )
            assert bad_send.is_error is True
            assert "wake must be one of 'all', 'to', or 'none'" in _result_text(bad_send)
            assert _signal_recipients(signals_dir) == []

            seed = await client.call_tool(
                "send_message",
                {
                    "project_key": project,
                    "sender_name": "GreenCastle",
                    "sender_token": tokens["GreenCastle"],
                    "to": ["BlueLake"],
                    "subject": "Seed",
                    "body_md": "Seed body.",
                    "wake": "none",
                },
                raise_on_error=False,
            )
            assert seed.is_error is False, _result_text(seed)
            message_id = seed.structured_content["deliveries"][0]["payload"]["id"]

            bad_reply = await client.call_tool(
                "reply_message",
                {
                    "project_key": project,
                    "message_id": message_id,
                    "sender_name": "GreenCastle",
                    "body_md": "Invalid reply wake.",
                    "wake": "quiet",
                },
                raise_on_error=False,
            )
            assert bad_reply.is_error is True
            assert "wake must be one of 'all', 'to', or 'none'" in _result_text(bad_reply)
            assert _signal_recipients(signals_dir) == []

    try:
        asyncio.run(run())
    finally:
        db.reset_database_state()
        config.clear_settings_cache()


@pytest.fixture
def s2b_prepared(monkeypatch: pytest.MonkeyPatch):
    for state in prepared_for(monkeypatch):
        runtime = S2bRuntime(state["config_path"])
        # Make agents 2, 3, and 4 active and open so sender 1 can target to/cc/bcc.
        with runtime.transaction(write=True) as conn:
            conn.execute("UPDATE agents SET contact_policy='open' WHERE id IN (2, 3)")
            conn.execute(
                "UPDATE agents SET retired_at=NULL, contact_policy='open', "
                "registration_token='fixture-owner-four', credential_generation=1 WHERE id=4"
            )
            changed(conn)
        yield state


def _dirty_recipients(runtime: S2bRuntime, message_id: int) -> list[int]:
    with runtime.transaction() as conn:
        rows = conn.execute(
            "SELECT recipient_agent_id FROM global_signal_dirty WHERE message_id=? ORDER BY recipient_agent_id",
            (message_id,),
        ).fetchall()
    return [row[0] for row in rows]


@pytest.mark.parametrize(
    "wake_extra,expected_dirty",
    [
        ({}, [2, 3, 4]),
        ({"wake": None}, [2, 3, 4]),
        ({"wake": "all"}, [2, 3, 4]),
        ({"wake": "to"}, [2]),
        ({"wake": "none"}, []),
    ],
)
def test_global_s2b_send_and_reply_wake_modes(
    s2b_prepared: dict[str, Any],
    wake_extra: dict[str, Any],
    expected_dirty: list[int],
) -> None:
    runtime = S2bRuntime(s2b_prepared["config_path"])

    sent = runtime.apply(
        "send_message",
        send(
            s2b_prepared,
            cc_agent_ids=[3],
            bcc_agent_ids=[4],
            **wake_extra,
        ),
    )
    mid = sent["message_id"]
    assert _dirty_recipients(runtime, mid) == expected_dirty
    runtime.reconcile(batch_limit=100)
    for aid in (2, 3, 4):
        sig = runtime.runtime_root / "signals/agents" / str(aid) / f"{mid}.signal"
        assert sig.exists() is (aid in expected_dirty)
        # All recipients still see the message via search_messages.
        page = runtime.apply(
            "search_messages",
            {
                "expected_server_instance_id": s2b_prepared["config"]["mail_instance_id"],
                "candidate_generation": s2b_prepared["config"]["candidate_generation"],
                "authority_epoch": s2b_prepared["config"]["authority_epoch"],
                "agent_id": aid,
                "registration_token": {
                    2: "fixture-owner-two",
                    3: "fixture-owner-three",
                    4: "fixture-owner-four",
                }[aid],
                "expected_credential_generation": {2: 9, 3: 2, 4: 1}[aid],
                "query": "",
                "limit": 10,
            },
        )
        assert any(item["id"] == mid for item in page["items"])

    replied = runtime.apply(
        "reply_message",
        owner(
            s2b_prepared,
            1,
            message_id=mid,
            body_md="reply wake check",
            to_agent_ids=[2],
            cc_agent_ids=[3],
            bcc_agent_ids=[4],
            request_id=str(uuid.uuid4()),
            **wake_extra,
        ),
    )
    reply_mid = replied["message_id"]
    assert _dirty_recipients(runtime, reply_mid) == expected_dirty
    runtime.reconcile(batch_limit=100)
    for aid in (2, 3, 4):
        sig = runtime.runtime_root / "signals/agents" / str(aid) / f"{reply_mid}.signal"
        assert sig.exists() is (aid in expected_dirty)


def test_global_s2b_invalid_wake_and_intent_normalization(s2b_prepared: dict[str, Any]) -> None:
    runtime = S2bRuntime(s2b_prepared["config_path"])

    with pytest.raises(GlobalError, match="ARGUMENTS_UNSUPPORTED"):
        runtime.apply("send_message", send(s2b_prepared, wake="quiet"))

    with pytest.raises(GlobalError, match="ARGUMENTS_UNSUPPORTED"):
        runtime.apply(
            "reply_message",
            owner(
                s2b_prepared,
                2,
                message_id=101,
                body_md="bad wake",
                wake="quiet",
                request_id=str(uuid.uuid4()),
            ),
        )

    # Omitted wake and wake=None normalize identically in canonical_intent/request_hash.
    rid = str(uuid.uuid4())
    base = owner(
        s2b_prepared,
        1,
        request_id=rid,
        subject="hello",
        body_md="body",
        to_agent_ids=[2],
    )
    omitted = make_intent("send_message", base)
    explicit_none = make_intent("send_message", {**base, "wake": None})
    explicit_all = make_intent("send_message", {**base, "wake": "all"})
    assert omitted["canonical_intent"]["wake"] == "all"
    assert omitted["request_hash"] == explicit_none["request_hash"] == explicit_all["request_hash"]
    resumed = resume_intent(explicit_none, owner(s2b_prepared, 1))
    assert resumed["wake"] == "all"


def test_dashboard_spawn_task_mail_passes_wake_to(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    repo_root = Path(__file__).resolve().parents[3]
    dashboard_dir = str(repo_root / "dashboard")
    if dashboard_dir not in sys.path:
        sys.path.insert(0, dashboard_dir)
    spec = importlib.util.spec_from_file_location(
        "dashboard_server_wake_test", repo_root / "dashboard" / "server.py"
    )
    assert spec is not None and spec.loader is not None
    server = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, server)
    spec.loader.exec_module(server)

    launcher = tmp_path / "spawn_child.sh"
    launcher.write_text("#!/bin/bash\n")
    launcher.chmod(0o755)
    calls: list[tuple[str, dict[str, Any]]] = []
    parent_token = "parent-token"
    parent_profile = {
        "id": 71, "name": "GreenCastle", "project_id": 1,
        "program": "claude-code", "model": "test-model",
    }

    def fake_mcp(method: str, args: dict[str, Any], timeout: int = 15) -> dict[str, Any]:
        calls.append((method, args))
        if method == "whois":
            assert args["agent_name"] == parent_profile["name"]
            return {"ok": True, "data": parent_profile}
        if method == "register_agent" and "existing_agent_id" in args:
            assert args["existing_agent_id"] == parent_profile["id"]
            assert args["registration_token"] == parent_token
            return {"ok": True, "data": parent_profile}
        return {
            "ok": True,
            "data": (
                {
                    "id": 72,
                    "name": "BlueLake",
                    "registration_token": "server-child-token",
                }
                if method == "register_agent"
                else {}
            ),
        }

    monkeypatch.setattr(server, "SPAWN_SCRIPT", str(launcher))
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    (runtime / "agent_token_GreenCastle").write_text(parent_token)
    monkeypatch.setattr(server, "RUNTIME_DIR", str(runtime))
    monkeypatch.setattr(server, "HERE", str(tmp_path))
    monkeypatch.setattr(server, "_project_key", lambda: "/project")
    monkeypatch.setattr(server, "_suggest_any_spawn_name", lambda: "BlueLake")
    monkeypatch.setattr(server, "_mcp_call", fake_mcp)
    # The spawn looks up the claude a child would run; "" means found, version unknown.
    monkeypatch.setattr(server, "_bind_claude_child_cli_path", lambda _hooks_dir: "")
    monkeypatch.setattr(server.time, "sleep", lambda _: None)
    monkeypatch.setattr(server.subprocess, "Popen", lambda *a, **k: None)
    # tmux answers every launch check: the child session is live.
    monkeypatch.setattr(
        server, "_tmux_run",
        lambda *a, **k: type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})(),
    )
    monkeypatch.setattr(
        server.subprocess, "run", lambda *a, **k: type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
    )

    result = server.do_spawn({"parent": "GreenCastle", "task": "Run checks", "dir": str(tmp_path)})
    assert result["ok"] is True, result
    send_calls = [args for method, args in calls if method == "send_message"]
    assert len(send_calls) == 1
    assert send_calls[0]["to"] == ["BlueLake"]
    assert send_calls[0]["bcc"] == ["GreenCastle"]
    assert send_calls[0]["wake"] == "to"
