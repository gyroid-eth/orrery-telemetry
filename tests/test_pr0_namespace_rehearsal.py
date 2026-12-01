"""Issue #213 legacy baseline.

Run with PYTHONPATH=. .venv/bin/python -m pytest -s -q tests/test_pr0_namespace_rehearsal.py.

Only synthetic databases and loopback listeners with OS-assigned ports are used.
Native authentication and Windows-mounted paths are measured separately.
"""

from contextlib import closing
from datetime import datetime, timedelta, timezone
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import urllib.request

import pytest

from test_reservation_conflict_http import ROOT, call, clean_env, mail  # noqa: F401


@pytest.fixture(autouse=True)
def integration_imports(monkeypatch):
    for integration in ("codex_app", "chatgpt_mcp"):
        monkeypatch.syspath_prepend(str(ROOT / "integrations" / integration / "src"))


def observe(item, **facts):
    print(json.dumps({"pr0": item, **facts}, ensure_ascii=False, sort_keys=True))


def register(mail, project, name):
    return call(mail, "register_agent", project_key=str(project), name=name,
                model="fixture", program="claude")


def inbox(mail, project, name):
    return call(mail, "fetch_inbox", project_key=str(project), agent_name=name)["result"]


def tool_result(mail, name, arguments):
    envelope = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": name, "arguments": arguments}}
    http = urllib.request.Request(
        mail["url"], data=json.dumps(envelope).encode(),
        headers={"Content-Type": "application/json", "Accept": "application/json, text/event-stream"},
    )
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(http, timeout=30) as response:
        return json.load(response)["result"]


def send(mail, project, recipient, **kwargs):
    request = {
        "project_key": str(project), "sender_name": "ProbeSender",
        "to": [recipient], "subject": "Synthetic PR0 message", "body_md": "Fixture.",
    }
    request.update(kwargs)
    return tool_result(mail, "send_message", request)


def test_empty_and_single_project_contract(mail, tmp_path):
    call(mail, "health_check")
    project = tmp_path / "single"
    project.mkdir()
    with closing(sqlite3.connect(mail["db"])) as database:
        assert database.execute("SELECT count(*) FROM projects").fetchone() == (0,)
        call(mail, "ensure_project", human_key=str(project))
        identity = register(mail, project, "SingleProbe")
        assert identity["name"] == "SingleProbe"
        assert inbox(mail, project, "SingleProbe") == []
        assert tool_result(mail, "fetch_inbox", {"agent_name": "SingleProbe"}).get("isError")
        assert tool_result(mail, "fetch_inbox", {
            "project_key": "missing-project", "agent_name": "SingleProbe",
        }).get("isError")
        assert database.execute("SELECT count(*) FROM projects").fetchone() == (1,)
    observe(3, empty_to_single=True, unknown_or_missing_key_refused=True)


@pytest.fixture
def projects(mail, tmp_path):
    a, b = (tmp_path / name for name in ("project-a", "project-b"))
    for project in (a, b):
        project.mkdir()
        call(mail, "ensure_project", human_key=str(project))
        register(mail, project, "ProbeTwin")
    register(mail, a, "ProbeSender")
    return a, b


