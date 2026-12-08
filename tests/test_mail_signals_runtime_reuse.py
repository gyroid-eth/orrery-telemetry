"""session_names compiles the tmux helper once, not once per call."""

from __future__ import annotations

import subprocess

from dashboard import mail_signals


def test_session_names_loads_runtime_tmux_once(monkeypatch):
    loads = []

    def run_path(path, *args, **kwargs):
        loads.append(path)
        return {
            "LegacyConsumer": lambda home: type("Consumer", (), {
                "command": lambda self, args: subprocess.CompletedProcess(args, 0, "Alpha\nBeta\n", "")})(),
            "global_inventory": lambda home: {"global_complete": True},
        }

    monkeypatch.setattr(mail_signals.runpy, "run_path", run_path)
    mail_signals._tmux_api.cache_clear()
    try:
        assert mail_signals.session_names() == {"Alpha", "Beta"}
        assert mail_signals.session_names() == {"Alpha", "Beta"}
        assert len(loads) == 1
        assert loads[0].endswith("bin/lib/runtime_tmux.py")
    finally:
        mail_signals._tmux_api.cache_clear()
