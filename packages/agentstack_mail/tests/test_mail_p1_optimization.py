from __future__ import annotations

import asyncio
import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from fastmcp import Client
import pytest
from sqlalchemy import event

from agentstack_mail import app, config, db, maintenance
from agentstack_mail.models import Agent, Message, MessageRecipient, Project
from test_identity_contract import _payload


@pytest.fixture
def run_with_mail(tmp_path, monkeypatch):
    database = tmp_path / "mail.sqlite3"
    monkeypatch.setenv("AGENTSTACK_MAIL_ENV_FILE", str(tmp_path / "missing.env"))
    monkeypatch.setenv("AGENTSTACK_MAIL_DATABASE_URL", f"sqlite+aiosqlite:///{database}")
    monkeypatch.setenv("AGENTSTACK_MAIL_STORAGE_ROOT", str(tmp_path / "archive"))
    monkeypatch.setenv("AGENTSTACK_MAIL_LOG_RICH_ENABLED", "false")
    monkeypatch.setenv("AGENTSTACK_MAIL_TOOLS_LOG_ENABLED", "false")
    config.clear_settings_cache()

    def run(scenario):
        async def run_and_dispose():
            try:
                await scenario(database)
            finally:
                await db.dispose_database_for_shutdown()

        asyncio.run(run_and_dispose())

    try:
        yield run
    finally:
        config.clear_settings_cache()


async def seed_agents(tmp_path, project_name="project"):
    await db.ensure_schema()
    async with db.get_session() as session:
        project = Project(slug=project_name, human_key=str(tmp_path / project_name))
        session.add(project)
        await session.flush()
        agents = [
            Agent(project_id=project.id, name=name, program="codex", model="test", contact_policy="open")
            for name in ("SenderAgent", "ReaderAgent", "OtherAgent")
        ]
        session.add_all(agents)
        await session.commit()
    return project, *agents


async def seed_message(
    project, sender, recipients, *,
    created, topic="Work", importance="normal", ack_required=False, body="retentiontest",
):
    async with db.get_session() as session:
        message = Message(
            project_id=project.id, sender_id=sender.id, subject="Fixture", body_md=body,
            created_ts=created, topic=topic, importance=importance, ack_required=ack_required,
        )
        session.add(message)
        await session.flush()
        session.add_all(
            MessageRecipient(
                message_id=message.id, agent_id=agent.id, kind=kind,
                read_ts=created if read else None, ack_ts=created if acked else None,
            )
            for agent, kind, read, acked in recipients
        )
        await session.commit()
    return message.id


async def call(client, tool, **params):
    return _payload(await client.call_tool(tool, params))


