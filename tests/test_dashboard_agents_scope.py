"""`/api/agents?scope=live`: the live roster without the 30-day history.

A live-roster client polls /api/agents every 3 s and shows only the live rows
(running, or category "agent", never warm-up) -- about 3 % of a 30-day answer
of half a megabyte. `scope=live` returns those rows unchanged plus `retired`,
the names the full answer marks retired, which such a client uses to unpin.
Without `scope` the answer is the full one, with additive scope metadata, for the
DECK, the installer, the self-test and every other client.

Both scopes use the same capture queue for a history window. A live request
and a full request that share a queued capture each get their own shape.
"""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from dashboard import display_cache, server

ROWS = [
    {"name": "LiveWorker", "category": "agent", "running": True, "act_state": "work",
     "task": "パーサーを直す", "extra": {"nested": [1]}},
    {"name": "LiveWaiter", "category": "agent", "running": True, "act_state": "wait"},
    {"name": "AliveButRetired", "category": "agent", "running": True, "retired_but_alive": True},
    {"name": "LiveSelftest", "category": "agent", "running": True, "program": "agentstack-selftest"},
    {"name": "RunningUnnamed", "category": "unnamed", "running": True},
    {"name": "Warming", "category": "warmup", "running": True},
    {"name": "Finished", "category": "finished", "running": False},
    {"name": "Gone", "category": "gone", "running": False},
    {"name": "OldOne", "category": "retired", "running": False},
    {"name": "OldSelftest", "category": "retired", "running": False, "program": "agentstack-selftest"},
]
LIVE = ["LiveWorker", "LiveWaiter", "AliveButRetired", "LiveSelftest", "RunningUnnamed"]
RETIRED = ["OldOne", "OldSelftest"]


@pytest.fixture
def roster(monkeypatch):
    calls = []

    def fake_build_agents(history_days=server.HISTORY_DAYS_DEFAULT, **kwargs):
        calls.append(history_days)
        time.sleep(fake_build_agents.delay)
        return json.loads(json.dumps(ROWS))  # a fresh list each computation

    fake_build_agents.delay = 0.0
    monkeypatch.setattr(server, "build_agents", fake_build_agents)
    server.invalidate_display_reuse()
    return fake_build_agents, calls


@pytest.fixture
def http():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield lambda path: urllib.request.urlopen(
            f"http://127.0.0.1:{httpd.server_port}{path}", timeout=30).read()
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_without_scope_preserves_full_rows_and_declares_project_metadata(roster, http):
    payload = json.loads(http("/api/agents"))
    assert payload == {"ts": payload["ts"], "history_days": server.HISTORY_DAYS_DEFAULT,
                       "project_key": server._project_key() or None, "agents": ROWS,
                       "scope_mode": "project"}


@pytest.mark.parametrize("scope", ["", "all", "LIVE", "live2"])
def test_other_scopes_are_the_full_answer(roster, http, scope):
    assert json.loads(http(f"/api/agents?scope={scope}"))["agents"] == ROWS


def test_live_scope_keeps_the_live_rows_whole_and_lists_the_retired(roster, http):
    payload = json.loads(http("/api/agents?scope=live"))
    assert payload["scope"] == "live"
    assert payload["scope_mode"] == "project"
    assert [row["name"] for row in payload["agents"]] == LIVE
    assert payload["agents"] == [row for row in ROWS if row["name"] in LIVE]  # every field kept
    assert payload["retired"] == RETIRED
    assert payload["history_days"] == server.HISTORY_DAYS_DEFAULT


def test_live_rows_match_the_clients_own_filter(roster, http):
    """The filter a live-roster client applied to the full answer itself."""
    full = json.loads(http("/api/agents"))["agents"]
    client = [r for r in full if (r.get("running") or r.get("category") == "agent")
               and r.get("category") != "warmup"]
    assert json.loads(http("/api/agents?scope=live"))["agents"] == client


def test_retired_follows_the_history_window(roster, http):
    payload = json.loads(http("/api/agents?scope=live&days=7"))
    assert payload["history_days"] == 7.0
    assert roster[1][-1] == 7.0


@pytest.mark.parametrize("query", ["name=", "name=LiveWorker&name=Gone"])
def test_a_name_that_is_empty_or_repeated_is_refused(roster, http, query):
    with pytest.raises(urllib.error.HTTPError) as refused:
        http(f"/api/agents?{query}")
    assert refused.value.code == 400
    assert not roster[1]


