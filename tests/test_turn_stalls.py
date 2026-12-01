"""One parent Mail per stalled turn, including restart and rearm."""
from __future__ import annotations

import json

import pytest

from dashboard import server, turn_stalls

NOW = 1_800_000_000


def sample(**changes):
    row = dict(name="ChildCurie", parent="ParentNewton", generation="101:$1:17",
               program="claude", agent_id=2, project_key="/fixture",
               stall_at=NOW - 10, reason_code="max_tokens",
               reason="the last turn hit the output limit")
    row.update(changes)
    return row


def monitor(path, sent):
    return turn_stalls.Monitor(path, lambda row: sent.append(row) or "sent")


def test_same_stall_is_sent_once_and_a_new_stall_rearms(tmp_path):
    sent = []
    watcher = monitor(tmp_path / "turn-stalls.json", sent)
    for second in (0, 10, 20):
        watcher.tick([sample()], now=NOW + second)
    assert len(sent) == 1
    # The child moved on and stopped again: a new terminal timestamp.
    watcher.tick([sample(stall_at=NOW + 40)], now=NOW + 50)
    watcher.tick([sample(stall_at=NOW + 40)], now=NOW + 60)
    assert len(sent) == 2


def test_a_new_generation_does_not_reannounce_the_same_stop(tmp_path):
    sent = []
    watcher = monitor(tmp_path / "turn-stalls.json", sent)
    watcher.tick([sample()], now=NOW)
    watcher.tick([sample()], now=NOW + 10)
    assert len(sent) == 1
    # Same turn end, new harness process and new registration id.
    watcher.tick([sample(generation="202:$2:99", agent_id=7)], now=NOW + 20)
    watcher.tick([sample(generation="202:$2:99", agent_id=7)], now=NOW + 30)
    assert len(sent) == 1


def test_one_observation_does_not_send(tmp_path):
    sent = []
    watcher = monitor(tmp_path / "turn-stalls.json", sent)
    watcher.tick([sample()], now=NOW)
    assert not sent
    watcher.tick([sample()], now=NOW + 10)
    assert len(sent) == 1


def test_restart_does_not_send_the_same_stall_again(tmp_path):
    path = tmp_path / "turn-stalls.json"
    sent = []
    first = monitor(path, sent)
    first.tick([sample()], now=NOW)
    first.tick([sample()], now=NOW + 10)
    assert len(sent) == 1
    second = monitor(path, sent)
    second.tick([sample()], now=NOW + 100)
    second.tick([sample()], now=NOW + 110)
    assert len(sent) == 1
    second.tick([sample(stall_at=NOW + 200)], now=NOW + 210)
    second.tick([sample(stall_at=NOW + 200)], now=NOW + 220)
    assert len(sent) == 2


def test_a_failed_delivery_is_retried_once(tmp_path):
    path = tmp_path / "turn-stalls.json"
    sent, results = [], iter(("failed", "sent"))
    watcher = turn_stalls.Monitor(path, lambda row: sent.append(row) or next(results))
    watcher.tick([sample()], now=NOW)
    watcher.tick([sample()], now=NOW + 10)
    assert len(sent) == 1
    watcher.tick([sample()], now=NOW + 20)
    assert len(sent) == 1  # still inside the retry delay
    watcher.tick([sample()], now=NOW + 80)
    watcher.tick([sample()], now=NOW + 90)
    assert len(sent) == 2
    saved = json.loads(path.read_text())
    row = list(saved["events"].values())[0]
    assert (row["attempts"], row["notification_status"]) == (2, "sent")


def test_an_unknown_delivery_is_not_retried(tmp_path):
    path = tmp_path / "turn-stalls.json"
    sent = []
    watcher = turn_stalls.Monitor(path, lambda row: sent.append(row) or "delivery_unknown")
    watcher.tick([sample()], now=NOW)
    watcher.tick([sample()], now=NOW + 10)
    watcher.tick([sample()], now=NOW + 100)
    assert len(sent) == 1


def test_parentless_stall_is_recorded_without_mail(tmp_path):
    path = tmp_path / "turn-stalls.json"
    sent = []
    watcher = monitor(path, sent)
    watcher.tick([sample(parent="")], now=NOW)
    watcher.tick([sample(parent="")], now=NOW + 10)
    assert not sent
    saved = json.loads(path.read_text())
    assert list(saved["events"].values())[0]["notification_status"] == "no_parent"
    # A late parent must not turn the recorded episode into a second decision.
    monitor(path, sent).tick([sample()], now=NOW + 10)
    assert not sent


def test_message_names_the_child_reason_time_and_resume():
    subject, body = turn_stalls.message(sample())
    assert "ChildCurie" in subject and "出力の上限" in subject
    assert "2027-01-15T16:59:50+09:00" in body  # NOW - 10 in JST
    assert "the last turn hit the output limit" in body
    assert "続けて" in body


def _row(**changes):
    row = dict(name="ChildCurie", program="claude", act_state="stalled",
               stall_at=NOW - 10, stall_reason_code="max_tokens",
               stall_reason="the last turn hit the output limit",
               parent_agent="ParentNewton")
    row.update(changes)
    return row


