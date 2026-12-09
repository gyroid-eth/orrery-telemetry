"""Folded and wrapped approval menus count as waiting for a person.

The captures are Claude Code 2.1.340 and Codex 0.172.0 screens from disposable
folders, answered by a local stand-in model.
"""
from pathlib import Path

import pytest

from dashboard import human_wait, server

FIXTURES = Path(__file__).parent / "fixtures" / "native_activity"
CLAUDE = sorted(FIXTURES.glob("claude-folded-*.txt"))
CODEX = (FIXTURES / "codex-wrapped-footer-36x40.txt").read_text()


def state(text):
    return server._parse_runtime(text)["act_state"]


@pytest.mark.parametrize("path", CLAUDE, ids=lambda path: path.stem)
def test_claude_folded_menu_is_an_approval(path):
    text = path.read_text()
    assert state(text) == "ask"
    activity = server._runtime_activity(text, unknown=None)[0]
    assert human_wait.observe(text, "claude", activity).kind == "approval"


@pytest.mark.parametrize("path", CLAUDE, ids=lambda path: path.stem)
def test_a_menu_with_the_editor_or_other_text_below_is_not_current(path):
    text = path.read_text()
    rule = "─" * 36
    assert state(text + f"\n{rule}\n❯ \n{rule}\n  ⏵⏵ accept edits on (shift+tab to cycle)\n") == "wait"
    assert state(text + "\nThat was the menu.\n") == "wait"


def test_a_quoted_numbered_list_with_the_footer_words_is_not_an_approval():
    assert state("Steps\n 1. open\n 2. close\n Tab to amend · Esc to cancel\n") == "wait"


def test_codex_footer_wrapped_in_a_narrow_pane_is_an_approval():
    assert state(CODEX) == "ask"
    assert state(CODEX.replace("› 1.", "  1.")) == "wait"
    assert state(CODEX.rstrip() + "\n\n• Done.\n") == "wait"