@pytest.mark.parametrize("order", [("live", "full", "live"), ("full", "live", "full")])
def test_live_and_full_waiting_together_each_get_their_shape(roster, http, order, monkeypatch):
    """Live and full do not block each other; same-scope followers still coalesce."""
    _, calls = roster
    entered, gate = threading.Event(), threading.Event()
    real_build = server.build_agents
    reuse = server._RosterReuse()
    wait = reuse._ready.wait
    joined = threading.Semaphore(0)

    def observe_wait(*, timeout):
        joined.release()
        return wait(timeout=timeout)

    monkeypatch.setattr(server, "_AGENTS_REUSE", reuse)
    monkeypatch.setattr(reuse._ready, "wait", observe_wait)

    def first_one_blocks(history_days=server.HISTORY_DAYS_DEFAULT, **kwargs):
        if not entered.is_set():
            entered.set()
            assert gate.wait(10)
        return real_build(history_days, **kwargs)

    monkeypatch.setattr(server, "build_agents", first_one_blocks)
    results = {}

    def ask(index, scope):
        path = "/api/agents?scope=live" if scope == "live" else "/api/agents"
        results[index] = (scope, json.loads(http(path)))

    threads = [threading.Thread(target=ask, args=(i, s)) for i, s in enumerate(order)]
    started = []
    try:
        threads[0].start()
        started.append(threads[0])
        assert entered.wait(10)  # the first computation is running
        threads[1].start()
        started.append(threads[1])
        threads[1].join(10)
        assert not threads[1].is_alive(), "the other scope should not wait behind the blocked scope"
        threads[2].start()
        started.append(threads[2])
        assert joined.acquire(timeout=10)  # same-scope follower waits for the next capture
    finally:
        # Even when a wait above fails, no request is left behind.
        gate.set()
        for thread in started:
            thread.join(10)
        assert not [t for t in started if t.is_alive()], "a request thread is still running"
    assert len(results) == 3
    for scope, payload in results.values():
        if scope == "live":
            assert payload["scope"] == "live" and [r["name"] for r in payload["agents"]] == LIVE
        else:
            assert "scope" not in payload and payload["agents"] == ROWS
    assert len(calls) == 3


