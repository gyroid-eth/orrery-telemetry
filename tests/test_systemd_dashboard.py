from contextlib import nullcontext
from types import SimpleNamespace
import threading

import pytest

from dashboard import server, systemd_dashboard
from _dashboard_http_fixture import dashboard_http_fixture


def test_ready_checks_dashboard_without_collecting_the_roster(
    monkeypatch, isolated_provider_stall_runtime,
):
    scope_checks = []

    def check_scope():
        scope_checks.append(True)
        return {"scope_mode": "instance", "mail_instance_id": "fixture-instance"}

    def build_agents(*args, **kwargs):
        pytest.fail("dashboard readiness requested the agent roster")

    monkeypatch.setattr(server, "GLOBAL_MODE", False)
    monkeypatch.setattr(server, "FRESH_MODE", False)
    monkeypatch.setattr(server, "_roster_scope", check_scope)
    monkeypatch.setattr(server, "build_agents", build_agents)
    with dashboard_http_fixture(server) as httpd:
        httpd.timeout = 5
        worker = threading.Thread(target=httpd.handle_request)
        worker.start()
        try:
            assert systemd_dashboard.wait_dashboard_ready(httpd.server_port)
        finally:
            worker.join(5)
        assert scope_checks == [True]


def test_ready_retries_and_allows_a_response_over_one_second(monkeypatch):
    now = 0.0
    attempts = []

    def sleep(seconds):
        nonlocal now
        now += seconds

    def open_version(url, *, timeout):
        assert url == "http://127.0.0.1:12345/api/version"
        attempts.append(timeout)
        if len(attempts) == 1:
            raise ConnectionRefusedError("dashboard still starting")
        assert timeout >= 2.8
        sleep(2.8)
        return nullcontext(SimpleNamespace(status=200))

    monkeypatch.setattr(systemd_dashboard, "time", SimpleNamespace(monotonic=lambda: now, sleep=sleep))
    monkeypatch.setattr(systemd_dashboard.urllib.request, "urlopen", open_version)
    assert systemd_dashboard.wait_dashboard_ready(12345)
    assert len(attempts) == 2


def test_ready_clips_the_last_attempt_and_pause_to_the_deadline(monkeypatch, capsys):
    now = 0.0
    attempts, pauses = [], []

    def sleep(seconds):
        nonlocal now
        pauses.append(seconds)
        now += seconds

    def fail_probe(url, *, timeout):
        nonlocal now
        attempts.append(timeout)
        now += min(4.8, timeout)
        raise TimeoutError("timed out")

    monkeypatch.setattr(systemd_dashboard, "time", SimpleNamespace(monotonic=lambda: now, sleep=sleep))
    monkeypatch.setattr(systemd_dashboard.urllib.request, "urlopen", fail_probe)
    assert not systemd_dashboard.wait_dashboard_ready(12345)
    assert attempts == pytest.approx([5, 5, 4.9])
    assert pauses == pytest.approx([0.25, 0.25, 0.1])
    assert now == pytest.approx(15)
    assert "dashboard health check failed: timed out" in capsys.readouterr().err
