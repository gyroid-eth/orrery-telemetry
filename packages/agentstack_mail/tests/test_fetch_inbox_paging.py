"""Paging through older inbox entries preserves the default creation order."""
from datetime import datetime, timedelta, timezone

from fastmcp import Client

from agentstack_mail import app
from test_mail_p1_optimization import call, run_with_mail, seed_agents, seed_message  # noqa: F401


def test_before_id_walks_only_this_inbox_in_id_order(run_with_mail):
    async def run(mail):
        project, sender, reader, other = await seed_agents(mail.parent)
        elsewhere, author, namesake, _ = await seed_agents(mail.parent, "other-project")
        now = datetime.now(timezone.utc)
        # Creation order runs against ID order, so a timestamp-first page would skip mail.
        ids = [
            await seed_message(
                project, sender, [(reader, "cc", False, False)], created=now - timedelta(minutes=i),
                topic="Other" if i == 2 else "Work", importance="normal" if i == 3 else "high",
            )
            for i in range(6)
        ]
        await seed_message(project, sender, [(other, "to", False, False)], created=now)
        await seed_message(elsewhere, author, [(namesake, "to", False, False)], created=now)

        async with Client(app.build_mcp_server()) as client:
            scope = {"project_key": project.human_key, "agent_name": reader.name}

            async def fetch(**options):
                return await call(client, "fetch_inbox", **scope, **options)

            original = await fetch()
            assert [row["id"] for row in original] == ids
            assert await fetch(since_id=0) == await fetch(before_id=None) == original
            first = await fetch(before_id=2**53 - 1, limit=3)
            assert await fetch(before_id=2**63 - 1, limit=3) == first
            second = await fetch(before_id=first[-1]["id"], limit=3)
            assert len(first) == len(second) == 3
            assert first + second == original[::-1]
            assert await fetch(before_id=second[-1]["id"], limit=3) == []
            assert await fetch(before_id=0) == []
            assert await fetch(since_id=ids[1], before_id=ids[4]) == [original[3], original[2]]
            assert await fetch(
                since_id=ids[0], before_id=ids[5], since_ts=(now - timedelta(minutes=4)).isoformat(),
                topic="wOrK", urgent_only=True, limit=1,
            ) == [original[1]]
            assert await fetch() == original

            for invalid in (-1, True, False, 1.0, "1", 2**63):
                result = await client.call_tool("fetch_inbox", {**scope, "before_id": invalid}, raise_on_error=False)
                assert result.is_error and "before_id" in str(result.content)

    run_with_mail(run)