def test_legacy_qualified_names_and_mixed_recipient_side_effects(mail, projects):
    a, b = projects
    call(mail, "request_contact", project_key=str(a), from_agent="ProbeSender",
         to_agent="ProbeTwin", to_project=str(b), register_if_missing=False)
    call(mail, "respond_contact", project_key=str(b), to_agent="ProbeTwin",
         from_agent="ProbeSender", from_project=str(a), accept=True)
    call(mail, "retire_agent", project_key=str(a), agent_name="ProbeTwin")
    before = {project: len(inbox(mail, project, "ProbeTwin")) for project in projects}
    delivered = {
        "known_at": send(mail, a, f"ProbeTwin@{b}"),
        "known_hash": send(mail, a, f"project:{b}#ProbeTwin"),
    }
    known_b = len(inbox(mail, b, "ProbeTwin"))
    tests = {
        **delivered,
        "retired_at": send(mail, a, f"ProbeTwin@{a}"),
        "retired_hash": send(mail, a, f"project:{a}#ProbeTwin"),
    }
    assert not tests["known_at"].get("isError"), tests["known_at"]
    assert not tests["known_hash"].get("isError"), tests["known_hash"]
    after = {project: len(inbox(mail, project, "ProbeTwin")) for project in projects}
    assert after[b] == known_b == before[b] + 2
    counts = {}
    with closing(sqlite3.connect(mail["db"])) as database:
        for field in ("to", "cc", "bcc"):
            local = "Missing" + field.upper()
            mixed = {
                field: [local, "ProbeTwin@unknown-synthetic-project"],
            }
            previous = [database.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                        for table in ("agents", "messages", "agent_links", "file_reservations")]
            result = send(mail, a, "ProbeSender", **mixed)
            assert result.get("isError"), result
            current = [database.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                       for table in ("agents", "messages", "agent_links", "file_reservations")]
            counts[field] = [later - earlier for earlier, later in zip(previous, current)]
            assert counts[field][1:] == [0, 0, 0]
    relative = "docs/equal-relative.md"
    for project in projects:
        result = call(mail, "file_reservation_paths", project_key=str(project),
                      agent_name="ProbeTwin", paths=[relative], ttl_seconds=600)
        assert result["granted"][0]["path_pattern"] == relative
    observe(3, qualified={key: not bool(value.get("isError")) for key, value in tests.items()},
            same_name_inboxes={letter: after[project] - before[project]
                               for letter, project in zip(("a", "b"), projects)},
            mixed_deltas=counts, delta_columns=["agents", "messages", "contacts", "reservations"],
            matching_relative_leases_in_both_projects=True)


def test_legacy_dotted_project_requires_a_deliverable_contact(mail, projects, tmp_path):
    source, _ = projects
    destination = tmp_path / "existing.project"
    destination.mkdir()
    call(mail, "ensure_project", human_key=str(destination))
    name = "DottedProbe"
    register(mail, destination, name)
    address = f"{name}@{destination}"

    def refused(*targets):
        counts = """
            SELECT (SELECT count(*) FROM agents), (SELECT count(*) FROM messages),
                   (SELECT count(*) FROM message_recipients), (SELECT count(*) FROM agent_links)
        """
        with closing(sqlite3.connect(mail["db"])) as fixture_db:
            before = fixture_db.execute(counts).fetchone()
            result = send(mail, source, targets[0], to=list(targets))
            assert result.get("isError"), result
            assert fixture_db.execute(counts).fetchone() == before
        return result

    refused(address)
    call(mail, "request_contact", project_key=str(source), from_agent="ProbeSender",
         to_agent=name, to_project=str(destination), register_if_missing=False)
    call(mail, "respond_contact", project_key=str(destination), to_agent=name,
         from_agent="ProbeSender", from_project=str(source), accept=True)
    before = len(inbox(mail, destination, name))
    delivered = send(mail, source, address)
    assert not delivered.get("isError"), delivered
    assert len(inbox(mail, destination, name)) == before + 1

    refused(address, f"{name}@{tmp_path / 'missing.project'}")
    refused(f"MissingProbe@{destination}")
    assert "looks like an email address" in str(refused("reader@example.org"))
    call(mail, "set_contact_policy", project_key=str(destination), agent_name=name, policy="block_all")
    refused(address)
    call(mail, "set_contact_policy", project_key=str(destination), agent_name=name, policy="open")
    call(mail, "retire_agent", project_key=str(destination), agent_name=name)
    refused(address)


def approve_contact(mail, source, destination, recipient):
    call(mail, "request_contact", project_key=str(source), from_agent="ProbeSender",
         to_agent=recipient, to_project=str(destination), register_if_missing=False)
    call(mail, "respond_contact", project_key=str(destination), to_agent=recipient,
         from_agent="ProbeSender", from_project=str(source), accept=True)


def delivery_state(mail):
    tables = ("projects", "agents", "messages", "message_recipients", "agent_links", "file_reservations")
    with closing(sqlite3.connect(mail["db"])) as fixture_db:
        rows = tuple(fixture_db.execute(f"SELECT * FROM {table} ORDER BY rowid").fetchall() for table in tables)
    root = mail["root"]
    files = {path.relative_to(root): path.read_bytes()
             for path in (root / "archive").rglob("*.md")}
    files.update({path.relative_to(root): path.read_bytes()
                  for path in (root / "signals").rglob("*") if path.is_file()})
    return rows, files


