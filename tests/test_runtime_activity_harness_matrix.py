"""Current pane activity and real tmux captures for the five native layouts."""
import json
import shutil
import sys
from pathlib import Path

import pytest

from _s1_tui import isolated_terminal, poll
from dashboard import harness_activity, server


RULE = "─" * 58
CLAUDE_SPINNER = "✽ Flummoxing… (4m 44s · ↓ 18.6k tokens)"
CLAUDE_NOTICE = "                      ✔ Update installed · /restart to apply"
CLAUDE_WARNING = (
    "  ⚠ Not loaded: your /ship. Rename it or set CLAUDE_CODE_DISABLE_SHIP=1, then restart. The\n"
    "  variable turns off the built-in /ship and /steward. To turn off only the built-in /ship,\n"
    '  set "ship-local": "off" under "skillOverrides" in a settings file, then restart'
)
CLAUDE_STATUS = "  workspace | Opus 5.5 | ctx: 34% used"
CLAUDE_MODE = "  ⏵⏵ auto mode on (shift+tab to cycle)"
CODEX_SPINNER = "• Working (10s • esc to interrupt)"
CODEX_NOTICE = "  └ Tip: Use /status to see plan limits"
CODEX_WARNING = "  ⚠ weekly limit: 18% left · resets\n    at 14:16 on 9 Dec · /status"
CODEX_STATUS = "  gpt-6.2-sol xhigh · Context 66% left"
# agy draws two spaces after the spinner glyph.
AGY_SPINNER = "⣟  Working..."
AGY_NOTICE = "● [15:56:46] 20m timer running"
AGY_STATUS = "accept-edits · Gemini 4 Neon (High) · high"
DSH_SPINNER = "● Searching… (12s · ↓ 64 tokens)"
DSH_NOTICE = "                                 Settings saved"
DSH_STATUS = "  fixture │ ctx 16% (158k/1.0m)"
HERMES_SPINNER = "☤ fixture │ ~32.2K/1M │ [░░░░░░░░░░] ~3% │ .. ─ fixture task"
HERMES_NOTICE = "  ↳ Fixture profile settings were refreshed"
SPINNERS = {"claude": CLAUDE_SPINNER, "codex": CODEX_SPINNER, "agy": AGY_SPINNER,
            "dsh": DSH_SPINNER, "hermes": HERMES_SPINNER}
PROGRAMS = tuple(SPINNERS)


def activity(program, screen):
    if program in {"dsh", "hermes"}:
        return harness_activity.parse_activity(screen, program)
    return server._runtime_activity(screen)[0]


def work_screen(program, layout="ordinary"):
    spinner = SPINNERS[program]
    if program == "claude":
        preface = [spinner, CLAUDE_NOTICE] if layout == "notice" else [spinner]
        suffix = [CLAUDE_WARNING] if layout == "below" else []
        return "\n".join([*preface, RULE, "❯ ", RULE, *suffix, CLAUDE_STATUS, CLAUDE_MODE])
    if program == "codex":
        preface = [spinner, CODEX_NOTICE] if layout == "notice" else [spinner]
        suffix = [CODEX_WARNING] if layout == "below" else []
        return "\n".join([*preface, "", "› Ask Codex to do anything", "", *suffix, CODEX_STATUS])
    if program == "agy":
        preface = [spinner, AGY_NOTICE] if layout == "notice" else [spinner]
        suffix = [AGY_NOTICE.replace(" timer ", " timer\n  "), RULE] if layout == "below" else []
        return "\n".join([*preface, RULE, "> ", RULE, *suffix, AGY_STATUS])
    if program == "dsh":
        preface = [spinner, DSH_NOTICE] if layout == "notice" else [spinner]
        return "\n".join([*preface, f"  ╭{RULE}╮", "  ⌸ ❯           ⛶", f"  ╰{RULE}╯",
                          DSH_STATUS, "   esc to interrupt"])
    preface = [spinner, HERMES_NOTICE] if layout == "notice" else [spinner]
    return "\n".join([*preface, RULE, "☤ ❯ cli.tui.placeholder_busy", RULE])


