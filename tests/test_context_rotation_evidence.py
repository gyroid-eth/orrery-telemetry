"""Versioned opt-in roster evidence with synthetic processes, transcripts, and Mail."""

from contextlib import contextmanager
from datetime import datetime, timezone
from email.message import Message
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import time
from types import SimpleNamespace

import pytest

from dashboard import context_observation, context_rotation_evidence as rotation, server


pytestmark = pytest.mark.skipif(os.name == "nt", reason="Owner-only checkpoint files require POSIX modes")
AGENT_ID = 17
INSTANCE = "fixture-instance"
PROJECT = "fixture-project"
CHILD, PARENT = "FixtureChild", "FixtureParent"
GENERATION = "a" * 64
SESSION = "abcdef12-abcd-1234-abcd-123456789abc"
NOW = 1600000000


def fixture_active_panes(names):
    return {name: {"pane_id": "%1", "pane_pid": 82} for name in names}


def fixture_launch_revisions(rows):
    panes = fixture_active_panes(row["name"] for row in rows)
    return {row["name"]: (row["session_action_revision"], panes[row["name"]]) for row in rows}


@pytest.fixture
def stable_launches(monkeypatch):
    monkeypatch.setattr(server, "_rotation_launch_revisions", fixture_launch_revisions)
    monkeypatch.setattr(server, "_rotation_active_panes", fixture_active_panes)


def saved_config(runtime):
    return rotation.Evidence(runtime, open_mail=server._db, read_private=server._card_private_mapping,
                             read_claude=context_observation.claude_context, read_launches=fixture_launch_revisions,
                             read_panes=fixture_active_panes, clock=lambda: NOW)


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    runtime = tmp_path / "runtime"
    runtime.mkdir(mode=0o700)
    monkeypatch.setattr(server, "RUNTIME_DIR", str(runtime))
    monkeypatch.setattr(server, "DB_PATH", str(tmp_path / "mail.sqlite3"))
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", None)
    monkeypatch.setattr(server, "PROJECT_KEY", PROJECT)
    with sqlite3.connect(server.DB_PATH) as db:
        db.executescript("""
            CREATE TABLE mail_instances (id INTEGER PRIMARY KEY, instance_id TEXT);
            CREATE TABLE projects (id INTEGER PRIMARY KEY, human_key TEXT UNIQUE);
            CREATE TABLE agents (id INTEGER PRIMARY KEY, project_id INTEGER, name TEXT, retired_at);
            CREATE TABLE file_reservations
              (id INTEGER PRIMARY KEY, agent_id INTEGER, project_id INTEGER, path_pattern TEXT, expires_ts, released_ts);
        """)
        db.execute("INSERT INTO mail_instances VALUES (1, ?)", (INSTANCE,))
        db.execute("INSERT INTO projects VALUES (1, ?)", (PROJECT,))
        db.executemany("INSERT INTO agents VALUES (?, 1, ?, NULL)", [(AGENT_ID, CHILD), (3, PARENT)])
        reservation = str(tmp_path / "review.md")
        rows = [(1, 17, 1, reservation, (NOW + 100) * 1_000_000, None),
                (2, 3, 1, str(tmp_path / "other.md"), (NOW + 100) * 1_000_000, None),
                (3, 17, 1, str(tmp_path / "expired.md"), (NOW - 1) * 1_000_000, None),
                (4, 17, 1, str(tmp_path / "released.md"), (NOW + 100) * 1_000_000, NOW),
                (5, 17, 2, str(tmp_path / "foreign.md"), (NOW + 100) * 1_000_000, None)]
        db.executemany("INSERT INTO file_reservations VALUES (?, ?, ?, ?, ?, ?)", rows)
    work = tmp_path / "tree"
    work.mkdir()
    transcript = tmp_path / "native.jsonl"
    transcript.touch()
    receipt = rotation.write_checkpoint(runtime, instance=INSTANCE, agent_id=AGENT_ID,
                                        generation=GENERATION, session_id=SESSION, assignment="fixture-task",
                                        transcript=transcript, clock=lambda: NOW - 1)
    row = {
        "name": CHILD, "parent_state": "child", "parent_agent": PARENT, "program": "claude-code",
        "harness_kind": "claude", "running": True, "category": "agent", "surface": "tmux",
        "mail_linked": True, "act_state": "wait", "lifecycle": "unknown", "history_binding": "bound",
        "history_session_id": SESSION, "created": NOW - 400, "session_action_revision": GENERATION,
        "history_receipt_ts": datetime.fromtimestamp(NOW - 399, timezone.utc).isoformat(),
        "cwd": str(work), "transcript_path": str(transcript), "ctx_used": 11,
    }
    record = {"launch_origin": "child", "parent_agent": PARENT, "retired_at": None}
    registration = {"agent_id": AGENT_ID, "project_key": PROJECT, "program": row["program"]}
    return SimpleNamespace(runtime=runtime, transcript=transcript, receipt=receipt, row=row, record=record,
                           registration=registration, reservation=reservation, work=work)