@pytest.mark.parametrize("field", ["to", "cc", "bcc"])
def test_qualified_legacy_recipients_are_checked_before_any_delivery_or_contact_write(mail, projects, tmp_path, field):
    source, _ = projects
    destination = tmp_path / "approved.project"
    destination.mkdir()
    project_info = call(mail, "ensure_project", human_key=str(destination))
    register(mail, destination, "DottedProbe")
    register(mail, destination, "UnapprovedProbe")
    approve_contact(mail, source, destination, "DottedProbe")
    call(mail, "set_contact_policy", project_key=str(source), agent_name="ProbeTwin", policy="contacts_only")
    known = f"DottedProbe@{destination}"

    # The path and uppercased slug each slugify to an approved project, but
    # neither identifies that project exactly. The project itself still exists.
    collision = tmp_path / "approved-project"
    collision.mkdir()
    refusals = [
        (f"DottedProbe@{collision}", "No unique project"),
        (f"project:{collision}#DottedProbe", "No unique project"),
        (f"DottedProbe@{project_info['slug'].upper()}", "No unique project"),
        (f"UnapprovedProbe@{destination}", "No approved contact"),
        ("reader@example.org", "looks like an email address"),
        ("project:#DottedProbe", "A qualified recipient requires a project and an agent"),
    ]
    observed_failures = []
    for invalid, expected in refusals:
        arguments = {"to": ["ProbeTwin"], "cc": [], "bcc": []}
        arguments[field].extend([known, invalid])
        before = delivery_state(mail)
        result = send(mail, source, "ProbeTwin", **arguments, auto_contact_if_blocked=True)
        state_changed = delivery_state(mail) != before
        if not result.get("isError") or expected not in str(result) or state_changed:
            observed_failures.append((invalid, result.get("isError"), state_changed, result.get("content")))
    assert not observed_failures

    # Even with a valid explicit recipient, a different recipient's refusal
    # leaves the local contact and every mailbox unchanged.
    before = delivery_state(mail)
    result = send(mail, source, "ProbeTwin", cc=[known], bcc=["MissingProbe"],
                  auto_contact_if_blocked=True)
    assert result.get("isError")
    assert delivery_state(mail) == before

    before = delivery_state(mail)
    result = send(mail, source, "ProbeSender", cc=[known],
                  bcc=[f"project:{project_info['slug']}#DottedProbe"])
    assert result.get("isError"), result
    assert "cannot appear in more than one" in str(result)
    assert delivery_state(mail) == before


def test_qualified_legacy_recipient_delivery_preserves_slug_symlink_and_recipient_kind(mail, projects, tmp_path):
    source, undotted = projects
    destination = tmp_path / "approved.project"
    destination.mkdir()
    link = tmp_path / "linked.project"
    link.symlink_to(destination, target_is_directory=True)
    project_info = call(mail, "ensure_project", human_key=str(destination))
    for name in ("PrimaryProbe", "CopyProbe", "BlindProbe"):
        register(mail, destination, name)
        approve_contact(mail, source, destination, name)
    approve_contact(mail, source, undotted, "ProbeTwin")

    result = send(mail, source, f"PrimaryProbe@{link}",
                  cc=[f"project:{project_info['slug']}#CopyProbe"],
                  bcc=[f"BlindProbe@{destination}", f"ProbeTwin@{undotted}"])
    assert not result.get("isError"), result
    deliveries = result["structuredContent"]["deliveries"]
    assert [delivery["project"] for delivery in deliveries] == [str(destination), str(undotted)]
    for name, kind in (("PrimaryProbe", "to"), ("CopyProbe", "cc"), ("BlindProbe", "bcc")):
        assert inbox(mail, destination, name)[0]["kind"] == kind
    assert inbox(mail, undotted, "ProbeTwin")[0]["kind"] == "bcc"
    assert inbox(mail, source, "ProbeTwin") == []

    # A request consisting of ordinary local names still uses its legacy
    # contact policy and automatic handshake setting.
    call(mail, "set_contact_policy", project_key=str(source), agent_name="ProbeTwin", policy="contacts_only")
    result = send(mail, source, "ProbeTwin", auto_contact_if_blocked=True)
    assert not result.get("isError"), result
    assert inbox(mail, source, "ProbeTwin")[0]["kind"] == "to"


