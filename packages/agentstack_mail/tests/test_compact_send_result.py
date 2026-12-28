"""Token-efficiency seams around message delivery.

Two independent behaviors, both measured on 2026-08-13:

- The send/reply tool result echoed the full body back to the sender at ~2.5×
  the body's size (content text + structuredContent both carry it).
  ``AGENTSTACK_MAIL_COMPACT_SEND_RESULT=true`` drops the echo and is the
  product default; an explicit false retains the compatibility shape.
- Notification signals carried no body, so every recipient paid a fetch_inbox
  round trip even for a one-word message — the dominant share of
  notification→reply latency. Signals carry up to 2000 body characters.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client

from agentstack_mail import app, config, db


def _configure(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **env: str) -> None:
    monkeypatch.setenv("AGENTSTACK_MAIL_ENV_FILE", str(tmp_path / "missing.env"))
    monkeypatch.setenv(
        "AGENTSTACK_MAIL_DATABASE_URL",
        f"sqlite+aiosqlite:///{tmp_path / 'mail.sqlite3'}",
    )
    monkeypatch.setenv("AGENTSTACK_MAIL_STORAGE_ROOT", str(tmp_path / "archive"))
    monkeypatch.setenv(
        "AGENTSTACK_MAIL_NOTIFICATIONS_SIGNALS_DIR", str(tmp_path / "signals")
    )
    monkeypatch.setenv("AGENTSTACK_MAIL_TOOLS_LOG_ENABLED", "false")
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    db.reset_database_state()
    config.clear_settings_cache()


async def _send(tmp_path: Path, body_md: str) -> dict[str, Any]:
    project_key = str(tmp_path / "project")
    async with Client(app.build_mcp_server()) as client:
        await client.call_tool("ensure_project", {"human_key": project_key})
        for name in ("BlueLake", "GreenCastle"):
            await client.call_tool(
                "register_agent",
                {
                    "project_key": project_key,
                    "program": "claude-code",
                    "model": "test-model",
                    "name": name,
                    "task_description": "compact-send-result test",
                },
            )
        result = await client.call_tool(
            "send_message",
            {
                "project_key": project_key,
                "sender_name": "BlueLake",
                "to": ["GreenCastle"],
                "subject": "probe",
                "body_md": body_md,
            },
        )
    return result.structured_content or result.data


def test_default_drops_the_body_echo(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _configure(monkeypatch, tmp_path)
    result = asyncio.run(_send(tmp_path, "hello compact"))
    payload = result["deliveries"][0]["payload"]
    assert "body_md" not in payload
    assert payload["body_omitted"] is True


def test_explicit_false_keeps_the_body_echo(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _configure(
        monkeypatch, tmp_path, AGENTSTACK_MAIL_COMPACT_SEND_RESULT="false"
    )
    body = "x" * 2000
    result = asyncio.run(_send(tmp_path, body))
    payload = result["deliveries"][0]["payload"]
    assert payload["body_md"] == body
    assert "body_omitted" not in payload


def _read_signal(tmp_path: Path) -> dict[str, Any]:
    signal_root = tmp_path / "signals"
    files = sorted(signal_root.rglob("*.signal"))
    assert files, "no signal file was written"
    return json.loads(files[-1].read_text(encoding="utf-8"))


def test_signal_carries_body_by_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _configure(
        monkeypatch, tmp_path, AGENTSTACK_MAIL_NOTIFICATIONS_ENABLED="true"
    )
    asyncio.run(_send(tmp_path, "しりとり: すいか"))
    message = _read_signal(tmp_path)["message"]
    assert message["body_snippet"] == "しりとり: すいか"
    assert message["body_truncated"] is False


def test_explicit_false_keeps_signal_metadata_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _configure(
        monkeypatch,
        tmp_path,
        AGENTSTACK_MAIL_NOTIFICATIONS_ENABLED="true",
        AGENTSTACK_MAIL_NOTIFICATIONS_INCLUDE_BODY="false",
    )
    asyncio.run(_send(tmp_path, "しりとり: すいか"))
    message = _read_signal(tmp_path)["message"]
    assert "body_snippet" not in message
    assert "body_truncated" not in message


async def _fetch(tmp_path: Path, agent: str) -> None:
    project_key = str(tmp_path / "project")
    async with Client(app.build_mcp_server()) as client:
        await client.call_tool(
            "fetch_inbox", {"project_key": project_key, "agent_name": agent}
        )


def _signal_files(tmp_path: Path) -> list[Path]:
    return sorted((tmp_path / "signals").rglob("*.signal"))


@pytest.mark.parametrize("tool", ["mark_message_read", "acknowledge_message"])
def test_explicit_receipt_clears_only_that_messages_signal(monkeypatch, tmp_path, tool):
    _configure(monkeypatch, tmp_path, AGENTSTACK_MAIL_NOTIFICATIONS_ENABLED="true",
               AGENTSTACK_MAIL_SIGNAL_CLEAR_GRACE_SECONDS="60")
    payload = asyncio.run(_send(tmp_path, "Read this exact message"))["deliveries"][0]["payload"]
    signal, = _signal_files(tmp_path)
    other = signal.with_name(f"{payload['id'] + 1}.signal")
    other.touch()

    async def receipt():
        async with Client(app.build_mcp_server()) as client:
            await client.call_tool(tool, {"project_key": str(tmp_path / "project"),
                                         "agent_name": "GreenCastle", "message_id": payload["id"]})

    asyncio.run(receipt())
    assert _signal_files(tmp_path) == [other]


def test_default_grace_lets_a_fresh_signal_survive_a_racing_fetch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _configure(
        monkeypatch, tmp_path, AGENTSTACK_MAIL_NOTIFICATIONS_ENABLED="true"
    )
    asyncio.run(_send(tmp_path, "fresh"))
    assert _signal_files(tmp_path)
    asyncio.run(_fetch(tmp_path, "GreenCastle"))
    assert _signal_files(tmp_path)


def test_explicit_zero_fetch_clears_a_fresh_signal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _configure(
        monkeypatch,
        tmp_path,
        AGENTSTACK_MAIL_NOTIFICATIONS_ENABLED="true",
        AGENTSTACK_MAIL_SIGNAL_CLEAR_GRACE_SECONDS="0",
    )
    asyncio.run(_send(tmp_path, "fresh"))
    signal, = _signal_files(tmp_path)
    directory = signal.parent.stat()
    asyncio.run(_fetch(tmp_path, "GreenCastle"))
    assert not _signal_files(tmp_path)
    assert os.path.samestat(signal.parent.stat(), directory)


def test_grace_window_lets_a_fresh_signal_survive_a_racing_fetch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    # The 2026-08-13 race: recipient's own poll fetched (clearing signals)
    # in the window before the watcher injected, and the push notification
    # vanished. With a grace window the fresh signal survives the fetch.
    _configure(
        monkeypatch,
        tmp_path,
        AGENTSTACK_MAIL_NOTIFICATIONS_ENABLED="true",
        AGENTSTACK_MAIL_SIGNAL_CLEAR_GRACE_SECONDS="30",
    )
    asyncio.run(_send(tmp_path, "racing"))
    assert _signal_files(tmp_path)
    asyncio.run(_fetch(tmp_path, "GreenCastle"))
    assert _signal_files(tmp_path), "fresh signal must survive the racing fetch"


def test_grace_window_still_clears_signals_older_than_the_window(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import os as _os
    import time as _time

    _configure(
        monkeypatch,
        tmp_path,
        AGENTSTACK_MAIL_NOTIFICATIONS_ENABLED="true",
        AGENTSTACK_MAIL_SIGNAL_CLEAR_GRACE_SECONDS="30",
    )
    asyncio.run(_send(tmp_path, "old"))
    files = _signal_files(tmp_path)
    assert files
    aged = _time.time() - 120
    for f in files:
        _os.utime(f, (aged, aged))
    asyncio.run(_fetch(tmp_path, "GreenCastle"))
    assert not _signal_files(tmp_path), "aged signals are leftovers and must clear"


@pytest.mark.parametrize(("arguments", "left"), [
    ({}, []),
    ({"limit": 1}, ["1"]),
    ({"since_id": 1}, ["1"]),
    ({"before_id": 2}, ["2"]),
    ({"before_id": 1}, ["1", "2"]),
    ({"unread_only": True, "limit": 1}, ["1"]),
    ({"unacked_only": True}, ["1", "2"]),
    ({"urgent_only": True}, ["1", "2"]),
    ({"topic": "elsewhere"}, ["1", "2"]),
])
def test_fetch_clears_only_the_notifications_of_returned_messages(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, arguments: dict[str, Any], left: list[str]
) -> None:
    _configure(
        monkeypatch,
        tmp_path,
        AGENTSTACK_MAIL_NOTIFICATIONS_ENABLED="true",
        AGENTSTACK_MAIL_SIGNAL_CLEAR_GRACE_SECONDS="0",
    )

    async def scenario() -> None:
        await _send(tmp_path, "first")
        await _send(tmp_path, "second")
        async with Client(app.build_mcp_server()) as client:
            await client.call_tool("fetch_inbox", {
                "project_key": str(tmp_path / "project"), "agent_name": "GreenCastle", **arguments})

    asyncio.run(scenario())
    assert [path.stem for path in _signal_files(tmp_path)] == left


def test_waiting_tool_keeps_every_notification(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _configure(
        monkeypatch,
        tmp_path,
        AGENTSTACK_MAIL_NOTIFICATIONS_ENABLED="true",
        AGENTSTACK_MAIL_SIGNAL_CLEAR_GRACE_SECONDS="0",
    )
    monkeypatch.setattr(app, "get_http_headers", lambda: {"x-orrery-keep-notifications": "1"})
    asyncio.run(_send(tmp_path, "from someone else"))
    asyncio.run(_fetch(tmp_path, "GreenCastle"))
    assert len(_signal_files(tmp_path)) == 1


@pytest.mark.parametrize("length", [2000, 2001])
def test_signal_reports_the_2000_character_body_boundary(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, length: int
) -> None:
    _configure(
        monkeypatch,
        tmp_path,
        AGENTSTACK_MAIL_NOTIFICATIONS_ENABLED="true",
        AGENTSTACK_MAIL_NOTIFICATIONS_INCLUDE_BODY="true",
    )
    asyncio.run(_send(tmp_path, "文" * length))
    message = _read_signal(tmp_path)["message"]
    assert message["body_snippet"] == "文" * 2000
    assert message["body_truncated"] is (length > 2000)
