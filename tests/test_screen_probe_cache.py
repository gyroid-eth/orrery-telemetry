"""Only display forecasts may reuse the screen relay interpreter probe."""
from __future__ import annotations

import subprocess
import threading
import time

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