def test_qualified_legacy_mixed_delivery_uses_existing_local_auto_contact(mail, projects):
    source, destination = projects
    approve_contact(mail, source, destination, "ProbeTwin")
    call(mail, "set_contact_policy", project_key=str(source), agent_name="ProbeTwin", policy="contacts_only")

    before = delivery_state(mail)
    refused = send(mail, source, "ProbeTwin", cc=[f"ProbeTwin@{destination}"],
                   bcc=["MissingProbe"], auto_contact_if_blocked=True)
    assert refused.get("isError"), refused
    assert delivery_state(mail) == before

    result = send(mail, source, "ProbeTwin", cc=[f"ProbeTwin@{destination}"], auto_contact_if_blocked=True)
    assert not result.get("isError"), result
    deliveries = result["structuredContent"]["deliveries"]
    assert [delivery["project"] for delivery in deliveries] == [str(source), str(destination)]
    assert inbox(mail, source, "ProbeTwin")[0]["kind"] == "to"
    assert inbox(mail, destination, "ProbeTwin")[0]["kind"] == "cc"


def test_qualified_legacy_local_roles_are_checked_across_address_forms(mail, projects, tmp_path):
    source, _ = projects
    alias = tmp_path / "source-alias"
    alias.symlink_to(source, target_is_directory=True)
    approve_contact(mail, source, source, "ProbeTwin")
    explicit = f"ProbeTwin@{alias}"

    before = delivery_state(mail)
    refused = send(mail, source, "ProbeTwin", bcc=[explicit])
    assert refused.get("isError"), refused
    assert "cannot appear in more than one" in str(refused)
    assert delivery_state(mail) == before

    result = send(mail, source, "ProbeTwin", to=["ProbeTwin", explicit])
    assert not result.get("isError"), result
    deliveries = result["structuredContent"]["deliveries"]
    assert len(deliveries) == 1 and deliveries[0]["project"] == str(source)
    assert deliveries[0]["payload"]["to"] == ["ProbeTwin"]


def hook_environment(mail, home, project, cwd):
    home.mkdir(exist_ok=True)
    runtime = home / "runtime"
    runtime.mkdir(exist_ok=True)
    env = clean_env()
    env.update(HOME=str(home), AGENTSTACK_HOME=str(home / ".agentstack"),
               AGENTSTACK_PYTHON=sys.executable, AGENTSTACK_RUNTIME_DIR=str(runtime),
               AGENTSTACK_PROJECT_KEY=str(project), AGENTSTACK_EXTRA_PROTECTED_ROOTS="",
               AGENTSTACK_MCP_URL=mail["url"], AGENTSTACK_MAIL_HTTP_BEARER_MODE="disabled",
               AGENTSTACK_MAIL_OUTAGE_POLICY="block", AGENT_NAME="ProbeSender")
    context = subprocess.run(
        ["/bin/bash", str(ROOT / "hooks/project-context.sh"), "workspace-context-json",
         str(cwd), str(project)], env=env, cwd=cwd, text=True, capture_output=True, timeout=10,
         check=True,
    )
    env.update(json.loads(context.stdout)["environment"])
    return env


def edit_hook(name, target, cwd, env):
    payload = {
        "tool_name": "Edit", "tool_input": {"file_path": str(target)}, "cwd": str(cwd),
        "session_id": "synthetic-pr0", "tool_response": {"success": True},
    }
    return subprocess.run(
        ["/bin/bash", str(ROOT / "hooks" / name)], input=json.dumps(payload),
        env=env, cwd=cwd, text=True, capture_output=True, timeout=15,
    )


