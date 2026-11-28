"""In-place scope capability without changing the default Mail deployment."""

import asyncio
from contextlib import closing
import json
import sqlite3

from fastmcp import Client
import pytest

from agentstack_mail import app, config, db
from agentstack_mail.contract import OPTIONAL_SCOPE_ARGUMENTS
from test_identity_contract import _configure_isolated_runtime, _payload


@pytest.fixture
def store(monkeypatch, tmp_path):
    _configure_isolated_runtime(monkeypatch, tmp_path, mode="passthrough")
    monkeypatch.setenv("AGENTSTACK_MAIL_MESSAGING_AUTO_REGISTER_RECIPIENTS", "true")
    yield tmp_path / "mail.sqlite3"
    db.reset_database_state()
    config.clear_settings_cache()


async def call(client, tool, **params):
    return _payload(await client.call_tool(tool, params))


async def assert_refused(client, tool, expected, **params):
    result = await client.call_tool(tool, params, raise_on_error=False)
    assert result.is_error and expected in str(result.content), result.content


def counts(store):
    with closing(sqlite3.connect(store)) as conn:
        return tuple(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                     for table in ("projects", "agents", "messages", "agent_links", "file_reservations"))


@pytest.mark.parametrize("project_count", [0, 1, 2])
def test_project_mode_refuses_every_omitted_scope_before_writes(store, tmp_path, project_count):
    sample = {
        "agent_name": "TestActor", "body_md": "fixture", "from_agent": "TestActor",
        "message_id": 1, "model": "fixture", "name": "TestActor", "paths": ["probe.txt"],
        "policy": "open", "program": "claude", "query": "fixture", "sender_name": "TestActor",
        "subject": "Fixture", "thread_id": "fixture", "to": ["TestActor"], "to_agent": "TestActor",
        "topic_name": "fixture", "accept": True,
    }

    async def run():
        async with Client(app.build_mcp_server()) as client:
            health = await call(client, "health_check")
            assert health["scope_mode"] == "project"
            assert health["capabilities"]["single_scope_v1"] is True
            assert len(OPTIONAL_SCOPE_ARGUMENTS) == 24
            for number in range(project_count):
                project = str(tmp_path / f"project-{number}")
                await call(client, "ensure_project", human_key=project)
                await call(client, "register_agent", project_key=project, name="TestActor",
                           program="claude", model="fixture")
                assert (await call(client, "whois", project_key=project, agent_name="TestActor"))["name"] == "TestActor"
            baseline = counts(store)
            specs = {tool.name: tool.inputSchema for tool in await client.list_tools()}
            for name, scope_key in OPTIONAL_SCOPE_ARGUMENTS.items():
                required = specs[name].get("required", [])
                assert scope_key not in required
                inputs = {key: sample[key] for key in required}
                await assert_refused(client, name, "MIGRATION_REQUIRED", **inputs)
                await assert_refused(client, name, "MIGRATION_REQUIRED", **inputs, **{scope_key: "  "})
            await assert_refused(client, "whois", "not found",
                                 project_key=str(tmp_path / "unknown"), agent_name="TestActor")
            assert baseline == counts(store)

    asyncio.run(run())


def set_scope(store, keys, names):
    with closing(sqlite3.connect(store)) as conn, conn:
        conn.execute("CREATE TABLE namespace_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        conn.executemany("INSERT INTO namespace_metadata VALUES (?,?)", [
            ("scope_mode", "instance"),
            ("legacy_project_keys_json", json.dumps(keys)),
            ("legacy_agent_ids_json", json.dumps(names)),
        ])


