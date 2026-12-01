"""A live Codex Working row with a weekly warning and a hook suffix."""
from pathlib import Path

from dashboard import server

FIXTURE = Path(__file__).parent / "fixtures/codex-working-weekly-warning.txt"


def test_codex_working_with_weekly_warning_and_running_hooks_is_work():
    parsed = server._parse_runtime(FIXTURE.read_text())
    assert (parsed["act_state"], parsed["work_secs"], parsed["work_disp"]) == (
        "work", 637, "10m37s")
    assert parsed["ctx_used"] == 34


def test_idle_codex_with_the_same_warning_rows_is_wait():
    text = FIXTURE.read_text().replace(
        "• Working (10m 37s • esc to interrupt) · Running hooks", "• Finished.")
    parsed = server._parse_runtime(text)
    assert parsed["act_state"] == "wait"
    assert parsed["work_secs"] is None
    assert parsed["work_disp"] is None
