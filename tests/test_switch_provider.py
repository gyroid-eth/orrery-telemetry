"""Continue an agent under the same name on another provider."""
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from _exit_terminal import ExitPane

from dashboard import server, terminal_state
from hooks import child_resume

NAME, SID, TOKEN = "FirstAgent", "11111111-2222-4333-8444-555555555555", "fixture-token"
PROGRAMS = ("claude-code", "codex-cli", "antigravity", "dsh", "hermes")
TARGETS = {
    "claude": {"provider": "claude", "model": "next"}, "codex": {"provider": "codex", "model": "next"},
    "antigravity": {"provider": "gemini", "model": "next"},
    "dsh": {"provider": "local", "harness": "dsh", "model": "next", "url_index": 0, "url_key": "a" * 64},
    "hermes": {"provider": "local", "harness": "hermes", "model": "next", "url_index": 0, "url_key": "a" * 64},
}


@pytest.fixture(params=PROGRAMS)
def closed(request, monkeypatch, tmp_path):
    program, runtime = request.param, tmp_path / "runtime"
    transcript = tmp_path / "old.jsonl"
    transcript.write_text("the earlier conversation\n")

    class World:
        spawned, mail, resumed, answer, live = [], [], [], {"ok": True, "tmux_session": NAME}, False

        def switch(self, target="codex", **body):
            return server.do_switch({"session": NAME, "history_session_id": SID, "task": "go on", **TARGETS[target], **body})

    world = World()
    world.program, world.runtime, world.transcript, world.spawned, world.mail, world.resumed = program, runtime, transcript, [], [], []
    monkeypatch.setattr(server, "RUNTIME_DIR", str(runtime))
    monkeypatch.setattr(server, "SESSION_INDEX_DIR", str(runtime / "session_index"))
    monkeypatch.setattr(server, "CODEX_LAUNCH_DIR", str(runtime / "codex_launch"))
    world.state = {"agent_id": 73, "registration_token": TOKEN, "parent_agent": "ParentAgent"}
    for path in (runtime / "child-agents" / f"{NAME}.json", runtime / "session_index" / "73.json"):
        child_resume._atomic_json(path, {**world.state, "file": path.name})
    world.records = {path: path.read_bytes() for path in runtime.rglob("*.json")}
    database = tmp_path / "mail.sqlite3"
    monkeypatch.setattr(server, "_child_resume_module", lambda: child_resume)
    monkeypatch.setattr(server, "_child_session_live", lambda *_a: world.live)
    monkeypatch.setattr(server, "tmux_state", lambda: {})
    monkeypatch.setattr(server, "lookup_agent", lambda _name: {"history_session_id": SID, "transcript_path": str(transcript)})
    monkeypatch.setattr(server, "_history_binding_fields", lambda *_a, **_k: {"history_binding": "bound"})
    monkeypatch.setattr(server, "_resume_registration", lambda *_a: {"agent_name": NAME, "agent_id": 73, "program": program, "project_key": "/p"})
    monkeypatch.setattr(server, "_permission_resume_material", lambda *_a, **_k: (
        None, None, world.state, None, {"base": "default", "tools": {"mcp": ["fixture"]}}, "/work/folder"))
    monkeypatch.setattr(server, "_native_resume_material", lambda *_a, **_k: (None, None, {"backend_id": "local"}))
    monkeypatch.setattr(child_resume, "native_approval", lambda _document: "workspace-write")
    monkeypatch.setattr(server, "_codex_child_launch_flags", lambda *, standalone: "" if standalone else "--ask-for-approval never")
    world.servers = [{"id": "next", "url_index": 1, "url_key": "b" * 64, "context": 32_000},
                     {"id": "next", "url_index": 0, "url_key": "a" * 64, "context": 64_000}]
    # The catalogue names no model of a Local server until that server is asked.
    monkeypatch.setattr(server, "_spawn_catalog_providers", lambda: [
        {"id": name, "dynamic_models": True, "models": [], "model_error": "discovery_required"} for name in ("local", "elsewhere")])
    monkeypatch.setattr(server._standard_catalog_module(), "discover_catalog", lambda rows, *_a, **_k: [
        {**row, "models": {"local": world.servers}[row["id"]]} for row in rows])
    monkeypatch.setattr(server, "_set_claude_mail_retired", lambda _name, _row, *, retired: world.mail.append(retired))
    monkeypatch.setattr(server, "_register_claude_resume", lambda _name, row, token: world.mail.append((row["program"], row["model"], token)))
    monkeypatch.setattr(server, "do_resume", lambda name, **_k: world.resumed.append(name) or {"ok": True})

    def database_():
        import sqlite3
        db = sqlite3.connect(database)
        db.executescript("CREATE TABLE IF NOT EXISTS agents(id, model, task_description, retired_at);"
                         "CREATE TABLE IF NOT EXISTS messages(id, created_ts);"
                         "CREATE TABLE IF NOT EXISTS message_recipients(message_id, agent_id, read_ts);"
                         "CREATE TABLE IF NOT EXISTS file_reservations(agent_id, released_ts, expires_ts);")
        if not db.execute("SELECT 1 FROM agents").fetchone():
            db.execute("INSERT INTO agents VALUES(73, 'old-model', 'old task', '2026-12-24 01:00:00.000000')")
            db.execute("INSERT INTO file_reservations VALUES(73, NULL, '2999-01-01 00:00:00')")
        return db
    monkeypatch.setattr(server, "_db", database_)

    def spawn(payload):
        if payload.get("dry_run"):
            return {"ok": True, "provider": payload["provider"]}
        world.spawned.append(payload)
        for path in world.records:  # Every launcher writes its own records over the old ones.
            path.write_text("{}")
        (runtime / "child-agents" / f"{NAME}.agy-status.json").write_text("{}")
        return dict(world.answer)
    monkeypatch.setattr(server, "do_spawn", spawn)
    world.fake_spawn = spawn
    return world


def _recorded_remote_parent_switch(closed, monkeypatch, tmp_path):
    """Use the real dry-run launch path for a stopped agent whose parent is on a peer."""
    closed.state["parent_agent"] = "ParentAgent@peer-b"
    for path in (closed.runtime / "child-agents" / f"{NAME}.json", closed.runtime / "session_index" / "73.json"):
        child_resume._atomic_json(path, {**closed.state, "file": path.name})
    monkeypatch.setattr(server, "_permission_resume_material", lambda *_a, **_k: (
        None, None, closed.state, None, {"base": "default", "tools": {"mcp": ["fixture"]}}, str(tmp_path)))
    monkeypatch.setattr(server, "_project_key", lambda: "/p")
    monkeypatch.setattr(server, "_PEER_SNAPSHOT_CACHE", {})
    monkeypatch.setattr(server, "_load_peer_snapshot_config", lambda: {"peers": {"peer-b": {"label": "peer-b"}}})
    script = tmp_path / "launcher"
    script.write_text("#!/bin/sh\n")

    def spawn(payload):
        if payload.get("dry_run"):
            request, error = server._spawn_request(payload)
            assert error is None
            spec = server.SpawnLaunchSpec(payload["provider"], "codex-cli", payload["model"], str(script))
            return server._spawn_launch(payload, request, spec, {"transferred": True}, lambda: None)
        return closed.fake_spawn(payload)
    monkeypatch.setattr(server, "do_spawn", spawn)