def test_samples_skip_a_stop_the_capacity_monitor_already_claimed(monkeypatch):
    monkeypatch.setattr(server, "tmux_state", lambda: {"ChildCurie": {"created": 1, "session_id": "s"}})
    monkeypatch.setattr(server, "build_agents", lambda *a, **k: [_row()])
    monkeypatch.setattr(server, "_resume_registration",
                        lambda name, programs: {"agent_id": 2, "project_key": "/fixture"})
    monkeypatch.setattr(server, "_provider_stall_state",
                        lambda name, session: {"phase": "candidate", "first_seen": NOW - 5})
    assert server._stalled_turn_samples() == []


def test_samples_skip_a_pane_that_still_shows_capacity(monkeypatch):
    monkeypatch.setattr(server, "tmux_state", lambda: {"ChildCurie": {"created": 1, "session_id": "s"}})
    monkeypatch.setattr(server, "build_agents", lambda *a, **k: [_row(program="codex")])
    monkeypatch.setattr(server, "_resume_registration",
                        lambda name, programs: {"agent_id": 2, "project_key": "/fixture"})
    monkeypatch.setattr(server, "_provider_capacity_now", lambda name, session: True)
    monkeypatch.setattr(server, "_provider_stall_state", lambda name, session: None)
    assert server._stalled_turn_samples() == []


def test_capacity_send_defers_only_to_a_sent_turn_claim(monkeypatch):
    calls = []
    monkeypatch.setattr(server, "_child_observation_mail",
                        lambda *args, **kwargs: calls.append(args) or "sent")
    row = {"name": "ChildCurie"}
    monkeypatch.setattr(turn_stalls, "claimed",
                        lambda path, name, at, window: {"notification_status": "sent"})
    assert server._provider_stall_send(row, {"since": NOW - 5, "error": "capacity", "event_id": "e"}) == "sent"
    assert calls == []
    # An unknown delivery may have been lost; the capacity notice must still try.
    monkeypatch.setattr(turn_stalls, "claimed",
                        lambda path, name, at, window: {"notification_status": "delivery_unknown"})
    assert server._provider_stall_send(row, {"since": NOW - 5, "error": "capacity", "event_id": "e"}) == "sent"
    assert len(calls) == 1


def test_samples_skip_a_capacity_mail_for_the_same_stop(monkeypatch):
    monkeypatch.setattr(server, "tmux_state", lambda: {"ChildCurie": {"created": 1, "session_id": "s"}})
    monkeypatch.setattr(server, "build_agents", lambda *a, **k: [_row()])
    monkeypatch.setattr(server, "_resume_registration",
                        lambda name, programs: {"agent_id": 2, "project_key": "/fixture"})
    monkeypatch.setattr(server, "_provider_capacity_now", lambda name, session: False)
    monkeypatch.setattr(server, "_provider_stall_state",
                        lambda name, session: {"since": NOW - 5, "notification_status": "sent"})
    assert server._stalled_turn_samples() == []


def test_samples_keep_a_new_stall_after_an_older_capacity_mail(monkeypatch):
    monkeypatch.setattr(server, "tmux_state", lambda: {"ChildCurie": {"created": 1, "session_id": "s"}})
    monkeypatch.setattr(server, "build_agents", lambda *a, **k: [_row()])
    monkeypatch.setattr(server, "_resume_registration",
                        lambda name, programs: {"agent_id": 2, "project_key": "/fixture"})
    monkeypatch.setattr(server, "_provider_capacity_now", lambda name, session: False)
    monkeypatch.setattr(server, "_provider_stall_state",
                        lambda name, session: {"since": NOW - 30, "notification_status": "sent"})
    [found] = server._stalled_turn_samples()
    assert found["parent"] == "ParentNewton" and found["stall_at"] == NOW - 10


def test_stalled_mail_goes_to_the_parent_with_name_reason_and_time(tmp_path, monkeypatch):
    state_dir = tmp_path / "child-agents"
    state_dir.mkdir()
    state = state_dir / "ChildCurie.json"
    state.write_text(json.dumps(dict(
        agent_id=2, agent_name="ChildCurie", project_key="/fixture", program="dsh",
        launch_origin="child", parent_agent="ParentNewton",
        registration_token="fixture-owner")))
    state.chmod(0o600)
    token = tmp_path / "agent_token_ChildCurie"
    token.write_text("fixture-owner")
    token.chmod(0o600)
    session = dict(created=101, session_id="$1", pane_pid=17)
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(server, "tmux_state", lambda: {"ChildCurie": session})
    monkeypatch.setattr(server, "_tmux", lambda argv: "PARENT_AGENT=ParentNewton\n")
    monkeypatch.setattr(server, "_resume_registration", lambda name, programs: {
        "agent_id": 2 if name == "ChildCurie" else 1, "project_key": "/fixture"})
    calls = []
    monkeypatch.setattr(server, "_mcp_call",
                        lambda tool, args, **kw: calls.append((tool, args)) or {"ok": True})

    row = sample(generation=server._provider_generation(session), program="dsh")
    assert server._stalled_turn_send(row) == "sent"
    [(tool, args)] = calls
    assert tool == "send_message" and args["to"] == ["ParentNewton"]
    assert args["sender_name"] == "ChildCurie" and args["sender_token"] == "fixture-owner"
    assert "ChildCurie" in args["subject"] and "出力の上限" in args["subject"]
    assert "停止時刻:" in args["body_md"] and "続けて" in args["body_md"]
    assert "fixture-owner" not in args["body_md"]
