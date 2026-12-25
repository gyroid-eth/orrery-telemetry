"""One parent Mail per stalled turn, including restart and rearm."""
from __future__ import annotations

import json
import threading
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import pytest

from dashboard import server, turn_stalls
from _dashboard_http_fixture import dashboard_http_fixture

NOW = 1_800_000_000


@pytest.fixture(autouse=True)
def _no_tmux_server(monkeypatch):
    # Without this, a tmux server on the machine answers in place of the fixture's tmux_state.
    monkeypatch.setattr(server, "_display_tmux_identity", lambda: None)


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


def test_an_empty_scan_before_any_journal_breaks_the_two_observations(tmp_path):
    path = tmp_path / "turn-stalls.json"
    sent = []
    watcher = monitor(path, sent)
    watcher.tick([sample()], now=NOW)
    watcher.tick([], now=NOW + 10)
    assert not path.exists()
    watcher.tick([sample()], now=NOW + 20)
    assert not sent
    watcher.tick([sample()], now=NOW + 30)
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


def test_usage_limit_notice_says_continue_will_not_work_until_it_resets():
    subject, body = turn_stalls.message(sample(
        reason_code="usage_limit", reason="the last turn stopped at the usage limit",
        reset="2026-12-16 05:06 UTC"))
    assert "ChildCurie" in subject and "利用上限" in subject
    assert "上限の回復: 2026-12-16 05:06 UTC" in body
    assert "利用上限が戻るまで「続けて」と送っても" in body
    assert "別のモデルの子" in body
    assert "続けて作業させるには" not in body


def test_usage_limit_notice_without_a_recorded_reset_still_blocks_continue():
    subject, body = turn_stalls.message(sample(
        reason_code="usage_limit", reason="the last turn stopped at the usage limit"))
    assert "利用上限" in subject
    assert "上限の回復:" not in body
    assert "利用上限が戻るまで" in body and "別のモデルの子" in body
    assert "続けて作業させるには" not in body


def _row(**changes):
    row = dict(name="ChildCurie", program="claude", act_state="stalled",
               stall_at=NOW - 10, stall_reason_code="max_tokens",
               stall_reason="the last turn hit the output limit",
               parent_agent="ParentNewton")
    row.update(changes)
    return row


@pytest.fixture
def startup_monitor(monkeypatch, isolated_provider_stall_runtime):
    monkeypatch.setattr(server, "_turn_stall_startup", None)
    monkeypatch.setattr(server, "_AGENTS_REUSE", server._RosterReuse())
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", None)
    monkeypatch.setattr(server, "tmux_state",
                        lambda: {"FixtureChild": {"created": 1, "session_id": "$1", "pane_pid": 17}})
    monkeypatch.setattr(server, "_resume_registration",
                        lambda name, programs: {"agent_id": 2, "project_key": "/fixture"})
    monkeypatch.setattr(server, "_provider_stall_state", lambda name, session: None)
    try:
        yield _row(name="FixtureChild", created=1, running=True, category="agent")
    finally:
        server._stop_turn_stall_monitor()


@pytest.mark.parametrize("path", ["/api/agents?scope=live", "/api/agents?scope=live&days=30"])
def test_startup_scan_uses_the_first_http_roster(monkeypatch, startup_monitor, path):
    calls, observed = [], []
    scanned = threading.Event()
    monkeypatch.setattr(server, "_TURN_STALL_STARTUP_GRACE", 5)

    def build(history_days, **options):
        calls.append(threading.current_thread().name)
        return [startup_monitor]

    def tick(self, samples):
        observed.extend(samples)
        scanned.set()

    monkeypatch.setattr(server, "build_agents", build)
    monkeypatch.setattr(turn_stalls.Monitor, "tick", tick)
    with dashboard_http_fixture(server) as httpd:
        httpd.timeout = 5
        listener = threading.Thread(target=httpd.handle_request)
        listener.start()
        try:
            server._start_turn_stall_monitor()
            with urllib.request.urlopen(f"http://127.0.0.1:{httpd.server_port}{path}", timeout=5) as response:
                assert json.load(response)["agents"] == [startup_monitor]
            assert scanned.wait(5)
            assert len(calls) == 1 and calls[0] != "stalled-turns"
            assert [row["stall_at"] for row in observed] == [startup_monitor["stall_at"]]
        finally:
            listener.join(5)