def native_claude(fixture, monkeypatch, at=NOW - 4, *, used=90):
    with monkeypatch.context() as patch:
        patch.setattr(context_observation.time, "time", lambda: at)
        context_observation.observe_claude(fixture.runtime, {
            "session_id": SESSION, "transcript_path": str(fixture.transcript),
            "context_window": {"used_percentage": used, "context_window_size": 200000},
        })


def native_codex(fixture, monkeypatch, at=NOW - 3):
    fixture.row.update(program="codex-cli", harness_kind="codex")
    fixture.transcript.write_text(
        json.dumps({"type": "session_meta", "payload": {"id": SESSION}}) + "\n" +
        json.dumps({"type": "event_msg", "timestamp": datetime.fromtimestamp(at, timezone.utc).isoformat(),
                    "payload": {"type": "token_count", "info": {"model_context_window": 100000,
                                "last_token_usage": {"total_tokens": 91200}}}}) + "\n",
        encoding="utf-8",
    )
    rotation.write_checkpoint(fixture.runtime, instance=INSTANCE, agent_id=AGENT_ID, generation=GENERATION,
                              session_id=SESSION, assignment="fixture-task", transcript=fixture.transcript,
                              clock=lambda: NOW - 1)


def roster_row(fixture, *, section=None, extra_fields=None, parent=PARENT, resident="", descendants=()):
    batch = saved_config(fixture.runtime)
    row = fixture.row | (extra_fields or {})
    kind = row["harness_kind"]
    provenance = {"launch_origin": "child", "expected_at": NOW - 50}
    checkpoint = batch.checkpoint(row, fixture.registration, fixture.record if section is None else section,
                                  parent, resident, kind, provenance)
    native = server._session_context_fields(row, {"created": row["created"]}, fixture.registration, provenance,
                                            include_observed_at=checkpoint is not None)
    if checkpoint is not None:
        batch.record(row, fixture.registration, parent, kind, checkpoint, native)
    row.update(native)
    batch.attach([row, *descendants])
    return batch, row


@pytest.mark.parametrize("provider", ["claude", "codex"])
def test_native_observation_and_full_envelope(fixture, monkeypatch, provider):
    native = native_claude if provider == "claude" else native_codex
    native(fixture, monkeypatch)
    document = json.loads(fixture.receipt.read_bytes())
    document["git"] = {"working_directory": str(fixture.work), "branch": "fixture",
                       "head": "b" * 40, "has_uncommitted_changes": True, "private": "do not project"}
    document["token"] = "do not project"
    fixture.receipt.write_text(json.dumps(document), encoding="utf-8")
    batch, row = roster_row(fixture)
    assert fixture.receipt.stat().st_mode & 0o777 == 0o600
    assert "_context_observed_at" not in row
    assert row["context_rotation_evidence"] == {
        "managed_ephemeral_child": True, "has_children": False,
        "mail_instance_id": INSTANCE, "mail_agent_id": AGENT_ID,
        "assignment_id": "fixture-task", "assignment_state": "unfinished", "generation": GENERATION,
        "checkpoint_safe": True, "checkpoint_at": NOW - 1,
        "context": {"source": rotation.SOURCES[provider], "used_percent": 90,
                    "observed_at": NOW - (4 if provider == "claude" else 3),
                    "session_id": SESSION, "generation": GENERATION},
        "git": {"branch": "fixture", "head": "b" * 40, "has_uncommitted_changes": True},
        "reservation_paths": [fixture.reservation],
    }
    assert batch.current_rows([row], NOW) == [row]


