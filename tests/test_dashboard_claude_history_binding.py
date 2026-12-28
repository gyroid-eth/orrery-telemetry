"""Claude history is exported only from a verified self-registration receipt."""
from __future__ import annotations

from datetime import datetime
import json
import os
import py_compile
from pathlib import Path
import shlex
import sqlite3
import subprocess
import time

import pytest

from dashboard import server
from hooks import child_resume, claude_chrome_policy
from test_dashboard_history_binding_route import http  # noqa: F401 (fixture)
from test_legacy_default_tmux_compatibility import native_default  # noqa: F401 (fixture)

AGENT = "ExactClaude"
SID = "125687ab-1111-4222-8333-123456789abc"
OTHER_SID = "125687ab-1111-4222-8333-123456789def"
RECEIPT_TS = "2026-11-04T15:00:00"


@pytest.fixture
def binding(tmp_path, monkeypatch):
    project = str(tmp_path / "workspace")
    db = tmp_path / "fixture.sqlite3"
    with sqlite3.connect(db) as con:
        con.executescript("""
            CREATE TABLE projects (id INTEGER PRIMARY KEY, human_key TEXT);
            CREATE TABLE agents (id INTEGER PRIMARY KEY, project_id INTEGER,
                name TEXT, program TEXT, model TEXT, task_description TEXT,
                inception_ts TEXT, last_active_ts TEXT, retired_at TEXT);
        """)
        con.executemany("INSERT INTO projects VALUES (?, ?)", [(1, project), (2, project + "-other")])
        con.executemany("INSERT INTO agents VALUES (?, ?, ?, ?, '', '', ?, ?, NULL)", [
            (42, 1, AGENT, "claude-code", "2026-11-04 00:00:00", "2026-11-04 00:00:00"),
            # An unscoped name lookup would select the other project's row.
            (99, 2, AGENT, "claude-code", "2026-11-04 01:00:00", "2026-11-04 01:00:00"),
        ])
    indices = tmp_path / "runtime" / "session_index"
    indices.mkdir(parents=True)
    projects = tmp_path / "claude" / "projects"
    directory = projects / "-workspace"
    directory.mkdir(parents=True)
    transcript = directory / f"{SID}.jsonl"
    transcript.write_text(json.dumps({"type": "user", "sessionId": SID, "cwd": str(tmp_path),
                                      "message": {"role": "user", "content": "fixture"}}) + "\n")
    record = {"schema_version": 2, "binding_kind": "self", "agent_id": 42,
              "agent_name": AGENT, "registered_by": AGENT, "project_key": project,
              "session_id": SID, "transcript_path": str(transcript), "cwd": project,
              "ts": RECEIPT_TS}
    path = indices / "42.json"
    path.write_text(json.dumps(record))
    monkeypatch.setattr(server, "DB_PATH", str(db))
    monkeypatch.setattr(server, "PROJECT_KEY", project)
    monkeypatch.setattr(server, "VAULT", "")
    monkeypatch.setattr(server, "SESSION_INDEX_DIR", str(indices))
    monkeypatch.setattr(server, "CLAUDE_PROJECTS", str(projects))

    def forbidden(*args, **kwargs):
        raise AssertionError("verified binding entered a heuristic or another provider")

    resolvers = {name: getattr(server, name) for name in ("_transcript_path", "_indexed_transcript")}
    for name in (*resolvers, "_scan_selfref", "_codex_transcript_path"):
        monkeypatch.setattr(server, name, forbidden)
    return {"record": record, "path": path, "transcript": transcript, "db": db,
            "indices": indices, "directory": directory, "resolvers": resolvers}


def rewrite(binding, **changes):
    binding["record"].update(changes)
    binding["path"].write_text(json.dumps(binding["record"]))


def assert_unbound(reason):
    result = server._claude_history_binding(AGENT)
    assert result["history_binding"] == "unbound"
    assert result["history_binding_reason_code"] == reason
    assert result["history_binding_reason"]
    assert result["transcript_path"] is None


def test_bound_exact_receipt_ignores_other_session_in_same_cwd(binding):
    other = binding["directory"] / f"{OTHER_SID}.jsonl"
    other.write_text(json.dumps({"type": "user", "sessionId": OTHER_SID}) + "\n")
    result = server._claude_history_binding(AGENT)
    assert result == {"history_binding": "bound", "history_binding_reason": "",
                      "history_binding_reason_code": "bound",
                      "transcript_path": str(binding["transcript"]),
                      "history_session_id": SID, "history_receipt_ts": RECEIPT_TS}


