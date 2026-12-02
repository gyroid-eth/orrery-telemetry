"""A live Codex Working row with a weekly warning and a hook suffix."""
from pathlib import Path

import pytest

from dashboard import server

FIXTURE = Path(__file__).parent / "fixtures/codex-working-weekly-warning.txt"


@pytest.mark.parametrize("history", ["", "previous code output\n```\n\n"])
def test_codex_working_with_weekly_warning_and_running_hooks_is_work(history):
    parsed = server._parse_runtime(history + FIXTURE.read_text())
    assert (parsed["act_state"], parsed["work_secs"], parsed["work_disp"]) == (
        "work", 637, "10m37s")
    assert parsed["ctx_used"] == 34


@pytest.mark.parametrize("startup_first", [True, False])
def test_codex_working_with_weekly_warning_and_startup_hint_is_work(startup_first):
    head, shortcuts = FIXTURE.read_text().rstrip().rsplit("\n", 1)
    startup = "  Waiting for startup  · esc cancel"
    controls = (startup, shortcuts) if startup_first else (shortcuts, startup)
    parsed = server._parse_runtime("\n".join((head, *controls)))
    assert (parsed["act_state"], parsed["work_secs"], parsed["work_disp"]) == (
        "work", 637, "10m37s")


def test_idle_codex_with_the_same_warning_rows_is_wait():
    text = FIXTURE.read_text().replace(
        "• Working (10m 37s • esc to interrupt) · Running hooks", "• Finished.")
    parsed = server._parse_runtime(text)
    assert parsed["act_state"] == "wait"
    assert parsed["work_secs"] is None
    assert parsed["work_disp"] is None