@pytest.mark.parametrize("key, value", [
    ("running", False), ("category", "finished"), ("surface", "codex-app"),
    ("lifecycle", "persistent"), ("parentless", True), ("parent_state", "top"),
    ("retired_but_alive", True), ("act_state", "ask"), ("act_state", "work"), ("act_state", "question"),
    ("reader_phase", "compacting"), ("history_binding", "pending"), ("history_receipt_ts", None),
    ("history_session_id", "different-session"), ("session_action_revision", "d" * 64),
    ("mail_instance_id", "different-instance"), ("mail_agent_id", 18),
])
def test_current_row_must_be_a_bound_safe_child(fixture, monkeypatch, key, value):
    native_claude(fixture, monkeypatch)
    _, row = roster_row(fixture, extra_fields={key: value})
    assert "context_rotation_evidence" not in row


@pytest.mark.parametrize("key, value", [
    ("checkpoint_at", NOW - 16), ("checkpoint_at", NOW + 2), ("checkpoint_safe", False),
    ("assignment_state", "completed"), ("assignment_id", None), ("has_children", True),
    ("mail_instance_id", "wrong-instance"), ("mail_agent_id", 18), ("version", True),
])
def test_bad_checkpoint_is_unknown(fixture, monkeypatch, key, value):
    native_claude(fixture, monkeypatch)
    receipt = json.loads(fixture.receipt.read_bytes())
    receipt[key] = value
    fixture.receipt.write_text(json.dumps(receipt), encoding="utf-8")
    _, row = roster_row(fixture)
    assert "context_rotation_evidence" not in row


def test_external_top_level_resident_and_parent_sessions_are_excluded(fixture, monkeypatch):
    native_claude(fixture, monkeypatch)
    descendant = {"name": "OtherChild", "parent_state": "child", "parent_agent": CHILD, "category": "gone"}
    for options in ({"section": {}}, {"section": fixture.record | {"launch_origin": "standalone"}},
                    {"parent": None}, {"parent": "OtherParent"},
                    {"resident": "resident"}, {"descendants": [descendant]}):
        _, row = roster_row(fixture, **options)
        assert "context_rotation_evidence" not in row


def test_stale_or_absent_native_sample_keeps_the_display_value_only(fixture, monkeypatch):
    _, row = roster_row(fixture)
    assert row["ctx_used"] == 11
    assert "context_rotation_evidence" not in row
    native_claude(fixture, monkeypatch, at=NOW - rotation.CONTEXT_MAX_AGE - 1)
    _, row = roster_row(fixture)
    assert row["ctx_used"] == 90
    assert "context_rotation_evidence" not in row


def test_idle_codex_polls_preserve_the_same_observation_time(fixture, monkeypatch):
    native_codex(fixture, monkeypatch)
    _, first = roster_row(fixture)
    _, second = roster_row(fixture)
    assert first["context_rotation_evidence"]["context"] == second["context_rotation_evidence"]["context"]
    assert second["context_rotation_evidence"]["context"]["observed_at"] == NOW - 3


def test_cached_answer_loses_expired_or_withdrawn_checkpoint(fixture, monkeypatch):
    native_claude(fixture, monkeypatch)
    batch, row = roster_row(fixture)
    assert batch.current_rows([row], NOW) == [row]
    assert batch.current_rows([row], NOW - 16) is None
    fixture.receipt.unlink()
    assert batch.current_rows([row], NOW) is None


@pytest.mark.parametrize("failure", ["permissions", "symlink", "transcript", "owner"])
def test_current_checkpoint_rejects_unverifiable_sources(fixture, monkeypatch, failure):
    native_claude(fixture, monkeypatch)
    if failure == "permissions":
        fixture.receipt.chmod(0o644)
    elif failure == "symlink":
        other = fixture.receipt.with_suffix(".other")
        fixture.receipt.rename(other)
        fixture.receipt.symlink_to(other)
    elif failure == "transcript":
        fixture.transcript.write_text("changed after the receipt", encoding="utf-8")
        native_claude(fixture, monkeypatch)
    else:
        with sqlite3.connect(server.DB_PATH) as db:
            db.execute("UPDATE agents SET retired_at = 1 WHERE id = ?", (AGENT_ID,))
    _, row = roster_row(fixture)
    assert "context_rotation_evidence" not in row


def test_checkpoint_reader_and_writer_reject_a_symlinked_runtime_ancestor(fixture, monkeypatch):
    native_claude(fixture, monkeypatch)
    ancestor = fixture.runtime.parent / "alias"
    ancestor.symlink_to(fixture.runtime.parent, target_is_directory=True)
    alias = ancestor / fixture.runtime.name
    assert alias.is_dir() and not alias.is_symlink()

    reader = saved_config(alias)
    assert reader.checkpoint(fixture.row, fixture.registration, fixture.record,
                             PARENT, "", "claude", {}) is None
    with pytest.raises(ValueError, match="invalid runtime"):
        rotation.write_checkpoint(alias, instance=INSTANCE, agent_id=AGENT_ID, generation=GENERATION,
                                  session_id=SESSION, assignment="fixture-task", transcript=fixture.transcript)