def test_missing_receipt_does_not_guess(binding):
    binding["path"].unlink()
    assert_unbound("binding_missing")


@pytest.mark.parametrize("changes", [
    {"schema_version": 1}, {"binding_kind": "delegated"}, {"agent_id": 99},
    {"agent_id": True}, {"agent_name": "ParentClaude"}, {"registered_by": "ParentClaude"},
    {"project_key": "/another-project"}, {"provider": "codex"}, {"program": "codex-cli"},
    {"session_id": ""}, {"session_id": "../escape"},
])
def test_unproven_receipt_is_unbound(binding, changes):
    rewrite(binding, **changes)
    assert_unbound("invalid_binding")


@pytest.mark.parametrize("raw", ["[]", "null", "{", "0"])
def test_malformed_receipt_is_unbound(binding, raw):
    binding["path"].write_text(raw)
    assert_unbound("invalid_binding")


def test_filename_session_id_mismatch(binding):
    rewrite(binding, session_id=OTHER_SID)
    assert_unbound("id_mismatch")


def test_transcript_metadata_session_id_mismatch(binding):
    binding["transcript"].write_text(json.dumps({"type": "user", "sessionId": OTHER_SID}) + "\n")
    assert_unbound("id_mismatch")


@pytest.mark.parametrize("raw", ["{}\n", "", "{bad}\n", json.dumps({"type": "user", "sessionId": SID})])
def test_absent_or_incomplete_native_metadata_is_unbound(binding, raw):
    binding["transcript"].write_text(raw)
    assert_unbound("id_mismatch")


def test_metadata_without_session_id_may_precede_native_record(binding):
    original = binding["transcript"].read_text()
    binding["transcript"].write_text('{"type":"file-history-snapshot"}\n' + original)
    assert server._claude_history_binding(AGENT)["history_binding"] == "bound"


def test_missing_file_is_unbound(binding):
    binding["transcript"].unlink()
    assert_unbound("no_transcript")


def test_transcript_outside_claude_projects_is_unbound(binding, tmp_path):
    other = tmp_path / f"{SID}.jsonl"
    other.write_text(binding["transcript"].read_text())
    rewrite(binding, transcript_path=str(other))
    assert_unbound("no_transcript")


@pytest.mark.parametrize("path", ["relative.jsonl", "/invalid\x00/file.jsonl", "/invalid\ud800/file.jsonl"])
def test_invalid_transcript_path_is_unbound(binding, path):
    rewrite(binding, transcript_path=path)
    assert_unbound("no_transcript")


def test_symlinked_transcript_is_unbound(binding):
    other = binding["directory"] / "target.jsonl"
    binding["transcript"].rename(other)
    binding["transcript"].symlink_to(other)
    assert_unbound("no_transcript")


def test_symlinked_receipt_is_unbound(binding):
    other = binding["indices"] / "copy.json"
    binding["path"].rename(other)
    binding["path"].symlink_to(other)
    assert_unbound("invalid_binding")


def test_two_self_receipts_cannot_claim_one_conversation(binding):
    other = {**binding["record"], "agent_id": 77, "agent_name": "OtherClaude",
             "registered_by": "OtherClaude"}
    (binding["indices"] / "77.json").write_text(json.dumps(other))
    assert_unbound("ambiguous_binding")


def test_resume_with_changed_session_id_replaces_old_binding_without_cache(binding):
    assert server._claude_history_binding(AGENT)["transcript_path"] == str(binding["transcript"])
    new = binding["directory"] / f"{OTHER_SID}.jsonl"
    new.write_text(json.dumps({"type": "user", "sessionId": OTHER_SID}) + "\n")
    rewrite(binding, session_id=OTHER_SID, transcript_path=str(new))
    assert server._claude_history_binding(AGENT)["transcript_path"] == str(new)
    # A failed new receipt must not expose a cached old transcript.
    rewrite(binding, transcript_path="")
    assert_unbound("no_transcript")


def test_retirement_keeps_the_exact_archival_binding(binding):
    with sqlite3.connect(binding["db"]) as con:
        con.execute("UPDATE agents SET retired_at='2026-11-04 01:30:00' WHERE id=42")
    assert server._claude_history_binding(AGENT)["history_binding"] == "bound"


def test_registration_provider_change_revokes_binding(binding):
    with sqlite3.connect(binding["db"]) as con:
        con.execute("UPDATE agents SET program='codex-cli' WHERE id=42")
    assert_unbound("invalid_binding")


