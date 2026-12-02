"""Only display forecasts may reuse the screen relay interpreter probe."""
from __future__ import annotations

import json
import subprocess
import threading
import time
from unittest.mock import Mock

import pytest

from hooks import child_tools, screen_state


@pytest.fixture(autouse=True)
def clear_probe_cache(monkeypatch):
    screen_state._PROBE_CACHE.clear()
    monkeypatch.delenv("AGENTSTACK_FRESH_PYTHON", raising=False)
    monkeypatch.delenv("AGENTSTACK_MAIL_ENROLL_BIN", raising=False)
    monkeypatch.delenv("AGENTSTACK_MAIL_ENV", raising=False)


def _fake_python(tmp_path, name="fake-python"):
    path = tmp_path / name
    path.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    path.chmod(0o755)
    return str(path)


def _runner(monkeypatch, calls, *, fail_after=None, delay=0.0):
    def run(command, **_kwargs):
        calls.append(command)
        if delay:
            time.sleep(delay)
        code = 1 if fail_after is not None and len(calls) > fail_after else 0
        return subprocess.CompletedProcess(command, code)

    monkeypatch.setattr(screen_state.subprocess, "run", run)


def test_display_rows_share_one_probe_within_the_ttl(monkeypatch, tmp_path):
    python = _fake_python(tmp_path)
    monkeypatch.setenv("AGENTSTACK_SCREEN_PYTHON", python)
    calls = []
    _runner(monkeypatch, calls)

    for _ in range(9):  # a roster with nine screen rows
        assert screen_state._python(None, allow_cached=True) == python
    assert len(calls) == 1


def test_permission_path_probes_even_when_the_cache_is_warm(monkeypatch, tmp_path):
    python = _fake_python(tmp_path)
    monkeypatch.setenv("AGENTSTACK_SCREEN_PYTHON", python)
    calls = []
    _runner(monkeypatch, calls)

    assert screen_state._python(None, allow_cached=True) == python
    assert screen_state._python(None, allow_cached=False) == python
    assert screen_state._python(None, allow_cached=False) == python
    assert len(calls) == 3


def test_a_broken_interpreter_is_refused_on_the_permission_path(monkeypatch, tmp_path):
    python = _fake_python(tmp_path)
    monkeypatch.setenv("AGENTSTACK_SCREEN_PYTHON", python)
    calls = []
    _runner(monkeypatch, calls, fail_after=1)

    assert screen_state._python(None, allow_cached=True) == python
    with pytest.raises(screen_state.ScreenStateError):
        screen_state._python(None, allow_cached=False)


def test_changed_candidate_or_environment_is_probed_again(monkeypatch, tmp_path):
    first = _fake_python(tmp_path, "python-a")
    second = _fake_python(tmp_path, "python-b")
    calls = []
    _runner(monkeypatch, calls)
    monkeypatch.setenv("AGENTSTACK_SCREEN_PYTHON", first)
    assert screen_state._python(None, allow_cached=True) == first
    monkeypatch.setenv("AGENTSTACK_SCREEN_PYTHON", second)
    assert screen_state._python(None, allow_cached=True) == second
    assert len(calls) == 2


