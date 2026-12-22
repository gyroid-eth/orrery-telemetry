"""Validate native Codex footer fields independently of activity detection."""

import pytest

from dashboard.terminal_state import codex_composer_footer, codex_conversation_open, current_modal_activity


@pytest.mark.parametrize("duplicate", [
    pytest.param("\n  · weekly\n  37% left", id="separator-on-continuation"),
    pytest.param(" · weekly\n  37% left", id="separator-on-model-row"),
])
def test_codex_rejects_wrapped_weekly_field_after_inline_weekly_field(duplicate):
    model = "  GPT-6.2-Sol high · Context 73% left · ~/workspace · weekly 42% left"
    controls = "  ← for agents · ? for shortcuts"
    assert codex_composer_footer(["", model, controls], "Ask Codex to do anything") is not None

    suffix = ["", *(model + duplicate).splitlines(), controls]
    assert codex_composer_footer(suffix, "Ask Codex to do anything") is None


@pytest.mark.parametrize("task_name", [
    "weekly report: 25% left to review",
    "weekly review 25% left to summarize",
    "weekly report: 25% left",
])
def test_codex_accepts_wrapped_task_name_with_percentage_left(task_name):
    footer = codex_composer_footer([
        "",
        "  GPT-6.2-Sol high · Context 73% left · ~/workspace ·",
        f"  {task_name}",
        "  ← for agents · ? for shortcuts",
    ], "Ask Codex to do anything")
    assert footer == ("GPT-6.2-Sol", "high", True)


def test_claude_approval_footer_accepts_report_clause_and_rejects_unknown():
    base = ["Do you want to proceed?", "❯ 1. Yes", "  2. No"]
    footer = "Esc to cancel · Tab to amend · ctrl+x r to report unwanted prompt"
    assert current_modal_activity([*base, footer]) == "ask"
    assert current_modal_activity([*base, "Esc to cancel · Tab to amend · unknown clause"]) is None


RULE = "─" * 80
CODEX_STATUS = "  GPT-6.3-Astra default · ~/work · Read ORRERY task inbox"
CODEX_KEYS = "  ← for agents · ? for shortcuts                       ⚠ 1 warning · f2 to view"


@pytest.mark.parametrize("rows,opened", [
    (["  Worked for 28s • 22:39", RULE, "› Ask Codex to do anything", RULE, CODEX_STATUS, CODEX_KEYS], True),
    (["• Working (3s • esc to interrupt)", RULE, "› Ask Codex to do anything", RULE, CODEX_STATUS, CODEX_KEYS], True),
    ([RULE, "› Ask Codex to do anything", RULE, "  GPT-6.3-Astra low · /a/long/folder/name/that/", "  goes-on · A title that",
      "  wraps", CODEX_KEYS], True),
    (["  Resuming session…", RULE, "› Ask Codex to do anything", RULE, "  ? for shortcuts"], False),
    ([RULE, "› a draft", RULE, CODEX_STATUS, CODEX_KEYS], False),
    (["  Meet GPT-6 Luna", "› 1. Try new model", "  2. Use existing model", "", "  enter/esc confirm · ^c quit"], False),
    (["$ codex resume", "Error: no such session"], False)])
def test_codex_0_179_is_open_once_its_status_row_names_a_model(rows, opened):
    assert codex_conversation_open("\n".join(rows) + "\n") is opened