@pytest.mark.parametrize("created_delta,expected", [(-1, "bound"), (0, "bound"), (1, "stale")])
def test_receipt_older_than_current_tmux_session_is_stale(binding, created_delta, expected):
    created = datetime.fromisoformat(RECEIPT_TS).timestamp() + created_delta
    result = server._claude_history_binding(AGENT, session_created=created)
    assert result["history_binding"] == expected
    assert result["history_session_id"] == SID
    assert result["history_receipt_ts"] == RECEIPT_TS
    if expected == "stale":
        assert result["transcript_path"] is None
        assert result["history_binding_reason_code"] == "receipt_predates_session"


def test_conversation_resume_binds_reader_to_the_launched_tmux_session(binding, http, native_default, monkeypatch, tmp_path):
    tmux, socket, _, _ = native_default
    wrapper = tmp_path / "tmux"
    wrapper.write_text(f"#!/bin/sh\nexec {shlex.quote(tmux)} -f /dev/null \"$@\"\n")
    wrapper.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("AGENTSTACK_CHILD_RESUME_HELPER", str(Path(server.HOOKS_DIR) / "child_resume.py"))
    runtime = binding["indices"].parent
    monkeypatch.setattr(server, "RUNTIME_DIR", str(runtime))
    tombstone = runtime / "child-resume-tombstones" / "42.json"
    tombstone.parent.mkdir()
    tombstone.write_text(json.dumps({"agent_id": 42, "agent_name": AGENT,
                                    "project_key": binding["record"]["project_key"],
                                    "reason": "retention_expired"}))
    tombstone.chmod(0o600)
    monkeypatch.setattr(server, "_login_shell", lambda: "/bin/bash")
    for name, resolver in binding["resolvers"].items():
        monkeypatch.setattr(server, name, resolver)
    monkeypatch.setattr(server, "_mcp_call", lambda *_a, **_kw: pytest.fail("Mail called during conversation resume"))
    with sqlite3.connect(binding["db"]) as con:
        con.execute("UPDATE agents SET retired_at='2026-11-04 01:30:00'")
        con.execute("DELETE FROM agents WHERE id=99")
    assert server._mail_agent_for(AGENT) is None
    original = binding["path"].read_bytes()
    cli = tmp_path / "fixture-claude"
    argv = tmp_path / "argv"
    cli.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$@\" > {shlex.quote(str(argv))}\n"
                   "printf '\\033]2;* Fixture\\007'\nexec /bin/sleep 30\n")
    cli.chmod(0o700)
    monkeypatch.setattr(server, "ABS_CLAUDE", str(cli))

    def command(*args):
        return subprocess.run([tmux, "-S", str(socket), *args], capture_output=True, text=True, timeout=8)

    def wait_for_claude():
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            state = server.tmux_state().get(AGENT, {})
            if state.get("title") == "* Fixture":
                return state
            time.sleep(0.02)
        pytest.fail("fixture Claude did not start")

    def read_binding():
        status, body = http(f"/api/agents/{AGENT}/history-binding")
        assert status == 200, body
        return json.loads(body)["agent"]

    result = server.do_resume(AGENT, open_terminal=False)
    assert result["ok"] and result["resume_mode"] == "conversation_only", result
    assert result["mail_reason"] == "retention_expired"
    state = wait_for_claude()
    assert argv.read_text().splitlines()[:2] == ["--resume", SID]
    assert state["mail_disabled"] == "1"
    assert server._claude_history_binding(AGENT, session_created=state["created"])["history_binding"] == "stale"
    row = read_binding()
    assert row["program"] == "claude-code" and row["running"]
    assert row["history_binding"] == "bound" and row["history_session_id"] == SID
    assert '"content": "fixture"' in Path(row["transcript_path"]).read_text()
    assert binding["path"].read_bytes() == original

    # Keep the server alive while replacing the same-named tmux session.
    assert command("new-session", "-d", "-s", "FixtureKeep", "/bin/sleep 30").returncode == 0
    assert command("kill-session", "-t", state["session_id"]).returncode == 0
    assert command("new-session", "-d", "-s", AGENT, "-e", "AGENTSTACK_MAIL_DISABLED=1", str(cli)).returncode == 0
    replacement = wait_for_claude()
    assert replacement["session_id"] != state["session_id"]
    copied = command("set-option", "-t", replacement["session_id"],
                     server.claude_history.CONVERSATION_RESUME_OPTION, state["claude_conversation_receipt"])
    assert copied.returncode == 0, copied.stderr
    row = read_binding()
    assert row["history_binding"] == "stale" and row["transcript_path"] is None