@pytest.mark.parametrize("closed", PROGRAMS, indirect=True)
def test_offline_remote_parent_switch_uses_its_record_end_to_end(closed, monkeypatch, tmp_path):
    _recorded_remote_parent_switch(closed, monkeypatch, tmp_path)
    timeouts = []

    def offline(_cfg, _peer, timeout, *_args, **_kwargs):
        timeouts.append(timeout)
        raise TimeoutError("peer is offline")
    monkeypatch.setattr(server, "_mtls_get_peer_agents", offline)
    monkeypatch.setattr(server, "_mtls_get_peer_recipient",
                        lambda *_a, **_k: pytest.fail("recipient lookup reached an offline peer"))
    result = closed.switch("codex", check_only=True)
    assert result["ok"], result
    assert len(timeouts) == 1 and timeouts[0] <= server._PEER_SNAPSHOT_TIMEOUT
    timeouts.clear()
    result = closed.switch("codex")
    assert result["ok"], result
    launch, = closed.spawned
    assert launch["parent"] == "ParentAgent@peer-b" and launch["switch"].token == TOKEN
    assert len(timeouts) == 1 and timeouts[0] <= server._PEER_SNAPSHOT_TIMEOUT


@pytest.mark.parametrize("answer", ["missing", "retired", "http"])
def test_remote_parent_switch_keeps_what_a_reachable_peer_answers(closed, monkeypatch, tmp_path, answer):
    _recorded_remote_parent_switch(closed, monkeypatch, tmp_path)

    def agents(*_a, **_k):
        if answer == "http":
            raise server._PeerSnapshotError(500, "HTTP 500")
        return {"machine_label": "peer-b", "roster_observed": True, "roster_stale": False,
                "agents": [] if answer == "missing" else [{"name": "ParentAgent", "id": "ParentAgent"}]}
    monkeypatch.setattr(server, "_mtls_get_peer_agents", agents)

    def recipient(*_a, **_k):
        raise server._PeerSnapshotError(404, answer, code="AGENT_RETIRED")
    monkeypatch.setattr(server, "_mtls_get_peer_recipient", recipient)
    result = closed.switch("codex", check_only=True)
    assert not result["ok"]
    assert {"missing": "was not found", "retired": "not an active Mail recipient", "http": "roster unavailable"}[answer] in result["error"]
    assert closed.spawned == []


@pytest.mark.parametrize("target", TARGETS)
def test_every_harness_continues_on_every_other_with_its_own_identity(closed, target):
    result = closed.switch(target)
    assert result["ok"], result
    launch, = closed.spawned
    assert launch["switch"] == server._Switch(TOKEN, "old task") and launch["name"] == NAME and launch["parent"] == "ParentAgent"
    assert launch["dir"] == "/work/folder" and launch["tools"] == {"mcp": ["fixture"]} and launch["worktree"] is False
    assert closed.mail == [False] and closed.resumed == []
    kept, = server.past_conversations(NAME)
    assert kept["transcript_path"] == str(closed.transcript) and kept["program"] == closed.program
    folder = closed.runtime / "child-agents" / f"{NAME}.past"
    assert [path.name for path in folder.rglob("*") if path.is_file()] == ["conversation.json"]  # No copy of a credential.
    assert {path.stat().st_mode & 0o777 for path in (folder, *folder.iterdir())} == {0o700}


def test_a_failed_start_puts_everything_back(closed):
    closed.answer = {"ok": False, "error": "fixture failure"}
    result = closed.switch()
    assert not result["ok"] and result["error"] == f"fixture failure. {NAME} is back on its earlier conversation"
    assert {path: path.read_bytes() for path in closed.runtime.rglob("*.json")} == closed.records
    assert closed.mail == [False, (closed.program, "old-model", TOKEN), True] and closed.resumed == [NAME]
    assert server.past_conversations(NAME) == [] and closed.transcript.read_text() == "the earlier conversation\n"


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("started", [True, False])
def test_what_a_failed_launcher_removes_or_leaves_does_not_stop_the_return(closed, monkeypatch, target, started):
    """Antigravity's launcher deletes the credential. dsh and Hermes can leave a pending registration. Either one stops a resume."""
    credential, start = closed.runtime / f"agent_token_{NAME}", server.do_spawn
    pending = closed.runtime / "child-agents" / f".{NAME}.registration-pending.json"
    handoff, other = (closed.runtime / "spawn-tokens" / f"{name}.0123456789abcdef.token" for name in (NAME, f"{NAME}.b"))
    child_resume._atomic_bytes(credential, TOKEN.encode())

    def spawn(payload):
        if not payload.get("dry_run"):
            credential.unlink()
            if not started:
                for path in (pending, handoff, handoff.with_name(f"{handoff.name}.binding.json"), other):
                    child_resume._atomic_bytes(path, TOKEN.encode())
        return start(payload)
    monkeypatch.setattr(server, "do_spawn", spawn)
    monkeypatch.setattr(server, "do_resume", lambda _name, **_k: {"ok": credential.is_file() and not pending.exists()})
    closed.answer = {"ok": started, "error": "fixture failure"}
    result = closed.switch(target)
    assert result["ok"] or result["error"] == f"fixture failure. {NAME} is back on its earlier conversation"
    if not started:
        assert credential.read_bytes() == TOKEN.encode() and credential.stat().st_mode & 0o777 == 0o600
        assert all(path.exists() for path in (handoff, other))  # Another launch of the same name can own it.
    folder = closed.runtime / "child-agents" / f"{NAME}.past"  # No copy of it stays, however the change ended.
    assert not [path for path in folder.rglob("*") if path.is_file() and TOKEN.encode() in path.read_bytes()]


@pytest.mark.parametrize("closed", ["codex-cli"], indirect=True)
@pytest.mark.parametrize("live, pending, why", [
    (True, False, "may still be closing. Resume it once its terminal is gone"),
    (None, False, "may still be closing. Resume it once its terminal is gone"),
    (False, False, "is closed. Resume it to return to its earlier conversation"),
    (False, True, "is open again, but its conversation is not confirmed. Check its terminal")])
