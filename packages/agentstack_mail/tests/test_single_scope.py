"""In-place scope capability without changing the default Mail deployment."""

import asyncio
from contextlib import closing
import functools
import json
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace
import unicodedata

from fastmcp import Client
import pytest
from sqlalchemy import event, select

from agentstack_mail import app, config, db, enrollment, reservation_paths
from agentstack_mail.contract import OPTIONAL_SCOPE_ARGUMENTS
from agentstack_mail.models import Agent, Project
from agentstack_mail.single_scope import InstanceScope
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
                help_text = f"MIGRATION_REQUIRED: {scope_key} is required in project mode. Pass the shared project key from your managed instructions."
                await assert_refused(client, name, help_text, **inputs)
                await assert_refused(client, name, help_text, **inputs, **{scope_key: "  "})
                assert "project mode" in specs[name]["properties"][scope_key].get("description", ""), name
            await assert_refused(client, "whois", "not found",
                                 project_key=str(tmp_path / "unknown"), agent_name="TestActor")
            assert baseline == counts(store)

    asyncio.run(run())


def set_scope(store, keys, names):
    with closing(sqlite3.connect(store)) as conn, conn:
        conn.execute("CREATE TABLE IF NOT EXISTS namespace_metadata (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        conn.execute("DELETE FROM namespace_metadata")
        conn.executemany("INSERT INTO namespace_metadata VALUES (?,?)", [
            ("scope_mode", "instance"),
            ("legacy_project_keys_json", json.dumps(keys)),
            ("legacy_agent_ids_json", json.dumps(names)),
        ])


@pytest.mark.parametrize("volume", ["native", "apfs", "exact"])
def test_instance_reservations_follow_filesystem_unicode_rules(store, tmp_path, monkeypatch, volume):
    canonical = str(tmp_path / "canonical")
    filename = "café.txt"
    nfc = str(tmp_path / filename)
    nfd = str(tmp_path / unicodedata.normalize("NFD", filename))
    if volume == "native":
        rule = reservation_paths.unicode_rule_at(tmp_path) if sys.platform == "darwin" else "exact"
    else:
        rule = volume
        monkeypatch.setattr(reservation_paths, "sys", SimpleNamespace(platform="darwin"))
        monkeypatch.setattr(reservation_paths, "unicode_rule_at", lambda _: rule)
    normalizes = rule in {"apfs", "hfs"}
    key = nfc if normalizes else nfd
    assert reservation_paths.instance_path_key(nfd) == key

    async def run():
        async with Client(app.build_mcp_server()) as client:
            await call(client, "ensure_project", human_key=canonical)
            for name in ("EditorAlpha", "EditorBeta"):
                await call(client, "register_agent", project_key=canonical, name=name,
                           program="codex", model="fixture")
            set_scope(store, [], {})
            first = await call(client, "file_reservation_paths", agent_name="EditorAlpha", paths=[nfd])
            first_lease, = first["granted"]
            assert first_lease["path_pattern"] == key
            second = await call(client, "file_reservation_paths", agent_name="EditorBeta", paths=[nfc])
            if normalizes:
                assert not second["granted"] and second["conflicts"]
            else:
                second_lease, = second["granted"]
                assert second_lease["path_pattern"] == nfc
                assert second_lease["id"] != first_lease["id"]
                assert (await call(client, "file_reservation_paths", agent_name="EditorBeta", paths=[nfd]))["conflicts"]
            renewed = await call(client, "renew_file_reservations", agent_name="EditorAlpha", paths=[key])
            assert renewed["renewed"] == 1 and renewed["conflict_check"]["conflicts"] == []
            assert (await call(client, "release_file_reservations", agent_name="EditorAlpha", paths=[nfc]))["released"] == int(normalizes)
            assert (await call(client, "release_file_reservations", agent_name="EditorAlpha", paths=[nfd]))["released"] == int(not normalizes)

    asyncio.run(run())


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
            set_scope(store, [old_key, old["slug"], key], {old_key: old_names, old["slug"]: old_names, key: {"TwinFixture": live["id"]}})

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


async def merge_projects(client, store, tmp_path, *, rename=False):
    first_path, second_path = tmp_path / "OriginalA", tmp_path / "OriginalB-が"
    first_path.mkdir()
    second_path.mkdir()
    first = await call(client, "ensure_project", human_key=str(first_path))
    second = await call(client, "ensure_project", human_key=str(second_path))
    sender = await call(client, "register_agent", project_key=first["human_key"], name="BlueLake",
                        program="codex", model="fixture", registration_token="fixture-owner")
    target = await call(client, "register_agent", project_key=second["human_key"], name="GreenPond",
                        program="codex", model="fixture", registration_token="fixture-owner")
    if rename:
        await call(client, "retire_agent", project_key=second["human_key"], agent_name=target["name"])
    with closing(sqlite3.connect(store)) as conn, conn:
        conn.execute("UPDATE agents SET project_id=? WHERE project_id=?", (first["id"], second["id"]))
        if rename:
            conn.execute("UPDATE agents SET name=? WHERE id=?", ("GreenPond__retired_p2", target["id"]))
        conn.execute("DELETE FROM projects WHERE id=?", (second["id"],))
    names = {key: {agent["name"]: agent["id"]}
             for project, agent in ((first, sender), (second, target))
             for key in (project["human_key"], project["slug"])}
    set_scope(store, list(names), names)
    return first, second, target


def test_explicit_retained_key_has_legacy_origin(store, tmp_path):
    async def run():
        async with Client(app.build_mcp_server()) as client:
            first, second, target = await merge_projects(client, store, tmp_path)
            for field in ("human_key", "slug"):
                await assert_refused(client, "whois", "original Mail project", project_key=first[field], agent_name="GreenPond")
                assert (await call(client, "whois", project_key=second[field], agent_name="GreenPond"))["id"] == target["id"]
            assert (await call(client, "whois", agent_name="GreenPond"))["id"] == target["id"]

            public = await call(client, "ensure_project")
            assert public["id"] == first["id"]
            assert public["human_key"] == "/__orrery_global__"
            new_agent = await call(client, "register_agent", name="NewAgentFixture", program="codex", model="fixture")
            profile = await call(client, "whois", project_key=public["human_key"], agent_name=new_agent["name"])
            assert profile["id"] == new_agent["id"]

    asyncio.run(run())


@pytest.mark.parametrize("rename", [False, True])
def test_whois_error_code_distinguishes_absence_from_cutover_name(store, tmp_path, rename):
    async def run():
        async with Client(app.build_mcp_server()) as client:
            first, _, _ = await merge_projects(client, store, tmp_path, rename=rename)
            for project_key, name, code in (
                (first["human_key"], "FreshLake", "NOT_FOUND"),
                (first["human_key"], "Green-Pond", "AGENT_ORIGIN_MISMATCH"),
                (str(tmp_path / "unknown"), "FreshLake", "PROJECT_NOT_FOUND"),
            ):
                result = await client.call_tool(
                    "whois", {"project_key": project_key, "agent_name": name}, raise_on_error=False
                )
                assert result.is_error
                assert result.structured_content == {"error": {"type": code}}

    asyncio.run(run())


@pytest.mark.parametrize("field", ["human_key", "slug"])
def test_agent_registered_after_cutover_answers_to_every_retained_key(store, tmp_path, field):
    async def run():
        async with Client(app.build_mcp_server()) as client:
            first, second, _ = await merge_projects(client, store, tmp_path)
            blue = await call(client, "whois", agent_name="BlueLake")
            # The Dashboard registers new agents with no key, but their bindings
            # carry a retained key, and so do helpers written before the cutover.
            later = await call(client, "register_agent", name="LaterFixture", program="codex",
                               model="fixture", registration_token="later-owner")
            own, other = first[field], second[field]

            # From before the cutover, with its own key.
            assert (await call(client, "whois", project_key=own, agent_name="BlueLake"))["id"] == blue["id"]
            # Registered after the cutover, with any retained key.
            for key in (own, other):
                assert (await call(client, "whois", project_key=key, agent_name="LaterFixture"))["id"] == later["id"]
                assert await call(client, "fetch_inbox", project_key=key, agent_name="LaterFixture") == []
            # Another retained key still never reaches the other project's agent.
            await assert_refused(client, "whois", "original Mail project", project_key=own, agent_name="GreenPond")
            await assert_refused(client, "whois", "original Mail project", project_key=other, agent_name="BlueLake")

            message = {"project_key": own, "sender_name": "LaterFixture", "subject": "Fixture",
                       "body_md": "Fixture.", "auto_contact_if_blocked": True}
            assert (await call(client, "send_message", **message, to=["BlueLake"]))["count"] == 1
            baseline = counts(store)
            await assert_refused(client, "send_message", "original Mail project", **message, to=["GreenPond"])
            assert counts(store) == baseline

            # Registering with a retained key: the same agent again, or a name
            # nobody holds, but never an agent another project had.
            again = await call(client, "register_agent", project_key=own, name="LaterFixture", program="codex",
                               model="updated-fixture", registration_token="later-owner")
            assert (again["id"], again["model"]) == (later["id"], "updated-fixture")
            await assert_refused(client, "register_agent", "registration_token", project_key=own,
                                 name="LaterFixture", program="codex", model="fixture",
                                 registration_token="wrong-owner")
            newer = await call(client, "register_agent", project_key=own, name="NewerFixture",
                               program="codex", model="fixture")
            assert (await call(client, "whois", agent_name="NewerFixture"))["id"] == newer["id"]
            baseline = counts(store)
            await assert_refused(client, "register_agent", "original Mail project", project_key=own,
                                 name="GreenPond", program="codex", model="fixture",
                                 registration_token="fixture-owner")
            assert counts(store) == baseline

            broadcast = await call(client, "send_message", **message, to=[], broadcast=True)
            delivered = {name for delivery in broadcast["deliveries"] for name in delivery["payload"]["to"]}
            assert delivered == {"BlueLake", "NewerFixture"}

    asyncio.run(run())


@pytest.mark.parametrize("field", ["human_key", "slug"])
def test_enrollment_target_follows_the_same_origin_rule(store, tmp_path, field):
    async def run():
        async with Client(app.build_mcp_server()) as client:
            first, second, target = await merge_projects(client, store, tmp_path)
            blue = await call(client, "whois", agent_name="BlueLake")
            later = await call(client, "register_agent", name="LaterFixture", program="codex",
                               model="fixture", registration_token="later-owner")
        inspect = functools.partial(enrollment.inspect_target, instance_id="fixture", expected_name=None)
        own, other = first[field], second[field]

        assert (await inspect(project_key=own, agent_id=blue["id"]))["ok"] is True
        for key in (own, other):
            answer = await inspect(project_key=key, agent_id=later["id"])
            assert answer["ok"] is True and answer["name"] == "LaterFixture", answer
        answer = await inspect(project_key=own, agent_id=target["id"])
        assert (answer["ok"], answer["reason"]) == (False, "agent-not-found")

    asyncio.run(run())


def test_empty_contact_project_cannot_infer_and_approve(store, tmp_path):
    async def run():
        async with Client(app.build_mcp_server()) as client:
            await merge_projects(client, store, tmp_path)
            baseline = counts(store)
            await assert_refused(client, "macro_contact_handshake", "PROJECT_NOT_FOUND",
                                 requester="BlueLake", to_project="  ", auto_accept=True)
            assert counts(store) == baseline

    asyncio.run(run())


@pytest.mark.parametrize("mode", ["coerce", "always_auto"])
@pytest.mark.parametrize("tool", ["register_agent", "macro_start_session"])
def test_old_registration_preserves_resolved_agent_id(store, tmp_path, monkeypatch, mode, tool):
    async def run():
        async with Client(app.build_mcp_server()) as client:
            _, second, target = await merge_projects(client, store, tmp_path, rename=True)
        monkeypatch.setenv("AGENTSTACK_MAIL_AGENT_NAME_ENFORCEMENT_MODE", mode)
        config.clear_settings_cache()
        async with Client(app.build_mcp_server()) as client:
            baseline = counts(store)
            inputs = {"program": "codex", "model": "updated-fixture"}
            if tool == "register_agent":
                inputs.update(project_key=second["slug"], name="GreenPond", registration_token="fixture-owner")
            else:
                inputs.update(human_key=second["human_key"], agent_name="GreenPond")
            result = await call(client, tool, **inputs)
            agent = result if tool == "register_agent" else result["agent"]
            assert agent["id"] == target["id"]
            assert agent["model"] == "updated-fixture"
            assert counts(store) == baseline
            if tool == "register_agent":
                await assert_refused(client, tool, "registration_token", **{**inputs, "registration_token": "wrong-owner"})
                assert counts(store) == baseline

    asyncio.run(run())


@pytest.mark.parametrize("alternate", [str.swapcase, lambda text: unicodedata.normalize("NFD", text)])
def test_legacy_project_path_alias_matches_actual_directory(store, tmp_path, alternate):
    async def run():
        async with Client(app.build_mcp_server()) as client:
            _, second, target = await merge_projects(client, store, tmp_path)
            path = Path(second["human_key"])
            alias = path.with_name(alternate(path.name))
            if not alias.exists() or not alias.samefile(path):
                pytest.skip("fixture filesystem distinguishes these spellings")
            assert (await call(client, "whois", project_key=str(alias), agent_name="GreenPond"))["id"] == target["id"]

    asyncio.run(run())


@pytest.mark.parametrize("tool", ["request_contact", "macro_contact_handshake"])
def test_contact_accepts_slug_and_path_of_same_origin(store, tmp_path, tool):
    async def run():
        async with Client(app.build_mcp_server()) as client:
            first, second, _ = await merge_projects(client, store, tmp_path)
            qualified = f"GreenPond@{second['slug']}"
            inputs = {"from_agent": "BlueLake", "to_agent": qualified} if tool == "request_contact" else {
                "requester": "BlueLake", "target": qualified, "auto_accept": True,
            }
            baseline = counts(store)
            await assert_refused(client, tool, "different project identifiers", **inputs,
                                 project_key=first["slug"], to_project=first["human_key"])
            assert counts(store) == baseline
            await call(client, tool, **inputs, project_key=first["slug"], to_project=second["human_key"])
            assert counts(store)[3] == baseline[3] + 1

    asyncio.run(run())


@pytest.mark.parametrize("replace_ancestor", [False, True])
def test_legacy_project_alias_never_follows_replaced_stored_directory(store, tmp_path, replace_ancestor):
    sandbox = tmp_path / "origin"
    sandbox.mkdir()

    async def run():
        async with Client(app.build_mcp_server()) as client:
            _, second, target = await merge_projects(client, store, sandbox)
            stored = Path(second["human_key"])
            replaced = stored.parent if replace_ancestor else stored
            elsewhere = tmp_path / "elsewhere"
            elsewhere.mkdir()
            actual = elsewhere / stored.name if replace_ancestor else elsewhere
            actual.mkdir(exist_ok=True)
            replaced.rename(replaced.with_name(replaced.name + "-moved"))
            replaced.symlink_to(elsewhere, target_is_directory=True)
            assert stored.samefile(actual)
            await assert_refused(client, "whois", "PROJECT_NOT_FOUND",
                                 project_key=str(actual), agent_name=target["name"])
            assert (await call(client, "whois", project_key=str(stored), agent_name=target["name"]))["id"] == target["id"]

    asyncio.run(run())


def test_cutover_roster_is_computed_once():
    scope = InstanceScope(
        Project(slug="fixture", human_key="/fixture"),
        {"first": {"AlphaFixture": 1, "BetaFixture": 2, "Green-Pond": 3},
         "second": {"GammaFixture": 4}},
    )
    assert scope.cutover_agent_ids == frozenset({1, 2, 3, 4})
    # The cutover planner treats a name and its sanitized spelling as one key.
    assert scope.cutover_agent_names == frozenset({
        "alphafixture", "betafixture", "green-pond", "greenpond", "gammafixture",
    })
    # The roster cannot change while the scope lives; a broadcast or a send
    # with many addresses must not rebuild it for every lookup.
    assert scope.cutover_agent_ids is scope.cutover_agent_ids
    assert scope.cutover_agent_names is scope.cutover_agent_names


def test_instance_recipients_resolve_one_batch_per_selected_key(store, tmp_path, monkeypatch):
    async def run():
        async with Client(app.build_mcp_server()) as client:
            canonical = await call(client, "ensure_project", human_key=str(tmp_path / "canonical"))
            ids = {}
            for name in ("AlphaFixture", "BetaFixture", "GammaFixture"):
                ids[name] = (await call(client, "register_agent", project_key=canonical["human_key"],
                                        name=name, program="codex", model="fixture"))["id"]
            set_scope(store, [str(tmp_path / "legacy")],
                      {str(tmp_path / "legacy"): {"GammaFixture": ids["GammaFixture"]}})
        project = await app._get_project_by_identifier(None)
        batches = []
        original = app._get_agents_batch

        async def counted(target, names):
            batches.append(list(names))
            return await original(target, names)

        monkeypatch.setattr(app, "_get_agents_batch", counted)
        resolved = await app._instance_recipients(
            project, ["BetaFixture", f"GammaFixture@{tmp_path / 'legacy'}"])
        assert resolved == ["BetaFixture", "GammaFixture"]
        # One batch per selected key. Per-recipient resolution would not call
        # this helper at all; TO, CC and BCC each call this function separately.
        assert batches == [["BetaFixture"], ["GammaFixture"]], batches

    asyncio.run(run())


def test_broadcast_query_does_not_bind_the_cutover_roster(store, tmp_path):
    async def run():
        async with Client(app.build_mcp_server()) as client:
            first, second, target = await merge_projects(client, store, tmp_path)
            blue = await call(client, "whois", agent_name="BlueLake")
            later = await call(client, "register_agent", name="LaterFixture", program="codex",
                               model="fixture", registration_token="later-owner")
            set_scope(
                store,
                [first["human_key"], second["human_key"]],
                {
                    first["human_key"]: {"BlueLake": blue["id"]},
                    second["human_key"]: {"GreenPond": target["id"]},
                },
            )
            cutover = {blue["id"], target["id"]}
            engine = db.get_engine()
            queries = []

            @event.listens_for(engine.sync_engine, "before_cursor_execute")
            def record(_conn, _cursor, statement, params, _context, _many):
                if ("FROM agents" in statement and "last_active_ts" in statement
                        and "agents.program" not in statement):
                    queries.append((statement, tuple(params)
                                    if isinstance(params, (list, tuple)) else ()))

            try:
                result = await call(client, "send_message", project_key=first["human_key"],
                                    sender_name="BlueLake", to=[], broadcast=True,
                                    subject="Fixture", body_md="Fixture.")
            finally:
                event.remove(engine.sync_engine, "before_cursor_execute", record)
            delivered = {name for delivery in result["deliveries"] for name in delivery["payload"]["to"]}
            # The key's own cutover agent (the sender) is excluded, the other
            # project's cutover agent is excluded, and the post-cutover agent
            # is reached from every retained key.
            assert delivered == {"LaterFixture"}, (delivered, later)
            assert len(queries) == 1, queries
            statement, params = queries[0]
            assert "NOT IN" not in statement.upper(), statement
            # Only the project and the activity cutoff are bound; the roster
            # never becomes a SQL variable list.
            assert len(params) <= 3, (statement, params)
            assert not cutover.intersection(set(params) - {first["id"]}), (statement, params)

    asyncio.run(run())


@pytest.mark.parametrize("key_field", [None, "human_key", "slug"])
def test_cutover_name_is_refused_for_a_new_registration(store, tmp_path, key_field):
    async def run():
        async with Client(app.build_mcp_server()) as client:
            first, second, target = await merge_projects(client, store, tmp_path, rename=True)
            params = {"name": "GreenPond", "program": "codex", "model": "fixture",
                      "registration_token": "new-owner"}
            if key_field is not None:
                params["project_key"] = first[key_field]
            baseline = counts(store)
            await assert_refused(client, "register_agent", "cutover", **params)
            assert counts(store) == baseline

    asyncio.run(run())


def test_generated_name_skips_a_cutover_name(store, tmp_path, monkeypatch):
    async def run():
        async with Client(app.build_mcp_server()) as client:
            await merge_projects(client, store, tmp_path, rename=True)
            candidates = iter(["GreenPond", "FreshLake"])
            monkeypatch.setattr(app, "generate_agent_name", lambda: next(candidates))
            agent = await call(client, "register_agent", program="codex", model="fixture")
            assert agent["name"] == "FreshLake"

    asyncio.run(run())


@pytest.mark.parametrize("mode", ["project", "instance"])
@pytest.mark.parametrize("qualified", [False, True])
def test_unconfigured_value_is_refused_before_contact_work(store, tmp_path, mode, qualified):
    async def run():
        async with Client(app.build_mcp_server()) as client:
            canonical = await call(client, "ensure_project", human_key=str(tmp_path / "canonical"))
            for name in ("SenderFixture", "YourAgent"):
                await call(client, "register_agent", project_key=canonical["human_key"],
                           name=name, program="codex", model="fixture")
            other = None
            if mode == "project":
                other = await call(client, "ensure_project", human_key=str(tmp_path / "other"))
                await call(client, "register_agent", project_key=other["human_key"],
                           name="YourAgent", program="codex", model="fixture")
            else:
                set_scope(store, [], {})
            baseline = counts(store)
            if qualified:
                key = other["human_key"] if mode == "project" else canonical["human_key"]
                address = f"project:{key}#YOUR_AGENT"
            else:
                address = "YOUR_AGENT"
            params = {"sender_name": "SenderFixture", "to": [address],
                      "subject": "Fixture", "body_md": "Fixture."}
            if mode == "project":
                params["project_key"] = canonical["human_key"]
            await assert_refused(client, "send_message", "placeholder", **params)
            assert counts(store) == baseline

    asyncio.run(run())


def test_broadcast_reaches_a_registered_template_like_name(store, tmp_path):
    async def run():
        async with Client(app.build_mcp_server()) as client:
            canonical = await call(client, "ensure_project", human_key=str(tmp_path / "canonical"))
            await call(client, "register_agent", project_key=canonical["human_key"],
                       name="SenderFixture", program="codex", model="fixture")
            await call(client, "register_agent", project_key=canonical["human_key"],
                       name="PlaceholderWorker", program="codex", model="fixture")
            with closing(sqlite3.connect(store)) as conn, conn:
                conn.execute("UPDATE agents SET contact_policy='open' WHERE name='PlaceholderWorker'")
            result = await call(client, "send_message", project_key=canonical["human_key"],
                                sender_name="SenderFixture", to=[], broadcast=True,
                                subject="Fixture", body_md="Fixture.")
            delivered = {name for delivery in result["deliveries"] for name in delivery["payload"]["to"]}
            assert delivered == {"PlaceholderWorker"}, delivered

    asyncio.run(run())


def test_recipient_batch_chunks_sql_variable_lists(store, tmp_path):
    names = [f"agent{index:04d}" for index in range(600)]

    async def run():
        async with Client(app.build_mcp_server()) as client:
            canonical = await call(client, "ensure_project", human_key=str(tmp_path / "canonical"))
        async with db.get_session() as session:
            session.add_all([
                Agent(project_id=canonical["id"], name=name, program="codex", model="fixture")
                for name in names
            ])
            await session.commit()
            rows = (await session.execute(
                select(Agent.id, Agent.name).where(Agent.project_id == canonical["id"])
            )).all()
        ids = {name: agent_id for agent_id, name in rows}
        project = Project(id=canonical["id"], slug=canonical["slug"],
                          human_key=canonical["human_key"])
        scope = InstanceScope(project, {"key": {name: ids[name] for name in names}})
        project.__dict__["_instance_scope"] = scope
        project.__dict__["_origin_agents"] = scope.legacy_agents["key"]

        binds = []
        engine = db.get_engine()

        @event.listens_for(engine.sync_engine, "before_cursor_execute")
        def record(_conn, _cursor, statement, params, _context, _many):
            if "FROM agents" in statement:
                binds.append(len(params) if isinstance(params, (list, tuple)) else 0)

        try:
            resolved = await app._get_agents_batch(project, names)
            assert len(resolved) == len(names)
            batch_binds = list(binds)
            binds.clear()
            resolved_lenient = await app._get_agents_batch_lenient(project, names)
            assert len(resolved_lenient) == len(names)
        finally:
            event.remove(engine.sync_engine, "before_cursor_execute", record)
        # One query would bind 600 ids and 600 lookup values plus the project.
        assert len(batch_binds) > 1, batch_binds
        assert max(batch_binds) <= 999, batch_binds
        assert len(binds) > 1, binds
        assert max(binds) <= 999, binds

    asyncio.run(run())


def test_cutover_name_normalization_is_reserved(store, tmp_path):
    async def run():
        async with Client(app.build_mcp_server()) as client:
            first = await call(client, "ensure_project", human_key=str(tmp_path / "first"))
            second = await call(client, "ensure_project", human_key=str(tmp_path / "second"))
            one = await call(client, "register_agent", project_key=first["human_key"],
                             name="Green-Pond", program="codex", model="fixture")
            two = await call(client, "register_agent", project_key=second["human_key"],
                             name="Green-Pond", program="codex", model="fixture")
            for project, agent, suffix in ((first, one, "p1"), (second, two, "p2")):
                await call(client, "retire_agent", project_key=project["human_key"],
                           agent_name="Green-Pond")
                with closing(sqlite3.connect(store)) as conn, conn:
                    conn.execute("UPDATE agents SET name=? WHERE id=?",
                                 (f"Green-Pond__retired_{suffix}", agent["id"]))
            with closing(sqlite3.connect(store)) as conn, conn:
                conn.execute("UPDATE agents SET project_id=? WHERE project_id=?",
                             (first["id"], second["id"]))
                conn.execute("DELETE FROM projects WHERE id=?", (second["id"],))
            set_scope(store, [first["human_key"], second["human_key"]],
                      {first["human_key"]: {"Green-Pond": one["id"]},
                       second["human_key"]: {"Green-Pond": two["id"]}})
            baseline = counts(store)
            await assert_refused(client, "register_agent", "cutover",
                                 name="GreenPond", program="codex", model="fixture",
                                 registration_token="new-owner")
            assert counts(store) == baseline

    asyncio.run(run())


def test_instance_self_label_and_unknown_machine(store, tmp_path):
    sent = []

    def deliver(**kwargs):
        sent.append(kwargs["recipient_name"])
        return {"status": "Delivered", "id": len(sent)}

    from agentstack_mail.peer_mail import parse_peer_address

    runtime = SimpleNamespace(
        parse_address=lambda raw: parse_peer_address(raw, {"other-box"}),
        known_labels=frozenset({"other-box"}),
        delivery_store=SimpleNamespace(parent_for=lambda child_id: None),
        config=SimpleNamespace(self_label="local-box"), address_labels=frozenset({"local-box", "other-box"}),
        is_running=True, attach_inbound_handler=lambda *a, **k: None,
        detach_inbound_handler=lambda: None, send_to_peer=deliver,
    )

    async def run():
        async with Client(app.build_mcp_server(peer_mail_runtime=runtime)) as client:
            key = str(tmp_path / "canonical")
            await call(client, "ensure_project", human_key=key)
            for name in ("SenderFixture", "LocalFixture"):
                await call(client, "register_agent", project_key=key, name=name, program="codex", model="fixture")
            old = str(tmp_path / "old")
            prior = await call(client, "register_agent", project_key=key, name="OldFixture",
                               program="codex", model="fixture")
            set_scope(store, [old], {old: {"OriginalFixture": prior["id"]}})
            args = dict(sender_name="SenderFixture", subject="Routing", body_md="Test")
            result = await call(client, "send_message", **args, to=["ParentFixture@other-box"],
                                cc=["LocalFixture@LOCAL-BOX"])
            assert result["count"] == 2 and sent == ["ParentFixture"]
            assert result["deliveries"][0]["payload"]["cc"] == ["LocalFixture"]
            await assert_refused(client, "send_message", "Machine labels: local-box, other-box", **args,
                                 to=["ParentFixture@other-box"], cc=["LocalFixture@unused-box"])
            result = await call(client, "send_message", **args, to=["LocalFixture@local-box"],
                                cc=["OriginalFixture@" + old])
            assert result["deliveries"][0]["payload"]["cc"] == ["OldFixture"]
            await assert_refused(client, "send_message", "PROJECT_NOT_FOUND", **args,
                                 to=["ParentFixture@other-box"], cc=["project:wrong#LocalFixture"])
            assert sent == ["ParentFixture"]

    asyncio.run(run())