@pytest.mark.parametrize("changed", ["agent", "native_session"])
def test_conversation_resume_receipt_does_not_refresh_another_binding(binding, changed):
    project = binding["record"]["project_key"]
    registration = server._claude_registration(AGENT)
    created = int(datetime.fromisoformat(RECEIPT_TS).timestamp()) + 1
    receipt = server.claude_history.conversation_resume_receipt(
        registration, SID, str(binding["transcript"]), tmux_id="$1", created=created, tmux_pid=123)
    name = AGENT
    if changed == "agent":
        name = "OtherFixtureClaude"
        with sqlite3.connect(binding["db"]) as con:
            con.execute("UPDATE agents SET id=77, name=? WHERE id=42", (name,))
        rewrite(binding, agent_id=77, agent_name=name, registered_by=name)
        binding["path"].rename(binding["indices"] / "77.json")
    else:
        transcript = binding["directory"] / f"{OTHER_SID}.jsonl"
        transcript.write_text(json.dumps({"type": "user", "sessionId": OTHER_SID}) + "\n")
        rewrite(binding, session_id=OTHER_SID, transcript_path=str(transcript))
    assert server._claude_registration(name)["project_key"] == project
    result = server._claude_history_binding(name, session_created=created, conversation_resume=("$1", 123, receipt))
    assert result["history_binding"] == "stale" and result["transcript_path"] is None


@pytest.mark.parametrize("timestamp", [None, "", "not-a-date", {}, 123])
def test_unavailable_receipt_time_is_null_and_not_invented(binding, timestamp):
    rewrite(binding, ts=timestamp)
    result = server._claude_history_binding(AGENT, session_created=1234567890)
    assert result["history_binding"] == "bound"
    assert result["history_receipt_ts"] is None


def test_receipt_replaced_during_verification_does_not_publish_old_path(binding, monkeypatch):
    def replace_receipt(*args):
        rewrite(binding, session_id=OTHER_SID)
        return True
    monkeypatch.setattr(server.claude_history, "_claude_transcript_matches", replace_receipt)
    assert_unbound("invalid_binding")


@pytest.mark.parametrize("raw", [
    json.dumps({"type": "user", "message": {"content": SID}}) + "\n",
    json.dumps({"type": "summary", "sessionId": SID}) + "\n",
    json.dumps({"type": [], "sessionId": SID}) + "\n",
    '{"type":"user","sessionId":"' + SID + '","text":"' + 'x' * 262144 + '"}\n',
], ids=["text-only", "summary", "invalid-type", "oversized"])
def test_text_or_non_native_records_and_oversized_prefix_do_not_prove_identity(binding, raw):
    binding["transcript"].write_text(raw)
    assert_unbound("id_mismatch")


@pytest.mark.parametrize("surface", ["retired", "live", "stale"])
def test_build_agents_exports_binding_for_claude(binding, monkeypatch, surface):
    with sqlite3.connect(binding["db"]) as con:
        con.execute("UPDATE agents SET retired_at='2026-11-04 01:30:00' WHERE id=42")
    sessions = {} if surface == "retired" else {AGENT: {
        "title": "", "activity": 123, "cmd": "claude", "attached": False,
        "created": datetime.fromisoformat(RECEIPT_TS).timestamp() + (1 if surface == "stale" else -1),
    }}
    for name, value in (("tmux_state", sessions), ("agentmail_state", ({}, {})),
                        ("_codex_app_runtimes", {}), ("_deliverables_index", {}),
                        ("_persistent_profiles", {}), ("_name_substitutions", {})):
        monkeypatch.setattr(server, name, lambda value=value: value)
    monkeypatch.setattr(server, "_tmux_row_state", lambda *a: ("claude-code", "agent", True, None))
    monkeypatch.setattr(server, "_agent_runtime", lambda *a: {})
    monkeypatch.setattr(server, "_provider_stall_view", lambda *a: None)
    # A supported terminal reaches the resume forecast on Linux too.
    monkeypatch.setattr(server, "_resume_opens_terminal", lambda: True)
    monkeypatch.setattr(server, "_terminal_adapter", lambda: "terminal")
    monkeypatch.setattr(server, "_TPATH_OWNER", {})

    def resume_capability(name, program, *, category, fresh_inputs=None):
        if surface == "retired":
            assert fresh_inputs["read_claude_path"](name) == (True, str(binding["transcript"]), None)
        return "not_required"

    monkeypatch.setattr(server, "_resume_capability_for_row", resume_capability)
    monkeypatch.setattr(server, "_retired_names", lambda *a: {AGENT})
    monkeypatch.setattr(server, "_has_retired_at", lambda: True)
    monkeypatch.setattr(server, "_claude_row_mail_fields", lambda *a, **kw: {})
    rows = server.build_agents(history_days=None)
    assert len(rows) == 1
    assert rows[0]["category"] == ("retired" if surface == "retired" else "agent")
    assert rows[0]["history_binding"] == ("stale" if surface == "stale" else "bound")
    assert rows[0]["history_session_id"] == SID
    assert rows[0]["history_receipt_ts"] == RECEIPT_TS
    assert rows[0]["transcript_path"] == (None if surface == "stale" else str(binding["transcript"]))
    if surface == "retired":
        owner, _score, exact = server._TPATH_OWNER[str(binding["transcript"])]
        assert owner == AGENT and exact


