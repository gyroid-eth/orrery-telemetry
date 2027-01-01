"""Codex 0.175 frames the input box with a rule and wraps its status rows.

The border above and below ``› Ask Codex to do anything`` belongs to the input
box, and a narrow pane wraps the model/context/weekly status across two rows.
Neither may hide a live work block, and neither may turn an idle screen into
work.
"""
from pathlib import Path

import pytest

from dashboard import server

FIXTURES = Path(__file__).parent / "fixtures"
_WORK = FIXTURES / "codex-0.175-working-frame.txt"
_IDLE = FIXTURES / "codex-0.175-idle-frame.txt"
_PROMPT = "› Ask Codex to do anything"
_BORDER = "─" * 69


def _rows(path):
    return path.read_text().splitlines()


def _is_border(row):
    return bool(row.strip()) and set(row.strip()) == {"─"}


def _without_rules(rows):
    return [row for row in rows if not _is_border(row)]


def _joined_status(rows):
    """Merge the two status rows that the narrow pane wrapped mid-path."""
    joined = []
    index = 0
    while index < len(rows):
        row = rows[index]
        if (row.startswith("  GPT-") and row.endswith("-")
                and index + 1 < len(rows) and rows[index + 1].startswith("  ")
                and not rows[index + 1].lstrip().startswith("←")):
            joined.append(row + rows[index + 1].strip())
            index += 2
            continue
        joined.append(row)
        index += 1
    return joined


def _with_border(rows):
    """Put one rule above and one below the prompt, as Codex 0.175 renders."""
    prompt = rows.index(_PROMPT)
    return rows[:prompt] + [_BORDER, _PROMPT, _BORDER] + rows[prompt + 1:]


def _screen(rows):
    return "\n".join(rows) + "\n"


@pytest.mark.parametrize("path,state", [
    pytest.param(_WORK, "work", id="working"),
    pytest.param(_IDLE, "wait", id="idle"),
])
def test_canonical_capture_reads_the_current_state(path, state):
    parsed = server._parse_runtime(path.read_text())
    assert parsed["act_state"] == state


def test_working_capture_keeps_its_elapsed_time():
    parsed = server._parse_runtime(_WORK.read_text())
    assert (parsed["act_state"], parsed["work_secs"], parsed["work_disp"]) == (
        "work", 144, "2m24s")


@pytest.mark.parametrize("state,path", [
    pytest.param("work", _WORK, id="working"),
    pytest.param("wait", _IDLE, id="idle"),
])
@pytest.mark.parametrize("framed,wrapped", [
    pytest.param(False, False, id="plain"),
    pytest.param(True, False, id="border-only"),
    pytest.param(False, True, id="wrap-only"),
    pytest.param(True, True, id="border-and-wrap"),
])
def test_each_layout_variant_reads_the_same_state(state, path, framed, wrapped):
    rows = _rows(path)
    if not wrapped:
        rows = _joined_status(rows)
    if not framed:
        rows = _without_rules(rows)
    activity = server._runtime_activity(_screen(rows))
    assert activity[0] == state


def test_border_alone_does_not_create_or_hide_work():
    plain = _joined_status(_without_rules(_rows(_WORK)))
    framed = _with_border(plain)
    assert server._runtime_activity(_screen(plain))[0] == "work"
    assert server._runtime_activity(_screen(framed))[0] == "work"
    assert server._runtime_activity(_screen(framed))[1].startswith("• Working")


def test_wrapped_status_alone_does_not_hide_work():
    plain = _joined_status(_without_rules(_rows(_WORK)))
    wrapped = _without_rules(_rows(_WORK))
    assert server._runtime_activity(_screen(plain))[0] == "work"
    assert server._runtime_activity(_screen(wrapped))[0] == "work"


def test_a_reply_above_the_framed_composer_stays_waiting():
    rows = _rows(_WORK)
    work = next(index for index, row in enumerate(rows) if row.startswith("• Working"))
    rows.insert(work + 1, "  Closed the previous command.")
    assert server._runtime_activity(_screen(rows))[0] == "wait"


# The actual 80-column Astra capture has no blank separator after the bottom
# border, and the Japanese task footer wraps. Preserve the display width using
# a synthetic path with the same number of terminal columns.
_NARROW_FRAME = "─" * 80
_NARROW_FOOTER = (
    "  GPT-6.3-Astra ultra · ~/.agentstack/worktrees/FixtureABCDEFGHI · 監査する共同命\n"
    "  名実験の退行\n"
    "  ← for agents · ? for shortcuts                      ⚠ 2 warnings · f2 to view\n"
)
_NARROW_SPINNER = "• Working (31m 39s • esc to interrupt) · 1 background terminal running · /ps to…\n"
_NARROW_TIP = "  └ Tip: Use /archive to archive the current session.\n"