def test_fetch_inbox_cursor_preserves_payload_filters_and_creation_order(run_with_mail):
    async def run(mail):
        project, sender, reader, other = await seed_agents(mail.parent)
        second_project, second_sender, second_reader, _ = await seed_agents(mail.parent, "another-project")
        now = datetime.now(timezone.utc)
        old = now - timedelta(days=1)
        recipient = [(reader, "cc", False, False)]
        large_body = "#" * 200_000
        boundary = await seed_message(project, sender, recipient, created=now, importance="high", body=large_body)
        first_urgent = await seed_message(project, sender, recipient, created=now, importance="urgent", body=large_body)
        later_urgent = await seed_message(project, sender, recipient, created=old, importance="high")
        normal = await seed_message(project, sender, recipient, created=now)
        other_topic = await seed_message(project, sender, recipient, created=now, topic="other", importance="high")
        await seed_message(project, sender, [(other, "to", False, False)], created=now, importance="high")
        await seed_message(
            second_project, second_sender, [(second_reader, "to", False, False)], created=now, importance="high",
        )

        engine = db.get_engine()
        inbox_queries = []

        @event.listens_for(engine.sync_engine, "before_cursor_execute")
        def record_query(_conn, _cursor, statement, params, _context, _many):
            if "JOIN message_recipients" in statement:
                inbox_queries.append((statement, params))

        async with Client(app.build_mcp_server()) as client:
            scope = {"project_key": project.human_key, "agent_name": reader.name}
            original = await call(client, "fetch_inbox", **scope, include_bodies=True)
            headers = await call(client, "fetch_inbox", **scope)
            assert headers == [{key: val for key, val in row.items() if key != "body_md"} for row in original]
            assert len(headers) == 5
            assert {row["from"] for row in headers} == {sender.name}
            assert {row["kind"] for row in headers} == {"cc"}
            assert "messages.body_md" in inbox_queries[-2][0]
            assert "messages.body_md" not in inbox_queries[-1][0]

            zero = await call(client, "fetch_inbox", **scope, since_id=0)
            assert [row["id"] for row in zero] == [other_topic, normal, first_urgent, boundary, later_urgent]
            midstream = await call(client, "fetch_inbox", **scope, since_id=first_urgent, include_bodies=True)
            assert [row["id"] for row in midstream] == [other_topic, normal, later_urgent]
            assert await call(client, "fetch_inbox", **scope, since_id=2**63 - 1) == []

            filtered = await call(
                client, "fetch_inbox", **scope, since_id=boundary,
                since_ts=(now - timedelta(hours=1)).isoformat(), urgent_only=True,
                topic="wOrK", include_bodies=False, limit=1,
            )
            assert [row["id"] for row in filtered] == [first_urgent]
            assert filtered[0] in headers

            for invalid in (-1, True, False, 1.0, "1", "invalid", 2**63, 10**30):
                result = await client.call_tool("fetch_inbox", {**scope, "since_id": invalid}, raise_on_error=False)
                assert result.is_error
                assert "since_id" in str(result.content)
                if type(invalid) is int and invalid >= 2**63:
                    assert "less_than_equal" in str(result.content)

    run_with_mail(run)


def test_inbox_query_plans_use_recipient_range_and_project_filter_indexes(run_with_mail):
    async def run(mail):
        project, sender, reader, other = await seed_agents(mail.parent)
        now = datetime.now(timezone.utc)
        message_id = await seed_message(project, sender, [(reader, "to", False, False)], created=now)
        engine = db.get_engine()
        async with engine.begin() as conn:
            await conn.exec_driver_sql(
                """
                WITH RECURSIVE serial(n) AS (VALUES(1) UNION ALL SELECT n+1 FROM serial WHERE n<500)
                INSERT INTO messages (project_id,sender_id,subject,body_md,importance,ack_required,created_ts,topic)
                SELECT ?,?,'Fixture','Body',
                       CASE WHEN n=500 THEN 'high' ELSE 'normal' END,
                       0,?, CASE WHEN n=500 THEN 'Work' ELSE 'Other' END
                FROM serial
                """,
                (project.id, sender.id, now.replace(tzinfo=None).isoformat(sep=" ")),
            )
            await conn.exec_driver_sql(
                "INSERT INTO message_recipients (message_id,agent_id,kind) SELECT id,?,'to' FROM messages WHERE id>?",
                (other.id, message_id),
            )
            await conn.exec_driver_sql("ANALYZE")
        captured = []

        @event.listens_for(engine.sync_engine, "before_cursor_execute")
        def record_query(_conn, _cursor, statement, params, _context, _many):
            if statement.startswith("SELECT") and "JOIN message_recipients" in statement:
                captured.append((statement, params))

        cutoff = (now - timedelta(days=1)).isoformat()
        await app._list_inbox(project, reader, 20, False, False, None, since_id=message_id - 1)
        await app._list_inbox(project, reader, 20, True, False, cutoff)
        await app._list_inbox(project, reader, 20, False, False, cutoff, topic="work")
        async with engine.connect() as conn:
            plans = [
                "\n".join(row[3] for row in await conn.exec_driver_sql("EXPLAIN QUERY PLAN " + sql, params))
                for sql, params in captured
            ]
        assert len(plans) == 3
        assert "idx_message_recipients_agent_message (agent_id=? AND message_id>?)" in plans[0], plans
        assert "SEARCH messages" in plans[0] and "SCAN messages" not in plans[0], plans
        assert "idx_messages_project_urgent_created (project_id=? AND created_ts>?)" in plans[1], plans
        assert "idx_messages_project_lower_topic_created (project_id=? AND <expr>=? AND created_ts>?)" in plans[2], plans

    run_with_mail(run)