def test_reservations_unknown_when_schema_or_path_is_unavailable(fixture, monkeypatch):
    native_claude(fixture, monkeypatch)
    with sqlite3.connect(server.DB_PATH) as db:
        db.execute("UPDATE file_reservations SET path_pattern = 'relative/**' WHERE id = 1")
    _, row = roster_row(fixture)
    assert "reservation_paths" not in row["context_rotation_evidence"]
    with sqlite3.connect(server.DB_PATH) as db:
        db.execute("DELETE FROM file_reservations")
    _, row = roster_row(fixture)
    assert row["context_rotation_evidence"]["reservation_paths"] == []
    with sqlite3.connect(server.DB_PATH) as db:
        db.execute("DROP TABLE file_reservations")
    _, row = roster_row(fixture)
    assert "reservation_paths" not in row["context_rotation_evidence"]


def test_git_checkpoint_reads_status_without_optional_locks(fixture, monkeypatch):
    def git(args, *, cwd, env, **_):
        assert cwd == fixture.work
        assert "--no-optional-locks" in args and "core.fsmonitor=false" in args
        assert "GIT_DIR" not in env
        return SimpleNamespace(stdout=b"# branch.oid " + b"a" * 40 + b"\0# branch.head fixture\0? new.txt\0")

    monkeypatch.setenv("GIT_DIR", "unrelated")
    monkeypatch.setattr(rotation.subprocess, "run", git)
    receipt = rotation.write_checkpoint(fixture.runtime, instance=INSTANCE, agent_id=AGENT_ID, generation=GENERATION,
                                        session_id=SESSION, assignment="fixture-task", transcript=fixture.transcript,
                                        workdir=fixture.work, clock=lambda: NOW)
    assert json.loads(receipt.read_bytes())["git"] == {
        "working_directory": str(fixture.work), "head": "a" * 40, "branch": "fixture",
        "has_uncommitted_changes": True,
    }


def build_bound_agent_row(fixture, monkeypatch, batch, *, reserved=True, codex_marker="b" * 32, attach=True):
    monkeypatch.setattr(server, "_card_child_state", lambda *_: fixture.record)

    def launch_environment(_name, _session, key, candidate):
        return "" if key == "AGENTSTACK_RESERVED_IDENTITY" and not reserved else candidate

    monkeypatch.setattr(server, "_card_session_env", launch_environment)
    monkeypatch.setattr(server, "_uses_claude_channels", lambda *_: False)
    monkeypatch.setattr(server, "_permission_resident_reason", lambda *_, **__: "")
    monkeypatch.setattr(server, "_claude_chrome_policy_module", lambda: SimpleNamespace(session_record=lambda *_: None))
    monkeypatch.setattr(server, "_claude_live_default_tools", lambda *_: None)
    monkeypatch.setattr(server, "_card_process_permissions", lambda *_: {})
    monkeypatch.setattr(server, "_card_codex_provenance",
                        lambda *_: {"launch_origin": "child", "expected_at": NOW - 50})
    monkeypatch.setattr(server, "_codex_saved_permission_tools", lambda *_: None)
    row = fixture.row.copy()
    session = {"created": row["created"], "parent_agent": row["parent_agent"],
               "cwd": str(fixture.work), "codex_launch_id": codex_marker}
    row.update(server._agent_card_fields(row, session, {}, fixture.registration, (), rotation_evidence=batch))
    if batch is not None and attach:
        batch.attach([row])
    return row


def test_agent_card_keeps_private_sample_inside_the_opt_in_projection(fixture, monkeypatch):
    native_claude(fixture, monkeypatch)
    standard = build_bound_agent_row(fixture, monkeypatch, None)
    opted_in = build_bound_agent_row(fixture, monkeypatch, saved_config(fixture.runtime))
    assert opted_in.pop("context_rotation_evidence")["context"]["observed_at"] == NOW - 4
    assert opted_in == standard
    assert "_context_observed_at" not in standard
    assert build_bound_agent_row(fixture, monkeypatch, saved_config(fixture.runtime), reserved=False) == standard