def _narrow_frame(history="", footer=_NARROW_FOOTER):
    return history + f"\n{_NARROW_FRAME}\n» Ask Codex to do anything\n{_NARROW_FRAME}\n" + footer


@pytest.mark.parametrize("tip", ["", _NARROW_TIP])
def test_narrow_framed_task_footer_keeps_live_elapsed(tip):
    parsed = server._parse_runtime(_narrow_frame(_NARROW_SPINNER + tip))
    assert (parsed["act_state"], parsed["work_secs"]) == ("work", 1899)


def test_narrow_framed_task_footer_stays_idle_after_reply():
    assert server._runtime_activity(_narrow_frame(_NARROW_SPINNER + "• Finished.\n")) == ("wait", "")


@pytest.mark.parametrize("warnings", [True, False])
def test_current_framed_interrupt_control_is_work_even_between_spinner_frames(warnings):
    footer = _NARROW_FOOTER.replace("? for shortcuts", "esc to interrupt")
    if not warnings:
        footer = footer.split("⚠", 1)[0].rstrip() + "\n"
    assert server._runtime_activity(_narrow_frame(footer=footer), unknown=None) == ("work", "")


@pytest.mark.parametrize("width,warning", [(47, "     ⚠ 2 · f2"), (80, ""), (80, "     ⚠ 2 warnings · f2 to view")])
@pytest.mark.parametrize("control", ["tab to queue message", "← for agents"])
def test_streaming_control_below_composer(width, warning, control):
    rule = "─" * width
    draft = "Draft text\n  continued" if control.startswith("tab") else "Ask Codex to do anything"
    frame = f"{rule}\n› {draft}\n{rule}\n  Status\n"
    live = f"  {control} · esc to interrupt{warning}"
    assert server._parse_runtime(frame + live)["act_state"] == "work"
    assert server._runtime_activity("› Draft\n" + live, unknown=None)[0] != "work"
    assert server._runtime_activity("This is a quote:\n```\n" + frame + live + "\n```")[0] != "work"
    idle = frame + "  ← for agents · ? for shortcuts"
    for screen in (idle, live + "\n" + idle, frame + live + " later", frame + live + "\n  Done"):
        assert server._runtime_activity(screen)[0] == "wait"


def test_unframed_interrupt_prose_is_not_work():
    footer = _NARROW_FOOTER.replace("? for shortcuts", "esc to interrupt")
    assert server._runtime_activity("» Ask Codex to do anything\n" + footer, unknown=None)[0] != "work"


def test_wrong_interrupt_control_is_not_work():
    footer = _NARROW_FOOTER.replace("? for shortcuts", "esc to interrupt your command")
    assert server._runtime_activity(_narrow_frame(footer=footer), unknown=None)[0] != "work"


def test_completed_reply_with_lingering_interrupt_footer_stays_work_until_redrawn():
    # The native interrupt control remains display evidence for this frame.
    # Prose such as "Finished" is not a provider-independent completion signal.
    history = _NARROW_SPINNER + "• Finished.\n"
    footer = _NARROW_FOOTER.replace("? for shortcuts", "esc to interrupt")
    assert server._runtime_activity(_narrow_frame(history, footer)) == ("work", "")
    assert server._runtime_activity(_narrow_frame(history)) == ("wait", "")


@pytest.mark.parametrize("history", [
    "• Previous status: • Reviewing changes (17s • esc to interrupt)\n",
    "• The log says (17s • elapsed) and ends with (esc to interrupt)\n",
])
@pytest.mark.parametrize("queue", ["", "• Queued follow-up inputs\n  ? 1 question\n    ⇧← to answer\n"])
def test_named_work_quoted_or_separated_controls_stay_waiting(history, queue):
    screen = _narrow_frame(history + queue)
    assert server._runtime_activity(screen) == ("wait", "")
    parsed = server._parse_runtime(screen)
    assert (parsed["act_state"], parsed["work_secs"]) == ("wait", None)


_PERSISTENT_CONTROL = "  ← for agents · esc to interrupt      ∞ Persistent (2h 06m 11s) · ⚠ 3 · f2"
_PERSISTENT_IDLE = _PERSISTENT_CONTROL.replace("esc to interrupt", "? for shortcuts")


