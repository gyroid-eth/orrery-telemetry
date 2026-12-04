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


def _wrapped_weekly_screen(suffix):
    # Preserve the captured layout and use a synthetic workspace path.
    return (
        "• Working (2m 15s • esc to interrupt)\n"
        "  └ Tip: Use /theme to choose a syntax highlighting theme.\n\n\n"
        "› Ask Codex to do anything\n\n"
        "  GPT-6.2-Sol high · Context 73% left · ~/workspace/example-terminal-layout"
        f"{suffix}\n"
        "  ← for agents · ? for shortcuts                                         ⚠ 2 warnings · f2 to view\n"
    )


@pytest.mark.parametrize("suffix", [
    pytest.param(" · weekly 37%\n  left", id="before-left"),
    pytest.param(" · weekly\n  37% left", id="before-percent"),
    pytest.param(" ·\n  weekly 37% left", id="before-weekly"),
    pytest.param("\n  · weekly 37% left", id="before-separator"),
    pytest.param("\n  ·\n  weekly\n  0%\n  left", id="all-boundaries"),
    pytest.param(" · weekly\n  100%\n  left", id="maximum-percent"),
    pytest.param(" · weekly   \t37%  left", id="padded-without-wrap"),
])
def test_wrapped_weekly_status_keeps_current_work(suffix):
    parsed = server._parse_runtime(_wrapped_weekly_screen(suffix))
    assert (parsed["act_state"], parsed["work_secs"], parsed["work_disp"]) == (
        "work", 135, "2m15s")
    assert parsed["ctx_used"] == 27
    assert parsed["pane_model"] == "GPT-6.2-Sol"
    assert parsed["codex_card_effort"] == "high"


def test_weekly_separator_can_wrap_below_a_model_without_other_fields():
    screen = _wrapped_weekly_screen("\n  · weekly 37%\n  left").replace(
        " · Context 73% left · ~/workspace/example-terminal-layout", "")
    parsed = server._parse_runtime(screen)
    assert (parsed["act_state"], parsed["work_secs"], parsed["pane_model"]) == (
        "work", 135, "GPT-6.2-Sol")


@pytest.mark.parametrize("suffix", [
    pytest.param(" · weekly 101%\n  left", id="over-maximum"),
    pytest.param(" · weekly\n  00% left", id="leading-zero"),
    pytest.param(" · weekly\n  -1% left", id="negative-percent"),
    pytest.param(" ·\n  weekly allowance\n  37% left", id="prose-after-weekly"),
    pytest.param(" · weekly 37%\n  left afterward", id="extra-text"),
    pytest.param(" · weekly 37%\n  left\n  unrelated output", id="extra-row"),
    pytest.param(" · weekly 42% left\n  · weekly\n  37% left", id="duplicate-weekly"),
    pytest.param(" · weekly 37%", id="truncated"),
    pytest.param(" · weekly 37%\nleft", id="not-indented"),
    pytest.param(" · weekly 37%\n\n  left", id="not-contiguous"),
])
def test_broken_weekly_status_does_not_expose_current_work(suffix):
    parsed = server._parse_runtime(_wrapped_weekly_screen(suffix))
    assert (parsed["act_state"], parsed["work_secs"], parsed["work_disp"]) == (
        "wait", None, None)
    assert parsed["pane_model"] is None


@pytest.mark.parametrize("suffix", [
    " ·\n  weekly 101% allowance",
    " ·\n  weekly allowance 37% left",
    " ·\n  weekly allowance\n  37% left",
    " ·\n  weekly left",
    " ·\n  weekly 37 left afterward",
    " ·\n  weekly 37%",
])
def test_invalid_weekly_line_cannot_be_read_as_a_wrapped_task_name(suffix):
    screen = _wrapped_weekly_screen(suffix)
    screen = screen.split("  ← for agents", 1)[0] + "  ← for agents · ? for shortcuts\n"
    assert server._runtime_activity(screen, unknown=None) == (None, "")


@pytest.mark.parametrize("suffix", [
    " ·\n  weekly report",
    " ·\n  annual report",
    " ·\n  weekly report 25% complete",
    " ·\n  weekly report: 25% left to review",
    " ·\n  annual report: 25% left to review",
    " ·\n  weekly left-to-right rendering audit",
    " ·\n  weekly left sidebar layout review",
    " ·\n  annual left-to-right rendering audit",
    " · Prepare the\n  weekly report",
])
def test_existing_wrapped_task_name_can_contain_the_word_weekly(suffix):
    screen = _wrapped_weekly_screen(suffix)
    screen = screen.split("  ← for agents", 1)[0] + "  ← for agents · ? for shortcuts\n"
    parsed = server._parse_runtime(screen)
    assert (parsed["act_state"], parsed["work_secs"]) == ("work", 135)


_WRAPPED_WARNING = "⚠ weekly limit: 20%\n  left · /status\n\n"
_WRAPPED_FOOTER = _COMPOSER.rstrip() + " · weekly\n  20% left\n  ← for agents · ? for shortcuts\n"


@pytest.mark.parametrize(("status", "seconds"), [
    (_WORK_ROW.rstrip(), 1016),
    (_BACKGROUND_WAIT, 610),
    (_BARE_BACKGROUND_WAIT, 610),
])
@pytest.mark.parametrize("composer", [_COMPOSER, _WRAPPED_FOOTER], ids=["standard", "wrapped-footer"])
def test_wrapped_weekly_warning_preserves_current_codex_work(status, seconds, composer):
    parsed = server._parse_runtime(f"{status}\n\n{_WRAPPED_WARNING}{composer}")
    assert (parsed["act_state"], parsed["work_secs"]) == ("work", seconds)