def test_startup_scan_does_not_wait_for_all_history(monkeypatch, startup_monitor):
    startup = server._TurnStallStartup()
    history_started, release_history = threading.Event(), threading.Event()
    monkeypatch.setattr(server, "_turn_stall_startup", startup)
    monkeypatch.setattr(server, "_TURN_STALL_STARTUP_GRACE", 0)

    def build(history_days, **options):
        if history_days is None:
            history_started.set()
            assert release_history.wait(10)
        return [startup_monitor]

    monkeypatch.setattr(server, "build_agents", build)
    with dashboard_http_fixture(server) as httpd, ThreadPoolExecutor(max_workers=3) as threads:
        httpd.timeout = 5

        def read_history():
            with urllib.request.urlopen(
                f"http://127.0.0.1:{httpd.server_port}/api/agents?days=all", timeout=10
            ) as response:
                return json.load(response)

        threads.submit(httpd.handle_request)
        history = threads.submit(read_history)
        try:
            assert history_started.wait(5)
            scan = threads.submit(startup.first_rows, threading.Event())
            assert scan.result(timeout=5)[0] == [startup_monitor]
            assert not history.done()
        finally:
            release_history.set()
        assert history.result(timeout=5)["agents"] == [startup_monitor]


def test_startup_without_http_confirms_the_stop_on_the_second_scan(monkeypatch, startup_monitor):
    delivered = threading.Event()
    calls, delays, sent = [], [], []
    grace = 0.01

    class Stop(threading.Event):
        def wait(self, timeout=None):
            delays.append(timeout)
            if len(delays) == 1:
                return self.is_set()
            return super().wait(timeout)

    def build(history_days=server.HISTORY_DAYS_DEFAULT, **options):
        calls.append(history_days)
        return [startup_monitor]

    def send(row):
        sent.append((len(calls), row["stall_at"]))
        delivered.set()
        return "sent"

    monkeypatch.setattr(server, "_TURN_STALL_STARTUP_GRACE", grace)
    monkeypatch.setattr(server, "_turn_stall_stop", Stop())
    monkeypatch.setattr(server, "build_agents", build)
    monkeypatch.setattr(server, "_stalled_turn_send", send)
    server._start_turn_stall_monitor()
    assert delivered.wait(5)
    assert sent == [(2, startup_monitor["stall_at"])]
    assert calls == [server.HISTORY_DAYS_DEFAULT] * 2
    assert delays[0] == pytest.approx(server._TURN_STALL_INTERVAL - grace)


def test_first_request_joins_a_monitor_capture_that_already_started(monkeypatch, startup_monitor):
    startup = server._TurnStallStartup()
    building, joined, release = threading.Event(), threading.Event(), threading.Event()
    monkeypatch.setattr(server, "_TURN_STALL_STARTUP_GRACE", 0)
    original_wait = server.wait

    def build(history_days, **options):
        assert not building.is_set()
        building.set()
        assert release.wait(5)
        return [startup_monitor]

    def wait_for_capture(futures, *, timeout):
        if startup._answer in futures:
            joined.set()
        return original_wait(futures, timeout=timeout)

    monkeypatch.setattr(server, "build_agents", build)
    monkeypatch.setattr(server, "wait", wait_for_capture)
    with ThreadPoolExecutor(max_workers=2) as threads:
        scan = threads.submit(startup.first_rows, threading.Event())
        try:
            assert building.wait(5)
            request = threads.submit(server._roster_response_body,
                                     server._AGENTS_REUSE, server.HISTORY_DAYS_DEFAULT, "live",
                                     startup=startup)
            assert joined.wait(5)
        finally:
            release.set()
        assert scan.result(timeout=5)[0] == [startup_monitor]
        assert json.loads(request.result(timeout=5))["agents"] == [startup_monitor]


def test_shared_stall_row_does_not_belong_to_a_replaced_session(startup_monitor):
    row = {**startup_monitor, "created": 0}
    assert server._stalled_turn_samples([row]) == []