def test_codex_evidence_requires_the_current_launcher_marker(fixture, monkeypatch):
    native_codex(fixture, monkeypatch)
    current = build_bound_agent_row(fixture, monkeypatch, saved_config(fixture.runtime))
    assert current["context_rotation_evidence"]["context"]["source"] == "codex_rollout"
    external = build_bound_agent_row(fixture, monkeypatch, saved_config(fixture.runtime), codex_marker=None)
    assert external["ctx_used"] == current["ctx_used"]
    assert "context_rotation_evidence" not in external


@pytest.fixture
def roster_request(fixture, monkeypatch):
    monkeypatch.setattr(server, "_AGENTS_REUSE", server._DisplayReuse(3600))
    monkeypatch.setattr(server, "_AGENTS_ROTATION_REUSE", server._DisplayReuse(3600))
    monkeypatch.setattr(server, "_roster_scope", lambda: {"scope_mode": "project"})

    @contextmanager
    def display_scope(*, tmux_reader=None):
        assert tmux_reader is None
        yield

    monkeypatch.setattr(server, "_display_observation_scope", display_scope)

    def get(*header, path="/api/agents?scope=live", cross_site=False):
        headers = Message()
        for value in header:
            headers[rotation.HEADER] = value
        if cross_site:
            headers["Sec-Fetch-Site"] = "cross-site"
        replies = []
        request = SimpleNamespace(path=path, headers=headers, client_address=("127.0.0.1", 12345),
                                  _send=lambda *reply: replies.append(reply),
                                  _display_answer=lambda _cache, _key, _compute, *, project: project())
        server.Handler.do_GET(request)
        status, body, _ = replies[0]
        assert status == 200
        return body

    return get


def test_header_selects_an_isolated_response_without_changing_default_bytes(roster_request, monkeypatch):
    calls = []

    def build(_days, *, defer_history=False, **options):
        calls.append(list(options))
        return [{"name": CHILD, "category": "agent", "running": True}]

    monkeypatch.setattr(server, "build_agents", build)
    monkeypatch.setattr(server, "_rotation_launch_revisions", lambda rows: pytest.fail("no evidence to verify"))
    monkeypatch.setattr(server, "_rotation_active_panes", lambda names: pytest.fail("no evidence to verify"))
    get = roster_request
    ordinary = get()
    assert "context_rotation_evidence_version" not in json.loads(ordinary)
    assert json.loads(get("1"))["context_rotation_evidence_version"] == 1
    assert get() == ordinary
    assert get("0") == get("1", "1") == get("1", cross_site=True) == ordinary
    assert "context_rotation_evidence_version" not in json.loads(get("1", path="/api/agents"))
    assert calls == [[], ["rotation_evidence"]]


@pytest.mark.parametrize("change", ["released", "expired", "retired", "invalid_native", "new_native"])
def test_header_refreshes_changed_evidence_during_the_cache_ttl(
    fixture, roster_request, stable_launches, monkeypatch, change,
):
    clock = [NOW]
    monkeypatch.setattr(server.time, "time", lambda: clock[0])
    native_claude(fixture, monkeypatch)
    if change == "expired":
        with sqlite3.connect(server.DB_PATH) as db:
            db.execute("UPDATE file_reservations SET expires_ts = ? WHERE id = 1", ((NOW + 1) * 1_000_000,))
    calls = []

    def build(_days, *, defer_history=False, rotation_evidence=None):
        calls.append(rotation_evidence is not None)
        return [build_bound_agent_row(fixture, monkeypatch, rotation_evidence)]

    monkeypatch.setattr(server, "build_agents", build)
    ordinary = roster_request()
    first = roster_request("1")
    cached = json.loads(first)["agents"][0]
    assert cached["context_rotation_evidence"]["reservation_paths"] == [fixture.reservation]
    assert cached["context_rotation_evidence"]["context"]["used_percent"] == 90
    assert roster_request("1") == first and calls == [False, True]

    if change == "released":
        with sqlite3.connect(server.DB_PATH) as db:
            db.execute("UPDATE file_reservations SET released_ts = ? WHERE id = 1", (NOW,))
    elif change == "expired":
        # The lease expires without a database write, within the roster TTL.
        clock[0] += 2
    elif change == "retired":
        with sqlite3.connect(server.DB_PATH) as db:
            db.execute("UPDATE agents SET retired_at = ? WHERE id = ?", (NOW, AGENT_ID))
    else:
        native_claude(fixture, monkeypatch, at=NOW, used=None if change == "invalid_native" else 75)

    body = roster_request("1")
    row = json.loads(body)["agents"][0]
    evidence = row.get("context_rotation_evidence")
    if change in {"released", "expired"}:
        assert evidence["reservation_paths"] == []
    elif change in {"retired", "invalid_native"}:
        assert evidence is None
        if change == "invalid_native":
            assert row["ctx_used"] == 11
    else:
        assert evidence["context"]["used_percent"] == row["ctx_used"] == 75
        assert evidence["context"]["observed_at"] == NOW
    assert roster_request("1") == body
    assert roster_request() == ordinary
    assert calls == [False, True, True]