def wait_screen(program):
    if program == "claude":
        return "\n".join([RULE, "❯ ", RULE, CLAUDE_WARNING, CLAUDE_STATUS, CLAUDE_MODE])
    if program == "codex":
        return "\n".join(["› Ask Codex to do anything", "", CODEX_STATUS, CODEX_WARNING])
    if program == "agy":
        return "\n".join([RULE, "> ", RULE, AGY_NOTICE, RULE, AGY_STATUS])
    if program == "dsh":
        return "\n".join([f"  ╭{RULE}╮", "  ⌸ ❯           ⛶", f"  ╰{RULE}╯",
                          DSH_STATUS, "   ? for shortcuts"])
    return "\n".join([RULE, "fixture ❯", RULE])


@pytest.mark.parametrize("program", PROGRAMS)
@pytest.mark.parametrize("layout", ["ordinary", "notice"])
def test_current_activity_with_and_without_a_notice(program, layout):
    assert activity(program, work_screen(program, layout)) == "work"


# The verified below-input warnings are Claude's skill collision, Codex
# usage, and Antigravity's timer area. dsh draws a one-line toast above
# PromptInput. Hermes normally keeps its status above the prompt.
@pytest.mark.parametrize("program", ["claude", "codex", "agy"])
def test_current_activity_with_native_diagnostics_below_the_prompt(program):
    assert activity(program, work_screen(program, "below")) == "work"


@pytest.mark.parametrize("program", PROGRAMS)
@pytest.mark.parametrize("history", ["completed", "old-spinner", "fence", "interrupt-prose"])
def test_current_idle_input_ignores_historical_output(program, history):
    prefix = {
        "completed": "The requested work is complete.",
        "old-spinner": SPINNERS[program] + "\n  The earlier command completed.",
        "fence": "Output example:\n```text\n" + work_screen(program) + "\n```",
        "interrupt-prose": 'The documentation mentions "esc to interrupt".',
    }[history]
    assert activity(program, prefix + "\n\n" + wait_screen(program)) == "wait"


@pytest.mark.parametrize("program,state", [
    ("claude", "work"), ("claude", "wait"),
    ("codex", "work"), ("codex", "wait"),
    ("dsh", "work"), ("dsh", "wait"), ("dsh", "ask"),
    ("hermes", "work"), ("hermes", "wait"),
    ("agy", "work"), ("agy", "wait"),
])
def test_five_harness_activity_table(program, state):
    if program == "dsh" and state == "ask":
        cases = json.loads(
            (Path(__file__).parent / "fixtures/native_activity/approval-captures.json")
            .read_text(encoding="utf-8")
        )["cases"]
        screen = next(
            case["active"] for case in cases
            if case["id"] == "dsh-narrow-approval-clipped-options"
        )
    else:
        screen = work_screen(program) if state == "work" else wait_screen(program)
    assert activity(program, screen) == state


def test_claude_ship_warning_keeps_elapsed_and_footer_interrupt():
    screen = work_screen("claude", "below").replace(CLAUDE_SPINNER, CLAUDE_SPINNER + "\n" + CLAUDE_NOTICE)
    parsed = server._parse_runtime(screen)
    assert (parsed["act_state"], parsed["work_secs"], parsed["work_disp"]) == ("work", 284, "4m44s")
    screen = screen.replace(CLAUDE_SPINNER, "⏺ The current tool call is running.")
    screen += " · esc to interrupt"
    assert server._runtime_activity(screen) == ("work", "")


_CLAUDE_MANAGE = "\n".join(["⏺ Done", RULE, "❯ ", RULE,
                            "  [Opus 5.5] | ctx: 43% used | 5h 84% left | 7d 40% left",
                            CLAUDE_MODE + " · esc to interrupt · ↓ to manage"])
_CLAUDE_TASKS = "\n\n  ⏺ main\n  ◯ general-purpose  Checking files     5m 1s · ↓ 289.4k tokens"


@pytest.mark.parametrize("screen,state", [
    (_CLAUDE_MANAGE, "work"),
    (_CLAUDE_MANAGE + _CLAUDE_TASKS, "work"),
    (_CLAUDE_MANAGE + _CLAUDE_TASKS + "\n  ◯ review  Checking tests  19s · ↓ 512 tokens\n\n", "work"),
    (_CLAUDE_MANAGE.replace("esc to interrupt", "? for shortcuts") + _CLAUDE_TASKS, "wait"),
    (_CLAUDE_MANAGE + _CLAUDE_TASKS + "\n  Finished checking files.", "wait"),
    (_CLAUDE_MANAGE + _CLAUDE_TASKS + "\n" + wait_screen("claude"), "wait"),
    (_CLAUDE_MANAGE.removesuffix(" · ↓ to manage") + _CLAUDE_TASKS, "wait"),
    (_CLAUDE_MANAGE + _CLAUDE_TASKS.replace("  ⏺ main\n", ""), "wait"),
    (_CLAUDE_MANAGE + _CLAUDE_TASKS.replace("5m 1s", "done"), "wait"),
    ("```text\n" + _CLAUDE_MANAGE + _CLAUDE_TASKS + "\n```", "wait"),
])
def test_claude_interrupt_above_task_list(screen, state):
    assert server._runtime_activity(screen) == (state, "")
    parsed = server._parse_runtime(screen)
    assert (parsed["act_state"], parsed["work_secs"]) == (state, None)