@pytest.mark.parametrize(("owner", "helper_name", "accessor"), [
    (claude_chrome_policy, "child_tools.py", "_child_tools"),
    (child_resume, "native_connections.py", "_native_connection_rules"),
])
def test_policy_loader_reuses_rules_and_reloads_replaced_source(tmp_path, monkeypatch, owner, helper_name, accessor):
    monkeypatch.setattr(owner, "__file__", str(tmp_path / Path(owner.__file__).name))
    load = getattr(owner, accessor)
    helper = tmp_path / helper_name
    helper.write_text('VALUE = "before"\n')
    py_compile.compile(str(helper), doraise=True)
    original = load()
    assert original.VALUE == "before"
    assert load() is original

    previous = helper.stat()
    replacement = tmp_path / "replacement.py"
    replacement.write_text('VALUE = "after!"\n')
    os.utime(replacement, ns=(previous.st_atime_ns, previous.st_mtime_ns))
    replacement.replace(helper)
    assert helper.stat().st_size == previous.st_size
    assert helper.stat().st_mtime_ns == previous.st_mtime_ns
    assert load().VALUE == "after!"


def test_roster_reuses_companion_file_verdict_until_it_changes(tmp_path, monkeypatch):
    directory = tmp_path / "child-agents"
    directory.mkdir()
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(server, "_batched_registrations", lambda: None)
    project = str(tmp_path)
    path = directory / "Fixture.tools.json"
    path.write_text('{"tools": {}}')
    path.chmod(0o600)
    read = server._read_card_mapping
    calls = []

    def counted(target):
        calls.append(target)
        return read(target)

    monkeypatch.setattr(server, "_read_card_mapping", counted)
    stats = []
    version = server.file_version

    def track(target):
        stats.append(Path(target))
        return version(target)

    monkeypatch.setattr(server, "file_version", track)
    assert list(server._unregistered_legacy_children(project, set())) == []
    assert stats == [path, path]  # initial observation and post-read check
    stats.clear()
    assert list(server._unregistered_legacy_children(project, set())) == []
    assert stats == [path]
    assert calls == [path]

    previous = path.stat()
    replacement = path.with_suffix(".new")
    replacement.write_text(json.dumps({"agent_name": "Fixture.tools", "project_key": project}))
    replacement.chmod(0o600)
    os.utime(replacement, ns=(previous.st_atime_ns, previous.st_mtime_ns))
    replacement.replace(path)
    assert list(server._unregistered_legacy_children(project, set())) == [
        ("Fixture.tools", int(previous.st_mtime))]


def test_finished_card_and_resume_share_permission_snapshot_and_recheck(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))
    row = {"name": "Fixture", "program": "claude-code", "history_binding": "bound",
           "history_session_id": "session-id", "transcript_path": str(tmp_path / "session-id.jsonl")}
    stopped = server._FinishedRosterRow(row, {"agent_id": 1}, (), (), str(tmp_path / "child-agents"))
    token = Path(stopped.token)
    token.touch(mode=0o600)
    file_version = server.file_version
    reads = []

    def counted(path, **kwargs):
        if path == stopped.token:
            reads.append(path)
        return file_version(path, **kwargs)

    monkeypatch.setattr(server, "file_version", counted)
    card = stopped.version_reader(stopped.card_version)
    resume = stopped.version_reader(stopped.resume_version, None, None)
    original_card, original_resume = card(), resume()
    assert reads == [str(token)]

    token.unlink()
    assert card() != original_card
    assert resume() != original_resume
    assert reads == [str(token)] * 3
