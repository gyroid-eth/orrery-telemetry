"""Isolated tests for dot identity binding, local inbox authority, and sends."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sqlite3
import threading

import pytest

from agentstack_mail.enrollment import credential_fingerprint

from orrery_chatgpt_mcp import dot_binding
from orrery_chatgpt_mcp.dot_binding import (
    DotBindingError,
    DotRuntime,
    init_dot_identity,
    load_binding,
    load_connection,
    recipient_allowed,
    retire_dot_identity,
    write_binding_profile,
)
from orrery_chatgpt_mcp.dot_mail import DotMailStore, EXTERNAL_META
from orrery_chatgpt_mcp.model import ToolError
from dot_test_support import (
    INSTANCE,
    PROJECT,
    FakeMailClient,
    RecordingBroker,
    StubRuntime,
    connection_profile,
    make_message,
    private_dir,
    private_json,
)


def _profile_files(tmp_path, *, scope="project", policy=None, limits=None, name="DotCommander"):
    root = private_dir(tmp_path / "root")
    connection = connection_profile(root, scope=scope)
    connection_path = root / "connection.json"
    profile = {
        "name": name,
        "agent_id": 7,
        "project_key": PROJECT,
        "connection": str(connection_path),
        "lock_path": str(root / "binding.lock"),
    }
    profile_path = root / "binding.json"
    write_binding_profile(
        profile_path, scope_policy=policy, send_limits=limits, **profile)
    loaded = load_binding(profile_path)
    connection = load_connection(connection_path)
    return root, profile_path, loaded, connection


def _store(tmp_path, profile, connection, runtime, **kwargs):
    state = private_dir(tmp_path / "state") if not (tmp_path / "state").exists() else tmp_path / "state"
    return DotMailStore(state, profile, runtime, connection=connection, **kwargs)


def _send_args(key="key-1", *, agent="AmberLake", expected=7, subject="task", body="hello",
               thread_id=None, machine="local"):
    args = {
        "recipient_ref": {"machine": machine, "name": agent, "expected_agent_id": expected},
        "subject": subject,
        "body": body,
        "idempotency_key": key,
    }
    if thread_id is not None:
        args["thread_id"] = thread_id
    return args


def test_binding_profile_generation_and_validation_rejects_unsafe_files(tmp_path):
    root, profile_path, profile, connection = _profile_files(tmp_path)
    assert profile["kind"] == "orrery-dot-binding-v1"
    assert profile_path.stat().st_mode & 0o777 == 0o600
    assert load_binding(profile_path) == profile
    assert connection["kind"] == "orrery-mail-connection-v1"

    extra = json.loads(profile_path.read_text())
    extra["unexpected"] = True
    extra_path = root / "extra.json"
    private_json(extra_path, extra)
    with pytest.raises(DotBindingError) as exc:
        load_binding(extra_path)
    assert exc.value.code == "binding_invalid"

    symlink = root / "symlink.json"
    symlink.symlink_to(profile_path)
    with pytest.raises(DotBindingError):
        load_binding(symlink)

    hardlink = root / "hardlink.json"
    os.link(profile_path, hardlink)
    with pytest.raises(DotBindingError):
        load_binding(hardlink)
    hardlink.unlink()

    loose = root / "loose.json"
    loose.write_text(profile_path.read_text())
    loose.chmod(0o644)
    with pytest.raises(DotBindingError):
        load_binding(loose)

    loose_dir = tmp_path / "loose-dir"
    loose_dir.mkdir(mode=0o755)
    loose_dir.chmod(0o755)
    private_json(loose_dir.parent / "x.json", {})
    copy = loose_dir / "binding.json"
    copy.write_text(profile_path.read_text())
    copy.chmod(0o600)
    with pytest.raises(DotBindingError):
        load_binding(copy)


def test_fresh_and_global_modes_are_rejected(tmp_path):
    root = private_dir(tmp_path / "root")
    base = {
        "kind": "orrery-mail-connection-v1",
        "mcp_url": "http://127.0.0.1:19399/api/",
        "management_socket": str(root / "m.sock"),
        "runtime_dir": str(private_dir(root / "runtime")),
        "http_bearer_mode": "disabled",
        "expected_server_instance_id": INSTANCE,
    }
    for name, extra in {
        "fresh.json": {"scope_mode": "fresh"},
        "global.json": {"runtime_mode": "global"},
        "fresh-mode.json": {"mode": "fresh"},
    }.items():
        path = private_json(root / name, {**base, **extra})
        with pytest.raises(DotBindingError) as exc:
            load_connection(path)
        assert exc.value.code == "unsupported_scope_mode"


def test_init_creates_journal_identity_and_refuses_retry(tmp_path):
    root = private_dir(tmp_path / "root")
    connection = connection_profile(root)
    connection_path = root / "connection.json"
    client = FakeMailClient()
    journal = root / "journal.json"
    receipt = init_dot_identity(
        connection_path, project_key=PROJECT, name="DotCommander",
        journal_path=journal, client=client)
    assert receipt["kind"] == "orrery-dot-created-v1"
    assert receipt["agent_id"] == client.next_id
    assert len(client.register_calls) == 1
    call = client.register_calls[0]
    assert call["program"] == "orrery-dot" and call["model"] == "deterministic"
    assert call["project_key"] == PROJECT and call["name"] == "DotCommander"
    journal_value = json.loads(journal.read_text())
    assert journal_value["outcome"] == "accepted"
    token_path = root / "runtime" / "agent_token_DotCommander"
    assert token_path.exists()
    assert token_path.stat().st_mode & 0o777 == 0o600
    with pytest.raises(DotBindingError) as exc:
        init_dot_identity(connection_path, project_key=PROJECT, name="DotCommander",
                          journal_path=journal, client=client)
    assert exc.value.code == "creation_already_attempted"
    assert len(client.register_calls) == 1


def test_init_unknown_outcome_keeps_journal_and_does_not_reregister(tmp_path):
    root = private_dir(tmp_path / "root")
    connection_path = root / "connection.json"
    connection_profile(root)

    class FailingClient(FakeMailClient):
        def _call_tool_object(self, name, arguments):
            if name == "register_agent":
                self.register_calls.append(dict(arguments))
                raise TimeoutError("response lost")
            return super()._call_tool_object(name, arguments)

    client = FailingClient()
    journal = root / "journal.json"
    with pytest.raises(DotBindingError) as exc:
        init_dot_identity(connection_path, project_key=PROJECT, name="DotCommander",
                          journal_path=journal, client=client)
    assert exc.value.code == "creation_outcome_unknown"
    value = json.loads(journal.read_text())
    assert value["outcome"] == "unknown"
    assert not (root / "runtime" / "agent_token_DotCommander").exists()
    with pytest.raises(DotBindingError) as again:
        init_dot_identity(connection_path, project_key=PROJECT, name="DotCommander",
                          journal_path=journal, client=client)
    assert again.value.code == "creation_already_attempted"
    assert len(client.register_calls) == 1


def test_credential_generation_change_stops_the_binding(tmp_path, monkeypatch):
    root, profile_path, profile, connection = _profile_files(tmp_path)
    token = "a" * 40
    inspected = {
        "ok": True,
        "server_instance_id": INSTANCE,
        "project_key": PROJECT,
        "agent_id": profile["agent_id"],
        "name": profile["name"],
        "retired": False,
        "credential_state": "server-token",
        "credential_fingerprint": credential_fingerprint(token),
        "credential_generation": 1,
    }
    monkeypatch.setattr(dot_binding, "_management_inspect", lambda *_: dict(inspected))
    runtime = DotRuntime(profile_path, profile, connection, token, FakeMailClient())
    runtime.verify()
    inspected["credential_generation"] = 2
    with pytest.raises(DotBindingError) as exc:
        runtime.verify()
    assert exc.value.code == "credential_generation_changed"


def test_retire_removes_identity_credentials_and_profile(tmp_path, monkeypatch):
    root, profile_path, profile, connection = _profile_files(tmp_path)
    token = "b" * 40
    token_path = root / "runtime" / f"agent_token_{profile['name']}"
    token_path.write_text(token + "\n")
    token_path.chmod(0o600)
    inspected = {
        "ok": True,
        "server_instance_id": INSTANCE,
        "project_key": PROJECT,
        "agent_id": profile["agent_id"],
        "name": profile["name"],
        "retired": False,
        "credential_state": "server-token",
        "credential_fingerprint": credential_fingerprint(token),
        "credential_generation": 0,
    }
    monkeypatch.setattr(dot_binding, "_management_inspect", lambda *_: dict(inspected))
    client = FakeMailClient()
    result = retire_dot_identity(profile_path, client=client)
    assert result["status"] == "retired"
    assert len(client.retire_calls) == 1
    assert not token_path.exists()
    assert not profile_path.exists()


def test_send_persists_before_side_effect_and_is_idempotent(tmp_path):
    root, profile_path, profile, connection = _profile_files(tmp_path)
    runtime = StubRuntime(profile, connection)
    runtime.whois_rows["AmberLake"] = {
        "id": 7, "name": "AmberLake", "project_id": 1, "program": "fixture", "retired_at": None}
    store = _store(tmp_path, profile, connection, runtime)
    seen_during_send = {}

    original_send = runtime.send_message

    def inspect_send(**kwargs):
        db = sqlite3.connect(store.path)
        try:
            row = db.execute(
                "SELECT status, body_sha256 FROM send_intents WHERE idempotency_key=?",
                ("key-1",)).fetchone()
        finally:
            db.close()
        seen_during_send["row"] = row
        return original_send(**kwargs)

    runtime.send_message = inspect_send
    first = store.send_message(_send_args())
    assert seen_during_send["row"][0] == "pending"
    assert first["status"] == "accepted"
    assert first["execution_status"] == "unobserved"
    assert first["identity_guarantee"] == "precheck_only"
    assert first["automatic_resend"] is False
    assert runtime.sent[0]["to"] == ["AmberLake"]
    assert runtime.sent[0]["body_md"].startswith(EXTERNAL_META + "\n")
    again = store.send_message(_send_args())
    assert again["status"] == "accepted" and again["idempotency_replayed"] is True
    assert again["message_id"] == first["message_id"]
    assert len(runtime.sent) == 1
    with pytest.raises(ToolError) as exc:
        store.send_message(_send_args(body="different body"))
    assert exc.value.code == "idempotency_conflict"
    assert len(runtime.sent) == 1


def test_send_rejects_recipient_changed_instead_of_adopting_new_id(tmp_path):
    root, profile_path, profile, connection = _profile_files(tmp_path)
    runtime = StubRuntime(profile, connection)
    runtime.whois_rows["AmberLake"] = {
        "id": 8, "name": "AmberLake", "project_id": 1, "program": "fixture", "retired_at": None}
    store = _store(tmp_path, profile, connection, runtime)
    with pytest.raises(ToolError) as exc:
        store.send_message(_send_args(expected=7))
    assert exc.value.code == "recipient_changed"
    assert runtime.sent == []


def test_remote_send_requires_fresh_verified_connection_and_qualified_address(tmp_path):
    root, profile_path, profile, connection = _profile_files(tmp_path)
    runtime = StubRuntime(profile, connection)
    store = _store(tmp_path, profile, connection, runtime)

    def snapshot(stale=False, auth="verified", configured=True):
        return {
            "configured": configured,
            "machines": [
                {"peer_id": "local", "name": "local", "isLocal": True,
                 "connection": {"state": "connected", "auth_state": "verified",
                                "directory_stale": False, "directory_synced_at": 100}},
                {"peer_id": "peer-a", "name": "peer-a", "isLocal": False,
                 "connection": {"state": "connected", "auth_state": auth,
                                "directory_stale": stale, "directory_synced_at": 123}},
            ],
            "agents": [
                {"peer_id": "peer-a", "name": "AmberLake", "agent_id": 9, "isLocal": False},
            ],
        }

    store.dashboard = type("Dash", (), {"read": lambda self, path: snapshot(stale=True)})()
    with pytest.raises(ToolError) as exc:
        store.send_message(_send_args(key="stale", machine="peer-a", expected=9))
    assert exc.value.code == "peer_unavailable_or_stale"
    store.dashboard = type("Dash", (), {"read": lambda self, path: snapshot(auth="failed")})()
    with pytest.raises(ToolError) as exc:
        store.send_message(_send_args(key="auth", machine="peer-a", expected=9))
    assert exc.value.code == "peer_unavailable_or_stale"
    assert runtime.sent == []
    store.dashboard = type("Dash", (), {"read": lambda self, path: snapshot()})()
    result = store.send_message(_send_args(key="ok", machine="peer-a", expected=9))
    assert result["status"] == "accepted"
    assert result["identity_guarantee"] == "precheck_only"
    assert runtime.sent[-1]["to"] == ["@AmberLake@peer-a"]


def test_send_limits_persist_restart_and_survive_clock_rollback(tmp_path):
    root, profile_path, profile, connection = _profile_files(
        tmp_path, limits={"per_minute": 2, "daily_count": 3, "message_bytes": 1024})
    runtime = StubRuntime(profile, connection)
    runtime.whois_rows["AmberLake"] = {
        "id": 7, "name": "AmberLake", "project_id": 1, "program": "fixture", "retired_at": None}
    state = private_dir(tmp_path / "state")
    now = [1_800_000_000.0]
    store = _store(tmp_path, profile, connection, runtime, clock=lambda: now[0])
    assert store.path.parent == state
    assert store.send_message(_send_args("k1"))["status"] == "accepted"
    assert store.send_message(_send_args("k2"))["status"] == "accepted"
    with pytest.raises(ToolError) as exc:
        store.send_message(_send_args("k3"))
    assert exc.value.code == "rate_limit_exceeded"
    now[0] -= 120  # Clock rollback must not free the current minute or day.
    with pytest.raises(ToolError) as exc:
        store.send_message(_send_args("k3"))
    assert exc.value.code == "rate_limit_exceeded"
    restarted = _store(tmp_path, profile, connection, runtime, clock=lambda: now[0])
    with pytest.raises(ToolError) as exc:
        restarted.send_message(_send_args("k3"))
    assert exc.value.code == "rate_limit_exceeded"
    now[0] = 1_800_000_000.0 + 120
    assert restarted.send_message(_send_args("k3"))["status"] == "accepted"
    with pytest.raises(ToolError) as exc:
        restarted.send_message(_send_args("k4"))
    assert exc.value.code == "rate_limit_exceeded"
    now[0] += 86400
    assert restarted.send_message(_send_args("k4"))["status"] == "accepted"


def test_unconfirmed_and_broken_send_are_unknown_and_never_resent(tmp_path):
    root, profile_path, profile, connection = _profile_files(tmp_path)
    runtime = StubRuntime(profile, connection)
    runtime.whois_rows["AmberLake"] = {
        "id": 7, "name": "AmberLake", "project_id": 1, "program": "fixture", "retired_at": None}
    store = _store(tmp_path, profile, connection, runtime)
    runtime.send_error = RuntimeError("PEER_DELIVERY_UNCONFIRMED: delivery could not be confirmed")
    result = store.send_message(_send_args("unconfirmed"))
    assert result["status"] == "unknown" and result["message_id"] is None
    replay = store.send_message(_send_args("unconfirmed"))
    assert replay["status"] == "unknown" and replay["idempotency_replayed"] is True
    assert len(runtime.sent) == 1

    runtime.send_error = TimeoutError("connection dropped")
    broken = store.send_message(_send_args("broken"))
    assert broken["status"] == "unknown"
    replay_broken = store.send_message(_send_args("broken"))
    assert replay_broken["status"] == "unknown" and replay_broken["idempotency_replayed"] is True
    assert len(runtime.sent) == 2


def test_sync_reads_twenty_one_messages_without_loss_in_ascending_order(tmp_path):
    root, profile_path, profile, connection = _profile_files(tmp_path)
    runtime = StubRuntime(profile, connection)
    runtime.inbox = [make_message(i) for i in range(1, 22)]
    store = _store(tmp_path, profile, connection, runtime)
    first = store.read_inbox(limit=20)
    assert [m["message_id"] for m in first["messages"]] == list(range(1, 21))
    assert first["has_more"] is True
    assert first["next_since_id"] == 20
    assert first["window_overflow"] is False
    assert first["gap_count"] == 0
    assert runtime.fetch_calls[0]["since_id"] == 0
    second = store.read_inbox(since_id=20, limit=20)
    assert [m["message_id"] for m in second["messages"]] == [21]
    assert second["has_more"] is False
    assert runtime.ack_calls == []
    store.sync_inbox()
    assert sorted(runtime.ack_calls) == list(range(1, 22))


def test_cumulative_over_thousand_does_not_overflow_when_incremental(tmp_path):
    root, profile_path, profile, connection = _profile_files(tmp_path)
    runtime = StubRuntime(profile, connection)
    runtime.inbox = [make_message(i) for i in range(1, 601)]
    store = _store(tmp_path, profile, connection, runtime)
    store.sync_inbox()
    assert store.status_counts()["gap_count"] == 0
    runtime.inbox.extend(make_message(i) for i in range(601, 1201))
    summary = store.sync_inbox()
    assert summary["window_overflow"] is False
    assert summary["gap_count"] == 0
    assert summary["last_persisted_message_id"] == 1200
    assert runtime.fetch_calls[-1] == {"limit": 1000, "include_bodies": True, "since_id": 600}
    assert store.status_counts()["window_overflow"] is False


def test_full_unread_window_records_gap_and_overflow(tmp_path):
    root, profile_path, profile, connection = _profile_files(tmp_path)
    runtime = StubRuntime(profile, connection)
    runtime.inbox = [make_message(i) for i in range(1, 1101)]
    store = _store(tmp_path, profile, connection, runtime)
    summary = store.sync_inbox()
    assert summary["window_overflow"] is True
    assert summary["gap_count"] == 1
    with sqlite3.connect(store.path) as db:
        gap = db.execute("SELECT after_id, before_id FROM inbox_gaps").fetchone()
    assert gap == (0, 101)
    read = store.read_inbox(limit=5)
    assert read["window_overflow"] is True and read["gap_count"] == 1


def test_commit_before_ack_crash_is_recovered_without_duplicate_events(tmp_path):
    root, profile_path, profile, connection = _profile_files(tmp_path)
    runtime = StubRuntime(profile, connection)
    runtime.inbox = [make_message(i) for i in range(1, 4)]
    broker = RecordingBroker()
    store = _store(tmp_path, profile, connection, runtime, event_broker=broker)

    class Crash(BaseException):
        pass

    runtime.ack_error = Crash("crash before ACK")
    with pytest.raises(Crash):
        store.sync_inbox()
    assert len(broker.events) == 3
    assert [event_id for event_id, _ in broker.events] == [
        f"evt_mail_{INSTANCE[:8]}_{i}" for i in (1, 2, 3)]
    assert broker.events[0][1]["preview"] == ""
    assert broker.events[0][1]["truncated"] is True

    runtime.ack_error = None
    restarted_broker = RecordingBroker()
    restarted = _store(tmp_path, profile, connection, runtime, event_broker=restarted_broker)
    summary = restarted.sync_inbox()
    assert summary["fetched"] == 0
    assert restarted_broker.events == []
    assert sorted(set(runtime.ack_calls)) == [1, 2, 3]
    messages = restarted.read_inbox(limit=50)["messages"]
    assert [m["message_id"] for m in messages] == [1, 2, 3]


def test_out_of_scope_sender_is_quarantined_without_stopping_others(tmp_path):
    root, profile_path, profile, connection = _profile_files(
        tmp_path, policy={"allowed_recipients": ["AmberLake"], "allowed_machines": None})
    runtime = StubRuntime(profile, connection)
    runtime.inbox = [
        make_message(1, "AmberLake"),
        make_message(2, "Mallory"),
        make_message(3, "Mallory@peer-a"),
    ]
    broker = RecordingBroker()
    store = _store(tmp_path, profile, connection, runtime, event_broker=broker)
    result = store.read_inbox(limit=50)
    assert [m["message_id"] for m in result["messages"]] == [1]
    assert result["quarantined_count"] == 2
    with sqlite3.connect(store.path) as db:
        rows = db.execute(
            "SELECT message_id, quarantined FROM inbox_messages ORDER BY message_id").fetchall()
    assert rows == [(1, 0), (2, 1), (3, 1)]
    assert broker.events == []
    assert runtime.ack_calls == []
    store.sync_inbox()
    assert [event_id for event_id, _ in broker.events] == [f"evt_mail_{INSTANCE[:8]}_1"]
    assert sorted(runtime.ack_calls) == [1, 2, 3]


def test_message_id_thread_filter_and_reply_kind_classification(tmp_path):
    root, profile_path, profile, connection = _profile_files(tmp_path)
    runtime = StubRuntime(profile, connection)
    runtime.whois_rows["AmberLake"] = {
        "id": 7, "name": "AmberLake", "project_id": 1, "program": "fixture", "retired_at": None}
    store = _store(tmp_path, profile, connection, runtime)
    assert store.send_message(_send_args("req-1", thread_id="thread-1"))["status"] == "accepted"
    runtime.inbox = [
        make_message(1, "AmberLake", subject="progress: working", thread_id="thread-1"),
        make_message(2, "AmberLake", subject="final: done", thread_id="thread-1"),
        make_message(3, "AmberLake", subject="hello", thread_id="thread-other"),
    ]
    by_thread = store.read_inbox(thread_id="thread-1", limit=50)
    assert [m["message_id"] for m in by_thread["messages"]] == [1, 2]
    assert [m["reply_kind"] for m in by_thread["messages"]] == ["progress", "final"]
    assert all(m["request_key"] == "req-1" for m in by_thread["messages"])
    single = store.read_inbox(message_id=3)
    assert [m["message_id"] for m in single["messages"]] == [3]
    assert single["messages"][0]["reply_kind"] == "unmatched"
    assert single["messages"][0]["request_key"] is None
    one = store.read_inbox(message_id=1)
    assert [m["message_id"] for m in one["messages"]] == [1]
    assert one["messages"][0]["reply_kind"] == "progress"


def test_bare_allowed_recipient_name_matches_local_only(tmp_path):
    root, profile_path, profile, connection = _profile_files(
        tmp_path, policy={"allowed_recipients": ["AmberLake"], "allowed_machines": None})
    assert recipient_allowed(profile, "local", "AmberLake") is True
    assert recipient_allowed(profile, "peer-a", "AmberLake") is False
    runtime = StubRuntime(profile, connection)
    store = _store(tmp_path, profile, connection, runtime)
    with pytest.raises(ToolError) as exc:
        store.send_message(_send_args(key="remote-bare", machine="peer-a", expected=9))
    assert exc.value.code == "recipient_not_allowed"
    assert runtime.sent == []


def test_send_to_bound_identity_itself_is_rejected(tmp_path):
    root, profile_path, profile, connection = _profile_files(tmp_path)
    runtime = StubRuntime(profile, connection)
    runtime.whois_rows[profile["name"]] = {
        "id": profile["agent_id"], "name": profile["name"], "project_id": 1,
        "program": "orrery-dot", "retired_at": None}
    store = _store(tmp_path, profile, connection, runtime)
    with pytest.raises(ToolError) as exc:
        store.send_message(_send_args(agent=profile["name"], expected=profile["agent_id"]))
    assert exc.value.code == "recipient_not_allowed"
    assert runtime.sent == []


def test_remote_machine_matching_is_case_insensitive_across_sync_and_filter(tmp_path):
    root, profile_path, profile, connection = _profile_files(tmp_path)
    runtime = StubRuntime(profile, connection)
    store = _store(tmp_path, profile, connection, runtime)
    snapshot = {
        "configured": True,
        "machines": [
            {"peer_id": "peer-a", "name": "peer-a", "isLocal": False,
             "connection": {"state": "connected", "auth_state": "verified",
                            "directory_stale": False, "directory_synced_at": 123}},
        ],
        "agents": [{"peer_id": "peer-a", "name": "AmberLake", "agent_id": 9, "isLocal": False}],
    }
    store.dashboard = type("Dash", (), {"read": lambda self, path: snapshot})()
    sent = store.send_message(_send_args(key="case-key", machine="PEER-A", expected=9,
                                           thread_id="thread-case"))
    assert sent["status"] == "accepted"
    assert runtime.sent[-1]["to"] == ["@AmberLake@peer-a"]
    runtime.inbox = [make_message(1, "AmberLake@PEER-A", subject="final: done",
                                  thread_id="thread-case")]
    by_lower = store.read_inbox(machine="peer-a", limit=50)
    assert [m["message_id"] for m in by_lower["messages"]] == [1]
    assert by_lower["messages"][0]["reply_kind"] == "final"
    assert by_lower["messages"][0]["request_key"] == "case-key"
    by_upper = store.read_inbox(machine="PEER-A", limit=50)
    assert [m["message_id"] for m in by_upper["messages"]] == [1]


def test_authority_pin_rejects_another_identity_or_project(tmp_path):
    root, profile_path, profile, connection = _profile_files(tmp_path)
    runtime = StubRuntime(profile, connection)
    runtime.inbox = [make_message(1)]
    store = _store(tmp_path, profile, connection, runtime)
    store.read_inbox()
    state = tmp_path / "state"
    other_profile = {
        "name": "OtherDot",
        "agent_id": profile["agent_id"] + 1,
        "project_key": profile["project_key"],
        "connection": profile["connection"],
        "lock_path": str(root / "other.lock"),
    }
    other_path = root / "other-binding.json"
    write_binding_profile(other_path, **other_profile)
    other_loaded = load_binding(other_path)
    other_runtime = StubRuntime(other_loaded, connection)
    with pytest.raises(ToolError) as exc:
        DotMailStore(state, other_loaded, other_runtime, connection=connection)
    assert exc.value.code == "dot_state_authority_mismatch"
    other_project = {
        "name": profile["name"],
        "agent_id": profile["agent_id"],
        "project_key": PROJECT + "-other",
        "connection": profile["connection"],
        "lock_path": str(root / "project.lock"),
    }
    other_project_path = root / "project-binding.json"
    write_binding_profile(other_project_path, **other_project)
    other_project_loaded = load_binding(other_project_path)
    with pytest.raises(ToolError) as exc:
        DotMailStore(state, other_project_loaded, StubRuntime(other_project_loaded, connection),
                     connection=connection)
    assert exc.value.code == "dot_state_authority_mismatch"


def test_policy_shrink_hides_existing_rows_and_skips_event_dispatch(tmp_path):
    root, profile_path, profile, connection = _profile_files(
        tmp_path, policy={"allowed_recipients": ["AmberLake", "BlueLake"],
                          "allowed_machines": None})
    runtime = StubRuntime(profile, connection)
    runtime.inbox = [
        make_message(1, "AmberLake"),
        make_message(2, "BlueLake"),
        make_message(3, "AmberLake@peer-a"),
    ]
    store = _store(tmp_path, profile, connection, runtime)
    first = store.read_inbox(limit=50)
    assert [m["message_id"] for m in first["messages"]] == [1, 2]
    shrunk_profile = {**profile, "scope_policy": {
        "allowed_recipients": ["AmberLake"], "allowed_machines": None}}
    broker = RecordingBroker()
    restarted = _store(tmp_path, shrunk_profile, connection, runtime, event_broker=broker)
    read = restarted.read_inbox(limit=50)
    assert [m["message_id"] for m in read["messages"]] == [1]
    assert restarted.read_inbox(message_id=2)["messages"] == []
    assert broker.events == []
    restarted.sync_inbox()
    assert [event_id for event_id, _ in broker.events] == [f"evt_mail_{INSTANCE[:8]}_1"]
    with sqlite3.connect(restarted.path) as db:
        marker = db.execute(
            "SELECT value FROM sync_meta WHERE key='outbox_last_enqueued_message_id'").fetchone()[0]
    assert int(marker) == 2
    restarted.sync_inbox()
    assert len(broker.events) == 1


def test_read_inbox_is_read_only_and_sync_recovers_outbox_and_acks(tmp_path):
    root, profile_path, profile, connection = _profile_files(tmp_path)
    runtime = StubRuntime(profile, connection)
    runtime.inbox = [make_message(1), make_message(2)]
    broker = RecordingBroker()
    store = _store(tmp_path, profile, connection, runtime, event_broker=broker)
    result = store.read_inbox(limit=50)
    assert [m["message_id"] for m in result["messages"]] == [1, 2]
    assert runtime.ack_calls == []
    assert broker.events == []
    counts = store.status_counts()
    assert counts["ack_pending_count"] == 2
    with sqlite3.connect(store.path) as db:
        assert db.execute("SELECT count(*) FROM outbox_records").fetchone()[0] == 2
    summary = store.sync_inbox()
    assert summary["fetched"] == 0
    assert summary["ack_pending_count"] == 0
    assert [event_id for event_id, _ in broker.events] == [
        f"evt_mail_{INSTANCE[:8]}_1", f"evt_mail_{INSTANCE[:8]}_2"]
    assert sorted(runtime.ack_calls) == [1, 2]
    store.sync_inbox()
    assert len(broker.events) == 2
    assert sorted(runtime.ack_calls) == [1, 2]


def test_acknowledged_false_response_keeps_pending_ack_visible(tmp_path):
    root, profile_path, profile, connection = _profile_files(tmp_path)
    runtime = StubRuntime(profile, connection)
    runtime.inbox = [make_message(1)]
    runtime.ack_acknowledged = False
    store = _store(tmp_path, profile, connection, runtime)
    store.sync_inbox()
    assert runtime.ack_calls == [1]
    assert store.status_counts()["ack_pending_count"] == 1
    runtime.ack_acknowledged = True
    store.sync_inbox()
    assert runtime.ack_calls == [1, 1]
    assert store.status_counts()["ack_pending_count"] == 0


def test_remote_duplicate_machine_and_conflicting_agent_rows_fail_closed(tmp_path):
    root, profile_path, profile, connection = _profile_files(tmp_path)
    runtime = StubRuntime(profile, connection)
    store = _store(tmp_path, profile, connection, runtime)

    def snapshot(machines, agents):
        return {"configured": True, "machines": machines, "agents": agents}

    good_machine = {
        "peer_id": "peer-a", "name": "peer-a", "isLocal": False,
        "connection": {"state": "connected", "auth_state": "verified",
                       "directory_stale": False, "directory_synced_at": 123},
    }
    duplicate_machines = snapshot([good_machine, dict(good_machine)],
                                  [{"peer_id": "peer-a", "name": "AmberLake",
                                    "agent_id": 9, "isLocal": False}])
    store.dashboard = type("Dash", (), {"read": lambda self, path: duplicate_machines})()
    with pytest.raises(ToolError) as exc:
        store.send_message(_send_args(key="dup-machine", machine="peer-a", expected=9))
    assert exc.value.code == "peer_unavailable_or_stale"

    conflicting_rows = snapshot([good_machine], [
        {"peer_id": "peer-a", "name": "AmberLake", "agent_id": 9, "isLocal": False},
        {"peer_id": "peer-a", "name": "AmberLake", "agent_id": 10, "isLocal": False},
    ])
    store.dashboard = type("Dash", (), {"read": lambda self, path: conflicting_rows})()
    with pytest.raises(ToolError) as exc:
        store.send_message(_send_args(key="dup-agent", machine="peer-a", expected=9))
    assert exc.value.code == "recipient_changed"

    retired_duplicate = snapshot([good_machine], [
        {"peer_id": "peer-a", "name": "AmberLake", "agent_id": 9, "isLocal": False},
        {"peer_id": "peer-a", "name": "AmberLake", "agent_id": 9, "isLocal": False,
         "retired": True},
    ])
    store.dashboard = type("Dash", (), {"read": lambda self, path: retired_duplicate})()
    with pytest.raises(ToolError) as exc:
        store.send_message(_send_args(key="retired-agent", machine="peer-a", expected=9))
    assert exc.value.code == "recipient_unavailable"
    assert runtime.sent == []


def test_sqlite_wal_and_batched_outbox_and_ack_commits(tmp_path):
    root, profile_path, profile, connection = _profile_files(tmp_path)
    runtime = StubRuntime(profile, connection)
    runtime.inbox = [make_message(i) for i in range(1, 21)]
    broker = RecordingBroker()
    store = _store(tmp_path, profile, connection, runtime, event_broker=broker)
    with sqlite3.connect(store.path) as db:
        assert db.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    calls = []
    original = store.transaction

    @contextmanager
    def counted():
        calls.append(1)
        with original() as db:
            yield db

    store.transaction = counted
    summary = store.sync_inbox()
    assert summary["new_messages"] == 20
    assert len(broker.events) == 20
    assert sorted(runtime.ack_calls) == list(range(1, 21))
    assert len(calls) == 3


def test_read_only_queries_do_not_open_write_transactions(tmp_path):
    root, profile_path, profile, connection = _profile_files(tmp_path)
    runtime = StubRuntime(profile, connection)
    store = _store(tmp_path, profile, connection, runtime)

    def fail_write():
        raise AssertionError("read query must not use BEGIN IMMEDIATE")

    store.transaction = fail_write
    assert store.send_budget()["per_minute"]["limit"] == 5
    counts = store.status_counts()
    assert counts["gap_count"] == 0 and counts["ack_pending_count"] == 0
    assert store.read_inbox()["messages"] == []


def test_existing_unpinned_database_with_data_is_rejected(tmp_path):
    root, profile_path, profile, connection = _profile_files(tmp_path)
    state = private_dir(tmp_path / "state")
    db_path = state / "dot-mail.sqlite3"
    db = sqlite3.connect(db_path)
    try:
        db.execute("CREATE TABLE sync_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        db.execute("INSERT INTO sync_meta VALUES('last_persisted_message_id', '5')")
        db.commit()
    finally:
        db.close()
    db_path.chmod(0o600)
    runtime = StubRuntime(profile, connection)
    with pytest.raises(ToolError) as exc:
        DotMailStore(state, profile, runtime, connection=connection)
    assert exc.value.code == "dot_state_authority_mismatch"
    assert "explicit migration" in str(exc.value)
    with sqlite3.connect(db_path) as check:
        assert check.execute(
            "SELECT count(*) FROM sync_meta WHERE key='authority_pin'").fetchone()[0] == 0


def test_concurrent_empty_database_initialization_rejects_conflicting_identity(tmp_path):
    root = private_dir(tmp_path / "root")
    connection = connection_profile(root)
    state = private_dir(tmp_path / "shared-state")
    profile_a = {
        "name": "DotAlpha", "agent_id": 11, "project_key": PROJECT,
        "connection": str(root / "connection.json"),
        "lock_path": str(root / "alpha.lock"),
    }
    profile_b = {
        "name": "DotBeta", "agent_id": 12, "project_key": PROJECT,
        "connection": str(root / "connection.json"),
        "lock_path": str(root / "beta.lock"),
    }
    path_a = root / "alpha-binding.json"
    path_b = root / "beta-binding.json"
    write_binding_profile(path_a, **profile_a)
    write_binding_profile(path_b, **profile_b)
    loaded_a = load_binding(path_a)
    loaded_b = load_binding(path_b)
    barrier = threading.Barrier(2)

    def open_store(loaded):
        runtime = StubRuntime(loaded, connection)
        barrier.wait()
        return DotMailStore(state, loaded, runtime, connection=connection)

    with ThreadPoolExecutor(2) as workers:
        futures = [workers.submit(open_store, loaded_a), workers.submit(open_store, loaded_b)]
        opened = []
        errors = []
        for future in futures:
            try:
                opened.append(future.result())
            except ToolError as exc:
                errors.append(exc.code)
    try:
        assert len(opened) == 1 and errors == ["dot_state_authority_mismatch"]
        with sqlite3.connect(state / "dot-mail.sqlite3") as db:
            pin = json.loads(db.execute(
                "SELECT value FROM sync_meta WHERE key='authority_pin'").fetchone()[0])
        assert pin["name"] == opened[0].profile["name"]
        assert pin["agent_id"] == opened[0].profile["agent_id"]
    finally:
        for store in opened:
            store.close()


@pytest.mark.parametrize("body", ["SECRET_BODY_DO_NOT_LEAK_12345", ""])
def test_outbox_omits_body_but_read_inbox_preserves_it(tmp_path, body):
    _, _, profile, connection = _profile_files(tmp_path)
    runtime = StubRuntime(profile, connection)
    runtime.inbox = [make_message(51, body=body, thread_id="thread-51", importance="high")]
    broker = RecordingBroker()
    store = _store(tmp_path, profile, connection, runtime, event_broker=broker)
    store.sync_inbox()
    message = store.read_inbox(message_id=51)["messages"][0]
    assert message["body_md"] == body
    expected = {k: message[k] for k in ("message_id", "from", "machine", "subject",
                                        "thread_id", "importance", "received_at")}
    assert broker.events[0][1] == dict(expected, preview="", truncated=bool(body))
    with store.read_transaction() as db:
        payload = db.execute("SELECT payload_json FROM outbox_records").fetchone()[0]
    assert "SECRET_BODY_DO_NOT_LEAK_12345" not in payload
