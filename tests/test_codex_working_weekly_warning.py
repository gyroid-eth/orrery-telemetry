"""Current Codex work indicators above usage warnings and composer footers."""
from pathlib import Path

import pytest

from dashboard import server

FIXTURE = Path(__file__).parent / "fixtures/codex-working-weekly-warning.txt"

_COMPOSER = "› Ask Codex to do anything\n\n  GPT-6.2-Sol xhigh · Context 66% left · ~/work/project\n"
_EXTENDED_COMPOSER = _COMPOSER + "  · weekly 20% left\n  ← for agents · ? for shortcuts\n"
_STARTUP_COMPOSER = _COMPOSER + "  Waiting for startup  · esc cancel\n"
_WORK_ROW = "• Working (16m 56s • esc to interrupt)\n\n"
_WEEKLY_WARNING = "      ⚠ weekly limit: 20% left · /status\n\n"
_BACKGROUND_WAIT = "• Waiting for background terminal (10m 10s • esc to interrupt)"
_BARE_BACKGROUND_WAIT = "• Waiting for background terminal (10m 10s)"
_COMMAND_DETAIL = "  └ python -m pytest -q…"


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


@pytest.mark.parametrize("warning", [
    "⚠ weekly limit: 20% left · /status",
    "⚠ weekly limit: 20% left · resets at 14:16 on 9 Dec · /status",
    "⚠ weekly limit: only 15% left · /status",
    "⚠ weekly limit: 20% left",
    "⚠ weekly limit: 20% left · resets at 14:16",
    "⚠ weekly 20% left",
    "⚠ 5h limit: only <1% left · resets at 2:16 PM · /status",
    "⚠ daily limit: 20% left · /status",
    "⚠ monthly limit: 20% left · /status",
    "⚠ annual limit: 20% left · /status",
    "⚠ usage limit: 20% left · /status",
    "⚠ secondary usage limit: 20% left · /status",
])
@pytest.mark.parametrize("composer", [_EXTENDED_COMPOSER, _STARTUP_COMPOSER], ids=["wrapped", "startup"])
def test_usage_warning_keeps_current_codex_work(warning, composer):
    parsed = server._parse_runtime(_WORK_ROW + f"      {warning}\n\n" + composer)
    assert (parsed["act_state"], parsed["work_secs"], parsed["work_disp"]) == (
        "work", 1016, "16m56s")


@pytest.mark.parametrize("output", [
    "      weekly limit: 20% left · /status",
    "      ⚠ weekly limit: 101% left · /status",
    "      ⚠ weekly limit: 20% left · resets at the end of the week · /status",
    "      ⚠ weekly limit: 20% left · /status for more information",
])
def test_usage_warning_prose_does_not_revive_old_codex_work(output):
    text = _WORK_ROW + output + "\n\n" + _EXTENDED_COMPOSER
    assert server._runtime_activity(text, unknown=None) == ("wait", "")


def test_current_weekly_warning_after_completed_work_is_idle():
    parsed = server._parse_runtime(
        _WORK_ROW + "• Worked for 16m 56s\n\n" + _WEEKLY_WARNING + _EXTENDED_COMPOSER)
    assert (parsed["act_state"], parsed["work_secs"], parsed["last_disp"]) == (
        "wait", None, "16m56s")


@pytest.mark.parametrize("composer", [_COMPOSER, _EXTENDED_COMPOSER])
def test_codex_work_with_alternate_spinner_frame(composer):
    text = _WORK_ROW.replace("• Working", "◦ Working") + _WEEKLY_WARNING + composer
    assert server._runtime_activity(text, unknown=None) == ("work", text.splitlines()[0])


