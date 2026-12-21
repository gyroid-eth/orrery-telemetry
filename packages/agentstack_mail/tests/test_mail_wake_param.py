"""Focused tests for the optional wake parameter across legacy Mail and dashboard spawn."""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
import sys
from typing import Any

from fastmcp import Client
import pytest

from agentstack_mail import app, config, db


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
