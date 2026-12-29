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
from agentstack_mail.db import get_engine, get_session
from agentstack_mail.models import Agent, FileReservation
from fastmcp import Client
from git import Repo
from sqlalchemy import event, select, text, update
from sqlalchemy.orm import Session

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


@pytest.mark.parametrize("use_fallback", [False, True])
def test_multi_path_grants_keep_order_ids_and_conflicts_in_one_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated_runtime: None, use_fallback: bool,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setenv("AGENTSTACK_MAIL_ARCHIVE_COMMIT_ASYNC", "false")

    async def exercise() -> None:
        project_id, _ = await _seed(workspace, "held.md", idle_for=timedelta())
        await _add_agent(project_id, OTHER_AGENT_NAME, "old.md")
        async with get_session() as session:
            old = (await session.execute(select(FileReservation).where(
                FileReservation.path_pattern == "old.md"))).scalar_one()
        if use_fallback:
            # SQLite without RETURNING also lacks ordered multi-row
            # RETURNING, which the ORM uses to populate generated IDs.
            dialect = get_engine().dialect
            monkeypatch.setattr(dialect, "insert_returning", False)
            monkeypatch.setattr(dialect, "insert_executemany_returning", False)
            monkeypatch.setattr(dialect, "insert_executemany_returning_sort_by_parameter_order", False)
        writes = []

        def before_flush(session, *_):
            if any(isinstance(row, FileReservation) for row in session.new):
                writes.append(session.get_transaction())

        def on_execute(state):
            if state.is_insert and state.bind_mapper is not None and state.bind_mapper.class_ is FileReservation:
                writes.append(state.session.get_transaction())

        async with Client(app.build_mcp_server()) as client:
            event.listen(Session, "before_flush", before_flush)
            event.listen(Session, "do_orm_execute", on_execute)
            try:
                result = await client.call_tool("file_reservation_paths", {
                    "project_key": str(workspace), "agent_name": OTHER_AGENT_NAME,
                    "paths": ["first.md", "held.md", "old.md", "last.md", "first.md"],
                    "ttl_seconds": 7200,
                })
                # A conflict beyond the first group must still be checked.
                blocked = await client.call_tool("file_reservation_paths", {
                    "project_key": str(workspace), "agent_name": OTHER_AGENT_NAME,
                    "paths": ["held.md"] * 65,
                })
                assert not blocked.data["granted"]
                assert len(blocked.data["conflicts"]) == 65
            finally:
                event.remove(Session, "do_orm_execute", on_execute)
                event.remove(Session, "before_flush", before_flush)
        grants = result.data["granted"]
        assert [g["path_pattern"] for g in grants] == ["first.md", "old.md", "last.md", "first.md"]
        assert grants[0]["id"] == grants[3]["id"]
        assert grants[1]["id"] == old.id
        assert grants[0]["id"] < grants[2]["id"]
        assert grants[3]["expires_ts"] >= grants[0]["expires_ts"]
        assert [c["path"] for c in result.data["conflicts"]] == ["held.md"]
        assert result.data["conflicts"][0]["holders"][0]["agent"] == AGENT_NAME
        async with get_session() as session:
            rows = (await session.execute(select(FileReservation).order_by(FileReservation.id))).scalars().all()
        assert [r.path_pattern for r in rows] == ["held.md", "old.md", "first.md", "last.md"]
        assert rows[1].expires_ts > old.expires_ts
        with Repo(tmp_path / "archive") as repo:
            lines = [line for line in repo.head.commit.message.splitlines() if line.startswith("- ")]
        assert lines == [f"- {OTHER_AGENT_NAME} {g['path_pattern']}" for g in grants]
        assert len(set(writes)) == 1
        # Neither a later lookup of an existing lease nor a duplicate in
        # this request may flush a partial set before the last decision.
        assert len(writes) == 1

    asyncio.run(exercise())


