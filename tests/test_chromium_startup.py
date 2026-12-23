"""Tests for Chromium CDP startup wait helper."""
from __future__ import annotations

import io
import json
import time
import urllib.error
from pathlib import Path

import pytest

import _chromium_startup as startup


class _FakeProc:
    def __init__(self, args: list[str], exit_codes: list[int | None]):
        self.args = args
        self._exit_codes = list(exit_codes)
        self._last = self._exit_codes[-1]

    def poll(self) -> int | None:
        if self._exit_codes:
            self._last = self._exit_codes.pop(0)
        return self._last


def _write_stderr(profile: Path, text: str) -> None:
    (profile / "startup.stderr").write_text(text, encoding="utf-8")


def test_wait_for_tabs_fails_immediately_when_process_exits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_stderr(tmp_path, "FATAL: failed to launch\n")
    proc = _FakeProc(["/usr/bin/chromium"], [1])

    def _unexpected_urlopen(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("should not probe CDP after process exited")

    monkeypatch.setattr(startup.urllib.request, "urlopen", _unexpected_urlopen)

    started = time.monotonic()
    with pytest.raises(RuntimeError) as exc_info:
        startup.wait_for_tabs(proc, 12345, tmp_path, timeout=10.0)
    elapsed = time.monotonic() - started

    assert elapsed < 1.0
    message = str(exc_info.value)
    assert "exit=1" in message
    assert "fatal:" in message


def test_wait_for_tabs_stops_promptly_if_process_exits_during_wait(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_stderr(tmp_path, "no usable sandbox\n")
    proc = _FakeProc(["/usr/bin/chromium"], [None, 2])

    def _refused(*_args: object, **_kwargs: object) -> object:
        raise urllib.error.URLError(ConnectionRefusedError("refused"))

    monkeypatch.setattr(startup.urllib.request, "urlopen", _refused)

    started = time.monotonic()
    with pytest.raises(RuntimeError) as exc_info:
        startup.wait_for_tabs(proc, 12345, tmp_path, timeout=10.0)
    elapsed = time.monotonic() - started

    assert elapsed < 1.0
    message = str(exc_info.value)
    assert "exit=2" in message
    assert "ConnectionRefusedError" in message
    assert "no usable sandbox" in message


def test_wait_for_tabs_retries_refused_and_empty_list_until_ready(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_stderr(tmp_path, "")
    proc = _FakeProc(["/usr/bin/chromium"], [None])
    calls = 0

    def _delayed(*_args: object, **_kwargs: object) -> io.BytesIO:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise urllib.error.URLError(ConnectionRefusedError("refused"))
        if calls == 2:
            return io.BytesIO(b"[]")
        return io.BytesIO(json.dumps([{"type": "page", "webSocketDebuggerUrl": "ws://127.0.0.1/page"}]).encode())

    monkeypatch.setattr(startup.urllib.request, "urlopen", _delayed)
    tabs = startup.wait_for_tabs(proc, 12345, tmp_path, timeout=5.0)
    assert calls == 3
    assert tabs == [{"type": "page", "webSocketDebuggerUrl": "ws://127.0.0.1/page"}]


def test_wait_for_tabs_default_timeout_survives_past_eight_seconds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _write_stderr(tmp_path, "")
    proc = _FakeProc(["/usr/bin/chromium"], [None])
    now = [0.0]

    monkeypatch.setattr(startup.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(startup.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))

    def _ready_after_twelve_seconds(*_args: object, **_kwargs: object) -> io.BytesIO:
        if now[0] < 12.0:
            raise urllib.error.URLError(ConnectionRefusedError("refused"))
        return io.BytesIO(json.dumps([{"type": "page"}]).encode())

    monkeypatch.setattr(startup.urllib.request, "urlopen", _ready_after_twelve_seconds)
    tabs = startup.wait_for_tabs(proc, 12345, tmp_path)
    assert tabs == [{"type": "page"}]
    assert now[0] >= 12.0
    assert startup.DEFAULT_TIMEOUT > 12.0
