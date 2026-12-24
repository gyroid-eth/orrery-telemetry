"""A resume that meets a terminal which closes, or another request, at the wrong moment."""
from __future__ import annotations

import importlib.util
import logging
import os
import subprocess
import threading

import pytest
from dashboard import server
from hooks import child_resume, claude_chrome_policy
from test_claude_resume_mail import NAME, SID, TOKEN, child, resume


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


@pytest.fixture
def stopped(resume, monkeypatch):
    """A stopped Claude child whose permissions can be changed."""
    runtime, registration, _launches, _calls = resume
    child(runtime, registration)
    directory = runtime / "child-agents"
    monkeypatch.setattr(server, "_child_session_live", lambda *_a: False)
    monkeypatch.setattr(server, "_has_session", lambda *_a: False)
    monkeypatch.setattr(server, "_persistent_profiles", lambda: {})
    monkeypatch.setattr(server, "_claude_history_binding", lambda *_a, **_k: {
        "history_binding": "bound", "history_session_id": SID, "transcript_path": server._transcript_path(NAME),
        "history_receipt_ts": "2026-10-01T10:00:00"})
    claude_chrome_policy._write(claude_chrome_policy.session_path(str(directory), NAME, SID), {
        "version": 4, "agent_name": NAME, "session_id": SID, "launch_id": "prior-launch-id", "standalone": False,
        "claude_chrome": False, "chrome_device": "", "base": "default", "tools": {}})

    def change(**extra):
        return server.do_jump(NAME, open_terminal=False, **extra,
                              permission={"history_session_id": SID, "browser_mode": "off"})
    return change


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


def test_a_refused_resume_logs_why_without_the_token(stopped, monkeypatch, caplog):
    def refuse(_session):
        raise server._ResumeCapabilityError("config_unrestorable", "the fixture reason")

    monkeypatch.setattr(server, "_claude_conversation_reason", refuse)
    with caplog.at_level(logging.WARNING):
        result = stopped()
    assert result["error"] == server.RESUME_CAPABILITY_MESSAGES["config_unrestorable"]
    [line] = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Resume refused")]
    assert NAME in line and "config_unrestorable" in line and "the fixture reason" in line
    assert TOKEN not in caplog.text


def test_unreadable_claude_settings_are_named_in_the_log(stopped, monkeypatch, tmp_path, caplog):
    """The file is whole for the first checks and half written for the last one."""
    path = tmp_path / "claude.json"
    path.write_text('{"mcpServers": {}}')
    monkeypatch.setenv("AGENTSTACK_CLAUDE_JSON", str(path))
    real = server._claude_resume_tools_capability

    def torn(*args, **kwargs):
        path.write_text('{"secret-in-settings": ')
        return real(*args, **kwargs)

    monkeypatch.setattr(server, "_claude_resume_tools_capability", torn)
    with caplog.at_level(logging.WARNING):
        assert stopped()["ok"] is False
    assert "Resume refused" in caplog.text and "cannot read" in caplog.text
    assert "secret-in-settings" not in caplog.text and TOKEN not in caplog.text


def test_a_forecast_does_not_log(monkeypatch, caplog):
    monkeypatch.setattr(server, "_jump_with_tools", lambda *_a, **_k: server._resume_unavailable("no_history"))
    with caplog.at_level(logging.WARNING):
        assert server.do_jump(NAME, open_terminal=False, check_only=True, permission={
            "history_session_id": SID, "browser_mode": "off"})["ok"] is False
    assert "Resume refused" not in caplog.text


@pytest.mark.parametrize("case", ["closes", "stays open", "not retired now", "still has a lease"])
def test_a_permission_change_waits_for_a_retired_agents_terminal(stopped, monkeypatch, caplog, case):
    """The roster can say retired while the clean-up still closes the terminal."""
    checks, resumed = [], []

    def has_session(_name):
        checks.append(1)
        return case == "stays open" or len(checks) < 3

    monkeypatch.setattr(server, "_has_session", has_session)
    monkeypatch.setattr(server, "_child_session_live", lambda *_a: case == "still has a lease" or len(checks) < 3)
    monkeypatch.setattr(server, "_retired_just_now", lambda _name: case != "not retired now")
    monkeypatch.setattr(server, "_TERMINAL_CLOSE_SECONDS", 0.3)
    monkeypatch.setattr(server, "do_resume", lambda *_a, **_k: resumed.append(1) or {"ok": True, "action": "resumed"})
    with caplog.at_level(logging.WARNING):
        result = stopped()
    if case == "closes":
        assert result["ok"] is True and result["tools_changed"] is True, result
        assert resumed == [1]
    else:
        assert result == {"ok": False, "error": "Exit the agent and confirm it has stopped before changing tools"}
        assert resumed == [] and "Resume refused" in caplog.text and result["error"] in caplog.text
    assert case != "not retired now" or checks == []  # It did not wait.
