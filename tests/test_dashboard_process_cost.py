"""Dashboard process reads use current evidence for the requested panes."""
from pathlib import Path
import runpy
from types import SimpleNamespace
import os
import sys

import pytest


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_pane_birth_checks(monkeypatch, platform):
    api = runpy.run_path(str(Path(__file__).parents[1] / "bin/lib/legacy_consumer.py"))
    pane = dict(session="Alpha", pid=os.getpid(), session_id="$2", pane_id="%3")
    transport = SimpleNamespace(server_pid=123)
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(os.path, "isdir", lambda path: path == "/proc/self")

    def snapshot(**kw):
        assert platform == "darwin"
        tick = next(observations)
        rows = {999999: (1, 1, "other")}
        if isinstance(tick, int):
            rows[pane["pid"]] = (1, 1, str(tick))
        return rows

    tmux = {"panes": lambda *a, **kw: [pane],
            "module_api": lambda _: {"process_snapshot": snapshot}}
    consumer = api["LegacyConsumer"](".", transport=transport, api={}, transport_api=tmux)
    sessions = {"Alpha": dict(server_pid="123", session_id="$2", pane_pid=pane["pid"])}
    consumer._dashboard_reads = lambda commands, *a, **kw: dict.fromkeys(commands, "sample")

    def read():
        return consumer.dashboard_observations(sessions, {"Alpha": ("-J",)}, {})

    def stat(path):
        assert platform == "linux" and path == Path(f"/proc/{pane['pid']}/stat")
        tick = next(observations)
        if isinstance(tick, OSError):
            raise tick
        return b"1 (name ) with spaces) S " + b"0 " * 18 + str(tick).encode()

    monkeypatch.setattr(Path, "read_bytes", stat)
    observations = iter([41, 41])
    assert read() == ({"Alpha": "sample"}, {})
    for changed in (42, FileNotFoundError(), PermissionError(), "malformed"):
        observations = iter([41, changed])
        assert read() == ({"Alpha": None}, {})
    observations = iter([PermissionError()])
    assert read() == ({}, {})


@pytest.mark.parametrize("supported", [True, False])
def test_linux_display_births_use_quick_pid_with_portable_fallback(monkeypatch, supported):
    from dashboard import server

    calls = []

    def ps(args, **kw):
        calls.append(args[1])
        assert args[2:] == ["12,23", "-o", "pid=,lstart="]
        if not supported and args[1] == "--quick-pid":
            return SimpleNamespace(returncode=1, stderr="unknown option", stdout="")
        return SimpleNamespace(returncode=0, stderr="", stdout=" 12 Mon Dec 28 09:00:00 2026\n")

    monkeypatch.setattr(server.sys, "platform", "linux")
    monkeypatch.setattr(server.subprocess, "run", ps)
    assert server._action_process_births({23, 12}, display=True) == {12: "Mon Dec 28 09:00:00 2026"}
    assert calls == (["--quick-pid"] if supported else ["--quick-pid", "-p"])
