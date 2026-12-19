"""A glob requested after a concrete reservation must still report the conflict.

``_file_reservations_conflict`` compares the two patterns in both directions.
A pre-filter in front of it used to ask only "does an existing pattern match the
new path as a file name?", so ``src/*.py`` slipped past a held ``src/a.py``.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from agentstack_mail import app
from agentstack_mail.db import get_session
from agentstack_mail.models import Agent, FileReservation
from fastmcp import Client

from test_reservation_liveness import (
    AGENT_NAME,
    OTHER_AGENT_NAME,
    _no_archive,
    _seed,
    isolated_runtime as isolated_runtime,
)


async def _add_agent(project_id: int, name: str, *patterns: str) -> None:
    now = datetime.now(timezone.utc)
    async with get_session() as session:
        agent = Agent(project_id=project_id, name=name, program="test", model="test",
                      last_active_ts=now, contact_policy="open")
        session.add(agent)
        await session.flush()
        assert agent.id is not None
        for pattern in patterns:
            session.add(FileReservation(project_id=project_id, agent_id=agent.id,
                                        path_pattern=pattern, expires_ts=now + timedelta(hours=1)))
        await session.commit()


@pytest.mark.parametrize(("held", "requested"), [
    pytest.param(["src/a.py"], "src/*.py", id="glob-over-held-file"),
    pytest.param(["src/*.py"], "src/a.py", id="file-under-held-glob"),
    pytest.param(["src/deep/a.py"], "src/**", id="tree-over-held-file"),
    # A later negation must not hide another reservation's match.
    pytest.param(["src/*.py", "!src/a.py"], "src/a.py", id="negation-beside-glob"),
])
def test_an_overlapping_request_reports_the_holder(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    isolated_runtime: None,
    held: list[str],
    requested: str,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    _no_archive(monkeypatch)

    async def exercise() -> dict:
        project_id, _ = await _seed(workspace, held[0], idle_for=timedelta())
        if held[1:]:
            await _add_agent(project_id, "RedHarbor", *held[1:])
        await _add_agent(project_id, OTHER_AGENT_NAME)
        async with Client(app.build_mcp_server()) as client:
            result = await client.call_tool("file_reservation_paths", {
                "project_key": str(workspace), "agent_name": OTHER_AGENT_NAME,
                "paths": [requested],
            })
            return result.data

    data = asyncio.run(exercise())
    assert data["granted"] == []
    assert AGENT_NAME in [holder["agent"] for holder in data["conflicts"][0]["holders"]]

@pytest.mark.parametrize(("held", "exclusive", "blocked"), [
    pytest.param("held.md", True, False, id="one-file"),
    pytest.param("held.md", False, False, id="one-file-shared"),
    pytest.param("*.md", True, True, id="whole-directory"),
])
def test_a_send_is_blocked_only_by_a_lease_covering_its_surface(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    isolated_runtime: None,
    held: str,
    exclusive: bool,
    blocked: bool,
) -> None:
    """send_message checks directory-wide globs, not the file names it writes."""
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    _no_archive(monkeypatch)
    now = datetime.now(timezone.utc)
    pattern = f"messages/{now:%Y}/{now:%m}/{held}"

    async def exercise() -> dict:
        project_id, reservation_id = await _seed(workspace, pattern, idle_for=timedelta())
        async with get_session() as session:
            reservation = await session.get(FileReservation, reservation_id)
            assert reservation is not None
            reservation.exclusive = exclusive
            await session.commit()
        await _add_agent(project_id, OTHER_AGENT_NAME)
        async with Client(app.build_mcp_server()) as client:
            result = await client.call_tool("send_message", {
                "project_key": str(workspace), "sender_name": OTHER_AGENT_NAME, "to": [AGENT_NAME],
                "subject": "Fixture message", "body_md": "Fixture body",
            })
            return result.data

    data = asyncio.run(exercise())
    if blocked:
        assert data["error"]["type"] == "FILE_RESERVATION_CONFLICT"
        assert [row["path_pattern"] for row in data["error"]["conflicts"]] == [pattern]
    else:
        assert data["count"] == 1