def test_claude_task_list_keeps_the_main_spinner_time():
    screen = _CLAUDE_MANAGE.replace("⏺ Done", CLAUDE_SPINNER) + _CLAUDE_TASKS
    assert server._runtime_activity(screen) == ("work", CLAUDE_SPINNER)
    assert server._parse_runtime(screen)["work_secs"] == 284


@pytest.mark.parametrize("reply", [
    "⏺ Finished the requested work.",
    "  Indented completion text.",
    "  Another completed output line…",
    "  esc to interrupt",
    "✻ Worked for 5s · done 7:15 PM",
    "```text\n" + CLAUDE_SPINNER + "\n```",
])
def test_claude_update_and_skill_warnings_do_not_revive_old_work(reply):
    screen = "\n".join([CLAUDE_SPINNER, reply, CLAUDE_NOTICE, wait_screen("claude")])
    assert server._runtime_activity(screen) == ("wait", "")


@pytest.mark.parametrize("warning", [
    '  ⚠ Not loaded: your /release. A skill with that name already exists.\n'
    '    Rename the local skill and restart.',
    '  ⚠ The selected profile uses a deprecated option.\n'
    '  Update the profile before the next launch.',
])
@pytest.mark.parametrize("layout", ["statusline", "usage", "mode"])
def test_claude_accepts_structural_warnings_with_verified_footers(warning, layout):
    footer = {
        "statusline": CLAUDE_STATUS,
        "usage": "[Opus 5.5] | 5h 85% left | 7d 88% left",
        "mode": CLAUDE_MODE,
    }[layout]
    screen = "\n".join([CLAUDE_SPINNER, RULE, "❯", RULE, warning, footer])
    assert server._runtime_activity(screen) == ("work", CLAUDE_SPINNER)
    assert server._runtime_activity(screen.removeprefix(CLAUDE_SPINNER + "\n")) == ("wait", "")


@pytest.mark.parametrize("warning", [
    CLAUDE_WARNING.removeprefix("  ⚠ "),
    CLAUDE_WARNING.replace("  variable", "variable"),
    CLAUDE_WARNING + "\n  ⏺ The response already finished.",
    CLAUDE_WARNING + "\n  Do you want to run this command?",
    CLAUDE_WARNING + "\n  1. Allow once",
    CLAUDE_WARNING + "\n  ```text\n  A quoted control.\n  ```",
    "  ⚠ Initial warning" + "\n  Continuation" * 8,
])
def test_claude_warning_cannot_absorb_controls_or_unbounded_output(warning):
    screen = work_screen("claude", "below").replace(CLAUDE_WARNING, warning)
    assert server._runtime_activity(screen) == ("wait", "")


def test_claude_warning_needs_a_verified_footer_instead_of_prose():
    screen = "\n".join([CLAUDE_SPINNER, RULE, "❯", RULE, CLAUDE_WARNING,
                         "  The example says ctx: 34% used in the footer."])
    assert server._runtime_activity(screen) == ("wait", "")


@pytest.mark.parametrize("line", [
    "  ⏺ The earlier command finished. | ctx: 34% used",
    "  ● Finished earlier. | ctx: 34% used",
    "  ✻ Worked for 15s | ctx: 34% used",
    "  Do you want to run this command? | ctx: 34% used",
    "  ```text | ctx: 34% used",
    "  ⚠ An example only. | ctx: 34% used",
])
def test_claude_footer_fragment_cannot_turn_a_boundary_into_current_work(line):
    screen = "\n".join([CLAUDE_SPINNER, RULE, "❯", RULE, CLAUDE_WARNING, line])
    parsed = server._parse_runtime(screen)
    assert (parsed["act_state"], parsed["work_secs"]) == ("wait", None)