def test_instance_scope_preserves_recipient_origin_and_refuses_mixed_batch(store, tmp_path):
    old_key = str(tmp_path / "old-project")
    key = str(tmp_path / "canonical")

    async def run():
        async with Client(app.build_mcp_server()) as client:
            old = await call(client, "ensure_project", human_key=old_key)
            canonical = await call(client, "ensure_project", human_key=key)
            sender = await call(client, "register_agent", project_key=old_key, name="SenderFixture",
                                program="claude", model="fixture")
            retired = await call(client, "register_agent", project_key=old_key, name="TwinFixture",
                                 program="claude", model="fixture")
            live = await call(client, "register_agent", project_key=key, name="TwinFixture",
                              program="codex", model="fixture")
            await call(client, "retire_agent", project_key=old_key, agent_name="TwinFixture")
            with closing(sqlite3.connect(store)) as conn, conn:
                conn.execute("UPDATE agents SET name='RenamedFixture' WHERE id=?", (retired["id"],))
                conn.execute("UPDATE agents SET project_id=? WHERE project_id=?", (canonical["id"], old["id"]))
                conn.execute("DELETE FROM projects WHERE id=?", (old["id"],))
            old_names = {"SenderFixture": sender["id"], "TwinFixture": retired["id"]}
            set_scope(store, [old_key, old["slug"], key], {old_key: old_names, old["slug"]: old_names, key: {}})

            assert (await call(client, "health_check"))["scope_mode"] == "instance"
            assert (await call(client, "ensure_project"))["id"] == canonical["id"]
            assert (await call(client, "whois", project_key=old_key, agent_name="TwinFixture"))["id"] == retired["id"]
            assert (await call(client, "whois", agent_name="TwinFixture"))["id"] == live["id"]
            lease = await call(client, "file_reservation_paths", project_key=old_key,
                               agent_name="SenderFixture", paths=["probe.txt"])
            assert lease["granted"]
            await assert_refused(client, "whois", "PROJECT_NOT_FOUND", project_key="/unknown", agent_name="TwinFixture")
            await assert_refused(client, "whois", "original Mail project", project_key=old_key, agent_name="RenamedFixture")

            base = {"project_key": old_key, "sender_name": "SenderFixture",
                    "to": [f"TwinFixture@{key}"], "subject": "Fixture", "body_md": "Fixture.",
                    "auto_contact_if_blocked": True}
            baseline = counts(store)
            for field in ("to", "cc", "bcc"):
                values = {**base, field: [*base["to"], "MissingFixture@unknown"]}
                await assert_refused(client, "send_message", "PROJECT_NOT_FOUND", **values)
                assert counts(store) == baseline
            for retired_address in (f"TwinFixture@{old_key}", f"project:{old['slug']}#TwinFixture"):
                await assert_refused(client, "send_message", "retired", **{**base, "to": [retired_address]})
                assert counts(store) == baseline
            await assert_refused(client, "request_contact", "original Mail project",
                                 from_agent="SenderFixture", to_agent=f"RenamedFixture@{old_key}")
            await assert_refused(client, "ensure_project", "PROJECT_NOT_FOUND", human_key="/other")
            assert counts(store) == baseline
            result = await call(client, "send_message", **base)
            assert result["count"] == 1
            assert (await call(client, "fetch_inbox", agent_name="TwinFixture"))[0]["subject"] == "Fixture"
            assert (await call(client, "fetch_inbox", project_key=old_key, agent_name="TwinFixture")) == []

    asyncio.run(run())


def test_instance_marker_does_not_migrate_a_multi_project_database(store, tmp_path):
    async def run():
        async with Client(app.build_mcp_server()) as client:
            for name in ("first", "second"):
                await call(client, "ensure_project", human_key=str(tmp_path / name))
            set_scope(store, [], {})
            before = counts(store)
            await assert_refused(client, "ensure_project", "SCOPE_STATE_INVALID")
            await assert_refused(client, "ensure_project", "SCOPE_STATE_INVALID", human_key=str(tmp_path / "first"))
            assert counts(store) == before
            assert not {"hard_delete_agent", "hard_delete_project"}.intersection(
                tool.name for tool in await client.list_tools()
            )

    asyncio.run(run())
