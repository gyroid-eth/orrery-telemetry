"""Folded and wrapped approval menus count as waiting for a person.

The captures are Claude Code 2.1.340 and Codex 0.172.0 screens from disposable
folders, answered by a local stand-in model.
"""
from pathlib import Path

import json

import pytest

from dashboard import human_wait, server

FIXTURES = Path(__file__).parent / "fixtures" / "native_activity"
CLAUDE = sorted(FIXTURES.glob("claude-folded-*.txt"))
CODEX = (FIXTURES / "codex-wrapped-footer-36x40.txt").read_text()
CODEX_HEADING = "  Would you like to run the\n  following command?"
CODEX_DECLINE = "  2. No, and tell Codex what to do\n     differently (esc)\n"
CODEX_UNWRAPPED = CODEX.replace("  Press enter to confirm or esc to\n  cancel",
                                "  Press enter to confirm or esc to cancel")


def state(text):
    return server._parse_runtime(text)["act_state"]


def approval_notifies_parent(text, program, tmp_path):
    activity = server._runtime_activity(text, unknown=None)[0]
    assert activity == "ask"
    screen = human_wait.observe(text, program, activity)
    assert isinstance(screen, human_wait.Screen) and screen.kind == "approval"
    mail = []
    monitor = human_wait.Monitor(tmp_path / "human-waits.json",
                                lambda row, evidence: mail.append((row["parent"], evidence)) or "sent")
    sample = dict(name="ChildCurie", program=program, agent_id=2, project_key="/fixture",
                  generation="101:$1:17:23", parent="ParentNewton", human_wait=screen)
    wait = human_wait.wait_seconds(screen.kind)
    for capture in (*range(0, wait, 10), wait - 1):
        monitor.tick([{**sample, "capture_id": capture}])
    assert not mail
    for capture in (wait, wait + 10):
        monitor.tick([{**sample, "capture_id": capture}])
    assert mail == [("ParentNewton", screen)]
    return screen


@pytest.mark.parametrize("path", CLAUDE, ids=lambda path: path.stem)
def test_claude_folded_menu_is_an_approval(path, tmp_path):
    screen = approval_notifies_parent(path.read_text(), "claude", tmp_path)
    assert screen.lines == ("Tab to amend · Esc to cancel",)


@pytest.mark.parametrize("path", CLAUDE, ids=lambda path: path.stem)
def test_a_menu_with_the_editor_or_other_text_below_is_not_current(path):
    text = path.read_text()
    rule = "─" * 36
    assert state(text + f"\n{rule}\n❯ \n{rule}\n  ⏵⏵ accept edits on (shift+tab to cycle)\n") == "wait"
    assert state(text + "\nThat was the menu.\n") == "wait"


def test_a_quoted_numbered_list_with_the_footer_words_is_not_an_approval():
    text = "Do you want to see the steps?\n ❯ 1. open\n 2. close\n Tab to amend · Esc to cancel\n"
    assert state(text) == "wait"
    assert human_wait.observe(text, "claude", "ask") is None


def test_codex_footer_wrapped_in_a_narrow_pane_is_an_approval(tmp_path):
    screen = approval_notifies_parent(CODEX, "codex", tmp_path)
    assert screen.lines == ("Would you like to run the following command?",
                            "Press enter to confirm or esc to cancel")


def test_codex_wrapped_allow_for_session_can_have_focus():
    choices = "› 2. Yes, and don't ask again for\n     this command in this session (a)\n"
    text = CODEX.replace("› 1.", "  1.").replace(CODEX_DECLINE, choices + CODEX_DECLINE.replace("2.", "3."))
    assert state(text) == "ask"
    assert human_wait.observe(text, "codex", "ask").kind == "approval"


def test_codex_other_approval_still_appears_in_the_roster():
    text = CODEX_UNWRAPPED.replace(CODEX_HEADING, "  Would you like to make the following edits?")
    assert state(text) == "ask"
    assert human_wait.observe(text, "codex", "ask") is None


def test_claude_detailed_decline_notifies_parent(tmp_path):
    # The bridge's test_reader_approval.py CHOICE3 dialog.
    text = """Do you want to proceed?
❯ 1. Yes
  2. Yes, and don't ask again for npm commands in ./project
  3. No, and tell Claude what to do differently (esc)
Esc to cancel · Tab to amend"""
    assert approval_notifies_parent(text, "claude", tmp_path).lines == ("Esc to cancel · Tab to amend",)


def test_legacy_codex_yes_no_still_appears_in_the_roster():
    text = "Would you like to run this command?\n› 1. Yes\n  2. No\nPress enter to confirm or esc to cancel"
    assert state(text) == "ask"
    assert human_wait.observe(text, "codex", "ask") is None


def test_antigravity_command_approval_still_notifies_parent(tmp_path):
    captures = json.loads((FIXTURES / "approval-captures.json").read_text())["cases"]
    text = next(case["active"] for case in captures if case["id"] == "agy-command")
    assert approval_notifies_parent(text, "agy", tmp_path).lines == ("Run this command?",)


@pytest.mark.parametrize("fence", ["```text"])
def test_open_fenced_codex_example_is_not_an_approval(fence):
    text = f"{fence}\n{CODEX}"
    assert state(text) == "wait"
    assert human_wait.observe(text, "codex", "ask") is None


@pytest.mark.parametrize("text", [
    pytest.param(CODEX.replace("› 1.", "  1."), id="no-focus"),
    pytest.param(CODEX.replace("  2. No", "› 2. No"), id="two-focused-choices"),
    pytest.param(CODEX.replace(CODEX_HEADING, "  Command log"), id="no-heading"),
    pytest.param(CODEX.replace(CODEX_DECLINE, ""), id="missing-choice"),
    pytest.param(CODEX.replace("differently (esc)", "next"), id="unrelated-choice"),
    pytest.param(CODEX_UNWRAPPED.replace(CODEX_DECLINE, ""), id="missing-choice-with-unwrapped-footer"),
    pytest.param(CODEX + "\n• Done.\n", id="later-output"),
])
def test_codex_incomplete_or_stale_approval_is_not_current(text):
    assert state(text) == "wait"
    assert human_wait.observe(text, "codex", "ask") is None


def test_a_leftover_closing_fence_does_not_hide_a_real_approval():
    # History can cut an earlier opener off, leaving a lone fence above the card.
    text = f"done\n```\n\n{CODEX}"
    assert state(text) == "ask"
    assert human_wait.observe(text, "codex", "ask") is not None