def test_wrapped_weekly_warning_follows_background_wait_with_command_detail():
    warning = "      ⚠ weekly limit:\n        20% left · resets\n        at 14:16 on 9 Dec · /status\n\n"
    text = f"{_BACKGROUND_WAIT}\n{_COMMAND_DETAIL}\n\n{warning}{_WRAPPED_FOOTER}"
    assert server._runtime_activity(text, unknown=None) == ("work", _BACKGROUND_WAIT)


@pytest.mark.parametrize("warning", [
    "⚠ weekly limit: 101%\n  left · /status\n",
    "⚠ weekly limit: 20%\n  left · /status for more information\n",
    "⚠ weekly limit: 20%\n\n  left · /status\n",
    "⚠ weekly limit: 20%\nleft · /status\n",
    "⚠ weekly limit: 20%\n  left · /status\n  more output\n",
    "```text\n⚠ weekly limit: 20%\n  left · /status\n```\n",
    "• Worked for 10m 10s\n\n" + _WRAPPED_WARNING,
])
def test_wrapped_weekly_warning_cannot_revive_inactive_background_work(warning):
    text = f"{_BACKGROUND_WAIT}\n\n{warning}{_WRAPPED_FOOTER}"
    assert server._runtime_activity(text, unknown=None) == ("wait", "")


@pytest.mark.parametrize("history", [
    _WORK_ROW + "  The previous command finished successfully.\n",
    _WORK_ROW.rstrip() + "\n" + _COMMAND_DETAIL + "\n  └ another output row\n",
    "• Working (extra) (10s • esc to interrupt)\n",
], ids=["completed-output", "two-details", "malformed-spinner"])
@pytest.mark.parametrize("indent", ["", "    "], ids=["unindented-warning", "indented-warning"])
def test_wrapped_weekly_warning_requires_current_native_work_with_standard_footer(history, indent):
    text = f"{history}\n{indent}{_WRAPPED_WARNING}{_COMPOSER}"
    assert server._runtime_activity(text, unknown=None) == ("wait", "")


def test_wrapped_weekly_warning_requires_verified_codex_footer():
    prose_composer = "› Review this example\n\nA note about Context 66% left in prose.\n"
    text = f"{_BACKGROUND_WAIT}\n\n{_WRAPPED_WARNING}{prose_composer}"
    assert server._runtime_activity(text, unknown=None) == ("wait", "")


@pytest.mark.parametrize(("status", "seconds"), [
    pytest.param("  esc to interrupt", None, id="interrupt-hint"),
    pytest.param("•\n  Working (10s • esc to interrupt)", 10, id="split-spinner"),
])
def test_current_work_indicator_below_wrapped_weekly_warning(status, seconds):
    text = f"{_WRAPPED_WARNING}{status}\n\n{_COMPOSER}"
    parsed = server._parse_runtime(text)
    assert (parsed["act_state"], parsed["work_secs"]) == ("work", seconds)


@pytest.mark.parametrize("status", [_WORK_ROW.strip(), _BACKGROUND_WAIT])
@pytest.mark.parametrize("placement", ["before-footer", "after-footer"])
@pytest.mark.parametrize("composer", [_COMPOSER, _WRAPPED_FOOTER, _STARTUP_COMPOSER])
def test_native_wrapped_warning_below_empty_prompt_retains_only_current_work(status, placement, composer):
    if placement == "before-footer":
        head, footer = composer.split("\n\n", 1)
        decorated = f"{head}\n\n{_WRAPPED_WARNING}{footer}"
    else:
        decorated = composer + _WRAPPED_WARNING
    assert server._runtime_activity(f"{status}\n\n{decorated}") == ("work", status)
    reply = "  Closed the previous command."
    assert server._runtime_activity(f"{status}\n{reply}\n\n{decorated}") == ("wait", "")


def test_warning_inside_a_codex_draft_does_not_prove_an_extended_footer():
    text = _WRAPPED_FOOTER.replace("› Ask Codex to do anything", "› Draft this example", 1)
    text = text.replace("\n\n", "\n  " + _WRAPPED_WARNING, 1)
    # There is no blank boundary between the warning and the model-looking
    # draft text, so ignoring the warning would authorize a fake footer.
    text = text.replace("left · /status\n\n", "left · /status\n")
    assert server._runtime_activity(_WORK_ROW + text, unknown=None) == (None, "")


def test_split_work_indicator_with_a_warning_below_the_codex_prompt():
    status = "•\n  Working (10s • esc to interrupt)"
    screen = f"{status}\n\n{_COMPOSER}{_WRAPPED_WARNING}"
    parsed = server._parse_runtime(screen)
    assert (parsed["act_state"], parsed["work_secs"]) == ("work", 10)


@pytest.mark.parametrize("placement", ["before-footer", "after-footer"])
@pytest.mark.parametrize("wrapped_draft", [False, True])
def test_codex_draft_with_a_native_warning_and_background_wait(placement, wrapped_draft):
    draft = "› Keep my unsent draft"
    if wrapped_draft:
        draft += "\n  with a continuation"
    footer = _WRAPPED_FOOTER.split("\n\n", 1)[1]
    if placement == "before-footer":
        decoration = _WRAPPED_WARNING.rstrip() + "\n" + footer
    else:
        decoration = footer + _WRAPPED_WARNING
    screen = f"{_BACKGROUND_WAIT}\n\n{draft}\n\n{decoration}"
    parsed = server._parse_runtime(screen)
    assert (parsed["act_state"], parsed["work_secs"]) == ("work", 610)
    assert server._runtime_activity(screen.replace(_BACKGROUND_WAIT, "• Finished the task.")) == ("wait", "")