@pytest.mark.parametrize("interruption", ["expired", "renewed"])
def test_reused_reservation_changes_during_batch(
    tmp_path: Path, isolated_runtime: None, interruption: str,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    async def exercise() -> None:
        project_id, old_id = await _seed(workspace, "own.md", idle_for=timedelta())
        await _add_agent(project_id, OTHER_AGENT_NAME, "held.md")
        now = datetime.now(timezone.utc)
        renewed = now + timedelta(hours=1)
        async with get_session() as session:
            row = await session.get(FileReservation, old_id)
            assert row is not None
            row.expires_ts = now + timedelta(seconds=60)
            await session.commit()

        engine = get_engine().sync_engine
        interrupted = False

        def interrupt(_conn, _cursor, statement, *_):
            # Another session commits after matching has read the lease,
            # just before this request gets the SQLite writer.
            nonlocal interrupted
            if interrupted or not statement.startswith(("UPDATE file_reservations", "INSERT INTO file_reservations")):
                return
            interrupted = True
            values = ({"expires_ts": now - timedelta(seconds=1), "released_ts": now}
                      if interruption == "expired" else {"expires_ts": renewed})
            with engine.begin() as other:
                other.execute(update(FileReservation).where(FileReservation.id == old_id).values(**values))

        async with Client(app.build_mcp_server()) as client:
            event.listen(engine, "before_cursor_execute", interrupt)
            try:
                result = await client.call_tool("file_reservation_paths", {
                    "project_key": str(workspace), "agent_name": AGENT_NAME,
                    "paths": ["own.md", "new.md", "own.md"], "ttl_seconds": 600,
                })
            finally:
                event.remove(engine, "before_cursor_execute", interrupt)

        assert interrupted
        first, new, repeated = result.data["granted"]
        assert first["id"] == repeated["id"] < new["id"]
        async with get_session() as session:
            old = await session.get(FileReservation, old_id)
            granted = await session.get(FileReservation, first["id"])
            assert old is not None and granted is not None
            if interruption == "expired":
                assert first["id"] != old_id
                assert old.released_ts == now and old.expires_ts < now
            else:
                assert first["id"] == old_id and old.expires_ts == renewed
            assert granted.released_ts is None and granted.expires_ts > now
            assert repeated["expires_ts"] == app._iso(granted.expires_ts)

    asyncio.run(exercise())


def test_distinct_ids_for_virtual_paths_with_the_same_stored_name(
    tmp_path: Path, isolated_runtime: None,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    async def exercise() -> None:
        await _seed(workspace, "other.md", idle_for=timedelta())
        async with Client(app.build_mcp_server()) as client:
            result = await client.call_tool("file_reservation_paths", {
                "project_key": str(workspace), "agent_name": AGENT_NAME,
                "paths": ["tool://cafe\u0301"] * 2,
            })
        async with get_session() as session:
            ids = (await session.execute(select(FileReservation.id).where(
                FileReservation.path_pattern == "tool://caf\u00e9").order_by(FileReservation.id))).scalars().all()
        assert len(ids) == 2
        assert [g["id"] for g in result.data["granted"]] == list(ids)

    asyncio.run(exercise())


def test_failed_insert_rolls_back_all_new_reservations_and_allows_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated_runtime: None,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.setenv("AGENTSTACK_MAIL_ARCHIVE_COMMIT_ASYNC", "false")

    async def exercise() -> None:
        project_id, _ = await _seed(workspace, "held.md", idle_for=timedelta())
        await _add_agent(project_id, OTHER_AGENT_NAME)
        args = {"project_key": str(workspace), "agent_name": OTHER_AGENT_NAME,
                "paths": ["first.md", "fail.md", "last.md"], "ttl_seconds": 600}
        async with get_session() as session:
            await session.execute(text(
                "CREATE TRIGGER fail_second BEFORE INSERT ON file_reservations "
                "WHEN NEW.path_pattern = 'fail.md' BEGIN SELECT RAISE(ABORT, 'fixture failure'); END"
            ))
            await session.commit()
        async with Client(app.build_mcp_server()) as client:
            failed = await client.call_tool("file_reservation_paths", args, raise_on_error=False)
            assert failed.is_error
            async with get_session() as session:
                rows = (await session.execute(select(FileReservation))).scalars().all()
                assert [row.path_pattern for row in rows] == ["held.md"]
                await session.execute(text("DROP TRIGGER fail_second"))
                await session.commit()
            assert not list((tmp_path / "archive").glob("projects/*/file_reservations/*.json"))
            assert not list((tmp_path / "signals").rglob("*.signal"))
            with Repo(tmp_path / "archive") as repo:
                assert "file_reservations/" not in repo.git.ls_tree("-r", "--name-only", "HEAD")
            retry = await client.call_tool("file_reservation_paths", args)
            assert [g["path_pattern"] for g in retry.data["granted"]] == args["paths"]
            assert retry.data["conflicts"] == []

    asyncio.run(exercise())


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
