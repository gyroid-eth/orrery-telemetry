"""Exercise native statusLine and submission together, without a live pane."""
import json
import time

import pytest

from dashboard import server
from hooks import gemini_interactive as agy
from test_live_effort_harnesses import _pane, _command


@pytest.fixture
def managed(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTSTACK_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("AGENTSTACK_AGY_HISTORY_LAUNCH", "fixture")
    monkeypatch.setenv("AGENTSTACK_GEMINI_TMUX_IDENTITY", "Example|$8|1000|19")
    monkeypatch.setenv("AGENTSTACK_GEMINI_TMUX_PANE_OWNER", "%41|400")
    monkeypatch.delenv("TMUX", raising=False)
    monkeypatch.delenv("AGENTSTACK_GEMINI_STEER_READY", raising=False)
    noon = time.mktime((2026, 1, 1, 12, 0, 0, 0, 0, -1))
    monkeypatch.setattr(time, "time", lambda: noon)

    def setup(width, state, background):
        runtime, pane = _pane(monkeypatch, editor="agy")
        border = "─" * width
        footer = "accept-edits · Gemini Neon (High) · high"
        if width == 120:
            footer = ("? for shortcuts" if state == "idle" else "esc to cancel") + "    " + footer
        tasks = ['  ● [11:58:00] "job running'] if background else []
        if state == "tool_use":
            tasks.append('  ● [11:59:00] shell running')
        above = ["⣷ Thinking... 3s"] if state == "working" else []

        def render():
            rows = [*above, border, "> " + pane.input, border, *tasks]
            if tasks:
                rows.append(border)
            rows.append(footer)
            return "\n".join([""] * (32 - len(rows)) + rows) + "\n", 33 - len(rows) + len(above), 2 + len(pane.input)

        pane.render = render
        expand = pane.expand
        pane.expand = lambda fmt, y, x: expand(
            fmt.replace("#{pane_width}", str(width)).replace("#{pane_height}", "32"), y, x)
        agy.status(tmp_path, "Example", {"agent_state": state, "cycle_mode": "accept-edits",
                                         "model": {"display_name": "Gemini Neon (High)", "effort": "high"}})
        return runtime, pane

    return setup


@pytest.mark.parametrize("width", [60, 86, 120])
@pytest.mark.parametrize("state,bg", [("idle", True), ("idle", False), ("working", False),
                                      ("tool_use", False), ("tool_use", True)])
def test_action_gates(managed, width, state, bg):
    runtime, pane = managed(width, state, bg)
    command = _command(pane)
    idle = state == "idle"
    if idle:
        assert server._runtime_activity(pane.render()[0])[0] == "wait"
    activity = server._exit_activity("antigravity")
    assert runtime["terminal_exit_state"](command, "%41", activity) == ("ready" if idle else "working")
    for text in ("/effort high", "/model example", "message", "/exit"):
        pane.mutations.clear()
        if text == "/exit":
            error, _ = runtime["submit_terminal_exit"](command, lambda: True, "%41", activity=activity)
        else:
            error = runtime["submit_terminal_text"](command, lambda: True, "%41", text, activity=activity)
        assert (error is None) == idle, (text, error)
        assert pane.mutations == ([("paste", text), ("send-keys", "-t", "%41", "C-m")] if idle else [])


@pytest.mark.parametrize("change", ["missing", "stale", "session", "pane", "pending", "spinner", "new", "work"])
def test_ambiguous_task_remains_busy(managed, tmp_path, change):
    runtime, pane = managed(86, "idle", True)
    path = agy._status_path(tmp_path, "Example")
    record = json.loads(path.read_text())
    if change == "missing":
        path.unlink()
    else:
        record.update({"work": {"activity": "work"}, "stale": {"idle_at": time.time() - 6},
                       "session": {"tmux": "Example|$9|1000|19"},
                       "pane": {"pane_owner": "%41|401"}, "pending": {"tool_confirmation_pending": True}
                       }.get(change, {}))
        path.write_text(json.dumps(record))
    render = pane.render
    if change in ("spinner", "new"):
        screen, row, col = render()
        screen = (screen.replace("\n─", "⣷ Thinking... 1s\n─", 1) if change == "spinner"
                  else screen.replace("11:58:00", "12:00:00"))
        pane.render = lambda: (screen, row, col)
    assert runtime["terminal_exit_state"](_command(pane), "%41", lambda _: None) == "working"


def test_midnight_does_not_make_a_new_task_look_old(managed, monkeypatch):
    midnight = time.mktime((2026, 1, 2, 0, 0, 0, 0, 0, -1))
    monkeypatch.setattr(time, "time", lambda: midnight - 1)
    runtime, pane = managed(86, "idle", True)
    screen, row, col = pane.render()
    pane.render = lambda: (screen.replace("11:58:00", "00:00:00"), row, col)
    monkeypatch.setattr(time, "time", lambda: midnight + 1)
    assert runtime["terminal_exit_state"](_command(pane), "%41", lambda _: None) == "working"


def test_turn_begins_before_paste_with_unchanged_screen(managed, tmp_path):
    runtime, pane = managed(86, "idle", True)

    def admit():
        agy.status(tmp_path, "Example", {"agent_state": "tool_use"})
        return True

    error = runtime["submit_terminal_text"](_command(pane), admit, "%41", "/effort high")
    assert "busy" in error and not pane.mutations


@pytest.mark.parametrize("editor", ["claude", "codex", "dsh", "hermes"])
def test_background_notice_does_not_block_other_editors(monkeypatch, editor):
    runtime, pane = _pane(monkeypatch, editor=editor)
    screen, row, col = pane.render()
    pane.screen = ("● [11:58:00] shell running\n" + screen, row + 1, col)
    assert runtime["terminal_exit_state"](_command(pane), "%41", server._exit_activity(editor)) == "ready"