def test_concurrent_display_rows_do_not_overlap_probes(monkeypatch, tmp_path):
    python = _fake_python(tmp_path)
    monkeypatch.setenv("AGENTSTACK_SCREEN_PYTHON", python)
    calls = []
    _runner(monkeypatch, calls, delay=0.05)

    results = []

    def probe():
        results.append(screen_state._python(None, allow_cached=True))

    threads = [threading.Thread(target=probe) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert results == [python] * 8
    assert len(calls) == 1


def test_check_screen_relay_passes_the_display_choice(monkeypatch, tmp_path):
    python = _fake_python(tmp_path)
    monkeypatch.setenv("AGENTSTACK_SCREEN_PYTHON", python)
    calls = []
    _runner(monkeypatch, calls)

    def fake_state():
        return {"_python": lambda mail_env, *, allow_cached=False: screen_state._python(
            mail_env, allow_cached=allow_cached)}

    monkeypatch.setattr(child_tools, "_screen_state", fake_state)
    spec = {"tools": {"screen": {"server": "orrery-screen", "access": "read"}}}
    for _ in range(9):
        child_tools.check_screen_relay(spec, allow_cached=True)
    assert len(calls) == 1
    child_tools.check_screen_relay(spec, allow_cached=False)
    assert len(calls) == 2


def test_launch_accepts_a_slow_isolated_import_after_a_display_timeout(monkeypatch, tmp_path):
    python = _fake_python(tmp_path)
    monkeypatch.setenv("AGENTSTACK_SCREEN_PYTHON", python)
    limits = []

    def run(command, *, timeout, **_kwargs):
        assert command == [python, "-I", "-c", "from agentstack_mail import screen_mcp"]
        limits.append(timeout)
        if timeout < 9:
            raise subprocess.TimeoutExpired(command, timeout)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(screen_state.subprocess, "run", run)
    with pytest.raises(screen_state.ScreenStateError, match="SCREEN_RELAY_PYTHON_UNAVAILABLE"):
        screen_state._python(None, allow_cached=True)
    assert screen_state._python(None) == python
    assert limits[0] == 8 and limits[1] >= 9


def test_timed_out_probe_logs_only_a_fixed_stderr_classification(monkeypatch, tmp_path, caplog):
    python = _fake_python(tmp_path)
    monkeypatch.setenv("AGENTSTACK_SCREEN_PYTHON", python)

    def run(command, *, timeout, stderr, **_kwargs):
        stderr.write(b"traceback from /fixture/private: token=fixture-secret\n")
        stderr.write(b"ModuleNotFoundError: No module named 'agentstack_mail'\n")
        raise subprocess.TimeoutExpired(command, timeout)

    monkeypatch.setattr(screen_state.subprocess, "run", run)
    with pytest.raises(screen_state.ScreenStateError) as error:
        screen_state._python(None)
    assert error.value.status == 503
    assert "/fixture/private" not in caplog.text and "fixture-secret" not in caplog.text
    assert json.loads(caplog.records[-1].getMessage()) == {
        "event": "screen_relay_python_probe_failed",
        "attempts": [{"candidate": 1, "outcome": "timeout",
                      "timeout_seconds": screen_state._LAUNCH_PROBE_TIMEOUT, "stderr": "relay_package_missing"}],
    }


def test_inaccessible_explicit_interpreter_reports_resolution_failure(monkeypatch, tmp_path, caplog):
    monkeypatch.setenv("AGENTSTACK_SCREEN_PYTHON", str(tmp_path / "missing-python"))
    with pytest.raises(screen_state.ScreenStateError, match="SCREEN_RELAY_PYTHON_UNAVAILABLE"):
        screen_state._python(None)
    assert str(tmp_path) not in caplog.text
    assert json.loads(caplog.records[-1].getMessage())["attempts"] == [
        {"candidate": 1, "outcome": "executable_unavailable"},
    ]


def test_deadlined_probe_does_not_wait_for_a_display_import(monkeypatch, tmp_path):
    python = _fake_python(tmp_path)
    monkeypatch.setenv("AGENTSTACK_SCREEN_PYTHON", python)
    display_started = threading.Event()
    release_display = threading.Event()
    action_finished = threading.Event()
    limits = []
    results = []

    def run(command, *, timeout, **_kwargs):
        if timeout == screen_state._DISPLAY_PROBE_TIMEOUT:
            display_started.set()
            release_display.wait(5)
        else:
            limits.append(timeout)
        return subprocess.CompletedProcess(command, 0)

    def action():
        results.append(screen_state._python(None, deadline=time.monotonic() + 4))
        action_finished.set()

    monkeypatch.setattr(screen_state.subprocess, "run", run)
    display = threading.Thread(target=screen_state._python, args=(None,), kwargs={"allow_cached": True})
    foreground = threading.Thread(target=action)
    display.start()
    try:
        assert display_started.wait(2)
        foreground.start()
        assert action_finished.wait(2)
        assert results == [python]
        assert len(limits) == 1 and 0 < limits[0] <= 4
    finally:
        release_display.set()
        display.join(5)
        if foreground.ident is not None:
            foreground.join(5)


def test_deadline_exhausted_creating_stderr_never_starts_import(monkeypatch, tmp_path, caplog):
    python = _fake_python(tmp_path)
    monkeypatch.setenv("AGENTSTACK_SCREEN_PYTHON", python)
    now = 100
    stderr_file = screen_state.tempfile.TemporaryFile

    def slow_stderr():
        nonlocal now
        now = 104
        return stderr_file()

    run = Mock(return_value=subprocess.CompletedProcess([python], 0))
    monkeypatch.setattr(screen_state.time, "monotonic", lambda: now)
    monkeypatch.setattr(screen_state.tempfile, "TemporaryFile", slow_stderr)
    monkeypatch.setattr(screen_state.subprocess, "run", run)

    with pytest.raises(screen_state.ScreenStateError, match="SCREEN_RELAY_PYTHON_UNAVAILABLE"):
        screen_state._python(None, deadline=104)

    run.assert_not_called()
    assert json.loads(caplog.records[-1].getMessage())["attempts"] == [
        {"candidate": 1, "outcome": "deadline_exhausted"},
    ]