def test_different_windows_do_not_share(roster, http):
    build, calls = roster
    build.delay = 0.2
    out = {}
    threads = [threading.Thread(target=lambda d=d: out.__setitem__(d, json.loads(
        http(f"/api/agents?scope=live&days={d}")))) for d in ("7", "30")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert out["7"]["history_days"] == 7.0 and out["30"]["history_days"] == 30.0
    assert sorted(calls) == [7.0, 30.0]


def test_the_shared_payload_is_not_changed_by_a_projection():
    answer = server._AgentsAnswer.__new__(server._AgentsAnswer)
    answer.payload = {"ts": 1, "history_days": 30.0, "project_key": "/fixture/project",
                      "agents": json.loads(json.dumps(ROWS))}
    answer._lock = threading.Lock()
    answer._bodies = {}
    answer.body("live")
    assert answer.payload["agents"] == ROWS
    assert json.loads(answer.body(""))["agents"] == ROWS
    assert answer.body("live") is answer.body("live")  # written once per scope


def test_deferred_full_serialization_does_not_block_live_followers(monkeypatch):
    live = {"name": "Live", "category": "agent", "running": True}
    old = {"name": "Old", "category": "retired", "running": False}
    entered, release, live_done = threading.Event(), threading.Event(), threading.Event()
    calls = []

    def complete():
        calls.append(1)
        entered.set()
        assert release.wait(5)
        return [live, dict(old, history_binding="bound")]

    monkeypatch.setattr(server, "build_agents",
                        lambda *args, **kwargs: server._DeferredAgentRows([live, old], complete))
    answer = server._AgentsAnswer(None, True)
    full = []
    small = []

    def read_live():
        small.append(json.loads(answer.body("live")))
        live_done.set()

    threads = [threading.Thread(target=lambda: full.append(json.loads(answer.body(""))))
               for _ in range(2)]
    follow = threading.Thread(target=read_live)
    threads[0].start()
    try:
        assert entered.wait(5)
        threads[1].start()
        follow.start()
        assert live_done.wait(2)
        assert small[0]["agents"] == [live]
        assert small[0]["retired"] == ["Old"]
    finally:
        release.set()
        for thread in (*threads, follow):
            if thread.ident is not None:
                thread.join(5)
    assert calls == [1]
    assert len(full) == 2
    assert full[0] == full[1]
    assert full[0]["agents"] == [live, dict(old, history_binding="bound")]


def test_http_retries_deferred_projection_invalidated_by_state_change(monkeypatch, http):
    from concurrent.futures import ThreadPoolExecutor
    entered, release = threading.Event(), threading.Event()
    old = {"name": "Old", "category": "retired", "running": False}
    new = {"name": "New", "category": "agent", "running": True}
    generation = [0]

    def complete():
        entered.set()
        assert release.wait(5)
        return [dict(old, history_binding="bound")]

    def build(*args, **kwargs):
        if generation[0] == 0:
            return server._DeferredAgentRows([old], complete)
        return [new]

    monkeypatch.setattr(server, "_INSTANCE_SCOPE", None)
    monkeypatch.setattr(server, "build_agents", build)
    monkeypatch.setattr(server, "_AGENTS_REUSE", server._DisplayReuse(60))
    live = json.loads(http("/api/agents?scope=live"))
    assert live["retired"] == ["Old"]
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(http, "/api/agents")
        try:
            assert entered.wait(5)
            generation[0] = 1
            server.invalidate_display_reuse()
            assert json.loads(http("/api/agents?scope=live"))["agents"] == [new]
        finally:
            release.set()
        assert json.loads(future.result(timeout=5))["agents"] == [new]


def test_http_full_follower_times_out_while_history_enrichment_continues(monkeypatch, http):
    from concurrent.futures import ThreadPoolExecutor

    entered, release = threading.Event(), threading.Event()
    old = {"name": "Old", "category": "retired", "running": False}
    enriched = dict(old, history_binding="bound")

    def complete():
        entered.set()
        assert release.wait(5)
        return [enriched]

    monkeypatch.setattr(server, "_INSTANCE_SCOPE", None)
    monkeypatch.setattr(server, "build_agents",
                        lambda *args, **kwargs: server._DeferredAgentRows([old], complete))
    reuse = server._DisplayReuse(60)
    monkeypatch.setattr(reuse, "WAIT_LIMIT", 0.1)
    monkeypatch.setattr(server, "_AGENTS_REUSE", reuse)
    assert json.loads(http("/api/agents?scope=live"))["retired"] == ["Old"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        leader = pool.submit(http, "/api/agents")
        try:
            assert entered.wait(5)
            follower = pool.submit(http, "/api/agents")
            with pytest.raises(urllib.error.HTTPError) as caught:
                follower.result(timeout=2)
            with caught.value as response:
                assert response.code == 503
                assert response.headers["Retry-After"] == "1"
                assert json.load(response) == {"error": "busy", "retry": True}
            assert not leader.done()
        finally:
            release.set()
        assert json.loads(leader.result(timeout=5))["agents"] == [enriched]


def test_http_roster_retry_uses_the_original_wait_deadline(monkeypatch, http):
    from concurrent.futures import ThreadPoolExecutor

    now = [100.0]
    timeouts = []
    entered, release = threading.Event(), threading.Event()
    old = {"name": "Old", "category": "retired", "running": False}
    new = {"name": "New", "category": "agent", "running": True}
    real_wait = display_cache.wait
    refresh = None

    def complete():
        nonlocal refresh
        now[0] += 4.0
        server.invalidate_display_reuse()
        refresh = pool.submit(http, "/api/agents")
        assert entered.wait(5)
        return [old]

    def build(*args, **kwargs):
        if now[0] == 100.0:
            return server._DeferredAgentRows([old], complete)
        entered.set()
        assert release.wait(5)
        return [new]

    def expire_pending_wait(futures, *, timeout):
        if not futures[0].done():
            timeouts.append(timeout)
            timeout = 0  # Simulate expiry while the new computation is pending.
        return real_wait(futures, timeout=timeout)

    monkeypatch.setattr(server.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(server, "_INSTANCE_SCOPE", None)
    monkeypatch.setattr(server, "_AGENTS_REUSE", server._DisplayReuse(60))
    monkeypatch.setattr(server, "build_agents", build)
    monkeypatch.setattr(display_cache, "wait", expire_pending_wait)
    assert json.loads(http("/api/agents?scope=live"))["retired"] == ["Old"]

    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            with pytest.raises(urllib.error.HTTPError) as caught:
                http("/api/agents")
            with caught.value as response:
                assert response.code == 503
                assert response.headers["Retry-After"] == "1"
            assert timeouts == [26.0]
        finally:
            release.set()
        assert json.loads(refresh.result(timeout=5))["agents"] == [new]
