"""Exercise native statusLine and submission together, without a live pane."""
import json
import subprocess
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
    monkeypatch.setenv("TMUX", f"{tmp_path}/socket,19,8")
    monkeypatch.setenv("TMUX_PANE", "%41")
    monkeypatch.setattr(agy, "_set_steer_proof", lambda *args: None)
    monkeypatch.delenv("AGENTSTACK_GEMINI_STEER_READY", raising=False)
    evening = time.mktime((2026, 1, 1, 22, 25, 0, 0, 0, -1))
    monkeypatch.setattr(time, "time", lambda: evening)

    def setup(width, state, background):
        runtime, pane = _pane(monkeypatch, editor="agy")
        border = "─" * width
        footer = "accept-edits · Gemini Neon (High) · high"
        if width == 120:
            footer = ("? for shortcuts" if state == "idle" else "esc to cancel") + "    " + footer
        tasks = ['  ● [22:24:51] "job running'] * int(background)
        if state == "tool_use":
            tasks.append('  ● [11:59:00] shell running')
        above = ["⣷ Thinking... 3s"] if state == "working" else ["Done."]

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
        pane.samples = 0

        def sample(args, **kwargs):
            assert args[:4] == ["tmux", "-N", "-S", str(tmp_path / "socket")]
            assert "capture-pane" in args and kwargs["timeout"] < 1
            pane.samples += 1
            screen, y, x = pane.render()
            stamp = f"Example|$8|1000|19|%41|400|{width}|32|{y}|{x}|0|0\n"
            return subprocess.CompletedProcess(args, 0, stamp + screen + stamp)

        monkeypatch.setattr(agy.subprocess, "run", sample)
        pane.payload = {"agent_state": state, "cycle_mode": "accept-edits",
                        "conversation_id": "01234567-0123-4567-89ab-0123456789ab",
                        "transcript_path": str(tmp_path / "missing"),
                        "model": {"display_name": "Gemini Neon (High)", "effort": "high"}}
        agy.status(tmp_path, "Example", pane.payload)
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


@pytest.mark.parametrize("change", ["missing", "session", "pane", "pending", "work"])
def test_ambiguous_task_remains_busy(managed, tmp_path, change):
    runtime, pane = managed(86, "idle", True)
    path = agy._status_path(tmp_path, "Example")
    record = json.loads(path.read_text())
    if change == "missing":
        path.unlink()
    else:
        record.update({"work": {"activity": "work"},
                       "session": {"tmux": "Example|$9|1000|19"},
                       "pane": {"pane_owner": "%41|401"}, "pending": {"tool_confirmation_pending": True}
                       }.get(change, {}))
        path.write_text(json.dumps(record))
    assert runtime["terminal_exit_state"](_command(pane), "%41", lambda _: None) == "working"


@pytest.mark.parametrize("count", [1, 2])
def test_unchanged_tasks_overnight(managed, monkeypatch, tmp_path, count):
    runtime, pane = managed(86, "idle", count)
    agy.status(tmp_path, "Example", pane.payload)
    assert pane.samples == 1
    assert "Done." not in agy._status_path(tmp_path, "Example").read_text()
    morning = time.mktime((2026, 1, 2, 10, 18, 0, 0, 0, -1))
    monkeypatch.setattr(time, "time", lambda: morning)
    assert runtime["terminal_exit_state"](_command(pane), "%41", lambda _: None) == "ready"
    assert runtime["submit_terminal_text"](_command(pane), lambda: True, "%41", "/effort high") is None


@pytest.mark.parametrize("old,new", [("Done.", "Done!"), ("Done.", "⣷ Thinking... 1s"),
                                     ("> ", "> x"), ("job", "Job"), ("high", "low")])
def test_change_before_work_callback_blocks_paste(managed, old, new):
    runtime, pane = managed(86, "idle", True)
    screen, row, col = pane.render()
    pane.render = lambda: (screen.replace(old, new), row, col)
    assert runtime["module_api"]("pane_submission")["capture"](_command(pane), "%41").running
    expected = "draft" if old == "> " else "working"
    assert runtime["terminal_exit_state"](_command(pane), "%41", lambda _: None) == expected
    assert runtime["submit_terminal_text"](_command(pane), lambda: True, "%41", "message")
    assert not pane.mutations


@pytest.mark.parametrize("update", [{"agent_state": "working"}, {"pending_input_count": 1},
                                    {"tool_confirmation_pending": True}])
def test_native_revocation(managed, tmp_path, update):
    runtime, pane = managed(86, "idle", True)
    agy.status(tmp_path, "Example", {**pane.payload, **update})
    assert "idle_screen" not in json.loads(agy._status_path(tmp_path, "Example").read_text())
    assert runtime["terminal_exit_state"](_command(pane), "%41", lambda _: None) == "working"


def test_idle_capture_retries_after_missed_footer(managed, monkeypatch, tmp_path):
    sample = agy._idle_screen
    attempts = []

    def late_footer(env, footer):
        attempts.append(footer)
        return sample(env, "old footer" if len(attempts) == 1 else footer)

    monkeypatch.setattr(agy, "_idle_screen", late_footer)
    runtime, pane = managed(86, "idle", True)
    state = runtime["terminal_exit_state"]
    assert state(_command(pane), "%41", lambda _: None) == "working"
    agy.status(tmp_path, "Example", pane.payload)
    assert pane.samples == 1
    now = time.monotonic()
    monkeypatch.setattr(time, "monotonic", lambda: now + 2)
    agy.status(tmp_path, "Example", pane.payload)
    agy.status(tmp_path, "Example", pane.payload)
    assert pane.samples == 2
    assert state(_command(pane), "%41", lambda _: None) == "ready"


@pytest.mark.parametrize("text", ["message", "/effort high", "/exit"])
@pytest.mark.parametrize("change", ["history", "task_gone", "new_proof", "last_check"])
def test_history_changes_after_own_paste_block_enter(managed, tmp_path, text, change):
    runtime, pane = managed(86, "idle", True)
    render = pane.render
    final = False

    def admit():
        nonlocal final
        final = bool(pane.input)
        return True

    def changed():
        screen, row, col = render()
        if pane.input and (change != "last_check" or final):
            screen = screen.replace("Done.", "Done!")
            if change in ("task_gone", "last_check"):
                rows = screen.splitlines()
                del rows[-3:-1]
                screen = "\n".join([*rows, "", ""]) + "\n"
            elif change == "new_proof":
                # A newer idle snapshot matches this screen but did not admit this paste.
                pane.input = ""
                pane.render = lambda: (screen.replace("> " + text, "> "), row, 2)
                agy.status(tmp_path, "Example", {"agent_state": "working"})
                agy.status(tmp_path, "Example", pane.payload)
                pane.input = text
                pane.render = lambda: (screen, row, col)
        return screen, row, col

    pane.render = changed
    if text == "/exit":
        error, _ = runtime["submit_terminal_exit"](_command(pane), admit, "%41")
    else:
        error = runtime["submit_terminal_text"](_command(pane), admit, "%41", text)
    assert error and pane.mutations == [("paste", text)]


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