def test_opted_in_history_windows_cannot_evict_the_ordinary_roster(roster_request, monkeypatch):
    calls = []

    def build(days, *, defer_history=False, rotation_evidence=None):
        calls.append((days, rotation_evidence is not None))
        return [{"name": CHILD, "category": "agent", "running": True, "build": len(calls)}]

    monkeypatch.setattr(server, "build_agents", build)
    ordinary = roster_request()
    for days in range(1, server._DisplayReuse.MAX_ENTRIES + 2):
        answer = roster_request("1", path=f"/api/agents?scope=live&days={days}")
        assert json.loads(answer)["context_rotation_evidence_version"] == 1

    assert roster_request() == ordinary
    assert [days for days, opted_in in calls if not opted_in] == [server.HISTORY_DAYS_DEFAULT]


@pytest.mark.parametrize("reuse_display_observation", [False, True])
@pytest.mark.parametrize("change", ["respawn", "active_pane_switch", "mail_pane_switch"])
def test_warm_evidence_rejects_a_live_pane_generation_change(
    fixture, roster_request, monkeypatch, reuse_display_observation, change,
):
    tmux = shutil.which("tmux")
    sleep = shutil.which("sleep")
    if not tmux or not sleep:
        pytest.skip("tmux and sleep are required for the isolated pane")
    native_claude(fixture, monkeypatch)
    monkeypatch.setattr(server.time, "time", lambda: NOW)
    monkeypatch.setattr(server, "_is_agent_process_name", lambda name, _program: name == "sleep")
    env = {key: value for key, value in os.environ.items() if key not in ("TMUX", "TMUX_PANE")}
    reads = []

    with tempfile.TemporaryDirectory(prefix="rt-") as directory:
        socket = str(Path(directory) / "s")

        def command(args, **kwargs):
            if args[0] == "list-panes" and "#{pane_dead}" in args[-1]:
                reads.append("panes")
            return subprocess.run([tmux, "-S", socket, "-f", os.devnull, *args], env=env, **kwargs)

        def tmux_call(*args):
            return command(args, capture_output=True, text=True, check=True, timeout=5).stdout.strip()

        def live_generation():
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                session = server.tmux_state()[CHILD]
                tree = server._process_tree_snapshot(fresh=True)
                fields = server._action_launch_fields(session, fixture.row["program"], tree)
                if fields is not None and server._agent_process_alive(fields[3], tree, fixture.row["program"]):
                    revision = server._action_launch_revision(fields, server._action_process_births(set(fields[3:5])))
                    if revision is not None:
                        return revision
                time.sleep(.02)
            pytest.fail("isolated pane did not report a live process generation")

        try:
            monkeypatch.setattr(server, "_tmux_run", command)
            tmux_call("new-session", "-d", "-s", CHILD, "--", sleep, "60")
            pane = tmux_call("display-message", "-p", "-t", CHILD, "#{pane_id}")
            before = live_generation()
            rotation.write_checkpoint(fixture.runtime, instance=INSTANCE, agent_id=AGENT_ID, generation=before,
                                      session_id=SESSION, assignment="fixture-task", transcript=fixture.transcript,
                                      clock=lambda: NOW - 1)
            builds = []

            def build(_days, *, defer_history=False, rotation_evidence=None):
                generation = before if reuse_display_observation else live_generation()
                builds.append(generation)
                fixture.row["session_action_revision"] = generation
                return [build_bound_agent_row(fixture, monkeypatch, rotation_evidence)]

            monkeypatch.setattr(server, "build_agents", build)
            ordinary = roster_request()
            first = roster_request("1")
            assert json.loads(first)["agents"][0]["context_rotation_evidence"]["generation"] == before
            assert roster_request("1") == first
            assert builds == [before, before]

            switched = False
            if change == "respawn":
                tmux_call("respawn-pane", "-k", "-t", pane, "--", sleep, "60")
                assert tmux_call("display-message", "-p", "-t", CHILD, "#{pane_id}") == pane
            else:
                second = tmux_call("split-window", "-d", "-P", "-F", "#{pane_id}",
                                   "-t", pane, "--", sleep, "60")
                assert tmux_call("display-message", "-p", "-t", CHILD, "#{pane_id}") == pane

                def switch_once():
                    nonlocal switched
                    if not switched:
                        tmux_call("select-pane", "-t", second)
                        switched = True

                if change == "active_pane_switch":
                    read_tree = server._read_process_tree

                    def switch_before_process_read():
                        switch_once()
                        return read_tree()

                    monkeypatch.setattr(server, "_read_process_tree", switch_before_process_read)
                else:
                    read_mail = rotation._mail_snapshot

                    def switch_on_open(open_mail, *args):
                        def open_database():
                            reads.append("mail")
                            switch_once()
                            return open_mail()

                        return read_mail(open_database, *args)

                    monkeypatch.setattr(rotation, "_mail_snapshot", switch_on_open)

            reads.clear()
            row = json.loads(roster_request("1"))["agents"][0]
            if change != "respawn":
                assert switched and tmux_call("display-message", "-p", "-t", CHILD, "#{pane_id}") == second
            after = live_generation()
            assert after != before
            assert "context_rotation_evidence" not in row
            if change == "mail_pane_switch":
                assert reads == ["panes", "panes", "mail", "panes"]
                assert builds == [before, before]
                _, cached = server._AGENTS_ROTATION_REUSE._entries[("agents", server.HISTORY_DAYS_DEFAULT)]
                assert cached.payload["agents"][0] == json.loads(first)["agents"][0]
            else:
                rebuilt = before if reuse_display_observation else after
                assert row["session_action_revision"] == rebuilt
                assert builds == [before, before, rebuilt]
            reads.clear()
            assert roster_request() == ordinary
            assert not reads
        finally:
            command(["kill-server"], capture_output=True, timeout=5)