def test_legacy_cwd_guards_and_release_after_root_change(mail, projects, tmp_path):
    a, b = projects
    subprocess.run(["git", "init", "-q", str(b)], check=True)
    for project in (a, b):
        register(mail, project, "ProbeSender")
    cases = {}
    for project in projects:
        cwd = project / "sub"
        cwd.mkdir()
        target = cwd / "note.md"
        home = tmp_path / "home"
        env = hook_environment(mail, home, project, cwd)
        ledger = Path(env["AGENTSTACK_HOME"]) / "protected-roots.json"
        ledger.parent.mkdir(exist_ok=True)
        ledger.write_text(json.dumps({"state": "migrating", "roots": []}))
        pre = edit_hook("check-file-reservation.sh", target, cwd, env)
        outside = edit_hook("check-file-reservation.sh", project / "elsewhere.md", cwd, env)
        assert pre.returncode == 2, pre.stdout + pre.stderr
        assert outside.returncode == 0, outside.stdout + outside.stderr
        result = call(mail, "file_reservation_paths", project_key=str(project),
                      agent_name="ProbeSender", paths=[str(target)], ttl_seconds=600)
        lease = result["granted"][0]["id"]
        approved = edit_hook("check-file-reservation.sh", target, cwd, env)
        assert approved.returncode == 0, approved.stdout + approved.stderr
        ledger.write_text(json.dumps({"state": "active", "roots": []}))
        post = edit_hook("release-file-reservation.sh", target, cwd, {
            **env, "AGENTSTACK_PROTECTED_ROOTS": str(project.parent / "removed-root"),
            "AGENTSTACK_RELEASE_GRACE_SECONDS": "0",
        })
        with closing(sqlite3.connect(mail["db"])) as database:
            released = database.execute("SELECT released_ts FROM file_reservations WHERE id=?", (lease,)).fetchone()[0]
        assert post.returncode == 0 and released is None
        cases["git-subdir" if project == b else "non-git"] = {
            "no_lease": pre.returncode, "outside_cwd": outside.returncode,
            "with_lease": approved.returncode, "changed_root_post": post.returncode,
            "lease_released": released is not None,
        }
    observe(4, cases=cases)


def test_public_thread_validator_and_slug_delivery(mail, projects, tmp_path):
    from PIL import Image

    a, b = projects
    register(mail, b, "ProbeSender")
    assert not send(mail, a, "ProbeSender", thread_id="x" * 128).get("isError")
    colon = send(mail, a, "ProbeSender", thread_id="old-slug:review")
    prefixed = send(mail, a, "ProbeSender", thread_id="old-slug-" + "x" * 128)
    assert all(item.get("isError") for item in (colon, prefixed))
    file = tmp_path / "attachment.png"
    Image.new("RGB", (4, 4), "blue").save(file)
    for project in projects:
        sent = send(mail, project, "ProbeSender", thread_id="review",
                    attachment_paths=[str(file)])
        assert not sent.get("isError"), sent
    with closing(sqlite3.connect(mail["db"])) as database:
        matching = database.execute(
            "SELECT distinct project_id FROM messages WHERE thread_id='review'"
        ).fetchall()
        assert len(matching) == 2
        columns = [column[1] for column in database.execute("PRAGMA table_info(message_summaries)")]
    observe(5, thread_128_accepted=True, colon_rejected=True, prefixed_128_rejected=True,
            same_thread_label_project_count=len(matching), message_summaries_columns=columns,
            attachment_posts=2)


def test_spawn_root_replacement_and_filesystem_aliases(monkeypatch, tmp_path):
    from agentstack_mail.reservation_paths import ReservationError, normalize_path, paths_overlap
    from dashboard import server

    home, extra = tmp_path / "home", tmp_path / "extra"
    home.mkdir()
    extra.mkdir()
    windows = tmp_path / "mnt" / "c" / "work"
    windows.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("AGENTSTACK_SPAWN_ROOTS", raising=False)
    assert server._spawn_roots() == [str(home.resolve())]
    assert server._resolve_spawn_directory(str(windows)) is None
    monkeypatch.setenv("AGENTSTACK_SPAWN_ROOTS", str(windows))
    assert server._resolve_spawn_directory(str(windows)) == (str(windows), str(windows))
    assert server._resolve_spawn_directory(str(windows.parent)) is None
    monkeypatch.setenv("AGENTSTACK_SPAWN_ROOTS", str(extra))
    assert server._spawn_roots() == [str(extra.resolve())]
    monkeypatch.setenv("AGENTSTACK_SPAWN_ROOTS", os.pathsep.join(map(str, (home, extra))))
    assert server._spawn_roots() == [str(home.resolve()), str(extra.resolve())]
    original = extra / "Case.txt"
    unicode_name = extra / "Café.txt"
    original.touch()
    unicode_name.touch()
    symlink = extra / "symlink.txt"
    symlink.symlink_to(original)
    keys = {}
    for name, path in {
        "symlink": (original, symlink),
        "case": (original, extra / "case.txt"),
        "nfd": (unicode_name, extra / "Cafe\u0301.txt"),
    }.items():
        source, target = path
        native_same = target.exists() and source.samefile(target)
        try:
            overlap = paths_overlap(normalize_path(str(source)), normalize_path(str(target)))
        except ReservationError as exc:
            overlap = str(exc)
        keys[name] = {"same_os_file": native_same, "overlap": overlap}
    assert keys["symlink"]["same_os_file"]
    assert keys["symlink"]["overlap"] in {True, "CASE_RULES_UNKNOWN"}
    observe(9, explicit_replaces_home=True, explicit_home_and_extra=True,
            filesystem_alias_overlap=keys, platform=sys.platform)