def test_a_person_reads_what_failed_and_what_to_do_next(closed, monkeypatch, caplog, live, pending, why):
    """What only the program needs goes to the log. An agent that may still be open is never opened a second time."""
    def spawn(_payload):
        closed.live = live
        return {"ok": False, "registration_retained": True, "launch_failure": {"code": "mcp_not_ready", "cli": "Antigravity"},
                "error": "spawn launcher exited with status 1; cleanup is unconfirmed; owner state and credential handoff were retained"
                         f"; child registration '{NAME}' remains because of a fixture"}
    start = server.do_spawn
    monkeypatch.setattr(server, "do_spawn", lambda payload: start(payload) if payload.get("dry_run") else spawn(payload))
    answer = {"ok": False, "error": "fixture refusal", **({"resume_confirmation_pending": True} if pending else {})}
    monkeypatch.setattr(server, "do_resume", lambda name, **_k: closed.resumed.append(name) or answer)
    clock = iter(range(1000))
    monkeypatch.setattr(server.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(server.time, "sleep", lambda _seconds: None)
    result = closed.switch("antigravity")
    assert result["error"] == f"Antigravity could not confirm required tools in /mcp before the first task. {NAME} {why}"
    assert result["stopped"] is not pending and closed.resumed == ([NAME] if live is False else [])
    assert "owner state and credential handoff" in caplog.text
    assert ("fixture refusal" in caplog.text) is (live is False)


@pytest.mark.parametrize("live", [True, None])
def test_a_terminal_that_stays_open_keeps_its_records_until_it_closes(closed, monkeypatch, live):
    """Codex keeps its terminal while it updates itself. Its records stay its own, and the earlier ones return after it."""
    start = server.do_spawn
    monkeypatch.setattr(server, "do_spawn", lambda payload: start(payload) if payload.get("dry_run") else (setattr(closed, "live", live), start(payload))[1])
    monkeypatch.setattr(child_resume, "recover_stopped_children", lambda *_a, **_k: [])
    monkeypatch.setattr(child_resume, "tmux_session_names", lambda **_k: None)
    clock = iter(range(10_000))
    monkeypatch.setattr(server.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(server.time, "sleep", lambda _seconds: None)
    closed.answer = {"ok": False, "error": "fixture failure"}
    assert not closed.switch()["ok"] and closed.resumed == [] and closed.mail == [False]
    during = {path: path.read_bytes() for path in closed.runtime.rglob("*") if path.is_file()}
    assert all(during[path] == b"{}" for path in closed.records)
    server._recover_stopped_children()
    server._settle_interrupted_switches(0)  # The dashboard started again.
    assert {path: path.read_bytes() for path in closed.runtime.rglob("*") if path.is_file()} == during
    closed.live = False
    assert "is still open" in closed.switch()["error"]  # Never starts from the records of the launch that failed.
    server._settle_interrupted_switches(0)
    server._recover_stopped_children()
    assert {path: path.read_bytes() for path in closed.runtime.rglob("*.json")} == closed.records
    assert closed.mail[-2:] == [(closed.program, "old-model", TOKEN), True] and server.past_conversations(NAME) == []
    closed.answer = {"ok": True}
    assert closed.switch()["ok"]


@pytest.mark.parametrize("back", [True, False])
@pytest.mark.parametrize("why", ["list", "conversation", "Mail"])
def test_what_goes_wrong_after_closing_opens_the_agent_again(closed, monkeypatch, why, back):
    monkeypatch.setattr(server, "do_resume", lambda name, **_k: closed.resumed.append(name) or {"ok": back})
    pair = "configured URL/model selection is unavailable"
    start = server.do_spawn

    def spawn(payload):  # Without the key of a server the real one refuses, as when nobody could tell which server it is.
        return start(payload) if payload.get("url_key") else {"ok": False, "error": pair}
    monkeypatch.setattr(server, "do_spawn", spawn)
    monkeypatch.delitem(TARGETS["dsh"], "url_key")
    assert closed.switch("dsh", check_only=True)["ok"]
    body, error = {}, pair
    if why == "list":  # It answered the check, and does not answer now.
        closed.servers.clear()
    elif why == "conversation":
        body, error = {"history_session_id": "another"}, "The conversation changed. Refresh to continue"
    else:
        real, error = server._set_claude_mail_retired, "Mail is busy"

        def busy(name, row, *, retired):
            if not retired:
                raise server._ResumeCapabilityError("config_unrestorable", error)
            real(name, row, retired=retired)
        monkeypatch.setattr(server, "_set_claude_mail_retired", busy)
    place = f"{NAME} is back on its earlier conversation" if back else f"{NAME} is closed. Resume it to return to its earlier conversation"
    assert closed.switch("dsh", **body) == {"ok": False, "stopped": not back, "error": f"{error}. {place}"}
    assert closed.resumed == [NAME] and closed.spawned == [] and server.past_conversations(NAME) == []
    assert {path: path.read_bytes() for path in closed.runtime.rglob("*.json")} == closed.records


@pytest.fixture
def travelling(closed, monkeypatch):
    """One agent whose tools record is written as each real launcher writes it, and read by the real reader."""
    record, world = child_resume.tools_record_path(closed.runtime, NAME), closed
    world.now, world.sid, world.record = world.program, SID, record
    spec = {"base": "default", "tools": {"browser_mode": "off", "screen_off": True}}
    tools = server._child_tools_module()

    def material(*_a, **_k):
        if world.now == "codex-cli":
            saved = tools.read_codex_record(str(record))
        elif world.now == "claude-code":
            saved = None
        else:
            saved = (child_resume.permission_selection(world.runtime, {**world.state, "agent_name": NAME}, world.sid) or {}).get("selection")
        return None, None, world.state, None, saved or spec, "/work/folder"

    def opened(program, sid):
        world.now, world.sid = program, sid
        if program == "codex-cli":
            tools.write_codex_record(str(record), spec)

    def changed():  # The person changes this agent's tools; its record then names this conversation.
        if world.now not in ("claude-code", "codex-cli"):
            child_resume._atomic_json(record, {"version": 1, "agent_id": 73, "history_session_id": world.sid, "selection": spec})

    def spawn(payload):
        if payload.get("dry_run"):
            return {"ok": True, "provider": payload["provider"]}
        world.spawned.append(payload)
        assert not (world.runtime / "child-agents" / f"{NAME}.agy-config").exists()  # Antigravity does not start over an old one.
        if world.answer["ok"]:
            opened(dict(zip(TARGETS, PROGRAMS))[world.target], f"conversation-{len(world.spawned)}")
        return dict(world.answer)

    def go(target, **answer):
        world.target, world.answer = target, answer or {"ok": True}
        return world.switch(target, history_session_id=world.sid)
    world.opened, world.changed, world.go = opened, changed, go
    monkeypatch.setattr(server, "_permission_resume_material", material)
    monkeypatch.setattr(server, "lookup_agent", lambda _name: {"history_session_id": world.sid})
    monkeypatch.setattr(server, "_resume_registration", lambda *_a: {
        "agent_name": NAME, "agent_id": 73, "program": world.now, "project_key": "/p"})
    monkeypatch.setattr(server, "do_spawn", spawn)
    return world


@pytest.mark.parametrize("closed", ["claude-code"], indirect=True)
@pytest.mark.parametrize("tools_changed", [False, True])
def test_one_agent_goes_through_every_pair_in_a_row(travelling, tools_changed):
    names = list(TARGETS)
    order = [name for i, first in enumerate(names) for name in (first, *(x for later in names[i + 1:] for x in (first, later)))] + names[:1]
    assert set(zip(order, order[1:])) == {(a, b) for a in names for b in names} and len(order) == 26
    for old, new in zip(order, order[1:]):
        if tools_changed:
            travelling.changed()
        (travelling.runtime / "child-agents" / f"{NAME}.agy-config" / ".agents").mkdir(parents=True)  # The PC went down here.
        before = travelling.record.read_bytes() if travelling.record.exists() else None
        assert not travelling.go(new, ok=False, error="fixture failure")["ok"]
        assert (travelling.record.read_bytes() if travelling.record.exists() else None) == before, (old, new)
        result = travelling.go(new)
        assert result["ok"], (old, new, result)
        assert travelling.record.exists() == (new == "codex"), (old, new)


@pytest.fixture
def relayed(closed, monkeypatch):
    """OpenCode Go gives Mail only. Each launch leaves the tools it really got as this agent's record."""
    world, narrow, connection = closed, {"base": "mail-only", "tools": {"screen_off": True}}, {"id": "opencode-go", "relayed": True}
    monkeypatch.setitem(TARGETS, "go", {"provider": "opencode-go", "harness": "dsh", "model": "next"})
    monkeypatch.setattr(server, "_spawn_catalog_providers", lambda: [connection])
    monkeypatch.setattr(server, "_ask_model_servers", lambda _provider: ([{"id": "next"}], None))
    monkeypatch.setattr(server, "_permission_resume_material", lambda *_a, **_k: (None, None, world.state, None, world.got, "/work/folder"))

    def spawn(payload):
        go = payload["provider"] == "opencode-go"
        spec = {"base": payload.get("base", "default"), "tools": payload["tools"]}
        if payload["provider"] == "gemini" and spec["base"] != "default":
            return {"ok": False, "error": "Antigravity supports only the managed Computer use selection"}
        if payload.get("dry_run"):
            return {"ok": True, "provider": payload["provider"]}
        if world.answer["ok"]:
            world.got = narrow if go else spec
        return dict(world.answer)
    monkeypatch.setattr(server, "do_spawn", spawn)
    return world


CHOSEN = [{"base": "default", "tools": {}}, {"base": "default", "tools": {"mcp": ["fixture"]}}, {"base": "mail-only", "tools": {}}]
only_claude = pytest.mark.parametrize("closed", ["claude-code"], indirect=True)


@only_claude
@pytest.mark.parametrize("chosen", CHOSEN)
@pytest.mark.parametrize("target", ["claude", "codex", "antigravity"])
def test_what_the_person_chose_comes_back_after_opencode_go(relayed, chosen, target):
    relayed.got = chosen
    fewer = [{"code": "tools"}] if chosen["base"] == "default" else []
    assert [item for item in relayed.switch("go", check_only=True)["changes"] if item["code"] == "tools"] == fewer
    for _ in range(2):  # Another model of OpenCode Go in between.
        assert relayed.switch("go")["ok"] and relayed.got["base"] == "mail-only"
    assert "tools" not in [item["code"] for item in relayed.switch("go", check_only=True)["changes"]]
    relayed.answer = {"ok": False, "error": "fixture failure"}
    assert not relayed.switch("claude")["ok"] and relayed.got["base"] == "mail-only"
    relayed.answer = {"ok": True}
    result = relayed.switch(target)
    if target == "antigravity" and chosen["base"] == "mail-only":
        assert not result["ok"] and relayed.got["base"] == "mail-only"
        return
    assert result["ok"] and relayed.got == chosen
    relayed.got = {"base": "mail-only", "tools": {}}  # Chosen since. The old choice is not used twice.
    assert relayed.switch("claude")["ok"] and relayed.got["base"] == "mail-only"


@only_claude
def test_tools_changed_on_opencode_go_are_kept(relayed):
    relayed.got = {"base": "default", "tools": {"mcp": ["fixture"]}}
    assert relayed.switch("go")["ok"]
    relayed.got = {"base": "mail-only", "tools": {"browser_mode": "off"}}
    child_resume._atomic_json(child_resume.tools_record_path(relayed.runtime, NAME), {"selection": relayed.got})
    assert relayed.switch("claude")["ok"] and relayed.got == {"base": "default", "tools": {"browser_mode": "off"}}


@only_claude
@pytest.mark.parametrize("other", [False, True])
def test_mail_only_without_a_note_of_this_agent_is_never_widened(relayed, other):
    relayed.got = {"base": "default", "tools": {}}
    assert relayed.switch("go")["ok"]
    note, = relayed.runtime.rglob("chosen.json")
    assert "chosen" not in json.dumps(server.past_conversations(NAME))
    note.write_text(json.dumps({**json.loads(note.read_text()), "agent_id": 74})) if other else note.unlink()
    assert relayed.switch("claude")["ok"] and relayed.got == {"base": "mail-only", "tools": {"screen_off": True}}


def test_looking_first_names_what_changes_and_starts_nothing(closed):
    looser = closed.program != "codex-cli"  # A child of Codex never asks; the others do.
    result = closed.switch(check_only=True)
    assert result == {"ok": True, "past": [], "window": 200_000, "held": None, "request": None, "same": closed.program == "codex-cli", "server": {}, "changes": [
        {"code": "reservations", "count": 1}, *([{"code": "no_approval"}] if looser else []),
        *([{"code": "no_sandbox"}] if closed.program == "dsh" else [])]}
    assert closed.switch("dsh", check_only=True)["changes"] == [{"code": "reservations", "count": 1}]
    assert closed.switch("dsh", check_only=True)["window"] == 64_000
    assert closed.spawned == closed.mail == [] and {path: path.read_bytes() for path in closed.runtime.rglob("*.json")} == closed.records


@pytest.mark.parametrize("sandbox", ["on", "off"])
def test_every_guard_that_would_be_lost_is_named(closed, monkeypatch, sandbox):
    """A child of Codex never asks. With the sandbox for children on, that sandbox is its only guard."""
    monkeypatch.setenv("AGENTSTACK_CHILD_SANDBOX", sandbox)
    boxed = sandbox == "on" and closed.program != "hermes" or closed.program == "dsh"
    asks = closed.program != "codex-cli"
    loose = [item["code"] for item in closed.switch("dsh", check_only=True, dsh_approval_mode="danger-full-access")["changes"][1:]]
    assert loose == ["no_approval"] * asks + ["no_sandbox"] * boxed
    assert closed.switch("dsh", check_only=True)["changes"][1:] == []
    closed.switch("dsh")
    assert closed.spawned[0].get("dsh_approval_mode") == ("workspace-write" if asks or boxed else None)
    to_codex = [item["code"] for item in closed.switch("codex", check_only=True)["changes"][1:]]
    assert to_codex == ["no_approval"] * asks + ["no_sandbox"] * (boxed and sandbox == "off")


def test_claude_is_not_said_to_ask_unless_the_agent_was_already_on_claude(closed):
    """Whether Claude asks is a setting of that PC. A child of Codex never asked, so nothing is lost."""
    named = "no_approval" in [item["code"] for item in closed.switch("claude", check_only=True)["changes"]]
    assert named is (closed.program not in ("claude-code", "codex-cli"))


def test_the_mail_list_keeps_what_the_agent_was_asked_to_do(closed):
    closed.switch("codex")
    assert closed.spawned[0]["switch"].about == "old task"


def test_a_phone_names_a_local_server_by_its_place_only(closed, monkeypatch):
    monkeypatch.delitem(TARGETS["dsh"], "url_key")
    assert closed.switch("dsh", check_only=True)["window"] == 64_000
    closed.switch("dsh")
    assert (closed.spawned[0]["url_index"], closed.spawned[0]["url_key"]) == (0, "a" * 64)


def test_a_local_model_needs_its_server_named_only_when_several_have_it(closed, monkeypatch):
    for key in ("url_index", "url_key"):
        monkeypatch.delitem(TARGETS["dsh"], key)
    refused = closed.switch("dsh", check_only=True)
    assert refused["error"] == "More than one server has this model. Add --url-index 0 or 1" and closed.spawned == []
    closed.servers = [closed.servers[0], {"id": "other", "url_index": 0, "url_key": "a" * 64, "context": 64_000}]
    assert closed.switch("dsh", check_only=True)["window"] == 32_000
    assert closed.switch("dsh")["ok"]
    assert (closed.spawned[0]["url_index"], closed.spawned[0]["url_key"]) == (1, "b" * 64)


def test_a_silent_server_is_named_and_the_agent_is_left_alone(closed, monkeypatch):
    asked = []

    def discover(rows, *_a, **options):
        asked.append(options["chosen"])
        return [{**row, "label": "Local", "models": closed.servers, "endpoints": [
            {"url_index": 0, "reason": None}, {"url_index": 1, "reason": "model_discovery_failed"}]} for row in rows]

    monkeypatch.setattr(server._standard_catalog_module(), "discover_catalog", discover)
    # The other server's silence does not matter when the chosen one answered.
    assert closed.switch("dsh", check_only=True)["window"] == 64_000
    del closed.servers[1]
    closed.servers[0]["id"] = "other"
    refused = closed.switch("dsh", check_only=True)
    assert refused["error"] == "Local did not return its model list (url_index 1). Try again"
    assert asked == [True, True] and closed.spawned == []


def test_the_server_is_not_asked_again_once_the_agent_is_closed(closed, monkeypatch):
    for key in ("url_index", "url_key"):
        monkeypatch.delitem(TARGETS["dsh"], key)
    del closed.servers[0]
    chosen = closed.switch("dsh", check_only=True)["server"]
    assert chosen == {"url_index": 0, "url_key": "a" * 64}
    monkeypatch.setattr(server._standard_catalog_module(), "discover_catalog", lambda *_a, **_k: pytest.fail("asked again"))
    assert closed.switch("dsh", **chosen)["ok"] and {key: closed.spawned[0][key] for key in chosen} == chosen


@pytest.mark.parametrize("switch", [None, server._Switch("fixture-token")])
def test_only_a_new_agent_is_watched_for_starting_its_task(switch):
    spec = server.SpawnLaunchSpec(provider="claude", program="claude-code", model="next", script="fixture")
    env = server._spawn_env_overrides({"switch": switch} if switch else {}, spec)
    assert env.get("AGENTSTACK_CHILD_START_CHECK") == ("0" if switch else None)


HOME = {"claude-code": "claude", "codex-cli": "codex"}


@pytest.mark.parametrize("target", TARGETS)
def test_only_the_same_cli_and_provider_can_reopen_the_conversation(closed, target):
    assert closed.switch(target, check_only=True)["same"] is (HOME.get(closed.program, closed.program) == target)
    assert closed.switch(target, check_only=True, provider="another-provider").get("same") is not True


def test_dsh_with_another_approval_setting_starts_anew(closed):
    look = closed.switch("dsh", check_only=True, dsh_approval_mode="danger-full-access")
    assert look["same"] is False


@pytest.mark.parametrize("arrived", [True, False])
def test_the_whole_conversation_is_reopened_and_then_the_message_is_sent(closed, monkeypatch, arrived):
    opened, said = [], []
    monkeypatch.setattr(server, "_jump_with_model", lambda name, _module, model, *, say, **choice: (
        opened.append((name, model, choice)), said.append((name, say))) and {"ok": True, "arrived": arrived})
    result = closed.switch("dsh", whole=True, effort="high")
    assert result == {"ok": True, "arrived": arrived} and said == [(NAME, "go on")]
    assert opened == [(NAME, "next", {"open_terminal": False, "effort": "high", "url_key": "a" * 64})]
    assert closed.spawned == closed.mail == [] and server.past_conversations(NAME) == []
    assert {path: path.read_bytes() for path in closed.runtime.rglob("*.json")} == closed.records


def test_a_reopening_that_fails_goes_back_to_the_model_it_had(closed, monkeypatch):
    answers = [{"ok": False, "error": "fixture failure"}, RuntimeError("closed again"),
               {"ok": False, "error": "unknown", "resume_confirmation_pending": True}]

    def jump(*_a, **_k):
        if isinstance(answer := answers.pop(0), Exception):
            raise answer
        return answer
    monkeypatch.setattr(server, "_jump_with_model", jump)
    for reason in ("fixture failure", "closed again"):
        assert closed.switch(whole=True)["error"] == f"{reason}. {NAME} is back on its earlier conversation"
        assert closed.resumed == [NAME]
        closed.resumed.clear()
    assert closed.switch(whole=True)["error"] == "unknown" and closed.resumed == []  # It may be open already.


@pytest.mark.parametrize("answers, arrived, typed", [
    ([None], True, 1), (["The agent is busy.", None], True, 2),
    (["The effort command was sent, but the agent did not confirm it."], False, 1)])
def test_a_message_is_typed_until_it_is_accepted_and_never_twice(monkeypatch, answers, arrived, typed):
    calls = []
    monkeypatch.setattr(server, "_agent_program", lambda _name: "codex-cli")
    monkeypatch.setattr(server, "_tmux", lambda _args: "%7\n")
    monkeypatch.setattr(server, "_tmux_run", lambda *_a, **_k: None)
    monkeypatch.setattr(server, "_has_session", lambda _name: True)
    monkeypatch.setattr(server, "_child_session_live", lambda *_a: True)
    monkeypatch.setattr(server.time, "sleep", lambda _seconds: None)
    monkeypatch.setattr(server, "_runtime_tmux_api", lambda: {
        "submit_terminal_text": lambda _run, admit, pane, text, **_k: calls.append((admit(), pane, text)) or answers.pop(0)})
    assert server._say(NAME, "go on") is arrived and calls == [(True, "%7", "go on")] * typed


def test_a_cli_that_closes_again_is_a_failed_start(monkeypatch):
    monkeypatch.setattr(server, "_agent_program", lambda _name: "claude-code")
    monkeypatch.setattr(server, "_tmux", lambda _args: "")
    monkeypatch.setattr(server, "_tmux_run", lambda *_a, **_k: None)
    monkeypatch.setattr(server, "_has_session", lambda _name: False)
    monkeypatch.setattr(server, "_child_session_live", lambda *_a: False)
    with pytest.raises(RuntimeError, match="closed again"):
        server._say(NAME, "go on")


@pytest.mark.parametrize("model, size", [
    ("claude-sonnet-5-6", 1_000_000), ("claude-opus-4-8", 1_000_000), ("claude-haiku-4-5", 200_000), ("claude-opus-4-6", 200_000),
    ("gemini-next", 1_048_576), ("gpt-6.3-astra", 258_400), ("gpt-5.6-luna", 258_400), ("gpt-next", 200_000), ("anything-else", 200_000)])
def test_an_unknown_model_counts_as_small(model, size):
    assert server._window(model) == size


def test_mail_that_arrived_while_it_was_closed_is_mentioned(closed):
    with server._db() as db:
        db.executemany("INSERT INTO messages VALUES(?, ?)", [(1, "2026-12-24 00:59:00.000000"), (2, "2026-12-24 01:00:03.000000")])
        db.executemany("INSERT INTO message_recipients VALUES(?, 73, NULL)", [(1,), (2,)])
    closed.switch()
    assert "1 Mail message(s) arrived while you were closed" in closed.spawned[0]["task"]


def test_the_look_returns_the_first_mail_the_parent_sent_to_this_agent(closed, monkeypatch, tmp_path):
    assert closed.switch(check_only=True)["request"] is None  # No Mail can be read here.
    db = sqlite3.connect(tmp_path / "full.sqlite3", check_same_thread=False)
    db.executescript("""CREATE TABLE projects(id, human_key); CREATE TABLE agents(id, name);
        CREATE TABLE messages(id, project_id, sender_id, created_ts, subject, body_md, importance, thread_id, topic, ack_required);
        CREATE TABLE message_recipients(message_id, agent_id, kind, read_ts, ack_ts);
        INSERT INTO projects VALUES(1, '/p'); INSERT INTO agents VALUES(73, 'FirstAgent'), (80, 'ParentAgent'), (81, 'OtherAgent');""")
    mails = [(81, 73, "to", "from another"), (80, 81, "to", "to another"), (80, 73, "cc", "a copy"), (73, 80, "to", "my question"),
             (80, 73, "to", "Count the files"), *[(80, 73, "to", "later")] * 250]
    for number, (sender, to, kind, body) in enumerate(mails):
        db.execute("INSERT INTO messages VALUES(?, 1, ?, ?, 'The task', ?, 'normal', NULL, NULL, 0)",
                   (number, sender, f"2026-12-24 00:{number // 60:02}:{number % 60:02}", body))
        db.execute("INSERT INTO message_recipients VALUES(?, ?, ?, NULL, NULL)", (number, to, kind))
    monkeypatch.setattr(server, "_project_key", lambda: "/p")
    monkeypatch.setattr(server, "_db", lambda: db)
    assert server._first_request(NAME, "ParentAgent") == {"sender": "ParentAgent", "subject": "The task", "body": "Count the files"}
    assert server._first_request(NAME, None) is None  # An agent that a person started.
    assert server.edge_messages_payload("ParentAgent", NAME, 1)["messages"][0]["body"] == "later"  # Other readers still get the newest.


def test_an_unreadable_first_mail_does_not_stop_the_switch(closed):
    assert closed.switch(check_only=True)["request"] is None and closed.switch()["ok"]


@pytest.mark.parametrize("live", [True, False, None])
def test_a_change_that_a_restart_cut_off_is_finished_or_undone(closed, monkeypatch, live):
    with monkeypatch.context() as dying:
        dying.setattr(server, "_settle_switch", lambda *_a, **_k: (_ for _ in ()).throw(SystemExit))
        with pytest.raises(SystemExit):
            closed.switch()
    closed.live = live
    before = {path: path.read_bytes() for path in closed.runtime.rglob("*.json")}
    server._settle_interrupted_switches(0)
    after = {path: path.read_bytes() for path in closed.runtime.rglob("*.json")}
    if live is None:  # tmux gave no answer: change nothing.
        assert after == before
    elif live:
        assert len(server.past_conversations(NAME)) == 1 and [path.name for path in after if ".past/" in str(path)] == ["conversation.json"]
    else:
        assert (closed.runtime / f"agent_token_{NAME}").read_bytes() == TOKEN.encode() and not [*(closed.runtime / "child-agents" / f"{NAME}.past").iterdir()]
        assert after == closed.records and closed.mail[-2:] == [(closed.program, "old-model", TOKEN), True]


@pytest.mark.parametrize("closed", ["codex-cli"], indirect=True)
def test_a_copy_put_back_during_the_wait_does_not_stop_the_others(closed, monkeypatch):
    """The regular check can restore a failed launch while the start of the dashboard still waits for it."""
    children, settled, settle = closed.runtime / "child-agents", [], server._settle_switch
    for name in (NAME, "OtherAgent"):
        child_resume._atomic_json(children / f"{name}.past" / "1" / "registration.json", {
            "agent_name": name, "agent_id": 73, "program": closed.program, "model": "old-model"})
        child_resume._atomic_json(children / f"{name}.past" / "1" / "state.json", closed.state)
    (children / f"{NAME}.past" / "1" / "failed").touch()
    monkeypatch.setattr(child_resume, "recover_stopped_children", lambda *_a, **_k: [])
    monkeypatch.setattr(child_resume, "tmux_session_names", lambda **_k: None)
    monkeypatch.setattr(server.time, "sleep", lambda _seconds: server._recover_stopped_children())
    monkeypatch.setattr(server, "_settle_switch", lambda past, **how: (settle(past, **how), settled.append(past.parent.name)))
    server._settle_interrupted_switches(0)
    assert settled == [f"{NAME}.past", "OtherAgent.past"]


def test_dsh_keeps_asking_when_the_agent_asked_before(closed):
    closed.switch("dsh")
    assert closed.spawned[0].get("dsh_approval_mode") == (None if closed.program == "codex-cli" else "workspace-write")


def test_an_open_agent_or_another_conversation_is_refused(closed, monkeypatch):
    assert "changed" in closed.switch(history_session_id="another")["error"]
    monkeypatch.setattr(server.time, "monotonic", iter(range(0, 1000, 20)).__next__)
    closed.live = True
    assert "Exit it first" in closed.switch()["error"] and closed.spawned == []


def test_what_looks_like_a_key_is_not_carried(closed):
    keys = ["sk-ant-" + "api03-" + "a1B2" * 8, "ghp_" + "c3D4" * 9, "xoxb-" + "1234567890-abcdef"]
    closed.switch(past=[f"[user]\nuse {keys[0]}", f"[you]\n{keys[1]} and {keys[2]}", "the end"])
    task = closed.spawned[0]["task"]
    assert not any(key in task for key in keys) and task.count("[hidden]") == 3 and task.startswith("go on") and task.endswith("the end")


@pytest.mark.parametrize("value", [True, {"agent_id": 73, "token": "x"}])
def test_nobody_outside_can_ask_to_take_over_a_name(value):
    result = server.do_spawn({"name": NAME, "task": "x", "standalone": True, "dir": "/tmp", "dry_run": True, "switch": value})
    assert not result["ok"] and "switch" in result["error"]


MENU = """ ● You've hit your weekly limit · resets Dec 27
 What do you want to do?
 ❯ 1. Stop and wait for limit to reset
   2. Wait here, then continue automatically at Dec 27
   3. Upgrade your plan
 enter to confirm · esc to cancel"""


def test_only_the_limit_menu_that_ends_the_screen_counts():
    assert terminal_state.claude_limit_menu(MENU)
    assert not terminal_state.claude_limit_menu(MENU + "\n❯ \n  ? for shortcuts")
    assert not terminal_state.claude_limit_menu(MENU.replace("Stop and wait for limit to reset", "Yes, delete it"))


def test_find_knows_the_name_of_a_conversation_held_before(tmp_path):
    home, record = tmp_path, tmp_path / ".claude/projects/-work" / f"{SID}.jsonl"
    record.parent.mkdir(parents=True)
    stamp = server.datetime.now(server.timezone.utc).isoformat()
    record.write_text(json.dumps({"type": "user", "timestamp": stamp, "message": {"content": "remember the orchid"}}) + "\n")
    child_resume._atomic_json(home / f".agentstack/runtime/child-agents/{NAME}.past/1/conversation.json", {"transcript_path": str(record)})
    result = subprocess.run([sys.executable, str(Path(server.__file__).resolve().parents[1] / "bin/orrery-find"), "orchid", "--agent", NAME],
                            text=True, capture_output=True, timeout=30, env={"HOME": str(home), "PATH": os.environ["PATH"], "LANG": "C.UTF-8"})
    assert "remember the orchid" in result.stdout, result


@pytest.mark.parametrize("seen, sent", [("", 1), ("a" * 32, 2)])
def test_the_command_changes_exactly_what_it_looked_at(seen, sent):
    calls, result = the_command([{"ok": bool(seen), **({"seen": seen} if seen else {"error": "busy"})}, {"ok": True, "result": "restarted"}][:sent])
    assert result.returncode == (0 if seen else 1), result
    assert calls[0][1]["value"]["check_only"] is True and len(calls) == sent
    if seen:
        assert calls[1][1]["value"] == {"provider": "local", "harness": "dsh", "model": "next", "url_index": 0, "seen": seen}
        assert json.loads(result.stdout)["result"] == "restarted"
    else:
        assert json.loads(result.stdout)["error"] == "busy"


@pytest.mark.parametrize("codes, words", [([], ""), (["reservations"], ""), (["no_approval"], "No approval prompts\n"),
                                          (["no_approval", "no_sandbox"], "No approval prompts · No sandbox\n")])
@pytest.mark.parametrize("look_only", [True, False])
def test_the_command_says_once_in_words_what_is_looser(codes, words, look_only):
    changes = [{"code": code} for code in codes]
    answers = [{"ok": True, "seen": "a" * 32, "changes": changes}, {"ok": True, "result": "restarted", "changes": changes}]
    _, result = the_command(answers[:1], "--check-only") if look_only else the_command(answers)
    assert result.returncode == 0 and result.stderr == words and json.loads(result.stdout)["changes"] == changes


def test_the_command_asks_the_cockpit():
    seen, result = the_command([{"ok": True}], "--check-only")
    assert result.returncode == 0, result
    assert seen == [("/telemetry/session-action", {"session": NAME, "action": "switch", "api": 60, "expected": {}, "value": {
        "provider": "local", "harness": "dsh", "model": "next", "url_index": 0, "check_only": True}})]


def the_command(answers, *options):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import threading
    seen = []

    class Cockpit(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(answers[len(seen) - 1]).encode())

        def log_message(self, *_a):
            pass
    with HTTPServer(("127.0.0.1", 0), Cockpit) as cockpit:
        cockpit.timeout = 10
        threading.Thread(target=lambda: [cockpit.handle_request() for _ in answers]).start()
        result = subprocess.run([sys.executable, str(Path(server.__file__).resolve().parents[1] / "bin/agentstack-resume"), NAME,
                                 "--provider", "local", "--harness", "dsh", "--model", "next", "--url-index", "0", *options],
                                text=True, capture_output=True, timeout=30,
                                env={**os.environ, "AGENTSTACK_COCKPIT_PORT": str(cockpit.server_port)})
    return seen, result


class _BusyPane(ExitPane):
    """A CLI on a busy PC. It shows the pasted text late, cannot be read for a while, or takes Enter late or never.
    One tmux command can also run out of time, although tmux still does it."""
    def __init__(self, submission, clock, *, shows=0, unreadable=0, takes=0, stuck=None, asked=None, **options):
        super().__init__(submission, **options)
        self.stuck, self.asked = stuck, asked
        self.clock, self.shows, self.unreadable, self.takes, self.typed, self.pressed = clock, shows, unreadable, takes, None, None

    def render(self):
        taken = self.pressed is not None and self.clock.now >= self.pressed + self.takes
        self.input = self.loaded if self.typed is not None and self.clock.now >= self.typed + self.shows and not taken else ""
        return super().render()

    def command(self, args, **kwargs):
        if args[0] in ("list-sessions", "has-session"):  # Whether the agent is still open, asked again after the message.
            if self.typed is None or self.asked is None:
                return subprocess.CompletedProcess(args, 0, f"{NAME}\n", "")
            if isinstance(self.asked, Exception):
                raise self.asked
            return self.asked
        reads = {"look after paste": self.typed, "look after Enter": self.pressed}.get(self.stuck)
        if args[0] == self.stuck or reads is not None and args[0] == "display-message":
            self.stuck = None
            self.command(args, **kwargs)
            self.clock.now += 10
            raise subprocess.TimeoutExpired(args, 10)
        self.clock.now += .02
        if args[0] not in ("paste-buffer", "send-keys"):
            blind = self.pressed is not None and self.clock.now < self.pressed + self.unreadable and args[0] == "display-message"
            return subprocess.CompletedProcess(args, 1, "", "") if blind else super().command(args, **kwargs)
        self.mutations.append(args[0])
        self.generation += 1
        if args[0] == "paste-buffer":
            self.typed = self.clock.now
        elif args[-1] in ("C-m", "Tab"):
            self.pressed = self.clock.now
        return subprocess.CompletedProcess(args, 0, "", "")


@pytest.mark.parametrize("closed, editor", [*zip(PROGRAMS, ("claude", "codex", "agy", "dsh", "hermes"))], indirect=["closed"])
@pytest.mark.parametrize("busy, arrived", [
    ({}, True), ({"shows": 6}, True), ({"unreadable": 2}, True), ({"takes": 12}, True), ({"takes": 1e9}, False),
    ({"stuck": "look after paste", "shows": 14}, True), ({"stuck": "look after Enter"}, True),
    ({"stuck": "paste-buffer", "shows": 14}, False), ({"stuck": "send-keys"}, False),
    ({"takes": 1e9, "asked": subprocess.TimeoutExpired("tmux", 5)}, False),
    ({"takes": 1e9, "asked": RuntimeError("TMUX_TARGET_UNAVAILABLE")}, False),
    ({"takes": 1e9, "asked": subprocess.CompletedProcess("tmux", 1, "", "error connecting (try again)")}, False),
    ({"shows": 1e9, "asked": subprocess.CompletedProcess("tmux", 0, "AnotherAgent\n", "")}, None)])
def test_a_message_that_a_busy_pc_takes_late_has_arrived(closed, monkeypatch, editor, busy, arrived):
    """The person is told it may be lost only when it never arrived, and it is typed and sent once either way.
    An agent that closed under the message did not open on this model, which is said instead. No answer from tmux is not closed."""
    clock = SimpleNamespace(now=1000.0, time=time.time)
    clock.monotonic, clock.sleep = lambda: clock.now, lambda seconds: setattr(clock, "now", clock.now + seconds)
    api = server._runtime_tmux_api()
    submission = api["module_api"]("pane_submission")
    inner = submission["submit"].__globals__
    monkeypatch.setitem(inner, "time", clock)
    monkeypatch.setitem(inner, "try_lock", lambda _path: os.open(os.devnull, os.O_RDONLY))
    monkeypatch.setattr(server, "time", clock)
    pane = _BusyPane(submission, clock, editor=editor, pane_command="node" if editor == "dsh" else None, **busy)
    monkeypatch.setattr(server, "_agent_program", lambda _name: closed.program)
    monkeypatch.setattr(server, "_tmux", lambda _args: "%41\n")
    monkeypatch.setattr(server, "_tmux_run", lambda args, **options: args[0] == "set-option" or pane.command(args, **options))
    monkeypatch.setattr(server, "_child_session_live", lambda name, boot: child_resume.child_session_live(
        closed.runtime, name, boot=boot, tmux_run=server._tmux_run))
    if arrived is None:
        with pytest.raises(RuntimeError, match="closed again"):
            server._say(NAME, "please go on")
        return
    assert server._say(NAME, "please go on") is arrived
    assert pane.mutations == ["paste-buffer", "send-keys"][:1 if busy.get("stuck") == "paste-buffer" else 2]
    assert clock.now - 1000 < 35  # A phone's request to another PC ends at 100 seconds.


@pytest.mark.parametrize("opens", (True, False))
def test_the_agent_stays_in_the_live_list_only_during_its_switch(closed, monkeypatch, opens):
    def rows():
        answer = object.__new__(server._AgentsAnswer)
        answer.payload = {"agents": [dict(name=name, category="retired", running=False, retired=True) for name in (NAME, "OtherAgent")]}
        return answer._view("live")

    monkeypatch.setattr(server, "_SWITCHING", {})  # Other tests here switch the same name.
    seen, spawn = [], server.do_spawn
    monkeypatch.setattr(server, "do_spawn", lambda body: seen.append(rows()) or spawn(body))
    assert closed.switch(check_only=True)["ok"] is True
    checked = len(seen)
    assert all(view["agents"] == [] for view in seen)  # A look closes nothing.
    if not opens:
        closed.answer = {"ok": False, "error": "It did not start"}
    assert closed.switch()["ok"] is opens
    view = seen[-1]
    assert len(seen) > checked
    # Not observed, so no screen offers to exit, restart or switch it, and none calls it finished.
    assert view["agents"] == [dict(name=NAME, category="agent", running=None, retired=False, switching=True)]
    assert view["retired"] == ["OtherAgent"]
    # An agent that opened stays until it is seen running, for ten seconds at most. One that did not open is gone at once.
    assert rows()["agents"] == (view["agents"] if opens else [])
    running = dict(name=NAME, category="agent", running=True)
    assert server._switching_row(running) is running
    now = time.monotonic()
    monkeypatch.setattr(server.time, "monotonic", lambda: now + 11)
    assert rows()["agents"] == []
    with server._kept_in_roster(NAME):  # One that never ends does not keep the row for ever.
        assert len(rows()["agents"]) == 1
        monkeypatch.setattr(server.time, "monotonic", lambda: now + 312)
        assert rows()["agents"] == []
