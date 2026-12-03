"""Validate native Codex footer fields independently of activity detection."""

import pytest

from dashboard.terminal_state import codex_composer_footer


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