def test_backup_same_instance_and_delivery_recovery(tmp_path, mail):
    from agentstack_codex_app.delivery import DeliveryManager

    health = call(mail, "health_check")
    with closing(sqlite3.connect(mail["db"])) as source, closing(sqlite3.connect(":memory:")) as backup:
        source.backup(backup)
        generation_query = "SELECT id, credential_generation FROM agents ORDER BY id"
        generations = backup.execute(generation_query).fetchall()
        project = tmp_path / "after-backup"
        project.mkdir()
        call(mail, "ensure_project", human_key=str(project))
        register(mail, project, "AfterBackup")
        live = call(mail, "health_check")
        with closing(sqlite3.connect(":memory:")) as restored:
            backup.backup(restored)
            assert restored.execute("SELECT instance_id FROM mail_instances").fetchone()[0] == (
                live["server_instance_id"]
            ) == health["server_instance_id"]
            assert restored.execute(generation_query).fetchall() == generations
            assert len(source.execute(generation_query).fetchall()) == len(generations) + 1
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    path = tmp_path / "delivery.sqlite3"
    manager = DeliveryManager(path, clock=lambda: now)
    manager.observe("old", "ProbeAgent", [123])
    manager.acquire("old", "ProbeAgent", [123], lease_owner="fixture", lease_seconds=60)
    before = manager.rows()[0]["status"]
    restarted = DeliveryManager(path, clock=lambda: now)
    assert restarted.rows()[0]["status"] == before == "leased"
    options = dict(coalesce_seconds=0, base_backoff_seconds=2, max_backoff_seconds=30)
    empty_for_renamed = restarted.ready_ids("old", "RenamedAgent", [123], **options)
    now += timedelta(minutes=4)
    restart_ready = restarted.ready_ids("old", "ProbeAgent", [123], **options)
    assert restart_ready == [123] and empty_for_renamed == []
    state = restarted.rows()[0]["status"]
    observe(10, same_instance_and_generations=True, before=before, after_expiry=state,
            renamed_ready=empty_for_renamed, expiry_ready=restart_ready,
            status=repr(restarted.status("old", "ProbeAgent")))


def test_dashboard_fallbacks_and_adapter_startup(monkeypatch, tmp_path):
    from dashboard import server
    from orrery_chatgpt_mcp import model, server as adapter

    project, vault, cwd, parallel = (tmp_path / name for name in ("project", "vault", "cwd", "parallel"))
    for path in (project, vault, cwd, parallel):
        (path / "logs").mkdir(parents=True)
    monkeypatch.chdir(cwd)
    monkeypatch.delenv("AGENTSTACK_DELIVERABLE_ROOTS", raising=False)
    monkeypatch.setattr(server, "PROJECT_KEY", str(project))
    monkeypatch.setattr(server, "VAULT", str(vault))
    assert server._deliverable_roots() == [str(project / "logs")]
    monkeypatch.setattr(server, "PROJECT_KEY", "")
    assert server._deliverable_roots() == [str(vault / "logs")]
    monkeypatch.setattr(server, "VAULT", "")
    assert server._deliverable_roots() == [str(cwd / "logs")]
    monkeypatch.setenv("AGENTSTACK_DELIVERABLE_ROOTS", os.pathsep.join(str(p / "logs") for p in (project, parallel)))
    assert server._deliverable_roots() == [str(p / "logs") for p in (project, parallel)]
    assert adapter.Config.from_env({"ORRERY_MCP_MODE": "legacy"}).project_key is None
    assert {58, 59, server.API_GENERATION} <= model.SUPPORTED_APIS["legacy"]
    assert server.API_GENERATION + 1 not in model.SUPPORTED_APIS["legacy"]
    observe(11, open_api=server.API_GENERATION, legacy_accepts_59=True,
            log_fallbacks=["project", "vault", "cwd", "explicit-multiple"])