@pytest.mark.parametrize(("widget", "seconds"), [
    ("✶ Determining…\n  (5m 3s)", 303),
    ("✶ Determining…\n  (42s)", 42),
    ("✶ Determining…\n  (5m 3s · ↓ 23.2k tokens)", 303),
    ("✶ Determining…\n  (5m 3s · ↓ 23.2k\n  tokens)", 303),
    ("✽ Inspecting files…\n  Current tasks\n    first task\n    second task", None),
])
@pytest.mark.parametrize("with_warning", [False, True])
def test_claude_update_notice_keeps_wrapped_spinner_and_task_widget(widget, seconds, with_warning):
    frame = wait_screen("claude")
    if not with_warning:
        frame = frame.replace(CLAUDE_WARNING + "\n", "")
    screen = "\n".join([widget, CLAUDE_NOTICE, frame])
    parsed = server._parse_runtime(screen)
    assert (parsed["act_state"], parsed["work_secs"]) == ("work", seconds)


@pytest.mark.parametrize("history", ["", CLAUDE_SPINNER + "\n  The command completed.\n"])
def test_claude_bare_elapsed_in_output_is_not_a_spinner_continuation(history):
    screen = history + "\n".join(["  (42s)", CLAUDE_NOTICE, wait_screen("claude")])
    parsed = server._parse_runtime(screen)
    assert (parsed["act_state"], parsed["work_secs"]) == ("wait", None)


@pytest.mark.parametrize("context_text", ["", " | ctx: 34% used"])
def test_claude_current_approval_is_not_hidden_by_earlier_work_and_notices(context_text):
    screen = work_screen("claude", "below") + "\n" + (
        f"Do you want to run this command?{context_text}\n❯ 1. Yes\n  2. No\nEsc to cancel"
    )
    assert server._runtime_activity(screen) == ("ask", "")


@pytest.mark.parametrize("mode", ["accept-edits", "auto", "plan"])
@pytest.mark.parametrize("control", ["", "? for shortcuts  ", "esc to cancel  ", "? for shortcuts\n"])
@pytest.mark.parametrize("spinner", [AGY_SPINNER, "⣷  Running command... 5s"])
def test_antigravity_spinner_with_mode_and_timer_footer(mode, control, spinner):
    screen = "\n".join([spinner, RULE, "> ", RULE, AGY_NOTICE, RULE,
                        control + AGY_STATUS.replace("accept-edits", mode)])
    assert server._runtime_activity(screen) == ("work", spinner)
    assert server._runtime_activity(screen.removeprefix(spinner + "\n")) == ("wait", "")


# Spinner rows captured from agy 1.5.28: the thought title with and without
# the elapsed time and cut at the pane width, tool labels, and a command before
# its first second. The one-space row is accepted as well.
AGY_1528_SPINNERS = [
    "⣟  The specified command duration exceeds the synchronous timeout threshold, forcing execution into the background... 1s",
    "⣷  The specified command duration exceeds the synchronous timeout threshold, forcing execution into the background. R...",
    "⣯  Running command...",
    "⡿  Running command... 1m 4s",
    "⣻  Managing tasks...",
    "⣷  Generating...",
    "⣷  Loading...",
    "⣟ Working...",
]


@pytest.mark.parametrize("spinner", AGY_1528_SPINNERS)
def test_antigravity_reads_every_spinner_label_as_work(spinner):
    screen = "\n".join([spinner, RULE, "> ", RULE, AGY_NOTICE, RULE, AGY_STATUS])
    assert server._runtime_activity(screen) == ("work", spinner)


@pytest.mark.parametrize("row", [
    "  Noted (queued note one). Still waiting for sleep 40 to finish...",
    "○ Thought for 6.4s (The specified command duration exceeds the synchronous timeout threshold, forcing execution int...)",
    "⣷  The specified command duration exceeds the synchronous timeout threshold",
    "⣷  Running command... 5s in an example",
    "  ⣷  Working...",
    "⣷",
])
def test_antigravity_does_not_read_a_reply_row_as_a_spinner(row):
    screen = "\n".join([row, RULE, "> ", RULE, AGY_NOTICE, RULE, AGY_STATUS])
    assert server._runtime_activity(screen) == ("wait", "")


AGY_TIP = "└ Tip: Press ctrl+r to review pending artifacts."
AGY_WAITING = "▸ half a thoug... (alt+m to send immediately)"