@pytest.mark.parametrize("rows", [
    _COMPOSER, _EXTENDED_COMPOSER, _WEEKLY_WARNING + _EXTENDED_COMPOSER,
    _WEEKLY_WARNING.lstrip() + _COMPOSER,
], ids=["standard", "wrapped", "wrapped-with-warning", "standard-with-warning"])
@pytest.mark.parametrize("status,seconds", [
    (_BARE_BACKGROUND_WAIT, 610),
    (_BACKGROUND_WAIT, 610),
    ("◦ Waiting for background terminal (10m 10s)", 610),
    ("▌ Waiting for background terminal (3s)", 3),
    ("• Waiting for background terminal (1h 01m 01s)", 3661),
    ("● Waiting for background terminal (10m 10s • esc to…", 610),
])
def test_waiting_for_background_terminal_is_current_work(status, seconds, rows):
    parsed = server._parse_runtime(status + "\n\n" + rows)
    assert (parsed["act_state"], parsed["work_secs"]) == ("work", seconds)


@pytest.mark.parametrize(
    "composer", [_COMPOSER, _EXTENDED_COMPOSER, _STARTUP_COMPOSER], ids=["standard", "wrapped", "startup"])
@pytest.mark.parametrize("status", [
    _BACKGROUND_WAIT,
    _BARE_BACKGROUND_WAIT,
    "• Waiting for background terminal (10m 10s • esc to …",
    "• Starting MCP servers (2/3): fixture (10m 10s • esc to interrupt)",
])
def test_codex_native_status_with_command_detail_is_current_work(composer, status):
    parsed = server._parse_runtime(f"{status}\n{_COMMAND_DETAIL}\n\n{_WEEKLY_WARNING}{composer}")
    assert (parsed["act_state"], parsed["work_secs"], parsed["work_disp"]) == (
        "work", 610, "10m10s")


@pytest.mark.parametrize("history", [
    "",
    _BACKGROUND_WAIT + "\n• Worked for 10m 10s\n",
    _BACKGROUND_WAIT + "\n• Ran python -m pytest -q\n",
    _BACKGROUND_WAIT + "\n  └ another output row\n",
    _BARE_BACKGROUND_WAIT + "\n  └ another output row\n",
    _BARE_BACKGROUND_WAIT + "\n  The previous command finished successfully.\n",
    _BACKGROUND_WAIT + "\n\n",
], ids=["idle", "completed", "tool-output", "multiple-details", "bare-multiple-details",
        "bare-intervening-output", "separated-detail"])
@pytest.mark.parametrize("composer", [_COMPOSER, _EXTENDED_COMPOSER], ids=["standard", "wrapped"])
def test_codex_command_detail_requires_an_adjacent_active_status(history, composer):
    text = f"{history}{_COMMAND_DETAIL}\n\n{_WEEKLY_WARNING}{composer}"
    assert server._runtime_activity(text, unknown=None) == ("wait", "")


@pytest.mark.parametrize("label", ["Waiting for background terminal", "Working", "Starting MCP servers"])
def test_codex_command_detail_cannot_validate_malformed_status(label):
    status = f"• {label} (extra) (10s • esc to interrupt)"
    text = f"{status}\n{_COMMAND_DETAIL}\n\n{_WEEKLY_WARNING}{_EXTENDED_COMPOSER}"
    assert server._runtime_activity(text, unknown=None) == ("wait", "")


@pytest.mark.parametrize("output", [
    "Waiting for background terminal (10m 10s)\n",
    "• Waiting for background terminal to exit (10m 10s)\n",
    "• Waiting for background terminal (10m 10s) is shown here\n",
    "• Waiting for background terminal (999s)\n",
    "  • Waiting for background terminal (10m 10s)\n",
    "  ◦ Waiting for background terminal (10m 10s)\n",
    "• Waiting for background terminal (10m 10s)\n• Finished.\n",
    "```text\n• Waiting for background terminal (10m 10s)\n```\n",
])
@pytest.mark.parametrize("composer", [_COMPOSER, _EXTENDED_COMPOSER])
def test_background_terminal_prose_or_history_is_idle(output, composer):
    text = output + "\n" + _WEEKLY_WARNING + composer
    assert server._runtime_activity(text, unknown=None) == ("wait", "")
