"""A resume that meets a terminal which closes, or another request, at the wrong moment."""
from __future__ import annotations

import importlib.util
import json
import logging
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import threading
import time

import pytest
from dashboard import server
from hooks import child_resume, child_tools, claude_chrome_policy
from test_claude_resume_mail import NAME, SID, TOKEN, REAL_CLAUDE_LAUNCH, child, resume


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


@pytest.mark.parametrize("failure", ["timeout", "internal"])
def test_resume_refusal_is_safe_before_both_logs(stopped, monkeypatch, caplog, capsys, failure):
    secret = "/private/fixture-sensitive"
    if failure == "timeout":
        monkeypatch.setattr(server, "_register_claude_resume", lambda *a, **kw: True)
        monkeypatch.setattr(server, "_launch_claude_resume_tmux", REAL_CLAUDE_LAUNCH)
        run = subprocess.run

        def timeout(argv, **kw):
            if "new-session" in argv:
                raise subprocess.TimeoutExpired([*argv, secret], 8)
            return run(argv, **kw)

        monkeypatch.setattr(server.subprocess, "run", timeout)
        monkeypatch.setattr(server, "_tmux_run", lambda *a, **k: None)
    else:
        def fail(*args, **kw):
            kw["audit"]["tools_change_reason"] = secret
            raise ValueError(secret)
        monkeypatch.setattr(server, "_jump_with_tools", fail)
    result = stopped()
    audit = capsys.readouterr().err
    assert "orrery action" in audit and "Resume refused" in caplog.text
    import io
    import runpy
    import sys
    import urllib.request
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **kw: io.BytesIO(json.dumps(result).encode()))
    monkeypatch.setattr(sys, "argv", ["agentstack-resume", NAME])
    monkeypatch.setattr(sys, "path", sys.path.copy())
    cli = runpy.run_path(str(Path(__file__).resolve().parents[1] / "bin/agentstack-resume"))
    assert cli["main"]() == 1
    out, err = capsys.readouterr()
    assert result["error"] in err
    for output in (json.dumps(result), audit, caplog.text, out, err):
        assert secret not in output and TOKEN not in output and "--mcp-config" not in output
    assert not result["ok"] and result["resume_reason"] == (
        "launch_timeout" if failure == "timeout" else "config_unrestorable")


@pytest.mark.parametrize("outcome", ["missing", "timeout", "ready"])
def test_ego_pane_must_verify_before_replacing_husk(resume, monkeypatch, tmp_path, outcome):
    runtime, registration, _, calls = resume
    binary = shutil.which("tmux")
    if not binary:
        pytest.skip("tmux required")
    child(runtime, registration)
    claude_chrome_policy._write(claude_chrome_policy.session_path(str(runtime / "child-agents"), NAME, SID), {
        "version": 4, "agent_name": NAME, "session_id": SID, "launch_id": "prior-launch-id", "standalone": False,
        "claude_chrome": False, "chrome_device": "", "base": "default",
        "tools": {"browser_mode": "ego", "browser_profile": "Saved"}})
    wrapper = tmp_path / "tmux"
    socket_dir = tempfile.mkdtemp(prefix="ego-test-")
    monkeypatch.setenv("TMUX_TMPDIR", socket_dir)
    wrapper.write_text(f'#!/bin/sh\nexec {shlex.quote(binary)} -L default -f /dev/null "$@"\n')
    wrapper.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    monkeypatch.delenv("TMUX", raising=False)
    monkeypatch.delenv("TMUX_PANE", raising=False)
    monkeypatch.setattr(server, "_login_shell", lambda: "/bin/bash")
    monkeypatch.setattr(server, "_launch_claude_resume_tmux", REAL_CLAUDE_LAUNCH)
    monkeypatch.setattr(server, "_is_wsl", lambda: False)
    monkeypatch.setattr(server, "_child_tools_module", lambda: child_tools)
    monkeypatch.setattr(server, "_child_sandbox_mode", lambda: "off")
    monkeypatch.setattr(child_tools, "ego_on_wsl", lambda: True)
    monkeypatch.setattr(child_tools, "_require_ego_binary", lambda: "fixture")
    monkeypatch.setattr(child_tools, "_ego_profiles", lambda _: [{"id": "Saved"}])
    monkeypatch.setattr(server, "_EGO_READY_SECONDS", 1 if outcome == "timeout" else 5)
    # The profile can disappear in the pane after successful dashboard checks.
    adapter = tmp_path / "pane.py"
    adapter.write_text(f"""import sys, time
from pathlib import Path
from hooks import child_tools
child_tools.ego_on_wsl = lambda: True
child_tools._require_ego_binary = lambda: "fixture"
child_tools._ego_profiles = lambda _: [] if {outcome!r} == "missing" else [dict(id="Saved")]
if sys.argv[1] == "ego-prepare":
    Path("attempted").touch()
    if {outcome!r} == "timeout": time.sleep(10)
raise SystemExit(child_tools.main(sys.argv))
""")
    prefix = child_tools.ego_shell_prefix

    def fixture_prefix(*args, **kw):
        return prefix(*args, **kw).replace(shlex.quote(child_tools.__file__), shlex.quote(str(adapter)))

    monkeypatch.setattr(child_tools, "ego_shell_prefix", fixture_prefix)
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[1]))
    Path(server.ABS_CLAUDE).write_text("#!/bin/sh\ntouch started\nsleep 15\n")
    try:
        old = subprocess.check_output([wrapper, "new-session", "-dP", "-F", "#{session_id}", "-s", NAME,
                                       "sleep 30"], text=True).strip()
        result = server.do_resume(NAME, open_terminal=False, replace_husk=True)
        marker = tmp_path / ("started" if outcome == "ready" else "attempted")
        deadline = time.monotonic() + 3
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(.02)
        assert marker.exists(), result
        assert result["ok"] == (outcome == "ready"), result
        if outcome != "ready":
            assert result["resume_reason"] == "ego_prepare"
            assert not (tmp_path / "started").exists()
            assert subprocess.check_output([wrapper, "list-sessions", "-F", "#{session_id}:#{session_name}"],
                                           text=True).strip() == f"{old}:{NAME}"
            assert any(method == "retire_agent" for method, _ in calls)
            assert child_resume.inspect_retained(runtime, NAME, agent_id=73,
                                                 project_key=registration["project_key"], program="claude-code")
    finally:
        subprocess.run([wrapper, "kill-server"], check=False, timeout=5)
        shutil.rmtree(socket_dir, ignore_errors=True)


def test_a_refused_resume_logs_why_without_the_token(stopped, monkeypatch, caplog):
    def refuse(_session):
        raise server._ResumeCapabilityError("config_unrestorable", "the fixture reason")

    monkeypatch.setattr(server, "_claude_conversation_reason", refuse)
    with caplog.at_level(logging.WARNING):
        result = stopped()
    assert result["error"] == server.RESUME_CAPABILITY_MESSAGES["config_unrestorable"]
    [line] = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Resume refused")]
    assert NAME in line and "config_unrestorable" in line and "the fixture reason" not in line
    assert TOKEN not in caplog.text


def test_unreadable_claude_settings_are_redacted_in_the_log(stopped, monkeypatch, tmp_path, caplog):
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
    assert "Resume refused" in caplog.text and "cannot read" not in caplog.text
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
