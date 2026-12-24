"""A resume that meets a terminal which closes, or another request, at the wrong moment."""
from __future__ import annotations

import importlib.util
import os
import subprocess
import threading

import pytest
from dashboard import server
from hooks import child_resume
from test_claude_resume_mail import NAME


@pytest.fixture
def closing_tmux(monkeypatch, tmp_path):
    """tmux lists the name once; has-session then refuses. `after` is what the next list says."""
    monkeypatch.setattr(server, "RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(server, "HOOKS_DIR", os.path.dirname(child_resume.__file__))

    def install(refusal, after):
        lists = [(0, f"Other\n{NAME}\n", ""), after]

        def run(args, **_kwargs):
            if args[0] == "list-sessions":
                return subprocess.CompletedProcess(args, *(lists.pop(0) if len(lists) > 1 else lists[0]))
            if isinstance(refusal, Exception):
                raise refusal
            return subprocess.CompletedProcess(args, refusal, "", "")

        monkeypatch.setattr(server, "_tmux_run", run)
    return install


@pytest.mark.parametrize("refusal", [1, RuntimeError("TMUX_TARGET_UNAVAILABLE")])
@pytest.mark.parametrize("after,live", [
    ((0, "Other\n", ""), False),
    ((1, "", "no server running on /tmp/tmux-501/default"), False),
    ((0, f"Other\n{NAME}\n", ""), None),  # Still there: it may be another agent's.
    ((1, "", "something unexpected"), None),
])
def test_a_terminal_that_closes_between_the_list_and_the_check(closing_tmux, refusal, after, live):
    closing_tmux(refusal, after)
    assert server._child_session_live(NAME, None) is live


def test_a_wait_for_a_terminal_survives_its_closing(closing_tmux):
    closing_tmux(RuntimeError("TMUX_TARGET_UNAVAILABLE"), (0, "Other\n", ""))
    assert server._has_session(NAME) is False


@pytest.mark.parametrize("refusal,after", [
    (RuntimeError("TMUX_TARGET_UNAVAILABLE"), (0, f"{NAME}\n", "")),
    (RuntimeError("GLOBAL_TARGET_OWNERSHIP_UNKNOWN"), (0, "Other\n", "")),
])
def test_another_refusal_is_not_read_as_closed(closing_tmux, refusal, after):
    closing_tmux(refusal, after)
    with pytest.raises(RuntimeError, match=str(refusal)):
        server._has_session(NAME)


def test_requests_at_startup_share_one_resume_helper(monkeypatch):
    """The helper holds which request owns a change. A second copy refuses the first one's change."""
    monkeypatch.setattr(server, "_CHILD_RESUME_MODULES", {})
    real, both = importlib.util.module_from_spec, threading.Barrier(2, timeout=0.5)

    def slow(spec):
        try:
            both.wait()
        except threading.BrokenBarrierError:
            pass
        return real(spec)

    monkeypatch.setattr(importlib.util, "module_from_spec", slow)
    loaded = []
    threads = [threading.Thread(target=lambda: loaded.append(server._child_resume_module())) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert loaded[0] is loaded[1] is server._child_resume_module()