@pytest.mark.parametrize("control", [
    _NARROW_FOOTER.partition("  ←")[0] + _PERSISTENT_CONTROL,
    _PERSISTENT_CONTROL.replace("2h 06m 11s", "10h 00m 05s").replace("⚠ 3", "⚠ 12") + "  \n\n",
], ids=["compact-warning", "padding"])
def test_persistent_interrupt_between_spinner_frames_is_work_without_a_turn_clock(control):
    screen = _narrow_frame(footer=control)
    assert server._runtime_activity(screen, unknown=None) == ("work", "")
    parsed = server._parse_runtime(screen)
    assert (parsed["act_state"], parsed["work_secs"]) == ("work", None)
    assert server._exit_activity("codex-cli")(screen) == "work"


def test_persistent_timer_neither_replaces_turn_time_nor_keeps_a_finished_turn_working():
    parsed = server._parse_runtime(_narrow_frame(_NARROW_SPINNER, _PERSISTENT_CONTROL))
    assert (parsed["act_state"], parsed["work_secs"]) == ("work", 1899)
    idle = _narrow_frame(_NARROW_SPINNER + "• Finished.\n", _PERSISTENT_IDLE)
    assert server._runtime_activity(idle, unknown=None) == ("wait", "")
    assert server._exit_activity("codex-cli")(idle) is None


@pytest.mark.parametrize("control", [
    _PERSISTENT_CONTROL.replace("06m", "60m"),
    _PERSISTENT_CONTROL.replace("11s", "64s"),
    _PERSISTENT_CONTROL.replace("⚠ 3", "⚠ many"),
    _PERSISTENT_CONTROL.removesuffix(" · f2"),
    _PERSISTENT_CONTROL + " in the log",
    _PERSISTENT_CONTROL + "\n  More output",
], ids=["minutes", "seconds", "count", "clipped", "prose", "later-output"])
def test_persistent_interrupt_needs_a_complete_last_control(control):
    assert server._runtime_activity(_narrow_frame(footer=control), unknown=None)[0] != "work"


def test_persistent_interrupt_in_text_is_not_a_live_control():
    unframed = "› Ask Codex to do anything\n" + _PERSISTENT_CONTROL
    draft = _narrow_frame(footer=_PERSISTENT_IDLE).replace(
        "Ask Codex to do anything", "Example\n" + _PERSISTENT_CONTROL)
    for text in (unframed, draft, _narrow_frame(_PERSISTENT_CONTROL, _PERSISTENT_IDLE)):
        assert server._runtime_activity(text, unknown=None)[0] != "work"


# An 80-column Codex 0.179 capture without the box, using a synthetic task and path.
def _persistent_screen(history, left, right):
    return (history + "\n› Ask Codex to do anything\n\n"
            "  GPT-6.3-Astra persistent · ~/.agentstack/worktrees/FixtureABCD · Fetch the\n"
            "  canonical task\n"
            f"  {left}{right:>{77 - len(left)}}\n")


@pytest.mark.parametrize("left,right", [
    ("← for agents", "∞ Persistent (31m 39s) · ⚠ 5 warnings · f2 to view"),
    ("← for agents · ? for shortcuts", "∞ Persistent (31m 39s)"),
    ("? for shortcuts", "  Persistent (31m 39s)"),
    ("? for shortcuts", "∞ Sleeping"),
], ids=["captured", "no-warning", "blank-infinity", "sleeping"])
def test_persistent_state_beside_the_controls_keeps_the_live_turn(left, right):
    parsed = server._parse_runtime(_persistent_screen(_NARROW_SPINNER + _NARROW_TIP, left, right))
    assert (parsed["act_state"], parsed["work_secs"]) == ("work", 1899)


def test_persistent_interrupt_without_the_box_is_work_between_spinner_frames():
    screen = _persistent_screen(
        "  2 background terminals running · /ps to view · /stop to close\n",
        "← for agents · esc to interrupt", "∞ Persistent (31m 39s) · ⚠ 5 · f2")
    assert server._runtime_activity(screen, unknown=None) == ("work", "")
    assert server._exit_activity("codex-cli")(screen) == "work"


def test_idle_persistent_session_stays_waiting_and_names_its_effort():
    screen = _persistent_screen(
        _NARROW_SPINNER + "• Finished.\n",
        "← for agents · ? for shortcuts", "∞ Persistent · ⚠ 5 warnings · f2 to view")
    assert server._runtime_activity(screen, unknown=None) == ("wait", "")
    assert server.codex_model_effort(screen) == ("GPT-6.3-Astra", "persistent")
