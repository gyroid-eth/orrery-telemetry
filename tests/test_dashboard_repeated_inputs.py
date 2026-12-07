"""Repeated inputs are parsed or converted once, and failures are retried."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest

from dashboard import server
from hooks import child_tools


def test_claude_settings_are_parsed_once_per_version(tmp_path):
    settings = tmp_path / "claude.json"
    settings.write_text(json.dumps({"projects": {}}))
    calls = []

    def load(path):
        calls.append(path)
        return json.loads(Path(path).read_text())

    monkeypatch = pytest.MonkeyPatch()
    server._CLAUDE_SETTINGS_CACHE.invalidate()
    monkeypatch.setattr(server, "_child_tools_module", lambda: type(
        "Tools", (), {"_load_claude_settings": staticmethod(load)})())
    try:
        assert server._claude_settings(str(settings)) == {"projects": {}}
        assert server._claude_settings(str(settings)) == {"projects": {}}
        assert len(calls) == 1
        settings.write_text(json.dumps({"projects": {"x": {}}}))
        assert server._claude_settings(str(settings)) == {"projects": {"x": {}}}
        assert len(calls) == 2
    finally:
        monkeypatch.undo()
        server._CLAUDE_SETTINGS_CACHE.invalidate()


def test_wslpath_memoizes_success_but_retries_failure(monkeypatch):
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        if argv[-1].endswith("Missing"):
            return subprocess.CompletedProcess(argv, 1, "", "")
        return subprocess.CompletedProcess(argv, 0, "/mnt/c/Users/Example\n", "")

    child_tools._WINDOWS_LINUX_PATH_CACHE.clear()
    monkeypatch.setattr(child_tools.subprocess, "run", run)
    try:
        for _ in range(3):
            assert child_tools._windows_linux_path(r"C:\Users\Example") == Path("/mnt/c/Users/Example")
        assert len(calls) == 1

        for _ in range(2):
            assert child_tools._windows_linux_path(r"C:\Users\Missing") is None
        assert len(calls) == 3, "a failed wslpath was cached"
    finally:
        child_tools._WINDOWS_LINUX_PATH_CACHE.clear()