@pytest.mark.parametrize("expires", ["reservation", "checkpoint"])
def test_warm_response_checks_expiry_after_reading_native_context(
    fixture, roster_request, stable_launches, monkeypatch, expires,
):
    clock = [NOW]
    crossed = False
    monkeypatch.setattr(server.time, "time", lambda: clock[0])
    native_claude(fixture, monkeypatch)
    if expires == "reservation":
        with sqlite3.connect(server.DB_PATH) as db:
            db.execute("UPDATE file_reservations SET expires_ts = ? WHERE id = 1", ((NOW + 1) * 1_000_000,))
    else:
        receipt = json.loads(fixture.receipt.read_bytes())
        receipt["checkpoint_at"] = NOW - rotation.CHECKPOINT_MAX_AGE + 1
        fixture.receipt.write_text(json.dumps(receipt), encoding="utf-8")

    read_claude = context_observation.claude_context

    def slow_read(*args, **kwargs):
        result = read_claude(*args, **kwargs)
        if crossed:
            clock[0] = NOW + 2
        return result

    monkeypatch.setattr(context_observation, "claude_context", slow_read)
    builds = []

    def build(_days, *, defer_history=False, rotation_evidence=None):
        builds.append(True)
        return [build_bound_agent_row(fixture, monkeypatch, rotation_evidence)]

    monkeypatch.setattr(server, "build_agents", build)
    first = roster_request("1")
    assert json.loads(first)["agents"][0]["context_rotation_evidence"]["reservation_paths"] == [fixture.reservation]
    assert roster_request("1") == first and builds == [True]

    crossed = True
    row = json.loads(roster_request("1"))["agents"][0]
    if expires == "reservation":
        assert row["context_rotation_evidence"]["reservation_paths"] == []
    else:
        assert "context_rotation_evidence" not in row
    assert builds == [True, True]