@pytest.mark.parametrize("status", [AGY_STATUS, "accept-edits · Gemini Helium (High) · high", "auto · gemini-helium-high"])
@pytest.mark.parametrize("under", [[], [AGY_WAITING], [AGY_TIP, AGY_WAITING]], ids=["none", "waiting", "tip-and-waiting"])
def test_antigravity_model_without_a_number_and_a_waiting_message(status, under):
    box = [RULE, ">", RULE, status]
    assert server._runtime_activity("\n".join(["⣷ Working...", *under, *box])) == ("work", "⣷ Working...")
    assert server._runtime_activity("\n".join(["  Interrupted", *under, *box])) == ("wait", "")


@pytest.mark.parametrize("footer", [
    "  Press up to edit queued messages\t\taccept-edits · Gemini Helium · low",
    "  Press up to edit queued messages     accept-edits · Gemini Helium · low · 1 task(s) · /tasks",
    "  Press up to edit queued messages",  # a narrow pane has no room for the mode
], ids=["tabs", "task", "narrow"])
@pytest.mark.parametrize("waiting", [1, 2, 6])
def test_antigravity_works_while_messages_wait_for_the_turn(footer, waiting):
    rows = [*["▸ a waiting message."] * (waiting - 1), AGY_WAITING]
    screen = "\n".join(["⣷ Working...", *rows, RULE, ">", RULE, footer])
    assert server._runtime_activity(screen) == ("work", "⣷ Working...")


def test_antigravity_waits_when_a_stopped_turn_returns_the_messages():
    screen = "\n".join(["  ⎿  Interrupted · What should Antigravity CLI do instead?", RULE,
                        "> a waiting message.", "  another waiting message.", RULE, AGY_STATUS])
    assert server._runtime_activity(screen) == ("wait", "")


@pytest.mark.parametrize("listed", [[], [AGY_NOTICE]])
def test_antigravity_command_under_the_input_is_work_only_behind_a_spinner(listed):
    box = [RULE, ">", RULE, "  ● [12:34:56] sleep 40 running", *listed, RULE]
    footer = "accept-edits · Gemini Helium · low · 1 task(s) · /tasks"
    spinner = "⣷ Running command... 13s"
    assert server._runtime_activity("\n".join([spinner, *box, "esc to cancel     " + footer])) == ("work", spinner)
    # The turn is over, and the command goes on in the background.
    assert server._runtime_activity("\n".join(["Started.", *box, "? for shortcuts   " + footer])) == ("wait", "")


@pytest.mark.parametrize("above", [["⣻  Managing tasks..."], ["Noted (direct note three)."], []])
def test_antigravity_tip_row_between_spinner_and_prompt(above):
    screen = "\n".join([*above, AGY_TIP, RULE, ">", RULE, AGY_STATUS])
    expected = ("work", above[0]) if above and above[0].startswith("⣻") else ("wait", "")
    assert server._runtime_activity(screen) == expected


@pytest.mark.parametrize("framed", [False, True])
def test_antigravity_activity_with_a_multiline_draft(framed):
    screen = work_screen("agy", "below").replace("> ", "> Write a report\nwith the test results")
    if not framed:
        screen = screen.replace(RULE + "\n", "", 1)
    assert server._runtime_activity(screen) == (("work", AGY_SPINNER) if framed else ("wait", ""))
    assert server._runtime_activity(screen.removeprefix(AGY_SPINNER + "\n")) == ("wait", "")


@pytest.mark.parametrize("rows", [2, 10])
@pytest.mark.parametrize("gutter", ["", "  "])
def test_antigravity_framed_draft_starts_before_its_markdown_quote(rows, gutter):
    draft = "\n".join(["> First line", *(["More draft text"] * (rows - 2)),
                       gutter + "> Markdown quote"])
    screen = work_screen("agy", "below").replace("> ", draft)
    assert server._runtime_activity(screen) == ("work", AGY_SPINNER)
    assert server._runtime_activity(screen.removeprefix(AGY_SPINNER + "\n")) == ("wait", "")


def _agy_spoofed_draft(rows, *, upper_visible=True):
    draft = ["> First line", *(["More draft text"] * (rows - 3)),
             AGY_SPINNER, "> Markdown quote"]
    screen = wait_screen("agy").replace("> ", "\n".join(draft), 1)
    return screen if upper_visible else screen.removeprefix(RULE + "\n")


