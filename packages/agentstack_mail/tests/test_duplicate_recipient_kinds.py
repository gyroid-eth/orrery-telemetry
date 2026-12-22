"""Tests for deduplicating recipients across to/cc/bcc and non-transient DB errors."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from fastmcp import Client
import pytest
from sqlalchemy.exc import IntegrityError, OperationalError

from agentstack_mail import app, config, db
from agentstack_mail.peer_mail import parse_peer_address


def _configure_runtime(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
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


def _result_text(result: Any) -> str:
    parts = [str(getattr(block, "text", block)) for block in getattr(result, "content", []) or []]
    if getattr(result, "structured_content", None) is not None:
        parts.append(repr(result.structured_content))
    return "\n".join(parts)


async def _setup_agents(client: Client, project: str) -> dict[str, str]:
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


@pytest.mark.parametrize(
    "to,cc,bcc,expected_to,expected_cc,expected_bcc,expected_kinds,expected_signals",
    [
        (["BlueLake"], [], ["BlueLake"], ["BlueLake"], [], [], {"BlueLake": "to"}, ["BlueLake"]),
        (["BlueLake"], ["bluelake"], [], ["BlueLake"], [], [], {"BlueLake": "to"}, ["BlueLake"]),
        (["BlueLake"], ["bluelake"], ["BLUELAKE"], ["BlueLake"], [], [], {"BlueLake": "to"}, ["BlueLake"]),
        (
            ["RedStone"],
            ["BlueLake"],
            ["bluelake"],
            ["RedStone"],
            ["BlueLake"],
            [],
            {"RedStone": "to", "BlueLake": "cc"},
            ["BlueLake", "RedStone"],
        ),
        (
            ["BlueLake"],
            ["RedStone"],
            ["redstone", "GoldPine"],
            ["BlueLake"],
            ["RedStone"],
            ["GoldPine"],
            {"BlueLake": "to", "RedStone": "cc", "GoldPine": "bcc"},
            ["BlueLake", "RedStone"],
        ),
    ],
)
def test_send_message_deduplicates_across_kinds_keeping_strongest(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    to: list[str],
    cc: list[str],
    bcc: list[str],
    expected_to: list[str],
    expected_cc: list[str],
    expected_bcc: list[str],
    expected_kinds: dict[str, str],
    expected_signals: list[str],
) -> None:
    signals_dir = _configure_runtime(monkeypatch, tmp_path)
    project = str(tmp_path / "proj")

    async def _run() -> None:
        server = app.build_mcp_server()
        async with Client(server) as client:
            tokens = await _setup_agents(client, project)
            res = await client.call_tool(
                "send_message",
                {
                    "project_key": project,
                    "sender_name": "GreenCastle",
                    "sender_token": tokens["GreenCastle"],
                    "to": to,
                    "cc": cc,
                    "bcc": bcc,
                    "subject": "Overlap test",
                    "body_md": "Hello team.",
                },
                raise_on_error=False,
            )
            assert res.is_error is False, _result_text(res)
            payload = res.structured_content["deliveries"][0]["payload"]
            assert payload["to"] == expected_to
            assert payload["cc"] == expected_cc
            assert payload["bcc"] == expected_bcc
            assert _signal_recipients(signals_dir) == expected_signals

            for name, kind in expected_kinds.items():
                inbox = await client.call_tool(
                    "fetch_inbox",
                    {
                        "project_key": project,
                        "agent_name": name,
                    },
                    raise_on_error=False,
                )
                assert inbox.is_error is False, _result_text(inbox)
                items = inbox.structured_content["result"]
                assert len(items) == 1
                assert items[0]["kind"] == kind
                assert "bcc" not in items[0]
                if "GoldPine" in expected_bcc and name != "GoldPine":
                    assert "GoldPine" not in repr(items[0])

    asyncio.run(_run())


def test_reply_message_deduplicates_across_kinds_case_insensitive(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _configure_runtime(monkeypatch, tmp_path)
    project = str(tmp_path / "proj")

    async def _run() -> None:
        server = app.build_mcp_server()
        async with Client(server) as client:
            tokens = await _setup_agents(client, project)
            seed = await client.call_tool(
                "send_message",
                {
                    "project_key": project,
                    "sender_name": "GreenCastle",
                    "sender_token": tokens["GreenCastle"],
                    "to": ["BlueLake"],
                    "subject": "Seed",
                    "body_md": "Start thread.",
                },
                raise_on_error=False,
            )
            assert seed.is_error is False, _result_text(seed)
            message_id = seed.structured_content["deliveries"][0]["payload"]["id"]

            reply = await client.call_tool(
                "reply_message",
                {
                    "project_key": project,
                    "message_id": message_id,
                    "sender_name": "BlueLake",
                    "body_md": "Reply body.",
                    "to": ["GreenCastle"],
                    "cc": ["greencastle", "RedStone"],
                    "bcc": ["REDSTONE", "GoldPine"],
                },
                raise_on_error=False,
            )
            assert reply.is_error is False, _result_text(reply)
            payload = reply.structured_content["deliveries"][0]["payload"]
            assert payload["to"] == ["GreenCastle"]
            assert payload["cc"] == ["RedStone"]
            assert payload["bcc"] == ["GoldPine"]

            for name, kind in (("GreenCastle", "to"), ("RedStone", "cc"), ("GoldPine", "bcc")):
                inbox = await client.call_tool(
                    "fetch_inbox",
                    {
                        "project_key": project,
                        "agent_name": name,
                    },
                    raise_on_error=False,
                )
                assert inbox.is_error is False, _result_text(inbox)
                items = inbox.structured_content["result"]
                assert len(items) == 1
                assert items[0]["kind"] == kind
                assert "bcc" not in items[0]
                if name != "GoldPine":
                    assert "GoldPine" not in repr(items[0])

    asyncio.run(_run())


class _FakePeerRuntime:
    def __init__(self, labels: set[str]) -> None:
        self.known_labels = labels

    def parse_address(self, raw: str) -> tuple[str, str] | None:
        return parse_peer_address(raw, self.known_labels)


def test_partition_peer_recipients_deduplicates_strongest_and_keeps_local_separate() -> None:
    runtime = _FakePeerRuntime({"wsl", "mac"})

    # Same remote peer in to + cc + bcc (case-insensitive) -> single 'to' delivery.
    local_to, local_cc, local_bcc, remote = app._partition_peer_recipients(
        runtime, ["BlueLake@wsl"], ["bluelake@WSL"], ["BLUELAKE@wsl"]
    )
    assert (local_to, local_cc, local_bcc) == ([], [], [])
    assert remote == [("BlueLake", "wsl", "to")]

    # Same remote peer in cc + bcc -> single 'cc' delivery.
    local_to, local_cc, local_bcc, remote = app._partition_peer_recipients(
        runtime, [], ["BlueLake@wsl"], ["bluelake@wsl"]
    )
    assert (local_to, local_cc, local_bcc) == ([], [], [])
    assert remote == [("BlueLake", "wsl", "cc")]

    # Local name and remote name@pc stay distinct recipients.
    local_to, local_cc, local_bcc, remote = app._partition_peer_recipients(
        runtime, ["BlueLake@wsl"], [], ["BlueLake"]
    )
    assert (local_to, local_cc, local_bcc) == ([], [], ["BlueLake"])
    assert remote == [("BlueLake", "wsl", "to")]

    # Local 'BlueLake' does NOT satisfy remote bcc-only 'BlueLake@wsl'.
    with pytest.raises(app.ToolExecutionError, match="does not support bcc"):
        app._partition_peer_recipients(runtime, ["BlueLake"], [], ["BlueLake@wsl"])

    # Unmatched remote bcc-only still raises.
    with pytest.raises(app.ToolExecutionError, match="does not support bcc"):
        app._partition_peer_recipients(runtime, ["BlueLake@wsl"], [], ["GoldPine@wsl"])


def test_integrity_error_is_not_reported_as_transient_while_lock_error_keeps_message(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _configure_runtime(monkeypatch, tmp_path)
    project = str(tmp_path / "proj")

    async def _run() -> None:
        server = app.build_mcp_server()
        async with Client(server) as client:
            tokens = await _setup_agents(client, project)

            async def _raise_integrity(*args: Any, **kwargs: Any) -> Any:
                raise IntegrityError(
                    "INSERT INTO message_recipients",
                    {},
                    Exception("sqlite3.IntegrityError: UNIQUE constraint failed: message_recipients.message_id, message_recipients.agent_id"),
                )

            monkeypatch.setattr(app, "_create_message", _raise_integrity)
            res = await client.call_tool(
                "send_message",
                {
                    "project_key": project,
                    "sender_name": "GreenCastle",
                    "sender_token": tokens["GreenCastle"],
                    "to": ["BlueLake"],
                    "subject": "Integrity fail",
                    "body_md": "Body.",
                },
                raise_on_error=False,
            )
            assert res.is_error is True
            text = _result_text(res).lower()
            assert "transient" not in text
            assert "try again" not in text
            assert "constraint" in text

            async def _raise_locked(*args: Any, **kwargs: Any) -> Any:
                raise OperationalError("SELECT 1", {}, Exception("sqlite3.OperationalError: database is locked"))

            monkeypatch.setattr(app, "_create_message", _raise_locked)
            locked = await client.call_tool(
                "send_message",
                {
                    "project_key": project,
                    "sender_name": "GreenCastle",
                    "sender_token": tokens["GreenCastle"],
                    "to": ["BlueLake"],
                    "subject": "Locked fail",
                    "body_md": "Body.",
                },
                raise_on_error=False,
            )
            assert locked.is_error is True
            assert "A database error occurred. This may be a transient issue - try again." in _result_text(locked)

    asyncio.run(_run())