def test_internal_inbox_resource_accepts_cursor_query_parameter(run_with_mail, monkeypatch):
    async def run(mail):
        project, sender, reader, _ = await seed_agents(mail.parent)
        now = datetime.now(timezone.utc)
        recipients = [(reader, "to", False, False)]
        boundary = await seed_message(project, sender, recipients, created=now)
        match = await seed_message(project, sender, recipients, created=now)
        handlers = {}
        resource = app.CompatibilityFastMCP.resource

        def capture(self, uri, **kwargs):
            def register(fn):
                handlers[uri] = fn
                return resource(self, uri, **kwargs)(fn)

            return register

        monkeypatch.setattr(app.CompatibilityFastMCP, "resource", capture)
        server = app.build_mcp_server()
        assert not await server.get_resource_templates()
        uri, inbox = next((uri, fn) for uri, fn in handlers.items() if uri.startswith("resource://inbox/"))
        assert "since_id" in uri
        output = await inbox(f"{reader.name}?since_id={boundary}", project=project.human_key)
        assert output["count"] == 1
        assert output["messages"][0]["id"] == match
        assert await inbox(reader.name, project=project.human_key, since_id=boundary) == output
        maximum = await inbox(f"{reader.name}?since_id={2**63 - 1}", project=project.human_key)
        assert maximum["messages"] == []
        for invalid in ("", "-1", "true", "1.0", str(2**63), str(10**30)):
            with pytest.raises(ValueError, match="since_id must be an integer between"):
                await inbox(f"{reader.name}?since_id={invalid}", project=project.human_key)

    run_with_mail(run)


def test_retention_is_opt_in_bounded_and_preserves_inbox_safety(run_with_mail, monkeypatch):
    async def run(mail):
        project, sender, reader, other = await seed_agents(mail.parent)
        now = datetime.now(timezone.utc)
        old = now - timedelta(days=30)
        read = [(reader, "to", True, False)]
        acknowledged = [(reader, "to", True, True), (other, "cc", True, True)]

        unread = await seed_message(project, sender, [(reader, "to", False, False)], created=old)
        unacked = await seed_message(
            project, sender, [(reader, "to", True, True), (other, "cc", True, False)],
            created=old, ack_required=True,
        )
        partially_read = await seed_message(
            project, sender, read + [(other, "cc", False, True)], created=old,
        )
        orphan = await seed_message(project, sender, [], created=old)
        newer = await seed_message(project, sender, read, created=now)

        async with Client(app.build_mcp_server()) as client:
            sent = await call(
                client, "send_message", project_key=project.human_key, sender_name=sender.name,
                to=[reader.name], subject="Fixture archived by Mail", body_md="retentiontest",
            )
            archived = sent["deliveries"][0]["payload"]["id"]
            with closing(sqlite3.connect(mail)) as conn, conn:
                old_stamp = old.replace(tzinfo=None).isoformat(sep=" ")
                conn.execute("UPDATE messages SET created_ts=? WHERE id=?", (old_stamp, archived))
                conn.execute("UPDATE message_recipients SET read_ts=? WHERE message_id=?", (old_stamp, archived))
            fully_acked = await seed_message(project, sender, acknowledged, created=old, ack_required=True)

            def archive_files():
                return {p: p.read_bytes() for p in (mail.parent / "archive").rglob("*.md")}

            files_before = archive_files()
            assert any(b"retentiontest" in contents for contents in files_before.values())
            settings = config.get_settings().database
            assert settings.retention_read_days == 0
            engine = db.get_engine()
            assert await maintenance.maintain_database(engine, settings) == 0
            monkeypatch.setattr(maintenance, "RETENTION_BATCH_SIZE", 1)
            enabled = replace(settings, retention_read_days=7)
            with closing(sqlite3.connect(mail)) as conn:
                conn.execute("BEGIN IMMEDIATE")
                assert await asyncio.wait_for(maintenance.maintain_database(engine, enabled), timeout=2) == 0
                conn.rollback()

                assert await maintenance.maintain_database(engine, enabled) == 1
                assert await maintenance.maintain_database(engine, enabled) == 1
                assert await maintenance.maintain_database(engine, enabled) == 0
                survivors = {unread, unacked, partially_read, orphan, newer}
                assert {row[0] for row in conn.execute("SELECT id FROM messages")} == survivors
                assert {row[0] for row in conn.execute("SELECT rowid FROM fts_messages")} == survivors
                assert not conn.execute(
                    "SELECT 1 FROM message_recipients WHERE message_id IN (?, ?)", (archived, fully_acked),
                ).fetchall()
            assert archive_files() == files_before

            # Removing the old highest ID must not make new messages invisible to
            # clients that already advanced their cursor past it.
            sent = await call(
                client, "send_message", project_key=project.human_key, sender_name=sender.name,
                to=[reader.name], subject="After retention", body_md="New body",
            )
            new_id = sent["deliveries"][0]["payload"]["id"]
            assert new_id > fully_acked
            inbox = await call(
                client, "fetch_inbox", project_key=project.human_key, agent_name=reader.name, since_id=fully_acked,
            )
            assert [row["id"] for row in inbox] == [new_id]

    run_with_mail(run)


