"""Continue an agent under the same name on another provider."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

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
    monkeypatch.setattr(server, "_native_resume_material", lambda *_a, **_k: (None, None, {}))
    monkeypatch.setattr(child_resume, "native_approval", lambda _document: "workspace-write")
    monkeypatch.setattr(server, "_codex_child_launch_flags", lambda *, standalone: "" if standalone else "--ask-for-approval never")
    monkeypatch.setattr(server, "_spawn_catalog_providers", lambda: [{"id": "local", "models": [
        {"id": "next", "url_key": "a" * 64, "context": 64_000}]}])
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
    return world


@pytest.mark.parametrize("target", TARGETS)
def test_every_harness_continues_on_every_other_with_its_own_identity(closed, target):
    result = closed.switch(target)
    assert result["ok"], result
    launch, = closed.spawned
    assert launch["switch"] == server._Switch(TOKEN) and launch["name"] == NAME and launch["parent"] == "ParentAgent"
    assert launch["dir"] == "/work/folder" and launch["tools"] == {"mcp": ["fixture"]} and launch["worktree"] is False
    assert closed.mail == [False] and closed.resumed == []
    kept, = server.past_conversations(NAME)
    assert kept["transcript_path"] == str(closed.transcript) and kept["program"] == closed.program
    folder = closed.runtime / "child-agents" / f"{NAME}.past"
    assert [path.name for path in folder.rglob("*") if path.is_file()] == ["conversation.json"]  # No copy of a credential.
    assert {path.stat().st_mode & 0o777 for path in (folder, *folder.iterdir())} == {0o700}


def test_a_failed_start_puts_everything_back(closed):
    closed.answer = {"ok": False, "error": "fixture failure; child registration 'x' remains because of a fixture"}
    result = closed.switch()
    assert not result["ok"] and result["error"] == f"fixture failure. {NAME} is back on its earlier conversation"
    assert {path: path.read_bytes() for path in closed.runtime.rglob("*.json")} == closed.records
    assert closed.mail == [False, (closed.program, "old-model", TOKEN), True] and closed.resumed == [NAME]
    assert server.past_conversations(NAME) == [] and closed.transcript.read_text() == "the earlier conversation\n"


def test_looking_first_names_what_changes_and_starts_nothing(closed):
    looser = closed.program != "codex-cli"  # A child of Codex never asks; the others do.
    result = closed.switch(check_only=True)
    assert result == {"ok": True, "past": [], "window": 200_000, "changes": [
        {"code": "reservations", "count": 1}, *([{"code": "no_approval"}] if looser else [])]}
    assert closed.switch("dsh", check_only=True)["changes"] == [{"code": "reservations", "count": 1}]
    assert closed.switch("dsh", check_only=True)["window"] == 64_000
    assert closed.spawned == closed.mail == [] and {path: path.read_bytes() for path in closed.runtime.rglob("*.json")} == closed.records


def test_mail_that_arrived_while_it_was_closed_is_mentioned(closed):
    with server._db() as db:
        db.executemany("INSERT INTO messages VALUES(?, ?)", [(1, "2026-12-24 00:59:00.000000"), (2, "2026-12-24 01:00:03.000000")])
        db.executemany("INSERT INTO message_recipients VALUES(?, 73, NULL)", [(1,), (2,)])
    closed.switch()
    assert "1 Mail message(s) arrived while you were closed" in closed.spawned[0]["task"]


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
        assert after == closed.records and closed.mail[-2:] == [(closed.program, "old-model", TOKEN), True]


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


def test_the_command_asks_the_cockpit():
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import threading
    seen = []

    class Cockpit(BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"ok": true}')

        def log_message(self, *_a):
            pass
    with HTTPServer(("127.0.0.1", 0), Cockpit) as cockpit:
        threading.Thread(target=cockpit.handle_request).start()
        result = subprocess.run([sys.executable, str(Path(server.__file__).resolve().parents[1] / "bin/agentstack-resume"), NAME,
                                 "--provider", "local", "--harness", "dsh", "--model", "next", "--url-index", "0", "--check-only"],
                                text=True, capture_output=True, timeout=30,
                                env={**os.environ, "AGENTSTACK_COCKPIT_PORT": str(cockpit.server_port)})
    assert result.returncode == 0, result
    assert seen == [("/telemetry/session-action", {"session": NAME, "action": "switch", "api": 60, "expected": {}, "value": {
        "provider": "local", "harness": "dsh", "model": "next", "url_index": 0, "check_only": True}})]
