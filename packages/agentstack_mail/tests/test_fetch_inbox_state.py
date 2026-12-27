"""Receipt filters use the requesting recipient's state before limiting rows."""
from datetime import datetime, timedelta, timezone

from fastmcp import Client

from agentstack_mail import app
from test_mail_p1_optimization import call, run_with_mail, seed_agents, seed_message  # noqa: F401


def test_fetch_inbox_reports_only_the_readers_own_receipts(run_with_mail):
    async def run(mail):
        project, sender, reader, other = await seed_agents(mail.parent)
        start = datetime(2026, 1, 1, tzinfo=timezone.utc)

        async def seed(step, read, asked):
            return await seed_message(
                project, sender, [(reader, "bcc", read, False), (other, "to", True, asked)],
                created=start + timedelta(seconds=step), ack_required=asked,
            )

        plain = await seed(0, False, False)
        unread = await seed(1, False, True)
        pending = await seed(2, True, True)
        done = await seed(3, True, True)
        private = await seed_message(
            project, sender, [(other, "to", False, False)], created=start + timedelta(seconds=4), ack_required=True,
        )

        async with Client(app.build_mcp_server()) as client:
            scope = {"project_key": project.human_key, "agent_name": reader.name}
            ack = await call(client, "acknowledge_message", **scope, message_id=done)

            async def fetch(recipient=reader, **options):
                return await call(client, "fetch_inbox", project_key=project.human_key, agent_name=recipient.name, **options)

            other_rows = await fetch(other)
            rows = await fetch()
            assert all("body_md" not in row for row in rows)
            assert [row["id"] for row in rows] == [done, pending, unread, plain]
            assert [(row["read_ts"], row["ack_ts"]) for row in rows] == [
                (ack["read_at"], ack["acknowledged_at"]), (rows[1]["created_ts"], None),
                (None, None), (None, None),
            ]
            assert await fetch(unread_only=True, limit=1) == [rows[2]]
            assert await fetch(unread_only=True) == rows[2:]
            assert await fetch(unacked_only=True) == rows[1:3]
            assert await fetch(unread_only=True, unacked_only=True) == [rows[2]]
            assert await fetch(unacked_only=True, before_id=pending, since_id=plain) == [rows[2]]
            assert await fetch(unread_only=False, unacked_only=False) == rows
            assert [row["id"] for row in await fetch(other, unacked_only=True)] == [private]
            assert [row["id"] for row in await fetch(other, unread_only=True)] == [private]
            assert await fetch(other) == other_rows
            assert await fetch() == rows

            # macro_start_session uses this same query without requesting receipt times.
            legacy = await app._list_inbox(project, reader, 20, False, False, None)
            assert legacy == [
                {key: value for key, value in row.items() if key not in {"read_ts", "ack_ts"}} for row in rows
            ]
            for flag in ("unread_only", "unacked_only"):
                for invalid in (1, "false", None):
                    result = await client.call_tool("fetch_inbox", {**scope, flag: invalid}, raise_on_error=False)
                    assert result.is_error and flag in str(result.content)

    run_with_mail(run)