@pytest.mark.parametrize("rows", [8, 9, 10, 18])
@pytest.mark.parametrize("upper_visible", [True, False])
def test_antigravity_spinner_and_quote_inside_a_long_draft_stay_idle(rows, upper_visible):
    screen = _agy_spoofed_draft(rows, upper_visible=upper_visible)
    assert server._runtime_activity(screen) == ("wait", "")


@pytest.mark.parametrize("draft", [
    "> Write a report\n  1. Approve the command",
    "> Write a report\n  Run this command?",
    "> Write a report\n  ```text\n  Example output\n  ```",
    "> Write a report" + "\n  draft continuation" * 18,
])
def test_antigravity_draft_does_not_cross_a_control_or_the_viewport_limit(draft):
    screen = work_screen("agy", "below").replace("> ", draft)
    assert server._runtime_activity(screen) == ("wait", "")


@pytest.mark.parametrize("screen", [
    "```text\n" + work_screen("agy", "below") + "\n```",
    work_screen("agy", "below").replace("  running", "  details from a completed command"),
    work_screen("agy", "below").replace("> ", "> 1. Yes"),
    work_screen("agy", "below").replace(AGY_STATUS, "A note about " + AGY_STATUS),
    work_screen("agy", "below").replace(AGY_SPINNER, "  " + AGY_SPINNER),
    work_screen("agy", "below").replace(AGY_SPINNER, "⣷ Running command... 5s in an example"),
])
def test_antigravity_requires_current_native_rows(screen):
    assert server._runtime_activity(screen) == ("wait", "")


_PANE_REPLAY = """
import os
import sys
import tty

tty.setraw(0)
rows = sys.argv[1].splitlines()
os.write(1, (f"\\x1b[2J\\x1b[{32 - len(rows) + 1};1H" + "\\r\\n".join(rows)).encode())
while os.read(0, 1):
    pass
"""


@pytest.mark.parametrize("program", PROGRAMS)
@pytest.mark.parametrize("state", ["work", "wait"])
def test_runtime_activity_over_a_private_tmux_capture(program, state):
    layout = "below" if program in {"claude", "codex", "agy"} else "notice"
    screen = work_screen(program, layout) if state == "work" else wait_screen(program)
    if program == "claude" and state == "work":
        screen = screen.replace(CLAUDE_SPINNER, "✶ Determining…\n  (5m 3s)\n" + CLAUDE_NOTICE)
    if program == "claude" and state == "wait":
        screen = CLAUDE_SPINNER + "\n" + screen.replace(
            CLAUDE_STATUS, "  ⏺ The earlier command finished. | ctx: 34% used")
    if program == "codex":
        screen = screen.replace("› Ask Codex to do anything", "› Keep my draft")
    if program == "agy":
        screen = screen.replace("> ", "> First line\n> Markdown quote")
    assert _replay_activity(program, screen) == state


@pytest.mark.parametrize("rows", [9, 10])
def test_antigravity_long_draft_over_a_private_tmux_capture(rows):
    assert _replay_activity("agy", _agy_spoofed_draft(rows)) == "wait"


@pytest.mark.parametrize("timer", [False, True], ids=["no-timer", "timer"])
@pytest.mark.parametrize("tail", [(">",), (RULE, "> Markdown quote")], ids=["empty-quote", "nested-rule"])
def test_antigravity_framed_numbered_draft_stays_idle(timer, tail):
    timer_rows = [AGY_NOTICE, RULE] if timer else []
    screen = "\n".join([
        RULE, "> 1. Compare these sample output lines", AGY_SPINNER, *tail,
        RULE, *timer_rows, AGY_STATUS,
    ])
    assert _replay_activity("agy", screen) == "wait"
    assert server._runtime_activity(screen) == ("wait", "")


def test_antigravity_single_numbered_prompt_stays_idle():
    screen = "\n".join([RULE, "> 1. Yes", RULE, AGY_STATUS])
    assert _replay_activity("agy", screen) == "wait"
    assert server._runtime_activity(screen) == ("wait", "")


@pytest.mark.parametrize("prose", [
    "Esc to cancel the example after five seconds.",
    "Enter to select the next example in the list.",
    "↑/↓ Navigate · tab Amend the next example.",
    "esc to cancel   auto · Gemini 4 Neon · low after five seconds.",
], ids=["cancel-prose", "enter-prose", "arrow-prose", "footer-prose"])
def test_antigravity_hint_like_prose_in_numbered_draft_stays_idle(prose):
    draft = "\n".join(["> 1. Compare these sample output lines", "  " + prose,
                       AGY_SPINNER, RULE, "> Markdown quote"])
    screen = wait_screen("agy").replace("> ", draft, 1)
    assert _replay_activity("agy", screen) == "wait"
    assert server._runtime_activity(screen) == ("wait", "")