@pytest.mark.parametrize("change", ["reservation_expired", "checkpoint_expired", "pane_disappeared"])
def test_final_evidence_filters_each_row_after_all_mail_reads(
    fixture, roster_request, stable_launches, monkeypatch, change,
):
    clock = [NOW]
    cross_during_second_read = False
    monkeypatch.setattr(server.time, "time", lambda: clock[0])
    native_claude(fixture, monkeypatch)
    other_name, other_id, other_generation = "FixtureSecond", AGENT_ID + 1, "b" * 64
    with sqlite3.connect(server.DB_PATH) as db:
        db.execute("INSERT INTO agents VALUES (?, 1, ?, NULL)", (other_id, other_name))
        if change == "reservation_expired":
            db.execute("UPDATE file_reservations SET expires_ts = ? WHERE id = 1", ((NOW + 1) * 1_000_000,))
    if change == "checkpoint_expired":
        receipt = json.loads(fixture.receipt.read_bytes())
        receipt["checkpoint_at"] = NOW - rotation.CHECKPOINT_MAX_AGE + 1
        fixture.receipt.write_text(json.dumps(receipt), encoding="utf-8")
    rotation.write_checkpoint(fixture.runtime, instance=INSTANCE, agent_id=other_id, generation=other_generation,
                              session_id=SESSION, assignment="fixture-second-task", transcript=fixture.transcript,
                              clock=lambda: NOW - 1)
    other = SimpleNamespace(
        **(vars(fixture) | {
            "row": fixture.row | {"name": other_name, "session_action_revision": other_generation},
            "registration": fixture.registration | {"agent_id": other_id},
        })
    )
    read_mail = rotation._mail_snapshot
    reads, pane_reads, builds = [], [], []

    def with_clock_change(open_mail, project, name, *args):
        reads.append(name)

        def open_database():
            if cross_during_second_read and name == other_name and change != "pane_disappeared":
                clock[0] = NOW + 2
            return open_mail()

        return read_mail(open_database, project, name, *args)

    def final_panes(names):
        pane_reads.append(set(names))
        panes = fixture_active_panes(names)
        if cross_during_second_read and change == "pane_disappeared":
            assert reads == [CHILD, other_name]
            panes.pop(CHILD)
        return panes

    def build(_days, *, defer_history=False, rotation_evidence=None):
        builds.append(True)
        rows = [build_bound_agent_row(candidate, monkeypatch, rotation_evidence, attach=False)
                for candidate in (fixture, other)]
        rotation_evidence.attach(rows)
        return rows

    monkeypatch.setattr(rotation, "_mail_snapshot", with_clock_change)
    monkeypatch.setattr(server, "_rotation_active_panes", final_panes)
    monkeypatch.setattr(server, "build_agents", build)
    initial, second = json.loads(roster_request("1"))["agents"]
    assert initial["context_rotation_evidence"]["reservation_paths"] == [fixture.reservation]
    assert second["context_rotation_evidence"]["mail_agent_id"] == other_id
    reads.clear()
    pane_reads.clear()

    cross_during_second_read = True
    first, second_now = json.loads(roster_request("1"))["agents"]
    assert reads == [CHILD, other_name] and builds == [True]
    assert pane_reads == [{CHILD, other_name}]
    if change == "reservation_expired":
        assert first["context_rotation_evidence"]["reservation_paths"] == []
    else:
        assert "context_rotation_evidence" not in first
    assert second_now == second
    _, cached = server._AGENTS_ROTATION_REUSE._entries[("agents", server.HISTORY_DAYS_DEFAULT)]
    assert cached.payload["agents"][0] == initial


@pytest.mark.parametrize("state", ["dead_pane", "missing_provider", "unknown_pane"])
def test_live_revision_requires_an_active_pane_and_provider(fixture, monkeypatch, state):
    row = (CHILD, "11", "1" if state == "dead_pane" else "0", "$3", "52", "400", "%1", "82", "")
    output = "" if state == "unknown_pane" else server.SEP.join(row)
    monkeypatch.setattr(server, "_tmux_stdout", lambda args: output)
    monkeypatch.setattr(server, "_read_process_tree", lambda: ({82: "zsh"}, {}))
    monkeypatch.setattr(server, "_action_process_births", lambda pids, **kwargs: {82: "pane start"})
    assert server._rotation_launch_revisions([fixture.row]) == {}


@pytest.mark.parametrize("platform,display", [("darwin", True), ("darwin", False), ("linux", True)])
def test_rotation_process_births_exclude_stopped_and_defunct_processes(monkeypatch, platform, display):
    def ps(args, **kwargs):
        assert args[-1] == "pid=,stat=,lstart="
        rows = "82 Ss+ pane start\n83 T stopped\n84 Z zombie\n85 X dead\n"
        if platform == "darwin" and display:
            assert args[1:-1] == ["-axo"]
            rows += "86 S unrelated\n"
        else:
            assert args[1:-1] == ["-p", "82,83,84,85", "-o"]
        return SimpleNamespace(stdout=rows)

    monkeypatch.setattr(server.sys, "platform", platform)
    monkeypatch.setattr(server.subprocess, "run", ps)
    assert server._action_process_births(
        {82, 83, 84, 85}, require_running=True, display=display,
    ) == {82: "pane start"}