def test_dashboard_instance_inherits_only_configured_legacy_log_roots(monkeypatch, tmp_path):
    from dashboard import server

    old, vault, cwd = [tmp_path / name for name in ("old", "vault", "cwd")]
    for root in (old, vault, cwd):
        (root / "logs").mkdir(parents=True)
    monkeypatch.chdir(cwd)
    monkeypatch.setattr(server, "PROJECT_KEY", "")
    monkeypatch.setattr(server, "VAULT", str(vault))
    monkeypatch.delenv("AGENTSTACK_DELIVERABLE_ROOTS", raising=False)
    monkeypatch.delenv("AGENTSTACK_LEGACY_DELIVERABLE_ROOT", raising=False)
    path = tmp_path / "connections/local.json"
    path.parent.mkdir()
    descriptor = {"scope_mode": "instance", "expected_server_instance_id": "fixture-id",
                  "canonical_project_key": str(old)}
    path.write_text(json.dumps(descriptor))
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", server._read_instance_scope(tmp_path))
    assert server._deliverable_roots() == []
    monkeypatch.setattr(server, "PROJECT_KEY", str(old))
    assert server._deliverable_roots() == [str(old / "logs")]
    path.write_text(json.dumps({**descriptor, "legacy_deliverable_roots": [str(p / "logs") for p in (old, vault)]}))
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", server._read_instance_scope(tmp_path))
    assert server._deliverable_roots() == [str(old / "logs"), str(vault / "logs")]
    monkeypatch.setenv("AGENTSTACK_LEGACY_DELIVERABLE_ROOT", str(vault / "logs"))
    assert server._deliverable_roots() == [str(vault / "logs")]
    monkeypatch.setenv("AGENTSTACK_DELIVERABLE_ROOTS", str(cwd / "logs"))
    assert server._deliverable_roots() == [str(cwd / "logs")]


def test_candidate_migration_changes_schema_as_well_as_values(tmp_path):
    from agentstack_mail.namespace_migration import NamespaceMigration, bundle_at
    from agentstack_mail.namespace_plan import FenceEvidence
    from agentstack_codex_app.wake import read_signal_messages

    path = ROOT / "packages/agentstack_mail/tests/fixtures/namespace_state.py"
    spec = importlib.util.spec_from_file_location("pr0_source_fixture", path)
    fixture = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fixture)
    source, choices = fixture.build(tmp_path / "source")
    before = source.manifest()
    assert len(read_signal_messages(source.signals, "two", "Alpha")) == 1
    assert read_signal_messages(source.signals, "one", "Alpha") == []
    migration = NamespaceMigration(source, tmp_path / "candidate", choices)

    def fence(generation, roster):
        return FenceEvidence(
            generation, roster, {key: "stopped" for key in roster}, True, True, True, 0,
        )

    phase = migration.resume(fence=fence)["phase"]
    result = bundle_at(migration.workspace / "candidate")
    with closing(sqlite3.connect(result.mail)) as database:
        project_tables = [row[0] for row in database.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('projects','legacy_projects')"
        )]
        summary = database.execute("SELECT cache_valid FROM message_summaries").fetchone()[0]
        attachment = database.execute("SELECT legacy_path, path FROM namespace_attachment_map").fetchone()
        assert summary == 0
    assert phase == "committed" and project_tables == ["legacy_projects"]
    assert source.manifest() == before
    mapping = json.loads((migration.workspace / "candidate" / "mapping.json").read_text())["files"]
    assert attachment == ("attachments/proof.txt", mapping["archive/projects/one/attachments/proof.txt"])
    observe(12, simulated_fence=True, project_tables=project_tables,
            source_unchanged=True, phase=phase, summary_cache_invalidated=True,
            attachment_mapped_by_old_slug=True, original_signal_resolved_by_old_slug=True)


def test_current_root_resolution_has_no_candidate_blacklist(monkeypatch, tmp_path):
    from dashboard import server

    monkeypatch.setenv("HOME", str(tmp_path))
    install = tmp_path / ".agentstack"
    install.mkdir()
    monkeypatch.setenv(
        "AGENTSTACK_SPAWN_ROOTS", os.pathsep.join(map(str, (Path("/"), tmp_path, install, Path("/tmp")))),
    )
    assert {Path(root) for root in server._spawn_roots()} == {
        path.resolve() for path in (Path("/"), tmp_path, install, Path("/tmp"))
    }
    observe(13, existing_spawn_override_accepts_all_four=True,
            candidate_cli_available=(ROOT / "bin/agentstack-protected-roots").is_file())