@pytest.mark.parametrize("history", [
    (),
    ("```text", RULE, "> A sample prompt", "```"),
], ids=["no-history", "fenced-divider"])
@pytest.mark.parametrize("layout", ["ordinary", "below"])
def test_antigravity_incomplete_composer_without_upper_rule_stays_idle(history, layout):
    current = work_screen("agy", layout).replace(RULE + "\n", "", 1)
    screen = "\n".join([*history, current])
    assert _replay_activity("agy", screen) == "wait"
    assert server._runtime_activity(screen) == ("wait", "")


@pytest.mark.parametrize(
    "inner_rule",
    ["─" * 8, "━" * len(RULE), "  " + RULE, RULE],
    ids=["short", "different-glyph", "indented", "same-position"],
)
def test_antigravity_inner_rule_cannot_reanchor_the_composer(inner_rule):
    draft = "\n".join(["> First line", AGY_SPINNER, inner_rule, "> Markdown quote"])
    screen = wait_screen("agy").replace("> ", draft, 1)
    assert _replay_activity("agy", screen) == "wait"
    assert server._runtime_activity(screen) == ("wait", "")


@pytest.mark.parametrize("history", [
    ("```text", RULE, "> A sample prompt", "```"),
    (RULE, "The earlier command finished."),
    (RULE, "> 1. Allow once", "2. No", "Esc to cancel"),
    (RULE, "> 1. Allow once", "  2. No"),
    (RULE, "> 1. Allow once", "Esc to cancel"),
    (RULE, "> 1. Allow once", "Enter to select"),
    (RULE, "> 1. Allow once", "  ↑/↓ Navigate"),
    (RULE, "> 1. Allow once", "  ↑/↓ Navigate · tab Amend · ctrl+g edit/expand command"),
    (RULE, "> 1. Allow once", "  ↑/↓ Navigate · enter Select"),
], ids=[
    "closed-code-fence", "completed-output", "numbered-menu", "second-option",
    "cancel-hint", "enter-hint", "arrow-hint", "command-shortcuts", "select-shortcuts",
])
@pytest.mark.parametrize("state", ["work", "wait"])
def test_antigravity_skips_historical_prompt_candidates(history, state):
    spinner = [AGY_SPINNER] if state == "work" else []
    screen = "\n".join([*history, *spinner, RULE, ">", RULE, AGY_STATUS])
    assert _replay_activity("agy", screen) == state
    assert server._runtime_activity(screen) == (state, AGY_SPINNER if spinner else "")


@pytest.mark.parametrize("timer", [False, True], ids=["no-timer", "timer"])
@pytest.mark.parametrize("state", ["work", "wait"])
def test_antigravity_skips_numbered_menu_with_native_approval_footer(timer, state):
    # The agy-command capture aligns these fields with wider padding.
    footer = "esc to cancel   auto · Gemini 4 Neon · low"
    spinner = [AGY_SPINNER] if state == "work" else []
    timer_rows = [AGY_NOTICE, RULE] if timer else []
    screen = "\n".join([
        RULE, "> 1. Allow once", footer, *spinner, RULE, ">", RULE, *timer_rows, AGY_STATUS,
    ])
    assert _replay_activity("agy", screen) == state
    assert server._runtime_activity(screen) == (state, AGY_SPINNER if spinner else "")


def _replay_activity(program, screen):
    tmux = shutil.which("tmux")
    if tmux is None:
        pytest.skip("requires tmux for a real PTY capture")
    last_row = screen.splitlines()[-1].strip()
    with isolated_terminal(tmux) as terminal:
        terminal.start([sys.executable, "-c", _PANE_REPLAY, screen])

        def captured():
            result = terminal.command("capture-pane", "-p", "-J", "-t", terminal.pane)
            result.check_returncode()
            tail = result.stdout.rstrip().splitlines()
            return result.stdout if tail and tail[-1].strip() == last_row else None

        observed = activity(program, poll(captured, description="the runtime activity frame"))
    assert terminal.server.returncode is not None
    return observed