@pytest.mark.parametrize("change", [{"session_id": "$2"}, {"pane_pid": 18}, {"server_pid": "24"}])
def test_turn_skips_replacement_between_inventories_then_recovers(monkeypatch, startup_monitor, change):
    first = dict(created=1, session_id="$1", pane_pid=17, server_pid="23")
    current = {**first, **change}
    inventories = iter([first, current, current, current])
    monkeypatch.setattr(server, "_stalled_turn_tmux_state",
                        lambda: {"FixtureChild": next(inventories)})

    def build(*, defer_history):
        assert server._display_tmux_state()["FixtureChild"] == current
        return [startup_monitor]

    monkeypatch.setattr(server, "build_agents", build)
    assert server._stalled_turn_samples() == []
    [sample] = server._stalled_turn_samples()
    assert sample["generation"] == server._provider_generation(current)


@pytest.mark.parametrize("http_first", [False, True])
@pytest.mark.parametrize("change", [{}, {"session_id": "$2"}, {"pane_pid": 18},
                                    {"server_pid": "24"}, {"server_pid": "24", "pane_pid": 18}])
def test_startup_stall_belongs_to_the_first_roster_generation(monkeypatch, startup_monitor, change, http_first):
    first = dict(created=1, session_id="$1", pane_pid=17, server_pid="23")
    current = {**first, **change}
    inventories = iter([first, current, current, current])
    startup = server._TurnStallStartup()
    monkeypatch.setattr(server, "_turn_stall_startup", startup)
    monkeypatch.setattr(server, "_TURN_STALL_STARTUP_GRACE", 0)
    monkeypatch.setattr(server, "_display_tmux_identity", lambda: None)
    monkeypatch.setattr(server, "tmux_state", lambda: {"FixtureChild": next(inventories)})

    def build(history_days=server.HISTORY_DAYS_DEFAULT, **options):
        server._display_tmux_state()
        return [startup_monitor]

    monkeypatch.setattr(server, "build_agents", build)
    if http_first:
        body = server._roster_response_body(server._AGENTS_REUSE, server.HISTORY_DAYS_DEFAULT,
                                            "live", startup=startup)
        assert json.loads(body)["agents"] == [startup_monitor]
    rows, _ = startup.first_rows(threading.Event())
    monkeypatch.setattr(server, "_turn_stall_startup", None)
    samples = server._stalled_turn_samples(rows)
    assert [row["generation"] for row in samples] == ([] if change else [server._provider_generation(first)])
    assert "_turn_generation" not in startup_monitor
    assert json.loads(startup._answer.result()[2].body("live"))["agents"] == [startup_monitor]
    [recovered] = server._stalled_turn_samples()
    assert recovered["generation"] == server._provider_generation(current)
    assert list(inventories) == []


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
                        lambda tool, args, **kw: calls.append((tool, args)) or {
        "ok": True, "data": {"count": 1, "deliveries": [{"payload": {"id": 1}}], "verified_sender": True}})

    row = sample(generation=server._provider_generation(session), program="dsh")
    assert server._stalled_turn_send(row) == "sent"
    [(tool, args)] = calls
    assert tool == "send_message" and args["to"] == ["ParentNewton"]
    assert args["sender_name"] == "ChildCurie" and args["sender_token"] == "fixture-owner"
    assert "ChildCurie" in args["subject"] and "出力の上限" in args["subject"]
    assert "停止時刻:" in args["body_md"] and "続けて" in args["body_md"]
    assert "fixture-owner" not in args["body_md"]


def test_samples_carry_the_usage_limit_reset(monkeypatch):
    monkeypatch.setattr(server, "tmux_state",
                        lambda: {"ChildCurie": {"created": 1, "session_id": "s"}})
    monkeypatch.setattr(server, "build_agents", lambda *a, **k: [_row(
        stall_reason_code="usage_limit", stall_reset="2026-12-16 05:06 UTC")])
    monkeypatch.setattr(server, "_resume_registration",
                        lambda name, programs: {"agent_id": 2, "project_key": "/fixture"})
    monkeypatch.setattr(server, "_provider_capacity_now", lambda name, session: False)
    monkeypatch.setattr(server, "_provider_stall_state", lambda name, session: None)
    [found] = server._stalled_turn_samples()
    assert found["reason_code"] == "usage_limit"
    assert found["reset"] == "2026-12-16 05:06 UTC"