def test_mail_lifespan_runs_and_stops_periodic_maintenance(run_with_mail, monkeypatch):
    async def run(_):
        monkeypatch.setenv("AGENTSTACK_MAIL_MAINTENANCE_INTERVAL_SECONDS", "1")
        ran = asyncio.Event()
        stopped = asyncio.Event()

        async def observe_pass(engine, settings):
            assert engine is db.get_engine()
            assert settings.retention_read_days == 0
            ran.set()
            try:
                await asyncio.Future()
            finally:
                stopped.set()

        monkeypatch.setattr(maintenance, "maintain_database", observe_pass)
        async with Client(app.build_mcp_server()):
            await asyncio.wait_for(ran.wait(), timeout=4)
        assert stopped.is_set()

    run_with_mail(run)


@pytest.mark.parametrize("legacy", [False, True])
def test_incremental_vacuum_is_bounded_and_leaves_legacy_mode_unchanged(run_with_mail, legacy):
    async def run(mail):
        if legacy:
            with closing(sqlite3.connect(mail)) as conn, conn:
                conn.execute("PRAGMA auto_vacuum=NONE")
                conn.execute("CREATE TABLE existing_table(value INTEGER)")
        await db.ensure_schema()
        engine = db.get_engine()
        async with engine.begin() as conn:
            assert (await conn.exec_driver_sql("PRAGMA auto_vacuum")).scalar_one() == (0 if legacy else 2)
            await conn.exec_driver_sql("CREATE TABLE padding(value BLOB)")
            await conn.exec_driver_sql("INSERT INTO padding VALUES (zeroblob(2000000))")
            await conn.exec_driver_sql("DELETE FROM padding")
            free_pages = (await conn.exec_driver_sql("PRAGMA freelist_count")).scalar_one()
            total_pages = (await conn.exec_driver_sql("PRAGMA page_count")).scalar_one()
        assert free_pages > maintenance.VACUUM_PAGES

        assert await maintenance.maintain_database(engine, config.get_settings().database) == 0
        await db.dispose_database_for_shutdown()
        await db.ensure_schema()
        async with db.get_engine().connect() as conn:
            remaining_free = (await conn.exec_driver_sql("PRAGMA freelist_count")).scalar_one()
            remaining_total = (await conn.exec_driver_sql("PRAGMA page_count")).scalar_one()
            assert (await conn.exec_driver_sql("PRAGMA auto_vacuum")).scalar_one() == (0 if legacy else 2)
        if legacy:
            assert (remaining_free, remaining_total) == (free_pages, total_pages)
        else:
            assert 0 < free_pages - remaining_free <= maintenance.VACUUM_PAGES
            assert remaining_total < total_pages

    run_with_mail(run)
