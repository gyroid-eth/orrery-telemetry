"""Exit types nothing into an agent whose screen shows a running turn."""
from __future__ import annotations

from pathlib import Path

import pytest

from dashboard import server
from _exit_terminal import ExitTerminal
from test_runtime_activity_harness_matrix import AGY_STATUS, RULE, wait_screen, work_screen

NAME = "ProbeAgent"
BUSY = "The agent is working. Wait for its input prompt and try Exit again."
UNCONFIRMED = "Cannot confirm /exit in the agent input. Check the terminal before trying Exit again."
PROGRAM = {"claude": "claude-code", "agy": "antigravity", "codex": "codex-cli"}
GLYPH = {"claude": "❯", "agy": ">", "codex": "›"}

WORKING = {f"{editor}-{layout}": (editor, work_screen(editor, layout))
           for editor in ("claude", "agy", "codex")
           for layout in ("ordinary", "notice", "below")}
WORKING["claude-auto-mode"] = ("claude", (
    Path(__file__).parent / "fixtures" / "claude-auto-mode-work.txt").read_text().rstrip("\n"))


def waiting_screen(editor):
    """A waiting screen; Exit does not read Antigravity's input while a notice hangs below it."""
    return "\n".join([RULE, "> ", RULE, AGY_STATUS]) if editor == "agy" else wait_screen(editor)


class ScreenTerminal(ExitTerminal):
    """Draw a fixed screen, with the composer row following what was typed."""

    shape = ""
    after_typing = None

    def render(self):
        shape = self.after_typing if self.after_typing and self.input else self.shape
        rows = shape.splitlines()
        glyph = GLYPH[self.editor]
        line = max(i for i, row in enumerate(rows) if row.startswith(glyph))
        if self.input:
            rows[line] = f"{glyph} {self.input}"
        elif self.editor == "codex":  # The native placeholder is dim.
            rows[line] = f"{glyph} \x1b[2mAsk Codex to do anything\x1b[0m"
        return "\n".join(rows) + "\n", line, 2 + len(self.input)


def terminal(monkeypatch, editor, shape, **options):
    program = PROGRAM[editor]
    fake = ScreenTerminal(monkeypatch, server, NAME, editor=editor, **options)
    fake.shape = shape
    monkeypatch.setattr(server, "lookup_agent", lambda *a, **k: {
        "name": NAME, "category": "agent", "program": program, "running": True})
    monkeypatch.setattr(server, "_agent_program", lambda name: program)
    monkeypatch.setattr(server, "_tmux_session_env", lambda *a: None)
    monkeypatch.setattr(server, "_write_exit_refusal_frame", lambda *a, **k: None)
    return fake


@pytest.mark.parametrize("blank_rows", [0, 33], ids=["", "top-of-pane"])
@pytest.mark.parametrize("case", WORKING)
def test_exit_types_nothing_while_the_agent_is_working(monkeypatch, case, blank_rows):
    editor, shape = WORKING[case]
    fake = terminal(monkeypatch, editor, shape + "\n" * blank_rows)

    result = server.do_exit(NAME)

    assert result == {"ok": False, "error": BUSY}
    assert fake.mutations == []


@pytest.mark.parametrize("blank_rows", [0, 33], ids=["", "top-of-pane"])
@pytest.mark.parametrize("case", WORKING)
def test_an_exit_that_waits_for_the_turn_waits_on_the_same_screens(monkeypatch, case, blank_rows):
    editor, shape = WORKING[case]
    fake = terminal(monkeypatch, editor, shape + "\n" * blank_rows)
    monkeypatch.setattr(server, "_tmux", lambda args: fake.pane + "\n")

    assert server._pending_exit_state(NAME) in ("working", "unknown")
    fake.shape = waiting_screen(editor)
    assert server._pending_exit_state(NAME) == "ready"


@pytest.mark.parametrize("editor", PROGRAM)
def test_exit_still_reaches_a_waiting_agent(monkeypatch, editor):
    fake = terminal(monkeypatch, editor, waiting_screen(editor))

    result = server.do_exit(NAME)

    assert result["ok"] is True, result
    assert ("send-keys", "-t", "%41", "C-m") in fake.mutations


@pytest.mark.parametrize("generation", [True, False], ids=["tmux-3.8", "tmux-3.4"])
def test_a_turn_that_starts_after_typing_gets_no_more_keys(monkeypatch, generation):
    options = {} if generation else {"empty_generation_after": 0, "version": "3.4"}
    fake = terminal(monkeypatch, "claude", wait_screen("claude"), **options)
    fake.after_typing = work_screen("claude")

    result = server.do_exit(NAME)

    assert result["ok"] is False, result
    if generation:
        assert result["error"] == UNCONFIRMED and fake.mutations == [("paste", "/exit")]
    else:  # Refused before typing.
        assert fake.mutations == []


@pytest.mark.parametrize("reply_line", [
    "  ✻ Cooking… (12s · ↓ 3k tokens)",
    "  · Checking the build…",
    "  esc to interrupt",
], ids=["indented-spinner", "indented-bullet", "quoted-esc"])
def test_indented_status_lines_in_a_claude_reply_do_not_block_exit(monkeypatch, reply_line):
    screen = "\n".join([
        "⏺ Summary:",
        reply_line,
        "",
        "────────────────────────────────────────",
        "❯",
        "────────────────────────────────────────",
        "  ⏵⏵ auto mode on (shift+tab to cycle)",
    ])
    fake = terminal(monkeypatch, "claude", screen)
    assert server._runtime_activity(screen)[0] == "work"
    with monkeypatch.context() as m:
        m.setattr(server, "_tmux", lambda args: fake.pane + "\n")
        assert server._pending_exit_state(NAME) == "ready"
    result = server.do_exit(NAME)
    assert result["ok"] is True, result
    assert ("send-keys", "-t", "%41", "C-m") in fake.mutations
