"""Live effort on the native slash command, after the launch the user saw."""
import os
import runpy
from pathlib import Path

import pytest

from dashboard import server

ROOT = Path(__file__).resolve().parents[1]


def _runtime():
    return runpy.run_path(str(ROOT / "bin/lib/runtime_tmux.py"))


def _pane(monkeypatch, *, editor="claude", screen=None):
    from _exit_terminal import ExitPane
    runtime = _runtime()
    submission = runtime["module_api"]("pane_submission")
    pane = ExitPane(submission, editor=editor, screen=screen)
    monkeypatch.setitem(submission["submit"].__globals__, "try_lock",
                        lambda _: os.open(os.devnull, os.O_RDONLY))
    return runtime, pane


def _command(pane):
    return lambda *args, **kwargs: pane.command(list(args), **kwargs)


def test_submit_terminal_text_pastes_and_confirms(monkeypatch):
    runtime, pane = _pane(monkeypatch)

    error = runtime["submit_terminal_text"](_command(pane), lambda: True, "%41", "/effort high")

    assert error is None
    assert pane.mutations == [("paste", "/effort high"), ("send-keys", "-t", "%41", "C-m")]


def test_submit_terminal_text_refuses_a_working_agent(monkeypatch):
    screen = "─" * 44 + "\n❯ \n" + "─" * 44 + "\n✻ Working… (0s · esc to interrupt)\n"
    runtime, pane = _pane(monkeypatch, screen=(screen, 1, 2))

    error = runtime["submit_terminal_text"](_command(pane), lambda: True, "%41", "/effort high")

    assert error == "The agent is busy. Wait for its input prompt and try again."
    assert pane.mutations == []


def test_submit_terminal_text_refuses_a_draft(monkeypatch):
    runtime, pane = _pane(monkeypatch)
    pane.input = "unfinished"

    error = runtime["submit_terminal_text"](_command(pane), lambda: True, "%41", "/effort high")

    assert error == "The agent has an unsent draft. Clear it and try again."
    assert pane.mutations == []


def _live_server(monkeypatch, *, program, model, expected="a" * 64):
    sent = []

    def submit(command, admit, pane, text, **kwargs):
        assert admit()
        sent.append((command, admit, pane, text))
        return None

    monkeypatch.setattr(server, "_has_session", lambda _: True)
    monkeypatch.setattr(server, "lookup_agent", lambda _: {
        "name": "Worker", "running": True, "program": program, "model": model})
    monkeypatch.setattr(server, "_expected_action_launch",
                        lambda session, value, program: value == expected)
    monkeypatch.setattr(server, "tmux_state", lambda: {
        "Worker": {"session_id": "$4", "created": 17, "server_pid": 19}})
    monkeypatch.setattr(server, "_tmux", lambda args: "Worker|17|19|%41")
    monkeypatch.setitem(server._MODE_API, "runtime_tmux_api",
                        lambda: {"submit_terminal_text": submit})
    return sent


@pytest.mark.parametrize(("program", "model", "value", "command"), [
    ("claude", "claude-sonnet-5-5", "high", "/effort high"),
    ("codex", "gpt-5.6-sol", "high", "/model --reasoning=high"),
    ("antigravity", "gemini-3.8-flash-high", "high", "/effort high"),
])
def test_apply_live_effort_change_types_the_harness_command(monkeypatch, program, model, value, command):
    expected = "a" * 64
    sent = _live_server(monkeypatch, program=program, model=model, expected=expected)

    result = server.apply_effort_change("Worker", value, expected)

    assert result["ok"] is True and result["pending"] is True
    assert len(sent) == 1
    assert sent[0][2:] == ("%41", command)


def test_apply_live_effort_change_only_uses_declared_levels(monkeypatch):
    expected = "a" * 64
    sent = _live_server(monkeypatch, program="claude", model="claude-sonnet-5-5", expected=expected)

    result = server.apply_effort_change("Worker", "ultra", expected)

    assert result["ok"] is False and result["error_code"] == "effort_not_declared"
    assert sent == []


def test_apply_effort_change_leaves_launch_only_harnesses_alone(monkeypatch):
    sent = _live_server(monkeypatch, program="hermes", model="m1")

    result = server.apply_effort_change("Worker", "high", "a" * 64)

    assert result["ok"] is False and result["error_code"] == "effort_not_live"
    assert sent == []


def test_live_effort_levels_follow_the_existing_catalog():
    assert "high" in server._live_effort_levels("claude", "claude-sonnet-5-5")
    assert "high" in server._live_effort_levels("codex", "gpt-5.6-sol")
    assert server._live_effort_levels("antigravity") == ("low", "medium", "high", "xhigh")
    assert server._live_effort_levels("dsh") == ()


def test_mobile_projection_carries_the_live_flag():
    from dashboard.mobile_projection import project_agent
    row = {"name": "Worker", "running": True, "state": "run", "act_state": "wait",
           "effort": "high", "efforts": ["low", "high"], "effort_live": True}
    assert project_agent(row)["effort_live"] is True
    assert "effort_live" not in project_agent(dict(row, running=False))
