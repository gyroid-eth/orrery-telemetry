from concurrent.futures import ThreadPoolExecutor
import threading

from dashboard import server
from dashboard.display_observation import SessionObservation


def _read(cache, loader, identity=lambda: "socket"):
    return cache.read(loader, identity=identity, fallback=lambda: loader()[0])


def test_concurrent_display_reads_share_and_copy():
    cache = SessionObservation()
    calls = []

    def read():
        calls.append(1)
        return {"Agent": {"pane_pid": 10}}, True

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda _: _read(cache, read), range(20)))
    assert len(calls) == 1
    results[0]["Agent"]["pane_pid"] = 99
    assert results[1]["Agent"]["pane_pid"] == 10
    assert _read(cache, read)["Agent"]["pane_pid"] == 10


def test_expiry_empty_and_invalidation_during_read():
    clock = [0.0]
    cache = SessionObservation(clock=lambda: clock[0])
    count = []

    def read():
        count.append(1)
        return {"Agent": {"pane_pid": len(count)}}, True

    assert _read(cache, read)["Agent"]["pane_pid"] == 1
    clock[0] = 1.0
    assert _read(cache, read)["Agent"]["pane_pid"] == 2
    calls = []

    def empty():
        calls.append(1)
        return {}, True

    assert _read(cache, empty) == _read(cache, empty) == {}
    assert len(calls) == 2
    entered, release = threading.Event(), threading.Event()

    def blocked():
        entered.set()
        assert release.wait(2)
        return {"Agent": {"pane_pid": 3}}, True

    cache.invalidate()
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(_read, cache, blocked)
        assert entered.wait(2)
        cache.invalidate()
        release.set()
        assert future.result()["Agent"]["pane_pid"] == 3
    assert cache._entry is None


def test_roster_and_graph_share_only_display_observation(monkeypatch):
    cache = SessionObservation()
    monkeypatch.setattr(server, "_DISPLAY_SESSION_OBSERVATION", cache)
    monkeypatch.setattr(server, "_display_tmux_identity", lambda: ("verified",))
    calls = []

    def read():
        calls.append(1)
        return {"Agent": {"pane_pid": len(calls)}}

    monkeypatch.setattr(server, "tmux_state", read)
    monkeypatch.setattr(server, "_observe_display_tmux", lambda: (read(), True))
    monkeypatch.setattr(server, "build_agents", lambda days: [
        {"name": "Agent", **server._display_tmux_state()["Agent"]}])
    monkeypatch.setattr(server, "graph_payload", lambda *args: server._display_tmux_state())
    assert server._AgentsAnswer(30).payload["agents"][0]["pane_pid"] == 1
    assert server._graph_response(4, False, False)["Agent"]["pane_pid"] == 1
    assert len(calls) == 1
    # Non-display paths (especially mutations) never use the display memo.
    assert server._display_tmux_state()["Agent"]["pane_pid"] == 2
    server.invalidate_display_reuse()
    assert server._AgentsAnswer(30).payload["agents"][0]["pane_pid"] == 3


def test_endpoint_switch_and_unverified_identity_never_reuse(monkeypatch):
    cache = SessionObservation(ttl=60)
    endpoint = ["A"]
    calls = []

    def read():
        calls.append(endpoint[0])
        return {str(endpoint[0]): {"pane_pid": len(calls)}}

    monkeypatch.setattr(server, "_DISPLAY_SESSION_OBSERVATION", cache)
    monkeypatch.setattr(server, "_display_tmux_identity", lambda: endpoint[0])
    monkeypatch.setattr(server, "tmux_state", read)
    monkeypatch.setattr(server, "_observe_display_tmux", lambda: (read(), True))
    with server._display_observation_scope():
        assert set(server._display_tmux_state()) == {"A"}
        assert set(server._display_tmux_state()) == {"A"}
        endpoint[0] = "B"
        assert set(server._display_tmux_state()) == {"B"}
        endpoint[0] = None
        assert set(server._display_tmux_state()) == {"None"}
        assert set(server._display_tmux_state()) == {"None"}
    assert calls == ["A", "B", None, None]


def test_endpoint_changes_during_observation_discard_mixed_snapshot():
    cache = SessionObservation(ttl=60)
    endpoint = ["A"]
    calls = []

    def read():
        current = endpoint[0]
        calls.append(current)
        if current == "A":
            endpoint[0] = "B"
        return {current: {}}, True

    assert _read(cache, read, lambda: endpoint[0]) == {"B": {}}
    assert _read(cache, read, lambda: endpoint[0]) == {"B": {}}
    assert calls == ["A", "B"]


def test_identity_rechecks_socket_and_transport_admission(monkeypatch):
    from types import SimpleNamespace
    key = ("/hooks", None, "/socket", 123, 0)
    transport = SimpleNamespace(path="/socket", identity=(1, 2), server_pid=123)
    consumer = SimpleNamespace(transport=transport)
    monkeypatch.setattr(server, "_tmux_consumer_key", lambda: key)
    monkeypatch.setattr(server, "_legacy_tmux_consumer", lambda: consumer)
    monkeypatch.setattr(server, "_consumer_still_current", lambda _: True)
    assert server._display_tmux_identity() == (key, (1, 2), 123)
    monkeypatch.setattr(server, "_consumer_still_current", lambda _: False)
    assert server._display_tmux_identity() is None

    def refused():
        raise RuntimeError("refused")
    monkeypatch.setattr(server, "_legacy_tmux_consumer", refused)
    assert server._display_tmux_identity() is None
